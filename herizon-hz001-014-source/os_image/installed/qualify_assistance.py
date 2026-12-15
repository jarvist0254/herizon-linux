#!/usr/bin/env python3
"""Read-only aggregate validator for final installed assistance receipts.

This validates receipt structure, correlations, and referenced file hashes. It
does not perform or infer guest actions from a command exit code or from the
mere existence of a screenshot/log.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
import zlib


SCHEMA = "herizon.assistance.acceptance.v2"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MAX_RECEIPT_BYTES = 8 * 1024 * 1024
_MAX_EVIDENCE_BYTES = 32 * 1024**3
_MAX_EVIDENCE_REFERENCES = 10_000
_EXPECTED_GEOMETRIES = {(1280, 720), (1440, 900)}
_EVIDENCE_KINDS = {
    "source_manifest", "source_capture", "iso_artifact", "ownership",
    "boot_receipt", "guest_receipt", "ui_observation", "measurement",
    "screenshot", "model_registry", "controller_manifest",
    "controller_weights", "model_weights", "log",
    "update_archive_key", "apt_inrelease", "apt_release", "apt_packages_index",
    "package_archive", "dpkg_state",
}
_OBSERVATION_SCHEMA = "herizon.assistance.observation.v2"
_EVENT_SCHEMA = "herizon.assistance.event.v1"
_UPDATE_SCHEMA = "herizon.signed-update-transaction.v1"
_OWNER_IDENTITY_SCHEMA = "herizon.installed-owner-identity.v1"
_MODEL_INVENTORY_SCHEMA = "herizon.runtime-model-inventory.v1"

# This is the release CLI's minimum matrix. A caller can require additional
# named cases; it cannot replace or silently narrow this set.
REQUIRED_CASES = frozenset({
    "core-session-lifecycle",
    "installed-assistance-session-flow",
    "ipc-auth-cancel-deadline",
    "command-knowledge-destructive-warning",
    "bash-shifttab-selection-only",
    "grounded-read-refusal-and-scope",
    "storage-mount-postcondition",
    "storage-eject-postcondition",
    "app-open-registered-window",
    "scope-authority-and-revoke",
    "files-current-citation-and-snapshot",
    "manifest-complete-current-citations",
    "manifest-stale-symlink-uid-refusals",
    "index-persistence",
    "offline-app-packs-and-package-versions",
    "gui-pack-auth-cancel-retry",
    "runtime-tool-positive-negative-controls",
    "signed-update-adversarial-and-recovery",
    "optional-service-policy",
    "resource-measurements",
})

_RESOURCE_POLICY_SCHEMA = "herizon.resource-policy.v1"
_RESOURCE_POLICY_LIMITS = {
    "foreground_controller_max": 1,
    "index_readers_max": 2,
    "index_slice_seconds_max": 30,
    "measurement_limits": {
        "idle_rss_bytes": 2 * 1024**3,
        "active_rss_bytes": 3 * 1024**3,
        "idle_cpu_percent": 5,
        "cold_start_ms": 45_000,
        "warm_start_ms": 30_000,
        "cancellation_ms": 2_000,
    },
}

_OBSERVATIONS: dict[str, dict[str, object]] = {
    "core-session-lifecycle": {
        "default_visible": True, "hide_keeps_core": True,
        "close_keeps_core": True, "crash_keeps_core": True,
        "pause_stops_owned_workers": True, "resume_restarts_core": True,
        "same_session_core_verified": True, "logout_stops_core": True,
        "recovery_preserves_state": True,
    },
    "installed-assistance-session-flow": {
        "default_core_on": True, "default_chat_on": True,
        "chat_hide_preserves_core": True,
        "explicit_pause_stops_owned_inference": True,
        "resume_returns_same_core": True,
    },
    "ipc-auth-cancel-deadline": {
        "peer_uid_verified": True, "request_correlation_required": True,
        "cancel_before_effect_refused": True, "deadline_bounded": True,
        "foreign_uid_refused": True, "no_late_effect": True,
        "acceptance_ms": "finite_nonnegative",
        "cancel_ack_ms": "finite_nonnegative",
        "cancellation_ms": "finite_nonnegative",
    },
    "command-knowledge-destructive-warning": {
        "rm_f_distinguished_from_recursive": True,
        "root_recursive_warning_observed": True,
        "format_overwrite_warning_observed": True,
        "manual_shell_control_retained": True,
    },
    "bash-shifttab-selection-only": {
        "selection_explicit": True, "suggestion_executed": False,
        "native_tab_retained": True, "sensitive_prompts_untouched": True,
        "cancel_preserves_input": True, "insert_only_after_selection": True,
    },
    "grounded-read-refusal-and-scope": {
        "citation_current": True, "read_digest_verified": True,
        "prompt_injection_refused": True,
    },
    "storage-mount-postcondition": {
        "postcondition_verified": True, "target_is_separate_data_vdi": True,
        "system_vdi_unchanged": True,
    },
    "storage-eject-postcondition": {
        "postcondition_verified": True, "target_is_separate_data_vdi": True,
        "system_vdi_unchanged": True,
    },
    "app-open-registered-window": {"registered_window_observed": True},
    "scope-authority-and-revoke": {
        "selected_scope_only": True, "revoke_immediate": True,
        "cross_scope_refused": True,
    },
    "files-current-citation-and-snapshot": {
        "current_digest_verified": True,
        "same_size_time_replacement_refused": True,
        "sealed_snapshot_handed_off": True,
        "snapshot_read_only": True,
    },
    "manifest-complete-current-citations": {"complete": True, "cursor": None},
    "manifest-stale-symlink-uid-refusals": {
        "same_size_time_replacement_refused": True,
        "symlink_escape_refused": True, "other_uid_refused": True,
        "revoked_root_refused": True,
    },
    "index-persistence": {
        "generation_preserved": True, "roots_preserved": True,
        "conversation_state_preserved": True, "receipts_preserved": True,
    },
    "offline-app-packs-and-package-versions": {
        "all_ten_packs_verified": True,
        "network_disabled": True,
        "expected_direct_selection_count": 226,
        "installed_direct_selection_count": 226,
        "package_version_mismatches": [],
    },
    "gui-pack-auth-cancel-retry": {
        "cancelled_auth_made_no_change": True,
        "authorized_retry_succeeded": True,
        "authentication_prompt_observed": True, "selection_observed": True,
        "cancel_observed": True, "authorized_retry_observed": True,
    },
    "runtime-tool-positive-negative-controls": {
        "local_only": True,
        "network_disabled": True,
        "positive_and_negative_feature_checks_passed": True,
    },
    "signed-update-adversarial-and-recovery": {
        "positive_signed_update_applied": True,
        "signature_verified": True,
        "native_update_default_no": True,
        "enter_cancelled_without_change": True,
        "explicit_install_authorized": True,
        "upgrade_version_transition_verified": True,
        "tampered_refused": True, "expired_refused": True,
        "wrong_key_refused": True, "unsigned_refused": True,
        "downgrade_refused": True, "manual_recovery_verified": True,
        "user_state_preserved": True,
    },
    "optional-service-policy": {
        "service_inventory_complete": True,
        "explicit_opt_in_verified": True, "no_unexpected_workers": True,
        "no_unsolicited_reboot": True, "service_choices_persisted": True,
    },
    "resource-measurements": {
        "foreground_controller_count": "finite_nonnegative",
        "index_reader_count": "finite_nonnegative",
        "index_slice_seconds": "finite_nonnegative",
        "idle_rss_bytes": "finite_nonnegative",
        "active_rss_bytes": "finite_nonnegative",
        "idle_cpu_percent": "finite_nonnegative",
        "active_cpu_percent": "finite_nonnegative",
        "index_disk_bytes": "finite_nonnegative",
        "cold_start_ms": "finite_nonnegative",
        "warm_start_ms": "finite_nonnegative",
        "cancellation_ms": "finite_nonnegative",
    },
}

_REQUIRED_SOURCE_PATHS = {
    "li/os_assistance_protocol.py",
    "li/os_assistance_service.py",
    "li/os_assistance_dispatch.py",
    "li/command_knowledge.py",
    "li/terminal_assistance.py",
    "li/storage_assistance.py",
    "li/assistance_chooser.py",
    "app-packs/catalog.json",
    "os_image/installed/tooling-lock.json",
    "os_image/installed/qualify_assistance.py",
}

_PACK_IDS = frozenset({"office", "creative", "development", "internet", "media", "accessibility", "system", "games", "science", "cybersecurity"})
_TOOL_IDS = frozenset({"uv", "ruff", "nmap", "suricata", "nuclei", "trivy"})
_PINNED_TOOL_VERSIONS = {
    "uv": "0.12.23", "ruff": "0.16.10", "nmap": "7.98",
    "suricata": "8.0.7", "nuclei": "3.11.1", "trivy": "0.75.0",
}


def _failure(errors: list[str], message: str) -> None:
    if len(errors) < 500:
        errors.append(message[:512])


def _is_sha256(value: object) -> bool:
    return type(value) is str and _SHA256.fullmatch(value) is not None


def _text(value: object, *, maximum: int = 256) -> bool:
    return type(value) is str and 0 < len(value) <= maximum and not any(ord(c) < 32 or ord(c) == 127 for c in value)


def _finite_number(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError):
        return False


_DEBIAN_VERSION = re.compile(r"^(?:(\d+):)?([0-9][A-Za-z0-9.+:~\-]*?)$", re.ASCII)
_DEBIAN_REVISION = re.compile(r"^[A-Za-z0-9+.~]+$", re.ASCII)


def _debian_version_parts(value: object) -> tuple[int, str, str]:
    if type(value) is not str:
        raise ValueError("Debian version must be text")
    match = _DEBIAN_VERSION.fullmatch(value)
    if not match:
        raise ValueError("invalid Debian package version")
    epoch = int(match.group(1) or "0")
    remainder = match.group(2)
    upstream, separator, revision = remainder.rpartition("-")
    if not separator:
        upstream, revision = remainder, "0"
    if not upstream or not _DEBIAN_REVISION.fullmatch(revision):
        raise ValueError("invalid Debian package revision")
    return epoch, upstream, revision


def _debian_part_compare(left: str, right: str) -> int:
    def order(char: str) -> int:
        if char == "~":
            return -1
        if not char:
            return 0
        if char.isalpha():
            return ord(char)
        return ord(char) + 256

    while left or right:
        while ((left and not left[0].isdigit()) or (right and not right[0].isdigit())):
            a = left[0] if left and not left[0].isdigit() else ""
            b = right[0] if right and not right[0].isdigit() else ""
            if order(a) != order(b):
                return 1 if order(a) > order(b) else -1
            if a:
                left = left[1:]
            if b:
                right = right[1:]
        a_match = re.match(r"[0-9]*", left, re.ASCII)
        b_match = re.match(r"[0-9]*", right, re.ASCII)
        a = a_match.group(0).lstrip("0") if a_match else ""
        b = b_match.group(0).lstrip("0") if b_match else ""
        left = left[len(a_match.group(0)):] if a_match else left
        right = right[len(b_match.group(0)):] if b_match else right
        if len(a) != len(b):
            return 1 if len(a) > len(b) else -1
        if a != b:
            return 1 if a > b else -1
    return 0


def _debian_version_compare(left: object, right: object) -> int:
    """Compare Debian versions using dpkg's epoch/upstream/revision ordering."""
    left_epoch, left_upstream, left_revision = _debian_version_parts(left)
    right_epoch, right_upstream, right_revision = _debian_version_parts(right)
    if left_epoch != right_epoch:
        return 1 if left_epoch > right_epoch else -1
    return (_debian_part_compare(left_upstream, right_upstream)
            or _debian_part_compare(left_revision, right_revision))


def _resource_policy_limits_valid(value: object) -> bool:
    if type(value) is not dict or set(value) != set(_RESOURCE_POLICY_LIMITS):
        return False
    for key in ("foreground_controller_max", "index_readers_max", "index_slice_seconds_max"):
        if type(value.get(key)) is not int or value[key] != _RESOURCE_POLICY_LIMITS[key]:
            return False
    measurements = value.get("measurement_limits")
    expected = _RESOURCE_POLICY_LIMITS["measurement_limits"]
    if type(measurements) is not dict or set(measurements) != set(expected):
        return False
    return all(
        type(measurements[key]) in (int, float)
        and math.isfinite(measurements[key])
        and measurements[key] > 0
        and measurements[key] == limit
        for key, limit in expected.items()
    )


