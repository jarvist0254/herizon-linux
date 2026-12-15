"""Strict contracts for recoverable, registered-root file mutations."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import PurePosixPath
import re
from typing import Any, Mapping


TRANSACTION_SCHEMA_VERSION = "herizon.files.transaction/v1"
UNDO_SCHEMA_VERSION = "herizon.files.undo/v1"
UNDO_RECEIPT_SCHEMA_VERSION = "herizon.files.undo-receipt/v1"
UNDO_STEP_RECEIPT_SCHEMA_VERSION = "herizon.files.undo-step-receipt/v1"
RECEIPT_SCHEMA_VERSION = "herizon.files.receipt/v1"
STEP_RECEIPT_SCHEMA_VERSION = "herizon.files.step-receipt/v1"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_UNSIGNED = re.compile(r"(?:0|[1-9]\d{0,18})\Z")
_WINDOWS_INVALID = frozenset('<>:"|?*')
_WINDOWS_RESERVED = frozenset((
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
))
_OPERATIONS = frozenset(("edit", "copy", "move", "rename"))
_REQUESTERS = frozenset(("operator_ui", "main_model", "team_member"))


class FileTransactionContractError(ValueError):
    """Raised when a file transaction payload is not exact and safe."""


def _object(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise FileTransactionContractError(f"{label} must be an object")
    return value


def _keys(value: Mapping[str, Any], expected: frozenset[str], label: str) -> None:
    if set(value) != expected:
        raise FileTransactionContractError(f"{label} fields are invalid")


def _text(value: Any, label: str, maximum: int) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise FileTransactionContractError(f"{label} must contain 1-{maximum} characters")
    if any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise FileTransactionContractError(f"{label} contains invalid characters")
    return value


def _id(value: Any, label: str) -> str:
    result = _text(value, label, 128)
    if _ID.fullmatch(result) is None:
        raise FileTransactionContractError(f"{label} must be a stable ID")
    return result


def _digest(value: Any, label: str) -> str:
    result = _text(value, label, 64)
    if _DIGEST.fullmatch(result) is None:
        raise FileTransactionContractError(f"{label} must be a lowercase SHA-256")
    return result


def _integer(value: Any, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise FileTransactionContractError(
            f"{label} must be an integer from {minimum} to {maximum}"
        )
    return value


def _document_ref(value: Any, label: str) -> str:
    result = _text(value, label, 500).replace("\\", "/")
    parts = result.split("/")
    invalid = any(
        part in {"", ".", ".."}
        or part != part.rstrip(" .")
        or any(character in _WINDOWS_INVALID for character in part)
        or part.rstrip(" .").split(".", 1)[0].upper() in _WINDOWS_RESERVED
        for part in parts
    )
    if result.startswith("/") or re.match(r"^[A-Za-z]:", result) or invalid:
        raise FileTransactionContractError(
            f"{label} must be a clean registered-root-relative path"
        )
    return result


def _canonical(value: Mapping[str, Any]) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
    )


def _edit_text(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        raise FileTransactionContractError(f"{label} must contain text")
    if "\x00" in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise FileTransactionContractError(f"{label} contains invalid characters")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise FileTransactionContractError(f"{label} is not valid UTF-8 text") from exc
    if size > 1_000_000:
        raise FileTransactionContractError(f"{label} exceeds 1000000 UTF-8 bytes")
    return value


@dataclass(frozen=True)
class TransactionRequester:
    kind: str
    id: str

    def to_public_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "id": self.id}


@dataclass(frozen=True)
class TransactionAuthority:
    reference: str
    root_ids: tuple[str, ...]
    effect: str

    def to_public_dict(self) -> dict[str, object]:
        return {
            "reference": self.reference,
            "root_ids": list(self.root_ids),
            "effect": self.effect,
        }


@dataclass(frozen=True)
class FilePrecondition:
    sha256: str
    bytes: int
    mtime_ns: str
    file_identity: str

    def to_public_dict(self) -> dict[str, object]:
        return {
            "sha256": self.sha256,
            "bytes": self.bytes,
            "mtime_ns": self.mtime_ns,
            "file_identity": self.file_identity,
        }


def _same_file_content(
    observed: FilePrecondition | None, expected: FilePrecondition
) -> bool:
    return (
        observed is not None
        and observed.sha256 == expected.sha256
        and observed.bytes == expected.bytes
    )


@dataclass(frozen=True)
class FileSource:
    root_id: str
    root_binding_digest: str
    document_ref: str
    selection_id: str
    precondition: FilePrecondition

    def to_public_dict(self) -> dict[str, object]:
        return {
            "root_id": self.root_id,
            "root_binding_digest": self.root_binding_digest,
            "document_ref": self.document_ref,
            "selection_id": self.selection_id,
            "precondition": self.precondition.to_public_dict(),
        }


@dataclass(frozen=True)
class DestinationPrecondition:
    kind: str
    file: FilePrecondition | None = None

    def to_public_dict(self) -> dict[str, object]:
        if self.kind == "absent":
            return {"kind": "absent"}
        return {"kind": "present", "file": self.file.to_public_dict()}


@dataclass(frozen=True)
class FileDestination:
    root_id: str
    root_binding_digest: str
    document_ref: str
    policy: str
    precondition: DestinationPrecondition

    def to_public_dict(self) -> dict[str, object]:
        return {
            "root_id": self.root_id,
            "root_binding_digest": self.root_binding_digest,
            "document_ref": self.document_ref,
            "policy": self.policy,
            "precondition": self.precondition.to_public_dict(),
        }


@dataclass(frozen=True)
class FileEdit:
    encoding: str
    old: str
    new: str

    def to_public_dict(self) -> dict[str, str]:
        return {"encoding": self.encoding, "old": self.old, "new": self.new}


@dataclass(frozen=True)
class FileTransactionRequest:
    schema_version: str
    transaction_id: str
    task_id: str
    request_key: str
    capability_id: str
    requester: TransactionRequester
    authority: TransactionAuthority
    operation: str
    source: FileSource
    destination: FileDestination | None
    edit: FileEdit | None
    timeout_ms: int

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "transaction_id": self.transaction_id,
            "task_id": self.task_id,
            "request_key": self.request_key,
            "capability_id": self.capability_id,
            "requester": self.requester.to_public_dict(),
            "authority": self.authority.to_public_dict(),
            "operation": self.operation,
            "source": self.source.to_public_dict(),
            "destination": (
                self.destination.to_public_dict() if self.destination is not None else None
            ),
            "edit": self.edit.to_public_dict() if self.edit is not None else None,
            "timeout_ms": self.timeout_ms,
        }

    @property
    def digest(self) -> str:
        return hashlib.sha256(_canonical(self.to_public_dict()).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FileUndoRequest:
    schema_version: str
    undo_id: str
    transaction_id: str
    task_id: str
    request_key: str
    requester: TransactionRequester
    authority: TransactionAuthority
    timeout_ms: int

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "undo_id": self.undo_id,
            "transaction_id": self.transaction_id,
            "task_id": self.task_id,
            "request_key": self.request_key,
            "requester": self.requester.to_public_dict(),
            "authority": self.authority.to_public_dict(),
            "timeout_ms": self.timeout_ms,
        }

    @property
    def digest(self) -> str:
        return hashlib.sha256(_canonical(self.to_public_dict()).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FileTransactionReceipt:
    schema_version: str
    transaction_id: str
    task_id: str
    request_digest: str
    capability_id: str
    effect_state: str
    operation: str
    source_postcondition: FilePrecondition | None
    destination_postcondition: FilePrecondition | None
    verification: str
    error_code: str | None

    @property
    def task_phase(self) -> str:
        if self.effect_state == "applied":
            return "completed"
        if self.effect_state == "uncertain":
            return "partial"
        return "failed"

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "transaction_id": self.transaction_id,
            "task_id": self.task_id,
            "request_digest": self.request_digest,
            "capability_id": self.capability_id,
            "effect_state": self.effect_state,
            "operation": self.operation,
            "source_postcondition": (
                self.source_postcondition.to_public_dict()
                if self.source_postcondition is not None else None
            ),
            "destination_postcondition": (
                self.destination_postcondition.to_public_dict()
                if self.destination_postcondition is not None else None
            ),
            "verification": self.verification,
            "error_code": self.error_code,
        }


@dataclass(frozen=True)
class FileUndoReceipt:
    schema_version: str
    undo_id: str
    transaction_id: str
    task_id: str
    undo_digest: str
    effect_state: str
    source_postcondition: FilePrecondition | None
    destination_postcondition: FilePrecondition | None
    verification: str
    error_code: str | None

    @property
    def task_phase(self) -> str:
        if self.effect_state == "undone":
            return "completed"
        if self.effect_state in {"undo_conflict", "uncertain"}:
            return "partial"
        return "failed"

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "undo_id": self.undo_id,
            "transaction_id": self.transaction_id,
            "task_id": self.task_id,
            "undo_digest": self.undo_digest,
            "effect_state": self.effect_state,
            "source_postcondition": (
                self.source_postcondition.to_public_dict()
                if self.source_postcondition is not None else None
            ),
            "destination_postcondition": (
                self.destination_postcondition.to_public_dict()
                if self.destination_postcondition is not None else None
            ),
            "verification": self.verification,
            "error_code": self.error_code,
        }


def _requester(value: Any) -> TransactionRequester:
    item = _object(value, "requester")
    _keys(item, frozenset(("kind", "id")), "requester")
    kind = _text(item["kind"], "requester.kind", 32)
    if kind not in _REQUESTERS:
        raise FileTransactionContractError("requester.kind is unsupported")
    return TransactionRequester(kind=kind, id=_id(item["id"], "requester.id"))


def _authority(value: Any) -> TransactionAuthority:
    item = _object(value, "authority")
    _keys(item, frozenset(("reference", "root_ids", "effect")), "authority")
    if item["effect"] != "write_files":
        raise FileTransactionContractError("authority.effect must be write_files")
    roots = item["root_ids"]
    if not isinstance(roots, list) or not 1 <= len(roots) <= 4:
        raise FileTransactionContractError("authority.root_ids must contain 1-4 roots")
    root_ids = tuple(_id(root, "authority.root_ids item") for root in roots)
    if len(set(root_ids)) != len(root_ids):
        raise FileTransactionContractError("authority.root_ids must be unique")
    return TransactionAuthority(
        reference=_id(item["reference"], "authority.reference"),
        root_ids=root_ids,
        effect="write_files",
    )


def _precondition(value: Any, label: str) -> FilePrecondition:
    item = _object(value, label)
    _keys(item, frozenset(("sha256", "bytes", "mtime_ns", "file_identity")), label)
    mtime = _text(item["mtime_ns"], f"{label}.mtime_ns", 20)
    if _UNSIGNED.fullmatch(mtime) is None or int(mtime) > 9_223_372_036_854_775_807:
        raise FileTransactionContractError(f"{label}.mtime_ns is invalid")
    return FilePrecondition(
        sha256=_digest(item["sha256"], f"{label}.sha256"),
        bytes=_integer(item["bytes"], f"{label}.bytes", 0, 1_000_000_000),
        mtime_ns=mtime,
        file_identity=_id(item["file_identity"], f"{label}.file_identity"),
    )


def parse_file_transaction_request(payload: Any) -> FileTransactionRequest:
    value = _object(payload, "file transaction")
    _keys(value, frozenset((
        "schema_version", "transaction_id", "task_id", "request_key", "capability_id",
        "requester", "authority", "operation", "source", "destination", "edit",
        "timeout_ms",
    )), "file transaction")
    if value["schema_version"] != TRANSACTION_SCHEMA_VERSION:
        raise FileTransactionContractError("unsupported file transaction schema")
    if value["capability_id"] != "files.transaction":
        raise FileTransactionContractError("unsupported file transaction capability")
    operation = _text(value["operation"], "operation", 16)
    if operation not in _OPERATIONS:
        raise FileTransactionContractError("file transaction operation is unsupported")
    requester = _requester(value["requester"])
    authority = _authority(value["authority"])
    source_value = _object(value["source"], "source")
    _keys(
        source_value,
        frozenset((
            "root_id", "root_binding_digest", "document_ref", "selection_id", "precondition",
        )),
        "source",
    )
    source = FileSource(
        root_id=_id(source_value["root_id"], "source.root_id"),
        root_binding_digest=_digest(
            source_value["root_binding_digest"], "source.root_binding_digest"
        ),
        document_ref=_document_ref(source_value["document_ref"], "source.document_ref"),
        selection_id=_id(source_value["selection_id"], "source.selection_id"),
        precondition=_precondition(source_value["precondition"], "source.precondition"),
    )
    if source.root_id not in authority.root_ids:
        raise FileTransactionContractError("source root is not authorized")
    if operation == "edit":
        if value["destination"] is not None:
            raise FileTransactionContractError("edit destination must be null")
        edit_value = _object(value["edit"], "edit")
        _keys(edit_value, frozenset(("encoding", "old", "new")), "edit")
        if edit_value["encoding"] != "utf-8":
            raise FileTransactionContractError("edit.encoding must be utf-8")
        old = _edit_text(edit_value["old"], "edit.old", allow_empty=True)
        new = _edit_text(edit_value["new"], "edit.new", allow_empty=True)
        if old == new:
            raise FileTransactionContractError("edit must change content")
        old_bytes = old.encode("utf-8")
        if (
            source.precondition.sha256 != hashlib.sha256(old_bytes).hexdigest()
            or source.precondition.bytes != len(old_bytes)
        ):
            raise FileTransactionContractError(
                "edit.old does not match the selected source bytes"
            )
        edit = FileEdit(encoding="utf-8", old=old, new=new)
        destination = None
    else:
        if value["edit"] is not None:
            raise FileTransactionContractError("path operation edit must be null")
        destination_value = _object(value["destination"], "destination")
        _keys(
            destination_value,
            frozenset((
                "root_id", "root_binding_digest", "document_ref", "policy", "precondition",
            )),
            "destination",
        )
        document_ref = _document_ref(
            destination_value["document_ref"], "destination.document_ref"
        )
        destination_root_id = _id(destination_value["root_id"], "destination.root_id")
        destination_root_binding_digest = _digest(
            destination_value["root_binding_digest"], "destination.root_binding_digest"
        )
        if destination_root_id not in authority.root_ids:
            raise FileTransactionContractError("destination root is not authorized")
        if (
            destination_root_id == source.root_id
            and document_ref.casefold() == source.document_ref.casefold()
        ):
            raise FileTransactionContractError("source and destination must be different")
        policy = destination_value["policy"]
        if policy not in {"refuse", "replace"}:
            raise FileTransactionContractError("destination.policy is invalid")
        precondition_value = _object(
            destination_value["precondition"], "destination.precondition"
        )
        if policy == "refuse":
            _keys(precondition_value, frozenset(("kind",)), "destination.precondition")
            if precondition_value["kind"] != "absent":
                raise FileTransactionContractError(
                    "refuse destination precondition must require absence"
                )
            destination_precondition = DestinationPrecondition(kind="absent")
        else:
            _keys(
                precondition_value,
                frozenset(("kind", "file")),
                "destination.precondition",
            )
            if precondition_value["kind"] != "present":
                raise FileTransactionContractError(
                    "replace destination requires a present precondition"
                )
            destination_precondition = DestinationPrecondition(
                kind="present",
                file=_precondition(
                    precondition_value["file"], "destination.precondition.file"
                ),
            )
            if destination_precondition.file.bytes > 1_048_576:
                raise FileTransactionContractError(
                    "replace destination exceeds the 1 MiB checkpoint bound"
                )
        if operation == "rename" and (
            destination_root_id != source.root_id
            or PurePosixPath(document_ref).parent
            != PurePosixPath(source.document_ref).parent
        ):
            raise FileTransactionContractError(
                "rename source and destination must have the same root and same parent"
            )
        destination = FileDestination(
            root_id=destination_root_id,
            root_binding_digest=destination_root_binding_digest,
            document_ref=document_ref,
            policy=policy,
            precondition=destination_precondition,
        )
        edit = None
    return FileTransactionRequest(
        schema_version=TRANSACTION_SCHEMA_VERSION,
        transaction_id=_id(value["transaction_id"], "transaction_id"),
        task_id=_id(value["task_id"], "task_id"),
        request_key=_id(value["request_key"], "request_key"),
        capability_id="files.transaction",
        requester=requester,
        authority=authority,
        operation=operation,
        source=source,
        destination=destination,
        edit=edit,
        timeout_ms=_integer(value["timeout_ms"], "timeout_ms", 500, 30_000),
    )


def parse_file_undo_request(payload: Any) -> FileUndoRequest:
    value = _object(payload, "file undo")
    _keys(value, frozenset((
        "schema_version", "undo_id", "transaction_id", "task_id", "request_key",
        "requester", "authority", "timeout_ms",
    )), "file undo")
    if value["schema_version"] != UNDO_SCHEMA_VERSION:
        raise FileTransactionContractError("unsupported file undo schema")
    return FileUndoRequest(
        schema_version=UNDO_SCHEMA_VERSION,
        undo_id=_id(value["undo_id"], "undo_id"),
        transaction_id=_id(value["transaction_id"], "transaction_id"),
        task_id=_id(value["task_id"], "task_id"),
        request_key=_id(value["request_key"], "request_key"),
        requester=_requester(value["requester"]),
        authority=_authority(value["authority"]),
        timeout_ms=_integer(value["timeout_ms"], "timeout_ms", 500, 30_000),
    )


def parse_file_undo_receipt(
    payload: Any,
    undo: FileUndoRequest | None = None,
    transaction: FileTransactionRequest | None = None,
) -> FileUndoReceipt:
    if not isinstance(undo, FileUndoRequest) or not isinstance(
        transaction, FileTransactionRequest
    ):
        raise FileTransactionContractError(
            "file undo receipt verification requires its authorized requests"
        )
    value = _object(payload, "file undo receipt")
    _keys(value, frozenset((
        "schema_version", "undo_id", "transaction_id", "task_id", "undo_digest",
        "effect_state", "source_postcondition", "destination_postcondition",
        "verification", "error_code",
    )), "file undo receipt")
    if value["schema_version"] != UNDO_RECEIPT_SCHEMA_VERSION:
        raise FileTransactionContractError("unsupported file undo receipt schema")
    undo_id = _id(value["undo_id"], "undo_id")
    transaction_id = _id(value["transaction_id"], "transaction_id")
    task_id = _id(value["task_id"], "task_id")
    undo_digest = _digest(value["undo_digest"], "undo_digest")
    if (
        undo_id != undo.undo_id
        or transaction_id != undo.transaction_id
        or transaction_id != transaction.transaction_id
        or task_id != undo.task_id
        or task_id != transaction.task_id
        or undo_digest != undo.digest
    ):
        raise FileTransactionContractError("file undo receipt lineage does not match")
    effect_state = value["effect_state"]
    expected_verification = {
        "undone": "PASS",
        "undo_conflict": "CONFLICT",
        "failed": "FAIL",
        "uncertain": "UNCERTAIN",
    }.get(effect_state)
    if expected_verification is None or value["verification"] != expected_verification:
        raise FileTransactionContractError("undo verification does not match effect state")
    source_post = (
        None if value["source_postcondition"] is None
        else _precondition(value["source_postcondition"], "source_postcondition")
    )
    destination_post = (
        None if value["destination_postcondition"] is None
        else _precondition(value["destination_postcondition"], "destination_postcondition")
    )
    if effect_state == "undone":
        if value["error_code"] is not None:
            raise FileTransactionContractError("undone receipt cannot contain an error code")
        expected_destination = (
            transaction.destination.precondition.file
            if transaction.destination is not None
            and transaction.destination.policy == "replace"
            else None
        )
        source_restored = source_post == transaction.source.precondition
        if transaction.operation == "copy":
            source_restored = True
        if transaction.operation in {"edit", "move"}:
            source_restored = _same_file_content(
                source_post, transaction.source.precondition
            )
        if not source_restored or destination_post != expected_destination:
            raise FileTransactionContractError(
                "undo did not restore exact source and destination preimages"
            )
        error_code = None
    else:
        error_code = _id(value["error_code"], "error_code")
    return FileUndoReceipt(
        schema_version=UNDO_RECEIPT_SCHEMA_VERSION,
        undo_id=undo_id,
        transaction_id=transaction_id,
        task_id=task_id,
        undo_digest=undo_digest,
        effect_state=effect_state,
        source_postcondition=source_post,
        destination_postcondition=destination_post,
        verification=expected_verification,
        error_code=error_code,
    )


def parse_file_undo_step_receipt(
    payload: Any,
    undo: FileUndoRequest | None,
    transaction: FileTransactionRequest | None,
    applied_receipt: FileTransactionReceipt | None,
    *,
    ordinal: int,
    step_kind: str,
) -> dict[str, object]:
    if not all((
        isinstance(undo, FileUndoRequest),
        isinstance(transaction, FileTransactionRequest),
        isinstance(applied_receipt, FileTransactionReceipt),
    )):
        raise FileTransactionContractError(
            "file undo step receipt requires its authorized lineage"
        )
    value = _object(payload, "file undo step receipt")
    _keys(value, frozenset((
        "schema_version", "undo_id", "transaction_id", "task_id", "undo_digest",
        "ordinal", "step_kind", "verification", "evidence",
    )), "file undo step receipt")
    if value["schema_version"] != UNDO_STEP_RECEIPT_SCHEMA_VERSION:
        raise FileTransactionContractError("unsupported file undo step receipt schema")
    parsed_ordinal = _integer(value["ordinal"], "ordinal", 0, 15)
    parsed_kind = _id(value["step_kind"], "step_kind")
    if (
        _id(value["undo_id"], "undo_id") != undo.undo_id
        or _id(value["transaction_id"], "transaction_id") != transaction.transaction_id
        or _id(value["task_id"], "task_id") != transaction.task_id
        or _digest(value["undo_digest"], "undo_digest") != undo.digest
        or parsed_ordinal != ordinal
        or parsed_kind != step_kind
    ):
        raise FileTransactionContractError("file undo step receipt lineage does not match")
    verification = value["verification"]
    if verification not in {"CONFIRMED", "CONFLICT"}:
        raise FileTransactionContractError(
            "undo step verification must be CONFIRMED or CONFLICT"
        )
    evidence = _object(value["evidence"], "undo step evidence")
    is_replace = (
        transaction.operation in {"copy", "move", "rename"}
        and transaction.destination is not None
        and transaction.destination.policy == "replace"
    )
    if is_replace:
        replace_kinds = {
            "validate_owned_postimage", "restore_source", "stage_source_restore",
            "publish_source_restore", "park_owned_destination",
            "restore_destination", "remove_undo_quarantine", "verify_restored",
        }
        if parsed_kind not in replace_kinds:
            raise FileTransactionContractError(
                f"{parsed_kind} is invalid for a replace undo"
            )
        expected_keys = frozenset((
            "source", "destination", "staged", "backup", "quarantine",
        )) if parsed_kind == "stage_source_restore" else frozenset((
            "source", "destination", "backup", "quarantine",
        ))
        _keys(evidence, expected_keys, "undo step evidence")
        parsed = {
            key: None if evidence[key] is None else _precondition(
                evidence[key], f"undo step evidence.{key}"
            )
            for key in expected_keys
        }
        source = parsed["source"]
        destination = parsed["destination"]
        backup = parsed["backup"]
        quarantine = parsed["quarantine"]
        staged = parsed.get("staged")
        original = transaction.source.precondition
        destination_original = transaction.destination.precondition.file
        applied_source = applied_receipt.source_postcondition
        applied_destination = applied_receipt.destination_postcondition
        owns_postimage = (
            (source is not None if transaction.operation == "copy" else source == applied_source)
            and destination == applied_destination
            and backup == destination_original
            and quarantine is None
        )
        if parsed_kind == "validate_owned_postimage":
            if verification == "CONFIRMED" and not owns_postimage:
                raise FileTransactionContractError(
                    "confirmed replace undo target does not match its owned artifacts"
                )
            if verification == "CONFLICT" and owns_postimage:
                raise FileTransactionContractError(
                    "replace undo conflict still matches its owned artifacts"
                )
        else:
            if verification != "CONFIRMED":
                raise FileTransactionContractError(
                    "undo mutation and verification steps must be CONFIRMED"
                )
            restored_exact = source == original
            restored_content = _same_file_content(source, original)
            destination_post = (
                destination is not None
                and _same_file_content(destination, original)
            )
            valid = False
            if parsed_kind == "restore_source":
                valid = (
                    transaction.operation in {"move", "rename"}
                    and restored_exact and destination is None
                    and backup == destination_original and quarantine is None
                )
            elif parsed_kind == "stage_source_restore":
                valid = (
                    transaction.operation == "move"
                    and source is None and destination == applied_destination
                    and _same_file_content(staged, original)
                    and backup == destination_original and quarantine is None
                )
            elif parsed_kind == "publish_source_restore":
                valid = (
                    transaction.operation == "move" and restored_content
                    and destination == applied_destination
                    and backup == destination_original and quarantine is None
                )
            elif parsed_kind == "park_owned_destination":
                source_ok = source is not None if transaction.operation == "copy" else restored_content
                valid = (
                    source_ok and destination is None
                    and backup == destination_original
                    and quarantine == applied_destination
                )
            elif parsed_kind == "restore_destination":
                source_ok = original == source if transaction.operation in {"copy", "rename"} else restored_content
                valid = (
                    source_ok and destination == destination_original
                    and backup is None and (
                        quarantine == applied_destination
                        if transaction.operation in {"copy", "move"}
                        and not restored_exact
                        else quarantine is None
                    )
                )
                if transaction.operation == "copy":
                    valid = (
                        source is not None and destination == destination_original
                        and backup is None and quarantine == applied_destination
                    )
                elif transaction.operation == "move" and quarantine is not None:
                    valid = (
                        restored_content and destination == destination_original
                        and backup is None and quarantine == applied_destination
                    )
                elif transaction.operation in {"move", "rename"}:
                    valid = (
                        restored_exact and destination == destination_original
                        and backup is None and quarantine is None
                    )
            elif parsed_kind in {"remove_undo_quarantine", "verify_restored"}:
                source_ok = (
                    source is not None if transaction.operation == "copy"
                    else source == original if transaction.operation == "rename"
                    else restored_content
                )
                valid = (
                    source_ok and destination == destination_original
                    and backup is None and quarantine is None
                )
            if not valid:
                if parsed_kind == "restore_destination":
                    raise FileTransactionContractError(
                        "restore_destination did not restore the exact destination preimage"
                    )
                raise FileTransactionContractError(
                    f"{parsed_kind} did not preserve the exact replace recovery state"
                )
        normalized_evidence = {
            key: None if parsed[key] is None else parsed[key].to_public_dict()
            for key in expected_keys
        }
        return {
            "schema_version": UNDO_STEP_RECEIPT_SCHEMA_VERSION,
            "undo_id": undo.undo_id,
            "transaction_id": transaction.transaction_id,
            "task_id": transaction.task_id,
            "undo_digest": undo.digest,
            "ordinal": parsed_ordinal,
            "step_kind": parsed_kind,
            "verification": verification,
            "evidence": normalized_evidence,
        }
    edit_kinds = {
        "validate_owned_postimage", "stage_checkpoint_restore",
        "park_edit_postimage", "publish_checkpoint_restore",
        "remove_undo_backup", "verify_restored",
    }
    is_edit_step = transaction.operation == "edit" and parsed_kind in edit_kinds
    evidence_keys = (
        frozenset(("source", "staged", "backup")) if is_edit_step
        else frozenset(("source", "destination", "staged"))
        if parsed_kind == "stage_source_restore"
        else frozenset(("source", "destination"))
    )
    _keys(evidence, evidence_keys, "undo step evidence")
    source = None if evidence["source"] is None else _precondition(
        evidence["source"], "undo step evidence.source"
    )
    destination = None if is_edit_step or evidence["destination"] is None else _precondition(
        evidence["destination"], "undo step evidence.destination"
    )
    staged = None
    backup = None
    if parsed_kind == "stage_source_restore":
        staged = _precondition(evidence["staged"], "undo step evidence.staged")
    elif is_edit_step:
        staged = None if evidence["staged"] is None else _precondition(
            evidence["staged"], "undo step evidence.staged"
        )
        backup = None if evidence["backup"] is None else _precondition(
            evidence["backup"], "undo step evidence.backup"
        )
    if parsed_kind == "validate_owned_postimage":
        matches_owned_postimage = (
            source == applied_receipt.source_postcondition
            and staged is None and backup is None
        ) if transaction.operation == "edit" else (
            destination == applied_receipt.destination_postcondition
            and (transaction.operation == "copy" or source == applied_receipt.source_postcondition)
        )
        if verification == "CONFIRMED" and not matches_owned_postimage:
            raise FileTransactionContractError(
                "confirmed undo target does not match the owned postimage"
            )
        if verification == "CONFLICT" and matches_owned_postimage:
            raise FileTransactionContractError(
                "undo conflict receipt still matches the owned postimage"
            )
    elif parsed_kind in {
        "stage_checkpoint_restore", "park_edit_postimage",
        "publish_checkpoint_restore", "remove_undo_backup",
        "remove_destination", "restore_source",
        "restore_destination", "stage_source_restore", "publish_source_restore",
        "remove_owned_destination", "verify_restored",
    }:
        if verification != "CONFIRMED":
            raise FileTransactionContractError(
                "undo mutation and verification steps must be CONFIRMED"
            )
        original = transaction.source.precondition
        expected_destination = (
            transaction.destination.precondition.file
            if transaction.destination is not None
            and transaction.destination.policy == "replace"
            else None
        )
        valid_kind = {
            "stage_checkpoint_restore": transaction.operation == "edit",
            "park_edit_postimage": transaction.operation == "edit",
            "publish_checkpoint_restore": transaction.operation == "edit",
            "remove_undo_backup": transaction.operation == "edit",
            "remove_destination": (
                transaction.operation == "copy"
                and transaction.destination is not None
                and transaction.destination.policy == "refuse"
            ),
            "restore_source": transaction.operation in {"move", "rename"},
            "stage_source_restore": (
                transaction.operation == "move"
                and transaction.destination is not None
                and transaction.destination.policy == "refuse"
            ),
            "publish_source_restore": (
                transaction.operation == "move"
                and transaction.destination is not None
                and transaction.destination.policy == "refuse"
            ),
            "remove_owned_destination": (
                transaction.operation == "move"
                and transaction.destination is not None
                and transaction.destination.policy == "refuse"
            ),
            "restore_destination": (
                transaction.operation in {"copy", "move", "rename"}
                and expected_destination is not None
            ),
            "verify_restored": True,
        }[parsed_kind]
        if not valid_kind:
            raise FileTransactionContractError(
                f"{parsed_kind} is invalid for this operation and destination policy"
            )
        if parsed_kind == "restore_source":
            expected_step_destination = None
        elif parsed_kind in {"stage_source_restore", "publish_source_restore"}:
            expected_step_destination = applied_receipt.destination_postcondition
        else:
            expected_step_destination = expected_destination
        if transaction.operation == "edit":
            applied_source = applied_receipt.source_postcondition
            valid_evidence = {
                "stage_checkpoint_restore": (
                    source == applied_source and _same_file_content(staged, original)
                    and backup is None
                ),
                "park_edit_postimage": (
                    source is None and _same_file_content(staged, original)
                    and backup == applied_source
                ),
                "publish_checkpoint_restore": (
                    _same_file_content(source, original) and staged is None
                    and backup == applied_source
                ),
                "remove_undo_backup": (
                    _same_file_content(source, original) and staged is None
                    and backup is None
                ),
                "verify_restored": (
                    _same_file_content(source, original) and staged is None
                    and backup is None
                ),
            }[parsed_kind]
        elif parsed_kind == "stage_source_restore":
            valid_evidence = (
                source == applied_receipt.source_postcondition
                and destination == expected_step_destination
                and _same_file_content(staged, original)
            )
        elif transaction.operation == "move" and parsed_kind in {
            "publish_source_restore", "remove_owned_destination", "verify_restored",
        }:
            valid_evidence = (
                _same_file_content(source, original)
                and destination == expected_step_destination
            )
        elif transaction.operation == "copy" and parsed_kind in {
            "remove_destination", "verify_restored",
        }:
            valid_evidence = destination == expected_step_destination
        else:
            valid_evidence = source == original and destination == expected_step_destination
        if not valid_evidence:
            if parsed_kind == "restore_destination":
                raise FileTransactionContractError(
                    "restore_destination did not restore the exact destination preimage"
                )
            if transaction.operation == "move" and parsed_kind in {
                "stage_source_restore", "publish_source_restore",
                "remove_owned_destination", "verify_restored",
            }:
                raise FileTransactionContractError(
                    "move undo step did not preserve exact source content"
                )
            raise FileTransactionContractError(
                "undo step did not restore exact source and destination preimages"
            )
    else:
        raise FileTransactionContractError("unsupported file undo step kind")
    normalized_evidence = {
        "source": None if source is None else source.to_public_dict(),
    }
    if is_edit_step:
        normalized_evidence.update({
            "staged": None if staged is None else staged.to_public_dict(),
            "backup": None if backup is None else backup.to_public_dict(),
        })
    else:
        normalized_evidence["destination"] = (
            None if destination is None else destination.to_public_dict()
        )
        if staged is not None:
            normalized_evidence["staged"] = staged.to_public_dict()
    return {
        "schema_version": UNDO_STEP_RECEIPT_SCHEMA_VERSION,
        "undo_id": undo.undo_id,
        "transaction_id": transaction.transaction_id,
        "task_id": transaction.task_id,
        "undo_digest": undo.digest,
        "ordinal": parsed_ordinal,
        "step_kind": parsed_kind,
        "verification": verification,
        "evidence": normalized_evidence,
    }


def parse_file_transaction_receipt(
    payload: Any, request: FileTransactionRequest | None = None
) -> FileTransactionReceipt:
    if not isinstance(request, FileTransactionRequest):
        raise FileTransactionContractError(
            "file transaction receipt verification requires its authorized request"
        )
    value = _object(payload, "file transaction receipt")
    _keys(value, frozenset((
        "schema_version", "transaction_id", "task_id", "request_digest",
        "capability_id", "effect_state", "operation", "source_postcondition",
        "destination_postcondition", "verification", "error_code",
    )), "file transaction receipt")
    if value["schema_version"] != RECEIPT_SCHEMA_VERSION:
        raise FileTransactionContractError("unsupported file transaction receipt schema")
    if value["capability_id"] != "files.transaction":
        raise FileTransactionContractError("unsupported file transaction receipt capability")
    transaction_id = _id(value["transaction_id"], "transaction_id")
    task_id = _id(value["task_id"], "task_id")
    request_digest = _digest(value["request_digest"], "request_digest")
    operation = _text(value["operation"], "operation", 16)
    if (
        transaction_id != request.transaction_id
        or task_id != request.task_id
        or request_digest != request.digest
        or operation != request.operation
    ):
        raise FileTransactionContractError("file transaction receipt lineage does not match")
    effect_state = value["effect_state"]
    expected_verification = {
        "applied": "PASS", "failed": "FAIL", "uncertain": "UNCERTAIN",
    }.get(effect_state)
    if expected_verification is None or value["verification"] != expected_verification:
        raise FileTransactionContractError("receipt verification does not match effect state")
    source_post = (
        None if value["source_postcondition"] is None
        else _precondition(value["source_postcondition"], "source_postcondition")
    )
    destination_post = (
        None if value["destination_postcondition"] is None
        else _precondition(value["destination_postcondition"], "destination_postcondition")
    )
    if effect_state == "applied":
        if value["error_code"] is not None:
            raise FileTransactionContractError("applied receipt cannot contain an error code")
        if operation == "edit":
            new_bytes = request.edit.new.encode("utf-8")
            if source_post is None or destination_post is not None:
                raise FileTransactionContractError("applied edit receipt lacks its source postimage")
            if (
                source_post.sha256 != hashlib.sha256(new_bytes).hexdigest()
                or source_post.bytes != len(new_bytes)
            ):
                raise FileTransactionContractError(
                    "applied edit receipt does not bind the exact new edit content"
                )
        elif operation == "copy":
            if source_post != request.source.precondition or destination_post is None:
                raise FileTransactionContractError("applied copy receipt lacks exact postimages")
        else:
            if source_post is not None or destination_post is None:
                raise FileTransactionContractError("applied move receipt lacks exact postimages")
        if destination_post is not None and (
            destination_post.sha256 != request.source.precondition.sha256
            or destination_post.bytes != request.source.precondition.bytes
        ):
            raise FileTransactionContractError("destination postimage content does not match source")
        if (
            operation == "rename" and destination_post is not None
            and destination_post.file_identity != request.source.precondition.file_identity
        ):
            raise FileTransactionContractError("rename did not preserve the source file identity")
        error_code = None
    else:
        if source_post is not None or destination_post is not None:
            raise FileTransactionContractError("non-applied receipt cannot claim postimages")
        error_code = _id(value["error_code"], "error_code")
    return FileTransactionReceipt(
        schema_version=RECEIPT_SCHEMA_VERSION,
        transaction_id=transaction_id,
        task_id=task_id,
        request_digest=request_digest,
        capability_id="files.transaction",
        effect_state=effect_state,
        operation=operation,
        source_postcondition=source_post,
        destination_postcondition=destination_post,
        verification=expected_verification,
        error_code=error_code,
    )


def parse_file_transaction_step_receipt(
    payload: Any,
    request: FileTransactionRequest | None,
    *,
    ordinal: int,
    step_kind: str,
) -> dict[str, object]:
    if not isinstance(request, FileTransactionRequest):
        raise FileTransactionContractError(
            "file transaction step receipt requires its authorized request"
        )
    value = _object(payload, "file transaction step receipt")
    _keys(value, frozenset((
        "schema_version", "transaction_id", "task_id", "request_digest", "ordinal",
        "step_kind", "verification", "evidence",
    )), "file transaction step receipt")
    if value["schema_version"] != STEP_RECEIPT_SCHEMA_VERSION:
        raise FileTransactionContractError("unsupported file transaction step receipt schema")
    parsed_ordinal = _integer(value["ordinal"], "ordinal", 0, 15)
    parsed_kind = _id(value["step_kind"], "step_kind")
    if (
        _id(value["transaction_id"], "transaction_id") != request.transaction_id
        or _id(value["task_id"], "task_id") != request.task_id
        or _digest(value["request_digest"], "request_digest") != request.digest
        or parsed_ordinal != ordinal
        or parsed_kind != step_kind
    ):
        raise FileTransactionContractError("file transaction step receipt lineage does not match")
    if value["verification"] != "CONFIRMED":
        raise FileTransactionContractError("completed step receipt must be CONFIRMED")
    evidence = _object(value["evidence"], "step evidence")
    is_replace = (
        request.operation in {"copy", "move", "rename"}
        and request.destination is not None
        and request.destination.policy == "replace"
    )
    if parsed_kind == "validate_source":
        _keys(evidence, frozenset(("source",)), "step evidence")
        source = _precondition(evidence["source"], "step evidence.source")
        if source != request.source.precondition:
            raise FileTransactionContractError("validated source does not match its precondition")
        normalized_evidence = {"source": source.to_public_dict()}
    elif parsed_kind == "checkpoint_source":
        if request.operation not in {"edit", "move", "rename"}:
            raise FileTransactionContractError("checkpoint_source is invalid for this operation")
        _keys(evidence, frozenset(("source",)), "step evidence")
        source = _precondition(evidence["source"], "step evidence.source")
        if source != request.source.precondition:
            raise FileTransactionContractError("checkpoint source does not match its precondition")
        normalized_evidence = {"source": source.to_public_dict()}
    elif parsed_kind in {"validate_destination", "checkpoint_destination"}:
        if (
            request.destination is None
            or request.destination.policy != "replace"
            or request.destination.precondition.file is None
        ):
            raise FileTransactionContractError(
                f"{parsed_kind} is invalid without a replace destination"
            )
        _keys(evidence, frozenset(("destination",)), "step evidence")
        destination = _precondition(
            evidence["destination"], "step evidence.destination"
        )
        if destination != request.destination.precondition.file:
            raise FileTransactionContractError(
                "validated destination does not match its destination precondition"
            )
        normalized_evidence = {"destination": destination.to_public_dict()}
    elif parsed_kind in {
        "stage_edit", "park_source", "publish_edit", "remove_edit_backup",
        "verify_postimage",
    } and request.operation == "edit":
        if request.operation != "edit":
            raise FileTransactionContractError(f"{parsed_kind} is invalid for this operation")
        _keys(evidence, frozenset(("source", "staged", "backup")), "step evidence")
        source = None if evidence["source"] is None else _precondition(
            evidence["source"], "step evidence.source"
        )
        staged = None if evidence["staged"] is None else _precondition(
            evidence["staged"], "step evidence.staged"
        )
        backup = None if evidence["backup"] is None else _precondition(
            evidence["backup"], "step evidence.backup"
        )
        new_bytes = request.edit.new.encode("utf-8")
        def is_new(file):
            return file is not None and (
                file.sha256 == hashlib.sha256(new_bytes).hexdigest()
                and file.bytes == len(new_bytes)
            )
        valid = {
            "stage_edit": source == request.source.precondition
                and is_new(staged) and backup is None,
            "park_source": source is None and is_new(staged)
                and backup == request.source.precondition,
            "publish_edit": is_new(source) and staged is None
                and backup == request.source.precondition,
            "remove_edit_backup": is_new(source) and staged is None
                and backup is None,
            "verify_postimage": is_new(source) and staged is None
                and backup is None,
        }[parsed_kind]
        if not valid:
            raise FileTransactionContractError(
                f"{parsed_kind} evidence does not prove the recoverable edit state"
            )
        normalized_evidence = {
            "source": None if source is None else source.to_public_dict(),
            "staged": None if staged is None else staged.to_public_dict(),
            "backup": None if backup is None else backup.to_public_dict(),
        }
    elif is_replace and parsed_kind == "copy_stage":
        if request.operation not in {"copy", "move"}:
            raise FileTransactionContractError("copy_stage is invalid for this operation")
        _keys(evidence, frozenset(("source", "staged")), "step evidence")
        source = _precondition(evidence["source"], "step evidence.source")
        staged = _precondition(evidence["staged"], "step evidence.staged")
        if source != request.source.precondition or not _same_file_content(
            staged, request.source.precondition
        ):
            raise FileTransactionContractError(
                "replace copy stage does not bind its exact source content"
            )
        normalized_evidence = {
            "source": source.to_public_dict(), "staged": staged.to_public_dict(),
        }
    elif is_replace and parsed_kind in {
        "park_destination", "publish_destination", "rename_source",
        "remove_source", "verify_postimage",
    }:
        _keys(
            evidence,
            frozenset(("source", "destination", "staged", "backup")),
            "step evidence",
        )
        parsed = {
            key: None if evidence[key] is None else _precondition(
                evidence[key], f"step evidence.{key}"
            )
            for key in ("source", "destination", "staged", "backup")
        }
        source = parsed["source"]
        destination = parsed["destination"]
        staged = parsed["staged"]
        backup = parsed["backup"]
        original = request.source.precondition
        destination_original = request.destination.precondition.file
        valid = False
        if parsed_kind == "park_destination":
            staged_ok = (
                staged is None if request.operation == "rename"
                else _same_file_content(staged, original)
            )
            valid = (
                source == original and destination is None and staged_ok
                and backup == destination_original
            )
        elif parsed_kind == "publish_destination":
            valid = (
                request.operation in {"copy", "move"}
                and source == original and _same_file_content(destination, original)
                and staged is None and backup == destination_original
            )
        elif parsed_kind == "rename_source":
            valid = (
                request.operation in {"move", "rename"}
                and source is None and _same_file_content(destination, original)
                and destination.file_identity == original.file_identity
                and staged is None and backup == destination_original
            )
        elif parsed_kind == "remove_source":
            valid = (
                request.operation == "move" and source is None
                and _same_file_content(destination, original)
                and staged is None and backup == destination_original
            )
        elif parsed_kind == "verify_postimage":
            expected_source = original if request.operation == "copy" else None
            valid = (
                source == expected_source and _same_file_content(destination, original)
                and staged is None and backup == destination_original
                and (
                    request.operation not in {"rename"}
                    or destination.file_identity == original.file_identity
                )
            )
        if not valid:
            raise FileTransactionContractError(
                f"{parsed_kind} evidence does not prove the recoverable replace state"
            )
        normalized_evidence = {
            key: None if parsed[key] is None else parsed[key].to_public_dict()
            for key in ("source", "destination", "staged", "backup")
        }
    elif parsed_kind in {"copy_stage", "publish_destination", "rename_source"}:
        if (
            parsed_kind in {"copy_stage", "publish_destination"}
            and request.operation not in {"copy", "move"}
        ) or (parsed_kind == "rename_source" and request.operation not in {"move", "rename"}):
            raise FileTransactionContractError(f"{parsed_kind} is invalid for this operation")
        evidence_key = "staged" if parsed_kind == "copy_stage" else "destination"
        _keys(evidence, frozenset((evidence_key,)), "step evidence")
        file = _precondition(evidence[evidence_key], f"step evidence.{evidence_key}")
        if (
            file.sha256 != request.source.precondition.sha256
            or file.bytes != request.source.precondition.bytes
        ):
            raise FileTransactionContractError("step evidence content does not match source")
        if (
            parsed_kind == "rename_source"
            and file.file_identity != request.source.precondition.file_identity
        ):
            raise FileTransactionContractError("rename step did not preserve file identity")
        normalized_evidence = {evidence_key: file.to_public_dict()}
    elif parsed_kind == "remove_source":
        if request.operation != "move":
            raise FileTransactionContractError("remove_source is invalid for this operation")
        _keys(evidence, frozenset(("source",)), "step evidence")
        if evidence["source"] is not None:
            raise FileTransactionContractError("removed source must be absent")
        normalized_evidence = {"source": None}
    elif parsed_kind == "verify_postimage":
        _keys(evidence, frozenset(("source", "destination")), "step evidence")
        if request.operation == "edit":
            if evidence["destination"] is not None:
                raise FileTransactionContractError("edited destination must be absent")
            source = _precondition(evidence["source"], "step evidence.source")
            new_bytes = request.edit.new.encode("utf-8")
            if (
                source.sha256 != hashlib.sha256(new_bytes).hexdigest()
                or source.bytes != len(new_bytes)
            ):
                raise FileTransactionContractError(
                    "verified source does not match exact new edit content"
                )
            normalized_source = source.to_public_dict()
            normalized_destination = None
        else:
            destination = _precondition(
                evidence["destination"], "step evidence.destination"
            )
            if (
                destination.sha256 != request.source.precondition.sha256
                or destination.bytes != request.source.precondition.bytes
            ):
                raise FileTransactionContractError("verified destination does not match source")
            normalized_destination = destination.to_public_dict()
        if request.operation == "copy":
            source = _precondition(evidence["source"], "step evidence.source")
            if source != request.source.precondition:
                raise FileTransactionContractError("copy source changed during transaction")
            normalized_source = source.to_public_dict()
        elif request.operation in {"move", "rename"}:
            if evidence["source"] is not None:
                raise FileTransactionContractError("moved source must be absent")
            if (
                request.operation == "rename"
                and destination.file_identity != request.source.precondition.file_identity
                ):
                    raise FileTransactionContractError("renamed destination identity changed")
            normalized_source = None
        elif request.operation != "edit":
            raise FileTransactionContractError("verify_postimage is invalid for this operation")
        normalized_evidence = {
            "source": normalized_source,
            "destination": normalized_destination,
        }
    else:
        raise FileTransactionContractError("unsupported file transaction step kind")
    return {
        "schema_version": STEP_RECEIPT_SCHEMA_VERSION,
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "request_digest": request.digest,
        "ordinal": parsed_ordinal,
        "step_kind": parsed_kind,
        "verification": "CONFIRMED",
        "evidence": normalized_evidence,
    }


def parse_file_transaction_observation(
    payload: Any, request: FileTransactionRequest
) -> dict[str, object]:
    value = _object(payload, "file transaction observation")
    if not isinstance(request, FileTransactionRequest):
        raise FileTransactionContractError(
            "file transaction observation requires its authorized request"
        )
    legacy_keys = (
        frozenset(("source", "destination", "staged", "backup", "quarantine"))
        if request.destination is not None and request.destination.policy == "replace"
        else frozenset(("source", "destination", "staged", "backup"))
        if request.operation == "edit" else frozenset(("source", "destination"))
    )
    full_keys = frozenset(("source", "destination", "staged", "backup", "quarantine"))
    if frozenset(value) not in {legacy_keys, full_keys}:
        raise FileTransactionContractError("file transaction observation fields are invalid")
    source = (
        None
        if value["source"] is None
        else _precondition(value["source"], "file transaction observation.source")
    )
    destination = (
        None
        if value["destination"] is None
        else _precondition(
            value["destination"], "file transaction observation.destination"
        )
    )
    result = {
        "source": None if source is None else source.to_public_dict(),
        "destination": (
            None if destination is None else destination.to_public_dict()
        ),
    }
    for key in ("staged", "backup", "quarantine"):
            raw = value.get(key)
            fact = None if raw is None else _precondition(
                raw, f"file transaction observation.{key}"
            )
            result[key] = None if fact is None else fact.to_public_dict()
    return result


__all__ = [
    "DestinationPrecondition",
    "FileDestination",
    "FileEdit",
    "FilePrecondition",
    "FileSource",
    "FileTransactionContractError",
    "FileTransactionRequest",
    "FileTransactionReceipt",
    "FileUndoReceipt",
    "FileUndoRequest",
    "TRANSACTION_SCHEMA_VERSION",
    "RECEIPT_SCHEMA_VERSION",
    "STEP_RECEIPT_SCHEMA_VERSION",
    "UNDO_SCHEMA_VERSION",
    "parse_file_transaction_request",
    "parse_file_transaction_receipt",
    "parse_file_transaction_observation",
    "parse_file_transaction_step_receipt",
    "parse_file_undo_receipt",
    "parse_file_undo_step_receipt",
    "parse_file_undo_request",
    "UNDO_RECEIPT_SCHEMA_VERSION",
    "UNDO_STEP_RECEIPT_SCHEMA_VERSION",
]
