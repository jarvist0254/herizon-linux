import { createHash } from "node:crypto";

export const FILE_TRANSACTION_SCHEMA_VERSION = "herizon.files.transaction/v1" as const;
export const FILE_UNDO_SCHEMA_VERSION = "herizon.files.undo/v1" as const;
export const FILE_TRANSACTION_RECEIPT_SCHEMA_VERSION = "herizon.files.receipt/v1" as const;
export const FILE_UNDO_RECEIPT_SCHEMA_VERSION = "herizon.files.undo-receipt/v1" as const;
export const FILE_UNDO_STEP_RECEIPT_SCHEMA_VERSION = "herizon.files.undo-step-receipt/v1" as const;
const ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const DIGEST = /^[0-9a-f]{64}$/;
const UNSIGNED = /^(?:0|[1-9]\d{0,18})$/;
const INVALID = new Set([...`<>:"|?*`]);
const RESERVED = new Set([
  "CON", "PRN", "AUX", "NUL",
  ...Array.from({ length: 9 }, (_, i) => `COM${i + 1}`),
  ...Array.from({ length: 9 }, (_, i) => `LPT${i + 1}`)
]);

export class FileTransactionContractError extends Error {}
type RecordValue = Record<string, unknown>;

function object(value: unknown, label: string): RecordValue {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new FileTransactionContractError(`${label} must be an object`);
  }
  return value as RecordValue;
}

function exactKeys(value: RecordValue, expected: string[], label: string): void {
  const actual = Object.keys(value).sort(); const wanted = [...expected].sort();
  if (actual.length !== wanted.length || actual.some((key, i) => key !== wanted[i])) {
    throw new FileTransactionContractError(`${label} fields are invalid`);
  }
}

function stableId(value: unknown, label: string): string {
  if (typeof value !== "string" || !ID.test(value)) {
    throw new FileTransactionContractError(`${label} must be a stable ID`);
  }
  return value;
}

function digest(value: unknown, label: string): string {
  if (typeof value !== "string" || !DIGEST.test(value)) {
    throw new FileTransactionContractError(`${label} must be a lowercase SHA-256`);
  }
  return value;
}

function integer(value: unknown, label: string, min: number, max: number): number {
  if (!Number.isInteger(value) || (value as number) < min || (value as number) > max) {
    throw new FileTransactionContractError(`${label} is outside its integer bound`);
  }
  return value as number;
}

function documentRef(value: unknown, label: string): string {
  if (typeof value !== "string" || !value || value.length > 500 || [...value].some((c) => c.charCodeAt(0) < 32 || c.charCodeAt(0) === 127)) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  const result = value.replace(/\\/g, "/"); const parts = result.split("/");
  const invalid = parts.some((part) => {
    const stem = part.replace(/[ .]+$/u, "").split(".", 1)[0]?.toUpperCase();
    return !part || part === "." || part === ".." || part !== part.replace(/[ .]+$/u, "")
      || [...part].some((char) => INVALID.has(char)) || (stem !== undefined && RESERVED.has(stem));
  });
  if (result.startsWith("/") || /^[A-Za-z]:/.test(result) || invalid) {
    throw new FileTransactionContractError(`${label} must be a clean registered-root-relative path`);
  }
  return result;
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value === "string" || typeof value === "boolean") return JSON.stringify(value);
  if (typeof value === "number" && Number.isFinite(value)) return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") {
    const record = value as RecordValue;
    return `{${Object.keys(record).sort().map((key) => `${JSON.stringify(key)}:${canonicalJson(record[key])}`).join(",")}}`;
  }
  throw new FileTransactionContractError("value is not canonical JSON");
}

export type FileFact = { sha256: string; bytes: number; mtime_ns: string; file_identity: string };
export type FileDestinationPrecondition = { kind: "absent" } | { kind: "present"; file: FileFact };
export type FileTransactionDestination = {
  root_id: string; root_binding_digest: string; document_ref: string;
  policy: "refuse" | "replace"; precondition: FileDestinationPrecondition;
};
export type FileTransactionEdit = { encoding: "utf-8"; old: string; new: string };
export type FileTransactionRequestObject = {
  schema_version: typeof FILE_TRANSACTION_SCHEMA_VERSION;
  transaction_id: string; task_id: string; request_key: string;
  capability_id: "files.transaction";
  requester: { kind: "operator_ui" | "main_model" | "team_member"; id: string };
  authority: { reference: string; root_ids: string[]; effect: "write_files" };
  operation: "edit" | "copy" | "move" | "rename";
  source: { root_id: string; root_binding_digest: string; document_ref: string; selection_id: string; precondition: FileFact };
  destination: FileTransactionDestination | null;
  edit: FileTransactionEdit | null; timeout_ms: number;
};

function fileFact(value: unknown, label: string): FileFact {
  const item = object(value, label);
  exactKeys(item, ["sha256", "bytes", "mtime_ns", "file_identity"], label);
  if (typeof item.mtime_ns !== "string" || !UNSIGNED.test(item.mtime_ns) || BigInt(item.mtime_ns) > 9_223_372_036_854_775_807n) {
    throw new FileTransactionContractError(`${label}.mtime_ns is invalid`);
  }
  return {
    sha256: digest(item.sha256, `${label}.sha256`),
    bytes: integer(item.bytes, `${label}.bytes`, 0, 1_000_000_000),
    mtime_ns: item.mtime_ns,
    file_identity: stableId(item.file_identity, `${label}.file_identity`)
  };
}

