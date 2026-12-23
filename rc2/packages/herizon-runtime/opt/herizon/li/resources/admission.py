"""Measured resource admission — ARCHITECTURE §5.5 states, §7 PyRe paragraph.

HZ-065.  A head or a team member is admitted only from a measured host record:
there is no path through this module that turns an absent measurement into a
permission.  The reason vocabulary deliberately mirrors the measured PyRe
controller (``pyre.controller_resources.decide_admission`` -> ``CPU_CAPACITY``,
``RAM_FLOOR``, ``VRAM_FLOOR``, ``GPU_DEVICE_BUSY``, ``RESOURCE_SIGNALS_STALE``)
so a Herizon decision and a PyRe decision name the same shortfall identically,
and the parity test can assert that mapping instead of trusting prose.

Dependency direction: ``admission.py`` <- ``lease.py`` <- ``pyre.py``.  Nothing
here performs I/O, launches a model, or reads a device.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.values import canonical_digest, parse_iso8601_utc

#: The §5.2 CPU-min floor.  Below it only text-capable paths run and the GPU is
#: not admitted at all, so the floor is enforced here, not recommended.
CPU_MIN_CORES = 4
CPU_MIN_THREADS = 8

#: PyRe's telemetry is only valid for a bounded age
#: (``pyre.controller_resources.MAX_SIGNAL_AGE_SECONDS``).
MAX_SIGNAL_AGE_SECONDS = 10.0

#: PyRe's accelerator temperature ceiling
#: (``pyre.controller_resources.MAX_GPU_TEMPERATURE_C``).
MAX_GPU_TEMPERATURE_C = 85.0

#: The reason a capacity refusal is terminal for *that request* (§13 estate rule).
TERMINAL_REASON_RESOURCE_CONTENTION = "RESOURCE_CONTENTION"

FAILURE_CLASS_AUTHORITY = "authority"
FAILURE_CLASS_CAPACITY = "capacity"
FAILURE_CLASSES: frozenset[str] = frozenset({FAILURE_CLASS_AUTHORITY, FAILURE_CLASS_CAPACITY})

#: PyRe 1.1.8's own global free-resource floors, measured from
#: ``pyre.controller_resources`` (``MIN_RAM_BYTES`` 2 GiB, ``MIN_COMMIT_BYTES`` 4 GiB,
#: ``MIN_DISK_BYTES`` 1 GiB, ``MIN_VRAM_BYTES`` 512 MiB).  Used as the fallback when the
#: library is not importable in a shipped image.
PYRE_MIN_RAM_BYTES = 2 * 1024**3
PYRE_MIN_COMMIT_BYTES = 4 * 1024**3
PYRE_MIN_DISK_BYTES = 1 * 1024**3
PYRE_MIN_VRAM_BYTES = 512 * 1024**2

_FLOORS_CACHE: tuple[int, int, int, int] | None = None


def pyre_global_floors() -> tuple[int, int, int]:
    """(ram, commit, disk) free-resource floors, taken from PyRe when it is present.

    Read live rather than copied, because a floor that silently lags the library is
    exactly how an under-refusing governor is shipped.  The import is lazy and cached:
    this module must stay importable with no PyRe tree on disk.
    """
    global _FLOORS_CACHE
    if _FLOORS_CACHE is not None:
        return _FLOORS_CACHE[:3]
    try:  # pragma: no cover - environment dependent
        from pyre import controller_resources as _cr  # type: ignore[import-not-found]

        floors = (
            int(_cr.MIN_RAM_BYTES),
            int(_cr.MIN_COMMIT_BYTES),
            int(_cr.MIN_DISK_BYTES),
            int(_cr.MIN_VRAM_BYTES),
        )
    except Exception:  # noqa: BLE001 - absent library falls back to measured literals
        floors = (PYRE_MIN_RAM_BYTES, PYRE_MIN_COMMIT_BYTES, PYRE_MIN_DISK_BYTES,
                  PYRE_MIN_VRAM_BYTES)
    _FLOORS_CACHE = floors
    return floors[:3]


def pyre_vram_floor() -> int:
    """VRAM floor, same provenance rule as :func:`pyre_global_floors`."""
    if _FLOORS_CACHE is None:
        pyre_global_floors()
    assert _FLOORS_CACHE is not None
    return _FLOORS_CACHE[3]

#: §13: an authority refusal terminates; a capacity refusal may fall through to a
#: cheaper lane.  The mapping is data so a caller cannot read one as the other.
FAILURE_CLASS_BY_STATE: dict[str, str | None] = {
    AvailabilityState.AVAILABLE.value: None,
    AvailabilityState.DEGRADED.value: None,
    AvailabilityState.NEEDS_SELECTION.value: None,
    AvailabilityState.NOT_CHECKED.value: None,
    AvailabilityState.UNAVAILABLE.value: FAILURE_CLASS_CAPACITY,
    AvailabilityState.DISABLED.value: FAILURE_CLASS_CAPACITY,
    AvailabilityState.DENIED.value: FAILURE_CLASS_AUTHORITY,
}

#: The §5.2 / §7 rules as machine data, so a test can assert table and code agree.
ADMISSION_RULES: dict[str, str] = {
    "measured_or_nothing": (
        "an absent measurement yields NOT_CHECKED and can never yield a permission"
    ),
    "cpu_min_floor": (
        f"below {CPU_MIN_CORES} cores / {CPU_MIN_THREADS} logical threads only "
        "text-capable paths run and the GPU is not admitted at all"
    ),
    "gpu_exclusive": (
        "one owner holds a GPU at a time; a contended GPU refusal carries "
        f"TERMINAL_REASON={TERMINAL_REASON_RESOURCE_CONTENTION}"
    ),
    "foreground_priority": (
        "a background batch degrades to the measured remainder rather than "
        "delaying a foreground-interactive workload"
    ),
    "ai_never_owns_numbers": (
        "every number in a decision comes from the injected measurement or the "
        "typed request, never from model output"
    ),
}

#: Herizon code -> the reason name in ``pyre.controller_resources``.  ``ADMITTED``
#: is the one PyRe success token, and ``HERIZON_ONLY`` marks a reason PyRe does not
#: name (the §5.2 CPU-min floor and the authority ladder are Herizon's, not PyRe's).
#: ``tests/hz/test_pyre_scheduling.py`` asserts both halves against the real
#: PyRe release source text, so this table cannot quietly drift in either direction.
PYRE_REASON_CODES: dict[str, str] = {
    # mirrored from pyre/controller_resources.py
    "HZ_RESOURCE_SIGNALS_STALE": "RESOURCE_SIGNALS_STALE",
    "HZ_RESOURCE_CPU_CAPACITY_EXHAUSTED": "CPU_CAPACITY",
    "HZ_RESOURCE_RAM_FLOOR": "RAM_FLOOR",
    "HZ_RESOURCE_COMMIT_FLOOR": "COMMIT_FLOOR",
    "HZ_RESOURCE_DISK_FLOOR": "DISK_FLOOR",
    "HZ_RESOURCE_VRAM_FLOOR": "VRAM_FLOOR",
    "HZ_RESOURCE_GPU_TELEMETRY_MISSING": "GPU_TELEMETRY_MISSING",
    "HZ_RESOURCE_GPU_DEVICE_BUSY": "GPU_DEVICE_BUSY",
    "HZ_RESOURCE_GPU_TEMPERATURE": "GPU_TEMPERATURE",
    "HZ_RESOURCE_ADMITTED_CPU": "ADMITTED",
    "HZ_RESOURCE_ADMITTED_GPU": "ADMITTED",
    # Herizon's own reasons
    "HZ_RESOURCE_MEASUREMENT_ABSENT": "HERIZON_ONLY",
    "HZ_RESOURCE_MEASUREMENT_SOURCE_ABSENT": "HERIZON_ONLY",
    "HZ_RESOURCE_CLOCK_UNPARSABLE": "HERIZON_ONLY",
    "HZ_RESOURCE_CPU_FLOOR_BELOW_MINIMUM": "HERIZON_ONLY",
    "HZ_RESOURCE_GPU_LANE_DISABLED": "HERIZON_ONLY",
    "HZ_RESOURCE_GPU_SELECTION_AMBIGUOUS": "HERIZON_ONLY",
    "HZ_RESOURCE_GPU_AUTHORITY_ABSENT": "HERIZON_ONLY",
    "HZ_RESOURCE_RESIDENCY_AUTHORITY_ABSENT": "HERIZON_ONLY",
    "HZ_RESOURCE_AUTHORITY_TASK_MISMATCH": "HERIZON_ONLY",
    "HZ_RESOURCE_LEASE_AUTHORITY": "HERIZON_ONLY",
    "HZ_RESOURCE_FOREGROUND_CONTENTION": "HERIZON_ONLY",
}


class MeasurementRequiredError(RuntimeError):
    """No measurement source: admission refuses rather than defaulting to allow."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code.split(":", 1)[0]


