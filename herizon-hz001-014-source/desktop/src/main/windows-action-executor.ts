import path from "node:path";
import { spawn as nodeSpawn, type ChildProcess, type SpawnOptions } from "node:child_process";
import {
  ActionContractError,
  ActionReceiptObject,
  ParsedActionRequest,
  parseActionReceipt,
  parseActionRequest
} from "../shared/action-contracts";


export type ExecutionGrant = {
  schema_version: "herizon.execution-grant/v1";
  request: ReturnType<ParsedActionRequest["toPublicObject"]>;
  request_digest: string;
  root_path: string;
  document_path: string;
  executable_path: string;
  executable_sha256: string;
  executable_precondition: {
    sha256: string;
    bytes: number;
    mtime_ns: string;
    file_identity: string;
  };
  root_binding_digest: string;
  app_binding_digest: string;
  issued_at: string;
  expires_at: string;
};

export type ObserverMatch = {
  observedAt: string;
  appId: string;
  executableSha256: string;
  processId: number;
  windowHandle: string;
  windowTitle: string;
  documentRef: string;
  matchMethod: "process_command_line_exact_path" | "uia_document_exact_path" | "app_session_exact_path";
  windowFingerprint: string;
  windowChange: "new_window" | "changed_window" | "already_present";
  baselineWindowFingerprint: string | null;
};

export type ObserverSession = {
  baselineObservedAt: string;
  baselineMatch: ObserverMatch | null;
  observeAfterLaunch(launch: { acceptedAt: string; processId: number }): Promise<ObserverMatch | null>;
  close(): Promise<void>;
};

export type DurableAction = {
  state: string;
  receipt: ActionReceiptObject | null;
  execution_claimed?: boolean;
};

export type SpawnResult =
  | { accepted: true; acceptedAt: string; processId: number }
  | { accepted: false; errorCode: string; mayHaveLaunched?: boolean };

type SpawnAdapter = (
  executablePath: string,
  args: string[],
  options: SpawnOptions
) => ChildProcess;

function boundedLaunchEnvironment(): NodeJS.ProcessEnv {
  const names = [
    "SystemDrive", "SystemRoot", "WINDIR", "TEMP", "TMP", "USERPROFILE",
    "LOCALAPPDATA", "APPDATA", "ProgramData"
  ];
  const environment: NodeJS.ProcessEnv = {};
  for (const name of names) {
    const value = process.env[name];
    if (value) environment[name] = value;
  }
  return environment;
}

export async function spawnRegisteredApplication(
  executablePath: string,
  documentPath: string,
  options: {
    spawn?: SpawnAdapter;
    now?: () => string;
    timeoutMs?: number;
  } = {}
): Promise<SpawnResult> {
  const executable = nativePath(
    executablePath, "Registered executable path", "executable"
  );
  const document = nativePath(documentPath, "Registered document path", "document");
  const spawn = options.spawn ?? (nodeSpawn as SpawnAdapter);
  const now = options.now ?? (() => new Date().toISOString());
  const timeoutMs = options.timeoutMs ?? 3000;
  if (!Number.isInteger(timeoutMs) || timeoutMs < 10 || timeoutMs > 10_000) {
    throw new ActionContractError("Spawn acknowledgment timeout is invalid");
  }
  let child: ChildProcess;
  try {
    child = spawn(executable, [document], {
      shell: false,
      windowsVerbatimArguments: false,
      windowsHide: false,
      detached: false,
      stdio: "ignore",
      cwd: path.win32.dirname(document),
      env: boundedLaunchEnvironment()
    });
  } catch {
    return {
      accepted: false,
      errorCode: "SPAWN_REJECTED",
      mayHaveLaunched: false
    };
  }
  return new Promise((resolve) => {
    let settled = false;
    const finish = (result: SpawnResult) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      child.removeListener("spawn", onSpawn);
      child.removeListener("error", onError);
      resolve(result);
    };
    const onSpawn = () => {
      if (!Number.isInteger(child.pid) || Number(child.pid) < 1) {
        finish({ accepted: false, errorCode: "SPAWN_PID_UNAVAILABLE", mayHaveLaunched: true });
        return;
      }
      finish({ accepted: true, acceptedAt: now(), processId: Number(child.pid) });
    };
    const onError = () => finish({
      accepted: false,
      errorCode: "SPAWN_REJECTED",
      mayHaveLaunched: false
    });
    child.once("spawn", onSpawn);
    child.once("error", onError);
    const timer = setTimeout(() => finish({
      accepted: false,
      errorCode: "SPAWN_ACK_TIMEOUT",
      mayHaveLaunched: child.pid !== undefined
    }), timeoutMs);
    timer.unref?.();
  });
}

