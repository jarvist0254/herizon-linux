import { createHash } from "node:crypto";
import {
  existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync,
  renameSync, statSync, writeFileSync
} from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  executeWindowsFileTransaction, parseFileTransactionExecutionGrant
} from "../../src/main/windows-file-transaction";
import { startWindowsFileTransactionHelper } from "../../src/main/windows-file-transaction-helper";
import { executeWindowsFileUndo } from "../../src/main/windows-file-undo-executor";
import { parseFileUndoExecutionGrant } from "../../src/main/windows-file-undo";
import {
  parseFileTransactionRequest, parseFileUndoRequest
} from "../../src/shared/file-transaction-contracts";

const enabled = process.platform === "win32"
  && process.env.HERIZON_REAL_REPLACE_TEST === "1";
const suite = enabled ? describe : describe.skip;

function fact(file: string) {
  const value = statSync(file, { bigint: true });
  return {
    sha256: createHash("sha256").update(readFileSync(file)).digest("hex"),
    bytes: Number(value.size), mtime_ns: value.mtimeNs.toString(10),
    file_identity: `fs:${value.dev.toString(16)}:${value.ino.toString(16)}`
  };
}

function identity(target: string): string {
  const value = statSync(target, { bigint: true });
  return `fs:${value.dev.toString(16)}:${value.ino.toString(16)}`;
}

function rootGrant(root: string, id: string) {
  const fileIdentity = identity(root);
  return {
    root_id: id, root_path: root,
    root_binding_digest: createHash("sha256").update(JSON.stringify({
      file_identity: fileIdentity, native_path: root.toLowerCase(), root_id: id
    }), "utf8").digest("hex"),
    file_identity: fileIdentity
  };
}

function components(root: string, ref: string, includeLeaf: boolean) {
  const parts = ref.split("/");
  const count = includeLeaf ? parts.length : parts.length - 1;
  return Array.from({ length: count }, (_, index) => {
    const document_ref = parts.slice(0, index + 1).join("/");
    return {
      document_ref, kind: index === parts.length - 1 ? "file" : "directory",
      file_identity: identity(path.join(root, ...parts.slice(0, index + 1)))
    };
  });
}

function applyGrant(options: {
  operation: "copy" | "move" | "rename";
  sourceRoot: string; destinationRoot: string;
  sourceRef: string; destinationRef: string;
}) {
  const sourcePath = path.join(options.sourceRoot, ...options.sourceRef.split("/"));
  const destinationPath = path.join(options.destinationRoot, ...options.destinationRef.split("/"));
  const sameRoot = path.resolve(options.sourceRoot) === path.resolve(options.destinationRoot);
  const sourceRootId = "project:replace-source";
  const destinationRootId = sameRoot ? sourceRootId : "project:replace-destination";
  const sourceRootGrant = rootGrant(options.sourceRoot, sourceRootId);
  const destinationRootGrant = sameRoot
    ? sourceRootGrant : rootGrant(options.destinationRoot, destinationRootId);
  const request = {
    schema_version: "herizon.files.transaction/v1",
    transaction_id: `transaction-replace-${options.operation}-0001`,
    task_id: `task-replace-${options.operation}-0001`,
    request_key: `replace-${options.operation}-0001`, capability_id: "files.transaction",
    requester: { kind: "operator_ui", id: "desktop-main" },
    authority: {
      reference: "authority:gateway-bearer",
      root_ids: sameRoot ? [sourceRootId] : [sourceRootId, destinationRootId],
      effect: "write_files"
    },
    operation: options.operation,
    source: {
      root_id: sourceRootId, root_binding_digest: sourceRootGrant.root_binding_digest,
      document_ref: options.sourceRef,
      selection_id: `selection:replace-${options.operation}-0001`,
      precondition: fact(sourcePath)
    },
    destination: {
      root_id: destinationRootId, root_binding_digest: destinationRootGrant.root_binding_digest,
      document_ref: options.destinationRef, policy: "replace",
      precondition: { kind: "present", file: fact(destinationPath) }
    },
    edit: null, timeout_ms: 30_000
  };
  const parsed = parseFileTransactionRequest(request);
  const roots = [sourceRootGrant, ...(!sameRoot ? [destinationRootGrant] : [])];
  const moveMode = options.operation === "move"
    ? roots[0]!.file_identity.split(":")[1] === roots.at(-1)!.file_identity.split(":")[1]
      ? "atomic" : "saga"
    : null;
  const now = Date.now();
  return parseFileTransactionExecutionGrant({
    schema_version: "herizon.files.execution-grant/v1", request,
    request_digest: parsed.digest, roots, source_path: sourcePath,
    destination_path: destinationPath,
    source_components: components(options.sourceRoot, options.sourceRef, true),
    destination_components: components(options.destinationRoot, options.destinationRef, false),
    move_mode: moveMode, issued_at: new Date(now - 100).toISOString(),
    expires_at: new Date(now + 29_900).toISOString()
  }, { nowMs: now });
}

