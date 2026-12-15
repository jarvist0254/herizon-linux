import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ConversationSidebar, { groupConversations } from "../../src/renderer/features/conversations/ConversationSidebar";
import type { ConversationSummary, LocalIntelligenceApi } from "../../src/shared/contracts";

const at = (id: string, title: string, updated_at: string, extra: Partial<ConversationSummary> = {}): ConversationSummary => ({
  id, title, updated_at, created_at: updated_at, pinned: false, archived_at: null,
  active_branch_id: null, ...extra
});

const rows = [
  at("pinned", "Pinned work", "2026-09-03T10:00:00Z", { pinned: true }),
  at("today", "Today's thread", "2026-09-03T09:00:00Z"),
  at("yesterday", "Yesterday's thread", "2026-09-02T09:00:00Z"),
  at("week", "This week", "2026-08-30T09:00:00Z"),
  at("month", "This month", "2026-08-10T09:00:00Z"),
  at("old", "Older work", "2026-07-01T09:00:00Z")
];

function conversationsBridge() {
  return {
    list: vi.fn().mockResolvedValue({ data: rows }),
    create: vi.fn().mockResolvedValue({ conversation: at("new", "New conversation", "2026-09-03T11:00:00Z") }),
    update: vi.fn().mockImplementation(async (id: string, changes: object) => ({
      conversation: { ...rows.find((item) => item.id === id)!, ...changes }
    })),
    pin: vi.fn().mockResolvedValue({ conversation: { ...rows[1], pinned: true } }),
    archive: vi.fn().mockResolvedValue({ conversation: { ...rows[1], archived_at: "2026-09-03T12:00:00Z" } }),
    resume: vi.fn(),
    export: vi.fn().mockResolvedValue({ saved: true })
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

describe("ConversationSidebar", () => {
  beforeEach(() => vi.useRealTimers());

  it("keeps legacy rows with invalid timestamps visible instead of crashing", () => {
    const legacy = at("legacy", "Legacy chat", "not-a-date");
    expect(groupConversations([legacy], new Date("2026-09-03T12:00:00Z"))).toEqual([
      { label: "Older", conversations: [legacy] }
    ]);
  });

  it("groups a bounded page into quiet date sections and loads incrementally", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-09-03T12:00:00Z"));
    const conversations = conversationsBridge();
    conversations.list.mockResolvedValueOnce({ data: rows }).mockResolvedValueOnce({ data: [] });
    const onSelect = vi.fn();
    render(<ConversationSidebar activeId="today" onSelect={onSelect} conversations={conversations} pageSize={6} />);

    for (const label of ["Pinned", "Today", "Yesterday", "Previous 7 days", "Previous 30 days", "July 2026"]) {
      expect(await screen.findByRole("heading", { name: label })).toBeInTheDocument();
    }
    expect(within(screen.getByTestId("conversation-today")).getByRole("button", { name: "Today's thread" })).toHaveAttribute("aria-current", "page");
    fireEvent.click(screen.getByRole("button", { name: /load more conversations/i }));
    await waitFor(() => expect(conversations.list).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 6 })));
    expect(groupConversations(rows, new Date("2026-09-03T12:00:00Z"))).toHaveLength(6);
  });

  it("debounces search, creates a conversation, and supports keyboard row navigation", async () => {
    const conversations = conversationsBridge();
    const onSelect = vi.fn();
    render(<ConversationSidebar activeId={null} onSelect={onSelect} conversations={conversations} pageSize={6} />);
    await screen.findByText("Today's thread");

    fireEvent.change(screen.getByRole("searchbox", { name: /search conversations/i }), { target: { value: "older" } });
    expect(conversations.list).not.toHaveBeenCalledWith(expect.objectContaining({ q: "older" }));
    await waitFor(() => expect(conversations.list).toHaveBeenCalledWith(expect.objectContaining({ q: "older" })), { timeout: 1000 });

    fireEvent.click(screen.getByRole("button", { name: /new chat/i }));
    await waitFor(() => expect(onSelect).toHaveBeenCalledWith("new"));

    const first = within(screen.getByTestId("conversation-pinned")).getByRole("button", { name: /^pinned work/i });
    first.focus();
    fireEvent.keyDown(first, { key: "ArrowDown" });
    expect(within(screen.getByTestId("conversation-new")).getByRole("button", { name: "New conversation" })).toHaveFocus();
  });

  it("renames, pins, archives, exports, and restores through explicit actions", async () => {
    const conversations = conversationsBridge();
    render(<ConversationSidebar activeId="today" onSelect={vi.fn()} conversations={conversations} pageSize={6} />);
    const row = await screen.findByTestId("conversation-today");

    fireEvent.click(within(row).getByRole("button", { name: /conversation actions/i }));
    fireEvent.click(within(row).getByRole("menuitem", { name: "Rename" }));
    const editor = within(row).getByRole("textbox", { name: /rename conversation/i });
    fireEvent.change(editor, { target: { value: "Renamed locally" } });
    fireEvent.keyDown(editor, { key: "Enter" });
    await waitFor(() => expect(conversations.update).toHaveBeenCalledWith("today", { title: "Renamed locally" }));

    fireEvent.click(within(row).getByRole("button", { name: /conversation actions/i }));
    fireEvent.click(within(row).getByRole("menuitem", { name: /pin conversation/i }));
    await waitFor(() => expect(conversations.pin).toHaveBeenCalledWith("today", true));
    fireEvent.click(within(row).getByRole("button", { name: /conversation actions/i }));
    fireEvent.click(within(row).getByRole("menuitem", { name: /export conversation/i }));
    await waitFor(() => expect(conversations.export).toHaveBeenCalledWith("today"));
    fireEvent.click(within(row).getByRole("button", { name: /conversation actions/i }));
    fireEvent.click(within(row).getByRole("menuitem", { name: /archive conversation/i }));
    await waitFor(() => expect(conversations.archive).toHaveBeenCalledWith("today", true));

    conversations.list.mockResolvedValueOnce({ data: [at("archived", "Archived", "2026-09-01T00:00:00Z", { archived_at: "2026-09-03T00:00:00Z" })] });
    fireEvent.click(screen.getByRole("button", { name: /archived conversations/i }));
    const archived = await screen.findByTestId("conversation-archived");
    fireEvent.click(within(archived).getByRole("button", { name: /conversation actions/i }));
    fireEvent.click(within(archived).getByRole("menuitem", { name: /restore conversation/i }));
    await waitFor(() => expect(conversations.archive).toHaveBeenCalledWith("archived", false));
  });

  it("ignores stale filtered responses and owns each pagination request once", async () => {
    const oldPage = deferred<{ data: ConversationSummary[] }>();
    const filteredPage = deferred<{ data: ConversationSummary[] }>();
    const nextPage = deferred<{ data: ConversationSummary[] }>();
    const conversations = conversationsBridge();
    conversations.list.mockImplementation((input = {}) => {
      if (input.offset === 2) return nextPage.promise;
      return input.q === "fresh" ? filteredPage.promise : oldPage.promise;
    });
    render(<ConversationSidebar activeId={null} onSelect={vi.fn()} conversations={conversations} pageSize={2} />);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "fresh" } });
    await waitFor(() => expect(conversations.list).toHaveBeenCalledWith(expect.objectContaining({ q: "fresh" })), { timeout: 1000 });
    await act(async () => filteredPage.resolve({ data: [at("fresh-1", "Fresh one", "2026-09-03T10:00:00Z"), at("fresh-2", "Fresh two", "2026-09-03T09:00:00Z")] }));
    expect(await screen.findByText("Fresh one")).toBeInTheDocument();
    await act(async () => oldPage.resolve({ data: [at("stale", "Stale result", "2026-09-03T08:00:00Z")] }));
    expect(screen.queryByText("Stale result")).not.toBeInTheDocument();

    const loadMore = screen.getByRole("button", { name: /load more conversations/i });
    fireEvent.click(loadMore);
    fireEvent.click(loadMore);
    expect(conversations.list.mock.calls.filter(([input]) => input.offset === 2)).toHaveLength(1);
    await act(async () => nextPage.resolve({ data: [at("fresh-2", "Fresh two", "2026-09-03T09:00:00Z"), at("fresh-3", "Fresh three", "2026-09-03T08:00:00Z")] }));
    expect(screen.getAllByTestId("conversation-fresh-2")).toHaveLength(1);
    expect(screen.getByText("Fresh three")).toBeInTheDocument();
  });

  it("does not refresh a completed mutation into a newer search view", async () => {
    const mutation = deferred<{ conversation: ConversationSummary }>();
    const conversations = conversationsBridge();
    const oldRow = at("old-view", "Old view result", "2026-09-03T10:00:00Z");
    const newRow = at("new-view", "New view result", "2026-09-03T11:00:00Z");
    conversations.list.mockImplementation(async (input = {}) => ({
      data: input.q === "new" ? [newRow] : [oldRow]
    }));
    conversations.pin.mockReturnValue(mutation.promise);
    render(<ConversationSidebar activeId={null} onSelect={vi.fn()} conversations={conversations} />);

    const old = await screen.findByTestId("conversation-old-view");
    fireEvent.click(within(old).getByRole("button", { name: /conversation actions/i }));
    fireEvent.click(within(old).getByRole("menuitem", { name: /pin conversation/i }));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "new" } });
    expect(await screen.findByText("New view result", {}, { timeout: 1000 })).toBeInTheDocument();
    expect(screen.queryByText("Old view result")).not.toBeInTheDocument();

    await act(async () => mutation.resolve({ conversation: { ...oldRow, pinned: true } }));
    await waitFor(() => expect(conversations.pin).toHaveBeenCalledTimes(1));
    await act(async () => undefined);
    expect(screen.getByText("New view result")).toBeInTheDocument();
    expect(screen.queryByText("Old view result")).not.toBeInTheDocument();
  });

  it("does not mark a newer search view failed when an old mutation rejects", async () => {
    let rejectMutation!: (error: Error) => void;
    const mutation = new Promise<never>((_resolve, reject) => { rejectMutation = reject; });
    const conversations = conversationsBridge();
    const oldRow = at("old-error", "Old error view", "2026-09-03T10:00:00Z");
    const newRow = at("new-ready", "New ready view", "2026-09-03T11:00:00Z");
    conversations.list.mockImplementation(async (input = {}) => ({ data: input.q === "new" ? [newRow] : [oldRow] }));
    conversations.pin.mockReturnValue(mutation);
    render(<ConversationSidebar activeId={null} onSelect={vi.fn()} conversations={conversations} />);
    const old = await screen.findByTestId("conversation-old-error");
    fireEvent.click(within(old).getByRole("button", { name: /conversation actions/i }));
    fireEvent.click(within(old).getByRole("menuitem", { name: /pin conversation/i }));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "new" } });
    expect(await screen.findByText("New ready view", {}, { timeout: 1000 })).toBeInTheDocument();
    await act(async () => rejectMutation(new Error("old mutation failed")));
    expect(screen.getByText("New ready view")).toBeInTheDocument();
    expect(screen.queryByText(/history unavailable/i)).not.toBeInTheDocument();
  });
});