function editText(value: unknown, label: string, allowEmpty = false): string {
  if (
    typeof value !== "string"
    || (!allowEmpty && value.length === 0)
    || value.includes("\0")
    || /[\uD800-\uDFFF]/u.test(value)
  ) {
    throw new FileTransactionContractError(`${label} must contain valid text`);
  }
  if (Buffer.byteLength(value, "utf8") > 1_000_000) {
    throw new FileTransactionContractError(`${label} exceeds 1000000 UTF-8 bytes`);
  }
  return value;
}

export class ParsedFileTransactionRequest {
  readonly digest: string;
  constructor(private readonly value: FileTransactionRequestObject) {
    this.digest = createHash("sha256").update(canonicalJson(value), "utf8").digest("hex");
  }
  get operation() { return this.value.operation; }
  get transaction_id() { return this.value.transaction_id; }
  get task_id() { return this.value.task_id; }
  get source() { return { ...this.value.source, precondition: { ...this.value.source.precondition } }; }
  get destination() {
    if (this.value.destination === null) return null;
    const precondition = this.value.destination.precondition.kind === "present"
      ? { kind: "present" as const, file: { ...this.value.destination.precondition.file } }
      : { kind: "absent" as const };
    return { ...this.value.destination, precondition };
  }
  get edit() { return this.value.edit === null ? null : { ...this.value.edit }; }
  get timeout_ms() { return this.value.timeout_ms; }
  toPublicObject(): FileTransactionRequestObject {
    return {
      ...this.value,
      requester: { ...this.value.requester },
      authority: { ...this.value.authority, root_ids: [...this.value.authority.root_ids] },
      source: { ...this.value.source, precondition: { ...this.value.source.precondition } },
      destination: this.destination,
      edit: this.value.edit === null ? null : { ...this.value.edit }
    };
  }
}

export function parseFileTransactionRequest(payload: unknown): ParsedFileTransactionRequest {
  const value = object(payload, "file transaction");
  exactKeys(value, [
    "schema_version", "transaction_id", "task_id", "request_key", "capability_id",
    "requester", "authority", "operation", "source", "destination", "edit", "timeout_ms"
  ], "file transaction");
  if (value.schema_version !== FILE_TRANSACTION_SCHEMA_VERSION || value.capability_id !== "files.transaction") {
    throw new FileTransactionContractError("unsupported file transaction contract");
  }
  if (!["edit", "copy", "move", "rename"].includes(value.operation as string)) {
    throw new FileTransactionContractError("unsupported file transaction operation");
  }
  const operation = value.operation as FileTransactionRequestObject["operation"];
  const requester = object(value.requester, "requester"); exactKeys(requester, ["kind", "id"], "requester");
  if (!["operator_ui", "main_model", "team_member"].includes(requester.kind as string)) {
    throw new FileTransactionContractError("requester.kind is unsupported");
  }
  const requesterKind = requester.kind as FileTransactionRequestObject["requester"]["kind"];
  const requesterId = stableId(requester.id, "requester.id");
  const authority = object(value.authority, "authority"); exactKeys(authority, ["reference", "root_ids", "effect"], "authority");
  if (authority.effect !== "write_files" || !Array.isArray(authority.root_ids) || authority.root_ids.length < 1 || authority.root_ids.length > 4) {
    throw new FileTransactionContractError("file transaction authority is invalid");
  }
  const rootIds = authority.root_ids.map((root) => stableId(root, "authority.root_ids item"));
  if (new Set(rootIds).size !== rootIds.length) throw new FileTransactionContractError("authority roots must be unique");
  const source = object(value.source, "source"); exactKeys(source, ["root_id", "root_binding_digest", "document_ref", "selection_id", "precondition"], "source");
  const sourceRoot = stableId(source.root_id, "source.root_id");
  const sourceRef = documentRef(source.document_ref, "source.document_ref");
  if (!rootIds.includes(sourceRoot)) throw new FileTransactionContractError("transaction root is not authorized");
  let destinationValue: FileTransactionDestination | null = null;
  let editValue: FileTransactionEdit | null = null;
  if (operation === "edit") {
    if (value.destination !== null) throw new FileTransactionContractError("edit destination must be null");
    const edit = object(value.edit, "edit"); exactKeys(edit, ["encoding", "old", "new"], "edit");
    if (edit.encoding !== "utf-8") throw new FileTransactionContractError("edit encoding must be utf-8");
    editValue = {
      encoding: "utf-8",
      old: editText(edit.old, "edit.old", true),
      new: editText(edit.new, "edit.new", true)
    };
    if (editValue.old === editValue.new) {
      throw new FileTransactionContractError("edit must change content");
    }
    const oldBytes = Buffer.from(editValue.old, "utf8");
    const sourceFact = fileFact(source.precondition, "source.precondition");
    if (
      sourceFact.sha256 !== createHash("sha256").update(oldBytes).digest("hex")
      || sourceFact.bytes !== oldBytes.byteLength
    ) {
      throw new FileTransactionContractError("edit.old does not match the selected source bytes");
    }
  } else {
    if (value.edit !== null) throw new FileTransactionContractError("path operation edit must be null");
    const destination = object(value.destination, "destination"); exactKeys(destination, ["root_id", "root_binding_digest", "document_ref", "policy", "precondition"], "destination");
    const destinationRoot = stableId(destination.root_id, "destination.root_id");
    if (!rootIds.includes(destinationRoot)) throw new FileTransactionContractError("transaction root is not authorized");
    if (destination.policy !== "refuse" && destination.policy !== "replace") {
      throw new FileTransactionContractError("destination policy is unsupported");
    }
    const precondition = object(destination.precondition, "destination.precondition");
    let destinationPrecondition: FileDestinationPrecondition;
    if (destination.policy === "refuse") {
      exactKeys(precondition, ["kind"], "destination.precondition");
      if (precondition.kind !== "absent") throw new FileTransactionContractError("refuse destination must be absent");
      destinationPrecondition = { kind: "absent" };
    } else {
      exactKeys(precondition, ["kind", "file"], "destination.precondition");
      if (precondition.kind !== "present") throw new FileTransactionContractError("replace destination must be present");
      destinationPrecondition = { kind: "present", file: fileFact(precondition.file, "destination.precondition.file") };
    }
    const destinationRef = documentRef(destination.document_ref, "destination.document_ref");
    if (sourceRoot === destinationRoot && sourceRef.toLowerCase() === destinationRef.toLowerCase()) throw new FileTransactionContractError("source and destination must be different");
    if (operation === "rename") {
      const parent = (ref: string) => ref.includes("/") ? ref.slice(0, ref.lastIndexOf("/")) : "";
      if (sourceRoot !== destinationRoot || parent(sourceRef) !== parent(destinationRef)) {
        throw new FileTransactionContractError("rename source and destination must have the same root and same parent");
      }
    }
    destinationValue = {
      root_id: destinationRoot,
      root_binding_digest: digest(destination.root_binding_digest, "destination.root_binding_digest"),
      document_ref: destinationRef,
      policy: destination.policy,
      precondition: destinationPrecondition
    };
  }
  return new ParsedFileTransactionRequest({
    schema_version: FILE_TRANSACTION_SCHEMA_VERSION,
    transaction_id: stableId(value.transaction_id, "transaction_id"),
    task_id: stableId(value.task_id, "task_id"),
    request_key: stableId(value.request_key, "request_key"), capability_id: "files.transaction",
    requester: { kind: requesterKind, id: requesterId },
    authority: { reference: stableId(authority.reference, "authority.reference"), root_ids: rootIds, effect: "write_files" },
    operation,
    source: {
      root_id: sourceRoot, root_binding_digest: digest(source.root_binding_digest, "source.root_binding_digest"),
      document_ref: sourceRef, selection_id: stableId(source.selection_id, "source.selection_id"),
      precondition: fileFact(source.precondition, "source.precondition")
    },
    destination: destinationValue,
    edit: editValue, timeout_ms: integer(value.timeout_ms, "timeout_ms", 500, 30_000)
  });
}

