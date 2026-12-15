"""The PyRe adapter — measured admission, estate lease, receipt (HZ-065).

What was found in ``E:\\JE_Horizon\\pyre\\pyre-release-source`` (PyRe 1.1.8, read
only) and how this adapter relates to it:

============================================================  ==========================  ==========================================
PyRe release-source symbol                                       What it is                       How HZ-065 uses it
============================================================  ==========================  ==========================================
``pyre.controller_resources.decide_admission``                   floors + reservations ->         reason vocabulary mirrored in
                                                                  ``AdmissionDecision(allowed,     ``ADMISSION_RULES`` /
                                                                  reason) with ``RAM_FLOOR``,      ``PYRE_REASON_CODES``
                                                                  ``COMMIT_FLOOR``, ``DISK_FLOOR``,
                                                                  ``VRAM_FLOOR``, ``CPU_CAPACITY``,
                                                                  ``GPU_DEVICE_BUSY``,
                                                                  ``GPU_TELEMETRY_MISSING``,
                                                                  ``GPU_TEMPERATURE``,
                                                                  ``RESOURCE_SIGNALS_STALE``
``pyre.controller_resources.collect_resource_snapshot``          ``nvidia-smi --query-gpu=uuid,``  the shape of
                                                                  memory.free,temperature.gpu``    ``nvidia_smi_measurement``
``pyre.host_admission.capture_host_admission``                   injected probe callables,          the adapter-injection discipline
                                                                  ``None`` means unknown and         used here
                                                                  under-recommends
``pyre.checkpoint.TaskCheckpointStore``                          append-only, fsynced,              ``li/resources/checkpoint.py``
                                                                  identity-bound events            adds a per-task monotonic sequence
``pyre.controller_ledger.ControllerLedger``                      hash-chained ``sequence`` per      mirrored by ``CheckpointJournal.
                                                                  run, ``UNIQUE(run_id,sequence)``  verify()``
``pyre.controller`` / ``pyre.cancellation``                      LEASED states; a lease is          ``li/resources/lease.py`` epoch +
                                                                  released only after the owned     expiry semantics
                                                                  process is proven ended
``pyre.io_policy.PlacementPolicy``, ``pyre.topology``             placement / topology               not reimplemented; placement names
                                                                  decisions                          only
============================================================  ==========================  ==========================================

**Importability, measured on this machine (2026-09-24):** the ``pyre`` distribution
is *not installed* in the Herizon lane interpreter (``python -V`` 3.10.11 -> ``ModuleNotFoundError:
No module named 'pyre'``).  Its source tree *does* import when
``E:\\JE_Horizon\\pyre\\pyre-release-source\\src`` is put on ``sys.path`` (verified: ``pyre.__version__``
= ``1.1.8``), so the API above is real, not invented.  This module therefore adapts the
documented/inspected contract and keeps the import *optional*: :func:`pyre_import_status`
reports what the current interpreter can actually see, and nothing here imports ``pyre``
at module scope (PyRe needs ``psutil``, which is not a declared dependency of this repo).
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Callable

from li.hz.availability import AvailabilityState
from li.hz.receipt import ActionReceipt, VerificationOutcome
from li.hz.values import canonical_digest
from li.resources.admission import (
    FAILURE_CLASS_AUTHORITY,
    FAILURE_CLASS_CAPACITY,
    MAX_SIGNAL_AGE_SECONDS,
    TERMINAL_REASON_RESOURCE_CONTENTION,
    Admission,
    AdmissionRequest,
    HostMeasurement,
    MeasurementRequiredError,
    Placement,
    RequesterAuthority,
    evaluate_admission,
)
from li.resources.checkpoint import CheckpointJournal, UnitOutcome
from li.resources.lease import GpuLeaseLedger

ADAPTER_CAPABILITY = "resources.admission"
ADAPTER_VERSION = "1"

#: The only admission state a PASS label may ever be rendered from.
PASS_ELIGIBLE_STATES: frozenset[str] = frozenset({AvailabilityState.AVAILABLE.value})

#: Verbatim query used by ``pyre.controller_resources``.
NVIDIA_SMI_QUERY = "uuid,memory.free,temperature.gpu"
NVIDIA_SMI_ARGS = (
    "nvidia-smi",
    f"--query-gpu={NVIDIA_SMI_QUERY}",
    "--format=csv,noheader,nounits",
)
NVIDIA_SMI_TIMEOUT_SECONDS = 3.0


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pyre_import_status() -> dict[str, object]:
    """What this interpreter can actually see of PyRe.  Never imports it."""
    try:
        spec = importlib.util.find_spec("pyre")
    except (ImportError, ValueError):
        spec = None
    return {
        "installed_distribution": spec is not None,
        "origin": None if spec is None else str(getattr(spec, "origin", "")),
        "contract_adapted_from": r"E:\JE_Horizon\pyre\pyre-release-source\src\pyre",
        "contract_version": "1.1.8",
        "note": (
            "the adapter speaks PyRe's documented admission/lease/checkpoint "
            "contract; it does not call into the package from this lane"
        ),
    }


# --------------------------------------------------------------------------
# Measurement backends (injected, same discipline as li/voice)
# --------------------------------------------------------------------------
class MeasurementSource:
    """A backend that *measures*; it never asserts a value it did not observe."""

    instrument = "uninstrumented"

    def measure(self, request: AdmissionRequest) -> HostMeasurement:  # pragma: no cover
        raise NotImplementedError

    def describe(self) -> dict[str, object]:
        return {"instrument": self.instrument, "adapter_version": ADAPTER_VERSION}


class AbsentMeasurementSource(MeasurementSource):
    """The honest 'we did not look' source: it yields NOT_CHECKED, never allow."""

    def __init__(self, *, instrument: str = "uninstrumented") -> None:
        self.instrument = instrument

    def measure(self, request: AdmissionRequest) -> HostMeasurement:
        return HostMeasurement.absent(instrument=self.instrument)


class InjectedMeasurement(MeasurementSource):
    """A pre-measured record supplied by the caller (the test fixture shape).

    The record must already be a :class:`HostMeasurement`; this class exists so a
    fixture cannot pass a bare dict, a model-written number, or ``None``.
    """

    def __init__(self, measurement: HostMeasurement) -> None:
        if not isinstance(measurement, HostMeasurement):
            raise TypeError("an injected measurement must be a HostMeasurement")
        self.measurement = measurement
        self.instrument = measurement.instrument

    def measure(self, request: AdmissionRequest) -> HostMeasurement:
        return self.measurement


def nvidia_smi_measurement(
    *,
    allow_physical_probe: bool,
    clock: Callable[[], str] = utc_now,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
    core_probe: Callable[[], int | None] | None = None,
    timeout: float = NVIDIA_SMI_TIMEOUT_SECONDS,
) -> HostMeasurement:
    """Read real GPU numbers, only when a caller explicitly opts in.

    Refuses to run at all unless ``allow_physical_probe`` is True *and* the binary
    resolves; both refusals return an unmeasured record, so the decision becomes
    NOT_CHECKED.  A probe that runs but yields nothing parseable is likewise
    unmeasured -- it never fabricates a number, and an unmeasured CPU-core count
    keeps the §5.2 floor from being cleared on a guess.
    """
    stamp = clock()
    if allow_physical_probe is not True:
        return HostMeasurement.absent(instrument="nvidia-smi:not-authorized", observed_at=stamp)
    binary = which("nvidia-smi")
    if not binary:
        return HostMeasurement.absent(instrument="nvidia-smi:absent", observed_at=stamp)
    logical = os.cpu_count()
    cores = core_probe() if core_probe is not None else None
    try:
        completed = runner(list(NVIDIA_SMI_ARGS), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return HostMeasurement.absent(instrument="nvidia-smi:error", observed_at=stamp)
    if getattr(completed, "returncode", 1) != 0:
        return HostMeasurement.absent(instrument="nvidia-smi:nonzero-exit", observed_at=stamp)
    stdout = getattr(completed, "stdout", "") or ""
    if len(stdout) > 65536:
        return HostMeasurement.absent(instrument="nvidia-smi:too-large", observed_at=stamp)
    devices: list[str] = []
    free_values: list[int] = []
    temperatures: list[float] = []
    for row in stdout.splitlines():
        parts = [part.strip() for part in row.split(",")]
        if len(parts) != 3:
            continue
        uuid, memory, temperature = parts
        try:
            free_mib = int(memory)
            temp_c = float(temperature)
        except ValueError:
            continue
        if not uuid or free_mib < 0 or temp_c < 0:
            continue
        devices.append(uuid)
        free_values.append(free_mib * 1024 * 1024)
        temperatures.append(temp_c)
    if not devices:
        return HostMeasurement.absent(instrument="nvidia-smi:unparsable", observed_at=stamp)
    return HostMeasurement(
        measured=True,
        instrument="nvidia-smi",
        observed_at=stamp,
        cpu_cores=cores,
        cpu_threads=logical,
        free_vram_bytes=min(free_values),
        gpu_temperature_c=max(temperatures),
        devices=tuple(devices),
    )


# --------------------------------------------------------------------------
# The adapter
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class AdmissionResult:
    """One admission attempt: the decision plus the receipt that records it."""

    admission: Admission
    receipt: ActionReceipt

    @property
    def allowed(self) -> bool:
        return self.admission.allowed

    @property
    def status(self) -> str:
        return render_status(self.admission, self.receipt)


class PyreSchedulingAdapter:
    """Heads and teams are admitted through measurement, never through a default.

    ``measurement_source`` is injected (``li/voice`` discipline): pass ``None`` and
    :meth:`admit` raises :class:`MeasurementRequiredError` rather than allowing the
    workload.  ``lease_ledger`` is optional; when present a GPU placement must also
    win the estate claim, and losing it is a capacity refusal carrying
    ``TERMINAL_REASON=RESOURCE_CONTENTION``.
    """

    def __init__(
        self,
        measurement_source: MeasurementSource | None,
        *,
        lease_ledger: GpuLeaseLedger | None = None,
        clock: Callable[[], str] = utc_now,
        max_age_seconds: float = MAX_SIGNAL_AGE_SECONDS,
        foreground_reserved_bytes: int = 0,
        claim_epoch: int = 1,
        claimant: str | None = None,
    ) -> None:
        self.measurement_source = measurement_source
        self.lease_ledger = lease_ledger
        self._clock = clock
        self.max_age_seconds = max_age_seconds
        self.foreground_reserved_bytes = foreground_reserved_bytes
        self.claim_epoch = claim_epoch
        self.claimant = claimant
        if isinstance(max_age_seconds, bool) or not isinstance(max_age_seconds, (int, float)):
            raise ValueError("max_age_seconds must be a number")
        if isinstance(foreground_reserved_bytes, bool) or not isinstance(
            foreground_reserved_bytes, int
        ):
            raise ValueError("foreground_reserved_bytes must be int")

    @staticmethod
    def uninstrumented(**kw) -> "PyreSchedulingAdapter":
        """An adapter that can only ever answer NOT_CHECKED."""
        return PyreSchedulingAdapter(AbsentMeasurementSource(), **kw)

    # ---- admission --------------------------------------------------------
    def measure(self, request: AdmissionRequest) -> HostMeasurement:
        if self.measurement_source is None:
            raise MeasurementRequiredError(
                "HZ_RESOURCE_MEASUREMENT_SOURCE_ABSENT: no measurement backend was "
                "injected, so nothing may be admitted or launched"
            )
        measurement = self.measurement_source.measure(request)
        if not isinstance(measurement, HostMeasurement):
            raise TypeError("a measurement backend must return a HostMeasurement")
        return measurement

    def admit(
        self,
        request: AdmissionRequest,
        *,
        requester: RequesterAuthority | None = None,
        claim_lease: bool = True,
        now: str | None = None,
    ) -> Admission:
        """Measured decision, then -- only for a GPU placement -- the estate claim."""
        if not isinstance(request, AdmissionRequest):
            raise TypeError("request must be an AdmissionRequest")
        stamp = now if now is not None else self._clock()
        measurement = self.measure(request)
        decision = evaluate_admission(
            request,
            measurement,
            requester=requester,
            now=stamp,
            max_age_seconds=self.max_age_seconds,
            foreground_reserved_bytes=self.foreground_reserved_bytes,
        )
        if not decision.allowed or decision.placement is not Placement.GPU:
            return decision
        if self.lease_ledger is None or not claim_lease:
            return decision
        device = decision.device or "unknown-device"
        outcome = self.lease_ledger.claim(
            device, self.claimant or request.task_id, self.claim_epoch
        )
        if outcome.granted:
            return replace(decision, grant_ref=outcome.record.digest)
        return self._lease_refusal(
            request, measurement, requester, device, outcome
        )

    @staticmethod
    def _lease_refusal(
        request: AdmissionRequest,
        measurement: HostMeasurement,
        requester: RequesterAuthority | None,
        device: str,
        outcome,
    ) -> Admission:
        """The lease class is carried across unchanged.

        An ``authority`` lease refusal must not arrive as a capacity admission (and
        vice versa) -- that is the confusion §13 forbids, so the mapping is 1:1.
        """
        if outcome.failure_class == FAILURE_CLASS_AUTHORITY:
            return Admission(
                state=AvailabilityState.DENIED,
                code="HZ_RESOURCE_LEASE_AUTHORITY",
                reason=f"{device}: {outcome.reason}"[:300],
                placement=Placement.NONE,
                measured=True,
                request_digest=request.request_digest,
                decision=measurement,
                requester=requester,
                failure_class=FAILURE_CLASS_AUTHORITY,
            )
        return Admission(
            state=AvailabilityState.UNAVAILABLE,
            code="HZ_RESOURCE_GPU_DEVICE_BUSY",
            reason=f"{device}: {outcome.reason}"[:300],
            placement=Placement.NONE,
            measured=True,
            request_digest=request.request_digest,
            decision=measurement,
            requester=requester,
            failure_class=FAILURE_CLASS_CAPACITY,
            terminal_reason=TERMINAL_REASON_RESOURCE_CONTENTION,
        )

    # ---- receipts ---------------------------------------------------------
    def receipt_for(self, request: AdmissionRequest, admission: Admission) -> ActionReceipt:
        """One §3.2 receipt per admission, with the measured numbers as evidence.

        ``verification`` is always ``UNVERIFIED`` from this side: the adapter is
        the writer, and §13 forbids the writer from being the verifier.  A PASS
        may only be produced by :func:`render_status` from an independent
        observation, never from this receipt.
        """
        if not isinstance(admission, Admission):
            raise TypeError("admission must be an Admission")
        if admission.request_digest != request.request_digest:
            raise ValueError("the receipt must name the request that was decided")
        stamp = self._clock()
        evidence = list(admission.fault.evidence_refs)
        if admission.grant_ref is not None:
            evidence.append(f"lease-grant://{admission.grant_ref}")
        return ActionReceipt(
            schema_version=1,
            task_id=request.task_id,
            action_id=f"admit-{admission.request_digest.split(':', 1)[1][:16]}",
            capability=ADAPTER_CAPABILITY,
            request_digest=admission.request_digest,
            effect_state="admitted" if admission.allowed else "none",
            target_ref=self._target_ref(admission),
            started_at=stamp,
            finished_at=stamp,
            observation_refs=tuple(
                ref for ref in evidence if ref.startswith("measurement://")
            ),
            external_object_id=admission.device,
            evidence_refs=tuple(evidence),
            error=None if admission.allowed else admission.fault,
            verification=VerificationOutcome.UNVERIFIED,
            verifier="independent",
        )

    @staticmethod
    def _target_ref(admission: Admission) -> str:
        if admission.placement is Placement.GPU and admission.device:
            return f"pyre://gpu/{admission.device}"
        if admission.placement is Placement.CPU:
            return "pyre://cpu"
        if admission.placement is Placement.TEXT_ONLY:
            return "pyre://text-only"
        return "pyre://none"

    def admit_and_record(
        self, request: AdmissionRequest, *, requester: RequesterAuthority | None = None
    ) -> AdmissionResult:
        admission = self.admit(request, requester=requester)
        return AdmissionResult(
            admission=admission, receipt=self.receipt_for(request, admission)
        )

    # ---- checkpoint glue --------------------------------------------------
    def schedule(
        self,
        request: AdmissionRequest,
        journal: CheckpointJournal,
        *,
        requester: RequesterAuthority | None = None,
    ) -> "ScheduledTask":
        return ScheduledTask(self, request, journal, requester=requester)


class ScheduledTask:
    """Admission gated effect: an unadmitted request never writes an intent.

    This is where HZ-065's two halves meet.  ``execute`` first takes the measured
    admission (and the estate claim, when the adapter holds a ledger); only a
    permitted decision is allowed to open a checkpoint intent, so an interrupted
    run resumes with exactly one effect intent and a monotonic sequence.
    """

    def __init__(
        self,
        adapter: PyreSchedulingAdapter,
        request: AdmissionRequest,
        journal: CheckpointJournal,
        *,
        requester: RequesterAuthority | None = None,
    ) -> None:
        if not isinstance(adapter, PyreSchedulingAdapter):
            raise TypeError("adapter must be a PyreSchedulingAdapter")
        if not isinstance(journal, CheckpointJournal):
            raise TypeError("journal must be a CheckpointJournal")
        self.adapter = adapter
        self.request = request
        self.journal = journal
        self.requester = requester

    def execute(
        self, effect: Callable[[], object], *, effect_digest: str | None = None
    ) -> tuple[Admission, UnitOutcome]:
        admission = self.adapter.admit(self.request, requester=self.requester)
        if not admission.allowed:
            return admission, UnitOutcome(
                task_id=self.request.task_id,
                performed=False,
                state="PENDING",
                code=admission.code,
                detail="no intent was recorded: the measured decision did not permit an effect",
            )
        digest = effect_digest if effect_digest is not None else canonical_digest(
            {"request": self.request.to_public_dict()}
        )
        outcome = self.journal.run_unit(
            self.request.task_id, effect, effect_digest=digest
        )
        return admission, outcome


# --------------------------------------------------------------------------
# Rendering: NOT_CHECKED must be unable to wear a PASS
# --------------------------------------------------------------------------
class PassNotRenderableError(RuntimeError):
    """Raised when a caller asks for a PASS the evidence cannot support."""


def may_render_pass(admission: Admission, observation_refs: tuple[str, ...] = ()) -> bool:
    """True only for a measured AVAILABLE decision that has an observation.

    ``NOT_CHECKED`` (absent or stale measurement), ``UNAVAILABLE``, ``DENIED``,
    ``DISABLED`` and ``NEEDS_SELECTION`` can never satisfy it, so a physical
    hardware conclusion taken without measurement has no path to PASS.
    """
    if admission.state.value not in PASS_ELIGIBLE_STATES:
        return False
    if admission.measured is not True:
        return False
    if not observation_refs:
        return False
    return True


def render_status(admission: Admission, receipt: ActionReceipt | None = None) -> str:
    """The truthful label for one admission, as it must appear on a panel."""
    state = admission.state.value
    if receipt is not None and receipt.request_digest != admission.request_digest:
        raise ValueError("the receipt does not belong to this admission")
    if state not in PASS_ELIGIBLE_STATES or admission.measured is not True:
        return f"{state} ({admission.code})"
    if receipt is not None and receipt.verification is not VerificationOutcome.PASS:
        return f"{state} ({admission.code}, verified={receipt.verification.value})"
    return f"{state} ({admission.code})"


def render_pass(admission: Admission, observation_refs: tuple[str, ...]) -> str:
    """The only function in this module allowed to return the string ``PASS``."""
    if not may_render_pass(admission, observation_refs):
        raise PassNotRenderableError(
            f"HZ_RESOURCE_PASS_NOT_RENDERABLE: state={admission.state.value} "
            f"measured={admission.measured} observations={len(observation_refs)}"
        )
    return "PASS"


__all__ = [
    "ADAPTER_CAPABILITY",
    "ADAPTER_VERSION",
    "AdmissionResult",
    "AbsentMeasurementSource",
    "InjectedMeasurement",
    "MeasurementSource",
    "NVIDIA_SMI_ARGS",
    "NVIDIA_SMI_QUERY",
    "PassNotRenderableError",
    "PyreSchedulingAdapter",
    "ScheduledTask",
    "may_render_pass",
    "nvidia_smi_measurement",
    "pyre_import_status",
    "render_pass",
    "render_status",
]
