"""Strict JSON protocol types and validation for local OS assistance clients."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
from typing import Literal


PROTOCOL_VERSION = 1
MAX_REQUEST_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 256 * 1024
MAX_PAYLOAD_BYTES = 32 * 1024
MAX_QUEUED_REQUESTS = 8
MAX_WORK_DURATION_MS = 120_000
MAX_JSON_DEPTH = 32

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_OPAQUE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_OPAQUE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_ARGUMENT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_SHELL_NAME_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,128}$")

_OPERATIONS = frozenset({"status", "explain", "suggest", "retrieve", "propose", "confirm", "cancel"})
_CLIENTS = frozenset({"bubble", "bash", "search", "device", "settings"})
_SHELLS = frozenset({"bash", "none"})
_RESPONSE_STATES = frozenset({"accepted", "busy", "complete", "cancelled", "refused", "unavailable", "error"})
_REQUEST_KEYS = frozenset({"protocol_version", "request_id", "operation", "payload", "context"})
_RESPONSE_KEYS = frozenset({"protocol_version", "request_id", "state", "payload", "error"})


class ProtocolError(ValueError):
    """A bounded, sanitized protocol failure with a machine-readable code."""

    def __init__(self, code: str, message: str = "Invalid protocol message") -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class RequestEnvelope:
    protocol_version: int
    request_id: str
    operation: Literal["status", "explain", "suggest", "retrieve", "propose", "confirm", "cancel"]
    payload: dict[str, object]
    context: dict[str, object]


@dataclass(frozen=True)
class ResponseEnvelope:
    protocol_version: int
    request_id: str
    state: Literal["accepted", "busy", "complete", "cancelled", "refused", "unavailable", "error"]
    payload: dict[str, object]
    error: dict[str, str] | None


@dataclass(frozen=True)
class ShellState:
    cwd: str | None
    aliases: dict[str, str]
    functions: dict[str, str]
    current_shell: Literal["bash", "none"]


@dataclass(frozen=True)
class Suggestion:
    suggestion_id: str
    text: str
    executable: str | None
    arguments: tuple[str, ...] | None
    installed_version: str | None
    documentation: tuple[dict[str, str], ...]
    effects: tuple[str, ...]
    privilege: str
    risk: Literal["ordinary", "caution", "destructive", "unknown"]
    uncertainty: tuple[str, ...]


@dataclass(frozen=True)
class SuggestionSet:
    state: Literal["available", "unknown", "unavailable", "cancelled"]
    suggestions: tuple[Suggestion, ...]
    inventory_generation: str
    uncertainty: tuple[str, ...]


@dataclass(frozen=True)
class InsertText:
    text: str
    cursor: int


@dataclass(frozen=True)
class TargetIdentity:
    kind: str
    stable_id: str
    display_name: str
    identity_digest: str


@dataclass(frozen=True)
class DeviceView:
    device_id: str
    identity: TargetIdentity
    label: str | None
    filesystem: str | None
    uuid: str | None
    removable: bool
    mount_points: tuple[str, ...]
    system_or_boot: bool


@dataclass(frozen=True)
class Proposal:
    proposal_id: str
    capability_id: str
    target: TargetIdentity
    arguments: dict[str, str | int | bool | None]
    precondition_digest: str
    effect_summary: str
    privilege: str
    expires_at_utc: str


@dataclass(frozen=True)
class Receipt:
    capability_id: str
    target: TargetIdentity
    before: dict[str, object]
    after: dict[str, object]
    state: Literal["observed", "failed", "uncertain"]
    uncertainty: tuple[str, ...]
    recovery_options: tuple[str, ...]


@dataclass(frozen=True)
class RootRecord:
    root_id: str
    canonical_identity: str
    display_path: str
    generation: int


@dataclass(frozen=True)
class Citation:
    root_id: str
    relative_path: str
    generation: int
    size: int
    mtime_ns: int
    digest: str
    source_kind: str


@dataclass(frozen=True)
class SearchHit:
    citation: Citation
    display_name: str
    excerpt: str


@dataclass(frozen=True)
class SearchPage:
    results: tuple[SearchHit, ...]
    next_cursor: str | None
    complete: bool
    stale_reason: str | None


@dataclass(frozen=True)
class CurrentRead:
    citation: Citation
    text: str
    digest: str


@dataclass(frozen=True)
class Explanation:
    state: Literal["available", "unknown", "unavailable"]
    text: str
    sources: tuple[dict[str, str], ...]
    warnings: tuple[str, ...]
    uncertainty: tuple[str, ...]


def validate_request(value: object) -> RequestEnvelope:
    """Validate an already-decoded JSON value as a v1 request envelope."""
    if type(value) is not dict:
        raise ProtocolError("invalid_request", "Request must be a JSON object")
    _validate_json_value(value)
    _validate_exact_keys(value, _REQUEST_KEYS, "request")

    version = value.get("protocol_version")
    if type(version) is not int or version != PROTOCOL_VERSION:
        raise ProtocolError("invalid_request", "Unsupported protocol version")
    request_id = _request_id(value.get("request_id"))
    operation = value.get("operation")
    if type(operation) is not str or operation not in _OPERATIONS:
        raise ProtocolError("invalid_request", "Unsupported request operation")
    payload = value.get("payload")
    if type(payload) is not dict:
        raise ProtocolError("invalid_request", "Request payload must be an object")
    payload_size = len(_json_bytes(payload))
    if payload_size > MAX_PAYLOAD_BYTES:
        raise ProtocolError("payload_too_large", "Request payload exceeds the byte limit")
    context = value.get("context")
    if type(context) is not dict:
        raise ProtocolError("invalid_request", "Request context must be an object")

    _validate_context(context)
    _validate_operation_payload(operation, payload, context)

    encoded_size = len(_json_bytes(value)) + 1
    if encoded_size > MAX_REQUEST_BYTES:
        raise ProtocolError("request_too_large", "Request exceeds the byte limit")

    # Copy validated JSON trees so later caller mutations cannot change the envelope.
    copied_payload = _copy_json(payload)
    copied_context = _copy_json(context)
    return RequestEnvelope(version, request_id, operation, copied_payload, copied_context)


def encode_response(response: ResponseEnvelope) -> bytes:
    """Validate and encode one response as compact UTF-8 JSON followed by LF."""
    if not isinstance(response, ResponseEnvelope):
        raise ProtocolError("invalid_response", "Response must be a ResponseEnvelope")
    value = {
        "protocol_version": response.protocol_version,
        "request_id": response.request_id,
        "state": response.state,
        "payload": response.payload,
        "error": response.error,
    }
    _validate_response(value)
    line = _json_bytes(value) + b"\n"
    if len(line) > MAX_RESPONSE_BYTES:
        raise ProtocolError("response_too_large", "Response exceeds the byte limit")
    return line


def decode_response(line: bytes) -> ResponseEnvelope:
    """Decode and validate exactly one bounded response JSON line."""
    value = _decode_line(line, MAX_RESPONSE_BYTES, "response")
    return _validate_response(value)


def decode_request(line: bytes) -> RequestEnvelope:
    """Decode and validate exactly one bounded request JSON line."""
    value = _decode_line(line, MAX_REQUEST_BYTES, "request")
    return validate_request(value)


def _validate_response(value: object) -> ResponseEnvelope:
    if type(value) is not dict:
        raise ProtocolError("invalid_response", "Response must be a JSON object")
    try:
        _validate_json_value(value)
    except ProtocolError:
        raise ProtocolError("invalid_response", "Response contains invalid JSON values") from None
    _validate_exact_keys(value, _RESPONSE_KEYS, "response")

    version = value.get("protocol_version")
    if type(version) is not int or version != PROTOCOL_VERSION:
        raise ProtocolError("invalid_response", "Unsupported protocol version")
    request_id = _request_id(value.get("request_id"), response=True)
    state = value.get("state")
    if type(state) is not str or state not in _RESPONSE_STATES:
        raise ProtocolError("invalid_response", "Unsupported response state")
    payload = value.get("payload")
    if type(payload) is not dict:
        raise ProtocolError("invalid_response", "Response payload must be an object")
    error = value.get("error")
    if error is not None:
        if type(error) is not dict:
            raise ProtocolError("invalid_response", "Response error must be an object or null")
        _validate_exact_keys(error, frozenset({"code", "message"}), "response error")
        code = error.get("code")
        message = error.get("message")
        if type(code) is not str or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
            raise ProtocolError("invalid_response", "Response error code is invalid")
        if not _is_bounded_text(message, 1024, allow_empty=False) or _has_control_chars(message):
            raise ProtocolError("invalid_response", "Response error message is invalid")
        if state not in {"refused", "unavailable", "error"}:
            raise ProtocolError("invalid_response", "This response state cannot include an error")
    elif state in {"refused", "unavailable", "error"}:
        raise ProtocolError("invalid_response", "This response state requires a typed error")

    if state == "accepted":
        accepted_at = payload.get("accepted_at_monotonic_ms")
        deadline = payload.get("deadline_ms")
        if (
            type(accepted_at) is not int
            or accepted_at < 0
            or type(deadline) is not int
            or deadline <= accepted_at
            or deadline > accepted_at + MAX_WORK_DURATION_MS
        ):
            raise ProtocolError("invalid_response", "Accepted response timing is invalid")

    copied_payload = _copy_json(payload)
    copied_error = _copy_json(error) if error is not None else None
    response = ResponseEnvelope(version, request_id, state, copied_payload, copied_error)
    if len(_json_bytes(_response_dict(response))) + 1 > MAX_RESPONSE_BYTES:
        raise ProtocolError("response_too_large", "Response exceeds the byte limit")
    return response


def _response_dict(response: ResponseEnvelope) -> dict[str, object]:
    return {
        "protocol_version": response.protocol_version,
        "request_id": response.request_id,
        "state": response.state,
        "payload": response.payload,
        "error": response.error,
    }


def _decode_line(line: bytes, maximum: int, kind: str) -> object:
    if type(line) is not bytes:
        raise ProtocolError("invalid_line", f"{kind.capitalize()} line must be bytes")
    too_large_code = f"{kind}_too_large"
    if len(line) > maximum:
        raise ProtocolError(too_large_code, f"{kind.capitalize()} exceeds the byte limit")
    if not line.endswith(b"\n") or b"\n" in line[:-1]:
        raise ProtocolError("invalid_line", f"{kind.capitalize()} must contain exactly one JSON line")
    try:
        text = line.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise ProtocolError("invalid_utf8", f"{kind.capitalize()} is not valid UTF-8") from None
    try:
        value = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except ProtocolError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError):
        raise ProtocolError("invalid_json", f"{kind.capitalize()} is not valid JSON") from None
    return value


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError("duplicate_key", "JSON object contains a duplicate key")
        result[key] = value
    return result


def _reject_constant(_constant: str) -> object:
    raise ProtocolError("invalid_json", "JSON non-finite numbers are not allowed")


def _validate_context(context: dict[str, object]) -> None:
    _validate_exact_keys(context, frozenset({"client", "root_ids", "shell"}), "context")
    client = context.get("client")
    if type(client) is not str or client not in _CLIENTS:
        raise ProtocolError("invalid_context", "Context client is invalid")
    shell = context.get("shell")
    if type(shell) is not str or shell not in _SHELLS:
        raise ProtocolError("invalid_context", "Context shell is invalid")
    root_ids = context.get("root_ids")
    _validate_identifier_list(root_ids, "context root_ids", max_count=32)


def _validate_operation_payload(operation: str, payload: dict[str, object], context: dict[str, object]) -> None:
    schemas = {
        "status": (frozenset(), frozenset({"target_request_id"})),
        "explain": (frozenset({"query"}), frozenset({"source_ids","dialogue","draft"})),
        "suggest": (frozenset({"line", "cursor", "shell_state"}), frozenset()),
        "retrieve": (frozenset({"query", "root_ids"}), frozenset({"cursor"})),
        "propose": (frozenset({"capability_id", "target_id", "arguments"}), frozenset()),
        "confirm": (frozenset({"proposal_id"}), frozenset()),
        "cancel": (frozenset({"target_request_id"}), frozenset()),
    }
    required, optional = schemas[operation]
    _validate_required_optional_keys(payload, required, optional, "payload")

    if operation == "status":
        if "target_request_id" in payload:
            _request_id(payload["target_request_id"])
    elif operation == "explain":
        _bounded_text(payload["query"], 4096, "query", allow_empty=False)
        if "draft" in payload and (payload["draft"] is not True or set(payload)!={"query","draft"}):
            raise ProtocolError("invalid_payload","Invalid draft")
        if "dialogue" in payload:
            from li.haven_context import validate
            if not validate(payload["dialogue"]):
                raise ProtocolError("invalid_payload","Invalid working context")
        if "source_ids" in payload:
            _validate_identifier_list(payload["source_ids"], "source_ids", max_count=32, max_length=128)
    elif operation == "suggest":
        line = _bounded_text(payload["line"], 4096, "line", allow_empty=True)
        cursor = payload["cursor"]
        if type(cursor) is not int or cursor < 0 or cursor > len(line):
            raise ProtocolError("invalid_payload", "Suggestion cursor is outside the current line")
        _validate_shell_state(payload["shell_state"])
        if context["client"] != "bash" or context["shell"] != "bash" or payload["shell_state"]["current_shell"] != "bash":
            raise ProtocolError("invalid_payload", "Suggestions require a Bash client context")
    elif operation == "retrieve":
        _bounded_text(payload["query"], 4096, "query", allow_empty=False)
        _validate_identifier_list(payload["root_ids"], "root_ids", max_count=32)
        if "cursor" in payload:
            _bounded_text(payload["cursor"], 512, "cursor", allow_empty=False)
    elif operation == "propose":
        _bounded_text(payload["capability_id"], 128, "capability_id", allow_empty=False)
        _bounded_text(payload["target_id"], 512, "target_id", allow_empty=False)
        _validate_arguments(payload["arguments"])
    elif operation == "confirm":
        _opaque_token(payload["proposal_id"], "proposal_id")
    elif operation == "cancel":
        _request_id(payload["target_request_id"])


def _validate_shell_state(value: object) -> None:
    if type(value) is not dict:
        raise ProtocolError("invalid_payload", "shell_state must be an object")
    _validate_exact_keys(value, frozenset({"cwd", "aliases", "functions", "current_shell"}), "shell_state")
    cwd = value.get("cwd")
    if cwd is not None:
        _bounded_text(cwd, 4096, "shell_state.cwd", allow_empty=False)
    for field_name in ("aliases", "functions"):
        mapping = value.get(field_name)
        if type(mapping) is not dict or len(mapping) > 64:
            raise ProtocolError("invalid_payload", f"shell_state.{field_name} must be a bounded object")
        for name, definition in mapping.items():
            if type(name) is not str or not _SHELL_NAME_RE.fullmatch(name):
                raise ProtocolError("invalid_payload", f"shell_state.{field_name} contains an invalid name")
            _bounded_text(definition, 2048, f"shell_state.{field_name} value", allow_empty=True)
    current_shell = value.get("current_shell")
    if type(current_shell) is not str or current_shell not in _SHELLS:
        raise ProtocolError("invalid_payload", "shell_state.current_shell is invalid")


def _validate_arguments(value: object) -> None:
    if type(value) is not dict or len(value) > 128:
        raise ProtocolError("invalid_payload", "arguments must be a bounded object")
    for key, item in value.items():
        if type(key) is not str or not _ARGUMENT_NAME_RE.fullmatch(key):
            raise ProtocolError("invalid_payload", "arguments contains an invalid name")
        if item is None or type(item) in (str, bool, int):
            if type(item) is str:
                _bounded_text(item, MAX_PAYLOAD_BYTES, "argument value", allow_empty=True)
            continue
        raise ProtocolError("invalid_payload", "arguments values must be JSON scalars")


def _validate_identifier_list(value: object, name: str, *, max_count: int, max_length: int = 128) -> None:
    if type(value) is not list or len(value) > max_count:
        raise ProtocolError("invalid_payload", f"{name} must be a bounded list")
    seen: set[str] = set()
    for item in value:
        if type(item) is not str or len(item) > max_length or not _OPAQUE_ID_RE.fullmatch(item):
            raise ProtocolError("invalid_payload", f"{name} contains an invalid identifier")
        if item in seen:
            raise ProtocolError("invalid_payload", f"{name} contains a duplicate identifier")
        seen.add(item)


def _request_id(value: object, *, response: bool = False) -> str:
    if type(value) is not str or not _REQUEST_ID_RE.fullmatch(value):
        code = "invalid_response" if response else "invalid_request"
        raise ProtocolError(code, "Request identifier is invalid")
    return value


def _opaque_token(value: object, field: str) -> str:
    if type(value) is not str or not _OPAQUE_TOKEN_RE.fullmatch(value):
        raise ProtocolError("invalid_payload", f"{field} is invalid")
    return value


def _bounded_text(value: object, maximum: int, field: str, *, allow_empty: bool) -> str:
    if not _is_bounded_text(value, maximum, allow_empty=allow_empty):
        raise ProtocolError("invalid_payload", f"{field} must be valid bounded text")
    if not _is_utf8(value):
        raise ProtocolError("invalid_payload", f"{field} must be valid UTF-8 text")
    return value


def _is_bounded_text(value: object, maximum: int, *, allow_empty: bool) -> bool:
    return type(value) is str and (allow_empty or bool(value)) and len(value) <= maximum


def _has_control_chars(value: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def _is_utf8(value: str) -> bool:
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return False
    return True


def _validate_exact_keys(value: dict[str, object], expected: frozenset[str], field: str) -> None:
    keys = set(value)
    if keys != expected:
        raise ProtocolError("invalid_request" if field in {"request", "context", "payload", "shell_state"} else "invalid_response", f"{field} fields are invalid")


def _validate_required_optional_keys(value: dict[str, object], required: frozenset[str], optional: frozenset[str], field: str) -> None:
    keys = set(value)
    if not required.issubset(keys) or not keys.issubset(required | optional):
        raise ProtocolError("invalid_payload", f"{field} fields are invalid")


def _validate_json_value(value: object, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise ProtocolError("invalid_json_value", "JSON nesting exceeds the supported depth")
    if value is None or type(value) in (bool, int):
        return
    if type(value) is float:
        if math.isfinite(value):
            return
        raise ProtocolError("invalid_json_value", "JSON numbers must be finite")
    if type(value) is str:
        if not _is_utf8(value):
            raise ProtocolError("invalid_json_value", "JSON text must be valid UTF-8")
        return
    if type(value) is list:
        for item in value:
            _validate_json_value(item, depth + 1)
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str or not _is_utf8(key):
                raise ProtocolError("invalid_json_value", "JSON object keys must be valid text")
            _validate_json_value(item, depth + 1)
        return
    raise ProtocolError("invalid_json_value", "Value is not representable as JSON")


def _json_bytes(value: object) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8", errors="strict")
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeEncodeError):
        raise ProtocolError("invalid_json_value", "Value cannot be encoded as safe JSON") from None


def _copy_json(value: object) -> object:
    if value is None or type(value) in (bool, int, float, str):
        return value
    if type(value) is list:
        return [_copy_json(item) for item in value]
    if type(value) is dict:
        return {key: _copy_json(item) for key, item in value.items()}
    raise ProtocolError("invalid_json_value", "Value is not representable as JSON")
