import { createHash } from "node:crypto";
import {
  chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync,
  readdirSync, renameSync, rmSync, statSync, symlinkSync, unlinkSync, writeFileSync
} from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";
import {
  executeWindowsFileUndo,
  type FileUndoStepReceipt
} from "../../src/main/windows-file-undo-executor";
import { startWindowsFileUndoHelper } from "../../src/main/windows-file-undo-helper";
import { parseFileUndoExecutionGrant } from "../../src/main/windows-file-undo";
import {
  parseFileTransactionRequest,
  parseFileUndoRequest
} from "../../src/shared/file-transaction-contracts";

const suite = process.platform === "win32" ? describe : describe.skip;
const cTempBase = path.join(process.env.USERPROFILE ?? "C:\\Users\\Default", "AppData", "Local", "Temp");
const eTempBase = "E:\\tmp";

function fact(filePath: string) {
  const value = lstatSync(filePath, { bigint: true });
  return {
    sha256: createHash("sha256").update(readFileSync(filePath)).digest("hex"),
    bytes: Number(value.size),
    mtime_ns: value.mtimeNs.toString(10),
    file_identity: `fs:${value.dev.toString(16)}:${value.ino.toString(16)}`
  };
}

function identity(filePath: string) {
  const value = statSync(filePath, { bigint: true });
  return `fs:${value.dev.toString(16)}:${value.ino.toString(16)}`;
}

function bindingDigest(rootId: string, rootPath: string, fileIdentity: string) {
  return createHash("sha256").update(JSON.stringify({
    file_identity: fileIdentity,
    native_path: rootPath.toLowerCase(),
    root_id: rootId
  }), "utf8").digest("hex");
}

function nativeGrant(root: string, operation: "copy" | "rename") {
  const rootId = "project:native";
  const sourceRef = "drafts/proposal.txt";
  const destinationRef = operation === "copy"
    ? "copies/proposal-copy.txt"
    : "drafts/proposal-renamed.txt";
  const sourcePath = path.join(root, ...sourceRef.split("/"));
  const destinationPath = path.join(root, ...destinationRef.split("/"));
  const original = operation === "copy" ? fact(sourcePath) : fact(destinationPath);
  const rootIdentity = identity(root);
  const binding = bindingDigest(rootId, root, rootIdentity);
  const request = {
    schema_version: "herizon.files.transaction/v1",
    transaction_id: `transaction-native-undo-${operation}`,
    task_id: `task-native-undo-${operation}`,
    request_key: `native-undo-source-${operation}`,
    capability_id: "files.transaction",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer", root_ids: [rootId], effect: "write_files"
    },
    operation,
    source: {
      root_id: rootId, root_binding_digest: binding, document_ref: sourceRef,
      selection_id: `selection:native-undo-${operation}`, precondition: original
    },
    destination: {
      root_id: rootId, root_binding_digest: binding, document_ref: destinationRef,
      policy: "refuse", precondition: { kind: "absent" }
    },
    edit: null,
    timeout_ms: 30_000
  };
  const undo = {
    schema_version: "herizon.files.undo/v1",
    undo_id: `undo-native-${operation}`,
    transaction_id: request.transaction_id,
    task_id: request.task_id,
    request_key: `native-undo-request-${operation}`,
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer", root_ids: [rootId], effect: "write_files"
    },
    timeout_ms: 30_000
  };
  const parsedRequest = parseFileTransactionRequest(request);
  const parsedUndo = parseFileUndoRequest(undo);
  const now = Date.now();
  return parseFileUndoExecutionGrant({
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo,
    undo_digest: parsedUndo.digest,
    request,
    request_digest: parsedRequest.digest,
    applied_receipt: {
      schema_version: "herizon.files.receipt/v1",
      transaction_id: request.transaction_id,
      task_id: request.task_id,
      request_digest: parsedRequest.digest,
      capability_id: "files.transaction",
      effect_state: "applied",
      operation,
      source_postcondition: operation === "copy" ? original : null,
      destination_postcondition: fact(destinationPath),
      verification: "PASS",
      error_code: null
    },
    roots: [{
      root_id: rootId, root_path: root, root_binding_digest: binding,
      file_identity: rootIdentity
    }],
    source_path: sourcePath,
    destination_path: destinationPath,
    source_parent_components: [{
      document_ref: "drafts", kind: "directory", file_identity: identity(path.join(root, "drafts"))
    }],
    destination_parent_components: [{
      document_ref: destinationRef.split("/")[0], kind: "directory",
      file_identity: identity(path.dirname(destinationPath))
    }],
    move_mode: null,
    issued_at: new Date(now - 250).toISOString(),
    expires_at: new Date(now + 29_750).toISOString()
  }, { nowMs: now });
}

