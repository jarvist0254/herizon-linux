import hashlib
import base64
import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from li.capabilities.file_checkpoint_service import FileCheckpointService
from li.capabilities.file_checkpoint_vault import (
    FileCheckpointError,
    FileCheckpointVault,
)
import li.capabilities.file_checkpoint_vault as checkpoint_vault_module
from li.capabilities.file_transaction_contracts import parse_file_transaction_request
from li.work_store import WorkStore
from server.work_api import work_router


def _directory_link(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory links are unavailable: {exc}")


def running_checkpoint_step(tmp_path, content=b"before"):
    digest = hashlib.sha256(content).hexdigest()
    root = tmp_path / "project"; root.mkdir()
    store = WorkStore(tmp_path / "work.sqlite3")
    task = store.create_task(
        request_key="checkpoint-task",
        objective="Edit with a verified preimage",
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
        "transaction_id": "transaction:checkpoint-0001",
        "task_id": task["id"],
        "request_key": "checkpoint-edit-0001",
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
            "selection_id": "selection:checkpoint-0001",
            "precondition": {
                "sha256": digest,
                "bytes": len(content),
                "mtime_ns": "1788773340000000000",
                "file_identity": "fs:1:2",
            },
        },
        "destination": None,
        "edit": {
            "encoding": "utf-8",
            "old": content.decode("utf-8"),
            "new": "after",
        },
        "timeout_ms": 10_000,
    })
    store.prepare_file_transaction(request)
    kinds = (
        "validate_source", "checkpoint_source", "stage_edit",
        "park_source", "publish_edit", "remove_edit_backup",
        "verify_postimage",
    )
    store.plan_file_transaction_steps(
        task["id"], request.transaction_id, request.digest,
        tuple({"kind": kind, "intent": {}} for kind in kinds),
    )
    claim = store.mark_file_transaction_executing(
        task["id"], request.transaction_id, request.digest
    )
    session = claim["execution_session"]
    ready0 = store.mark_file_transaction_step_ready(
        task["id"], request.transaction_id, 0, request.digest, session
    )
    store.permit_file_transaction_step(
        task["id"], request.transaction_id, 0, request.digest,
        session, ready0["step_token"],
    )
    store.complete_file_transaction_step(
        task["id"], request.transaction_id, 0, request.digest,
        session, ready0["step_token"], {
            "schema_version": "herizon.files.step-receipt/v1",
            "transaction_id": request.transaction_id,
            "task_id": task["id"],
            "request_digest": request.digest,
            "ordinal": 0,
            "step_kind": "validate_source",
            "verification": "CONFIRMED",
            "evidence": {"source": request.source.precondition.to_public_dict()},
        },
    )
    ready1 = store.mark_file_transaction_step_ready(
        task["id"], request.transaction_id, 1, request.digest, session
    )
    store.permit_file_transaction_step(
        task["id"], request.transaction_id, 1, request.digest,
        session, ready1["step_token"],
    )
    service = FileCheckpointService(
        store=store,
        vault=FileCheckpointVault((tmp_path / "vault").resolve()),
    )
    return service, store, task, request, session, ready1["step_token"], content


def test_checkpoint_vault_generates_opaque_ref_and_verifies_exact_replay(tmp_path):
    vault = FileCheckpointVault((tmp_path / "private").resolve())
    content = b"before\n"
    digest = hashlib.sha256(content).hexdigest()
    storage_ref, storage_digest = vault.store(
        transaction_id="transaction:0001",
        checkpoint_id="checkpoint:source:0001",
        content=content,
        expected_sha256=digest,
        expected_bytes=len(content),
    )
    replay_ref, replay_digest = vault.store(
        transaction_id="transaction:0001",
        checkpoint_id="checkpoint:source:0001",
        content=content,
        expected_sha256=digest,
        expected_bytes=len(content),
    )
    assert (replay_ref, replay_digest) == (storage_ref, storage_digest)
    assert "transaction" not in storage_ref and "checkpoint" not in storage_ref
    assert vault.read_verified(
        storage_ref, expected_sha256=digest, expected_bytes=len(content)
    ) == content


