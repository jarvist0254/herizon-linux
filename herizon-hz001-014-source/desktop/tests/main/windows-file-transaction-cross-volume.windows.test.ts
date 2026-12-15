import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { createServer } from "node:net";
import { existsSync, statSync, type BigIntStats } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { GatewayClient } from "../../src/main/gateway-client";
import { WindowsFileTransactionService } from "../../src/main/windows-file-transaction-service";

const SOURCE_ROOT_ID = "known-folder:desktop";
const DESTINATION_ROOT_ID = "project:cross-volume-destination";
const CONVERSATION_ID = "conversation-cross-volume-move";
const cTempBase = path.join(process.env.USERPROFILE ?? "C:\\Users\\Default", "AppData", "Local", "Temp");
const eTempBase = "E:\\tmp";

function crossVolumeRootsAvailable(): boolean {
  if (process.platform !== "win32" || process.env.HERIZON_REAL_CROSS_VOLUME_MOVE_TEST !== "1") return false;
  try {
    const cRoot = path.parse(path.resolve(cTempBase)).root.toLowerCase();
    const eRoot = path.parse(path.resolve(eTempBase)).root.toLowerCase();
    return cRoot === "c:\\" && eRoot === "e:\\"
      && existsSync(cTempBase) && existsSync(eTempBase)
      && statSync(cTempBase, { bigint: true }).dev !== statSync(eTempBase, { bigint: true }).dev;
  } catch {
    return false;
  }
}

const suite = crossVolumeRootsAvailable() ? describe : describe.skip;

