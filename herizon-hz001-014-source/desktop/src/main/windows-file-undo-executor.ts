import { createHash } from "node:crypto";
import { lstatSync, readFileSync } from "node:fs";
import path from "node:path";
import type {
  FileFact,
  FileUndoReceiptObject,
  FileUndoStepReceiptObject
} from "../shared/file-transaction-contracts";
import { FileTransactionContractError } from "../shared/file-transaction-contracts";
import {
  parseFileUndoExecutionGrant,
  type FileUndoExecutionGrant
} from "./windows-file-undo";
import { startWindowsFileUndoHelper } from "./windows-file-undo-helper";

export type NativeFileUndoStepKind =
  | "validate_owned_postimage"
  | "stage_checkpoint_restore"
  | "park_edit_postimage"
  | "publish_checkpoint_restore"
  | "remove_undo_backup"
  | "remove_destination"
  | "restore_source"
  | "stage_source_restore"
  | "publish_source_restore"
  | "remove_owned_destination"
  | "park_owned_destination"
  | "restore_destination"
  | "remove_undo_quarantine";

export type FileUndoStepKind = NativeFileUndoStepKind | "verify_restored";
export type FileUndoEvidence = {
  source: FileFact | null;
  destination?: FileFact | null;
  staged?: FileFact | null;
  backup?: FileFact | null;
  quarantine?: FileFact | null;
};
export type FileUndoStepReceipt = FileUndoStepReceiptObject;
export type FileUndoReceipt = FileUndoReceiptObject;

export class NativeFileUndoUncertainError extends FileTransactionContractError {
  readonly mayHaveMutated = true;
}

export class NativeFileUndoConflictCleanupError extends FileTransactionContractError {
  readonly conflictRecorded = true;
  readonly mayHaveMutated = false;
}

export type NativeFileUndoStepResult = {
  ordinal: number;
  stepKind: NativeFileUndoStepKind;
  verification: "CONFIRMED" | "CONFLICT";
  evidence: FileUndoEvidence;
};

export type WindowsFileUndoHelperSession = {
  helperSessionId: string;
  runStep(
    ordinal: number,
    stepKind: NativeFileUndoStepKind,
    contentBytes?: Uint8Array
  ): Promise<NativeFileUndoStepResult>;
  close(): Promise<void>;
};

export type FileUndoCheckpointMaterial = Readonly<{
  schema_version: "herizon.files.checkpoint-material/v1";
  undo_digest: string;
  ordinal: number;
  sha256: string;
  bytes: number;
  content_base64: string;
}>;

export type FileUndoExecutionDependencies<Result> = {
  nowMs?(): number;
  startHelper?(grant: FileUndoExecutionGrant): Promise<WindowsFileUndoHelperSession>;
  claimExecution(grant: FileUndoExecutionGrant): Promise<{
    state: string;
    execution_claimed: boolean;
    execution_session?: string;
  }>;
  readyStep(
    grant: FileUndoExecutionGrant,
    executionSession: string,
    ordinal: number,
    stepKind: FileUndoStepKind
  ): Promise<{ state: string; permit_claimed: boolean; step_token?: string }>;
  permitStep(
    grant: FileUndoExecutionGrant,
    executionSession: string,
    stepToken: string,
    ordinal: number,
    stepKind: FileUndoStepKind
  ): Promise<{ state: string }>;
  fetchCheckpointMaterial?(
    grant: FileUndoExecutionGrant,
    executionSession: string,
    stepToken: string,
    ordinal: number
  ): Promise<unknown>;
  recordStep(
    grant: FileUndoExecutionGrant,
    executionSession: string,
    stepToken: string,
    receipt: FileUndoStepReceipt
  ): Promise<void>;
  observePostimage?(grant: FileUndoExecutionGrant): Promise<FileUndoEvidence>;
  recordReceipt(
    grant: FileUndoExecutionGrant,
    executionSession: string,
    receipt: FileUndoReceipt
  ): Promise<Result>;
};

