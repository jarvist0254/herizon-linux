import { _electron as electron, expect, test, type ElectronApplication, type Page } from "@playwright/test";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

const admittedRoute = "farm/current:single::moinonin/qwen2.5-coder-7b-promex-gguf";
const attachmentRoute = "ollama:gemma3:4b";
const marker = "LOCAL_NATIVE_OK";

test("live packaged desktop acceptance", async () => {
  test.skip(process.env.LOCAL_INTELLIGENCE_LIVE_ACCEPTANCE !== "1", "destructive live model acceptance is opt-in");
  test.setTimeout(15 * 60_000);
  await mkdir(path.resolve("test-results/screenshots"), { recursive: true });
  const observations: Record<string, unknown> = { started_at: new Date().toISOString(), admittedRoute, attachmentRoute };
  let application: ElectronApplication | null = null;
  let page: Page;

  const launch = async () => {
    application = await electron.launch({ executablePath: path.resolve("release/win-unpacked/Local Intelligence.exe") });
    page = await application.firstWindow();
    await expect(page.getByText("Local only")).toBeVisible({ timeout: 2 * 60_000 });
  };

  try {
    await launch();
    observations.hardwareAccelerationEnabled = await application!.evaluate(({ app }) => app.isHardwareAccelerationEnabled());
    expect(observations.hardwareAccelerationEnabled).toBe(false);
    await page.getByRole("button", { name: "New chat" }).click();
    await page.getByLabel("Model", { exact: true }).selectOption(admittedRoute);
    await expect(page.getByLabel("Model", { exact: true })).toHaveValue(admittedRoute);

    let input = page.getByLabel("Message Local Intelligence");
    const initialPrompt = `Native acceptance 2026-09-03. Reply with exactly this Markdown code block and nothing else:\n\`\`\`python\nprint("${marker}")\n\`\`\``;
    await input.fill(initialPrompt);
    await input.press("Enter");
    await expect(page.locator(".message-assistant").filter({ hasText: marker }).last()).toBeVisible({ timeout: 5 * 60_000 });
    await expect(page.getByRole("button", { name: "Copy code" }).last()).toBeVisible();
    await page.getByRole("button", { name: "Copy code" }).last().click();
    observations.copiedCode = await application!.evaluate(({ clipboard }) => clipboard.readText());
    expect(String(observations.copiedCode)).toContain(marker);
    observations.firstResponse = true;

    const beforeRegenerate = await page.getByRole("button", { name: "Copy code" }).count();
    await page.getByRole("button", { name: "Regenerate" }).last().click();
    await expect.poll(() => page.getByRole("button", { name: "Copy code" }).count(), { timeout: 5 * 60_000 }).toBeGreaterThan(beforeRegenerate);
    observations.regenerated = true;

    await expect(input).toBeEnabled({ timeout: 30_000 });
    await input.fill("Produce 1000 numbered lines so this response can be cancelled during generation.");
    await input.press("Enter");
    await expect(page.getByText(/Waiting for model|Generating|Connecting/).last()).toBeVisible({ timeout: 30_000 });
    await page.keyboard.press("Escape");
    await expect(page.getByText("Generation cancelled").last()).toBeVisible({ timeout: 30_000 });
    observations.cancelled = true;
    await page.screenshot({ path: "test-results/screenshots/local-intelligence-live-cancelled.png" });

    await application!.close(); application = null;
    await launch();
    input = page.getByLabel("Message Local Intelligence");
    await page.getByRole("button", { name: "New conversation", exact: true }).first().click();
    await expect(page.locator(".message-assistant").filter({ hasText: marker }).first()).toBeVisible({ timeout: 30_000 });
    observations.reopened = true;

    await page.getByLabel("Model", { exact: true }).selectOption(attachmentRoute);
    await expect(page.getByLabel("Model", { exact: true })).toHaveValue(attachmentRoute);
    const transfer = await page.evaluateHandle(() => {
      const data = new DataTransfer();
      data.items.add(new File(["attachment marker: LOCAL_SOURCE_OK"], "acceptance-note.txt", { type: "text/plain" }));
      return data;
    });
    await page.getByTestId("composer-dropzone").dispatchEvent("drop", { dataTransfer: transfer });
    await expect(page.getByText("acceptance-note.txt", { exact: true })).toBeVisible();
    await input.fill("Read the attached note and repeat its marker in one short sentence.");
    await input.press("Enter");
    await expect(page.getByText("acceptance-note.txt", { exact: true }).last()).toBeVisible({ timeout: 5 * 60_000 });
    await expect(input).toBeEnabled({ timeout: 5 * 60_000 });
    observations.attachmentSource = true;
    observations.switchedModel = true;

    await page.getByRole("button", { name: "Inspector" }).click();
    await expect(page.getByText("direct::gemma3:4b", { exact: true })).toBeVisible();
    await page.screenshot({ path: "test-results/screenshots/local-intelligence-live-accepted.png", fullPage: true });
    observations.completed_at = new Date().toISOString();
    await writeFile(path.resolve("test-results/live-acceptance-observation.json"), JSON.stringify(observations, null, 2), "utf8");
  } finally {
    if (application) await application.close();
  }
});
