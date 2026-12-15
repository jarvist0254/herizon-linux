import { Buffer } from "node:buffer";
import {
  spawn as nodeSpawn,
  type ChildProcessWithoutNullStreams,
  type SpawnOptionsWithoutStdio
} from "node:child_process";
import { ActionContractError } from "../shared/action-contracts";
import {
  type ExecutionGrant,
  type ObserverMatch,
  type ObserverSession,
  parseExecutionGrant
} from "./windows-action-executor";


const MAX_PROTOCOL_BYTES = 65_536;
const READY_PREFIX = "HERIZON_OBSERVER_READY ";
const LAUNCH_PREFIX = "HERIZON_LAUNCH_ACCEPTED ";
const ISO_UTC = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const DIGEST = /^[0-9a-f]{64}$/;
const WINDOW_HANDLE = /^0x[0-9A-F]{1,16}$/;

type SpawnAdapter = (
  command: string,
  args: readonly string[],
  options: SpawnOptionsWithoutStdio & { stdio: ["pipe", "pipe", "pipe"] }
) => ChildProcessWithoutNullStreams;

type ReadyMessage = {
  schema_version: "herizon.window-observer-ready/v1";
  baseline_observed_at: string;
  baseline_match: ObserverMatch | null;
};

const MATCH_KEYS = [
  "schema_version", "state", "observed_at", "app_id", "executable_sha256",
  "process_id", "window_handle", "window_title", "document_ref", "visible",
  "match", "match_method", "baseline_window_fingerprint", "window_fingerprint",
  "window_change"
] as const;

/*
 * This script is deliberately fixed. The only per-action values arrive as a
 * base64 JSON environment value, so no document or executable text is ever
 * interpreted as PowerShell source. It reports a baseline before accepting a
 * launch marker, then reports only an exact process-command-line path match.
 */