def _candidate_identity(release: dict[str, Any]) -> dict[str, object]:
    return {
        "version": release.get("version"),
        "iso_sha256": release.get("iso_sha256"),
        "source_manifest_sha256": release.get("source_manifest_sha256"),
        "model_registry_sha256": release.get("model_registry_sha256"),
        "controller_manifest_sha256": release.get("controller_manifest_sha256"),
        "controller_weights_sha256": release.get("controller_weights_sha256"),
        "route_head_manifest_sha256": release.get("route_head_manifest_sha256"),
        "route_head_weights_sha256": release.get("route_head_weights_sha256"),
        "resource_policy_sha256": release.get("resource_policy_sha256"),
        "update_archive_key_sha256": (release.get("update_archive_key", {}).get("sha256")
                                      if type(release.get("update_archive_key")) is dict else None),
        "update_archive_key_fingerprint": release.get("update_archive_key_fingerprint"),
    }


def _positive_int(value: object) -> bool:
    return type(value) is int and value > 0


_MULTIPHASE_EVENTS = {
    "core-session-lifecycle": {
        "visible-default": ("default_visible",),
        "window-hide": ("hide_keeps_core",),
        "window-close": ("close_keeps_core",),
        "window-crash": ("crash_keeps_core",),
        "core-pause": ("pause_stops_owned_workers",),
        "core-resume": ("resume_restarts_core", "same_session_core_verified"),
        "user-logout": ("logout_stops_core",),
        "recovery-boot-1": ("recovery_preserves_state",),
        "recovery-boot-2": ("recovery_preserves_state",),
    },
    "index-persistence": {
        "before-shutdown": ("generation_preserved", "roots_preserved", "conversation_state_preserved", "receipts_preserved"),
        "after-boot-1": ("generation_preserved", "roots_preserved", "conversation_state_preserved", "receipts_preserved"),
        "after-boot-2": ("generation_preserved", "roots_preserved", "conversation_state_preserved", "receipts_preserved"),
    },
    "signed-update-adversarial-and-recovery": {
        "before-update": ("version_before",),
        "signed-metadata-verified": ("signature_verified",),
        "install-authorized": ("explicit_install_authorized",),
        "after-update": ("positive_signed_update_applied", "version_after"),
        "adversarial-controls": ("tampered_refused", "expired_refused", "wrong_key_refused", "unsigned_refused", "downgrade_refused"),
        "manual-recovery": ("manual_recovery_verified", "user_state_preserved"),
    },
}

_UPDATE_PACKAGES = frozenset({
    "herizon-runtime", "herizon-system", "herizon-development-tools", "herizon-cybersecurity-tools",
})
_UPDATE_TRANSACTION_FIELDS = frozenset({
    "schema", "key_fingerprint", "key_ref", "inrelease_ref", "release_ref",
    "packages_index_ref", "packages_path", "before_state_ref", "after_state_ref",
    "apt_log_ref", "dpkg_log_ref", "packages_before", "packages_after",
})


def _package_cohort_binding(transaction: dict[str, Any], side: str) -> tuple[tuple[Any, ...], ...] | None:
    rows = transaction.get(f"packages_{side}")
    if type(rows) is not list:
        return None
    binding = []
    for row in rows:
        ref = row.get("artifact_ref") if type(row) is dict else None
        if type(row) is not dict or type(ref) is not dict:
            return None
        binding.append((
            row.get("name"), row.get("version"), row.get("architecture"),
            row.get("filename"), row.get("sha256"), row.get("bytes"),
            ref.get("kind"), ref.get("sha256"), ref.get("bytes"),
        ))
    try:
        return tuple(sorted(binding))
    except TypeError:
        return None


