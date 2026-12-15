from dataclasses import replace
import hashlib
import json

import pytest

from li.capabilities.file_transaction_service import FileTransactionPreparationService
from li.capabilities.file_transaction_contracts import (
    parse_file_transaction_request,
    parse_file_undo_request,
)
from li.capabilities.windows_bindings import WindowsBindingRegistry
from li.work_store import WorkStore


def _fixture(tmp_path):
    source_root = tmp_path / "source"
    destination_root = tmp_path / "destination"
    (source_root / "drafts").mkdir(parents=True)
    (destination_root / "archive").mkdir(parents=True)
    source = source_root / "drafts" / "proposal.bin"
    source.write_bytes(b"source-bytes\x00")
    destination = destination_root / "archive" / "proposal.bin"
    destination.write_bytes(b"destination-preimage\xff")
    bindings = WindowsBindingRegistry()
    bindings.register_root(
        root_id="project:source", name="Source", native_path=source_root,
    )
    bindings.register_root(
        root_id="project:destination", name="Destination", native_path=destination_root,
    )
    selection = bindings.select_file(
        root_id="project:source", document_ref="drafts/proposal.bin",
    )
    service = FileTransactionPreparationService(
        store=WorkStore(tmp_path / "work.sqlite3"),
        bindings=bindings,
        authority_validator=lambda **_: True,
    )
    return service, selection, destination


def _proposal(selection, operation):
    same_root = operation == "rename"
    return {
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": f"replace-{operation}-0001",
        "objective": f"Replace the destination by {operation}",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "source": selection.to_public_dict(),
        "operation": operation,
        "destination": {
            "root_id": "project:source" if same_root else "project:destination",
            "document_ref": (
                "drafts/existing.bin" if same_root else "archive/proposal.bin"
            ),
            "policy": "replace",
        },
        "edit": None,
        "timeout_ms": 10_000,
    }


@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        ("copy", (
            "validate_source", "copy_stage", "validate_destination",
            "checkpoint_destination", "park_destination", "publish_destination",
            "verify_postimage",
        )),
        ("move", (
            "validate_source", "checkpoint_source", "validate_destination",
            "checkpoint_destination", "park_destination", "rename_source",
            "verify_postimage",
        )),
        ("rename", (
            "validate_source", "checkpoint_source", "validate_destination",
            "checkpoint_destination", "park_destination", "rename_source",
            "verify_postimage",
        )),
    ],
)
def test_prepare_replace_measures_destination_and_retains_recoverable_plan(
    tmp_path, operation, expected,
):
    service, selection, destination = _fixture(tmp_path)
    if operation == "rename":
        destination = tmp_path / "source" / "drafts" / "existing.bin"
        destination.write_bytes(b"rename-destination-preimage")

    result = service.prepare(
        _proposal(selection, operation),
        authority_reference="authority:gateway-bearer",
    )

    request_destination = result["transaction"]["request"]["destination"]
    assert request_destination["policy"] == "replace"
    assert request_destination["precondition"]["kind"] == "present"
    assert request_destination["precondition"]["file"]["bytes"] == destination.stat().st_size
    assert [step["kind"] for step in result["steps"]] == list(expected)
    assert "destination_preimage" not in str(result["execution_grant"])
    assert "content_base64" not in str(result)


def test_prepare_cross_volume_move_replace_uses_parked_destination_saga(
    monkeypatch, tmp_path,
):
    service, selection, _ = _fixture(tmp_path)
    original = service.bindings.file_transaction_context

    def cross_volume(**kwargs):
        context = original(**kwargs)
        context["destination_root"] = replace(
            context["destination_root"], file_identity="fs:feedbeef:99",
        )
        return context

    monkeypatch.setattr(service.bindings, "file_transaction_context", cross_volume)
    result = service.prepare(
        _proposal(selection, "move"),
        authority_reference="authority:gateway-bearer",
    )
    assert [step["kind"] for step in result["steps"]] == [
        "validate_source", "checkpoint_source", "copy_stage",
        "validate_destination", "checkpoint_destination", "park_destination",
        "publish_destination", "remove_source", "verify_postimage",
    ]
    assert result["execution_grant"]["move_mode"] == "saga"


def test_prepare_replace_rejects_destination_larger_than_checkpoint_bound(tmp_path):
    service, selection, destination = _fixture(tmp_path)
    destination.write_bytes(b"d" * (1_048_576 + 1))
    with pytest.raises(Exception, match=r"destination.*1 MiB|1 MiB.*destination"):
        service.prepare(
            _proposal(selection, "copy"),
            authority_reference="authority:gateway-bearer",
        )


def test_prepare_replace_accepts_destination_at_exact_one_mib_bound(tmp_path):
    service, selection, destination = _fixture(tmp_path)
    destination.write_bytes(b"d" * 1_048_576)
    result = service.prepare(
        _proposal(selection, "copy"),
        authority_reference="authority:gateway-bearer",
    )
    assert (
        result["transaction"]["request"]["destination"]["precondition"]["file"]["bytes"]
        == 1_048_576
    )