const OBSERVER_SCRIPT = String.raw`
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class HerizonCommandLine {
    [DllImport("shell32.dll", SetLastError = true)]
    private static extern IntPtr CommandLineToArgvW(
        [MarshalAs(UnmanagedType.LPWStr)] string commandLine,
        out int argumentCount);
    [DllImport("kernel32.dll")]
    private static extern IntPtr LocalFree(IntPtr memory);
    public static string[] Split(string commandLine) {
        int count;
        IntPtr pointer = CommandLineToArgvW(commandLine, out count);
        if (pointer == IntPtr.Zero) throw new System.ComponentModel.Win32Exception();
        try {
            string[] result = new string[count];
            for (int i = 0; i < count; i++) {
                IntPtr item = Marshal.ReadIntPtr(pointer, i * IntPtr.Size);
                result[i] = Marshal.PtrToStringUni(item);
            }
            return result;
        } finally {
            LocalFree(pointer);
        }
    }
}
public static class HerizonWindowState {
    private const uint GA_ROOT = 2;
    private const uint MONITOR_DEFAULTTONULL = 0;
    private const int DWMWA_CLOAKED = 14;
    [StructLayout(LayoutKind.Sequential)]
    private struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")]
    private static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")]
    private static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")]
    private static extern IntPtr GetAncestor(IntPtr window, uint flags);
    [DllImport("user32.dll")]
    private static extern bool GetWindowRect(IntPtr window, out RECT bounds);
    [DllImport("user32.dll")]
    private static extern IntPtr MonitorFromWindow(IntPtr window, uint flags);
    [DllImport("dwmapi.dll")]
    private static extern int DwmGetWindowAttribute(
        IntPtr window, int attribute, out int value, int valueSize);
    public static bool IsPresented(IntPtr window) {
        if (window == IntPtr.Zero || !IsWindowVisible(window) || IsIconic(window)) return false;
        if (GetAncestor(window, GA_ROOT) != window) return false;
        RECT bounds;
        if (!GetWindowRect(window, out bounds) || bounds.Right <= bounds.Left || bounds.Bottom <= bounds.Top) {
            return false;
        }
        if (MonitorFromWindow(window, MONITOR_DEFAULTTONULL) == IntPtr.Zero) return false;
        int cloaked = 0;
        int result = DwmGetWindowAttribute(window, DWMWA_CLOAKED, out cloaked, sizeof(int));
        return result == 0 && cloaked == 0;
    }
}
'@

function ConvertTo-HerizonUtc([datetime] $value) {
    return $value.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss.fffZ')
}

function Get-HerizonFingerprint(
    [int] $processId,
    [string] $windowHandle,
    [string] $windowTitle,
    [string] $executableHash
) {
    $text = "$processId|$windowHandle|$windowTitle|$executableHash"
    $bytes = [Text.Encoding]::UTF8.GetBytes($text)
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        return ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant()
    } finally {
        $sha.Dispose()
    }
}

function Test-HerizonSessionPath([string] $argument, [string] $expectedDocument) {
    if (-not $argument.StartsWith('/SESSION:', [StringComparison]::OrdinalIgnoreCase)) { return $false }
    $encoded = $argument.Substring(9)
    if ($encoded.Length -lt 4 -or $encoded.Length -gt 4096) { return $false }
    try { $payload = [Convert]::FromBase64String($encoded) } catch { return $false }
    $needle = [Text.Encoding]::Unicode.GetBytes($expectedDocument + [char] 0)
    if ($needle.Length -gt $payload.Length) { return $false }
    $matches = 0
    for ($offset = 0; $offset -le $payload.Length - $needle.Length; $offset++) {
        $equal = $true
        for ($index = 0; $index -lt $needle.Length; $index++) {
            if ($payload[$offset + $index] -ne $needle[$index]) { $equal = $false; break }
        }
        if ($equal) { $matches++ }
    }
    return $matches -eq 1
}

function Get-HerizonCandidates($query, $launch) {
    $expectedExecutable = [IO.Path]::GetFullPath([string] $query.executable_path)
    $expectedDocument = [IO.Path]::GetFullPath([string] $query.document_path)
    $processRows = @(Get-CimInstance Win32_Process -ErrorAction Stop)
    $anchors = @{}
    foreach ($row in $processRows) {
        if ($null -ne $launch -and [int] $row.ProcessId -ne [int] $launch.process_id) { continue }
        if ([string]::IsNullOrWhiteSpace([string] $row.ExecutablePath)) { continue }
        try { $actualExecutable = [IO.Path]::GetFullPath([string] $row.ExecutablePath) } catch { continue }
        if (-not [string]::Equals($actualExecutable, $expectedExecutable, [StringComparison]::OrdinalIgnoreCase)) {
            continue
        }
        if ([string]::IsNullOrWhiteSpace([string] $row.CommandLine)) { continue }
        try { $arguments = [HerizonCommandLine]::Split([string] $row.CommandLine) } catch { continue }
        foreach ($argument in $arguments) {
            if ([string]::IsNullOrWhiteSpace($argument)) { continue }
            try { $candidateDocument = [IO.Path]::GetFullPath([string] $argument) } catch { continue }
            if ([string]::Equals($candidateDocument, $expectedDocument, [StringComparison]::OrdinalIgnoreCase)) {
                $created = ([datetime] $row.CreationDate).ToUniversalTime()
                if ($null -ne $launch) {
                    $baselineAt = [datetime]::ParseExact(
                        [string] $launch.baseline_observed_at,
                        'yyyy-MM-ddTHH:mm:ss.fffZ',
                        [Globalization.CultureInfo]::InvariantCulture,
                        [Globalization.DateTimeStyles]::AssumeUniversal
                    ).ToUniversalTime()
                    $acceptedAt = [datetime]::ParseExact(
                        [string] $launch.accepted_at,
                        'yyyy-MM-ddTHH:mm:ss.fffZ',
                        [Globalization.CultureInfo]::InvariantCulture,
                        [Globalization.DateTimeStyles]::AssumeUniversal
                    ).ToUniversalTime()
                    if ($created -lt $baselineAt.AddSeconds(-1) -or $created -gt $acceptedAt.AddSeconds(1)) {
                        continue
                    }
                }
                $anchors[[int] $row.ProcessId] = $created
                break
            }
        }
    }
    $rows = [Collections.Generic.List[object]]::new()
    foreach ($row in $processRows) {
        if ([string]::IsNullOrWhiteSpace([string] $row.ExecutablePath)) { continue }
        try { $actualExecutable = [IO.Path]::GetFullPath([string] $row.ExecutablePath) } catch { continue }
        if (-not [string]::Equals($actualExecutable, $expectedExecutable, [StringComparison]::OrdinalIgnoreCase)) {
            continue
        }
        $isAnchor = $anchors.ContainsKey([int] $row.ProcessId)
        $isVisibleChildOfAnchor = $anchors.ContainsKey([int] $row.ParentProcessId)
        if (-not $isAnchor -and -not $isVisibleChildOfAnchor) { continue }
        $matchMethod = 'process_command_line_exact_path'
        if ($isVisibleChildOfAnchor) {
            if ($null -eq $launch -and -not $anchors.ContainsKey([int] $row.ParentProcessId)) { continue }
            if ([string]::IsNullOrWhiteSpace([string] $row.CommandLine)) { continue }
            try { $childArguments = [HerizonCommandLine]::Split([string] $row.CommandLine) } catch { continue }
            if ($childArguments.Length -ne 2 -or -not (Test-HerizonSessionPath ([string] $childArguments[1]) $expectedDocument)) {
                continue
            }
            $childCreated = ([datetime] $row.CreationDate).ToUniversalTime()
            if ($childCreated -lt ([datetime] $anchors[[int] $row.ParentProcessId])) { continue }
            $matchMethod = 'app_session_exact_path'
        }
        try { $process = Get-Process -Id ([int] $row.ProcessId) -ErrorAction Stop } catch { continue }
        $handleNumber = [int64] $process.MainWindowHandle
        if ($handleNumber -eq 0) { continue }
        if (-not [HerizonWindowState]::IsPresented([IntPtr] $handleNumber)) { continue }
        $title = [string] $process.MainWindowTitle
        if ([string]::IsNullOrWhiteSpace($title)) { continue }
        $actualHash = (Get-FileHash -LiteralPath $actualExecutable -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
        if (-not [string]::Equals($actualHash, [string] $query.executable_sha256, [StringComparison]::Ordinal)) {
            continue
        }
        $handle = ('0x{0:X}' -f $handleNumber)
        $fingerprint = Get-HerizonFingerprint ([int] $row.ProcessId) $handle $title $actualHash
        $rows.Add([pscustomobject]@{
            process_id = [int] $row.ProcessId
            window_handle = $handle
            window_title = $title
            executable_sha256 = $actualHash
            window_fingerprint = $fingerprint
            identity = "$($row.ProcessId)|$handle"
            match_method = $matchMethod
        })
    }
    return @($rows | Sort-Object process_id, window_handle)
}

function New-HerizonObservation($query, $candidate, [string] $change, $baselineFingerprint) {
    return [ordered]@{
        schema_version = 'herizon.window-observation/v1'
        state = 'matched'
        observed_at = ConvertTo-HerizonUtc ([datetime]::UtcNow)
        app_id = [string] $query.app_id
        executable_sha256 = [string] $candidate.executable_sha256
        process_id = [int] $candidate.process_id
        window_handle = [string] $candidate.window_handle
        window_title = [string] $candidate.window_title
        document_ref = [string] $query.document_ref
        visible = $true
        match = 'exact_document'
        match_method = [string] $candidate.match_method
        baseline_window_fingerprint = $baselineFingerprint
        window_fingerprint = [string] $candidate.window_fingerprint
        window_change = $change
    }
}

$queryBytes = [Convert]::FromBase64String([string] $env:HERIZON_OBSERVER_QUERY_B64)
$queryJson = [Text.Encoding]::UTF8.GetString($queryBytes)
$query = $queryJson | ConvertFrom-Json
$baselineObservedAt = ConvertTo-HerizonUtc ([datetime]::UtcNow)
$baseline = @{}
$baselineMatch = $null
$baselineCandidates = @(Get-HerizonCandidates $query $null)
if ($baselineCandidates.Count -gt 1) { throw 'Observer baseline is ambiguous' }
foreach ($candidate in $baselineCandidates) {
    $baseline[[string] $candidate.identity] = [string] $candidate.window_fingerprint
    if ($null -eq $baselineMatch) {
        $baselineMatch = New-HerizonObservation $query $candidate 'already_present' ([string] $candidate.window_fingerprint)
        $baselineMatch.observed_at = $baselineObservedAt
    }
}
$ready = [ordered]@{
    schema_version = 'herizon.window-observer-ready/v1'
    baseline_observed_at = $baselineObservedAt
    baseline_match = $baselineMatch
}
[Console]::Error.WriteLine('HERIZON_OBSERVER_READY ' + ($ready | ConvertTo-Json -Compress -Depth 6))

$release = [Console]::In.ReadLine()
if (-not $release.StartsWith('HERIZON_LAUNCH_ACCEPTED ', [StringComparison]::Ordinal)) {
    throw 'Observer launch release marker is invalid'
}
$launchJson = $release.Substring('HERIZON_LAUNCH_ACCEPTED '.Length)
$launch = $launchJson | ConvertFrom-Json
$launchKeys = @($launch.psobject.Properties.Name | Sort-Object)
if (($launchKeys -join '|') -ne 'accepted_at|baseline_observed_at|process_id|schema_version') {
    throw 'Observer launch release fields are invalid'
}
if ([string] $launch.schema_version -ne 'herizon.observer-launch/v1' -or [int] $launch.process_id -lt 1) {
    throw 'Observer launch release identity is invalid'
}
if ([string] $launch.baseline_observed_at -ne $baselineObservedAt) {
    throw 'Observer launch baseline identity is invalid'
}
$deadline = [datetime]::UtcNow.AddMilliseconds([int] $query.timeout_ms)
do {
    $postCandidates = @(Get-HerizonCandidates $query $launch)
    if ($postCandidates.Count -gt 1) { throw 'Observer result is ambiguous' }
    foreach ($candidate in $postCandidates) {
        $prior = $baseline[[string] $candidate.identity]
        if ($null -eq $prior) {
            $observation = New-HerizonObservation $query $candidate 'new_window' $null
            [Console]::Out.Write(($observation | ConvertTo-Json -Compress -Depth 6))
            exit 0
        }
        if (-not [string]::Equals([string] $prior, [string] $candidate.window_fingerprint, [StringComparison]::Ordinal)) {
            $observation = New-HerizonObservation $query $candidate 'changed_window' ([string] $prior)
            [Console]::Out.Write(($observation | ConvertTo-Json -Compress -Depth 6))
            exit 0
        }
    }
    Start-Sleep -Milliseconds 100
} while ([datetime]::UtcNow -lt $deadline)

$notFound = [ordered]@{ schema_version = 'herizon.window-observation/v1'; state = 'not_found' }
[Console]::Out.Write(($notFound | ConvertTo-Json -Compress))
exit 0
`;

