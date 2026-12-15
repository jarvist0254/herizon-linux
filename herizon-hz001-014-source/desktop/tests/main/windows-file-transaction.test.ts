import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import { parseFileTransactionRequest } from "../../src/shared/file-transaction-contracts";
import {
  executeWindowsFileTransaction,
  parseFileTransactionExecutionGrant
} from "../../src/main/windows-file-transaction";

function grant() {
  const request = {
    schema_version: "herizon.files.transaction/v1", transaction_id: "transaction-0001",
    task_id: "task-0001", request_key: "file-change-0001", capability_id: "files.transaction",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: { reference: "authority:gateway-bearer", root_ids: ["project:source", "project:destination"], effect: "write_files" },
    operation: "copy",
    source: { root_id: "project:source", root_binding_digest: "1".repeat(64), document_ref: "drafts/proposal.txt", selection_id: "selection:fixture-0001", precondition: { sha256: "a".repeat(64), bytes: 7, mtime_ns: "1788773340000000000", file_identity: "fs:1:2" } },
    destination: { root_id: "project:destination", root_binding_digest: "2".repeat(64), document_ref: "proposal-copy.txt", policy: "refuse", precondition: { kind: "absent" } },
    edit: null, timeout_ms: 10_000
  };
  return {
    schema_version: "herizon.files.execution-grant/v1",
    request,
    request_digest: parseFileTransactionRequest(request).digest,
    roots: [
      { root_id: "project:source", root_path: "E:\\source", root_binding_digest: "1".repeat(64), file_identity: "fs:1:1" },
      { root_id: "project:destination", root_path: "F:\\destination", root_binding_digest: "2".repeat(64), file_identity: "fs:2:1" }
    ],
    source_path: "E:\\source\\drafts\\proposal.txt",
    destination_path: "F:\\destination\\proposal-copy.txt",
    source_components: [
      { document_ref: "drafts", kind: "directory", file_identity: "fs:1:10" },
      { document_ref: "drafts/proposal.txt", kind: "file", file_identity: "fs:1:2" }
    ],
    destination_components: [],
    move_mode: null as "atomic" | "saga" | null,
    issued_at: "2026-09-07T14:00:00.000Z",
    expires_at: "2026-09-07T14:00:10.000Z"
  };
}

