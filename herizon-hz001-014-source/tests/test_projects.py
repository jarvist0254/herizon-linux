from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest


def test_project_persists_windows_wsl_identity_and_single_active_project(tmp_path):
    from li.projects import ProjectStore

    root = tmp_path / "project"
    root.mkdir()
    with ProjectStore(tmp_path / "projects.sqlite3") as store:
        first = store.add_project(root, "One", active=True)
        same = store.add_project(str(root), "Renamed")
        second_root = tmp_path / "other"
        second_root.mkdir()
        second = store.add_project(second_root, "Two", active=True)
        assert first.id == same.id
        assert store.current().id == second.id
    with ProjectStore(tmp_path / "projects.sqlite3") as reopened:
        assert len(reopened.list()) == 2
        assert reopened.current().id == second.id


def test_project_ledgers_preserve_not_checked_and_conversation_association(tmp_path):
    from li.projects import ProjectStore

    root = tmp_path / "project"
    root.mkdir()
    with ProjectStore(tmp_path / "projects.sqlite3") as store:
        project = store.add_project(root, "One", active=True)
        store.record_refresh(project.id, status="unavailable", truth="NOT_CHECKED", complete=False)
        store.record_retrieval(project.id, source="qrag", path=str(root / "x.py"), content_hash="abc", line_start=None, line_end=None, excerpt="", status="NOT_CHECKED")
        store.record_change(project.id, operation="amend", before_hash="a" * 64, after_hash="b" * 64, diff="-a\n+b", checkpoint_id="c" * 64)
        store.record_test(project.id, label="unit", command="pytest", status="passed", evidence="1 passed")
        store.associate_conversation(project.id, "conversation-1")
        assert store.refreshes(project.id)[0]["truth"] == "NOT_CHECKED"
        assert store.conversations(project.id) == ["conversation-1"]
        assert len(store.retrievals(project.id)) == len(store.changes(project.id)) == len(store.tests(project.id)) == 1


def test_conversation_project_migration_keeps_model_switch_history(tmp_path):
    from li.conversations import ConversationStore

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("project work")
    store.record_turn(conversation.id, "ask", "answer", "model-a")
    store.record_turn(conversation.id, "ask2", "answer2", "model-b")
    store.associate_project(conversation.id, "project-1")
    assert store.project_id(conversation.id) == "project-1"
    assert [switch.target for switch in store.switches(conversation.id)] == ["model-b"]
    assert store.export(conversation.id)["conversation"]["project_id"] == "project-1"


@pytest.mark.parametrize("value", ["relative", "/", str(Path.home()), "bad\x00root"])
def test_project_roots_fail_closed(tmp_path, value):
    from li.projects import ProjectStore

    with ProjectStore(tmp_path / "projects.sqlite3") as store:
        with pytest.raises(ValueError):
            store.add_project(value, "bad")


def test_project_summary_and_refresh_truth_are_validated_and_persisted(tmp_path):
    from li.projects import ProjectStore

    root = tmp_path / "project"; root.mkdir()
    with ProjectStore(tmp_path / "projects.sqlite3") as store:
        project = store.add_project(root, "One", active=True)
        store.update_summary(project.id, summary="bounded", entrypoints=["server/gateway.py"], config_notes=["local"], source_hash="a" * 64, current_hash="b" * 64)
        with pytest.raises(ValueError):
            store.record_refresh(project.id, status="available", truth="NOT_CHECKED", complete=True)
        store.record_refresh(project.id, status="unavailable", truth="NOT_CHECKED", complete=False, manifest_generation="g1", verified_current=False)
        assert store.summary(project.id)["current_hash"] == "b" * 64
        assert store.refreshes(project.id)[0]["manifest_generation"] == "g1"


def test_refresh_mode_is_migrated_validated_and_durable(tmp_path):
    from li.projects import ProjectStore
    root = tmp_path / "project"; root.mkdir()
    database = tmp_path / "projects.sqlite3"
    with ProjectStore(database) as store:
        project = store.add_project(root, "One", active=True)
        store.record_refresh(project.id, status="complete", truth="CONFIRMED", complete=True,
                             mode="qrag_current")
        assert store.refreshes(project.id)[0]["mode"] == "qrag_current"
        with pytest.raises(ValueError):
            store.record_refresh(project.id, status="complete", truth="CONFIRMED", complete=True,
                                 mode="E:/private")
    with ProjectStore(database) as reopened:
        assert reopened.refreshes(project.id)[0]["mode"] == "qrag_current"


