import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import {
  mkdtempSync, readFileSync, renameSync, rmSync, statSync, unlinkSync, writeFileSync
} from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { startWindowsLaunchLease } from "../../src/main/windows-launch-lease";
import type { ExecutionGrant } from "../../src/main/windows-action-executor";
import { parseActionRequest } from "../../src/shared/action-contracts";


const enabled = process.platform === "win32" && process.env.HERIZON_REAL_LEASE_TEST === "1";
const suite = enabled ? describe : describe.skip;

function digest(filePath: string): string {
  return createHash("sha256").update(readFileSync(filePath)).digest("hex");
}

function registeredNotepadPath(): string {
  const powershell = path.join(
    process.env.SystemRoot ?? "C:\\Windows",
    "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
  );
  const script = "$p=Get-AppxPackage -Name Microsoft.WindowsNotepad | Where-Object {$_.Status -eq 'Ok'} | Sort-Object Version -Descending | Select-Object -First 1; [Console]::Out.Write([string]$p.InstallLocation)";
  const result = spawnSync(powershell, [
    "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand",
    Buffer.from(script, "utf16le").toString("base64")
  ], {
    shell: false, encoding: "utf8", timeout: 5000, windowsHide: true,
    env: {
      SystemDrive: process.env.SystemDrive,
      SystemRoot: process.env.SystemRoot,
      WINDIR: process.env.WINDIR,
      TEMP: process.env.TEMP,
      TMP: process.env.TMP,
      USERPROFILE: process.env.USERPROFILE,
      LOCALAPPDATA: process.env.LOCALAPPDATA,
      APPDATA: process.env.APPDATA,
      ProgramData: process.env.ProgramData
    }
  });
  const executable = result.status === 0 && result.stdout.trim()
    ? path.join(result.stdout.trim(), "Notepad", "Notepad.exe")
    : path.join(process.env.SystemRoot ?? "C:\\Windows", "System32", "notepad.exe");
  return executable;
}

function facts(filePath: string) {
  const value = statSync(filePath, { bigint: true });
  return {
    sha256: digest(filePath),
    bytes: Number(value.size),
    mtime_ns: value.mtimeNs.toString(10),
    file_identity: `fs:${value.dev.toString(16)}:${value.ino.toString(16)}`
  };
}

suite("real held Windows launch lease", () => {
  it("blocks document and ancestor replacement until the lease is released", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-lease-"));
    const documentPath = path.join(root, "approved.txt");
    const movedRoot = root + "-moved";
    writeFileSync(documentPath, "approved bytes", "utf8");
    const executablePath = registeredNotepadPath();
    const document = facts(documentPath);
    const executable = facts(executablePath);
    const request = {
      schema_version: "herizon.action/v1" as const,
      action_id: "action-real-lease-0001",
      task_id: "task-real-lease-0001",
      request_key: "real-lease-0001",
      capability_id: "files.open" as const,
      requester: { kind: "operator_ui" as const, id: "desktop-main" },
      authority: {
        reference: "authority:gateway-bearer",
        root_id: "project:lease-fixture",
        effect: "read_open" as const
      },
      target: {
        root_id: "project:lease-fixture",
        root_binding_digest: "1".repeat(64),
        document_ref: "approved.txt",
        selection_id: "selection-real-lease-0001",
        app_id: "windows.notepad",
        app_binding_digest: "2".repeat(64),
        executable_sha256: executable.sha256
      },
      precondition: document,
      timeout_ms: 10_000
    };
    const now = Date.now();
    const grant: ExecutionGrant = {
      schema_version: "herizon.execution-grant/v1",
      request,
      request_digest: parseActionRequest(request).digest,
      root_path: root,
      document_path: documentPath,
      executable_path: executablePath,
      executable_sha256: executable.sha256,
      executable_precondition: executable,
      root_binding_digest: request.target.root_binding_digest,
      app_binding_digest: request.target.app_binding_digest,
      issued_at: new Date(now - 250).toISOString(),
      expires_at: new Date(now + 9750).toISOString()
    };
    let lease: Awaited<ReturnType<typeof startWindowsLaunchLease>> | null = null;
    try {
      lease = await startWindowsLaunchLease(grant);
      expect(readFileSync(documentPath, "utf8")).toBe("approved bytes");
      expect(() => writeFileSync(documentPath, "changed", "utf8")).toThrow();
      expect(() => renameSync(documentPath, path.join(root, "replaced.txt"))).toThrow();
      expect(() => unlinkSync(documentPath)).toThrow();
      expect(() => renameSync(root, movedRoot)).toThrow();
    } finally {
      await lease?.close("cancelled");
      await new Promise((resolve) => setTimeout(resolve, 250));
      writeFileSync(documentPath, "released", "utf8");
      expect(readFileSync(documentPath, "utf8")).toBe("released");
      rmSync(root, { recursive: true, force: true });
      rmSync(movedRoot, { recursive: true, force: true });
    }
  }, 20_000);
});

