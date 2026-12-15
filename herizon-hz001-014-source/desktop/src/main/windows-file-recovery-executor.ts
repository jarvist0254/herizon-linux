import { Buffer } from "node:buffer";
import { createHash } from "node:crypto";
import { FileTransactionContractError, type FileFact } from "../shared/file-transaction-contracts";
import {
  RECOVERY_ROLES,
  parseFileRecoveryExecutionGrant,
  recoveryTargetMatches,
  type FileRecoveryExecutionGrant,
  type RecoveryRole,
  type RecoveryState,
  type RecoveryStep
} from "./windows-file-recovery";
import {
  observeWindowsFileRecoveryState,
  startWindowsFileRecoveryHelper
} from "./windows-file-recovery-helper";

export type FileRecoveryStepResult = Readonly<{
  ordinal: number;
  step: RecoveryStep;
  before: RecoveryState;
  after: RecoveryState;
}>;

export type WindowsFileRecoveryHelperSession = Readonly<{
  helperSessionId: string;
  runStep(ordinal: number, step: RecoveryStep, content?: Uint8Array): Promise<FileRecoveryStepResult>;
  close(): Promise<void>;
}>;

export type FileRecoveryStepReceipt = Readonly<{
  schema_version: "herizon.files.recovery-step-receipt/v1";
  recovery_id: string;
  task_id: string;
  transaction_id: string;
  anchor_digest: string;
  recovery_digest: string;
  ordinal: number;
  step: RecoveryStep;
  verification: "CONFIRMED";
  evidence: Readonly<{ before: RecoveryState; after: RecoveryState }>;
}>;

export type FileRecoveryReceipt = Readonly<{
  schema_version: "herizon.files.recovery-receipt/v1";
  recovery_id: string;
  task_id: string;
  transaction_id: string;
  anchor_digest: string;
  recovery_digest: string;
  mode: "apply" | "undo";
  intent: "finish" | "cancel";
  effect_state: "recovered" | "uncertain";
  final_state: RecoveryState;
  verification: "PASS" | "UNCERTAIN";
  error_code: null | "NATIVE_RECOVERY_UNCERTAIN";
}>;

export type FileRecoveryExecutionDependencies<Result> = Readonly<{
  nowMs?(): number;
  startHelper?(grant: FileRecoveryExecutionGrant): Promise<WindowsFileRecoveryHelperSession>;
  claimRecovery(grant: FileRecoveryExecutionGrant): Promise<{
    state: string; execution_claimed: boolean; execution_session?: string;
  }>;
  readyStep(
    grant: FileRecoveryExecutionGrant, executionSession: string,
    ordinal: number, step: RecoveryStep
  ): Promise<{ state: string; permit_claimed: boolean; step_token?: string }>;
  permitStep(
    grant: FileRecoveryExecutionGrant, executionSession: string, stepToken: string,
    ordinal: number, step: RecoveryStep
  ): Promise<{ state: string }>;
  fetchMaterial?(
    grant: FileRecoveryExecutionGrant, executionSession: string,
    stepToken: string, ordinal: number
  ): Promise<unknown>;
  recordStep(
    grant: FileRecoveryExecutionGrant, executionSession: string,
    stepToken: string, receipt: FileRecoveryStepReceipt
  ): Promise<void>;
  observeState?(
    grant: FileRecoveryExecutionGrant,
    expected: RecoveryState
  ): Promise<RecoveryState>;
  recordReceipt(
    grant: FileRecoveryExecutionGrant, executionSession: string,
    receipt: FileRecoveryReceipt
  ): Promise<Result>;
}>;

export class NativeFileRecoveryUncertainError extends FileTransactionContractError {
  readonly mayHaveMutated = true;
}

const TOKEN = /^[A-Za-z0-9_-]{43}$/;
function token(value: unknown, label: string): string {
  if (typeof value !== "string" || !TOKEN.test(value)) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  return value;
}

