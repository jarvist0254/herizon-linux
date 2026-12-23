"""Authoritative mTLS controller for the Herizon sidecar plane.

Importing this module has no effect: nothing is bound, opened or written until
``SidecarController.start()`` or ``main()`` is called. Three listeners are
exposed and all of them are TLS-only, so there is no plaintext fallback path.

* enrollment  - server-authenticated TLS, one-use short-lived operator token
* worker      - mutually authenticated TLS, CERT_REQUIRED device credential
* management  - mutually authenticated TLS, CERT_REQUIRED operator credential

Worker and operator certificates are distinct credential roles: the identity
binding rule lives in sidecar_protocol so both planes agree on it.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import json
import socket
import ssl
import signal
import sys
from dataclasses import dataclass
from pathlib import Path

from li import sidecar_protocol as protocol
from li.sidecar_store import (
    DEFAULT_CLAIM_LEASE_SECONDS,
    DEFAULT_CREDENTIAL_TTL_SECONDS,
    DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
    DEFAULT_TOKEN_TTL_SECONDS,
    LedgerRefusal,
    SidecarLedger,
)

CONFIG_SCHEMA_VERSION = "herizon-sidecar-controller/1"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
TLS_HANDSHAKE_TIMEOUT_SECONDS = 5.0
SHUTDOWN_DRAIN_SECONDS = 1.0
MAX_DISPATCH_OFFER_SESSIONS = 64
MAX_DISPATCH_OFFERS_PER_SESSION = 64
DISPATCH_OFFER_IO_SECONDS = 2.0
_REQUIRED_CONFIG_KEYS = {
    "config_version", "ledger_path", "host", "enrollment_port", "worker_port", "management_port",
    "ca_bundle", "server_certificate", "server_key", "server_hostname",
}
_OPTIONAL_CONFIG_DEFAULTS = {
    "heartbeat_interval_seconds": DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
    "claim_lease_seconds": DEFAULT_CLAIM_LEASE_SECONDS,
    "token_ttl_seconds": DEFAULT_TOKEN_TTL_SECONDS,
    "credential_ttl_seconds": DEFAULT_CREDENTIAL_TTL_SECONDS,
    "allow_ephemeral_ports": False,
    "trusted_interface": None,
}


class SignalRegistrationError(RuntimeError):
    """The requested graceful-shutdown signal handler could not be installed."""


def _install_shutdown_signal_handlers(loop, stop_event, *, signal_api=signal, signal_numbers=None):
    numbers = tuple(signal_numbers if signal_numbers is not None else
                    (signal_api.SIGINT, signal_api.SIGTERM))
    allowed = {signal_api.SIGINT, signal_api.SIGTERM}
    if not numbers or len(set(numbers)) != len(numbers) or any(number not in allowed for number in numbers):
        raise SignalRegistrationError("only unique SIGINT/SIGTERM handlers are supported")
    previous = {}
    try:
        for number in numbers:
            previous[number] = signal_api.getsignal(number)
            signal_api.signal(number, lambda _signum, _frame: loop.call_soon_threadsafe(stop_event.set))
    except (OSError, ValueError, NotImplementedError) as error:
        rollback_errors = _restore_shutdown_signal_handlers(previous, signal_api=signal_api)
        failure = SignalRegistrationError(
            f"cannot install graceful shutdown signal: {error}; "
            f"rollback errors: {[type(item).__name__ for item in rollback_errors]}")
        failure.rollback_errors = tuple(rollback_errors)
        raise failure from error
    return previous


def _restore_shutdown_signal_handlers(previous, *, signal_api=signal):
    errors = []
    for number, handler in reversed(tuple(previous.items())):
        try:
            signal_api.signal(number, handler)
        except (OSError, ValueError, NotImplementedError) as error:
            errors.append(error)
    return errors


class ConfigError(ValueError):
    """Strict configuration refusal."""


@dataclass(frozen=True)
class ControllerConfig:
    ledger_path: Path
    host: str
    enrollment_port: int
    worker_port: int
    management_port: int
    ca_bundle: Path
    server_certificate: Path
    server_key: Path
    server_hostname: str
    heartbeat_interval_seconds: float
    claim_lease_seconds: float
    token_ttl_seconds: float
    credential_ttl_seconds: float
    allow_ephemeral_ports: bool
    trusted_interface: str | None

    @staticmethod
    def parse(raw: dict) -> "ControllerConfig":
        if not isinstance(raw, dict):
            raise ConfigError("controller configuration must be a JSON object")
        if raw.get("config_version") != CONFIG_SCHEMA_VERSION:
            raise ConfigError(f"unsupported controller configuration version {raw.get('config_version')!r}")
        missing = _REQUIRED_CONFIG_KEYS - set(raw)
        if missing:
            raise ConfigError("controller configuration is missing " + ",".join(sorted(missing)))
        unknown = set(raw) - _REQUIRED_CONFIG_KEYS - set(_OPTIONAL_CONFIG_DEFAULTS)
        if unknown:
            raise ConfigError("controller configuration has unknown keys " + ",".join(sorted(unknown)))
        values = {**_OPTIONAL_CONFIG_DEFAULTS, **raw}
        for name in ("ledger_path", "ca_bundle", "server_certificate", "server_key"):
            if not isinstance(values[name], str) or not values[name].strip():
                raise ConfigError(f"{name} must be an explicit path")
            values[name] = Path(values[name])
        host = values["host"]
        if not isinstance(host, str) or not host.strip():
            raise ConfigError("host must be an explicitly configured address")
        try:
            address = ipaddress.ip_address("127.0.0.1" if host == "localhost" else host)
        except ValueError as error:
            raise ConfigError("host must be a concrete IP literal; localhost maps to loopback") from error
        addresses = [address]
        values["host"] = str(address)
        if any(address.is_unspecified for address in addresses):
            raise ConfigError("wildcard/unspecified listener addresses are refused")
        if not all(address.is_loopback for address in addresses):
            interface = values["trusted_interface"]
            if not isinstance(interface, str) or not interface.strip():
                raise ConfigError("a non-loopback sidecar listener requires an explicit trusted_interface")
            if len(addresses) != 1 or not _interface_has_address(interface, str(addresses[0])):
                raise ConfigError("listener address is not assigned to the named trusted interface")
        for name in ("enrollment_port", "worker_port", "management_port"):
            port = values[name]
            if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65_535:
                raise ConfigError(f"{name} must be an integer port")
            if port == 0 and not bool(values["allow_ephemeral_ports"]):
                raise ConfigError(f"{name} may only be ephemeral when allow_ephemeral_ports is true")
        if len({values["enrollment_port"], values["worker_port"], values["management_port"]}) != 3 \
                and 0 not in (values["enrollment_port"], values["worker_port"], values["management_port"]):
            raise ConfigError("sidecar listeners require three distinct ports")
        for name in ("heartbeat_interval_seconds", "claim_lease_seconds", "token_ttl_seconds",
                     "credential_ttl_seconds"):
            value = values[name]
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 < float(value) <= 86_400:
                raise ConfigError(f"{name} must be a finite positive number of seconds")
        if not isinstance(values["server_hostname"], str) or not values["server_hostname"].strip():
            raise ConfigError("server_hostname is required for hostname verification")
        if not isinstance(values["allow_ephemeral_ports"], bool):
            raise ConfigError("allow_ephemeral_ports must be a boolean")
        return ControllerConfig(**{key: values[key] for key in ControllerConfig.__dataclass_fields__})

    @classmethod
    def load(cls, path: Path) -> "ControllerConfig":
        text = Path(path).read_text(encoding="utf-8")
        if len(text.encode("utf-8")) > 65_536:
            raise ConfigError("controller configuration exceeds the size bound")
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as error:
            raise ConfigError(f"controller configuration is not valid JSON: {error}") from error
        return cls.parse(raw)

    def check(self) -> None:
        """Validate referenced material without binding a listener or launching anything."""
        for name in ("ca_bundle", "server_certificate", "server_key"):
            path = getattr(self, name)
            if not path.is_file():
                raise ConfigError(f"{name} does not resolve to a file: {path}")
        build_server_context(self, require_client_certificate=True)


def build_server_context(config: ControllerConfig, *, require_client_certificate: bool) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.options |= ssl.OP_NO_COMPRESSION
    context.load_verify_locations(cafile=str(config.ca_bundle))
    context.load_cert_chain(certfile=str(config.server_certificate), keyfile=str(config.server_key))
    if require_client_certificate:
        context.verify_mode = ssl.CERT_REQUIRED
    else:
        # Enrollment is server-authenticated only: no client certificate is requested,
        # but plaintext is still impossible and the token is the authorization.
        context.verify_mode = ssl.CERT_NONE
    return context


def build_client_context(ca_bundle: Path, *, certificate: Path | None = None, key: Path | None = None,
                         check_hostname: bool = True) -> ssl.SSLContext:
    """Client context for the agent and the operator CLI; hostname verification stays on."""
    if check_hostname is not True:
        raise ValueError("hostname verification is mandatory on the sidecar plane: no insecure fallback")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    context.load_verify_locations(cafile=str(ca_bundle))
    if (certificate is None) != (key is None):
        raise ValueError("a client certificate requires its matching key")
    if certificate is not None:
        context.load_cert_chain(certfile=str(certificate), keyfile=str(key))
    return context


@dataclass
class WorkerSession:
    device_id: str
    writer: asyncio.StreamWriter
    fingerprint: str
    identity_uri: str
    session_id: str
    runtime_session_id: str | None = None
    heartbeat_session_id: str | None = None
    heartbeat_sequence: float | None = None
    heartbeat_metrics: dict | None = None
    sequence: int = 0
    _lock: asyncio.Lock = None  # type: ignore[assignment]

    def __post_init__(self):
        self._lock = asyncio.Lock()

    async def send(self, message: dict) -> None:
        async with self._lock:
            self.writer.write(protocol.encode(message))
            await self.writer.drain()

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.writer.close()


def _interface_has_address(interface: str, address: str) -> bool:
    """Return true only when the exact interface owns the concrete bind address."""
    try:
        import psutil
        return any(item.address.split("%", 1)[0] == address
                   for item in psutil.net_if_addrs().get(interface, ()))
    except (ImportError, OSError, ValueError):
        return False


class _TrackedTLSProtocol(asyncio.StreamReaderProtocol):
    """Own a raw accepted socket before TLS completes, then hand streams to a handler."""
    def __init__(self, owner, reader, context, handler):
        super().__init__(reader, loop=asyncio.get_running_loop())
        self.owner = owner
        self.reader = reader
        self.context = context
        self.handler = handler
        self.raw_transport = None

    def connection_made(self, transport):
        transport.pause_reading()
        self.raw_transport = transport
        self.owner._raw_transports.add(transport)
        self.owner._track(self._serve(transport))

    async def _serve(self, transport):
        writer = None
        tls_transport = None
        try:
            loop = asyncio.get_running_loop()
            tls_transport = await loop.start_tls(
                transport, self, self.context, server_side=True,
                ssl_handshake_timeout=TLS_HANDSHAKE_TIMEOUT_SECONDS)
            if tls_transport is None:
                return
            self.owner._raw_transports.discard(transport)
            self.raw_transport = None
            asyncio.StreamReaderProtocol.connection_made(self, tls_transport)
            writer = asyncio.StreamWriter(tls_transport, self, self.reader, loop)
            self.owner._writers.add(writer)
            await self.handler(self.reader, writer)
        except (ConnectionError, OSError, ssl.SSLError, asyncio.CancelledError):
            pass
        finally:
            self.owner._raw_transports.discard(transport)
            if writer is not None:
                self.owner._writers.discard(writer)
                with contextlib.suppress(Exception):
                    writer.close()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(writer.wait_closed(), timeout=SHUTDOWN_DRAIN_SECONDS)
            elif tls_transport is not None:
                tls_transport.close()
            else:
                transport.close()


class SidecarController:
    """Durable ledger front door; every effect it produces is audited."""

    def __init__(self, config: ControllerConfig, ledger: SidecarLedger | None = None):
        self.config = config
        self.ledger = ledger or SidecarLedger(config.ledger_path)
        self.sessions: dict[str, WorkerSession] = {}
        self.administrator_sessions: dict[str, asyncio.StreamWriter] = {}
        self._servers: list[asyncio.base_events.Server] = []
        self._raw_transports: set[asyncio.Transport] = set()
        self._writers: set[asyncio.StreamWriter] = set()
        self._cancel_requests: dict[str, set[str]] = {}
        self._connections: set[asyncio.Task] = set()
        self._needs_recovery = True
        self.recovery_summary: dict | None = None
        self.started_at = protocol.now()

    # ------------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._servers:
            raise RuntimeError("controller listeners are already started")
        address = ipaddress.ip_address(self.config.host)
        if not address.is_loopback and not _interface_has_address(self.config.trusted_interface, str(address)):
            raise ConfigError("listener address is no longer assigned to the trusted interface")
        enrollment = build_server_context(self.config, require_client_certificate=False)
        worker = build_server_context(self.config, require_client_certificate=True)
        management = build_server_context(self.config, require_client_certificate=True)
        if self._needs_recovery:
            self.reconcile_on_start()
        loop = asyncio.get_running_loop()
        async def bind(context, handler, port):
            def factory():
                reader = asyncio.StreamReader(limit=protocol.MAX_FRAME_BYTES + 64)
                return _TrackedTLSProtocol(self, reader, context, handler)
            return await loop.create_server(factory, self.config.host, port)
        try:
            for context, handler, port in (
                    (enrollment, self._handle_enrollment, self.config.enrollment_port),
                    (worker, self._handle_worker, self.config.worker_port),
                    (management, self._handle_management, self.config.management_port)):
                self._servers.append(await bind(context, handler, port))
        except BaseException:
            await self.stop()
            raise

    @property
    def ports(self) -> dict[str, int]:
        names = ("enrollment", "worker", "management")
        return {name: server.sockets[0].getsockname()[1] for name, server in zip(names, self._servers)}

    async def stop(self) -> None:
        self._needs_recovery = True
        servers = tuple(self._servers)
        for server in servers:
            server.close()
        self._servers = []
        for transport in tuple(self._raw_transports):
            transport.close()
        for session in list(self.sessions.values()):
            session.close()
        self.sessions.clear()
        for writer in self.administrator_sessions.values():
            with contextlib.suppress(Exception):
                writer.close()
        self.administrator_sessions.clear()
        for writer in tuple(self._writers):
            with contextlib.suppress(Exception):
                writer.close()
        connection_tasks = tuple(self._connections)
        for task in connection_tasks:
            task.cancel()
        listener_tasks = {asyncio.create_task(server.wait_closed()) for server in servers}
        drain_tasks = set(connection_tasks) | listener_tasks
        try:
            if drain_tasks:
                _, pending = await asyncio.wait(drain_tasks, timeout=SHUTDOWN_DRAIN_SECONDS)
                if pending:
                    pending_listeners = len(pending & listener_tasks)
                    pending_connections = len(pending & set(connection_tasks))
                    raise TimeoutError(
                        f"controller shutdown drain timed out: {pending_listeners} listener(s), "
                        f"{pending_connections} owned connection(s) did not drain")
            for task in listener_tasks:
                task.result()
        finally:
            unfinished_listeners = [task for task in listener_tasks if not task.done()]
            for task in unfinished_listeners:
                task.cancel()
            if listener_tasks:
                await asyncio.gather(*listener_tasks, return_exceptions=True)

    async def serve(self, *, stop_after_seconds: float | None = None) -> None:
        await self.start()
        try:
            if stop_after_seconds is None:
                await asyncio.Future()
            else:
                await asyncio.sleep(stop_after_seconds)
        finally:
            await self.stop()

    def reconcile_on_start(self) -> dict:
        """Controller restart reads its durable ledger before admitting new work."""
        self.recovery_summary = self.ledger.recover()
        self._needs_recovery = False
        return self.recovery_summary

    # ---------------------------------------------------------------------- operator API
    def register_device(self, *, operator_id: str, device_id: str, device_class: str,
                        state_persisted: bool) -> dict:
        return self.ledger.register_device(operator_id=operator_id, device_id=device_id,
                                           device_class=device_class, state_persisted=state_persisted)

    def issue_enrollment_token(self, *, operator_id: str, device_id: str,
                               ttl_seconds: float | None = None) -> dict:
        return self.ledger.issue_enrollment_token(
            operator_id=operator_id, device_id=device_id,
            ttl_seconds=self.config.token_ttl_seconds if ttl_seconds is None else ttl_seconds)

    def dispatch_job(self, *, operator_id: str, request_key: str, template_id: str, params: dict,
                     deadline_seconds: float, target_device_id: str | None = None) -> tuple[dict, bool]:
        return self.ledger.dispatch(operator_id=operator_id, request_key=request_key, template_id=template_id,
                                    params=params, deadline_seconds=deadline_seconds,
                                    target_device_id=target_device_id)

    def cancel_job(self, *, operator_id: str, job_id: str, reason: str) -> dict:
        job = self.ledger.cancel(operator_id=operator_id, job_id=job_id, reason=reason)
        if job.get("claimed_by"):
            self._cancel_requests.setdefault(job["claimed_by"], set()).add(job_id)
        return job

    def revoke_credential(self, *, operator_id: str, fingerprint: str) -> dict:
        return self.ledger.revoke_credential(operator_id=operator_id, fingerprint=fingerprint)

    def rotate_credential(self, *, operator_id: str, device_id: str, fingerprint: str) -> dict:
        return self.ledger.rotate_credential(operator_id=operator_id, device_id=device_id,
                                             fingerprint=fingerprint,
                                             ttl_seconds=self.config.credential_ttl_seconds)

    async def push_dispatch(self, job: dict) -> bool:
        """Offer a dispatched job to a connected sidecar so it can race for the claim."""
        job_id = job.get("job_id")
        device_id = job.get("target_device_id") or job.get("claimed_by")
        if not isinstance(job_id, str) or not device_id:
            return False
        session = self.sessions.get(device_id)
        if session is None:
            return False
        current = await asyncio.to_thread(self.ledger.job, job_id)
        if current["state"] != "dispatched" or current["deadline_at"] <= protocol.now():
            return False
        if current.get("target_device_id") not in (None, device_id):
            return False
        return await self._send_dispatch_batch(session, [current]) == 1

    def _authorize_worker_session(self, session: WorkerSession) -> dict:
        """Revalidate the current ledger credential before this session has an effect."""
        if self.sessions.get(session.device_id) is not session:
            raise LedgerRefusal("identity_mismatch", "worker session is no longer current")
        record = self.ledger.authorize_credential(fingerprint=session.fingerprint,
                                                  role=protocol.ROLE_WORKER,
                                                  subject_id=session.device_id)
        if (record.get("fingerprint") != session.fingerprint
                or record.get("device_id") != session.device_id
                or record.get("identity_uri") != session.identity_uri):
            raise LedgerRefusal("identity_mismatch", "worker session no longer matches its registered credential")
        return record

    def _retire_worker_session(self, session: WorkerSession) -> None:
        if self.sessions.get(session.device_id) is session:
            self.sessions.pop(session.device_id, None)
        session.close()

    async def _offer_dispatches(self, session: WorkerSession) -> int:
        """Reoffer only durable, still-dispatched work to this exact authorized session."""
        if self.sessions.get(session.device_id) is not session:
            return 0
        try:
            await asyncio.to_thread(self._authorize_worker_session, session)
        except LedgerRefusal:
            self._retire_worker_session(session)
            raise
        jobs = await asyncio.to_thread(self.ledger.dispatch_offers,
                                       device_id=session.device_id,
                                       limit=MAX_DISPATCH_OFFERS_PER_SESSION)
        return await self._send_dispatch_batch(session, jobs)

    async def _send_dispatch_batch(self, session: WorkerSession, jobs: list[dict]) -> int:
        if self.sessions.get(session.device_id) is not session:
            return 0
        async def send_batch() -> int:
            sent = 0
            for job in jobs:
                if self.sessions.get(session.device_id) is not session:
                    break
                try:
                    await asyncio.to_thread(self._authorize_worker_session, session)
                except LedgerRefusal:
                    self._retire_worker_session(session)
                    raise
                await session.send(_dispatch_message(session.device_id, job))
                sent += 1
            return sent
        try:
            return await asyncio.wait_for(send_batch(), timeout=DISPATCH_OFFER_IO_SECONDS)
        except (asyncio.TimeoutError, ConnectionError, OSError, ssl.SSLError):
            # Retire only this exact failed session. Ledger state remains dispatched.
            if self.sessions.get(session.device_id) is session:
                self.sessions.pop(session.device_id, None)
                session.close()
            return 0

    async def _offer_current_sessions(self, *, target_device_id: str | None) -> None:
        if target_device_id is not None:
            session = self.sessions.get(target_device_id)
            sessions = [] if session is None else [session]
        else:
            sessions = list(self.sessions.values())[:MAX_DISPATCH_OFFER_SESSIONS]
        tasks = [asyncio.create_task(self._offer_dispatches(session)) for session in sessions]
        if not tasks:
            return
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
            for task in tasks:
                if task.cancelled():
                    raise asyncio.CancelledError()
                error = task.exception() if task.done() else None
                if error is not None:
                    raise error
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    # ------------------------------------------------------------------------- framing
    @staticmethod
    async def _read(reader: asyncio.StreamReader, decoder: protocol.FrameDecoder) -> dict:
        while True:
            for message in decoder.feed(b""):
                return message
            chunk = await reader.read(65_536)
            if not chunk:
                raise protocol.ProtocolError("malformed_json", "peer closed the connection")
            for message in decoder.feed(chunk):
                return message

    async def _refuse(self, writer: asyncio.StreamWriter, device_id: str, code: str, detail: str,
                      job_id: str | None = None) -> None:
        with contextlib.suppress(Exception):
            writer.write(protocol.encode(protocol.refusal(device_id=device_id, job_id=job_id,
                                                          code=code, detail=detail)))
            await writer.drain()

    def _track(self, coro) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self._connections.add(task)
        def completed(done):
            self._connections.discard(done)
            if done.cancelled():
                return
            error = done.exception()
            if error is not None:
                done.get_loop().call_exception_handler({
                    "message": "owned sidecar connection task failed",
                    "exception": error,
                    "task": done,
                })
        task.add_done_callback(completed)
        return task

    # ------------------------------------------------------------------ enrollment plane
    async def _handle_enrollment(self, reader, writer) -> None:
        decoder = protocol.FrameDecoder()
        try:
            message = await self._read(reader, decoder)
            if message["kind"] != "enroll_request":
                await self._refuse(writer, _UNKNOWN_DEVICE, "wrong_plane",
                                   f"{message['kind']} is not accepted on the enrollment plane")
                return
            record = await asyncio.to_thread(
                self.ledger.enroll,
                device_id=message["device_id"], enrollment_token=message["enrollment_token"],
                fingerprint=message["credential_fingerprint"], device_class=message["device_class"],
                state_persisted=message["state_persisted"], hardware=message["hardware"],
                credential_ttl_seconds=self.config.credential_ttl_seconds)
            ack = protocol.build(
                "enroll_ack", device_id=message["device_id"], session_id=protocol.new_id(),
                credential_fingerprint=record["fingerprint"], credential_uri=record["identity_uri"],
                issued_at=record["issued_at"], expires_at=record["expires_at"],
                heartbeat_interval_seconds=self.config.heartbeat_interval_seconds,
                claim_lease_seconds=self.config.claim_lease_seconds)
            writer.write(protocol.encode(ack))
            await writer.drain()
        except (protocol.ProtocolError, LedgerRefusal) as error:
            await self._refuse(writer, _UNKNOWN_DEVICE, _code(error), _safe_detail(error))
        except (ConnectionError, OSError, ssl.SSLError):
            return
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    # ---------------------------------------------------------------------- worker plane
    async def _handle_worker(self, reader, writer) -> None:
        decoder = protocol.FrameDecoder()
        session: WorkerSession | None = None
        try:
            session = self._bind_worker(writer)
            previous = self.sessions.get(session.device_id)
            if previous is not None and previous is not session:
                previous.close()
            self.sessions[session.device_id] = session
            while True:
                message = await self._read(reader, decoder)
                await asyncio.to_thread(self._authorize_worker_session, session)
                job_id = message.get("job_id")
                if protocol.direction(message["kind"]) != "agent":
                    await session.send(protocol.refusal(device_id=session.device_id, job_id=job_id,
                                                        code="wrong_direction",
                                                        detail="agent-plane message expected"))
                    continue
                if protocol.plane(message["kind"]) != "worker":
                    await session.send(protocol.refusal(device_id=session.device_id, job_id=job_id,
                                                        code="wrong_plane",
                                                        detail="worker plane message expected"))
                    continue
                if message["device_id"] != session.device_id:
                    await session.send(protocol.refusal(device_id=session.device_id, job_id=job_id,
                                                        code="identity_mismatch",
                                                        detail="messages must carry the session device id"))
                    continue
                try:
                    reply = await asyncio.to_thread(self._on_worker_message, session, message)
                except (protocol.ProtocolError, LedgerRefusal, KeyError, ValueError) as error:
                    if isinstance(error, LedgerRefusal) and error.code in {
                            "credential_revoked", "credential_expired", "unauthorized_role",
                            "identity_mismatch", "unregistered_device"}:
                        raise
                    # A refused request answers its own waiter; the session stays usable.
                    await session.send(protocol.refusal(device_id=session.device_id, job_id=job_id,
                                                        code=_code(error), detail=_safe_detail(error)))
                    continue
                if reply is not None:
                    await session.send(reply)
                    if message["kind"] == "heartbeat" and self.sessions.get(session.device_id) is session:
                        await self._offer_dispatches(session)
        except protocol.ProtocolError as error:
            if session is not None:
                await self._refuse(writer, session.device_id, error.code, error.detail)
        except (LedgerRefusal, KeyError, ValueError) as error:
            if session is not None:
                await self._refuse(writer, session.device_id, _code(error), _safe_detail(error))
        except (ConnectionError, asyncio.IncompleteReadError, ssl.SSLError):
            pass
        finally:
            if session is not None and self.sessions.get(session.device_id) is session:
                self.sessions.pop(session.device_id, None)
            with contextlib.suppress(Exception):
                writer.close()

    def _bind_worker(self, writer: asyncio.StreamWriter) -> WorkerSession:
        """Refuse any worker connection whose credential is not registered and active."""
        tls = writer.get_extra_info("ssl_object")
        if tls is None:
            raise LedgerRefusal("insecure_transport", "the worker plane only accepts TLS connections")
        certificate = tls.getpeercert()
        der = tls.getpeercert(binary_form=True)
        if not der:
            raise LedgerRefusal("credential_mismatch", "no peer certificate was presented")
        fingerprint = protocol.fingerprint_of_der(der)
        identity = protocol.peer_identity(certificate)
        if identity is None:
            raise LedgerRefusal("identity_mismatch", "worker credential carries no sidecar identity URI")
        role, device_id = identity
        if role != protocol.ROLE_WORKER:
            raise LedgerRefusal("unauthorized_role", f"certificate role {role} may not use the worker plane")
        record = self.ledger.authorize_credential(fingerprint=fingerprint, role=protocol.ROLE_WORKER,
                                                 subject_id=device_id)
        if record["device_id"] != device_id:
            raise LedgerRefusal("identity_mismatch", "credential is bound to another device")
        return WorkerSession(device_id=device_id, writer=writer, fingerprint=fingerprint,
                             identity_uri=record["identity_uri"], session_id=protocol.new_id())

    def _on_worker_message(self, session: WorkerSession, message: dict) -> dict | None:
        self._authorize_worker_session(session)
        kind = message["kind"]
        device_id = session.device_id
        if kind == "runtime_report":
            if self.sessions.get(device_id) is not session:
                raise LedgerRefusal("identity_mismatch", "runtime report came from a superseded worker session")
            if message["session_id"] != session.runtime_session_id:
                if session.runtime_session_id is not None:
                    raise LedgerRefusal("identity_mismatch", "runtime report changed its bound session id")
                session.runtime_session_id = message["session_id"]
            report = self.ledger.record_runtime_report(
                message, authenticated_device_id=device_id,
                authenticated_session_id=session.runtime_session_id)
            return protocol.build("runtime_ack", device_id=device_id,
                                  session_id=report["session_id"], sequence=report["sequence"],
                                  collected_at=report["collected_at"], duplicate=report["duplicate"])
        if kind == "heartbeat":
            # Sequence numbers belong to this authenticated connection's bound agent
            # session. A replay must not turn old measurements into a fresh report.
            if (session.heartbeat_session_id is not None
                    and message["session_id"] != session.heartbeat_session_id):
                raise LedgerRefusal("identity_mismatch", "heartbeat changed its bound session id")
            sequence = message["sequence"]
            duplicate = session.heartbeat_sequence == sequence
            if session.heartbeat_sequence is not None and (
                    sequence < session.heartbeat_sequence
                    or duplicate and message["metrics"] != session.heartbeat_metrics):
                raise LedgerRefusal("duplicate_conflict", "heartbeat sequence regressed or changed its facts")
            if not duplicate:
                self.ledger.heartbeat(device_id=device_id, metrics=message["metrics"],
                                      sequence=sequence)
                session.heartbeat_session_id = message["session_id"]
                session.heartbeat_sequence = sequence
                session.heartbeat_metrics = dict(message["metrics"])
            pending = sorted(self._cancel_requests.get(device_id, ()))
            return protocol.build("heartbeat_ack", device_id=device_id, sequence=sequence,
                                  commands=pending)
        if kind == "claim_request":
            outcome = self.ledger.claim(job_id=message["job_id"], device_id=device_id,
                                        lease_seconds=message["lease_seconds"])
            if not outcome["granted"]:
                return protocol.build("claim_denied", device_id=device_id, job_id=message["job_id"],
                                      reason=outcome["reason"])
            job = outcome["job"]
            return protocol.build("claim_grant", device_id=device_id, job_id=job["job_id"],
                                  claim_id=outcome["claim_id"], claim_expires_at=outcome["claim_expires_at"],
                                  template_id=job["template_id"], params=json.loads(job["params_json"]),
                                  deadline_at=job["deadline_at"])
        if kind == "execution_ack":
            job = self.ledger.persist_ack(job_id=message["job_id"], device_id=device_id,
                                          claim_id=message["claim_id"], argv_sha256=message["argv_sha256"])
            return protocol.build("ack_received", device_id=device_id, job_id=message["job_id"],
                                  claim_id=message["claim_id"], state=job["state"])
        if kind == "progress":
            job = self.ledger.note_progress(job_id=message["job_id"], device_id=device_id,
                                            claim_id=message["claim_id"], phase=message["phase"],
                                            stdout_bytes=message["stdout_bytes"])
            return protocol.build("ack_received", device_id=device_id, job_id=job["job_id"],
                                  claim_id=message["claim_id"], state=job["state"])
        if kind == "result":
            record, duplicate = self.ledger.record_result(
                job_id=message["job_id"], device_id=device_id, claim_id=message["claim_id"],
                result_id=message["result_id"], outcome=message["outcome"], exit_code=message["exit_code"],
                started_at=message["started_at"], finished_at=message["finished_at"],
                stdout_sha256=message["stdout_sha256"], stderr_sha256=message["stderr_sha256"],
                artifacts=message["artifacts"], require_artifact_bytes=True)
            self._cancel_requests.get(device_id, set()).discard(message["job_id"])
            return protocol.build("result_ack", device_id=device_id, job_id=message["job_id"],
                                  result_id=record["result_id"], duplicate=duplicate, state=record["outcome"])
        if kind in {"artifact_offer", "artifact_chunk"}:
            identity = {"job_id": message["job_id"], "device_id": device_id,
                        "claim_id": message["claim_id"], "path": message["path"]}
            if kind == "artifact_offer":
                status = self.ledger.offer_artifact(**identity, sha256=message["sha256"],
                                                    bytes_count=message["bytes"])
            else:
                status = self.ledger.store_artifact_chunk(**identity, offset=message["offset"],
                                data=protocol.decode_artifact_chunk(message["data_b64"]))
            return protocol.build("artifact_ack", device_id=device_id, job_id=message["job_id"],
                                  request_kind=kind, **status)
        if kind == "reconcile_request":
            directives = self.ledger.reconcile(device_id=device_id, pending=message["pending"])
            for item in directives:
                if item["action"] in {"already_recorded", "uncertain_hold"}:
                    self._cancel_requests.get(device_id, set()).discard(item["job_id"])
            return protocol.build("reconcile_response", device_id=device_id, directives=directives)
        raise protocol.ProtocolError("unknown_command", kind)

    # -------------------------------------------------------------------- management plane
    async def _handle_management(self, reader, writer) -> None:
        decoder = protocol.FrameDecoder()
        operator_id: str | None = None
        credential_fingerprint: str | None = None
        last_message: dict | None = None
        reply_written_for_message = False
        try:
            tls = writer.get_extra_info("ssl_object")
            if tls is None:
                raise LedgerRefusal("insecure_transport", "management requires TLS")
            der = tls.getpeercert(binary_form=True)
            if not der:
                raise LedgerRefusal("credential_mismatch", "no operator certificate was presented")
            identity = protocol.peer_identity(tls.getpeercert())
            if identity is None or identity[0] != protocol.ROLE_OPERATOR:
                raise LedgerRefusal("unauthorized_role", "an operator credential is required")
            credential_fingerprint = protocol.fingerprint_of_der(der)
            operator_id = identity[1]
            self.ledger.authorize_credential(fingerprint=credential_fingerprint,
                                             role=protocol.ROLE_OPERATOR, subject_id=operator_id)
            self.administrator_sessions[operator_id] = writer
            while True:
                last_message = None
                reply_written_for_message = False
                message = await self._read(reader, decoder)
                last_message = message
                self.ledger.authorize_credential(fingerprint=credential_fingerprint,
                                                 role=protocol.ROLE_OPERATOR, subject_id=operator_id)
                if protocol.message_plane(message["kind"]) != "management" \
                        or protocol.message_direction(message["kind"]) != "operator":
                    writer.write(protocol.encode(protocol.admin_refusal(
                        operator_id=operator_id, request_key="rejected", operation="job_status",
                        code="wrong_plane", detail="management message expected")))
                    reply_written_for_message = True
                    await writer.drain()
                    continue
                if message["operator_id"] != operator_id:
                    raise protocol.ProtocolError("identity_mismatch", "operator id does not match credential")
                reply = await asyncio.to_thread(self._on_admin_message, message)
                writer.write(protocol.encode(reply))
                reply_written_for_message = True
                await writer.drain()
                if message["operation"] == "dispatch_job" and reply.get("outcome") == "ok":
                    record = json.loads(reply["record_json"])
                    await self._offer_current_sessions(target_device_id=record.get("target_device_id"))
        except (protocol.ProtocolError, LedgerRefusal, KeyError, ValueError) as error:
            if reply_written_for_message:
                raise
            if operator_id is not None and last_message is not None:
                with contextlib.suppress(Exception):
                    request_key = last_message.get("request_key", "rejected") if last_message else "rejected"
                    operation = last_message.get("operation", "job_status") if last_message else "job_status"
                    writer.write(protocol.encode(protocol.admin_refusal(
                        operator_id=operator_id, request_key=request_key, operation=operation,
                        code=_code(error), detail=_safe_detail(error))))
                    await writer.drain()
        except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError):
            pass
        finally:
            if (operator_id is not None
                    and self.administrator_sessions.get(operator_id) is writer):
                self.administrator_sessions.pop(operator_id, None)
            with contextlib.suppress(Exception):
                writer.close()

    def _on_admin_message(self, message: dict) -> dict:
        operation = message["operation"]
        arguments = protocol.validate_arguments(operation, message["arguments"])
        operator_id = message["operator_id"]
        try:
            if operation == "register_device":
                record = self.register_device(operator_id=operator_id, **arguments)
            elif operation == "issue_enrollment_token":
                record = self.ledger.issue_enrollment_token(operator_id=operator_id, **arguments)
            elif operation == "dispatch_job":
                job, created = self.dispatch_job(operator_id=operator_id, **arguments)
                record = {**job, "created": created}
            elif operation == "cancel_job":
                record = self.cancel_job(operator_id=operator_id, **arguments)
            elif operation == "revoke_credential":
                record = self.revoke_credential(operator_id=operator_id, **arguments)
            elif operation == "rotate_credential":
                record = self.rotate_credential(operator_id=operator_id, **arguments)
            elif operation == "device_status":
                record = self.ledger.device(**arguments)
                report = self.ledger.metrics(arguments["device_id"])
                record.update(metrics=report["metrics"], metrics_collected_at=report["collected_at"],
                              metrics_sequence=report["sequence"], metrics_source=report["source"])
            else:
                record = self.ledger.job(**arguments)
        except (LedgerRefusal, KeyError, ValueError) as error:
            return protocol.admin_refusal(operator_id=operator_id, request_key=message["request_key"],
                                         operation=operation, code=_code(error), detail=_safe_detail(error))
        return protocol.admin_ack(operator_id=operator_id, request_key=message["request_key"],
                                  operation=operation, record=record)


_UNKNOWN_DEVICE = "00000000-0000-4000-8000-000000000000"


def _dispatch_message(device_id: str, job: dict) -> dict:
    return protocol.build("dispatch", device_id=device_id, job_id=job["job_id"],
                          dispatch_digest=job["payload_sha256"], template_id=job["template_id"],
                          params=json.loads(job["params_json"]), deadline_at=job["deadline_at"])


def _code(error) -> str:
    code = getattr(error, "code", None)
    if isinstance(code, str) and code in protocol.REFUSAL_CODES:
        return code
    if isinstance(code, str) and code:
        return "invalid_value"
    return "invalid_value"


def _safe_detail(error) -> str:
    return str(error)[:512]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="li.sidecar_controller")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--check-config", action="store_true",
                        help="validate configuration and credential material without binding a listener")
    parser.add_argument("--run-seconds", type=float, default=None,
                        help="serve for a finite window and stop (test/runtime stop hook)")
    parser.add_argument("--reconcile-on-start", action="store_true",
                        help="read the durable ledger and hold interrupted work uncertain before serving")
    args = parser.parse_args(argv)
    try:
        config = ControllerConfig.load(args.config)
    except (ConfigError, OSError) as error:
        print(f"CONFIG_REFUSED {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    if args.check_config:
        try:
            config.check()
        except (ConfigError, ssl.SSLError, OSError) as error:
            print(f"CONFIG_REFUSED {type(error).__name__}: {error}", file=sys.stderr)
            return 2
        print(f"CONFIG_OK host={config.host} ledger={config.ledger_path}")
        return 0
    try:
        controller = SidecarController(config)
    except (ConfigError, ssl.SSLError, OSError, ValueError) as error:
        print(f"CONTROLLER_REFUSED {type(error).__name__}: {error}", file=sys.stderr)
        return 3
    if args.reconcile_on_start:
        summary = controller.reconcile_on_start()
        print(f"RECONCILED uncertain={len(summary['uncertain'])} released={len(summary['released'])}")

    async def run() -> None:
        stop_event = asyncio.Event()
        previous = {}
        primary_error = None
        try:
            loop = asyncio.get_running_loop()
            previous = _install_shutdown_signal_handlers(loop, stop_event)
            await controller.start()
            ports = controller.ports
            print(f"CONTROLLER_READY enrollment_port={ports['enrollment']} worker_port={ports['worker']} "
                  f"management_port={ports['management']}", flush=True)
            if args.run_seconds is None:
                await stop_event.wait()
            elif args.run_seconds <= 0:
                await asyncio.sleep(args.run_seconds)
            else:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=args.run_seconds)
                except asyncio.TimeoutError:
                    pass
        finally:
            primary_error = sys.exc_info()[1]
            cleanup_error = None
            try:
                await controller.stop()
            except BaseException as error:
                cleanup_error = error
            restore_errors = _restore_shutdown_signal_handlers(previous)
            if primary_error is None:
                if cleanup_error is not None:
                    raise cleanup_error
                if restore_errors:
                    raise restore_errors[0]

    try:
        asyncio.run(run())
    except SignalRegistrationError as error:
        print(f"CONTROLLER_STOPPED {type(error).__name__}: {error}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        pass
    print("CONTROLLER_STOPPED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
