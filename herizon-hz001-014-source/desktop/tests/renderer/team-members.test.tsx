import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { isTeamRoute, membersForDisplay, recipeAvatarCount, teamMembers } from "../../src/renderer/features/presence/teamMembers";
import TeamStage, { slotBubble } from "../../src/renderer/features/presence/TeamStage";

describe("team presence", () => {
  it("keeps a single Herizon unless the selected recipe is a team", () => {
    expect(isTeamRoute("farm/current:qwen38-q2-16k")).toBe(false);
    expect(teamMembers("farm/current:qwen38-q2-16k")).toHaveLength(1);
    expect(isTeamRoute("farm/experimental:qwen35_2x9b", "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4")).toBe(true);
    expect(recipeAvatarCount("farm/experimental:qwen35_2x9b", "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4")).toBe(2);
    expect(recipeAvatarCount("farm/arm:arm12", "Code and testing team")).toBe(3);
    expect(teamMembers("farm/experimental:qwen35_2x9b", "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4").map((member) => member.name))
      .toEqual(["Lead", "Reviewer"]);
    expect(teamMembers("farm/experimental:qwen35_2x9b")[0]?.accent).toBe("lead");
    expect(teamMembers("farm/experimental:qwen35_2x9b")[1]?.accent).toBe("review");
    expect(teamMembers("farm/arm:arm12", "Code and testing team").map((member) => member.accent))
      .toEqual(["lead", "review", "scout"]);
    expect(membersForDisplay(1, "review").map((member) => member.id)).toEqual(["review"]);
    expect(membersForDisplay(2).map((member) => member.id)).toEqual(["lead", "review"]);
    expect(membersForDisplay(3)).toHaveLength(3);
    expect(recipeAvatarCount("farm/experimental:business_crew", "Work crew - 7B manager")).toBe(7);
    expect(teamMembers("farm/experimental:business_crew", "Work crew - 7B manager").map((member) => member.name))
      .toEqual(["Manager", "Alpha", "Alpha Review", "Beta", "Beta Review", "Gamma", "Gamma Review"]);
    expect(teamMembers("farm/arm:arm12", "Code and testing team").map((member) => member.name))
      .toEqual(["Lead", "Reviewer", "Scout"]);
    const members = membersForDisplay(3);
    const reply = "Herizon Lead: I'll plan the open.\n\nHerizon Reviewer: Acrobat, not PyCharm.\n\nHerizon Scout: Resume is on the desktop.";
    expect(slotBubble(reply, members[0]!)).toMatch(/plan the open/i);
    expect(slotBubble(reply, members[1]!)).toMatch(/Acrobat/i);
    expect(slotBubble(reply, members[2]!)).toMatch(/desktop/i);
    const idleTeam = render(
      <TeamStage members={members} replyText={reply} state="speaking" speakingRole={undefined} />
    );
    for (const mouth of idleTeam.container.querySelectorAll("[data-testid='viseme-mouth']")) {
      expect(mouth.getAttribute("data-mouth")).toBe("closed");
    }
    idleTeam.unmount();
  });
});
