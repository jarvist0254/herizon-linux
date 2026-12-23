"""Herizon OS release gates — HZ-071, HZ-072, HZ-073 (Qwen lane, P10 / G10).

One package, three release questions, in the dependency order the answers need:

    lineage.py  ->  claims.py        (a claim may only stand on a declared lineage)
    lineage.py  ->  privacy.py       (an authorization cites the decision record)
    budget.py                        (what the declared hardware has to hold at once)

``li/hz/*`` is the shared vocabulary this package draws on and never re-declares;
``li/resources/*`` owns runtime admission against a *live* host and this package owns the
*declared release* figures, so :mod:`li.release.budget` mirrors that measured-or-
``NOT_CHECKED`` rule instead of forking it.

The rule every module here enforces is the estate rule: an unproven check is
``NOT_CHECKED``, not a pass.  Nothing in this package reaches ``AVAILABLE`` about privacy
(or ``authorized`` about a novelty claim) by finding no evidence — finding no evidence is
exactly what ``NOT_CHECKED`` means.

Nothing here performs I/O at import time except :mod:`li.release.lineage` resolving the
digests of the documents it cites, and no network, model, GPU or device is touched by any
module in the package.

stdlib only; Python 3.10 and 3.12.
"""
from li.release.budget import (
    CPU_FLOOR_CORES,
    CPU_FLOOR_SOURCE,
    CPU_FLOOR_THREADS,
    CPU_MIN,
    GPU_QUALIFIED,
    REQUIRED_COMPONENTS,
    ComponentBudget,
    Figure,
    ProfileBasis,
    ResourceProfile,
    TogetherTotal,
    profile_floor_refusals,
    together_total,
)
from li.release.claims import (
    CONTEXT_INTERNAL_DOC,
    CONTEXT_PRODUCT_CLAIM,
    CONTEXT_QUOTED,
    DEFAULT_SCAN_ROOTS,
    NOVELTY_AUTHORIZED,
    RULES,
    Finding,
    Rule,
)
from li.release.claims import check as check_claims_text
from li.release.claims import is_clean, scan_file, scan_tree, violations
from li.release.lineage import (
    DECLARED_LINEAGE,
    LINEAGE_SCHEMA,
    MODEL_CATALOG_SOURCE,
    PRODUCT_NAME,
    DeclaredLineage,
    LineageError,
    PlatformStatus,
    ProductPlatform,
    declared_lineage,
    resolve_model_catalog,
)
from li.release.privacy import (
    DEFAULT_TARGETS,
    EGRESS_ALLOWLIST,
    Classification,
    Destination,
    Diagnostic,
    EgressAuthorization,
    Export,
    PayloadClass,
    PrivacyReport,
    Surface,
    SurfaceKind,
    UnauthorizedDestinationError,
)
from li.release.privacy import check_claims as check_privacy_claims
from li.release.privacy import (
    check_egress,
    enumerate_destinations,
    refusal_then_egress_findings,
    refusal_then_egress_verdict,
    release_pass,
    surface_report,
)

__all__ = [
    # lineage (HZ-072)
    "DECLARED_LINEAGE",
    "LINEAGE_SCHEMA",
    "MODEL_CATALOG_SOURCE",
    "PRODUCT_NAME",
    "DeclaredLineage",
    "LineageError",
    "PlatformStatus",
    "ProductPlatform",
    "declared_lineage",
    "resolve_model_catalog",
    # claims (HZ-072)
    "CONTEXT_INTERNAL_DOC",
    "CONTEXT_PRODUCT_CLAIM",
    "CONTEXT_QUOTED",
    "DEFAULT_SCAN_ROOTS",
    "NOVELTY_AUTHORIZED",
    "RULES",
    "Finding",
    "Rule",
    "check_claims_text",
    "is_clean",
    "scan_file",
    "scan_tree",
    "violations",
    # privacy (HZ-071)
    "DEFAULT_TARGETS",
    "EGRESS_ALLOWLIST",
    "Classification",
    "Diagnostic",
    "EgressAuthorization",
    "Destination",
    "Export",
    "PayloadClass",
    "PrivacyReport",
    "Surface",
    "SurfaceKind",
    "UnauthorizedDestinationError",
    "check_egress",
    "check_privacy_claims",
    "enumerate_destinations",
    "refusal_then_egress_findings",
    "refusal_then_egress_verdict",
    "release_pass",
    "surface_report",
    # budget (HZ-073)
    "CPU_FLOOR_CORES",
    "CPU_FLOOR_SOURCE",
    "CPU_FLOOR_THREADS",
    "CPU_MIN",
    "ComponentBudget",
    "Figure",
    "GPU_QUALIFIED",
    "ProfileBasis",
    "REQUIRED_COMPONENTS",
    "ResourceProfile",
    "TogetherTotal",
    "profile_floor_refusals",
    "together_total",
]
