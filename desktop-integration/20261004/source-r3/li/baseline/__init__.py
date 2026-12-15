"""HZ-001/002/003 machine-readable baseline lane (Herizon OS, Qwen lane).

Ownership: ``docs/verification/2026-09-24-hz004-source-map-and-file-ownership.md``
section B, row ``baseline``.  This package is the evidence-producing side of that row;
the prose record is written by the lane document owner.

Dependency direction follows ``li/hz/__init__.py``: this package imports the frozen HZ
contracts and the inherited catalog, and nothing imports it back.

Every identity here is recomputed from live observation at call time.  Nothing in this
package writes to ``state/``, to the installed package, to the live Line tree, or to any
file outside ``li/baseline/`` and ``tests/hz/test_baseline.py``.
"""
from li.baseline.lanes import (
    LaneRecord,
    QualificationContribution,
    RouteObservation,
    RouteRequirement,
    admit_lane,
    assert_no_fabricated_admission,
    assert_non_generating_argv,
    curated_local_routes,
    dispatch,
    live_observation,
    parse_agy_models_output,
    resolve_route,
    required_contribution_for,
    route_records,
    route_tier,
)
from li.baseline.reconcile import (
    ESTATE_FINDINGS,
    BaselineRecord,
    EstateFinding,
    GitFacts,
    InheritedClaim,
    PackageIdentity,
    SideEffectObservation,
    Verdict,
    build_baseline,
    build_inherited_claims,
    map_inherited_ledger,
    validate_inherited,
)
from li.baseline.rollback import (
    Check,
    GateOutcome,
    RollbackLedger,
    RollbackManifest,
    apply_component,
    build_rollback_manifest,
    precondition_rows_at_least_one,
    restore_component,
    retain_payload,
    run_rollback_gate,
)
from li.baseline.scope import (
    LANE_FILES,
    LIVE_LINE_ROOT,
    ScopeDenied,
    ScopeManifest,
    build_scope_manifest,
    check_change,
    require_change,
    verify_baseline,
)

__all__ = [
    "ESTATE_FINDINGS",
    "LANE_FILES",
    "LIVE_LINE_ROOT",
    "BaselineRecord",
    "Check",
    "EstateFinding",
    "GitFacts",
    "GateOutcome",
    "InheritedClaim",
    "LaneRecord",
    "PackageIdentity",
    "QualificationContribution",
    "RollbackLedger",
    "RollbackManifest",
    "RouteObservation",
    "RouteRequirement",
    "ScopeDenied",
    "ScopeManifest",
    "SideEffectObservation",
    "Verdict",
    "admit_lane",
    "apply_component",
    "assert_no_fabricated_admission",
    "assert_non_generating_argv",
    "build_baseline",
    "build_inherited_claims",
    "build_rollback_manifest",
    "build_scope_manifest",
    "check_change",
    "curated_local_routes",
    "dispatch",
    "live_observation",
    "map_inherited_ledger",
    "precondition_rows_at_least_one",
    "require_change",
    "resolve_route",
    "restore_component",
    "retain_payload",
    "route_records",
    "route_tier",
    "run_rollback_gate",
    "validate_inherited",
    "verify_baseline",
]
