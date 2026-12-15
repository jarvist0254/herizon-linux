import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { stat } from "node:fs/promises";
import { parseActionRequest, type ActionReceiptObject } from "../shared/action-contracts";
import {
  type ActionExecutionDependencies,
  type DurableAction,
  type ExecutionGrant,
  executeWindowsAction,
  parseExecutionGrant
} from "./windows-action-executor";
import { startWindowsWindowObserver } from "./windows-window-observer";
import { startWindowsLaunchLease } from "./windows-launch-lease";


const PROPOSAL_SCHEMA = "herizon.action-proposal/v1" as const;
const ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const REQUEST_KEY = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$/;
const ACTION_STATES = new Set([
  "prepared", "executing", "already_present", "observed", "failed", "uncertain", "cancelled"
]);

export type ActionProposal = {
  schema_version: typeof PROPOSAL_SCHEMA;
  request_key: string;
  objective: string;
  requester: { kind: "operator_ui" | "main_model" | "team_member"; id: string };
  conversation_id: string;
  project_id: string;
  selection_id: string;
  app_id: string;
  timeout_ms: number;
};

export type GatewayLike = {
  request<T>(path: string, init?: RequestInit): Promise<T>;
};

type ExecuteAction = (
  grant: unknown,
  dependencies: ActionExecutionDependencies
) => Promise<DurableAction>;

type ServiceOverrides = Partial<Pick<
  ActionExecutionDependencies,
  "now" | "revalidateDocument" | "revalidateExecutable" | "startObserver" | "acquireLaunchLease"
>> & { executeAction?: ExecuteAction };

function object(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error(`${label} must be an object`);
  }
  return value as Record<string, unknown>;
}

function exactKeys(value: Record<string, unknown>, keys: readonly string[], label: string): void {
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  if (actual.length !== expected.length || actual.some((key, index) => key !== expected[index])) {
    throw new Error(`${label} fields are invalid`);
  }
}

function stableId(value: unknown, label: string): string {
  if (typeof value !== "string" || !ID.test(value)) throw new Error(`${label} is invalid`);
  return value;
}

function boundedText(value: unknown, label: string, maximum: number): string {
  if (typeof value !== "string" || !value.trim() || [...value].length > maximum) {
    throw new Error(`${label} is invalid`);
  }
  const result = value.trim();
  if ([...result].some((character) => {
    const code = character.codePointAt(0)!;
    return code < 32 || code === 127 || (code >= 0xd800 && code <= 0xdfff);
  })) throw new Error(`${label} is invalid`);
  return result;
}

export function parseActionProposal(payload: unknown): ActionProposal {
  if (Buffer.byteLength(JSON.stringify(payload) ?? "", "utf8") > 16_384) {
    throw new Error("Action proposal is too large");
  }
  const value = object(payload, "Action proposal");
  exactKeys(value, [
    "schema_version", "request_key", "objective", "requester", "conversation_id",
    "project_id", "selection_id", "app_id", "timeout_ms"
  ], "Action proposal");
  if (value.schema_version !== PROPOSAL_SCHEMA) throw new Error("Unsupported action proposal schema");
  if (typeof value.request_key !== "string" || !REQUEST_KEY.test(value.request_key)) {
    throw new Error("Action proposal request_key is invalid");
  }
  const requester = object(value.requester, "Action proposal requester");
  exactKeys(requester, ["kind", "id"], "Action proposal requester");
  if (!new Set(["operator_ui", "main_model", "team_member"]).has(String(requester.kind))) {
    throw new Error("Action proposal requester kind is invalid");
  }
  if (
    !Number.isInteger(value.timeout_ms)
    || (value.timeout_ms as number) < 500
    || (value.timeout_ms as number) > 30_000
  ) throw new Error("Action proposal timeout_ms is invalid");
  return {
    schema_version: PROPOSAL_SCHEMA,
    request_key: value.request_key,
    objective: boundedText(value.objective, "Action proposal objective", 1000),
    requester: {
      kind: requester.kind as ActionProposal["requester"]["kind"],
      id: stableId(requester.id, "Action proposal requester ID")
    },
    conversation_id: stableId(value.conversation_id, "Action proposal conversation ID"),
    project_id: stableId(value.project_id, "Action proposal project ID"),
    selection_id: stableId(value.selection_id, "Action proposal selection ID"),
    app_id: stableId(value.app_id, "Action proposal application ID"),
    timeout_ms: value.timeout_ms as number
  };
}

