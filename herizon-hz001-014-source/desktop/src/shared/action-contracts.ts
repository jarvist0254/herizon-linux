import { createHash } from "node:crypto";

export const ACTION_SCHEMA_VERSION = "herizon.action/v1" as const;
export const RECEIPT_SCHEMA_VERSION = "herizon.action-receipt/v1" as const;

const ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const DIGEST = /^[0-9a-f]{64}$/;
const WINDOW_HANDLE = /^0x0*[1-9A-Fa-f][0-9A-Fa-f]*$/;
const RFC3339 = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,7}))?(Z|([+-])(\d{2}):(\d{2}))$/;
const WINDOWS_RESERVED = new Set([
  "CON", "PRN", "AUX", "NUL",
  ...Array.from({ length: 9 }, (_, index) => "COM" + (index + 1)),
  ...Array.from({ length: 9 }, (_, index) => "LPT" + (index + 1))
]);
const WINDOWS_INVALID = new Set([...`<>:"|?*`]);
const REQUESTER_KINDS = new Set(["operator_ui", "main_model", "team_member"] as const);
const EFFECT_STATES = new Set(["observed", "already_present", "failed", "uncertain", "cancelled"] as const);
const MATCH_METHODS = new Set([
  "process_command_line_exact_path", "uia_document_exact_path", "app_session_exact_path"
] as const);
const WINDOW_CHANGES = new Set(["new_window", "changed_window", "already_present"] as const);

export class ActionContractError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ActionContractError";
  }
}

type JsonRecord = Record<string, unknown>;

function object(value: unknown, label: string): JsonRecord {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ActionContractError(`${label} must be an object`);
  }
  return value as JsonRecord;
}

function exactKeys(value: JsonRecord, expected: readonly string[], label: string): void {
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  if (actual.length !== wanted.length || actual.some((key, index) => key !== wanted[index])) {
    throw new ActionContractError(`${label} fields are invalid`);
  }
}

function text(value: unknown, label: string, maximum = 128): string {
  if (typeof value !== "string" || [...value].length < 1 || [...value].length > maximum) {
    throw new ActionContractError(`${label} must contain 1-${maximum} characters`);
  }
  if ([...value].some((char) => char.charCodeAt(0) < 32 || char.charCodeAt(0) === 127)) {
    throw new ActionContractError(`${label} contains control characters`);
  }
  if ([...value].some((char) => {
    const unit = char.charCodeAt(0);
    return char.length === 1 && unit >= 0xD800 && unit <= 0xDFFF;
  })) {
    throw new ActionContractError(label + " contains invalid Unicode");
  }
  return value;
}

function stableId(value: unknown, label: string): string {
  const result = text(value, label);
  if (!ID.test(result)) throw new ActionContractError(`${label} is not a valid stable ID`);
  return result;
}

function digest(value: unknown, label: string): string {
  const result = text(value, label, 64);
  if (!DIGEST.test(result)) throw new ActionContractError(`${label} must be a lowercase SHA-256`);
  return result;
}

function integer(value: unknown, label: string, minimum: number, maximum: number): number {
  if (!Number.isSafeInteger(value) || (value as number) < minimum || (value as number) > maximum) {
    throw new ActionContractError(`${label} must be an integer from ${minimum} to ${maximum}`);
  }
  return value as number;
}

function documentRef(value: unknown): string {
  const result = text(value, "target.document_ref", 500).replace(/\\/g, "/");
  const parts = result.split("/");
  const invalidSegment = parts.some((part) => {
    const normalized = part.replace(/[ .]+$/u, "");
    const deviceStem = normalized.split(".", 1)[0]?.replace(/[ .]+$/u, "").toUpperCase();
    return !part || part === "." || part === ".." || normalized !== part
      || [...part].some((char) => WINDOWS_INVALID.has(char))
      || (deviceStem !== undefined && WINDOWS_RESERVED.has(deviceStem));
  });
  if (/^[A-Za-z]:/.test(result) || result.startsWith("/") || invalidSegment) {
    throw new ActionContractError("target.document_ref must be a clean registered-root-relative path");
  }
  return result;
}