function nativeEditGrant(
  root: string,
  original: ReturnType<typeof fact>,
  oldText: string,
  newText: string
) {
  const rootId = "project:native";
  const sourceRef = "drafts/proposal.txt";
  const sourcePath = path.join(root, ...sourceRef.split("/"));
  const rootIdentity = identity(root);
  const binding = bindingDigest(rootId, root, rootIdentity);
  const request = {
    schema_version: "herizon.files.transaction/v1",
    transaction_id: "transaction-native-undo-edit",
    task_id: "task-native-undo-edit",
    request_key: "native-undo-source-edit",
    capability_id: "files.transaction",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer", root_ids: [rootId], effect: "write_files"
    },
    operation: "edit",
    source: {
      root_id: rootId, root_binding_digest: binding, document_ref: sourceRef,
      selection_id: "selection:native-undo-edit", precondition: original
    },
    destination: null,
    edit: { encoding: "utf-8", old: oldText, new: newText },
    timeout_ms: 30_000
  };
  const undo = {
    schema_version: "herizon.files.undo/v1",
    undo_id: "undo-native-edit",
    transaction_id: request.transaction_id,
    task_id: request.task_id,
    request_key: "native-undo-request-edit",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer", root_ids: [rootId], effect: "write_files"
    },
    timeout_ms: 30_000
  };
  const parsedRequest = parseFileTransactionRequest(request);
  const parsedUndo = parseFileUndoRequest(undo);
  const now = Date.now();
  return parseFileUndoExecutionGrant({
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo,
    undo_digest: parsedUndo.digest,
    request,
    request_digest: parsedRequest.digest,
    applied_receipt: {
      schema_version: "herizon.files.receipt/v1",
      transaction_id: request.transaction_id,
      task_id: request.task_id,
      request_digest: parsedRequest.digest,
      capability_id: "files.transaction",
      effect_state: "applied",
      operation: "edit",
      source_postcondition: fact(sourcePath),
      destination_postcondition: null,
      verification: "PASS",
      error_code: null
    },
    roots: [{
      root_id: rootId, root_path: root, root_binding_digest: binding,
      file_identity: rootIdentity
    }],
    source_path: sourcePath,
    destination_path: null,
    source_parent_components: [{
      document_ref: "drafts", kind: "directory",
      file_identity: identity(path.join(root, "drafts"))
    }],
    destination_parent_components: [],
    move_mode: null,
    issued_at: new Date(now - 250).toISOString(),
    expires_at: new Date(now + 29_750).toISOString()
  }, { nowMs: now });
}