#: Lane paths whose contents belong to inherited state.  A resource ledger or
#: checkpoint journal must never be pointed at one of them by accident.
PROTECTED_LANE_SEGMENTS: frozenset[str] = frozenset(
    {"state", "workspaces", "logs", "results"}
)


def require_disposable_root(root: object) -> Path:
    """Absolute, protected-path-free root for a durable resource record.

    Shared by :mod:`li.resources.lease` and :mod:`li.resources.checkpoint` so the
    rule has exactly one definition.
    """
    path = Path(root) if not isinstance(root, Path) else root
    if not path.is_absolute():
        raise ValueError("root must be an absolute path")
    lowered = {part.lower() for part in path.parts}
    hit = lowered & PROTECTED_LANE_SEGMENTS
    if hit:
        raise ValueError(
            f"refusing to open a durable resource record inside protected lane path {sorted(hit)}"
        )
    return path


class Placement(str, Enum):
    """Where an admitted workload may run."""

    TEXT_ONLY = "TEXT_ONLY"
    CPU = "CPU"
    GPU = "GPU"
    NONE = "NONE"


class ModelResidency(str, Enum):
    """How long model weights must stay resident (§7 model-residency work)."""

    NONE = "NONE"
    TRANSIENT = "TRANSIENT"
    RESIDENT = "RESIDENT"


