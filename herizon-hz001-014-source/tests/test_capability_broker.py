"""TDD: fail-closed shared capability broker (U11/U23/U26 foundation)."""
from __future__ import annotations

from dataclasses import dataclass

import pytest


def test_default_deny_unknown_capability():
    from li.capabilities import CapabilityBroker, CapabilityRequest

    broker = CapabilityBroker()
    decision = broker.request(
        CapabilityRequest(
            capability_id="launch_arbitrary_exe",
            local_task_id="task-1",
            args={"path": "C:\\Windows\\System32\\cmd.exe"},
        )
    )
    assert decision.allowed is False
    assert decision.result is None
    assert "allowlist" in decision.reason.lower() or "deny" in decision.reason.lower()
    assert decision.availability == "not_allowlisted"


def test_discover_lists_only_allowlisted_capabilities():
    from li.capabilities import ALLOWED_CAPABILITY_IDS, CapabilityBroker

    broker = CapabilityBroker()
    discovered = broker.discover()
    ids = {item["capability_id"] for item in discovered}
    assert ids == set(ALLOWED_CAPABILITY_IDS)
    assert "launch_arbitrary_exe" not in ids
    assert "shell" not in ids


def test_enumerate_displays_read_allow():
    from li.capabilities import CapabilityBroker, CapabilityRequest

    def fake_displays():
        return (
            {
                "id": "disp-1",
                "label": "Primary",
                "bounds": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                "scale_factor": 1.0,
                "is_primary": True,
            },
            {
                "id": "disp-2",
                "label": "Right",
                "bounds": {"x": 1920, "y": 0, "width": 1920, "height": 1080},
                "is_primary": False,
            },
        )

    broker = CapabilityBroker(display_enumerator=fake_displays)
    decision = broker.request(
        CapabilityRequest(
            capability_id="enumerate_displays",
            local_task_id="task-disp",
            requester="main_model",
        )
    )
    assert decision.allowed is True
    assert decision.result is not None
    assert decision.result.data["count"] == 2
    assert decision.result.data["displays"][0]["id"] == "disp-1"
    assert decision.result.provenance == "local.displays"


def test_enumerate_displays_unavailable_without_enumerator():
    from li.capabilities import CapabilityBroker, CapabilityRequest

    broker = CapabilityBroker()
    decision = broker.request(
        CapabilityRequest(capability_id="enumerate_displays", local_task_id="t1")
    )
    assert decision.allowed is False
    assert decision.availability == "unavailable"


def test_enumerate_displays_fails_closed_when_enumerator_raises():
    from li.capabilities import CapabilityBroker, CapabilityRequest

    def boom():
        raise RuntimeError("screen api down")

    broker = CapabilityBroker(display_enumerator=boom)
    decision = broker.request(
        CapabilityRequest(capability_id="enumerate_displays", local_task_id="t1")
    )
    assert decision.allowed is False
    assert "fail" in decision.reason.lower() or "closed" in decision.reason.lower()


def test_list_windows_read_allow():
    from li.capabilities import CapabilityBroker, CapabilityRequest

    broker = CapabilityBroker(
        window_enumerator=lambda: (
            {"title": "Notepad", "pid": 1001, "hwnd": "0x1"},
            {"title": "Local Intelligence", "pid": 2002},
        )
    )
    decision = broker.request(
        CapabilityRequest(capability_id="list_windows", local_task_id="t-win")
    )
    assert decision.allowed is True
    assert decision.result is not None
    assert decision.result.data["count"] == 2
    assert decision.result.data["windows"][0]["title"] == "Notepad"


def test_list_apps_uses_inventory_and_marks_ladder_not_checked():
    from li.capabilities import (
        AppInventorySource,
        AppPresenceState,
        CapabilityBroker,
        CapabilityRequest,
        InstalledAppRecord,
    )

    apps = (
        InstalledAppRecord(
            app_id="reg:demo:App1",
            name="Demo App",
            source=AppInventorySource.REGISTRY_UNINSTALL,
            presence=AppPresenceState.INSTALLED,
            publisher="Contoso",
            version="1.0",
        ),
    )
    broker = CapabilityBroker(app_inventory=lambda: apps)
    decision = broker.request(
        CapabilityRequest(capability_id="list_apps", local_task_id="t-apps")
    )
    assert decision.allowed is True
    assert decision.result is not None
    assert decision.result.data["count"] == 1
    assert decision.result.data["connected"] == "NOT_CHECKED"
    assert decision.result.data["callable"] == "NOT_CHECKED"
    assert decision.result.data["tested"] == "NOT_CHECKED"
    assert decision.result.data["apps"][0]["name"] == "Demo App"


@dataclass(frozen=True)
class _FakeProject:
    id: str
    name: str
    root: str


class _FakeRegistry:
    def __init__(self, projects: dict[str, _FakeProject]) -> None:
        self._projects = projects

    def get(self, project_id: str) -> _FakeProject:
        if project_id not in self._projects:
            raise KeyError(project_id)
        return self._projects[project_id]


