import { Buffer } from "node:buffer";
import { EventEmitter } from "node:events";
import { describe, expect, it, vi } from "vitest";
import {
  startWindowsFileUndoHelper
} from "../../src/main/windows-file-undo-helper";
import type { FileUndoExecutionGrant } from "../../src/main/windows-file-undo";

function grant(): FileUndoExecutionGrant {
  const source = {
    sha256: "a".repeat(64), bytes: 7, mtime_ns: "1788773340000000000",
    file_identity: "fs:1:2"
  };
  const destination = {
    sha256: "a".repeat(64), bytes: 7, mtime_ns: "1788773340000000001",
    file_identity: "fs:2:20"
  };
  return {
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo: {
      schema_version: "herizon.files.undo/v1", undo_id: "undo-0001",
      transaction_id: "transaction-0001", task_id: "task-0001",
      request_key: "undo-file-change-0001",
      requester: { kind: "operator_ui", id: "desktop-main" },
      authority: {
        reference: "authority:gateway-bearer",
        root_ids: ["project:source", "project:destination"], effect: "write_files"
      },
      timeout_ms: 10_000
    },
    undo_digest: "b".repeat(64),
    request: {
      schema_version: "herizon.files.transaction/v1", transaction_id: "transaction-0001",
      task_id: "task-0001", request_key: "file-change-0001", capability_id: "files.transaction",
      requester: { kind: "operator_ui", id: "desktop-main" },
      authority: {
        reference: "authority:gateway-bearer",
        root_ids: ["project:source", "project:destination"], effect: "write_files"
      },
      operation: "copy",
      source: {
        root_id: "project:source", root_binding_digest: "1".repeat(64),
        document_ref: "drafts/proposal.txt", selection_id: "selection:fixture-0001",
        precondition: source
      },
      destination: {
        root_id: "project:destination", root_binding_digest: "2".repeat(64),
        document_ref: "archive/proposal-copy.txt", policy: "refuse",
        precondition: { kind: "absent" }
      },
      edit: null, timeout_ms: 10_000
    },
    request_digest: "c".repeat(64),
    applied_receipt: {
      schema_version: "herizon.files.receipt/v1", transaction_id: "transaction-0001",
      task_id: "task-0001", request_digest: "c".repeat(64), capability_id: "files.transaction",
      effect_state: "applied", operation: "copy", source_postcondition: source,
      destination_postcondition: destination, verification: "PASS", error_code: null
    },
    roots: [
      { root_id: "project:source", root_path: "E:\\source", root_binding_digest: "1".repeat(64), file_identity: "fs:1:1" },
      { root_id: "project:destination", root_path: "F:\\destination", root_binding_digest: "2".repeat(64), file_identity: "fs:2:1" }
    ],
    source_path: "E:\\source\\drafts\\proposal.txt",
    destination_path: "F:\\destination\\archive\\proposal-copy.txt",
    source_parent_components: [
      { document_ref: "drafts", kind: "directory", file_identity: "fs:1:10" }
    ],
    destination_parent_components: [
      { document_ref: "archive", kind: "directory", file_identity: "fs:2:10" }
    ],
    move_mode: null,
    issued_at: "2026-09-07T14:00:00.000Z",
    expires_at: "2026-09-07T14:00:10.000Z"
  };
}

function moveGrant(): FileUndoExecutionGrant {
  const value = grant();
  return {
    ...value,
    move_mode: "saga",
    request: { ...value.request, operation: "move" },
    applied_receipt: {
      ...value.applied_receipt, operation: "move", source_postcondition: null
    }
  };
}

function fakeChild() {
  const child = new EventEmitter() as EventEmitter & {
    stdout: EventEmitter;
    stderr: EventEmitter;
    stdin: { write: ReturnType<typeof vi.fn>; end: ReturnType<typeof vi.fn> };
    kill: ReturnType<typeof vi.fn>;
  };
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.stdin = { write: vi.fn(), end: vi.fn() };
  child.kill = vi.fn();
  return child;
}

