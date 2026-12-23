"""Versioned closed-shape wire protocol for the Herizon sidecar plane.

Frames are a four-byte big-endian length prefix followed by canonical JSON.
Every message carries a protocol version and an exact field set: an unknown
version, an unknown kind, an unknown field or a missing field is refused rather
than coerced. Node and job identity is a stable UUID, and the certificate
identity binding rule lives here so the controller and the agent cannot drift.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
import struct
import time
import uuid

PROTOCOL_VERSION = "herizon-sidecar/1"
SUPPORTED_PROTOCOL_VERSIONS = frozenset({PROTOCOL_VERSION})
MAX_FRAME_BYTES = 1_048_576
MAX_RECORD_BYTES = 60_000
MAX_LIST_ITEMS = 32
MAX_MAP_ITEMS = 16
MAX_ARTIFACT_CHUNK_BYTES = 32_768
MAX_RUNTIME_TEMPLATES = 64
MAX_RUNTIME_JOBS = 32
LENGTH_PREFIX = struct.Struct(">I")

_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# Same request-key alphabet WorkStore uses for its idempotent request keys.
_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_TOKEN = re.compile(r"[A-Za-z0-9._:-]{16,128}")
_METRIC_KEY = re.compile(r"[a-z_]{1,32}")
_PARAM_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
_ARTIFACT_PATH = re.compile(r"[A-Za-z0-9._/-]{1,255}")

# The only metric names a peer may report. A name outside this set is a fabricated or
# smuggled field, not a system fact, so it is refused rather than stored.
METRIC_NAMES = (
    "cpu_percent", "cpu_cores", "ram_used_bytes", "ram_total_bytes", "storage_used_bytes",
    "storage_total_bytes", "network_rx_bytes", "network_tx_bytes", "agent_uptime_seconds",
)

IDENTITY_URI_PREFIX = "urn:herizon:sidecar:v1:"
ROLE_WORKER = "worker"
ROLE_OPERATOR = "operator"
ROLE_CONTROLLER = "controller"
CERT_ROLES = (ROLE_WORKER, ROLE_OPERATOR, ROLE_CONTROLLER)

ENVELOPE_KEYS = frozenset({"protocol_version", "kind", "message_id", "sent_at"})

OUTCOMES = ("completed", "failed", "cancelled", "deadline_exceeded", "refused")
DENY_REASONS = ("not_dispatched", "lease_held", "foreign_device", "expired", "unknown_job", "reconcile_hold")
LEDGER_STATES = ("dispatched", "claimed", "acknowledged", "running", "completed", "failed", "cancelled",
                 "deadline_exceeded", "refused", "uncertain", "released")
PENDING_STATES = ("acked", "executing", "result_pending")
DIRECTIVES = ("resend_result", "already_recorded", "uncertain_hold", "reclaim")
ADMIN_OPERATIONS = ("register_device", "issue_enrollment_token", "dispatch_job", "cancel_job",
                    "revoke_credential", "rotate_credential", "device_status", "job_status")
REFUSAL_CODES = ("unsupported_protocol_version", "unknown_message_kind", "unknown_field", "missing_field",
                 "invalid_value", "wrong_direction", "wrong_plane", "unregistered_device", "credential_revoked",
                 "credential_expired", "credential_mismatch", "identity_mismatch", "frame_too_large",
                 "malformed_json", "duplicate_conflict", "unauthorized_role", "unknown_job", "not_dispatched",
                 "lease_held", "expired", "reconcile_hold", "foreign_device", "template_refused",
                 "path_escape", "insecure_transport", "unknown_command", "none")

_ENVELOPE = {
    "protocol_version": "version",
    "kind": "kind",
    "message_id": "id",
    "sent_at": "timestamp",
}

# kind -> (direction, plane, {field: validator token})
SHAPES: dict[str, tuple[str, str, dict[str, str]]] = {
    # Enrollment arrives over server-authenticated TLS before a session exists. The
    # credential itself is provisioned out of band; possession is proven by the
    # mutually authenticated handshake that follows, and the one-use token is the
    # authorization that binds it to a registered device.
    "enroll_request": ("agent", "enrollment", {
        **_ENVELOPE,
        "device_id": "id", "enrollment_token": "token", "credential_fingerprint": "digest",
        "device_class": "device_class", "state_persisted": "bool", "hardware": "facts",
    }),
    "enroll_ack": ("controller", "enrollment", {
        **_ENVELOPE,
        "device_id": "id", "session_id": "id", "credential_fingerprint": "digest",
        "credential_uri": "text", "issued_at": "timestamp", "expires_at": "timestamp",
        "heartbeat_interval_seconds": "seconds", "claim_lease_seconds": "seconds",
    }),
    # Worker plane: mutually authenticated with a registered device credential.
    "heartbeat": ("agent", "worker", {
        **_ENVELOPE,
        "device_id": "id", "session_id": "id", "sequence": "count", "metrics": "facts",
    }),
    "heartbeat_ack": ("controller", "worker", {
        **_ENVELOPE,
        "device_id": "id", "sequence": "count", "commands": "id_list",
    }),
    "runtime_report": ("agent", "worker", {
        **_ENVELOPE, "device_id": "id", "session_id": "id", "sequence": "count",
        "runtime_uptime_seconds": "count", "workload_template_ids": "key_list",
        "workload_template_count": "integer_count", "workload_templates_truncated": "bool",
        "current_job_ids": "id_list", "recent_events": "runtime_events",
        "current_job_count": "integer_count", "current_jobs_truncated": "bool",
        "recent_refusals": "runtime_refusals", "model_catalog": "not_configured",
        "privileged_helper": "not_configured",
    }),
    "runtime_ack": ("controller", "worker", {
        **_ENVELOPE, "device_id": "id", "session_id": "id", "sequence": "count",
        "collected_at": "timestamp", "duplicate": "bool",
    }),
    "dispatch": ("controller", "worker", {
        **_ENVELOPE,
        "device_id": "id", "job_id": "id", "dispatch_digest": "digest", "template_id": "key",
        "params": "params", "deadline_at": "timestamp",
    }),
    "claim_request": ("agent", "worker", {
        **_ENVELOPE,
        "device_id": "id", "job_id": "id", "lease_seconds": "seconds",
    }),
    "claim_grant": ("controller", "worker", {
        **_ENVELOPE,
        "device_id": "id", "job_id": "id", "claim_id": "id", "claim_expires_at": "timestamp",
        "template_id": "key", "params": "params", "deadline_at": "timestamp",
    }),
    "claim_denied": ("controller", "worker", {
        **_ENVELOPE,
        "device_id": "id", "job_id": "id", "reason": "deny_reason",
    }),
    # Persisted by the agent before the subprocess starts and by the controller before it replies.
    "execution_ack": ("agent", "worker", {
        **_ENVELOPE,
        "device_id": "id", "job_id": "id", "claim_id": "id", "argv_sha256": "digest",
        "prepared_at": "timestamp",
    }),
    "ack_received": ("controller", "worker", {
        **_ENVELOPE,
        "device_id": "id", "job_id": "id", "claim_id": "id", "state": "ledger_state",
    }),
    "progress": ("agent", "worker", {
        **_ENVELOPE,
        "device_id": "id", "job_id": "id", "claim_id": "id", "phase": "text", "stdout_bytes": "count",
    }),
    "result": ("agent", "worker", {
        **_ENVELOPE,
        "device_id": "id", "job_id": "id", "claim_id": "id", "result_id": "id", "outcome": "outcome",
        "exit_code": "nullable_int", "started_at": "timestamp", "finished_at": "timestamp",
        "stdout_sha256": "digest", "stderr_sha256": "digest", "artifacts": "artifacts",
    }),
    "artifact_offer": ("agent", "worker", {
        **_ENVELOPE, "device_id": "id", "job_id": "id", "claim_id": "id",
        "path": "artifact_path", "sha256": "digest", "bytes": "byte_count",
    }),
    "artifact_chunk": ("agent", "worker", {
        **_ENVELOPE, "device_id": "id", "job_id": "id", "claim_id": "id",
        "path": "artifact_path", "offset": "byte_count", "data_b64": "artifact_chunk",
    }),
    "artifact_ack": ("controller", "worker", {
        **_ENVELOPE, "device_id": "id", "job_id": "id", "request_kind": "artifact_request",
        "path": "artifact_path", "sha256": "digest", "bytes": "byte_count",
        "offset": "byte_count", "complete": "bool",
    }),
    "result_ack": ("controller", "worker", {
        **_ENVELOPE,
        "device_id": "id", "job_id": "id", "result_id": "id", "duplicate": "bool", "state": "ledger_state",
    }),
    "cancel": ("controller", "worker", {
        **_ENVELOPE,
        "device_id": "id", "job_id": "id", "reason": "text",
    }),
    "reconcile_request": ("agent", "worker", {
        **_ENVELOPE,
        "device_id": "id", "pending": "pending_list",
    }),
    "reconcile_response": ("controller", "worker", {
        **_ENVELOPE,
        "device_id": "id", "directives": "directive_list",
    }),
    "refusal": ("controller", "worker", {
        **_ENVELOPE,
        "device_id": "id", "job_id": "nullable_id", "code": "refusal_code", "detail": "text",
    }),
    # Management plane: operator credentials only, never a worker credential.
    "admin_request": ("operator", "management", {
        **_ENVELOPE,
        "operator_id": "text", "request_key": "key", "operation": "admin_operation", "arguments": "arguments",
    }),
    "admin_ack": ("controller", "management", {
        **_ENVELOPE,
        "operator_id": "text", "request_key": "key", "operation": "admin_operation",
        "outcome": "admin_outcome", "code": "none_or_code", "detail": "text",
        "record_sha256": "digest", "record_json": "json_string",
    }),
}

# operation -> exact closed argument shape
ADMIN_ARGUMENTS: dict[str, dict[str, str]] = {
    "register_device": {"device_id": "id", "device_class": "device_class", "state_persisted": "bool"},
    "issue_enrollment_token": {"device_id": "id", "ttl_seconds": "seconds"},
    "dispatch_job": {"request_key": "key", "template_id": "key", "params": "params",
                     "deadline_seconds": "seconds", "target_device_id": "nullable_id"},
    "cancel_job": {"job_id": "id", "reason": "text"},
    "revoke_credential": {"fingerprint": "digest"},
    "rotate_credential": {"device_id": "id", "fingerprint": "digest"},
    "device_status": {"device_id": "id"},
    "job_status": {"job_id": "id"},
}

_MESSAGE_KINDS = tuple(SHAPES)
_ENROLLMENT_KINDS = frozenset(kind for kind, (_, plane, _) in SHAPES.items() if plane == "enrollment")
_WORKER_KINDS = frozenset(kind for kind, (_, plane, _) in SHAPES.items() if plane == "worker")
_MANAGEMENT_KINDS = frozenset(kind for kind, (_, plane, _) in SHAPES.items() if plane == "management")
MESSAGE_KINDS = _MESSAGE_KINDS


class ProtocolError(ValueError):
    """Refusal of a message that is not an exact, supported closed shape."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def new_id() -> str:
    return str(uuid.uuid4())


