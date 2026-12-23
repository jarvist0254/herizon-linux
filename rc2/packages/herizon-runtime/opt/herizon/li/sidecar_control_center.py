"""Native five-card Sidecar Control Center: an operator's view of the management plane.

The fleet is exactly five *configured* UUID slots, never a discovered population — the closed
``ADMIN_OPERATIONS`` set has no list or discovery call, so a device browser would be an
invention. Unreachable facts render as ``Not reported`` rather than a plausible zero, and every
action gate is enforced here before a byte reaches the operator client, because the ledger
validates formats only: it does not check the allowlist, nor that the target is registered or online.

Decisions named by SPEC section 9 and taken here: modal channel (D-7), a UI-owned staleness
threshold shown on the card (D-2), constructor-injected config and client (D-3), the repo's
daemon-thread-plus-Signal shape instead of asyncio-in-Qt (D-4), no retry on uncertainty (C-4),
a typed confirmation naming device, template and effect (D-9), and Ctrl+1..5 through the
launcher's own ``keyPressEvent`` idiom (D-8).
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import math
import os
import re
import stat
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QCloseEvent, QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea,
    QSizePolicy, QStackedWidget, QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from li import sidecar_protocol as protocol
from li import sidecar_ui_client as operator_client
from li.desktop_style import style_window
from li.sidecar_mode import (
    HEADLESS_STATEMENT,
    MARKER_ABSOLUTE_PATH,
    MARKER_SIZE_BOUND,
    MODE_CONTROL_PATH,
    NEXT_BOOT_STATEMENT,
    RECOVERY_COMMAND,
    RESTORABLE_ROLES,
    SAVED_ROLE_ABSOLUTE_PATH,
    SESSION_STATEMENT,
    SUDO_STATEMENT,
    InstallRole,
)

CONFIG_PATH = "/etc/herizon-sidecar/control-center.json"
SSH_TERMINAL_PATH = "/usr/bin/xfce4-terminal"
SSH_CLIENT_PATH = "/usr/bin/ssh"
RDP_CLIENT_PATH = "/usr/bin/xfreerdp3"
SSH_KNOWN_HOSTS_PATH = "/etc/herizon-sidecar/known_hosts"
REMOTE_TRUST_PATH = "/etc/herizon-sidecar/remote-trust.json"
REMOTE_TRUST_SCHEMA = "jeh.herizon.remote-trust/v1"
DEVICE_SLOTS = 5
NOT_REPORTED = "Not reported"

# D-2: nothing reachable defines staleness — the device row carries only last_seen_at and
# updated_at, and the heartbeat interval lives in controller config an operator cannot read.
# The threshold is therefore owned here, named, and surfaced in the card text.
DEFAULT_STALENESS_SECONDS = 120
MAX_STALENESS_SECONDS = 86_400

# G-4/G-5: precise capability gaps, stated instead of a placeholder control.
UNSUPPORTED_REASON = "unsupported by current controller API"
NO_LOGS_REASON = "no log or failure stream is exposed on the management plane"
NO_DISCOVERY_REASON = "the closed management protocol exposes no listing operation"
NO_PUSH_REASON = "the management plane answers one request per reply and pushes no events"

# Ledger phrasings that mean "this configured slot has no device row" (sidecar_store.device()).
MISSING_MARKERS = ("unknown sidecar device",)
MISSING_CODES = ("unregistered_device", "invalid_value")

STATE_UNCONFIGURED = "Unconfigured"
STATE_PENDING = "Not checked yet"
STATE_ONLINE = "Online"
STATE_OFFLINE = "Offline · never seen"
STATE_STALE = "Stale"
STATE_REVOKED = "Revoked"
STATE_MISSING = "Missing"
STATE_UNAUTHENTICATED = "Unauthenticated"
STATE_UNAVAILABLE = "Unavailable · no operator endpoint"
STATE_UNCERTAIN = "Uncertain · reply not received"
STATE_REFUSED = "Refused"
STATE_CONFIG_REFUSED = "Configuration refused"
ALL_STATES = (STATE_UNCONFIGURED, STATE_PENDING, STATE_ONLINE, STATE_OFFLINE, STATE_STALE,
              STATE_REVOKED, STATE_MISSING, STATE_UNAUTHENTICATED, STATE_UNAVAILABLE,
              STATE_UNCERTAIN, STATE_REFUSED, STATE_CONFIG_REFUSED)

# G-2/G-3: device status can carry an agent-reported metrics/runtime snapshot. Display its
# reported values and collection metadata without inferring freshness or service availability.
METRIC_LABELS = (
    ("cpu_percent", "CPU"), ("cpu_cores", "CPU cores"), ("ram_used_bytes", "RAM used"),
    ("ram_total_bytes", "RAM total"), ("storage_used_bytes", "Storage used"),
    ("storage_total_bytes", "Storage total"), ("network_rx_bytes", "Network in"),
    ("network_tx_bytes", "Network out"), ("agent_uptime_seconds", "Agent uptime"),
)
UNREPORTED_LINES = tuple(f"{label}: {NOT_REPORTED}" for _name, label in METRIC_LABELS) + (
    f"Model availability: {NOT_REPORTED}",
    f"Runtime availability: {NOT_REPORTED}",
)
METRIC_NAMES = tuple(name for name, _label in METRIC_LABELS)


def _finite_nonnegative_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return False
    return isinstance(value, int) or math.isfinite(value)


def reported_metric_lines(view: "DeviceView") -> tuple[str, ...]:
    """Render only a complete, attributable worker report carried by this status row."""
    record = view.record
    if (not view.saw_reply or view.device_id is None or not isinstance(record, dict)
            or record.get("device_id") != view.device_id
            or record.get("metrics_source") != "agent_report"):
        return UNREPORTED_LINES
    collected_at = record.get("metrics_collected_at")
    sequence = record.get("metrics_sequence")
    if (not _finite_nonnegative_number(collected_at)
            or isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0):
        return UNREPORTED_LINES
    metrics = record.get("metrics")
    if not isinstance(metrics, dict) or set(metrics) != set(METRIC_NAMES):
        return UNREPORTED_LINES
    lines = []
    for name, label in METRIC_LABELS:
        value = metrics[name]
        if value == "unknown":
            rendered = NOT_REPORTED
        elif not _finite_nonnegative_number(value):
            return UNREPORTED_LINES
        elif name.endswith("_bytes"):
            rendered = _format_bytes(value)
        else:
            rendered = f"{value:g}" if isinstance(value, float) else str(value)
            if name == "cpu_percent":
                rendered += "%"
            elif name in ("cpu_cores",):
                rendered += " cores"
            elif name.endswith("_seconds"):
                rendered += " s"
        if name == "network_rx_bytes":
            label = "Network in (cumulative)"
        elif name == "network_tx_bytes":
            label = "Network out (cumulative)"
        lines.append(f"{label}: {rendered}")
    return tuple(lines) + UNREPORTED_LINES[-2:]


def _format_bytes(value: int | float) -> str:
    amount = Decimal(value)
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB", "ZiB", "YiB")
    unit = units[0]
    with localcontext() as context:
        context.prec = 40
        for unit in units:
            if amount < 1024 or unit == units[-1]:
                break
            amount /= 1024
        if amount.adjusted() > 15:
            shown = f"{amount:.3E}"
        elif amount == amount.to_integral_value():
            shown = format(amount, "f")
        else:
            shown = f"{amount:.1f}"
    return f"{shown} {unit}"


def _format_utc_timestamp(value: Any) -> str:
    if not _finite_nonnegative_number(value):
        return NOT_REPORTED
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError):
        return NOT_REPORTED


def format_device_record(view: "DeviceView") -> str:
    """Show compact device identity and row timestamps without dumping nested telemetry."""
    record = view.record
    if not view.saw_reply or not isinstance(record, dict) or record.get("device_id") != view.device_id:
        return "no record"
    device_class = record.get("device_class")
    if device_class not in ("persistent", "diskless"):
        device_class = NOT_REPORTED
    lines = [f"Device ID: {view.device_id}", f"Class: {device_class}", f"State: {view.state_text}"]
    for key, label in (("enrolled_at", "Enrolled"), ("last_seen_at", "Last seen"),
                       ("created_at", "Created"), ("updated_at", "Updated")):
        lines.append(f"{label}: {_format_utc_timestamp(record.get(key))}")
    return "\n".join(lines)


def format_runtime_report(view: "DeviceView") -> str:
    """Render only a fully validated runtime report attributed to this device snapshot."""
    record = view.record
    if not view.saw_reply or not isinstance(record, dict) or record.get("device_id") != view.device_id:
        return f"Runtime report: {NOT_REPORTED}"
    wrapper = record.get("runtime_inventory")
    if not isinstance(wrapper, dict) or set(wrapper) != {
            "source", "collected_at", "session_id", "sequence", "report"}:
        return f"Runtime report: {NOT_REPORTED}"
    if (wrapper.get("source") != "agent_report"
            or not _finite_nonnegative_number(wrapper.get("collected_at"))
            or not protocol.is_id(wrapper.get("session_id"))
            or isinstance(wrapper.get("sequence"), bool)
            or not isinstance(wrapper.get("sequence"), int) or wrapper["sequence"] < 0):
        return f"Runtime report: {NOT_REPORTED}"
    report = wrapper.get("report")
    try:
        validated = protocol.validate(report)
    except (OverflowError, protocol.ProtocolError, TypeError, ValueError):
        return f"Runtime report: {NOT_REPORTED}"
    if (validated.get("kind") != "runtime_report"
            or validated.get("device_id") != view.device_id
            or validated.get("session_id") != wrapper["session_id"]
            or validated.get("sequence") != wrapper["sequence"]):
        return f"Runtime report: {NOT_REPORTED}"

    def count_line(label: str, count: int, shown: int, truncated: bool) -> str:
        if truncated:
            return f"{label}: {count} reported ({shown} IDs in snapshot; truncated)"
        return f"{label}: {count}"

    def event_line(label: str, items: list[dict], key: str) -> str:
        if not items:
            return f"{label}: None reported"
        shown = [f"{item[key]} · {_format_utc_timestamp(item['reported_at'])}" for item in items[:2]]
        suffix = f"; {len(items) - 2} more" if len(items) > 2 else ""
        return f"{label}: " + " | ".join(shown) + suffix

    return "\n".join((
        "Runtime report · reported",
        f"Uptime: {validated['runtime_uptime_seconds']:g} s",
        count_line("Templates", validated["workload_template_count"],
                   len(validated["workload_template_ids"]), validated["workload_templates_truncated"]),
        count_line("Current jobs", validated["current_job_count"],
                   len(validated["current_job_ids"]), validated["current_jobs_truncated"]),
        event_line("Recent events", validated["recent_events"], "kind"),
        event_line("Recent refusals", validated["recent_refusals"], "code"),
        "Model catalog: Not configured",
        "Privileged helper: Not configured",
    ))


GATE_ENDPOINT = "no operator endpoint is configured"
GATE_AUTH = "operator is not authenticated on the management plane"
GATE_SNAPSHOT = "no fresh authenticated state snapshot for this slot"
GATE_DEVICE = "no registered online device is selected"
GATE_STALE = "selected device state is stale, missing or never seen"
GATE_TEMPLATE = "workload template is not in the configured allowlist"
GATE_CONFIRM = "confirmation naming device, template and effect was not given"
DISPATCH_ALLOWED = "all dispatch preconditions are met"

_REMOTE_RUNNER_DEFAULT = object()
_REMOTE_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_REMOTE_USERNAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}\Z")
_FINGERPRINT_SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")
_REMOTE_FIXED_OPTIONS = (
    "StrictHostKeyChecking=yes",
    f"UserKnownHostsFile={SSH_KNOWN_HOSTS_PATH}",
    "GlobalKnownHostsFile=/dev/null",
    "UpdateHostKeys=no",
    "CheckHostIP=no",
    "KnownHostsCommand=none",
    "VerifyHostKeyDNS=no",
    "CanonicalizeHostname=no",
    "ProxyCommand=none",
    "ProxyJump=none",
    "RemoteCommand=none",
    "PermitLocalCommand=no",
    "ClearAllForwardings=yes",
    "ForwardAgent=no",
    "ForwardX11=no",
)


class ConfigError(ValueError):
    """Configuration refused. The detail names the field, never the credential material."""

    def __init__(self, detail: str):
        super().__init__(f"config_refused: {detail}")
        self.detail = detail


@dataclass(frozen=True)
class WorkloadTemplate:
    template_id: str
    params: dict
    deadline_seconds: float
    effect: str

    @property
    def display(self) -> str:
        return f"{self.template_id} — {self.effect}" if self.effect else self.template_id


@dataclass(frozen=True)
class SshAccess:
    """One typed SSH destination bound to a configured sidecar UUID."""

    device_id: str
    host: str
    port: int
    username: str


@dataclass(frozen=True)
class RemoteDesktopAccess:
    """One typed RDP destination bound to a configured sidecar UUID."""

    device_id: str
    host: str
    port: int
    username: str


@dataclass(frozen=True)
class ControlCenterConfig:
    operator_id: str
    endpoint: operator_client.OperatorEndpoint | None
    device_ids: tuple[str | None, ...]
    templates: tuple[WorkloadTemplate, ...]
    staleness_seconds: float
    ssh: tuple[SshAccess, ...]
    remote_desktop: tuple[RemoteDesktopAccess, ...]

    @property
    def configured_devices(self) -> tuple[str, ...]:
        return tuple(item for item in self.device_ids if item is not None)

    @property
    def template_ids(self) -> tuple[str, ...]:
        return tuple(item.template_id for item in self.templates)

    def slot_device(self, slot: int) -> str | None:
        if 0 <= slot < DEVICE_SLOTS:
            return self.device_ids[slot]
        return None

    def template(self, template_id: str) -> WorkloadTemplate | None:
        for item in self.templates:
            if item.template_id == template_id:
                return item
        return None

    def ssh_for(self, device_id: str | None) -> SshAccess | None:
        return next((item for item in self.ssh if item.device_id == device_id), None)

    def remote_desktop_for(self, device_id: str | None) -> RemoteDesktopAccess | None:
        return next((item for item in self.remote_desktop if item.device_id == device_id), None)

    @classmethod
    def parse(cls, raw: Any) -> "ControlCenterConfig":
        """Spec-only parsing; no control-center schema exists anywhere in the repo (D-3)."""
        if not isinstance(raw, dict):
            raise ConfigError("configuration must be a JSON object")
        operator_id = _text(raw.get("operator_id"))
        if not operator_id:
            raise ConfigError("operator_id is required")
        endpoint = _parse_endpoint(raw.get("endpoint"), operator_id)
        device_ids = _parse_slots(raw.get("devices"))
        templates = _parse_templates(raw.get("workload_templates"))
        staleness = raw.get("staleness_seconds", DEFAULT_STALENESS_SECONDS)
        if isinstance(staleness, bool) or not isinstance(staleness, (int, float)) \
                or not 0 < float(staleness) <= MAX_STALENESS_SECONDS:
            raise ConfigError("staleness_seconds must be a positive number of seconds")
        return cls(operator_id=operator_id, endpoint=endpoint, device_ids=device_ids,
                   templates=templates, staleness_seconds=float(staleness),
                   ssh=_parse_remote_destinations(raw.get("ssh"), "ssh", device_ids, SshAccess),
                   remote_desktop=_parse_remote_destinations(
                       raw.get("remote_desktop"), "remote_desktop", device_ids, RemoteDesktopAccess))


@dataclass
class DeviceView:
    """Everything one card is allowed to claim, plus the evidence behind it."""

    slot: int = 0
    device_id: str | None = None
    state: str = STATE_PENDING
    detail: str = ""
    code: str = ""
    record: dict | None = None
    saw_reply: bool = False
    refreshed_at: float | None = None
    stale_after: float = DEFAULT_STALENESS_SECONDS

    @property
    def state_text(self) -> str:
        if self.state == STATE_STALE:
            return f"{STATE_STALE} · last seen older than {self.stale_after:g} seconds"
        if self.state == STATE_REFUSED:
            return f"{STATE_REFUSED} · {format_refusal(self.code, self.detail)}"
        if self.state == STATE_MISSING:
            refusal = format_refusal(self.code, self.detail)
            if "unknown sidecar device" not in refusal.lower():
                refusal = f"{refusal} · Unknown sidecar device"
            return f"{STATE_MISSING} · {refusal}"
        if self.state in (STATE_UNAUTHENTICATED, STATE_UNCERTAIN, STATE_CONFIG_REFUSED, STATE_MISSING):
            return f"{self.state} · {self.detail}" if self.detail else self.state
        return self.state

    @property
    def online(self) -> bool:
        return self.state == STATE_ONLINE

    @property
    def authenticated(self) -> bool:
        return self.state not in (STATE_UNAUTHENTICATED, STATE_CONFIG_REFUSED, STATE_UNAVAILABLE)


@dataclass
class JobView:
    job_id: str = ""
    state: str = STATE_PENDING
    detail: str = ""
    uncertain: bool = False


class _ReplySignals(QObject):
    done = Signal(int, str, object, object)


def _text(value) -> str:
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _parse_endpoint(raw, operator_id: str) -> operator_client.OperatorEndpoint | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("endpoint must be an object")
    port = raw.get("management_port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65_535:
        raise ConfigError("endpoint management_port must be a bound TCP port")
    host = _text(raw.get("host"))
    if not host:
        raise ConfigError("endpoint host is required")
    material: dict[str, Path] = {}
    for name in ("ca_bundle", "certificate", "key"):
        value = _text(raw.get(name))
        if not value:
            raise ConfigError(f"endpoint {name} is required")
        material[name] = Path(value)
    return operator_client.OperatorEndpoint(host=host, management_port=port,
                                            server_hostname=_text(raw.get("server_hostname")) or host,
                                            operator_id=operator_id, **material)


def _parse_slots(raw) -> tuple[str | None, ...]:
    items = [] if raw is None else raw
    if not isinstance(items, list):
        raise ConfigError("devices must be a list")
    if len(items) > DEVICE_SLOTS:
        raise ConfigError(f"devices holds more than the {DEVICE_SLOTS} configured slots")
    slots: list[str | None] = []
    for item in items:
        if not protocol.is_id(item):
            raise ConfigError("every configured device slot must hold a stable UUID")
        if item in slots:
            raise ConfigError("configured device slots must be distinct")
        slots.append(item)
    return tuple(slots + [None] * (DEVICE_SLOTS - len(slots)))


def _parse_templates(raw) -> tuple[WorkloadTemplate, ...]:
    items = [] if raw is None else raw
    if not isinstance(items, list):
        raise ConfigError("workload_templates must be a list")
    if len(items) > protocol.MAX_LIST_ITEMS:
        raise ConfigError("workload_templates exceeds the bounded list size")
    templates: list[WorkloadTemplate] = []
    for item in items:
        if not isinstance(item, dict):
            raise ConfigError("each workload template must be an object")
        template_id = _text(item.get("template_id"))
        if not template_id or not protocol._VALIDATORS["key"](template_id):
            raise ConfigError("workload template_id is malformed")
        if template_id in [entry.template_id for entry in templates]:
            raise ConfigError("workload template ids must be distinct")
        params = item.get("params", {})
        try:
            protocol.validate_params(params)
        except protocol.ProtocolError as error:
            raise ConfigError(f"workload template params are refused ({error.code})") from error
        deadline = item.get("deadline_seconds")
        if isinstance(deadline, bool) or not isinstance(deadline, (int, float)) \
                or not 0 < float(deadline) <= MAX_STALENESS_SECONDS:
            raise ConfigError("workload template deadline_seconds must be within (0, 86400]")
        effect = _text(item.get("effect")) or "workload dispatched to the selected device"
        templates.append(WorkloadTemplate(template_id=template_id, params=dict(params),
                                          deadline_seconds=float(deadline), effect=effect))
    return tuple(templates)


def _remote_host(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 253 or not value.isascii():
        raise ConfigError(f"{field} host must be a plain DNS name or IPv4 address")
    host = value.lower()
    labels = host.split(".")
    if any(not _REMOTE_HOST_LABEL.fullmatch(label) for label in labels):
        raise ConfigError(f"{field} host must be a plain DNS name or IPv4 address")
    return host


def _remote_port(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65_535:
        raise ConfigError(f"{field} port must be a bound TCP port")
    return value


def _remote_username(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _REMOTE_USERNAME.fullmatch(value):
        raise ConfigError(f"{field} username is malformed")
    return value


def _parse_remote_destinations(raw, field: str, device_ids: tuple[str | None, ...], record_type):
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > DEVICE_SLOTS:
        raise ConfigError(f"{field} must be a bounded list of typed per-device destinations")
    destinations = []
    seen = set()
    required = {"device_id", "host", "port", "username"}
    for item in raw:
        if not isinstance(item, dict) or set(item) != required:
            raise ConfigError(f"{field} destination fields are invalid")
        device_id = item.get("device_id")
        if not protocol.is_id(device_id) or device_id not in device_ids:
            raise ConfigError(f"{field} device_id must identify a configured slot")
        if device_id in seen:
            raise ConfigError(f"{field} may contain only one destination per device_id")
        seen.add(device_id)
        destinations.append(record_type(
            device_id=device_id,
            host=_remote_host(item.get("host"), field),
            port=_remote_port(item.get("port"), field),
            username=_remote_username(item.get("username"), field)))
    return tuple(destinations)


class RemoteUnavailable(RuntimeError):
    """A fixed remote launch cannot proceed with the current client or trust evidence."""


class _LocalFilesystem:
    name = os.name
    O_RDONLY = os.O_RDONLY
    O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
    O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
    O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)

    @staticmethod
    def open(path, flags, dir_fd=None):
        if dir_fd is None:
            return os.open(path, flags)
        return os.open(path, flags, dir_fd=dir_fd)

    @staticmethod
    def fstat(fd):
        return os.fstat(fd)

    @staticmethod
    def read(fd, size):
        return os.read(fd, size)

    @staticmethod
    def close(fd):
        os.close(fd)


def _trusted_stat(result, *, directory: bool, read_only: bool = False,
                  executable: bool = False) -> bool:
    mode = getattr(result, "st_mode", 0)
    if getattr(result, "st_uid", -1) != 0 or mode & 0o022:
        return False
    if directory:
        return stat.S_ISDIR(mode)
    if not stat.S_ISREG(mode):
        return False
    if read_only and mode & 0o222:
        return False
    if executable and not mode & 0o111:
        return False
    return True


def _open_root_owned(path: str, *, filesystem=None, read_only: bool = False,
                     executable: bool = False):
    """Open a fixed absolute Linux path through root-owned, no-follow directory fds."""
    fs = filesystem or _LocalFilesystem()
    if (getattr(fs, "name", None) != "posix" or not getattr(fs, "O_DIRECTORY", 0)
            or not getattr(fs, "O_NOFOLLOW", 0)):
        return None
    parts = PurePosixPath(os.fspath(path)).parts
    if len(parts) < 2 or parts[0] != "/" or any(part in ("", ".", "..") for part in parts[1:]):
        return None
    directory_flags = fs.O_RDONLY | fs.O_DIRECTORY | fs.O_NOFOLLOW | getattr(fs, "O_CLOEXEC", 0)
    file_flags = fs.O_RDONLY | fs.O_NOFOLLOW | getattr(fs, "O_CLOEXEC", 0)
    directory_fds = []
    file_fd = None
    keep_file_fd = False
    try:
        current_fd = fs.open("/", directory_flags)
        directory_fds.append(current_fd)
        if not _trusted_stat(fs.fstat(current_fd), directory=True):
            return None
        for component in parts[1:-1]:
            current_fd = fs.open(component, directory_flags, dir_fd=current_fd)
            directory_fds.append(current_fd)
            if not _trusted_stat(fs.fstat(current_fd), directory=True):
                return None
        file_fd = fs.open(parts[-1], file_flags, dir_fd=current_fd)
        if not _trusted_stat(fs.fstat(file_fd), directory=False, read_only=read_only,
                             executable=executable):
            return None
        keep_file_fd = True
        return file_fd
    except (OSError, TypeError, ValueError, AttributeError):
        return None
    finally:
        for fd in reversed(directory_fds):
            try:
                fs.close(fd)
            except OSError:
                pass
        if file_fd is not None and not keep_file_fd:
            try:
                fs.close(file_fd)
            except OSError:
                pass


def _read_root_owned_file(path: str, *, filesystem=None, max_bytes: int = 65_536) -> bytes | None:
    """Read a bounded immutable trust file through a no-follow descriptor."""
    fs = filesystem or _LocalFilesystem()
    fd = _open_root_owned(path, filesystem=fs, read_only=True)
    if fd is None:
        return None
    data = bytearray()
    try:
        while len(data) <= max_bytes:
            chunk = fs.read(fd, min(4096, max_bytes + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) > max_bytes:
            return None
        return bytes(data)
    except (OSError, TypeError, ValueError, AttributeError):
        return None
    finally:
        try:
            fs.close(fd)
        except OSError:
            pass


def _fixed_client_available(path: str) -> bool:
    fd = _open_root_owned(path, executable=True)
    if fd is None:
        return False
    try:
        return True
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _known_hosts_has_exact_entry(data: bytes, host: str, port: int) -> bool:
    if not isinstance(data, bytes) or len(data) > 65_536:
        return False
    expected_host = host if port == 22 else f"[{host}]:{port}"
    try:
        lines = data.decode("ascii").splitlines()
    except UnicodeError:
        return False
    found = False
    for line in lines:
        columns = line.split()
        if not columns:
            continue
        marker = ""
        host_index = 0
        if columns[0].startswith("@"):
            marker = columns[0]
            host_index = 1
        if len(columns) <= host_index or columns[host_index] != expected_host:
            continue
        if marker == "@revoked":
            return False
        if marker or len(columns) < host_index + 3:
            continue
        key_type, encoded_key = columns[host_index + 1:host_index + 3]
        if not (key_type.startswith(("ssh-", "ecdsa-", "sk-")) and encoded_key):
            continue
        try:
            if base64.b64decode(encoded_key, validate=True):
                found = True
        except (ValueError, binascii.Error):
            continue
    return found


def _remote_ssh_argv(device_id: str, host: str, port: int, username: str) -> tuple[str, ...]:
    prefix = (SSH_TERMINAL_PATH, "--disable-server", "--window", "--title",
              f"Herizon SSH - {device_id}", "--execute", SSH_CLIENT_PATH, "-F", "/dev/null")
    options = tuple(token for option in _REMOTE_FIXED_OPTIONS for token in ("-o", option))
    return prefix + options + ("-tt", "-p", str(port), "-l", username, host)


# The "This computer" Sidecar setting is a real control, not a caption. It hands
# one fixed argv to the process boundary below: the absolute terminal client this
# package already depends on, its ``--execute`` verb, and the fixed installed
# broker with exactly one of its two state-change words. The bare ``sudo`` token
# is resolved from the scrubbed ``PATH=/usr/bin:/bin`` the boundary sets, so it is
# the documented recovery invocation rather than a second search path. Nothing
# here is built from operator input, configuration text or an environment value;
# ``status`` and ``help`` are never launched, and the printable recovery line
# stays a separate display identity so help survives a text-only boot.
SIDECAR_MODE_TERMINAL_PATH = SSH_TERMINAL_PATH
SIDECAR_MODE_SUDO_TOKEN = "sudo"
SIDECAR_MODE_ACTIONS = ("enable", "disable")
SIDECAR_MODE_VECTORS = tuple(
    (SIDECAR_MODE_TERMINAL_PATH, "--execute", SIDECAR_MODE_SUDO_TOKEN, MODE_CONTROL_PATH, action)
    for action in SIDECAR_MODE_ACTIONS)


def sidecar_mode_argv(action: str) -> tuple[str, ...]:
    """The one fixed vector for a broker action; any other verb is refused."""
    for vector in SIDECAR_MODE_VECTORS:
        if vector[-1] == action:
            return vector
    raise RemoteUnavailable("only enable or disable may be launched for Sidecar mode")


def _valid_sidecar_mode_vector(argv) -> bool:
    return argv in SIDECAR_MODE_VECTORS


def _valid_remote_launch_vector(argv) -> bool:
    if not isinstance(argv, (tuple, list)) or not argv or len(argv) > 64:
        return False
    if any(not isinstance(value, str) or not value or any(ord(char) < 32 or ord(char) == 127
                                                         for char in value) for value in argv):
        return False
    vector = tuple(argv)
    if _valid_sidecar_mode_vector(vector):
        return True
    ssh_prefix_length = 9 + 2 * len(_REMOTE_FIXED_OPTIONS)
    if len(vector) == ssh_prefix_length + 6 and vector[:9] == (
            SSH_TERMINAL_PATH, "--disable-server", "--window", "--title", vector[4],
            "--execute", SSH_CLIENT_PATH, "-F", "/dev/null"):
        if not vector[4].startswith("Herizon SSH - "):
            return False
        device_id = vector[4].removeprefix("Herizon SSH - ")
        if not protocol.is_id(device_id) or vector[9:ssh_prefix_length] != tuple(
                token for option in _REMOTE_FIXED_OPTIONS for token in ("-o", option)):
            return False
        tail = vector[ssh_prefix_length:]
        if tail[0] != "-tt" or tail[1] != "-p" or tail[3] != "-l":
            return False
        try:
            port = int(tail[2])
            return (str(port) == tail[2] and _remote_port(port, "ssh") == port
                    and _remote_username(tail[4], "ssh") == tail[4]
                    and _remote_host(tail[5], "ssh") == tail[5])
        except (ConfigError, ValueError):
            return False
    if len(vector) == 4 and vector[0] == RDP_CLIENT_PATH and vector[1].startswith("/v:") \
            and vector[2].startswith("/u:") and vector[3].startswith("/cert:deny,fingerprint:sha256:"):
        destination = vector[1][3:]
        if destination.count(":") != 1:
            return False
        host, port_text = destination.rsplit(":", 1)
        try:
            port = int(port_text)
            fingerprint = vector[3].split("sha256:", 1)[1]
            return (str(port) == port_text and _remote_port(port, "remote_desktop") == port
                    and _remote_host(host, "remote_desktop") == host
                    and _remote_username(vector[2][3:], "remote_desktop") == vector[2][3:]
                    and bool(_FINGERPRINT_SHA256.fullmatch(fingerprint)))
        except (ConfigError, ValueError, IndexError):
            return False
    return False


def _scrub_process_environment(environ=None) -> dict[str, str]:
    source = os.environ if environ is None else environ
    allowed = {"HOME", "USER", "LOGNAME", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
               "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "LANG", "LC_ALL", "LC_MESSAGES",
               "TERM", "COLORTERM"}
    result = {"PATH": "/usr/bin:/bin"}
    for key in allowed:
        value = source.get(key)
        if isinstance(value, str) and "\x00" not in value:
            result[key] = value
    return result


def launch_trusted_remote(argv, *, launcher=None, environ=None):
    """The sole process boundary: one exact fixed argv, no shell, and a scrubbed environment."""
    if not _valid_remote_launch_vector(argv):
        raise RemoteUnavailable("fixed remote launch validation refused the request")
    vector = list(argv)
    environment = _scrub_process_environment(environ)
    if launcher is not None:
        return launcher(vector, shell=False, env=environment)
    return subprocess.Popen(vector, shell=False, env=environment)


def launch_fixed_mode_control(action: str, *, launcher=None, environ=None) -> tuple[str, ...]:
    """Open the authentication terminal for exactly one broker action.

    The window this opens is where normal local sudo authentication happens; the
    caller never waits on it, never stops the current graphical session, and never
    supplies a verb, a path or an argument beyond ``enable`` and ``disable``. The
    vector goes through the same single validated boundary as the remote clients.
    """
    argv = sidecar_mode_argv(action)
    launch_trusted_remote(argv, launcher=launcher, environ=environ)
    return argv


class TrustedRemoteSessionRunner:
    """Build and launch fixed SSH/RDP vectors after rechecking clients and root-owned trust."""

    def __init__(self, *, file_reader=None, client_checker=None, launcher=None, environ=None):
        self._file_reader = file_reader or _read_root_owned_file
        self._client_checker = client_checker or _fixed_client_available
        self._launcher = launcher
        self._environ = environ

    def _client(self, path: str) -> None:
        try:
            available = self._client_checker(path)
        except Exception as error:
            raise RemoteUnavailable("fixed remote client could not be verified") from error
        if available is not True:
            raise RemoteUnavailable("required fixed remote client is unavailable or untrusted")

    def _read_file(self, path: str) -> bytes:
        try:
            content = self._file_reader(path)
        except Exception as error:
            raise RemoteUnavailable("fixed remote trust file could not be read safely") from error
        if not isinstance(content, bytes):
            raise RemoteUnavailable("required fixed remote trust file is missing or untrusted")
        return content

    def build_argv(self, kind: str, access, selected_device_id: str | None) -> tuple[str, ...]:
        if not protocol.is_id(selected_device_id) or access is None \
                or access.device_id != selected_device_id:
            raise RemoteUnavailable("no destination is configured for the selected device")
        if kind == "ssh" and isinstance(access, SshAccess):
            self._client(SSH_TERMINAL_PATH)
            self._client(SSH_CLIENT_PATH)
            known_hosts = self._read_file(SSH_KNOWN_HOSTS_PATH)
            if not _known_hosts_has_exact_entry(known_hosts, access.host, access.port):
                raise RemoteUnavailable("no exact host and port key exists in trusted known_hosts")
            return _remote_ssh_argv(access.device_id, access.host, access.port, access.username)
        if kind == "remote_desktop" and isinstance(access, RemoteDesktopAccess):
            self._client(RDP_CLIENT_PATH)
            raw_trust = self._read_file(REMOTE_TRUST_PATH)
            try:
                trust = json.loads(raw_trust.decode("utf-8"))
            except (UnicodeError, ValueError) as error:
                raise RemoteUnavailable("fixed remote trust file is malformed") from error
            if not isinstance(trust, dict) or set(trust) != {"schema", "rdp"} \
                    or trust.get("schema") != REMOTE_TRUST_SCHEMA or not isinstance(trust.get("rdp"), list):
                raise RemoteUnavailable("fixed remote trust file is malformed")
            matches = []
            required = {"device_id", "host", "port", "fingerprint_sha256"}
            for item in trust["rdp"]:
                if not isinstance(item, dict) or set(item) != required:
                    continue
                if (item.get("device_id") == access.device_id and item.get("host") == access.host
                        and item.get("port") == access.port):
                    matches.append(item.get("fingerprint_sha256"))
            if len(matches) != 1 or not isinstance(matches[0], str) \
                    or not _FINGERPRINT_SHA256.fullmatch(matches[0]):
                raise RemoteUnavailable("no exact device, host and port fingerprint exists in remote trust")
            fingerprint = matches[0].lower()
            return (RDP_CLIENT_PATH, f"/v:{access.host}:{access.port}", f"/u:{access.username}",
                    f"/cert:deny,fingerprint:sha256:{fingerprint}")
        raise RemoteUnavailable("unknown remote session type")

    def launch(self, kind: str, access, selected_device_id: str | None) -> tuple[str, ...]:
        # Re-read trust and client identity immediately before the one launch attempt.
        argv = self.build_argv(kind, access, selected_device_id)
        launch_trusted_remote(argv, launcher=self._launcher, environ=self._environ)
        return argv


def load_config(path: Path | str = CONFIG_PATH) -> ControlCenterConfig | None:
    """Read the operator document when it exists; an absent file is a stated gap, not a guess."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as error:
        raise ConfigError("Cannot read the fleet configuration. Check permissions and UTF-8 encoding.") from error
    if len(text.encode("utf-8")) > 65_536:
        raise ConfigError("configuration exceeds the size bound")
    try:
        raw = json.loads(text)
    except ValueError as error:
        raise ConfigError("configuration is not valid JSON") from error
    return ControlCenterConfig.parse(raw)


