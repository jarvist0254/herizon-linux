"""Server-issued preparation flow for registered Windows document actions."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any, Callable, Mapping, TYPE_CHECKING
import uuid

from li.capabilities.broker import CapabilityBroker, CapabilityRequest
from li.capabilities.windows_bindings import BindingError, WindowsBindingRegistry

if TYPE_CHECKING:
    from li.work_store import WorkStore


PROPOSAL_SCHEMA_VERSION = "herizon.action-proposal/v1"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_REQUEST_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}\Z")
_REQUESTERS = frozenset(("operator_ui", "main_model", "team_member"))
AuthorityValidator = Callable[..., bool]


class ActionPreparationError(ValueError):
    """Raised when a proposal cannot become a durable authorized action."""


def _object(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ActionPreparationError(f"{label} must be an object")
    return value


def _keys(value: Mapping[str, Any], expected: frozenset[str], label: str) -> None:
    if set(value) != expected:
        raise ActionPreparationError(f"{label} fields are invalid")


def _id(value: Any, label: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ActionPreparationError(f"{label} must be a stable ID")
    return value


def _text(value: Any, label: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ActionPreparationError(f"{label} must contain 1-{maximum} characters")
    result = value.strip()
    if any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in result):
        raise ActionPreparationError(f"{label} contains invalid characters")
    return result


@dataclass(frozen=True)
class ActionProposal:
    schema_version: str
    request_key: str
    objective: str
    requester_kind: str
    requester_id: str
    conversation_id: str
    project_id: str
    selection_id: str
    app_id: str
    timeout_ms: int


def parse_action_proposal(payload: Any) -> ActionProposal:
    value = _object(payload, "Action proposal")
    _keys(value, frozenset((
        "schema_version", "request_key", "objective", "requester",
        "conversation_id", "project_id", "selection_id", "app_id", "timeout_ms",
    )), "Action proposal")
    if value["schema_version"] != PROPOSAL_SCHEMA_VERSION:
        raise ActionPreparationError("Unsupported action proposal schema version")
    request_key = value["request_key"]
    if not isinstance(request_key, str) or _REQUEST_KEY.fullmatch(request_key) is None:
        raise ActionPreparationError(
            "Proposal request_key must match [A-Za-z0-9][A-Za-z0-9._:-]{0,99}"
        )
    requester = _object(value["requester"], "Proposal requester")
    _keys(requester, frozenset(("kind", "id")), "Proposal requester")
    requester_kind = _text(requester["kind"], "Proposal requester kind", 32)
    if requester_kind not in _REQUESTERS:
        raise ActionPreparationError("Proposal requester kind is unsupported")
    timeout_ms = value["timeout_ms"]
    if (
        not isinstance(timeout_ms, int)
        or isinstance(timeout_ms, bool)
        or not 500 <= timeout_ms <= 30_000
    ):
        raise ActionPreparationError("Proposal timeout_ms must be an integer from 500 to 30000")
    return ActionProposal(
        schema_version=PROPOSAL_SCHEMA_VERSION,
        request_key=request_key,
        objective=_text(value["objective"], "Proposal objective", 1000),
        requester_kind=requester_kind,
        requester_id=_id(requester["id"], "Proposal requester ID"),
        conversation_id=_id(value["conversation_id"], "Proposal conversation ID"),
        project_id=_id(value["project_id"], "Proposal project ID"),
        selection_id=_id(value["selection_id"], "Proposal selection ID"),
        app_id=_id(value["app_id"], "Proposal application ID"),
        timeout_ms=timeout_ms,
    )


class ActionPreparationService:
    """Turn one strict proposal into a brokered durable action and private grant."""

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
        self._broker = CapabilityBroker(
            action_authorizer=self._authorize_broker_request,
            action_dispatcher=self.store.prepare_action,
        )

    def _authority_context(
        self, proposal: ActionProposal, authority_reference: str
    ) -> dict[str, str]:
        return {
            "reference": authority_reference,
            "requester_kind": proposal.requester_kind,
            "requester_id": proposal.requester_id,
            "conversation_id": proposal.conversation_id,
            "project_id": proposal.project_id,
        }

    def _authority_allowed(
        self, proposal: ActionProposal, authority_reference: str
    ) -> bool:
        try:
            return self._authority_validator(
                **self._authority_context(proposal, authority_reference)
            ) is True
        except Exception as exc:  # noqa: BLE001 - authority always fails closed
            raise ActionPreparationError(f"Action authority validation failed: {exc}") from exc

    def _authorize_broker_request(self, request: CapabilityRequest, action) -> None:
        task = self.store.get_task(action.task_id)
        if task["project_id"] != action.target.root_id:
            raise PermissionError("Task project does not match action root")
        if task["conversation_id"] != request.conversation_id:
            raise PermissionError("Task conversation identity mismatch")
        if "read" not in task["capabilities"]:
            raise PermissionError("Task lacks the coarse read capability")
        proposal = ActionProposal(
            schema_version=PROPOSAL_SCHEMA_VERSION,
            request_key=action.request_key,
            objective=task["objective"],
            requester_kind=action.requester.kind,
            requester_id=action.requester.id,
            conversation_id=request.conversation_id or "",
            project_id=task["project_id"],
            selection_id=action.target.selection_id,
            app_id=action.target.app_id,
            timeout_ms=action.timeout_ms,
        )
        if not self._authority_allowed(proposal, action.authority.reference):
            raise PermissionError("Action authority is no longer valid")
        self.bindings.authorize_action(action)

    def prepare(
        self, payload: Mapping[str, Any], *, authority_reference: str
    ) -> dict[str, object]:
        proposal = parse_action_proposal(payload)
        authority_reference = _id(authority_reference, "Authority reference")
        if not self._authority_allowed(proposal, authority_reference):
            raise ActionPreparationError("Action authority was denied")

        task_request_key = f"action-task:{proposal.request_key}"
        replay = self.store.action_replay(task_request_key, proposal.request_key)
        if replay is not None:
            replay_task, replay_action = replay
            request = replay_action["request"]
            if (
                replay_task["objective"] != proposal.objective
                or replay_task["project_id"] != proposal.project_id
                or replay_task["conversation_id"] != proposal.conversation_id
                or request["request_key"] != proposal.request_key
                or request["requester"] != {
                    "kind": proposal.requester_kind, "id": proposal.requester_id
                }
                or request["authority"] != {
                    "reference": authority_reference,
                    "root_id": proposal.project_id,
                    "effect": "read_open",
                }
                or request["target"]["root_id"] != proposal.project_id
                or request["target"]["selection_id"] != proposal.selection_id
                or request["target"]["app_id"] != proposal.app_id
                or request["timeout_ms"] != proposal.timeout_ms
            ):
                raise ActionPreparationError(
                    "Action request key is already bound to different work"
                )
            if replay_action["state"] != "prepared":
                return {
                    "allowed": True,
                    "admitted": False,
                    "task": replay_task,
                    "action": replay_action,
                    "execution_grant": None,
                }
        try:
            context = self.bindings.preflight(
                selection_id=proposal.selection_id, app_id=proposal.app_id
            )
        except BindingError as exc:
            raise ActionPreparationError(f"Action binding precondition failed: {exc}") from exc
        if context["root_id"] != proposal.project_id:
            raise ActionPreparationError("Proposal project does not match the selected root")

        try:
            task, _ = self.store.create_task_with_admission(
                request_key=task_request_key,
                objective=proposal.objective,
                root=str(context["root_path"]),
                project_id=proposal.project_id,
                conversation_id=proposal.conversation_id,
                route_hint="local",
                capabilities=("read",),
                expected_artifacts=(),
                checks=(),
            )
            action_id = "action:" + uuid.uuid5(
                uuid.NAMESPACE_URL, f"herizon:{task['id']}:{proposal.request_key}"
            ).hex
            action = self.bindings.build_action(
                task_id=task["id"],
                action_id=action_id,
                request_key=proposal.request_key,
                requester_kind=proposal.requester_kind,
                requester_id=proposal.requester_id,
                authority_reference=authority_reference,
                selection_id=proposal.selection_id,
                app_id=proposal.app_id,
                timeout_ms=proposal.timeout_ms,
            )
            decision = self._broker.request(CapabilityRequest(
                capability_id="files.open",
                local_task_id=task["id"],
                args={"action": action.to_public_dict()},
                conversation_id=proposal.conversation_id,
                requester=proposal.requester_kind,
                requester_id=proposal.requester_id,
                request_key=proposal.request_key,
            ))
        except (BindingError, KeyError, TypeError, ValueError) as exc:
            raise ActionPreparationError(f"Action preparation failed: {exc}") from exc
        if not decision.allowed or decision.result is None:
            try:
                self.store.append_event(
                    task["id"], "failed", "Desktop action preparation denied",
                    {"reason": decision.reason},
                )
            except (KeyError, ValueError):
                pass
            raise ActionPreparationError(decision.reason)
        action_record = self.store.get_action(task["id"], action.action_id)
        grant = None
        if action_record["state"] == "prepared":
            grant = self.bindings.execution_grant(
                action,
                issued_at=datetime.fromtimestamp(
                    float(action_record["created_at"]), tz=timezone.utc
                ),
            )
        return {
            "allowed": True,
            "admitted": bool(decision.result.data["admitted"]),
            "task": self.store.get_task(task["id"]),
            "action": action_record,
            "execution_grant": grant,
        }


__all__ = [
    "ActionPreparationError",
    "ActionPreparationService",
    "ActionProposal",
    "PROPOSAL_SCHEMA_VERSION",
    "parse_action_proposal",
]
