from pathlib import Path

from li.context import assemble, compress_due
from li.conversations import ConversationStore


def test_assembler_rejects_unbroken_unicode_overflow_without_touching_history(tmp_path):
    import pytest
    from li.context_policy import text_token_bound
    store = ConversationStore(tmp_path / "isolated.sqlite3")
    conversation = store.create("unicode")
    with pytest.raises(ValueError, match="query exceeds"):
        assemble(store, conversation.id, "漢" * 100, 200, 50, lambda _: [],
                 count_tokens=text_token_bound)
    assert store.messages(conversation.id) == []


def test_evidence_has_reserved_space_even_when_recent_history_is_long(tmp_path):
    from li.context_policy import text_token_bound
    store = ConversationStore(tmp_path / "isolated.sqlite3")
    conversation = store.create("evidence")
    store.append_message(conversation.id, "assistant", "h" * 100, "model")
    package = assemble(store, conversation.id, "query", 150, 30,
                       lambda _: [("file:a", "e" * 40), ("file:b", "b" * 40)],
                       count_tokens=text_token_bound, evidence_budget=50)
    assert "file:a" in package.source_ids
    assert "file:b" not in package.source_ids
    assert package.messages[-1] == {"role": "user", "content": "query"}
    assert package.budget["evidence_used"] == 40
    assert package.budget["used"] <= 120
    assert len(store.messages(conversation.id)) == 1


def test_assembler_preserves_recent_history_and_reserves_response_budget(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("handoff")
    old = store.append_message(conversation.id, "user", "older deployment decision", "qwen")
    store.append_message(conversation.id, "assistant", "recent response", "qwen")

    package = assemble(
        store, conversation.id, "what was the deployment decision?",
        context_budget=40, response_reserve=10,
        retrieve=lambda _query: [(old.id, "older deployment decision")],
    )

    assert package.budget["input_limit"] == 30
    assert any(message["content"] == "recent response" for message in package.messages)
    assert old.id in package.source_ids
    assert package.budget["used"] <= package.budget["input_limit"]


def test_compression_creates_checkpoint_without_deleting_raw_messages(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("compression")
    first = store.append_message(conversation.id, "user", "first durable fact", "qwen")
    store.append_message(conversation.id, "assistant", "second durable fact", "qwen")

    checkpoint = compress_due(
        store, conversation.id,
        compressor=lambda messages: {
            "facts": [message.content for message in messages], "decisions": [],
            "tasks": [], "constraints": [], "references": [],
        },
        threshold_tokens=1,
    )

    assert checkpoint is not None
    assert checkpoint.start_message_id == first.id
    assert [message.content for message in store.recent(conversation.id, 10)] == [
        "first durable fact", "second durable fact"
    ]


def test_compression_failure_preserves_raw_history(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("compression failure")
    store.append_message(conversation.id, "user", "do not lose this", "qwen")

    checkpoint = compress_due(
        store, conversation.id,
        compressor=lambda _messages: (_ for _ in ()).throw(RuntimeError("offline")),
        threshold_tokens=1,
    )

    assert checkpoint is None
    assert [message.content for message in store.recent(conversation.id, 10)] == ["do not lose this"]
