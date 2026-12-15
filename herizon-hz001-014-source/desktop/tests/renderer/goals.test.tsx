import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import App from "../../src/renderer/App";
import GoalsPanel from "../../src/renderer/features/goals/GoalsPanel";
import type { LocalIntelligenceApi } from "../../src/shared/contracts";

const goal = { id: "goal-1", objective: "Inspect project", root: "E:\\Project", kind: "scan", state: "running",
  progress: { files_seen: 14, files_read: 10, directories: 3, bytes: 1024, skipped: 3, unreadable: 1 },
  summary: "", error: null, created_at: "2026-09-04T10:00:00Z", updated_at: "2026-09-04T10:00:00Z" };
const authorizedTask = {
  id: "task-1", objective: "Review the calculator", kind: "authorized_task", phase: "cancel_requested",
  project: { id: "project-123", name: "Calculator" }, route: "qwen", access_mode: "operator_required",
  route_reason: "Operator action is required before work can continue.", progress: {}, created_at: "2026-09-04T10:00:00Z",
  updated_at: "2026-09-04T10:00:00Z", artifacts: [{ path: "review.md", sha256: "a".repeat(64), status: "verified" }],
  checks: [{ kind: "pytest", outcome: "NOT_CHECKED" }]
};

describe("Persistent goals", () => {
  it("explains stale progress and automatic retry instead of exposing IPC transport failures", async () => {
    window.localIntelligence = { goals: { list: vi.fn().mockRejectedValue(new Error(
      "Error invoking remote method 'local-intelligence:goals:list': TypeError: fetch failed"
    )) } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/progress may be out of date/i);
    expect(alert).toHaveTextContent(/retry automatically/i);
    expect(alert).not.toHaveTextContent(/remote method|TypeError|fetch failed/);
  });
  it("preserves actionable non-transport error details", async () => {
    window.localIntelligence = { goals: { list: vi.fn().mockRejectedValue(new Error("Scan database could not be opened")) } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Scan database could not be opened");
  });
  it("retains saved progress through a failed poll and recovers the same goal without restarting work", async () => {
    vi.useFakeTimers();
    const list = vi.fn()
      .mockResolvedValueOnce({ goals: [goal] })
      .mockRejectedValueOnce(new Error("Gateway unavailable"))
      .mockResolvedValue({ goals: [{ ...goal, state: "paused", progress: { ...goal.progress, files_read: 11 } }] });
    const create = vi.fn();
    const resume = vi.fn();
    window.localIntelligence = { goals: { list, create, resume } } as unknown as LocalIntelligenceApi;
    const view = render(<GoalsPanel onClose={vi.fn()} />);
    try {
      await act(async () => {});
      expect(screen.getByText("10 files read")).toBeInTheDocument();
      const originalCard = screen.getByText("Inspect project").closest("article");
      await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
      expect(screen.getByRole("alert")).toHaveTextContent("Gateway unavailable");
      expect(screen.getByText("10 files read")).toBeInTheDocument();
      expect(screen.queryByText("Completed")).not.toBeInTheDocument();
      await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.getByText("11 files read")).toBeInTheDocument();
      expect(screen.getByText("Paused")).toBeInTheDocument();
      expect(screen.getAllByText("Inspect project")).toHaveLength(1);
      expect(screen.getByText("Inspect project").closest("article")).toBe(originalCard);
      expect(create).not.toHaveBeenCalled();
      expect(resume).not.toHaveBeenCalled();
      expect(list).toHaveBeenCalledTimes(3);
    } finally {
      view.unmount();
      vi.useRealTimers();
    }
  });
  it("shows the specific skipped file and reason when file coverage is requested", async () => {
    window.localIntelligence = { goals: { list: vi.fn().mockResolvedValue({ goals: [goal] }),
      entries: vi.fn().mockResolvedValue({ entries: [{ path: ".env", status: "skipped", kind: "file", bytes: 0,
        reason: "Sensitive path; content not read", sha256: null }], offset: 0, limit: 100 }) } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    await screen.findByText("Inspect project");
    fireEvent.click(screen.getByRole("button", { name: "File coverage" }));
    expect(await screen.findByRole("cell", { name: ".env" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Sensitive path; content not read" })).toBeInTheDocument();
  });
  it("obtains the selected project path through its dedicated bridge, not health metadata", async () => {
    window.localIntelligence = { goals: { list: vi.fn().mockResolvedValue({ goals: [] }),
      currentProjectRoot: vi.fn().mockResolvedValue("E:\\Selected project") } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByLabelText("Project or drive path")).toHaveValue("E:\\Selected project"));
    fireEvent.change(screen.getByLabelText("Project or drive path"), { target: { value: "E:\\Other" } });
    fireEvent.click(screen.getByRole("button", { name: "Use project" }));
    expect(screen.getByLabelText("Project or drive path")).toHaveValue("E:\\Selected project");
  });
  it("shows durable work with coverage counts and pause, resume, cancel controls", async () => {
    const api = { goals: {
      list: vi.fn().mockResolvedValue({ goals: [goal] }),
      pause: vi.fn().mockResolvedValue({ ...goal, state: "paused" }),
      resume: vi.fn().mockResolvedValue({ ...goal, state: "running" }),
      cancel: vi.fn().mockResolvedValue({ ...goal, state: "cancelled" })
    } };
    window.localIntelligence = api as unknown as LocalIntelligenceApi;
    render(<GoalsPanel projectRoot="E:\\Project" onClose={vi.fn()} />);
    expect(await screen.findByText("Inspect project")).toBeInTheDocument();
    expect(screen.getByText("14 files found")).toBeInTheDocument();
    expect(screen.getByText("1 unreadable")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    fireEvent.click(await screen.findByRole("button", { name: "Resume" }));
    await screen.findByRole("button", { name: "Pause" });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(await screen.findByText("Cancelled")).toBeInTheDocument();
  });

  it("requires an explicit scope and creates the entered goal without claiming analysis is complete", async () => {
    const create = vi.fn().mockResolvedValue({ ...goal, state: "queued" });
    window.localIntelligence = { goals: { list: vi.fn().mockResolvedValue({ goals: [] }), create } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    await screen.findByText("No goals yet");
    fireEvent.change(screen.getByLabelText("Goal"), { target: { value: "Inspect project" } });
    expect(screen.getByRole("button", { name: "Start goal" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Project or drive path"), { target: { value: "E:\\Project" } });
    fireEvent.click(screen.getByRole("button", { name: "Start goal" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith({ objective: "Inspect project", root: "E:\\Project", kind: "scan" }));
    expect(screen.getByText("Queued")).toBeInTheDocument();
    expect(screen.queryByText("Completed")).not.toBeInTheDocument();
  });

  it("reopens task evidence, renders cancellation as draining, and never exposes technical route tags", async () => {
    const task = { ...authorizedTask, route: "local", access_mode: "unavailable", route_reason: "Local route is currently unavailable." };
    window.localIntelligence = { goals: {
      list: vi.fn().mockResolvedValue({ goals: [task] }),
      events: vi.fn().mockResolvedValue({ events: [
        { id: 1, phase: "queued", message: "Authorized task admitted", created_at: "2026-09-04T10:00:00Z" },
        { id: 2, phase: "cancel_requested", message: "Cancellation requested", created_at: "2026-09-04T10:01:00Z" }
      ] })
    } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    expect(await screen.findByText("Review the calculator")).toBeInTheDocument();
    expect(screen.getAllByText("Draining cancellation").length).toBeGreaterThan(0);
    expect(screen.queryByText("Completed")).not.toBeInTheDocument();
    expect(screen.getByText("Route: Local Intelligence")).toBeInTheDocument();
    expect(screen.queryByText("Operator action required")).not.toBeInTheDocument();
    expect(await screen.findByText("Task cancellation is in progress.")).toBeInTheDocument();
    expect(screen.getByText("Result: Cancellation is still draining")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Evidence details"));
    expect(screen.getByText(`Artifact hash: ${"a".repeat(64)} · Verified`)).toBeInTheDocument();
    expect(screen.getByText("Check: pytest · NOT_CHECKED")).toBeInTheDocument();
    expect(screen.queryByText("farm/current:qwen38-q2-16k")).not.toBeInTheDocument();
    expect(screen.queryByText("project-123")).not.toBeInTheDocument();
    expect(screen.queryByText("review.md")).not.toBeInTheDocument();
    expect(screen.getByText("Why: Local route is currently unavailable.")).toBeInTheDocument();
  });

  it("uses a fixed event explanation when a well-shaped durable event contains technical text", async () => {
    const marker = "Bearer FAKE_TEST_SECRET E:/private/raw.log";
    window.localIntelligence = { goals: {
      list: vi.fn().mockResolvedValue({ goals: [{ ...authorizedTask, phase: "queued" }] }),
      events: vi.fn().mockResolvedValue({ events: [{ id: 1, phase: "queued", message: marker, created_at: 1 }] })
    } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    expect(await screen.findByText("Task queued.")).toBeInTheDocument();
    expect(screen.queryByText(marker)).not.toBeInTheDocument();
    expect(screen.queryByText(/FAKE_TEST_SECRET|private\/raw\.log/)).not.toBeInTheDocument();
  });

  it("does not promote mixed checks while the durable phase is still verifying", async () => {
    const task = { ...authorizedTask, phase: "verifying", checks: [{ kind: "pytest", outcome: "PASSED" }, { kind: "lint", outcome: "FAILED" }] };
    window.localIntelligence = { goals: { list: vi.fn().mockResolvedValue({ goals: [task] }), events: vi.fn().mockResolvedValue({ events: [] }) } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    expect(await screen.findByText("Result: In progress — durable evidence is being verified")).toBeInTheDocument();
  });

  it("sends one idempotent authorized-task request with a project ID and no root authority", async () => {
    let resolve!: (record: typeof authorizedTask) => void;
    const create = vi.fn().mockReturnValue(new Promise<typeof authorizedTask>((done) => { resolve = done; }));
    window.localIntelligence = { goals: {
      list: vi.fn().mockResolvedValue({ goals: [] }), create,
      projects: vi.fn().mockResolvedValue({ projects: [{ id: "project-123", name: "Calculator" }], current_id: "project-123" })
    } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    await screen.findByText("No goals yet");
    fireEvent.change(screen.getByLabelText("Goal"), { target: { value: "Review the calculator" } });
    fireEvent.change(screen.getByLabelText("Work type"), { target: { value: "authorized_task" } });
    fireEvent.change(screen.getByLabelText("Expected artifacts"), { target: { value: "src/widget.py" } });
    fireEvent.change(screen.getByLabelText("Pytest target"), { target: { value: "tests/test_widget.py" } });
    const start = await screen.findByRole("button", { name: "Start task" });
    fireEvent.click(start); fireEvent.click(start);
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(create).toHaveBeenCalledWith(expect.objectContaining({
      kind: "authorized_task", objective: "Review the calculator", project_id: "project-123",
      request_key: expect.stringMatching(/^desktop-task-/), template: "python_edit_and_test",
      expected_artifacts: ["src/widget.py"], pytest_target: "tests/test_widget.py"
    }));
    const submitted = create.mock.calls[0]?.[0];
    expect(submitted).toBeDefined();
    expect(submitted).not.toHaveProperty("root");
    await act(async () => resolve(authorizedTask));
    expect(await screen.findByText("Review the calculator")).toBeInTheDocument();
  });

  it("lists registered projects locally and starts a checked task only after an explicit selection", async () => {
    const create = vi.fn().mockResolvedValue({ ...authorizedTask, phase: "queued" });
    window.localIntelligence = { goals: {
      list: vi.fn().mockResolvedValue({ goals: [] }), create,
      projects: vi.fn().mockResolvedValue({ projects: [{ id: "project-a", name: "Alpha" }, { id: "project-b", name: "Beta" }], current_id: null })
    } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    await screen.findByText("No goals yet");
    fireEvent.change(screen.getByLabelText("Goal"), { target: { value: "Fix the calculator" } });
    fireEvent.change(screen.getByLabelText("Work type"), { target: { value: "authorized_task" } });
    expect(screen.getByRole("status")).toHaveTextContent(/Choose a registered project/i);
    expect(screen.getByRole("button", { name: "Start task" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Registered project"), { target: { value: "project-b" } });
    fireEvent.change(screen.getByLabelText("Expected artifacts"), { target: { value: "src/widget.py" } });
    fireEvent.change(screen.getByLabelText("Pytest target"), { target: { value: "tests/test_widget.py" } });
    fireEvent.click(screen.getByRole("button", { name: "Start task" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({
      project_id: "project-b", template: "python_edit_and_test", kind: "authorized_task",
      expected_artifacts: ["src/widget.py"], pytest_target: "tests/test_widget.py"
    })));
    expect(create.mock.calls[0]?.[0]).not.toHaveProperty("root");
  });

  it("preserves declaration whitespace for strict main-process validation", async () => {
    const create = vi.fn().mockResolvedValue({ ...authorizedTask, phase: "queued" });
    window.localIntelligence = { goals: {
      list: vi.fn().mockResolvedValue({ goals: [] }), create,
      projects: vi.fn().mockResolvedValue({ projects: [{ id: "project-a", name: "Alpha" }], current_id: "project-a" })
    } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    await screen.findByText("No goals yet");
    fireEvent.change(screen.getByLabelText("Goal"), { target: { value: "Check exact declarations" } });
    fireEvent.change(screen.getByLabelText("Work type"), { target: { value: "authorized_task" } });
    fireEvent.change(screen.getByLabelText("Expected artifacts"), { target: { value: " src/widget.py " } });
    fireEvent.change(screen.getByLabelText("Pytest target"), { target: { value: " tests/test_widget.py " } });
    fireEvent.click(screen.getByRole("button", { name: "Start task" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({
      expected_artifacts: [" src/widget.py "], pytest_target: " tests/test_widget.py "
    })));
  });

  it.each(["preparing", "routed", "executing", "verifying"])("keeps pause and cancel available while %s and deduplicates the action", async (phase) => {
    let resolve!: (record: typeof authorizedTask) => void;
    const pause = vi.fn().mockReturnValue(new Promise<typeof authorizedTask>((done) => { resolve = done; }));
    window.localIntelligence = { goals: { list: vi.fn().mockResolvedValue({ goals: [{ ...authorizedTask, phase }] }), pause, events: vi.fn().mockResolvedValue({ events: [] }) } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    expect(await screen.findByRole("button", { name: "Pause" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Pause" })); fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    await waitFor(() => expect(pause).toHaveBeenCalledTimes(1));
    await act(async () => resolve({ ...authorizedTask, phase: "paused" }));
    expect(await screen.findByRole("button", { name: "Resume" })).toBeInTheDocument();
  });

  it("allows cancellation but not pause while an operator-required task is waiting", async () => {
    const cancel = vi.fn().mockResolvedValue({ ...authorizedTask, phase: "cancel_requested" });
    window.localIntelligence = { goals: { list: vi.fn().mockResolvedValue({ goals: [{ ...authorizedTask, phase: "operator_required" }] }), cancel, events: vi.fn().mockResolvedValue({ events: [] }) } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    expect(await screen.findByRole("button", { name: "Cancel" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(cancel).toHaveBeenCalledTimes(1));
  });

  it("imports operator contribution hashes without sending a root", async () => {
    const importContribution = vi.fn().mockResolvedValue({ ...authorizedTask, phase: "completed" });
    window.localIntelligence = { goals: { list: vi.fn().mockResolvedValue({ goals: [{ ...authorizedTask, phase: "operator_required" }] }), cancel: vi.fn(), importContribution, events: vi.fn().mockResolvedValue({ events: [] }) } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    expect(await screen.findByRole("button", { name: "Import contribution" })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Contribution hashes"), { target: { value: `review.md ${"a".repeat(64)}` } });
    fireEvent.click(screen.getByRole("button", { name: "Import contribution" }));
    await waitFor(() => expect(importContribution).toHaveBeenCalledWith({ id: "task-1", reported_artifacts: { "review.md": "a".repeat(64) } }));
    const [firstCall] = importContribution.mock.calls;
    expect(firstCall).toBeDefined();
    expect(JSON.stringify(firstCall?.[0])).not.toContain("root");
  });

  it("uses the durable phase, not one check, as the plain-English result", async () => {
    const records = [
      { ...authorizedTask, id: "partial", phase: "partial", checks: [{ kind: "pytest", outcome: "PASS" }] },
      { ...authorizedTask, id: "failed", phase: "failed", checks: [{ kind: "pytest", outcome: "PASS" }] },
      { ...authorizedTask, id: "factory", phase: "completed", route: "factory", checks: [], artifacts: [] }
    ];
    window.localIntelligence = { goals: { list: vi.fn().mockResolvedValue({ goals: records }), events: vi.fn().mockResolvedValue({ events: [] }) } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    expect(await screen.findByText("Result: Partial — durable evidence retained")).toBeInTheDocument();
    expect(screen.getByText("Result: Failed — durable verification did not pass")).toBeInTheDocument();
    expect(screen.getByText("Result: Completed — durable verification passed")).toBeInTheDocument();
  });

  it("shows durable document verification without promoting an uncertain launch", async () => {
    const records = [
      { ...authorizedTask, id: "observed-action", phase: "completed", actions: [{
        action_id: "action-observed", state: "observed",
        request: { target: { document_ref: "approved/proposal.txt", app_id: "windows.notepad" } },
        receipt: { verification: "PASS" }
      }] },
      { ...authorizedTask, id: "uncertain-action", phase: "partial", actions: [{
        action_id: "action-uncertain", state: "uncertain",
        request: { target: { document_ref: "reports/result.pdf", app_id: "windows.adobe-acrobat" } },
        receipt: { verification: "UNCERTAIN" }
      }] }
    ];
    window.localIntelligence = { goals: {
      list: vi.fn().mockResolvedValue({ goals: records }),
      events: vi.fn().mockResolvedValue({ events: [] })
    } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    expect(await screen.findByText("approved/proposal.txt")).toBeInTheDocument();
    expect(screen.getByText("Exact document window opened — verified")).toBeInTheDocument();
    expect(screen.getByText("Windows may have opened the document — exact window not verified")).toBeInTheDocument();
  });

  it("contains malformed task projections and labels an unavailable durable timeline", async () => {
    const malformed = { id: "task-malformed", objective: "Recover task", kind: "authorized_task", phase: null, project: null, route: null, access_mode: null, route_reason: "E:/private/token", artifacts: [{ sha256: "a".repeat(64), status: "secret-path" }], checks: [{ kind: "shell", outcome: "token-value" }] };
    window.localIntelligence = { goals: { list: vi.fn().mockResolvedValue({ goals: [malformed] }), events: vi.fn().mockRejectedValue(new Error("events unavailable")) } } as unknown as LocalIntelligenceApi;
    render(<GoalsPanel onClose={vi.fn()} />);
    expect(await screen.findByText("Recover task")).toBeInTheDocument();
    expect(screen.getByText("Route: Route not checked")).toBeInTheDocument();
    expect(screen.getByText(/Timeline unavailable/i)).toBeInTheDocument();
    expect(screen.getByText("Check: NOT_CHECKED · NOT_CHECKED")).toBeInTheDocument();
    expect(screen.getByText(`Artifact hash: ${"a".repeat(64)} · NOT_CHECKED`)).toBeInTheDocument();
    expect(screen.queryByText("secret-path")).not.toBeInTheDocument();
    expect(screen.queryByText("token-value")).not.toBeInTheDocument();
    expect(screen.queryByText("E:/private/token")).not.toBeInTheDocument();
  });
});