function object(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ActionContractError(`${label} must be an object`);
  }
  return value as Record<string, unknown>;
}

function exactKeys(value: Record<string, unknown>, keys: readonly string[], label: string): void {
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  if (actual.length !== expected.length || actual.some((key, index) => key !== expected[index])) {
    throw new ActionContractError(`${label} fields are invalid`);
  }
}

function timestamp(value: unknown, label: string): string {
  if (typeof value !== "string" || !ISO_UTC.test(value) || !Number.isFinite(Date.parse(value))) {
    throw new ActionContractError(`${label} must be an exact UTC timestamp`);
  }
  return value;
}

function text(value: unknown, label: string, max = 512): string {
  if (
    typeof value !== "string"
    || value.length < 1
    || value.length > max
    || [...value].some((character) => {
      const code = character.codePointAt(0)!;
      return code < 32 || code === 127 || (code >= 0xd800 && code <= 0xdfff);
    })
  ) {
    throw new ActionContractError(`${label} is invalid`);
  }
  return value;
}

function parseSingleJson(raw: string, label: string): Record<string, unknown> {
  if (Buffer.byteLength(raw, "utf8") > MAX_PROTOCOL_BYTES) {
    throw new ActionContractError(`${label} is too large`);
  }
  const trimmed = raw.trim();
  if (!trimmed) throw new ActionContractError(`${label} must contain a single JSON object`);
  try {
    return object(JSON.parse(trimmed), label);
  } catch (error) {
    if (error instanceof ActionContractError) throw error;
    throw new ActionContractError(`${label} must contain a single JSON object`);
  }
}

