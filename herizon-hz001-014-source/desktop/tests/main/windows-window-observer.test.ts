import { EventEmitter } from "node:events";
import { Buffer } from "node:buffer";
import { describe, expect, it, vi } from "vitest";
import {
  parseObserverMatch,
  startWindowsWindowObserver
} from "../../src/main/windows-window-observer";
import { ExecutionGrant } from "../../src/main/windows-action-executor";
import { parseActionRequest } from "../../src/shared/action-contracts";


function grant(): ExecutionGrant {
  const request = {
    schema_version: "herizon.action/v1" as const,
    action_id: "action-0001",
    task_id: "task-0001",
    request_key: "open-proposal-0001",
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
      selection_id: "selection-0001",
      app_id: "windows.notepad",
      app_binding_digest: "2".repeat(64),
      executable_sha256: "3".repeat(64)
    },
    precondition: {
      sha256: "a".repeat(64),
      bytes: 17,
      mtime_ns: "1788773340000000000",
      file_identity: "ntfs:00000001:0000000000000002"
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
      sha256: "3".repeat(64),
      bytes: 1024,
      mtime_ns: "1788773340000000000",
      file_identity: "fs:1:3"
    },
    root_binding_digest: "1".repeat(64),
    app_binding_digest: "2".repeat(64),
    issued_at: "2026-09-07T09:29:58.000Z",
    expires_at: "2026-09-07T09:30:03.000Z"
  };
}

function matchedOutput(overrides: Record<string, unknown> = {}) {
  return {
    schema_version: "herizon.window-observation/v1",
    state: "matched",
    observed_at: "2026-09-07T09:30:00.000Z",
    app_id: "windows.notepad",
    executable_sha256: "3".repeat(64),
    process_id: 4321,
    window_handle: "0x1A2B",
    window_title: "proposal.txt - Notepad",
    document_ref: "approved/proposal.txt",
    visible: true,
    match: "exact_document",
    match_method: "process_command_line_exact_path",
    baseline_window_fingerprint: null,
    window_fingerprint: "4".repeat(64),
    window_change: "new_window",
    ...overrides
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

describe("fixed Windows window observer", () => {
  it("strictly validates exact-path observation output against the grant", () => {
    const parsed = parseObserverMatch(
      JSON.stringify(matchedOutput()), grant()
    );
    expect(parsed?.matchMethod).toBe("process_command_line_exact_path");
    expect(parsed?.windowChange).toBe("new_window");

    expect(() => parseObserverMatch(
      JSON.stringify(matchedOutput({ match_method: "window_title" })), grant()
    )).toThrow(/match_method/i);
    expect(() => parseObserverMatch(
      JSON.stringify(matchedOutput({ executable_sha256: "9".repeat(64) })), grant()
    )).toThrow(/executable/i);
    expect(() => parseObserverMatch(
      JSON.stringify({ ...matchedOutput(), command: "cmd.exe" }), grant()
    )).toThrow(/fields/i);
    expect(() => parseObserverMatch(
      JSON.stringify(matchedOutput()) + "\n" + JSON.stringify(matchedOutput()), grant()
    )).toThrow(/single JSON/i);
  });

  it("passes query data only through base64 environment and coordinates one ready child", async () => {
    const child = fakeChild();
    const spawn = vi.fn(() => child as never);
    const starting = startWindowsWindowObserver(grant(), {
      spawn,
      powershellPath: "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
      readyTimeoutMs: 100,
      resultTimeoutMs: 100
    });
    queueMicrotask(() => child.stderr.emit(
      "data",
      Buffer.from(
        "HERIZON_OBSERVER_READY " + JSON.stringify({
          schema_version: "herizon.window-observer-ready/v1",
          baseline_observed_at: "2026-09-07T09:29:59.000Z",
          baseline_match: null
        }) + "\n"
      )
    ));
    const session = await starting;
    const invocation = spawn.mock.calls[0]!;
    const args = invocation[1] as string[];
    const options = invocation[2] as { env: Record<string, string> };
    expect(invocation[0]).toBe(
      "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
    );
    expect(args).toContain("-Command");
    expect(JSON.stringify(args)).not.toContain("proposal.txt");
    const query = JSON.parse(
      Buffer.from(options.env.HERIZON_OBSERVER_QUERY_B64!, "base64").toString("utf8")
    );
    expect(query.document_path).toBe(grant().document_path);
    expect(options.env.SystemDrive).toBe(process.env.SystemDrive);

    const observing = session.observeAfterLaunch({
      acceptedAt: "2026-09-07T09:29:59.100Z",
      processId: 4242
    });
    expect(child.stdin.write).toHaveBeenCalledWith(
      "HERIZON_LAUNCH_ACCEPTED {\"schema_version\":\"herizon.observer-launch/v1\",\"accepted_at\":\"2026-09-07T09:29:59.100Z\",\"baseline_observed_at\":\"2026-09-07T09:29:59.000Z\",\"process_id\":4242}\n"
    );
    queueMicrotask(() => {
      child.stdout.emit("data", Buffer.from(JSON.stringify(matchedOutput())));
      child.emit("close", 0);
    });
    expect((await observing)?.windowFingerprint).toBe("4".repeat(64));
    await session.close();
  });

  it("returns a baseline exact match without launching and kills on close", async () => {
    const child = fakeChild();
    const starting = startWindowsWindowObserver(grant(), {
      spawn: vi.fn(() => child as never),
      powershellPath: "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
      readyTimeoutMs: 100,
      resultTimeoutMs: 100
    });
    queueMicrotask(() => child.stderr.emit(
      "data",
      Buffer.from(
        "HERIZON_OBSERVER_READY " + JSON.stringify({
          schema_version: "herizon.window-observer-ready/v1",
          baseline_observed_at: "2026-09-07T09:29:59.000Z",
          baseline_match: matchedOutput({
            observed_at: "2026-09-07T09:29:59.000Z",
            window_change: "already_present",
            baseline_window_fingerprint: "4".repeat(64)
          })
        }) + "\n"
      )
    ));
    const session = await starting;
    expect(session.baselineMatch?.windowChange).toBe("already_present");
    await session.close();
    expect(child.kill).toHaveBeenCalledOnce();
  });

  it("fails closed on readiness timeout, oversized output, or malformed result", async () => {
    vi.useFakeTimers();
    const child = fakeChild();
    const starting = startWindowsWindowObserver(grant(), {
      spawn: vi.fn(() => child as never),
      powershellPath: "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
      readyTimeoutMs: 20,
      resultTimeoutMs: 20
    });
    await vi.advanceTimersByTimeAsync(21);
    await expect(starting).rejects.toThrow(/ready/i);
    vi.useRealTimers();

    expect(() => parseObserverMatch("x".repeat(70_000), grant())).toThrow(/large/i);
    expect(() => parseObserverMatch("{bad json", grant())).toThrow(/single JSON/i);
  });
});
