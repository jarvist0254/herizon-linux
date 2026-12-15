"""Direct model selection exposes only runtime-advertised capabilities."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest


def test_ollama_catalog_preserves_vision_capability_per_concrete_tag():
    """Removing the capability field would make the GUI guess from a model family name."""
    from server.ollama_catalog import catalog_from_payload

    catalog = catalog_from_payload({"models": [
        {"name": "qwen36", "details": {"parameter_size": "26B"}, "capabilities": ["completion"]},
        {"name": "qwen38", "details": {"parameter_size": "27B"}, "capabilities": ["completion", "vision"]},
    ]})

    assert catalog == [
        {"id": "qwen36", "parameter_size": "26B", "capabilities": ["completion"], "vision": False},
        {"id": "qwen38", "parameter_size": "27B", "capabilities": ["completion", "vision"], "vision": True},
    ]


def test_gateway_resolves_a_runtime_catalogued_direct_model(monkeypatch):
    """An arbitrary tag must not bypass the daemon's concrete capability catalog."""
    from server import gateway
    from server import ollama_catalog

    monkeypatch.setattr(ollama_catalog, "model_by_id",
                        lambda model_id: {"id": model_id, "vision": False}
                        if model_id == "qwen36" else None)

    arm, metadata = gateway._resolve("ollama:qwen36")

    assert arm == "direct::qwen36"
    assert metadata == {"routed_by": "direct_ollama", "vision": False}


def test_direct_message_normalizer_keeps_a_pasted_image_as_input_not_rendered_output():
    """Replacing the data-url decode with plain text would silently discard the user's image."""
    from server.direct_chat import normalize_messages

    messages, has_image = normalize_messages([{
        "role": "user",
        "content": [
            {"type": "text", "text": "read this screenshot"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,aGVsbG8="}},
        ],
    }])

    assert has_image is True
    assert messages == [{"role": "user", "content": "read this screenshot", "images": ["aGVsbG8="]}]


class _Request:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def test_direct_vision_request_reaches_the_selected_model_without_a_sandbox(monkeypatch):
    """If this branch used a recipe, an image would be dropped before Ollama receives it."""
    from farm import client as farm_client
    from server import gateway

    captured = {}

    class FakeClient:
        def __init__(self, tag, **options):
            captured["tag"] = tag

        async def chat(self, messages, **options):
            captured["messages"] = messages
            return {"role": "assistant", "content": "I can inspect it."}, SimpleNamespace(
                as_dict=lambda: {"input_tokens": 4, "output_tokens": 3})

    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::vision-model", {
        "routed_by": "direct_ollama", "vision": True}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client, "LocalClient", FakeClient)

    response = asyncio.run(gateway.chat_completions(_Request({
        "model": "ollama:vision-model",
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "read it"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,aGVsbG8="}},
        ]}],
    })))

    payload = json.loads(response.body)
    assert captured == {"tag": "vision-model", "messages": [
        {"role": "user", "content": "read it", "images": ["aGVsbG8="]}]}
    assert payload["choices"][0]["message"]["content"] == "I can inspect it."


def test_direct_text_model_refuses_pasted_image(monkeypatch):
    """Dropping the vision gate would send an image to a model that cannot inspect it."""
    from fastapi import HTTPException
    from server import gateway

    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::text-model", {
        "routed_by": "direct_ollama", "vision": False}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(gateway.chat_completions(_Request({
            "model": "ollama:text-model",
            "messages": [{"role": "user", "content": [{
                "type": "image_url", "image_url": {"url": "data:image/png;base64,aGVsbG8="},
            }]}],
        })))

    assert exc.value.status_code == 422


def test_direct_vision_request_accepts_durable_image_attachments(monkeypatch, tmp_path):
    """Durable local image blobs reach Ollama without replacing pasted data-URL support."""
    from farm import client as farm_client
    from li.conversations import ConversationStore
    from server.attachments import AttachmentStore
    from server import gateway

    conversations = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = conversations.create("vision")
    attachment = AttachmentStore(tmp_path / "attachments", conversations).create_draft(
        conversation.id, name="screen.png", mime_type="image/png", data=b"durable-image")
    captured = {}

    class FakeClient:
        def __init__(self, tag, **options):
            captured["tag"] = tag

        async def chat(self, messages, **options):
            captured["messages"] = messages
            return {"role": "assistant", "content": "seen"}, SimpleNamespace(
                as_dict=lambda: {"input_tokens": 2, "output_tokens": 1})

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "ATTACHMENTS_ROOT", tmp_path / "attachments")
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::vision-model", {"vision": True}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client, "LocalClient", FakeClient)

    asyncio.run(gateway.chat_completions(_Request({
        "model": "ollama:vision-model", "conversation_id": conversation.id,
        "attachment_ids": [attachment.id],
        "messages": [{"role": "user", "content": "read the durable image"}],
    })))

    assert captured == {"tag": "vision-model", "messages": [{
        "role": "user", "content": "read the durable image",
        "images": ["ZHVyYWJsZS1pbWFnZQ=="],
    }]}
    verified_store = ConversationStore(tmp_path / "conversations.sqlite3")
    linked = AttachmentStore(tmp_path / "attachments", verified_store).get(attachment.id)
    assert next(message for message in verified_store.messages(conversation.id)
                if message.id == linked.message_id).content == "read the durable image"


