from concurrent.futures import ThreadPoolExecutor
import json
import hashlib

import pytest

from li.capabilities.file_transaction_contracts import (
    parse_file_transaction_request,
    parse_file_undo_request,
)
from li.work_store import WorkStore


def task(store, root, *, key="transaction-task", capabilities=("read", "write")):
    return store.create_task(
        request_key=key,
        objective="Recoverably edit the selected file",
        root=str(root),
        project_id="project:fixture",
        conversation_id="conversation-0001",
        route_hint="local",
        capabilities=capabilities,
        expected_artifacts=(),
        checks=(),
    )


def request(task_id, *, request_key="file-change-0001", transaction_id="transaction-0001"):
    return parse_file_transaction_request({
        "schema_version": "herizon.files.transaction/v1",
        "transaction_id": transaction_id,
        "task_id": task_id,
        "request_key": request_key,
        "capability_id": "files.transaction",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "authority": {
            "reference": "authority:gateway-bearer",
            "root_ids": ["project:fixture"],
            "effect": "write_files",
        },
        "operation": "edit",
        "source": {
            "root_id": "project:fixture",
            "root_binding_digest": "1" * 64,
            "document_ref": "proposal.txt",
            "selection_id": "selection:fixture-0001",
            "precondition": {
                "sha256": hashlib.sha256(b"before").hexdigest(),
                "bytes": 6,
                "mtime_ns": "1788773340000000000",
                "file_identity": "fs:1:2",
            },
        },
        "destination": None,
        "edit": {"encoding": "utf-8", "old": "before", "new": "after"},
        "timeout_ms": 10_000,
    })


def path_request(task_id, operation, policy="refuse"):
    value = request(
        task_id,
        request_key=f"{operation}-{policy}-0001",
        transaction_id=f"transaction-{operation}-{policy}-0001",
    ).to_public_dict()
    value["operation"] = operation
    value["edit"] = None
    value["destination"] = {
        "root_id": "project:fixture",
        "root_binding_digest": "1" * 64,
        "document_ref": "renamed.txt",
        "policy": policy,
        "precondition": (
            {"kind": "absent"}
            if policy == "refuse"
            else {
                "kind": "present",
                "file": {
                    "sha256": "d" * 64,
                    "bytes": 9,
                    "mtime_ns": "1788773340000000002",
                    "file_identity": "fs:1:4",
                },
            }
        ),
    }
    return parse_file_transaction_request(value)


def plan(store, parent, value):
    return store.plan_file_transaction_steps(
        parent["id"], value.transaction_id, value.digest,
        tuple({"kind": kind, "intent": {"document_ref": "proposal.txt"}} for kind in (
            "validate_source", "checkpoint_source", "stage_edit",
            "park_source", "publish_edit", "remove_edit_backup",
            "verify_postimage",
        )),
    )


def claim(store, parent, value):
    result = store.mark_file_transaction_executing(
        parent["id"], value.transaction_id, value.digest
    )
    assert result["execution_claimed"] is True
    assert isinstance(result["execution_session"], str)
    return result["execution_session"]


def permit(store, parent, value, execution_session, ordinal):
    ready = store.mark_file_transaction_step_ready(
        parent["id"], value.transaction_id, ordinal,
        value.digest, execution_session,
    )
    assert ready["permit_claimed"] is True
    step_token = ready["step_token"]
    running = store.permit_file_transaction_step(
        parent["id"], value.transaction_id, ordinal,
        value.digest, execution_session, step_token,
    )
    assert running["state"] == "running"
    return step_token


def permit_undo(store, parent, value, undo, execution_session, ordinal):
    ready = store.mark_file_undo_step_ready(
        parent["id"], value.transaction_id, ordinal,
        undo.digest, execution_session,
    )
    store.permit_file_undo_step(
        parent["id"], value.transaction_id, ordinal,
        undo.digest, execution_session, ready["step_token"],
    )
    return ready["step_token"]


def edit_postcondition():
    return {
        "sha256": hashlib.sha256(b"after").hexdigest(),
        "bytes": 5,
        "mtime_ns": "1788773340000000001",
        "file_identity": "fs:1:3",
    }


def step_receipt(value, ordinal=0, kind="validate_source", postcondition=None):
    postcondition = postcondition or edit_postcondition()
    original = value.source.precondition.to_public_dict()
    evidence = {
        "validate_source": {"source": original},
        "checkpoint_source": {"source": original},
        "stage_edit": {"source": original, "staged": postcondition, "backup": None},
        "park_source": {"source": None, "staged": postcondition, "backup": original},
        "publish_edit": {"source": postcondition, "staged": None, "backup": original},
        "remove_edit_backup": {"source": postcondition, "staged": None, "backup": None},
        "verify_postimage": {"source": postcondition, "staged": None, "backup": None},
    }[kind]
    return {
        "schema_version": "herizon.files.step-receipt/v1",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_digest": value.digest,
        "ordinal": ordinal,
        "step_kind": kind,
        "verification": "CONFIRMED",
        "evidence": evidence,
    }


def undo_step_receipt(value, undo, applied, ordinal, kind, restored=None):
    restored = restored or value.source.precondition.to_public_dict()
    evidence = {
        "validate_owned_postimage": {
            "source": applied, "staged": None, "backup": None,
        },
        "stage_checkpoint_restore": {
            "source": applied, "staged": restored, "backup": None,
        },
        "park_edit_postimage": {
            "source": None, "staged": restored, "backup": applied,
        },
        "publish_checkpoint_restore": {
            "source": restored, "staged": None, "backup": applied,
        },
        "remove_undo_backup": {
            "source": restored, "staged": None, "backup": None,
        },
        "verify_restored": {
            "source": restored, "staged": None, "backup": None,
        },
    }[kind]
    return {
        "schema_version": "herizon.files.undo-step-receipt/v1",
        "undo_id": undo.undo_id,
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "undo_digest": undo.digest,
        "ordinal": ordinal,
        "step_kind": kind,
        "verification": "CONFIRMED",
        "evidence": evidence,
    }


def complete_edit_plan(store, parent, value, execution_session, postcondition=None):
    for ordinal, kind in enumerate((
        "validate_source", "checkpoint_source", "stage_edit",
        "park_source", "publish_edit", "remove_edit_backup",
        "verify_postimage",
    )):
        step_token = permit(store, parent, value, execution_session, ordinal)
        store.complete_file_transaction_step(
            parent["id"], value.transaction_id, ordinal, value.digest,
            execution_session, step_token,
            step_receipt(value, ordinal, kind, postcondition),
        )


def complete_replace_path_transaction(store, parent, value):
    plan_kinds = {
        "copy": (
            "validate_source", "copy_stage", "validate_destination",
            "checkpoint_destination", "park_destination",
            "publish_destination", "verify_postimage",
        ),
        "move": (
            "validate_source", "checkpoint_source", "copy_stage",
            "validate_destination", "checkpoint_destination", "park_destination",
            "publish_destination", "remove_source", "verify_postimage",
        ),
        "rename": (
            "validate_source", "checkpoint_source", "validate_destination",
            "checkpoint_destination", "park_destination",
            "rename_source", "verify_postimage",
        ),
    }[value.operation]
    store.prepare_file_transaction(value)
    store.plan_file_transaction_steps(
        parent["id"], value.transaction_id, value.digest,
        tuple({"kind": kind, "intent": {}} for kind in plan_kinds),
    )
    execution_session = claim(store, parent, value)
    source = value.source.precondition.to_public_dict()
    destination_preimage = value.destination.precondition.file.to_public_dict()
    destination_postimage = {
        **source,
        "file_identity": (
            source["file_identity"] if value.operation == "rename" else "fs:1:9"
        ),
    }
    for ordinal, kind in enumerate(plan_kinds):
        evidence = {
            "validate_source": {"source": source},
            "checkpoint_source": {"source": source},
            "copy_stage": {"source": source, "staged": destination_postimage},
            "validate_destination": {"destination": destination_preimage},
            "checkpoint_destination": {"destination": destination_preimage},
            "park_destination": {
                "source": source, "destination": None,
                "staged": (
                    None if value.operation == "rename" else destination_postimage
                ),
                "backup": destination_preimage,
            },
            "publish_destination": {
                "source": source, "destination": destination_postimage,
                "staged": None, "backup": destination_preimage,
            },
            "rename_source": {
                "source": None, "destination": destination_postimage,
                "staged": None, "backup": destination_preimage,
            },
            "remove_source": {
                "source": None, "destination": destination_postimage,
                "staged": None, "backup": destination_preimage,
            },
            "verify_postimage": {
                "source": source if value.operation == "copy" else None,
                "destination": destination_postimage,
                "staged": None, "backup": destination_preimage,
            },
        }[kind]
        token = permit(store, parent, value, execution_session, ordinal)
        if kind == "checkpoint_destination":
            checkpoint_id = "checkpoint:" + hashlib.sha256(
                f"{value.transaction_id}:destination_preimage".encode("utf-8")
            ).hexdigest()[:32]
            storage_ref = (
                hashlib.sha256(value.transaction_id.encode("utf-8")).hexdigest()[:32]
                + "/" + hashlib.sha256(checkpoint_id.encode("utf-8")).hexdigest()
                + ".bin"
            )
            store.record_file_transaction_checkpoint(
                parent["id"], value.transaction_id, ordinal, value.digest,
                execution_session, token, checkpoint_id, {
                    "schema_version": "herizon.files.checkpoint/v1",
                    "transaction_id": value.transaction_id,
                    "task_id": value.task_id,
                    "request_digest": value.digest,
                    "step_ordinal": ordinal,
                    "role": "destination_preimage",
                    "root_id": value.destination.root_id,
                    "document_ref": value.destination.document_ref,
                    "file": destination_preimage,
                    "storage_sha256": destination_preimage["sha256"],
                }, storage_ref,
            )
        store.complete_file_transaction_step(
            parent["id"], value.transaction_id, ordinal, value.digest,
            execution_session, token, {
                "schema_version": "herizon.files.step-receipt/v1",
                "transaction_id": value.transaction_id,
                "task_id": value.task_id,
                "request_digest": value.digest,
                "ordinal": ordinal,
                "step_kind": kind,
                "verification": "CONFIRMED",
                "evidence": evidence,
            },
        )
    applied_receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_digest": value.digest,
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": value.operation,
        "source_postcondition": source if value.operation == "copy" else None,
        "destination_postcondition": destination_postimage,
        "verification": "PASS",
        "error_code": None,
    }
    store.record_file_transaction_receipt(
        parent["id"], value.transaction_id, execution_session, applied_receipt
    )
    undo = parse_file_undo_request({
        "schema_version": "herizon.files.undo/v1",
        "undo_id": f"undo-{value.operation}-replace-0001",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_key": f"undo-{value.operation}-replace-key-0001",
        "requester": value.requester.to_public_dict(),
        "authority": value.authority.to_public_dict(),
        "timeout_ms": 10_000,
    })
    store.prepare_file_undo(undo)
    return undo, applied_receipt


