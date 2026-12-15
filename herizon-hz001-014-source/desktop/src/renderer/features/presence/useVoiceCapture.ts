import { useCallback, useEffect, useRef, useState } from "react";

export type VoiceCaptureStatus = "idle" | "listening" | "transcribing" | "error";

export type VoiceCaptureSnapshot = {
  micOn: boolean;
  status: VoiceCaptureStatus;
  level: number;
  heard: string;
  error: string;
  capturedMs: number;
};

const TARGET_RATE = 16000;
export const VOICE_SILENCE_MS = 1800;
const MIN_SPEECH_MS = 400;
export const MAX_UTTERANCE_MS = 16_000;
export const MAX_UTTERANCE_SAMPLES = TARGET_RATE * 18;
const SPEECH_ON_RMS = 0.02;
const SPEECH_OFF_RMS = 0.01;

export function rmsLevel(samples: Float32Array): number {
  if (samples.length === 0) return 0;
  let mean = 0;
  for (let i = 0; i < samples.length; i += 1) mean += samples[i] ?? 0;
  mean /= samples.length;
  let sum = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const value = (samples[i] ?? 0) - mean;
    sum += value * value;
  }
  return Math.sqrt(sum / samples.length);
}

export function mergePcm(chunks: Int16Array[], maxSamples = MAX_UTTERANCE_SAMPLES): Int16Array {
  const total = chunks.reduce((sum, part) => sum + part.length, 0);
  const keep = Math.min(total, maxSamples);
  const merged = new Int16Array(keep);
  let remaining = keep;
  let offset = 0;
  for (const part of chunks) {
    if (remaining <= 0) break;
    const take = Math.min(part.length, remaining);
    merged.set(part.subarray(0, take), offset);
    offset += take;
    remaining -= take;
  }
  return merged;
}

export function downsampleTo16k(input: Float32Array, fromRate: number): Int16Array {
  const rate = fromRate > 0 ? fromRate : TARGET_RATE;
  const ratio = rate / TARGET_RATE;
  const length = Math.max(1, Math.floor(input.length / ratio));
  const output = new Int16Array(length);
  for (let i = 0; i < length; i += 1) {
    const sample = input[Math.min(input.length - 1, Math.floor(i * ratio))] ?? 0;
    const clipped = Math.max(-1, Math.min(1, sample));
    output[i] = clipped < 0 ? Math.round(clipped * 0x8000) : Math.round(clipped * 0x7fff);
  }
  return output;
}

export function pcm16ToBase64(pcm: Int16Array): string {
  const bytes = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength);
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
  }
  return btoa(binary);
}

