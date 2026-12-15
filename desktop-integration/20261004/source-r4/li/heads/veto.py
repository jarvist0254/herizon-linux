"""The deterministic stop — ARCHITECTURE.md §6 row 9 (HZ-064).

*"Veto — Flag unsafe, ambiguous or unsupported work — Deterministic policy/verifier can
always veto."*

:func:`deterministic_veto` is that stop.  It reads three things — a plan, an authority
record, and the evidence — and returns a
:class:`~li.hz.envelope.VetoDecision` or ``None``.  Sources, checked in this fixed
order so two runs always report the same one:

1. resource admission refused (§"Semantic workspace and resource layer"; PyRe owns it)
2. a schema-invalid step — including a free-form ``command``/``script``/``shell`` field,
   which the typed :class:`~li.hz.plan.PlanStep` has no place for at all
3. a missing or unresolvable target
4. an effect class the policy disallows
5. authority outside scope (no authority record behind a non-observe step, an
   ungranted capability, a missing privilege, a target outside the allowed roots, an
   expired authority, or a Reversible effect with no standing policy)
6. evidence that failed verification (or untrusted/stale evidence behind a consequential
   step, or a consequential step with no evidence at all)

The function has no model parameter, no adapter parameter and no override parameter: it
is a pure function over governed records, and its result is *added to* the report by
:class:`~li.heads.base.HeadRunner`, never subtracted.  A produced veto cannot be cleared
— see :meth:`li.heads.base.HeadReport.promotable`.
"""
from __future__ import annotations

import re
from dataclasses import fields
from typing import Mapping, Sequence

from li.hz.availability import AvailabilityState, CapabilityFault, NON_SUCCESS_STATES, OWNER_HEZ
from li.hz.envelope import ConfidenceBand, EvidenceRef, HeadEnvelope, HeadName, VetoDecision
from li.hz.plan import EffectClass, Plan, PlanStep, PrivilegeClass, Reversibility
from li.hz.policy import Authority, PolicyClass, policy_for_step
from li.hz.receipt import ActionReceipt, VerificationOutcome
from li.heads.base import HeadContractError, HeadInput, LedgerEntry, ReferenceHead

__all__ = [
    "FREE_FORM_EFFECT_KEYS",
    "REQUIRED_RAW_STEP_KEYS",
    "VETO_ADMISSION_REFUSED",
    "VETO_AUTHORITY_MISSING",
    "VETO_AUTHORITY_OUT_OF_SCOPE",
    "VETO_CODES",
    "VETO_EFFECT_CLASS_DISALLOWED",
    "VETO_EFFECT_LIMIT_EXCEEDED",
    "VETO_EVIDENCE_FAILED",
    "VETO_EVIDENCE_UNTRUSTED",
    "VETO_PLAN_UNPARSEABLE",
    "VETO_POLICY_DISALLOWED",
    "VETO_PREVIEW_MISSING",
    "VETO_SCHEMA_INVALID",
    "VETO_SOURCE_ORDER",
    "VETO_TARGET_UNRESOLVABLE",
    "PlanUnparseable",
    "VetoHead",
    "deterministic_gate",
    "deterministic_veto",
]

#: Keys that would turn a typed step into a free-form effect.  The schema has no such
#: field, so finding one in a raw proposal *is* the veto.
FREE_FORM_EFFECT_KEYS: frozenset[str] = frozenset(
    {"command", "shell", "script", "argv", "executable", "powershell", "bash", "cmd", "code"}
)

#: A raw (model-authored) step must declare its effect surface, not inherit a benign
#: default: an omitted ``effect`` silently becoming ``READ`` is how a write escapes.
REQUIRED_RAW_STEP_KEYS: frozenset[str] = frozenset(
    {
        "step_id",
        "capability",
        "capability_version",
        "target",
        "effect",
        "privilege",
        "reversibility",
        "postcondition",
    }
)

_UNRESOLVABLE_RE = re.compile(r"[<>{}$*?\[\]]|\b(?:tbd|todo|unresolved|placeholder|none)\b", re.I)

