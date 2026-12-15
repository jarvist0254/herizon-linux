import { _electron as electron, expect, test, type ElectronApplication, type Locator, type Page } from "@playwright/test";
import { mkdtemp, mkdir } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { startFakeGateway, type FakeGateway } from "./fixtures/fake-gateway";

let gateway: FakeGateway | undefined;
let userData: string;
let application: ElectronApplication;
let page: Page;
const packagedExecutable = process.env.LOCAL_INTELLIGENCE_E2E_EXECUTABLE;
const packagedE2EReady = process.env.LOCAL_INTELLIGENCE_E2E_PACKAGED_READY === "1";

/** The familiar numbered choices are contractual; later operating modes may follow them. */
async function expectPrimaryNumberedChoices(picker: Locator): Promise<void> {
  const labels = await picker.locator("option").allTextContents();
  const numbered = labels.map((label) => /^\s*(\d+)\s+-\s+\S/.exec(label)?.[1]).filter((value): value is string => Boolean(value)).map(Number);
  expect(numbered.slice(0, 10)).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
  expect(numbered.filter((number) => number >= 1 && number <= 10)).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
  expect(new Set(numbered).size).toBe(numbered.length);
  expect(numbered.slice(10).every((number) => number > 10)).toBe(true);
  expect(labels.slice(0, 10)).toEqual(expect.arrayContaining([
    expect.stringMatching(/^1 - Auto/), expect.stringMatching(/^2 - /), expect.stringMatching(/^3 - /),
    expect.stringMatching(/^4 - /), expect.stringMatching(/^5 - /), expect.stringMatching(/^6 - /),
    expect.stringMatching(/^7 - /), expect.stringMatching(/^8 - /), expect.stringMatching(/^9 - /),
    expect.stringMatching(/^10 - /)
  ]));
}

async function launch() {
  const env = { ...process.env,
    LOCAL_INTELLIGENCE_E2E: "1", LOCAL_INTELLIGENCE_E2E_PORT: String(gateway.port),
    LOCAL_INTELLIGENCE_E2E_TOKEN: gateway.token, LOCAL_INTELLIGENCE_E2E_USER_DATA: userData };
  application = packagedExecutable ? await electron.launch({ executablePath: path.resolve(packagedExecutable), env }) :
    await electron.launch({ args: [path.resolve(".")], env });
  page = await application.firstWindow();
}

test.beforeEach(async () => {
  if (packagedExecutable && !packagedE2EReady) return;
  gateway = await startFakeGateway(); userData = await mkdtemp(path.join(os.tmpdir(), "local-intelligence-e2e-")); await mkdir(path.resolve("test-results/screenshots"), { recursive: true });
});
test.afterEach(async () => { await application?.close(); await gateway?.close(); gateway = undefined; });

test("native recovery, streaming, cancellation, bridge safety, and reopen persistence", async () => {
  test.skip(Boolean(packagedExecutable), "unpackaged fake-gateway test");
  await launch();
  await expect(page.getByText("The local gateway is offline")).toBeVisible();
  await page.getByRole("button", { name: "Start local gateway" }).click();
  await expect(page.getByText("Local only")).toBeVisible();

  await expect(page.getByLabel("Model", { exact: true })).toHaveValue("farm/current:qwen38-q2-16k");
  await page.getByRole("button", { name: "Inspector" }).click();
  await expect(page.getByText("Advanced / Experimental models")).toBeVisible();
  const bridgeResult = await page.evaluate(async () => {
    const result = await window.localIntelligence.attachments.upload("conversation-bridge", {
      name: "note.md", size: 3, mimeType: "text/markdown", dataBase64: "YWJj"
    });
    if (result.ok) await window.localIntelligence.attachments.remove(result.attachment.id);
    return result;
  });
  expect(JSON.stringify(bridgeResult)).not.toContain("blobs/");

  const input = page.getByLabel("Message Local Intelligence");
  await input.fill("Remember this private turn"); await input.press("Enter");
  await expect(page.getByText("Private local response")).toBeVisible();
  await expect(page.getByText("Local fixture")).toBeVisible();
  expect(await page.locator("body").innerText()).not.toContain("must-not-cross");
  await expect(page.locator("dt").filter({ hasText: "Actual model/team" }).locator("xpath=following-sibling::dd[1]")).toContainText("Repository builder and reviewer");
  await expect(page.locator("dt").filter({ hasText: "Fallback" }).locator("xpath=following-sibling::dd[1]")).toContainText("timeout");
  await page.getByText("Technical information").click();
  await expect(page.getByText("Actual route").locator("..")).toContainText("farm/arm:arm06");

  await input.fill("cancel this generation"); await input.press("Enter");
  await expect(page.locator(".message-body").filter({ hasText: "Partial" })).toBeVisible(); await page.keyboard.press("Escape");
  await expect(page.getByText("Generation cancelled").first()).toBeVisible();

  await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]?.setSize(1440, 900));
  await page.screenshot({ path: "test-results/screenshots/local-intelligence-1440x900.png" });
  await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]?.setSize(1920, 1080));
  await page.screenshot({ path: "test-results/screenshots/local-intelligence-1920x1080.png" });

  await application.close(); await launch();
  await page.getByRole("button", { name: "Remember this private turn", exact: true }).click();
  await expect(page.getByText("Remember this private turn")).toBeVisible();
  await expect(page.getByText("Private local response")).toBeVisible();
});

