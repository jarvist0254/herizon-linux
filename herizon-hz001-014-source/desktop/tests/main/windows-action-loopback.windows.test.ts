import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { randomBytes } from "node:crypto";
import { createServer } from "node:net";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { GatewayClient } from "../../src/main/gateway-client";
import { WindowsActionService } from "../../src/main/windows-action-service";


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

function startGateway(options: {
  port: number;
  token: string;
  database: string;
  root: string;
}): Promise<ChildProcessWithoutNullStreams> {
  const repository = path.resolve(process.cwd(), "..");
  const child = spawn(
    process.env.PYTHON ?? "python",
    [path.join(repository, "tests", "fixtures", "herizon_action_gateway.py")],
    {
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
        HERIZON_ACTION_ROOT_ID: "project:observer-fixture",
        HERIZON_ACTION_ENABLE_NOTEPAD: "1"
      }
    }
  );
  return new Promise((resolve, reject) => {
    let output = "";
    const timer = setTimeout(() => reject(new Error(`Gateway readiness timeout: ${output}`)), 15_000);
    child.stdout.on("data", (chunk) => {
      output += chunk.toString("utf8");
      if (output.includes("HERIZON_ACTION_GATEWAY_READY")) {
        clearTimeout(timer);
        resolve(child);
      }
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

async function waitForProcessExit(processId: number): Promise<void> {
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    try { process.kill(processId, 0); }
    catch { return; }
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}

suite("real loopback Windows action", () => {
  it("persists a verified open across gateway restart without duplicate launch", async () => {
    const temporary = await mkdtemp(path.join(os.tmpdir(), "herizon-action-"));
    const database = path.join(temporary, "work.sqlite3");
    const root = path.join(temporary, "selected-root");
    const documentName = "herizon-loopback-acceptance.txt";
    await mkdir(root);
    await writeFile(path.join(root, documentName), "initial selected content", "utf8");
    const token = randomBytes(32).toString("hex");
    const port = await freePort();
    let gateway = await startGateway({ port, token, database, root });
    let observedPid: number | null = null;
    try {
      const client = new GatewayClient({
        baseUrl: `http://127.0.0.1:${port}`,
        token,
        allowTestPort: true
      });
      const service = new WindowsActionService(client);
      const inventory = await service.inventory();
      const application = (inventory.applications as Array<Record<string, unknown>>)
        .find((item) => item.app_id === "windows.notepad");
      expect(application?.installed).toBe("OBSERVED");
      await expect(service.select(
        "project:observer-fixture", "../outside.txt"
      )).rejects.toThrow();
      const stale = await service.select("project:observer-fixture", documentName);
      await writeFile(path.join(root, documentName), "changed after selection", "utf8");
      await expect(service.open({
        schema_version: "herizon.action-proposal/v1",
        request_key: "loopback-stale-0001",
        objective: "Refuse a stale selected document",
        requester: { kind: "operator_ui", id: "desktop-main" },
        conversation_id: "conversation-loopback-stale",
        project_id: "project:observer-fixture",
        selection_id: String((stale.selection as Record<string, unknown>).selection_id),
        app_id: "windows.notepad",
        timeout_ms: 10_000
      })).rejects.toThrow(/precondition/i);
      const selected = await service.select(
        "project:observer-fixture", documentName
      );
      const selection = selected.selection as Record<string, unknown>;
      await expect(service.open({
        schema_version: "herizon.action-proposal/v1",
        request_key: "loopback-wrong-app-0001",
        objective: "Refuse an incompatible application",
        requester: { kind: "operator_ui", id: "desktop-main" },
        conversation_id: "conversation-loopback-wrong-app",
        project_id: "project:observer-fixture",
        selection_id: String(selection.selection_id),
        app_id: "windows.adobe-acrobat",
        timeout_ms: 10_000
      })).rejects.toThrow();
      const result = await service.open({
        schema_version: "herizon.action-proposal/v1",
        request_key: "loopback-open-0001",
        objective: "Open the isolated observer fixture in Windows Notepad",
        requester: { kind: "operator_ui", id: "desktop-main" },
        conversation_id: "conversation-loopback-0001",
        project_id: "project:observer-fixture",
        selection_id: String(selection.selection_id),
        app_id: "windows.notepad",
        timeout_ms: 10_000
      });
      expect(result.action.state, JSON.stringify(result.action)).toBe("observed");
      const receipt = result.action.receipt as Record<string, unknown>;
      expect(receipt.verification).toBe("PASS");
      const observation = receipt.observation as Record<string, unknown>;
      observedPid = Number(observation.process_id);
      const taskId = String(result.task.id);
      const actionId = String(result.action.action_id);

      await stopGateway(gateway);
      gateway = await startGateway({ port, token, database, root });
      const reopened = await client.request<Record<string, unknown>>(
        `/v1/goals/${encodeURIComponent(taskId)}/actions/${encodeURIComponent(actionId)}`
      );
      expect(reopened.state).toBe("observed");
      expect((reopened.receipt as Record<string, unknown>).verification).toBe("PASS");
      const replaySelection = await service.select(
        "project:observer-fixture", documentName
      );
      const replay = await service.open({
        schema_version: "herizon.action-proposal/v1",
        request_key: "loopback-open-0001",
        objective: "Open the isolated observer fixture in Windows Notepad",
        requester: { kind: "operator_ui", id: "desktop-main" },
        conversation_id: "conversation-loopback-0001",
        project_id: "project:observer-fixture",
        selection_id: String((replaySelection.selection as Record<string, unknown>).selection_id),
        app_id: "windows.notepad",
        timeout_ms: 10_000
      });
      expect(replay.action.state).toBe("observed");
      expect(
        ((replay.action.receipt as Record<string, unknown>).observation as Record<string, unknown>).process_id
      ).toBe(observedPid);
    } finally {
      await stopGateway(gateway);
      if (observedPid) {
        try { process.kill(observedPid); } catch { /* close only this test's Notepad */ }
        await waitForProcessExit(observedPid);
      }
      await rm(temporary, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
    }
  }, 40_000);
});
