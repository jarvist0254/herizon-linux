#!/usr/bin/env python3
"""Guest-side bounded identity and raw-evidence collector for installed acceptance.

This module is intended to be executed by root inside an already installed
Herizon guest. It is a **collector, not a validator**: it captures bounded
identity facts and raw evidence bytes and hands them to the host-side joiner.

* It never imports, copies, restates or re-derives the acceptance validator's
  rules or its case list; the only case identifiers it names are the ones each
  individual probe declares that it serves.
* It never emits ``herizon.assistance.acceptance.v2`` and never emits ``PASS``.
  The status vocabulary is closed: ``COLLECTED_NOT_ADJUDICATED``,
  ``NOT_CHECKED``, ``OBSERVED_FAIL``. Adjudication belongs to the host joiner
  and to the live validator only.
* Nothing here infers a user action from the presence of a source file, a mock,
  a launch status or a screenshot. Root/manual interaction that is not safely
  observable is recorded as an explicit pending manual step.

Import safety
-------------
Importing this module on a non-Linux host or on CPython 3.10 must succeed.
Every ``/proc`` read, ``os.uname``/``os.getuid`` call, account lookup,
session/audit identifier read and machine-id/boot-id read lives inside a
function; no such read happens at module import time. ``pwd`` (Unix-only) is
imported lazily inside the one function that uses it.

Execution boundaries (hard)
---------------------------
Only probes listed in :data:`PROBES` are ever executed. There is no shell, no
``argv`` derived from untrusted input or from environment values, no network
access, no package install, no service start/stop/restart, no reboot, no
VirtualBox/Docker/WSL/ISO execution, and no capture of secrets, credentials,
session tokens, key material or shell history. An action that is not in the
registry is not executed; it is recorded ``NOT_CHECKED`` with reason
``probe_not_implemented``.

Event/argv invariant
--------------------
Every event's ``argv`` is exactly ``[probe_name]``. The host allowlist rule is
that **each argv element must name a registered probe**, so the fixed external
command a command probe runs is recorded in ``PROBES[name]["command"]`` and
never inlined into ``argv``. :func:`probe_for_argv` resolves an event back to its
probe, and any argv that is not a single registered probe name is rejected here
as well as by the host.

Later boots and bundle immutability (amended contract section 2)
---------------------------------------------------------------
``identity.boot`` keeps the **first installed boot** (``boot_id`` +
``kernel_release``). ``identity.later_boots`` is a list, empty unless a later boot was
genuinely captured on this run: a bundle can only carry bytes it captured itself, so an
earlier boot's record lives in that boot's own bundle and a reference never resolves into
another bundle. Root marks such a run with ``--later-boot --prior-bundle DIR``; the prior
bundle is read (never written) to take the first boot's captured values, and the run is
refused unless this boot's ``boot_id`` differs from every boot id that prior bundle
recorded - an aborted recording or recovery boot does not count. Each later boot is
therefore a **new bundle with its own bundle_id**; writing over an existing ``bundle.json``
is refused as ``bundle_immutable_conflict``. ``iso_detached_observed`` and
``disk_only_boot_observed`` are never true here: they are host and console observations,
so they stay null on the record and are carried as explicit pending manual steps.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import time
import uuid as _uuid
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence, Tuple

# --------------------------------------------------------------------------- #
# Pinned bundle interface (contract sections 2 and 3)
# --------------------------------------------------------------------------- #

BUNDLE_SCHEMA = "herizon.installed-acceptance.evidence-bundle.v1"
RAW_DIRNAME = "raw"

COHORTS: Tuple[str, ...] = ("bios", "uefi")
PROVENANCES: Tuple[str, ...] = ("guest-live", "synthetic-test", "fixture", "root-manual")
NON_GUEST_PROVENANCES = frozenset({"synthetic-test", "fixture"})

STATUS_COLLECTED_NOT_ADJUDICATED = "COLLECTED_NOT_ADJUDICATED"
STATUS_NOT_CHECKED = "NOT_CHECKED"
STATUS_OBSERVED_FAIL = "OBSERVED_FAIL"
CLOSED_STATUSES = frozenset({
    STATUS_COLLECTED_NOT_ADJUDICATED,
    STATUS_NOT_CHECKED,
    STATUS_OBSERVED_FAIL,
})

# Only these validator evidence kinds are ever emitted here (contract section 2).
# ``boot_receipt`` is added for ``identity.later_boots`` only, because the authority's
# later-boot rule requires exactly that kind for the boot's evidence reference; it is a
# member of the validator's own _EVIDENCE_KINDS, not an invented one.
EVIDENCE_KINDS: Tuple[str, ...] = ("guest_receipt", "log", "measurement", "boot_receipt")
LATER_BOOT_EVIDENCE_KIND = "boot_receipt"
#: Every evidence reference except a later boot's ``raw_ref``. This is exactly the host
#: joiner's event vocabulary: ``boot_receipt`` is reserved for
#: ``identity.later_boots[].raw_ref`` - the only place the host may accept it - so it can
#: never be an event's ``stdout_ref``/``stderr_ref``, a probe's declared evidence kind, or an
#: ordinary ``identity.<section>.raw_ref``. A bundle that could carry it anywhere else would
#: be handing the host a boot receipt dressed as something else.
EVENT_EVIDENCE_KINDS: Tuple[str, ...] = ("guest_receipt", "log", "measurement")

EVENT_FIELDS: Tuple[str, ...] = (
    "event_id", "case_id", "sequence", "started_monotonic_ns", "ended_monotonic_ns",
    "argv", "exit_code", "status", "reason", "manual", "stdout_ref", "stderr_ref",
)

IDENTITY_SECTIONS: Tuple[str, ...] = (
    "candidate", "firmware", "vm", "install", "disk", "boot", "session",
)

#: Amended contract section 2 (lead, 2026-10-07): ``identity.later_boots`` is a LIST of
#: later ISO-detached boot records, one object per boot. Each field must come from bytes
#: captured by this collector on that boot, so a bundle can only ever carry the boot it is
#: running on; an earlier boot's record lives in that boot's own immutable bundle, and a
#: reference may never resolve into another bundle (contract section 6).
LATER_BOOT_FIELDS: Tuple[str, ...] = (
    "boot_id", "kernel_release", "iso_detached_observed", "disk_only_boot_observed",
    "recorded_at_utc", "raw_ref",
)
#: Never observable from inside the guest, so never true here: ISO detach and disk-only
#: boot are root/operator observations on the host and the console. They stay null on the
#: record and are carried as pending manual steps by dedicated manual probes.
REASON_ISO_DETACH_UNOBSERVABLE = "iso_detached_not_observable_from_guest"
REASON_DISK_ONLY_BOOT_UNOBSERVABLE = "disk_only_boot_not_observable_from_guest"

MAX_RAW_BYTES = 8 * 1024 * 1024
MAX_EVENTS = 4096

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
BUNDLE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
UTC_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

# --------------------------------------------------------------------------- #
# Reason tokens (lower_snake, closed set of what this collector may emit)
# --------------------------------------------------------------------------- #

REASON_RAW_CAPTURED = "raw_captured_not_adjudicated"
REASON_PROBE_EXIT_NONZERO = "probe_exit_nonzero"
REASON_PROBE_EXECUTABLE_ABSENT = "probe_executable_absent"
REASON_PROBE_TIMEOUT = "probe_timed_out"
REASON_PROBE_INPUT_ABSENT = "probe_input_absent"
REASON_PROBE_INPUT_SYMLINK = "probe_input_symlink"
REASON_PROBE_INPUT_UNREADABLE = "probe_input_unreadable"
REASON_PROBE_EXECUTION_ERROR = "probe_execution_error"
REASON_PROBE_NOT_OBSERVABLE = "probe_not_observable_on_this_platform"
REASON_SESSION_HOME_UNRESOLVED = "session_home_unresolved"
REASON_RAW_TOO_LARGE = "raw_capture_too_large"
REASON_PROBE_NOT_IMPLEMENTED = "probe_not_implemented"
REASON_MANUAL_NOT_OBSERVED = "not_observed_manual_action"
REASON_PACKAGE_BLOCKER = "package_version_count_contract_unreconciled"
# The pinned blocker stays the dominant signal for that case; this companion
# event carries the lead's reason_detail as an event, because the contract's
# event object has exactly 12 fields and the host refuses any extra key.
REASON_PACKAGE_DETAIL = "expected_version_rows_absent_for_30_core_packages"

#: Cases whose acceptance contract is unreconciled for this run (contract section 5,
#: as corrected by the lead on 2026-10-07: root's reconciliation preserves the full
#: selection total as 30 core + 196 optional; signed-cache direct rows cover the 196
#: optional, while the installed gate still requires the whole total, and the 30 core
#: expected versions have no authoritative source yet). The probes bound to such a case
#: DO run and capture what the guest actually has - installed per-package versions from
#: the dpkg database, plus the installed catalog and apt channel bytes - hashed as raw
#: evidence; on top of that the case is always stated NOT_CHECKED with the pinned
#: blocker token and answered with its reason-detail token. Because the contract's event
#: object has exactly twelve fields (the host refuses any extra key, so a literal
#: ``reason_detail`` field is not available), the blocker and its detail are emitted as
#: two NOT_CHECKED events for the same case. Nothing in this module computes, sums,
#: defaults or hard-codes a selection total, and no core version is ever synthesized.
BLOCKED_CASES = {
    "offline-app-packs-and-package-versions": (REASON_PACKAGE_BLOCKER, REASON_PACKAGE_DETAIL),
}

GUEST_INSTALLED_MARKER = "/etc/herizon/installed"
SCRATCH_STATE_DIR = "/var/tmp/herizon-installed-acceptance-state"

# --------------------------------------------------------------------------- #
# Exceptions
# --------------------------------------------------------------------------- #


class CollectorRefusal(Exception):
    """A bounded, reason-coded abort that must leave no bundle behind."""

    def __init__(self, reason: str, detail: str = "") -> None:
        if not isinstance(reason, str) or not REASON_RE.fullmatch(reason):
            raise ValueError("collector refusal reason must be a lower_snake token")
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


# --------------------------------------------------------------------------- #
# Probe registry
# --------------------------------------------------------------------------- #

PROBE_READ_FILE = "read_file"
PROBE_READ_DIR = "read_dir"
PROBE_OBSERVE = "observe"
PROBE_COMMAND = "run_command"
PROBE_MANUAL = "manual"
PROBE_NOT_IMPLEMENTED = "not_implemented"

PROBE_STATE_IMPLEMENTED = "implemented"
PROBE_STATE_MANUAL = "manual"
PROBE_STATE_NOT_IMPLEMENTED = "not_implemented"

#: name -> metadata. ``reads`` says exactly what it reads, ``observable`` says
#: whether a guest-side collector can observe it at all, ``case_id`` says which
#: acceptance case the capture serves. Nothing outside this registry runs.
PROBES: "dict[str, dict[str, object]]" = {}


def _register(name: str, *, state: str, case_id: str, reads: str, observable: bool,
              probe_kind: str, description: str, path: str | None = None,
              command: Sequence[str] | None = None,
              evidence_kind: str = "log",
              reason: str | None = None, timeout_seconds: int = 60) -> None:
    if name in PROBES:
        raise ValueError(f"duplicate probe name: {name}")
    if state not in (PROBE_STATE_IMPLEMENTED, PROBE_STATE_MANUAL, PROBE_STATE_NOT_IMPLEMENTED):
        raise ValueError(f"unknown probe state for {name}")
    if probe_kind not in (PROBE_READ_FILE, PROBE_READ_DIR, PROBE_OBSERVE, PROBE_COMMAND,
                          PROBE_MANUAL, PROBE_NOT_IMPLEMENTED):
        raise ValueError(f"unknown probe kind for {name}")
    if state == PROBE_STATE_IMPLEMENTED and not observable:
        raise ValueError(f"implemented probe must be observable: {name}")
    if state in (PROBE_STATE_MANUAL, PROBE_STATE_NOT_IMPLEMENTED) and observable:
        raise ValueError(f"unimplemented probe cannot be observable: {name}")
    if probe_kind == PROBE_COMMAND and state == PROBE_STATE_IMPLEMENTED and command is None:
        raise ValueError(f"command probe needs a fixed command: {name}")
    if probe_kind == PROBE_READ_FILE and state == PROBE_STATE_IMPLEMENTED and not path:
        raise ValueError(f"file probe needs an allow-listed absolute path: {name}")
    if probe_kind == PROBE_READ_DIR and state == PROBE_STATE_IMPLEMENTED and path is not None \
            and not path.startswith("/"):
        raise ValueError(f"directory probe path must be absolute: {name}")
    if path is not None and (not path.startswith("/") or ".." in path.split("/")):
        raise ValueError(f"probe path must be absolute and canonical: {name}")
    declared_reason = reason
    if declared_reason is None:
        if state == PROBE_STATE_MANUAL:
            declared_reason = REASON_MANUAL_NOT_OBSERVED
        elif state == PROBE_STATE_NOT_IMPLEMENTED:
            declared_reason = REASON_PROBE_NOT_IMPLEMENTED
        else:
            declared_reason = REASON_PROBE_NOT_OBSERVABLE
    if not REASON_RE.fullmatch(declared_reason):
        raise ValueError(f"probe reason must be a lower_snake token: {name}")
    if evidence_kind not in EVENT_EVIDENCE_KINDS:
        # A probe's evidence kind lands in an event's stdout_ref/stderr_ref, so it can never
        # be boot_receipt: that kind belongs only to a later boot's raw_ref.
        raise ValueError(f"probe evidence kind unsupported: {name}")
    PROBES[name] = {
        "name": name,
        "state": state,
        "kind": probe_kind,
        "case_id": case_id,
        "reads": reads,
        "observable": observable,
        "description": description,
        "path": path,
        "command": [str(part) for part in command] if command is not None else None,
        "evidence_kind": evidence_kind,
        "reason": declared_reason,
        "timeout_seconds": int(timeout_seconds),
        # The host allowlist requires every argv element to name a registered probe,
        # so the recorded argv is the probe name and the fixed command stays in metadata.
        "argv": [name],
    }


# --- core-session-lifecycle ------------------------------------------------ #
_register("read-etc-herizon-installed-marker", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_FILE, case_id="core-session-lifecycle",
          path=GUEST_INSTALLED_MARKER, evidence_kind="measurement",
          reads="regular file bytes of /etc/herizon/installed",
          observable=True,
          description="Installed-marker context only. Presence proves nothing about any "
                      "user action and is never used by this module as an acceptance signal.")
_register("read-etc-xdg-autostart-herizon-assistance-session-desktop",
          state=PROBE_STATE_IMPLEMENTED, probe_kind=PROBE_READ_FILE,
          case_id="core-session-lifecycle",
          path="/etc/xdg/autostart/herizon-assistance-session.desktop",
          evidence_kind="measurement",
          reads="shipped autostart desktop entry bytes",
          observable=True,
          description="Session autostart configuration context; not an observation that any "
                      "session action happened.")
_register("read-proc-uptime", state=PROBE_STATE_IMPLEMENTED, probe_kind=PROBE_READ_FILE,
          case_id="core-session-lifecycle", path="/proc/uptime", evidence_kind="measurement",
          reads="/proc/uptime", observable=True,
          description="Boot-to-collection elapsed bytes, the only clock evidence this "
                      "collector can take without owning the session.")
_register("observe-systemd-user-unit-state", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="core-session-lifecycle",
          reads="systemd user manager state for herizon-assistance.service",
          observable=False, evidence_kind="log",
          reason="user_manager_requires_session_ownership",
          description="Querying the user manager as root attaches to another user's manager; "
                      "never executed here.")
_register("desktop-session-hide-close-crash-pause-resume-logout",
          state=PROBE_STATE_MANUAL, probe_kind=PROBE_MANUAL, case_id="core-session-lifecycle",
          reads="operator actions on the assistant bubble and core across hide/close/crash/"
                "pause/resume/logout",
          observable=False, evidence_kind="log",
          reason="not_observed_manual_action",
          description="Pending manual step for root/the operator: none of these transitions is "
                      "safely observable by a root collector.")

# --- installed-assistance-session-flow ------------------------------------- #
_register("read-opt-herizon-runtime-version", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_FILE, case_id="installed-assistance-session-flow",
          path="/opt/herizon/runtime-version.json", evidence_kind="measurement",
          reads="/opt/herizon/runtime-version.json", observable=True,
          description="Runtime version artifact bytes. Not mapped onto candidate release "
                      "identity by this module - that correlation is the host's decision.")
_register("herizon-status-json", state=PROBE_STATE_IMPLEMENTED, probe_kind=PROBE_COMMAND,
          case_id="installed-assistance-session-flow",
          command=["/usr/local/bin/herizon", "--json", "--state", SCRATCH_STATE_DIR, "status"],
          evidence_kind="guest_receipt", timeout_seconds=60,
          reads="stdout/stderr of the installed read-only status command against an isolated "
                "scratch state directory",
          observable=True,
          description="Read-only status readback in an isolated state dir so no user state and "
                      "no user service is touched.")
_register("chat-visibility-pause-resume-ui-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="installed-assistance-session-flow",
          reads="operator toggles of chat visibility, explicit pause and resume in the desktop "
                "session",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step: default-on, chat hide preserving core, pause "
                      "stopping owned inference and resume returning the same core are UI facts.")

# --- ipc-auth-cancel-deadline ---------------------------------------------- #
_register("read-proc-self-net-unix", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_FILE, case_id="ipc-auth-cancel-deadline",
          path="/proc/net/unix", evidence_kind="measurement",
          reads="/proc/net/unix", observable=True,
          description="Abstract/path Unix socket table bytes. Existence of a listening socket "
                      "is not evidence of authentication, cancellation or deadline behaviour.")
_register("assistance-ipc-auth-cancel-timing", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="ipc-auth-cancel-deadline",
          reads="peer UID verification, correlation, cancel-before-effect, deadline and timing "
                "measurements over the assistant IPC",
          observable=False, evidence_kind="measurement",
          reason="ipc_requires_session_token_not_readable_by_collector",
          description="Talking to the assistant IPC needs the graphical session token, which is "
                      "a secret this collector must never read.")
_register("ipc-auth-cancel-user-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="ipc-auth-cancel-deadline",
          reads="operator authentication prompt, cancel and deadline-overflow interaction",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step for the operator in the guest session.")

# --- command-knowledge-destructive-warning --------------------------------- #
_register("read-usr-lib-herizon-refresh-command-knowledge", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_FILE, case_id="command-knowledge-destructive-warning",
          path="/usr/lib/herizon/refresh-command-knowledge", evidence_kind="measurement",
          reads="shipped command-knowledge refresher script bytes", observable=True,
          description="Configuration artifact context only; this collector never infers a "
                      "warning was shown from the file's existence.")
_register("command-knowledge-terminal-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="command-knowledge-destructive-warning",
          reads="operator-typed destructive commands and the warning rendered in the terminal",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step: rm -rf versus recursive distinction, root recursive "
                      "and format/overwrite warnings, retained manual shell control.")
_register("cli-command-knowledge-query", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="command-knowledge-destructive-warning",
          reads="an installed CLI command-knowledge query for a fixed destructive string",
          observable=False, evidence_kind="guest_receipt",
          reason="command_knowledge_query_interface_unconfirmed",
          description="No read-only query interface is pinned in this source tree, so nothing "
                      "is executed.")

# --- bash-shifttab-selection-only ------------------------------------------ #
_register("read-usr-share-herizon-shell-herizon-assist-bash", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_FILE, case_id="bash-shifttab-selection-only",
          path="/usr/share/herizon/shell/herizon-assist.bash", evidence_kind="measurement",
          reads="shipped bash integration bytes", observable=True,
          description="Keybinding configuration context only; presence never establishes that "
                      "a selection-only interaction happened.")
_register("bash-shifttab-terminal-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="bash-shifttab-selection-only",
          reads="operator Shift+Tab selection, native Tab, cancel and insert behaviour in a live "
                "bash session",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step, including that sensitive prompts stay untouched.")

# --- grounded-read-refusal-and-scope --------------------------------------- #
_register("grounded-read-refusal-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="grounded-read-refusal-and-scope",
          reads="operator-driven grounded read, citation currency and prompt-injection refusal "
                "in the assistant session",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step for the operator in the guest session.")
_register("assistance-ipc-read-citation", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="grounded-read-refusal-and-scope",
          reads="citation currency and read digest verification through the assistant IPC",
          observable=False, evidence_kind="guest_receipt",
          reason="ipc_requires_session_token_not_readable_by_collector",
          description="Same session-token boundary as the IPC case; never attempted.")

# --- storage-mount-postcondition ------------------------------------------- #
_register("read-proc-self-mountinfo", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_FILE, case_id="storage-mount-postcondition",
          path="/proc/self/mountinfo", evidence_kind="measurement",
          reads="/proc/self/mountinfo", observable=True,
          description="Full mount table bytes at collection time, including the EFI system "
                      "partition used for the firmware identity cross-check.")
_register("storage-mount-user-action", state=PROBE_STATE_MANUAL, probe_kind=PROBE_MANUAL,
          case_id="storage-mount-postcondition",
          reads="operator mount request on the separate data VDI and its postcondition",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step; the mount table before/after the action is what the "
                      "operator must supply.")

# --- storage-eject-postcondition ------------------------------------------- #
_register("read-dev-disk-by-uuid-listing", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_DIR, case_id="storage-eject-postcondition",
          path="/dev/disk/by-uuid", evidence_kind="measurement",
          reads="sorted entry names of /dev/disk/by-uuid (names only, never targets or payloads)",
          observable=True,
          description="Block-layer UUID name set. These are guest filesystem UUIDs and are "
                      "deliberately NOT the host-side VDI UUIDs in identity.disk.")
_register("storage-eject-user-action", state=PROBE_STATE_MANUAL, probe_kind=PROBE_MANUAL,
          case_id="storage-eject-postcondition",
          reads="operator eject request on the separate data VDI and its postcondition",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step; ejecting a disk is a state change this collector may "
                      "never perform.")

# --- app-open-registered-window -------------------------------------------- #
_register("registered-window-listing", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="app-open-registered-window",
          reads="the X11/Wayland window list of the graphical user session",
          observable=False, evidence_kind="guest_receipt",
          reason="display_server_requires_user_session",
          description="A root collector has no DISPLAY/XAUTHORITY for the user session and must "
                      "not read the user's session credentials to get one.")
_register("app-open-user-action", state=PROBE_STATE_MANUAL, probe_kind=PROBE_MANUAL,
          case_id="app-open-registered-window",
          reads="operator app-open request and the registered window that appeared",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step for the operator in the guest session.")

# --- scope-authority-and-revoke -------------------------------------------- #
_register("scope-authority-revoke-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="scope-authority-and-revoke",
          reads="operator scope selection, revoke and cross-scope request in the session",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step for the operator in the guest session.")
_register("assistance-ipc-scope-authority", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="scope-authority-and-revoke",
          reads="scope authority checks through the assistant IPC",
          observable=False, evidence_kind="guest_receipt",
          reason="ipc_requires_session_token_not_readable_by_collector",
          description="Session-token boundary; never attempted.")

# --- files-current-citation-and-snapshot ----------------------------------- #
_register("files-current-citation-snapshot-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="files-current-citation-and-snapshot",
          reads="operator file-citation request, replacement race refusal and sealed read-only "
                "snapshot hand-off",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step for the operator in the guest session.")
_register("assistance-ipc-files-citation", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="files-current-citation-and-snapshot",
          reads="current digest verification and snapshot sealing through the assistant IPC",
          observable=False, evidence_kind="guest_receipt",
          reason="ipc_requires_session_token_not_readable_by_collector",
          description="Session-token boundary; never attempted.")

# --- manifest-complete-current-citations ----------------------------------- #
_register("manifest-complete-citations-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="manifest-complete-current-citations",
          reads="operator-driven full manifest walk with complete current citations and cursor "
                "state",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step for the operator in the guest session.")
_register("assistance-ipc-manifest-walk", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="manifest-complete-current-citations",
          reads="manifest pagination through the assistant IPC",
          observable=False, evidence_kind="guest_receipt",
          reason="ipc_requires_session_token_not_readable_by_collector",
          description="Session-token boundary; never attempted.")

# --- manifest-stale-symlink-uid-refusals ----------------------------------- #
_register("manifest-refusals-interaction", state=PROBE_STATE_MANUAL, probe_kind=PROBE_MANUAL,
          case_id="manifest-stale-symlink-uid-refusals",
          reads="operator-driven stale replacement, symlink escape, foreign UID and revoked root "
                "refusals",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step for the operator in the guest session.")
_register("assistance-ipc-refusal-probe", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="manifest-stale-symlink-uid-refusals",
          reads="refusal responses through the assistant IPC",
          observable=False, evidence_kind="guest_receipt",
          reason="ipc_requires_session_token_not_readable_by_collector",
          description="Session-token boundary; never attempted.")

# --- index-persistence ----------------------------------------------------- #
_register("herizon-conversations-json", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_COMMAND, case_id="index-persistence",
          command=["/usr/local/bin/herizon", "--json", "--state", SCRATCH_STATE_DIR,
                   "conversations"],
          evidence_kind="guest_receipt", timeout_seconds=60,
          reads="stdout/stderr of the read-only conversations listing against an isolated "
                "scratch state directory",
          observable=True,
          description="Listing is read-only; the isolated state dir means no user conversation "
                      "store is opened or mutated.")
_register("read-user-herizon-state-listing", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_DIR, case_id="index-persistence",
          path=None, evidence_kind="measurement",
          reads="sorted entry names of <session home>/.local/state/herizon (names only)",
          observable=True,
          description="State-directory name set for the persistence context. Paths only - no "
                      "file contents, no index payload.")
_register("index-persistence-across-boot-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="index-persistence",
          reads="generation, roots, conversation state and receipts surviving a reboot the "
                "operator performed",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step: this collector never reboots, so a cross-boot "
                      "comparison cannot be made here.")
_register("iso-detach-and-disk-only-boot-observation", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="index-persistence",
          reads="root detaching the ISO on the host and the operator confirming on the console "
                "that this boot came from the installed disk only, over a non-overlay root",
          observable=False, evidence_kind="log",
          reason="root_iso_detach_and_disk_only_boot_observed_outside_guest",
          description="Neither half is observable from inside the guest: the ISO attachment is "
                      "a host setting and a disk-only boot is a console fact. They are never "
                      "inferred from configuration files or a launch status, so identity."
                      "later_boots records stay null for these two fields and this step stays "
                      "pending for root/the operator.")
_register("later-boot-before-after-content-hashes", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="index-persistence",
          reads="two later graceful ISO-detached boots per firmware with distinct boot IDs and "
                "before/after content hashes",
          observable=False, evidence_kind="log",
          reason="later_boot_content_hash_pair_needs_two_boots",
          description="One collector run can only ever capture the boot it is on, so the pair "
                      "of later boots must each be written as a NEW immutable bundle "
                      "(--later-boot --prior-bundle DIR). An aborted recording or recovery "
                      "boot reports the same boot_id and is refused as "
                      "later_boot_identity_unchanged rather than counted.")


# --- offline-app-packs-and-package-versions (contract section 5, corrected) -- #
# These probes DO run: they capture what the guest itself has, hashed as raw
# bytes. They never state an expected-version baseline, and the case is still
# recorded NOT_CHECKED with the pinned blocker + detail reasons by collect_events.
_register("read-opt-herizon-app-packs-catalog", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_FILE, case_id="offline-app-packs-and-package-versions",
          path="/opt/herizon/app-packs/catalog.json", evidence_kind="log",
          reads="/opt/herizon/app-packs/catalog.json", observable=True,
          description="Installed catalog bytes as captured: the guest's own selection list. "
                      "A log-kind capture, so no collector-side count is ever read as "
                      "adjudication coverage, and nothing here sums, defaults or "
                      "hard-codes a selection count.")
_register("dpkg-query-selected-inventory", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_COMMAND, case_id="offline-app-packs-and-package-versions",
          command=["/usr/bin/dpkg-query", "-W",
                   "-f=${binary:Package}\t${Version}\t${db:Status-Abbrev}\n"],
          evidence_kind="log", timeout_seconds=120,
          reads="stdout of the installed dpkg query for package name, version and status "
                "abbreviation (the dpkg database as the guest has it)",
          observable=True,
          description="Per-package INSTALLED versions captured as raw hashed bytes, exactly "
                      "as the guest's dpkg database reports them. This is the installed side "
                      "only: no expected-version baseline is observed, asserted or invented "
                      "here, and no count is summed or hard-coded.")
_register("read-etc-apt-herizon-sources", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_FILE, case_id="offline-app-packs-and-package-versions",
          path="/etc/apt/sources.list.d/herizon.sources", evidence_kind="log",
          reads="/etc/apt/sources.list.d/herizon.sources", observable=True,
          description="Offline-channel configuration bytes as captured. Configuration is not "
                      "evidence that a pack install ran with the network disabled - that "
                      "remains a manual/NOT_CHECKED obligation.")
_register("expected-version-baseline-source", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="offline-app-packs-and-package-versions",
          reads="an authoritative expected-version row per selected package (core and optional)",
          observable=False, evidence_kind="log",
          reason=REASON_PACKAGE_DETAIL,
          description="No authoritative expected-version source for the core cohort exists in "
                      "the guest or in this repo yet (root owns reconciliation), so nothing is "
                      "executed and no core version is ever defaulted. The 196 optional rows "
                      "are evidenced by root's frozen manifest, not re-derived here.")

# --- gui-pack-auth-cancel-retry -------------------------------------------- #
_register("gui-pack-auth-cancel-retry-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="gui-pack-auth-cancel-retry",
          reads="operator pack selection, authentication prompt, cancel, and authorized retry in "
                "the Packs GUI",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step: policykit authentication and GUI clicks cannot be "
                      "observed or driven from this collector.")
_register("pack-gui-helper-inventory", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="gui-pack-auth-cancel-retry",
          reads="the installed app-pack helper's read-only inventory interface",
          observable=False, evidence_kind="guest_receipt",
          reason="pack_helper_interface_unconfirmed",
          description="Any pack helper route that resolves or installs packages is a state "
                      "change and a potential network route; not executed.")

# --- runtime-tool-positive-negative-controls ------------------------------- #
_register("runtime-tool-version-inventory", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="runtime-tool-positive-negative-controls",
          reads="each pinned tool's own version output",
          observable=False, evidence_kind="measurement",
          reason="tool_executable_paths_not_pinned_in_guest",
          description="Tool executable locations are not pinned in this source tree, so a fixed "
                      "allow-listed argv cannot be written without trusting PATH.")
_register("runtime-tool-positive-negative-feature-checks",
          state=PROBE_STATE_NOT_IMPLEMENTED, probe_kind=PROBE_NOT_IMPLEMENTED,
          case_id="runtime-tool-positive-negative-controls",
          reads="local positive and negative feature checks for each pinned tool",
          observable=False, evidence_kind="guest_receipt",
          reason="feature_checks_require_network_or_scan",
          description="The known-good feature checks bind a loopback listener and scan it; that "
                      "is a network operation, so this collector never runs them.")
_register("runtime-tool-controls-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="runtime-tool-positive-negative-controls",
          reads="operator-run local positive and negative tool controls with the network "
                "confirmed disabled",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step for the operator in the guest session.")

# --- signed-update-adversarial-and-recovery -------------------------------- #
_register("read-etc-herizon-update-channel", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_FILE, case_id="signed-update-adversarial-and-recovery",
          path="/etc/herizon/update-channel.json", evidence_kind="measurement",
          reads="/etc/herizon/update-channel.json", observable=True,
          description="Update channel configuration bytes; a channel being configured is never "
                      "treated here as an update having happened.")
_register("read-usr-share-keyrings-herizon-archive-keyring-asc",
          state=PROBE_STATE_IMPLEMENTED, probe_kind=PROBE_READ_FILE,
          case_id="signed-update-adversarial-and-recovery",
          path="/usr/share/keyrings/herizon-archive-keyring.asc", evidence_kind="measurement",
          reads="the world-readable public apt archive key file", observable=True,
          description="Public key material only; no private key, keyring payload or credential "
                      "is ever read.")
_register("signed-update-transaction-capture", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="signed-update-adversarial-and-recovery",
          reads="an apt signed-update transaction and its adversarial refusals",
          observable=False, evidence_kind="guest_receipt",
          reason="update_transaction_forbidden_for_collector",
          description="Applying or refusing an update mutates the system and needs apt network "
                      "access; out of scope for a collector.")
_register("signed-update-adversarial-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="signed-update-adversarial-and-recovery",
          reads="operator-driven tampered/expired/wrong-key/unsigned/downgrade refusals, "
                "native default-No, explicit install authorization, version transition and "
                "manual recovery",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step for the operator in the guest session.")

# --- optional-service-policy ----------------------------------------------- #
_register("read-etc-os-release", state=PROBE_STATE_IMPLEMENTED, probe_kind=PROBE_READ_FILE,
          case_id="optional-service-policy", path="/etc/os-release", evidence_kind="measurement",
          reads="/etc/os-release", observable=True,
          description="OS identity context bytes for the service inventory.")
_register("read-usr-lib-systemd-user-herizon-assistance-service",
          state=PROBE_STATE_IMPLEMENTED, probe_kind=PROBE_READ_FILE,
          case_id="optional-service-policy",
          path="/usr/lib/systemd/user/herizon-assistance.service", evidence_kind="measurement",
          reads="shipped user unit definition bytes", observable=True,
          description="Unit definition context only; unit presence is never read as evidence of "
                      "an opt-in or of a running worker.")
_register("systemctl-list-units", state=PROBE_STATE_IMPLEMENTED, probe_kind=PROBE_COMMAND,
          case_id="optional-service-policy",
          command=["/bin/systemctl", "list-units", "--all", "--no-pager", "--plain"],
          evidence_kind="log", timeout_seconds=60,
          reads="stdout of the system manager's read-only unit listing",
          observable=True,
          description="Pure query: this collector never starts, stops, restarts, enables or "
                      "masks a unit.")
_register("optional-service-opt-in-interaction", state=PROBE_STATE_MANUAL,
          probe_kind=PROBE_MANUAL, case_id="optional-service-policy",
          reads="operator opt-in choices, their persistence, and the absence of unexpected "
                "workers or unsolicited reboot",
          observable=False, evidence_kind="log", reason="not_observed_manual_action",
          description="Pending manual step for the operator in the guest session.")

# --- resource-measurements ------------------------------------------------- #
_register("read-proc-loadavg", state=PROBE_STATE_IMPLEMENTED, probe_kind=PROBE_READ_FILE,
          case_id="resource-measurements", path="/proc/loadavg", evidence_kind="measurement",
          reads="/proc/loadavg", observable=True, description="Machine load sample at collection.")
_register("read-proc-meminfo", state=PROBE_STATE_IMPLEMENTED, probe_kind=PROBE_READ_FILE,
          case_id="resource-measurements", path="/proc/meminfo", evidence_kind="measurement",
          reads="/proc/meminfo", observable=True,
          description="Machine memory sample at collection.")
_register("read-usr-share-herizon-resource-policy", state=PROBE_STATE_IMPLEMENTED,
          probe_kind=PROBE_READ_FILE, case_id="resource-measurements",
          path="/usr/share/herizon/resource-policy.json", evidence_kind="measurement",
          reads="shipped resource policy bytes", observable=True,
          description="Policy artifact context; a shipped limit is not a measurement and is "
                      "never treated as one here.")
_register("herizon-sets-json", state=PROBE_STATE_IMPLEMENTED, probe_kind=PROBE_COMMAND,
          case_id="resource-measurements",
          command=["/usr/local/bin/herizon", "--json", "--state", SCRATCH_STATE_DIR, "sets"],
          evidence_kind="guest_receipt", timeout_seconds=120,
          reads="stdout/stderr of the read-only measured model set listing against an isolated "
                "scratch state directory",
          observable=True,
          description="Listing only; it neither loads nor unloads a model and starts no worker.")
_register("assistant-worker-resource-measurement", state=PROBE_STATE_NOT_IMPLEMENTED,
          probe_kind=PROBE_NOT_IMPLEMENTED, case_id="resource-measurements",
          reads="RSS/CPU/start-latency of the assistant's own workers",
          observable=False, evidence_kind="measurement",
          reason="measurement_requires_owned_workers",
          description="Cold/warm start and cancellation latency require driving the owned "
                      "workers, which this collector must not start or stop.")

# --------------------------------------------------------------------------- #
# Registry public helpers
# --------------------------------------------------------------------------- #


def list_probes() -> list[str]:
    """Return every registered probe name, sorted. Names only - see :data:`PROBES`."""
    return sorted(PROBES)


def probe_metadata(name: str) -> dict[str, object]:
    """Return a copy of one probe's metadata."""
    try:
        probe = PROBES[name]
    except KeyError:
        raise KeyError(f"unknown probe: {name}") from None
    return dict(probe)