def format_refusal(code: str, detail: str) -> str:
    """Verbatim code and detail, bounded by the controller's own 512-character limit."""
    body = (detail or "")[:512]
    if code and code != "none":
        return f"{code} · {body}" if body else code
    return body or "refused without a code"


def format_record(record: dict | None, has_record: bool) -> str:
    """A refusal carries record_json "{}" — that renders as no record, never a fabricated one."""
    if not has_record or not isinstance(record, dict) or not record:
        return "no record"
    lines = []
    for key in sorted(record):
        value = record[key]
        if value is None:
            lines.append(f"{key}={NOT_REPORTED}")
        elif isinstance(value, bool):
            lines.append(f"{key}={'true' if value else 'false'}")
        elif isinstance(value, float):
            lines.append(f"{key}={value:g}")
        else:
            lines.append(f"{key}={value}")
    return "\n".join(lines)


def is_missing_refusal(code: str, detail: str) -> bool:
    """The ledger raises KeyError('Unknown sidecar device'), which the plane coerces to invalid_value."""
    text = (detail or "").lower()
    return code == "unregistered_device" or (code in MISSING_CODES
                                            and any(marker in text for marker in MISSING_MARKERS))


def classify_device(record: dict | None, *, now: float, staleness_seconds: float) -> str:
    """Missing / never-seen / stale / revoked / online, from the reachable device row only."""
    if not isinstance(record, dict):
        return STATE_UNCERTAIN
    status = str(record.get("status") or "")
    if status == "revoked":
        return STATE_REVOKED
    last_seen = record.get("last_seen_at")
    if status == "registered" or not isinstance(last_seen, (int, float)) \
            or isinstance(last_seen, bool):
        return STATE_OFFLINE
    if max(0.0, float(now) - float(last_seen)) > staleness_seconds:
        return STATE_STALE
    return STATE_ONLINE


