import type { CSSProperties } from "react";
import AvatarStage from "./AvatarStage";
import { idlePhase, teamMembers, type TeamMember } from "./teamMembers";
import { splitTeamUtterances, type SpeakRole } from "../../../shared/teamSpeech";
import type { PresenceEmbodiment, PresenceState } from "./presenceState";

function roleFor(member: TeamMember): SpeakRole {
  if (member.id.endsWith("_review") || member.id === "review" || member.accent === "review") return "review";
  if (member.id === "beta" || member.id === "ops" || member.accent === "ops") return "ops";
  if (member.id === "finance" || member.accent === "finance") return "finance";
  if (member.id === "gamma" || member.id === "comms" || member.accent === "comms") return "comms";
  if (member.id === "specialist" || member.accent === "specialist") return "specialist";
  if (member.id === "alpha" || member.id === "scout" || member.id === "research" || member.accent === "scout") return "scout";
  if (member.id === "manager" || member.id === "lead" || member.accent === "lead") return "lead";
  return "solo";
}

export function slotBubble(replyText: string, member: TeamMember): string {
  const parts = splitTeamUtterances(replyText);
  if (parts.length === 0) return "";
  const role = roleFor(member);
  const hit = parts.find((part) => part.role === role);
  if (hit?.text) return hit.text;
  if (parts.length === 1 && (parts[0]?.role === "solo" || parts[0]?.role === "lead") && (role === "lead")) {
    return parts[0]?.text ?? "";
  }
  return "";
}

export default function TeamStage({
  route = "",
  displayName = "",
  state = "idle",
  embodiment = "bust",
  compact = false,
  reducedMotion = false,
  replyText = "",
  members: membersOverride,
  showSlotBubbles = false,
  speakingRole
}: {
  route?: string;
  displayName?: string;
  state?: PresenceState;
  embodiment?: PresenceEmbodiment;
  compact?: boolean;
  reducedMotion?: boolean;
  replyText?: string;
  members?: TeamMember[];
  showSlotBubbles?: boolean;
  speakingRole?: SpeakRole;
}) {
  const members = membersOverride ?? teamMembers(route, displayName);
  if (members.length === 1) {
    return (
      <AvatarStage
        state={speakingRole ? "speaking" : state === "speaking" ? "idle" : state}
        embodiment={embodiment}
        compact={compact}
        reducedMotion={reducedMotion}
        accent={members[0]?.accent}
        labelName={members[0]?.name}
      />
    );
  }
  return (
    <div className="avatar-team" data-testid="avatar-team" data-count={members.length}>
      {members.map((member, index) => {
        const text = slotBubble(replyText, member);
        const talking = Boolean(speakingRole) && (
          speakingRole === "solo" && index === 0
          || speakingRole === roleFor(member)
        );
        return (
          <div
            key={member.id}
            className="avatar-team-slot"
            data-testid={`avatar-team-slot-${member.id}`}
            style={{ "--idle-delay": idlePhase(member.id).delay, "--idle-duration": idlePhase(member.id).duration } as CSSProperties}
          >
            {showSlotBubbles && (
              <p
                className={`avatar-team-bubble${text ? "" : " avatar-team-bubble-empty"}`}
                data-testid={`avatar-team-bubble-${member.id}`}
              >
                {text || "Ready"}
              </p>
            )}
            <AvatarStage
              state={talking ? "speaking" : state === "speaking" ? "idle" : index === 1 && state === "reasoning" ? "reasoning" : state}
              embodiment={embodiment}
              compact={true}
              reducedMotion={reducedMotion}
              accent={member.accent}
              labelName={member.name}
            />
            {(!compact || showSlotBubbles || members.length >= 5) && <p className="avatar-team-name">{member.name}</p>}
          </div>
        );
      })}
    </div>
  );
}
