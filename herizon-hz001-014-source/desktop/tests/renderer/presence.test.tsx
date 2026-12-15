import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../src/renderer/App";
import AvatarStage from "../../src/renderer/features/presence/AvatarStage";
import DisplayPicker, {
  readSavedDisplayPreference,
  writeSavedDisplayPreference
} from "../../src/renderer/features/presence/DisplayPicker";
import PresencePanel from "../../src/renderer/features/presence/PresencePanel";
import {
  applyBargeIn,
  PRESENCE_STATES,
  PRESENCE_STATE_LABELS,
  presenceStateLabel,
  resolveDisplayRestore,
  resolveEmbodiment,
  tasksUnchangedByBargeIn,
  type PresenceDisplayInfo,
  type PresenceRuntime,
  type PresenceTask
} from "../../src/renderer/features/presence/presenceState";
import type { LocalIntelligenceApi, PresenceDisplayInfo as ContractDisplay } from "../../src/shared/contracts";
import { IPC_CHANNELS } from "../../src/shared/contracts";

const sampleDisplays: ContractDisplay[] = [
  {
    id: 101,
    label: "Display 1 (primary)",
    bounds: { x: 0, y: 0, width: 1920, height: 1080 },
    scaleFactor: 1,
    primary: true
  },
  {
    id: 202,
    label: "Display 2",
    bounds: { x: 1920, y: 0, width: 2560, height: 1440 },
    scaleFactor: 1.25,
    primary: false
  }
];

type BridgeOverrides = Omit<Partial<LocalIntelligenceApi>, "presence" | "voice"> & {
  presence?: Partial<LocalIntelligenceApi["presence"]>;
  voice?: Partial<LocalIntelligenceApi["voice"]>;
};

function bridge(overrides: BridgeOverrides = {}): LocalIntelligenceApi {
  const { presence: presenceOverrides, voice: voiceOverrides, ...rootOverrides } = overrides;
  const presence: LocalIntelligenceApi["presence"] = {
    displays: vi.fn().mockResolvedValue({ ok: true, displays: sampleDisplays }),
    detach: vi.fn().mockResolvedValue({ ok: true }),
    attach: vi.fn().mockResolvedValue({ ok: true }),
    micro: vi.fn().mockResolvedValue({ ok: true }),
    hideToTray: vi.fn().mockResolvedValue({ ok: true }),
    showMain: vi.fn().mockResolvedValue({ ok: true }),
    onDocked: vi.fn().mockReturnValue(vi.fn()),
    onMicroClosed: vi.fn().mockReturnValue(vi.fn()),
    ...presenceOverrides
  };
  const voice: LocalIntelligenceApi["voice"] = {
    probe: vi.fn().mockResolvedValue({ ok: true }),
    transcribe: vi.fn().mockResolvedValue({ ok: true, text: "" }),
    speak: vi.fn().mockResolvedValue({ ok: true }),
    stop: vi.fn().mockResolvedValue({ ok: true }),
    arm: vi.fn().mockResolvedValue({ ok: true }),
    output: vi.fn().mockResolvedValue({ ok: true, enabled: true }),
    setOutput: vi.fn().mockImplementation((enabled: boolean) => Promise.resolve({ ok: true, enabled })),
    onUtterance: vi.fn().mockReturnValue(vi.fn()),
    onOutput: vi.fn().mockReturnValue(vi.fn()),
    setListening: vi.fn().mockImplementation((listening: boolean) => Promise.resolve({ ok: true, listening })),
    onListening: vi.fn().mockReturnValue(vi.fn()),
    onSpeaking: vi.fn().mockReturnValue(vi.fn()),
    ...voiceOverrides
  };
  return {
    health: vi.fn().mockResolvedValue({
      ok: true, loaded: ["qwen"],
      vram: { used_mib: 12000, free_mib: 4300, util_pct: 4, total_mib: 16300 }
    }),
    conversations: {
      list: vi.fn().mockResolvedValue({ data: [] }), create: vi.fn(), update: vi.fn(),
      pin: vi.fn(), archive: vi.fn(), resume: vi.fn(), export: vi.fn()
    },
    models: { list: vi.fn().mockResolvedValue({ data: [] }) },
    generations: { start: vi.fn(), cancel: vi.fn(), subscribe: vi.fn() },
    attachments: { pick: vi.fn(), upload: vi.fn(), remove: vi.fn() },
    settings: {
      get: vi.fn().mockResolvedValue({ default_model: "farm/current:qwen38-q2-16k", default_context: 16384, temperature: 0.2 }),
      update: vi.fn()
    },
    localInference: { stop: vi.fn() },
    desktop: {
      status: vi.fn().mockResolvedValue({
        selection: {}, managed: {}, residency: [], tournament: {},
        project: "NOT_CHECKED", discovery: { truth: "NOT_CHECKED" }
      })
    },
    presence,
    voice,
    operator: { loadSelected: vi.fn(), unloadSelected: vi.fn(), unloadAll: vi.fn() },
    gateway: { start: vi.fn().mockResolvedValue({ ok: true }) },
    clipboard: { writeText: vi.fn().mockResolvedValue(true) },
    appCommands: { subscribe: vi.fn().mockReturnValue(vi.fn()) },
    openExternal: vi.fn(),
    goals: {
      list: vi.fn().mockResolvedValue({ goals: [] }),
      create: vi.fn(), get: vi.fn(), pause: vi.fn(), resume: vi.fn(), cancel: vi.fn(),
      importContribution: vi.fn(), events: vi.fn().mockResolvedValue({ events: [] }),
      projects: vi.fn().mockResolvedValue({ projects: [], current_id: null }),
      pickRoot: vi.fn().mockResolvedValue(null),
      currentProjectRoot: vi.fn().mockResolvedValue(null),
      currentProject: vi.fn().mockResolvedValue(null),
      entries: vi.fn().mockResolvedValue({ entries: [], offset: 0, limit: 100 })
    },
    ...rootOverrides
  } as LocalIntelligenceApi;
}