export type ActionExecutionDependencies = {
  now(): string;
  revalidateDocument(grant: ExecutionGrant): Promise<void>;
  revalidateExecutable(grant: ExecutionGrant): Promise<void>;
  startObserver(grant: ExecutionGrant): Promise<ObserverSession>;
  acquireLaunchLease(grant: ExecutionGrant): Promise<{
    launch(): Promise<SpawnResult>;
    close(outcome?: "observed" | "failed" | "uncertain" | "cancelled"): Promise<void>;
  }>;
  markExecuting(taskId: string, actionId: string, requestDigest: string): Promise<DurableAction>;
  postReceipt(
    taskId: string,
    actionId: string,
    receipt: ActionReceiptObject
  ): Promise<DurableAction>;
};

const GRANT_KEYS = [
  "schema_version", "request", "request_digest", "root_path", "document_path",
  "executable_path", "executable_sha256", "root_binding_digest", "app_binding_digest",
  "executable_precondition", "issued_at", "expires_at"
] as const;
const DIGEST = /^[0-9a-f]{64}$/;
const SERVER_TIMESTAMP = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const TERMINAL_STATES = new Set([
  "observed", "already_present", "failed", "uncertain", "cancelled"
]);

function object(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ActionContractError(label + " must be an object");
  }
  return value as Record<string, unknown>;
}

function exactKeys(value: Record<string, unknown>, keys: readonly string[], label: string): void {
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  if (actual.length !== expected.length || actual.some((key, index) => key !== expected[index])) {
    throw new ActionContractError(label + " fields are invalid");
  }
}

function digest(value: unknown, label: string): string {
  if (typeof value !== "string" || !DIGEST.test(value)) {
    throw new ActionContractError(label + " must be a lowercase SHA-256");
  }
  return value;
}

function nativePath(value: unknown, label: string, kind: "root" | "document" | "executable"): string {
  if (
    typeof value !== "string"
    || value.length < 4
    || value.length > 1000
    || [...value].some((char) => char.charCodeAt(0) < 32 || char.charCodeAt(0) === 127)
    || !path.win32.isAbsolute(value)
    || value.startsWith("\\\\")
    || value.startsWith("\\\\?\\")
    || value.startsWith("\\\\.\\")
    || value.slice(2).includes(":")
  ) {
    throw new ActionContractError(label + " must be a safe absolute drive path");
  }
  const normalized = path.win32.normalize(value);
  if (normalized !== value || (kind === "executable" && path.win32.extname(value).toLowerCase() !== ".exe")) {
    throw new ActionContractError(
      kind === "executable" ? label + " must be a normalized .exe path" : label + " must be normalized"
    );
  }
  return value;
}

function serverTime(value: unknown, label: string): number {
  if (typeof value !== "string" || !SERVER_TIMESTAMP.test(value)) {
    throw new ActionContractError(label + " must be an exact UTC server timestamp");
  }
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) throw new ActionContractError(label + " is invalid");
  return parsed;
}