const PRIVATE_TOKEN = /^[A-Za-z0-9_-]{43}$/;

function privateToken(value: unknown, label: string): string {
  if (typeof value !== "string" || !PRIVATE_TOKEN.test(value)) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  return value;
}

function checkpointMaterial(
  value: unknown,
  grant: FileUndoExecutionGrant,
  ordinal: number
): { material: FileUndoCheckpointMaterial; content: Buffer } {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new FileTransactionContractError("File undo checkpoint material is invalid");
  }
  const material = value as Record<string, unknown>;
  const actualKeys = Object.keys(material).sort();
  const expectedKeys = [
    "bytes", "content_base64", "ordinal", "schema_version", "sha256", "undo_digest"
  ].sort();
  if (
    actualKeys.length !== expectedKeys.length
    || actualKeys.some((key, index) => key !== expectedKeys[index])
    || material.schema_version !== "herizon.files.checkpoint-material/v1"
    || material.undo_digest !== grant.undo_digest
    || material.ordinal !== ordinal
    || material.sha256 !== grant.request.source.precondition.sha256
    || material.bytes !== grant.request.source.precondition.bytes
    || !Number.isInteger(material.bytes)
    || (material.bytes as number) < 0
    || (material.bytes as number) > 1_000_000
    || typeof material.content_base64 !== "string"
  ) {
    throw new FileTransactionContractError("File undo checkpoint material is invalid");
  }
  const content = Buffer.from(material.content_base64, "base64");
  if (
    content.toString("base64") !== material.content_base64
    || content.byteLength !== material.bytes
    || createHash("sha256").update(content).digest("hex") !== material.sha256
  ) {
    throw new FileTransactionContractError("File undo checkpoint material is invalid");
  }
  try {
    const text = new TextDecoder("utf-8", { fatal: true }).decode(content);
    if (!Buffer.from(text, "utf8").equals(content)) {
      throw new Error("non-canonical UTF-8");
    }
  } catch (error) {
    throw new FileTransactionContractError("File undo checkpoint material is invalid");
  }
  return {
    material: material as unknown as FileUndoCheckpointMaterial,
    content
  };
}

function sameContent(left: FileFact | null, right: Readonly<FileFact>): boolean {
  return left !== null && left.sha256 === right.sha256 && left.bytes === right.bytes;
}

function sameFact(left: FileFact | null, right: Readonly<FileFact> | null): boolean {
  return left === null || right === null
    ? left === right
    : left.sha256 === right.sha256
      && left.bytes === right.bytes
      && left.mtime_ns === right.mtime_ns
      && left.file_identity === right.file_identity;
}

