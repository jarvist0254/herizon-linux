"""Client for the Herizon native search core.

Every future retrieval entry point (files, desktop search, terminal, assistant)
is meant to go through this one surface so they all see the same canonical
identity. The client can only send the typed actions the service declares; it
has no shell or network path. Its closed operation actions delegate typed file
effects through the authenticated core to a separate bounded worker. It validates the response envelope
as strictly as the service validates the request.

This surface deliberately has **no owner-policy mutation**. ``policy.set``,
``index.pause`` and ``index.resume`` are not methods of ``CoreClient``, are
refused by name before anything is sent, and are not in the action table this
endpoint accepts. An owner changes authority through the settings route, which
reaches the core as ``OwnerSettingsClient`` on the root-only owner endpoint, so
the peer identity behind the change is the authenticated settings helper rather
than whatever process happened to hold a retrieval socket.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import socket
import sys
import time
import uuid

from li import os_core_policy as policy
from li import os_core_service as service

CLIENT_NAME = "herizon-core-client"
OWNER_CLIENT_NAME = "herizon-core-owner-settings-client"
CONNECT_TIMEOUT_SECONDS = 10.0
RESPONSE_HEADER_KEYS = {"version", "type", "request_id", "action", "ok", "data", "error", "context", "peer"}


class CoreError(Exception):
    """A typed refusal from the service, or a protocol violation around it."""

    def __init__(self, code, message, *, context=None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.context = context


class CoreClient:
    def __init__(
        self,
        socket_path=policy.DEFAULT_SOCKET_PATH,
        *,
        timeout=CONNECT_TIMEOUT_SECONDS,
        protocol_version=service.PROTOCOL_VERSION,
    ):
        self.socket_path = policy.normalize_path(socket_path, field_name="socket_path")
        self.timeout = _validated_timeout(timeout)
        self.protocol_version = protocol_version

    # -- transport --
    def _connect(self):
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(self.timeout)
        try:
            connection.connect(self.socket_path)
        except OSError as exc:
            connection.close()
            raise CoreError("service_unreachable", f"cannot reach {self.socket_path}: {exc.strerror}") from exc
        return connection

    def call(self, action, **arguments):
        """One typed request per connection: no shell, no reuse, no ambiguity."""
        if action in service.OWNER_ONLY_ACTIONS:
            # Refused here as well as at the service, so that no retrieval-side
            # caller can be talked into carrying an owner change even against an
            # older core that still advertises the action.
            raise CoreError(
                "owner_authorization_required",
                f"{action} changes durable owner authority and is not available to this caller; "
                "an owner changes it from Settings, where the authorized settings helper presents "
                "its own kernel identity to the core's owner endpoint",
                context={"action": action, "owner_endpoint": policy.DEFAULT_OWNER_SOCKET_PATH},
            )
        if action not in service.REQUEST_SCHEMA:
            raise CoreError("unknown_action", f"{action!r} is not a declared typed operation")
        request = {"version": self.protocol_version, "request_id": _request_id(), "action": action}
        for key, value in arguments.items():
            if key not in service.REQUEST_SCHEMA[action]:
                raise CoreError("unknown_field", f"{action} does not declare {key!r}")
            if value is not None:
                request[key] = value
        payload = (json.dumps(request, sort_keys=True) + "\n").encode("utf-8")
        if len(payload) > service.MAX_REQUEST_BYTES:
            raise CoreError("payload_too_large", "encoded request exceeds the service bound")
        deadline = time.monotonic() + self.timeout
        connection = self._connect()
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("request deadline expired during connection setup")
            connection.settimeout(remaining)
            connection.sendall(payload)
            response = _recv_response(connection, deadline=deadline)
        except TimeoutError as exc:
            raise CoreError("request_timeout", "service request exceeded its deadline") from exc
        except OSError as exc:
            raise CoreError("connection_failed", f"service connection failed: {exc}") from exc
        finally:
            connection.close()
        return _check_envelope(response, request["request_id"])

    def data(self, action, **arguments):
        return self.call(action, **arguments)["data"]

    # -- typed surface --
    def ping(self):
        return self.data("ping")

    def status(self, *, detail="brief"):
        return self.data("status", detail=detail)

    def progress(self):
        return self.data("progress")

    def search(
        self,
        query,
        *,
        mode="auto",
        limit=service.search.DEFAULT_SEARCH_LIMIT,
        offset=0,
        kinds=None,
        mount_id=None,
        verify=service.search.VERIFY_DEFAULT,
    ):
        return self.data(
            "search",
            query=query,
            mode=mode,
            limit=limit,
            offset=offset,
            kinds=kinds,
            mount_id=mount_id,
            verify=verify,
        )

    def read(
        self,
        path,
        *,
        offset=0,
        max_bytes=service.search.DEFAULT_READ_BYTES,
        entry_id=None,
        expect_ino=None,
        expect_dev=None,
        expect_size=None,
        expect_mtime_ns=None,
        expect_hash=None,
    ):
        """Current bytes of one file. Refusals arrive as ``CoreError``."""
        data = self.data(
            "read",
            path=path,
            offset=offset,
            max_bytes=max_bytes,
            entry_id=entry_id,
            expect_ino=expect_ino,
            expect_dev=expect_dev,
            expect_size=expect_size,
            expect_mtime_ns=expect_mtime_ns,
            expect_hash=expect_hash,
        )
        payload = base64.b64decode(data.get("data_base64", ""))
        if len(payload) != data.get("read_bytes"):
            raise CoreError("invalid_response", "read length did not match the declared byte count")
        return {**{key: value for key, value in data.items() if key != "data_base64"}, "data": payload}

    def policy_status(self):
        return self.data("policy.status")

    def index_rescan(self, *, reason="client-request"):
        return self.data("index.rescan", reason=reason)

    def index_verify(self, *, limit=5000):
        return self.data("index.verify", limit=limit)


class OwnerSettingsClient:
    """The owner endpoint's only client: three actions, no retrieval surface.

    This is what the fixed root settings helper uses after an owner crosses the
    system authorization prompt. It is deliberately the mirror image of
    ``CoreClient``: searching, reading and rescanning are not reachable from it,
    and nothing here can be satisfied by a caller asserting that it is the owner.
    The core decides that from the peer's kernel identity on an endpoint that a
    nonroot process cannot even connect to, so using this class from an ordinary
    process is a refusal, not a shortcut.
    """

    def __init__(
        self,
        socket_path=policy.DEFAULT_OWNER_SOCKET_PATH,
        *,
        timeout=CONNECT_TIMEOUT_SECONDS,
        protocol_version=service.PROTOCOL_VERSION,
    ):
        self.socket_path = policy.normalize_path(socket_path, field_name="socket_path")
        self.timeout = _validated_timeout(timeout)
        self.protocol_version = protocol_version

    def _connect(self):
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(self.timeout)
        try:
            connection.connect(self.socket_path)
        except OSError as exc:
            connection.close()
            raise CoreError("service_unreachable", f"cannot reach {self.socket_path}: {exc.strerror}") from exc
        return connection

    def call(self, action, **arguments):
        if action not in service.OWNER_ONLY_ACTIONS:
            raise CoreError(
                "unknown_action",
                f"{action!r} is not an owner setting; this surface changes authority or pause state "
                "and retrieves nothing",
            )
        schema = service.OWNER_REQUEST_SCHEMA[action]
        request = {"version": self.protocol_version, "request_id": _request_id(), "action": action}
        for key, value in arguments.items():
            if key not in schema:
                raise CoreError("unknown_field", f"{action} does not declare {key!r}")
            if value is not None:
                request[key] = value
        payload = (json.dumps(request, sort_keys=True) + "\n").encode("utf-8")
        if len(payload) > service.MAX_REQUEST_BYTES:
            raise CoreError("payload_too_large", "encoded request exceeds the service bound")
        deadline = time.monotonic() + self.timeout
        connection = self._connect()
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("request deadline expired during connection setup")
            connection.settimeout(remaining)
            connection.sendall(payload)
            response = _recv_response(connection, deadline=deadline)
        except TimeoutError as exc:
            raise CoreError("request_timeout", "service request exceeded its deadline") from exc
        except OSError as exc:
            raise CoreError("connection_failed", f"service connection failed: {exc}") from exc
        finally:
            connection.close()
        return _check_envelope(response, request["request_id"])

    def data(self, action, **arguments):
        return self.call(action, **arguments)["data"]

    def policy_set(
        self,
        *,
        mode=None,
        roots=None,
        exclusions=None,
        indexing_paused=None,
        expected_generation=None,
    ):
        return self.data(
            "policy.set",
            mode=mode,
            roots=roots,
            exclusions=exclusions,
            indexing_paused=indexing_paused,
            expected_generation=expected_generation,
        )

    def index_pause(self):
        return self.data("index.pause")

    def index_resume(self):
        return self.data("index.resume")


def _request_id():
    return uuid.uuid4().hex[:24]


def _validated_timeout(value):
    try:
        timeout = float(value)
    except (TypeError, ValueError) as exc:
        raise CoreError("invalid_timeout", "timeout must be a finite positive number") from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise CoreError("invalid_timeout", "timeout must be a finite positive number")
    return timeout


def _check_envelope(response, request_id):
    """Validate one response envelope, then raise a typed refusal or return it.

    A refusal that arrives *before* the service parsed the request carries no id
    to echo - an owner-endpoint refusal is exactly that case, because the peer
    identity is checked before a field of the body is interpreted. Such a refusal
    is reported under its own code rather than as a protocol mismatch; an id that
    is present but wrong is still a mismatch, and unknown keys are still refused.
    """
    if not isinstance(response, dict):
        raise CoreError("invalid_response", "service answer was not a JSON object")
    unknown = sorted(set(response) - RESPONSE_HEADER_KEYS)
    if unknown:
        raise CoreError("invalid_response", f"unexpected response keys {unknown}")
    if response.get("version") != service.PROTOCOL_VERSION or response.get("type") != "response":
        raise CoreError("invalid_response", "unsupported service response envelope")
    echoed = response.get("request_id")
    if echoed != request_id and not (echoed is None and response.get("ok") is False):
        raise CoreError("response_mismatch", "request id was not echoed")
    if not response.get("ok"):
        error = response.get("error") or {}
        raise CoreError(
            error.get("code", "unknown_error"),
            error.get("message", "service refused the request"),
            context=response.get("context"),
        )
    return response


def _recv_response(connection, *, deadline=None):
    """Bounded, single-answer receive. A service reply is one JSON line."""
    chunks = []
    total = 0
    while True:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("response deadline exceeded")
            # A peer that sends a byte before every socket timeout must not
            # extend the total request lifetime indefinitely.
            connection.settimeout(remaining)
        block = connection.recv(65536)
        if not block:
            break
        newline = block.find(b"\n")
        if newline >= 0:
            chunks.append(block[:newline])
            total += newline
            break
        chunks.append(block)
        total += len(block)
        if total > service.MAX_RESPONSE_BYTES:
            raise CoreError("response_too_large", "service answer exceeded the response bound")
    if not chunks:
        raise CoreError("empty_response", "service closed without answering")
    payload = b"".join(chunks)
    if len(payload) > service.MAX_RESPONSE_BYTES:
        raise CoreError("response_too_large", "service answer exceeded the response bound")
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise CoreError("invalid_response", f"service answer was not JSON: {exc}") from exc


def build_cli(argv=None):
    parser = argparse.ArgumentParser(prog=CLIENT_NAME, description="Herizon core search client")
    parser.add_argument("--socket", default=policy.DEFAULT_SOCKET_PATH)
    parser.add_argument("--timeout", type=float, default=CONNECT_TIMEOUT_SECONDS)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ping")
    sub.add_parser("status")
    sub.add_parser("progress")
    sub.add_parser("policy-status")
    sub.add_parser("rescan")
    probe = sub.add_parser("verify")
    probe.add_argument("--limit", type=int, default=5000)
    finder = sub.add_parser("search")
    finder.add_argument("query")
    finder.add_argument("--mode", default="auto")
    finder.add_argument("--limit", type=int, default=service.search.DEFAULT_SEARCH_LIMIT)
    finder.add_argument("--offset", type=int, default=0)
    reader = sub.add_parser("read")
    reader.add_argument("path")
    reader.add_argument("--offset", type=int, default=0)
    reader.add_argument("--max-bytes", type=int, default=service.search.DEFAULT_READ_BYTES)
    reader.add_argument("--save", default=None)
    # No policy-set, no pause, no resume: this CLI is a retrieval surface. Owner
    # authority changes go through Settings and the authorized settings helper,
    # which reaches the core on the owner endpoint.
    return parser


def main(argv=None):
    parser = build_cli(argv)
    arguments = parser.parse_args(argv)
    command = arguments.command
    try:
        client = CoreClient(arguments.socket, timeout=arguments.timeout)
        if command == "search":
            result = client.search(
                arguments.query,
                mode=arguments.mode,
                limit=arguments.limit,
                offset=arguments.offset,
            )
        elif command == "read":
            result = client.read(arguments.path, offset=arguments.offset, max_bytes=arguments.max_bytes)
            if arguments.save:
                with open(arguments.save, "wb") as handle:
                    handle.write(result["data"])
                result = {**result, "saved_to": arguments.save}
            else:
                result = {**result, "data_base64": base64.b64encode(result.pop("data")).decode("ascii")}
        elif command == "status":
            result = client.status(detail="full")
        elif command == "progress":
            result = client.progress()
        elif command == "policy-status":
            result = client.policy_status()
        elif command == "rescan":
            result = client.index_rescan()
        elif command == "verify":
            result = client.index_verify(limit=arguments.limit)
        else:
            result = client.ping()
    except CoreError as refusal:
        sys.stderr.write(json.dumps({"ok": False, "error": {"code": refusal.code, "message": refusal.message}}) + "\n")
        return 1
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True, default=str) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())


__all__ = [
    "CLIENT_NAME",
    "CONNECT_TIMEOUT_SECONDS",
    "CoreClient",
    "CoreError",
    "OWNER_CLIENT_NAME",
    "OwnerSettingsClient",
    "build_cli",
    "main",
]
