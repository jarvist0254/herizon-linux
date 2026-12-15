"""Additive organization preserves the existing durable conversation journal."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from li.conversations import ConversationStore


def test_legacy_schema_migrates_without_changing_raw_messages(tmp_path: Path):
    """Migration metadata must not rewrite any pre-existing message row."""
    database = tmp_path / "conversations.sqlite3"
    legacy = sqlite3.connect(database)
    legacy.executescript(
        """
        CREATE TABLE conversations (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            model TEXT,
            created_at TEXT NOT NULL
        );
        INSERT INTO conversations(id, title, created_at)
        VALUES ('legacy-id', 'Original title', '2026-09-03T00:00:00Z');
        INSERT INTO messages(conversation_id, role, content, model, created_at)
        VALUES
          ('legacy-id', 'user', 'Bytes stay exactly the same.', NULL, '2026-09-03T00:01:00Z'),
          ('legacy-id', 'assistant', 'Including this answer.', 'qwen', '2026-09-03T00:02:00Z');
        """
    )
    legacy.commit()
    before = legacy.execute(
        "SELECT id, conversation_id, role, content, model, created_at FROM messages ORDER BY id"
    ).fetchall()
    legacy.close()

    store = ConversationStore(database)

    after = store._conn.execute(
        "SELECT id, conversation_id, role, content, model, created_at FROM messages ORDER BY id"
    ).fetchall()
    conversation = store.list()[0]
    assert [tuple(row) for row in after] == before
    assert conversation.updated_at == conversation.created_at
    assert conversation.pinned is False
    assert conversation.archived_at is None
    assert conversation.active_branch_id is None


def test_migration_is_idempotent_and_configures_concurrency_pragmas(tmp_path: Path):
    database = tmp_path / "conversations.sqlite3"

    first = ConversationStore(database)
    second = ConversationStore(database)

    assert first._conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert first._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    assert {row[1] for row in second._conn.execute("PRAGMA index_list(conversations)")} >= {
        "idx_conversations_active_updated",
        "idx_conversations_title_nocase",
    }


def test_concurrent_legacy_initialization_and_writes_preserve_every_conversation(tmp_path: Path):
    """WAL migration tolerates concurrent gateway-style store construction."""
    database = tmp_path / "conversations.sqlite3"
    legacy = sqlite3.connect(database)
    legacy.executescript(
        """
        CREATE TABLE conversations (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            model TEXT,
            created_at TEXT NOT NULL
        );
        INSERT INTO conversations(id, title, created_at)
        VALUES ('legacy-id', 'Legacy', '2026-09-03T00:00:00Z');
        """
    )
    legacy.commit()
    legacy.close()

    start = threading.Barrier(3)
    errors: list[BaseException] = []

    def initialize_and_write(number: int) -> None:
        try:
            start.wait()
            store = ConversationStore(database)
            conversation = store.create(f"writer {number}")
            store.append_message(conversation.id, "user", f"message {number}", None)
        except BaseException as exc:  # test reports any SQLite initialization/write failure
            errors.append(exc)

    workers = [threading.Thread(target=initialize_and_write, args=(number,)) for number in (1, 2)]
    for worker in workers:
        worker.start()
    start.wait()
    for worker in workers:
        worker.join(timeout=10)

    assert not any(worker.is_alive() for worker in workers)
    assert errors == []
    store = ConversationStore(database)
    assert {item.title for item in store.search("", archived=False, limit=10, offset=0)} == {
        "Legacy", "writer 1", "writer 2"
    }


def test_rename_rejects_blank_titles_and_preserves_conversation_identity(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    created = store.create("Initial title")

    renamed = store.rename(created.id, "  Reviewed title  ")

    assert renamed.id == created.id
    assert renamed.title == "Reviewed title"
    assert renamed.updated_at >= created.updated_at
    with pytest.raises(ValueError, match="title"):
        store.rename(created.id, " \t ")
    with pytest.raises(KeyError, match="unknown conversation"):
        store.rename("missing", "Nope")


def test_pinned_active_conversations_sort_before_unpinned_ones(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    first = store.create("First")
    second = store.create("Second")

    pinned = store.set_pinned(first.id, True)

    assert pinned.pinned is True
    assert [item.id for item in store.search("", archived=False, limit=10, offset=0)] == [
        first.id, second.id
    ]


def test_archive_is_reversible_and_hidden_from_active_search(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("Archive me")

    archived = store.set_archived(conversation.id, True)

    assert archived.archived_at is not None
    assert store.search("", archived=False, limit=10, offset=0) == []
    assert [item.id for item in store.search("", archived=True, limit=10, offset=0)] == [
        conversation.id
    ]
    restored = store.set_archived(conversation.id, False)
    assert restored.archived_at is None
    assert [item.id for item in store.search("", archived=False, limit=10, offset=0)] == [
        conversation.id
    ]


def test_search_is_case_insensitive_and_paginates_deterministically(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    store.create("Alpha one")
    store.create("alpha two")
    store.create("Unrelated")

    matches = store.search("ALPHA", archived=False, limit=10, offset=0)

    assert [item.title for item in matches] == ["alpha two", "Alpha one"]
    assert [item.id for item in store.search("alpha", archived=False, limit=1, offset=1)] == [
        matches[1].id
    ]
    with pytest.raises(ValueError, match="limit"):
        store.search("alpha", archived=False, limit=0, offset=0)
    with pytest.raises(ValueError, match="offset"):
        store.search("alpha", archived=False, limit=1, offset=-1)


def test_export_is_deterministic_and_includes_append_only_journal_rows(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("Export me")
    first = store.append_message(conversation.id, "user", "Original question", None)
    second = store.append_message(conversation.id, "assistant", "Original answer", "qwen")
    store.record_switch(conversation.id, "qwen", "other")
    store.checkpoint(conversation.id, {"facts": ["kept"]}, first.id, second.id, "sha256:source")

    exported = store.export(conversation.id)

    assert exported == store.export(conversation.id)
    assert exported["conversation"]["id"] == conversation.id
    assert [(message["role"], message["content"]) for message in exported["messages"]] == [
        ("user", "Original question"), ("assistant", "Original answer")
    ]
    assert exported["switches"] == [{
        "id": 1, "conversation_id": conversation.id, "source": "qwen", "target": "other",
        "created_at": exported["switches"][0]["created_at"],
    }]
    assert exported["checkpoints"][0]["source_hash"] == "sha256:source"