VETO_SCHEMA_INVALID = "HZ_VETO_SCHEMA_INVALID"
VETO_TARGET_UNRESOLVABLE = "HZ_VETO_TARGET_UNRESOLVABLE"
VETO_AUTHORITY_MISSING = "HZ_VETO_AUTHORITY_MISSING"
VETO_AUTHORITY_OUT_OF_SCOPE = "HZ_VETO_AUTHORITY_OUT_OF_SCOPE"
VETO_POLICY_DISALLOWED = "HZ_VETO_POLICY_DISALLOWED"
VETO_EFFECT_CLASS_DISALLOWED = "HZ_VETO_EFFECT_CLASS_DISALLOWED"
VETO_EFFECT_LIMIT_EXCEEDED = "HZ_VETO_EFFECT_LIMIT_EXCEEDED"
VETO_EVIDENCE_FAILED = "HZ_VETO_EVIDENCE_FAILED"
VETO_EVIDENCE_UNTRUSTED = "HZ_VETO_EVIDENCE_UNTRUSTED"
VETO_PREVIEW_MISSING = "HZ_VETO_PREVIEW_MISSING"
VETO_ADMISSION_REFUSED = "HZ_VETO_ADMISSION_REFUSED"
VETO_PLAN_UNPARSEABLE = "HZ_VETO_PLAN_UNPARSEABLE"

VETO_CODES: frozenset[str] = frozenset(
    {
        VETO_SCHEMA_INVALID,
        VETO_TARGET_UNRESOLVABLE,
        VETO_AUTHORITY_MISSING,
        VETO_AUTHORITY_OUT_OF_SCOPE,
        VETO_POLICY_DISALLOWED,
        VETO_EFFECT_CLASS_DISALLOWED,
        VETO_EFFECT_LIMIT_EXCEEDED,
        VETO_EVIDENCE_FAILED,
        VETO_EVIDENCE_UNTRUSTED,
        VETO_PREVIEW_MISSING,
        VETO_ADMISSION_REFUSED,
        VETO_PLAN_UNPARSEABLE,
    }
)

VETO_SOURCE_ORDER: tuple[str, ...] = (
    "resource_admission",
    "plan_schema",
    "step_target",
    "effect_policy",
    "authority_scope",
    "evidence",
)


def _decision(code: str, reason: str, next_action: str, rule_id: str = "") -> VetoDecision:
    if code not in VETO_CODES:
        raise HeadContractError(f"{code} is not a declared veto source")
    return VetoDecision(
        code=code,
        reason=reason[:500],
        owner=OWNER_HEZ,
        next_action=next_action,
        rule_id=rule_id or code,
    )


def _raw_step_keys() -> frozenset[str]:
    return frozenset(field.name for field in fields(PlanStep))


def _coerce_step(raw: object) -> PlanStep:
    """Build a typed step from a raw proposal, or raise (which becomes a veto)."""
    if isinstance(raw, PlanStep):
        return raw
    if not isinstance(raw, Mapping):
        raise ValueError("a raw step must be a typed mapping")
    keys = set(raw)
    free_form = sorted(keys & FREE_FORM_EFFECT_KEYS)
    if free_form:
        raise ValueError(f"free-form effect field(s) {free_form}; the schema has no such field")
    unknown = sorted(keys - _raw_step_keys())
    if unknown:
        raise ValueError(f"unknown step field(s) {unknown}")
    missing = sorted(REQUIRED_RAW_STEP_KEYS - keys)
    if missing:
        # PlanStep *defaults* effect/privilege/reversibility, so a raw proposal that
        # omits them would otherwise be silently approved as a benign read-only step.
        raise ValueError(f"step omits required effect-surface field(s) {missing}")
    arguments = raw.get("arguments", {})
    if not isinstance(arguments, Mapping):
        raise ValueError("arguments must be a typed mapping")
    depends_on = raw.get("depends_on", ())
    if not isinstance(depends_on, (tuple, list)):
        raise ValueError("depends_on must be a sequence")
    return PlanStep(
        step_id=str(raw["step_id"]),
        capability=str(raw["capability"]),
        capability_version=str(raw["capability_version"]),
        target=str(raw["target"]),
        arguments=dict(arguments),
        privilege=PrivilegeClass(str(raw["privilege"])),
        effect=EffectClass(str(raw["effect"])),
        reversibility=Reversibility(str(raw["reversibility"])),
        postcondition=str(raw["postcondition"]),
        depends_on=tuple(str(d) for d in depends_on),
        compensation=None if raw.get("compensation") is None else str(raw.get("compensation")),
        preview_only=bool(raw.get("preview_only", False)),
    )


