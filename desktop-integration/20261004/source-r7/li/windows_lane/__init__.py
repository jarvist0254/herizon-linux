"""Herizon Windows lane (HZ-039..HZ-043) -- acceptance harnesses, not acceptance claims.

Five modules, one per requirement, each built so the honest verdict is reachable without
an operator authorising something they have not yet authorised:

``packaged.py``   HZ-039  installed-vs-dev-tree parity over declared surfaces.  Without
                         installed-run evidence every row is ``NOT_CHECKED`` with one
                         exact reason, and :class:`ParityReport` refuses to construct a
                         ``PASS`` that has no evidence behind it.
``contention.py`` HZ-040  the desktop/IDE/tournament/voice contention grid as data,
                         computed from an injected admission source.  Every cell is
                         ``PASS|PARTIAL|FAIL|NOT_CHECKED``; a blank cell is a
                         construction error.  The §5.2 CPU-min floor and the
                         "GPU absent is a normal profile" rule are enforced at
                         construction.
``offline.py``    HZ-041  cold start with the network hard-disabled at the socket layer,
                         cached sources served, every unavailable lane explicit through
                         ``li/hz/availability`` with its own code, and provider
                         invocations *and* released payload bytes counted at each
                         downstream stage so "no cloud fallback" is falsifiable.
``recovery.py``   HZ-042  interrupted update -> known-good boot, modelled on the real
                         ``state/`` layout read-only, reusing ``li/baseline/rollback.py``
                         so a journal advanced by a newer writer refuses rather than
                         reverting user data.  Preservation is proven by digest.
``factory.py``    HZ-043  the Factory boundary: an :mod:`ast` map of the existing bridge
                         with real ``file:line`` entry points, a wrapper that only
                         delegates, and a source scan proving this lane grows no
                         parallel queue.

Dependency direction, matching ``li/hz/__init__.py``: everything here points at
``li/hz/*`` and at inherited modules it reuses (``li/capabilities/broker.py``,
``li/resources/admission.py``, ``li/baseline/rollback.py``, ``li/factory_adapter.py``) and
nothing outside the lane imports back.

Hard rules this package observes: standard library only; no GPU, device, daemon or model
is ever touched; the installed application and any operator-owned process are never
launched, restarted or attached to; the live ``state/``, ``workspaces/``, ``logs/`` and
``results/`` trees are never written.

stdlib only; Python 3.10 and 3.12.
"""
from __future__ import annotations

from li.windows_lane.contention import (
    CELL_VERDICTS,
    CONTENTION_COLUMNS,
    CONTENTION_ROWS,
    GPU_ABSENT_IS_NORMAL_PROFILE,
    Cell,
    ContentionMatrix,
    ContentionMatrixError,
    ContentionProbes,
    ContentionWorkload,
    DegradationReading,
    FloorAudit,
    FloorViolation,
    HostProfile,
    ReceiptEvidence,
    admission_cell_verdict_for_state,
    audit_section_5_2_floor,
    below_cpu_min_floor,
    build_contention_matrix,
    declared_profiles,
    gpu_requests_for,
    hz040_gate,
    profile_by_name,
)
from li.windows_lane.factory import (
    BRIDGE_RELPATH,
    EXPECTED_ENTRY_POINTS,
    BridgeMap,
    BridgeSymbol,
    BridgeUnreachable,
    FactoryBoundaryViolation,
    QueueFreeProof,
    WindowsFactoryBridge,
    assert_bridge_surface_reused,
    assert_no_parallel_queue,
    delegation_evidence,
    hz043_gate,
    inspect_factory_bridge,
)
from li.windows_lane.offline import (
    BundlerSpy,
    CachedSource,
    CacheStore,
    ColdStartReport,
    ColdStartRequest,
    LaneOutcome,
    LaneSpec,
    NetworkHardDisabled,
    OfflineColdStart,
    OfflineContractViolation,
    ProviderSpy,
    SocketGuard,
    assert_no_cloud_fallback,
    assert_zero_provider_contact,
    hz041_gate,
    network_hard_disabled,
    prove_guard_live,
    run_offline_cold_start,
)
from li.windows_lane.packaged import (
    DEFAULT_SURFACES,
    INSTALLED_SHA256,
    INSTALLED_SIZE_BYTES,
    NO_INSTALLED_EVIDENCE_REASON,
    InstalledEvidence,
    InstalledEvidenceRefusal,
    PackageIdentity,
    PackageIdentityCheck,
    ParityContractError,
    ParityReport,
    ParityRow,
    Surface,
    build_parity_report,
    check_package_identity,
    collect_dev_tree_surfaces,
    collect_installed_evidence,
    declared_installed_identity,
    hz039_gate,
)
from li.windows_lane.recovery import (
    NEWER_JOURNAL_CODE,
    REAL_STATE_LAYOUT,
    BootDecision,
    ComponentRecoveryRow,
    RecoveryOutcome,
    RecoveryRefused,
    StateEntrySpec,
    StateInventory,
    UpdateAttempt,
    assert_disposable_root,
    begin_update,
    build_disposable_sandbox,
    decide_boot,
    hz042_gate,
    inventory_state,
    known_good_boot,
    newer_journal_components,
    recover_to_known_good,
)

