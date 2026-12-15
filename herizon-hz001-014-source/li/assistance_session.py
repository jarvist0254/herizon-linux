"""Opaque session-affinity metadata for the per-user assistance service."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import re
import sys
from pathlib import Path
from collections.abc import Mapping


_SESSION_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
_DISPLAY = re.compile(r"(?:[A-Za-z0-9._-]{1,128})?:(?P<number>[0-9]{1,5})(?:\.[0-9]{1,2})?\Z")
_TOKEN = re.compile(r"[a-f0-9]{64}\Z")
_INVOCATION_ID = re.compile(r"[a-fA-F0-9]{32}\Z")


@dataclass(frozen=True)
class SessionOwner:
    """Non-authorizing owner marker; PID/start and InvocationID bind lifecycle only."""

    session_token: str
    pid: int
    start_ticks: int
    invocation_id: str


def session_token(session_id: str, display: str) -> str:
    """Return a stable opaque binding for one validated login session and X display."""
    if type(session_id) is not str or not _SESSION_ID.fullmatch(session_id):
        raise ValueError("Invalid graphical session identity")
    match = _DISPLAY.fullmatch(display) if type(display) is str and len(display) <= 255 else None
    if match is None or int(match.group("number")) > 65535:
        raise ValueError("Invalid graphical display identity")
    material = f"herizon-session-affinity-v1\0{session_id}\0{display}".encode("ascii")
    return hashlib.sha256(material).hexdigest()


def expected_session_token_from_env(env: Mapping[str, str]) -> str:
    """Return the current display binding, or an impossible token to fail closed."""
    unavailable = "0" * 64
    if not isinstance(env, Mapping):
        return unavailable
    try:
        return session_token(env.get("XDG_SESSION_ID"), env.get("DISPLAY"))
    except (ValueError, TypeError):
        return unavailable


def service_matches_session(runtime_dir: Path, expected_token: str) -> bool:
    """Check current status metadata before treating a restarted unit as our core."""
    if type(expected_token) is not str or not _TOKEN.fullmatch(expected_token):
        return False
    try:
        from li.os_assistance_client import AssistanceClient

        # The lifecycle supervisor passes XDG_RUNTIME_DIR. The service and
        # signed-in clients place their peer-checked socket below "herizon".
        response = AssistanceClient(Path(runtime_dir) / "herizon", expected_session_token=expected_token).request(
            "status", {}, {"client": "bubble", "root_ids": [], "shell": "none"}, timeout=1.0,
        )
    except Exception:
        return False
    return response.get("state") == "complete" and response.get("payload", {}).get("session_token") == expected_token


def encode_owner_record(owner: SessionOwner) -> str:
    _validate_owner(owner)
    return f"v1 {owner.session_token} {owner.pid} {owner.start_ticks} {owner.invocation_id.lower()}\n"


def decode_owner_record(value: str) -> SessionOwner:
    if type(value) is not str or len(value) > 180 or not value.endswith("\n") or value.count("\n") != 1:
        raise ValueError("Invalid session owner metadata")
    fields = value[:-1].split(" ")
    if len(fields) != 5 or fields[0] != "v1":
        raise ValueError("Invalid session owner metadata")
    _, token, pid_text, start_text, invocation_id = fields
    if not pid_text.isascii() or not pid_text.isdecimal() or not start_text.isascii() or not start_text.isdecimal():
        raise ValueError("Invalid session owner metadata")
    owner = SessionOwner(token, int(pid_text), int(start_text), invocation_id)
    _validate_owner(owner)
    return owner


def _validate_owner(owner: SessionOwner) -> None:
    if not isinstance(owner, SessionOwner):
        raise ValueError("Invalid session owner metadata")
    if not isinstance(owner.session_token, str) or not _TOKEN.fullmatch(owner.session_token):
        raise ValueError("Invalid session owner metadata")
    if type(owner.pid) is not int or not 1 <= owner.pid <= 2**31 - 1:
        raise ValueError("Invalid session owner metadata")
    if type(owner.start_ticks) is not int or not 1 <= owner.start_ticks <= 2**63 - 1:
        raise ValueError("Invalid session owner metadata")
    if not isinstance(owner.invocation_id, str) or not _INVOCATION_ID.fullmatch(owner.invocation_id):
        raise ValueError("Invalid session owner metadata")


def _main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "token":
        try:
            print(session_token(argv[2], argv[3]))
        except ValueError:
            return 2
        return 0
    if len(argv) == 4 and argv[1] == "matches":
        if argv[2] != f"/run/user/{os.getuid()}":
            return 1
        sys.path.insert(0, "/opt/herizon")
        return 0 if service_matches_session(Path(argv[2]), argv[3]) else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
