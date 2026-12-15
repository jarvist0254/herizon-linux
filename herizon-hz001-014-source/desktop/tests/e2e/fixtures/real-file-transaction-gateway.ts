import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { randomBytes } from "node:crypto";
import { realpath, stat } from "node:fs/promises";
import { createServer } from "node:net";
import path from "node:path";

const SAFE_GATEWAY_ENVIRONMENT_KEYS = new Set([
  "APPDATA", "COMSPEC", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA",
  "NUMBER_OF_PROCESSORS", "OS", "PATH", "PATHEXT", "PROCESSOR_ARCHITECTURE",
  "PROCESSOR_IDENTIFIER", "PROCESSOR_LEVEL", "PROCESSOR_REVISION", "PROGRAMDATA",
  "SYSTEMROOT", "TEMP", "TMP", "USERPROFILE", "WINDIR"
]);

export interface RealFileTransactionGateway {
  readonly port: number;
  readonly token: string;
  close(): Promise<void>;
}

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

export function isSafeInheritedGatewayEnvironmentKey(key: string): boolean {
  return typeof key === "string" && SAFE_GATEWAY_ENVIRONMENT_KEYS.has(key.toLocaleUpperCase("en-US"));
}

function gatewayEnvironment(): Record<string, string> {
  return Object.fromEntries(Object.entries(process.env).filter((entry): entry is [string, string] =>
    typeof entry[1] === "string" && isSafeInheritedGatewayEnvironmentKey(entry[0])
  ));
}

async function waitForClose(child: ChildProcessWithoutNullStreams, timeoutMs: number): Promise<boolean> {
  if (child.exitCode !== null) return true;
  return new Promise((resolve) => {
    const closed = () => { clearTimeout(timer); resolve(true); };
    const timer = setTimeout(() => {
      child.off("close", closed);
      resolve(child.exitCode !== null);
    }, timeoutMs);
    child.once("close", closed);
  });
}

async function stop(child: ChildProcessWithoutNullStreams): Promise<void> {
  if (child.exitCode !== null) return;
  child.kill();
  if (await waitForClose(child, 3_000)) return;
  if (!Number.isInteger(child.pid) || child.pid! <= 0) {
    throw new Error("Gateway process did not expose a PID for bounded cleanup");
  }
  await new Promise<void>((resolve, reject) => {
    const killer = spawn("taskkill.exe", ["/PID", String(child.pid), "/T", "/F"], {
      shell: false,
      windowsHide: true,
      stdio: "ignore",
      env: gatewayEnvironment()
    });
    const timer = setTimeout(() => {
      killer.kill();
      reject(new Error("Timed out terminating the isolated gateway process tree"));
    }, 5_000);
    killer.once("error", (error) => { clearTimeout(timer); reject(error); });
    killer.once("close", () => { clearTimeout(timer); resolve(); });
  });
  if (!(await waitForClose(child, 3_000))) {
    throw new Error("Isolated gateway process tree remained alive after bounded cleanup");
  }
}

async function closeGateway(
  child: ChildProcessWithoutNullStreams,
  port: number,
  token: string
): Promise<void> {
  if (child.exitCode !== null) return;
  try {
    const response = await fetch(`http://127.0.0.1:${port}/__fixture/shutdown`, {
      method: "POST",
      headers: { authorization: `Bearer ${token}`, connection: "close" }
    });
    if (!response.ok) throw new Error(`Gateway shutdown returned HTTP ${response.status}`);
    await response.arrayBuffer();
    if (await waitForClose(child, 5_000)) return;
  } catch {
    // The exact spawned child remains the only fallback target.
  }
  await stop(child);
}

export async function startRealFileTransactionGateway(options: {
  readonly database: string;
  readonly root: string;
  readonly secondaryRoot?: string;
  readonly secondaryRootId?: string;
}): Promise<RealFileTransactionGateway> {
  if (process.platform !== "win32") throw new Error("The real file transaction fixture requires Windows");
  if ((options.secondaryRoot === undefined) !== (options.secondaryRootId === undefined)) {
    throw new Error("Secondary gateway root and ID must be provided together");
  }
  if (!path.isAbsolute(options.database) || !path.isAbsolute(options.root)) {
    throw new Error("Gateway database and primary root must be absolute paths");
  }
  if (options.secondaryRoot !== undefined && !path.isAbsolute(options.secondaryRoot)) {
    throw new Error("Secondary gateway root must be an absolute path");
  }
  if (
    options.secondaryRootId !== undefined
    && options.secondaryRootId !== "project:cross-volume-fixture"
  ) {
    throw new Error("Secondary gateway root ID must be the explicit cross-volume fixture");
  }
  const repository = path.resolve(process.cwd(), "..");
  const primaryRoot = await realpath(options.root);
  if (!(await stat(primaryRoot)).isDirectory()) throw new Error("Primary gateway root must be a directory");
  const database = path.resolve(options.database);
  if (path.dirname(database).toLocaleLowerCase("en-US") !== path.dirname(primaryRoot).toLocaleLowerCase("en-US")) {
    throw new Error("Gateway database must be a sibling of the primary fixture root");
  }
  const secondaryRoot = options.secondaryRoot === undefined ? undefined : await realpath(options.secondaryRoot);
  if (secondaryRoot !== undefined) {
    if (!(await stat(secondaryRoot)).isDirectory()) throw new Error("Secondary gateway root must be a directory");
    if (secondaryRoot.toLocaleLowerCase("en-US") === primaryRoot.toLocaleLowerCase("en-US")) {
      throw new Error("Secondary gateway root must be distinct");
    }
  }
  let port = await freePort();
  while (port === 8077) port = await freePort();
  const token = randomBytes(32).toString("hex");
  const child = spawn(process.env.PYTHON ?? "python", [
    path.join(repository, "tests", "fixtures", "herizon_action_gateway.py")
  ], {
    cwd: repository,
    shell: false,
    windowsHide: true,
    stdio: ["pipe", "pipe", "pipe"],
    env: {
      ...gatewayEnvironment(),
      PYTHONUTF8: "1",
      PYTHONIOENCODING: "utf-8",
      PYTHONPATH: repository,
      HERIZON_ACTION_PORT: String(port),
      HERIZON_ACTION_TOKEN: token,
      HERIZON_ACTION_DB: database,
      HERIZON_ACTION_ROOT: primaryRoot,
      HERIZON_ACTION_ROOT_ID: "project:observer-fixture",
      ...(secondaryRoot === undefined ? {} : {
        HERIZON_ACTION_SECONDARY_ROOT: secondaryRoot,
        HERIZON_ACTION_SECONDARY_ROOT_ID: options.secondaryRootId!
      })
    }
  });
  try {
    await new Promise<void>((resolve, reject) => {
      let output = "";
      const timer = setTimeout(() => reject(new Error(`Gateway readiness timeout: ${output}`)), 15_000);
      const record = (chunk: Buffer) => {
        output = `${output}${chunk.toString("utf8")}`.slice(-65_536);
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
  } catch (error) {
    await stop(child);
    throw error;
  }
  return { port, token, close: () => closeGateway(child, port, token) };
}
