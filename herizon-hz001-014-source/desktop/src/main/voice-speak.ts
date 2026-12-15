import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { stripSpokenRoleName } from "../shared/teamSpeech";
import { resolveVoicePython } from "./voice-asr";

export const MAX_SPEAK_CHARS = 2000;

export function softenUnspeakable(text: string): string {
  const basename = (value: string) => {
    const name = value.split(/[\\/]/).filter(Boolean).pop() ?? value;
    return name.replace(/[_-]+/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2");
  };
  return text
    .replace(/[A-Za-z]:\\[^\s]+/g, basename)
    .replace(/\/mnt\/[a-z]\/[^\s]+/g, basename)
    .replace(/\b[A-Za-z0-9_./\\-]{18,}\b/g, (token) =>
      token.replace(/[_./\\-]+/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2"));
}

export function looksLikeCodeLine(line: string): boolean {
  const t = line.trim();
  if (!t) return false;
  if (/^```/.test(t)) return true;
  if (/^(def|class|import|from |return |elif |else:|if __|print\(|# |\/\/|const |let |var |function |async |await )\b/.test(t)) return true;
  if (/^\s*(if|for|while|try|except|with)[\s(].*:$/.test(t)) return true;
  if ((t.match(/[()[\]{}]/g) ?? []).length >= 4) return true;
  if (/memo\[|=>|::=/.test(t)) return true;
  return false;
}

export function stripCodeForSpeech(text: string): string {
  const withoutFences = text.replace(/```[\s\S]*?(?:```|$)/g, "\n");
  return withoutFences
    .split(/\r?\n/)
    .filter((line) => !looksLikeCodeLine(line))
    .join(" ")
    .replace(/`[^`]*`/g, " ")
    .replace(/\bO\([^)]+\)/gi, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function stripMarkupForSpeech(text: string): string {
  return softenUnspeakable(stripCodeForSpeech(text)
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/\*([^*]+)\*/g, "$1")
    .replace(/__([^_]+)__/g, "$1")
    .replace(/_([^_]+)_/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/^\s*[-*+]\s+/gm, "")
    .replace(/^\s*\d+\.\s+/gm, "")
    .replace(/[*#_~`]+/g, " "))
    .replace(/\s+/g, " ")
    .replace(/\s+([.,!?])/g, "$1")
    .trim();
}

export function clampSpokenWords(text: string, minWords = 1, maxWords = 30): string {
  const words = text.split(/\s+/).filter(Boolean);
  if (words.length <= maxWords) return text;
  const sentences = text.split(/(?<=[.!?])\s+/);
  const kept: string[] = [];
  let count = 0;
  for (const sentence of sentences) {
    const next = sentence.split(/\s+/).filter(Boolean).length;
    if (kept.length && count + next > maxWords) break;
    kept.push(sentence);
    count += next;
    if (count >= minWords && count <= maxWords) break;
  }
  const spoken = kept.join(" ").trim();
  if (spoken.split(/\s+/).filter(Boolean).length <= maxWords && spoken) return spoken;
  return words.slice(0, maxWords).join(" ");
}

export function looksLikePromptEcho(text: string): boolean {
  const lower = text.toLowerCase();
  const markers = [
    "never say you lack a qrag",
    ".manifest.paths",
    "this chat does not leave the pc",
    "you are herizon, the local presence",
    "never quote, recite"
  ];
  return markers.filter((marker) => lower.includes(marker)).length >= 2;
}

export function collapseSpokenRepeats(text: string): string {
  const sentences = text.split(/(?<=[.!?])\s+/).filter(Boolean);
  const seen = new Set<string>();
  const kept: string[] = [];
  for (const sentence of sentences) {
    const norm = sentence.toLowerCase().replace(/\s+/g, " ").trim();
    if (norm.length >= 20 && seen.has(norm)) continue;
    if (norm.length >= 20) seen.add(norm);
    kept.push(sentence);
  }
  return kept.join(" ").trim();
}

export function spokenScript(value: unknown): { ok: true; text: string } | { ok: false; error: string } {
  const checked = sanitizeSpeakText(value);
  if (!checked.ok) return checked;
  if (looksLikePromptEcho(checked.text)) return { ok: true, text: "I am Herizon." };
  const prose = collapseSpokenRepeats(
    stripSpokenRoleName(stripMarkupForSpeech(checked.text).replace(/_/g, " "))
  );
  const fromProse = clampSpokenWords(prose, 8, 40);
  if (fromProse) {
    if (fromProse.length > MAX_SPEAK_CHARS) return { ok: false, error: "Speech text exceeds the 2000-character bound" };
    return { ok: true, text: fromProse };
  }
  const leftover = checked.text
    .split(/(?<=[.!?])\s+/)
    .filter((sentence) => !looksLikeCodeLine(sentence) && !/```/.test(sentence) && sentence.split(/\s+/).length >= 5)
    .join(" ");
  const fromSentences = clampSpokenWords(stripMarkupForSpeech(leftover).replace(/_/g, " "), 8, 40);
  if (fromSentences) return { ok: true, text: fromSentences };
  return { ok: true, text: "Short version: I wrote the full answer in chat for you to read." };
}

export function sanitizeSpeakText(value: unknown): { ok: true; text: string } | { ok: false; error: string } {
  if (typeof value !== "string") return { ok: false, error: "Speech text is required" };
  const text = value.replace(/\s+/g, " ").trim();
  if (!text) return { ok: false, error: "Speech text is empty" };
  return { ok: true, text };
}

export function buildSapiScript(text: string): string {
  const escaped = text.replace(/'/g, "''");
  return [
    "Add-Type -AssemblyName System.Speech;",
    "$speak = New-Object System.Speech.Synthesis.SpeechSynthesizer;",
    "foreach ($voice in $speak.GetInstalledVoices()) {",
    "  $name = $voice.VoiceInfo.Name;",
    "  if ($name -match 'Zira|Jenny|Aria|Natural') { $speak.SelectVoice($name); break }",
    "}",
    "$speak.Rate = 4;",
    `$speak.Speak('${escaped}');`
  ].join(" ");
}

export function resolveTtsWorker(repoRoot = path.resolve(__dirname, "../../..")): string | undefined {
  const worker = path.join(repoRoot, "li", "voice", "tts_worker.py");
  return existsSync(worker) ? worker : undefined;
}

export function speakWithWindowsSapi(
  text: string,
  spawnImpl: typeof spawn = spawn
): Promise<{ ok: boolean; error?: string; engine?: string }> {
  const checked = sanitizeSpeakText(text);
  if (!checked.ok) return Promise.resolve({ ok: false, error: checked.error });
  return new Promise((resolve) => {
    const child = spawnImpl("powershell.exe", [
      "-NoLogo",
      "-NoProfile",
      "-NonInteractive",
      "-ExecutionPolicy",
      "Bypass",
      "-Command",
      buildSapiScript(checked.text)
    ], { windowsHide: true, stdio: ["ignore", "pipe", "pipe"] });
    const timer = setTimeout(() => {
      try { child.kill(); } catch { /* ignore */ }
      resolve({ ok: false, error: "Spoken reply timed out." });
    }, 60_000);
    child.once("error", () => {
      clearTimeout(timer);
      resolve({ ok: false, error: "Windows speech playback failed to start." });
    });
    child.once("exit", (code) => {
      clearTimeout(timer);
      resolve(code === 0 ? { ok: true, engine: "sapi" } : { ok: false, error: "Windows speech playback failed." });
    });
  });
}

export class VoiceTtsClient {
  private child: ChildProcessWithoutNullStreams | null = null;
  private sapiChild: ReturnType<typeof spawn> | null = null;
  private queue: Promise<void> = Promise.resolve();
  private ready: boolean | null = null;
  private voiceOutput = true;
  private halted = false;
  private speakingText: string | null = null;
  private lastSpoken: string | null = null;
  private inFlight: Promise<{ ok: boolean; error?: string; engine?: string }> | null = null;
  private readonly repoRoot: string;
  private readonly env: NodeJS.ProcessEnv;
  private readonly spawnImpl: typeof spawn;

  constructor(options: { repoRoot?: string; env?: NodeJS.ProcessEnv; spawnImpl?: typeof spawn } = {}) {
    this.repoRoot = options.repoRoot ?? path.resolve(__dirname, "../../..");
    this.env = options.env ?? process.env;
    this.spawnImpl = options.spawnImpl ?? spawn;
  }

  isVoiceOutput(): boolean {
    return this.voiceOutput;
  }

  setVoiceOutput(enabled: boolean): { ok: true; enabled: boolean } {
    this.voiceOutput = enabled;
    if (!enabled) this.stop();
    return { ok: true, enabled };
  }

  arm(): { ok: true } {
    this.halted = false;
    this.lastSpoken = null;
    return { ok: true };
  }

  stop(): { ok: true } {
    this.halted = true;
    this.speakingText = null;
    this.killProcess(this.sapiChild);
    this.sapiChild = null;
    this.dispose();
    this.purgePlayback();
    this.queue = Promise.resolve();
    return { ok: true };
  }

  isSpeaking(): boolean {
    return this.speakingText !== null || this.inFlight !== null;
  }

  async speak(text: string, role?: string): Promise<{ ok: boolean; error?: string; engine?: string }> {
    if (!this.voiceOutput) return { ok: true, engine: "text" };
    const checked = spokenScript(text);
    if (!checked.ok) return { ok: false, error: checked.error };
    if (this.halted) return { ok: true, engine: "stopped" };
    if (this.speakingText === checked.text || this.lastSpoken === checked.text) return { ok: true, engine: "deduped" };
    if (this.inFlight) return { ok: true, engine: "deduped" };
    this.lastSpoken = checked.text;
    this.speakingText = checked.text;
    const play = this.playChecked(checked.text, role);
    this.inFlight = play;
    try {
      return await play;
    } finally {
      if (this.inFlight === play) this.inFlight = null;
      if (this.speakingText === checked.text) this.speakingText = null;
    }
  }

  private async playChecked(text: string, role?: string): Promise<{ ok: boolean; error?: string; engine?: string }> {
    if (this.halted) return { ok: true, engine: "stopped" };
    const neural = await this.speakNeural(text, role);
    if (this.halted) return { ok: true, engine: "stopped" };
    if (neural.ok) return neural;
    if (neural.error !== "Neural TTS worker is unavailable" && neural.error !== "Neural TTS is not ready") {
      return { ok: true, engine: "piper" };
    }
    return this.speakSapi(text);
  }

  dispose(): void {
    this.killProcess(this.child);
    this.child = null;
    this.ready = null;
  }

  private killProcess(child: { pid?: number; kill(): boolean } | null): void {
    if (!child) return;
    const pid = child.pid;
    if (typeof pid === "number") {
      try {
        this.spawnImpl("taskkill", ["/pid", String(pid), "/t", "/f"], { windowsHide: true, stdio: "ignore" });
      } catch { /* ignore */ }
    }
    try { child.kill(); } catch { /* ignore */ }
  }

  private speakSapi(text: string): Promise<{ ok: boolean; error?: string; engine?: string }> {
    return new Promise((resolve) => {
      const child = this.spawnImpl("powershell.exe", [
        "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-Command", buildSapiScript(text)
      ], { windowsHide: true, stdio: ["ignore", "pipe", "pipe"] });
      this.sapiChild = child;
      const timer = setTimeout(() => {
        try { child.kill(); } catch { /* ignore */ }
        resolve({ ok: false, error: "Spoken reply timed out." });
      }, 60_000);
      child.once("error", () => {
        clearTimeout(timer);
        if (this.sapiChild === child) this.sapiChild = null;
        resolve({ ok: false, error: "Windows speech playback failed to start." });
      });
      child.once("exit", (code) => {
        clearTimeout(timer);
        if (this.sapiChild === child) this.sapiChild = null;
        resolve(code === 0 ? { ok: true, engine: "sapi" } : { ok: false, error: "Windows speech playback failed." });
      });
    });
  }

  private purgePlayback(): void {
    const python = resolveVoicePython(this.env, this.repoRoot);
    if (!python) return;
    try {
      this.spawnImpl(python, ["-c", "import winsound; winsound.PlaySound(None, winsound.SND_PURGE)"], {
        windowsHide: true, stdio: "ignore"
      });
    } catch { /* ignore */ }
  }

  private async speakNeural(text: string, role?: string): Promise<{ ok: boolean; error?: string; engine?: string }> {
    const python = resolveVoicePython(this.env, this.repoRoot);
    const worker = resolveTtsWorker(this.repoRoot);
    if (!python || !worker) return { ok: false, error: "Neural TTS worker is unavailable" };
    if (this.ready === false) return { ok: false, error: "Neural TTS is not ready" };
    if (this.ready === null) {
      const probe = await this.request({ op: "probe" }, 25_000);
      this.ready = probe.ok === true;
      if (!this.ready) return { ok: false, error: probe.error ?? probe.reason ?? "Neural TTS is not ready" };
    }
    return this.request({ op: "speak", text, length_scale: 0.95, voice: role ?? "solo" }, 45_000);
  }

  private request(payload: Record<string, unknown>, timeoutMs: number): Promise<{ ok: boolean; error?: string; engine?: string; reason?: string }> {
    const run = this.queue.then(() => this.send(payload, timeoutMs));
    this.queue = run.then(() => undefined, () => undefined);
    return run;
  }

  private send(payload: Record<string, unknown>, timeoutMs: number): Promise<{ ok: boolean; error?: string; engine?: string; reason?: string }> {
    const python = resolveVoicePython(this.env, this.repoRoot);
    const worker = resolveTtsWorker(this.repoRoot);
    if (!python || !worker) return Promise.resolve({ ok: false, error: "Neural TTS worker is unavailable" });
    const child = this.ensureChild(python, worker);
    return new Promise((resolve) => {
      let settled = false;
      const finish = (result: { ok: boolean; error?: string; engine?: string; reason?: string }) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        child.stdout.off("data", onData);
        resolve(result);
      };
      const timer = setTimeout(() => {
        this.dispose();
        finish({ ok: false, error: "Neural TTS timed out." });
      }, timeoutMs);
      let buffer = "";
      const onData = (chunk: Buffer) => {
        buffer += chunk.toString("utf8");
        const newline = buffer.indexOf("\n");
        if (newline < 0) return;
        const line = buffer.slice(0, newline).trim();
        try {
          const parsed = JSON.parse(line) as { ok: boolean; error?: string; engine?: string; reason?: string };
          if (typeof parsed?.ok !== "boolean") {
            finish({ ok: false, error: "TTS worker returned an invalid response" });
            return;
          }
          finish(parsed);
        } catch {
          finish({ ok: false, error: "TTS worker returned invalid JSON" });
        }
      };
      child.stdout.on("data", onData);
      child.once("exit", () => {
        this.child = null;
        this.ready = null;
        finish({ ok: false, error: "TTS worker exited before answering." });
      });
      try {
        child.stdin.write(`${JSON.stringify(payload)}\n`);
      } catch {
        finish({ ok: false, error: "Could not send text to the neural TTS worker." });
      }
    });
  }

  private ensureChild(python: string, worker: string): ChildProcessWithoutNullStreams {
    if (this.child && !this.child.killed) return this.child;
    const child = this.spawnImpl(python, ["-u", worker], {
      cwd: this.repoRoot,
      env: {
        ...this.env,
        PYTHONPATH: this.repoRoot,
        PYTHONIOENCODING: "utf-8",
        PYTHONUNBUFFERED: "1",
        PYTHONNOUSERSITE: "1",
        JARVIS_PIPER_MODEL: path.join(this.repoRoot, "..", "voice-models", "piper", "en_US-ryan-medium.onnx")
      },
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true
    }) as ChildProcessWithoutNullStreams;
    child.stderr.on("data", () => undefined);
    this.child = child;
    return child;
  }
}
