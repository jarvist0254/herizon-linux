"""Typed intent and plan objects — ARCHITECTURE.md §5.1 / §5.2.

A plan is the only thing the Intent Shell may hand to the broker.  Every step names
exact targets, typed arguments, required privilege, effect class, reversibility and
one machine-checkable postcondition.  There is no field that can hold a command line.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

from li.hz.availability import CapabilityFault

#: §5.2 effect classes; ``NONE`` is the observe-only marker.
EFFECT_CLASSES: tuple[str, ...] = ("NONE", "READ", "LOCAL_WRITE", "PROCESS", "EXTERNAL")

_PRIVILEGES: tuple[str, ...] = ("USER", "ELEVATED", "ROOT")
_REVERSIBILITY: tuple[str, ...] = (
    "REVERSIBLE",
    "COMPENSABLE",
    "IRREVERSIBLE",
    "UNKNOWN",
)

#: A target must be a registered reference or an absolute path, never free text.
_TARGET_RE = re.compile(r"^(?:[a-z0-9][a-z0-9._-]{0,63}://[^\s]+|/[^\s]+|[A-Za-z]:[\\/][^\s]+)$")


class EffectClass(str, Enum):
    NONE = "NONE"
    READ = "READ"
    LOCAL_WRITE = "LOCAL_WRITE"
    PROCESS = "PROCESS"
    EXTERNAL = "EXTERNAL"


class PrivilegeClass(str, Enum):
    USER = "USER"
    ELEVATED = "ELEVATED"
    ROOT = "ROOT"


class Reversibility(str, Enum):
    REVERSIBLE = "REVERSIBLE"
    COMPENSABLE = "COMPENSABLE"
    IRREVERSIBLE = "IRREVERSIBLE"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class IntentRequest:
    """What the operator asked for, before any interpretation.

    ``authority_id`` is required for anything above ``READ``: the resolver may not
    invent scope (§4.1 "an action may not invent an authority").
    """

    request_id: str
    objective: str
    locale: str = "en-US"
    channel: str = "text"
    authority_id: str | None = None
    deadline: str | None = None
    task_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.request_id, str) or not self.request_id.strip():
            raise ValueError("request_id is required")
        if not isinstance(self.objective, str) or not self.objective.strip():
            raise ValueError("objective is required")
        if len(self.objective) > 4000:
            raise ValueError("objective exceeds the 4000 character bound")
        if self.channel not in ("text", "voice", "palette"):
            raise ValueError("channel must be text|voice|palette")
        object.__setattr__(self, "request_id", self.request_id.strip())
        object.__setattr__(self, "task_id", self.task_id.strip() if self.task_id else None)


@dataclass(frozen=True)
class PlanStep:
    """One executable step with an exact, checkable postcondition."""

    step_id: str
    capability: str
    capability_version: str
    target: str
    arguments: dict = field(default_factory=dict)
    privilege: PrivilegeClass = PrivilegeClass.USER
    effect: EffectClass = EffectClass.READ
    reversibility: Reversibility = Reversibility.REVERSIBLE
    postcondition: str = ""
    precondition_digest: str | None = None
    depends_on: tuple[str, ...] = ()
    timeout_seconds: int = 30
    compensation: str | None = None
    preview_only: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.step_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", self.step_id or ""):
            raise ValueError("step_id must match [a-z0-9][a-z0-9_-]{0,63}")
        if not isinstance(self.capability, str) or not self.capability.strip():
            raise ValueError("capability is required")
        if not isinstance(self.capability_version, str) or not self.capability_version.strip():
            raise ValueError("capability_version is required (versioned registry, §5.4)")
        if not isinstance(self.target, str) or not _TARGET_RE.match(self.target):
            raise ValueError(
                "target must be a registered reference or an absolute path, never free text"
            )
        if self.target.lower().startswith(("cmd:", "powershell:", "sh:", "bash:")):
            raise ValueError("target may not name a shell")
        if not isinstance(self.arguments, dict):
            raise ValueError("arguments must be a typed mapping")
        for key in self.arguments:
            if not isinstance(key, str) or not key.strip():
                raise ValueError("argument names must be non-empty strings")
        if not isinstance(self.privilege, PrivilegeClass):
            raise ValueError("privilege must be a PrivilegeClass")
        if not isinstance(self.effect, EffectClass):
            raise ValueError("effect must be an EffectClass")
        if not isinstance(self.reversibility, Reversibility):
            raise ValueError("reversibility must be a Reversibility")
        if not isinstance(self.postcondition, str) or not self.postcondition.strip():
            raise ValueError("postcondition is required (receipt needs an observation)")
        if len(self.postcondition) > 500:
            raise ValueError("postcondition exceeds the 500 character bound")
        if type(self.preview_only) is not bool:
            raise ValueError("preview_only must be bool")
        if isinstance(self.timeout_seconds, bool) or not isinstance(self.timeout_seconds, int):
            raise ValueError("timeout_seconds must be int")
        if not 0 < self.timeout_seconds <= 3600:
            raise ValueError("timeout_seconds must be in 1..3600")
        if not isinstance(self.depends_on, tuple):
            raise ValueError("depends_on must be a tuple of step ids")
        if self.effect in (EffectClass.LOCAL_WRITE, EffectClass.PROCESS, EffectClass.EXTERNAL):
            if self.reversibility is Reversibility.UNKNOWN:
                raise ValueError("an effecting step must not leave reversibility UNKNOWN")
            if self.reversibility is Reversibility.IRREVERSIBLE and self.compensation is None:
                raise ValueError("an IRREVERSIBLE step must name a compensation or be denied")
        if self.privilege is not PrivilegeClass.USER and self.effect is EffectClass.READ:
            raise ValueError("a READ step may not require elevated privilege")
        object.__setattr__(self, "capability", self.capability.strip())


@dataclass(frozen=True)
class Plan:
    """Ordered, acyclic set of steps plus the ambiguity the resolver found."""

    plan_id: str
    request_id: str
    steps: tuple[PlanStep, ...] = ()
    ambiguities: tuple[str, ...] = ()
    selection: CapabilityFault | None = None
    objective_digest: str = ""
    digital_twin: dict | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.plan_id, str) or not self.plan_id.strip():
            raise ValueError("plan_id is required")
        if not isinstance(self.request_id, str) or not self.request_id.strip():
            raise ValueError("request_id is required")
        if not isinstance(self.steps, tuple) or any(
            not isinstance(s, PlanStep) for s in self.steps
        ):
            raise ValueError("steps must be a tuple of PlanStep")
        ids = [s.step_id for s in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate step_id in plan")
        known = set(ids)
        for step in self.steps:
            for dep in step.depends_on:
                if dep not in known:
                    raise ValueError(f"unknown dependency {dep} on step {step.step_id}")
                if dep == step.step_id:
                    raise ValueError(f"step {step.step_id} depends on itself")
        self._assert_acyclic()
        if self.selection is not None and self.steps:
            raise ValueError("a NEEDS_SELECTION plan carries no executable steps yet")
        if type(self.ambiguities) is not tuple:
            raise ValueError("ambiguities must be a tuple")
        object.__setattr__(self, "plan_id", self.plan_id.strip())

    def _assert_acyclic(self) -> None:
        order = {s.step_id: i for i, s in enumerate(self.steps)}
        for step in self.steps:
            for dep in step.depends_on:
                if order[dep] >= order[step.step_id]:
                    raise ValueError(
                        f"dependency {dep}->{step.step_id} is not ordered before it (cycle guard)"
                    )

    @property
    def executable(self) -> bool:
        return bool(self.steps) and self.selection is None and not self.ambiguities

    def step(self, step_id: str) -> PlanStep | None:
        for candidate in self.steps:
            if candidate.step_id == step_id:
                return candidate
        return None

    def to_public_dict(self) -> dict[str, object]:
        return {
            "plan_id": self.plan_id,
            "request_id": self.request_id,
            "objective_digest": self.objective_digest,
            "ambiguities": list(self.ambiguities),
            "selection": None if self.selection is None else self.selection.to_public_dict(),
            "steps": [
                {
                    "step_id": s.step_id,
                    "capability": s.capability,
                    "capability_version": s.capability_version,
                    "target": s.target,
                    "arguments": dict(s.arguments),
                    "privilege": s.privilege.value,
                    "effect": s.effect.value,
                    "reversibility": s.reversibility.value,
                    "postcondition": s.postcondition,
                    "precondition_digest": s.precondition_digest,
                    "depends_on": list(s.depends_on),
                    "timeout_seconds": s.timeout_seconds,
                    "compensation": s.compensation,
                    "preview_only": s.preview_only,
                }
                for s in self.steps
            ],
        }
