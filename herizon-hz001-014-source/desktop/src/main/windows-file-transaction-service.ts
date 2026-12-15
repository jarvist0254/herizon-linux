import { createHash, randomUUID } from "node:crypto";
import type {
  FileRecoveryChoice,
  FileRecoveryOptionsInput,
  FileRecoveryOptionsResult,
  FileRecoveryPrepareInput,
  FileRecoveryPrepareResult,
  FileRecoveryPreview,
  FileTransactionEditSourceInput,
  FileTransactionEditSourceResult,
  FileTransactionPrepareInput,
  FileTransactionPrepareResult,
  FileTransactionOperation,
  FileTransactionReconcileInput,
  FileTransactionReconcileResult,
  FileTransactionPreviewDiscardResult,
  FileTransactionPreview,
  FileTransactionPublicRecord,
  FileTransactionSemanticRef,
  FileTransactionState,
  FileUndoPrepareInput
} from "../shared/contracts";
import {
  parseFileTransactionRequest,
  parseFileUndoReceipt,
  parseFileUndoRequest,
  type FileUndoReceiptObject
} from "../shared/file-transaction-contracts";
import {
  executeWindowsFileTransaction,
  parseFileTransactionExecutionGrant,
  type FileTransactionExecutionDependencies,
  type FileTransactionExecutionGrant,
  type FileTransactionReceipt,
  type FileTransactionStepKind
} from "./windows-file-transaction";
import { NativeFileTransactionError } from "./windows-file-transaction-helper";
import {
  parseFileUndoExecutionGrant,
  type FileUndoExecutionGrant
} from "./windows-file-undo";
import {
  executeWindowsFileRecovery,
  NativeFileRecoveryUncertainError,
  type FileRecoveryExecutionDependencies,
  type FileRecoveryReceipt
} from "./windows-file-recovery-executor";
import {
  parseFileRecoveryExecutionGrant,
  type FileRecoveryExecutionGrant
} from "./windows-file-recovery";
import {
  executeWindowsFileUndo,
  type FileUndoExecutionDependencies
} from "./windows-file-undo-executor";
import type { GatewayLike } from "./windows-action-service";

type JsonObject = Record<string, unknown>;
type ExecuteTransaction = (
  grant: unknown,
  dependencies: FileTransactionExecutionDependencies<FileTransactionPublicRecord>
) => Promise<FileTransactionPublicRecord>;

type ExecuteUndo = (
  grant: unknown,
  dependencies: FileUndoExecutionDependencies<FileTransactionPublicRecord>
) => Promise<FileTransactionPublicRecord>;

type ExecuteRecovery = (
  grant: unknown,
  dependencies: FileRecoveryExecutionDependencies<FileTransactionPublicRecord>
) => Promise<FileTransactionPublicRecord>;

type ServiceOptions = {
  nowMs?(): number;
  createPreviewId?(): string;
  executeTransaction?: ExecuteTransaction;
  executeUndo?: ExecuteUndo;
  executeRecovery?: ExecuteRecovery;
};

type PendingApply = Readonly<{
  kind: "apply";
  senderId: number;
  grant: FileTransactionExecutionGrant;
}>;

type PendingUndo = Readonly<{
  kind: "undo";
  senderId: number;
  grant: FileUndoExecutionGrant;
}>;

type PendingRecovery = Readonly<{
  kind: "recovery";
  senderId: number;
  grant: FileRecoveryExecutionGrant;
}>;

type PendingPreview = PendingApply | PendingUndo | PendingRecovery;

type SelectedSource = Readonly<{
  selection_id: string;
  root_id: string;
  root_binding_digest: string;
  document_ref: string;
  precondition: Readonly<{
    sha256: string;
    bytes: number;
    mtime_ns: string;
    file_identity: string;
  }>;
  selected_at: string;
}>;

type LoadedEditSource = Readonly<{
  conversationId: string;
  source: FileTransactionSemanticRef;
  old: string;
  selection: SelectedSource;
}>;

const ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const REQUEST_KEY = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$/;
const PRIVATE_TOKEN = /^[A-Za-z0-9_-]{43}$/;
const SHA256 = /^[0-9a-f]{64}$/;
const UNKNOWN_PUBLIC_ERROR = "UNRECOGNIZED_FILE_TRANSACTION_ERROR";
const RECOVERY_UNAVAILABLE_REASONS: Readonly<Record<string, string>> = Object.freeze({
  RECOVERY_UNAVAILABLE_OPERATION: "This operation does not have an exact recovery plan.",
  RECOVERY_OBSERVATION_CHANGED: "The files changed after reconciliation; reconcile again before recovery.",
  RECOVERY_UNRECEIPTED_ARTIFACT: "A file artifact lacks the durable receipt required for safe recovery.",
  RECOVERY_IDENTITY_DESTROYED: "The exact file identity required for recovery no longer exists.",
  RECOVERY_STATE_UNSUPPORTED: "The observed file state has no exact recovery plan.",
  RECOVERY_FOREIGN_ROLE: "An unknown or foreign artifact is present."
});
const PUBLIC_ERROR_CODES = new Set([
  "NATIVE_HELPER_FAILED",
  "NATIVE_STEP_FAILED",
  "POSTIMAGE_CHANGED",
  "RECONCILED_NO_EFFECT",
  "PROCESS_RESTART_DURING_FILE_TRANSACTION",
  "OWNED_POSTIMAGE_CONFLICT",
  "NATIVE_UNDO_UNCERTAIN",
  "NATIVE_UNDO_CLEANUP_UNCERTAIN",
  "RECOVERY_CANCELLED",
  "desktop_execution_failed",
  "desktop_execution_uncertain",
  "desktop_undo_failed",
  "desktop_undo_uncertain"
]);
const STATES = new Set<FileTransactionState>([
  "prepared", "executing", "applied", "failed", "uncertain", "cancelled",
  "undo_prepared", "undoing", "undone", "undo_conflict"
]);
const APPLY_STEP_PLANS = {
  copy: [
    ["validate_source", "copy_stage", "publish_destination", "verify_postimage"],
    [
      "validate_source", "copy_stage", "validate_destination",
      "checkpoint_destination", "park_destination", "publish_destination",
      "verify_postimage"
    ]
  ],
  edit: [[
    "validate_source", "checkpoint_source", "stage_edit", "park_source",
    "publish_edit", "remove_edit_backup", "verify_postimage"
  ]],
  move: [
    ["validate_source", "checkpoint_source", "rename_source", "verify_postimage"],
    [
      "validate_source", "checkpoint_source", "copy_stage",
      "publish_destination", "remove_source", "verify_postimage"
    ],
    [
      "validate_source", "checkpoint_source", "validate_destination",
      "checkpoint_destination", "park_destination", "rename_source",
      "verify_postimage"
    ],
    [
      "validate_source", "checkpoint_source", "copy_stage", "validate_destination",
      "checkpoint_destination", "park_destination", "publish_destination",
      "remove_source", "verify_postimage"
    ]
  ],
  rename: [
    ["validate_source", "checkpoint_source", "rename_source", "verify_postimage"],
    [
      "validate_source", "checkpoint_source", "validate_destination",
      "checkpoint_destination", "park_destination", "rename_source",
      "verify_postimage"
    ]
  ]
} as const satisfies Record<FileTransactionOperation, readonly (readonly string[])[]>;
const UNDO_STEP_PLANS = {
  copy: [
    ["validate_owned_postimage", "remove_destination", "verify_restored"],
    [
      "validate_owned_postimage", "park_owned_destination", "restore_destination",
      "remove_undo_quarantine", "verify_restored"
    ]
  ],
  edit: [[
    "validate_owned_postimage", "stage_checkpoint_restore", "park_edit_postimage",
    "publish_checkpoint_restore", "remove_undo_backup", "verify_restored"
  ]],
  move: [
    ["validate_owned_postimage", "restore_source", "verify_restored"],
    [
      "validate_owned_postimage", "stage_source_restore", "publish_source_restore",
      "remove_owned_destination", "verify_restored"
    ],
    [
      "validate_owned_postimage", "restore_source", "restore_destination",
      "verify_restored"
    ],
    [
      "validate_owned_postimage", "stage_source_restore", "publish_source_restore",
      "park_owned_destination", "restore_destination", "remove_undo_quarantine",
      "verify_restored"
    ]
  ],
  rename: [
    ["validate_owned_postimage", "restore_source", "verify_restored"],
    [
      "validate_owned_postimage", "restore_source", "restore_destination",
      "verify_restored"
    ]
  ]
} as const satisfies Record<FileTransactionOperation, readonly (readonly string[])[]>;

