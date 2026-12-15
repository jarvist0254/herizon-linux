import hashlib
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from types import SimpleNamespace

from li.capabilities.file_transaction_service import FileTransactionPreparationService
from li.capabilities.file_undo_service import (
    FileUndoPreparationError,
    FileUndoPreparationService,
    parse_file_undo_proposal,
)
from li.capabilities.windows_bindings import WindowsBindingRegistry
from li.work_store import WorkStore
from server.work_api import work_router


def setup_applied_copy(tmp_path, *, undo_authority=True):
    source_root = tmp_path / "source"
    destination_root = tmp_path / "destination"
    source_root.mkdir(parents=True); destination_root.mkdir()
    (source_root / "drafts").mkdir()
    source = source_root / "drafts" / "proposal.txt"
    source.write_text("before", encoding="utf-8")
    bindings = WindowsBindingRegistry()
    bindings.register_root(
        root_id="project:source", name="Source", native_path=source_root
    )
    bindings.register_root(
        root_id="project:destination", name="Destination", native_path=destination_root
    )
    selection = bindings.select_file(
        root_id="project:source", document_ref="drafts/proposal.txt"
    )
    store = WorkStore(tmp_path / "work.sqlite3")
    apply_service = FileTransactionPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True
    )
    proposal = {
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": "copy-0001",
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
    }
    prepared = apply_service.prepare(
        proposal, authority_reference="authority:gateway-bearer"
    )
    request = prepared["transaction"]["request"]
    destination_post = {
        **request["source"]["precondition"],
        "file_identity": "fs:2:9",
        "mtime_ns": "1788773340000000001",
    }
    receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": request["transaction_id"],
        "task_id": request["task_id"],
        "request_digest": prepared["transaction"]["request_sha256"],
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": "copy",
        "source_postcondition": request["source"]["precondition"],
        "destination_postcondition": destination_post,
        "verification": "PASS",
        "error_code": None,
    }
    receipt_json = json.dumps(
        receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    with store.connect() as db:
        db.execute(
            """UPDATE file_transactions
               SET state='applied',result_json=?,result_sha256=?
               WHERE transaction_id=?""",
            (
                receipt_json,
                hashlib.sha256(receipt_json.encode("utf-8")).hexdigest(),
                request["transaction_id"],
            ),
        )
        db.execute(
            "UPDATE authorized_tasks SET phase='completed' WHERE goal_id=?",
            (request["task_id"],),
        )
    authority_calls = []
    undo_service = FileUndoPreparationService(
        store=store,
        bindings=bindings,
        authority_validator=(
            lambda **context: authority_calls.append(context) or undo_authority
        ),
    )
    return undo_service, store, prepared, receipt, authority_calls


def setup_applied_edit(tmp_path):
    source_root = tmp_path / "source"
    source_root.mkdir(parents=True)
    source = source_root / "proposal.txt"
    source.write_text("before", encoding="utf-8")
    bindings = WindowsBindingRegistry()
    bindings.register_root(root_id="project:source", name="Source", native_path=source_root)
    selection = bindings.select_file(root_id="project:source", document_ref="proposal.txt")
    store = WorkStore(tmp_path / "work.sqlite3")
    prepared = FileTransactionPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True,
    ).prepare({
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": "edit-0001",
        "objective": "Edit the selected proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "source": selection.to_public_dict(),
        "operation": "edit",
        "destination": None,
        "edit": {"encoding": "utf-8", "old": "before", "new": "after"},
        "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    request = prepared["transaction"]["request"]
    new_bytes = b"after"
    post = {
        "sha256": hashlib.sha256(new_bytes).hexdigest(), "bytes": len(new_bytes),
        "mtime_ns": "1788773340000000001", "file_identity": "fs:2:9",
    }
    receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": request["transaction_id"], "task_id": request["task_id"],
        "request_digest": prepared["transaction"]["request_sha256"],
        "capability_id": "files.transaction", "effect_state": "applied",
        "operation": "edit", "source_postcondition": post,
        "destination_postcondition": None, "verification": "PASS", "error_code": None,
    }
    receipt_json = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    with store.connect() as db:
        db.execute(
            "UPDATE file_transactions SET state='applied',result_json=?,result_sha256=? WHERE transaction_id=?",
            (receipt_json, hashlib.sha256(receipt_json.encode()).hexdigest(), request["transaction_id"]),
        )
        db.execute("UPDATE authorized_tasks SET phase='completed' WHERE goal_id=?", (request["task_id"],))
    service = FileUndoPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True,
    )
    return service, store, prepared


def undo_proposal(prepared):
    return {
        "schema_version": "herizon.file-undo-proposal/v1",
        "request_key": "undo-copy-0001",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "task_id": prepared["task"]["id"],
        "transaction_id": prepared["transaction"]["transaction_id"],
        "timeout_ms": 10_000,
    }


def test_undo_proposal_is_strict_and_trusted_ui_only():
    value = {
        "schema_version": "herizon.file-undo-proposal/v1",
        "request_key": "undo-copy-0001",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "task_id": "task-0001",
        "transaction_id": "transaction-0001",
        "timeout_ms": 10_000,
    }
    assert parse_file_undo_proposal(value).transaction_id == "transaction-0001"
    value["requester"] = {"kind": "main_model", "id": "desktop-main"}
    with pytest.raises(FileUndoPreparationError, match="trusted operator"):
        parse_file_undo_proposal(value)


