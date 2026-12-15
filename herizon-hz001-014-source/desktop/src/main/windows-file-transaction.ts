import { createHash } from "node:crypto";
import { readFileSync, statSync } from "node:fs";
import path from "node:path";
import {
  FileTransactionContractError,
  parseFileTransactionRequest,
  type FileFact,
  type FileTransactionRequestObject
} from "../shared/file-transaction-contracts";
import {
  startWindowsFileTransactionHelper,
  type NativeFileTransactionStepKind,
  type WindowsFileTransactionHelperSession
} from "./windows-file-transaction-helper";

const DIGEST = /^[0-9a-f]{64}$/;
const ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const UTC = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
type JsonObject = Record<string, unknown>;

export type FileTransactionRootGrant = {
  root_id: string; root_path: string; root_binding_digest: string; file_identity: string;
};
export type FileTransactionComponentGrant = {
  document_ref: string; kind: "directory" | "file"; file_identity: string;
};
export type FileTransactionExecutionGrant = {
  schema_version: "herizon.files.execution-grant/v1";
  request: FileTransactionRequestObject;
  request_digest: string;
  roots: FileTransactionRootGrant[];
  source_path: string;
  destination_path: string | null;
  source_components: FileTransactionComponentGrant[];
  destination_components: FileTransactionComponentGrant[];
  move_mode: "atomic" | "saga" | null;
  issued_at: string;
  expires_at: string;
};

function object(value: unknown, label: string): JsonObject {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new FileTransactionContractError(`${label} must be an object`);
  }
  return value as JsonObject;
}

function exactKeys(value: JsonObject, expected: string[], label: string): void {
  const actual = Object.keys(value).sort(); const wanted = [...expected].sort();
  if (actual.length !== wanted.length || actual.some((key, index) => key !== wanted[index])) {
    throw new FileTransactionContractError(`${label} fields are invalid`);
  }
}

function stableId(value: unknown, label: string): string {
  if (typeof value !== "string" || !ID.test(value)) throw new FileTransactionContractError(`${label} is invalid`);
  return value;
}

function digest(value: unknown, label: string): string {
  if (typeof value !== "string" || !DIGEST.test(value)) throw new FileTransactionContractError(`${label} is invalid`);
  return value;
}

function nativePath(value: unknown, label: string): string {
  if (typeof value !== "string" || value.length > 32_767 || !/^[A-Za-z]:\\/.test(value) || value.startsWith("\\\\") || value.includes("\0")) {
    throw new FileTransactionContractError(`${label} must be an absolute local Windows path`);
  }
  const segments = value.slice(3).split("\\");
  if (segments.some((segment) => segment === "." || segment === ".." || segment === "")) {
    throw new FileTransactionContractError(`${label} contains a non-canonical segment`);
  }
  const normalized = path.win32.normalize(value);
  if (normalized !== value || normalized.startsWith("\\\\")) {
    throw new FileTransactionContractError(`${label} must be canonical`);
  }
  return normalized;
}

function timestamp(value: unknown, label: string): { text: string; ms: number } {
  if (typeof value !== "string" || !UTC.test(value)) throw new FileTransactionContractError(`${label} is invalid`);
  const ms = Date.parse(value);
  if (!Number.isFinite(ms)) throw new FileTransactionContractError(`${label} is invalid`);
  return { text: value, ms };
}

function samePath(left: string, right: string): boolean {
  return path.win32.normalize(left).toLowerCase() === path.win32.normalize(right).toLowerCase();
}

function documentRefForGrant(value: unknown, label: string): string {
  if (
    typeof value !== "string" || !value || value.length > 500
    || value.includes("\\") || value.startsWith("/")
    || value.split("/").some((part) => !part || part === "." || part === "..")
    || [...value].some((char) => char.charCodeAt(0) < 32 || char.charCodeAt(0) === 127)
  ) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  return value;
}