export type FileUndoRequestObject = Readonly<{
  schema_version: typeof FILE_UNDO_SCHEMA_VERSION;
  undo_id: string;
  transaction_id: string;
  task_id: string;
  request_key: string;
  requester: Readonly<FileTransactionRequestObject["requester"]>;
  authority: Readonly<{
    reference: string;
    root_ids: readonly string[];
    effect: "write_files";
  }>;
  timeout_ms: number;
}>;

export type FileTransactionReceiptObject = Readonly<{
  schema_version: typeof FILE_TRANSACTION_RECEIPT_SCHEMA_VERSION;
  transaction_id: string;
  task_id: string;
  request_digest: string;
  capability_id: "files.transaction";
  effect_state: "applied" | "failed" | "uncertain";
  operation: FileTransactionRequestObject["operation"];
  source_postcondition: Readonly<FileFact> | null;
  destination_postcondition: Readonly<FileFact> | null;
  verification: "PASS" | "FAIL" | "UNCERTAIN";
  error_code: string | null;
}>;

export type FileUndoStepReceiptObject = Readonly<{
  schema_version: typeof FILE_UNDO_STEP_RECEIPT_SCHEMA_VERSION;
  undo_id: string;
  transaction_id: string;
  task_id: string;
  undo_digest: string;
  ordinal: number;
  step_kind: string;
  verification: "CONFIRMED" | "CONFLICT";
  evidence: Readonly<{
    source: Readonly<FileFact> | null;
    destination?: Readonly<FileFact> | null;
    staged?: Readonly<FileFact> | null;
    backup?: Readonly<FileFact> | null;
    quarantine?: Readonly<FileFact> | null;
  }>;
}>;

export type FileUndoReceiptObject = Readonly<{
  schema_version: typeof FILE_UNDO_RECEIPT_SCHEMA_VERSION;
  undo_id: string;
  transaction_id: string;
  task_id: string;
  undo_digest: string;
  effect_state: "undone" | "undo_conflict" | "failed" | "uncertain";
  source_postcondition: Readonly<FileFact> | null;
  destination_postcondition: Readonly<FileFact> | null;
  verification: "PASS" | "CONFLICT" | "FAIL" | "UNCERTAIN";
  error_code: string | null;
}>;

function cloneFileFact(value: Readonly<FileFact> | null): FileFact | null {
  return value === null ? null : { ...value };
}

function sameFileFact(left: Readonly<FileFact> | null, right: Readonly<FileFact> | null): boolean {
  return left === null || right === null
    ? left === right
    : left.sha256 === right.sha256
      && left.bytes === right.bytes
      && left.mtime_ns === right.mtime_ns
      && left.file_identity === right.file_identity;
}

function sameFileContent(left: Readonly<FileFact> | null, right: Readonly<FileFact>): boolean {
  return left !== null && left.sha256 === right.sha256 && left.bytes === right.bytes;
}

