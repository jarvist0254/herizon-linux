import { createHash } from "node:crypto";
import path from "node:path";
import {
  FileTransactionContractError,
  type FileFact
} from "../shared/file-transaction-contracts";

export const RECOVERY_ROLES = [
  "source", "destination", "stage", "backup", "quarantine"
] as const;
export type RecoveryRole = typeof RECOVERY_ROLES[number];
export type RecoveryState = Record<RecoveryRole, FileFact | null>;

export const RECOVERY_TRANSITIONS = [
  "source_to_destination", "destination_to_source",
  "source_to_backup", "destination_to_backup",
  "backup_to_source", "backup_to_destination",
  "stage_to_source", "stage_to_destination",
  "source_to_quarantine", "destination_to_quarantine",
  "quarantine_to_source", "quarantine_to_destination"
] as const;
export type RecoveryTransition = typeof RECOVERY_TRANSITIONS[number];

export type RecoveryStep =
  | Readonly<{ kind: "validate_recovery_state" }>
  | Readonly<{
      kind: "stage_recovery_material";
      material: Readonly<
        { kind: "role"; role: "source" | "destination"; sha256: string; bytes: number }
        | { kind: "content"; sha256: string; bytes: number }
      >;
    }>
  | Readonly<{ kind: "rename_recovery_role"; transition: RecoveryTransition }>
  | Readonly<{ kind: "remove_recovery_role"; role: RecoveryRole }>
  | Readonly<{ kind: "verify_recovery_state" }>;

export type RecoveryTargetFact = null | Readonly<
  { kind: "exact"; fact: FileFact }
  | { kind: "initial"; role: RecoveryRole }
  | { kind: "created_stage" }
>;
export type RecoveryTargetState = Record<RecoveryRole, RecoveryTargetFact>;

export type RecoveryRootGrant = Readonly<{
  root_id: string;
  root_path: string;
  root_binding_digest: string;
  file_identity: string;
}>;
export type RecoveryComponentGrant = Readonly<{
  document_ref: string;
  kind: "directory";
  file_identity: string;
}>;
export type RecoveryRoleBinding = Readonly<{
  root_id: string;
  document_ref: string;
  native_path: string;
  parent_components: readonly RecoveryComponentGrant[];
}>;

export type FileRecoveryExecutionGrant = Readonly<{
  schema_version: "herizon.files.recovery-execution-grant/v1";
  recovery_id: string;
  task_id: string;
  transaction_id: string;
  request_digest: string;
  undo_digest: string | null;
  recovery_digest: string;
  mode: "apply" | "undo";
  intent: "finish" | "cancel";
  operation: "edit" | "copy" | "move" | "rename";
  destination_policy: "none" | "refuse" | "replace";
  move_mode: "atomic" | "saga" | null;
  anchor_digest: string;
  roots: readonly RecoveryRootGrant[];
  bindings: Readonly<Record<RecoveryRole, RecoveryRoleBinding | null>>;
  initial_state: RecoveryState;
  target_state: RecoveryTargetState;
  steps: readonly RecoveryStep[];
  issued_at: string;
  expires_at: string;
}>;

const ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const DIGEST = /^[0-9a-f]{64}$/;
const FILE_ID = /^fs:[0-9a-f]+:[0-9a-f]+$/;
const ROLES = new Set<string>(RECOVERY_ROLES);
const TRANSITIONS = new Set<string>(RECOVERY_TRANSITIONS);

function object(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new FileTransactionContractError(`${label} must be an object`);
  }
  return value as Record<string, unknown>;
}

function exactKeys(value: Record<string, unknown>, keys: readonly string[], label: string): void {
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  if (actual.length !== expected.length || actual.some((key, index) => key !== expected[index])) {
    throw new FileTransactionContractError(`${label} fields are invalid`);
  }
}

