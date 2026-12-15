import { describe, expect, it } from "vitest";
import { validatedClipboardText } from "../../src/main/clipboard";

describe("native clipboard boundary", () => {
  it("accepts plain text and rejects non-text or oversized payloads", () => {
    expect(validatedClipboardText("local code")).toBe("local code");
    expect(() => validatedClipboardText({ text: "not allowed" })).toThrow(/invalid/i);
    expect(() => validatedClipboardText("x".repeat(2 * 1024 * 1024 + 1))).toThrow(/2 MiB/i);
  });
});