function sameFact(left: FileFact | null, right: FileFact | null): boolean {
  return left === null || right === null ? left === right
    : left.sha256 === right.sha256 && left.bytes === right.bytes
      && left.mtime_ns === right.mtime_ns && left.file_identity === right.file_identity;
}

function sameState(left: RecoveryState, right: RecoveryState): boolean {
  return RECOVERY_ROLES.every((role) => sameFact(left[role], right[role]));
}

function unchangedExcept(
  before: RecoveryState, after: RecoveryState, changed: ReadonlySet<RecoveryRole>
): boolean {
  return RECOVERY_ROLES.every((role) => changed.has(role) || sameFact(before[role], after[role]));
}

function transitionRoles(step: Extract<RecoveryStep, { kind: "rename_recovery_role" }>): [RecoveryRole, RecoveryRole] {
  const [from, , to] = step.transition.split("_");
  return [from as RecoveryRole, to as RecoveryRole];
}

function validateTransition(result: FileRecoveryStepResult): void {
  const { step, before, after } = result;
  if (step.kind === "validate_recovery_state" || step.kind === "verify_recovery_state") {
    if (!sameState(before, after)) throw new FileTransactionContractError("File recovery observation mutated state");
    return;
  }
  if (step.kind === "stage_recovery_material") {
    if (before.stage !== null || after.stage === null
      || after.stage.sha256 !== step.material.sha256 || after.stage.bytes !== step.material.bytes
      || !unchangedExcept(before, after, new Set(["stage"]))) {
      throw new FileTransactionContractError("File recovery stage evidence is invalid");
    }
    return;
  }
  if (step.kind === "rename_recovery_role") {
    const [from, to] = transitionRoles(step);
    if (before[from] === null || before[to] !== null || after[from] !== null
      || !sameFact(after[to], before[from])
      || !unchangedExcept(before, after, new Set([from, to]))) {
      throw new FileTransactionContractError("File recovery rename evidence is invalid");
    }
    return;
  }
  if (before[step.role] === null || after[step.role] !== null
    || !unchangedExcept(before, after, new Set([step.role]))) {
    throw new FileTransactionContractError("File recovery removal evidence is invalid");
  }
}

function material(value: unknown, expected: { sha256: string; bytes: number }): Buffer {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new FileTransactionContractError("File recovery material is unavailable");
  }
  const item = value as Record<string, unknown>;
  const keys = Object.keys(item).sort();
  if (keys.join(",") !== "bytes,content_base64,sha256"
    || item.sha256 !== expected.sha256 || item.bytes !== expected.bytes
    || typeof item.content_base64 !== "string") {
    throw new FileTransactionContractError("File recovery material is unavailable");
  }
  const content = Buffer.from(item.content_base64, "base64");
  if (content.toString("base64") !== item.content_base64
    || content.byteLength !== expected.bytes
    || createHash("sha256").update(content).digest("hex") !== expected.sha256) {
    throw new FileTransactionContractError("File recovery material is unavailable");
  }
  return content;
}

function receipt(
  grant: FileRecoveryExecutionGrant, ordinal: number,
  step: RecoveryStep, result: FileRecoveryStepResult
): FileRecoveryStepReceipt {
  return {
    schema_version: "herizon.files.recovery-step-receipt/v1",
    recovery_id: grant.recovery_id, task_id: grant.task_id,
    transaction_id: grant.transaction_id, anchor_digest: grant.anchor_digest,
    recovery_digest: grant.recovery_digest,
    ordinal, step, verification: "CONFIRMED",
    evidence: { before: result.before, after: result.after }
  };
}

