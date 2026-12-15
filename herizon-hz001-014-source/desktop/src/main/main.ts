import { app, BrowserWindow, clipboard, dialog, ipcMain, Menu, Notification, screen, session, shell, Tray, type IpcMainInvokeEvent, type MenuItemConstructorOptions } from "electron";
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import path from "node:path";
import type { AttachmentUploadInput, AttachmentUploadResult, GenerationEvent, JsonObject, NativeCommand, PresenceDisplayInfo, PresenceDisplaysRequest, PresenceDisplaysResult } from "../shared/contracts";
import { attachmentRefusal, mimeForName, projectAttachment, uploadNativeFiles } from "./attachment-upload";
import { GatewayClient } from "./gateway-client";
import { authorizedTaskIpcRequest, authorizedTaskImportIpcRequest, operatorIpcRequest } from "./operator-ipc";
import { projectGenerationEvent } from "./generation-stream";
import { browserWindowOptions, isAllowedExternalUrl, resolveGatewayTokenPath } from "./security";
import { isPathInsideRoot, toNativeWindowsPath } from "./native-path";
import { openDesktopDocument } from "./open-desktop-file";
import { saveConversationExport } from "./save-export";
import { persistWindowBounds, readWindowState } from "./window-state";
import { buildApplicationMenu } from "./menu";
import { shouldNotifyCompletion } from "./notifications";
import { launchGatewaySupervisor, resolveSupervisorScript } from "./supervisor";
import { buildTrayMenu } from "./tray";
import { validatedClipboardText } from "./clipboard";
import { resolveIsolatedE2EConfig } from "./e2e-config";
import { VoiceAsrClient } from "./voice-asr";
import { sanitizeSpeakText, VoiceTtsClient } from "./voice-speak";
import { WindowsActionService } from "./windows-action-service";
import { gatewayFromProvider, WindowsFileTransactionService } from "./windows-file-transaction-service";

const appDataPath = app.getPath("appData");
const e2eConfig = resolveIsolatedE2EConfig({ appDataPath, env: process.env, isPackaged: app.isPackaged });
const e2eMode = e2eConfig !== null;
const appUserModelId = e2eConfig !== null && app.isPackaged
  ? "com.jeherizon.localintelligence.disposableacceptance"
  : "com.jeherizon.localintelligence";
app.setPath("userData", e2eConfig?.userData ?? path.join(app.getPath("appData"), "Local Intelligence"));
app.disableHardwareAcceleration();
if (process.platform === "win32") {
  app.setAppUserModelId(appUserModelId);
}

let mainWindow: BrowserWindow | null = null;
let presenceWindow: BrowserWindow | null = null;
let microWindow: BrowserWindow | null = null;
let tray: Tray | null = null;
let quitting = false;
let suppressPresenceDock = false;
let micOwnerId: number | null = null;
const voiceAsr = new VoiceAsrClient();
const voiceTts = new VoiceTtsClient();

function broadcastToRenderers(channel: string, payload: unknown, exceptId?: number): void {
  for (const window of [mainWindow, presenceWindow, microWindow]) {
    if (window && !window.isDestroyed() && window.webContents.id !== exceptId) {
      window.webContents.send(channel, payload);
    }
  }
}
const singleInstance = app.requestSingleInstanceLock();
if (!singleInstance) app.quit();

function encodeId(id: unknown): string {
  if (typeof id !== "string" || !/^[A-Za-z0-9-]+$/.test(id)) throw new Error("Invalid local identifier");
  return encodeURIComponent(id);
}

function jsonBody(value: unknown): RequestInit {
  return { method: "POST", body: JSON.stringify(value) };
}

