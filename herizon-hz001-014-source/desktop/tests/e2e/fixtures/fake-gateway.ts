import { createServer, type Server, type ServerResponse } from "node:http";

const now = () => new Date().toISOString();

export interface FakeGateway {
  port: number;
  token: string;
  taskCreateCount(): number;
  lastAuthorizedTaskBody(): Record<string, unknown> | undefined;
  close(): Promise<void>;
}

export async function startFakeGateway(): Promise<FakeGateway> {
  const token = "local-intelligence-e2e-token";
  let healthCalls = 0;
  let sequence = 0;
  const conversations: Array<Record<string, unknown>> = [];
  const messages = new Map<string, Array<Record<string, unknown>>>();
  const jobs = new Map<string, { conversationId: string; content: string; response?: ServerResponse }>();
  const goals: Array<Record<string, unknown>> = [];
  const taskEvents = new Map<string, Array<Record<string, unknown>>>();
  let taskCreateAttempts = 0;
  let latestAuthorizedTaskBody: Record<string, unknown> | undefined;
  let settings: Record<string, unknown> = { default_model: "farm/current:qwen38-q2-16k", default_context: 16384, temperature: 0.2, notifications: false };

  const server: Server = createServer(async (request, response) => {
    response.setHeader("Content-Type", "application/json");
    if (request.headers.authorization !== `Bearer ${token}`) { response.statusCode = 401; response.end('{"detail":"unauthorized"}'); return; }
    const url = new URL(request.url ?? "/", "http://127.0.0.1");
    const body = await new Promise<Record<string, unknown>>((resolve) => {
      const chunks: Buffer[] = [];
      request.on("data", (chunk) => chunks.push(Buffer.from(chunk)));
      request.on("end", () => { try { resolve(chunks.length ? JSON.parse(Buffer.concat(chunks).toString("utf8")) : {}); } catch { resolve({}); } });
    });
    const json = (value: unknown, status = 200) => { response.statusCode = status; response.end(JSON.stringify(value)); };

    if (url.pathname === "/v1/goals") {
      if (request.method === "POST") {
        if (body.kind === "authorized_task") {
          taskCreateAttempts += 1; latestAuthorizedTaskBody = body;
          if (body.project_id !== "project-e2e" || ["root", "workspace", "execution_root"].some((key) => key in body)) {
            json({ detail: "Registered-project task authority required" }, 403); return;
          }
          const existing = goals.find((goal) => goal.kind === "authorized_task" && goal.request_key === body.request_key);
          if (existing) { json(existing); return; }
          const id = `task-${++sequence}`;
          const task = {
            id, objective: String(body.objective ?? "Authorized task"), kind: "authorized_task", request_key: body.request_key,
            phase: "executing", project: { id: "project-e2e", name: "E2E Widget Project" },
            route: "local", access_mode: "autonomous", route_reason: "Local route selected from the recorded capability snapshot.",
            progress: { current: 1, total: 3 }, artifacts: [{ sha256: "a".repeat(64), status: "verified" }],
            checks: [{ kind: "pytest", outcome: "PASS" }], created_at: now(), updated_at: now()
          };
          goals.unshift(task);
          taskEvents.set(id, [
            { id: 1, phase: "queued", message: "RAW_E2E_EVENT_SECRET=C:\\fixture\\private.log", created_at: now() },
            { id: 2, phase: "executing", message: "RAW_E2E_EVENT_SECRET=C:\\fixture\\private.log", created_at: now() }
          ]);
          json(task); return;
        }
        const goal = { id: `goal-${++sequence}`, ...body, state: "running", progress: { files_seen: 124, files_read: 118, directories: 12, bytes: 4096, skipped: 5, unreadable: 1 }, summary: "Inventory in progress. Content coverage is partial.", error: null, created_at: now(), updated_at: now() };
        goals.unshift(goal); json(goal); return;
      }
      json({ goals }); return;
    }
    if (url.pathname === "/v1/projects") { json({ data: [{ id: "project-e2e", name: "E2E Widget Project" }], current_id: "project-e2e" }); return; }
    if (url.pathname === "/v1/projects/current") { json({ id: "project-e2e", name: "E2E Widget Project" }); return; }
    const taskEventRoute = url.pathname.match(/^\/v1\/goals\/([^/]+)\/events$/);
    if (taskEventRoute && request.method === "GET") {
      const events = taskEvents.get(taskEventRoute[1]);
      if (!events) { json({ detail: "Missing task" }, 404); return; }
      json({ events }); return;
    }
    const goalAction = url.pathname.match(/^\/v1\/goals\/([^/]+)\/(pause|resume|cancel)$/);
    if (goalAction) {
      const goal = goals.find((item) => item.id === goalAction[1]);
      if (!goal) { json({ detail: "Missing goal" }, 404); return; }
      if (goal.kind === "authorized_task") {
        const phase = goalAction[2] === "pause" ? "paused" : goalAction[2] === "resume" ? "executing" : "cancel_requested";
        goal.phase = phase; goal.updated_at = now();
        const events = taskEvents.get(goalAction[1]) ?? [];
        events.push({ id: events.length + 1, phase, message: "RAW_E2E_EVENT_SECRET=C:\\fixture\\private.log", created_at: now() });
        taskEvents.set(goalAction[1], events);
      } else {
        goal.state = goalAction[2] === "pause" ? "paused" : goalAction[2] === "resume" ? "running" : "cancelled";
      }
      json(goal); return;
    }

    if (url.pathname === "/health") {
      healthCalls += 1;
      json({ ok: healthCalls > 1, loaded: healthCalls > 1 ? ["e2e-local"] : [],
        vram: { used_mib: 0, free_mib: 16300, util_pct: 0, total_mib: 16300 } }); return;
    }
    if (url.pathname === "/v1/desktop/catalog") {
      json({ data: [
        { number: 1, group: "primary", route: "farm/auto", display_name: "Auto - fastest qualified option", available: true, loaded: false, reason: null, recommended: false, manual_only: false, capabilities: ["completion"] },
        { number: 2, group: "primary", route: "farm/current:qwen36-q3-16k", display_name: "Best overall quality - Qwen 3.6 27B, 16K", available: true, loaded: true, reason: null, tags: ["e2e-local"], capabilities: ["completion", "read", "write"] },
        { number: 3, group: "primary", route: "farm/arm:arm25", display_name: "Fast test-and-fix - Qwen 3.5 4B runs tests after edits", available: true, loaded: false, reason: null, capabilities: ["completion", "test"] },
        { number: 4, group: "primary", route: "farm/arm:arm12", display_name: "Code and testing team - Polaris 4B + Qwen 3.5 4B + Coder 3B", available: true, loaded: false, reason: null, capabilities: ["completion", "test"] },
        { number: 5, group: "primary", route: "farm/arm:arm06", display_name: "Repository builder and reviewer - Polaris 4B + Qwen 3.5 4B", available: true, loaded: false, reason: null, capabilities: ["completion", "review"] },
        { number: 6, group: "experimental", route: "farm/current:qwen38-q2-16k", display_name: "Manual quality alternative - Qwen 3.8 27B, 16K", available: true, loaded: false, reason: "Manual only", recommended: true, manual_only: true },
        { number: 7, group: "experimental", route: "farm/experimental:qwen35_2x9b", display_name: "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4 (sequential, 32K each)", available: true, loaded: false, reason: "Manual only; fit-tested, not tournament-ranked", manual_only: true },
        { number: 8, group: "experimental", route: "farm/experimental:business_crew", display_name: "Work crew - 7B Coder manager, three 4B/3B coder/reviewer pairs", available: true, loaded: false, reason: "Manual only; work packages", manual_only: true },
        { number: 9, group: "experimental", route: "farm/experimental:qwen35_9b_q5", display_name: "Qwen 3.5 9B Q5 + Qwen 3.5 4B (concurrent, 8K each)", available: true, loaded: false, reason: "Manual only", manual_only: true },
        { number: 10, group: "experimental", route: "farm/experimental:coder14_4b", display_name: "Qwen 2.5 Coder 14B Q4 + Qwen 3.5 4B (sequential)", available: true, loaded: false, reason: "Manual only", manual_only: true },
        { number: 11, group: "experimental", route: "farm/experimental:qwen3_14b_q5", display_name: "Qwen 3 14B Q5 + Qwen 3.5 4B (sequential, 8K each)", available: true, loaded: false, reason: "Manual only", manual_only: true },
        { number: 12, group: "experimental", route: "farm/experimental:qwen35_dual9b", display_name: "Dual 9B - Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4 (concurrent, 8K each)", available: true, loaded: false, reason: "Manual only; concurrent", manual_only: true },
        { number: 101, group: "operating_mode", route: "farm/maintenance", display_name: "Maintenance mode", available: true, loaded: false, reason: "Operator mode", manual_only: true },
        { number: 102, group: "operating_mode", route: "farm/safe-review", display_name: "Safe review mode", available: true, loaded: false, reason: "Operator mode", manual_only: true },
        { number: 103, group: "operating_mode", route: "farm/offline-review", display_name: "Offline review mode", available: true, loaded: false, reason: "Operator mode", manual_only: true }
      ] }); return;
    }
    if (url.pathname === "/v1/desktop/status") { json({ selection: { route: settings.default_model }, managed: { kind: "missing" }, residency: ["e2e-local"], tournament: { running: false }, project: { id: "project-e2e", name: "E2E project" }, discovery: { status: "incomplete", truth: "PARTIAL", mode: "manifest_then_live", bounds: { retrieval_count: 2, complete: false } } }); return; }
    if (url.pathname.startsWith("/v1/desktop/operator/")) {
      const route = typeof body.route === "string" ? body.route : "farm/auto";
      const status = url.pathname.endsWith("unload-selected") || url.pathname.endsWith("unload-all") ? "unloaded" : route === "farm/auto" ? "deferred" : "loaded";
      json({ status, route, display_name: "E2E lifecycle", tags: [], attempted: [], cleanup_failed: [], error: null }); return;
    }
    if (url.pathname === "/v1/settings") {
      if (request.method === "PATCH") settings = { ...settings, ...body };
      json(settings); return;
    }
    if (url.pathname === "/v1/conversations" && request.method === "GET") { json({ data: conversations }); return; }
    if (url.pathname === "/v1/conversations" && request.method === "POST") {
      const id = `conversation-${++sequence}`;
      const conversation = { id, title: String(body.title ?? "New conversation"), created_at: now(), updated_at: now(), pinned: false, archived_at: null, active_branch_id: null };
      conversations.unshift(conversation); messages.set(id, []); json({ conversation }); return;
    }
    const resume = url.pathname.match(/^\/v1\/conversations\/([A-Za-z0-9-]+)\/resume$/);
    if (resume && request.method === "POST") {
      const conversation = conversations.find((item) => item.id === resume[1]);
      json({ conversation, messages: messages.get(resume[1]) ?? [] }); return;
    }
    if (url.pathname === "/v1/generations" && request.method === "POST") {
      const id = `job-${++sequence}`;
      const conversationId = String(body.conversation_id);
      const incoming = body.messages as Array<{ content?: unknown }>;
      jobs.set(id, { conversationId, content: String(incoming?.[0]?.content ?? "") });
      json({ id, state: "queued" }); return;
    }
    const events = url.pathname.match(/^\/v1\/generations\/(job-[0-9]+)\/events$/);
    if (events && request.method === "GET") {
      const job = jobs.get(events[1]);
      if (!job) { json({ detail: "missing" }, 404); return; }
      response.statusCode = 200; response.setHeader("Content-Type", "text/event-stream"); response.setHeader("Cache-Control", "no-cache");
      const send = (seq: number, type: string, data: Record<string, unknown>) => response.write(`event: ${type}\ndata: ${JSON.stringify({ seq, type, data })}\n\n`);
      send(1, "meta", { arm: "farm/arm:arm25", route: { selected_route: "farm/arm:arm25", selected_name: "Fast test-and-fix - Qwen 4B runs tests after edits" } }); send(2, "status", { state: "running" });
      send(3, "route_change", { from: "farm/arm:arm25", to: "farm/arm:arm06", failure_kind: "timeout", route: { selected_route: "farm/arm:arm06", selected_name: "Repository builder and reviewer - two 4B agents" } });
      send(4, "delta", { content: job.content.includes("cancel") ? "Partial " : "Private local response" });
      if (job.content.includes("cancel")) { job.response = response; return; }
      const journal = messages.get(job.conversationId) ?? [];
      journal.push({ id: journal.length + 1, role: "user", content: job.content, model: null, created_at: now() },
        { id: journal.length + 2, role: "assistant", content: "Private local response", model: "e2e-local", created_at: now(), sources: [{ label: "Local fixture", kind: "attachment", id: "fixture" }] });
      messages.set(job.conversationId, journal);
      send(5, "sources", { sources: [{ label: "Local fixture", kind: "attachment", id: "fixture", path: "E:\\must-not-cross.txt" }] });
      send(6, "usage", { total_tokens: 12 }); send(7, "done", { state: "completed" }); response.end(); return;
    }
    const cancel = url.pathname.match(/^\/v1\/generations\/(job-[0-9]+)\/cancel$/);
    if (cancel && request.method === "POST") {
      const job = jobs.get(cancel[1]);
      if (job?.response) { job.response.write(`event: done\ndata: ${JSON.stringify({ seq: 4, type: "done", data: { state: "cancelled" } })}\n\n`); job.response.end(); }
      json({ id: cancel[1], state: "cancelled" }); return;
    }
    if (url.pathname.includes("/attachments") && request.method === "POST") {
      json({ attachment: { id: "attachment-e2e", original_name: body.name, mime_type: body.mime_type,
        size_bytes: 3, kind: "text", extraction_status: "extracted", relative_path: "blobs/private" } }); return;
    }
    if (url.pathname === "/v1/attachments/attachment-e2e" && request.method === "DELETE") { json({ deleted: "attachment-e2e" }); return; }
    json({ detail: "not found" }, 404);
  });

  await new Promise<void>((resolve, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", () => resolve()); });
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("Fake gateway did not bind TCP");
  return {
    port: address.port, token, taskCreateCount: () => taskCreateAttempts,
    lastAuthorizedTaskBody: () => latestAuthorizedTaskBody,
    close: () => new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()))
  };
}
