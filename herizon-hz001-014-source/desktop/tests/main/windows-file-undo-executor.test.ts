import { createHash } from "node:crypto";
import { describe, expect, it, vi } from "vitest";
import {
  executeWindowsFileUndo,
  type FileUndoStepReceipt
} from "../../src/main/windows-file-undo-executor";
import { parseFileUndoExecutionGrant } from "../../src/main/windows-file-undo";
import {
  parseFileTransactionReceipt,
  parseFileTransactionRequest,
  parseFileUndoStepReceipt,
  parseFileUndoRequest
} from "../../src/shared/file-transaction-contracts";

const SOURCE_BINDING = "270eb9fe01fbbda0de4f6591abfe72e3cc8e68858edee0f0738760b314954c51";
const DESTINATION_BINDING = "1eb54b670f19cbc1b2ca569e370dfd8983995173abcd423abd25f06e866e889d";

function copyGrant() {
  const source = {
    sha256: "a".repeat(64), bytes: 7, mtime_ns: "1788773340000000000",
    file_identity: "fs:1:2"
  };
  const destination = {
    sha256: "a".repeat(64), bytes: 7, mtime_ns: "1788773340000000001",
    file_identity: "fs:2:20"
  };
  const request = {
    schema_version: "herizon.files.transaction/v1", transaction_id: "transaction-0001",
    task_id: "task-0001", request_key: "file-change-0001", capability_id: "files.transaction",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer",
      root_ids: ["project:source", "project:destination"], effect: "write_files"
    },
    operation: "copy",
    source: {
      root_id: "project:source", root_binding_digest: SOURCE_BINDING,
      document_ref: "drafts/proposal.txt", selection_id: "selection:fixture-0001",
      precondition: source
    },
    destination: {
      root_id: "project:destination", root_binding_digest: DESTINATION_BINDING,
      document_ref: "archive/proposal-copy.txt", policy: "refuse",
      precondition: { kind: "absent" }
    },
    edit: null, timeout_ms: 10_000
  };
  const undo = {
    schema_version: "herizon.files.undo/v1", undo_id: "undo-0001",
    transaction_id: "transaction-0001", task_id: "task-0001",
    request_key: "undo-file-change-0001",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer",
      root_ids: ["project:source", "project:destination"], effect: "write_files"
    },
    timeout_ms: 10_000
  };
  const requestDigest = parseFileTransactionRequest(request).digest;
  const undoDigest = parseFileUndoRequest(undo).digest;
  return {
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo,
    undo_digest: undoDigest,
    request,
    request_digest: requestDigest,
    applied_receipt: {
      schema_version: "herizon.files.receipt/v1",
      transaction_id: "transaction-0001", task_id: "task-0001",
      request_digest: requestDigest,
      capability_id: "files.transaction", effect_state: "applied", operation: "copy",
      source_postcondition: source, destination_postcondition: destination,
      verification: "PASS", error_code: null
    },
    roots: [
      { root_id: "project:source", root_path: "E:\\source", root_binding_digest: SOURCE_BINDING, file_identity: "fs:1:1" },
      { root_id: "project:destination", root_path: "F:\\destination", root_binding_digest: DESTINATION_BINDING, file_identity: "fs:2:1" }
    ],
    source_path: "E:\\source\\drafts\\proposal.txt",
    destination_path: "F:\\destination\\archive\\proposal-copy.txt",
    source_parent_components: [
      { document_ref: "drafts", kind: "directory", file_identity: "fs:1:10" }
    ],
    destination_parent_components: [
      { document_ref: "archive", kind: "directory", file_identity: "fs:2:10" }
    ],
    move_mode: null as "atomic" | "saga" | null,
    issued_at: "2026-09-07T14:00:00.000Z",
    expires_at: "2026-09-07T14:00:10.000Z"
  };
}

function moveGrant() {
  const value = copyGrant();
  value.request.operation = "move";
  value.move_mode = "saga";
  value.applied_receipt.operation = "move";
  value.applied_receipt.source_postcondition = null as never;
  const parsedRequest = parseFileTransactionRequest(value.request);
  value.request_digest = parsedRequest.digest;
  value.applied_receipt.request_digest = parsedRequest.digest;
  value.undo_digest = parseFileUndoRequest(value.undo).digest;
  return value;
}