export function parseExecutionGrant(payload: unknown): ExecutionGrant {
  const value = object(payload, "Execution grant");
  exactKeys(value, GRANT_KEYS, "Execution grant");
  if (value.schema_version !== "herizon.execution-grant/v1") {
    throw new ActionContractError("Unsupported execution grant version");
  }
  const request = parseActionRequest(value.request);
  const requestDigest = digest(value.request_digest, "Execution grant request_digest");
  if (request.digest !== requestDigest) {
    throw new ActionContractError("Execution grant request digest does not match");
  }
  const rootPath = nativePath(value.root_path, "Execution grant root path", "root");
  const documentPath = nativePath(value.document_path, "Execution grant document path", "document");
  const executablePath = nativePath(value.executable_path, "Execution grant executable path", "executable");
  const relative = path.win32.relative(rootPath, documentPath);
  if (!relative || relative === ".." || relative.startsWith("..\\") || path.win32.isAbsolute(relative)) {
    throw new ActionContractError("Execution grant document escaped its registered root");
  }
  const executableSha256 = digest(value.executable_sha256, "Execution grant executable_sha256");
  const executablePrecondition = object(
    value.executable_precondition, "Execution grant executable_precondition"
  );
  exactKeys(
    executablePrecondition,
    ["sha256", "bytes", "mtime_ns", "file_identity"],
    "Execution grant executable_precondition"
  );
  if (
    digest(executablePrecondition.sha256, "Execution grant executable precondition sha256") !== executableSha256
    || !Number.isSafeInteger(executablePrecondition.bytes)
    || (executablePrecondition.bytes as number) < 1
    || typeof executablePrecondition.mtime_ns !== "string"
    || !/^[1-9][0-9]{0,19}$/.test(executablePrecondition.mtime_ns)
    || typeof executablePrecondition.file_identity !== "string"
    || !/^fs:[0-9a-f]+:[0-9a-f]+$/.test(executablePrecondition.file_identity)
  ) throw new ActionContractError("Execution grant executable precondition is invalid");
  const rootBindingDigest = digest(value.root_binding_digest, "Execution grant root_binding_digest");
  const appBindingDigest = digest(value.app_binding_digest, "Execution grant app_binding_digest");
  if (
    executableSha256 !== request.target.executable_sha256
    || rootBindingDigest !== request.target.root_binding_digest
    || appBindingDigest !== request.target.app_binding_digest
  ) {
    throw new ActionContractError("Execution grant binding digest does not match its request");
  }
  const issued = serverTime(value.issued_at, "Execution grant issued_at");
  const expires = serverTime(value.expires_at, "Execution grant expires_at");
  if (expires <= issued || expires - issued > request.timeout_ms) {
    throw new ActionContractError("Execution grant lifetime exceeds the authorized timeout");
  }
  return {
    schema_version: "herizon.execution-grant/v1",
    request: request.toPublicObject(),
    request_digest: requestDigest,
    root_path: rootPath,
    document_path: documentPath,
    executable_path: executablePath,
    executable_sha256: executableSha256,
    executable_precondition: {
      sha256: executableSha256,
      bytes: executablePrecondition.bytes as number,
      mtime_ns: executablePrecondition.mtime_ns,
      file_identity: executablePrecondition.file_identity
    },
    root_binding_digest: rootBindingDigest,
    app_binding_digest: appBindingDigest,
    issued_at: value.issued_at as string,
    expires_at: value.expires_at as string
  };
}

function failedReceipt(
  request: ParsedActionRequest,
  effectState: "failed" | "uncertain" | "cancelled",
  errorCode: string
): ActionReceiptObject {
  const receipt: ActionReceiptObject = {
    schema_version: "herizon.action-receipt/v1",
    action_id: request.action_id,
    task_id: request.task_id,
    request_digest: request.digest,
    capability_id: "files.open",
    effect_state: effectState,
    observation: null,
    verification: effectState === "uncertain" ? "UNCERTAIN" : "FAIL",
    error_code: errorCode
  };
  return parseActionReceipt(receipt, request).toPublicObject();
}

function successReceipt(
  request: ParsedActionRequest,
  baselineObservedAt: string,
  match: ObserverMatch,
  launchAttemptedAt: string | null,
  state: "observed" | "already_present"
): ActionReceiptObject {
  const receipt: ActionReceiptObject = {
    schema_version: "herizon.action-receipt/v1",
    action_id: request.action_id,
    task_id: request.task_id,
    request_digest: request.digest,
    capability_id: "files.open",
    effect_state: state,
    observation: {
      baseline_observed_at: baselineObservedAt,
      launch_attempted_at: launchAttemptedAt,
      observed_at: match.observedAt,
      app_id: match.appId,
      executable_sha256: match.executableSha256,
      process_id: match.processId,
      window_handle: match.windowHandle,
      window_title: match.windowTitle,
      document_ref: match.documentRef,
      visible: true,
      match: "exact_document",
      match_method: match.matchMethod,
      baseline_window_fingerprint: state === "already_present"
        ? match.windowFingerprint
        : match.baselineWindowFingerprint,
      window_fingerprint: match.windowFingerprint,
      window_change: state === "already_present" ? "already_present" : match.windowChange
    },
    verification: "PASS",
    error_code: null
  };
  return parseActionReceipt(receipt, request).toPublicObject();
}

