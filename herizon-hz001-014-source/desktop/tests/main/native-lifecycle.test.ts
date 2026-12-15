import path from "node:path";
import { describe, expect, it, vi } from "vitest";
import { buildApplicationMenu, type NativeCommand } from "../../src/main/menu";
import { shouldNotifyCompletion } from "../../src/main/notifications";
import { supervisorLaunchSpec } from "../../src/main/supervisor";
import { buildTrayMenu } from "../../src/main/tray";

describe("native lifecycle contracts", () => {
  it("builds fixed application commands and standard native roles", () => {
    const sent: NativeCommand[] = [];
    const template = buildApplicationMenu((command) => sent.push(command), { version: "0.1.0" });
    expect(template.map((item) => item.label)).toEqual(["File", "Edit", "View", "Help"]);
    const labels = JSON.stringify(template);
    for (const expected of ["New chat", "Search conversations", "Choose model", "About Local Intelligence"]) expect(labels).toContain(expected);
    const file = template[0].submenu as Array<{ label?: string; click?(): void }>;
    file.find((item) => item.label === "New chat")?.click?.();
    expect(sent).toEqual(["new-chat"]);
    expect(labels).not.toContain("load model");
    expect(labels).not.toContain("stop inference");
  });

  it("builds a tray with status but no model-residency action", () => {
    const actions = { show: vi.fn(), hideToTray: vi.fn(), newChat: vi.fn(), quit: vi.fn() };
    const template = buildTrayMenu("Online · qwen", actions);
    expect(template.map((item) => item.label)).toEqual(["Show Local Intelligence", "Hide to tray", "New chat", "Gateway: Online · qwen", undefined, "Quit"]);
    expect(template[3].enabled).toBe(false);
    expect(JSON.stringify(template)).not.toMatch(/load|unload|stop local/i);
  });

  it("notifies only a long completed response while the window is unfocused", () => {
    expect(shouldNotifyCompletion({ enabled: true, supported: true, focused: false, elapsedMs: 45_000, thresholdMs: 30_000 })).toBe(true);
    expect(shouldNotifyCompletion({ enabled: true, supported: true, focused: true, elapsedMs: 45_000, thresholdMs: 30_000 })).toBe(false);
    expect(shouldNotifyCompletion({ enabled: false, supported: true, focused: false, elapsedMs: 45_000, thresholdMs: 30_000 })).toBe(false);
    expect(shouldNotifyCompletion({ enabled: true, supported: true, focused: false, elapsedMs: 2_000, thresholdMs: 30_000 })).toBe(false);
  });

  it("constructs a hidden fixed PowerShell supervisor launch without starting it", () => {
    const script = path.join("C:\\Program Files", "Local Intelligence", "resources", "start_local_inference_gateway.ps1");
    expect(supervisorLaunchSpec(script)).toEqual({ command: "powershell.exe",
      args: ["-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script],
      options: { windowsHide: true, detached: true, stdio: "ignore" } });
  });
});
