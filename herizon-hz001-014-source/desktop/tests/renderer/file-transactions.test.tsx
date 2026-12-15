import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import FileTransactionPanel from "../../src/renderer/features/goals/FileTransactionPanel";
import type { LocalIntelligenceApi } from "../../src/shared/contracts";

const record = (state = "prepared", overrides: Record<string, unknown> = {}) => ({
  transaction_id: "transaction-1", task_id: "task-1", request_key: "request-1",
  state, operation: "copy", source: { root_id: "root-a", document_ref: "draft.txt" },
  destination: { root_id: "root-b", document_ref: "archive/draft.txt" },
  collision_policy: "refuse", verification: state === "applied" ? "PASS" : "NOT_CHECKED",
  error_code: null, undo_available: state === "applied", undo_unavailable_reason: null,
  ...overrides
});

const preview = {
  preview_id: "preview-1", kind: "apply", task_id: "task-1", transaction_id: "transaction-1",
  operation: "copy", source: { root_id: "root-a", document_ref: "draft.txt" },
  destination: { root_id: "root-b", document_ref: "archive/draft.txt" }, collision_policy: "refuse",
  steps: [{ ordinal: 0, kind: "validate_source" }, { ordinal: 1, kind: "copy_stage" }],
  expires_at: "2026-09-07T15:00:00.000Z"
} as const;

function api(overrides: Record<string, unknown> = {}) {
  const prepare = vi.fn().mockResolvedValue({ preview, transaction: record() });
  const execute = vi.fn().mockResolvedValue(record("applied"));
  const list = vi.fn().mockResolvedValue({ transactions: [] });
  window.localIntelligence = {
    actions: { inventory: vi.fn().mockResolvedValue({
      roots: [{ root_id: "root-a", name: "Project A" }, { root_id: "root-b", name: "Project B" }],
      applications: [], coverage: "explicit_bindings_only"
    }) },
    fileTransactions: {
      prepare, execute, list,
      loadEditSource: vi.fn().mockResolvedValue({
        source: { root_id: "root-a", document_ref: "draft.txt" },
        old: "Old text\n", utf8_bytes: 9, sha256: "a".repeat(64)
      }),
      discardEditSource: vi.fn().mockResolvedValue({ discarded: true }),
      prepareUndo: vi.fn(), executeUndo: vi.fn(), reconcile: vi.fn(),
      discardPreview: vi.fn().mockResolvedValue({ discarded: true }),
      ...overrides
    }
  } as unknown as LocalIntelligenceApi;
  return { prepare, execute, list };
}

async function fillAndPrepare() {
  await waitFor(() => expect(screen.getByLabelText("Source root")).toHaveValue("root-a"));
  fireEvent.change(screen.getByLabelText("Source file"), { target: { value: "draft.txt" } });
  fireEvent.change(screen.getByLabelText("Destination root"), { target: { value: "root-b" } });
  fireEvent.change(screen.getByLabelText("Destination file"), { target: { value: "archive/draft.txt" } });
  fireEvent.click(screen.getByRole("button", { name: "Prepare file action" }));
}