def test_prepare_undo_revalidates_authority_and_returns_parent_bound_grant(tmp_path):
    service, store, prepared, receipt, calls = setup_applied_copy(tmp_path)
    result = service.prepare(
        undo_proposal(prepared), authority_reference="authority:gateway-bearer"
    )
    assert result["admitted"] is True
    assert result["transaction"]["state"] == "undo_prepared"
    assert [step["kind"] for step in result["steps"]] == [
        "validate_owned_postimage", "remove_destination", "verify_restored",
    ]
    grant = result["execution_grant"]
    assert grant["undo_digest"] == result["undo_digest"]
    assert grant["applied_receipt"] == receipt
    assert grant["source_parent_components"][0]["document_ref"] == "drafts"
    assert grant["destination_parent_components"] == []
    assert "source_path" not in str(result["transaction"])
    assert {call["project_id"] for call in calls} == {
        "project:source", "project:destination",
    }
    replay = service.prepare(
        undo_proposal(prepared), authority_reference="authority:gateway-bearer"
    )
    assert replay["admitted"] is False
    assert replay["undo_digest"] == result["undo_digest"]
    assert store.get_task(prepared["task"]["id"])["phase"] == "preparing"


def test_prepare_edit_undo_has_six_durable_steps_and_exact_private_grant(tmp_path):
    service, _, prepared = setup_applied_edit(tmp_path)
    value = undo_proposal(prepared)
    value["request_key"] = "undo-edit-0001"
    result = service.prepare(value, authority_reference="authority:gateway-bearer")
    assert [step["kind"] for step in result["steps"]] == [
        "validate_owned_postimage", "stage_checkpoint_restore",
        "park_edit_postimage", "publish_checkpoint_restore",
        "remove_undo_backup", "verify_restored",
    ]
    grant = result["execution_grant"]
    assert grant["destination_path"] is None
    assert grant["destination_parent_components"] == []
    assert [root["root_id"] for root in grant["roots"]] == ["project:source"]
    assert "storage_ref" not in str(result)
    assert "content_base64" not in str(result)


def test_denied_or_wrong_conversation_undo_creates_no_undo(tmp_path):
    denied, store, prepared, _, _ = setup_applied_copy(
        tmp_path / "denied", undo_authority=False
    )
    with pytest.raises(FileUndoPreparationError, match="denied"):
        denied.prepare(
            undo_proposal(prepared), authority_reference="authority:gateway-bearer"
        )
    assert store.get_file_transaction(
        prepared["task"]["id"], prepared["transaction"]["transaction_id"]
    )["undo_request"] is None

    wrong, store2, prepared2, _, _ = setup_applied_copy(tmp_path / "wrong")
    value = undo_proposal(prepared2)
    value["conversation_id"] = "conversation-other"
    with pytest.raises(FileUndoPreparationError, match="conversation"):
        wrong.prepare(value, authority_reference="authority:gateway-bearer")
    assert store2.get_file_transaction(
        prepared2["task"]["id"], prepared2["transaction"]["transaction_id"]
    )["undo_request"] is None


def test_undo_api_uses_private_single_winner_session_and_lists_ordered_steps(tmp_path):
    service, store, prepared, _, _ = setup_applied_copy(tmp_path)
    app = FastAPI()
    app.include_router(work_router(
        lambda: SimpleNamespace(store=store),
        file_undo_service_provider=lambda: service,
    ))
    client = TestClient(app)
    response = client.post(
        "/v1/goals/file-transactions/undo/prepare",
        json=undo_proposal(prepared),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["admitted"] is True
    assert "reference" not in body["transaction"]["undo_request"]["authority"]
    task_id = prepared["task"]["id"]
    transaction_id = prepared["transaction"]["transaction_id"]
    claim = client.post(
        f"/v1/goals/{task_id}/file-transactions/{transaction_id}/undo/executing",
        json={"undo_digest": body["undo_digest"]},
    )
    assert claim.status_code == 200
    assert claim.json()["execution_claimed"] is True
    assert isinstance(claim.json()["execution_session"], str)
    replay = client.post(
        f"/v1/goals/{task_id}/file-transactions/{transaction_id}/undo/executing",
        json={"undo_digest": body["undo_digest"]},
    )
    assert replay.status_code == 200
    assert replay.json()["execution_claimed"] is False
    assert "execution_session" not in replay.json()
    reopened = client.get(
        f"/v1/goals/{task_id}/file-transactions/{transaction_id}"
    )
    assert reopened.status_code == 200
    assert [step["kind"] for step in reopened.json()["undo_steps"]] == [
        "validate_owned_postimage", "remove_destination", "verify_restored",
    ]


def test_restart_paused_undo_requires_fresh_authority_before_new_grant(tmp_path):
    service, store, prepared, _, calls = setup_applied_copy(tmp_path)
    value = undo_proposal(prepared)
    first = service.prepare(value, authority_reference="authority:gateway-bearer")
    calls.clear()
    WorkStore(store.path).recover()
    assert store.get_task(prepared["task"]["id"])["phase"] == "paused"

    replay = service.prepare(value, authority_reference="authority:gateway-bearer")

    assert replay["admitted"] is False
    assert replay["execution_grant"] is not None
    assert replay["execution_grant"]["undo_digest"] == first["undo_digest"]
    assert replay["task"]["phase"] == "preparing"
    assert replay["task"]["reconcile_required"] is False
    assert {call["project_id"] for call in calls} == {
        "project:source", "project:destination",
    }
