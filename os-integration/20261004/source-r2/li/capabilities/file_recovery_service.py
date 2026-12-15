"""Explicit, operator-authorized recovery preparation for uncertain file edits."""
from __future__ import annotations

from dataclasses import dataclass
import base64
import hashlib
import json
import re
from typing import Any

from li.capabilities.file_recovery_contracts import (
    FileRecoveryError,
    file_recovery_record_digest,
    parse_recovery_state,
)
from li.capabilities.file_transaction_contracts import (
    parse_file_transaction_request,
    parse_file_undo_request,
)
from li.capabilities.windows_bindings import BindingError


PROPOSAL_SCHEMA_VERSION = "herizon.file-recovery-proposal/v1"
OPTIONS_SCHEMA_VERSION = "herizon.file-recovery-options/v1"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_REQUEST_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
_REASONS = {
    "operation": "RECOVERY_UNAVAILABLE_OPERATION",
    "changed": "RECOVERY_OBSERVATION_CHANGED",
    "unreceipted": "RECOVERY_UNRECEIPTED_ARTIFACT",
    "destroyed": "RECOVERY_IDENTITY_DESTROYED",
    "unsupported": "RECOVERY_STATE_UNSUPPORTED",
    "foreign": "RECOVERY_FOREIGN_ROLE",
}


def _object(value: Any, label: str) -> dict:
    if not isinstance(value, dict):
        raise FileRecoveryError(f"{label} must be an object")
    return value