def test_direct_attachment_inference_failure_releases_the_draft(monkeypatch, tmp_path):
    from farm import client as farm_client
    from fastapi import HTTPException
    from li.conversations import ConversationStore
    from server.attachments import AttachmentStore
    from server import gateway

    conversations = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = conversations.create("failure")
    attachment = AttachmentStore(tmp_path / "attachments", conversations).create_draft(
        conversation.id, name="screen.png", mime_type="image/png", data=b"image")

    class FailingClient:
        def __init__(self, _tag, **options):
            pass
        async def chat(self, _messages, **options):
            raise RuntimeError("offline")

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "ATTACHMENTS_ROOT", tmp_path / "attachments")
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::vision", {"vision": True}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client, "LocalClient", FailingClient)

    with pytest.raises(HTTPException, match="failed"):
        asyncio.run(gateway.chat_completions(_Request({"model": "ollama:vision", "conversation_id": conversation.id,
            "attachment_ids": [attachment.id], "messages": [{"role": "user", "content": "read"}]})))

    verified = AttachmentStore(tmp_path / "attachments", ConversationStore(tmp_path / "conversations.sqlite3"))
    assert verified.get(attachment.id).message_id is None
    assert verified.reserve_images(conversation.id, [attachment.id])[1] == ["aW1hZ2U="]
    assert ConversationStore(tmp_path / "conversations.sqlite3").messages(conversation.id) == []


@pytest.mark.parametrize("state", ["reserved", "deleted"])
def test_unusable_durable_attachment_is_rejected_before_model_or_journal(monkeypatch, tmp_path, state):
    from farm import client as farm_client
    from fastapi import HTTPException
    from li.conversations import ConversationStore
    from server.attachments import AttachmentStore
    from server import gateway

    conversations = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = conversations.create("preflight")
    attachments = AttachmentStore(tmp_path / "attachments", conversations)
    attachment = attachments.create_draft(conversation.id, name="screen.png", mime_type="image/png", data=b"image")
    if state == "reserved":
        attachments.reserve_images(conversation.id, [attachment.id])
    else:
        attachments.delete_draft(attachment.id)
    calls = []

    class Model:
        def __init__(self, _tag, **options):
            calls.append("constructed")
        async def chat(self, _messages, **options):
            calls.append("called")

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "ATTACHMENTS_ROOT", tmp_path / "attachments")
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::vision", {"vision": True}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client, "LocalClient", Model)

    with pytest.raises(HTTPException):
        asyncio.run(gateway.chat_completions(_Request({"model": "ollama:vision", "conversation_id": conversation.id,
            "attachment_ids": [attachment.id], "messages": [{"role": "user", "content": "read"}]})))

    assert calls == []
    assert conversations.messages(conversation.id) == []


