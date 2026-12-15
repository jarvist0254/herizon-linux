from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from os_image.installed.qualify_assistance import (
    REQUIRED_CASES,
    validate_acceptance,
    validate_evidence_files,
)


H1 = "1" * 64
H2 = "2" * 64
H3 = "3" * 64

# Literal requirements derived from the approved session/terminal/package spec.
SPRINT_BOOLEAN_OBSERVATIONS = {
    'core-session-lifecycle': (
        'same_session_core_verified', 'logout_stops_core', 'recovery_preserves_state',
    ),
    'ipc-auth-cancel-deadline': ('foreign_uid_refused', 'no_late_effect'),
    'bash-shifttab-selection-only': ('cancel_preserves_input', 'insert_only_after_selection'),
    'gui-pack-auth-cancel-retry': (
        'authentication_prompt_observed', 'selection_observed', 'cancel_observed',
        'authorized_retry_observed',
    ),
    'optional-service-policy': (
        'explicit_opt_in_verified', 'no_unexpected_workers', 'no_unsolicited_reboot',
        'service_choices_persisted',
    ),
    'signed-update-adversarial-and-recovery': ('signature_verified',),
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _evidence(root: Path, name: str, data: bytes = b"test-only evidence\n", kind: str = "guest_receipt"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"path": name, "sha256": _sha(data), "kind": kind}


def _fixture_update_transaction(root: Path, key_ref: dict) -> dict:
    def sized(name, data, kind):
        ref = _evidence(root, name, data, kind)
        ref['bytes'] = len(data)
        return ref

    package_arch = {
        'herizon-runtime': 'all', 'herizon-system': 'all',
        'herizon-development-tools': 'amd64', 'herizon-cybersecurity-tools': 'amd64',
    }
    packages = ('herizon-runtime', 'herizon-system', 'herizon-development-tools', 'herizon-cybersecurity-tools')
    rows = {}
    for side, version in (('before', '1.2.0~rc1'), ('after', '1.2.0~rc2')):
        rows[side] = []
        state = []
        for name in packages:
            architecture = package_arch[name]
            filename = f'pool/main/{name}_{version}_{architecture}.deb'
            payload = f'SYNTHETIC TEST-ONLY {side} package {name} {version} {architecture}\n'.encode()
            ref = _evidence(root, f'evidence/update/{side}/{name}.deb.fixture', payload, 'package_archive')
            rows[side].append({
                'name': name, 'version': version, 'architecture': architecture,
                'filename': filename, 'sha256': ref['sha256'], 'bytes': len(payload),
                'artifact_ref': {**ref, 'bytes': len(payload)},
            })
            state.append(f'{name}\t{version}\t{architecture}\tii ')
        state_ref = _evidence(root, f'evidence/update/{side}-dpkg-state.tsv',
                              ('\n'.join(state) + '\n').encode(), 'dpkg_state')
        rows[f'{side}_state_ref'] = {**state_ref, 'bytes': (root / state_ref['path']).stat().st_size}
    metadata = {
        'inrelease_ref': sized('evidence/update/InRelease.fixture', b'SYNTHETIC SIGNED InRelease\n', 'apt_inrelease'),
        'release_ref': sized('evidence/update/Release.fixture', b'SYNTHETIC Release\n', 'apt_release'),
        'packages_index_ref': sized('evidence/update/Packages.fixture', b'SYNTHETIC Packages index\n', 'apt_packages_index'),
        'apt_log_ref': sized('evidence/update/apt.log.fixture', b'SYNTHETIC APT transcript\n', 'log'),
        'dpkg_log_ref': sized('evidence/update/dpkg.log.fixture', b'SYNTHETIC dpkg transcript\n', 'log'),
    }
    return {
        'schema': 'herizon.signed-update-transaction.v1',
        'key_fingerprint': 'A' * 40, 'key_ref': key_ref,
        **metadata,
        'packages_path': 'main/binary-amd64/Packages',
        'before_state_ref': rows['before_state_ref'], 'after_state_ref': rows['after_state_ref'],
        'packages_before': rows['before'], 'packages_after': rows['after'],
    }


def _fixture_events(root: Path, case_id: str, firmware: str, install: dict,
                    candidate: dict, observed: dict) -> list[dict]:
    phase_claims = {
        'core-session-lifecycle': [
            ('visible-default', ('default_visible',), 0), ('window-hide', ('hide_keeps_core',), 0),
            ('window-close', ('close_keeps_core',), 0), ('window-crash', ('crash_keeps_core',), 0),
            ('core-pause', ('pause_stops_owned_workers',), 0),
            ('core-resume', ('resume_restarts_core', 'same_session_core_verified'), 0),
            ('user-logout', ('logout_stops_core',), 0),
            ('recovery-boot-1', ('recovery_preserves_state',), 1),
            ('recovery-boot-2', ('recovery_preserves_state',), 2),
        ],
        'index-persistence': [
            ('before-shutdown', ('generation_preserved', 'roots_preserved', 'conversation_state_preserved', 'receipts_preserved'), 0),
            ('after-boot-1', ('generation_preserved', 'roots_preserved', 'conversation_state_preserved', 'receipts_preserved'), 1),
            ('after-boot-2', ('generation_preserved', 'roots_preserved', 'conversation_state_preserved', 'receipts_preserved'), 2),
        ],
        'signed-update-adversarial-and-recovery': [
            ('before-update', ('version_before',), 0), ('signed-metadata-verified', ('signature_verified',), 0),
            ('install-authorized', ('explicit_install_authorized',), 0),
            ('after-update', ('positive_signed_update_applied', 'version_after'), 0),
            ('adversarial-controls', ('tampered_refused', 'expired_refused', 'wrong_key_refused', 'unsigned_refused', 'downgrade_refused'), 0),
            ('manual-recovery', ('manual_recovery_verified', 'user_state_preserved'), 0),
        ],
    }
    specs = phase_claims.get(case_id, [])
    events = []
    clocks: dict[str, int] = {}
    for phase, claims, session_index in specs:
        session = install['observation_identity']['sessions'][session_index]
        boot_id = session['boot_id']
        clocks[boot_id] = clocks.get(boot_id, 100) + 100
        event_observed = {claim: observed.get(claim, True) for claim in claims}
        if case_id == 'index-persistence':
            event_observed['state_sha256'] = {
                key: _sha(f'{firmware}-stable-{key}'.encode())
                for key in ('generation', 'roots', 'conversation_state', 'receipts')
            }
        event = {
            'schema': 'herizon.assistance.event.v1', 'event_id': f'{case_id}:{firmware}:{phase}',
            'case_id': case_id,
            'firmware': firmware, 'install_id': install['install_id'],
            'phase': phase, 'candidate': candidate,
            'identity': {
                'machine_id': install['machine_id'], 'boot_id': boot_id,
                'uid': session['uid'], 'session_id': session['session_id'],
                'pid': 4321, 'process_role': 'test-fixture-only',
            },
            'monotonic_ns': clocks[boot_id], 'observed': event_observed,
        }
        event_bytes = (json.dumps(event, sort_keys=True) + '\n').encode()
        event_ref = _evidence(root, f'evidence/events/{case_id}-{firmware}-{phase}.json', event_bytes, 'measurement')
        event['evidence_ref'] = {**event_ref, 'bytes': len(event_bytes)}
        events.append(event)
    return events


def _png(width: int, height: int) -> bytes:
    import struct
    import zlib

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)

    header = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    # A one-pixel image payload is sufficient for the parser fixture; the
    # declared dimensions exercise the validator's PNG IHDR checks.
    row = b"\x00" + b"\x00\x00\x00" * width
    return header + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b"")


