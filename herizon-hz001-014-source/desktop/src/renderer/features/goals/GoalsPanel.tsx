import { useEffect, useRef, useState } from "react";
import type { AuthorizedTaskRecord, GoalRecord, RegisteredProject, TaskActionSummary, TaskArtifact, TaskCheck, TaskEvent, TaskTemplate, WorkRecord } from "../../../shared/contracts";
import "./goals.css";
import FileCoverage from "./FileCoverage";
import FileTransactionPanel from "./FileTransactionPanel";
import type { WorkIntent } from "./workIntent";

type WorkKind = "scan" | "goal" | "authorized_task";
type Timeline = { events: TaskEvent[]; state: "available" | "unavailable" | "stale" };
const TASK_PHASES = new Set(["queued", "preparing", "routed", "executing", "operator_required", "verifying", "paused", "cancel_requested", "completed", "partial", "failed", "cancelled"]);
const ACTIVE_TASK_PHASES = new Set(["queued", "preparing", "routed", "executing", "verifying"]);
const ARTIFACT_STATUS_LABELS: Record<string, string> = {
  verified: "Verified",
  missing: "Missing",
  changed: "Changed after work",
  unsafe_link: "Unsafe link",
  invalid_path: "Invalid project path",
  not_regular: "Not a regular file",
  unreadable: "Unreadable",
  NOT_CHECKED: "NOT_CHECKED"
};
const CHECK_KINDS = new Set(["pytest"]);
const CHECK_OUTCOMES = new Set(["PASS", "FAIL", "INCOMPLETE", "TIMEOUT", "NOT_CHECKED"]);
const ACTION_STATES = new Set(["prepared", "executing", "already_present", "observed", "failed", "uncertain", "cancelled"]);
const ROUTE_REASONS = new Set([
  "Qwen requires an operator-mediated interactive session.",
  "Gemini requires an operator-mediated interactive session.",
  "Local route selected; subscription providers are not autonomous.",
  "Local route selected from the recorded capability snapshot.",
  "Local route is currently unavailable.",
  "Local route capability status is unavailable.",
  "Local route lacks a required task capability.",
  "Factory route requires explicit Factory capability.",
  "Factory route is not configured.",
  "Route outcome details are retained locally."
]);
const ROUTE_REASON_FALLBACK = "Route outcome details are retained locally.";
const EVENT_MESSAGES: Record<string, string> = {
  queued: "Task queued.",
  preparing: "Preparing authorized task.",
  routed: "Task route selected.",
  executing: "Authorized task is running.",
  operator_required: "Operator action is required.",
  verifying: "Checking task evidence.",
  paused: "Task is paused.",
  cancel_requested: "Task cancellation is in progress.",
  completed: "Task completed.",
  partial: "Task has partial results.",
  failed: "Task could not complete.",
  cancelled: "Task was cancelled.",
  NOT_CHECKED: "Task state updated; technical details retained locally."
};
const legacyStateName = (state: string) => state.charAt(0).toUpperCase() + state.slice(1);
const summaryText = (summary: GoalRecord["summary"]) => typeof summary === "string" ? summary : JSON.stringify(summary, null, 2);
const text = (value: unknown, fallback: string) => typeof value === "string" && value.trim() ? value : fallback;
const taskPhaseName = (phase: string) => phase === "cancel_requested" ? "Draining cancellation" : phase === "operator_required" ? "Operator action required" : phase === "NOT_CHECKED" ? "Not checked" : legacyStateName(phase.replace(/_/g, " "));
const friendlyRoute = (route: string) => ({ qwen: "Qwen", gemini: "Gemini", local: "Local Intelligence", factory: "Factory", auto: "Automatic route" }[route] ?? "Route not checked");
const friendlyAccess = (mode: string) => ({ autonomous: "Local execution", operator_required: "Operator action required", unavailable: "Unavailable", NOT_CHECKED: "Not checked" }[mode] ?? "Not checked");
const newTaskRequestKey = () => `desktop-task-${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`}`;
const taskReason = (task: AuthorizedTaskRecord) => task.route_reason;
const taskResult = (task: AuthorizedTaskRecord) => ({
  completed: "Result: Completed — durable verification passed",
  partial: "Result: Partial — durable evidence retained",
  failed: "Result: Failed — durable verification did not pass",
  cancelled: "Result: Cancelled — partial evidence may be retained",
  cancel_requested: "Result: Cancellation is still draining",
  operator_required: "Result: Awaiting required operator action",
  paused: "Result: Paused — work can be resumed",
  queued: "Result: In progress — task is queued",
  preparing: "Result: In progress — task is preparing",
  routed: "Result: In progress — task route is ready",
  executing: "Result: In progress — task is executing",
  verifying: "Result: In progress — durable evidence is being verified"
}[task.phase] ?? "Result: Not checked");

const actionStateText = (action: TaskActionSummary) => ({
  prepared: "Preparing registered document action",
  executing: "Opening and checking the document window",
  already_present: action.verification === "PASS" ? "Exact document window already open — verified" : "Existing window not verified",
  observed: action.verification === "PASS" ? "Exact document window opened — verified" : "Opened state not verified",
  failed: "Document did not open",
  uncertain: "Windows may have opened the document — exact window not verified",
  cancelled: "Document action cancelled before launch",
  NOT_CHECKED: "Document action state not checked"
}[action.state]);

function normalizeTask(value: unknown, index: number): AuthorizedTaskRecord | null {
  if (!value || typeof value !== "object" || (value as { kind?: unknown }).kind !== "authorized_task") return null;
  const raw = value as Record<string, unknown>;
  const projectRaw = raw.project && typeof raw.project === "object" ? raw.project as Record<string, unknown> : {};
  const artifacts: TaskArtifact[] = Array.isArray(raw.artifacts) ? raw.artifacts.flatMap((artifact) => {
    if (!artifact || typeof artifact !== "object") return [];
    const item = artifact as Record<string, unknown>;
    const status = typeof item.status === "string" ? ARTIFACT_STATUS_LABELS[item.status] ?? "NOT_CHECKED" : "NOT_CHECKED";
    return [{ sha256: typeof item.sha256 === "string" && /^[0-9a-f]{64}$/i.test(item.sha256) ? item.sha256.toLowerCase() : "NOT_CHECKED", status }];
  }) : [];
  const checks: TaskCheck[] = Array.isArray(raw.checks) ? raw.checks.flatMap((check) => {
    if (!check || typeof check !== "object") return [];
    const item = check as Record<string, unknown>;
    const kind = typeof item.kind === "string" && CHECK_KINDS.has(item.kind) ? item.kind : "NOT_CHECKED";
    const outcome = typeof item.outcome === "string" && CHECK_OUTCOMES.has(item.outcome.toUpperCase()) ? item.outcome.toUpperCase() : "NOT_CHECKED";
    return [{ kind, outcome }];
  }) : [];
  const actions: TaskActionSummary[] = Array.isArray(raw.actions) ? raw.actions.flatMap((action) => {
    if (!action || typeof action !== "object") return [];
    const item = action as Record<string, unknown>;
    const request = item.request && typeof item.request === "object" ? item.request as Record<string, unknown> : {};
    const target = request.target && typeof request.target === "object" ? request.target as Record<string, unknown> : {};
    const receipt = item.receipt && typeof item.receipt === "object" ? item.receipt as Record<string, unknown> : {};
    const state = typeof item.state === "string" && ACTION_STATES.has(item.state) ? item.state as TaskActionSummary["state"] : "NOT_CHECKED";
    const verification = typeof receipt.verification === "string" && ["PASS", "FAIL", "UNCERTAIN"].includes(receipt.verification)
      ? receipt.verification as TaskActionSummary["verification"] : "NOT_CHECKED";
    return [{
      action_id: text(item.action_id, `action-not-checked-${index}`),
      state,
      document_ref: text(target.document_ref, "Selected document"),
      app_id: text(target.app_id, "Registered application"),
      verification
    }];
  }) : [];
  const rawPhase = text(raw.phase, "NOT_CHECKED");
  return {
    id: text(raw.id, `task-not-checked-${index}`), objective: text(raw.objective, "Authorized task"), kind: "authorized_task",
    phase: TASK_PHASES.has(rawPhase) ? rawPhase : "NOT_CHECKED",
    project: { id: text(projectRaw.id, "NOT_CHECKED"), name: text(projectRaw.name, "Registered project") },
    route: text(raw.route, "NOT_CHECKED"), access_mode: text(raw.access_mode, "NOT_CHECKED"), route_reason: typeof raw.route_reason === "string" && ROUTE_REASONS.has(raw.route_reason) ? raw.route_reason : ROUTE_REASON_FALLBACK,
    progress: raw.progress && typeof raw.progress === "object" ? raw.progress as Record<string, unknown> : undefined,
    artifacts, checks, actions,
    expected_artifacts: Array.isArray(raw.expected_artifacts) ? raw.expected_artifacts.flatMap((item) => typeof item === "string" && item.trim() ? [item] : []) : [],
    created_at: typeof raw.created_at === "number" || typeof raw.created_at === "string" ? raw.created_at : 0,
    updated_at: typeof raw.updated_at === "number" || typeof raw.updated_at === "string" ? raw.updated_at : 0
  };
}

function normalizeWork(value: unknown, index: number): WorkRecord | null {
  const task = normalizeTask(value, index);
  if (task) return task;
  if (!value || typeof value !== "object" || (value as { kind?: unknown }).kind === "authorized_task") return null;
  return value as GoalRecord;
}

function normalizeEvents(value: unknown): { events: TaskEvent[]; valid: boolean } {
  if (!Array.isArray(value)) return { events: [], valid: false };
  const events = value.flatMap((event) => {
    if (!event || typeof event !== "object") return [];
    const raw = event as Record<string, unknown>;
    if (typeof raw.id !== "number" || !Number.isFinite(raw.id) || typeof raw.phase !== "string" || typeof raw.message !== "string" || (typeof raw.created_at !== "number" && typeof raw.created_at !== "string")) return [];
    const phase = TASK_PHASES.has(raw.phase) ? raw.phase : "NOT_CHECKED";
    return [{ id: raw.id, phase, message: EVENT_MESSAGES[phase] ?? "Task state updated; technical details retained locally.", created_at: raw.created_at }];
  }).sort((left, right) => left.id - right.id);
  return { events, valid: events.length === value.length };
}

export default function GoalsPanel({ projectRoot, conversationId, onClose, initial }: { projectRoot?: string; conversationId?: string; onClose(): void; initial?: WorkIntent }) {
  const [goals, setGoals] = useState<WorkRecord[]>([]);
  const [timeline, setTimeline] = useState<Record<string, Timeline>>({});
  const [objective, setObjective] = useState(initial?.objective ?? "");
  const [root, setRoot] = useState(initial?.root ?? projectRoot ?? "");
  const [selectedProjectRoot, setSelectedProjectRoot] = useState(projectRoot);
  const [projects, setProjects] = useState<RegisteredProject[]>([]);
  const [projectId, setProjectId] = useState("");
  const rootEdited = useRef(Boolean(initial?.root || initial?.requireScope));
  const [kind, setKind] = useState<WorkKind>(initial?.kind ?? "scan");
  const [template, setTemplate] = useState<TaskTemplate>("python_edit_and_test");
  const [artifactText, setArtifactText] = useState("");
  const [pytestTarget, setPytestTarget] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const revision = useRef(0);
  const mounted = useRef(true);
  const creating = useRef(false);
  const actionInFlight = useRef<string | null>(null);
  const taskRequestKey = useRef<string | null>(null);
  const selectedProject = projects.find((project) => project.id === projectId) ?? null;

  useEffect(() => {
    if (projectRoot || !window.localIntelligence.goals.currentProjectRoot) return;
    let current = true;
    void window.localIntelligence.goals.currentProjectRoot().then((value) => {
      if (!current || !value) return;
      setSelectedProjectRoot(value);
      if (!rootEdited.current) setRoot(value);
    }).catch(() => undefined);
    return () => { current = false; };
  }, [projectRoot]);
  useEffect(() => {
    const listProjects = window.localIntelligence.goals.projects;
    if (!listProjects) return;
    let current = true;
    void listProjects().then((result) => {
      if (!current || !Array.isArray(result.projects)) return;
      const safe = result.projects.flatMap((project) => typeof project?.id === "string" && typeof project.name === "string" ? [project] : []);
      setProjects(safe);
      if (typeof result.current_id === "string" && safe.some((project) => project.id === result.current_id)) setProjectId(result.current_id);
    }).catch(() => { if (current) setProjects([]); });
    return () => { current = false; };
  }, []);
  useEffect(() => {
    mounted.current = true;
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      const epoch = revision.current;
      try {
        const result = await window.localIntelligence.goals.list();
        const records = (Array.isArray(result?.goals) ? result.goals : []).flatMap((value, index) => {
          const record = normalizeWork(value, index);
          return record ? [record] : [];
        });
        const readEvents = window.localIntelligence.goals.events;
        const rows = await Promise.all(records.filter((record): record is AuthorizedTaskRecord => record.kind === "authorized_task").map(async (task) => {
          if (!readEvents) return [task.id, null] as const;
          try {
            const normalized = normalizeEvents((await readEvents(task.id)).events);
            return [task.id, { events: normalized.events, state: normalized.valid ? "available" as const : "unavailable" as const }] as const;
          } catch { return [task.id, null] as const; }
        }));
        if (mounted.current && epoch === revision.current) {
          setGoals(records);
          setTimeline((current) => {
            const next = { ...current };
            for (const [id, item] of rows) next[id] = item ?? { events: current[id]?.events ?? [], state: current[id]?.events.length ? "stale" : "unavailable" };
            return next;
          });
          setError("");
        }
      } catch (cause) {
        const message = cause instanceof Error ? cause.message : "Goals could not be refreshed. Existing work has not been cancelled.";
        if (mounted.current && epoch === revision.current) setError(/fetch failed|failed to fetch|ECONNREFUSED|ECONNRESET/i.test(message) ? "Cannot reach the local gateway. Displayed progress may be out of date. We will retry automatically; this connection error does not cancel your saved work." : message);
      } finally { if (mounted.current) { setLoading(false); timer = setTimeout(() => void refresh(), 1500); } }
    };
    void refresh();
    return () => { mounted.current = false; clearTimeout(timer); };
  }, []);
  const update = (record: WorkRecord) => setGoals((current) => [record, ...current.filter((goal) => goal.id !== record.id)]);
  const act = async (id: string, action: "pause" | "resume" | "cancel") => {
    if (actionInFlight.current) return;
    actionInFlight.current = `${id}:${action}`;
    const epoch = ++revision.current;
    setBusy(id); setError("");
    try { const record = await window.localIntelligence.goals[action](id); if (mounted.current && epoch === revision.current) update(normalizeWork(record, 0) ?? record); }
    catch (cause) { if (mounted.current && epoch === revision.current) setError(cause instanceof Error ? cause.message : `Unable to ${action} this goal`); }
    finally { if (mounted.current && epoch === revision.current) setBusy(null); actionInFlight.current = null; }
  };
  const importContribution = async (id: string, reported_artifacts: Record<string, string>) => {
    if (actionInFlight.current) return;
    actionInFlight.current = `${id}:import`;
    const epoch = ++revision.current;
    setBusy(id); setError("");
    try {
      const record = await window.localIntelligence.goals.importContribution({ id, reported_artifacts });
      if (mounted.current && epoch === revision.current) update(normalizeWork(record, 0) ?? record);
    } catch (cause) {
      if (mounted.current && epoch === revision.current) setError(cause instanceof Error ? cause.message : "Unable to import this contribution");
    } finally {
      if (mounted.current && epoch === revision.current) setBusy(null);
      actionInFlight.current = null;
    }
  };
  const create = async () => {
    if (creating.current) return;
    creating.current = true;
    const epoch = ++revision.current;
    setBusy("new"); setError("");
    try {
      if (kind === "authorized_task") {
        if (!selectedProject) throw new Error("Choose a registered project before starting an authorized task");
        const requestKey = taskRequestKey.current ?? newTaskRequestKey();
        taskRequestKey.current = requestKey;
        const expected_artifacts = artifactText.split(/[\n,]/).filter((value) => value !== "");
        const record = await window.localIntelligence.goals.create({ objective: objective.trim(), kind, project_id: selectedProject.id, request_key: requestKey, template, expected_artifacts, pytest_target: pytestTarget });
        if (mounted.current && epoch === revision.current) { update(normalizeWork(record, 0) ?? record); setObjective(""); taskRequestKey.current = null; }
      } else {
        const record = await window.localIntelligence.goals.create({ objective: objective.trim(), root: root.trim(), kind });
        if (mounted.current && epoch === revision.current) { update(record); setObjective(""); }
      }
    } catch (cause) { if (mounted.current && epoch === revision.current) setError(cause instanceof Error ? cause.message : "Unable to start this goal"); }
    finally { if (mounted.current && epoch === revision.current) setBusy(null); creating.current = false; }
  };
  const taskMode = kind === "authorized_task";
  const canStart = Boolean(objective.trim()) && !busy && (taskMode ? Boolean(selectedProject && artifactText.trim() && pytestTarget.trim()) : Boolean(root.trim()));
  return <section className="goals-panel" aria-label="Goals and scans">
    <header className="goals-heading"><div><h2>Goals and scans</h2><p>Durable work, with an explicit scope and a visible record.</p></div><button type="button" onClick={onClose}>Back to chat</button></header>
    <form className="goal-form" onSubmit={(event) => { event.preventDefault(); void create(); }}>
      <label>Goal<textarea aria-label="Goal" value={objective} onChange={(event) => setObjective(event.target.value)} placeholder="What should this work accomplish?" maxLength={16000} /></label>
      <div className="goal-form-actions"><label>Work type<select aria-label="Work type" value={kind} onChange={(event) => setKind(event.target.value as WorkKind)}><option value="scan">Read-only scan</option><option value="goal">Project goal</option><option value="authorized_task">Authorized project task</option></select></label><button type="submit" disabled={!canStart}>{busy === "new" ? "Starting…" : taskMode ? "Start task" : "Start goal"}</button></div>
      {taskMode ? <div className="task-project"><label>Registered project<select aria-label="Registered project" value={projectId} onChange={(event) => setProjectId(event.target.value)}><option value="">Choose a registered project</option>{projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}</select></label><label>Task template<select aria-label="Task template" value={template} onChange={(event) => setTemplate(event.target.value as TaskTemplate)}><option value="python_edit_and_test">Checked project code change and test</option></select></label><label>Expected artifacts<textarea aria-label="Expected artifacts" value={artifactText} onChange={(event) => setArtifactText(event.target.value)} placeholder="One project-relative artifact per line" maxLength={2048} /></label><label>Pytest target<input aria-label="Pytest target" value={pytestTarget} onChange={(event) => setPytestTarget(event.target.value)} placeholder="tests/test_widget.py" maxLength={240} /></label>{projects.length === 0 ? <p role="status">No registered projects are available. Add or register a project before starting a task.</p> : !selectedProject ? <p role="status">Choose a registered project before starting a task.</p> : <p role="status">Selected project: <strong>{selectedProject.name}</strong></p>}</div> : <><div className="goal-scope"><label>Project or drive path<input value={root} onChange={(event) => { rootEdited.current = true; setRoot(event.target.value); }} placeholder="Select a folder or enter an absolute path" /></label><button type="button" onClick={() => void window.localIntelligence.goals.pickRoot().then((value) => { if (value) setRoot(value); }).catch(() => setError("Unable to open the folder picker"))}>Browse</button>{selectedProjectRoot && <button type="button" onClick={() => { rootEdited.current = true; setRoot(selectedProjectRoot); }}>Use project</button>}</div><p className="goal-scope-note">Only the selected scope is included. Inventory and content coverage are reported separately; skipped or unreadable files are never counted as reviewed.</p></>}
    </form>
    <FileTransactionPanel conversationId={conversationId} taskIds={goals.flatMap((goal) => goal.kind === "authorized_task" ? [goal.id] : [])} />
    {error && <p role="alert" className="goal-error">{error}</p>}
    {loading ? <p role="status">Loading saved goals…</p> : goals.length === 0 ? <div className="goals-empty"><h3>No goals yet</h3><p>Start with a project folder or explicitly selected drive.</p></div> : <div className="goal-list">{goals.map((goal) => goal.kind === "authorized_task" ? <TaskCard key={goal.id} task={goal} timeline={timeline[goal.id] ?? { events: [], state: "unavailable" }} busy={busy} onAction={act} onImport={importContribution} /> : <LegacyCard key={goal.id} goal={goal} busy={busy} onAction={act} />)}</div>}
  </section>;
}

function LegacyCard({ goal, busy, onAction }: { goal: GoalRecord; busy: string | null; onAction(id: string, action: "pause" | "resume" | "cancel"): void }) {
  return <article className="goal-record"><header><h3>{goal.objective}</h3><span className={`goal-state goal-${goal.state}`}>{legacyStateName(goal.state)}</span></header><p className="goal-root">{goal.root}</p><div className="goal-progress" aria-label="Scan coverage"><span>{goal.progress.files_seen.toLocaleString()} files found</span><span>{goal.progress.files_read.toLocaleString()} files read</span><span>{goal.progress.skipped.toLocaleString()} skipped</span><span>{goal.progress.unreadable.toLocaleString()} unreadable</span></div>{goal.summary && <details><summary>Result and coverage</summary><pre>{summaryText(goal.summary)}</pre></details>}<FileCoverage goalId={goal.id} />{goal.error && <p role="alert" className="goal-error">{goal.error}</p>}<footer>{["queued", "running"].includes(goal.state) && <button disabled={busy !== null} onClick={() => onAction(goal.id, "pause")}>Pause</button>}{goal.state === "paused" && <button disabled={busy !== null} onClick={() => onAction(goal.id, "resume")}>Resume</button>}{["queued", "running", "paused"].includes(goal.state) && <button disabled={busy !== null} onClick={() => onAction(goal.id, "cancel")}>Cancel</button>}</footer></article>;
}

function TaskCard({ task, timeline, busy, onAction, onImport }: { task: AuthorizedTaskRecord; timeline: Timeline; busy: string | null; onAction(id: string, action: "pause" | "resume" | "cancel"): void; onImport(id: string, reported: Record<string, string>): void }) {
  const phase = task.phase;
  const draining = phase === "cancel_requested";
  const active = ACTIVE_TASK_PHASES.has(phase);
  const evidence = `${task.artifacts.length} artifact${task.artifacts.length === 1 ? "" : "s"} · ${task.checks.length} check${task.checks.length === 1 ? "" : "s"}`;
  const [digestText, setDigestText] = useState("");
  const importDeclared = () => {
    const reported: Record<string, string> = {};
    for (const line of digestText.split("\n")) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      const [path, digest] = trimmed.split(/\s*=\s*|\s+/);
      if (!path || !digest) continue;
      reported[path] = digest;
    }
    onImport(task.id, reported);
  };
  return <article className="goal-record task-record"><header><h3>{task.objective}</h3><span className={`goal-state goal-${phase}`}>{taskPhaseName(phase)}</span></header><p className="task-project-label">Project: {task.project.name}</p><div className="task-routing"><span>Route: {friendlyRoute(task.route)}</span><span>Access: {friendlyAccess(task.access_mode)}</span></div><p className="task-reason">Why: {taskReason(task)}</p><p className="task-result">{taskResult(task)}</p>{task.actions?.map((action) => <div className="task-action" key={action.action_id} data-action-state={action.state}><strong>{action.document_ref}</strong><span>{actionStateText(action)}</span></div>)}{phase === "operator_required" && <div className="operator-import"><p className="operator-required">Operator action required. After the interactive client finishes, import declared artifacts as path and SHA-256.</p><label>Contribution hashes<textarea aria-label="Contribution hashes" value={digestText} onChange={(event) => setDigestText(event.target.value)} placeholder="calculator.py aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" maxLength={4096} /></label><button type="button" disabled={busy !== null || !digestText.trim()} onClick={importDeclared}>Import contribution</button></div>}{draining && <p className="task-draining" role="status">Cancellation is draining. Results are not completed until the durable task state confirms it.</p>}<ol className="task-timeline" aria-label="Task timeline">{timeline.events.map((event) => <li key={event.id}><strong>{taskPhaseName(event.phase)}</strong><span>{event.message}</span></li>)}</ol>{timeline.state !== "available" && <p className="timeline-status" role="status">{timeline.state === "stale" ? "Timeline may be stale; durable events could not be refreshed." : "Timeline unavailable; durable events could not be read."}</p>}<details><summary>Evidence details</summary><div className="task-evidence"><p>Evidence recorded: {evidence}</p>{task.artifacts.map((artifact, index) => <p key={`${artifact.sha256}-${index}`}>Artifact hash: {artifact.sha256} · {artifact.status}</p>)}{task.checks.map((check, index) => <p key={`${check.kind}-${index}`}>Check: {check.kind} · {check.outcome}</p>)}{task.artifacts.length === 0 && task.checks.length === 0 && <p>No durable evidence has been recorded yet.</p>}</div></details><footer>{active && <button disabled={busy !== null || draining} onClick={() => onAction(task.id, "pause")}>Pause</button>}{phase === "paused" && <button disabled={busy !== null || draining} onClick={() => onAction(task.id, "resume")}>Resume</button>}{(active || phase === "paused" || phase === "operator_required") && <button disabled={busy !== null || draining} onClick={() => onAction(task.id, "cancel")}>Cancel</button>}</footer></article>;
}