@dataclass(frozen=True)
class AdmissionRequest:
    """What a head or team member needs, typed and non-negative.

    ``cpu_threads`` is concurrent logical threads wanted, not a wall-clock cost.
    A model may restate these numbers; it may never be the source of one (§13 #10).
    """

    cpu_threads: int
    ram_bytes: int
    vram_bytes: int
    disk_bytes: int
    transfer_bytes: int
    batch: int
    model_residency: ModelResidency = ModelResidency.NONE
    foreground_interactive: bool = False
    task_id: str = "task-0001"
    device: str | None = None
    gpu_required: bool = False

    def __post_init__(self) -> None:
        byte_fields = (
            "cpu_threads",
            "ram_bytes",
            "vram_bytes",
            "disk_bytes",
            "transfer_bytes",
            "batch",
        )
        for name in byte_fields:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an int count of bytes or units")
            if value < 0:
                raise ValueError(f"{name} must not be negative")
        if self.cpu_threads < 1:
            raise ValueError("cpu_threads must be at least 1")
        if self.batch < 1:
            raise ValueError("batch must be at least 1")
        if not isinstance(self.model_residency, ModelResidency):
            raise ValueError("model_residency must be a ModelResidency")
        if type(self.foreground_interactive) is not bool or type(self.gpu_required) is not bool:
            raise ValueError("foreground_interactive/gpu_required must be bool")
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id is required")
        if self.device is not None and (
            not isinstance(self.device, str) or not self.device.strip()
        ):
            raise ValueError("device must be None or a non-empty id")
        if self.model_residency is not ModelResidency.NONE and self.vram_bytes <= 0:
            raise ValueError("a residency request must declare vram_bytes")

    @property
    def needs_gpu(self) -> bool:
        return (
            self.gpu_required
            or self.vram_bytes > 0
            or self.model_residency is not ModelResidency.NONE
        )

    @property
    def request_digest(self) -> str:
        return canonical_digest(self.to_public_dict())

    def to_public_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id.strip(),
            "cpu_threads": self.cpu_threads,
            "ram_bytes": self.ram_bytes,
            "vram_bytes": self.vram_bytes,
            "disk_bytes": self.disk_bytes,
            "transfer_bytes": self.transfer_bytes,
            "batch": self.batch,
            "model_residency": self.model_residency.value,
            "foreground_interactive": self.foreground_interactive,
            "device": self.device,
            "gpu_required": self.gpu_required,
        }