def _durable_replace_fixture(tmp_path, operation, *, move_mode="atomic"):
    root = tmp_path / "durable-root"
    root.mkdir()
    store = WorkStore(tmp_path / "durable.sqlite3")
    parent = store.create_task(
        request_key=f"durable-replace-{operation}",
        objective=f"Plan recoverable {operation} replacement",
        root=str(root),
        project_id="project:fixture",
        conversation_id="conversation-0001",
        route_hint="local",
        capabilities=("read", "write"),
        expected_artifacts=(),
        checks=(),
    )
    request = parse_file_transaction_request({
        "schema_version": "herizon.files.transaction/v1",
        "transaction_id": f"transaction-durable-replace-{operation}",
        "task_id": parent["id"],
        "request_key": f"durable-replace-{operation}-0001",
        "capability_id": "files.transaction",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "authority": {
            "reference": "authority:gateway-bearer",
            "root_ids": ["project:fixture"],
            "effect": "write_files",
        },
        "operation": operation,
        "source": {
            "root_id": "project:fixture",
            "root_binding_digest": "1" * 64,
            "document_ref": "source.bin",
            "selection_id": f"selection:durable-replace-{operation}",
            "precondition": {
                "sha256": hashlib.sha256(b"source").hexdigest(),
                "bytes": 6,
                "mtime_ns": "1788804000000000000",
                "file_identity": "fs:1:20",
            },
        },
        "destination": {
            "root_id": "project:fixture",
            "root_binding_digest": "1" * 64,
            "document_ref": "destination.bin",
            "policy": "replace",
            "precondition": {
                "kind": "present",
                "file": {
                    "sha256": hashlib.sha256(b"destination").hexdigest(),
                    "bytes": 11,
                    "mtime_ns": "1788804000000000001",
                    "file_identity": "fs:1:30",
                },
            },
        },
        "edit": None,
        "timeout_ms": 10_000,
    })
    store.prepare_file_transaction(request)
    apply_kinds = {
        "copy": (
            "validate_source", "copy_stage", "validate_destination",
            "checkpoint_destination", "park_destination", "publish_destination",
            "verify_postimage",
        ),
        "move": (
            (
                "validate_source", "checkpoint_source", "copy_stage",
                "validate_destination", "checkpoint_destination",
                "park_destination", "publish_destination", "remove_source",
                "verify_postimage",
            ) if move_mode == "saga" else (
                "validate_source", "checkpoint_source", "validate_destination",
                "checkpoint_destination", "park_destination", "rename_source",
                "verify_postimage",
            )
        ),
        "rename": (
            "validate_source", "checkpoint_source", "validate_destination",
            "checkpoint_destination", "park_destination", "rename_source",
            "verify_postimage",
        ),
    }[operation]
    store.plan_file_transaction_steps(
        parent["id"], request.transaction_id, request.digest,
        tuple({"kind": kind, "intent": {"operation": operation}} for kind in apply_kinds),
    )
    return store, request


def _mark_applied(store, request):
    source = request.source.precondition.to_public_dict()
    receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "request_digest": request.digest,
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": request.operation,
        "source_postcondition": source if request.operation == "copy" else None,
        "destination_postcondition": {
            **source,
            "file_identity": (
                source["file_identity"]
                if request.operation in {"move", "rename"}
                else "fs:1:feed"
            ),
        },
        "verification": "PASS",
        "error_code": None,
    }
    encoded = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
    with store.connect() as db:
        db.execute(
            "UPDATE file_transactions SET state='applied',result_json=?,result_sha256=? "
            "WHERE transaction_id=?",
            (encoded, hashlib.sha256(encoded.encode()).hexdigest(), request.transaction_id),
        )
        db.execute(
            "UPDATE authorized_tasks SET phase='completed' WHERE goal_id=?",
            (request.task_id,),
        )


@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        ("copy", (
            "validate_owned_postimage", "park_owned_destination",
            "restore_destination", "remove_undo_quarantine", "verify_restored",
        )),
        ("move", (
            "validate_owned_postimage", "restore_source",
            "restore_destination", "verify_restored",
        )),
        ("rename", (
            "validate_owned_postimage", "restore_source",
            "restore_destination", "verify_restored",
        )),
    ],
)
def test_replace_undo_plans_preserve_both_exact_preimages(
    tmp_path, operation, expected,
):
    store, request = _durable_replace_fixture(tmp_path, operation)
    _mark_applied(store, request)
    undo_request = parse_file_undo_request({
        "schema_version": "herizon.files.undo/v1",
        "undo_id": f"undo:durable-replace-{operation}",
        "request_key": f"undo-durable-replace-{operation}-0001",
        "requester": request.requester.to_public_dict(),
        "authority": request.authority.to_public_dict(),
        "task_id": request.task_id,
        "transaction_id": request.transaction_id,
        "timeout_ms": 10_000,
    })
    store.prepare_file_undo(undo_request)
    steps = store.file_transaction_undo_steps(request.task_id, request.transaction_id)
    assert tuple(step["kind"] for step in steps) == expected


def test_cross_volume_move_replace_undo_has_exact_recoverable_saga(tmp_path):
    store, request = _durable_replace_fixture(
        tmp_path, "move", move_mode="saga"
    )
    _mark_applied(store, request)
    undo = parse_file_undo_request({
        "schema_version": "herizon.files.undo/v1",
        "undo_id": "undo:durable-replace-move-saga",
        "request_key": "undo-durable-replace-move-saga",
        "requester": request.requester.to_public_dict(),
        "authority": request.authority.to_public_dict(),
        "task_id": request.task_id,
        "transaction_id": request.transaction_id,
        "timeout_ms": 10_000,
    })
    store.prepare_file_undo(undo)
    assert tuple(step["kind"] for step in store.file_transaction_undo_steps(
        request.task_id, request.transaction_id
    )) == (
        "validate_owned_postimage", "stage_source_restore",
        "publish_source_restore", "park_owned_destination",
        "restore_destination", "remove_undo_quarantine", "verify_restored",
    )