test("bounded desktop controls remain reachable across required viewports", async () => {
  test.skip(Boolean(packagedExecutable), "unpackaged fake-gateway test");
  await launch();
  page.on("dialog", (dialog) => void dialog.accept());
  await page.getByRole("button", { name: "Start local gateway" }).click();
  await expect(page.getByText("Local only")).toBeVisible();
  for (const [width, height] of [[1024, 768], [1440, 900], [1920, 1080]] as const) {
    await application.evaluate(({ BrowserWindow }, size) => BrowserWindow.getAllWindows()[0]?.setSize(size.width, size.height), { width, height });
    const picker = page.getByLabel("Model", { exact: true });
    await picker.selectOption("farm/auto"); await expect(picker).toHaveValue("farm/auto"); await expect(picker).toBeEnabled(); await picker.focus(); await page.keyboard.press("ArrowDown");
    await expect.poll(() => picker.inputValue()).not.toBe("farm/auto");
    await expectPrimaryNumberedChoices(picker);
    await picker.selectOption("farm/auto"); await expect(picker).toHaveValue("farm/auto");
    const selectedOptionWidth = await picker.evaluate((element) => {
      const select = element as HTMLSelectElement;
      const style = getComputedStyle(select);
      const canvas = document.createElement("canvas");
      const context = canvas.getContext("2d");
      if (!context) throw new Error("canvas context unavailable");
      context.font = `${style.fontSize} ${style.fontFamily}`;
      return {
        text: select.selectedOptions[0]?.textContent ?? "",
        textWidth: context.measureText(select.selectedOptions[0]?.textContent ?? "").width,
        usableWidth: select.getBoundingClientRect().width - 38
      };
    });
    expect(selectedOptionWidth.textWidth, JSON.stringify(selectedOptionWidth)).toBeLessThanOrEqual(selectedOptionWidth.usableWidth);
    await picker.selectOption("farm/current:qwen36-q3-16k");
    await expect(picker).toHaveValue("farm/current:qwen36-q3-16k");
    await page.getByRole("button", { name: "Inspector" }).focus();
    await expect(page.getByRole("button", { name: "Inspector" })).toBeFocused();
    await page.keyboard.press("Enter");
    const panel = page.getByRole("region", { name: "Model inspector" });
    const advanced = page.locator("details.advanced-models");
    await expect(advanced).not.toHaveAttribute("open");
    await advanced.locator("summary").focus(); await page.keyboard.press("Enter");
    await expect(advanced.locator("summary")).toBeFocused();
    await expect(advanced).toHaveAttribute("open", "");
    const advancedLabelBounds = await advanced.locator(".advanced-choice span").evaluateAll((elements) => elements.map((element) => {
      const rect = element.getBoundingClientRect(); return { text: element.textContent, width: rect.width, height: rect.height };
    }));
    for (const bounds of advancedLabelBounds) {
      expect(bounds.width, JSON.stringify(bounds)).toBeGreaterThanOrEqual(180);
      expect(bounds.height, JSON.stringify(bounds)).toBeLessThanOrEqual(48);
    }
    await expect(advanced.getByText("Manual Gemma - measured family leader, not qualified")).toBeVisible();
    await expect(page.locator(".advanced-choice").filter({ hasText: "Manual quality alternative" }).getByRole("button", { name: "Use this model" })).toBeEnabled();
    await expect(page.getByRole("button", { name: /^load selected$/i })).toBeVisible();
    await expect(page.getByRole("button", { name: /^load selected$/i })).toBeEnabled();
    await page.getByRole("button", { name: /^load selected$/i }).focus();
    const focus = await page.getByRole("button", { name: /^load selected$/i }).evaluate((element) => getComputedStyle(element).outlineStyle);
    expect(focus).not.toBe("none");
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: /^unload selected$/i })).toBeFocused();
    await page.getByRole("button", { name: /^load selected$/i }).click();
    await expect(panel.getByRole("status")).toContainText("loaded");
    await page.getByRole("button", { name: /^unload selected$/i }).click();
    await expect(panel.getByRole("status")).toContainText("unloaded");
    await page.getByRole("button", { name: /^unload all$/i }).click();
    await expect(panel.getByRole("status")).toContainText("unloaded");
    await picker.selectOption("farm/auto"); await expect(picker).toHaveValue("farm/auto");
    await expect(page.getByRole("textbox", { name: "Message Local Intelligence" })).toBeVisible();
    const bounds = await page.evaluate(() => {
      const named = (selector: string) => document.querySelector(selector)?.getBoundingClientRect();
      const welcome = named(".welcome"); const conversation = named(".conversation"); const composer = named(".composer-shell"); const textbox = named("textarea");
      const noCover = !welcome || !named(".inspector-panel") || welcome.right <= named(".inspector-panel")!.left || welcome.left >= named(".inspector-panel")!.right || welcome.bottom <= named(".inspector-panel")!.top || welcome.top >= named(".inspector-panel")!.bottom;
      const box = (rect: DOMRect | undefined) => rect && ({ top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right });
      return { doc: document.documentElement.scrollWidth <= document.documentElement.clientWidth, noCover,
        welcomeInside: !welcome || !conversation || !composer || (welcome.top >= conversation.top && welcome.bottom <= conversation.bottom && welcome.bottom <= composer.top),
        composerInside: !composer || (composer.top >= 0 && composer.bottom <= innerHeight),
        textboxInside: !textbox || (textbox.top >= 0 && textbox.bottom <= innerHeight),
        welcome: box(welcome), conversation: box(conversation), composer: box(composer), textbox: box(textbox),
        workspace: named(".workspace"), rail: named(".locality-rail"), picker: named(".model-picker"), panel: named(".inspector-panel"), width: innerWidth, height: innerHeight };
    });
    expect(bounds.doc).toBe(true);
    expect(bounds.noCover).toBe(true);
    expect(bounds.welcomeInside, JSON.stringify(bounds)).toBe(true);
    expect(bounds.composerInside, JSON.stringify(bounds)).toBe(true);
    expect(bounds.textboxInside, JSON.stringify(bounds)).toBe(true);
    await expect(page.getByText("Everything below stays on this machine.")).toBeVisible();
    for (const rect of [bounds.workspace, bounds.rail, bounds.picker, bounds.panel]) {
      expect(rect).not.toBeNull(); expect(rect!.left).toBeGreaterThanOrEqual(0); expect(rect!.right).toBeLessThanOrEqual(bounds.width + 1); expect(rect!.bottom).toBeLessThanOrEqual(bounds.height + 1);
    }
    await page.screenshot({ path: `test-results/screenshots/local-intelligence-${width}x${height}.png` });
    await page.getByRole("button", { name: "Inspector" }).click();
  }
});

