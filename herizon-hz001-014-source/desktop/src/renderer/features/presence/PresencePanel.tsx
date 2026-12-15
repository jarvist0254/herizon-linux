import { useCallback, useEffect, useMemo, useState } from "react";
import TeamStage from "./TeamStage";
import CrewBoard from "./CrewBoard";
import DialogueStage, { type DialogueTurn } from "./DialogueStage";
import DisplayPicker from "./DisplayPicker";
import { isBusinessCrew, membersForDisplay, rosterFor, type CrewAssignment } from "./teamMembers";
import { useVoiceCapture } from "./useVoiceCapture";
import { useVoiceOutput } from "./useVoiceOutput";
import {
  applyBargeIn,
  DEFAULT_PRESENCE_RUNTIME,
  presenceStateLabel,
  resolveEmbodiment,
  tasksUnchangedByBargeIn,
  type PresenceDisplayInfo,
  type PresenceEmbodiment,
  type PresenceRuntime,
  type PresenceState,
  type PresenceTask
} from "./presenceState";
import "./presence.css";

function formatLocalTime(date: Date): string {
  return date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export default function PresencePanel({
  onClose,
  initialState = "idle",
  initialTasks = [],
  online = true,
  connectionLabel,
  forceReducedLoad = false,
  reducedMotion = false,
  detached = false,
  onTranscript,
  replyText,
  dialogue = [],
  route = "",
  displayName = "",
  crewBoard = [],
  managerOnly = false
}: {
  onClose(): void;
  initialState?: PresenceState;
  initialTasks?: PresenceTask[];
  online?: boolean;
  connectionLabel?: string;
  forceReducedLoad?: boolean;
  reducedMotion?: boolean;
  detached?: boolean;
  onTranscript?: (text: string) => void | Promise<void>;
  replyText?: string;
  dialogue?: DialogueTurn[];
  route?: string;
  displayName?: string;
  crewBoard?: CrewAssignment[];
  managerOnly?: boolean;
}) {
  const voice = useVoiceCapture({ onTranscript });
  const output = useVoiceOutput();
  const preferredEmbodiment: PresenceEmbodiment = forceReducedLoad ? "luminous-core" : "bust";
  const [runtime, setRuntime] = useState<PresenceRuntime>(() => ({
    ...DEFAULT_PRESENCE_RUNTIME,
    state: initialState,
    embodiment: resolveEmbodiment(preferredEmbodiment, initialState, forceReducedLoad),
    tasks: initialTasks.map((task) => ({ ...task })),
    online,
    muted: initialState === "muted"
  }));
  const [clock, setClock] = useState(() => formatLocalTime(new Date()));
  const [showPicker, setShowPicker] = useState(false);
  const [displayMeta, setDisplayMeta] = useState({ restored: false, reason: "none-saved" });
  const [draft, setDraft] = useState("");

  useEffect(() => {
    const timer = window.setInterval(() => setClock(formatLocalTime(new Date())), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    setRuntime((current) => ({
      ...current,
      online,
      state: !online
        ? (current.state === "failed" ? current.state : "offline")
        : current.state === "offline" ? "idle" : current.state
    }));
  }, [online]);

  useEffect(() => {
    if (!forceReducedLoad) return;
    setRuntime((current) => ({
      ...current,
      embodiment: "luminous-core",
      state: current.state === "idle" ? "resource_limited" : current.state
    }));
  }, [forceReducedLoad]);

  const setState = (state: PresenceState) => {
    setRuntime((current) => ({
      ...current,
      state,
      embodiment: resolveEmbodiment(
        forceReducedLoad ? "luminous-core" : current.embodiment === "luminous-core" && state === "resource_limited"
          ? "luminous-core"
          : preferredEmbodiment,
        state,
        forceReducedLoad || state === "resource_limited"
      ),
      muted: state === "muted" ? true : current.muted
    }));
  };

  useEffect(() => {
    if (output.speaking) {
      setState("speaking");
      return;
    }
    if (replyText) {
      setState("idle");
      return;
    }
    if (!voice.micOn) return;
    if (voice.status === "listening") setState("listening");
    else if (voice.status === "transcribing") setState("reasoning");
    else if (voice.status === "error") setState("failed");
  }, [voice.micOn, voice.status, replyText, output.speaking]);

  const bargeIn = () => {
    output.stopTalking();
    setRuntime((current) => {
      const next = applyBargeIn(current);
      if (!tasksUnchangedByBargeIn(current.tasks, next.tasks)) {
        return { ...next, tasks: current.tasks.map((task) => ({ ...task })) };
      }
      return next;
    });
    if (!voice.micOn && "transcribe" in (window.localIntelligence?.voice ?? {})) voice.toggleMic();
  };

  const onDisplaySelect = useCallback((display: PresenceDisplayInfo | null, meta: { restored: boolean; reason: string }) => {
    setDisplayMeta(meta);
    setRuntime((current) => ({
      ...current,
      selectedDisplayId: display?.id ?? null
    }));
  }, []);

  const objective = useMemo(
    () => runtime.tasks.find((task) => task.status === "running" || task.status === "queued")?.objective
      ?? "No active objective",
    [runtime.tasks]
  );

  const linkLabel = connectionLabel
    ?? (runtime.online ? "Online" : "Offline");

  const turns = useMemo(() => {
    const next = dialogue.slice(-8);
    if (voice.heard && !next.some((turn) => turn.role === "user" && turn.text === voice.heard)) {
      next.push({ id: "heard", role: "user", text: voice.heard, live: true });
    }
    if (replyText) {
      const last = next.at(-1);
      if (last?.role === "assistant") {
        next[next.length - 1] = { ...last, text: replyText, live: true };
      } else {
        next.push({ id: "live-reply", role: "assistant", text: replyText, live: true });
      }
    }
    return next;
  }, [dialogue, voice.heard, replyText]);

  return (
    <section className="presence-panel" aria-label="Herizon presence">
      <header className="presence-top-strip">
        <div className="presence-identity">
          <div>
            <strong>Herizon</strong>
            <span className="presence-identity-sub">Local presence</span>
          </div>
        </div>
        <div className="presence-meta">
          <time className="presence-clock" dateTime={new Date().toISOString()} data-testid="presence-local-time">{clock}</time>
          <span
            className={`presence-link presence-link-${runtime.online ? "online" : "offline"}`}
            data-testid="presence-online"
            role="status"
          >
            {linkLabel}
          </span>
        </div>
        <div
          className={`presence-toolbar${detached ? " presence-toolbar-detached" : ""}`}
          data-testid="presence-toolbar"
          role="toolbar"
          aria-label="Presence controls"
        >
          <button
            type="button"
            aria-pressed={voice.micOn}
            className={voice.micOn ? "av-on" : "av-off"}
            data-testid="presence-mic"
            onClick={voice.toggleMic}
          >
            Mic {voice.micOn ? "on" : "off"}
          </button>
          <button
            type="button"
            aria-pressed={output.voiceOn}
            className={output.voiceOn ? "av-on" : "av-off"}
            data-testid="presence-voice-output"
            onClick={() => output.setVoiceOn(!output.voiceOn)}
          >
            {output.voiceOn ? "Voice" : "Text"}
          </button>
          <button type="button" data-testid="presence-stop-talking" onClick={output.stopTalking}>
            Stop talking
          </button>
          <button type="button" aria-pressed={showPicker} onClick={() => setShowPicker((open) => !open)}>
            Monitors
          </button>
          {detached ? (
            <button
              type="button"
              data-testid="presence-attach"
              onClick={() => { void window.localIntelligence?.presence?.attach?.(); }}
            >
              Pop in
            </button>
          ) : (
            <button
              type="button"
              data-testid="presence-detach"
              onClick={() => { void window.localIntelligence?.presence?.detach?.(); onClose(); }}
            >
              Pop out
            </button>
          )}
          {!detached && <button type="button" onClick={onClose}>Back to chat</button>}
        </div>
      </header>

      <aside className="presence-left-rail" aria-label="Objective and queue">
        <h2>Objective</h2>
        <p className="presence-objective" data-testid="presence-objective">{objective}</p>
        <h3>{isBusinessCrew(route, displayName) ? "Crew board" : "Queue"}</h3>
        {isBusinessCrew(route, displayName) ? (
          <CrewBoard board={crewBoard} />
        ) : runtime.tasks.length === 0 ? (
          <p className="presence-muted">No queued work.</p>
        ) : (
          <ul className="presence-queue" data-testid="presence-task-queue">
            {runtime.tasks.map((task) => (
              <li key={task.id} data-task-id={task.id} data-task-status={task.status}>
                <strong>{task.objective}</strong>
                <span>{task.status}</span>
              </li>
            ))}
          </ul>
        )}
        <p className="presence-state-chip" data-testid="presence-state-chip">
          State: {presenceStateLabel(runtime.state)}
        </p>
        <button
          type="button"
          className="barge-in"
          data-testid="barge-in"
          title="Cut Herizon off and listen. Does not cancel queued work."
          aria-label="Interrupt Herizon and listen"
          onClick={bargeIn}
        >
          Interrupt
        </button>
      </aside>

      <div className="presence-center">
        <DialogueStage
          split
          turns={turns}
          liveCaption={(
            <div className="speech-live" data-testid="speech-live">
              <span className="speech-live-meter" aria-hidden="true">
                <i style={{ transform: `scaleY(${Math.min(1, 0.15 + voice.level * 16)})` }} />
                <i style={{ transform: `scaleY(${Math.min(1, 0.12 + voice.level * 22)})` }} />
                <i style={{ transform: `scaleY(${Math.min(1, 0.15 + voice.level * 16)})` }} />
                <i style={{ transform: `scaleY(${Math.min(1, 0.1 + voice.level * 20)})` }} />
              </span>
              <p>
                {!voice.micOn
                  ? "Mic off — type below or turn Mic on"
                  : voice.status === "transcribing"
                    ? "Transcribing what you said…"
                    : voice.error
                      ? voice.error
                      : voice.heard
                        ? voice.heard
                        : voice.capturedMs > 120
                          ? `Hearing you… ${(voice.capturedMs / 1000).toFixed(1)}s`
                          : "Mic live — speak now"}
              </p>
            </div>
          )}
        >
          <TeamStage
            route={route}
            displayName={displayName}
            state={output.speaking ? "speaking" : runtime.state}
            speakingRole={output.speaking ? output.speakRole : undefined}
            embodiment={runtime.embodiment}
            reducedMotion={reducedMotion}
            replyText={replyText}
            members={managerOnly && isBusinessCrew(route, displayName)
              ? membersForDisplay(1, "manager", rosterFor(route, displayName))
              : undefined}
          />
        </DialogueStage>
        {showPicker && (
          <DisplayPicker
            selectedId={runtime.selectedDisplayId}
            onSelect={onDisplaySelect}
            identify
          />
        )}
        {displayMeta.reason === "missing" && (
          <p role="status" className="presence-restore-missing" data-testid="display-missing">
            Saved presence monitor is missing. Select another display — arrangement was not changed.
          </p>
        )}
      </div>

      <aside className="presence-right-rail" aria-label="Factory evidence">
        <h2>Factory evidence</h2>
        <p className="presence-muted">Placeholder — durable Factory receipts will appear here.</p>
        <div className="evidence-placeholder" data-testid="factory-evidence-placeholder">
          <span>No evidence bound yet</span>
        </div>
      </aside>

      <footer className="presence-dock">
        <p className="presence-subtitles" aria-live="polite" data-testid="presence-subtitles">
          {voice.error
            ? voice.error
            : voice.micOn && voice.status === "listening"
              ? "Listening — speak, then pause or click Mic off to send"
              : replyText
                ? replyText
                : voice.heard
                  ? `Heard: ${voice.heard}`
                  : runtime.subtitle || (
                    runtime.state === "speaking"
                      ? "Speaking…"
                      : runtime.state === "reasoning"
                        ? "Transcribing…"
                        : "Type below or turn the mic on"
                  )}
        </p>
        <form
          className="presence-compose"
          onSubmit={(event) => {
            event.preventDefault();
            const text = draft.trim();
            if (!text) return;
            setDraft("");
            void onTranscript?.(text);
          }}
        >
          <input
            data-testid="presence-compose-input"
            aria-label="Message Herizon"
            placeholder="Type to Herizon…"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
          <button type="submit" data-testid="presence-compose-send">Send</button>
        </form>
      </footer>
    </section>
  );
}
