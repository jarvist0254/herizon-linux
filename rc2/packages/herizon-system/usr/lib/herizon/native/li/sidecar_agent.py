"""Diskless-capable, least-privilege Herizon sidecar agent.

The agent only ever runs configured allowlisted workload templates. A template
expands to an argv list handed to ``exec`` semantics with no shell in the path
at all, so controller-supplied shell text, sudo, package installation and
service or boot changes are structurally refused rather than filtered.

The session layer is a router, not a request/reply pair: one reader task owns
the socket and delivers each controller reply to the single waiting request by
correlation key, so several jobs can be owned concurrently without stealing
each other's answers. Importing this module has no effect.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import json
import math
import os
import re
import signal
import ssl
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from li import sidecar_protocol as protocol
from li.sidecar_controller import build_client_context
from li.sidecar_store import METRIC_NAMES, AgentStateStore, LedgerRefusal

CONFIG_SCHEMA_VERSION = "herizon-sidecar-agent/1"
REGISTRY_VERSION = "herizon-sidecar-workloads/1"
MAX_TEMPLATE_ARGV = 32
MAX_ARG_BYTES = 4_096
MAX_LOCAL_HISTORY = 64
TRANSPORT_CLOSE_SECONDS = 1.0
PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
_UNSAFE_VALUE = re.compile(r"[;|&$`<>\n\r\"']")

# Refused outright even if an operator mistakenly allowlists them.
FORBIDDEN_COMMANDS = frozenset({
    "sudo", "doas", "su", "runas", "systemctl", "service", "init", "reboot", "shutdown", "halt", "poweroff",
    "apt", "apt-get", "dpkg", "dnf", "yum", "zypper", "pacman", "snap", "pip", "pip3", "npm", "npx", "choco",
    "winget", "wsl", "ssh", "scp", "sftp", "curl", "wget", "powershell", "pwsh", "cmd", "wmic", "reg", "sc",
    "net", "netsh", "format", "diskpart", "mkfs", "dd", "fdisk", "sfdisk", "parted", "mount", "umount",
    "iptables", "nft", "ufw", "firewall-cmd", "nmcli", "ip", "ifconfig", "route", "takeown", "icacls",
    "chmod", "chown", "del", "erase", "attrib", "bcdedit", "bootrec", "dnsmasq", "dhcpd", "tftp",
})
FORBIDDEN_TOKENS = frozenset({";", "&&", "||", "|", "&", ">", ">>", "<", "`", "$(", "${"})
PARAM_KINDS = {"string", "integer", "number", "boolean"}


class AgentRefusal(LedgerRefusal):
    """A guard that stops an effect; the reason travels as a protocol refusal code."""


class SessionClosed(ConnectionError):
    """The controller session ended; owned work continues, results stay durable."""


@dataclass(frozen=True)
class WorkloadTemplate:
    template_id: str
    argv: tuple[str, ...]
    params: dict[str, dict]
    timeout_seconds: float

    def expand(self, supplied: dict, *, job_dir: Path) -> list[str]:
        """Build argv from the allowlist only: exact parameter set, no shell, no flag injection."""
        if set(supplied) != set(self.params):
            raise AgentRefusal("template_refused",
                               "params " + ",".join(sorted(supplied)) + " do not match the allowlist")
        resolved = {"python": str(Path(sys.executable)), "job_dir": str(job_dir)}
        argv: list[str] = []
        for token in self.argv:
            whole = PLACEHOLDER.fullmatch(token)
            if whole is None:
                if "{" in token or "}" in token:
                    raise AgentRefusal("template_refused", f"partial substitution refused in {token!r}")
                argv.append(token)
                continue
            name = whole.group(1)
            if name in resolved:
                argv.append(resolved[name])
                continue
            rule = self.params.get(name)
            if rule is None:
                raise AgentRefusal("template_refused", f"parameter {name} is not declared")
            argv.append(self._render(name, rule, supplied[name]))
        for entry in argv:
            if len(entry.encode("utf-8")) > MAX_ARG_BYTES:
                raise AgentRefusal("template_refused", "argv entry exceeds the byte bound")
        _reject_shell_form(tuple(argv))
        return argv

    def _render(self, name: str, rule: dict, value) -> str:
        kind = rule["kind"]
        if kind == "string":
            if not isinstance(value, str) or not 1 <= len(value) <= rule["max_length"] \
                    or value != value.strip():
                raise AgentRefusal("template_refused", f"parameter {name} is not a bounded string")
            if _UNSAFE_VALUE.search(value):
                raise AgentRefusal("template_refused", f"parameter {name} carries shell text")
            if value.startswith("-"):
                raise AgentRefusal("template_refused", f"parameter {name} would inject a command flag")
            if ".." in value.replace("\\", "/").split("/") or Path(value).is_absolute():
                raise AgentRefusal("path_escape", f"parameter {name} would escape the job directory")
            return value
        if kind == "boolean":
            if not isinstance(value, bool):
                raise AgentRefusal("template_refused", f"parameter {name} must be boolean")
            return "true" if value else "false"
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise AgentRefusal("template_refused", f"parameter {name} must be numeric")
        if kind == "integer" and not float(value).is_integer():
            raise AgentRefusal("template_refused", f"parameter {name} must be an integer")
        return str(int(value)) if kind == "integer" else str(float(value))


@dataclass(frozen=True)
class AgentConfig:
    config_version: str
    controller_host: str
    enrollment_port: int
    worker_port: int
    ca_bundle: Path
    device_certificate: Path
    device_key: Path
    controller_hostname: str
    state_path: Path
    workspace_root: Path
    workload_registry: Path
    device_class: str
    heartbeat_interval_seconds: float
    claim_lease_seconds: float
    job_deadline_seconds: float
    max_output_bytes: int
    max_artifact_bytes: int
    max_artifact_files: int

    @staticmethod
    def parse(raw: dict) -> "AgentConfig":
        required = {"config_version", "controller_host", "enrollment_port", "worker_port", "ca_bundle",
                    "device_certificate", "device_key", "state_path", "workspace_root",
                    "workload_registry", "device_class"}
        optional = {"controller_hostname": None, "heartbeat_interval_seconds": 5.0,
                    "claim_lease_seconds": 30.0, "job_deadline_seconds": 300.0,
                    "max_output_bytes": 262_144, "max_artifact_bytes": 4_194_304,
                    "max_artifact_files": 16}
        if not isinstance(raw, dict):
            raise AgentRefusal("invalid_value", "agent configuration must be a JSON object")
        if raw.get("config_version") != CONFIG_SCHEMA_VERSION:
            raise AgentRefusal("unsupported_protocol_version",
                               f"agent configuration version {raw.get('config_version')!r}")
        missing = required - set(raw)
        if missing:
            raise AgentRefusal("missing_field", "agent configuration is missing " + ",".join(sorted(missing)))
        unknown = set(raw) - required - set(optional)
        if unknown:
            raise AgentRefusal("unknown_field", "agent configuration has unknown keys " + ",".join(sorted(unknown)))
        values = {**optional, **raw}
        if values["device_class"] not in {"persistent", "diskless"}:
            raise AgentRefusal("invalid_value", "device_class must be persistent or diskless")
        for name in ("ca_bundle", "device_certificate", "device_key", "state_path", "workspace_root",
                     "workload_registry"):
            if not isinstance(values[name], str) or not values[name].strip():
                raise AgentRefusal("invalid_value", f"{name} must be an explicit path")
            values[name] = Path(values[name])
        if not isinstance(values["controller_host"], str) or not values["controller_host"].strip():
            raise AgentRefusal("invalid_value", "controller_host must be explicitly configured")
        if values["controller_hostname"] is not None and not isinstance(values["controller_hostname"], str):
            raise AgentRefusal("invalid_value", "controller_hostname must be a string or null")
        for name in ("enrollment_port", "worker_port"):
            if not isinstance(values[name], int) or isinstance(values[name], bool) \
                    or not 1 <= values[name] <= 65_535:
                raise AgentRefusal("invalid_value", f"{name} must be a concrete port")
        for name in ("heartbeat_interval_seconds", "claim_lease_seconds", "job_deadline_seconds"):
            if not isinstance(values[name], (int, float)) or isinstance(values[name], bool) \
                    or not 0 < float(values[name]) <= 86_400:
                raise AgentRefusal("invalid_value", f"{name} must be a finite positive number of seconds")
        for name in ("max_output_bytes", "max_artifact_bytes", "max_artifact_files"):
            if not isinstance(values[name], int) or isinstance(values[name], bool) or values[name] <= 0:
                raise AgentRefusal("invalid_value", f"{name} must be a positive bound")
        if values["max_artifact_files"] > 1024:
            raise AgentRefusal("invalid_value", "max_artifact_files is too large")
        return AgentConfig(
            config_version=values["config_version"], controller_host=values["controller_host"],
            enrollment_port=values["enrollment_port"], worker_port=values["worker_port"],
            ca_bundle=values["ca_bundle"], device_certificate=values["device_certificate"],
            device_key=values["device_key"],
            controller_hostname=values["controller_hostname"] or values["controller_host"],
            state_path=values["state_path"], workspace_root=values["workspace_root"],
            workload_registry=values["workload_registry"], device_class=values["device_class"],
            heartbeat_interval_seconds=float(values["heartbeat_interval_seconds"]),
            claim_lease_seconds=float(values["claim_lease_seconds"]),
            job_deadline_seconds=float(values["job_deadline_seconds"]),
            max_output_bytes=int(values["max_output_bytes"]),
            max_artifact_bytes=int(values["max_artifact_bytes"]),
            max_artifact_files=int(values["max_artifact_files"]))

    @classmethod
    def load(cls, path: Path) -> "AgentConfig":
        text = Path(path).read_text(encoding="utf-8")
        if len(text.encode("utf-8")) > 65_536:
            raise AgentRefusal("frame_too_large", "agent configuration exceeds the size bound")
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as error:
            raise AgentRefusal("malformed_json", f"agent configuration is not valid JSON: {error}") from error
        return cls.parse(raw)

    def check(self) -> None:
        """Validate referenced material without connecting, binding or executing anything."""
        for name in ("ca_bundle", "device_certificate", "device_key", "workload_registry"):
            resolved = getattr(self, name)
            if not resolved.is_file():
                raise AgentRefusal("invalid_value", f"{name} does not resolve to a file: {resolved}")
        for name in ("state_path", "workspace_root"):
            if getattr(self, name).is_symlink():
                raise AgentRefusal("path_escape", f"{name} must not be a symlink")
        load_workload_registry(self.workload_registry)
        build_client_context(self.ca_bundle, certificate=self.device_certificate, key=self.device_key)

    def credential_fingerprint(self) -> str:
        return protocol.fingerprint_of_pem(self.device_certificate.read_text(encoding="utf-8"))

    def credential_device_id(self) -> str:
        """Read the provisioned public certificate; never create an identity or credential."""
        try:
            certificate = ssl._ssl._test_decode_cert(str(self.device_certificate))
        except (AttributeError, OSError, ssl.SSLError) as error:
            raise AgentRefusal("identity_mismatch", "worker certificate identity cannot be decoded") from error
        identity = protocol.peer_identity(certificate)
        if identity is None or identity[0] != protocol.ROLE_WORKER or not protocol.is_id(identity[1]):
            raise AgentRefusal("identity_mismatch", "worker certificate requires one worker UUID identity")
        return identity[1]


def _reject_shell_form(argv: tuple[str, ...]) -> None:
    """Structural refusal of shell text and host-changing commands in a workload argv."""
    for index, entry in enumerate(argv):
        if entry in FORBIDDEN_TOKENS:
            raise AgentRefusal("template_refused", f"shell operator {entry!r} is not an argv workload")
        if PLACEHOLDER.fullmatch(entry):
            continue
        name = Path(entry.replace("\\", "/")).name.lower()
        if name.split(".")[0] in FORBIDDEN_COMMANDS:
            raise AgentRefusal("template_refused", f"{entry!r} names a host, service, boot or package operation")
        if index == 0 and _UNSAFE_VALUE.search(entry):
            raise AgentRefusal("template_refused", "the executable position may not carry shell text")


def load_workload_registry(path: Path) -> dict[str, WorkloadTemplate]:
    """Read the operator-owned allowlist; anything unsafe in it is refused at load time."""
    text = Path(path).read_text(encoding="utf-8")
    if len(text.encode("utf-8")) > 65_536:
        raise AgentRefusal("frame_too_large", "workload registry exceeds the size bound")
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as error:
        raise AgentRefusal("malformed_json", f"workload registry is not valid JSON: {error}") from error
    if not isinstance(raw, dict) or set(raw) != {"registry_version", "templates"}:
        raise AgentRefusal("unknown_field", "workload registry must carry registry_version and templates only")
    if raw["registry_version"] != REGISTRY_VERSION:
        raise AgentRefusal("unsupported_protocol_version", str(raw["registry_version"]))
    templates = raw["templates"]
    if not isinstance(templates, list) or len(templates) > 64:
        raise AgentRefusal("invalid_value", "workload templates must be a bounded list")
    registry: dict[str, WorkloadTemplate] = {}
    for entry in templates:
        if not isinstance(entry, dict) or set(entry) != {"template_id", "argv", "params", "timeout_seconds"}:
            raise AgentRefusal("unknown_field", "template rows carry id, argv, params and timeout only")
        identifier = entry["template_id"]
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-z0-9._-]{1,64}", identifier):
            raise AgentRefusal("invalid_value", f"template id {identifier!r} is malformed")
        if identifier in registry:
            raise AgentRefusal("duplicate_conflict", f"template {identifier} is declared twice")
        argv = entry["argv"]
        if not isinstance(argv, list) or not 1 <= len(argv) <= MAX_TEMPLATE_ARGV \
                or not all(isinstance(item, str) and item for item in argv):
            raise AgentRefusal("invalid_value", f"template {identifier} argv must be a bounded string list")
        argv = tuple(argv)
        _reject_shell_form(argv)
        if PLACEHOLDER.fullmatch(argv[0]) and argv[0] != "{python}":
            raise AgentRefusal("template_refused", "only the interpreter placeholder may start a workload")
        if argv[0] != "{python}":
            first = Path(argv[0])
            if not first.is_absolute():
                raise AgentRefusal("template_refused", f"template {identifier} needs an absolute executable")
            if not first.is_file():
                raise AgentRefusal("template_refused", f"template {identifier} executable is missing")
        for name in argv[1:]:
            match = PLACEHOLDER.fullmatch(name)
            if match and match.group(1) not in {"python", "job_dir"} and name not in {
                    "{" + part + "}" for part in re.findall(r"\{([a-z][a-z0-9_]{0,31})\}", name)}:
                raise AgentRefusal("template_refused", f"undeclared placeholder {name!r}")
        params = entry["params"]
        if not isinstance(params, dict) or len(params) > 16:
            raise AgentRefusal("invalid_value", f"template {identifier} params must be a bounded object")
        declared: dict[str, dict] = {}
        for name, rule in params.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", str(name)) or not isinstance(rule, dict) \
                    or set(rule) != {"kind", "max_length", "allow_leading_dash"}:
                raise AgentRefusal("unknown_field", f"template {identifier} param {name} shape is unknown")
            if rule["kind"] not in PARAM_KINDS:
                raise AgentRefusal("invalid_value", f"template {identifier} param {name} kind is unknown")
            if not isinstance(rule["max_length"], int) or not 1 <= rule["max_length"] <= 1024:
                raise AgentRefusal("invalid_value", f"template {identifier} param {name} bound is invalid")
            if rule["allow_leading_dash"] is not False:
                raise AgentRefusal("template_refused",
                                   f"template {identifier} param {name} may not allow leading dashes")
            declared[str(name)] = {"kind": rule["kind"], "max_length": rule["max_length"],
                                   "allow_leading_dash": False}
        used = {match.group(1) for token in argv if (match := PLACEHOLDER.fullmatch(token))}
        if used - {"python", "job_dir"} != set(declared):
            raise AgentRefusal("invalid_value",
                                f"template {identifier} params do not match its placeholders")
        timeout = entry["timeout_seconds"]
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < float(timeout) <= 3_600:
            raise AgentRefusal("invalid_value", f"template {identifier} timeout must be finite and positive")
        registry[identifier] = WorkloadTemplate(template_id=identifier, argv=argv, params=declared,
                                               timeout_seconds=float(timeout))
    return registry


def isolate_path(workspace_root: Path, device_id: str, job_id: str) -> Path:
    """Per-sidecar, per-job directory that refuses links, reparse points and escapes."""
    if not protocol.is_id(device_id) or not protocol.is_id(job_id):
        raise AgentRefusal("identity_mismatch", "isolation paths require stable UUIDs")
    root = Path(workspace_root)
    if not root.is_dir():
        raise AgentRefusal("path_escape", f"workspace root is missing: {root}")
    for part in (root, *root.parents):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise AgentRefusal("path_escape", f"{part} is a link or reparse point")
    base = root / f"sidecar-{device_id}" / f"job-{job_id}"
    cursor = root
    for part in base.relative_to(root).parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise AgentRefusal("path_escape", f"{cursor} must not be a symlink")
    if not base.resolve().is_relative_to(root.resolve()):
        raise AgentRefusal("path_escape", f"{base} escapes the workspace root")
    return base


def collect_metrics(*, uptime_seconds: float | None = None) -> dict:
    """Only authentic system facts; a source that cannot answer reports 'unknown'."""
    metrics: dict[str, object] = {name: "unknown" for name in METRIC_NAMES}
    with contextlib.suppress(Exception):
        metrics["cpu_cores"] = os.cpu_count()
    if uptime_seconds is not None:
        with contextlib.suppress(Exception):
            metrics["agent_uptime_seconds"] = max(0.0, float(uptime_seconds))
    try:
        import psutil
    except Exception:  # noqa: BLE001 - psutil is optional; absence stays unknown
        psutil = None
    if psutil is not None:
        with contextlib.suppress(Exception):
            metrics["cpu_percent"] = float(psutil.cpu_percent(interval=None))
        with contextlib.suppress(Exception):
            memory = psutil.virtual_memory()
            metrics["ram_total_bytes"] = int(memory.total)
            metrics["ram_used_bytes"] = int(memory.used)
        with contextlib.suppress(Exception):
            usage = psutil.disk_usage(str(Path.cwd()))
            metrics["storage_total_bytes"] = int(usage.total)
            metrics["storage_used_bytes"] = int(usage.used)
        with contextlib.suppress(Exception):
            counters = psutil.net_io_counters()
            metrics["network_rx_bytes"] = int(counters.bytes_recv)
            metrics["network_tx_bytes"] = int(counters.bytes_sent)
    if metrics["ram_total_bytes"] == "unknown":
        with contextlib.suppress(Exception):
            match = re.search(r"MemTotal:\s+(\d+)\s+kB", Path("/proc/meminfo").read_text(encoding="utf-8"))
            if match:
                metrics["ram_total_bytes"] = int(match.group(1)) * 1024
    return {name: metrics[name] for name in METRIC_NAMES}


import socket

try:
    import psutil
except ImportError:  # Windows family cleanup fails closed if psutil is unavailable.
    psutil = None

_LINUX_SESSION_LAUNCHER = r"""import ctypes, json, os, select, signal, socket, subprocess, sys, threading, time
status = socket.socket(fileno=int(sys.argv[2]))