export function operatorActionProposal(payload: unknown): ActionProposal {
  const proposal = parseActionProposal(payload);
  if (proposal.requester.kind !== "operator_ui" || proposal.requester.id !== "desktop-main") {
    throw new Error("Desktop action requester is not the trusted operator UI");
  }
  return proposal;
}

function jsonBody(value: unknown): RequestInit {
  return { method: "POST", body: JSON.stringify(value) };
}

function routeId(value: string): string {
  return encodeURIComponent(stableId(value, "Action route ID"));
}

function durableAction(value: unknown, grant: ExecutionGrant): DurableAction & Record<string, unknown> {
  const action = object(value, "Durable action");
  if (!ACTION_STATES.has(String(action.state))) throw new Error("Durable action state is invalid");
  if (action.action_id !== grant.request.action_id) {
    throw new Error("Durable action ID does not match the grant");
  }
  if (action.task_id !== grant.request.task_id) {
    throw new Error("Durable action task does not match the grant");
  }
  if (action.request_sha256 !== grant.request_digest) {
    throw new Error("Durable action digest does not match the grant");
  }
  if (action.receipt !== null && action.receipt !== undefined) object(action.receipt, "Durable receipt");
  return action as DurableAction & Record<string, unknown>;
}

function durableReplayAction(
  value: unknown,
  task: Record<string, unknown>,
  proposal: ActionProposal
): DurableAction & Record<string, unknown> {
  const action = object(value, "Durable action");
  if (!ACTION_STATES.has(String(action.state)) || action.state === "prepared") {
    throw new Error("Durable replay action state is invalid");
  }
  const request = parseActionRequest(action.request);
  if (
    task.id !== request.task_id
    || task.project_id !== proposal.project_id
    || task.conversation_id !== proposal.conversation_id
    || task.objective !== proposal.objective
    || action.action_id !== request.action_id
    || action.task_id !== request.task_id
    || action.request_sha256 !== request.digest
    || request.request_key !== proposal.request_key
    || request.requester.kind !== proposal.requester.kind
    || request.requester.id !== proposal.requester.id
    || request.authority.root_id !== proposal.project_id
    || request.target.root_id !== proposal.project_id
    || request.target.selection_id !== proposal.selection_id
    || request.target.app_id !== proposal.app_id
    || request.timeout_ms !== proposal.timeout_ms
  ) throw new Error("Durable replay action does not match the proposal");
  if (action.receipt !== null && action.receipt !== undefined) {
    object(action.receipt, "Durable receipt");
  }
  return action as DurableAction & Record<string, unknown>;
}

async function stableFile(path: string): Promise<{
  sha256: string;
  bytes: number;
  mtimeNs: string;
  identity: string;
}> {
  const before = await stat(path, { bigint: true });
  if (!before.isFile()) throw new Error("Registered path is no longer a regular file");
  const digest = createHash("sha256");
  await new Promise<void>((resolve, reject) => {
    const input = createReadStream(path);
    input.on("data", (chunk) => digest.update(chunk));
    input.once("error", reject);
    input.once("end", resolve);
  });
  const after = await stat(path, { bigint: true });
  if (
    before.dev !== after.dev
    || before.ino !== after.ino
    || before.size !== after.size
    || before.mtimeNs !== after.mtimeNs
  ) throw new Error("Registered file changed while it was being measured");
  const bytes = Number(after.size);
  if (!Number.isSafeInteger(bytes)) throw new Error("Registered file size is not safely representable");
  return {
    sha256: digest.digest("hex"),
    bytes,
    mtimeNs: after.mtimeNs.toString(10),
    identity: `fs:${after.dev.toString(16)}:${after.ino.toString(16)}`
  };
}

