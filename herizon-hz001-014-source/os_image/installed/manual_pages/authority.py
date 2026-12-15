"""Strict, pure validation for the HZ01 R3 static certificate and action admission.

This module validates caller-supplied documents and observations only. It does
not read authority files, issue authority, authenticate signatures, or perform
any filesystem or provider operation.
"""
from __future__ import annotations

import math
import re
import time
from datetime import datetime, timezone
from typing import Any


CERTIFICATE_SCHEMA = "herizon.hz01.static-cert-r3/v1"
ADMISSION_SCHEMA = "herizon.hz01.action-admission-r3/v1"
APPLY_SCOPE = "HZ01_EXACT_SIGNED_MANUAL_PLAN_ONLY"
RETRY_RULES = "EXACT_SIGNED_SUBSET_PRE_FILTER_OR_ADJUDICATE_COMPLETE"
NORMALIZATION_PATHS = [
    "usr/share/man/man1",
    "usr/share/man/man5",
    "usr/share/man/man7",
    "usr/share/man/man8",
]
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_STATIC_KEYS = {
    "source_sha256",
    "input_sha256",
    "plan_sha256",
    "cohort_sha256",
    "root_path",
    "profile",
    "retry_rules",
    "normalization_paths",
    "host_binding",
    "production_config_sha256",
    "host_binding_config_sha256",
}
_LIVE_KEYS = {"volume", "root_identity", "state_sha256"}
_VOLUME_KEYS = {"mount", "image", "loop"}
_MOUNT_FIELDS = {"source", "target", "fstype", "uuid", "options"}
_IMAGE_FIELDS = {"path", "size_bytes", "device", "inode"}
_LOOP_FIELDS = {"name", "back_file", "back_inode", "sysfs_backing_file"}
_ROOT_IDENTITY_FIELDS = {"path", "device", "inode"}
_RESOURCE_FIELDS = {
    "physical_host_name",
    "environment_host_name",
    "logical_protected_workload",
    "resource_policy",
    "production_config_sha256",
    "host_binding_config_sha256",
    "observed_at",
    "c_available_bytes",
    "e_available_bytes",
    "commit_percent",
}
_CERTIFICATE_FIELDS = {
    "schema",
    "status",
    "revoked",
    "scope",
    "reviewer_family",
    "access_route",
    "issued_at",
    "expires_at",
    "review_provenance",
    "bindings",
}
_ADMISSION_FIELDS = {
    "schema",
    "status",
    "issued_by",
    "scope",
    "revoked",
    "issued_at",
    "expires_at",
    "certificate_sha256",
    "static_bindings",
    "live_bindings",
    "resource",
}
_PROVENANCE_FIELDS = {"review_sha256", "reviewer"}


def _fail(message: str) -> None:
    raise ValueError(message)


def _exact_keys(value: Any, keys: set[str], label: str) -> None:
    if not isinstance(value, dict) or set(value) != keys:
        _fail(f"{label} must be an object with exactly the required keys")


def _digest(value: Any, label: str) -> None:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        _fail(f"{label} must be a lowercase SHA-256 digest")


def _nonempty_string(value: Any, label: str) -> None:
    if not isinstance(value, str) or not value:
        _fail(f"{label} must be a nonempty string")


def _digest_map(value: Any, label: str) -> None:
    if not isinstance(value, dict) or not value:
        _fail(f"{label} must be a nonempty digest map")
    for key, digest in value.items():
        _nonempty_string(key, f"{label} key")
        _digest(digest, f"{label}[{key!r}]")


def _int_nonnegative(value: Any, label: str) -> None:
    if type(value) is not int or value < 0:
        _fail(f"{label} must be a nonnegative integer")