def report(data):
    try:
        status.sendall(data)
        return True
    except OSError:
        return False

def proc_identity(pid):
    try:
        raw = open(f"/proc/{pid}/stat", encoding="ascii").read()
    except FileNotFoundError:
        return None
    close = raw.rfind(")")
    if close < 0:
        raise RuntimeError("cannot parse process identity during launcher cleanup")
    fields = raw[close + 1:].split()
    if len(fields) <= 19:
        raise RuntimeError("incomplete process identity during launcher cleanup")
    return fields[0], int(fields[19]), int(fields[1])

def owned_descendants():
    anchor = os.getpid()
    anchor_info = proc_identity(anchor)
    if anchor_info is None or anchor_info[0] in {"Z", "X"}:
        raise RuntimeError("per-job subreaper identity is unavailable")
    rows = {}
    with os.scandir("/proc") as entries:
        for entry in entries:
            if not entry.name.isdecimal():
                continue
            pid = int(entry.name)
            try:
                info = proc_identity(pid)
            except FileNotFoundError:
                continue
            if info is not None:
                rows[pid] = info
    owned = []
    for pid, info in rows.items():
        if info[0] in {"Z", "X"}:
            continue
        current, seen = pid, set()
        while current not in seen:
            if current == anchor:
                if rows[current][1] == anchor_info[1] and pid != anchor:
                    owned.append((pid, info[1]))
                break
            seen.add(current)
            row = rows.get(current)
            if row is None:
                break
            current = row[2]
    return owned

def signal_owned(sig):
    for pid, birth in reversed(owned_descendants()):
        try:
            pidfd = os.pidfd_open(pid, 0)
        except ProcessLookupError:
            continue
        try:
            current = proc_identity(pid)
            if current is None or current[0] in {"Z", "X"} or current[1] != birth:
                continue
            if (pid, birth) not in owned_descendants():
                continue
            try:
                signal.pidfd_send_signal(pidfd, sig)
            except ProcessLookupError:
                pass
        finally:
            os.close(pidfd)

def reap_available():
    while True:
        try:
            child, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if child == 0:
            return

def shutdown_after_control_loss():
    term_end = time.monotonic() + 0.75
    hard_end = time.monotonic() + 2.0
    try:
        while time.monotonic() < hard_end:
            reap_available()
            live = owned_descendants()
            if not live:
                return True
            signal_owned(signal.SIGTERM if time.monotonic() < term_end else signal.SIGKILL)
            time.sleep(0.025)
    except BaseException:
        pass
    # Keep this per-job subreaper alive if verification or bounded signaling fails.
    report(b"ORPHAN_HELD\n")
    while True:
        try:
            os.waitpid(-1, 0)
        except ChildProcessError:
            time.sleep(0.5)
        try:
            reap_available()
            if not owned_descendants():
                return True
        except BaseException:
            continue

