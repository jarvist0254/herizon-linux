import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { DEFAULT_WINDOW_BOUNDS, readWindowState } from "../../src/main/window-state";

describe("window state", () => {
  it("maximizes on first launch and when restoring a legacy bounds-only file", () => {
    const dir = mkdtempSync(path.join(tmpdir(), "herizon-window-"));
    expect(readWindowState(path.join(dir, "missing.json"))).toEqual({
      bounds: DEFAULT_WINDOW_BOUNDS,
      maximized: true
    });
    const legacy = path.join(dir, "legacy.json");
    writeFileSync(legacy, JSON.stringify({ x: 10, y: 20, width: 1280, height: 800 }));
    expect(readWindowState(legacy)).toEqual({
      bounds: { x: 10, y: 20, width: 1280, height: 800 },
      maximized: true
    });
    const modern = path.join(dir, "modern.json");
    writeFileSync(modern, JSON.stringify({
      bounds: { x: 12, y: 24, width: 1100, height: 700 },
      maximized: false
    }));
    expect(readWindowState(modern).maximized).toBe(false);
  });
});
