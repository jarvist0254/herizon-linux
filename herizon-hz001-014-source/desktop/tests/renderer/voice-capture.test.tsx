import { describe, expect, it } from "vitest";
import { downsampleTo16k, mergePcm, MAX_UTTERANCE_MS, MAX_UTTERANCE_SAMPLES, pcm16ToBase64, rmsLevel, VOICE_SILENCE_MS } from "../../src/renderer/features/presence/useVoiceCapture";

describe("voice capture helpers", () => {
  it("downsamples PCM to 16 kHz int16 without retaining a file path", () => {
    const input = Float32Array.from({ length: 4800 }, (_, index) => (index % 20) / 20);
    const pcm = downsampleTo16k(input, 48000);
    expect(pcm.length).toBe(1600);
    expect(pcm16ToBase64(pcm).length).toBeGreaterThan(8);
    expect(rmsLevel(input)).toBeGreaterThan(0);
    expect(rmsLevel(new Float32Array(8))).toBe(0);
    expect(VOICE_SILENCE_MS).toBeGreaterThanOrEqual(1600);
    expect(MAX_UTTERANCE_MS).toBeLessThan(20_000);
    const oversize = [new Int16Array(MAX_UTTERANCE_SAMPLES + 8000)];
    expect(mergePcm(oversize).length).toBe(MAX_UTTERANCE_SAMPLES);
    expect(mergePcm(oversize).length * 2).toBeLessThan(16000 * 2 * 20);
  });
});
