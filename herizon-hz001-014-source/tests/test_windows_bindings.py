import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from li.capabilities.action_contracts import parse_action_request
from li.capabilities.file_transaction_contracts import parse_file_transaction_request
from li.capabilities.windows_bindings import (
    BindingError,
    WindowsBindingRegistry,
)


FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "herizon_actions"
    / "v1"
    / "valid-files-open.json"
)


def valid_signature(path: Path):
    return {"status": "valid", "signer": "Fixture Publisher", "source": "fixture"}


def make_registry(tmp_path):
    root = tmp_path / "selected-root"
    root.mkdir()
    document = root / "approved" / "proposal.txt"
    document.parent.mkdir()
    document.write_text("selected proposal", encoding="utf-8")
    executable = tmp_path / "FixtureEditor.exe"
    executable.write_bytes(b"fixture executable")
    registry = WindowsBindingRegistry(signature_verifier=valid_signature)
    root_binding = registry.register_root(
        root_id="project:fixture", name="Fixture project", native_path=root
    )
    app_binding = registry.register_application(
        app_id="windows.fixture-editor",
        name="Fixture Editor",
        executable_path=executable,
        supported_extensions=(".txt",),
        expected_process_names=("FixtureEditor.exe",),
        installed="OBSERVED",
        callable="OBSERVED",
        tested="NOT_CHECKED",
        provenance="fixture.explicit",
    )
    selection = registry.select_file(
        root_id=root_binding.root_id, document_ref="approved/proposal.txt"
    )
    return registry, root_binding, app_binding, selection, document, executable


def action_for(root_binding, app_binding, selection):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    payload["target"] = {
        "root_id": root_binding.root_id,
        "root_binding_digest": root_binding.binding_digest,
        "document_ref": selection.document_ref,
        "selection_id": selection.selection_id,
        "app_id": app_binding.app_id,
        "app_binding_digest": app_binding.binding_digest,
        "executable_sha256": app_binding.executable_sha256,
    }
    payload["precondition"] = selection.precondition
    return parse_action_request(payload)


def test_explicit_bindings_have_stable_semantic_ids_and_separate_states(tmp_path):
    registry, root, app, selection, _, _ = make_registry(tmp_path)

    public = registry.public_inventory()
    assert public == {
        "roots": [root.to_public_dict()],
        "applications": [app.to_public_dict()],
        "coverage": "explicit_bindings_only",
    }
    assert app.to_public_dict()["installed"] == "OBSERVED"
    assert app.to_public_dict()["connected"] == "OBSERVED"
    assert app.to_public_dict()["callable"] == "OBSERVED"
    assert app.to_public_dict()["tested"] == "NOT_CHECKED"
    assert app.app_id == "windows.fixture-editor"
    assert selection.to_public_dict()["document_ref"] == "approved/proposal.txt"
    assert str(tmp_path) not in json.dumps(public)


def test_action_binding_authorizes_and_returns_private_execution_grant(tmp_path):
    registry, root, app, selection, document, executable = make_registry(tmp_path)
    action = action_for(root, app, selection)

    registry.authorize_action(action)
    grant = registry.execution_grant(action)

    assert grant["schema_version"] == "herizon.execution-grant/v1"
    assert grant["request_digest"] == action.digest
    assert grant["root_path"] == str(root.native_path)
    assert grant["document_path"] == str(document.resolve())
    assert grant["executable_path"] == str(executable.resolve())
    assert grant["executable_sha256"] == action.target.executable_sha256
    assert "document_path" not in json.dumps(selection.to_public_dict())


def test_move_binding_issues_a_same_volume_atomic_component_grant(tmp_path):
    registry, source_root, _, selection, document, _ = make_registry(tmp_path)
    destination_path = tmp_path / "move-destination"
    destination_path.mkdir()
    destination_root = registry.register_root(
        root_id="project:move-destination",
        name="Move destination",
        native_path=destination_path,
    )
    context = registry.file_transaction_context(
        source_selection_id=selection.selection_id,
        destination_root_id=destination_root.root_id,
        destination_document_ref="moved.txt",
    )
    request = registry.build_file_transaction(
        task_id="task-move-0001",
        transaction_id="transaction:move-0001",
        request_key="move-0001",
        requester_kind="operator_ui",
        requester_id="desktop-main",
        authority_reference="authority:gateway-bearer",
        operation="move",
        context=context,
        timeout_ms=10_000,
    )
    grant = registry.file_transaction_execution_grant(
        request, context, issued_at=datetime.now(timezone.utc)
    )

    assert request.operation == "move"
    assert request.authority.root_ids == (source_root.root_id, destination_root.root_id)
    assert [root["root_id"] for root in grant["roots"]] == [
        source_root.root_id, destination_root.root_id,
    ]
    assert grant["source_path"] == str(document.resolve())
    assert grant["destination_path"] == str(destination_path / "moved.txt")
    assert grant["source_components"][-1]["file_identity"] == selection.file_identity
    assert grant["destination_components"] == []
    assert grant["move_mode"] == "atomic"