export async function revalidateDocumentGrant(grant: ExecutionGrant): Promise<void> {
  const current = await stableFile(grant.document_path);
  if (
    current.sha256 !== grant.request.precondition.sha256
    || current.bytes !== grant.request.precondition.bytes
    || current.mtimeNs !== grant.request.precondition.mtime_ns
    || current.identity !== grant.request.precondition.file_identity
  ) throw new Error("Selected document precondition changed");
}

export async function revalidateExecutableGrant(grant: ExecutionGrant): Promise<void> {
  const current = await stableFile(grant.executable_path);
  if (current.sha256 !== grant.executable_sha256) {
    throw new Error("Registered executable changed");
  }
}

export class WindowsActionService {
  readonly #gateway: GatewayLike;
  readonly #overrides: ServiceOverrides;

  constructor(gateway: GatewayLike, overrides: ServiceOverrides = {}) {
    this.#gateway = gateway;
    this.#overrides = overrides;
  }

  async inventory(): Promise<Record<string, unknown>> {
    return object(
      await this.#gateway.request("/v1/goals/actions/inventory"),
      "Windows action inventory"
    );
  }

  async select(rootId: string, documentRef: string): Promise<Record<string, unknown>> {
    stableId(rootId, "Selection root ID");
    boundedText(documentRef, "Selection document reference", 500);
    return object(await this.#gateway.request(
      "/v1/goals/actions/select",
      jsonBody({ root_id: rootId, document_ref: documentRef })
    ), "Windows action selection");
  }

  async open(rawProposal: unknown): Promise<{
    task: Record<string, unknown>;
    action: DurableAction & Record<string, unknown>;
  }> {
    const proposal = operatorActionProposal(rawProposal);
    const prepared = object(await this.#gateway.request(
      "/v1/goals/actions/prepare", jsonBody(proposal)
    ), "Prepared action response");
    const task = object(prepared.task, "Prepared action task");
    if (prepared.execution_grant === null) {
      return { task, action: durableReplayAction(prepared.action, task, proposal) };
    }
    const grant = parseExecutionGrant(prepared.execution_grant);
    if (task.id !== grant.request.task_id) {
      throw new Error("Prepared task does not match the execution grant");
    }
    const initialAction = durableAction(prepared.action, grant);
    if (initialAction.state !== "prepared" && initialAction.state !== "executing"
        && !["already_present", "observed", "failed", "uncertain", "cancelled"].includes(initialAction.state)) {
      throw new Error("Prepared action is not executable");
    }
    if (initialAction.state !== "prepared") {
      return { task, action: initialAction };
    }
    const dependencies: ActionExecutionDependencies = {
      now: this.#overrides.now ?? (() => new Date().toISOString()),
      revalidateDocument: this.#overrides.revalidateDocument ?? revalidateDocumentGrant,
      revalidateExecutable: this.#overrides.revalidateExecutable ?? revalidateExecutableGrant,
      startObserver: this.#overrides.startObserver ?? startWindowsWindowObserver,
      acquireLaunchLease: this.#overrides.acquireLaunchLease ?? startWindowsLaunchLease,
      markExecuting: async (taskId, actionId, requestDigest) => durableAction(
        await this.#gateway.request(
          `/v1/goals/${routeId(taskId)}/actions/${routeId(actionId)}/executing`,
          jsonBody({ request_digest: requestDigest })
        ),
        grant
      ),
      postReceipt: async (taskId, actionId, receipt: ActionReceiptObject) => durableAction(
        await this.#gateway.request(
          `/v1/goals/${routeId(taskId)}/actions/${routeId(actionId)}/receipt`,
          jsonBody(receipt)
        ),
        grant
      )
    };
    const execute = this.#overrides.executeAction ?? executeWindowsAction;
    const action = durableAction(await execute(grant, dependencies), grant);
    return { task, action };
  }
}
