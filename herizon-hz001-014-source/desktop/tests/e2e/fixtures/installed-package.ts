import { spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { createReadStream } from "node:fs";
import {
  access,
  mkdir,
  readFile,
  realpath,
  rm,
  stat,
  writeFile
} from "node:fs/promises";
import path from "node:path";

const PRODUCTION_GUID = "07deaee8-242b-58e1-8ee8-b302605680bf";
const DISPOSABLE_GUID = "a62d3832-482e-5e63-8508-ecde2152b718";
const PRODUCTION_EXECUTABLE = "Local Intelligence.exe";
const PRODUCTION_SHORTCUT = "Local Intelligence.lnk";
const DISPOSABLE_EXECUTABLE = "Local Intelligence Disposable Acceptance.exe";
const DISPOSABLE_UNINSTALLER = "Uninstall Local Intelligence Disposable Acceptance.exe";
const DISPOSABLE_SHORTCUT = "Local Intelligence Disposable Acceptance.lnk";
const RUN_PREFIX = "run-";
const PROCESS_TIMEOUT_MS = 60_000;
const CLEANUP_TIMEOUT_MS = 30_000;

type RegistryHive = "HKCU" | "HKLM";
type RegistryView = "32" | "64";

export interface RegistryEntrySnapshot {
  readonly hive: RegistryHive;
  readonly view: RegistryView;
  readonly key: string;
  readonly exists: boolean;
  readonly digest: string | null;
  readonly raw: string;
}

interface FileSnapshot {
  readonly path: string;
  readonly exists: boolean;
  readonly realPath?: string;
  readonly size?: number;
  readonly modifiedMs?: number;
  readonly createdMs?: number;
  readonly device?: number;
  readonly inode?: number;
  readonly sha256?: string;
}

export interface ProcessSnapshot {
  readonly pid: number;
  readonly parentPid: number;
  readonly created: string;
  readonly executablePath: string;
  readonly name: string;
}

interface KnownFolders {
  readonly userDesktop: string;
  readonly userPrograms: string;
  readonly commonDesktop: string;
  readonly commonPrograms: string;
  readonly roamingAppData: string;
}

interface CommandRecord {
  readonly executable: string;
  readonly arguments: readonly string[];
  readonly exitCode: number;
  readonly stdout: string;
  readonly stderr: string;
}

interface AcceptanceEvidence {
  status: "running" | "passed" | "failed";
  startedAt: string;
  finishedAt?: string;
  runRoot: string;
  installer?: FileSnapshot;
  installedExecutable?: FileSnapshot;
  productionUserData: { status: "NOT_CHECKED"; path: string } | null;
  registry: {
    before?: readonly RegistryEntrySnapshot[];
    afterInstall?: readonly RegistryEntrySnapshot[];
    afterCleanup?: readonly RegistryEntrySnapshot[];
  };
  production: {
    executableBefore: readonly FileSnapshot[];
    executableAfter: readonly FileSnapshot[];
    processBefore: readonly ProcessSnapshot[];
    processAfter: readonly ProcessSnapshot[];
    shortcutBefore: readonly FileSnapshot[];
    shortcutAfter: readonly FileSnapshot[];
  };
  commands: CommandRecord[];
  cleanup: string[];
  errors: string[];
}

export interface InstalledPackageContext {
  readonly runRoot: string;
  readonly installDirectory: string;
  readonly installedExecutable: string;
  readonly userData: string;
  readonly transactionRoot: string;
  readonly database: string;
  readonly evidencePath: string;
  electronEnvironment(gateway: { readonly port: number; readonly token: string }): Readonly<Record<string, string>>;
  registerApplicationProcess(pid: number): Promise<void>;
}

export interface InstalledPackageOptions {
  readonly installerPath: string;
  readonly evidenceBase?: string;
}

interface RunLayout {
  readonly runRoot: string;
  readonly installDirectory: string;
  readonly installedExecutable: string;
  readonly uninstaller: string;
  readonly userData: string;
  readonly transactionRoot: string;
  readonly database: string;
  readonly evidencePath: string;
}

interface ProcessResult {
  readonly exitCode: number;
  readonly stdout: string;
  readonly stderr: string;
}

function windowsPath(value: string): string {
  return path.resolve(value).replaceAll("/", "\\").toLocaleLowerCase("en-US");
}

function sameWindowsPath(left: string, right: string): boolean {
  return windowsPath(left) === windowsPath(right);
}

export function assertPathInsideRunRoot(runRoot: string, candidate: string, allowRoot = false): string {
  const resolvedRoot = path.resolve(runRoot);
  const resolvedCandidate = path.resolve(candidate);
  const relative = path.relative(resolvedRoot, resolvedCandidate);
  if ((!allowRoot && relative === "") || relative.startsWith("..") || path.isAbsolute(relative)) {
    throw new Error(`Refused path outside the disposable run root: ${resolvedCandidate}`);
  }
  return resolvedCandidate;
}

export function installerArguments(installDirectory: string): readonly string[] {
  if (/\s/.test(installDirectory)) {
    throw new Error("The disposable NSIS install directory must not contain whitespace");
  }
  return Object.freeze(["/S", "/currentuser", `/D=${installDirectory}`]);
}

export function isSafeInheritedElectronEnvironmentKey(key: string): boolean {
  if (typeof key !== "string" || key === "") return false;
  return !key.startsWith("LOCAL_INTELLIGENCE_")
    && key !== "LOCAL_AI_FARM_GATEWAY_TOKEN_PATH"
    && !key.startsWith("HERIZON_ACTION_")
    && !/(?:TOKEN|KEY|SECRET|PASSWORD|CREDENTIAL|COOKIE|AUTH|BAILIAN|GEMINI|OPENAI|ANTHROPIC|GROK|GOOGLE)/i.test(key);
}

export function parseQuietUninstallString(value: string): {
  readonly executable: string;
  readonly arguments: readonly ["/currentuser", "/S"];
} {
  const match = /^"([^"]+)"\s+(\/currentuser)\s+(\/S)$/i.exec(value.trim());
  if (!match?.[1]) throw new Error("Refused malformed QuietUninstallString");
  return Object.freeze({
    executable: match[1],
    arguments: Object.freeze(["/currentuser", "/S"] as const)
  });
}