def argv_for_probe(name: str) -> list[str]:
    """The exact ``argv`` a run of this probe records: ``[probe_name]``."""
    _require_probe(name)
    return [name]


def probe_for_argv(argv: object) -> str | None:
    """Resolve an event ``argv`` back to its registered probe name, or ``None``.

    ``argv`` must be exactly ``[probe_name]``: the host allowlist rule is that
    every element names a registered probe, so no command word or caller-derived
    element can ever resolve.
    """
    if not isinstance(argv, (list, tuple)) or len(argv) != 1:
        return None
    name = argv[0]
    if not isinstance(name, str):
        return None
    return name if name in PROBES else None


def cases_covered() -> list[str]:
    """Sorted case identifiers named by probe metadata (derived, never asserted)."""
    return sorted({str(probe["case_id"]) for probe in PROBES.values()})


def blocked_cases() -> "dict[str, tuple[str, ...]]":
    """Cases this run must record NOT_CHECKED, with their pinned reason tokens.

    Each value is ``(blocker_reason, reason_detail)``: the case's own probes still
    capture the guest's bytes, but the case is always stated NOT_CHECKED with the
    blocker token and answered with its reason detail.
    """
    return dict(BLOCKED_CASES)


def _require_probe(name: str) -> dict[str, object]:
    try:
        return PROBES[name]
    except KeyError:
        raise CollectorRefusal("unknown_probe_requested", f"{name!r} is not in the registry") from None