@dataclass(frozen=True)
class HostMeasurement:
    """One measured host record, produced by an injected instrument.

    ``measured=False`` is the *absent* record: every probe is then ``None`` and
    the only legal decision is ``NOT_CHECKED``.  A single ``None`` probe on a
    measured record means "unknown" and under-recommends — never zero, never
    unlimited — exactly as ``pyre.host_admission`` documents.
    """

    measured: bool
    instrument: str
    observed_at: str
    cpu_cores: int | None = None
    cpu_threads: int | None = None
    free_ram_bytes: int | None = None
    commit_available_bytes: int | None = None
    free_disk_bytes: int | None = None
    free_vram_bytes: int | None = None
    gpu_temperature_c: float | None = None
    devices: tuple[str, ...] = ()
    gpu_lane_disabled: bool = False

    def __post_init__(self) -> None:
        if type(self.measured) is not bool:
            raise ValueError("measured must be bool")
        if not isinstance(self.instrument, str) or not self.instrument.strip():
            raise ValueError("instrument must name what produced the numbers")
        try:
            parse_iso8601_utc(self.observed_at)
        except Exception as exc:  # noqa: BLE001 - an unparsable stamp is not a measurement
            raise ValueError(f"observed_at is not a UTC timestamp: {exc}") from exc
        probes = (
            self.cpu_cores,
            self.cpu_threads,
            self.free_ram_bytes,
            self.commit_available_bytes,
            self.free_disk_bytes,
            self.free_vram_bytes,
        )
        for value in probes:
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("probe values must be None (unknown) or non-negative int")
        if self.gpu_temperature_c is not None:
            if isinstance(self.gpu_temperature_c, bool) or not isinstance(
                self.gpu_temperature_c, (int, float)
            ):
                raise ValueError("gpu_temperature_c must be None or a number")
            if not (self.gpu_temperature_c == self.gpu_temperature_c):  # NaN
                raise ValueError("gpu_temperature_c must be finite")
        if not isinstance(self.devices, tuple) or any(
            not isinstance(d, str) or not d.strip() for d in self.devices
        ):
            raise ValueError("devices must be a tuple of non-empty ids")
        if type(self.gpu_lane_disabled) is not bool:
            raise ValueError("gpu_lane_disabled must be bool")
        if self.measured is False and any(
            value is not None for value in probes + (self.gpu_temperature_c,)
        ):
            raise ValueError("an unmeasured record may not carry probe values")
        object.__setattr__(self, "instrument", self.instrument.strip())

    @staticmethod
    def absent(
        *,
        instrument: str = "uninstrumented",
        observed_at: str = "1970-01-01T00:00:00+00:00",
    ) -> "HostMeasurement":
        """The only legal 'we did not look' record; it yields NOT_CHECKED."""
        return HostMeasurement(
            measured=False, instrument=instrument, observed_at=observed_at
        )

    def numbers(self) -> dict[str, object]:
        """The measured numbers, None-preserving, in a fixed order."""
        return {
            "cpu_cores": self.cpu_cores,
            "cpu_threads": self.cpu_threads,
            "free_ram_bytes": self.free_ram_bytes,
            "commit_available_bytes": self.commit_available_bytes,
            "free_disk_bytes": self.free_disk_bytes,
            "free_vram_bytes": self.free_vram_bytes,
            "gpu_temperature_c": self.gpu_temperature_c,
            "devices": list(self.devices),
            "gpu_lane_disabled": self.gpu_lane_disabled,
        }

    def evidence_refs(self) -> tuple[str, ...]:
        """Evidence refs carrying the measured numbers themselves."""
        if not self.measured:
            return (f"measurement://{self.instrument}/absent",)
        refs = [
            f"measurement://{self.instrument}/{key}={value}"
            for key, value in sorted(self.numbers().items())
            if value is not None and not isinstance(value, list)
        ]
        refs += [f"measurement://{self.instrument}/device={device}" for device in self.devices]
        refs.append(
            "measurement-digest://" + canonical_digest(self.numbers()).split(":", 1)[1]
        )
        return tuple(refs)


