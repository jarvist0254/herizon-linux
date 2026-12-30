"""Local, content-addressed conversation attachments with no path escape hatch.

WORK-08 Linux-native adapter of the read-only ``server/attachments.py`` original
(SHA-256 4a24da4de8824a40b096d7c381ce98f57473fc290a70febf2dcc8377784342e1).
Limits and lexical refusals are kept verbatim so archive validation stays
identical; only the import location changes, so the portable feature no longer
needs the optional ``server`` package.  The Windows-flavored guards (drive
prefixes, backslashes, trailing dots/spaces, reserved device names) are retained
deliberately: a bundle written here may be read on any host, and a stricter
validator must not be relaxed to suit the local platform.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import tempfile
import threading
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from xml.etree import ElementTree

if TYPE_CHECKING:
    from li.conversations import ConversationStore


MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
MAX_TURN_ATTACHMENTS = 8
MAX_TURN_BYTES = 40 * 1024 * 1024
MAX_EXTRACTED_CHARS = 100_000
MAX_DOCX_EXPANDED_BYTES = 20 * 1024 * 1024
MAX_ATTACHMENT_CONTEXT_CHARS = 8_000

IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TEXT_MIMES = frozenset({"application/json", "text/csv", "application/csv"})
SECRET_NAME = re.compile(r"(^\.env(?:\.|$)|id_rsa|credential|secret|token|\.pem$|\.key$|\.p12$)", re.I)
EXECUTABLE_SUFFIXES = frozenset({".exe", ".dll", ".msi", ".bat", ".cmd", ".ps1", ".sh", ".com", ".scr"})
_ROOT_LOCKS: dict[str, threading.RLock] = {}
_ROOT_LOCKS_GUARD = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class Attachment:
    id: str
    conversation_id: str
    message_id: int | None
    original_name: str
    mime_type: str
    size_bytes: int
    sha256: str
    relative_path: str
    kind: str
    extraction_status: str
    created_at: str


class AttachmentStore:
    """Owns attachment files while ConversationStore owns the one SQLite schema."""

    def __init__(self, root: Path, conversation_store: "ConversationStore"):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.conversation_store = conversation_store
        self._conn = conversation_store._conn

    def _root_lock(self) -> threading.RLock:
        with _ROOT_LOCKS_GUARD:
            return _ROOT_LOCKS.setdefault(str(self.root), threading.RLock())

    @staticmethod
    def _attachment(row) -> Attachment:
        return Attachment(id=row["id"], conversation_id=row["conversation_id"],
                          message_id=row["message_id"], original_name=row["original_name"],
                          mime_type=row["mime_type"], size_bytes=row["size_bytes"],
                          sha256=row["sha256"], relative_path=row["relative_path"],
                          kind=row["kind"], extraction_status=row["extraction_status"],
                          created_at=row["created_at"])

    def get(self, attachment_id: str) -> Attachment | None:
        row = self._conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        return self._attachment(row) if row is not None else None

    def resolve_relative(self, relative_path: str) -> Path:
        candidate = (self.root / relative_path).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise ValueError("attachment path is not contained by the attachment root")
        return candidate

    @staticmethod
    def _classify(name: str, mime_type: str) -> str:
        suffix = Path(name).suffix.lower()
        lowered = name.lower()
        if not name or "\\" in name or re.match(r"^[A-Za-z]:", name) or Path(name).name != name:
            raise ValueError("attachment path-like names are refused")
        if SECRET_NAME.search(lowered):
            raise ValueError("secret-named attachments are refused")
        if suffix in EXECUTABLE_SUFFIXES or mime_type in {"application/x-msdownload", "application/x-dosexec"}:
            raise ValueError("unsupported executable attachment")
        if mime_type in IMAGE_MIMES:
            return "image"
        if mime_type == "application/pdf" or mime_type == DOCX_MIME:
            return "document"
        if mime_type.startswith("text/") or mime_type in TEXT_MIMES or suffix in {
                ".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".md", ".json", ".csv"}:
            return "text"
        raise ValueError("unsupported attachment type")

    @staticmethod
    def _extract(kind: str, mime_type: str, data: bytes) -> tuple[str, str | None]:
        try:
            if kind == "image":
                return "not_applicable", None
            if mime_type == "application/pdf":
                from pypdf import PdfReader
                text = "\n".join((page.extract_text() or "") for page in PdfReader(__import__("io").BytesIO(data)).pages)
            elif mime_type == DOCX_MIME:
                with zipfile.ZipFile(__import__("io").BytesIO(data)) as archive:
                    info = archive.getinfo("word/document.xml")
                    if info.file_size > MAX_DOCX_EXPANDED_BYTES:
                        raise ValueError("DOCX text is too large")
                    root = ElementTree.fromstring(archive.read(info))
                text = "".join((node.text or "") for node in root.iter() if node.tag.endswith("}t"))
            else:
                text = data.decode("utf-8")
            return "extracted", text[:MAX_EXTRACTED_CHARS]
        except Exception as exc:  # metadata and blob remain durable even when extraction cannot run
            return f"failed:{type(exc).__name__}", None

    def _write_blob(self, digest: str, data: bytes) -> str:
        relative = f"blobs/{digest[:2]}/{digest}"
        target = self.resolve_relative(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            descriptor, temporary = tempfile.mkstemp(prefix=".upload-", dir=target.parent)
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, target)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        return relative

    def create_draft(self, conversation_id: str, *, name: str, mime_type: str, data: bytes) -> Attachment:
        with self._root_lock():
            return self._create_draft(conversation_id, name=name, mime_type=mime_type, data=data)

    def _create_draft(self, conversation_id: str, *, name: str, mime_type: str, data: bytes) -> Attachment:
        self.conversation_store._require(conversation_id)
        if not isinstance(name, str) or not isinstance(mime_type, str) or not isinstance(data, bytes):
            raise ValueError("attachment name, MIME type, and data are required")
        if len(data) > MAX_ATTACHMENT_BYTES:
            raise ValueError("attachment exceeds the 20 MiB limit")
        kind = self._classify(name, mime_type.lower().strip())
        digest = hashlib.sha256(data).hexdigest()
        relative = self._write_blob(digest, data)
        status, extracted = self._extract(kind, mime_type.lower().strip(), data)
        attachment = Attachment(id=str(uuid.uuid4()), conversation_id=conversation_id, message_id=None,
                                original_name=name, mime_type=mime_type.lower().strip(), size_bytes=len(data),
                                sha256=digest, relative_path=relative, kind=kind,
                                extraction_status=status, created_at=_now())
        with self._conn:
            self._conn.execute(
                "INSERT INTO attachments(id, conversation_id, message_id, original_name, mime_type, "
                "size_bytes, sha256, relative_path, kind, extraction_status, extracted_text, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (attachment.id, attachment.conversation_id, None, attachment.original_name,
                 attachment.mime_type, attachment.size_bytes, attachment.sha256, attachment.relative_path,
                 attachment.kind, attachment.extraction_status, extracted, attachment.created_at))
        return attachment

    def create_draft_base64(self, conversation_id: str, *, name: str, mime_type: str,
                            data_base64: str) -> Attachment:
        if not isinstance(data_base64, str):
            raise ValueError("attachment data_base64 must be text")
        if len(data_base64) > 4 * ((MAX_ATTACHMENT_BYTES + 2) // 3):
            raise ValueError("attachment exceeds the 20 MiB limit")
        try:
            data = base64.b64decode(data_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("attachment data is not valid base64") from exc
        return self.create_draft(conversation_id, name=name, mime_type=mime_type, data=data)

    def attach_to_message(self, attachment_id: str, message_id: int) -> Attachment:
        attachment = self.get(attachment_id)
        if attachment is None:
            raise KeyError(f"unknown attachment: {attachment_id}")
        if attachment.message_id is not None:
            if attachment.message_id == message_id:
                return attachment
            raise ValueError("attached drafts cannot be reassigned")
        if self._conn.execute("SELECT reservation_id FROM attachments WHERE id = ?", (attachment_id,)).fetchone()["reservation_id"]:
            raise ValueError("reserved drafts cannot be reassigned")
        row = self._conn.execute("SELECT conversation_id FROM messages WHERE id = ?", (message_id,)).fetchone()
        if row is None or row["conversation_id"] != attachment.conversation_id:
            raise ValueError("attachment message must belong to its conversation")
        with self._conn:
            self._conn.execute("UPDATE attachments SET message_id = ? WHERE id = ?", (message_id, attachment_id))
        return self.get(attachment_id)  # type: ignore[return-value]

    def delete_draft(self, attachment_id: str) -> None:
        with self._root_lock():
            self._delete_draft(attachment_id)

    def _delete_draft(self, attachment_id: str) -> None:
        attachment = self.get(attachment_id)
        if attachment is None:
            raise KeyError(f"unknown attachment: {attachment_id}")
        if attachment.message_id is not None:
            raise ValueError("attached drafts cannot be deleted")
        row = self._conn.execute("SELECT reservation_id FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        if row and row["reservation_id"]:
            raise ValueError("reserved drafts cannot be deleted")
        with self._conn:
            self._conn.execute("DELETE FROM attachments WHERE id = ?", (attachment_id,))
        still_referenced = self._conn.execute(
            "SELECT 1 FROM attachments WHERE sha256 = ? LIMIT 1", (attachment.sha256,)).fetchone()
        if still_referenced is None:
            self.resolve_relative(attachment.relative_path).unlink(missing_ok=True)

    def image_payloads(self, conversation_id: str, attachment_ids: list[str]) -> list[str]:
        if not isinstance(attachment_ids, list) or not all(isinstance(item, str) for item in attachment_ids):
            raise ValueError("attachment_ids must be a list of IDs")
        if len(attachment_ids) > MAX_TURN_ATTACHMENTS:
            raise ValueError("a turn may contain at most 8 attachments")
        attachments: list[Attachment] = []
        for attachment_id in attachment_ids:
            attachment = self.get(attachment_id)
            if attachment is None:
                raise KeyError(f"unknown attachment: {attachment_id}")
            if attachment.conversation_id != conversation_id or attachment.kind != "image":
                raise ValueError("attachment is not an image in this conversation")
            attachments.append(attachment)
        if sum(item.size_bytes for item in attachments) > MAX_TURN_BYTES:
            raise ValueError("turn attachments exceed the 40 MiB limit")
        return [base64.b64encode(self.resolve_relative(item.relative_path).read_bytes()).decode("ascii")
                for item in attachments]

    def reserve_images(self, conversation_id: str, attachment_ids: list[str]) -> tuple[str, list[str]]:
        """Atomically claim fresh image drafts before a model can consume them."""
        with self._root_lock():
            payloads = self.image_payloads(conversation_id, attachment_ids)
            token = str(uuid.uuid4())
            with self._conn:
                for attachment_id in attachment_ids:
                    cursor = self._conn.execute(
                        "UPDATE attachments SET reservation_id = ? WHERE id = ? "
                        "AND conversation_id = ? AND message_id IS NULL AND reservation_id IS NULL",
                        (token, attachment_id, conversation_id))
                    if cursor.rowcount != 1:
                        raise ValueError("attachment is already attached or reserved")
            return token, payloads

    def reserve_for_turn(self, conversation_id: str, attachment_ids: list[str]) -> tuple[str, list[str], list[dict[str, str]]]:
        """Atomically claim mixed drafts and return path-free bounded model input."""
        if not isinstance(attachment_ids, list) or not all(isinstance(item, str) for item in attachment_ids):
            raise ValueError("attachment_ids must be a list of IDs")
        if not attachment_ids or len(attachment_ids) > MAX_TURN_ATTACHMENTS:
            raise ValueError("a turn may contain between 1 and 8 attachments")
        with self._root_lock():
            rows = []
            for attachment_id in attachment_ids:
                row = self._conn.execute(
                    "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
                ).fetchone()
                if row is None:
                    raise KeyError(f"unknown attachment: {attachment_id}")
                if row["conversation_id"] != conversation_id:
                    raise ValueError("attachment does not belong to this conversation")
                if row["message_id"] is not None or row["reservation_id"] is not None:
                    raise ValueError("attachment is already attached or reserved")
                rows.append(row)
            if sum(int(row["size_bytes"]) for row in rows) > MAX_TURN_BYTES:
                raise ValueError("turn attachments exceed the 40 MiB limit")

            images: list[str] = []
            contexts: list[dict[str, str]] = []
            remaining = MAX_ATTACHMENT_CONTEXT_CHARS
            for row in rows:
                if row["kind"] == "image":
                    images.append(base64.b64encode(
                        self.resolve_relative(row["relative_path"]).read_bytes()).decode("ascii"))
                    continue
                extracted = row["extracted_text"]
                if not isinstance(extracted, str):
                    raise ValueError(f"text extraction is unavailable for {row['original_name']}")
                content = extracted[:remaining]
                remaining -= len(content)
                contexts.append({"id": row["id"], "label": row["original_name"], "content": content})

            token = str(uuid.uuid4())
            with self._conn:
                for attachment_id in attachment_ids:
                    cursor = self._conn.execute(
                        "UPDATE attachments SET reservation_id = ? WHERE id = ? "
                        "AND conversation_id = ? AND message_id IS NULL AND reservation_id IS NULL",
                        (token, attachment_id, conversation_id))
                    if cursor.rowcount != 1:
                        raise ValueError("attachment is already attached or reserved")
            return token, images, contexts

    def release_reservation(self, token: str) -> None:
        with self._root_lock(), self._conn:
            self._conn.execute("UPDATE attachments SET reservation_id = NULL WHERE reservation_id = ?", (token,))

    def finalize_turn(self, conversation_id: str, attachment_ids: list[str], token: str,
                      user_content: str, assistant_content: str, model: str):
        """Commit the two immutable rows and their reserved attachment links together."""
        from li.conversations import Message
        with self._root_lock(), self._conn:
            prior = self._conn.execute(
                "SELECT model FROM messages WHERE conversation_id = ? AND role = 'assistant' "
                "AND model IS NOT NULL ORDER BY id DESC LIMIT 1", (conversation_id,)).fetchone()
            now = _now()
            user_cursor = self._conn.execute(
                "INSERT INTO messages(conversation_id, role, content, model, created_at) VALUES (?, 'user', ?, NULL, ?)",
                (conversation_id, user_content, now))
            user_id = int(user_cursor.lastrowid)
            assistant_cursor = self._conn.execute(
                "INSERT INTO messages(conversation_id, role, content, model, created_at) VALUES (?, 'assistant', ?, ?, ?)",
                (conversation_id, assistant_content, model, now))
            for attachment_id in attachment_ids:
                cursor = self._conn.execute(
                    "UPDATE attachments SET message_id = ?, reservation_id = NULL WHERE id = ? "
                    "AND conversation_id = ? AND message_id IS NULL AND reservation_id = ?",
                    (user_id, attachment_id, conversation_id, token))
                if cursor.rowcount != 1:
                    raise ValueError("attachment reservation could not be finalized")
            if prior is not None and prior["model"] != model:
                self._conn.execute("INSERT INTO switches(conversation_id, source, target, created_at) VALUES (?, ?, ?, ?)",
                                   (conversation_id, prior["model"], model, now))
            self._conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
        return (Message(user_id, conversation_id, "user", user_content, None, now),
                Message(int(assistant_cursor.lastrowid), conversation_id, "assistant", assistant_content, model, now))
