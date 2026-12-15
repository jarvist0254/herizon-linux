import { useEffect, useState } from "react";
import TeamStage from "./TeamStage";
import { useVoiceCapture } from "./useVoiceCapture";
import { useVoiceOutput } from "./useVoiceOutput";
import CrewBoard from "./CrewBoard";
import {
  isBusinessCrew,
  membersForDisplay,
  readMiniAvatarPrefs,
  recipeAvatarCount,
  rosterFor,
  writeMiniAvatarPrefs,
  type AvatarShowCount,
  type CrewAssignment
} from "./teamMembers";
import type { PresenceState } from "./presenceState";

export default function HerizonCompanion({
  state = "idle",
  online = true,
  onOpen,
  onTranscript,
  onUndock,
  undocked = false,
  replyText = "",
  route = "",
  displayName = "",
  crewBoard = []
}: {
  state?: PresenceState;
  online?: boolean;
  onOpen(): void;
  onTranscript?: (text: string) => void | Promise<void>;
  onUndock?: () => void;
  undocked?: boolean;
  replyText?: string;
  route?: string;
  displayName?: string;
  crewBoard?: CrewAssignment[];
}) {
  const voice = useVoiceCapture({ onTranscript });
  const output = useVoiceOutput();
  const [draft, setDraft] = useState("");
  const recipeCount = recipeAvatarCount(route, displayName);
  const managerOnly = isBusinessCrew(route, displayName);
  const prefs = undocked ? readMiniAvatarPrefs() : { count: 1 as AvatarShowCount, selectedId: "lead" };
  const [count, setCount] = useState<AvatarShowCount>(undocked && !managerOnly ? recipeCount : 1);
  const [selectedId, setSelectedId] = useState(prefs.selectedId);
  useEffect(() => {
    setCount(managerOnly ? 1 : recipeCount);
    if (undocked && !managerOnly) writeMiniAvatarPrefs(recipeCount, selectedId);
  }, [recipeCount, undocked, managerOnly]);
  const roster = rosterFor(route, displayName);
  const displayMembers = managerOnly
    ? membersForDisplay(1, "manager", roster)
    : undocked ? membersForDisplay(count, selectedId, roster) : undefined;
  const avatarState: PresenceState = !online
    ? "offline"
    : voice.status === "transcribing"
      ? "reasoning"
      : voice.micOn
        ? "listening"
        : output.speaking
          ? "speaking"
          : state;
  const teamMode = Boolean(undocked && (displayMembers?.length ?? 1) > 1);
  useEffect(() => {
    if (voice.heard.trim()) setDraft(voice.heard.trim());
  }, [voice.heard]);
  const typePlaceholder = voice.status === "transcribing"
    ? "Transcribing…"
    : voice.micOn
      ? (voice.capturedMs > 120 ? `Hearing… ${(voice.capturedMs / 1000).toFixed(1)}s` : "Listening…")
      : "Type…";
  const workLabel = !online
    ? "Offline"
    : voice.status === "transcribing" || avatarState === "reasoning" || avatarState === "model_loading"
      ? "Working"
      : voice.micOn || avatarState === "listening"
        ? "Listening"
        : output.speaking || avatarState === "speaking"
          ? "Speaking"
          : "Idle";

  const sendDraft = () => {
    const text = draft.trim();
    if (!text) return;
    setDraft("");
    void onTranscript?.(text);
  };

  const setShow = (next: AvatarShowCount) => {
    setCount(next);
    writeMiniAvatarPrefs(next, selectedId);
  };

  const setSelected = (id: string) => {
    setSelectedId(id);
    writeMiniAvatarPrefs(count, id);
  };

  return (
    <div className={`herizon-companion${undocked ? " herizon-companion-undocked" : ""}`} data-testid="herizon-companion">
      <button
        type="button"
        className="herizon-companion-open"
        aria-label={undocked ? "Open full Herizon presence" : "Undock Herizon micro window"}
        onClick={undocked ? onOpen : () => { (onUndock ?? onOpen)(); }}
      >
        <TeamStage
          route={route}
          displayName={displayName}
          state={avatarState}
          compact={true}
          replyText={replyText}
          members={displayMembers}
          showSlotBubbles={teamMode}
          speakingRole={output.speaking ? output.speakRole : undefined}
        />
        {voice.micOn && (
          <span className="herizon-companion-level" aria-hidden="true">
            <i style={{ transform: `scaleY(${Math.min(1, 0.2 + voice.level * 8)})` }} />
            <i style={{ transform: `scaleY(${Math.min(1, 0.15 + voice.level * 12)})` }} />
            <i style={{ transform: `scaleY(${Math.min(1, 0.2 + voice.level * 8)})` }} />
          </span>
        )}
      </button>
      {managerOnly && undocked && <CrewBoard board={crewBoard} compact />}
      {undocked && !managerOnly && (
        <div className="herizon-avatar-picker" data-testid="herizon-avatar-picker" role="group" aria-label="Avatars to show">
          {([1, 2, 3, 5] as const).filter((value) => value <= recipeCount).map((value) => (
            <button
              key={value}
              type="button"
              aria-pressed={count === value}
              data-testid={`herizon-avatar-count-${value}`}
              onClick={() => setShow(value)}
            >
              {value}
            </button>
          ))}
          {count === 1 && (
            <select
              aria-label="Which avatar"
              data-testid="herizon-avatar-select"
              value={selectedId}
              onChange={(event) => setSelected(event.target.value)}
            >
              {roster.slice(0, recipeCount).map((member) => (
                <option key={member.id} value={member.id}>{member.name}</option>
              ))}
            </select>
          )}
        </div>
      )}
      <form
        className="herizon-companion-compose"
        onSubmit={(event) => {
          event.preventDefault();
          sendDraft();
        }}
      >
        <input
          data-testid="herizon-companion-input"
          aria-label="Message Herizon"
          placeholder={typePlaceholder}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
        />
      </form>
      <div className="herizon-companion-actions">
        <button
          type="button"
          className={`herizon-companion-mic${voice.micOn ? " av-on" : " av-off"}`}
          data-testid="herizon-companion-mic"
          aria-pressed={voice.micOn}
          aria-label={voice.micOn ? "Mic on" : "Mic off"}
          onClick={(event) => {
            event.stopPropagation();
            voice.toggleMic();
          }}
        >
          Mic {voice.micOn ? "on" : "off"}
        </button>
        <button
          type="button"
          className={output.voiceOn ? "av-on" : "av-off"}
          data-testid="herizon-companion-voice"
          aria-pressed={output.voiceOn}
          onClick={() => output.setVoiceOn(!output.voiceOn)}
        >
          {output.voiceOn ? "Voice" : "Text"}
        </button>
      </div>
      <button type="button" data-testid="herizon-companion-stop" onClick={output.stopTalking}>
        Stop talking
      </button>
      <p className="herizon-companion-status" data-testid="herizon-companion-status">{workLabel}</p>
      {voice.error && <p className="herizon-companion-error" role="status">{voice.error}</p>}
    </div>
  );
}
