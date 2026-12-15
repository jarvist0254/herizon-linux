"""Capability availability ladder — ARCHITECTURE.md §5.5.

Seven states, exactly three of which are terminal for a request
(``UNAVAILABLE``, ``DENIED``, ``NOT_CHECKED`` per the §13 non-negotiables:
``NOT_CHECKED``/``UNAVAILABLE``/``DISABLED`` are never success).  ``allowed: bool``
is kept derivable for the ``li/capabilities/broker.py`` back-compat field.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

OWNER_HEZ = "HEZ"
OWNER_PLATFORM = "PLATFORM"
OWNER_OPERATOR = "OPERATOR"
OWNERS = frozenset({OWNER_HEZ, OWNER_PLATFORM, OWNER_OPERATOR})


class AvailabilityState(str, Enum):
    AVAILABLE = "AVAILABLE"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"
    NEEDS_SELECTION = "NEEDS_SELECTION"
    DISABLED = "DISABLED"
    DENIED = "DENIED"
    NOT_CHECKED = "NOT_CHECKED"


AVAILABILITY_STATES: frozenset[str] = frozenset(s.value for s in AvailabilityState)

#: States that are terminal *for a request* (ARCHITECTURE §13 non-negotiable #11:
#: "structured UNAVAILABLE / NEEDS_SELECTION / DENIED (three states only)").
TERMINAL_AVAILABILITY_STATES: frozenset[str] = frozenset(
    {
        AvailabilityState.UNAVAILABLE.value,
        AvailabilityState.NEEDS_SELECTION.value,
        AvailabilityState.DENIED.value,
    }
)

#: States that may never be rendered as success (§13 non-negotiable #3).  Wider than
#: the request-terminal set: ``DISABLED`` and ``NOT_CHECKED`` are not refusals of a
#: request, but neither is a capability in one available.
NON_SUCCESS_STATES: frozenset[str] = frozenset(
    {
        AvailabilityState.UNAVAILABLE.value,
        AvailabilityState.NEEDS_SELECTION.value,
        AvailabilityState.DISABLED.value,
        AvailabilityState.DENIED.value,
        AvailabilityState.NOT_CHECKED.value,
    }
)

#: States where the caller must be handed candidates instead of a refusal.
SELECTION_STATES: frozenset[str] = frozenset({AvailabilityState.NEEDS_SELECTION.value})

#: The §5.4 discoverability ladder, kept separate from availability.
INSTALL_STAGES: tuple[str, ...] = ("installed", "connected", "callable", "tested")


@dataclass(frozen=True)
class CapabilityFault:
    """Structured refusal.  Automation consumes ``code``/``state``, never prose.

    ``message`` is bounded operator copy; :meth:`to_public_dict` is the wire shape
    the UI renders, and ``safe_to_retry`` is the only field a caller may use to
    decide on re-invocation.
    """

    state: AvailabilityState
    capability: str
    code: str
    reason: str
    owner: str
    next_action: str
    message: str = ""
    candidates: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    safe_to_retry: bool = False
    stage: str = "installed"

    def __post_init__(self) -> None:
        if not isinstance(self.state, AvailabilityState):
            raise ValueError("state must be an AvailabilityState")
        for field_name in ("capability", "code", "reason", "owner", "next_action"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} is required")
        if self.owner not in OWNERS:
            raise ValueError(f"owner must be one of {sorted(OWNERS)}")
        if self.stage not in INSTALL_STAGES:
            raise ValueError(f"stage must be one of {INSTALL_STAGES}")
        if not isinstance(self.candidates, tuple) or any(
            not isinstance(c, str) or not c for c in self.candidates
        ):
            raise ValueError("candidates must be a tuple of non-empty strings")
        if self.state is AvailabilityState.NEEDS_SELECTION and not self.candidates:
            raise ValueError("NEEDS_SELECTION requires at least one candidate")
        if self.state in NON_SUCCESS_STATES and self.safe_to_retry:
            raise ValueError(
                f"{self.state.value} is not a success state and cannot be marked retryable"
            )
        if len(self.message) > 400:
            raise ValueError("message exceeds the 400 character bound")
        object.__setattr__(self, "capability", self.capability.strip())
        object.__setattr__(self, "code", self.code.strip().upper())

    @property
    def allowed(self) -> bool:
        """Back-compat projection for ``CapabilityDecision.allowed``."""
        return self.state in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "capability": self.capability,
            "code": self.code,
            "reason": self.reason,
            "owner": self.owner,
            "next_action": self.next_action,
            "message": self.message,
            "candidates": list(self.candidates),
            "evidence_refs": list(self.evidence_refs),
            "safe_to_retry": self.safe_to_retry,
            "stage": self.stage,
            "allowed": self.allowed,
        }