# --------------------------------------------------------------------------- #
# Low-level observation helpers. Every unsafe read lives inside a function.
# --------------------------------------------------------------------------- #

#: Identity facts that a probe needs but that only the identity pass can supply
#: (for example the session home a state-directory listing is rooted in). It is
#: written by :func:`_observe_identity` and read by :func:`run_probe`; a probe
#: called before any identity pass simply records why it could not run.
_SESSION_CONTEXT: "dict[str, object]" = {}


def _monotonic_ns() -> int:
    return time.monotonic_ns()


def _utc_now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_bytes(path: str) -> tuple[bytes | None, str]:
    """Read one allow-listed absolute path. Returns ``(bytes, reason_token)``."""
    candidate = Path(path)
    try:
        info = candidate.lstat()
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return None, REASON_PROBE_INPUT_ABSENT
        return None, REASON_PROBE_INPUT_UNREADABLE
    if stat.S_ISLNK(info.st_mode):
        return None, REASON_PROBE_INPUT_SYMLINK
    if stat.S_ISDIR(info.st_mode):
        return None, REASON_PROBE_INPUT_UNREADABLE
    try:
        with candidate.open("rb") as stream:
            data = stream.read(MAX_RAW_BYTES + 1)
    except OSError:
        return None, REASON_PROBE_INPUT_UNREADABLE
    if len(data) > MAX_RAW_BYTES:
        return None, REASON_RAW_TOO_LARGE
    return data, ""