def _id(value: Any, label: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise FileRecoveryError(f"{label} must be a stable ID")
    return value


def _requester(value: Any) -> dict:
    item = _object(value, "File recovery requester")
    if set(item) != {"kind", "id"} or item != {"kind": "operator_ui", "id": "desktop-main"}:
        raise FileRecoveryError("File recovery requires the trusted operator UI")
    return dict(item)


@dataclass(frozen=True)
class FileRecoveryProposal:
    request_key: str
    requester: dict
    conversation_id: str
    task_id: str
    transaction_id: str
    intent: str
    timeout_ms: int

    def to_dict(self) -> dict:
        return {
            "schema_version": PROPOSAL_SCHEMA_VERSION,
            "request_key": self.request_key,
            "requester": dict(self.requester),
            "conversation_id": self.conversation_id,
            "task_id": self.task_id,
            "transaction_id": self.transaction_id,
            "intent": self.intent,
            "timeout_ms": self.timeout_ms,
        }


def parse_file_recovery_proposal(payload: Any) -> FileRecoveryProposal:
    value = _object(payload, "File recovery proposal")
    expected = {
        "schema_version", "request_key", "requester", "conversation_id",
        "task_id", "transaction_id", "intent", "timeout_ms",
    }
    if set(value) != expected or value.get("schema_version") != PROPOSAL_SCHEMA_VERSION:
        raise FileRecoveryError("File recovery proposal fields or version are invalid")
    request_key = value["request_key"]
    if not isinstance(request_key, str) or _REQUEST_KEY.fullmatch(request_key) is None:
        raise FileRecoveryError("File recovery request key is invalid")
    intent = value["intent"]
    if intent not in {"finish", "cancel"}:
        raise FileRecoveryError("File recovery intent must be finish or cancel")
    timeout = value["timeout_ms"]
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 60_000:
        raise FileRecoveryError("File recovery timeout must be between 1 and 60000 ms")
    return FileRecoveryProposal(
        request_key=request_key,
        requester=_requester(value["requester"]),
        conversation_id=_id(value["conversation_id"], "Conversation ID"),
        task_id=_id(value["task_id"], "Task ID"),
        transaction_id=_id(value["transaction_id"], "Transaction ID"),
        intent=intent,
        timeout_ms=timeout,
    )


def parse_file_recovery_options(payload: Any) -> dict:
    value = _object(payload, "File recovery options request")
    expected = {"schema_version", "requester", "conversation_id", "task_id", "transaction_id"}
    if set(value) != expected or value.get("schema_version") != OPTIONS_SCHEMA_VERSION:
        raise FileRecoveryError("File recovery options fields or version are invalid")
    return {
        "requester": _requester(value["requester"]),
        "conversation_id": _id(value["conversation_id"], "Conversation ID"),
        "task_id": _id(value["task_id"], "Task ID"),
        "transaction_id": _id(value["transaction_id"], "Transaction ID"),
    }


def _step(kind, **values):
    return {"kind": kind, **values}


def _target(**values):
    result = {role: None for role in ("source", "destination", "stage", "backup", "quarantine")}
    result.update(values)
    return result


def _initial(role):
    return {"kind": "initial", "role": role}


class FileRecoveryService:
    def __init__(self, *, store, bindings, authority_validator, checkpoint_service=None):
        self.store = store
        self.bindings = bindings
        self._authority_validator = authority_validator
        self.checkpoint_service = checkpoint_service

    def material(
        self, *, task_id, transaction_id, recovery_id, ordinal, recovery_digest,
        execution_session, step_token,
    ) -> dict:
        if self.checkpoint_service is None:
            raise FileRecoveryError("File recovery checkpoint material is unavailable")
        try:
            authority = self.store.file_recovery_checkpoint_material(
                task_id=task_id, transaction_id=transaction_id,
                recovery_id=recovery_id, ordinal=ordinal,
                recovery_digest=recovery_digest, execution_session=execution_session,
                step_token=step_token,
            )
            content = self.checkpoint_service.vault.read_verified(
                authority["storage_ref"], expected_sha256=authority["sha256"],
                expected_bytes=authority["bytes"],
            )
        except (KeyError, OSError, TypeError, ValueError) as exc:
            raise FileRecoveryError(f"File recovery checkpoint material is unavailable: {exc}") from exc
        return {
            "sha256": authority["sha256"], "bytes": authority["bytes"],
            "content_base64": base64.b64encode(content).decode("ascii"),
        }

    def _authorize(self, proposal: dict, transaction: dict, request, authority_reference: str):
        task = self.store.get_task(proposal["task_id"])
        if (
            task["conversation_id"] != proposal["conversation_id"]
            or "write" not in task["capabilities"]
            or request.requester.to_public_dict() != {"kind": "operator_ui", "id": "desktop-main"}
        ):
            raise FileRecoveryError("File recovery does not match its authorized task")
        reference = _id(authority_reference, "Authority reference")
        for root_id in request.authority.root_ids:
            try:
                allowed = self._authority_validator(
                    reference=reference,
                    requester_kind="operator_ui",
                    requester_id="desktop-main",
                    conversation_id=proposal["conversation_id"],
                    project_id=root_id,
                ) is True
            except Exception as exc:
                raise FileRecoveryError(f"File recovery authority validation failed: {exc}") from exc
            if not allowed:
                raise FileRecoveryError("File recovery authority was denied")
        return task

    @staticmethod
    def _durable_step(steps: list[dict], kind: str, initial: dict) -> bool:
        for step in steps:
            receipt = step.get("receipt")
            evidence = receipt.get("evidence") if isinstance(receipt, dict) else None
            after = evidence.get("after") if isinstance(evidence, dict) and "after" in evidence else evidence
            if step.get("kind") == kind and step.get("state") == "applied" and isinstance(after, dict):
                canonical = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                if step.get("receipt_sha256") != hashlib.sha256(canonical.encode("utf-8")).hexdigest():
                    continue
                mapped = {
                    ("stage" if key == "staged" else key): value
                    for key, value in after.items()
                    if ("stage" if key == "staged" else key) in initial
                }
                if mapped and all(initial[key] == value for key, value in mapped.items()):
                    return True
        return False

    def _durable_facts(self, transaction, request) -> list[dict]:
        facts = [request.source.precondition.to_public_dict()]
        if request.destination is not None and request.destination.precondition.file is not None:
            facts.append(request.destination.precondition.file.to_public_dict())
        result = transaction.get("result")
        if isinstance(result, dict):
            for key in ("source_postcondition", "destination_postcondition"):
                if isinstance(result.get(key), dict):
                    facts.append(result[key])
        all_steps = [
            *self.store.file_transaction_steps(request.task_id, request.transaction_id),
            *self.store.file_transaction_undo_steps(request.task_id, request.transaction_id),
        ]
        for step in all_steps:
            receipt = step.get("receipt")
            if step.get("state") != "applied" or not isinstance(receipt, dict):
                continue
            canonical = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            if step.get("receipt_sha256") != hashlib.sha256(canonical.encode("utf-8")).hexdigest():
                continue
            evidence = receipt.get("evidence")
            if isinstance(evidence, dict) and isinstance(evidence.get("after"), dict):
                evidence = evidence["after"]
            if isinstance(evidence, dict):
                for value in evidence.values():
                    if isinstance(value, dict) and set(value) == {
                        "sha256", "bytes", "mtime_ns", "file_identity"
                    }:
                        facts.append(value)
        for checkpoint in self.store.file_transaction_checkpoints(
            request.task_id, request.transaction_id
        ):
            metadata = checkpoint.get("metadata")
            if checkpoint.get("state") == "verified" and isinstance(metadata, dict):
                value = metadata.get("file")
                if isinstance(value, dict):
                    facts.append(value)
        return facts

    def _resolve(self, values: dict, *, authority_reference: str):
        try:
            transaction = self.store.get_file_transaction(values["task_id"], values["transaction_id"])
        except KeyError as exc:
            raise FileRecoveryError("Unknown file transaction") from exc
        if transaction["state"] != "uncertain":
            raise FileRecoveryError("Only an uncertain file transaction can be recovered")
        request = parse_file_transaction_request(transaction["request"])
        self._authorize(values, transaction, request, authority_reference)
        events = self.store.file_transaction_events(values["task_id"], values["transaction_id"])
        anchor = next((event for event in reversed(events) if event["kind"] == "reconciliation_observed"), None)
        if anchor is None or not isinstance(anchor.get("payload"), dict) or anchor["payload"].get("receipt") is not None:
            raise FileRecoveryError("File recovery requires an inconclusive reconciliation observation")
        recovery_barrier = next((
            event for event in reversed(events)
            if event["kind"] == "recovery_interrupted" or (
                event["kind"] == "recovery_receipt"
                and isinstance(event.get("payload"), dict)
                and event["payload"].get("effect_state") == "uncertain"
            )
        ), None)
        if recovery_barrier is not None and anchor["id"] <= recovery_barrier["id"]:
            raise FileRecoveryError(
                "File recovery requires a fresh reconciliation observation after recovery uncertainty"
            )
        mode = anchor["payload"].get("mode")
        if mode not in {"apply", "undo"}:
            raise FileRecoveryError("File recovery uncertainty mode is invalid")
        recovery_id = "recovery:" + hashlib.sha256(
            f"{values['task_id']}:{values['transaction_id']}:{anchor['payload_sha256']}".encode("utf-8")
        ).hexdigest()[:32]
        same_anchor = next((
            recovery for recovery in self.store.file_recoveries(
                values["task_id"], values["transaction_id"]
            )
            if recovery["anchor_digest"] == anchor["payload_sha256"]
        ), None)
        if same_anchor is not None and same_anchor["state"] in {
            "recovering", "uncertain", "conflict"
        }:
            raise FileRecoveryError(
                "File recovery is locked until a fresh reconciliation observation"
            )
        undo = None
        if mode == "undo":
            if transaction.get("undo_request") is None:
                raise FileRecoveryError("File recovery undo lineage is unavailable")
            undo = parse_file_undo_request(transaction["undo_request"])
        observed = anchor["payload"].get("observation")
        if not isinstance(observed, dict):
            raise FileRecoveryError("File recovery anchor observation is invalid")
        anchor_state = {
            "source": observed.get("source"),
            "destination": observed.get("destination"),
            "stage": observed.get("staged"),
            "backup": observed.get("backup"),
            "quarantine": observed.get("quarantine"),
        }
        try:
            context = self.bindings.file_recovery_context(
                request, recovery_id=recovery_id, mode=mode,
                expected_state=anchor_state,
                **({"undo_id": undo.undo_id} if undo is not None else {}),
            )
        except (BindingError, OSError) as exc:
            raise FileRecoveryError(f"File recovery observation failed: {exc}") from exc
        initial = parse_recovery_state(context["initial_state"])
        if initial != anchor_state:
            raise FileRecoveryError(_REASONS["changed"])
        if initial["quarantine"] is not None:
            raise FileRecoveryError(_REASONS["foreign"])
        return transaction, request, undo, anchor, mode, recovery_id, context, initial

    @staticmethod
    def _make_plan(initial: dict, mutations):
        steps = [_step("validate_recovery_state"), *mutations,
                 _step("verify_recovery_state")]
        symbols = {role: role if initial[role] is not None else None for role in initial}
        for mutation in mutations:
            if mutation["kind"] == "stage_recovery_material":
                if symbols["stage"] is not None:
                    raise FileRecoveryError("File recovery stage material would collide")
                symbols["stage"] = "created_stage"
            elif mutation["kind"] == "rename_recovery_role":
                source, _, destination = mutation["transition"].partition("_to_")
                if symbols[source] is None or symbols[destination] is not None:
                    raise FileRecoveryError("File recovery plan is not collision refusing")
                symbols[destination], symbols[source] = symbols[source], None
            elif mutation["kind"] == "remove_recovery_role":
                if symbols[mutation["role"]] is None:
                    raise FileRecoveryError("File recovery plan removes an absent role")
                symbols[mutation["role"]] = None
        target = {
            role: None if symbol is None else (
                {"kind": "created_stage"} if symbol == "created_stage" else _initial(symbol)
            )
            for role, symbol in symbols.items()
        }
        return steps, target

    def _plans(self, transaction, request, mode: str, initial: dict):
        operation = request.operation
        policy = "none" if request.destination is None else request.destination.policy
        move_mode = (
            self.store.file_transaction_move_mode(request.task_id, request.transaction_id)
            if operation == "move" else None
        )
        steps = (
            self.store.file_transaction_steps(request.task_id, request.transaction_id)
            if mode == "apply" else
            self.store.file_transaction_undo_steps(request.task_id, request.transaction_id)
        )
        durable_facts = self._durable_facts(transaction, request)
        occupancy = tuple(initial[role] is not None for role in
                          ("source", "destination", "stage", "backup", "quarantine"))
        rn = lambda transition: _step("rename_recovery_role", transition=transition)
        rm = lambda role: _step("remove_recovery_role", role=role)
        source_fact = request.source.precondition.to_public_dict()
        stage_source_checkpoint = _step(
            "stage_recovery_material",
            material={
                "kind": "content", "sha256": source_fact["sha256"],
                "bytes": source_fact["bytes"],
            },
        )
        rows = []
        if mode == "apply" and operation == "edit":
            rows = [
                ("stage_edit", (1, 0, 1, 0, 0), [rn("source_to_backup"), rn("stage_to_source"), rm("backup")], [rm("stage")]),
                ("park_source", (0, 0, 1, 1, 0), [rn("stage_to_source"), rm("backup")], [rn("backup_to_source"), rm("stage")]),
                ("publish_edit", (1, 0, 0, 1, 0), [rm("backup")], [rn("source_to_quarantine"), rn("backup_to_source"), rm("quarantine")]),
            ]
        elif mode == "undo" and operation == "edit":
            rows = [
                ("stage_checkpoint_restore", (1, 0, 1, 0, 0), [rn("source_to_backup"), rn("stage_to_source"), rm("backup")], [rm("stage")]),
                ("park_edit_postimage", (0, 0, 1, 1, 0), [rn("stage_to_source"), rm("backup")], [rn("backup_to_source"), rm("stage")]),
                ("publish_checkpoint_restore", (1, 0, 0, 1, 0), [rm("backup")], [rn("source_to_quarantine"), rn("backup_to_source"), rm("quarantine")]),
            ]
        elif mode == "apply" and policy == "refuse" and operation == "copy":
            rows = [
                ("copy_stage", (1, 0, 1, 0, 0), [rn("stage_to_destination")], [rm("stage")]),
                ("publish_destination", (1, 1, 0, 0, 0), [], [rm("destination")]),
            ]
        elif mode == "apply" and policy == "refuse" and operation in {"rename", "move"} and move_mode != "saga":
            rows = [
                ("checkpoint_source", (1, 0, 0, 0, 0), [rn("source_to_destination")], []),
                ("rename_source", (0, 1, 0, 0, 0), [], [rn("destination_to_source")]),
            ]
        elif mode == "apply" and policy == "refuse" and operation == "move":
            rows = [
                ("copy_stage", (1, 0, 1, 0, 0), [rn("stage_to_destination"), rm("source")], [rm("stage")]),
                ("publish_destination", (1, 1, 0, 0, 0), [rm("source")], [rm("destination")]),
                ("remove_source", (0, 1, 0, 0, 0), [], [stage_source_checkpoint, rn("stage_to_source"), rm("destination")]),
            ]
        elif mode == "apply" and policy == "replace" and operation == "copy":
            rows = [
                ("copy_stage", (1, 1, 1, 0, 0), [rn("destination_to_backup"), rn("stage_to_destination")], [rm("stage")]),
                ("park_destination", (1, 0, 1, 1, 0), [rn("stage_to_destination")], [rn("backup_to_destination"), rm("stage")]),
                ("publish_destination", (1, 1, 0, 1, 0), [], [rn("destination_to_quarantine"), rn("backup_to_destination"), rm("quarantine")]),
            ]
        elif mode == "apply" and policy == "replace" and operation in {"rename", "move"} and move_mode != "saga":
            rows = [
                ("checkpoint_destination", (1, 1, 0, 0, 0), [rn("destination_to_backup"), rn("source_to_destination")], []),
                ("park_destination", (1, 0, 0, 1, 0), [rn("source_to_destination")], [rn("backup_to_destination")]),
                ("rename_source", (0, 1, 0, 1, 0), [], [rn("destination_to_source"), rn("backup_to_destination")]),
            ]
        elif mode == "apply" and policy == "replace" and operation == "move":
            rows = [
                ("copy_stage", (1, 1, 1, 0, 0), [rn("destination_to_backup"), rn("stage_to_destination"), rm("source")], [rm("stage")]),
                ("park_destination", (1, 0, 1, 1, 0), [rn("stage_to_destination"), rm("source")], [rn("backup_to_destination"), rm("stage")]),
                ("publish_destination", (1, 1, 0, 1, 0), [rm("source")], [rn("destination_to_quarantine"), rn("backup_to_destination"), rm("quarantine")]),
                ("remove_source", (0, 1, 0, 1, 0), [], [stage_source_checkpoint, rn("stage_to_source"), rn("destination_to_quarantine"), rn("backup_to_destination"), rm("quarantine")]),
            ]
        elif mode == "undo" and policy == "refuse" and operation == "copy":
            rows = [
                ("validate_owned_postimage", (1, 1, 0, 0, 0), [rm("destination")], []),
                ("remove_destination", (1, 0, 0, 0, 0), [], None),
            ]
        elif mode == "undo" and policy == "refuse" and operation in {"rename", "move"} and move_mode != "saga":
            rows = [
                ("validate_owned_postimage", (0, 1, 0, 0, 0), [rn("destination_to_source")], []),
                ("restore_source", (1, 0, 0, 0, 0), [], [rn("source_to_destination")]),
            ]
        elif mode == "undo" and policy == "refuse" and operation == "move":
            rows = [
                ("stage_source_restore", (0, 1, 1, 0, 0), [rn("stage_to_source"), rm("destination")], [rm("stage")]),
                ("publish_source_restore", (1, 1, 0, 0, 0), [rm("destination")], [rm("source")]),
                ("remove_owned_destination", (1, 0, 0, 0, 0), [], [stage_source_checkpoint, rn("stage_to_destination"), rm("source")]),
            ]
        elif mode == "undo" and policy == "replace" and operation == "copy":
            rows = [
                ("validate_owned_postimage", (1, 1, 0, 1, 0), [rn("destination_to_quarantine"), rn("backup_to_destination"), rm("quarantine")], []),
                ("park_owned_destination", (1, 0, 0, 1, 1), [rn("backup_to_destination"), rm("quarantine")], [rn("quarantine_to_destination")]),
                ("restore_destination", (1, 1, 0, 0, 1), [rm("quarantine")], [rn("destination_to_backup"), rn("quarantine_to_destination")]),
                ("remove_undo_quarantine", (1, 1, 0, 0, 0), [], None),
            ]
        elif mode == "undo" and policy == "replace" and operation in {"rename", "move"} and move_mode != "saga":
            rows = [
                ("validate_owned_postimage", (0, 1, 0, 1, 0), [rn("destination_to_source"), rn("backup_to_destination")], []),
                ("restore_source", (1, 0, 0, 1, 0), [rn("backup_to_destination")], [rn("source_to_destination")]),
                ("restore_destination", (1, 1, 0, 0, 0), [], [rn("destination_to_backup"), rn("source_to_destination")]),
            ]
        elif mode == "undo" and policy == "replace" and operation == "move":
            rows = [
                ("stage_source_restore", (0, 1, 1, 1, 0), [rn("stage_to_source"), rn("destination_to_quarantine"), rn("backup_to_destination"), rm("quarantine")], [rm("stage")]),
                ("publish_source_restore", (1, 1, 0, 1, 0), [rn("destination_to_quarantine"), rn("backup_to_destination"), rm("quarantine")], [rm("source")]),
                ("park_owned_destination", (1, 0, 0, 1, 1), [rn("backup_to_destination"), rm("quarantine")], [rn("quarantine_to_destination"), rm("source")]),
                ("restore_destination", (1, 1, 0, 0, 1), [rm("quarantine")], [rn("destination_to_backup"), rn("quarantine_to_destination"), rm("source")]),
                ("remove_undo_quarantine", (1, 1, 0, 0, 0), [], [stage_source_checkpoint, rn("destination_to_backup"), rn("stage_to_destination"), rm("source")]),
            ]
        for _durable_kind, expected_occupancy, finish, cancel in rows:
            if occupancy == tuple(bool(value) for value in expected_occupancy):
                if any(
                    value is not None and value not in durable_facts
                    for value in initial.values()
                ):
                    return {"finish": None, "cancel": None}, {
                        "finish": _REASONS["unreceipted"], "cancel": _REASONS["unreceipted"]
                    }
                plans = {"finish": self._make_plan(initial, finish),
                         "cancel": None if cancel is None else self._make_plan(initial, cancel)}
                reasons = {"finish": None,
                           "cancel": None if cancel is not None else _REASONS["destroyed"]}
                return plans, reasons
        reason = _REASONS["destroyed"] if initial["stage"] is None and initial["backup"] is None and initial["quarantine"] is None else _REASONS["unsupported"]
        return {"finish": None, "cancel": None}, {"finish": reason, "cancel": reason}

    def options(self, payload: Any, *, authority_reference: str) -> dict:
        values = parse_file_recovery_options(payload)
        transaction, request, _, anchor, mode, _, _, initial = self._resolve(
            values, authority_reference=authority_reference
        )
        plans, reasons = self._plans(transaction, request, mode, initial)
        choices = {
            intent: {"available": plans[intent] is not None, "reason": reasons[intent]}
            for intent in ("finish", "cancel")
        }
        return {"mode": mode, "anchor_digest": anchor["payload_sha256"], "choices": choices}

    def prepare(self, payload: Any, *, authority_reference: str) -> dict:
        proposal = parse_file_recovery_proposal(payload)
        values = proposal.to_dict()
        transaction, request, undo, anchor, mode, recovery_id, context, initial = self._resolve(
            values, authority_reference=authority_reference
        )
        plans, reasons = self._plans(transaction, request, mode, initial)
        if plans[proposal.intent] is None:
            raise FileRecoveryError(reasons[proposal.intent])
        steps, target = plans[proposal.intent]
        recovery = {
            "schema_version": "herizon.files.recovery/v1",
            "recovery_id": recovery_id,
            "task_id": proposal.task_id,
            "transaction_id": proposal.transaction_id,
            "request_digest": request.digest,
            "undo_digest": None if undo is None else undo.digest,
            "mode": mode,
            "intent": proposal.intent,
            "operation": request.operation,
            "destination_policy": (
                "none" if request.destination is None else request.destination.policy
            ),
            "move_mode": (
                self.store.file_transaction_move_mode(
                    request.task_id, request.transaction_id
                ) if request.operation == "move" else None
            ),
            "anchor_digest": anchor["payload_sha256"],
            "roots": context["roots"],
            "bindings": context["bindings"],
            "initial_state": initial,
            "target_state": target,
            "steps": steps,
        }
        recovery_digest = file_recovery_record_digest(recovery)
        try:
            record, admitted = self.store.prepare_file_recovery(
                proposal.to_dict(), recovery, recovery_digest
            )
            grant = self.bindings.file_recovery_execution_grant(
                recovery, timeout_ms=proposal.timeout_ms
            )
        except (KeyError, PermissionError, TypeError, ValueError, BindingError) as exc:
            raise FileRecoveryError(f"File recovery could not be prepared: {exc}") from exc
        return {
            "admitted": admitted,
            "recovery": record,
            "steps": self.store.file_recovery_steps(proposal.task_id, recovery_id),
            "execution_grant": grant,
        }


__all__ = [
    "FileRecoveryError", "FileRecoveryProposal", "FileRecoveryService",
    "OPTIONS_SCHEMA_VERSION", "PROPOSAL_SCHEMA_VERSION",
    "parse_file_recovery_options", "parse_file_recovery_proposal",
]
