"""Herizon OS control-plane contracts (HZ lane, P9).

Additive namespace required by ``docs/portfolio/ARCHITECTURE.md`` §5.5 (capability
availability ladder), §5.2 (policy classes), §6 (head envelope), §3.2 (receipt) and
§8 (Decimal business values).  ARCHITECTURE's logical implementation map assigns
paths for ``li/intent/``, ``li/errors/`` and the existing ``li/capabilities/``
broker but not for the vocabulary those share, so this package exists to keep one
dependency direction:

    li/capabilities/*, li/intent/*, li/errors/*, li/heads/*, li/workspace/*
        -> li/hz/*   (nothing here imports back out)

Nothing here performs I/O, launches a model, or parses prose.
"""
from li.hz.availability import (
    AVAILABILITY_STATES,
    INSTALL_STAGES,
    NON_SUCCESS_STATES,
    SELECTION_STATES,
    TERMINAL_AVAILABILITY_STATES,
    AvailabilityState,
    CapabilityFault,
)
from li.hz.envelope import (
    CONFIDENCE_BANDS,
    EvidenceRef,
    HeadEnvelope,
    HeadName,
    VetoDecision,
)
from li.hz.plan import (
    EFFECT_CLASSES,
    EffectClass,
    IntentRequest,
    Plan,
    PlanStep,
    PrivilegeClass,
    Reversibility,
)
from li.hz.policy import (
    POLICY_BEHAVIOR,
    Authority,
    PolicyClass,
    policy_for_step,
)
from li.hz.receipt import (
    EFFECT_STATES,
    RECEIPT_SCHEMA_VERSION,
    VERIFICATION_OUTCOMES,
    ActionReceipt,
    VerificationOutcome,
)
from li.hz.values import (
    BusinessValueError,
    canonical_digest,
    canonical_json,
    cents_to_usd,
    decimal_quantity,
    money,
    parse_iso8601_utc,
    stable_id,
    usd_to_cents,
)

__all__ = [
    "AVAILABILITY_STATES",
    "INSTALL_STAGES",
    "NON_SUCCESS_STATES",
    "SELECTION_STATES",
    "TERMINAL_AVAILABILITY_STATES",
    "AvailabilityState",
    "CapabilityFault",
    "CONFIDENCE_BANDS",
    "EvidenceRef",
    "HeadEnvelope",
    "HeadName",
    "VetoDecision",
    "EFFECT_CLASSES",
    "EffectClass",
    "IntentRequest",
    "Plan",
    "PlanStep",
    "PrivilegeClass",
    "Reversibility",
    "POLICY_BEHAVIOR",
    "Authority",
    "PolicyClass",
    "policy_for_step",
    "EFFECT_STATES",
    "RECEIPT_SCHEMA_VERSION",
    "VERIFICATION_OUTCOMES",
    "ActionReceipt",
    "VerificationOutcome",
    "BusinessValueError",
    "canonical_digest",
    "canonical_json",
    "cents_to_usd",
    "decimal_quantity",
    "money",
    "parse_iso8601_utc",
    "stable_id",
    "usd_to_cents",
]