function safeExportName(value: unknown): string {
  const title = typeof value === "string" ? value.trim() : "conversation";
  const safe = title.replace(/[<>:"/\\|?*\u0000-\u001F]/g, "-").replace(/[. ]+$/g, "").slice(0, 80);
  return `${safe || "conversation"}.json`;
}

type GatewayProvider = () => GatewayClient;

const streamControllers = new Map<string, AbortController>();

function streamKey(senderId: number, subscriptionId: string): string {
  if (!/^subscription-[0-9]+$/.test(subscriptionId)) throw new Error("Invalid generation subscription");
  return `${senderId}:${subscriptionId}`;
}

function stopWindowStreams(senderId: number): void {
  for (const [key, controller] of streamControllers) {
    if (key.startsWith(`${senderId}:`)) { controller.abort(); streamControllers.delete(key); }
  }
}

function showMainWindow(): void {
  if (!mainWindow) mainWindow = createWindow();
  if (mainWindow.isMinimized()) mainWindow.restore();
  if (process.platform === "win32") mainWindow.setSkipTaskbar(false);
  mainWindow.show(); mainWindow.focus();
}

function hideMainToTray(): { ok: boolean } {
  if (mainWindow && !mainWindow.isDestroyed()) {
    if (process.platform === "win32") mainWindow.setSkipTaskbar(true);
    mainWindow.hide();
  }
  suppressPresenceDock = true;
  try {
    if (presenceWindow && !presenceWindow.isDestroyed()) presenceWindow.close();
  } finally {
    suppressPresenceDock = false;
  }
  openMicroWindow();
  return { ok: true };
}

function sendNativeCommand(command: NativeCommand): void {
  showMainWindow();
  mainWindow?.webContents.send("local-intelligence:app-command", command);
}

function updateTray(status: string): void {
  if (!tray) return;
  const actions = {
    show: showMainWindow,
    hideToTray: () => { hideMainToTray(); },
    newChat: () => sendNativeCommand("new-chat"),
    quit: () => app.quit()
  };
  tray.setContextMenu(Menu.buildFromTemplate(buildTrayMenu(status, actions) as MenuItemConstructorOptions[]));
}

async function uploadRendererAttachment(gateway: GatewayClient, conversationId: string,
  input: AttachmentUploadInput): Promise<AttachmentUploadResult> {
  const name = typeof input?.name === "string" ? path.basename(input.name) : "Attachment";
  if (!input || name !== input.name || typeof input.size !== "number" || input.size < 0 ||
      typeof input.dataBase64 !== "string" || typeof input.mimeType !== "string") {
    return { ok: false, name, error: "Invalid attachment input" };
  }
  const refusal = attachmentRefusal(name, input.size);
  if (refusal) return { ok: false, name, error: refusal };
  if (input.dataBase64.length > 4 * Math.ceil((20 * 1024 * 1024) / 3) ||
      !/^[A-Za-z0-9+/]*={0,2}$/.test(input.dataBase64)) {
    return { ok: false, name, error: "Invalid attachment data" };
  }
  const bytes = Buffer.from(input.dataBase64, "base64");
  if (bytes.length !== input.size) return { ok: false, name, error: "Attachment size does not match its data" };
  try {
    const response = await gateway.request<{ attachment: JsonObject }>(
      `/v1/conversations/${encodeId(conversationId)}/attachments`, jsonBody({
        name, mime_type: mimeForName(name) ?? input.mimeType, data_base64: input.dataBase64
      }));
    return { ok: true, attachment: projectAttachment(response.attachment) };
  } catch (error) {
    console.error("Renderer attachment upload failed", error);
    return { ok: false, name, error: "Attachment upload failed" };
  }
}

const identifyOverlayWindows: BrowserWindow[] = [];

function closeIdentifyOverlays(): void {
  while (identifyOverlayWindows.length) {
    const window = identifyOverlayWindows.pop();
    try { if (window && !window.isDestroyed()) window.close(); } catch { /* ignore */ }
  }
}

function showIdentifyOverlays(displays: PresenceDisplayInfo[]): void {
  closeIdentifyOverlays();
  const overlayDir = path.join(app.getPath("userData"), "presence-identify");
  displays.forEach((display, index) => {
    try {
      const overlay = new BrowserWindow({
        x: display.bounds.x + Math.round(display.bounds.width / 2) - 80,
        y: display.bounds.y + Math.round(display.bounds.height / 2) - 80,
        width: 160,
        height: 160,
        frame: false,
        transparent: true,
        resizable: false,
        movable: false,
        focusable: false,
        skipTaskbar: true,
        alwaysOnTop: true,
        hasShadow: false,
        show: false,
        webPreferences: { nodeIntegration: false, contextIsolation: true, sandbox: true }
      });
      const ordinal = String(index + 1);
      const filePath = path.join(overlayDir, `display-${ordinal}.html`);
      mkdirSync(overlayDir, { recursive: true });
      writeFileSync(filePath, `<!doctype html><html><body style="margin:0;display:grid;place-items:center;height:100vh;background:rgba(11,15,20,.72);color:#5CC8D3;font:700 64px Segoe UI,sans-serif;border-radius:16px;border:2px solid #5CC8D3">${ordinal}</body></html>`, { encoding: "utf8", mode: 0o600 });
      void overlay.loadFile(filePath);
      overlay.once("ready-to-show", () => { if (!overlay.isDestroyed()) overlay.showInactive(); });
      identifyOverlayWindows.push(overlay);
    } catch { /* fail closed per display */ }
  });
  setTimeout(() => closeIdentifyOverlays(), 2500);
}

function enumeratePresenceDisplays(request?: PresenceDisplaysRequest): PresenceDisplaysResult {
  try {
    const all = screen.getAllDisplays();
    if (!Array.isArray(all) || all.length === 0) {
      return { ok: false, displays: [], error: "No displays reported by the operating system." };
    }
    const primaryId = screen.getPrimaryDisplay()?.id;
    const displays: PresenceDisplayInfo[] = all.flatMap((entry, index) => {
      if (!entry || typeof entry.id !== "number" || !entry.bounds) return [];
      const { x, y, width, height } = entry.bounds;
      if (![x, y, width, height].every((value) => typeof value === "number" && Number.isFinite(value))) return [];
      const scaleFactor = typeof entry.scaleFactor === "number" && Number.isFinite(entry.scaleFactor) ? entry.scaleFactor : 1;
      const label = `Display ${index + 1}${entry.id === primaryId ? " (primary)" : ""}`;
      return [{
        id: entry.id,
        label,
        bounds: { x, y, width, height },
        scaleFactor,
        internal: entry.internal === true,
        primary: entry.id === primaryId
      }];
    });
    if (displays.length === 0) {
      return { ok: false, displays: [], error: "Display inventory was empty after validation." };
    }
    if (request?.identify === true) showIdentifyOverlays(displays);
    return { ok: true, displays };
  } catch {
    return { ok: false, displays: [], error: "Display enumeration failed." };
  }
}

function notifyPresenceDocked(): void {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  mainWindow.show();
  mainWindow.focus();
  mainWindow.webContents.send("local-intelligence:presence:docked");
}

function openPresenceWindow(): { ok: boolean } {
  if (presenceWindow && !presenceWindow.isDestroyed()) {
    if (presenceWindow.isMinimized()) presenceWindow.restore();
    presenceWindow.show();
    presenceWindow.focus();
    return { ok: true };
  }
  const preload = path.join(__dirname, "../preload/index.js");
  presenceWindow = new BrowserWindow({
    ...browserWindowOptions(preload),
    width: 720,
    height: 640,
    minWidth: 480,
    minHeight: 520,
    title: "Herizon",
    icon: resolveAppIcon(),
    alwaysOnTop: false,
    skipTaskbar: false,
    frame: true
  });
  applyAppIcon(presenceWindow);
  presenceWindow.setMenuBarVisibility(false);
  presenceWindow.on("closed", () => {
    presenceWindow = null;
    if (!suppressPresenceDock) notifyPresenceDocked();
  });
  void presenceWindow.loadFile(path.join(__dirname, "../renderer/index.html"), { hash: "herizon-float" });
  presenceWindow.once("ready-to-show", () => { if (presenceWindow && !presenceWindow.isDestroyed()) presenceWindow.show(); });
  return { ok: true };
}

function openMicroWindow(): { ok: boolean } {
  if (microWindow && !microWindow.isDestroyed()) {
    if (microWindow.isMinimized()) microWindow.restore();
    microWindow.show();
    microWindow.focus();
    return { ok: true };
  }
  const preload = path.join(__dirname, "../preload/index.js");
  const cursor = screen.getCursorScreenPoint();
  const display = screen.getDisplayNearestPoint(cursor);
  const width = 840;
  const height = 620;
  microWindow = new BrowserWindow({
    ...browserWindowOptions(preload),
    width,
    height,
    minWidth: 420,
    minHeight: 480,
    x: display.workArea.x + Math.max(0, display.workArea.width - width - 24),
    y: display.workArea.y + Math.max(0, display.workArea.height - height - 24),
    title: "Herizon",
    icon: resolveAppIcon(),
    alwaysOnTop: true,
    skipTaskbar: false,
    frame: true,
    autoHideMenuBar: true
  });
  applyAppIcon(microWindow);
  microWindow.setMenuBarVisibility(false);
  microWindow.on("closed", () => {
    microWindow = null;
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("local-intelligence:presence:micro-closed");
    }
  });
  void microWindow.loadFile(path.join(__dirname, "../renderer/index.html"), { hash: "herizon-micro" });
  microWindow.once("ready-to-show", () => { if (microWindow && !microWindow.isDestroyed()) microWindow.show(); });
  return { ok: true };
}

function closePresenceWindow(): { ok: boolean } {
  if (presenceWindow && !presenceWindow.isDestroyed()) {
    presenceWindow.close();
    return { ok: true };
  }
  presenceWindow = null;
  notifyPresenceDocked();
  return { ok: true };
}

function registerIpc(gateway: GatewayProvider): void {
  const actionService = () => new WindowsActionService(gateway());
  let transactionService: WindowsFileTransactionService | null = null;
  const fileTransactionService = () => {
    transactionService ??= new WindowsFileTransactionService(gatewayFromProvider(gateway));
    return transactionService;
  };
  const assertActionSender = (event: IpcMainInvokeEvent) => {
    if (
      !mainWindow
      || mainWindow.isDestroyed()
      || event.sender.id !== mainWindow.webContents.id
      || !event.senderFrame
      || event.senderFrame !== event.senderFrame.top
    ) throw new Error("Desktop action sender is not the trusted main window");
  };
  ipcMain.handle("local-intelligence:presence:displays", (_event, request?: PresenceDisplaysRequest) =>
    enumeratePresenceDisplays(request && typeof request === "object" ? request : undefined));
  ipcMain.handle("local-intelligence:presence:detach", () => openPresenceWindow());
  ipcMain.handle("local-intelligence:presence:attach", () => closePresenceWindow());
  ipcMain.handle("local-intelligence:presence:micro", () => openMicroWindow());
  ipcMain.handle("local-intelligence:presence:hide-to-tray", () => hideMainToTray());
  ipcMain.handle("local-intelligence:presence:show-main", () => {
    showMainWindow();
    return { ok: true };
  });
  ipcMain.handle("local-intelligence:voice:probe", () => voiceAsr.probe());
  ipcMain.handle("local-intelligence:voice:transcribe", (_event, input: unknown) => voiceAsr.transcribe(input));
  ipcMain.handle("local-intelligence:voice:speak", async (_event, input: unknown) => {
    const text = typeof input === "string" ? input : (input && typeof input === "object" && "text" in input ? (input as { text: unknown }).text : "");
    const voice = input && typeof input === "object" && "voice" in input ? (input as { voice?: unknown }).voice : undefined;
    const role = typeof voice === "string" ? voice : undefined;
    const checked = sanitizeSpeakText(text);
    if (!checked.ok) return { ok: false, error: checked.error };
    broadcastToRenderers("local-intelligence:voice:utterance", { text: checked.text, role: role ?? "assistant" });
    const already = voiceTts.isSpeaking();
    if (!already) broadcastToRenderers("local-intelligence:voice:speaking", { active: true });
    try {
      return await voiceTts.speak(checked.text, role);
    } finally {
      if (!voiceTts.isSpeaking()) broadcastToRenderers("local-intelligence:voice:speaking", { active: false });
    }
  });
  ipcMain.handle("local-intelligence:voice:set-listening", (event, on: unknown) => {
    const listening = on === true;
    if (listening) micOwnerId = event.sender.id;
    else if (micOwnerId === event.sender.id) micOwnerId = null;
    const payload = { listening: micOwnerId !== null, ownerId: micOwnerId };
    broadcastToRenderers("local-intelligence:voice:listening", payload, event.sender.id);
    return { ok: true, ...payload };
  });
  ipcMain.handle("local-intelligence:chat:send", (_event, content: unknown, attachmentIds: unknown) => {
    if (typeof content !== "string" || !content.trim()) throw new Error("Invalid chat message");
    const attachments = Array.isArray(attachmentIds) ? attachmentIds.filter((id): id is string => typeof id === "string") : [];
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("local-intelligence:chat:inbound", { content: content.trim(), attachmentIds: attachments });
    }
    return { ok: true };
  });
  ipcMain.handle("local-intelligence:session:publish", (_event, payload: unknown) => {
    if (!payload || typeof payload !== "object") throw new Error("Invalid session payload");
    broadcastToRenderers("local-intelligence:session:event", payload);
    return { ok: true };
  });
  ipcMain.handle("local-intelligence:voice:stop", () => voiceTts.stop());
  ipcMain.handle("local-intelligence:voice:arm", () => voiceTts.arm());
  ipcMain.handle("local-intelligence:voice:output", () => ({ ok: true, enabled: voiceTts.isVoiceOutput() }));
  ipcMain.handle("local-intelligence:voice:set-output", (_event, enabled: unknown) => {
    const result = voiceTts.setVoiceOutput(enabled !== false);
    broadcastToRenderers("local-intelligence:voice:output-changed", { enabled: result.enabled });
    return result;
  });
  ipcMain.handle("local-intelligence:goals:list", () => gateway().request("/v1/goals"));
  ipcMain.handle("local-intelligence:goals:entries", async (_event, id: string, offset = 0) => {
    if (!Number.isInteger(offset) || offset < 0 || offset > 100_000_000) throw new Error("Invalid coverage page");
    const result = await gateway().request<{ entries: JsonObject[] }>(`/v1/goals/${encodeId(id)}/entries?offset=${offset}&limit=100`);
    return { offset, limit: 100, entries: result.entries.map(({ path, kind, status, bytes, sha256, reason }) => ({ path, kind, status, bytes, sha256, reason })) };
  });
  ipcMain.handle("local-intelligence:goals:current-project-root", async () => {
    try {
      const project = await gateway().request<JsonObject>("/v1/projects/current");
      return typeof project.root === "string" ? project.root : null;
    } catch { return null; }
  });
  ipcMain.handle("local-intelligence:goals:current-project", async () => {
    try {
      const project = await gateway().request<JsonObject>("/v1/projects/current");
      return typeof project.id === "string" && typeof project.name === "string" ? { id: project.id, name: project.name } : null;
    } catch { return null; }
  });
  ipcMain.handle("local-intelligence:goals:projects", async () => {
    const result = await gateway().request<{ data?: JsonObject[]; current_id?: unknown }>("/v1/projects");
    const projects = (Array.isArray(result.data) ? result.data : []).flatMap((project) =>
      typeof project.id === "string" && typeof project.name === "string" ? [{ id: project.id, name: project.name }] : []);
    const current_id = typeof result.current_id === "string" && projects.some((project) => project.id === result.current_id) ? result.current_id : null;
    return { projects, current_id };
  });
  ipcMain.handle("local-intelligence:goals:create", (_event, input: JsonObject) => {
    if (input?.kind === "authorized_task") {
      const request = authorizedTaskIpcRequest(input);
      return gateway().request(request.path, jsonBody(request.body));
    }
    if (!input || typeof input.objective !== "string" || !input.objective.trim() || input.objective.length > 16_000 ||
      typeof input.root !== "string" || !input.root.trim() || input.root.length > 4096 || !["scan", "goal"].includes(String(input.kind))) {
      throw new Error("Enter a goal and an explicit project or drive path");
    }
    return gateway().request("/v1/goals", jsonBody({ objective: input.objective, root: input.root, kind: input.kind }));
  });
  ipcMain.handle("local-intelligence:goals:get", (_event, id: string) => gateway().request(`/v1/goals/${encodeId(id)}`));
  ipcMain.handle("local-intelligence:goals:events", (_event, id: string) => gateway().request(`/v1/goals/${encodeId(id)}/events`));
  for (const action of ["pause", "resume", "cancel"] as const) {
    ipcMain.handle(`local-intelligence:goals:${action}`, (_event, id: string) =>
      gateway().request(`/v1/goals/${encodeId(id)}/${action}`, { method: "POST" }));
  }
  ipcMain.handle("local-intelligence:goals:import", (_event, input: JsonObject) => {
    const request = authorizedTaskImportIpcRequest(input);
    return gateway().request(request.path, jsonBody(request.body));
  });
  ipcMain.handle("local-intelligence:actions:inventory", (event) => {
    assertActionSender(event);
    return actionService().inventory();
  });
  ipcMain.handle("local-intelligence:actions:select", (event, rootId: unknown, documentRef: unknown) => {
    assertActionSender(event);
    if (typeof rootId !== "string" || typeof documentRef !== "string") {
      throw new Error("Desktop action selection is invalid");
    }
    return actionService().select(rootId, documentRef);
  });
  ipcMain.handle("local-intelligence:actions:open", (event, proposal: unknown) => {
    assertActionSender(event);
    return actionService().open(proposal);
  });
  ipcMain.handle("local-intelligence:file-transactions:edit-source:load", (event, proposal: unknown) => {
    assertActionSender(event);
    return fileTransactionService().loadEditSource(event.sender.id, proposal);
  });
  ipcMain.handle("local-intelligence:file-transactions:edit-source:discard", (event) => {
    assertActionSender(event);
    return fileTransactionService().discardEditSource(event.sender.id);
  });
  ipcMain.handle("local-intelligence:file-transactions:prepare", (event, proposal: unknown) => {
    assertActionSender(event);
    return fileTransactionService().prepare(event.sender.id, proposal);
  });
  ipcMain.handle("local-intelligence:file-transactions:execute", (event, previewId: unknown) => {
    assertActionSender(event);
    return fileTransactionService().execute(event.sender.id, previewId);
  });
  ipcMain.handle("local-intelligence:file-transactions:preview:discard", (event, previewId: unknown) => {
    assertActionSender(event);
    return fileTransactionService().discardPreview(event.sender.id, previewId);
  });
  ipcMain.handle("local-intelligence:file-transactions:list", (event, taskId: unknown) => {
    assertActionSender(event);
    return fileTransactionService().list(taskId);
  });
  ipcMain.handle("local-intelligence:file-transactions:reconcile", (event, proposal: unknown) => {
    assertActionSender(event);
    return fileTransactionService().reconcile(proposal);
  });
  ipcMain.handle("local-intelligence:file-transactions:recovery:options", (event, proposal: unknown) => {
    assertActionSender(event);
    return fileTransactionService().recoveryOptions(proposal);
  });
  ipcMain.handle("local-intelligence:file-transactions:recovery:prepare", (event, proposal: unknown) => {
    assertActionSender(event);
    return fileTransactionService().prepareRecovery(event.sender.id, proposal);
  });
  ipcMain.handle("local-intelligence:file-transactions:recovery:execute", (event, previewId: unknown) => {
    assertActionSender(event);
    return fileTransactionService().executeRecovery(event.sender.id, previewId);
  });
  ipcMain.handle("local-intelligence:file-transactions:undo:prepare", (event, proposal: unknown) => {
    assertActionSender(event);
    return fileTransactionService().prepareUndo(event.sender.id, proposal);
  });
  ipcMain.handle("local-intelligence:file-transactions:undo:execute", (event, previewId: unknown) => {
    assertActionSender(event);
    return fileTransactionService().executeUndo(event.sender.id, previewId);
  });
  ipcMain.handle("local-intelligence:goals:pick-root", async () => {
    const result = await dialog.showOpenDialog(mainWindow!, { title: "Select a project folder or drive to scan", properties: ["openDirectory"] });
    return result.canceled ? null : result.filePaths[0] ?? null;
  });
  ipcMain.handle("local-intelligence:health", async () => {
    try {
      const health = await gateway().request<{ ok: boolean; loaded?: string[] }>("/health");
      updateTray(health.ok ? `Online${health.loaded?.[0] ? ` · ${health.loaded[0]}` : ""}` : "Offline");
      return health;
    } catch {
      updateTray("Offline");
      return {
        ok: false,
        loaded: [],
        vram: { used_mib: 0, free_mib: 0, util_pct: 0, total_mib: 0 },
        error: "Local gateway unavailable"
      };
    }
  });
  ipcMain.handle("local-intelligence:conversations:list", (_event, input: Record<string, unknown> = {}) => {
    const query = new URLSearchParams();
    for (const key of ["q", "archived", "limit", "offset"] as const) {
      const value = input[key];
      if (["string", "boolean", "number"].includes(typeof value)) query.set(key, String(value));
    }
    return gateway().request(`/v1/conversations?${query}`);
  });
  ipcMain.handle("local-intelligence:conversations:create", (_event, title: string) =>
    gateway().request("/v1/conversations", jsonBody({ title })));
  ipcMain.handle("local-intelligence:conversations:update", (_event, id: string, changes: JsonObject) =>
    gateway().request(`/v1/conversations/${encodeId(id)}`, { method: "PATCH", body: JSON.stringify(changes) }));
  ipcMain.handle("local-intelligence:conversations:pin", (_event, id: string, pinned: boolean) =>
    gateway().request(`/v1/conversations/${encodeId(id)}/pin`, jsonBody({ pinned })));
  ipcMain.handle("local-intelligence:conversations:archive", (_event, id: string, archived: boolean) =>
    gateway().request(`/v1/conversations/${encodeId(id)}/archive`, jsonBody({ archived })));
  ipcMain.handle("local-intelligence:conversations:resume", (_event, id: string) =>
    gateway().request(`/v1/conversations/${encodeId(id)}/resume`, { method: "POST" }));
  ipcMain.handle("local-intelligence:conversations:export", async (_event, id: string) => {
    const exported = await gateway().request<JsonObject>(`/v1/conversations/${encodeId(id)}/export`);
    const conversation = exported.conversation as JsonObject | undefined;
    return saveConversationExport(
      exported,
      async () => {
        const selection = await dialog.showSaveDialog(mainWindow!, {
          title: "Export conversation",
          defaultPath: safeExportName(conversation?.title),
          filters: [{ name: "JSON conversation", extensions: ["json"] }]
        });
        return selection.canceled ? null : selection.filePath ?? null;
      },
      (filePath, content) => writeFileSync(filePath, content, { encoding: "utf8", mode: 0o600 }),
      (error) => console.error("Conversation export failed", error)
    );
  });
  ipcMain.handle("local-intelligence:models:list", () => gateway().request("/v1/desktop/catalog"));
  ipcMain.handle("local-intelligence:generations:start", (_event, input: JsonObject) =>
    gateway().request("/v1/generations", jsonBody(input)));
  ipcMain.handle("local-intelligence:generations:cancel", (_event, id: string) =>
    gateway().request(`/v1/generations/${encodeId(id)}/cancel`, { method: "POST" }));
  ipcMain.on("local-intelligence:generations:subscribe", (event, id: string, subscriptionId: string) => {
    let key: string;
    try { key = streamKey(event.sender.id, subscriptionId); encodeId(id); }
    catch { return; }
    streamControllers.get(key)?.abort();
    const controller = new AbortController();
    const startedAt = Date.now();
    streamControllers.set(key, controller);
    const send = (channel: string, payload: unknown) => {
      if (!event.sender.isDestroyed()) event.sender.send(channel, subscriptionId, payload);
    };
    void gateway().streamEvents(`/v1/generations/${encodeId(id)}/events`, controller.signal,
      (generationEvent: GenerationEvent) => {
        send("local-intelligence:generation:event", projectGenerationEvent(generationEvent));
        if (generationEvent.type === "done" && generationEvent.data.state === "completed") {
          void gateway().request<JsonObject>("/v1/settings").then((settings) => {
            if (shouldNotifyCompletion({ enabled: settings.notifications === true, supported: Notification.isSupported(),
              focused: mainWindow?.isFocused() ?? false, elapsedMs: Date.now() - startedAt, thresholdMs: 30_000 })) {
              new Notification({ title: "Local Intelligence", body: "Your local response is ready." }).show();
            }
          }).catch(() => undefined);
        }
      })
      .then(() => send("local-intelligence:generation:closed", undefined))
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          console.error("Generation stream disconnected", error);
          send("local-intelligence:generation:closed", "Generation stream disconnected");
        }
      }).finally(() => { if (streamControllers.get(key) === controller) streamControllers.delete(key); });
  });
  ipcMain.on("local-intelligence:generations:unsubscribe", (event, subscriptionId: string) => {
    try {
      const key = streamKey(event.sender.id, subscriptionId);
      streamControllers.get(key)?.abort(); streamControllers.delete(key);
    } catch { /* invalid renderer input is ignored */ }
  });
  ipcMain.handle("local-intelligence:attachments:remove", (_event, id: string) =>
    gateway().request(`/v1/attachments/${encodeId(id)}`, { method: "DELETE" }));
  ipcMain.handle("local-intelligence:settings:get", () => gateway().request("/v1/settings"));
  ipcMain.handle("local-intelligence:settings:update", (_event, changes: JsonObject) =>
    gateway().request("/v1/settings", { method: "PATCH", body: JSON.stringify(changes) }));
  ipcMain.handle("local-intelligence:local-inference:stop", () =>
    gateway().request("/v1/local-inference/stop", jsonBody({ confirmed: true })));
  ipcMain.handle("local-intelligence:desktop:status", () => gateway().request("/v1/desktop/status"));
  ipcMain.handle("local-intelligence:files:find", (_event, query: unknown, scope: unknown = "project") => {
    if (typeof query !== "string" || !query.trim() || query.length > 200) throw new Error("Invalid file search");
    const resolved = scope === "desktop" ? "desktop" : "project";
    return gateway().request("/v1/files/find", jsonBody({ query: query.trim(), scope: resolved, max_files: 100 }));
  });
  ipcMain.handle("local-intelligence:files:read", (_event, filePath: unknown, scope: unknown = "project") => {
    if (typeof filePath !== "string" || !filePath.trim() || filePath.length > 500) throw new Error("Invalid file read");
    const resolved = scope === "desktop" ? "desktop" : "project";
    return gateway().request("/v1/files/read", jsonBody({ path: filePath.trim(), scope: resolved, max_chars: 8000 }));
  });
  ipcMain.handle("local-intelligence:files:open", async (_event, filePath: unknown, scope: unknown = "desktop") => {
    if (typeof filePath !== "string" || !filePath.trim() || filePath.length > 500) throw new Error("Invalid file open");
    if (scope !== "desktop") throw new Error("Only Desktop files can be opened");
    const native = toNativeWindowsPath(filePath.trim());
    const desktopRoot = app.getPath("desktop");
    if (!isPathInsideRoot(desktopRoot, native)) throw new Error("Path is outside the Desktop");
    if (!existsSync(native) || !statSync(native).isFile()) return { ok: false, path: native, error: "file not found" };
    return openDesktopDocument({ nativePath: native, openPath: (filePath) => shell.openPath(filePath) });
  });
  ipcMain.handle("local-intelligence:operator:load-selected", (_event, route: unknown) => {
    const request = operatorIpcRequest("load-selected", route); return gateway().request(request.path, jsonBody(request.body));
  });
  ipcMain.handle("local-intelligence:operator:unload-selected", (_event, route: unknown) => {
    const request = operatorIpcRequest("unload-selected", route); return gateway().request(request.path, jsonBody(request.body));
  });
  ipcMain.handle("local-intelligence:operator:unload-all", () => {
    const request = operatorIpcRequest("unload-all"); return gateway().request(request.path, jsonBody(request.body));
  });
  ipcMain.handle("local-intelligence:gateway:start", async () => {
    if (e2eMode) return { ok: true };
    const script = resolveSupervisorScript(app.getAppPath(), process.resourcesPath, app.isPackaged);
    if (!existsSync(script)) return { ok: false, error: "The local gateway supervisor is unavailable" };
    try { launchGatewaySupervisor(script); }
    catch { return { ok: false, error: "Unable to start the local gateway" }; }
    for (let attempt = 0; attempt < 20; attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, 500));
      try {
        const health = await gateway().request<{ ok: boolean }>("/health");
        if (health.ok) return { ok: true };
      } catch { /* supervisor may still be provisioning its credential */ }
    }
    return { ok: false, error: "The local gateway did not become ready" };
  });
  ipcMain.handle("local-intelligence:clipboard:write-text", (_event, text: unknown) => {
    clipboard.writeText(validatedClipboardText(text));
    return true;
  });
  ipcMain.handle("local-intelligence:attachments:pick", async (_event, conversationId: string) => {
    encodeId(conversationId);
    const selection = await dialog.showOpenDialog(mainWindow!, { properties: ["openFile", "multiSelections"] });
    if (selection.canceled) return [];
    return uploadNativeFiles(conversationId, selection.filePaths, {
      read: (filePath) => readFileSync(filePath), size: (filePath) => statSync(filePath).size,
      request: (rendererPath, init) => gateway().request(rendererPath, init),
      log: (error) => console.error("Native attachment upload failed", error)
    });
  });
  ipcMain.handle("local-intelligence:attachments:upload", (_event, conversationId: string, input: AttachmentUploadInput) =>
    uploadRendererAttachment(gateway(), conversationId, input));
  ipcMain.handle("local-intelligence:external:open", async (_event, url: string) => {
    if (!isAllowedExternalUrl(url)) return false;
    await shell.openExternal(url);
    return true;
  });
}