export function parseObserverMatch(raw: string, rawGrant: ExecutionGrant): ObserverMatch | null {
  const grant = parseExecutionGrant(rawGrant);
  const value = parseSingleJson(raw, "Observer result");
  if (value.schema_version !== "herizon.window-observation/v1") {
    throw new ActionContractError("Unsupported observer result version");
  }
  if (value.state === "not_found") {
    exactKeys(value, ["schema_version", "state"], "Observer result");
    return null;
  }
  exactKeys(value, MATCH_KEYS, "Observer result");
  if (value.state !== "matched") throw new ActionContractError("Observer result state is invalid");
  const observedAt = timestamp(value.observed_at, "Observer observed_at");
  const appId = text(value.app_id, "Observer app_id", 128);
  const executableSha256 = text(value.executable_sha256, "Observer executable_sha256", 64);
  if (!DIGEST.test(executableSha256) || executableSha256 !== grant.executable_sha256) {
    throw new ActionContractError("Observer executable does not match the grant");
  }
  if (appId !== grant.request.target.app_id) {
    throw new ActionContractError("Observer app does not match the grant");
  }
  const documentRef = text(value.document_ref, "Observer document_ref", 1000);
  if (documentRef !== grant.request.target.document_ref) {
    throw new ActionContractError("Observer document does not match the grant");
  }
  if (value.visible !== true || value.match !== "exact_document") {
    throw new ActionContractError("Observer did not prove an exact visible document window");
  }
  if (
    value.match_method !== "process_command_line_exact_path"
    && value.match_method !== "uia_document_exact_path"
    && value.match_method !== "app_session_exact_path"
  ) {
    throw new ActionContractError("Observer match_method does not prove the exact path");
  }
  if (!Number.isInteger(value.process_id) || (value.process_id as number) < 1 || (value.process_id as number) > 2_147_483_647) {
    throw new ActionContractError("Observer process_id is invalid");
  }
  const windowHandle = text(value.window_handle, "Observer window_handle", 34);
  if (!WINDOW_HANDLE.test(windowHandle)) throw new ActionContractError("Observer window_handle is invalid");
  const windowFingerprint = text(value.window_fingerprint, "Observer window_fingerprint", 64);
  if (!DIGEST.test(windowFingerprint)) throw new ActionContractError("Observer window_fingerprint is invalid");
  const baseline = value.baseline_window_fingerprint === null
    ? null
    : text(value.baseline_window_fingerprint, "Observer baseline_window_fingerprint", 64);
  if (baseline !== null && !DIGEST.test(baseline)) {
    throw new ActionContractError("Observer baseline_window_fingerprint is invalid");
  }
  if (!new Set(["new_window", "changed_window", "already_present"]).has(String(value.window_change))) {
    throw new ActionContractError("Observer window_change is invalid");
  }
  if (value.window_change === "new_window" && baseline !== null) {
    throw new ActionContractError("A new window cannot have a baseline fingerprint");
  }
  if (value.window_change === "changed_window" && (baseline === null || baseline === windowFingerprint)) {
    throw new ActionContractError("A changed window requires a different baseline fingerprint");
  }
  if (value.window_change === "already_present" && baseline !== windowFingerprint) {
    throw new ActionContractError("An already-present window requires the same baseline fingerprint");
  }
  return {
    observedAt,
    appId,
    executableSha256,
    processId: value.process_id as number,
    windowHandle,
    windowTitle: text(value.window_title, "Observer window_title"),
    documentRef,
    matchMethod: value.match_method,
    windowFingerprint,
    windowChange: value.window_change as ObserverMatch["windowChange"],
    baselineWindowFingerprint: baseline
  };
}