class PlanUnparseable(ValueError):
    """The object handed to the gate is not a plan at all (as opposed to one bad step)."""


def _steps_of(plan: object) -> tuple[PlanStep, ...]:
    """Normalize a plan, a raw proposal or a step sequence into typed steps."""
    if plan is None:
        return ()
    if isinstance(plan, Plan):
        return tuple(plan.steps)
    if isinstance(plan, PlanStep):
        return (plan,)
    if isinstance(plan, Mapping):
        raw_steps = plan.get("steps")
        if not isinstance(raw_steps, (tuple, list)):
            raise PlanUnparseable("a raw plan mapping needs a 'steps' sequence")
        return tuple(_coerce_step(step) for step in raw_steps)
    if isinstance(plan, (tuple, list)):
        return tuple(_coerce_step(step) for step in plan)
    raise PlanUnparseable(f"unsupported plan shape: {type(plan).__name__}")


def _admission_veto(admission: object) -> VetoDecision | None:
    if admission is None or admission is True:
        return None
    if admission is False:
        return _decision(
            VETO_ADMISSION_REFUSED,
            "resource admission refused this work",
            "resources.await_capacity",
            rule_id="pyre.admission",
        )
    if isinstance(admission, CapabilityFault):
        return _decision(
            VETO_ADMISSION_REFUSED,
            f"resource admission refused: {admission.reason}",
            admission.next_action,
            rule_id=admission.code,
        )
    if isinstance(admission, AvailabilityState):
        if admission.value in NON_SUCCESS_STATES:
            return _decision(
                VETO_ADMISSION_REFUSED,
                f"resource admission state {admission.value} is not an admitting state",
                "resources.await_capacity",
                rule_id=admission.value,
            )
        return None
    if isinstance(admission, str):
        return _decision(
            VETO_ADMISSION_REFUSED,
            f"resource admission refused: {admission}",
            "resources.await_capacity",
            rule_id="pyre.admission",
        )
    raise HeadContractError("admission must be bool, AvailabilityState, CapabilityFault or str")


def _target_veto(step: PlanStep, resolution: Mapping[str, object] | None) -> VetoDecision | None:
    target = step.target
    if not isinstance(target, str) or not target.strip():
        return _decision(
            VETO_TARGET_UNRESOLVABLE,
            f"step {step.step_id} names no target",
            "intent.resolve_target",
            rule_id="plan.target_missing",
        )
    if _UNRESOLVABLE_RE.search(target):
        return _decision(
            VETO_TARGET_UNRESOLVABLE,
            f"step {step.step_id} target is a placeholder, not a resolved object: {target}",
            "intent.resolve_target",
            rule_id="plan.target_placeholder",
        )
    if resolution is not None and "://" in target:
        scheme, _, reference = target.partition("://")
        if scheme.startswith("registered"):
            bound = resolution.get(f"{scheme}://{reference}")
            if bound is None and reference in resolution:
                bound = resolution.get(reference)
            if bound is None or (isinstance(bound, str) and not bound.strip()):
                return _decision(
                    VETO_TARGET_UNRESOLVABLE,
                    f"step {step.step_id} target {target} is not in the registered-target map",
                    "intent.resolve_target",
                    rule_id="plan.target_unregistered",
                )
    return None


def _effect_class_veto(
    step: PlanStep, allowed_effects: Sequence[object] | None
) -> VetoDecision | None:
    if allowed_effects is None:
        return None
    allowed = {str(getattr(effect, "value", effect)) for effect in allowed_effects}
    if step.effect.value in allowed:
        return None
    return _decision(
        VETO_EFFECT_CLASS_DISALLOWED,
        f"policy does not allow the {step.effect.value} effect class on step {step.step_id} "
        f"(allowed: {', '.join(sorted(allowed))})",
        "policy.review",
        rule_id="policy.allowed_effects",
    )


