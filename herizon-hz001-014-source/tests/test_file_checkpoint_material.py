import base64
import hashlib
import json
import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from li.capabilities.file_checkpoint_service import (
    FileCheckpointService,
    FileCheckpointServiceError,
)
from li.capabilities.file_checkpoint_vault import (
    FileCheckpointError,
    FileCheckpointVault,
)
from server.work_api import work_router


TASK_ID = "task:checkpoint-material"
TRANSACTION_ID = "transaction:checkpoint-material"
UNDO_DIGEST = "a" * 64
EXECUTION_SESSION = "b" * 43
STEP_TOKEN = "c" * 43


class FakeCheckpointMaterialStore:
    def __init__(self, material):
        self.material = material
        self.calls = []

    def file_undo_checkpoint_material(
        self,
        *,
        task_id,
        transaction_id,
        step_ordinal,
        undo_digest,
        execution_session,
        step_token,
    ):
        arguments = {
            "task_id": task_id,
            "transaction_id": transaction_id,
            "step_ordinal": step_ordinal,
            "undo_digest": undo_digest,
            "execution_session": execution_session,
            "step_token": step_token,
        }
        self.calls.append(arguments)
        return self.material


def checkpoint_material(vault, content=b"before\n"):
    digest = hashlib.sha256(content).hexdigest()
    checkpoint_id = "checkpoint:source:material"
    storage_ref, _ = vault.store(
        transaction_id=TRANSACTION_ID,
        checkpoint_id=checkpoint_id,
        content=content,
        expected_sha256=digest,
        expected_bytes=len(content),
    )
    return {
        "checkpoint_id": checkpoint_id,
        "role": "source_preimage",
        "state": "verified",
        "metadata": {
            "schema_version": "herizon.files.checkpoint/v1",
            "transaction_id": TRANSACTION_ID,
            "task_id": TASK_ID,
            "request_digest": "d" * 64,
            "step_ordinal": 1,
            "role": "source_preimage",
            "root_id": "project:fixture",
            "document_ref": "notes/proposal.txt",
            "file": {
                "sha256": digest,
                "bytes": len(content),
                "mtime_ns": "1788773340000000000",
                "file_identity": "fs:1:2",
            },
            "storage_sha256": digest,
        },
        "storage_ref": storage_ref,
    }


def read_arguments():
    return {
        "task_id": TASK_ID,
        "transaction_id": TRANSACTION_ID,
        "step_ordinal": 1,
        "undo_digest": UNDO_DIGEST,
        "execution_session": EXECUTION_SESSION,
        "step_token": STEP_TOKEN,
    }


def test_vault_read_holds_the_opened_file_during_a_path_swap(tmp_path, monkeypatch):
    vault = FileCheckpointVault((tmp_path / "vault").resolve())
    content = b"held preimage"
    digest = hashlib.sha256(content).hexdigest()
    storage_ref, _ = vault.store(
        transaction_id=TRANSACTION_ID,
        checkpoint_id="checkpoint:held-read",
        content=content,
        expected_sha256=digest,
        expected_bytes=len(content),
    )
    target = vault.root.joinpath(*storage_ref.split("/"))
    replacement = target.with_suffix(".replacement")
    replacement.write_bytes(b"hostile bytes")
    real_read = os.read
    attempted = False

    def swap_then_read(descriptor, count):
        nonlocal attempted
        if not attempted:
            attempted = True
            try:
                os.replace(replacement, target)
            except PermissionError:
                # Windows denies the swap because the held handle shares read only.
                pass
        return real_read(descriptor, count)

    monkeypatch.setattr(os, "read", swap_then_read)
    assert vault.read_verified(
        storage_ref, expected_sha256=digest, expected_bytes=len(content)
    ) == content
    assert attempted is True


