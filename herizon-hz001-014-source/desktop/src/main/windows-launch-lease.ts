import { Buffer } from "node:buffer";
import {
  spawn as nodeSpawn,
  type ChildProcessWithoutNullStreams,
  type SpawnOptionsWithoutStdio
} from "node:child_process";
import { ActionContractError } from "../shared/action-contracts";
import type { ExecutionGrant, SpawnResult } from "./windows-action-executor";


const MAX_PROTOCOL_BYTES = 65_536;
const READY_PREFIX = "HERIZON_LEASE_READY ";
const SPAWN_PREFIX = "HERIZON_LEASE_SPAWN ";
const RELEASED_PREFIX = "HERIZON_LEASE_RELEASED ";
const DIGEST = /^[0-9a-f]{64}$/;
const ISO_UTC = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;

type SpawnAdapter = (
  command: string,
  args: readonly string[],
  options: SpawnOptionsWithoutStdio & { stdio: ["pipe", "pipe", "pipe"] }
) => ChildProcessWithoutNullStreams;

export type LaunchLeaseSession = {
  leaseId: string;
  launch(): Promise<SpawnResult>;
  close(outcome?: "observed" | "failed" | "uncertain" | "cancelled"): Promise<void>;
};

/*
 * All per-action values are base64 JSON environment data. This fixed helper
 * opens the registered root and every path component without delete sharing,
 * rejects reparse points, measures the final files through held handles, then
 * keeps those handles until the caller releases the lease after observation.
 */
