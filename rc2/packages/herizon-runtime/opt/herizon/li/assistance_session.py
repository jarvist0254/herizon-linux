"""Opaque session-affinity metadata for the per-user assistance service."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import re
import sys
import subprocess
import time
from pathlib import Path
from collections.abc import Mapping


_SESSION_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
_DISPLAY = re.compile(r"(?:[A-Za-z0-9._-]{1,128})?:(?P<number>[0-9]{1,5})(?:\.[0-9]{1,2})?\Z")
_TOKEN = re.compile(r"[a-f0-9]{64}\Z")
_INVOCATION_ID = re.compile(r"[a-fA-F0-9]{32}\Z")
_AUTOSTART_TIMEOUT_SECONDS = 12.0
_AUTOSTART_RETRY_SECONDS = 0.5


class SessionStartupPending(ValueError):
    """A login or manager is still starting and may become eligible."""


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
    # X11's omitted screen is screen zero. Keep explicit screens, host names
    # and the existing :N.0 token bytes intact while accepting :N as its alias.
    if "." not in display.rsplit(":", 1)[1]:
        display += ".0"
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



# Only these graphical settings may cross from the verified XFCE process.
_GRAPHICAL_ENV = frozenset({"DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_CURRENT_DESKTOP",
                           "XDG_SESSION_ID", "XDG_SESSION_TYPE", "XDG_RUNTIME_DIR", "WAYLAND_DISPLAY"})

def _process_identity(path: Path, uid: int) -> tuple[int, int]:
    if path.stat().st_uid != uid or (path / "comm").read_text().strip() != "xfce4-session":
        raise ValueError("Not the signed-in XFCE process")
    fields = (path / "stat").read_text().rsplit(") ", 1)[1].split()
    if fields[0] in {"Z", "X"}:
        raise ValueError("Graphical session process has exited")
    return int(path.name), int(fields[19])


def resolve_graphical_session(env, *, run=None, proc_root=Path("/proc"), uid=None):
    """Resolve a live local login, including terminals reparented to their daemon.

    Caller environment is a selector, never the evidence for a GUI's existence.
    No arbitrary environment or executable is imported into the user manager.
    """
    import subprocess
    run = run or subprocess.run
    uid = os.getuid() if uid is None else uid
    token = expected_session_token_from_env(env)
    if token == "0" * 64 or env.get("XDG_RUNTIME_DIR") != f"/run/user/{uid}":
        raise ValueError("A graphical login is required")
    props = ("User", "Type", "Remote", "Active", "State", "Leader")
    result = run(["/usr/bin/loginctl", "show-session", env["XDG_SESSION_ID"],
                  *["--property=" + key for key in props]], capture_output=True, text=True, timeout=2)
    observed = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if result.returncode:
        raise SessionStartupPending("Logind has not reported the graphical login")
    if (observed.get("User") == str(uid) and observed.get("Remote") == "no"
            and observed.get("Type") in {"x11", "unspecified", ""}
            and observed.get("State") in {"opening", "online"}):
        raise SessionStartupPending("The local graphical login is opening")
    if any(observed.get(k) != v for k, v in
           {"User": str(uid), "Type": "x11", "Remote": "no", "Active": "yes", "State": "active"}.items()):
        raise ValueError("No active local graphical login")
    if not observed.get("Leader", "").isdigit():
        raise ValueError("Graphical session leader is unavailable")
    paths = list(proc_root.iterdir())
    if len(paths) > 8192:
        raise ValueError("Process inventory exceeds the recovery bound")
    matches = []
    for path in paths:
        if not path.name.isdecimal():
            continue
        try:
            before = _process_identity(path, uid)
            raw = (path / "environ").read_bytes()
            if len(raw) > 1024 * 1024:
                continue
            selected = {}
            for item in raw.split(b"\0"):
                key, sep, value = item.partition(b"=")
                name = key.decode("ascii", errors="ignore")
                if sep and name in _GRAPHICAL_ENV:
                    selected[name] = value.decode("utf-8", errors="strict")
            if expected_session_token_from_env(selected) != token or selected.get("XDG_RUNTIME_DIR") != f"/run/user/{uid}":
                continue
            if selected.get("DBUS_SESSION_BUS_ADDRESS") != f"unix:path=/run/user/{uid}/bus":
                continue
            if _process_identity(path, uid) != before:
                continue
            matches.append((before, selected, token))
        except (OSError, ValueError, IndexError, UnicodeError):
            continue
    # XFCE starts autostart entries while its process tree is still settling.
    # Neither a missing process nor multiple candidates verifies ownership.
    if not matches:
        raise SessionStartupPending("No XFCE process currently verifies the local login")
    if len(matches) != 1:
        raise SessionStartupPending("Multiple XFCE processes match the local login")
    return matches[0]


def recover_graphical_session(env=None, *, run=None, proc_root=Path("/proc"), uid=None):
    """Explicit recovery in the user's manager, independent of the calling terminal.

    StartTransientUnit uses job mode fail. A queued shutdown cannot be replaced.
    The supervisor's target binding and exact PID/birth lease stop AI at logout.
    """
    import subprocess
    run = run or subprocess.run
    env = os.environ if env is None else env
    identity, graphical, token = resolve_graphical_session(env, run=run, proc_root=proc_root, uid=uid)
    manager_env = dict(os.environ, XDG_RUNTIME_DIR=graphical["XDG_RUNTIME_DIR"],
                       DBUS_SESSION_BUS_ADDRESS=graphical["DBUS_SESSION_BUS_ADDRESS"])
    def command(args):
        return run(args, env=manager_env, capture_output=True, text=True, timeout=3)
    state = command(["/usr/bin/systemctl", "--user", "is-system-running"])
    manager_state = state.stdout.strip()
    if manager_state in {"initializing", "starting"} or (not manager_state and state.returncode):
        raise SessionStartupPending("The user manager is starting")
    if manager_state not in {"running", "degraded"}:
        raise ValueError("The user manager is stopping or unavailable")
    for target in ("shutdown.target", "graphical-session.target"):
        observation = command(["/usr/bin/systemctl", "--user", "show", target,
                               "--property=ActiveState", "--property=Job"])
        values = dict(line.split("=", 1) for line in observation.stdout.splitlines() if "=" in line)
        if (target == "graphical-session.target" and observation.returncode == 0
                and values.get("ActiveState") == "activating"):
            raise SessionStartupPending("The graphical session target is starting")
        if observation.returncode or values.get("Job") != "" or values.get("ActiveState") not in {"active", "inactive"}:
            raise ValueError("Session target is transitioning or unavailable")
        if target == "shutdown.target" and values.get("ActiveState") != "inactive":
            raise ValueError("The user manager is shutting down")
    # Recheck real process identity immediately before asking the manager to act.
    actual_uid = os.getuid() if uid is None else uid
    if _process_identity(proc_root / str(identity[0]), actual_uid) != identity:
        raise ValueError("Graphical session changed during recovery")
    unit = f"herizon-assistance-session-{identity[0]}-{identity[1]}.service"
    existing = command(["/usr/bin/systemctl", "--user", "show", unit, "--property=ActiveState", "--value"])
    if existing.returncode == 0 and existing.stdout.strip() == "active":
        return True
    wrapper = "/usr/lib/herizon/assistance-session"
    argv = [wrapper, "--supervise", str(identity[0]), str(identity[1]), token]
    props = ["Description", "s", "Herizon verified XFCE session supervision",
             "Type", "s", "exec", "ExecStart", "a(sasb)", "1", wrapper, str(len(argv)), *argv, "false",
             "Environment", "as", str(len(graphical)), *[k + "=" + v for k, v in sorted(graphical.items())],
             "BindsTo", "as", "1", "graphical-session.target",
             "PartOf", "as", "1", "graphical-session.target",
             "After", "as", "1", "graphical-session.target",
             "CollectMode", "s", "inactive-or-failed", "KillMode", "s", "control-group"]
    result = command(["/usr/bin/busctl", "--user", "--timeout=2", "--", "call", "org.freedesktop.systemd1",
                      "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager", "StartTransientUnit",
                      "ssa(sv)a(sa(sv))", unit, "fail", "9", *props, "0"])
    if result.returncode:
        # Another explicit request may have won the same exact owner unit.
        current = command(["/usr/bin/systemctl", "--user", "show", unit, "--property=ActiveState", "--value"])
        if current.returncode or current.stdout.strip() != "active":
            raise OSError("Graphical assistance recovery was refused")
    return True


def autostart_graphical_session() -> bool:
    """Allow the XFCE login to settle without bypassing identity or stop gates."""
    deadline = time.monotonic() + _AUTOSTART_TIMEOUT_SECONDS

    def run(args, *, timeout, **kwargs):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SessionStartupPending("The graphical login did not become ready in time")
        return subprocess.run(args, timeout=min(timeout, remaining), **kwargs)

    while True:
        try:
            return recover_graphical_session(run=run)
        except SessionStartupPending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(_AUTOSTART_RETRY_SECONDS, remaining))


def _main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[1] == "autostart":
        try:
            return 0 if autostart_graphical_session() else 1
        except subprocess.TimeoutExpired:
            print("Herizon assistance autostart: session readiness check timed out", file=sys.stderr)
            return 1
        except (OSError, ValueError, subprocess.SubprocessError) as failure:
            print(f"Herizon assistance autostart: {failure}", file=sys.stderr)
            return 1
    if len(argv) == 5 and argv[1] == "validate-supervisor":
        try:
            identity, _, token = resolve_graphical_session(os.environ)
            return 0 if (str(identity[0]), str(identity[1]), token) == tuple(argv[2:]) else 1
        except (OSError, ValueError, subprocess.SubprocessError):
            return 1
    if len(argv) == 2 and argv[1] == "recover":
        try:
            return 0 if recover_graphical_session() else 1
        except (OSError, ValueError, subprocess.SubprocessError):
            return 1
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
