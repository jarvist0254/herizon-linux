from pathlib import Path

import pytest

from li.capabilities.action_service import ActionPreparationError, ActionPreparationService
from li.capabilities.windows_bindings import WindowsBindingRegistry
from li.work_store import WorkStore


def make_service(tmp_path, *, authority=True):
    root = tmp_path / "root"
    root.mkdir(parents=True)
    document = root / "proposal.txt"
    document.write_text("proposal", encoding="utf-8")
    executable = tmp_path / "Editor.exe"
    executable.write_bytes(b"editor")
    bindings = WindowsBindingRegistry(
        signature_verifier=lambda path: {
            "status": "valid", "signer": "Fixture", "source": "fixture"
        }
    )
    bindings.register_root(
        root_id="project:fixture", name="Fixture", native_path=root
    )
    bindings.register_application(
        app_id="windows.fixture-editor",
        name="Fixture Editor",
        executable_path=executable,
        supported_extensions=(".txt",),
        expected_process_names=("Editor.exe",),
        installed="OBSERVED",
        callable="OBSERVED",
        tested="NOT_CHECKED",
        provenance="fixture.explicit",
    )
    selection = bindings.select_file(
        root_id="project:fixture", document_ref="proposal.txt"
    )
    calls = []

    def authority_validator(**context):
        calls.append(context)
        return authority

    store = WorkStore(tmp_path / "work.sqlite3")
    service = ActionPreparationService(
        store=store,
        bindings=bindings,
        authority_validator=authority_validator,
    )
    return service, store, selection, document, executable, calls


def proposal(selection_id):
    return {
        "schema_version": "herizon.action-proposal/v1",
        "request_key": "open-proposal-0001",
        "objective": "Open the selected proposal in Fixture Editor",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "project_id": "project:fixture",
        "selection_id": selection_id,
        "app_id": "windows.fixture-editor",
        "timeout_ms": 5000,
    }


def test_prepare_issues_ids_persists_once_and_returns_private_grant(tmp_path):
    service, store, selection, document, executable, calls = make_service(tmp_path)

    result = service.prepare(
        proposal(selection.selection_id),
        authority_reference="authority:gateway-bearer",
    )
    replay = service.prepare(
        proposal(selection.selection_id),
        authority_reference="authority:gateway-bearer",
    )

    assert result["allowed"] is True
    assert result["admitted"] is True
    assert replay["allowed"] is True
    assert replay["admitted"] is False
    assert replay["task"]["id"] == result["task"]["id"]
    assert replay["action"]["action_id"] == result["action"]["action_id"]
    assert len(store.actions(result["task"]["id"])) == 1
    assert result["task"]["capabilities"] == ("read",)
    assert result["task"]["phase"] == "preparing"
    assert result["execution_grant"]["document_path"] == str(document.resolve())
    assert result["execution_grant"]["executable_path"] == str(executable.resolve())
    assert result["execution_grant"]["request"]["task_id"] == result["task"]["id"]
    assert len(calls) == 4
    assert all(call["reference"] == "authority:gateway-bearer" for call in calls)


def test_nonprepared_replay_returns_durable_history_without_touching_missing_file(tmp_path):
    service, store, selection, document, _, calls = make_service(tmp_path)
    payload = proposal(selection.selection_id)
    result = service.prepare(payload, authority_reference="authority:gateway-bearer")
    store.mark_action_executing(
        result["task"]["id"],
        result["action"]["action_id"],
        result["action"]["request_sha256"],
    )
    document.unlink()

    replay = service.prepare(payload, authority_reference="authority:gateway-bearer")

    assert replay["admitted"] is False
    assert replay["action"]["state"] == "executing"
    assert replay["execution_grant"] is None
    assert len(calls) == 3


def test_nonprepared_replay_rejects_request_key_reuse_with_changed_proposal(tmp_path):
    service, store, selection, _, _, _ = make_service(tmp_path)
    payload = proposal(selection.selection_id)
    result = service.prepare(payload, authority_reference="authority:gateway-bearer")
    store.mark_action_executing(
        result["task"]["id"],
        result["action"]["action_id"],
        result["action"]["request_sha256"],
    )
    changed = {**payload, "objective": "Different work under the same key"}

    with pytest.raises(ActionPreparationError, match="different work"):
        service.prepare(changed, authority_reference="authority:gateway-bearer")


def test_authority_or_preflight_failure_creates_no_task_or_action(tmp_path):
    denied, denied_store, selection, _, _, _ = make_service(tmp_path / "denied", authority=False)
    with pytest.raises(ActionPreparationError, match="authority"):
        denied.prepare(
            proposal(selection.selection_id),
            authority_reference="authority:gateway-bearer",
        )
    assert denied_store.list_tasks() == []

    service, store, selection, document, _, _ = make_service(tmp_path / "changed")
    document.write_text("changed", encoding="utf-8")
    with pytest.raises(ActionPreparationError, match="precondition"):
        service.prepare(
            proposal(selection.selection_id),
            authority_reference="authority:gateway-bearer",
        )
    assert store.list_tasks() == []


@pytest.mark.parametrize("field", ["task_id", "action_id", "authority_reference", "document_path", "executable"])
def test_proposal_cannot_supply_server_or_native_authority_fields(tmp_path, field):
    service, store, selection, _, _, _ = make_service(tmp_path)
    payload = proposal(selection.selection_id)
    payload[field] = "attacker-controlled"
    with pytest.raises(ActionPreparationError, match="fields"):
        service.prepare(payload, authority_reference="authority:gateway-bearer")
    assert store.list_tasks() == []


def test_requester_project_and_authority_are_revalidated_by_broker(tmp_path):
    service, store, selection, _, _, _ = make_service(tmp_path)
    payload = proposal(selection.selection_id)
    payload["project_id"] = "project:other"
    with pytest.raises(ActionPreparationError, match="selection|project"):
        service.prepare(payload, authority_reference="authority:gateway-bearer")
    assert store.list_tasks() == []