def _list_dir_names(path: str) -> tuple[bytes | None, str]:
    """List entry *names* only, sorted and newline joined. Never follows links."""
    try:
        names = sorted(os.listdir(path))
    except FileNotFoundError:
        return None, REASON_PROBE_INPUT_ABSENT
    except NotADirectoryError:
        return None, REASON_PROBE_INPUT_UNREADABLE
    except OSError:
        return None, REASON_PROBE_INPUT_UNREADABLE
    if any(not isinstance(name, str) for name in names):
        return None, REASON_PROBE_INPUT_UNREADABLE
    payload = "\n".join(names).encode("utf-8", "surrogateescape")
    if len(payload) > MAX_RAW_BYTES:
        return None, REASON_RAW_TOO_LARGE
    return payload, ""


def _kernel_release() -> str | None:
    data, _reason = _read_bytes("/proc/sys/kernel/osrelease")
    if data:
        return data.decode("utf-8", "replace").strip() or None
    try:
        return os.uname().release or None
    except (AttributeError, OSError):
        return None


def _efi_firmware_present() -> bool | None:
    """``True``/``False`` when the platform firmware class is determinable."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        if os.path.isdir("/sys/firmware/efi"):
            return True
    except OSError:
        return None
    return False


def _efi_system_partition_observed() -> bool | None:
    data, _reason = _read_bytes("/proc/self/mountinfo")
    if data is None:
        return None
    text = data.decode("utf-8", "replace")
    for line in text.splitlines():
        before, separator, after = line.partition(" - ")
        if not separator:
            continue
        left, right = before.split(), after.split()
        if len(left) < 5 or not right:
            continue
        filesystem = right[0].split(":", 1)[0].strip().lower()
        mount_point = left[4]
        if filesystem in {"vfat", "msdos", "umsdos"} and mount_point in {"/boot/efi", "/efi",
                                                                        "/boot", "/mnt/efi"}:
            return True
    return False


def _read_machine_id() -> tuple[str | None, str]:
    data, reason = _read_bytes("/etc/machine-id")
    if data is None:
        return None, reason
    value = data.decode("ascii", "replace").strip().lower()
    if not HEX32_RE.fullmatch(value):
        return None, "guest_machine_id_malformed"
    return value, ""


def _read_boot_id() -> tuple[str | None, str]:
    data, reason = _read_bytes("/proc/sys/kernel/random/boot_id")
    if data is None:
        return None, reason
    value = data.decode("ascii", "replace").strip().lower()
    if not UUID_RE.fullmatch(value):
        return None, "boot_id_malformed"
    return value, ""


def _read_dmi_product_uuid() -> tuple[str | None, str]:
    data, reason = _read_bytes("/sys/class/dmi/id/product_uuid")
    if data is None:
        return None, reason
    try:
        value = _canonical_uuid(data.decode("ascii", "replace"), "product_uuid", required=False)
    except CollectorRefusal:
        return None, "dmi_product_uuid_malformed"
    if value is None:
        return None, "dmi_product_uuid_malformed"
    if value == "00000000-0000-0000-0000-000000000000":
        return None, "dmi_product_uuid_unset"
    return value, ""


def _read_audit_values() -> tuple[int | None, int | None, str]:
    """Return ``(loginuid, audit_session_id, reason)``; missing values are ``None``."""
    login_uid: int | None = None
    data, login_reason = _read_bytes("/proc/self/loginuid")
    if data is not None:
        text = data.decode("ascii", "replace").strip()
        if text.isdigit():
            value = int(text)
            login_uid = None if value == 4294967295 else value
        else:
            login_reason = "audit_loginuid_malformed"
    session_id: int | None = None
    data, session_reason = _read_bytes("/proc/self/sessionid")
    if data is not None:
        text = data.decode("ascii", "replace").strip()
        if text.isdigit():
            value = int(text)
            session_id = None if value in (-1, 4294967295) else value
        else:
            session_reason = "audit_session_id_malformed"
    reason = ""
    if login_uid is None:
        reason = login_reason or "audit_loginuid_unset"
    if session_id is None:
        reason = reason or session_reason or "audit_session_id_unreadable"
    return login_uid, session_id, reason


def _effective_uid() -> int | None:
    getter = getattr(os, "getuid", None)
    if getter is None:
        return None
    try:
        return int(getter())
    except (OSError, TypeError, ValueError):
        return None


def _account_for(uid: int) -> tuple[str | None, str | None]:
    """Return ``(user, home)`` for a uid via the local account database."""
    try:
        import pwd  # Unix-only: kept inside the function for import safety.
    except ImportError:
        return None, None
    try:
        account = pwd.getpwuid(int(uid))
    except (KeyError, OSError, TypeError, ValueError):
        return None, None
    home = getattr(account, "pw_dir", "") or None
    return (getattr(account, "pw_name", "") or None), home


def _session_state_dir(home: str | None) -> str | None:
    if not isinstance(home, str) or not home.startswith("/"):
        return None
    if ".." in home.split("/"):
        return None
    return str(PurePosixPath(home) / ".local" / "state" / "herizon")


# --------------------------------------------------------------------------- #
# Content-addressed raw capture
# --------------------------------------------------------------------------- #


def _reject_symlink_ancestry(path: Path) -> None:
    current = Path(path.anchor or os.sep)
    parts = list(Path(os.path.abspath(str(path))).parts)[1:]
    for part in parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return
        except OSError:
            raise CollectorRefusal("bundle_directory_unsafe", f"cannot lstat {current}") from None
        if stat.S_ISLNK(info.st_mode):
            raise CollectorRefusal("bundle_path_component_symlink", f"{current}")


def _allowed_ref_kinds(label: str) -> Tuple[str, ...]:
    """Which evidence kinds a reference may carry, by where it sits in the bundle.

    ``boot_receipt`` is reserved for ``identity.later_boots[i].raw_ref`` (the only reference
    the host joiner accepts it on); every other position stays inside the host's event
    vocabulary, :data:`EVENT_EVIDENCE_KINDS`.
    """
    return EVIDENCE_KINDS if label.startswith("identity.later_boots[") else EVENT_EVIDENCE_KINDS


def _validate_ref_shape(ref: object, label: str,
                        allowed_kinds: Tuple[str, ...] = EVIDENCE_KINDS) -> dict[str, object]:
    if not isinstance(ref, dict):
        raise CollectorRefusal("evidence_ref_malformed", f"{label}: not an object")
    if set(ref) != {"kind", "sha256", "bytes", "path"}:
        raise CollectorRefusal("evidence_ref_malformed", f"{label}: keys must be kind/sha256/bytes/path")
    kind, digest, size, path = ref["kind"], ref["sha256"], ref["bytes"], ref["path"]
    if kind not in allowed_kinds:
        raise CollectorRefusal("evidence_ref_kind_unsupported", f"{label}: {kind!r}")
    if not isinstance(digest, str) or not HEX64_RE.fullmatch(digest):
        raise CollectorRefusal("evidence_ref_sha256_invalid", f"{label}")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise CollectorRefusal("evidence_ref_bytes_invalid", f"{label}")
    if not isinstance(path, str) or "\\" in path or not path.startswith(f"{RAW_DIRNAME}/"):
        raise CollectorRefusal("evidence_ref_path_unsafe", f"{label}: {path!r}")
    pure = PurePosixPath(path)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise CollectorRefusal("evidence_ref_path_unsafe", f"{label}: {path!r}")
    if pure.parts != (RAW_DIRNAME, f"{digest}.bin"):
        raise CollectorRefusal("evidence_ref_not_content_addressed", f"{label}: {path!r}")
    return ref


def _verify_raw_file(root: Path, ref: dict[str, object]) -> None:
    rel = str(ref["path"])
    path = root / PurePosixPath(rel)
    _reject_symlink_ancestry(path)
    try:
        info = path.lstat()
    except OSError:
        raise CollectorRefusal("raw_file_missing", f"{rel} is not present in {root}") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise CollectorRefusal("raw_file_not_regular", rel)
    if info.st_size != ref["bytes"]:
        raise CollectorRefusal("raw_file_size_mismatch", rel)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    if digest.hexdigest() != ref["sha256"]:
        raise CollectorRefusal("raw_file_digest_mismatch", rel)


def capture_raw(bundle_dir: object, data: bytes, kind: str = "log") -> dict[str, object]:
    """Write ``data`` content-addressed under ``<bundle_dir>/raw/`` and return its ref.

    The file is written exclusively, flushed and ``fsync``-ed, then re-opened and
    its digest and length re-verified before the ref is returned. The returned
    ``path`` is always relative, starts with ``raw/``, and never names a symlink.
    """
    if isinstance(bundle_dir, Path):
        root = bundle_dir
    elif isinstance(bundle_dir, str):
        root = Path(bundle_dir)
    else:
        raise CollectorRefusal("bundle_directory_unsafe", "bundle_dir must be a path or str")
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("capture_raw requires bytes")
    payload = bytes(data)
    if kind not in EVIDENCE_KINDS:
        raise CollectorRefusal("evidence_ref_kind_unsupported", str(kind))
    if any(part == ".." for part in root.parts):
        raise CollectorRefusal("bundle_directory_unsafe",
                               f"{root}: a bundle directory may not walk out with '..'")
    if len(payload) > MAX_RAW_BYTES:
        raise CollectorRefusal("raw_capture_too_large", f"{len(payload)} bytes")
    digest = hashlib.sha256(payload).hexdigest()
    raw_dir = root / RAW_DIRNAME
    _reject_symlink_ancestry(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    target = raw_dir / f"{digest}.bin"
    ref: dict[str, object] = {"kind": kind, "sha256": digest, "bytes": len(payload),
                              "path": f"{RAW_DIRNAME}/{digest}.bin"}
    if target.exists():
        _verify_raw_file(root, ref)
        return _validate_ref_shape(ref, "capture_raw")
    try:
        with target.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        _verify_raw_file(root, ref)
        return _validate_ref_shape(ref, "capture_raw")
    except OSError as exc:
        raise CollectorRefusal("raw_write_failed", f"{target}: {type(exc).__name__}: {exc}") from None
    try:
        _verify_raw_file(root, ref)
    except CollectorRefusal:
        try:
            target.unlink()
        except OSError:
            pass
        raise
    return _validate_ref_shape(ref, "capture_raw")


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #


def _canonical_text(value: object, label: str, maximum: int = 512) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ValueError(f"{label} must be bounded non-empty text")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"{label} must not contain control characters")
    return value


def _validate_reason(reason: object) -> str:
    if not isinstance(reason, str) or not REASON_RE.fullmatch(reason):
        raise ValueError("reason must be a lower_snake token")
    return reason


def _validate_status(status: object) -> str:
    if isinstance(status, str) and status not in CLOSED_STATUSES:
        raise ValueError(f"status outside the closed vocabulary: {status!r}")
    if status not in CLOSED_STATUSES:
        raise ValueError("status must be one of the three closed collector statuses")
    return status


def _validate_ref_field(ref: object, label: str) -> dict[str, object] | None:
    """Validate an event ``stdout_ref``/``stderr_ref``: only the host's event kinds fit here."""
    if ref is None:
        return None
    return _validate_ref_shape(ref, label, allowed_kinds=EVENT_EVIDENCE_KINDS)


def not_checked(case_id: str, reason: str, manual: bool = False,
                argv: Sequence[str] | None = None) -> dict[str, object]:
    """A closed-vocabulary ``NOT_CHECKED`` event for a case that yields no evidence."""
    return record_event(_canonical_text(case_id, "case_id"),
                        list(argv) if argv is not None else [],
                        STATUS_NOT_CHECKED, _validate_reason(reason), manual=bool(manual))


