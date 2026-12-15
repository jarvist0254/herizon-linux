import { useEffect, useRef, useState } from "react";
import type {
  FileRecoveryIntent,
  FileRecoveryOptionsResult,
  FileRecoveryPreview,
  FileTransactionEditSourceResult,
  FileTransactionOperation,
  FileTransactionPrepareInput,
  FileTransactionPreview,
  FileTransactionPublicRecord,
  FileTransactionSemanticRef
} from "../../../shared/contracts";

type RootChoice = { root_id: string; name: string };
type RecoveryOptionsView =
  | { status: "ready"; value: FileRecoveryOptionsResult }
  | { status: "unavailable"; reason: string };

const OPERATION_LABELS: Readonly<Record<FileTransactionOperation, string>> = {
  copy: "Copy",
  edit: "Edit",
  move: "Move",
  rename: "Rename"
};

const operationLabel = (operation: FileTransactionOperation) => OPERATION_LABELS[operation];
const utf8Bytes = (value: string) => new TextEncoder().encode(value).byteLength;

function validUnicode(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code >= 0xd800 && code <= 0xdbff) {
      const following = value.charCodeAt(index + 1);
      if (!(following >= 0xdc00 && following <= 0xdfff)) return false;
      index += 1;
    } else if (code >= 0xdc00 && code <= 0xdfff) return false;
  }
  return true;
}

