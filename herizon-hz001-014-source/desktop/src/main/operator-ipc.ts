/** Main-owned, fixed lifecycle request construction. Renderer never supplies confirmation or force. */
export type OperatorAction = "load-selected" | "unload-selected" | "unload-all";

const ROUTE = /^(?!.*(?:^|\/)\.\.?\/)(?:farm\/[A-Za-z0-9_.:@+-]{1,160}|ollama:[A-Za-z0-9_.:@+/-]{1,300})$/;

export function operatorIpcRequest(action: OperatorAction, route?: unknown, extra?: unknown):
  { path: string; body: Record<string, unknown> } {
  if (extra !== undefined) throw new Error("Invalid operator lifecycle input");
  if (action === "unload-all") {
    if (route !== undefined) throw new Error("Invalid operator lifecycle input");
    return { path: "/v1/desktop/operator/unload-all", body: { confirm: true } };
  }
  if (typeof route !== "string" || !ROUTE.test(route)) throw new Error("Invalid catalog route");
  return { path: `/v1/desktop/operator/${action}`, body: { route, confirm: true } };
}

const TASK_REQUEST_KEY = /^[A-Za-z0-9._:-]{1,128}$/;
const PROJECT_ID = /^[A-Za-z0-9-]{1,128}$/;
const TASK_TEMPLATES = {
  python_edit_and_test: {
    capabilities: ["discover", "read", "write", "test"],
    requiresPytestTarget: true
  }
} as const;

const PROJECT_RELATIVE_PATH_LIMIT = 240;
const PROJECT_RELATIVE_ARTIFACT_LIMIT = 8;
const WINDOWS_RESERVED_NAMES = new Set([
  "AUX", "CON", "PRN", "NUL", "CONIN$", "CONOUT$",
  "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
  "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
  "COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³"
]);

function windowsReservedComponent(value: string): boolean {
  const base = value.split(".", 1)[0].split(":", 1)[0].replace(/ +$/, "").toUpperCase();
  return WINDOWS_RESERVED_NAMES.has(base);
}

function projectRelativePath(value: unknown): string {
  if (typeof value !== "string" || value.length > PROJECT_RELATIVE_PATH_LIMIT || value !== value.trim() || /[\u0000-\u001f\u007f]/.test(value)) {
    throw new Error("Task declarations must use project-relative paths");
  }
  const normalized = value.replace(/\\/g, "/");
  if (!normalized || normalized.startsWith("/") || normalized.startsWith("//") || /^[A-Za-z]:/.test(normalized)) {
    throw new Error("Task declarations must use project-relative paths");
  }
  const segments = normalized.split("/");
  if (segments.some((segment) => !segment || segment === "." || segment === ".." || segment.endsWith(".") || segment.endsWith(" ") || segment.includes(":") || windowsReservedComponent(segment) || /[\u0000-\u001f\u007f]/.test(segment))) {
    throw new Error("Task declarations must use project-relative paths");
  }
  return segments.join("/");
}

function declaredPytestTarget(value: unknown): string {
  if (typeof value !== "string" || value.length > PROJECT_RELATIVE_PATH_LIMIT || value !== value.trim() || /[\u0000-\u001f\u007f]/.test(value)) {
    throw new Error("Task declarations must use project-relative paths");
  }
  const [file, ...nodeParts] = value.split("::");
  if (nodeParts.some((part) => !part)) throw new Error("Task declarations must use project-relative paths");
  return `${projectRelativePath(file)}${nodeParts.length ? `::${nodeParts.join("::")}` : ""}`;
}

function expectedArtifacts(value: unknown): string[] {
  if (!Array.isArray(value) || value.length === 0 || value.length > PROJECT_RELATIVE_ARTIFACT_LIMIT) {
    throw new Error("Authorized tasks require one or more project-relative expected artifacts");
  }
  const unique = new Map<string, string>();
  for (const item of value) {
    const path = projectRelativePath(item);
    unique.set(path.toLocaleLowerCase(), path);
  }
  return [...unique.values()];
}

/** Fixed desktop task admission. The renderer can name a registered project, never an execution root. */
export function authorizedTaskIpcRequest(input: unknown): { path: string; body: Record<string, unknown> } {
  if (!input || typeof input !== "object" || Array.isArray(input)) throw new Error("Authorized tasks require a registered project ID");
  const value = input as Record<string, unknown>;
  const permitted = new Set(["objective", "kind", "project_id", "request_key", "template", "expected_artifacts", "pytest_target"]);
  if (Object.keys(value).some((key) => !permitted.has(key)) || value.kind !== "authorized_task" ||
      typeof value.objective !== "string" || !value.objective.trim() || value.objective.length > 16_000 ||
      typeof value.project_id !== "string" || !PROJECT_ID.test(value.project_id) ||
      typeof value.request_key !== "string" || !TASK_REQUEST_KEY.test(value.request_key) ||
      value.template !== "python_edit_and_test") {
    throw new Error("Authorized tasks require a registered project ID and request key");
  }
  const template = TASK_TEMPLATES[value.template];
  const artifacts = expectedArtifacts(value.expected_artifacts);
  const pytestTarget = template.requiresPytestTarget ? declaredPytestTarget(value.pytest_target) : undefined;
  return { path: "/v1/goals", body: {
    objective: value.objective.trim(), kind: "authorized_task", project_id: value.project_id,
    request_key: value.request_key, route_hint: "auto", capabilities: [...template.capabilities],
    expected_artifacts: artifacts, checks: pytestTarget ? [{ kind: "pytest", target: pytestTarget }] : []
  } };
}

const DIGEST = /^[0-9a-f]{64}$/i;

export function authorizedTaskImportIpcRequest(input: unknown): { path: string; body: Record<string, unknown> } {
  if (!input || typeof input !== "object" || Array.isArray(input)) throw new Error("Import requires a task id");
  const value = input as Record<string, unknown>;
  const permitted = new Set(["id", "reported_artifacts"]);
  if (Object.keys(value).some((key) => !permitted.has(key)) || typeof value.id !== "string" || !TASK_REQUEST_KEY.test(value.id)) {
    throw new Error("Import requires a task id");
  }
  const reported = value.reported_artifacts;
  if (!reported || typeof reported !== "object" || Array.isArray(reported)) {
    throw new Error("Import requires reported artifacts");
  }
  const artifacts: Record<string, string> = {};
  for (const [name, digest] of Object.entries(reported)) {
    if (typeof digest !== "string" || !DIGEST.test(digest)) throw new Error("Import artifact digest is invalid");
    artifacts[projectRelativePath(name)] = digest.toLowerCase();
  }
  if (Object.keys(artifacts).length === 0) throw new Error("Import requires reported artifacts");
  return { path: `/v1/goals/${encodeURIComponent(value.id)}/import`, body: { reported_artifacts: artifacts } };
}