async function apply(grant: any) {
  const steps: string[] = [];
  const checkpoints: string[] = [];
  const receipt = await executeWindowsFileTransaction(grant, {
    claimExecution: async () => ({
      state: "executing", execution_claimed: true, execution_session: "s".repeat(43)
    }),
    readyStep: async (_g, _s, ordinal) => ({
      state: "ready", permit_claimed: true,
      step_token: String(ordinal % 10).repeat(43)
    }),
    permitStep: async () => ({ state: "running" }),
    recordCheckpoint: async (_g, _s, _t, _o, content) => { checkpoints.push(content); },
    recordStep: async (_g, _s, _t, value) => { steps.push(value.step_kind); },
    recordReceipt: async (_g, _s, value) => value
  });
  return { receipt, steps, checkpoints };
}

async function undo(grant: any, applied: any) {
  const undoRequest = {
    schema_version: "herizon.files.undo/v1",
    undo_id: `undo-${grant.request.transaction_id}`,
    transaction_id: grant.request.transaction_id, task_id: grant.request.task_id,
    request_key: `undo-${grant.request.request_key}`,
    requester: grant.request.requester, authority: grant.request.authority,
    timeout_ms: 30_000
  };
  const parsedUndo = parseFileUndoRequest(undoRequest);
  const raw = {
    schema_version: "herizon.files.undo-execution-grant/v1",
    undo: undoRequest, undo_digest: parsedUndo.digest,
    request: grant.request, request_digest: grant.request_digest,
    applied_receipt: applied, roots: grant.roots,
    source_path: grant.source_path, destination_path: grant.destination_path,
    source_parent_components: grant.source_components.slice(0, -1),
    destination_parent_components: grant.destination_components,
    move_mode: grant.move_mode, issued_at: grant.issued_at, expires_at: grant.expires_at
  };
  const parsed = parseFileUndoExecutionGrant(raw, { nowMs: Date.now() });
  const steps: string[] = [];
  const receipt = await executeWindowsFileUndo(parsed, {
    claimExecution: async () => ({
      state: "undoing", execution_claimed: true, execution_session: "u".repeat(43)
    }),
    readyStep: async (_g, _s, ordinal) => ({
      state: "ready", permit_claimed: true,
      step_token: String((ordinal + 5) % 10).repeat(43)
    }),
    permitStep: async () => ({ state: "running" }),
    recordStep: async (_g, _s, _t, value) => { steps.push(value.step_kind); },
    recordReceipt: async (_g, _s, value) => value
  });
  return { receipt, steps };
}

function residue(root: string): string[] {
  return readdirSync(root, { recursive: true })
    .map((name) => path.join(root, String(name)))
    .filter((name) => path.basename(name).startsWith(".herizon-"));
}

function replaceBackup(destination: string, transactionId: string): string {
  return path.join(
    path.dirname(destination),
    `.herizon-replace-backup-${createHash("sha256")
      .update(transactionId, "utf8").digest("hex").slice(0, 32)}.tmp`
  );
}

function replaceStage(destination: string, transactionId: string): string {
  return path.join(
    path.dirname(destination),
    `.herizon-replace-stage-${createHash("sha256")
      .update(transactionId, "utf8").digest("hex").slice(0, 32)}.tmp`
  );
}

