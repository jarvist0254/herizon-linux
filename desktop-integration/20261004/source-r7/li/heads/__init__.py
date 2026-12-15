"""Governed heads — the §6 / HZ-064 package.

Nine deterministic, model-free reference heads behind one typed envelope:

===========================  ==========================================  ====================
Head (§6 row)                Responsibility                                Boundary (enforced)
===========================  ==========================================  ====================
``INTENT_ROUTER``            select capability families, find slots      no authority, no exec
``EVIDENCE_RETRIEVER``       assemble current scoped evidence            ACL first
``PLAN_COMPOSER``            typed actions + postconditions              schema rejects free-form
``ERROR_CLASSIFIER``         observations -> stable families             raw error immutable
``EXPLANATION``              confirmed facts, labelled hypotheses        cannot invent a cause
``RECOVERY_PLANNER``         repair / rollback / safe alternatives       broker validates targets
``COMPATIBILITY``            native/sandboxed/web/Wine-Proton/VM/remote  untested = NOT_CHECKED
``CALIBRATION``              confidence + abstention                     cannot override failed evidence
``VETO``                     unsafe / ambiguous / unsupported            deterministic stop
===========================  ==========================================  ====================

The Boundary column is :data:`li.heads.base.BOUNDARY_RULES`, applied to every envelope
the runner collects; the veto is :func:`li.heads.veto.deterministic_veto` and is never
clearable — see :meth:`li.heads.base.HeadReport.promotable`.

Dependency direction stays ``li/heads/* -> li/hz/*`` (plus the reused
:func:`li.smart_router.classify_request`); nothing here imports a broker, adapter,
gateway, model or the network, and nothing here performs I/O.
"""
from __future__ import annotations

from li.heads.base import (
    ADMISSIBLE_CLAIM_KINDS,
    BOUNDARY_RULES,
    CALIBRATION_HEAD,
    CLAIM_KINDS,
    ERROR_FAMILIES,
    INFERENCE_HEAD_ORDER,
    PASSPORT_STATES,
    PROMOTABLE_BANDS,
    RECOVERY_ORDER,
    ROUTE_ORDER,
    SELF_REPORTED,
    VETO_HEAD,
    BoundaryViolation,
    CompatibilityHead,
    EffectDeniedError,
    ErrorClassifierHead,
    EvidenceRetrieverHead,
    ExplanationHead,
    Head,
    HeadContractError,
    HeadInput,
    HeadReport,
    HeadRunner,
    IntentRouterHead,
    LedgerEntry,
    PlanComposerHead,
    RecoveryPlannerHead,
    ReferenceHead,
    assert_effect_free_signature,
    band_rank,
    default_heads,
    enforce_boundary,
)
from li.heads.calibration import CalibratedBand, CalibrationHead, band_ceiling, calibrate
from li.heads.routing import (
    EFFECT_SERIALIZATION_OWNER,
    FanOutError,
    effect_sequence,
    fan_out,
    lanes_of,
)
from li.heads.veto import VETO_CODES, VetoHead, deterministic_gate, deterministic_veto

__all__ = [
    "ADMISSIBLE_CLAIM_KINDS",
    "BOUNDARY_RULES",
    "CALIBRATION_HEAD",
    "CalibratedBand",
    "CalibrationHead",
    "CompatibilityHead",
    "ErrorClassifierHead",
    "EvidenceRetrieverHead",
    "ExplanationHead",
    "FanOutError",
    "Head",
    "HeadContractError",
    "HeadInput",
    "HeadReport",
    "HeadRunner",
    "INFERENCE_HEAD_ORDER",
    "IntentRouterHead",
    "LedgerEntry",
    "PlanComposerHead",
    "PASSPORT_STATES",
    "PROMOTABLE_BANDS",
    "RECOVERY_ORDER",
    "ROUTE_ORDER",
    "RecoveryPlannerHead",
    "ReferenceHead",
    "SELF_REPORTED",
    "CLAIM_KINDS",
    "ERROR_FAMILIES",
    "BoundaryViolation",
    "EffectDeniedError",
    "EFFECT_SERIALIZATION_OWNER",
    "VETO_CODES",
    "VETO_HEAD",
    "VetoHead",
    "ALL_HEADS",
    "assert_effect_free_signature",
    "band_ceiling",
    "band_rank",
    "calibrate",
    "default_heads",
    "default_runner",
    "deterministic_gate",
    "deterministic_veto",
    "effect_sequence",
    "enforce_boundary",
    "fan_out",
    "head_modules",
    "lanes_of",
]

#: The nine §6 heads in table order — the order a fan-out result is reported in.
ALL_HEADS = (
    IntentRouterHead(),
    EvidenceRetrieverHead(),
    PlanComposerHead(),
    ErrorClassifierHead(),
    ExplanationHead(),
    RecoveryPlannerHead(),
    CompatibilityHead(),
    CalibrationHead(),
    VetoHead(),
)


def default_runner(*, use_gate: bool = False) -> HeadRunner:
    """The §6 pipeline: parallel derivation, serial calibration, deterministic stop.

    ``use_gate=False`` runs the veto as the §6 head; ``use_gate=True`` runs the same
    pure function as the runner's gate instead.  Both paths may only *add* a stop —
    neither has an argument that can remove one, and neither can be reached by a head.
    """
    heads = default_heads()
    if use_gate:
        return HeadRunner(heads, calibration=CalibrationHead(), gate=deterministic_gate)
    return HeadRunner(heads + (VetoHead(),), calibration=CalibrationHead())


def head_modules() -> tuple[str, ...]:
    """The modules that define the §6 heads.

    Derived from the classes themselves (``__module__``), so it costs no I/O and cannot
    drift from the implementation.  A test asserts none of them is the effect
    serializer named by
    :data:`li.heads.routing.EFFECT_SERIALIZATION_OWNER`.
    """
    return tuple(sorted({type(head).__module__ for head in ALL_HEADS}))
