from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any, Callable, Mapping, TYPE_CHECKING
import uuid

from li.capabilities.file_transaction_contracts import (
    parse_file_transaction_receipt,
    parse_file_transaction_request,
    parse_file_undo_request,
)
from li.capabilities.windows_bindings import BindingError, WindowsBindingRegistry

if TYPE_CHECKING:
    from li.work_store import WorkStore


UNDO_PROPOSAL_SCHEMA_VERSION = "herizon.file-undo-proposal/v1"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_REQUEST_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}\Z")
AuthorityValidator = Callable[..., bool]


class FileUndoPreparationError(ValueError):
    """Raised when a semantic undo proposal cannot receive fresh authority."""


def _object(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise FileUndoPreparationError(f"{label} must be an object")
    return value


def _id(value: Any, label: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise FileUndoPreparationError(f"{label} must be a stable ID")
    return value


@dataclass(frozen=True)
class FileUndoProposal:
    request_key: str
    requester_kind: str
    requester_id: str
    conversation_id: str
    task_id: str
    transaction_id: str
    timeout_ms: int


def parse_file_undo_proposal(payload: Any) -> FileUndoProposal:
    value = _object(payload, "File undo proposal")
    if set(value) != {
        "schema_version", "request_key", "requester", "conversation_id",
        "task_id", "transaction_id", "timeout_ms",
    }:
        raise FileUndoPreparationError("File undo proposal fields are invalid")
    if value["schema_version"] != UNDO_PROPOSAL_SCHEMA_VERSION:
        raise FileUndoPreparationError("Unsupported file undo proposal version")
    if (
        not isinstance(value["request_key"], str)
        or _REQUEST_KEY.fullmatch(value["request_key"]) is None
    ):
        raise FileUndoPreparationError("File undo request key is invalid")
    requester = _object(value["requester"], "File undo requester")
    if set(requester) != {"kind", "id"}:
        raise FileUndoPreparationError("File undo requester fields are invalid")
    if requester != {"kind": "operator_ui", "id": "desktop-main"}:
        raise FileUndoPreparationError("File undo requires the trusted operator UI")
    timeout = value["timeout_ms"]
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, int)
        or not 500 <= timeout <= 30_000
    ):
        raise FileUndoPreparationError(
            "timeout_ms must be an integer from 500 to 30000"
        )
    return FileUndoProposal(
        request_key=value["request_key"],
        requester_kind="operator_ui",
        requester_id="desktop-main",
        conversation_id=_id(value["conversation_id"], "Conversation ID"),
        task_id=_id(value["task_id"], "Task ID"),
        transaction_id=_id(value["transaction_id"], "Transaction ID"),
        timeout_ms=timeout,
    )