function observationDocumentRef(value: unknown): string {
  try {
    return documentRef(value);
  } catch (error) {
    if (error instanceof ActionContractError) {
      throw new ActionContractError(error.message.replace("target.document_ref", "observation.document_ref"));
    }
    throw error;
  }
}

function unsignedIntegerText(value: unknown, label: string): string {
  const result = text(value, label, 20);
  if (!/^(?:0|[1-9]\d{0,18})$/.test(result) || BigInt(result) > 9_223_372_036_854_775_807n) {
    throw new ActionContractError(label + " must be an unsigned 64-bit decimal string");
  }
  return result;
}

function timestamp(value: unknown, label: string): { text: string; instantNs: bigint } {
  const result = text(value, label, 40);
  const match = RFC3339.exec(result);
  if (!match) throw new ActionContractError(label + " must be strict RFC-3339");
  const numbers = match.slice(1, 7).map(Number);
  const [year, month, day, hour, minute, second] = numbers;
  if ([year, month, day, hour, minute, second].some((item) => item === undefined)) {
    throw new ActionContractError(label + " must be strict RFC-3339");
  }
  const utc = Date.UTC(year!, month! - 1, day!, hour!, minute!, second!);
  const calendar = new Date(utc);
  if (
    year! < 2000
    || year! > 2100
    || calendar.getUTCFullYear() !== year
    || calendar.getUTCMonth() !== month! - 1
    || calendar.getUTCDate() !== day
    || calendar.getUTCHours() !== hour
    || calendar.getUTCMinutes() !== minute
    || calendar.getUTCSeconds() !== second
  ) {
    throw new ActionContractError(label + " must be strict RFC-3339");
  }
  const offsetHours = match[10] === undefined ? 0 : Number(match[10]);
  const offsetMinutes = match[11] === undefined ? 0 : Number(match[11]);
  if (offsetHours > 23 || offsetMinutes > 59) {
    throw new ActionContractError(label + " must be strict RFC-3339");
  }
  const offsetSign = match[9] === "-" ? -1 : 1;
  const offsetMs = offsetSign * (offsetHours * 60 + offsetMinutes) * 60_000;
  const fractionNs = BigInt((match[7] ?? "").padEnd(9, "0") || "0");
  return { text: result, instantNs: BigInt(utc - offsetMs) * 1_000_000n + fractionNs };
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value === "string" || typeof value === "boolean" || typeof value === "number") {
    const encoded = JSON.stringify(value);
    if (encoded === undefined) throw new ActionContractError("value is not canonical JSON");
    return encoded;
  }
  if (typeof value !== "object") throw new ActionContractError("value is not canonical JSON");
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  const record = value as JsonRecord;
  return `{${Object.keys(record).sort().map((key) => `${JSON.stringify(key)}:${canonicalJson(record[key])}`).join(",")}}`;
}

export interface ActionRequester {
  kind: "operator_ui" | "main_model" | "team_member";
  id: string;
}

export interface ActionAuthority {
  reference: string;
  root_id: string;
  effect: "read_open";
}

export interface ActionTarget {
  root_id: string;
  root_binding_digest: string;
  document_ref: string;
  selection_id: string;
  app_id: string;
  app_binding_digest: string;
  executable_sha256: string;
}

export interface ActionPrecondition {
  sha256: string;
  bytes: number;
  mtime_ns: string;
  file_identity: string;
}

export type ActionRequestObject = {
  schema_version: typeof ACTION_SCHEMA_VERSION;
  action_id: string;
  task_id: string;
  request_key: string;
  capability_id: "files.open";
  requester: ActionRequester;
  authority: ActionAuthority;
  target: ActionTarget;
  precondition: ActionPrecondition;
  timeout_ms: number;
};

export class ParsedActionRequest {
  readonly digest: string;

  constructor(private readonly value: ActionRequestObject) {
    this.digest = createHash("sha256").update(canonicalJson(value), "utf8").digest("hex");
  }

  get schema_version() { return this.value.schema_version; }
  get action_id() { return this.value.action_id; }
  get task_id() { return this.value.task_id; }
  get request_key() { return this.value.request_key; }
  get capability_id() { return this.value.capability_id; }
  get requester() { return { ...this.value.requester }; }
  get authority() { return { ...this.value.authority }; }
  get target() { return { ...this.value.target }; }
  get precondition() { return { ...this.value.precondition }; }
  get timeout_ms() { return this.value.timeout_ms; }

