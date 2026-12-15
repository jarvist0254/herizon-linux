"""U20 personal-workflow scaffolding: roles, inbox, briefs, metrics."""
from __future__ import annotations

import pytest

from li.workflows.briefs import BriefRequest, compose_brief
from li.workflows.inbox import InboxAdapter, InboxNotConnected
from li.workflows.metrics import MetricsAdapter, MetricsUnavailable
from li.workflows.roles import BUILTIN_ROLES, RoleDefinition, RoleRegistry


def test_builtin_roles_cover_jarvis_md_table():
    names = {role.name for role in BUILTIN_ROLES}
    assert {
        "coordinator",
        "inbox",
        "developer",
        "research",
        "metrics",
        "content",
        "factory",
    } <= names
    coordinator = RoleRegistry().get("coordinator")
    assert coordinator.requires_cloud is False
    assert "dispatch" in coordinator.capabilities


def test_custom_role_is_user_defined_not_a_loaded_model():
    registry = RoleRegistry()
    custom = RoleDefinition(
        name="course-prep",
        purpose="Prepare course materials",
        capabilities=("read_local_source",),
        requires_cloud=False,
    )
    registry.register(custom)
    assert registry.get("course-prep").purpose == "Prepare course materials"


def test_inbox_without_account_is_not_connected_not_fake_mail():
    adapter = InboxAdapter()
    status = adapter.status()
    assert status["state"] == "not_connected"
    with pytest.raises(InboxNotConnected):
        adapter.list_messages()


def test_brief_is_local_and_does_not_invent_factory_or_metrics():
    brief = compose_brief(
        BriefRequest(kind="requested", include_factory=True, include_metrics=True)
    )
    assert brief["kind"] == "requested"
    assert brief["factory"]["state"] in {"not_connected", "unavailable", "NOT_CHECKED"}
    assert brief["metrics"]["state"] == "not_connected"
    assert "demo" not in str(brief).lower()
    assert brief["transcript_required"] is True


def test_metrics_refuse_demonstration_numbers():
    adapter = MetricsAdapter()
    with pytest.raises(MetricsUnavailable):
        adapter.snapshot()
    status = adapter.status()
    assert status["state"] == "not_connected"
    assert "figures" not in status