def test_open_registered_project_allows_only_registry_members():
    from li.capabilities import CapabilityBroker, CapabilityRequest

    registry = _FakeRegistry(
        {
            "proj-a": _FakeProject(
                id="proj-a", name="Alpha", root="E:\\python_gpu\\demo_alpha"
            )
        }
    )
    broker = CapabilityBroker(project_registry=registry)
    ok = broker.request(
        CapabilityRequest(
            capability_id="open_registered_project",
            local_task_id="t-open",
            args={"project_id": "proj-a"},
        )
    )
    assert ok.allowed is True
    assert ok.result is not None
    assert ok.result.data["project_id"] == "proj-a"
    assert ok.result.data["launch"] == "not_performed"
    assert ok.result.data["opened"] is False

    denied = broker.request(
        CapabilityRequest(
            capability_id="open_registered_project",
            local_task_id="t-open-2",
            args={"project_id": "not-registered"},
        )
    )
    assert denied.allowed is False
    assert denied.availability == "not_registered"


def test_open_registered_project_refuses_exec_args():
    from li.capabilities import CapabilityBroker, CapabilityRequest

    registry = _FakeRegistry(
        {"proj-a": _FakeProject(id="proj-a", name="Alpha", root="E:\\tmp\\a")}
    )
    broker = CapabilityBroker(project_registry=registry)
    decision = broker.request(
        CapabilityRequest(
            capability_id="open_registered_project",
            local_task_id="t-exec",
            args={"project_id": "proj-a", "executable": "cmd.exe"},
        )
    )
    assert decision.allowed is False
    assert decision.availability == "refused_exec"


class _FakeVoice:
    def __init__(self) -> None:
        self.spoken: list[str] = []

    def start_speaking(self, utterance_id: str) -> None:
        self.spoken.append(utterance_id)


def test_speak_local_routes_to_voice_session_not_cloud():
    from li.capabilities import CapabilityBroker, CapabilityRequest

    voice = _FakeVoice()
    broker = CapabilityBroker(voice_session=voice)
    decision = broker.request(
        CapabilityRequest(
            capability_id="speak_local",
            local_task_id="t-speak",
            args={"text": "Hello locally", "utterance_id": "utt-1"},
        )
    )
    assert decision.allowed is True
    assert decision.result is not None
    assert decision.result.data["provider"] == "local"
    assert decision.result.data["cloud"] is False
    assert decision.result.data["playback"] == "NOT_CHECKED"
    assert voice.spoken == ["utt-1"]


def test_speak_local_refuses_cloud_provider():
    from li.capabilities import CapabilityBroker, CapabilityRequest

    broker = CapabilityBroker(voice_session=_FakeVoice())
    decision = broker.request(
        CapabilityRequest(
            capability_id="speak_local",
            local_task_id="t-cloud",
            args={
                "text": "nope",
                "utterance_id": "utt-2",
                "provider": "elevenlabs",
            },
        )
    )
    assert decision.allowed is False
    assert decision.availability == "refused_cloud"


def test_main_model_can_call_broker_directly_without_tiny_router():
    """U23: main model path is CapabilityBroker.request — not router-only."""
    from li.capabilities import CapabilityBroker, CapabilityRequest

    # Simulate a main reasoning model invoking the shared broker API directly.
    main_model_tool_call = CapabilityRequest(
        capability_id="list_windows",
        local_task_id="main-model-task-9",
        requester="main_model",
        conversation_id="conv-9",
        args={},
    )
    broker = CapabilityBroker(
        window_enumerator=lambda: [{"title": "Desktop", "pid": 1}]
    )
    # Direct call — no intermediate micro-router required.
    decision = broker.request(main_model_tool_call)
    assert decision.allowed is True
    assert decision.requester == "main_model"
    public = decision.to_public_dict()
    assert public["allowed"] is True
    assert public["result"]["data"]["count"] == 1


def test_broker_binds_task_identity_on_allow_and_rejects_collision():
    from li.capabilities import (
        CapabilityBroker,
        CapabilityRequest,
        TaskIdentityRegistry,
    )

    identities = TaskIdentityRegistry()
    broker = CapabilityBroker(
        display_enumerator=lambda: [{"id": "1", "label": "A"}],
        task_identity_registry=identities,
    )
    first = broker.request(
        CapabilityRequest(
            capability_id="enumerate_displays",
            local_task_id="li-task-1",
            factory_task_id="fac-1",
            conversation_id="conv-1",
        )
    )
    assert first.allowed is True
    assert identities.get("li-task-1").factory_task_id == "fac-1"

    # Same local task, consistent ids, different capability — still ok.
    second = broker.request(
        CapabilityRequest(
            capability_id="enumerate_displays",
            local_task_id="li-task-1",
            factory_task_id="fac-1",
            conversation_id="conv-1",
        )
    )
    assert second.allowed is True

    # Different local task trying to reuse factory id — collision deny.
    clash = broker.request(
        CapabilityRequest(
            capability_id="enumerate_displays",
            local_task_id="li-task-2",
            factory_task_id="fac-1",
        )
    )
    assert clash.allowed is False
    assert clash.availability == "identity_collision"


def test_request_or_raise_raises_on_deny():
    from li.capabilities import (
        CapabilityBroker,
        CapabilityRequest,
        DeniedCapabilityError,
    )

    broker = CapabilityBroker()
    with pytest.raises(DeniedCapabilityError):
        broker.request_or_raise(
            CapabilityRequest(capability_id="not_real", local_task_id="t")
        )


def test_malformed_request_rejected():
    from li.capabilities import CapabilityRequest

    with pytest.raises(ValueError):
        CapabilityRequest(capability_id="", local_task_id="t")
    with pytest.raises(ValueError):
        CapabilityRequest(capability_id="list_apps", local_task_id="")
