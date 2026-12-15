import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import path from "node:path";
import App from "../../src/renderer/App";
import type { LocalIntelligenceApi } from "../../src/shared/contracts";

const globalCss = readFileSync(path.resolve(process.cwd(), "src/renderer/styles/global.css"), "utf8");

function bridge(overrides: Partial<LocalIntelligenceApi> = {}): LocalIntelligenceApi {
  return {
    health: vi.fn().mockResolvedValue({ ok: true, loaded: ["qwen"], vram: { used_mib: 12000, free_mib: 4300, util_pct: 4, total_mib: 16300 } }),
    conversations: {
      list: vi.fn().mockResolvedValue({ data: [] }), create: vi.fn(), update: vi.fn(),
      pin: vi.fn(), archive: vi.fn(), resume: vi.fn(), export: vi.fn()
    },
    models: { list: vi.fn().mockResolvedValue({ data: [] }) },
    generations: { start: vi.fn(), cancel: vi.fn(), subscribe: vi.fn() },
    attachments: { pick: vi.fn(), upload: vi.fn(), remove: vi.fn() },
    settings: { get: vi.fn().mockResolvedValue({ default_model: "farm/current:qwen38-q2-16k", default_context: 16384, temperature: 0.2 }), update: vi.fn() },
    localInference: { stop: vi.fn() },
    desktop: { status: vi.fn().mockResolvedValue({ selection: {}, managed: {}, residency: [], tournament: {}, project: "NOT_CHECKED", discovery: { truth: "NOT_CHECKED" } }) },
    operator: { loadSelected: vi.fn(), unloadSelected: vi.fn(), unloadAll: vi.fn() },
    gateway: { start: vi.fn().mockResolvedValue({ ok: true }) },
    appCommands: { subscribe: vi.fn().mockReturnValue(vi.fn()) },
    openExternal: vi.fn(),
    ...overrides
  } as LocalIntelligenceApi;
}