function parseRequester(value: unknown): FileTransactionRequestObject["requester"] {
  const requester = object(value, "requester");
  exactKeys(requester, ["kind", "id"], "requester");
  if (!["operator_ui", "main_model", "team_member"].includes(requester.kind as string)) {
    throw new FileTransactionContractError("requester.kind is unsupported");
  }
  return {
    kind: requester.kind as FileTransactionRequestObject["requester"]["kind"],
    id: stableId(requester.id, "requester.id")
  };
}

function parseAuthority(value: unknown): FileTransactionRequestObject["authority"] {
  const authority = object(value, "authority");
  exactKeys(authority, ["reference", "root_ids", "effect"], "authority");
  if (authority.effect !== "write_files") {
    throw new FileTransactionContractError("authority.effect must be write_files");
  }
  if (!Array.isArray(authority.root_ids) || authority.root_ids.length < 1 || authority.root_ids.length > 4) {
    throw new FileTransactionContractError("authority.root_ids must contain 1-4 roots");
  }
  const rootIds = authority.root_ids.map((root) => stableId(root, "authority.root_ids item"));
  if (new Set(rootIds).size !== rootIds.length) {
    throw new FileTransactionContractError("authority.root_ids must be unique");
  }
  return {
    reference: stableId(authority.reference, "authority.reference"),
    root_ids: rootIds,
    effect: "write_files"
  };
}

export class ParsedFileUndoRequest {
  readonly digest: string;

  constructor(private readonly value: FileUndoRequestObject) {
    this.digest = createHash("sha256").update(canonicalJson(value), "utf8").digest("hex");
  }

  get schema_version() { return this.value.schema_version; }
  get undo_id() { return this.value.undo_id; }
  get transaction_id() { return this.value.transaction_id; }
  get task_id() { return this.value.task_id; }
  get request_key() { return this.value.request_key; }
  get requester() { return { ...this.value.requester }; }
  get authority() { return { ...this.value.authority, root_ids: [...this.value.authority.root_ids] }; }
  get timeout_ms() { return this.value.timeout_ms; }

  toPublicObject(): FileUndoRequestObject {
    return {
      ...this.value,
      requester: { ...this.value.requester },
      authority: { ...this.value.authority, root_ids: [...this.value.authority.root_ids] }
    };
  }

  toJSON(): FileUndoRequestObject { return this.toPublicObject(); }
}

export class ParsedFileTransactionReceipt {
  constructor(private readonly value: FileTransactionReceiptObject) {}

  get schema_version() { return this.value.schema_version; }
  get transaction_id() { return this.value.transaction_id; }
  get task_id() { return this.value.task_id; }
  get request_digest() { return this.value.request_digest; }
  get capability_id() { return this.value.capability_id; }
  get effect_state() { return this.value.effect_state; }
  get operation() { return this.value.operation; }
  get source_postcondition() { return cloneFileFact(this.value.source_postcondition); }
  get destination_postcondition() { return cloneFileFact(this.value.destination_postcondition); }
  get verification() { return this.value.verification; }
  get error_code() { return this.value.error_code; }
  get taskPhase(): "completed" | "partial" | "failed" {
    if (this.value.effect_state === "applied") return "completed";
    return this.value.effect_state === "uncertain" ? "partial" : "failed";
  }
  get task_phase(): "completed" | "partial" | "failed" { return this.taskPhase; }

  toPublicObject(): FileTransactionReceiptObject {
    return {
      ...this.value,
      source_postcondition: cloneFileFact(this.value.source_postcondition),
      destination_postcondition: cloneFileFact(this.value.destination_postcondition)
    };
  }

  toJSON(): FileTransactionReceiptObject { return this.toPublicObject(); }
}

export class ParsedFileUndoStepReceipt {
  constructor(private readonly value: FileUndoStepReceiptObject) {}

  get schema_version() { return this.value.schema_version; }
  get undo_id() { return this.value.undo_id; }
  get transaction_id() { return this.value.transaction_id; }
  get task_id() { return this.value.task_id; }
  get undo_digest() { return this.value.undo_digest; }
  get ordinal() { return this.value.ordinal; }
  get step_kind() { return this.value.step_kind; }
  get verification() { return this.value.verification; }
  get evidence() {
    const evidence: {
      source: FileFact | null;
      destination?: FileFact | null;
      staged?: FileFact | null;
      backup?: FileFact | null;
      quarantine?: FileFact | null;
    } = {
      source: cloneFileFact(this.value.evidence.source)
    };
    if (this.value.evidence.destination !== undefined) {
      evidence.destination = cloneFileFact(this.value.evidence.destination);
    }
    if (this.value.evidence.staged !== undefined) {
      evidence.staged = cloneFileFact(this.value.evidence.staged);
    }
    if (this.value.evidence.backup !== undefined) {
      evidence.backup = cloneFileFact(this.value.evidence.backup);
    }
    if (this.value.evidence.quarantine !== undefined) {
      evidence.quarantine = cloneFileFact(this.value.evidence.quarantine);
    }
    return evidence;
  }

  toPublicObject(): FileUndoStepReceiptObject {
    return { ...this.value, evidence: this.evidence };
  }

  toJSON(): FileUndoStepReceiptObject { return this.toPublicObject(); }
}

export class ParsedFileUndoReceipt {
  constructor(private readonly value: FileUndoReceiptObject) {}