def _parse_timestamp(value: Any, label: str) -> float:
    if not isinstance(value, str) or not value:
        _fail(f"{label} must be an explicit timezone timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be an explicit timezone timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _fail(f"{label} must include a timezone")
    return parsed.astimezone(timezone.utc).timestamp()


def _now_epoch(now: Any) -> float:
    if now is None:
        return time.time()
    if isinstance(now, datetime):
        if now.tzinfo is None or now.utcoffset() is None:
            _fail("now datetime must include a timezone")
        return now.astimezone(timezone.utc).timestamp()
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        _fail("now must be an epoch number or timezone-aware datetime")
    return float(now)


def _validate_static_bindings(bindings: Any, label: str) -> None:
    _exact_keys(bindings, _STATIC_KEYS, label)
    _digest_map(bindings["source_sha256"], f"{label}.source_sha256")
    _digest_map(bindings["input_sha256"], f"{label}.input_sha256")
    _digest(bindings["plan_sha256"], f"{label}.plan_sha256")
    _digest(bindings["cohort_sha256"], f"{label}.cohort_sha256")
    _nonempty_string(bindings["root_path"], f"{label}.root_path")
    _nonempty_string(bindings["profile"], f"{label}.profile")
    if bindings["retry_rules"] != RETRY_RULES:
        _fail(f"{label}.retry_rules is not the authorized exact rule")
    paths = bindings["normalization_paths"]
    if not isinstance(paths, list) or paths != NORMALIZATION_PATHS:
        _fail(f"{label}.normalization_paths is not the exact sorted authorized set")
    host_binding = bindings["host_binding"]
    _exact_keys(host_binding, {"physical_host_name", "logical_protected_workload", "resource_policy"},
                f"{label}.host_binding")
    expected_host_binding = {
        "physical_host_name": "MOTHERSHIP",
        "logical_protected_workload": "Haven",
        "resource_policy": "C100_E60_FINITE_COMMIT_LT88",
    }
    if host_binding != expected_host_binding:
        _fail(f"{label}.host_binding differs from the fixed production binding")
    _digest(bindings["production_config_sha256"], f"{label}.production_config_sha256")
    _digest(bindings["host_binding_config_sha256"], f"{label}.host_binding_config_sha256")


def _validate_string_map(value: Any, keys: set[str], label: str) -> None:
    _exact_keys(value, keys, label)
    for key, item in value.items():
        _nonempty_string(item, f"{label}.{key}")


def _validate_live_bindings(bindings: Any) -> None:
    _exact_keys(bindings, _LIVE_KEYS, "live_bindings")
    volume = bindings["volume"]
    _exact_keys(volume, _VOLUME_KEYS, "live_bindings.volume")
    _exact_keys(volume["mount"], _MOUNT_FIELDS, "live_bindings.volume.mount")
    for field in ("source", "target", "fstype", "uuid"):
        _nonempty_string(volume["mount"][field], f"live_bindings.volume.mount.{field}")
    options = volume["mount"]["options"]
    if (not isinstance(options, list) or not options
            or any(not isinstance(option, str) or not option for option in options)
            or options != sorted(set(options))):
        _fail("live_bindings.volume.mount.options must be a nonempty sorted unique string list")
    _exact_keys(volume["image"], _IMAGE_FIELDS, "live_bindings.volume.image")
    _nonempty_string(volume["image"]["path"], "live_bindings.volume.image.path")
    for field in ("size_bytes", "device", "inode"):
        _int_nonnegative(volume["image"][field], f"live_bindings.volume.image.{field}")
    _exact_keys(volume["loop"], _LOOP_FIELDS, "live_bindings.volume.loop")
    for field, item in volume["loop"].items():
        if field == "back_inode":
            _int_nonnegative(item, f"live_bindings.volume.loop.{field}")
        else:
            _nonempty_string(item, f"live_bindings.volume.loop.{field}")
    root = bindings["root_identity"]
    _exact_keys(root, _ROOT_IDENTITY_FIELDS, "live_bindings.root_identity")
    _nonempty_string(root["path"], "live_bindings.root_identity.path")
    _int_nonnegative(root["device"], "live_bindings.root_identity.device")
    _int_nonnegative(root["inode"], "live_bindings.root_identity.inode")
    _digest(bindings["state_sha256"], "live_bindings.state_sha256")


def _validate_validity(issued: Any, expires: Any, now: float, label: str,
                       max_duration: float | None, max_age: float | None) -> None:
    issued_epoch = _parse_timestamp(issued, f"{label}.issued_at")
    expires_epoch = _parse_timestamp(expires, f"{label}.expires_at")
    if expires_epoch <= issued_epoch:
        _fail(f"{label} validity interval must be positive")
    if max_duration is not None and expires_epoch - issued_epoch > max_duration:
        _fail(f"{label} validity interval exceeds {max_duration:g} seconds")
    if issued_epoch > now or now >= expires_epoch:
        _fail(f"{label} is future-dated or expired")
    if max_age is not None and now - issued_epoch > max_age:
        _fail(f"{label} is older than {max_age:g} seconds")


def _validate_certificate(certificate: Any, static_bindings: Any,
                          now: float, fixture: bool) -> None:
    _exact_keys(certificate, _CERTIFICATE_FIELDS, "certificate")
    if certificate["schema"] != CERTIFICATE_SCHEMA or certificate["status"] != "PASS":
        _fail("certificate schema or status is invalid")
    if type(certificate["revoked"]) is not bool or certificate["revoked"]:
        _fail("certificate must explicitly be unrevoked")
    if certificate["scope"] != APPLY_SCOPE:
        _fail("certificate scope is invalid")
    expected_reviewer = "FIXTURE" if fixture else "Gemini"
    expected_route = "DISPOSABLE" if fixture else "AGY"
    if certificate["reviewer_family"] != expected_reviewer or certificate["access_route"] != expected_route:
        _fail("certificate reviewer family or access route is invalid")
    _validate_validity(certificate["issued_at"], certificate["expires_at"], now,
                       "certificate", None, None)
    provenance = certificate["review_provenance"]
    _exact_keys(provenance, _PROVENANCE_FIELDS, "certificate.review_provenance")
    _digest(provenance["review_sha256"], "certificate.review_provenance.review_sha256")
    _nonempty_string(provenance["reviewer"], "certificate.review_provenance.reviewer")
    _validate_static_bindings(certificate["bindings"], "certificate.bindings")
    if certificate["bindings"] != static_bindings:
        _fail("certificate bindings do not exactly match static_bindings")


def _validate_resource(resource: Any, now: float) -> None:
    _exact_keys(resource, _RESOURCE_FIELDS, "admission.resource")
    for key in ("physical_host_name", "environment_host_name"):
        _nonempty_string(resource[key], f"admission.resource.{key}")
    if resource["physical_host_name"] != "MOTHERSHIP":
        _fail("resource receipt physical host must be MOTHERSHIP")
    if resource["environment_host_name"] != "MOTHERSHIP":
        _fail("resource receipt environment host must be MOTHERSHIP")
    if resource["logical_protected_workload"] != "Haven":
        _fail("resource receipt logical workload must be Haven")
    if resource["resource_policy"] != "C100_E60_FINITE_COMMIT_LT88":
        _fail("resource receipt policy must be the fixed C100/E60/finite-commit policy")
    _digest(resource["production_config_sha256"], "admission.resource.production_config_sha256")
    _digest(resource["host_binding_config_sha256"], "admission.resource.host_binding_config_sha256")
    observed = _parse_timestamp(resource["observed_at"], "admission.resource.observed_at")
    if observed > now or now - observed > 30:
        _fail("resource observation is future-dated or older than 30 seconds")
    for key, minimum in (("c_available_bytes", 100 * 1024**3),
                         ("e_available_bytes", 60 * 1024**3)):
        value = resource[key]
        if type(value) is not int or value < minimum:
            _fail(f"admission.resource.{key} is below its required minimum")
    commit = resource["commit_percent"]
    if isinstance(commit, bool) or not isinstance(commit, (int, float)) or not math.isfinite(commit) or not 0 <= commit < 88:
        _fail("admission.resource.commit_percent must be numeric and in [0, 88)")


def validate_pair(admission, certificate, static_bindings, live_bindings,
                  certificate_file_sha256, now=None, fixture=False):
    """Validate the R3 authority pair and the supplied current live binding.

    Returns ``True`` when every mandatory field, type, binding, and freshness
    condition passes. Raises ``ValueError`` otherwise. ``certificate_file_sha256``
    is the detached digest of the exact raw certificate file, supplied by the
    caller because this pure module performs no file I/O.
    """
    if type(fixture) is not bool:
        _fail("fixture must be a boolean")
    _digest(certificate_file_sha256, "certificate_file_sha256")
    _validate_static_bindings(static_bindings, "static_bindings")
    _validate_live_bindings(live_bindings)
    current = _now_epoch(now)

    _validate_certificate(certificate, static_bindings, current, fixture)

    _exact_keys(admission, _ADMISSION_FIELDS, "admission")
    if admission["schema"] != ADMISSION_SCHEMA or admission["status"] != "ADMITTED":
        _fail("admission schema or status is invalid")
    expected_issuer = "FIXTURE" if fixture else "SOL-1"
    if admission["issued_by"] != expected_issuer or admission["scope"] != APPLY_SCOPE:
        _fail("admission issuer or scope is invalid")
    if type(admission["revoked"]) is not bool or admission["revoked"]:
        _fail("admission must explicitly be unrevoked")
    _validate_validity(admission["issued_at"], admission["expires_at"], current,
                       "admission", 30, 30)
    if admission["certificate_sha256"] != certificate_file_sha256:
        _fail("admission certificate digest does not match the detached raw-file digest")
    _validate_static_bindings(admission["static_bindings"], "admission.static_bindings")
    if admission["static_bindings"] != static_bindings:
        _fail("admission static bindings do not exactly match supplied static bindings")
    _validate_live_bindings(admission["live_bindings"])
    if admission["live_bindings"] != live_bindings:
        _fail("admission live bindings do not exactly match supplied live bindings")
    _validate_resource(admission["resource"], current)
    resource = admission["resource"]
    host_binding = static_bindings["host_binding"]
    if (resource["physical_host_name"] != host_binding["physical_host_name"]
            or resource["logical_protected_workload"] != host_binding["logical_protected_workload"]
            or resource["resource_policy"] != host_binding["resource_policy"]
            or resource["production_config_sha256"] != static_bindings["production_config_sha256"]
            or resource["host_binding_config_sha256"] != static_bindings["host_binding_config_sha256"]):
        _fail("admission resource does not match the static host/config binding")
    return True
