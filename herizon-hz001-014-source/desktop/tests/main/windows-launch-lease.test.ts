import { Buffer } from "node:buffer";
import { EventEmitter } from "node:events";
import { describe, expect, it, vi } from "vitest";
import { startWindowsLaunchLease } from "../../src/main/windows-launch-lease";
import type { ExecutionGrant } from "../../src/main/windows-action-executor";
import { parseActionRequest } from "../../src/shared/action-contracts";


function grant(): ExecutionGrant {
  const request = {
    schema_version: "herizon.action/v1" as const,
    action_id: "action-lease-0001",
    task_id: "task-lease-0001",
    request_key: "lease-open-0001",
    capability_id: "files.open" as const,
    requester: { kind: "operator_ui" as const, id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer",
      root_id: "project:fixture",
      effect: "read_open" as const
    },
    target: {
      root_id: "project:fixture",
      root_binding_digest: "1".repeat(64),
      document_ref: "approved/proposal.txt",
      selection_id: "selection-lease-0001",
      app_id: "windows.notepad",
      app_binding_digest: "2".repeat(64),
      executable_sha256: "3".repeat(64)
    },
    precondition: {
      sha256: "a".repeat(64), bytes: 17,
      mtime_ns: "1788773340000000000", file_identity: "fs:1:2"
    },
    timeout_ms: 5000
  };
  return {
    schema_version: "herizon.execution-grant/v1",
    request,
    request_digest: parseActionRequest(request).digest,
    root_path: "E:\\fixture-root",
    document_path: "E:\\fixture-root\\approved\\proposal.txt",
    executable_path: "C:\\Windows\\System32\\notepad.exe",
    executable_sha256: "3".repeat(64),
    executable_precondition: {
      sha256: "3".repeat(64), bytes: 1024,
      mtime_ns: "1788773340000000000", file_identity: "fs:1:3"
    },
    root_binding_digest: "1".repeat(64),
    app_binding_digest: "2".repeat(64),
    issued_at: "2026-09-07T09:29:58.000Z",
    expires_at: "2026-09-07T09:30:03.000Z"
  };
}

function fakeChild() {
  const child = new EventEmitter() as EventEmitter & {
    stdout: EventEmitter;
    stderr: EventEmitter;
    stdin: { write: ReturnType<typeof vi.fn>; end: ReturnType<typeof vi.fn> };
    kill: ReturnType<typeof vi.fn>;
  };
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.stdin = { write: vi.fn(), end: vi.fn() };
  child.kill = vi.fn();
  return child;
}

describe("held Windows launch lease", () => {
  it("keeps paths out of PowerShell arguments and binds ready/spawn/release to one digest", async () => {
    const child = fakeChild();
    const spawn = vi.fn(() => child as never);
    const starting = startWindowsLaunchLease(grant(), {
      spawn,
      powershellPath: "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
      readyTimeoutMs: 100,
      spawnTimeoutMs: 100
    });
    const leaseId = "4".repeat(32);
    queueMicrotask(() => child.stderr.emit("data", Buffer.from(
      "HERIZON_LEASE_READY " + JSON.stringify({
        schema_version: "herizon.launch-lease-ready/v1",
        lease_id: leaseId,
        request_digest: grant().request_digest,
        checked_at: "2026-09-07T09:29:59.000Z",
        document: {}, executable: {}
      }) + "\n"
    )));
    const lease = await starting;
    const invocation = spawn.mock.calls[0]!;
    expect(JSON.stringify(invocation[1])).not.toContain("proposal.txt");
    const options = invocation[2] as { env: Record<string, string> };
    const query = JSON.parse(Buffer.from(
      options.env.HERIZON_LEASE_QUERY_B64!, "base64"
    ).toString("utf8"));
    expect(query.document_path).toBe(grant().document_path);
    expect(options.env.SystemDrive).toBe(process.env.SystemDrive);

    const launching = lease.launch();
    expect(JSON.parse(String(child.stdin.write.mock.calls[0]![0]))).toEqual({
      schema_version: "herizon.launch-go/v1",
      lease_id: leaseId,
      request_digest: grant().request_digest
    });
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_LEASE_SPAWN " + JSON.stringify({
        schema_version: "herizon.launch-spawn/v1",
        lease_id: leaseId,
        request_digest: grant().request_digest,
        state: "accepted",
        process_id: 4242,
        accepted_at: "2026-09-07T09:29:59.100Z"
      }) + "\n"
    )));
    await expect(launching).resolves.toEqual({
      accepted: true, acceptedAt: "2026-09-07T09:29:59.100Z", processId: 4242
    });
    const closing = lease.close("observed");
    expect(JSON.parse(String(child.stdin.write.mock.calls[1]![0]))).toEqual({
      schema_version: "herizon.launch-release/v1",
      lease_id: leaseId,
      request_digest: grant().request_digest,
      outcome: "observed"
    });
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_LEASE_RELEASED " + JSON.stringify({
        schema_version: "herizon.launch-released/v1",
        lease_id: leaseId,
        request_digest: grant().request_digest
      }) + "\n"
    )));
    await closing;
    expect(child.kill).not.toHaveBeenCalled();
  });
});