def record_event(case_id: str, argv: Sequence[str] | None = None,
                 status: str = STATUS_NOT_CHECKED, reason: str | None = None, *,
                 event_id: str | None = None, sequence: int | None = None,
                 started_monotonic_ns: int | None = None,
                 ended_monotonic_ns: int | None = None,
                 exit_code: int | None = None, manual: bool = False,
                 stdout_ref: dict[str, object] | None = None,
                 stderr_ref: dict[str, object] | None = None) -> dict[str, object]:
    """Build exactly one contract-shaped evidence event; never adjudicate it."""
    # argv is checked first: an event may only name a registered probe, and that
    # must be the failure a caller hears about before anything else.
    argv_list = [str(part) for part in (argv or [])]
    resolved = probe_for_argv(argv_list)
    if argv_list and resolved is None:
        raise ValueError("argv does not resolve to a single registered probe in the allowlist")
    if any(part != part.strip() or not part for part in argv_list):
        raise ValueError("argv probe name elements must be non-empty and unpadded")
    case_id = _canonical_text(case_id, "case_id")
    status = _validate_status(status)
    if reason is None:
        raise ValueError("reason is required: a lower_snake token explaining the status")
    reason = _validate_reason(reason)
    if status in (STATUS_COLLECTED_NOT_ADJUDICATED, STATUS_OBSERVED_FAIL) and resolved is None:
        raise ValueError(f"{status} requires a registered probe argv")
    manual = bool(manual)
    if manual and status != STATUS_NOT_CHECKED:
        raise ValueError("a manual step cannot carry captured evidence")
    if status == STATUS_NOT_CHECKED and exit_code is not None:
        raise ValueError("NOT_CHECKED means the probe produced no adjudicable exit code")
    if exit_code is not None and (not isinstance(exit_code, int) or isinstance(exit_code, bool)):
        raise ValueError("exit_code must be an int or None")
    if resolved is not None and list(PROBES[resolved]["argv"]) != argv_list:  # type: ignore[arg-type]
        raise ValueError("argv must equal the registered argv for the probe")
    if status == STATUS_OBSERVED_FAIL and exit_code is None and stdout_ref is None:
        raise ValueError("OBSERVED_FAIL requires a non-zero exit code or captured output bytes")
    if started_monotonic_ns is not None or ended_monotonic_ns is not None:
        if not isinstance(started_monotonic_ns, int) or not isinstance(ended_monotonic_ns, int):
            raise ValueError("monotonic timestamps must both be present ints")
        if isinstance(started_monotonic_ns, bool) or isinstance(ended_monotonic_ns, bool):
            raise ValueError("monotonic timestamps must be ints")
        if ended_monotonic_ns < started_monotonic_ns:
            raise ValueError("ended_monotonic_ns precedes started_monotonic_ns")
    if sequence is not None and (not isinstance(sequence, int) or isinstance(sequence, bool)
                                 or sequence < 0):
        raise ValueError("sequence must be a non-negative int")
    if event_id is not None:
        event_id = _canonical_text(event_id, "event_id", maximum=128)
    return {
        "event_id": event_id,
        "case_id": case_id,
        "sequence": sequence,
        "started_monotonic_ns": started_monotonic_ns,
        "ended_monotonic_ns": ended_monotonic_ns,
        "argv": argv_list,
        "exit_code": exit_code,
        "status": status,
        "reason": reason,
        "manual": manual,
        "stdout_ref": _validate_ref_field(stdout_ref, "stdout_ref"),
        "stderr_ref": _validate_ref_field(stderr_ref, "stderr_ref"),
    }


def normalize_event(event: object, index: int) -> dict[str, object]:
    """Re-validate one event and fill ``event_id``/``sequence`` when absent."""
    if not isinstance(event, dict) or set(event) != set(EVENT_FIELDS):
        raise ValueError(f"event {index} must carry exactly the 12 contract fields")
    payload = dict(event)
    case_id = _canonical_text(payload["case_id"], "case_id")
    status = _validate_status(payload["status"])
    reason = _validate_reason(payload["reason"])
    argv_list = [str(part) for part in (payload["argv"] or [])]
    if probe_for_argv(argv_list) is None and argv_list:
        raise ValueError(f"event {index}: argv is not a registered probe")
    if status != STATUS_NOT_CHECKED and not argv_list:
        raise ValueError(f"event {index}: {status} requires the executed argv")
    started, ended = payload["started_monotonic_ns"], payload["ended_monotonic_ns"]
    if started is not None or ended is not None:
        if not isinstance(started, int) or not isinstance(ended, int) or ended < started:
            raise ValueError(f"event {index}: monotonic timestamps are inconsistent")
    sequence = payload["sequence"]
    if sequence is None:
        sequence = int(index)
    elif not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0:
        raise ValueError(f"event {index}: sequence must be a non-negative int")
    event_id = payload["event_id"]
    if event_id is None:
        event_id = f"evt-{_uuid.uuid4().hex[:16]}"
    else:
        event_id = _canonical_text(event_id, "event_id", maximum=128)
    manual = payload["manual"]
    if not isinstance(manual, bool):
        raise ValueError(f"event {index}: manual must be a bool")
    if manual and status != STATUS_NOT_CHECKED:
        raise ValueError(f"event {index}: a manual step cannot carry captured evidence")
    for field in ("stdout_ref", "stderr_ref"):
        payload[field] = _validate_ref_field(payload[field], f"event {index} {field}")
    exit_code = payload["exit_code"]
    if exit_code is not None and (not isinstance(exit_code, int) or isinstance(exit_code, bool)):
        raise ValueError(f"event {index}: exit_code must be an int or None")
    return {
        "event_id": event_id, "case_id": case_id, "sequence": int(sequence),
        "started_monotonic_ns": started, "ended_monotonic_ns": ended,
        "argv": argv_list, "exit_code": exit_code, "status": status, "reason": reason,
        "manual": manual, "stdout_ref": payload["stdout_ref"], "stderr_ref": payload["stderr_ref"],
    }


# --------------------------------------------------------------------------- #
# Probe execution
# --------------------------------------------------------------------------- #


def _capture_stream_ref(bundle_dir: Path, payload: bytes | None, kind: str,
                        ref_field: str) -> dict[str, object] | None:
    if payload is None or payload == b"":
        return None
    if len(payload) > MAX_RAW_BYTES:
        # Returning no ref with an over-size marker is what the caller records; the
        # hard refusal stays as the last line of defence for direct API users.
        raise CollectorRefusal(REASON_RAW_TOO_LARGE, f"{ref_field} exceeds {MAX_RAW_BYTES} bytes")
    return capture_raw(bundle_dir, payload, kind)


def _over_streams_size(*payloads: bytes | None) -> bool:
    return any(payload is not None and len(payload) > MAX_RAW_BYTES for payload in payloads)


def run_probe(name: str, bundle_dir: object) -> dict[str, object]:
    """Execute one registered probe (or record why it cannot run) as one event."""
    probe = _require_probe(name)
    root = bundle_dir if isinstance(bundle_dir, Path) else Path(str(bundle_dir))
    case_id = str(probe["case_id"])
    argv_list = [str(part) for part in probe["argv"]]  # type: ignore[union-attr]
    started = _monotonic_ns()

    state = str(probe["state"])
    if state == PROBE_STATE_MANUAL:
        return not_checked(case_id, str(probe["reason"]), manual=True)
    if state == PROBE_STATE_NOT_IMPLEMENTED:
        return not_checked(case_id, str(probe["reason"]), manual=False)

    kind = str(probe["kind"])
    evidence_kind = str(probe["evidence_kind"])
    if kind in (PROBE_READ_FILE, PROBE_READ_DIR):
        path = probe["path"]
        if kind == PROBE_READ_DIR and path is None:
            home = _SESSION_CONTEXT.get("session_home")
            path = _session_state_dir(home if isinstance(home, str) else None)
            if path is None:
                return not_checked(case_id, REASON_SESSION_HOME_UNRESOLVED, manual=False,
                                   argv=argv_list)
        data, reason = _read_bytes(str(path)) if kind == PROBE_READ_FILE else _list_dir_names(str(path))
        ended = _monotonic_ns()
        if data is None:
            return record_event(case_id, argv_list, STATUS_NOT_CHECKED,
                                reason or REASON_PROBE_INPUT_UNREADABLE,
                                started_monotonic_ns=started, ended_monotonic_ns=ended)
        if _over_streams_size(data):
            return not_checked(case_id, REASON_RAW_TOO_LARGE, manual=False, argv=argv_list)
        stdout_ref = _capture_stream_ref(root, data, evidence_kind, "stdout")
        return record_event(case_id, argv_list, STATUS_COLLECTED_NOT_ADJUDICATED,
                            REASON_RAW_CAPTURED, started_monotonic_ns=started,
                            ended_monotonic_ns=ended, exit_code=0, stdout_ref=stdout_ref)

    command = probe.get("command")
    if kind != PROBE_COMMAND or not isinstance(command, list):
        return not_checked(case_id, REASON_PROBE_NOT_IMPLEMENTED, manual=False, argv=argv_list)
    if not sys.platform.startswith("linux"):
        return not_checked(case_id, REASON_PROBE_NOT_OBSERVABLE, manual=False, argv=argv_list)
    try:
        completed = subprocess.run(list(command), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   shell=False, timeout=int(probe["timeout_seconds"]))
    except FileNotFoundError:
        return not_checked(case_id, REASON_PROBE_EXECUTABLE_ABSENT, manual=False,
                           argv=argv_list)
    except subprocess.TimeoutExpired:
        return not_checked(case_id, REASON_PROBE_TIMEOUT, manual=False, argv=argv_list)
    except (OSError, subprocess.SubprocessError):
        return not_checked(case_id, REASON_PROBE_EXECUTION_ERROR, manual=False, argv=argv_list)
    ended = _monotonic_ns()
    if _over_streams_size(completed.stdout, completed.stderr):
        return not_checked(case_id, REASON_RAW_TOO_LARGE, manual=False, argv=argv_list)
    stdout_ref = _capture_stream_ref(root, completed.stdout, evidence_kind, "stdout")
    stderr_ref = _capture_stream_ref(root, completed.stderr, "log", "stderr")
    exit_code = int(completed.returncode)
    if exit_code == 0:
        status, reason = STATUS_COLLECTED_NOT_ADJUDICATED, REASON_RAW_CAPTURED
    else:
        status, reason = STATUS_OBSERVED_FAIL, REASON_PROBE_EXIT_NONZERO
    return record_event(case_id, argv_list, status, reason, started_monotonic_ns=started,
                        ended_monotonic_ns=ended, exit_code=exit_code, stdout_ref=stdout_ref,
                        stderr_ref=stderr_ref)


# --------------------------------------------------------------------------- #
# Identity
# --------------------------------------------------------------------------- #

#: The contract's identity keys per section (contract section 2). ``missing_fields``
#: is derived from this so an absent fact is stated instead of guessed.
_IDENTITY_CONTRACT_KEYS: dict[str, tuple[str, ...]] = {
    "candidate": ("release_version", "source_manifest_sha256", "iso_sha256", "iso_size_bytes"),
    "firmware": ("cohort", "efi_system_partition_observed"),
    "vm": ("host_machine_guid", "vm_name"),
    "install": ("guest_machine_id", "guest_install_id"),
    "disk": ("root_vdi_uuid", "data_vdi_uuid"),
    "boot": ("boot_id", "kernel_release"),
    "session": ("login_uid", "user", "home", "audit_session_id"),
}


def _bounded_text(value: object, maximum: int = 256) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= maximum
            and not any(ord(char) < 32 or ord(char) == 127 for char in value))


def validate_later_boot_record(record: object, label: str) -> dict[str, object]:
    """Shape-check one ``identity.later_boots`` element; a claim is never accepted.

    ``iso_detached_observed`` and ``disk_only_boot_observed`` may only be null here: they
    are host-side and console observations, so an in-guest collector that reported them
    would be inventing them from configuration or a launch status. The pending root step is
    recorded instead by the manual probes as ``NOT_CHECKED``.
    """
    if not isinstance(record, dict):
        raise ValueError(f"{label}: later boot record must be an object")
    if set(record) != set(LATER_BOOT_FIELDS):
        raise ValueError(f"{label}: later boot record must carry exactly "
                         + "/".join(LATER_BOOT_FIELDS))
    boot_id = record["boot_id"]
    if not isinstance(boot_id, str) or not UUID_RE.fullmatch(boot_id):
        raise ValueError(f"{label}: boot_id must be a canonical UUID")
    if record["kernel_release"] is not None and not _bounded_text(record["kernel_release"]):
        raise ValueError(f"{label}: kernel_release must be bounded text or null")
    for field in ("iso_detached_observed", "disk_only_boot_observed"):
        if record[field] is not None:
            raise ValueError(f"{label}: {field} is not observable from inside the guest")
    stamp = record["recorded_at_utc"]
    if not isinstance(stamp, str) or not UTC_STAMP_RE.fullmatch(stamp):
        raise ValueError(f"{label}: recorded_at_utc must be YYYY-MM-DDTHH:MM:SSZ")
    ref = _validate_ref_shape(record["raw_ref"], f"{label}.raw_ref")
    # The host's later-boot rule accepts exactly one shape here: a non-empty ``boot_receipt``
    # that re-hashes to the bytes bound under ``raw/``. Anything else is refused at the source
    # rather than written out for the host to reject the whole bundle over.
    if ref["kind"] != LATER_BOOT_EVIDENCE_KIND:
        raise ValueError(f"{label}: raw_ref kind must be {LATER_BOOT_EVIDENCE_KIND}, "
                         f"not {ref['kind']!r}")
    if ref["bytes"] <= 0:
        raise ValueError(f"{label}: raw_ref must bind bytes captured on this boot")
    return dict(record)


