import { createHash } from "node:crypto";
import path from "node:path";
import {
  FileTransactionContractError,
  parseFileTransactionReceipt,
  parseFileTransactionRequest,
  parseFileUndoRequest,
  type FileTransactionReceiptObject,
  type FileTransactionRequestObject,
  type FileUndoRequestObject
} from "../shared/file-transaction-contracts";

const DIGEST = /^[0-9a-f]{64}$/;
const ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const UTC_MILLISECONDS = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const WINDOWS_INVALID = new Set([...`<>:"|?*`]);
const WINDOWS_RESERVED = new Set([
  "CON", "PRN", "AUX", "NUL",
  ...Array.from({ length: 9 }, (_, index) => `COM${index + 1}`),
  ...Array.from({ length: 9 }, (_, index) => `LPT${index + 1}`)
]);

type JsonObject = Record<string, unknown>;

export type FileUndoRootGrant = Readonly<{
  root_id: string;
  root_path: string;
  root_binding_digest: string;
  file_identity: string;
}>;

export type FileUndoParentComponentGrant = Readonly<{
  document_ref: string;
  kind: "directory";
  file_identity: string;
}>;

export type FileUndoExecutionGrant = Readonly<{
  schema_version: "herizon.files.undo-execution-grant/v1";
  undo: FileUndoRequestObject;
  undo_digest: string;
  request: FileTransactionRequestObject;
  request_digest: string;
  applied_receipt: FileTransactionReceiptObject;
  roots: readonly FileUndoRootGrant[];
  source_path: string;
  destination_path: string | null;
  source_parent_components: readonly FileUndoParentComponentGrant[];
  destination_parent_components: readonly FileUndoParentComponentGrant[];
  move_mode: "atomic" | "saga" | null;
  issued_at: string;
  expires_at: string;
}>;

function object(value: unknown, label: string): JsonObject {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new FileTransactionContractError(`${label} must be an object`);
  }
  return value as JsonObject;
}

function exactKeys(value: JsonObject, expected: readonly string[], label: string): void {
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  if (actual.length !== wanted.length || actual.some((key, index) => key !== wanted[index])) {
    throw new FileTransactionContractError(`${label} fields are invalid`);
  }
}

function stableId(value: unknown, label: string): string {
  if (typeof value !== "string" || !ID.test(value)) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  return value;
}

function digest(value: unknown, label: string): string {
  if (typeof value !== "string" || !DIGEST.test(value)) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  return value;
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value === "string" || typeof value === "boolean") {
    return JSON.stringify(value);
  }
  if (typeof value === "number" && Number.isFinite(value)) return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") {
    const record = value as JsonObject;
    return `{${Object.keys(record).sort().map(
      (key) => `${JSON.stringify(key)}:${canonicalJson(record[key])}`
    ).join(",")}}`;
  }
  throw new FileTransactionContractError("value is not canonical JSON");
}

function nativePath(value: unknown, label: string): string {
  if (
    typeof value !== "string"
    || value.length > 32_767
    || !/^[A-Za-z]:\\/.test(value)
    || value.startsWith("\\\\")
    || value.includes("/")
    || value.includes("\0")
  ) {
    throw new FileTransactionContractError(`${label} must be an absolute local Windows path`);
  }
  const remainder = value.slice(3);
  if (remainder) {
    const invalid = remainder.split("\\").some((segment) => {
      const stem = segment.replace(/[ .]+$/u, "").split(".", 1)[0]?.toUpperCase();
      return !segment
        || segment === "."
        || segment === ".."
        || segment !== segment.replace(/[ .]+$/u, "")
        || [...segment].some((character) => {
          const unit = character.charCodeAt(0);
          return unit < 32 || unit === 127 || WINDOWS_INVALID.has(character) || character === ":";
        })
        || (stem !== undefined && WINDOWS_RESERVED.has(stem));
    });
    if (invalid) throw new FileTransactionContractError(`${label} contains a non-canonical segment`);
  }
  const normalized = path.win32.normalize(value);
  if (normalized !== value || normalized.startsWith("\\\\")) {
    throw new FileTransactionContractError(`${label} must be canonical`);
  }
  return normalized;
}

function rootBindingDigest(rootId: string, rootPath: string, fileIdentity: string): string {
  return createHash("sha256").update(canonicalJson({
    root_id: rootId,
    native_path: rootPath.toLowerCase(),
    file_identity: fileIdentity
  }), "utf8").digest("hex");
}

function timestamp(value: unknown, label: string): { text: string; ms: number } {
  if (typeof value !== "string" || !UTC_MILLISECONDS.test(value)) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  const ms = Date.parse(value);
  if (!Number.isFinite(ms) || new Date(ms).toISOString() !== value) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  return { text: value, ms };
}

function samePath(left: string, right: string): boolean {
  return path.win32.normalize(left).toLowerCase() === path.win32.normalize(right).toLowerCase();
}

