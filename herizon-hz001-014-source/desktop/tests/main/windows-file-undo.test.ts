import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import {
  parseFileTransactionReceipt,
  parseFileTransactionRequest,
  parseFileUndoRequest
} from "../../src/shared/file-transaction-contracts";
import { parseFileUndoExecutionGrant } from "../../src/main/windows-file-undo";

const NOW = Date.parse("2026-09-07T14:00:05.000Z");
const SOURCE_BINDING = "270eb9fe01fbbda0de4f6591abfe72e3cc8e68858edee0f0738760b314954c51";
const DESTINATION_BINDING = "1eb54b670f19cbc1b2ca569e370dfd8983995173abcd423abd25f06e866e889d";

function copyGrant() {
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
      precondition: {
        sha256: "a".repeat(64), bytes: 7, mtime_ns: "1788773340000000000",
        file_identity: "fs:1:2"
      }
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
  const parsedRequest = parseFileTransactionRequest(request);
  const parsedUndo = parseFileUndoRequest(undo);
  const appliedReceipt = {
    schema_version: "herizon.files.receipt/v1",
    transaction_id: "transaction-0001", task_id: "task-0001",
    request_digest: parsedRequest.digest, capability_id: "files.transaction",
    effect_state: "applied", operation: "copy",
    source_postcondition: { ...request.source.precondition },
    destination_postcondition: {
      sha256: "a".repeat(64), bytes: 7, mtime_ns: "1788773340000000001",
      file_identity: "fs:2:20"
    },
    verification: "PASS", error_code: null
  };
  return {
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo, undo_digest: parsedUndo.digest,
    request, request_digest: parsedRequest.digest,
    applied_receipt: appliedReceipt,
    roots: [
      {
        root_id: "project:source", root_path: "E:\\source",
        root_binding_digest: SOURCE_BINDING, file_identity: "fs:1:1"
      },
      {
        root_id: "project:destination", root_path: "F:\\destination",
        root_binding_digest: DESTINATION_BINDING, file_identity: "fs:2:1"
      }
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

function refreshLineage(value: ReturnType<typeof copyGrant>): void {
  const request = parseFileTransactionRequest(value.request);
  value.request_digest = request.digest;
  value.applied_receipt.request_digest = request.digest;
  value.applied_receipt.transaction_id = request.transaction_id;
  value.applied_receipt.task_id = request.task_id;
  value.applied_receipt.operation = request.operation;
  parseFileTransactionReceipt(value.applied_receipt, request);
  value.undo_digest = parseFileUndoRequest(value.undo).digest;
}

function renameGrant() {
  const value = copyGrant();
  value.request.operation = "rename";
  value.request.authority.root_ids = ["project:source"];
  value.request.destination.root_id = "project:source";
  value.request.destination.root_binding_digest = SOURCE_BINDING;
  value.request.destination.document_ref = "drafts/renamed.txt";
  value.undo.authority.root_ids = ["project:source"];
  value.roots = [value.roots[0]];
  value.destination_path = "E:\\source\\drafts\\renamed.txt";
  value.destination_parent_components = [
    { document_ref: "drafts", kind: "directory", file_identity: "fs:1:10" }
  ];
  value.applied_receipt.source_postcondition = null as never;
  value.applied_receipt.destination_postcondition.file_identity = "fs:1:2";
  refreshLineage(value);
  return value;
}

function moveGrant() {
  const value = copyGrant();
  value.request.operation = "move";
  value.move_mode = "saga";
  value.applied_receipt.source_postcondition = null as never;
  refreshLineage(value);
  return value;
}

describe("Windows file undo execution grant", () => {
  it("accepts exact active copy, move, and rename grants emitted from durable lineage", () => {
    const copy = parseFileUndoExecutionGrant(copyGrant(), { nowMs: NOW });
    expect(copy.request.operation).toBe("copy");
    expect(copy.undo.transaction_id).toBe(copy.request.transaction_id);
    expect(copy.source_path).toBe("E:\\source\\drafts\\proposal.txt");
    expect(copy.source_parent_components).toEqual([
      { document_ref: "drafts", kind: "directory", file_identity: "fs:1:10" }
    ]);

    const rename = parseFileUndoExecutionGrant(renameGrant(), { nowMs: NOW });
    expect(rename.request.operation).toBe("rename");
    expect(rename.roots).toHaveLength(1);
    expect(rename.destination_path).toBe("E:\\source\\drafts\\renamed.txt");

    const move = parseFileUndoExecutionGrant(moveGrant(), { nowMs: NOW });
    expect(move.request.operation).toBe("move");
    expect(move.roots).toHaveLength(2);
  });

  it("rejects an undo move mode forged against registered root volumes", () => {
    const value = moveGrant();
    value.move_mode = "atomic";
    expect(() => parseFileUndoExecutionGrant(value, { nowMs: NOW })).toThrow(/move_mode/);
    const copy = copyGrant();
    copy.move_mode = "saga";
    expect(() => parseFileUndoExecutionGrant(copy, { nowMs: NOW })).toThrow(/move_mode/);
  });

  it("rejects untrusted, mismatched, unsupported, and non-applied lineage", () => {
    const untrustedRequest = copyGrant();
    untrustedRequest.request.requester.id = "other-ui";
    refreshLineage(untrustedRequest);
    expect(() => parseFileUndoExecutionGrant(untrustedRequest, { nowMs: NOW })).toThrow(/trusted/i);

    const differentAuthority = copyGrant();
    differentAuthority.undo.authority.reference = "authority:other";
    refreshLineage(differentAuthority);
    expect(() => parseFileUndoExecutionGrant(differentAuthority, { nowMs: NOW })).toThrow(/authority/i);

    const wrongTransaction = copyGrant();
    wrongTransaction.undo.transaction_id = "transaction-other";
    refreshLineage(wrongTransaction);
    expect(() => parseFileUndoExecutionGrant(wrongTransaction, { nowMs: NOW })).toThrow(/lineage/i);

    const failed = copyGrant();
    Object.assign(failed.applied_receipt, {
      effect_state: "failed", source_postcondition: null,
      destination_postcondition: null, verification: "FAIL",
      error_code: "NATIVE_HELPER_FAILED"
    });
    expect(() => parseFileUndoExecutionGrant(failed, { nowMs: NOW })).toThrow(/applied/i);

    expect(() => parseFileUndoExecutionGrant(
      { ...copyGrant(), undo_digest: "f".repeat(64) }, { nowMs: NOW }
    )).toThrow(/digest/i);
  });

  it("accepts the exact one-root private edit undo grant", () => {
    const value: any = copyGrant();
    value.request.operation = "edit";
    value.request.destination = null;
    value.request.edit = { encoding: "utf-8", old: "before", new: "after" };
    value.request.source.precondition = {
      ...value.request.source.precondition,
      sha256: createHash("sha256").update("before").digest("hex"), bytes: 6
    };
    value.request.authority.root_ids = ["project:source"];
    value.undo.authority.root_ids = ["project:source"];
    value.roots = [value.roots[0]];
    value.destination_path = null;
    value.destination_parent_components = [];
    value.applied_receipt.source_postcondition = {
      sha256: createHash("sha256").update("after").digest("hex"), bytes: 5,
      mtime_ns: "1788773340000000001", file_identity: "fs:2:20"
    };
    value.applied_receipt.destination_postcondition = null;
    refreshLineage(value);
    const parsed = parseFileUndoExecutionGrant(value, { nowMs: NOW });
    expect(parsed.request.operation).toBe("edit");
    expect(parsed.roots).toHaveLength(1);
    expect(parsed.destination_path).toBeNull();
    expect(parsed.destination_parent_components).toEqual([]);
  });

  it("rejects coordinated path substitution and malformed parent evidence", () => {
    const redirected = copyGrant();
    redirected.roots[0].root_path = "E:\\other";
    redirected.source_path = "E:\\other\\drafts\\proposal.txt";
    expect(() => parseFileUndoExecutionGrant(redirected, { nowMs: NOW })).toThrow(/binding/i);

    for (const mutate of [
      (value: ReturnType<typeof copyGrant>) => { value.source_path = "E:\\source\\other.txt"; },
      (value: ReturnType<typeof copyGrant>) => { value.destination_path = "F:\\escape\\proposal-copy.txt"; },
      (value: ReturnType<typeof copyGrant>) => { value.roots[0].root_path = "E:\\source\\folder\\.."; },
      (value: ReturnType<typeof copyGrant>) => { value.source_parent_components[0].document_ref = "other"; },
      (value: ReturnType<typeof copyGrant>) => { value.destination_parent_components[0].kind = "file"; },
      (value: ReturnType<typeof copyGrant>) => { value.source_parent_components[0].file_identity = "bad identity"; },
      (value: ReturnType<typeof copyGrant>) => { (value as any).native_helper = "cmd.exe"; }
    ]) {
      const value = copyGrant();
      mutate(value);
      expect(() => parseFileUndoExecutionGrant(value, { nowMs: NOW })).toThrow();
    }
  });

  it("rejects inactive, overlong, and noncanonical grant timestamps", () => {
    expect(() => parseFileUndoExecutionGrant(copyGrant(), {
      nowMs: Date.parse("2026-09-07T13:59:59.999Z")
    })).toThrow(/active/i);
    expect(() => parseFileUndoExecutionGrant(copyGrant(), {
      nowMs: Date.parse("2026-09-07T14:00:10.001Z")
    })).toThrow(/expired/i);

    const overlong = copyGrant();
    overlong.expires_at = "2026-09-07T14:00:10.001Z";
    expect(() => parseFileUndoExecutionGrant(overlong, { nowMs: NOW })).toThrow(/lifetime/i);

    const invalid = copyGrant();
    invalid.issued_at = "2026-02-30T14:00:00.000Z";
    expect(() => parseFileUndoExecutionGrant(invalid, { nowMs: NOW })).toThrow(/issued_at/i);
  });
});