const GATEWAY_SCRIPT = String.raw`
from __future__ import annotations
import os
from pathlib import Path
from types import SimpleNamespace
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import uvicorn
from li.capabilities.action_runtime import AUTHORITY_REFERENCE, WindowsActionRuntime, build_windows_binding_registry
from li.work_store import WorkStore
from server.work_api import work_router

source_root = Path(os.environ["HERIZON_CROSS_VOLUME_SOURCE_ROOT"]).resolve(strict=True)
destination_root = Path(os.environ["HERIZON_CROSS_VOLUME_DESTINATION_ROOT"]).resolve(strict=True)
token = os.environ["HERIZON_CROSS_VOLUME_TOKEN"]
port = int(os.environ["HERIZON_CROSS_VOLUME_PORT"])
store = WorkStore(Path(os.environ["HERIZON_CROSS_VOLUME_DB"]))
bindings = build_windows_binding_registry(
    projects=[SimpleNamespace(
        id="project:cross-volume-destination",
        name="Disposable E volume",
        root=str(destination_root),
    )],
    desktop_resolver=lambda: source_root,
)
runtime = WindowsActionRuntime(
    store=store,
    bindings=bindings,
    conversation_project_lookup=lambda conversation_id: (
        conversation_id == "conversation-cross-volume-move",
        "project:cross-volume-destination",
    ),
)

class Engine:
    def __init__(self):
        self.store = store

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

@app.on_event("startup")
async def ready_marker():
    print("HERIZON_CROSS_VOLUME_GATEWAY_READY", flush=True)

@app.middleware("http")
async def bearer_only(request: Request, call_next):
    if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
        return JSONResponse({"detail": "loopback required"}, status_code=400)
    if request.headers.get("authorization") != f"Bearer {token}":
        return JSONResponse({"detail": "authentication required"}, status_code=401)
    return await call_next(request)

app.include_router(work_router(
    lambda: Engine(),
    action_service_provider=lambda: runtime.service,
    file_transaction_service_provider=lambda: runtime.file_transactions,
    file_undo_service_provider=lambda: runtime.file_undos,
    file_checkpoint_service_provider=lambda: runtime.file_checkpoints,
    file_reconciliation_service_provider=lambda: runtime.file_reconciliation,
    action_authority_reference=AUTHORITY_REFERENCE,
))

uvicorn.run(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
`;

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
  sourceRoot: string;
  destinationRoot: string;
}): Promise<ChildProcessWithoutNullStreams> {
  const repository = path.resolve(process.cwd(), "..");
  const child = spawn(process.env.PYTHON ?? "python", ["-c", GATEWAY_SCRIPT], {
    cwd: repository,
    shell: false,
    windowsHide: true,
    stdio: ["pipe", "pipe", "pipe"],
    env: {
      ...process.env,
      PYTHONPATH: repository,
      HERIZON_CROSS_VOLUME_PORT: String(options.port),
      HERIZON_CROSS_VOLUME_TOKEN: options.token,
      HERIZON_CROSS_VOLUME_DB: options.database,
      HERIZON_CROSS_VOLUME_SOURCE_ROOT: options.sourceRoot,
      HERIZON_CROSS_VOLUME_DESTINATION_ROOT: options.destinationRoot
    }
  });
  try {
    await new Promise<void>((resolve, reject) => {
      let output = "";
      const timer = setTimeout(() => reject(new Error(`Gateway readiness timeout: ${output}`)), 15_000);
      const record = (chunk: Buffer) => {
        output += chunk.toString("utf8");
        if (output.includes("HERIZON_CROSS_VOLUME_GATEWAY_READY")) {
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

function fileIdentity(value: BigIntStats): string {
  return `${value.dev}:${value.ino}`;
}

suite("real authenticated cross-volume Windows move", () => {
  it("moves from C: to E: and restores onto C: with a new identity through five-step undo", async () => {
    const controllerRoot = await mkdtemp(path.join(cTempBase, "herizon-cross-volume-controller-"));
    const sourceRoot = path.join(controllerRoot, "source-root");
    const destinationRoot = await mkdtemp(path.join(eTempBase, "herizon-cross-volume-destination-"));
    const database = path.join(controllerRoot, "work.sqlite3");
    const sourcePath = path.join(sourceRoot, "proposal.bin");
    const destinationPath = path.join(destinationRoot, "archive", "proposal.bin");
    const exactBytes = Buffer.from([0x48, 0x5a, 0x30, 0x31, 0x35, 0x0d, 0x0a, 0x00, 0xff, 0x7f]);
    let gateway: ChildProcessWithoutNullStreams | undefined;
    await mkdir(sourceRoot, { recursive: true });
    await mkdir(path.dirname(destinationPath), { recursive: true });
    await writeFile(sourcePath, exactBytes);
    const sourceRootStat = await stat(sourceRoot, { bigint: true });
    const destinationRootStat = await stat(destinationRoot, { bigint: true });
    expect(sourceRootStat.dev).not.toBe(destinationRootStat.dev);
    const originalSource = await stat(sourcePath, { bigint: true });
    const port = await freePort();
    const token = "cross-volume-native-test-token-000000000000";

    try {
      gateway = await startGateway({ port, token, database, sourceRoot, destinationRoot });
      const client = new GatewayClient({
        baseUrl: `http://127.0.0.1:${port}`,
        token,
        allowTestPort: true
      });
      const service = new WindowsFileTransactionService(client);
      const prepared = await service.prepare(701, {
        request_key: "cross-volume-move-apply-0001",
        objective: "Move exact disposable bytes from C to E",
        conversation_id: CONVERSATION_ID,
        operation: "move",
        source: { root_id: SOURCE_ROOT_ID, document_ref: "proposal.bin" },
        destination: { root_id: DESTINATION_ROOT_ID, document_ref: "archive/proposal.bin" },
        timeout_ms: 30_000
      });
      expect(prepared.preview?.steps.map((step) => step.kind)).toEqual([
        "validate_source", "checkpoint_source", "copy_stage",
        "publish_destination", "remove_source", "verify_postimage"
      ]);

      const applied = await service.execute(701, prepared.preview!.preview_id);
      expect(applied).toMatchObject({ state: "applied", verification: "PASS", operation: "move" });
      expect(existsSync(sourcePath)).toBe(false);
      expect(Buffer.compare(await readFile(destinationPath), exactBytes)).toBe(0);
      const appliedDestination = await stat(destinationPath, { bigint: true });
      expect(appliedDestination.dev).toBe(destinationRootStat.dev);
      expect(fileIdentity(appliedDestination)).not.toBe(fileIdentity(originalSource));

      const route = `/v1/goals/${encodeURIComponent(applied.task_id)}`
        + `/file-transactions/${encodeURIComponent(applied.transaction_id)}`;
      const afterApply = await client.request<DurableTransaction>(route);
      expect(afterApply.steps.map((step) => step.kind)).toEqual([
        "validate_source", "checkpoint_source", "copy_stage",
        "publish_destination", "remove_source", "verify_postimage"
      ]);
      expect(afterApply.steps.map((step) => step.state)).toEqual(Array(6).fill("applied"));
      expect(afterApply.steps.map((step) => step.receipt?.step_kind)).toEqual(
        afterApply.steps.map((step) => step.kind)
      );

      const preparedUndo = await service.prepareUndo(701, {
        request_key: "cross-volume-move-undo-0001",
        conversation_id: CONVERSATION_ID,
        task_id: applied.task_id,
        transaction_id: applied.transaction_id,
        timeout_ms: 30_000
      });
      expect(preparedUndo.preview?.steps.map((step) => step.kind)).toEqual([
        "validate_owned_postimage", "stage_source_restore", "publish_source_restore",
        "remove_owned_destination", "verify_restored"
      ]);

      const undone = await service.executeUndo(701, preparedUndo.preview!.preview_id);
      expect(undone).toMatchObject({ state: "undone", verification: "PASS", operation: "move" });
      expect(existsSync(destinationPath)).toBe(false);
      expect(Buffer.compare(await readFile(sourcePath), exactBytes)).toBe(0);
      const restoredSource = await stat(sourcePath, { bigint: true });
      expect(restoredSource.dev).toBe(sourceRootStat.dev);
      expect(fileIdentity(restoredSource)).not.toBe(fileIdentity(originalSource));
      expect(fileIdentity(restoredSource)).not.toBe(fileIdentity(appliedDestination));

      const afterUndo = await client.request<DurableTransaction>(route);
      expect(afterUndo.undo_steps.map((step) => step.kind)).toEqual([
        "validate_owned_postimage", "stage_source_restore", "publish_source_restore",
        "remove_owned_destination", "verify_restored"
      ]);
      expect(afterUndo.undo_steps.map((step) => step.state)).toEqual(Array(5).fill("applied"));
      expect(afterUndo.undo_steps.map((step) => step.receipt?.step_kind)).toEqual(
        afterUndo.undo_steps.map((step) => step.kind)
      );
      const final = await service.list(applied.task_id);
      expect(final.transactions).toEqual([
        expect.objectContaining({ transaction_id: applied.transaction_id, state: "undone", verification: "PASS" })
      ]);
    } finally {
      await stopGateway(gateway);
      await rm(controllerRoot, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
      await rm(destinationRoot, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
      expect(existsSync(controllerRoot)).toBe(false);
      expect(existsSync(destinationRoot)).toBe(false);
    }
  }, 60_000);
});