function object(value: unknown, label: string): JsonObject {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error(`${label} must be an object`);
  }
  return value as JsonObject;
}

function exactKeys(value: JsonObject, expected: readonly string[], label: string): void {
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  if (actual.length !== wanted.length || actual.some((key, index) => key !== wanted[index])) {
    throw new Error(`${label} fields are invalid`);
  }
}

function stableId(value: unknown, label: string): string {
  if (typeof value !== "string" || !ID.test(value)) throw new Error(`${label} is invalid`);
  return value;
}

function requestKey(value: unknown, label: string): string {
  if (typeof value !== "string" || !REQUEST_KEY.test(value)) throw new Error(`${label} is invalid`);
  return value;
}

function sha256(value: unknown, label: string): string {
  if (typeof value !== "string" || !SHA256.test(value)) throw new Error(`${label} is invalid`);
  return value;
}

function boundedText(value: unknown, label: string, maximum: number): string {
  if (typeof value !== "string" || !value.trim() || value.length > maximum) {
    throw new Error(`${label} is invalid`);
  }
  const result = value.trim();
  if ([...result].some((character) => {
    const code = character.charCodeAt(0);
    return code < 32 || code === 127;
  })) throw new Error(`${label} is invalid`);
  return result;
}

function timeout(value: unknown): number {
  if (!Number.isInteger(value) || (value as number) < 500 || (value as number) > 30_000) {
    throw new Error("timeout_ms is invalid");
  }
  return value as number;
}

function documentRef(value: unknown, label: string): string {
  const result = boundedText(value, label, 500);
  if (
    result.includes("\\")
    || result.startsWith("/")
    || result.split("/").some((part) => !part || part === "." || part === "..")
  ) throw new Error(`${label} is invalid`);
  return result;
}

function semanticRef(value: unknown, label: string): FileTransactionSemanticRef {
  const ref = object(value, label);
  exactKeys(ref, ["root_id", "document_ref"], label);
  return Object.freeze({
    root_id: stableId(ref.root_id, `${label} root_id`),
    document_ref: documentRef(ref.document_ref, `${label} document_ref`)
  });
}

function validUnicode(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code >= 0xd800 && code <= 0xdbff) {
      const following = value.charCodeAt(index + 1);
      if (!(following >= 0xdc00 && following <= 0xdfff)) return false;
      index += 1;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      return false;
    }
  }
  return true;
}

function editText(value: unknown, label: string): string {
  if (typeof value !== "string" || !validUnicode(value)) {
    throw new Error(`${label} must be valid UTF-8 text`);
  }
  if (Buffer.byteLength(value, "utf8") > 1_000_000) {
    throw new Error(`${label} is too large`);
  }
  return value;
}

function textDigest(value: string): string {
  return createHash("sha256").update(value, "utf8").digest("hex");
}

function selectedSource(value: unknown, expected: FileTransactionSemanticRef): SelectedSource {
  const selection = object(value, "File transaction selection");
  exactKeys(selection, [
    "selection_id", "root_id", "root_binding_digest", "document_ref",
    "precondition", "selected_at"
  ], "File transaction selection");
  const precondition = object(selection.precondition, "File transaction selection precondition");
  exactKeys(precondition, ["sha256", "bytes", "mtime_ns", "file_identity"], "File transaction selection precondition");
  if (
    selection.root_id !== expected.root_id
    || selection.document_ref !== expected.document_ref
  ) throw new Error("File transaction selection does not match its semantic reference");
  if (!Number.isInteger(precondition.bytes) || (precondition.bytes as number) < 0) {
    throw new Error("File transaction selection byte count is invalid");
  }
  if (typeof precondition.mtime_ns !== "string" || !/^\d{1,30}$/.test(precondition.mtime_ns)) {
    throw new Error("File transaction selection mtime is invalid");
  }
  if (typeof selection.selected_at !== "string" || !Number.isFinite(Date.parse(selection.selected_at))) {
    throw new Error("File transaction selection time is invalid");
  }
  return Object.freeze({
    selection_id: stableId(selection.selection_id, "File transaction selection ID"),
    root_id: expected.root_id,
    root_binding_digest: sha256(selection.root_binding_digest, "File transaction root binding digest"),
    document_ref: expected.document_ref,
    precondition: Object.freeze({
      sha256: sha256(precondition.sha256, "File transaction selection SHA-256"),
      bytes: precondition.bytes as number,
      mtime_ns: precondition.mtime_ns,
      file_identity: stableId(precondition.file_identity, "File transaction selection file identity")
    }),
    selected_at: selection.selected_at
  });
}

function semanticEditSource(value: unknown): FileTransactionEditSourceInput {
  const proposal = object(value, "Edit source proposal");
  exactKeys(proposal, ["conversation_id", "source"], "Edit source proposal");
  return Object.freeze({
    conversation_id: stableId(proposal.conversation_id, "Edit source conversation_id"),
    source: semanticRef(proposal.source, "Edit source")
  });
}

function editSourceResponse(
  value: unknown,
  expected: FileTransactionSemanticRef
): Readonly<{ selection: SelectedSource; text: string; utf8Bytes: number; sha256: string }> {
  const response = object(value, "Edit source read response");
  exactKeys(response, ["selection", "text", "utf8_bytes", "sha256"], "Edit source read response");
  const text = editText(response.text, "Edit source response text");
  const utf8Bytes = Buffer.byteLength(text, "utf8");
  const digest = textDigest(text);
  const selection = selectedSource(response.selection, expected);
  if (
    response.utf8_bytes !== utf8Bytes
    || response.sha256 !== digest
    || selection.precondition.bytes !== utf8Bytes
    || selection.precondition.sha256 !== digest
  ) throw new Error("Edit source read does not match its selected precondition");
  return Object.freeze({ selection, text, utf8Bytes, sha256: digest });
}

function semanticProposal(value: unknown): FileTransactionPrepareInput {
  const rawSize = Buffer.byteLength(JSON.stringify(value) ?? "", "utf8");
  if (rawSize > 12_100_000) throw new Error("File transaction proposal is too large");
  const proposal = object(value, "File transaction proposal");
  const isEdit = proposal.operation === "edit";
  const hasCollisionPolicy = Object.prototype.hasOwnProperty.call(proposal, "collision_policy");
  exactKeys(proposal, isEdit ? [
    "request_key", "objective", "conversation_id", "operation",
    "source", "destination", "edit", "timeout_ms"
  ] : [
    "request_key", "objective", "conversation_id", "operation",
    "source", "destination", "timeout_ms",
    ...(hasCollisionPolicy ? ["collision_policy"] : [])
  ], "File transaction proposal");
  if (
    proposal.operation !== "copy"
    && proposal.operation !== "edit"
    && proposal.operation !== "move"
    && proposal.operation !== "rename"
  ) {
    throw new Error("File transaction operation is invalid");
  }
  const source = semanticRef(proposal.source, "File transaction source");
  const destination = isEdit ? null : semanticRef(proposal.destination, "File transaction destination");
  if (isEdit && proposal.destination !== null) {
    throw new Error("File transaction edit destination must be null");
  }
  if (proposal.operation === "rename" && source.root_id !== destination!.root_id) {
    throw new Error("File transaction rename must stay in one registered root");
  }
  const collisionPolicy = proposal.collision_policy ?? "refuse";
  if (!isEdit && collisionPolicy !== "refuse" && collisionPolicy !== "replace") {
    throw new Error("File transaction collision policy is invalid");
  }
  const base = {
    request_key: requestKey(proposal.request_key, "File transaction request_key"),
    objective: boundedText(proposal.objective, "File transaction objective", 1000),
    conversation_id: stableId(proposal.conversation_id, "File transaction conversation_id"),
    source,
    timeout_ms: timeout(proposal.timeout_ms)
  };
  if (isEdit) {
    const edit = object(proposal.edit, "File transaction edit");
    exactKeys(edit, ["old", "new"], "File transaction edit");
    const oldText = editText(edit.old, "File transaction edit old");
    const newText = editText(edit.new, "File transaction edit new");
    if (oldText === newText) throw new Error("File transaction edit must change content");
    return Object.freeze({
      ...base, operation: "edit", destination: null,
      edit: Object.freeze({ old: oldText, new: newText })
    });
  }
  return Object.freeze({
    ...base,
    operation: proposal.operation as "copy" | "move" | "rename",
    destination: destination!,
    collision_policy: collisionPolicy as "refuse" | "replace"
  });
}

