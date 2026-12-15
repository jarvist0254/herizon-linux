from pathlib import Path

import pytest

from li.conversations import ConversationStore


def test_conversation_store_close_is_idempotent(tmp_path: Path):
    store = ConversationStore(tmp_path / "close.sqlite3")
    store.close(); store.close()


def test_raw_messages_survive_checkpoint_and_model_switch(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("recipe handoff")
    first = store.append_message(
        conversation.id, "user", "Remember the manifest boundary.", "qwen-3.6"
    )
    second = store.append_message(
        conversation.id, "assistant", "I will retain raw history.", "qwen-3.6"
    )

    store.record_switch(conversation.id, "qwen-3.6", "agents-a1-gemma-4b")
    checkpoint = store.checkpoint(
        conversation.id,
        {"facts": ["manifest boundary"], "decisions": [], "tasks": [],
         "constraints": [], "references": []},
        first.id,
        second.id,
        "sha256:checkpoint-source",
    )

    assert [message.content for message in store.recent(conversation.id, 10)] == [
        "Remember the manifest boundary.", "I will retain raw history."
    ]
    assert store.switches(conversation.id)[0].target == "agents-a1-gemma-4b"
    assert checkpoint.start_message_id == first.id
    assert checkpoint.end_message_id == second.id


def test_unknown_conversation_and_invalid_role_are_rejected(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("validation")

    with pytest.raises(KeyError):
        store.append_message("missing", "user", "hello", None)
    with pytest.raises(ValueError, match="role"):
        store.append_message(conversation.id, "tool", "hello", None)


def test_record_turn_preserves_raw_turns_and_records_a_model_switch(tmp_path: Path):
    from li.cli import record_turn

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("Persistent work")

    first_turn = record_turn(store, conversation.id, "first question", "first answer", "qwen3.5:4b")
    second_turn = record_turn(store, conversation.id, "follow-up", "second answer", "qwen3.6:27b")

    assert [(message.role, message.content, message.model)
            for message in store.messages(conversation.id)] == [
                ("user", "first question", None),
                ("assistant", "first answer", "qwen3.5:4b"),
                ("user", "follow-up", None),
                ("assistant", "second answer", "qwen3.6:27b"),
            ]
    assert [(switch.source, switch.target) for switch in store.switches(conversation.id)] == [
        ("qwen3.5:4b", "qwen3.6:27b")
    ]
    assert first_turn[0].content == "first question"
    assert second_turn[0].content == "follow-up"


def test_record_turn_rolls_back_both_messages_if_assistant_insert_fails(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("Atomic turn")
    store._conn.execute(
        "CREATE TRIGGER fail_assistant BEFORE INSERT ON messages "
        "WHEN NEW.role = 'assistant' BEGIN SELECT RAISE(ABORT, 'forced assistant failure'); END"
    )

    with pytest.raises(Exception, match="forced assistant failure"):
        store.record_turn(conversation.id, "question", "answer", "local-model")

    assert store.messages(conversation.id) == []


def test_record_active_turn_is_a_noop_until_a_conversation_is_selected(monkeypatch, tmp_path: Path):
    import li.cli as cli

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("selected")
    monkeypatch.setattr(cli, "_conversation_store", lambda: store)
    monkeypatch.setattr(cli, "active_conversation_id", lambda: None)
    assert cli.record_active_turn("question", "answer", "qwen3.5:4b") is False

    monkeypatch.setattr(cli, "active_conversation_id", lambda: conversation.id)
    assert cli.record_active_turn("question", "answer", "qwen3.5:4b") is True
    assert [message.content for message in store.messages(conversation.id)] == ["question", "answer"]
