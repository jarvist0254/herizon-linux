import json
from pathlib import Path

import pytest

from li.capabilities.action_contracts import parse_action_request
from li.capabilities.broker import CapabilityBroker, CapabilityRequest


FIXTURES = Path(__file__).parent / "fixtures" / "herizon_actions" / "v1"


def action_payload(
    *,
    task_id: str = "task-0001",
    request_key: str = "open-proposal-0001",
    requester_kind: str = "operator_ui",
    requester_id: str = "desktop-main",
) -> dict:
    payload = json.loads((FIXTURES / "valid-files-open.json").read_text(encoding="utf-8"))
    payload["task_id"] = task_id
    payload["request_key"] = request_key
    payload["requester"] = {"kind": requester_kind, "id": requester_id}
    return payload


class Authorizer:
    def __init__(self, rejection: str | None = None):
        self.rejection = rejection
        self.calls = []

    def __call__(self, capability_request, action_request):
        self.calls.append((capability_request, action_request))
        if self.rejection:
            raise PermissionError(self.rejection)


class Dispatcher:
    def __init__(self):
        self.calls = []

    def __call__(self, action_request):
        self.calls.append(action_request)
        return {
            "action_id": action_request.action_id,
            "task_id": action_request.task_id,
            "state": "prepared",
            "request_sha256": action_request.digest,
        }, True


def capability_request(payload, *, requester, requester_id, request_key="open-proposal-0001"):
    return CapabilityRequest(
        capability_id="files.open",
        local_task_id=payload["task_id"],
        conversation_id="conversation-0001",
        requester=requester,
        requester_id=requester_id,
        request_key=request_key,
        args={"action": payload},
    )


def test_files_open_is_discoverable_as_a_prepared_user_session_effect():
    descriptor = next(
        item for item in CapabilityBroker().discover() if item["capability_id"] == "files.open"
    )
    assert descriptor["mode"] == "user_session_effect"
    assert descriptor["execution"] == "prepared_only"


@pytest.mark.parametrize(
    ("requester", "requester_id"),
    [
        ("operator_ui", "desktop-main"),
        ("main_model", "local-main"),
        ("team_member", "document-specialist"),
    ],
)
def test_authorized_requesters_prepare_once_without_a_cpu_specialist(requester, requester_id):
    payload = action_payload(requester_kind=requester, requester_id=requester_id)
    authorizer, dispatcher = Authorizer(), Dispatcher()
    broker = CapabilityBroker(action_authorizer=authorizer, action_dispatcher=dispatcher)

    decision = broker.request(
        capability_request(payload, requester=requester, requester_id=requester_id)
    )

    assert decision.allowed is True
    assert decision.result.status == "prepared"
    assert decision.result.data == {
        "action_id": "action-0001",
        "task_id": "task-0001",
        "request_digest": parse_action_request(payload).digest,
        "state": "prepared",
        "admitted": True,
    }
    assert len(authorizer.calls) == 1
    assert len(dispatcher.calls) == 1


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        (lambda payload, request: payload.update(task_id="task-0002"), "task"),
        (lambda payload, request: payload.update(request_key="other-key"), "request key"),
        (lambda payload, request: payload["requester"].update(kind="main_model"), "requester"),
        (lambda payload, request: payload["requester"].update(id="other-client"), "requester"),
    ],
)
def test_identity_substitution_denies_before_authorizer_or_dispatch(mutation, reason):
    payload = action_payload()
    request = capability_request(payload, requester="operator_ui", requester_id="desktop-main")
    mutation(payload, request)
    authorizer, dispatcher = Authorizer(), Dispatcher()
    broker = CapabilityBroker(action_authorizer=authorizer, action_dispatcher=dispatcher)

    decision = broker.request(request)

    assert decision.allowed is False
    assert reason in decision.reason.lower()
    assert authorizer.calls == []
    assert dispatcher.calls == []


@pytest.mark.parametrize(
    "rejection",
    [
        "registered root binding changed",
        "selected document identity changed",
        "registered application binding changed",
        "document precondition digest changed",
        "conversation identity mismatch",
    ],
)
def test_target_or_authority_rejection_denies_before_persistence(rejection):
    payload = action_payload()
    authorizer, dispatcher = Authorizer(rejection), Dispatcher()
    broker = CapabilityBroker(action_authorizer=authorizer, action_dispatcher=dispatcher)

    decision = broker.request(
        capability_request(payload, requester="operator_ui", requester_id="desktop-main")
    )

    assert decision.allowed is False
    assert rejection in decision.reason
    assert dispatcher.calls == []


def test_missing_authorizer_or_dispatcher_fails_closed():
    payload = action_payload()
    request = capability_request(payload, requester="operator_ui", requester_id="desktop-main")
    assert CapabilityBroker(action_dispatcher=Dispatcher()).request(request).allowed is False
    assert CapabilityBroker(action_authorizer=Authorizer()).request(request).allowed is False


def test_extra_args_and_malformed_action_fail_before_dispatch():
    payload = action_payload()
    dispatcher = Dispatcher()
    broker = CapabilityBroker(action_authorizer=Authorizer(), action_dispatcher=dispatcher)
    extra = CapabilityRequest(
        capability_id="files.open",
        local_task_id="task-0001",
        requester="operator_ui",
        requester_id="desktop-main",
        request_key="open-proposal-0001",
        args={"action": payload, "executable": "cmd.exe"},
    )
    malformed = capability_request(
        {**payload, "schema_version": "herizon.action/v2"},
        requester="operator_ui",
        requester_id="desktop-main",
    )

    assert broker.request(extra).allowed is False
    assert broker.request(malformed).allowed is False
    assert dispatcher.calls == []
