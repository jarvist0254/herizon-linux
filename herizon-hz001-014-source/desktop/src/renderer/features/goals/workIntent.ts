export interface WorkIntent { objective: string; root?: string; kind: "scan" | "goal"; requireScope?: boolean }
export function parseWorkIntent(text: string): WorkIntent | null {
  const input = text.trim();
  const command = input.match(/^\/(scan|goal|goals)(?:\s+([\s\S]*))?$/i);
  if (command) {
    const kind = command[1]?.toLowerCase() === "scan" ? "scan" : "goal";
    return { kind, objective: kind === "scan" ? "Scan the selected scope and report coverage" : command[2] ?? "",
      root: kind === "scan" ? command[2]?.replace(/^"|"$/g, "") : undefined };
  }
  const goal = input.match(/^set\s+(?:a\s+)?goal\s*:\s*(.+)$/i);
  if (goal?.[1]) return { objective: goal[1], kind: "goal" };
  if (/^scan\s+(?:the\s+)?(?:(?:whole|entire|complete)\s+)?project[.!]?$/i.test(input)) return { objective: input, kind: "scan" };
  if (/^scan\s+(?:the\s+)?(?:(?:whole|entire|complete)\s+)?(?:file\s*system|drive)[.!]?$/i.test(input)) {
    return { objective: input, kind: "scan", root: "", requireScope: true };
  }
  const scope = input.match(/^scan\s+(?:the\s+)?(?:(?:whole|entire|complete)\s+)?(?:(?:project|file\s*system|drive)\s+)?(?:"([A-Za-z]:[\\/][^"]*|\/[^\"]*)"|([A-Za-z]:[\\/].*|\/.*))$/i);
  const root = scope?.[1] ?? scope?.[2];
  return root ? { objective: input, kind: "scan", root } : null;
}