export async function executeWindowsFileRecovery<Result>(
  payload: unknown,
  dependencies: FileRecoveryExecutionDependencies<Result>
): Promise<Result> {
  const nowMs = dependencies.nowMs ?? Date.now;
  const grant = parseFileRecoveryExecutionGrant(payload, { nowMs: nowMs() });
  const helper = await (dependencies.startHelper ?? startWindowsFileRecoveryHelper)(grant);
  const observeState = dependencies.observeState ?? observeWindowsFileRecoveryState;
  let closed = false;
  let executionSession: string | null = null;
  let mutationDispatched = false;
  let current = grant.initial_state;
  let createdStage: FileFact | null = null;
  const close = async () => {
    if (closed) return;
    closed = true;
    await helper.close();
  };
  try {
    const claim = await dependencies.claimRecovery(grant);
    if (claim.state !== "recovering" || claim.execution_claimed !== true) {
      throw new FileTransactionContractError("File recovery execution was not claimed");
    }
    const session = token(claim.execution_session, "File recovery execution session");
    executionSession = session;
    for (let ordinal = 0; ordinal < grant.steps.length; ordinal += 1) {
      const step = grant.steps[ordinal];
      if (nowMs() > Date.parse(grant.expires_at)) {
        throw new FileTransactionContractError("File recovery grant expired before its next step");
      }
      const ready = await dependencies.readyStep(grant, session, ordinal, step);
      if (ready.state !== "ready" || ready.permit_claimed !== true) {
        throw new FileTransactionContractError("File recovery step permit was not issued");
      }
      const stepToken = token(ready.step_token, "File recovery step token");
      let content: Buffer | undefined;
      if (step.kind === "stage_recovery_material" && step.material.kind === "content") {
        if (!dependencies.fetchMaterial) {
          throw new FileTransactionContractError("File recovery material is unavailable");
        }
        content = material(
          await dependencies.fetchMaterial(grant, session, stepToken, ordinal),
          step.material
        );
      }
      const permitted = await dependencies.permitStep(grant, session, stepToken, ordinal, step);
      if (permitted.state !== "running") {
        throw new FileTransactionContractError("File recovery step was not permitted");
      }
      if (step.kind !== "validate_recovery_state" && step.kind !== "verify_recovery_state") {
        mutationDispatched = true;
      }
      const result = await helper.runStep(ordinal, step, content);
      if (result.ordinal !== ordinal || JSON.stringify(result.step) !== JSON.stringify(step)
        || !sameState(result.before, current)) {
        throw new FileTransactionContractError("File recovery helper lineage is invalid");
      }
      validateTransition(result);
      current = result.after;
      if (step.kind === "stage_recovery_material") createdStage = result.after.stage;
      if (step.kind === "verify_recovery_state"
        && !recoveryTargetMatches(grant, current, createdStage)) {
        throw new FileTransactionContractError("File recovery target verification failed");
      }
      await dependencies.recordStep(grant, session, stepToken, receipt(grant, ordinal, step, result));
    }
    await close();
    const independent = await observeState(grant, current);
    if (!sameState(independent, current)
      || !recoveryTargetMatches(grant, independent, createdStage)) {
      throw new FileTransactionContractError("Independent file recovery verification failed");
    }
    return await dependencies.recordReceipt(grant, session, {
      schema_version: "herizon.files.recovery-receipt/v1",
      recovery_id: grant.recovery_id, task_id: grant.task_id,
      transaction_id: grant.transaction_id, anchor_digest: grant.anchor_digest,
      recovery_digest: grant.recovery_digest,
      mode: grant.mode, intent: grant.intent, effect_state: "recovered",
      final_state: independent, verification: "PASS", error_code: null
    });
  } catch (error) {
    if (!mutationDispatched || executionSession === null) throw error;
    try { await close(); } catch { /* uncertainty is already conservative */ }
    try {
      return await dependencies.recordReceipt(grant, executionSession, {
        schema_version: "herizon.files.recovery-receipt/v1",
        recovery_id: grant.recovery_id, task_id: grant.task_id,
        transaction_id: grant.transaction_id, anchor_digest: grant.anchor_digest,
        recovery_digest: grant.recovery_digest,
        mode: grant.mode, intent: grant.intent, effect_state: "uncertain",
        final_state: current, verification: "UNCERTAIN",
        error_code: "NATIVE_RECOVERY_UNCERTAIN"
      });
    } catch {
      throw new NativeFileRecoveryUncertainError("File recovery mutation outcome is uncertain");
    }
  } finally {
    if (!closed) await close();
  }
}
