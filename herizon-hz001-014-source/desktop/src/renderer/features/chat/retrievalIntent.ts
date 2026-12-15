/** Detect when a chat turn should use Q-RAG and/or Desktop file find. */

export type FileHit = { path?: string; bytes?: number; mtime?: number };

export function wantsQragRetrieval(text: string): boolean {
  const input = text.trim();
  if (/^\/ask\s+/i.test(input)) return true;
  if (/\b(q-?rag|qrag|verified (?:project )?context)\b/i.test(input)) return true;
  if (/\bon (?:my )?desktop\b/i.test(input)) return true;
  return /\b(find|search|locate|open|list)\b/i.test(input)
    && /\b(file|files|resume|resumes|document|documents|folder|directory|desktop)\b/i.test(input);
}

export function desktopFindQuery(text: string): string | null {
  const input = text.trim();
  if (!/\bdesktop\b/i.test(input) && !/\bresume/i.test(input)) return null;
  if (/\bresume/i.test(input)) return "resume";
  if (!/\bdesktop\b/i.test(input)) return null;
  if (!/\b(find|search|locate|open|list)\b/i.test(input)) return null;
  const named = input.match(/\b(?:find|search|locate|open|list)\s+(?:all\s+)?(?:the\s+)?([A-Za-z0-9._-]{3,40})/i);
  const token = named?.[1];
  if (token && !/^(all|the|my|on|desktop|file|files|folder|directory)$/i.test(token)) return token;
  return null;
}

export function isAffirmative(text: string): boolean {
  const input = text.trim();
  if (/\b(don't|dont|do not|not now|no)\b/i.test(input)) return false;
  return /^(yes|yeah|yep|yup|ok|okay|sure|please do|do it|go ahead)\b/i.test(input);
}

export function wantsOsOpen(text: string): boolean {
  const input = text.trim();
  if (isAffirmative(input)) return true;
  if (wantsAdobeReopen(input)) return true;
  return /\bopen\b/i.test(input)
    && /\b(it|them|that|those|file|files|resume|newest|latest|adobe|acrobat|pdf)\b/i.test(input);
}

export function wantsAdobeReopen(text: string): boolean {
  const input = text.trim();
  const wrongApp = /\b(pycharm|py charm|pie chart|piechart|wrong app)\b/i.test(input);
  const adobe = /\b(adobe|acrobat)\b/i.test(input);
  const file = /\b(open|opened|resume|pdf|file)\b/i.test(input);
  return file && (wrongApp || adobe);
}

export function wantsReadIntoChat(text: string): boolean {
  const input = text.trim();
  return /\b(read|paste|put|show|display)\b/i.test(input)
    && /\b(text|chat|contents|content)\b/i.test(input);
}

export function wantsOpenFoundFiles(text: string): boolean {
  return wantsOsOpen(text) || wantsReadIntoChat(text);
}

export function newestFileHits(hits: FileHit[] | undefined, limit = 5): FileHit[] {
  return [...(hits ?? [])]
    .filter((hit) => typeof hit.path === "string" && hit.path.length > 0)
    .sort((left, right) => (right.mtime ?? 0) - (left.mtime ?? 0))
    .slice(0, limit);
}

export function formatDesktopFindEvidence(result: {
  truth?: string;
  hits?: FileHit[];
}): string {
  const hits = newestFileHits(result.hits, 12);
  if (hits.length === 0) {
    return [
      "Local Desktop file search completed.",
      `Truth: ${result.truth ?? "NO_MATCH"}.`,
      "No matching files. Report that result. Do not claim you cannot search the desktop or that Q-RAG is unavailable."
    ].join(" ");
  }
  const lines = hits.map((hit) => {
    const when = typeof hit.mtime === "number" ? `, ${new Date(hit.mtime * 1000).toISOString()}` : "";
    return `- ${hit.path} (${hit.bytes ?? "?"} bytes${when})`;
  });
  return [
    "Local Desktop/Q-RAG file search results (newest first). These are real paths on this machine.",
    ...lines,
    "Use these paths. If the user asks to open one, the desktop will launch PDFs in Adobe Acrobat/Reader, not the default Windows handler. Do not dump the whole file into chat or speech."
  ].join("\n");
}

export function formatOpenReceipt(result: {
  ok?: boolean;
  path?: string;
  error?: string;
  app?: string;
}): string {
  const filePath = typeof result.path === "string" ? result.path : "(unknown path)";
  if (result.ok) {
    const where = result.app === "adobe" ? "Adobe Acrobat/Reader" : "the Windows default application";
    return [
      `Local Desktop OPENED this file in ${where}: ${filePath}`,
      result.app === "adobe" ? "The PDF launch was sent to Adobe Acrobat/Reader." : "The launch was sent to the registered Windows application.",
      "Confirm that the file launch was requested. Do NOT read the file aloud. Do NOT paste the full file into chat. Do not repeat this receipt."
    ].join(" ");
  }
  return [
    `Local Desktop tried to open ${filePath} and it did not launch.`,
    result.error ? `Reason: ${result.error}.` : "",
    "Say that honestly. Do not pretend an application is open."
  ].filter(Boolean).join(" ");
}

export function formatFileReadEvidence(result: {
  truth?: string;
  path?: string;
  content?: string;
  kind?: string;
  truncated?: boolean;
  reason?: string;
}): string {
  const path = typeof result.path === "string" ? result.path : "(unknown path)";
  const content = typeof result.content === "string" ? result.content.trim() : "";
  if (!content) {
    return [
      `Local file read of ${path} did not yield text.`,
      `Truth: ${result.truth ?? "NOT_CHECKED"}.`,
      result.reason ? `Reason: ${result.reason}.` : "",
      "Tell the operator that honestly. Do not pretend the file was opened."
    ].filter(Boolean).join(" ");
  }
  return [
    `Local file contents from ${path} (${result.kind ?? "text"}${result.truncated ? ", truncated" : ""}).`,
    "Quote this in the chat. Do not dump the whole file in spoken audio.",
    "<file>",
    content,
    "</file>"
  ].join("\n");
}