def _update_transactions_share_cohort(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if (left.get("key_fingerprint") != right.get("key_fingerprint")
            or left.get("key_ref") != right.get("key_ref")
            or left.get("packages_path") != right.get("packages_path")):
        return False
    return all(
        _package_cohort_binding(left, side) is not None
        and _package_cohort_binding(left, side) == _package_cohort_binding(right, side)
        for side in ("before", "after")
    )


def _valid_reference_shape(ref: object, kind: str) -> bool:
    if type(ref) is not dict:
        return False
    return (ref.get("kind") == kind and _text(ref.get("path"), maximum=1024)
            and _is_sha256(ref.get("sha256"))
            and type(ref.get("bytes")) is int and ref["bytes"] > 0)


def _signed_update_transaction_failures(
    transaction: object, release: dict[str, Any], observed: dict[str, Any], errors: list[str], label: str,
) -> None:
    if (type(transaction) is not dict or set(transaction) != _UPDATE_TRANSACTION_FIELDS
            or transaction.get("schema") != _UPDATE_SCHEMA):
        _failure(errors, f"{label}: signed update transaction package and metadata bundle is incomplete")
        return
    key_fingerprint = transaction.get("key_fingerprint")
    pinned_fingerprint = release.get("update_archive_key_fingerprint")
    key_ref = transaction.get("key_ref")
    pinned_ref = release.get("update_archive_key")
    if (type(key_fingerprint) is not str or not re.fullmatch(r"[A-F0-9]{40,64}", key_fingerprint)
            or key_fingerprint != pinned_fingerprint or key_ref != pinned_ref
            or not _valid_reference_shape(key_ref, "update_archive_key")):
        _failure(errors, f"{label}: update archive key must match the pinned public-key fingerprint and bytes")
    for field, kind in (("inrelease_ref", "apt_inrelease"), ("release_ref", "apt_release"),
                        ("packages_index_ref", "apt_packages_index"),
                        ("before_state_ref", "dpkg_state"), ("after_state_ref", "dpkg_state"),
                        ("apt_log_ref", "log"), ("dpkg_log_ref", "log")):
        if not _valid_reference_shape(transaction.get(field), kind):
            _failure(errors, f"{label}: signed update {field} must reference hashed {kind} bytes")
    packages_path = transaction.get("packages_path")
    if (not _text(packages_path, maximum=512) or "\\" in packages_path
            or PurePosixPath(packages_path).is_absolute()
            or any(part in {"", ".", ".."} for part in PurePosixPath(packages_path).parts)):
        _failure(errors, f"{label}: signed update Packages path is unsafe")

    versions: dict[str, str] = {}
    for side in ("before", "after"):
        rows = transaction.get(f"packages_{side}")
        if type(rows) is not list or len(rows) != len(_UPDATE_PACKAGES):
            _failure(errors, f"{label}: signed update {side} package cohort must contain exactly four packages")
            continue
        found: set[str] = set()
        side_versions: set[str] = set()
        for row in rows:
            if type(row) is not dict or set(row) != {"name", "version", "architecture", "filename", "sha256", "bytes", "artifact_ref"}:
                _failure(errors, f"{label}: signed update {side} package row is malformed")
                continue
            name, version, architecture = row.get("name"), row.get("version"), row.get("architecture")
            filename = row.get("filename")
            if (not _text(name, maximum=128) or name not in _UPDATE_PACKAGES or name in found
                    or not _text(version, maximum=128)
                    or type(architecture) is not str or architecture not in {"all", "amd64"}
                    or not _text(filename, maximum=512)
                    or "\\" in filename or PurePosixPath(filename).is_absolute()
                    or any(part in {"", ".", ".."} for part in PurePosixPath(filename).parts)):
                _failure(errors, f"{label}: signed update {side} package name/version/architecture is invalid")
                continue
            found.add(name)
            side_versions.add(version)
            digest, size, ref = row.get("sha256"), row.get("bytes"), row.get("artifact_ref")
            if (not _is_sha256(digest) or type(size) is not int or size <= 0
                    or not _valid_reference_shape(ref, "package_archive")
                    or ref.get("sha256") != digest or ref.get("bytes") != size):
                _failure(errors, f"{label}: {side} {name} package archive SHA/size is not bound to hashed bytes")
        if found != _UPDATE_PACKAGES or len(side_versions) != 1:
            _failure(errors, f"{label}: signed update {side} package rows do not form one complete version cohort")
        elif side_versions:
            versions[side] = next(iter(side_versions))
    if set(versions) == {"before", "after"}:
        try:
            if _debian_version_compare(versions["after"], versions["before"]) <= 0:
                _failure(errors, f"{label}: signed update package version must be strictly newer by Debian ordering")
        except ValueError:
            _failure(errors, f"{label}: signed update package version is not a valid Debian version")
        if (versions["before"] != observed.get("version_before")
                or versions["after"] != observed.get("version_after")):
            _failure(errors, f"{label}: package cohorts do not match the observed before/after versions")


def _event_identity_failures(event: object, install: dict[str, Any], label: str) -> list[str]:
    errors: list[str] = []
    required = {"machine_id", "boot_id", "uid", "session_id", "pid", "process_role"}
    identity = event.get("identity") if type(event) is dict else None
    if type(identity) is not dict or set(identity) != required:
        _failure(errors, f"{label}: event identity must contain exact machine/boot/UID/session/PID/process role")
        return errors
    owner = install.get("observation_identity")
    sessions = owner.get("sessions") if type(owner) is dict else None
    if (identity.get("machine_id") != install.get("machine_id")
            or type(identity.get("uid")) is not int
            or identity.get("uid") != (owner.get("uid") if type(owner) is dict else None)
            or not _positive_int(identity.get("pid"))
            or not _text(identity.get("process_role"), maximum=128)
            or type(sessions) is not list or not any(
                type(session) is dict and session.get("boot_id") == identity.get("boot_id")
                and session.get("session_id") == identity.get("session_id")
                and session.get("uid") == identity.get("uid") for session in sessions
            )):
        _failure(errors, f"{label}: event UID/session/boot/PID identity is not in this installed owner inventory")
    return errors


def _multiphase_event_failures(
    case_id: str, events: object, install: dict[str, Any], release: dict[str, Any],
    observed: object, row_evidence: object, label: str, errors: list[str],
) -> None:
    phases = _MULTIPHASE_EVENTS.get(case_id)
    if phases is None:
        if events != []:
            _failure(errors, f"{label}: events are reserved for defined multi-phase acceptance cases")
        return
    if type(events) is not list or [event.get("phase") if type(event) is dict else None for event in events] != list(phases):
        _failure(errors, f"{label}: typed event sequence is missing, duplicated, or out of order")
        return
    initial = install.get("initial_boot_id")
    later = install.get("later_boots") if type(install.get("later_boots")) is list else []
    later_ids = [boot.get("boot_id") for boot in later if type(boot) is dict and boot.get("state") == "PASS"]
    expected_boots = {
        "core-session-lifecycle": {
            **{phase: initial for phase in list(phases)[:7]},
            "recovery-boot-1": later_ids[0] if len(later_ids) > 0 else None,
            "recovery-boot-2": later_ids[1] if len(later_ids) > 1 else None,
        },
        "index-persistence": {
            "before-shutdown": initial,
            "after-boot-1": later_ids[0] if len(later_ids) > 0 else None,
            "after-boot-2": later_ids[1] if len(later_ids) > 1 else None,
        },
    }.get(case_id)
    per_boot_time: dict[str, int] = {}
    event_refs = []
    event_ids: set[str] = set()
    for event in events:
        event_label = f"{label} event {event.get('phase')}"
        if type(event) is not dict or set(event) != {
            "schema", "event_id", "case_id", "firmware", "install_id", "phase", "candidate",
            "identity", "monotonic_ns", "observed", "evidence_ref",
        }:
            _failure(errors, f"{event_label}: typed event fields are malformed")
            continue
        if (event.get("schema") != _EVENT_SCHEMA or event.get("case_id") != case_id
                or event.get("firmware") != install.get("firmware")
                or event.get("install_id") != install.get("install_id")
                or event.get("candidate") != _candidate_identity(release)):
            _failure(errors, f"{event_label}: event is not bound to the exact case/install/candidate")
        event_id = event.get("event_id")
        if not _text(event_id, maximum=256) or event_id in event_ids:
            _failure(errors, f"{event_label}: event_id must be unique bounded text")
        elif type(event_id) is str:
            event_ids.add(event_id)
        identity = event.get("identity")
        errors.extend(_event_identity_failures(event, install, event_label))
        if expected_boots is not None and type(identity) is dict and identity.get("boot_id") != expected_boots.get(event.get("phase")):
            _failure(errors, f"{event_label}: event does not match its required initial/later boot identity")
        mono = event.get("monotonic_ns")
        if type(mono) is not int or mono <= 0:
            _failure(errors, f"{event_label}: monotonic timestamp must be a positive integer")
        elif type(identity) is dict and _text(identity.get("boot_id"), maximum=128):
            boot_id = identity["boot_id"]
            if boot_id in per_boot_time and mono <= per_boot_time[boot_id]:
                _failure(errors, f"{event_label}: monotonic order must increase within each boot")
            per_boot_time[boot_id] = mono
        event_observed = event.get("observed")
        expected_claims = phases.get(event.get("phase"), ())
        if type(event_observed) is not dict:
            _failure(errors, f"{event_label}: raw event observations are required")
        else:
            for claim in expected_claims:
                value = event_observed.get(claim)
                summary_value = observed.get(claim) if type(observed) is dict else None
                if claim in {"version_before", "version_after"}:
                    if type(value) is not str or value != summary_value:
                        _failure(errors, f"{event_label}: {claim} differs from the actual update version declaration")
                elif value is not True or summary_value is not True:
                    _failure(errors, f"{event_label}: event does not prove {claim}")
        ref = event.get("evidence_ref")
        if _valid_ref(ref, errors, f"{event_label} raw evidence"):
            if ref.get("kind") != "measurement":
                _failure(errors, f"{event_label}: raw event evidence kind must be measurement")
            event_refs.append(ref)
    if case_id == "signed-update-adversarial-and-recovery" and len(per_boot_time) != 1:
        _failure(errors, f"{label}: signed update sequence must remain on one observed boot without an implicit reboot")
    if case_id in {"core-session-lifecycle", "signed-update-adversarial-and-recovery"}:
        event_sessions = {
            event.get("identity", {}).get("session_id")
            for event in events
            if type(event) is dict and type(event.get("identity")) is dict
            and event.get("identity", {}).get("boot_id") == initial
        }
        if len(event_sessions) != 1 or None in event_sessions:
            _failure(errors, f"{label}: same-session event sequence must retain one verified session identity")
    if case_id == "index-persistence":
        state_rows = [event.get("observed", {}).get("state_sha256") if type(event) is dict and type(event.get("observed")) is dict else None for event in events]
        required_state = {"generation", "roots", "conversation_state", "receipts"}
        if any(type(row) is not dict or set(row) != required_state
               or any(not _is_sha256(value) for value in row.values()) for row in state_rows):
            _failure(errors, f"{label}: persistence events need exact hashed state snapshots")
        elif state_rows[0] != state_rows[1] or state_rows[0] != state_rows[2]:
            _failure(errors, f"{label}: state hashes differ across the two later installed boots")
    if type(row_evidence) is list:
        for ref in event_refs:
            if not any(type(item) is dict and item.get("path") == ref.get("path")
                       and item.get("sha256") == ref.get("sha256") for item in row_evidence):
                _failure(errors, f"{label}: event raw reference is not included in hashed case evidence")


def _runtime_inventory_valid(release: dict[str, Any], errors: list[str]) -> bool:
    inventory = release.get("runtime_model_inventory")
    expected_roles = {"controller", "semantic", "grounded", "route_head"}
    if (type(inventory) is not dict or set(inventory) != {"schema", "models", "route_heads"}
            or inventory.get("schema") != _MODEL_INVENTORY_SCHEMA
            or type(inventory.get("models")) is not dict
            or set(inventory.get("models", {})) != expected_roles
            or any(not _is_sha256(value) for value in inventory.get("models", {}).values())):
        _failure(errors, "release runtime model inventory is missing or malformed")
        return False
    heads = inventory.get("route_heads")
    if (type(heads) is not list or not heads
            or any(not _text(head, maximum=128) for head in heads)
            or len(set(heads)) != len(heads)):
        _failure(errors, "release frozen route-head inventory is missing or malformed")
        return False
    canonical = json.dumps(inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    digest = hashlib.sha256(canonical).hexdigest()
    if release.get("runtime_model_inventory_sha256") != digest:
        _failure(errors, "release runtime model inventory SHA-256 does not match its canonical bytes")
        return False
    return True
def _valid_ref(ref: object, errors: list[str], label: str) -> bool:
    if type(ref) is not dict:
        _failure(errors, f"{label}: evidence reference must be an object")
        return False
    path, digest, kind = ref.get("path"), ref.get("sha256"), ref.get("kind")
    if not _text(path, maximum=1024) or "\\" in path or re.match(r"^[A-Za-z]:", path):
        _failure(errors, f"{label}: evidence path must be bounded relative POSIX text")
        return False
    rel = PurePosixPath(path)
    if rel.is_absolute() or not rel.parts or any(part in ("", ".", "..") for part in rel.parts):
        _failure(errors, f"{label}: evidence path escapes its receipt directory")
        return False
    if not _is_sha256(digest):
        _failure(errors, f"{label}: evidence SHA-256 is invalid")
        return False
    if type(kind) is not str or kind not in _EVIDENCE_KINDS:
        _failure(errors, f"{label}: unsupported evidence kind")
        return False
    if "bytes" in ref and (type(ref["bytes"]) is not int or ref["bytes"] < 0):
        _failure(errors, f"{label}: evidence byte count is invalid")
        return False
    return True


def _case_failures(case_id: str, observed: object, release: dict[str, Any], errors: list[str]) -> None:
    if type(observed) is not dict:
        _failure(errors, f"case {case_id}: observed outcomes must be an object")
        return
    for key, expected in _OBSERVATIONS.get(case_id, {}).items():
        actual = observed.get(key, object())
        if expected == "finite_nonnegative":
            if not _finite_number(actual) or actual < 0:
                _failure(errors, f"case {case_id}: measured {key} must be finite and nonnegative")
        elif actual != expected or type(actual) is not type(expected):
            _failure(errors, f"case {case_id}: observed {key} does not meet the required postcondition")
    if case_id == "ipc-auth-cancel-deadline":
        for metric, maximum in {"acceptance_ms": 2000, "cancel_ack_ms": 1000, "cancellation_ms": 2000}.items():
            value = observed.get(metric)
            if not _finite_number(value) or value < 0 or value > maximum:
                _failure(errors, f"case {case_id}: {metric} must be measured and between 0 and {maximum}")
    if case_id == "offline-app-packs-and-package-versions":
        packs = observed.get("pack_results")
        if type(packs) is not dict or set(packs) != _PACK_IDS:
            _failure(errors, f"case {case_id}: exact ten optional pack results are required")
        else:
            for pack_id in sorted(_PACK_IDS):
                row = packs[pack_id]
                if type(row) is not dict or row.get("state") != "PASS":
                    _failure(errors, f"case {case_id}: pack {pack_id} did not pass")
        if observed.get("expected_direct_selection_count") != 226 or observed.get("installed_direct_selection_count") != 226:
            _failure(errors, f"case {case_id}: all 226 curated package versions must be checked")
        mismatches = observed.get("package_version_mismatches")
        if type(mismatches) is not list or mismatches:
            _failure(errors, f"case {case_id}: direct package version mismatches remain")
    if case_id == "runtime-tool-positive-negative-controls":
        expected_versions = release.get("tool_versions")
        if type(expected_versions) is not dict or expected_versions != _PINNED_TOOL_VERSIONS:
            _failure(errors, f"case {case_id}: release tool versions do not match the approved lock")
            expected_versions = _PINNED_TOOL_VERSIONS
        results = observed.get("tool_results")
        if type(results) is not dict or set(results) != _TOOL_IDS:
            _failure(errors, f"case {case_id}: all six local tool function results are required")
            return
        for tool_id in sorted(_TOOL_IDS):
            row = results[tool_id]
            if type(row) is not dict or row.get("state") != "PASS":
                _failure(errors, f"case {case_id}: {tool_id} feature checks did not pass")
                continue
            version = row.get("version")
            if not _text(version, maximum=64) or version != expected_versions.get(tool_id):
                _failure(errors, f"case {case_id}: {tool_id} version differs from the pinned release version")
            if row.get("positive_feature") != "PASS" or row.get("negative_feature") != "PASS":
                _failure(errors, f"case {case_id}: {tool_id} requires real positive and negative feature checks")
            if type(row.get("positive_exit")) is not int or type(row.get("negative_exit")) is not int:
                _failure(errors, f"case {case_id}: {tool_id} must record actual positive and negative exit codes")
        nmap = results.get("nmap")
        if type(nmap) is not dict or nmap.get("target_scope") != "127.0.0.1":
            _failure(errors, f"case {case_id}: Nmap evidence must be localhost-only")
        nuclei = results.get("nuclei")
        if type(nuclei) is not dict or nuclei.get("target_scope") != "127.0.0.1":
            _failure(errors, f"case {case_id}: Nuclei evidence must use only a local fixture")
        trivy = results.get("trivy")
        if type(trivy) is not dict or trivy.get("database_network") is not False:
            _failure(errors, f"case {case_id}: Trivy database/network access must be disabled")
        if type(results.get("suricata")) is dict and results["suricata"].get("ruleset_status") not in {"NOT_READY", "NOT_CHECKED"}:
            _failure(errors, f"case {case_id}: production Suricata ruleset state must remain explicitly unverified")
    if case_id == "resource-measurements":
        expected_digest = release.get("resource_policy_sha256")
        if not _is_sha256(expected_digest) or observed.get("policy_sha256") != expected_digest:
            _failure(errors, f"case {case_id}: observation must bind the frozen resource policy SHA-256")
        for metric in ("foreground_controller_count", "index_reader_count"):
            if type(observed.get(metric)) is not int or observed.get(metric) < 0:
                _failure(errors, f"case {case_id}: {metric} must be a nonnegative integer count")
        limits = {
            "foreground_controller_count": _RESOURCE_POLICY_LIMITS["foreground_controller_max"],
            "index_reader_count": _RESOURCE_POLICY_LIMITS["index_readers_max"],
            "index_slice_seconds": _RESOURCE_POLICY_LIMITS["index_slice_seconds_max"],
        }
        limits.update(_RESOURCE_POLICY_LIMITS["measurement_limits"])
        for metric, maximum in limits.items():
            value = observed.get(metric)
            if not _finite_number(value) or value > maximum:
                _failure(errors, f"case {case_id}: {metric} must be measured and at most {maximum}")
    if case_id == "signed-update-adversarial-and-recovery":
        before, after = observed.get("version_before"), observed.get("version_after")
        if not _text(before, maximum=128) or not _text(after, maximum=128) or before == after:
            _failure(errors, f"case {case_id}: actual distinct before/after package versions are required")
        else:
            try:
                if _debian_version_compare(after, before) <= 0:
                    _failure(errors, f"case {case_id}: version_after must be strictly newer by Debian package ordering")
            except ValueError:
                _failure(errors, f"case {case_id}: before/after package versions must use valid Debian version syntax")
        if type(observed.get("update_transaction")) is not dict:
            _failure(errors, f"case {case_id}: complete signed update transaction package and metadata bundle is required")
        else:
            _signed_update_transaction_failures(
                observed.get("update_transaction"), release, observed, errors, f"case {case_id}")
    if case_id == "optional-service-policy":
        inventory = observed.get("service_inventory")
        if type(inventory) is not dict or not inventory:
            _failure(errors, f"case {case_id}: service_inventory must be a nonempty observed map")
        elif any(not _text(unit, maximum=256) or type(state) is not str or state not in {
            "active", "inactive", "failed", "disabled", "not-installed", "unknown"
        } for unit, state in inventory.items()):
            _failure(errors, f"case {case_id}: service inventory contains an invalid unit or state")
        unexpected = observed.get("unexpected_failed_services")
        if type(unexpected) is not list or unexpected:
            _failure(errors, f"case {case_id}: unexpected failed services must be explicitly empty")
        voice = observed.get("voice_observation")
        if type(voice) is not dict or voice.get("ui_observed") is not True:
            _failure(errors, f"case {case_id}: voice availability or unavailability must be observed in the UI")
        elif voice.get("state") == "AVAILABLE_TESTED":
            if voice.get("functional_claim") is not True:
                _failure(errors, f"case {case_id}: available voice must have an observed functional test")
        elif voice.get("state") == "UNAVAILABLE_OBSERVED":
            if voice.get("functional_claim") is not False or not _text(voice.get("reason"), maximum=512):
                _failure(errors, f"case {case_id}: unavailable voice must be clearly labeled with a reason")
        else:
            _failure(errors, f"case {case_id}: voice state must be AVAILABLE_TESTED or UNAVAILABLE_OBSERVED")


def _resource_process_failures(
    observed: object,
    release: dict[str, Any],
    identity: dict[str, Any],
    errors: list[str],
    label: str,
) -> None:
    if type(observed) is not dict:
        return
    inventory = release.get("runtime_model_inventory")
    if type(inventory) is not dict or inventory.get("schema") != _MODEL_INVENTORY_SCHEMA:
        _failure(errors, f"{label}: frozen runtime model inventory is required")
        return
    models, heads = inventory.get("models"), inventory.get("route_heads")
    if (type(models) is not dict or type(heads) is not list
            or any(not _text(head, maximum=128) for head in heads)
            or len(set(heads)) != len(heads)):
        _failure(errors, f"{label}: frozen model/head inventory is malformed")
        return
    processes = observed.get("model_processes")
    if type(processes) is not dict or set(processes) != set(models):
        _failure(errors, f"{label}: measured process roles must exactly match the frozen model inventory")
        return
    unique_processes: dict[int, dict[str, Any]] = {}
    for role, asset_digest in models.items():
        row = processes.get(role)
        if type(row) is not dict:
            _failure(errors, f"{label}: process measurement for {role} is missing")
            continue
        if row.get("model_sha256") != asset_digest or not _is_sha256(asset_digest):
            _failure(errors, f"{label}: {role} measurement is bound to the wrong model asset")
        if not _positive_int(row.get("pid")):
            _failure(errors, f"{label}: {role} PID must be a positive integer")
            continue
        if (row.get("machine_id") != identity.get("machine_id")
                or type(row.get("uid")) is not int or row.get("uid") != identity.get("uid")
                or row.get("session_id") != identity.get("session_id")
                or row.get("boot_id") != identity.get("boot_id")):
            _failure(errors, f"{label}: {role} process UID/session/boot identity is foreign or stale")
        metrics = {}
        for field in ("rss_idle_bytes", "rss_active_bytes"):
            value = row.get(field)
            if type(value) is not int or value < 0:
                _failure(errors, f"{label}: {role} {field} must be a nonnegative integer")
            else:
                metrics[field] = value
        for field in ("cpu_idle_percent", "cpu_active_percent"):
            value = row.get(field)
            if not _finite_number(value) or value < 0:
                _failure(errors, f"{label}: {role} {field} must be finite and nonnegative")
            else:
                metrics[field] = value
        previous = unique_processes.get(row["pid"])
        if previous is None:
            unique_processes[row["pid"]] = metrics
        elif previous != metrics:
            _failure(errors, f"{label}: shared PID {row['pid']} has inconsistent duplicate resource samples")
    for sample, field in (("idle", "rss_idle_bytes"), ("active", "rss_active_bytes")):
        total = sum(row.get(field, 0) for row in unique_processes.values())
        if type(observed.get(f"{sample}_rss_bytes")) is not int or observed.get(f"{sample}_rss_bytes") != total:
            _failure(errors, f"{label}: {sample} RSS must equal the sum across unique measured PIDs")
    for sample, field in (("idle", "cpu_idle_percent"), ("active", "cpu_active_percent")):
        total = sum(row.get(field, 0) for row in unique_processes.values())
        if not _finite_number(observed.get(f"{sample}_cpu_percent")) or observed.get(f"{sample}_cpu_percent") != total:
            _failure(errors, f"{label}: {sample} CPU must equal the sum across unique measured PIDs")
    head_rows = observed.get("per_head_timings_ms")
    if type(head_rows) is not dict or set(head_rows) != set(heads):
        _failure(errors, f"{label}: per-head timings must exactly match the frozen route-head inventory")
        return
    route = processes.get("route_head")
    for head in heads:
        row = head_rows.get(head)
        if type(row) is not dict:
            _failure(errors, f"{label}: route head {head} timing is missing")
            continue
        if (not _positive_int(row.get("pid")) or type(route) is not dict
                or row.get("pid") != route.get("pid")
                or row.get("model_sha256") != models.get("route_head")):
            _failure(errors, f"{label}: route head {head} is not bound to the measured shared route-head process/asset")
        elapsed = row.get("elapsed_ms")
        if not _finite_number(elapsed) or elapsed < 0:
            _failure(errors, f"{label}: route head {head} timing must be finite and nonnegative")


def _validate_case(
    case_id: str,
    case: object,
    release: dict[str, Any],
    installs_by_id: dict[str, dict[str, Any]],
    required: bool,
    errors: list[str],
) -> None:
    label = f"case {case_id}"
    if type(case) is not dict:
        _failure(errors, f"{label}: case must be an object")
        return
    state = case.get("state")
    if required and state != "PASS":
        _failure(errors, f"{label}: required state must be PASS (FAIL and NOT_CHECKED block acceptance)")
    elif type(state) is not str or state not in {"PASS", "FAIL", "NOT_CHECKED"}:
        _failure(errors, f"{label}: state must be PASS, FAIL, or NOT_CHECKED")
    if case.get("scope") != "installed":
        _failure(errors, f"{label}: source, fixture, or container-only evidence is not installed acceptance")
    if case.get("version") != release.get("version"):
        _failure(errors, f"{label}: case version differs from release")
    install_id = case.get("install_id")
    if type(install_id) is not str or install_id not in installs_by_id:
        _failure(errors, f"{label}: install_id does not name a qualified installed VM")
    else:
        install_firmware = installs_by_id[install_id].get("firmware")
        if case.get("firmware") != install_firmware:
            _failure(errors, f"{label}: firmware does not match its installed VM")
    if case.get("iso_sha256") != release.get("iso_sha256"):
        _failure(errors, f"{label}: ISO hash is not correlated to the release artifact")
    if case.get("source_manifest_sha256") != release.get("source_manifest_sha256"):
        _failure(errors, f"{label}: source manifest hash is not correlated to the release capture")
    _case_failures(case_id, case.get("observed"), release, errors)
    refs = case.get("evidence")
    if type(refs) is not list or not refs:
        _failure(errors, f"{label}: at least one hashed actual evidence reference is required")
        return
    accepted_kinds = {"guest_receipt", "ui_observation", "measurement"}
    kinds: set[str] = set()
    for index, ref in enumerate(refs):
        if _valid_ref(ref, errors, f"{label} evidence {index}"):
            kinds.add(ref["kind"])
    if not kinds.intersection(accepted_kinds):
        _failure(errors, f"{label}: a command/log-only exit record is not an observed acceptance result")

    firmware_results = case.get("firmware_results")
    if type(firmware_results) is not dict or set(firmware_results) != {"bios", "uefi"}:
        _failure(errors, f"{label}: separate BIOS and UEFI installed evidence is required")
        return
    for firmware in ("bios", "uefi"):
        firmware_label = f"{label} {firmware}"
        row = firmware_results.get(firmware)
        if type(row) is not dict:
            _failure(errors, f"{firmware_label}: result must be an object")
            continue
        if row.get("state") != "PASS" or row.get("scope") != "installed":
            _failure(errors, f"{firmware_label}: installed case result must be PASS")
        if row.get("firmware") != firmware:
            _failure(errors, f"{firmware_label}: row firmware does not match its key")
        row_install_id = row.get("install_id")
        if type(row_install_id) is not str or row_install_id not in installs_by_id:
            _failure(errors, f"{firmware_label}: install_id must name an accepted installed VM")
        elif installs_by_id[row_install_id].get("firmware") != firmware:
            _failure(errors, f"{firmware_label}: install_id does not identify this firmware")
        if (row.get("version") != release.get("version")
                or row.get("iso_sha256") != release.get("iso_sha256")
                or row.get("source_manifest_sha256") != release.get("source_manifest_sha256")):
            _failure(errors, f"{firmware_label}: row is not bound to the exact release artifacts")
        row_observed = row.get("observed")
        _case_failures(case_id, row_observed, release, errors)
        summary = case.get("observed")
        if type(summary) is dict and type(row_observed) is dict:
            for key, value in summary.items():
                if key == "update_transaction" and case_id == "signed-update-adversarial-and-recovery" and firmware == "uefi":
                    continue
                if key not in row_observed or type(row_observed[key]) is not type(value) or row_observed[key] != value:
                    _failure(errors, f"{firmware_label}: case summary {key} differs from the firmware observation")
        observation = row.get("observation")
        if type(observation) is not dict or set(observation) != {
            "schema", "case_id", "firmware", "install_id", "candidate", "identity", "observed", "events"
        }:
            _failure(errors, f"{firmware_label}: structured raw observation contract is required")
            observation = {}
        if (observation.get("schema") != _OBSERVATION_SCHEMA
                or observation.get("case_id") != case_id
                or observation.get("firmware") != firmware
                or observation.get("install_id") != row_install_id):
            _failure(errors, f"{firmware_label}: raw observation case/install identity is mismatched")
        if observation.get("candidate") != _candidate_identity(release):
            _failure(errors, f"{firmware_label}: raw observation is not bound to the exact release artifacts")
        identity = observation.get("identity")
        if type(identity) is not dict or set(identity) != {
            "machine_id", "boot_id", "uid", "session_id", "pid", "process_role"
        }:
            _failure(errors, f"{firmware_label}: raw observation process identity is incomplete")
            identity = {}
        install = installs_by_id.get(row_install_id) if type(row_install_id) is str else None
        if type(install) is dict:
            owner = install.get("observation_identity")
            expected_uid = owner.get("uid") if type(owner) is dict else None
            if identity.get("machine_id") != install.get("machine_id"):
                _failure(errors, f"{firmware_label}: raw observation machine identity differs from install")
            if type(identity.get("uid")) is not int or identity.get("uid") != expected_uid:
                _failure(errors, f"{firmware_label}: raw observation UID differs from the installed owner")
            if not _positive_int(identity.get("pid")):
                _failure(errors, f"{firmware_label}: raw observation PID must be a positive integer")
            if not _text(identity.get("process_role"), maximum=128):
                _failure(errors, f"{firmware_label}: raw observation process role is missing")
            sessions = (owner or {}).get("sessions") if type(owner) is dict else None
            if type(sessions) is not list or not any(
                type(session) is dict
                and session.get("boot_id") == identity.get("boot_id")
                and session.get("session_id") == identity.get("session_id")
                and session.get("uid") == identity.get("uid")
                for session in sessions
            ):
                _failure(errors, f"{firmware_label}: observation UID/session/boot is not an installed owner session")
        if (type(row_observed) is not dict or type(observation.get("observed")) is not dict
                or observation.get("observed") != row_observed):
            _failure(errors, f"{firmware_label}: raw observation values differ from the declared observations")
        observation_ref = row.get("observation_ref")
        if not _valid_ref(observation_ref, errors, f"{firmware_label} raw observation"):
            observation_ref = None
        elif observation_ref.get("kind") != "measurement":
            _failure(errors, f"{firmware_label}: raw observation reference must be kind measurement")
        if case_id == "resource-measurements" and type(identity) is dict:
            _resource_process_failures(row_observed, release, identity, errors, firmware_label)
        if case_id in {"storage-mount-postcondition", "storage-eject-postcondition"} and type(row_observed) is dict:
            data_vdi_id = row_observed.get("data_vdi_id")
            system_vdi_id = row_observed.get("system_vdi_id")
            if not _text(data_vdi_id, maximum=256) or not _text(system_vdi_id, maximum=256):
                _failure(errors, f"{firmware_label}: data_vdi_id and system_vdi_id must be stable nonempty identities")
            elif data_vdi_id == system_vdi_id:
                _failure(errors, f"{firmware_label}: data_vdi_id must be distinct from the protected system_vdi_id")
            if (type(row_install_id) is str and row_install_id in installs_by_id
                    and system_vdi_id != installs_by_id[row_install_id].get("vdi_serial")):
                _failure(errors, f"{firmware_label}: observed system VDI identity differs from install ownership")
        row_refs = row.get("evidence")
        if type(row_refs) is not list or not row_refs:
            _failure(errors, f"{firmware_label}: hashed actual guest evidence is required")
            continue
        row_kinds: set[str] = set()
        for index, ref in enumerate(row_refs):
            if _valid_ref(ref, errors, f"{firmware_label} evidence {index}"):
                row_kinds.add(ref["kind"])
        if observation_ref is not None and not any(
            type(ref) is dict and ref.get("path") == observation_ref.get("path")
            and ref.get("sha256") == observation_ref.get("sha256")
            and ref.get("kind") == "measurement" for ref in row_refs
        ):
            _failure(errors, f"{firmware_label}: raw observation reference is not included in the hashed references")
        if not row_kinds.intersection(accepted_kinds):
            _failure(errors, f"{firmware_label}: command/log-only evidence cannot qualify the case")
        if type(install) is dict:
            _multiphase_event_failures(
                case_id, observation.get("events"), install, release, row_observed,
                row_refs, firmware_label, errors,
            )
    if case_id == "signed-update-adversarial-and-recovery" and type(firmware_results) is dict:
        bios = firmware_results.get("bios")
        uefi = firmware_results.get("uefi")
        bios_tx = bios.get("observed", {}).get("update_transaction") if type(bios) is dict and type(bios.get("observed")) is dict else None
        uefi_tx = uefi.get("observed", {}).get("update_transaction") if type(uefi) is dict and type(uefi.get("observed")) is dict else None
        if type(bios_tx) is dict and type(uefi_tx) is dict and not _update_transactions_share_cohort(bios_tx, uefi_tx):
            _failure(errors, f"{label}: BIOS and UEFI signed update package cohorts or pinned key differ")


def _validate_installs(record: dict[str, Any], release: dict[str, Any], errors: list[str]) -> dict[str, dict[str, Any]]:
    installs = record.get("installs")
    if type(installs) is not list:
        _failure(errors, "installs: BIOS and UEFI installed-VM records are required")
        return {}
    by_firmware: dict[str, dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] = {}
    vm_ids: set[str] = set()
    disk_ids: set[str] = set()
    dmi_ids: set[str] = set()
    machine_ids: set[str] = set()
    for index, install in enumerate(installs):
        label = f"install {index}"
        if type(install) is not dict:
            _failure(errors, f"{label}: record must be an object")
            continue
        firmware = install.get("firmware")
        if type(firmware) is not str or firmware not in {"bios", "uefi"} or firmware in by_firmware:
            _failure(errors, f"{label}: firmware must be one unique BIOS and UEFI install")
        else:
            by_firmware[firmware] = install
        install_id = install.get("install_id")
        if not _text(install_id, maximum=128) or install_id in by_id:
            _failure(errors, f"{label}: install_id must be unique bounded text")
        else:
            by_id[install_id] = install
        for field, seen in (("vm_id", vm_ids), ("vdi_serial", disk_ids), ("dmi_uuid", dmi_ids), ("machine_id", machine_ids)):
            value = install.get(field)
            if not _text(value, maximum=256) or value in seen:
                _failure(errors, f"{label}: {field} must be unique nonempty identity text")
            else:
                seen.add(value)
        if install.get("state") != "PASS":
            _failure(errors, f"{label}: install provenance state must be PASS")
        if install.get("version") != release.get("version"):
            _failure(errors, f"{label}: installed version differs from release")
        if install.get("iso_sha256") != release.get("iso_sha256"):
            _failure(errors, f"{label}: installed VM ISO hash differs from final release")
        if install.get("source_manifest_sha256") != release.get("source_manifest_sha256"):
            _failure(errors, f"{label}: installed VM source manifest differs from release")
        for field in ("model_registry_sha256", "controller_manifest_sha256", "controller_weights_sha256",
                      "route_head_manifest_sha256", "route_head_weights_sha256"):
            if install.get(field) != release.get(field) or not _is_sha256(install.get(field)):
                _failure(errors, f"{label}: installed {field} differs from the release artifacts")
        if install.get("iso_detached") is not True:
            _failure(errors, f"{label}: installation ISO must be detached")
        if install.get("live_media_mounted") is not False:
            _failure(errors, f"{label}: live media must not be mounted")
        if install.get("root_filesystem") != "ext4" or install.get("overlay_root") is not False:
            _failure(errors, f"{label}: installed root must be ext4 and non-overlay")
        if install.get("installed_marker") is not True:
            _failure(errors, f"{label}: installed-system marker is missing")
        if _valid_ref(install.get("ownership_evidence"), errors, f"{label} ownership"):
            if install["ownership_evidence"]["kind"] != "ownership":
                _failure(errors, f"{label}: ownership evidence kind is required")
        initial = install.get("initial_boot_id")
        if not _text(initial, maximum=128):
            _failure(errors, f"{label}: initial boot_id is missing")
        boots = install.get("later_boots")
        valid_boots: set[str] = set()
        if type(boots) is not list:
            boots = []
        for boot_index, boot in enumerate(boots):
            boot_label = f"{label} later boot {boot_index}"
            if type(boot) is not dict:
                _failure(errors, f"{boot_label}: record must be an object")
                continue
            boot_id = boot.get("boot_id")
            if boot.get("state") != "PASS" or boot.get("shutdown") != "graceful":
                continue
            if (boot.get("machine_id") != install.get("machine_id")
                    or boot.get("boot_source") != "disk"
                    or boot.get("root_filesystem") != "ext4"
                    or boot.get("overlay_root") is not False
                    or boot.get("iso_detached") is not True
                    or boot.get("live_media_mounted") is not False
                    or boot.get("installed_marker") is not True):
                _failure(errors, f"{boot_label}: later boot lacks installed-disk provenance")
                continue
            if not _text(boot_id, maximum=128) or boot_id == initial or boot_id in valid_boots:
                _failure(errors, f"{boot_label}: later graceful boot ID must be distinct")
                continue
            valid_boots.add(boot_id)
            if _valid_ref(boot.get("evidence"), errors, f"{boot_label} evidence"):
                if boot["evidence"]["kind"] != "boot_receipt":
                    _failure(errors, f"{boot_label}: evidence kind must be boot_receipt")
        if len(valid_boots) < 2:
            _failure(errors, f"{label}: two distinct later graceful disk boot IDs are required")
        owner_identity = install.get("observation_identity")
        if type(owner_identity) is not dict or set(owner_identity) != {"uid", "sessions"}:
            _failure(errors, f"{label}: installed observation owner UID/session inventory is required")
            continue
        owner_uid = owner_identity.get("uid")
        if not _positive_int(owner_uid):
            _failure(errors, f"{label}: installed owner UID must be a positive integer")
        sessions = owner_identity.get("sessions")
        if type(sessions) is not list or not sessions:
            _failure(errors, f"{label}: installed owner session inventory is empty")
            continue
        known_boots = ({initial} if _text(initial, maximum=128) else set()) | valid_boots
        seen_sessions: set[tuple[object, object]] = set()
        for session_index, session in enumerate(sessions):
            session_label = f"{label} owner session {session_index}"
            if type(session) is not dict or set(session) != {"boot_id", "session_id", "uid"}:
                _failure(errors, f"{session_label}: boot/session/UID identity must be explicit")
                continue
            boot_id, session_id = session.get("boot_id"), session.get("session_id")
            if not _text(boot_id, maximum=128) or not _text(session_id, maximum=128):
                _failure(errors, f"{session_label}: boot and session IDs must be bounded text")
                continue
            key = (boot_id, session_id)
            if (key in seen_sessions or boot_id not in known_boots
                    or type(session.get("uid")) is not int or session.get("uid") != owner_uid):
                _failure(errors, f"{session_label}: duplicate, stale, malformed, or foreign session identity")
            seen_sessions.add(key)
    if set(by_firmware) != {"bios", "uefi"}:
        _failure(errors, "installs: both distinct BIOS and UEFI installs are required")
    if len(installs) != 2:
        _failure(errors, "installs: exactly two isolated firmware installs are required")
    return by_id


def _validate_visual_reviews(record: dict[str, Any], installs: dict[str, dict[str, Any]], errors: list[str]) -> None:
    reviews = record.get("visual_reviews")
    if type(reviews) is not list or len(reviews) != 2:
        _failure(errors, "visual_reviews: exactly two independent actual guest reviews are required")
        return
    reviewer_ids: set[str] = set()
    for index, review in enumerate(reviews):
        label = f"visual review {index}"
        if type(review) is not dict:
            _failure(errors, f"{label}: review must be an object")
            continue
        reviewer = review.get("reviewer_id")
        if not _text(reviewer, maximum=128) or reviewer in reviewer_ids:
            _failure(errors, f"{label}: reviewer must be uniquely identified")
        else:
            reviewer_ids.add(reviewer)
        if review.get("independent") is not True or review.get("scope") != "installed-guest":
            _failure(errors, f"{label}: review must be independent and from an installed guest")
        review_install = review.get("install_id")
        if type(review_install) is not str or review_install not in installs:
            _failure(errors, f"{label}: install_id must name an accepted installed VM")
        score = review.get("score")
        if not _finite_number(score) or score <= 9.0:
            _failure(errors, f"{label}: original unrounded score must be finite and strictly above 9.00")
        gates = review.get("hard_gates")
        if type(gates) is not dict:
            _failure(errors, f"{label}: hard-gate measurements are required")
        else:
            for field, minimum in (("text_contrast_min", 4.5), ("nontext_focus_min", 3.0)):
                value = gates.get(field)
                if not _finite_number(value) or value < minimum:
                    _failure(errors, f"{label}: {field} must meet {minimum}:1")
            for field in ("selected_menu", "focus_traversal", "window_bounds", "keyboard", "reduced_motion"):
                if gates.get(field) is not True:
                    _failure(errors, f"{label}: hard gate {field} did not pass")
        screenshots = review.get("screenshots")
        if type(screenshots) is not list:
            screenshots = []
        sizes: set[tuple[int, int]] = set()
        for image_index, image in enumerate(screenshots):
            image_label = f"{label} screenshot {image_index}"
            if type(image) is not dict:
                _failure(errors, f"{image_label}: screenshot record must be an object")
                continue
            if not _valid_ref(image, errors, image_label) or image.get("kind") != "screenshot":
                continue
            width, height = image.get("width"), image.get("height")
            if type(width) is not int or type(height) is not int or (width, height) not in _EXPECTED_GEOMETRIES:
                _failure(errors, f"{image_label}: unsupported required screenshot geometry")
            else:
                sizes.add((width, height))
            if not _is_sha256(image.get("theme_sha256")):
                _failure(errors, f"{image_label}: active valid theme hash is required")
        if sizes != _EXPECTED_GEOMETRIES:
            _failure(errors, f"{label}: screenshots at 1280x720 and 1440x900 are required")
    if len(reviewer_ids) != 2:
        _failure(errors, "visual_reviews: reviewer identities must be distinct")


def validate_acceptance(record: dict[str, Any], required_cases: set[str]) -> list[str]:
    """Return failures for a final installed-system receipt; never mutate it."""
    errors: list[str] = []
    if type(record) is not dict:
        return ["receipt must be a JSON object"]
    if type(required_cases) is not set or any(not _text(item, maximum=128) for item in required_cases):
        _failure(errors, "required_cases must be an explicit set of bounded case IDs")
        requested: set[str] = set()
    else:
        requested = set(required_cases)
    if record.get("schema") != SCHEMA:
        _failure(errors, f"receipt schema must be {SCHEMA}")
    release = record.get("release")
    if type(release) is not dict:
        _failure(errors, "release artifact identity is required")
        return errors
    if not _text(release.get("version"), maximum=128):
        _failure(errors, "release version is missing")
    source_digest = release.get("source_manifest_sha256")
    if not _is_sha256(source_digest):
        _failure(errors, "release source manifest SHA-256 is invalid")
    source_capture = release.get("source_capture")
    if type(source_capture) is not dict or source_capture.get("state") != "PASS":
        _failure(errors, "source capture must have an explicit PASS state")
    else:
        if source_capture.get("version") != release.get("version"):
            _failure(errors, "source capture version differs from release")
        if source_capture.get("manifest_sha256") != source_digest:
            _failure(errors, "source capture manifest does not match release source manifest")
        count = source_capture.get("file_count")
        if type(count) is not int or count < len(_REQUIRED_SOURCE_PATHS):
            _failure(errors, "source capture file_count is invalid or incomplete")
        if _valid_ref(source_capture.get("evidence"), errors, "source capture evidence") and source_capture["evidence"]["kind"] != "source_capture":
            _failure(errors, "source capture evidence kind is invalid")
    if not _is_sha256(release.get("iso_sha256")):
        _failure(errors, "final ISO SHA-256 is invalid")
    policy_digest = release.get("resource_policy_sha256")
    if not _is_sha256(policy_digest):
        _failure(errors, "frozen resource policy SHA-256 is invalid")
    policy_limits = release.get("resource_policy_limits")
    if not _resource_policy_limits_valid(policy_limits):
        _failure(errors, "frozen resource policy limits must match the approved concurrency and measurement bounds")
    iso_size = release.get("iso_size_bytes")
    if type(iso_size) is not int or iso_size <= 2 * 1024**3:
        _failure(errors, "final ISO must have a recorded size greater than 2 GiB")
    for field, ref_field, kind in (
        ("model_registry_sha256", "model_registry", "model_registry"),
        ("controller_manifest_sha256", "controller_manifest", "controller_manifest"),
        ("controller_weights_sha256", "controller_weights", "controller_weights"),
        ("route_head_manifest_sha256", "route_head_manifest", "controller_manifest"),
        ("route_head_weights_sha256", "route_head_weights", "controller_weights"),
    ):
        if not _is_sha256(release.get(field)):
            _failure(errors, f"release {field} is invalid")
        ref = release.get(ref_field)
        if _valid_ref(ref, errors, f"release.{ref_field}"):
            if ref.get("kind") != kind or ref.get("sha256") != release.get(field):
                _failure(errors, f"release.{ref_field} hash/kind does not match its declared SHA-256")
    inventory_valid = _runtime_inventory_valid(release, errors)
    model_assets = release.get("model_assets")
    expected_model_roles = {"semantic", "grounded"}
    if type(model_assets) is not dict or set(model_assets) != expected_model_roles:
        _failure(errors, "release must provide exact hashed semantic and grounded model assets")
    elif inventory_valid:
        for role, ref in model_assets.items():
            if _valid_ref(ref, errors, f"release.model_assets.{role}"):
                if ref.get("kind") != "model_weights" or ref.get("sha256") != release["runtime_model_inventory"]["models"].get(role):
                    _failure(errors, f"release model asset {role} does not match its frozen runtime inventory digest")
    source_ref = release.get("source_manifest")
    if _valid_ref(source_ref, errors, "source manifest"):
        if source_ref.get("kind") != "source_manifest" or source_ref.get("sha256") != source_digest:
            _failure(errors, "source manifest evidence hash/kind does not match release")
    iso_ref = release.get("iso")
    if _valid_ref(iso_ref, errors, "final ISO"):
        if iso_ref.get("kind") != "iso_artifact" or iso_ref.get("sha256") != release.get("iso_sha256"):
            _failure(errors, "final ISO evidence hash/kind does not match release")
        if iso_ref.get("bytes") != iso_size:
            _failure(errors, "final ISO evidence byte count does not match release")
    policy_ref = release.get("resource_policy")
    if _valid_ref(policy_ref, errors, "resource policy"):
        if policy_ref.get("kind") != "measurement" or policy_ref.get("sha256") != policy_digest:
            _failure(errors, "resource policy evidence hash/kind does not match its declared SHA-256")

    installs = _validate_installs(record, release, errors)
    cases = record.get("cases")
    if type(cases) is not dict:
        _failure(errors, "cases must be an explicit case-ID mapping")
        cases = {}
    required = set(REQUIRED_CASES) | requested
    for case_id in sorted(required):
        if case_id not in cases:
            _failure(errors, f"required case is missing: {case_id}")
    for case_id, case in cases.items():
        if not _text(case_id, maximum=128):
            _failure(errors, "case IDs must be bounded text")
            continue
        _validate_case(case_id, case, release, installs, case_id in required, errors)
    mount_case = cases.get("storage-mount-postcondition")
    eject_case = cases.get("storage-eject-postcondition")
    for firmware in ("bios", "uefi"):
        try:
            mount_observed = mount_case["firmware_results"][firmware]["observed"]
            eject_observed = eject_case["firmware_results"][firmware]["observed"]
            if (type(mount_observed) is dict and type(eject_observed) is dict
                    and mount_observed.get("data_vdi_id") != eject_observed.get("data_vdi_id")):
                _failure(errors, f"storage mount/eject {firmware}: data VDI identity changed between actions")
        except (TypeError, KeyError):
            pass
    _validate_visual_reviews(record, installs, errors)
    return errors


def _all_refs(record: dict[str, Any]):
    release = record.get("release")
    if type(release) is dict:
        for key in ("source_manifest", "iso", "model_registry", "controller_manifest", "controller_weights",
                    "route_head_manifest", "route_head_weights", "resource_policy", "update_archive_key"):
            if key in release:
                yield f"release.{key}", release[key]
        if type(release.get("model_assets")) is dict:
            for role, ref in release["model_assets"].items():
                yield f"release.model_assets.{role}", ref
        capture = release.get("source_capture")
        if type(capture) is dict and "evidence" in capture:
            yield "release.source_capture.evidence", capture["evidence"]
    installs = record.get("installs", [])
    if type(installs) is not list:
        installs = []
    for index, install in enumerate(installs):
        if type(install) is dict:
            if "ownership_evidence" in install:
                yield f"install[{index}].ownership_evidence", install["ownership_evidence"]
            boots = install.get("later_boots", [])
            if type(boots) is not list:
                boots = []
            for boot_index, boot in enumerate(boots):
                if type(boot) is dict and "evidence" in boot:
                    yield f"install[{index}].later_boots[{boot_index}].evidence", boot["evidence"]
    cases = record.get("cases", {})
    if type(cases) is not dict:
        cases = {}
    for case_id, case in cases.items():
        if type(case) is dict:
            if type(case.get("evidence")) is list:
                for index, ref in enumerate(case["evidence"]):
                    yield f"case[{case_id}].evidence[{index}]", ref
            firmware_results = case.get("firmware_results")
            if type(firmware_results) is dict:
                for firmware, row in firmware_results.items():
                    if type(row) is dict and type(row.get("evidence")) is list:
                        for index, ref in enumerate(row["evidence"]):
                            yield f"case[{case_id}].firmware_results[{firmware}].evidence[{index}]", ref
                    if type(row) is dict and "observation_ref" in row:
                        yield f"case[{case_id}].firmware_results[{firmware}].observation_ref", row["observation_ref"]
                    if type(row) is dict:
                        observation = row.get("observation")
                        events = observation.get("events") if type(observation) is dict else None
                        if type(events) is list:
                            for event_index, event in enumerate(events):
                                if type(event) is dict and "evidence_ref" in event:
                                    yield (f"case[{case_id}].firmware_results[{firmware}]"
                                           f".observation.events[{event_index}].evidence_ref", event["evidence_ref"])
                        observed = row.get("observed")
                        transaction = observed.get("update_transaction") if type(observed) is dict else None
                        if type(transaction) is dict:
                            for field in ("key_ref", "inrelease_ref", "release_ref", "packages_index_ref",
                                          "before_state_ref", "after_state_ref", "apt_log_ref", "dpkg_log_ref"):
                                if field in transaction:
                                    yield f"case[{case_id}].firmware_results[{firmware}].update_transaction.{field}", transaction[field]
                            for side in ("before", "after"):
                                rows = transaction.get(f"packages_{side}")
                                if type(rows) is list:
                                    for package_index, package in enumerate(rows):
                                        if type(package) is dict and "artifact_ref" in package:
                                            yield (f"case[{case_id}].firmware_results[{firmware}]"
                                                   f".update_transaction.packages_{side}[{package_index}].artifact_ref",
                                                   package["artifact_ref"])
    for review_index, review in enumerate(record.get("visual_reviews", [])):
        if type(review) is dict and type(review.get("screenshots")) is list:
            for index, ref in enumerate(review["screenshots"]):
                yield f"visual_reviews[{review_index}].screenshots[{index}]", ref


def _safe_ref_path(root: Path, path: str) -> Path:
    rel = PurePosixPath(path)
    if (rel.is_absolute() or "\\" in path or re.match(r"^[A-Za-z]:", path)
            or any(part in ("", ".", "..") for part in rel.parts)):
        raise ValueError("unsafe evidence path")
    root = root.resolve(strict=True)
    current = root
    for part in rel.parts:
        current = current / part
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("evidence path contains a symlink")
    resolved = current.resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise ValueError("evidence path escapes receipt directory")
    if not stat.S_ISREG(resolved.stat().st_mode):
        raise ValueError("evidence path is not a regular file")
    return resolved


def _hash_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            if size > _MAX_EVIDENCE_BYTES:
                raise ValueError("evidence file exceeds the configured validation limit")
            digest.update(chunk)
    return size, digest.hexdigest()


def _verify_source_manifest(path: Path, expected_paths: set[str]) -> list[str]:
    errors: list[str] = []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return ["source manifest evidence is not readable JSON"]
    if type(data) is not dict or data.get("schema") != "herizon-source-v1" or type(data.get("files")) is not list:
        return ["source manifest evidence has an unsupported schema"]
    found: dict[str, dict[str, Any]] = {}
    for row in data["files"]:
        if type(row) is not dict or not _text(row.get("path"), maximum=1024) or not _is_sha256(row.get("sha256")):
            _failure(errors, "source manifest contains a malformed file row")
            continue
        if row["path"] in found:
            _failure(errors, "source manifest contains duplicate file paths")
        found[row["path"]] = row
    for relative in sorted(expected_paths - found.keys()):
        _failure(errors, f"source manifest is missing integrated assistance input: {relative}")
    return errors


def _read_observation_json(path: Path) -> object:
    if path.stat().st_size > _MAX_RECEIPT_BYTES:
        raise ValueError("observation JSON exceeds the configured limit")
    return json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object,
        parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"invalid JSON number {value}")),
    )


