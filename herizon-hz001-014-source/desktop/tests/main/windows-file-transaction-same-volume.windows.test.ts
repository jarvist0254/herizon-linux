import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { randomBytes } from "node:crypto";
import { createServer } from "node:net";
import { existsSync, type BigIntStats } from "node:fs";
import { mkdir, mkdtemp, readFile, readdir, rm, stat, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { GatewayClient } from "../../src/main/gateway-client";
import { WindowsFileTransactionService } from "../../src/main/windows-file-transaction-service";

const enabled = process.platform === "win32"
  && process.env.HERIZON_REAL_SAME_VOLUME_MOVE_TEST === "1";
const suite = enabled ? describe : describe.skip;

async function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      server.close((error) => error ? reject(error) : resolve(port));
    });
  });
}

async function stopGateway(child: ChildProcessWithoutNullStreams | undefined): Promise<void> {
  if (!child || child.exitCode !== null) return;
  child.kill();
  await new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, 3_000);
    child.once("close", () => { clearTimeout(timer); resolve(); });
  });
}

async function startGateway(options: {
  port: number;
  token: string;
  database: string;
  root: string;
}): Promise<ChildProcessWithoutNullStreams> {
  const repository = path.resolve(process.cwd(), "..");
  const child = spawn(process.env.PYTHON ?? "python", [
    path.join(repository, "tests", "fixtures", "herizon_action_gateway.py")
  ], {
    cwd: repository,
    shell: false,
    windowsHide: true,
    stdio: ["pipe", "pipe", "pipe"],
    env: {
      ...process.env,
      PYTHONPATH: repository,
      HERIZON_ACTION_PORT: String(options.port),
      HERIZON_ACTION_TOKEN: options.token,
      HERIZON_ACTION_DB: options.database,
      HERIZON_ACTION_ROOT: options.root,
      HERIZON_ACTION_ROOT_ID: "project:observer-fixture"
    }
  });
  try {
    await new Promise<void>((resolve, reject) => {
      let output = "";
      const timer = setTimeout(() => reject(new Error(`Gateway readiness timeout: ${output}`)), 15_000);
      const record = (chunk: Buffer) => {
        output += chunk.toString("utf8");
        if (output.includes("HERIZON_ACTION_GATEWAY_READY")) {
          clearTimeout(timer);
          resolve();
        }
      };
      child.stdout.on("data", record);
      child.stderr.on("data", record);
      child.once("error", (error) => { clearTimeout(timer); reject(error); });
      child.once("close", (code) => {
        clearTimeout(timer);
        reject(new Error(`Gateway exited before acceptance completed (${code}): ${output}`));
      });
    });
    return child;
  } catch (error) {
    await stopGateway(child);
    throw error;
  }
}

type DurableStep = Readonly<{
  ordinal: number;
  kind: string;
  state: string;
  receipt: null | Readonly<{ ordinal: number; step_kind: string; verification: string }>;
}>;

type DurableTransaction = Readonly<{
  steps: readonly DurableStep[];
  undo_steps: readonly DurableStep[];
}>;

function identity(value: BigIntStats): string {
  return `${value.dev}:${value.ino}`;
}

async function hasTemporaryResidue(root: string): Promise<boolean> {
  const pending = [root];
  while (pending.length > 0) {
    const directory = pending.pop()!;
    for (const entry of await readdir(directory, { withFileTypes: true })) {
      if (entry.name.startsWith(".herizon-")) return true;
      if (entry.isDirectory()) pending.push(path.join(directory, entry.name));
    }
  }
  return false;
}