def test_refresh_mode_migrates_an_existing_refresh_table(tmp_path):
    from li.projects import ProjectStore
    database = tmp_path / "old.sqlite3"
    connection = sqlite3.connect(database)
    connection.executescript("""
        CREATE TABLE projects (id TEXT PRIMARY KEY, root TEXT UNIQUE NOT NULL, name TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE refreshes (id INTEGER PRIMARY KEY, project_id TEXT NOT NULL, status TEXT NOT NULL, truth TEXT NOT NULL, complete INTEGER NOT NULL, created_at TEXT NOT NULL);
    """)
    connection.close()
    with ProjectStore(database) as store:
        assert "mode" in {row[1] for row in store._conn.execute("PRAGMA table_info(refreshes)")}


def test_retrieval_and_refresh_semantics_fail_closed(tmp_path):
    from li.projects import ProjectStore
    root = tmp_path / "project"; root.mkdir()
    with ProjectStore(tmp_path / "projects.sqlite3") as store:
        project = store.add_project(root, "One")
        with pytest.raises(ValueError):
            store.record_retrieval(project.id, source="qrag", path="", content_hash="a" * 64, line_start=2, line_end=1, excerpt="x", status="CONFIRMED", verified_current=True, verified_at="bad", manifest_generation="g")
        with pytest.raises(ValueError):
            store.record_refresh(project.id, status="unavailable", truth="NOT_CHECKED", complete=False, verified_current=True)


def test_verified_current_rehashes_a_real_current_file(tmp_path):
    from li.projects import ProjectStore
    import hashlib
    root = tmp_path / "project"; root.mkdir(); current = root / "current.py"; current.write_text("one\ntwo\n", encoding="utf-8")
    with ProjectStore(tmp_path / "projects.sqlite3") as store:
        project = store.add_project(root, "One")
        common = dict(source="bounded_live_tree", path=str(current), content_hash=hashlib.sha256(current.read_bytes()).hexdigest(), line_start=1, line_end=2, excerpt="one", status="CONFIRMED", verified_current=True, verified_at="2026-09-04T12:00:00Z", manifest_generation="g1")
        store.record_retrieval(project.id, **common)
        with pytest.raises(ValueError):
            store.record_retrieval(project.id, **{**common, "status": "PARTIAL"})
        current.write_text("changed\n", encoding="utf-8")
        with pytest.raises(ValueError):
            store.record_retrieval(project.id, **common)


@pytest.mark.parametrize("value", [
    r"C:\Windows\System32", r"c:/PrOgRaM fIlEs/x", r"C:\ProgramData\x",
    r"C:\$Recycle.Bin", r"C:\System Volume Information", r"C:\Recovery", r"C:\PerfLogs",
    "/mnt/c/Windows", "/mnt/c/Program Files", "/mnt/c/Users",
])
def test_windows_system_roots_are_lexically_denied_on_every_host(value):
    from li.projects import is_windows_protected_or_broad
    assert is_windows_protected_or_broad(value)


def test_specific_windows_user_repo_and_e_project_are_not_lexically_denied():
    from li.projects import is_windows_protected_or_broad
    assert not is_windows_protected_or_broad(r"E:\project")
    assert not is_windows_protected_or_broad("/mnt/e/project")
    assert not is_windows_protected_or_broad("/mnt/c/Users/alice/repo")


@pytest.mark.parametrize("value", [r"C://Windows", r"C:/./Windows", r"C:/tmp/../Windows", "/mnt/c//Windows", "/mnt/c/./Windows", "/mnt/c/tmp/../Windows"])
def test_windows_protected_root_aliases_are_collapsed_before_policy(value):
    from li.projects import is_windows_protected_or_broad
    assert is_windows_protected_or_broad(value)
