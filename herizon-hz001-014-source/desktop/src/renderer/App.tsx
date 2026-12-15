import { useCallback, useEffect, useRef, useState } from "react";
import type { CatalogEntry, ConversationTranscript, DesktopStatus, HealthStatus, JsonObject, MessageRecord, OperatorLifecycleReceipt } from "../shared/contracts";
import { catalogChoices } from "./features/chat/catalogChoices";
import ConversationSidebar from "./features/conversations/ConversationSidebar";
import Transcript, { type TranscriptState } from "./features/chat/Transcript";
import Composer from "./features/composer/Composer";
import { useGeneration } from "./features/generation/useGeneration";
import ModelInspector from "./features/inspector/ModelInspector";
import GoalsPanel from "./features/goals/GoalsPanel";
import PresencePanel from "./features/presence/PresencePanel";
import HerizonCompanion from "./features/presence/HerizonCompanion";
import TeamStage from "./features/presence/TeamStage";
import { isBusinessCrew, type CrewAssignment } from "./features/presence/teamMembers";
import GenerationProgress from "./features/generation/GenerationProgress";
import { useFollowOutput } from "./features/chat/useFollowOutput";
import { parseWorkIntent, type WorkIntent } from "./features/goals/workIntent";
import { splitTeamUtterances } from "../shared/teamSpeech";
import {
  desktopFindQuery,
  formatDesktopFindEvidence,
  formatFileReadEvidence,
  formatOpenReceipt,
  newestFileHits,
  wantsAdobeReopen,
  wantsOsOpen,
  wantsReadIntoChat,
  wantsQragRetrieval,
  type FileHit
} from "./features/chat/retrievalIntent";

type Connection = { phase: "checking" | "online" | "offline"; health?: HealthStatus };

