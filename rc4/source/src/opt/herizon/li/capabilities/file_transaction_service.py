"""Server-issued preparation for recoverable registered-root file transactions."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import re
from typing import Any, Callable, Mapping, TYPE_CHECKING
import uuid

from li.capabilities.file_transaction_contracts import parse_file_transaction_request
from li.capabilities.windows_bindings import BindingError, WindowsBindingRegistry

if TYPE_CHECKING:
    from li.work_store import WorkStore


PROPOSAL_SCHEMA_VERSION = "herizon.file-transaction-proposal/v1"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_REQUEST_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}\Z")
_OPERATIONS = frozenset(("edit", "copy", "move", "rename"))
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_UNSIGNED = re.compile(r"(?:0|[1-9]\d{0,18})\Z")
AuthorityValidator = Callable[..., bool]


class FileTransactionPreparationError(ValueError):
    """Raised when a semantic proposal cannot become a durable transaction."""


def _object(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise FileTransactionPreparationError(f"{label} must be an object")
    return value


def _keys(value: Mapping[str, Any], expected: frozenset[str], label: str) -> None:
    if set(value) != expected:
        raise FileTransactionPreparationError(f"{label} fields are invalid")


def _id(value: Any, label: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise FileTransactionPreparationError(f"{label} must be a stable ID")
    return value


def _digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise FileTransactionPreparationError(f"{label} must be a lowercase SHA-256")
    return value


def _text(value: Any, label: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise FileTransactionPreparationError(f"{label} must contain 1-{maximum} characters")
    result = value.strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in result):
        raise FileTransactionPreparationError(f"{label} contains invalid characters")
    return result


def _edit_text(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise FileTransactionPreparationError(f"{label} must be UTF-8 text")
    if "\x00" in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise FileTransactionPreparationError(f"{label} contains invalid characters")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise FileTransactionPreparationError(f"{label} must be UTF-8 text") from exc
    if size > 1_000_000:
        raise FileTransactionPreparationError(f"{label} exceeds 1000000 UTF-8 bytes")
    return value


@dataclass(frozen=True)
class FileTransactionProposal:
    request_key: str
    objective: str
    requester_kind: str
    requester_id: str
    conversation_id: str
    source_selection_id: str
    source_snapshot: dict[str, object]
    operation: str
    destination_root_id: str | None
    destination_document_ref: str | None
    destination_policy: str | None
    edit: dict[str, str] | None
    timeout_ms: int


def parse_file_transaction_proposal(payload: Any) -> FileTransactionProposal:
    value = _object(payload, "File transaction proposal")
    proposal_fields = frozenset((
        "schema_version", "request_key", "objective", "requester", "conversation_id",
        "source", "operation", "destination", "edit", "timeout_ms",
    ))
    if set(value) not in {proposal_fields, proposal_fields - {"edit"}}:
        raise FileTransactionPreparationError("File transaction proposal fields are invalid")
    if value["schema_version"] != PROPOSAL_SCHEMA_VERSION:
        raise FileTransactionPreparationError("Unsupported file transaction proposal version")
    request_key = value["request_key"]
    if not isinstance(request_key, str) or _REQUEST_KEY.fullmatch(request_key) is None:
        raise FileTransactionPreparationError("File transaction request key is invalid")
    requester = _object(value["requester"], "File transaction requester")
    _keys(requester, frozenset(("kind", "id")), "File transaction requester")
    if requester["kind"] != "operator_ui" or requester["id"] != "desktop-main":
        raise FileTransactionPreparationError("File transactions require the trusted operator UI")
    source = _object(value["source"], "File transaction source")
    _keys(source, frozenset((
        "selection_id", "root_id", "root_binding_digest", "document_ref",
        "precondition", "selected_at",
    )), "File transaction source")
    precondition = _object(source["precondition"], "File transaction source precondition")
    _keys(precondition, frozenset((
        "sha256", "bytes", "mtime_ns", "file_identity",
    )), "File transaction source precondition")
    if not isinstance(precondition["sha256"], str) or _DIGEST.fullmatch(precondition["sha256"]) is None:
        raise FileTransactionPreparationError("Source SHA-256 is invalid")
    if isinstance(precondition["bytes"], bool) or not isinstance(precondition["bytes"], int):
        raise FileTransactionPreparationError("Source byte count is invalid")
    if not isinstance(precondition["mtime_ns"], str) or _UNSIGNED.fullmatch(precondition["mtime_ns"]) is None:
        raise FileTransactionPreparationError("Source mtime is invalid")
    operation = value["operation"]
    if operation not in _OPERATIONS:
        raise FileTransactionPreparationError(
            "This transaction slice supports edit, copy, move, and same-directory rename"
        )
    if operation == "edit":
        if value["destination"] is not None:
            raise FileTransactionPreparationError("Edit destination must be null")
        edit_value = _object(value.get("edit"), "File transaction edit")
        _keys(edit_value, frozenset(("encoding", "old", "new")), "File transaction edit")
        if edit_value["encoding"] != "utf-8":
            raise FileTransactionPreparationError("File transaction edit encoding must be utf-8")
        old = _edit_text(edit_value["old"], "File transaction edit old")
        new = _edit_text(edit_value["new"], "File transaction edit new")
        if old == new:
            raise FileTransactionPreparationError("File transaction edit must change content")
        if len(old.encode("utf-8")) != precondition["bytes"]:
            raise FileTransactionPreparationError("File transaction edit old bytes do not match source")
        if hashlib.sha256(old.encode("utf-8")).hexdigest() != precondition["sha256"]:
            raise FileTransactionPreparationError("File transaction edit old digest does not match source")
        destination_root_id = None
        destination_document_ref = None
        edit = {"encoding": "utf-8", "old": old, "new": new}
    else:
        if value.get("edit") is not None:
            raise FileTransactionPreparationError("Path transaction edit must be null")
        if not 0 <= precondition["bytes"] <= 1_048_576:
            raise FileTransactionPreparationError(
                "This transaction slice requires a source no larger than 1 MiB"
            )
        destination = _object(value["destination"], "File transaction destination")
        _keys(
            destination,
            frozenset(("root_id", "document_ref", "policy")),
            "File transaction destination",
        )
        if destination["policy"] not in {"refuse", "replace"}:
            raise FileTransactionPreparationError(
                "File transaction destination policy must be refuse or replace"
            )
        destination_root_id = _id(destination["root_id"], "Destination root ID")
        destination_document_ref = _text(
            destination["document_ref"], "Destination document reference", 500
        )
        edit = None
        destination_policy = destination["policy"]
    if operation == "edit":
        destination_policy = None
    timeout = value["timeout_ms"]
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 500 <= timeout <= 30_000:
        raise FileTransactionPreparationError("timeout_ms must be an integer from 500 to 30000")
    return FileTransactionProposal(
        request_key=request_key,
        objective=_text(value["objective"], "File transaction objective", 1000),
        requester_kind="operator_ui",
        requester_id="desktop-main",
        conversation_id=_id(value["conversation_id"], "Conversation ID"),
        source_selection_id=_id(source["selection_id"], "Source selection ID"),
        source_snapshot={
            "selection_id": _id(source["selection_id"], "Source selection ID"),
            "root_id": _id(source["root_id"], "Source root ID"),
            "root_binding_digest": _digest(
                source["root_binding_digest"], "Source root binding digest"
            ),
            "document_ref": _text(source["document_ref"], "Source document reference", 500),
            "precondition": {
                "sha256": precondition["sha256"],
                "bytes": precondition["bytes"],
                "mtime_ns": precondition["mtime_ns"],
                "file_identity": _id(precondition["file_identity"], "Source file identity"),
            },
            "selected_at": _text(source["selected_at"], "Source selected timestamp", 50),
        },
        operation=operation,
        destination_root_id=destination_root_id,
        destination_document_ref=destination_document_ref,
        destination_policy=destination_policy,
        edit=edit,
        timeout_ms=timeout,
    )


def _move_mode(context: Mapping[str, object]) -> str:
    identities = []
    for key in ("source_root", "destination_root"):
        identity = getattr(context.get(key), "file_identity", None)
        match = re.fullmatch(r"fs:([0-9a-f]+):[0-9a-f]+", identity or "")
        if match is None:
            raise FileTransactionPreparationError(
                "File transaction root volume identity is invalid"
            )
        identities.append(match.group(1))
    return "atomic" if identities[0] == identities[1] else "saga"


def _step_plan(
    operation: str, source_ref: str, destination_ref: str | None,
    move_mode: str | None = None, destination_policy: str | None = None,
) -> tuple[dict, ...]:
    if operation == "edit":
        kinds = (
            "validate_source", "checkpoint_source", "stage_edit",
            "park_source", "publish_edit", "remove_edit_backup",
            "verify_postimage",
        )
    elif operation == "copy":
        kinds = ("validate_source", "copy_stage")
        if destination_policy == "replace":
            kinds += (
                "validate_destination", "checkpoint_destination",
                "park_destination",
            )
        kinds += ("publish_destination", "verify_postimage")
    elif operation == "move":
        if move_mode == "atomic":
            kinds = ("validate_source", "checkpoint_source")
            if destination_policy == "replace":
                kinds += (
                    "validate_destination", "checkpoint_destination",
                    "park_destination",
                )
            kinds += ("rename_source", "verify_postimage")
        elif move_mode == "saga":
            kinds = (
                "validate_source", "checkpoint_source", "copy_stage",
            )
            if destination_policy == "replace":
                kinds += (
                    "validate_destination", "checkpoint_destination",
                    "park_destination",
                )
            kinds += ("publish_destination", "remove_source", "verify_postimage")
        else:
            raise FileTransactionPreparationError("File move mode is invalid")
    else:
        kinds = ("validate_source", "checkpoint_source")
        if destination_policy == "replace":
            kinds += (
                "validate_destination", "checkpoint_destination",
                "park_destination",
            )
        kinds += ("rename_source", "verify_postimage")
    return tuple({
        "kind": kind,
        "intent": {
            "operation": operation,
            "source_document_ref": source_ref,
            "destination_document_ref": destination_ref,
        },
    } for kind in kinds)


class FileTransactionPreparationService:
    """Bind one narrow semantic proposal to roots, durable steps, and a private grant."""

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

    def _authority_allowed(
        self, proposal: FileTransactionProposal, reference: str, root_id: str
    ) -> bool:
        try:
            return self._authority_validator(
                reference=reference,
                requester_kind=proposal.requester_kind,
                requester_id=proposal.requester_id,
                conversation_id=proposal.conversation_id,
                project_id=root_id,
            ) is True
        except Exception as exc:
            raise FileTransactionPreparationError(
                f"File transaction authority validation failed: {exc}"
            ) from exc

    def read_text(
        self,
        *,
        conversation_id: str,
        root_id: str,
        document_ref: str,
        authority_reference: str,
    ) -> dict[str, object]:
        conversation = _id(conversation_id, "Conversation ID")
        root = _id(root_id, "Root ID")
        reference = _id(authority_reference, "Authority reference")
        if not self.bindings.has_root(root):
            raise FileTransactionPreparationError("Text read root is not registered")
        try:
            allowed = self._authority_validator(
                reference=reference,
                requester_kind="operator_ui",
                requester_id="desktop-main",
                conversation_id=conversation,
                project_id=root,
            ) is True
        except Exception as exc:
            raise FileTransactionPreparationError(
                "Text read authority validation failed"
            ) from exc
        if not allowed:
            raise FileTransactionPreparationError("Text read authority was denied")
        try:
            return self.bindings.read_text(
                root_id=root, document_ref=document_ref
            )
        except BindingError as exc:
            raise FileTransactionPreparationError(
                f"Text read binding precondition failed: {exc}"
            ) from exc

    def prepare(
        self, payload: Mapping[str, Any], *, authority_reference: str
    ) -> dict[str, object]:
        proposal = parse_file_transaction_proposal(payload)
        reference = _id(authority_reference, "Authority reference")
        replay = self.store.file_transaction_replay(
            f"file-task:{proposal.request_key}", proposal.request_key
        )
        durable_request = None
        if replay is not None:
            replay_task, replay_transaction = replay
            request = replay_transaction["request"]
            source_snapshot = {
                key: proposal.source_snapshot[key]
                for key in ("selection_id", "root_id", "root_binding_digest", "document_ref", "precondition")
            }
            if (
                replay_task["objective"] != proposal.objective
                or replay_task["conversation_id"] != proposal.conversation_id
                or request["requester"] != {"kind": "operator_ui", "id": "desktop-main"}
                or request["operation"] != proposal.operation
                or request["source"] != source_snapshot
                or (request["destination"] is None) != (proposal.destination_root_id is None)
                or request["edit"] != proposal.edit
                or request["timeout_ms"] != proposal.timeout_ms
            ):
                raise FileTransactionPreparationError(
                    "File transaction request key is already bound to different work"
                )
            if replay_transaction["state"] != "prepared":
                return {
                    "allowed": True,
                    "admitted": False,
                    "task": replay_task,
                    "transaction": replay_transaction,
                    "steps": self.store.file_transaction_steps(
                        replay_task["id"], replay_transaction["transaction_id"]
                    ),
                    "execution_grant": None,
                }
            durable_request = parse_file_transaction_request(request)
            if proposal.destination_root_id is not None and (
                request["destination"]["root_id"] != proposal.destination_root_id
                or request["destination"]["document_ref"] != proposal.destination_document_ref.replace("\\", "/")
                or request["destination"]["policy"] != proposal.destination_policy
            ):
                raise FileTransactionPreparationError(
                    "File transaction request key is already bound to different work"
                )
        try:
            context = (
                self.bindings.remeasure_file_transaction_context(durable_request)
                if durable_request is not None
                else self.bindings.file_edit_context(
                    source_selection_id=proposal.source_selection_id,
                ) if proposal.operation == "edit"
                else self.bindings.file_transaction_context(
                    source_selection_id=proposal.source_selection_id,
                    destination_root_id=proposal.destination_root_id,
                    destination_document_ref=proposal.destination_document_ref,
                    destination_policy=proposal.destination_policy,
                )
            )
        except BindingError as exc:
            raise FileTransactionPreparationError(
                f"File transaction binding precondition failed: {exc}"
            ) from exc
        source = context["source"]
        source_root = context["source_root"]
        destination_root = context.get("destination_root")
        move_mode = _move_mode(context) if proposal.operation == "move" else None
        observed_source = source.to_public_dict()
        if any(
            observed_source[key] != proposal.source_snapshot[key]
            for key in (
                "selection_id", "root_id", "root_binding_digest",
                "document_ref", "precondition",
            )
        ):
            raise FileTransactionPreparationError(
                "File transaction source selection snapshot changed"
            )
        root_ids = (source.root_id,) if destination_root is None else (
            source.root_id, destination_root.root_id,
        )
        for root_id in dict.fromkeys(root_ids):
            if not self._authority_allowed(proposal, reference, root_id):
                raise FileTransactionPreparationError("File transaction authority was denied")
        task_request_key = f"file-task:{proposal.request_key}"
        try:
            task, _ = self.store.create_task_with_admission(
                request_key=task_request_key,
                objective=proposal.objective,
                root=str(source_root.native_path),
                project_id=source.root_id,
                conversation_id=proposal.conversation_id,
                route_hint="local",
                capabilities=("read", "write"),
                expected_artifacts=(),
                checks=(),
            )
            if destination_root is not None and destination_root.root_id != source.root_id:
                self.store.authorize_task_root(task["id"], destination_root.root_id)
            transaction_id = "transaction:" + uuid.uuid5(
                uuid.NAMESPACE_URL, f"herizon:{task['id']}:{proposal.request_key}"
            ).hex
            transaction = self.bindings.build_file_transaction(
                task_id=task["id"],
                transaction_id=transaction_id,
                request_key=proposal.request_key,
                requester_kind=proposal.requester_kind,
                requester_id=proposal.requester_id,
                authority_reference=reference,
                operation=proposal.operation,
                context={**context, "edit": proposal.edit},
                timeout_ms=proposal.timeout_ms,
            )
            record, admitted = self.store.prepare_file_transaction(transaction)
            steps, _ = self.store.plan_file_transaction_steps(
                task["id"], transaction.transaction_id, transaction.digest,
                _step_plan(
                    proposal.operation,
                    transaction.source.document_ref,
                    None if transaction.destination is None else transaction.destination.document_ref,
                    move_mode,
                    proposal.destination_policy,
                ),
            )
            current_task = self.store.get_task(task["id"])
            if (
                record["state"] == "prepared"
                and current_task["phase"] == "paused"
                and current_task["reconcile_required"] is True
            ):
                record = self.store.reauthorize_prepared_file_transaction(
                    task["id"], transaction.transaction_id, transaction.digest
                )
        except (BindingError, KeyError, TypeError, ValueError) as exc:
            raise FileTransactionPreparationError(
                f"File transaction request key is already bound to different work: {exc}"
                if "already bound" in str(exc).lower()
                else f"File transaction preparation failed: {exc}"
            ) from exc
        grant = None
        if record["state"] == "prepared":
            grant = self.bindings.file_transaction_execution_grant(
                transaction,
                context,
                issued_at=datetime.fromtimestamp(float(record["created_at"]), tz=timezone.utc),
            )
        return {
            "allowed": True,
            "admitted": admitted,
            "task": self.store.get_task(task["id"]),
            "transaction": record,
            "steps": steps,
            "execution_grant": grant,
        }


__all__ = [
    "FileTransactionPreparationError",
    "FileTransactionPreparationService",
    "FileTransactionProposal",
    "PROPOSAL_SCHEMA_VERSION",
    "parse_file_transaction_proposal",
]