describe("Windows file transaction execution grant", () => {
  it("accepts a collision-refusal move grant across registered roots", () => {
    const value = grant();
    value.request.operation = "move";
    value.move_mode = "saga";
    value.request_digest = parseFileTransactionRequest(value.request).digest;
    expect(parseFileTransactionExecutionGrant(value, {
      nowMs: Date.parse("2026-09-07T14:00:05.000Z")
    }).request.operation).toBe("move");
  });

  it("rejects forged move modes and non-move mode claims", () => {
    const forgedMove = grant();
    forgedMove.request.operation = "move";
    forgedMove.move_mode = "atomic";
    forgedMove.request_digest = parseFileTransactionRequest(forgedMove.request).digest;
    expect(() => parseFileTransactionExecutionGrant(forgedMove, {
      nowMs: Date.parse("2026-09-07T14:00:05.000Z")
    })).toThrow(/move_mode/);

    const forgedCopy = grant();
    forgedCopy.move_mode = "saga";
    expect(() => parseFileTransactionExecutionGrant(forgedCopy, {
      nowMs: Date.parse("2026-09-07T14:00:05.000Z")
    })).toThrow(/move_mode/);
  });

  it("binds exact native paths to the canonical request and registered roots", () => {
    const parsed = parseFileTransactionExecutionGrant(grant(), { nowMs: Date.parse("2026-09-07T14:00:05.000Z") });
    expect(parsed.request_digest).toBe(parseFileTransactionRequest(grant().request).digest);
    expect(parsed.source_path).toBe("E:\\source\\drafts\\proposal.txt");
    expect(parsed.roots).toHaveLength(2);
  });

  it("rejects path, root, digest, and lifetime substitution", () => {
    for (const mutate of [
      (value: any) => { value.source_path = "E:\\source\\other.txt"; },
      (value: any) => { value.destination_path = "F:\\escape\\proposal-copy.txt"; },
      (value: any) => { value.roots[1].root_binding_digest = "3".repeat(64); },
      (value: any) => { value.source_components[0].file_identity = "fs:1:999"; value.source_components[0].document_ref = "other"; },
      (value: any) => { value.request_digest = "f".repeat(64); },
      (value: any) => { value.expires_at = "2026-09-07T14:00:11.000Z"; },
      (value: any) => { value.roots[0].root_path = "E:\\source\\folder\\.."; },
      (value: any) => { value.native_helper = "cmd.exe"; }
    ]) {
      const value = grant(); mutate(value);
      expect(() => parseFileTransactionExecutionGrant(value, { nowMs: Date.parse("2026-09-07T14:00:05.000Z") })).toThrow();
    }
  });

  it("rejects a final source component identity that differs from the source precondition", () => {
    const value = grant();
    value.source_components[value.source_components.length - 1].file_identity = "fs:1:999";

    expect(() => parseFileTransactionExecutionGrant(
      value, { nowMs: Date.parse("2026-09-07T14:00:05.000Z") }
    )).toThrow(/source precondition/);
  });

  it("rejects a grant that is expired at the observation time", () => {
    expect(() => parseFileTransactionExecutionGrant(
      grant(), { nowMs: Date.parse("2026-09-07T14:00:10.001Z") }
    )).toThrow(/expired/);
  });

  it("rejects a source larger than the native slice bound", () => {
    const value = grant();
    value.request.source.precondition.bytes = 1_048_577;
    value.request_digest = parseFileTransactionRequest(value.request).digest;
    expect(() => parseFileTransactionExecutionGrant(
      value, { nowMs: Date.parse("2026-09-07T14:00:05.000Z") }
    )).toThrow(/1 MiB/);
  });

  it("accepts the exact one-root private edit grant", () => {
    const value: any = grant();
    value.request.operation = "edit";
    value.request.destination = null;
    value.request.edit = { encoding: "utf-8", old: "before", new: "after" };
    value.request.source.precondition.sha256 = createHash("sha256").update("before").digest("hex");
    value.request.source.precondition.bytes = 6;
    value.request.authority.root_ids = ["project:source"];
    value.roots = [value.roots[0]];
    value.destination_path = null;
    value.destination_components = [];
    value.request_digest = parseFileTransactionRequest(value.request).digest;
    expect(parseFileTransactionExecutionGrant(
      value, { nowMs: Date.parse("2026-09-07T14:00:05.000Z") }
    ).request.operation).toBe("edit");
  });

  it("permits each copy step immediately before execution and observes the postimage independently", async () => {
    const value = grant();
    const source = value.request.source.precondition;
    const staged = { ...source, mtime_ns: "1788773340000000001", file_identity: "fs:2:20" };
    const destination = { ...source, mtime_ns: staged.mtime_ns, file_identity: staged.file_identity };
    const helper = {
      helperSessionId: "4".repeat(32),
      runStep: vi.fn(async (ordinal: number, kind: string) => ({
        ordinal,
        stepKind: kind,
        evidence: kind === "validate_source" ? { source }
          : kind === "copy_stage" ? { staged }
            : { destination }
      })),
      close: vi.fn(async () => undefined)
    };
    const executionSession = "s".repeat(43);
    const calls: string[] = [];
    const result = await executeWindowsFileTransaction(value, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: vi.fn(async () => helper),
      claimExecution: vi.fn(async () => ({
        state: "executing", execution_claimed: true,
        execution_session: executionSession
      })),
      readyStep: vi.fn(async (_grant, session, ordinal, kind) => {
        expect(session).toBe(executionSession);
        calls.push(`ready:${ordinal}:${kind}`);
        return { state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43) };
      }),
      permitStep: vi.fn(async (_grant, session, token, ordinal, kind) => {
        expect(session).toBe(executionSession);
        expect(token).toBe(String(ordinal).repeat(43));
        calls.push(`permit:${ordinal}:${kind}`);
        return { state: "running" };
      }),
      recordStep: vi.fn(async (_grant, _session, _token, receipt) => {
        calls.push(`record:${receipt.ordinal}:${receipt.step_kind}`);
      }),
      observePostimage: vi.fn(async () => {
        calls.push("observe");
        return { source, destination };
      }),
      recordReceipt: vi.fn(async (_grant, session, receipt) => {
        expect(session).toBe(executionSession);
        return { state: "applied", receipt };
      })
    });

    expect(result.state).toBe("applied");
    expect(helper.runStep.mock.calls).toEqual([
      [0, "validate_source"], [1, "copy_stage"], [2, "publish_destination"]
    ]);
    expect(calls).toEqual([
      "ready:0:validate_source", "permit:0:validate_source", "record:0:validate_source",
      "ready:1:copy_stage", "permit:1:copy_stage", "record:1:copy_stage",
      "ready:2:publish_destination", "permit:2:publish_destination", "record:2:publish_destination",
      "ready:3:verify_postimage", "permit:3:verify_postimage", "observe",
      "record:3:verify_postimage"
    ]);
    expect(helper.close).toHaveBeenCalledOnce();
  });

  it("does not record success when independent postimage evidence differs from the helper", async () => {
    const value = grant();
    const source = value.request.source.precondition;
    const destination = { ...source, file_identity: "fs:2:20" };
    const helper = {
      helperSessionId: "4".repeat(32),
      runStep: vi.fn(async (ordinal: number, kind: string) => ({
        ordinal, stepKind: kind,
        evidence: kind === "validate_source" ? { source }
          : kind === "copy_stage" ? { staged: destination }
            : { destination }
      })),
      close: vi.fn(async () => undefined)
    };
    const recordReceipt = vi.fn(async () => ({ state: "applied" }));
    await expect(executeWindowsFileTransaction(value, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: async () => helper,
      claimExecution: async () => ({
        state: "executing", execution_claimed: true,
        execution_session: "s".repeat(43)
      }),
      readyStep: async (_grant, _session, ordinal) => ({
        state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43)
      }),
      permitStep: async () => ({ state: "running" }),
      recordStep: async () => undefined,
      observePostimage: async () => ({
        source,
        destination: { ...destination, sha256: "f".repeat(64) }
      }),
      recordReceipt
    })).rejects.toThrow(/Independent/);
    expect(recordReceipt).not.toHaveBeenCalled();
    expect(helper.close).toHaveBeenCalledOnce();
  });

  it("does not permit rename until exact checkpoint bytes are durably recorded", async () => {
    const value = grant();
    value.request.operation = "rename";
    value.request.destination!.root_id = value.request.source.root_id;
    value.request.destination!.root_binding_digest = value.request.source.root_binding_digest;
    value.request.destination!.document_ref = "drafts/proposal-renamed.txt";
    value.destination_path = "E:\\source\\drafts\\proposal-renamed.txt";
    value.destination_components = [value.source_components[0]];
    value.request_digest = parseFileTransactionRequest(value.request).digest;
    const source = value.request.source.precondition;
    const contentBase64 = Buffer.from("content", "utf8").toString("base64");
    const helper = {
      helperSessionId: "4".repeat(32),
      runStep: vi.fn(async (ordinal: number, kind: string) => ({
        ordinal, stepKind: kind, evidence: { source },
        ...(kind === "checkpoint_source" ? { contentBase64 } : {})
      })),
      close: vi.fn(async () => undefined)
    };
    const permitStep = vi.fn(async () => ({ state: "running" }));
    const recordStep = vi.fn(async () => undefined);
    const recordCheckpoint = vi.fn(async () => {
      throw new Error("checkpoint vault unavailable");
    });
    await expect(executeWindowsFileTransaction(value, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: async () => helper,
      claimExecution: async () => ({
        state: "executing", execution_claimed: true,
        execution_session: "s".repeat(43)
      }),
      readyStep: async (_grant, _session, ordinal) => ({
        state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43)
      }),
      permitStep,
      recordCheckpoint,
      recordStep,
      observePostimage: async () => ({ source: null, destination: source }),
      recordReceipt: async () => ({ state: "applied" })
    })).rejects.toThrow(/checkpoint vault unavailable/);
    expect(helper.runStep.mock.calls).toEqual([
      [0, "validate_source"], [1, "checkpoint_source"]
    ]);
    expect(recordCheckpoint).toHaveBeenCalledWith(
      expect.anything(), "s".repeat(43), "1".repeat(43), 1, contentBase64
    );
    expect(permitStep).toHaveBeenCalledTimes(2);
    expect(recordStep).toHaveBeenCalledTimes(1);
    expect(helper.close).toHaveBeenCalledOnce();
  });

  it("runs move checkpoint, publish, and source removal in durable order", async () => {
    const value = grant();
    value.request.operation = "move";
    value.move_mode = "saga";
    value.request_digest = parseFileTransactionRequest(value.request).digest;
    const source = value.request.source.precondition;
    const destination = { ...source, file_identity: "fs:2:20" };
    const contentBase64 = Buffer.from("content", "utf8").toString("base64");
    const helper = {
      helperSessionId: "5".repeat(32),
      runStep: vi.fn(async (ordinal: number, kind: string) => ({
        ordinal,
        stepKind: kind,
        evidence: kind === "copy_stage"
          ? { staged: destination }
          : kind === "publish_destination"
            ? { destination }
            : kind === "remove_source"
              ? { source: null }
              : { source },
        ...(kind === "checkpoint_source" ? { contentBase64 } : {})
      })),
      close: vi.fn(async () => undefined)
    };
    const events: string[] = [];
    await executeWindowsFileTransaction(value, {
      nowMs: () => Date.parse("2026-09-07T14:00:05.000Z"),
      startHelper: async () => helper,
      claimExecution: async () => ({
        state: "executing", execution_claimed: true, execution_session: "s".repeat(43)
      }),
      readyStep: async (_grant, _session, ordinal, kind) => {
        events.push(`ready:${kind}`);
        return { state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43) };
      },
      permitStep: async (_grant, _session, _token, _ordinal, kind) => {
        events.push(`permit:${kind}`);
        return { state: "running" };
      },
      recordCheckpoint: async () => { events.push("checkpoint:stored"); },
      recordStep: async (_grant, _session, _token, receipt) => {
        events.push(`record:${receipt.step_kind}`);
      },
      observePostimage: async () => ({ source: null, destination }),
      recordReceipt: async (_grant, _session, receipt) => receipt
    });
    expect(helper.runStep.mock.calls).toEqual([
      [0, "validate_source"],
      [1, "checkpoint_source"],
      [2, "copy_stage"],
      [3, "publish_destination"],
      [4, "remove_source"]
    ]);
    expect(events.indexOf("checkpoint:stored")).toBeLessThan(events.indexOf("permit:copy_stage"));
    expect(events.indexOf("record:publish_destination")).toBeLessThan(
      events.indexOf("permit:remove_source")
    );
    expect(events.at(-1)).toBe("record:verify_postimage");
  });
});