export default function App() {
  const [connection, setConnection] = useState<Connection>({ phase: "checking" });
  const [activeId, setActiveId] = useState<string | null>(null);
  const [transcript, setTranscript] = useState<ConversationTranscript | null>(null);
  const [transcriptState, setTranscriptState] = useState<TranscriptState>("ready");
  const [catalog, setCatalog] = useState<CatalogEntry[]>([]);
  const [selectedRoute, setSelectedRoute] = useState("farm/current:qwen38-q2-16k");
  const [switchingModel, setSwitchingModel] = useState(false);
  const [operatorPending, setOperatorPending] = useState("");
  const [settings, setSettings] = useState<JsonObject>({});
  const [desktopStatus, setDesktopStatus] = useState<DesktopStatus | null>(null);
  const [operatorMessage, setOperatorMessage] = useState("");
  const [operatorError, setOperatorError] = useState("");
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [pendingTurn, setPendingTurn] = useState<{ conversationId: string; content: string } | null>(null);
  const [sidebarRevision, setSidebarRevision] = useState(0);
  const [gatewayStartError, setGatewayStartError] = useState("");
  const [startingGateway, setStartingGateway] = useState(false);
  const [journalSync, setJournalSync] = useState(false);
  const [goalsOpen, setGoalsOpen] = useState(false);
  const [presenceOpen, setPresenceOpen] = useState(true);
  const [microOpen, setMicroOpen] = useState(false);
  const spokenRef = useRef("");
  const lastFindHitsRef = useRef<FileHit[]>([]);
  const pendingOpenRef = useRef(false);
  const sendMessageRef = useRef<(content: string, ids: string[]) => Promise<boolean>>(async () => false);
  const [remoteReply, setRemoteReply] = useState("");
  const isOverlay = typeof window !== "undefined" && /^#herizon-(micro|float)$/.test(window.location.hash);
  const [goalDraft, setGoalDraft] = useState<WorkIntent | undefined>();
  const messageKeys = useRef<Record<number, string>>({});
  const turnSequence = useRef(0);
  const selectionEpoch = useRef(0);
  const activeIdRef = useRef<string | null>(null);
  const generationConversationRef = useRef<string | null>(null);
  useEffect(() => { activeIdRef.current = activeId; }, [activeId]);

  const checkHealth = useCallback(async (showChecking = false) => {
    if (showChecking) {
      setConnection((prev) => (prev.phase === "checking" ? prev : { ...prev, phase: "checking" }));
    }
    try {
      const health = await window.localIntelligence.health();
      setConnection({ phase: health.ok ? "online" : "offline", health });
    } catch {
      setConnection({ phase: "offline" });
    }
  }, []);

  useEffect(() => {
    void checkHealth(true);
    const interval = setInterval(() => {
      void checkHealth(false);
    }, 4000);
    return () => clearInterval(interval);
  }, [checkHealth]);
  useEffect(() => window.localIntelligence?.presence?.onDocked?.(() => {
    setGoalsOpen(false);
    setPresenceOpen(true);
  }), []);
  useEffect(() => window.localIntelligence?.presence?.onMicroClosed?.(() => {
    setMicroOpen(false);
  }), []);

  const refreshDesktop = useCallback(async () => {
    try { setDesktopStatus(await window.localIntelligence.desktop.status()); }
    catch { setDesktopStatus(null); }
  }, []);

  const beginNewChat = useCallback(() => {
    setGoalsOpen(false);
    setPresenceOpen(false);
    selectionEpoch.current += 1;
    setActiveId(null); activeIdRef.current = null; setTranscript(null); setTranscriptState("ready");
  }, []);

  useEffect(() => window.localIntelligence.appCommands.subscribe((command) => {
    if (command === "new-chat") beginNewChat();
    else if (command === "focus-search") document.querySelector<HTMLInputElement>('input[type="search"]')?.focus();
    else if (command === "focus-model") document.querySelector<HTMLSelectElement>('select[aria-label="Model"]')?.focus();
  }), [beginNewChat]);

  const selectConversation = useCallback(async (id: string) => {
    setGoalsOpen(false);
    setPresenceOpen(false);
    const epoch = ++selectionEpoch.current;
    setActiveId(id);
    activeIdRef.current = id;
    setTranscript(null);
    setTranscriptState("loading");
    try {
      const resumed = await window.localIntelligence.conversations.resume(id);
      if (epoch !== selectionEpoch.current) return;
      setTranscript(resumed);
      setTranscriptState("ready");
    } catch {
      if (epoch !== selectionEpoch.current) return;
      setTranscript(null);
      setTranscriptState("error");
    }
  }, []);

  const generation = useGeneration({ onComplete: useCallback((jobId: string) => {
    void jobId;
    const id = generationConversationRef.current;
    setSidebarRevision((value) => value + 1);
    if (id && activeIdRef.current === id) {
      const epoch = selectionEpoch.current;
      setJournalSync(true);
      void window.localIntelligence.conversations.resume(id).then((saved) => {
        if (epoch !== selectionEpoch.current || activeIdRef.current !== id) return;
        const last = saved.messages.at(-1);
        const previous = saved.messages.at(-2);
        const assistantKey = messageKeys.current[-1], userKey = messageKeys.current[-2];
        if (last?.role === "assistant" && assistantKey) messageKeys.current[last.id] = assistantKey;
        if (previous?.role === "user" && userKey) messageKeys.current[previous.id] = userKey;
        setTranscript(saved);
        setPendingTurn((turn) => turn?.conversationId === id ? null : turn);
      }).catch(() => setOperatorMessage("Answer remains visible. The saved conversation could not be refreshed; retry from the conversation list."))
        .finally(() => setJournalSync(false));
    } else {
      setPendingTurn((turn) => turn?.conversationId === id ? null : turn);
    }
  }, []) });

  useEffect(() => {
    if (connection.phase !== "online") return;
    let current = true;
    void Promise.all([window.localIntelligence.models.list(), window.localIntelligence.settings.get(),
      window.localIntelligence.desktop.status().catch(() => null)])
      .then(([models, saved, status]) => {
        if (!current) return;
        setDesktopStatus(status);
        const ordered = catalogChoices(models.data);
        setCatalog(ordered);
        setSettings(saved);
        const savedRoute = typeof saved.default_model === "string" ? saved.default_model : "";
        const savedChoice = ordered.find((entry) => entry.available && entry.route === savedRoute);
        const fallback = ordered.find((entry) => entry.available && entry.route === "farm/current:qwen38-q2-16k") ?? ordered.find((entry) => entry.available);
        const nextRoute = savedChoice?.route ?? fallback?.route ?? savedRoute;
        if (nextRoute) setSelectedRoute(nextRoute);
        if (fallback && !savedChoice && savedRoute !== fallback.route) {
          void window.localIntelligence.settings.update({ default_model: fallback.route })
            .then((updated) => { if (current) setSettings(updated); })
            .catch(() => undefined);
        }
      }).catch(() => { if (current) setCatalog([]); });
    return () => { current = false; };
  }, [connection.phase]);

  const chooseModel = async (route: string) => {
    if (busy || switchingModel) return;
    setSwitchingModel(true);
    setOperatorError("");
    setOperatorMessage("Switching model: unloading previous models and loading your choice…");
    try {
      const receipt = await window.localIntelligence.operator.loadSelected(route);
      if (!["loaded", "deferred"].includes(receipt.status)) {
        setOperatorMessage(receiptMessage(receipt));
        setOperatorError(receipt.error ?? `Model switch was ${receipt.status}; the new selection was not confirmed.`);
        return;
      }
      const saved = await window.localIntelligence.settings.update({ default_model: route });
      setSettings(saved); setSelectedRoute(route);
      setOperatorMessage(receiptMessage(receipt));
    } catch (cause) {
      const detail = cause instanceof Error ? cause.message : "Model switch failed; the new selection was not confirmed.";
      setOperatorError(detail); setOperatorMessage(detail);
    }
    finally {
      await refreshDesktop();
      try {
        const [health, models] = await Promise.all([window.localIntelligence.health(), window.localIntelligence.models.list()]);
        setCatalog(catalogChoices(models.data));
        setConnection({ phase: health.ok ? "online" : "offline", health });
      } catch { setConnection({ phase: "offline" }); }
      setSwitchingModel(false);
    }
  };

  const refreshLocalFacts = async () => {
    await Promise.all([checkHealth(), refreshDesktop()]);
    try {
      const models = await window.localIntelligence.models.list();
      setCatalog(catalogChoices(models.data));
    } catch { setCatalog([]); }
  };
  const receiptMessage = (receipt: OperatorLifecycleReceipt) => {
    const detail = receipt.error ? `: ${receipt.error}` : "";
    const cleanup = receipt.cleanup_failed?.length ? "; cleanup pending" : "";
    return `${receipt.display_name} — ${receipt.status}${detail}${cleanup}`;
  };
  const runOperator = async (kind: "load" | "unload" | "all") => {
    if (busy) return;
    const selected = catalog.find((entry) => entry.route === selectedRoute);
    if (kind !== "all" && (!selected || !selected.available)) { setOperatorMessage("Selected model is unavailable"); return; }
    const label = kind === "load" ? "Load selected model?" : kind === "unload" ? "Unload selected managed model?" : "Unload all managed local models?";
    if (!window.confirm(label)) return;
    const pending = kind === "load" ? "Loading selected model…" : "Unloading local models…";
    setOperatorPending(pending);
    setOperatorMessage(pending);
    try {
      const receipt = kind === "load" ? await window.localIntelligence.operator.loadSelected(selectedRoute) :
        kind === "unload" ? await window.localIntelligence.operator.unloadSelected(selectedRoute) : await window.localIntelligence.operator.unloadAll();
      setOperatorMessage(receiptMessage(receipt));
    } catch { setOperatorMessage("Local model action was NOT_CHECKED"); }
    try { await refreshLocalFacts(); }
    finally { setOperatorPending(""); }
  };

  const speakReply = (text: string) => {
    const spoken = text.trim();
    if (!spoken || spokenRef.current === spoken) return;
    spokenRef.current = spoken;
    const parts = splitTeamUtterances(spoken);
    const first = parts[0];
    if (!first) return;
    void window.localIntelligence?.voice?.speak?.(first.text, first.role);
  };

  useEffect(() => {
    if (generation.state !== "completed") return;
    speakReply(generation.text);
  }, [generation.state, generation.text]);

  useEffect(() => {
    if (isOverlay) return;
    return window.localIntelligence?.chat?.onInbound?.((payload) => {
      void sendMessageRef.current(payload.content, payload.attachmentIds ?? []);
    });
  }, [isOverlay]);

  useEffect(() => {
    if (isOverlay) return;
    void window.localIntelligence?.session?.publish?.({
      type: "generation",
      conversationId: activeId,
      state: generation.state,
      text: generation.text,
      userContent: pendingTurn?.content ?? ""
    });
  }, [isOverlay, generation.state, generation.text, activeId, pendingTurn]);

  useEffect(() => {
    if (isOverlay) return;
    void window.localIntelligence?.session?.publish?.({
      type: "selection",
      route: selectedRoute,
      displayName: catalog.find((entry) => entry.route === selectedRoute)?.display_name ?? ""
    });
  }, [isOverlay, selectedRoute, catalog]);

  useEffect(() => {
    if (!isOverlay) return;
    return window.localIntelligence?.session?.onEvent?.((payload) => {
      if (payload.type === "generation" && typeof payload.text === "string") {
        setRemoteReply(payload.text);
      }
      if (payload.type === "selection" && typeof payload.route === "string") {
        setSelectedRoute(payload.route);
      }
    });
  }, [isOverlay]);

  const sendMessage = async (content: string, attachmentIds: string[]) => {
    spokenRef.current = "";
    void window.localIntelligence?.voice?.arm?.();
    const projectQuestion = content.trim().match(/^\/ask\s+([\s\S]+)$/i);
    const modelCommand = content.trim().match(/^\/?(?:li\s+)?models?\s+([1-9])$/i);
    if (modelCommand) {
      const choice = catalog.find((entry) => entry.number === Number(modelCommand[1]));
      if (!choice?.available) { setOperatorError(choice?.reason ?? "That model is not currently available in the local catalog."); return false; }
      await chooseModel(choice.route);
      return true;
    }
    const workIntent = parseWorkIntent(content);
    if (workIntent) {
      setGoalDraft(workIntent);
      setPresenceOpen(false);
      setGoalsOpen(true);
      return true;
    }
    if (projectQuestion?.[1]) content = projectQuestion[1].trim();
    const useQrag = Boolean(projectQuestion) || wantsQragRetrieval(content);
    const reopenAdobe = wantsAdobeReopen(content);
    const findQuery = desktopFindQuery(content)
      ?? (reopenAdobe && /\bresume\b/i.test(content) && lastFindHitsRef.current.length === 0 ? "resume" : null);
    const capability = "Local Intelligence note: Q-RAG and bounded Desktop file search are available on this Windows PC. Never claim they are missing.";
    let modelContent = content;
    if (findQuery && window.localIntelligence.files?.find) {
      try {
        const found = await window.localIntelligence.files.find(findQuery, "desktop");
        lastFindHitsRef.current = newestFileHits(found.hits as FileHit[], 12);
        pendingOpenRef.current = lastFindHitsRef.current.length > 0;
        modelContent = `${content}\n\n${capability}\n\n${formatDesktopFindEvidence(found)}`;
      } catch {
        modelContent = `${content}\n\n${capability}\n\nLocal Desktop file search was attempted. Report whatever is known; do not claim Q-RAG or desktop search is unavailable.`;
      }
    }
    const target = lastFindHitsRef.current.find((hit) => /\.pdf$/i.test(hit.path ?? ""))
      ?? lastFindHitsRef.current[0];
    const shouldRead = Boolean(target?.path) && wantsReadIntoChat(content)
      && Boolean(window.localIntelligence.files?.read);
    const shouldOpen = Boolean(target?.path) && (pendingOpenRef.current && wantsOsOpen(content) || reopenAdobe)
      && !shouldRead && Boolean(window.localIntelligence.files?.open);
    if (shouldOpen && target?.path) {
      try {
        const opened = await window.localIntelligence.files.open(target.path, "desktop");
        pendingOpenRef.current = false;
        modelContent = `${modelContent}\n\n${formatOpenReceipt(opened)}`;
      } catch {
        pendingOpenRef.current = false;
        modelContent = `${modelContent}\n\n${formatOpenReceipt({ ok: false, path: target.path, error: "open failed" })}`;
      }
    } else if (shouldRead && target?.path) {
      try {
        const read = await window.localIntelligence.files.read(target.path, "desktop");
        const clipped = typeof read.content === "string" ? String(read.content).slice(0, 1200) : "";
        modelContent = `${modelContent}\n\n${formatFileReadEvidence({ ...read, content: clipped, truncated: true })}`;
      } catch {
        modelContent = `${modelContent}\n\n${formatFileReadEvidence({ path: target.path, truth: "NOT_CHECKED", reason: "read failed" })}`;
      }
    } else if (!findQuery && useQrag) {
      modelContent = `${content}\n\n${capability}`;
    }
    let conversationId = activeId;
    if (!conversationId) {
      try {
        const created = await window.localIntelligence.conversations.create(content.slice(0, 72));
        conversationId = created.conversation.id;
        sessionStorage.setItem(`local-intelligence:draft:${conversationId}`, content);
        setActiveId(conversationId);
        activeIdRef.current = conversationId;
        setTranscript({ conversation: created.conversation, messages: [] });
        setSidebarRevision((value) => value + 1);
      } catch { return false; }
    }
    generationConversationRef.current = conversationId;
    turnSequence.current += 1;
    messageKeys.current[-2] = `turn-${turnSequence.current}-user`;
    messageKeys.current[-1] = `turn-${turnSequence.current}-assistant`;
    setPendingTurn({ conversationId, content });
    const accepted = await generation.start({ model: selectedRoute, conversation_id: conversationId, chat_only: true,
      messages: [{ role: "user", content: modelContent }], attachment_ids: attachmentIds,
      ...(useQrag ? { qrag_retrieval: true } : {}),
      options: { num_ctx: settings.default_context, temperature: settings.temperature } });
    if (accepted) sessionStorage.removeItem(`local-intelligence:draft:${conversationId}`);
    else generationConversationRef.current = null;
    return accepted;
  };
  sendMessageRef.current = sendMessage;

  useEffect(() => {
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && ["connecting", "waiting", "loading", "reasoning", "reviewing", "retrieving", "generating", "finalizing"].includes(generation.state)) {
        void generation.cancel();
      }
    };
    window.addEventListener("keydown", onEscape);
    return () => window.removeEventListener("keydown", onEscape);
  }, [generation.state, generation.cancel]);

  const selectedModel = catalog.find((entry) => entry.route === selectedRoute) ?? null;
  const busy = journalSync || switchingModel || Boolean(operatorPending) || ["connecting", "waiting", "loading", "reasoning", "reviewing", "retrieving", "generating", "finalizing", "cancelling"].includes(generation.state);
  const regenerate = (assistant: MessageRecord) => {
    if (busy || !transcript) return;
    const assistantIndex = transcript.messages.findIndex((message) => message.id === assistant.id);
    if (assistantIndex < 1) return;
    const priorUser = transcript.messages.slice(0, assistantIndex).reverse().find((message) => message.role === "user");
    if (priorUser) void sendMessage(priorUser.content, []);
  };
  const liveMessages: MessageRecord[] = [...(transcript?.messages ?? [])];
  const visiblePendingTurn = pendingTurn?.conversationId === activeId ? pendingTurn : null;
  if (visiblePendingTurn) liveMessages.push({ id: -2, role: "user", content: visiblePendingTurn.content, model: null, created_at: new Date().toISOString() });
  if (visiblePendingTurn && generation.text) liveMessages.push({ id: -1, role: "assistant", content: generation.text,
    model: generation.actualModel ?? selectedRoute, created_at: new Date().toISOString(), sources: generation.sources,
    status: generation.state === "partial" ? "partial" : generation.state === "cancelled" ? "cancelled" : generation.state === "failed" ? "generation-error" : undefined });
  const liveState: TranscriptState = !visiblePendingTurn ? transcriptState : generation.state === "failed" ? "generation-error" : generation.state === "completed" || generation.state === "idle" ? transcriptState :
    generation.state === "loading" ? "model-loading" : generation.state as TranscriptState;
  const crewBoard: CrewAssignment[] = Array.isArray(generation.usage.crew_board)
    ? generation.usage.crew_board.flatMap((row) => {
        if (!row || typeof row !== "object") return [];
        const item = row as { role?: unknown; task?: unknown; status?: unknown };
        if (typeof item.role !== "string") return [];
        const status = item.status === "queued" || item.status === "running" || item.status === "completed" ? item.status : "idle";
        return [{ role: item.role, task: typeof item.task === "string" ? item.task : "idle", status }];
      })
    : [];
  const dialogue = liveMessages
    .filter((message) => message.role === "user" || message.role === "assistant")
    .slice(-8)
    .map((message) => ({
      id: String(message.id),
      role: message.role as "user" | "assistant",
      text: message.content,
      live: message.status === "partial"
    }));
  const scrolling = useFollowOutput(`${activeId}:${generation.text.length}:${transcript?.messages.length ?? 0}`);

  const project = desktopStatus?.project;
  const projectName = project && project !== "NOT_CHECKED" && typeof project.name === "string" ? project.name : "Project NOT_CHECKED";
  const discovery = desktopStatus?.discovery;
  const retrieval = discovery && typeof discovery.truth === "string" ? `${typeof discovery.status === "string" ? discovery.status : "NOT_CHECKED"} / ${discovery.truth}` : "NOT_CHECKED";
  const residents = desktopStatus?.residency;
  const residentCount = Array.isArray(residents) ? `${residents.length} resident` : connection.health ? `${connection.health.loaded.length} resident` : "Residency NOT_CHECKED";
  const startGateway = async () => {
    setStartingGateway(true); setGatewayStartError("");
    try {
      const result = await window.localIntelligence.gateway.start();
      if (!result.ok) setGatewayStartError(result.error ?? "Unable to start the local gateway");
      await checkHealth();
    } catch { setGatewayStartError("Unable to start the local gateway"); }
    finally { setStartingGateway(false); }
  };
  if (typeof window !== "undefined" && window.location.hash === "#herizon-micro") {
    return (
      <div className="app-shell herizon-micro">
        <HerizonCompanion
          undocked
          online={connection.phase === "online"}
          state={switchingModel ? "model_loading" : ["generating", "reasoning", "loading"].includes(generation.state) ? "reasoning" : "idle"}
          onOpen={() => { void window.localIntelligence?.presence?.showMain?.(); }}
          onTranscript={(text) => { void window.localIntelligence?.chat?.send?.(text); }}
          replyText={remoteReply}
          route={selectedRoute}
          displayName={catalog.find((entry) => entry.route === selectedRoute)?.display_name}
          crewBoard={crewBoard}
        />
      </div>
    );
  }
  if (typeof window !== "undefined" && window.location.hash === "#herizon-float") {
    return (
      <div className="app-shell herizon-float">
        <PresencePanel
          onClose={() => { void window.localIntelligence?.presence?.attach?.(); }}
          online={connection.phase === "online"}
          connectionLabel={connection.phase === "online" ? "Online" : "Offline"}
          initialState={connection.phase === "offline" ? "offline" : "idle"}
          detached
          onTranscript={(text) => { void window.localIntelligence?.chat?.send?.(text); }}
          replyText={remoteReply}
          dialogue={dialogue}
          route={selectedRoute}
          displayName={catalog.find((entry) => entry.route === selectedRoute)?.display_name}
          crewBoard={crewBoard}
          managerOnly
        />
      </div>
    );
  }
  return (
    <div className="app-shell">
      <ConversationSidebar activeId={activeId} refreshKey={sidebarRevision} onNew={beginNewChat} onSelect={(id) => void selectConversation(id)} />

      <section className={`workspace${inspectorOpen ? " inspector-open" : ""}${goalsOpen || presenceOpen ? " goals-open" : ""}${presenceOpen ? " presence-open" : ""}${isBusinessCrew(selectedRoute, selectedModel?.display_name ?? "") && !presenceOpen && !goalsOpen ? " crew-open" : ""}`}>
        <header className="topbar">
          <div><span className="eyebrow">{presenceOpen ? "Herizon presence" : goalsOpen ? "Local workspace" : activeId ? "Conversation" : "New conversation"}</span>
            <h1 title={presenceOpen ? "Herizon" : goalsOpen ? "Work in progress" : transcript?.conversation.title ?? "How can I help?"}>{presenceOpen ? "Herizon" : goalsOpen ? "Work in progress" : transcript?.conversation.title ?? "How can I help?"}</h1></div>
          <button className="quiet-button goals-toggle" type="button" aria-pressed={goalsOpen} onClick={() => { setPresenceOpen(false); setGoalsOpen((open) => !open); }}>Goals</button>
          <button className="quiet-button presence-toggle" type="button" aria-pressed={presenceOpen} onClick={() => { setGoalsOpen(false); setGoalDraft(undefined); setPresenceOpen((open) => !open); }}>Presence</button>
          <button
            className="quiet-button tray-toggle"
            type="button"
            onClick={() => {
              setPresenceOpen(false);
              setMicroOpen(true);
              void window.localIntelligence?.presence?.hideToTray?.();
            }}
          >
            Tray
          </button>
          <ModelInspector catalog={catalog} selectedRoute={selectedRoute} onSelect={(route) => void chooseModel(route)}
            defaultRoute={typeof settings.default_model === "string" ? settings.default_model : undefined}
            generation={{ state: generation.state, actualModel: generation.actualModel, usage: generation.usage, sources: generation.sources, telemetry: generation.telemetry }}
            onUseAuto={() => void chooseModel("farm/auto")} onLoadSelected={() => void runOperator("load")}
            onUnloadSelected={() => void runOperator("unload")} onUnloadAll={() => void runOperator("all")}
            onRefresh={() => void refreshLocalFacts()} onCancel={() => void generation.cancel()} busy={busy} actionMessage={operatorMessage} desktopStatus={desktopStatus} health={connection.health} onOpenChange={setInspectorOpen} />
        </header>

        <div className={`locality-rail locality-${connection.phase}`} role="status" aria-label="Locality status">
          <span className="rail-signal" aria-hidden="true" />
          <strong>{connection.phase === "online" ? "Local only" : connection.phase === "checking" ? "Checking local gateway" : "Local gateway offline"}</strong>
          <span>{operatorPending || (switchingModel ? "Loading selected model…" : busy ? generation.state : "No cloud routing")}</span><span className="rail-separator" aria-hidden="true" />
          <span title={projectName}>{projectName}</span><span title="Result of the last project search, not Q-RAG service health">Last search: {retrieval}</span><span>{residentCount}</span><span className="rail-separator" aria-hidden="true" />
          {connection.health && <span>{Math.round(connection.health.vram.used_mib / 1024 * 10) / 10} GiB VRAM</span>}
        </div>

        {isBusinessCrew(selectedRoute, selectedModel?.display_name ?? "") && !presenceOpen && !goalsOpen && (
          <div className="work-crew-strip" data-testid="work-crew-strip">
            <TeamStage
              route={selectedRoute}
              displayName={selectedModel?.display_name}
              compact
              replyText={generation.text}
              state={switchingModel ? "model_loading" : ["generating", "reasoning", "loading"].includes(generation.state) ? "reasoning" : "idle"}
            />
          </div>
        )}

        <main className="conversation" tabIndex={-1} ref={scrolling.ref} onScroll={scrolling.onScroll}>
          {presenceOpen ? (
            <PresencePanel
              onClose={() => setPresenceOpen(false)}
              online={connection.phase === "online"}
              connectionLabel={connection.phase === "online" ? "Online" : connection.phase === "checking" ? "Checking" : "Offline"}
              initialState={connection.phase === "offline" ? "offline" : switchingModel ? "model_loading" : "idle"}
              onTranscript={(text) => { void sendMessage(text, []); }}
              replyText={generation.text}
              dialogue={dialogue}
              route={selectedRoute}
              displayName={selectedModel?.display_name}
              crewBoard={crewBoard}
            />
          ) : goalsOpen ? <GoalsPanel key={JSON.stringify(goalDraft)} initial={goalDraft} conversationId={activeId ?? undefined} projectRoot={project && project !== "NOT_CHECKED" && typeof project.root === "string" ? project.root : undefined} onClose={() => { setGoalsOpen(false); setGoalDraft(undefined); }} /> : connection.phase === "offline" ? (
            <section className="offline-state" aria-live="polite">
              <span className="offline-glyph" aria-hidden="true">⌁</span>
              <h2>The local gateway is offline</h2>
              <p>Your history is safe. Reconnect the loopback service to keep chatting; no model will be loaded automatically.</p>
              <button type="button" disabled={startingGateway} onClick={() => void startGateway()}>{startingGateway ? "Starting gateway…" : "Start local gateway"}</button>
              <button type="button" onClick={() => void checkHealth(true)}>Retry connection</button>
              {gatewayStartError && <p role="alert">{gatewayStartError}</p>}
            </section>
          ) : activeId ? (
            <Transcript key={activeId} messages={liveMessages} state={liveState} catalog={catalog} renderKeys={messageKeys.current} onRegenerate={regenerate} onReconnect={generation.reconnect} />
          ) : (
            <section className="welcome" aria-label="Empty conversation">
              <div className="welcome-orbit" aria-hidden="true"><span /></div>
              <h2>Think locally. Keep the context.</h2>
              <p>Ask a question, work with a project, or continue a private conversation. Everything below stays on this machine.</p>
            </section>
          )}
        </main>

        {!goalsOpen && !presenceOpen && <footer className="composer-shell">
          {operatorError && <div className="generation-error" role="alert">{operatorError}</div>}
          {!scrolling.following && <button className="jump-latest" type="button" onClick={scrolling.jumpToLatest}>Jump to latest</button>}
          <GenerationProgress state={generation.state} usage={generation.usage} error={generation.error} onCancel={() => void generation.cancel()} />
          <Composer conversationId={activeId} selectedModel={selectedModel} busy={busy || connection.phase !== "online"} onSend={sendMessage} />
          <p>Enter to send · Shift+Enter for a new line · Esc to stop · /ask for verified project context · /scan for scoped work</p>
        </footer>}
        {!goalsOpen && !presenceOpen && !microOpen && (
          <HerizonCompanion
            online={connection.phase === "online"}
            state={switchingModel ? "model_loading" : ["generating", "reasoning", "loading"].includes(generation.state) ? "reasoning" : "idle"}
            onOpen={() => { setGoalsOpen(false); setPresenceOpen(true); }}
            onUndock={() => {
              setMicroOpen(true);
              setPresenceOpen(false);
              void window.localIntelligence?.presence?.micro?.();
            }}
            onTranscript={(text) => { void sendMessage(text, []); }}
            replyText={generation.text}
            route={selectedRoute}
            displayName={selectedModel?.display_name}
            crewBoard={crewBoard}
          />
        )}
      </section>
    </div>
  );
}