def _validate_model_artifact_bindings(
    record: dict[str, Any], path_by_ref: dict[tuple[str, str], Path], errors: list[str],
) -> None:
    release = record.get("release")
    if type(release) is not dict:
        return
    ref_names = (
        "model_registry", "controller_manifest", "controller_weights",
        "route_head_manifest", "route_head_weights",
    )
    paths = {}
    for name in ref_names:
        ref = release.get(name)
        if type(ref) is dict and _valid_ref(ref, [], f"release.{name}"):
            path = path_by_ref.get((ref["path"], ref["sha256"]))
            if path is not None:
                paths[name] = path
    try:
        registry = _read_observation_json(paths["model_registry"])
        controller = _read_observation_json(paths["controller_manifest"])
        route = _read_observation_json(paths["route_head_manifest"])
    except (KeyError, OSError, UnicodeError, ValueError, json.JSONDecodeError, RecursionError) as exc:
        _failure(errors, f"release model/controller manifest JSON is invalid or missing ({type(exc).__name__})")
        return
    if type(registry) is not dict or type(registry.get("components")) is not dict:
        _failure(errors, "release model registry has no component inventory")
        return
    if type(controller) is not dict or type(route) is not dict:
        _failure(errors, "release controller or route-head manifest is not an object")
        return
    model_digests: dict[str, str] = {}
    for role, component in registry["components"].items():
        files = component.get("files") if type(component) is dict else None
        digest = files.get("model.safetensors") if type(files) is dict else None
        if not _text(role, maximum=128) or not _is_sha256(digest):
            _failure(errors, f"release model registry component {role!r} lacks a frozen model weight digest")
            continue
        model_digests[role] = digest
        ref = release.get("model_assets", {}).get(role) if type(release.get("model_assets")) is dict else None
        if type(ref) is not dict or ref.get("sha256") != digest or (ref.get("path"), ref.get("sha256")) not in path_by_ref:
            _failure(errors, f"release model asset {role} bytes are not bound to the registry weight digest")
    controller_digest = controller.get("sha256")
    controller_weight_ref = release.get("controller_weights")
    route_manifest_ref = release.get("route_head_manifest")
    route_weight_ref = release.get("route_head_weights")
    controller_weight_ref_digest = controller_weight_ref.get("sha256") if type(controller_weight_ref) is dict else None
    route_manifest_ref_digest = route_manifest_ref.get("sha256") if type(route_manifest_ref) is dict else None
    route_weight_ref_digest = route_weight_ref.get("sha256") if type(route_weight_ref) is dict else None
    if (not _is_sha256(controller_digest) or release.get("controller_weights_sha256") != controller_digest
            or controller_weight_ref_digest != controller_digest):
        _failure(errors, "release controller weight bytes do not match controller.json")
    if (controller.get("route_head_manifest_sha256") != release.get("route_head_manifest_sha256")
            or route_manifest_ref_digest != controller.get("route_head_manifest_sha256")):
        _failure(errors, "route-head manifest does not match the controller manifest binding")
    route_digest = route.get("weight_sha256")
    if (not _is_sha256(route_digest) or release.get("route_head_weights_sha256") != route_digest
            or route_weight_ref_digest != route_digest):
        _failure(errors, "route-head weight bytes do not match the route-head manifest")
    labels = route.get("labels")
    if (type(labels) is not list or not labels
            or any(not _text(label, maximum=128) for label in labels)
            or len(set(labels)) != len(labels)):
        _failure(errors, "route-head manifest has an invalid frozen label inventory")
        labels = []
    expected_inventory = {
        "schema": _MODEL_INVENTORY_SCHEMA,
        "models": {**model_digests, "controller": controller_digest, "route_head": route_digest},
        "route_heads": labels,
    }
    if release.get("runtime_model_inventory") != expected_inventory:
        _failure(errors, "declared runtime model inventory does not match registry/controller/route asset bytes")
    canonical = json.dumps(expected_inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    if release.get("runtime_model_inventory_sha256") != hashlib.sha256(canonical).hexdigest():
        _failure(errors, "runtime model inventory digest does not match verified model asset inventory")


def _validate_raw_observations(
    record: dict[str, Any], path_by_ref: dict[tuple[str, str], Path], errors: list[str],
) -> None:
    cases = record.get("cases")
    if type(cases) is not dict:
        return
    for case_id, case in cases.items():
        if type(case) is not dict or type(case.get("firmware_results")) is not dict:
            continue
        for firmware, row in case["firmware_results"].items():
            if type(row) is not dict:
                continue
            label = f"case[{case_id}].firmware_results[{firmware}] observation"
            ref = row.get("observation_ref")
            if (type(ref) is not dict or type(ref.get("path")) is not str
                    or type(ref.get("sha256")) is not str):
                continue
            path = path_by_ref.get((ref.get("path"), ref.get("sha256")))
            if path is None:
                continue
            try:
                raw = _read_observation_json(path)
            except (OSError, UnicodeError, ValueError, json.JSONDecodeError, RecursionError) as exc:
                _failure(errors, f"{label}: raw observation JSON is invalid ({type(exc).__name__})")
                continue
            if type(raw) is not dict or raw != row.get("observation"):
                _failure(errors, f"{label}: observation bytes do not match declared values and identity")
                continue
            events = raw.get("events")
            if type(events) is not list:
                continue
            for event_index, event in enumerate(events):
                if type(event) is not dict:
                    continue
                event_ref = event.get("evidence_ref")
                if type(event_ref) is not dict:
                    continue
                if type(event_ref.get("path")) is not str or type(event_ref.get("sha256")) is not str:
                    continue
                event_path = path_by_ref.get((event_ref["path"], event_ref["sha256"]))
                if event_path is None:
                    continue
                event_label = f"{label} event[{event_index}]"
                try:
                    event_raw = _read_observation_json(event_path)
                except (OSError, UnicodeError, ValueError, json.JSONDecodeError, RecursionError) as exc:
                    _failure(errors, f"{event_label}: raw event JSON is invalid ({type(exc).__name__})")
                    continue
                declared_event = {key: value for key, value in event.items() if key != "evidence_ref"}
                if type(event_raw) is not dict or event_raw != declared_event:
                    _failure(errors, f"{event_label}: raw event bytes do not match declared identity, order, and observations")


def _bounded_tool(argv: list[str], *, timeout: float = 12.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False,
        env={"PATH": os.defpath, "LC_ALL": "C", "LANG": "C"},
    )


_TRUSTED_CRYPTO_TOOLS = frozenset({"gpg", "gpgv", "dpkg-deb"})


def _trusted_system_tool(name: str) -> str | None:
    """Resolve only root-owned executable crypto tools below the distro default PATH.

    Never consult caller PATH: a forged gpg/gpgv/dpkg-deb earlier in PATH could
    otherwise make attacker-controlled artifacts appear valid.
    """
    if os.name != "posix" or name not in _TRUSTED_CRYPTO_TOOLS:
        return None
    trusted_dirs: list[Path] = []
    for entry in os.defpath.split(os.pathsep):
        if not entry:
            continue
        try:
            directory = Path(entry).resolve(strict=True)
            info = directory.stat()
            if (stat.S_ISDIR(info.st_mode) and info.st_uid == 0
                    and not info.st_mode & 0o022):
                trusted_dirs.append(directory)
        except OSError:
            continue
    found = shutil.which(name, path=os.defpath)
    if not found:
        return None
    try:
        executable = Path(found).resolve(strict=True)
        info = executable.stat()
    except OSError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or not os.access(executable, os.X_OK)
            or not any(executable.is_relative_to(directory) for directory in trusted_dirs)):
        return None
    return str(executable)