const LEASE_SCRIPT = String.raw`
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

Add-Type -TypeDefinition @'
using System;
using System.Collections;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Win32.SafeHandles;

public sealed class HerizonLeaseFileInfo {
    public string final_path { get; set; }
    public string sha256 { get; set; }
    public long bytes { get; set; }
    public string mtime_ns { get; set; }
    public string file_identity { get; set; }
}

public static class HerizonNativeLease {
    private const uint GENERIC_READ = 0x80000000;
    private const uint FILE_SHARE_READ = 0x00000001;
    private const uint FILE_SHARE_WRITE = 0x00000002;
    private const uint OPEN_EXISTING = 3;
    private const uint FILE_FLAG_BACKUP_SEMANTICS = 0x02000000;
    private const uint FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000;
    private const uint FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400;
    private const long WINDOWS_TO_UNIX_100NS = 116444736000000000L;

    [StructLayout(LayoutKind.Sequential)]
    private struct FILETIME { public uint Low; public uint High; }
    [StructLayout(LayoutKind.Sequential)]
    private struct BY_HANDLE_FILE_INFORMATION {
        public uint Attributes;
        public FILETIME CreationTime;
        public FILETIME LastAccessTime;
        public FILETIME LastWriteTime;
        public uint VolumeSerial;
        public uint FileSizeHigh;
        public uint FileSizeLow;
        public uint NumberOfLinks;
        public uint FileIndexHigh;
        public uint FileIndexLow;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafeFileHandle CreateFileW(
        string name, uint access, uint share, IntPtr security, uint creation,
        uint flags, IntPtr template);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetFileInformationByHandle(
        SafeFileHandle handle, out BY_HANDLE_FILE_INFORMATION information);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern uint GetFinalPathNameByHandleW(
        SafeFileHandle handle, StringBuilder path, uint length, uint flags);

    private static SafeFileHandle Open(string path, uint access, uint share, uint flags) {
        SafeFileHandle handle = CreateFileW(
            path, access, share, IntPtr.Zero, OPEN_EXISTING,
            flags | FILE_FLAG_OPEN_REPARSE_POINT, IntPtr.Zero);
        if (handle.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
        return handle;
    }
    public static SafeFileHandle OpenDirectory(string path) {
        return Open(path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE, FILE_FLAG_BACKUP_SEMANTICS);
    }
    public static FileStream OpenFile(string path) {
        SafeFileHandle handle = Open(path, GENERIC_READ, FILE_SHARE_READ, 0);
        return new FileStream(handle, FileAccess.Read, 65536, false);
    }
    private static BY_HANDLE_FILE_INFORMATION Information(SafeFileHandle handle) {
        BY_HANDLE_FILE_INFORMATION information;
        if (!GetFileInformationByHandle(handle, out information)) {
            throw new Win32Exception(Marshal.GetLastWin32Error());
        }
        return information;
    }
    public static bool IsReparse(SafeFileHandle handle) {
        return (Information(handle).Attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0;
    }
    public static string FinalPath(SafeFileHandle handle) {
        StringBuilder buffer = new StringBuilder(32768);
        uint length = GetFinalPathNameByHandleW(handle, buffer, (uint)buffer.Capacity, 0);
        if (length == 0 || length >= buffer.Capacity) {
            throw new Win32Exception(Marshal.GetLastWin32Error());
        }
        string value = buffer.ToString();
        return value.StartsWith(@"\\?\") ? value.Substring(4) : value;
    }
    public static HerizonLeaseFileInfo Describe(FileStream stream) {
        BY_HANDLE_FILE_INFORMATION information = Information(stream.SafeFileHandle);
        if ((information.Attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0) {
            throw new InvalidOperationException("reparse point refused");
        }
        stream.Position = 0;
        string digest;
        using (SHA256 sha = SHA256.Create()) {
            digest = BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
        }
        stream.Position = 0;
        ulong index = ((ulong)information.FileIndexHigh << 32) | information.FileIndexLow;
        ulong fileTime = ((ulong)information.LastWriteTime.High << 32) | information.LastWriteTime.Low;
        decimal unixNs = ((decimal)fileTime - WINDOWS_TO_UNIX_100NS) * 100m;
        long size = ((long)information.FileSizeHigh << 32) | information.FileSizeLow;
        return new HerizonLeaseFileInfo {
            final_path = FinalPath(stream.SafeFileHandle),
            sha256 = digest,
            bytes = size,
            mtime_ns = Decimal.Truncate(unixNs).ToString(System.Globalization.CultureInfo.InvariantCulture),
            file_identity = "fs:" + information.VolumeSerial.ToString("x") + ":" + index.ToString("x")
        };
    }
    public static Process Start(string executable, string document, IDictionary environment) {
        ProcessStartInfo info = new ProcessStartInfo();
        info.FileName = executable;
        info.Arguments = "\"" + document + "\"";
        info.WorkingDirectory = Path.GetDirectoryName(document);
        info.UseShellExecute = false;
        info.CreateNoWindow = false;
        info.WindowStyle = ProcessWindowStyle.Normal;
        info.EnvironmentVariables.Clear();
        foreach (DictionaryEntry item in environment) {
            string key = Convert.ToString(item.Key);
            string value = Convert.ToString(item.Value);
            if (!String.IsNullOrEmpty(key) && !String.IsNullOrEmpty(value)) {
                info.EnvironmentVariables[key] = value;
            }
        }
        Process process = Process.Start(info);
        if (process == null || process.Id < 1) throw new InvalidOperationException("process unavailable");
        return process;
    }
}
'@

function Assert-ExactKeys($value, [string[]] $expected) {
    $actual = @($value.psobject.Properties.Name | Sort-Object)
    $wanted = @($expected | Sort-Object)
    if (($actual -join '|') -ne ($wanted -join '|')) { throw 'protocol fields invalid' }
}
function Assert-FinalPath([string] $actual, [string] $expected) {
    $left = [IO.Path]::GetFullPath($actual).TrimEnd('\')
    $right = [IO.Path]::GetFullPath($expected).TrimEnd('\')
    if (-not [string]::Equals($left, $right, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'final path mismatch'
    }
}
function Add-DirectoryLeases([string] $start, [string] $parent, $leases) {
    $startPath = [IO.Path]::GetFullPath($start).TrimEnd('\')
    $parentPath = [IO.Path]::GetFullPath($parent).TrimEnd('\')
    if (-not ($parentPath -eq $startPath -or $parentPath.StartsWith($startPath + '\', [StringComparison]::OrdinalIgnoreCase))) {
        throw 'directory path escaped lease root'
    }
    $paths = [Collections.Generic.List[string]]::new()
    $cursor = $parentPath
    while ($true) {
        $paths.Add($cursor)
        if ([string]::Equals($cursor, $startPath, [StringComparison]::OrdinalIgnoreCase)) { break }
        $next = [IO.Directory]::GetParent($cursor)
        if ($null -eq $next) { throw 'lease root not reached' }
        $cursor = $next.FullName.TrimEnd('\')
    }
    $ordered = @($paths)
    [array]::Reverse($ordered)
    foreach ($directory in $ordered) {
        $handle = [HerizonNativeLease]::OpenDirectory($directory)
        try {
            if ([HerizonNativeLease]::IsReparse($handle)) { throw 'reparse point refused' }
            Assert-FinalPath ([HerizonNativeLease]::FinalPath($handle)) $directory
            $leases.Add($handle)
        } catch { $handle.Dispose(); throw }
    }
}

$queryBytes = [Convert]::FromBase64String([string] $env:HERIZON_LEASE_QUERY_B64)
$query = ([Text.Encoding]::UTF8.GetString($queryBytes)) | ConvertFrom-Json
Assert-ExactKeys $query @(
    'schema_version','request_digest','expires_at','root_path','document_path',
    'executable_path','document','executable'
)
if ([string] $query.schema_version -ne 'herizon.launch-lease/v1') { throw 'lease version invalid' }

$leases = [Collections.Generic.List[IDisposable]]::new()
try {
    Add-DirectoryLeases ([string] $query.root_path) ([IO.Path]::GetDirectoryName([string] $query.document_path)) $leases
    $exeRoot = [IO.Path]::GetPathRoot([string] $query.executable_path)
    Add-DirectoryLeases $exeRoot ([IO.Path]::GetDirectoryName([string] $query.executable_path)) $leases
    $document = [HerizonNativeLease]::OpenFile([string] $query.document_path)
    $leases.Add($document)
    $executable = [HerizonNativeLease]::OpenFile([string] $query.executable_path)
    $leases.Add($executable)
    $documentInfo = [HerizonNativeLease]::Describe($document)
    $executableInfo = [HerizonNativeLease]::Describe($executable)
    Assert-FinalPath $documentInfo.final_path ([string] $query.document_path)
    Assert-FinalPath $executableInfo.final_path ([string] $query.executable_path)
    foreach ($field in @('sha256','bytes','mtime_ns','file_identity')) {
        if ([string] $documentInfo.$field -cne [string] $query.document.$field) { throw 'document precondition mismatch' }
    }
    foreach ($field in @('sha256','bytes','mtime_ns','file_identity')) {
        if ([string] $executableInfo.$field -cne [string] $query.executable.$field) { throw 'executable precondition mismatch' }
    }
    $leaseId = [Guid]::NewGuid().ToString('N')
    $ready = [ordered]@{
        schema_version = 'herizon.launch-lease-ready/v1'
        lease_id = $leaseId
        request_digest = [string] $query.request_digest
        checked_at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.fffZ')
        document = $documentInfo
        executable = $executableInfo
    }
    [Console]::Error.WriteLine('HERIZON_LEASE_READY ' + ($ready | ConvertTo-Json -Compress -Depth 5))

    $goLine = [Console]::In.ReadLine()
    $go = $goLine | ConvertFrom-Json
    Assert-ExactKeys $go @('schema_version','lease_id','request_digest')
    if ([string] $go.schema_version -ne 'herizon.launch-go/v1' -or
        [string] $go.lease_id -cne $leaseId -or
        [string] $go.request_digest -cne [string] $query.request_digest) { throw 'launch permit invalid' }
    $expires = [datetime]::ParseExact(
        [string] $query.expires_at, 'yyyy-MM-ddTHH:mm:ss.fffZ',
        [Globalization.CultureInfo]::InvariantCulture,
        [Globalization.DateTimeStyles]::AssumeUniversal
    ).ToUniversalTime()
    if ([datetime]::UtcNow -gt $expires) { throw 'launch permit expired' }
    $launchEnvironment = @{}
    foreach ($name in @('SystemDrive','SystemRoot','WINDIR','TEMP','TMP','USERPROFILE','LOCALAPPDATA','APPDATA','ProgramData')) {
        $value = [Environment]::GetEnvironmentVariable($name)
        if (-not [string]::IsNullOrWhiteSpace($value)) { $launchEnvironment[$name] = $value }
    }
    try {
        $process = [HerizonNativeLease]::Start(
            [string] $query.executable_path, [string] $query.document_path, $launchEnvironment)
    } catch {
        $errorClass = $_.Exception.GetType().Name
        if ($errorClass -notmatch '^[A-Za-z]{1,80}$') { $errorClass = 'Unknown' }
        $rejected = [ordered]@{
            schema_version = 'herizon.launch-spawn/v1'
            lease_id = $leaseId
            request_digest = [string] $query.request_digest
            state = 'rejected'
            error_code = 'PROCESS_START_' + $errorClass.ToUpperInvariant()
            may_have_launched = $false
        }
        [Console]::Out.WriteLine('HERIZON_LEASE_SPAWN ' + ($rejected | ConvertTo-Json -Compress))
        exit 0
    }
    $spawn = [ordered]@{
        schema_version = 'herizon.launch-spawn/v1'
        lease_id = $leaseId
        request_digest = [string] $query.request_digest
        state = 'accepted'
        process_id = [int] $process.Id
        accepted_at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.fffZ')
    }
    [Console]::Out.WriteLine('HERIZON_LEASE_SPAWN ' + ($spawn | ConvertTo-Json -Compress))
    $releaseLine = [Console]::In.ReadLine()
    $release = $releaseLine | ConvertFrom-Json
    Assert-ExactKeys $release @('schema_version','lease_id','request_digest','outcome')
    if ([string] $release.schema_version -ne 'herizon.launch-release/v1' -or
        [string] $release.lease_id -cne $leaseId -or
        [string] $release.request_digest -cne [string] $query.request_digest -or
        [string] $release.outcome -notin @('observed','failed','uncertain','cancelled')) {
        throw 'lease release invalid'
    }
} finally {
    for ($index = $leases.Count - 1; $index -ge 0; $index--) {
        try { $leases[$index].Dispose() } catch {}
    }
}
$released = [ordered]@{
    schema_version = 'herizon.launch-released/v1'
    lease_id = $leaseId
    request_digest = [string] $query.request_digest
}
[Console]::Out.WriteLine('HERIZON_LEASE_RELEASED ' + ($released | ConvertTo-Json -Compress))
`;