def test_vault_rejects_hardlinks_reparse_points_and_oversize_before_read(
    tmp_path, monkeypatch
):
    vault = FileCheckpointVault((tmp_path / "vault").resolve())
    content = b"before"
    digest = hashlib.sha256(content).hexdigest()
    storage_ref, _ = vault.store(
        transaction_id=TRANSACTION_ID,
        checkpoint_id="checkpoint:adversarial-read",
        content=content,
        expected_sha256=digest,
        expected_bytes=len(content),
    )
    target = vault.root.joinpath(*storage_ref.split("/"))
    alias = target.with_suffix(".alias")
    os.link(target, alias)
    with pytest.raises(FileCheckpointError, match="hard link"):
        vault.read_verified(
            storage_ref, expected_sha256=digest, expected_bytes=len(content)
        )
    alias.unlink()

    other = target.with_suffix(".other")
    other.write_bytes(content)
    target.unlink()
    try:
        target.symlink_to(other)
    except OSError:
        pytest.skip("This Windows account cannot create a symlink fixture")
    with pytest.raises(FileCheckpointError, match="reparse|regular"):
        vault.read_verified(
            storage_ref, expected_sha256=digest, expected_bytes=len(content)
        )
    target.unlink()
    target.write_bytes(content + b"x")

    def unexpected_read(_descriptor, _count):
        raise AssertionError("oversized checkpoint must be rejected before reading")

    monkeypatch.setattr(os, "read", unexpected_read)
    with pytest.raises(FileCheckpointError, match="verification"):
        vault.read_verified(
            storage_ref, expected_sha256=digest, expected_bytes=len(content)
        )


def test_vault_rejects_a_hardlink_created_while_the_exact_handle_is_held(
    tmp_path, monkeypatch
):
    vault = FileCheckpointVault((tmp_path / "vault").resolve())
    content = b"before"
    digest = hashlib.sha256(content).hexdigest()
    storage_ref, _ = vault.store(
        transaction_id=TRANSACTION_ID,
        checkpoint_id="checkpoint:hardlink-race",
        content=content,
        expected_sha256=digest,
        expected_bytes=len(content),
    )
    target = vault.root.joinpath(*storage_ref.split("/"))
    alias = target.with_suffix(".alias")
    real_read = os.read
    linked = False

    def link_then_read(descriptor, count):
        nonlocal linked
        if not linked:
            os.link(target, alias)
            linked = True
        return real_read(descriptor, count)

    monkeypatch.setattr(os, "read", link_then_read)
    with pytest.raises(FileCheckpointError, match="hard link"):
        vault.read_verified(
            storage_ref, expected_sha256=digest, expected_bytes=len(content)
        )
    assert linked is True


def test_read_for_undo_returns_only_exact_verified_utf8_material(tmp_path):
    vault = FileCheckpointVault((tmp_path / "vault").resolve())
    content = "before π\r\n".encode("utf-8")
    material = checkpoint_material(vault, content)
    store = FakeCheckpointMaterialStore(material)
    service = FileCheckpointService(store=store, vault=vault)

    result = service.read_for_undo(**read_arguments())

    assert result == {
        "schema_version": "herizon.files.checkpoint-material/v1",
        "undo_digest": UNDO_DIGEST,
        "ordinal": 1,
        "sha256": hashlib.sha256(content).hexdigest(),
        "bytes": len(content),
        "content_base64": base64.b64encode(content).decode("ascii"),
    }
    assert store.calls == [read_arguments()]
    serialized = json.dumps(result)
    assert "storage_ref" not in serialized
    assert material["storage_ref"] not in serialized
    assert EXECUTION_SESSION not in serialized
    assert STEP_TOKEN not in serialized
    assert "notes/proposal.txt" not in serialized