def dispatch_blockers(*, has_endpoint: bool, authenticated: bool, snapshot_fresh: bool,
                      device_online: bool, degraded_state: bool = False,
                      template_allowed: bool) -> tuple[str, ...]:
    """The UI-side gate. The ledger checks none of this, so it must fail before encoding."""
    reasons: list[str] = []
    if not has_endpoint:
        reasons.append(GATE_ENDPOINT)
    if not authenticated:
        reasons.append(GATE_AUTH)
    elif not snapshot_fresh:
        reasons.append(GATE_SNAPSHOT)
    if not device_online:
        reasons.append(GATE_STALE if degraded_state else GATE_DEVICE)
    if not template_allowed:
        reasons.append(GATE_TEMPLATE)
    return tuple(reasons)


class DeviceCard(QFrame):
    """One configured slot. A free slot says Unconfigured and refuses every gesture."""

    activated = Signal(int)

    def __init__(self, slot: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.slot = slot
        self.device_id: str | None = None
        self.view = DeviceView(slot=slot)
        self.setObjectName("sidecarDeviceCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)
        self.title_label = _label(f"Slot {slot + 1}", "title")
        self.identity_label = _label(STATE_UNCONFIGURED, "subtitle")
        self.state_label = _label(STATE_UNCONFIGURED, "state")
        self.metrics_label = _label("\n".join(UNREPORTED_LINES), "heads")
        for widget in (self.title_label, self.identity_label, self.state_label, self.metrics_label):
            widget.setMinimumWidth(0)
            widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            layout.addWidget(widget)
        self.apply(self.view)

    def apply(self, view: DeviceView) -> None:
        self.view = view
        self.device_id = view.device_id
        configured = view.device_id is not None
        self.identity_label.setText(view.device_id or STATE_UNCONFIGURED)
        self.state_label.setText(view.state_text)
        self.metrics_label.setText("\n".join(reported_metric_lines(view)))
        self.setEnabled(configured)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if configured else Qt.FocusPolicy.NoFocus)
        self.setAccessibleName(f"Sidecar device slot {self.slot + 1}: "
                               f"{view.device_id or STATE_UNCONFIGURED} · {view.state_text}")

    def metrics_text(self) -> str:
        return self.metrics_label.text()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.device_id is not None \
                and self.rect().contains(event.position().toPoint()):
            self.activated.emit(self.slot)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) \
                and self.device_id is not None:
            self.activated.emit(self.slot)
            event.accept()
            return
        super().keyPressEvent(event)