function errorText(error: unknown): string {
  return error instanceof Error ? `${error.name}: ${error.message}` : String(error);
}

function sha256Text(value: string): string {
  return createHash("sha256").update(value, "utf8").digest("hex");
}

async function sha256File(filePath: string): Promise<string> {
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(filePath)) hash.update(chunk);
  return hash.digest("hex");
}

async function exists(filePath: string): Promise<boolean> {
  try {
    await access(filePath);
    return true;
  } catch {
    return false;
  }
}

async function snapshotFile(filePath: string): Promise<FileSnapshot> {
  try {
    const [metadata, canonical, sha256] = await Promise.all([
      stat(filePath),
      realpath(filePath),
      sha256File(filePath)
    ]);
    return Object.freeze({
      path: path.resolve(filePath),
      exists: true,
      realPath: canonical,
      size: metadata.size,
      modifiedMs: metadata.mtimeMs,
      createdMs: metadata.birthtimeMs,
      device: metadata.dev,
      inode: metadata.ino,
      sha256
    });
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (code === "ENOENT") return Object.freeze({ path: path.resolve(filePath), exists: false });
    throw error;
  }
}

async function runProcess(
  executable: string,
  arguments_: readonly string[],
  options: { readonly timeoutMs?: number; readonly acceptedExitCodes?: readonly number[] } = {}
): Promise<ProcessResult> {
  return new Promise((resolve, reject) => {
    const child = spawn(executable, [...arguments_], {
      shell: false,
      windowsHide: true,
      stdio: ["ignore", "pipe", "pipe"]
    });
    let stdout = "";
    let stderr = "";
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error(`Timed out waiting for ${path.basename(executable)}`));
    }, options.timeoutMs ?? PROCESS_TIMEOUT_MS);
    child.stdout.on("data", (chunk: Buffer) => { stdout += chunk.toString("utf8"); });
    child.stderr.on("data", (chunk: Buffer) => { stderr += chunk.toString("utf8"); });
    child.once("error", (error) => {
      clearTimeout(timer);
      reject(error);
    });
    child.once("close", (code) => {
      clearTimeout(timer);
      const exitCode = code ?? -1;
      const accepted = options.acceptedExitCodes ?? [0];
      if (!accepted.includes(exitCode)) {
        reject(new Error(`${path.basename(executable)} exited ${exitCode}: ${stderr || stdout}`));
        return;
      }
      resolve({ exitCode, stdout, stderr });
    });
  });
}

function registryKey(guid: string, uninstall: boolean): string {
  return uninstall
    ? `Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${guid}`
    : `Software\\${guid}`;
}

const REGISTRY_TARGETS = Object.freeze([
  registryKey(PRODUCTION_GUID, false),
  registryKey(PRODUCTION_GUID, true),
  registryKey(DISPOSABLE_GUID, false),
  registryKey(DISPOSABLE_GUID, true)
]);

