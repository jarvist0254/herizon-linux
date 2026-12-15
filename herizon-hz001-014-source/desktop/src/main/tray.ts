import type { NativeMenuItem } from "./menu";

export interface TrayActions { show(): void; hideToTray(): void; newChat(): void; quit(): void }

export function buildTrayMenu(status: string, actions: TrayActions): NativeMenuItem[] {
  return [
    { label: "Show Local Intelligence", click: actions.show },
    { label: "Hide to tray", click: actions.hideToTray },
    { label: "New chat", click: actions.newChat },
    { label: `Gateway: ${status}`, enabled: false },
    { type: "separator" },
    { label: "Quit", click: actions.quit }
  ];
}
