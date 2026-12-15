from __future__ import annotations

import base64
import binascii
import hashlib
import re
from typing import Any, Mapping, TYPE_CHECKING

from li.capabilities.file_checkpoint_vault import (
    FileCheckpointError,
    FileCheckpointVault,
    MAX_CHECKPOINT_BYTES,
)
from li.capabilities.file_transaction_contracts import parse_file_transaction_request

if TYPE_CHECKING:
    from li.work_store import WorkStore


class FileCheckpointServiceError(ValueError):
    """Raised when private checkpoint bytes do not match an authorized checkpoint step."""


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_PRIVATE_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_UNSIGNED = re.compile(r"(?:0|[1-9]\d{0,18})\Z")
_WINDOWS_INVALID = frozenset('<>:"|?*')
_WINDOWS_RESERVED = frozenset((
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
))


def _exact_mapping(value: Any, expected: frozenset[str]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != expected:
        raise ValueError("Private checkpoint material fields are invalid")
    return value


def _stable_id(value: Any) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ValueError("Private checkpoint material identity is invalid")
    return value


def _digest(value: Any) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise ValueError("Private checkpoint material digest is invalid")
    return value


def _token(value: Any) -> str:
    if not isinstance(value, str) or _PRIVATE_TOKEN.fullmatch(value) is None:
        raise ValueError("Private checkpoint material token is invalid")
    return value


def _document_ref(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 500 or "\\" in value:
        raise ValueError("Private checkpoint document reference is invalid")
    parts = value.split("/")
    if (
        value.startswith("/")
        or any(
            part in {"", ".", ".."}
            or part != part.rstrip(" .")
            or any(character in _WINDOWS_INVALID for character in part)
            or part.rstrip(" .").split(".", 1)[0].upper() in _WINDOWS_RESERVED
            for part in parts
        )
    ):
        raise ValueError("Private checkpoint document reference is invalid")
    return value


class FileCheckpointService:
    def __init__(self, *, store: WorkStore, vault: FileCheckpointVault):
        self.store = store
        self.vault = vault

    def record(
        self,
        *,
        task_id: str,
        transaction_id: str,
        step_ordinal: int,
        request_digest: str,
        execution_session: str,
        step_token: str,
        content_base64: str,
    ) -> dict[str, object]:
        if not isinstance(content_base64, str):
            raise FileCheckpointServiceError("Checkpoint content must be base64 text")
        if len(content_base64) > ((MAX_CHECKPOINT_BYTES + 2) // 3) * 4:
            raise FileCheckpointServiceError("Checkpoint content exceeds 1 MiB")
        try:
            content = base64.b64decode(
                content_base64.encode("ascii"), validate=True
            )
        except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
            raise FileCheckpointServiceError("Checkpoint content is not valid base64") from exc
        try:
            transaction = self.store.get_file_transaction(task_id, transaction_id)
            steps = self.store.file_transaction_steps(task_id, transaction_id)
        except KeyError as exc:
            raise FileCheckpointServiceError("Unknown file transaction checkpoint") from exc
        if transaction["request_sha256"] != request_digest:
            raise FileCheckpointServiceError("Checkpoint request digest does not match")
        if not 0 <= step_ordinal < len(steps):
            raise FileCheckpointServiceError("Unknown file transaction checkpoint step")
        step = steps[step_ordinal]
        request = parse_file_transaction_request(transaction["request"])
        if step["kind"] == "checkpoint_source":
            role = "source_preimage"
            root_id = request.source.root_id
            document_ref = request.source.document_ref
            fact = request.source.precondition.to_public_dict()
        elif step["kind"] == "checkpoint_destination":
            if request.destination is None or request.destination.precondition.file is None:
                raise FileCheckpointServiceError(
                    "Destination checkpoint lacks an exact precondition"
                )
            role = "destination_preimage"
            root_id = request.destination.root_id
            document_ref = request.destination.document_ref
            fact = request.destination.precondition.file.to_public_dict()
        else:
            raise FileCheckpointServiceError(
                "The authorized step does not accept checkpoint bytes"
            )
        checkpoint_id = "checkpoint:" + hashlib.sha256(
            f"{transaction_id}:{role}".encode("utf-8")
        ).hexdigest()[:32]
        try:
            storage_ref, storage_sha256 = self.vault.store(
                transaction_id=transaction_id,
                checkpoint_id=checkpoint_id,
                content=content,
                expected_sha256=fact["sha256"],
                expected_bytes=fact["bytes"],
            )
            self.vault.read_verified(
                storage_ref,
                expected_sha256=fact["sha256"],
                expected_bytes=fact["bytes"],
            )
            metadata = {
                "schema_version": "herizon.files.checkpoint/v1",
                "transaction_id": transaction_id,
                "task_id": task_id,
                "request_digest": request_digest,
                "step_ordinal": step_ordinal,
                "role": role,
                "root_id": root_id,
                "document_ref": document_ref,
                "file": fact,
                "storage_sha256": storage_sha256,
            }
            checkpoint, recorded = self.store.record_file_transaction_checkpoint(
                task_id,
                transaction_id,
                step_ordinal,
                request_digest,
                execution_session,
                step_token,
                checkpoint_id,
                metadata,
                storage_ref,
            )
        except (FileCheckpointError, KeyError, TypeError, ValueError) as exc:
            raise FileCheckpointServiceError(
                f"File checkpoint could not be recorded: {exc}"
            ) from exc
        return {"recorded": recorded, "checkpoint": checkpoint}

    def read_for_undo(
        self,
        *,
        task_id: str,
        transaction_id: str,
        step_ordinal: int,
        undo_digest: str,
        execution_session: str,
        step_token: str,
    ) -> dict[str, object]:
        """Return one verified edit preimage without disclosing its vault location."""
        try:
            checked_task_id = _stable_id(task_id)
            checked_transaction_id = _stable_id(transaction_id)
            checked_digest = _digest(undo_digest)
            checked_session = _token(execution_session)
            checked_step_token = _token(step_token)
            if (
                isinstance(step_ordinal, bool)
                or not isinstance(step_ordinal, int)
                or not 0 <= step_ordinal <= 15
            ):
                raise ValueError("Private checkpoint material ordinal is invalid")
            material = self.store.file_undo_checkpoint_material(
                task_id=checked_task_id,
                transaction_id=checked_transaction_id,
                step_ordinal=step_ordinal,
                undo_digest=checked_digest,
                execution_session=checked_session,
                step_token=checked_step_token,
            )
            item = _exact_mapping(material, frozenset((
                "checkpoint_id", "role", "state", "metadata", "storage_ref",
            )))
            _stable_id(item["checkpoint_id"])
            if item["role"] != "source_preimage" or item["state"] != "verified":
                raise ValueError("Private checkpoint material is not verified")
            metadata = _exact_mapping(item["metadata"], frozenset((
                "schema_version", "transaction_id", "task_id", "request_digest",
                "step_ordinal", "role", "root_id", "document_ref", "file",
                "storage_sha256",
            )))
            fact = _exact_mapping(metadata["file"], frozenset((
                "sha256", "bytes", "mtime_ns", "file_identity",
            )))
            sha256 = _digest(fact["sha256"])
            _digest(metadata["request_digest"])
            _stable_id(metadata["root_id"])
            _stable_id(fact["file_identity"])
            _document_ref(metadata["document_ref"])
            bytes_count = fact["bytes"]
            mtime_ns = fact["mtime_ns"]
            if (
                metadata["schema_version"] != "herizon.files.checkpoint/v1"
                or metadata["transaction_id"] != checked_transaction_id
                or metadata["task_id"] != checked_task_id
                or metadata["role"] != "source_preimage"
                or item["role"] != metadata["role"]
                or not isinstance(metadata["step_ordinal"], int)
                or isinstance(metadata["step_ordinal"], bool)
                or not 0 <= metadata["step_ordinal"] <= 15
                or isinstance(bytes_count, bool)
                or not isinstance(bytes_count, int)
                or not 0 <= bytes_count <= MAX_CHECKPOINT_BYTES
                or not isinstance(mtime_ns, str)
                or _UNSIGNED.fullmatch(mtime_ns) is None
                or metadata["storage_sha256"] != sha256
                or not isinstance(item["storage_ref"], str)
            ):
                raise ValueError("Private checkpoint metadata is invalid")
            content = self.vault.read_verified(
                item["storage_ref"],
                expected_sha256=sha256,
                expected_bytes=bytes_count,
            )
            # This endpoint is deliberately specific to the UTF-8 edit slice.
            content.decode("utf-8", errors="strict")
        except Exception as exc:
            raise FileCheckpointServiceError(
                "Undo checkpoint material is unavailable"
            ) from exc
        return {
            "schema_version": "herizon.files.checkpoint-material/v1",
            "undo_digest": checked_digest,
            "ordinal": step_ordinal,
            "sha256": sha256,
            "bytes": bytes_count,
            "content_base64": base64.b64encode(content).decode("ascii"),
        }


__all__ = ["FileCheckpointService", "FileCheckpointServiceError"]