describe("Local Presence foundation", () => {
  beforeEach(() => {
    localStorage.clear();
    window.localIntelligence = bridge();
  });

  it("exposes truthful labels for every presence state", () => {
    for (const state of PRESENCE_STATES) {
      expect(presenceStateLabel(state)).toBe(PRESENCE_STATE_LABELS[state]);
      expect(presenceStateLabel(state).length).toBeGreaterThan(2);
    }
    render(
      <div>
        {PRESENCE_STATES.map((state) => (
          <AvatarStage key={state} state={state} embodiment="bust" reducedMotion />
        ))}
      </div>
    );
    for (const state of PRESENCE_STATES) {
      expect(screen.getAllByText(PRESENCE_STATE_LABELS[state]).length).toBeGreaterThan(0);
    }
  });

  it("barge-in interrupts speech without cancelling queued or running tasks", () => {
    const tasks: PresenceTask[] = [
      { id: "t1", objective: "Scan factory receipts", status: "running" },
      { id: "t2", objective: "Draft operator note", status: "queued" }
    ];
    const runtime: PresenceRuntime = {
      state: "speaking",
      embodiment: "bust",
      tasks,
      muted: false,
      online: true,
      audioEnvelope: 0.8,
      subtitle: "Working on it",
      selectedDisplayId: null
    };
    const next = applyBargeIn(runtime);
    expect(next.state).toBe("interrupted");
    expect(next.audioEnvelope).toBe(0);
    expect(tasksUnchangedByBargeIn(runtime.tasks, next.tasks)).toBe(true);
    expect(next.tasks).toEqual(tasks);
    expect(next.tasks[0]?.status).toBe("running");
    expect(next.tasks[1]?.status).toBe("queued");

    render(
      <PresencePanel
        onClose={vi.fn()}
        initialState="speaking"
        initialTasks={tasks}
        reducedMotion
      />
    );
    const queue = screen.getByTestId("presence-task-queue");
    expect(within(queue).getByText("Scan factory receipts")).toBeInTheDocument();
    expect(within(queue).getByText("running")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("barge-in"));
    expect(screen.getByTestId("presence-state-label")).toHaveTextContent("Interrupted");
    expect(within(screen.getByTestId("presence-task-queue")).getByText("Scan factory receipts")).toBeInTheDocument();
    expect(within(screen.getByTestId("presence-task-queue")).getByText("running")).toBeInTheDocument();
    expect(within(screen.getByTestId("presence-task-queue")).getByText("queued")).toBeInTheDocument();
  });

  it("falls back to luminous-core under resource_limited or reduced-load mode", () => {
    expect(resolveEmbodiment("bust", "idle")).toBe("bust");
    expect(resolveEmbodiment("bust", "resource_limited")).toBe("luminous-core");
    expect(resolveEmbodiment("bust", "idle", true)).toBe("luminous-core");

    const bustView = render(
      <AvatarStage state="idle" embodiment="bust" reducedMotion />
    );
    expect(screen.getByTestId("bust-silhouette")).toBeInTheDocument();
    expect(screen.queryByTestId("luminous-core")).not.toBeInTheDocument();
    bustView.rerender(<AvatarStage state="resource_limited" embodiment="luminous-core" reducedMotion />);
    expect(screen.getByTestId("luminous-core")).toBeInTheDocument();
    expect(screen.queryByTestId("bust-silhouette")).not.toBeInTheDocument();
    expect(screen.getByTestId("presence-state-label")).toHaveTextContent("Resource limited");
    bustView.unmount();

    render(<PresencePanel onClose={vi.fn()} forceReducedLoad reducedMotion />);
    expect(screen.getByTestId("luminous-core")).toBeInTheDocument();
  });

  it("restores a saved display only when that device still exists", () => {
    const available: PresenceDisplayInfo[] = sampleDisplays.map((display) => ({
      id: display.id,
      label: display.label,
      bounds: display.bounds,
      scaleFactor: display.scaleFactor,
      primary: display.primary
    }));
    const savedOk = {
      id: 202,
      label: "Display 2",
      bounds: sampleDisplays[1]!.bounds,
      scaleFactor: 1.25
    };
    expect(resolveDisplayRestore(savedOk, available)).toEqual({
      display: available[1],
      restored: true,
      reason: "restored"
    });
    expect(resolveDisplayRestore({ ...savedOk, id: 999 }, available)).toEqual({
      display: null,
      restored: false,
      reason: "missing"
    });
    expect(resolveDisplayRestore(null, available).reason).toBe("none-saved");
    expect(resolveDisplayRestore(savedOk, []).reason).toBe("empty-inventory");
  });

  it("DisplayPicker restores when present and refuses missing monitors without rearranging", async () => {
    writeSavedDisplayPreference({
      id: 202,
      label: "Display 2",
      bounds: sampleDisplays[1]!.bounds,
      scaleFactor: 1.25
    });
    const onSelect = vi.fn();
    const restored = render(<DisplayPicker selectedId={null} onSelect={onSelect} identify />);
    await waitFor(() => expect(onSelect).toHaveBeenCalledWith(
      expect.objectContaining({ id: 202 }),
      expect.objectContaining({ restored: true, reason: "restored" })
    ));
    expect(screen.getByTestId("display-restore-note")).toHaveTextContent(/Restored monitor/i);
    expect(screen.getByTestId("identify-badge-101")).toHaveTextContent("1");
    expect(screen.getByTestId("identify-badge-202")).toHaveTextContent("2");
    restored.unmount();

    localStorage.clear();
    writeSavedDisplayPreference({
      id: 404,
      label: "Gone",
      bounds: { x: 0, y: 0, width: 800, height: 600 },
      scaleFactor: 1
    });
    const onMissing = vi.fn();
    render(<DisplayPicker selectedId={null} onSelect={onMissing} />);
    await waitFor(() => expect(onMissing).toHaveBeenCalledWith(
      null,
      expect.objectContaining({ restored: false, reason: "missing" })
    ));
    expect(screen.getByTestId("display-restore-note")).toHaveTextContent(/no longer connected/i);
    expect(readSavedDisplayPreference()?.id).toBe(404);
  });

  it("fails closed when display IPC is missing or returns ok:false", async () => {
    window.localIntelligence = bridge({
      presence: { displays: vi.fn().mockResolvedValue({ ok: false, displays: [], error: "Display enumeration failed." }) }
    });
    const onSelect = vi.fn();
    const failed = render(<DisplayPicker selectedId={null} onSelect={onSelect} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(/Display enumeration failed/i);
    expect(onSelect).toHaveBeenCalledWith(null, expect.objectContaining({ restored: false }));
    failed.unmount();

    window.localIntelligence = {
      ...bridge(),
      presence: undefined as unknown as LocalIntelligenceApi["presence"]
    };
    const onMissingApi = vi.fn();
    render(<DisplayPicker selectedId={null} onSelect={onMissingApi} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(/unavailable/i);
  });

  it("wires a Presence toggle beside Goals without breaking Goals", async () => {
    const api = bridge();
    window.localIntelligence = api;
    render(<App />);
    expect(screen.getByRole("button", { name: "Goals" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Presence" })).toBeInTheDocument();

    expect(await screen.findByRole("region", { name: "Herizon presence" })).toBeInTheDocument();
    expect(screen.getByTestId("bust-silhouette")).toBeInTheDocument();
    expect(screen.getAllByTestId("herizon-logo").length).toBeGreaterThan(0);
    expect(within(screen.getByRole("region", { name: "Herizon presence" })).queryByTestId("herizon-logo")).not.toBeInTheDocument();
    expect(screen.getByTestId("factory-evidence-placeholder")).toBeInTheDocument();
    expect(screen.getByTestId("presence-subtitles")).toBeInTheDocument();
    expect(screen.queryByLabelText("Message Local Intelligence")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Back to chat" }));
    expect(screen.getByLabelText("Message Local Intelligence")).toBeInTheDocument();
    expect(screen.getByTestId("herizon-companion")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Goals" }));
    expect(await screen.findByRole("region", { name: "Goals and scans" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Herizon presence" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Presence" }));
    expect(await screen.findByRole("region", { name: "Herizon presence" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Goals and scans" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("presence-detach"));
    expect(api.presence.detach).toHaveBeenCalled();
  });

  it("undocks only the micro companion from chat, never the medium presence window", async () => {
    const api = bridge();
    window.localIntelligence = api;
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Back to chat" }));
    fireEvent.click(await screen.findByRole("button", { name: "Undock Herizon micro window" }));
    expect(api.presence.micro).toHaveBeenCalled();
    expect(api.presence.detach).not.toHaveBeenCalled();
  });

  it("sends the full Local Intelligence window to the tray", async () => {
    const api = bridge();
    window.localIntelligence = api;
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Tray" }));
    expect(api.presence.hideToTray).toHaveBeenCalled();
  });

  it("exposes a Mic on control on the chat companion", async () => {
    window.localIntelligence = { ...bridge(), voice: undefined } as unknown as LocalIntelligenceApi;
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Back to chat" }));
    const mic = await screen.findByTestId("herizon-companion-mic");
    expect(mic).toHaveAttribute("aria-pressed", "false");
    expect(mic).toHaveTextContent(/Mic off/i);
    fireEvent.click(mic);
    await waitFor(() => expect(mic).toHaveAttribute("aria-pressed", "true"));
    await waitFor(() => expect(mic).toHaveTextContent(/Mic on/i));
    expect(screen.queryByTestId("herizon-companion-bubble")).not.toBeInTheDocument();
    expect(screen.getByTestId("herizon-companion-input")).toBeInTheDocument();
  });

  it("renders the micro window shell with type box and mic", () => {
    window.location.hash = "herizon-micro";
    try {
      render(<App />);
      expect(screen.getByTestId("herizon-companion")).toBeInTheDocument();
      expect(screen.getByTestId("herizon-companion-input")).toBeInTheDocument();
      expect(screen.getByTestId("herizon-companion-mic")).toBeInTheDocument();
      expect(screen.queryByTestId("herizon-companion-bubble")).not.toBeInTheDocument();
      expect(screen.getByTestId("herizon-avatar-picker")).toBeInTheDocument();
      expect(screen.getByTestId("herizon-avatar-count-1")).toBeInTheDocument();
      expect(screen.queryByTestId("herizon-avatar-count-3")).not.toBeInTheDocument();
      expect(screen.getByTestId("herizon-companion-status")).toHaveTextContent(/Idle|Working|Listening|Speaking|Offline/i);
      expect(screen.queryByTestId("presence-state-label")).not.toBeInTheDocument();
    } finally {
      window.location.hash = "";
    }
  });

  it("shows two mini avatars for the two-model coding team, not three", async () => {
    window.location.hash = "herizon-micro";
    try {
      window.localIntelligence = bridge({
        models: {
          list: vi.fn().mockResolvedValue({
            data: [{
              number: 9, group: "experimental", route: "farm/experimental:qwen35_2x9b",
              available: true, display_name: "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4"
            }]
          })
        },
        settings: {
          get: vi.fn().mockResolvedValue({
            default_model: "farm/experimental:qwen35_2x9b",
            default_context: 32768,
            temperature: 0.2
          }),
          update: vi.fn()
        }
      });
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("herizon-avatar-count-2")).toBeInTheDocument());
      expect(screen.queryByTestId("herizon-avatar-count-3")).not.toBeInTheDocument();
      await waitFor(() => expect(screen.getByTestId("avatar-team")).toHaveAttribute("data-count", "2"));
    } finally {
      window.location.hash = "";
    }
  });

  it("tells the truth when local speech is not ready", async () => {
    const probe = vi.fn().mockResolvedValue({ ok: false, error: "faster-whisper is not installed" });
    window.localIntelligence = bridge({
      voice: { probe, transcribe: vi.fn() }
    });
    render(<PresencePanel onClose={vi.fn()} reducedMotion />);
    fireEvent.click(screen.getByTestId("presence-mic"));
    expect(await screen.findByTestId("presence-subtitles")).toHaveTextContent(/faster-whisper/i);
    expect(probe).toHaveBeenCalled();
  });

  it("renders the popped-out shell with Pop in instead of Pop out", () => {
    window.location.hash = "herizon-float";
    try {
      render(<App />);
      expect(screen.getByRole("button", { name: "Pop in" })).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Pop out" })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Back to chat" })).not.toBeInTheDocument();
      expect(screen.getByTestId("presence-toolbar").className).toMatch(/presence-toolbar-detached/);
    } finally {
      window.location.hash = "";
    }
  });

  it("sends typed presence chat through the conversation path", () => {
    const onTranscript = vi.fn();
    render(<PresencePanel onClose={vi.fn()} reducedMotion onTranscript={onTranscript} />);
    fireEvent.change(screen.getByTestId("presence-compose-input"), { target: { value: "Hello Herizon" } });
    fireEvent.click(screen.getByTestId("presence-compose-send"));
    expect(onTranscript).toHaveBeenCalledWith("Hello Herizon");
  });

  it("places conversation bubbles beside the avatar and keeps LI off the body", () => {
    render(
      <PresencePanel
        onClose={vi.fn()}
        reducedMotion
        dialogue={[
          { id: "u1", role: "user", text: "Status check" },
          { id: "a1", role: "assistant", text: "All local systems are with you." }
        ]}
      />
    );
    expect(screen.getByTestId("presence-stage")).toBeInTheDocument();
    expect(screen.getByTestId("speech-live")).toBeInTheDocument();
    expect(screen.getByTestId("dialogue-you")).toHaveTextContent("Status check");
    expect(screen.getByTestId("dialogue-herizon")).toHaveTextContent("All local systems are with you.");
    expect(screen.getByTestId("bust-silhouette").textContent ?? "").not.toMatch(/\bLI\b/);
  });

  it("shows Pop in after detach and keeps the LI mark off the character", () => {
    const attach = vi.fn().mockResolvedValue({ ok: true });
    window.localIntelligence = bridge({
      presence: {
        displays: vi.fn().mockResolvedValue({ ok: true, displays: sampleDisplays }),
        detach: vi.fn().mockResolvedValue({ ok: true }),
        attach
      }
    });
    render(<PresencePanel onClose={vi.fn()} detached reducedMotion />);
    const toolbar = screen.getByTestId("presence-toolbar");
    expect(toolbar.className).toMatch(/presence-toolbar-detached/);
    expect(within(toolbar).getAllByRole("button")).toHaveLength(5);
    expect(screen.getByRole("button", { name: "Stop talking" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Pop in" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Pop out" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Back to chat" })).not.toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Herizon presence" })).queryByTestId("herizon-logo")).not.toBeInTheDocument();
    expect(screen.getByTestId("bust-silhouette").textContent ?? "").not.toMatch(/\bLI\b/);
    fireEvent.click(screen.getByTestId("presence-attach"));
    expect(attach).toHaveBeenCalled();
  });

  it("registers the presence displays IPC channel for main/preload contracts", () => {
    expect(IPC_CHANNELS).toContain("local-intelligence:presence:displays");
    expect(IPC_CHANNELS).toContain("local-intelligence:presence:detach");
    expect(IPC_CHANNELS).toContain("local-intelligence:presence:attach");
    expect(IPC_CHANNELS).toContain("local-intelligence:voice:probe");
    expect(IPC_CHANNELS).toContain("local-intelligence:voice:transcribe");
    expect(IPC_CHANNELS).toContain("local-intelligence:voice:speak");
    expect(IPC_CHANNELS).toContain("local-intelligence:voice:stop");
    expect(IPC_CHANNELS).toContain("local-intelligence:voice:set-output");
    expect(IPC_CHANNELS).toContain("local-intelligence:presence:micro");
    expect(IPC_CHANNELS).toContain("local-intelligence:presence:hide-to-tray");
    expect(IPC_CHANNELS).toContain("local-intelligence:presence:show-main");
  });

  it("renders layout regions: top strip, avatar, subtitles, objective queue, factory rail", async () => {
    await act(async () => {
      render(
        <PresencePanel
          onClose={vi.fn()}
          initialState="listening"
          initialTasks={[{ id: "q1", objective: "Hold the line", status: "queued" }]}
          reducedMotion
        />
      );
    });
    const panel = screen.getByRole("region", { name: "Herizon presence" });
    expect(within(panel).getByText("Herizon")).toBeInTheDocument();
    expect(within(panel).queryByTestId("herizon-logo")).not.toBeInTheDocument();
    expect(screen.getByTestId("presence-local-time")).toBeInTheDocument();
    expect(screen.getByTestId("presence-online")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Mic/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Voice" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop talking" })).toBeInTheDocument();
    expect(screen.getByTestId("presence-compose-input")).toBeInTheDocument();
    expect(within(screen.getByTestId("presence-toolbar")).getAllByRole("button")).toHaveLength(6);
    expect(screen.getByRole("button", { name: "Pop out" })).toBeInTheDocument();
    expect(screen.getByTestId("presence-objective")).toHaveTextContent("Hold the line");
    expect(screen.getByRole("complementary", { name: "Factory evidence" })).toBeInTheDocument();
    expect(screen.getByTestId("presence-state-label")).toHaveTextContent("Listening");
  });

  it("requests identify overlays through the displays IPC when Identify is clicked", async () => {
    const displays = vi.fn()
      .mockResolvedValueOnce({ ok: true, displays: sampleDisplays })
      .mockResolvedValue({ ok: true, displays: sampleDisplays });
    window.localIntelligence = bridge({
      presence: {
        displays,
        detach: vi.fn().mockResolvedValue({ ok: true }),
        attach: vi.fn().mockResolvedValue({ ok: true })
      }
    });
    render(<DisplayPicker selectedId={null} onSelect={vi.fn()} />);
    await waitFor(() => expect(displays).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "Identify" }));
    await waitFor(() => expect(displays).toHaveBeenCalledWith({ identify: true }));
  });
});
