import { describe, expect, it } from "vitest";
import { desktopFindQuery, formatDesktopFindEvidence, formatOpenReceipt, isAffirmative, wantsAdobeReopen, wantsOsOpen, wantsReadIntoChat, wantsQragRetrieval } from "../../src/renderer/features/chat/retrievalIntent";

describe("retrieval intent", () => {
  it("turns desktop/QRAG file questions into retrieval instead of a capability refusal", () => {
    expect(wantsQragRetrieval("/ask Explain the project")).toBe(true);
    expect(wantsQragRetrieval("Use the QRAG system and find all resumes on the desktop")).toBe(true);
    expect(wantsQragRetrieval("find all resumes on the desktop and open the newest")).toBe(true);
    expect(wantsQragRetrieval("Hey, how are you doing?")).toBe(false);
    expect(desktopFindQuery("find all resumes on the desktop")).toBe("resume");
    expect(desktopFindQuery("Hey, how are you doing?")).toBeNull();
    expect(isAffirmative("yes")).toBe(true);
    expect(wantsOsOpen("open it in adobe")).toBe(true);
    expect(wantsAdobeReopen("I asked for the resume in adobe, but I got it open in pie chart")).toBe(true);
    expect(wantsAdobeReopen("it opened in pycharm")).toBe(true);
    expect(wantsReadIntoChat("put the text in the chat")).toBe(true);
    expect(wantsOsOpen("Hey, how are you doing?")).toBe(false);
    expect(formatOpenReceipt({ ok: true, path: "C:\\\\Users\\\\user\\\\Desktop\\\\Resume.pdf", app: "adobe" })).toMatch(/OPENED/i);
    expect(formatOpenReceipt({ ok: true, path: "C:\\\\Users\\\\user\\\\Desktop\\\\Resume.pdf", app: "adobe" })).toMatch(/Adobe/i);
    expect(formatOpenReceipt({ ok: true, path: "C:\\\\Users\\\\user\\\\Desktop\\\\Resume.pdf", app: "adobe" })).toMatch(/Do NOT read/i);
    const evidence = formatDesktopFindEvidence({
      truth: "CONFIRMED",
      hits: [
        { path: "C:\\\\Users\\\\user\\\\Desktop\\\\old-resume.pdf", bytes: 10, mtime: 1 },
        { path: "C:\\\\Users\\\\user\\\\Desktop\\\\new-resume.pdf", bytes: 20, mtime: 9 }
      ]
    });
    expect(evidence).toMatch(/new-resume\.pdf/);
    expect(evidence.indexOf("new-resume.pdf")).toBeLessThan(evidence.indexOf("old-resume.pdf"));
    expect(evidence).toMatch(/Adobe Acrobat\/Reader/i);
  });
});