def finish_after_control_loss(code=0):
    shutdown_after_control_loss()
    report(b"ORPHAN_DRAINED\n")
    try:
        status.close()
    except OSError:
        pass
    sys.exit(code)

libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
    report((f"ERROR:subreaper:{ctypes.get_errno()}\n").encode("ascii"))
    sys.exit(126)
if not report(b"READY\n"):
    sys.exit(126)  # No GO; no approved child can exist.

control_buffer = bytearray()
def read_control_line():
    while b"\n" not in control_buffer:
        readable, _, _ = select.select([sys.stdin.fileno()], [], [])
        if not readable:
            continue
        chunk = os.read(sys.stdin.fileno(), 4096)
        if not chunk:
            return b""
        control_buffer.extend(chunk)
        if len(control_buffer) > 1024:
            raise RuntimeError("launcher control buffer exceeded its bound")
    end = control_buffer.index(b"\n") + 1
    line = bytes(control_buffer[:end])
    del control_buffer[:end]
    return line

if read_control_line() != b"GO\n":
    finish_after_control_loss(125)

control_lost = threading.Event()
monitor_stop = threading.Event()

def monitor_owner_channels():
    while not monitor_stop.is_set():
        try:
            readable, _, _ = select.select([sys.stdin.fileno(), status], [], [], 0.025)
        except BaseException:
            control_lost.set()
            return
        if not readable:
            continue
        try:
            if sys.stdin.fileno() in readable:
                control_bytes = os.read(sys.stdin.fileno(), 4096)
                if not control_bytes:
                    control_lost.set()
                    return
                control_buffer.extend(control_bytes)
                if len(control_buffer) > 1024:
                    control_lost.set()
                    return
            if status in readable:
                status.recv(1)
                control_lost.set()
                return
        except OSError:
            control_lost.set()
            return

monitor = threading.Thread(target=monitor_owner_channels, daemon=True)
monitor.start()
try:
    workload = subprocess.Popen(json.loads(sys.argv[1]), stdin=subprocess.DEVNULL)
except BaseException as error:
    monitor_stop.set()
    monitor.join(timeout=0.25)
    detail = f"ERROR:{type(error).__name__}:{str(error)[:256]}\n"
    if not report(detail.encode("utf-8", "replace")) or control_lost.is_set():
        finish_after_control_loss(127)
else:
    while workload.poll() is None and not control_lost.wait(0.025):
        pass
    monitor_stop.set()
    monitor.join(timeout=0.25)
    if control_lost.is_set():
        finish_after_control_loss(0)
    result = workload.returncode
    if not report(("EXIT:" + str(result) + "\n").encode("ascii")):
        finish_after_control_loss(0)

while True:
    control = read_control_line()
    if control != b"STOP\n":
        finish_after_control_loss(125 if control else 0)
    state = None
    while state is None:
        try:
            child, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            state = b"DRAINED\n"
        else:
            if child == 0:
                state = b"BUSY\n"
    if not report(state):
        finish_after_control_loss(0)
    if state == b"DRAINED\n":
        break
if read_control_line() != b"FINAL\n":
    finish_after_control_loss(125)
status.close()
sys.exit(0)
"""

def _linux_proc_identity(pid: int) -> tuple[str, int, int, int, int] | None:
    """Return state, process-group, session, start ticks, and parent PID."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except FileNotFoundError:
        return None
    close = raw.rfind(")")
    if close < 0:
        raise RuntimeError(f"cannot parse /proc/{pid}/stat")
    fields = raw[close + 1:].split()
    if len(fields) <= 19:
        raise RuntimeError(f"incomplete /proc/{pid}/stat")
    return fields[0], int(fields[2]), int(fields[3]), int(fields[19]), int(fields[1])

def _linux_owned_descendants(anchor_pid: int, anchor_birth: int) -> list[tuple[int, int]]:
    """Discover descendants of the live per-job anchor across setsid/double-fork."""
    anchor = _linux_proc_identity(anchor_pid)
    if anchor is None or anchor[3] != anchor_birth or anchor[0] in {"Z", "X"}:
        raise RuntimeError("Linux per-job subreaper anchor disappeared or changed")
    rows: dict[int, tuple[str, int, int, int, int]] = {}
    with os.scandir("/proc") as entries:
        for entry in entries:
            if not entry.name.isdecimal():
                continue
            pid = int(entry.name)
            try:
                identity = _linux_proc_identity(pid)
            except FileNotFoundError:
                continue
            except PermissionError as error:
                raise RuntimeError("cannot establish complete Linux process ancestry") from error
            if identity is not None:
                rows[pid] = identity
    owned = []
    for pid, identity in rows.items():
        state, _group, _session, birth, _parent = identity
        if state in {"Z", "X"}:
            continue
        current = pid
        seen = set()
        while current not in seen:
            if current == anchor_pid:
                if rows[current][3] == anchor_birth and pid != anchor_pid:
                    owned.append((pid, birth))
                break
            seen.add(current)
            row = rows.get(current)
            if row is None:
                break
            current = row[4]
    return owned

def _linux_signal_owned_descendants(anchor_pid: int, anchor_birth: int, sig: int) -> list[int]:
    signaled = []
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        raise RuntimeError("Linux pidfd signaling is required for safe exited-parent cleanup")
    for pid, start_ticks in reversed(_linux_owned_descendants(anchor_pid, anchor_birth)):
        try:
            pidfd = os.pidfd_open(pid, 0)
        except ProcessLookupError:
            continue
        try:
            identity = _linux_proc_identity(pid)
            if identity is None:
                continue
            state, _process_group, _session, current_start, _parent = identity
            if current_start != start_ticks or state in {"Z", "X"}:
                continue
            if (pid, start_ticks) not in _linux_owned_descendants(anchor_pid, anchor_birth):
                continue
            try:
                signal.pidfd_send_signal(pidfd, sig)
                signaled.append(pid)
            except ProcessLookupError:
                continue
        finally:
            os.close(pidfd)
    return signaled

def _terminate_linux_session(session_id: int, leader_birth: int, leader_pidfd: int) -> None:
    """Signal only exact descendants of the pinned per-job subreaper."""
    if leader_pidfd < 0 or leader_birth <= 0:
        raise RuntimeError("invalid pinned Linux session identity")
    deadline = time.monotonic() + 2.25
    term_deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        members = _linux_owned_descendants(session_id, leader_birth)
        if not members:
            return
        sig = signal.SIGTERM if time.monotonic() < term_deadline else signal.SIGKILL
        _linux_signal_owned_descendants(session_id, leader_birth, sig)
        time.sleep(0.025)
    remaining = _linux_owned_descendants(session_id, leader_birth)
    if remaining:
        raise RuntimeError(f"owned Linux family {session_id} did not drain; live pids={[pid for pid, _ in remaining]}")

async def _collect_bounded(stream, limit: int) -> tuple[bytes, bool]:
    """Drain an entire child pipe while retaining at most ``limit`` bytes."""
    retained = bytearray()
    truncated = False
    while True:
        chunk = await stream.read(65_536)
        if not chunk:
            break
        remaining = max(0, limit - len(retained))
        if remaining:
            retained.extend(chunk[:remaining])
        if len(chunk) > remaining:
            truncated = True
    return bytes(retained), truncated

async def _drain_bounded_tasks(*tasks) -> None:
    try:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=2.0)
    except asyncio.TimeoutError:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

