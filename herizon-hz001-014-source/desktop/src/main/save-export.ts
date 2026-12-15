import type { ExportResult, JsonObject } from "../shared/contracts";

export async function saveConversationExport(
  exported: JsonObject,
  choosePath: () => Promise<string | null>,
  write: (filePath: string, content: string) => void,
  log: (error: unknown) => void
): Promise<ExportResult> {
  try {
    const filePath = await choosePath();
    if (!filePath) return { saved: false };
    write(filePath, `${JSON.stringify(exported, null, 2)}\n`);
    return { saved: true };
  } catch (error) {
    log(error);
    return { saved: false, error: "Unable to save conversation export" };
  }
}
