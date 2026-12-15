import asyncio
from pathlib import Path
import pytest


def test_scan_resumes_persisted_frontier_without_double_counting(tmp_path):
    from li.work_store import WorkStore
    from li.work_engine import WorkEngine

    root = tmp_path / "project"
    (root / "nested").mkdir(parents=True)
    (root / "first.txt").write_text("hello", encoding="utf-8")
    (root / "nested" / "second.py").write_text("print('world')", encoding="utf-8")
    store = WorkStore(tmp_path / "goals.sqlite3")
    goal = store.create("Inventory complete project", str(root), "scan")
    engine = WorkEngine(store)
    store.transition(goal["id"], "running")
    engine.step(goal["id"], batch_size=1)
    reopened = WorkStore(store.path)
    reopened.recover()
    assert reopened.get(goal["id"])["state"] == "paused"

    async def run():
        runner = WorkEngine(reopened)
        await runner.resume(goal["id"])
        await runner.wait(goal["id"])

    asyncio.run(run())
    record = reopened.get(goal["id"])
    assert record["state"] == "completed"
    assert record["progress"]["files_seen"] == 2
    assert record["progress"]["files_read"] == 2
    assert record["progress"]["directories"] == 2
    assert "inventory" in record["summary"].lower()


def test_scan_reports_secret_and_symlink_skips_without_reading_outside(tmp_path):
    from li.work_store import WorkStore
    from li.work_engine import WorkEngine

    root = tmp_path / "project"
    root.mkdir()
    (root / ".env").write_text("SECRET=do-not-read")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside-secret")
    (root / "escape.txt").symlink_to(outside)
    store = WorkStore(tmp_path / "goals.sqlite3")
    goal = store.create("scan", str(root), "scan")

    async def run():
        engine = WorkEngine(store)
        await engine.resume(goal["id"])
        await engine.wait(goal["id"])

    asyncio.run(run())
    record = store.get(goal["id"])
    assert record["progress"]["skipped"] == 2
    assert record["progress"]["files_read"] == 0
    assert "outside-secret" not in str(store.entries(goal["id"]))
    assert {row["status"] for row in store.entries(goal["id"])} >= {"skipped"}


def test_general_goal_is_not_completed_by_inventory_alone(tmp_path):
    from li.work_store import WorkStore
    from li.work_engine import WorkEngine

    store = WorkStore(tmp_path / "goals.sqlite3")
    root = tmp_path / "project"
    root.mkdir()
    goal = store.create("Find and fix every defect", str(root), "goal")

    async def run():
        engine = WorkEngine(store)
        await engine.resume(goal["id"])
        await engine.wait(goal["id"])

    asyncio.run(run())
    record = store.get(goal["id"])
    assert record["state"] == "paused"
    assert record["objective"] == "Find and fix every defect"
    assert "not achieved" in record["summary"].lower()


def test_scan_requires_absolute_existing_explicit_root(tmp_path):
    from li.work_store import WorkStore

    store = WorkStore(tmp_path / "goals.sqlite3")
    for root in ("", ".", "relative/project", str(tmp_path / "missing")):
        with pytest.raises(ValueError):
            store.create("scan", root, "scan")


def test_pause_and_cancel_settle_worker_and_preserve_records(tmp_path):
    from li.work_store import WorkStore
    from li.work_engine import WorkEngine

    root = tmp_path / "project"
    root.mkdir()
    for i in range(100):
        (root / f"{i}.txt").write_text("hello")
    store = WorkStore(tmp_path / "goals.sqlite3")
    goal = store.create("scan", str(root), "scan")

    async def run():
        engine = WorkEngine(store)
        await engine.resume(goal["id"])
        await engine.pause(goal["id"])
        assert store.get(goal["id"])["state"] == "paused"
        await engine.resume(goal["id"])
        await engine.cancel(goal["id"])
        assert store.get(goal["id"])["state"] == "cancelled"
        with pytest.raises(ValueError):
            await engine.resume(goal["id"])

    asyncio.run(run())


def test_directory_frontier_is_batched_and_step_does_not_aggregate_full_inventory(
    tmp_path, monkeypatch
):
    from li.work_store import WorkStore
    from li.work_engine import WorkEngine

    root = tmp_path / "project"
    root.mkdir()
    for index in range(600):
        (root / f"{index}.txt").touch()
    store = WorkStore(tmp_path / "goals.sqlite3")
    goal = store.create("scan", str(root), "scan")
    store.transition(goal["id"], "running")
    calls = []
    original = store.add_many

    def add_many(job_id, entries):
        calls.append(len(entries))
        return original(job_id, entries)

    monkeypatch.setattr(store, "add_many", add_many)
    original_get = store.get

    def get(job_id, *, include_progress=True):
        assert not include_progress, "batch step rescanned all prior records"
        return original_get(job_id, include_progress=False)

    monkeypatch.setattr(store, "get", get)
    assert WorkEngine(store).step(goal["id"], batch_size=1)
    assert sum(calls) == 600
    assert len(calls) == 3


def test_scan_reports_unreadable_and_changed_files(tmp_path, monkeypatch):
    import os
    from li.work_store import WorkStore
    from li.work_engine import WorkEngine

    root = tmp_path / "project"
    root.mkdir()
    (root / "denied.txt").write_text("must not read")
    (root / "changed.txt").write_text("original")
    store = WorkStore(tmp_path / "goals.sqlite3")
    goal = store.create("scan", str(root), "scan")
    original = os.open

    def opening(path, flags, *args, **kwargs):
        if Path(path).name == "denied.txt":
            raise PermissionError("fixture denied")
        if Path(path).name == "changed.txt":
            Path(path).unlink()
            Path(path).write_text("replacement changed after lstat")
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", opening)

    async def run():
        engine = WorkEngine(store)
        await engine.resume(goal["id"])
        await engine.wait(goal["id"])

    asyncio.run(run())
    rows = store.entries(goal["id"])
    assert store.get(goal["id"])["progress"]["unreadable"] == 2
    assert all(row["excerpt"] is None for row in rows)


def test_work_engine_delegates_only_explicit_authorized_tasks(tmp_path):
    from li.work_store import WorkStore
    from li.work_engine import WorkEngine

    project = tmp_path / "project"
    project.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    authorized = store.create_task(
        request_key="authorized",
        objective="authorized work",
        root=str(project),
        project_id="p1",
        conversation_id=None,
        route_hint="local",
        capabilities=("read",),
        expected_artifacts=(),
        checks=(),
    )
    ordinary = store.create("ordinary inventory", str(project), "scan")

    class Coordinator:
        def __init__(self):
            self.resumed = []

        async def resume(self, task_id):
            self.resumed.append(task_id)
            return {"id": task_id, "phase": "preparing"}

    coordinator = Coordinator()

    async def run():
        engine = WorkEngine(store, task_coordinator=coordinator)
        result = await engine.resume(authorized["id"])
        assert result["phase"] == "preparing"
        assert coordinator.resumed == [authorized["id"]]
        await engine.resume(ordinary["id"])
        await engine.wait(ordinary["id"])

    asyncio.run(run())
    assert store.get(ordinary["id"])["state"] == "completed"
    assert coordinator.resumed == [authorized["id"]]