@pytest.mark.parametrize("stage", ["normalize", "vision", "persistent", "finalize"])
def test_post_reservation_failures_release_the_draft(monkeypatch, tmp_path, stage):
    from farm import client as farm_client
    from fastapi import HTTPException
    from li.conversations import ConversationStore
    from server import direct_chat, gateway
    from server.attachments import AttachmentStore

    conversations = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = conversations.create("cleanup")
    attachments = AttachmentStore(tmp_path / "attachments", conversations)
    attachment = attachments.create_draft(conversation.id, name="screen.png", mime_type="image/png", data=b"image")
    calls = []

    class Model:
        def __init__(self, _tag, **options):
            calls.append("constructed")
        async def chat(self, _messages, **options):
            calls.append("called")
            return {"role": "assistant", "content": "answer"}, SimpleNamespace(
                as_dict=lambda: {"input_tokens": 1, "output_tokens": 1})

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "ATTACHMENTS_ROOT", tmp_path / "attachments")
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client, "LocalClient", Model)
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::vision", {"vision": True}))
    if stage == "normalize":
        monkeypatch.setattr(direct_chat, "normalize_messages", lambda *_a: (_ for _ in ()).throw(ValueError("bad image")))
    elif stage == "vision":
        monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::text", {"vision": False}))
    if stage == "persistent":
        monkeypatch.setattr(gateway, "_persistent_direct_messages", lambda *_a, **_kw: (_ for _ in ()).throw(
            HTTPException(422, "bad persistent request")))
    if stage == "finalize":
        monkeypatch.setattr(AttachmentStore, "finalize_turn", lambda *_a: (_ for _ in ()).throw(ValueError("finalize")))

    with pytest.raises(HTTPException):
        asyncio.run(gateway.chat_completions(_Request({"model": "ollama:model", "conversation_id": conversation.id,
            "attachment_ids": [attachment.id], "messages": [{"role": "user", "content": "read"}]})))

    verified = AttachmentStore(tmp_path / "attachments", ConversationStore(tmp_path / "conversations.sqlite3"))
    retry_reservation, retry_images = verified.reserve_images(conversation.id, [attachment.id])
    assert retry_images == ["aW1hZ2U="]
    verified.release_reservation(retry_reservation)
    verified.delete_draft(attachment.id)
    assert verified.get(attachment.id) is None
    if stage != "finalize":
        assert calls == []
    else:
        assert calls == ["constructed", "called"]
    assert ConversationStore(tmp_path / "conversations.sqlite3").messages(conversation.id) == []


def test_direct_gateway_conversation_reuses_prior_turns_and_persists_the_reply(monkeypatch, tmp_path):
    from farm import client as farm_client
    from li.conversations import ConversationStore
    from server import gateway

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("Desktop chat")
    calls = []

    class FakeClient:
        def __init__(self, _tag, **options):
            pass

        async def chat(self, messages, **options):
            calls.append(messages)
            return {"role": "assistant", "content": f"reply {len(calls)}"}, SimpleNamespace(
                as_dict=lambda: {"input_tokens": 4, "output_tokens": 3})

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::text-model", {
        "routed_by": "direct_ollama", "vision": False}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client, "LocalClient", FakeClient)

    first = {"model": "ollama:text-model", "conversation_id": conversation.id,
             "messages": [{"role": "user", "content": "first question"}]}
    second = {"model": "ollama:text-model", "conversation_id": conversation.id,
              "messages": [{"role": "user", "content": "follow-up"}]}
    asyncio.run(gateway.chat_completions(_Request(first)))
    response = asyncio.run(gateway.chat_completions(_Request(second)))

    assert calls[1] == [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "reply 1"},
        {"role": "user", "content": "follow-up"},
    ]
    assert json.loads(response.body)["farm"]["conversation_id"] == conversation.id
    assert [message.content for message in store.messages(conversation.id)] == [
        "first question", "reply 1", "follow-up", "reply 2"
    ]


def test_persistent_direct_chat_can_opt_into_manifest_file_context(monkeypatch, tmp_path):
    from farm import client as farm_client
    from li.conversations import ConversationStore
    from server import gateway

    conversation = ConversationStore(tmp_path / "conversations.sqlite3").create("retrieval")
    captured = []

    class FakeClient:
        def __init__(self, _tag, **options):
            pass

        async def chat(self, messages, **options):
            captured.extend(messages)
            return {"role": "assistant", "content": "grounded"}, SimpleNamespace(
                as_dict=lambda: {"input_tokens": 4, "output_tokens": 1})

    hit = type("Hit", (), {"path": "E:\\project\\answer.md", "line_start": 7, "line_end": 9,
                             "excerpt": "durable decision evidence", "content_hash": "sha256:abc",
                             "generation": "2026-09-03T00:00:00Z"})()
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "_local_retriever", lambda: type("R", (), {
        "search": lambda _self, query, limit: [hit] if (query, limit) == ("durable decision", 3) else []})())
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::text-model", {
        "routed_by": "direct_ollama", "vision": False}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client, "LocalClient", FakeClient)

    response = asyncio.run(gateway.chat_completions(_Request({
        "model": "ollama:text-model", "conversation_id": conversation.id, "local_retrieval": True,
        "messages": [{"role": "user", "content": "durable decision"}],
    })))

    payload = json.loads(response.body)
    assert any(item["role"] == "system" and "answer.md:7-9" in item["content"] for item in captured)
    assert payload["farm"]["retrieval_sources"] == [{"path": "E:\\project\\answer.md",
        "line_start": 7, "line_end": 9, "excerpt": "durable decision evidence",
        "content_hash": "sha256:abc", "generation": "2026-09-03T00:00:00Z"}]