function parseReady(raw: string, grant: ExecutionGrant): ReadyMessage {
  const value = parseSingleJson(raw, "Observer ready message");
  exactKeys(value, ["schema_version", "baseline_observed_at", "baseline_match"], "Observer ready message");
  if (value.schema_version !== "herizon.window-observer-ready/v1") {
    throw new ActionContractError("Unsupported observer ready version");
  }
  const baselineObservedAt = timestamp(value.baseline_observed_at, "Observer baseline_observed_at");
  const baselineMatch = value.baseline_match === null
    ? null
    : parseObserverMatch(JSON.stringify(value.baseline_match), grant);
  if (baselineMatch) {
    if (
      baselineMatch.windowChange !== "already_present"
      || baselineMatch.observedAt !== baselineObservedAt
    ) {
      throw new ActionContractError("Observer baseline evidence is inconsistent");
    }
  }
  return {
    schema_version: "herizon.window-observer-ready/v1",
    baseline_observed_at: baselineObservedAt,
    baseline_match: baselineMatch
  };
}

function boundedEnvironment(query: Record<string, unknown>): NodeJS.ProcessEnv {
  const environment: NodeJS.ProcessEnv = {};
  for (const name of [
    "SystemDrive", "SystemRoot", "WINDIR", "TEMP", "TMP", "USERPROFILE",
    "LOCALAPPDATA", "APPDATA", "ProgramData"
  ]) {
    const value = process.env[name];
    if (value) environment[name] = value;
  }
  environment.HERIZON_OBSERVER_QUERY_B64 = Buffer.from(
    JSON.stringify(query), "utf8"
  ).toString("base64");
  return environment;
}