describe("Windows native file undo helper protocol", () => {
  it("uses the four native move steps without exposing private permit tokens", async () => {
    const value = moveGrant();
    const child = fakeChild();
    const starting = startWindowsFileUndoHelper(value, {
      spawn: vi.fn(() => child as never), readyTimeoutMs: 100,
      stepTimeoutMs: 100, closeTimeoutMs: 100
    });
    const sessionId = "a".repeat(32);
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_UNDO_READY " + JSON.stringify({
        schema_version: "herizon.files.undo-helper-ready/v1",
        helper_session_id: sessionId, undo_digest: value.undo_digest,
        transaction_id: value.request.transaction_id, operation: "move"
      }) + "\n"
    )));
    const helper = await starting;
    const destination = value.applied_receipt.destination_postcondition!;
    const restored = {
      ...value.request.source.precondition,
      mtime_ns: "1788773340000000042", file_identity: "fs:1:42"
    };
    const staged = { ...restored, file_identity: "fs:1:40" };
    const steps = [
      ["validate_owned_postimage", { source: null, destination }],
      ["stage_source_restore", { source: null, destination, staged }],
      ["publish_source_restore", { source: restored, destination }],
      ["remove_owned_destination", { source: restored, destination: null }]
    ] as const;
    for (let ordinal = 0; ordinal < steps.length; ordinal += 1) {
      const [stepKind, evidence] = steps[ordinal];
      const running = helper.runStep(ordinal, stepKind);
      const control = JSON.parse(String(child.stdin.write.mock.calls[ordinal]![0]));
      expect(control.step_kind).toBe(stepKind);
      expect(JSON.stringify(control)).not.toContain("token");
      queueMicrotask(() => child.stdout.emit("data", Buffer.from(
        "HERIZON_FILE_UNDO_STEP " + JSON.stringify({
          schema_version: "herizon.files.undo-helper-step-result/v1",
          helper_session_id: sessionId, undo_digest: value.undo_digest,
          transaction_id: value.request.transaction_id, ordinal, step_kind: stepKind,
          verification: "CONFIRMED", evidence
        }) + "\n"
      )));
      await running;
    }
    const closing = helper.close();
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_UNDO_CLOSED " + JSON.stringify({
        schema_version: "herizon.files.undo-helper-closed/v1",
        helper_session_id: sessionId, undo_digest: value.undo_digest
      }) + "\n"
    )));
    await closing;
  });
  it("keeps native paths in a bounded query and private permits out of arguments and controls", async () => {
    const value = grant();
    const child = fakeChild();
    const spawn = vi.fn(() => child as never);
    const starting = startWindowsFileUndoHelper(value, {
      spawn, readyTimeoutMs: 100, stepTimeoutMs: 100, closeTimeoutMs: 100
    });
    const sessionId = "4".repeat(32);
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_UNDO_READY " + JSON.stringify({
        schema_version: "herizon.files.undo-helper-ready/v1",
        helper_session_id: sessionId,
        undo_digest: value.undo_digest,
        transaction_id: value.request.transaction_id,
        operation: "copy"
      }) + "\n"
    )));
    const helper = await starting;

    const invocation = spawn.mock.calls[0]!;
    expect(JSON.stringify(invocation[1])).not.toContain("proposal.txt");
    const options = invocation[2] as { shell: boolean; env: Record<string, string> };
    expect(options.shell).toBe(false);
    const query = JSON.parse(Buffer.from(
      options.env.HERIZON_FILE_UNDO_QUERY_B64, "base64"
    ).toString("utf8"));
    expect(query.source_path).toBe(value.source_path);
    expect(query.destination_path).toBe(value.destination_path);

    const running = helper.runStep(0, "validate_owned_postimage");
    const control = JSON.parse(String(child.stdin.write.mock.calls[0]![0]));
    expect(control).toEqual({
      schema_version: "herizon.files.undo-helper-step/v1",
      helper_session_id: sessionId,
      undo_digest: value.undo_digest,
      ordinal: 0,
      step_kind: "validate_owned_postimage"
    });
    expect(JSON.stringify(control)).not.toContain("token");
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_UNDO_STEP " + JSON.stringify({
        schema_version: "herizon.files.undo-helper-step-result/v1",
        helper_session_id: sessionId,
        undo_digest: value.undo_digest,
        transaction_id: value.request.transaction_id,
        ordinal: 0,
        step_kind: "validate_owned_postimage",
        verification: "CONFIRMED",
        evidence: {
          source: value.applied_receipt.source_postcondition,
          destination: value.applied_receipt.destination_postcondition
        }
      }) + "\n"
    )));
    await running;

    const mutation = helper.runStep(1, "remove_destination");
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_UNDO_STEP " + JSON.stringify({
        schema_version: "herizon.files.undo-helper-step-result/v1",
        helper_session_id: sessionId,
        undo_digest: value.undo_digest,
        transaction_id: value.request.transaction_id,
        ordinal: 1,
        step_kind: "remove_destination",
        verification: "CONFIRMED",
        evidence: { source: value.request.source.precondition, destination: null }
      }) + "\n"
    )));
    await mutation;

    const closing = helper.close();
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_UNDO_CLOSED " + JSON.stringify({
        schema_version: "herizon.files.undo-helper-closed/v1",
        helper_session_id: sessionId,
        undo_digest: value.undo_digest
      }) + "\n"
    )));
    await closing;
    expect(child.kill).not.toHaveBeenCalled();
  });

  it("rejects forged readiness lineage before a step can run", async () => {
    const value = grant();
    const child = fakeChild();
    const starting = startWindowsFileUndoHelper(value, {
      spawn: vi.fn(() => child as never), readyTimeoutMs: 100
    });
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_UNDO_READY " + JSON.stringify({
        schema_version: "herizon.files.undo-helper-ready/v1",
        helper_session_id: "5".repeat(32),
        undo_digest: "f".repeat(64),
        transaction_id: value.request.transaction_id,
        operation: "copy"
      }) + "\n"
    )));

    await expect(starting).rejects.toThrow(/lineage/i);
    expect(child.kill).toHaveBeenCalledOnce();
  });

  it("marks a timed-out mutation as uncertain after its control was dispatched", async () => {
    const value = grant();
    const child = fakeChild();
    const starting = startWindowsFileUndoHelper(value, {
      spawn: vi.fn(() => child as never), readyTimeoutMs: 100,
      stepTimeoutMs: 10, closeTimeoutMs: 100
    });
    const sessionId = "6".repeat(32);
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_UNDO_READY " + JSON.stringify({
        schema_version: "herizon.files.undo-helper-ready/v1",
        helper_session_id: sessionId,
        undo_digest: value.undo_digest,
        transaction_id: value.request.transaction_id,
        operation: "copy"
      }) + "\n"
    )));
    const helper = await starting;
    const validation = helper.runStep(0, "validate_owned_postimage");
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_UNDO_STEP " + JSON.stringify({
        schema_version: "herizon.files.undo-helper-step-result/v1",
        helper_session_id: sessionId,
        undo_digest: value.undo_digest,
        transaction_id: value.request.transaction_id,
        ordinal: 0,
        step_kind: "validate_owned_postimage",
        verification: "CONFIRMED",
        evidence: {
          source: value.applied_receipt.source_postcondition,
          destination: value.applied_receipt.destination_postcondition
        }
      }) + "\n"
    )));
    await validation;

    await expect(helper.runStep(1, "remove_destination")).rejects.toMatchObject({
      mayHaveMutated: true,
      errorCode: "NATIVE_UNDO_STEP_UNCERTAIN"
    });
    const closing = helper.close();
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_UNDO_CLOSED " + JSON.stringify({
        schema_version: "herizon.files.undo-helper-closed/v1",
        helper_session_id: sessionId,
        undo_digest: value.undo_digest
      }) + "\n"
    )));
    await closing;
  });

  it("preserves deterministic environment validation errors before spawn", async () => {
    const value = grant() as FileUndoExecutionGrant & { source_path: string };
    value.source_path = `E:\\source\\${"a".repeat(19_900)}`;
    const spawn = vi.fn();
    await expect(startWindowsFileUndoHelper(value, { spawn: spawn as never }))
      .rejects.toThrow(/query/i);
    expect(spawn).not.toHaveBeenCalled();
  });
});
