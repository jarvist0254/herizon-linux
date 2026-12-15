import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import {
  parseFileTransactionReceipt,
  parseFileTransactionRequest,
  parseFileUndoReceipt,
  parseFileUndoRequest,
  parseFileUndoStepReceipt
} from "../../src/shared/file-transaction-contracts";

function request() {
  return {
    schema_version: "herizon.files.transaction/v1", transaction_id: "transaction-0001",
    task_id: "task-0001", request_key: "file-change-0001",
    capability_id: "files.transaction", requester: { kind: "operator_ui", id: "desktop-main" },
    authority: { reference: "authority:gateway-bearer", root_ids: ["project:fixture"], effect: "write_files" },
    operation: "copy",
    source: {
      root_id: "project:fixture", root_binding_digest: "1".repeat(64),
      document_ref: "drafts/proposal.txt", selection_id: "selection:fixture-0001",
      precondition: { sha256: "a".repeat(64), bytes: 7, mtime_ns: "1788773340000000000", file_identity: "fs:1:2" }
    },
    destination: {
      root_id: "project:fixture", root_binding_digest: "1".repeat(64),
      document_ref: "archive/proposal.txt", policy: "refuse", precondition: { kind: "absent" }
    },
    edit: null, timeout_ms: 10_000
  };
}

function undoRequest() {
  return {
    schema_version: "herizon.files.undo/v1", undo_id: "undo-0001",
    transaction_id: "transaction-0001", task_id: "task-0001",
    request_key: "undo-file-change-0001",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: { reference: "authority:gateway-bearer", root_ids: ["project:fixture"], effect: "write_files" },
    timeout_ms: 10_000
  };
}

function appliedCopyReceipt(parsedRequest: ReturnType<typeof parseFileTransactionRequest>) {
  return {
    schema_version: "herizon.files.receipt/v1",
    transaction_id: parsedRequest.transaction_id, task_id: parsedRequest.task_id,
    request_digest: parsedRequest.digest, capability_id: "files.transaction",
    effect_state: "applied", operation: "copy",
    source_postcondition: parsedRequest.source.precondition,
    destination_postcondition: {
      sha256: "a".repeat(64), bytes: 7, mtime_ns: "1788773340000000001", file_identity: "fs:1:9"
    },
    verification: "PASS", error_code: null
  };
}

