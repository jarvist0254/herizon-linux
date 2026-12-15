"""Policy classes and the authority rule — ARCHITECTURE.md §5.2, §4.1.

``Observe`` may run under active task authority.  ``Reversible`` needs an explicit
standing policy.  ``Consequential`` needs a concrete preview *and* applicable
authority.  ``Unsupported`` is denied without execution.  Authority is resolved from
an :class:`Authority` record; a model or retrieved document can never widen it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.plan import EffectClass, Plan, PlanStep, PrivilegeClass
from li.hz.values import parse_iso8601_utc


class PolicyClass(str, Enum):
    OBSERVE = "OBSERVE"
    REVERSIBLE = "REVERSIBLE"
    CONSEQUENTIAL = "CONSEQUENTIAL"
    UNSUPPORTED = "UNSUPPORTED"


#: The §5.2 table as machine data, so a test can assert the table and the code agree.
POLICY_BEHAVIOR: dict[str, str] = {
    PolicyClass.OBSERVE.value: "may run under active task authority",
    PolicyClass.REVERSIBLE.value: "may auto-run only under an explicit standing policy",
    PolicyClass.CONSEQUENTIAL.value: "requires concrete preview and applicable authority",
    PolicyClass.UNSUPPORTED.value: "deny or request target selection, without execution",
}

_EFFECT_TO_POLICY: dict[str, PolicyClass] = {
    EffectClass.NONE.value: PolicyClass.OBSERVE,
    EffectClass.READ.value: PolicyClass.OBSERVE,
    EffectClass.LOCAL_WRITE.value: PolicyClass.REVERSIBLE,
    EffectClass.PROCESS.value: PolicyClass.CONSEQUENTIAL,
    EffectClass.EXTERNAL.value: PolicyClass.CONSEQUENTIAL,
}


def policy_for_step(step: PlanStep) -> PolicyClass:
    """Classify from the declared effect, never from a caller-supplied label."""
    return _EFFECT_TO_POLICY[step.effect.value]


@dataclass(frozen=True)
class Authority:
    """A resolved authority record (§4.1).

    ``expiry`` and ``limits`` are enforced here rather than trusted from the caller.
    A capability id is granted explicitly; ``allowed_roots`` is a prefix set, matched
    case-insensitively on the drive component so Windows and Linux agree.
    """

    authority_id: str
    task_id: str
    capabilities: frozenset[str]
    allowed_roots: tuple[str, ...] = ()
    purpose: str = ""
    expiry: str | None = None
    standing_policy: bool = False
    elevated: bool = False
    limit_effects: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.authority_id, str) or not self.authority_id.strip():
            raise ValueError("authority_id is required")
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id is required")
        if not isinstance(self.capabilities, frozenset):
            raise ValueError("capabilities must be a frozenset of capability ids")
        if any(not isinstance(c, str) or not c.strip() for c in self.capabilities):
            raise ValueError("capability ids must be non-empty strings")
        if not isinstance(self.allowed_roots, tuple):
            raise ValueError("allowed_roots must be a tuple")
        if type(self.standing_policy) is not bool or type(self.elevated) is not bool:
            raise ValueError("standing_policy/elevated must be bool")
        if self.limit_effects is not None:
            if isinstance(self.limit_effects, bool) or not isinstance(self.limit_effects, int):
                raise ValueError("limit_effects must be int or None")
            if self.limit_effects < 0:
                raise ValueError("limit_effects must not be negative")

    def covers(self, step: PlanStep) -> CapabilityFault | None:
        """``None`` when the authority covers the step, else the structured refusal."""
        if step.capability not in self.capabilities:
            return CapabilityFault(
                state=AvailabilityState.DENIED,
                capability=step.capability,
                code="HZ_AUTHORITY_CAPABILITY_NOT_GRANTED",
                reason=f"authority {self.authority_id} does not grant {step.capability}",
                owner="HEZ",
                next_action="authority.grant",
                message="This task was not given permission for that action.",
            )
        if step.privilege is not PrivilegeClass.USER and not self.elevated:
            return CapabilityFault(
                state=AvailabilityState.DENIED,
                capability=step.capability,
                code="HZ_AUTHORITY_PRIVILEGE_REQUIRED",
                reason=f"{step.privilege.value} privilege is not present in authority {self.authority_id}",
                owner="HEZ",
                next_action="authority.grant_privilege",
                message="This action needs administrator permission that the task does not hold.",
            )
        root = _root_of(step.target)
        # ``root`` is None for a registered reference, and a registered reference is
        # scoped by its own registry, not by a filesystem root — so the containment test
        # below applies only to targets that actually name a place on disk.  An empty
        # ``allowed_roots`` remains "no root restriction declared", which is what every
        # existing caller relies on.
        if root and self.allowed_roots and not any(
            path_in_scope(step.target, granted) for granted in self.allowed_roots
        ):
            return CapabilityFault(
                state=AvailabilityState.DENIED,
                capability=step.capability,
                code="HZ_AUTHORITY_TARGET_OUT_OF_SCOPE",
                reason=f"target {step.target} is outside authority {self.authority_id} allowed roots",
                owner="HEZ",
                next_action="authority.grant_root",
                message="The selected location is outside the folders this task may touch.",
                evidence_refs=(step.target,),
            )
        if self.expiry is not None:
            try:
                expires = parse_iso8601_utc(self.expiry)
            except Exception as exc:  # noqa: BLE001 - an unparsable expiry is never trusted
                return CapabilityFault(
                    state=AvailabilityState.DENIED,
                    capability=step.capability,
                    code="HZ_AUTHORITY_EXPIRY_UNPARSABLE",
                    reason=f"authority expiry is not a valid timestamp: {exc}",
                    owner="HEZ",
                    next_action="authority.reissue",
                    message="The permission record for this task could not be read.",
                )
            if expires <= _now():
                return CapabilityFault(
                    state=AvailabilityState.DENIED,
                    capability=step.capability,
                    code="HZ_AUTHORITY_EXPIRED",
                    reason=f"authority {self.authority_id} expired at {self.expiry}",
                    owner="HEZ",
                    next_action="authority.reissue",
                    message="The permission for this task has expired.",
                )
        return None

    def behavior_fault(self, policy: PolicyClass, step: PlanStep) -> CapabilityFault | None:
        """The §5.2 default-behavior gate, separate from scope coverage."""
        if policy is PolicyClass.UNSUPPORTED:
            # §5.2: an Unsupported capability is denied without execution.  Returning
            # None here would make the fourth policy class the permissive one, which is
            # how a default arm ends up granting what it was meant to refuse.
            return CapabilityFault(
                state=AvailabilityState.DENIED,
                capability=step.capability,
                code="HZ_POLICY_CLASS_UNSUPPORTED",
                reason=f"{policy.value} capabilities are denied without execution",
                owner="HEZ",
                next_action="operator.select_target",
                message="That action is not supported, and nothing was changed.",
            )
        if policy is PolicyClass.REVERSIBLE and not self.standing_policy:
            return CapabilityFault(
                state=AvailabilityState.DENIED,
                capability=step.capability,
                code="HZ_POLICY_STANDING_POLICY_REQUIRED",
                reason="a Reversible effect needs an explicit standing policy",
                owner="HEZ",
                next_action="policy.enable_standing",
                message="This change is not allowed to happen automatically.",
            )
        if policy is PolicyClass.CONSEQUENTIAL:
            return None  # preview requirement is enforced by the caller's preview check
        return None

    def effect_budget_fault(self, plan: Plan) -> CapabilityFault | None:
        """How much a single step may cost, checked against the whole plan.

        ``limit_effects`` counts effecting steps, not steps: an ``Observe`` read costs
        nothing.  A limit of zero is an exhausted budget, not an unbounded one.
        """
        if self.limit_effects is None:
            return None
        used = sum(1 for s in plan.steps if s.effect is not EffectClass.NONE
                   and s.effect is not EffectClass.READ)
        if used > self.limit_effects:
            return CapabilityFault(
                state=AvailabilityState.DENIED,
                capability=",".join(sorted({s.capability for s in plan.steps})) or "plan",
                code="HZ_AUTHORITY_EFFECT_LIMIT_EXCEEDED",
                reason=f"plan requests {used} effecting step(s); authority "
                       f"{self.authority_id} allows {self.limit_effects}",
                owner="HEZ",
                next_action="authority.grant",
                message="This task is not allowed to change that much at once.",
            )
        return None


def _now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


def _strip_scheme(text: str) -> str | None:
    for scheme in ("registered-file://", "registered-document://", "registered-app://", "root://"):
        if text.startswith(scheme):
            return text[len(scheme) :]
    if "://" in text:
        return None
    return text


def _is_unc(text: str) -> bool:
    return text.startswith("//")


def path_in_scope(candidate: str, granted: str) -> bool:
    """Is ``candidate`` inside the granted root?  Containment, not root equality.

    Collapsing every POSIX path to a single ``"/"`` root — which is what a
    root-equality test does — makes POSIX scope enforcement vacuous: any absolute path
    is "in" ``/``.  Windows drive paths share the same flaw one level up, where
    ``C:`` would swallow every path on the volume.  So scope is compared as a real
    prefix of the granted root itself, and a UNC target is never in scope of a local
    root (or the reverse), because those are different authorities.

    Case folding applies only to the forms that are genuinely case-insensitive — a
    Windows drive path or a UNC share — so a Linux path cannot be smuggled past a
    case-folded comparison.
    """
    cand = _strip_scheme(candidate)
    root = _strip_scheme(granted)
    if cand is None or root is None:
        return False
    cand = cand.replace("\\", "/")
    root = root.replace("\\", "/")
    if _is_unc(cand) != _is_unc(root):
        return False
    win_like = len(cand) >= 2 and cand[1] == ":"
    fold = win_like or _is_unc(cand)
    if fold:
        cand = cand.upper()
        root = root.upper()
    root = root.rstrip("/") or (root if root else "/")
    cand = cand.rstrip("/") or cand
    return cand == root or cand.startswith(root + "/")


def _root_of(target: str) -> str | None:
    text = _strip_scheme(target)
    if text is None:
        return None
    if len(text) >= 2 and text[1] == ":":
        return text[:2].upper()
    if _is_unc(text):
        # The authority is the host/share, not "/" — that is what makes a UNC grant
        # mean something.
        parts = [p for p in text.split("/") if p]
        return "//" + "/".join(parts[:2]) if parts else None
    if text.startswith("/"):
        return text
    return None
