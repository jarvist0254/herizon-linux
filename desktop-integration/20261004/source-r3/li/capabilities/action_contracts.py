"""Strict cross-runtime contracts for Herizon user-session actions.

The contract carries registered identities only. Executable paths and absolute
document paths are resolved after authorization by platform-owned adapters.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re
from typing import Any, Mapping


ACTION_SCHEMA_VERSION = "herizon.action/v1"
RECEIPT_SCHEMA_VERSION = "herizon.action-receipt/v1"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_WINDOW_HANDLE = re.compile(r"0x0*[1-9A-Fa-f][0-9A-Fa-f]*\Z")
_RFC3339 = re.compile(
    r"(?P<date>\d{4}-\d{2}-\d{2})T(?P<time>\d{2}:\d{2}:\d{2})"
    r"(?:\.(?P<fraction>\d{1,7}))?(?P<zone>Z|[+-]\d{2}:\d{2})\Z"
)
_WINDOWS_RESERVED = frozenset(
    ("CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10)))
)
_WINDOWS_INVALID = frozenset('<>:"|?*')
_MATCH_METHODS = frozenset((
    "process_command_line_exact_path",
    "uia_document_exact_path",
    "app_session_exact_path",
))
_WINDOW_CHANGES = frozenset(("new_window", "changed_window", "already_present"))
_REQUESTER_KINDS = frozenset(("operator_ui", "main_model", "team_member"))
_EFFECT_STATES = frozenset(("observed", "already_present", "failed", "uncertain", "cancelled"))


class ActionContractError(ValueError):
    """Raised when an action payload fails the versioned fail-closed contract."""


def _object(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ActionContractError(f"{label} must be an object")
    return value


def _keys(value: Mapping[str, Any], expected: frozenset[str], label: str) -> None:
    actual = set(value)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise ActionContractError(f"{label} fields are invalid; missing={missing}, extra={extra}")


def _text(value: Any, label: str, *, maximum: int = 128) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ActionContractError(f"{label} must contain 1-{maximum} characters")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ActionContractError(f"{label} contains control characters")
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ActionContractError(f"{label} contains invalid Unicode")
    return value


def _id(value: Any, label: str) -> str:
    result = _text(value, label)
    if _ID.fullmatch(result) is None:
        raise ActionContractError(f"{label} is not a valid stable ID")
    return result


def _digest(value: Any, label: str) -> str:
    result = _text(value, label, maximum=64)
    if _DIGEST.fullmatch(result) is None:
        raise ActionContractError(f"{label} must be a lowercase SHA-256")
    return result


def _integer(value: Any, label: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or type(value) not in {int, float}:
        raise ActionContractError(f"{label} must be an integer from {minimum} to {maximum}")
    result = int(value)
    if result != value or not minimum <= result <= maximum:
        raise ActionContractError(f"{label} must be an integer from {minimum} to {maximum}")
    return result


def _document_ref(value: Any, label: str = "target.document_ref") -> str:
    result = _text(value, label, maximum=500).replace("\\", "/")
    parts = result.split("/")
    invalid_segment = any(
        part in {"", ".", ".."}
        or part != part.rstrip(" .")
        or any(char in _WINDOWS_INVALID for char in part)
        or part.rstrip(" .").split(".", 1)[0].rstrip(" .").upper() in _WINDOWS_RESERVED
        for part in parts
    )
    if result.startswith("/") or re.match(r"^[A-Za-z]:", result) or invalid_segment:
        raise ActionContractError(f"{label} must be a clean registered-root-relative path")
    return result


def _timestamp(value: Any, label: str) -> tuple[str, datetime]:
    result = _text(value, label, maximum=40)
    match = _RFC3339.fullmatch(result)
    if match is None:
        raise ActionContractError(f"{label} must be strict RFC-3339")
    fraction = match.group("fraction")
    normalized_fraction = f".{fraction[:6].ljust(6, '0')}" if fraction else ""
    zone = "+00:00" if match.group("zone") == "Z" else match.group("zone")
    try:
        parsed = datetime.fromisoformat(
            f"{match.group('date')}T{match.group('time')}{normalized_fraction}{zone}"
        )
    except ValueError as exc:
        raise ActionContractError(f"{label} must be strict RFC-3339") from exc
    if not 2000 <= parsed.year <= 2100:
        raise ActionContractError(f"{label} must be strict RFC-3339")
    return result, parsed


def _unsigned_integer_text(value: Any, label: str) -> str:
    result = _text(value, label, maximum=20)
    if re.fullmatch(r"(?:0|[1-9]\d{0,18})", result) is None or int(result) > 9_223_372_036_854_775_807:
        raise ActionContractError(f"{label} must be an unsigned 64-bit decimal string")
    return result


def _canonical_json(value: Mapping[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True)
class ActionRequester:
    kind: str
    id: str

    def to_public_dict(self) -> dict[str, object]:
        return {"kind": self.kind, "id": self.id}


@dataclass(frozen=True)
class ActionAuthority:
    reference: str
    root_id: str
    effect: str

    def to_public_dict(self) -> dict[str, object]:
        return {"reference": self.reference, "root_id": self.root_id, "effect": self.effect}


@dataclass(frozen=True)
class ActionTarget:
    root_id: str
    root_binding_digest: str
    document_ref: str
    selection_id: str
    app_id: str
    app_binding_digest: str
    executable_sha256: str

    def to_public_dict(self) -> dict[str, object]:
        return {
            "root_id": self.root_id,
            "root_binding_digest": self.root_binding_digest,
            "document_ref": self.document_ref,
            "selection_id": self.selection_id,
            "app_id": self.app_id,
            "app_binding_digest": self.app_binding_digest,
            "executable_sha256": self.executable_sha256,
        }


@dataclass(frozen=True)
class ActionPrecondition:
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


@dataclass(frozen=True)
class ActionRequest:
    schema_version: str
    action_id: str
    task_id: str
    request_key: str
    capability_id: str
    requester: ActionRequester
    authority: ActionAuthority
    target: ActionTarget
    precondition: ActionPrecondition
    timeout_ms: int

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "action_id": self.action_id,
            "task_id": self.task_id,
            "request_key": self.request_key,
            "capability_id": self.capability_id,
            "requester": self.requester.to_public_dict(),
            "authority": self.authority.to_public_dict(),
            "target": self.target.to_public_dict(),
            "precondition": self.precondition.to_public_dict(),
            "timeout_ms": self.timeout_ms,
        }

    @property
    def digest(self) -> str:
        return hashlib.sha256(_canonical_json(self.to_public_dict()).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ActionObservation:
    baseline_observed_at: str
    launch_attempted_at: str | None
    observed_at: str
    app_id: str
    executable_sha256: str
    process_id: int
    window_handle: str
    window_title: str
    document_ref: str
    visible: bool
    match: str
    match_method: str
    baseline_window_fingerprint: str | None
    window_fingerprint: str
    window_change: str

    def to_public_dict(self) -> dict[str, object]:
        return {
            "baseline_observed_at": self.baseline_observed_at,
            "launch_attempted_at": self.launch_attempted_at,
            "observed_at": self.observed_at,
            "app_id": self.app_id,
            "executable_sha256": self.executable_sha256,
            "process_id": self.process_id,
            "window_handle": self.window_handle,
            "window_title": self.window_title,
            "document_ref": self.document_ref,
            "visible": self.visible,
            "match": self.match,
            "match_method": self.match_method,
            "baseline_window_fingerprint": self.baseline_window_fingerprint,
            "window_fingerprint": self.window_fingerprint,
            "window_change": self.window_change,
        }


@dataclass(frozen=True)
class ActionReceipt:
    schema_version: str
    action_id: str
    task_id: str
    request_digest: str
    capability_id: str
    effect_state: str
    observation: ActionObservation | None
    verification: str
    error_code: str | None

    @property
    def task_phase(self) -> str:
        if self.effect_state == "cancelled":
            return "cancelled"
        if self.verification == "PASS":
            return "completed"
        if self.verification == "UNCERTAIN":
            return "partial"
        return "failed"

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "action_id": self.action_id,
            "task_id": self.task_id,
            "request_digest": self.request_digest,
            "capability_id": self.capability_id,
            "effect_state": self.effect_state,
            "observation": self.observation.to_public_dict() if self.observation else None,
            "verification": self.verification,
            "error_code": self.error_code,
        }


def parse_action_request(payload: Any) -> ActionRequest:
    value = _object(payload, "action request")
    _keys(value, frozenset((
        "schema_version", "action_id", "task_id", "request_key", "capability_id",
        "requester", "authority", "target", "precondition", "timeout_ms",
    )), "action request")
    if value["schema_version"] != ACTION_SCHEMA_VERSION:
        raise ActionContractError("unsupported action schema version")
    if value["capability_id"] != "files.open":
        raise ActionContractError("unsupported action capability")

    requester = _object(value["requester"], "requester")
    _keys(requester, frozenset(("kind", "id")), "requester")
    kind = _text(requester["kind"], "requester.kind")
    if kind not in _REQUESTER_KINDS:
        raise ActionContractError("requester.kind is unsupported")

    authority = _object(value["authority"], "authority")
    _keys(authority, frozenset(("reference", "root_id", "effect")), "authority")
    if authority["effect"] != "read_open":
        raise ActionContractError("authority.effect must be read_open")

    target = _object(value["target"], "target")
    _keys(target, frozenset((
        "root_id", "root_binding_digest", "document_ref", "selection_id", "app_id",
        "app_binding_digest", "executable_sha256",
    )), "target")
    authority_root = _id(authority["root_id"], "authority.root_id")
    target_root = _id(target["root_id"], "target.root_id")
    if authority_root != target_root:
        raise ActionContractError("target root does not match authority root")

    precondition = _object(value["precondition"], "precondition")
    _keys(precondition, frozenset(("sha256", "bytes", "mtime_ns", "file_identity")), "precondition")
    return ActionRequest(
        schema_version=ACTION_SCHEMA_VERSION,
        action_id=_id(value["action_id"], "action_id"),
        task_id=_id(value["task_id"], "task_id"),
        request_key=_id(value["request_key"], "request_key"),
        capability_id="files.open",
        requester=ActionRequester(kind=kind, id=_id(requester["id"], "requester.id")),
        authority=ActionAuthority(
            reference=_id(authority["reference"], "authority.reference"),
            root_id=authority_root,
            effect="read_open",
        ),
        target=ActionTarget(
            root_id=target_root,
            document_ref=_document_ref(target["document_ref"]),
            root_binding_digest=_digest(target["root_binding_digest"], "target.root_binding_digest"),
            selection_id=_id(target["selection_id"], "target.selection_id"),
            app_id=_id(target["app_id"], "target.app_id"),
            app_binding_digest=_digest(target["app_binding_digest"], "target.app_binding_digest"),
            executable_sha256=_digest(target["executable_sha256"], "target.executable_sha256"),
        ),
        precondition=ActionPrecondition(
            sha256=_digest(precondition["sha256"], "precondition.sha256"),
            bytes=_integer(precondition["bytes"], "precondition.bytes", minimum=0, maximum=1_000_000_000),
            mtime_ns=_unsigned_integer_text(precondition["mtime_ns"], "precondition.mtime_ns"),
            file_identity=_id(precondition["file_identity"], "precondition.file_identity"),
        ),
        timeout_ms=_integer(value["timeout_ms"], "timeout_ms", minimum=500, maximum=30_000),
    )


def _parse_observation(payload: Any) -> ActionObservation:
    value = _object(payload, "observation")
    _keys(value, frozenset((
        "baseline_observed_at", "launch_attempted_at", "observed_at", "app_id",
        "executable_sha256", "process_id", "window_handle", "window_title", "document_ref",
        "visible", "match", "match_method", "baseline_window_fingerprint",
        "window_fingerprint", "window_change",
    )), "observation")
    baseline_observed_at, baseline_time = _timestamp(
        value["baseline_observed_at"], "observation.baseline_observed_at"
    )
    observed_at, observed_time = _timestamp(value["observed_at"], "observation.observed_at")
    if observed_time < baseline_time:
        raise ActionContractError("observation timestamps are out of order")
    if value["launch_attempted_at"] is None:
        launch_attempted_at = None
        launch_time = None
    else:
        launch_attempted_at, launch_time = _timestamp(
            value["launch_attempted_at"], "observation.launch_attempted_at"
        )
        if launch_time < baseline_time or launch_time > observed_time:
            raise ActionContractError("observation timestamps are out of order")
    handle = _text(value["window_handle"], "observation.window_handle", maximum=34)
    if _WINDOW_HANDLE.fullmatch(handle) is None:
        raise ActionContractError("observation.window_handle is invalid")
    if value["visible"] is not True:
        raise ActionContractError("observed document window must be visible")
    if value["match"] != "exact_document":
        raise ActionContractError("observation.match must be exact_document")
    match_method = _text(value["match_method"], "observation.match_method")
    if match_method not in _MATCH_METHODS:
        raise ActionContractError("observation.match_method does not prove the exact path")
    window_change = _text(value["window_change"], "observation.window_change")
    if window_change not in _WINDOW_CHANGES:
        raise ActionContractError("observation.window_change is invalid")
    baseline_fingerprint = (
        None if value["baseline_window_fingerprint"] is None
        else _digest(value["baseline_window_fingerprint"], "observation.baseline_window_fingerprint")
    )
    return ActionObservation(
        baseline_observed_at=baseline_observed_at,
        launch_attempted_at=launch_attempted_at,
        observed_at=observed_at,
        app_id=_id(value["app_id"], "observation.app_id"),
        executable_sha256=_digest(value["executable_sha256"], "observation.executable_sha256"),
        process_id=_integer(value["process_id"], "observation.process_id", minimum=1, maximum=2_147_483_647),
        window_handle=handle,
        window_title=_text(value["window_title"], "observation.window_title", maximum=512),
        document_ref=_document_ref(value["document_ref"], "observation.document_ref"),
        visible=True,
        match="exact_document",
        match_method=match_method,
        baseline_window_fingerprint=baseline_fingerprint,
        window_fingerprint=_digest(value["window_fingerprint"], "observation.window_fingerprint"),
        window_change=window_change,
    )


def parse_action_receipt(payload: Any, *, request: ActionRequest | None = None) -> ActionReceipt:
    if request is None:
        raise ActionContractError("receipt verification requires its authorized request")
    value = _object(payload, "action receipt")
    _keys(value, frozenset((
        "schema_version", "action_id", "task_id", "request_digest", "capability_id",
        "effect_state", "observation", "verification", "error_code",
    )), "action receipt")
    if value["schema_version"] != RECEIPT_SCHEMA_VERSION:
        raise ActionContractError("unsupported action receipt schema version")
    if value["capability_id"] != "files.open":
        raise ActionContractError("unsupported receipt capability")
    effect_state = _text(value["effect_state"], "effect_state")
    if effect_state not in _EFFECT_STATES:
        raise ActionContractError("unsupported effect_state")
    verification = _text(value["verification"], "verification")
    expected_verification = (
        "PASS" if effect_state in {"observed", "already_present"}
        else "UNCERTAIN" if effect_state == "uncertain"
        else "FAIL"
    )
    if verification != expected_verification:
        raise ActionContractError("verification does not match effect_state")
    observation = None if value["observation"] is None else _parse_observation(value["observation"])
    if verification == "PASS" and observation is None:
        raise ActionContractError("PASS requires an exact visible window observation")
    if verification != "PASS" and observation is not None:
        raise ActionContractError("non-PASS receipt cannot claim an exact observation")
    if verification != "PASS" and value["error_code"] is None:
        raise ActionContractError("non-PASS receipt requires error_code")
    if verification == "PASS" and value["error_code"] is not None:
        raise ActionContractError("PASS receipt cannot include error_code")
    error_code = None if value["error_code"] is None else _id(value["error_code"], "error_code")
    receipt = ActionReceipt(
        schema_version=RECEIPT_SCHEMA_VERSION,
        action_id=_id(value["action_id"], "action_id"),
        task_id=_id(value["task_id"], "task_id"),
        request_digest=_digest(value["request_digest"], "request_digest"),
        capability_id="files.open",
        effect_state=effect_state,
        observation=observation,
        verification=verification,
        error_code=error_code,
    )
    if receipt.action_id != request.action_id:
        raise ActionContractError("receipt action does not match request")
    if receipt.task_id != request.task_id:
        raise ActionContractError("receipt task does not match request")
    if receipt.request_digest != request.digest:
        raise ActionContractError("receipt digest does not match request")
    if receipt.capability_id != request.capability_id:
        raise ActionContractError("receipt capability does not match request")
    if receipt.observation is not None:
        if receipt.observation.app_id != request.target.app_id:
            raise ActionContractError("observed app does not match request")
        if receipt.observation.document_ref != request.target.document_ref:
            raise ActionContractError("observed document does not match request")
        if receipt.observation.executable_sha256 != request.target.executable_sha256:
            raise ActionContractError("observed executable does not match request")
        if receipt.effect_state == "observed":
            if receipt.observation.launch_attempted_at is None:
                raise ActionContractError("observed launch requires launch_attempted_at")
            if receipt.observation.window_change not in {"new_window", "changed_window"}:
                raise ActionContractError("observed launch requires a new or changed window")
            if (
                receipt.observation.window_change == "new_window"
                and receipt.observation.baseline_window_fingerprint is not None
            ):
                raise ActionContractError("new_window cannot have a baseline window fingerprint")
            if (
                receipt.observation.window_change == "changed_window"
                and (
                    receipt.observation.baseline_window_fingerprint is None
                    or receipt.observation.baseline_window_fingerprint
                    == receipt.observation.window_fingerprint
                )
            ):
                raise ActionContractError("changed_window requires a different baseline fingerprint")
        elif receipt.effect_state == "already_present":
            if receipt.observation.launch_attempted_at is not None:
                raise ActionContractError("already_present cannot include a launch attempt")
            if receipt.observation.window_change != "already_present":
                raise ActionContractError("already_present requires baseline window evidence")
            if receipt.observation.baseline_window_fingerprint != receipt.observation.window_fingerprint:
                raise ActionContractError("already_present baseline fingerprint does not match")
    return receipt


__all__ = [
    "ACTION_SCHEMA_VERSION", "RECEIPT_SCHEMA_VERSION", "ActionContractError",
    "ActionRequest", "ActionReceipt", "parse_action_request", "parse_action_receipt",
]