@dataclass(frozen=True)
class RequesterAuthority:
    """Who may be admitted where (§4.1: an action may not invent an authority)."""

    authority_id: str
    task_id: str
    may_use_gpu: bool = True
    may_reserve_residency: bool = True

    def __post_init__(self) -> None:
        for name in ("authority_id", "task_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        if type(self.may_use_gpu) is not bool or type(self.may_reserve_residency) is not bool:
            raise ValueError("authority flags must be bool")


@dataclass(frozen=True)
class Admission:
    """The measured decision.  The invariants below *are* the enforcement."""

    state: AvailabilityState
    code: str
    reason: str
    placement: Placement
    measured: bool
    request_digest: str
    decision: HostMeasurement | None = None
    requester: RequesterAuthority | None = None
    device: str | None = None
    granted_batch: int = 0
    failure_class: str | None = None
    terminal_reason: str | None = None
    candidates: tuple[str, ...] = ()
    grant_ref: str | None = None
    owner: str = "HEZ"

    def __post_init__(self) -> None:
        if not isinstance(self.state, AvailabilityState):
            raise ValueError("state must be an AvailabilityState")
        if not isinstance(self.placement, Placement):
            raise ValueError("placement must be a Placement")
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("code is required")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason is required")
        if len(self.reason) > 300:
            raise ValueError("reason exceeds the 300 character bound")
        if type(self.measured) is not bool:
            raise ValueError("measured must be bool")
        # The load-bearing rule of HZ-065.
        if self.measured is False and self.state is not AvailabilityState.NOT_CHECKED:
            raise ValueError(
                "an unmeasured admission may only be NOT_CHECKED: no model may be "
                "admitted or launched without a measured admission decision"
            )
        expected_class = FAILURE_CLASS_BY_STATE[self.state.value]
        if self.failure_class != expected_class:
            raise ValueError(
                f"{self.state.value} must carry failure_class={expected_class!r}; "
                "authority and capacity refusals may not be interchanged (§13)"
            )
        if self.state in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED):
            if self.placement is Placement.NONE:
                raise ValueError("an admitted decision must name a placement")
            if self.granted_batch < 1:
                raise ValueError("an admitted decision must grant a batch")
        elif self.placement is not Placement.NONE:
            raise ValueError("a refusal may not grant a placement")
        if not isinstance(self.request_digest, str) or not self.request_digest.startswith(
            "sha256:"
        ):
            raise ValueError("request_digest must be the canonical digest of the request")
        if self.terminal_reason is not None:
            if self.terminal_reason != TERMINAL_REASON_RESOURCE_CONTENTION:
                raise ValueError("the only terminal reason is RESOURCE_CONTENTION")
            if expected_class != FAILURE_CLASS_CAPACITY:
                raise ValueError(
                    "RESOURCE_CONTENTION names a capacity shortfall; an authority "
                    "refusal must not carry it"
                )
        if self.state is AvailabilityState.NEEDS_SELECTION and not self.candidates:
            raise ValueError("NEEDS_SELECTION requires candidates")
        if self.state is AvailabilityState.AVAILABLE and self.candidates:
            raise ValueError("an admitted decision does not carry candidates")
        if not isinstance(self.owner, str) or self.owner not in ("HEZ", "PLATFORM", "OPERATOR"):
            raise ValueError("owner must be HEZ, PLATFORM or OPERATOR")
        object.__setattr__(self, "code", self.code.strip().upper())

    @property
    def allowed(self) -> bool:
        return self.state in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED)

    @property
    def is_terminal(self) -> bool:
        """Authority refusals terminate; capacity refusals may fall through (§13)."""
        return self.failure_class == FAILURE_CLASS_AUTHORITY or self.state in (
            AvailabilityState.NOT_CHECKED,
            AvailabilityState.NEEDS_SELECTION,
        )

    @property
    def may_render_pass(self) -> bool:
        """A physical-hardware conclusion stays NOT_CHECKED unless it was measured."""
        return self.measured is True and self.state is AvailabilityState.AVAILABLE

    @property
    def fault(self) -> CapabilityFault:
        """The decision in the §5.5 wire shape, naming its failure class in copy."""
        message = self.reason
        if self.failure_class is not None:
            message = f"failure_class={self.failure_class} — {message}"
        if self.terminal_reason is not None:
            message = f"{message} [TERMINAL_REASON={self.terminal_reason}]"
        return CapabilityFault(
            state=self.state,
            capability="resources.admission",
            code=self.code,
            reason=self.reason,
            owner=self.owner,
            next_action=self._next_action(),
            message=message[:400],
            candidates=self.candidates,
            evidence_refs=() if self.decision is None else self.decision.evidence_refs(),
            safe_to_retry=False,
        )

    def _next_action(self) -> str:
        if self.state is AvailabilityState.AVAILABLE:
            return "resources.dispatch"
        if self.state is AvailabilityState.DEGRADED:
            return "resources.dispatch_degraded"
        if self.state is AvailabilityState.NEEDS_SELECTION:
            return "resources.select_device"
        if self.state is AvailabilityState.NOT_CHECKED:
            return "resources.measure"
        if self.failure_class == FAILURE_CLASS_AUTHORITY:
            return "authority.grant"
        return "resources.fallthrough_cpu"

    @property
    def decision_digest(self) -> str:
        """The deterministic axis: equal on every lane for equal request+numbers."""
        return canonical_digest(
            {
                "state": self.state.value,
                "code": self.code,
                "placement": self.placement.value,
                "failure_class": self.failure_class,
                "terminal_reason": self.terminal_reason,
                "device": self.device,
                "granted_batch": self.granted_batch,
                "request_digest": self.request_digest,
                "measured": self.measured,
                "numbers": None if self.decision is None else self.decision.numbers(),
            }
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "code": self.code,
            "reason": self.reason,
            "placement": self.placement.value,
            "measured": self.measured,
            "request_digest": self.request_digest,
            "decision_digest": self.decision_digest,
            "device": self.device,
            "granted_batch": self.granted_batch,
            "failure_class": self.failure_class,
            "terminal_reason": self.terminal_reason,
            "candidates": list(self.candidates),
            "grant_ref": self.grant_ref,
            "allowed": self.allowed,
            "is_terminal": self.is_terminal,
            "may_launch_model": self.may_render_pass,
            "evidence_refs": []
            if self.decision is None
            else list(self.decision.evidence_refs()),
        }


