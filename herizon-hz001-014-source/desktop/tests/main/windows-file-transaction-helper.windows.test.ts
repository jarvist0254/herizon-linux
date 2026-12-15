import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import {
  chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, renameSync,
  rmSync, statSync, symlinkSync, unlinkSync, writeFileSync
} from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  NativeFileTransactionError,
  startWindowsFileTransactionHelper
} from "../../src/main/windows-file-transaction-helper";
import {
  executeWindowsFileTransaction,
  parseFileTransactionExecutionGrant,
  type FileTransactionStepReceipt
} from "../../src/main/windows-file-transaction";
import { parseFileTransactionRequest } from "../../src/shared/file-transaction-contracts";

const suite = process.platform === "win32" ? describe : describe.skip;
const cTempBase = path.join(process.env.USERPROFILE ?? "C:\\Users\\Default", "AppData", "Local", "Temp");
const eTempBase = "E:\\tmp";

function facts(filePath: string, lstat = false) {
  const value = lstat ? lstatSync(filePath, { bigint: true }) : statSync(filePath, { bigint: true });
  return {
    sha256: createHash("sha256").update(readFileSync(filePath)).digest("hex"),
    bytes: Number(value.size),
    mtime_ns: value.mtimeNs.toString(10),
    file_identity: `fs:${value.dev.toString(16)}:${value.ino.toString(16)}`
  };
}

function identity(filePath: string, lstat = false) {
  const value = lstat ? lstatSync(filePath, { bigint: true }) : statSync(filePath, { bigint: true });
  return `fs:${value.dev.toString(16)}:${value.ino.toString(16)}`;
}

function windowsAttributes(filePath: string): number {
  const powershell = path.join(
    process.env.SystemRoot ?? "C:\\Windows",
    "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
  );
  const result = spawnSync(powershell, [
    "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
    "[Console]::Out.Write([int][IO.File]::GetAttributes($env:HERIZON_TEST_FILE))"
  ], {
    shell: false, encoding: "utf8", windowsHide: true,
    env: { ...process.env, HERIZON_TEST_FILE: filePath }
  });
  if (result.status !== 0 || !/^\d+$/.test(result.stdout)) {
    throw new Error("Unable to measure Windows file attributes");
  }
  return Number(result.stdout);
}

function nativeGrant(
  root: string,
  operation: "copy" | "edit" | "move" | "rename",
  sourceRef: string,
  destinationRef: string,
  componentIdentity?: (absolutePath: string, kind: "directory" | "file") => string,
  destinationRootPath = root,
  editNew = ""
) {
  const sourcePath = path.join(root, ...sourceRef.split("/"));
  const destinationPath = operation === "edit"
    ? null : path.join(destinationRootPath, ...destinationRef.split("/"));
  const separateDestinationRoot = path.resolve(destinationRootPath) !== path.resolve(root);
  const destinationRootId = separateDestinationRoot
    ? "project:native-destination" : "project:native";
  const source = facts(sourcePath);
  const request = {
    schema_version: "herizon.files.transaction/v1",
    transaction_id: `transaction-native-${operation}-0001`,
    task_id: `task-native-${operation}-0001`, request_key: `native-${operation}-0001`,
    capability_id: "files.transaction",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer",
      root_ids: operation === "edit" ? ["project:native"] : separateDestinationRoot
        ? ["project:native", destinationRootId] : ["project:native"],
      effect: "write_files"
    },
    operation,
    source: { root_id: "project:native", root_binding_digest: "1".repeat(64), document_ref: sourceRef, selection_id: `selection:native-${operation}-0001`, precondition: source },
    destination: operation === "edit" ? null : {
      root_id: destinationRootId, root_binding_digest: "1".repeat(64),
      document_ref: destinationRef, policy: "refuse", precondition: { kind: "absent" }
    },
    edit: operation === "edit"
      ? { encoding: "utf-8", old: readFileSync(sourcePath, "utf8"), new: editNew }
      : null,
    timeout_ms: 30_000
  };
  const component = (
    componentRoot: string, reference: string, kind: "directory" | "file"
  ) => {
    const absolute = path.join(componentRoot, ...reference.split("/"));
    return {
      document_ref: reference,
      kind,
      file_identity: componentIdentity?.(absolute, kind) ?? identity(absolute)
    };
  };
  const sourceParts = sourceRef.split("/");
  const destinationParts = destinationRef.split("/");
  const now = Date.now();
  return parseFileTransactionExecutionGrant({
    schema_version: "herizon.files.execution-grant/v1",
    request,
    request_digest: parseFileTransactionRequest(request).digest,
    roots: [
      { root_id: "project:native", root_path: root, root_binding_digest: "1".repeat(64), file_identity: identity(root) },
      ...(separateDestinationRoot ? [{
        root_id: destinationRootId, root_path: destinationRootPath,
        root_binding_digest: "1".repeat(64), file_identity: identity(destinationRootPath)
      }] : [])
    ],
    source_path: sourcePath,
    destination_path: destinationPath,
    source_components: sourceParts.map((_, index) => component(
      root, sourceParts.slice(0, index + 1).join("/"),
      index === sourceParts.length - 1 ? "file" : "directory"
    )),
    destination_components: operation === "edit" ? [] : destinationParts.slice(0, -1).map((_, index) => component(
      destinationRootPath, destinationParts.slice(0, index + 1).join("/"), "directory"
    )),
    move_mode: operation === "move"
      ? identity(root).split(":")[1] === identity(destinationRootPath).split(":")[1]
        ? "atomic" : "saga"
      : null,
    issued_at: new Date(now - 250).toISOString(),
    expires_at: new Date(now + 29_750).toISOString()
  }, { nowMs: now });
}

