import type { CatalogEntry } from "../../../shared/contracts";

const names: Record<string, string> = {
  "farm/auto": "Auto (Fastest: Qwen 3.6 27B / Qwen 3.5 4B)",
  "farm/current:qwen36-q3-16k": "Qwen 3.6 27B Coder (16K)",
  "farm/arm:arm25": "Test & fix (Qwen 3.5 4B)",
  "farm/arm:arm12": "Code & testing team (Polaris 4B + Qwen 3.5 4B + Coder 3B)",
  "farm/arm:arm06": "Builder & reviewer (Polaris 4B + Qwen 3.5 4B)",
  "farm/current:qwen38-q2-16k": "Qwen 3.8 27B",
  "farm/experimental:qwen35_2x9b": "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4 (sequential, 32K)",
  "farm/experimental:business_crew": "Work crew (7B Coder + 4B/3B pairs)",
  "farm/experimental:qwen35_9b_q5": "Qwen 3.5 9B Q5 + Qwen 3.5 4B (concurrent, 8K)",
  "farm/experimental:coder14_4b": "Qwen 2.5 Coder 14B Q4 + Qwen 3.5 4B (sequential)",
  "farm/experimental:qwen3_14b_q5": "Qwen 3 14B Q5 + Qwen 3.5 4B (sequential, 8K)",
  "farm/experimental:qwen35_dual9b": "Dual 9B (Q5 + Q4, concurrent, 8K)"
};

export function modelLabel(model: string | null, catalog: CatalogEntry[] = []): string {
  if (!model) return "Local Intelligence";
  const tag = model.replace(/^direct::|^ollama:/, "");
  const choice = catalog.find((entry) => entry.route === model) ?? catalog.find((entry) => entry.tag === tag || entry.tags?.includes(tag));
  if (choice) return names[choice.route] ?? choice.display_name.replace(/^Fast\s+/i, "");
  return names[model] ?? (model.includes("hf.co/") ? tag.split("/").at(-1)?.split(":")[0]?.replace(/-GGUF$/i, "") ?? "Local model" : model);
}
