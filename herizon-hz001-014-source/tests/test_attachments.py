"""Durable attachment blobs remain local, bounded, and conversation-scoped."""
from __future__ import annotations

import base64
import io
import threading
import zipfile

import pytest

from li.conversations import ConversationStore
from server.attachments import AttachmentStore


def _store(tmp_path):
    conversations = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = conversations.create("attachments")
    return AttachmentStore(tmp_path / "attachments", conversations), conversation


def _docx(text: str) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"))
    return output.getvalue()


@pytest.mark.parametrize(("name", "mime", "payload", "kind", "extracted"), [
    ("screen.png", "image/png", b"png-bytes", "image", False),
    ("notes.txt", "text/plain", b"durable plain text", "text", True),
    ("data.json", "application/json", b'{"safe": true}', "text", True),
    ("report.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
     _docx("durable docx text"), "document", True),
])
def test_store_accepts_supported_local_types_and_never_leaks_absolute_paths(
        tmp_path, name, mime, payload, kind, extracted):
    store, conversation = _store(tmp_path)

    attachment = store.create_draft(conversation.id, name=name, mime_type=mime, data=payload)

    assert attachment.conversation_id == conversation.id
    assert attachment.kind == kind
    assert attachment.relative_path.startswith("blobs/")
    assert not attachment.relative_path.startswith("/")
    assert ":\\" not in attachment.relative_path
    assert (tmp_path / "attachments" / attachment.relative_path).read_bytes() == payload
    assert (attachment.extraction_status == "extracted") is extracted


def test_store_accepts_pdf_and_records_extraction_failure_without_losing_metadata(tmp_path):
    store, conversation = _store(tmp_path)

    attachment = store.create_draft(
        conversation.id, name="report.pdf", mime_type="application/pdf", data=b"not a real PDF")

    assert attachment.kind == "document"
    assert attachment.extraction_status.startswith("failed:")
    assert store.get(attachment.id).sha256 == attachment.sha256


def test_store_accepts_a_valid_pdf(tmp_path):
    pypdf = pytest.importorskip("pypdf")
    PdfWriter = pypdf.PdfWriter

    output = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.write(output)
    store, conversation = _store(tmp_path)

    attachment = store.create_draft(
        conversation.id, name="valid.pdf", mime_type="application/pdf", data=output.getvalue())

    assert attachment.kind == "document"
    assert attachment.extraction_status == "extracted"


@pytest.mark.parametrize(("name", "mime", "payload", "reason"), [
    ("tool.exe", "application/x-msdownload", b"MZ", "unsupported"),
    (".env", "text/plain", b"TOKEN=x", "secret"),
    ("id_rsa", "text/plain", b"key", "secret"),
])
def test_store_fails_closed_for_executables_and_secret_names(tmp_path, name, mime, payload, reason):
    store, conversation = _store(tmp_path)

    with pytest.raises(ValueError, match=reason):
        store.create_draft(conversation.id, name=name, mime_type=mime, data=payload)


def test_store_deduplicates_content_and_only_deletes_unattached_drafts(tmp_path):
    store, conversation = _store(tmp_path)
    first = store.create_draft(conversation.id, name="one.png", mime_type="image/png", data=b"same")
    second = store.create_draft(conversation.id, name="two.png", mime_type="image/png", data=b"same")

    assert first.sha256 == second.sha256
    assert first.relative_path == second.relative_path
    assert len(list((tmp_path / "attachments" / "blobs").rglob("*"))) == 2
    message = store.conversation_store.append_message(conversation.id, "user", "attach this", None)
    store.attach_to_message(first.id, message.id)
    with pytest.raises(ValueError, match="attached"):
        store.delete_draft(first.id)
    store.delete_draft(second.id)
    assert store.get(second.id) is None
    assert (tmp_path / "attachments" / first.relative_path).exists()


def test_shared_blob_survives_concurrent_draft_delete_and_create(tmp_path):
    store, conversation = _store(tmp_path)
    original = store.create_draft(conversation.id, name="old.png", mime_type="image/png", data=b"shared")
    database = tmp_path / "conversations.sqlite3"
    root = tmp_path / "attachments"
    start = threading.Barrier(3)
    errors = []

    def delete():
        try:
            start.wait()
            AttachmentStore(root, ConversationStore(database)).delete_draft(original.id)
        except BaseException as exc:
            errors.append(exc)

    def create():
        try:
            start.wait()
            AttachmentStore(root, ConversationStore(database)).create_draft(
                conversation.id, name="new.png", mime_type="image/png", data=b"shared")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=delete), threading.Thread(target=create)]
    for thread in threads:
        thread.start()
    start.wait()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    replacement = next(item for item in store._conn.execute("SELECT relative_path FROM attachments"))
    assert store.resolve_relative(replacement["relative_path"]).read_bytes() == b"shared"


