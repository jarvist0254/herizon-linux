"""Full §5.5 availability ladder + §5.4 registry metadata over the existing broker.

``li/capabilities/broker.py`` already fail-closes and already carries an
``availability`` string.  HZ-066 requires the seven-state ladder, structured
``NEEDS_SELECTION`` candidates, policy-class declaration per capability, and the
``installed → connected → callable → tested`` stage ladder — **while keeping
``allowed: bool`` back-compat** for the ~100 existing broker tests.

This module does not modify the broker.  It reads its decisions and adds the
contract the broker does not yet own, and it is total over the broker's real
vocabulary: a value the broker starts emitting that is not mapped here raises
:class:`UnknownAvailability` instead of being relabelled into a plausible state.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from li.capabilities.broker import CapabilityBroker, CapabilityDecision, CapabilityRequest
from li.hz.availability import (
    INSTALL_STAGES,
    NON_SUCCESS_STATES,
    AvailabilityState,
    CapabilityFault,
)
from li.hz.policy import POLICY_BEHAVIOR, PolicyClass

BROKER_VERSION = "capability-broker/v1"
LADDER_VERSION = "hz-ladder/v1"

#: Every ``availability`` value ``li/capabilities/broker.py`` can emit today: the
#: ``availability="..."`` call literals **and** the annotated defaults of ``_deny()``,
#: ``_allow()`` and ``CapabilityDecision``.  Measured on 2026-09-24 as 15 values (38
#: ``_deny`` sites, none of which omit the keyword, so ``denied`` is reachable only
#: through the default).  ``test_broker_vocabulary_is_still_fully_mapped`` recomputes
#: this from source and fails if the broker grows a value that is not listed, because
#: a silent fall-through would turn an unknown refusal into a plausible-looking one.
BROKER_AVAILABILITY_VOCABULARY: frozenset[str] = frozenset(
    {
        "available",
        "denied",
        "offline",
        "not_allowlisted",
        "handler_missing",
        "identity_collision",
        "identity_mismatch",
        "invalid_args",
        "not_registered",
        "unavailable",
        "unauthorized",
        "conflict",
        "error",
        "refused_exec",
        "refused_cloud",
    }
)

#: Map each producer value onto the §5.5 state and a stable HZ code.
_LADDER_TABLE: dict[str, tuple[AvailabilityState, str, str, str]] = {
    "available": (AvailabilityState.AVAILABLE, "HZ_OK", "operator.use", "HEZ"),
    "offline": (AvailabilityState.UNAVAILABLE, "HZ_OFFLINE", "network.restore", "PLATFORM"),
    "not_allowlisted": (
        AvailabilityState.DENIED,
        "HZ_NOT_ALLOWLISTED",
        "registry.register",
        "HEZ",
    ),
    "handler_missing": (
        AvailabilityState.UNAVAILABLE,
        "HZ_HANDLER_MISSING",
        "adapter.bind",
        "HEZ",
    ),
    "identity_collision": (
        AvailabilityState.DENIED,
        "HZ_IDENTITY_COLLISION",
        "task.reconcile_identity",
        "HEZ",
    ),
    "identity_mismatch": (
        AvailabilityState.DENIED,
        "HZ_IDENTITY_MISMATCH",
        "task.reconcile_identity",
        "HEZ",
    ),
    "invalid_args": (
        AvailabilityState.UNAVAILABLE,
        "HZ_ARGUMENTS_INVALID",
        "plan.recompile_arguments",
        "HEZ",
    ),
    "not_registered": (
        AvailabilityState.UNAVAILABLE,
        "HZ_TARGET_NOT_REGISTERED",
        "root.register",
        "HEZ",
    ),
    "unavailable": (
        AvailabilityState.UNAVAILABLE,
        "HZ_ADAPTER_UNBOUND",
        "adapter.bind",
        "HEZ",
    ),
    "unauthorized": (
        AvailabilityState.DENIED,
        "HZ_PERMISSION_DENIED",
        "authority.grant",
        "HEZ",
    ),
    # ``_deny()``'s own default: a refusal that named no more specific cause.  Mapped
    # separately from ``unauthorized`` so an unspecified refusal never masquerades as
    # a permission one with a different owner and remediation.
    "denied": (
        AvailabilityState.DENIED,
        "HZ_REFUSED_UNSPECIFIED",
        "operator.review",
        "HEZ",
    ),
    "conflict": (
        AvailabilityState.NEEDS_SELECTION,
        "HZ_TARGET_AMBIGUOUS",
        "operator.select_target",
        "OPERATOR",
    ),
    "error": (AvailabilityState.UNAVAILABLE, "HZ_ADAPTER_ERROR", "operator.review", "HEZ"),
    "refused_exec": (
        AvailabilityState.DENIED,
        "HZ_EXEC_REFUSED",
        "plan.use_capability",
        "HEZ",
    ),
    "refused_cloud": (
        AvailabilityState.DENIED,
        "HZ_CLOUD_REFUSED",
        "lane.admit_local",
        "HEZ",
    ),
}


class UnknownAvailability(LookupError):
    """Raised when the broker emits a value this contract does not know."""


@dataclass(frozen=True)
class RegistryEntry:
    """§5.4 broker-facing capability metadata: what an effect may cost and how to undo it.

    Seam note for the symmetry pass.  ``li/intent/resolver.py`` also declares a
    ``RegistryEntry``; that one is the *resolver-facing* declaration (aliases,
    ``ai_required``/``network_required``/``device_required``, observation checks) used to
    match an outcome phrase.  This one carries the fields only the broker and a receipt
    need (data classification, cancel semantics, compensation limit, idempotency).  They
    are not two copies of one thing, but they are two names for one word, and merging
    them into one type with two views is the open reconciliation item.
    """

    name: str
    version: str
    platform: str
    argument_schema: Mapping[str, str]
    policy_class: PolicyClass
    data_classification: str
    required_privilege: str
    idempotent: bool
    timeout_seconds: int
    cancel_semantics: str
    observation_method: str
    compensation_limit: str
    stage: str = "installed"
    account_scope: str | None = None
    allowed_effects: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.version.strip():
            raise ValueError("name and version are required")
        if self.platform not in ("windows", "linux", "neutral"):
            raise ValueError("platform must be windows|linux|neutral")
        if self.stage not in INSTALL_STAGES:
            raise ValueError(f"stage must be one of {INSTALL_STAGES}")
        if not isinstance(self.policy_class, PolicyClass):
            raise ValueError("policy_class must be declared, not defaulted")
        if self.data_classification not in ("public", "internal", "private", "credential"):
            raise ValueError("data_classification must be declared")
        if self.cancel_semantics not in ("safe", "drain", "unsafe", "none"):
            raise ValueError("cancel_semantics must be declared")
        if not self.observation_method.strip():
            raise ValueError(
                "observation_method is required — a receipt needs a way to re-read the target"
            )
        if not isinstance(self.argument_schema, Mapping) or not self.argument_schema:
            raise ValueError("argument_schema must declare at least the target")
        if self.policy_class is PolicyClass.CONSEQUENTIAL and self.compensation_limit == "":
            raise ValueError("a Consequential capability must state its compensation limit")


class CapabilityRegistry:
    """Versioned registry.  ``discover()`` returns only callable, allowlisted entries."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], RegistryEntry] = {}
        self._states: dict[tuple[str, str], AvailabilityState] = {}
        self._candidates: dict[tuple[str, str], tuple[str, ...]] = {}

    def register(self, entry: RegistryEntry, state: AvailabilityState) -> None:
        key = (entry.name, entry.version)
        if key in self._entries:
            raise ValueError(f"{entry.name}@{entry.version} already registered")
        self._entries[key] = entry
        self._states[key] = state

    def bind_providers(
        self,
        name: str,
        version: str,
        providers: Sequence[str],
        state: AvailabilityState = AvailabilityState.NEEDS_SELECTION,
    ) -> None:
        if (name, version) not in self._entries:
            raise KeyError(f"{name}@{version} is not registered")
        if not providers:
            raise ValueError("NEEDS_SELECTION requires candidates")
        self._candidates[(name, version)] = tuple(providers)
        self._states[(name, version)] = state

    def entry(self, name: str, version: str) -> RegistryEntry | None:
        return self._entries.get((name, version))

    def state(self, name: str, version: str) -> AvailabilityState:
        key = (name, version)
        if key not in self._entries:
            return AvailabilityState.NOT_CHECKED
        return self._states[key]

    def policy_class(self, name: str, version: str) -> PolicyClass | None:
        entry = self.entry(name, version)
        return None if entry is None else entry.policy_class

    def discover(self) -> tuple[dict[str, Any], ...]:
        """Callable-only discovery (§5.4: connected elsewhere is not available here)."""
        out: list[dict[str, Any]] = []
        for (name, version), entry in sorted(self._entries.items()):
            state = self._states[(name, version)]
            if state not in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED):
                continue
            out.append(
                {
                    "capability_id": name,
                    "version": version,
                    "platform": entry.platform,
                    "mode": entry.policy_class.value,
                    "stage": entry.stage,
                    "arguments": dict(entry.argument_schema),
                    "ladder_version": LADDER_VERSION,
                }
            )
        return tuple(out)

    def describe(self, name: str, version: str) -> dict[str, Any]:
        """Structured state for one entry, including why it is not available."""
        entry = self.entry(name, version)
        if entry is None:
            return CapabilityFault(
                state=AvailabilityState.NOT_CHECKED,
                capability=f"{name}@{version}",
                code="HZ_CAPABILITY_UNREGISTERED",
                reason=f"{name}@{version} is not registered in this build",
                owner="HEZ",
                next_action="registry.register",
                message="That action is not part of this build yet.",
            ).to_public_dict()
        state = self._states[(name, version)]
        candidates = self._candidates.get((name, version), ())
        fault = CapabilityFault(
            state=state,
            capability=f"{name}@{version}",
            code="HZ_OK" if state in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED)
            else "HZ_CAPABILITY_" + state.value,
            reason=POLICY_BEHAVIOR[entry.policy_class.value],
            owner="HEZ",
            next_action="operator.select_target" if candidates else "operator.review",
            message=f"{name}@{version} is {state.value.lower()}.",
            candidates=candidates,
            stage=entry.stage,
        )
        payload = fault.to_public_dict()
        payload["entry_version"] = entry.version
        payload["required_privilege"] = entry.required_privilege
        payload["idempotent"] = entry.idempotent
        payload["cancel_semantics"] = entry.cancel_semantics
        return payload


