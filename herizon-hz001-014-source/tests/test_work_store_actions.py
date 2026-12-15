import copy
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from li.capabilities.action_contracts import parse_action_request
from li.work_store import WorkStore


FIXTURES = Path(__file__).parent / "fixtures" / "herizon_actions" / "v1"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def make_task(store: WorkStore, root: Path, request_key: str = "task-request") -> dict:
    return store.create_task(
        request_key=request_key,
        objective="Open the selected proposal in Notepad",
        root=str(root),
        project_id="project:fixture",
        conversation_id="conversation-0001",
        route_hint="local",
        capabilities=("read",),
        expected_artifacts=(),
        checks=(),
    )


def action_for(task_id: str, *, action_id: str = "action-0001", request_key: str = "open-proposal-0001"):
    payload = load("valid-files-open.json")
    payload["task_id"] = task_id
    payload["action_id"] = action_id
    payload["request_key"] = request_key
    return parse_action_request(payload)


def receipt_for(request, *, effect_state: str = "observed") -> dict:
    payload = load("valid-observed-receipt.json")
    payload["task_id"] = request.task_id
    payload["action_id"] = request.action_id
    payload["request_digest"] = request.digest
    if effect_state == "already_present":
        payload["effect_state"] = "already_present"
        payload["observation"]["launch_attempted_at"] = None
        payload["observation"]["window_change"] = "already_present"
        payload["observation"]["baseline_window_fingerprint"] = payload["observation"]["window_fingerprint"]
    elif effect_state in {"failed", "uncertain", "cancelled"}:
        payload["effect_state"] = effect_state
        payload["observation"] = None
        payload["verification"] = "UNCERTAIN" if effect_state == "uncertain" else "FAIL"
        payload["error_code"] = {
            "failed": "WINDOW_NOT_FOUND",
            "uncertain": "WINDOW_NOT_PROVED",
            "cancelled": "OPERATOR_CANCELLED",
        }[effect_state]
    return payload


def test_prepare_is_idempotent_and_conflicts_fail_closed(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, tmp_path)
    request = action_for(task["id"])

    first, inserted = store.prepare_action(request)
    replay, replay_inserted = store.prepare_action(request)
    assert inserted is True
    assert replay_inserted is False
    assert first == replay
    assert first["state"] == "prepared"
    assert first["request_sha256"] == request.digest

    conflicting_key = action_for(task["id"], action_id="action-0002")
    changed = conflicting_key.to_public_dict()
    changed["target"]["app_binding_digest"] = "9" * 64
    with pytest.raises(ValueError, match="request key"):
        store.prepare_action(parse_action_request(changed))

    conflicting_id = action_for(task["id"], request_key="open-proposal-0002")
    changed = conflicting_id.to_public_dict()
    changed["precondition"]["file_identity"] = "ntfs:00000001:0000000000000009"
    with pytest.raises(ValueError, match="Action ID"):
        store.prepare_action(parse_action_request(changed))


def test_action_round_trip_receipt_and_exact_duplicate_are_durable(tmp_path):
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    task = make_task(store, tmp_path)
    request = action_for(task["id"])
    store.prepare_action(request)
    executing = store.mark_action_executing(task["id"], request.action_id, request.digest)
    assert executing["state"] == "executing"
    assert executing["execution_claimed"] is True
    replay = store.mark_action_executing(task["id"], request.action_id, request.digest)
    assert replay["state"] == "executing"
    assert replay["execution_claimed"] is False

    receipt = receipt_for(request)
    observed = store.record_action_receipt(task["id"], request.action_id, receipt)
    duplicate = store.record_action_receipt(task["id"], request.action_id, copy.deepcopy(receipt))
    assert observed == duplicate
    assert observed["state"] == "observed"
    assert observed["receipt"]["verification"] == "PASS"
    assert store.get_task(task["id"])["phase"] == "completed"

    reopened = WorkStore(path)
    assert reopened.get_action(task["id"], request.action_id) == observed
    assert reopened.actions(task["id"]) == [observed]
    assert [event["state"] for event in reopened.action_events(task["id"], request.action_id)] == [
        "prepared", "executing", "observed"
    ]


