import { describe, expect, it, vi } from "vitest";
import { isPdfPath, openDesktopDocument, resolveAdobeExecutable } from "../../src/main/open-desktop-file";

describe("desktop file open", () => {
  it("opens PDFs with Adobe Acrobat, never the default handler", async () => {
    const adobe = "C:\\Program Files\\Adobe\\Acrobat DC\\Acrobat\\Acrobat.exe";
    const resume = "C:\\Users\\user\\Desktop\\Jarvis-resume.pdf";
    const spawnImpl = vi.fn().mockReturnValue({ unref: vi.fn() });
    const openPath = vi.fn().mockResolvedValue("");
    const result = await openDesktopDocument({
      nativePath: resume,
      openPath,
      exists: (candidate) => candidate === adobe,
      spawnImpl: spawnImpl as never,
      env: { ProgramFiles: "C:\\Program Files" }
    });
    expect(isPdfPath(resume)).toBe(true);
    expect(resolveAdobeExecutable((candidate) => candidate === adobe, { ProgramFiles: "C:\\Program Files" }))
      .toBe(adobe);
    expect(spawnImpl).toHaveBeenCalledWith(
      "cmd.exe",
      ["/d", "/s", "/c", `start "" "${adobe}" "${resume}"`],
      expect.objectContaining({ detached: true, windowsVerbatimArguments: true })
    );
    expect(openPath).not.toHaveBeenCalled();
    expect(result).toEqual({ ok: true, path: resume, app: "adobe" });
  });

  it("refuses to open a PDF through the default app when Adobe is missing", async () => {
    const openPath = vi.fn().mockResolvedValue("");
    const result = await openDesktopDocument({
      nativePath: "C:\\Users\\user\\Desktop\\resume.pdf",
      openPath,
      exists: () => false,
      env: { ProgramFiles: "C:\\Program Files" }
    });
    expect(openPath).not.toHaveBeenCalled();
    expect(result.ok).toBe(false);
    expect(result.error).toMatch(/Adobe/i);
  });
});