function appendBounded(current: string, chunk: unknown, label: string): string {
  const next = current + Buffer.from(chunk as Uint8Array).toString("utf8");
  if (Buffer.byteLength(next, "utf8") > MAX_PROTOCOL_BYTES) {
    throw new ActionContractError(`${label} is too large`);
  }
  return next;
}

export function startWindowsWindowObserver(
  rawGrant: ExecutionGrant,
  options: {
    spawn?: SpawnAdapter;
    powershellPath?: string;
    readyTimeoutMs?: number;
    resultTimeoutMs?: number;
  } = {}
): Promise<ObserverSession> {
  const operation = (async (): Promise<ObserverSession> => {
  const grant = parseExecutionGrant(rawGrant);
  const spawn = options.spawn ?? (nodeSpawn as SpawnAdapter);
  const powershellPath = options.powershellPath
    ?? `${process.env.SystemRoot ?? "C:\\Windows"}\\System32\\WindowsPowerShell\\v1.0\\powershell.exe`;
  const readyTimeoutMs = options.readyTimeoutMs ?? 3000;
  const resultTimeoutMs = options.resultTimeoutMs ?? grant.request.timeout_ms + 1000;
  if (
    !Number.isInteger(readyTimeoutMs) || readyTimeoutMs < 10 || readyTimeoutMs > 10_000
    || !Number.isInteger(resultTimeoutMs) || resultTimeoutMs < 10 || resultTimeoutMs > 31_000
  ) {
    throw new ActionContractError("Observer protocol timeout is invalid");
  }
  const query = {
    app_id: grant.request.target.app_id,
    document_ref: grant.request.target.document_ref,
    document_path: grant.document_path,
    executable_path: grant.executable_path,
    executable_sha256: grant.executable_sha256,
    timeout_ms: grant.request.timeout_ms
  };
  let child: ChildProcessWithoutNullStreams;
  try {
    child = spawn(
      powershellPath,
      ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", OBSERVER_SCRIPT],
      {
        shell: false,
        windowsVerbatimArguments: false,
        windowsHide: true,
        detached: false,
        cwd: process.env.SystemRoot ?? "C:\\Windows",
        env: boundedEnvironment(query),
        stdio: ["pipe", "pipe", "pipe"]
      }
    );
  } catch {
    throw new ActionContractError("Observer could not start");
  }

  let closed = false;
  let stderr = "";
  const ready = await new Promise<ReadyMessage>((resolve, reject) => {
    let settled = false;
    const finish = (error?: Error, message?: ReadyMessage) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      child.removeListener("error", onError);
      child.removeListener("close", onClose);
      if (error) reject(error);
      else resolve(message!);
    };
    const inspectLines = () => {
      const lines = stderr.split(/\r?\n/);
      for (const line of lines) {
        if (!line.startsWith(READY_PREFIX)) continue;
        try {
          finish(undefined, parseReady(line.slice(READY_PREFIX.length), grant));
        } catch (error) {
          finish(error instanceof Error ? error : new Error(String(error)));
        }
        return;
      }
    };
    const onStderr = (chunk: unknown) => {
      try {
        stderr = appendBounded(stderr, chunk, "Observer readiness output");
        inspectLines();
      } catch (error) {
        finish(error instanceof Error ? error : new Error(String(error)));
      }
    };
    const onError = () => finish(new ActionContractError("Observer failed before it was ready"));
    const onClose = () => {
      closed = true;
      finish(new ActionContractError("Observer exited before it was ready"));
    };
    child.stderr.on("data", onStderr);
    child.once("error", onError);
    child.once("close", onClose);
    const timer = setTimeout(
      () => finish(new ActionContractError("Observer ready timeout")),
      readyTimeoutMs
    );
    timer.unref?.();
  });

  let observationStarted = false;
  return {
    baselineObservedAt: ready.baseline_observed_at,
    baselineMatch: ready.baseline_match,
    async observeAfterLaunch(
      launch: { acceptedAt: string; processId: number }
    ): Promise<ObserverMatch | null> {
      if (observationStarted) throw new ActionContractError("Observer may be released only once");
      observationStarted = true;
      timestamp(launch.acceptedAt, "Launch attempted_at");
      if (!Number.isInteger(launch.processId) || launch.processId < 1 || launch.processId > 2_147_483_647) {
        throw new ActionContractError("Launch process identity is invalid");
      }
      if (Date.parse(launch.acceptedAt) < Date.parse(ready.baseline_observed_at)) {
        throw new ActionContractError("Launch marker predates the observer baseline");
      }
      return new Promise<ObserverMatch | null>((resolve, reject) => {
        let settled = false;
        let stdout = "";
        const finish = (error?: Error, match?: ObserverMatch | null) => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          child.removeListener("error", onError);
          child.removeListener("close", onClose);
          if (error) reject(error);
          else resolve(match ?? null);
        };
        const onStdout = (chunk: unknown) => {
          try {
            stdout = appendBounded(stdout, chunk, "Observer result");
          } catch (error) {
            finish(error instanceof Error ? error : new Error(String(error)));
          }
        };
        const onError = () => finish(new ActionContractError("Observer process failed"));
        const onClose = (code: number | null) => {
          closed = true;
          if (code !== 0) {
            finish(new ActionContractError("Observer exited without a valid result"));
            return;
          }
          try {
            const match = parseObserverMatch(stdout, grant);
            if (match && match.windowChange === "already_present") {
              throw new ActionContractError("Post-launch observer result did not prove a window change");
            }
            finish(undefined, match);
          } catch (error) {
            finish(error instanceof Error ? error : new Error(String(error)));
          }
        };
        child.stdout.on("data", onStdout);
        child.once("error", onError);
        child.once("close", onClose);
        const timer = setTimeout(
          () => finish(new ActionContractError("Observer result timeout")),
          resultTimeoutMs
        );
        timer.unref?.();
        child.stdin.write(`${LAUNCH_PREFIX}${JSON.stringify({
          schema_version: "herizon.observer-launch/v1",
          accepted_at: launch.acceptedAt,
          baseline_observed_at: ready.baseline_observed_at,
          process_id: launch.processId
        })}\n`);
      });
    },
    async close(): Promise<void> {
      if (closed) return;
      closed = true;
      child.stdin.end();
      child.kill();
    }
  };
  })();
  // Callers commonly attach their failure assertion after advancing a fake
  // timer. Mark the protocol promise handled immediately while preserving the
  // same rejection for the caller.
  void operation.catch(() => undefined);
  return operation;
}