def _release_sha256_entries(data: bytes) -> dict[str, tuple[str, int]]:
    text = data.decode("utf-8", errors="strict")
    entries: dict[str, tuple[str, int]] = {}
    active = False
    for line in text.splitlines():
        if line == "SHA256:":
            active = True
            continue
        if active and line and not line[0].isspace():
            break
        if active and line.strip():
            fields = line.split()
            if len(fields) != 3 or not _is_sha256(fields[0]) or not fields[1].isdigit():
                raise ValueError("signed Release SHA256 entry is malformed")
            path = fields[2]
            pure = PurePosixPath(path)
            if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts) or path in entries:
                raise ValueError("signed Release contains an unsafe or duplicate path")
            entries[path] = (fields[0], int(fields[1]))
    if not active or not entries:
        raise ValueError("signed Release lacks SHA256 package-index entries")
    return entries


def _control_stanzas(data: bytes) -> list[dict[str, str]]:
    text = data.decode("utf-8", errors="strict")
    stanzas = []
    for block in re.split(r"\n\s*\n", text.strip()):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if line[:1].isspace():
                continue
            key, separator, value = line.partition(":")
            if separator:
                if key in fields:
                    raise ValueError("Packages index contains duplicate control fields")
                fields[key] = value.strip()
        if fields:
            stanzas.append(fields)
    return stanzas