def _record(root: Path) -> dict:
    """Synthetic parser fixture only; its files are not installed acceptance evidence."""
    files = [
        {"path": path, "sha256": H1, "bytes": 1}
        for path in sorted({
            "li/os_assistance_protocol.py", "li/os_assistance_service.py",
            "li/os_assistance_dispatch.py", "li/command_knowledge.py",
            "li/terminal_assistance.py", "li/storage_assistance.py",
            "li/assistance_chooser.py", "app-packs/catalog.json",
            "os_image/installed/tooling-lock.json", "os_image/installed/qualify_assistance.py",
        })
    ]
    manifest_bytes = (json.dumps({"schema": "herizon-source-v1", "files": files}, sort_keys=True) + "\n").encode()
    source_manifest = _evidence(root, "artifacts/source-manifest.json", manifest_bytes, "source_manifest")
    source_digest = source_manifest["sha256"]
    iso_bytes = b"synthetic test fixture; not an ISO\n"
    iso = _evidence(root, "artifacts/candidate.iso.fixture", iso_bytes, "iso_artifact")
    iso_size = 2 * 1024**3 + 1
    iso["bytes"] = iso_size
    capture_evidence = _evidence(root, "evidence/source-capture.json", kind="source_capture")
    semantic_weights = _evidence(root, "artifacts/semantic.fixture", b"test-only semantic weights\n", "model_weights")
    grounded_weights = _evidence(root, "artifacts/grounded.fixture", b"test-only grounded weights\n", "model_weights")
    model_registry_bytes = (json.dumps({
        "schema": "herizon-os-models-v1",
        "components": {
            "semantic": {"path": "semantic", "files": {"model.safetensors": semantic_weights["sha256"]}},
            "grounded": {"path": "grounded", "files": {"model.safetensors": grounded_weights["sha256"]}},
        },
    }, sort_keys=True) + "\n").encode()
    model_registry = _evidence(root, "artifacts/model-registry.json", model_registry_bytes, "model_registry")
    controller_weight_bytes = b"test-only controller weights\n"
    controller_weights = _evidence(root, "artifacts/controller-weights.fixture", controller_weight_bytes, "controller_weights")
    route_head_weight_bytes = b"test-only route-head weights\n"
    route_head_weights = _evidence(root, "artifacts/route-head-weights.fixture", route_head_weight_bytes, "controller_weights")
    route_heads = ["apps", "autofill", "diagnose", "documents", "intent", "refuse", "system"]
    route_manifest_bytes = (json.dumps({
        "schema": "herizon-os-route-head-v1", "labels": route_heads,
        "weight_file": "route_head.safetensors", "weight_sha256": route_head_weights["sha256"],
    }, sort_keys=True) + "\n").encode()
    route_head_manifest = _evidence(root, "artifacts/route-head-manifest.json", route_manifest_bytes, "controller_manifest")
    controller_bytes = (json.dumps({
        "schema": "herizon-controller-v1", "file": "Qwen3-controller.fixture",
        "sha256": controller_weights["sha256"],
        "route_head_manifest": "route-head/manifest.json",
        "route_head_manifest_sha256": route_head_manifest["sha256"],
    }, sort_keys=True) + "\n").encode()
    controller_manifest = _evidence(root, "artifacts/controller-manifest.json", controller_bytes, "controller_manifest")
    resource_policy_limits = {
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
    resource_policy_bytes = (json.dumps({
        "schema": "herizon.resource-policy.v1",
        "limits": resource_policy_limits,
    }, sort_keys=True) + "\n").encode()
    resource_policy = _evidence(root, "artifacts/resource-policy.json", resource_policy_bytes, "measurement")
    archive_key_bytes = (b'-----BEGIN PGP PUBLIC KEY BLOCK-----\n'
                         b'SYNTHETIC TEST-ONLY KEY; NEVER TRUST\n'
                         b'-----END PGP PUBLIC KEY BLOCK-----\n')
    update_archive_key = _evidence(root, 'artifacts/update-public-key.asc.fixture', archive_key_bytes,
                                   'update_archive_key')
    update_archive_key['bytes'] = len(archive_key_bytes)
    runtime_model_inventory = {
        "schema": "herizon.runtime-model-inventory.v1",
        "models": {
            "controller": controller_weights["sha256"],
            "semantic": semantic_weights["sha256"],
            "grounded": grounded_weights["sha256"],
            "route_head": route_head_weights["sha256"],
        },
        "route_heads": route_heads,
    }
    runtime_model_inventory_sha256 = _sha(json.dumps(
        runtime_model_inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode())
    candidate_identity = {
        "version": "1.2.0-rc1", "iso_sha256": iso["sha256"],
        "source_manifest_sha256": source_digest,
        "model_registry_sha256": model_registry["sha256"],
        "controller_manifest_sha256": controller_manifest["sha256"],
        "controller_weights_sha256": controller_weights["sha256"],
        "route_head_manifest_sha256": route_head_manifest["sha256"],
        "route_head_weights_sha256": route_head_weights["sha256"],
        "resource_policy_sha256": resource_policy["sha256"],
        "update_archive_key_sha256": update_archive_key["sha256"],
        "update_archive_key_fingerprint": "A" * 40,
    }

    installs = []
    for firmware, token in (("bios", "a"), ("uefi", "b")):
        install_id = f"fixture-{firmware}"
        machine_id = f"machine-{firmware}"
        initial_boot_id = f"initial-{firmware}"
        owner_uid = 1000
        session_identities = [
            {"boot_id": initial_boot_id, "session_id": f"seat-{firmware}", "uid": owner_uid},
            {"boot_id": f"later-1-{firmware}", "session_id": f"seat-{firmware}-later-1", "uid": owner_uid},
            {"boot_id": f"later-2-{firmware}", "session_id": f"seat-{firmware}-later-2", "uid": owner_uid},
        ]
        observation_identity = {"uid": owner_uid, "sessions": session_identities}
        owner_bytes = (json.dumps({
            "schema": "herizon.installed-owner-identity.v1",
            "install_id": install_id, "firmware": firmware,
            "vm_id": f"vm-{firmware}",
            "dmi_uuid": f"{token * 8}-{token * 4}-{token * 4}-{token * 4}-{token * 12}",
            "machine_id": machine_id, "vdi_serial": f"VDI-{firmware}",
            "iso_sha256": iso["sha256"], "source_manifest_sha256": source_digest,
            "observation_identity": observation_identity,
        }, sort_keys=True) + "\n").encode()
        owner_ref = _evidence(root, f"evidence/ownership-{firmware}.json", owner_bytes, "ownership")
        installs.append({
            "install_id": install_id,
            "state": "PASS",
            "version": "1.2.0-rc1",
            "firmware": firmware,
            "vm_id": f"vm-{firmware}",
            "dmi_uuid": f"{token * 8}-{token * 4}-{token * 4}-{token * 4}-{token * 12}",
            "vdi_serial": f"VDI-{firmware}",
            "machine_id": machine_id,
            "iso_sha256": iso["sha256"],
            "source_manifest_sha256": source_digest,
            "model_registry_sha256": model_registry["sha256"],
            "controller_manifest_sha256": controller_manifest["sha256"],
            "controller_weights_sha256": controller_weights["sha256"],
            "route_head_manifest_sha256": route_head_manifest["sha256"],
            "route_head_weights_sha256": route_head_weights["sha256"],
            "observation_identity": observation_identity,
            "iso_detached": True,
            "live_media_mounted": False,
            "root_filesystem": "ext4",
            "overlay_root": False,
            "installed_marker": True,
            "ownership_evidence": owner_ref,
            "initial_boot_id": initial_boot_id,
            "later_boots": [
                {"boot_id": f"later-1-{firmware}", "state": "PASS", "shutdown": "graceful", "machine_id": f"machine-{firmware}", "boot_source": "disk", "root_filesystem": "ext4", "overlay_root": False, "iso_detached": True, "live_media_mounted": False, "installed_marker": True, "evidence": _evidence(root, f"evidence/boot-1-{firmware}.json", kind="boot_receipt")},
                {"boot_id": f"later-2-{firmware}", "state": "PASS", "shutdown": "graceful", "machine_id": f"machine-{firmware}", "boot_source": "disk", "root_filesystem": "ext4", "overlay_root": False, "iso_detached": True, "live_media_mounted": False, "installed_marker": True, "evidence": _evidence(root, f"evidence/boot-2-{firmware}.json", kind="boot_receipt")},
            ],
        })

    observed_by_case = {
        "core-session-lifecycle": {"default_visible": True, "hide_keeps_core": True, "close_keeps_core": True, "crash_keeps_core": True, "pause_stops_owned_workers": True, "resume_restarts_core": True},
        "ipc-auth-cancel-deadline": {"peer_uid_verified": True, "request_correlation_required": True, "cancel_before_effect_refused": True, "deadline_bounded": True},
        "command-knowledge-destructive-warning": {"rm_f_distinguished_from_recursive": True, "root_recursive_warning_observed": True, "format_overwrite_warning_observed": True, "manual_shell_control_retained": True},
        "bash-shifttab-selection-only": {"selection_explicit": True, "suggestion_executed": False, "native_tab_retained": True, "sensitive_prompts_untouched": True},
        "installed-assistance-session-flow": {"default_core_on": True, "default_chat_on": True, "chat_hide_preserves_core": True, "explicit_pause_stops_owned_inference": True, "resume_returns_same_core": True},
        "grounded-read-refusal-and-scope": {"citation_current": True, "read_digest_verified": True, "prompt_injection_refused": True},
        "storage-mount-postcondition": {"postcondition_verified": True, "target_is_separate_data_vdi": True, "system_vdi_unchanged": True},
        "storage-eject-postcondition": {"postcondition_verified": True, "target_is_separate_data_vdi": True, "system_vdi_unchanged": True},
        "app-open-registered-window": {"registered_window_observed": True},
        "scope-authority-and-revoke": {"selected_scope_only": True, "revoke_immediate": True, "cross_scope_refused": True},
        "files-current-citation-and-snapshot": {"current_digest_verified": True, "same_size_time_replacement_refused": True, "sealed_snapshot_handed_off": True, "snapshot_read_only": True},
        "manifest-complete-current-citations": {"complete": True, "cursor": None},
        "manifest-stale-symlink-uid-refusals": {"same_size_time_replacement_refused": True, "symlink_escape_refused": True, "other_uid_refused": True, "revoked_root_refused": True},
        "index-persistence": {"generation_preserved": True, "roots_preserved": True, "conversation_state_preserved": True, "receipts_preserved": True},
        "offline-app-packs-and-package-versions": {"all_ten_packs_verified": True, "network_disabled": True, "expected_direct_selection_count": 226, "installed_direct_selection_count": 226, "package_version_mismatches": [], "pack_results": {pack: {"state": "PASS"} for pack in ("office", "creative", "development", "internet", "media", "accessibility", "system", "games", "science", "cybersecurity")}},
        "gui-pack-auth-cancel-retry": {"cancelled_auth_made_no_change": True, "authorized_retry_succeeded": True},
        "runtime-tool-positive-negative-controls": {"local_only": True, "network_disabled": True, "positive_and_negative_feature_checks_passed": True, "tool_results": {tool: {"state": "PASS", "version": version, "positive_feature": "PASS", "negative_feature": "PASS", "positive_exit": 0, "negative_exit": 1, **({"target_scope": "127.0.0.1"} if tool in {"nmap", "nuclei"} else {}), **({"database_network": False} if tool == "trivy" else {}), **({"ruleset_status": "NOT_CHECKED"} if tool == "suricata" else {})} for tool, version in {"uv":"0.12.23", "ruff":"0.16.10", "nmap":"7.98", "suricata":"8.0.7", "nuclei":"3.11.1", "trivy":"0.75.0"}.items()}},
        "signed-update-adversarial-and-recovery": {"positive_signed_update_applied": True, "native_update_default_no": True, "enter_cancelled_without_change": True, "explicit_install_authorized": True, "signature_verified": True, "upgrade_version_transition_verified": True, "version_before": "1.2.0~rc1", "version_after": "1.2.0~rc2", "tampered_refused": True, "expired_refused": True, "wrong_key_refused": True, "unsigned_refused": True, "downgrade_refused": True, "manual_recovery_verified": True, "user_state_preserved": True},
        "optional-service-policy": {"service_inventory_complete": True, "service_inventory": {"herizon-assistance.service": "active", "speech-dispatcher.service": "inactive"}, "voice_observation": {"state": "UNAVAILABLE_OBSERVED", "ui_observed": True, "functional_claim": False, "reason": "test fixture marks voice unavailable"}, "unexpected_failed_services": []},
        "resource-measurements": {"policy_sha256": resource_policy["sha256"], "foreground_controller_count": 1, "index_reader_count": 2, "index_slice_seconds": 30, "idle_rss_bytes": 1, "active_rss_bytes": 1, "idle_cpu_percent": 0, "active_cpu_percent": 0, "index_disk_bytes": 0, "cold_start_ms": 1, "warm_start_ms": 1, "cancellation_ms": 1},
        "fixture-case": {"fixture_control": True},
    }
    # Additional values are synthetic parser inputs, never measured guest facts.
    observed_by_case['core-session-lifecycle'].update({
        'same_session_core_verified': True, 'logout_stops_core': True,
        'recovery_preserves_state': True,
    })
    observed_by_case['ipc-auth-cancel-deadline'].update({
        'foreign_uid_refused': True, 'no_late_effect': True,
        'acceptance_ms': 2000, 'cancel_ack_ms': 1000, 'cancellation_ms': 2000,
    })
    observed_by_case['bash-shifttab-selection-only'].update({
        'cancel_preserves_input': True, 'insert_only_after_selection': True,
    })
    observed_by_case['gui-pack-auth-cancel-retry'].update({
        'authentication_prompt_observed': True, 'selection_observed': True,
        'cancel_observed': True, 'authorized_retry_observed': True,
    })
    observed_by_case['optional-service-policy'].update({
        'explicit_opt_in_verified': True, 'no_unexpected_workers': True,
        'no_unsolicited_reboot': True, 'service_choices_persisted': True,
    })
    cases = {}
    for case_id, observed in observed_by_case.items():
        cases[case_id] = {
            "state": "PASS",
            "scope": "installed",
            "install_id": "fixture-bios",
            "version": "1.2.0-rc1",
            "firmware": "bios",
            "iso_sha256": iso["sha256"],
            "source_manifest_sha256": source_digest,
            "firmware": "bios",
            "observed": observed,
            "evidence": [_evidence(root, f"evidence/case-{case_id}.json")],
            "firmware_results": {},
        }
        for firmware in ("bios", "uefi"):
            per_firmware_observed = dict(observed)
            if case_id == "resource-measurements":
                boot_id = f"initial-{firmware}"
                session_id = f"seat-{firmware}"
                shared_pid = 4321
                per_firmware_observed["model_processes"] = {
                    role: {
                        "pid": shared_pid, "uid": 1000, "machine_id": f"machine-{firmware}",
                        "session_id": session_id,
                        "boot_id": boot_id, "model_sha256": digest,
                        "rss_idle_bytes": 1, "rss_active_bytes": 1,
                        "cpu_idle_percent": 0.0, "cpu_active_percent": 0.0,
                    }
                    for role, digest in runtime_model_inventory["models"].items()
                }
                per_firmware_observed["per_head_timings_ms"] = {
                    head: {"pid": shared_pid, "model_sha256": runtime_model_inventory["models"]["route_head"], "elapsed_ms": 1.0}
                    for head in route_heads
                }
            if case_id == 'signed-update-adversarial-and-recovery':
                per_firmware_observed['update_transaction'] = _fixture_update_transaction(root, update_archive_key)
            if case_id in {"storage-mount-postcondition", "storage-eject-postcondition"}:
                per_firmware_observed.update({
                    "data_vdi_id": f"data-vdi-{firmware}",
                    "system_vdi_id": f"VDI-{firmware}",
                })
            install = next(item for item in installs if item["firmware"] == firmware)
            owner_session = install["observation_identity"]["sessions"][0]
            identity = {
                "machine_id": install["machine_id"], "boot_id": owner_session["boot_id"],
                "uid": owner_session["uid"], "session_id": owner_session["session_id"],
                "pid": 4321, "process_role": "test-fixture-only",
            }
            observation = {
                "schema": "herizon.assistance.observation.v2",
                "case_id": case_id, "firmware": firmware,
                "install_id": install["install_id"],
                "candidate": candidate_identity,
                "identity": identity,
                "observed": per_firmware_observed,
                "events": [],
            }
            observation['events'] = _fixture_events(root, case_id, firmware, install,
                                                   candidate_identity, per_firmware_observed)
            observation_bytes = (json.dumps(observation, sort_keys=True) + "\n").encode()
            observation_ref = _evidence(
                root, f"evidence/observations/{case_id}-{firmware}.json",
                observation_bytes, "measurement")
            row_evidence = _evidence(root, f"evidence/case-{case_id}-{firmware}.json")
            row_refs = [row_evidence, observation_ref,
                        *(event['evidence_ref'] for event in observation['events'])]
            cases[case_id]["firmware_results"][firmware] = {
                "state": "PASS", "scope": "installed", "firmware": firmware,
                "install_id": f"fixture-{firmware}", "version": "1.2.0-rc1",
                "iso_sha256": iso["sha256"], "source_manifest_sha256": source_digest,
                "observed": per_firmware_observed,
                "observation": observation, "observation_ref": observation_ref,
                "evidence": row_refs,
            }

    # The signed-update summary must carry the complete same transaction bundle
    # as each firmware observation; the acceptance validator checks all three.
    cases["signed-update-adversarial-and-recovery"]["observed"]["update_transaction"] = json.loads(
        json.dumps(cases["signed-update-adversarial-and-recovery"]["firmware_results"]["bios"]
                   ["observed"]["update_transaction"]))

    visual_reviews = []
    for reviewer, score in (("reviewer-one", 9.15), ("reviewer-two", 9.2)):
        images = []
        for width, height in ((1280, 720), (1440, 900)):
            name = f"evidence/{reviewer}-{width}x{height}.png"
            ref = _evidence(root, name, _png(width, height), "screenshot")
            images.append({**ref, "width": width, "height": height, "theme_sha256": H3})
        visual_reviews.append({
            "reviewer_id": reviewer,
            "independent": True,
            "scope": "installed-guest",
            "install_id": "fixture-bios",
            "score": score,
            "hard_gates": {
                "text_contrast_min": 4.5,
                "nontext_focus_min": 3.0,
                "selected_menu": True,
                "focus_traversal": True,
                "window_bounds": True,
                "keyboard": True,
                "reduced_motion": True,
            },
            "screenshots": images,
        })

    return {
        "schema": "herizon.assistance.acceptance.v2",
        "fixture_classification": "TEST_ONLY_PARSE_FIXTURE_NOT_GUEST_EVIDENCE",
        "release": {
            "version": "1.2.0-rc1",
            "source_manifest_sha256": source_digest,
            "source_manifest": source_manifest,
            "source_capture": {"state": "PASS", "version": "1.2.0-rc1", "manifest_sha256": source_digest, "file_count": len(files), "evidence": capture_evidence},
            "iso_sha256": iso["sha256"],
            "iso_size_bytes": iso_size,
            "iso": iso,
            "model_registry_sha256": model_registry["sha256"],
            "model_registry": model_registry,
            "controller_manifest_sha256": controller_manifest["sha256"],
            "controller_manifest": controller_manifest,
            "controller_weights_sha256": controller_weights["sha256"],
            "controller_weights": controller_weights,
            "route_head_manifest_sha256": route_head_manifest["sha256"],
            "route_head_manifest": route_head_manifest,
            "route_head_weights_sha256": route_head_weights["sha256"],
            "route_head_weights": route_head_weights,
            "model_assets": {"semantic": semantic_weights, "grounded": grounded_weights},
            "runtime_model_inventory": runtime_model_inventory,
            "runtime_model_inventory_sha256": runtime_model_inventory_sha256,
            "resource_policy_sha256": resource_policy["sha256"],
            "resource_policy": resource_policy,
            "update_archive_key_fingerprint": 'A' * 40,
            "update_archive_key": {**update_archive_key},
            "resource_policy_limits": resource_policy_limits,
            "tool_versions": {"uv":"0.12.23", "ruff":"0.16.10", "nmap":"7.98", "suricata":"8.0.7", "nuclei":"3.11.1", "trivy":"0.75.0"},
        },
        "installs": installs,
        "cases": cases,
        "visual_reviews": visual_reviews,
    }


def test_candidate_fixture_accepts_only_when_required_case_has_actual_install_scope(tmp_path):
    record = _record(tmp_path)
    assert validate_acceptance(record, {"fixture-case"}) == []
    assert validate_evidence_files({"cases": {"fixture-case": record["cases"]["fixture-case"]}}, tmp_path) == []


@pytest.mark.parametrize('firmware', ['bios', 'uefi'])
@pytest.mark.parametrize('case_id,field', [
    (case_id, field)
    for case_id, fields in SPRINT_BOOLEAN_OBSERVATIONS.items()
    for field in fields
])
@pytest.mark.parametrize('invalid', [None, False, 'true', 1])
def test_missing_or_forged_sprint_observation_cannot_pass(tmp_path, firmware, case_id, field, invalid):
    record = _record(tmp_path)
    assert validate_acceptance(record, set(REQUIRED_CASES)) == []
    observed = record['cases'][case_id]['firmware_results'][firmware]['observed']
    if invalid is None:
        del observed[field]
    else:
        observed[field] = invalid
    errors = validate_acceptance(record, set(REQUIRED_CASES))
    assert any(field in error for error in errors), errors


@pytest.mark.parametrize('firmware', ['bios', 'uefi'])
@pytest.mark.parametrize('field,limit', [
    ('acceptance_ms', 2000), ('cancel_ack_ms', 1000), ('cancellation_ms', 2000),
])
@pytest.mark.parametrize('invalid_kind', ['missing', 'over_limit', 'negative', 'boolean', 'text', 'nan', 'infinite'])
def test_unmeasured_or_missed_ipc_deadline_cannot_pass(tmp_path, firmware, field, limit, invalid_kind):
    record = _record(tmp_path)
    assert validate_acceptance(record, set(REQUIRED_CASES)) == []
    observed = record['cases']['ipc-auth-cancel-deadline']['firmware_results'][firmware]['observed']
    if invalid_kind == 'missing':
        del observed[field]
    else:
        observed[field] = {
            'over_limit': limit + 1, 'negative': -1, 'boolean': True,
            'text': str(limit), 'nan': float('nan'), 'infinite': float('inf'),
        }[invalid_kind]
    errors = validate_acceptance(record, set(REQUIRED_CASES))
    assert any(field in error for error in errors), errors


@pytest.mark.parametrize("state", ["FAIL", "NOT_CHECKED", "PASS ", True])
def test_required_case_must_have_exact_pass_state(tmp_path, state):
    record = _record(tmp_path)
    record["cases"]["fixture-case"]["state"] = state
    assert validate_acceptance(record, {"fixture-case"})


def test_missing_explicitly_requested_case_cannot_be_dropped(tmp_path):
    record = _record(tmp_path)
    errors = validate_acceptance(record, {"fixture-case", "signed-apt-downgrade-refusal"})
    assert any("signed-apt-downgrade-refusal" in error for error in errors)


def test_source_only_evidence_cannot_qualify_installed_case(tmp_path):
    record = _record(tmp_path)
    record["cases"]["fixture-case"]["scope"] = "source"
    assert any("installed" in error.lower() for error in validate_acceptance(record, {"fixture-case"}))


@pytest.mark.parametrize("field,value", [
    ("iso_sha256", "f" * 64),
    ("source_manifest_sha256", "f" * 64),
    ("iso_size_bytes", 0),
])
def test_release_correlation_and_actual_iso_size_are_required(tmp_path, field, value):
    record = _record(tmp_path)
    record["release"][field] = value
    assert validate_acceptance(record, {"fixture-case"})


def test_source_capture_and_installed_vm_must_match_same_source_and_iso(tmp_path):
    record = _record(tmp_path)
    record["release"]["source_capture"]["manifest_sha256"] = "f" * 64
    record["installs"][0]["iso_sha256"] = "f" * 64
    errors = validate_acceptance(record, {"fixture-case"})
    assert any("source" in error.lower() for error in errors)
    assert any("iso" in error.lower() for error in errors)


@pytest.mark.parametrize("mutation", ["attached_iso", "live_media", "overlay", "wrong_root", "wrong_firmware", "duplicate_boot", "unclean_shutdown", "later_boot_from_iso"])
def test_install_provenance_and_two_graceful_later_boots_are_mandatory(tmp_path, mutation):
    record = _record(tmp_path)
    install = record["installs"][0]
    if mutation == "attached_iso":
        install["iso_detached"] = False
    elif mutation == "live_media":
        install["live_media_mounted"] = True
    elif mutation == "overlay":
        install["overlay_root"] = True
    elif mutation == "wrong_root":
        install["root_filesystem"] = "overlay"
    elif mutation == "wrong_firmware":
        install["firmware"] = "efi"
    elif mutation == "duplicate_boot":
        install["later_boots"][1]["boot_id"] = install["later_boots"][0]["boot_id"]
    elif mutation == "later_boot_from_iso":
        install["later_boots"][1]["live_media_mounted"] = True
    else:
        install["later_boots"][1]["shutdown"] = "aborted"
    assert validate_acceptance(record, {"fixture-case"})


@pytest.mark.parametrize("score", [9.0, True, float("nan"), float("inf"), -1.0])
def test_visual_score_must_be_finite_numeric_and_strictly_above_nine(tmp_path, score):
    record = _record(tmp_path)
    record["visual_reviews"][0]["score"] = score
    assert validate_acceptance(record, {"fixture-case"})


def test_visual_reviews_require_two_reviewers_and_every_hard_gate(tmp_path):
    record = _record(tmp_path)
    record["visual_reviews"][1]["reviewer_id"] = record["visual_reviews"][0]["reviewer_id"]
    record["visual_reviews"][0]["hard_gates"]["focus_traversal"] = False
    errors = validate_acceptance(record, {"fixture-case"})
    assert any("reviewer" in error.lower() for error in errors)
    assert any("focus" in error.lower() for error in errors)


def test_unrounded_fraction_strictly_above_nine_is_not_rounded_down(tmp_path):
    record = _record(tmp_path)
    record["visual_reviews"][0]["score"] = 9.0001
    assert not validate_acceptance(record, {"fixture-case"})


def test_gui_screenshots_must_match_declared_dimensions_and_required_geometries(tmp_path):
    record = _record(tmp_path)
    record["visual_reviews"][0]["screenshots"][0]["width"] = 1440
    assert validate_acceptance(record, {"fixture-case"})


def test_evidence_hashes_are_checked_and_paths_cannot_escape_evidence_root(tmp_path):
    record = _record(tmp_path)
    record["cases"]["fixture-case"]["evidence"][0]["sha256"] = "f" * 64
    case_only = {"cases": {"fixture-case": record["cases"]["fixture-case"]}}
    assert validate_evidence_files(case_only, tmp_path)
    record = _record(tmp_path)
    record["cases"]["fixture-case"]["evidence"][0]["path"] = "../outside.log"
    assert validate_evidence_files({"cases": {"fixture-case": record["cases"]["fixture-case"]}}, tmp_path)
    ref = record["cases"]["fixture-case"]["evidence"][0]
    ref["path"] = "C:/outside.log"
    assert validate_evidence_files({"cases": {"fixture-case": record["cases"]["fixture-case"]}}, tmp_path)


def test_hashed_case_observation_bytes_must_match_declared_values(tmp_path):
    record = _record(tmp_path)
    iso_bytes = (tmp_path / record['release']['iso']['path']).stat().st_size
    record['release']['iso']['bytes'] = iso_bytes
    record['release']['iso_size_bytes'] = iso_bytes
    case_id, firmware = 'core-session-lifecycle', 'bios'
    row = record['cases'][case_id]['firmware_results'][firmware]
    raw = {
        'schema': 'herizon.assistance.observation.v2',
        'case_id': case_id,
        'firmware': firmware,
        'install_id': row['install_id'],
        'candidate': row['observation']['candidate'],
        'identity': {
            'machine_id': 'machine-bios', 'boot_id': 'initial-bios',
            'uid': 1000, 'session_id': 'seat-bios', 'pid': 4321,
            'process_role': 'assistance-session',
        },
        'observed': dict(row['observed']),
        'events': row['observation']['events'],
    }
    raw_bytes = (json.dumps(raw, sort_keys=True) + '\n').encode()
    ref = _evidence(tmp_path, 'evidence/observations/core-bios.json', raw_bytes, 'measurement')
    row['observation'] = json.loads(json.dumps(raw))
    row['observation_ref'] = ref
    row['evidence'].append(ref)

    # The bytes still have a valid, updated hash, but now report a different
    # observation than the receipt claims. Hash integrity alone must not pass.
    raw['observed']['default_visible'] = False
    raw_bytes = (json.dumps(raw, sort_keys=True) + '\n').encode()
    (tmp_path / ref['path']).write_bytes(raw_bytes)
    ref['sha256'] = _sha(raw_bytes)
    ref['bytes'] = len(raw_bytes)

    errors = validate_evidence_files(record, tmp_path)
    assert any('observation bytes do not match declared values' in error.lower() for error in errors), errors


def _sync_observation(row, root, mutate):
    observation = json.loads(json.dumps(row['observation']))
    mutate(observation)
    row['observation'] = observation
    row['observed'] = json.loads(json.dumps(observation['observed']))
    raw = (json.dumps(observation, sort_keys=True) + '\n').encode()
    ref = row['observation_ref']
    (root / ref['path']).write_bytes(raw)
    ref['sha256'] = _sha(raw)
    ref['bytes'] = len(raw)


def _sync_event(row, root, index, mutate, *, declaration_only=False):
    event = row['observation']['events'][index]
    mutate(event)
    ref = event['evidence_ref']
    if not declaration_only:
        body = {key: value for key, value in event.items() if key != 'evidence_ref'}
        raw_event = (json.dumps(body, sort_keys=True) + '\n').encode()
        (root / ref['path']).write_bytes(raw_event)
        ref['sha256'] = _sha(raw_event)
        ref['bytes'] = len(raw_event)
    _sync_observation(row, root, lambda observation: observation.update(
        events=json.loads(json.dumps(row['observation']['events']))))


def _normalize_fixture_iso(record, root):
    ref = record['release']['iso']
    size = (root / ref['path']).stat().st_size
    ref['bytes'] = size
    record['release']['iso_size_bytes'] = size


def test_every_required_case_and_firmware_has_a_hashed_raw_observation(tmp_path):
    record = _record(tmp_path)
    assert validate_acceptance(record, set()) == []
    for case_id in REQUIRED_CASES:
        for firmware in ('bios', 'uefi'):
            row = record['cases'][case_id]['firmware_results'][firmware]
            assert row['observation']['case_id'] == case_id
            assert row['observation']['firmware'] == firmware
            assert row['observation_ref']['kind'] == 'measurement'
            assert row['observation_ref'] in row['evidence']
    assert validate_evidence_files(
        {'cases': record['cases']}, tmp_path) == []


def test_case_firmware_cannot_omit_or_detach_its_measurement_reference(tmp_path):
    record = _record(tmp_path)
    row = record['cases']['core-session-lifecycle']['firmware_results']['bios']
    row['observation_ref'] = None
    errors = validate_acceptance(record, {'core-session-lifecycle'})
    assert any('structured raw observation reference' in error.lower()
               or 'raw observation' in error.lower() for error in errors), errors
    record = _record(tmp_path / 'second')
    row = record['cases']['core-session-lifecycle']['firmware_results']['bios']
    row['evidence'] = [ref for ref in row['evidence'] if ref is not row['observation_ref']]
    errors = validate_acceptance(record, {'core-session-lifecycle'})
    assert any('not included in the hashed references' in error.lower() for error in errors), errors


@pytest.mark.parametrize(('field', 'value', 'message'), [
    ('uid', 1001, 'UID'),
    ('session_id', 'foreign-session', 'session'),
    ('boot_id', 'stale-boot-id', 'session'),
    ('pid', 0, 'PID'),
    ('pid', True, 'PID'),
])
def test_raw_observation_identity_must_belong_to_the_installed_session(tmp_path, field, value, message):
    record = _record(tmp_path)
    row = record['cases']['core-session-lifecycle']['firmware_results']['bios']
    _sync_observation(row, tmp_path, lambda obs: obs['identity'].__setitem__(field, value))
    errors = validate_acceptance(record, {'core-session-lifecycle'})
    assert any(message.lower() in error.lower() for error in errors), errors
    assert validate_evidence_files({'cases': {'core-session-lifecycle': record['cases']['core-session-lifecycle']}}, tmp_path) == []


@pytest.mark.parametrize('field', [
    'iso_sha256', 'source_manifest_sha256', 'model_registry_sha256',
    'controller_manifest_sha256', 'controller_weights_sha256',
    'route_head_manifest_sha256', 'route_head_weights_sha256',
    'update_archive_key_sha256', 'update_archive_key_fingerprint',
])
def test_raw_observation_must_bind_every_exact_release_artifact(tmp_path, field):
    record = _record(tmp_path)
    row = record['cases']['core-session-lifecycle']['firmware_results']['bios']
    _sync_observation(row, tmp_path, lambda obs: obs['candidate'].__setitem__(field, 'f' * 64))
    errors = validate_acceptance(record, {'core-session-lifecycle'})
    assert any('raw observation is not bound to the exact release artifacts' in error.lower() for error in errors), errors
    assert validate_evidence_files({'cases': {'core-session-lifecycle': record['cases']['core-session-lifecycle']}}, tmp_path) == []


@pytest.mark.parametrize(('mutation', 'message'), [
    ('wrong_model', 'wrong model asset'),
    ('wrong_machine', 'UID/session/boot identity'),
    ('foreign_uid', 'UID/session/boot identity'),
    ('wrong_session', 'UID/session/boot identity'),
    ('stale_boot', 'UID/session/boot identity'),
    ('bad_pid', 'positive integer'),
    ('double_count_rss', 'unique measured PIDs'),
    ('missing_head', 'per-head timings'),
    ('wrong_head_asset', 'shared route-head process/asset'),
])
def test_resource_model_measurements_are_inventory_identity_and_pid_bound(tmp_path, mutation, message):
    record = _record(tmp_path)
    row = record['cases']['resource-measurements']['firmware_results']['bios']

    def change(observation):
        observed = observation['observed']
        processes = observed['model_processes']
        if mutation == 'wrong_model':
            processes['grounded']['model_sha256'] = 'f' * 64
        elif mutation == 'wrong_machine':
            processes['semantic']['machine_id'] = 'foreign-machine'
        elif mutation == 'foreign_uid':
            processes['semantic']['uid'] = 1001
        elif mutation == 'wrong_session':
            processes['controller']['session_id'] = 'foreign-session'
        elif mutation == 'stale_boot':
            processes['route_head']['boot_id'] = 'stale-boot'
        elif mutation == 'bad_pid':
            processes['controller']['pid'] = True
        elif mutation == 'double_count_rss':
            observed['idle_rss_bytes'] = 4
        elif mutation == 'missing_head':
            observed['per_head_timings_ms'].pop('apps')
        elif mutation == 'wrong_head_asset':
            observed['per_head_timings_ms']['apps']['model_sha256'] = 'f' * 64

    _sync_observation(row, tmp_path, change)
    errors = validate_acceptance(record, {'resource-measurements'})
    assert any(message.lower() in error.lower() for error in errors), errors
    assert validate_evidence_files({'cases': {'resource-measurements': record['cases']['resource-measurements']}}, tmp_path) == []


@pytest.mark.parametrize(('place', 'value'), [
    ('rss_idle_bytes', True), ('rss_active_bytes', -1),
    ('cpu_idle_percent', True), ('cpu_active_percent', float('nan')),
    ('head_elapsed', float('inf')), ('head_elapsed', True),
])
def test_model_and_head_numeric_samples_reject_boolean_negative_and_nonfinite(tmp_path, place, value):
    record = _record(tmp_path)
    row = record['cases']['resource-measurements']['firmware_results']['bios']

    def change(observation):
        observed = observation['observed']
        if place == 'head_elapsed':
            observed['per_head_timings_ms']['apps']['elapsed_ms'] = value
        else:
            observed['model_processes']['semantic'][place] = value

    _sync_observation(row, tmp_path, change)
    errors = validate_acceptance(record, {'resource-measurements'})
    expected = 'head apps timing' if place == 'head_elapsed' else place
    assert any(expected in error.lower() for error in errors), errors
    if type(value) is float and not __import__('math').isfinite(value):
        evidence_errors = validate_evidence_files(
            {'cases': {'resource-measurements': record['cases']['resource-measurements']}}, tmp_path)
        assert any('raw observation json is invalid' in error.lower() for error in evidence_errors), evidence_errors


def test_shared_model_process_rss_is_counted_once_and_sample_conflicts_fail(tmp_path):
    record = _record(tmp_path)
    row = record['cases']['resource-measurements']['firmware_results']['bios']
    _sync_observation(row, tmp_path, lambda obs: obs['observed']['model_processes']['grounded'].__setitem__('rss_idle_bytes', 2))
    errors = validate_acceptance(record, {'resource-measurements'})
    assert any('inconsistent duplicate resource samples' in error.lower() for error in errors), errors


def test_runtime_inventory_and_route_heads_come_from_hash_verified_assets(tmp_path):
    record = _record(tmp_path)
    _normalize_fixture_iso(record, tmp_path)
    release = record['release']
    release['runtime_model_inventory']['route_heads'].append('invented-weight-copy')
    release['runtime_model_inventory_sha256'] = _sha(json.dumps(
        release['runtime_model_inventory'], sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode())
    errors = validate_evidence_files(record, tmp_path)
    assert any('does not match registry/controller/route asset bytes' in error.lower() for error in errors), errors


def test_owner_uid_and_session_inventory_must_match_hashed_install_identity(tmp_path):
    record = _record(tmp_path)
    _normalize_fixture_iso(record, tmp_path)
    record['installs'][0]['observation_identity']['uid'] = 1001
    errors = validate_evidence_files(record, tmp_path)
    assert any('owner identity evidence bytes do not match install declarations' in error.lower() for error in errors), errors


def test_malformed_owner_session_id_is_rejected_without_parser_exception(tmp_path):
    record = _record(tmp_path)
    record['installs'][0]['observation_identity']['sessions'][0]['session_id'] = {'forged': 'value'}
    errors = validate_acceptance(record, {'core-session-lifecycle'})
    assert any('boot and session ids must be bounded text' in error.lower() for error in errors), errors


def test_final_cli_rejects_fixture_classification_and_cannot_narrow_required_cases(tmp_path, capsys):
    from os_image.installed.qualify_assistance import main

    record = _record(tmp_path)
    receipt = tmp_path / 'fixture-acceptance.json'
    receipt.write_text(json.dumps(record), encoding='utf-8')
    before = receipt.read_bytes()
    assert main(['--receipt', str(receipt)]) == 1
    output = json.loads(capsys.readouterr().out)
    assert output['state'] == 'FAIL'
    assert any('test-only parser fixture' in item.lower() for item in output['failures'])
    assert receipt.read_bytes() == before
    with pytest.raises(SystemExit) as excinfo:
        main(['--receipt', str(receipt), '--required-case', 'fixture-case'])
    assert excinfo.value.code == 2
    assert receipt.read_bytes() == before


@pytest.mark.skipif(os.name != "posix", reason="symlink evidence-path control requires POSIX")
def test_symlink_evidence_path_is_refused(tmp_path):
    external = tmp_path.parent / f"{tmp_path.name}-external.log"
    external.write_text("outside\n", encoding="utf-8")
    link = tmp_path / "outside.log"
    try:
        link.symlink_to(external)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {type(exc).__name__}")
    ref = {"path": "outside.log", "sha256": _sha(external.read_bytes()), "kind": "guest_receipt"}
    errors = validate_evidence_files({"cases": {"case": {"evidence": [ref]}}}, tmp_path)
    assert any("symlink" in error.lower() for error in errors)


def test_source_manifest_must_name_integrated_runtime_and_qualifier_inputs(tmp_path):
    record = _record(tmp_path)
    source_ref = record["release"]["source_manifest"]
    source_path = tmp_path / source_ref["path"]
    manifest = json.loads(source_path.read_text(encoding="utf-8"))
    manifest["files"] = [row for row in manifest["files"] if row["path"] != "li/os_assistance_service.py"]
    source_path.write_text(json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8")
    source_ref["sha256"] = _sha(source_path.read_bytes())
    record["release"]["source_manifest_sha256"] = source_ref["sha256"]
    record["release"]["source_capture"]["manifest_sha256"] = source_ref["sha256"]
    record["release"]["source_capture"]["file_count"] = len(manifest["files"])
    assert any("li/os_assistance_service.py" in item for item in validate_evidence_files(record, tmp_path))


def test_screenshot_bytes_must_be_png_with_measured_dimensions(tmp_path):
    record = _record(tmp_path)
    review = record["visual_reviews"][0]
    ref = review["screenshots"][0]
    ref["width"] = 1440
    ref["height"] = 900
    assert any("invalid rendered png" in item.lower() for item in validate_evidence_files({"visual_reviews": [review]}, tmp_path))


def test_cli_reports_failure_without_rewriting_receipt_or_evidence(tmp_path, capsys):
    from os_image.installed.qualify_assistance import main

    record = _record(tmp_path)
    record["cases"]["bash-shifttab-selection-only"]["state"] = "NOT_CHECKED"
    receipt = tmp_path / "acceptance.json"
    receipt.write_text(json.dumps(record), encoding="utf-8")
    before = receipt.read_bytes()
    assert main(["--receipt", str(receipt)]) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["state"] == "FAIL"
    assert any("bash-shifttab-selection-only" in item for item in output["failures"])
    assert receipt.read_bytes() == before


@pytest.mark.parametrize("case_id,mutate", [
    ("offline-app-packs-and-package-versions", lambda case, release: case["observed"]["pack_results"].pop("creative")),
    ("runtime-tool-positive-negative-controls", lambda case, release: release["tool_versions"].__setitem__("ruff", "0.16.9")),
    ("runtime-tool-positive-negative-controls", lambda case, release: case["observed"]["tool_results"]["nmap"].__setitem__("target_scope", "0.0.0.0/0")),
])
def test_package_and_tool_receipts_cannot_drop_or_drift_controls(tmp_path, case_id, mutate):
    record = _record(tmp_path)
    mutate(record["cases"][case_id], record["release"])
    assert validate_acceptance(record, {case_id})


@pytest.mark.parametrize("field", ["default_core_on", "default_chat_on", "chat_hide_preserves_core",
                                    "explicit_pause_stops_owned_inference", "resume_returns_same_core"])
def test_session_lifecycle_receipt_matches_default_on_and_separate_pause_contract(tmp_path, field):
    record = _record(tmp_path)
    record["cases"]["installed-assistance-session-flow"]["observed"][field] = False
    errors = validate_acceptance(record, {"installed-assistance-session-flow"})
    assert any(field in item for item in errors)


@pytest.mark.parametrize(("field", "value"), [
    ("foreground_controller_count", 2),
    ("index_reader_count", 3),
    ("index_slice_seconds", 31),
])
def test_resource_observations_must_stay_within_frozen_concurrency_limits(tmp_path, field, value):
    record = _record(tmp_path)
    record["cases"]["resource-measurements"]["observed"][field] = value
    errors = validate_acceptance(record, {"resource-measurements"})
    assert any(field in item for item in errors)


@pytest.mark.parametrize(('field', 'value'), [
    ('foreground_controller_count', 1.0), ('index_reader_count', True),
])
def test_resource_process_counts_are_integers_not_boolean_numeric_aliases(tmp_path, field, value):
    record = _record(tmp_path)
    record['cases']['resource-measurements']['observed'][field] = value
    errors = validate_acceptance(record, {'resource-measurements'})
    assert any(f'{field} must be a nonnegative integer count' in item for item in errors), errors


@pytest.mark.parametrize(("field", "value"), [
    ("idle_rss_bytes", 2 * 1024**3 + 1),
    ("active_rss_bytes", 3 * 1024**3 + 1),
    ("idle_cpu_percent", 5.01),
    ("cold_start_ms", 45_001),
    ("warm_start_ms", 30_001),
    ("cancellation_ms", 2_001),
])
def test_measured_resource_values_cannot_exceed_hash_bound_limits(tmp_path, field, value):
    record = _record(tmp_path)
    record["cases"]["resource-measurements"]["observed"][field] = value
    errors = validate_acceptance(record, {"resource-measurements"})
    assert any(field in item and "at most" in item for item in errors)


def test_frozen_resource_policy_requires_every_numeric_measurement_limit(tmp_path):
    record = _record(tmp_path)
    del record["release"]["resource_policy_limits"]["measurement_limits"]["warm_start_ms"]
    errors = validate_acceptance(record, {"resource-measurements"})
    assert any("resource policy limits" in item.lower() for item in errors)


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_resource_measurement_rejects_nonfinite_values(value, tmp_path):
    record = _record(tmp_path)
    record["cases"]["resource-measurements"]["observed"]["warm_start_ms"] = value
    errors = validate_acceptance(record, {"resource-measurements"})
    assert any("warm_start_ms" in item for item in errors)


def test_resource_policy_hash_must_match_frozen_policy_artifact(tmp_path):
    record = _record(tmp_path)
    record["cases"]["resource-measurements"]["observed"]["policy_sha256"] = "f" * 64
    errors = validate_acceptance(record, {"resource-measurements"})
    assert any("resource" in item.lower() and "policy" in item.lower() for item in errors)


def test_resource_policy_artifact_bytes_must_match_declared_limits(tmp_path):
    record = _record(tmp_path)
    record["release"]["resource_policy_limits"]["index_readers_max"] = 3
    assert validate_acceptance(record, {"resource-measurements"})
    assert any("resource policy" in item.lower() for item in validate_evidence_files(record, tmp_path))


def test_resource_policy_artifact_and_release_must_agree_on_measurement_limit(tmp_path):
    record = _record(tmp_path)
    record["release"]["resource_policy_limits"]["measurement_limits"]["warm_start_ms"] = 30_001
    errors = validate_acceptance(record, {"resource-measurements"})
    assert any("resource policy limits" in item.lower() for item in errors)
    assert any("resource policy bytes" in item.lower() for item in validate_evidence_files(record, tmp_path))


def test_resource_policy_rejects_boolean_integer_alias_after_rebinding(tmp_path):
    record = _record(tmp_path)
    policy_ref = record["release"]["resource_policy"]
    policy_path = tmp_path / policy_ref["path"]
    policy_bytes = (b'{"schema":"herizon.resource-policy.v1","limits":'
                    b'{"foreground_controller_max":true,"index_readers_max":2,'
                    b'"index_slice_seconds_max":30}}\n')
    policy_path.write_bytes(policy_bytes)
    digest = _sha(policy_bytes)
    policy_ref.update(sha256=digest, bytes=len(policy_bytes))
    record["release"]["resource_policy_sha256"] = digest
    case = record["cases"]["resource-measurements"]
    case["observed"]["policy_sha256"] = digest
    for row in case["firmware_results"].values():
        row["observed"]["policy_sha256"] = digest
    errors = validate_evidence_files(record, tmp_path)
    assert any("resource policy bytes" in item.lower() for item in errors)


def test_compliant_default_on_flow_has_no_default_ai_off_requirement(tmp_path):
    record = _record(tmp_path)
    observed = record["cases"]["installed-assistance-session-flow"]["observed"]
    assert observed == {
        "default_core_on": True, "default_chat_on": True,
        "chat_hide_preserves_core": True,
        "explicit_pause_stops_owned_inference": True,
        "resume_returns_same_core": True,
    }
    assert "local-assistance-grounded-read-refusal" not in REQUIRED_CASES
    assert "grounded-read-refusal-and-scope" in REQUIRED_CASES


def test_every_required_case_needs_fresh_evidence_from_both_firmwares(tmp_path):
    record = _record(tmp_path)
    del record["cases"]["bash-shifttab-selection-only"]["firmware_results"]["uefi"]
    errors = validate_acceptance(record, {"bash-shifttab-selection-only"})
    assert any("uefi" in item.lower() and "bash-shifttab-selection-only" in item for item in errors)


@pytest.mark.parametrize("field", ["positive_signed_update_applied", "native_update_default_no",
                                    "enter_cancelled_without_change", "explicit_install_authorized",
                                    "upgrade_version_transition_verified"])
def test_signed_update_requires_real_positive_ui_upgrade_and_recovery_controls(tmp_path, field):
    record = _record(tmp_path)
    record["cases"]["signed-update-adversarial-and-recovery"]["firmware_results"]["bios"]["observed"][field] = False
    errors = validate_acceptance(record, {"signed-update-adversarial-and-recovery"})
    assert any(field in item for item in errors)


def test_signed_update_rejects_distinct_but_downgraded_debian_versions(tmp_path):
    record = _record(tmp_path)
    case = record['cases']['signed-update-adversarial-and-recovery']
    case['observed']['version_before'] = '1.2.0~rc2'
    case['observed']['version_after'] = '1.2.0~rc1'
    for row in case['firmware_results'].values():
        _sync_observation(row, tmp_path, lambda obs: obs['observed'].update(
            version_before='1.2.0~rc2', version_after='1.2.0~rc1'))
    errors = validate_acceptance(record, {'signed-update-adversarial-and-recovery'})
    assert any('strictly newer' in item.lower() for item in errors), errors


@pytest.mark.parametrize('case_id', [
    'core-session-lifecycle', 'index-persistence', 'signed-update-adversarial-and-recovery',
])
def test_multiphase_cases_require_typed_raw_events(tmp_path, case_id):
    record = _record(tmp_path)
    row = record['cases'][case_id]['firmware_results']['bios']
    _sync_observation(row, tmp_path, lambda obs: obs.update(events=[]))
    errors = validate_acceptance(record, {case_id})
    assert any('event' in item.lower() and case_id in item for item in errors), errors


def test_signed_update_requires_hashed_signed_repository_and_package_bundle(tmp_path):
    record = _record(tmp_path)
    observed = record['cases']['signed-update-adversarial-and-recovery']['observed']
    observed['update_transaction'] = {'schema': 'herizon.signed-update-transaction.v1'}
    for row in record['cases']['signed-update-adversarial-and-recovery']['firmware_results'].values():
        _sync_observation(row, tmp_path, lambda obs: obs['observed'].__setitem__(
            'update_transaction', {'schema': 'herizon.signed-update-transaction.v1'}))
    errors = validate_acceptance(record, {'signed-update-adversarial-and-recovery'})
    assert any('update transaction' in item.lower() and 'package' in item.lower() for item in errors), errors


def test_signed_update_allows_independently_bound_uefi_raw_transcripts_and_state(tmp_path):
    record = _record(tmp_path)
    case = record['cases']['signed-update-adversarial-and-recovery']
    row = case['firmware_results']['uefi']
    transaction = json.loads(json.dumps(row['observed']['update_transaction']))

    def copy_ref(ref, name, payload=None):
        original = tmp_path / ref['path']
        data = original.read_bytes() if payload is None else payload
        copied = _evidence(tmp_path, name, data, ref['kind'])
        copied['bytes'] = len(data)
        return copied

    for field in ('apt_log_ref', 'dpkg_log_ref'):
        ref = transaction[field]
        transaction[field] = copy_ref(ref, f'evidence/uefi-update/{field}.log',
                                      (tmp_path / ref['path']).read_bytes() + b'UEFI cohort transcript\n')
    for field in ('before_state_ref', 'after_state_ref'):
        ref = transaction[field]
        lines = (tmp_path / ref['path']).read_text(encoding='utf-8').splitlines()
        transaction[field] = copy_ref(ref, f'evidence/uefi-update/{field}.tsv',
                                      ('\n'.join(reversed(lines)) + '\n').encode())
    row['observed']['update_transaction'] = transaction
    _sync_observation(row, tmp_path, lambda observation: observation['observed'].update(
        update_transaction=transaction))

    assert validate_acceptance(record, set(REQUIRED_CASES)) == []


def test_signed_update_rejects_cross_firmware_package_digest_mismatch(tmp_path):
    record = _record(tmp_path)
    row = record['cases']['signed-update-adversarial-and-recovery']['firmware_results']['uefi']
    transaction = row['observed']['update_transaction']
    package = transaction['packages_after'][0]
    package['sha256'] = 'f' * 64
    package['artifact_ref']['sha256'] = 'f' * 64
    _sync_observation(row, tmp_path, lambda observation:
                      observation['observed'].update(update_transaction=transaction))
    errors = validate_acceptance(record, set(REQUIRED_CASES))
    assert any('package cohorts or pinned key differ' in item.lower() for item in errors), errors


@pytest.mark.parametrize('target', ['summary', 'bios', 'uefi'])
def test_signed_update_transaction_cannot_be_omitted_from_any_required_record(target, tmp_path):
    record = _record(tmp_path)
    case = record['cases']['signed-update-adversarial-and-recovery']
    if target == 'summary':
        case['observed'].pop('update_transaction', None)
    else:
        row = case['firmware_results'][target]
        row['observed'].pop('update_transaction', None)
        _sync_observation(row, tmp_path, lambda obs: obs['observed'].pop('update_transaction', None))
    errors = validate_acceptance(record, set(REQUIRED_CASES))
    assert any('update transaction' in item.lower() for item in errors), errors


@pytest.mark.parametrize('target', ['summary', 'bios', 'uefi'])
def test_real_crypto_verifier_rejects_missing_transactions_before_tool_lookup(target, tmp_path):
    record = _record(tmp_path)
    record.pop('fixture_classification')
    case = record['cases']['signed-update-adversarial-and-recovery']
    if target == 'summary':
        case['observed'].pop('update_transaction', None)
    else:
        row = case['firmware_results'][target]
        row['observed'].pop('update_transaction', None)
        _sync_observation(row, tmp_path, lambda obs: obs['observed'].pop('update_transaction', None))
    errors = validate_evidence_files(record, tmp_path)
    assert any('signed update' in item.lower() and 'transaction' in item.lower() for item in errors), errors


def test_trusted_system_tool_lookup_ignores_caller_path(tmp_path, monkeypatch):
    from os_image.installed.qualify_assistance import _trusted_system_tool

    poison = tmp_path / 'poison'
    poison.mkdir()
    fake = poison / 'gpg'
    fake.write_text('#!/bin/sh\nexit 0\n', encoding='ascii')
    fake.chmod(0o755)
    monkeypatch.setenv('PATH', str(poison))
    trusted = _trusted_system_tool('gpg')
    assert trusted is None or Path(trusted).resolve() != fake.resolve()


@pytest.mark.parametrize(('older', 'newer'), [
    ('1:9.9', '2:0'),
    ('1.0~rc1', '1.0'),
    ('1.0-1', '1.0-2'),
    ('1.0-1', '1.0-1+b1'),
])
def test_debian_version_order_handles_epoch_tilde_revision_zeroes_and_binnmu(older, newer):
    from os_image.installed.qualify_assistance import _debian_version_compare
    assert _debian_version_compare(newer, older) > 0


def test_debian_version_order_is_not_python_lexical_or_pep440_order():
    from os_image.installed.qualify_assistance import _debian_version_compare
    assert _debian_version_compare('1.2.0~rc10', '1.2.0~rc2') > 0
    assert _debian_version_compare('1.0~~', '1.0~') < 0
    assert _debian_version_compare('1.0-0', '1.0') == 0
    assert _debian_version_compare('1.01', '1.1') == 0


@pytest.mark.skipif(not shutil.which('dpkg'), reason='Debian dpkg comparison oracle is unavailable')
@pytest.mark.parametrize(('left', 'operator', 'right'), [
    ('2:1.0-1', 'gt', '1:99.0-99'),
    ('1.0~rc10-1', 'gt', '1.0~rc2-1'),
    ('1.0~rc1-1', 'lt', '1.0-1'),
    ('1.0-1', 'lt', '1.0-2'),
    ('1.0-0', 'eq', '1.0'),
    ('1.01', 'eq', '1.1'),
    ('1.0-1', 'lt', '1.0-1+b1'),
    ('1.0~~', 'lt', '1.0~'),
])
def test_debian_version_comparator_matches_dpkg_oracle(left, operator, right):
    from os_image.installed.qualify_assistance import _debian_version_compare
    expected = {'gt': 1, 'lt': -1, 'eq': 0}[operator]
    assert (_debian_version_compare(left, right) > 0) - (_debian_version_compare(left, right) < 0) == expected
    result = subprocess.run([shutil.which('dpkg'), '--compare-versions', left, operator, right],
                            capture_output=True, timeout=5, check=False, env={**os.environ, 'LC_ALL': 'C'})
    assert result.returncode == 0


def test_same_boot_event_monotonic_order_is_required_but_boot_clocks_are_independent(tmp_path):
    record = _record(tmp_path)
    row = record['cases']['core-session-lifecycle']['firmware_results']['bios']
    first_clock = row['observation']['events'][0]['monotonic_ns']
    _sync_event(row, tmp_path, 1, lambda event: event.__setitem__('monotonic_ns', first_clock))
    errors = validate_acceptance(record, {'core-session-lifecycle'})
    assert any('monotonic order' in item.lower() for item in errors), errors


def test_same_boot_event_pid_and_session_identity_must_match_installed_owner(tmp_path):
    record = _record(tmp_path)
    row = record['cases']['core-session-lifecycle']['firmware_results']['bios']
    _sync_event(row, tmp_path, 1, lambda event: event['identity'].__setitem__('session_id', 'foreign-session'))
    errors = validate_acceptance(record, {'core-session-lifecycle'})
    assert any('event uid/session/boot/pid identity' in item.lower() for item in errors), errors


def test_multiphase_event_ids_must_be_unique(tmp_path):
    record = _record(tmp_path)
    row = record['cases']['index-persistence']['firmware_results']['bios']
    first_id = row['observation']['events'][0]['event_id']
    _sync_event(row, tmp_path, 1, lambda event: event.__setitem__('event_id', first_id))
    errors = validate_acceptance(record, {'index-persistence'})
    assert any('event_id must be unique' in item.lower() for item in errors), errors


def test_malformed_event_reference_fails_closed_without_parser_exception(tmp_path):
    record = _record(tmp_path)
    row = record['cases']['core-session-lifecycle']['firmware_results']['bios']
    row['observation']['events'][0]['evidence_ref']['path'] = ['not', 'a', 'path']
    assert validate_acceptance(record, {'core-session-lifecycle'})
    evidence_errors = validate_evidence_files(
        {'cases': {'core-session-lifecycle': record['cases']['core-session-lifecycle']}}, tmp_path)
    assert any('event' in item.lower() and 'path' in item.lower() for item in evidence_errors), evidence_errors


def test_persistence_event_state_hashes_must_match_across_two_distinct_later_boots(tmp_path):
    record = _record(tmp_path)
    row = record['cases']['index-persistence']['firmware_results']['bios']
    _sync_event(row, tmp_path, 1, lambda event: event['observed']['state_sha256'].__setitem__('roots', 'f' * 64))
    errors = validate_acceptance(record, {'index-persistence'})
    assert any('state hashes differ' in item.lower() for item in errors), errors


def test_hashed_event_bytes_must_match_declared_event_even_after_hash_is_recomputed(tmp_path):
    record = _record(tmp_path)
    row = record['cases']['core-session-lifecycle']['firmware_results']['bios']
    event = row['observation']['events'][0]
    body = json.loads(json.dumps({key: value for key, value in event.items() if key != 'evidence_ref'}))
    body['observed']['default_visible'] = False
    encoded = (json.dumps(body, sort_keys=True) + '\n').encode()
    ref = event['evidence_ref']
    (tmp_path / ref['path']).write_bytes(encoded)
    ref['sha256'] = _sha(encoded)
    ref['bytes'] = len(encoded)
    for evidence_ref in row['evidence']:
        if evidence_ref['path'] == ref['path']:
            evidence_ref.update(ref)
    _sync_observation(row, tmp_path, lambda observation: observation.update(
        events=json.loads(json.dumps(row['observation']['events']))))
    errors = validate_evidence_files({'cases': {'core-session-lifecycle': record['cases']['core-session-lifecycle']}}, tmp_path)
    assert any('raw event bytes do not match' in item.lower() for item in errors), errors


def test_signed_update_package_rows_must_match_declared_upgrade_versions(tmp_path):
    record = _record(tmp_path)
    case = record['cases']['signed-update-adversarial-and-recovery']
    row = case['firmware_results']['bios']
    for package in row['observed']['update_transaction']['packages_after']:
        package['version'] = '1.2.0~rc1'
    row['observation']['observed']['update_transaction']['packages_after'] = json.loads(json.dumps(
        row['observed']['update_transaction']['packages_after']))
    assert any('package cohorts do not match' in item.lower()
               for item in validate_acceptance(record, {'signed-update-adversarial-and-recovery'}))


@pytest.mark.skipif(os.name != 'posix' or any(not shutil.which(tool) for tool in ('gpg', 'gpgv', 'dpkg-deb')),
                    reason='actual signed Debian archive verification requires isolated Linux GPG/dpkg tools')
def test_runtime_signed_update_verifier_checks_real_temporary_signature_and_package_bytes(tmp_path, monkeypatch):
    """Synthetic-only integration fixture: ephemeral key/repo/packages stay under tmp_path."""
    from os_image.installed.qualify_assistance import validate_evidence_files

    gpg_home = tmp_path / 'ephemeral-gpg-home'
    gpg_home.mkdir(mode=0o700)

    def command(argv):
        result = subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False,
                                env={**os.environ, 'GNUPGHOME': str(gpg_home), 'LC_ALL': 'C'})
        assert result.returncode == 0, result.stderr
        return result.stdout

    command([shutil.which('gpg'), '--batch', '--no-options', '--homedir', str(gpg_home),
             '--pinentry-mode', 'loopback', '--passphrase', '', '--quick-generate-key',
             'Herizon acceptance TEST ONLY <fixture@localhost>', 'rsa2048', 'sign', '2d'])
    key_listing = command([shutil.which('gpg'), '--batch', '--no-options', '--homedir', str(gpg_home),
                           '--with-colons', '--list-secret-keys'])
    fingerprints = [line.split(':')[9] for line in key_listing.splitlines() if line.startswith('fpr:')]
    fingerprint = fingerprints[0]
    public_key = tmp_path / 'test-only-public.asc'
    public_key.write_text(command([shutil.which('gpg'), '--batch', '--no-options', '--homedir', str(gpg_home),
                                   '--armor', '--export', fingerprint]), encoding='ascii')

    package_arch = {
        'herizon-runtime': 'all', 'herizon-system': 'all',
        'herizon-development-tools': 'amd64', 'herizon-cybersecurity-tools': 'amd64',
    }
    package_names = tuple(package_arch)
    package_rows = {'before': [], 'after': []}
    states = {'before': [], 'after': []}
    for side, version in (('before', '1.2.0~rc1'), ('after', '1.2.0~rc2')):
        for name in package_names:
            architecture = package_arch[name]
            package_root = tmp_path / f'pkg-{side}-{name}'
            control = package_root / 'DEBIAN'
            control.mkdir(parents=True)
            (control / 'control').write_text(
                f'Package: {name}\nVersion: {version}\nArchitecture: {architecture}\n'
                'Maintainer: Synthetic Fixture <fixture@localhost>\nDescription: TEST ONLY\n',
                encoding='ascii')
            archive = tmp_path / f'{name}_{version}_{architecture}.deb'
            command([shutil.which('dpkg-deb'), '--build', str(package_root), str(archive)])
            payload = archive.read_bytes()
            filename = f'pool/main/{archive.name}'
            ref = {'path': archive.relative_to(tmp_path).as_posix(), 'sha256': _sha(payload),
                   'kind': 'package_archive', 'bytes': len(payload)}
            package_rows[side].append({
                'name': name, 'version': version, 'architecture': architecture,
                'filename': filename, 'sha256': ref['sha256'], 'bytes': len(payload), 'artifact_ref': ref,
            })
            states[side].append(f'{name}\t{version}\t{architecture}\tii ')

    packages_index = tmp_path / 'Packages'
    stanzas = []
    for row in package_rows['after']:
        stanzas.append(
            f"Package: {row['name']}\nVersion: {row['version']}\nArchitecture: {row['architecture']}\n"
            f"Filename: {row['filename']}\nSize: {row['bytes']}\nSHA256: {row['sha256']}\n"
        )
    index_bytes = ('\n'.join(stanzas) + '\n').encode()
    packages_index.write_bytes(index_bytes)
    release_bytes = (
        'Origin: Synthetic Test Fixture\nSuite: trixie\nArchitectures: amd64\nComponents: main\n'
        f"Valid-Until: {format_datetime(datetime.now(timezone.utc) + timedelta(days=1), usegmt=True)}\n"
        f"SHA256:\n {_sha(index_bytes)} {len(index_bytes)} main/binary-amd64/Packages\n"
    ).encode()
    release_path = tmp_path / 'Release'
    release_path.write_bytes(release_bytes)
    inrelease_path = tmp_path / 'InRelease'
    command([shutil.which('gpg'), '--batch', '--no-options', '--homedir', str(gpg_home),
             '--local-user', fingerprint, '--digest-algo', 'SHA256', '--clearsign',
             '--output', str(inrelease_path), str(release_path)])

    def ref(path, kind):
        payload = path.read_bytes()
        return {'path': path.relative_to(tmp_path).as_posix(), 'sha256': _sha(payload),
                'kind': kind, 'bytes': len(payload)}

    key_ref = ref(public_key, 'update_archive_key')
    state_refs = {}
    for side in ('before', 'after'):
        path = tmp_path / f'{side}-state.tsv'
        path.write_text('\n'.join(states[side]) + '\n', encoding='utf-8')
        state_refs[side] = ref(path, 'dpkg_state')
    apt_log = tmp_path / 'apt.log'
    apt_log.write_text('TEST ONLY: apt-get verified signed index and installed candidate\n', encoding='utf-8')
    dpkg_log = tmp_path / 'dpkg.log'
    dpkg_log.write_text('TEST ONLY: dpkg package inventory captured\n', encoding='utf-8')
    tx = {
        'schema': 'herizon.signed-update-transaction.v1', 'key_fingerprint': fingerprint,
        'key_ref': key_ref, 'inrelease_ref': ref(inrelease_path, 'apt_inrelease'),
        'release_ref': ref(release_path, 'apt_release'),
        'packages_index_ref': ref(packages_index, 'apt_packages_index'),
        'packages_path': 'main/binary-amd64/Packages',
        'before_state_ref': state_refs['before'], 'after_state_ref': state_refs['after'],
        'apt_log_ref': ref(apt_log, 'log'), 'dpkg_log_ref': ref(dpkg_log, 'log'),
        'packages_before': package_rows['before'], 'packages_after': package_rows['after'],
    }
    # Reuse the complete synthetic release/model/source fixture so this runtime
    # crypto test exercises the same artifact-binding path as a real receipt.
    # Do not retain its TEST_ONLY_PARSE_FIXTURE marker: that marker intentionally
    # skips runtime GPG/dpkg verification. The real temporary signing key below
    # replaces only the pinned update key and fingerprint.
    full_fixture = _record(tmp_path)
    release = full_fixture['release']
    actual_iso_bytes = (tmp_path / release['iso']['path']).stat().st_size
    release['iso']['bytes'] = actual_iso_bytes
    release['iso_size_bytes'] = actual_iso_bytes
    release['update_archive_key_fingerprint'] = fingerprint
    release['update_archive_key'] = key_ref
    record = {
        'release': release,
        'cases': {'signed-update-adversarial-and-recovery': {
            'observed': {'version_before': '1.2.0~rc1', 'version_after': '1.2.0~rc2',
                         'update_transaction': tx},
            'firmware_results': {
                firmware: {'observed': {'version_before': '1.2.0~rc1', 'version_after': '1.2.0~rc2',
                                        'update_transaction': json.loads(json.dumps(tx))}}
                for firmware in ('bios', 'uefi')
            },
        }},
    }
    def duplicate_ref(ref, name, suffix=b''):
        source = tmp_path / ref['path']
        payload = source.read_bytes() + suffix
        target = tmp_path / 'uefi-evidence' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        return {'path': target.relative_to(tmp_path).as_posix(), 'sha256': _sha(payload),
                'kind': ref['kind'], 'bytes': len(payload)}

    uefi_tx = json.loads(json.dumps(tx))
    for field in ('inrelease_ref', 'release_ref', 'packages_index_ref',
                  'before_state_ref', 'after_state_ref'):
        uefi_tx[field] = duplicate_ref(tx[field], field + '.bin')
    uefi_tx['apt_log_ref'] = duplicate_ref(tx['apt_log_ref'], 'apt.log', b' UEFI cohort transcript\n')
    uefi_tx['dpkg_log_ref'] = duplicate_ref(tx['dpkg_log_ref'], 'dpkg.log', b' UEFI cohort transcript\n')
    for side in ('before', 'after'):
        for index, package in enumerate(uefi_tx[f'packages_{side}']):
            package['artifact_ref'] = duplicate_ref(
                package['artifact_ref'], f'{side}-package-{index}.deb')
    record['cases']['signed-update-adversarial-and-recovery']['firmware_results']['uefi']['observed'][
        'update_transaction'] = uefi_tx
    # A caller-controlled PATH must not substitute successful-looking tools for
    # the verifier's trusted distro binaries.
    poison = tmp_path / 'poison-path'
    poison.mkdir()
    marker = tmp_path / 'poison-tool-invoked'
    for name in ('gpg', 'gpgv', 'dpkg-deb'):
        fake = poison / name
        fake.write_text(f'#!/bin/sh\nprintf x >> "{marker}"\nexit 0\n', encoding='ascii')
        fake.chmod(0o755)
    monkeypatch.setenv('PATH', str(poison))
    assert validate_evidence_files(record, tmp_path) == []
    assert not marker.exists(), 'caller PATH binary was invoked by the cryptographic verifier'

    # Rehashed altered Packages bytes still fail because the signed Release binds the original index.
    packages_index.write_bytes(index_bytes + b'# rehashed tamper\n')
    tampered_ref = tx['packages_index_ref']
    tampered_ref.update(sha256=_sha(packages_index.read_bytes()), bytes=packages_index.stat().st_size)
    # The attacker can also rehash the duplicate BIOS declaration. This avoids
    # stopping at receipt correlation, so the actual signature binding must refuse it.
    record['cases']['signed-update-adversarial-and-recovery']['firmware_results']['bios'][
        'observed']['update_transaction']['packages_index_ref'] = dict(tampered_ref)
    errors = validate_evidence_files(record, tmp_path)
    assert any('signed release sha256/size' in item.lower() for item in errors), errors


def test_optional_services_require_inventory_and_truthful_voice_observation(tmp_path):
    record = _record(tmp_path)
    observed = record["cases"]["optional-service-policy"]["firmware_results"]["bios"]["observed"]
    del observed["service_inventory"]
    errors = validate_acceptance(record, {"optional-service-policy"})
    assert any("service_inventory" in item for item in errors)


def test_storage_case_must_bind_data_vdi_separate_from_protected_system_vdi(tmp_path):
    record = _record(tmp_path)
    observed = record["cases"]["storage-mount-postcondition"]["firmware_results"]["bios"]["observed"]
    observed["data_vdi_id"] = observed["system_vdi_id"]
    errors = validate_acceptance(record, {"storage-mount-postcondition"})
    assert any("data_vdi_id" in item for item in errors)


def test_cli_rejects_duplicate_json_keys_without_rewriting_receipt(tmp_path, capsys):
    from os_image.installed.qualify_assistance import main

    receipt = tmp_path / "duplicate.json"
    receipt.write_text('{"schema":"one","schema":"two"}\n', encoding="utf-8")
    before = receipt.read_bytes()
    assert main(["--receipt", str(receipt)]) == 1
    assert json.loads(capsys.readouterr().out)["state"] == "FAIL"
    assert receipt.read_bytes() == before


@pytest.mark.parametrize(
    "case_id,observed",
    [
        ("bash-shifttab-selection-only", {"selection_explicit": False, "suggestion_executed": False}),
        ("storage-mount-postcondition", {"postcondition_verified": False}),
        ("manifest-complete-current-citations", {"complete": True, "cursor": "next-page"}),
    ],
)
def test_feature_pass_requires_actual_selection_or_postcondition_observation(tmp_path, case_id, observed):
    record = _record(tmp_path)
    case = dict(record["cases"]["fixture-case"])
    case["observed"] = observed
    case["evidence"] = [_evidence(tmp_path, f"evidence/{case_id}.json")]
    record["cases"][case_id] = case
    assert validate_acceptance(record, {case_id})


def test_required_case_ids_and_receipt_schema_are_strict(tmp_path):
    record = _record(tmp_path)
    assert validate_acceptance(record, ["fixture-case"])
    record["schema"] = "unknown"
    assert validate_acceptance(record, {"fixture-case"})
