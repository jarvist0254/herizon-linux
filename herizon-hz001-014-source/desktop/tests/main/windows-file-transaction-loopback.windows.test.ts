import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { randomBytes } from "node:crypto";
import { createServer } from "node:net";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { GatewayClient } from "../../src/main/gateway-client";
import { WindowsFileTransactionService } from "../../src/main/windows-file-transaction-service";

const enabled = process.platform === "win32" && process.env.HERIZON_REAL_ACTION_TEST === "1";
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

function startGateway(options: { port: number; token: string; database: string; root: string }): Promise<ChildProcessWithoutNullStreams> {
  const repository = path.resolve(process.cwd(), "..");
  const child = spawn(process.env.PYTHON ?? "python", [
    path.join(repository, "tests", "fixtures", "herizon_action_gateway.py")
  ], {
    cwd: repository, shell: false, windowsHide: true, stdio: ["pipe", "pipe", "pipe"],
    env: {
      ...process.env, PYTHONPATH: repository,
      HERIZON_ACTION_PORT: String(options.port), HERIZON_ACTION_TOKEN: options.token,
      HERIZON_ACTION_DB: options.database, HERIZON_ACTION_ROOT: options.root,
      HERIZON_ACTION_ROOT_ID: "project:observer-fixture"
    }
  });
  return new Promise((resolve, reject) => {
    let output = "";
    const timer = setTimeout(() => reject(new Error(`Gateway readiness timeout: ${output}`)), 15_000);
    child.stdout.on("data", (chunk) => {
      output += chunk.toString("utf8");
      if (output.includes("HERIZON_ACTION_GATEWAY_READY")) { clearTimeout(timer); resolve(child); }
    });
    child.stderr.on("data", (chunk) => { output += chunk.toString("utf8"); });
    child.once("error", reject);
    child.once("close", (code) => reject(new Error(`Gateway exited early (${code}): ${output}`)));
  });
}

async function stopGateway(child: ChildProcessWithoutNullStreams): Promise<void> {
  if (child.exitCode !== null) return;
  child.kill();
  await new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, 3000);
    child.once("close", () => { clearTimeout(timer); resolve(); });
  });
}

suite("real loopback Windows file transaction", () => {
  it("copies, reopens the durable ledger after gateway restart, and restores through undo", async () => {
    const temporary = await mkdtemp(path.join(os.tmpdir(), "herizon-file-loopback-"));
    const root = path.join(temporary, "selected-root");
    const database = path.join(temporary, "work.sqlite3");
    const source = path.join(root, "proposal.txt");
    const destination = path.join(root, "archive", "proposal-copy.txt");
    await mkdir(path.dirname(destination), { recursive: true });
    await writeFile(source, "exact loopback bytes", "utf8");
    const port = await freePort();
    const token = randomBytes(32).toString("hex");
    let gateway = await startGateway({ port, token, database, root });
    try {
      const client = new GatewayClient({ baseUrl: `http://127.0.0.1:${port}`, token, allowTestPort: true });
      let service = new WindowsFileTransactionService(client);
      const prepared = await service.prepare(101, {
        request_key: "loopback-copy-0001", objective: "Copy the exact loopback fixture",
        conversation_id: "conversation-loopback-file-transaction", operation: "copy",
        source: { root_id: "project:observer-fixture", document_ref: "proposal.txt" },
        destination: { root_id: "project:observer-fixture", document_ref: "archive/proposal-copy.txt" },
        timeout_ms: 10_000
      });
      expect(prepared.preview?.steps.map((step) => step.kind)).toEqual([
        "validate_source", "copy_stage", "publish_destination", "verify_postimage"
      ]);
      const applied = await service.execute(101, prepared.preview!.preview_id);
      expect(applied.state).toBe("applied");
      expect(await readFile(destination, "utf8")).toBe("exact loopback bytes");
      expect(await readFile(source, "utf8")).toBe("exact loopback bytes");

      await stopGateway(gateway);
      gateway = await startGateway({ port, token, database, root });
      service = new WindowsFileTransactionService(client);
      const reopened = await service.list(applied.task_id);
      expect(reopened.transactions).toEqual([expect.objectContaining({
        transaction_id: applied.transaction_id, state: "applied", verification: "PASS"
      })]);
      const undo = await service.prepareUndo(101, {
        request_key: "loopback-copy-undo-0001",
        conversation_id: "conversation-loopback-file-transaction",
        task_id: applied.task_id, transaction_id: applied.transaction_id, timeout_ms: 10_000
      });
      expect(undo.preview?.steps.map((step) => step.kind)).toEqual([
        "validate_owned_postimage", "remove_destination", "verify_restored"
      ]);
      const undone = await service.executeUndo(101, undo.preview!.preview_id);
      expect(undone.state).toBe("undone");
      expect(existsSync(destination)).toBe(false);
      expect(await readFile(source, "utf8")).toBe("exact loopback bytes");
      const final = await service.list(applied.task_id);
      expect(final.transactions[0]).toMatchObject({ state: "undone", verification: "PASS" });
    } finally {
      await stopGateway(gateway);
      await rm(temporary, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
    }
  }, 45_000);
});
