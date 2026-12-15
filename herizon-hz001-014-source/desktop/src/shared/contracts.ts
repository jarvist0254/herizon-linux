export type JsonObject = Record<string, unknown>;
export type NativeCommand = "new-chat" | "focus-search" | "focus-model";

export interface VramStatus {
  used_mib: number;
  free_mib: number;
  util_pct: number;
  total_mib: number;
}

export interface HealthStatus {
  ok: boolean;
  loaded: string[];
  vram: VramStatus;
  recipes_available?: number;
  error?: string;
}

export interface ConversationSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  pinned: boolean;
  archived_at: string | null;
  active_branch_id: string | null;
}

export interface MessageRecord {
  id: number;
  role: "user" | "assistant" | "system";
  content: string;
  model: string | null;
  created_at: string;
  status?: "complete" | "partial" | "cancelled" | "error" | "generation-error";
  sources?: SourceMarker[];
  alternatives?: MessageAlternative[];
}

export interface SourceMarker {
  label: string;
  url?: string;
  kind?: string;
  id?: string;
}

export interface MessageAlternative {
  id: string;
  content: string;
  model: string | null;
}

export interface ConversationList {
  data: ConversationSummary[];
  pagination?: { q: string; archived: boolean; limit: number; offset: number };
}

export interface ConversationTranscript {
  conversation: ConversationSummary;
  messages: MessageRecord[];
}

export interface CatalogEntry extends JsonObject {
  number: number;
  group: string;
  route: string;
  tag?: string | null;
  tags?: string[];
  display_name: string;
  available: boolean;
  loaded: boolean;
  reason: string | null;
  context?: number | null;
  modalities?: JsonObject;
  tool_support?: string;
  measured_vram_mib?: number | null;
  status?: string;
  roles?: string[];
  evidence_level?: string;
  recommended?: boolean;
  manual_only?: boolean;
  capabilities?: string[];
  resolver_valid?: boolean;
  operating_modes?: CatalogEntry[];
}

export type GenerationEventType = "meta" | "status" | "delta" | "snapshot" | "sources" | "usage" | "timing" | "done" | "error" | "route_change" | "farm_metadata";

export interface GenerationEvent extends JsonObject {
  seq: number;
  type: GenerationEventType;
  data: JsonObject;
}

export interface OperatorLifecycleReceipt {
  status: "loaded" | "deferred" | "unloaded" | "already-absent" | "no-managed" | "partial" | "corrupt" | "stale" | "refused";
  route: string;
  display_name: string;
  tags: string[];
  attempted: string[];
  cleanup_failed: string[];
  error: string | null;
}

export interface DesktopStatus {
  selection: JsonObject | "NOT_CHECKED";
  managed: JsonObject;
  residency: string[] | "NOT_CHECKED";
  tournament: JsonObject | "NOT_CHECKED";
  project: JsonObject | "NOT_CHECKED";
  discovery: JsonObject;
}

export interface SafeAttachment {
  id: string;
  name: string;
  size: number;
  mimeType: string;
  kind: "image" | "text" | "document";
  status: "ready";
  extractionStatus: string;
}

export type AttachmentUploadResult =
  | { ok: true; attachment: SafeAttachment }
  | { ok: false; name: string; error: string };

export interface AttachmentUploadInput {
  name: string;
  size: number;
  mimeType: string;
  dataBase64: string;
}

export interface ExportResult {
  saved: boolean;
  error?: "Unable to save conversation export";
}

/** Main-process display inventory for Local Presence (renderer never touches Node/screen). */
export interface PresenceDisplayBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface PresenceDisplayInfo {
  id: number;
  label: string;
  bounds: PresenceDisplayBounds;
  scaleFactor: number;
  internal?: boolean;
  primary?: boolean;
}

export interface PresenceDisplaysResult {
  ok: boolean;
  displays: PresenceDisplayInfo[];
  error?: string;
}

export interface PresenceDisplaysRequest {
  identify?: boolean;
}