@pytest.mark.parametrize(
    "change",
    [
        lambda item: {**item, "unexpected": True},
        lambda item: {**item, "role": "destination_preimage"},
        lambda item: {**item, "state": "pending"},
        lambda item: {
            **item,
            "metadata": {**item["metadata"], "task_id": "task:other"},
        },
        lambda item: {
            **item,
            "metadata": {**item["metadata"], "storage_sha256": "f" * 64},
        },
        lambda item: {
            **item,
            "metadata": {**item["metadata"], "request_digest": 1},
        },
        lambda item: {
            **item,
            "metadata": {**item["metadata"], "document_ref": "C:\\secret.txt"},
        },
        lambda item: {
            **item,
            "metadata": {
                **item["metadata"],
                "file": {**item["metadata"]["file"], "file_identity": 12},
            },
        },
    ],
)
def test_read_for_undo_rejects_nonexact_private_material_without_disclosure(
    tmp_path, change
):
    vault = FileCheckpointVault((tmp_path / "vault").resolve())
    material = change(checkpoint_material(vault))
    service = FileCheckpointService(
        store=FakeCheckpointMaterialStore(material), vault=vault
    )

    with pytest.raises(
        FileCheckpointServiceError,
        match=r"^Undo checkpoint material is unavailable$",
    ) as caught:
        service.read_for_undo(**read_arguments())

    message = str(caught.value)
    assert "storage_ref" not in message
    assert EXECUTION_SESSION not in message
    assert STEP_TOKEN not in message
    assert str(vault.root) not in message


def test_read_for_undo_redacts_vault_tampering_and_rejects_non_utf8(tmp_path):
    vault = FileCheckpointVault((tmp_path / "vault").resolve())
    material = checkpoint_material(vault)
    target = vault.root.joinpath(*material["storage_ref"].split("/"))
    target.write_bytes(b"changed")
    service = FileCheckpointService(
        store=FakeCheckpointMaterialStore(material), vault=vault
    )
    with pytest.raises(
        FileCheckpointServiceError,
        match=r"^Undo checkpoint material is unavailable$",
    ):
        service.read_for_undo(**read_arguments())

    invalid_vault = FileCheckpointVault((tmp_path / "invalid-vault").resolve())
    invalid = checkpoint_material(invalid_vault, b"\xff")
    invalid_service = FileCheckpointService(
        store=FakeCheckpointMaterialStore(invalid), vault=invalid_vault
    )
    with pytest.raises(
        FileCheckpointServiceError,
        match=r"^Undo checkpoint material is unavailable$",
    ):
        invalid_service.read_for_undo(**read_arguments())


def test_checkpoint_material_route_is_exact_private_and_redacted(tmp_path):
    vault = FileCheckpointVault((tmp_path / "vault").resolve())
    material = checkpoint_material(vault)
    service = FileCheckpointService(
        store=FakeCheckpointMaterialStore(material), vault=vault
    )
    app = FastAPI()
    app.include_router(work_router(
        lambda: SimpleNamespace(store=object()),
        file_checkpoint_service_provider=lambda: service,
    ))
    client = TestClient(app)
    endpoint = (
        f"/v1/goals/{TASK_ID}/file-transactions/{TRANSACTION_ID}"
        "/undo/steps/1/checkpoint-material"
    )
    body = {
        "undo_digest": UNDO_DIGEST,
        "execution_session": EXECUTION_SESSION,
        "step_token": STEP_TOKEN,
    }

    response = client.post(endpoint, json=body)
    assert response.status_code == 200
    assert response.json()["content_base64"] == base64.b64encode(b"before\n").decode()
    serialized = response.text
    assert "storage_ref" not in serialized
    assert EXECUTION_SESSION not in serialized
    assert STEP_TOKEN not in serialized
    assert str(vault.root) not in serialized

    forged = client.post(endpoint, json={**body, "storage_ref": "C:\\secret"})
    assert forged.status_code == 422

    target = vault.root.joinpath(*material["storage_ref"].split("/"))
    target.write_bytes(b"changed")
    failed = client.post(endpoint, json=body)
    assert failed.status_code == 409
    assert failed.json() == {"detail": "Undo checkpoint material is unavailable"}
    assert str(vault.root) not in failed.text