const freshKey = (prefix: string) =>
  `${prefix}-${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`}`;

async function recoveryKey(
  conversationId: string,
  taskId: string,
  transactionId: string,
  intent: FileRecoveryIntent
): Promise<string> {
  const bytes = new TextEncoder().encode(JSON.stringify({
    conversation_id: conversationId, task_id: taskId, transaction_id: transactionId, intent
  }));
  const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
  const hex = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
  return `desktop-file-recovery-${hex}`;
}

function safeRoots(value: unknown): RootChoice[] {
  if (!value || typeof value !== "object" || !Array.isArray((value as { roots?: unknown }).roots)) return [];
  return (value as { roots: unknown[] }).roots.flatMap((entry) => {
    if (!entry || typeof entry !== "object") return [];
    const item = entry as Record<string, unknown>;
    return typeof item.root_id === "string" && typeof item.name === "string"
      ? [{ root_id: item.root_id, name: item.name }]
      : [];
  });
}

function stateMessage(record: FileTransactionPublicRecord): string {
  if (record.undo_unavailable_reason === "UNDO_ATTEMPT_CANCELLED") {
    return "Undo attempt cancelled; no further undo is available for this transaction.";
  }
  if (record.error_code === "RECOVERY_CANCELLED") {
    return "Recovery canceled the incomplete file action and verified the safe retained state.";
  }
  if (record.state === "uncertain") {
    return "File outcome uncertain — reconcile the durable record before any new file action.";
  }
  if (record.state === "undo_conflict") {
    return "Undo stopped and preserved the changed current file. No recovery action was started. Recovery proposal: copy it to a new destination you choose through a fresh preview, inspect the copy, then decide whether to prepare another undo.";
  }
  return ({
    prepared: "Prepared; execution still requires confirmation.",
    executing: "Execution started; the durable result is not settled yet.",
    applied: "File action completed and its postimage was verified.",
    failed: "File action stopped before a verified change completed.",
    cancelled: "File action was cancelled.",
    undo_prepared: "Undo prepared; restoration still requires confirmation.",
    undoing: "Undo started; the durable result is not settled yet.",
    undone: "The exact preimage was restored and verified."
  }[record.state] ?? "File action state is not checked.");
}

export default function FileTransactionPanel({
  conversationId,
  taskIds
}: {
  conversationId?: string;
  taskIds: readonly string[];
}) {
  const [roots, setRoots] = useState<RootChoice[]>([]);
  const [operation, setOperation] = useState<FileTransactionOperation>("copy");
  const [sourceRoot, setSourceRoot] = useState("");
  const [sourceRef, setSourceRef] = useState("");
  const [destinationRoot, setDestinationRoot] = useState("");
  const [destinationRef, setDestinationRef] = useState("");
  const [collisionPolicy, setCollisionPolicy] = useState<"refuse" | "replace">("refuse");
  const [loadedEdit, setLoadedEdit] = useState<FileTransactionEditSourceResult | null>(null);
  const [editNew, setEditNew] = useState("");
  const [preview, setPreview] = useState<FileTransactionPreview | FileRecoveryPreview | null>(null);
  const [records, setRecords] = useState<FileTransactionPublicRecord[]>([]);
  const [recoveryOptions, setRecoveryOptions] = useState<ReadonlyMap<string, RecoveryOptionsView>>(new Map());
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [historyStale, setHistoryStale] = useState(false);
  const [unsettled, setUnsettled] = useState<{ taskId: string; transactionId: string } | null>(null);
  const mutationInFlight = useRef(false);
  const mutationRevision = useRef(0);
  const applyRequest = useRef<{ signature: string; key: string } | null>(null);
  const undoRequests = useRef(new Map<string, string>());
  const recoveryRequests = useRef(new Map<string, string>());
  const priorTaskScope = useRef(new Set<string>());
  const priorConversationId = useRef(conversationId);

  useEffect(() => {
    const inventory = window.localIntelligence.actions?.inventory;
    if (!inventory) return;
    let current = true;
    void inventory().then((value) => {
      if (!current) return;
      const available = safeRoots(value);
      setRoots(available);
      setSourceRoot((existing) => existing || available[0]?.root_id || "");
      setDestinationRoot((existing) => existing || available[0]?.root_id || "");
    }).catch(() => { if (current) setRoots([]); });
    return () => { current = false; };
  }, []);

  useEffect(() => {
    if (priorConversationId.current === conversationId) return;
    priorConversationId.current = conversationId;
    setLoadedEdit(null);
    setEditNew("");
    applyRequest.current = null;
    recoveryRequests.current.clear();
    setRecoveryOptions(new Map());
    void window.localIntelligence.fileTransactions?.discardEditSource?.().catch(() => {});
  }, [conversationId]);

  useEffect(() => {
    const list = window.localIntelligence.fileTransactions?.list;
    const scope = new Set(taskIds);
    if (taskIds.length === 0) {
      if (priorTaskScope.current.size > 0) setRecords([]);
      setRecoveryOptions(new Map());
      priorTaskScope.current = scope;
      return;
    }
    priorTaskScope.current = scope;
    if (!list) return;
    let current = true;
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      const revision = mutationRevision.current;
      const results = await Promise.allSettled(taskIds.map(async (taskId) => ({
        taskId, result: await list(taskId)
      })));
      if (current && revision === mutationRevision.current) {
        const successfulTasks = new Set<string>();
        const incoming: FileTransactionPublicRecord[] = [];
        for (const result of results) {
          if (result.status === "fulfilled") {
            successfulTasks.add(result.value.taskId);
            incoming.push(...result.value.result.transactions);
          }
        }
        setRecords((existing) => [
          ...incoming,
          ...existing.filter((record) => scope.has(record.task_id) && !successfulTasks.has(record.task_id))
        ]);
        setHistoryStale(results.some((result) => result.status === "rejected"));
        setUnsettled((pending) => {
          if (!pending) {
            const candidate = incoming.find((record) => (
              record.state === "executing"
              || record.state === "undoing"
              || record.state === "uncertain"
            ));
            return candidate
              ? { taskId: candidate.task_id, transactionId: candidate.transaction_id }
              : null;
          }
          const record = incoming.find((item) => item.transaction_id === pending.transactionId);
          return record && !["executing", "undoing", "uncertain"].includes(record.state) ? null : pending;
        });
      }
      {
        if (current) timer = setTimeout(() => void refresh(), 2000);
      }
    };
    void refresh();
    return () => { current = false; clearTimeout(timer); };
  }, [taskIds.join("\0")]);

  useEffect(() => {
    const load = window.localIntelligence.fileTransactions?.recoveryOptions;
    const uncertain = records.filter((record) => record.state === "uncertain");
    if (!load || !conversationId || uncertain.length === 0) {
      setRecoveryOptions(new Map());
      return;
    }
    let current = true;
    void Promise.allSettled(uncertain.map(async (record) => ({
      transactionId: record.transaction_id,
      value: await load({
        conversation_id: conversationId,
        task_id: record.task_id,
        transaction_id: record.transaction_id
      })
    }))).then((results) => {
      if (!current) return;
      const next = new Map<string, RecoveryOptionsView>();
      for (let index = 0; index < results.length; index += 1) {
        const transactionId = uncertain[index]!.transaction_id;
        const result = results[index]!;
        next.set(transactionId, result.status === "fulfilled"
          ? { status: "ready", value: result.value.value }
          : {
              status: "unavailable",
              reason: "Recovery choices are unavailable until another reconciliation observation succeeds."
            });
      }
      setRecoveryOptions(next);
    });
    return () => { current = false; };
  }, [conversationId, records.map((record) => `${record.transaction_id}:${record.state}`).join("\0")]);

  const remember = (record: FileTransactionPublicRecord) => {
    mutationRevision.current += 1;
    setRecords((current) => [record, ...current.filter((item) => item.transaction_id !== record.transaction_id)]);
    setUnsettled((pending) => {
      if (["executing", "undoing", "uncertain"].includes(record.state)) {
        return { taskId: record.task_id, transactionId: record.transaction_id };
      }
      return pending?.transactionId === record.transaction_id ? null : pending;
    });
  };

  const refreshRecoveryChoices = async (record: FileTransactionPublicRecord) => {
    if (!conversationId || record.state !== "uncertain") return;
    try {
      const value = await window.localIntelligence.fileTransactions.recoveryOptions({
        conversation_id: conversationId,
        task_id: record.task_id,
        transaction_id: record.transaction_id
      });
      setRecoveryOptions((current) => new Map(current).set(
        record.transaction_id, { status: "ready", value }
      ));
    } catch {
      setRecoveryOptions((current) => new Map(current).set(record.transaction_id, {
        status: "unavailable",
        reason: "Recovery choices are unavailable until another reconciliation observation succeeds."
      }));
    }
  };

  const applyKey = () => {
    const signature = JSON.stringify(operation === "edit"
      ? {
          operation, sourceRoot, sourceRef: sourceRef.trim(),
          old: loadedEdit?.old ?? null, new: editNew
        }
      : {
          operation, sourceRoot, sourceRef: sourceRef.trim(), destinationRoot,
          destinationRef: destinationRef.trim(), collisionPolicy
        });
    if (applyRequest.current?.signature !== signature) {
      applyRequest.current = { signature, key: freshKey("desktop-file") };
    }
    return applyRequest.current.key;
  };

  const invalidateLoadedEdit = () => {
    if (loadedEdit === null) return;
    setLoadedEdit(null);
    setEditNew("");
    applyRequest.current = null;
    void window.localIntelligence.fileTransactions.discardEditSource().catch(() => {});
  };

  const loadEditSource = async () => {
    if (
      mutationInFlight.current
      || !conversationId
      || !sourceRoot
      || !sourceRef.trim()
      || preview
      || unsettled
    ) return;
    mutationInFlight.current = true; setBusy(true); setError("");
    try {
      const loaded = await window.localIntelligence.fileTransactions.loadEditSource({
        conversation_id: conversationId,
        source: { root_id: sourceRoot, document_ref: sourceRef.trim() }
      });
      setLoadedEdit(loaded);
      setEditNew(loaded.old);
      applyRequest.current = null;
    } catch (cause) {
      setLoadedEdit(null);
      setEditNew("");
      setError(cause instanceof Error ? cause.message : "The current source could not be loaded for editing.");
    } finally { mutationInFlight.current = false; setBusy(false); }
  };

  const recoverAfterExecuteError = async (
    selected: { task_id: string; transaction_id: string },
    cause: unknown
  ) => {
    setUnsettled({ taskId: selected.task_id, transactionId: selected.transaction_id });
    try {
      const result = await window.localIntelligence.fileTransactions.list(selected.task_id);
      const durable = result.transactions.find((record) => record.transaction_id === selected.transaction_id);
      if (durable) {
        remember(durable);
        if (durable.state === "uncertain") await refreshRecoveryChoices(durable);
      }
      const stillUnsettled = !durable || ["executing", "undoing", "uncertain"].includes(durable.state);
      setError(stillUnsettled
        ? "The file outcome is not settled. Do not retry this or another file action until the durable ledger resolves it."
        : cause instanceof Error ? cause.message : "The file action did not return a verified result.");
    } catch {
      setError("The file outcome and durable ledger are unavailable. Do not retry this or another file action.");
    }
  };

  const prepare = async () => {
    if (mutationInFlight.current || !conversationId || preview || unsettled) return;
    mutationInFlight.current = true; setBusy(true); setError(""); setPreview(null);
    try {
      const common = {
        request_key: applyKey(),
        objective: operation === "edit"
          ? `Edit ${sourceRef.trim()}`
          : `${operationLabel(operation)} ${sourceRef.trim()} to ${destinationRef.trim()}`,
        conversation_id: conversationId,
        source: { root_id: sourceRoot, document_ref: sourceRef.trim() },
        timeout_ms: 10_000
      };
      const proposal: FileTransactionPrepareInput = operation === "edit" ? {
          ...common,
          operation: "edit",
          destination: null,
          edit: { old: loadedEdit!.old, new: editNew }
        } : {
          ...common,
          operation,
          destination: { root_id: destinationRoot, document_ref: destinationRef.trim() },
          collision_policy: collisionPolicy
        };
      const result = await window.localIntelligence.fileTransactions.prepare(proposal);
      setPreview(result.preview); remember(result.transaction);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The file action could not be prepared.");
    } finally { mutationInFlight.current = false; setBusy(false); }
  };

  const execute = async () => {
    if (mutationInFlight.current || !preview || preview.kind !== "apply") return;
    const selected = preview; mutationInFlight.current = true; setBusy(true); setError(""); setPreview(null);
    if (selected.operation === "edit") {
      setLoadedEdit(null);
      setEditNew("");
    }
    try {
      remember(await window.localIntelligence.fileTransactions.execute(selected.preview_id));
      applyRequest.current = null;
    } catch (cause) { await recoverAfterExecuteError(selected, cause); }
    finally { mutationInFlight.current = false; setBusy(false); }
  };

  const prepareUndo = async (record: FileTransactionPublicRecord) => {
    if (mutationInFlight.current || !conversationId || preview || unsettled) return;
    mutationInFlight.current = true; setBusy(true); setError(""); setPreview(null);
    try {
      const result = await window.localIntelligence.fileTransactions.prepareUndo({
        request_key: undoRequests.current.get(record.transaction_id) ?? (() => {
          const key = freshKey("desktop-file-undo"); undoRequests.current.set(record.transaction_id, key); return key;
        })(), conversation_id: conversationId,
        task_id: record.task_id, transaction_id: record.transaction_id, timeout_ms: 10_000
      });
      setPreview(result.preview); remember(result.transaction);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Undo could not be prepared."); }
    finally { mutationInFlight.current = false; setBusy(false); }
  };

  const prepareRecovery = async (
    record: FileTransactionPublicRecord,
    intent: FileRecoveryIntent
  ) => {
    if (mutationInFlight.current || !conversationId || preview || record.state !== "uncertain") return;
    mutationInFlight.current = true; setBusy(true); setError(""); setPreview(null);
    const keyId = `${record.transaction_id}:${intent}`;
    try {
      let requestKey = recoveryRequests.current.get(keyId);
      if (!requestKey) {
        requestKey = await recoveryKey(
          conversationId, record.task_id, record.transaction_id, intent
        );
        recoveryRequests.current.set(keyId, requestKey);
      }
      const result = await window.localIntelligence.fileTransactions.prepareRecovery({
        request_key: requestKey,
        conversation_id: conversationId,
        task_id: record.task_id,
        transaction_id: record.transaction_id,
        intent,
        timeout_ms: 10_000
      });
      setPreview(result.preview);
      remember(result.transaction);
      if (result.transaction.state === "uncertain" && result.preview === null) {
        await refreshRecoveryChoices(result.transaction);
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Recovery could not be prepared.");
    } finally { mutationInFlight.current = false; setBusy(false); }
  };

  const reconcile = async (record: FileTransactionPublicRecord) => {
    if (
      mutationInFlight.current
      || !conversationId
      || preview
      || record.state !== "uncertain"
    ) return;
    mutationInFlight.current = true; setBusy(true); setError("");
    try {
      const result = await window.localIntelligence.fileTransactions.reconcile({
        conversation_id: conversationId,
        task_id: record.task_id,
        transaction_id: record.transaction_id
      });
      remember(result.transaction);
      if (!result.settled) {
        await refreshRecoveryChoices(result.transaction);
        setError("Reconciliation was inconclusive. No mutation was attempted; file mutation controls remain locked until a later observation proves the durable outcome.");
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Reconciliation did not return a verified durable result.");
    } finally { mutationInFlight.current = false; setBusy(false); }
  };

  const executeUndo = async () => {
    if (mutationInFlight.current || !preview || preview.kind !== "undo") return;
    const selected = preview; mutationInFlight.current = true; setBusy(true); setError(""); setPreview(null);
    try {
      remember(await window.localIntelligence.fileTransactions.executeUndo(selected.preview_id));
      undoRequests.current.delete(selected.transaction_id);
    } catch (cause) { await recoverAfterExecuteError(selected, cause); }
    finally { mutationInFlight.current = false; setBusy(false); }
  };

  const executeRecovery = async () => {
    if (mutationInFlight.current || !preview || preview.kind !== "recovery") return;
    const selected = preview;
    mutationInFlight.current = true; setBusy(true); setError(""); setPreview(null);
    try {
      const durable = await window.localIntelligence.fileTransactions.executeRecovery(selected.preview_id);
      remember(durable);
      recoveryRequests.current.delete(`${selected.transaction_id}:${selected.intent}`);
      if (durable.state === "uncertain") await refreshRecoveryChoices(durable);
    } catch (cause) {
      await recoverAfterExecuteError(selected, cause);
    } finally { mutationInFlight.current = false; setBusy(false); }
  };

  const cancelPreview = async () => {
    if (mutationInFlight.current || !preview) return;
    const selected = preview; mutationInFlight.current = true; setBusy(true); setError("");
    try {
      await window.localIntelligence.fileTransactions.discardPreview(selected.preview_id);
      setPreview(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The preview could not be cancelled safely.");
    } finally { mutationInFlight.current = false; setBusy(false); }
  };

  const source: FileTransactionSemanticRef = { root_id: sourceRoot, document_ref: sourceRef.trim() };
  const destination: FileTransactionSemanticRef = { root_id: destinationRoot, document_ref: destinationRef.trim() };
  const formLocked = busy || preview !== null || unsettled !== null;
  const loadedEditIsCurrent = loadedEdit !== null
    && loadedEdit.source.root_id === source.root_id
    && loadedEdit.source.document_ref === source.document_ref;
  const validEditNew = validUnicode(editNew) && utf8Bytes(editNew) <= 1_000_000;
  const canPrepare = Boolean(
    conversationId
    && source.root_id
    && source.document_ref
    && !formLocked
    && (operation === "edit"
      ? loadedEditIsCurrent && validEditNew && loadedEdit.old !== editNew
      : destination.root_id && destination.document_ref)
  );
  const rootName = (rootId: string) => roots.find((root) => root.root_id === rootId)?.name ?? rootId;

  return <section className="file-transaction-panel" aria-label="Recoverable file actions">
    <header><div><h3>Recoverable file actions</h3><p>Prepare a scoped action, inspect every step, then confirm it separately.</p></div></header>
    {!window.localIntelligence.fileTransactions ? <p className="file-collision-policy">File actions are unavailable in this desktop build.</p> : <>
      <div className="file-transaction-fields">
        <label>Action<select aria-label="File action" disabled={formLocked} value={operation} onChange={(event) => {
          invalidateLoadedEdit(); setOperation(event.target.value as FileTransactionOperation);
        }}><option value="copy">Copy</option><option value="edit">Edit</option><option value="move">Move</option><option value="rename">Rename</option></select></label>
        <label>Source root<select aria-label="Source root" disabled={formLocked} value={sourceRoot} onChange={(event) => {
          invalidateLoadedEdit(); setSourceRoot(event.target.value);
        }}><option value="">Choose a registered root</option>{roots.map((root) => <option key={root.root_id} value={root.root_id}>{root.name}</option>)}</select></label>
        <label>Source file<input aria-label="Source file" disabled={formLocked} value={sourceRef} onChange={(event) => {
          invalidateLoadedEdit(); setSourceRef(event.target.value);
        }} placeholder="folder/document.txt" /></label>
        {operation !== "edit" && <>
          <label>Destination root<select aria-label="Destination root" disabled={formLocked} value={destinationRoot} onChange={(event) => setDestinationRoot(event.target.value)}><option value="">Choose a registered root</option>{roots.map((root) => <option key={root.root_id} value={root.root_id}>{root.name}</option>)}</select></label>
          <label>Destination file<input aria-label="Destination file" disabled={formLocked} value={destinationRef} onChange={(event) => setDestinationRef(event.target.value)} placeholder="archive/document.txt" /></label>
          <label>Collision policy<select aria-label="Collision policy" disabled={formLocked} value={collisionPolicy} onChange={(event) => {
            setCollisionPolicy(event.target.value as "refuse" | "replace");
            applyRequest.current = null;
          }}><option value="refuse">Refuse if destination exists</option><option value="replace">Replace existing destination</option></select></label>
        </>}
      </div>
      {operation === "edit" ? <>
        <p className="file-collision-policy">Edit target: the selected source file. No destination is used.</p>
        <button type="button" disabled={formLocked || !conversationId || !source.root_id || !source.document_ref} onClick={() => void loadEditSource()}>{busy ? "Loading…" : "Load current source"}</button>
        {loadedEditIsCurrent && preview === null && <div className="file-transaction-fields">
          <label>Current source text<textarea aria-label="Current source text" readOnly disabled={formLocked} value={loadedEdit.old} /></label>
          <label>New source text<textarea aria-label="New source text" disabled={formLocked} maxLength={1_000_000} value={editNew} onChange={(event) => {
            const value = event.target.value;
            if (validUnicode(value) && utf8Bytes(value) <= 1_000_000) setEditNew(value);
          }} /></label>
          <p className="file-collision-policy">Current: {loadedEdit.utf8_bytes} UTF-8 bytes. New: {utf8Bytes(editNew)} of 1,000,000 UTF-8 bytes.</p>
        </div>}
      </> : collisionPolicy === "replace"
        ? <p className="file-collision-policy">Replace is explicit. The existing destination is retained as private undo material until the action and any undo complete.</p>
        : <p className="file-collision-policy">Collision policy: refuse if the destination already exists.</p>}
      {!conversationId && <p className="file-collision-policy">Open or start a conversation before preparing a file action.</p>}
      {unsettled && <p role="alert" className="goal-error">A file action is unsettled. File mutation controls stay locked until its durable state resolves.</p>}
      <button type="button" disabled={!canPrepare} onClick={() => void prepare()}>{busy ? "Working…" : "Prepare file action"}</button>
      {preview?.kind === "recovery" && <div className="file-transaction-preview" role="region" aria-label="File recovery preview">
        <strong>{preview.intent === "finish" ? "Finish recovery preview" : "Cancel recovery preview"}</strong>
        <ol>{preview.steps.map((step) => <li key={step.ordinal}>{step.kind.replace(/_/g, " ")}</li>)}</ol>
        <button type="button" disabled={busy} onClick={() => void executeRecovery()}>
          {preview.intent === "finish" ? "Confirm finish recovery" : "Confirm cancel recovery"}
        </button>
        <button type="button" disabled={busy} onClick={() => void cancelPreview()}>Cancel preview</button>
      </div>}
      {preview && preview.kind !== "recovery" && <div className="file-transaction-preview" role="region" aria-label="File action preview">
        <strong>{preview.kind === "undo" ? "Undo preview" : `${operationLabel(preview.operation)} preview`}</strong>
        <p>{rootName(preview.source.root_id)} ({preview.source.root_id}): {preview.source.document_ref}</p>
        {preview.destination !== null && <p>{rootName(preview.destination.root_id)} ({preview.destination.root_id}): {preview.destination.document_ref}</p>}
        {preview.collision_policy === "replace" && <p className="file-collision-policy">{preview.kind === "apply"
          ? "This action replaces the existing destination. Its preimage is retained as private undo material."
          : "The replaced destination preimage is retained as private undo material for this undo."}</p>}
        {preview.operation === "edit" && <>
          <p>Old: {preview.edit.old_utf8_bytes} UTF-8 bytes; SHA-256 {preview.edit.old_sha256}</p>
          <p>New: {preview.edit.new_utf8_bytes} UTF-8 bytes; SHA-256 {preview.edit.new_sha256}</p>
        </>}
        <ol>{preview.steps.map((step) => <li key={step.ordinal}>{step.kind.replace(/_/g, " ")}</li>)}</ol>
        <button type="button" disabled={busy} onClick={() => void (preview.kind === "undo" ? executeUndo() : execute())}>{preview.kind === "undo" ? "Confirm undo" : "Execute file action"}</button>
        <button type="button" disabled={busy} onClick={() => void cancelPreview()}>Cancel preview</button>
      </div>}
      {error && <p role="alert" className="goal-error">{error}</p>}
      {historyStale && <p role="status" className="timeline-status">File action history may be stale; some durable records could not be refreshed.</p>}
      {records.length > 0 && <div className="file-transaction-records" aria-label="File transaction history">{records.map((record) => <article key={record.transaction_id} data-file-state={record.state}>
        <strong>{operationLabel(record.operation)}: {record.source.document_ref}{record.destination === null ? "" : ` → ${record.destination.document_ref}`}</strong>
        <span>{stateMessage(record)}</span>
        {record.undo_available && <button type="button" disabled={formLocked} onClick={() => void prepareUndo(record)}>Prepare undo</button>}
        {record.state === "uncertain" && <>
          <button type="button" disabled={busy || preview !== null || !conversationId} onClick={() => void reconcile(record)}>Reconcile</button>
          {recoveryOptions.get(record.transaction_id)?.status === "unavailable" && <span>
            {(recoveryOptions.get(record.transaction_id) as Extract<RecoveryOptionsView, { status: "unavailable" }>).reason}
          </span>}
          {recoveryOptions.get(record.transaction_id)?.status === "ready" && (["finish", "cancel"] as const).map((intent) => {
            const choice = (recoveryOptions.get(record.transaction_id) as Extract<RecoveryOptionsView, { status: "ready" }>).value.choices[intent];
            const label = intent === "finish" ? "Finish" : "Cancel";
            return choice.available
              ? <button key={intent} type="button" disabled={busy || preview !== null || !conversationId} onClick={() => void prepareRecovery(record, intent)}>Prepare {intent} recovery</button>
              : <span key={intent}>{label} unavailable: {choice.reason}</span>;
          })}
        </>}
      </article>)}</div>}
    </>}
  </section>;
}
