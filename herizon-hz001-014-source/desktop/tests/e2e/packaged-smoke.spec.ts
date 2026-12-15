import { _electron as electron, expect, test } from "@playwright/test";
import path from "node:path";

test("packaged renderer boots visibly", async () => {
  test.skip(process.env.LOCAL_INTELLIGENCE_PACKAGED_SMOKE !== "1", "live packaged smoke is opt-in");
  const executablePath = path.resolve("release/win-unpacked/Local Intelligence.exe");
  const application = await electron.launch({ executablePath });
  try {
    const page = await application.firstWindow();
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.waitForTimeout(500);
    expect(errors).toEqual([]);
    await expect(page.getByText("Local Intelligence", { exact: true }).first()).toBeVisible();
    await page.screenshot({ path: "test-results/screenshots/local-intelligence-packaged.png" });
  } finally { await application.close(); }
});