class MetricsPanel(QWidget):
    """Show reported status metrics; unknown values and service availability stay Not reported."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(_label("Device metrics", "title"))
        self.lines_label = _label("\n".join(UNREPORTED_LINES), "heads")
        layout.addWidget(self.lines_label)

    def metrics_text(self) -> str:
        return self.lines_label.text()

    def apply(self, view: DeviceView | None) -> None:
        lines = reported_metric_lines(view) if view is not None else UNREPORTED_LINES
        self.lines_label.setText("\n".join(lines))


class DispatchConfirmationDialog(QDialog):
    """D-9: the operator types the device, the template and the effect; a mismatch dispatches nothing."""

    def __init__(self, device_id: str, template: WorkloadTemplate, parent: QWidget | None = None):
        super().__init__(parent)
        self.device_id = device_id
        self.template = template
        self.required_text = f"dispatch {template.template_id} to {device_id}"
        self.setWindowTitle("Confirm sidecar dispatch")
        self.setModal(True)
        layout = QVBoxLayout(self)
        self.explanation = _label(
            "This dispatches a configured workload to a sidecar device.\n"
            f"Device {device_id}\nTemplate {template.template_id}\n"
            f"Effect: {template.effect}\n"
            f"Deadline {template.deadline_seconds:g} seconds.\n"
            "Type the confirmation line exactly to enable Dispatch.", "state")
        self.explanation.setAccessibleName("Sidecar dispatch confirmation explanation")
        layout.addWidget(self.explanation)
        self.prompt_label = _label(f"Confirmation line: {self.required_text}")
        layout.addWidget(self.prompt_label)
        self.entry = QLineEdit()
        self.entry.setAccessibleName("Type the dispatch confirmation line")
        layout.addWidget(self.entry)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        self.ok_button.setText("Dispatch workload")
        # The safe default stays Cancel, exactly as in the settings dialog.
        self.ok_button.setAutoDefault(False)
        self.ok_button.setDefault(False)
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.setDefault(True)
        self.entry.textChanged.connect(self._typed)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh_ok()

    def matches(self) -> bool:
        return self.entry.text() == self.required_text

    def _typed(self, _text: str) -> None:
        self._refresh_ok()

    def _refresh_ok(self) -> None:
        self.ok_button.setEnabled(self.matches())


_LOCAL_MODE_READER_DEFAULT = object()

# The "This computer" setting reads the same fixed absolute role state the
# installed mode broker writes, through the root-owned no-follow reader this
# file already uses for trust material. Reading needs no privilege; changing
# does, and the change goes through the one fixed argv in ``sidecar_mode_argv``
# above. The printable invocations below are help text only — they are what an
# operator types at a text console, which is the only surface left once Sidecar
# has booted. They are never the setting itself and never a command the window
# builds: each is this same broker path plus one verb.
ENABLE_INVOCATION = "sudo " + MODE_CONTROL_PATH + " enable"
LOCAL_MODE_ROLES = tuple(role.token for role in InstallRole)
RESTORABLE_ROLE_TOKENS = tuple(role.token for role in RESTORABLE_ROLES)
LOCAL_MODE_TITLE = "This computer"


@dataclass(frozen=True)
class LocalSidecarMode:
    """This computer's persisted mode, as far as it can honestly be read."""

    active_token: str | None = None
    saved_token: str | None = None
    active_readable: bool = False
    saved_readable: bool = False

    @property
    def enabled(self) -> bool:
        return self.active_token == InstallRole.SIDECAR.token

    @property
    def restore_token(self) -> str:
        """What disabling hands back: the saved role, else Desktop."""
        if self.saved_token in RESTORABLE_ROLE_TOKENS:
            return self.saved_token
        return InstallRole.DESKTOP.token

    def state_text(self) -> str:
        if not self.active_readable:
            return ("%s mode: %s (no valid persisted role at the fixed path)"
                    % (LOCAL_MODE_TITLE, NOT_REPORTED))
        if self.enabled:
            return ("%s mode: Sidecar is enabled and will be used at the next boot"
                    % LOCAL_MODE_TITLE)
        shown = self.active_token if self.active_token in LOCAL_MODE_ROLES else "no role"
        return ("%s mode: Sidecar is off; %s is used at the next boot"
                % (LOCAL_MODE_TITLE, shown))