function object(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ActionContractError(`${label} must be an object`);
  }
  return value as Record<string, unknown>;
}

function exactKeys(value: Record<string, unknown>, keys: string[], label: string): void {
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  if (actual.length !== expected.length || actual.some((key, index) => key !== expected[index])) {
    throw new ActionContractError(`${label} fields are invalid`);
  }
}

function appendBounded(current: string, chunk: unknown, label: string): string {
  const next = current + Buffer.from(chunk as Uint8Array).toString("utf8");
  if (Buffer.byteLength(next, "utf8") > MAX_PROTOCOL_BYTES) {
    throw new ActionContractError(`${label} is too large`);
  }
  return next;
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
  environment.HERIZON_LEASE_QUERY_B64 = Buffer.from(
    JSON.stringify(query), "utf8"
  ).toString("base64");
  return environment;
}

function parseReady(raw: string, grant: ExecutionGrant): string {
  const value = object(JSON.parse(raw), "Launch lease ready message");
  exactKeys(value, [
    "schema_version", "lease_id", "request_digest", "checked_at", "document", "executable"
  ], "Launch lease ready message");
  if (value.schema_version !== "herizon.launch-lease-ready/v1") {
    throw new ActionContractError("Unsupported launch lease ready version");
  }
  if (typeof value.lease_id !== "string" || !/^[0-9a-f]{32}$/.test(value.lease_id)) {
    throw new ActionContractError("Launch lease ID is invalid");
  }
  if (value.request_digest !== grant.request_digest) {
    throw new ActionContractError("Launch lease digest does not match the grant");
  }
  if (typeof value.checked_at !== "string" || !ISO_UTC.test(value.checked_at)) {
    throw new ActionContractError("Launch lease timestamp is invalid");
  }
  object(value.document, "Launch lease document evidence");
  object(value.executable, "Launch lease executable evidence");
  return value.lease_id;
}