function semanticUndo(value: unknown): FileUndoPrepareInput {
  const proposal = object(value, "File undo proposal");
  exactKeys(proposal, [
    "request_key", "conversation_id", "task_id", "transaction_id", "timeout_ms"
  ], "File undo proposal");
  return Object.freeze({
    request_key: requestKey(proposal.request_key, "File undo request_key"),
    conversation_id: stableId(proposal.conversation_id, "File undo conversation_id"),
    task_id: stableId(proposal.task_id, "File undo task_id"),
    transaction_id: stableId(proposal.transaction_id, "File undo transaction_id"),
    timeout_ms: timeout(proposal.timeout_ms)
  });
}

function semanticReconciliation(value: unknown): FileTransactionReconcileInput {
  const rawSize = Buffer.byteLength(JSON.stringify(value) ?? "", "utf8");
  if (rawSize > 1024) throw new Error("File reconciliation proposal is too large");
  const proposal = object(value, "File reconciliation proposal");
  exactKeys(proposal, [
    "conversation_id", "task_id", "transaction_id"
  ], "File reconciliation proposal");
  return Object.freeze({
    conversation_id: stableId(proposal.conversation_id, "File reconciliation conversation_id"),
    task_id: stableId(proposal.task_id, "File reconciliation task_id"),
    transaction_id: stableId(proposal.transaction_id, "File reconciliation transaction_id")
  });
}

function semanticRecoveryOptions(value: unknown): FileRecoveryOptionsInput {
  const rawSize = Buffer.byteLength(JSON.stringify(value) ?? "", "utf8");
  if (rawSize > 1024) throw new Error("File recovery options proposal is too large");
  const proposal = object(value, "File recovery options proposal");
  exactKeys(proposal, [
    "conversation_id", "task_id", "transaction_id"
  ], "File recovery options proposal");
  return Object.freeze({
    conversation_id: stableId(proposal.conversation_id, "File recovery options conversation_id"),
    task_id: stableId(proposal.task_id, "File recovery options task_id"),
    transaction_id: stableId(proposal.transaction_id, "File recovery options transaction_id")
  });
}

function semanticRecoveryPrepare(value: unknown): FileRecoveryPrepareInput {
  const rawSize = Buffer.byteLength(JSON.stringify(value) ?? "", "utf8");
  if (rawSize > 2048) throw new Error("File recovery proposal is too large");
  const proposal = object(value, "File recovery proposal");
  exactKeys(proposal, [
    "request_key", "conversation_id", "task_id", "transaction_id",
    "intent", "timeout_ms"
  ], "File recovery proposal");
  if (proposal.intent !== "finish" && proposal.intent !== "cancel") {
    throw new Error("File recovery intent is invalid");
  }
  return Object.freeze({
    request_key: requestKey(proposal.request_key, "File recovery request_key"),
    conversation_id: stableId(proposal.conversation_id, "File recovery conversation_id"),
    task_id: stableId(proposal.task_id, "File recovery task_id"),
    transaction_id: stableId(proposal.transaction_id, "File recovery transaction_id"),
    intent: proposal.intent,
    timeout_ms: timeout(proposal.timeout_ms)
  });
}

function recoveryChoice(value: unknown, label: string): FileRecoveryChoice {
  const choice = object(value, label);
  exactKeys(choice, ["available", "reason"], label);
  if (typeof choice.available !== "boolean") throw new Error(`${label} availability is invalid`);
  if (choice.available) {
    if (choice.reason !== null) throw new Error(`${label} available choice cannot contain a reason`);
    return Object.freeze({ available: true, reason: null });
  }
  return Object.freeze({
    available: false,
    reason: RECOVERY_UNAVAILABLE_REASONS[
      boundedText(choice.reason, `${label} reason`, 100)
    ] ?? "Recovery is unavailable for this observed state."
  });
}

function recoveryRecord(value: unknown): Readonly<{
  recoveryId: string;
  taskId: string;
  transactionId: string;
  mode: "apply" | "undo";
  intent: "finish" | "cancel";
  state: string;
  anchorDigest: string;
}> {
  const record = object(value, "File recovery record");
  exactKeys(record, [
    "recovery_id", "task_id", "transaction_id", "mode", "intent", "state",
    "anchor_digest", "created_at", "updated_at"
  ], "File recovery record");
  if (record.mode !== "apply" && record.mode !== "undo") {
    throw new Error("File recovery record mode is invalid");
  }
  if (record.intent !== "finish" && record.intent !== "cancel") {
    throw new Error("File recovery record intent is invalid");
  }
  if (!["prepared", "recovering", "recovered", "uncertain", "conflict"].includes(String(record.state))) {
    throw new Error("File recovery record state is invalid");
  }
  if (
    typeof record.created_at !== "number" || !Number.isFinite(record.created_at)
    || typeof record.updated_at !== "number" || !Number.isFinite(record.updated_at)
  ) throw new Error("File recovery record timestamps are invalid");
  return Object.freeze({
    recoveryId: stableId(record.recovery_id, "File recovery ID"),
    taskId: stableId(record.task_id, "File recovery task ID"),
    transactionId: stableId(record.transaction_id, "File recovery transaction ID"),
    mode: record.mode,
    intent: record.intent,
    state: record.state as string,
    anchorDigest: sha256(record.anchor_digest, "File recovery anchor digest")
  });
}

function recoveryPreviewSteps(
  value: unknown,
  grant: FileRecoveryExecutionGrant
): FileRecoveryPreview["steps"] {
  if (!Array.isArray(value) || value.length !== grant.steps.length) {
    throw new Error("File recovery preview steps are invalid");
  }
  return Object.freeze(value.map((entry, ordinal) => {
    const step = object(entry, "File recovery preview step");
    exactKeys(step, ["ordinal", "kind", "state"], "File recovery preview step");
    if (
      step.ordinal !== ordinal
      || step.kind !== grant.steps[ordinal]?.kind
      || step.state !== "planned"
    ) throw new Error("File recovery preview step lineage is invalid");
    return Object.freeze({ ordinal, kind: grant.steps[ordinal]!.kind });
  }));
}

function routeId(value: unknown, label: string): string {
  return encodeURIComponent(stableId(value, label));
}

function jsonBody(value: unknown): RequestInit {
  return { method: "POST", body: JSON.stringify(value) };
}

function privateToken(value: unknown, label: string): string {
  if (typeof value !== "string" || !PRIVATE_TOKEN.test(value)) throw new Error(`${label} is invalid`);
  return value;
}

function publicFailure(value: unknown): Error {
  void value;
  return new Error("File transaction gateway request failed");
}

function publicErrorCode(value: unknown, verification: string): string | null {
  if (verification === "PASS") {
    if (value !== null) throw new Error("Verified file transaction receipt cannot contain an error code");
    return null;
  }
  if (typeof value !== "string") throw new Error("Unverified file transaction receipt requires an error code");
  return PUBLIC_ERROR_CODES.has(value) ? value : UNKNOWN_PUBLIC_ERROR;
}