  toPublicObject(): ActionRequestObject {
    return {
      ...this.value,
      requester: { ...this.value.requester },
      authority: { ...this.value.authority },
      target: { ...this.value.target },
      precondition: { ...this.value.precondition }
    };
  }

  toJSON(): ActionRequestObject {
    return this.toPublicObject();
  }
}

export interface ActionObservation {
  baseline_observed_at: string;
  launch_attempted_at: string | null;
  observed_at: string;
  app_id: string;
  executable_sha256: string;
  process_id: number;
  window_handle: string;
  window_title: string;
  document_ref: string;
  visible: true;
  match: "exact_document";
  match_method: "process_command_line_exact_path" | "uia_document_exact_path" | "app_session_exact_path";
  baseline_window_fingerprint: string | null;
  window_fingerprint: string;
  window_change: "new_window" | "changed_window" | "already_present";
}

export type ActionReceiptObject = {
  schema_version: typeof RECEIPT_SCHEMA_VERSION;
  action_id: string;
  task_id: string;
  request_digest: string;
  capability_id: "files.open";
  effect_state: "observed" | "already_present" | "failed" | "uncertain" | "cancelled";
  observation: ActionObservation | null;
  verification: "PASS" | "FAIL" | "UNCERTAIN";
  error_code: string | null;
};

export class ParsedActionReceipt {
  constructor(private readonly value: ActionReceiptObject) {}

  get schema_version() { return this.value.schema_version; }
  get action_id() { return this.value.action_id; }
  get task_id() { return this.value.task_id; }
  get request_digest() { return this.value.request_digest; }
  get capability_id() { return this.value.capability_id; }
  get effect_state() { return this.value.effect_state; }
  get observation() { return this.value.observation ? { ...this.value.observation } : null; }
  get verification() { return this.value.verification; }
  get error_code() { return this.value.error_code; }
  get taskPhase(): "completed" | "partial" | "failed" | "cancelled" {
    if (this.value.effect_state === "cancelled") return "cancelled";
    if (this.value.verification === "PASS") return "completed";
    if (this.value.verification === "UNCERTAIN") return "partial";
    return "failed";
  }
  get task_phase(): "completed" | "partial" | "failed" | "cancelled" { return this.taskPhase; }

  toPublicObject(): ActionReceiptObject {
    return { ...this.value, observation: this.value.observation ? { ...this.value.observation } : null };
  }

  toJSON(): ActionReceiptObject {
    return this.toPublicObject();
  }
}

export function parseActionRequest(payload: unknown): ParsedActionRequest {
  const value = object(payload, "action request");
  exactKeys(value, [
    "schema_version", "action_id", "task_id", "request_key", "capability_id",
    "requester", "authority", "target", "precondition", "timeout_ms"
  ], "action request");
  if (value.schema_version !== ACTION_SCHEMA_VERSION) throw new ActionContractError("unsupported action schema version");
  if (value.capability_id !== "files.open") throw new ActionContractError("unsupported action capability");

  const requester = object(value.requester, "requester");
  exactKeys(requester, ["kind", "id"], "requester");
  const kind = text(requester.kind, "requester.kind") as ActionRequester["kind"];
  if (!REQUESTER_KINDS.has(kind)) throw new ActionContractError("requester.kind is unsupported");

  const authority = object(value.authority, "authority");
  exactKeys(authority, ["reference", "root_id", "effect"], "authority");
  if (authority.effect !== "read_open") throw new ActionContractError("authority.effect must be read_open");

  const target = object(value.target, "target");
  exactKeys(target, [
    "root_id", "root_binding_digest", "document_ref", "selection_id", "app_id",
    "app_binding_digest", "executable_sha256"
  ], "target");
  const authorityRoot = stableId(authority.root_id, "authority.root_id");
  const targetRoot = stableId(target.root_id, "target.root_id");
  if (authorityRoot !== targetRoot) throw new ActionContractError("target root does not match authority root");

  const precondition = object(value.precondition, "precondition");
  exactKeys(precondition, ["sha256", "bytes", "mtime_ns", "file_identity"], "precondition");
  return new ParsedActionRequest({
    schema_version: ACTION_SCHEMA_VERSION,
    action_id: stableId(value.action_id, "action_id"),
    task_id: stableId(value.task_id, "task_id"),
    request_key: stableId(value.request_key, "request_key"),
    capability_id: "files.open",
    requester: { kind, id: stableId(requester.id, "requester.id") },
    authority: { reference: stableId(authority.reference, "authority.reference"), root_id: authorityRoot, effect: "read_open" },
    target: {
      root_id: targetRoot,
      root_binding_digest: digest(target.root_binding_digest, "target.root_binding_digest"),
      document_ref: documentRef(target.document_ref),
      selection_id: stableId(target.selection_id, "target.selection_id"),
      app_id: stableId(target.app_id, "target.app_id"),
      app_binding_digest: digest(target.app_binding_digest, "target.app_binding_digest"),
      executable_sha256: digest(target.executable_sha256, "target.executable_sha256")
    },
    precondition: {
      sha256: digest(precondition.sha256, "precondition.sha256"),
      bytes: integer(precondition.bytes, "precondition.bytes", 0, 1_000_000_000),
      mtime_ns: unsignedIntegerText(precondition.mtime_ns, "precondition.mtime_ns"),
      file_identity: stableId(precondition.file_identity, "precondition.file_identity")
    },
    timeout_ms: integer(value.timeout_ms, "timeout_ms", 500, 30_000)
  });
}