class FileUndoPreparationService:
    """Reauthorize a durable applied transaction and prepare its private undo."""

    def __init__(
        self,
        *,
        store: WorkStore,
        bindings: WindowsBindingRegistry,
        authority_validator: AuthorityValidator,
    ):
        if not callable(authority_validator):
            raise TypeError("authority_validator must be callable")
        self.store = store
        self.bindings = bindings
        self._authority_validator = authority_validator

    def prepare(
        self, payload: Mapping[str, Any], *, authority_reference: str
    ) -> dict[str, object]:
        proposal = parse_file_undo_proposal(payload)
        reference = _id(authority_reference, "Authority reference")
        try:
            task = self.store.get_task(proposal.task_id)
            transaction = self.store.get_file_transaction(
                proposal.task_id, proposal.transaction_id
            )
        except KeyError as exc:
            raise FileUndoPreparationError("Unknown file transaction") from exc
        if task["conversation_id"] != proposal.conversation_id:
            raise FileUndoPreparationError(
                "File undo conversation does not match its authorized task"
            )
        if "write" not in task["capabilities"]:
            raise FileUndoPreparationError("File undo task lacks write authority")
        request = parse_file_transaction_request(transaction["request"])
        if (
            request.requester.kind != proposal.requester_kind
            or request.requester.id != proposal.requester_id
        ):
            raise FileUndoPreparationError(
                "File undo requester does not own the transaction"
            )
        if request.operation != "edit" and (
            request.operation not in {"copy", "move", "rename"}
            or request.destination is None
            or request.destination.policy not in {"refuse", "replace"}
        ):
            raise FileUndoPreparationError(
                "This undo slice supports edit, copy, move, and same-directory rename"
            )
        if transaction["result"] is None:
            raise FileUndoPreparationError("File undo requires an applied receipt")
        applied_receipt = parse_file_transaction_receipt(
            transaction["result"], request
        )
        if applied_receipt.effect_state != "applied":
            raise FileUndoPreparationError("File undo requires an applied transaction")
        if request.destination is not None and request.destination.policy == "replace":
            checkpoints = self.store.file_transaction_checkpoints(
                proposal.task_id, proposal.transaction_id
            )
            expected_destination = request.destination.precondition.file.to_public_dict()
            if not any(
                checkpoint["role"] == "destination_preimage"
                and checkpoint["state"] == "verified"
                and checkpoint["metadata"]["file"] == expected_destination
                for checkpoint in checkpoints
            ):
                raise FileUndoPreparationError(
                    "File undo requires the verified destination checkpoint lineage"
                )
        for root_id in request.authority.root_ids:
            try:
                allowed = self._authority_validator(
                    reference=reference,
                    requester_kind=proposal.requester_kind,
                    requester_id=proposal.requester_id,
                    conversation_id=proposal.conversation_id,
                    project_id=root_id,
                ) is True
            except Exception as exc:
                raise FileUndoPreparationError(
                    f"File undo authority validation failed: {exc}"
                ) from exc
            if not allowed:
                raise FileUndoPreparationError("File undo authority was denied")
        undo_id = "undo:" + uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"herizon:{proposal.task_id}:{proposal.transaction_id}:{proposal.request_key}",
        ).hex
        undo = parse_file_undo_request({
            "schema_version": "herizon.files.undo/v1",
            "undo_id": undo_id,
            "transaction_id": proposal.transaction_id,
            "task_id": proposal.task_id,
            "request_key": proposal.request_key,
            "requester": {
                "kind": proposal.requester_kind,
                "id": proposal.requester_id,
            },
            "authority": {
                "reference": reference,
                "root_ids": list(request.authority.root_ids),
                "effect": "write_files",
            },
            "timeout_ms": proposal.timeout_ms,
        })
        try:
            record, admitted = self.store.prepare_file_undo(undo)
            current_task = self.store.get_task(proposal.task_id)
            if (
                record["state"] == "undo_prepared"
                and current_task["phase"] == "paused"
                and current_task["reconcile_required"] is True
            ):
                record = self.store.reauthorize_prepared_file_undo(
                    proposal.task_id, proposal.transaction_id, undo.digest
                )
            grant = None
            if record["state"] == "undo_prepared":
                grant = self.bindings.file_undo_execution_grant(
                    undo,
                    request,
                    applied_receipt,
                    issued_at=datetime.fromtimestamp(
                        float(record["undo_created_at"]), tz=timezone.utc
                    ),
                    move_mode=self.store.file_transaction_move_mode(
                        proposal.task_id, proposal.transaction_id
                    ),
                )
        except (BindingError, KeyError, PermissionError, TypeError, ValueError) as exc:
            raise FileUndoPreparationError(f"File undo preparation failed: {exc}") from exc
        return {
            "allowed": True,
            "admitted": admitted,
            "task": self.store.get_task(proposal.task_id),
            "transaction": record,
            "undo": undo.to_public_dict(),
            "undo_digest": undo.digest,
            "steps": self.store.file_transaction_undo_steps(
                proposal.task_id, proposal.transaction_id
            ),
            "execution_grant": grant,
        }


__all__ = [
    "FileUndoPreparationError",
    "FileUndoPreparationService",
    "FileUndoProposal",
    "UNDO_PROPOSAL_SCHEMA_VERSION",
    "parse_file_undo_proposal",
]
