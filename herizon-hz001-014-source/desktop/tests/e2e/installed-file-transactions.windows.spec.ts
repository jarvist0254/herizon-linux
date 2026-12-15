import { _electron as electron, expect, test, type ElectronApplication, type Page } from "@playwright/test";
import type { Stats } from "node:fs";
import { copyFile, mkdir, mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import {
  assertPathInsideRunRoot,
  disposableUninstallSnapshot,
  installerArguments,
  isSafeInheritedElectronEnvironmentKey,
  parseQuietUninstallString,
  selectInstalledApplicationProcess,
  withInstalledPackage,
  type InstalledPackageContext
} from "./fixtures/installed-package";
import {
  isSafeInheritedGatewayEnvironmentKey,
  startRealFileTransactionGateway,
  type RealFileTransactionGateway
} from "./fixtures/real-file-transaction-gateway";

const enabled = process.platform === "win32" && process.env.HERIZON_REAL_INSTALLED_ACTION_TEST === "1";
const suite = enabled ? test.describe : test.describe.skip;
const guardSuite = process.platform === "win32" ? test.describe : test.describe.skip;

function identity(value: Stats): string {
  return `${value.dev}:${value.ino}`;
}

async function exists(filePath: string): Promise<boolean> {
  try { await stat(filePath); return true; } catch { return false; }
}

function assertDisposableCrossVolumeRoot(candidate: string): string {
  const base = path.resolve(os.homedir(), "AppData", "Local", "Temp");
  const resolved = path.resolve(candidate);
  if (
    !resolved.startsWith(`${base}${path.sep}`)
    || !path.basename(resolved).startsWith("herizon-installed-cross-")
  ) throw new Error("Refused non-isolated cross-volume acceptance root");
  return resolved;
}

function assertDisposableGatewayGuardRoot(candidate: string): string {
  const base = path.resolve(os.tmpdir());
  const resolved = path.resolve(candidate);
  if (
    !resolved.startsWith(`${base}${path.sep}`)
    || !path.basename(resolved).startsWith("herizon-installed-gateway-guard-")
  ) throw new Error("Refused non-isolated gateway guard root");
  return resolved;
}

function normalizedPrivateValue(value: string): string {
  return value.replaceAll("\\", "/").toLocaleLowerCase("en-US");
}

guardSuite("installed package fixture guards", () => {
  test("pins a distinct package identity and disables shortcuts", async () => {
    const config = await readFile(path.resolve("electron-builder.installed-e2e.yml"), "utf8");
    expect(config).toContain("appId: com.jeherizon.localintelligence.disposableacceptance");
    expect(config).toContain("productName: Local Intelligence Disposable Acceptance");
    expect(config).toContain("executableName: Local Intelligence Disposable Acceptance");
    expect(config).toContain("output: release-installed-e2e");
    expect(config).toContain("guid: a62d3832-482e-5e63-8508-ecde2152b718");
    expect(config).toContain("createDesktopShortcut: false");
    expect(config).toContain("createStartMenuShortcut: false");
    expect(config).toContain("perMachine: false");
    expect(config).toContain("allowElevation: false");
    expect(config).toContain("runAfterFinish: false");
    expect(config).toContain("packElevateHelper: false");
    expect(config).toContain("deleteAppDataOnUninstall: false");
  });

  test("keeps the NSIS destination last and rejects whitespace ambiguity", () => {
    expect(installerArguments("C:\\tmp\\run-1\\app")).toEqual([
      "/S", "/currentuser", "/D=C:\\tmp\\run-1\\app"
    ]);
    expect(() => installerArguments("C:\\path with spaces\\app")).toThrow(/whitespace/);
  });

  test("accepts only the exact per-user silent uninstall command", () => {
    expect(parseQuietUninstallString('"C:\\tmp\\run-1\\app\\Uninstall Local Intelligence Disposable Acceptance.exe" /currentuser /S'))
      .toEqual({
        executable: "C:\\tmp\\run-1\\app\\Uninstall Local Intelligence Disposable Acceptance.exe",
        arguments: ["/currentuser", "/S"]
      });
    expect(() => parseQuietUninstallString('"C:\\Program Files\\Local Intelligence\\Uninstall.exe" /S'))
      .toThrow(/malformed/);
    expect(() => parseQuietUninstallString('cmd.exe /c whoami')).toThrow(/malformed/);
  });

  test("coalesces the shared HKCU uninstall key across registry views", () => {
    const key = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\a62d3832-482e-5e63-8508-ecde2152b718";
    const raw = `HKEY_CURRENT_USER\\${key}\n    DisplayName    REG_SZ    Local Intelligence Disposable Acceptance`;
    const common = { hive: "HKCU" as const, key, exists: true, digest: "a".repeat(64), raw };
    expect(disposableUninstallSnapshot([
      { ...common, view: "32" }, { ...common, view: "64" }
    ])).toMatchObject({ view: "64", key });
    expect(() => disposableUninstallSnapshot([
      { ...common, view: "32" }, { ...common, view: "64", digest: "b".repeat(64) }
    ])).toThrow(/one exact shared key/i);
  });

  test("accepts only the exact installed process or its system-command descendant", () => {
    const installed = "E:\\run-1\\app\\Local Intelligence Disposable Acceptance.exe";
    const command = "C:\\Windows\\System32\\cmd.exe";
    const row = (pid: number, parentPid: number, executablePath: string, name = path.basename(executablePath)) => ({
      pid, parentPid, executablePath, name, created: "20260907200000.000000-240"
    });
    const direct = row(10, 1, installed);
    expect(selectInstalledApplicationProcess([direct], 10, installed, "C:\\Windows")).toEqual(direct);
    const wrapper = row(20, 1, command);
    const child = row(21, 20, installed);
    const renderer = row(22, 21, installed);
    expect(selectInstalledApplicationProcess([wrapper, child, renderer], 20, installed, "C:\\Windows"))
      .toEqual(child);
    expect(selectInstalledApplicationProcess([wrapper, row(23, 1, installed)], 20, installed, "C:\\Windows"))
      .toBeNull();
    expect(() => selectInstalledApplicationProcess([
      row(30, 1, "C:\\Windows\\System32\\powershell.exe")
    ], 30, installed, "C:\\Windows")).toThrow(/neither the exact executable nor the system command wrapper/i);
  });

  test("rejects paths at or outside the fresh run root", () => {
    expect(assertPathInsideRunRoot("C:\\tmp\\run-1", "C:\\tmp\\run-1\\user-data"))
      .toBe(path.resolve("C:\\tmp\\run-1\\user-data"));
    expect(() => assertPathInsideRunRoot("C:\\tmp\\run-1", "C:\\tmp\\run-2\\user-data"))
      .toThrow(/outside/);
    expect(() => assertPathInsideRunRoot("C:\\tmp\\run-1", "C:\\tmp\\run-1"))
      .toThrow(/outside/);
  });

  test("does not inherit provider credentials into the disposable application", () => {
    expect(isSafeInheritedElectronEnvironmentKey("SystemRoot")).toBe(true);
    for (const key of [
      "BAILIAN_TOKEN_PLAN_API_KEY", "GEMINI_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
      "OPENAI_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GROK_API_KEY", "SESSION_COOKIE",
      "LOCAL_INTELLIGENCE_E2E_TOKEN", "LOCAL_AI_FARM_GATEWAY_TOKEN_PATH",
      "HERIZON_ACTION_PRIVATE_SECRET"
    ]) expect(isSafeInheritedElectronEnvironmentKey(key)).toBe(false);
  });

  test("gives the isolated gateway only OS bootstrap environment", () => {
    for (const key of ["SystemRoot", "Path", "TEMP", "USERPROFILE"]) {
      expect(isSafeInheritedGatewayEnvironmentKey(key)).toBe(true);
    }
    for (const key of [
      "PYTHONPATH", "BAILIAN_TOKEN_PLAN_API_KEY", "GEMINI_API_KEY",
      "LOCAL_INTELLIGENCE_E2E_TOKEN", "HERIZON_ACTION_PRIVATE_SECRET"
    ]) expect(isSafeInheritedGatewayEnvironmentKey(key)).toBe(false);
  });

  test("authorizes both explicit fixture roots and denies an unrelated conversation", async () => {
    const temporary = assertDisposableGatewayGuardRoot(
      await mkdtemp(path.join(os.tmpdir(), "herizon-installed-gateway-guard-"))
    );
    const primary = path.join(temporary, "primary");
    const secondary = path.join(temporary, "secondary");
    const database = path.join(temporary, "work.sqlite3");
    let gateway: RealFileTransactionGateway | undefined;
    try {
      await Promise.all([mkdir(primary), mkdir(secondary)]);
      await writeFile(path.join(primary, "source.txt"), "fixture authority", "utf8");
      gateway = await startRealFileTransactionGateway({
        database,
        root: primary,
        secondaryRoot: secondary,
        secondaryRootId: "project:cross-volume-fixture"
      });
      const request = async (route: string, body: unknown) => fetch(
        `http://127.0.0.1:${gateway!.port}${route}`,
        {
          method: "POST",
          headers: {
            authorization: `Bearer ${gateway!.token}`,
            connection: "close",
            "content-type": "application/json"
          },
          body: JSON.stringify(body)
        }
      );
      const inventoryResponse = await fetch(
        `http://127.0.0.1:${gateway.port}/v1/goals/actions/inventory`,
        { headers: { authorization: `Bearer ${gateway.token}`, connection: "close" } }
      );
      expect(inventoryResponse.status).toBe(200);
      const inventory = await inventoryResponse.json() as {
        readonly roots: readonly { readonly root_id: string }[];
        readonly applications: readonly unknown[];
      };
      expect(inventory.roots.map((root) => root.root_id).sort()).toEqual([
        "project:cross-volume-fixture", "project:observer-fixture"
      ]);
      expect(inventory.applications).toEqual([]);
      const selectedResponse = await request("/v1/goals/actions/select", {
        root_id: "project:observer-fixture",
        document_ref: "source.txt"
      });
      expect(selectedResponse.status).toBe(200);
      const selected = await selectedResponse.json() as { readonly selection: Record<string, unknown> };
      const proposal = {
        schema_version: "herizon.file-transaction-proposal/v1",
        request_key: "gateway-authority-allow-0001",
        objective: "Prove fixture-scoped multi-root authority",
        requester: { kind: "operator_ui", id: "desktop-main" },
        conversation_id: "conversation-loopback-file-transaction",
        source: selected.selection,
        operation: "copy",
        destination: {
          root_id: "project:cross-volume-fixture",
          document_ref: "copied.txt",
          policy: "refuse"
        },
        edit: null,
        timeout_ms: 10_000
      };
      const allowed = await request("/v1/goals/file-transactions/prepare", proposal);
      expect(allowed.status).toBe(200);
      expect(await allowed.json()).toMatchObject({ allowed: true });

      const denied = await request("/v1/goals/file-transactions/prepare", {
        ...proposal,
        request_key: "gateway-authority-deny-0001",
        conversation_id: "conversation-loopback-stale"
      });
      expect(denied.status).toBe(422);
      expect(await denied.json()).toMatchObject({ detail: "File transaction authority was denied" });
    } finally {
      await gateway?.close();
      await rm(assertDisposableGatewayGuardRoot(temporary), {
        recursive: true, force: true, maxRetries: 20, retryDelay: 100
      });
    }
  });
});

suite("installed visible HZ015 file transaction acceptance", () => {
  test("installs in a disposable root and verifies every file action and undo", async () => {
    test.setTimeout(420_000);
    const installerPath = process.env.HERIZON_INSTALLED_E2E_INSTALLER;
    if (!installerPath) throw new Error("HERIZON_INSTALLED_E2E_INSTALLER is required when installed acceptance is enabled");

    await withInstalledPackage({ installerPath }, async (context: InstalledPackageContext) => {
      const source = path.join(context.transactionRoot, "proposal.bin");
      const destination = path.join(context.transactionRoot, "archive", "proposal-copy.bin");
      const exactBytes = Buffer.from("HZ015 installed acceptance\r\nexact bytes\u0000tail", "utf8");
      const editSource = path.join(context.transactionRoot, "edit.txt");
      const editBefore = "Installed edit preimage\r\nline two\r\n";
      const editAfter = "Installed edit postimage\r\nline two changed\r\n";
      const editBeforeDisplay = editBefore.replaceAll("\r\n", "\n");
      const editAfterDisplay = editAfter.replaceAll("\r\n", "\n");
      const renameSource = path.join(context.transactionRoot, "rename-source.bin");
      const renameDestination = path.join(context.transactionRoot, "renamed.bin");
      const moveSource = path.join(context.transactionRoot, "move-source.bin");
      const moveDestination = path.join(context.transactionRoot, "archive", "moved.bin");
      const replaceSource = path.join(context.transactionRoot, "replace-source.bin");
      const replaceDestination = path.join(context.transactionRoot, "archive", "replace-target.bin");
      const crossSource = path.join(context.transactionRoot, "cross-source.bin");
      const crossBase = path.resolve(os.homedir(), "AppData", "Local", "Temp");
      await mkdir(crossBase, { recursive: true });
      const crossRootCandidate = await mkdtemp(path.join(crossBase, "herizon-installed-cross-"));
      let gateway: RealFileTransactionGateway | undefined;
      let application: ElectronApplication | undefined;
      let page: Page | undefined;
      try {
        const crossRoot = assertDisposableCrossVolumeRoot(crossRootCandidate);
        const crossDestination = path.join(crossRoot, "archive", "cross-moved.bin");
        await mkdir(path.dirname(destination), { recursive: true });
        await mkdir(path.dirname(crossDestination), { recursive: true });
        await writeFile(source, exactBytes);
        await writeFile(editSource, editBefore, "utf8");
        await writeFile(renameSource, Buffer.from("rename identity", "utf8"));
        await writeFile(moveSource, Buffer.from("move identity", "utf8"));
        await writeFile(replaceSource, Buffer.from("replacement bytes", "utf8"));
        await writeFile(replaceDestination, Buffer.from("displaced bytes", "utf8"));
        await writeFile(crossSource, Buffer.from("cross-volume bytes", "utf8"));
        const originalSource = await stat(source);
        const renameIdentity = identity(await stat(renameSource));
        const moveIdentity = identity(await stat(moveSource));
        const replacedIdentity = identity(await stat(replaceDestination));
        expect((await stat(context.transactionRoot)).dev).not.toBe((await stat(crossRoot)).dev);

        gateway = await startRealFileTransactionGateway({
          database: context.database,
          root: context.transactionRoot,
          secondaryRoot: crossRoot,
          secondaryRootId: "project:cross-volume-fixture"
        });
        application = await electron.launch({
          executablePath: context.installedExecutable,
          env: context.electronEnvironment(gateway)
        });
        const applicationPid = application.process().pid;
        if (!applicationPid) throw new Error("Installed Electron process did not expose a PID");
        await context.registerApplicationProcess(applicationPid);
        const actualUserData = await application.evaluate(({ app }) => app.getPath("userData"));
        expect(path.resolve(actualUserData).toLocaleLowerCase("en-US"))
          .toBe(path.resolve(context.userData).toLocaleLowerCase("en-US"));

        page = await application.firstWindow();
        await expect.poll(() => application!.evaluate(
          ({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]?.isVisible()
        )).toBe(true);
        await expect(page.getByText("Local only")).toBeVisible({ timeout: 30_000 });
        await page.locator("button[data-conversation-button]")
          .filter({ hasText: "File transaction acceptance" }).click();
        await page.getByRole("button", { name: "Goals" }).click();

        await page.getByLabel("Source root").selectOption("project:observer-fixture");
        await page.getByLabel("Source file").fill("proposal.bin");
        await page.getByLabel("Destination root").selectOption("project:observer-fixture");
        await page.getByLabel("Destination file").fill("archive/proposal-copy.bin");
        await page.getByRole("button", { name: "Prepare file action" }).click();

        const preview = page.getByRole("region", { name: "File action preview" });
        await expect(preview).toBeVisible();
        await expect(preview).toContainText("validate source");
        await expect(preview).toContainText("publish destination");
        expect(await exists(destination)).toBe(false);

        await preview.getByRole("button", { name: "Cancel preview" }).click();
        await expect(preview).toBeHidden();
        expect(await exists(destination)).toBe(false);
        expect(Buffer.compare(await readFile(source), exactBytes)).toBe(0);
        expect(identity(await stat(source))).toBe(identity(originalSource));

        await page.getByRole("button", { name: "Prepare file action" }).click();
        await expect(preview).toBeVisible();
        await preview.getByRole("button", { name: "Execute file action" }).click();
        await expect(page.getByText("File action completed and its postimage was verified.")).toBeVisible();
        await expect.poll(() => exists(destination)).toBe(true);
        expect(Buffer.compare(await readFile(destination), exactBytes)).toBe(0);
        expect(Buffer.compare(await readFile(source), exactBytes)).toBe(0);
        const copiedDestination = await stat(destination);
        expect(identity(await stat(source))).toBe(identity(originalSource));
        expect(identity(copiedDestination)).not.toBe(identity(originalSource));

        await page.getByRole("button", { name: "Prepare undo" }).click();
        await expect(preview).toContainText("Undo preview");
        await expect(preview).toContainText("remove destination");
        await expect(preview).toContainText("verify restored");
        expect(Buffer.compare(await readFile(destination), exactBytes)).toBe(0);
        expect(identity(await stat(destination))).toBe(identity(copiedDestination));

        await preview.getByRole("button", { name: "Confirm undo" }).click();
        await expect(page.getByText("The exact preimage was restored and verified.")).toBeVisible();
        await expect.poll(() => exists(destination)).toBe(false);
        expect(Buffer.compare(await readFile(source), exactBytes)).toBe(0);
        expect(identity(await stat(source))).toBe(identity(originalSource));

        await page.getByLabel("File action", { exact: true }).selectOption("edit");
        await page.getByLabel("Source file").fill("edit.txt");
        await page.getByRole("button", { name: "Load current source" }).click();
        await expect(page.getByLabel("Current source text")).toHaveValue(editBeforeDisplay);
        await page.getByLabel("New source text").fill(editAfter);
        await page.getByRole("button", { name: "Prepare file action" }).click();
        await expect(preview).toContainText("park source");
        await expect(preview).toContainText("publish edit");
        await preview.getByRole("button", { name: "Execute file action" }).click();
        await expect(page.getByText("File action completed and its postimage was verified.").last()).toBeVisible();
        await expect.poll(() => readFile(editSource, "utf8")).toBe(editAfterDisplay);
        await page.getByRole("button", { name: "Prepare undo" }).click();
        await expect(preview).toContainText("stage checkpoint restore");
        await expect(preview).toContainText("publish checkpoint restore");
        await preview.getByRole("button", { name: "Confirm undo" }).click();
        await expect(page.getByText("The exact preimage was restored and verified.").last()).toBeVisible();
        await expect.poll(() => readFile(editSource, "utf8")).toBe(editBefore);
        const actionSelect = page.getByLabel("File action", { exact: true });
        try {
          await expect(actionSelect).toBeEnabled({ timeout: 5_000 });
        } catch (error) {
          const panelText = await page.getByRole("region", { name: "Recoverable file actions" }).innerText();
          await copyFile(context.database, path.join(context.runRoot, "diagnostic.sqlite3"));
          throw new Error(`Edit undo restored the preimage but left file controls locked:\n${panelText}`, {
            cause: error
          });
        }

        await actionSelect.selectOption("rename");
        await page.getByLabel("Source file").fill("rename-source.bin");
        await page.getByLabel("Destination file").fill("renamed.bin");
        await page.getByRole("button", { name: "Prepare file action" }).click();
        await expect(preview).toContainText("rename source");
        await preview.getByRole("button", { name: "Execute file action" }).click();
        await expect.poll(() => exists(renameDestination)).toBe(true);
        expect(identity(await stat(renameDestination))).toBe(renameIdentity);
        await page.getByRole("button", { name: "Prepare undo" }).click();
        await expect(preview).toContainText("restore source");
        await preview.getByRole("button", { name: "Confirm undo" }).click();
        await expect.poll(() => exists(renameSource)).toBe(true);
        expect(identity(await stat(renameSource))).toBe(renameIdentity);
        expect(await exists(renameDestination)).toBe(false);

        await page.getByLabel("File action", { exact: true }).selectOption("move");
        await page.getByLabel("Source file").fill("move-source.bin");
        await page.getByLabel("Destination file").fill("archive/moved.bin");
        await page.getByRole("button", { name: "Prepare file action" }).click();
        await expect(preview).toContainText("rename source");
        await preview.getByRole("button", { name: "Execute file action" }).click();
        await expect.poll(() => exists(moveDestination)).toBe(true);
        expect(identity(await stat(moveDestination))).toBe(moveIdentity);
        await page.getByRole("button", { name: "Prepare undo" }).click();
        await expect(preview).toContainText("restore source");
        await preview.getByRole("button", { name: "Confirm undo" }).click();
        await expect.poll(() => exists(moveSource)).toBe(true);
        expect(identity(await stat(moveSource))).toBe(moveIdentity);
        expect(await exists(moveDestination)).toBe(false);

        await page.getByLabel("File action", { exact: true }).selectOption("copy");
        await page.getByLabel("Source file").fill("replace-source.bin");
        await page.getByLabel("Destination file").fill("archive/replace-target.bin");
        await page.getByLabel("Collision policy").selectOption("replace");
        await expect(page.getByText(/existing destination is retained as private undo material/i)).toBeVisible();
        await page.getByRole("button", { name: "Prepare file action" }).click();
        await expect(preview).toContainText("checkpoint destination");
        await expect(preview).toContainText("park destination");
        await preview.getByRole("button", { name: "Execute file action" }).click();
        try {
          await expect.poll(() => readFile(replaceDestination, "utf8")).toBe("replacement bytes");
        } catch (error) {
          const panelText = await page.getByRole("region", { name: "Recoverable file actions" }).innerText();
          await copyFile(context.database, path.join(context.runRoot, "diagnostic-replace.sqlite3"));
          throw new Error(`Replace apply did not publish the source bytes:\n${panelText}`, {
            cause: error
          });
        }
        await page.getByRole("button", { name: "Prepare undo" }).click();
        await expect(preview).toContainText("restore destination");
        await expect(preview).toContainText("remove undo quarantine");
        await preview.getByRole("button", { name: "Confirm undo" }).click();
        await expect.poll(() => readFile(replaceDestination, "utf8")).toBe("displaced bytes");
        await expect.poll(async () => identity(await stat(replaceDestination))).toBe(replacedIdentity);

        await page.getByLabel("File action", { exact: true }).selectOption("move");
        await page.getByLabel("Source file").fill("cross-source.bin");
        await page.getByLabel("Destination root").selectOption("project:cross-volume-fixture");
        await page.getByLabel("Destination file").fill("archive/cross-moved.bin");
        await page.getByLabel("Collision policy").selectOption("refuse");
        await page.getByRole("button", { name: "Prepare file action" }).click();
        await expect(preview).toContainText("copy stage");
        await expect(preview).toContainText("remove source");
        await preview.getByRole("button", { name: "Execute file action" }).click();
        await expect.poll(() => exists(crossDestination)).toBe(true);
        expect(await exists(crossSource)).toBe(false);
        expect(await readFile(crossDestination, "utf8")).toBe("cross-volume bytes");
        await page.getByRole("button", { name: "Prepare undo" }).click();
        await expect(preview).toContainText("stage source restore");
        await expect(preview).toContainText("publish source restore");
        await preview.getByRole("button", { name: "Confirm undo" }).click();
        await expect.poll(() => exists(crossSource)).toBe(true);
        expect(await readFile(crossSource, "utf8")).toBe("cross-volume bytes");
        await expect.poll(() => exists(crossDestination)).toBe(false);

        const visibleText = await page.locator("body").innerText();
        const normalizedVisibleText = normalizedPrivateValue(visibleText);
        for (const privateValue of [context.runRoot, crossRoot, gateway.token]) {
          expect(normalizedVisibleText).not.toContain(normalizedPrivateValue(privateValue));
        }
        await page.screenshot({
          path: assertPathInsideRunRoot(context.runRoot, path.join(context.runRoot, "installed-file-transactions.png")),
          fullPage: true
        });
      } finally {
        try {
          await application?.close();
        } finally {
          try { await gateway?.close(); }
          finally {
            await rm(assertDisposableCrossVolumeRoot(crossRootCandidate), {
              recursive: true, force: true, maxRetries: 20, retryDelay: 100
            });
          }
        }
      }
    });
  });
});
