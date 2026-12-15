import { Buffer } from "node:buffer";
import { createHash } from "node:crypto";
import { EventEmitter } from "node:events";
import { describe, expect, it, vi } from "vitest";
import {
  NativeFileTransactionError,
  startWindowsFileTransactionHelper
} from "../../src/main/windows-file-transaction-helper";
import {
  parseFileTransactionExecutionGrant
} from "../../src/main/windows-file-transaction";
import { parseFileTransactionRequest } from "../../src/shared/file-transaction-contracts";

function grant(
  operation: "copy" | "rename" = "copy",
  sourceBytes = Buffer.from("content", "utf8"),
  rootPath = "E:\\source",
  destinationPolicy: "refuse" | "replace" = "refuse"
) {
  const destinationRef = operation === "copy"
    ? "copies/proposal-copy.txt" : "drafts/proposal-renamed.txt";
  const request = {
    schema_version: "herizon.files.transaction/v1", transaction_id: "transaction-0001",
    task_id: "task-0001", request_key: "file-change-0001", capability_id: "files.transaction",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: { reference: "authority:gateway-bearer", root_ids: ["project:source"], effect: "write_files" },
    operation,
    source: { root_id: "project:source", root_binding_digest: "1".repeat(64), document_ref: "drafts/proposal.txt", selection_id: "selection:fixture-0001", precondition: { sha256: createHash("sha256").update(sourceBytes).digest("hex"), bytes: sourceBytes.length, mtime_ns: "1788773340000000000", file_identity: "fs:1:2" } },
    destination: {
      root_id: "project:source", root_binding_digest: "1".repeat(64),
      document_ref: destinationRef, policy: destinationPolicy,
      precondition: destinationPolicy === "replace"
        ? { kind: "present", file: { sha256: "2".repeat(64), bytes: 3, mtime_ns: "1788773300000000000", file_identity: "fs:1:30" } }
        : { kind: "absent" }
    },
    edit: null, timeout_ms: 10_000
  };
  return parseFileTransactionExecutionGrant({
    schema_version: "herizon.files.execution-grant/v1",
    request,
    request_digest: parseFileTransactionRequest(request).digest,
    roots: [
      { root_id: "project:source", root_path: rootPath, root_binding_digest: "1".repeat(64), file_identity: "fs:1:1" }
    ],
    source_path: `${rootPath}\\drafts\\proposal.txt`,
    destination_path: `${rootPath}\\${destinationRef.replaceAll("/", "\\")}`,
    source_components: [
      { document_ref: "drafts", kind: "directory", file_identity: "fs:1:10" },
      { document_ref: "drafts/proposal.txt", kind: "file", file_identity: "fs:1:2" }
    ],
    destination_components: operation === "copy" ? [
      { document_ref: "copies", kind: "directory", file_identity: "fs:1:11" }
    ] : [
      { document_ref: "drafts", kind: "directory", file_identity: "fs:1:10" }
    ],
    move_mode: null,
    issued_at: "2026-09-07T14:00:00.000Z",
    expires_at: "2026-09-07T14:00:10.000Z"
  }, { nowMs: Date.parse("2026-09-07T14:00:05.000Z") });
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

describe("Windows file transaction helper protocol", () => {
  it("accepts a near-limit Windows environment block", async () => {
    const child = fakeChild();
    const rootPath = `E:\\${"r".repeat(3000)}`;
    const value = grant("copy", Buffer.from("content", "utf8"), rootPath);
    const spawn = vi.fn(() => child as never);
    const starting = startWindowsFileTransactionHelper(value, {
      spawn, readyTimeoutMs: 100, closeTimeoutMs: 100
    });
    const helperSessionId = "a".repeat(32);
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_READY " + JSON.stringify({
        schema_version: "herizon.files.helper-ready/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        operation: "copy"
      }) + "\n"
    )));
    const helper = await starting;
    const environment = (spawn.mock.calls[0]![2] as {
      env: Record<string, string>;
    }).env;
    const blockCodeUnits = Object.entries(environment).reduce(
      (total, [name, item]) => total + name.length + 1 + item.length + 1,
      1
    );
    expect(blockCodeUnits).toBeGreaterThan(25_000);
    expect(blockCodeUnits).toBeLessThanOrEqual(32_767);
    const closing = helper.close();
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_CLOSED " + JSON.stringify({
        schema_version: "herizon.files.helper-closed/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest
      }) + "\n"
    )));
    await closing;
  });

  it("rejects a query above the Windows environment-block limit before spawn", async () => {
    const rootPath = `E:\\${"r".repeat(9000)}`;
    const value = grant("copy", Buffer.from("content", "utf8"), rootPath);
    const spawn = vi.fn(() => {
      throw new Error("spawn must not run");
    });
    await expect(startWindowsFileTransactionHelper(value, { spawn })).rejects.toThrow(
      /Windows environment block/i
    );
    expect(spawn).not.toHaveBeenCalled();
  });

  it("keeps paths and private permits out of the fixed command and helper controls", async () => {
    const child = fakeChild();
    const spawn = vi.fn(() => child as never);
    const value = grant();
    const starting = startWindowsFileTransactionHelper(value, {
      spawn, readyTimeoutMs: 100, stepTimeoutMs: 100, closeTimeoutMs: 100
    });
    const helperSessionId = "4".repeat(32);
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_READY " + JSON.stringify({
        schema_version: "herizon.files.helper-ready/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        operation: "copy"
      }) + "\n"
    )));
    const helper = await starting;

    const invocation = spawn.mock.calls[0]!;
    expect(invocation[0]).toBe(
      `${process.env.SystemRoot ?? "C:\\Windows"}\\System32\\WindowsPowerShell\\v1.0\\powershell.exe`
    );
    expect(JSON.stringify(invocation[1])).not.toContain("proposal.txt");
    const options = invocation[2] as { shell: boolean; env: Record<string, string> };
    expect(options.shell).toBe(false);
    const query = JSON.parse(Buffer.from(
      options.env.HERIZON_FILE_TX_QUERY_B64, "base64"
    ).toString("utf8"));
    expect(query.source_path).toBe(value.source_path);
    expect(query.destination_path).toBe(value.destination_path);
    expect(JSON.stringify(query)).not.toContain("execution-session-secret");
    expect(JSON.stringify(query)).not.toContain("step-token-secret");

    const source = value.request.source.precondition;
    const running = helper.runStep(0, "validate_source");
    const control = JSON.parse(String(child.stdin.write.mock.calls[0]![0]));
    expect(control).toEqual({
      schema_version: "herizon.files.helper-step/v1",
      helper_session_id: helperSessionId,
      request_digest: value.request_digest,
      ordinal: 0,
      step_kind: "validate_source"
    });
    expect(JSON.stringify(control)).not.toContain("secret");
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_STEP " + JSON.stringify({
        schema_version: "herizon.files.helper-step-result/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        ordinal: 0,
        step_kind: "validate_source",
        verification: "CONFIRMED",
        evidence: { source }
      }) + "\n"
    )));
    await expect(running).resolves.toMatchObject({
      ordinal: 0, stepKind: "validate_source", evidence: { source }
    });

    for (const [ordinal, stepKind, evidence] of [
      [1, "copy_stage", { staged: { ...source, file_identity: "fs:1:20" } }],
      [2, "publish_destination", { destination: { ...source, file_identity: "fs:1:20" } }]
    ] as const) {
      const next = helper.runStep(ordinal, stepKind);
      queueMicrotask(() => child.stdout.emit("data", Buffer.from(
        "HERIZON_FILE_TX_STEP " + JSON.stringify({
          schema_version: "herizon.files.helper-step-result/v1",
          helper_session_id: helperSessionId,
          request_digest: value.request_digest,
          transaction_id: value.request.transaction_id,
          ordinal, step_kind: stepKind,
          verification: "CONFIRMED", evidence
        }) + "\n"
      )));
      await next;
    }

    const closing = helper.close();
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_CLOSED " + JSON.stringify({
        schema_version: "herizon.files.helper-closed/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest
      }) + "\n"
    )));
    await closing;
    expect(child.kill).not.toHaveBeenCalled();
  });

  it("requires replace copy staging to bind the exact source and staged content", async () => {
    const child = fakeChild();
    const value = grant("copy", Buffer.from("content", "utf8"), "E:\\source", "replace");
    const starting = startWindowsFileTransactionHelper(value, {
      spawn: vi.fn(() => child as never), readyTimeoutMs: 100, stepTimeoutMs: 100
    });
    const helperSessionId = "9".repeat(32);
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_READY " + JSON.stringify({
        schema_version: "herizon.files.helper-ready/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        operation: "copy"
      }) + "\n"
    )));
    const helper = await starting;
    const source = value.request.source.precondition;
    const staged = { ...source, file_identity: "fs:1:20" };
    const validating = helper.runStep(0, "validate_source");
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_STEP " + JSON.stringify({
        schema_version: "herizon.files.helper-step-result/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        ordinal: 0,
        step_kind: "validate_source",
        verification: "CONFIRMED",
        evidence: { source }
      }) + "\n"
    )));
    await validating;
    const running = helper.runStep(1, "copy_stage");
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_STEP " + JSON.stringify({
        schema_version: "herizon.files.helper-step-result/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        ordinal: 1,
        step_kind: "copy_stage",
        verification: "CONFIRMED",
        evidence: { source, staged }
      }) + "\n"
    )));
    await expect(running).resolves.toMatchObject({
      ordinal: 1, stepKind: "copy_stage", evidence: { source, staged }
    });
  });

  it("rejects forged helper lineage before any step can run", async () => {
    const child = fakeChild();
    const starting = startWindowsFileTransactionHelper(grant(), {
      spawn: vi.fn(() => child as never), readyTimeoutMs: 100
    });
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_READY " + JSON.stringify({
        schema_version: "herizon.files.helper-ready/v1",
        helper_session_id: "4".repeat(32),
        request_digest: "f".repeat(64),
        transaction_id: "transaction-0001",
        operation: "copy"
      }) + "\n"
    )));
    await expect(starting).rejects.toThrow(/digest/);
    expect(child.kill).toHaveBeenCalledOnce();
  });

  it("releases a ready helper through a bounded abort when execution is not claimed", async () => {
    const child = fakeChild();
    const value = grant();
    const starting = startWindowsFileTransactionHelper(value, {
      spawn: vi.fn(() => child as never), readyTimeoutMs: 100, closeTimeoutMs: 100
    });
    const helperSessionId = "5".repeat(32);
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_READY " + JSON.stringify({
        schema_version: "herizon.files.helper-ready/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        operation: "copy"
      }) + "\n"
    )));
    const helper = await starting;
    const closing = helper.close();
    expect(JSON.parse(String(child.stdin.write.mock.calls[0]![0]))).toEqual({
      schema_version: "herizon.files.helper-abort/v1",
      helper_session_id: helperSessionId,
      request_digest: value.request_digest
    });
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_CLOSED " + JSON.stringify({
        schema_version: "herizon.files.helper-closed/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest
      }) + "\n"
    )));
    await closing;
    expect(child.kill).not.toHaveBeenCalled();
  });

  it("surfaces a staging cleanup failure reported during abort finalization", async () => {
    const child = fakeChild();
    const value = grant();
    const starting = startWindowsFileTransactionHelper(value, {
      spawn: vi.fn(() => child as never), readyTimeoutMs: 100, closeTimeoutMs: 100
    });
    const helperSessionId = "9".repeat(32);
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_READY " + JSON.stringify({
        schema_version: "herizon.files.helper-ready/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        operation: "copy"
      }) + "\n"
    )));
    const helper = await starting;
    const closing = helper.close();
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_ERROR " + JSON.stringify({
        schema_version: "herizon.files.helper-error/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        error_code: "STAGING_CLEANUP_FAILED",
        may_have_mutated: true
      }) + "\n"
    )));
    await expect(closing).rejects.toMatchObject({
      name: NativeFileTransactionError.name,
      errorCode: "STAGING_CLEANUP_FAILED",
      mayHaveMutated: true
    });
    expect(child.kill).toHaveBeenCalledOnce();
  });

  it.each(["content", ""])(
    "returns exact bounded checkpoint bytes without receiving private server tokens",
    async (sourceText) => {
    const child = fakeChild();
    const value = grant("rename", Buffer.from(sourceText, "utf8"));
    const starting = startWindowsFileTransactionHelper(value, {
      spawn: vi.fn(() => child as never), readyTimeoutMs: 100,
      stepTimeoutMs: 100, closeTimeoutMs: 100
    });
    const helperSessionId = "6".repeat(32);
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_READY " + JSON.stringify({
        schema_version: "herizon.files.helper-ready/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        operation: "rename"
      }) + "\n"
    )));
    const helper = await starting;
    for (const [ordinal, stepKind, contentBase64] of [
      [0, "validate_source", undefined],
      [1, "checkpoint_source", Buffer.from(sourceText, "utf8").toString("base64")]
    ] as const) {
      const running = helper.runStep(ordinal, stepKind);
      const control = JSON.parse(String(child.stdin.write.mock.calls[ordinal]![0]));
      expect(control).not.toHaveProperty("execution_session");
      expect(control).not.toHaveProperty("step_token");
      expect(Object.keys(control).sort()).toEqual([
        "helper_session_id", "ordinal", "request_digest", "schema_version", "step_kind"
      ]);
      queueMicrotask(() => child.stdout.emit("data", Buffer.from(
        "HERIZON_FILE_TX_STEP " + JSON.stringify({
          schema_version: "herizon.files.helper-step-result/v1",
          helper_session_id: helperSessionId,
          request_digest: value.request_digest,
          transaction_id: value.request.transaction_id,
          ordinal, step_kind: stepKind, verification: "CONFIRMED",
          evidence: { source: value.request.source.precondition },
          ...(contentBase64 === undefined ? {} : { content_base64: contentBase64 })
        }) + "\n"
      )));
      const result = await running;
      if (stepKind === "checkpoint_source") {
        expect(result.contentBase64).toBe(contentBase64);
        expect(Buffer.from(result.contentBase64!, "base64").toString("utf8")).toBe(sourceText);
      }
    }
    const closing = helper.close();
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_CLOSED " + JSON.stringify({
        schema_version: "herizon.files.helper-closed/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest
      }) + "\n"
    )));
    await closing;
    }
  );

  it("rejects checkpoint content larger than 1 MiB", async () => {
    const child = fakeChild();
    const value = grant("rename");
    const starting = startWindowsFileTransactionHelper(value, {
      spawn: vi.fn(() => child as never), readyTimeoutMs: 100, stepTimeoutMs: 100
    });
    const helperSessionId = "7".repeat(32);
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_READY " + JSON.stringify({
        schema_version: "herizon.files.helper-ready/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        operation: "rename"
      }) + "\n"
    )));
    const helper = await starting;
    const validate = helper.runStep(0, "validate_source");
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_STEP " + JSON.stringify({
        schema_version: "herizon.files.helper-step-result/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        ordinal: 0, step_kind: "validate_source", verification: "CONFIRMED",
        evidence: { source: value.request.source.precondition }
      }) + "\n"
    )));
    await validate;
    const checkpoint = helper.runStep(1, "checkpoint_source");
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_STEP " + JSON.stringify({
        schema_version: "herizon.files.helper-step-result/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        ordinal: 1, step_kind: "checkpoint_source", verification: "CONFIRMED",
        evidence: { source: value.request.source.precondition },
        content_base64: Buffer.alloc(1_048_577).toString("base64")
      }) + "\n"
    )));
    await expect(checkpoint).rejects.toThrow(/1 MiB/);
    await helper.close();
  });

  it("marks the outcome uncertain when a dispatched step receives no response", async () => {
    const child = fakeChild();
    const value = grant();
    const starting = startWindowsFileTransactionHelper(value, {
      spawn: vi.fn(() => child as never), readyTimeoutMs: 100,
      stepTimeoutMs: 10, closeTimeoutMs: 100
    });
    const helperSessionId = "8".repeat(32);
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_READY " + JSON.stringify({
        schema_version: "herizon.files.helper-ready/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest,
        transaction_id: value.request.transaction_id,
        operation: "copy"
      }) + "\n"
    )));
    const helper = await starting;
    const source = value.request.source.precondition;
    for (const [ordinal, stepKind, evidence] of [
      [0, "validate_source", { source }],
      [1, "copy_stage", { staged: { ...source, file_identity: "fs:1:3" } }]
    ] as const) {
      const running = helper.runStep(ordinal, stepKind);
      queueMicrotask(() => child.stdout.emit("data", Buffer.from(
        "HERIZON_FILE_TX_STEP " + JSON.stringify({
          schema_version: "herizon.files.helper-step-result/v1",
          helper_session_id: helperSessionId,
          request_digest: value.request_digest,
          transaction_id: value.request.transaction_id,
          ordinal, step_kind: stepKind, verification: "CONFIRMED", evidence
        }) + "\n"
      )));
      await running;
    }
    const running = helper.runStep(2, "publish_destination");
    await expect(running).rejects.toMatchObject({
      name: NativeFileTransactionError.name,
      errorCode: "HELPER_STEP_UNCERTAIN",
      mayHaveMutated: true
    });
    const closing = helper.close();
    expect(JSON.parse(String(child.stdin.write.mock.calls[3]![0]))).toMatchObject({
      schema_version: "herizon.files.helper-abort/v1"
    });
    queueMicrotask(() => child.stdout.emit("data", Buffer.from(
      "HERIZON_FILE_TX_CLOSED " + JSON.stringify({
        schema_version: "herizon.files.helper-closed/v1",
        helper_session_id: helperSessionId,
        request_digest: value.request_digest
      }) + "\n"
    )));
    await closing;
  });
});