def _refused(
    request: AdmissionRequest,
    state: AvailabilityState,
    code: str,
    reason: str,
    *,
    measurement: HostMeasurement | None = None,
    requester: RequesterAuthority | None = None,
    failure_class: str | None = None,
    terminal: bool = False,
    candidates: tuple[str, ...] = (),
) -> Admission:
    return Admission(
        state=state,
        code=code,
        reason=reason[:300],
        placement=Placement.NONE,
        measured=bool(measurement is not None and measurement.measured),
        request_digest=request.request_digest,
        decision=measurement,
        requester=requester,
        failure_class=failure_class,
        terminal_reason=TERMINAL_REASON_RESOURCE_CONTENTION if terminal else None,
        candidates=candidates,
    )


def _admitted(
    request: AdmissionRequest,
    measurement: HostMeasurement,
    state: AvailabilityState,
    code: str,
    reason: str,
    placement: Placement,
    granted_batch: int,
    requester: RequesterAuthority | None,
    device: str | None = None,
) -> Admission:
    return Admission(
        state=state,
        code=code,
        reason=reason[:300],
        placement=placement,
        measured=True,
        request_digest=request.request_digest,
        decision=measurement,
        requester=requester,
        device=device,
        granted_batch=granted_batch,
    )


def _measured_device(
    request: AdmissionRequest, measurement: HostMeasurement
) -> tuple[str | None, str | None]:
    """Resolve which measured device may be placed on: ``(device, unmeasured_ask)``.

    ``request.device`` is a filter on what an instrument enumerated, never a
    credential for capacity measured somewhere else, so an id the measurement does
    not contain yields no device at all rather than a borrowed telemetry reading.
    Surrounding whitespace is tolerated on both sides because the request type
    already treats ids that way for ``task_id``; the identity that is echoed back is
    always the measured entry, not the caller's spelling of it.
    """
    enumerated = {entry.strip(): entry for entry in measurement.devices}
    if request.device is not None:
        wanted = request.device.strip()
        if wanted in enumerated:
            return enumerated[wanted], None
        return None, wanted
    if len(measurement.devices) == 1:
        return measurement.devices[0], None
    return None, None