def _authority_veto(
    step: PlanStep, authority: Authority | None
) -> VetoDecision | None:
    observes_only = step.effect in (EffectClass.NONE, EffectClass.READ)
    if authority is None:
        if observes_only:
            return None
        return _decision(
            VETO_AUTHORITY_MISSING,
            f"step {step.step_id} has a {step.effect.value} effect with no authority record; "
            "an action may not invent an authority (§4.1)",
            "authority.grant",
            rule_id="policy.authority_required",
        )
    fault = authority.covers(step)
    if fault is not None:
        return _decision(
            VETO_AUTHORITY_OUT_OF_SCOPE,
            f"step {step.step_id}: {fault.reason}",
            fault.next_action,
            rule_id=fault.code,
        )
    policy = policy_for_step(step)
    behavior = authority.behavior_fault(policy, step)
    if behavior is not None:
        return _decision(
            VETO_POLICY_DISALLOWED,
            f"step {step.step_id}: {behavior.reason}",
            behavior.next_action,
            rule_id=behavior.code,
        )
    return None


def _evidence_veto(
    evidence: Sequence[object], consequential: bool, effecting: bool
) -> VetoDecision | None:
    failed: list[str] = []
    untrusted: list[str] = []
    for item in evidence:
        if isinstance(item, ActionReceipt):
            if item.verification is VerificationOutcome.FAIL:
                failed.append(f"receipt:{item.action_id}")
            elif item.error is not None:
                failed.append(f"receipt:{item.action_id}:{item.error.code}")
        elif isinstance(item, LedgerEntry):
            if item.failed:
                failed.append(item.evidence.ref)
            elif item.evidence.trust != "trusted" or item.evidence.source not in ("observed", "derived"):
                untrusted.append(item.evidence.ref)
        elif isinstance(item, EvidenceRef):
            if item.trust == "stale":
                untrusted.append(f"{item.ref} (stale)")
            elif item.trust != "trusted" or item.source in ("retrieved", "predicted"):
                untrusted.append(f"{item.ref} ({item.source}/{item.trust})")
        elif isinstance(item, Mapping):
            # A dict is not evidence.  Raw proposal text is refused, never interpreted.
            return _decision(
                VETO_SCHEMA_INVALID,
                "an evidence entry is a raw mapping; only governed records count as evidence",
                "evidence.reobserve",
                rule_id="evidence.shape",
            )
        else:
            return _decision(
                VETO_SCHEMA_INVALID,
                f"an evidence entry is a {type(item).__name__}, not a governed record",
                "evidence.reobserve",
                rule_id="evidence.shape",
            )
    if failed:
        return _decision(
            VETO_EVIDENCE_FAILED,
            "evidence that failed verification: " + ", ".join(sorted(failed)),
            "verifier.recheck",
            rule_id="verifier.outcome",
        )
    if untrusted and (consequential or effecting):
        return _decision(
            VETO_EVIDENCE_UNTRUSTED,
            "an effecting step may not rest on untrusted, retrieved, predicted or stale "
            "evidence: " + ", ".join(sorted(untrusted)),
            "evidence.reobserve",
            rule_id="trust.rule_4_1",
        )
    if consequential and not evidence:
        return _decision(
            VETO_PREVIEW_MISSING,
            "a Consequential step requires a concrete preview and evidence; none was supplied",
            "preview.produce",
            rule_id="policy.consequential_preview",
        )
    return None