suite("real authenticated same-volume Windows move", () => {
  it("atomically renames and restores the same file identity", async () => {
    const temporary = await mkdtemp(path.join(os.tmpdir(), "herizon-same-volume-move-"));
    const root = path.join(temporary, "selected-root");
    const sourceParent = path.join(root, "drafts");
    const destinationParent = path.join(root, "archive");
    const sourcePath = path.join(sourceParent, "proposal.bin");
    const destinationPath = path.join(destinationParent, "proposal-final.bin");
    const database = path.join(temporary, "work.sqlite3");
    const exactBytes = Buffer.from([0x48, 0x5a, 0x30, 0x31, 0x35, 0x0d, 0x0a, 0x00, 0xff, 0x7f]);
    let gateway: ChildProcessWithoutNullStreams | undefined;
    await mkdir(sourceParent, { recursive: true });
    await mkdir(destinationParent, { recursive: true });
    await writeFile(sourcePath, exactBytes);
    const sourceParentStat = await stat(sourceParent, { bigint: true });
    const destinationParentStat = await stat(destinationParent, { bigint: true });
    expect(sourceParentStat.dev).toBe(destinationParentStat.dev);
    const originalSource = await stat(sourcePath, { bigint: true });
    const port = await freePort();
    const token = randomBytes(32).toString("hex");

    try {
      gateway = await startGateway({ port, token, database, root });
      const unauthorized = await fetch(`http://127.0.0.1:${port}/v1/goals/actions/inventory`);
      expect(unauthorized.status).toBe(401);
      const client = new GatewayClient({
        baseUrl: `http://127.0.0.1:${port}`,
        token,
        allowTestPort: true
      });
      const service = new WindowsFileTransactionService(client);
      const prepared = await service.prepare(811, {
        request_key: "same-volume-move-apply-0001",
        objective: "Atomically rename exact disposable bytes in one volume",
        conversation_id: "conversation-loopback-file-transaction",
        operation: "move",
        source: { root_id: "project:observer-fixture", document_ref: "drafts/proposal.bin" },
        destination: { root_id: "project:observer-fixture", document_ref: "archive/proposal-final.bin" },
        timeout_ms: 30_000
      });
      const applyPreviewId = prepared.preview!.preview_id;
      expect(prepared.preview?.steps.map((step) => step.kind)).toEqual([
        "validate_source", "checkpoint_source", "rename_source", "verify_postimage"
      ]);

      const applied = await service.execute(811, applyPreviewId);
      expect(applied).toMatchObject({ state: "applied", verification: "PASS", operation: "move" });
      await expect(service.execute(811, applyPreviewId)).rejects.toThrow(/unavailable|reused/i);
      expect(existsSync(sourcePath)).toBe(false);
      expect(Buffer.compare(await readFile(destinationPath), exactBytes)).toBe(0);
      const movedDestination = await stat(destinationPath, { bigint: true });
      expect(identity(movedDestination)).toBe(identity(originalSource));
      expect(await hasTemporaryResidue(root)).toBe(false);

      const route = `/v1/goals/${encodeURIComponent(applied.task_id)}`
        + `/file-transactions/${encodeURIComponent(applied.transaction_id)}`;
      const afterApply = await client.request<DurableTransaction>(route);
      expect(afterApply.steps.map((step) => step.kind)).toEqual([
        "validate_source", "checkpoint_source", "rename_source", "verify_postimage"
      ]);
      expect(afterApply.steps.map((step) => step.state)).toEqual(Array(4).fill("applied"));
      expect(afterApply.steps.map((step) => step.receipt?.step_kind)).toEqual(
        afterApply.steps.map((step) => step.kind)
      );

      const preparedUndo = await service.prepareUndo(811, {
        request_key: "same-volume-move-undo-0001",
        conversation_id: "conversation-loopback-file-transaction",
        task_id: applied.task_id,
        transaction_id: applied.transaction_id,
        timeout_ms: 30_000
      });
      const undoPreviewId = preparedUndo.preview!.preview_id;
      expect(preparedUndo.preview?.steps.map((step) => step.kind)).toEqual([
        "validate_owned_postimage", "restore_source", "verify_restored"
      ]);

      const undone = await service.executeUndo(811, undoPreviewId);
      expect(undone).toMatchObject({ state: "undone", verification: "PASS", operation: "move" });
      await expect(service.executeUndo(811, undoPreviewId)).rejects.toThrow(/unavailable|reused/i);
      expect(existsSync(destinationPath)).toBe(false);
      expect(Buffer.compare(await readFile(sourcePath), exactBytes)).toBe(0);
      expect(identity(await stat(sourcePath, { bigint: true }))).toBe(identity(originalSource));
      expect(await hasTemporaryResidue(root)).toBe(false);

      const afterUndo = await client.request<DurableTransaction>(route);
      expect(afterUndo.undo_steps.map((step) => step.kind)).toEqual([
        "validate_owned_postimage", "restore_source", "verify_restored"
      ]);
      expect(afterUndo.undo_steps.map((step) => step.state)).toEqual(Array(3).fill("applied"));
      expect(afterUndo.undo_steps.map((step) => step.receipt?.step_kind)).toEqual(
        afterUndo.undo_steps.map((step) => step.kind)
      );
    } finally {
      await stopGateway(gateway);
      await rm(temporary, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
      expect(existsSync(temporary)).toBe(false);
    }
  }, 60_000);
});