function parseSpawn(raw: string, grant: ExecutionGrant, leaseId: string): SpawnResult {
  const value = object(JSON.parse(raw), "Launch lease spawn message");
  if (value.state === "rejected") {
    exactKeys(value, [
      "schema_version", "lease_id", "request_digest", "state", "error_code", "may_have_launched"
    ], "Launch lease spawn message");
    if (
      value.schema_version !== "herizon.launch-spawn/v1"
      || value.lease_id !== leaseId
      || value.request_digest !== grant.request_digest
      || typeof value.error_code !== "string"
      || !/^PROCESS_START_[A-Z]{1,80}$/.test(value.error_code)
      || value.may_have_launched !== false
    ) throw new ActionContractError("Launch lease rejection evidence is invalid");
    return { accepted: false, errorCode: value.error_code, mayHaveLaunched: false };
  }
  exactKeys(value, [
    "schema_version", "lease_id", "request_digest", "state", "process_id", "accepted_at"
  ], "Launch lease spawn message");
  if (
    value.schema_version !== "herizon.launch-spawn/v1"
    || value.lease_id !== leaseId
    || value.request_digest !== grant.request_digest
    || value.state !== "accepted"
    || !Number.isInteger(value.process_id)
    || (value.process_id as number) < 1
    || typeof value.accepted_at !== "string"
    || !ISO_UTC.test(value.accepted_at)
  ) throw new ActionContractError("Launch lease spawn evidence is invalid");
  return {
    accepted: true,
    acceptedAt: value.accepted_at,
    processId: value.process_id as number
  };
}