__all__ = [
    # HZ-039
    "DEFAULT_SURFACES",
    "INSTALLED_SHA256",
    "INSTALLED_SIZE_BYTES",
    "InstalledEvidence",
    "InstalledEvidenceRefusal",
    "NO_INSTALLED_EVIDENCE_REASON",
    "PackageIdentity",
    "PackageIdentityCheck",
    "ParityContractError",
    "ParityReport",
    "ParityRow",
    "Surface",
    "build_parity_report",
    "check_package_identity",
    "collect_dev_tree_surfaces",
    "collect_installed_evidence",
    "declared_installed_identity",
    "hz039_gate",
    # HZ-040
    "CELL_VERDICTS",
    "CONTENTION_COLUMNS",
    "CONTENTION_ROWS",
    "Cell",
    "ContentionMatrix",
    "ContentionMatrixError",
    "ContentionProbes",
    "ContentionWorkload",
    "DegradationReading",
    "FloorAudit",
    "FloorViolation",
    "GPU_ABSENT_IS_NORMAL_PROFILE",
    "HostProfile",
    "ReceiptEvidence",
    "admission_cell_verdict_for_state",
    "audit_section_5_2_floor",
    "below_cpu_min_floor",
    "build_contention_matrix",
    "declared_profiles",
    "gpu_requests_for",
    "hz040_gate",
    "profile_by_name",
    # HZ-041
    "BundlerSpy",
    "CachedSource",
    "CacheStore",
    "ColdStartReport",
    "ColdStartRequest",
    "LaneOutcome",
    "LaneSpec",
    "NetworkHardDisabled",
    "OfflineColdStart",
    "OfflineContractViolation",
    "ProviderSpy",
    "SocketGuard",
    "assert_no_cloud_fallback",
    "assert_zero_provider_contact",
    "hz041_gate",
    "network_hard_disabled",
    "prove_guard_live",
    "run_offline_cold_start",
    # HZ-042
    "BootDecision",
    "ComponentRecoveryRow",
    "NEWER_JOURNAL_CODE",
    "REAL_STATE_LAYOUT",
    "RecoveryOutcome",
    "RecoveryRefused",
    "StateEntrySpec",
    "StateInventory",
    "UpdateAttempt",
    "assert_disposable_root",
    "begin_update",
    "build_disposable_sandbox",
    "decide_boot",
    "hz042_gate",
    "inventory_state",
    "known_good_boot",
    "newer_journal_components",
    "recover_to_known_good",
    # HZ-043
    "BRIDGE_RELPATH",
    "BridgeMap",
    "BridgeSymbol",
    "BridgeUnreachable",
    "EXPECTED_ENTRY_POINTS",
    "FactoryBoundaryViolation",
    "QueueFreeProof",
    "WindowsFactoryBridge",
    "assert_bridge_surface_reused",
    "assert_no_parallel_queue",
    "delegation_evidence",
    "hz043_gate",
    "inspect_factory_bridge",
]