describe("file transaction contract", () => {
  it("matches the Python canonical digest and copies nested input", () => {
    const value = request(); const parsed = parseFileTransactionRequest(value);
    expect(parsed.digest).toBe("0365c65e1e8b508be104a26b9c594c805230f7ed2411ace9b19f06791890491d");
    expect(parsed.toPublicObject()).toEqual(value);
    value.source.precondition.sha256 = "f".repeat(64);
    expect(parsed.toPublicObject().source.precondition.sha256).toBe("a".repeat(64));
  });

  it("matches Python v1 semantics for edit, move, and exact replacement", () => {
    const edit = request() as any;
    edit.operation = "edit"; edit.destination = null;
    edit.edit = { encoding: "utf-8", old: "line one\n", new: "line two\n" };
    edit.source.precondition.sha256 = createHash("sha256").update(edit.edit.old).digest("hex");
    edit.source.precondition.bytes = Buffer.byteLength(edit.edit.old);
    expect(parseFileTransactionRequest(edit).operation).toBe("edit");

    const move = request() as any;
    move.operation = "move";
    expect(parseFileTransactionRequest(move).operation).toBe("move");

    const replace = request() as any;
    replace.destination.policy = "replace";
    replace.destination.precondition = {
      kind: "present",
      file: { sha256: "b".repeat(64), bytes: 3, mtime_ns: "1788773340000000001", file_identity: "fs:1:3" }
    };
    expect(parseFileTransactionRequest(replace).destination?.policy).toBe("replace");
  });

  it("rejects malformed mutation shapes", () => {
    for (const mutate of [
      (value: any) => { value.operation = "edit"; value.destination = null; value.edit = { encoding: "utf-16", old: "a", new: "b" }; },
      (value: any) => { value.destination.policy = "replace"; value.destination.precondition = { kind: "absent" }; },
      (value: any) => { value.source.document_ref = "C:escape.txt"; },
      (value: any) => { value.destination.precondition.native_path = "E:\\secret"; },
      (value: any) => { value.authority.root_ids = ["project:fixture", "project:fixture"]; },
      (value: any) => { value.operation = "edit"; value.destination = null; value.edit = { encoding: "utf-8", old: "a", new: "bad\uD800" }; }
    ]) {
      const value = request(); mutate(value);
      expect(() => parseFileTransactionRequest(value)).toThrow();
    }
  });

  it("allows rename only inside one held parent", () => {
    const value = request(); value.operation = "rename";
    value.destination.document_ref = "drafts/renamed.txt";
    expect(parseFileTransactionRequest(value).operation).toBe("rename");
    value.destination.document_ref = "other/renamed.txt";
    expect(() => parseFileTransactionRequest(value)).toThrow(/same parent/);
  });

  it("parses immutable undo requests with the Python canonical digest", () => {
    const value = undoRequest();
    const parsed = parseFileUndoRequest(value);
    expect(parsed.digest).toBe("ae259ccfcb288f9ae42a14f2a7c981b8a20af3c83a1e24f1cd6299952da3ecbe");
    expect(parsed.toPublicObject()).toEqual(value);

    value.authority.root_ids[0] = "project:changed";
    expect(parsed.toPublicObject().authority.root_ids).toEqual(["project:fixture"]);
    expect(() => parseFileUndoRequest({ ...undoRequest(), checkpoint_path: "E:\\forged" })).toThrow(/fields/);
  });

  it("binds transaction receipts to the request and validates operation-specific postimages", () => {
    const parsedRequest = parseFileTransactionRequest(request());
    const value = appliedCopyReceipt(parsedRequest);
    const parsed = parseFileTransactionReceipt(value, parsedRequest);
    expect(parsed.task_phase).toBe("completed");
    expect(parsed.toPublicObject()).toEqual(value);

    value.destination_postcondition.sha256 = "f".repeat(64);
    expect(parsed.destination_postcondition?.sha256).toBe("a".repeat(64));
    expect(() => parseFileTransactionReceipt(value, parsedRequest)).toThrow(/content/);

    const uncertain = appliedCopyReceipt(parsedRequest);
    Object.assign(uncertain, {
      effect_state: "uncertain", source_postcondition: null,
      destination_postcondition: null, verification: "UNCERTAIN",
      error_code: "NATIVE_HELPER_FAILED"
    });
    expect(parseFileTransactionReceipt(uncertain, parsedRequest).task_phase).toBe("partial");
    uncertain.destination_postcondition = parsedRequest.source.precondition;
    expect(() => parseFileTransactionReceipt(uncertain, parsedRequest)).toThrow(/postimages/);
  });

  it("accepts CONFIRMED ownership only for the exact owned postimage and CONFLICT only when it differs", () => {
    const parsedRequest = parseFileTransactionRequest(request());
    const parsedUndo = parseFileUndoRequest(undoRequest());
    const applied = parseFileTransactionReceipt(appliedCopyReceipt(parsedRequest), parsedRequest);
    const step = {
      schema_version: "herizon.files.undo-step-receipt/v1",
      undo_id: parsedUndo.undo_id, transaction_id: parsedRequest.transaction_id,
      task_id: parsedRequest.task_id, undo_digest: parsedUndo.digest,
      ordinal: 0, step_kind: "validate_owned_postimage", verification: "CONFIRMED",
      evidence: {
        source: applied.source_postcondition,
        destination: applied.destination_postcondition
      }
    };
    const confirmed = parseFileUndoStepReceipt(step, parsedUndo, parsedRequest, applied, {
      ordinal: 0, stepKind: "validate_owned_postimage"
    });
    expect(confirmed.toPublicObject()).toEqual(step);

    const changedSource = structuredClone(step);
    changedSource.evidence.source!.sha256 = "c".repeat(64);
    expect(parseFileUndoStepReceipt(changedSource, parsedUndo, parsedRequest, applied, {
      ordinal: 0, stepKind: "validate_owned_postimage"
    }).verification).toBe("CONFIRMED");
    const changedSourceReceipt = {
      schema_version: "herizon.files.undo-receipt/v1",
      undo_id: parsedUndo.undo_id,
      transaction_id: parsedRequest.transaction_id,
      task_id: parsedRequest.task_id,
      undo_digest: parsedUndo.digest,
      effect_state: "undone",
      source_postcondition: changedSource.evidence.source,
      destination_postcondition: null,
      verification: "PASS",
      error_code: null
    };
    expect(parseFileUndoReceipt(
      changedSourceReceipt, parsedUndo, parsedRequest
    ).toPublicObject()).toEqual(changedSourceReceipt);

    const unchangedConflict = structuredClone(step);
    unchangedConflict.verification = "CONFLICT";
    expect(() => parseFileUndoStepReceipt(unchangedConflict, parsedUndo, parsedRequest, applied, {
      ordinal: 0, stepKind: "validate_owned_postimage"
    })).toThrow(/still matches/);

    const changedConfirmed = structuredClone(step);
    changedConfirmed.evidence.destination!.sha256 = "f".repeat(64);
    expect(() => parseFileUndoStepReceipt(changedConfirmed, parsedUndo, parsedRequest, applied, {
      ordinal: 0, stepKind: "validate_owned_postimage"
    })).toThrow(/does not match/);
    changedConfirmed.verification = "CONFLICT";
    expect(parseFileUndoStepReceipt(changedConfirmed, parsedUndo, parsedRequest, applied, {
      ordinal: 0, stepKind: "validate_owned_postimage"
    }).verification).toBe("CONFLICT");
  });

  it("accepts a move restored source with a newly bound identity and mtime", () => {
    const value = request();
    value.operation = "move";
    const parsedRequest = parseFileTransactionRequest(value);
    const parsedUndo = parseFileUndoRequest(undoRequest());
    const appliedValue = appliedCopyReceipt(parsedRequest);
    appliedValue.operation = "move";
    appliedValue.source_postcondition = null;
    const applied = parseFileTransactionReceipt(appliedValue, parsedRequest);
    const restored = {
      ...parsedRequest.source.precondition,
      mtime_ns: "1788773340000000099",
      file_identity: "fs:9:42"
    };
    const publish = {
      schema_version: "herizon.files.undo-step-receipt/v1",
      undo_id: parsedUndo.undo_id,
      transaction_id: parsedRequest.transaction_id,
      task_id: parsedRequest.task_id,
      undo_digest: parsedUndo.digest,
      ordinal: 2,
      step_kind: "publish_source_restore",
      verification: "CONFIRMED",
      evidence: { source: restored, destination: applied.destination_postcondition }
    };
    expect(parseFileUndoStepReceipt(publish, parsedUndo, parsedRequest, applied, {
      ordinal: 2, stepKind: "publish_source_restore"
    }).toPublicObject()).toEqual(publish);
    const receipt = {
      schema_version: "herizon.files.undo-receipt/v1",
      undo_id: parsedUndo.undo_id,
      transaction_id: parsedRequest.transaction_id,
      task_id: parsedRequest.task_id,
      undo_digest: parsedUndo.digest,
      effect_state: "undone",
      source_postcondition: restored,
      destination_postcondition: null,
      verification: "PASS",
      error_code: null
    };
    expect(parseFileUndoReceipt(receipt, parsedUndo, parsedRequest).toPublicObject()).toEqual(receipt);
  });

  it("binds edit old/new bytes and accepts restored content with a new identity", () => {
    const value = request() as any;
    value.operation = "edit"; value.destination = null;
    value.edit = { encoding: "utf-8", old: "", new: "after" };
    value.source.precondition.sha256 = createHash("sha256").update("").digest("hex");
    value.source.precondition.bytes = 0;
    const parsedRequest = parseFileTransactionRequest(value);
    const newFact = {
      sha256: createHash("sha256").update("after").digest("hex"), bytes: 5,
      mtime_ns: "1788773340000000042", file_identity: "fs:9:42"
    };
    const appliedValue = {
      schema_version: "herizon.files.receipt/v1",
      transaction_id: parsedRequest.transaction_id, task_id: parsedRequest.task_id,
      request_digest: parsedRequest.digest, capability_id: "files.transaction",
      effect_state: "applied", operation: "edit",
      source_postcondition: newFact, destination_postcondition: null,
      verification: "PASS", error_code: null
    };
    const applied = parseFileTransactionReceipt(appliedValue, parsedRequest);
    const parsedUndo = parseFileUndoRequest(undoRequest());
    const restored = {
      ...parsedRequest.source.precondition,
      mtime_ns: "1788773340000000099", file_identity: "fs:10:77"
    };
    const cases = [
      [1, "stage_checkpoint_restore", { source: newFact, staged: restored, backup: null }],
      [2, "park_edit_postimage", { source: null, staged: restored, backup: newFact }],
      [3, "publish_checkpoint_restore", { source: restored, staged: null, backup: newFact }],
      [4, "remove_undo_backup", { source: restored, staged: null, backup: null }],
      [5, "verify_restored", { source: restored, staged: null, backup: null }]
    ] as const;
    for (const [ordinal, stepKind, evidence] of cases) {
      const step = {
        schema_version: "herizon.files.undo-step-receipt/v1",
        undo_id: parsedUndo.undo_id, transaction_id: parsedRequest.transaction_id,
        task_id: parsedRequest.task_id, undo_digest: parsedUndo.digest,
        ordinal, step_kind: stepKind, verification: "CONFIRMED", evidence
      };
      expect(parseFileUndoStepReceipt(step, parsedUndo, parsedRequest, applied, {
        ordinal, stepKind
      }).toPublicObject()).toEqual(step);
    }
    const receipt = {
      schema_version: "herizon.files.undo-receipt/v1",
      undo_id: parsedUndo.undo_id, transaction_id: parsedRequest.transaction_id,
      task_id: parsedRequest.task_id, undo_digest: parsedUndo.digest,
      effect_state: "undone", source_postcondition: restored,
      destination_postcondition: null, verification: "PASS", error_code: null
    };
    expect(parseFileUndoReceipt(receipt, parsedUndo, parsedRequest).toPublicObject()).toEqual(receipt);
    expect(() => parseFileTransactionReceipt({
      ...appliedValue, source_postcondition: { ...newFact, bytes: 4 }
    }, parsedRequest)).toThrow(/exact new edit content/);

    value.edit = { encoding: "utf-8", old: "", new: "x".repeat(1_000_001) };
    expect(() => parseFileTransactionRequest(value)).toThrow(/1000000/);
  });

  it.each(["copy", "move", "rename"] as const)(
    "requires exact source and replaced-destination preimages when undoing %s",
    (operation) => {
      const transaction = request() as any;
      transaction.operation = operation;
      if (operation === "rename") transaction.destination.document_ref = "drafts/renamed.txt";
      transaction.destination.policy = "replace";
      transaction.destination.precondition = {
        kind: "present",
        file: {
          sha256: "d".repeat(64), bytes: 7,
          mtime_ns: "1788773340000000002", file_identity: "fs:1:4"
        }
      };
      const parsedRequest = parseFileTransactionRequest(transaction);
      const parsedUndo = parseFileUndoRequest(undoRequest());
      const destinationPostcondition = {
        sha256: "a".repeat(64), bytes: 7,
        mtime_ns: "1788773340000000001",
        file_identity: operation === "rename" ? "fs:1:2" : "fs:1:9"
      };
      const applied = parseFileTransactionReceipt({
        schema_version: "herizon.files.receipt/v1",
        transaction_id: parsedRequest.transaction_id, task_id: parsedRequest.task_id,
        request_digest: parsedRequest.digest, capability_id: "files.transaction",
        effect_state: "applied", operation,
        source_postcondition: operation === "copy" ? parsedRequest.source.precondition : null,
        destination_postcondition: destinationPostcondition,
        verification: "PASS", error_code: null
      }, parsedRequest);
      const sourcePreimage = parsedRequest.source.precondition;
      const destinationPreimage = parsedRequest.destination!.precondition.kind === "present"
        ? parsedRequest.destination!.precondition.file
        : null;
      const restored = {
        schema_version: "herizon.files.undo-step-receipt/v1",
        undo_id: parsedUndo.undo_id, transaction_id: parsedRequest.transaction_id,
        task_id: parsedRequest.task_id, undo_digest: parsedUndo.digest,
        ordinal: 2, step_kind: "restore_destination", verification: "CONFIRMED",
        evidence: {
          source: sourcePreimage,
          destination: destinationPreimage,
          backup: null,
          quarantine: operation === "copy" ? destinationPostcondition : null
        }
      };

      expect(parseFileUndoStepReceipt(restored, parsedUndo, parsedRequest, applied, {
        ordinal: 2, stepKind: "restore_destination"
      }).toPublicObject()).toEqual(restored);
      const wrongDestination = structuredClone(restored);
      wrongDestination.evidence.destination!.sha256 = "e".repeat(64);
      expect(() => parseFileUndoStepReceipt(wrongDestination, parsedUndo, parsedRequest, applied, {
        ordinal: 2, stepKind: "restore_destination"
      })).toThrow(/destination preimage/);

      const receipt = {
        schema_version: "herizon.files.undo-receipt/v1",
        undo_id: parsedUndo.undo_id, transaction_id: parsedRequest.transaction_id,
        task_id: parsedRequest.task_id, undo_digest: parsedUndo.digest,
        effect_state: "undone", source_postcondition: sourcePreimage,
        destination_postcondition: destinationPreimage,
        verification: "PASS", error_code: null
      };
      expect(parseFileUndoReceipt(receipt, parsedUndo, parsedRequest).toPublicObject()).toEqual(receipt);
      expect(() => parseFileUndoReceipt(
        { ...receipt, destination_postcondition: null }, parsedUndo, parsedRequest
      )).toThrow(/preimages/);
    }
  );

  it("binds every copy-replace undo transition to retained backup and quarantine facts", () => {
    const transaction = request() as any;
    transaction.destination.policy = "replace";
    transaction.destination.precondition = {
      kind: "present",
      file: {
        sha256: "d".repeat(64), bytes: 7,
        mtime_ns: "1788773340000000002", file_identity: "fs:2:30"
      }
    };
    const parsedRequest = parseFileTransactionRequest(transaction);
    const parsedUndo = parseFileUndoRequest(undoRequest());
    const source = parsedRequest.source.precondition;
    const currentSource = {
      ...source,
      sha256: "c".repeat(64),
      mtime_ns: "1788773340000000050",
      file_identity: "fs:2:50"
    };
    const backup = parsedRequest.destination!.precondition.kind === "present"
      ? parsedRequest.destination!.precondition.file : null;
    const owned = {
      sha256: source.sha256, bytes: source.bytes,
      mtime_ns: "1788773340000000040", file_identity: "fs:2:40"
    };
    const applied = parseFileTransactionReceipt({
      schema_version: "herizon.files.receipt/v1",
      transaction_id: parsedRequest.transaction_id,
      task_id: parsedRequest.task_id,
      request_digest: parsedRequest.digest,
      capability_id: "files.transaction",
      effect_state: "applied",
      operation: "copy",
      source_postcondition: source,
      destination_postcondition: owned,
      verification: "PASS",
      error_code: null
    }, parsedRequest);
    const steps = [
      ["validate_owned_postimage", {
        source: currentSource, destination: owned, backup, quarantine: null
      }],
      ["park_owned_destination", {
        source: currentSource, destination: null, backup, quarantine: owned
      }],
      ["restore_destination", {
        source: currentSource, destination: backup, backup: null, quarantine: owned
      }],
      ["remove_undo_quarantine", {
        source: currentSource, destination: backup, backup: null, quarantine: null
      }],
      ["verify_restored", {
        source: currentSource, destination: backup, backup: null, quarantine: null
      }]
    ] as const;
    for (const [ordinal, [stepKind, evidence]] of steps.entries()) {
      const receipt = {
        schema_version: "herizon.files.undo-step-receipt/v1",
        undo_id: parsedUndo.undo_id,
        transaction_id: parsedRequest.transaction_id,
        task_id: parsedRequest.task_id,
        undo_digest: parsedUndo.digest,
        ordinal,
        step_kind: stepKind,
        verification: "CONFIRMED",
        evidence
      };
      expect(parseFileUndoStepReceipt(
        receipt, parsedUndo, parsedRequest, applied, { ordinal, stepKind }
      ).toPublicObject()).toEqual(receipt);
    }
    const missingQuarantine = {
      schema_version: "herizon.files.undo-step-receipt/v1",
      undo_id: parsedUndo.undo_id,
      transaction_id: parsedRequest.transaction_id,
      task_id: parsedRequest.task_id,
      undo_digest: parsedUndo.digest,
      ordinal: 1,
      step_kind: "park_owned_destination",
      verification: "CONFIRMED",
      evidence: { source: currentSource, destination: null, backup }
    };
    expect(() => parseFileUndoStepReceipt(
      missingQuarantine, parsedUndo, parsedRequest, applied,
      { ordinal: 1, stepKind: "park_owned_destination" }
    )).toThrow(/fields/);
  });

  it("parses immutable operation-specific undo receipts and maps conflict state to partial", () => {
    const parsedRequest = parseFileTransactionRequest(request());
    const parsedUndo = parseFileUndoRequest(undoRequest());
    const restored = parsedRequest.source.precondition;
    const value = {
      schema_version: "herizon.files.undo-receipt/v1",
      undo_id: parsedUndo.undo_id, transaction_id: parsedRequest.transaction_id,
      task_id: parsedRequest.task_id, undo_digest: parsedUndo.digest,
      effect_state: "undone", source_postcondition: restored,
      destination_postcondition: null, verification: "PASS", error_code: null
    };
    const parsed = parseFileUndoReceipt(value, parsedUndo, parsedRequest);
    expect(parsed.task_phase).toBe("completed");
    expect(parsed.toPublicObject()).toEqual(value);
    value.source_postcondition.sha256 = "f".repeat(64);
    expect(parsed.source_postcondition?.sha256).toBe("a".repeat(64));

    const conflict = {
      ...value, effect_state: "undo_conflict", source_postcondition: null,
      destination_postcondition: restored, verification: "CONFLICT",
      error_code: "POSTIMAGE_CHANGED"
    };
    expect(parseFileUndoReceipt(conflict, parsedUndo, parsedRequest).task_phase).toBe("partial");
    expect(() => parseFileUndoReceipt({ ...conflict, undo_digest: "f".repeat(64) }, parsedUndo, parsedRequest)).toThrow(/lineage/);
  });
});