def complete_replace_undo(
    store, parent, value, undo, applied_receipt, *, current_copy_source=None
):
    claim_value = store.mark_file_undo_executing(
        parent["id"], value.transaction_id, undo.digest
    )
    undo_session = claim_value["execution_session"]
    source = (
        current_copy_source
        if value.operation == "copy" and current_copy_source is not None
        else value.source.precondition.to_public_dict()
    )
    destination = value.destination.precondition.file.to_public_dict()
    kinds = tuple(step["kind"] for step in store.file_transaction_undo_steps(
        parent["id"], value.transaction_id
    ))
    for ordinal, kind in enumerate(kinds):
        applied_source = applied_receipt["source_postcondition"]
        applied_destination = applied_receipt["destination_postcondition"]
        evidence = {
            "validate_owned_postimage": {
                "source": source if value.operation == "copy" else applied_source,
                "destination": applied_destination,
                "backup": destination, "quarantine": None,
            },
            "restore_source": {
                "source": source, "destination": None,
                "backup": destination, "quarantine": None,
            },
            "park_owned_destination": {
                "source": source, "destination": None,
                "backup": destination, "quarantine": applied_destination,
            },
            "restore_destination": {
                "source": source, "destination": destination,
                "backup": None,
                "quarantine": applied_destination if value.operation == "copy" else None,
            },
            "remove_undo_quarantine": {
                "source": source, "destination": destination,
                "backup": None, "quarantine": None,
            },
            "verify_restored": {
                "source": source, "destination": destination,
                "backup": None, "quarantine": None,
            },
        }[kind]
        token = permit_undo(
            store, parent, value, undo, undo_session, ordinal
        )
        store.complete_file_undo_step(
            parent["id"], value.transaction_id, ordinal, undo.digest,
            undo_session, token, {
                "schema_version": "herizon.files.undo-step-receipt/v1",
                "undo_id": undo.undo_id,
                "transaction_id": value.transaction_id,
                "task_id": value.task_id,
                "undo_digest": undo.digest,
                "ordinal": ordinal,
                "step_kind": kind,
                "verification": "CONFIRMED",
                "evidence": evidence,
            },
        )
    return undo_session


def test_move_refuse_undo_has_durable_publish_before_destination_removal(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = path_request(parent["id"], "move", "refuse")
    store.prepare_file_transaction(value)
    store.plan_file_transaction_steps(
        parent["id"], value.transaction_id, value.digest,
        tuple({"kind": kind, "intent": {}} for kind in (
            "validate_source", "checkpoint_source", "copy_stage",
            "publish_destination", "remove_source", "verify_postimage",
        )),
    )
    source = value.source.precondition.to_public_dict()
    destination = {
        **source,
        "mtime_ns": "1788773340000000009",
        "file_identity": "fs:2:9",
    }
    applied_receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_digest": value.digest,
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": "move",
        "source_postcondition": None,
        "destination_postcondition": destination,
        "verification": "PASS",
        "error_code": None,
    }
    receipt_json = json.dumps(
        applied_receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    with store.connect() as db:
        db.execute(
            "UPDATE file_transactions SET state='applied',result_json=?,result_sha256=? "
            "WHERE transaction_id=?",
            (receipt_json, hashlib.sha256(receipt_json.encode()).hexdigest(), value.transaction_id),
        )
        db.execute(
            "UPDATE authorized_tasks SET phase='completed' WHERE goal_id=?",
            (parent["id"],),
        )
    undo = parse_file_undo_request({
        "schema_version": "herizon.files.undo/v1",
        "undo_id": "undo-move-refuse-0001",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_key": "undo-move-refuse-key-0001",
        "requester": value.requester.to_public_dict(),
        "authority": value.authority.to_public_dict(),
        "timeout_ms": 10_000,
    })
    store.prepare_file_undo(undo)
    assert [step["kind"] for step in store.file_transaction_undo_steps(
        parent["id"], value.transaction_id
    )] == [
        "validate_owned_postimage", "stage_source_restore",
        "publish_source_restore", "remove_owned_destination", "verify_restored",
    ]
    session = store.mark_file_undo_executing(
        parent["id"], value.transaction_id, undo.digest
    )["execution_session"]
    token0 = permit_undo(store, parent, value, undo, session, 0)
    store.complete_file_undo_step(
        parent["id"], value.transaction_id, 0, undo.digest, session, token0, {
            "schema_version": "herizon.files.undo-step-receipt/v1",
            "undo_id": undo.undo_id,
            "transaction_id": value.transaction_id,
            "task_id": value.task_id,
            "undo_digest": undo.digest,
            "ordinal": 0,
            "step_kind": "validate_owned_postimage",
            "verification": "CONFIRMED",
            "evidence": {"source": None, "destination": destination},
        },
    )
    token1 = permit_undo(store, parent, value, undo, session, 1)
    staged = {**source, "file_identity": "fs:1:8"}
    store.complete_file_undo_step(
        parent["id"], value.transaction_id, 1, undo.digest, session, token1, {
            "schema_version": "herizon.files.undo-step-receipt/v1",
            "undo_id": undo.undo_id,
            "transaction_id": value.transaction_id,
            "task_id": value.task_id,
            "undo_digest": undo.digest,
            "ordinal": 1,
            "step_kind": "stage_source_restore",
            "verification": "CONFIRMED",
            "evidence": {"source": None, "destination": destination, "staged": staged},
        },
    )
    token2 = permit_undo(store, parent, value, undo, session, 2)
    with pytest.raises(ValueError, match="previous"):
        store.mark_file_undo_step_ready(
            parent["id"], value.transaction_id, 3, undo.digest, session
        )
    restored = {**source, "mtime_ns": "1788773340000000042", "file_identity": "fs:1:42"}
    store.complete_file_undo_step(
        parent["id"], value.transaction_id, 2, undo.digest, session, token2, {
            "schema_version": "herizon.files.undo-step-receipt/v1",
            "undo_id": undo.undo_id,
            "transaction_id": value.transaction_id,
            "task_id": value.task_id,
            "undo_digest": undo.digest,
            "ordinal": 2,
            "step_kind": "publish_source_restore",
            "verification": "CONFIRMED",
            "evidence": {"source": restored, "destination": destination},
        },
    )
    ready3 = store.mark_file_undo_step_ready(
        parent["id"], value.transaction_id, 3, undo.digest, session
    )
    assert ready3["state"] == "ready"
    store.permit_file_undo_step(
        parent["id"], value.transaction_id, 3, undo.digest,
        session, ready3["step_token"],
    )
    with pytest.raises(ValueError, match="durable restore evidence"):
        store.complete_file_undo_step(
            parent["id"], value.transaction_id, 3, undo.digest,
            session, ready3["step_token"], {
                "schema_version": "herizon.files.undo-step-receipt/v1",
                "undo_id": undo.undo_id,
                "transaction_id": value.transaction_id,
                "task_id": value.task_id,
                "undo_digest": undo.digest,
                "ordinal": 3,
                "step_kind": "remove_owned_destination",
                "verification": "CONFIRMED",
                "evidence": {
                    "source": {**restored, "file_identity": "fs:1:43"},
                    "destination": None,
                },
            },
        )


def test_prepare_file_transaction_is_durable_idempotent_and_conflict_safe(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])

    first, inserted = store.prepare_file_transaction(value)
    replay, replay_inserted = store.prepare_file_transaction(value)

    assert inserted is True and replay_inserted is False
    assert replay == first
    assert first["state"] == "prepared"
    assert first["request"] == value.to_public_dict()
    assert first["request_sha256"] == value.digest
    assert store.get_task(parent["id"])["phase"] == "preparing"
    assert store.file_transaction_events(parent["id"], value.transaction_id)[0]["kind"] == "prepared"

    with store.connect() as db:
        db.execute(
            "UPDATE authorized_tasks SET phase='paused' WHERE goal_id=?", (parent["id"],)
        )
    replay_after_phase_change, inserted_after_phase_change = store.prepare_file_transaction(value)
    assert inserted_after_phase_change is False
    assert replay_after_phase_change == first

    changed = value.to_public_dict()
    changed["edit"]["new"] = "different"
    with pytest.raises(ValueError, match="request key"):
        store.prepare_file_transaction(parse_file_transaction_request(changed))


