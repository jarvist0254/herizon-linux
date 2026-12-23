"""Best-feature expansion ledger — HZ-057…060.

Ownership: ``docs/verification/2026-09-24-hz004-source-map-and-file-ownership.md``
section B, row ``beta``.  This package records the evidence an expansion needs before it
may be promoted (a real problem, offline preserved, a tested rollback) and refuses the
universal "best of all distros" claim LINUX_SPEC bans.

Reuses :class:`~li.passports.hardware.PassportState` for the prototype outcome so there
is one "was it checked" vocabulary across the estate; imports
:mod:`li.hz.values` for timestamps and stable ids only.
"""
from li.observatory.ledger import (
    BANNED_CLAIM_PHRASES,
    CATEGORIES,
    DECISIONS,
    GATES,
    MAINTENANCE_SIGNALS,
    PROMOTABLE_DECISIONS,
    REQUIRED_FIELDS,
    SEVERITIES,
    SOURCE_KINDS,
    BenefitPain,
    DependencyFacts,
    DependencyItem,
    ExpansionAssessment,
    ExpansionRecord,
    LicenseFacts,
    MaintenanceSignal,
    OfficialSource,
    OfflineVerdict,
    Prototype,
    Refusal,
    RollbackPlan,
    assess_expansion,
    mark_decision,
    promotion_claim,
)

__all__ = [
    "BANNED_CLAIM_PHRASES",
    "CATEGORIES",
    "DECISIONS",
    "GATES",
    "MAINTENANCE_SIGNALS",
    "PROMOTABLE_DECISIONS",
    "REQUIRED_FIELDS",
    "SEVERITIES",
    "SOURCE_KINDS",
    "BenefitPain",
    "DependencyFacts",
    "DependencyItem",
    "ExpansionAssessment",
    "ExpansionRecord",
    "LicenseFacts",
    "MaintenanceSignal",
    "OfficialSource",
    "OfflineVerdict",
    "Prototype",
    "Refusal",
    "RollbackPlan",
    "assess_expansion",
    "mark_decision",
    "promotion_claim",
]