def evaluate_admission(
    request: AdmissionRequest,
    measurement: HostMeasurement | None,
    *,
    requester: RequesterAuthority | None = None,
    now: str | None = None,
    max_age_seconds: float = MAX_SIGNAL_AGE_SECONDS,
    foreground_reserved_bytes: int = 0,
) -> Admission:
    """The §5.2 + §7 decision, a pure function of request plus measurement.

    Order is load-bearing: an absent measurement is decided *first*, so no later
    rule can be reached without numbers; standing over the resource is decided
    before capacity, so an unauthorized caller is never handed a retryable
    contention answer; the §5.2 CPU-min floor is decided before any device
    telemetry, so a host below the floor cannot be talked into a GPU placement; and
    the device identity is matched against the measured inventory before a capacity
    number is read, so a caller-supplied id can never place on another device's
    telemetry.
    """
    if not isinstance(request, AdmissionRequest):
        raise TypeError("request must be an AdmissionRequest")
    if measurement is None:
        raise MeasurementRequiredError(
            "HZ_RESOURCE_MEASUREMENT_SOURCE_ABSENT: admit() refuses without a "
            "measurement source; absent means NOT_CHECKED, never allow"
        )
    if not isinstance(measurement, HostMeasurement):
        raise TypeError("measurement must be a HostMeasurement")
    if isinstance(foreground_reserved_bytes, bool) or not isinstance(
        foreground_reserved_bytes, int
    ):
        raise ValueError("foreground_reserved_bytes must be a non-negative int")
    if foreground_reserved_bytes < 0:
        raise ValueError("foreground_reserved_bytes must not be negative")

    if requester is not None and requester.task_id.strip() != request.task_id.strip():
        return _refused(
            request,
            AvailabilityState.DENIED,
            "HZ_RESOURCE_AUTHORITY_TASK_MISMATCH",
            f"authority {requester.authority_id} belongs to task {requester.task_id}, "
            f"not {request.task_id}",
            measurement=measurement,
            requester=requester,
            failure_class=FAILURE_CLASS_AUTHORITY,
        )

    if measurement.measured is False:
        return _refused(
            request,
            AvailabilityState.NOT_CHECKED,
            "HZ_RESOURCE_MEASUREMENT_ABSENT",
            f"no measurement was taken by {measurement.instrument}; nothing was admitted",
            measurement=measurement,
            requester=requester,
        )

    if now is not None:
        try:
            age = (
                parse_iso8601_utc(now) - parse_iso8601_utc(measurement.observed_at)
            ).total_seconds()
        except Exception as exc:  # noqa: BLE001 - an unparsable clock is not a measurement
            return _refused(
                request,
                AvailabilityState.NOT_CHECKED,
                "HZ_RESOURCE_CLOCK_UNPARSABLE",
                f"the measurement cannot be dated: {exc}",
                measurement=measurement,
                requester=requester,
            )
        if age < 0 or age > max_age_seconds:
            return _refused(
                request,
                AvailabilityState.NOT_CHECKED,
                "HZ_RESOURCE_SIGNALS_STALE",
                f"measurement is {age:.1f}s old, beyond the {max_age_seconds:.1f}s bound",
                measurement=measurement,
                requester=requester,
            )

    below_floor = (
        measurement.cpu_cores is None
        or measurement.cpu_threads is None
        or measurement.cpu_cores < CPU_MIN_CORES
        or measurement.cpu_threads < CPU_MIN_THREADS
    )

    if not request.needs_gpu:
        if below_floor:
            # Text-capable paths still run below the floor, but never silently.
            return _admitted(
                request,
                measurement,
                AvailabilityState.DEGRADED,
                "HZ_RESOURCE_CPU_FLOOR_BELOW_MINIMUM",
                f"host is below the {CPU_MIN_CORES}-core/{CPU_MIN_THREADS}-thread "
                "floor: only text-capable paths run, no GPU work is admitted",
                Placement.TEXT_ONLY,
                request.batch,
                requester,
            )
        return _cpu_admission(request, measurement, requester)

    # Standing is checked before capacity: an unauthorized caller must never be
    # handed a contention answer that it could retry or fall through on (§13).
    if requester is not None and not requester.may_use_gpu:
        return _refused(
            request,
            AvailabilityState.DENIED,
            "HZ_RESOURCE_GPU_AUTHORITY_ABSENT",
            f"authority {requester.authority_id} does not permit GPU use",
            measurement=measurement,
            requester=requester,
            failure_class=FAILURE_CLASS_AUTHORITY,
        )
    if (
        request.model_residency is ModelResidency.RESIDENT
        and requester is not None
        and not requester.may_reserve_residency
    ):
        return _refused(
            request,
            AvailabilityState.DENIED,
            "HZ_RESOURCE_RESIDENCY_AUTHORITY_ABSENT",
            f"authority {requester.authority_id} does not permit model residency",
            measurement=measurement,
            requester=requester,
            failure_class=FAILURE_CLASS_AUTHORITY,
        )
    if below_floor:
        return _refused(
            request,
            AvailabilityState.UNAVAILABLE,
            "HZ_RESOURCE_CPU_FLOOR_BELOW_MINIMUM",
            f"host is below the {CPU_MIN_CORES}-core/{CPU_MIN_THREADS}-thread floor: "
            "text-capable paths only, the GPU is not admitted at all",
            measurement=measurement,
            requester=requester,
            failure_class=FAILURE_CLASS_CAPACITY,
            terminal=True,
        )
    if measurement.gpu_lane_disabled:
        return _refused(
            request,
            AvailabilityState.DISABLED,
            "HZ_RESOURCE_GPU_LANE_DISABLED",
            "the GPU lane is administratively disabled on this host",
            measurement=measurement,
            requester=requester,
            failure_class=FAILURE_CLASS_CAPACITY,
        )
    if len(measurement.devices) > 1 and request.device is None:
        return _refused(
            request,
            AvailabilityState.NEEDS_SELECTION,
            "HZ_RESOURCE_GPU_SELECTION_AMBIGUOUS",
            "more than one accelerator was measured; the request must select one",
            measurement=measurement,
            requester=requester,
            candidates=tuple(measurement.devices),
        )
    device, unmeasured_ask = _measured_device(request, measurement)
    if device is None:
        if unmeasured_ask is None:
            why = "the request needs a GPU and no device identity was measured"
        else:
            why = (
                f"the requested device {unmeasured_ask!r} was not measured; the "
                f"instrument enumerated {list(measurement.devices)}"
            )
        return _refused(
            request,
            AvailabilityState.UNAVAILABLE,
            "HZ_RESOURCE_GPU_TELEMETRY_MISSING",
            why,
            measurement=measurement,
            requester=requester,
            failure_class=FAILURE_CLASS_CAPACITY,
            terminal=True,
        )
    if measurement.free_vram_bytes is None:
        return _refused(
            request,
            AvailabilityState.NOT_CHECKED,
            "HZ_RESOURCE_GPU_TELEMETRY_MISSING",
            f"free VRAM on {device} was not measured; refusing to guess",
            measurement=measurement,
            requester=requester,
        )
    if (
        measurement.gpu_temperature_c is not None
        and measurement.gpu_temperature_c > MAX_GPU_TEMPERATURE_C
    ):
        return _refused(
            request,
            AvailabilityState.UNAVAILABLE,
            "HZ_RESOURCE_GPU_TEMPERATURE",
            f"{device} measured {measurement.gpu_temperature_c}C, above the "
            f"{MAX_GPU_TEMPERATURE_C}C ceiling",
            measurement=measurement,
            requester=requester,
            failure_class=FAILURE_CLASS_CAPACITY,
            terminal=True,
        )
    # ``vram_bytes`` is the whole ask for ``batch`` items (weights plus working
    # set), so a smaller batch needs a proportionally smaller budget.  The estate
    # keeps ``foreground_reserved_bytes`` free for the interactive lane; a
    # foreground-interactive request *is* that lane and is exempt from it, and is
    # never degraded silently -- it is admitted whole or refused.
    if request.vram_bytes == 0:
        fits, spendable = request.batch, measurement.free_vram_bytes
    else:
        spendable = (
            measurement.free_vram_bytes
            if request.foreground_interactive
            else max(0, measurement.free_vram_bytes - foreground_reserved_bytes)
        )
        fits = min(
            request.batch, spendable * request.batch // request.vram_bytes
        )
    if fits >= request.batch:
        return _admitted(
            request,
            measurement,
            AvailabilityState.AVAILABLE,
            "HZ_RESOURCE_ADMITTED_GPU",
            f"{device} admitted for {request.batch} item(s) inside measured headroom",
            Placement.GPU,
            request.batch,
            requester,
            device,
        )
    if fits < 1 or request.foreground_interactive:
        need = request.vram_bytes + foreground_reserved_bytes
        return _refused(
            request,
            AvailabilityState.UNAVAILABLE,
            "HZ_RESOURCE_VRAM_FLOOR",
            f"{device} measured {measurement.free_vram_bytes} free VRAM bytes, "
            f"{need} are required",
            measurement=measurement,
            requester=requester,
            failure_class=FAILURE_CLASS_CAPACITY,
            terminal=True,
        )
    # §7 foreground priority: a background batch shrinks to the measured remainder
    # rather than delaying the interactive workload.
    return _admitted(
        request,
        measurement,
        AvailabilityState.DEGRADED,
        "HZ_RESOURCE_FOREGROUND_CONTENTION",
        f"{device} admitted at reduced batch {fits} of {request.batch}; a "
        "foreground-interactive workload holds priority",
        Placement.GPU,
        fits,
        requester,
        device,
    )


