import { expect, it } from "vitest";
import { modelLabel } from "../../src/renderer/features/chat/modelLabel";
import type { CatalogEntry } from "../../src/shared/contracts";

it("prefers an exact catalog route over a component alias in another entry", () => {
  const catalog = [
    { route: "farm/current:qwen36-q3-16k", tags: ["shared-tag"], display_name: "Qwen" },
    { route: "ollama:shared-tag", display_name: "Gemma" }
  ] as CatalogEntry[];
  expect(modelLabel("ollama:shared-tag", catalog)).toBe("Gemma");
});
