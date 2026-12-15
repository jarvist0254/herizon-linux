import { readFileSync, writeFileSync } from "node:fs";
import type { BrowserWindow, Rectangle } from "electron";

export const DEFAULT_WINDOW_BOUNDS: Rectangle = { x: 80, y: 60, width: 1280, height: 820 };

export type SavedWindowState = {
  bounds: Rectangle;
  maximized: boolean;
};

function isBounds(value: Partial<Rectangle> | undefined): value is Rectangle {
  return !!value
    && [value.x, value.y, value.width, value.height].every(Number.isFinite)
    && (value.width ?? 0) >= 960
    && (value.height ?? 0) >= 660;
}

export function readWindowState(path: string): SavedWindowState {
  try {
    const value = JSON.parse(readFileSync(path, "utf8")) as Partial<Rectangle> & { bounds?: Partial<Rectangle>; maximized?: unknown };
    if (value && typeof value === "object" && "bounds" in value) {
      return {
        bounds: isBounds(value.bounds) ? value.bounds : DEFAULT_WINDOW_BOUNDS,
        maximized: value.maximized !== false
      };
    }
    if (isBounds(value)) return { bounds: value, maximized: true };
  } catch { /* first launch */ }
  return { bounds: DEFAULT_WINDOW_BOUNDS, maximized: true };
}

export function readWindowBounds(path: string): Rectangle {
  return readWindowState(path).bounds;
}

export function persistWindowBounds(window: BrowserWindow, path: string): void {
  if (window.isMinimized()) return;
  const maximized = window.isMaximized();
  const bounds = typeof window.getNormalBounds === "function" ? window.getNormalBounds() : window.getBounds();
  writeFileSync(path, JSON.stringify({ bounds, maximized }), { encoding: "utf8", mode: 0o600 });
}
