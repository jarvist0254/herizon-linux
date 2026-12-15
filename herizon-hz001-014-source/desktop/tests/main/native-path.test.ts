import path from "node:path";
import { describe, expect, it } from "vitest";
import { isPathInsideRoot, toNativeWindowsPath } from "../../src/main/native-path";

describe("native desktop paths", () => {
  it("maps WSL Desktop paths to Windows paths and keeps Desktop scope", () => {
    expect(toNativeWindowsPath("/mnt/c/Users/user/Desktop/Resume_Jarvis_2026_Updated.pdf"))
      .toBe("C:\\Users\\user\\Desktop\\Resume_Jarvis_2026_Updated.pdf");
    const desktop = "C:\\Users\\user\\Desktop";
    expect(isPathInsideRoot(desktop, path.join(desktop, "Resume.pdf"))).toBe(true);
    expect(isPathInsideRoot(desktop, "C:\\Windows\\System32\\notepad.exe")).toBe(false);
  });
});
