import pytest
from dataclasses import replace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from types import SimpleNamespace

from li.capabilities.file_transaction_service import (
    FileTransactionPreparationError,
    FileTransactionPreparationService,
)
from li.capabilities.windows_bindings import WindowsBindingRegistry
from li.work_store import WorkStore
from server.work_api import work_router


def edit_proposal(selection, *, old="before", new="after"):
    return {
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": "edit-0001",
        "objective": "Edit the selected proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "source": selection.to_public_dict(),
        "operation": "edit",
        "destination": None,
        "edit": {"encoding": "utf-8", "old": old, "new": new},
        "timeout_ms": 10_000,
    }


def make_service(tmp_path, *, authority=True):
    source_root = tmp_path / "source"; source_root.mkdir(parents=True)
    destination_root = tmp_path / "destination"; destination_root.mkdir()
    (source_root / "drafts").mkdir()
    source = source_root / "drafts" / "proposal.txt"
    source.write_text("before", encoding="utf-8")
    registry = WindowsBindingRegistry()
    registry.register_root(root_id="project:source", name="Source", native_path=source_root)
    registry.register_root(root_id="project:destination", name="Destination", native_path=destination_root)
    selection = registry.select_file(
        root_id="project:source", document_ref="drafts/proposal.txt"
    )
    calls = []
    def validate(**context):
        calls.append(context)
        return authority
    store = WorkStore(tmp_path / "work.sqlite3")
    service = FileTransactionPreparationService(
        store=store, bindings=registry, authority_validator=validate
    )
    return service, store, selection, source, destination_root, calls


def proposal(selection_id, *, operation="copy"):
    destination_ref = {
        "copy": "proposal-copy.txt",
        "move": "proposal-moved.txt",
        "rename": "drafts/renamed.txt",
    }[operation]
    destination_root = (
        "project:destination" if operation in {"copy", "move"} else "project:source"
    )
    return {
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": "file-operation-0001",
        "objective": "Copy the selected proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "source": {
            "selection_id": selection_id,
            "root_id": "project:source",
            "root_binding_digest": "1" * 64,
            "document_ref": "drafts/proposal.txt",
            "precondition": {
                "sha256": "a" * 64,
                "bytes": 6,
                "mtime_ns": "1788773340000000000",
                "file_identity": "fs:1:2",
            },
        },
        "operation": operation,
        "destination": {
            "root_id": destination_root,
            "document_ref": destination_ref,
            "policy": "refuse",
        },
        "edit": None,
        "timeout_ms": 10_000,
    }


def test_prepare_edit_binds_full_text_five_steps_and_emits_exact_private_grant(tmp_path):
    service, _, selection, _, _, calls = make_service(tmp_path)
    result = service.prepare(
        edit_proposal(selection), authority_reference="authority:gateway-bearer"
    )

    assert result["admitted"] is True
    assert [step["kind"] for step in result["steps"]] == [
        "validate_source", "checkpoint_source", "stage_edit",
        "park_source", "publish_edit", "remove_edit_backup", "verify_postimage",
    ]
    assert result["transaction"]["request"]["edit"] == {
        "encoding": "utf-8", "old": "before", "new": "after",
    }
    assert result["transaction"]["request"]["destination"] is None
    grant = result["execution_grant"]
    assert grant["destination_path"] is None
    assert grant["destination_components"] == []
    assert [root["root_id"] for root in grant["roots"]] == ["project:source"]
    assert {call["project_id"] for call in calls} == {"project:source"}
    assert "storage_ref" not in str(result)
    assert "content_base64" not in str(result)


@pytest.mark.parametrize("old,new", [("", "after"), ("before", "")])
def test_prepare_edit_accepts_empty_old_or_new_when_snapshot_matches(tmp_path, old, new):
    service, _, selection, source, _, _ = make_service(tmp_path)
    source.write_text(old, encoding="utf-8")
    selection = service.bindings.select_file(
        root_id="project:source", document_ref="drafts/proposal.txt"
    )
    result = service.prepare(
        edit_proposal(selection, old=old, new=new),
        authority_reference="authority:gateway-bearer",
    )
    assert result["transaction"]["request"]["edit"] == {
        "encoding": "utf-8", "old": old, "new": new,
    }


