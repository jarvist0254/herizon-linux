import { useEffect, useMemo, useRef, useState } from "react";
import type { ConversationSummary, LocalIntelligenceApi } from "../../../shared/contracts";
import HerizonLogo from "../presence/HerizonLogo";
import "./conversation-sidebar.css";

type ConversationApi = LocalIntelligenceApi["conversations"];

interface ConversationSidebarProps {
  activeId: string | null;
  onSelect(id: string): void;
  onNew?(): void;
  conversations?: ConversationApi;
  pageSize?: number;
  refreshKey?: number;
}

interface ConversationGroup { label: string; conversations: ConversationSummary[] }

const dayStart = (value: Date) => new Date(value.getFullYear(), value.getMonth(), value.getDate()).getTime();

export function groupConversations(rows: ConversationSummary[], now = new Date()): ConversationGroup[] {
  const groups = new Map<string, ConversationSummary[]>();
  for (const conversation of rows) {
    let label: string;
    if (conversation.pinned) {
      label = "Pinned";
    } else {
      const updated = new Date(conversation.updated_at);
      const days = Number.isFinite(updated.getTime()) ?
        Math.max(0, Math.floor((dayStart(now) - dayStart(updated)) / 86_400_000)) : null;
      if (days === null) label = "Older";
      else if (days === 0) label = "Today";
      else if (days === 1) label = "Yesterday";
      else if (days < 7) label = "Previous 7 days";
      else if (days < 30) label = "Previous 30 days";
      else label = new Intl.DateTimeFormat("en-US", { month: "long", year: "numeric" }).format(updated);
    }
    groups.set(label, [...(groups.get(label) ?? []), conversation]);
  }
  const fixedOrder = new Map([
    ["Pinned", 0], ["Today", 1], ["Yesterday", 2],
    ["Previous 7 days", 3], ["Previous 30 days", 4]
  ]);
  return [...groups]
    .map(([label, conversations]) => ({ label, conversations }))
    .sort((left, right) => (fixedOrder.get(left.label) ?? 5) - (fixedOrder.get(right.label) ?? 5));
}