test("authorized Goals task is durable, evidence-backed, and drains cancellation", async () => {
  test.skip(Boolean(packagedExecutable) && !packagedE2EReady, "installed executable has not opted into isolated E2E mode");
  await launch();
  await page.getByRole("button", { name: "Start local gateway" }).click();
  await expect(page.getByText("Local only")).toBeVisible();
  await page.getByRole("button", { name: "Goals" }).click();
  await page.getByLabel("Work type").selectOption("authorized_task");
  await page.getByLabel("Registered project").selectOption("project-e2e");
  await page.getByRole("textbox", { name: "Goal" }).fill("Update the widget with checked evidence");
  await page.getByLabel("Expected artifacts").fill("src/widget.py");
  await page.getByLabel("Pytest target").fill("tests/test_widget.py");
  await page.getByRole("button", { name: "Start task" }).dblclick();

  await expect.poll(() => gateway?.taskCreateCount()).toBe(1);
  await expect(page.locator(".task-record").getByRole("heading", { name: "Update the widget with checked evidence" })).toBeVisible();
  await expect(page.locator(".task-record").getByRole("heading", { name: "Update the widget with checked evidence" })).toHaveCount(1);
  expect(gateway?.lastAuthorizedTaskBody()).toMatchObject({ project_id: "project-e2e", expected_artifacts: ["src/widget.py"], checks: [{ kind: "pytest", target: "tests/test_widget.py" }] });
  expect(gateway?.lastAuthorizedTaskBody()).not.toHaveProperty("root");
  await expect(page.getByText("Authorized task is running.")).toBeVisible();
  await page.getByText("Evidence details").click();
  await expect(page.getByText("Artifact hash:")).toBeVisible();
  await expect(page.getByText("Check: pytest · PASS")).toBeVisible();
  expect(await page.locator("body").innerText()).not.toContain("RAW_E2E_EVENT_SECRET");

  await page.getByRole("button", { name: "Pause" }).click();
  await expect(page.locator(".goal-state.goal-paused")).toHaveText("Paused");
  await page.getByRole("button", { name: "Resume" }).click();
  await expect(page.locator(".goal-state.goal-executing")).toHaveText("Executing");
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.locator(".goal-state.goal-cancel_requested")).toHaveText("Draining cancellation");
  await expect(page.getByText("Cancellation is draining. Results are not completed until the durable task state confirms it.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Pause" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Resume" })).toHaveCount(0);
  await page.screenshot({ path: "test-results/screenshots/local-intelligence-e2e-goals-draining.png", fullPage: true });

  await application.close(); await launch();
  await page.getByRole("button", { name: "Goals" }).click();
  await expect(page.locator(".goal-state.goal-cancel_requested")).toHaveText("Draining cancellation");
  await expect(page.getByText("Task cancellation is in progress.")).toBeVisible();
  await page.getByText("Evidence details").click();
  await expect(page.getByText("Check: pytest · PASS")).toBeVisible();
  expect(await page.getByText("You", { exact: true }).count()).toBe(0);
});

test("packaged executable read-only Desktop smoke", async () => {
  test.skip(!packagedExecutable || !packagedE2EReady, "requires an installed executable that opts into isolated E2E mode");
  await mkdir(path.resolve("test-results/screenshots"), { recursive: true });
  await launch();
  try {
    page = await application.firstWindow();
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const startGateway = page.getByRole("button", { name: "Start local gateway" });
    await expect(startGateway).toBeVisible();
    await startGateway.click();
    await expect(page.getByText("Local only")).toBeVisible({ timeout: 30_000 });
    for (const [width, height] of [[1024, 768], [1440, 900], [1920, 1080]] as const) {
      await application.evaluate(({ BrowserWindow }, size) => BrowserWindow.getAllWindows()[0]?.setSize(size.width, size.height), { width, height });
      const picker = page.getByLabel("Model", { exact: true });
      await expect(picker).toBeVisible();
      await expect(picker).toHaveValue("farm/current:qwen38-q2-16k");
      await expectPrimaryNumberedChoices(picker);
      const selectedOptionWidth = await picker.evaluate((element) => {
        const select = element as HTMLSelectElement;
        const style = getComputedStyle(select);
        const canvas = document.createElement("canvas");
        const context = canvas.getContext("2d");
        if (!context) throw new Error("canvas context unavailable");
        context.font = `${style.fontSize} ${style.fontFamily}`;
        return {
          text: select.selectedOptions[0]?.textContent ?? "",
          textWidth: context.measureText(select.selectedOptions[0]?.textContent ?? "").width,
          usableWidth: select.getBoundingClientRect().width - 38
        };
      });
      expect(selectedOptionWidth.textWidth, JSON.stringify(selectedOptionWidth)).toBeLessThanOrEqual(selectedOptionWidth.usableWidth);
      await picker.focus(); await page.keyboard.press("Tab");
      await expect(page.getByRole("button", { name: "Inspector" })).toBeFocused();
      expect(await page.getByRole("button", { name: "Inspector" }).evaluate((element) => getComputedStyle(element).outlineStyle)).not.toBe("none");
      await page.keyboard.press("Enter");
      const panel = page.getByRole("region", { name: "Model inspector" });
      const advanced = page.locator("details.advanced-models");
      await expect(advanced).not.toHaveAttribute("open");
      await advanced.locator("summary").focus(); await page.keyboard.press("Enter");
      await expect(advanced).toHaveAttribute("open", "");
      const advancedLabelBounds = await advanced.locator(".advanced-choice span").evaluateAll((elements) => elements.map((element) => {
        const rect = element.getBoundingClientRect(); return { text: element.textContent, width: rect.width, height: rect.height };
      }));
    for (const bounds of advancedLabelBounds) {
      expect(bounds.width, JSON.stringify(bounds)).toBeGreaterThanOrEqual(180);
        expect(bounds.height, JSON.stringify(bounds)).toBeLessThanOrEqual(48);
      }
      expect(await advanced.locator(".advanced-choice span").allTextContents()).toEqual(expect.arrayContaining([
        expect.stringMatching(/^6 - /), expect.stringMatching(/^7 - /),
        expect.stringMatching(/^8 - /), expect.stringMatching(/^9 - /)
      ]));
      await expect(panel.getByText("Selected model")).toBeVisible();
      await expect(panel.getByText("Actual model/team")).toBeVisible();
      await expect(panel.getByText("Fallback")).toBeVisible();
      await expect(panel.getByText("Retrieval", { exact: true })).toBeVisible();
      await expect(panel.getByText("Retrieval bounds")).toBeVisible();
      await panel.getByText("Technical information").click();
      await expect(panel.getByText("Actual route")).toBeVisible();
      expect((await panel.getByText("Selected model").locator("xpath=following-sibling::dd[1]").innerText()).trim()).not.toBe("");
      expect((await panel.getByText("Actual model/team").locator("xpath=following-sibling::dd[1]").innerText()).trim()).not.toBe("");
      expect((await panel.getByText("Fallback").locator("xpath=following-sibling::dd[1]").innerText()).trim()).not.toBe("");
      expect((await panel.getByText("Actual route").locator("..").innerText()).trim()).not.toBe("");
      const geometry = await page.evaluate(() => {
        const box = (selector: string) => document.querySelector(selector)?.getBoundingClientRect();
        const workspace = document.querySelector(".workspace"); const appShell = document.querySelector(".app-shell");
        const welcome = box(".welcome"), conversation = box(".conversation"), composer = box(".composer-shell"), textbox = box("textarea");
        const rect = (value: DOMRect | undefined) => value && ({ top: value.top, bottom: value.bottom, left: value.left, right: value.right, width: value.width, height: value.height });
        return { noOverflow: document.documentElement.scrollWidth <= document.documentElement.clientWidth,
          welcomeComplete: Boolean(welcome && conversation && composer && welcome.top >= conversation.top && welcome.bottom <= conversation.bottom && welcome.bottom <= composer.top),
          composerComplete: Boolean(composer && composer.top >= 0 && composer.bottom <= innerHeight),
          textboxComplete: Boolean(textbox && textbox.top >= 0 && textbox.bottom <= innerHeight),
          innerHeight, documentHeight: document.documentElement.clientHeight, documentScrollHeight: document.documentElement.scrollHeight,
          welcome: rect(welcome), conversation: rect(conversation), composer: rect(composer), textbox: rect(textbox), workspace: rect(box(".workspace")), appShell: rect(box(".app-shell")),
          workspaceRows: workspace ? getComputedStyle(workspace).gridTemplateRows : "missing", workspaceHeight: workspace ? getComputedStyle(workspace).height : "missing", appShellHeight: appShell ? getComputedStyle(appShell).height : "missing" };
      });
      expect(geometry.noOverflow, JSON.stringify(geometry)).toBe(true); expect(geometry.welcomeComplete, JSON.stringify(geometry)).toBe(true); expect(geometry.composerComplete, JSON.stringify(geometry)).toBe(true); expect(geometry.textboxComplete, JSON.stringify(geometry)).toBe(true);
      const visible = await page.locator("body").innerText();
      expect(visible).not.toMatch(/bearer|gateway\.token|[A-Za-z]:[\\/]|\/mnt\//i);
      await page.screenshot({ path: `test-results/screenshots/local-intelligence-packaged-${width}x${height}.png` });
      await page.getByRole("button", { name: "Inspector" }).click();
    }
    expect(errors).toEqual([]);
  } finally { await application.close(); }
});