def test_receipt_binding_and_terminal_conflicts_fail_closed(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, tmp_path)
    request = action_for(task["id"])
    store.prepare_action(request)

    with pytest.raises(ValueError, match="executing"):
        store.record_action_receipt(task["id"], request.action_id, receipt_for(request))

    store.mark_action_executing(task["id"], request.action_id, request.digest)
    wrong_digest = receipt_for(request)
    wrong_digest["request_digest"] = "9" * 64
    with pytest.raises(ValueError, match="digest"):
        store.record_action_receipt(task["id"], request.action_id, wrong_digest)

    store.record_action_receipt(task["id"], request.action_id, receipt_for(request))
    with pytest.raises(ValueError, match="terminal"):
        store.record_action_receipt(
            task["id"], request.action_id, receipt_for(request, effect_state="already_present")
        )


@pytest.mark.parametrize(
    ("effect_state", "task_phase"),
    [
        ("already_present", "completed"),
        ("failed", "failed"),
        ("uncertain", "partial"),
        ("cancelled", "cancelled"),
    ],
)
def test_terminal_action_state_maps_to_parent_task_phase(tmp_path, effect_state, task_phase):
    store = WorkStore(tmp_path / f"{effect_state}.sqlite3")
    task = make_task(store, tmp_path, request_key=f"task-{effect_state}")
    request = action_for(task["id"], request_key=f"action-{effect_state}")
    store.prepare_action(request)
    if effect_state != "cancelled":
        store.mark_action_executing(task["id"], request.action_id, request.digest)
    action = store.record_action_receipt(
        task["id"], request.action_id, receipt_for(request, effect_state=effect_state)
    )
    assert action["state"] == effect_state
    assert store.get_task(task["id"])["phase"] == task_phase


def test_restart_turns_executing_action_into_uncertain_without_retry(tmp_path):
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    task = make_task(store, tmp_path)
    request = action_for(task["id"])
    store.prepare_action(request)
    store.mark_action_executing(task["id"], request.action_id, request.digest)

    WorkStore(path).recover()
    reopened = WorkStore(path)
    recovered = reopened.get_action(task["id"], request.action_id)
    assert recovered["state"] == "uncertain"
    assert recovered["receipt"] is None
    assert reopened.get_task(task["id"])["phase"] == "partial"
    assert reopened.mark_action_executing(task["id"], request.action_id, request.digest)["state"] == "uncertain"


def test_execution_claim_rejects_paused_task_and_expired_prepared_action(tmp_path):
    store = WorkStore(tmp_path / "work.sqlite3")
    paused_task = make_task(store, tmp_path, request_key="task-paused")
    paused = action_for(paused_task["id"], request_key="action-paused")
    store.prepare_action(paused)
    store.append_event(paused_task["id"], "paused", "paused", {})
    with pytest.raises(ValueError, match="task is paused"):
        store.mark_action_executing(paused_task["id"], paused.action_id, paused.digest)
    assert store.get_action(paused_task["id"], paused.action_id)["state"] == "prepared"

    expired_task = make_task(store, tmp_path, request_key="task-expired")
    expired = action_for(
        expired_task["id"], action_id="action-expired", request_key="action-expired"
    )
    store.prepare_action(expired)
    with store.connect() as db:
        db.execute(
            "UPDATE task_actions SET created_at=? WHERE action_id=?",
            (0.0, expired.action_id),
        )
    with pytest.raises(ValueError, match="expired"):
        store.mark_action_executing(expired_task["id"], expired.action_id, expired.digest)
    assert store.get_action(expired_task["id"], expired.action_id)["state"] == "prepared"


def test_action_tables_are_additive_for_an_existing_database(tmp_path):
    path = tmp_path / "work.sqlite3"
    original = WorkStore(path)
    task = make_task(original, tmp_path)
    with original.connect() as db:
        db.execute("DROP TABLE IF EXISTS task_action_events")
        db.execute("DROP TABLE IF EXISTS task_actions")

    migrated = WorkStore(path)
    assert migrated.get_task(task["id"])["id"] == task["id"]
    request = action_for(task["id"])
    assert migrated.prepare_action(request)[0]["state"] == "prepared"


def test_concurrent_identical_prepare_creates_one_action(tmp_path):
    path = tmp_path / "work.sqlite3"
    bootstrap = WorkStore(path)
    task = make_task(bootstrap, tmp_path)
    request = action_for(task["id"])

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: WorkStore(path).prepare_action(request), range(8)))

    assert sum(1 for _, inserted in results if inserted) == 1
    assert len(WorkStore(path).actions(task["id"])) == 1