  get schema_version() { return this.value.schema_version; }
  get undo_id() { return this.value.undo_id; }
  get transaction_id() { return this.value.transaction_id; }
  get task_id() { return this.value.task_id; }
  get undo_digest() { return this.value.undo_digest; }
  get effect_state() { return this.value.effect_state; }
  get source_postcondition() { return cloneFileFact(this.value.source_postcondition); }
  get destination_postcondition() { return cloneFileFact(this.value.destination_postcondition); }
  get verification() { return this.value.verification; }
  get error_code() { return this.value.error_code; }
  get taskPhase(): "completed" | "partial" | "failed" {
    if (this.value.effect_state === "undone") return "completed";
    if (this.value.effect_state === "undo_conflict" || this.value.effect_state === "uncertain") return "partial";
    return "failed";
  }
  get task_phase(): "completed" | "partial" | "failed" { return this.taskPhase; }

  toPublicObject(): FileUndoReceiptObject {
    return {
      ...this.value,
      source_postcondition: cloneFileFact(this.value.source_postcondition),
      destination_postcondition: cloneFileFact(this.value.destination_postcondition)
    };
  }

  toJSON(): FileUndoReceiptObject { return this.toPublicObject(); }
}

export function parseFileUndoRequest(payload: unknown): ParsedFileUndoRequest {
  const value = object(payload, "file undo");
  exactKeys(value, [
    "schema_version", "undo_id", "transaction_id", "task_id", "request_key",
    "requester", "authority", "timeout_ms"
  ], "file undo");
  if (value.schema_version !== FILE_UNDO_SCHEMA_VERSION) {
    throw new FileTransactionContractError("unsupported file undo schema");
  }
  return new ParsedFileUndoRequest({
    schema_version: FILE_UNDO_SCHEMA_VERSION,
    undo_id: stableId(value.undo_id, "undo_id"),
    transaction_id: stableId(value.transaction_id, "transaction_id"),
    task_id: stableId(value.task_id, "task_id"),
    request_key: stableId(value.request_key, "request_key"),
    requester: parseRequester(value.requester),
    authority: parseAuthority(value.authority),
    timeout_ms: integer(value.timeout_ms, "timeout_ms", 500, 30_000)
  });
}

export function parseFileTransactionReceipt(
  payload: unknown,
  request?: ParsedFileTransactionRequest
): ParsedFileTransactionReceipt {
  if (!(request instanceof ParsedFileTransactionRequest)) {
    throw new FileTransactionContractError(
      "file transaction receipt verification requires its authorized request"
    );
  }
  const value = object(payload, "file transaction receipt");
  exactKeys(value, [
    "schema_version", "transaction_id", "task_id", "request_digest",
    "capability_id", "effect_state", "operation", "source_postcondition",
    "destination_postcondition", "verification", "error_code"
  ], "file transaction receipt");
  if (value.schema_version !== FILE_TRANSACTION_RECEIPT_SCHEMA_VERSION) {
    throw new FileTransactionContractError("unsupported file transaction receipt schema");
  }
  if (value.capability_id !== "files.transaction") {
    throw new FileTransactionContractError("unsupported file transaction receipt capability");
  }
  const transactionId = stableId(value.transaction_id, "transaction_id");
  const taskId = stableId(value.task_id, "task_id");
  const requestDigest = digest(value.request_digest, "request_digest");
  const operation = value.operation;
  if (!["edit", "copy", "move", "rename"].includes(operation as string)) {
    throw new FileTransactionContractError("file transaction operation is unsupported");
  }
  if (
    transactionId !== request.transaction_id
    || taskId !== request.task_id
    || requestDigest !== request.digest
    || operation !== request.operation
  ) {
    throw new FileTransactionContractError("file transaction receipt lineage does not match");
  }
  const effectState = value.effect_state as FileTransactionReceiptObject["effect_state"];
  const expectedVerification = effectState === "applied"
    ? "PASS"
    : effectState === "failed"
      ? "FAIL"
      : effectState === "uncertain"
        ? "UNCERTAIN"
        : null;
  if (expectedVerification === null || value.verification !== expectedVerification) {
    throw new FileTransactionContractError("receipt verification does not match effect state");
  }
  const sourcePost = value.source_postcondition === null
    ? null
    : fileFact(value.source_postcondition, "source_postcondition");
  const destinationPost = value.destination_postcondition === null
    ? null
    : fileFact(value.destination_postcondition, "destination_postcondition");
  let errorCode: string | null;
  if (effectState === "applied") {
    if (value.error_code !== null) {
      throw new FileTransactionContractError("applied receipt cannot contain an error code");
    }
    if (operation === "edit") {
      if (sourcePost === null || destinationPost !== null) {
        throw new FileTransactionContractError("applied edit receipt lacks its source postimage");
      }
      const newBytes = Buffer.from(request.edit!.new, "utf8");
      if (
        sourcePost.sha256 !== createHash("sha256").update(newBytes).digest("hex")
        || sourcePost.bytes !== newBytes.byteLength
      ) {
        throw new FileTransactionContractError(
          "applied edit receipt does not bind the exact new edit content"
        );
      }
    } else if (operation === "copy") {
      if (!sameFileFact(sourcePost, request.source.precondition) || destinationPost === null) {
        throw new FileTransactionContractError("applied copy receipt lacks exact postimages");
      }
    } else if (sourcePost !== null || destinationPost === null) {
      throw new FileTransactionContractError("applied move receipt lacks exact postimages");
    }
    if (
      destinationPost !== null
      && (
        destinationPost.sha256 !== request.source.precondition.sha256
        || destinationPost.bytes !== request.source.precondition.bytes
      )
    ) {
      throw new FileTransactionContractError("destination postimage content does not match source");
    }
    if (
      operation === "rename"
      && destinationPost !== null
      && destinationPost.file_identity !== request.source.precondition.file_identity
    ) {
      throw new FileTransactionContractError("rename did not preserve the source file identity");
    }
    errorCode = null;
  } else {
    if (sourcePost !== null || destinationPost !== null) {
      throw new FileTransactionContractError("non-applied receipt cannot claim postimages");
    }
    errorCode = stableId(value.error_code, "error_code");
  }
  return new ParsedFileTransactionReceipt({
    schema_version: FILE_TRANSACTION_RECEIPT_SCHEMA_VERSION,
    transaction_id: transactionId,
    task_id: taskId,
    request_digest: requestDigest,
    capability_id: "files.transaction",
    effect_state: effectState,
    operation: operation as FileTransactionRequestObject["operation"],
    source_postcondition: sourcePost,
    destination_postcondition: destinationPost,
    verification: expectedVerification,
    error_code: errorCode
  });
}

