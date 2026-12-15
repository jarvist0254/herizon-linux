const MAX_CLIPBOARD_BYTES = 2 * 1024 * 1024;

export function validatedClipboardText(value: unknown): string {
  if (typeof value !== "string" || Buffer.byteLength(value, "utf8") > MAX_CLIPBOARD_BYTES) {
    throw new Error("Clipboard text is invalid or exceeds 2 MiB");
  }
  return value;
}