function measureFile(filePath: string): FileFact | null {
  try {
    const before = lstatSync(filePath, { bigint: true });
    if (!before.isFile() || before.size > 1_048_576n) {
      throw new FileTransactionContractError("Observed undo file is outside the native bound");
    }
    const bytes = readFileSync(filePath);
    const after = lstatSync(filePath, { bigint: true });
    if (
      !after.isFile()
      || before.dev !== after.dev || before.ino !== after.ino
      || before.size !== after.size || before.mtimeNs !== after.mtimeNs
      || BigInt(bytes.byteLength) !== after.size
    ) {
      throw new FileTransactionContractError("Observed undo file changed during verification");
    }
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

export async function observeWindowsFileUndoPostimage(
  grant: FileUndoExecutionGrant
): Promise<FileUndoEvidence> {
  const replace = grant.request.destination?.policy === "replace";
  const parent = replace && grant.destination_path !== null
    ? path.win32.dirname(grant.destination_path) : null;
  const transactionToken = replace
    ? createHash("sha256").update(grant.request.transaction_id, "utf8").digest("hex").slice(0, 32)
    : null;
  const undoToken = replace
    ? createHash("sha256").update(grant.undo.undo_id, "utf8").digest("hex").slice(0, 32)
    : null;
  return {
    source: measureFile(grant.source_path),
    destination: grant.destination_path === null ? null : measureFile(grant.destination_path),
    ...(parent === null || transactionToken === null || undoToken === null ? {} : {
      backup: measureFile(path.win32.join(
        parent, `.herizon-replace-backup-${transactionToken}.tmp`
      )),
      quarantine: measureFile(path.win32.join(
        parent, `.herizon-replace-undo-${undoToken}.tmp`
      ))
    })
  };
}

function stepReceipt(
  grant: FileUndoExecutionGrant,
  ordinal: number,
  stepKind: FileUndoStepKind,
  verification: "CONFIRMED" | "CONFLICT",
  evidence: FileUndoEvidence
): FileUndoStepReceipt {
  return {
    schema_version: "herizon.files.undo-step-receipt/v1",
    undo_id: grant.undo.undo_id,
    transaction_id: grant.request.transaction_id,
    task_id: grant.request.task_id,
    undo_digest: grant.undo_digest,
    ordinal,
    step_kind: stepKind,
    verification,
    evidence
  };
}

function finalReceipt(
  grant: FileUndoExecutionGrant,
  effectState: "undone" | "undo_conflict" | "uncertain",
  evidence: FileUndoEvidence,
  errorCode?: string
): FileUndoReceipt {
  return {
    schema_version: "herizon.files.undo-receipt/v1",
    undo_id: grant.undo.undo_id,
    transaction_id: grant.request.transaction_id,
    task_id: grant.request.task_id,
    undo_digest: grant.undo_digest,
    effect_state: effectState,
    source_postcondition: evidence.source,
    destination_postcondition: evidence.destination ?? null,
    verification: effectState === "undone"
      ? "PASS"
      : effectState === "undo_conflict" ? "CONFLICT" : "UNCERTAIN",
    error_code: effectState === "undone"
      ? null
      : errorCode ?? (effectState === "undo_conflict"
        ? "OWNED_POSTIMAGE_CONFLICT"
        : "NATIVE_UNDO_UNCERTAIN")
  };
}

export async function executeWindowsFileUndo<Result>(
  payload: unknown,
  dependencies: FileUndoExecutionDependencies<Result>
): Promise<Result> {
  const nowMs = dependencies.nowMs ?? Date.now;
  const grant = parseFileUndoExecutionGrant(payload, { nowMs: nowMs() });
  const startHelper = dependencies.startHelper ?? startWindowsFileUndoHelper;
  const observePostimage = dependencies.observePostimage ?? observeWindowsFileUndoPostimage;
  const helper = await startHelper(grant);
  let closed = false;
  let executionSession: string | null = null;
  let mutationDispatched = false;
  let lastEvidence: FileUndoEvidence = {
    source: grant.applied_receipt.source_postcondition,
    destination: grant.applied_receipt.destination_postcondition
  };
  const close = async () => {
    if (closed) return;
    closed = true;
    await helper.close();
  };
  try {
    const claim = await dependencies.claimExecution(grant);
    if (claim.state !== "undoing" || claim.execution_claimed !== true) {
      throw new FileTransactionContractError("File undo execution was not claimed");
    }
    const activeSession = privateToken(claim.execution_session, "File undo execution session");
    executionSession = activeSession;
    const authorize = async (ordinal: number, stepKind: FileUndoStepKind) => {
      if (nowMs() > Date.parse(grant.expires_at)) {
        throw new FileTransactionContractError("File undo grant expired before its next step");
      }
      const ready = await dependencies.readyStep(grant, activeSession, ordinal, stepKind);
      if (ready.state !== "ready" || ready.permit_claimed !== true) {
        throw new FileTransactionContractError("File undo step permit was not issued");
      }
      const token = privateToken(ready.step_token, "File undo step token");
      const permitted = await dependencies.permitStep(
        grant, activeSession, token, ordinal, stepKind
      );
      if (permitted.state !== "running") {
        throw new FileTransactionContractError("File undo step was not permitted");
      }
      return token;
    };

    const validateToken = await authorize(0, "validate_owned_postimage");
    const validation = await helper.runStep(0, "validate_owned_postimage");
    lastEvidence = validation.evidence;
    await dependencies.recordStep(
      grant, activeSession, validateToken,
      stepReceipt(grant, 0, "validate_owned_postimage", validation.verification, validation.evidence)
    );
    if (validation.verification === "CONFLICT") {
      const recorded = await dependencies.recordReceipt(
        grant, activeSession, finalReceipt(grant, "undo_conflict", validation.evidence)
      );
      try {
        await close();
      } catch {
        throw new NativeFileUndoConflictCleanupError(
          "File undo conflict was recorded but helper cleanup failed"
        );
      }
      return recorded;
    }

    const replace = grant.request.destination?.policy === "replace";
    if (replace && grant.request.operation !== "edit") {
      const destinationPreimage = grant.request.destination!.precondition.kind === "present"
        ? grant.request.destination!.precondition.file : null;
      if (destinationPreimage === null) {
        throw new FileTransactionContractError("File undo replace preimage is invalid");
      }
      const replaceSteps: readonly NativeFileUndoStepKind[] = grant.request.operation === "copy"
        ? ["park_owned_destination", "restore_destination", "remove_undo_quarantine"]
        : grant.request.operation === "move" && grant.move_mode === "saga"
          ? [
              "stage_source_restore", "publish_source_restore", "park_owned_destination",
              "restore_destination", "remove_undo_quarantine"
            ]
          : ["restore_source", "restore_destination"];
      let restoredSource: FileFact | null = null;
      let copySource = validation.evidence.source;
      for (let index = 0; index < replaceSteps.length; index += 1) {
        const ordinal = index + 1;
        const stepKind = replaceSteps[index];
        const token = await authorize(ordinal, stepKind);
        mutationDispatched = true;
        const result = await helper.runStep(ordinal, stepKind);
        lastEvidence = result.evidence;
        if (stepKind === "publish_source_restore" || stepKind === "restore_source") {
          restoredSource = result.evidence.source;
          if (restoredSource === null) {
            throw new FileTransactionContractError("File undo restored source evidence is absent");
          }
        }
        if (grant.request.operation === "copy") {
          if (!sameFact(result.evidence.source, copySource)) {
            throw new FileTransactionContractError(
              "File undo copy source changed while restoring the destination"
            );
          }
          copySource = result.evidence.source;
        } else if (restoredSource !== null && stepKind !== "stage_source_restore"
          && !sameFact(result.evidence.source, restoredSource)) {
          throw new FileTransactionContractError(
            "File undo source changed after its durable restoration"
          );
        }
        await dependencies.recordStep(
          grant, activeSession, token,
          stepReceipt(grant, ordinal, stepKind, "CONFIRMED", result.evidence)
        );
      }

      const verifyOrdinal = replaceSteps.length + 1;
      const verifyToken = await authorize(verifyOrdinal, "verify_restored");
      const observed = await observePostimage(grant);
      lastEvidence = observed;
      const sourceMatches = grant.request.operation === "copy"
        ? sameFact(observed.source, copySource)
        : restoredSource !== null && sameFact(observed.source, restoredSource)
          && (grant.request.operation === "move" && grant.move_mode === "saga"
            ? sameContent(observed.source, grant.request.source.precondition)
            : sameFact(observed.source, grant.request.source.precondition));
      if (!sourceMatches
        || !sameFact(observed.destination ?? null, destinationPreimage)
        || observed.backup !== null || observed.quarantine !== null) {
        throw new FileTransactionContractError(
          "Independent replace undo postimage verification failed"
        );
      }
      const verifyEvidence: FileUndoEvidence = {
        source: observed.source,
        destination: observed.destination ?? null,
        backup: null,
        quarantine: null
      };
      await dependencies.recordStep(
        grant, activeSession, verifyToken,
        stepReceipt(grant, verifyOrdinal, "verify_restored", "CONFIRMED", verifyEvidence)
      );
      await close();
      return await dependencies.recordReceipt(
        grant, activeSession, finalReceipt(grant, "undone", verifyEvidence)
      );
    }

    if (grant.request.operation === "move" && grant.move_mode === "saga") {
      const moveSteps = [
        "stage_source_restore",
        "publish_source_restore",
        "remove_owned_destination"
      ] as const;
      let publishedSource: FileFact | null = null;
      for (let index = 0; index < moveSteps.length; index += 1) {
        const ordinal = index + 1;
        const stepKind = moveSteps[index];
        const token = await authorize(ordinal, stepKind);
        mutationDispatched = true;
        const result = await helper.runStep(ordinal, stepKind);
        lastEvidence = result.evidence;
        if (stepKind === "publish_source_restore") {
          publishedSource = result.evidence.source;
          if (publishedSource === null) {
            throw new FileTransactionContractError("Move undo source publish evidence is absent");
          }
        } else if (stepKind === "remove_owned_destination" && (
          publishedSource === null || !sameFact(result.evidence.source, publishedSource)
          || result.evidence.destination !== null
        )) {
          throw new FileTransactionContractError(
            "Move undo destination removal does not match its durable source publish"
          );
        }
        await dependencies.recordStep(
          grant, activeSession, token,
          stepReceipt(grant, ordinal, stepKind, "CONFIRMED", result.evidence)
        );
      }

      const verifyToken = await authorize(4, "verify_restored");
      const observed = await observePostimage(grant);
      lastEvidence = observed;
      if (publishedSource === null || !sameFact(observed.source, publishedSource)
        || observed.destination !== null) {
        throw new FileTransactionContractError(
          "Independent move undo postimage verification failed"
        );
      }
      await dependencies.recordStep(
        grant, activeSession, verifyToken,
        stepReceipt(grant, 4, "verify_restored", "CONFIRMED", observed)
      );
      await close();
      return await dependencies.recordReceipt(
        grant, activeSession, finalReceipt(grant, "undone", observed)
      );
    }

    if (grant.request.operation === "edit") {
      if (nowMs() > Date.parse(grant.expires_at)) {
        throw new FileTransactionContractError("File undo grant expired before its next step");
      }
      const ready = await dependencies.readyStep(
        grant, activeSession, 1, "stage_checkpoint_restore"
      );
      if (ready.state !== "ready" || ready.permit_claimed !== true) {
        throw new FileTransactionContractError("File undo step permit was not issued");
      }
      const restoreToken = privateToken(ready.step_token, "File undo step token");
      if (dependencies.fetchCheckpointMaterial === undefined) {
        throw new FileTransactionContractError("File undo checkpoint material is unavailable");
      }
      const checkpoint = checkpointMaterial(
        await dependencies.fetchCheckpointMaterial(
          grant, activeSession, restoreToken, 1
        ),
        grant,
        1
      );
      const permitted = await dependencies.permitStep(
        grant, activeSession, restoreToken, 1, "stage_checkpoint_restore"
      );
      if (permitted.state !== "running") {
        throw new FileTransactionContractError("File undo step was not permitted");
      }
      mutationDispatched = true;
      const staged = await helper.runStep(
        1, "stage_checkpoint_restore", checkpoint.content
      );
      lastEvidence = staged.evidence;
      await dependencies.recordStep(
        grant, activeSession, restoreToken,
        stepReceipt(
          grant, 1, "stage_checkpoint_restore", "CONFIRMED", staged.evidence
        )
      );

      const mutationSteps = [
        "park_edit_postimage", "publish_checkpoint_restore", "remove_undo_backup"
      ] as const;
      let restoredSource: FileFact | null = null;
      for (let index = 0; index < mutationSteps.length; index += 1) {
        const ordinal = index + 2;
        const stepKind = mutationSteps[index];
        const token = await authorize(ordinal, stepKind);
        mutationDispatched = true;
        const result = await helper.runStep(ordinal, stepKind);
        lastEvidence = result.evidence;
        if (stepKind === "publish_checkpoint_restore") {
          restoredSource = result.evidence.source;
          if (restoredSource === null) {
            throw new FileTransactionContractError("Edit undo publish evidence is absent");
          }
        } else if (stepKind === "remove_undo_backup" && (
          restoredSource === null || !sameFact(result.evidence.source, restoredSource)
          || result.evidence.staged !== null || result.evidence.backup !== null
        )) {
          throw new FileTransactionContractError(
            "Edit undo cleanup does not match its durable source publish"
          );
        }
        await dependencies.recordStep(
          grant, activeSession, token,
          stepReceipt(grant, ordinal, stepKind, "CONFIRMED", result.evidence)
        );
      }

      const verifyToken = await authorize(5, "verify_restored");
      const observed = await observePostimage(grant);
      lastEvidence = observed;
      if (
        restoredSource === null
        || !sameFact(observed.source, restoredSource)
        || !sameContent(observed.source, grant.request.source.precondition)
        || (observed.destination ?? null) !== null
      ) {
        throw new FileTransactionContractError(
          "Independent edit undo postimage verification failed"
        );
      }
      const verifyEvidence: FileUndoEvidence = {
        source: observed.source,
        staged: null,
        backup: null
      };
      await dependencies.recordStep(
        grant, activeSession, verifyToken,
        stepReceipt(grant, 5, "verify_restored", "CONFIRMED", verifyEvidence)
      );
      await close();
      return await dependencies.recordReceipt(
        grant, activeSession, finalReceipt(grant, "undone", verifyEvidence)
      );
    }

    const mutationKind = grant.request.operation === "copy"
      ? "remove_destination" as const
      : "restore_source" as const;
    const mutationToken = await authorize(1, mutationKind);
    mutationDispatched = true;
    const mutation = await helper.runStep(1, mutationKind);
    lastEvidence = mutation.evidence;
    await dependencies.recordStep(
      grant, activeSession, mutationToken,
      stepReceipt(grant, 1, mutationKind, "CONFIRMED", mutation.evidence)
    );

    const verifyToken = await authorize(2, "verify_restored");
    const observed = await observePostimage(grant);
    lastEvidence = observed;
    if (
      (grant.request.operation !== "copy"
        && !sameFact(observed.source, grant.request.source.precondition))
      || observed.destination !== null
    ) {
      throw new FileTransactionContractError("Independent file undo postimage verification failed");
    }
    await dependencies.recordStep(
      grant, activeSession, verifyToken,
      stepReceipt(grant, 2, "verify_restored", "CONFIRMED", observed)
    );
    await close();
    return await dependencies.recordReceipt(
      grant, activeSession, finalReceipt(grant, "undone", observed)
    );
  } catch (error) {
    if (!mutationDispatched || executionSession === null) throw error;
    let cleanupFailed = false;
    try {
      await close();
    } catch {
      cleanupFailed = true;
    }
    try {
      return await dependencies.recordReceipt(
        grant,
        executionSession,
        finalReceipt(
          grant,
          "uncertain",
          lastEvidence,
          cleanupFailed ? "NATIVE_UNDO_CLEANUP_UNCERTAIN" : "NATIVE_UNDO_UNCERTAIN"
        )
      );
    } catch {
      throw new NativeFileUndoUncertainError(
        cleanupFailed
          ? "File undo mutation outcome and helper cleanup are uncertain"
          : "File undo mutation outcome is uncertain"
      );
    }
  } finally {
    if (!closed) await close();
  }
}