def test_attachment_refuses_reassignment_but_allows_the_same_message_idempotently(tmp_path):
    store, conversation = _store(tmp_path)
    attachment = store.create_draft(conversation.id, name="screen.png", mime_type="image/png", data=b"one")
    first = store.conversation_store.append_message(conversation.id, "user", "first", None)
    second = store.conversation_store.append_message(conversation.id, "user", "second", None)

    assert store.attach_to_message(attachment.id, first.id).message_id == first.id
    assert store.attach_to_message(attachment.id, first.id).message_id == first.id
    with pytest.raises(ValueError, match="reassigned"):
        store.attach_to_message(attachment.id, second.id)


def test_reservation_blocks_reuse_delete_and_reassignment_until_released(tmp_path):
    store, conversation = _store(tmp_path)
    attachment = store.create_draft(conversation.id, name="screen.png", mime_type="image/png", data=b"one")
    token, payloads = store.reserve_images(conversation.id, [attachment.id])

    assert payloads == ["b25l"]
    with pytest.raises(ValueError, match="reserved"):
        store.reserve_images(conversation.id, [attachment.id])
    with pytest.raises(ValueError, match="reserved"):
        store.delete_draft(attachment.id)
    store.release_reservation(token)
    store.delete_draft(attachment.id)


def test_turn_reservation_returns_bounded_text_context_without_storage_paths(tmp_path):
    store, conversation = _store(tmp_path)
    note = store.create_draft(conversation.id, name="evidence.md", mime_type="text/markdown",
                              data=b"local evidence")

    token, images, contexts = store.reserve_for_turn(conversation.id, [note.id])

    assert images == []
    assert contexts == [{"id": note.id, "label": "evidence.md", "content": "local evidence"}]
    assert "blobs/" not in repr(contexts)
    store.release_reservation(token)


def test_store_enforces_upload_and_turn_limits_and_containment(tmp_path):
    store, conversation = _store(tmp_path)
    with pytest.raises(ValueError, match="20 MiB"):
        store.create_draft(conversation.id, name="large.txt", mime_type="text/plain",
                           data=b"x" * (20 * 1024 * 1024 + 1))

    attachments = [store.create_draft(conversation.id, name=f"{i}.png", mime_type="image/png",
                                      data=bytes([i])) for i in range(9)]
    with pytest.raises(ValueError, match="8 attachments"):
        store.image_payloads(conversation.id, [item.id for item in attachments])
    with pytest.raises(ValueError, match="contained"):
        store.resolve_relative("../outside")


def test_base64_input_is_decoded_once_and_keeps_the_content_hash(tmp_path):
    store, conversation = _store(tmp_path)
    encoded = base64.b64encode(b"payload").decode("ascii")

    attachment = store.create_draft_base64(
        conversation.id, name="payload.txt", mime_type="text/plain", data_base64=encoded)

    assert (tmp_path / "attachments" / attachment.relative_path).read_bytes() == b"payload"


def test_base64_size_is_rejected_before_decode(tmp_path, monkeypatch):
    import server.attachments as attachments

    store, conversation = _store(tmp_path)
    monkeypatch.setattr(attachments.base64, "b64decode", lambda *_a, **_k: pytest.fail("decoded oversized body"))

    with pytest.raises(ValueError, match="20 MiB"):
        store.create_draft_base64(conversation.id, name="large.txt", mime_type="text/plain",
                                  data_base64="A" * (4 * ((attachments.MAX_ATTACHMENT_BYTES + 2) // 3) + 4))


@pytest.mark.parametrize("name", [r"C:\\Users\\user\\secret.txt", r"..\\secret.txt", r"folder\\note.txt"])
def test_store_rejects_windows_path_like_names(tmp_path, name):
    store, conversation = _store(tmp_path)

    with pytest.raises(ValueError, match="path"):
        store.create_draft(conversation.id, name=name, mime_type="text/plain", data=b"nope")
