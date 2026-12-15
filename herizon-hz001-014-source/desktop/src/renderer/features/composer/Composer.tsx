import { useEffect, useRef, useState } from "react";
import type { AttachmentUploadInput, AttachmentUploadResult, CatalogEntry, SafeAttachment } from "../../../shared/contracts";
import "./composer.css";

interface ComposerProps {
  conversationId: string | null;
  selectedModel: CatalogEntry | null;
  busy: boolean;
  onSend(text: string, attachmentIds: string[]): Promise<boolean>;
}

const draftKey = (id: string | null) => `local-intelligence:draft:${id ?? "new"}`;
const MAX_FILES = 8;
const MAX_FILE_BYTES = 20 * 1024 * 1024;
const MAX_TOTAL_BYTES = 40 * 1024 * 1024;
const SUPPORTED_SUFFIX = /\.(png|jpe?g|webp|gif|txt|md|py|jsx?|tsx?|java|c|cpp|h|json|csv|pdf|docx)$/i;
const SECRET_NAME = /(^\.env(?:\.|$)|id_rsa|credential|secret|token|\.pem$|\.key$|\.p12$)/i;

function toBase64(bytes: Uint8Array): string {
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
  }
  return btoa(binary);
}

function supportsAttachments(model: CatalogEntry | null): boolean {
  return Array.isArray(model?.capabilities) && model.capabilities.includes("attachments");
}