function nativeMoveGrant(sourceRoot: string, destinationRoot: string, original: ReturnType<typeof fact>) {
  const sourceId = "project:move-undo-source";
  const destinationId = "project:move-undo-destination";
  const sourcePath = path.join(sourceRoot, "proposal.txt");
  const destinationPath = path.join(destinationRoot, "moved.txt");
  const sourceRootIdentity = identity(sourceRoot);
  const destinationRootIdentity = identity(destinationRoot);
  const sourceBinding = bindingDigest(sourceId, sourceRoot, sourceRootIdentity);
  const destinationBinding = bindingDigest(destinationId, destinationRoot, destinationRootIdentity);
  const request = {
    schema_version: "herizon.files.transaction/v1",
    transaction_id: "transaction-native-undo-move",
    task_id: "task-native-undo-move",
    request_key: "native-undo-source-move",
    capability_id: "files.transaction",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer",
      root_ids: [sourceId, destinationId], effect: "write_files"
    },
    operation: "move",
    source: {
      root_id: sourceId, root_binding_digest: sourceBinding,
      document_ref: "proposal.txt", selection_id: "selection:native-undo-move",
      precondition: original
    },
    destination: {
      root_id: destinationId, root_binding_digest: destinationBinding,
      document_ref: "moved.txt", policy: "refuse", precondition: { kind: "absent" }
    },
    edit: null,
    timeout_ms: 30_000
  };
  const undo = {
    schema_version: "herizon.files.undo/v1",
    undo_id: "undo-native-move",
    transaction_id: request.transaction_id,
    task_id: request.task_id,
    request_key: "native-undo-request-move",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer",
      root_ids: [sourceId, destinationId], effect: "write_files"
    },
    timeout_ms: 30_000
  };
  const parsedRequest = parseFileTransactionRequest(request);
  const parsedUndo = parseFileUndoRequest(undo);
  const now = Date.now();
  return parseFileUndoExecutionGrant({
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo, undo_digest: parsedUndo.digest,
    request, request_digest: parsedRequest.digest,
    applied_receipt: {
      schema_version: "herizon.files.receipt/v1",
      transaction_id: request.transaction_id, task_id: request.task_id,
      request_digest: parsedRequest.digest, capability_id: "files.transaction",
      effect_state: "applied", operation: "move", source_postcondition: null,
      destination_postcondition: fact(destinationPath), verification: "PASS", error_code: null
    },
    roots: [
      { root_id: sourceId, root_path: sourceRoot, root_binding_digest: sourceBinding, file_identity: sourceRootIdentity },
      { root_id: destinationId, root_path: destinationRoot, root_binding_digest: destinationBinding, file_identity: destinationRootIdentity }
    ],
    source_path: sourcePath,
    destination_path: destinationPath,
    source_parent_components: [],
    destination_parent_components: [],
    move_mode: sourceRootIdentity.split(":")[1] === destinationRootIdentity.split(":")[1]
      ? "atomic" : "saga",
    issued_at: new Date(now - 250).toISOString(),
    expires_at: new Date(now + 29_750).toISOString()
  }, { nowMs: now });
}

function dependencies(recorded: FileUndoStepReceipt[]) {
  return {
    claimExecution: async () => ({
      state: "undoing", execution_claimed: true, execution_session: "s".repeat(43)
    }),
    readyStep: async (_grant: unknown, _session: string, ordinal: number) => ({
      state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43)
    }),
    permitStep: async () => ({ state: "running" }),
    recordStep: async (_grant: unknown, _session: string, _token: string, receipt: FileUndoStepReceipt) => {
      recorded.push(receipt);
    },
    recordReceipt: async (_grant: unknown, _session: string, receipt: unknown) => receipt
  };
}