def parse_local_mode_marker(data):
    """Strictly parse one marker payload. Any doubt yields None, never a guess."""
    if not isinstance(data, bytes) or len(data) > MARKER_SIZE_BOUND:
        return None
    try:
        text = data.decode("utf-8")
    except (UnicodeError, AttributeError):
        return None
    role = InstallRole.try_parse(text.strip())
    return None if role is None else role.token


def read_local_sidecar_mode(reader=None) -> LocalSidecarMode:
    """Read the active and saved roles as plain data, with no privileged call."""
    source = reader or _read_root_owned_file
    try:
        active_data = source(MARKER_ABSOLUTE_PATH)
    except Exception:
        active_data = None
    try:
        saved_data = source(SAVED_ROLE_ABSOLUTE_PATH)
    except Exception:
        saved_data = None
    active = parse_local_mode_marker(active_data)
    saved = parse_local_mode_marker(saved_data)
    return LocalSidecarMode(active_token=active, saved_token=saved,
                            active_readable=active is not None,
                            saved_readable=saved is not None)


def sidecar_mode_display_command(action: str) -> str:
    """Printable form of the fixed vector an enable/disable control launches."""
    return " ".join(sidecar_mode_argv(action))


def local_mode_commands(mode: LocalSidecarMode) -> tuple[tuple[str, str], ...]:
    """Console help invocations. Displaying one of these never changes anything."""
    if mode.enabled:
        return (("Return to a graphical boot at the next start", RECOVERY_COMMAND),)
    return (("Turn Sidecar on for the next boot", ENABLE_INVOCATION),
            ("Undo Sidecar (also the recovery line once text-only)", RECOVERY_COMMAND))


def format_local_mode_report(mode: LocalSidecarMode) -> str:
    """Everything the operator must see before and after a mode change."""
    lines = [mode.state_text(),
             "Disabling restores: %s" % mode.restore_token,
             HEADLESS_STATEMENT,
             NEXT_BOOT_STATEMENT + " " + SESSION_STATEMENT,
             SUDO_STATEMENT,
             "The control below runs exactly this: "
             + sidecar_mode_display_command("disable" if mode.enabled else "enable")]
    for _label_text, command in local_mode_commands(mode):
        lines.append(command)
    return "\n".join(lines)


