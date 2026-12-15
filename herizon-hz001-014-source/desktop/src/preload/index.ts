import { contextBridge, ipcRenderer } from "electron";
import type {
  AttachmentUploadInput, AttachmentUploadResult, CatalogEntry, ConversationList, ConversationSummary,
  ConversationTranscript, DesktopStatus, ExportResult, FileRecoveryOptionsInput, FileRecoveryOptionsResult, FileRecoveryPrepareInput, FileRecoveryPrepareResult, FileTransactionEditSourceInput, FileTransactionEditSourceResult, FileTransactionPrepareInput, FileTransactionPrepareResult, FileTransactionPreviewDiscardResult, FileTransactionPublicRecord, FileTransactionReconcileInput, FileTransactionReconcileResult, FileUndoPrepareInput, GenerationEvent, GoalEntry, HealthStatus, JsonObject, LocalIntelligenceApi, NativeCommand, OperatorLifecycleReceipt, PresenceDisplaysRequest, PresenceDisplaysResult, RegisteredProject, RegisteredProjectList, TaskEvent, WindowsActionInventory, WindowsActionProposal, WindowsActionResult, WindowsActionSelection, WorkInput, WorkRecord
} from "../shared/contracts";

const invoke = <T>(channel: string, ...args: unknown[]): Promise<T> => ipcRenderer.invoke(channel, ...args) as Promise<T>;
let subscriptionSequence = 0;