export function parseFileUndoStepReceipt(
  payload: unknown,
  undo: ParsedFileUndoRequest | undefined,
  transaction: ParsedFileTransactionRequest | undefined,
  appliedReceipt: ParsedFileTransactionReceipt | undefined,
  expected: { ordinal: number; stepKind: string }
): ParsedFileUndoStepReceipt {
  if (
    !(undo instanceof ParsedFileUndoRequest)
    || !(transaction instanceof ParsedFileTransactionRequest)
    || !(appliedReceipt instanceof ParsedFileTransactionReceipt)
  ) {
    throw new FileTransactionContractError("file undo step receipt requires its authorized lineage");
  }
  const value = object(payload, "file undo step receipt");
  exactKeys(value, [
    "schema_version", "undo_id", "transaction_id", "task_id", "undo_digest",
    "ordinal", "step_kind", "verification", "evidence"
  ], "file undo step receipt");
  if (value.schema_version !== FILE_UNDO_STEP_RECEIPT_SCHEMA_VERSION) {
    throw new FileTransactionContractError("unsupported file undo step receipt schema");
  }
  const ordinal = integer(value.ordinal, "ordinal", 0, 15);
  const stepKind = stableId(value.step_kind, "step_kind");
  if (
    stableId(value.undo_id, "undo_id") !== undo.undo_id
    || stableId(value.transaction_id, "transaction_id") !== transaction.transaction_id
    || stableId(value.task_id, "task_id") !== transaction.task_id
    || digest(value.undo_digest, "undo_digest") !== undo.digest
    || ordinal !== expected.ordinal
    || stepKind !== expected.stepKind
  ) {
    throw new FileTransactionContractError("file undo step receipt lineage does not match");
  }
  if (value.verification !== "CONFIRMED" && value.verification !== "CONFLICT") {
    throw new FileTransactionContractError("undo step verification must be CONFIRMED or CONFLICT");
  }
  const verification = value.verification;
  const evidence = object(value.evidence, "undo step evidence");
  const editKinds = [
    "validate_owned_postimage", "stage_checkpoint_restore", "park_edit_postimage",
    "publish_checkpoint_restore", "remove_undo_backup", "verify_restored"
  ];
  const isEditStep = transaction.operation === "edit" && editKinds.includes(stepKind);
  const transactionDestination = transaction.destination;
  const isReplace = transaction.operation !== "edit"
    && transactionDestination !== null
    && transactionDestination.policy === "replace";
  const replaceKinds = [
    "validate_owned_postimage", "stage_source_restore", "publish_source_restore",
    "park_owned_destination", "restore_source", "restore_destination",
    "remove_undo_quarantine", "verify_restored"
  ];
  const isReplaceStep = isReplace && replaceKinds.includes(stepKind);
  exactKeys(evidence, isEditStep
    ? ["source", "staged", "backup"]
    : isReplaceStep
      ? stepKind === "stage_source_restore"
        ? ["source", "destination", "staged", "backup", "quarantine"]
        : ["source", "destination", "backup", "quarantine"]
      : stepKind === "stage_source_restore"
        ? ["source", "destination", "staged"]
        : ["source", "destination"], "undo step evidence");
  const source = evidence.source === null
    ? null
    : fileFact(evidence.source, "undo step evidence.source");
  const destination = isEditStep || evidence.destination === null
    ? null
    : fileFact(evidence.destination, "undo step evidence.destination");
  const staged = stepKind === "stage_source_restore" || (isEditStep && evidence.staged !== null)
    ? fileFact(evidence.staged, "undo step evidence.staged") : null;
  const backup = (isEditStep || isReplaceStep) && evidence.backup !== null
    ? fileFact(evidence.backup, "undo step evidence.backup") : null;
  const quarantine = isReplaceStep && evidence.quarantine !== null
    ? fileFact(evidence.quarantine, "undo step evidence.quarantine") : null;
  const expectedDestination = isReplace
    && transactionDestination!.precondition.kind === "present"
    ? transactionDestination!.precondition.file
    : null;
  if (stepKind === "validate_owned_postimage") {
    const matchesOwnedPostimage = isReplace
      ? (transaction.operation === "copy"
          ? source !== null
          : sameFileFact(source, appliedReceipt.source_postcondition))
        && sameFileFact(destination, appliedReceipt.destination_postcondition)
        && sameFileFact(backup, expectedDestination)
        && quarantine === null
      : transaction.operation === "edit"
      ? sameFileFact(source, appliedReceipt.source_postcondition) && staged === null && backup === null
      : sameFileFact(destination, appliedReceipt.destination_postcondition)
        && (transaction.operation === "copy"
          || sameFileFact(source, appliedReceipt.source_postcondition));
    if (verification === "CONFIRMED" && !matchesOwnedPostimage) {
      throw new FileTransactionContractError("confirmed undo target does not match the owned postimage");
    }
    if (verification === "CONFLICT" && matchesOwnedPostimage) {
      throw new FileTransactionContractError("undo conflict receipt still matches the owned postimage");
    }
  } else if (isReplaceStep) {
    if (verification !== "CONFIRMED") {
      throw new FileTransactionContractError("undo mutation and verification steps must be CONFIRMED");
    }
    const original = transaction.source.precondition;
    const restoredSource = transaction.operation === "copy"
      ? source !== null
      : transaction.operation === "move"
        ? sameFileContent(source, original)
        : sameFileFact(source, original);
    const validKind = stepKind === "stage_source_restore"
      || stepKind === "publish_source_restore"
      ? transaction.operation === "move"
      : stepKind === "park_owned_destination"
        || stepKind === "remove_undo_quarantine"
        ? transaction.operation === "copy" || transaction.operation === "move"
        : stepKind === "restore_source"
          ? transaction.operation === "move" || transaction.operation === "rename"
          : ["restore_destination", "verify_restored"].includes(stepKind);
    if (!validKind) {
      throw new FileTransactionContractError(
        `${stepKind} is invalid for this operation and destination policy`
      );
    }
    const ownedDestination = appliedReceipt.destination_postcondition;
    const validEvidence = stepKind === "stage_source_restore"
      ? source === null
        && sameFileFact(destination, ownedDestination)
        && sameFileContent(staged, original)
        && sameFileFact(backup, expectedDestination)
        && quarantine === null
      : stepKind === "publish_source_restore"
        ? restoredSource
          && sameFileFact(destination, ownedDestination)
          && sameFileFact(backup, expectedDestination)
          && quarantine === null
        : stepKind === "restore_source"
          ? restoredSource && destination === null
            && sameFileFact(backup, expectedDestination) && quarantine === null
          : stepKind === "park_owned_destination"
            ? restoredSource && destination === null
              && sameFileFact(backup, expectedDestination)
              && sameFileFact(quarantine, ownedDestination)
            : stepKind === "restore_destination"
              ? restoredSource && sameFileFact(destination, expectedDestination)
                && backup === null
                && (transaction.operation === "copy"
                  || (transaction.operation === "move" && ordinal === 4)
                  ? sameFileFact(quarantine, ownedDestination)
                  : quarantine === null)
              : ["remove_undo_quarantine", "verify_restored"].includes(stepKind)
                ? restoredSource && sameFileFact(destination, expectedDestination)
                  && backup === null && quarantine === null
                : false;
    if (!validEvidence) {
      if (stepKind === "restore_destination") {
        throw new FileTransactionContractError(
          "restore_destination did not restore the exact destination preimage"
        );
      }
      throw new FileTransactionContractError(
        "replace undo step did not preserve exact source and destination material"
      );
    }
  } else if ([
    "stage_checkpoint_restore", "park_edit_postimage", "publish_checkpoint_restore",
    "remove_undo_backup", "remove_destination", "restore_source",
    "restore_destination", "stage_source_restore", "publish_source_restore",
    "remove_owned_destination", "verify_restored"
  ].includes(stepKind)) {
    if (verification !== "CONFIRMED") {
      throw new FileTransactionContractError("undo mutation and verification steps must be CONFIRMED");
    }
    const original = transaction.source.precondition;
    const validKind = stepKind === "stage_checkpoint_restore"
      ? transaction.operation === "edit"
      : ["park_edit_postimage", "publish_checkpoint_restore", "remove_undo_backup"].includes(stepKind)
        ? transaction.operation === "edit"
      : stepKind === "remove_destination"
        ? transaction.operation === "copy"
          && transactionDestination !== null
          && transactionDestination.policy === "refuse"
        : stepKind === "restore_source"
          ? transaction.operation === "move" || transaction.operation === "rename"
          : ["stage_source_restore", "publish_source_restore", "remove_owned_destination"].includes(stepKind)
            ? transaction.operation === "move"
              && transactionDestination !== null
              && transactionDestination.policy === "refuse"
          : stepKind === "restore_destination"
            ? (transaction.operation === "copy" || transaction.operation === "move" || transaction.operation === "rename")
              && expectedDestination !== null
            : true;
    if (!validKind) {
      throw new FileTransactionContractError(
        `${stepKind} is invalid for this operation and destination policy`
      );
    }
    const expectedStepDestination = stepKind === "restore_source"
      ? null
      : ["stage_source_restore", "publish_source_restore"].includes(stepKind)
        ? appliedReceipt.destination_postcondition
        : expectedDestination;
    const validEvidence = transaction.operation === "edit"
      ? stepKind === "stage_checkpoint_restore"
        ? sameFileFact(source, appliedReceipt.source_postcondition)
          && sameFileContent(staged, original) && backup === null
        : stepKind === "park_edit_postimage"
          ? source === null && sameFileContent(staged, original)
            && sameFileFact(backup, appliedReceipt.source_postcondition)
          : stepKind === "publish_checkpoint_restore"
            ? sameFileContent(source, original) && staged === null
              && sameFileFact(backup, appliedReceipt.source_postcondition)
            : ["remove_undo_backup", "verify_restored"].includes(stepKind)
              ? sameFileContent(source, original) && staged === null && backup === null
              : false
      : stepKind === "stage_source_restore"
      ? sameFileFact(source, appliedReceipt.source_postcondition)
        && sameFileFact(destination, expectedStepDestination)
        && staged !== null && sameFileContent(staged, original)
      : transaction.operation === "move" && [
          "publish_source_restore", "remove_owned_destination", "verify_restored"
        ].includes(stepKind)
        ? sameFileContent(source, original) && sameFileFact(destination, expectedStepDestination)
        : transaction.operation === "copy"
            && ["remove_destination", "verify_restored"].includes(stepKind)
          ? sameFileFact(destination, expectedStepDestination)
          : sameFileFact(source, original) && sameFileFact(destination, expectedStepDestination);
    if (!validEvidence) {
      if (stepKind === "restore_destination") {
        throw new FileTransactionContractError(
          "restore_destination did not restore the exact destination preimage"
        );
      }
      if (transaction.operation === "move" && [
        "stage_source_restore", "publish_source_restore",
        "remove_owned_destination", "verify_restored"
      ].includes(stepKind)) {
        throw new FileTransactionContractError("move undo step did not preserve exact source content");
      }
      throw new FileTransactionContractError(
        "undo step did not restore exact source and destination preimages"
      );
    }
  } else {
    throw new FileTransactionContractError("unsupported file undo step kind");
  }
  const normalizedEvidence = isEditStep
    ? { source, staged, backup }
    : isReplaceStep
      ? staged === null
        ? { source, destination, backup, quarantine }
        : { source, destination, staged, backup, quarantine }
      : staged === null ? { source, destination } : { source, destination, staged };
  return new ParsedFileUndoStepReceipt({
    schema_version: FILE_UNDO_STEP_RECEIPT_SCHEMA_VERSION,
    undo_id: undo.undo_id,
    transaction_id: transaction.transaction_id,
    task_id: transaction.task_id,
    undo_digest: undo.digest,
    ordinal,
    step_kind: stepKind,
    verification,
    evidence: normalizedEvidence
  });
}

