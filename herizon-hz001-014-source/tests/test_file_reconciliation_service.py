from types import SimpleNamespace
from dataclasses import replace
import hashlib
import json
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from li.capabilities.file_reconciliation_service import (
    FileReconciliationError,
    FileReconciliationService,
)
from li.capabilities.file_transaction_service import FileTransactionPreparationService
from li.capabilities.file_undo_service import FileUndoPreparationService
from li.capabilities.file_transaction_contracts import (
    parse_file_transaction_request,
    parse_file_undo_request,
)
from li.capabilities.windows_bindings import WindowsBindingRegistry
import li.capabilities.windows_bindings as windows_bindings_module
from li.work_store import WorkStore
from server.work_api import work_router


def recovered_copy(tmp_path, *, outcome, direct_uncertain=False):
    source_root = tmp_path / "source"; source_root.mkdir(parents=True)
    destination_root = tmp_path / "destination"; destination_root.mkdir()
    source = source_root / "proposal.txt"
    source.write_text("before", encoding="utf-8")
    destination = destination_root / "proposal-copy.txt"
    bindings = WindowsBindingRegistry()
    bindings.register_root(
        root_id="project:source", name="Source", native_path=source_root
    )
    bindings.register_root(
        root_id="project:destination", name="Destination", native_path=destination_root
    )
    selection = bindings.select_file(
        root_id="project:source", document_ref="proposal.txt"
    )
    store = WorkStore(tmp_path / "work.sqlite3")
    prepare = FileTransactionPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    )
    prepared = prepare.prepare({
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": "reconcile-copy-0001",
        "objective": "Copy the selected proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "source": selection.to_public_dict(),
        "operation": "copy",
        "destination": {
            "root_id": "project:destination",
            "document_ref": "proposal-copy.txt",
            "policy": "refuse",
        },
        "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    task_id = prepared["task"]["id"]
    transaction_id = prepared["transaction"]["transaction_id"]
    execution = store.mark_file_transaction_executing(
        task_id, transaction_id, prepared["transaction"]["request_sha256"]
    )
    if outcome == "applied":
        destination.write_bytes(source.read_bytes())
    elif outcome == "inconclusive":
        destination.write_text("other actor", encoding="utf-8")
    if direct_uncertain:
        request = parse_file_transaction_request(prepared["transaction"]["request"])
        store.record_file_transaction_receipt(
            task_id, transaction_id, execution["execution_session"], {
                "schema_version": "herizon.files.receipt/v1",
                "transaction_id": transaction_id, "task_id": task_id,
                "request_digest": request.digest, "capability_id": "files.transaction",
                "effect_state": "uncertain", "operation": "copy",
                "source_postcondition": None, "destination_postcondition": None,
                "verification": "UNCERTAIN", "error_code": "NATIVE_RESPONSE_LOST",
            },
        )
    else:
        WorkStore(store.path).recover()
    calls = []
    service = FileReconciliationService(
        store=store,
        bindings=bindings,
        authority_validator=lambda **context: calls.append(context) or True,
    )
    proposal = {
        "schema_version": "herizon.file-transaction-reconciliation/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "task_id": task_id,
        "transaction_id": transaction_id,
    }
    return service, store, prepared, proposal, calls


@pytest.mark.parametrize(
    ("outcome", "settled", "state"),
    [("applied", True, "applied"), ("none", True, "failed"),
     ("inconclusive", False, "uncertain")],
)
def test_reconciliation_settles_only_disk_proved_copy_outcomes(
    tmp_path, outcome, settled, state
):
    service, _, _, proposal, calls = recovered_copy(tmp_path, outcome=outcome)
    result = service.reconcile(
        proposal, authority_reference="authority:gateway-bearer"
    )
    assert result["mode"] == "apply"
    assert result["settled"] is settled
    assert result["transaction"]["state"] == state
    assert {call["project_id"] for call in calls} == {
        "project:source", "project:destination",
    }


def test_direct_uncertain_apply_receipt_can_reconcile_without_restart(tmp_path):
    service, _, _, proposal, _ = recovered_copy(
        tmp_path, outcome="none", direct_uncertain=True
    )
    result = service.reconcile(
        proposal, authority_reference="authority:gateway-bearer"
    )
    assert result["mode"] == "apply"
    assert result["settled"] is True
    assert result["transaction"]["state"] == "failed"


@pytest.mark.parametrize(
    ("disk_state", "settled", "state"),
    [
        ("applied_with_exact_backup", True, "applied"),
        ("applied_with_tampered_backup", False, "uncertain"),
        ("applied_with_stage_residue", False, "uncertain"),
        ("no_effect", True, "failed"),
    ],
)
def test_replace_apply_reconciliation_requires_exact_clean_retained_backup(
    tmp_path, disk_state, settled, state
):
    source_root = tmp_path / "source"; source_root.mkdir()
    destination_root = tmp_path / "destination"; destination_root.mkdir()
    source = source_root / "proposal.bin"; source.write_bytes(b"new\x00bytes")
    destination = destination_root / "proposal.bin"
    destination.write_bytes(b"old\xffbytes")
    bindings = WindowsBindingRegistry()
    bindings.register_root(
        root_id="project:source", name="Source", native_path=source_root
    )
    bindings.register_root(
        root_id="project:destination", name="Destination",
        native_path=destination_root,
    )
    selection = bindings.select_file(
        root_id="project:source", document_ref="proposal.bin"
    )
    store = WorkStore(tmp_path / "work.sqlite3")
    prepared = FileTransactionPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    ).prepare({
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": f"reconcile-replace-{disk_state}",
        "objective": "Replace the destination with a copy",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "source": selection.to_public_dict(),
        "operation": "copy",
        "destination": {
            "root_id": "project:destination",
            "document_ref": "proposal.bin",
            "policy": "replace",
        },
        "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    request = parse_file_transaction_request(prepared["transaction"]["request"])
    store.mark_file_transaction_executing(
        request.task_id, request.transaction_id, request.digest
    )
    token = hashlib.sha256(request.transaction_id.encode("utf-8")).hexdigest()[:32]
    backup = destination_root / f".herizon-replace-backup-{token}.tmp"
    stage = destination_root / f".herizon-replace-stage-{token}.tmp"
    if disk_state != "no_effect":
        os.replace(destination, backup)
        destination.write_bytes(source.read_bytes())
    if disk_state == "applied_with_tampered_backup":
        backup.write_bytes(b"hostile")
    elif disk_state == "applied_with_stage_residue":
        stage.write_bytes(source.read_bytes())
    WorkStore(store.path).recover()

    result = FileReconciliationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    ).reconcile({
        "schema_version": "herizon.file-transaction-reconciliation/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "task_id": request.task_id,
        "transaction_id": request.transaction_id,
    }, authority_reference="authority:gateway-bearer")

    assert result["settled"] is settled
    assert result["transaction"]["state"] == state
    assert set(result["observation"]) == {
        "source", "destination", "staged", "backup", "quarantine",
    }
    assert ".herizon-" not in json.dumps(result["observation"])


def test_replace_undo_reconciliation_requires_exact_identity_and_clean_artifacts():
    source = {
        "sha256": hashlib.sha256(b"new").hexdigest(), "bytes": 3,
        "mtime_ns": "1788804000000000000", "file_identity": "fs:1:20",
    }
    destination_original = {
        "sha256": hashlib.sha256(b"old").hexdigest(), "bytes": 3,
        "mtime_ns": "1788804000000000001", "file_identity": "fs:1:30",
    }
    destination_applied = {
        **source, "mtime_ns": "1788804000000000002", "file_identity": "fs:1:40",
    }
    request = parse_file_transaction_request({
        "schema_version": "herizon.files.transaction/v1",
        "transaction_id": "transaction:replace-reconcile-undo",
        "task_id": "task:replace-reconcile-undo",
        "request_key": "replace-reconcile-undo",
        "capability_id": "files.transaction",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "authority": {
            "reference": "authority:gateway-bearer",
            "root_ids": ["project:fixture"], "effect": "write_files",
        },
        "operation": "copy",
        "source": {
            "root_id": "project:fixture", "root_binding_digest": "1" * 64,
            "document_ref": "source.bin", "selection_id": "selection:source",
            "precondition": source,
        },
        "destination": {
            "root_id": "project:fixture", "root_binding_digest": "1" * 64,
            "document_ref": "destination.bin", "policy": "replace",
            "precondition": {"kind": "present", "file": destination_original},
        },
        "edit": None, "timeout_ms": 10_000,
    })
    undo = parse_file_undo_request({
        "schema_version": "herizon.files.undo/v1",
        "undo_id": "undo:replace-reconcile-undo",
        "transaction_id": request.transaction_id, "task_id": request.task_id,
        "request_key": "undo-replace-reconcile-undo",
        "requester": request.requester.to_public_dict(),
        "authority": request.authority.to_public_dict(), "timeout_ms": 10_000,
    })
    applied = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": request.transaction_id, "task_id": request.task_id,
        "request_digest": request.digest, "capability_id": "files.transaction",
        "effect_state": "applied", "operation": "copy",
        "source_postcondition": source,
        "destination_postcondition": destination_applied,
        "verification": "PASS", "error_code": None,
    }
    transaction = {"undo_request": undo.to_public_dict(), "result": applied}
    clean = {
        "source": source, "destination": destination_original,
        "staged": None, "backup": None, "quarantine": None,
    }
    receipt = FileReconciliationService._receipt_for(
        mode="undo", transaction=transaction, request=request,
        observation=clean, validated_copy_source=source,
    )
    assert receipt["effect_state"] == "undone"
    for changed in (
        {**clean, "destination": {**destination_original, "file_identity": "fs:1:99"}},
        {**clean, "backup": destination_original},
        {**clean, "quarantine": destination_applied},
    ):
        assert FileReconciliationService._receipt_for(
            mode="undo", transaction=transaction, request=request,
            observation=changed, validated_copy_source=source,
        ) is None


def test_direct_uncertain_undo_receipt_can_reconcile_without_restart(tmp_path):
    source_root = tmp_path / "source"; source_root.mkdir()
    destination_root = tmp_path / "destination"; destination_root.mkdir()
    source = source_root / "proposal.txt"; source.write_text("before", encoding="utf-8")
    destination = destination_root / "copy.txt"
    bindings = WindowsBindingRegistry()
    bindings.register_root(root_id="project:source", name="Source", native_path=source_root)
    bindings.register_root(
        root_id="project:destination", name="Destination", native_path=destination_root
    )
    selection = bindings.select_file(root_id="project:source", document_ref="proposal.txt")
    store = WorkStore(tmp_path / "work.sqlite3")
    prepared = FileTransactionPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    ).prepare({
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": "direct-uncertain-copy-0001", "objective": "Copy proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "source": selection.to_public_dict(),
        "operation": "copy", "destination": {
            "root_id": "project:destination", "document_ref": "copy.txt",
            "policy": "refuse",
        }, "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    request = parse_file_transaction_request(prepared["transaction"]["request"])
    destination.write_bytes(source.read_bytes())
    observation = bindings.observe_file_transaction_state(request)
    applied_receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": request.transaction_id, "task_id": request.task_id,
        "request_digest": request.digest, "capability_id": "files.transaction",
        "effect_state": "applied", "operation": "copy",
        "source_postcondition": observation["source"],
        "destination_postcondition": observation["destination"],
        "verification": "PASS", "error_code": None,
    }
    receipt_json = json.dumps(applied_receipt, sort_keys=True, separators=(",", ":"))
    with store.connect() as db:
        db.execute(
            "UPDATE file_transactions SET state='applied',result_json=?,result_sha256=? "
            "WHERE transaction_id=?",
            (receipt_json, hashlib.sha256(receipt_json.encode()).hexdigest(), request.transaction_id),
        )
        db.execute(
            "UPDATE authorized_tasks SET phase='completed' WHERE goal_id=?",
            (request.task_id,),
        )
    undo_result = FileUndoPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    ).prepare({
        "schema_version": "herizon.file-undo-proposal/v1",
        "request_key": "direct-uncertain-undo-0001",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "task_id": request.task_id,
        "transaction_id": request.transaction_id, "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    assert undo_result["execution_grant"]["move_mode"] is None
    session = store.mark_file_undo_executing(
        request.task_id, request.transaction_id, undo_result["undo_digest"]
    )["execution_session"]
    ready = store.mark_file_undo_step_ready(
        request.task_id, request.transaction_id, 0,
        undo_result["undo_digest"], session,
    )
    store.permit_file_undo_step(
        request.task_id, request.transaction_id, 0,
        undo_result["undo_digest"], session, ready["step_token"],
    )
    store.complete_file_undo_step(
        request.task_id, request.transaction_id, 0,
        undo_result["undo_digest"], session, ready["step_token"], {
            "schema_version": "herizon.files.undo-step-receipt/v1",
            "undo_id": undo_result["undo"]["undo_id"],
            "transaction_id": request.transaction_id, "task_id": request.task_id,
            "undo_digest": undo_result["undo_digest"], "ordinal": 0,
            "step_kind": "validate_owned_postimage", "verification": "CONFIRMED",
            "evidence": observation,
        },
    )
    mutation = store.mark_file_undo_step_ready(
        request.task_id, request.transaction_id, 1,
        undo_result["undo_digest"], session,
    )
    store.permit_file_undo_step(
        request.task_id, request.transaction_id, 1,
        undo_result["undo_digest"], session, mutation["step_token"],
    )
    store.record_file_undo_receipt(
        request.task_id, request.transaction_id, session, {
            "schema_version": "herizon.files.undo-receipt/v1",
            "undo_id": undo_result["undo"]["undo_id"],
            "transaction_id": request.transaction_id, "task_id": request.task_id,
            "undo_digest": undo_result["undo_digest"], "effect_state": "uncertain",
            "source_postcondition": None, "destination_postcondition": None,
            "verification": "UNCERTAIN", "error_code": "NATIVE_RESPONSE_LOST",
        },
    )
    result = FileReconciliationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    ).reconcile({
        "schema_version": "herizon.file-transaction-reconciliation/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "task_id": request.task_id,
        "transaction_id": request.transaction_id,
    }, authority_reference="authority:gateway-bearer")
    assert result["mode"] == "undo"
    assert result["settled"] is True
    assert result["transaction"]["state"] == "failed"


def test_reconciliation_denial_or_wrong_conversation_preserves_uncertain(tmp_path):
    service, store, prepared, proposal, _ = recovered_copy(tmp_path, outcome="none")
    service._authority_validator = lambda **_: False
    with pytest.raises(FileReconciliationError, match="denied"):
        service.reconcile(proposal, authority_reference="authority:gateway-bearer")
    assert store.get_file_transaction(
        prepared["task"]["id"], prepared["transaction"]["transaction_id"]
    )["state"] == "uncertain"
    service._authority_validator = lambda **_: True
    with pytest.raises(FileReconciliationError, match="authorized task"):
        service.reconcile(
            {**proposal, "conversation_id": "conversation-other"},
            authority_reference="authority:gateway-bearer",
        )


def test_reconciliation_api_returns_semantic_observation_and_never_retries(tmp_path):
    service, store, _, proposal, _ = recovered_copy(tmp_path, outcome="applied")
    app = FastAPI()
    app.include_router(work_router(
        lambda: SimpleNamespace(store=store),
        file_reconciliation_service_provider=lambda: service,
    ))
    response = TestClient(app).post(
        "/v1/goals/file-transactions/reconcile", json=proposal
    )
    assert response.status_code == 200
    body = response.json()
    assert body["settled"] is True
    assert body["transaction"]["state"] == "applied"
    assert "path" not in str(body["observation"]).lower()


@pytest.mark.parametrize("preserve_identity,settled", [(True, True), (False, False)])
def test_atomic_move_reconciliation_requires_rename_identity(
    tmp_path, preserve_identity, settled
):
    source_root = tmp_path / "source"; source_root.mkdir()
    destination_root = tmp_path / "destination"; destination_root.mkdir()
    source = source_root / "proposal.txt"; source.write_text("move", encoding="utf-8")
    destination = destination_root / "moved.txt"
    bindings = WindowsBindingRegistry()
    bindings.register_root(root_id="project:source", name="Source", native_path=source_root)
    bindings.register_root(
        root_id="project:destination", name="Destination", native_path=destination_root
    )
    selection = bindings.select_file(root_id="project:source", document_ref="proposal.txt")
    store = WorkStore(tmp_path / "work.sqlite3")
    prepared = FileTransactionPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    ).prepare({
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": f"atomic-reconcile-{preserve_identity}",
        "objective": "Move proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "source": selection.to_public_dict(),
        "operation": "move", "destination": {
            "root_id": "project:destination", "document_ref": "moved.txt",
            "policy": "refuse",
        }, "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    request = parse_file_transaction_request(prepared["transaction"]["request"])
    assert store.file_transaction_move_mode(request.task_id, request.transaction_id) == "atomic"
    store.mark_file_transaction_executing(
        request.task_id, request.transaction_id, request.digest
    )
    if preserve_identity:
        source.rename(destination)
    else:
        destination.write_bytes(source.read_bytes()); source.unlink()
    WorkStore(store.path).recover()
    result = FileReconciliationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    ).reconcile({
        "schema_version": "herizon.file-transaction-reconciliation/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "task_id": request.task_id,
        "transaction_id": request.transaction_id,
    }, authority_reference="authority:gateway-bearer")
    assert result["settled"] is settled
    assert result["transaction"]["state"] == ("applied" if settled else "uncertain")


@pytest.mark.parametrize(
    ("outcome", "settled", "state"),
    [("prepublish", True, "failed"), ("published", False, "uncertain"),
     ("completed", True, "undone")],
)
def test_recovered_move_undo_distinguishes_all_valid_saga_states(
    monkeypatch, tmp_path, outcome, settled, state
):
    source_root = tmp_path / "source"; source_root.mkdir()
    destination_root = tmp_path / "destination"; destination_root.mkdir()
    source = source_root / "proposal.txt"
    destination = destination_root / "moved.txt"
    source.write_text("move bytes", encoding="utf-8")
    bindings = WindowsBindingRegistry()
    bindings.register_root(root_id="project:source", name="Source", native_path=source_root)
    bindings.register_root(root_id="project:destination", name="Destination", native_path=destination_root)
    original_context = bindings.file_transaction_context
    def cross_volume_context(**kwargs):
        context = original_context(**kwargs)
        context["destination_root"] = replace(
            context["destination_root"], file_identity="fs:feedbeef:99"
        )
        return context
    monkeypatch.setattr(bindings, "file_transaction_context", cross_volume_context)
    monkeypatch.setattr(
        windows_bindings_module, "_root_move_mode", lambda *_: "saga"
    )
    selection = bindings.select_file(root_id="project:source", document_ref="proposal.txt")
    store = WorkStore(tmp_path / "work.sqlite3")
    prepared = FileTransactionPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    ).prepare({
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": "reconcile-move-0001",
        "objective": "Move the selected proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "source": selection.to_public_dict(),
        "operation": "move",
        "destination": {
            "root_id": "project:destination", "document_ref": "moved.txt",
            "policy": "refuse",
        },
        "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    request = parse_file_transaction_request(prepared["transaction"]["request"])
    destination.write_bytes(source.read_bytes()); source.unlink()
    applied_observation = bindings.observe_file_transaction_state(request)
    applied_receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "request_digest": request.digest,
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": "move",
        "source_postcondition": None,
        "destination_postcondition": applied_observation["destination"],
        "verification": "PASS", "error_code": None,
    }
    receipt_json = json.dumps(
        applied_receipt, sort_keys=True, separators=(",", ":")
    )
    with store.connect() as db:
        db.execute(
            "UPDATE file_transactions SET state='applied',result_json=?,result_sha256=? "
            "WHERE transaction_id=?",
            (receipt_json, hashlib.sha256(receipt_json.encode()).hexdigest(),
             request.transaction_id),
        )
        db.execute("UPDATE authorized_tasks SET phase='completed' WHERE goal_id=?", (request.task_id,))
    undo_result = FileUndoPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    ).prepare({
        "schema_version": "herizon.file-undo-proposal/v1",
        "request_key": "undo-reconcile-move-0001",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "task_id": request.task_id,
        "transaction_id": request.transaction_id,
        "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    execution_session = store.mark_file_undo_executing(
        request.task_id, request.transaction_id, undo_result["undo_digest"]
    )["execution_session"]
    if outcome in {"published", "completed"}:
        source.write_bytes(destination.read_bytes())
        restored = bindings.observe_file_transaction_state(request)["source"]
        staged = {**restored, "file_identity": "fs:1:40"}
        step_evidence = (
            {"source": None, "destination": applied_observation["destination"]},
            {"source": None, "destination": applied_observation["destination"], "staged": staged},
            {"source": restored, "destination": applied_observation["destination"]},
        )
        for ordinal, evidence in enumerate(step_evidence):
            ready = store.mark_file_undo_step_ready(
                request.task_id, request.transaction_id, ordinal,
                undo_result["undo_digest"], execution_session,
            )
            store.permit_file_undo_step(
                request.task_id, request.transaction_id, ordinal,
                undo_result["undo_digest"], execution_session, ready["step_token"],
            )
            kind = undo_result["steps"][ordinal]["kind"]
            store.complete_file_undo_step(
                request.task_id, request.transaction_id, ordinal,
                undo_result["undo_digest"], execution_session, ready["step_token"], {
                    "schema_version": "herizon.files.undo-step-receipt/v1",
                    "undo_id": undo_result["undo"]["undo_id"],
                    "transaction_id": request.transaction_id,
                    "task_id": request.task_id,
                    "undo_digest": undo_result["undo_digest"],
                    "ordinal": ordinal,
                    "step_kind": kind,
                    "verification": "CONFIRMED",
                    "evidence": evidence,
                },
            )
    if outcome == "completed":
        destination.unlink()
        ordinal = 3
        ready = store.mark_file_undo_step_ready(
            request.task_id, request.transaction_id, ordinal,
            undo_result["undo_digest"], execution_session,
        )
        store.permit_file_undo_step(
            request.task_id, request.transaction_id, ordinal,
            undo_result["undo_digest"], execution_session, ready["step_token"],
        )
        store.complete_file_undo_step(
            request.task_id, request.transaction_id, ordinal,
            undo_result["undo_digest"], execution_session, ready["step_token"], {
                "schema_version": "herizon.files.undo-step-receipt/v1",
                "undo_id": undo_result["undo"]["undo_id"],
                "transaction_id": request.transaction_id,
                "task_id": request.task_id,
                "undo_digest": undo_result["undo_digest"],
                "ordinal": ordinal,
                "step_kind": "remove_owned_destination",
                "verification": "CONFIRMED",
                "evidence": {"source": restored, "destination": None},
            },
        )
    WorkStore(store.path).recover()
    service = FileReconciliationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    )
    result = service.reconcile({
        "schema_version": "herizon.file-transaction-reconciliation/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "task_id": request.task_id,
        "transaction_id": request.transaction_id,
    }, authority_reference="authority:gateway-bearer")
    assert result["settled"] is settled
    assert result["transaction"]["state"] == state
    if outcome == "published":
        assert result["observation"]["source"] is not None
        assert result["observation"]["destination"] == applied_observation["destination"]