@pytest.mark.parametrize("operation,step_kinds", [
    ("copy", ["validate_source", "copy_stage", "publish_destination", "verify_postimage"]),
    ("move", [
        "validate_source", "checkpoint_source", "rename_source", "verify_postimage",
    ]),
    ("rename", [
        "validate_source", "checkpoint_source", "rename_source", "verify_postimage",
    ]),
])
def test_prepare_builds_durable_transaction_plan_and_private_grant(
    tmp_path, operation, step_kinds
):
    service, store, selection, _, _, calls = make_service(tmp_path)
    value = proposal(selection.selection_id, operation=operation)
    value["source"] = selection.to_public_dict()
    result = service.prepare(
        value,
        authority_reference="authority:gateway-bearer",
    )
    request = result["transaction"]["request"]
    assert result["admitted"] is True
    assert result["transaction"]["state"] == "prepared"
    assert request["authority"]["root_ids"] == (
        ["project:source", "project:destination"]
        if operation in {"copy", "move"} else ["project:source"]
    )
    assert [step["kind"] for step in result["steps"]] == step_kinds
    grant = result["execution_grant"]
    assert grant["request_digest"] == result["transaction"]["request_sha256"]
    assert grant["source_path"].endswith("proposal.txt")
    assert [item["document_ref"] for item in grant["source_components"]] == [
        "drafts", "drafts/proposal.txt",
    ]
    assert grant["source_components"][-1]["kind"] == "file"
    assert grant["move_mode"] == ("atomic" if operation == "move" else None)
    assert [item["document_ref"] for item in grant["destination_components"]] == (
        [] if operation in {"copy", "move"} else ["drafts"]
    )
    assert "source_path" not in str(result["transaction"])
    assert {call["project_id"] for call in calls} == set(request["authority"]["root_ids"])
    assert store.get_task(result["task"]["id"])["capabilities"] == ("read", "write")


def test_prepare_cross_volume_move_uses_only_the_exact_saga(monkeypatch, tmp_path):
    service, _, selection, _, _, _ = make_service(tmp_path)
    original_context = service.bindings.file_transaction_context

    def cross_volume_context(**kwargs):
        context = original_context(**kwargs)
        context["destination_root"] = replace(
            context["destination_root"], file_identity="fs:feedbeef:99"
        )
        return context

    monkeypatch.setattr(
        service.bindings, "file_transaction_context", cross_volume_context
    )
    value = proposal(selection.selection_id, operation="move")
    value["source"] = selection.to_public_dict()
    result = service.prepare(
        value, authority_reference="authority:gateway-bearer"
    )

    assert [step["kind"] for step in result["steps"]] == [
        "validate_source", "checkpoint_source", "copy_stage",
        "publish_destination", "remove_source", "verify_postimage",
    ]
    assert result["execution_grant"]["move_mode"] == "saga"


def test_prepare_replay_is_exact_and_changed_payload_conflicts(tmp_path):
    service, _, selection, _, _, _ = make_service(tmp_path)
    value = proposal(selection.selection_id)
    value["source"] = selection.to_public_dict()
    first = service.prepare(value, authority_reference="authority:gateway-bearer")
    replay = service.prepare(value, authority_reference="authority:gateway-bearer")
    assert replay["admitted"] is False
    assert replay["transaction"] == first["transaction"]
    changed = proposal(selection.selection_id)
    changed["source"] = selection.to_public_dict()
    changed["destination"]["document_ref"] = "different.txt"
    with pytest.raises(FileTransactionPreparationError, match="different work"):
        service.prepare(changed, authority_reference="authority:gateway-bearer")