def _cpu_admission(
    request: AdmissionRequest,
    measurement: HostMeasurement,
    requester: RequesterAuthority | None,
) -> Admission:
    # ``decide_admission`` in ``pyre.controller_resources`` refuses when
    # ``available - reserved < floor``, with PyRe's own global floors
    # (2 GiB RAM / 4 GiB commit / 1 GiB disk).  Checking only ``available < need``
    # would be a floor of zero: the same shortfalls this module *names*
    # (``HZ_RESOURCE_RAM_FLOOR`` and friends) would never fire, and the lane would
    # admit work PyRe stops for.  Floors are read from PyRe when it is importable so
    # they cannot drift silently; the literals are the measured 1.1.8 values.
    ram_floor, commit_floor, disk_floor = pyre_global_floors()
    floors = (
        ("free_cpu_threads", measurement.cpu_threads, request.cpu_threads, None, "HZ_RESOURCE_CPU_CAPACITY_EXHAUSTED", "logical threads"),
        ("free_ram_bytes", measurement.free_ram_bytes, request.ram_bytes, ram_floor, "HZ_RESOURCE_RAM_FLOOR", "free RAM bytes"),
        ("free_commit_bytes", measurement.commit_available_bytes, request.ram_bytes + request.transfer_bytes, commit_floor, "HZ_RESOURCE_COMMIT_FLOOR", "commit bytes"),
        ("free_disk_bytes", measurement.free_disk_bytes, request.disk_bytes, disk_floor, "HZ_RESOURCE_DISK_FLOOR", "free disk bytes"),
    )
    for _, available, need, floor, code, label in floors:
        if need <= 0:
            continue
        if available is None:
            return _refused(
                request,
                AvailabilityState.NOT_CHECKED,
                code,
                f"{label} were not measured; refusing to guess",
                measurement=measurement,
                requester=requester,
            )
        reserve = floor or 0
        if available < need + reserve:
            return _refused(
                request,
                AvailabilityState.UNAVAILABLE,
                code,
                f"measured {label} {available} cannot cover the requested {need} plus "
                f"the {reserve} {label} floor",
                measurement=measurement,
                requester=requester,
                failure_class=FAILURE_CLASS_CAPACITY,
                terminal=True,
            )
    return _admitted(
        request,
        measurement,
        AvailabilityState.AVAILABLE,
        "HZ_RESOURCE_ADMITTED_CPU",
        f"CPU lane admitted for {request.batch} item(s) inside measured headroom",
        Placement.CPU,
        request.batch,
        requester,
    )