export function parseFileUndoReceipt(
  payload: unknown,
  undo?: ParsedFileUndoRequest,
  transaction?: ParsedFileTransactionRequest
): ParsedFileUndoReceipt {
  if (!(undo instanceof ParsedFileUndoRequest) || !(transaction instanceof ParsedFileTransactionRequest)) {
    throw new FileTransactionContractError(
      "file undo receipt verification requires its authorized requests"
    );
  }
  const value = object(payload, "file undo receipt");
  exactKeys(value, [
    "schema_version", "undo_id", "transaction_id", "task_id", "undo_digest",
    "effect_state", "source_postcondition", "destination_postcondition",
    "verification", "error_code"
  ], "file undo receipt");
  if (value.schema_version !== FILE_UNDO_RECEIPT_SCHEMA_VERSION) {
    throw new FileTransactionContractError("unsupported file undo receipt schema");
  }
  const undoId = stableId(value.undo_id, "undo_id");
  const transactionId = stableId(value.transaction_id, "transaction_id");
  const taskId = stableId(value.task_id, "task_id");
  const undoDigest = digest(value.undo_digest, "undo_digest");
  if (
    undoId !== undo.undo_id
    || transactionId !== undo.transaction_id
    || transactionId !== transaction.transaction_id
    || taskId !== undo.task_id
    || taskId !== transaction.task_id
    || undoDigest !== undo.digest
  ) {
    throw new FileTransactionContractError("file undo receipt lineage does not match");
  }
  const effectState = value.effect_state as FileUndoReceiptObject["effect_state"];
  const expectedVerification = effectState === "undone"
    ? "PASS"
    : effectState === "undo_conflict"
      ? "CONFLICT"
      : effectState === "failed"
        ? "FAIL"
        : effectState === "uncertain"
          ? "UNCERTAIN"
          : null;
  if (expectedVerification === null || value.verification !== expectedVerification) {
    throw new FileTransactionContractError("undo verification does not match effect state");
  }
  const sourcePost = value.source_postcondition === null
    ? null
    : fileFact(value.source_postcondition, "source_postcondition");
  const destinationPost = value.destination_postcondition === null
    ? null
    : fileFact(value.destination_postcondition, "destination_postcondition");
  let errorCode: string | null;
  if (effectState === "undone") {
    if (value.error_code !== null) {
      throw new FileTransactionContractError("undone receipt cannot contain an error code");
    }
    const transactionDestination = transaction.destination;
    const expectedDestination = transactionDestination !== null
      && transactionDestination.policy === "replace"
      && transactionDestination.precondition.kind === "present"
      ? transactionDestination.precondition.file
      : null;
    const sourceRestored = transaction.operation === "copy"
      ? true
      : transaction.operation === "edit" || transaction.operation === "move"
      ? sameFileContent(sourcePost, transaction.source.precondition)
      : sameFileFact(sourcePost, transaction.source.precondition);
    if (!sourceRestored || !sameFileFact(destinationPost, expectedDestination)) {
      throw new FileTransactionContractError(
        "undo did not restore exact source and destination preimages"
      );
    }
    errorCode = null;
  } else {
    errorCode = stableId(value.error_code, "error_code");
  }
  return new ParsedFileUndoReceipt({
    schema_version: FILE_UNDO_RECEIPT_SCHEMA_VERSION,
    undo_id: undoId,
    transaction_id: transactionId,
    task_id: taskId,
    undo_digest: undoDigest,
    effect_state: effectState,
    source_postcondition: sourcePost,
    destination_postcondition: destinationPost,
    verification: expectedVerification,
    error_code: errorCode
  });
}
