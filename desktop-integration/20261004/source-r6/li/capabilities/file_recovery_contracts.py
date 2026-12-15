"""Private, strict contracts for explicit file-transaction recovery."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any


RECOVERY_ROLES = ("source", "destination", "stage", "backup", "quarantine")
RECOVERY_TRANSITIONS = {
    "source_to_destination": ("source", "destination"),
    "destination_to_source": ("destination", "source"),
    "source_to_backup": ("source", "backup"),
    "destination_to_backup": ("destination", "backup"),
    "backup_to_source": ("backup", "source"),
    "backup_to_destination": ("backup", "destination"),
    "stage_to_source": ("stage", "source"),
    "stage_to_destination": ("stage", "destination"),
    "source_to_quarantine": ("source", "quarantine"),
    "destination_to_quarantine": ("destination", "quarantine"),
    "quarantine_to_source": ("quarantine", "source"),
    "quarantine_to_destination": ("quarantine", "destination"),
}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_FILE_IDENTITY = re.compile(r"fs:[0-9a-f]+:[0-9a-f]+\Z")


class FileRecoveryError(ValueError):
    """Raised when recovery input cannot be proved safe and exact."""


def _object(value: Any, label: str) -> dict:
    if not isinstance(value, dict):
        raise FileRecoveryError(f"{label} must be an object")
    return value


def _exact(value: dict, keys, label: str) -> None:
    if set(value) != set(keys):
        raise FileRecoveryError(f"{label} fields are invalid")


def _id(value: Any, label: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise FileRecoveryError(f"{label} must be a stable ID")
    return value


def _digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise FileRecoveryError(f"{label} must be a lowercase SHA-256")
    return value


def parse_recovery_fact(value: Any, label: str = "File recovery fact") -> dict:
    item = _object(value, label)
    _exact(item, ("sha256", "bytes", "mtime_ns", "file_identity"), label)
    digest = _digest(item["sha256"], f"{label} SHA-256")
    count = item["bytes"]
    if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 1_048_576:
        raise FileRecoveryError(f"{label} byte count is invalid")
    mtime = item["mtime_ns"]
    if not isinstance(mtime, str) or re.fullmatch(r"(?:0|[1-9][0-9]{0,19})", mtime) is None:
        raise FileRecoveryError(f"{label} mtime is invalid")
    identity = item["file_identity"]
    if not isinstance(identity, str) or _FILE_IDENTITY.fullmatch(identity) is None:
        raise FileRecoveryError(f"{label} identity is invalid")
    return {"sha256": digest, "bytes": count, "mtime_ns": mtime, "file_identity": identity}


def parse_recovery_state(value: Any, label: str = "File recovery state") -> dict:
    item = _object(value, label)
    _exact(item, RECOVERY_ROLES, label)
    return {
        role: None if item[role] is None else parse_recovery_fact(item[role], f"{label} {role}")
        for role in RECOVERY_ROLES
    }


def parse_recovery_target(value: Any) -> dict:
    item = _object(value, "File recovery target state")
    _exact(item, RECOVERY_ROLES, "File recovery target state")
    result = {}
    for role in RECOVERY_ROLES:
        target = item[role]
        if target is None:
            result[role] = None
            continue
        target = _object(target, f"File recovery {role} target")
        kind = target.get("kind")
        if kind == "initial":
            _exact(target, ("kind", "role"), f"File recovery {role} target")
            if target["role"] not in RECOVERY_ROLES:
                raise FileRecoveryError("File recovery initial target role is invalid")
            result[role] = {"kind": "initial", "role": target["role"]}
        elif kind == "exact":
            _exact(target, ("kind", "fact"), f"File recovery {role} target")
            result[role] = {"kind": "exact", "fact": parse_recovery_fact(target["fact"])}
        elif kind == "created_stage":
            _exact(target, ("kind",), f"File recovery {role} target")
            result[role] = {"kind": "created_stage"}
        else:
            raise FileRecoveryError("File recovery target kind is invalid")
    return result


def parse_recovery_step(value: Any) -> dict:
    step = _object(value, "File recovery step")
    kind = step.get("kind")
    if kind in {"validate_recovery_state", "verify_recovery_state"}:
        _exact(step, ("kind",), "File recovery step")
        return {"kind": kind}
    if kind == "rename_recovery_role":
        _exact(step, ("kind", "transition"), "File recovery step")
        if step["transition"] not in RECOVERY_TRANSITIONS:
            raise FileRecoveryError("File recovery transition is invalid")
        return {"kind": kind, "transition": step["transition"]}
    if kind == "remove_recovery_role":
        _exact(step, ("kind", "role"), "File recovery step")
        if step["role"] not in RECOVERY_ROLES:
            raise FileRecoveryError("File recovery removal role is invalid")
        return {"kind": kind, "role": step["role"]}
    if kind == "stage_recovery_material":
        _exact(step, ("kind", "material"), "File recovery step")
        material = _object(step["material"], "File recovery material")
        if material.get("kind") == "role":
            _exact(material, ("kind", "role", "sha256", "bytes"), "File recovery material")
            if material["role"] not in {"source", "destination"}:
                raise FileRecoveryError("File recovery material role is invalid")
        else:
            _exact(material, ("kind", "sha256", "bytes"), "File recovery material")
            if material.get("kind") != "content":
                raise FileRecoveryError("File recovery material kind is invalid")
        _digest(material["sha256"], "File recovery material SHA-256")
        if isinstance(material["bytes"], bool) or not isinstance(material["bytes"], int) or not 0 <= material["bytes"] <= 1_048_576:
            raise FileRecoveryError("File recovery material byte count is invalid")
        return {"kind": kind, "material": dict(material)}
    raise FileRecoveryError("File recovery step kind is invalid")


def parse_recovery_context(value: Any) -> dict:
    item = _object(value, "File recovery context")
    required = {
        "recovery_id", "task_id", "transaction_id", "anchor_digest", "mode", "intent",
        "initial_state", "target_state", "steps",
    }
    if not required.issubset(item):
        raise FileRecoveryError("File recovery context fields are invalid")
    mode = item["mode"]
    intent = item["intent"]
    if mode not in {"apply", "undo"} or intent not in {"finish", "cancel"}:
        raise FileRecoveryError("File recovery context mode is invalid")
    steps = item["steps"]
    if not isinstance(steps, list) or not 2 <= len(steps) <= 16:
        raise FileRecoveryError("File recovery step plan is invalid")
    parsed_steps = [parse_recovery_step(step) for step in steps]
    if parsed_steps[0]["kind"] != "validate_recovery_state" or parsed_steps[-1]["kind"] != "verify_recovery_state":
        raise FileRecoveryError("File recovery plan endpoints are invalid")
    result = {
        "recovery_id": _id(item["recovery_id"], "Recovery ID"),
        "task_id": _id(item["task_id"], "Task ID"),
        "transaction_id": _id(item["transaction_id"], "Transaction ID"),
        "anchor_digest": _digest(item["anchor_digest"], "Recovery anchor digest"),
        "mode": mode,
        "intent": intent,
        "initial_state": parse_recovery_state(item["initial_state"]),
        "target_state": parse_recovery_target(item["target_state"]),
        "steps": parsed_steps,
    }
    if "recovery_digest" in item:
        result["recovery_digest"] = _digest(item["recovery_digest"], "Recovery digest")
    return result


def file_recovery_record_digest(value: Any) -> str:
    record = _object(value, "File recovery record")
    fields = (
        "schema_version", "recovery_id", "task_id", "transaction_id", "request_digest",
        "undo_digest", "mode", "intent", "operation", "destination_policy", "move_mode",
        "anchor_digest", "roots", "bindings", "initial_state", "target_state", "steps",
    )
    _exact(record, fields, "File recovery record")
    if record["schema_version"] != "herizon.files.recovery/v1":
        raise FileRecoveryError("Unsupported file recovery record version")
    for key in ("recovery_id", "task_id", "transaction_id"):
        _id(record[key], key)
    _digest(record["request_digest"], "Recovery request digest")
    _digest(record["anchor_digest"], "Recovery anchor digest")
    if record["undo_digest"] is not None:
        _digest(record["undo_digest"], "Recovery undo digest")
    if record["mode"] not in {"apply", "undo"} or record["intent"] not in {"finish", "cancel"}:
        raise FileRecoveryError("File recovery record mode is invalid")
    if (record["mode"] == "undo") != (record["undo_digest"] is not None):
        raise FileRecoveryError("File recovery undo lineage is invalid")
    if record["operation"] not in {"edit", "copy", "move", "rename"}:
        raise FileRecoveryError("File recovery operation is invalid")
    if record["destination_policy"] not in {"none", "refuse", "replace"}:
        raise FileRecoveryError("File recovery destination policy is invalid")
    if record["operation"] == "move":
        if record["move_mode"] not in {"atomic", "saga"}:
            raise FileRecoveryError("File recovery move mode is invalid")
    elif record["move_mode"] is not None:
        raise FileRecoveryError("File recovery move mode must be null")
    if not isinstance(record["roots"], list) or not 1 <= len(record["roots"]) <= 2:
        raise FileRecoveryError("File recovery roots are invalid")
    bindings = _object(record["bindings"], "File recovery bindings")
    _exact(bindings, RECOVERY_ROLES, "File recovery bindings")
    parse_recovery_state(record["initial_state"])
    parse_recovery_target(record["target_state"])
    context = dict(record)
    parse_recovery_context(context)
    canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _target_fact(context: dict, role: str, created_stage: dict | None = None):
    target = context["target_state"][role]
    if target is None:
        return None
    if target["kind"] == "initial":
        return context["initial_state"][target["role"]]
    if target["kind"] == "exact":
        return target["fact"]
    return created_stage


def recovery_target_matches(context: dict, state: dict, created_stage: dict | None = None) -> bool:
    return all(state[role] == _target_fact(context, role, created_stage) for role in RECOVERY_ROLES)


def parse_file_recovery_step_receipt(payload: Any, recovery: Any) -> dict:
    context = parse_recovery_context(recovery)
    value = _object(payload, "File recovery step receipt")
    _exact(value, (
        "schema_version", "recovery_id", "task_id", "transaction_id", "anchor_digest", "recovery_digest",
        "ordinal", "step", "verification", "evidence",
    ), "File recovery step receipt")
    if value["schema_version"] != "herizon.files.recovery-step-receipt/v1":
        raise FileRecoveryError("Unsupported file recovery step receipt version")
    for key in ("recovery_id", "task_id", "transaction_id", "anchor_digest", "recovery_digest"):
        if value[key] != context[key]:
            raise FileRecoveryError("File recovery step receipt lineage does not match")
    ordinal = value["ordinal"]
    if isinstance(ordinal, bool) or not isinstance(ordinal, int) or not 0 <= ordinal < len(context["steps"]):
        raise FileRecoveryError("File recovery step receipt ordinal is invalid")
    step = parse_recovery_step(value["step"])
    if step != context["steps"][ordinal] or value["verification"] != "CONFIRMED":
        raise FileRecoveryError("File recovery step receipt does not match its plan")
    evidence = _object(value["evidence"], "File recovery step evidence")
    _exact(evidence, ("before", "after"), "File recovery step evidence")
    before = parse_recovery_state(evidence["before"], "File recovery step before state")
    after = parse_recovery_state(evidence["after"], "File recovery step after state")
    kind = step["kind"]
    changed = set()
    if kind in {"validate_recovery_state", "verify_recovery_state"}:
        if before != after:
            raise FileRecoveryError("File recovery observation step mutated state")
    elif kind == "rename_recovery_role":
        source, destination = RECOVERY_TRANSITIONS[step["transition"]]
        changed = {source, destination}
        if before[source] is None or before[destination] is not None or after[source] is not None or after[destination] != before[source]:
            raise FileRecoveryError("File recovery rename evidence is invalid")
    elif kind == "remove_recovery_role":
        changed = {step["role"]}
        if before[step["role"]] is None or after[step["role"]] is not None:
            raise FileRecoveryError("File recovery removal evidence is invalid")
    else:
        changed = {"stage"}
        material = step["material"]
        if before["stage"] is not None or after["stage"] is None or after["stage"]["sha256"] != material["sha256"] or after["stage"]["bytes"] != material["bytes"]:
            raise FileRecoveryError("File recovery stage evidence is invalid")
    if any(before[role] != after[role] for role in RECOVERY_ROLES if role not in changed):
        raise FileRecoveryError("File recovery step changed an unrelated role")
    return {
        "schema_version": value["schema_version"],
        "recovery_id": context["recovery_id"], "task_id": context["task_id"],
        "transaction_id": context["transaction_id"], "anchor_digest": context["anchor_digest"],
        "recovery_digest": context["recovery_digest"],
        "ordinal": ordinal, "step": step, "verification": "CONFIRMED",
        "evidence": {"before": before, "after": after},
    }


def parse_file_recovery_receipt(payload: Any, recovery: Any) -> dict:
    context = parse_recovery_context(recovery)
    value = _object(payload, "File recovery receipt")
    _exact(value, (
        "schema_version", "recovery_id", "task_id", "transaction_id", "anchor_digest", "recovery_digest",
        "mode", "intent", "effect_state", "final_state", "verification", "error_code",
    ), "File recovery receipt")
    if value["schema_version"] != "herizon.files.recovery-receipt/v1":
        raise FileRecoveryError("Unsupported file recovery receipt version")
    for key in ("recovery_id", "task_id", "transaction_id", "anchor_digest", "recovery_digest", "mode", "intent"):
        if value[key] != context[key]:
            raise FileRecoveryError("File recovery receipt lineage does not match")
    final_state = parse_recovery_state(value["final_state"], "File recovery final state")
    if value["effect_state"] == "recovered":
        if value["verification"] != "PASS" or value["error_code"] is not None or not recovery_target_matches(context, final_state):
            raise FileRecoveryError("Recovered file recovery receipt is not verified")
    elif value["effect_state"] == "uncertain":
        if value["verification"] != "UNCERTAIN" or value["error_code"] != "NATIVE_RECOVERY_UNCERTAIN":
            raise FileRecoveryError("Uncertain file recovery receipt is invalid")
    else:
        raise FileRecoveryError("File recovery receipt effect state is invalid")
    return {
        "schema_version": value["schema_version"], "recovery_id": context["recovery_id"],
        "task_id": context["task_id"], "transaction_id": context["transaction_id"],
        "anchor_digest": context["anchor_digest"], "recovery_digest": context["recovery_digest"],
        "mode": context["mode"],
        "intent": context["intent"], "effect_state": value["effect_state"],
        "final_state": final_state, "verification": value["verification"],
        "error_code": value["error_code"],
    }


__all__ = [
    "FileRecoveryError", "RECOVERY_ROLES", "RECOVERY_TRANSITIONS", "file_recovery_record_digest",
    "parse_file_recovery_receipt", "parse_file_recovery_step_receipt",
    "parse_recovery_context", "parse_recovery_fact", "parse_recovery_state",
    "parse_recovery_step", "parse_recovery_target", "recovery_target_matches",
]