function publicReceipt(
  record: JsonObject,
  request: JsonObject,
  state: FileTransactionState,
  transactionId: string,
  taskId: string,
  operation: FileTransactionOperation
): Readonly<{ verification: FileTransactionPublicRecord["verification"]; errorCode: string | null }> {
  const undoValue = record.undo_receipt;
  const undoRequestValue = record.undo_request;
  const hasUndoLineage = undoRequestValue !== null && undoRequestValue !== undefined;
  if (hasUndoLineage) {
    const undo = object(undoRequestValue, "File undo request");
    if (
      undo.transaction_id !== transactionId
      || undo.task_id !== taskId
      || undo.schema_version !== "herizon.files.undo/v1"
    ) throw new Error("File undo request lineage is invalid");
    sha256(record.undo_request_sha256, "File undo request digest");
  }
  if (state === "uncertain" && hasUndoLineage && (undoValue === null || undoValue === undefined)) {
    return Object.freeze({
      verification: "UNCERTAIN",
      errorCode: "PROCESS_RESTART_DURING_FILE_TRANSACTION"
    });
  }
  if (state === "applied" && hasUndoLineage && undoValue !== null && undoValue !== undefined) {
    const undo = object(record.undo_request, "File undo request");
    const cancelled = object(undoValue, "Cancelled file undo receipt");
    if (
      cancelled.schema_version !== "herizon.files.undo-receipt/v1"
      || cancelled.undo_id !== undo.undo_id
      || cancelled.transaction_id !== transactionId
      || cancelled.task_id !== taskId
      || cancelled.undo_digest !== sha256(record.undo_request_sha256, "File undo request digest")
      || cancelled.effect_state !== "failed"
      || cancelled.verification !== "FAIL"
      || cancelled.error_code !== "RECOVERY_CANCELLED"
    ) throw new Error("Cancelled file undo receipt lineage is invalid");
    return publicReceipt({ ...record, undo_receipt: null }, request, state, transactionId, taskId, operation);
  }
  const isUndo = undoValue !== null && undoValue !== undefined;
  const receiptValue = isUndo ? undoValue : record.result;
  if (receiptValue === null || receiptValue === undefined) {
    if (state === "uncertain") {
      return Object.freeze({
        verification: "UNCERTAIN",
        errorCode: "PROCESS_RESTART_DURING_FILE_TRANSACTION"
      });
    }
    if (["applied", "failed", "uncertain", "undone", "undo_conflict"].includes(state)) {
      throw new Error("Terminal file transaction record lacks its receipt");
    }
    return Object.freeze({ verification: "NOT_CHECKED", errorCode: null });
  }
  const receipt = object(receiptValue, isUndo ? "File undo receipt" : "File transaction receipt");
  if (receipt.transaction_id !== transactionId || receipt.task_id !== taskId) {
    throw new Error("File transaction receipt lineage is invalid");
  }

  let effectState: string;
  if (isUndo) {
    const undo = object(record.undo_request, "File undo request");
    if (
      receipt.schema_version !== "herizon.files.undo-receipt/v1"
      || receipt.undo_id !== undo.undo_id
      || undo.transaction_id !== transactionId
      || undo.task_id !== taskId
      || receipt.undo_digest !== sha256(record.undo_request_sha256, "File undo request digest")
    ) throw new Error("File undo receipt lineage is invalid");
    effectState = String(receipt.effect_state);
    if (effectState !== state || !["undone", "undo_conflict", "failed", "uncertain"].includes(effectState)) {
      throw new Error("File undo receipt state is invalid");
    }
  } else {
    if (
      receipt.schema_version !== "herizon.files.receipt/v1"
      || receipt.capability_id !== "files.transaction"
      || receipt.operation !== operation
      || receipt.request_digest !== sha256(record.request_sha256, "File transaction request digest")
    ) throw new Error("File transaction receipt lineage is invalid");
    effectState = String(receipt.effect_state);
    const expectedState = state === "undo_prepared" || state === "undoing" ? "applied" : state;
    if (effectState !== expectedState || !["applied", "failed", "uncertain"].includes(effectState)) {
      throw new Error("File transaction receipt state is invalid");
    }
  }

  const expectedVerification = effectState === "applied" || effectState === "undone"
    ? "PASS"
    : effectState === "failed"
      ? "FAIL"
      : effectState === "uncertain"
        ? "UNCERTAIN"
        : effectState === "undo_conflict" ? "CONFLICT" : null;
  if (expectedVerification === null || receipt.verification !== expectedVerification) {
    throw new Error("File transaction receipt verification is invalid");
  }
  return Object.freeze({
    verification: expectedVerification,
    errorCode: publicErrorCode(receipt.error_code, expectedVerification)
  });
}

function publicRecord(value: unknown): FileTransactionPublicRecord {
  const record = object(value, "File transaction record");
  const state = record.state as FileTransactionState;
  if (!STATES.has(state)) throw new Error("File transaction state is invalid");
  const request = object(record.request, "File transaction request");
  const source = object(request.source, "File transaction request source");
  const operation = request.operation;
  if (operation !== "copy" && operation !== "edit" && operation !== "move" && operation !== "rename") {
    throw new Error("File transaction operation is invalid");
  }
  const destination = operation === "edit"
    ? null
    : object(request.destination, "File transaction request destination");
  if (operation === "edit") {
    if (request.destination !== null) throw new Error("File transaction edit destination is invalid");
    const edit = object(request.edit, "File transaction edit summary");
    exactKeys(edit, ["encoding", "old_utf8_bytes", "new_utf8_bytes"], "File transaction edit summary");
    if (
      edit.encoding !== "utf-8"
      || !Number.isInteger(edit.old_utf8_bytes)
      || !Number.isInteger(edit.new_utf8_bytes)
      || (edit.old_utf8_bytes as number) < 0
      || (edit.new_utf8_bytes as number) < 0
      || (edit.old_utf8_bytes as number) > 1_000_000
      || (edit.new_utf8_bytes as number) > 1_000_000
    ) throw new Error("File transaction edit summary is invalid");
  } else {
    if (request.edit !== null) throw new Error("Path file transaction edit is invalid");
    if (destination!.policy !== "refuse" && destination!.policy !== "replace") {
      throw new Error("File transaction collision policy is invalid");
    }
  }
  const transactionId = stableId(record.transaction_id, "File transaction ID");
  const taskId = stableId(record.task_id, "File transaction task ID");
  if (request.transaction_id !== transactionId || request.task_id !== taskId) {
    throw new Error("File transaction record lineage is invalid");
  }
  if (request.request_key !== record.request_key) throw new Error("File transaction request key lineage is invalid");
  const projectedReceipt = publicReceipt(record, request, state, transactionId, taskId, operation);
  const hasUndoLineage = record.undo_request !== null && record.undo_request !== undefined;
  const undoReceipt = record.undo_receipt;
  const cancelledUndo = state === "applied" && hasUndoLineage
    && undoReceipt !== null && undoReceipt !== undefined
    && object(undoReceipt, "File undo receipt").effect_state === "failed"
    && object(undoReceipt, "File undo receipt").error_code === "RECOVERY_CANCELLED";
  const expectedUndoAvailable = state === "applied" && !hasUndoLineage;
  const expectedUndoUnavailableReason: "UNDO_ATTEMPT_CANCELLED" | null = cancelledUndo
    ? "UNDO_ATTEMPT_CANCELLED" : null;
  if (
    record.undo_available !== expectedUndoAvailable
    || record.undo_unavailable_reason !== expectedUndoUnavailableReason
  ) throw new Error("File transaction undo availability is invalid");
  const base = {
    transaction_id: transactionId,
    task_id: taskId,
    request_key: requestKey(record.request_key, "File transaction request key"),
    state,
    operation,
    source: semanticRef({ root_id: source.root_id, document_ref: source.document_ref }, "File transaction source"),
    verification: projectedReceipt.verification,
    error_code: projectedReceipt.errorCode,
    undo_available: expectedUndoAvailable,
    undo_unavailable_reason: expectedUndoUnavailableReason
  };
  if (operation === "edit") {
    return Object.freeze({ ...base, operation, destination: null, collision_policy: "not_applicable" });
  }
  const collisionPolicy = destination!.policy as "refuse" | "replace";
  return Object.freeze({
    ...base,
    operation,
    destination: semanticRef(
      { root_id: destination!.root_id, document_ref: destination!.document_ref },
      "File transaction destination"
    ),
    collision_policy: collisionPolicy
  });
}

function previewSteps(
  value: unknown,
  allowedPlans: readonly (readonly string[])[]
): readonly Readonly<{ ordinal: number; kind: string }>[] {
  if (!Array.isArray(value)) {
    throw new Error("File transaction preview steps are invalid");
  }
  const steps = value.map((raw) => object(raw, "File transaction preview step"));
  const expected = allowedPlans.find((plan) => (
    plan.length === steps.length
    && steps.every((step, index) => step.ordinal === index && step.kind === plan[index])
  ));
  if (!expected) throw new Error("File transaction preview step order is invalid");
  return Object.freeze(expected.map((kind, ordinal) => Object.freeze({ ordinal, kind })));
}