def test_hz015_schema_is_versioned_and_partial_undo_tuple_fails_closed(tmp_path):
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    with store.connect() as db:
        assert db.execute(
            "SELECT version FROM work_schema_versions WHERE component='hz015'"
        ).fetchone()["version"] == 1
    root = tmp_path / "root"; root.mkdir()
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    with store.connect() as db:
        db.execute(
            "UPDATE file_transactions SET undo_id='undo:partial' WHERE transaction_id=?",
            (value.transaction_id,),
        )
    with pytest.raises(RuntimeError, match="partial undo tuple"):
        WorkStore(path)


def test_unknown_hz015_schema_version_fails_closed(tmp_path):
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    with store.connect() as db:
        db.execute(
            "UPDATE work_schema_versions SET version=99 WHERE component='hz015'"
        )
    with pytest.raises(RuntimeError, match="Unsupported HZ015"):
        WorkStore(path)


def test_prepare_requires_matching_project_and_write_capability(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    read_only = task(store, root, key="read-only", capabilities=("read",))
    with pytest.raises(PermissionError, match="write"):
        store.prepare_file_transaction(request(read_only["id"]))

    writable = task(store, root, key="wrong-project")
    payload = request(writable["id"]).to_public_dict()
    payload["authority"]["root_ids"] = ["project:other"]
    payload["source"]["root_id"] = "project:other"
    with pytest.raises(PermissionError, match="project"):
        store.prepare_file_transaction(parse_file_transaction_request(payload))


def test_prepare_cross_root_requires_root_authorized_on_task(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    payload = request(parent["id"]).to_public_dict()
    payload["operation"] = "copy"
    payload["edit"] = None
    payload["authority"]["root_ids"] = ["project:fixture", "known-folder:desktop"]
    payload["destination"] = {
        "root_id": "known-folder:desktop",
        "root_binding_digest": "2" * 64,
        "document_ref": "proposal-copy.txt",
        "policy": "refuse",
        "precondition": {"kind": "absent"},
    }
    value = parse_file_transaction_request(payload)
    with pytest.raises(PermissionError, match="unauthorized task root"):
        store.prepare_file_transaction(value)

    store.authorize_task_root(parent["id"], "known-folder:desktop")
    prepared, inserted = store.prepare_file_transaction(value)
    assert inserted is True
    assert prepared["request"]["authority"]["root_ids"] == [
        "project:fixture", "known-folder:desktop",
    ]


def test_execution_claim_is_atomic_and_only_one_caller_can_mutate(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(
            lambda _: WorkStore(path).mark_file_transaction_executing(
                parent["id"], value.transaction_id, value.digest
            ),
            range(8),
        ))

    assert sum(result["execution_claimed"] is True for result in results) == 1
    assert all(result["state"] == "executing" for result in results)
    winner = next(result for result in results if result["execution_claimed"])
    assert isinstance(winner["execution_session"], str)
    assert all(
        "execution_session" not in result
        for result in results if not result["execution_claimed"]
    )
    with store.connect() as db:
        stored = db.execute(
            "SELECT token_sha256 FROM file_transaction_execution_sessions"
        ).fetchone()["token_sha256"]
    assert stored != winner["execution_session"]
    assert len(store.file_transaction_events(parent["id"], value.transaction_id)) == 2


def test_step_permit_rechecks_cancellation_expiry_and_private_tokens(tmp_path):
    root = tmp_path / "root"; root.mkdir()

    cancelled_store = WorkStore(tmp_path / "cancelled.sqlite3")
    cancelled_task = task(cancelled_store, root, key="cancelled-task")
    cancelled = request(
        cancelled_task["id"], request_key="cancelled-file", transaction_id="cancelled-tx"
    )
    cancelled_store.prepare_file_transaction(cancelled)
    plan(cancelled_store, cancelled_task, cancelled)
    cancelled_session = claim(cancelled_store, cancelled_task, cancelled)
    ready = cancelled_store.mark_file_transaction_step_ready(
        cancelled_task["id"], cancelled.transaction_id, 0,
        cancelled.digest, cancelled_session,
    )
    with cancelled_store.connect() as db:
        db.execute(
            "UPDATE authorized_tasks SET phase='cancel_requested' WHERE goal_id=?",
            (cancelled_task["id"],),
        )
    with pytest.raises(ValueError, match="cancel_requested"):
        cancelled_store.permit_file_transaction_step(
            cancelled_task["id"], cancelled.transaction_id, 0,
            cancelled.digest, cancelled_session, ready["step_token"],
        )

    expired_store = WorkStore(tmp_path / "permit-expired.sqlite3")
    expired_task = task(expired_store, root, key="permit-expired-task")
    expired = request(
        expired_task["id"], request_key="permit-expired-file", transaction_id="permit-expired-tx"
    )
    expired_store.prepare_file_transaction(expired)
    plan(expired_store, expired_task, expired)
    expired_session = claim(expired_store, expired_task, expired)
    expired_ready = expired_store.mark_file_transaction_step_ready(
        expired_task["id"], expired.transaction_id, 0,
        expired.digest, expired_session,
    )
    with expired_store.connect() as db:
        db.execute(
            "UPDATE file_transactions SET created_at=created_at-60 WHERE transaction_id=?",
            (expired.transaction_id,),
        )
    with pytest.raises(ValueError, match="expired"):
        expired_store.permit_file_transaction_step(
            expired_task["id"], expired.transaction_id, 0,
            expired.digest, expired_session, expired_ready["step_token"],
        )

    live_store = WorkStore(tmp_path / "private-tokens.sqlite3")
    live_task = task(live_store, root, key="private-token-task")
    live = request(
        live_task["id"], request_key="private-token-file", transaction_id="private-token-tx"
    )
    live_store.prepare_file_transaction(live)
    plan(live_store, live_task, live)
    live_session = claim(live_store, live_task, live)
    live_ready = live_store.mark_file_transaction_step_ready(
        live_task["id"], live.transaction_id, 0, live.digest, live_session,
    )
    with pytest.raises(ValueError, match="execution session"):
        live_store.permit_file_transaction_step(
            live_task["id"], live.transaction_id, 0, live.digest,
            "x" * 43, live_ready["step_token"],
        )
    with pytest.raises(ValueError, match="step token"):
        live_store.permit_file_transaction_step(
            live_task["id"], live.transaction_id, 0, live.digest,
            live_session, "x" * 43,
        )
    with live_store.connect() as db:
        stored = db.execute(
            "SELECT token_sha256 FROM file_transaction_step_permits"
        ).fetchone()["token_sha256"]
    assert stored != live_ready["step_token"]
    assert live_store.permit_file_transaction_step(
        live_task["id"], live.transaction_id, 0, live.digest,
        live_session, live_ready["step_token"],
    )["state"] == "running"
    with pytest.raises(ValueError, match="consumed"):
        live_store.permit_file_transaction_step(
            live_task["id"], live.transaction_id, 0, live.digest,
            live_session, live_ready["step_token"],
        )


def test_execution_requires_a_durable_step_plan(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    with pytest.raises(ValueError, match="step plan"):
        store.mark_file_transaction_executing(
            parent["id"], value.transaction_id, value.digest
        )


def test_execution_claim_rechecks_parent_phase_and_expiry(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    paused_store = WorkStore(tmp_path / "paused.sqlite3")
    paused_task = task(paused_store, root)
    paused = request(paused_task["id"])
    paused_store.prepare_file_transaction(paused)
    plan(paused_store, paused_task, paused)
    with paused_store.connect() as db:
        db.execute("UPDATE authorized_tasks SET phase='paused' WHERE goal_id=?", (paused_task["id"],))
    with pytest.raises(ValueError, match="paused"):
        paused_store.mark_file_transaction_executing(
            paused_task["id"], paused.transaction_id, paused.digest
        )

    expired_store = WorkStore(tmp_path / "expired.sqlite3")
    expired_task = task(expired_store, root)
    expired = request(expired_task["id"])
    expired_store.prepare_file_transaction(expired)
    plan(expired_store, expired_task, expired)
    with expired_store.connect() as db:
        db.execute(
            "UPDATE file_transactions SET created_at=created_at-60 WHERE transaction_id=?",
            (expired.transaction_id,),
        )
    with pytest.raises(ValueError, match="expired"):
        expired_store.mark_file_transaction_executing(
            expired_task["id"], expired.transaction_id, expired.digest
        )


def test_recovery_marks_inflight_transaction_uncertain_without_retry(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    execution_session = claim(store, parent, value)
    permit(store, parent, value, execution_session, 0)

    restarted = WorkStore(path)
    restarted.recover()
    recovered = restarted.get_file_transaction(parent["id"], value.transaction_id)

    assert recovered["state"] == "uncertain"
    assert restarted.get_task(parent["id"])["phase"] == "partial"
    assert restarted.get_task(parent["id"])["reconcile_required"] is True
    assert restarted.file_transaction_steps(parent["id"], value.transaction_id)[0]["state"] == "uncertain"
    assert restarted.file_transaction_events(parent["id"], value.transaction_id)[-1]["kind"] == "recovered"


def test_step_plan_is_immutable_and_steps_advance_in_order(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan = tuple(
        {"kind": kind, "intent": {"document_ref": "proposal.txt"}}
        for kind in (
            "validate_source", "checkpoint_source", "stage_edit",
            "park_source", "publish_edit", "remove_edit_backup",
            "verify_postimage",
        )
    )

    steps, inserted = store.plan_file_transaction_steps(
        parent["id"], value.transaction_id, value.digest, plan
    )
    replay, replay_inserted = store.plan_file_transaction_steps(
        parent["id"], value.transaction_id, value.digest, plan
    )
    assert inserted is True and replay_inserted is False
    assert replay == steps
    assert [step["state"] for step in steps] == ["planned"] * 7

    changed = (plan[0], {**plan[1], "intent": {"role": "changed"}}, *plan[2:])
    with pytest.raises(ValueError, match="plan"):
        store.plan_file_transaction_steps(
            parent["id"], value.transaction_id, value.digest, changed
        )

    execution_session = claim(store, parent, value)
    with pytest.raises(ValueError, match="previous"):
        store.mark_file_transaction_step_ready(
            parent["id"], value.transaction_id, 1, value.digest, execution_session
        )
    ready = store.mark_file_transaction_step_ready(
        parent["id"], value.transaction_id, 0, value.digest, execution_session
    )
    assert ready["state"] == "ready"
    running = store.permit_file_transaction_step(
        parent["id"], value.transaction_id, 0, value.digest,
        execution_session, ready["step_token"],
    )
    assert running["state"] == "running"
    step_token = ready["step_token"]
    applied, recorded = store.complete_file_transaction_step(
        parent["id"], value.transaction_id, 0, value.digest,
        execution_session, step_token, step_receipt(value),
    )
    assert recorded is True and applied["state"] == "applied"
    same, recorded_again = store.complete_file_transaction_step(
        parent["id"], value.transaction_id, 0, value.digest,
        execution_session, step_token, step_receipt(value),
    )
    assert recorded_again is False and same == applied
    with pytest.raises(ValueError, match="receipt"):
        store.complete_file_transaction_step(
            parent["id"], value.transaction_id, 0, value.digest,
            execution_session, step_token,
            {**step_receipt(value), "verification": "NOT_CHECKED"},
        )
    assert store.mark_file_transaction_step_ready(
        parent["id"], value.transaction_id, 1, value.digest, execution_session
    )["state"] == "ready"


def test_edit_backup_removal_permit_requires_durable_publish_receipt(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    session = claim(store, parent, value)
    with store.connect() as db:
        db.execute(
            "UPDATE file_transaction_steps SET state='applied' "
            "WHERE transaction_id=? AND ordinal<5",
            (value.transaction_id,),
        )
    ready = store.mark_file_transaction_step_ready(
        parent["id"], value.transaction_id, 5, value.digest, session
    )
    with pytest.raises(ValueError, match="durable publish_edit"):
        store.permit_file_transaction_step(
            parent["id"], value.transaction_id, 5, value.digest,
            session, ready["step_token"],
        )


def test_edit_undo_backup_removal_permit_requires_durable_publish_receipt(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    undo, _ = prepare_applied_edit_undo(store, parent, value)
    session = store.mark_file_undo_executing(
        parent["id"], value.transaction_id, undo.digest
    )["execution_session"]
    with store.connect() as db:
        db.execute(
            "UPDATE file_transaction_undo_steps SET state='applied' "
            "WHERE transaction_id=? AND ordinal<4",
            (value.transaction_id,),
        )
    ready = store.mark_file_undo_step_ready(
        parent["id"], value.transaction_id, 4, undo.digest, session
    )
    with pytest.raises(ValueError, match="durable publish_checkpoint_restore"):
        store.permit_file_undo_step(
            parent["id"], value.transaction_id, 4, undo.digest,
            session, ready["step_token"],
        )


@pytest.mark.parametrize(
    "value_factory,forged_kinds",
    [
        (lambda task_id: request(task_id), ("validate_source",)),
        (
            lambda task_id: path_request(task_id, "copy", "refuse"),
            ("validate_source", "copy_stage", "verify_postimage"),
        ),
        (
            lambda task_id: path_request(task_id, "move", "refuse"),
            ("validate_source", "rename_source", "verify_postimage"),
        ),
        (
            lambda task_id: path_request(task_id, "move", "refuse"),
            (
                "validate_source", "checkpoint_source", "copy_stage",
                "rename_source", "verify_postimage",
            ),
        ),
        (
            lambda task_id: path_request(task_id, "move", "replace"),
            (
                "validate_source", "checkpoint_source", "copy_stage",
                "publish_destination", "remove_source", "verify_postimage",
            ),
        ),
        (
            lambda task_id: path_request(task_id, "rename", "replace"),
            ("validate_source", "rename_source", "verify_postimage"),
        ),
    ],
)
def test_step_plan_rejects_operation_or_policy_incomplete_kinds(
    tmp_path, value_factory, forged_kinds
):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = value_factory(parent["id"])
    store.prepare_file_transaction(value)
    forged = tuple({"kind": kind, "intent": {}} for kind in forged_kinds)

    with pytest.raises(ValueError, match="operation and destination policy"):
        store.plan_file_transaction_steps(
            parent["id"], value.transaction_id, value.digest, forged
        )


@pytest.mark.parametrize(
    "operation,policy,expected_kinds",
    [
        (
            "edit", None,
            ("validate_source", "checkpoint_source", "stage_edit",
             "park_source", "publish_edit", "remove_edit_backup",
             "verify_postimage"),
        ),
        (
            "copy", "refuse",
            ("validate_source", "copy_stage", "publish_destination", "verify_postimage"),
        ),
        (
            "copy", "replace",
            ("validate_source", "copy_stage", "validate_destination",
             "checkpoint_destination", "park_destination",
             "publish_destination", "verify_postimage"),
        ),
        (
            "move", "refuse",
            ("validate_source", "checkpoint_source", "rename_source",
             "verify_postimage"),
        ),
        (
            "rename", "refuse",
            ("validate_source", "checkpoint_source", "rename_source", "verify_postimage"),
        ),
        (
            "rename", "replace",
            ("validate_source", "checkpoint_source", "validate_destination",
             "checkpoint_destination", "park_destination",
             "rename_source", "verify_postimage"),
        ),
    ],
)
def test_step_plan_accepts_only_the_complete_operation_policy_sequence(
    tmp_path, operation, policy, expected_kinds
):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"]) if operation == "edit" else path_request(
        parent["id"], operation, policy
    )
    store.prepare_file_transaction(value)
    steps, inserted = store.plan_file_transaction_steps(
        parent["id"], value.transaction_id, value.digest,
        tuple({"kind": kind, "intent": {}} for kind in expected_kinds),
    )

    assert inserted is True
    assert tuple(step["kind"] for step in steps) == expected_kinds


def test_move_plan_accepts_only_atomic_or_saga_and_undo_derives_atomic(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = path_request(parent["id"], "move", "refuse")
    store.prepare_file_transaction(value)
    atomic = (
        "validate_source", "checkpoint_source", "rename_source", "verify_postimage",
    )
    steps, _ = store.plan_file_transaction_steps(
        parent["id"], value.transaction_id, value.digest,
        tuple({"kind": kind, "intent": {}} for kind in atomic),
    )
    assert tuple(step["kind"] for step in steps) == atomic
    assert store.file_transaction_move_mode(parent["id"], value.transaction_id) == "atomic"

    destination = value.source.precondition.to_public_dict()
    applied_receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": value.transaction_id, "task_id": value.task_id,
        "request_digest": value.digest, "capability_id": "files.transaction",
        "effect_state": "applied", "operation": "move",
        "source_postcondition": None, "destination_postcondition": destination,
        "verification": "PASS", "error_code": None,
    }
    receipt_json = json.dumps(applied_receipt, sort_keys=True, separators=(",", ":"))
    with store.connect() as db:
        db.execute(
            "UPDATE file_transactions SET state='applied',result_json=?,result_sha256=? "
            "WHERE transaction_id=?",
            (receipt_json, hashlib.sha256(receipt_json.encode()).hexdigest(), value.transaction_id),
        )
    undo = parse_file_undo_request({
        "schema_version": "herizon.files.undo/v1", "undo_id": "undo-atomic-move-0001",
        "transaction_id": value.transaction_id, "task_id": value.task_id,
        "request_key": "undo-atomic-move-key-0001",
        "requester": value.requester.to_public_dict(),
        "authority": value.authority.to_public_dict(), "timeout_ms": 10_000,
    })
    store.prepare_file_undo(undo)
    assert [step["kind"] for step in store.file_transaction_undo_steps(
        parent["id"], value.transaction_id
    )] == ["validate_owned_postimage", "restore_source", "verify_restored"]
    undo_session = store.mark_file_undo_executing(
        parent["id"], value.transaction_id, undo.digest
    )["execution_session"]
    undo_evidence = (
        {"source": None, "destination": destination},
        {
            "source": value.source.precondition.to_public_dict(),
            "destination": None,
        },
        {
            "source": value.source.precondition.to_public_dict(),
            "destination": None,
        },
    )
    for ordinal, (kind, evidence) in enumerate(zip(
        ("validate_owned_postimage", "restore_source", "verify_restored"),
        undo_evidence,
    )):
        token = permit_undo(
            store, parent, value, undo, undo_session, ordinal
        )
        store.complete_file_undo_step(
            parent["id"], value.transaction_id, ordinal, undo.digest,
            undo_session, token, {
                "schema_version": "herizon.files.undo-step-receipt/v1",
                "undo_id": undo.undo_id, "transaction_id": value.transaction_id,
                "task_id": value.task_id, "undo_digest": undo.digest,
                "ordinal": ordinal, "step_kind": kind,
                "verification": "CONFIRMED", "evidence": evidence,
            },
        )
    undone, recorded = store.record_file_undo_receipt(
        parent["id"], value.transaction_id, undo_session, {
            "schema_version": "herizon.files.undo-receipt/v1",
            "undo_id": undo.undo_id, "transaction_id": value.transaction_id,
            "task_id": value.task_id, "undo_digest": undo.digest,
            "effect_state": "undone",
            "source_postcondition": value.source.precondition.to_public_dict(),
            "destination_postcondition": None,
            "verification": "PASS", "error_code": None,
        },
    )
    assert recorded is True and undone["state"] == "undone"

    saga_parent = task(store, root, key="transaction-task-saga")
    second = path_request(
        saga_parent["id"], "move", "refuse"
    ).to_public_dict()
    second["transaction_id"] = "transaction-move-saga-0002"
    second["request_key"] = "move-saga-key-0002"
    saga_value = parse_file_transaction_request(second)
    store.prepare_file_transaction(saga_value)
    saga = (
        "validate_source", "checkpoint_source", "copy_stage",
        "publish_destination", "remove_source", "verify_postimage",
    )
    store.plan_file_transaction_steps(
        saga_parent["id"], saga_value.transaction_id, saga_value.digest,
        tuple({"kind": kind, "intent": {}} for kind in saga),
    )
    assert store.file_transaction_move_mode(
        saga_parent["id"], saga_value.transaction_id
    ) == "saga"


def test_checkpoint_storage_reference_is_private_and_replay_is_exact(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    execution_session = claim(store, parent, value)
    first_token = permit(store, parent, value, execution_session, 0)
    store.complete_file_transaction_step(
        parent["id"], value.transaction_id, 0, value.digest,
        execution_session, first_token, step_receipt(value),
    )
    checkpoint_token = permit(store, parent, value, execution_session, 1)
    checkpoint_id = "checkpoint:" + hashlib.sha256(
        f"{value.transaction_id}:source_preimage".encode("utf-8")
    ).hexdigest()[:32]
    storage_ref = (
        hashlib.sha256(value.transaction_id.encode("utf-8")).hexdigest()[:32]
        + "/"
        + hashlib.sha256(checkpoint_id.encode("utf-8")).hexdigest()
        + ".bin"
    )
    metadata = {
        "schema_version": "herizon.files.checkpoint/v1",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_digest": value.digest,
        "step_ordinal": 1,
        "role": "source_preimage",
        "root_id": value.source.root_id,
        "document_ref": value.source.document_ref,
        "file": value.source.precondition.to_public_dict(),
        "storage_sha256": value.source.precondition.sha256,
    }
    public, inserted = store.record_file_transaction_checkpoint(
        parent["id"], value.transaction_id, 1, value.digest,
        execution_session, checkpoint_token, checkpoint_id, metadata, storage_ref,
    )
    replay, replay_inserted = store.record_file_transaction_checkpoint(
        parent["id"], value.transaction_id, 1, value.digest,
        execution_session, checkpoint_token, checkpoint_id, metadata, storage_ref,
    )
    assert inserted is True and replay_inserted is False and replay == public
    assert "storage_ref" not in public
    assert public["metadata"] == metadata
    assert store.file_transaction_checkpoints(parent["id"], value.transaction_id) == [public]
    with pytest.raises(ValueError, match="checkpoint"):
        store.record_file_transaction_checkpoint(
            parent["id"], value.transaction_id, 1, value.digest,
            execution_session, checkpoint_token, checkpoint_id,
            {**metadata, "storage_sha256": "f" * 64}, storage_ref,
        )
    for unsafe in ("C:checkpoint.bin", "name:stream", "CON", "nested\\checkpoint.bin"):
        with pytest.raises(ValueError, match="storage reference"):
            store.record_file_transaction_checkpoint(
                parent["id"], value.transaction_id, 1, value.digest,
                execution_session, checkpoint_token, checkpoint_id, metadata, unsafe,
            )
    with pytest.raises(ValueError, match="token"):
        store.record_file_transaction_checkpoint(
            parent["id"], value.transaction_id, 1, value.digest,
            execution_session, "x" * 43, checkpoint_id, metadata, storage_ref,
        )


def test_final_receipt_requires_all_steps_and_completes_task_once(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    execution_session = claim(store, parent, value)
    post = edit_postcondition()
    receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": value.transaction_id,
        "task_id": parent["id"],
        "request_digest": value.digest,
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": "edit",
        "source_postcondition": post,
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }
    with pytest.raises(ValueError, match="steps"):
        store.record_file_transaction_receipt(
            parent["id"], value.transaction_id, execution_session, receipt
        )
    complete_edit_plan(store, parent, value, execution_session, post)
    applied, recorded = store.record_file_transaction_receipt(
        parent["id"], value.transaction_id, execution_session, receipt
    )
    replay, replay_recorded = store.record_file_transaction_receipt(
        parent["id"], value.transaction_id, execution_session, receipt
    )
    assert recorded is True and replay_recorded is False
    assert applied == replay and applied["state"] == "applied"
    assert store.get_task(parent["id"])["phase"] == "completed"
    changed = {**receipt, "source_postcondition": {**post, "bytes": 6}}
    with pytest.raises(ValueError, match="receipt"):
        store.record_file_transaction_receipt(
            parent["id"], value.transaction_id, execution_session, changed
        )


def test_applied_receipt_must_equal_durable_verify_postimage_evidence(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    execution_session = claim(store, parent, value)
    verified = edit_postcondition()
    complete_edit_plan(store, parent, value, execution_session, verified)
    forged = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_digest": value.digest,
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": "edit",
        "source_postcondition": {**verified, "sha256": "c" * 64},
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }

    with pytest.raises(ValueError, match="exact new edit content"):
        store.record_file_transaction_receipt(
            parent["id"], value.transaction_id, execution_session, forged
        )


def test_failed_receipt_is_refused_after_a_consequential_step_may_have_mutated(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    execution_session = claim(store, parent, value)
    for ordinal, kind in enumerate(
        ("validate_source", "checkpoint_source", "stage_edit")
    ):
        token = permit(store, parent, value, execution_session, ordinal)
        store.complete_file_transaction_step(
            parent["id"], value.transaction_id, ordinal, value.digest,
            execution_session, token, step_receipt(value, ordinal, kind),
        )
    permit(store, parent, value, execution_session, 3)
    failed = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_digest": value.digest,
        "capability_id": "files.transaction",
        "effect_state": "failed",
        "operation": "edit",
        "source_postcondition": None,
        "destination_postcondition": None,
        "verification": "FAIL",
        "error_code": "NATIVE_STEP_FAILED",
    }
    with pytest.raises(ValueError, match="uncertain"):
        store.record_file_transaction_receipt(
            parent["id"], value.transaction_id, execution_session, failed
        )


def prepare_applied_edit_undo(store, parent, value):
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    apply_session = claim(store, parent, value)
    complete_edit_plan(store, parent, value, apply_session)
    applied_receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_digest": value.digest,
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": "edit",
        "source_postcondition": edit_postcondition(),
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }
    store.record_file_transaction_receipt(
        parent["id"], value.transaction_id, apply_session, applied_receipt
    )
    undo_value = parse_file_undo_request({
        "schema_version": "herizon.files.undo/v1",
        "undo_id": "undo-0001",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_key": "undo-file-change-0001",
        "requester": value.requester.to_public_dict(),
        "authority": value.authority.to_public_dict(),
        "timeout_ms": 10_000,
    })
    store.prepare_file_undo(undo_value)
    return undo_value, applied_receipt


def test_edit_undo_checkpoint_material_is_private_exact_and_retryable(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    apply_session = claim(store, parent, value)
    token0 = permit(store, parent, value, apply_session, 0)
    store.complete_file_transaction_step(
        parent["id"], value.transaction_id, 0, value.digest, apply_session, token0,
        step_receipt(value, 0, "validate_source"),
    )
    checkpoint_token = permit(store, parent, value, apply_session, 1)
    checkpoint_id = "checkpoint:" + hashlib.sha256(
        f"{value.transaction_id}:source_preimage".encode()
    ).hexdigest()[:32]
    storage_ref = (
        hashlib.sha256(value.transaction_id.encode()).hexdigest()[:32]
        + "/" + hashlib.sha256(checkpoint_id.encode()).hexdigest() + ".bin"
    )
    metadata = {
        "schema_version": "herizon.files.checkpoint/v1",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_digest": value.digest,
        "step_ordinal": 1,
        "role": "source_preimage",
        "root_id": value.source.root_id,
        "document_ref": value.source.document_ref,
        "file": value.source.precondition.to_public_dict(),
        "storage_sha256": value.source.precondition.sha256,
    }
    store.record_file_transaction_checkpoint(
        parent["id"], value.transaction_id, 1, value.digest, apply_session,
        checkpoint_token, checkpoint_id, metadata, storage_ref,
    )
    store.complete_file_transaction_step(
        parent["id"], value.transaction_id, 1, value.digest, apply_session,
        checkpoint_token, step_receipt(value, 1, "checkpoint_source"),
    )
    for ordinal, kind in enumerate((
        "stage_edit", "park_source", "publish_edit", "remove_edit_backup",
        "verify_postimage",
    ), 2):
        token = permit(store, parent, value, apply_session, ordinal)
        store.complete_file_transaction_step(
            parent["id"], value.transaction_id, ordinal, value.digest,
            apply_session, token, step_receipt(value, ordinal, kind),
        )
    applied_receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": value.transaction_id, "task_id": value.task_id,
        "request_digest": value.digest, "capability_id": "files.transaction",
        "effect_state": "applied", "operation": "edit",
        "source_postcondition": edit_postcondition(), "destination_postcondition": None,
        "verification": "PASS", "error_code": None,
    }
    store.record_file_transaction_receipt(
        parent["id"], value.transaction_id, apply_session, applied_receipt,
    )
    undo, _ = prepare_applied_edit_undo_from_applied(store, parent, value)
    claim_result = store.mark_file_undo_executing(parent["id"], value.transaction_id, undo.digest)
    undo_session = claim_result["execution_session"]
    token = permit_undo(store, parent, value, undo, undo_session, 0)
    store.complete_file_undo_step(
        parent["id"], value.transaction_id, 0, undo.digest, undo_session, token, {
            "schema_version": "herizon.files.undo-step-receipt/v1",
            "undo_id": undo.undo_id, "transaction_id": value.transaction_id,
            "task_id": value.task_id, "undo_digest": undo.digest, "ordinal": 0,
            "step_kind": "validate_owned_postimage", "verification": "CONFIRMED",
            "evidence": {
                "source": edit_postcondition(), "staged": None, "backup": None,
            },
        },
    )
    ready = store.mark_file_undo_step_ready(
        parent["id"], value.transaction_id, 1, undo.digest, undo_session,
    )
    kwargs = dict(
        task_id=parent["id"], transaction_id=value.transaction_id, step_ordinal=1,
        undo_digest=undo.digest, execution_session=undo_session,
        step_token=ready["step_token"],
    )
    assert store.file_undo_checkpoint_material(**kwargs) == {
        "checkpoint_id": checkpoint_id, "role": "source_preimage", "state": "verified",
        "metadata": metadata, "storage_ref": storage_ref,
    }
    assert store.file_undo_checkpoint_material(**kwargs)["storage_ref"] == storage_ref
    assert "storage_ref" not in store.file_transaction_checkpoints(
        parent["id"], value.transaction_id,
    )[0]
    with pytest.raises(ValueError, match="^Undo checkpoint material is unavailable$"):
        store.file_undo_checkpoint_material(**{**kwargs, "step_token": "x" * 43})


def prepare_applied_edit_undo_from_applied(store, parent, value):
    undo_value = parse_file_undo_request({
        "schema_version": "herizon.files.undo/v1", "undo_id": "undo-0001",
        "transaction_id": value.transaction_id, "task_id": value.task_id,
        "request_key": "undo-file-change-0001",
        "requester": value.requester.to_public_dict(),
        "authority": value.authority.to_public_dict(), "timeout_ms": 10_000,
    })
    store.prepare_file_undo(undo_value)
    return undo_value, store.get_file_transaction(parent["id"], value.transaction_id)["result"]


def test_undo_lifecycle_is_durable_private_and_exact(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    execution_session = claim(store, parent, value)
    complete_edit_plan(store, parent, value, execution_session)
    applied_receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_digest": value.digest,
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": "edit",
        "source_postcondition": edit_postcondition(),
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }
    store.record_file_transaction_receipt(
        parent["id"], value.transaction_id, execution_session, applied_receipt
    )
    undo = parse_file_undo_request({
        "schema_version": "herizon.files.undo/v1",
        "undo_id": "undo-0001",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_key": "undo-file-change-0001",
        "requester": value.requester.to_public_dict(),
        "authority": value.authority.to_public_dict(),
        "timeout_ms": 10_000,
    })
    prepared, inserted = store.prepare_file_undo(undo)
    replay, replay_inserted = store.prepare_file_undo(undo)
    assert inserted is True and replay_inserted is False and replay == prepared
    assert prepared["state"] == "undo_prepared"
    claimed = store.mark_file_undo_executing(
        parent["id"], value.transaction_id, undo.digest
    )
    assert claimed["execution_claimed"] is True
    assert "execution_session" in claimed
    second = store.mark_file_undo_executing(
        parent["id"], value.transaction_id, undo.digest
    )
    assert second["execution_claimed"] is False
    assert "execution_session" not in second
    undo_receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo.undo_id,
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "undo_digest": undo.digest,
        "effect_state": "undone",
        "source_postcondition": value.source.precondition.to_public_dict(),
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }
    with pytest.raises(ValueError, match="steps"):
        store.record_file_undo_receipt(
            parent["id"], value.transaction_id,
            claimed["execution_session"], undo_receipt,
        )
    assert [step["kind"] for step in store.file_transaction_undo_steps(
        parent["id"], value.transaction_id
    )] == [
        "validate_owned_postimage", "stage_checkpoint_restore",
        "park_edit_postimage", "publish_checkpoint_restore",
        "remove_undo_backup", "verify_restored",
    ]
    for ordinal, kind in enumerate(
        (
            "validate_owned_postimage", "stage_checkpoint_restore",
            "park_edit_postimage", "publish_checkpoint_restore",
            "remove_undo_backup", "verify_restored",
        )
    ):
        ready = store.mark_file_undo_step_ready(
            parent["id"], value.transaction_id, ordinal, undo.digest,
            claimed["execution_session"],
        )
        store.permit_file_undo_step(
            parent["id"], value.transaction_id, ordinal, undo.digest,
            claimed["execution_session"], ready["step_token"],
        )
        store.complete_file_undo_step(
            parent["id"], value.transaction_id, ordinal, undo.digest,
            claimed["execution_session"], ready["step_token"],
            undo_step_receipt(
                value, undo, applied_receipt["source_postcondition"], ordinal, kind
            ),
        )
    undone, recorded = store.record_file_undo_receipt(
        parent["id"], value.transaction_id, claimed["execution_session"], undo_receipt
    )
    assert recorded is True and undone["state"] == "undone"
    assert undone["undo_receipt"] == undo_receipt
    assert store.get_task(parent["id"])["phase"] == "completed"


def test_restart_paused_undo_preparation_requires_digest_bound_reauthorization(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    parent = task(store, root)
    value = request(parent["id"])
    undo, _ = prepare_applied_edit_undo(store, parent, value)

    restarted = WorkStore(path)
    restarted.recover()
    assert restarted.get_file_transaction(
        parent["id"], value.transaction_id
    )["state"] == "undo_prepared"
    assert restarted.get_task(parent["id"])["phase"] == "paused"
    assert restarted.get_task(parent["id"])["reconcile_required"] is True
    with pytest.raises(ValueError, match="digest"):
        restarted.reauthorize_prepared_file_undo(
            parent["id"], value.transaction_id, "f" * 64
        )

    resumed = restarted.reauthorize_prepared_file_undo(
        parent["id"], value.transaction_id, undo.digest
    )
    replay = restarted.reauthorize_prepared_file_undo(
        parent["id"], value.transaction_id, undo.digest
    )
    assert resumed == replay
    assert resumed["state"] == "undo_prepared"
    assert restarted.get_task(parent["id"])["phase"] == "preparing"
    assert restarted.get_task(parent["id"])["reconcile_required"] is False
    assert restarted.file_transaction_events(
        parent["id"], value.transaction_id
    )[-1]["kind"] == "undo_reauthorized"


@pytest.mark.parametrize("operation", ["copy", "rename"])
def test_replace_undo_restores_both_preimages_with_operation_specific_steps(
    tmp_path, operation
):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = path_request(parent["id"], operation, "replace")
    undo, applied_receipt = complete_replace_path_transaction(store, parent, value)
    expected = (
        (
            "validate_owned_postimage", "park_owned_destination",
            "restore_destination", "remove_undo_quarantine", "verify_restored",
        )
        if operation == "copy"
        else (
            "validate_owned_postimage", "restore_source",
            "restore_destination", "verify_restored",
        )
    )
    assert tuple(step["kind"] for step in store.file_transaction_undo_steps(
        parent["id"], value.transaction_id
    )) == expected
    undo_session = complete_replace_undo(
        store, parent, value, undo, applied_receipt
    )
    receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo.undo_id,
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "undo_digest": undo.digest,
        "effect_state": "undone",
        "source_postcondition": value.source.precondition.to_public_dict(),
        "destination_postcondition": value.destination.precondition.file.to_public_dict(),
        "verification": "PASS",
        "error_code": None,
    }
    result, recorded = store.record_file_undo_receipt(
        parent["id"], value.transaction_id, undo_session, receipt
    )
    assert recorded is True
    assert result["state"] == "undone"


def test_undone_receipt_must_equal_durable_verify_restored_evidence(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = path_request(parent["id"], "copy", "replace")
    undo, applied_receipt = complete_replace_path_transaction(store, parent, value)
    undo_session = complete_replace_undo(
        store, parent, value, undo, applied_receipt
    )
    steps = store.file_transaction_undo_steps(parent["id"], value.transaction_id)
    forged_evidence = steps[-1]["receipt"]
    forged_evidence["evidence"]["destination"]["sha256"] = "e" * 64
    with store.connect() as db:
        db.execute(
            "UPDATE file_transaction_undo_steps SET receipt_json=? "
            "WHERE transaction_id=? AND ordinal=?",
            (json.dumps(forged_evidence), value.transaction_id, steps[-1]["ordinal"]),
        )
    receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo.undo_id,
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "undo_digest": undo.digest,
        "effect_state": "undone",
        "source_postcondition": value.source.precondition.to_public_dict(),
        "destination_postcondition": value.destination.precondition.file.to_public_dict(),
        "verification": "PASS",
        "error_code": None,
    }

    with pytest.raises(ValueError, match="durable verify_restored evidence"):
        store.record_file_undo_receipt(
            parent["id"], value.transaction_id, undo_session, receipt
        )


def test_copy_replace_undo_preserves_source_edit_measured_at_ownership_check(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = path_request(parent["id"], "copy", "replace")
    undo, applied_receipt = complete_replace_path_transaction(
        store, parent, value
    )
    current_source = {
        "sha256": hashlib.sha256(b"edited after copy").hexdigest(),
        "bytes": len(b"edited after copy"),
        "mtime_ns": "1788773340000000099",
        "file_identity": value.source.precondition.file_identity,
    }
    undo_session = complete_replace_undo(
        store, parent, value, undo, applied_receipt,
        current_copy_source=current_source,
    )
    result, recorded = store.record_file_undo_receipt(
        parent["id"], value.transaction_id, undo_session, {
            "schema_version": "herizon.files.undo-receipt/v1",
            "undo_id": undo.undo_id,
            "transaction_id": value.transaction_id,
            "task_id": value.task_id,
            "undo_digest": undo.digest,
            "effect_state": "undone",
            "source_postcondition": current_source,
            "destination_postcondition": (
                value.destination.precondition.file.to_public_dict()
            ),
            "verification": "PASS", "error_code": None,
        },
    )
    assert recorded is True
    assert result["state"] == "undone"


def test_undo_conflict_is_durable_and_cannot_advance_to_mutation(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    undo_value, applied_receipt = prepare_applied_edit_undo(
        store, parent, value
    )
    claim_value = store.mark_file_undo_executing(
        parent["id"], value.transaction_id, undo_value.digest
    )
    undo_session = claim_value["execution_session"]
    ready = store.mark_file_undo_step_ready(
        parent["id"], value.transaction_id, 0, undo_value.digest, undo_session
    )
    store.permit_file_undo_step(
        parent["id"], value.transaction_id, 0, undo_value.digest,
        undo_session, ready["step_token"],
    )
    observed = {
        **applied_receipt["source_postcondition"],
        "sha256": "c" * 64,
        "mtime_ns": "1788773340000000002",
    }
    completed, inserted = store.complete_file_undo_step(
        parent["id"], value.transaction_id, 0, undo_value.digest,
        undo_session, ready["step_token"], {
            "schema_version": "herizon.files.undo-step-receipt/v1",
            "undo_id": undo_value.undo_id,
            "transaction_id": value.transaction_id,
            "task_id": value.task_id,
            "undo_digest": undo_value.digest,
            "ordinal": 0,
            "step_kind": "validate_owned_postimage",
            "verification": "CONFLICT",
            "evidence": {"source": observed, "staged": None, "backup": None},
        },
    )
    assert inserted is True and completed["state"] == "failed"
    with pytest.raises(ValueError, match="previous"):
        store.mark_file_undo_step_ready(
            parent["id"], value.transaction_id, 1,
            undo_value.digest, undo_session,
        )
    conflict_receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo_value.undo_id,
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "undo_digest": undo_value.digest,
        "effect_state": "undo_conflict",
        "source_postcondition": observed,
        "destination_postcondition": None,
        "verification": "CONFLICT",
        "error_code": "POSTIMAGE_CHANGED",
    }
    forged = {**conflict_receipt, "source_postcondition": {
        **observed, "sha256": "d" * 64,
    }}
    with pytest.raises(ValueError, match="observed conflict"):
        store.record_file_undo_receipt(
            parent["id"], value.transaction_id, undo_session, forged
        )
    result, recorded = store.record_file_undo_receipt(
        parent["id"], value.transaction_id, undo_session, conflict_receipt
    )
    assert recorded is True and result["state"] == "undo_conflict"
    assert store.get_task(parent["id"])["phase"] == "partial"
    assert store.get_task(parent["id"])["reconcile_required"] is True


def test_undo_execution_claim_is_atomic_and_restart_revokes_private_authority(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    parent = task(store, root)
    value = request(parent["id"])
    undo_value, applied_receipt = prepare_applied_edit_undo(
        store, parent, value
    )
    with ThreadPoolExecutor(max_workers=2) as executor:
        claims = list(executor.map(
            lambda _: store.mark_file_undo_executing(
                parent["id"], value.transaction_id, undo_value.digest
            ),
            range(2),
        ))
    winners = [item for item in claims if item["execution_claimed"]]
    assert len(winners) == 1
    undo_session = winners[0]["execution_session"]
    ready0 = store.mark_file_undo_step_ready(
        parent["id"], value.transaction_id, 0, undo_value.digest, undo_session
    )
    store.permit_file_undo_step(
        parent["id"], value.transaction_id, 0, undo_value.digest,
        undo_session, ready0["step_token"],
    )
    store.complete_file_undo_step(
        parent["id"], value.transaction_id, 0, undo_value.digest,
        undo_session, ready0["step_token"], {
            "schema_version": "herizon.files.undo-step-receipt/v1",
            "undo_id": undo_value.undo_id,
            "transaction_id": value.transaction_id,
            "task_id": value.task_id,
            "undo_digest": undo_value.digest,
            "ordinal": 0,
            "step_kind": "validate_owned_postimage",
            "verification": "CONFIRMED",
            "evidence": {
                "source": applied_receipt["source_postcondition"],
                "staged": None,
                "backup": None,
            },
        },
    )
    ready1 = store.mark_file_undo_step_ready(
        parent["id"], value.transaction_id, 1, undo_value.digest, undo_session
    )
    store.permit_file_undo_step(
        parent["id"], value.transaction_id, 1, undo_value.digest,
        undo_session, ready1["step_token"],
    )

    restarted = WorkStore(path)
    restarted.recover()
    recovered = restarted.get_file_transaction(parent["id"], value.transaction_id)
    assert recovered["state"] == "uncertain"
    assert restarted.file_transaction_undo_steps(
        parent["id"], value.transaction_id
    )[1]["state"] == "uncertain"
    with pytest.raises(ValueError, match="session"):
        restarted.complete_file_undo_step(
            parent["id"], value.transaction_id, 1, undo_value.digest,
            undo_session, ready1["step_token"], {},
        )


def test_lost_ready_response_rotates_apply_permit_and_invalidates_old_token(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    execution_session = claim(store, parent, value)
    first = store.mark_file_transaction_step_ready(
        parent["id"], value.transaction_id, 0, value.digest, execution_session
    )
    rotated = store.mark_file_transaction_step_ready(
        parent["id"], value.transaction_id, 0, value.digest, execution_session
    )
    assert first["step_token"] != rotated["step_token"]
    assert rotated["permit_claimed"] is True
    with pytest.raises(ValueError, match="does not match"):
        store.permit_file_transaction_step(
            parent["id"], value.transaction_id, 0, value.digest,
            execution_session, first["step_token"],
        )
    assert store.permit_file_transaction_step(
        parent["id"], value.transaction_id, 0, value.digest,
        execution_session, rotated["step_token"],
    )["state"] == "running"


def test_lost_ready_response_rotates_undo_permit_and_invalidates_old_token(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    parent = task(store, root)
    value = request(parent["id"])
    undo_value, _ = prepare_applied_edit_undo(store, parent, value)
    claim_value = store.mark_file_undo_executing(
        parent["id"], value.transaction_id, undo_value.digest
    )
    session = claim_value["execution_session"]
    first = store.mark_file_undo_step_ready(
        parent["id"], value.transaction_id, 0, undo_value.digest, session
    )
    rotated = store.mark_file_undo_step_ready(
        parent["id"], value.transaction_id, 0, undo_value.digest, session
    )
    assert first["step_token"] != rotated["step_token"]
    with pytest.raises(ValueError, match="does not match"):
        store.permit_file_undo_step(
            parent["id"], value.transaction_id, 0, undo_value.digest,
            session, first["step_token"],
        )
    assert store.permit_file_undo_step(
        parent["id"], value.transaction_id, 0, undo_value.digest,
        session, rotated["step_token"],
    )["state"] == "running"


def failed_apply_receipt(value):
    return {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_digest": value.digest,
        "capability_id": "files.transaction",
        "effect_state": "failed",
        "operation": value.operation,
        "source_postcondition": None,
        "destination_postcondition": None,
        "verification": "FAIL",
        "error_code": "RECONCILED_NO_EFFECT",
    }


def test_recovered_apply_no_effect_reconciliation_is_session_independent_and_replay_safe(
    tmp_path,
):
    root = tmp_path / "root"; root.mkdir()
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    claim(store, parent, value)
    WorkStore(path).recover()
    restarted = WorkStore(path)
    observation = {
        "source": value.source.precondition.to_public_dict(),
        "destination": None, "staged": None, "backup": None,
    }
    receipt = failed_apply_receipt(value)

    first, settled, recorded = restarted.record_file_transaction_reconciliation(
        parent["id"], value.transaction_id, value.digest,
        "apply", observation, receipt,
    )
    replay, replay_settled, replay_recorded = (
        restarted.record_file_transaction_reconciliation(
            parent["id"], value.transaction_id, value.digest,
            "apply", observation, receipt,
        )
    )
    assert settled is True and recorded is True
    assert replay_settled is True and replay_recorded is False
    assert replay == first and first["state"] == "failed"


def test_recovered_apply_inconclusive_observation_stays_uncertain_idempotently(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    claim(store, parent, value)
    WorkStore(path).recover()
    observation = {
        "source": {**value.source.precondition.to_public_dict(), "sha256": "c" * 64},
        "destination": None, "staged": None, "backup": None,
    }

    current, settled, recorded = store.record_file_transaction_reconciliation(
        parent["id"], value.transaction_id, value.digest,
        "apply", observation, None,
    )
    replay, replay_settled, replay_recorded = store.record_file_transaction_reconciliation(
        parent["id"], value.transaction_id, value.digest,
        "apply", observation, None,
    )
    assert current == replay
    assert settled is False and replay_settled is False
    assert recorded is True and replay_recorded is False
    assert current["state"] == "uncertain"
    events = store.file_transaction_events(parent["id"], value.transaction_id)
    assert [event["kind"] for event in events].count("reconciliation_observed") == 1


def test_recovered_successful_apply_requires_observation_matching_receipt(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    execution_session = claim(store, parent, value)
    complete_edit_plan(store, parent, value, execution_session)
    WorkStore(path).recover()
    postimage = edit_postcondition()
    receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "request_digest": value.digest,
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": "edit",
        "source_postcondition": postimage,
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }
    mismatched = {
        "source": {**postimage, "sha256": "c" * 64},
        "destination": None, "staged": None, "backup": None,
    }
    current, settled, recorded = store.record_file_transaction_reconciliation(
        parent["id"], value.transaction_id, value.digest,
        "apply", mismatched, receipt,
    )
    assert current["state"] == "uncertain"
    assert settled is False and recorded is True

    result, settled, recorded = store.record_file_transaction_reconciliation(
        parent["id"], value.transaction_id, value.digest,
        "apply", {
            "source": postimage, "destination": None,
            "staged": None, "backup": None,
        }, receipt,
    )
    assert result["state"] == "applied"
    assert settled is True and recorded is True


def test_reconciliation_rejects_mode_lineage_and_observation_forgery(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    parent = task(store, root)
    value = request(parent["id"])
    store.prepare_file_transaction(value)
    plan(store, parent, value)
    claim(store, parent, value)
    WorkStore(path).recover()
    observation = {
        "source": value.source.precondition.to_public_dict(),
        "destination": None, "staged": None, "backup": None,
    }
    with pytest.raises(ValueError, match="mode"):
        store.record_file_transaction_reconciliation(
            parent["id"], value.transaction_id, value.digest,
            "undo", observation, None,
        )
    with pytest.raises(ValueError, match="digest"):
        store.record_file_transaction_reconciliation(
            parent["id"], value.transaction_id, "f" * 64,
            "apply", observation, None,
        )
    forged_receipt = {**failed_apply_receipt(value), "request_digest": "f" * 64}
    with pytest.raises(ValueError, match="lineage"):
        store.record_file_transaction_reconciliation(
            parent["id"], value.transaction_id, value.digest,
            "apply", observation, forged_receipt,
        )
    with pytest.raises(ValueError, match="fields"):
        store.record_file_transaction_reconciliation(
            parent["id"], value.transaction_id, value.digest,
            "apply", {**observation, "native_path": "E:\\secret"}, None,
        )


def test_recovered_undo_no_effect_requires_applied_postimage_observation(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    parent = task(store, root)
    value = request(parent["id"])
    undo, applied_receipt = prepare_applied_edit_undo(store, parent, value)
    store.mark_file_undo_executing(parent["id"], value.transaction_id, undo.digest)
    WorkStore(path).recover()
    receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo.undo_id,
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "undo_digest": undo.digest,
        "effect_state": "failed",
        "source_postcondition": applied_receipt["source_postcondition"],
        "destination_postcondition": None,
        "verification": "FAIL",
        "error_code": "RECONCILED_NO_EFFECT",
    }
    observation = {
        "source": applied_receipt["source_postcondition"],
        "destination": None, "staged": None, "backup": None,
    }
    result, settled, recorded = store.record_file_transaction_reconciliation(
        parent["id"], value.transaction_id, value.digest,
        "undo", observation, receipt,
    )
    assert settled is True and recorded is True
    assert result["state"] == "failed"


def test_recovered_undo_conflict_receipt_remains_uncertain(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    parent = task(store, root)
    value = request(parent["id"])
    undo, applied_receipt = prepare_applied_edit_undo(store, parent, value)
    store.mark_file_undo_executing(parent["id"], value.transaction_id, undo.digest)
    WorkStore(path).recover()
    observed = {
        **applied_receipt["source_postcondition"],
        "sha256": "c" * 64,
    }
    receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo.undo_id,
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "undo_digest": undo.digest,
        "effect_state": "undo_conflict",
        "source_postcondition": observed,
        "destination_postcondition": None,
        "verification": "CONFLICT",
        "error_code": "POSTIMAGE_CHANGED",
    }
    current, settled, recorded = store.record_file_transaction_reconciliation(
        parent["id"], value.transaction_id, value.digest,
        "undo", {
            "source": observed, "destination": None,
            "staged": None, "backup": None,
        }, receipt,
    )
    assert current["state"] == "uncertain"
    assert settled is False and recorded is True


def test_recovered_successful_undo_requires_observation_matching_receipt(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    path = tmp_path / "work.sqlite3"
    store = WorkStore(path)
    parent = task(store, root)
    value = request(parent["id"])
    undo, applied_receipt = prepare_applied_edit_undo(store, parent, value)
    claim_value = store.mark_file_undo_executing(
        parent["id"], value.transaction_id, undo.digest
    )
    undo_session = claim_value["execution_session"]
    for ordinal, kind in enumerate(
        (
            "validate_owned_postimage", "stage_checkpoint_restore",
            "park_edit_postimage", "publish_checkpoint_restore",
            "remove_undo_backup", "verify_restored",
        )
    ):
        token = permit_undo(store, parent, value, undo, undo_session, ordinal)
        store.complete_file_undo_step(
            parent["id"], value.transaction_id, ordinal, undo.digest,
            undo_session, token,
            undo_step_receipt(
                value, undo, applied_receipt["source_postcondition"], ordinal, kind
            ),
        )
    WorkStore(path).recover()
    receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo.undo_id,
        "transaction_id": value.transaction_id,
        "task_id": value.task_id,
        "undo_digest": undo.digest,
        "effect_state": "undone",
        "source_postcondition": value.source.precondition.to_public_dict(),
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }
    result, settled, recorded = store.record_file_transaction_reconciliation(
        parent["id"], value.transaction_id, value.digest,
        "undo", {
            "source": value.source.precondition.to_public_dict(),
            "destination": None, "staged": None, "backup": None,
        }, receipt,
    )
    assert result["state"] == "undone"
    assert settled is True and recorded is True