class LocalModeConfirmationDialog(QDialog):
    """Names the headless impact, the next-boot effect and the one fixed argv.

    The safe default is Cancel, exactly as in the dispatch confirmation. Choosing
    OK opens one terminal window running the fixed broker command, where normal
    local sudo authentication happens. This dialog launches nothing by itself,
    cannot stop a session, and offers no other command.
    """

    def __init__(self, mode: LocalSidecarMode, desired: str,
                 parent: QWidget | None = None):
        super().__init__(parent)
        if desired not in ("enable", "disable"):
            raise ValueError("only enable or disable may be confirmed")
        self.mode = mode
        self.desired = desired
        self.command = ENABLE_INVOCATION if desired == "enable" else RECOVERY_COMMAND
        self.argv = sidecar_mode_argv(desired)
        self.setWindowTitle("Confirm %s of Sidecar mode" % desired)
        self.setObjectName("localModeConfirmation")
        self.setModal(True)
        layout = QVBoxLayout(self)
        impact = ("Sidecar will be the persisted role for this computer."
                  if desired == "enable" else
                  "This computer will return to the %s role." % mode.restore_token)
        self.explanation = _label(
            "%s\nEffect: %s\n%s\n%s\n%s\n"
            "Choosing OK opens a terminal window that runs the command below. It does "
            "not stop this graphical session; authenticate in that window with your own "
            "local password."
            % (impact, NEXT_BOOT_STATEMENT, HEADLESS_STATEMENT, SESSION_STATEMENT,
               SUDO_STATEMENT), "state")
        self.explanation.setAccessibleName("Sidecar mode confirmation explanation")
        layout.addWidget(self.explanation)
        self.command_label = _label(self.command, "heads")
        self.command_label.setAccessibleName("Fixed Sidecar mode command to run")
        self.command_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.command_label)
        self.argv_label = _label(" ".join(self.argv), "heads")
        self.argv_label.setAccessibleName("Fixed Sidecar mode argv opened by this control")
        self.argv_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.argv_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        self.ok_button.setText("%s Sidecar now" % ("Enable" if desired == "enable" else "Disable"))
        self.ok_button.setAccessibleName(
            "Open the authentication window running the fixed Sidecar command")
        self.ok_button.setAutoDefault(False)
        self.ok_button.setDefault(False)
        self.cancel_button.setText("Cancel")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class SidecarControlCenter(QDialog):
    """Fleet view plus one full-screen channel for the selected configured slot."""

    def __init__(self, config: ControlCenterConfig | None = None, client: Any = None,
                 config_path: Path | str = CONFIG_PATH, parent: QWidget | None = None,
                 confirm_handler: Callable[[str, WorkloadTemplate], bool] | None = None,
                 remote_runner: TrustedRemoteSessionRunner | None | object = _REMOTE_RUNNER_DEFAULT,
                 clock: Callable[[], float] = time.time,
                 local_mode_reader: Callable[[str], Any] | None = None,
                 local_mode_confirm_handler: Callable[[str, LocalSidecarMode], bool] | None = None,
                 local_mode_launcher: Callable[..., Any] | None = None,
                 local_mode_environ: dict[str, str] | None = None):
        super().__init__(parent)
        self.setWindowTitle("Herizon Mothership and Sidecar · RC1")
        self.setObjectName("sidecarControlCenter")
        self.resize(980, 720)
        self._clock = clock
        self._confirm_handler = confirm_handler
        if remote_runner is not _REMOTE_RUNNER_DEFAULT and remote_runner is not None \
                and not isinstance(remote_runner, TrustedRemoteSessionRunner):
            raise TypeError("remote_runner must be the trusted remote adapter or None")
        self._remote_runner = (TrustedRemoteSessionRunner() if remote_runner is _REMOTE_RUNNER_DEFAULT
                               else remote_runner)
        self._client = client
        self.config_error = ""
        if config is None:
            loaded = None
            try:
                loaded = load_config(config_path)
            except ConfigError as error:
                # The refused field is shown; credential material never is (D-3).
                self.config_error = error.detail
            if loaded is None and not self.config_error:
                self.config_error = "configuration is unavailable at the documented path"
            config = loaded
        self.config = config
        self.staleness_seconds = (config.staleness_seconds if config is not None
                                  else DEFAULT_STALENESS_SECONDS)
        self._views = [DeviceView(slot=slot, stale_after=self.staleness_seconds)
                       for slot in range(DEVICE_SLOTS)]
        self._jobs: dict[str, JobView] = {}
        self._selected_slot: int | None = None
        self._normal_geometry = None
        self._snapshot_at: float | None = None
        self._pending_slots: list[int] = []
        self._closed = False
        self._next_job = 0
        self._applied = 0
        self._signals: dict[int, _ReplySignals] = {}
        self._remote_log: list[tuple[str, ...]] = []
        self._local_mode_reader = local_mode_reader
        self._local_mode_confirm_handler = local_mode_confirm_handler
        self._local_mode_launcher = local_mode_launcher
        self._local_mode_environ = local_mode_environ
        self.local_mode = read_local_sidecar_mode(local_mode_reader)
        self._local_mode_notice = ""
        self._mode_launches: list[tuple[str, tuple[str, ...]]] = []
        self._build_ui()
        self._install_slot_shortcuts()
        self._apply_views()
        self._set_state(("Configuration refused · " + self.config_error) if self.config_error
                        else "Fleet view")

    # ------------------------------------------------------------------ test-visible state
    @property
    def cards(self) -> list[DeviceCard]:
        return self._fleet.cards

    @property
    def views(self) -> list[DeviceView]:
        return self._views

    @property
    def selected_slot(self) -> int | None:
        return self._selected_slot

    @property
    def selected_device_id(self) -> str | None:
        if self.config is None or self._selected_slot is None:
            return None
        return self.config.slot_device(self._selected_slot)

    @property
    def showing_fleet(self) -> bool:
        return self._stack.currentIndex() == 0

    @property
    def gate_reasons(self) -> tuple[str, ...]:
        return self._gate_reasons()

    @property
    def remote_log(self) -> list[tuple[str, ...]]:
        """Every command the UI planned. Tests assert here; nothing is ever spawned."""
        return list(self._remote_log)

    @property
    def mode_launches(self) -> list[tuple[str, tuple[str, ...]]]:
        """Each fixed Sidecar-mode vector this window handed to the process boundary."""
        return list(self._mode_launches)

    @property
    def client(self) -> Any:
        return self._client

    @property
    def busy(self) -> bool:
        """True while a management-plane reply is still outstanding or unpainted."""
        return bool(self._signals)

    # ------------------------------------------------------------------------- construction
    def _install_slot_shortcuts(self) -> None:
        self._slot_shortcuts = []
        for slot in range(DEVICE_SLOTS):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{slot + 1}"), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(lambda slot=slot: self.open_slot(slot))
            self._slot_shortcuts.append(shortcut)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        style_window(self, outer)
        self._panel_scroll = QScrollArea()
        self._panel_scroll.setObjectName("panelScroll")
        self._panel_scroll.setWidgetResizable(True)
        self._panel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(self._panel_scroll)
        sheet = QFrame()
        sheet.setObjectName("sheet")
        self._panel_scroll.setWidget(sheet)
        layout = QVBoxLayout(sheet)
        layout.setSpacing(12)

        layout.addWidget(_label("Mothership and Sidecar · RC1", "title"))
        layout.addWidget(_label("Up to five enrolled devices. Registration alone does not mean a device is online.",
                                "subtitle"))
        self.state_label = _label(STATE_PENDING, "state")
        self.state_label.setAccessibleName("Sidecar control status")
        layout.addWidget(self.state_label)

        controls_row = QHBoxLayout()
        self.refresh_button = QToolButton()
        self.refresh_button.setText("Refresh fleet")
        self.refresh_button.setAccessibleName("Refresh sidecar fleet status")
        self.refresh_button.setToolTip("Ask the management plane for each configured slot exactly once.")
        self.refresh_button.clicked.connect(self.refresh_fleet)
        controls_row.addWidget(self.refresh_button)
        self.return_button = QToolButton()
        self.return_button.setText("Return to fleet")
        self.return_button.setAccessibleName("Return to sidecar fleet")
        self.return_button.setEnabled(False)
        self.return_button.clicked.connect(self.show_fleet)
        controls_row.addWidget(self.return_button)
        self.fullscreen_button = QToolButton()
        self.fullscreen_button.setText("Full screen selected channel")
        self.fullscreen_button.setAccessibleName("Full screen selected sidecar channel")
        self.fullscreen_button.setEnabled(False)
        self.fullscreen_button.clicked.connect(self._show_selected_fullscreen)
        controls_row.addWidget(self.fullscreen_button)
        # "This computer" is a named control in the same row, so the setting is
        # discoverable without adding height above the stacked views (the
        # initial-channel-viewport fit control depends on that budget).
        self.local_mode_button = QToolButton()
        self.local_mode_button.setText(LOCAL_MODE_TITLE)
        self.local_mode_button.setAccessibleName("Open this computer Sidecar mode setting")
        self.local_mode_button.setToolTip(
            "View Sidecar mode for this computer, refresh its status, and enable or disable it.")
        self.local_mode_button.clicked.connect(self.show_local_mode)
        controls_row.addWidget(self.local_mode_button)
        controls_row.addStretch(1)
        layout.addLayout(controls_row)

        self._stack = QStackedWidget()
        self._fleet = FleetGrid()
        self._fleet.activated.connect(self.open_slot)
        self._stack.addWidget(self._fleet)
        self._stack.addWidget(self._build_channel())
        self._local_mode_page = self._build_local_mode_section()
        self._stack.addWidget(self._local_mode_page)
        self._stack.setMinimumHeight(0)
        self._stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        layout.addWidget(self._stack)

        for line in (f"Services and power: {UNSUPPORTED_REASON}",
                     f"Logs and failures: {NO_LOGS_REASON}",
                     f"Discovery and listing: {NO_DISCOVERY_REASON}",
                     f"Live events: {NO_PUSH_REASON}"):
            layout.addWidget(_label(line, "heads"))

    def _build_local_mode_section(self) -> QWidget:
        """The discoverable "This computer" Sidecar setting on the fleet page.

        It renders state from the shared role authority, states the headless
        effect and the next-boot-only change, keeps the current graphical session
        untouched, and carries the real enable/disable controls that hand the one
        fixed argv to the process boundary. The recovery invocation is shown
        because a text-only boot has no graphical session to run this window in;
        showing it is help, never the setting.
        """
        section = QFrame()
        section.setObjectName("thisComputerSection")
        section.setFrameShape(QFrame.Shape.NoFrame)
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        title = _label(LOCAL_MODE_TITLE, "title")
        title.setAccessibleName("This computer sidecar mode setting")
        layout.addWidget(title)
        self.local_mode_label = _label(self.local_mode.state_text(), "state")
        self.local_mode_label.setAccessibleName("This computer Sidecar mode status")
        layout.addWidget(self.local_mode_label)
        self.local_mode_help_label = _label(format_local_mode_report(self.local_mode), "heads")
        self.local_mode_help_label.setAccessibleName("This computer Sidecar mode explanation")
        layout.addWidget(self.local_mode_help_label)
        self.local_mode_recovery_label = _label(
            "Recovery, from a text console after reboot: " + RECOVERY_COMMAND, "heads")
        self.local_mode_recovery_label.setAccessibleName(
            "Fixed Sidecar recovery invocation")
        layout.addWidget(self.local_mode_recovery_label)

        row = QHBoxLayout()
        self.local_mode_enable_button = QPushButton("Enable Sidecar")
        self.local_mode_enable_button.setObjectName("enableSidecarButton")
        self.local_mode_enable_button.setAccessibleName("Enable Sidecar on this computer")
        self.local_mode_enable_button.clicked.connect(lambda: self.request_local_mode("enable"))
        self.local_mode_disable_button = QPushButton("Disable Sidecar")
        self.local_mode_disable_button.setObjectName("disableSidecarButton")
        self.local_mode_disable_button.setAccessibleName("Disable Sidecar on this computer")
        self.local_mode_disable_button.clicked.connect(lambda: self.request_local_mode("disable"))
        self.local_mode_refresh_button = QPushButton("Refresh status")
        self.local_mode_refresh_button.setObjectName("refreshSidecarStatusButton")
        self.local_mode_refresh_button.setAccessibleName(
            "Refresh this computer Sidecar mode status")
        self.local_mode_refresh_button.clicked.connect(self.refresh_local_mode_status)
        row.addWidget(self.local_mode_enable_button)
        row.addWidget(self.local_mode_disable_button)
        row.addWidget(self.local_mode_refresh_button)
        row.addStretch(1)
        layout.addLayout(row)

        self.local_mode_notice_label = _label("", "heads")
        self.local_mode_notice_label.setAccessibleName("Sidecar mode action result")
        layout.addWidget(self.local_mode_notice_label)
        self._apply_local_mode_controls()
        return section

    def _apply_local_mode_controls(self) -> None:
        """State drives the text; both actions stay reachable and are gated on use.

        Neither control is hidden or greyed by a read that may be unavailable: an
        unreadable marker is not proof of a mode, and the recovery path must stay
        visible. A confirmed no-op is refused in ``request_local_mode`` instead.
        """
        self.local_mode_label.setText(self.local_mode.state_text())
        self.local_mode_help_label.setText(format_local_mode_report(self.local_mode))
        self.local_mode_enable_button.setToolTip(
            "Opens a terminal running the fixed enable command. %s" % SUDO_STATEMENT)
        self.local_mode_disable_button.setToolTip(
            "Opens a terminal running the fixed disable command, restoring %s. %s"
            % (self.local_mode.restore_token, SUDO_STATEMENT))
        self.local_mode_refresh_button.setToolTip(
            "Re-read the persisted role at the fixed path; nothing is launched.")

    def refresh_local_mode(self) -> LocalSidecarMode:
        """Re-read the persisted mode through the unprivileged fixed reader."""
        self.local_mode = read_local_sidecar_mode(self._local_mode_reader)
        self._apply_local_mode_controls()
        return self.local_mode

    def refresh_local_mode_status(self) -> LocalSidecarMode:
        """The card's own Refresh status control: re-read, then report what changed."""
        mode = self.refresh_local_mode()
        self._set_state("Sidecar mode status refreshed · %s" % mode.state_text())
        return mode

    @property
    def local_mode_page(self) -> QWidget:
        return self._local_mode_page

    def show_local_mode(self) -> None:
        """Open the "This computer" setting and refresh it from the authority."""
        if self._closed:
            return
        self.refresh_local_mode()
        self._stack.setCurrentWidget(self._local_mode_page)
        self.return_button.setEnabled(True)
        self._set_state("%s · %s" % (LOCAL_MODE_TITLE, HEADLESS_STATEMENT))

    def _confirm_local_mode(self, desired: str, mode: LocalSidecarMode) -> bool:
        if self._local_mode_confirm_handler is not None:
            return bool(self._local_mode_confirm_handler(desired, mode))
        dialog = LocalModeConfirmationDialog(mode, desired, self)
        try:
            return dialog.exec() == QDialog.Accepted
        finally:
            dialog.deleteLater()

    def request_local_mode(self, desired: str) -> tuple[str, ...]:
        """Confirm, then hand the one fixed argv to the process boundary.

        Cancelling launches nothing. A confirmed action opens the terminal window
        that runs it, which is where normal local sudo authentication happens; this
        window writes no marker, stops no session and touches no service, and the
        persisted mode is re-read both before and after so the card reports the
        authority rather than its own intent. Only ``enable`` and ``disable`` exist,
        a proven no-op is refused before authentication, and a failed launch is
        reported once without a retry.
        """
        if desired not in SIDECAR_MODE_ACTIONS:
            self._set_state("Sidecar mode change refused · only enable or disable exists")
            return ()
        mode = self.refresh_local_mode()
        if mode.active_readable and ((desired == "enable" and mode.enabled)
                                     or (desired == "disable" and not mode.enabled)):
            self._set_state("Sidecar is already %s for the next boot; nothing was launched"
                            % ("enabled" if mode.enabled else "disabled"))
            return ()
        if not self._confirm_local_mode(desired, mode):
            self._local_mode_notice = ""
            self.local_mode_notice_label.setText("")
            self._set_state("Sidecar mode change cancelled; nothing was launched")
            return ()
        argv = sidecar_mode_argv(desired)
        try:
            launch_fixed_mode_control(desired, launcher=self._local_mode_launcher,
                                      environ=self._local_mode_environ)
        except RemoteUnavailable as error:
            self._set_state("Sidecar mode change refused · %s" % error)
            return ()
        except OSError:
            self._mode_launches.append((desired, argv))
            self.refresh_local_mode()
            self._local_mode_notice = " ".join(argv)
            self.local_mode_notice_label.setText(
                "The Sidecar window could not be opened; no retry was attempted.\n%s"
                % self._local_mode_notice)
            self._set_state("Sidecar mode launch failed; no retry was attempted")
            return ()
        self._mode_launches.append((desired, argv))
        self.refresh_local_mode()
        self._local_mode_notice = " ".join(argv)
        self.local_mode_notice_label.setText(
            "Authentication window opened for %s. Authenticate there; %s\n%s\nRecovery after "
            "reboot: %s" % (desired, SUDO_STATEMENT, NEXT_BOOT_STATEMENT + " " + SESSION_STATEMENT,
                            RECOVERY_COMMAND))
        self._set_state("Sidecar %s window opened · %s · %s"
                        % (desired, NEXT_BOOT_STATEMENT, SESSION_STATEMENT))
        return argv

    def _build_channel(self) -> QWidget:
        channel = QWidget()
        channel.setObjectName("sidecarChannel")
        layout = QVBoxLayout(channel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.channel_title = _label("No slot selected", "title")
        self.channel_state = _label(STATE_PENDING, "state")
        self.channel_state.setAccessibleName("Selected sidecar channel status")
        layout.addWidget(self.channel_title)
        layout.addWidget(self.channel_state)
        details_row = QHBoxLayout()
        details_column = QVBoxLayout()
        details_column.setContentsMargins(0, 0, 0, 0)
        details_column.setSpacing(2)
        details_column.addWidget(_label("Device details", "title"))
        self.record_label = _label("no record", "heads")
        self.record_label.setAccessibleName("Selected sidecar device record")
        details_column.addWidget(self.record_label)
        details_column.addWidget(_label("Reported runtime", "title"))
        self.runtime_label = _label(f"Runtime report: {NOT_REPORTED}", "heads")
        self.runtime_label.setAccessibleName("Selected sidecar reported runtime summary")
        details_column.addWidget(self.runtime_label)
        details_row.addLayout(details_column, 3)
        self.metrics_panel = MetricsPanel()
        details_row.addWidget(self.metrics_panel, 2)
        details_row.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addLayout(details_row)

        job_row = QHBoxLayout()
        self.job_entry = QLineEdit()
        self.job_entry.setAccessibleName("Sidecar job id")
        self.job_entry.setPlaceholderText("job id (stable UUID)")
        self.job_entry.textChanged.connect(lambda _text: self._on_job_text())
        job_row.addWidget(self.job_entry)
        self.job_check_button = QPushButton("Check job")
        self.job_check_button.setAccessibleName("Check sidecar job status")
        self.job_check_button.setEnabled(False)
        self.job_check_button.clicked.connect(self.check_job)
        job_row.addWidget(self.job_check_button)
        layout.addLayout(job_row)
        self.job_label = _label("No job checked yet", "heads")
        self.job_label.setAccessibleName("Sidecar job status")
        layout.addWidget(self.job_label)

        action_row = QHBoxLayout()
        self.template_combo = QComboBox()
        self.template_combo.setAccessibleName("Configured workload template")
        self.template_combo.currentIndexChanged.connect(lambda _index: self._refresh_gates())
        action_row.addWidget(self.template_combo)
        self.dispatch_button = QPushButton("Dispatch workload")
        self.dispatch_button.setAccessibleName("Dispatch configured workload")
        self.dispatch_button.clicked.connect(self.dispatch_selected)
        action_row.addWidget(self.dispatch_button)
        self.cancel_job_button = QPushButton("Cancel job")
        self.cancel_job_button.setAccessibleName("Cancel sidecar job")
        self.cancel_job_button.clicked.connect(self.cancel_selected)
        action_row.addWidget(self.cancel_job_button)
        layout.addLayout(action_row)
        self.gate_label = _label("", "heads")
        self.gate_label.setAccessibleName("Sidecar action gate reason")
        layout.addWidget(self.gate_label)

        remote_row = QHBoxLayout()
        self.ssh_button = QPushButton("Open SSH session")
        self.ssh_button.setAccessibleName("Open configured SSH session")
        self.ssh_button.setEnabled(False)
        self.ssh_button.clicked.connect(lambda: self.request_remote("ssh"))
        self.rdp_button = QPushButton("Open remote desktop")
        self.rdp_button.setAccessibleName("Open configured remote desktop")
        self.rdp_button.setEnabled(False)
        self.rdp_button.clicked.connect(lambda: self.request_remote("remote_desktop"))
        remote_row.addWidget(self.ssh_button)
        remote_row.addWidget(self.rdp_button)
        remote_row.addStretch(1)
        layout.addLayout(remote_row)
        self.remote_label = _label("Remote access: unavailable", "heads")
        self.remote_label.setAccessibleName("Sidecar remote access availability")
        layout.addWidget(self.remote_label)
        return channel

    # ---------------------------------------------------------------------------- threading
    def _start_job(self, kind: str, operation: Callable[[], Any]) -> int:
        self._next_job += 1
        job_id = self._next_job
        signals = _ReplySignals(self)
        signals.done.connect(self._job_done)
        self._signals[job_id] = signals

        def run():
            try:
                signals.done.emit(job_id, kind, operation(), None)
            except Exception as exc:  # noqa: BLE001 - a plane failure must land as text, never a crash
                try:
                    signals.done.emit(job_id, kind, None, f"{type(exc).__name__}: {str(exc)[:300]}")
                except (RuntimeError, AttributeError):
                    pass

        threading.Thread(target=run, name=f"Herizon-sidecar-{kind}-{job_id}", daemon=True).start()
        return job_id

    def _job_done(self, job_id: int, kind: str, result, error) -> None:
        self._signals.pop(job_id, None)
        if self._closed:
            return
        self._applied += 1
        if error:
            self._set_state(f"Management plane failure · {error}")
            return
        if kind == "fleet" and isinstance(result, list):
            self._apply_fleet(result)
        elif kind == "job" and isinstance(result, list):
            self._apply_job(result[0])
        elif kind == "effect" and isinstance(result, list):
            self._apply_effect(result[0])

    def _ensure_client(self) -> Any:
        if self._client is None and self.config is not None and self.config.endpoint is not None:
            self._client = operator_client.SidecarOperatorClient(self.config.endpoint)
        return self._client

    # ---------------------------------------------------------------------------- fleet view
    def _configured_slots(self) -> list[int]:
        if self.config is None:
            return []
        return [slot for slot in range(DEVICE_SLOTS) if self.config.slot_device(slot) is not None]

    def refresh_fleet(self) -> None:
        if self._closed:
            return
        if self.config is None:
            self._set_state("Configuration refused · " + (self.config_error or "no configuration"))
            self._apply_views(state=STATE_CONFIG_REFUSED, detail=self.config_error)
            return
        if self.config.endpoint is None or self._ensure_client() is None:
            self._apply_views(state=STATE_UNAVAILABLE)
            self._set_state(f"{STATE_UNAVAILABLE} · {GATE_ENDPOINT}")
            return
        slots = self._configured_slots()
        if not slots:
            self._apply_views()
            self._set_state("No configured device slots")
            return
        self._pending_slots = slots
        self._set_state("Refreshing the management plane…")
        requests = [operator_client.AdminRequest("device_status",
                                                 {"device_id": self.config.slot_device(slot)},
                                                 protocol.new_id()) for slot in slots]
        self._start_job("fleet", lambda: self._client.exchange(requests))

    def _apply_fleet(self, replies: list) -> None:
        now = self._clock()
        answered = 0
        for slot, reply in zip(self._pending_slots, replies):
            view = self._views[slot]
            view.device_id = self.config.slot_device(slot) if self.config else None
            view.stale_after = self.staleness_seconds
            view.code, view.detail, view.record = "", "", None
            view.saw_reply = bool(reply.ok)
            view.refreshed_at = now if reply.ok else None
            answered += 1 if reply.ok else 0
            if reply.authentication_failure:
                view.state = STATE_UNAUTHENTICATED
                view.code, view.detail = reply.code, reply.detail
            elif reply.ok:
                view.state = classify_device(reply.record, now=now, staleness_seconds=self.staleness_seconds)
                view.record = reply.record
            elif is_missing_refusal(reply.code, reply.detail):
                view.state = STATE_MISSING
                view.code, view.detail = reply.code, reply.detail
            elif reply.uncertain:
                view.state = STATE_UNCERTAIN
                view.code, view.detail = reply.code, reply.detail
            else:
                view.state = STATE_REFUSED
                view.code, view.detail = reply.code, reply.detail
        self._snapshot_at = now if answered else None
        self._apply_views()
        configured = len(self._configured_slots())
        online = sum(1 for view in self._views if view.online)
        if answered < configured:
            self._set_state(f"{answered} of {configured} configured status requests succeeded; "
                            "see each slot for refusal or uncertainty details; nothing was retried")
        else:
            self._set_state(f"{online} of {configured} configured slots online")
        self._refresh_gates()

    def _apply_views(self, state: str | None = None, detail: str = "") -> None:
        for slot, view in enumerate(self._views):
            view.device_id = self.config.slot_device(slot) if self.config else None
            view.stale_after = self.staleness_seconds
            if view.device_id is None:
                view.state, view.detail, view.code, view.record = STATE_UNCONFIGURED, "", "", None
                view.saw_reply = False
            elif state is not None:
                view.state = state
                view.detail = detail
                view.code, view.record = "", None
                view.saw_reply = False
        self._fleet.apply(self._views)
        self._apply_channel()
        self._refresh_gates()

    def open_slot(self, slot: int) -> None:
        if self._closed:
            return
        device_id = self.config.slot_device(slot) if self.config else None
        if device_id is None:
            return
        self._selected_slot = slot
        self._stack.setCurrentIndex(1)
        self.return_button.setEnabled(True)
        self.fullscreen_button.setEnabled(True)
        self._populate_templates()
        self._apply_channel()
        self._refresh_gates()
        self._set_state(f"Channel open for {device_id}")
        self._show_selected_fullscreen()

    def _show_selected_fullscreen(self) -> None:
        """Show the selected configured channel in Qt full-screen mode."""
        if self._closed or self._selected_slot is None or self.selected_device_id is None:
            return
        if not self.isFullScreen():
            self._normal_geometry = self.geometry()
        self.showFullScreen()

    def show_fleet(self) -> None:
        was_fullscreen = self.isFullScreen()
        self._selected_slot = None
        self._stack.setCurrentIndex(0)
        self.return_button.setEnabled(False)
        self.fullscreen_button.setEnabled(False)
        if was_fullscreen:
            self.showNormal()
            if self._normal_geometry is not None:
                self.setGeometry(self._normal_geometry)
        self._apply_views()
        self._set_state("Fleet overview · see each slot for current status")
        self._refresh_gates()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """D-8: Ctrl+1..5 opens that configured slot; Ctrl+6 and a free slot do nothing."""
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            for slot in range(DEVICE_SLOTS):
                if event.key() == int(getattr(Qt.Key, f"Key_{slot + 1}")):
                    self.open_slot(slot)
                    event.accept()
                    return
        if event.key() == Qt.Key.Key_Escape and not self.showing_fleet:
            self.show_fleet()
            event.accept()
            return
        super().keyPressEvent(event)

    # -------------------------------------------------------------------------- channel view
    def _apply_channel(self) -> None:
        view = self._views[self._selected_slot] if self._selected_slot is not None else None
        if view is None or view.device_id is None:
            self.channel_title.setText("No slot selected")
            self.channel_state.setText(STATE_PENDING)
            self.record_label.setText("no record")
            self.runtime_label.setText(f"Runtime report: {NOT_REPORTED}")
            self.metrics_panel.apply(None)
            return
        self.channel_title.setText(f"Slot {view.slot + 1} · {view.device_id}")
        self.channel_state.setText(view.state_text)
        self.metrics_panel.apply(view)
        if view.record is not None:
            self.record_label.setText(format_device_record(view))
            self.runtime_label.setText(format_runtime_report(view))
        elif view.code or view.detail:
            self.record_label.setText(format_refusal(view.code, view.detail))
            self.runtime_label.setText(f"Runtime report: {NOT_REPORTED}")
        else:
            self.record_label.setText("no record")
            self.runtime_label.setText(f"Runtime report: {NOT_REPORTED}")

    def _populate_templates(self) -> None:
        templates = list(self.config.templates) if self.config else []
        if self.template_combo.count() == len(templates):
            return
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        for template in templates:
            self.template_combo.addItem(template.display, template.template_id)
        self.template_combo.blockSignals(False)

    def selected_template(self) -> WorkloadTemplate | None:
        if self.config is None or self.template_combo.count() == 0:
            return None
        template_id = self.template_combo.currentData()
        return self.config.template(template_id) if isinstance(template_id, str) else None

    def _snapshot_fresh(self, view: DeviceView | None) -> bool:
        if self._snapshot_at is None or view is None or not view.saw_reply:
            return False
        return (self._clock() - self._snapshot_at) <= self.staleness_seconds

    def _gate_reasons(self) -> tuple[str, ...]:
        view = self._views[self._selected_slot] if self._selected_slot is not None else None
        return dispatch_blockers(
            has_endpoint=self.config is not None and self.config.endpoint is not None,
            authenticated=bool(view.authenticated) if view is not None else False,
            snapshot_fresh=self._snapshot_fresh(view),
            device_online=bool(view and view.online),
            degraded_state=bool(view and view.state in (STATE_STALE, STATE_OFFLINE, STATE_MISSING)),
            template_allowed=self.selected_template() is not None,
        )

    def _on_job_text(self) -> None:
        self.job_check_button.setEnabled(self._valid_job_text())
        self._refresh_gates()

    def _valid_job_text(self) -> bool:
        return protocol.is_id(self.job_entry.text().strip().lower())

    def _refresh_gates(self) -> None:
        reasons = self._gate_reasons() if self._selected_slot is not None else (GATE_DEVICE,)
        text = " · ".join(reasons) if reasons else DISPATCH_ALLOWED
        self.gate_label.setText(text)
        self.dispatch_button.setEnabled(not reasons)
        self.dispatch_button.setToolTip(text)
        self.cancel_job_button.setEnabled(self._valid_job_text() and not reasons)
        self.cancel_job_button.setToolTip(text)
        self._configure_remote()

    # -------------------------------------------------------------------------- dispatch
    def dispatch_selected(self) -> None:
        reasons = self._gate_reasons()
        if reasons:
            self.gate_label.setText(" · ".join(reasons))
            self._set_state("Dispatch refused · " + " · ".join(reasons))
            return
        device_id = self.selected_device_id
        template = self.selected_template()
        if device_id is None or template is None:
            self._set_state("Dispatch refused · " + GATE_TEMPLATE)
            return
        confirmed = (self._confirm_handler(device_id, template) if self._confirm_handler
                     else self._confirm_dialog(device_id, template))
        if not confirmed:
            self.gate_label.setText(GATE_CONFIRM)
            self._set_state("Dispatch refused · " + GATE_CONFIRM)
            return
        # C-4: the key is minted once per accepted confirmation, so a deliberate replay is
        # possible and an automatic one never is.
        request_key = protocol.new_id()
        arguments = {"request_key": request_key, "template_id": template.template_id,
                    "params": dict(template.params), "deadline_seconds": template.deadline_seconds,
                    "target_device_id": device_id}
        self._set_state(f"Dispatching {template.template_id}…")
        self._start_job("effect", lambda: self._client.exchange(
            [operator_client.AdminRequest("dispatch_job", arguments, request_key)]))

    def _confirm_dialog(self, device_id: str, template: WorkloadTemplate) -> bool:
        dialog = DispatchConfirmationDialog(device_id, template, self)
        try:
            return dialog.exec() == QDialog.DialogCode.Accepted and dialog.matches()
        finally:
            dialog.deleteLater()

    def check_job(self) -> None:
        job_id = self.job_entry.text().strip().lower()
        if not protocol.is_id(job_id):
            self.job_label.setText("A job id must be a stable UUID")
            return
        if self._client is None:
            self.job_label.setText(GATE_ENDPOINT)
            return
        view = self._views[self._selected_slot] if self._selected_slot is not None else None
        if view is None or not view.authenticated:
            self.job_label.setText(GATE_AUTH)
            return
        self._set_state(f"Checking job {job_id}…")
        self._start_job("job", lambda: self._client.exchange(
            [operator_client.AdminRequest("job_status", {"job_id": job_id}, protocol.new_id())]))

    def cancel_selected(self) -> None:
        job_id = self.job_entry.text().strip().lower()
        if not protocol.is_id(job_id):
            self._set_state("Cancel refused · a job id must be a stable UUID")
            return
        reasons = self._gate_reasons()
        if reasons:
            self._set_state("Cancel refused · " + " · ".join(reasons))
            return
        request_key = protocol.new_id()
        self._set_state(f"Cancelling job {job_id}…")
        self._start_job("effect", lambda: self._client.exchange(
            [operator_client.AdminRequest("cancel_job",
                                          {"job_id": job_id, "reason": "cancelled from the control center"},
                                          request_key)]))

    def _apply_job(self, reply) -> None:
        view = JobView(job_id=reply.request_key)
        if reply.ok:
            record = reply.record or {}
            state = str(record.get("state") or "")
            view.uncertain = state == "uncertain" or record.get("execution_uncertain") in (1, True)
            view.state = "Uncertain · no retry offered" if view.uncertain else (state or STATE_PENDING)
            view.detail = format_record(record, reply.has_record)
        else:
            view.uncertain = bool(reply.uncertain)
            view.state = "Uncertain · no retry offered" if reply.uncertain else STATE_REFUSED
            view.detail = format_refusal(reply.code, reply.detail)
        self._jobs[reply.request_key] = view
        self.job_label.setText(f"{view.state} · {view.detail}" if view.detail else view.state)

    def _apply_effect(self, reply) -> None:
        if reply.ok:
            record = reply.record or {}
            created = record.get("created")
            state = str(record.get("state") or "")
            uncertain = state == "uncertain" or record.get("execution_uncertain") in (1, True)
            # D-9: a replay is not a new dispatch, so the two outcomes render apart.
            outcome = ("dispatched" if created is True
                       else "replayed for the same request key" if created is False
                       else "record accepted")
            self._set_state(f"{reply.operation} {outcome} · job {record.get('job_id', 'unknown')}"
                            f" · state {'uncertain, no retry offered' if uncertain else state}")
            self.job_label.setText(format_record(record, reply.has_record))
            if isinstance(record.get("job_id"), str):
                self.job_entry.setText(record["job_id"])
            return
        detail = format_refusal(reply.code, reply.detail)
        self.job_label.setText(detail)
        self._set_state(f"{reply.operation} refused · {detail}" if not reply.uncertain
                        else f"{reply.code} · {detail} · nothing was retried")

    # ------------------------------------------------------------------------ remote access
    def remote_argv(self, kind: str) -> tuple[str, ...]:
        argv, _reason = self._remote_plan(kind)
        return argv or ()

    def _remote_plan(self, kind: str) -> tuple[tuple[str, ...] | None, str]:
        if kind not in ("ssh", "remote_desktop"):
            return None, "unknown remote session type"
        if self.config is None:
            return None, "sidecar configuration is unavailable"
        if self.selected_device_id is None:
            return None, "no configured sidecar is selected"
        if self._remote_runner is None:
            return None, "remote launching is disabled"
        access = (self.config.ssh_for(self.selected_device_id) if kind == "ssh"
                  else self.config.remote_desktop_for(self.selected_device_id))
        try:
            return self._remote_runner.build_argv(kind, access, self.selected_device_id), ""
        except RemoteUnavailable as error:
            return None, str(error)

    def request_remote(self, kind: str) -> tuple[str, ...]:
        """One explicit operator action, revalidated by the fixed trusted adapter at launch."""
        argv, reason = self._remote_plan(kind)
        if not argv or self.selected_device_id is None or self._remote_runner is None:
            self._set_state(f"{kind} unavailable · {reason or 'destination is incomplete'}")
            self._configure_remote()
            return ()
        device_id = self.selected_device_id
        try:
            launched_argv = self._remote_runner.launch(
                kind, self.config.ssh_for(device_id) if kind == "ssh"
                else self.config.remote_desktop_for(device_id), device_id)
        except RemoteUnavailable as error:
            self._set_state(f"{kind} unavailable · {error}")
            self._configure_remote()
            return ()
        except OSError:
            self._remote_log.append((kind, device_id))
            self._set_state(f"{kind} launch failed; no retry was attempted")
            self._configure_remote()
            return ()
        self._remote_log.append((kind, device_id))
        self._configure_remote()
        self._set_state(f"{kind} launch requested for {device_id}")
        return launched_argv

    def _remote_note(self, kind: str, available: bool, reason: str) -> str:
        if not available:
            return f"{kind}: unavailable — {reason}"
        return f"{kind}: trusted destination ready for the selected device"

    def _configure_remote(self) -> None:
        ssh_argv, ssh_reason = self._remote_plan("ssh")
        rdp_argv, rdp_reason = self._remote_plan("remote_desktop")
        ssh_ready = bool(ssh_argv)
        rdp_ready = bool(rdp_argv)
        self.ssh_button.setEnabled(ssh_ready)
        self.rdp_button.setEnabled(rdp_ready)
        notes = [self._remote_note("SSH", ssh_ready, ssh_reason),
                 self._remote_note("Remote desktop", rdp_ready, rdp_reason)]
        if not self._remote_log:
            notes.append("no session has been launched")
        self.remote_label.setText(" · ".join(notes))

    # ------------------------------------------------------------------------------ chrome
    def _set_state(self, text: str) -> None:
        self.state_label.setText((text or "")[:512] or STATE_PENDING)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closed = True
        self._release_client()
        super().closeEvent(event)

    def reject(self) -> None:
        self._closed = True
        self._release_client()
        super().reject()

    def _release_client(self) -> None:
        if self._client is not None and hasattr(self._client, "close"):
            self._client.close()


class FleetGrid(QWidget):
    """Exactly five slots, in order — never a discovered population (G-1)."""

    activated = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("sidecarFleet")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.cards: list[DeviceCard] = []
        for slot in range(DEVICE_SLOTS):
            card = DeviceCard(slot)
            card.activated.connect(self.activated)
            self.cards.append(card)
            layout.addWidget(card)

    def apply(self, views: list[DeviceView]) -> None:
        for card, view in zip(self.cards, views):
            card.apply(view)

    def configured(self) -> list[DeviceCard]:
        return [card for card in self.cards if card.device_id is not None]


def _label(text: str, object_name: str = "") -> QLabel:
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
    return label


def main(argv: list[str] | None = None) -> int:
    """Launch the packaged control center, optionally with a config file override."""
    parser = argparse.ArgumentParser(description="Herizon Sidecar Control Center")
    parser.add_argument("--config", "--config-path", dest="config", default=CONFIG_PATH,
                        help="path to the sidecar control-center JSON configuration")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    app = QApplication.instance()
    if app is None:
        app = QApplication([sys.argv[0] if sys.argv else "herizon-sidecar-control"])
    window = SidecarControlCenter(config_path=args.config)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