def ladder_key(value: str) -> str:
    """Validate a broker availability value, raising instead of defaulting."""
    if value not in _LADDER_TABLE:
        raise UnknownAvailability(
            f"broker availability {value!r} is not mapped onto the §5.5 ladder; "
            f"known: {sorted(_LADDER_TABLE)}"
        )
    return value


def ladder_state_for_availability(value: str) -> AvailabilityState:
    return _LADDER_TABLE[ladder_key(value)][0]


def fault_from_decision(
    decision: CapabilityDecision, *, capability: str | None = None
) -> CapabilityFault:
    """Project a broker decision onto a structured fault without losing its reason."""
    raw = getattr(decision, "availability", "error")
    # UnknownAvailability propagates: a value the broker starts emitting must crash
    # loudly here rather than be filed under a plausible-looking code.
    state, code, next_action, owner = _LADDER_TABLE[ladder_key(raw)]
    name = capability if capability is not None else decision.capability_id
    candidates: tuple[str, ...] = ()
    if state is AvailabilityState.NEEDS_SELECTION:
        result = getattr(decision, "result", None)
        data = getattr(result, "data", None) or {}
        listed = data.get("candidates") if isinstance(data, Mapping) else None
        candidates = tuple(str(c) for c in (listed or ())) or (name,)
    return CapabilityFault(
        state=state,
        capability=name,
        code=code,
        reason=decision.reason,
        owner=owner,
        next_action=next_action,
        message=decision.reason[:400],
        candidates=candidates,
        stage="installed",
    )


