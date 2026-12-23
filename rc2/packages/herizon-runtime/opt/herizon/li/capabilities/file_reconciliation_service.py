from __future__ import annotations

import hashlib
import re
from typing import Any, Callable, Mapping, TYPE_CHECKING

from li.capabilities.file_transaction_contracts import (
    FilePrecondition,
    parse_file_transaction_receipt,
    parse_file_transaction_request,
    parse_file_undo_receipt,
    parse_file_undo_request,
)
from li.capabilities.windows_bindings import BindingError, WindowsBindingRegistry

if TYPE_CHECKING:
    from li.work_store import WorkStore


RECONCILIATION_SCHEMA_VERSION = "herizon.file-transaction-reconciliation/v1"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
AuthorityValidator = Callable[..., bool]


class FileReconciliationError(ValueError):
    """Raised when an uncertain transaction cannot be safely reobserved."""


def _id(value: Any, label: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise FileReconciliationError(f"{label} must be a stable ID")
    return value


def parse_file_reconciliation_proposal(payload: Any) -> dict[str, str]:
    if not isinstance(payload, Mapping) or set(payload) != {
        "schema_version", "requester", "conversation_id", "task_id",
        "transaction_id",
    }:
        raise FileReconciliationError("File reconciliation proposal fields are invalid")
    if payload["schema_version"] != RECONCILIATION_SCHEMA_VERSION:
        raise FileReconciliationError("Unsupported file reconciliation proposal version")
    requester = payload["requester"]
    if requester != {"kind": "operator_ui", "id": "desktop-main"}:
        raise FileReconciliationError(
            "File reconciliation requires the trusted operator UI"
        )
    return {
        "conversation_id": _id(payload["conversation_id"], "Conversation ID"),
        "task_id": _id(payload["task_id"], "Task ID"),
        "transaction_id": _id(payload["transaction_id"], "Transaction ID"),
    }


def _fact(value: FilePrecondition | None) -> dict[str, object] | None:
    return None if value is None else value.to_public_dict()


def _same_content(
    observed: dict[str, object] | None, expected: dict[str, object]
) -> bool:
    return (
        observed is not None
        and observed.get("sha256") == expected.get("sha256")
        and observed.get("bytes") == expected.get("bytes")
    )


def _edit_artifact_ref(document_ref: str, role: str, lineage_id: str) -> str:
    leaf = f".herizon-{role}-{hashlib.sha256(lineage_id.encode('utf-8')).hexdigest()[:32]}.tmp"
    parent, separator, _ = document_ref.rpartition("/")
    return f"{parent}/{leaf}" if separator else leaf


class FileReconciliationService:
    """Freshly authorize read-only observation and settle only proved outcomes."""

    def __init__(
        self,
        *,
        store: WorkStore,
        bindings: WindowsBindingRegistry,
        authority_validator: AuthorityValidator,
    ):
        if not callable(authority_validator):
            raise TypeError("authority_validator must be callable")
        self.store = store
        self.bindings = bindings
        self._authority_validator = authority_validator

    def reconcile(
        self, payload: Mapping[str, Any], *, authority_reference: str
    ) -> dict[str, object]:
        proposal = parse_file_reconciliation_proposal(payload)
        reference = _id(authority_reference, "Authority reference")
        try:
            task = self.store.get_task(proposal["task_id"])
            transaction = self.store.get_file_transaction(
                proposal["task_id"], proposal["transaction_id"]
            )
        except KeyError as exc:
            raise FileReconciliationError("Unknown file transaction") from exc
        if transaction["state"] != "uncertain":
            raise FileReconciliationError(
                "Only an uncertain file transaction can be reconciled"
            )
        if (
            task["conversation_id"] != proposal["conversation_id"]
            or "write" not in task["capabilities"]
        ):
            raise FileReconciliationError(
                "File reconciliation does not match its authorized task"
            )
        request = parse_file_transaction_request(transaction["request"])
        if request.requester.to_public_dict() != {
            "kind": "operator_ui", "id": "desktop-main"
        }:
            raise FileReconciliationError(
                "File reconciliation requester does not own the transaction"
            )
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
                raise FileReconciliationError(
                    f"File reconciliation authority validation failed: {exc}"
                ) from exc
            if not allowed:
                raise FileReconciliationError(
                    "File reconciliation authority was denied"
                )
        events = self.store.file_transaction_events(
            proposal["task_id"], proposal["transaction_id"]
        )
        anchor = next(
            (event for event in reversed(events) if (
                event["kind"] == "recovered"
                and event["previous_state"] in {"executing", "undoing"}
            ) or (
                event["kind"] in {"receipt", "undo_receipt"}
                and event["state"] == "uncertain"
                and event["previous_state"] in {"executing", "undoing"}
            )),
            None,
        )
        if anchor is None:
            raise FileReconciliationError(
                "Uncertain transaction lacks a valid execution lineage"
            )
        mode = "undo" if anchor["previous_state"] == "undoing" else "apply"
        move_mode = self.store.file_transaction_move_mode(
            proposal["task_id"], proposal["transaction_id"]
        ) if request.operation == "move" else None
        published_source = None
        restored_source = None
        validated_copy_source = None
        if mode == "undo" and request.operation == "copy":
            validation_step = next((
                step for step in self.store.file_transaction_undo_steps(
                    proposal["task_id"], proposal["transaction_id"]
                )
                if step["kind"] == "validate_owned_postimage"
                and step["state"] == "applied"
                and step["receipt"] is not None
            ), None)
            if validation_step is not None:
                validated_copy_source = validation_step["receipt"]["evidence"]["source"]
        if mode == "undo" and request.operation == "move":
            move_restore_kind = (
                "restore_source" if move_mode == "atomic" else "publish_source_restore"
            )
            publish_step = next((
                step for step in self.store.file_transaction_undo_steps(
                    proposal["task_id"], proposal["transaction_id"]
                )
                if step["kind"] == move_restore_kind
                and step["state"] == "applied"
                and step["receipt"] is not None
            ), None)
            if publish_step is not None:
                published_source = publish_step["receipt"]["evidence"]["source"]
        if request.operation == "edit":
            edit_step_kind = (
                "publish_checkpoint_restore" if mode == "undo" else "publish_edit"
            )
            edit_steps = (
                self.store.file_transaction_undo_steps(
                    proposal["task_id"], proposal["transaction_id"]
                ) if mode == "undo" else self.store.file_transaction_steps(
                    proposal["task_id"], proposal["transaction_id"]
                )
            )
            restore_step = next((
                step for step in edit_steps
                if step["kind"] == edit_step_kind
                and step["state"] == "applied"
                and step["receipt"] is not None
            ), None)
            if restore_step is not None:
                restored_source = restore_step["receipt"]["evidence"]["source"]
        try:
            if request.operation == "edit":
                if mode == "undo":
                    undo = parse_file_undo_request(transaction["undo_request"])
                    stage_ref = _edit_artifact_ref(
                        request.source.document_ref, "undo-stage", undo.undo_id
                    )
                    backup_ref = _edit_artifact_ref(
                        request.source.document_ref, "undo-backup", undo.undo_id
                    )
                else:
                    stage_ref = _edit_artifact_ref(
                        request.source.document_ref, "edit-stage", request.transaction_id
                    )
                    backup_ref = _edit_artifact_ref(
                        request.source.document_ref, "edit-backup", request.transaction_id
                    )
                observation = self.bindings.observe_file_edit_artifacts(
                    request, stage_ref=stage_ref, backup_ref=backup_ref,
                    **({"undo_id": undo.undo_id} if mode == "undo" else {}),
                )
                observation["quarantine"] = None
            elif (
                request.destination is not None
                and request.destination.policy == "replace"
            ):
                observation = self.bindings.observe_file_replace_artifacts(
                    request,
                    **(
                        {"undo_id": parse_file_undo_request(
                            transaction["undo_request"]
                        ).undo_id}
                        if mode == "undo" else {}
                    ),
                )
            else:
                recovery_observation_id = "recovery:observe-" + hashlib.sha256(
                    f"{request.transaction_id}:{mode}".encode("utf-8")
                ).hexdigest()[:32]
                recovery_context = self.bindings.file_recovery_context(
                    request,
                    recovery_id=recovery_observation_id,
                    mode=mode,
                    **({"undo_id": parse_file_undo_request(
                        transaction["undo_request"]
                    ).undo_id} if mode == "undo" else {}),
                )
                state = recovery_context["initial_state"]
                observation = {
                    "source": state["source"],
                    "destination": state["destination"],
                    "staged": state["stage"],
                    "backup": state["backup"],
                    "quarantine": state["quarantine"],
                }
        except (BindingError, OSError) as exc:
            raise FileReconciliationError(
                f"File reconciliation observation failed: {exc}"
            ) from exc
        receipt = self._receipt_for(
            mode=mode,
            transaction=transaction,
            request=request,
            observation=observation,
            published_source=published_source,
            restored_source=restored_source,
            validated_copy_source=validated_copy_source,
            move_mode=move_mode,
        )
        try:
            record, settled, recorded = self.store.record_file_transaction_reconciliation(
                proposal["task_id"],
                proposal["transaction_id"],
                request.digest,
                mode,
                observation,
                receipt,
            )
        except (KeyError, PermissionError, TypeError, ValueError) as exc:
            raise FileReconciliationError(
                f"File reconciliation could not be recorded: {exc}"
            ) from exc
        return {
            "allowed": True,
            "mode": mode,
            "settled": settled,
            "recorded": recorded,
            "transaction": record,
            "observation": observation,
        }

    @staticmethod
    def _receipt_for(
        *, mode, transaction, request, observation,
        published_source=None, restored_source=None, move_mode=None,
        validated_copy_source=None,
    ):
        source = observation["source"]
        destination = observation["destination"]
        original = request.source.precondition.to_public_dict()
        destination_original = (
            None
            if request.destination is None
            or request.destination.precondition.file is None
            else request.destination.precondition.file.to_public_dict()
        )
        if mode == "apply":
            applied = False
            no_effect = False
            if request.operation == "edit":
                applied = (
                    destination is None
                    and source == restored_source
                    and observation["staged"] is None
                    and observation["backup"] is None
                )
                no_effect = (
                    destination is None and source == original
                    and observation["staged"] is None
                    and observation["backup"] is None
                )
            elif request.operation == "copy":
                applied = source == original and _same_content(destination, original)
                no_effect = source == original and destination == destination_original
            else:
                applied = source is None and _same_content(destination, original)
                if (
                    request.operation == "rename"
                    or request.operation == "move" and move_mode == "atomic"
                ) and destination is not None:
                    applied = applied and (
                        destination["file_identity"] == original["file_identity"]
                    )
                no_effect = source == original and destination == destination_original
            if request.destination is None or request.destination.policy != "replace":
                artifacts_clean = all(
                    observation[name] is None
                    for name in ("staged", "backup", "quarantine")
                )
                applied = applied and artifacts_clean
                no_effect = no_effect and artifacts_clean
            if request.destination is not None and request.destination.policy == "replace":
                applied = (
                    applied
                    and observation["staged"] is None
                    and observation["backup"] == destination_original
                    and observation["quarantine"] is None
                )
                no_effect = (
                    no_effect
                    and observation["staged"] is None
                    and observation["backup"] is None
                    and observation["quarantine"] is None
                )
            if applied:
                return parse_file_transaction_receipt({
                    "schema_version": "herizon.files.receipt/v1",
                    "transaction_id": request.transaction_id,
                    "task_id": request.task_id,
                    "request_digest": request.digest,
                    "capability_id": "files.transaction",
                    "effect_state": "applied",
                    "operation": request.operation,
                    "source_postcondition": source,
                    "destination_postcondition": destination,
                    "verification": "PASS",
                    "error_code": None,
                }, request).to_public_dict()
            if no_effect:
                return parse_file_transaction_receipt({
                    "schema_version": "herizon.files.receipt/v1",
                    "transaction_id": request.transaction_id,
                    "task_id": request.task_id,
                    "request_digest": request.digest,
                    "capability_id": "files.transaction",
                    "effect_state": "failed",
                    "operation": request.operation,
                    "source_postcondition": None,
                    "destination_postcondition": None,
                    "verification": "FAIL",
                    "error_code": "RECONCILED_NO_EFFECT",
                }, request).to_public_dict()
            return None

        undo = parse_file_undo_request(transaction["undo_request"])
        applied_receipt = parse_file_transaction_receipt(
            transaction["result"], request
        )
        desired_destination = destination_original
        if request.destination is None or request.destination.policy == "refuse":
            desired_destination = None
        source_restored = _same_content(source, original)
        if request.operation == "copy":
            source_restored = (
                validated_copy_source is not None
                and source == validated_copy_source
            )
        elif request.operation == "rename":
            source_restored = source == original
        elif request.operation == "edit":
            source_restored = (
                source == restored_source
                and observation["staged"] is None
                and observation["backup"] is None
            )
        elif request.operation == "move":
            source_restored = source == published_source
        undone = source_restored and destination == desired_destination
        no_effect = (
            source == _fact(applied_receipt.source_postcondition)
            and destination == _fact(applied_receipt.destination_postcondition)
            and (request.operation != "edit" or (
                observation["staged"] is None and observation["backup"] is None
            ))
        )
        if request.operation == "copy":
            no_effect = (
                validated_copy_source is not None
                and source == validated_copy_source
                and destination == _fact(applied_receipt.destination_postcondition)
            )
        if request.destination is None or request.destination.policy != "replace":
            artifacts_clean = all(
                observation[name] is None
                for name in ("staged", "backup", "quarantine")
            )
            undone = undone and artifacts_clean
            no_effect = no_effect and artifacts_clean
        if request.destination is not None and request.destination.policy == "replace":
            undone = (
                undone
                and observation["staged"] is None
                and observation["backup"] is None
                and observation["quarantine"] is None
            )
            no_effect = (
                no_effect
                and observation["staged"] is None
                and observation["backup"] == destination_original
                and observation["quarantine"] is None
            )
        if undone:
            effect_state, verification, error_code = "undone", "PASS", None
        elif no_effect:
            effect_state = "failed"
            verification = "FAIL"
            error_code = "RECONCILED_NO_EFFECT"
        else:
            return None
        return parse_file_undo_receipt({
            "schema_version": "herizon.files.undo-receipt/v1",
            "undo_id": undo.undo_id,
            "transaction_id": request.transaction_id,
            "task_id": request.task_id,
            "undo_digest": undo.digest,
            "effect_state": effect_state,
            "source_postcondition": source,
            "destination_postcondition": destination,
            "verification": verification,
            "error_code": error_code,
        }, undo, request).to_public_dict()


__all__ = [
    "FileReconciliationError",
    "FileReconciliationService",
    "RECONCILIATION_SCHEMA_VERSION",
    "parse_file_reconciliation_proposal",
]
