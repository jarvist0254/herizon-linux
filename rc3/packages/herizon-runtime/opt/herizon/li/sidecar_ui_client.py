"""Authenticated framed-TCP operator client for the Herizon sidecar management plane.

Thin by design: it composes the frozen protocol helpers (``admin_request``, ``encode``,
``FrameDecoder``) with the frozen ``build_client_context`` and speaks to the existing
management listener only. There is no HTTP route, no second protocol, no plaintext path, no
in-process controller call and no ``SidecarController`` instance here. Hostname verification
is never a parameter — ``build_client_context`` is called with its mandatory default.

Every uncertainty fails closed and is *reported*, never retried: ``request_key`` is the
idempotency bound, so a silent retry with a fresh key could land the same effect twice.
Credential paths are redacted from any detail text so they can never reach a log or a card.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import ssl
from dataclasses import dataclass
from pathlib import Path

from li import sidecar_protocol as protocol
from li.sidecar_controller import build_client_context

PROTOCOL_VERSION = protocol.PROTOCOL_VERSION
MAX_FRAME_BYTES = protocol.MAX_FRAME_BYTES
READ_CHUNK_BYTES = 65_536

# D-5: the frozen management path carries no client-side deadline, so the operator plane
# owns one. It bounds connect, write and reply alike and never triggers a retry.
REQUEST_TIMEOUT_SECONDS = 10.0

# The operator client is read-and-dispatch only. register_device, issue_enrollment_token,
# revoke_credential and rotate_credential stay reachable to a CLI but not through a GUI
# control, so a misclick cannot mutate credentials or the fleet registry.
CLIENT_OPERATIONS = ("device_status", "job_status", "dispatch_job", "cancel_job")

# Refusals that mean "the operator is not who the plane expects", not "the device is odd".
AUTHENTICATION_CODES = ("insecure_transport", "credential_mismatch", "unauthorized_role",
                        "identity_mismatch")

# Local (never-on-the-wire) failure codes this client can report.
LOCAL_FAILURE_CODES = ("unknown_command", "unsupported_operation", "invalid_arguments",
                       "transport_failure", "tls_handshake_failed", "client_closed", "timeout",
                       "connection_closed", "correlation_mismatch", "invalid_reply",
                       "frame_too_large", "malformed_json", "session_aborted")

_NO_RETRY_CODES = ("timeout", "connection_closed", "correlation_mismatch", "invalid_reply",
                   "frame_too_large", "malformed_json")


class ClientError(ValueError):
    """A local refusal raised before any byte is encoded or written."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class OperatorEndpoint:
    """Where the management plane lives and which operator material authenticates to it."""

    host: str
    management_port: int
    server_hostname: str
    operator_id: str
    ca_bundle: Path
    certificate: Path
    key: Path

    def __post_init__(self) -> None:
        for name in ("host", "server_hostname", "operator_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ClientError("invalid_arguments", f"{name} must be a non-empty string")
        if isinstance(self.management_port, bool) or not isinstance(self.management_port, int):
            raise ClientError("invalid_arguments", "management_port must be an integer")
        if not 1 <= self.management_port <= 65_535:
            raise ClientError("invalid_arguments", "management_port must be a bound TCP port")
        for name in ("ca_bundle", "certificate", "key"):
            if not isinstance(getattr(self, name), Path):
                raise ClientError("invalid_arguments", f"{name} must be a path")

    def secret_paths(self) -> tuple[str, ...]:
        """The material that must never appear in a detail string or a card."""
        return (str(self.ca_bundle), str(self.certificate), str(self.key))


@dataclass(frozen=True)
class OperatorReply:
    """One request's outcome: protocol truth plus the client's own transport certainty."""

    operation: str
    request_key: str
    ok: bool
    code: str
    detail: str
    record: dict | None
    has_record: bool
    uncertain: bool
    authentication_failure: bool
    bytes_written: int

    @property
    def metrics_available(self) -> bool:
        """No admin operation carries metrics; this is a constant, not a heuristic."""
        return False

    @staticmethod
    def failure(operation: str, request_key: str, code: str, detail: str, *,
                bytes_written: int = 0, uncertain: bool = False) -> "OperatorReply":
        return OperatorReply(operation=operation, request_key=request_key, ok=False, code=code,
                             detail=detail, record=None, has_record=False,
                             uncertain=uncertain or code in _NO_RETRY_CODES,
                             authentication_failure=code in AUTHENTICATION_CODES,
                             bytes_written=bytes_written)

    @staticmethod
    def refused(operation: str, request_key: str, code: str, detail: str,
                bytes_written: int) -> "OperatorReply":
        """The plane answered; the effect did not land, so there is no postcondition doubt."""
        return OperatorReply(operation=operation, request_key=request_key, ok=False,
                             code=code if code in protocol.REFUSAL_CODES else "invalid_value",
                             detail=detail, record=None, has_record=False, uncertain=False,
                             authentication_failure=code in AUTHENTICATION_CODES,
                             bytes_written=bytes_written)

    @staticmethod
    def accepted(operation: str, request_key: str, record: dict, bytes_written: int) -> "OperatorReply":
        return OperatorReply(operation=operation, request_key=request_key, ok=True, code="none",
                             detail="accepted", record=record, has_record=True, uncertain=False,
                             authentication_failure=False, bytes_written=bytes_written)


@dataclass(frozen=True)
class AdminRequest:
    operation: str
    arguments: dict
    request_key: str


_PATHISH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|/(?:etc|usr|var|home|opt)/)[^\s'\"]*")


def _redact(text: str, endpoint: OperatorEndpoint | None) -> str:
    """Credential material never reaches a detail string, a log line or a card."""
    safe = str(text)
    if endpoint is not None:
        for secret in endpoint.secret_paths():
            if secret:
                safe = safe.replace(secret, "[redacted]")
    safe = _PATHISH.sub("[redacted]", safe)
    return safe[:512]


def _connect(endpoint: OperatorEndpoint, timeout: float):
    """The only transport shape this client knows: TLS to the management listener."""
    context = build_client_context(endpoint.ca_bundle, certificate=endpoint.certificate,
                                   key=endpoint.key)
    return asyncio.wait_for(
        asyncio.open_connection(endpoint.host, endpoint.management_port, ssl=context,
                                server_hostname=endpoint.server_hostname),
        timeout,
    )


class SidecarOperatorClient:
    """Synchronous façade over one TLS session per exchange, for a UI worker thread.

    D-4: the repo idiom is a daemon thread plus a Signal, not asyncio-in-Qt, so each
    exchange owns an ``asyncio.run`` and a single connection. The management plane is a
    strict request-then-one-reply channel with no server push, so holding a session open
    buys nothing and would collide with the controller's one-writer-per-operator_id map.
    """

    def __init__(self, endpoint: OperatorEndpoint, *, timeout: float = REQUEST_TIMEOUT_SECONDS,
                 connect=_connect) -> None:
        if not isinstance(endpoint, OperatorEndpoint):
            raise ClientError("invalid_arguments", "endpoint must be an OperatorEndpoint")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 86_400:
            raise ClientError("invalid_arguments", "timeout must be a positive number of seconds")
        if not callable(connect):
            raise ClientError("invalid_arguments", "connect must be callable")
        self.endpoint = endpoint
        self.timeout = float(timeout)
        self._connect = connect
        self._closed = False
        self.connection_attempts = 0
        self.bytes_written = 0

    # ------------------------------------------------------------------------- requests
    def prepare(self, operation: str, arguments: dict, request_key: str | None = None) -> tuple[AdminRequest, bytes]:
        """Build and encode locally. Nothing is opened, written or sent from here."""
        if not isinstance(operation, str) or operation not in protocol.ADMIN_OPERATIONS:
            # The protocol's own refusal, raised before encode: never on the wire.
            raise protocol.ProtocolError("unknown_command", str(operation))
        if operation not in CLIENT_OPERATIONS:
            raise ClientError("unsupported_operation", operation)
        if not isinstance(arguments, dict):
            raise ClientError("invalid_arguments", "arguments must be a JSON object")
        key = request_key or protocol.new_id()
        message = protocol.admin_request(operator_id=self.endpoint.operator_id, request_key=key,
                                         operation=operation, arguments=arguments)
        return AdminRequest(operation=operation, arguments=dict(arguments), request_key=key), protocol.encode(message)

    def request(self, operation: str, arguments: dict, request_key: str | None = None) -> OperatorReply:
        return self.exchange([AdminRequest(operation, arguments, request_key or protocol.new_id())])[0]

    def device_status(self, device_id: str) -> OperatorReply:
        return self.request("device_status", {"device_id": device_id})

    def job_status(self, job_id: str) -> OperatorReply:
        return self.request("job_status", {"job_id": job_id})

    def dispatch_job(self, *, request_key: str, template_id: str, params: dict,
                     deadline_seconds: float, target_device_id: str | None = None) -> OperatorReply:
        if not isinstance(request_key, str) or not request_key:
            raise ClientError("invalid_arguments", "a dispatch needs its idempotency request key")
        return self.request("dispatch_job", {
            "request_key": request_key, "template_id": template_id, "params": params,
            "deadline_seconds": deadline_seconds, "target_device_id": target_device_id,
        }, request_key)

    def cancel_job(self, *, request_key: str, job_id: str, reason: str) -> OperatorReply:
        if not isinstance(request_key, str) or not request_key:
            raise ClientError("invalid_arguments", "a cancel needs its idempotency request key")
        return self.request("cancel_job", {"job_id": job_id, "reason": reason}, request_key)

    def exchange(self, requests: list[AdminRequest]) -> list[OperatorReply]:
        """Encode everything first, then answer each request in order on one session."""
        answers: dict[int, OperatorReply] = {}
        live: list[tuple[int, AdminRequest, bytes]] = []
        for index, item in enumerate(requests):
            try:
                prepared, payload = self.prepare(item.operation, dict(item.arguments), item.request_key)
            except protocol.ProtocolError as error:
                # A wrong shape is refused before encode, so it can never reach the wire.
                answers[index] = OperatorReply.failure(item.operation, item.request_key,
                                                       getattr(error, "code", "invalid_value"),
                                                       _redact(error.detail or str(error), self.endpoint))
            except ClientError as error:
                answers[index] = OperatorReply.failure(item.operation, item.request_key, error.code,
                                                       _redact(error.detail, self.endpoint))
            else:
                live.append((index, prepared, payload))
        if self._closed:
            for index, prepared, _payload in live:
                answers[index] = OperatorReply.failure(prepared.operation, prepared.request_key,
                                                       "client_closed", "client is closed")
            live = []
        if live:
            replies = asyncio.run(self._exchange([(item, payload) for _index, item, payload in live]))
            for (index, _item, _payload), reply in zip(live, replies):
                answers[index] = reply
        return [answers[index] for index in range(len(requests))]

    @staticmethod
    def _aborted(item: AdminRequest) -> OperatorReply:
        """A request the session never wrote: reported, but carrying no postcondition doubt."""
        return OperatorReply.failure(item.operation, item.request_key, "session_aborted",
                                     "the session failed closed before this request was written")

    # ------------------------------------------------------------------------- transport
    async def _exchange(self, items: list[tuple[AdminRequest, bytes]]) -> list[OperatorReply]:
        replies: list[OperatorReply] = []
        try:
            reader, writer = await self._connect(self.endpoint, self.timeout)
        except ssl.SSLError as error:
            return [OperatorReply.failure(item.operation, item.request_key, "tls_handshake_failed",
                                          _redact(f"{type(error).__name__}: handshake refused", self.endpoint))
                    for item, _ in items]
        except (OSError, asyncio.TimeoutError, ValueError) as error:
            return [OperatorReply.failure(item.operation, item.request_key, "transport_failure",
                                          _redact(f"{type(error).__name__}: management connection failed",
                                                  self.endpoint))
                    for item, _ in items]
        self.connection_attempts += 1
        decoder = protocol.FrameDecoder()
        try:
            auth_failure = None
            try:
                get_extra_info = getattr(writer, "get_extra_info", None)
                if not callable(get_extra_info):
                    raise TypeError("writer has no TLS metadata interface")
                tls_peer = get_extra_info("ssl_object")
            except Exception:
                auth_failure = ("identity_mismatch", "peer TLS metadata is unavailable")
            else:
                if tls_peer is None:
                    auth_failure = ("insecure_transport", "management requires TLS")
                else:
                    try:
                        getpeercert = getattr(tls_peer, "getpeercert", None)
                        if not callable(getpeercert):
                            raise TypeError("TLS peer has no certificate interface")
                        identity = protocol.peer_identity(getpeercert())
                        if (not isinstance(identity, tuple) or len(identity) != 2
                                or not isinstance(identity[0], str)
                                or not isinstance(identity[1], str)
                                or not identity[1].strip()):
                            auth_failure = ("identity_mismatch",
                                            "peer certificate has no unambiguous sidecar identity URI")
                        elif identity[0] != protocol.ROLE_CONTROLLER:
                            auth_failure = ("unauthorized_role",
                                            f"certificate role {identity[0]} is not controller")
                    except Exception:
                        auth_failure = ("identity_mismatch",
                                        "peer certificate identity could not be verified")
            if auth_failure is not None:
                item = items[0][0]
                code, detail = auth_failure
                replies.append(OperatorReply.failure(item.operation, item.request_key, code,
                                                     _redact(detail, self.endpoint)))
                replies.extend(self._aborted(skipped) for skipped, _payload in items[1:])
            else:
                for position, (item, payload) in enumerate(items):
                    if self._closed:
                        replies.append(OperatorReply.failure(item.operation, item.request_key, "client_closed",
                                                             "closed before the request was written"))
                        continue
                    try:
                        writer.write(payload)
                        await writer.drain()
                    except (OSError, ssl.SSLError, RuntimeError) as error:
                        replies.append(OperatorReply.failure(item.operation, item.request_key, "transport_failure",
                                                             _redact(f"{type(error).__name__}: write failed",
                                                                     self.endpoint)))
                    else:
                        written = len(payload)
                        self.bytes_written += written
                        reply = await self._await_reply(reader, decoder, item, written)
                        replies.append(reply)
                        if reply.uncertain or reply.authentication_failure:
                            for skipped, _payload in items[position + 1:]:
                                replies.append(self._aborted(skipped))
                            break
        finally:
            self._shutdown(writer)
        return replies

    def _shutdown(self, writer) -> None:
        with contextlib.suppress(Exception):
            writer.close()

    async def _await_reply(self, reader, decoder, item: AdminRequest, written: int) -> OperatorReply:
        """Read until this request_key is answered; a mismatch or stall ends the session."""
        while True:
            try:
                chunk = await asyncio.wait_for(reader.read(READ_CHUNK_BYTES), self.timeout)
            except asyncio.TimeoutError:
                return OperatorReply.failure(item.operation, item.request_key, "timeout",
                                             f"no reply within {self.timeout:g} seconds; the effect is uncertain "
                                             "and was not retried",
                                             bytes_written=written, uncertain=True)
            except (OSError, ssl.SSLError) as error:
                return OperatorReply.failure(item.operation, item.request_key, "connection_closed",
                                             _redact(f"{type(error).__name__}: reply stream failed", self.endpoint),
                                             bytes_written=written, uncertain=True)
            if not chunk:
                return OperatorReply.failure(item.operation, item.request_key, "connection_closed",
                                             "peer closed before answering", bytes_written=written, uncertain=True)
            try:
                frames = list(decoder.feed(chunk))
            except protocol.ProtocolError as error:
                code = getattr(error, "code", "malformed_json")
                return OperatorReply.failure(item.operation, item.request_key, code,
                                             _redact(error.detail or str(error), self.endpoint),
                                             bytes_written=written, uncertain=True)
            if not frames:
                continue
            if len(frames) > 1:
                return OperatorReply.failure(item.operation, item.request_key, "invalid_reply",
                                             "the management plane answered more than once for one request",
                                             bytes_written=written, uncertain=True)
            return self._as_reply(frames[0], item, written)

    def _as_reply(self, message: dict, item: AdminRequest, written: int) -> OperatorReply:
        kind = message.get("kind")
        if kind != "admin_ack" or protocol.message_plane(kind) != "management" \
                or protocol.message_direction(kind) != "controller":
            return OperatorReply.failure(item.operation, item.request_key, "invalid_reply",
                                         f"a management reply was expected, not {kind}",
                                         bytes_written=written, uncertain=True)
        if message.get("request_key") != item.request_key:
            return OperatorReply.failure(item.operation, item.request_key, "correlation_mismatch",
                                         "reply request_key does not match the request",
                                         bytes_written=written, uncertain=True)
        if message.get("operation") != item.operation:
            return OperatorReply.failure(item.operation, item.request_key, "correlation_mismatch",
                                         "reply operation does not match the request",
                                         bytes_written=written, uncertain=True)
        if message.get("operator_id") != self.endpoint.operator_id:
            return OperatorReply.failure(item.operation, item.request_key, "identity_mismatch",
                                         "operator id does not match credential", bytes_written=written)
        code = message.get("code", "invalid_value")
        detail = str(message.get("detail", ""))[:512]
        if message.get("outcome") != "ok":
            return OperatorReply.refused(item.operation, item.request_key, code, detail, written)
        record_json = message.get("record_json", "{}")
        try:
            record = json.loads(record_json)
        except ValueError:
            return OperatorReply.failure(item.operation, item.request_key, "malformed_json",
                                         "the accepted record is not parsable", bytes_written=written,
                                         uncertain=True)
        if not isinstance(record, dict):
            return OperatorReply.failure(item.operation, item.request_key, "invalid_reply",
                                         "the accepted record is not an object", bytes_written=written,
                                         uncertain=True)
        # record_sha256 is the controller's; the client reads record_json and never re-derives it.
        return OperatorReply.accepted(item.operation, item.request_key, record, written)

    def close(self) -> None:
        """Cancellable-on-close: no new exchange starts, and queued items are refused in order."""
        self._closed = True

    @property
    def closed(self) -> bool:
        return self._closed