function editGrant() {
  const value: any = copyGrant();
  const oldText = "before\n";
  const newText = "after\n";
  value.request.operation = "edit";
  value.request.destination = null;
  value.request.edit = { encoding: "utf-8", old: oldText, new: newText };
  value.request.source.precondition = {
    ...value.request.source.precondition,
    sha256: createHash("sha256").update(oldText).digest("hex"),
    bytes: Buffer.byteLength(oldText)
  };
  value.request.authority.root_ids = ["project:source"];
  value.undo.authority.root_ids = ["project:source"];
  value.roots = [value.roots[0]];
  value.destination_path = null;
  value.destination_parent_components = [];
  value.applied_receipt.operation = "edit";
  value.applied_receipt.source_postcondition = {
    sha256: createHash("sha256").update(newText).digest("hex"),
    bytes: Buffer.byteLength(newText),
    mtime_ns: "1788773340000000041",
    file_identity: "fs:1:41"
  };
  value.applied_receipt.destination_postcondition = null;
  const parsedRequest = parseFileTransactionRequest(value.request);
  value.request_digest = parsedRequest.digest;
  value.applied_receipt.request_digest = parsedRequest.digest;
  value.undo_digest = parseFileUndoRequest(value.undo).digest;
  return value;
}

describe("Windows native file undo executor", () => {
  it("fetches and validates edit checkpoint bytes before permitting restore", async () => {
    const grant = parseFileUndoExecutionGrant(editGrant(), {
      nowMs: Date.parse("2026-09-07T14:00:05.000Z")
    });
    const oldBytes = Buffer.from(grant.request.edit!.old, "utf8");
    const applied = grant.applied_receipt.source_postcondition!;
    const parsedRequest = parseFileTransactionRequest(grant.request);
    const parsedUndo = parseFileUndoRequest(grant.undo);
    const parsedApplied = parseFileTransactionReceipt(grant.applied_receipt, parsedRequest);
    const restored = {
      ...grant.request.source.precondition,
      mtime_ns: "1788773340000000042", file_identity: "fs:1:42"
    };
    const calls: string[] = [];
    const helper = {
      helperSessionId: "a".repeat(32),
      runStep: vi.fn(async (ordinal: number, stepKind: string, content?: Uint8Array) => {
        calls.push(`helper:${ordinal}:${stepKind}`);
        if (stepKind === "stage_checkpoint_restore") expect(Buffer.from(content!)).toEqual(oldBytes);
        const staged = { ...restored, file_identity: "fs:1:40" };
        return {
          ordinal, stepKind, verification: "CONFIRMED" as const,
          evidence: stepKind === "validate_owned_postimage"
            ? { source: applied, staged: null, backup: null }
            : stepKind === "stage_checkpoint_restore"
              ? { source: applied, staged, backup: null }
              : stepKind === "park_edit_postimage"
                ? { source: null, staged, backup: applied }
                : stepKind === "publish_checkpoint_restore"
                  ? { source: restored, staged: null, backup: applied }
                  : { source: restored, staged: null, backup: null }
        };
      }),
      close: vi.fn(async () => undefined)
    };

    const result = await executeWindowsFileUndo(grant, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: async () => helper,
      claimExecution: async () => ({
        state: "undoing", execution_claimed: true, execution_session: "s".repeat(43)
      }),
      readyStep: async (_grant, _session, ordinal, stepKind) => {
        calls.push(`ready:${ordinal}:${stepKind}`);
        return { state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43) };
      },
      fetchCheckpointMaterial: async (_grant, _session, token, ordinal) => {
        calls.push(`fetch:${ordinal}`);
        expect(token).toBe("1".repeat(43));
        return {
          schema_version: "herizon.files.checkpoint-material/v1",
          undo_digest: grant.undo_digest,
          ordinal,
          sha256: grant.request.source.precondition.sha256,
          bytes: oldBytes.byteLength,
          content_base64: oldBytes.toString("base64")
        };
      },
      permitStep: async (_grant, _session, _token, ordinal, stepKind) => {
        calls.push(`permit:${ordinal}:${stepKind}`);
        return { state: "running" };
      },
      recordStep: async (_grant, _session, _token, receipt) => {
        parseFileUndoStepReceipt(
          receipt, parsedUndo, parsedRequest, parsedApplied,
          { ordinal: receipt.ordinal, stepKind: receipt.step_kind }
        );
        calls.push(`record:${receipt.ordinal}:${receipt.step_kind}`);
      },
      observePostimage: async () => ({ source: restored, destination: null }),
      recordReceipt: async (_grant, _session, receipt) => receipt
    });

    expect(result).toMatchObject({ effect_state: "undone", source_postcondition: restored });
    expect(calls.indexOf("fetch:1")).toBeLessThan(
      calls.indexOf("permit:1:stage_checkpoint_restore")
    );
    expect(calls).toContain("helper:1:stage_checkpoint_restore");
    expect(calls.indexOf("record:3:publish_checkpoint_restore")).toBeLessThan(
      calls.indexOf("ready:4:remove_undo_backup")
    );
  });

  it("does not permit or dispatch edit restore when checkpoint material is invalid", async () => {
    const grant = parseFileUndoExecutionGrant(editGrant(), {
      nowMs: Date.parse("2026-09-07T14:00:05.000Z")
    });
    const permitStep = vi.fn(async () => ({ state: "running" }));
    const runStep = vi.fn(async (ordinal: number, stepKind: string) => ({
      ordinal, stepKind, verification: "CONFIRMED" as const,
      evidence: { source: grant.applied_receipt.source_postcondition, destination: null }
    }));
    const recordReceipt = vi.fn(async (_grant, _session, receipt) => receipt);

    await expect(executeWindowsFileUndo(grant, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: async () => ({
        helperSessionId: "b".repeat(32), runStep, close: async () => undefined
      }),
      claimExecution: async () => ({
        state: "undoing", execution_claimed: true, execution_session: "s".repeat(43)
      }),
      readyStep: async (_grant, _session, ordinal) => ({
        state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43)
      }),
      fetchCheckpointMaterial: async () => ({
        schema_version: "herizon.files.checkpoint-material/v1",
        undo_digest: grant.undo_digest,
        ordinal: 1,
        sha256: "f".repeat(64),
        bytes: 1,
        content_base64: "YQ=="
      }),
      permitStep,
      recordStep: async () => undefined,
      observePostimage: async () => { throw new Error("must not observe"); },
      recordReceipt
    })).rejects.toThrow(/checkpoint material/i);

    expect(permitStep).toHaveBeenCalledTimes(1);
    expect(runStep).toHaveBeenCalledTimes(1);
    expect(recordReceipt).not.toHaveBeenCalled();
  });
  it("records source publish before permitting owned destination removal for move", async () => {
    const grant = parseFileUndoExecutionGrant(moveGrant(), {
      nowMs: Date.parse("2026-09-07T14:00:05.000Z")
    });
    const destination = grant.applied_receipt.destination_postcondition!;
    const staged = {
      ...grant.request.source.precondition, file_identity: "fs:1:40"
    };
    const restored = {
      ...grant.request.source.precondition,
      mtime_ns: "1788773340000000042", file_identity: "fs:1:42"
    };
    const evidenceByStep = {
      validate_owned_postimage: { source: null, destination },
      stage_source_restore: { source: null, destination, staged },
      publish_source_restore: { source: restored, destination },
      remove_owned_destination: { source: restored, destination: null }
    };
    const calls: string[] = [];
    const helper = {
      helperSessionId: "8".repeat(32),
      runStep: vi.fn(async (ordinal: number, stepKind: keyof typeof evidenceByStep) => ({
        ordinal, stepKind, verification: "CONFIRMED" as const,
        evidence: evidenceByStep[stepKind]
      })),
      close: vi.fn(async () => undefined)
    };
    const result = await executeWindowsFileUndo(grant, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: async () => helper,
      claimExecution: async () => ({
        state: "undoing", execution_claimed: true, execution_session: "s".repeat(43)
      }),
      readyStep: async (_grant, _session, ordinal, stepKind) => {
        calls.push(`ready:${ordinal}:${stepKind}`);
        return { state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43) };
      },
      permitStep: async (_grant, _session, _token, ordinal, stepKind) => {
        calls.push(`permit:${ordinal}:${stepKind}`);
        return { state: "running" };
      },
      recordStep: async (_grant, _session, _token, receipt) => {
        calls.push(`record:${receipt.ordinal}:${receipt.step_kind}`);
      },
      observePostimage: async () => ({ source: restored, destination: null }),
      recordReceipt: async (_grant, _session, receipt) => receipt
    });
    expect(result).toMatchObject({ effect_state: "undone", source_postcondition: restored });
    expect(calls.indexOf("record:2:publish_source_restore")).toBeLessThan(
      calls.indexOf("ready:3:remove_owned_destination")
    );
  });

  it("never permits move destination removal when durable publish recording fails", async () => {
    const grant = parseFileUndoExecutionGrant(moveGrant(), {
      nowMs: Date.parse("2026-09-07T14:00:05.000Z")
    });
    const destination = grant.applied_receipt.destination_postcondition!;
    const restored = {
      ...grant.request.source.precondition,
      mtime_ns: "1788773340000000042", file_identity: "fs:1:42"
    };
    const permitStep = vi.fn(async () => ({ state: "running" }));
    const result = await executeWindowsFileUndo(grant, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: async () => ({
        helperSessionId: "9".repeat(32),
        runStep: async (ordinal, stepKind) => ({
          ordinal, stepKind, verification: "CONFIRMED",
          evidence: stepKind === "validate_owned_postimage"
            ? { source: null, destination }
            : stepKind === "stage_source_restore"
              ? { source: null, destination, staged: { ...restored, file_identity: "fs:1:40" } }
              : { source: restored, destination }
        }),
        close: async () => undefined
      }),
      claimExecution: async () => ({ state: "undoing", execution_claimed: true, execution_session: "s".repeat(43) }),
      readyStep: async (_grant, _session, ordinal) => ({ state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43) }),
      permitStep,
      recordStep: async (_grant, _session, _token, receipt) => {
        if (receipt.step_kind === "publish_source_restore") throw new Error("ledger unavailable");
      },
      observePostimage: async () => ({ source: restored, destination }),
      recordReceipt: async (_grant, _session, receipt) => receipt
    });
    expect(result).toMatchObject({ effect_state: "uncertain" });
    expect(permitStep).toHaveBeenCalledTimes(3);
  });
  it("consumes one exact permit for every copy undo step and records verified restoration", async () => {
    const grant = parseFileUndoExecutionGrant(copyGrant(), {
      nowMs: Date.parse("2026-09-07T14:00:05.000Z")
    });
    const source = grant.request.source.precondition;
    const destination = grant.applied_receipt.destination_postcondition!;
    const helper = {
      helperSessionId: "4".repeat(32),
      runStep: vi.fn(async (ordinal: number, stepKind: string) => ({
        ordinal,
        stepKind,
        verification: "CONFIRMED" as const,
        evidence: stepKind === "validate_owned_postimage"
          ? { source, destination }
          : { source, destination: null }
      })),
      close: vi.fn(async () => undefined)
    };
    const recorded: FileUndoStepReceipt[] = [];
    const calls: string[] = [];

    const result = await executeWindowsFileUndo(grant, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: async () => helper,
      claimExecution: async () => ({
        state: "undoing", execution_claimed: true, execution_session: "s".repeat(43)
      }),
      readyStep: async (_grant, _session, ordinal, stepKind) => {
        calls.push(`ready:${ordinal}:${stepKind}`);
        return { state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43) };
      },
      permitStep: async (_grant, _session, token, ordinal, stepKind) => {
        expect(token).toBe(String(ordinal).repeat(43));
        calls.push(`permit:${ordinal}:${stepKind}`);
        return { state: "running" };
      },
      recordStep: async (_grant, _session, token, receipt) => {
        expect(token).toBe(String(receipt.ordinal).repeat(43));
        calls.push(`record:${receipt.ordinal}:${receipt.step_kind}`);
        recorded.push(receipt);
      },
      observePostimage: async () => ({ source, destination: null }),
      recordReceipt: async (_grant, _session, receipt) => ({ state: "undone", receipt })
    });

    expect(result).toMatchObject({ state: "undone", receipt: { effect_state: "undone" } });
    expect(recorded.map((receipt) => receipt.step_kind)).toEqual([
      "validate_owned_postimage", "remove_destination", "verify_restored"
    ]);
    expect(calls).toEqual([
      "ready:0:validate_owned_postimage", "permit:0:validate_owned_postimage", "record:0:validate_owned_postimage",
      "ready:1:remove_destination", "permit:1:remove_destination", "record:1:remove_destination",
      "ready:2:verify_restored", "permit:2:verify_restored", "record:2:verify_restored"
    ]);
    expect(helper.close).toHaveBeenCalledOnce();
  });

  it("records an ownership conflict and requests no mutation permit", async () => {
    const grant = parseFileUndoExecutionGrant(copyGrant(), {
      nowMs: Date.parse("2026-09-07T14:00:05.000Z")
    });
    const changedDestination = {
      ...grant.applied_receipt.destination_postcondition!, sha256: "f".repeat(64)
    };
    const readyStep = vi.fn(async (_grant, _session, ordinal: number) => ({
      state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43)
    }));
    const helper = {
      helperSessionId: "5".repeat(32),
      runStep: vi.fn(async () => ({
        ordinal: 0,
        stepKind: "validate_owned_postimage" as const,
        verification: "CONFLICT" as const,
        evidence: { source: grant.request.source.precondition, destination: changedDestination }
      })),
      close: vi.fn(async () => undefined)
    };

    const result = await executeWindowsFileUndo(grant, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: async () => helper,
      claimExecution: async () => ({
        state: "undoing", execution_claimed: true, execution_session: "s".repeat(43)
      }),
      readyStep,
      permitStep: async () => ({ state: "running" }),
      recordStep: async () => undefined,
      observePostimage: async () => { throw new Error("must not observe after conflict"); },
      recordReceipt: async (_grant, _session, receipt) => receipt
    });

    expect(result).toMatchObject({
      effect_state: "undo_conflict",
      verification: "CONFLICT",
      destination_postcondition: changedDestination
    });
    expect(readyStep).toHaveBeenCalledOnce();
    expect(helper.runStep).toHaveBeenCalledOnce();
    expect(helper.close).toHaveBeenCalledOnce();
  });

  it("records uncertainty when a mutation step times out after dispatch", async () => {
    const grant = parseFileUndoExecutionGrant(copyGrant(), {
      nowMs: Date.parse("2026-09-07T14:00:05.000Z")
    });
    const source = grant.request.source.precondition;
    const destination = grant.applied_receipt.destination_postcondition!;
    const helper = {
      helperSessionId: "6".repeat(32),
      runStep: vi.fn(async (ordinal: number) => {
        if (ordinal === 1) throw new Error("step timeout");
        return {
          ordinal: 0,
          stepKind: "validate_owned_postimage" as const,
          verification: "CONFIRMED" as const,
          evidence: { source, destination }
        };
      }),
      close: vi.fn(async () => undefined)
    };
    const recordReceipt = vi.fn(async (_grant, _session, receipt) => receipt);

    const result = await executeWindowsFileUndo(grant, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: async () => helper,
      claimExecution: async () => ({
        state: "undoing", execution_claimed: true, execution_session: "s".repeat(43)
      }),
      readyStep: async (_grant, _session, ordinal) => ({
        state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43)
      }),
      permitStep: async () => ({ state: "running" }),
      recordStep: async () => undefined,
      observePostimage: async () => ({ source, destination: null }),
      recordReceipt
    });

    expect(result).toMatchObject({
      effect_state: "uncertain", verification: "UNCERTAIN",
      error_code: "NATIVE_UNDO_UNCERTAIN"
    });
    expect(recordReceipt).toHaveBeenCalledOnce();
    expect(helper.close).toHaveBeenCalledOnce();
  });

  it("durably records a proven conflict even when helper cleanup fails", async () => {
    const grant = parseFileUndoExecutionGrant(copyGrant(), {
      nowMs: Date.parse("2026-09-07T14:00:05.000Z")
    });
    const changedDestination = {
      ...grant.applied_receipt.destination_postcondition!, sha256: "e".repeat(64)
    };
    const recordReceipt = vi.fn(async (_grant, _session, receipt) => receipt);

    await expect(executeWindowsFileUndo(grant, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: async () => ({
        helperSessionId: "7".repeat(32),
        runStep: async () => ({
          ordinal: 0,
          stepKind: "validate_owned_postimage",
          verification: "CONFLICT",
          evidence: { source: grant.request.source.precondition, destination: changedDestination }
        }),
        close: async () => { throw new Error("cleanup failed"); }
      }),
      claimExecution: async () => ({
        state: "undoing", execution_claimed: true, execution_session: "s".repeat(43)
      }),
      readyStep: async () => ({
        state: "ready", permit_claimed: true, step_token: "0".repeat(43)
      }),
      permitStep: async () => ({ state: "running" }),
      recordStep: async () => undefined,
      observePostimage: async () => { throw new Error("must not observe after conflict"); },
      recordReceipt
    })).rejects.toMatchObject({ conflictRecorded: true });

    expect(recordReceipt).toHaveBeenCalledOnce();
    expect(recordReceipt.mock.calls[0]![2]).toMatchObject({
      effect_state: "undo_conflict", verification: "CONFLICT"
    });
  });
});