async function persistReceipt(
  deps: ActionExecutionDependencies,
  request: ParsedActionRequest,
  receipt: ActionReceiptObject
): Promise<DurableAction> {
  const persisted = await deps.postReceipt(request.task_id, request.action_id, receipt);
  if (
    persisted.state !== receipt.effect_state
    || !persisted.receipt
    || persisted.receipt.request_digest !== request.digest
    || persisted.receipt.verification !== receipt.verification
  ) {
    throw new Error("Durable receipt persistence did not confirm the action result");
  }
  parseActionReceipt(persisted.receipt, request);
  return persisted;
}

export async function executeWindowsAction(
  payload: unknown,
  deps: ActionExecutionDependencies
): Promise<DurableAction> {
  const grant = parseExecutionGrant(payload);
  const request = parseActionRequest(grant.request);
  if (Date.parse(deps.now()) > Date.parse(grant.expires_at)) {
    return persistReceipt(deps, request, failedReceipt(request, "cancelled", "GRANT_EXPIRED"));
  }
  try {
    await deps.revalidateDocument(grant);
    await deps.revalidateExecutable(grant);
  } catch {
    return persistReceipt(deps, request, failedReceipt(request, "cancelled", "PRECONDITION_CHANGED"));
  }

  let observer: ObserverSession;
  try {
    observer = await deps.startObserver(grant);
  } catch {
    return persistReceipt(deps, request, failedReceipt(request, "cancelled", "OBSERVER_UNAVAILABLE"));
  }

  try {
    if (observer.baselineMatch) {
      const executing = await deps.markExecuting(
        request.task_id, request.action_id, request.digest
      );
      if (TERMINAL_STATES.has(executing.state)) return executing;
      if (executing.state !== "executing" || executing.execution_claimed !== true) {
        return executing;
      }
      const receipt = successReceipt(
        request,
        observer.baselineObservedAt,
        observer.baselineMatch,
        null,
        "already_present"
      );
      return await persistReceipt(deps, request, receipt);
    }

    let lease: Awaited<ReturnType<ActionExecutionDependencies["acquireLaunchLease"]>>;
    let leaseOutcome: "observed" | "failed" | "uncertain" | "cancelled" = "cancelled";
    try {
      lease = await deps.acquireLaunchLease(grant);
    } catch {
      return await persistReceipt(
        deps, request, failedReceipt(request, "cancelled", "PRECONDITION_CHANGED")
      );
    }
    try {
      const executing = await deps.markExecuting(
        request.task_id, request.action_id, request.digest
      );
      if (TERMINAL_STATES.has(executing.state)) return executing;
      if (executing.state !== "executing" || executing.execution_claimed !== true) {
        return executing;
      }
      if (Date.parse(deps.now()) > Date.parse(grant.expires_at)) {
        leaseOutcome = "cancelled";
        return await persistReceipt(
          deps, request, failedReceipt(request, "cancelled", "GRANT_EXPIRED")
        );
      }

      let launched: SpawnResult;
      try {
        launched = await lease.launch();
      } catch {
        launched = { accepted: false, errorCode: "SPAWN_REJECTED", mayHaveLaunched: true };
      }
      if (!launched.accepted) {
        leaseOutcome = launched.mayHaveLaunched ? "uncertain" : "failed";
        return await persistReceipt(
          deps,
          request,
          failedReceipt(
            request,
            launched.mayHaveLaunched ? "uncertain" : "failed",
            launched.errorCode
          )
        );
      }
      let observed: ObserverMatch | null;
      try {
        observed = await observer.observeAfterLaunch(launched);
      } catch {
        observed = null;
      }
      if (!observed) {
        leaseOutcome = "uncertain";
        return await persistReceipt(
          deps, request, failedReceipt(request, "uncertain", "WINDOW_NOT_PROVED")
        );
      }
      const receipt = successReceipt(
        request, observer.baselineObservedAt, observed, launched.acceptedAt, "observed"
      );
      leaseOutcome = "observed";
      return await persistReceipt(deps, request, receipt);
    } finally {
      await lease.close(leaseOutcome);
    }
  } finally {
    await observer.close();
  }
}