async function snapshotRegistryEntry(
  hive: RegistryHive,
  view: RegistryView,
  key: string
): Promise<RegistryEntrySnapshot> {
  const result = await runProcess("reg.exe", ["query", `${hive}\\${key}`, "/s", `/reg:${view}`], {
    acceptedExitCodes: [0, 1],
    timeoutMs: 5_000
  });
  const raw = `${result.stdout}${result.stderr}`.replaceAll("\r\n", "\n").trim();
  if (result.exitCode === 1) {
    if (!/unable to find|cannot find|not found/i.test(raw)) {
      throw new Error(`Registry query was not an absence result for ${hive} ${view} ${key}: ${raw}`);
    }
    return Object.freeze({ hive, view, key, exists: false, digest: null, raw });
  }
  return Object.freeze({ hive, view, key, exists: true, digest: sha256Text(raw), raw });
}

async function snapshotRegistry(): Promise<readonly RegistryEntrySnapshot[]> {
  const requests: Promise<RegistryEntrySnapshot>[] = [];
  for (const hive of ["HKCU", "HKLM"] as const) {
    for (const view of ["32", "64"] as const) {
      for (const key of REGISTRY_TARGETS) requests.push(snapshotRegistryEntry(hive, view, key));
    }
  }
  return Object.freeze(await Promise.all(requests));
}

function registryValue(snapshot: RegistryEntrySnapshot, name: string): string | null {
  const expression = new RegExp(`^\\s*${name.replace(/[.*+?^${}()|[\\]\\]/g, "\\$&")}\\s+REG_[A-Z0-9_]+\\s+(.*)$`, "im");
  return expression.exec(snapshot.raw)?.[1]?.trim() ?? null;
}

function disposableEntries(snapshots: readonly RegistryEntrySnapshot[]): readonly RegistryEntrySnapshot[] {
  return snapshots.filter((entry) => entry.key.toLocaleLowerCase("en-US").endsWith(DISPOSABLE_GUID));
}

function productionEntries(snapshots: readonly RegistryEntrySnapshot[]): readonly RegistryEntrySnapshot[] {
  return snapshots.filter((entry) => entry.key.toLocaleLowerCase("en-US").endsWith(PRODUCTION_GUID));
}

function assertDisposableRegistryAbsent(snapshots: readonly RegistryEntrySnapshot[], stage: string): void {
  const present = disposableEntries(snapshots).filter((entry) => entry.exists);
  if (present.length > 0) {
    throw new Error(`Disposable registry identity was present ${stage}: ${present.map((entry) => `${entry.hive}/${entry.view}/${entry.key}`).join(", ")}`);
  }
}

function assertProductionRegistryUnchanged(
  before: readonly RegistryEntrySnapshot[],
  after: readonly RegistryEntrySnapshot[]
): void {
  const select = (entries: readonly RegistryEntrySnapshot[]) => productionEntries(entries).map((entry) => ({
    hive: entry.hive,
    view: entry.view,
    key: entry.key,
    exists: entry.exists,
    digest: entry.digest,
    raw: entry.raw
  }));
  if (JSON.stringify(select(before)) !== JSON.stringify(select(after))) {
    throw new Error("Production install registry changed during disposable acceptance");
  }
}

async function knownFolders(): Promise<KnownFolders> {
  const script = [
    "$folders = [ordered]@{",
    "userDesktop=[Environment]::GetFolderPath('DesktopDirectory');",
    "userPrograms=[Environment]::GetFolderPath('Programs');",
    "commonDesktop=[Environment]::GetFolderPath('CommonDesktopDirectory');",
    "commonPrograms=[Environment]::GetFolderPath('CommonPrograms');",
    "roamingAppData=[Environment]::GetFolderPath('ApplicationData')",
    "}; $folders | ConvertTo-Json -Compress"
  ].join("");
  const encoded = Buffer.from(script, "utf16le").toString("base64");
  const result = await runProcess("powershell.exe", ["-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], {
    timeoutMs: 15_000
  });
  return JSON.parse(result.stdout.trim()) as KnownFolders;
}