suite("native Windows file transaction helper", () => {
  it("publishes an edit through the recoverable two-rename protocol with exclusive file leases", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-edit-"));
    const folder = path.join(root, "drafts");
    mkdirSync(folder);
    const sourcePath = path.join(folder, "proposal.txt");
    writeFileSync(sourcePath, "before\n", "utf8");
    writeFileSync(sourcePath + ":herizon-test", "preserved ADS", "utf8");
    const grant = nativeGrant(
      root, "edit", "drafts/proposal.txt", "drafts/proposal.txt",
      undefined, root, "after\n"
    );
    const helper = await startWindowsFileTransactionHelper(grant, {
      readyTimeoutMs: 20_000, stepTimeoutMs: 5000, closeTimeoutMs: 5000
    });
    try {
      expect(() => renameSync(root, root + "-swapped")).toThrow();
      expect(() => renameSync(folder, folder + "-swapped")).toThrow();
      expect(() => renameSync(sourcePath, sourcePath + ".swapped")).toThrow();
      await helper.runStep(0, "validate_source");
      const checkpoint = await helper.runStep(1, "checkpoint_source");
      expect(Buffer.from(checkpoint.contentBase64!, "base64").toString("utf8")).toBe("before\n");
      const staged = await helper.runStep(2, "stage_edit");
      const token = createHash("sha256")
        .update(grant.request.transaction_id, "utf8").digest("hex").slice(0, 32);
      const stagePath = path.join(folder, `.herizon-edit-stage-${token}.tmp`);
      expect(() => writeFileSync(sourcePath, "external", "utf8")).toThrow();
      expect(() => writeFileSync(stagePath, "external", "utf8")).toThrow();
      expect(readFileSync(sourcePath, "utf8")).toBe("before\n");
      expect(staged.evidence.staged).toMatchObject({
        sha256: createHash("sha256").update("after\n").digest("hex"), bytes: 6
      });
      await helper.runStep(3, "park_source");
      const replaced = await helper.runStep(4, "publish_edit");
      await helper.runStep(5, "remove_edit_backup");
      expect(readFileSync(sourcePath, "utf8")).toBe("after\n");
      expect(readFileSync(sourcePath + ":herizon-test", "utf8")).toBe("preserved ADS");
      expect(replaced.evidence.source).toMatchObject({
        sha256: createHash("sha256").update("after\n").digest("hex"), bytes: 6
      });
      expect(windowsAttributes(sourcePath) & (0x00000002 | 0x00000100)).toBe(0);
      expect(readdirSync(folder).filter((name) => name.startsWith(".herizon-"))).toEqual([]);
    } finally {
      await helper.close().catch(() => undefined);
      rmSync(root, { recursive: true, force: true });
      rmSync(root + "-swapped", { recursive: true, force: true });
    }
  }, 30_000);

  it("removes an unpublished edit stage and leaves the source exact on abort", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-edit-abort-"));
    const folder = path.join(root, "drafts");
    mkdirSync(folder);
    const sourcePath = path.join(folder, "proposal.txt");
    writeFileSync(sourcePath, "before", "utf8");
    const helper = await startWindowsFileTransactionHelper(
      nativeGrant(
        root, "edit", "drafts/proposal.txt", "drafts/proposal.txt",
        undefined, root, "after"
      ),
      { readyTimeoutMs: 20_000, stepTimeoutMs: 5000, closeTimeoutMs: 5000 }
    );
    try {
      await helper.runStep(0, "validate_source");
      await helper.runStep(1, "checkpoint_source");
      await helper.runStep(2, "stage_edit");
    } finally {
      await helper.close();
    }
    try {
      expect(readFileSync(sourcePath, "utf8")).toBe("before");
      expect(readdirSync(folder).filter((name) => name.startsWith(".herizon-"))).toEqual([]);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  }, 30_000);

  it("rolls a parked edit source back on close before publish", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-edit-park-abort-"));
    const folder = path.join(root, "drafts");
    mkdirSync(folder);
    const sourcePath = path.join(folder, "proposal.txt");
    writeFileSync(sourcePath, "before", "utf8");
    const helper = await startWindowsFileTransactionHelper(
      nativeGrant(root, "edit", "drafts/proposal.txt", "drafts/proposal.txt", undefined, root, "after"),
      { readyTimeoutMs: 20_000, stepTimeoutMs: 5000, closeTimeoutMs: 5000 }
    );
    await helper.runStep(0, "validate_source");
    await helper.runStep(1, "checkpoint_source");
    await helper.runStep(2, "stage_edit");
    await helper.runStep(3, "park_source");
    expect(existsSync(sourcePath)).toBe(false);
    await helper.close();
    try {
      expect(readFileSync(sourcePath, "utf8")).toBe("before");
      expect(readdirSync(folder).filter((name) => name.startsWith(".herizon-"))).toEqual([]);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  }, 30_000);

  it("completes a cross-root move saga with an exact durable checkpoint", async () => {
    mkdirSync(cTempBase, { recursive: true }); mkdirSync(eTempBase, { recursive: true });
    const sourceRoot = mkdtempSync(path.join(cTempBase, "herizon-file-move-source-"));
    const destinationRoot = mkdtempSync(path.join(eTempBase, "herizon-file-move-destination-"));
    mkdirSync(path.join(sourceRoot, "drafts"));
    mkdirSync(path.join(destinationRoot, "moved"));
    const sourcePath = path.join(sourceRoot, "drafts", "proposal.txt");
    const destinationPath = path.join(destinationRoot, "moved", "proposal.txt");
    writeFileSync(sourcePath, "move bytes", "utf8");
    const grant = nativeGrant(
      sourceRoot, "move", "drafts/proposal.txt", "moved/proposal.txt",
      undefined, destinationRoot
    );
    const recorded: FileTransactionStepReceipt[] = [];
    const checkpoints: string[] = [];
    try {
      const result = await executeWindowsFileTransaction(grant, {
        claimExecution: async () => ({
          state: "executing", execution_claimed: true,
          execution_session: "s".repeat(43)
        }),
        readyStep: async (_grant, _session, ordinal) => ({
          state: "ready", permit_claimed: true,
          step_token: String(ordinal).repeat(43)
        }),
        permitStep: async () => ({ state: "running" }),
        recordCheckpoint: async (_grant, _session, _token, _ordinal, content) => {
          checkpoints.push(content);
        },
        recordStep: async (_grant, _session, _token, receipt) => {
          recorded.push(receipt);
        },
        recordReceipt: async (_grant, _session, receipt) => receipt
      });
      expect(recorded.map((receipt) => receipt.step_kind)).toEqual([
        "validate_source", "checkpoint_source", "copy_stage",
        "publish_destination", "remove_source", "verify_postimage"
      ]);
      expect(Buffer.from(checkpoints[0]!, "base64")).toEqual(Buffer.from("move bytes"));
      expect(existsSync(sourcePath)).toBe(false);
      expect(readFileSync(destinationPath, "utf8")).toBe("move bytes");
      expect(result.operation).toBe("move");
    } finally {
      rmSync(sourceRoot, { recursive: true, force: true });
      rmSync(destinationRoot, { recursive: true, force: true });
    }
  }, 30_000);

  it("rejects a forged atomic mode after remeasuring held cross-volume roots", async () => {
    mkdirSync(cTempBase, { recursive: true }); mkdirSync(eTempBase, { recursive: true });
    const sourceRoot = mkdtempSync(path.join(cTempBase, "herizon-move-mode-source-"));
    const destinationRoot = mkdtempSync(path.join(eTempBase, "herizon-move-mode-destination-"));
    const sourcePath = path.join(sourceRoot, "proposal.txt");
    writeFileSync(sourcePath, "mode-bound", "utf8");
    const valid = nativeGrant(
      sourceRoot, "move", "proposal.txt", "proposal.txt", undefined, destinationRoot
    );
    expect(valid.move_mode).toBe("saga");
    try {
      await expect(startWindowsFileTransactionHelper(
        { ...valid, move_mode: "atomic" }, { readyTimeoutMs: 20_000 }
      )).rejects.toMatchObject({ errorCode: "NATIVE_REJECTED", mayHaveMutated: false });
      expect(readFileSync(sourcePath, "utf8")).toBe("mode-bound");
      expect(existsSync(path.join(destinationRoot, "proposal.txt"))).toBe(false);
    } finally {
      rmSync(sourceRoot, { recursive: true, force: true });
      rmSync(destinationRoot, { recursive: true, force: true });
    }
  }, 30_000);

  it("refuses a move collision at publish and leaves no staged residue", async () => {
    mkdirSync(cTempBase, { recursive: true }); mkdirSync(eTempBase, { recursive: true });
    const sourceRoot = mkdtempSync(path.join(cTempBase, "herizon-file-move-collision-source-"));
    const destinationRoot = mkdtempSync(path.join(eTempBase, "herizon-file-move-collision-destination-"));
    const sourcePath = path.join(sourceRoot, "proposal.txt");
    const destinationPath = path.join(destinationRoot, "proposal.txt");
    writeFileSync(sourcePath, "source bytes", "utf8");
    const helper = await startWindowsFileTransactionHelper(
      nativeGrant(sourceRoot, "move", "proposal.txt", "proposal.txt", undefined, destinationRoot),
      { readyTimeoutMs: 20_000, stepTimeoutMs: 5000 }
    );
    try {
      await helper.runStep(0, "validate_source");
      await helper.runStep(1, "checkpoint_source");
      await helper.runStep(2, "copy_stage");
      writeFileSync(destinationPath, "external bytes", "utf8");
      await expect(helper.runStep(3, "publish_destination")).rejects.toThrow(/collision/i);
      expect(readFileSync(sourcePath, "utf8")).toBe("source bytes");
      expect(readFileSync(destinationPath, "utf8")).toBe("external bytes");
    } finally {
      await helper.close();
      expect(readdirSync(destinationRoot).filter((name) => name.startsWith(".herizon-"))).toEqual([]);
      rmSync(sourceRoot, { recursive: true, force: true });
      rmSync(destinationRoot, { recursive: true, force: true });
    }
  }, 30_000);

  it("leaves durable partial-saga evidence when source deletion fails after publish", async () => {
    mkdirSync(cTempBase, { recursive: true }); mkdirSync(eTempBase, { recursive: true });
    const sourceRoot = mkdtempSync(path.join(cTempBase, "herizon-file-move-delete-source-"));
    const destinationRoot = mkdtempSync(path.join(eTempBase, "herizon-file-move-delete-destination-"));
    const sourcePath = path.join(sourceRoot, "proposal.txt");
    const destinationPath = path.join(destinationRoot, "proposal.txt");
    writeFileSync(sourcePath, "source bytes", "utf8");
    chmodSync(sourcePath, 0o444);
    const recorded: FileTransactionStepReceipt[] = [];
    try {
      await expect(executeWindowsFileTransaction(
        nativeGrant(sourceRoot, "move", "proposal.txt", "proposal.txt", undefined, destinationRoot),
        {
          claimExecution: async () => ({
            state: "executing", execution_claimed: true,
            execution_session: "s".repeat(43)
          }),
          readyStep: async (_grant, _session, ordinal) => ({
            state: "ready", permit_claimed: true,
            step_token: String(ordinal).repeat(43)
          }),
          permitStep: async () => ({ state: "running" }),
          recordCheckpoint: async () => undefined,
          recordStep: async (_grant, _session, _token, receipt) => {
            recorded.push(receipt);
          },
          recordReceipt: async (_grant, _session, receipt) => receipt
        }
      )).rejects.toMatchObject({
        name: NativeFileTransactionError.name,
        mayHaveMutated: true
      });
      expect(recorded.map((receipt) => receipt.step_kind)).toEqual([
        "validate_source", "checkpoint_source", "copy_stage", "publish_destination"
      ]);
      expect(readFileSync(sourcePath, "utf8")).toBe("source bytes");
      expect(readFileSync(destinationPath, "utf8")).toBe("source bytes");
    } finally {
      chmodSync(sourcePath, 0o666);
      rmSync(sourceRoot, { recursive: true, force: true });
      rmSync(destinationRoot, { recursive: true, force: true });
    }
  }, 30_000);

  it("holds both move roots and parents against external path swaps", async () => {
    mkdirSync(cTempBase, { recursive: true }); mkdirSync(eTempBase, { recursive: true });
    const sourceRoot = mkdtempSync(path.join(cTempBase, "herizon-file-move-swap-source-"));
    const destinationRoot = mkdtempSync(path.join(eTempBase, "herizon-file-move-swap-destination-"));
    const sourceParent = path.join(sourceRoot, "drafts");
    const destinationParent = path.join(destinationRoot, "moved");
    mkdirSync(sourceParent); mkdirSync(destinationParent);
    const sourcePath = path.join(sourceParent, "proposal.txt");
    writeFileSync(sourcePath, "source bytes", "utf8");
    const helper = await startWindowsFileTransactionHelper(
      nativeGrant(
        sourceRoot, "move", "drafts/proposal.txt", "moved/proposal.txt",
        undefined, destinationRoot
      ),
      { readyTimeoutMs: 20_000, stepTimeoutMs: 5000 }
    );
    try {
      expect(() => renameSync(sourceRoot, sourceRoot + "-swapped")).toThrow();
      expect(() => renameSync(destinationRoot, destinationRoot + "-swapped")).toThrow();
      expect(() => renameSync(sourceParent, sourceParent + "-swapped")).toThrow();
      expect(() => renameSync(destinationParent, destinationParent + "-swapped")).toThrow();
      expect(readFileSync(sourcePath, "utf8")).toBe("source bytes");
    } finally {
      await helper.close();
      rmSync(sourceRoot, { recursive: true, force: true });
      rmSync(destinationRoot, { recursive: true, force: true });
      rmSync(sourceRoot + "-swapped", { recursive: true, force: true });
      rmSync(destinationRoot + "-swapped", { recursive: true, force: true });
    }
  }, 30_000);

  it("stages, flushes, and atomically publishes a bounded copy", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-tx-copy-ok-"));
    const sourceFolder = path.join(root, "drafts");
    const destinationFolder = path.join(root, "copies");
    mkdirSync(sourceFolder); mkdirSync(destinationFolder);
    const sourcePath = path.join(sourceFolder, "proposal.txt");
    const destinationPath = path.join(destinationFolder, "proposal.txt");
    writeFileSync(sourcePath, "source bytes", "utf8");
    const before = facts(sourcePath);
    const grant = nativeGrant(root, "copy", "drafts/proposal.txt", "copies/proposal.txt");
    const stageToken = createHash("sha256")
      .update(grant.request.transaction_id, "utf8").digest("hex").slice(0, 32);
    const deterministicStage = path.join(
      destinationFolder, `.herizon-copy-stage-${stageToken}.tmp`
    );
    const recorded: FileTransactionStepReceipt[] = [];
    try {
      const result = await executeWindowsFileTransaction(grant, {
        claimExecution: async () => ({
          state: "executing", execution_claimed: true,
          execution_session: "s".repeat(43)
        }),
        readyStep: async (_grant, _session, ordinal) => ({
          state: "ready", permit_claimed: true,
          step_token: String(ordinal).repeat(43)
        }),
        permitStep: async () => ({ state: "running" }),
        recordStep: async (_grant, _session, _token, receipt) => {
          recorded.push(receipt);
          if (receipt.step_kind === "copy_stage") {
            expect(existsSync(deterministicStage)).toBe(true);
            expect(readFileSync(deterministicStage, "utf8")).toBe("source bytes");
          }
        },
        recordReceipt: async (_grant, _session, receipt) => ({
          state: "applied", receipt
        })
      });
      expect(result.state).toBe("applied");
      expect(recorded.map((receipt) => receipt.step_kind)).toEqual([
        "validate_source", "copy_stage", "publish_destination", "verify_postimage"
      ]);
      expect(readFileSync(sourcePath, "utf8")).toBe("source bytes");
      expect(readFileSync(destinationPath, "utf8")).toBe("source bytes");
      expect(windowsAttributes(destinationPath) & (0x00000002 | 0x00000100)).toBe(0);
      expect(result.receipt.destination_postcondition).toMatchObject({
        sha256: before.sha256, bytes: before.bytes
      });
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  }, 30_000);

  it("refuses a pre-existing deterministic copy stage before readiness", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-tx-stage-collision-"));
    const sourceFolder = path.join(root, "drafts");
    const destinationFolder = path.join(root, "copies");
    mkdirSync(sourceFolder); mkdirSync(destinationFolder);
    const sourcePath = path.join(sourceFolder, "proposal.txt");
    const destinationPath = path.join(destinationFolder, "proposal.txt");
    writeFileSync(sourcePath, "source bytes", "utf8");
    const grant = nativeGrant(root, "copy", "drafts/proposal.txt", "copies/proposal.txt");
    const token = createHash("sha256")
      .update(grant.request.transaction_id, "utf8").digest("hex").slice(0, 32);
    const stagePath = path.join(destinationFolder, `.herizon-copy-stage-${token}.tmp`);
    writeFileSync(stagePath, "foreign bytes", "utf8");
    try {
      await expect(startWindowsFileTransactionHelper(grant, {
        readyTimeoutMs: 20_000
      })).rejects.toMatchObject({
        errorCode: "NATIVE_REJECTED",
        mayHaveMutated: false
      });
      expect(readFileSync(sourcePath, "utf8")).toBe("source bytes");
      expect(readFileSync(stagePath, "utf8")).toBe("foreign bytes");
      expect(existsSync(destinationPath)).toBe(false);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  }, 30_000);

  it("holds the root and source against swaps and preserves identity for same-directory rename", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-tx-rename-"));
    const folder = path.join(root, "drafts");
    mkdirSync(folder);
    const sourcePath = path.join(folder, "proposal.txt");
    const destinationPath = path.join(folder, "approved.txt");
    writeFileSync(sourcePath, "approved bytes", "utf8");
    const before = facts(sourcePath);
    const helper = await startWindowsFileTransactionHelper(
      nativeGrant(root, "rename", "drafts/proposal.txt", "drafts/approved.txt"),
      { readyTimeoutMs: 20_000, stepTimeoutMs: 5000 }
    );
    try {
      expect(() => writeFileSync(sourcePath, "changed", "utf8")).toThrow();
      expect(() => renameSync(sourcePath, path.join(folder, "swapped.txt"))).toThrow();
      expect(() => unlinkSync(sourcePath)).toThrow();
      expect(() => renameSync(root, root + "-swapped")).toThrow();
      await helper.runStep(0, "validate_source");
      const checkpoint = await helper.runStep(1, "checkpoint_source");
      expect(Buffer.from(checkpoint.contentBase64!, "base64")).toEqual(
        Buffer.from("approved bytes", "utf8")
      );
      expect(checkpoint.evidence.source).toMatchObject(before);
      const renamed = await helper.runStep(2, "rename_source");
      expect(existsSync(sourcePath)).toBe(false);
      expect(readFileSync(destinationPath, "utf8")).toBe("approved bytes");
      expect(renamed.evidence.destination).toMatchObject({
        sha256: before.sha256, bytes: before.bytes, file_identity: before.file_identity
      });
    } finally {
      await helper.close();
      rmSync(root, { recursive: true, force: true });
      rmSync(root + "-swapped", { recursive: true, force: true });
    }
  }, 30_000);

  it("refuses an atomic copy publish collision without changing either file", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-tx-copy-"));
    const sourceFolder = path.join(root, "drafts");
    const destinationFolder = path.join(root, "copies");
    mkdirSync(sourceFolder); mkdirSync(destinationFolder);
    const sourcePath = path.join(sourceFolder, "proposal.txt");
    const destinationPath = path.join(destinationFolder, "proposal.txt");
    writeFileSync(sourcePath, "source bytes", "utf8");
    const helper = await startWindowsFileTransactionHelper(
      nativeGrant(root, "copy", "drafts/proposal.txt", "copies/proposal.txt"),
      { readyTimeoutMs: 20_000, stepTimeoutMs: 5000 }
    );
    try {
      await helper.runStep(0, "validate_source");
      await helper.runStep(1, "copy_stage");
      expect(() => renameSync(destinationFolder, destinationFolder + "-swapped")).toThrow();
      writeFileSync(destinationPath, "external bytes", "utf8");
      await expect(helper.runStep(2, "publish_destination")).rejects.toThrow(/collision/i);
      expect(readFileSync(sourcePath, "utf8")).toBe("source bytes");
      expect(readFileSync(destinationPath, "utf8")).toBe("external bytes");
    } finally {
      await helper.close();
      expect(readdirSync(destinationFolder).filter((name) => (
        name.startsWith(".herizon-") && name.endsWith(".tmp")
      ))).toEqual([]);
      rmSync(root, { recursive: true, force: true });
      rmSync(destinationFolder + "-swapped", { recursive: true, force: true });
    }
  }, 30_000);

  it("rejects a junction component before readiness", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-file-tx-junction-"));
    const outside = mkdtempSync(path.join(os.tmpdir(), "herizon-file-tx-outside-"));
    const junction = path.join(root, "linked");
    symlinkSync(outside, junction, "junction");
    const sourcePath = path.join(junction, "proposal.txt");
    writeFileSync(sourcePath, "outside bytes", "utf8");
    const grant = nativeGrant(
      root, "rename", "linked/proposal.txt", "linked/approved.txt",
      (absolute, kind) => identity(absolute, kind === "directory" && absolute === junction)
    );
    try {
      await expect(startWindowsFileTransactionHelper(grant, {
        readyTimeoutMs: 20_000
      })).rejects.toThrow(/reparse/i);
      expect(readFileSync(sourcePath, "utf8")).toBe("outside bytes");
    } finally {
      rmSync(root, { recursive: true, force: true });
      rmSync(outside, { recursive: true, force: true });
    }
  }, 30_000);
});
