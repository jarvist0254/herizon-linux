import { createHash } from "node:crypto";
import { describe, expect, it, vi } from "vitest";
import { parseFileTransactionRequest, parseFileUndoRequest } from "../../src/shared/file-transaction-contracts";
import {
  gatewayFromProvider,
  WindowsFileTransactionService,
  type FileUndoExecutionDependencies
} from "../../src/main/windows-file-transaction-service";
import type {
  FileTransactionExecutionDependencies,
  FileTransactionExecutionGrant,
  FileTransactionReceipt
} from "../../src/main/windows-file-transaction";
import {
  RECOVERY_ROLES,
  fileRecoveryRecordDigest,
  type FileRecoveryExecutionGrant,
  type RecoveryState
} from "../../src/main/windows-file-recovery";
import type { FileRecoveryExecutionDependencies } from "../../src/main/windows-file-recovery-executor";

const NOW = Date.parse("2026-09-07T14:00:05.000Z");
const SOURCE_BINDING = "270eb9fe01fbbda0de4f6591abfe72e3cc8e68858edee0f0738760b314954c51";
const DESTINATION_BINDING = "1eb54b670f19cbc1b2ca569e370dfd8983995173abcd423abd25f06e866e889d";

function transactionGrant(operation: "copy" | "move" = "copy") {
  const request = {
    schema_version: "herizon.files.transaction/v1", transaction_id: "transaction-0001",
    task_id: "task-0001", request_key: "file-change-0001", capability_id: "files.transaction",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer",
      root_ids: ["project:source", "project:destination"], effect: "write_files"
    },
    operation,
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
  return {
    schema_version: "herizon.files.execution-grant/v1",
    request,
    request_digest: parseFileTransactionRequest(request).digest,
    roots: [
      { root_id: "project:source", root_path: "E:\\source", root_binding_digest: SOURCE_BINDING, file_identity: "fs:1:1" },
      { root_id: "project:destination", root_path: "F:\\destination", root_binding_digest: DESTINATION_BINDING, file_identity: "fs:2:1" }
    ],
    source_path: "E:\\source\\drafts\\proposal.txt",
    destination_path: "F:\\destination\\archive\\proposal-copy.txt",
    source_components: [
      { document_ref: "drafts", kind: "directory", file_identity: "fs:1:10" },
      { document_ref: "drafts/proposal.txt", kind: "file", file_identity: "fs:1:2" }
    ],
    destination_components: [
      { document_ref: "archive", kind: "directory", file_identity: "fs:2:10" }
    ],
    move_mode: operation === "move" ? "saga" as const : null,
    issued_at: "2026-09-07T14:00:00.000Z",
    expires_at: "2026-09-07T14:00:10.000Z"
  };
}

function undoGrant(operation: "copy" | "move" = "copy") {
  const apply = transactionGrant(operation);
  const undo = {
    schema_version: "herizon.files.undo/v1", undo_id: "undo-0001",
    transaction_id: "transaction-0001", task_id: "task-0001",
    request_key: "undo-file-change-0001",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: apply.request.authority,
    timeout_ms: 10_000
  };
  const destinationPostcondition = {
    sha256: "a".repeat(64), bytes: 7, mtime_ns: "1788773340000000001",
    file_identity: "fs:2:20"
  };
  return {
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo,
    undo_digest: parseFileUndoRequest(undo).digest,
    request: apply.request,
    request_digest: apply.request_digest,
    applied_receipt: {
      schema_version: "herizon.files.receipt/v1",
      transaction_id: "transaction-0001", task_id: "task-0001",
      request_digest: apply.request_digest, capability_id: "files.transaction",
      effect_state: "applied", operation,
      source_postcondition: operation === "copy" ? apply.request.source.precondition : null,
      destination_postcondition: destinationPostcondition,
      verification: "PASS", error_code: null
    },
    roots: apply.roots,
    source_path: apply.source_path,
    destination_path: apply.destination_path,
    source_parent_components: [
      { document_ref: "drafts", kind: "directory", file_identity: "fs:1:10" }
    ],
    destination_parent_components: [
      { document_ref: "archive", kind: "directory", file_identity: "fs:2:10" }
    ],
    move_mode: apply.move_mode,
    issued_at: apply.issued_at,
    expires_at: apply.expires_at
  };
}

function replaceCopyUndoGrant() {
  const value: any = undoGrant();
  value.request.destination = {
    ...value.request.destination,
    policy: "replace",
    precondition: {
      kind: "present",
      file: {
        sha256: "d".repeat(64), bytes: 11,
        mtime_ns: "1788773340000000002", file_identity: "fs:2:30"
      }
    }
  };
  value.request_digest = parseFileTransactionRequest(value.request).digest;
  value.applied_receipt.request_digest = value.request_digest;
  return value;
}

function atomicMoveGrant() {
  const base = transactionGrant("move");
  const request = {
    ...base.request,
    authority: { ...base.request.authority, root_ids: ["project:source"] },
    destination: {
      ...base.request.destination,
      root_id: "project:source",
      root_binding_digest: SOURCE_BINDING
    }
  };
  return {
    ...base,
    request,
    request_digest: parseFileTransactionRequest(request).digest,
    roots: [base.roots[0]],
    destination_path: "E:\\source\\archive\\proposal-copy.txt",
    destination_components: [
      { document_ref: "archive", kind: "directory" as const, file_identity: "fs:1:10" }
    ],
    move_mode: "atomic" as const
  };
}

function replaceGrant(operation: "copy" | "move" | "rename", moveMode?: "atomic" | "saga") {
  const value: any = operation === "move" && moveMode === "saga"
    ? transactionGrant("move")
    : atomicMoveGrant();
  value.request.operation = operation;
  value.request.destination = {
    ...value.request.destination,
    document_ref: operation === "rename"
      ? "drafts/proposal-renamed.txt" : value.request.destination.document_ref,
    policy: "replace",
    precondition: {
      kind: "present",
      file: {
        sha256: "d".repeat(64), bytes: 11,
        mtime_ns: "1788773340000000002",
        file_identity: value.request.destination.root_id === "project:source"
          ? "fs:1:30" : "fs:2:30"
      }
    }
  };
  if (operation === "rename") {
    value.destination_path = "E:\\source\\drafts\\proposal-renamed.txt";
    value.destination_components = [
      { document_ref: "drafts", kind: "directory", file_identity: "fs:1:10" }
    ];
  }
  value.move_mode = operation === "move" ? moveMode : null;
  value.request_digest = parseFileTransactionRequest(value.request).digest;
  return value;
}

function replaceUndoGrant(operation: "move" | "rename", moveMode: "atomic" | "saga") {
  const apply = replaceGrant(operation, moveMode);
  const undo = {
    schema_version: "herizon.files.undo/v1",
    undo_id: `undo-${operation}-replace-${moveMode}`,
    transaction_id: apply.request.transaction_id,
    task_id: apply.request.task_id,
    request_key: `undo-${operation}-replace-${moveMode}-key`,
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: apply.request.authority,
    timeout_ms: 10_000
  };
  const destinationPostcondition = {
    ...apply.request.source.precondition,
    mtime_ns: "1788773340000000044",
    file_identity: moveMode === "atomic"
      ? apply.request.source.precondition.file_identity : "fs:2:44"
  };
  return {
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo,
    undo_digest: parseFileUndoRequest(undo).digest,
    request: apply.request,
    request_digest: apply.request_digest,
    applied_receipt: {
      schema_version: "herizon.files.receipt/v1",
      transaction_id: apply.request.transaction_id,
      task_id: apply.request.task_id,
      request_digest: apply.request_digest,
      capability_id: "files.transaction",
      effect_state: "applied",
      operation,
      source_postcondition: null,
      destination_postcondition: destinationPostcondition,
      verification: "PASS",
      error_code: null
    },
    roots: apply.roots,
    source_path: apply.source_path,
    destination_path: apply.destination_path,
    source_parent_components: [
      { document_ref: "drafts", kind: "directory", file_identity: "fs:1:10" }
    ],
    destination_parent_components: apply.destination_components,
    move_mode: operation === "move" ? moveMode : null,
    issued_at: apply.issued_at,
    expires_at: apply.expires_at
  };
}

function atomicMoveUndoGrant() {
  const apply = atomicMoveGrant();
  const undo = {
    schema_version: "herizon.files.undo/v1", undo_id: "undo-atomic-move-0001",
    transaction_id: apply.request.transaction_id, task_id: apply.request.task_id,
    request_key: "undo-atomic-move-key-0001",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: apply.request.authority, timeout_ms: 10_000
  };
  return {
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo, undo_digest: parseFileUndoRequest(undo).digest,
    request: apply.request, request_digest: apply.request_digest,
    applied_receipt: {
      schema_version: "herizon.files.receipt/v1",
      transaction_id: apply.request.transaction_id, task_id: apply.request.task_id,
      request_digest: apply.request_digest, capability_id: "files.transaction",
      effect_state: "applied", operation: "move",
      source_postcondition: null,
      destination_postcondition: {
        ...apply.request.source.precondition,
        mtime_ns: "1788773340000000001"
      },
      verification: "PASS", error_code: null
    },
    roots: apply.roots, source_path: apply.source_path,
    destination_path: apply.destination_path,
    source_parent_components: [
      { document_ref: "drafts", kind: "directory" as const, file_identity: "fs:1:10" }
    ],
    destination_parent_components: [
      { document_ref: "archive", kind: "directory" as const, file_identity: "fs:1:10" }
    ],
    move_mode: "atomic" as const,
    issued_at: apply.issued_at, expires_at: apply.expires_at
  };
}

function semanticProposal(operation: "copy" | "move" = "copy") {
  return {
    request_key: "file-change-0001", objective: `${operation === "copy" ? "Copy" : "Move"} the approved proposal`,
    conversation_id: "conversation-0001", operation,
    source: { root_id: "project:source", document_ref: "drafts/proposal.txt" },
    destination: { root_id: "project:destination", document_ref: "archive/proposal-copy.txt" },
    timeout_ms: 10_000
  };
}

function publicTransaction(
  state = "prepared",
  result: unknown = null,
  operation: "copy" | "move" = "copy"
) {
  const grant = transactionGrant(operation);
  const request = structuredClone(grant.request) as any;
  delete request.authority.reference;
  const projectedResult = result && typeof result === "object" && !("schema_version" in result)
    ? transactionReceipt({ effect_state: state, ...result as Record<string, unknown> }, operation)
    : result;
  return {
    transaction_id: "transaction-0001", task_id: "task-0001",
    request_key: "file-change-0001", request_sha256: grant.request_digest,
    state, request, result: projectedResult, created_at: 1, updated_at: 1,
    execution_claimed: state !== "prepared",
    undo_request_sha256: null, undo_request: null, undo_receipt: null, undo_created_at: null,
    undo_available: state === "applied", undo_unavailable_reason: null
  };
}