function id(value: unknown, label: string): string {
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

function nativePath(value: unknown, label: string): string {
  if (typeof value !== "string" || value.length > 1024
    || !/^[A-Za-z]:\\/.test(value) || value.startsWith("\\\\")
    || /[\0-\x1f]/.test(value) || value.includes("/")) {
    throw new FileTransactionContractError(`${label} must be an absolute local Windows path`);
  }
  const segments = value.length === 3 ? [] : value.slice(3).split("\\");
  if (segments.some((segment) => segment === "." || segment === ".." || segment === ""
    || /[:<>"|?*]/.test(segment))) {
    throw new FileTransactionContractError(`${label} contains a non-canonical segment`);
  }
  const normalized = path.win32.normalize(value);
  if (normalized !== value || normalized.startsWith("\\\\")) {
    throw new FileTransactionContractError(`${label} must be canonical`);
  }
  return normalized;
}

function documentRef(value: unknown, label: string): string {
  if (typeof value !== "string" || value.length < 1 || value.length > 512
    || value.includes("\\") || value.startsWith("/") || value.endsWith("/")) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  const parts = value.split("/");
  if (parts.some((part) => !part || part === "." || part === ".."
    || /[\0-\x1f<>:"|?*]/.test(part))) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  return parts.join("/");
}

function fact(value: unknown, label: string): FileFact {
  const item = object(value, label);
  exactKeys(item, ["sha256", "bytes", "mtime_ns", "file_identity"], label);
  if (!Number.isInteger(item.bytes) || (item.bytes as number) < 0
    || (item.bytes as number) > 1_048_576) {
    throw new FileTransactionContractError(`${label}.bytes is invalid`);
  }
  if (typeof item.mtime_ns !== "string" || !/^(?:0|[1-9][0-9]{0,19})$/.test(item.mtime_ns)
    || typeof item.file_identity !== "string" || !FILE_ID.test(item.file_identity)) {
    throw new FileTransactionContractError(`${label} identity is invalid`);
  }
  return {
    sha256: digest(item.sha256, `${label}.sha256`),
    bytes: item.bytes as number,
    mtime_ns: item.mtime_ns,
    file_identity: item.file_identity
  };
}

function maybeFact(value: unknown, label: string): FileFact | null {
  return value === null ? null : fact(value, label);
}

function state(value: unknown, label: string): RecoveryState {
  const item = object(value, label);
  exactKeys(item, RECOVERY_ROLES, label);
  return Object.fromEntries(RECOVERY_ROLES.map((role) => [
    role, maybeFact(item[role], `${label}.${role}`)
  ])) as RecoveryState;
}

function sameFact(left: FileFact | null, right: FileFact | null): boolean {
  return left === null || right === null ? left === right
    : left.sha256 === right.sha256 && left.bytes === right.bytes
      && left.mtime_ns === right.mtime_ns && left.file_identity === right.file_identity;
}

function rootBindingDigest(rootId: string, rootPath: string, fileIdentity: string): string {
  return createHash("sha256").update(JSON.stringify({
    file_identity: fileIdentity,
    native_path: rootPath.toLowerCase(),
    root_id: rootId
  }), "utf8").digest("hex");
}

function transitionRoles(value: RecoveryTransition): [RecoveryRole, RecoveryRole] {
  const [from, , to] = value.split("_");
  return [from as RecoveryRole, to as RecoveryRole];
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value !== null && typeof value === "object") {
    const item = value as Record<string, unknown>;
    return `{${Object.keys(item).sort().map((key) => `${JSON.stringify(key)}:${canonical(item[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

export function fileRecoveryRecordDigest(value: Pick<FileRecoveryExecutionGrant,
  "recovery_id" | "task_id" | "transaction_id" | "request_digest" | "undo_digest"
  | "mode" | "intent" | "operation" | "destination_policy" | "move_mode"
  | "anchor_digest" | "roots" | "bindings" | "initial_state" | "target_state" | "steps"
>): string {
  return createHash("sha256").update(canonical({
    schema_version: "herizon.files.recovery/v1",
    recovery_id: value.recovery_id, task_id: value.task_id,
    transaction_id: value.transaction_id, request_digest: value.request_digest,
    undo_digest: value.undo_digest, mode: value.mode, intent: value.intent,
    operation: value.operation, destination_policy: value.destination_policy,
    move_mode: value.move_mode, anchor_digest: value.anchor_digest,
    roots: value.roots, bindings: value.bindings,
    initial_state: value.initial_state, target_state: value.target_state,
    steps: value.steps
  }), "utf8").digest("hex");
}

export function parseFileRecoveryExecutionGrant(
  payload: unknown,
  options: { nowMs?: number } = {}
): FileRecoveryExecutionGrant {
  const value = object(payload, "file recovery execution grant");
  exactKeys(value, [
    "schema_version", "recovery_id", "task_id", "transaction_id", "request_digest",
    "undo_digest", "recovery_digest", "mode", "intent", "operation", "destination_policy", "move_mode",
    "anchor_digest", "roots", "bindings", "initial_state", "target_state", "steps",
    "issued_at", "expires_at"
  ], "file recovery execution grant");
  if (value.schema_version !== "herizon.files.recovery-execution-grant/v1") {
    throw new FileTransactionContractError("unsupported file recovery execution grant version");
  }
  const mode = value.mode === "apply" || value.mode === "undo" ? value.mode : null;
  const intent = value.intent === "finish" || value.intent === "cancel" ? value.intent : null;
  const operation = ["edit", "copy", "move", "rename"].includes(String(value.operation))
    ? value.operation as FileRecoveryExecutionGrant["operation"] : null;
  const destinationPolicy = ["none", "refuse", "replace"].includes(String(value.destination_policy))
    ? value.destination_policy as FileRecoveryExecutionGrant["destination_policy"] : null;
  if (!mode || !intent || !operation || !destinationPolicy
    || (operation === "edit") !== (destinationPolicy === "none")
    || (operation === "move"
      ? value.move_mode !== "atomic" && value.move_mode !== "saga"
      : value.move_mode !== null)) {
    throw new FileTransactionContractError("file recovery operation mode is invalid");
  }
  if ((mode === "undo") !== (value.undo_digest !== null)) {
    throw new FileTransactionContractError("file recovery undo lineage is invalid");
  }
  const rootsValue = value.roots;
  if (!Array.isArray(rootsValue) || rootsValue.length < 1 || rootsValue.length > 2) {
    throw new FileTransactionContractError("file recovery roots are invalid");
  }
  const roots = rootsValue.map((entry): RecoveryRootGrant => {
    const root = object(entry, "file recovery root");
    exactKeys(root, ["root_id", "root_path", "root_binding_digest", "file_identity"], "file recovery root");
    const rootId = id(root.root_id, "file recovery root_id");
    const rootPath = nativePath(root.root_path, "file recovery root_path");
    const fileIdentity = id(root.file_identity, "file recovery root identity");
    if (!FILE_ID.test(fileIdentity)) throw new FileTransactionContractError("file recovery root identity is invalid");
    const bindingDigest = digest(root.root_binding_digest, "file recovery root binding digest");
    if (bindingDigest !== rootBindingDigest(rootId, rootPath, fileIdentity)) {
      throw new FileTransactionContractError("file recovery root binding digest does not match");
    }
    return { root_id: rootId, root_path: rootPath, root_binding_digest: bindingDigest, file_identity: fileIdentity };
  });
  if (new Set(roots.map((root) => root.root_id)).size !== roots.length) {
    throw new FileTransactionContractError("file recovery roots are duplicated");
  }
  const rootMap = new Map(roots.map((root) => [root.root_id, root]));
  const bindingsValue = object(value.bindings, "file recovery bindings");
  exactKeys(bindingsValue, RECOVERY_ROLES, "file recovery bindings");
  const bindings = Object.fromEntries(RECOVERY_ROLES.map((role) => {
    if (bindingsValue[role] === null) return [role, null];
    const binding = object(bindingsValue[role], `file recovery ${role} binding`);
    exactKeys(binding, ["root_id", "document_ref", "native_path", "parent_components"], `file recovery ${role} binding`);
    const rootId = id(binding.root_id, `file recovery ${role} root_id`);
    const root = rootMap.get(rootId);
    if (!root) throw new FileTransactionContractError(`file recovery ${role} root is not registered`);
    const reference = documentRef(binding.document_ref, `file recovery ${role} document_ref`);
    const rolePath = nativePath(binding.native_path, `file recovery ${role} native_path`);
    const expectedPath = path.win32.join(root.root_path, ...reference.split("/"));
    if (rolePath.toLowerCase() !== expectedPath.toLowerCase()) {
      throw new FileTransactionContractError(`file recovery ${role} path does not match its root reference`);
    }
    const parents = reference.split("/").slice(0, -1);
    if (!Array.isArray(binding.parent_components) || binding.parent_components.length !== parents.length) {
      throw new FileTransactionContractError(`file recovery ${role} parent components are invalid`);
    }
    const parentComponents = binding.parent_components.map((entry, index): RecoveryComponentGrant => {
      const component = object(entry, `file recovery ${role} parent component`);
      exactKeys(component, ["document_ref", "kind", "file_identity"], `file recovery ${role} parent component`);
      const expectedRef = parents.slice(0, index + 1).join("/");
      if (documentRef(component.document_ref, "file recovery component ref") !== expectedRef
        || component.kind !== "directory") {
        throw new FileTransactionContractError(`file recovery ${role} parent component is invalid`);
      }
      const componentIdentity = id(component.file_identity, "file recovery component identity");
      if (!FILE_ID.test(componentIdentity)) {
        throw new FileTransactionContractError("file recovery component identity is invalid");
      }
      return { document_ref: expectedRef, kind: "directory", file_identity: componentIdentity };
    });
    return [role, { root_id: rootId, document_ref: reference, native_path: rolePath, parent_components: parentComponents }];
  })) as Record<RecoveryRole, RecoveryRoleBinding | null>;
  const boundPaths = RECOVERY_ROLES.flatMap((role) => bindings[role] === null
    ? [] : [bindings[role]!.native_path.toLowerCase()]);
  if (new Set(boundPaths).size !== boundPaths.length) {
    throw new FileTransactionContractError("file recovery role paths are aliased");
  }
  const initialState = state(value.initial_state, "file recovery initial state");
  for (const role of RECOVERY_ROLES) {
    if (bindings[role] === null && initialState[role] !== null) {
      throw new FileTransactionContractError(`file recovery ${role} fact lacks a binding`);
    }
  }
  const targetValue = object(value.target_state, "file recovery target state");
  exactKeys(targetValue, RECOVERY_ROLES, "file recovery target state");
  const targetState = Object.fromEntries(RECOVERY_ROLES.map((role) => {
    if (targetValue[role] === null) return [role, null];
    const target = object(targetValue[role], `file recovery ${role} target`);
    if (target.kind === "exact") {
      exactKeys(target, ["kind", "fact"], `file recovery ${role} target`);
      return [role, { kind: "exact", fact: fact(target.fact, `file recovery ${role} target fact`) }];
    }
    if (target.kind === "created_stage") {
      exactKeys(target, ["kind"], `file recovery ${role} target`);
      return [role, { kind: "created_stage" }];
    }
    exactKeys(target, ["kind", "role"], `file recovery ${role} target`);
    if (target.kind !== "initial" || typeof target.role !== "string" || !ROLES.has(target.role)) {
      throw new FileTransactionContractError(`file recovery ${role} target reference is invalid`);
    }
    return [role, { kind: "initial", role: target.role as RecoveryRole }];
  })) as RecoveryTargetState;
  if (!Array.isArray(value.steps) || value.steps.length < 2 || value.steps.length > 16) {
    throw new FileTransactionContractError("file recovery step plan is invalid");
  }
  const stepValues = value.steps;
  const steps = stepValues.map((entry, index): RecoveryStep => {
    const step = object(entry, "file recovery step");
    if (step.kind === "validate_recovery_state" || step.kind === "verify_recovery_state") {
      exactKeys(step, ["kind"], "file recovery step");
      if ((index === 0) !== (step.kind === "validate_recovery_state")
        || (index === stepValues.length - 1) !== (step.kind === "verify_recovery_state")) {
        throw new FileTransactionContractError("file recovery validation and verification order is invalid");
      }
      return { kind: step.kind };
    }
    if (step.kind === "rename_recovery_role") {
      exactKeys(step, ["kind", "transition"], "file recovery rename step");
      if (typeof step.transition !== "string" || !TRANSITIONS.has(step.transition)) {
        throw new FileTransactionContractError("file recovery transition is invalid");
      }
      return { kind: "rename_recovery_role", transition: step.transition as RecoveryTransition };
    }
    if (step.kind === "remove_recovery_role") {
      exactKeys(step, ["kind", "role"], "file recovery removal step");
      if (typeof step.role !== "string" || !ROLES.has(step.role)) {
        throw new FileTransactionContractError("file recovery removal role is invalid");
      }
      return { kind: "remove_recovery_role", role: step.role as RecoveryRole };
    }
    if (step.kind === "stage_recovery_material") {
      exactKeys(step, ["kind", "material"], "file recovery stage step");
      const material = object(step.material, "file recovery material");
      if (material.kind === "role") {
        exactKeys(material, ["kind", "role", "sha256", "bytes"], "file recovery material");
        if (material.role !== "source" && material.role !== "destination") {
          throw new FileTransactionContractError("file recovery material role is invalid");
        }
        return { kind: "stage_recovery_material", material: {
          kind: "role", role: material.role,
          sha256: digest(material.sha256, "file recovery material digest"),
          bytes: Number(material.bytes)
        } };
      }
      exactKeys(material, ["kind", "sha256", "bytes"], "file recovery material");
      if (material.kind !== "content") throw new FileTransactionContractError("file recovery material kind is invalid");
      return { kind: "stage_recovery_material", material: {
        kind: "content", sha256: digest(material.sha256, "file recovery material digest"),
        bytes: Number(material.bytes)
      } };
    }
    throw new FileTransactionContractError("file recovery step kind is invalid");
  });
  if (steps[0]?.kind !== "validate_recovery_state" || steps.at(-1)?.kind !== "verify_recovery_state") {
    throw new FileTransactionContractError("file recovery plan endpoints are invalid");
  }
  const symbolic = Object.fromEntries(RECOVERY_ROLES.map((role) => [
    role, initialState[role] === null ? null : `initial:${role}`
  ])) as Record<RecoveryRole, string | null>;
  let created = false;
  for (const step of steps.slice(1, -1)) {
    if (step.kind === "stage_recovery_material") {
      if (symbolic.stage !== null || bindings.stage === null || created
        || !Number.isInteger(step.material.bytes) || step.material.bytes < 0
        || step.material.bytes > 1_048_576) {
        throw new FileTransactionContractError("file recovery stage transition is invalid");
      }
      if (step.material.kind === "role") {
        const sourceFact = initialState[step.material.role];
        if (sourceFact === null || sourceFact.sha256 !== step.material.sha256
          || sourceFact.bytes !== step.material.bytes) {
          throw new FileTransactionContractError("file recovery role material is not exact");
        }
      }
      symbolic.stage = "created"; created = true;
    } else if (step.kind === "rename_recovery_role") {
      const [from, to] = transitionRoles(step.transition);
      if (bindings[from] === null || bindings[to] === null
        || symbolic[from] === null || symbolic[to] !== null) {
        throw new FileTransactionContractError("file recovery rename plan is not collision refusing");
      }
      symbolic[to] = symbolic[from]; symbolic[from] = null;
    } else if (step.kind === "remove_recovery_role") {
      if (bindings[step.role] === null || symbolic[step.role] === null) {
        throw new FileTransactionContractError("file recovery removal plan is invalid");
      }
      symbolic[step.role] = null;
    }
  }
  for (const role of RECOVERY_ROLES) {
    const target = targetState[role];
    const expected = target === null ? null
      : target.kind === "created_stage" ? "created"
        : target.kind === "initial" ? `initial:${target.role}` : `exact:${role}`;
    if (target?.kind === "exact") {
      if (!sameFact(target.fact, initialState[role]) || symbolic[role] !== `initial:${role}`) {
        throw new FileTransactionContractError("file recovery exact target is not reachable");
      }
    } else if (symbolic[role] !== expected) {
      throw new FileTransactionContractError("file recovery target state is not reachable");
    }
  }
  const issued = Date.parse(String(value.issued_at));
  const expires = Date.parse(String(value.expires_at));
  const now = options.nowMs ?? Date.now();
  if (!Number.isFinite(issued) || !Number.isFinite(expires) || expires <= issued
    || expires - issued > 60_000 || now < issued || now > expires) {
    throw new FileTransactionContractError("file recovery grant lifetime is invalid");
  }
  const normalized = {
    schema_version: "herizon.files.recovery-execution-grant/v1",
    recovery_id: id(value.recovery_id, "recovery_id"),
    task_id: id(value.task_id, "task_id"),
    transaction_id: id(value.transaction_id, "transaction_id"),
    request_digest: digest(value.request_digest, "request_digest"),
    undo_digest: value.undo_digest === null ? null : digest(value.undo_digest, "undo_digest"),
    recovery_digest: digest(value.recovery_digest, "recovery_digest"),
    mode, intent, operation, destination_policy: destinationPolicy,
    move_mode: value.move_mode as "atomic" | "saga" | null,
    anchor_digest: digest(value.anchor_digest, "anchor_digest"), roots, bindings,
    initial_state: initialState, target_state: targetState, steps,
    issued_at: new Date(issued).toISOString(), expires_at: new Date(expires).toISOString()
  } as const;
  if (fileRecoveryRecordDigest(normalized) !== normalized.recovery_digest) {
    throw new FileTransactionContractError("file recovery digest does not match its immutable plan");
  }
  return normalized;
}

export function recoveryTargetMatches(
  grant: FileRecoveryExecutionGrant,
  state: RecoveryState,
  createdStage: FileFact | null
): boolean {
  return RECOVERY_ROLES.every((role) => {
    const target = grant.target_state[role];
    const expected = target === null ? null
      : target.kind === "exact" ? target.fact
        : target.kind === "initial" ? grant.initial_state[target.role]
          : createdStage;
    return sameFact(state[role], expected);
  });
}
