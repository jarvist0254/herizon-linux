import { describe, expect, it, vi } from "vitest";
import {
  WindowsActionService,
  operatorActionProposal,
  parseActionProposal
} from "../../src/main/windows-action-service";
import type {
  ActionExecutionDependencies,
  DurableAction,
  ExecutionGrant
} from "../../src/main/windows-action-executor";
import { parseActionRequest } from "../../src/shared/action-contracts";


function proposal() {
  return {
    schema_version: "herizon.action-proposal/v1" as const,
    request_key: "open-proposal-0001",
    objective: "Open the selected proposal",
    requester: { kind: "operator_ui" as const, id: "desktop-main" },
    conversation_id: "conversation-0001",
    project_id: "project:fixture",
    selection_id: "selection-0001",
    app_id: "windows.notepad",
    timeout_ms: 5000
  };
}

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
      file_identity: "fs:1:2"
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

describe("Windows action gateway service", () => {
  it("strictly accepts public proposals without native or server authority fields", () => {
    expect(parseActionProposal(proposal())).toEqual(proposal());
    for (const [field, value] of [
      ["task_id", "forged"], ["document_path", "C:/secret"], ["executable", "cmd.exe"]
    ]) {
      expect(() => parseActionProposal({ ...proposal(), [field]: value })).toThrow(/fields/i);
    }
    expect(() => parseActionProposal({
      ...proposal(), requester: { kind: "operator_ui", id: "desktop-main", authority: "forged" }
    })).toThrow(/fields/i);
    expect(() => operatorActionProposal({
      ...proposal(), requester: { kind: "main_model", id: "selected-model" }
    })).toThrow(/trusted operator UI/i);
    expect(() => operatorActionProposal({
      ...proposal(), requester: { kind: "team_member", id: "member-01" }
    })).toThrow(/trusted operator UI/i);
  });

  it("uses the prepared server grant and persists executing and receipt through the gateway", async () => {
    const calls: Array<{ path: string; init?: RequestInit }> = [];
    const gateway = {
      request: vi.fn(async (path: string, init?: RequestInit) => {
        calls.push({ path, init });
        if (path === "/v1/goals/actions/prepare") {
          return { task: { id: "task-0001" }, action: {
            task_id: "task-0001", action_id: "action-0001",
            request_sha256: grant().request_digest, state: "prepared", receipt: null
          }, execution_grant: grant() };
        }
        if (path.endsWith("/executing")) return {
          task_id: "task-0001", action_id: "action-0001",
          request_sha256: grant().request_digest, state: "executing", receipt: null,
          execution_claimed: true
        };
        if (path.endsWith("/receipt")) return {
          task_id: "task-0001", action_id: "action-0001",
          request_sha256: grant().request_digest, state: "observed", receipt: { verification: "PASS" }
        };
        throw new Error("unexpected path");
      })
    };
    const executeAction = vi.fn(async (
      value: unknown,
      dependencies: ActionExecutionDependencies
    ): Promise<DurableAction> => {
      const parsed = value as ExecutionGrant;
      expect(parsed.request.action_id).toBe("action-0001");
      await dependencies.markExecuting("task-0001", "action-0001", parsed.request_digest);
      await dependencies.postReceipt("task-0001", "action-0001", {
        schema_version: "herizon.action-receipt/v1",
        action_id: "action-0001",
        task_id: "task-0001",
        request_digest: parsed.request_digest,
        capability_id: "files.open",
        effect_state: "observed",
        observation: null,
        verification: "PASS",
        error_code: null
      });
      return {
        task_id: "task-0001", action_id: "action-0001",
        request_sha256: parsed.request_digest, state: "observed", receipt: null
      } as DurableAction & Record<string, unknown>;
    });
    const service = new WindowsActionService(gateway, {
      executeAction,
      now: () => "2026-09-07T09:29:59.000Z",
      revalidateDocument: async () => undefined,
      revalidateExecutable: async () => undefined,
      startObserver: async () => { throw new Error("unused"); },
      acquireLaunchLease: async () => { throw new Error("unused"); }
    });

    const result = await service.open(proposal());
    expect(result.action.state).toBe("observed");
    expect(executeAction).toHaveBeenCalledOnce();
    expect(calls.map((call) => call.path)).toEqual([
      "/v1/goals/actions/prepare",
      "/v1/goals/task-0001/actions/action-0001/executing",
      "/v1/goals/task-0001/actions/action-0001/receipt"
    ]);
    expect(JSON.parse(String(calls[0]!.init!.body))).toEqual(proposal());
    expect(JSON.parse(String(calls[1]!.init!.body))).toEqual({ request_digest: grant().request_digest });
  });

  it("rejects a forged or mismatched preparation response before execution", async () => {
    const executeAction = vi.fn();
    const gateway = {
      request: vi.fn(async () => ({
        task: { id: "task-other" }, action: {
          task_id: "task-0001", action_id: "action-0001",
          request_sha256: grant().request_digest, state: "prepared", receipt: null
        }, execution_grant: grant()
      }))
    };
    const service = new WindowsActionService(gateway, { executeAction });
    await expect(service.open(proposal())).rejects.toThrow(/task/i);
    expect(executeAction).not.toHaveBeenCalled();
  });

  it("returns an existing executing action without starting a second executor", async () => {
    const executeAction = vi.fn();
    const gateway = {
      request: vi.fn(async () => ({
        task: { id: "task-0001" }, action: {
          task_id: "task-0001", action_id: "action-0001",
          request_sha256: grant().request_digest, state: "executing", receipt: null
        }, execution_grant: grant()
      }))
    };
    const result = await new WindowsActionService(gateway, { executeAction }).open(proposal());
    expect(result.action.state).toBe("executing");
    expect(executeAction).not.toHaveBeenCalled();
    expect(gateway.request).toHaveBeenCalledOnce();
  });

  it("returns a durable nonprepared replay without requiring a fresh execution grant", async () => {
    const executeAction = vi.fn();
    const gateway = {
      request: vi.fn(async () => ({
        task: {
          id: "task-0001",
          objective: proposal().objective,
          project_id: proposal().project_id,
          conversation_id: proposal().conversation_id
        },
        action: {
          task_id: "task-0001", action_id: "action-0001",
          request_sha256: grant().request_digest, state: "observed",
          request: grant().request,
          receipt: { verification: "PASS" }
        },
        execution_grant: null
      }))
    };

    const result = await new WindowsActionService(gateway, { executeAction }).open(proposal());

    expect(result.action.state).toBe("observed");
    expect(executeAction).not.toHaveBeenCalled();
    expect(gateway.request).toHaveBeenCalledOnce();
  });

  it("rejects a null-grant response unless it is bound to the exact durable proposal", async () => {
    const executeAction = vi.fn();
    const gateway = {
      request: vi.fn(async () => ({
        task: {
          id: "task-0001",
          objective: proposal().objective,
          project_id: proposal().project_id,
          conversation_id: proposal().conversation_id
        },
        action: {
          task_id: "task-0001", action_id: "action-0001",
          request_sha256: grant().request_digest, state: "prepared",
          request: grant().request, receipt: null
        },
        execution_grant: null
      }))
    };

    await expect(new WindowsActionService(gateway, { executeAction }).open(proposal()))
      .rejects.toThrow(/replay action state/i);
    expect(executeAction).not.toHaveBeenCalled();
  });
});