def test_checkpoint_vault_rejects_a_linked_root_component(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    linked_root = tmp_path / "linked-vault"
    _directory_link(linked_root, outside)

    with pytest.raises(FileCheckpointError, match="real private directory"):
        FileCheckpointVault(linked_root)


@pytest.mark.skipif(os.name != "nt", reason="Windows directory-handle race control")
def test_checkpoint_vault_blocks_parent_swap_during_publication(tmp_path, monkeypatch):
    vault = FileCheckpointVault((tmp_path / "private").resolve())
    outside = tmp_path / "outside"
    outside.mkdir()
    probe = tmp_path / "link-probe"
    _directory_link(probe, outside)
    probe.unlink()
    content = b"publication race bytes"
    digest = hashlib.sha256(content).hexdigest()
    storage_ref = vault.storage_ref("transaction:race", "checkpoint:race")
    target = vault.root.joinpath(*storage_ref.split("/"))
    parent = target.parent
    displaced = parent.with_name(parent.name + "-displaced")
    original_link = os.link
    attack = {"blocked": False, "attempted": False}

    def attacking_link(source, destination, *, follow_symlinks=True):
        attack["attempted"] = True
        try:
            parent.rename(displaced)
        except OSError:
            attack["blocked"] = True
        else:
            parent.symlink_to(outside, target_is_directory=True)
        return original_link(source, destination, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "link", attacking_link)
    try:
        stored_ref, _ = vault.store(
            transaction_id="transaction:race",
            checkpoint_id="checkpoint:race",
            content=content,
            expected_sha256=digest,
            expected_bytes=len(content),
        )
        assert stored_ref == storage_ref
        assert attack == {"blocked": True, "attempted": True}
        assert target.read_bytes() == content
        assert list(outside.iterdir()) == []
    finally:
        if displaced.exists():
            if parent.is_symlink():
                parent.unlink()
            displaced.rename(parent)


@pytest.mark.skipif(os.name != "nt", reason="Windows directory-handle race control")
def test_checkpoint_vault_blocks_parent_swap_during_read(tmp_path, monkeypatch):
    vault = FileCheckpointVault((tmp_path / "private").resolve())
    content = b"read race bytes"
    digest = hashlib.sha256(content).hexdigest()
    storage_ref, _ = vault.store(
        transaction_id="transaction:read-race",
        checkpoint_id="checkpoint:read-race",
        content=content,
        expected_sha256=digest,
        expected_bytes=len(content),
    )
    target = vault.root.joinpath(*storage_ref.split("/"))
    parent = target.parent
    displaced = parent.with_name(parent.name + "-displaced")
    outside = tmp_path / "outside-read"
    outside.mkdir()
    (outside / target.name).write_bytes(content)
    probe = tmp_path / "read-link-probe"
    _directory_link(probe, outside)
    probe.unlink()
    original_open = checkpoint_vault_module._open_read_descriptor
    attack = {"blocked": False, "attempted": False}

    def attacking_open(path):
        attack["attempted"] = True
        try:
            parent.rename(displaced)
        except OSError:
            attack["blocked"] = True
        else:
            parent.symlink_to(outside, target_is_directory=True)
        return original_open(path)

    monkeypatch.setattr(checkpoint_vault_module, "_open_read_descriptor", attacking_open)
    try:
        assert vault.read_verified(
            storage_ref, expected_sha256=digest, expected_bytes=len(content)
        ) == content
        assert attack == {"blocked": True, "attempted": True}
        assert target.read_bytes() == content
    finally:
        if displaced.exists():
            if parent.is_symlink():
                parent.unlink()
            displaced.rename(parent)


def test_checkpoint_vault_rejects_reparse_parent_and_leaf(tmp_path):
    vault = FileCheckpointVault((tmp_path / "private").resolve())
    outside = tmp_path / "outside-reparse"
    outside.mkdir()
    content = b"owned checkpoint"
    digest = hashlib.sha256(content).hexdigest()
    storage_ref = vault.storage_ref("transaction:reparse", "checkpoint:reparse")
    target = vault.root.joinpath(*storage_ref.split("/"))
    _directory_link(target.parent, outside)
    with pytest.raises(FileCheckpointError, match="reparse"):
        vault.store(
            transaction_id="transaction:reparse",
            checkpoint_id="checkpoint:reparse",
            content=content,
            expected_sha256=digest,
            expected_bytes=len(content),
        )
    assert list(outside.iterdir()) == []
    target.parent.unlink()

    stored_ref, _ = vault.store(
        transaction_id="transaction:reparse",
        checkpoint_id="checkpoint:reparse",
        content=content,
        expected_sha256=digest,
        expected_bytes=len(content),
    )
    stored = vault.root.joinpath(*stored_ref.split("/"))
    external_file = tmp_path / "external-checkpoint.bin"
    external_file.write_bytes(content)
    stored.unlink()
    try:
        stored.symlink_to(external_file)
    except OSError as exc:
        pytest.skip(f"file links are unavailable: {exc}")
    with pytest.raises(FileCheckpointError, match="reparse"):
        vault.read_verified(
            stored_ref, expected_sha256=digest, expected_bytes=len(content)
        )


def test_checkpoint_vault_rejects_mismatch_tampering_and_paths(tmp_path):
    vault = FileCheckpointVault((tmp_path / "private").resolve())
    content = b"before"
    digest = hashlib.sha256(content).hexdigest()
    with pytest.raises(FileCheckpointError, match="digest"):
        vault.store(
            transaction_id="transaction:0001",
            checkpoint_id="checkpoint:source:0001",
            content=content,
            expected_sha256="f" * 64,
            expected_bytes=len(content),
        )
    storage_ref, _ = vault.store(
        transaction_id="transaction:0001",
        checkpoint_id="checkpoint:source:0001",
        content=content,
        expected_sha256=digest,
        expected_bytes=len(content),
    )
    vault.root.joinpath(*storage_ref.split("/")).write_bytes(b"changed")
    with pytest.raises(FileCheckpointError, match="verification"):
        vault.read_verified(
            storage_ref, expected_sha256=digest, expected_bytes=len(content)
        )
    for unsafe in ("../escape.bin", "C:drive.bin", "one\\two.bin", "x/y/z.bin"):
        with pytest.raises(FileCheckpointError, match="reference"):
            vault.read_verified(
                unsafe, expected_sha256=digest, expected_bytes=len(content)
            )


def test_checkpoint_vault_rejects_oversize_without_writing(tmp_path):
    vault = FileCheckpointVault((tmp_path / "private").resolve())
    content = b"x" * (1_048_576 + 1)
    with pytest.raises(FileCheckpointError, match="byte count"):
        vault.store(
            transaction_id="transaction:0001",
            checkpoint_id="checkpoint:source:0001",
            content=content,
            expected_sha256=hashlib.sha256(content).hexdigest(),
            expected_bytes=len(content),
        )
    assert list(vault.root.rglob("*.bin")) == []


def test_checkpoint_service_binds_verified_bytes_to_consumed_step_token(tmp_path):
    service, store, task, request, session, token, content = running_checkpoint_step(
        tmp_path
    )
    arguments = {
        "task_id": task["id"],
        "transaction_id": request.transaction_id,
        "step_ordinal": 1,
        "request_digest": request.digest,
        "execution_session": session,
        "step_token": token,
        "content_base64": base64.b64encode(content).decode("ascii"),
    }
    first = service.record(**arguments)
    replay = service.record(**arguments)
    assert first["recorded"] is True and replay["recorded"] is False
    checkpoint = first["checkpoint"]
    assert "storage_ref" not in checkpoint
    assert checkpoint["metadata"]["file"] == request.source.precondition.to_public_dict()
    assert store.file_transaction_checkpoints(
        task["id"], request.transaction_id
    ) == [checkpoint]
    with pytest.raises(ValueError, match="token"):
        service.record(**{**arguments, "step_token": "x" * 43})


def test_checkpoint_service_accepts_an_exact_empty_preimage(tmp_path):
    service, store, task, request, session, token, content = running_checkpoint_step(
        tmp_path, content=b""
    )

    result = service.record(
        task_id=task["id"],
        transaction_id=request.transaction_id,
        step_ordinal=1,
        request_digest=request.digest,
        execution_session=session,
        step_token=token,
        content_base64="",
    )

    assert result["recorded"] is True
    assert result["checkpoint"]["metadata"]["file"]["bytes"] == 0
    assert store.file_transaction_checkpoints(
        task["id"], request.transaction_id
    )[0]["metadata"]["storage_sha256"] == hashlib.sha256(content).hexdigest()


def test_checkpoint_api_never_accepts_a_caller_storage_path(tmp_path):
    service, store, task, request, session, token, content = running_checkpoint_step(
        tmp_path
    )
    app = FastAPI()
    app.include_router(work_router(
        lambda: SimpleNamespace(store=store),
        file_checkpoint_service_provider=lambda: service,
    ))
    client = TestClient(app)
    endpoint = (
        f"/v1/goals/{task['id']}/file-transactions/"
        f"{request.transaction_id}/steps/1/checkpoint"
    )
    body = {
        "request_digest": request.digest,
        "execution_session": session,
        "step_token": token,
        "content_base64": base64.b64encode(content).decode("ascii"),
    }
    response = client.post(endpoint, json=body)
    assert response.status_code == 200
    assert "storage_ref" not in str(response.json())
    forged = client.post(endpoint, json={**body, "storage_ref": "C:\\forged.bin"})
    assert forged.status_code == 422