const api: LocalIntelligenceApi = Object.freeze({
  goals: Object.freeze({
    list: () => invoke<{ goals: WorkRecord[] }>("local-intelligence:goals:list"),
    create: (input: WorkInput) => invoke<WorkRecord>("local-intelligence:goals:create", input),
    get: (id: string) => invoke<WorkRecord>("local-intelligence:goals:get", id),
    pause: (id: string) => invoke<WorkRecord>("local-intelligence:goals:pause", id),
    resume: (id: string) => invoke<WorkRecord>("local-intelligence:goals:resume", id),
    cancel: (id: string) => invoke<WorkRecord>("local-intelligence:goals:cancel", id),
    importContribution: (input: { id: string; reported_artifacts: Record<string, string> }) => invoke<WorkRecord>("local-intelligence:goals:import", input),
    events: (id: string) => invoke<{ events: TaskEvent[] }>("local-intelligence:goals:events", id),
    projects: () => invoke<RegisteredProjectList>("local-intelligence:goals:projects"),
    pickRoot: () => invoke<string | null>("local-intelligence:goals:pick-root"),
    currentProjectRoot: () => invoke<string | null>("local-intelligence:goals:current-project-root"),
    currentProject: () => invoke<RegisteredProject | null>("local-intelligence:goals:current-project"),
    entries: (id: string, offset = 0) => invoke<{ entries: GoalEntry[]; offset: number; limit: number }>("local-intelligence:goals:entries", id, offset)
  }),
  health: () => invoke<HealthStatus>("local-intelligence:health"),
  conversations: Object.freeze({
    list: (input = {}) => invoke<ConversationList>("local-intelligence:conversations:list", input),
    create: (title: string) => invoke<{ conversation: ConversationSummary }>("local-intelligence:conversations:create", title),
    update: (id: string, changes: JsonObject) => invoke<{ conversation: ConversationSummary }>("local-intelligence:conversations:update", id, changes),
    pin: (id: string, pinned: boolean) => invoke<{ conversation: ConversationSummary }>("local-intelligence:conversations:pin", id, pinned),
    archive: (id: string, archived: boolean) => invoke<{ conversation: ConversationSummary }>("local-intelligence:conversations:archive", id, archived),
    resume: (id: string) => invoke<ConversationTranscript>("local-intelligence:conversations:resume", id),
    export: (id: string) => invoke<ExportResult>("local-intelligence:conversations:export", id)
  }),
  models: Object.freeze({ list: () => invoke<{ data: CatalogEntry[] }>("local-intelligence:models:list") }),
  generations: Object.freeze({
    start: (input: JsonObject) => invoke<{ id: string; state: string }>("local-intelligence:generations:start", input),
    cancel: (id: string) => invoke<{ id: string; state: string }>("local-intelligence:generations:cancel", id),
    subscribe: (id: string, onEvent: (event: GenerationEvent) => void, onClose: (reason?: string) => void) => {
      const subscriptionId = `subscription-${++subscriptionSequence}`;
      let active = true;
      const eventListener = (_event: Electron.IpcRendererEvent, receivedId: string, payload: GenerationEvent) => {
        if (receivedId === subscriptionId) onEvent(payload);
      };
      const closeListener = (_event: Electron.IpcRendererEvent, receivedId: string, reason?: string) => {
        if (receivedId !== subscriptionId) return;
        cleanup(false);
        onClose(reason);
      };
      const cleanup = (notifyMain: boolean) => {
        if (!active) return;
        active = false;
        ipcRenderer.removeListener("local-intelligence:generation:event", eventListener);
        ipcRenderer.removeListener("local-intelligence:generation:closed", closeListener);
        if (notifyMain) ipcRenderer.send("local-intelligence:generations:unsubscribe", subscriptionId);
      };
      ipcRenderer.on("local-intelligence:generation:event", eventListener);
      ipcRenderer.on("local-intelligence:generation:closed", closeListener);
      ipcRenderer.send("local-intelligence:generations:subscribe", id, subscriptionId);
      return () => cleanup(true);
    }
  }),
  attachments: Object.freeze({
    pick: (conversationId: string) => invoke<AttachmentUploadResult[]>("local-intelligence:attachments:pick", conversationId),
    upload: (conversationId: string, input: AttachmentUploadInput) =>
      invoke<AttachmentUploadResult>("local-intelligence:attachments:upload", conversationId, input),
    remove: (id: string) => invoke<JsonObject>("local-intelligence:attachments:remove", id)
  }),
  settings: Object.freeze({
    get: () => invoke<JsonObject>("local-intelligence:settings:get"),
    update: (changes: JsonObject) => invoke<JsonObject>("local-intelligence:settings:update", changes)
  }),
  localInference: Object.freeze({
    stop: () => invoke<JsonObject>("local-intelligence:local-inference:stop")
  }),
  desktop: Object.freeze({ status: () => invoke<DesktopStatus>("local-intelligence:desktop:status") }),
  files: Object.freeze({
    find: (query: string, scope: "project" | "desktop" = "project") =>
      invoke<JsonObject>("local-intelligence:files:find", query, scope),
    read: (filePath: string, scope: "project" | "desktop" = "project") =>
      invoke<JsonObject>("local-intelligence:files:read", filePath, scope),
    open: (filePath: string, scope: "project" | "desktop" = "desktop") =>
      invoke<JsonObject>("local-intelligence:files:open", filePath, scope)
  }),
  actions: Object.freeze({
    inventory: () => invoke<WindowsActionInventory>("local-intelligence:actions:inventory"),
    select: (rootId: string, documentRef: string) =>
      invoke<WindowsActionSelection>("local-intelligence:actions:select", rootId, documentRef),
    open: (proposal: WindowsActionProposal) =>
      invoke<WindowsActionResult>("local-intelligence:actions:open", proposal)
  }),
  fileTransactions: Object.freeze({
    loadEditSource: (input: FileTransactionEditSourceInput) =>
      invoke<FileTransactionEditSourceResult>("local-intelligence:file-transactions:edit-source:load", input),
    discardEditSource: () =>
      invoke<FileTransactionPreviewDiscardResult>("local-intelligence:file-transactions:edit-source:discard"),
    prepare: (input: FileTransactionPrepareInput) =>
      invoke<FileTransactionPrepareResult>("local-intelligence:file-transactions:prepare", input),
    execute: (previewId: string) =>
      invoke<FileTransactionPublicRecord>("local-intelligence:file-transactions:execute", previewId),
    discardPreview: (previewId: string) =>
      invoke<FileTransactionPreviewDiscardResult>("local-intelligence:file-transactions:preview:discard", previewId),
    list: (taskId: string) =>
      invoke<{ readonly transactions: readonly FileTransactionPublicRecord[] }>("local-intelligence:file-transactions:list", taskId),
    reconcile: (input: FileTransactionReconcileInput) =>
      invoke<FileTransactionReconcileResult>("local-intelligence:file-transactions:reconcile", input),
    recoveryOptions: (input: FileRecoveryOptionsInput) =>
      invoke<FileRecoveryOptionsResult>("local-intelligence:file-transactions:recovery:options", input),
    prepareRecovery: (input: FileRecoveryPrepareInput) =>
      invoke<FileRecoveryPrepareResult>("local-intelligence:file-transactions:recovery:prepare", input),
    executeRecovery: (previewId: string) =>
      invoke<FileTransactionPublicRecord>("local-intelligence:file-transactions:recovery:execute", previewId),
    prepareUndo: (input: FileUndoPrepareInput) =>
      invoke<FileTransactionPrepareResult>("local-intelligence:file-transactions:undo:prepare", input),
    executeUndo: (previewId: string) =>
      invoke<FileTransactionPublicRecord>("local-intelligence:file-transactions:undo:execute", previewId)
  }),
  chat: Object.freeze({
    send: (content: string, attachmentIds: string[] = []) =>
      invoke<{ ok: boolean }>("local-intelligence:chat:send", content, attachmentIds),
    onInbound: (listener: (payload: { content: string; attachmentIds: string[] }) => void) => {
      const wrapped = (_event: Electron.IpcRendererEvent, payload: { content: string; attachmentIds: string[] }) => listener(payload);
      ipcRenderer.on("local-intelligence:chat:inbound", wrapped);
      return () => ipcRenderer.removeListener("local-intelligence:chat:inbound", wrapped);
    }
  }),
  session: Object.freeze({
    publish: (payload: JsonObject) => invoke<{ ok: boolean }>("local-intelligence:session:publish", payload),
    onEvent: (listener: (payload: JsonObject) => void) => {
      const wrapped = (_event: Electron.IpcRendererEvent, payload: JsonObject) => listener(payload);
      ipcRenderer.on("local-intelligence:session:event", wrapped);
      return () => ipcRenderer.removeListener("local-intelligence:session:event", wrapped);
    }
  }),
  presence: Object.freeze({
    displays: (request?: PresenceDisplaysRequest) =>
      invoke<PresenceDisplaysResult>("local-intelligence:presence:displays", request),
    detach: () => invoke<{ ok: boolean }>("local-intelligence:presence:detach"),
    attach: () => invoke<{ ok: boolean }>("local-intelligence:presence:attach"),
    micro: () => invoke<{ ok: boolean }>("local-intelligence:presence:micro"),
    hideToTray: () => invoke<{ ok: boolean }>("local-intelligence:presence:hide-to-tray"),
    showMain: () => invoke<{ ok: boolean }>("local-intelligence:presence:show-main"),
    onDocked: (listener: () => void) => {
      const wrapped = () => listener();
      ipcRenderer.on("local-intelligence:presence:docked", wrapped);
      return () => ipcRenderer.removeListener("local-intelligence:presence:docked", wrapped);
    },
    onMicroClosed: (listener: () => void) => {
      const wrapped = () => listener();
      ipcRenderer.on("local-intelligence:presence:micro-closed", wrapped);
      return () => ipcRenderer.removeListener("local-intelligence:presence:micro-closed", wrapped);
    }
  }),
  voice: Object.freeze({
    probe: () => invoke<{ ok: boolean; reason?: string; error?: string }>("local-intelligence:voice:probe"),
    transcribe: (input: { pcm16leBase64: string; sampleRateHz: number }) =>
      invoke<{ ok: boolean; text?: string; error?: string }>("local-intelligence:voice:transcribe", input),
    speak: (text: string, voice?: string) =>
      invoke<{ ok: boolean; error?: string }>("local-intelligence:voice:speak", voice ? { text, voice } : text),
    stop: () => invoke<{ ok: boolean }>("local-intelligence:voice:stop"),
    arm: () => invoke<{ ok: boolean }>("local-intelligence:voice:arm"),
    output: () => invoke<{ ok: boolean; enabled: boolean }>("local-intelligence:voice:output"),
    setOutput: (enabled: boolean) => invoke<{ ok: boolean; enabled: boolean }>("local-intelligence:voice:set-output", enabled),
    onUtterance: (listener: (payload: { text: string; role: string }) => void) => {
      const wrapped = (_event: Electron.IpcRendererEvent, payload: { text: string; role: string }) => listener(payload);
      ipcRenderer.on("local-intelligence:voice:utterance", wrapped);
      return () => ipcRenderer.removeListener("local-intelligence:voice:utterance", wrapped);
    },
    onOutput: (listener: (payload: { enabled: boolean }) => void) => {
      const wrapped = (_event: Electron.IpcRendererEvent, payload: { enabled: boolean }) => listener(payload);
      ipcRenderer.on("local-intelligence:voice:output-changed", wrapped);
      return () => ipcRenderer.removeListener("local-intelligence:voice:output-changed", wrapped);
    },
    setListening: (on: boolean) => invoke<{ ok: boolean; listening: boolean }>("local-intelligence:voice:set-listening", on),
    onListening: (listener: (payload: { listening: boolean; ownerId?: number | null }) => void) => {
      const wrapped = (_event: Electron.IpcRendererEvent, payload: { listening: boolean; ownerId?: number | null }) => listener(payload);
      ipcRenderer.on("local-intelligence:voice:listening", wrapped);
      return () => ipcRenderer.removeListener("local-intelligence:voice:listening", wrapped);
    },
    onSpeaking: (listener: (payload: { active: boolean }) => void) => {
      const wrapped = (_event: Electron.IpcRendererEvent, payload: { active: boolean }) => listener(payload);
      ipcRenderer.on("local-intelligence:voice:speaking", wrapped);
      return () => ipcRenderer.removeListener("local-intelligence:voice:speaking", wrapped);
    }
  }),
  operator: Object.freeze({
    loadSelected: (route: string) => invoke<OperatorLifecycleReceipt>("local-intelligence:operator:load-selected", route),
    unloadSelected: (route: string) => invoke<OperatorLifecycleReceipt>("local-intelligence:operator:unload-selected", route),
    unloadAll: () => invoke<OperatorLifecycleReceipt>("local-intelligence:operator:unload-all")
  }),
  gateway: Object.freeze({
    start: () => invoke<{ ok: boolean; error?: string }>("local-intelligence:gateway:start")
  }),
  clipboard: Object.freeze({
    writeText: (text: string) => invoke<boolean>("local-intelligence:clipboard:write-text", text)
  }),
  appCommands: Object.freeze({
    subscribe: (listener: (command: NativeCommand) => void) => {
      const wrapped = (_event: Electron.IpcRendererEvent, command: NativeCommand) => listener(command);
      ipcRenderer.on("local-intelligence:app-command", wrapped);
      return () => ipcRenderer.removeListener("local-intelligence:app-command", wrapped);
    }
  }),
  openExternal: (url: string) => invoke<boolean>("local-intelligence:external:open", url)
});

contextBridge.exposeInMainWorld("localIntelligence", api);