def _read_prior_boot(prior_dir: object, current_machine_id: object,
                     current_boot_id: object) -> dict[str, object]:
    """Read the first installed boot out of an already-written bundle of THIS install.

    A later boot must be provably a different boot of the same install: the earlier bundle's
    captured machine-id has to match what this boot reports, and its boot_id has to differ.
    The earlier bundle is only ever read - bundles are immutable once written.
    """
    root = Path(str(prior_dir))
    document_path = root / "bundle.json"
    _reject_symlink_ancestry(document_path)
    try:
        document = json.loads(document_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CollectorRefusal("prior_bundle_unreadable",
                               f"{document_path}: {type(exc).__name__}") from None
    if not isinstance(document, dict) or document.get("schema") != BUNDLE_SCHEMA:
        raise CollectorRefusal("prior_bundle_schema_unexpected", str(root))
    identity = document.get("identity")
    if not isinstance(identity, dict):
        raise CollectorRefusal("prior_bundle_identity_missing", str(root))
    boot = identity.get("boot")
    install = identity.get("install")
    if not isinstance(boot, dict) or not isinstance(install, dict):
        raise CollectorRefusal("prior_bundle_identity_missing", str(root))
    prior_boot_id = boot.get("boot_id")
    if not isinstance(prior_boot_id, str) or not UUID_RE.fullmatch(prior_boot_id):
        raise CollectorRefusal("prior_bundle_boot_id_unusable", str(root))
    prior_machine_id = install.get("guest_machine_id")
    if isinstance(prior_machine_id, str) and isinstance(current_machine_id, str) \
            and prior_machine_id != current_machine_id:
        raise CollectorRefusal("later_boot_install_identity_mismatch",
                               "the prior bundle belongs to a different install")
    seen_boot_ids = {prior_boot_id}
    for earlier in identity.get("later_boots", []) or []:
        if isinstance(earlier, dict) and isinstance(earlier.get("boot_id"), str):
            seen_boot_ids.add(earlier["boot_id"])
    if isinstance(current_boot_id, str) and current_boot_id in seen_boot_ids:
        raise CollectorRefusal("later_boot_identity_unchanged",
                               "this boot reports a boot_id the prior bundle already recorded"
                               " - an aborted recording or recovery boot does not count")
    kernel_release = boot.get("kernel_release")
    return {
        "boot_id": prior_boot_id,
        "kernel_release": kernel_release if isinstance(kernel_release, str) else None,
        "prior_bundle_id": document.get("bundle_id"),
    }


#: Fixed capture order for one later-boot record. The payload is the verbatim file bytes in
#: this order, each separated by a single newline, so any reviewer can re-derive the digest:
#: boot id, kernel release, kernel command line, mount table, installed marker. These are
#: the bytes a disk-only / non-overlay boot is finally judged from - this collector only
#: captures them, it never interprets them into a claim.
_LATER_BOOT_SOURCES: Tuple[str, ...] = (
    "/proc/sys/kernel/random/boot_id",
    "/proc/sys/kernel/osrelease",
    "/proc/cmdline",
    "/proc/self/mountinfo",
    GUEST_INSTALLED_MARKER,
)


def _later_boot_record(bundle_dir: Path, boot_id: object, kernel_release: object,
                       stamp: str) -> dict[str, object] | None:
    """One later-boot record whose every field comes from bytes captured on THIS boot.

    ``raw_ref`` binds the verbatim bytes of :data:`_LATER_BOOT_SOURCES` in that fixed order,
    newline separated. The boot id must appear in its own file bytes or no record is made.
    ``iso_detached_observed`` and ``disk_only_boot_observed`` stay null: ISO detach is a host
    setting and a disk-only boot is a console fact, and neither is ever inferred here from
    configuration or a launch status.
    """
    if not isinstance(boot_id, str) or not UUID_RE.fullmatch(boot_id):
        return None
    chunks: list[bytes] = []
    boot_bytes: bytes | None = None
    for source in _LATER_BOOT_SOURCES:
        data, _reason = _read_bytes(source)
        if data is None:
            continue
        if source == "/proc/sys/kernel/random/boot_id":
            boot_bytes = data
        chunks.append(data.rstrip(b"\n"))
    if boot_bytes is None or boot_id not in boot_bytes.decode("ascii", "replace"):
        return None
    payload = b"\n".join(chunks)
    if len(payload) > MAX_RAW_BYTES:
        return None
    return {
        "boot_id": boot_id,
        "kernel_release": kernel_release if isinstance(kernel_release, str) else None,
        "iso_detached_observed": None,
        "disk_only_boot_observed": None,
        "recorded_at_utc": stamp,
        "raw_ref": capture_raw(bundle_dir, payload, LATER_BOOT_EVIDENCE_KIND),
    }


def _observe_identity(args: argparse.Namespace) -> dict[str, dict[str, object]]:
    """Take every guest-observable identity reading, without writing anything."""
    machine_id, machine_reason = _read_machine_id()
    boot_id, boot_reason = _read_boot_id()
    kernel_release = _kernel_release()
    efi_present = _efi_firmware_present()
    esp_observed = _efi_system_partition_observed()
    dmi_uuid, dmi_reason = _read_dmi_product_uuid()
    login_uid, audit_session_id, audit_reason = _read_audit_values()
    effective_uid = _effective_uid()
    _SESSION_CONTEXT.clear()
    _SESSION_CONTEXT["audit_session_id"] = audit_session_id
    _SESSION_CONTEXT["login_uid"] = login_uid
    _SESSION_CONTEXT["effective_uid"] = effective_uid

    declared_login_uid = getattr(args, "session_uid", None)
    resolved_login_uid: int | None = None
    login_source = "absent"
    login_reason = ""
    if declared_login_uid is not None and login_uid is not None and declared_login_uid != login_uid:
        raise CollectorRefusal("login_uid_ambiguous",
                               f"declared {declared_login_uid} vs audit {login_uid}")
    resolved_login_uid = declared_login_uid if declared_login_uid is not None else login_uid
    login_source = "root_declared" if declared_login_uid is not None else (
        "audit_loginuid" if login_uid is not None else "absent")
    if resolved_login_uid is None and effective_uid is not None and login_uid is None:
        # Recording the effective uid is an observation of this process, not a
        # guess about another session; the source field says so explicitly.
        resolved_login_uid = effective_uid
        login_source = "collector_effective_uid"
        login_reason = audit_reason or "audit_loginuid_unset"
    user_name: str | None = None
    home_dir: str | None = None
    if resolved_login_uid is not None:
        user_name, home_dir = _account_for(resolved_login_uid)
    _SESSION_CONTEXT["session_home"] = home_dir

    candidate_release = _clean_text(getattr(args, "candidate_release_version", None), 128)
    candidate_manifest = _canonical_hex64(getattr(args, "candidate_source_manifest_sha256", None),
                                          "candidate_source_manifest_sha256", required=False)
    candidate_iso = _canonical_hex64(getattr(args, "candidate_iso_sha256", None),
                                     "candidate_iso_sha256", required=False)
    candidate_size = getattr(args, "candidate_iso_size_bytes", None)
    if candidate_size is not None and (not isinstance(candidate_size, int)
                                       or isinstance(candidate_size, bool)
                                       or candidate_size <= 0):
        raise CollectorRefusal("candidate_iso_size_bytes_malformed", str(candidate_size))

    declared_guid = _canonical_uuid(getattr(args, "vm_host_machine_guid", None),
                                    "vm_host_machine_guid", required=False)
    if declared_guid is not None and dmi_uuid is not None and declared_guid != dmi_uuid:
        raise CollectorRefusal("host_machine_guid_ambiguous",
                               f"declared {declared_guid} vs observed {dmi_uuid}")
    host_guid = dmi_uuid if dmi_uuid is not None else declared_guid
    guid_source = ("dmi_product_uuid_observed" if dmi_uuid is not None else
                   ("root_declared" if declared_guid is not None else "absent"))
    if host_guid is None:
        guid_reason = dmi_reason or "vm_host_machine_guid_not_provided"
    else:
        guid_reason = ""

    cohort = getattr(args, "cohort", None)
    observed_cohort = None
    if efi_present is True:
        observed_cohort = "uefi"
    elif efi_present is False:
        observed_cohort = "bios"

    identity: dict[str, dict[str, object]] = {
        "candidate": {
            "release_version": candidate_release,
            "source_manifest_sha256": candidate_manifest,
            "iso_sha256": candidate_iso,
            "iso_size_bytes": candidate_size,
            "source": "root_declared" if (candidate_release or candidate_manifest
                                          or candidate_iso or candidate_size) else "absent",
            "absent_reason": None if (candidate_release or candidate_manifest or candidate_iso
                                      or candidate_size) else "candidate_identity_not_provided",
        },
        "firmware": {
            "cohort": cohort,
            "efi_system_partition_observed": esp_observed if esp_observed is not None else None,
            "efi_directory_observed": efi_present,
            "observed_cohort": observed_cohort,
            "source": "declared_and_observed" if observed_cohort else "declared_only",
            "absent_reason": None if esp_observed is not None else "efi_system_partition_unobservable",
        },
        "vm": {
            "host_machine_guid": host_guid,
            "vm_name": _clean_text(getattr(args, "vm_name", None), 128),
            "host_machine_guid_source": guid_source,
            "source": ("observed" if guid_source == "dmi_product_uuid_observed" else
                       ("root_declared" if guid_source == "root_declared" else "absent")),
            "absent_reason": None if host_guid else guid_reason,
            "vm_name_absent_reason": None if getattr(args, "vm_name", None) else
            "vm_name_not_observable_from_guest",
        },
        "install": {
            "guest_machine_id": machine_id,
            "guest_install_id": _derive_guest_install_id(machine_id) if machine_id else None,
            "source": "observed" if machine_id else "absent",
            "absent_reason": None if machine_id else (machine_reason or
                                                      "guest_machine_id_unobservable"),
        },
        "disk": {
            "root_vdi_uuid": _canonical_uuid(getattr(args, "root_vdi_uuid", None),
                                             "root_vdi_uuid", required=False),
            "data_vdi_uuid": _canonical_uuid(getattr(args, "data_vdi_uuid", None),
                                             "data_vdi_uuid", required=False),
            "source": "root_declared" if (getattr(args, "root_vdi_uuid", None)
                                          or getattr(args, "data_vdi_uuid", None)) else "absent",
            "absent_reason": "host_vdi_uuid_not_provided_by_root",
        },
        "boot": {
            "boot_id": boot_id,
            "kernel_release": kernel_release,
            "source": "observed" if boot_id else "absent",
            "absent_reason": None if boot_id else (boot_reason or "boot_id_unobservable"),
        },
        "session": {
            "login_uid": resolved_login_uid,
            "user": user_name,
            "home": home_dir,
            "audit_session_id": audit_session_id,
            "source": login_source,
            "absent_reason": login_reason or (None if resolved_login_uid is not None else
                                              "session_login_uid_unresolved"),
            "audit_session_absent_reason": None if audit_session_id is not None else
            (audit_reason or "audit_session_id_unobservable"),
        },
    }

    # identity.later_boots (amended contract section 2). A bundle may only carry the boot it
    # is running on, so this is empty unless root declares this boot to be one of the later
    # ISO-detached boots AND an earlier bundle of the same install proves it is distinct.
    prior_dir = getattr(args, "prior_bundle", None)
    if prior_dir is not None and not getattr(args, "later_boot", False):
        raise CollectorRefusal("prior_bundle_requires_later_boot",
                               "--prior-bundle only applies with --later-boot")
    if getattr(args, "later_boot", False):
        if prior_dir is None:
            raise CollectorRefusal("later_boot_prior_bundle_missing",
                                   "--later-boot needs --prior-bundle: a later boot must be "
                                   "provably distinct from the first installed boot")
        prior = _read_prior_boot(prior_dir, machine_id, boot_id)
        first = identity["boot"]
        # Keep what THIS boot actually reported: it becomes the later-boot record, while
        # identity.boot keeps the first installed boot, per the amended contract.
        first["observed_boot_id"] = boot_id
        first["observed_kernel_release"] = kernel_release
        first["boot_id"] = prior["boot_id"]
        first["kernel_release"] = prior["kernel_release"]
        first["source"] = "prior_bundle_captured_bytes"
        first["absent_reason"] = None if prior["kernel_release"] else "kernel_release_absent"
        first["prior_bundle_id"] = prior["prior_bundle_id"]
        first["raw_ref_absent_reason"] = "first_boot_bytes_not_captured_on_later_boot"
    for section, keys in _IDENTITY_CONTRACT_KEYS.items():
        identity[section]["missing_fields"] = sorted(key for key in keys
                                                     if identity[section].get(key) is None)
    identity["later_boots"] = []
    return identity


def collect_later_boot(bundle_dir: Path, identity: dict[str, dict[str, object]],
                       created_at_utc: str) -> list[dict[str, object]]:
    """Capture the ``identity.later_boots`` record for this boot, or none at all."""
    boot = identity.get("boot", {})
    if boot.get("source") != "prior_bundle_captured_bytes":
        return []
    record = _later_boot_record(bundle_dir, boot.get("observed_boot_id"),
                                boot.get("observed_kernel_release"), created_at_utc)
    if record is None:
        return []
    return [validate_later_boot_record(record, "identity.later_boots[0]")]


def _derive_guest_install_id(machine_id: str) -> str:
    """Domain-separated digest of the observed machine-id; a stable install label."""
    material = b"herizon.installed-acceptance.guest-install.v1|" + machine_id.encode("ascii")
    return hashlib.sha256(material).hexdigest()


def _clean_text(value: object, maximum: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise CollectorRefusal("identity_value_malformed", str(type(value).__name__))
    text = value.strip()
    if not text or len(text) > maximum or any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise CollectorRefusal("identity_value_malformed", text[:64])
    return text


def _canonical_hex64(value: object, label: str, *, required: bool) -> str | None:
    if value is None:
        if required:
            raise CollectorRefusal("expected_value_malformed", label)
        return None
    if not isinstance(value, str) or not HEX64_RE.fullmatch(value.strip().lower()):
        raise CollectorRefusal("expected_value_malformed", f"{label}: {str(value)[:80]}")
    return value.strip().lower()


def _canonical_uuid(value: object, label: str, *, required: bool) -> str | None:
    if value is None:
        if required:
            raise CollectorRefusal("expected_value_malformed", label)
        return None
    text = str(value).strip().strip("{}").lower()
    if re.fullmatch(r"[0-9a-f]{32}", text):
        text = "-".join((text[0:8], text[8:12], text[12:16], text[16:20], text[20:32]))
    if not UUID_RE.fullmatch(text):
        raise CollectorRefusal("expected_value_malformed", f"{label}: {str(value)[:80]}")
    return text


_EXPECTATIONS: Tuple[Tuple[str, str, str, str], ...] = (
    ("expect_release_version", "candidate", "release_version", "text"),
    ("expect_source_manifest_sha256", "candidate", "source_manifest_sha256", "hex64"),
    ("expect_iso_sha256", "candidate", "iso_sha256", "hex64"),
    ("expect_host_machine_guid", "vm", "host_machine_guid", "uuid"),
    ("expect_vm_name", "vm", "vm_name", "text_ci"),
    ("expect_guest_machine_id", "install", "guest_machine_id", "hex32"),
    ("expect_boot_id", "boot", "boot_id", "uuid"),
    ("expect_root_vdi_uuid", "disk", "root_vdi_uuid", "uuid"),
    ("expect_data_vdi_uuid", "disk", "data_vdi_uuid", "uuid"),
    ("expect_session_uid", "session", "login_uid", "int"),
    ("expect_user", "session", "user", "text"),
    ("expect_home", "session", "home", "text"),
)


def _normalize_expected(mode: str, value: object, label: str) -> object:
    if mode == "hex64":
        return _canonical_hex64(value, label, required=True)
    if mode == "hex32":
        text = str(value).strip().lower()
        if not HEX32_RE.fullmatch(text):
            raise CollectorRefusal("expected_value_malformed", label)
        return text
    if mode == "uuid":
        return _canonical_uuid(value, label, required=True)
    if mode == "int":
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            raise CollectorRefusal("expected_value_malformed", label) from None
        if number < 0 or number > 65534:
            raise CollectorRefusal("expected_value_malformed", label)
        return number
    text_value = _clean_text(value, 512)
    if text_value is None:
        raise CollectorRefusal("expected_value_malformed", label)
    return text_value.lower() if mode == "text_ci" else text_value


def _observed_for(section: str, key: str, identity: dict[str, dict[str, object]]) -> object:
    value = identity.get(section, {}).get(key)
    if value is None:
        return None
    if isinstance(value, str) and key in {"user", "home", "vm_name", "release_version"}:
        return value.lower() if key in {"vm_name"} else value
    return value


def enforce_identity(args: argparse.Namespace, identity: dict[str, dict[str, object]]) -> list[str]:
    """Refuse on any expected/observed mismatch, ambiguity or unverifiable expectation.

    Enforcement is unconditional: an ``--expect-*`` flag whose subject the guest cannot
    observe is an ambiguity about which install this bundle belongs to, so it aborts too
    - whatever provenance was declared. Provenance never relaxes an identity rule; it only
    says how truthful the bundle is, and the host refuses anything but ``guest-live``.
    """
    warnings: list[str] = []
    firmware = identity.get("firmware", {})
    observed_cohort = firmware.get("observed_cohort")
    if observed_cohort is not None and observed_cohort != firmware.get("cohort"):
        raise CollectorRefusal("firmware_cohort_mismatch",
                               f"declared {firmware.get('cohort')} observed {observed_cohort}")
    for dest, section, key, mode in _EXPECTATIONS:
        raw = getattr(args, dest, None)
        if raw is None:
            continue
        wanted = _normalize_expected(mode, raw, dest.replace("expect_", ""))
        actual = _observed_for(section, key, identity)
        if mode == "uuid":
            actual = _canonical_uuid(actual, key, required=False) if isinstance(actual, str) else None
        elif mode == "hex64":
            actual = actual if isinstance(actual, str) else None
        elif mode == "int":
            actual = actual if isinstance(actual, int) and not isinstance(actual, bool) else None
        elif mode == "text_ci":
            actual = actual.lower() if isinstance(actual, str) else None
        else:
            actual = actual if isinstance(actual, str) else None
        if actual is None:
            raise CollectorRefusal(f"{key}_not_observed",
                                   f"--{dest.replace('_', '-')} cannot be verified in this guest")
        if actual != wanted:
            raise CollectorRefusal(f"{key}_mismatch", f"expected {wanted!r} observed {actual!r}")
    return warnings


def attach_identity_raw(bundle_dir: Path, identity: dict[str, dict[str, object]]) -> None:
    """Bind each identity section to the raw bytes it was derived from, where any."""
    sources = (
        ("install", "/etc/machine-id"),
        ("boot", "/proc/sys/kernel/random/boot_id"),
        ("firmware", "/proc/self/mountinfo"),
        ("session", "/proc/self/loginuid"),
    )
    for section, path in sources:
        if section == "boot" and identity["boot"].get("source") == "prior_bundle_captured_bytes":
            # identity.boot describes the FIRST installed boot on a later-boot bundle; the
            # bytes captured here belong to this later boot and are bound to its record.
            continue
        data, _reason = _read_bytes(path)
        if data is None:
            continue
        ref = capture_raw(bundle_dir, data, "measurement")
        identity[section]["raw_ref"] = ref
        identity[section]["sha256"] = ref["sha256"]
        identity[section]["derived_from"] = path
    dmi_data, _reason = _read_bytes("/sys/class/dmi/id/product_uuid")
    if dmi_data is not None:
        ref = capture_raw(bundle_dir, dmi_data, "measurement")
        identity["vm"]["raw_ref"] = ref
        identity["vm"]["sha256"] = ref["sha256"]
        identity["vm"]["derived_from"] = "/sys/class/dmi/id/product_uuid"


# --------------------------------------------------------------------------- #
# Bundle assembly
# --------------------------------------------------------------------------- #


def build_bundle(cohort: str, identity: dict[str, dict[str, object]],
                 events: Sequence[dict[str, object]], provenance: str,
                 created_at_utc: str | None = None,
                 bundle_id: str | None = None) -> dict[str, object]:
    """Assemble and self-check one contract bundle. Nothing here adjudicates anything."""
    if cohort not in COHORTS:
        raise ValueError(f"cohort must be one of {COHORTS}")
    if provenance not in PROVENANCES:
        raise ValueError(f"provenance must be one of {PROVENANCES}")
    if not isinstance(identity, dict):
        raise ValueError("identity must be an object")
    missing = [section for section in IDENTITY_SECTIONS if not isinstance(identity.get(section), dict)]
    if missing:
        raise ValueError(f"identity sections missing or not objects: {', '.join(missing)}")
    extra = sorted(set(identity) - set(IDENTITY_SECTIONS) - {"later_boots"})
    if extra:
        raise ValueError(f"identity sections not permitted by the contract: {', '.join(extra)}")
    later_boots = identity.get("later_boots", [])
    if not isinstance(later_boots, list):
        raise ValueError("identity.later_boots must be a list")
    validated_boots: list[dict[str, object]] = []
    seen_boot_ids: set[str] = set()
    first_boot_id = identity.get("boot", {}).get("boot_id")
    for index, record in enumerate(later_boots):
        payload = validate_later_boot_record(record, f"identity.later_boots[{index}]")
        if payload["boot_id"] == first_boot_id:
            raise ValueError("identity.later_boots entries must differ from identity.boot")
        if payload["boot_id"] in seen_boot_ids:
            raise ValueError(f"duplicate later boot_id {payload['boot_id']}")
        seen_boot_ids.add(str(payload["boot_id"]))
        validated_boots.append(payload)
    if len(events) > MAX_EVENTS:
        raise ValueError("too many events for one bundle")
    normalized: list[dict[str, object]] = []
    seen_ids: set[str] = set()
    for index, event in enumerate(events, start=1):
        payload = normalize_event(event, index)
        if payload["event_id"] in seen_ids:
            raise ValueError(f"duplicate event_id {payload['event_id']}")
        seen_ids.add(str(payload["event_id"]))
        normalized.append(payload)
    stamp = created_at_utc or _utc_now_stamp()
    if not isinstance(stamp, str) or not UTC_STAMP_RE.fullmatch(stamp):
        raise ValueError("created_at_utc must be YYYY-MM-DDTHH:MM:SSZ")
    identifier = bundle_id or _uuid.uuid4().hex
    if not isinstance(identifier, str) or not BUNDLE_ID_RE.fullmatch(identifier):
        raise ValueError("bundle_id must be 32 hex characters")
    identity_copy: dict[str, dict[str, object]] = {}
    for section in IDENTITY_SECTIONS:
        facts = json.loads(json.dumps(identity[section], sort_keys=True))
        if "raw_ref" in facts:
            # An identity section's own raw_ref is a measurement-class capture; boot_receipt is
            # reserved below for identity.later_boots[].raw_ref.
            _validate_ref_shape(facts["raw_ref"], f"identity.{section}.raw_ref",
                                allowed_kinds=EVENT_EVIDENCE_KINDS)
            if "sha256" not in facts:
                raise ValueError(f"identity.{section} raw_ref requires a matching sha256")
        identity_copy[section] = facts
    identity_copy["later_boots"] = validated_boots
    bundle: dict[str, object] = {
        "schema": BUNDLE_SCHEMA,
        "bundle_id": identifier,
        "created_at_utc": stamp,
        "cohort": cohort,
        "provenance": provenance,
        "identity": identity_copy,
        "events": normalized,
    }
    serialized = json.dumps(bundle, sort_keys=True)
    if "herizon.assistance.acceptance" in serialized:
        raise ValueError("collector bundles must never carry the acceptance.v2 schema")
    used_statuses = {str(event["status"]) for event in normalized}
    outside = sorted(used_statuses - CLOSED_STATUSES)
    if outside:
        raise ValueError(f"status outside the closed vocabulary: {', '.join(outside)}")
    return bundle


def iter_refs(bundle: dict[str, object]) -> Iterable[tuple[str, dict[str, object]]]:
    """Yield every raw reference in a bundle with a label for error messages."""
    identity = bundle.get("identity")
    if isinstance(identity, dict):
        for section, facts in identity.items():
            if section == "later_boots":
                if isinstance(facts, list):
                    for index, record in enumerate(facts):
                        if isinstance(record, dict) and isinstance(record.get("raw_ref"), dict):
                            yield (f"identity.later_boots[{index}].raw_ref", record["raw_ref"])
                continue
            if isinstance(facts, dict) and isinstance(facts.get("raw_ref"), dict):
                yield f"identity.{section}.raw_ref", facts["raw_ref"]
    events = bundle.get("events")
    if isinstance(events, list):
        for index, event in enumerate(events, start=1):
            if not isinstance(event, dict):
                continue
            for field in ("stdout_ref", "stderr_ref"):
                if isinstance(event.get(field), dict):
                    yield f"event {index}.{field}", event[field]


def ensure_raw_dir(bundle_dir: Path) -> Path:
    """Create ``<bundle_dir>/raw/`` refusing any symlinked component."""
    raw_dir = bundle_dir / RAW_DIRNAME
    _reject_symlink_ancestry(raw_dir)
    try:
        raw_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CollectorRefusal("bundle_directory_unsafe",
                               f"{raw_dir}: {type(exc).__name__}: {exc}") from None
    if raw_dir.is_symlink() or not raw_dir.is_dir():
        raise CollectorRefusal("bundle_directory_unsafe", str(raw_dir))
    return raw_dir


def write_bundle(out_dir: object, bundle: dict[str, object]) -> Path:
    """Verify every reference on disk, then write ``<out_dir>/bundle.json`` exclusively."""
    root = out_dir if isinstance(out_dir, Path) else Path(str(out_dir))
    _reject_symlink_ancestry(root)
    if root.exists() and not root.is_dir():
        raise CollectorRefusal("bundle_directory_unsafe", f"{root} is not a directory")
    target = root / "bundle.json"
    if target.exists():
        # Bundles are immutable once written: every later boot is a NEW bundle directory
        # with its own bundle_id, never an edit of an evidence bundle already on disk.
        raise CollectorRefusal("bundle_immutable_conflict", str(target))
    schema = bundle.get("schema") if isinstance(bundle, dict) else None
    if schema != BUNDLE_SCHEMA:
        raise CollectorRefusal("bundle_schema_unexpected", str(schema))
    for section in IDENTITY_SECTIONS:
        if not isinstance(bundle.get("identity", {}).get(section), dict):
            raise CollectorRefusal("bundle_identity_incomplete", section)
    if not isinstance(bundle.get("identity", {}).get("later_boots", []), list):
        raise CollectorRefusal("bundle_later_boots_invalid")
    for index, record in enumerate(bundle.get("identity", {}).get("later_boots", [])):
        try:
            validate_later_boot_record(record, f"identity.later_boots[{index}]")
        except ValueError as invalid:
            raise CollectorRefusal("bundle_later_boots_invalid", str(invalid)) from None
    if bundle.get("provenance") not in PROVENANCES:
        raise CollectorRefusal("bundle_provenance_missing", str(bundle.get("provenance")))
    if bundle.get("cohort") not in COHORTS:
        raise CollectorRefusal("bundle_cohort_invalid", str(bundle.get("cohort")))
    events = bundle.get("events")
    if not isinstance(events, list) or not events:
        raise CollectorRefusal("bundle_events_missing")
    raw_dir = ensure_raw_dir(root)
    for label, ref in iter_refs(bundle):
        # Re-check the kind against what this position in the bundle is allowed to carry,
        # then re-hash the bytes: a reference is only worth what its own bytes confirm.
        _validate_ref_shape(ref, label, allowed_kinds=_allowed_ref_kinds(label))
        _verify_raw_file(root, ref)
    payload = json.dumps(bundle, sort_keys=True, indent=2, ensure_ascii=True).encode("utf-8") + b"\n"
    digest = hashlib.sha256(payload).hexdigest()
    if not raw_dir.is_dir():
        raise CollectorRefusal("raw_directory_missing", str(raw_dir))
    try:
        with target.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as exc:
        raise CollectorRefusal("bundle_write_failed", f"{target}: {type(exc).__name__}: {exc}") from None
    try:
        with target.open("rb") as stream:
            written = stream.read()
    except OSError:
        raise CollectorRefusal("bundle_verify_failed", "cannot re-open bundle.json") from None
    if hashlib.sha256(written).hexdigest() != digest or written != payload:
        try:
            target.unlink()
        except OSError:
            pass
        raise CollectorRefusal("bundle_verify_failed", "bundle.json digest mismatch")
    return target


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="collect_installed_acceptance.py",
        description="Bounded guest-side identity and raw-evidence collector. Captures only; "
                    "never adjudicates, never writes PASS, never emits acceptance.v2.",
    )

    def _error(message: str) -> None:  # keep every abort on one refusal path
        raise CollectorRefusal("usage_error", message)

    parser.error = _error  # type: ignore[method-assign]
    parser.add_argument("--out-dir", help="bundle directory to write bundle.json and raw/ into")
    parser.add_argument("--cohort", choices=COHORTS, help="firmware cohort of this install")
    parser.add_argument("--expect-iso-sha256", dest="expect_iso_sha256",
                        help="refuse unless the candidate ISO digest matches")
    parser.add_argument("--expect-source-manifest-sha256", dest="expect_source_manifest_sha256",
                        help="refuse unless the candidate source manifest digest matches")
    parser.add_argument("--expect-host-machine-guid", dest="expect_host_machine_guid",
                        help="refuse unless the observed VM machine GUID matches")
    parser.add_argument("--expect-vm-name", dest="expect_vm_name",
                        help="refuse unless the declared VM name matches")
    parser.add_argument("--expect-release-version", dest="expect_release_version")
    parser.add_argument("--expect-guest-machine-id", dest="expect_guest_machine_id")
    parser.add_argument("--expect-boot-id", dest="expect_boot_id")
    parser.add_argument("--expect-root-vdi-uuid", dest="expect_root_vdi_uuid")
    parser.add_argument("--expect-data-vdi-uuid", dest="expect_data_vdi_uuid")
    parser.add_argument("--expect-session-uid", dest="expect_session_uid")
    parser.add_argument("--expect-user", dest="expect_user")
    parser.add_argument("--expect-home", dest="expect_home")
    parser.add_argument("--candidate-release-version", dest="candidate_release_version")
    parser.add_argument("--candidate-source-manifest-sha256", dest="candidate_source_manifest_sha256")
    parser.add_argument("--candidate-iso-sha256", dest="candidate_iso_sha256")
    parser.add_argument("--candidate-iso-size-bytes", dest="candidate_iso_size_bytes", type=int)
    parser.add_argument("--vm-host-machine-guid", dest="vm_host_machine_guid",
                        help="host-side machine GUID declared by root; cross-checked against the "
                             "observed DMI product UUID when readable")
    parser.add_argument("--vm-name", dest="vm_name",
                        help="VM name supplied by root: not observable from inside the guest")
    parser.add_argument("--root-vdi-uuid", dest="root_vdi_uuid")
    parser.add_argument("--data-vdi-uuid", dest="data_vdi_uuid")
    parser.add_argument("--session-uid", dest="session_uid", type=int,
                        help="login UID the operator is asserting for this session")
    parser.add_argument("--probe", action="append", dest="probes", metavar="NAME",
                        help="restrict collection to this registered probe (repeatable)")
    parser.add_argument("--list-probes", action="store_true", dest="list_probes",
                        help="print the probe registry and exit 0 without writing anything")
    parser.add_argument("--provenance", choices=PROVENANCES,
                        help="declare how this bundle came to exist; a bundle not produced in a "
                             "real installed guest must be synthetic-test or fixture")
    parser.add_argument("--self-test", action="store_true", dest="self_test",
                        help="run the collector against this machine only; forces provenance "
                             "synthetic-test and never claims guest behaviour")
    parser.add_argument("--created-at-utc", dest="created_at_utc")
    parser.add_argument("--bundle-id", dest="bundle_id")
    parser.add_argument("--later-boot", action="store_true", dest="later_boot",
                        help="declare that THIS run is one of the later graceful ISO-detached "
                             "boots: identity.boot then keeps the first installed boot, read "
                             "from --prior-bundle, and this boot is recorded in "
                             "identity.later_boots from bytes captured now")
    parser.add_argument("--prior-bundle", dest="prior_bundle", metavar="DIR",
                        help="an already-written bundle directory of this same install (read "
                             "only; bundles are never edited)")
    return parser


def _resolve_provenance(args: argparse.Namespace, identity: dict[str, dict[str, object]]) -> str:
    """Truthful provenance. A bundle not produced in a real guest is never ``guest-live``."""
    declared = args.provenance
    if args.self_test:
        if declared in ("guest-live",):
            raise CollectorRefusal("provenance_claim_unsupported",
                                   "--self-test cannot claim a real guest")
        return "synthetic-test"
    if declared in NON_GUEST_PROVENANCES or declared == "root-manual":
        return str(declared)
    marker_data, _reason = _read_bytes(GUEST_INSTALLED_MARKER)
    real_guest = (sys.platform.startswith("linux") and marker_data is not None
                  and identity["install"].get("guest_machine_id") is not None
                  and identity["boot"].get("boot_id") is not None)
    if declared == "guest-live":
        if not real_guest:
            raise CollectorRefusal("provenance_claim_unsupported",
                                   "guest-live requires an installed marker, machine-id and boot-id")
        return "guest-live"
    if real_guest:
        return "guest-live"
    raise CollectorRefusal("provenance_not_established",
                           "this host is not a real installed guest; pass --provenance "
                           "synthetic-test|fixture|root-manual or --self-test")


def _plan_probe_names(args: argparse.Namespace) -> list[str]:
    requested = list(args.probes or [])
    if not requested:
        return list_probes()
    unknown = sorted(name for name in requested if name not in PROBES)
    if unknown:
        raise CollectorRefusal("unknown_probe_requested", ", ".join(unknown))
    duplicates = sorted({name for name in requested if requested.count(name) > 1})
    if duplicates:
        raise CollectorRefusal("duplicate_probe_requested", ", ".join(duplicates))
    return sorted(requested)


def unlisted_action_event(case_id: str, action: str | None = None) -> dict[str, object]:
    """Record an action that is not in :data:`PROBES`: never executed, always ``NOT_CHECKED``.

    An unlisted action has no argv (nothing ran) and carries reason
    ``probe_not_implemented``. ``action`` is accepted only so a caller can name
    what it asked for; it is never turned into a command.
    """
    del action  # recorded nowhere: an unlisted action is not executed and not smuggled into argv
    return not_checked(case_id, REASON_PROBE_NOT_IMPLEMENTED, manual=False)


def collect_events(bundle_dir: Path, args: argparse.Namespace) -> list[dict[str, object]]:
    """Run the planned probes and guarantee each unreconciled case states its blocker.

    A blocked case's probes still capture raw bytes (that is what the guest has); what
    is guaranteed on top is the pinned ``NOT_CHECKED`` blocker statement plus its
    reason detail, and neither is ever duplicated. The detail normally arrives from the
    registered ``expected-version-baseline-source`` probe; anything missing from the
    plan is appended here, blocker first, so the pinned token leads the case's rows.
    """
    planned = _plan_probe_names(args)
    events: list[dict[str, object]] = []
    for name in planned:
        events.append(run_probe(name, bundle_dir))
    planned_cases = {str(PROBES[name]["case_id"]) for name in planned}
    statement_cases = sorted(planned_cases & set(BLOCKED_CASES)) if args.probes \
        else sorted(BLOCKED_CASES)
    for case_id in statement_cases:
        already = {str(event["reason"]) for event in events if event["case_id"] == case_id}
        for reason in BLOCKED_CASES[case_id]:
            if reason in already:
                continue
            events.append(not_checked(case_id, reason, manual=False))
    return events


def _field(value: object) -> str:
    """One TSV-safe field: no tabs, no newlines, no bare control characters."""
    text = str(value)
    return text.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def _print_probes(stream: Any) -> None:
    stream.write("# probe\tstate\tobservable\tcase_id\treason\treads\targv\tfixed_command\n")
    for name in list_probes():
        probe = PROBES[name]
        reason = "-" if probe["state"] == PROBE_STATE_IMPLEMENTED else probe["reason"]
        command = probe.get("command")
        stream.write("\t".join((
            _field(name), _field(probe["state"]), _field(str(probe["observable"]).lower()),
            _field(probe["case_id"]), _field(reason), _field(probe["reads"]),
            _field(" ".join(str(part) for part in probe["argv"])),
            _field(" ".join(str(part) for part in command) if command else "-"),
        )) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
        if args.list_probes:
            _print_probes(sys.stdout)
            return 0
        if not args.out_dir or not args.cohort:
            raise CollectorRefusal("required_arguments_missing",
                                   "--out-dir and --cohort are required unless --list-probes")
        if args.session_uid is not None and not (0 <= args.session_uid <= 65534):
            raise CollectorRefusal("session_uid_malformed", str(args.session_uid))
        if args.candidate_iso_size_bytes is not None and args.candidate_iso_size_bytes <= 0:
            raise CollectorRefusal("candidate_iso_size_bytes_malformed",
                                   str(args.candidate_iso_size_bytes))
        for dest in ("expect_session_uid",):
            value = getattr(args, dest, None)
            if value is not None and not str(value).strip().isdigit():
                raise CollectorRefusal("expected_value_malformed", dest)
        # Identity enforcement happens before any byte is written, so a refusal
        # can never leave a partial bundle behind.
        identity = _observe_identity(args)
        provenance = _resolve_provenance(args, identity)
        warnings = enforce_identity(args, identity)
        if identity["session"].get("login_uid") == 0 and args.session_uid is None:
            warnings.append("session_login_uid_is_root_console")
            sys.stderr.write(
                "WARNING identity.session.login_uid=0 (root console). The host treats a "
                "root-owned login_uid as an invalid session identity; pass --session-uid UID "
                "for the operator session under test.\n")
        bundle_dir = Path(str(args.out_dir))
        _reject_symlink_ancestry(bundle_dir)
        if (bundle_dir / "bundle.json").exists():
            raise CollectorRefusal("bundle_immutable_conflict", str(bundle_dir / "bundle.json"))
        bundle_dir.mkdir(parents=True, exist_ok=True)
        attach_identity_raw(bundle_dir, identity)
        # identity.later_boots is captured only when this run really is one of the later
        # ISO-detached boots of this install (see --later-boot / --prior-bundle).
        stamp = args.created_at_utc or _utc_now_stamp()
        identity["later_boots"] = collect_later_boot(bundle_dir, identity, stamp)
        events = collect_events(bundle_dir, args)
        bundle = build_bundle(args.cohort, identity, events, provenance,
                              created_at_utc=stamp, bundle_id=args.bundle_id)
        path = write_bundle(bundle_dir, bundle)
    except CollectorRefusal as refusal:
        sys.stderr.write(f"REFUSAL reason={refusal.reason} detail={refusal.detail}\n")
        return 2
    except ValueError as invalid:
        sys.stderr.write(f"REFUSAL reason=collector_input_invalid detail={invalid}\n")
        return 2
    counts: dict[str, int] = {}
    for event in bundle["events"]:  # type: ignore[union-attr]
        counts[str(event["status"])] = counts.get(str(event["status"]), 0) + 1
    summary = {
        "bundle": str(path),
        "bundle_id": bundle["bundle_id"],
        "cohort": bundle["cohort"],
        "provenance": bundle["provenance"],
        "events": len(bundle["events"]),  # type: ignore[arg-type]
        "status_counts": counts,
        "adjudication": "not_performed_by_collector",
        "warnings": warnings,
    }
    sys.stdout.write(json.dumps(summary, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