function parseObservation(payload: unknown): ActionObservation {
  const value = object(payload, "observation");
  exactKeys(value, [
    "baseline_observed_at", "launch_attempted_at", "observed_at", "app_id",
    "executable_sha256", "process_id", "window_handle", "window_title", "document_ref",
    "visible", "match", "match_method", "baseline_window_fingerprint",
    "window_fingerprint", "window_change"
  ], "observation");
  const baseline = timestamp(value.baseline_observed_at, "observation.baseline_observed_at");
  const observed = timestamp(value.observed_at, "observation.observed_at");
  const launched = value.launch_attempted_at === null
    ? null
    : timestamp(value.launch_attempted_at, "observation.launch_attempted_at");
  if (
    observed.instantNs < baseline.instantNs
    || (launched !== null
      && (launched.instantNs < baseline.instantNs || launched.instantNs > observed.instantNs))
  ) {
    throw new ActionContractError("observation timestamps are out of order");
  }
  const windowHandle = text(value.window_handle, "observation.window_handle", 34);
  if (!WINDOW_HANDLE.test(windowHandle)) throw new ActionContractError("observation.window_handle is invalid");
  if (value.visible !== true) throw new ActionContractError("observed document window must be visible");
  if (value.match !== "exact_document") throw new ActionContractError("observation.match must be exact_document");
  const matchMethod = text(value.match_method, "observation.match_method") as ActionObservation["match_method"];
  if (!MATCH_METHODS.has(matchMethod)) {
    throw new ActionContractError("observation.match_method does not prove the exact path");
  }
  const windowChange = text(value.window_change, "observation.window_change") as ActionObservation["window_change"];
  if (!WINDOW_CHANGES.has(windowChange)) throw new ActionContractError("observation.window_change is invalid");
  return {
    baseline_observed_at: baseline.text,
    launch_attempted_at: launched?.text ?? null,
    observed_at: observed.text,
    app_id: stableId(value.app_id, "observation.app_id"),
    executable_sha256: digest(value.executable_sha256, "observation.executable_sha256"),
    process_id: integer(value.process_id, "observation.process_id", 1, 2_147_483_647),
    window_handle: windowHandle,
    window_title: text(value.window_title, "observation.window_title", 512),
    document_ref: observationDocumentRef(value.document_ref),
    visible: true,
    match: "exact_document",
    match_method: matchMethod,
    baseline_window_fingerprint: value.baseline_window_fingerprint === null
      ? null
      : digest(value.baseline_window_fingerprint, "observation.baseline_window_fingerprint"),
    window_fingerprint: digest(value.window_fingerprint, "observation.window_fingerprint"),
    window_change: windowChange
  };
}