class SidecarAgent:
    """One independently identified sidecar with durable owned-work bookkeeping."""

    def __init__(self, config: AgentConfig, *, enrollment_token: str | None = None,
                 state: AgentStateStore | None = None, request_timeout: float = 20.0):
        if isinstance(request_timeout, bool) or not isinstance(request_timeout, (int, float)) \
                or not math.isfinite(float(request_timeout)) or request_timeout <= 0:
            raise ValueError("request_timeout must be a finite positive number")
        self.request_timeout = float(request_timeout)
        self._stop_event: asyncio.Event | None = None
        self._io_deadline: float | None = None
        self.config = config
        self.state = state or AgentStateStore(config.state_path / "agent_state.sqlite3")
        self.registry = load_workload_registry(config.workload_registry)
        self.enrollment_token = enrollment_token
        self.device_id: str | None = None
        self.session_id: str | None = None
        self._runtime_session_id: str | None = None
        self._runtime_sequence = 0
        self.sequence = 0
        self.started_at = time.time()
        self.refusals: list[dict] = []
        self.events: list[dict] = []
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._decoder = protocol.FrameDecoder()
        self._read_task: asyncio.Task | None = None
        self._waiters: dict[tuple[str, str], asyncio.Future] = {}
        self._pushes: asyncio.Queue = asyncio.Queue()
        self._write_lock = asyncio.Lock()
        self._session_error: BaseException | None = None
        self._processes: dict[str, asyncio.subprocess.Process] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._cancelled: set[str] = set()
        self._spawned: dict[str, int] = {}
        self._process_families: dict[str, dict[int, float]] = {}
        self._linux_session_fds: dict[str, int] = {}
        self._linux_session_births: dict[str, int] = {}
        self._linux_status_readers: dict[str, asyncio.StreamReader] = {}
        self._linux_status_writers: dict[str, asyncio.StreamWriter] = {}
        self._linux_status_pumps: dict[str, asyncio.Task] = {}
        self._linux_status_ready: dict[str, asyncio.Future] = {}
        self._linux_status_results: dict[str, asyncio.Future] = {}
        self._linux_status_cleanup: dict[str, asyncio.Queue] = {}
        self._linux_status_errors: dict[str, asyncio.Future] = {}
        self._linux_status_final_sent: dict[str, asyncio.Event] = {}
        self._linux_status_drained: dict[str, asyncio.Event] = {}
        self._linux_status_close_expected: dict[str, asyncio.Event] = {}
        self._linux_workload_released: set[str] = set()
        self._pending_linux_cleanup: dict[str, dict] = {}
        self._process_cleanup_lock = asyncio.Lock()

    def _record_history(self, collection: str, item: dict) -> None:
        """Retain a finite tail of local events/refusals for bounded inventory reports."""
        if collection not in {"events", "refusals"}:
            raise ValueError("history collection must be events or refusals")
        entries = getattr(self, collection)
        entries.append(item)
        if len(entries) > MAX_LOCAL_HISTORY:
            del entries[:-MAX_LOCAL_HISTORY]

    # -------------------------------------------------------------------------- identity
    def resolve_identity(self) -> dict:
        """Reuse persisted identity; a diskless agent re-enrolls instead of inventing one."""
        persisted = self.state.identity()
        state_persisted = self.config.device_class == "persistent"
        certificate_id = AgentConfig.credential_device_id(self.config)
        if persisted is None:
            if not self.enrollment_token:
                raise AgentRefusal("unregistered_device",
                                   "no persisted identity and no one-use enrollment token was supplied")
            device_id = certificate_id
            self.state.adopt_identity(device_id=device_id, state_persisted=state_persisted)
            self.device_id = device_id
            return {"device_id": device_id, "state_persisted": state_persisted, "enrolled": True}
        if persisted["device_id"] != certificate_id:
            raise AgentRefusal("identity_mismatch", "protected identity differs from the worker certificate")
        self.device_id = persisted["device_id"]
        return {"device_id": self.device_id, "state_persisted": bool(persisted["state_persisted"]),
                "enrolled": False}

    # ------------------------------------------------------------------------- transport
    async def _await_transport(self, awaitable):
        operation = asyncio.ensure_future(awaitable)
        stop_event = getattr(self, "_stop_event", None)
        stopped = None if stop_event is None else asyncio.create_task(stop_event.wait())
        timeout = getattr(self, "request_timeout", 20.0)
        deadline = getattr(self, "_io_deadline", None)
        if deadline is not None:
            timeout = min(timeout, max(0.0, deadline - time.monotonic()))
        tasks = {operation} if stopped is None else {operation, stopped}
        try:
            done, _ = await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if operation in done:
                return operation.result()
            if stopped is not None and stopped in done:
                raise SessionClosed("agent stop requested during transport operation")
            raise SessionClosed("transport operation exceeded its finite deadline")
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _close_writer(self, writer) -> None:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout=TRANSPORT_CLOSE_SECONDS)
        except (asyncio.TimeoutError, ConnectionError, OSError, ssl.SSLError) as error:
            transport = getattr(writer, "transport", None)
            if transport is not None:
                transport.abort()
            self._record_history("refusals", {"code": "transport_close_incomplete", "error_type": type(error).__name__})

    async def enroll(self) -> dict:
        identity = self.resolve_identity()
        context = build_client_context(self.config.ca_bundle)
        reader, writer = await self._await_transport(asyncio.open_connection(self.config.controller_host, self.config.enrollment_port,
                                                       ssl=context,
                                                       server_hostname=self.config.controller_hostname))
        try:
            _require_controller_peer(writer)
            message = protocol.build("enroll_request", device_id=identity["device_id"],
                                     enrollment_token=self.enrollment_token,
                                     credential_fingerprint=self.config.credential_fingerprint(),
                                     device_class=self.config.device_class,
                                     state_persisted=identity["state_persisted"],
                                     hardware=collect_metrics(uptime_seconds=time.time() - self.started_at))
            encoded = protocol.encode(message)
            # Once transmission starts the server may consume this one-use token,
            # even if its acknowledgment never reaches us. Never reuse it blindly.
            self.enrollment_token = None
            writer.write(encoded)
            await self._await_transport(writer.drain())
            reply = await self._await_transport(self._read_one(reader, protocol.FrameDecoder()))
            if reply["kind"] == "refusal":
                self._record_history("refusals", reply)
                raise AgentRefusal(reply["code"], reply["detail"])
            if reply["kind"] != "enroll_ack" or reply["device_id"] != identity["device_id"]:
                raise AgentRefusal("identity_mismatch", f"enrollment returned {reply['kind']}")
            self.session_id = reply["session_id"]
            self.enrollment_token = None
            return reply
        finally:
            await self._close_writer(writer)

    async def connect(self) -> None:
        context = build_client_context(self.config.ca_bundle, certificate=self.config.device_certificate,
                                       key=self.config.device_key)
        reader, writer = await self._await_transport(asyncio.open_connection(self.config.controller_host, self.config.worker_port,
                                                       ssl=context,
                                                       server_hostname=self.config.controller_hostname))
        try:
            _require_controller_peer(writer)
        except BaseException:
            with contextlib.suppress(Exception):
                await self._close_writer(writer)
            raise
        self._reader, self._writer = reader, writer
        self.session_id = protocol.new_id()
        self._runtime_session_id = protocol.new_id()
        self._runtime_sequence = 0
        self._decoder = protocol.FrameDecoder()
        self._session_error = None
        self._pushes = asyncio.Queue()
        self._read_task = asyncio.create_task(self._pump_reader())

    async def _pump_reader(self) -> None:
        assert self._reader is not None
        reason: BaseException = SessionClosed("the controller session ended")
        try:
            while True:
                chunk = await self._reader.read(65_536)
                if not chunk:
                    break
                for message in self._decoder.feed(chunk):
                    self._deliver(message)
        except (ssl.SSLError, protocol.ProtocolError, AgentRefusal) as error:
            # TLS and protocol failures are integrity signals, never reconnect hints.
            reason = error
        except (ConnectionError, OSError) as error:
            reason = SessionClosed(f"{type(error).__name__}: {error}")
        finally:
            self._fail_waiters(reason)

    def _deliver(self, message: dict) -> None:
        self._validate_worker_message(message)
        key = protocol.correlation_key(message)
        if message["kind"] == "refusal" and message.get("job_id"):
            # A generic refusal carries the job, not the originating request kind.
            # Route it only when that job has one unambiguous pending request.
            matching = [candidate for candidate in self._waiters if candidate[1] == message["job_id"]]
            if key not in self._waiters and len(matching) == 1:
                key = matching[0]
        if key is not None:
            waiter = self._waiters.pop(key, None)
            if waiter is not None and not waiter.done():
                if message["kind"] == "refusal":
                    self._record_history("refusals", message)
                    waiter.set_exception(AgentRefusal(message["code"], message["detail"]))
                else:
                    waiter.set_result(message)
                return
        if message["kind"] == "refusal":
            self._record_history("refusals", message)
            raise AgentRefusal(message["code"], message["detail"])
        self._record_history("events", message)
        self._pushes.put_nowait(message)

    def _validate_worker_message(self, message: dict) -> None:
        protocol.validate(message)
        if protocol.direction(message["kind"]) != "controller":
            raise protocol.ProtocolError("wrong_direction", "worker input must come from the controller")
        if not protocol.accepts_on_plane(message["kind"], "worker"):
            raise protocol.ProtocolError("wrong_plane", "message is not a worker-plane controller reply")
        if message.get("device_id") != self.device_id:
            raise AgentRefusal("identity_mismatch", "worker input belongs to another sidecar")

    def _fail_waiters(self, reason: BaseException) -> None:
        if self._session_error is None:
            self._session_error = reason
        for waiter in self._waiters.values():
            if not waiter.done():
                waiter.set_exception(reason)
        self._waiters.clear()

    async def _read_one(self, reader: asyncio.StreamReader, decoder: protocol.FrameDecoder) -> dict:
        while True:
            chunk = await reader.read(65_536)
            if not chunk:
                raise SessionClosed("the enrollment listener closed without an answer")
            for message in decoder.feed(chunk):
                return message

    async def disconnect(self) -> None:
        if self._writer is not None:
            self._fail_waiters(SessionClosed("the agent closed the session"))
            if self._read_task is not None:
                self._read_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._read_task
                self._read_task = None
            try:
                await self._close_writer(self._writer)
            finally:
                self._writer = None
                self._reader = None
                self.session_id = None

    async def close(self) -> None:
        try:
            await self.wait_for_tasks(5.0)
        finally:
            await self.disconnect()

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def _request(self, message: dict, key: tuple[str, str]) -> dict:
        if not self.connected:
            raise SessionClosed("the worker session is not connected")
        loop = asyncio.get_running_loop()
        waiter = loop.create_future()
        self._waiters[key] = waiter
        try:
            async with self._write_lock:
                self._writer.write(protocol.encode(message))
                await self._await_transport(self._writer.drain())
            return await self._await_transport(waiter)
        except asyncio.TimeoutError as error:
            raise SessionClosed("the controller did not answer within the bound") from error
        finally:
            self._waiters.pop(key, None)

    async def _notify(self, message: dict) -> None:
        if not self.connected:
            raise SessionClosed("the worker session is not connected")
        async with self._write_lock:
            self._writer.write(protocol.encode(message))
            await self._await_transport(self._writer.drain())

    # ------------------------------------------------------------------------ heartbeat
    async def heartbeat(self) -> dict:
        if self.session_id is None:
            raise SessionClosed("heartbeat requires an active worker connection")
        self.sequence += 1
        message = protocol.build("heartbeat", device_id=self.device_id,
                                 session_id=self.session_id,
                                 sequence=self.sequence,
                                 metrics=collect_metrics(uptime_seconds=time.time() - self.started_at))
        reply = await self._request(message, ("heartbeat", str(self.sequence)))
        for job_id in reply.get("commands", []):
            await self.cancel(job_id, "operator cancellation returned by heartbeat")
        return reply

    async def report_runtime(self) -> dict:
        """Report bounded local runtime facts; never include raw event/refusal text."""
        if self._runtime_session_id is None:
            raise SessionClosed("runtime inventory requires an active worker connection")
        self._runtime_sequence += 1
        reported_at = protocol.now()
        recent_events = []
        for event in self.events[-8:]:
            recent_events.append({"kind": str(event.get("kind", "unknown"))[:64],
                                  "job_id": event.get("job_id") if protocol.is_id(event.get("job_id")) else None,
                                  "reported_at": reported_at})
        recent_refusals = []
        for refusal in self.refusals[-8:]:
            code = refusal.get("code", "unknown")
            recent_refusals.append({"code": code if code in protocol.RUNTIME_REPORT_CODES else "unknown",
                                    "job_id": refusal.get("job_id") if protocol.is_id(refusal.get("job_id")) else None,
                                    "reported_at": reported_at})
        template_ids = sorted(self.registry)
        current_job_ids = sorted(self._tasks)
        message = protocol.build(
            "runtime_report", device_id=self.device_id, session_id=self._runtime_session_id,
            sequence=self._runtime_sequence, runtime_uptime_seconds=max(0.0, time.time() - self.started_at),
            workload_template_ids=template_ids[:protocol.MAX_RUNTIME_TEMPLATES],
            workload_template_count=len(template_ids),
            workload_templates_truncated=len(template_ids) > protocol.MAX_RUNTIME_TEMPLATES,
            current_job_ids=current_job_ids[:protocol.MAX_RUNTIME_JOBS],
            current_job_count=len(current_job_ids),
            current_jobs_truncated=len(current_job_ids) > protocol.MAX_RUNTIME_JOBS,
            recent_events=recent_events, recent_refusals=recent_refusals,
            model_catalog="not_configured", privileged_helper="not_configured")
        reply = await self._request(message, ("runtime_report", str(self._runtime_sequence)))
        if (reply.get("kind") != "runtime_ack" or reply.get("session_id") != self._runtime_session_id
                or reply.get("sequence") != self._runtime_sequence):
            raise AgentRefusal("identity_mismatch", "runtime inventory acknowledgement did not match this report")
        return reply

    # ------------------------------------------------------------------- claim/ack/execute
    async def claim(self, job_id: str) -> dict:
        message = protocol.build("claim_request", device_id=self.device_id, job_id=job_id,
                                 lease_seconds=self.config.claim_lease_seconds)
        reply = await self._request(message, ("claim_request", job_id))
        if reply["kind"] == "claim_denied":
            raise AgentRefusal(reply["reason"], f"claim for {job_id} was denied")
        if reply["kind"] != "claim_grant":
            raise AgentRefusal("unknown_command", f"unexpected claim reply {reply['kind']}")
        return reply

    def expand(self, template_id: str, params: dict, *, job_dir: Path) -> list[str]:
        template = self.registry.get(template_id)
        if template is None:
            raise AgentRefusal("template_refused", f"workload template {template_id!r} is not allowlisted")
        return template.expand(params, job_dir=job_dir)

    async def execute_job(self, grant: dict) -> dict:
        """Durable acknowledge first, then start exactly one owned subprocess."""
        job_id, claim_id = grant["job_id"], grant["claim_id"]
        if self.state.has_run(job_id):
            raise AgentRefusal("duplicate_conflict", "this sidecar already acknowledged the job")
        template = self.registry.get(grant["template_id"])
        if template is None:
            raise AgentRefusal("template_refused", f"workload template {grant['template_id']!r} is unknown")
        job_dir = isolate_path(self.config.workspace_root, self.device_id, job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "out").mkdir(parents=True, exist_ok=True)
        argv = self.expand(grant["template_id"], grant["params"], job_dir=job_dir)
        argv_sha256 = hashlib.sha256(protocol.canonical_json(argv).encode("utf-8")).hexdigest()
        deadline_at = min(float(grant["deadline_at"]), protocol.now() + template.timeout_seconds,
                          protocol.now() + self.config.job_deadline_seconds)
        result_id = protocol.new_id()
        # Persisted before anything starts, locally first so a crash cannot forget it.
        self.state.record_ack(job_id=job_id, claim_id=claim_id, argv_sha256=argv_sha256, result_id=result_id,
                              template_id=grant["template_id"], work_dir=str(job_dir), deadline_at=deadline_at)
        ack = protocol.build("execution_ack", device_id=self.device_id, job_id=job_id, claim_id=claim_id,
                             argv_sha256=argv_sha256, prepared_at=protocol.now())
        try:
            await self._request(ack, ("execution_ack", job_id))
        except SessionClosed:
            # The claim is acknowledged and durable; the job still runs and the result waits for resend.
            pass
        return await self._run_owned(job_id=job_id, claim_id=claim_id, argv=argv, job_dir=job_dir,
                                     deadline_at=deadline_at)

    async def _run_owned(self, *, job_id: str, claim_id: str, argv: list[str], job_dir: Path,
                         deadline_at: float) -> dict:
        """Run one acknowledged job with bounded output and owned process cleanup."""
        started_at = protocol.now()
        empty_sha = hashlib.sha256(b"").hexdigest()
        linux = sys.platform.startswith("linux")
        process = None
        status_reader = status_writer = None
        parent_sock = child_sock = None
        spawn_error = None
        try:
            if psutil is None and not linux:
                raise OSError("owned process-family tracking requires the existing psutil package")
            if linux:
                parent_sock, child_sock = socket.socketpair()
                child_sock.set_inheritable(True)
                process = await asyncio.create_subprocess_exec(
                    sys.executable, "-c", _LINUX_SESSION_LAUNCHER,
                    json.dumps(argv, separators=(",", ":")), str(child_sock.fileno()),
                    cwd=str(job_dir), stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    env=_job_environment(job_dir), start_new_session=True,
                    pass_fds=(child_sock.fileno(),))
                child_sock.close()
                child_sock = None
                status_reader, status_writer = await asyncio.open_connection(sock=parent_sock, limit=256)
                parent_sock = None
                self._linux_status_readers[job_id] = status_reader
                self._linux_status_writers[job_id] = status_writer
                self._start_linux_status_pump(job_id, status_reader)
            else:
                process = await asyncio.create_subprocess_exec(
                    *argv, cwd=str(job_dir), stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    env=_job_environment(job_dir), start_new_session=False)
        except (OSError, ValueError) as error:
            spawn_error = error

        for sock in (parent_sock, child_sock):
            if sock is not None:
                sock.close()
        if process is None:
            # The ACK is already durable. Persist a terminal outcome so restart
            # reconciliation never leaves this job indefinitely in acked state.
            self.state.record_outcome(job_id=job_id, claim_id=claim_id, outcome="failed",
                                      exit_code=None, stdout_sha256=empty_sha,
                                      stderr_sha256=empty_sha, artifacts=[])
            record = {"job_id": job_id, "outcome": "failed", "exit_code": None,
                      "pid": None, "started_at": started_at, "finished_at": protocol.now(),
                      "artifacts": [], "spawns": 0, "truncated": False,
                      "stdout_bytes": 0, "stderr_bytes": 0,
                      "spawn_error": f"{type(spawn_error).__name__}: {str(spawn_error)[:256]}"}
            (job_dir / "agent-record.json").write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
            return record

        self._processes[job_id] = process
        family_stop = asyncio.Event()
        family_task = None
        stdout_task = asyncio.create_task(_collect_bounded(process.stdout, self.config.max_output_bytes))
        stderr_task = asyncio.create_task(_collect_bounded(process.stderr, self.config.max_output_bytes))
        timed_out = False
        workload_released = not linux
        job_exit_code = None
        result_error = None
        primary_error = spawn_error
        primary_tb = spawn_error.__traceback__ if spawn_error is not None else None
        cleanup_error = None
        output_results = None
        try:
            if spawn_error is not None:
                raise spawn_error
            self._hold_linux_session_identity(job_id, process.pid)
            self._capture_process_family(job_id, process.pid)
            if psutil is not None:
                family_task = asyncio.create_task(self._track_process_family(job_id, process.pid, family_stop))
            marker = job_dir / "spawn.count"
            with marker.open("a", encoding="utf-8") as handle:
                handle.write(f"spawn {len(argv)}\n")
            self._spawned[job_id] = len(marker.read_text(encoding="utf-8").splitlines())
            if linux:
                ready = await asyncio.wait_for(
                    asyncio.shield(self._linux_status_ready[job_id]), timeout=2.0)
                if ready != b"READY\n":
                    raise RuntimeError("Linux job launcher did not establish its child-subreaper boundary")
            self.state.mark_executing(job_id=job_id, claim_id=claim_id, pid=process.pid)
            with contextlib.suppress(SessionClosed):
                await self._notify(protocol.build("progress", device_id=self.device_id, job_id=job_id,
                                                  claim_id=claim_id, phase="running", stdout_bytes=0))
            remaining = max(0.25, deadline_at - protocol.now())
            if linux:
                process.stdin.write(b"GO\n")
                self._linux_workload_released.add(job_id)
                await process.stdin.drain()
                workload_released = True
                try:
                    line = await asyncio.wait_for(
                        asyncio.shield(self._linux_status_results[job_id]), timeout=remaining)
                except asyncio.TimeoutError:
                    timed_out = True
                else:
                    if not line:
                        raise RuntimeError("Linux session launcher closed before reporting workload outcome")
                    status = line.decode("utf-8", "replace").strip()
                    if status.startswith("ERROR:"):
                        result_error = status[:512]
                        job_exit_code = 127
                    elif status.startswith("EXIT:"):
                        try:
                            job_exit_code = int(status[5:])
                        except ValueError as error:
                            raise RuntimeError("Linux session launcher returned an invalid EXIT status") from error
                    else:
                        raise RuntimeError("Linux session launcher returned an unframed workload status")
            else:
                try:
                    await asyncio.wait_for(process.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    timed_out = True
                job_exit_code = process.returncode
        except BaseException as error:
            primary_error = error
            primary_tb = error.__traceback__
        finally:
            if family_task is not None:
                family_stop.set()
                await asyncio.gather(family_task, return_exceptions=True)
            try:
                await asyncio.shield(self._terminate(process, job_id))
            except BaseException as error:
                cleanup_error = error
            try:
                output_results = await asyncio.wait_for(
                    asyncio.gather(stdout_task, stderr_task), timeout=2.0)
            except BaseException as error:
                cleanup_error = cleanup_error or error
                await _drain_bounded_tasks(stdout_task, stderr_task)
            pending_linux_cleanup = job_id in getattr(self, "_pending_linux_cleanup", {})
            if linux and not pending_linux_cleanup and job_id in self._linux_status_pumps:
                try:
                    await self._finish_linux_status_pump(job_id)
                except BaseException as error:
                    cleanup_error = cleanup_error or error
                    pending_linux_cleanup = job_id in getattr(self, "_pending_linux_cleanup", {})
            if status_writer is not None and not pending_linux_cleanup:
                status_writer.close()
                with contextlib.suppress(Exception):
                    await status_writer.wait_closed()
            if not pending_linux_cleanup:
                self._processes.pop(job_id, None)
                self._process_families.pop(job_id, None)
                getattr(self, "_linux_status_readers", {}).pop(job_id, None)
                getattr(self, "_linux_status_writers", {}).pop(job_id, None)
                for mapping in (self._linux_status_pumps, self._linux_status_ready,
                                self._linux_status_results, self._linux_status_cleanup,
                                self._linux_status_errors, self._linux_status_final_sent,
                                self._linux_status_drained, self._linux_status_close_expected):
                    mapping.pop(job_id, None)
                getattr(self, "_linux_workload_released", set()).discard(job_id)
                self._release_linux_session_identity(job_id)

        if primary_error is not None or cleanup_error is not None:
            failure = primary_error or cleanup_error
            if primary_error is not None and cleanup_error is not None:
                setattr(primary_error, "cleanup_error", cleanup_error)
            stdout, stderr = (output_results[0][0], output_results[1][0]) if output_results else (b"", b"")
            try:
                self.state.record_outcome(job_id=job_id, claim_id=claim_id, outcome="failed",
                                          exit_code=job_exit_code, stdout_sha256=hashlib.sha256(stdout).hexdigest(),
                                          stderr_sha256=hashlib.sha256(stderr).hexdigest(), artifacts=[])
            except BaseException as record_error:
                setattr(failure, "outcome_record_error", record_error)
            if primary_error is not None:
                raise primary_error.with_traceback(primary_tb)
            raise cleanup_error
        (stdout, stdout_cut), (stderr, stderr_cut) = output_results
        if linux and job_exit_code is None and not timed_out:
            raise RuntimeError("Linux workload completed without a durable exit status")
        artifacts = self._collect_artifacts(job_dir)
        if job_id in self._cancelled:
            outcome_name = "cancelled"
        elif timed_out:
            outcome_name = "deadline_exceeded"
        elif job_exit_code == 0:
            outcome_name = "completed"
        else:
            outcome_name = "failed"
        stdout_sha = hashlib.sha256(stdout).hexdigest()
        stderr_sha = hashlib.sha256(stderr).hexdigest()
        self.state.record_outcome(job_id=job_id, claim_id=claim_id, outcome=outcome_name,
                                  exit_code=job_exit_code, stdout_sha256=stdout_sha,
                                  stderr_sha256=stderr_sha, artifacts=artifacts)
        record = {"job_id": job_id, "outcome": outcome_name, "exit_code": job_exit_code,
                  "pid": process.pid, "started_at": started_at, "finished_at": protocol.now(),
                  "artifacts": artifacts, "spawns": self._spawned[job_id],
                  "truncated": bool(stdout_cut or stderr_cut),
                  "stdout_bytes": len(stdout), "stderr_bytes": len(stderr)}
        if result_error is not None:
            record["spawn_error"] = result_error
        (job_dir / "agent-record.json").write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
        return record

    async def _terminate(self, process: asyncio.subprocess.Process, job_id: str) -> tuple[bytes, bytes]:
        """Serialize cleanup so cancellation and task drain cannot race the same job."""
        async with self._process_cleanup_lock:
            if (sys.platform.startswith("linux") and process.returncode is not None
                    and job_id not in self._linux_session_fds):
                return b"", b""
            return await self._terminate_locked(process, job_id)

    async def cancel(self, job_id: str, reason: str) -> str:
        self._cancelled.add(job_id)
        process = self._processes.get(job_id)
        if process is not None:
            await self._terminate(process, job_id)
        self._record_history('events', {"kind": "cancel", "job_id": job_id, "reason": reason})
        return job_id

    def _collect_artifacts(self, job_dir: Path) -> list[dict]:
        root = job_dir / "out"
        try:
            root_info = root.lstat()
        except FileNotFoundError:
            return []
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if not stat.S_ISDIR(root_info.st_mode) or stat.S_ISLNK(root_info.st_mode) \
                or getattr(root_info, "st_file_attributes", 0) & reparse_flag:
            raise AgentRefusal("path_escape", "job output must be a real contained directory")
        found: list[dict] = []
        total = 0
        for path in root.rglob("*"):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & reparse_flag:
                raise AgentRefusal("path_escape", "symlink or reparse output is refused")
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise AgentRefusal("path_escape", "output must be a regular file with one link")
            if len(found) >= self.config.max_artifact_files or total + info.st_size > self.config.max_artifact_bytes:
                raise AgentRefusal("frame_too_large", "present outputs exceed the configured job artifact policy")
            relative = "out/" + path.relative_to(root).as_posix()
            data = _artifact_file_bytes(job_dir, relative, self.config.max_artifact_bytes - total)
            total += len(data)
            found.append({"path": relative, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
        return sorted(found, key=lambda item: item["path"])

    # --------------------------------------------------------------------- result delivery
    def _read_artifact(self, job_id: str, artifact: dict) -> bytes:
        protocol.validate_artifacts([artifact])
        if not artifact["path"].startswith("out/"):
            raise AgentRefusal("path_escape", "artifact must be inside the job output directory")
        if artifact["bytes"] > self.config.max_artifact_bytes:
            raise AgentRefusal("frame_too_large", "artifact exceeds the configured byte policy")
        job_dir = isolate_path(self.config.workspace_root, self.device_id, job_id)
        data = _artifact_file_bytes(job_dir, artifact["path"], self.config.max_artifact_bytes)
        if len(data) != artifact["bytes"] or hashlib.sha256(data).hexdigest() != artifact["sha256"]:
            raise AgentRefusal("invalid_value", "local artifact size or digest changed")
        return data

    async def _transfer_artifacts(self, job_id: str, claim_id: str, artifacts: list[dict]) -> None:
        if len(artifacts) > self.config.max_artifact_files or sum(row["bytes"] for row in artifacts) > self.config.max_artifact_bytes:
            raise AgentRefusal("frame_too_large", "artifact manifest exceeds the configured job policy")
        for artifact in artifacts:
            data = self._read_artifact(job_id, artifact)
            identity = {"device_id": self.device_id, "job_id": job_id, "claim_id": claim_id,
                        "path": artifact["path"]}
            reply = await self._request(protocol.build("artifact_offer", **identity,
                                sha256=artifact["sha256"], bytes=artifact["bytes"]), ("artifact_offer", job_id))
            while True:
                if (reply["kind"] != "artifact_ack" or reply["device_id"] != self.device_id
                        or reply["job_id"] != job_id or reply["path"] != artifact["path"]
                        or reply["sha256"] != artifact["sha256"] or reply["bytes"] != len(data)
                        or reply["offset"] > len(data) or reply["complete"] != (reply["offset"] == len(data))):
                    raise AgentRefusal("identity_mismatch", "artifact custody reply does not match its byte stream")
                if reply["complete"]:
                    break
                offset = reply["offset"]
                chunk = data[offset:offset + protocol.MAX_ARTIFACT_CHUNK_BYTES]
                reply = await self._request(protocol.build("artifact_chunk", **identity, offset=offset,
                                     data_b64=base64.b64encode(chunk).decode("ascii")), ("artifact_chunk", job_id))
                if reply.get("offset", -1) != offset + len(chunk):
                    raise AgentRefusal("identity_mismatch", "artifact chunk was not durably acknowledged")

    async def deliver_result(self, *, job_id: str, claim_id: str, result_id: str) -> dict | None:
        """Send the durable outcome; the same result_id makes every retry idempotent."""
        record = self.state.outcome(job_id)
        if record is None or record["state"] != "result_pending" or record["result_id"] != result_id:
            return None
        payload = record["payload"]
        await self._transfer_artifacts(job_id, claim_id, payload["artifacts"])
        message = protocol.build("result", device_id=self.device_id, job_id=job_id, claim_id=claim_id,
                                 result_id=result_id, outcome=payload["outcome"],
                                 exit_code=payload["exit_code"],
                                 started_at=record["started_at"] or payload["finished_at"],
                                 finished_at=payload["finished_at"], stdout_sha256=payload["stdout_sha256"],
                                 stderr_sha256=payload["stderr_sha256"], artifacts=payload["artifacts"])
        reply = await self._request(message, ("result", job_id))
        if reply["kind"] == "result_ack":
            if (reply["device_id"] != self.device_id or reply["job_id"] != job_id
                    or reply["result_id"] != result_id or reply["state"] != payload["outcome"]):
                raise AgentRefusal("identity_mismatch", "result acknowledgment does not match the durable outcome")
            self.state.mark_delivered(job_id)
            self._cancelled.discard(job_id)
        return reply

    async def resend_outstanding(self) -> list[dict]:
        """Durable outcomes that the controller never acknowledged are resent, never re-executed."""
        acks = []
        for row in self.state.outstanding():
            if row["state"] != "result_pending":
                continue
            with contextlib.suppress(SessionClosed):
                reply = await self._resend_reconciled_result(row)
                if reply is not None:
                    acks.append(reply)
        return acks

    async def _resend_reconciled_result(self, row: dict) -> dict | None:
        """Reconcile one completed claim before any artifact bytes leave this agent."""
        job_id, claim_id, result_id = row.get("job_id"), row.get("claim_id"), row.get("result_id")
        if not all(protocol.is_id(value) for value in (job_id, claim_id, result_id)):
            raise AgentRefusal("identity_mismatch", "pending result has invalid job, claim, or result identity")
        outcome = self.state.outcome(job_id)
        if (outcome is None or outcome.get("state") != "result_pending"
                or outcome.get("claim_id") != claim_id or outcome.get("result_id") != result_id):
            raise AgentRefusal("identity_mismatch", "pending result no longer matches its durable claim")

        request = protocol.build("reconcile_request", device_id=self.device_id, pending=[{
            "job_id": job_id, "claim_id": claim_id, "result_id": result_id, "state": "result_pending",
        }])
        reply = await self._request(request, ("reconcile_request", self.device_id))
        directives = reply.get("directives")
        if (reply.get("kind") != "reconcile_response" or reply.get("device_id") != self.device_id
                or not isinstance(directives, list) or len(directives) != 1
                or directives[0].get("job_id") != job_id):
            raise AgentRefusal("identity_mismatch", "result reconciliation response does not match its request")
        action = directives[0].get("action")
        if action == "already_recorded":
            self.state.mark_delivered(job_id)
            self._cancelled.discard(job_id)
            return None
        if action != "resend_result":
            raise AgentRefusal("reconcile_hold", "controller holds this completed claim for reconciliation")
        return await self.deliver_result(job_id=job_id, claim_id=claim_id, result_id=result_id)

    async def reconcile(self) -> dict | None:
        pending = self.state.reconcile_pending()
        if not pending:
            return None
        message = protocol.build("reconcile_request", device_id=self.device_id, pending=pending)
        reply = await self._request(message, ("reconcile_request", self.device_id))
        for directive in reply.get("directives", []):
            row = next((item for item in pending if item["job_id"] == directive["job_id"]), None)
            if row is None:
                continue
            if directive["action"] == "already_recorded":
                self.state.mark_delivered(directive["job_id"])
            elif directive["action"] == "resend_result":
                with contextlib.suppress(SessionClosed):
                    await self.deliver_result(job_id=row["job_id"], claim_id=row["claim_id"],
                                              result_id=row["result_id"])
        return reply

    # ------------------------------------------------------------------------------ session
    async def next_event(self, timeout: float) -> dict | None:
        try:
            return await asyncio.wait_for(self._pushes.get(), timeout=timeout)
        except (asyncio.TimeoutError, TimeoutError):
            return None

    async def handle_event(self, message: dict) -> asyncio.Task | None:
        self._validate_worker_message(message)
        kind = message["kind"]
        if kind == "dispatch":
            if message["device_id"] != self.device_id:
                raise AgentRefusal("identity_mismatch", "dispatch offered to another sidecar")
            if self.state.has_run(message["job_id"]):
                return None
            grant = await self.claim(message["job_id"])
            task = asyncio.create_task(self.execute_job(grant))
            self._tasks[message["job_id"]] = task
            return task
        if kind == "cancel":
            await self.cancel(message["job_id"], message["reason"])
            return None
        if kind == "refusal":
            self._record_history("refusals", message)
            return None
        self._record_history("events", message)
        return None

    async def wait_for_tasks(self, timeout: float = 5.0) -> None:
        """Drain owned jobs, then stop their children and cancel within a bounded window."""
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) \
                or not math.isfinite(float(timeout)) or timeout < 0:
            raise ValueError("task drain timeout must be a finite non-negative number")
        tasks = {task for task in self._tasks.values() if not task.done()}
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=float(timeout))
        if not pending:
            return
        owned = [(job_id, self._processes.get(job_id)) for job_id, task in self._tasks.items()
                 if task in pending and self._processes.get(job_id) is not None]
        cleanup_failures = []
        if owned:
            cleanup = await asyncio.gather(*(self._terminate(process, job_id) for job_id, process in owned),
                                           return_exceptions=True)
            cleanup_failures = [item for item in cleanup if isinstance(item, BaseException)]
        for task in pending:
            task.cancel()
        _, pending = await asyncio.wait(pending, timeout=1.0)
        if pending:
            raise TimeoutError(f"{len(pending)} owned job task(s) did not drain")
        if cleanup_failures:
            raise RuntimeError("owned process-family cleanup failed") from cleanup_failures[0]

    async def run(self, *, stop_after_seconds: float | None = None,
                  stop_event: asyncio.Event | None = None, reconnect: bool = True) -> dict:
        """Run continuously until an explicit stop event or optional finite deadline."""
        if stop_after_seconds is not None and (
                not isinstance(stop_after_seconds, (int, float))
                or isinstance(stop_after_seconds, bool)
                or not math.isfinite(float(stop_after_seconds))
                or float(stop_after_seconds) < 0):
            raise ValueError("stop_after_seconds must be a finite non-negative number")
        deadline = None if stop_after_seconds is None else time.monotonic() + float(stop_after_seconds)
        self._stop_event = stop_event
        self._io_deadline = deadline
        identity = self.resolve_identity()
        attempts = 0

        def stopping() -> bool:
            return (stop_event is not None and stop_event.is_set()) or (
                deadline is not None and time.monotonic() >= deadline)

        async def pause_before_reconnect(delay: float) -> None:
            if stop_event is None:
                await asyncio.sleep(delay)
                return
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

        fatal_errors = (ssl.SSLError, protocol.ProtocolError, AgentRefusal)
        transport_errors = (SessionClosed, ConnectionError, OSError)
        try:
            if not stopping() and (identity["enrolled"] or getattr(self, "enrollment_token", None)):
                try:
                    await self.enroll()
                except SessionClosed:
                    if not stopping():
                        raise
            while not stopping():
                try:
                    await self.connect()
                    attempts = 0
                    await self.reconcile()
                    await self.resend_outstanding()
                    await self.heartbeat()
                    await self.report_runtime()
                    while self.connected and not stopping():
                        if self._session_error is not None:
                            raise self._session_error
                        timeout = float(self.config.heartbeat_interval_seconds)
                        if deadline is not None:
                            timeout = min(timeout, max(0.0, deadline - time.monotonic()))
                        if timeout <= 0:
                            break
                        await self.drain_events(timeout)
                        if self._session_error is not None:
                            raise self._session_error
                        if stopping():
                            break
                        await self.resend_outstanding()
                        await self.heartbeat()
                        await self.report_runtime()
                    await self.disconnect()
                    if stopping() or not reconnect:
                        break
                    # A clean remote close is also recoverable; reconnect after a short pause.
                    attempts += 1
                    await pause_before_reconnect(min(2.0, 0.1 * (2 ** min(attempts - 1, 4))))
                except fatal_errors as error:
                    self._record_history("refusals", {"code": "integrity_failure", "detail": str(error)[:512],
                                                       "error_type": type(error).__name__})
                    raise
                except transport_errors as error:
                    await self.disconnect()
                    if stopping() or not reconnect:
                        self._record_history("refusals", {"code": "transport_closed", "detail": str(error)[:512]})
                        break
                    attempts += 1
                    await pause_before_reconnect(min(2.0, 0.1 * (2 ** min(attempts - 1, 4))))
        finally:
            primary_error = sys.exc_info()[1]
            cleanup_errors = []
            try:
                await self.wait_for_tasks(5.0)
            except BaseException as error:
                cleanup_errors.append(error)
            try:
                if self._writer is not None or self._read_task is not None:
                    await self.disconnect()
            except BaseException as error:
                cleanup_errors.append(error)
            for error in cleanup_errors:
                self._record_history("refusals", {"code": "cleanup_failure", "error_type": type(error).__name__,
                                                   "detail": str(error)[:512]})
            if primary_error is None and cleanup_errors:
                raise cleanup_errors[0]
        return {"device_id": self.device_id, "spawns": dict(self._spawned),
                "outstanding": [row["job_id"] for row in self.state.outstanding()],
                "refusals": list(self.refusals), "events": [item["kind"] for item in self.events]}

    async def drain_events(self, timeout: float) -> None:
        message = await self.next_event(timeout)
        if message is None:
            return
        task = await self.handle_event(message)
        if task is not None:
            job_id = message["job_id"]
            self._tasks[job_id] = task
            task.add_done_callback(lambda completed, jid=job_id: self._job_task_finished(jid, completed))

    def _job_task_finished(self, job_id: str, task: asyncio.Task) -> None:
        if self._tasks.get(job_id) is task:
            self._tasks.pop(job_id, None)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            self._record_history('refusals', {"code": "job_task_failed", "job_id": job_id,
                                  "error_type": type(error).__name__, "detail": str(error)[:512]})
            fatal = AgentRefusal("state_integrity", f"job task failed ({type(error).__name__}): {error}")
            fatal.__cause__ = error
            self._fail_waiters(fatal)

    def _capture_process_family(self, job_id: str, root_pid: int) -> None:
        """Snapshot exact process birth identities for this Windows-owned tree."""
        if psutil is None:
            if os.name == "nt" or not sys.platform.startswith("linux"):
                raise RuntimeError("psutil unavailable for process-family ownership")
            return
        family = self._process_families.setdefault(job_id, {})
        try:
            root = psutil.Process(root_pid)
            family.setdefault(root.pid, root.create_time())
            for child in root.children(recursive=True):
                family.setdefault(child.pid, child.create_time())
        except psutil.NoSuchProcess:
            return

    async def _finish_linux_status_pump(self, job_id: str) -> None:
        pump = self._linux_status_pumps.get(job_id)
        if pump is None:
            return
        if not (self._linux_status_close_expected[job_id].is_set() or (
                self._linux_status_drained[job_id].is_set()
                and self._linux_status_final_sent[job_id].is_set())):
            raise RuntimeError("cannot release Linux status reader before no-workload or DRAINED proof")
        try:
            await asyncio.wait_for(asyncio.shield(pump), timeout=1.0)
        except asyncio.TimeoutError as error:
            raise RuntimeError("Linux status reader did not close after launcher reap") from error
        status_error = self._linux_status_errors[job_id]
        if status_error.done():
            status_error.result()

    def _hold_linux_session_identity(self, job_id: str, root_pid: int) -> None:
        """Pin the just-created session leader identity until its job group drains."""
        if not sys.platform.startswith("linux"):
            return
        if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
            raise RuntimeError("Linux pidfd support is required for safe job-session cleanup")
        pidfd = os.pidfd_open(root_pid, 0)
        try:
            identity = _linux_proc_identity(root_pid)
            if identity is None or identity[1] != root_pid or identity[2] != root_pid:
                raise RuntimeError("cannot verify isolated Linux session leader identity")
            self._linux_session_fds[job_id] = pidfd
            self._linux_session_births[job_id] = identity[3]
        except BaseException:
            os.close(pidfd)
            raise

    async def _next_linux_cleanup_status(self, job_id: str, timeout: float) -> bytes:
        queue = self._linux_status_cleanup[job_id]
        status_error = self._linux_status_errors[job_id]
        if status_error.done():
            status_error.result()
        get_task = asyncio.create_task(queue.get())
        try:
            done, _ = await asyncio.wait((get_task, status_error), timeout=timeout,
                                         return_when=asyncio.FIRST_COMPLETED)
            if status_error in done:
                status_error.result()
            if get_task in done:
                return get_task.result()
            raise asyncio.TimeoutError
        finally:
            if not get_task.done():
                get_task.cancel()
                await asyncio.gather(get_task, return_exceptions=True)

    async def _pump_linux_status(self, job_id: str, reader: asyncio.StreamReader) -> None:
        ready = False
        result_seen = False
        drained_seen = False
        error_before_ready = False
        try:
            while True:
                line = await reader.readline()
                if not line:
                    if error_before_ready or self._linux_status_close_expected[job_id].is_set() or (
                            self._linux_status_drained[job_id].is_set()
                            and self._linux_status_final_sent[job_id].is_set()):
                        return
                    raise RuntimeError("Linux job launcher closed its status stream before a verified drain")
                if len(line) > 256 or not line.endswith(b"\n"):
                    raise RuntimeError("Linux job launcher status line exceeded its framing bound")
                if line == b"READY\n":
                    if ready:
                        raise RuntimeError("Linux job launcher repeated READY")
                    ready = True
                    self._linux_status_ready[job_id].set_result(line)
                elif line.startswith(b"EXIT:"):
                    if not ready or result_seen:
                        raise RuntimeError("Linux job launcher returned an out-of-order/duplicate EXIT")
                    raw_code = line[5:-1]
                    if not re.fullmatch(rb"-?(?:0|[1-9][0-9]{0,5})", raw_code):
                        raise RuntimeError("Linux job launcher returned an invalid EXIT status")
                    result_seen = True
                    self._linux_status_results[job_id].set_result(line)
                elif line.startswith(b"ERROR:"):
                    if result_seen:
                        raise RuntimeError("Linux job launcher repeated its ERROR result")
                    result_seen = True
                    self._linux_status_results[job_id].set_result(line)
                    if not ready:
                        error_before_ready = True
                        self._linux_status_ready[job_id].set_exception(
                            RuntimeError("Linux job launcher failed before READY: " + line[:160].decode("utf-8", "replace")))
                elif line in (b"BUSY\n", b"DRAINED\n"):
                    if not result_seen or drained_seen:
                        raise RuntimeError("Linux job launcher returned cleanup status out of order")
                    if line == b"DRAINED\n":
                        drained_seen = True
                    await self._linux_status_cleanup[job_id].put(line)
                else:
                    raise RuntimeError("Linux job launcher returned an unknown status frame")
        except asyncio.CancelledError:
            raise
        except BaseException as error:
            for future in (self._linux_status_ready[job_id], self._linux_status_results[job_id]):
                if not future.done():
                    future.set_exception(error)
            if not self._linux_status_errors[job_id].done():
                cleanup_error = RuntimeError(
                    f"Linux status stream failed: {type(error).__name__}: {str(error)[:256]}")
                cleanup_error.__cause__ = error
                self._linux_status_errors[job_id].set_exception(cleanup_error)

    def _release_linux_session_identity(self, job_id: str) -> None:
        pidfd = self._linux_session_fds.pop(job_id, None)
        self._linux_session_births.pop(job_id, None)
        if pidfd is not None:
            os.close(pidfd)

    def _start_linux_status_pump(self, job_id: str, reader: asyncio.StreamReader) -> None:
        """Give one bounded task sole ownership of this launcher's status stream."""
        loop = asyncio.get_running_loop()
        self._linux_status_ready[job_id] = loop.create_future()
        self._linux_status_results[job_id] = loop.create_future()
        self._linux_status_cleanup[job_id] = asyncio.Queue(maxsize=2)
        self._linux_status_errors[job_id] = loop.create_future()
        self._linux_status_final_sent[job_id] = asyncio.Event()
        self._linux_status_drained[job_id] = asyncio.Event()
        self._linux_status_close_expected[job_id] = asyncio.Event()
        for future in (self._linux_status_ready[job_id], self._linux_status_results[job_id],
                       self._linux_status_errors[job_id]):
            future.add_done_callback(lambda item: item.exception()
                                     if not item.cancelled() and item.exception() is not None else None)
        self._linux_status_pumps[job_id] = asyncio.create_task(
            self._pump_linux_status(job_id, reader))

    async def _terminate_locked(self, process: asyncio.subprocess.Process, job_id: str) -> tuple[bytes, bytes]:
        """Stop the owned process family, escalate, and reap its launcher."""
        self._capture_process_family(job_id, process.pid)
        if os.name == "nt":
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    await asyncio.wait_for(process.wait(), timeout=2.0)
            self._capture_process_family(job_id, process.pid)
        elif sys.platform.startswith("linux"):
            pidfd = self._linux_session_fds.get(job_id)
            leader_birth = self._linux_session_births.get(job_id)
            if job_id not in getattr(self, "_linux_workload_released", set()):
                # GO was never written, so no approved child can exist. Reap
                # only this directly owned launcher if readiness failed.
                close_expected = getattr(self, "_linux_status_close_expected", {}).get(job_id)
                if close_expected is not None:
                    close_expected.set()
                if process.stdin is not None and not process.stdin.is_closing():
                    process.stdin.close()
                if process.returncode is None:
                    try:
                        await asyncio.wait_for(process.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        with contextlib.suppress(ProcessLookupError):
                            process.terminate()
                        await asyncio.wait_for(process.wait(), timeout=2.0)
                getattr(self, "_pending_linux_cleanup", {}).pop(job_id, None)
                getattr(self, "_linux_workload_released", set()).discard(job_id)
                self._release_linux_session_identity(job_id)
                return b"", b""
            if pidfd is None or leader_birth is None:
                error = RuntimeError("Linux session identity is unavailable after GO; family cleanup is unverified")
                getattr(self, "_pending_linux_cleanup", {}).setdefault(job_id, {}).update({
                    "pid": process.pid, "birth_ticks": leader_birth, "pidfd": pidfd,
                    "recorded_at": protocol.now(), "error_type": type(error).__name__,
                    "detail": str(error)[:512],
                })
                raise error
            else:
                try:
                    await asyncio.to_thread(_terminate_linux_session, process.pid, leader_birth, pidfd)
                    reader = getattr(self, "_linux_status_readers", {}).get(job_id)
                    if reader is None:
                        raise RuntimeError("Linux job launcher status channel is unavailable during family drain")
                    deadline = time.monotonic() + 4.0
                    async def send_stop() -> None:
                        if process.stdin is None or process.stdin.is_closing():
                            raise RuntimeError("Linux job launcher control channel closed before family drain")
                        process.stdin.write(b"STOP\n")
                        await process.stdin.drain()
                    await send_stop()
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise RuntimeError("Linux job family did not drain before cleanup deadline")
                        reply = await self._next_linux_cleanup_status(job_id, remaining)
                        if reply == b"DRAINED\n":
                            self._linux_status_drained[job_id].set()
                            break
                        if reply != b"BUSY\n":
                            raise RuntimeError("Linux job launcher returned an invalid family-drain status")
                        await asyncio.to_thread(_terminate_linux_session, process.pid, leader_birth, pidfd)
                        await send_stop()
                    self._linux_status_final_sent[job_id].set()
                    process.stdin.write(b"FINAL\n")
                    await process.stdin.drain()
                    process.stdin.close()
                    try:
                        await asyncio.wait_for(process.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        # DRAINED proves this exact anchor has no remaining children.
                        signal.pidfd_send_signal(pidfd, signal.SIGTERM)
                        try:
                            await asyncio.wait_for(process.wait(), timeout=1.0)
                        except asyncio.TimeoutError:
                            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                            await asyncio.wait_for(process.wait(), timeout=1.0)
                    await self._finish_linux_status_pump(job_id)
                except BaseException as error:
                    getattr(self, "_pending_linux_cleanup", {}).setdefault(job_id, {}).update({
                        "pid": process.pid, "birth_ticks": leader_birth, "pidfd": pidfd,
                        "recorded_at": protocol.now(), "error_type": type(error).__name__,
                        "detail": str(error)[:512],
                    })
                    raise
                getattr(self, "_pending_linux_cleanup", {}).pop(job_id, None)
                self._release_linux_session_identity(job_id)
        elif process.returncode is None:
            # Non-Linux POSIX retains its existing isolated process-group path.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await asyncio.wait_for(process.wait(), timeout=2.0)
        # Non-Linux descendants use exact (PID, creation time) snapshots.
        await asyncio.to_thread(self._terminate_tracked_descendants, job_id, process.pid)
        return b"", b""

    def _terminate_tracked_descendants(self, job_id: str, root_pid: int) -> None:
        """Terminate only recorded descendants whose PID and creation time still match."""
        if psutil is None:
            if sys.platform.startswith("linux"):
                return
            raise RuntimeError("psutil unavailable for process-family cleanup")
        family = self._process_families.get(job_id, {})
        owned = []
        for pid, birth in family.items():
            if pid == root_pid:
                continue
            try:
                process = psutil.Process(pid)
                if process.create_time() == birth:
                    owned.append((process, birth))
            except psutil.NoSuchProcess:
                continue
        processes = []
        for process, birth in reversed(owned):
            try:
                if process.create_time() == birth and process.is_running():
                    process.terminate()
                    processes.append(process)
            except psutil.NoSuchProcess:
                continue
        _, alive = psutil.wait_procs(processes, timeout=1.0)
        survivors = []
        for process in alive:
            try:
                birth = next(item_birth for item, item_birth in owned if item.pid == process.pid)
                if process.create_time() == birth and process.is_running():
                    process.kill()
                    survivors.append(process)
            except psutil.NoSuchProcess:
                continue
        _, alive = psutil.wait_procs(survivors, timeout=1.0)
        for process in alive:
            birth = next((item_birth for item, item_birth in owned if item.pid == process.pid), None)
            try:
                if birth is not None and process.create_time() == birth and process.is_running():
                    raise RuntimeError(f"owned descendant {process.pid} survived terminate/kill")
            except psutil.NoSuchProcess:
                continue

    async def _track_process_family(self, job_id: str, root_pid: int, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self._capture_process_family(job_id, root_pid)
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.025)
            except asyncio.TimeoutError:
                pass
        self._capture_process_family(job_id, root_pid)

    async def recover_pending_linux_cleanup(self, job_id: str) -> bool:
        """Retry one explicitly selected Linux job drain while retaining its anchor identity."""
        pending = getattr(self, "_pending_linux_cleanup", {}).get(job_id)
        if pending is None:
            return False
        process = self._processes.get(job_id)
        if (process is None or process.pid != pending["pid"]
                or self._linux_session_births.get(job_id) != pending["birth_ticks"]
                or self._linux_session_fds.get(job_id) != pending["pidfd"]):
            raise RuntimeError("pending Linux cleanup ownership no longer matches its held anchor")
        await self._terminate(process, job_id)
        if job_id in self._pending_linux_cleanup:
            return False
        writer = self._linux_status_writers.pop(job_id, None)
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        self._linux_status_readers.pop(job_id, None)
        self._processes.pop(job_id, None)
        self._process_families.pop(job_id, None)
        for mapping in (self._linux_status_pumps, self._linux_status_ready,
                        self._linux_status_results, self._linux_status_cleanup,
                        self._linux_status_errors, self._linux_status_final_sent,
                        self._linux_status_drained, self._linux_status_close_expected):
            mapping.pop(job_id, None)
        self._linux_workload_released.discard(job_id)
        return True



def _job_environment(job_dir: Path) -> dict[str, str]:
    """Least privilege: a minimal job-scoped environment, never the inherited full environment."""
    root = str(job_dir)
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    return {
        "PATH": os.pathsep.join([str(Path(sys.executable).parent), system_root]),
        "SYSTEMROOT": system_root,
        "WINDIR": system_root,
        "TEMP": root,
        "TMP": root,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HERIZON_SIDECAR_JOB_DIR": root,
    }


def _artifact_file_bytes(job_dir: Path, relative: str, byte_limit: int) -> bytes:
    """Read one regular single-link artifact; Linux traversal uses held no-follow directory FDs."""
    parts = relative.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise AgentRefusal("path_escape", "unsafe artifact path")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        with contextlib.ExitStack() as scope:
            if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
                directory = os.open(job_dir, flags | os.O_DIRECTORY)
                scope.callback(os.close, directory)
                for part in parts[:-1]:
                    directory = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
                    scope.callback(os.close, directory)
                descriptor = os.open(parts[-1], flags, dir_fd=directory)
            else:
                path = job_dir
                for part in parts:
                    path = path / part
                    info = path.lstat()
                    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                        raise AgentRefusal("path_escape", "artifact contains a link or reparse point")
                descriptor = os.open(path, flags)
            with os.fdopen(descriptor, "rb") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise AgentRefusal("path_escape", "artifact is not a regular single-link file")
                if info.st_size > byte_limit:
                    raise AgentRefusal("frame_too_large", "artifact exceeds its byte policy")
                return handle.read(byte_limit + 1)
    except OSError as error:
        raise AgentRefusal("path_escape", "artifact is unavailable or contains a refused link") from error


def _bound(data: bytes, limit: int) -> tuple[bytes, bool]:
    if not data:
        return b"", False
    return (data[:limit], len(data) > limit)


def _require_controller_peer(writer) -> tuple[str, str]:
    """Require the verified TLS peer to carry the controller role."""
    tls = writer.get_extra_info("ssl_object")
    if tls is None:
        raise AgentRefusal("insecure_transport", "controller connection did not negotiate TLS")
    identity = protocol.peer_identity(tls.getpeercert())
    if identity is None:
        raise AgentRefusal("identity_mismatch", "controller certificate carries no sidecar identity URI")
    if identity[0] != protocol.ROLE_CONTROLLER:
        raise AgentRefusal("unauthorized_role", f"certificate role {identity[0]} is not controller")
    return identity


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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="li.sidecar_agent")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--check-config", action="store_true",
                        help="validate configuration and credential material without connecting")
    parser.add_argument("--enroll-token", default=None,
                        help="one-use operator enrollment token (or set HERIZON_SIDECAR_TOKEN)")
    parser.add_argument("--run-seconds", type=float, default=None,
                        help="optional finite run window; omit to run continuously until interrupted")
    args = parser.parse_args(argv)
    try:
        config = AgentConfig.load(args.config)
    except (AgentRefusal, OSError) as error:
        print(f"CONFIG_REFUSED {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    if args.check_config:
        try:
            config.check()
        except (AgentRefusal, OSError, ssl.SSLError) as error:
            print(f"CONFIG_REFUSED {type(error).__name__}: {error}", file=sys.stderr)
            return 2
        print(f"CONFIG_OK controller={config.controller_host} state={config.state_path}")
        return 0
    token = args.enroll_token or os.environ.get("HERIZON_SIDECAR_TOKEN")

    async def run() -> dict:
        agent = SidecarAgent(config, enrollment_token=token)
        stop_event = asyncio.Event()
        previous = {}
        primary_error = None
        try:
            loop = asyncio.get_running_loop()
            previous = _install_shutdown_signal_handlers(loop, stop_event)
            return await agent.run(stop_after_seconds=args.run_seconds, stop_event=stop_event)
        except BaseException as error:
            primary_error = error
            raise
        finally:
            cleanup_error = None
            try:
                await agent.close()
            except BaseException as error:
                cleanup_error = error
            restore_errors = _restore_shutdown_signal_handlers(previous)
            if primary_error is None:
                if cleanup_error is not None:
                    raise cleanup_error
                if restore_errors:
                    raise restore_errors[0]

    try:
        summary = asyncio.run(run())
    except (ConnectionError, OSError, AgentRefusal, SignalRegistrationError, ssl.SSLError) as error:
        print(f"AGENT_STOPPED {type(error).__name__}: {error}", file=sys.stderr)
        return 3
    print(f"AGENT_STOPPED device={summary['device_id']} spawns={summary['spawns']} "
          f"events={len(summary['events'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
