"""HZ-070 — system preview and recovery: predict, transact, fall back.

Three modules, one per clause of the requirement, each pointing at the vocabulary the lane
already froze rather than growing a second one:

``digital_twin.py``  clause 1 -- ARCHITECTURE §5.1's *optional* digital-twin preview.  Computes
                     a plan's predicted filesystem, package, service and configuration changes
                     before execution.  Labelled ``predicted``, un-shapeable into a receipt,
                     unable to mutate or to widen authority, and its absence is reported as
                     ``NOT_PREDICTED`` rather than as "no changes".
``transaction.py``   clause 2 -- stage -> apply -> verify -> commit with fallback to the prior
                     known-good state on any non-PASS step, built on ``li/image/chain.py``
                     (HZ-051 lineage, the known-good pointer, ``protect_newer_user_data``) and
                     ``li/baseline/rollback.py`` (HZ-002 preimage retention, the monotonic
                     journal, the newer-writer refusal).
``recovery.py``      clause 3 -- the installer-through-recovery boundary: reachable when the
                     primary will not start, enumerating available known-good entries, restoring
                     configuration and never over newer journal or user data, plus the HZ-070
                     gate that keeps ``NOT_CHECKED`` from rendering as ``PASS``.

Dependency direction matches ``li/hz/__init__.py``: this package points at ``li/hz/*`` and at
the inherited modules it reuses (``li/image/chain.py``, ``li/image/signing.py``,
``li/baseline/rollback.py``, ``li/capabilities/file_checkpoint_vault.py``,
``li/windows_lane/recovery.py``, ``li/intent/shell.py``), and nothing outside the lane imports
back into it.

One deliberate asymmetry, because it *is* the requirement: ``transaction.py`` and
``recovery.py`` import :class:`li.hz.receipt.VerificationOutcome` -- they observe effects and
must report a non-PASS honestly.  ``digital_twin.py`` never imports it, and a preview object
cannot grow a method that would produce one.  That is how "a preview is evidence about a plan,
not proof of the later effect" survives contact with a caller who would rather it were proof.

Hard limits this package observes: standard library only; Python 3.10 and 3.12; no network, no
model, no GPU, no installer, no VM, no reboot; no write outside a caller-supplied disposable
sandbox, and never into ``state/``, ``workspaces/``, ``logs/`` or ``results/``.
"""
from __future__ import annotations

from li.preview.digital_twin import (
    CHANGED_FACETS,
    DETERMINISTIC_TWIN,
    MODEL_NOT_BOUND,
    NOT_PREDICTED,
    PREDICTED,
    PREVIEW_BOUNDARY,
    PREVIEW_SCHEMA,
    ChangeFacet,
    ChangeKind,
    ChangeOperation,
    DeterministicPreviewModel,
    PredictedChange,
    Preview,
    PreviewContractViolation,
    PreviewModel,
    ReadOnlyTwin,
    RejectedPrediction,
    TwinObservation,
    authority_verdicts,
    clamp_reversibility,
    preview_absence,
    preview_plan,
    validate_predictions,
)
from li.preview.recovery import (
    GATE_VERDICTS,
    PRIMARY_STARTS_CODE,
    UNCLOSED_REQUIREMENTS,
    GateRow,
    Hz070Gate,
    KnownGoodEntry,
    RecoveryBoundary,
    RecoveryPlan,
    RecoveryRefused,
    RecoveryReport,
    RecoveryRow,
    boot_record_path,
    hz070_gate,
    known_good_entries,
)
from li.preview.transaction import (
    TRANSACTION_STEPS,
    TRANSACTION_VERDICTS,
    InterruptedApply,
    Preimage,
    StageRecord,
    StagedUpdate,
    StepReport,
    TransactionRefused,
    TransactionResult,
    TransactionalUpdater,
    UpdateSpec,
    destination_digest,
    known_good_state,
    load_stage_record,
    stage_record_path,
)

__all__ = [
    # clause 1 -- the digital-twin preview
    "CHANGED_FACETS",
    "DETERMINISTIC_TWIN",
    "MODEL_NOT_BOUND",
    "NOT_PREDICTED",
    "PREDICTED",
    "PREVIEW_BOUNDARY",
    "PREVIEW_SCHEMA",
    "ChangeFacet",
    "ChangeKind",
    "ChangeOperation",
    "DeterministicPreviewModel",
    "PredictedChange",
    "Preview",
    "PreviewContractViolation",
    "PreviewModel",
    "ReadOnlyTwin",
    "RejectedPrediction",
    "TwinObservation",
    "authority_verdicts",
    "clamp_reversibility",
    "preview_absence",
    "preview_plan",
    "validate_predictions",
    # clause 2 -- the transactional update runner
    "TRANSACTION_STEPS",
    "TRANSACTION_VERDICTS",
    "InterruptedApply",
    "Preimage",
    "StageRecord",
    "StagedUpdate",
    "StepReport",
    "TransactionRefused",
    "TransactionResult",
    "TransactionalUpdater",
    "UpdateSpec",
    "destination_digest",
    "known_good_state",
    "load_stage_record",
    "stage_record_path",
    # clause 3 -- the recovery boundary and the gate
    "GATE_VERDICTS",
    "PRIMARY_STARTS_CODE",
    "UNCLOSED_REQUIREMENTS",
    "GateRow",
    "Hz070Gate",
    "KnownGoodEntry",
    "RecoveryBoundary",
    "RecoveryPlan",
    "RecoveryRefused",
    "RecoveryReport",
    "RecoveryRow",
    "boot_record_path",
    "hz070_gate",
    "known_good_entries",
]