export function parseActionReceipt(payload: unknown, request?: ParsedActionRequest): ParsedActionReceipt {
  if (!request) throw new ActionContractError("receipt verification requires its authorized request");
  const value = object(payload, "action receipt");
  exactKeys(value, [
    "schema_version", "action_id", "task_id", "request_digest", "capability_id",
    "effect_state", "observation", "verification", "error_code"
  ], "action receipt");
  if (value.schema_version !== RECEIPT_SCHEMA_VERSION) throw new ActionContractError("unsupported action receipt schema version");
  if (value.capability_id !== "files.open") throw new ActionContractError("unsupported receipt capability");
  const effectState = text(value.effect_state, "effect_state") as ActionReceiptObject["effect_state"];
  if (!EFFECT_STATES.has(effectState)) throw new ActionContractError("unsupported effect_state");
  const expected = effectState === "observed" || effectState === "already_present"
    ? "PASS" : effectState === "uncertain" ? "UNCERTAIN" : "FAIL";
  if (value.verification !== expected) throw new ActionContractError("verification does not match effect_state");
  const observation = value.observation === null ? null : parseObservation(value.observation);
  if (expected === "PASS" && !observation) throw new ActionContractError("PASS requires an exact visible window observation");
  if (expected !== "PASS" && observation) throw new ActionContractError("non-PASS receipt cannot claim an exact observation");
  if (expected !== "PASS" && value.error_code === null) throw new ActionContractError("non-PASS receipt requires error_code");
  if (expected === "PASS" && value.error_code !== null) throw new ActionContractError("PASS receipt cannot include error_code");
  const receiptObject: ActionReceiptObject = {
    schema_version: RECEIPT_SCHEMA_VERSION,
    action_id: stableId(value.action_id, "action_id"),
    task_id: stableId(value.task_id, "task_id"),
    request_digest: digest(value.request_digest, "request_digest"),
    capability_id: "files.open",
    effect_state: effectState,
    observation,
    verification: expected,
    error_code: value.error_code === null ? null : stableId(value.error_code, "error_code")
  };
  const receipt = new ParsedActionReceipt(receiptObject);
  if (receipt.action_id !== request.action_id) throw new ActionContractError("receipt action does not match request");
  if (receipt.task_id !== request.task_id) throw new ActionContractError("receipt task does not match request");
  if (receipt.request_digest !== request.digest) throw new ActionContractError("receipt digest does not match request");
  if (receipt.capability_id !== request.capability_id) throw new ActionContractError("receipt capability does not match request");
  if (receipt.observation?.app_id !== undefined && receipt.observation.app_id !== request.target.app_id) {
    throw new ActionContractError("observed app does not match request");
  }
  if (receipt.observation?.document_ref !== undefined && receipt.observation.document_ref !== request.target.document_ref) {
    throw new ActionContractError("observed document does not match request");
  }
  if (
    receipt.observation?.executable_sha256 !== undefined
    && receipt.observation.executable_sha256 !== request.target.executable_sha256
  ) {
    throw new ActionContractError("observed executable does not match request");
  }
  if (receipt.effect_state === "observed" && receipt.observation) {
    if (!receipt.observation.launch_attempted_at) {
      throw new ActionContractError("observed launch requires launch_attempted_at");
    }
    if (!["new_window", "changed_window"].includes(receipt.observation.window_change)) {
      throw new ActionContractError("observed launch requires a new or changed window");
    }
    if (
      receipt.observation.window_change === "new_window"
      && receipt.observation.baseline_window_fingerprint !== null
    ) {
      throw new ActionContractError("new_window cannot have a baseline window fingerprint");
    }
    if (
      receipt.observation.window_change === "changed_window"
      && (
        receipt.observation.baseline_window_fingerprint === null
        || receipt.observation.baseline_window_fingerprint === receipt.observation.window_fingerprint
      )
    ) {
      throw new ActionContractError("changed_window requires a different baseline fingerprint");
    }
  } else if (receipt.effect_state === "already_present" && receipt.observation) {
    if (receipt.observation.launch_attempted_at) {
      throw new ActionContractError("already_present cannot include a launch attempt");
    }
    if (receipt.observation.window_change !== "already_present") {
      throw new ActionContractError("already_present requires baseline window evidence");
    }
    if (receipt.observation.baseline_window_fingerprint !== receipt.observation.window_fingerprint) {
      throw new ActionContractError("already_present baseline fingerprint does not match");
    }
  }
  return receipt;
}