def test_prepared_transaction_can_be_remeasured_after_binding_registry_restart(tmp_path):
    service, store, selection, source, destination, _ = make_service(tmp_path)
    value = proposal(selection.selection_id)
    value["source"] = selection.to_public_dict()
    first = service.prepare(value, authority_reference="authority:gateway-bearer")

    restarted_bindings = WindowsBindingRegistry()
    restarted_bindings.register_root(
        root_id="project:source", name="Source", native_path=source.parent.parent
    )
    restarted_bindings.register_root(
        root_id="project:destination", name="Destination", native_path=destination
    )
    restarted = FileTransactionPreparationService(
        store=WorkStore(store.path),
        bindings=restarted_bindings,
        authority_validator=lambda **_: True,
    )

    replay = restarted.prepare(
        value, authority_reference="authority:gateway-bearer"
    )

    assert replay["admitted"] is False
    assert replay["transaction"] == first["transaction"]
    assert replay["execution_grant"]["request_digest"] == first["transaction"]["request_sha256"]
    assert replay["execution_grant"]["source_path"] == str(source.resolve())


def test_restart_paused_preparation_requires_fresh_binding_and_authority_revalidation(tmp_path):
    service, store, selection, source, destination, _ = make_service(tmp_path)
    value = proposal(selection.selection_id)
    value["source"] = selection.to_public_dict()
    first = service.prepare(value, authority_reference="authority:gateway-bearer")
    WorkStore(store.path).recover()
    assert store.get_task(first["task"]["id"])["phase"] == "paused"

    restarted_bindings = WindowsBindingRegistry()
    restarted_bindings.register_root(
        root_id="project:source", name="Source", native_path=source.parent.parent
    )
    restarted_bindings.register_root(
        root_id="project:destination", name="Destination", native_path=destination
    )
    authority_calls = []
    restarted = FileTransactionPreparationService(
        store=WorkStore(store.path),
        bindings=restarted_bindings,
        authority_validator=lambda **context: authority_calls.append(context) or True,
    )
    replay = restarted.prepare(
        value, authority_reference="authority:gateway-bearer"
    )

    assert replay["admitted"] is False
    assert replay["execution_grant"] is not None
    assert replay["task"]["phase"] == "preparing"
    assert replay["task"]["reconcile_required"] is False
    assert {call["project_id"] for call in authority_calls} == {
        "project:source", "project:destination",
    }
    assert store.file_transaction_events(
        first["task"]["id"], first["transaction"]["transaction_id"]
    )[-1]["kind"] == "reauthorized"


def test_terminal_replay_returns_ledger_without_touching_changed_filesystem(tmp_path):
    service, store, selection, source, destination, _ = make_service(tmp_path)
    value = proposal(selection.selection_id); value["source"] = selection.to_public_dict()
    first = service.prepare(value, authority_reference="authority:gateway-bearer")
    with store.connect() as db:
        db.execute(
            "UPDATE file_transactions SET state='applied' WHERE transaction_id=?",
            (first["transaction"]["transaction_id"],),
        )
        db.execute(
            "UPDATE authorized_tasks SET phase='completed' WHERE goal_id=?",
            (first["task"]["id"],),
        )
    source.unlink()
    (destination / "proposal-copy.txt").write_text("published", encoding="utf-8")
    replay = service.prepare(value, authority_reference="authority:gateway-bearer")
    assert replay["admitted"] is False
    assert replay["transaction"]["state"] == "applied"
    assert replay["execution_grant"] is None


def test_denied_authority_changed_source_and_destination_collision_create_no_effect(tmp_path):
    denied, denied_store, selection, _, destination, _ = make_service(
        tmp_path / "denied", authority=False
    )
    with pytest.raises(FileTransactionPreparationError, match="denied"):
        value = proposal(selection.selection_id); value["source"] = selection.to_public_dict()
        denied.prepare(value, authority_reference="authority:gateway-bearer")
    assert denied_store.list_tasks() == []

    changed, changed_store, selection, source, _, _ = make_service(tmp_path / "changed")
    source.write_text("external", encoding="utf-8")
    with pytest.raises(FileTransactionPreparationError, match="precondition"):
        value = proposal(selection.selection_id); value["source"] = selection.to_public_dict()
        changed.prepare(value, authority_reference="authority:gateway-bearer")
    assert changed_store.list_tasks() == []

    collided, collided_store, selection, _, destination, _ = make_service(tmp_path / "collision")
    (destination / "proposal-copy.txt").write_text("existing", encoding="utf-8")
    with pytest.raises(FileTransactionPreparationError, match="exists"):
        value = proposal(selection.selection_id); value["source"] = selection.to_public_dict()
        collided.prepare(value, authority_reference="authority:gateway-bearer")
    assert collided_store.list_tasks() == []