class LadderBroker:
    """The §5.6 seam: the existing broker, plus the ladder and the policy gate.

    ``request()`` returns ``(decision, fault)``.  ``decision.allowed`` is unchanged,
    so existing broker tests keep passing; ``fault`` is what HZ consumers read.
    """

    VERSION = LADDER_VERSION

    def __init__(
        self,
        broker: CapabilityBroker,
        registry: CapabilityRegistry,
        *,
        policy_gate: Callable[[RegistryEntry, CapabilityRequest], CapabilityFault | None]
        | None = None,
    ) -> None:
        if not isinstance(broker, CapabilityBroker):
            raise TypeError("broker must be the shared CapabilityBroker")
        self._broker = broker
        self._registry = registry
        self._policy_gate = policy_gate

    def discover(self) -> tuple[dict[str, Any], ...]:
        return self._registry.discover()

    def request(self, request: CapabilityRequest) -> tuple[CapabilityDecision, CapabilityFault]:
        entry = self._registry.entry(request.capability_id, str(request.args.get("_version", "1")))
        if entry is not None and self._policy_gate is not None:
            refused = self._policy_gate(entry, request)
            if refused is not None:
                return (
                    CapabilityDecision(
                        allowed=False,
                        capability_id=request.capability_id,
                        reason=f"policy gate refused: {refused.reason}",
                        local_task_id=request.local_task_id,
                        result=None,
                        requester=request.requester,
                        requester_id=request.requester_id,
                        conversation_id=request.conversation_id,
                        factory_task_id=request.factory_task_id,
                        offline=False,
                        availability="unauthorized",
                    ),
                    refused,
                )
        decision = self._broker.request(request)
        return (decision, fault_from_decision(decision))
