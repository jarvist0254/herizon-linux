import path from "node:path";
import type { AttachmentUploadResult, JsonObject, SafeAttachment } from "../shared/contracts";

export const MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024;
export const MAX_TURN_BYTES = 40 * 1024 * 1024;
export const MAX_TURN_ATTACHMENTS = 8;

const MIME_BY_SUFFIX: Record<string, string> = {
  ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
  ".txt": "text/plain", ".md": "text/markdown", ".py": "text/x-python", ".js": "text/javascript",
  ".jsx": "text/javascript", ".ts": "text/typescript", ".tsx": "text/typescript", ".java": "text/plain",
  ".c": "text/plain", ".cpp": "text/plain", ".h": "text/plain", ".json": "application/json",
  ".csv": "text/csv", ".pdf": "application/pdf",
  ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
};
const SECRET_NAME = /(^\.env(?:\.|$)|id_rsa|credential|secret|token|\.pem$|\.key$|\.p12$)/i;

export function mimeForName(name: string): string | null {
  return MIME_BY_SUFFIX[path.extname(name).toLowerCase()] ?? null;
}

export function attachmentRefusal(name: string, size: number): string | null {
  if (size > MAX_ATTACHMENT_BYTES) return "Attachment exceeds the 20 MiB limit";
  if (SECRET_NAME.test(name)) return "Secret-named attachments are refused";
  if (!mimeForName(name)) return "Unsupported attachment type";
  return null;
}

export function projectAttachment(raw: JsonObject): SafeAttachment {
  const kind = raw.kind;
  if (typeof raw.id !== "string" || typeof raw.original_name !== "string" || typeof raw.mime_type !== "string" ||
      typeof raw.size_bytes !== "number" || !["image", "text", "document"].includes(String(kind))) {
    throw new Error("Gateway returned invalid attachment metadata");
  }
  return { id: raw.id, name: raw.original_name, mimeType: raw.mime_type, size: raw.size_bytes,
    kind: kind as SafeAttachment["kind"], status: "ready",
    extractionStatus: typeof raw.extraction_status === "string" ? raw.extraction_status : "unknown" };
}

interface NativeUploadDependencies {
  read(filePath: string): Buffer;
  size(filePath: string): number;
  request<T>(rendererPath: string, init?: RequestInit): Promise<T>;
  log(error: unknown): void;
}

export async function uploadNativeFiles(conversationId: string, filePaths: string[],
  dependencies: NativeUploadDependencies): Promise<AttachmentUploadResult[]> {
  if (filePaths.length > MAX_TURN_ATTACHMENTS) {
    return [{ ok: false, name: "Selection", error: "A turn may contain at most 8 attachments" }];
  }
  const sizes: number[] = [];
  for (const filePath of filePaths) {
    try { sizes.push(dependencies.size(filePath)); }
    catch (error) {
      dependencies.log(error);
      return [{ ok: false, name: path.basename(filePath), error: "Unable to inspect selected attachment" }];
    }
  }
  if (sizes.reduce((sum, size) => sum + size, 0) > MAX_TURN_BYTES) {
    return [{ ok: false, name: "Selection", error: "Turn attachments exceed the 40 MiB limit" }];
  }
  const results: AttachmentUploadResult[] = [];
  let actualTotal = 0;
  for (const [index, filePath] of filePaths.entries()) {
    const name = path.basename(filePath);
    const refusal = attachmentRefusal(name, sizes[index]);
    if (refusal) { results.push({ ok: false, name, error: refusal }); continue; }
    try {
      const data = dependencies.read(filePath);
      const actualRefusal = attachmentRefusal(name, data.length);
      if (actualRefusal) { results.push({ ok: false, name, error: actualRefusal }); continue; }
      actualTotal += data.length;
      if (actualTotal > MAX_TURN_BYTES) {
        results.push({ ok: false, name: "Selection", error: "Turn attachments exceed the 40 MiB limit" });
        break;
      }
      const response = await dependencies.request<{ attachment: JsonObject }>(
        `/v1/conversations/${encodeURIComponent(conversationId)}/attachments`, {
          method: "POST", body: JSON.stringify({ name, mime_type: mimeForName(name), data_base64: data.toString("base64") })
        });
      results.push({ ok: true, attachment: projectAttachment(response.attachment) });
    } catch (error) {
      dependencies.log(error);
      results.push({ ok: false, name, error: "Attachment upload failed" });
    }
  }
  return results;
}
