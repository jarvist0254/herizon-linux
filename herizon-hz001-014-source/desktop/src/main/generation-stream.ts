import type { GenerationEvent, JsonObject } from "../shared/contracts";

const EVENT_TYPES = new Set(["meta", "status", "delta", "snapshot", "sources", "usage", "timing", "done", "error", "route_change", "farm_metadata"]);
const ROUTE = /^(?:farm\/[A-Za-z0-9_.:@+-]{1,160}|ollama:[A-Za-z0-9_.:@+-]{1,160})$/;
const LABEL = /^[A-Za-z0-9][A-Za-z0-9 _.@-]{0,159}$/;
const RELATIVE_PATH = /^(?!.*(?:^|\/)\.\.?\/)[A-Za-z0-9][A-Za-z0-9_. /-]{0,159}$/;
const SOURCE_KIND = /^[a-z][a-z0-9_-]{0,31}$/;
const SOURCE_ID = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/;
const TAG = /^[A-Za-z0-9][A-Za-z0-9_.:@+/-]{0,159}$/;
const FAILURE_KIND = new Set(["unavailable", "capacity", "timeout", "invalid_tool", "failed_verification"]);
const SECRET = /\b(?:token|secret|password|credential|api[_ -]?key|private[_ -]?key)\b/i;
const CREDENTIAL_VALUE = /(?:\bBearer\s+\S+|\b(?:token|secret|password|credential|api[_ -]?key|private[_ -]?key)\s*[:=]|gateway\.token|-----BEGIN.*PRIVATE KEY)/i;

function isObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function projectGenerationEvent(event: GenerationEvent): GenerationEvent {
  const projectSources = (value: unknown): JsonObject[] => !Array.isArray(value) ? [] : value.slice(0, 64).flatMap((source) => {
    if (!isObject(source) || typeof source.label !== "string") return [];
    if (!LABEL.test(source.label) || SECRET.test(source.label)) return [];
    const projected: JsonObject = { label: source.label.slice(0, 160) };
    if (typeof source.kind === "string" && SOURCE_KIND.test(source.kind)) projected.kind = source.kind;
    if (typeof source.id === "string" && SOURCE_ID.test(source.id)) projected.id = source.id;
    if (typeof source.url === "string" && source.url.length <= 300) {
      try { const url = new URL(source.url); if (url.protocol === "https:" && !url.search && !url.hash) projected.url = url.toString(); } catch { /* omit unsafe URL */ }
    }
    return [projected];
  });
  const route = (value: unknown): JsonObject | undefined => {
    if (!isObject(value)) return undefined;
    const next: JsonObject = {};
    for (const key of ["selected_route", "from", "to"] as const) if (typeof value[key] === "string" && ROUTE.test(value[key])) next[key] = value[key];
    if (typeof value.attempt === "number" && Number.isInteger(value.attempt) && value.attempt >= 1 && value.attempt <= 2) next.attempt = value.attempt;
    for (const key of ["selected_name", "topology", "reason"] as const) if (typeof value[key] === "string" && LABEL.test(value[key])) next[key] = value[key].slice(0, 160);
    for (const key of ["roles", "components", "tags"] as const) {
      const pattern = key === "roles" ? LABEL : TAG;
      if (Array.isArray(value[key])) next[key] = value[key].slice(0, 8).filter((item): item is string => typeof item === "string" && pattern.test(item)).map((item) => item.slice(0, 160));
    }
    if (typeof value.evidence_level === "string" && /^[a-z_]{1,32}$/.test(value.evidence_level)) next.evidence_level = value.evidence_level;
    if (typeof value.confidence === "number" && Number.isFinite(value.confidence) && value.confidence >= 0 && value.confidence <= 1) next.confidence = value.confidence;
    for (const key of ["context_tokens", "expected_cold_seconds", "expected_generation_seconds", "expected_total_seconds"] as const) if (typeof value[key] === "number" && Number.isFinite(value[key]) && value[key] >= 0 && value[key] <= 1_000_000) next[key] = value[key];
    if (typeof value.residency === "string" && /^(?:resident|cold|cold_or_unknown|partial|unknown|NOT_CHECKED)$/.test(value.residency)) next.residency = value.residency;
    if (isObject(value.vram)) {
      const vram: JsonObject = {};
      for (const key of ["required_mib", "free_mib", "used_mib"] as const) if (typeof value.vram[key] === "number" && Number.isInteger(value.vram[key]) && value.vram[key] >= 0 && value.vram[key] <= 1_000_000) vram[key] = value.vram[key];
      if (Object.keys(vram).length) next.vram = vram;
    }
    if (Array.isArray(value.fallback_history)) {
      const item = value.fallback_history[0];
      if (isObject(item) && typeof item.route === "string" && ROUTE.test(item.route) && typeof item.failure_kind === "string" && FAILURE_KIND.has(item.failure_kind)) next.fallback_history = [{ route: item.route, failure_kind: item.failure_kind }];
    }
    return Object.keys(next).length ? next : undefined;
  };
  const farm = (value: unknown): JsonObject | undefined => {
    if (!isObject(value)) return undefined;
    const next: JsonObject = {};
    const selected = route(value.route);
    if (selected) next.route = selected;
    if (isObject(value.project) && typeof value.project.id === "string" && typeof value.project.name === "string" && LABEL.test(value.project.name)) next.project = { id: value.project.id.slice(0, 80), name: value.project.name.slice(0, 160) };
    if (isObject(value.retrieval) && typeof value.retrieval.status === "string" && typeof value.retrieval.source_count === "number") next.retrieval = { status: value.retrieval.status.slice(0, 32), source_count: Math.max(0, Math.min(64, Math.floor(value.retrieval.source_count))) };
    if (typeof value.conversation_id === "string" && /^[0-9a-f-]{8,64}$/i.test(value.conversation_id)) next.conversation_id = value.conversation_id;
    if (Array.isArray(value.touched)) next.touched = value.touched.slice(0, 64).filter((item): item is string => typeof item === "string" && RELATIVE_PATH.test(item)).map((item) => item.slice(0, 160));
    const sources = projectSources(value.retrieval_sources);
    if (sources.length) next.sources = sources;
    if (value.checkpoint !== undefined) next.checkpoint = value.checkpoint === null ? null : "PRESENT";
    if (isObject(value.tdr) && typeof value.tdr.green === "boolean") next.tdr = { green: value.tdr.green };
    if (isObject(value.diff)) {
      const diff: JsonObject = {};
      if (typeof value.diff.status === "string" && /^[a-z_]{1,32}$/.test(value.diff.status)) diff.status = value.diff.status;
      if (Array.isArray(value.diff.files)) diff.files = value.diff.files.slice(0, 16).filter((item): item is string => typeof item === "string" && RELATIVE_PATH.test(item)).map((item) => item.slice(0, 160));
      if (Object.keys(diff).length) next.diff = diff;
    }
    return Object.keys(next).length ? next : undefined;
  };
  if (event.type === "sources") return { seq: event.seq, type: event.type, data: { sources: projectSources(event.data.sources) } };
  if (event.type === "route_change") {
    const data: JsonObject = { route: route(event.data.route) ?? {} };
    for (const key of ["from", "to"] as const) if (typeof event.data[key] === "string" && ROUTE.test(event.data[key])) data[key] = event.data[key];
    if (typeof event.data.failure_kind === "string" && FAILURE_KIND.has(event.data.failure_kind)) data.failure_kind = event.data.failure_kind;
    return { seq: event.seq, type: event.type, data };
  }
  if (event.type === "farm_metadata") return { seq: event.seq, type: event.type, data: { farm: farm(event.data.farm) ?? {} } };
  const telemetry = (data: JsonObject): JsonObject => {
    if (event.data.timing_scope === "job-after-runtime-lease") data.timing_scope = event.data.timing_scope;
    if (typeof event.data.generation_includes_reasoning === "boolean") data.generation_includes_reasoning = event.data.generation_includes_reasoning;
    for (const key of ["preparation_ms", "recipe_elapsed_ms", "loading_ms", "first_token_ms", "first_activity_ms", "stage_first_activity_ms", "elapsed_ms", "tokens_per_second", "stage_loading_ms", "stage_first_token_ms", "prompt_processing_ms", "prompt_tokens_per_second"] as const) {
      const value = event.data[key];
      if (value === null || typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 86_400_000) data[key] = value;
    }
    if (typeof event.data.output_termination === "string" && /^(?:stop|length|tool_calls)$/.test(event.data.output_termination)) data.output_termination = event.data.output_termination;
    if (isObject(event.data.context_budget)) {
      const source = event.data.context_budget;
      const budget: JsonObject = {};
      for (const key of ["requested_context", "effective_context", "input_used", "input_limit", "output_reserved", "margin_tokens", "evidence_used", "evidence_limit"] as const) {
        const value = source[key];
        if (typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= 1_000_000) budget[key] = value;
      }
      for (const key of ["estimator", "scope"] as const) {
        if (typeof source[key] === "string" && /^[a-z0-9-]{1,80}$/.test(source[key])) budget[key] = source[key];
      }
      if (Object.keys(budget).length) data.context_budget = budget;
    }
    for (const key of ["stage", "stages"] as const) {
      const value = event.data[key];
      if (typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= 12) data[key] = value;
    }
    if (typeof event.data.role === "string" && LABEL.test(event.data.role)) data.role = event.data.role.slice(0, 40);
    if (Array.isArray(event.data.crew_board)) {
      data.crew_board = event.data.crew_board.slice(0, 12).flatMap((row) => {
        if (!isObject(row) || typeof row.role !== "string" || !LABEL.test(row.role)) return [];
        const status = typeof row.status === "string" && /^(?:idle|queued|running|completed)$/.test(row.status) ? row.status : "idle";
        const task = typeof row.task === "string" && row.task.length <= 240 && !SECRET.test(row.task) ? row.task.slice(0, 240) : "idle";
        return [{ role: row.role.slice(0, 40), task, status }];
      });
    }
    if (typeof event.data.model === "string" && TAG.test(event.data.model) && !SECRET.test(event.data.model)) data.model = event.data.model;
    const selected = route(event.data.route); if (selected) data.route = selected;
    const receipt = farm(event.data.farm); if (receipt) data.farm = receipt;
    return data;
  };
  const integer = (value: unknown): number | undefined => typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= 1_000_000 ? value : undefined;
  let data: JsonObject = {};
  if (event.type === "delta" || event.type === "snapshot") {
    if (typeof event.data.content === "string" && event.data.content.length <= (event.type === "snapshot" ? 524_288 : 65_536)) data.content = event.data.content;
    if (typeof event.data.buffered === "boolean") data.buffered = event.data.buffered;
    data = telemetry(data);
  } else if (event.type === "status") {
    if (typeof event.data.state === "string" && /^(?:queued|running|loading|reasoning|generating|reviewing|retrieving|finalizing|cancelling)$/.test(event.data.state)) data.state = event.data.state;
    data = telemetry(data);
  } else if (event.type === "usage" || event.type === "timing") {
    for (const key of ["prompt_tokens", "completion_tokens", "total_tokens"] as const) { const value = integer(event.data[key]); if (value !== undefined) data[key] = value; }
    if (typeof event.data.usage_missing === "boolean") data.usage_missing = event.data.usage_missing;
    data = telemetry(data);
  } else if (event.type === "done") {
    if (typeof event.data.state === "string" && /^(?:completed|cancelled|failed)$/.test(event.data.state)) data.state = event.data.state;
    data = telemetry(data);
  } else if (event.type === "meta") {
    for (const key of ["model", "arm"] as const) if (typeof event.data[key] === "string" && TAG.test(event.data[key]) && !SECRET.test(event.data[key])) data[key] = event.data[key];
    data = telemetry(data);
  } else if (event.type === "error") {
    data.message = typeof event.data.message === "string" && event.data.message.length <= 600 && !/[\u0000-\u001F\u007F]/.test(event.data.message) && !CREDENTIAL_VALUE.test(event.data.message) ? event.data.message : "Generation failed";
    data = telemetry(data);
  }
  return { ...event, data };
}