def is_id(value) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def now() -> float:
    return time.time()


def canonical_json(value) -> str:
    """The single serialization convention shared by digest, ledger and wire."""
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ProtocolError("invalid_value", f"{value!r} is not strict JSON serializable") from error


def digest_json(value) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_text(value) -> bool:
    return (isinstance(value, str) and 1 <= len(value) <= 512 and value == value.strip()
            and not any(ord(char) < 32 for char in value))


def _is_enum(*allowed):
    return lambda value: isinstance(value, str) and value in allowed


def _is_list(item_check, maximum=MAX_LIST_ITEMS):
    return lambda value: (isinstance(value, list) and len(value) <= maximum
                          and all(item_check(item) for item in value))


def _is_closed(field_check):
    def check(value):
        return (isinstance(value, dict) and set(value) == set(field_check)
                and all(field_check[name](item) for name, item in value.items()))
    return check


def _is_artifact_path(value) -> bool:
    if not isinstance(value, str) or _ARTIFACT_PATH.fullmatch(value) is None:
        return False
    parts = value.replace("\\", "/").split("/")
    return not any(part in ("", ".", "..") for part in parts) and not value.startswith("/")


def decode_artifact_chunk(value: str) -> bytes:
    """Canonical bounded base64, checked before allocating decoded bytes."""
    if not isinstance(value, str) or not 0 < len(value) <= 4 * ((MAX_ARTIFACT_CHUNK_BYTES + 2) // 3):
        raise ProtocolError("invalid_value", "artifact chunk exceeds its byte bound or is empty")
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ProtocolError("invalid_value", "artifact chunk is not base64") from error
    if not 0 < len(data) <= MAX_ARTIFACT_CHUNK_BYTES or base64.b64encode(data).decode("ascii") != value:
        raise ProtocolError("invalid_value", "artifact chunk is not canonical bounded base64")
    return data


def _is_artifact_chunk(value) -> bool:
    try:
        decode_artifact_chunk(value)
        return True
    except ProtocolError:
        return False


def _is_json_object(value: str) -> bool:
    try:
        return isinstance(json.loads(value), dict)
    except (TypeError, ValueError):
        return False


_CHECK_DIGEST = lambda value: isinstance(value, str) and bool(_DIGEST.fullmatch(value))
_CHECK_COUNT = lambda value: _finite(value) and value >= 0
_CHECK_BYTES = lambda value: isinstance(value, int) and not isinstance(value, bool) and value >= 0
_CHECK_FACT = lambda value: value == "unknown" or (_finite(value) and value >= 0)
_CHECK_PENDING_STATE = _is_enum(*PENDING_STATES)
_CHECK_DIRECTIVE = _is_enum(*DIRECTIVES)
_CHECK_PARAMS = lambda value: (isinstance(value, dict) and len(value) <= MAX_MAP_ITEMS
                               and all(_PARAM_KEY.fullmatch(str(name)) and (
                                   isinstance(item, (int, float, bool))
                                   or (isinstance(item, str) and _is_text(item)))
                                   for name, item in value.items()))
_CHECK_FACTS = lambda value: (isinstance(value, dict) and len(value) <= MAX_MAP_ITEMS
                              and all(name in METRIC_NAMES and _CHECK_FACT(item)
                                      for name, item in value.items()))
_CHECK_JSON_STRING = lambda value: (isinstance(value, str)
                                    and len(value.encode("utf-8")) <= MAX_RECORD_BYTES
                                    and _is_json_object(value))
_CHECK_ARTIFACT = _is_closed({"path": _is_artifact_path, "sha256": _CHECK_DIGEST, "bytes": _CHECK_BYTES})
_CHECK_PENDING_ITEM = _is_closed({"job_id": is_id, "claim_id": is_id, "result_id": is_id,
                                  "state": _CHECK_PENDING_STATE})
_CHECK_DIRECTIVE_ITEM = _is_closed({"job_id": is_id, "action": _CHECK_DIRECTIVE})
RUNTIME_REPORT_CODES = frozenset(REFUSAL_CODES) | frozenset({
    "unknown", "state_integrity", "job_task_failed", "integrity_failure", "transport_closed",
    "cleanup_failure", "transport_close_incomplete",
})
_CHECK_RUNTIME_EVENT = _is_closed({"kind": _is_text, "job_id": lambda value: value is None or is_id(value),
                                   "reported_at": _CHECK_COUNT})
_CHECK_RUNTIME_REFUSAL = _is_closed({"code": lambda value: value in RUNTIME_REPORT_CODES,
                                     "job_id": lambda value: value is None or is_id(value),
                                     "reported_at": _CHECK_COUNT})

_VALIDATORS = {
    "version": _is_enum(*SUPPORTED_PROTOCOL_VERSIONS),
    "kind": _is_text,
    "id": is_id,
    "nullable_id": lambda value: value is None or is_id(value),
    "digest": _CHECK_DIGEST,
    "token": lambda value: isinstance(value, str) and bool(_TOKEN.fullmatch(value)),
    "key": lambda value: isinstance(value, str) and bool(_KEY.fullmatch(value)),
    "text": _is_text,
    "bool": lambda value: isinstance(value, bool),
    "timestamp": _CHECK_COUNT,
    "count": _CHECK_COUNT,
    "integer_count": lambda value: isinstance(value, int) and not isinstance(value, bool) and value >= 0,
    "seconds": lambda value: _finite(value) and 0 < value <= 86_400,
    "nullable_int": lambda value: value is None or (isinstance(value, int) and not isinstance(value, bool)),
    "device_class": _is_enum("persistent", "diskless"),
    "outcome": _is_enum(*OUTCOMES),
    "deny_reason": _is_enum(*DENY_REASONS),
    "ledger_state": _is_enum(*LEDGER_STATES),
    "pending_state": _CHECK_PENDING_STATE,
    "directive": _CHECK_DIRECTIVE,
    "refusal_code": _is_enum(*REFUSAL_CODES),
    "admin_operation": _is_enum(*ADMIN_OPERATIONS),
    "admin_outcome": _is_enum("ok", "refused"),
    "none_or_code": _is_enum(*REFUSAL_CODES),
    "fact": _CHECK_FACT,
    "facts": _CHECK_FACTS,
    "params": _CHECK_PARAMS,
    "arguments": lambda value: isinstance(value, dict) and len(value) <= MAX_MAP_ITEMS,
    "id_list": _is_list(is_id),
    "key_list": _is_list(lambda value: isinstance(value, str) and bool(_KEY.fullmatch(value)), 64),
    "runtime_events": _is_list(_CHECK_RUNTIME_EVENT, 8),
    "runtime_refusals": _is_list(_CHECK_RUNTIME_REFUSAL, 8),
    "not_configured": _is_enum("not_configured"),
    "json_string": _CHECK_JSON_STRING,
    "artifacts": _is_list(_CHECK_ARTIFACT),
    "artifact_path": _is_artifact_path,
    "byte_count": _CHECK_BYTES,
    "artifact_chunk": _is_artifact_chunk,
    "artifact_request": _is_enum("artifact_offer", "artifact_chunk"),
    "pending_list": _is_list(_CHECK_PENDING_ITEM),
    "directive_list": _is_list(_CHECK_DIRECTIVE_ITEM),
}


def message_shape(kind: str) -> dict[str, str]:
    if kind not in SHAPES:
        raise ProtocolError("unknown_message_kind", str(kind))
    return SHAPES[kind][2]


def message_direction(kind: str) -> str:
    if kind not in SHAPES:
        raise ProtocolError("unknown_message_kind", str(kind))
    return SHAPES[kind][0]


def message_plane(kind: str) -> str:
    if kind not in SHAPES:
        raise ProtocolError("unknown_message_kind", str(kind))
    return SHAPES[kind][1]


def validate_params(params) -> dict:
    """The single bound every workload parameter set must satisfy, ledger and agent alike."""
    if not _VALIDATORS["params"](params):
        raise ProtocolError("invalid_value", "params must be a bounded map of scalar values")
    return dict(params)


def validate_artifacts(artifacts) -> list[dict]:
    """Artifact rows are relative paths inside the job directory, hashed and sized."""
    if not _VALIDATORS["artifacts"](artifacts):
        raise ProtocolError("invalid_value", "artifact rows must be relative paths with sha256 and bytes")
    if len({item["path"] for item in artifacts}) != len(artifacts):
        raise ProtocolError("invalid_value", "artifact paths must be unique")
    return [dict(item) for item in artifacts]


def validate_arguments(operation: str, arguments) -> dict:
    shape = ADMIN_ARGUMENTS.get(operation)
    if shape is None:
        raise ProtocolError("unknown_command", str(operation))
    if not isinstance(arguments, dict):
        raise ProtocolError("invalid_value", "admin arguments must be a JSON object")
    missing = set(shape) - set(arguments)
    if missing:
        raise ProtocolError("missing_field", ",".join(sorted(missing)))
    unknown = set(arguments) - set(shape)
    if unknown:
        raise ProtocolError("unknown_field", ",".join(sorted(unknown)))
    for name, token in shape.items():
        if not _VALIDATORS[token](arguments[name]):
            raise ProtocolError("invalid_value", f"{name}={arguments[name]!r} is not a {token}")
    return dict(arguments)


def validate(message) -> dict:
    if not isinstance(message, dict):
        raise ProtocolError("invalid_value", "message must be a JSON object")
    kind = message.get("kind")
    if not isinstance(kind, str) or kind not in SHAPES:
        raise ProtocolError("unknown_message_kind", str(kind))
    shape = message_shape(kind)
    if message.get("protocol_version") not in SUPPORTED_PROTOCOL_VERSIONS:
        raise ProtocolError("unsupported_protocol_version", str(message.get("protocol_version")))
    missing = set(shape) - set(message)
    if missing:
        raise ProtocolError("missing_field", ",".join(sorted(missing)))
    unknown = set(message) - set(shape)
    if unknown:
        raise ProtocolError("unknown_field", ",".join(sorted(unknown)))
    for name, token in shape.items():
        if name == "kind":
            continue
        if not _VALIDATORS[token](message[name]):
            raise ProtocolError("invalid_value", f"{name}={message[name]!r} is not a {token}")
    if kind == "admin_request":
        validate_arguments(message["operation"], message["arguments"])
    elif kind == "admin_ack":
        if message["outcome"] == "ok" and message["code"] != "none":
            raise ProtocolError("invalid_value", "a successful admin record carries code none")
        if message["outcome"] == "refused" and message["code"] == "none":
            raise ProtocolError("invalid_value", "a refused admin record carries a refusal code")
    elif kind == "runtime_report":
        if (message["workload_template_count"] < len(message["workload_template_ids"])
                or message["workload_template_count"] < MAX_RUNTIME_TEMPLATES
                and message["workload_templates_truncated"]
                or message["workload_templates_truncated"]
                != (message["workload_template_count"] > MAX_RUNTIME_TEMPLATES)
                or message["current_job_count"] < len(message["current_job_ids"])
                or message["current_job_count"] < MAX_RUNTIME_JOBS and message["current_jobs_truncated"]
                or message["current_jobs_truncated"] != (message["current_job_count"] > MAX_RUNTIME_JOBS)
                or len(message["workload_template_ids"]) != min(message["workload_template_count"], MAX_RUNTIME_TEMPLATES)
                or len(message["current_job_ids"]) != min(message["current_job_count"], MAX_RUNTIME_JOBS)):
            raise ProtocolError("invalid_value", "runtime inventory counts and truncation flags disagree")
    return dict(message)


def build(kind: str, *, message_id: str | None = None, sent_at: float | None = None, **fields) -> dict:
    if kind not in SHAPES:
        raise ProtocolError("unknown_message_kind", str(kind))
    message = {"protocol_version": PROTOCOL_VERSION, "kind": kind,
               "message_id": message_id or new_id(), "sent_at": now() if sent_at is None else sent_at}
    message.update(fields)
    return validate(message)


def admin_request(*, operator_id: str, request_key: str, operation: str, arguments: dict,
                  message_id: str | None = None, sent_at: float | None = None) -> dict:
    return build("admin_request", message_id=message_id, sent_at=sent_at, operator_id=operator_id,
                 request_key=request_key, operation=operation,
                 arguments=validate_arguments(operation, arguments))


def admin_ack(*, operator_id: str, request_key: str, operation: str, record,
              message_id: str | None = None, sent_at: float | None = None) -> dict:
    record_json = canonical_json(record)
    return build("admin_ack", message_id=message_id, sent_at=sent_at, operator_id=operator_id,
                 request_key=request_key, operation=operation, outcome="ok", code="none",
                 detail="accepted", record_sha256=hashlib.sha256(record_json.encode("utf-8")).hexdigest(),
                 record_json=record_json)


def admin_refusal(*, operator_id: str, request_key: str, operation: str, code: str, detail: str,
                  message_id: str | None = None, sent_at: float | None = None) -> dict:
    return build("admin_ack", message_id=message_id, sent_at=sent_at, operator_id=operator_id,
                 request_key=request_key, operation=operation, outcome="refused",
                 code=code if code in REFUSAL_CODES else "invalid_value",
                 detail=(detail or "refused")[:512],
                 record_sha256=hashlib.sha256(b"{}").hexdigest(), record_json="{}")


def refusal(*, device_id: str, code: str, detail: str, job_id: str | None = None,
            message_id: str | None = None, sent_at: float | None = None) -> dict:
    return build("refusal", message_id=message_id, sent_at=sent_at, device_id=device_id,
                 job_id=job_id, code=code if code in REFUSAL_CODES else "invalid_value",
                 detail=(detail or code)[:512])


_REPLY_OWNER = {"claim_grant": "claim_request", "claim_denied": "claim_request",
                "ack_received": "execution_ack", "result_ack": "result",
                "heartbeat_ack": "heartbeat", "runtime_ack": "runtime_report",
                "reconcile_response": "reconcile_request"}


def direction(kind: str) -> str:
    """Which side of the session sends this kind."""
    if kind not in SHAPES:
        raise ProtocolError("unknown_message_kind", str(kind))
    return SHAPES[kind][0]


def plane(kind: str) -> str:
    """Which listener accepts this kind."""
    if kind not in SHAPES:
        raise ProtocolError("unknown_message_kind", str(kind))
    return SHAPES[kind][1]


def accepts_on_plane(kind: str, plane_name: str) -> bool:
    return plane(kind) == plane_name


def reply_owner(kind: str) -> str | None:
    """The agent request kind that a controller reply answers."""
    return _REPLY_OWNER.get(kind)


_JOB_BOUND_REPLIES = frozenset({"claim_grant", "claim_denied", "ack_received", "result_ack"})


def correlation_key(message: dict) -> tuple[str, str] | None:
    """Route a controller message to the single request waiting for it.

    Job-bound replies correlate on the job the request named, so a concurrent job
    cannot consume another job's answer; a refusal carries that same job id.
    """
    kind = message["kind"]
    if kind == "refusal":
        job_id = message.get("job_id")
        return ("refusal", job_id) if job_id else None
    if kind == "artifact_ack":
        return (message["request_kind"], message["job_id"])
    if kind == "heartbeat_ack":
        return ("heartbeat", str(message["sequence"]))
    if kind == "runtime_ack":
        return ("runtime_report", str(message["sequence"]))
    if kind == "reconcile_response":
        return ("reconcile_request", message["device_id"])
    owner = _REPLY_OWNER.get(kind)
    if owner is None:
        return None
    if kind in _JOB_BOUND_REPLIES:
        return (owner, message["job_id"])
    return (owner, message.get("device_id", ""))


def encode(message: dict) -> bytes:
    payload = canonical_json(validate(message)).encode("utf-8")
    if len(payload) > MAX_FRAME_BYTES:
        raise ProtocolError("frame_too_large", str(len(payload)))
    return LENGTH_PREFIX.pack(len(payload)) + payload


def decode(payload: bytes) -> dict:
    """Validate one record, framed or bare.

    ``FrameDecoder`` hands ``decode`` a single body, while a caller holding one whole
    frame gets the same answer; either way the bound is enforced before parsing and an
    unsupported version is refused here instead of being downgraded.
    """
    if len(payload) > MAX_FRAME_BYTES:
        raise ProtocolError("frame_too_large", str(len(payload)))
    body = payload
    if len(payload) >= LENGTH_PREFIX.size:
        size = LENGTH_PREFIX.unpack(payload[:LENGTH_PREFIX.size])[0]
        if size == len(payload) - LENGTH_PREFIX.size:
            body = payload[LENGTH_PREFIX.size:]
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProtocolError("malformed_json", str(error)) from error
    return validate(value)


class FrameDecoder:
    """Bounded incremental framing so a peer cannot stream an unbounded record."""

    def __init__(self):
        self._buffer = bytearray()

    def feed(self, chunk: bytes):
        if chunk:
            self._buffer.extend(chunk)
        if len(self._buffer) > LENGTH_PREFIX.size + MAX_FRAME_BYTES:
            raise ProtocolError("frame_too_large", str(len(self._buffer)))
        while len(self._buffer) >= LENGTH_PREFIX.size:
            size = LENGTH_PREFIX.unpack(bytes(self._buffer[:LENGTH_PREFIX.size]))[0]
            if size > MAX_FRAME_BYTES:
                raise ProtocolError("frame_too_large", str(size))
            end = LENGTH_PREFIX.size + size
            if len(self._buffer) < end:
                break
            frame = bytes(self._buffer[LENGTH_PREFIX.size:end])
            del self._buffer[:end]
            yield decode(frame)


def identity_uri(role: str, identifier: str) -> str:
    if role not in CERT_ROLES:
        raise ProtocolError("unauthorized_role", str(role))
    if not isinstance(identifier, str) or not identifier.strip():
        raise ProtocolError("identity_mismatch", "identity subject must not be empty")
    return f"{IDENTITY_URI_PREFIX}{role}/{identifier}"


def parse_identity_uri(uri) -> tuple[str, str] | None:
    if not isinstance(uri, str) or not uri.startswith(IDENTITY_URI_PREFIX):
        return None
    role, _, identifier = uri[len(IDENTITY_URI_PREFIX):].partition("/")
    if role not in CERT_ROLES or not identifier:
        return None
    return role, identifier


def peer_certificates(cert) -> list[tuple[str, str]]:
    """Every subjectAlternativeName entry a verified peer certificate presented."""
    if not isinstance(cert, dict):
        return []
    return [tuple(entry) for entry in (cert.get("subjectAltName") or ())]


def peer_identity(cert) -> tuple[str, str] | None:
    """One unambiguous registered identity URI carried by a verified peer certificate."""
    if not isinstance(cert, dict):
        return None
    identities = [parse_identity_uri(value) for kind, value in (cert.get("subjectAltName") or ())
                  if kind == "URI" and parse_identity_uri(value) is not None]
    return identities[0] if len(identities) == 1 else None


def verify_identity_binding(cert, role: str, identifier: str) -> str:
    """Refuse a peer certificate that is not bound to the expected role and identity."""
    parsed = peer_identity(cert)
    if parsed is None:
        raise ProtocolError("identity_mismatch", "peer certificate carries no sidecar identity URI")
    peer_role, peer_id = parsed
    if peer_role != role:
        raise ProtocolError("unauthorized_role", f"certificate role {peer_role} is not {role}")
    if peer_id != identifier:
        raise ProtocolError("identity_mismatch", f"certificate id {peer_id} is not {identifier}")
    return identity_uri(role, identifier)


def fingerprint_of_der(der) -> str:
    if not isinstance(der, (bytes, bytearray)) or not der:
        raise ProtocolError("invalid_value", "certificate DER must be non-empty bytes")
    return hashlib.sha256(bytes(der)).hexdigest()


def fingerprint_of_pem(pem) -> str:
    """SHA-256 of the DER form, computed with stdlib only."""
    if isinstance(pem, (bytes, bytearray)):
        pem = pem.decode("ascii")
    if not isinstance(pem, str):
        raise ProtocolError("invalid_value", "certificate PEM must be text")
    match = re.search(r"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", pem, re.S)
    if match is None:
        raise ProtocolError("invalid_value", "no PEM certificate block found")
    import base64
    try:
        der = base64.b64decode("".join(match.group(1).split()), validate=True)
    except Exception as error:  # noqa: BLE001 - any decode failure is a malformed fixture
        raise ProtocolError("invalid_value", f"certificate PEM is not valid base64: {type(error).__name__}") from error
    return fingerprint_of_der(der)