export default function ConversationSidebar({
  activeId, onSelect, onNew, conversations = window.localIntelligence.conversations, pageSize = 30, refreshKey = 0
}: ConversationSidebarProps) {
  const [rows, setRows] = useState<ConversationSummary[]>([]);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [archived, setArchived] = useState(false);
  const [phase, setPhase] = useState<"loading" | "ready" | "error">("loading");
  const [hasMore, setHasMore] = useState(false);
  const [menuId, setMenuId] = useState<string | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [actionMessage, setActionMessage] = useState("");
  const [loadingPage, setLoadingPage] = useState(false);
  const navRef = useRef<HTMLElement>(null);
  const viewEpoch = useRef(0);
  const currentView = useRef({ epoch: 0, query: "", archived: false });
  const inFlightPages = useRef(new Set<string>());

  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(search.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [search]);

  const load = async (offset = 0, options: {
    epoch?: number; requestedQuery?: string; requestedArchived?: boolean; reset?: boolean
  } = {}) => {
    const epoch = options.epoch ?? viewEpoch.current;
    const requestedQuery = options.requestedQuery ?? query;
    const requestedArchived = options.requestedArchived ?? archived;
    const reset = options.reset ?? offset === 0;
    const key = `${epoch}:${offset}`;
    if (inFlightPages.current.has(key)) return;
    inFlightPages.current.add(key);
    if (reset) setPhase("loading"); else setLoadingPage(true);
    try {
      const result = await conversations.list({ q: requestedQuery, archived: requestedArchived, limit: pageSize, offset });
      if (epoch !== viewEpoch.current) return;
      setRows((current) => {
        const merged = reset ? result.data : [...current, ...result.data];
        return [...new Map(merged.map((item) => [item.id, item])).values()];
      });
      setHasMore(result.data.length === pageSize);
      setPhase("ready");
    } catch {
      if (epoch === viewEpoch.current) setPhase("error");
    } finally {
      inFlightPages.current.delete(key);
      if (epoch === viewEpoch.current) setLoadingPage(false);
    }
  };

  useEffect(() => {
    const epoch = ++viewEpoch.current;
    currentView.current = { epoch, query, archived };
    setRows([]);
    setHasMore(false);
    void load(0, { epoch, requestedQuery: query, requestedArchived: archived, reset: true });
  }, [query, archived, refreshKey]); // API object is intentionally stable through preload.

  const mutate = async (operation: () => Promise<unknown>) => {
    const operationEpoch = currentView.current.epoch;
    setMenuId(null);
    try {
      await operation();
      const view = currentView.current;
      if (view.epoch !== operationEpoch) return;
      await load(0, { epoch: view.epoch, requestedQuery: view.query,
        requestedArchived: view.archived, reset: true });
    } catch {
      if (currentView.current.epoch === operationEpoch) setPhase("error");
    }
  };

  const create = async () => {
    try {
      const result = await conversations.create("New conversation");
      setRows((current) => [result.conversation, ...current]);
      onSelect(result.conversation.id);
    } catch { setPhase("error"); }
  };

  const exportConversation = async (id: string) => {
    setMenuId(null);
    setActionMessage("");
    try {
      const result = await conversations.export(id);
      if (result.saved) setActionMessage("Conversation exported");
      else if (result.error) setActionMessage(result.error);
    } catch {
      setActionMessage("Unable to save conversation export");
    }
  };

  const commitRename = (conversation: ConversationSummary) => {
    const title = renameValue.trim();
    setRenamingId(null);
    if (title && title !== conversation.title) {
      void mutate(() => conversations.update(conversation.id, { title }));
    }
  };

  const moveFocus = (event: React.KeyboardEvent<HTMLElement>) => {
    if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
    const buttons = [...(navRef.current?.querySelectorAll<HTMLButtonElement>("[data-conversation-button]") ?? [])];
    const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
    if (index < 0 || buttons.length === 0) return;
    event.preventDefault();
    const delta = event.key === "ArrowDown" ? 1 : -1;
    buttons[(index + delta + buttons.length) % buttons.length]?.focus();
  };

  const groups = useMemo(() => groupConversations(rows), [rows]);

  return (
    <nav className="sidebar" aria-label="Conversations" ref={navRef} onKeyDown={moveFocus}>
      <div className="brand-lockup">
        <HerizonLogo size={30} title="Herizon" />
        <div><strong>Herizon</strong><span>Local Intelligence</span></div>
      </div>
      <button className="new-chat" type="button" onClick={() => onNew ? onNew() : void create()}><span aria-hidden="true">＋</span> New chat</button>
      <label className="search-label">
        <span className="sr-only">Search conversations</span>
        <input type="search" placeholder="Search conversations" value={search}
          onChange={(event) => setSearch(event.target.value)} />
      </label>
      <div className="history-tabs" role="group" aria-label="Conversation view">
        <button type="button" aria-pressed={!archived} onClick={() => setArchived(false)}>Chats</button>
        <button type="button" aria-label="Archived conversations" aria-pressed={archived}
          onClick={() => setArchived(true)}>Archive</button>
      </div>

      <div className="history-scroll" aria-live="polite">
        {phase === "loading" && <p className="history-state">Loading conversations…</p>}
        {phase === "error" && <div className="history-state"><p>Conversation history unavailable.</p>
          <button type="button" onClick={() => void load(0)}>Retry</button></div>}
        {phase === "ready" && rows.length === 0 && <p className="history-state">{query ? "No matching conversations." : archived ? "Archive is empty." : "No conversations yet."}</p>}
        {phase === "ready" && groups.map((group) => (
          <section className="history-group" key={group.label}>
            <h2>{group.label}</h2>
            <ul>
              {group.conversations.map((conversation) => (
                <li key={conversation.id} data-testid={`conversation-${conversation.id}`} className={menuId === conversation.id ? "menu-open" : ""}>
                  {renamingId === conversation.id ? (
                    <input className="rename-input" aria-label="Rename conversation" autoFocus value={renameValue}
                      onChange={(event) => setRenameValue(event.target.value)}
                      onBlur={() => commitRename(conversation)}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") commitRename(conversation);
                        if (event.key === "Escape") setRenamingId(null);
                      }} />
                  ) : (
                    <button type="button" data-conversation-button aria-current={activeId === conversation.id ? "page" : undefined}
                      className="conversation-button" onClick={() => onSelect(conversation.id)}>
                      <span>{conversation.title}</span>{conversation.pinned && <span className="pin-mark" aria-label="Pinned">•</span>}
                    </button>
                  )}
                  <button type="button" className="row-actions" aria-label={`Conversation actions for ${conversation.title}`}
                    aria-expanded={menuId === conversation.id} onClick={() => setMenuId(menuId === conversation.id ? null : conversation.id)}>•••</button>
                  {menuId === conversation.id && (
                    <div className="conversation-menu" role="menu">
                      <button role="menuitem" type="button" onClick={() => { setRenameValue(conversation.title); setRenamingId(conversation.id); setMenuId(null); }}>Rename</button>
                      {!archived && <button role="menuitem" type="button" onClick={() => void mutate(() => conversations.pin(conversation.id, !conversation.pinned))}>{conversation.pinned ? "Unpin conversation" : "Pin conversation"}</button>}
                      <button role="menuitem" type="button" onClick={() => void exportConversation(conversation.id)}>Export conversation</button>
                      <button role="menuitem" type="button" onClick={() => void mutate(() => conversations.archive(conversation.id, !archived))}>{archived ? "Restore conversation" : "Archive conversation"}</button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          </section>
        ))}
        {phase === "ready" && hasMore && <button className="load-more" type="button" disabled={loadingPage}
          onClick={() => void load(rows.length)}>{loadingPage ? "Loading more…" : "Load more conversations"}</button>}
      </div>
      {actionMessage && <p className="sidebar-notice" role="status">{actionMessage}</p>}
      <div className="sidebar-footer">Stored on this PC</div>
    </nav>
  );
}