def test_prepare_refuses_source_larger_than_native_slice_limit(tmp_path):
    service, store, selection, _, _, _ = make_service(tmp_path)
    value = proposal(selection.selection_id)
    value["source"] = selection.to_public_dict()
    value["source"]["precondition"]["bytes"] = 1_048_577
    with pytest.raises(FileTransactionPreparationError, match="1 MiB"):
        service.prepare(value, authority_reference="authority:gateway-bearer")
    assert store.list_tasks() == []


def test_prepare_api_redacts_authority_reference_from_public_transaction(tmp_path):
    service, store, selection, _, _, _ = make_service(tmp_path)
    app = FastAPI()
    engine = SimpleNamespace(store=store)
    app.include_router(work_router(
        lambda: engine,
        file_transaction_service_provider=lambda: service,
    ))
    response = TestClient(app).post(
        "/v1/goals/file-transactions/prepare",
        json={**proposal(selection.selection_id), "source": selection.to_public_dict()},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["allowed"] is True
    assert "reference" not in body["transaction"]["request"]["authority"]
    assert "source_path" not in str(body["transaction"])
    assert body["execution_grant"]["source_path"].endswith("proposal.txt")

    task_id = body["task"]["id"]
    transaction_id = body["transaction"]["transaction_id"]
    digest = body["transaction"]["request_sha256"]
    executing = TestClient(app).post(
        f"/v1/goals/{task_id}/file-transactions/{transaction_id}/executing",
        json={"request_digest": digest},
    )
    assert executing.status_code == 200
    assert executing.json()["execution_claimed"] is True
    execution_session = executing.json()["execution_session"]
    ready = TestClient(app).post(
        f"/v1/goals/{task_id}/file-transactions/{transaction_id}/steps/0/ready",
        json={"request_digest": digest, "execution_session": execution_session},
    )
    assert ready.json()["state"] == "ready"
    step_token = ready.json()["step_token"]
    assert TestClient(app).post(
        f"/v1/goals/{task_id}/file-transactions/{transaction_id}/steps/0/permit",
        json={
            "request_digest": digest,
            "execution_session": execution_session,
            "step_token": step_token,
        },
    ).json()["state"] == "running"
    source = body["transaction"]["request"]["source"]["precondition"]
    receipt = {
        "schema_version": "herizon.files.step-receipt/v1",
        "transaction_id": transaction_id,
        "task_id": task_id,
        "request_digest": digest,
        "ordinal": 0,
        "step_kind": "validate_source",
        "verification": "CONFIRMED",
        "evidence": {"source": source},
    }
    completed = TestClient(app).post(
        f"/v1/goals/{task_id}/file-transactions/{transaction_id}/steps/0/receipt",
        json={
            "request_digest": digest,
            "execution_session": execution_session,
            "step_token": step_token,
            "receipt": receipt,
        },
    )
    assert completed.status_code == 200 and completed.json()["recorded"] is True
    forged = {**receipt, "evidence": {**receipt["evidence"], "native_path": "E:\\secret"}}
    refused = TestClient(app).post(
        f"/v1/goals/{task_id}/file-transactions/{transaction_id}/steps/0/receipt",
        json={
            "request_digest": digest,
            "execution_session": execution_session,
            "step_token": step_token,
            "receipt": forged,
        },
    )
    assert refused.status_code == 422
    reopened = TestClient(app).get(
        f"/v1/goals/{task_id}/file-transactions/{transaction_id}"
    )
    assert reopened.status_code == 200
    assert reopened.json()["steps"][0]["state"] == "applied"
    assert reopened.json()["checkpoints"] == []
