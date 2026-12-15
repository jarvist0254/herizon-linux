import { readFileSync } from "node:fs";
import { EventEmitter } from "node:events";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";
import {
  ActionExecutionDependencies,
  ExecutionGrant,
  ObserverMatch,
  executeWindowsAction,
  parseExecutionGrant,
  spawnRegisteredApplication
} from "../../src/main/windows-action-executor";
import { parseActionRequest } from "../../src/shared/action-contracts";


const fixtureRoot = path.resolve(process.cwd(), "..", "tests", "fixtures", "herizon_actions", "v1");

function grant(): ExecutionGrant {
  const request = JSON.parse(readFileSync(path.join(fixtureRoot, "valid-files-open.json"), "utf8"));
  const parsed = parseActionRequest(request);
  return {
    schema_version: "herizon.execution-grant/v1",
    request,
    request_digest: parsed.digest,
    root_path: "E:\\fixture-root",
    document_path: "E:\\fixture-root\\approved\\proposal.txt",
    executable_path: "C:\\Windows\\System32\\notepad.exe",
    executable_sha256: request.target.executable_sha256,
    executable_precondition: {
      sha256: request.target.executable_sha256,
      bytes: 1024,
      mtime_ns: "1788773340000000000",
      file_identity: "fs:1:3"
    },
    root_binding_digest: request.target.root_binding_digest,
    app_binding_digest: request.target.app_binding_digest,
    issued_at: "2026-09-07T09:29:58.000Z",
    expires_at: "2026-09-07T09:30:03.000Z"
  };
}

function match(overrides: Partial<ObserverMatch> = {}): ObserverMatch {
  return {
    observedAt: "2026-09-07T09:30:00.000Z",
    appId: "windows.notepad",
    executableSha256: "3".repeat(64),
    processId: 4321,
    windowHandle: "0x1A2B",
    windowTitle: "proposal.txt - Notepad",
    documentRef: "approved/proposal.txt",
    matchMethod: "process_command_line_exact_path",
    windowFingerprint: "4".repeat(64),
    windowChange: "new_window",
    baselineWindowFingerprint: null,
    ...overrides
  };
}

function dependencies(options: {
  baseline?: ObserverMatch | null;
  after?: ObserverMatch | null;
  observerError?: Error;
  revalidateError?: Error;
  spawnAccepted?: boolean;
  persistedReceipt?: boolean;
  executingState?: string;
  nowValues?: string[];
} = {}) {
  const calls: string[] = [];
  const spawnApplication = vi.fn(async () => {
    calls.push("spawn");
    return options.spawnAccepted === false
      ? { accepted: false as const, errorCode: "SPAWN_REJECTED" }
      : { accepted: true as const, acceptedAt: "2026-09-07T09:29:59.100Z", processId: 4242 };
  });
  const deps: ActionExecutionDependencies = {
    now: () => options.nowValues?.shift() ?? "2026-09-07T09:29:59.000Z",
    revalidateDocument: async () => {
      calls.push("document");
      if (options.revalidateError) throw options.revalidateError;
    },
    revalidateExecutable: async () => { calls.push("executable"); },
    startObserver: async () => {
      calls.push("observer");
      if (options.observerError) throw options.observerError;
      return {
        baselineObservedAt: "2026-09-07T09:29:59.000Z",
        baselineMatch: options.baseline ?? null,
        observeAfterLaunch: async () => {
          calls.push("observe-after");
          return options.after === undefined ? match() : options.after;
        },
        close: async () => { calls.push("close"); }
      };
    },
    acquireLaunchLease: async () => {
      calls.push("lease-ready");
      return {
        launch: spawnApplication,
        close: async () => { calls.push("lease-close"); }
      };
    },
    markExecuting: async () => {
      calls.push("executing");
      return {
        state: options.executingState ?? "executing",
        receipt: null,
        execution_claimed: options.executingState === "executing" ? false : true
      };
    },
    postReceipt: async (_taskId, _actionId, receipt) => {
      calls.push("receipt:" + receipt.effect_state);
      return {
        state: receipt.effect_state,
        receipt: options.persistedReceipt === false ? null : receipt
      };
    }
  };
  return { deps, calls, spawnApplication };
}

