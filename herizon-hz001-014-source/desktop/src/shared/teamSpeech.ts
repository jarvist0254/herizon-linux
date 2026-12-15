export type SpeakRole = "solo" | "lead" | "review" | "scout" | "ops" | "finance" | "comms" | "specialist";

const ROLE_PREFIX = /^(?:herizon\s+)?(?:manager|lead|alpha review|beta review|gamma review|alpha|beta|gamma|reviewer|scout|research|ops|finance|comms|specialist)(?:\s*[,:—.–-]+\s*|\s+)/i;

export function stripSpokenRoleName(text: string): string {
  let cleaned = text.trim();
  while (ROLE_PREFIX.test(cleaned)) {
    cleaned = cleaned.replace(ROLE_PREFIX, "").trim();
  }
  return cleaned;
}

function roleFromName(name: string): SpeakRole {
  const folded = name.toLowerCase();
  if (folded.includes("review")) return "review";
  if (folded.startsWith("alpha") || folded.startsWith("scout") || folded.startsWith("research")) return "scout";
  if (folded.startsWith("beta") || folded.startsWith("ops")) return "ops";
  if (folded.startsWith("finance")) return "finance";
  if (folded.startsWith("gamma") || folded.startsWith("comms")) return "comms";
  if (folded.startsWith("special")) return "specialist";
  return "lead";
}

export function splitTeamUtterances(text: string): Array<{ role: SpeakRole; text: string }> {
  const source = text.trim();
  if (!source) return [];
  const matches = [...source.matchAll(/Herizon (Manager|Lead|Alpha Review|Beta Review|Gamma Review|Alpha|Beta|Gamma|Reviewer|Scout|Research|Ops|Finance|Comms|Specialist):\s*/gi)];
  if (matches.length === 0) {
    const body = stripSpokenRoleName(source);
    return [{ role: "solo", text: body || source }];
  }
  const chunks: Array<{ role: SpeakRole; text: string }> = [];
  for (let index = 0; index < matches.length; index += 1) {
    const match = matches[index];
    if (!match || match.index === undefined) continue;
    const role = roleFromName(match[1] ?? "Lead");
    const start = match.index + match[0].length;
    const end = index + 1 < matches.length ? matches[index + 1]?.index ?? source.length : source.length;
    const body = stripSpokenRoleName(source.slice(start, end).trim());
    if (body) chunks.push({ role, text: body });
  }
  return chunks.length ? chunks : [{ role: "solo", text: stripSpokenRoleName(source) || source }];
}