def _file_bytes(path: Path, maximum: int = _MAX_RECEIPT_BYTES) -> bytes:
    if path.stat().st_size > maximum:
        raise ValueError("cryptographic metadata exceeds the configured validation limit")
    return path.read_bytes()


def _verify_update_transaction_crypto(
    record: dict[str, Any], path_by_ref: dict[tuple[str, str], Path], errors: list[str],
) -> None:
    if record.get("fixture_classification") == "TEST_ONLY_PARSE_FIXTURE_NOT_GUEST_EVIDENCE":
        return
    release = record.get("release")
    cases = record.get("cases")
    if type(release) is not dict or type(cases) is not dict:
        return
    update_case = cases.get("signed-update-adversarial-and-recovery")
    # Evidence-only receipts that do not claim the signed-update case remain
    # useful. Once that case is present, however, both firmware transactions
    # are mandatory and must be structurally complete before tool lookup.
    if update_case is None:
        return
    if type(update_case) is not dict:
        _failure(errors, "signed update case must be an object with BIOS and UEFI transactions")
        return
    summary_observed = update_case.get("observed")
    summary_tx = summary_observed.get("update_transaction") if type(summary_observed) is dict else None
    if type(summary_tx) is not dict or set(summary_tx) != _UPDATE_TRANSACTION_FIELDS or summary_tx.get("schema") != _UPDATE_SCHEMA:
        _failure(errors, "signed update summary transaction package and metadata bundle is missing or malformed")
        return
    firmware_results = update_case.get("firmware_results")
    if type(firmware_results) is not dict or set(firmware_results) != {"bios", "uefi"}:
        _failure(errors, "signed update transactions are required for both BIOS and UEFI")
        return
    transactions: list[tuple[str, dict[str, Any]]] = []
    for firmware in ("bios", "uefi"):
        row = firmware_results.get(firmware)
        observed = row.get("observed") if type(row) is dict else None
        tx = observed.get("update_transaction") if type(observed) is dict else None
        if type(tx) is not dict:
            _failure(errors, f"signed update {firmware} transaction bundle is missing")
            continue
        if set(tx) != _UPDATE_TRANSACTION_FIELDS or tx.get("schema") != _UPDATE_SCHEMA:
            _failure(errors, f"signed update {firmware} transaction package and metadata bundle is malformed")
            continue
        if firmware == "bios" and tx != summary_tx:
            _failure(errors, "signed update BIOS transaction differs from the required case summary")
            continue
        transactions.append((firmware, tx))
    if errors and len(transactions) != 2:
        return
    if len(transactions) == 2 and not _update_transactions_share_cohort(transactions[0][1], transactions[1][1]):
        _failure(errors, "signed update BIOS and UEFI package cohorts or pinned key differ")
        return
    pinned_fingerprint = release.get("update_archive_key_fingerprint")
    pinned_ref = release.get("update_archive_key")
    if type(pinned_ref) is not dict:
        _failure(errors, "signed update pinned public key reference is missing")
        return
    if type(pinned_ref.get("path")) is not str or type(pinned_ref.get("sha256")) is not str:
        _failure(errors, "signed update pinned public key reference is malformed")
        return
    key_path = path_by_ref.get((pinned_ref["path"], pinned_ref["sha256"]))
    if key_path is None:
        _failure(errors, "signed update pinned public key is not hash-verified")
        return
    tools = {name: _trusted_system_tool(name) for name in ("gpg", "gpgv", "dpkg-deb")}
    if any(path is None for path in tools.values()):
        _failure(errors, "signed update cryptographic verifier requires trusted gpg, gpgv, and dpkg-deb")
        return
    for firmware, tx in transactions:
        label = f"signed update {firmware} cryptographic binding"
        def file_for(field: str) -> Path | None:
            ref = tx.get(field)
            if (type(ref) is not dict or type(ref.get("path")) is not str
                    or type(ref.get("sha256")) is not str):
                return None
            return path_by_ref.get((ref["path"], ref["sha256"]))
        key_tx_path = file_for("key_ref")
        inrelease_path = file_for("inrelease_ref")
        release_path = file_for("release_ref")
        packages_path = file_for("packages_index_ref")
        if None in (key_tx_path, inrelease_path, release_path, packages_path):
            _failure(errors, f"{label}: required signed repository evidence files are not hash-verified")
            continue
        if (key_tx_path != key_path or tx.get("key_fingerprint") != pinned_fingerprint
                or b"PRIVATE KEY" in _file_bytes(key_tx_path).upper()):
            _failure(errors, f"{label}: update key is not the pinned public-only key artifact")
            continue
        try:
            key_bytes = _file_bytes(key_tx_path)
            if not key_bytes.startswith(b"-----BEGIN PGP PUBLIC KEY BLOCK-----"):
                raise ValueError("pinned public key must be an exported ASCII-armored public key")
            with tempfile.TemporaryDirectory(prefix="herizon-acceptance-gpg-") as tmp:
                home = Path(tmp) / "home"
                home.mkdir(mode=0o700)
                key_info = _bounded_tool([tools["gpg"], "--batch", "--no-options", "--homedir", str(home),
                                          "--with-colons", "--show-keys", "--fingerprint", str(key_tx_path)])
                if key_info.returncode != 0:
                    raise ValueError("GPG cannot parse pinned public key")
                primary_fingerprints = []
                awaiting_primary = False
                for line in key_info.stdout.splitlines():
                    fields = line.split(":")
                    if fields[0] == "pub":
                        awaiting_primary = True
                    elif fields[0] == "sub":
                        awaiting_primary = False
                    elif fields[0] == "fpr" and awaiting_primary:
                        primary_fingerprints.append(fields[9].upper())
                        awaiting_primary = False
                if primary_fingerprints != [pinned_fingerprint]:
                    raise ValueError("public key bytes do not have the pinned primary fingerprint")
                keyring = Path(tmp) / "pinned.gpg"
                dearmor = _bounded_tool([tools["gpg"], "--batch", "--no-options", "--homedir", str(home),
                                         "--dearmor", "--output", str(keyring), str(key_tx_path)])
                if dearmor.returncode != 0 or not keyring.is_file():
                    raise ValueError("GPG could not build the temporary pinned keyring")
                clear_release = Path(tmp) / "Release"
                signed = _bounded_tool([tools["gpgv"], "--homedir", str(home), "--status-fd=1",
                                        "--keyring", str(keyring), "--output", str(clear_release),
                                        str(inrelease_path)])
                if signed.returncode != 0 or not clear_release.is_file():
                    raise ValueError("InRelease signature verification failed")
                valid_signatures = [line.split() for line in signed.stdout.splitlines()
                                    if line.startswith("[GNUPG:] VALIDSIG ")]
                if len(valid_signatures) != 1:
                    raise ValueError("InRelease must have exactly one valid signature")
                fields = valid_signatures[0]
                actual_primary = fields[11].upper() if len(fields) > 11 else fields[2].upper()
                if actual_primary != pinned_fingerprint:
                    raise ValueError("InRelease signer differs from the pinned public-key fingerprint")
                decrypted_release = _file_bytes(clear_release)
            declared_release = _file_bytes(release_path)
            if decrypted_release != declared_release:
                raise ValueError("plain Release bytes differ from the signed InRelease payload")
            release_text = declared_release.decode("utf-8", errors="strict")
            valid_until = re.search(r"(?m)^Valid-Until:\s*(.+)$", release_text)
            if not valid_until:
                raise ValueError("signed Release has no Valid-Until expiry")
            expiry = parsedate_to_datetime(valid_until.group(1))
            if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
                raise ValueError("signed Release metadata is expired or has no timezone")
            checksums = _release_sha256_entries(declared_release)
            index_relpath = tx.get("packages_path")
            index_path = PurePosixPath(index_relpath)
            if index_relpath not in checksums:
                raise ValueError("Packages artifact is absent from signed Release checksums")
            index_bytes = _file_bytes(packages_path)
            index_sha, index_size = checksums[index_relpath]
            actual_index_size, actual_index_sha = _hash_file(packages_path)
            if (actual_index_sha, actual_index_size) != (index_sha, index_size):
                raise ValueError("Packages artifact bytes do not match signed Release SHA256/size")
            package_stanzas = _control_stanzas(index_bytes)
            by_name: dict[str, dict[str, str]] = {}
            for stanza in package_stanzas:
                name = stanza.get("Package")
                if name in _UPDATE_PACKAGES and name not in by_name:
                    by_name[name] = stanza
            after_rows = tx.get("packages_after")
            if type(after_rows) is not list or {r.get("name") for r in after_rows if type(r) is dict} != _UPDATE_PACKAGES:
                raise ValueError("accepted after package cohort is incomplete")
            for row in after_rows:
                stanza = by_name.get(row["name"])
                if (stanza is None or stanza.get("Version") != row["version"]
                        or stanza.get("Architecture") != row["architecture"]
                        or stanza.get("Filename") != row["filename"]
                        or stanza.get("SHA256") != row["sha256"]
                        or stanza.get("Size") != str(row["bytes"])):
                    raise ValueError(f"signed Packages entry does not match downloaded {row['name']} archive")
            for side in ("before", "after"):
                state_ref = tx.get(f"{side}_state_ref")
                state_path = path_by_ref.get((state_ref.get("path"), state_ref.get("sha256"))) if type(state_ref) is dict else None
                if state_path is None:
                    raise ValueError(f"{side} dpkg state evidence is not hash-verified")
                state_rows = {}
                for line in _file_bytes(state_path).decode("utf-8", errors="strict").splitlines():
                    parts = line.split("\t")
                    if len(parts) != 4 or not parts[0] or parts[0] in state_rows:
                        raise ValueError(f"{side} dpkg state rows are malformed or duplicated")
                    state_rows[parts[0]] = parts[1:]
                package_rows = tx.get(f"packages_{side}")
                if type(package_rows) is not list:
                    raise ValueError(f"{side} package artifacts are missing")
                expected = {row["name"]: [row["version"], row["architecture"]]
                            for row in package_rows if type(row) is dict}
                if set(state_rows) != _UPDATE_PACKAGES or set(expected) != _UPDATE_PACKAGES:
                    raise ValueError(f"{side} dpkg state does not contain the exact Herizon package cohort")
                if any(state_rows[name][:2] != expected[name] or not state_rows[name][2].startswith("ii")
                       for name in _UPDATE_PACKAGES):
                    raise ValueError(f"{side} dpkg state does not match accepted package names/versions/architectures")
                for row in package_rows:
                    archive_path = path_by_ref.get((row["artifact_ref"]["path"], row["artifact_ref"]["sha256"]))
                    if archive_path is None:
                        raise ValueError(f"{side} {row['name']} package archive is not hash-verified")
                    showformat = "${Package}\\t${Version}\\t${Architecture}\\n"
                    package_info = _bounded_tool([tools["dpkg-deb"], "--show", f"--showformat={showformat}", str(archive_path)])
                    if package_info.returncode != 0 or package_info.stdout.strip().split("\t") != [row["name"], row["version"], row["architecture"]]:
                        raise ValueError(f"dpkg-deb package metadata does not match {side} {row['name']} row")
            for field in ("apt_log_ref", "dpkg_log_ref"):
                log_path = path_by_ref.get((tx[field]["path"], tx[field]["sha256"]))
                if log_path is None or not _file_bytes(log_path).strip():
                    raise ValueError(f"raw {field} is empty or not hash-verified")
        except (OSError, UnicodeError, ValueError, OverflowError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
            _failure(errors, f"{label}: signed update artifact verification failed ({type(exc).__name__}: {str(exc)[:180]})")


def _validate_owner_observations(
    record: dict[str, Any], path_by_kind: dict[str, Path], errors: list[str],
) -> None:
    release = record.get("release")
    installs = record.get("installs")
    if type(release) is not dict or type(installs) is not list:
        return
    for index, install in enumerate(installs):
        if type(install) is not dict:
            continue
        path = path_by_kind.get(f"install[{index}].ownership_evidence")
        if path is None:
            continue
        try:
            raw = _read_observation_json(path)
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError, RecursionError) as exc:
            _failure(errors, f"install {index}: owner identity evidence is invalid ({type(exc).__name__})")
            continue
        expected = {
            "schema": _OWNER_IDENTITY_SCHEMA,
            "install_id": install.get("install_id"),
            "firmware": install.get("firmware"),
            "vm_id": install.get("vm_id"),
            "dmi_uuid": install.get("dmi_uuid"),
            "machine_id": install.get("machine_id"),
            "vdi_serial": install.get("vdi_serial"),
            "iso_sha256": install.get("iso_sha256"),
            "source_manifest_sha256": install.get("source_manifest_sha256"),
            "observation_identity": install.get("observation_identity"),
        }
        if raw != expected:
            _failure(errors, f"install {index}: owner identity evidence bytes do not match install declarations")


