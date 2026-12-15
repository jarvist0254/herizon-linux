import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";

export const MAX_PCM_BYTES = 16000 * 2 * 20;
export const MAX_BASE64_CHARS = Math.ceil(MAX_PCM_BYTES / 3) * 4 + 8;

export type VoiceTranscribeInput = {
  pcm16leBase64: string;
  sampleRateHz: number;
};

export type VoiceTranscribeResult = {
  ok: boolean;
  text?: string;
  error?: string;
  reason?: string;
};

export function validateTranscribeInput(input: unknown): { ok: true; value: VoiceTranscribeInput } | { ok: false; error: string } {
  if (!input || typeof input !== "object") return { ok: false, error: "Invalid transcription input" };
  const record = input as Record<string, unknown>;
  if (record.sampleRateHz !== 16000) return { ok: false, error: "sampleRateHz must be 16000" };
  const b64 = record.pcm16leBase64;
  if (typeof b64 !== "string" || b64.length < 8) return { ok: false, error: "Audio payload is missing" };
  if (b64.length > MAX_BASE64_CHARS) return { ok: false, error: "Audio payload exceeds the 20-second bound" };
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(b64)) return { ok: false, error: "Audio payload is not valid base64" };
  return { ok: true, value: { pcm16leBase64: b64, sampleRateHz: 16000 } };
}

export function resolveVoicePython(env: NodeJS.ProcessEnv = process.env, repoRoot = defaultRepoRoot()): string | undefined {
  const explicit = env.JARVIS_VOICE_PYTHON?.trim();
  if (explicit && existsSync(explicit)) return explicit;
  const candidates = [
    path.join(repoRoot, "..", "voice-venv", "Scripts", "python.exe"),
    path.join(repoRoot, "..", "voice-venv", "bin", "python"),
    path.join(repoRoot, ".venv-voice", "Scripts", "python.exe"),
    path.join(repoRoot, ".venv-voice", "bin", "python"),
    "E:\\python_gpu\\voice-venv\\Scripts\\python.exe",
    "E:\\python_gpu\\jarvis_staging\\20260906\\voice-venv\\Scripts\\python.exe",
    "E:\\python_gpu\\jarvis_staging\\20260907\\voice-venv\\Scripts\\python.exe",
  ];
  return candidates.find((candidate) => existsSync(candidate));
}

export function resolveAsrWorker(repoRoot = defaultRepoRoot()): string | undefined {
  const worker = path.join(repoRoot, "li", "voice", "asr_worker.py");
  return existsSync(worker) ? worker : undefined;
}

function defaultRepoRoot(): string {
  return path.resolve(__dirname, "../../..");
}

export class VoiceAsrClient {
  private child: ChildProcessWithoutNullStreams | null = null;
  private queue: Promise<void> = Promise.resolve();
  private readonly repoRoot: string;
  private readonly env: NodeJS.ProcessEnv;
  private readonly spawnImpl: typeof spawn;

  constructor(options: { repoRoot?: string; env?: NodeJS.ProcessEnv; spawnImpl?: typeof spawn } = {}) {
    this.repoRoot = options.repoRoot ?? defaultRepoRoot();
    this.env = options.env ?? process.env;
    this.spawnImpl = options.spawnImpl ?? spawn;
  }

  async probe(): Promise<VoiceTranscribeResult> {
    return this.request({ op: "probe" }, 20_000);
  }

  async transcribe(input: unknown): Promise<VoiceTranscribeResult> {
    const validated = validateTranscribeInput(input);
    if (!validated.ok) return { ok: false, error: validated.error };
    return this.request({
      op: "transcribe",
      pcm16le_b64: validated.value.pcm16leBase64,
      sample_rate_hz: validated.value.sampleRateHz
    }, 60_000);
  }

  dispose(): void {
    try { this.child?.stdin.end(); } catch { /* ignore */ }
    try { this.child?.kill(); } catch { /* ignore */ }
    this.child = null;
  }

  private async request(payload: Record<string, unknown>, timeoutMs: number): Promise<VoiceTranscribeResult> {
    const run = this.queue.then(() => this.send(payload, timeoutMs));
    this.queue = run.then(() => undefined, () => undefined);
    return run;
  }

  private send(payload: Record<string, unknown>, timeoutMs: number): Promise<VoiceTranscribeResult> {
    const python = resolveVoicePython(this.env, this.repoRoot);
    const worker = resolveAsrWorker(this.repoRoot);
    if (!python) {
      return Promise.resolve({
        ok: false,
        error: "Local speech venv is missing. Install faster-whisper into jarvis_staging/20260906/voice-venv."
      });
    }
    if (!worker) {
      return Promise.resolve({ ok: false, error: "ASR worker script is missing from the isolated source tree." });
    }
    const child = this.ensureChild(python, worker);
    return new Promise((resolve) => {
      let settled = false;
      const finish = (result: VoiceTranscribeResult) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        child.stdout.off("data", onData);
        resolve(result);
      };
      const timer = setTimeout(() => {
        this.dispose();
        finish({ ok: false, error: "Local speech timed out." });
      }, timeoutMs);
      let buffer = "";
      const onData = (chunk: Buffer) => {
        buffer += chunk.toString("utf8");
        const newline = buffer.indexOf("\n");
        if (newline < 0) return;
        const line = buffer.slice(0, newline).trim();
        try {
          const parsed = JSON.parse(line) as VoiceTranscribeResult;
          if (typeof parsed?.ok !== "boolean") {
            finish({ ok: false, error: "ASR worker returned an invalid response" });
            return;
          }
          finish(parsed);
        } catch {
          finish({ ok: false, error: "ASR worker returned invalid JSON" });
        }
      };
      child.stdout.on("data", onData);
      child.once("exit", () => {
        this.child = null;
        finish({ ok: false, error: "ASR worker exited before answering." });
      });
      try {
        child.stdin.write(`${JSON.stringify(payload)}\n`);
      } catch {
        finish({ ok: false, error: "Could not send audio to the local speech worker." });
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
        JARVIS_WHISPER_MODEL_DIR: path.join(this.repoRoot, "..", "voice-models", "faster-whisper-small")
      },
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true
    }) as ChildProcessWithoutNullStreams;
    child.stderr.on("data", () => undefined);
    this.child = child;
    return child;
  }
}