suite("native Windows file undo helper", () => {
  it("restores an edit through the recoverable six-step protocol and preserves metadata streams", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-edit-undo-"));
    const folder = path.join(root, "drafts");
    mkdirSync(folder);
    const sourcePath = path.join(folder, "proposal.txt");
    writeFileSync(sourcePath, "before\n", "utf8");
    const original = fact(sourcePath);
    writeFileSync(sourcePath, "after\n", "utf8");
    writeFileSync(sourcePath + ":herizon-test", "preserved undo ADS", "utf8");
    const grant = nativeEditGrant(root, original, "before\n", "after\n");
    const oldBytes = Buffer.from("before\n", "utf8");
    const recorded: FileUndoStepReceipt[] = [];
    try {
      const result = await executeWindowsFileUndo(grant, {
        ...dependencies(recorded),
        startHelper: async (helperGrant) => {
          const helper = await startWindowsFileUndoHelper(helperGrant);
          expect(() => writeFileSync(sourcePath, "external", "utf8")).toThrow();
          expect(readFileSync(sourcePath, "utf8")).toBe("after\n");
          const token = createHash("sha256")
            .update(helperGrant.undo.undo_id, "utf8").digest("hex").slice(0, 32);
          const stagePath = path.join(folder, `.herizon-undo-stage-${token}.tmp`);
          return {
            helperSessionId: helper.helperSessionId,
            runStep: async (ordinal, stepKind, content) => {
              const step = await helper.runStep(ordinal, stepKind, content);
              if (stepKind === "stage_checkpoint_restore") {
                expect(() => writeFileSync(stagePath, "external", "utf8")).toThrow();
                expect(readFileSync(sourcePath, "utf8")).toBe("after\n");
              }
              return step;
            },
            close: () => helper.close()
          };
        },
        fetchCheckpointMaterial: async (_grant, _session, _token, ordinal) => ({
          schema_version: "herizon.files.checkpoint-material/v1",
          undo_digest: grant.undo_digest,
          ordinal,
          sha256: original.sha256,
          bytes: oldBytes.byteLength,
          content_base64: oldBytes.toString("base64")
        })
      });
      expect(result).toMatchObject({ effect_state: "undone", verification: "PASS" });
      expect(readFileSync(sourcePath, "utf8")).toBe("before\n");
      expect(readFileSync(sourcePath + ":herizon-test", "utf8")).toBe("preserved undo ADS");
      expect(recorded.map((item) => item.step_kind)).toEqual([
        "validate_owned_postimage", "stage_checkpoint_restore", "park_edit_postimage",
        "publish_checkpoint_restore", "remove_undo_backup", "verify_restored"
      ]);
      expect(readdirSync(folder).filter((name) => name.startsWith(".herizon-"))).toEqual([]);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  }, 30_000);

  it("reports conflict without data loss when the edited source changes before undo", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-edit-undo-conflict-"));
    const folder = path.join(root, "drafts");
    mkdirSync(folder);
    const sourcePath = path.join(folder, "proposal.txt");
    writeFileSync(sourcePath, "before", "utf8");
    const original = fact(sourcePath);
    writeFileSync(sourcePath, "after", "utf8");
    const grant = nativeEditGrant(root, original, "before", "after");
    writeFileSync(sourcePath, "external edit", "utf8");
    const fetchCheckpointMaterial = vi.fn();
    try {
      const result = await executeWindowsFileUndo(grant, {
        ...dependencies([]),
        fetchCheckpointMaterial
      });
      expect(result).toMatchObject({ effect_state: "undo_conflict", verification: "CONFLICT" });
      expect(readFileSync(sourcePath, "utf8")).toBe("external edit");
      expect(fetchCheckpointMaterial).not.toHaveBeenCalled();
      expect(readdirSync(folder).filter((name) => name.startsWith(".herizon-"))).toEqual([]);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  }, 30_000);

  it("restores a cross-volume move before deleting the exact owned destination", async () => {
    mkdirSync(cTempBase, { recursive: true }); mkdirSync(eTempBase, { recursive: true });
    const sourceRoot = mkdtempSync(path.join(cTempBase, "herizon-move-undo-source-"));
    const destinationRoot = mkdtempSync(path.join(eTempBase, "herizon-move-undo-destination-"));
    const sourcePath = path.join(sourceRoot, "proposal.txt");
    const destinationPath = path.join(destinationRoot, "moved.txt");
    writeFileSync(sourcePath, "cross volume move bytes", "utf8");
    const original = fact(sourcePath);
    writeFileSync(destinationPath, readFileSync(sourcePath));
    unlinkSync(sourcePath);
    const recorded: FileUndoStepReceipt[] = [];
    try {
      const result = await executeWindowsFileUndo(
        nativeMoveGrant(sourceRoot, destinationRoot, original), dependencies(recorded)
      );
      expect(result).toMatchObject({ effect_state: "undone", verification: "PASS" });
      expect(readFileSync(sourcePath, "utf8")).toBe("cross volume move bytes");
      expect(existsSync(destinationPath)).toBe(false);
      expect(recorded.map((item) => item.step_kind)).toEqual([
        "validate_owned_postimage", "stage_source_restore", "publish_source_restore",
        "remove_owned_destination", "verify_restored"
      ]);
      expect(recorded[2]!.evidence.source).toEqual(recorded[3]!.evidence.source);
      expect(recorded[3]!.evidence.source).toEqual(recorded[4]!.evidence.source);
      expect(readdirSync(sourceRoot).some((name) => name.startsWith(".herizon-"))).toBe(false);
    } finally {
      rmSync(sourceRoot, { recursive: true, force: true });
      rmSync(destinationRoot, { recursive: true, force: true });
    }
  }, 30_000);

  it("rejects forged atomic undo mode after held cross-volume remeasurement", async () => {
    mkdirSync(cTempBase, { recursive: true }); mkdirSync(eTempBase, { recursive: true });
    const sourceRoot = mkdtempSync(path.join(cTempBase, "herizon-undo-mode-source-"));
    const destinationRoot = mkdtempSync(path.join(eTempBase, "herizon-undo-mode-destination-"));
    const sourcePath = path.join(sourceRoot, "proposal.txt");
    const destinationPath = path.join(destinationRoot, "moved.txt");
    writeFileSync(sourcePath, "mode-bound", "utf8");
    const original = fact(sourcePath);
    writeFileSync(destinationPath, readFileSync(sourcePath));
    unlinkSync(sourcePath);
    const valid = nativeMoveGrant(sourceRoot, destinationRoot, original);
    expect(valid.move_mode).toBe("saga");
    try {
      await expect(startWindowsFileUndoHelper(
        { ...valid, move_mode: "atomic" }, { readyTimeoutMs: 20_000 }
      )).rejects.toMatchObject({ errorCode: "OWNED_POSTIMAGE_CHANGED", mayHaveMutated: false });
      expect(existsSync(sourcePath)).toBe(false);
      expect(readFileSync(destinationPath, "utf8")).toBe("mode-bound");
    } finally {
      rmSync(sourceRoot, { recursive: true, force: true });
      rmSync(destinationRoot, { recursive: true, force: true });
    }
  }, 30_000);

  it("refuses a move source collision after staging and removes staging residue", async () => {
    mkdirSync(cTempBase, { recursive: true }); mkdirSync(eTempBase, { recursive: true });
    const sourceRoot = mkdtempSync(path.join(cTempBase, "herizon-move-undo-collision-source-"));
    const destinationRoot = mkdtempSync(path.join(eTempBase, "herizon-move-undo-collision-destination-"));
    const sourcePath = path.join(sourceRoot, "proposal.txt");
    const destinationPath = path.join(destinationRoot, "moved.txt");
    writeFileSync(sourcePath, "owned", "utf8");
    const original = fact(sourcePath);
    writeFileSync(destinationPath, readFileSync(sourcePath));
    unlinkSync(sourcePath);
    const helper = await startWindowsFileUndoHelper(nativeMoveGrant(sourceRoot, destinationRoot, original), {
      readyTimeoutMs: 20_000, stepTimeoutMs: 5000, closeTimeoutMs: 5000
    });
    try {
      await helper.runStep(0, "validate_owned_postimage");
      await helper.runStep(1, "stage_source_restore");
      writeFileSync(sourcePath, "external", "utf8");
      await expect(helper.runStep(2, "publish_source_restore")).rejects.toMatchObject({
        errorCode: "UNDO_COLLISION", mayHaveMutated: true
      });
      expect(readFileSync(sourcePath, "utf8")).toBe("external");
      expect(readFileSync(destinationPath, "utf8")).toBe("owned");
    } finally {
      await helper.close().catch(() => undefined);
      expect(readdirSync(sourceRoot).some((name) => name.startsWith(".herizon-"))).toBe(false);
      rmSync(sourceRoot, { recursive: true, force: true });
      rmSync(destinationRoot, { recursive: true, force: true });
    }
  }, 30_000);

  it("leaves a published source and owned destination when destination deletion fails", async () => {
    mkdirSync(cTempBase, { recursive: true }); mkdirSync(eTempBase, { recursive: true });
    const sourceRoot = mkdtempSync(path.join(cTempBase, "herizon-move-undo-delete-source-"));
    const destinationRoot = mkdtempSync(path.join(eTempBase, "herizon-move-undo-delete-destination-"));
    const sourcePath = path.join(sourceRoot, "proposal.txt");
    const destinationPath = path.join(destinationRoot, "moved.txt");
    writeFileSync(sourcePath, "owned", "utf8");
    const original = fact(sourcePath);
    writeFileSync(destinationPath, readFileSync(sourcePath));
    unlinkSync(sourcePath);
    chmodSync(destinationPath, 0o444);
    try {
      const result = await executeWindowsFileUndo(
        nativeMoveGrant(sourceRoot, destinationRoot, original), dependencies([])
      );
      expect(result).toMatchObject({ effect_state: "uncertain", verification: "UNCERTAIN" });
      expect(readFileSync(sourcePath, "utf8")).toBe("owned");
      expect(readFileSync(destinationPath, "utf8")).toBe("owned");
    } finally {
      if (existsSync(destinationPath)) chmodSync(destinationPath, 0o666);
      rmSync(sourceRoot, { recursive: true, force: true });
      rmSync(destinationRoot, { recursive: true, force: true });
    }
  }, 30_000);

  it("holds both move roots against external path swaps", async () => {
    mkdirSync(cTempBase, { recursive: true }); mkdirSync(eTempBase, { recursive: true });
    const sourceRoot = mkdtempSync(path.join(cTempBase, "herizon-move-undo-swap-source-"));
    const destinationRoot = mkdtempSync(path.join(eTempBase, "herizon-move-undo-swap-destination-"));
    const sourcePath = path.join(sourceRoot, "proposal.txt");
    const destinationPath = path.join(destinationRoot, "moved.txt");
    writeFileSync(sourcePath, "owned", "utf8");
    const original = fact(sourcePath);
    writeFileSync(destinationPath, readFileSync(sourcePath));
    unlinkSync(sourcePath);
    const helper = await startWindowsFileUndoHelper(nativeMoveGrant(sourceRoot, destinationRoot, original), {
      readyTimeoutMs: 20_000, closeTimeoutMs: 5000
    });
    try {
      expect(() => renameSync(sourceRoot, sourceRoot + "-swapped")).toThrow();
      expect(() => renameSync(destinationRoot, destinationRoot + "-swapped")).toThrow();
      expect(() => renameSync(destinationPath, destinationPath + ".swapped")).toThrow();
    } finally {
      await helper.close();
      rmSync(sourceRoot, { recursive: true, force: true });
      rmSync(destinationRoot, { recursive: true, force: true });
      rmSync(sourceRoot + "-swapped", { recursive: true, force: true });
      rmSync(destinationRoot + "-swapped", { recursive: true, force: true });
    }
  }, 30_000);
  it("removes only the exact owned copy and independently verifies the original source", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-undo-copy-"));
    mkdirSync(path.join(root, "drafts"));
    mkdirSync(path.join(root, "copies"));
    const sourcePath = path.join(root, "drafts", "proposal.txt");
    const destinationPath = path.join(root, "copies", "proposal-copy.txt");
    writeFileSync(sourcePath, "owned bytes", "utf8");
    writeFileSync(destinationPath, "owned bytes", "utf8");
    const grant = nativeGrant(root, "copy");
    const recorded: FileUndoStepReceipt[] = [];
    try {
      const result = await executeWindowsFileUndo(grant, dependencies(recorded));
      expect(result).toMatchObject({ effect_state: "undone", verification: "PASS" });
      expect(readFileSync(sourcePath, "utf8")).toBe("owned bytes");
      expect(existsSync(destinationPath)).toBe(false);
      expect(recorded.map((item) => item.step_kind)).toEqual([
        "validate_owned_postimage", "remove_destination", "verify_restored"
      ]);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  }, 30_000);

  it("atomically restores the exact renamed handle to its absent source name", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-undo-rename-"));
    const folder = path.join(root, "drafts");
    mkdirSync(folder);
    const sourcePath = path.join(folder, "proposal.txt");
    const destinationPath = path.join(folder, "proposal-renamed.txt");
    writeFileSync(sourcePath, "renamed bytes", "utf8");
    const original = fact(sourcePath);
    renameSync(sourcePath, destinationPath);
    const grant = nativeGrant(root, "rename");
    const recorded: FileUndoStepReceipt[] = [];
    try {
      const result = await executeWindowsFileUndo(grant, dependencies(recorded));
      expect(result).toMatchObject({ effect_state: "undone", verification: "PASS" });
      expect(fact(sourcePath)).toEqual(original);
      expect(existsSync(destinationPath)).toBe(false);
      expect(recorded.map((item) => item.step_kind)).toEqual([
        "validate_owned_postimage", "restore_source", "verify_restored"
      ]);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  }, 30_000);

  it("refuses a source collision created after rename ownership validation", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-undo-rename-collision-"));
    const folder = path.join(root, "drafts");
    mkdirSync(folder);
    const sourcePath = path.join(folder, "proposal.txt");
    const destinationPath = path.join(folder, "proposal-renamed.txt");
    writeFileSync(sourcePath, "renamed bytes", "utf8");
    renameSync(sourcePath, destinationPath);
    const helper = await startWindowsFileUndoHelper(nativeGrant(root, "rename"), {
      readyTimeoutMs: 20_000, stepTimeoutMs: 5000, closeTimeoutMs: 5000
    });
    try {
      await expect(helper.runStep(0, "validate_owned_postimage")).resolves.toMatchObject({
        verification: "CONFIRMED"
      });
      writeFileSync(sourcePath, "external source", "utf8");
      await expect(helper.runStep(1, "restore_source")).rejects.toMatchObject({
        errorCode: "UNDO_COLLISION", mayHaveMutated: true
      });
      expect(readFileSync(sourcePath, "utf8")).toBe("external source");
      expect(readFileSync(destinationPath, "utf8")).toBe("renamed bytes");
    } finally {
      await helper.close().catch(() => undefined);
      rmSync(root, { recursive: true, force: true });
    }
  }, 30_000);

  it("records conflict without mutation when the destination no longer matches the owned receipt", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-undo-conflict-"));
    mkdirSync(path.join(root, "drafts"));
    mkdirSync(path.join(root, "copies"));
    const sourcePath = path.join(root, "drafts", "proposal.txt");
    const destinationPath = path.join(root, "copies", "proposal-copy.txt");
    writeFileSync(sourcePath, "owned bytes", "utf8");
    writeFileSync(destinationPath, "owned bytes", "utf8");
    const grant = nativeGrant(root, "copy");
    writeFileSync(destinationPath, "external bytes", "utf8");
    const recorded: FileUndoStepReceipt[] = [];
    try {
      const result = await executeWindowsFileUndo(grant, dependencies(recorded));
      expect(result).toMatchObject({ effect_state: "undo_conflict", verification: "CONFLICT" });
      expect(readFileSync(sourcePath, "utf8")).toBe("owned bytes");
      expect(readFileSync(destinationPath, "utf8")).toBe("external bytes");
      expect(recorded).toHaveLength(1);
      expect(recorded[0]).toMatchObject({
        step_kind: "validate_owned_postimage", verification: "CONFLICT"
      });
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  }, 30_000);

  it("preserves an externally changed source while removing the exact owned copy", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-undo-source-conflict-"));
    mkdirSync(path.join(root, "drafts"));
    mkdirSync(path.join(root, "copies"));
    const sourcePath = path.join(root, "drafts", "proposal.txt");
    const destinationPath = path.join(root, "copies", "proposal-copy.txt");
    writeFileSync(sourcePath, "owned bytes", "utf8");
    writeFileSync(destinationPath, "owned bytes", "utf8");
    const grant = nativeGrant(root, "copy");
    writeFileSync(sourcePath, "external source", "utf8");
    const recorded: FileUndoStepReceipt[] = [];
    try {
      const result = await executeWindowsFileUndo(grant, dependencies(recorded));
      expect(result).toMatchObject({ effect_state: "undone", verification: "PASS" });
      expect(readFileSync(sourcePath, "utf8")).toBe("external source");
      expect(existsSync(destinationPath)).toBe(false);
      expect(recorded).toHaveLength(3);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  }, 30_000);

  it("holds the owned destination and both parents against path swaps until abort", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-undo-lease-"));
    const sourceParent = path.join(root, "drafts");
    const destinationParent = path.join(root, "copies");
    mkdirSync(sourceParent); mkdirSync(destinationParent);
    const sourcePath = path.join(sourceParent, "proposal.txt");
    const destinationPath = path.join(destinationParent, "proposal-copy.txt");
    writeFileSync(sourcePath, "owned bytes", "utf8");
    writeFileSync(destinationPath, "owned bytes", "utf8");
    const helper = await startWindowsFileUndoHelper(nativeGrant(root, "copy"), {
      readyTimeoutMs: 20_000, closeTimeoutMs: 5000
    });
    try {
      expect(() => writeFileSync(destinationPath, "changed", "utf8")).toThrow();
      expect(() => renameSync(destinationPath, path.join(destinationParent, "swapped.txt"))).toThrow();
      expect(() => unlinkSync(destinationPath)).toThrow();
      expect(() => renameSync(sourceParent, sourceParent + "-swapped")).toThrow();
      expect(() => renameSync(destinationParent, destinationParent + "-swapped")).toThrow();
    } finally {
      await helper.close();
      rmSync(root, { recursive: true, force: true });
      rmSync(sourceParent + "-swapped", { recursive: true, force: true });
      rmSync(destinationParent + "-swapped", { recursive: true, force: true });
    }
  }, 30_000);

  it("refuses a parent junction before readiness without mutating either namespace", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-undo-junction-"));
    const outside = mkdtempSync(path.join(os.tmpdir(), "herizon-file-undo-outside-"));
    const drafts = path.join(root, "drafts");
    const copies = path.join(root, "copies");
    mkdirSync(drafts); mkdirSync(copies);
    const sourcePath = path.join(drafts, "proposal.txt");
    const destinationPath = path.join(copies, "proposal-copy.txt");
    writeFileSync(sourcePath, "owned bytes", "utf8");
    writeFileSync(destinationPath, "owned bytes", "utf8");
    const grant = nativeGrant(root, "copy");
    rmSync(drafts, { recursive: true, force: true });
    writeFileSync(path.join(outside, "proposal.txt"), "outside bytes", "utf8");
    symlinkSync(outside, drafts, "junction");
    try {
      await expect(startWindowsFileUndoHelper(grant, {
        readyTimeoutMs: 20_000
      })).rejects.toThrow(/reparse/i);
      expect(readFileSync(path.join(outside, "proposal.txt"), "utf8")).toBe("outside bytes");
      expect(readFileSync(destinationPath, "utf8")).toBe("owned bytes");
    } finally {
      rmSync(root, { recursive: true, force: true });
      rmSync(outside, { recursive: true, force: true });
    }
  }, 30_000);
});