def test_replace_observation_binds_deterministic_stage_backup_and_quarantine(tmp_path):
    registry, root, _, selection, document, _ = make_registry(tmp_path)
    destination = root.native_path / "approved" / "existing.txt"
    destination.write_text("old destination", encoding="utf-8")
    context = registry.file_transaction_context(
        source_selection_id=selection.selection_id,
        destination_root_id=root.root_id,
        destination_document_ref="approved/existing.txt",
        destination_policy="replace",
    )
    request = registry.build_file_transaction(
        task_id="task-replace-0001",
        transaction_id="transaction:replace-0001",
        request_key="replace-0001",
        requester_kind="operator_ui",
        requester_id="desktop-main",
        authority_reference="authority:gateway-bearer",
        operation="copy",
        context=context,
        timeout_ms=10_000,
    )
    assert request.destination.precondition.kind == "present"
    assert request.destination.precondition.file.to_public_dict() == (
        context["destination_precondition"]["file"]
    )
    transaction_token = hashlib.sha256(
        request.transaction_id.encode("utf-8")
    ).hexdigest()[:32]
    backup = destination.parent / f".herizon-replace-backup-{transaction_token}.tmp"
    os.replace(destination, backup)
    destination.write_bytes(document.read_bytes())
    undo_id = "undo:replace-0001"
    undo_token = hashlib.sha256(undo_id.encode("utf-8")).hexdigest()[:32]
    quarantine = destination.parent / f".herizon-replace-undo-{undo_token}.tmp"
    quarantine.write_text("quarantined postimage", encoding="utf-8")

    observed = registry.observe_file_replace_artifacts(request, undo_id=undo_id)

    assert observed["source"] == request.source.precondition.to_public_dict()
    assert observed["destination"]["sha256"] == hashlib.sha256(
        document.read_bytes()
    ).hexdigest()
    assert observed["backup"] == request.destination.precondition.file.to_public_dict()
    assert observed["quarantine"]["sha256"] == hashlib.sha256(
        b"quarantined postimage"
    ).hexdigest()
    assert observed["staged"] is None


@pytest.mark.parametrize(
    ("section", "field", "replacement", "match"),
    [
        ("target", "root_binding_digest", "9" * 64, "root binding"),
        ("target", "selection_id", "selection:wrong", "selection"),
        ("target", "app_binding_digest", "8" * 64, "application binding"),
        ("target", "executable_sha256", "7" * 64, "executable"),
        ("precondition", "file_identity", "fs:0:0", "file identity"),
        ("precondition", "sha256", "6" * 64, "digest"),
    ],
)
def test_binding_or_precondition_substitution_fails_closed(
    tmp_path, section, field, replacement, match
):
    registry, root, app, selection, _, _ = make_registry(tmp_path)
    payload = action_for(root, app, selection).to_public_dict()
    payload[section][field] = replacement
    with pytest.raises(BindingError, match=match):
        registry.authorize_action(parse_action_request(payload))


def test_file_or_executable_replacement_invalidates_prepared_action(tmp_path):
    registry, root, app, selection, document, executable = make_registry(tmp_path)
    action = action_for(root, app, selection)

    document.write_text("changed proposal", encoding="utf-8")
    with pytest.raises(BindingError, match="precondition"):
        registry.authorize_action(action)

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh_registry, fresh_root_binding, fresh_app, fresh_selection, _, fresh_executable = make_registry(fresh_root)
    fresh_action = action_for(fresh_root_binding, fresh_app, fresh_selection)
    fresh_executable.write_bytes(b"replacement executable")
    with pytest.raises(BindingError, match="executable"):
        fresh_registry.authorize_action(fresh_action)


