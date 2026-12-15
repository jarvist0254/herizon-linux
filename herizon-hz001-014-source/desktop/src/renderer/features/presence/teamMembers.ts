export type TeamAccent = "solo" | "lead" | "review" | "scout" | "ops" | "finance" | "comms" | "specialist";

export interface TeamMember {
  id: string;
  name: string;
  accent: TeamAccent;
}

export interface CrewAssignment {
  role: string;
  task: string;
  status: "idle" | "queued" | "running" | "completed";
}

export function isBusinessCrew(route: string, displayName = ""): boolean {
  return /(business_crew|business management|crew-business|work crew|coder\/reviewer|32K manager|7B manager)/i
    .test(`${route} ${displayName}`);
}

export function isTeamRoute(route: string, displayName = ""): boolean {
  return /(parallel|_2x|2x7|2x9|3x|team|builder|critic|arm06|arm12|business_crew|business management|crew-business|qwen35_9b|coder14_4b|qwen3_14b)/i
    .test(`${route} ${displayName}`);
}

export function teamSize(route: string, displayName = ""): number {
  const blob = `${route} ${displayName}`;
  if (isBusinessCrew(route, displayName)) return 7;
  if (/\b(3x|three|arm12)\b/i.test(blob) || /testing team/i.test(blob)) return 3;
  if (isTeamRoute(route, displayName)) return 2;
  return 1;
}

export const CODING_ROSTER: TeamMember[] = [
  { id: "lead", name: "Lead", accent: "lead" },
  { id: "review", name: "Reviewer", accent: "review" },
  { id: "scout", name: "Scout", accent: "scout" }
];

export const BUSINESS_ROSTER: TeamMember[] = [
  { id: "manager", name: "Manager", accent: "lead" },
  { id: "alpha", name: "Alpha", accent: "scout" },
  { id: "alpha_review", name: "Alpha Review", accent: "review" },
  { id: "beta", name: "Beta", accent: "ops" },
  { id: "beta_review", name: "Beta Review", accent: "finance" },
  { id: "gamma", name: "Gamma", accent: "comms" },
  { id: "gamma_review", name: "Gamma Review", accent: "specialist" }
];

export const DISPLAY_ROSTER: TeamMember[] = CODING_ROSTER;

export type AvatarShowCount = 1 | 2 | 3 | 5 | 7;

const STORAGE_COUNT = "herizon-mini-avatar-count";
const STORAGE_ID = "herizon-mini-avatar-id";

export function rosterFor(route: string, displayName = ""): TeamMember[] {
  return isBusinessCrew(route, displayName) ? BUSINESS_ROSTER : CODING_ROSTER;
}

export function readMiniAvatarPrefs(): { count: AvatarShowCount; selectedId: string } {
  const rawCount = Number(localStorage.getItem(STORAGE_COUNT) ?? "1");
  const count: AvatarShowCount = rawCount === 2 || rawCount === 3 || rawCount === 5 || rawCount === 7 ? rawCount : 1;
  const selectedId = localStorage.getItem(STORAGE_ID) ?? "lead";
  return { count, selectedId };
}

export function writeMiniAvatarPrefs(count: AvatarShowCount, selectedId: string): void {
  localStorage.setItem(STORAGE_COUNT, String(count));
  localStorage.setItem(STORAGE_ID, selectedId);
}

export function recipeAvatarCount(route: string, displayName = ""): AvatarShowCount {
  const size = teamSize(route, displayName);
  if (size >= 7) return 7;
  if (size >= 5) return 5;
  if (size >= 3) return 3;
  if (size === 2) return 2;
  return 1;
}

export function membersForDisplay(
  count: AvatarShowCount,
  selectedId?: string,
  roster: TeamMember[] = DISPLAY_ROSTER
): TeamMember[] {
  if (count === 1) {
    return [roster.find((member) => member.id === selectedId) ?? roster[0]!];
  }
  return roster.slice(0, count);
}

export function teamMembers(route: string, displayName = ""): TeamMember[] {
  const size = teamSize(route, displayName);
  if (size <= 1) {
    return [{ id: "herizon", name: "Herizon", accent: "solo" }];
  }
  return rosterFor(route, displayName).slice(0, size);
}

export function idlePhase(id: string): { delay: string; duration: string } {
  let hash = 0;
  for (let index = 0; index < id.length; index += 1) hash = (hash * 33 + id.charCodeAt(index)) >>> 0;
  return {
    delay: `${-((hash % 2300) / 1000)}s`,
    duration: `${3.6 + (hash % 17) / 10}s`
  };
}
