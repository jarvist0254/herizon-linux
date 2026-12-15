import { describe, expect, it, vi } from "vitest";
import { projectAttachment, uploadNativeFiles } from "../../src/main/attachment-upload";

describe("main-owned attachment upload", () => {
  it("removes native and storage paths from renderer metadata", () => {
    expect(projectAttachment({ id: "a", original_name: "notes.md", mime_type: "text/markdown",
      size_bytes: 12, kind: "text", extraction_status: "extracted",
      relative_path: "blobs/secret", sha256: "digest", conversation_id: "c", message_id: null })).toEqual({
      id: "a", name: "notes.md", mimeType: "text/markdown", size: 12,
      kind: "text", status: "ready", extractionStatus: "extracted"
    });
  });

  it("uploads selected bytes without returning the selected native path", async () => {
    const request = vi.fn().mockResolvedValue({ attachment: { id: "a", original_name: "notes.md",
      mime_type: "text/markdown", size_bytes: 5, kind: "text", extraction_status: "extracted",
      relative_path: "blobs/private" } });
    const results = await uploadNativeFiles("conversation", ["C:\\private\\notes.md"], {
      read: () => Buffer.from("hello"), size: () => 5, request, log: vi.fn()
    });
    expect(request).toHaveBeenCalledWith("/v1/conversations/conversation/attachments", expect.objectContaining({ method: "POST" }));
    expect(JSON.stringify(results)).not.toContain("C:\\private");
    expect(results[0]).toMatchObject({ ok: true, attachment: { id: "a", name: "notes.md" } });
  });

  it("refuses oversized selection before reading or uploading", async () => {
    const read = vi.fn(); const request = vi.fn();
    const results = await uploadNativeFiles("conversation", ["C:\\private\\large.pdf"], {
      read, size: () => 21 * 1024 * 1024, request, log: vi.fn()
    });
    expect(read).not.toHaveBeenCalled(); expect(request).not.toHaveBeenCalled();
    expect(results[0]).toEqual({ ok: false, name: "large.pdf", error: "Attachment exceeds the 20 MiB limit" });
  });

  it("refuses a file that grows beyond its stat size before encoding or upload", async () => {
    const request = vi.fn();
    const results = await uploadNativeFiles("conversation", ["C:\\private\\growing.pdf"], {
      read: () => Buffer.alloc(21 * 1024 * 1024), size: () => 1, request, log: vi.fn()
    });
    expect(request).not.toHaveBeenCalled();
    expect(results).toEqual([{ ok: false, name: "growing.pdf", error: "Attachment exceeds the 20 MiB limit" }]);
  });

  it("contains native stat failures without crossing the selected path", async () => {
    const log = vi.fn();
    const results = await uploadNativeFiles("conversation", ["C:\\private\\missing.md"], {
      read: vi.fn(), size: () => { throw new Error("ENOENT C:\\private\\missing.md"); },
      request: vi.fn(), log
    });
    expect(results).toEqual([{ ok: false, name: "missing.md", error: "Unable to inspect selected attachment" }]);
    expect(JSON.stringify(results)).not.toContain("C:\\private");
    expect(log).toHaveBeenCalled();
  });
});
