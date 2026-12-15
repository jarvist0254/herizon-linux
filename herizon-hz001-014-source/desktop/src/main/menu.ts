import type { NativeCommand } from "../shared/contracts";
export type { NativeCommand } from "../shared/contracts";

export interface NativeMenuItem {
  label?: string;
  role?: string;
  type?: "separator";
  accelerator?: string;
  enabled?: boolean;
  submenu?: NativeMenuItem[];
  click?(): void;
}

export function buildApplicationMenu(send: (command: NativeCommand) => void,
  about: { version: string }): NativeMenuItem[] {
  return [
    { label: "File", submenu: [
      { label: "New chat", accelerator: "CmdOrCtrl+N", click: () => send("new-chat") },
      { label: "Search conversations", accelerator: "CmdOrCtrl+K", click: () => send("focus-search") },
      { label: "Choose model", accelerator: "CmdOrCtrl+Shift+M", click: () => send("focus-model") },
      { type: "separator" }, { role: "quit" }
    ] },
    { label: "Edit", submenu: [
      { role: "undo" }, { role: "redo" }, { type: "separator" }, { role: "cut" },
      { role: "copy" }, { role: "paste" }, { role: "selectAll" }
    ] },
    { label: "View", submenu: [
      { role: "reload" }, { role: "forceReload" }, { role: "toggleDevTools" }, { type: "separator" },
      { role: "resetZoom" }, { role: "zoomIn" }, { role: "zoomOut" }, { type: "separator" }, { role: "togglefullscreen" }
    ] },
    { label: "Help", submenu: [
      { label: `About Local Intelligence ${about.version}`, enabled: false }
    ] }
  ];
}