function resolveAppIcon(): string | undefined {
  const candidates = [
    ...(app.isPackaged ? [path.join(process.resourcesPath, "icon.ico")] : []),
    path.join(app.getAppPath(), "resources", "icon.ico"),
    path.join(__dirname, "../../resources/icon.ico")
  ];
  return candidates.find((candidate) => existsSync(candidate));
}

function applyAppIcon(window: BrowserWindow): void {
  const icon = resolveAppIcon();
  if (!icon) return;
  window.setIcon(icon);
  if (process.platform === "win32") {
    window.setAppDetails({
      appId: appUserModelId,
      appIconPath: icon,
      appIconIndex: 0,
      relaunchDisplayName: "Herizon"
    });
  }
}

function createWindow(): BrowserWindow {
  const preload = path.join(__dirname, "../preload/index.js");
  const statePath = path.join(app.getPath("userData"), "window-state.json");
  const saved = readWindowState(statePath);
  const window = new BrowserWindow({
    ...browserWindowOptions(preload),
    ...saved.bounds,
    title: "Herizon",
    icon: resolveAppIcon()
  });
  applyAppIcon(window);
  window.webContents.setWindowOpenHandler(({ url }) => {
    if (isAllowedExternalUrl(url)) void shell.openExternal(url);
    return { action: "deny" };
  });
  window.webContents.on("will-navigate", (event) => event.preventDefault());
  const senderId = window.webContents.id;
  window.webContents.once("destroyed", () => stopWindowStreams(senderId));
  const showNow = () => {
    if (window.isDestroyed()) return;
    if (saved.maximized) window.maximize();
    window.show();
    window.focus();
  };
  window.once("ready-to-show", showNow);
  window.webContents.once("did-finish-load", () => setTimeout(showNow, 50));
  setTimeout(showNow, 400);
  window.on("close", (event) => {
    persistWindowBounds(window, statePath);
    if (!quitting) {
      event.preventDefault();
      hideMainToTray();
    }
  });
  window.on("closed", () => { if (mainWindow === window) mainWindow = null; });
  void window.loadFile(path.join(__dirname, "../renderer/index.html"));
  return window;
}