suite("real Windows explicit replace apply and undo", () => {
  for (const operation of ["copy", "move", "rename"] as const) {
    it(`${operation} retains the exact destination object and restores it on undo`, async () => {
      const root = mkdtempSync(path.join(os.tmpdir(), `herizon-replace-${operation}-`));
      mkdirSync(path.join(root, "source")); mkdirSync(path.join(root, "destination"));
      const source = path.join(root, "source", "item.bin");
      const destination = operation === "rename"
        ? path.join(root, "source", "renamed.bin")
        : path.join(root, "destination", "item.bin");
      writeFileSync(source, Buffer.from([0, 1, 2, 3, 255]));
      writeFileSync(destination, Buffer.from([9, 8, 7, 0, 255]));
      const sourceBefore = fact(source); const destinationBefore = fact(destination);
      try {
        const grant = applyGrant({
          operation, sourceRoot: root, destinationRoot: root,
          sourceRef: "source/item.bin",
          destinationRef: operation === "rename" ? "source/renamed.bin" : "destination/item.bin"
        });
        const applied = await apply(grant);
        expect(applied.steps).toContain("park_destination");
        expect(readFileSync(destination)).toEqual(Buffer.from([0, 1, 2, 3, 255]));
        if (operation !== "copy") {
          expect(existsSync(source)).toBe(false);
          expect(fact(destination).file_identity).toBe(sourceBefore.file_identity);
        }
        expect(residue(root)).toEqual([
          replaceBackup(destination, grant.request.transaction_id)
        ]);

        const undone = await undo(grant, applied.receipt);
        expect(undone.receipt.effect_state).toBe("undone");
        expect(readFileSync(destination)).toEqual(Buffer.from([9, 8, 7, 0, 255]));
        expect(fact(destination).file_identity).toBe(destinationBefore.file_identity);
        expect(readFileSync(source)).toEqual(Buffer.from([0, 1, 2, 3, 255]));
        if (operation !== "copy") {
          expect(fact(source).file_identity).toBe(sourceBefore.file_identity);
        }
        expect(residue(root)).toEqual([]);
      } finally { rmSync(root, { recursive: true, force: true }); }
    }, 60_000);
  }

  it("refuses undo after retained destination backup tampering", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-replace-tamper-"));
    mkdirSync(path.join(root, "source")); mkdirSync(path.join(root, "destination"));
    const source = path.join(root, "source", "item.bin");
    const destination = path.join(root, "destination", "item.bin");
    writeFileSync(source, "new"); writeFileSync(destination, "old");
    try {
      const grant = applyGrant({
        operation: "copy", sourceRoot: root, destinationRoot: root,
        sourceRef: "source/item.bin", destinationRef: "destination/item.bin"
      });
      const applied = await apply(grant);
      const backup = replaceBackup(destination, grant.request.transaction_id);
      expect(residue(root)).toEqual([backup]);
      writeFileSync(backup, "hostile");
      await expect(undo(grant, applied.receipt)).resolves.toMatchObject({
        receipt: { effect_state: "undo_conflict", verification: "CONFLICT" }
      });
      expect(readFileSync(destination, "utf8")).toBe("new");
    } finally { rmSync(root, { recursive: true, force: true }); }
  }, 60_000);

  it("preserves a changed copy source while restoring the exact replaced destination", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-replace-copy-source-change-"));
    mkdirSync(path.join(root, "source")); mkdirSync(path.join(root, "destination"));
    const source = path.join(root, "source", "item.bin");
    const destination = path.join(root, "destination", "item.bin");
    writeFileSync(source, "new"); writeFileSync(destination, "old");
    const destinationBefore = fact(destination);
    try {
      const grant = applyGrant({
        operation: "copy", sourceRoot: root, destinationRoot: root,
        sourceRef: "source/item.bin", destinationRef: "destination/item.bin"
      });
      const applied = await apply(grant);
      writeFileSync(source, "newer external source");
      const changedSource = fact(source);

      const undone = await undo(grant, applied.receipt);

      expect(undone.receipt.effect_state).toBe("undone");
      expect(readFileSync(source, "utf8")).toBe("newer external source");
      expect(fact(source)).toEqual(changedSource);
      expect(readFileSync(destination, "utf8")).toBe("old");
      expect(fact(destination).file_identity).toBe(destinationBefore.file_identity);
      expect(residue(root)).toEqual([]);
    } finally { rmSync(root, { recursive: true, force: true }); }
  }, 60_000);

  it("holds source, destination, stage, and parent namespaces against external mutation", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-replace-leases-"));
    mkdirSync(path.join(root, "source")); mkdirSync(path.join(root, "destination"));
    const source = path.join(root, "source", "item.bin");
    const destination = path.join(root, "destination", "item.bin");
    const sourceBytes = Buffer.from("source-exact");
    const destinationBytes = Buffer.from("destination-exact");
    writeFileSync(source, sourceBytes); writeFileSync(destination, destinationBytes);
    let helper: Awaited<ReturnType<typeof startWindowsFileTransactionHelper>> | undefined;
    try {
      const grant = applyGrant({
        operation: "copy", sourceRoot: root, destinationRoot: root,
        sourceRef: "source/item.bin", destinationRef: "destination/item.bin"
      });
      helper = await startWindowsFileTransactionHelper(grant);
      expect(() => writeFileSync(source, "hostile-source")).toThrow();
      expect(() => writeFileSync(destination, "hostile-destination")).toThrow();
      expect(() => renameSync(
        path.join(root, "source"), path.join(root, "source-swapped")
      )).toThrow();
      expect(() => renameSync(
        path.join(root, "destination"), path.join(root, "destination-swapped")
      )).toThrow();
      await helper.runStep(0, "validate_source");
      await helper.runStep(1, "copy_stage");
      expect(() => writeFileSync(
        replaceStage(destination, grant.request.transaction_id), "hostile-stage"
      )).toThrow();
      await helper.close(); helper = undefined;
      expect(readFileSync(source)).toEqual(sourceBytes);
      expect(readFileSync(destination)).toEqual(destinationBytes);
      expect(residue(root)).toEqual([]);
    } finally {
      if (helper) await helper.close().catch(() => undefined);
      rmSync(root, { recursive: true, force: true });
    }
  }, 60_000);

  it("refuses a collision after parking and preserves every exact object", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-replace-publish-collision-"));
    mkdirSync(path.join(root, "source")); mkdirSync(path.join(root, "destination"));
    const source = path.join(root, "source", "item.bin");
    const destination = path.join(root, "destination", "item.bin");
    const sourceBytes = Buffer.from("new-owned-content");
    const destinationBytes = Buffer.from("old-destination-content");
    const hostileBytes = Buffer.from("hostile-collision-content");
    writeFileSync(source, sourceBytes); writeFileSync(destination, destinationBytes);
    let helper: Awaited<ReturnType<typeof startWindowsFileTransactionHelper>> | undefined;
    try {
      const grant = applyGrant({
        operation: "copy", sourceRoot: root, destinationRoot: root,
        sourceRef: "source/item.bin", destinationRef: "destination/item.bin"
      });
      helper = await startWindowsFileTransactionHelper(grant);
      await helper.runStep(0, "validate_source");
      await helper.runStep(1, "copy_stage");
      await helper.runStep(2, "validate_destination");
      await helper.runStep(3, "checkpoint_destination");
      await helper.runStep(4, "park_destination");
      writeFileSync(destination, hostileBytes);
      await expect(helper.runStep(5, "publish_destination")).rejects.toMatchObject({
        mayHaveMutated: true
      });
      await helper.close().catch(() => undefined); helper = undefined;
      expect(readFileSync(source)).toEqual(sourceBytes);
      expect(readFileSync(destination)).toEqual(hostileBytes);
      expect(readFileSync(replaceBackup(destination, grant.request.transaction_id)))
        .toEqual(destinationBytes);
      expect(residue(root)).toEqual([
        replaceBackup(destination, grant.request.transaction_id)
      ]);
    } finally {
      if (helper) await helper.close().catch(() => undefined);
      rmSync(root, { recursive: true, force: true });
    }
  }, 60_000);

  it("restores cross-volume move content and the exact destination identity", async (context) => {
    const sourceBase = path.join(
      process.env.USERPROFILE ?? "C:\\Users\\Default", "AppData", "Local", "Temp"
    );
    const destinationBase = "E:\\tmp";
    if (!existsSync(sourceBase) || !existsSync(destinationBase)) { context.skip(); return; }
    const sourceRoot = mkdtempSync(path.join(sourceBase, "herizon-replace-cross-source-"));
    const destinationRoot = mkdtempSync(path.join(destinationBase, "herizon-replace-cross-destination-"));
    expect(statSync(sourceRoot).dev).not.toBe(statSync(destinationRoot).dev);
    mkdirSync(path.join(sourceRoot, "source"));
    mkdirSync(path.join(destinationRoot, "destination"));
    const source = path.join(sourceRoot, "source", "item.bin");
    const destination = path.join(destinationRoot, "destination", "item.bin");
    const sourceBytes = Buffer.from([0, 17, 34, 51, 255]);
    const destinationBytes = Buffer.from([255, 51, 34, 17, 0]);
    writeFileSync(source, sourceBytes); writeFileSync(destination, destinationBytes);
    const sourceBefore = fact(source); const destinationBefore = fact(destination);
    try {
      const grant = applyGrant({
        operation: "move", sourceRoot, destinationRoot,
        sourceRef: "source/item.bin", destinationRef: "destination/item.bin"
      });
      expect(grant.move_mode).toBe("saga");
      const applied = await apply(grant);
      expect(applied.steps).toEqual([
        "validate_source", "checkpoint_source", "copy_stage",
        "validate_destination", "checkpoint_destination", "park_destination",
        "publish_destination", "remove_source", "verify_postimage"
      ]);
      expect(existsSync(source)).toBe(false);
      expect(readFileSync(destination)).toEqual(sourceBytes);
      expect(residue(destinationRoot)).toEqual([
        replaceBackup(destination, grant.request.transaction_id)
      ]);

      const restored = await undo(grant, applied.receipt);
      expect(restored.steps).toEqual([
        "validate_owned_postimage", "stage_source_restore", "publish_source_restore",
        "park_owned_destination", "restore_destination", "remove_undo_quarantine",
        "verify_restored"
      ]);
      expect(readFileSync(source)).toEqual(sourceBytes);
      expect(fact(source).file_identity).not.toBe(sourceBefore.file_identity);
      expect(readFileSync(destination)).toEqual(destinationBytes);
      expect(fact(destination).file_identity).toBe(destinationBefore.file_identity);
      expect(residue(sourceRoot)).toEqual([]);
      expect(residue(destinationRoot)).toEqual([]);
    } finally {
      rmSync(sourceRoot, { recursive: true, force: true });
      rmSync(destinationRoot, { recursive: true, force: true });
    }
  }, 90_000);
});