export default function Composer({ conversationId, selectedModel, busy, onSend }: ComposerProps) {
  const [text, setText] = useState("");
  const [attachments, setAttachments] = useState<SafeAttachment[]>([]);
  const attachmentsRef = useRef<SafeAttachment[]>([]);
  const attachmentEpoch = useRef(0);
  const [message, setMessage] = useState("");
  const [uploading, setUploading] = useState<string[]>([]);
  useEffect(() => {
    setText(sessionStorage.getItem(draftKey(conversationId)) ?? "");
    attachmentEpoch.current += 1; attachmentsRef.current = []; setAttachments([]); setUploading([]); setMessage("");
  }, [conversationId]);

  const changeText = (value: string) => {
    setText(value); sessionStorage.setItem(draftKey(conversationId), value);
  };
  const addResults = (results: AttachmentUploadResult[], epoch = attachmentEpoch.current) => {
    if (epoch !== attachmentEpoch.current) {
      for (const result of results) if (result.ok) void window.localIntelligence.attachments.remove(result.attachment.id).catch(() => undefined);
      return;
    }
    const next = [...attachmentsRef.current];
    let limitError = "";
    let modalityError = "";
    for (const result of results) {
      if (!result.ok) continue;
      if (result.attachment.kind === "image" &&
          (selectedModel?.modalities as Record<string, unknown> | undefined)?.vision !== "available") {
        modalityError = "The selected model does not have verified vision support";
        void window.localIntelligence.attachments.remove(result.attachment.id).catch(() => undefined);
        continue;
      }
      const bytes = next.reduce((sum, item) => sum + item.size, 0) + result.attachment.size;
      if (next.length >= MAX_FILES || bytes > MAX_TOTAL_BYTES) {
        limitError = next.length >= MAX_FILES ? "A turn may contain at most 8 attachments" : "Turn attachments exceed the 40 MiB limit";
        void window.localIntelligence.attachments.remove(result.attachment.id).catch(() => undefined);
      } else next.push(result.attachment);
    }
    attachmentsRef.current = next;
    setAttachments(next);
    const refused = results.find((item) => !item.ok);
    setMessage(modalityError || limitError || (refused && !refused.ok ? refused.error : ""));
  };
  const pick = async () => {
    if (!conversationId) { setMessage("Create a conversation before attaching files"); return; }
    if (!supportsAttachments(selectedModel)) {
      setMessage("The selected model does not support attachments"); return;
    }
    const epoch = attachmentEpoch.current;
    setUploading(["Selected files"]);
    try { addResults(await window.localIntelligence.attachments.pick(conversationId), epoch); }
    catch { setMessage("Attachment selection failed"); }
    finally { if (epoch === attachmentEpoch.current) setUploading([]); }
  };
  const uploadFile = async (file: File) => {
    if (!conversationId) { setMessage("Create a conversation before attaching files"); return; }
    if (!supportsAttachments(selectedModel)) {
      setMessage("The selected model does not support attachments"); return;
    }
    if (file.size > MAX_FILE_BYTES) { setMessage("Attachment exceeds the 20 MiB limit"); return; }
    if (SECRET_NAME.test(file.name)) { setMessage("Secret-named attachments are refused"); return; }
    if (!SUPPORTED_SUFFIX.test(file.name)) { setMessage("Unsupported attachment type"); return; }
    if (file.type.startsWith("image/") && selectedModel?.modalities &&
        (selectedModel.modalities as Record<string, unknown>).vision !== "available") {
      setMessage("The selected model does not have verified vision support"); return;
    }
    const epoch = attachmentEpoch.current;
    setUploading((current) => [...current, file.name]);
    try {
      const input: AttachmentUploadInput = { name: file.name, size: file.size,
        mimeType: file.type || "application/octet-stream",
        dataBase64: toBase64(new Uint8Array(await file.arrayBuffer())) };
      addResults([await window.localIntelligence.attachments.upload(conversationId, input)], epoch);
    } catch { setMessage("Attachment upload failed"); }
    finally {
      if (epoch === attachmentEpoch.current) setUploading((current) => current.filter((name) => name !== file.name));
    }
  };
  const send = async () => {
    if (!text.trim() || busy || uploading.length) return;
    if (attachments.length && !supportsAttachments(selectedModel)) {
      setMessage("The selected model does not support attachments"); return;
    }
    if (attachments.some((item) => item.kind === "image") &&
        (selectedModel?.modalities as Record<string, unknown> | undefined)?.vision !== "available") {
      setMessage("The selected model does not have verified vision support"); return;
    }
    if (await onSend(text, attachments.map((attachment) => attachment.id))) {
      changeText(""); attachmentsRef.current = []; setAttachments([]); setMessage("");
    }
  };
  const remove = async (attachment: SafeAttachment) => {
    try {
      await window.localIntelligence.attachments.remove(attachment.id);
      const next = attachmentsRef.current.filter((item) => item.id !== attachment.id);
      attachmentsRef.current = next; setAttachments(next);
    } catch { setMessage(`Unable to remove ${attachment.name}`); }
  };
  const acceptFiles = async (files: FileList | File[]) => {
    const selected = Array.from(files);
    const existingBytes = attachmentsRef.current.reduce((sum, item) => sum + item.size, 0);
    if (attachmentsRef.current.length + selected.length > MAX_FILES) {
      setMessage("A turn may contain at most 8 attachments"); return;
    }
    if (existingBytes + selected.reduce((sum, file) => sum + file.size, 0) > MAX_TOTAL_BYTES) {
      setMessage("Turn attachments exceed the 40 MiB limit"); return;
    }
    for (const file of selected) await uploadFile(file);
  };

  return <div className="composer" data-testid="composer-dropzone"
    onDragOver={(event) => event.preventDefault()} onDrop={(event) => { event.preventDefault(); void acceptFiles(event.dataTransfer.files); }}>
    {attachments.length > 0 && <div className="attachment-chips" aria-label="Ready attachments">{attachments.map((attachment) =>
      <span className="attachment-chip" key={attachment.id}><span>{attachment.name}</span>
        <button type="button" aria-label={`Remove ${attachment.name}`} onClick={() => void remove(attachment)}>×</button></span>)}</div>}
    {uploading.length > 0 && <div className="uploading-files" role="status">Uploading {uploading.join(", ")}…</div>}
    <div className="composer-row">
      <button type="button" className="attach-button" aria-label="Attach files" disabled={busy} onClick={() => void pick()}>＋</button>
      <textarea aria-label="Message Local Intelligence" placeholder="Message Local Intelligence" value={text} disabled={busy}
        onChange={(event) => changeText(event.target.value)} onPaste={(event) => {
          if (event.clipboardData.files.length) { event.preventDefault(); void acceptFiles(event.clipboardData.files); }
        }} onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); void send(); }
        }} />
      <button type="button" className="send-button" aria-label="Send" disabled={busy || uploading.length > 0 || !text.trim()} onClick={() => void send()}>↑</button>
    </div>
    {message && <p className="composer-message" role="status">{message}</p>}
  </div>;
}