if (singleInstance) {
  app.on("second-instance", () => {
    showMainWindow();
  });
  void app.whenReady().then(() => {
    session.defaultSession.setPermissionRequestHandler((_webContents, permission, callback) => {
      callback(permission === "media");
    });
    session.defaultSession.setPermissionCheckHandler((_webContents, permission) => permission === "media");
    const tokenPath = resolveGatewayTokenPath({
      explicitPath: process.env.LOCAL_AI_FARM_GATEWAY_TOKEN_PATH,
      userDataPath: app.getPath("userData")
    });
    const gatewayProvider = () => {
      if (e2eConfig) {
        return new GatewayClient({ baseUrl: `http://127.0.0.1:${e2eConfig.port}`, token: e2eConfig.token, allowTestPort: true });
      }
      try {
        return GatewayClient.fromTokenFile(tokenPath);
      } catch {
        throw new Error("Local gateway credential unavailable");
      }
    };
    registerIpc(gatewayProvider);
    Menu.setApplicationMenu(Menu.buildFromTemplate(buildApplicationMenu(sendNativeCommand,
      { version: app.getVersion() }) as MenuItemConstructorOptions[]));
    mainWindow = createWindow();
    const icon = resolveAppIcon();
    if (icon) {
      tray = new Tray(icon); tray.setToolTip("Herizon"); tray.on("click", showMainWindow); updateTray("Checking");
    }
  });
}

app.on("before-quit", () => {
  quitting = true;
  closeIdentifyOverlays();
  voiceAsr.dispose();
  voiceTts.dispose();
  for (const controller of streamControllers.values()) controller.abort();
  streamControllers.clear();
  tray?.destroy();
  tray = null;
});
app.on("window-all-closed", () => {
  if (tray && !quitting) return;
  app.quit();
});
