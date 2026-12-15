"""Roles are task definitions and tool scopes, not permanently loaded models."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RoleDefinition:
    name: str
    purpose: str
    capabilities: tuple[str, ...]
    requires_cloud: bool = False
    memory_scope: str = "conversation"


class RoleRegistry:
    def __init__(self, roles: tuple[RoleDefinition, ...] | None = None):
        self._roles = {role.name: role for role in (roles or BUILTIN_ROLES)}

    def get(self, name: str) -> RoleDefinition:
        try:
            return self._roles[name]
        except KeyError as exc:
            raise KeyError(f"unknown role {name!r}") from exc

    def register(self, role: RoleDefinition) -> None:
        if not isinstance(role, RoleDefinition):
            raise TypeError("role must be a RoleDefinition")
        if not role.name.strip():
            raise ValueError("role name is empty")
        self._roles[role.name] = role

    def names(self) -> tuple[str, ...]:
        return tuple(self._roles)


BUILTIN_ROLES = (
    RoleDefinition(
        "coordinator",
        "Maintain objectives, summarize state, dispatch, answer, brief, collect decisions.",
        ("dispatch", "brief", "summarize"),
        requires_cloud=False,
    ),
    RoleDefinition(
        "inbox",
        "Read connected authorized inboxes; classify; draft; hand off defects.",
        ("inbox.read", "inbox.draft"),
        requires_cloud=True,
    ),
    RoleDefinition(
        "developer",
        "Inspect issue, isolate workspace, implement when authorized, test.",
        ("project.open", "tests.run"),
        requires_cloud=False,
    ),
    RoleDefinition(
        "research",
        "Search web/local materials, compare evidence, monitor selected subjects.",
        ("search_web", "read_local_source", "cite_evidence"),
        requires_cloud=False,
    ),
    RoleDefinition(
        "metrics",
        "Read connected campaign data only; never fabricate demonstration numbers.",
        ("metrics.read",),
        requires_cloud=True,
    ),
    RoleDefinition(
        "content",
        "Draft and adapt material for selected channels under explicit publish authority.",
        ("content.draft",),
        requires_cloud=False,
    ),
    RoleDefinition(
        "factory",
        "Translate tasks into current Factory scope and follow verification.",
        ("factory.observe",),
        requires_cloud=False,
    ),
)