@pytest.mark.parametrize(
    ("disk_state", "durable_publish", "settled", "transaction_state"),
    [
        ("old_clean", False, True, "failed"),
        ("old_with_stage", False, False, "uncertain"),
        ("parked", False, False, "uncertain"),
        ("new_with_backup", True, False, "uncertain"),
        ("new_clean", False, False, "uncertain"),
        ("new_clean", True, True, "applied"),
    ],
)
def test_recovered_edit_apply_requires_clean_artifacts_and_durable_publish(
    tmp_path, disk_state, durable_publish, settled, transaction_state
):
    root = tmp_path / "root"; root.mkdir()
    source = root / "proposal.txt"; source.write_text("before", encoding="utf-8")
    bindings = WindowsBindingRegistry()
    bindings.register_root(root_id="project:source", name="Source", native_path=root)
    selection = bindings.select_file(root_id="project:source", document_ref="proposal.txt")
    store = WorkStore(tmp_path / "work.sqlite3")
    prepared = FileTransactionPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True,
    ).prepare({
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": f"reconcile-edit-{disk_state}-{durable_publish}",
        "objective": "Edit proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "source": selection.to_public_dict(),
        "operation": "edit", "destination": None,
        "edit": {"encoding": "utf-8", "old": "before", "new": "after"},
        "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    request = parse_file_transaction_request(prepared["transaction"]["request"])
    session = store.mark_file_transaction_executing(
        request.task_id, request.transaction_id, request.digest
    )["execution_session"]
    if durable_publish:
        source.write_text("after", encoding="utf-8")
        new_fact = bindings.observe_file_transaction_state(request)["source"]
        original = request.source.precondition.to_public_dict()
        cases = (
            ("validate_source", {"source": original}),
            ("checkpoint_source", {"source": original}),
            ("stage_edit", {"source": original, "staged": new_fact, "backup": None}),
            ("park_source", {"source": None, "staged": new_fact, "backup": original}),
            ("publish_edit", {"source": new_fact, "staged": None, "backup": original}),
        )
        for ordinal, (kind, evidence) in enumerate(cases):
            ready = store.mark_file_transaction_step_ready(
                request.task_id, request.transaction_id, ordinal,
                request.digest, session,
            )
            store.permit_file_transaction_step(
                request.task_id, request.transaction_id, ordinal,
                request.digest, session, ready["step_token"],
            )
            store.complete_file_transaction_step(
                request.task_id, request.transaction_id, ordinal,
                request.digest, session, ready["step_token"], {
                    "schema_version": "herizon.files.step-receipt/v1",
                    "transaction_id": request.transaction_id,
                    "task_id": request.task_id, "request_digest": request.digest,
                    "ordinal": ordinal, "step_kind": kind,
                    "verification": "CONFIRMED", "evidence": evidence,
                },
            )
    token = hashlib.sha256(request.transaction_id.encode("utf-8")).hexdigest()[:32]
    stage = root / f".herizon-edit-stage-{token}.tmp"
    backup = root / f".herizon-edit-backup-{token}.tmp"
    if disk_state == "old_with_stage":
        stage.write_text("after", encoding="utf-8")
    elif disk_state == "parked":
        source.unlink()
        stage.write_text("after", encoding="utf-8")
        backup.write_text("before", encoding="utf-8")
    elif disk_state == "new_with_backup":
        backup.write_text("before", encoding="utf-8")
    elif disk_state == "new_clean" and not durable_publish:
        source.write_text("after", encoding="utf-8")
    WorkStore(store.path).recover()
    result = FileReconciliationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True,
    ).reconcile({
        "schema_version": "herizon.file-transaction-reconciliation/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "task_id": request.task_id,
        "transaction_id": request.transaction_id,
    }, authority_reference="authority:gateway-bearer")
    assert result["settled"] is settled
    assert result["transaction"]["state"] == transaction_state
    assert "herizon-edit" not in json.dumps(result["observation"])


@pytest.mark.parametrize(
    ("disk_state", "durable_restore", "settled", "transaction_state"),
    [
        ("new_clean", False, True, "failed"),
        ("new_with_stage", False, False, "uncertain"),
        ("parked", False, False, "uncertain"),
        ("old_with_backup", True, False, "uncertain"),
        ("old_clean", False, False, "uncertain"),
        ("old_clean", True, True, "undone"),
    ],
)
def test_recovered_edit_undo_requires_clean_artifacts_and_durable_publish(
    tmp_path, disk_state, durable_restore, settled, transaction_state
):
    root = tmp_path / "root"; root.mkdir()
    source = root / "proposal.txt"; source.write_text("before", encoding="utf-8")
    bindings = WindowsBindingRegistry()
    bindings.register_root(root_id="project:source", name="Source", native_path=root)
    selection = bindings.select_file(root_id="project:source", document_ref="proposal.txt")
    store = WorkStore(tmp_path / "work.sqlite3")
    prepared = FileTransactionPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True,
    ).prepare({
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": "reconcile-edit-0001", "objective": "Edit proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "source": selection.to_public_dict(),
        "operation": "edit", "destination": None,
        "edit": {"encoding": "utf-8", "old": "before", "new": "after"},
        "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    request = parse_file_transaction_request(prepared["transaction"]["request"])
    source.write_text("after", encoding="utf-8")
    applied_fact = bindings.observe_file_transaction_state(request)["source"]
    applied_receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": request.transaction_id, "task_id": request.task_id,
        "request_digest": request.digest, "capability_id": "files.transaction",
        "effect_state": "applied", "operation": "edit",
        "source_postcondition": applied_fact, "destination_postcondition": None,
        "verification": "PASS", "error_code": None,
    }
    receipt_json = json.dumps(applied_receipt, sort_keys=True, separators=(",", ":"))
    with store.connect() as db:
        db.execute(
            "UPDATE file_transactions SET state='applied',result_json=?,result_sha256=? WHERE transaction_id=?",
            (receipt_json, hashlib.sha256(receipt_json.encode()).hexdigest(), request.transaction_id),
        )
        db.execute("UPDATE authorized_tasks SET phase='completed' WHERE goal_id=?", (request.task_id,))
    undo_result = FileUndoPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True,
    ).prepare({
        "schema_version": "herizon.file-undo-proposal/v1",
        "request_key": "undo-reconcile-edit-0001",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "task_id": request.task_id,
        "transaction_id": request.transaction_id, "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    session = store.mark_file_undo_executing(
        request.task_id, request.transaction_id, undo_result["undo_digest"]
    )["execution_session"]
    if durable_restore:
        source.write_text("before", encoding="utf-8")
        restored = bindings.observe_file_transaction_state(request)["source"]
        cases = (
            ("validate_owned_postimage", {
                "source": applied_fact, "staged": None, "backup": None,
            }),
            ("stage_checkpoint_restore", {
                "source": applied_fact, "staged": restored, "backup": None,
            }),
            ("park_edit_postimage", {
                "source": None, "staged": restored, "backup": applied_fact,
            }),
            ("publish_checkpoint_restore", {
                "source": restored, "staged": None, "backup": applied_fact,
            }),
            ("remove_undo_backup", {
                "source": restored, "staged": None, "backup": None,
            }),
            ("verify_restored", {
                "source": restored, "staged": None, "backup": None,
            }),
        )
        for ordinal, (kind, evidence) in enumerate(cases):
            ready = store.mark_file_undo_step_ready(
                request.task_id, request.transaction_id, ordinal,
                undo_result["undo_digest"], session,
            )
            store.permit_file_undo_step(
                request.task_id, request.transaction_id, ordinal,
                undo_result["undo_digest"], session, ready["step_token"],
            )
            store.complete_file_undo_step(
                request.task_id, request.transaction_id, ordinal,
                undo_result["undo_digest"], session, ready["step_token"], {
                    "schema_version": "herizon.files.undo-step-receipt/v1",
                    "undo_id": undo_result["undo"]["undo_id"],
                    "transaction_id": request.transaction_id, "task_id": request.task_id,
                    "undo_digest": undo_result["undo_digest"], "ordinal": ordinal,
                    "step_kind": kind, "verification": "CONFIRMED",
                    "evidence": evidence,
                },
            )
    token = hashlib.sha256(
        undo_result["undo"]["undo_id"].encode("utf-8")
    ).hexdigest()[:32]
    stage = root / f".herizon-undo-stage-{token}.tmp"
    backup = root / f".herizon-undo-backup-{token}.tmp"
    if disk_state == "new_with_stage":
        stage.write_text("before", encoding="utf-8")
    elif disk_state == "parked":
        source.unlink()
        stage.write_text("before", encoding="utf-8")
        backup.write_text("after", encoding="utf-8")
    elif disk_state == "old_clean" and not durable_restore:
        source.write_text("before", encoding="utf-8")
    elif disk_state == "old_with_backup":
        backup.write_text("after", encoding="utf-8")
    WorkStore(store.path).recover()
    result = FileReconciliationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True,
    ).reconcile({
        "schema_version": "herizon.file-transaction-reconciliation/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "task_id": request.task_id,
        "transaction_id": request.transaction_id,
    }, authority_reference="authority:gateway-bearer")
    assert result["settled"] is settled
    assert result["transaction"]["state"] == transaction_state
    assert "herizon-undo" not in json.dumps(result["observation"])