async function snapshotProcesses(): Promise<readonly ProcessSnapshot[]> {
  const script = "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CreationDate,ExecutablePath,Name | ConvertTo-Json -Compress";
  const encoded = Buffer.from(script, "utf16le").toString("base64");
  const result = await runProcess("powershell.exe", ["-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], {
    timeoutMs: 30_000
  });
  const parsed = JSON.parse(result.stdout.trim()) as Record<string, unknown> | readonly Record<string, unknown>[];
  const rows = Array.isArray(parsed) ? parsed : [parsed];
  return Object.freeze(rows.flatMap((row) => {
    const pid = Number(row.ProcessId);
    const executablePath = typeof row.ExecutablePath === "string" ? row.ExecutablePath : "";
    if (!Number.isInteger(pid) || pid <= 0) return [];
    return [Object.freeze({
      pid,
      parentPid: Number(row.ParentProcessId) || 0,
      created: typeof row.CreationDate === "string" ? row.CreationDate : "",
      executablePath,
      name: typeof row.Name === "string" ? row.Name : ""
    })];
  }));
}

export function selectInstalledApplicationProcess(
  processes: readonly ProcessSnapshot[],
  launchPid: number,
  installedExecutable: string,
  systemRoot: string
): ProcessSnapshot | null {
  const launch = processes.find((candidate) => candidate.pid === launchPid);
  if (!launch) return null;
  if (launch.executablePath && sameWindowsPath(launch.executablePath, installedExecutable)) return launch;
  const systemCommand = path.join(systemRoot, "System32", "cmd.exe");
  if (
    launch.name.toLocaleLowerCase("en-US") !== "cmd.exe"
    || !launch.executablePath
    || !sameWindowsPath(launch.executablePath, systemCommand)
  ) throw new Error("Installed application launcher was neither the exact executable nor the system command wrapper");
  const byPid = new Map(processes.map((candidate) => [candidate.pid, candidate]));
  const descendantDepth = (candidate: ProcessSnapshot): number | null => {
    const seen = new Set<number>();
    let parent = candidate.parentPid;
    let depth = 1;
    while (parent > 0 && !seen.has(parent)) {
      if (parent === launchPid) return depth;
      seen.add(parent);
      parent = byPid.get(parent)?.parentPid ?? 0;
      depth += 1;
    }
    return null;
  };
  const matching = processes.flatMap((candidate) => {
    if (!candidate.executablePath || !sameWindowsPath(candidate.executablePath, installedExecutable)) return [];
    const depth = descendantDepth(candidate);
    return depth === null ? [] : [{ candidate, depth }];
  });
  if (matching.length === 0) return null;
  const nearestDepth = Math.min(...matching.map((entry) => entry.depth));
  const nearest = matching.filter((entry) => entry.depth === nearestDepth);
  if (nearest.length > 1) throw new Error("Installed application launcher had multiple nearest exact executable descendants");
  return nearest[0]!.candidate;
}