function documentRef(value: unknown, label: string): string {
  if (
    typeof value !== "string"
    || !value
    || value.length > 500
    || value.includes("\\")
    || value.startsWith("/")
    || value.split("/").some((part) => !part || part === "." || part === "..")
    || [...value].some((character) => {
      const unit = character.charCodeAt(0);
      return unit < 32 || unit === 127;
    })
  ) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  return value;
}

function sameStrings(left: readonly string[], right: readonly string[]): boolean {
  return left.length === right.length && left.every((value, index) => value === right[index]);
}

function parentPrefixes(reference: string): string[] {
  const parts = reference.split("/");
  return parts.slice(0, -1).map((_, index) => parts.slice(0, index + 1).join("/"));
}

function parseParentComponents(
  value: unknown,
  expectedReferences: readonly string[],
  label: string
): FileUndoParentComponentGrant[] {
  if (!Array.isArray(value) || value.length !== expectedReferences.length) {
    throw new FileTransactionContractError(`${label} do not match the request path`);
  }
  return value.map((entry, index) => {
    const component = object(entry, `${label} component`);
    exactKeys(component, ["document_ref", "kind", "file_identity"], `${label} component`);
    const reference = documentRef(component.document_ref, `${label} document_ref`);
    if (reference !== expectedReferences[index] || component.kind !== "directory") {
      throw new FileTransactionContractError(`${label} component order or kind does not match`);
    }
    return {
      document_ref: reference,
      kind: "directory",
      file_identity: stableId(component.file_identity, `${label} file_identity`)
    };
  });
}