function preparePreview(
  previewId: string,
  kind: "apply" | "undo",
  grant: FileTransactionExecutionGrant | FileUndoExecutionGrant,
  steps: unknown
): FileTransactionPreview {
  const request = grant.request;
  if (
    request.operation !== "copy"
      && request.operation !== "edit"
      && request.operation !== "move"
      && request.operation !== "rename"
  ) {
    throw new Error("File transaction preview operation is invalid");
  }
  let expected: readonly (readonly string[])[] = kind === "apply"
    ? APPLY_STEP_PLANS[request.operation]
    : UNDO_STEP_PLANS[request.operation];
  const requestDestination = request.destination;
  if (request.operation !== "edit" && requestDestination === null) {
    throw new Error("File transaction preview destination is invalid");
  }
  if (request.operation === "move") {
    const moveMode = (grant as { move_mode?: unknown }).move_mode;
    if (moveMode !== "atomic" && moveMode !== "saga") {
      throw new Error("File transaction move mode is invalid");
    }
    const movePlans = kind === "apply" ? APPLY_STEP_PLANS.move : UNDO_STEP_PLANS.move;
    const replaceOffset = requestDestination!.policy === "replace" ? 2 : 0;
    expected = [movePlans[replaceOffset + (moveMode === "atomic" ? 0 : 1)]!];
  } else if (request.operation !== "edit") {
    const plans = kind === "apply"
      ? APPLY_STEP_PLANS[request.operation]
      : UNDO_STEP_PLANS[request.operation];
    expected = [plans[requestDestination!.policy === "replace" ? 1 : 0]!];
  }
  const base = {
    preview_id: stableId(previewId, "File transaction preview ID"),
    kind,
    task_id: request.task_id,
    transaction_id: request.transaction_id,
    operation: request.operation,
    source: Object.freeze({ root_id: request.source.root_id, document_ref: request.source.document_ref }),
    steps: previewSteps(steps, expected),
    expires_at: grant.expires_at
  };
  if (request.operation === "edit") {
    if (request.destination !== null || request.edit === null) {
      throw new Error("File transaction edit preview is invalid");
    }
    return Object.freeze({
      ...base,
      operation: "edit",
      destination: null,
      collision_policy: "not_applicable",
      edit: Object.freeze({
        old_utf8_bytes: Buffer.byteLength(request.edit.old, "utf8"),
        new_utf8_bytes: Buffer.byteLength(request.edit.new, "utf8"),
        old_sha256: textDigest(request.edit.old),
        new_sha256: textDigest(request.edit.new)
      })
    });
  }
  if (request.destination === null) throw new Error("File transaction preview destination is invalid");
  return Object.freeze({
    ...base,
    operation: request.operation,
    destination: Object.freeze({
      root_id: request.destination.root_id,
      document_ref: request.destination.document_ref
    }),
    collision_policy: request.destination.policy
  });
}

function terminalTransactionReceipt(
  grant: FileTransactionExecutionGrant,
  uncertain: boolean,
  error: unknown
): JsonObject {
  return {
    schema_version: "herizon.files.receipt/v1",
    transaction_id: grant.request.transaction_id,
    task_id: grant.request.task_id,
    request_digest: grant.request_digest,
    capability_id: "files.transaction",
    effect_state: uncertain ? "uncertain" : "failed",
    operation: grant.request.operation,
    source_postcondition: null,
    destination_postcondition: null,
    verification: uncertain ? "UNCERTAIN" : "FAIL",
    error_code: error instanceof NativeFileTransactionError
      ? error.errorCode
      : uncertain ? "desktop_execution_uncertain" : "desktop_execution_failed"
  };
}

function terminalUndoReceipt(
  grant: FileUndoExecutionGrant,
  uncertain: boolean
): FileUndoReceiptObject {
  return {
    schema_version: "herizon.files.undo-receipt/v1",
    undo_id: grant.undo.undo_id,
    transaction_id: grant.request.transaction_id,
    task_id: grant.request.task_id,
    undo_digest: grant.undo_digest,
    effect_state: uncertain ? "uncertain" : "failed",
    source_postcondition: null,
    destination_postcondition: null,
    verification: uncertain ? "UNCERTAIN" : "FAIL",
    error_code: uncertain ? "desktop_undo_uncertain" : "desktop_undo_failed"
  };
}

export class WindowsFileTransactionService {
  readonly #gateway: GatewayLike;
  readonly #options: ServiceOptions;
  readonly #previews = new Map<string, PendingPreview>();
  readonly #loadedEditSources = new Map<number, LoadedEditSource>();