export function parseFileTransactionExecutionGrant(
  payload: unknown,
  options: { nowMs?: number } = {}
): FileTransactionExecutionGrant {
  const value = object(payload, "file transaction execution grant");
  exactKeys(value, [
    "schema_version", "request", "request_digest", "roots", "source_path",
    "destination_path", "source_components", "destination_components",
    "move_mode", "issued_at", "expires_at"
  ], "file transaction execution grant");
  if (value.schema_version !== "herizon.files.execution-grant/v1") {
    throw new FileTransactionContractError("unsupported file transaction grant version");
  }
  const request = parseFileTransactionRequest(value.request);
  const requestObject = request.toPublicObject();
  const isEdit = request.operation === "edit";
  if (requestObject.source.precondition.bytes > (isEdit ? 1_000_000 : 1_048_576)) {
    throw new FileTransactionContractError(
      isEdit ? "native edit source exceeds 1,000,000 bytes" : "native source exceeds 1 MiB"
    );
  }
  if (
    (!isEdit && request.operation !== "copy" && request.operation !== "move" && request.operation !== "rename")
    || requestObject.requester.kind !== "operator_ui"
    || requestObject.requester.id !== "desktop-main"
    || (isEdit
      ? requestObject.destination !== null || requestObject.edit === null
      : requestObject.destination === null
        || (requestObject.destination.policy === "refuse"
          ? requestObject.destination.precondition.kind !== "absent"
          : requestObject.destination.policy !== "replace"
            || requestObject.destination.precondition.kind !== "present"))
  ) {
    throw new FileTransactionContractError(
      "native file transaction grant is outside the supported trusted-UI slice"
    );
  }
  const destination = requestObject.destination;
  if (destination?.policy === "replace"
    && destination.precondition.kind === "present"
    && destination.precondition.file.bytes > 1_048_576) {
    throw new FileTransactionContractError("native replace destination exceeds 1 MiB");
  }
  const requestDigest = digest(value.request_digest, "request_digest");
  if (request.digest !== requestDigest) throw new FileTransactionContractError("grant request digest does not match");
  if (!Array.isArray(value.roots) || value.roots.length !== request.toPublicObject().authority.root_ids.length) {
    throw new FileTransactionContractError("grant roots do not match authority roots");
  }
  const roots = value.roots.map((raw): FileTransactionRootGrant => {
    const root = object(raw, "grant root");
    exactKeys(root, ["root_id", "root_path", "root_binding_digest", "file_identity"], "grant root");
    return {
      root_id: stableId(root.root_id, "grant root_id"),
      root_path: nativePath(root.root_path, "grant root_path"),
      root_binding_digest: digest(root.root_binding_digest, "grant root_binding_digest"),
      file_identity: stableId(root.file_identity, "grant root file_identity")
    };
  });
  if (new Set(roots.map((root) => root.root_id)).size !== roots.length) throw new FileTransactionContractError("grant roots must be unique");
  const rootMap = new Map(roots.map((root) => [root.root_id, root]));
  for (const rootId of requestObject.authority.root_ids) {
    if (!rootMap.has(rootId)) throw new FileTransactionContractError("authorized root is missing from grant");
  }
  const sourceRoot = rootMap.get(requestObject.source.root_id)!;
  const destinationRoot = destination === null ? null : rootMap.get(destination.root_id)!;
  if (sourceRoot.root_binding_digest !== requestObject.source.root_binding_digest
    || (destination !== null && destinationRoot!.root_binding_digest !== destination.root_binding_digest)) {
    throw new FileTransactionContractError("grant root binding digest does not match request");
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
  if (!samePath(sourcePath, path.win32.join(sourceRoot.root_path, ...requestObject.source.document_ref.split("/")))) {
    throw new FileTransactionContractError("source_path does not match its registered root reference");
  }
  if (isEdit ? destinationPath !== null : destinationPath === null
    || (!isEdit && !samePath(destinationPath!, path.win32.join(
      destinationRoot!.root_path, ...destination!.document_ref.split("/"))))) {
    throw new FileTransactionContractError("destination_path does not match its registered root reference");
  }
  const parseComponents = (
    raw: unknown,
    expectedRefs: string[],
    label: string,
    leafIsFile: boolean
  ): FileTransactionComponentGrant[] => {
    if (!Array.isArray(raw) || raw.length !== expectedRefs.length) {
      throw new FileTransactionContractError(`${label} do not match the request path`);
    }
    return raw.map((entry, index) => {
      const component = object(entry, `${label} component`);
      exactKeys(component, ["document_ref", "kind", "file_identity"], `${label} component`);
      const reference = documentRefForGrant(component.document_ref, `${label} document_ref`);
      const expectedKind = leafIsFile && index === expectedRefs.length - 1 ? "file" : "directory";
      if (reference !== expectedRefs[index] || component.kind !== expectedKind) {
        throw new FileTransactionContractError(`${label} component order or kind does not match`);
      }
      return {
        document_ref: reference,
        kind: expectedKind,
        file_identity: stableId(component.file_identity, `${label} file_identity`)
      };
    });
  };
  const prefixes = (reference: string, includeLeaf: boolean) => {
    const parts = reference.split("/");
    const limit = includeLeaf ? parts.length : parts.length - 1;
    return parts.slice(0, limit).map((_, index) => parts.slice(0, index + 1).join("/"));
  };
  const sourceComponents = parseComponents(
    value.source_components, prefixes(requestObject.source.document_ref, true),
    "source_components", true
  );
  if (
    sourceComponents[sourceComponents.length - 1].file_identity
    !== requestObject.source.precondition.file_identity
  ) {
    throw new FileTransactionContractError(
      "source_components leaf identity does not match source precondition"
    );
  }
  const destinationComponents = parseComponents(
    value.destination_components, isEdit ? [] : prefixes(destination!.document_ref, false),
    "destination_components", false
  );
  const issued = timestamp(value.issued_at, "issued_at"); const expires = timestamp(value.expires_at, "expires_at");
  if (expires.ms <= issued.ms || expires.ms - issued.ms > request.timeout_ms) {
    throw new FileTransactionContractError("grant lifetime exceeds the authorized timeout");
  }
  const nowMs = options.nowMs ?? Date.now();
  if (!Number.isFinite(nowMs)) throw new FileTransactionContractError("grant observation time is invalid");
  if (nowMs < issued.ms) throw new FileTransactionContractError("grant is not active yet");
  if (nowMs > expires.ms) throw new FileTransactionContractError("grant is expired");
  return {
    schema_version: "herizon.files.execution-grant/v1", request: requestObject,
    request_digest: requestDigest, roots, source_path: sourcePath,
    destination_path: destinationPath, source_components: sourceComponents,
    destination_components: destinationComponents, move_mode: expectedMoveMode,
    issued_at: issued.text, expires_at: expires.text
  };
}

export type FileTransactionStepKind = NativeFileTransactionStepKind | "verify_postimage";
export type FileTransactionStepReceipt = {
  schema_version: "herizon.files.step-receipt/v1";
  transaction_id: string;
  task_id: string;
  request_digest: string;
  ordinal: number;
  step_kind: FileTransactionStepKind;
  verification: "CONFIRMED";
  evidence: Record<string, FileFact | null>;
};
export type FileTransactionReceipt = {
  schema_version: "herizon.files.receipt/v1";
  transaction_id: string;
  task_id: string;
  request_digest: string;
  capability_id: "files.transaction";
  effect_state: "applied";
  operation: "edit" | "copy" | "move" | "rename";
  source_postcondition: FileFact | null;
  destination_postcondition: FileFact | null;
  verification: "PASS";
  error_code: null;
};
export type FileTransactionPostimage = {
  source: FileFact | null;
  destination: FileFact | null;
  backup?: FileFact | null;
};
export type FileTransactionExecutionDependencies<Result> = {
  nowMs?(): number;
  startHelper?(grant: FileTransactionExecutionGrant): Promise<WindowsFileTransactionHelperSession>;
  claimExecution(grant: FileTransactionExecutionGrant): Promise<{
    state: string;
    execution_claimed: boolean;
    execution_session?: string;
  }>;
  readyStep(
    grant: FileTransactionExecutionGrant,
    executionSession: string,
    ordinal: number,
    stepKind: FileTransactionStepKind
  ): Promise<{ state: string; permit_claimed: boolean; step_token?: string }>;
  permitStep(
    grant: FileTransactionExecutionGrant,
    executionSession: string,
    stepToken: string,
    ordinal: number,
    stepKind: FileTransactionStepKind
  ): Promise<{ state: string }>;
  recordStep(
    grant: FileTransactionExecutionGrant,
    executionSession: string,
    stepToken: string,
    receipt: FileTransactionStepReceipt
  ): Promise<void>;
  recordCheckpoint?(
    grant: FileTransactionExecutionGrant,
    executionSession: string,
    stepToken: string,
    ordinal: number,
    contentBase64: string
  ): Promise<void>;
  observePostimage?(grant: FileTransactionExecutionGrant): Promise<FileTransactionPostimage>;
  recordReceipt(
    grant: FileTransactionExecutionGrant,
    executionSession: string,
    receipt: FileTransactionReceipt
  ): Promise<Result>;
};

const PRIVATE_TOKEN = /^[A-Za-z0-9_-]{43}$/;

function exactFact(left: FileFact, right: FileFact): boolean {
  return left.sha256 === right.sha256 && left.bytes === right.bytes
    && left.mtime_ns === right.mtime_ns && left.file_identity === right.file_identity;
}

function measureFile(filePath: string): FileFact | null {
  try {
    const before = statSync(filePath, { bigint: true });
    if (!before.isFile() || before.size > 1_048_576n) {
      throw new FileTransactionContractError("Observed file is outside the native transaction bound");
    }
    const bytes = readFileSync(filePath);
    const after = statSync(filePath, { bigint: true });
    if (
      before.dev !== after.dev || before.ino !== after.ino
      || before.size !== after.size || before.mtimeNs !== after.mtimeNs
      || BigInt(bytes.byteLength) !== after.size
    ) throw new FileTransactionContractError("Observed file changed during verification");
    return {
      sha256: createHash("sha256").update(bytes).digest("hex"),
      bytes: bytes.byteLength,
      mtime_ns: after.mtimeNs.toString(10),
      file_identity: `fs:${after.dev.toString(16)}:${after.ino.toString(16)}`
    };
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw error;
  }
}

export async function observeWindowsFileTransactionPostimage(
  grant: FileTransactionExecutionGrant
): Promise<FileTransactionPostimage> {
  const destination = grant.request.destination;
  const backupPath = destination?.policy === "replace" && grant.destination_path !== null
    ? path.win32.join(
        path.win32.dirname(grant.destination_path),
        `.herizon-replace-backup-${createHash("sha256")
          .update(grant.request.transaction_id, "utf8").digest("hex").slice(0, 32)}.tmp`
      ) : null;
  return {
    source: measureFile(grant.source_path),
    destination: grant.destination_path === null ? null : measureFile(grant.destination_path),
    ...(backupPath === null ? {} : { backup: measureFile(backupPath) })
  };
}

function stepReceipt(
  grant: FileTransactionExecutionGrant,
  ordinal: number,
  stepKind: FileTransactionStepKind,
  evidence: Record<string, FileFact | null>
): FileTransactionStepReceipt {
  return {
    schema_version: "herizon.files.step-receipt/v1",
    transaction_id: grant.request.transaction_id,
    task_id: grant.request.task_id,
    request_digest: grant.request_digest,
    ordinal,
    step_kind: stepKind,
    verification: "CONFIRMED",
    evidence
  };
}

function privateToken(value: unknown, label: string): string {
  if (typeof value !== "string" || !PRIVATE_TOKEN.test(value)) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  return value;
}

export async function executeWindowsFileTransaction<Result>(
  payload: unknown,
  dependencies: FileTransactionExecutionDependencies<Result>
): Promise<Result> {
  const nowMs = dependencies.nowMs ?? Date.now;
  const grant = parseFileTransactionExecutionGrant(payload, { nowMs: nowMs() });
  if ((grant.request.operation === "edit" || grant.request.operation === "move"
      || grant.request.operation === "rename" || grant.request.destination?.policy === "replace")
    && !dependencies.recordCheckpoint) {
    throw new FileTransactionContractError(
      "Edit, move, rename, and replace execution require durable checkpoint storage"
    );
  }
  const startHelper = dependencies.startHelper ?? startWindowsFileTransactionHelper;
  const observePostimage = dependencies.observePostimage ?? observeWindowsFileTransactionPostimage;
  const helper = await startHelper(grant);
  try {
    const claim = await dependencies.claimExecution(grant);
    if (claim.state !== "executing" || claim.execution_claimed !== true) {
      throw new FileTransactionContractError("File transaction execution was not claimed");
    }
    const executionSession = privateToken(
      claim.execution_session, "File transaction execution session"
    );
    const replace = grant.request.destination?.policy === "replace";
    const nativeSteps: NativeFileTransactionStepKind[] = grant.request.operation === "edit"
      ? [
          "validate_source", "checkpoint_source", "stage_edit", "park_source",
          "publish_edit", "remove_edit_backup"
        ]
      : grant.request.operation === "copy"
      ? replace ? [
          "validate_source", "copy_stage", "validate_destination",
          "checkpoint_destination", "park_destination", "publish_destination"
        ] : ["validate_source", "copy_stage", "publish_destination"]
      : grant.request.operation === "move" && grant.move_mode === "saga"
        ? replace ? [
            "validate_source", "checkpoint_source", "copy_stage",
            "validate_destination", "checkpoint_destination", "park_destination",
            "publish_destination", "remove_source"
          ] : [
            "validate_source", "checkpoint_source", "copy_stage",
            "publish_destination", "remove_source"
          ]
        : replace ? [
            "validate_source", "checkpoint_source", "validate_destination",
            "checkpoint_destination", "park_destination", "rename_source"
          ] : ["validate_source", "checkpoint_source", "rename_source"];
    let publishedFromHelper: FileFact | null = null;

    const authorize = async (ordinal: number, stepKind: FileTransactionStepKind) => {
      if (nowMs() > Date.parse(grant.expires_at)) {
        throw new FileTransactionContractError("File transaction grant expired before its next step");
      }
      const ready = await dependencies.readyStep(
        grant, executionSession, ordinal, stepKind
      );
      if (ready.state !== "ready" || ready.permit_claimed !== true) {
        throw new FileTransactionContractError("File transaction step permit was not issued");
      }
      const stepToken = privateToken(ready.step_token, "File transaction step token");
      const permitted = await dependencies.permitStep(
        grant, executionSession, stepToken, ordinal, stepKind
      );
      if (permitted.state !== "running") {
        throw new FileTransactionContractError("File transaction step was not permitted");
      }
      return stepToken;
    };

    for (let ordinal = 0; ordinal < nativeSteps.length; ordinal += 1) {
      const stepKind = nativeSteps[ordinal];
      const stepToken = await authorize(ordinal, stepKind);
      const result = await helper.runStep(ordinal, stepKind);
      const evidence = result.evidence as Record<string, FileFact>;
      if (stepKind === "checkpoint_source" || stepKind === "checkpoint_destination") {
        if (typeof result.contentBase64 !== "string") {
          throw new FileTransactionContractError(
            "File transaction helper omitted checkpoint bytes"
          );
        }
        await dependencies.recordCheckpoint!(
          grant, executionSession, stepToken, ordinal, result.contentBase64
        );
      }
      if (stepKind === "publish_edit" || stepKind === "remove_edit_backup") {
        publishedFromHelper = evidence.source;
      } else if (stepKind === "publish_destination" || stepKind === "rename_source") {
        publishedFromHelper = evidence.destination;
      }
      await dependencies.recordStep(
        grant, executionSession, stepToken,
        stepReceipt(grant, ordinal, stepKind, evidence)
      );
    }

    const verifyOrdinal = nativeSteps.length;
    const verifyToken = await authorize(verifyOrdinal, "verify_postimage");
    const observed = await observePostimage(grant);
    const sourcePrecondition = grant.request.source.precondition;
    const destinationPrecondition = grant.request.destination?.precondition.kind === "present"
      ? grant.request.destination.precondition.file : null;
    const replaceVerified = replace && destinationPrecondition !== null
      && observed.backup !== undefined && observed.backup !== null
      && exactFact(observed.backup, destinationPrecondition);
    const editBytes = grant.request.edit === null ? null : Buffer.from(grant.request.edit.new, "utf8");
    const editVerified = grant.request.operation === "edit"
      && editBytes !== null && observed.destination === null && observed.source !== null
      && observed.source.sha256 === createHash("sha256").update(editBytes).digest("hex")
      && observed.source.bytes === editBytes.byteLength
      && publishedFromHelper !== null && exactFact(observed.source, publishedFromHelper);
    const pathInvalid = grant.request.operation !== "edit" && (
      observed.destination === null
      || observed.destination.sha256 !== sourcePrecondition.sha256
      || observed.destination.bytes !== sourcePrecondition.bytes
      || publishedFromHelper === null
      || !exactFact(observed.destination, publishedFromHelper)
      || (grant.request.operation === "copy"
        ? observed.source === null || !exactFact(observed.source, sourcePrecondition)
        : observed.source !== null || ((grant.request.operation === "rename"
          || (grant.request.operation === "move" && grant.move_mode === "atomic"))
          && !exactFact(observed.destination, sourcePrecondition)))
      || (replace && !replaceVerified)
    );
    if (grant.request.operation === "edit" ? !editVerified : pathInvalid) {
      throw new FileTransactionContractError(
        "Independent file transaction postimage verification failed"
      );
    }
    await dependencies.recordStep(
      grant, executionSession, verifyToken,
      stepReceipt(
        grant,
        verifyOrdinal,
        "verify_postimage",
        grant.request.operation === "edit"
          ? { source: observed.source, staged: null, backup: null }
          : replace
            ? {
                source: observed.source, destination: observed.destination,
                staged: null, backup: observed.backup ?? null
              }
            : observed
      )
    );
    const receipt: FileTransactionReceipt = {
      schema_version: "herizon.files.receipt/v1",
      transaction_id: grant.request.transaction_id,
      task_id: grant.request.task_id,
      request_digest: grant.request_digest,
      capability_id: "files.transaction",
      effect_state: "applied",
      operation: grant.request.operation,
      source_postcondition: observed.source,
      destination_postcondition: observed.destination,
      verification: "PASS",
      error_code: null
    };
    return await dependencies.recordReceipt(
      grant, executionSession, receipt
    );
  } finally {
    await helper.close();
  }
}