describe("recoverable file action UI", () => {
  it("loads a current edit preimage, previews only hashes and counts, and executes once", async () => {
    const editRecord = {
      ...record(), operation: "edit" as const, destination: null,
      collision_policy: "not_applicable" as const
    };
    const editPreview = {
      preview_id: "preview-edit", kind: "apply" as const,
      task_id: "task-1", transaction_id: "transaction-1", operation: "edit" as const,
      source: { root_id: "root-a", document_ref: "draft.txt" }, destination: null,
      collision_policy: "not_applicable" as const,
      edit: {
        old_utf8_bytes: 9, new_utf8_bytes: 13,
        old_sha256: "a".repeat(64), new_sha256: "b".repeat(64)
      },
      steps: [
        { ordinal: 0, kind: "validate_source" },
        { ordinal: 1, kind: "checkpoint_source" },
        { ordinal: 2, kind: "stage_edit" },
        { ordinal: 3, kind: "park_source" },
        { ordinal: 4, kind: "publish_edit" },
        { ordinal: 5, kind: "remove_edit_backup" },
        { ordinal: 6, kind: "verify_postimage" }
      ],
      expires_at: "2026-09-07T15:00:00.000Z"
    };
    const prepare = vi.fn().mockResolvedValue({ preview: editPreview, transaction: editRecord });
    const loadEditSource = vi.fn().mockResolvedValue({
      source: editPreview.source, old: "Old text\n", utf8_bytes: 9, sha256: "a".repeat(64)
    });
    const execute = vi.fn().mockResolvedValue({ ...editRecord, state: "applied" });
    api({ prepare, loadEditSource, execute });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={[]} />);
    await waitFor(() => expect(screen.getByLabelText("Source root")).toHaveValue("root-a"));
    fireEvent.change(screen.getByLabelText("File action"), { target: { value: "edit" } });
    fireEvent.change(screen.getByLabelText("Source file"), { target: { value: "draft.txt" } });
    expect(screen.queryByLabelText("Destination root")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Prepare file action" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Load current source" }));
    await waitFor(() => expect(loadEditSource).toHaveBeenCalledWith({
      conversation_id: "conversation-1",
      source: { root_id: "root-a", document_ref: "draft.txt" }
    }));
    expect(screen.getByLabelText("Current source text")).toHaveValue("Old text\n");
    expect(screen.getByLabelText("Current source text")).toHaveAttribute("readonly");
    fireEvent.change(screen.getByLabelText("New source text"), { target: { value: "Revised text\n" } });
    fireEvent.click(screen.getByRole("button", { name: "Prepare file action" }));

    await waitFor(() => expect(prepare).toHaveBeenCalledWith(expect.objectContaining({
      operation: "edit",
      objective: "Edit draft.txt",
      destination: null,
      edit: { old: "Old text\n", new: "Revised text\n" }
    })));
    const region = await screen.findByRole("region", { name: "File action preview" });
    expect(region).toHaveTextContent("Old: 9 UTF-8 bytes");
    expect(region).toHaveTextContent(`SHA-256 ${"a".repeat(64)}`);
    expect(region).toHaveTextContent("New: 13 UTF-8 bytes");
    expect(region).not.toHaveTextContent("Old text");
    expect(region).not.toHaveTextContent("Revised text");
    expect(screen.queryByLabelText("Current source text")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("New source text")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Execute file action" }));
    await waitFor(() => expect(execute).toHaveBeenCalledWith("preview-edit"));
    expect(execute).toHaveBeenCalledOnce();
    expect(screen.queryByText("Edit execution is unavailable in this desktop build.")).not.toBeInTheDocument();
  });

  it("invalidates a loaded edit preimage when its semantic source changes", async () => {
    const discardEditSource = vi.fn().mockResolvedValue({ discarded: true });
    api({ discardEditSource });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={[]} />);
    await waitFor(() => expect(screen.getByLabelText("Source root")).toHaveValue("root-a"));
    fireEvent.change(screen.getByLabelText("File action"), { target: { value: "edit" } });
    fireEvent.change(screen.getByLabelText("Source file"), { target: { value: "draft.txt" } });
    fireEvent.click(screen.getByRole("button", { name: "Load current source" }));
    expect(await screen.findByLabelText("Current source text")).toHaveValue("Old text\n");

    fireEvent.change(screen.getByLabelText("Source file"), { target: { value: "other.txt" } });

    expect(screen.queryByLabelText("Current source text")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Prepare file action" })).toBeDisabled();
    await waitFor(() => expect(discardEditSource).toHaveBeenCalled());
  });

  it("renders edit history without a destination arrow", async () => {
    api({ list: vi.fn().mockResolvedValue({ transactions: [{
      ...record("applied"), operation: "edit", destination: null,
      collision_policy: "not_applicable"
    }] }) });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);

    expect(await screen.findByText("Edit: draft.txt")).toBeInTheDocument();
    expect(screen.queryByText(/Edit:.*→/)).not.toBeInTheDocument();
  });
  it("prepares, previews, and labels a move in durable history", async () => {
    const moveRecord = {
      ...record("applied"),
      operation: "move" as const
    };
    const movePreview = {
      ...preview,
      operation: "move" as const,
      steps: [
        { ordinal: 0, kind: "validate_source" },
        { ordinal: 1, kind: "checkpoint_source" },
        { ordinal: 2, kind: "copy_stage" },
        { ordinal: 3, kind: "publish_destination" },
        { ordinal: 4, kind: "remove_source" },
        { ordinal: 5, kind: "verify_postimage" }
      ]
    };
    const prepare = vi.fn().mockResolvedValue({
      preview: movePreview,
      transaction: { ...moveRecord, state: "prepared", verification: "NOT_CHECKED" }
    });
    api({
      prepare,
      list: vi.fn().mockResolvedValue({ transactions: [moveRecord] })
    });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);
    await waitFor(() => expect(screen.getByLabelText("Source root")).toHaveValue("root-a"));
    expect(screen.getByRole("option", { name: "Move" })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("File action"), { target: { value: "move" } });
    await fillAndPrepare();

    expect(prepare).toHaveBeenCalledWith(expect.objectContaining({
      operation: "move",
      objective: "Move draft.txt to archive/draft.txt"
    }));
    const region = await screen.findByRole("region", { name: "File action preview" });
    expect(region).toHaveTextContent("Move preview");
    expect(region).toHaveTextContent("checkpoint source");
    expect(region).toHaveTextContent("remove source");
    expect(await screen.findByText("Move: draft.txt → archive/draft.txt")).toBeInTheDocument();
  });

  it("requires an explicit replace choice and warns about retained private undo material", async () => {
    const replacePreview = {
      ...preview,
      preview_id: "preview-replace",
      collision_policy: "replace" as const,
      steps: [
        { ordinal: 0, kind: "validate_source" },
        { ordinal: 1, kind: "copy_stage" },
        { ordinal: 2, kind: "validate_destination" },
        { ordinal: 3, kind: "checkpoint_destination" },
        { ordinal: 4, kind: "park_destination" },
        { ordinal: 5, kind: "publish_destination" },
        { ordinal: 6, kind: "verify_postimage" }
      ]
    };
    const prepare = vi.fn().mockResolvedValue({
      preview: replacePreview,
      transaction: { ...record(), collision_policy: "replace" }
    });
    api({ prepare });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={[]} />);
    await waitFor(() => expect(screen.getByLabelText("Source root")).toHaveValue("root-a"));
    fireEvent.change(screen.getByLabelText("Source file"), { target: { value: "draft.txt" } });
    fireEvent.change(screen.getByLabelText("Destination root"), { target: { value: "root-b" } });
    fireEvent.change(screen.getByLabelText("Destination file"), {
      target: { value: "archive/draft.txt" }
    });
    expect(screen.getByLabelText("Collision policy")).toHaveValue("refuse");
    fireEvent.change(screen.getByLabelText("Collision policy"), {
      target: { value: "replace" }
    });
    expect(screen.getByText(
      "Replace is explicit. The existing destination is retained as private undo material until the action and any undo complete."
    )).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Prepare file action" }));

    await waitFor(() => expect(prepare).toHaveBeenCalledWith(expect.objectContaining({
      collision_policy: "replace"
    })));
    const region = await screen.findByRole("region", { name: "File action preview" });
    expect(region).toHaveTextContent(
      "This action replaces the existing destination. Its preimage is retained as private undo material."
    );
    expect(region).toHaveTextContent("park destination");
    expect(region).not.toHaveTextContent(/storage_ref|checkpoint_id|[A-Z]:\\/);
  });

  it("shows the exact preview before a separate execution and deduplicates confirmation", async () => {
    const { prepare, execute } = api();
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={[]} />);
    await fillAndPrepare();
    expect(await screen.findByRole("region", { name: "File action preview" })).toHaveTextContent("validate source");
    expect(prepare).toHaveBeenCalledOnce();
    expect(execute).not.toHaveBeenCalled();
    const confirm = screen.getByRole("button", { name: "Execute file action" });
    fireEvent.click(confirm); fireEvent.click(confirm);
    await waitFor(() => expect(execute).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/postimage was verified/i)).toBeInTheDocument();
  });

  it("polls only the read ledger and never starts a mutation from an effect", async () => {
    vi.useFakeTimers();
    const { prepare, execute, list } = api();
    const view = render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);
    try {
      await act(async () => {});
      expect(list).toHaveBeenCalledWith("task-1");
      await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
      expect(list.mock.calls.length).toBeGreaterThanOrEqual(2);
      expect(prepare).not.toHaveBeenCalled();
      expect(execute).not.toHaveBeenCalled();
    } finally { view.unmount(); vi.useRealTimers(); }
  });

  it("surfaces uncertain and conflict states without destructive retry controls", async () => {
    api({ list: vi.fn().mockResolvedValue({ transactions: [
      record("uncertain"), { ...record("undo_conflict"), transaction_id: "transaction-2" }
    ] }) });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);
    expect(await screen.findByText("File outcome uncertain — reconcile the durable record before any new file action.")).toBeInTheDocument();
    expect(screen.getByText(
      "Undo stopped and preserved the changed current file. No recovery action was started. Recovery proposal: copy it to a new destination you choose through a fresh preview, inspect the copy, then decide whether to prepare another undo."
    )).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /retry/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Prepare undo" })).not.toBeInTheDocument();
  });

  it("keeps the conflict version available for a fresh explicit copy preview", async () => {
    const prepare = vi.fn().mockResolvedValue({ preview, transaction: record() });
    api({
      list: vi.fn().mockResolvedValue({ transactions: [record("undo_conflict")] }),
      prepare
    });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);
    expect(await screen.findByText(/Recovery proposal: copy it to a new destination/i)).toBeInTheDocument();

    await fillAndPrepare();

    await waitFor(() => expect(prepare).toHaveBeenCalledWith(expect.objectContaining({
      operation: "copy",
      source: { root_id: "root-a", document_ref: "draft.txt" },
      destination: { root_id: "root-b", document_ref: "archive/draft.txt" },
      collision_policy: "refuse"
    })));
    expect(await screen.findByRole("region", { name: "File action preview" })).toBeVisible();
    expect(screen.queryByRole("button", { name: /retry/i })).not.toBeInTheDocument();
  });

  it("reconciles an uncertain execution without retrying and preserves the unlocked draft when settled", async () => {
    const uncertain = record("uncertain");
    const settled = record("applied");
    const execute = vi.fn().mockRejectedValue(new Error("receipt response lost"));
    const list = vi.fn().mockResolvedValue({ transactions: [uncertain] });
    const reconcile = vi.fn().mockResolvedValue({
      mode: "apply",
      settled: true,
      transaction: settled
    });
    api({ execute, list, reconcile });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={[]} />);
    await fillAndPrepare();
    fireEvent.click(await screen.findByRole("button", { name: "Execute file action" }));
    const reconcileButton = await screen.findByRole("button", { name: "Reconcile" });
    expect(screen.queryByRole("button", { name: /retry/i })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Source file")).toBeDisabled();
    expect(screen.getByLabelText("Source file")).toHaveValue("draft.txt");

    fireEvent.click(reconcileButton);

    await waitFor(() => expect(reconcile).toHaveBeenCalledWith({
      conversation_id: "conversation-1",
      task_id: "task-1",
      transaction_id: "transaction-1"
    }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Prepare file action" })).toBeEnabled());
    expect(screen.getByLabelText("Source file")).toHaveValue("draft.txt");
    expect(execute).toHaveBeenCalledTimes(1);
  });

  it("keeps mutations locked with precise wording after inconclusive reconciliation", async () => {
    const uncertain = {
      ...record("uncertain"), operation: "edit" as const, destination: null,
      collision_policy: "not_applicable" as const
    };
    const reconcile = vi.fn().mockResolvedValue({
      mode: "apply",
      settled: false,
      transaction: uncertain
    });
    api({
      list: vi.fn().mockResolvedValue({ transactions: [uncertain] }),
      reconcile
    });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);

    fireEvent.click(await screen.findByRole("button", { name: "Reconcile" }));

    expect(await screen.findByText(
      "Reconciliation was inconclusive. No mutation was attempted; file mutation controls remain locked until a later observation proves the durable outcome."
    )).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Prepare file action" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: /retry|execute/i })).not.toBeInTheDocument();
    expect(reconcile).toHaveBeenCalledOnce();
  });

  it("does not offer an active reconciliation control without its conversation lineage", async () => {
    api({
      list: vi.fn().mockResolvedValue({ transactions: [record("uncertain")] })
    });
    render(<FileTransactionPanel taskIds={["task-1"]} />);

    expect(await screen.findByRole("button", { name: "Reconcile" })).toBeDisabled();
  });

  it("requires a second confirmation for edit undo and shows its exact restoration steps", async () => {
    const editApplied = {
      ...record("applied"), operation: "edit" as const, destination: null,
      collision_policy: "not_applicable" as const
    };
    const undoPreview = {
      ...preview,
      preview_id: "undo-edit-preview",
      kind: "undo" as const,
      operation: "edit" as const,
      destination: null,
      collision_policy: "not_applicable" as const,
      edit: {
        old_utf8_bytes: 9, new_utf8_bytes: 13,
        old_sha256: "a".repeat(64), new_sha256: "b".repeat(64)
      },
      steps: [
        { ordinal: 0, kind: "validate_owned_postimage" },
        { ordinal: 1, kind: "stage_checkpoint_restore" },
        { ordinal: 2, kind: "park_edit_postimage" },
        { ordinal: 3, kind: "publish_checkpoint_restore" },
        { ordinal: 4, kind: "remove_undo_backup" },
        { ordinal: 5, kind: "verify_restored" }
      ]
    };
    const prepareUndo = vi.fn().mockResolvedValue({
      preview: undoPreview,
      transaction: { ...editApplied, state: "undo_prepared" }
    });
    const executeUndo = vi.fn().mockResolvedValue({ ...editApplied, state: "undone" });
    api({
      list: vi.fn().mockResolvedValue({ transactions: [editApplied] }),
      prepareUndo, executeUndo
    });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);
    fireEvent.click(await screen.findByRole("button", { name: "Prepare undo" }));
    const region = await screen.findByRole("region", { name: "File action preview" });
    expect(region).toHaveTextContent("stage checkpoint restore");
    expect(region).toHaveTextContent("remove undo backup");
    expect(region).toHaveTextContent(`SHA-256 ${"a".repeat(64)}`);
    expect(screen.getByRole("button", { name: "Confirm undo" })).toBeInTheDocument();
    expect(executeUndo).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Confirm undo" }));
    await waitFor(() => expect(executeUndo).toHaveBeenCalledWith("undo-edit-preview"));
    expect(executeUndo).toHaveBeenCalledOnce();
  });

  it("freezes the draft while its exact preview is pending", async () => {
    const { prepare } = api();
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={[]} />);
    await fillAndPrepare();
    await screen.findByRole("region", { name: "File action preview" });
    expect(screen.getByLabelText("File action")).toBeDisabled();
    expect(screen.getByLabelText("Source root")).toBeDisabled();
    expect(screen.getByLabelText("Source file")).toBeDisabled();
    expect(screen.getByLabelText("Destination root")).toBeDisabled();
    expect(screen.getByLabelText("Destination file")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Prepare file action" })).toBeDisabled();
    expect(screen.getByRole("region", { name: "File action preview" })).toHaveTextContent("Project A (root-a): draft.txt");
    expect(screen.getByRole("region", { name: "File action preview" })).toHaveTextContent("Project B (root-b): archive/draft.txt");
    expect(prepare).toHaveBeenCalledOnce();
  });

  it("revokes the main-process preview before clearing a cancelled preview", async () => {
    const discardPreview = vi.fn().mockResolvedValue({ discarded: true });
    api({ discardPreview });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={[]} />);
    await fillAndPrepare();
    fireEvent.click(await screen.findByRole("button", { name: "Cancel preview" }));
    await waitFor(() => expect(discardPreview).toHaveBeenCalledWith("preview-1"));
    expect(screen.queryByRole("region", { name: "File action preview" })).not.toBeInTheDocument();
  });

  it("reuses the same request key after a lost prepare response", async () => {
    const prepare = vi.fn()
      .mockRejectedValueOnce(new Error("response lost"))
      .mockResolvedValueOnce({ preview, transaction: record() });
    api({ prepare });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={[]} />);
    await fillAndPrepare();
    expect(await screen.findByRole("alert")).toHaveTextContent("response lost");
    fireEvent.click(screen.getByRole("button", { name: "Prepare file action" }));
    await screen.findByRole("region", { name: "File action preview" });
    expect(prepare).toHaveBeenCalledTimes(2);
    expect(prepare.mock.calls[0]![0].request_key).toBe(prepare.mock.calls[1]![0].request_key);
  });

  it("locks every mutation after an execute response and ledger read are both lost", async () => {
    const execute = vi.fn().mockRejectedValue(new Error("receipt response lost"));
    const list = vi.fn().mockRejectedValue(new Error("ledger unavailable"));
    api({ execute, list });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={[]} />);
    await fillAndPrepare();
    fireEvent.click(await screen.findByRole("button", { name: "Execute file action" }));
    expect(await screen.findByText(/outcome and durable ledger are unavailable/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Prepare file action" })).toBeDisabled();
    expect(screen.getByLabelText("Source file")).toBeDisabled();
  });

  it("keeps successful task history when another task poll fails and marks it stale", async () => {
    const list = vi.fn(async (taskId: string) => {
      if (taskId === "task-2") throw new Error("task two unavailable");
      return { transactions: [record("applied")] };
    });
    api({ list });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1", "task-2"]} />);
    expect(await screen.findByText(/postimage was verified/i)).toBeInTheDocument();
    expect(screen.getByText(/history may be stale/i)).toBeInTheDocument();
  });

  it("offers only an available explicit recovery choice and never starts it automatically", async () => {
    const uncertain = record("uncertain");
    const recoveryOptions = vi.fn().mockResolvedValue({
      mode: "apply",
      choices: {
        finish: { available: true, reason: null },
        cancel: { available: false, reason: "The exact preimage is unavailable." }
      }
    });
    const prepareRecovery = vi.fn().mockResolvedValue({
      preview: {
        preview_id: "recovery-preview-1",
        kind: "recovery",
        recovery_id: "recovery-1",
        task_id: "task-1",
        transaction_id: "transaction-1",
        mode: "apply",
        intent: "finish",
        steps: [
          { ordinal: 0, kind: "validate_recovery_state" },
          { ordinal: 1, kind: "remove_recovery_role" },
          { ordinal: 2, kind: "verify_recovery_state" }
        ],
        expires_at: "2026-09-07T15:00:00.000Z"
      },
      transaction: uncertain
    });
    const executeRecovery = vi.fn().mockResolvedValue(record("applied"));
    api({
      list: vi.fn().mockResolvedValue({ transactions: [uncertain] }),
      recoveryOptions, prepareRecovery, executeRecovery
    });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);

    expect(await screen.findByText("Cancel unavailable: The exact preimage is unavailable.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Prepare cancel recovery" })).not.toBeInTheDocument();
    const prepare = screen.getByRole("button", { name: "Prepare finish recovery" });
    expect(prepareRecovery).not.toHaveBeenCalled();
    expect(executeRecovery).not.toHaveBeenCalled();

    fireEvent.click(prepare);

    await waitFor(() => expect(prepareRecovery).toHaveBeenCalledWith(expect.objectContaining({
      conversation_id: "conversation-1",
      task_id: "task-1",
      transaction_id: "transaction-1",
      intent: "finish",
      timeout_ms: 10_000
    })));
    const region = await screen.findByRole("region", { name: "File recovery preview" });
    expect(region).toHaveTextContent("Finish recovery preview");
    expect(region).toHaveTextContent("validate recovery state");
    expect(region).toHaveTextContent("remove recovery role");
    expect(region).not.toHaveTextContent(/anchor|digest|native|[A-Z]:\\|source_to|destination_to/i);
    expect(executeRecovery).not.toHaveBeenCalled();

    const confirm = screen.getByRole("button", { name: "Confirm finish recovery" });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    await waitFor(() => expect(executeRecovery).toHaveBeenCalledWith("recovery-preview-1"));
    expect(executeRecovery).toHaveBeenCalledOnce();
  });

  it("keeps an unknown artifact locked and shows unavailable reasons without recovery buttons", async () => {
    const uncertain = record("uncertain");
    const prepareRecovery = vi.fn();
    const executeRecovery = vi.fn();
    api({
      list: vi.fn().mockResolvedValue({ transactions: [uncertain] }),
      recoveryOptions: vi.fn().mockResolvedValue({
        mode: "apply",
        choices: {
          finish: { available: false, reason: "An unknown or foreign artifact is present." },
          cancel: { available: false, reason: "An unknown or foreign artifact is present." }
        }
      }),
      prepareRecovery,
      executeRecovery
    });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);

    expect(await screen.findByText("Finish unavailable: An unknown or foreign artifact is present.")).toBeInTheDocument();
    expect(screen.getByText("Cancel unavailable: An unknown or foreign artifact is present.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Prepare .* recovery/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Prepare file action" })).toBeDisabled();
    expect(prepareRecovery).not.toHaveBeenCalled();
    expect(executeRecovery).not.toHaveBeenCalled();
  });

  it("regenerates the same recovery request key after a renderer restart", async () => {
    const uncertain = record("uncertain");
    const prepareRecovery = vi.fn().mockRejectedValue(new Error("prepare response lost"));
    api({
      list: vi.fn().mockResolvedValue({ transactions: [uncertain] }),
      recoveryOptions: vi.fn().mockResolvedValue({
        mode: "apply",
        choices: {
          finish: { available: true, reason: null },
          cancel: { available: false, reason: "The exact preimage is unavailable." }
        }
      }),
      prepareRecovery
    });
    const first = render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);
    fireEvent.click(await screen.findByRole("button", { name: "Prepare finish recovery" }));
    await waitFor(() => expect(prepareRecovery).toHaveBeenCalledTimes(1));
    const firstKey = prepareRecovery.mock.calls[0]![0].request_key;
    first.unmount();

    render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);
    fireEvent.click(await screen.findByRole("button", { name: "Prepare finish recovery" }));
    await waitFor(() => expect(prepareRecovery).toHaveBeenCalledTimes(2));
    expect(prepareRecovery.mock.calls[1]![0].request_key).toBe(firstKey);
    expect(firstKey).toMatch(/^desktop-file-recovery-[0-9a-f]{64}$/);
  });

  it("shows a cancelled undo audit without offering a failing second undo", async () => {
    const cancelledUndo = record("applied", {
      undo_available: false,
      undo_unavailable_reason: "UNDO_ATTEMPT_CANCELLED"
    });
    api({ list: vi.fn().mockResolvedValue({ transactions: [cancelledUndo] }) });
    render(<FileTransactionPanel conversationId="conversation-1" taskIds={["task-1"]} />);
    expect(await screen.findByText(
      "Undo attempt cancelled; no further undo is available for this transaction."
    )).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Prepare undo" })).not.toBeInTheDocument();
  });
});
