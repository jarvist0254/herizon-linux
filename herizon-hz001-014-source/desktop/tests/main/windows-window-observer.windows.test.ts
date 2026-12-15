import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { parseActionRequest } from "../../src/shared/action-contracts";
import {
  type ExecutionGrant,
  spawnRegisteredApplication
} from "../../src/main/windows-action-executor";
import { startWindowsWindowObserver } from "../../src/main/windows-window-observer";


const enabled = process.platform === "win32" && process.env.HERIZON_REAL_WINDOW_TEST === "1";
const suite = enabled ? describe : describe.skip;

function digest(filePath: string): string {
  return createHash("sha256").update(readFileSync(filePath)).digest("hex");
}

function registeredNotepadPath(): string {
  const system = path.join(process.env.SystemRoot ?? "C:\\Windows", "System32", "notepad.exe");
  try {
    const powershell = path.join(
      process.env.SystemRoot ?? "C:\\Windows",
      "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    );
    const script = "$p=Get-AppxPackage -Name Microsoft.WindowsNotepad | Where-Object {$_.Status -eq 'Ok'} | Sort-Object Version -Descending | Select-Object -First 1; [Console]::Out.Write([string]$p.InstallLocation)";
    const result = spawnSync(powershell, [
      "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand",
      Buffer.from(script, "utf16le").toString("base64")
    ], { shell: false, encoding: "utf8", timeout: 5000, windowsHide: true });
    const candidate = result.status === 0 && result.stdout.trim()
      ? path.join(result.stdout.trim(), "Notepad", "Notepad.exe") : "";
    if (candidate && existsSync(candidate)) return candidate;
  } catch { /* classic Notepad remains the fixed fallback */ }
  return system;
}

function minimizeWindow(processId: number): void {
  const powershell = path.join(
    process.env.SystemRoot ?? "C:\\Windows",
    "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
  );
  const script = String.raw`
$ErrorActionPreference='Stop'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class HerizonRealWindowTest {
  [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr window, int command);
}
'@
$process = Get-Process -Id ([int] $env:HERIZON_TEST_PROCESS_ID) -ErrorAction Stop
if (-not [HerizonRealWindowTest]::ShowWindowAsync($process.MainWindowHandle, 6)) { throw 'minimize failed' }
Start-Sleep -Milliseconds 250
`;
  const result = spawnSync(powershell, [
    "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script
  ], {
    shell: false,
    encoding: "utf8",
    timeout: 5000,
    windowsHide: true,
    env: {
      SystemDrive: process.env.SystemDrive,
      SystemRoot: process.env.SystemRoot,
      WINDIR: process.env.WINDIR,
      TEMP: process.env.TEMP,
      TMP: process.env.TMP,
      HERIZON_TEST_PROCESS_ID: String(processId)
    }
  });
  if (result.status !== 0) throw new Error("Could not minimize disposable Notepad window");
}

suite("real Windows window observer", () => {
  it("observes the exact disposable text document in signed Windows Notepad", async () => {
    const rootPath = path.resolve(process.cwd(), "tests", "fixtures");
    const documentPath = path.join(rootPath, "herizon-window-observer-acceptance.txt");
    const executablePath = registeredNotepadPath();
    const file = statSync(documentPath, { bigint: true });
    const executableSha256 = digest(executablePath);
    const executableFile = statSync(executablePath, { bigint: true });
    const now = Date.now();
    const request = {
      schema_version: "herizon.action/v1" as const,
      action_id: "action-real-window-0001",
      task_id: "task-real-window-0001",
      request_key: "real-window-0001",
      capability_id: "files.open" as const,
      requester: { kind: "operator_ui" as const, id: "desktop-main" },
      authority: {
        reference: "authority:gateway-bearer",
        root_id: "project:observer-fixture",
        effect: "read_open" as const
      },
      target: {
        root_id: "project:observer-fixture",
        root_binding_digest: "1".repeat(64),
        document_ref: "herizon-window-observer-acceptance.txt",
        selection_id: "selection-real-window-0001",
        app_id: "windows.notepad",
        app_binding_digest: "2".repeat(64),
        executable_sha256: executableSha256
      },
      precondition: {
        sha256: digest(documentPath),
        bytes: Number(file.size),
        mtime_ns: file.mtimeNs.toString(10),
        file_identity: `fs:${file.dev.toString(16)}:${file.ino.toString(16)}`
      },
      timeout_ms: 10_000
    };
    const parsed = parseActionRequest(request);
    const grant: ExecutionGrant = {
      schema_version: "herizon.execution-grant/v1",
      request,
      request_digest: parsed.digest,
      root_path: rootPath,
      document_path: documentPath,
      executable_path: executablePath,
      executable_sha256: executableSha256,
      executable_precondition: {
        sha256: executableSha256,
        bytes: Number(executableFile.size),
        mtime_ns: executableFile.mtimeNs.toString(10),
        file_identity: `fs:${executableFile.dev.toString(16)}:${executableFile.ino.toString(16)}`
      },
      root_binding_digest: request.target.root_binding_digest,
      app_binding_digest: request.target.app_binding_digest,
      issued_at: new Date(now - 500).toISOString(),
      expires_at: new Date(now + 9_500).toISOString()
    };
    const observer = await startWindowsWindowObserver(grant, {
      readyTimeoutMs: 5000,
      resultTimeoutMs: 12_000
    });
    let launchedProcessId: number | null = null;
    let matchedProcessId: number | null = null;
    try {
      expect(observer.baselineMatch).toBeNull();
      const launched = await spawnRegisteredApplication(executablePath, documentPath);
      expect(launched.accepted).toBe(true);
      if (!launched.accepted) throw new Error("Notepad launch was not accepted");
      launchedProcessId = launched.processId;
      const match = await observer.observeAfterLaunch(launched);
      matchedProcessId = match?.processId ?? null;
      expect(match).toMatchObject({
        appId: "windows.notepad",
        documentRef: "herizon-window-observer-acceptance.txt",
        executableSha256,
        matchMethod: "app_session_exact_path",
        windowChange: "new_window"
      });
      if (!match) throw new Error("Notepad window was not observed");
      minimizeWindow(match.processId);
      const minimizedObserver = await startWindowsWindowObserver(grant, {
        readyTimeoutMs: 5000,
        resultTimeoutMs: 12_000
      });
      try {
        expect(minimizedObserver.baselineMatch).toBeNull();
      } finally {
        await minimizedObserver.close();
      }
    } finally {
      await observer.close();
      for (const processId of [matchedProcessId, launchedProcessId]) {
        if (processId) {
          try { process.kill(processId); } catch { /* close only the disposable Notepad */ }
        }
      }
    }
  }, 20_000);
});