export function useVoiceCapture(options: {
  onTranscript?: (text: string) => void | Promise<void>;
} = {}): VoiceCaptureSnapshot & { toggleMic(): void } {
  const [micOn, setMicOn] = useState(false);
  const [status, setStatus] = useState<VoiceCaptureStatus>("idle");
  const [level, setLevel] = useState(0);
  const [heard, setHeard] = useState("");
  const [error, setError] = useState("");
  const [capturedMs, setCapturedMs] = useState(0);
  const onTranscriptRef = useRef(options.onTranscript);
  onTranscriptRef.current = options.onTranscript;
  const sessionRef = useRef<{ stop(): void; flush(force?: boolean): Promise<void> } | null>(null);
  const micOnRef = useRef(false);
  const ttsPlayingRef = useRef(false);
  const ownerStopRef = useRef<(() => void) | null>(null);

  const stop = useCallback(() => {
    sessionRef.current?.stop();
    sessionRef.current = null;
    micOnRef.current = false;
    setMicOn(false);
    setStatus("idle");
    setLevel(0);
    setCapturedMs(0);
    void window.localIntelligence?.voice?.setListening?.(false);
  }, []);

  useEffect(() => () => stop(), [stop]);
  useEffect(() => {
    const offSpeaking = window.localIntelligence?.voice?.onSpeaking?.((payload) => {
      ttsPlayingRef.current = Boolean(payload?.active);
    });
    const offListening = window.localIntelligence?.voice?.onListening?.((payload) => {
      if (payload?.listening && payload.ownerId && micOnRef.current && ownerStopRef.current) {
        ownerStopRef.current();
      }
    });
    return () => {
      offSpeaking?.();
      offListening?.();
    };
  }, []);

  const startCapture = useCallback(async () => {
    const voice = window.localIntelligence?.voice;
    if (!voice) {
      micOnRef.current = true;
      setMicOn(true);
      setStatus("listening");
      setError("");
      return;
    }
    const probe = await voice.probe();
    if (!probe.ok) {
      setError(probe.error ?? probe.reason ?? "Local speech is not ready.");
      setStatus("error");
      setMicOn(false);
      micOnRef.current = false;
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      setError("This window cannot open the microphone.");
      setStatus("error");
      return;
    }
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const AudioContextCtor = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const context = new AudioContextCtor();
    if (context.state === "suspended") await context.resume();
    const source = context.createMediaStreamSource(stream);
    const analyser = context.createAnalyser();
    analyser.fftSize = 2048;
    source.connect(analyser);

    const chunks: Int16Array[] = [];
    let speaking = false;
    let speechMs = 0;
    let silenceMs = 0;
    let noiseRms = 0.004;
    let transcribing = false;
    let stopped = false;

    const ingest = (input: Float32Array, sampleRate: number) => {
      if (stopped || transcribing) return;
      if (ttsPlayingRef.current) {
        chunks.length = 0;
        speaking = false;
        speechMs = 0;
        silenceMs = 0;
        return;
      }
      const rms = rmsLevel(input);
      setLevel(rms);
      const frameMs = (input.length / Math.max(1, sampleRate)) * 1000;
      const pcm = downsampleTo16k(input, sampleRate);
      const speechOn = Math.min(0.08, Math.max(SPEECH_ON_RMS, noiseRms * 4));
      const speechOff = Math.min(0.045, Math.max(SPEECH_OFF_RMS, noiseRms * 2.2));
      if (!speaking && rms < speechOn) {
        noiseRms = noiseRms * 0.95 + rms * 0.05;
        return;
      }
      if (rms >= speechOn || (speaking && rms >= speechOff)) {
        if (!speaking) setError("");
        speaking = true;
        speechMs += frameMs;
        silenceMs = 0;
        chunks.push(pcm);
      } else if (speaking) {
        chunks.push(pcm);
        silenceMs += frameMs;
        if (silenceMs >= VOICE_SILENCE_MS && speechMs >= MIN_SPEECH_MS) void flush();
      }
      const heldMs = chunks.reduce((sum, part) => sum + (part.length / TARGET_RATE) * 1000, 0);
      setCapturedMs(heldMs);
      if (speaking && heldMs >= MAX_UTTERANCE_MS) void flush();
    };

    const flush = async (force = false) => {
      if (transcribing || stopped) return;
      if (!force && !micOnRef.current) return;
      const total = chunks.reduce((sum, part) => sum + part.length, 0);
      if (total < Math.floor(TARGET_RATE * (MIN_SPEECH_MS / 1000))) {
        chunks.length = 0;
        speaking = false;
        speechMs = 0;
        silenceMs = 0;
        return;
      }
      const merged = mergePcm(chunks);
      chunks.length = 0;
      speaking = false;
      speechMs = 0;
      silenceMs = 0;
      setCapturedMs(0);
      transcribing = true;
      setStatus("transcribing");
      try {
        const result = await window.localIntelligence.voice.transcribe({
          pcm16leBase64: pcm16ToBase64(merged),
          sampleRateHz: TARGET_RATE
        });
        if (!result.ok) {
          setError(result.error ?? "Transcription failed.");
          if (micOnRef.current) setStatus("listening");
          return;
        }
        const text = (result.text ?? "").trim();
        if (!text) {
          setHeard("");
          setError("I didn't catch that. Type below, or speak a little louder.");
          if (micOnRef.current) setStatus("listening");
          return;
        }
        setHeard(text);
        setError("");
        if (micOnRef.current) setStatus("listening");
        await onTranscriptRef.current?.(text);
      } finally {
        transcribing = false;
        if (micOnRef.current && !stopped) setStatus("listening");
      }
    };

    const domain = new Uint8Array(analyser.fftSize);
    const poll = window.setInterval(() => {
      if (stopped || transcribing) return;
      analyser.getByteTimeDomainData(domain);
      const input = new Float32Array(domain.length);
      for (let i = 0; i < domain.length; i += 1) input[i] = ((domain[i] ?? 128) - 128) / 128;
      ingest(input, context.sampleRate || 48000);
    }, 40);

    sessionRef.current = {
      async flush(force = false) { await flush(force); },
      stop() {
        stopped = true;
        window.clearInterval(poll);
        try { source.disconnect(); } catch { /* ignore */ }
        stream.getTracks().forEach((track) => track.stop());
        void context.close();
      }
    };
    micOnRef.current = true;
    setMicOn(true);
    setStatus("listening");
    setError("");
    void window.localIntelligence?.voice?.setListening?.(true);
    ownerStopRef.current = () => {
      if (!micOnRef.current) return;
      void (async () => {
        await sessionRef.current?.flush(true);
        stop();
      })();
    };
  }, [stop]);

  const toggleMic = useCallback(() => {
    if (micOnRef.current) {
      const session = sessionRef.current;
      void (async () => {
        await session?.flush(true);
        void window.localIntelligence?.voice?.setListening?.(false);
        stop();
      })();
      return;
    }
    void startCapture().catch((cause) => {
      const detail = cause instanceof Error ? cause.message : "Microphone permission was denied.";
      setError(detail);
      setStatus("error");
      setMicOn(false);
      micOnRef.current = false;
    });
  }, [startCapture, stop]);

  return { micOn, status, level, heard, error, capturedMs, toggleMic };
}