describe("Windows action executor", () => {
  it("persists executing before one direct launch and returns only the durable PASS", async () => {
    const { deps, calls, spawnApplication } = dependencies();
    const result = await executeWindowsAction(grant(), deps);

    expect(result.state).toBe("observed");
    expect(result.receipt?.verification).toBe("PASS");
    expect(spawnApplication).toHaveBeenCalledOnce();
    expect(spawnApplication).toHaveBeenCalledWith();
    expect(calls.indexOf("lease-ready")).toBeLessThan(calls.indexOf("executing"));
    expect(calls.indexOf("executing")).toBeLessThan(calls.indexOf("spawn"));
    expect(calls).toContain("receipt:observed");
    expect(calls.at(-1)).toBe("close");
  });

  it("records an already-present exact document without launching", async () => {
    const { deps, spawnApplication } = dependencies({
      baseline: match({
        observedAt: "2026-09-07T09:29:59.000Z",
        windowChange: "already_present",
        baselineWindowFingerprint: "4".repeat(64)
      })
    });
    const result = await executeWindowsAction(grant(), deps);
    expect(result.state).toBe("already_present");
    expect(result.receipt?.observation?.launch_attempted_at).toBeNull();
    expect(spawnApplication).not.toHaveBeenCalled();
  });

  it("cancels before execution when validation or the observer is unavailable", async () => {
    const invalid = dependencies({ revalidateError: new Error("file changed") });
    expect((await executeWindowsAction(grant(), invalid.deps)).state).toBe("cancelled");
    expect(invalid.calls).not.toContain("executing");
    expect(invalid.spawnApplication).not.toHaveBeenCalled();

    const unavailable = dependencies({ observerError: new Error("observer unavailable") });
    expect((await executeWindowsAction(grant(), unavailable.deps)).state).toBe("cancelled");
    expect(unavailable.calls).not.toContain("executing");
    expect(unavailable.spawnApplication).not.toHaveBeenCalled();
  });

  it("distinguishes spawn failure from an accepted launch that cannot be proved", async () => {
    const rejected = dependencies({ spawnAccepted: false });
    expect((await executeWindowsAction(grant(), rejected.deps)).state).toBe("failed");

    const unproved = dependencies({ after: null });
    expect((await executeWindowsAction(grant(), unproved.deps)).state).toBe("uncertain");
  });

  it("does not relaunch a terminal durable action", async () => {
    const terminal = dependencies({ executingState: "uncertain" });
    const result = await executeWindowsAction(grant(), terminal.deps);
    expect(result.state).toBe("uncertain");
    expect(terminal.spawnApplication).not.toHaveBeenCalled();
    expect(terminal.calls).not.toContain("observe-after");
  });

  it("does not launch when another caller already owns the executing action", async () => {
    const replay = dependencies({ executingState: "executing" });
    const result = await executeWindowsAction(grant(), replay.deps);
    expect(result.state).toBe("executing");
    expect(replay.spawnApplication).not.toHaveBeenCalled();
  });

  it("rechecks expiry immediately before launch", async () => {
    const expired = dependencies({
      nowValues: ["2026-09-07T09:29:59.000Z", "2026-09-07T09:30:04.000Z"]
    });
    const result = await executeWindowsAction(grant(), expired.deps);
    expect(result.state).toBe("cancelled");
    expect(result.receipt?.error_code).toBe("GRANT_EXPIRED");
    expect(expired.spawnApplication).not.toHaveBeenCalled();
  });

  it("never returns a local PASS when durable receipt persistence does not confirm it", async () => {
    const refused = dependencies({ persistedReceipt: false });
    await expect(executeWindowsAction(grant(), refused.deps)).rejects.toThrow(/durable receipt/i);
  });

  it("rejects altered grants, native root escapes, and executable scripts", () => {
    const extra = { ...grant(), command: "cmd.exe" };
    expect(() => parseExecutionGrant(extra)).toThrow(/fields/i);
    expect(() => parseExecutionGrant({ ...grant(), document_path: "E:\\outside\\proposal.txt" })).toThrow(/root/i);
    expect(() => parseExecutionGrant({ ...grant(), executable_path: "C:\\temp\\launch.cmd" })).toThrow(/\.exe/i);
    expect(() => parseExecutionGrant({ ...grant(), request_digest: "9".repeat(64) })).toThrow(/digest/i);
  });

  it("spawns the registered executable directly with one literal document argument", async () => {
    const child = new EventEmitter() as EventEmitter & { pid?: number };
    child.pid = 4242;
    const spawn = vi.fn(() => {
      queueMicrotask(() => child.emit("spawn"));
      return child as never;
    });
    const document = "E:\\fixture-root\\approved\\proposal & final.txt";
    const result = await spawnRegisteredApplication(
      "C:\\Windows\\System32\\notepad.exe",
      document,
      { spawn, now: () => "2026-09-07T09:29:59.100Z", timeoutMs: 100 }
    );
    expect(result).toEqual({
      accepted: true,
      acceptedAt: "2026-09-07T09:29:59.100Z",
      processId: 4242
    });
    expect(spawn).toHaveBeenCalledWith(
      "C:\\Windows\\System32\\notepad.exe",
      [document],
      expect.objectContaining({
        shell: false,
        windowsVerbatimArguments: false,
        detached: false,
        stdio: "ignore"
      })
    );
    const launchOptions = spawn.mock.calls[0]?.[2];
    expect(launchOptions?.env?.SystemDrive).toBe(process.env.SystemDrive);
    expect(JSON.stringify(spawn.mock.calls)).not.toContain("cmd.exe");
  });

  it("reports a synchronous spawn error as definitely not launched", async () => {
    const child = new EventEmitter();
    const spawn = vi.fn(() => {
      queueMicrotask(() => child.emit("error", new Error("ENOENT")));
      return child as never;
    });
    await expect(spawnRegisteredApplication(
      "C:\\Windows\\System32\\notepad.exe",
      "E:\\fixture-root\\approved\\proposal.txt",
      { spawn, now: () => "2026-09-07T09:29:59.100Z", timeoutMs: 100 }
    )).resolves.toEqual({
      accepted: false,
      errorCode: "SPAWN_REJECTED",
      mayHaveLaunched: false
    });
  });
});