async function waitForInstalledApplicationProcess(
  launchPid: number,
  installedExecutable: string
): Promise<ProcessSnapshot | null> {
  const deadline = Date.now() + 5_000;
  const systemRoot = process.env.SystemRoot ?? "C:\\Windows";
  while (Date.now() < deadline) {
    const process_ = selectInstalledApplicationProcess(
      await snapshotProcesses(), launchPid, installedExecutable, systemRoot
    );
    if (process_) return process_;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  return null;
}

function productionInstallDirectories(registry: readonly RegistryEntrySnapshot[]): readonly string[] {
  return Object.freeze([...new Set(productionEntries(registry)
    .filter((entry) => entry.exists)
    .map((entry) => registryValue(entry, "InstallLocation"))
    .filter((value): value is string => Boolean(value))
    .map((value) => path.resolve(value)))].sort());
}

async function snapshotFiles(paths: readonly string[]): Promise<readonly FileSnapshot[]> {
  const snapshots: FileSnapshot[] = [];
  for (const filePath of paths) snapshots.push(await snapshotFile(filePath));
  return Object.freeze(snapshots);
}

function filterProcessesByPaths(
  processes: readonly ProcessSnapshot[],
  executablePaths: readonly string[]
): readonly ProcessSnapshot[] {
  const expected = new Set(executablePaths.map(windowsPath));
  return Object.freeze(processes.filter((process_) =>
    process_.executablePath !== "" && expected.has(windowsPath(process_.executablePath))
  ).sort((left, right) => left.pid - right.pid));
}

function assertSnapshotsEqual(label: string, before: unknown, after: unknown): void {
  if (JSON.stringify(before) !== JSON.stringify(after)) throw new Error(`${label} changed during disposable acceptance`);
}

async function createLayout(evidenceBase = path.resolve("test-results", "installed-e2e")): Promise<RunLayout> {
  const resolvedEvidenceBase = path.resolve(evidenceBase);
  if (/\s/.test(resolvedEvidenceBase)) {
    throw new Error("The disposable acceptance evidence root must not contain whitespace");
  }
  await mkdir(resolvedEvidenceBase, { recursive: true });
  const runRoot = path.join(resolvedEvidenceBase, `${RUN_PREFIX}${randomUUID()}`);
  await mkdir(runRoot);
  const layout = Object.freeze({
    runRoot,
    installDirectory: path.join(runRoot, "app"),
    installedExecutable: path.join(runRoot, "app", DISPOSABLE_EXECUTABLE),
    uninstaller: path.join(runRoot, "app", DISPOSABLE_UNINSTALLER),
    userData: path.join(runRoot, "user-data"),
    transactionRoot: path.join(runRoot, "selected-root"),
    database: path.join(runRoot, "work.sqlite3"),
    evidencePath: path.join(runRoot, "evidence.json")
  });
  for (const candidate of Object.values(layout).slice(1)) assertPathInsideRunRoot(runRoot, candidate);
  installerArguments(layout.installDirectory);
  await Promise.all([mkdir(layout.userData), mkdir(layout.transactionRoot)]);
  return layout;
}

async function validateInstaller(installerPath: string): Promise<FileSnapshot> {
  const resolved = path.resolve(installerPath);
  const expectedOutput = path.resolve("release-installed-e2e");
  assertPathInsideRunRoot(expectedOutput, resolved);
  if (!/^Local-Intelligence-Disposable-Acceptance-.+-[^-]+\.exe$/i.test(path.basename(resolved))) {
    throw new Error("Installer filename does not identify the disposable acceptance package");
  }
  const snapshot = await snapshotFile(resolved);
  if (!snapshot.exists || !snapshot.realPath) throw new Error("Disposable acceptance installer does not exist");
  assertPathInsideRunRoot(await realpath(expectedOutput), snapshot.realPath);
  return snapshot;
}

export function disposableUninstallSnapshot(
  snapshots: readonly RegistryEntrySnapshot[]
): RegistryEntrySnapshot {
  const matching = snapshots.filter((entry) =>
    entry.hive === "HKCU"
    && entry.exists
    && entry.key === registryKey(DISPOSABLE_GUID, true)
  );
  const machine = snapshots.filter((entry) =>
    entry.hive === "HKLM" && entry.exists && entry.key.endsWith(DISPOSABLE_GUID)
  );
  if (machine.length > 0) throw new Error("Disposable installer wrote a machine-wide registry key");
  if (matching.length < 1 || matching.length > 2) {
    throw new Error(`Expected one shared per-user disposable uninstall key, found ${matching.length}`);
  }
  if (
    new Set(matching.map((entry) => entry.view)).size !== matching.length
    || matching.some((entry) => entry.raw !== matching[0]!.raw || entry.digest !== matching[0]!.digest)
  ) throw new Error("Disposable uninstall registry views did not identify one exact shared key");
  return matching.find((entry) => entry.view === "64") ?? matching[0]!;
}

async function resolveValidatedUninstaller(
  layout: RunLayout,
  snapshots: readonly RegistryEntrySnapshot[]
): Promise<{ readonly executable: string; readonly arguments: readonly string[] }> {
  const uninstallEntry = disposableUninstallSnapshot(snapshots);
  const installEntry = snapshots.find((entry) =>
    entry.hive === "HKCU"
    && entry.view === uninstallEntry.view
    && entry.exists
    && entry.key === registryKey(DISPOSABLE_GUID, false)
  );
  const installLocation = installEntry ? registryValue(installEntry, "InstallLocation") : null;
  if (!installLocation || !sameWindowsPath(installLocation, layout.installDirectory)) {
    throw new Error("Disposable InstallLocation did not match the requested run directory");
  }
  const quiet = registryValue(uninstallEntry, "QuietUninstallString");
  if (!quiet) throw new Error("Disposable QuietUninstallString was missing");
  const parsed = parseQuietUninstallString(quiet);
  const expected = assertPathInsideRunRoot(layout.runRoot, layout.uninstaller);
  if (!sameWindowsPath(parsed.executable, expected) || path.basename(parsed.executable) !== DISPOSABLE_UNINSTALLER) {
    throw new Error("QuietUninstallString escaped the disposable package directory");
  }
  const canonical = await realpath(parsed.executable);
  assertPathInsideRunRoot(await realpath(layout.runRoot), canonical);
  return Object.freeze({ executable: canonical, arguments: parsed.arguments });
}

async function terminateRegisteredProcesses(
  runRoot: string,
  registeredPids: ReadonlySet<number>,
  evidence: AcceptanceEvidence
): Promise<void> {
  const processes = await snapshotProcesses();
  for (const pid of registeredPids) {
    const registered = processes.find((process_) => process_.pid === pid);
    if (registered?.executablePath && !isPathInsideRunRoot(runRoot, registered.executablePath)) {
      evidence.cleanup.push(`Refused reused or foreign registered PID ${pid}`);
    }
  }
  for (const process_ of processes) {
    if (!process_.executablePath || !isPathInsideRunRoot(runRoot, process_.executablePath)) continue;
    const result = await runProcess("taskkill.exe", ["/PID", String(process_.pid), "/T", "/F"], {
      acceptedExitCodes: [0, 128],
      timeoutMs: 15_000
    });
    evidence.commands.push({ executable: "taskkill.exe", arguments: ["/PID", String(process_.pid), "/T", "/F"], ...result });
  }
}

function isPathInsideRunRoot(runRoot: string, candidate: string): boolean {
  try {
    assertPathInsideRunRoot(runRoot, candidate);
    return true;
  } catch {
    return false;
  }
}

async function deleteDisposableUserRegistry(
  snapshots: readonly RegistryEntrySnapshot[],
  evidence: AcceptanceEvidence
): Promise<void> {
  for (const entry of disposableEntries(snapshots)) {
    if (!entry.exists || entry.hive !== "HKCU") continue;
    const result = await runProcess("reg.exe", ["delete", `HKCU\\${entry.key}`, "/f", `/reg:${entry.view}`], {
      acceptedExitCodes: [0, 1], timeoutMs: 15_000
    });
    if (
      result.exitCode === 1
      && !/unable to find|cannot find|not found/i.test(`${result.stdout}${result.stderr}`)
    ) throw new Error("Disposable registry cleanup returned an unexpected failure");
    evidence.commands.push({
      executable: "reg.exe",
      arguments: ["delete", `HKCU\\${entry.key}`, "/f", `/reg:${entry.view}`],
      ...result
    });
    evidence.cleanup.push(`Removed isolated HKCU ${entry.view}-bit key ${entry.key}`);
  }
}

async function pollUntilRemoved(layout: RunLayout): Promise<void> {
  const deadline = Date.now() + CLEANUP_TIMEOUT_MS;
  while (Date.now() < deadline) {
    const registry = await snapshotRegistry();
    if (!(await exists(layout.installDirectory)) && disposableEntries(registry).every((entry) => !entry.exists)) return;
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error("Timed out waiting for disposable NSIS cleanup");
}

async function writeEvidence(evidence: AcceptanceEvidence, evidencePath: string): Promise<void> {
  await writeFile(evidencePath, `${JSON.stringify(evidence, null, 2)}\n`, { encoding: "utf8", flag: "w" });
}

export async function withInstalledPackage(
  options: InstalledPackageOptions,
  body: (context: InstalledPackageContext) => Promise<void>
): Promise<void> {
  if (process.platform !== "win32") throw new Error("Installed package acceptance requires Windows");
  const layout = await createLayout(options.evidenceBase);
  const evidence: AcceptanceEvidence = {
    status: "running",
    startedAt: new Date().toISOString(),
    runRoot: layout.runRoot,
    productionUserData: null,
    registry: {},
    production: {
      executableBefore: [], executableAfter: [], processBefore: [], processAfter: [],
      shortcutBefore: [], shortcutAfter: []
    },
    commands: [],
    cleanup: [],
    errors: []
  };
  const registeredPids = new Set<number>();
  let primaryError: unknown;
  let installed = false;
  let disposableIdentityWasAbsent = false;
  let installationAttempted = false;
  let folders: KnownFolders | undefined;
  let productionExecutables: readonly string[] = [];
  let productionShortcutPaths: readonly string[] = [];

  try {
    evidence.installer = await validateInstaller(options.installerPath);
    folders = await knownFolders();
    evidence.productionUserData = {
      status: "NOT_CHECKED",
      path: path.join(folders.roamingAppData, "Local Intelligence")
    };
    if (sameWindowsPath(layout.userData, evidence.productionUserData.path)) {
      throw new Error("Disposable userData overlapped production userData");
    }
    const beforeRegistry = await snapshotRegistry();
    evidence.registry.before = beforeRegistry;
    assertDisposableRegistryAbsent(beforeRegistry, "before install");
    disposableIdentityWasAbsent = true;
    const productionDirectories = productionInstallDirectories(beforeRegistry);
    const processesBefore = await snapshotProcesses();
    const namedProductionProcessPaths = processesBefore
      .filter((process_) => process_.name.toLocaleLowerCase("en-US") === PRODUCTION_EXECUTABLE.toLocaleLowerCase("en-US"))
      .map((process_) => process_.executablePath)
      .filter(Boolean);
    productionExecutables = Object.freeze([...new Set([
      ...productionDirectories.map((directory) => path.join(directory, PRODUCTION_EXECUTABLE)),
      ...namedProductionProcessPaths.map((executablePath) => path.resolve(executablePath))
    ])].sort());
    productionShortcutPaths = Object.freeze([
      path.join(folders.userDesktop, PRODUCTION_SHORTCUT),
      path.join(folders.userPrograms, PRODUCTION_SHORTCUT),
      path.join(folders.commonDesktop, PRODUCTION_SHORTCUT),
      path.join(folders.commonPrograms, PRODUCTION_SHORTCUT)
    ].filter((shortcutPath) => path.isAbsolute(shortcutPath)));
    evidence.production.executableBefore = await snapshotFiles(productionExecutables);
    evidence.production.shortcutBefore = await snapshotFiles(productionShortcutPaths);
    evidence.production.processBefore = filterProcessesByPaths(processesBefore, productionExecutables);

    const installArgs = installerArguments(layout.installDirectory);
    installationAttempted = true;
    const installResult = await runProcess(evidence.installer.realPath!, installArgs);
    evidence.commands.push({ executable: evidence.installer.realPath!, arguments: installArgs, ...installResult });
    installed = true;
    const afterInstall = await snapshotRegistry();
    evidence.registry.afterInstall = afterInstall;
    await resolveValidatedUninstaller(layout, afterInstall);
    assertProductionRegistryUnchanged(beforeRegistry, afterInstall);
    assertSnapshotsEqual(
      "Production executable after install",
      evidence.production.executableBefore,
      await snapshotFiles(productionExecutables)
    );
    assertSnapshotsEqual(
      "Production shortcut after install",
      evidence.production.shortcutBefore,
      await snapshotFiles(productionShortcutPaths)
    );
    assertSnapshotsEqual(
      "Production process after install",
      evidence.production.processBefore,
      filterProcessesByPaths(await snapshotProcesses(), productionExecutables)
    );
    evidence.installedExecutable = await snapshotFile(layout.installedExecutable);
    if (!evidence.installedExecutable.exists || !evidence.installedExecutable.realPath) {
      throw new Error("Installed disposable executable was missing");
    }
    assertPathInsideRunRoot(await realpath(layout.runRoot), evidence.installedExecutable.realPath);
    if (path.basename(evidence.installedExecutable.realPath) !== DISPOSABLE_EXECUTABLE) {
      throw new Error("Installed disposable executable had an unexpected name");
    }
    for (const shortcutDirectory of [folders.userDesktop, folders.userPrograms, folders.commonDesktop, folders.commonPrograms].filter(Boolean)) {
      if (await exists(path.join(shortcutDirectory, DISPOSABLE_SHORTCUT))) {
        throw new Error("Disposable installer created a forbidden shortcut");
      }
    }

    const context: InstalledPackageContext = Object.freeze({
      ...layout,
      electronEnvironment: ({ port, token }: {
        readonly port: number;
        readonly token: string;
      }): Readonly<Record<string, string>> => {
        if (!Number.isInteger(port) || port < 1 || port > 65_535 || port === 8077) {
          throw new Error("Refused invalid isolated gateway port");
        }
        if (!token || token !== token.trim()) throw new Error("Refused invalid isolated gateway token");
        assertPathInsideRunRoot(layout.runRoot, layout.userData);
        const inheritedEnvironment = Object.fromEntries(
          Object.entries(process.env).filter((entry): entry is [string, string] =>
            typeof entry[1] === "string"
            && isSafeInheritedElectronEnvironmentKey(entry[0])
          )
        );
        return Object.freeze({
          ...inheritedEnvironment,
          LOCAL_INTELLIGENCE_E2E: "1",
          LOCAL_INTELLIGENCE_E2E_PACKAGED_READY: "1",
          LOCAL_INTELLIGENCE_E2E_PORT: String(port),
          LOCAL_INTELLIGENCE_E2E_TOKEN: token,
          LOCAL_INTELLIGENCE_E2E_USER_DATA: layout.userData
        });
      },
      registerApplicationProcess: async (pid: number) => {
        if (!Number.isInteger(pid) || pid <= 0) throw new Error("Refused invalid installed application PID");
        const process_ = await waitForInstalledApplicationProcess(pid, layout.installedExecutable);
        if (!process_) throw new Error("Installed application executable was not observable in the bounded launch lineage poll");
        assertPathInsideRunRoot(layout.runRoot, process_.executablePath);
        registeredPids.add(process_.pid);
      }
    });
    await body(context);
  } catch (error) {
    primaryError = error;
    evidence.errors.push(errorText(error));
  }

  try {
    await terminateRegisteredProcesses(layout.runRoot, registeredPids, evidence);
    if (disposableIdentityWasAbsent && installationAttempted && (installed || await exists(layout.uninstaller))) {
      try {
        const currentRegistry = await snapshotRegistry();
        const uninstaller = await resolveValidatedUninstaller(layout, currentRegistry);
        const result = await runProcess(uninstaller.executable, uninstaller.arguments);
        evidence.commands.push({ executable: uninstaller.executable, arguments: uninstaller.arguments, ...result });
      } catch (error) {
        const cleanupError = new Error(`Validated NSIS uninstall failed: ${errorText(error)}`);
        evidence.cleanup.push(cleanupError.message);
        evidence.errors.push(errorText(cleanupError));
        if (primaryError === undefined) primaryError = cleanupError;
      }
    }
    if (disposableIdentityWasAbsent && installationAttempted) {
      try {
        await pollUntilRemoved(layout);
      } catch (error) {
        const cleanupError = new Error(`NSIS cleanup required bounded fallback: ${errorText(error)}`);
        evidence.cleanup.push(cleanupError.message);
        evidence.errors.push(errorText(cleanupError));
        if (primaryError === undefined) primaryError = cleanupError;
        const currentRegistry = await snapshotRegistry();
        const machineKeys = disposableEntries(currentRegistry).filter((entry) => entry.hive === "HKLM" && entry.exists);
        if (machineKeys.length > 0) throw new Error("Refused to alter unexpected machine-wide disposable registry keys");
        await rm(assertPathInsideRunRoot(layout.runRoot, layout.installDirectory), {
          recursive: true, force: true, maxRetries: 20, retryDelay: 100
        });
        await deleteDisposableUserRegistry(currentRegistry, evidence);
        await pollUntilRemoved(layout);
      }
    }
    await Promise.all([
      rm(assertPathInsideRunRoot(layout.runRoot, layout.userData), { recursive: true, force: true, maxRetries: 20, retryDelay: 100 }),
      rm(assertPathInsideRunRoot(layout.runRoot, layout.transactionRoot), { recursive: true, force: true, maxRetries: 20, retryDelay: 100 }),
      rm(assertPathInsideRunRoot(layout.runRoot, layout.database), { force: true })
    ]);
  } catch (error) {
    if (primaryError === undefined) primaryError = error;
    evidence.errors.push(errorText(error));
  }

  try {
    const afterCleanup = await snapshotRegistry();
    evidence.registry.afterCleanup = afterCleanup;
    assertDisposableRegistryAbsent(afterCleanup, "after cleanup");
    if (!evidence.registry.before) throw new Error("Production registry baseline was unavailable");
    assertProductionRegistryUnchanged(evidence.registry.before, afterCleanup);
    evidence.production.executableAfter = await snapshotFiles(productionExecutables);
    evidence.production.shortcutAfter = await snapshotFiles(productionShortcutPaths);
    evidence.production.processAfter = filterProcessesByPaths(await snapshotProcesses(), productionExecutables);
    if (folders) {
      for (const shortcutDirectory of [folders.userDesktop, folders.userPrograms, folders.commonDesktop, folders.commonPrograms].filter(Boolean)) {
        if (await exists(path.join(shortcutDirectory, DISPOSABLE_SHORTCUT))) {
          throw new Error("Disposable shortcut remained after cleanup");
        }
      }
    }
    assertSnapshotsEqual("Production executable", evidence.production.executableBefore, evidence.production.executableAfter);
    assertSnapshotsEqual("Production shortcut", evidence.production.shortcutBefore, evidence.production.shortcutAfter);
    assertSnapshotsEqual("Production process", evidence.production.processBefore, evidence.production.processAfter);
  } catch (error) {
    if (primaryError === undefined) primaryError = error;
    evidence.errors.push(errorText(error));
  }

  evidence.status = primaryError === undefined ? "passed" : "failed";
  evidence.finishedAt = new Date().toISOString();
  try {
    await writeEvidence(evidence, layout.evidencePath);
  } catch (error) {
    if (primaryError === undefined) primaryError = error;
  }
  if (primaryError !== undefined) throw primaryError;
}

export async function readInstalledEvidence(evidencePath: string): Promise<unknown> {
  return JSON.parse(await readFile(evidencePath, "utf8"));
}