export function parseFileUndoExecutionGrant(
  payload: unknown,
  options: { nowMs?: number } = {}
): FileUndoExecutionGrant {
  const value = object(payload, "file undo execution grant");
  exactKeys(value, [
    "schema_version", "undo", "undo_digest", "request", "request_digest",
    "applied_receipt", "roots", "source_path", "destination_path",
    "source_parent_components", "destination_parent_components",
    "move_mode", "issued_at", "expires_at"
  ], "file undo execution grant");
  if (value.schema_version !== "herizon.files.undo-execution-grant/v1") {
    throw new FileTransactionContractError("unsupported file undo execution grant version");
  }

  const request = parseFileTransactionRequest(value.request);
  const requestObject = request.toPublicObject();
  const undo = parseFileUndoRequest(value.undo);
  const undoObject = undo.toPublicObject();
  const requestDigest = digest(value.request_digest, "request_digest");
  const undoDigest = digest(value.undo_digest, "undo_digest");
  if (requestDigest !== request.digest || undoDigest !== undo.digest) {
    throw new FileTransactionContractError("file undo grant digest does not match its lineage");
  }
  const appliedReceipt = parseFileTransactionReceipt(value.applied_receipt, request);
  if (appliedReceipt.effect_state !== "applied") {
    throw new FileTransactionContractError("file undo grant requires an applied transaction receipt");
  }

  if (
    requestObject.requester.kind !== "operator_ui"
    || requestObject.requester.id !== "desktop-main"
    || undoObject.requester.kind !== "operator_ui"
    || undoObject.requester.id !== "desktop-main"
  ) {
    throw new FileTransactionContractError("file undo grant requires the trusted operator UI");
  }
  if (
    undo.transaction_id !== request.transaction_id
    || undo.task_id !== request.task_id
  ) {
    throw new FileTransactionContractError("file undo grant lineage does not match");
  }
  if (
    undoObject.authority.reference !== requestObject.authority.reference
    || undoObject.authority.effect !== requestObject.authority.effect
    || !sameStrings(undoObject.authority.root_ids, requestObject.authority.root_ids)
  ) {
    throw new FileTransactionContractError("file undo authority does not match its transaction");
  }
  const isEdit = request.operation === "edit";
  if (
    (!isEdit && request.operation !== "copy" && request.operation !== "move" && request.operation !== "rename")
    || (isEdit
      ? requestObject.destination !== null || requestObject.edit === null
        || requestObject.source.precondition.bytes > 1_000_000
      : requestObject.destination === null
        || (requestObject.destination.policy === "refuse"
          ? requestObject.destination.precondition.kind !== "absent"
          : requestObject.destination.policy !== "replace"
            || requestObject.destination.precondition.kind !== "present"))
  ) {
    throw new FileTransactionContractError(
      "native file undo grant is outside the supported slice"
    );
  }
  const destination = requestObject.destination;
  if (destination?.policy === "replace"
    && destination.precondition.kind === "present"
    && destination.precondition.file.bytes > 1_048_576) {
    throw new FileTransactionContractError("native replace destination exceeds 1 MiB");
  }
  const expectedRootIds = destination === null
    ? [requestObject.source.root_id]
    : requestObject.source.root_id === destination.root_id
    ? [requestObject.source.root_id]
    : [requestObject.source.root_id, destination.root_id];
  if (!sameStrings(requestObject.authority.root_ids, expectedRootIds)) {
    throw new FileTransactionContractError("file undo authority roots do not match its source and destination");
  }

  if (!Array.isArray(value.roots) || value.roots.length !== expectedRootIds.length) {
    throw new FileTransactionContractError("file undo grant roots do not match its transaction");
  }
  const roots = value.roots.map((entry, index): FileUndoRootGrant => {
    const root = object(entry, "file undo grant root");
    exactKeys(root, ["root_id", "root_path", "root_binding_digest", "file_identity"], "file undo grant root");
    const rootId = stableId(root.root_id, "file undo grant root_id");
    const rootPath = nativePath(root.root_path, "file undo grant root_path");
    const rootDigest = digest(root.root_binding_digest, "file undo grant root_binding_digest");
    const fileIdentity = stableId(root.file_identity, "file undo grant root file_identity");
    if (rootId !== expectedRootIds[index]) {
      throw new FileTransactionContractError("file undo grant root order does not match its transaction");
    }
    if (rootBindingDigest(rootId, rootPath, fileIdentity) !== rootDigest) {
      throw new FileTransactionContractError("file undo grant root binding digest is invalid");
    }
    return {
      root_id: rootId,
      root_path: rootPath,
      root_binding_digest: rootDigest,
      file_identity: fileIdentity
    };
  });
  const rootMap = new Map(roots.map((root) => [root.root_id, root]));
  const sourceRoot = rootMap.get(requestObject.source.root_id)!;
  const destinationRoot = destination === null ? null : rootMap.get(destination.root_id)!;
  if (
    sourceRoot.root_binding_digest !== requestObject.source.root_binding_digest
    || (destination !== null && destinationRoot!.root_binding_digest !== destination.root_binding_digest)
  ) {
    throw new FileTransactionContractError("file undo grant root binding digest does not match request");
  }
  const volume = (identity: string): string | null => {
    const match = /^fs:([0-9a-f]+):[0-9a-f]+$/.exec(identity);
    return match?.[1] ?? null;
  };
  const sourceVolume = volume(sourceRoot.file_identity);
  const destinationVolume = destinationRoot === null ? null : volume(destinationRoot.file_identity);
  if (request.operation === "move" && (sourceVolume === null || destinationVolume === null)) {
    throw new FileTransactionContractError("move root volume identity is invalid");
  }
  const expectedMoveMode = request.operation === "move"
    ? sourceVolume === destinationVolume ? "atomic" : "saga"
    : null;
  if (value.move_mode !== expectedMoveMode) {
    throw new FileTransactionContractError("move_mode does not match registered root volumes");
  }

  const sourcePath = nativePath(value.source_path, "source_path");
  const destinationPath = value.destination_path === null
    ? null : nativePath(value.destination_path, "destination_path");
  if (!samePath(
    sourcePath,
    path.win32.join(sourceRoot.root_path, ...requestObject.source.document_ref.split("/"))
  )) {
    throw new FileTransactionContractError("source_path does not match its registered root reference");
  }
  if (isEdit ? destinationPath !== null : destinationPath === null || !samePath(
    destinationPath!,
    path.win32.join(destinationRoot!.root_path, ...destination!.document_ref.split("/"))
  )) {
    throw new FileTransactionContractError("destination_path does not match its registered root reference");
  }
  const sourceParentComponents = parseParentComponents(
    value.source_parent_components,
    parentPrefixes(requestObject.source.document_ref),
    "source_parent_components"
  );
  const destinationParentComponents = parseParentComponents(
    value.destination_parent_components,
    isEdit ? [] : parentPrefixes(destination!.document_ref),
    "destination_parent_components"
  );

  const issued = timestamp(value.issued_at, "issued_at");
  const expires = timestamp(value.expires_at, "expires_at");
  if (expires.ms <= issued.ms || expires.ms - issued.ms > undo.timeout_ms) {
    throw new FileTransactionContractError("file undo grant lifetime exceeds the authorized timeout");
  }
  const nowMs = options.nowMs ?? Date.now();
  if (!Number.isFinite(nowMs)) {
    throw new FileTransactionContractError("file undo grant observation time is invalid");
  }
  if (nowMs < issued.ms) throw new FileTransactionContractError("file undo grant is not active yet");
  if (nowMs > expires.ms) throw new FileTransactionContractError("file undo grant is expired");

  return {
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo: undoObject,
    undo_digest: undoDigest,
    request: requestObject,
    request_digest: requestDigest,
    applied_receipt: appliedReceipt.toPublicObject(),
    roots,
    source_path: sourcePath,
    destination_path: destinationPath,
    source_parent_components: sourceParentComponents,
    destination_parent_components: destinationParentComponents,
    move_mode: expectedMoveMode,
    issued_at: issued.text,
    expires_at: expires.text
  };
}
