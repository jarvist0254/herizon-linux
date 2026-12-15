/** Local Presence state machine and display restore helpers (private desktop client). */

export const PRESENCE_STATES = [
  "starting",
  "idle",
  "listening",
  "transcribing",
  "reasoning",
  "speaking",
  "muted",
  "offline",
  "waiting_for_decision",
  "model_loading",
  "resource_limited",
  "reconnecting",
  "interrupted",
  "failed"
] as const;

export type PresenceState = (typeof PRESENCE_STATES)[number];

export const PRESENCE_STATE_LABELS: Record<PresenceState, string> = {
  starting: "Starting",
  idle: "Idle",
  listening: "Listening",
  transcribing: "Transcribing",
  reasoning: "Reasoning",
  speaking: "Speaking",
  muted: "Muted",
  offline: "Offline",
  waiting_for_decision: "Waiting for decision",
  model_loading: "Model loading",
  resource_limited: "Resource limited",
  reconnecting: "Reconnecting",
  interrupted: "Interrupted",
  failed: "Failed"
};

export type PresenceEmbodiment = "bust" | "luminous-core";

export interface PresenceTask {
  id: string;
  objective: string;
  status: "queued" | "running" | "paused" | "completed" | "cancelled" | "failed";
}

export interface DisplayBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface PresenceDisplayInfo {
  id: number;
  label: string;
  bounds: DisplayBounds;
  scaleFactor: number;
  internal?: boolean;
  primary?: boolean;
}

export interface SavedDisplayPreference {
  id: number;
  label?: string;
  bounds: DisplayBounds;
  scaleFactor: number;
}

export interface DisplayRestoreResult {
  display: PresenceDisplayInfo | null;
  restored: boolean;
  reason: "restored" | "missing" | "none-saved" | "empty-inventory";
}

export interface PresenceRuntime {
  state: PresenceState;
  embodiment: PresenceEmbodiment;
  tasks: PresenceTask[];
  muted: boolean;
  online: boolean;
  audioEnvelope: number;
  subtitle: string;
  selectedDisplayId: number | null;
}

export const DEFAULT_PRESENCE_RUNTIME: PresenceRuntime = {
  state: "starting",
  embodiment: "bust",
  tasks: [],
  muted: false,
  online: true,
  audioEnvelope: 0,
  subtitle: "",
  selectedDisplayId: null
};

export function presenceStateLabel(state: PresenceState): string {
  return PRESENCE_STATE_LABELS[state] ?? "Unknown";
}

export function isPresenceState(value: unknown): value is PresenceState {
  return typeof value === "string" && (PRESENCE_STATES as readonly string[]).includes(value);
}

/** Reduced-load mode: luminous core instead of the stylized bust silhouette. */
export function resolveEmbodiment(
  preferred: PresenceEmbodiment,
  state: PresenceState,
  forceReducedLoad = false
): PresenceEmbodiment {
  if (forceReducedLoad || state === "resource_limited") return "luminous-core";
  return preferred;
}

/**
 * Barge-in interrupts speech/listening feedback without cancelling durable work.
 * Task queue is preserved; only presence presentation state changes.
 */
export function applyBargeIn(runtime: PresenceRuntime): PresenceRuntime {
  const nextState: PresenceState =
    runtime.state === "speaking" || runtime.state === "reasoning" || runtime.state === "transcribing"
      ? "interrupted"
      : runtime.state === "listening"
        ? "listening"
        : runtime.muted
          ? "muted"
          : "listening";
  return {
    ...runtime,
    state: nextState,
    audioEnvelope: 0,
    tasks: runtime.tasks.map((task) => ({ ...task }))
  };
}

export function tasksUnchangedByBargeIn(
  before: PresenceTask[],
  after: PresenceTask[]
): boolean {
  if (before.length !== after.length) return false;
  return before.every((task, index) => {
    const other = after[index];
    return other
      && task.id === other.id
      && task.objective === other.objective
      && task.status === other.status;
  });
}

/** Prefer matching device id; never invent a missing display or rearrange OS layout. */
export function resolveDisplayRestore(
  saved: SavedDisplayPreference | null | undefined,
  available: PresenceDisplayInfo[]
): DisplayRestoreResult {
  if (!Array.isArray(available) || available.length === 0) {
    return { display: null, restored: false, reason: "empty-inventory" };
  }
  if (!saved || typeof saved.id !== "number" || !Number.isFinite(saved.id)) {
    return { display: null, restored: false, reason: "none-saved" };
  }
  const match = available.find((display) => display.id === saved.id);
  if (!match) {
    return { display: null, restored: false, reason: "missing" };
  }
  return { display: match, restored: true, reason: "restored" };
}

export function transitionPresence(
  runtime: PresenceRuntime,
  next: PresenceState,
  patch: Partial<Omit<PresenceRuntime, "state" | "tasks">> = {}
): PresenceRuntime {
  if (!isPresenceState(next)) return runtime;
  const preferred = patch.embodiment ?? runtime.embodiment;
  const embodiment = resolveEmbodiment(
    preferred === "luminous-core" ? "luminous-core" : "bust",
    next,
    next === "resource_limited" || preferred === "luminous-core" && runtime.state === "resource_limited"
  );
  return {
    ...runtime,
    ...patch,
    state: next,
    embodiment: next === "resource_limited" ? "luminous-core" : (patch.embodiment ?? (
      runtime.embodiment === "luminous-core" && next !== "idle" ? runtime.embodiment : embodiment
    )),
    tasks: runtime.tasks
  };
}

/** Speaking envelope 0..1 for viseme-approximate mouth motion (not phoneme-accurate). */
export function speakingEnvelope(tMs: number, intensity = 0.7): number {
  const wave = 0.5 + 0.5 * Math.sin(tMs / 90) * Math.cos(tMs / 140);
  return Math.max(0, Math.min(1, wave * intensity));
}

export function idleBreathScale(tMs: number): number {
  return 1 + 0.018 * Math.sin(tMs / 1600);
}