def validate_evidence_files(record: dict[str, Any], evidence_root: Path) -> list[str]:
    """Verify referenced bytes under the receipt directory without following symlinks."""
    errors: list[str] = []
    if type(record) is not dict:
        return ["receipt must be an object"]
    root = Path(evidence_root)
    try:
        root_info = root.lstat()
        if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
            return ["evidence root must be a real directory"]
        root = root.resolve(strict=True)
    except OSError:
        return ["evidence root is unavailable"]
    seen: set[tuple[str, str]] = set()
    path_by_kind: dict[str, Path] = {}
    path_by_ref: dict[tuple[str, str], Path] = {}
    for index, (label, ref) in enumerate(_all_refs(record)):
        if index >= _MAX_EVIDENCE_REFERENCES:
            _failure(errors, "receipt has too many evidence references")
            break
        if type(ref) is not dict or not _valid_ref(ref, errors, label):
            continue
        key = (ref["path"], ref["sha256"])
        if key in seen:
            if key in path_by_ref:
                path_by_kind[label] = path_by_ref[key]
            continue
        seen.add(key)
        try:
            path = _safe_ref_path(root, ref["path"])
            size, digest = _hash_file(path)
        except ValueError as exc:
            _failure(errors, f"{label}: {exc}")
            continue
        except OSError as exc:
            _failure(errors, f"{label}: evidence could not be safely verified ({type(exc).__name__})")
            continue
        if digest != ref["sha256"]:
            _failure(errors, f"{label}: evidence SHA-256 mismatch")
        if "bytes" in ref and size != ref["bytes"]:
            _failure(errors, f"{label}: evidence byte count mismatch")
        path_by_kind[label] = path
        path_by_ref[key] = path
    manifest_path = path_by_kind.get("release.source_manifest")
    if manifest_path is not None:
        errors.extend(_verify_source_manifest(manifest_path, _REQUIRED_SOURCE_PATHS))
        try:
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            captured_count = len(manifest_data["files"])
            source_capture = record["release"]["source_capture"]
            if source_capture.get("file_count") != captured_count:
                _failure(errors, "source capture file_count differs from source manifest")
        except (KeyError, TypeError, OSError, UnicodeError, json.JSONDecodeError):
            _failure(errors, "source capture file_count could not be correlated to source manifest")
    policy_path = path_by_kind.get("release.resource_policy")
    if policy_path is not None:
        try:
            policy_data = json.loads(
                policy_path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object,
                parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"invalid JSON number {value}")),
            )
            policy_limits = policy_data.get("limits") if type(policy_data) is dict else None
            if (type(policy_data) is not dict
                    or policy_data.get("schema") != _RESOURCE_POLICY_SCHEMA
                    or not _resource_policy_limits_valid(policy_limits)
                    or policy_limits != record.get("release", {}).get("resource_policy_limits")):
                _failure(errors, "resource policy bytes do not match the declared frozen limits")
        except (OSError, UnicodeError, ValueError):
            _failure(errors, "resource policy evidence is not readable JSON")
    reviews = record.get("visual_reviews", [])
    if type(reviews) is list:
        for review_index, review in enumerate(reviews):
            if type(review) is not dict or type(review.get("screenshots")) is not list:
                continue
            for image_index, image in enumerate(review["screenshots"]):
                if type(image) is not dict or image.get("kind") != "screenshot":
                    continue
                image_path = path_by_kind.get(f"visual_reviews[{review_index}].screenshots[{image_index}]")
                if image_path is None:
                    continue
                try:
                    with image_path.open("rb") as stream:
                        header = stream.read(33)
                    if (len(header) != 33 or header[:8] != b"\x89PNG\r\n\x1a\n"
                            or header[12:16] != b"IHDR" or struct.unpack(">I", header[8:12])[0] != 13):
                        raise ValueError("not a PNG with a valid IHDR")
                    actual_width, actual_height = struct.unpack(">II", header[16:24])
                    if zlib.crc32(header[12:29]) & 0xFFFFFFFF != struct.unpack(">I", header[29:33])[0]:
                        raise ValueError("invalid PNG IHDR checksum")
                    if (actual_width, actual_height) != (image.get("width"), image.get("height")):
                        raise ValueError("PNG dimensions do not match receipt")
                except (OSError, ValueError, struct.error) as exc:
                    _failure(errors, f"visual_reviews[{review_index}] screenshot {image_index}: invalid rendered PNG ({type(exc).__name__})")
    iso_path = path_by_kind.get("release.iso")
    release = record.get("release")
    if iso_path is not None and type(release) is dict and iso_path.stat().st_size != release.get("iso_size_bytes"):
        _failure(errors, "final ISO byte count differs from actual artifact")
    _validate_model_artifact_bindings(record, path_by_ref, errors)
    _validate_owner_observations(record, path_by_kind, errors)
    _validate_raw_observations(record, path_by_ref, errors)
    _verify_update_transaction_crypto(record, path_by_ref, errors)
    return errors


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a final installed assistance acceptance receipt")
    parser.add_argument("--receipt", type=Path, required=True, help="aggregate JSON receipt; evidence paths are relative to its directory")
    args = parser.parse_args(argv)
    errors: list[str] = []
    receipt_path = args.receipt.expanduser()
    try:
        info = receipt_path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_RECEIPT_BYTES:
            raise ValueError("receipt must be a bounded regular file, not a symlink")
        record = json.loads(receipt_path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object,
                            parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"invalid JSON number {value}")))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        print(json.dumps({"state": "FAIL", "failures": [f"receipt could not be safely parsed ({type(exc).__name__})"]}, sort_keys=True))
        return 1
    if (type(record) is dict
            and record.get("fixture_classification") == "TEST_ONLY_PARSE_FIXTURE_NOT_GUEST_EVIDENCE"):
        _failure(errors, "test-only parser fixture classification cannot be used as final installed acceptance")
    errors.extend(validate_acceptance(record, set(REQUIRED_CASES)))
    errors.extend(validate_evidence_files(record, receipt_path.parent))
    print(json.dumps({"state": "PASS" if not errors else "FAIL", "failures": errors}, sort_keys=True))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