export interface GoalRecord {
  id: string;
  objective: string;
  root: string;
  kind: "scan" | "goal";
  state: "queued" | "running" | "paused" | "completed" | "cancelled" | "failed";
  progress: { files_seen: number; files_read: number; directories: number; bytes: number; skipped: number; unreadable: number };
  summary: string | JsonObject;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export interface GoalInput { objective: string; root: string; kind: "scan" | "goal" }
export interface RegisteredProject { id: string; name: string }
export interface RegisteredProjectList { projects: RegisteredProject[]; current_id: string | null }
export type TaskTemplate = "python_edit_and_test";
export type TaskTimestamp = number | string;
export interface TaskArtifact { sha256: string; status: string }
export interface TaskCheck { kind: string; outcome: string }
export interface TaskActionSummary {
  action_id: string;
  state: "prepared" | "executing" | "already_present" | "observed" | "failed" | "uncertain" | "cancelled" | "NOT_CHECKED";
  document_ref: string;
  app_id: string;
  verification: "PASS" | "FAIL" | "UNCERTAIN" | "NOT_CHECKED";
}
export interface TaskEvent { id: number; phase: string; message: string; created_at: TaskTimestamp; route?: string; access_mode?: string; reason?: string }
export interface AuthorizedTaskRecord {
  id: string;
  objective: string;
  kind: "authorized_task";
  phase: string;
  project: RegisteredProject;
  route: string;
  access_mode: string;
  route_reason: string;
  progress?: JsonObject;
  artifacts: TaskArtifact[];
  checks: TaskCheck[];
  actions?: TaskActionSummary[];
  expected_artifacts?: string[];
  created_at: TaskTimestamp;
  updated_at: TaskTimestamp;
}
export interface AuthorizedTaskInput {
  objective: string;
  kind: "authorized_task";
  project_id: string;
  request_key: string;
  template: TaskTemplate;
  expected_artifacts: string[];
  pytest_target?: string;
}
export type WorkRecord = GoalRecord | AuthorizedTaskRecord;
export type WorkInput = GoalInput | AuthorizedTaskInput;
export interface GoalEntry { path: string; kind: string; status: string; bytes: number; sha256: string | null; reason: string | null }

export interface WindowsActionProposal extends JsonObject {
  schema_version: "herizon.action-proposal/v1";
  request_key: string;
  objective: string;
  requester: { kind: "operator_ui" | "main_model" | "team_member"; id: string };
  conversation_id: string;
  project_id: string;
  selection_id: string;
  app_id: string;
  timeout_ms: number;
}

export interface WindowsActionInventory extends JsonObject {
  roots: JsonObject[];
  applications: JsonObject[];
  coverage: string;
}

export interface WindowsActionSelection extends JsonObject {
  selection: JsonObject;
  applications: JsonObject[];
}

export interface WindowsActionResult extends JsonObject {
  task: JsonObject;
  action: JsonObject;
}

export type FileTransactionState =
  | "prepared" | "executing" | "applied" | "failed" | "uncertain" | "cancelled"
  | "undo_prepared" | "undoing" | "undone" | "undo_conflict";

export interface FileTransactionSemanticRef {
  readonly root_id: string;
  readonly document_ref: string;
}

export type FileTransactionOperation = "copy" | "edit" | "move" | "rename";
export type FileTransactionCollisionPolicy = "refuse" | "replace";

interface FileTransactionPrepareBase {
  readonly request_key: string;
  readonly objective: string;
  readonly conversation_id: string;
  readonly source: FileTransactionSemanticRef;
  readonly timeout_ms: number;
}

export type FileTransactionPrepareInput = FileTransactionPrepareBase & (
  | {
      readonly operation: "copy" | "move" | "rename";
      readonly destination: FileTransactionSemanticRef;
      readonly collision_policy?: FileTransactionCollisionPolicy;
      readonly edit?: never;
    }
  | {
      readonly operation: "edit";
      readonly destination: null;
      readonly edit: { readonly old: string; readonly new: string };
    }
);

export interface FileTransactionEditSourceInput {
  readonly conversation_id: string;
  readonly source: FileTransactionSemanticRef;
}

export interface FileTransactionEditSourceResult {
  readonly source: FileTransactionSemanticRef;
  readonly old: string;
  readonly utf8_bytes: number;
  readonly sha256: string;
}

export interface FileUndoPrepareInput {
  readonly request_key: string;
  readonly conversation_id: string;
  readonly task_id: string;
  readonly transaction_id: string;
  readonly timeout_ms: number;
}

export interface FileTransactionPreviewStep {
  readonly ordinal: number;
  readonly kind: string;
}

interface FileTransactionPreviewBase {
  readonly preview_id: string;
  readonly kind: "apply" | "undo";
  readonly task_id: string;
  readonly transaction_id: string;
  readonly source: FileTransactionSemanticRef;
  readonly steps: readonly FileTransactionPreviewStep[];
  readonly expires_at: string;
}

export type FileTransactionPreview = FileTransactionPreviewBase & (
  | {
      readonly operation: "copy" | "move" | "rename";
      readonly destination: FileTransactionSemanticRef;
      readonly collision_policy: FileTransactionCollisionPolicy;
    }
  | {
      readonly operation: "edit";
      readonly destination: null;
      readonly collision_policy: "not_applicable";
      readonly edit: {
        readonly old_utf8_bytes: number;
        readonly new_utf8_bytes: number;
        readonly old_sha256: string;
        readonly new_sha256: string;
      };
    }
);

interface FileTransactionPublicRecordBase {
  readonly transaction_id: string;
  readonly task_id: string;
  readonly request_key: string;
  readonly state: FileTransactionState;
  readonly source: FileTransactionSemanticRef;
  readonly verification: "PASS" | "FAIL" | "UNCERTAIN" | "CONFLICT" | "NOT_CHECKED";
  readonly error_code: string | null;
  readonly undo_available: boolean;
  readonly undo_unavailable_reason: "UNDO_ATTEMPT_CANCELLED" | null;
}

export type FileTransactionPublicRecord = FileTransactionPublicRecordBase & (
  | {
      readonly operation: "copy" | "move" | "rename";
      readonly destination: FileTransactionSemanticRef;
      readonly collision_policy: FileTransactionCollisionPolicy;
    }
  | {
      readonly operation: "edit";
      readonly destination: null;
      readonly collision_policy: "not_applicable";
    }
);

export interface FileTransactionPrepareResult {
  readonly preview: FileTransactionPreview | null;
  readonly transaction: FileTransactionPublicRecord;
}

export interface FileTransactionPreviewDiscardResult {
  readonly discarded: boolean;
}

export interface FileTransactionReconcileInput {
  readonly conversation_id: string;
  readonly task_id: string;
  readonly transaction_id: string;
}

export interface FileTransactionReconcileResult {
  readonly mode: "apply" | "undo";
  readonly settled: boolean;
  readonly transaction: FileTransactionPublicRecord;
}

export type FileRecoveryIntent = "finish" | "cancel";

export interface FileRecoveryOptionsInput {
  readonly conversation_id: string;
  readonly task_id: string;
  readonly transaction_id: string;
}

export interface FileRecoveryChoice {
  readonly available: boolean;
  readonly reason: string | null;
}

export interface FileRecoveryOptionsResult {
  readonly mode: "apply" | "undo";
  readonly choices: Readonly<Record<FileRecoveryIntent, FileRecoveryChoice>>;
}

export interface FileRecoveryPrepareInput extends FileRecoveryOptionsInput {
  readonly request_key: string;
  readonly intent: FileRecoveryIntent;
  readonly timeout_ms: number;
}

export interface FileRecoveryPreview {
  readonly preview_id: string;
  readonly kind: "recovery";
  readonly recovery_id: string;
  readonly task_id: string;
  readonly transaction_id: string;
  readonly mode: "apply" | "undo";
  readonly intent: FileRecoveryIntent;
  readonly steps: readonly FileTransactionPreviewStep[];
  readonly expires_at: string;
}

export interface FileRecoveryPrepareResult {
  readonly preview: FileRecoveryPreview | null;
  readonly transaction: FileTransactionPublicRecord;
}

export interface LocalIntelligenceApi {
  goals: {
    list(): Promise<{ goals: WorkRecord[] }>;
    create(input: WorkInput): Promise<WorkRecord>;
    get(id: string): Promise<WorkRecord>;
    pause(id: string): Promise<WorkRecord>;
    resume(id: string): Promise<WorkRecord>;
    cancel(id: string): Promise<WorkRecord>;
    importContribution(input: { id: string; reported_artifacts: Record<string, string> }): Promise<WorkRecord>;
    events(id: string): Promise<{ events: TaskEvent[] }>;
    projects(): Promise<RegisteredProjectList>;
    pickRoot(): Promise<string | null>;
    currentProjectRoot(): Promise<string | null>;
    currentProject(): Promise<RegisteredProject | null>;
    entries(id: string, offset?: number): Promise<{ entries: GoalEntry[]; offset: number; limit: number }>;
  };
  health(): Promise<HealthStatus>;
  conversations: {
    list(input?: { q?: string; archived?: boolean; limit?: number; offset?: number }): Promise<ConversationList>;
    create(title: string): Promise<{ conversation: ConversationSummary }>;
    update(id: string, changes: JsonObject): Promise<{ conversation: ConversationSummary }>;
    pin(id: string, pinned: boolean): Promise<{ conversation: ConversationSummary }>;
    archive(id: string, archived: boolean): Promise<{ conversation: ConversationSummary }>;
    resume(id: string): Promise<ConversationTranscript>;
    export(id: string): Promise<ExportResult>;
  };
  models: { list(): Promise<{ data: CatalogEntry[] }> };
  generations: {
    start(input: JsonObject): Promise<{ id: string; state: string }>;
    cancel(id: string): Promise<{ id: string; state: string }>;
    subscribe(id: string, onEvent: (event: GenerationEvent) => void,
      onClose: (reason?: string) => void): () => void;
  };
  attachments: {
    pick(conversationId: string): Promise<AttachmentUploadResult[]>;
    upload(conversationId: string, input: AttachmentUploadInput): Promise<AttachmentUploadResult>;
    remove(id: string): Promise<JsonObject>;
  };
  settings: {
    get(): Promise<JsonObject>;
    update(changes: JsonObject): Promise<JsonObject>;
  };
  localInference: { stop(): Promise<JsonObject> };
  desktop: { status(): Promise<DesktopStatus> };
  files: {
    find(query: string, scope?: "project" | "desktop"): Promise<JsonObject>;
    read(path: string, scope?: "project" | "desktop"): Promise<JsonObject>;
    open(path: string, scope?: "project" | "desktop"): Promise<JsonObject>;
  };
  actions: {
    inventory(): Promise<WindowsActionInventory>;
    select(rootId: string, documentRef: string): Promise<WindowsActionSelection>;
    open(proposal: WindowsActionProposal): Promise<WindowsActionResult>;
  };
  fileTransactions: {
    loadEditSource(input: FileTransactionEditSourceInput): Promise<FileTransactionEditSourceResult>;
    discardEditSource(): Promise<FileTransactionPreviewDiscardResult>;
    prepare(input: FileTransactionPrepareInput): Promise<FileTransactionPrepareResult>;
    execute(previewId: string): Promise<FileTransactionPublicRecord>;
    discardPreview(previewId: string): Promise<FileTransactionPreviewDiscardResult>;
    list(taskId: string): Promise<{ readonly transactions: readonly FileTransactionPublicRecord[] }>;
    reconcile(input: FileTransactionReconcileInput): Promise<FileTransactionReconcileResult>;
    recoveryOptions(input: FileRecoveryOptionsInput): Promise<FileRecoveryOptionsResult>;
    prepareRecovery(input: FileRecoveryPrepareInput): Promise<FileRecoveryPrepareResult>;
    executeRecovery(previewId: string): Promise<FileTransactionPublicRecord>;
    prepareUndo(input: FileUndoPrepareInput): Promise<FileTransactionPrepareResult>;
    executeUndo(previewId: string): Promise<FileTransactionPublicRecord>;
  };
  chat: {
    send(content: string, attachmentIds?: string[]): Promise<{ ok: boolean }>;
    onInbound(listener: (payload: { content: string; attachmentIds: string[] }) => void): () => void;
  };
  session: {
    publish(payload: JsonObject): Promise<{ ok: boolean }>;
    onEvent(listener: (payload: JsonObject) => void): () => void;
  };
  presence: {
    displays(request?: PresenceDisplaysRequest): Promise<PresenceDisplaysResult>;
    detach(): Promise<{ ok: boolean }>;
    attach(): Promise<{ ok: boolean }>;
    micro(): Promise<{ ok: boolean }>;
    hideToTray(): Promise<{ ok: boolean }>;
    showMain(): Promise<{ ok: boolean }>;
    onDocked(listener: () => void): () => void;
    onMicroClosed(listener: () => void): () => void;
  };
  voice: {
    probe(): Promise<{ ok: boolean; reason?: string; error?: string }>;
    transcribe(input: { pcm16leBase64: string; sampleRateHz: number }): Promise<{
      ok: boolean; text?: string; error?: string;
    }>;
    speak(text: string, voice?: string): Promise<{ ok: boolean; error?: string }>;
    stop(): Promise<{ ok: boolean }>;
    arm(): Promise<{ ok: boolean }>;
    output(): Promise<{ ok: boolean; enabled: boolean }>;
    setOutput(enabled: boolean): Promise<{ ok: boolean; enabled: boolean }>;
    onUtterance(listener: (payload: { text: string; role: string }) => void): () => void;
    onOutput(listener: (payload: { enabled: boolean }) => void): () => void;
    setListening(on: boolean): Promise<{ ok: boolean; listening: boolean }>;
    onListening(listener: (payload: { listening: boolean; ownerId?: number | null }) => void): () => void;
    onSpeaking(listener: (payload: { active: boolean }) => void): () => void;
  };
  operator: {
    loadSelected(route: string): Promise<OperatorLifecycleReceipt>;
    unloadSelected(route: string): Promise<OperatorLifecycleReceipt>;
    unloadAll(): Promise<OperatorLifecycleReceipt>;
  };
  gateway: { start(): Promise<{ ok: boolean; error?: string }> };
  clipboard: { writeText(text: string): Promise<boolean> };
  appCommands: { subscribe(listener: (command: NativeCommand) => void): () => void };
  openExternal(url: string): Promise<boolean>;
}

export const IPC_CHANNELS = [
  "local-intelligence:goals:list",
  "local-intelligence:goals:create",
  "local-intelligence:goals:get",
  "local-intelligence:goals:pause",
  "local-intelligence:goals:resume",
  "local-intelligence:goals:cancel",
  "local-intelligence:goals:import",
  "local-intelligence:goals:events",
  "local-intelligence:goals:projects",
  "local-intelligence:goals:pick-root",
  "local-intelligence:goals:current-project-root",
  "local-intelligence:goals:current-project",
  "local-intelligence:goals:entries",
  "local-intelligence:health",
  "local-intelligence:conversations:list",
  "local-intelligence:conversations:create",
  "local-intelligence:conversations:update",
  "local-intelligence:conversations:pin",
  "local-intelligence:conversations:archive",
  "local-intelligence:conversations:resume",
  "local-intelligence:conversations:export",
  "local-intelligence:models:list",
  "local-intelligence:generations:start",
  "local-intelligence:generations:cancel",
  "local-intelligence:generations:subscribe",
  "local-intelligence:generations:unsubscribe",
  "local-intelligence:generation:event",
  "local-intelligence:generation:closed",
  "local-intelligence:attachments:pick",
  "local-intelligence:attachments:upload",
  "local-intelligence:attachments:remove",
  "local-intelligence:settings:get",
  "local-intelligence:settings:update",
  "local-intelligence:local-inference:stop",
  "local-intelligence:desktop:status",
  "local-intelligence:files:find",
  "local-intelligence:files:read",
  "local-intelligence:files:open",
  "local-intelligence:actions:inventory",
  "local-intelligence:actions:select",
  "local-intelligence:actions:open",
  "local-intelligence:file-transactions:edit-source:load",
  "local-intelligence:file-transactions:edit-source:discard",
  "local-intelligence:file-transactions:prepare",
  "local-intelligence:file-transactions:execute",
  "local-intelligence:file-transactions:preview:discard",
  "local-intelligence:file-transactions:list",
  "local-intelligence:file-transactions:reconcile",
  "local-intelligence:file-transactions:recovery:options",
  "local-intelligence:file-transactions:recovery:prepare",
  "local-intelligence:file-transactions:recovery:execute",
  "local-intelligence:file-transactions:undo:prepare",
  "local-intelligence:file-transactions:undo:execute",
  "local-intelligence:chat:send",
  "local-intelligence:chat:inbound",
  "local-intelligence:session:publish",
  "local-intelligence:session:event",
  "local-intelligence:presence:displays",
  "local-intelligence:presence:detach",
  "local-intelligence:presence:attach",
  "local-intelligence:presence:micro",
  "local-intelligence:presence:hide-to-tray",
  "local-intelligence:presence:show-main",
  "local-intelligence:presence:docked",
  "local-intelligence:voice:probe",
  "local-intelligence:voice:transcribe",
  "local-intelligence:voice:speak",
  "local-intelligence:voice:stop",
  "local-intelligence:voice:arm",
  "local-intelligence:voice:output",
  "local-intelligence:voice:set-output",
  "local-intelligence:voice:utterance",
  "local-intelligence:voice:output-changed",
  "local-intelligence:voice:listening",
  "local-intelligence:voice:speaking",
  "local-intelligence:voice:set-listening",
  "local-intelligence:presence:micro-closed",
  "local-intelligence:operator:load-selected",
  "local-intelligence:operator:unload-selected",
  "local-intelligence:operator:unload-all",
  "local-intelligence:gateway:start",
  "local-intelligence:clipboard:write-text",
  "local-intelligence:app-command",
  "local-intelligence:external:open"
] as const;

export type IpcChannel = typeof IPC_CHANNELS[number];

declare global {
  interface Window { localIntelligence: LocalIntelligenceApi }
}
