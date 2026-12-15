"""Measured resource control for Herizon (HZ-065, ARCHITECTURE §7 / §13 #9-#10).

One dependency direction inside the package::

    admission.py  <-  lease.py  <-  pyre.py
          ^                            ^
          └── checkpoint.py ───────────┘

``admission.py`` holds the §5.2/§5.5 decision vocabulary (it performs no I/O);
``lease.py`` is the estate GPU claim ledger; ``checkpoint.py`` is the
checkpoint/resume envelope; ``pyre.py`` is the adapter that injects a measurement
backend and emits one ``li.hz.receipt.ActionReceipt`` per admission.

Nothing in this package launches or loads a model, and nothing here may be
pointed at an inherited lane path (``state``, ``workspaces``, ``logs``,
``results``) -- see :func:`li.resources.admission.require_disposable_root`.
"""
from li.resources.admission import (
    ADMISSION_RULES,
    CPU_MIN_CORES,
    CPU_MIN_THREADS,
    FAILURE_CLASS_AUTHORITY,
    FAILURE_CLASS_CAPACITY,
    FAILURE_CLASSES,
    FAILURE_CLASS_BY_STATE,
    MAX_GPU_TEMPERATURE_C,
    MAX_SIGNAL_AGE_SECONDS,
    PROTECTED_LANE_SEGMENTS,
    PYRE_REASON_CODES,
    TERMINAL_REASON_RESOURCE_CONTENTION,
    Admission,
    AdmissionRequest,
    HostMeasurement,
    MeasurementRequiredError,
    ModelResidency,
    Placement,
    RequesterAuthority,
    evaluate_admission,
    require_disposable_root,
)
from li.resources.checkpoint import (
    ALLOWED_NEXT_EVENTS,
    CHECKPOINT_SCHEMA,
    EVENT_KINDS,
    LEGAL_TASK_HISTORIES,
    RESUME_PERMISSION,
    TASK_STATES,
    TERMINAL_EVENTS,
    CheckpointConflictError,
    CheckpointJournal,
    CheckpointRecord,
    UnitOutcome,
    journal_digest,
)
from li.resources.lease import (
    DEFAULT_LEASE_SECONDS,
    GPU_ESTATE_RULE,
    LeaseOutcome,
    LeaseRecord,
    LeaseRefusalError,
    GpuLeaseLedger,
    file_digest,
)
from li.resources.pyre import (
    ADAPTER_CAPABILITY,
    NVIDIA_SMI_ARGS,
    NVIDIA_SMI_QUERY,
    AbsentMeasurementSource,
    AdmissionResult,
    InjectedMeasurement,
    MeasurementSource,
    PassNotRenderableError,
    PyreSchedulingAdapter,
    ScheduledTask,
    may_render_pass,
    nvidia_smi_measurement,
    pyre_import_status,
    render_pass,
    render_status,
)

__all__ = [
    "ADAPTER_CAPABILITY",
    "ADMISSION_RULES",
    "ALLOWED_NEXT_EVENTS",
    "CHECKPOINT_SCHEMA",
    "CPU_MIN_CORES",
    "CPU_MIN_THREADS",
    "DEFAULT_LEASE_SECONDS",
    "EVENT_KINDS",
    "FAILURE_CLASSES",
    "FAILURE_CLASS_AUTHORITY",
    "FAILURE_CLASS_BY_STATE",
    "FAILURE_CLASS_CAPACITY",
    "GPU_ESTATE_RULE",
    "LEGAL_TASK_HISTORIES",
    "MAX_GPU_TEMPERATURE_C",
    "MAX_SIGNAL_AGE_SECONDS",
    "NVIDIA_SMI_ARGS",
    "NVIDIA_SMI_QUERY",
    "PROTECTED_LANE_SEGMENTS",
    "PYRE_REASON_CODES",
    "RESUME_PERMISSION",
    "TASK_STATES",
    "TERMINAL_EVENTS",
    "TERMINAL_REASON_RESOURCE_CONTENTION",
    "AbsentMeasurementSource",
    "Admission",
    "AdmissionRequest",
    "AdmissionResult",
    "CheckpointConflictError",
    "CheckpointJournal",
    "CheckpointRecord",
    "GpuLeaseLedger",
    "HostMeasurement",
    "InjectedMeasurement",
    "LeaseOutcome",
    "LeaseRecord",
    "LeaseRefusalError",
    "MeasurementRequiredError",
    "MeasurementSource",
    "ModelResidency",
    "PassNotRenderableError",
    "Placement",
    "PyreSchedulingAdapter",
    "RequesterAuthority",
    "ScheduledTask",
    "UnitOutcome",
    "evaluate_admission",
    "file_digest",
    "journal_digest",
    "require_disposable_root",
    "may_render_pass",
    "nvidia_smi_measurement",
    "pyre_import_status",
    "render_pass",
    "render_status",
]