function transactionReceipt(
  overrides: Record<string, unknown> = {},
  operation: "copy" | "move" = "copy"
) {
  const grant = transactionGrant(operation);
  return {
    schema_version: "herizon.files.receipt/v1",
    transaction_id: grant.request.transaction_id,
    task_id: grant.request.task_id,
    request_digest: grant.request_digest,
    capability_id: "files.transaction",
    effect_state: "failed",
    operation: grant.request.operation,
    source_postcondition: null,
    destination_postcondition: null,
    verification: "FAIL",
    error_code: "NATIVE_HELPER_FAILED",
    ...overrides
  };
}

function undoReceipt(overrides: Record<string, unknown> = {}) {
  const grant = undoGrant();
  return {
    schema_version: "herizon.files.undo-receipt/v1",
    undo_id: grant.undo.undo_id,
    transaction_id: grant.request.transaction_id,
    task_id: grant.request.task_id,
    undo_digest: grant.undo_digest,
    effect_state: "failed",
    source_postcondition: null,
    destination_postcondition: null,
    verification: "FAIL",
    error_code: "desktop_undo_failed",
    ...overrides
  };
}

function selectionResponse(operation: "copy" | "move" = "copy") {
  const source = transactionGrant(operation).request.source;
  return { selection: { ...source, selected_at: "2026-09-07T14:00:00.000Z" }, applications: [] };
}

function prepareResponse(operation: "copy" | "move" = "copy") {
  const applySteps = operation === "move"
    ? [
        "validate_source", "checkpoint_source", "copy_stage",
        "publish_destination", "remove_source", "verify_postimage"
      ]
    : ["validate_source", "copy_stage", "publish_destination", "verify_postimage"];
  return {
    allowed: true, admitted: true, task: { id: "task-0001" },
    transaction: publicTransaction("prepared", null, operation),
    steps: applySteps.map(
      (kind, ordinal) => ({ ordinal, kind, state: "planned", intent: { native_path: "C:\\secret" } })
    ),
    execution_grant: transactionGrant(operation)
  };
}

function recoveryGrant(): FileRecoveryExecutionGrant {
  const rootId = "project:source";
  const rootPath = "E:\\source";
  const initial = Object.fromEntries(RECOVERY_ROLES.map((role) => [role, null])) as RecoveryState;
  initial.source = {
    sha256: "a".repeat(64), bytes: 7, mtime_ns: "1788773340000000000", file_identity: "fs:1:2"
  };
  initial.destination = {
    sha256: "b".repeat(64), bytes: 7, mtime_ns: "1788773340000000001", file_identity: "fs:1:3"
  };
  const bindings = Object.fromEntries(RECOVERY_ROLES.map((role) => [role, {
    root_id: rootId,
    document_ref: `${role}.bin`,
    native_path: `${rootPath}\\${role}.bin`,
    parent_components: []
  }])) as FileRecoveryExecutionGrant["bindings"];
  const value = {
    schema_version: "herizon.files.recovery-execution-grant/v1" as const,
    recovery_id: "recovery-0001", task_id: "task-0001", transaction_id: "transaction-0001",
    request_digest: "d".repeat(64), undo_digest: null,
    mode: "apply" as const, intent: "finish" as const,
    operation: "move" as const, destination_policy: "refuse" as const, move_mode: "saga" as const,
    anchor_digest: "f".repeat(64), recovery_digest: "",
    roots: [{
      root_id: rootId, root_path: rootPath, root_binding_digest: SOURCE_BINDING, file_identity: "fs:1:1"
    }],
    bindings,
    initial_state: initial,
    target_state: Object.fromEntries(RECOVERY_ROLES.map((role) => [
      role, role === "destination" ? { kind: "initial" as const, role: "destination" as const } : null
    ])) as FileRecoveryExecutionGrant["target_state"],
    steps: [
      { kind: "validate_recovery_state" as const },
      { kind: "remove_recovery_role" as const, role: "source" as const },
      { kind: "verify_recovery_state" as const }
    ],
    issued_at: "2026-09-07T14:00:00.000Z",
    expires_at: "2026-09-07T14:00:10.000Z"
  };
  return { ...value, recovery_digest: fileRecoveryRecordDigest(value as FileRecoveryExecutionGrant) };
}

function recoveryRecord(state = "prepared") {
  return {
    recovery_id: "recovery-0001", task_id: "task-0001", transaction_id: "transaction-0001",
    mode: "apply", intent: "finish", state, anchor_digest: "f".repeat(64),
    created_at: 1, updated_at: 1
  };
}

const EDIT_OLD = "Old proposal\n";
const EDIT_NEW = "Revised proposal \u2713\n";
const digestText = (value: string) => createHash("sha256").update(value, "utf8").digest("hex");

function editGrant() {
  const base = transactionGrant();
  const request = {
    ...base.request,
    request_key: "edit-file-0001",
    operation: "edit" as const,
    authority: { ...base.request.authority, root_ids: ["project:source"] },
    source: {
      ...base.request.source,
      precondition: {
        ...base.request.source.precondition,
        sha256: digestText(EDIT_OLD),
        bytes: Buffer.byteLength(EDIT_OLD, "utf8")
      }
    },
    destination: null,
    edit: { encoding: "utf-8" as const, old: EDIT_OLD, new: EDIT_NEW }
  };
  return {
    ...base,
    request,
    request_digest: parseFileTransactionRequest(request).digest,
    roots: [base.roots[0]],
    destination_path: null,
    destination_components: []
  };
}

function editUndoGrant() {
  const apply = editGrant();
  const undo = {
    schema_version: "herizon.files.undo/v1", undo_id: "undo-edit-0001",
    transaction_id: apply.request.transaction_id, task_id: apply.request.task_id,
    request_key: "undo-edit-file-0001",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: apply.request.authority,
    timeout_ms: 10_000
  };
  return {
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo,
    undo_digest: parseFileUndoRequest(undo).digest,
    request: apply.request,
    request_digest: apply.request_digest,
    applied_receipt: {
      schema_version: "herizon.files.receipt/v1",
      transaction_id: apply.request.transaction_id,
      task_id: apply.request.task_id,
      request_digest: apply.request_digest,
      capability_id: "files.transaction",
      effect_state: "applied",
      operation: "edit",
      source_postcondition: {
        sha256: digestText(EDIT_NEW),
        bytes: Buffer.byteLength(EDIT_NEW, "utf8"),
        mtime_ns: "1788773340000000041",
        file_identity: "fs:1:41"
      },
      destination_postcondition: null,
      verification: "PASS",
      error_code: null
    },
    roots: apply.roots,
    source_path: apply.source_path,
    destination_path: null,
    source_parent_components: [
      { document_ref: "drafts", kind: "directory" as const, file_identity: "fs:1:10" }
    ],
    destination_parent_components: [],
    move_mode: null,
    issued_at: apply.issued_at,
    expires_at: apply.expires_at
  };
}

function editPublicTransaction(state = "prepared", result: unknown = null) {
  const grant = editGrant();
  const request = structuredClone(grant.request) as any;
  delete request.authority.reference;
  request.edit = {
    encoding: "utf-8",
    old_utf8_bytes: Buffer.byteLength(EDIT_OLD, "utf8"),
    new_utf8_bytes: Buffer.byteLength(EDIT_NEW, "utf8")
  };
  return {
    transaction_id: grant.request.transaction_id,
    task_id: grant.request.task_id,
    request_key: grant.request.request_key,
    request_sha256: grant.request_digest,
    state,
    request,
    result,
    created_at: 1,
    updated_at: 1,
    execution_claimed: state !== "prepared",
    undo_request_sha256: null,
    undo_request: null,
    undo_receipt: null,
    undo_created_at: null,
    undo_available: state === "applied",
    undo_unavailable_reason: null
  };
}

function editReadResponse() {
  const grant = editGrant();
  return {
    selection: { ...grant.request.source, selected_at: "2026-09-07T14:00:00.000Z" },
    text: EDIT_OLD,
    utf8_bytes: Buffer.byteLength(EDIT_OLD, "utf8"),
    sha256: digestText(EDIT_OLD)
  };
}

function editProposal() {
  return {
    request_key: "edit-file-0001",
    objective: "Edit the approved proposal",
    conversation_id: "conversation-0001",
    operation: "edit" as const,
    source: { root_id: "project:source", document_ref: "drafts/proposal.txt" },
    destination: null,
    edit: { old: EDIT_OLD, new: EDIT_NEW },
    timeout_ms: 10_000
  };
}

function editPrepareResponse() {
  const grant = editGrant();
  return {
    allowed: true,
    admitted: true,
    task: { id: grant.request.task_id },
    transaction: editPublicTransaction(),
    steps: [
      "validate_source", "checkpoint_source", "stage_edit", "park_source",
      "publish_edit", "remove_edit_backup", "verify_postimage"
    ].map((kind, ordinal) => ({ ordinal, kind, state: "planned", intent: { native_path: "C:\\secret" } })),
    execution_grant: grant
  };
}