export async function startWindowsLaunchLease(
  grant: ExecutionGrant,
  options: {
    spawn?: SpawnAdapter;
    powershellPath?: string;
    readyTimeoutMs?: number;
    spawnTimeoutMs?: number;
  } = {}
): Promise<LaunchLeaseSession> {
  const spawn = options.spawn ?? (nodeSpawn as SpawnAdapter);
  const powershellPath = options.powershellPath
    ?? `${process.env.SystemRoot ?? "C:\\Windows"}\\System32\\WindowsPowerShell\\v1.0\\powershell.exe`;
  const query = {
    schema_version: "herizon.launch-lease/v1",
    request_digest: grant.request_digest,
    expires_at: grant.expires_at,
    root_path: grant.root_path,
    document_path: grant.document_path,
    executable_path: grant.executable_path,
    document: {
      sha256: grant.request.precondition.sha256,
      bytes: grant.request.precondition.bytes,
      mtime_ns: grant.request.precondition.mtime_ns,
      file_identity: grant.request.precondition.file_identity
    },
    executable: {
      sha256: grant.executable_sha256,
      bytes: 0,
      mtime_ns: "0",
      file_identity: "unmeasured"
    }
  };
  // The executable's exact non-secret native facts are measured immediately in
  // Node and bound into the helper request by the service before this call.
  query.executable = grant.executable_precondition;

  let child: ChildProcessWithoutNullStreams;
  try {
    child = spawn(powershellPath, [
      "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", LEASE_SCRIPT
    ], {
      shell: false,
      windowsVerbatimArguments: false,
      windowsHide: true,
      detached: false,
      cwd: process.env.SystemRoot ?? "C:\\Windows",
      env: boundedEnvironment(query),
      stdio: ["pipe", "pipe", "pipe"]
    });
  } catch {
    throw new ActionContractError("Launch lease helper could not start");
  }

  let stderr = "";
  let stdout = "";
  let closed = false;
  const readyTimeoutMs = options.readyTimeoutMs ?? 15_000;
  const spawnTimeoutMs = options.spawnTimeoutMs ?? 5000;
  const leaseId = await new Promise<string>((resolve, reject) => {
    let settled = false;
    const finish = (error?: Error, value?: string) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      child.removeListener("error", onError);
      child.removeListener("close", onClose);
      if (error) reject(error); else resolve(value!);
    };
    const onData = (chunk: unknown) => {
      try {
        stderr = appendBounded(stderr, chunk, "Launch lease readiness output");
        const line = stderr.split(/\r?\n/).find((item) => item.startsWith(READY_PREFIX));
        if (line) finish(undefined, parseReady(line.slice(READY_PREFIX.length), grant));
      } catch (error) { finish(error instanceof Error ? error : new Error(String(error))); }
    };
    const onError = () => finish(new ActionContractError("Launch lease helper failed"));
    const onClose = () => { closed = true; finish(new ActionContractError("Launch lease helper exited before ready")); };
    child.stderr.on("data", onData);
    child.once("error", onError);
    child.once("close", onClose);
    const timer = setTimeout(() => finish(new ActionContractError("Launch lease ready timeout")), readyTimeoutMs);
    timer.unref?.();
  });

  let launched = false;
  return {
    leaseId,
    async launch(): Promise<SpawnResult> {
      if (launched) throw new ActionContractError("Launch lease may be used only once");
      launched = true;
      child.stdin.write(JSON.stringify({
        schema_version: "herizon.launch-go/v1",
        lease_id: leaseId,
        request_digest: grant.request_digest
      }) + "\n");
      return new Promise<SpawnResult>((resolve) => {
        let settled = false;
        const finish = (result: SpawnResult) => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          child.removeListener("error", onError);
          child.removeListener("close", onClose);
          resolve(result);
        };
        const onData = (chunk: unknown) => {
          try {
            stdout = appendBounded(stdout, chunk, "Launch lease spawn output");
            const line = stdout.split(/\r?\n/).find((item) => item.startsWith(SPAWN_PREFIX));
            if (line) finish(parseSpawn(line.slice(SPAWN_PREFIX.length), grant, leaseId));
          } catch { finish({ accepted: false, errorCode: "LEASE_PROTOCOL_INVALID", mayHaveLaunched: true }); }
        };
        const onError = () => finish({ accepted: false, errorCode: "LEASE_HELPER_FAILED", mayHaveLaunched: true });
        const onClose = () => { closed = true; finish({ accepted: false, errorCode: "LEASE_HELPER_EXITED", mayHaveLaunched: true }); };
        child.stdout.on("data", onData);
        child.once("error", onError);
        child.once("close", onClose);
        const timer = setTimeout(
          () => finish({ accepted: false, errorCode: "LEASE_SPAWN_TIMEOUT", mayHaveLaunched: true }),
          spawnTimeoutMs
        );
        timer.unref?.();
      });
    },
    async close(outcome = "cancelled"): Promise<void> {
      if (closed) return;
      if (!launched) {
        closed = true;
        child.stdin.end();
        child.kill();
        return;
      }
      child.stdin.write(JSON.stringify({
        schema_version: "herizon.launch-release/v1",
        lease_id: leaseId,
        request_digest: grant.request_digest,
        outcome
      }) + "\n");
      child.stdin.end();
      await new Promise<void>((resolve) => {
        let settled = false;
        const finish = () => {
          if (settled) return;
          settled = true;
          closed = true;
          clearTimeout(timer);
          child.removeListener("close", onClose);
          resolve();
        };
        const onData = (chunk: unknown) => {
          try {
            stdout = appendBounded(stdout, chunk, "Launch lease release output");
            const line = stdout.split(/\r?\n/).find((item) => item.startsWith(RELEASED_PREFIX));
            if (!line) return;
            const value = object(JSON.parse(line.slice(RELEASED_PREFIX.length)), "Launch lease release message");
            exactKeys(value, ["schema_version", "lease_id", "request_digest"], "Launch lease release message");
            if (
              value.schema_version !== "herizon.launch-released/v1"
              || value.lease_id !== leaseId
              || value.request_digest !== grant.request_digest
            ) return;
            finish();
          } catch { /* process close or timeout still releases every OS handle */ }
        };
        const onClose = () => finish();
        child.stdout.on("data", onData);
        child.once("close", onClose);
        const timer = setTimeout(() => {
          child.kill();
          finish();
        }, 2000);
        timer.unref?.();
      });
    }
  };
}