export class GenerationEventParser {
  #buffer = "";
  readonly #maxFrameBytes: number;

  constructor(options: { maxFrameBytes?: number } = {}) {
    this.#maxFrameBytes = options.maxFrameBytes ?? 1024 * 1024;
  }

  push(chunk: string): GenerationEvent[] {
    this.#buffer += chunk.replace(/\r\n/g, "\n");
    if (Buffer.byteLength(this.#buffer, "utf8") > this.#maxFrameBytes && !this.#buffer.includes("\n\n")) {
      throw new Error("Generation event frame is too large");
    }
    const events: GenerationEvent[] = [];
    let boundary: number;
    while ((boundary = this.#buffer.indexOf("\n\n")) >= 0) {
      const frame = this.#buffer.slice(0, boundary);
      this.#buffer = this.#buffer.slice(boundary + 2);
      if (Buffer.byteLength(frame, "utf8") > this.#maxFrameBytes) throw new Error("Generation event frame is too large");
      if (!frame || frame.startsWith(":")) continue;
      const eventName = frame.split("\n").find((line) => line.startsWith("event:"))?.slice(6).trim();
      const data = frame.split("\n").filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart()).join("\n");
      if (!eventName || !data) throw new Error("Malformed generation event");
      let parsed: unknown;
      try { parsed = JSON.parse(data); } catch { throw new Error("Malformed generation event JSON"); }
      if (!isObject(parsed) || !Number.isInteger(parsed.seq) || (parsed.seq as number) < 1 ||
          typeof parsed.type !== "string" || !EVENT_TYPES.has(parsed.type) || !isObject(parsed.data)) {
        throw new Error("Malformed generation event payload");
      }
      if (parsed.type !== eventName) throw new Error("Generation event type mismatch");
      events.push(parsed as unknown as GenerationEvent);
    }
    if (Buffer.byteLength(this.#buffer, "utf8") > this.#maxFrameBytes) {
      throw new Error("Generation event frame is too large");
    }
    return events;
  }
}