function renderApp() {
  const view = render(<App />);
  const back = screen.queryByRole("button", { name: "Back to chat" });
  if (back) fireEvent.click(back);
  return view;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

describe("Local Intelligence shell", () => {
  beforeEach(() => { window.localIntelligence = bridge(); });

  it("does not announce cancellation before the backend acknowledges Stop", async () => {
    const api = bridge();
    const cancellation = deferred<{ id: string; state: string }>();
    const conversation = { id: "stopping", title: "Stop control", created_at: "2026-09-05T10:00:00Z",
      updated_at: "2026-09-05T10:00:00Z", pinned: false, archived_at: null, active_branch_id: null };
    api.conversations.create = vi.fn().mockResolvedValue({ conversation });
    api.generations.start = vi.fn().mockResolvedValue({ id: "stop-job", state: "queued" });
    api.generations.subscribe = vi.fn().mockReturnValue(vi.fn());
    api.generations.cancel = vi.fn().mockReturnValue(cancellation.promise);
    window.localIntelligence = api; renderApp();
    const input = screen.getByLabelText("Message Local Intelligence");
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: "Cancellation control" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.generations.subscribe).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "Stop response" }));
    await waitFor(() => expect(api.generations.cancel).toHaveBeenCalledWith("stop-job"));
    expect(screen.queryByText("Generation cancelled")).not.toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Conversation transcript" })).getByText("Stopping")).toBeInTheDocument();
    await act(async () => cancellation.resolve({ id: "stop-job", state: "cancelled" }));
    expect(await screen.findByText("Generation cancelled")).toBeInTheDocument();
  });

  it("retains a saved larger-context mode without resetting it to the numbered base", async () => {
    const api = bridge();
    const route = "farm/operating:qwen38-q2-32k-reasoning-v1";
    api.models.list = vi.fn().mockResolvedValue({ data: [{ number: 6, group: "experimental",
      route: "farm/current:qwen38-q2-16k", available: true, display_name: "Qwen 3.8",
      operating_modes: [{ number: 6, group: "experimental", route, available: true,
        display_name: "Qwen 3.8 - 32K reasoning (slower)", context: 32768 }] }] });
    api.settings.get = vi.fn().mockResolvedValue({ default_model: route, default_context: 32768 });
    window.localIntelligence = api; renderApp();
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Model" })).toHaveValue(route));
    expect(api.settings.update).not.toHaveBeenCalled();
    expect(screen.getByRole("option", { name: /32K reasoning \(slower\)/ })).toBeEnabled();
  });

  it.each(["Explain the project entry point", "models 9"])("requests Q-RAG for /ask %s without interpreting its question as a command", async (question) => {
    const api = bridge();
    const conversation = { id: "qrag", title: "Project question", created_at: "2026-09-04T10:00:00Z",
      updated_at: "2026-09-04T10:00:00Z", pinned: false, archived_at: null, active_branch_id: null };
    api.conversations.create = vi.fn().mockResolvedValue({ conversation });
    api.generations.start = vi.fn().mockResolvedValue({ id: "qrag-job", state: "queued" });
    api.generations.subscribe = vi.fn().mockReturnValue(vi.fn());
    window.localIntelligence = api; renderApp();
    const input = screen.getByLabelText("Message Local Intelligence");
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: `/ask ${question}` } }); fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.generations.start).toHaveBeenCalledWith(expect.objectContaining({
      qrag_retrieval: true, messages: [expect.objectContaining({ content: expect.stringContaining(question) })]
    })));
  });

  it("uses Q-RAG and Desktop file find for resume searches without /ask", async () => {
    const api = bridge();
    const conversation = { id: "desk", title: "Desktop search", created_at: "2026-09-04T10:00:00Z",
      updated_at: "2026-09-04T10:00:00Z", pinned: false, archived_at: null, active_branch_id: null };
    api.conversations.create = vi.fn().mockResolvedValue({ conversation });
    api.conversations.resume = vi.fn().mockResolvedValue({ conversation, messages: [] });
    api.generations.start = vi.fn().mockResolvedValue({ id: "desk-job", state: "queued" });
    api.generations.subscribe = vi.fn().mockImplementation((_id, onEvent: (event: { seq: number; type: string; data: Record<string, unknown> }) => void) => {
      onEvent({ seq: 1, type: "delta", data: { content: "Found resumes." } });
      onEvent({ seq: 2, type: "done", data: { state: "completed" } });
      return vi.fn();
    });
    api.files = {
      find: vi.fn().mockResolvedValue({
        truth: "CONFIRMED",
        hits: [{ path: "C:\\Users\\user\\Desktop\\Jarvis-resume.pdf", bytes: 2048, mtime: 1_700_000_000 }]
      }),
      read: vi.fn(),
      open: vi.fn().mockResolvedValue({ ok: true, path: "C:\\Users\\user\\Desktop\\Jarvis-resume.pdf", app: "adobe" })
    };
    window.localIntelligence = api; renderApp();
    const input = screen.getByLabelText("Message Local Intelligence");
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: "Use the QRAG system and find all resumes on the desktop" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.files.find).toHaveBeenCalledWith("resume", "desktop"));
    await waitFor(() => expect(api.generations.start).toHaveBeenCalledWith(expect.objectContaining({
      qrag_retrieval: true,
      messages: [expect.objectContaining({ content: expect.stringContaining("Jarvis-resume.pdf") })]
    })));
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: "yes, open it in adobe" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.files.open).toHaveBeenCalledWith(
      "C:\\Users\\user\\Desktop\\Jarvis-resume.pdf", "desktop"
    ));
    expect(api.files.read).not.toHaveBeenCalled();
    await waitFor(() => expect(api.generations.start).toHaveBeenCalledWith(expect.objectContaining({
      messages: [expect.objectContaining({ content: expect.stringContaining("OPENED this file in Adobe Acrobat/Reader") })]
    })));
  });

  it("opens a located non-PDF with its registered Windows application", async () => {
    const api = bridge();
    const conversation = { id: "choose-app", title: "Choose app", created_at: "2026-09-07T10:00:00Z",
      updated_at: "2026-09-07T10:00:00Z", pinned: false, archived_at: null, active_branch_id: null };
    api.conversations.create = vi.fn().mockResolvedValue({ conversation });
    api.conversations.resume = vi.fn().mockResolvedValue({ conversation, messages: [] });
    api.generations.start = vi.fn().mockResolvedValue({ id: "choose-job", state: "queued" });
    api.generations.subscribe = vi.fn().mockImplementation((_id, onEvent) => {
      globalThis.setTimeout(() => onEvent({ seq: 1, type: "done", data: { state: "completed" } }), 0);
      return vi.fn();
    });
    api.files = {
      find: vi.fn().mockResolvedValue({ truth: "CONFIRMED", hits: [{
        path: "D:\\Redirected Desktop\\note.txt", root_id: "known-folder:desktop",
        document_ref: "note.txt", bytes: 4, mtime: 1_700_000_000
      }] }),
      read: vi.fn(),
      open: vi.fn().mockResolvedValue({ ok: true, path: "D:\\Redirected Desktop\\note.txt", app: "default" })
    };
    window.localIntelligence = api; renderApp();
    const input = screen.getByLabelText("Message Local Intelligence");
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: "find note on desktop" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.files.find).toHaveBeenCalled());
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: "open it" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.files.open).toHaveBeenCalledWith("D:\\Redirected Desktop\\note.txt", "desktop"));
    await waitFor(() => expect(api.generations.start).toHaveBeenLastCalledWith(expect.objectContaining({
      messages: [expect.objectContaining({ content: expect.stringContaining("Windows default application") })]
    })));
  });

  it("reports a direct Desktop launch failure without claiming success", async () => {
    const api = bridge();
    const conversation = { id: "launch-unknown", title: "Launch unknown", created_at: "2026-09-07T10:00:00Z",
      updated_at: "2026-09-07T10:00:00Z", pinned: false, archived_at: null, active_branch_id: null };
    api.conversations.create = vi.fn().mockResolvedValue({ conversation });
    api.conversations.resume = vi.fn().mockResolvedValue({ conversation, messages: [] });
    api.generations.start = vi.fn().mockResolvedValue({ id: "unknown-job", state: "queued" });
    api.generations.subscribe = vi.fn().mockImplementation((_id, onEvent) => {
      globalThis.setTimeout(() => onEvent({ seq: 1, type: "done", data: { state: "completed" } }), 0);
      return vi.fn();
    });
    api.files = {
      find: vi.fn().mockResolvedValue({ truth: "CONFIRMED", hits: [{
        path: "D:\\Redirected Desktop\\note.txt", root_id: "known-folder:desktop",
        document_ref: "note.txt", bytes: 4, mtime: 1_700_000_000
      }] }),
      read: vi.fn(),
      open: vi.fn().mockRejectedValue(new Error("launch failed"))
    };
    window.localIntelligence = api; renderApp();
    const input = screen.getByLabelText("Message Local Intelligence");
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: "find note on desktop" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.files.find).toHaveBeenCalled());
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: "open it" } });
    fireEvent.keyDown(input, { key: "Enter" });

    await waitFor(() => expect(api.files.open).toHaveBeenCalledWith("D:\\Redirected Desktop\\note.txt", "desktop"));
    await waitFor(() => expect(api.generations.start).toHaveBeenLastCalledWith(expect.objectContaining({
      messages: [expect.objectContaining({ content: expect.stringContaining("it did not launch") })]
    })));
  });

  it.each(["models 9", "/li models 9"])("executes %s as a model switch, never as a prompt", async (command) => {
    const api = bridge();
    api.models.list = vi.fn().mockResolvedValue({ data: [
      { number: 6, route: "farm/current:qwen38-q2-16k", available: true, display_name: "Qwen 3.8" },
      { number: 9, route: "farm/experimental:qwen35_2x9b", available: true, display_name: "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4" }
    ] });
    api.operator.loadSelected = vi.fn().mockResolvedValue({ status: "loaded", display_name: "Coding team", cleanup_failed: [] });
    api.settings.update = vi.fn().mockResolvedValue({ default_model: "farm/experimental:qwen35_2x9b" });
    window.localIntelligence = api; renderApp();
    const input = screen.getByLabelText("Message Local Intelligence");
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Model" })).toHaveValue("farm/current:qwen38-q2-16k"));
    fireEvent.change(input, { target: { value: command } }); fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Model" })).toHaveValue("farm/experimental:qwen35_2x9b"));
    expect(api.generations.start).not.toHaveBeenCalled();
    expect(api.operator.loadSelected).toHaveBeenCalledWith("farm/experimental:qwen35_2x9b");
    expect(api.models.list).toHaveBeenCalledTimes(2);
  });

  it("does not duplicate a completed live turn after leaving and reopening its conversation", async () => {
    const api = bridge();
    const conversation = { id: "away", title: "Away conversation", created_at: "2026-09-04T10:00:00Z",
      updated_at: "2026-09-04T10:00:00Z", pinned: false, archived_at: null, active_branch_id: null };
    let emit!: Parameters<LocalIntelligenceApi["generations"]["subscribe"]>[1];
    api.conversations.create = vi.fn().mockResolvedValue({ conversation });
    api.conversations.list = vi.fn().mockResolvedValue({ data: [conversation] });
    api.conversations.resume = vi.fn().mockResolvedValue({ conversation, messages: [
      { id: 31, role: "user", content: "Work while away", model: null, created_at: conversation.created_at },
      { id: 32, role: "assistant", content: "Finished while away", model: null, created_at: conversation.created_at }
    ] });
    api.generations.start = vi.fn().mockResolvedValue({ id: "away-job", state: "queued" });
    api.generations.subscribe = vi.fn((_id, handler) => { emit = handler; return vi.fn(); });
    window.localIntelligence = api; renderApp();
    const input = screen.getByLabelText("Message Local Intelligence");
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: "Work while away" } }); fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.generations.subscribe).toHaveBeenCalled());
    act(() => emit({ seq: 1, type: "delta", data: { content: "Finished while away" } }));
    fireEvent.click(screen.getByRole("button", { name: /New chat/i }));
    await act(async () => emit({ seq: 2, type: "done", data: { state: "completed" } }));
    fireEvent.click(within(screen.getByTestId("conversation-away")).getByRole("button", { name: "Away conversation" }));
    await waitFor(() => expect(api.conversations.resume).toHaveBeenCalledWith("away"));
    expect(within(screen.getByRole("region", { name: "Conversation transcript" })).getAllByText("Finished while away")).toHaveLength(1);
  });

  it("shows a model-switch refusal outside the inspector without changing the selected model", async () => {
    const api = bridge();
    api.settings.get = vi.fn().mockResolvedValue({ default_model: "farm/auto" });
    api.models.list = vi.fn().mockResolvedValue({ data: [
      { number: 1, route: "farm/auto", available: true, display_name: "Auto" },
      { number: 6, route: "farm/current:qwen38-q2-16k", available: true, display_name: "Qwen 3.8" }
    ] });
    api.operator.loadSelected = vi.fn().mockRejectedValue(new Error("Not enough memory to load the selected model"));
    window.localIntelligence = api; renderApp();
    const picker = await screen.findByRole("combobox", { name: "Model" });
    await waitFor(() => expect(picker).toHaveValue("farm/auto"));
    fireEvent.change(picker, { target: { value: "farm/current:qwen38-q2-16k" } });
    expect(await screen.findByRole("alert")).toHaveTextContent("Not enough memory");
    expect(picker).toHaveValue("farm/auto");
  });

  it("routes an explicit scan command to scoped work controls instead of model prose", async () => {
    const api = bridge(); api.goals = { list: vi.fn().mockResolvedValue({ goals: [] }) } as any;
    window.localIntelligence = api;
    renderApp();
    const input = screen.getByLabelText("Message Local Intelligence");
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: "/scan E:\\Project" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(await screen.findByLabelText("Project or drive path")).toHaveValue("E:\\Project");
    expect(api.generations.start).not.toHaveBeenCalled();
    expect(api.conversations.create).not.toHaveBeenCalled();
  });

  it("uses Qwen 3.8 as the fallback when saved selection is unavailable", async () => {
    const api = bridge();
    api.settings.get = vi.fn().mockResolvedValue({ default_model: "farm/removed" });
    api.settings.update = vi.fn().mockResolvedValue({ default_model: "farm/current:qwen38-q2-16k" });
    api.models.list = vi.fn().mockResolvedValue({ data: [
      { number: 1, route: "farm/auto", available: true, display_name: "Auto" },
      { number: 6, route: "farm/current:qwen38-q2-16k", available: true, display_name: "Qwen 3.8" }
    ] });
    window.localIntelligence = api; renderApp();
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Model" })).toHaveValue("farm/current:qwen38-q2-16k"));
  });

  it("opens saved goals without starting a model or a scan", async () => {
    const api = bridge();
    api.goals = { list: vi.fn().mockResolvedValue({ goals: [] }) } as any;
    window.localIntelligence = api;
    renderApp();
    await waitFor(() => expect(screen.getByLabelText("Message Local Intelligence")).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Goals" }));
    expect(await screen.findByRole("region", { name: "Goals and scans" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Message Local Intelligence")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Back to chat" }));
    await waitFor(() => expect(screen.getByLabelText("Message Local Intelligence")).toBeInTheDocument());
    expect(api.generations.start).not.toHaveBeenCalled();
    expect(api.operator.loadSelected).not.toHaveBeenCalled();
  });

  it("keeps the streamed answer visible while its durable journal is still loading", async () => {
    const api = bridge();
    const conversation = { id: "stable", title: "Stable", created_at: "2026-09-04T10:00:00Z",
      updated_at: "2026-09-04T10:00:00Z", pinned: false, archived_at: null, active_branch_id: null };
    const resumed = deferred<any>();
    let emit!: Parameters<LocalIntelligenceApi["generations"]["subscribe"]>[1];
    api.conversations.create = vi.fn().mockResolvedValue({ conversation });
    api.conversations.resume = vi.fn().mockReturnValue(resumed.promise);
    api.generations.start = vi.fn().mockResolvedValue({ id: "stable-job", state: "queued" });
    api.generations.subscribe = vi.fn((_id, handler) => { emit = handler; return vi.fn(); });
    window.localIntelligence = api;
    renderApp();
    const input = screen.getByLabelText("Message Local Intelligence");
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: "Keep this" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.generations.subscribe).toHaveBeenCalled());
    act(() => emit({ seq: 1, type: "delta", data: { content: "Stable answer" } }));
    const transcript = screen.getByRole("region", { name: "Conversation transcript" });
    const article = within(transcript).getByText("Stable answer").closest("article");
    act(() => emit({ seq: 2, type: "done", data: { state: "completed" } }));
    expect(within(transcript).getByText("Stable answer").closest("article")).toBe(article);
    expect(screen.queryByText("Loading conversation")).not.toBeInTheDocument();
    await act(async () => resumed.resolve({ conversation, messages: [
      { id: 11, role: "user", content: "Keep this", model: null, created_at: conversation.created_at },
      { id: 12, role: "assistant", content: "Stable answer", model: null, created_at: conversation.created_at }
    ] }));
    expect(within(screen.getByRole("region", { name: "Conversation transcript" })).getAllByText("Stable answer")).toHaveLength(1);
    expect(within(screen.getByRole("region", { name: "Conversation transcript" })).getByText("Stable answer").closest("article")).toBe(article);
  });

  it("opens a new draft immediately without a background create that can erase typing", async () => {
    const api = bridge();
    api.conversations.create = vi.fn().mockReturnValue(new Promise(() => {}));
    window.localIntelligence = api;
    renderApp();
    await waitFor(() => expect(screen.getByLabelText("Message Local Intelligence")).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: /new chat/i }));
    fireEvent.change(screen.getByLabelText("Message Local Intelligence"), { target: { value: "Keep my prompt" } });
    expect(api.conversations.create).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Message Local Intelligence")).toHaveValue("Keep my prompt");
  });

  it("loads a selected model before changing the visible selection", async () => {
    const api = bridge();
    api.models.list = vi.fn().mockResolvedValue({ data: [
      { number: 1, group: "primary", route: "farm/auto", display_name: "Auto", available: true },
      { number: 2, group: "primary", route: "farm/current:qwen", display_name: "Qwen", available: true }
    ] });
    api.settings.get = vi.fn().mockResolvedValue({ default_model: "farm/auto" });
    const loading = deferred<any>();
    api.operator.loadSelected = vi.fn().mockReturnValue(loading.promise);
    api.settings.update = vi.fn().mockResolvedValue({ default_model: "farm/current:qwen" });
    api.desktop.status = vi.fn().mockResolvedValueOnce({ residency: [] })
      .mockResolvedValue({ residency: [{ name: "qwen" }] });
    window.localIntelligence = api;
    renderApp();
    const picker = await screen.findByRole("combobox", { name: /model/i });
    await waitFor(() => expect(picker).toHaveValue("farm/auto"));
    fireEvent.change(picker, { target: { value: "farm/current:qwen" } });
    await waitFor(() => expect(api.operator.loadSelected).toHaveBeenCalledWith("farm/current:qwen"));
    expect(screen.getByText("Loading selected model…")).toBeInTheDocument();
    expect(picker).toHaveValue("farm/auto");
    await act(async () => loading.resolve({ status: "loaded", route: "farm/current:qwen", tags: ["qwen"] }));
    await waitFor(() => expect(picker).toHaveValue("farm/current:qwen"));
    await waitFor(() => expect(screen.getByText("1 resident")).toBeInTheDocument());
  });

  it("renders native chat landmarks and the distinctive locality rail", async () => {
    renderApp();
    expect(screen.getByRole("navigation", { name: /conversations/i })).toBeInTheDocument();
    expect(screen.getByRole("main")).toBeInTheDocument();
    expect(screen.getByRole("status", { name: /locality/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /new chat/i })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/local only/i)).toBeInTheDocument());
  });

  it("falls back from a removed saved route to numbered choice one", async () => {
    const api = bridge();
    api.models.list = vi.fn().mockResolvedValue({ data: [
      { number: 2, group: "family_models", route: "ollama:gemma", display_name: "Gemma", available: true, loaded: false, reason: null },
      { number: 1, group: "family_models", route: "farm/current:qwen", display_name: "Qwen", available: true, loaded: true, reason: null },
    ] });
    api.settings.get = vi.fn().mockResolvedValue({ default_model: "farm/removed", default_context: 8192, temperature: 0.2 });
    api.settings.update = vi.fn().mockResolvedValue({ default_model: "farm/current:qwen" });
    window.localIntelligence = api;

    renderApp();

    await waitFor(() => expect(screen.getByRole("combobox", { name: /model/i })).toHaveValue("farm/current:qwen"));
    expect(api.settings.update).toHaveBeenCalledWith({ default_model: "farm/current:qwen" });
  });

  it("confirms lifecycle actions, refreshes safe Desktop facts, and never sends force", async () => {
    const api = bridge();
    api.models.list = vi.fn().mockResolvedValue({ data: [
      { number: 1, group: "primary", route: "farm/auto", display_name: "Auto", available: true, loaded: false, reason: null },
      { number: 2, group: "primary", route: "farm/current:qwen", display_name: "Best Qwen", available: true, loaded: false, reason: null }
    ] });
    api.settings.get = vi.fn().mockResolvedValue({ default_model: "farm/current:qwen" });
    const loadSelected = vi.fn().mockResolvedValue({ status: "loaded", route: "farm/current:qwen", display_name: "Best Qwen", tags: [], attempted: [], cleanup_failed: [], error: null });
    api.operator.loadSelected = loadSelected;
    api.desktop.status = vi.fn().mockResolvedValue({ selection: {}, managed: {}, residency: ["qwen"], tournament: {}, project: { name: "Demo" }, discovery: { status: "NOT_CHECKED", truth: "NOT_CHECKED" } });
    window.localIntelligence = api; vi.spyOn(window, "confirm").mockReturnValue(true);
    renderApp();
    await waitFor(() => expect(screen.getByRole("combobox", { name: /model/i })).toHaveValue("farm/current:qwen"));
    fireEvent.click(await screen.findByRole("button", { name: "Inspector" }));
    fireEvent.click(screen.getByRole("button", { name: /^load selected$/i }));
    await waitFor(() => expect(loadSelected).toHaveBeenCalledWith("farm/current:qwen"));
    expect(JSON.stringify(loadSelected.mock.calls)).not.toContain("force");
    expect(await screen.findByText(/best qwen.*loaded/i)).toBeInTheDocument();
  });

  it("shows pending Load selected and prevents duplicate lifecycle requests", async () => {
    const api = bridge();
    api.models.list = vi.fn().mockResolvedValue({ data: [
      { number: 6, group: "primary", route: "farm/current:qwen", display_name: "Qwen", available: true, loaded: false, reason: null }
    ] });
    api.settings.get = vi.fn().mockResolvedValue({ default_model: "farm/current:qwen" });
    const loading = deferred<any>();
    api.operator.loadSelected = vi.fn().mockReturnValue(loading.promise);
    window.localIntelligence = api;
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderApp();
    await waitFor(() => expect(screen.getByRole("combobox", { name: /model/i })).toHaveValue("farm/current:qwen"));
    fireEvent.click(screen.getByRole("button", { name: "Inspector" }));
    const load = screen.getByRole("button", { name: "Load selected" });
    fireEvent.click(load);
    expect(screen.getByText("Loading selected model…", { selector: "span" })).toBeInTheDocument();
    expect(load).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel current generation" })).toBeDisabled();
    fireEvent.click(load);
    expect(api.operator.loadSelected).toHaveBeenCalledTimes(1);
    await act(async () => loading.resolve({ status: "partial", display_name: "Qwen", error: "Not enough GPU memory", cleanup_failed: [] }));
    await waitFor(() => expect(load).toBeEnabled());
    expect(screen.getByText(/Qwen.*partial.*Not enough GPU memory/)).toBeInTheDocument();
  });

  it("shows an actionable offline state and retries health", async () => {
    const health = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({
      ok: true, loaded: [], vram: { used_mib: 0, free_mib: 16300, util_pct: 0, total_mib: 16300 }
    });
    window.localIntelligence = bridge({ health });
    renderApp();
    expect(await screen.findByText(/gateway is offline/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /retry connection/i }));
    await waitFor(() => expect(health).toHaveBeenCalledTimes(2));
  });

  it("starts the gateway only from the explicit offline action", async () => {
    const health = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValue({
      ok: true, loaded: [], vram: { used_mib: 0, free_mib: 16300, util_pct: 0, total_mib: 16300 }
    });
    const start = vi.fn().mockResolvedValue({ ok: true });
    window.localIntelligence = bridge({ health, gateway: { start } });
    renderApp();
    fireEvent.click(await screen.findByRole("button", { name: /start local gateway/i }));
    await waitFor(() => expect(start).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(health).toHaveBeenCalledTimes(2));
  });

  it("keeps keyboard focus visible and declares reduced-motion behavior", () => {
    expect(globalCss).toContain(":focus-visible");
    expect(globalCss).toContain("prefers-reduced-motion: reduce");
  });

  it("never lets a stale resume replace the latest selected transcript", async () => {
    const first = deferred<Awaited<ReturnType<LocalIntelligenceApi["conversations"]["resume"]>>>();
    const second = deferred<Awaited<ReturnType<LocalIntelligenceApi["conversations"]["resume"]>>>();
    const api = bridge();
    const summary = (id: string, title: string) => ({ id, title, created_at: "2026-09-03T10:00:00Z",
      updated_at: "2026-09-03T10:00:00Z", pinned: false, archived_at: null, active_branch_id: null });
    api.conversations.list = vi.fn().mockResolvedValue({ data: [summary("a", "First"), summary("b", "Second")] });
    api.conversations.resume = vi.fn().mockImplementation((id: string) => id === "a" ? first.promise : second.promise);
    window.localIntelligence = api;
    renderApp();

    const firstRow = await screen.findByTestId("conversation-a");
    fireEvent.click(within(firstRow).getByRole("button", { name: "First" }));
    fireEvent.click(within(screen.getByTestId("conversation-b")).getByRole("button", { name: "Second" }));
    await act(async () => second.resolve({ conversation: summary("b", "Second"), messages: [{
      id: 2, role: "assistant", content: "Second answer", model: "actual-b", created_at: "2026-09-03T10:01:00Z"
    }] }));
    expect(await screen.findByText("Second answer")).toBeInTheDocument();
    await act(async () => first.resolve({ conversation: summary("a", "First"), messages: [{
      id: 1, role: "assistant", content: "Stale first answer", model: "actual-a", created_at: "2026-09-03T10:00:00Z"
    }] }));
    expect(screen.queryByText("Stale first answer")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Second" })).toBeInTheDocument();
  });

  it("creates a durable conversation, streams locally, and refreshes the completed journal", async () => {
    let emit!: Parameters<LocalIntelligenceApi["generations"]["subscribe"]>[1];
    const api = bridge();
    const conversation = { id: "created", title: "Hello local", created_at: "2026-09-03T10:00:00Z",
      updated_at: "2026-09-03T10:00:00Z", pinned: false, archived_at: null, active_branch_id: null };
    api.conversations.create = vi.fn().mockResolvedValue({ conversation });
    api.conversations.resume = vi.fn().mockResolvedValue({ conversation, messages: [
      { id: 1, role: "user", content: "Hello local", model: null, created_at: "2026-09-03T10:00:00Z" },
      { id: 2, role: "assistant", content: "Durable answer", model: "actual-local", created_at: "2026-09-03T10:00:01Z" }
    ] });
    api.generations.start = vi.fn().mockResolvedValue({ id: "job", state: "queued" });
    api.generations.subscribe = vi.fn((_id, onEvent) => { emit = onEvent; return vi.fn(); });
    window.localIntelligence = api;
    renderApp();
    const input = await screen.findByRole("textbox", { name: /message local intelligence/i });
    fireEvent.change(input, { target: { value: "Hello local" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.generations.start).toHaveBeenCalledWith(expect.objectContaining({
      conversation_id: "created", model: "farm/current:qwen38-q2-16k", messages: [{ role: "user", content: "Hello local" }]
    })));
    act(() => {
      emit({ seq: 1, type: "meta", data: { arm: "direct::actual-local" } });
      emit({ seq: 2, type: "delta", data: { content: "Live" } });
      emit({ seq: 3, type: "done", data: { state: "completed" } });
    });
    expect(await screen.findByText("Durable answer")).toBeInTheDocument();
    expect(api.conversations.resume).toHaveBeenCalledWith("created");
  });

  it("regenerates an assistant response from its preceding durable user turn", async () => {
    const api = bridge();
    const conversation = { id: "regen", title: "Regenerate", created_at: "2026-09-03T10:00:00Z",
      updated_at: "2026-09-03T10:00:00Z", pinned: false, archived_at: null, active_branch_id: null };
    api.conversations.list = vi.fn().mockResolvedValue({ data: [conversation] });
    api.conversations.resume = vi.fn().mockResolvedValue({ conversation, messages: [
      { id: 1, role: "user", content: "Show one Python line", model: null, created_at: "2026-09-03T10:00:00Z" },
      { id: 2, role: "assistant", content: "print('local')", model: "actual-local", created_at: "2026-09-03T10:00:01Z" }
    ] });
    api.generations.start = vi.fn().mockResolvedValue({ id: "job-regen", state: "queued" });
    api.generations.subscribe = vi.fn().mockReturnValue(vi.fn());
    window.localIntelligence = api;
    renderApp();

    fireEvent.click(within(await screen.findByTestId("conversation-regen")).getByRole("button", { name: "Regenerate" }));
    fireEvent.click(within(await screen.findByRole("region", { name: /conversation transcript/i }))
      .getByRole("button", { name: "Regenerate" }));
    await waitFor(() => expect(api.generations.start).toHaveBeenCalledWith(expect.objectContaining({
      conversation_id: "regen", messages: [{ role: "user", content: "Show one Python line" }]
    })));
  });

  it("offers reconnect before the first delta and resubscribes to the same job", async () => {
    let close!: Parameters<LocalIntelligenceApi["generations"]["subscribe"]>[2];
    const api = bridge();
    const conversation = { id: "created", title: "Reconnect", created_at: "2026-09-03T10:00:00Z",
      updated_at: "2026-09-03T10:00:00Z", pinned: false, archived_at: null, active_branch_id: null };
    api.conversations.create = vi.fn().mockResolvedValue({ conversation });
    api.generations.start = vi.fn().mockResolvedValue({ id: "job-reconnect", state: "queued" });
    api.generations.subscribe = vi.fn((_id, _onEvent, onClose) => { close = onClose; return vi.fn(); });
    window.localIntelligence = api;
    renderApp();
    const input = await screen.findByRole("textbox", { name: /message local intelligence/i });
    fireEvent.change(input, { target: { value: "keep going" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.generations.subscribe).toHaveBeenCalledWith("job-reconnect", expect.any(Function), expect.any(Function)));
    act(() => close("disconnected"));
    fireEvent.click(await screen.findByRole("button", { name: /reconnect response/i }));
    await waitFor(() => expect(api.generations.subscribe).toHaveBeenCalledTimes(2));
    expect(api.generations.subscribe).toHaveBeenLastCalledWith("job-reconnect", expect.any(Function), expect.any(Function));
  });
});
