import { describe, expect, it, vi } from "vitest";
import { saveConversationExport } from "../../src/main/save-export";

describe("native conversation export", () => {
  it("returns a path-free renderer result when the native write fails", async () => {
    const privatePath = "C:\\Users\\person\\Private Folder\\conversation.json";
    const log = vi.fn();
    const result = await saveConversationExport(
      { conversation: { title: "Conversation" }, messages: [] },
      async () => privatePath,
      () => { throw new Error(`access denied: ${privatePath}`); },
      log
    );

    expect(result).toEqual({ saved: false, error: "Unable to save conversation export" });
    expect(JSON.stringify(result)).not.toContain(privatePath);
    expect(log).toHaveBeenCalledWith(expect.any(Error));
  });

  it("distinguishes cancel from successful native save without returning a path", async () => {
    const write = vi.fn();
    await expect(saveConversationExport({}, async () => null, write, vi.fn())).resolves.toEqual({ saved: false });
    const saved = await saveConversationExport({ kept: true }, async () => "C:\\chosen.json", write, vi.fn());
    expect(saved).toEqual({ saved: true });
    expect(write).toHaveBeenCalledWith("C:\\chosen.json", expect.stringContaining('"kept": true'));
  });
});