describe("Windows file transaction service", () => {
  it("loads and binds an exact semantic UTF-8 preimage before preparing a redacted edit preview", async () => {
    const calls: Array<{ path: string; body: unknown }> = [];
    const gateway = { request: vi.fn(async (path: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : null;
      calls.push({ path, body });
      if (path === "/v1/goals/actions/read-text") return editReadResponse();
      if (path === "/v1/goals/file-transactions/prepare") return editPrepareResponse();
      throw new Error(`unexpected ${path}`);
    }) };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW,
      createPreviewId: () => "preview-edit"
    });

    const loaded = await service.loadEditSource(41, {
      conversation_id: "conversation-0001",
      source: editProposal().source
    });
    expect(loaded).toEqual({
      source: editProposal().source,
      old: EDIT_OLD,
      utf8_bytes: Buffer.byteLength(EDIT_OLD, "utf8"),
      sha256: digestText(EDIT_OLD)
    });
    expect(calls[0]).toEqual({
      path: "/v1/goals/actions/read-text",
      body: {
        conversation_id: "conversation-0001",
        root_id: "project:source",
        document_ref: "drafts/proposal.txt"
      }
    });

    const prepared = await service.prepare(41, editProposal());
    expect(prepared.preview).toEqual({
      preview_id: "preview-edit",
      kind: "apply",
      task_id: "task-0001",
      transaction_id: "transaction-0001",
      operation: "edit",
      source: editProposal().source,
      destination: null,
      collision_policy: "not_applicable",
      edit: {
        old_utf8_bytes: Buffer.byteLength(EDIT_OLD, "utf8"),
        new_utf8_bytes: Buffer.byteLength(EDIT_NEW, "utf8"),
        old_sha256: digestText(EDIT_OLD),
        new_sha256: digestText(EDIT_NEW)
      },
      steps: [
        { ordinal: 0, kind: "validate_source" },
        { ordinal: 1, kind: "checkpoint_source" },
        { ordinal: 2, kind: "stage_edit" },
        { ordinal: 3, kind: "park_source" },
        { ordinal: 4, kind: "publish_edit" },
        { ordinal: 5, kind: "remove_edit_backup" },
        { ordinal: 6, kind: "verify_postimage" }
      ],
      expires_at: "2026-09-07T14:00:10.000Z"
    });
    expect(calls[1]).toMatchObject({
      path: "/v1/goals/file-transactions/prepare",
      body: {
        operation: "edit",
        destination: null,
        edit: { encoding: "utf-8", old: EDIT_OLD, new: EDIT_NEW }
      }
    });
    expect(JSON.stringify(prepared)).not.toContain(EDIT_OLD);
    expect(JSON.stringify(prepared)).not.toContain(EDIT_NEW);
    expect(JSON.stringify(prepared)).not.toMatch(/execution_grant|authority|digest|session|token|[A-Z]:\\/i);
  });

  it("rejects unbound, stale, oversized, unchanged, and malformed edit inputs", async () => {
    const gateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/actions/read-text") return editReadResponse();
      if (path === "/v1/goals/file-transactions/prepare") return editPrepareResponse();
      throw new Error(`unexpected ${path}`);
    }) };
    const service = new WindowsFileTransactionService(gateway, { nowMs: () => NOW });

    await expect(service.prepare(41, editProposal())).rejects.toThrow(/load.*current source/i);
    await service.loadEditSource(41, {
      conversation_id: "conversation-0001",
      source: editProposal().source
    });
    await expect(service.prepare(42, editProposal())).rejects.toThrow(/load.*current source/i);
    await expect(service.prepare(41, {
      ...editProposal(),
      source: { ...editProposal().source, document_ref: "drafts/other.txt" }
    })).rejects.toThrow(/load.*current source/i);
    await expect(service.prepare(41, {
      ...editProposal(), edit: { old: EDIT_OLD, new: EDIT_OLD }
    })).rejects.toThrow(/change content/i);
    await expect(service.prepare(41, {
      ...editProposal(), edit: { old: EDIT_OLD, new: "x".repeat(1_000_001) }
    })).rejects.toThrow(/new.*too large/i);
    await expect(service.prepare(41, {
      ...editProposal(), edit: { old: EDIT_OLD, new: "bad\ud800text" }
    })).rejects.toThrow(/new.*valid UTF-8/i);
    await expect(service.prepare(41, { ...editProposal(), native_path: "C:\\secret" })).rejects.toThrow(/fields/i);
  });

  it("accepts empty old or new edit text while preserving the one-million-byte bound", async () => {
    const attempted: unknown[] = [];
    const existingGateway = { request: vi.fn(async (path: string, init?: RequestInit) => {
      if (path === "/v1/goals/actions/read-text") return editReadResponse();
      attempted.push(JSON.parse(String(init?.body)));
      throw new Error("prepare endpoint reached");
    }) };
    const existingService = new WindowsFileTransactionService(existingGateway, { nowMs: () => NOW });
    await existingService.loadEditSource(61, {
      conversation_id: "conversation-0001", source: editProposal().source
    });
    await expect(existingService.prepare(61, {
      ...editProposal(), edit: { old: EDIT_OLD, new: "" }
    })).rejects.toThrow("File transaction gateway request failed");
    expect(attempted[0]).toMatchObject({ edit: { encoding: "utf-8", old: EDIT_OLD, new: "" } });

    const emptyDigest = digestText("");
    const emptyRead = editReadResponse();
    const emptyGateway = { request: vi.fn(async (path: string, init?: RequestInit) => {
      if (path === "/v1/goals/actions/read-text") return {
        ...emptyRead,
        text: "",
        utf8_bytes: 0,
        sha256: emptyDigest,
        selection: {
          ...emptyRead.selection,
          precondition: { ...emptyRead.selection.precondition, bytes: 0, sha256: emptyDigest }
        }
      };
      attempted.push(JSON.parse(String(init?.body)));
      throw new Error("empty prepare endpoint reached");
    }) };
    const emptyService = new WindowsFileTransactionService(emptyGateway, { nowMs: () => NOW });
    await emptyService.loadEditSource(62, {
      conversation_id: "conversation-0001", source: editProposal().source
    });
    await expect(emptyService.prepare(62, {
      ...editProposal(), edit: { old: "", new: "x" }
    })).rejects.toThrow("File transaction gateway request failed");
    expect(attempted[1]).toMatchObject({ edit: { encoding: "utf-8", old: "", new: "x" } });
  });

  it("rejects an inconsistent semantic read and invalidates the prior loaded preimage", async () => {
    const valid = editReadResponse();
    const gateway = { request: vi.fn()
      .mockResolvedValueOnce(valid)
      .mockResolvedValueOnce({ ...valid, sha256: "f".repeat(64) }) };
    const service = new WindowsFileTransactionService(gateway, { nowMs: () => NOW });
    await service.loadEditSource(9, {
      conversation_id: "conversation-0001", source: editProposal().source
    });
    await expect(service.loadEditSource(9, {
      conversation_id: "conversation-0001",
      source: { ...editProposal().source, document_ref: "drafts/other.txt" }
    })).rejects.toThrow(/does not match/i);
    await expect(service.prepare(9, editProposal())).rejects.toThrow(/load.*current source/i);
  });

  it("executes a sender-bound edit preview once and invalidates its loaded preimage", async () => {
    const gateway = { request: vi.fn(async (path: string, init?: RequestInit) => {
      if (path === "/v1/goals/actions/read-text") return editReadResponse();
      if (path === "/v1/goals/file-transactions/prepare") return editPrepareResponse();
      if (path.endsWith("/executing")) return {
        state: "executing", execution_claimed: true, execution_session: "s".repeat(43)
      };
      if (path.endsWith("/steps/2/ready")) return {
        state: "ready", permit_claimed: true, step_token: "t".repeat(43)
      };
      if (path.endsWith("/steps/2/permit")) return { state: "running" };
      if (path.endsWith("/receipt")) {
        const body = JSON.parse(String(init?.body));
        return { recorded: true, transaction: editPublicTransaction("applied", body.receipt) };
      }
      throw new Error(`unexpected ${path}`);
    }) };
    const executeTransaction = vi.fn(async (
      raw: unknown,
      dependencies: FileTransactionExecutionDependencies<unknown>
    ) => {
      const grant = raw as ReturnType<typeof editGrant>;
      const claim = await dependencies.claimExecution(grant as any);
      const ready = await dependencies.readyStep(
        grant as any, claim.execution_session!, 2, "stage_edit"
      );
      await dependencies.permitStep(
        grant as any, claim.execution_session!, ready.step_token!, 2, "stage_edit"
      );
      return dependencies.recordReceipt(grant as any, claim.execution_session!, {
        schema_version: "herizon.files.receipt/v1",
        transaction_id: grant.request.transaction_id,
        task_id: grant.request.task_id,
        request_digest: grant.request_digest,
        capability_id: "files.transaction",
        effect_state: "applied",
        operation: "edit",
        source_postcondition: {
          sha256: digestText(EDIT_NEW), bytes: Buffer.byteLength(EDIT_NEW, "utf8"),
          mtime_ns: "1788773340000000041", file_identity: "fs:1:41"
        },
        destination_postcondition: null,
        verification: "PASS",
        error_code: null
      });
    });
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW,
      createPreviewId: () => "preview-edit-active",
      executeTransaction
    });
    await service.loadEditSource(51, {
      conversation_id: "conversation-0001", source: editProposal().source
    });
    await service.prepare(51, editProposal());

    await expect(service.execute(52, "preview-edit-active")).rejects.toThrow(/sender/i);
    await expect(service.execute(51, "preview-edit-active")).resolves.toMatchObject({
      state: "applied", operation: "edit", destination: null
    });
    expect(executeTransaction).toHaveBeenCalledOnce();
    await expect(service.execute(51, "preview-edit-active")).rejects.toThrow(/preview/i);
    await expect(service.prepare(51, editProposal())).rejects.toThrow(/load.*current source/i);
  });

  it("executes edit undo with checkpoint material fetched after ready and before permit", async () => {
    const grant = editUndoGrant();
    const calls: Array<{ path: string; body?: any }> = [];
    const publicUndo = structuredClone(grant.undo) as any;
    delete publicUndo.authority.reference;
    const undoPrepared = {
      ...editPublicTransaction("undo_prepared", grant.applied_receipt),
      undo_request: publicUndo,
      undo_request_sha256: grant.undo_digest,
      undo_available: false
    };
    const gateway = { request: vi.fn(async (path: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ path, body });
      if (path === "/v1/goals/file-transactions/undo/prepare") return {
        allowed: true, admitted: true, task: { id: grant.request.task_id },
        transaction: undoPrepared, undo: grant.undo, undo_digest: grant.undo_digest,
        steps: [
          "validate_owned_postimage", "stage_checkpoint_restore", "park_edit_postimage",
          "publish_checkpoint_restore", "remove_undo_backup", "verify_restored"
        ].map((kind, ordinal) => ({ ordinal, kind })),
        execution_grant: grant
      };
      if (path.endsWith("/undo/executing")) return {
        state: "undoing", execution_claimed: true, execution_session: "u".repeat(43)
      };
      if (path.endsWith("/undo/steps/1/ready")) return {
        state: "ready", permit_claimed: true, step_token: "v".repeat(43)
      };
      if (path.endsWith("/undo/steps/1/checkpoint-material")) return {
        schema_version: "herizon.files.checkpoint-material/v1",
        undo_digest: grant.undo_digest,
        ordinal: 1,
        sha256: digestText(EDIT_OLD),
        bytes: Buffer.byteLength(EDIT_OLD, "utf8"),
        content_base64: Buffer.from(EDIT_OLD, "utf8").toString("base64")
      };
      if (path.endsWith("/undo/steps/1/permit")) return { state: "running" };
      if (path.endsWith("/undo/receipt")) return {
        recorded: true,
        transaction: {
          ...editPublicTransaction("undone", grant.applied_receipt),
          undo_request: publicUndo,
          undo_request_sha256: grant.undo_digest,
          undo_receipt: body.receipt,
          undo_available: false
        }
      };
      throw new Error(`unexpected ${path}`);
    }) };
    const executeUndo = vi.fn(async (
      raw: unknown,
      dependencies: FileUndoExecutionDependencies<unknown>
    ) => {
      const parsed = raw as typeof grant;
      const claim = await dependencies.claimExecution(parsed as any);
      const ready = await dependencies.readyStep(
        parsed as any, claim.execution_session!, 1, "stage_checkpoint_restore"
      );
      const material = await dependencies.fetchCheckpointMaterial?.(
        parsed as any, claim.execution_session!, ready.step_token!, 1
      );
      expect(material).toMatchObject({
        schema_version: "herizon.files.checkpoint-material/v1",
        undo_digest: grant.undo_digest,
        ordinal: 1
      });
      await dependencies.permitStep(
        parsed as any, claim.execution_session!, ready.step_token!,
        1, "stage_checkpoint_restore"
      );
      return dependencies.recordReceipt(parsed as any, claim.execution_session!, {
        schema_version: "herizon.files.undo-receipt/v1",
        undo_id: grant.undo.undo_id,
        transaction_id: grant.request.transaction_id,
        task_id: grant.request.task_id,
        undo_digest: grant.undo_digest,
        effect_state: "undone",
        source_postcondition: grant.request.source.precondition,
        destination_postcondition: null,
        verification: "PASS",
        error_code: null
      });
    });
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW, createPreviewId: () => "preview-edit-undo", executeUndo
    });

    const prepared = await service.prepareUndo(61, {
      request_key: grant.undo.request_key,
      conversation_id: "conversation-0001",
      task_id: grant.request.task_id,
      transaction_id: grant.request.transaction_id,
      timeout_ms: 10_000
    });
    expect(prepared.preview?.steps.map((step) => step.kind)).toEqual([
      "validate_owned_postimage", "stage_checkpoint_restore", "park_edit_postimage",
      "publish_checkpoint_restore", "remove_undo_backup", "verify_restored"
    ]);
    expect(JSON.stringify(prepared)).not.toMatch(
      /content_base64|execution_grant|storage_ref|checkpoint_id|[A-Z]:\\/
    );
    await expect(service.executeUndo(61, "preview-edit-undo")).resolves.toMatchObject({
      state: "undone", operation: "edit", destination: null
    });
    const readyIndex = calls.findIndex((call) => call.path.endsWith("/undo/steps/1/ready"));
    const materialIndex = calls.findIndex((call) => call.path.endsWith("/checkpoint-material"));
    const permitIndex = calls.findIndex((call) => call.path.endsWith("/undo/steps/1/permit"));
    expect(readyIndex).toBeLessThan(materialIndex);
    expect(materialIndex).toBeLessThan(permitIndex);
    expect(calls[materialIndex]?.body).toEqual({
      undo_digest: grant.undo_digest,
      execution_session: "u".repeat(43),
      step_token: "v".repeat(43)
    });
    await expect(service.executeUndo(61, "preview-edit-undo")).rejects.toThrow(/preview/i);
  });

  it("projects a durable edit record without content or a synthetic destination", async () => {
    const grant = editGrant();
    const receipt = {
      schema_version: "herizon.files.receipt/v1",
      transaction_id: grant.request.transaction_id,
      task_id: grant.request.task_id,
      request_digest: grant.request_digest,
      capability_id: "files.transaction",
      effect_state: "applied",
      operation: "edit",
      source_postcondition: {
        sha256: digestText(EDIT_NEW),
        bytes: Buffer.byteLength(EDIT_NEW, "utf8"),
        mtime_ns: "1788773340000000001",
        file_identity: "fs:1:3"
      },
      destination_postcondition: null,
      verification: "PASS",
      error_code: null
    };
    const gateway = { request: vi.fn().mockResolvedValue({
      transactions: [editPublicTransaction("applied", receipt)]
    }) };
    const service = new WindowsFileTransactionService(gateway, { nowMs: () => NOW });

    const listed = await service.list("task-0001");

    expect(listed.transactions).toEqual([{
      transaction_id: "transaction-0001",
      task_id: "task-0001",
      request_key: "edit-file-0001",
      state: "applied",
      operation: "edit",
      source: editProposal().source,
      destination: null,
      collision_policy: "not_applicable",
      verification: "PASS",
      error_code: null,
      undo_available: true,
      undo_unavailable_reason: null
    }]);
    expect(JSON.stringify(listed)).not.toContain(EDIT_OLD);
    expect(JSON.stringify(listed)).not.toContain(EDIT_NEW);
  });
  it("reconciles an exact semantic identity and projects no private observation data", async () => {
    const calls: Array<{ path: string; body: unknown }> = [];
    const gateway = { request: vi.fn(async (path: string, init?: RequestInit) => {
      calls.push({ path, body: init?.body ? JSON.parse(String(init.body)) : null });
      return {
        allowed: true,
        mode: "apply",
        settled: true,
        recorded: true,
        transaction: publicTransaction("applied", {
          verification: "PASS",
          error_code: null
        }),
        observation: {
          source: { native_path: "E:\\private\\proposal.txt", step_token: "t".repeat(43) },
          destination: null
        }
      };
    }) };
    const service = new WindowsFileTransactionService(gateway);

    const result = await service.reconcile({
      conversation_id: "conversation-0001",
      task_id: "task-0001",
      transaction_id: "transaction-0001"
    });

    expect(calls).toEqual([{
      path: "/v1/goals/file-transactions/reconcile",
      body: {
        schema_version: "herizon.file-transaction-reconciliation/v1",
        requester: { kind: "operator_ui", id: "desktop-main" },
        conversation_id: "conversation-0001",
        task_id: "task-0001",
        transaction_id: "transaction-0001"
      }
    }]);
    expect(result).toEqual({
      mode: "apply",
      settled: true,
      transaction: {
        transaction_id: "transaction-0001",
        task_id: "task-0001",
        request_key: "file-change-0001",
        state: "applied",
        operation: "copy",
        source: semanticProposal().source,
        destination: semanticProposal().destination,
        collision_policy: "refuse",
        verification: "PASS",
        error_code: null,
        undo_available: true,
        undo_unavailable_reason: null
      }
    });
    expect(JSON.stringify(result)).not.toMatch(
      /allowed|recorded|observation|native_path|execution_grant|authority|digest|session|token|[A-Z]:\\/i
    );
  });

  it("rejects nonexact reconciliation inputs and inconsistent server outcomes", async () => {
    const gateway = { request: vi.fn(async () => ({
      allowed: true,
      mode: "apply",
      settled: false,
      recorded: false,
      transaction: publicTransaction("applied", { verification: "PASS", error_code: null }),
      observation: { source: null, destination: null }
    })) };
    const service = new WindowsFileTransactionService(gateway);
    await expect(service.reconcile({
      conversation_id: "conversation-0001",
      task_id: "task-0001",
      transaction_id: "transaction-0001",
      observation: { source: null, destination: null }
    })).rejects.toThrow(/fields/i);
    expect(gateway.request).not.toHaveBeenCalled();

    await expect(service.reconcile({
      conversation_id: "conversation-0001",
      task_id: "task-0001",
      transaction_id: "transaction-0001"
    })).rejects.toThrow(/settled/i);
  });

  it("returns the fixed public failure for private reconciliation gateway errors", async () => {
    const service = new WindowsFileTransactionService({
      request: vi.fn(async () => {
        throw new Error(
          "SQL failure storage_ref=private/object.bin checkpoint_id=checkpoint:secret at E:\\vault"
        );
      })
    });
    await service.reconcile({
      conversation_id: "conversation-0001", task_id: "task-0001",
      transaction_id: "transaction-0001"
    }).catch((error: unknown) => {
      const message = error instanceof Error ? error.message : String(error);
      expect(message).toBe("File transaction gateway request failed");
      expect(message).not.toMatch(/SQL|storage_ref|checkpoint|E:\\vault/);
    });
  });

  it("projects an inconclusive restart reconciliation as uncertain without a private receipt", async () => {
    const gateway = { request: vi.fn(async () => ({
      allowed: true,
      mode: "apply",
      settled: false,
      recorded: true,
      transaction: publicTransaction("uncertain"),
      observation: { source: null, destination: null }
    })) };
    const service = new WindowsFileTransactionService(gateway);

    const result = await service.reconcile({
      conversation_id: "conversation-0001",
      task_id: "task-0001",
      transaction_id: "transaction-0001"
    });

    expect(result).toMatchObject({
      mode: "apply",
      settled: false,
      transaction: {
        state: "uncertain",
        verification: "UNCERTAIN",
        error_code: "PROCESS_RESTART_DURING_FILE_TRANSACTION"
      }
    });
  });

  it("projects inconclusive undo reconciliation from its durable undo lineage", async () => {
    const grant = undoGrant();
    const undo = structuredClone(grant.undo) as any;
    delete undo.authority.reference;
    const transaction = {
      ...publicTransaction("uncertain", grant.applied_receipt),
      undo_request: undo,
      undo_request_sha256: grant.undo_digest,
      undo_receipt: null,
      undo_available: false
    };
    const gateway = { request: vi.fn(async () => ({
      allowed: true,
      mode: "undo",
      settled: false,
      recorded: true,
      transaction,
      observation: { source: null, destination: null }
    })) };
    const service = new WindowsFileTransactionService(gateway);

    const result = await service.reconcile({
      conversation_id: "conversation-0001",
      task_id: "task-0001",
      transaction_id: "transaction-0001"
    });

    expect(result).toMatchObject({
      mode: "undo",
      settled: false,
      transaction: {
        state: "uncertain",
        verification: "UNCERTAIN",
        error_code: "PROCESS_RESTART_DURING_FILE_TRANSACTION"
      }
    });
  });

  it("prepares a semantic cross-root move with the exact saga and no private capability data", async () => {
    const proposal = semanticProposal("move");
    const gateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/actions/select") return selectionResponse("move");
      if (path === "/v1/goals/file-transactions/prepare") return prepareResponse("move");
      throw new Error(`unexpected ${path}`);
    }) };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW,
      createPreviewId: () => "preview-move"
    });

    const prepared = await service.prepare(71, proposal);

    expect(prepared.preview).toEqual({
      preview_id: "preview-move",
      kind: "apply",
      task_id: "task-0001",
      transaction_id: "transaction-0001",
      operation: "move",
      source: proposal.source,
      destination: proposal.destination,
      collision_policy: "refuse",
      steps: [
        { ordinal: 0, kind: "validate_source" },
        { ordinal: 1, kind: "checkpoint_source" },
        { ordinal: 2, kind: "copy_stage" },
        { ordinal: 3, kind: "publish_destination" },
        { ordinal: 4, kind: "remove_source" },
        { ordinal: 5, kind: "verify_postimage" }
      ],
      expires_at: "2026-09-07T14:00:10.000Z"
    });
    const submitted = JSON.parse(String(gateway.request.mock.calls[1]?.[1]?.body));
    expect(submitted).toMatchObject({
      operation: "move",
      destination: { policy: "refuse" }
    });
    expect(JSON.stringify(prepared)).not.toMatch(
      /execution_grant|authority|digest|session|token|[A-Z]:\\/i
    );
  });

  it("accepts only the four-step atomic move plan for an atomic private grant", async () => {
    const grant = atomicMoveGrant();
    const proposal = {
      ...semanticProposal("move"),
      destination: { root_id: "project:source", document_ref: "archive/proposal-copy.txt" }
    };
    const publicRequest = structuredClone(grant.request) as any;
    delete publicRequest.authority.reference;
    const transaction = {
      ...publicTransaction("prepared", null, "move"),
      request: publicRequest,
      request_sha256: grant.request_digest
    };
    const atomicSteps = [
      "validate_source", "checkpoint_source", "rename_source", "verify_postimage"
    ];
    const gateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/actions/select") return {
        selection: { ...grant.request.source, selected_at: "2026-09-07T14:00:00.000Z" },
        applications: []
      };
      if (path === "/v1/goals/file-transactions/prepare") return {
        allowed: true, admitted: true, task: { id: grant.request.task_id }, transaction,
        steps: atomicSteps.map((kind, ordinal) => ({ ordinal, kind })),
        execution_grant: grant
      };
      throw new Error(`unexpected ${path}`);
    }) };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW, createPreviewId: () => "preview-atomic-move"
    });

    const prepared = await service.prepare(73, proposal);
    expect(prepared.preview?.steps).toEqual(
      atomicSteps.map((kind, ordinal) => ({ ordinal, kind }))
    );
    expect(JSON.stringify(prepared)).not.toMatch(/move_mode|execution_grant|[A-Z]:\\/i);

    const rejecting = new WindowsFileTransactionService({
      request: vi.fn(async (path: string) => path === "/v1/goals/actions/select"
        ? { selection: { ...grant.request.source, selected_at: "2026-09-07T14:00:00.000Z" }, applications: [] }
        : {
            allowed: true, admitted: true, task: { id: grant.request.task_id }, transaction,
            steps: [
              "validate_source", "checkpoint_source", "copy_stage",
              "publish_destination", "remove_source", "verify_postimage"
            ].map((kind, ordinal) => ({ ordinal, kind })),
            execution_grant: grant
          })
    }, { nowMs: () => NOW });
    await expect(rejecting.prepare(74, proposal)).rejects.toThrow(/step order/i);
  });

  it.each([
    ["rename", "atomic", [
      "validate_source", "checkpoint_source", "validate_destination",
      "checkpoint_destination", "park_destination", "rename_source", "verify_postimage"
    ]],
    ["move", "atomic", [
      "validate_source", "checkpoint_source", "validate_destination",
      "checkpoint_destination", "park_destination", "rename_source", "verify_postimage"
    ]],
    ["move", "saga", [
      "validate_source", "checkpoint_source", "copy_stage", "validate_destination",
      "checkpoint_destination", "park_destination", "publish_destination",
      "remove_source", "verify_postimage"
    ]]
  ] as const)("accepts the exact %s replace %s plan", async (operation, moveMode, kinds) => {
    const grant = replaceGrant(operation, moveMode);
    const publicRequest = structuredClone(grant.request) as any;
    delete publicRequest.authority.reference;
    const transaction = {
      transaction_id: grant.request.transaction_id,
      task_id: grant.request.task_id,
      request_key: grant.request.request_key,
      request_sha256: grant.request_digest,
      state: "prepared",
      request: publicRequest,
      result: null,
      execution_claimed: false,
      undo_request_sha256: null,
      undo_request: null,
      undo_receipt: null,
      undo_created_at: null,
      created_at: 1,
      updated_at: 1,
      undo_available: false,
      undo_unavailable_reason: null
    };
    const gateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/actions/select") return {
        selection: { ...grant.request.source, selected_at: "2026-09-07T14:00:00.000Z" },
        applications: []
      };
      if (path === "/v1/goals/file-transactions/prepare") return {
        allowed: true, admitted: true, task: { id: grant.request.task_id }, transaction,
        steps: kinds.map((kind, ordinal) => ({ ordinal, kind })),
        execution_grant: grant
      };
      throw new Error(`unexpected ${path}`);
    }) };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW,
      createPreviewId: () => `preview-${operation}-replace-${moveMode}`
    });

    const prepared = await service.prepare(78, {
      request_key: grant.request.request_key,
      objective: `Replace with ${operation}`,
      conversation_id: "conversation-0001",
      operation,
      source: {
        root_id: grant.request.source.root_id,
        document_ref: grant.request.source.document_ref
      },
      destination: {
        root_id: grant.request.destination.root_id,
        document_ref: grant.request.destination.document_ref
      },
      collision_policy: "replace",
      timeout_ms: 10_000
    });

    expect(prepared.preview).toMatchObject({
      operation, collision_policy: "replace",
      steps: kinds.map((kind, ordinal) => ({ ordinal, kind }))
    });
    expect(JSON.stringify(prepared)).not.toMatch(
      /move_mode|execution_grant|file_identity|dddddddddddddddd|[A-Z]:\\/
    );
  });

  it("prepares move undo with the exact five-step restoration saga", async () => {
    const grant = undoGrant("move");
    const undoRequest = structuredClone(grant.undo) as any;
    delete undoRequest.authority.reference;
    const transaction = {
      ...publicTransaction("undo_prepared", grant.applied_receipt, "move"),
      undo_request: undoRequest,
      undo_request_sha256: grant.undo_digest,
      undo_available: false
    };
    const gateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/file-transactions/undo/prepare") return {
        allowed: true,
        admitted: true,
        task: { id: "task-0001" },
        transaction,
        undo: grant.undo,
        undo_digest: grant.undo_digest,
        steps: [
          { ordinal: 0, kind: "validate_owned_postimage" },
          { ordinal: 1, kind: "stage_source_restore" },
          { ordinal: 2, kind: "publish_source_restore" },
          { ordinal: 3, kind: "remove_owned_destination" },
          { ordinal: 4, kind: "verify_restored" }
        ],
        execution_grant: grant
      };
      throw new Error(`unexpected ${path}`);
    }) };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW,
      createPreviewId: () => "preview-move-undo"
    });

    const prepared = await service.prepareUndo(72, {
      request_key: grant.undo.request_key,
      conversation_id: "conversation-0001",
      task_id: grant.request.task_id,
      transaction_id: grant.request.transaction_id,
      timeout_ms: 10_000
    });

    expect(prepared.preview).toMatchObject({
      preview_id: "preview-move-undo",
      kind: "undo",
      operation: "move",
      collision_policy: "refuse",
      steps: [
        { ordinal: 0, kind: "validate_owned_postimage" },
        { ordinal: 1, kind: "stage_source_restore" },
        { ordinal: 2, kind: "publish_source_restore" },
        { ordinal: 3, kind: "remove_owned_destination" },
        { ordinal: 4, kind: "verify_restored" }
      ]
    });
    expect(JSON.stringify(prepared)).not.toMatch(
      /execution_grant|authority|digest|session|token|[A-Z]:\\/i
    );
  });

  it("accepts the three-step atomic move undo without projecting move mode", async () => {
    const grant = atomicMoveUndoGrant();
    const undoRequest = structuredClone(grant.undo) as any;
    delete undoRequest.authority.reference;
    const publicRequest = structuredClone(grant.request) as any;
    delete publicRequest.authority.reference;
    const transaction = {
      ...publicTransaction("undo_prepared", grant.applied_receipt, "move"),
      request: publicRequest, request_sha256: grant.request_digest,
      undo_request: undoRequest, undo_request_sha256: grant.undo_digest,
      undo_available: false
    };
    const gateway = { request: vi.fn(async () => ({
      allowed: true, admitted: true, task: { id: grant.request.task_id }, transaction,
      undo: grant.undo, undo_digest: grant.undo_digest,
      steps: [
        { ordinal: 0, kind: "validate_owned_postimage" },
        { ordinal: 1, kind: "restore_source" },
        { ordinal: 2, kind: "verify_restored" }
      ],
      execution_grant: grant
    })) };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW, createPreviewId: () => "preview-atomic-move-undo"
    });
    const prepared = await service.prepareUndo(75, {
      request_key: grant.undo.request_key, conversation_id: "conversation-0001",
      task_id: grant.request.task_id, transaction_id: grant.request.transaction_id,
      timeout_ms: 10_000
    });
    expect(prepared.preview?.steps).toEqual([
      { ordinal: 0, kind: "validate_owned_postimage" },
      { ordinal: 1, kind: "restore_source" },
      { ordinal: 2, kind: "verify_restored" }
    ]);
    expect(JSON.stringify(prepared)).not.toMatch(/move_mode|execution_grant|[A-Z]:\\/i);
  });

  it("accepts only the five-step copy-replace undo plan and keeps retained material private", async () => {
    const grant = replaceCopyUndoGrant();
    const request = structuredClone(grant.request) as any;
    delete request.authority.reference;
    const undo = structuredClone(grant.undo) as any;
    delete undo.authority.reference;
    const transaction = {
      transaction_id: grant.request.transaction_id,
      task_id: grant.request.task_id,
      request_key: grant.request.request_key,
      request_sha256: grant.request_digest,
      state: "undo_prepared",
      request,
      result: grant.applied_receipt,
      execution_claimed: true,
      undo_request_sha256: grant.undo_digest,
      undo_request: undo,
      undo_receipt: null,
      undo_created_at: 1,
      created_at: 1,
      updated_at: 1,
      undo_available: false,
      undo_unavailable_reason: null
    };
    const kinds = [
      "validate_owned_postimage", "park_owned_destination", "restore_destination",
      "remove_undo_quarantine", "verify_restored"
    ];
    const gateway = { request: vi.fn(async () => ({
      allowed: true, admitted: true, task: { id: grant.request.task_id },
      transaction, undo: grant.undo, undo_digest: grant.undo_digest,
      steps: kinds.map((kind, ordinal) => ({ ordinal, kind })),
      execution_grant: grant
    })) };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW, createPreviewId: () => "preview-copy-replace-undo"
    });

    const prepared = await service.prepareUndo(79, {
      request_key: grant.undo.request_key,
      conversation_id: "conversation-0001",
      task_id: grant.request.task_id,
      transaction_id: grant.request.transaction_id,
      timeout_ms: 10_000
    });

    expect(prepared.preview).toMatchObject({
      operation: "copy", collision_policy: "replace",
      steps: kinds.map((kind, ordinal) => ({ ordinal, kind }))
    });
    expect(JSON.stringify(prepared)).not.toMatch(
      /execution_grant|storage_ref|checkpoint_id|file_identity|dddddddddddddddd|[A-Z]:\\/
    );
  });

  it.each([
    ["rename", "atomic", [
      "validate_owned_postimage", "restore_source", "restore_destination",
      "verify_restored"
    ]],
    ["move", "atomic", [
      "validate_owned_postimage", "restore_source", "restore_destination",
      "verify_restored"
    ]],
    ["move", "saga", [
      "validate_owned_postimage", "stage_source_restore", "publish_source_restore",
      "park_owned_destination", "restore_destination", "remove_undo_quarantine",
      "verify_restored"
    ]]
  ] as const)("accepts the exact %s replace %s undo plan", async (
    operation, moveMode, kinds
  ) => {
    const grant = replaceUndoGrant(operation, moveMode);
    const request = structuredClone(grant.request) as any;
    delete request.authority.reference;
    const undo = structuredClone(grant.undo) as any;
    delete undo.authority.reference;
    const transaction = {
      transaction_id: grant.request.transaction_id,
      task_id: grant.request.task_id,
      request_key: grant.request.request_key,
      request_sha256: grant.request_digest,
      state: "undo_prepared",
      request,
      result: grant.applied_receipt,
      execution_claimed: true,
      undo_request_sha256: grant.undo_digest,
      undo_request: undo,
      undo_receipt: null,
      undo_created_at: 1,
      created_at: 1,
      updated_at: 1,
      undo_available: false,
      undo_unavailable_reason: null
    };
    const gateway = { request: vi.fn(async () => ({
      allowed: true, admitted: true, task: { id: grant.request.task_id },
      transaction, undo: grant.undo, undo_digest: grant.undo_digest,
      steps: kinds.map((kind, ordinal) => ({ ordinal, kind })),
      execution_grant: grant
    })) };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW,
      createPreviewId: () => `preview-${operation}-replace-${moveMode}-undo`
    });

    const prepared = await service.prepareUndo(80, {
      request_key: grant.undo.request_key,
      conversation_id: "conversation-0001",
      task_id: grant.request.task_id,
      transaction_id: grant.request.transaction_id,
      timeout_ms: 10_000
    });

    expect(prepared.preview).toMatchObject({
      operation, collision_policy: "replace",
      steps: kinds.map((kind, ordinal) => ({ ordinal, kind }))
    });
    expect(JSON.stringify(prepared)).not.toMatch(
      /move_mode|execution_grant|file_identity|dddddddddddddddd|[A-Z]:\\/
    );
  });

  it("rejects renderer capability fields, native paths, and traversal before gateway access", async () => {
    const gateway = { request: vi.fn() };
    const service = new WindowsFileTransactionService(gateway);
    for (const value of [
      { ...semanticProposal(), execution_grant: transactionGrant() },
      { ...semanticProposal(), requester: { kind: "operator_ui", id: "desktop-main" } },
      { ...semanticProposal(), collision_policy: "overwrite" },
      { ...semanticProposal(), source: { root_id: "project:source", document_ref: "E:\\secret.txt" } },
      { ...semanticProposal(), destination: { root_id: "project:destination", document_ref: "../secret.txt" } }
    ]) {
      await expect(service.prepare(1, value)).rejects.toThrow();
    }
    expect(gateway.request).not.toHaveBeenCalled();
  });

  it.each([
    `selection failed at E:\\private\\secret.txt with ${"s".repeat(43)}`,
    "sqlite error: storage_ref=private/object.bin checkpoint_id=checkpoint:secret SELECT * FROM file_checkpoints"
  ])("returns one generic public error for gateway failure %s", async (privateMessage) => {
    const service = new WindowsFileTransactionService({
      request: vi.fn(async () => { throw new Error(privateMessage); })
    });
    await expect(service.prepare(1, semanticProposal())).rejects.toThrow(
      "File transaction gateway request failed"
    );
    await service.prepare(1, semanticProposal()).catch((error: unknown) => {
      const message = error instanceof Error ? error.message : String(error);
      expect(message).toBe("File transaction gateway request failed");
      expect(message).not.toContain("storage_ref");
      expect(message).not.toContain("checkpoint");
      expect(message).not.toContain("SELECT");
      expect(message).not.toContain("E:\\private");
    });
  });

  it("discards only the owning sender's preview and makes repeat discard harmless", async () => {
    let previewSequence = 0;
    const gateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/actions/select") return selectionResponse();
      if (path === "/v1/goals/file-transactions/prepare") return prepareResponse();
      throw new Error(`unexpected ${path}`);
    }) };
    const completed = {
      transaction_id: "transaction-0001", task_id: "task-0001", request_key: "file-change-0001",
      state: "applied", operation: "copy", source: semanticProposal().source,
      destination: semanticProposal().destination, collision_policy: "refuse",
      verification: "PASS", error_code: null
    } as const;
    const executeTransaction = vi.fn(async () => completed);
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW,
      createPreviewId: () => `preview-discard-${++previewSequence}`,
      executeTransaction
    });

    const first = await service.prepare(41, semanticProposal());
    expect(service.discardPreview(42, first.preview!.preview_id)).toEqual({ discarded: false });
    await expect(service.execute(41, first.preview!.preview_id)).resolves.toEqual(completed);

    const second = await service.prepare(41, semanticProposal());
    expect(service.discardPreview(41, second.preview!.preview_id)).toEqual({ discarded: true });
    expect(service.discardPreview(41, second.preview!.preview_id)).toEqual({ discarded: false });
    await expect(service.execute(41, second.preview!.preview_id)).rejects.toThrow(/preview/i);
    expect(executeTransaction).toHaveBeenCalledOnce();
  });

  it.each([
    ["private token", "s".repeat(43)],
    ["digest", "d".repeat(64)],
    ["authority", "authority:gateway-bearer"]
  ])("projects an unknown public error code instead of a hostile %s", async (_label, hostile) => {
    const transaction = publicTransaction("failed", transactionReceipt({ error_code: hostile }));
    const service = new WindowsFileTransactionService({
      request: vi.fn(async () => ({ transactions: [transaction] }))
    });

    const listed = await service.list("task-0001");
    expect(listed.transactions[0]?.error_code).toBe("UNRECOGNIZED_FILE_TRANSACTION_ERROR");
    expect(JSON.stringify(listed)).not.toContain(hostile);
  });

  it.each([
    ["transaction", { transaction_id: "transaction-wrong" }],
    ["digest", { request_digest: "b".repeat(64) }],
    ["state", { effect_state: "uncertain", verification: "UNCERTAIN" }]
  ])("rejects a receipt with mismatched %s lineage", async (_label, mismatch) => {
    const transaction = publicTransaction("failed", transactionReceipt(mismatch));
    const service = new WindowsFileTransactionService({
      request: vi.fn(async () => ({ transactions: [transaction] }))
    });

    await expect(service.list("task-0001")).rejects.toThrow(/receipt|lineage|state/i);
  });

  it("keeps preview state while resolving the current gateway for every request", async () => {
    const firstGateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/actions/select") return selectionResponse();
      if (path === "/v1/goals/file-transactions/prepare") return prepareResponse();
      throw new Error(`unexpected ${path}`);
    }) };
    const secondGateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/task-0001/file-transactions") {
        return { transactions: [publicTransaction()] };
      }
      throw new Error(`unexpected ${path}`);
    }) };
    let current = firstGateway;
    const service = new WindowsFileTransactionService(gatewayFromProvider(() => current), {
      nowMs: () => NOW,
      createPreviewId: () => "preview-provider-rotation"
    });

    const prepared = await service.prepare(41, semanticProposal());
    current = secondGateway;
    const listed = await service.list(prepared.transaction.task_id);

    expect(prepared.preview?.preview_id).toBe("preview-provider-rotation");
    expect(listed.transactions).toHaveLength(1);
    expect(firstGateway.request).toHaveBeenCalledTimes(2);
    expect(secondGateway.request).toHaveBeenCalledOnce();
  });

  it("prepares from semantic references and executes a sender-bound preview exactly once", async () => {
    const calls: Array<{ path: string; body?: any }> = [];
    const gateway = { request: vi.fn(async (path: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ path, body });
      if (path === "/v1/goals/actions/select") return selectionResponse();
      if (path === "/v1/goals/file-transactions/prepare") return prepareResponse();
      if (path.endsWith("/executing")) return {
        state: "executing", execution_claimed: true, execution_session: "s".repeat(43)
      };
      if (path.endsWith("/ready")) return { state: "ready", permit_claimed: true, step_token: "t".repeat(43) };
      if (path.endsWith("/permit")) return { state: "running" };
      if (path.endsWith("/checkpoint")) return { recorded: true };
      if (path.endsWith("/steps/1/receipt")) return { recorded: true };
      if (path.endsWith("/receipt")) return { recorded: true, transaction: publicTransaction("applied", {
        verification: "PASS", error_code: null
      }) };
      throw new Error(`unexpected ${path}`);
    }) };
    const executeTransaction = vi.fn(async (
      grant: unknown,
      dependencies: FileTransactionExecutionDependencies<unknown>
    ) => {
      const parsed = grant as FileTransactionExecutionGrant;
      const claim = await dependencies.claimExecution(parsed);
      const session = claim.execution_session!;
      const ready = await dependencies.readyStep(parsed, session, 1, "copy_stage");
      await dependencies.permitStep(parsed, session, ready.step_token!, 1, "copy_stage");
      await dependencies.recordCheckpoint?.(
        parsed, session, ready.step_token!, 1, Buffer.from("content").toString("base64")
      );
      await dependencies.recordStep(parsed, session, ready.step_token!, {
        schema_version: "herizon.files.step-receipt/v1", transaction_id: "transaction-0001",
        task_id: "task-0001", request_digest: parsed.request_digest,
        ordinal: 1, step_kind: "copy_stage", verification: "CONFIRMED",
        evidence: { staged: parsed.request.source.precondition }
      });
      return dependencies.recordReceipt(parsed, session, {
        schema_version: "herizon.files.receipt/v1", transaction_id: "transaction-0001",
        task_id: "task-0001", request_digest: parsed.request_digest,
        capability_id: "files.transaction", effect_state: "applied", operation: "copy",
        source_postcondition: parsed.request.source.precondition,
        destination_postcondition: parsed.request.source.precondition,
        verification: "PASS", error_code: null
      });
    });
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW, createPreviewId: () => "preview-0001", executeTransaction
    });

    const prepared = await service.prepare(41, semanticProposal());
    expect(prepared.preview).toEqual({
      preview_id: "preview-0001", kind: "apply", task_id: "task-0001",
      transaction_id: "transaction-0001", operation: "copy",
      source: semanticProposal().source, destination: semanticProposal().destination,
      collision_policy: "refuse", steps: [
        { ordinal: 0, kind: "validate_source" }, { ordinal: 1, kind: "copy_stage" },
        { ordinal: 2, kind: "publish_destination" }, { ordinal: 3, kind: "verify_postimage" }
      ], expires_at: "2026-09-07T14:00:10.000Z"
    });
    expect(JSON.stringify(prepared)).not.toMatch(/execution_grant|authority|digest|session|token|[A-Z]:\\/i);
    expect(calls[0]).toEqual({ path: "/v1/goals/actions/select", body: {
      root_id: "project:source", document_ref: "drafts/proposal.txt"
    } });
    expect(calls[1]!.body).toEqual({
      schema_version: "herizon.file-transaction-proposal/v1",
      ...semanticProposal(),
      requester: { kind: "operator_ui", id: "desktop-main" },
      source: selectionResponse().selection,
      destination: { ...semanticProposal().destination, policy: "refuse" }
    });

    const result = await service.execute(41, "preview-0001");
    expect(result.state).toBe("applied");
    expect(executeTransaction).toHaveBeenCalledOnce();
    expect(calls.find((call) => call.path.endsWith("/checkpoint"))?.body).toEqual({
      request_digest: transactionGrant().request_digest,
      execution_session: "s".repeat(43), step_token: "t".repeat(43),
      content_base64: Buffer.from("content").toString("base64")
    });
    await expect(service.execute(41, "preview-0001")).rejects.toThrow(/preview/i);
    await expect(service.execute(42, "preview-0001")).rejects.toThrow(/preview/i);
    expect(executeTransaction).toHaveBeenCalledOnce();
  });

  it.each([
    { consequential: false, state: "failed", verification: "FAIL", error: "desktop_execution_failed" },
    { consequential: true, state: "uncertain", verification: "UNCERTAIN", error: "desktop_execution_uncertain" }
  ])("records $state once after a claimed execution failure", async ({ consequential, state, verification, error }) => {
    const finalBodies: any[] = [];
    const gateway = { request: vi.fn(async (path: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      if (path === "/v1/goals/actions/select") return selectionResponse();
      if (path === "/v1/goals/file-transactions/prepare") return prepareResponse();
      if (path.endsWith("/executing")) return {
        state: "executing", execution_claimed: true, execution_session: "s".repeat(43)
      };
      if (path.endsWith("/ready")) return { state: "ready", permit_claimed: true, step_token: "t".repeat(43) };
      if (path.endsWith("/permit")) return { state: "running" };
      if (path.endsWith("/receipt")) {
        finalBodies.push(body);
        return { recorded: true, transaction: publicTransaction(state, body.receipt) };
      }
      throw new Error(`unexpected ${path}`);
    }) };
    const executeTransaction = vi.fn(async (
      raw: unknown,
      dependencies: FileTransactionExecutionDependencies<unknown>
    ) => {
      const grant = raw as FileTransactionExecutionGrant;
      const claim = await dependencies.claimExecution(grant);
      if (consequential) {
        const ready = await dependencies.readyStep(grant, claim.execution_session!, 1, "copy_stage");
        await dependencies.permitStep(grant, claim.execution_session!, ready.step_token!, 1, "copy_stage");
      }
      throw new Error("native helper stopped");
    });
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW, createPreviewId: () => "preview-failure", executeTransaction
    });
    await service.prepare(9, semanticProposal());

    const result = await service.execute(9, "preview-failure");
    expect(result.state).toBe(state);
    expect(finalBodies).toHaveLength(1);
    expect(finalBodies[0].receipt).toMatchObject({
      effect_state: state, verification, error_code: error,
      source_postcondition: null, destination_postcondition: null
    });
    await expect(service.execute(9, "preview-failure")).rejects.toThrow(/preview/i);
    expect(executeTransaction).toHaveBeenCalledOnce();
  });

  it("reads the safe ledger after a terminal receipt response is lost without retrying mutation", async () => {
    const executeTransaction = vi.fn(async (
      raw: unknown,
      dependencies: FileTransactionExecutionDependencies<unknown>
    ) => {
      const grant = raw as FileTransactionExecutionGrant;
      const claim = await dependencies.claimExecution(grant);
      return dependencies.recordReceipt(grant, claim.execution_session!, {
        schema_version: "herizon.files.receipt/v1", transaction_id: "transaction-0001",
        task_id: "task-0001", request_digest: grant.request_digest,
        capability_id: "files.transaction", effect_state: "applied", operation: "copy",
        source_postcondition: grant.request.source.precondition,
        destination_postcondition: grant.request.source.precondition,
        verification: "PASS", error_code: null
      });
    });
    let receiptCalls = 0;
    let ledgerCalls = 0;
    const gateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/actions/select") return selectionResponse();
      if (path === "/v1/goals/file-transactions/prepare") return prepareResponse();
      if (path.endsWith("/executing")) return {
        state: "executing", execution_claimed: true, execution_session: "s".repeat(43)
      };
      if (path.endsWith("/receipt")) {
        receiptCalls += 1;
        throw new Error("receipt response lost");
      }
      if (path === "/v1/goals/task-0001/file-transactions") {
        ledgerCalls += 1;
        return { transactions: [publicTransaction("executing")] };
      }
      throw new Error(`unexpected ${path}`);
    }) };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW, createPreviewId: () => "preview-lost-receipt", executeTransaction
    });
    await service.prepare(11, semanticProposal());

    const result = await service.execute(11, "preview-lost-receipt");
    expect(result).toMatchObject({ state: "executing", verification: "NOT_CHECKED" });
    expect(executeTransaction).toHaveBeenCalledOnce();
    expect(receiptCalls).toBe(1);
    expect(ledgerCalls).toBe(1);
    await expect(service.execute(11, "preview-lost-receipt")).rejects.toThrow(/preview/i);
  });

  it("propagates terminal receipt failure when the safe ledger also cannot be read", async () => {
    const gateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/actions/select") return selectionResponse();
      if (path === "/v1/goals/file-transactions/prepare") return prepareResponse();
      if (path.endsWith("/executing")) return {
        state: "executing", execution_claimed: true, execution_session: "s".repeat(43)
      };
      if (path.endsWith("/receipt")) throw new Error("receipt response lost");
      if (path.endsWith("/file-transactions")) throw new Error("ledger unavailable");
      throw new Error(`unexpected ${path}`);
    }) };
    const executeTransaction = vi.fn(async (
      raw: unknown,
      dependencies: FileTransactionExecutionDependencies<unknown>
    ) => {
      const grant = raw as FileTransactionExecutionGrant;
      const claim = await dependencies.claimExecution(grant);
      return dependencies.recordReceipt(grant, claim.execution_session!, {} as FileTransactionReceipt);
    });
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW, createPreviewId: () => "preview-double-failure", executeTransaction
    });
    await service.prepare(12, semanticProposal());
    await expect(service.execute(12, "preview-double-failure")).rejects.toThrow(
      "File transaction gateway request failed"
    );
    expect(executeTransaction).toHaveBeenCalledOnce();
  });

  it("rejects expired and foreign previews without invoking native execution", async () => {
    let current = NOW;
    const gateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/actions/select") return selectionResponse();
      if (path === "/v1/goals/file-transactions/prepare") return prepareResponse();
      throw new Error(`unexpected ${path}`);
    }) };
    const executeTransaction = vi.fn();
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => current, createPreviewId: () => "preview-expiring", executeTransaction
    });
    await service.prepare(7, semanticProposal());
    await expect(service.execute(8, "preview-expiring")).rejects.toThrow(/preview/i);
    current = Date.parse("2026-09-07T14:00:10.001Z");
    await expect(service.execute(7, "preview-expiring")).rejects.toThrow(/expired/i);
    expect(executeTransaction).not.toHaveBeenCalled();
  });

  it("prunes expired main-only grants before retaining a replacement preview", async () => {
    let current = NOW;
    let preparations = 0;
    const gateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/actions/select") return selectionResponse();
      if (path === "/v1/goals/file-transactions/prepare") {
        preparations += 1;
        const response = prepareResponse();
        if (preparations === 2) {
          response.execution_grant.issued_at = "2026-09-07T14:00:11.000Z";
          response.execution_grant.expires_at = "2026-09-07T14:00:20.000Z";
        }
        return response;
      }
      throw new Error(`unexpected ${path}`);
    }) };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => current, createPreviewId: () => "preview-reused"
    });
    await service.prepare(15, semanticProposal());
    current = Date.parse("2026-09-07T14:00:11.000Z");

    const replacement = await service.prepare(15, semanticProposal());
    expect(replacement.preview?.preview_id).toBe("preview-reused");
    expect(preparations).toBe(2);
  });

  it("lists a narrow public ledger and delegates undo through a separate one-use preview", async () => {
    const undo = undoGrant();
    const calls: string[] = [];
    const gateway = { request: vi.fn(async (path: string, init?: RequestInit) => {
      calls.push(path);
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      if (path === "/v1/goals/task-0001/file-transactions") return {
        transactions: [
          publicTransaction("applied", { verification: "PASS", error_code: null }),
          {
            ...publicTransaction("failed", { verification: "PASS", error_code: null }),
            transaction_id: "transaction-0002",
            request: {
              ...publicTransaction().request,
              transaction_id: "transaction-0002"
            },
            undo_request: { ...undo.undo, transaction_id: "transaction-0002", authority: {
              root_ids: undo.undo.authority.root_ids, effect: undo.undo.authority.effect
            } },
            undo_request_sha256: undo.undo_digest,
            undo_receipt: undoReceipt({ transaction_id: "transaction-0002" }),
            undo_available: false
          }
        ]
      };
      if (path === "/v1/goals/file-transactions/undo/prepare") return {
        allowed: true, admitted: true, task: { id: "task-0001" },
        transaction: { ...publicTransaction("undo_prepared"), undo_request: (() => {
          const value = structuredClone(undo.undo) as any; delete value.authority.reference; return value;
        })(), undo_request_sha256: undo.undo_digest, undo_available: false },
        undo: undo.undo, undo_digest: undo.undo_digest,
        steps: [
          { ordinal: 0, kind: "validate_owned_postimage" },
          { ordinal: 1, kind: "remove_destination" },
          { ordinal: 2, kind: "verify_restored" }
        ], execution_grant: undo
      };
      if (path.endsWith("/undo/executing")) return {
        state: "undoing", execution_claimed: true, execution_session: "u".repeat(43)
      };
      if (path.endsWith("/undo/receipt")) return {
        recorded: true, transaction: {
          ...publicTransaction("undone"),
          undo_request: { ...undo.undo, authority: {
            root_ids: undo.undo.authority.root_ids, effect: undo.undo.authority.effect
          } },
          undo_request_sha256: undo.undo_digest,
          undo_receipt: body.receipt,
          undo_available: false
        }
      };
      throw new Error(`unexpected ${path}`);
    }) };
    const executeUndo = vi.fn(async (raw: unknown, dependencies: FileUndoExecutionDependencies<unknown>) => {
      const grant = raw as ReturnType<typeof undoGrant>;
      const claim = await dependencies.claimExecution(grant as any);
      return dependencies.recordReceipt(grant as any, claim.execution_session!, {
        schema_version: "herizon.files.undo-receipt/v1", undo_id: "undo-0001",
        transaction_id: "transaction-0001", task_id: "task-0001",
        undo_digest: grant.undo_digest, effect_state: "undone",
        source_postcondition: grant.request.source.precondition,
        destination_postcondition: null, verification: "PASS", error_code: null
      });
    });
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW, createPreviewId: () => "undo-preview", executeUndo
    });

    const listed = await service.list("task-0001");
    expect(listed.transactions[0]).toEqual({
      transaction_id: "transaction-0001", task_id: "task-0001",
      request_key: "file-change-0001", state: "applied", operation: "copy",
      source: semanticProposal().source, destination: semanticProposal().destination,
      collision_policy: "refuse", verification: "PASS", error_code: null,
      undo_available: true, undo_unavailable_reason: null
    });
    expect(listed.transactions[1]).toMatchObject({
      transaction_id: "transaction-0002", state: "failed",
      verification: "FAIL", error_code: "desktop_undo_failed"
    });
    expect(JSON.stringify(listed)).not.toMatch(/authority|digest|session|token|[A-Z]:\\/i);

    const prepared = await service.prepareUndo(5, {
      request_key: "undo-file-change-0001", conversation_id: "conversation-0001",
      task_id: "task-0001", transaction_id: "transaction-0001", timeout_ms: 10_000
    });
    expect(prepared.preview?.kind).toBe("undo");
    expect(JSON.stringify(prepared)).not.toMatch(/authority|digest|session|token|[A-Z]:\\/i);
    const result = await service.executeUndo(5, "undo-preview");
    expect(result.state).toBe("undone");
    expect(executeUndo).toHaveBeenCalledOnce();
    expect(calls.filter((path) => path.endsWith("/undo/receipt"))).toHaveLength(1);
    await expect(service.executeUndo(5, "undo-preview")).rejects.toThrow(/preview/i);
  });

  it("projects recovery choices and keeps prepare output abstract and sender-bound", async () => {
    const grant = recoveryGrant();
    let terminal = false;
    const calls: Array<{ path: string; body: any }> = [];
    const gateway = { request: vi.fn(async (path: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ path, body });
      if (path === "/v1/goals/file-transactions/recovery/options") return {
        allowed: true, mode: "apply", anchor_digest: grant.anchor_digest,
        choices: {
          finish: { available: true, reason: null },
          cancel: { available: false, reason: "RECOVERY_FOREIGN_ROLE" }
        }
      };
      if (path === "/v1/goals/file-transactions/recovery/prepare") return {
        allowed: true, admitted: true, recovery: recoveryRecord(),
        steps: grant.steps.map((step, ordinal) => ({ ordinal, kind: step.kind, state: "planned" })),
        execution_grant: grant
      };
      if (path === "/v1/goals/task-0001/file-transactions") return {
        transactions: [terminal
          ? publicTransaction("applied", { verification: "PASS", error_code: null })
          : publicTransaction("uncertain", {
              verification: "UNCERTAIN", error_code: "desktop_execution_uncertain"
            })]
      };
      if (path.endsWith("/recoveries/recovery-0001/executing")) return {
        ...recoveryRecord("recovering"), execution_claimed: true, execution_session: "r".repeat(43)
      };
      if (path.endsWith("/steps/0/ready")) return {
        state: "ready", permit_claimed: true, step_token: "s".repeat(43)
      };
      if (path.endsWith("/steps/0/permit")) return { state: "running" };
      if (path.endsWith("/steps/0/material")) return {
        sha256: "a".repeat(64), bytes: 1, content_base64: "eA=="
      };
      if (path.endsWith("/steps/0/receipt")) return { recorded: true, step: {} };
      if (path.endsWith("/recoveries/recovery-0001/receipt")) {
        terminal = true;
        return { recorded: true, recovery: recoveryRecord("recovered") };
      }
      throw new Error(`unexpected ${path}`);
    }) };
    const executeRecovery = vi.fn(async (
      raw: unknown,
      dependencies: FileRecoveryExecutionDependencies<unknown>
    ) => {
      const parsed = raw as FileRecoveryExecutionGrant;
      const claim = await dependencies.claimRecovery(parsed);
      const ready = await dependencies.readyStep(parsed, claim.execution_session!, 0, parsed.steps[0]!);
      await dependencies.permitStep(parsed, claim.execution_session!, ready.step_token!, 0, parsed.steps[0]!);
      await dependencies.fetchMaterial!(parsed, claim.execution_session!, ready.step_token!, 0);
      await dependencies.recordStep(parsed, claim.execution_session!, ready.step_token!, { ordinal: 0 } as any);
      return dependencies.recordReceipt(parsed, claim.execution_session!, {
        schema_version: "herizon.files.recovery-receipt/v1",
        recovery_id: parsed.recovery_id, task_id: parsed.task_id,
        transaction_id: parsed.transaction_id, anchor_digest: parsed.anchor_digest,
        recovery_digest: parsed.recovery_digest, mode: parsed.mode, intent: parsed.intent,
        effect_state: "recovered", final_state: parsed.target_state as any,
        verification: "PASS", error_code: null
      });
    });
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW, createPreviewId: () => "recovery-preview", executeRecovery
    });

    await expect(service.recoveryOptions({
      conversation_id: "conversation-0001", task_id: "task-0001", transaction_id: "transaction-0001"
    })).resolves.toEqual({
      mode: "apply", choices: {
        finish: { available: true, reason: null },
        cancel: { available: false, reason: "An unknown or foreign artifact is present." }
      }
    });
    const prepared = await service.prepareRecovery(17, {
      request_key: "recovery-request-0001", conversation_id: "conversation-0001",
      task_id: "task-0001", transaction_id: "transaction-0001", intent: "finish", timeout_ms: 10_000
    });
    expect(prepared.preview).toEqual(expect.objectContaining({
      preview_id: "recovery-preview", kind: "recovery", recovery_id: "recovery-0001",
      mode: "apply", intent: "finish",
      steps: [
        { ordinal: 0, kind: "validate_recovery_state" },
        { ordinal: 1, kind: "remove_recovery_role" },
        { ordinal: 2, kind: "verify_recovery_state" }
      ]
    }));
    expect(JSON.stringify(prepared.preview)).not.toMatch(
      /anchor|digest|binding|transition|material|initial_state|target_state|native_path|[A-Z]:\\/i
    );
    await expect(service.executeRecovery(18, "recovery-preview")).rejects.toThrow(/sender/i);
    await expect(service.executeRecovery(17, "recovery-preview")).resolves.toMatchObject({ state: "applied" });
    await expect(service.executeRecovery(17, "recovery-preview")).rejects.toThrow(/preview/i);
    expect(executeRecovery).toHaveBeenCalledOnce();
    expect(calls.find((call) => call.path.endsWith("/executing"))?.body).toEqual({
      recovery_digest: grant.recovery_digest
    });
    expect(calls.find((call) => call.path.endsWith("/steps/0/material"))?.body).toEqual({
      recovery_digest: grant.recovery_digest,
      execution_session: "r".repeat(43),
      step_token: "s".repeat(43)
    });
  });

  it("does not turn a pre-mutation recovery rejection into a successful ledger refresh", async () => {
    const grant = recoveryGrant();
    let ledgerReads = 0;
    const gateway = { request: vi.fn(async (path: string) => {
      if (path === "/v1/goals/file-transactions/recovery/prepare") return {
        allowed: true, admitted: true, recovery: recoveryRecord(),
        steps: grant.steps.map((step, ordinal) => ({ ordinal, kind: step.kind, state: "planned" })),
        execution_grant: grant
      };
      if (path === "/v1/goals/task-0001/file-transactions") {
        ledgerReads += 1;
        return { transactions: [publicTransaction("uncertain", {
          verification: "UNCERTAIN", error_code: "desktop_execution_uncertain"
        })] };
      }
      throw new Error(`unexpected ${path}`);
    }) };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW,
      createPreviewId: () => "recovery-pre-mutation",
      executeRecovery: vi.fn().mockRejectedValue(new Error("claim rejected before mutation"))
    });
    await service.prepareRecovery(19, {
      request_key: "recovery-request-0002", conversation_id: "conversation-0001",
      task_id: "task-0001", transaction_id: "transaction-0001", intent: "finish", timeout_ms: 10_000
    });
    await expect(service.executeRecovery(19, "recovery-pre-mutation")).rejects.toThrow(
      "File transaction gateway request failed"
    );
    expect(ledgerReads).toBe(1);
  });

  it.each(["validate", "ready", "permit"] as const)(
    "aborts a claimed pre-mutation recovery after a %s failure and permits an exact replay",
    async (failurePoint) => {
      const grant = recoveryGrant();
      let previewNumber = 0;
      let aborts = 0;
      const gateway = { request: vi.fn(async (path: string) => {
        if (path === "/v1/goals/file-transactions/recovery/prepare") return {
          allowed: true, admitted: previewNumber === 0, recovery: recoveryRecord(),
          steps: grant.steps.map((step, ordinal) => ({ ordinal, kind: step.kind, state: "planned" })),
          execution_grant: grant
        };
        if (path === "/v1/goals/task-0001/file-transactions") return {
          transactions: [publicTransaction("uncertain", {
            verification: "UNCERTAIN", error_code: "desktop_execution_uncertain"
          })]
        };
        if (path.endsWith("/executing")) return {
          ...recoveryRecord("recovering"), execution_claimed: true,
          execution_session: "r".repeat(43)
        };
        if (path.endsWith("/steps/0/ready")) {
          if (failurePoint === "ready") throw new Error("ready rejected");
          return { state: "ready", permit_claimed: true, step_token: "s".repeat(43) };
        }
        if (path.endsWith("/steps/0/permit")) {
          if (failurePoint === "permit") throw new Error("permit rejected");
          return { state: "running" };
        }
        if (path.endsWith("/abort")) {
          aborts += 1;
          return { aborted: true, recovery: recoveryRecord("prepared") };
        }
        throw new Error(`unexpected ${path}`);
      }) };
      const executeRecovery = vi.fn(async (
        raw: unknown,
        dependencies: FileRecoveryExecutionDependencies<unknown>
      ) => {
        const parsed = raw as FileRecoveryExecutionGrant;
        const claim = await dependencies.claimRecovery(parsed);
        const ready = await dependencies.readyStep(
          parsed, claim.execution_session!, 0, parsed.steps[0]!
        );
        await dependencies.permitStep(
          parsed, claim.execution_session!, ready.step_token!, 0, parsed.steps[0]!
        );
        throw new Error("validation failed before mutation");
      });
      const service = new WindowsFileTransactionService(gateway, {
        nowMs: () => NOW,
        createPreviewId: () => `recovery-abort-${++previewNumber}`,
        executeRecovery
      });
      const proposal = {
        request_key: "recovery-request-abort", conversation_id: "conversation-0001",
        task_id: "task-0001", transaction_id: "transaction-0001",
        intent: "finish" as const, timeout_ms: 10_000
      };
      const first = await service.prepareRecovery(20, proposal);
      await expect(service.executeRecovery(20, first.preview!.preview_id)).rejects.toThrow(
        "File transaction gateway request failed"
      );
      expect(aborts).toBe(1);
      const replay = await service.prepareRecovery(20, proposal);
      expect(replay.preview).toMatchObject({
        preview_id: "recovery-abort-2", kind: "recovery", intent: "finish"
      });
    }
  );

  it("projects undo-cancel as the original applied PASS with undo permanently unavailable", async () => {
    const grant = undoGrant();
    const undo = structuredClone(grant.undo) as any;
    delete undo.authority.reference;
    const transaction = {
      ...publicTransaction("applied", { verification: "PASS", error_code: null }),
      undo_request: undo,
      undo_request_sha256: grant.undo_digest,
      undo_receipt: undoReceipt({
        effect_state: "failed", verification: "FAIL", error_code: "RECOVERY_CANCELLED"
      }),
      undo_available: false,
      undo_unavailable_reason: "UNDO_ATTEMPT_CANCELLED"
    };
    const service = new WindowsFileTransactionService({
      request: vi.fn(async () => ({ transactions: [transaction] }))
    });
    await expect(service.list("task-0001")).resolves.toEqual({ transactions: [
      expect.objectContaining({
        state: "applied", verification: "PASS", error_code: null,
        undo_available: false, undo_unavailable_reason: "UNDO_ATTEMPT_CANCELLED"
      })
    ] });
  });
});
