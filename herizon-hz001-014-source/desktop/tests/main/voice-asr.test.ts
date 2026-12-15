import { describe, expect, it } from "vitest";
import { MAX_BASE64_CHARS, validateTranscribeInput } from "../../src/main/voice-asr";

describe("voice ASR IPC bounds", () => {
  it("accepts bounded 16 kHz PCM and refuses everything else", () => {
    const pcm16leBase64 = Buffer.alloc(3200, 1).toString("base64");
    expect(validateTranscribeInput({ pcm16leBase64, sampleRateHz: 16000 })).toEqual({
      ok: true,
      value: { pcm16leBase64, sampleRateHz: 16000 }
    });
    expect(validateTranscribeInput({ pcm16leBase64, sampleRateHz: 44100 }).ok).toBe(false);
    expect(validateTranscribeInput({ pcm16leBase64: "%%%", sampleRateHz: 16000 }).ok).toBe(false);
    expect(validateTranscribeInput({ pcm16leBase64: "aaa", sampleRateHz: 16000 }).ok).toBe(false);
    expect(validateTranscribeInput(null).ok).toBe(false);
    expect(validateTranscribeInput({
      pcm16leBase64: "A".repeat(MAX_BASE64_CHARS + 1),
      sampleRateHz: 16000
    }).ok).toBe(false);
  });
});