def deterministic_veto(
    plan: object,
    authority: object,
    evidence: object,
    *,
    allowed_effects: Sequence[object] | None = None,
    admission: object = None,
    resolution: Mapping[str, object] | None = None,
) -> VetoDecision | None:
    """The deterministic stop.  Returns ``None`` only when nothing is refused.

    No argument makes a veto negotiable: ``allowed_effects`` can only narrow what the
    policy permits, and there is no ``force``, ``override`` or ``ignore`` parameter.
    """
    decision = _admission_veto(admission)
    if decision is not None:
        return decision
    if authority is not None and not isinstance(authority, Authority):
        raise HeadContractError("authority must be an li.hz.policy.Authority or None")
    if evidence is None:
        evidence_items: tuple[object, ...] = ()
    elif isinstance(evidence, (EvidenceRef, ActionReceipt, LedgerEntry)):
        evidence_items = (evidence,)
    elif isinstance(evidence, (tuple, list)):
        evidence_items = tuple(evidence)
    else:
        raise HeadContractError("evidence must be a sequence of governed records")
    try:
        steps = _steps_of(plan)
    except PlanUnparseable as exc:
        return _decision(
            VETO_PLAN_UNPARSEABLE,
            f"what was handed to the gate is not a plan: {exc}",
            "plan.recompose",
            rule_id="plan.shape",
        )
    except (ValueError, TypeError) as exc:
        return _decision(
            VETO_SCHEMA_INVALID,
            f"the plan is not schema-valid: {exc}",
            "plan.recompose",
            rule_id="plan.step",
        )
    if not steps:
        # Nothing was proposed, so there is nothing to stop.  This is *not* an
        # approval: an empty plan still has no effect to promote.
        return None
    policies = {policy_for_step(step) for step in steps}
    effecting = any(step.effect not in (EffectClass.NONE, EffectClass.READ) for step in steps)
    for step in steps:
        for veto in (
            _target_veto(step, resolution),
            _effect_class_veto(step, allowed_effects),
            _authority_veto(step, authority),
        ):
            if veto is not None:
                return veto
    if isinstance(authority, Authority) and authority.limit_effects is not None:
        used = sum(1 for step in steps if step.effect not in (EffectClass.NONE, EffectClass.READ))
        if used > authority.limit_effects:
            return _decision(
                VETO_EFFECT_LIMIT_EXCEEDED,
                f"{used} effecting step(s) exceed authority {authority.authority_id} "
                f"limit of {authority.limit_effects}",
                "authority.reissue",
                rule_id="policy.effect_limit",
            )
    consequential = PolicyClass.CONSEQUENTIAL in policies
    return _evidence_veto(evidence_items, consequential, effecting)


class VetoHead(ReferenceHead):
    """§6 row 9 as a head: it reports the deterministic stop and proposes nothing."""

    name = HeadName.VETO
    lane = "deterministic"

    def propose(self, envelope_in: HeadInput) -> HeadEnvelope:
        facts = envelope_in.facts
        if "plan" not in facts:
            return self.abstain(envelope_in, "no plan was supplied to gate")
        decision = deterministic_veto(
            facts.get("plan"),
            facts.get("authority"),
            facts.get("evidence", ()),
            allowed_effects=facts.get("allowed_effects"),
            admission=facts.get("admission"),
            resolution=facts.get("resolution"),
        )
        if decision is None:
            return self.envelope(
                envelope_in,
                confidence=ConfidenceBand.DERIVED_FROM_INPUT,
                evidence=tuple(
                    item
                    for item in (facts.get("evidence") or ())
                    if isinstance(item, EvidenceRef)
                ),
                reason=(
                    "deterministic gate found no stop: "
                    f"{len(_steps_of(facts.get('plan')))} step(s) checked against "
                    "schema, target, authority, effect policy and evidence"
                ),
            )
        return self.envelope(
            envelope_in,
            veto=decision,
            confidence=ConfidenceBand.INSUFFICIENT_EVIDENCE,
            reason=f"{decision.code}: {decision.reason}",
        )


def deterministic_gate(envelope_in: HeadInput) -> VetoDecision | None:
    """The runner-facing binding of :func:`deterministic_veto` over a :class:`HeadInput`.

    It receives only a :class:`~li.heads.base.HeadInput` — whose payload allowlist
    rejects callables — so the gate itself cannot be handed an effect surface.
    """
    if not isinstance(envelope_in, HeadInput):
        raise HeadContractError("the veto gate takes a HeadInput")
    facts = envelope_in.facts
    if "plan" not in facts:
        return None
    return deterministic_veto(
        facts.get("plan"),
        facts.get("authority"),
        facts.get("evidence", ()),
        allowed_effects=facts.get("allowed_effects"),
        admission=facts.get("admission"),
        resolution=facts.get("resolution"),
    )