def test_unsupported_extension_and_outside_or_noncanonical_paths_are_denied(tmp_path):
    registry, _, _, _, _, _ = make_registry(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")

    with pytest.raises(BindingError, match="registered root"):
        registry.select_file(root_id="project:missing", document_ref="outside.txt")
    with pytest.raises(BindingError, match="[Dd]ocument reference"):
        registry.select_file(root_id="project:fixture", document_ref="../outside.txt")

    pdf = tmp_path / "selected-root" / "approved" / "proposal.pdf"
    pdf.write_bytes(b"%PDF fixture")
    selection = registry.select_file(
        root_id="project:fixture", document_ref="approved/proposal.pdf"
    )
    with pytest.raises(BindingError, match="extension"):
        registry.build_action(
            task_id="task-0001",
            action_id="action-pdf",
            request_key="open-pdf",
            requester_kind="operator_ui",
            requester_id="desktop-main",
            authority_reference="authority:session-0001",
            selection_id=selection.selection_id,
            app_id="windows.fixture-editor",
            timeout_ms=5000,
        )


def test_untrusted_or_non_executable_launcher_never_becomes_connected(tmp_path):
    registry = WindowsBindingRegistry(
        signature_verifier=lambda path: {
            "status": "invalid", "signer": "Unknown", "source": "fixture"
        }
    )
    command = tmp_path / "editor.cmd"
    command.write_text("@echo unsafe", encoding="utf-8")
    with pytest.raises(BindingError, match="\\.exe"):
        registry.register_application(
            app_id="windows.bad", name="Bad", executable_path=command,
            supported_extensions=(".txt",), expected_process_names=("editor.cmd",),
            installed="OBSERVED", callable="NOT_CHECKED", tested="NOT_CHECKED",
            provenance="fixture",
        )

    executable = tmp_path / "editor.exe"
    executable.write_bytes(b"unsigned")
    with pytest.raises(BindingError, match="signature"):
        registry.register_application(
            app_id="windows.unsigned", name="Unsigned", executable_path=executable,
            supported_extensions=(".txt",), expected_process_names=("editor.exe",),
            installed="OBSERVED", callable="NOT_CHECKED", tested="NOT_CHECKED",
            provenance="fixture",
        )


def test_reparse_or_symlink_component_is_denied_when_supported(tmp_path):
    registry, _, _, _, _, _ = make_registry(tmp_path)
    outside = tmp_path / "outside-dir"
    outside.mkdir()
    (outside / "escape.txt").write_text("escape", encoding="utf-8")
    link = tmp_path / "selected-root" / "linked"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Creating a directory symlink is not permitted in this environment")
    with pytest.raises(BindingError, match="reparse|link"):
        registry.select_file(
            root_id="project:fixture", document_ref="linked/escape.txt"
        )


def test_read_text_holds_and_binds_exact_utf8_selection(tmp_path):
    registry, root, _, _, document, _ = make_registry(tmp_path)
    document.write_bytes(b"line one\nline two\n")

    result = registry.read_text(
        root_id=root.root_id, document_ref="approved/proposal.txt"
    )

    encoded = result["text"].encode("utf-8")
    assert result == {
        "selection": result["selection"],
        "text": "line one\nline two\n",
        "utf8_bytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
    }
    assert result["selection"]["precondition"] == {
        "sha256": result["sha256"],
        "bytes": result["utf8_bytes"],
        "mtime_ns": result["selection"]["precondition"]["mtime_ns"],
        "file_identity": result["selection"]["precondition"]["file_identity"],
    }
    assert "native_path" not in result["selection"]


def test_read_text_rejects_invalid_utf8_and_expected_plus_one_oversize(tmp_path):
    registry, root, _, _, document, _ = make_registry(tmp_path)
    document.write_bytes(b"\xff")
    with pytest.raises(BindingError, match="UTF-8"):
        registry.read_text(
            root_id=root.root_id, document_ref="approved/proposal.txt"
        )


def test_observe_file_edit_artifacts_uses_exact_deterministic_siblings(tmp_path):
    registry, root, _, selection, document, _ = make_registry(tmp_path)
    transaction_id = "transaction:edit-observe-0001"
    token = hashlib.sha256(transaction_id.encode("utf-8")).hexdigest()[:32]
    stage_ref = f"approved/.herizon-edit-stage-{token}.tmp"
    backup_ref = f"approved/.herizon-edit-backup-{token}.tmp"
    (root.native_path / stage_ref).write_bytes(b"new")
    (root.native_path / backup_ref).write_bytes(document.read_bytes())
    request = parse_file_transaction_request({
        "schema_version": "herizon.files.transaction/v1",
        "transaction_id": transaction_id,
        "task_id": "task-edit-observe-0001",
        "request_key": "edit-observe-0001",
        "capability_id": "files.transaction",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "authority": {
            "reference": "authority:gateway-bearer",
            "root_ids": [root.root_id],
            "effect": "write_files",
        },
        "operation": "edit",
        "source": {
            key: value for key, value in selection.to_public_dict().items()
            if key != "selected_at"
        },
        "destination": None,
        "edit": {"encoding": "utf-8", "old": "selected proposal", "new": "new"},
        "timeout_ms": 10_000,
    })

    observed = registry.observe_file_edit_artifacts(
        request, stage_ref=stage_ref, backup_ref=backup_ref
    )
    assert set(observed) == {"source", "destination", "staged", "backup"}
    assert observed["destination"] is None
    assert observed["source"]["sha256"] == hashlib.sha256(b"selected proposal").hexdigest()
    assert observed["staged"]["sha256"] == hashlib.sha256(b"new").hexdigest()
    assert observed["backup"]["sha256"] == hashlib.sha256(b"selected proposal").hexdigest()

    with pytest.raises(BindingError, match="deterministic"):
        registry.observe_file_edit_artifacts(
            request, stage_ref="approved/other.tmp", backup_ref=backup_ref
        )

    undo_id = "undo:edit-observe-0001"
    undo_token = hashlib.sha256(undo_id.encode("utf-8")).hexdigest()[:32]
    undo_stage_ref = f"approved/.herizon-undo-stage-{undo_token}.tmp"
    undo_backup_ref = f"approved/.herizon-undo-backup-{undo_token}.tmp"
    (root.native_path / undo_stage_ref).write_bytes(b"selected proposal")
    (root.native_path / undo_backup_ref).write_bytes(b"new")
    undo_observed = registry.observe_file_edit_artifacts(
        request,
        stage_ref=undo_stage_ref,
        backup_ref=undo_backup_ref,
        undo_id=undo_id,
    )
    assert undo_observed["staged"]["sha256"] == hashlib.sha256(
        b"selected proposal"
    ).hexdigest()
    assert undo_observed["backup"]["sha256"] == hashlib.sha256(b"new").hexdigest()

    document.write_bytes(b"x" * 1_000_001)
    with pytest.raises(BindingError, match="1000000"):
        registry.read_text(
            root_id=root.root_id, document_ref="approved/proposal.txt"
        )


def test_reconciliation_observes_root_bound_regular_leafs_without_mutation(tmp_path):
    registry, root, _, selection, document, _ = make_registry(tmp_path)
    request = parse_file_transaction_request({
        "schema_version": "herizon.files.transaction/v1",
        "transaction_id": "transaction:observe-0001",
        "task_id": "task-0001",
        "request_key": "observe-copy-0001",
        "capability_id": "files.transaction",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "authority": {
            "reference": "authority:gateway-bearer",
            "root_ids": [root.root_id],
            "effect": "write_files",
        },
        "operation": "copy",
        "source": {
            "root_id": root.root_id,
            "root_binding_digest": root.binding_digest,
            "document_ref": selection.document_ref,
            "selection_id": selection.selection_id,
            "precondition": selection.precondition,
        },
        "destination": {
            "root_id": root.root_id,
            "root_binding_digest": root.binding_digest,
            "document_ref": "approved/copied.txt",
            "policy": "refuse",
            "precondition": {"kind": "absent"},
        },
        "edit": None,
        "timeout_ms": 10_000,
    })
    initial = registry.observe_file_transaction_state(request)
    assert initial == {"source": selection.precondition, "destination": None}

    copied = document.parent / "copied.txt"
    copied.write_bytes(document.read_bytes())
    observed = registry.observe_file_transaction_state(request)
    assert observed["source"] == selection.precondition
    assert observed["destination"]["sha256"] == selection.sha256
    assert observed["destination"]["bytes"] == selection.bytes

    alias = document.parent / "source-alias.txt"
    try:
        os.link(document, alias)
    except OSError:
        pytest.skip("Creating a hard link is not permitted in this environment")
    with pytest.raises(BindingError, match="hard link"):
        registry.observe_file_transaction_state(request)
