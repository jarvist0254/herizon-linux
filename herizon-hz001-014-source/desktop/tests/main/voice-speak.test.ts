import { describe, expect, it } from "vitest";
import { splitTeamUtterances } from "../../src/shared/teamSpeech";
import { buildSapiScript, clampSpokenWords, looksLikePromptEcho, sanitizeSpeakText, softenUnspeakable, spokenScript, stripMarkupForSpeech, VoiceTtsClient } from "../../src/main/voice-speak";

describe("Windows spoken replies", () => {
  it("bounds and escapes speech text for SAPI", () => {
    expect(sanitizeSpeakText("").ok).toBe(false);
    expect(sanitizeSpeakText("  Hello there.  ")).toEqual({ ok: true, text: "Hello there." });
    expect(buildSapiScript("It's ready")).toContain("It''s ready");
    expect(buildSapiScript("Hello")).toContain("System.Speech");
    expect(buildSapiScript("Hello")).toContain("$speak.Rate = 4");
  });

  it("does not speak markdown asterisks and keeps long answers short for audio only", () => {
    expect(stripMarkupForSpeech("Use **bold** and *italic* and `code`.")).toBe("Use bold and italic and.");
    expect(stripMarkupForSpeech("* item one\n* item two")).toBe("item one item two");
    const words = Array.from({ length: 260 }, (_, index) => `word${index}`).join(" ");
    const spoken = spokenScript(`**Note:** ${words}`);
    expect(spoken.ok).toBe(true);
    if (spoken.ok) {
      expect(spoken.text.includes("*")).toBe(false);
      const count = spoken.text.split(/\s+/).filter(Boolean).length;
      expect(count).toBeGreaterThanOrEqual(1);
      expect(count).toBeLessThanOrEqual(40);
    }
    expect(clampSpokenWords("Short reply.")).toBe("Short reply.");
    expect(splitTeamUtterances("Herizon Lead: Hi.\n\nHerizon Reviewer: Looks good.").map((part) => part.role))
      .toEqual(["lead", "review"]);
    expect(splitTeamUtterances("Herizon Reviewer: Herizon Reviewer, what's going on.").map((part) => part.text))
      .toEqual(["what's going on."]);
    const named = spokenScript("Herizon Scout: Herizon Scout found the resume.");
    expect(named.ok).toBe(true);
    if (named.ok) expect(named.text.toLowerCase()).not.toContain("herizon scout");
    expect(looksLikePromptEcho("You are Herizon, the local presence. This chat does not leave the PC. Never say you lack a QRAG system.")).toBe(true);
    const echoed = spokenScript("You are Herizon, the local presence for Local Intelligence. This chat does not leave the PC. Never say you lack a QRAG system.");
    expect(echoed.ok).toBe(true);
    if (echoed.ok) expect(echoed.text).toBe("I am Herizon.");
    expect(softenUnspeakable("See C:\\\\Users\\\\user\\\\Desktop\\\\Resume_Jarvis_2026_Updated.pdf today")).toMatch(/Resume Jarvis/i);
    expect(softenUnspeakable("See C:\\\\Users\\\\user\\\\Desktop\\\\Resume_Jarvis_2026_Updated.pdf today")).not.toMatch(/C:\\\\Users/);
    const repeated = spokenScript("The file opened in Adobe. The file opened in Adobe. The file opened in Adobe.");
    expect(repeated.ok).toBe(true);
    if (repeated.ok) expect(repeated.text.toLowerCase().split("the file opened in adobe").length - 1).toBe(1);
    const withCode = spokenScript(
      "Recursion is slow because each call branches. Consider memoization.\n\n```python\ndef fibonacci(n, memo={}):\n    if n in memo:\n        return memo[n]\n    return fibonacci(n-1, memo) + fibonacci(n-2, memo)\n```\nThis version is linear."
    );
    expect(withCode.ok).toBe(true);
    if (withCode.ok) {
      expect(withCode.text.toLowerCase()).not.toMatch(/def fibonacci|memo\[|n-1|details in the chat/);
      expect(withCode.text.toLowerCase()).toMatch(/recursion|memoization|linear/);
    }
  });

  it("text mode skips playback and stop is safe", async () => {
    const client = new VoiceTtsClient({ spawnImpl: (() => { throw new Error("must not spawn"); }) as never });
    expect(client.setVoiceOutput(false)).toEqual({ ok: true, enabled: false });
    await expect(client.speak("Hello there.")).resolves.toEqual({ ok: true, engine: "text" });
    expect(client.stop()).toEqual({ ok: true });
    expect(client.setVoiceOutput(true).enabled).toBe(true);
  });

  it("stop talking does not let the same reply start again", async () => {
    const spawnImpl = vi.fn().mockReturnValue({ unref: vi.fn(), kill: vi.fn(), pid: 4321, stdin: { write: vi.fn(), end: vi.fn() }, stdout: { on: vi.fn(), off: vi.fn() }, stderr: { on: vi.fn() }, once: vi.fn() });
    const client = new VoiceTtsClient({ spawnImpl: spawnImpl as never });
    client.setVoiceOutput(true);
    expect(client.stop()).toEqual({ ok: true });
    await expect(client.speak("The resume is open in Adobe Acrobat.")).resolves.toEqual({ ok: true, engine: "stopped" });
    expect(client.arm()).toEqual({ ok: true });
  });
});