  constructor(gateway: GatewayLike, options: ServiceOptions = {}) {
    this.#gateway = {
      request: async <T>(path: string, init?: RequestInit): Promise<T> => {
        try {
          return await gateway.request<T>(path, init);
        } catch (error) {
          throw publicFailure(error);
        }
      }
    };
    this.#options = options;
  }

  #nowMs(): number {
    const value = (this.#options.nowMs ?? Date.now)();
    if (!Number.isFinite(value)) throw new Error("File transaction clock is invalid");
    return value;
  }

  #previewId(): string {
    this.#pruneExpired();
    if (this.#previews.size >= 128) throw new Error("File transaction preview capacity is full");
    const value = (this.#options.createPreviewId ?? (() => `preview:${randomUUID()}`))();
    if (this.#previews.has(value)) throw new Error("File transaction preview ID was reused");
    return stableId(value, "File transaction preview ID");
  }

  #pruneExpired(): void {
    const now = this.#nowMs();
    for (const [previewId, pending] of this.#previews) {
      if (now > Date.parse(pending.grant.expires_at)) this.#previews.delete(previewId);
    }
  }

  async loadEditSource(senderId: number, input: unknown): Promise<FileTransactionEditSourceResult> {
    if (!Number.isInteger(senderId) || senderId <= 0) throw new Error("File transaction sender is invalid");
    const proposal = semanticEditSource(input);
    this.#loadedEditSources.delete(senderId);
    const read = editSourceResponse(await this.#gateway.request(
      "/v1/goals/actions/read-text",
      jsonBody({
        conversation_id: proposal.conversation_id,
        root_id: proposal.source.root_id,
        document_ref: proposal.source.document_ref
      })
    ), proposal.source);
    this.#loadedEditSources.set(senderId, Object.freeze({
      conversationId: proposal.conversation_id,
      source: proposal.source,
      old: read.text,
      selection: read.selection
    }));
    return Object.freeze({
      source: proposal.source,
      old: read.text,
      utf8_bytes: read.utf8Bytes,
      sha256: read.sha256
    });
  }

  discardEditSource(senderId: number): FileTransactionPreviewDiscardResult {
    if (!Number.isInteger(senderId) || senderId <= 0) throw new Error("File transaction sender is invalid");
    return Object.freeze({ discarded: this.#loadedEditSources.delete(senderId) });
  }

  async prepare(senderId: number, input: unknown): Promise<FileTransactionPrepareResult> {
    if (!Number.isInteger(senderId) || senderId <= 0) throw new Error("File transaction sender is invalid");
    const proposal = semanticProposal(input);
    let selection: SelectedSource;
    if (proposal.operation === "edit") {
      const loaded = this.#loadedEditSources.get(senderId);
      if (
        !loaded
        || loaded.conversationId !== proposal.conversation_id
        || loaded.source.root_id !== proposal.source.root_id
        || loaded.source.document_ref !== proposal.source.document_ref
        || loaded.old !== proposal.edit.old
      ) {
        this.#loadedEditSources.delete(senderId);
        throw new Error("Load the current source before preparing this edit");
      }
      selection = loaded.selection;
    } else {
      const selected = object(await this.#gateway.request(
        "/v1/goals/actions/select",
        jsonBody({ root_id: proposal.source.root_id, document_ref: proposal.source.document_ref })
      ), "File transaction selection response");
      exactKeys(selected, ["selection", "applications"], "File transaction selection response");
      if (!Array.isArray(selected.applications)) throw new Error("File transaction applications are invalid");
      selection = selectedSource(selected.selection, proposal.source);
    }
    const prepared = object(await this.#gateway.request(
      "/v1/goals/file-transactions/prepare",
      jsonBody({
        schema_version: "herizon.file-transaction-proposal/v1",
        request_key: proposal.request_key,
        objective: proposal.objective,
        requester: { kind: "operator_ui", id: "desktop-main" },
        conversation_id: proposal.conversation_id,
        source: {
          selection_id: selection.selection_id,
          root_id: selection.root_id,
          root_binding_digest: selection.root_binding_digest,
          document_ref: selection.document_ref,
          precondition: selection.precondition,
          selected_at: selection.selected_at
        },
        operation: proposal.operation,
        ...(proposal.operation === "edit" ? {
          destination: null,
          edit: { encoding: "utf-8", old: proposal.edit.old, new: proposal.edit.new }
        } : {
          destination: { ...proposal.destination, policy: proposal.collision_policy }
        }),
        timeout_ms: proposal.timeout_ms
      })
    ), "Prepared file transaction response");
    const preparedTransaction = object(prepared.transaction, "Prepared file transaction");
    const transaction = publicRecord(preparedTransaction);
    if (
      transaction.request_key !== proposal.request_key
      || transaction.operation !== proposal.operation
      || transaction.source.root_id !== proposal.source.root_id
      || transaction.source.document_ref !== proposal.source.document_ref
      || (proposal.operation === "edit"
        ? transaction.destination !== null
        : transaction.destination === null
          || transaction.destination.root_id !== proposal.destination.root_id
          || transaction.destination.document_ref !== proposal.destination.document_ref
          || transaction.collision_policy !== proposal.collision_policy)
    ) throw new Error("Prepared file transaction does not match its semantic proposal");
    if (prepared.execution_grant === null) {
      if (transaction.state === "prepared") throw new Error("Prepared replay lacks an execution grant");
      return Object.freeze({ preview: null, transaction });
    }
    const grant = parseFileTransactionExecutionGrant(
      prepared.execution_grant, { nowMs: this.#nowMs() }
    );
    const task = object(prepared.task, "Prepared file transaction task");
    if (
      task.id !== grant.request.task_id
      || transaction.task_id !== grant.request.task_id
      || transaction.transaction_id !== grant.request.transaction_id
      || sha256(preparedTransaction.request_sha256, "Prepared file transaction request digest") !== grant.request_digest
      || transaction.state !== "prepared"
    ) throw new Error("Prepared file transaction lineage is invalid");
    if (proposal.operation === "edit") {
      if (
        grant.request.operation !== "edit"
        || grant.request.destination !== null
        || grant.request.edit === null
        || grant.request.edit.old !== proposal.edit.old
        || grant.request.edit.new !== proposal.edit.new
        || grant.request.source.selection_id !== selection.selection_id
        || grant.request.source.root_id !== selection.root_id
        || grant.request.source.root_binding_digest !== selection.root_binding_digest
        || grant.request.source.document_ref !== selection.document_ref
        || grant.request.source.precondition.sha256 !== selection.precondition.sha256
        || grant.request.source.precondition.bytes !== selection.precondition.bytes
        || grant.request.source.precondition.mtime_ns !== selection.precondition.mtime_ns
        || grant.request.source.precondition.file_identity !== selection.precondition.file_identity
      ) throw new Error("Prepared edit does not match its loaded source");
    }
    const previewId = this.#previewId();
    const preview = preparePreview(previewId, "apply", grant, prepared.steps);
    this.#previews.set(previewId, Object.freeze({ kind: "apply", senderId, grant }));
    return Object.freeze({ preview, transaction });
  }

  async execute(senderId: number, previewId: unknown): Promise<FileTransactionPublicRecord> {
    return this.#consume(senderId, previewId, "apply", async (pending) => {
      const grant = pending.grant;
      if (grant.request.operation === "edit") {
        this.#loadedEditSources.delete(senderId);
      }
      let executionSession: string | null = null;
      let consequential = false;
      let terminalAttempted = false;
      const dependencies: FileTransactionExecutionDependencies<FileTransactionPublicRecord> = {
        nowMs: () => this.#nowMs(),
        claimExecution: async () => {
          const result = object(await this.#gateway.request(
            `/v1/goals/${routeId(grant.request.task_id, "File transaction task route")}`
              + `/file-transactions/${routeId(grant.request.transaction_id, "File transaction route")}/executing`,
            jsonBody({ request_digest: grant.request_digest })
          ), "File transaction execution claim");
          if (typeof result.execution_session === "string") executionSession = result.execution_session;
          return result as { state: string; execution_claimed: boolean; execution_session?: string };
        },
        readyStep: async (_grant, session, ordinal, stepKind) => object(await this.#gateway.request(
          `/v1/goals/${routeId(grant.request.task_id, "File transaction task route")}`
            + `/file-transactions/${routeId(grant.request.transaction_id, "File transaction route")}`
            + `/steps/${ordinal}/ready`,
          jsonBody({ request_digest: grant.request_digest, execution_session: session })
        ), "File transaction ready step") as {
          state: string; permit_claimed: boolean; step_token?: string;
        },
        permitStep: async (_grant, session, stepToken, ordinal, stepKind) => {
          const result = object(await this.#gateway.request(
            `/v1/goals/${routeId(grant.request.task_id, "File transaction task route")}`
              + `/file-transactions/${routeId(grant.request.transaction_id, "File transaction route")}`
              + `/steps/${ordinal}/permit`,
            jsonBody({
              request_digest: grant.request_digest,
              execution_session: session,
              step_token: stepToken
            })
          ), "File transaction permitted step");
          if (result.state === "running" && stepKind !== "validate_source") consequential = true;
          return result as { state: string };
        },
        recordStep: async (_grant, session, stepToken, receipt) => {
          await this.#gateway.request(
            `/v1/goals/${routeId(grant.request.task_id, "File transaction task route")}`
              + `/file-transactions/${routeId(grant.request.transaction_id, "File transaction route")}`
              + `/steps/${receipt.ordinal}/receipt`,
            jsonBody({
              request_digest: grant.request_digest,
              execution_session: session,
              step_token: stepToken,
              receipt
            })
          );
        },
        recordCheckpoint: async (_grant, session, stepToken, ordinal, contentBase64) => {
          await this.#gateway.request(
            `/v1/goals/${routeId(grant.request.task_id, "File transaction task route")}`
              + `/file-transactions/${routeId(grant.request.transaction_id, "File transaction route")}`
              + `/steps/${ordinal}/checkpoint`,
            jsonBody({
              request_digest: grant.request_digest,
              execution_session: session,
              step_token: stepToken,
              content_base64: contentBase64
            })
          );
        },
        recordReceipt: async (_grant, session, receipt: FileTransactionReceipt) => {
          terminalAttempted = true;
          return this.#recordTransactionReceipt(grant, session, receipt);
        }
      };
      const execute = this.#options.executeTransaction ?? executeWindowsFileTransaction;
      try {
        return await execute(grant, dependencies);
      } catch (error) {
        if (executionSession !== null) {
          if (terminalAttempted) {
            return this.#recoverRecord(
              grant.request.task_id, grant.request.transaction_id, error
            );
          }
          try {
            return await this.#recordTransactionReceipt(
              grant,
              privateToken(executionSession, "File transaction execution session"),
              terminalTransactionReceipt(grant, consequential, error)
            );
          } catch (receiptError) {
            return this.#recoverRecord(
              grant.request.task_id, grant.request.transaction_id, receiptError
            );
          }
        }
        throw publicFailure(error);
      }
    });
  }

  discardPreview(senderId: number, previewId: unknown): FileTransactionPreviewDiscardResult {
    if (!Number.isInteger(senderId) || senderId <= 0) throw new Error("File transaction sender is invalid");
    const id = stableId(previewId, "File transaction preview ID");
    const pending = this.#previews.get(id);
    if (!pending || pending.senderId !== senderId) return Object.freeze({ discarded: false });
    this.#previews.delete(id);
    return Object.freeze({ discarded: true });
  }

  async list(taskId: unknown): Promise<{
    readonly transactions: readonly FileTransactionPublicRecord[]
  }> {
    const id = routeId(taskId, "File transaction task ID");
    const result = object(await this.#gateway.request(
      `/v1/goals/${id}/file-transactions`
    ), "File transaction list");
    if (!Array.isArray(result.transactions)) throw new Error("File transaction list is invalid");
    return Object.freeze({ transactions: Object.freeze(result.transactions.map(publicRecord)) });
  }

  async reconcile(input: unknown): Promise<FileTransactionReconcileResult> {
    const proposal = semanticReconciliation(input);
    const response = object(await this.#gateway.request(
      "/v1/goals/file-transactions/reconcile",
      jsonBody({
        schema_version: "herizon.file-transaction-reconciliation/v1",
        requester: { kind: "operator_ui", id: "desktop-main" },
        conversation_id: proposal.conversation_id,
        task_id: proposal.task_id,
        transaction_id: proposal.transaction_id
      })
    ), "File reconciliation response");
    exactKeys(response, [
      "allowed", "mode", "settled", "recorded", "transaction", "observation"
    ], "File reconciliation response");
    if (
      response.allowed !== true
      || (response.mode !== "apply" && response.mode !== "undo")
      || typeof response.settled !== "boolean"
      || typeof response.recorded !== "boolean"
    ) throw new Error("File reconciliation response is invalid");
    object(response.observation, "File reconciliation observation");
    const transactionRecord = object(response.transaction, "File reconciliation transaction");
    const hasUndoLineage = transactionRecord.undo_request !== null
      && transactionRecord.undo_request !== undefined;
    if ((response.mode === "undo") !== hasUndoLineage) {
      throw new Error("File reconciliation mode lineage is invalid");
    }
    const transaction = publicRecord(transactionRecord);
    if (
      transaction.task_id !== proposal.task_id
      || transaction.transaction_id !== proposal.transaction_id
    ) throw new Error("File reconciliation transaction lineage is invalid");
    const terminalStates = response.mode === "apply"
      ? new Set<FileTransactionState>(["applied", "failed"])
      : new Set<FileTransactionState>(["undone", "failed"]);
    if (
      response.settled
        ? !terminalStates.has(transaction.state)
        : transaction.state !== "uncertain"
    ) throw new Error("File reconciliation settled state is invalid");
    return Object.freeze({
      mode: response.mode,
      settled: response.settled,
      transaction
    });
  }

  async recoveryOptions(input: unknown): Promise<FileRecoveryOptionsResult> {
    const proposal = semanticRecoveryOptions(input);
    const response = object(await this.#gateway.request(
      "/v1/goals/file-transactions/recovery/options",
      jsonBody({
        schema_version: "herizon.file-recovery-options/v1",
        requester: { kind: "operator_ui", id: "desktop-main" },
        conversation_id: proposal.conversation_id,
        task_id: proposal.task_id,
        transaction_id: proposal.transaction_id
      })
    ), "File recovery options response");
    exactKeys(response, [
      "allowed", "mode", "anchor_digest", "choices"
    ], "File recovery options response");
    if (response.allowed !== true || (response.mode !== "apply" && response.mode !== "undo")) {
      throw new Error("File recovery options response is invalid");
    }
    sha256(response.anchor_digest, "File recovery options anchor digest");
    const choices = object(response.choices, "File recovery choices");
    exactKeys(choices, ["finish", "cancel"], "File recovery choices");
    return Object.freeze({
      mode: response.mode,
      choices: Object.freeze({
        finish: recoveryChoice(choices.finish, "Finish recovery choice"),
        cancel: recoveryChoice(choices.cancel, "Cancel recovery choice")
      })
    });
  }

  async prepareRecovery(senderId: number, input: unknown): Promise<FileRecoveryPrepareResult> {
    if (!Number.isInteger(senderId) || senderId <= 0) throw new Error("File recovery sender is invalid");
    const proposal = semanticRecoveryPrepare(input);
    const prepared = object(await this.#gateway.request(
      "/v1/goals/file-transactions/recovery/prepare",
      jsonBody({
        schema_version: "herizon.file-recovery-proposal/v1",
        request_key: proposal.request_key,
        requester: { kind: "operator_ui", id: "desktop-main" },
        conversation_id: proposal.conversation_id,
        task_id: proposal.task_id,
        transaction_id: proposal.transaction_id,
        intent: proposal.intent,
        timeout_ms: proposal.timeout_ms
      })
    ), "Prepared file recovery response");
    exactKeys(prepared, [
      "allowed", "admitted", "recovery", "steps", "execution_grant"
    ], "Prepared file recovery response");
    if (prepared.allowed !== true || typeof prepared.admitted !== "boolean") {
      throw new Error("Prepared file recovery response is invalid");
    }
    const record = recoveryRecord(prepared.recovery);
    if (
      record.taskId !== proposal.task_id
      || record.transactionId !== proposal.transaction_id
      || record.intent !== proposal.intent
    ) throw new Error("Prepared file recovery does not match its semantic proposal");
    const transaction = await this.#transactionFromLedger(
      proposal.task_id, proposal.transaction_id
    );
    if (prepared.execution_grant === null) {
      if (record.state === "prepared") throw new Error("Prepared recovery replay lacks an execution grant");
      return Object.freeze({ preview: null, transaction });
    }
    const grant = parseFileRecoveryExecutionGrant(
      prepared.execution_grant, { nowMs: this.#nowMs() }
    );
    if (
      grant.recovery_id !== record.recoveryId
      || grant.task_id !== proposal.task_id
      || grant.transaction_id !== proposal.transaction_id
      || grant.mode !== record.mode
      || grant.intent !== proposal.intent
      || grant.anchor_digest !== record.anchorDigest
      || record.state !== "prepared"
    ) throw new Error("Prepared file recovery lineage is invalid");
    const previewId = this.#previewId();
    const preview: FileRecoveryPreview = Object.freeze({
      preview_id: previewId,
      kind: "recovery",
      recovery_id: grant.recovery_id,
      task_id: grant.task_id,
      transaction_id: grant.transaction_id,
      mode: grant.mode,
      intent: grant.intent,
      steps: recoveryPreviewSteps(prepared.steps, grant),
      expires_at: grant.expires_at
    });
    this.#previews.set(previewId, Object.freeze({ kind: "recovery", senderId, grant }));
    return Object.freeze({ preview, transaction });
  }

  async executeRecovery(senderId: number, previewId: unknown): Promise<FileTransactionPublicRecord> {
    return this.#consume(senderId, previewId, "recovery", async (pending) => {
      const grant = pending.grant;
      const base = `/v1/goals/${routeId(grant.task_id, "File recovery task route")}`
        + `/file-transactions/${routeId(grant.transaction_id, "File recovery transaction route")}`
        + `/recoveries/${routeId(grant.recovery_id, "File recovery route")}`;
      let executionSession: string | null = null;
      const dependencies: FileRecoveryExecutionDependencies<FileTransactionPublicRecord> = {
        nowMs: () => this.#nowMs(),
        claimRecovery: async () => {
          const result = object(await this.#gateway.request(
            `${base}/executing`,
            jsonBody({ recovery_digest: grant.recovery_digest })
          ), "File recovery execution claim") as {
            state: string; execution_claimed: boolean; execution_session?: string;
          };
          if (typeof result.execution_session === "string") executionSession = result.execution_session;
          return result;
        },
        readyStep: async (_grant, session, ordinal) => object(await this.#gateway.request(
          `${base}/steps/${ordinal}/ready`,
          jsonBody({ recovery_digest: grant.recovery_digest, execution_session: session })
        ), "File recovery ready step") as {
          state: string; permit_claimed: boolean; step_token?: string;
        },
        permitStep: async (_grant, session, stepToken, ordinal) => object(
          await this.#gateway.request(
            `${base}/steps/${ordinal}/permit`,
            jsonBody({
              recovery_digest: grant.recovery_digest,
              execution_session: session,
              step_token: stepToken
            })
          ), "File recovery permitted step"
        ) as { state: string },
        fetchMaterial: async (_grant, session, stepToken, ordinal) => this.#gateway.request(
          `${base}/steps/${ordinal}/material`,
          jsonBody({
            recovery_digest: grant.recovery_digest,
            execution_session: session,
            step_token: stepToken
          })
        ),
        recordStep: async (_grant, session, stepToken, receipt) => {
          await this.#gateway.request(
            `${base}/steps/${receipt.ordinal}/receipt`,
            jsonBody({
              recovery_digest: grant.recovery_digest,
              execution_session: session,
              step_token: stepToken,
              receipt
            })
          );
        },
        recordReceipt: async (_grant, session, receipt: FileRecoveryReceipt) => {
          const result = object(await this.#gateway.request(
            `${base}/receipt`,
            jsonBody({
              recovery_digest: grant.recovery_digest,
              execution_session: session,
              receipt
            })
          ), "Recorded file recovery receipt");
          if (result.recorded !== true) throw new Error("File recovery receipt was not recorded");
          const recovered = recoveryRecord(result.recovery);
          if (
            recovered.recoveryId !== grant.recovery_id
            || recovered.taskId !== grant.task_id
            || recovered.transactionId !== grant.transaction_id
            || recovered.mode !== grant.mode
            || recovered.intent !== grant.intent
            || recovered.anchorDigest !== grant.anchor_digest
            || (receipt.effect_state === "recovered"
              ? recovered.state !== "recovered"
              : recovered.state !== "uncertain")
          ) throw new Error("Recorded file recovery receipt lineage is invalid");
          return this.#transactionFromLedger(grant.task_id, grant.transaction_id);
        }
      };
      const execute = this.#options.executeRecovery ?? executeWindowsFileRecovery;
      try {
        return await execute(grant, dependencies);
      } catch (error) {
        if (error instanceof NativeFileRecoveryUncertainError) {
          return this.#recoverRecord(grant.task_id, grant.transaction_id, publicFailure(error));
        }
        if (executionSession !== null) {
          try {
            const session = privateToken(executionSession, "File recovery execution session");
            const result = object(await this.#gateway.request(
              `${base}/abort`,
              jsonBody({ recovery_digest: grant.recovery_digest, execution_session: session })
            ), "Aborted pre-mutation file recovery");
            exactKeys(result, ["aborted", "recovery"], "Aborted pre-mutation file recovery");
            if (result.aborted !== true) throw new Error("Pre-mutation file recovery was not aborted");
            const aborted = recoveryRecord(result.recovery);
            if (
              aborted.recoveryId !== grant.recovery_id
              || aborted.taskId !== grant.task_id
              || aborted.transactionId !== grant.transaction_id
              || aborted.mode !== grant.mode
              || aborted.intent !== grant.intent
              || aborted.anchorDigest !== grant.anchor_digest
              || aborted.state !== "prepared"
            ) throw new Error("Aborted file recovery lineage is invalid");
            await this.#transactionFromLedger(grant.task_id, grant.transaction_id);
          } catch {
            throw publicFailure(error);
          }
        }
        throw publicFailure(error);
      }
    });
  }

  async prepareUndo(senderId: number, input: unknown): Promise<FileTransactionPrepareResult> {
    if (!Number.isInteger(senderId) || senderId <= 0) throw new Error("File undo sender is invalid");
    const proposal = semanticUndo(input);
    const prepared = object(await this.#gateway.request(
      "/v1/goals/file-transactions/undo/prepare",
      jsonBody({
        schema_version: "herizon.file-undo-proposal/v1",
        request_key: proposal.request_key,
        requester: { kind: "operator_ui", id: "desktop-main" },
        conversation_id: proposal.conversation_id,
        task_id: proposal.task_id,
        transaction_id: proposal.transaction_id,
        timeout_ms: proposal.timeout_ms
      })
    ), "Prepared file undo response");
    const transaction = publicRecord(prepared.transaction);
    if (
      transaction.task_id !== proposal.task_id
      || transaction.transaction_id !== proposal.transaction_id
    ) throw new Error("Prepared file undo does not match its semantic proposal");
    if (prepared.execution_grant === null) {
      if (transaction.state === "undo_prepared") throw new Error("Prepared undo replay lacks an execution grant");
      return Object.freeze({ preview: null, transaction });
    }
    const grant = parseFileUndoExecutionGrant(prepared.execution_grant, { nowMs: this.#nowMs() });
    if (
      grant.request.task_id !== proposal.task_id
      || grant.request.transaction_id !== proposal.transaction_id
      || grant.undo.request_key !== proposal.request_key
      || transaction.state !== "undo_prepared"
    ) throw new Error("Prepared file undo lineage is invalid");
    const previewId = this.#previewId();
    const preview = preparePreview(previewId, "undo", grant, prepared.steps);
    this.#previews.set(previewId, Object.freeze({ kind: "undo", senderId, grant }));
    return Object.freeze({ preview, transaction });
  }

  async executeUndo(senderId: number, previewId: unknown): Promise<FileTransactionPublicRecord> {
    return this.#consume(senderId, previewId, "undo", async (pending) => {
      const grant = pending.grant;
      const execute = this.#options.executeUndo ?? executeWindowsFileUndo;
      let executionSession: string | null = null;
      let consequential = false;
      let terminalAttempted = false;
      const dependencies: FileUndoExecutionDependencies<FileTransactionPublicRecord> = {
        claimExecution: async () => {
          const result = object(await this.#gateway.request(
            `/v1/goals/${routeId(grant.request.task_id, "File undo task route")}`
              + `/file-transactions/${routeId(grant.request.transaction_id, "File undo route")}/undo/executing`,
            jsonBody({ undo_digest: grant.undo_digest })
          ), "File undo execution claim");
          if (typeof result.execution_session === "string") executionSession = result.execution_session;
          return result as { state: string; execution_claimed: boolean; execution_session?: string };
        },
        readyStep: async (_grant, session, ordinal) => object(await this.#gateway.request(
          `/v1/goals/${routeId(grant.request.task_id, "File undo task route")}`
            + `/file-transactions/${routeId(grant.request.transaction_id, "File undo route")}`
            + `/undo/steps/${ordinal}/ready`,
          jsonBody({ undo_digest: grant.undo_digest, execution_session: session })
        ), "File undo ready step") as {
          state: string; permit_claimed: boolean; step_token?: string;
        },
        fetchCheckpointMaterial: async (_grant, session, stepToken, ordinal) => (
          this.#gateway.request(
            `/v1/goals/${routeId(grant.request.task_id, "File undo task route")}`
              + `/file-transactions/${routeId(grant.request.transaction_id, "File undo route")}`
              + `/undo/steps/${ordinal}/checkpoint-material`,
            jsonBody({
              undo_digest: grant.undo_digest,
              execution_session: session,
              step_token: stepToken
            })
          )
        ),
        permitStep: async (_grant, session, stepToken, ordinal, stepKind) => {
          const result = object(await this.#gateway.request(
            `/v1/goals/${routeId(grant.request.task_id, "File undo task route")}`
              + `/file-transactions/${routeId(grant.request.transaction_id, "File undo route")}`
              + `/undo/steps/${ordinal}/permit`,
            jsonBody({
              undo_digest: grant.undo_digest,
              execution_session: session,
              step_token: stepToken
            })
          ), "File undo permitted step");
          if (result.state === "running" && stepKind !== "validate_owned_postimage") consequential = true;
          return result as { state: string };
        },
        recordStep: async (_grant, session, stepToken, receipt) => {
          await this.#gateway.request(
            `/v1/goals/${routeId(grant.request.task_id, "File undo task route")}`
              + `/file-transactions/${routeId(grant.request.transaction_id, "File undo route")}`
              + `/undo/steps/${receipt.ordinal}/receipt`,
            jsonBody({
              undo_digest: grant.undo_digest,
              execution_session: session,
              step_token: stepToken,
              receipt
            })
          );
        },
        recordReceipt: async (_grant, session, receipt) => {
          terminalAttempted = true;
          return this.#recordUndoReceipt(grant, session, receipt);
        }
      };
      try {
        return await execute(grant, dependencies);
      } catch (error) {
        if (executionSession !== null) {
          if (terminalAttempted) {
            return this.#recoverRecord(
              grant.request.task_id, grant.request.transaction_id, error
            );
          }
          const receipt = terminalUndoReceipt(grant, consequential);
          parseFileUndoReceipt(
            receipt,
            parseFileUndoRequest(grant.undo),
            parseFileTransactionRequest(grant.request)
          );
          try {
            return await this.#recordUndoReceipt(
              grant,
              privateToken(executionSession, "File undo execution session"),
              receipt
            );
          } catch (receiptError) {
            return this.#recoverRecord(
              grant.request.task_id, grant.request.transaction_id, receiptError
            );
          }
        }
        throw publicFailure(error);
      }
    });
  }

  async #recordTransactionReceipt(
    grant: FileTransactionExecutionGrant,
    session: string,
    receipt: unknown
  ): Promise<FileTransactionPublicRecord> {
    const result = object(await this.#gateway.request(
      `/v1/goals/${routeId(grant.request.task_id, "File transaction task route")}`
        + `/file-transactions/${routeId(grant.request.transaction_id, "File transaction route")}/receipt`,
      jsonBody({ execution_session: session, receipt })
    ), "Recorded file transaction receipt");
    return publicRecord(result.transaction);
  }

  async #recordUndoReceipt(
    grant: FileUndoExecutionGrant,
    session: string,
    receipt: FileUndoReceiptObject
  ): Promise<FileTransactionPublicRecord> {
    const result = object(await this.#gateway.request(
      `/v1/goals/${routeId(grant.request.task_id, "File undo task route")}`
        + `/file-transactions/${routeId(grant.request.transaction_id, "File undo route")}/undo/receipt`,
      jsonBody({ execution_session: session, receipt })
    ), "Recorded file undo receipt");
    return publicRecord(result.transaction);
  }

  async #recoverRecord(
    taskId: string,
    transactionId: string,
    receiptFailure: unknown
  ): Promise<FileTransactionPublicRecord> {
    try {
      const ledger = await this.list(taskId);
      const record = ledger.transactions.find(
        (candidate) => candidate.transaction_id === transactionId
      );
      if (record) return record;
    } catch {
      throw receiptFailure;
    }
    throw receiptFailure;
  }

  async #transactionFromLedger(
    taskId: string,
    transactionId: string
  ): Promise<FileTransactionPublicRecord> {
    const ledger = await this.list(taskId);
    const record = ledger.transactions.find(
      (candidate) => candidate.transaction_id === transactionId
    );
    if (!record) throw new Error("File transaction durable record is unavailable");
    return record;
  }

  async #consume<T extends PendingPreview["kind"]>(
    senderId: number,
    previewId: unknown,
    kind: T,
    run: (pending: Extract<PendingPreview, { kind: T }>) => Promise<FileTransactionPublicRecord>
  ): Promise<FileTransactionPublicRecord> {
    const id = stableId(previewId, "File transaction preview ID");
    const pending = this.#previews.get(id);
    if (!pending || pending.kind !== kind || pending.senderId !== senderId) {
      throw new Error("File transaction preview is unavailable for this sender");
    }
    this.#previews.delete(id);
    if (this.#nowMs() > Date.parse(pending.grant.expires_at)) {
      throw new Error("File transaction preview expired");
    }
    return run(pending as Extract<PendingPreview, { kind: T }>);
  }
}

export function gatewayFromProvider(provider: () => GatewayLike): GatewayLike {
  return Object.freeze({
    request: <T>(path: string, init?: RequestInit) => provider().request<T>(path, init)
  });
}
