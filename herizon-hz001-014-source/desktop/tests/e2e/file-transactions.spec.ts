import { _electron as electron, expect, test, type ElectronApplication, type Page } from "@playwright/test";
import { mkdir, mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import {
  startRealFileTransactionGateway,
  type RealFileTransactionGateway
} from "./fixtures/real-file-transaction-gateway";

const enabled = process.platform === "win32" && process.env.HERIZON_REAL_ACTION_TEST === "1";
const packagedExecutable = process.env.HERIZON_PACKAGED_EXECUTABLE;
const suite = enabled ? test.describe : test.describe.skip;

function identity(value: Awaited<ReturnType<typeof stat>>): string {
  return `${value.dev}:${value.ino}`;
}

async function exists(filePath: string): Promise<boolean> {
  try { await stat(filePath); return true; } catch { return false; }
}

async function removeIsolatedDirectory(directory: string): Promise<void> {
  const resolved = path.resolve(directory);
  const temporaryRoot = path.resolve(os.tmpdir());
  if (
    !resolved.startsWith(`${temporaryRoot}${path.sep}`)
    || !path.basename(resolved).startsWith("herizon-file-ui-e2e-")
  ) throw new Error("Refused to remove a non-isolated E2E directory");
  await rm(resolved, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
}

suite("visible HZ015 file transaction acceptance", () => {
  test("cancels before mutation and preserves exact bytes through copy and undo", async () => {
    test.setTimeout(90_000);
    const temporary = await mkdtemp(path.join(os.tmpdir(), "herizon-file-ui-e2e-"));
    const root = path.join(temporary, "selected-root");
    const userData = path.join(temporary, "user-data");
    const database = path.join(temporary, "work.sqlite3");
    const source = path.join(root, "proposal.txt");
    const destination = path.join(root, "archive", "proposal-copy.txt");
    const exactBytes = Buffer.from("HZ015 visible acceptance\r\nexact bytes\u0000tail", "utf8");
    let gateway: RealFileTransactionGateway | undefined;
    let application: ElectronApplication | undefined;
    let page: Page | undefined;
    await mkdir(path.dirname(destination), { recursive: true });
    await mkdir(userData, { recursive: true });
    await writeFile(source, exactBytes);
    const originalSource = await stat(source);

    try {
      gateway = await startRealFileTransactionGateway({ database, root });
      const electronEnvironment = {
        ...process.env,
        LOCAL_INTELLIGENCE_E2E: "1",
        LOCAL_INTELLIGENCE_E2E_PORT: String(gateway.port),
        LOCAL_INTELLIGENCE_E2E_TOKEN: gateway.token,
        LOCAL_INTELLIGENCE_E2E_USER_DATA: userData,
        ...(packagedExecutable ? { LOCAL_INTELLIGENCE_E2E_PACKAGED_READY: "1" } : {})
      };
      application = packagedExecutable
        ? await electron.launch({ executablePath: path.resolve(packagedExecutable), env: electronEnvironment })
        : await electron.launch({ args: [path.resolve(".")], env: electronEnvironment });
      page = await application.firstWindow();
      await expect.poll(() => application!.evaluate(
        ({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]?.isVisible()
      )).toBe(true);
      await expect(page.getByText("Local only")).toBeVisible({ timeout: 30_000 });
      await page.locator("button[data-conversation-button]").filter({ hasText: "File transaction acceptance" }).click();
      await page.getByRole("button", { name: "Goals" }).click();

      await page.getByLabel("Source root").selectOption("project:observer-fixture");
      await expect(page.getByLabel("Source root")).toHaveValue("project:observer-fixture");
      await page.getByLabel("Source file").fill("proposal.txt");
      await page.getByLabel("Destination root").selectOption("project:observer-fixture");
      await page.getByLabel("Destination file").fill("archive/proposal-copy.txt");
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
      const copiedSource = await stat(source);
      const copiedDestination = await stat(destination);
      expect(identity(copiedSource)).toBe(identity(originalSource));
      expect(identity(copiedDestination)).not.toBe(identity(originalSource));

      await page.getByRole("button", { name: "Prepare undo" }).click();
      await expect(preview).toContainText("Undo preview");
      await expect(preview).toContainText("remove destination");
      await expect(preview).toContainText("verify restored");
      expect(await exists(destination)).toBe(true);

      expect(Buffer.compare(await readFile(destination), exactBytes)).toBe(0);
      expect(Buffer.compare(await readFile(source), exactBytes)).toBe(0);
      expect(identity(await stat(source))).toBe(identity(originalSource));
      expect(identity(await stat(destination))).toBe(identity(copiedDestination));

      await preview.getByRole("button", { name: "Confirm undo" }).click();
      await expect(page.getByText("The exact preimage was restored and verified.")).toBeVisible();
      await expect.poll(() => exists(destination)).toBe(false);
      expect(Buffer.compare(await readFile(source), exactBytes)).toBe(0);
      expect(identity(await stat(source))).toBe(identity(originalSource));
      const visibleText = await page.locator("body").innerText();
      expect(visibleText).not.toContain(temporary);
      expect(visibleText).not.toContain(gateway.token);
      await mkdir(path.resolve("test-results", "screenshots"), { recursive: true });
      await page.screenshot({
        path: path.resolve(
          "test-results", "screenshots",
          packagedExecutable ? "hz015-packaged-file-copy-undo.png" : "hz015-source-file-copy-undo.png"
        ),
        fullPage: true
      });
    } finally {
      await application?.close();
      await gateway?.close();
      await removeIsolatedDirectory(temporary);
    }
  });
});
