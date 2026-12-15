import threading

import pytest

from li.work_store import WorkStore


def make_authorized_task(store, tmp_path, **overrides):
    request = {
        "request_key": "req-1",
        "objective": "Fix total",
        "root": str(tmp_path),
        "project_id": "p1",
        "conversation_id": None,
        "route_hint": "local",
        "capabilities": ("discover", "read", "write", "test"),
        "expected_artifacts": ("calculator.py",),
        "checks": ({"kind": "pytest", "target": "test_calculator.py"},),
    }
    request.update(overrides)
    return store.create_task(**request)


def test_identical_request_key_returns_existing_task_and_conflict_is_refused(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    first = make_authorized_task(store, tmp_path)
    replay = make_authorized_task(store, tmp_path)
    assert replay["id"] == first["id"]
    with pytest.raises(ValueError, match="request key"):
        make_authorized_task(store, tmp_path, objective="Different work", capabilities=("read",),
                             expected_artifacts=(), checks=())


def test_atomic_admission_marks_only_the_durable_inserter(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    first, admitted = store.create_task_with_admission(**{
        "request_key": "admit-1", "objective": "Fix total", "root": str(tmp_path), "project_id": "p1",
        "conversation_id": None, "route_hint": "local", "capabilities": ("read",),
        "expected_artifacts": (), "checks": (),
    })
    replay, replay_admitted = store.create_task_with_admission(**{
        "request_key": "admit-1", "objective": "Fix total", "root": str(tmp_path), "project_id": "p1",
        "conversation_id": None, "route_hint": "local", "capabilities": ("read",),
        "expected_artifacts": (), "checks": (),
    })
    assert admitted is True and replay_admitted is False and replay["id"] == first["id"]


def test_events_artifacts_checks_and_attempts_survive_reopen(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_authorized_task(store, tmp_path)
    store.append_event(task["id"], "routed", "Local worker selected", {"route": "local"})
    store.record_artifact(task["id"], "calculator.py", "a" * 64, 12, "verified")
    store.record_check(task["id"], "pytest", "PASS", 0, "1 passed")
    store.record_attempt(task["id"], 1, route="local", provider="local", model="qwen-3.8",
                         access_mode="autonomous", state="completed", evidence={"audit": "audit.jsonl"})
    reopened = WorkStore(store.path)
    assert reopened.events(task["id"])[-1]["phase"] == "routed"
    assert reopened.artifacts(task["id"])[0]["sha256"] == "a" * 64
    assert reopened.checks(task["id"])[0]["outcome"] == "PASS"
    assert reopened.attempts(task["id"])[0]["model"] == "qwen-3.8"


def test_task_request_rejects_unapproved_capabilities_and_out_of_project_targets(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    with pytest.raises(ValueError, match="capability"):
        make_authorized_task(store, tmp_path, capabilities=("read", "network"))
    with pytest.raises(ValueError, match="project-relative"):
        make_authorized_task(store, tmp_path, expected_artifacts=("../outside.txt",))
    with pytest.raises(ValueError, match="project-relative"):
        make_authorized_task(store, tmp_path, checks=({"kind": "pytest", "target": "/tmp/test.py"},))


def test_recovery_pauses_only_interrupted_authorized_tasks(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    interrupted = make_authorized_task(store, tmp_path, request_key="interrupted")
    completed = make_authorized_task(store, tmp_path, request_key="completed")
    store.append_event(interrupted["id"], "executing", "Worker started", {})
    store.append_event(completed["id"], "completed", "Checks passed", {})
    WorkStore(store.path).recover()
    reopened = WorkStore(store.path)
    assert reopened.get_task(interrupted["id"])["phase"] == "paused"
    assert reopened.get_task(interrupted["id"])["reconcile_required"] is True
    assert reopened.get_task(completed["id"])["phase"] == "completed"


def test_single_leading_backslash_targets_are_rejected_on_every_task_surface(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    with pytest.raises(ValueError, match="project-relative"):
        make_authorized_task(store, tmp_path, expected_artifacts=(r"\outside.txt",))
    with pytest.raises(ValueError, match="project-relative"):
        make_authorized_task(store, tmp_path, checks=({"kind": "pytest", "target": r"\tmp\test.py"},))
    task = make_authorized_task(store, tmp_path)
    with pytest.raises(ValueError, match="project-relative"):
        store.record_artifact(task["id"], r"\outside.txt", "a" * 64, 1, "verified")


def test_concurrent_identical_requests_create_one_goal_task_and_no_orphan(tmp_path, monkeypatch):
    from li import work_store

    original_uuid4 = work_store.uuid.uuid4
    barrier = threading.Barrier(2)

    def synchronized_uuid4():
        barrier.wait(timeout=5)
        return original_uuid4()

    monkeypatch.setattr(work_store.uuid, "uuid4", synchronized_uuid4)
    path = tmp_path / "work.sqlite3"
    results, errors = [], []

    def create():
        try:
            results.append(make_authorized_task(WorkStore(path), tmp_path, request_key="racing-key"))
        except Exception as error:  # pragma: no cover - asserted below
            errors.append(error)

    first, second = threading.Thread(target=create), threading.Thread(target=create)
    first.start(); second.start(); first.join(10); second.join(10)
    assert not first.is_alive() and not second.is_alive()
    assert errors == []
    assert len(results) == 2 and results[0]["id"] == results[1]["id"]
    with WorkStore(path).connect() as db:
        assert db.execute("SELECT COUNT(*) FROM goals").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM authorized_tasks").fetchone()[0] == 1
        assert db.execute("""SELECT COUNT(*) FROM goals WHERE NOT EXISTS
                          (SELECT 1 FROM authorized_tasks WHERE goal_id=goals.id)""").fetchone()[0] == 0


def test_concurrent_conflicting_requests_leave_one_goal_task_and_one_conflict(tmp_path, monkeypatch):
    from li import work_store

    original_uuid4 = work_store.uuid.uuid4
    barrier = threading.Barrier(2)

    def synchronized_uuid4():
        barrier.wait(timeout=5)
        return original_uuid4()

    monkeypatch.setattr(work_store.uuid, "uuid4", synchronized_uuid4)
    path = tmp_path / "work.sqlite3"
    results, errors = [], []

    def create(objective):
        try:
            results.append(make_authorized_task(WorkStore(path), tmp_path, request_key="conflicting-key",
                                                objective=objective))
        except Exception as error:
            errors.append(error)

    first = threading.Thread(target=create, args=("First objective",))
    second = threading.Thread(target=create, args=("Second objective",))
    first.start(); second.start(); first.join(10); second.join(10)
    assert not first.is_alive() and not second.is_alive()
    assert len(results) == 1
    assert len(errors) == 1 and isinstance(errors[0], ValueError) and "request key" in str(errors[0])
    with WorkStore(path).connect() as db:
        assert db.execute("SELECT COUNT(*) FROM goals").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM authorized_tasks").fetchone()[0] == 1
        assert db.execute("""SELECT COUNT(*) FROM goals WHERE NOT EXISTS
                          (SELECT 1 FROM authorized_tasks WHERE goal_id=goals.id)""").fetchone()[0] == 0


def test_authorized_tasks_are_hidden_and_rejected_by_legacy_goal_apis(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_authorized_task(store, tmp_path)
    assert task["id"] not in {goal["id"] for goal in store.list()}
    for action in (
        lambda: store.get(task["id"]),
        lambda: store.state(task["id"]),
        lambda: store.transition(task["id"], "paused"),
    ):
        with pytest.raises(KeyError, match="authorized task"):
            action()


def test_task_phase_is_authoritative_for_terminal_failure_and_recovery_visibility(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    tasks = {phase: make_authorized_task(store, tmp_path, request_key=phase) for phase in (
        "queued", "preparing", "routed", "executing", "operator_required", "verifying", "paused",
        "cancel_requested", "completed", "partial", "failed", "cancelled",
    )}
    for phase, task in tasks.items():
        if phase != "queued":
            store.append_event(task["id"], phase, phase, {})
    WorkStore(store.path).recover()
    reopened = WorkStore(store.path)
    interrupted = {"preparing", "routed", "executing", "verifying", "cancel_requested"}
    for phase, task in tasks.items():
        record = reopened.get_task(task["id"])
        if phase in interrupted:
            assert record["phase"] == "paused" and record["reconcile_required"] is True
        else:
            assert record["phase"] == phase and record["reconcile_required"] is False
    assert {task["id"] for task in reopened.list_tasks()} == {task["id"] for task in tasks.values()}
    assert reopened.get_task(tasks["failed"]["id"])["state"] == "failed"


def test_event_and_attempt_evidence_require_strict_json_dicts(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_authorized_task(store, tmp_path)
    with pytest.raises(ValueError, match="details"):
        store.append_event(task["id"], "routed", "route", [])
    with pytest.raises(ValueError, match="evidence"):
        store.record_attempt(task["id"], 1, route="local", provider="local", model=None,
                             access_mode="autonomous", state="routed", evidence=[])
    with pytest.raises(ValueError, match="JSON"):
        store.append_event(task["id"], "routed", "route", {"latency": float("nan")})
    with pytest.raises(ValueError, match="JSON"):
        store.record_attempt(task["id"], 1, route="local", provider="local", model=None,
                             access_mode="autonomous", state="routed", evidence={"cost": float("inf")})


def test_record_methods_return_the_exact_row_that_each_call_inserted(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_authorized_task(store, tmp_path)
    second = store.record_attempt(task["id"], 2, route="local", provider="local", model="second",
                                  access_mode="autonomous", state="completed", evidence={})
    first = store.record_attempt(task["id"], 1, route="local", provider="local", model="first",
                                 access_mode="autonomous", state="completed", evidence={})
    artifact_a = store.record_artifact(task["id"], "a.py", "a" * 64, 1, "verified")
    artifact_b = store.record_artifact(task["id"], "b.py", "b" * 64, 2, "verified")
    check_a = store.record_check(task["id"], "pytest", "PASS", 0, "a")
    check_b = store.record_check(task["id"], "mypy", "PASS", 0, "b")
    assert (second["attempt"], first["attempt"]) == (2, 1)
    assert (artifact_a["path"], artifact_b["path"]) == ("a.py", "b.py")
    assert (check_a["kind"], check_b["kind"]) == ("pytest", "mypy")
