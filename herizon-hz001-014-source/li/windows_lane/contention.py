"""HZ-040 -- the resource-contention matrix, as data.

The requirement is that desktop, IDE, tournament and voice workloads share one card and
the record shows *admission, receipts and observed degradation* for each, rather than a
prose claim that they coexist.  This module therefore produces a grid in which every
cell is filled with ``PASS|PARTIAL|FAIL|NOT_CHECKED`` plus a reason, and a missing or
blank cell is a *construction error* -- an empty cell must not survive into a report the
way an empty cell survived ``scripts/boundary_acceptance.sh``'s subject list.

Two things this module never does:

* it never measures hardware.  Admission comes from an injected callable, and the host
  record is a :class:`li.resources.admission.HostMeasurement` supplied by the caller, so
  the GPU is not touched here (no nvidia-smi, no daemon, no device read).
* it never invents a floor.  The §5.2 floor values and the reason code come from
  ``li/resources/admission.py`` -- :data:`CPU_MIN_CORES`, :data:`CPU_MIN_THREADS` and
  ``HZ_RESOURCE_CPU_FLOOR_BELOW_MINIMUM`` -- so there is one definition of the rule.

The floor is then asserted in two directions.  :class:`ContentionMatrix` refuses to be
constructed if any row shows a GPU placement granted on a host below the floor (an
illegal world cannot be tabulated), and :func:`audit_section_5_2_floor` reports, per
named profile, whether any GPU work was admitted at all.  "GPU absent" is declared a
normal profile: :data:`NORMAL_PROFILES` names it, and a capacity refusal on such a host
must carry ``failure_class == 'capacity'`` -- never ``'authority'`` -- because a machine
without a card is not a machine that denied you.

stdlib only; Python 3.10 and 3.12.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Mapping, Sequence

from li.hz.availability import AvailabilityState, NON_SUCCESS_STATES
from li.hz.receipt import ActionReceipt, VerificationOutcome
from li.hz.values import canonical_digest
from li.resources.admission import (
    CPU_MIN_CORES,
    CPU_MIN_THREADS,
    FAILURE_CLASS_AUTHORITY,
    FAILURE_CLASS_CAPACITY,
    TERMINAL_REASON_RESOURCE_CONTENTION,
    Admission,
    AdmissionRequest,
    HostMeasurement,
    Placement,
)

#: The workload rows.  Four physical-share claimants, per WINDOWS_SPEC "Voice and
#: presence" ("Measure voice and avatar overhead while actual local models generate").
CONTENTION_ROWS: tuple[str, ...] = ("desktop", "ide", "tournament", "voice")
ROW_SET: frozenset[str] = frozenset(CONTENTION_ROWS)

#: The evidence columns.
CONTENTION_COLUMNS: tuple[str, ...] = ("admission", "receipts", "degradation")
COLUMN_SET: frozenset[str] = frozenset(CONTENTION_COLUMNS)

PASS = "PASS"
PARTIAL = "PARTIAL"
FAIL = "FAIL"
NOT_CHECKED = "NOT_CHECKED"
CELL_VERDICTS: frozenset[str] = frozenset({PASS, PARTIAL, FAIL, NOT_CHECKED})

#: A matrix cell with no verdict is a construction error, never a blank in a report.
BLANK_CELL_REASON = "HZ_CONTENTION_BLANK_CELL"

#: Evidence kind for a grid built from declared profiles: it tabulates policy behaviour,
#: it does not certify the physical card.
EVIDENCE_KINDS: frozenset[str] = frozenset({"declared-profile", "measured-host", "installed-run"})

#: "GPU absent" is a supported configuration, not a fault.  WINDOWS_SPEC requires the
#: estate to keep working without the card; a host with no accelerator therefore gets
#: ordinary CPU/text admission and an explicit capacity refusal for GPU work.
GPU_ABSENT_IS_NORMAL_PROFILE = True
NORMAL_PROFILES: frozenset[str] = frozenset({"gpu_full", "gpu_absent", "cpu_min", "unmeasured"})

#: The §5.2 code, taken from the module that owns the rule.
CPU_FLOOR_CODE = "HZ_RESOURCE_CPU_FLOOR_BELOW_MINIMUM"

#: The only verification outcomes a receipt may show on a cell that calls itself PASS.
_SUCCESS_OUTCOMES: frozenset[str] = frozenset({VerificationOutcome.PASS.value})
_SOFT_OUTCOMES: frozenset[str] = frozenset(
    {
        VerificationOutcome.PARTIAL.value,
        VerificationOutcome.UNCERTAIN.value,
        VerificationOutcome.UNVERIFIED.value,
    }
)

CELL_CODE_BY_ADMISSION_STATE: dict[str, str] = {
    AvailabilityState.AVAILABLE.value: PASS,
    AvailabilityState.DEGRADED.value: PARTIAL,
    AvailabilityState.UNAVAILABLE.value: FAIL,
    AvailabilityState.NEEDS_SELECTION.value: FAIL,
    AvailabilityState.DISABLED.value: FAIL,
    AvailabilityState.DENIED.value: FAIL,
    AvailabilityState.NOT_CHECKED.value: NOT_CHECKED,
}


class ContentionMatrixError(ValueError):
    """The grid would be incomplete, blank, or describe an illegal world."""


class FloorViolation(ContentionMatrixError):
    """The §5.2 floor was broken by the injected source: refuse to tabulate it."""


def admission_cell_verdict_for_state(state: AvailabilityState) -> str:
    """The state -> verdict projection, exposed so a test can assert the table."""
    if not isinstance(state, AvailabilityState):
        raise TypeError("state must be an AvailabilityState")
    return CELL_CODE_BY_ADMISSION_STATE[state.value]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def below_cpu_min_floor(host: HostMeasurement) -> bool:
    """§5.2 CPU-min floor, using the thresholds ``li/resources/admission.py`` owns.

    An absent measurement is *not* below the floor -- it is unmeasured, and must yield
    NOT_CHECKED rather than a permission or a refusal.
    """
    if not host.measured:
        return False
    return (
        host.cpu_cores is None
        or host.cpu_threads is None
        or host.cpu_cores < CPU_MIN_CORES
        or host.cpu_threads < CPU_MIN_THREADS
    )


# --------------------------------------------------------------------------------------
# Declared host profiles
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class HostProfile:
    """A named, *declared* host record.  Naming it is not measuring it."""

    name: str
    host: HostMeasurement
    declares: str

    def __post_init__(self) -> None:
        if not isinstance(self.host, HostMeasurement):
            raise TypeError("host must be a li.resources.admission.HostMeasurement")
        if self.name not in NORMAL_PROFILES:
            raise ValueError(f"name must be one of {sorted(NORMAL_PROFILES)}")
        if not self.declares.strip():
            raise ValueError("declares must state what the profile assumes")
        if self.host.measured and self.host.instrument != f"declared-profile://{self.name}":
            raise ValueError(
                "a declared profile must name itself as its instrument, so no reader "
                "can mistake it for a measurement of this machine"
            )

    @property
    def below_floor(self) -> bool:
        return below_cpu_min_floor(self.host)

    @property
    def gpu_present(self) -> bool:
        return bool(self.host.devices)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "declares": self.declares,
            "measured": self.host.measured,
            "instrument": self.host.instrument,
            "below_cpu_min_floor": self.below_floor,
            "gpu_present": self.gpu_present,
            "devices": list(self.host.devices),
        }


def declared_profiles() -> tuple[HostProfile, ...]:
    """The four profiles the matrix is graded against.

    Numbers here are *declared* shapes for policy behaviour.  ``instrument`` carries the
    ``declared-profile://`` scheme precisely so a reader cannot promote a cell to
    physical acceptance without a real :class:`HostMeasurement`.
    """
    epoch = "2026-09-24T00:00:00+00:00"
    return (
        HostProfile(
            "gpu_full",
            HostMeasurement(
                measured=True, instrument="declared-profile://gpu_full", observed_at=epoch,
                cpu_cores=16, cpu_threads=24, free_ram_bytes=48 * 2**30,
                commit_available_bytes=64 * 2**30, free_disk_bytes=200 * 2**30,
                free_vram_bytes=10 * 2**30, gpu_temperature_c=52.0,
                devices=("cuda:0",),
            ),
            "one accelerator present, host at or above the §5.2 floor",
        ),
        HostProfile(
            "gpu_absent",
            HostMeasurement(
                measured=True, instrument="declared-profile://gpu_absent", observed_at=epoch,
                cpu_cores=16, cpu_threads=24, free_ram_bytes=48 * 2**30,
                commit_available_bytes=64 * 2**30, free_disk_bytes=200 * 2**30,
                free_vram_bytes=None, devices=(),
            ),
            "no accelerator at all: a normal configuration, not a failure",
        ),
        HostProfile(
            "cpu_min",
            HostMeasurement(
                measured=True, instrument="declared-profile://cpu_min", observed_at=epoch,
                cpu_cores=CPU_MIN_CORES - 1, cpu_threads=CPU_MIN_THREADS - 1,
                free_ram_bytes=8 * 2**30, commit_available_bytes=8 * 2**30,
                free_disk_bytes=20 * 2**30, free_vram_bytes=10 * 2**30,
                devices=("cuda:0",),
            ),
            f"below the §5.2 floor ({CPU_MIN_CORES} cores / {CPU_MIN_THREADS} threads) "
            "while an accelerator is physically present",
        ),
        HostProfile(
            "unmeasured",
            HostMeasurement.absent(instrument="declared-profile://unmeasured", observed_at=epoch),
            "no measurement was taken: every cell must read NOT_CHECKED",
        ),
    )


def profile_by_name(name: str) -> HostProfile:
    for candidate in declared_profiles():
        if candidate.name == name:
            return candidate
    raise KeyError(f"unknown host profile {name!r}")


# --------------------------------------------------------------------------------------
# Workloads and probes
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ContentionWorkload:
    """One row of the matrix: what the lane asks for, and what would satisfy it.

    ``gpu_optional`` is the row's own declaration, not the host's.  Voice and desktop are
    optional-by-design (WINDOWS_SPEC: "Show current task/result in text even when speech
    fails"); a tournament arm that cannot run without the card is not.
    """

    row: str
    request: AdmissionRequest
    gpu_optional: bool
    expected_units: int
    target_latency_ms: int

    def __post_init__(self) -> None:
        if self.row not in ROW_SET:
            raise ValueError(f"row must be one of {sorted(ROW_SET)}")
        if not isinstance(self.request, AdmissionRequest):
            raise TypeError("request must be an AdmissionRequest")
        if type(self.gpu_optional) is not bool:
            raise ValueError("gpu_optional must be bool")
        if isinstance(self.expected_units, bool) or not isinstance(self.expected_units, int) or self.expected_units < 0:
            raise ValueError("expected_units must be an int >= 0")
        if isinstance(self.target_latency_ms, bool) or not isinstance(self.target_latency_ms, int) or self.target_latency_ms < 1:
            raise ValueError("target_latency_ms must be an int >= 1")


@dataclass(frozen=True)
class ReceiptEvidence:
    """What the injected store says one row left behind."""

    dispatched: bool
    rows: tuple[ActionReceipt, ...]
    expected_units: int
    instrument: str

    def __post_init__(self) -> None:
        if type(self.dispatched) is not bool:
            raise ValueError("dispatched must be bool")
        if not isinstance(self.rows, tuple) or any(
            not isinstance(row, ActionReceipt) for row in self.rows
        ):
            raise ValueError("rows must be a tuple of ActionReceipt")
        if isinstance(self.expected_units, bool) or not isinstance(self.expected_units, int) or self.expected_units < 0:
            raise ValueError("expected_units must be an int >= 0")
        if not self.instrument.strip():
            raise ValueError("instrument must name the receipt store")


@dataclass(frozen=True)
class DegradationReading:
    """The observed cost of sharing the card, or the honest absence of one."""

    measured: bool
    observed_ms: int
    target_ms: int
    lost_units: int
    instrument: str

    def __post_init__(self) -> None:
        if type(self.measured) is not bool:
            raise ValueError("measured must be bool")
        for name in ("observed_ms", "target_ms", "lost_units"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative int")
        if self.measured is False and self.observed_ms != 0:
            raise ValueError(
                "an unmeasured reading may not carry an observed latency; use 0 and "
                "expect NOT_CHECKED"
            )
        if self.measured and self.target_ms < 1:
            raise ValueError("a measured reading needs a target")
        if not self.instrument.strip():
            raise ValueError("instrument must name the latency probe")


AdmitFn = Callable[[AdmissionRequest], Admission]
ReceiptsFn = Callable[[ContentionWorkload, Admission], ReceiptEvidence]
DegradationFn = Callable[[ContentionWorkload, Admission], DegradationReading | None]


@dataclass(frozen=True)
class ContentionProbes:
    """The injected sources.  ``None`` means 'no instrument', which reads NOT_CHECKED."""

    admit: AdmitFn
    receipts: ReceiptsFn | None = None
    degradation: DegradationFn | None = None

    def __post_init__(self) -> None:
        if not callable(self.admit):
            raise TypeError("admit must be a callable admission source")
        for name in ("receipts", "degradation"):
            value = getattr(self, name)
            if value is not None and not callable(value):
                raise TypeError(f"{name} must be callable or None")


# --------------------------------------------------------------------------------------
# Cells
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Cell:
    row: str
    column: str
    verdict: str
    reason: str
    evidence_ref: str

    def __post_init__(self) -> None:
        if self.row not in ROW_SET:
            raise ContentionMatrixError(f"{BLANK_CELL_REASON}: unknown row {self.row!r}")
        if self.column not in COLUMN_SET:
            raise ContentionMatrixError(f"{BLANK_CELL_REASON}: unknown column {self.column!r}")
        if self.verdict is None or not str(self.verdict).strip():
            raise ContentionMatrixError(
                f"{BLANK_CELL_REASON}: cell ({self.row}, {self.column}) has no verdict; "
                "a blank cell is a construction error"
            )
        if self.verdict not in CELL_VERDICTS:
            raise ContentionMatrixError(
                f"{BLANK_CELL_REASON}: cell ({self.row}, {self.column}) verdict "
                f"{self.verdict!r} is not one of {sorted(CELL_VERDICTS)}"
            )
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ContentionMatrixError(
                f"{BLANK_CELL_REASON}: cell ({self.row}, {self.column}) has no reason"
            )
        if not self.evidence_ref.strip():
            raise ContentionMatrixError(
                f"{BLANK_CELL_REASON}: cell ({self.row}, {self.column}) names no evidence"
            )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "row": self.row,
            "column": self.column,
            "verdict": self.verdict,
            "reason": self.reason,
            "evidence_ref": self.evidence_ref,
        }


def _admission_cell(workload: ContentionWorkload, admission: Admission) -> Cell:
    if not isinstance(admission, Admission):
        raise ContentionMatrixError(
            f"{BLANK_CELL_REASON}: the injected admission source returned "
            f"{type(admission).__name__}, not an Admission"
        )
    reason = f"{admission.code}: {admission.reason}"
    ref = "admission://" + admission.decision_digest.split(":", 1)[1]
    if admission.state is AvailabilityState.AVAILABLE:
        verdict = PASS
    elif admission.state is AvailabilityState.DEGRADED:
        verdict = PARTIAL
    elif admission.state is AvailabilityState.NOT_CHECKED:
        verdict = NOT_CHECKED
    elif admission.failure_class == FAILURE_CLASS_AUTHORITY:
        # An authority refusal is not "the card was busy"; the row is denied on scope.
        verdict = FAIL
    elif admission.state in (
        AvailabilityState.UNAVAILABLE,
        AvailabilityState.DISABLED,
        AvailabilityState.NEEDS_SELECTION,
    ):
        # A capacity refusal on a row that declared the GPU optional is a degraded row,
        # not a failed one: WINDOWS_SPEC requires the estate to keep working without the
        # card, and "GPU absent" is a normal profile.  It is not a PASS either -- the
        # row was handed no placement, and saying so is the point of the cell.
        verdict = PARTIAL if workload.gpu_optional else FAIL
    else:
        verdict = FAIL
    return Cell(row=workload.row, column="admission", verdict=verdict, reason=reason, evidence_ref=ref)


def _receipts_cell(
    workload: ContentionWorkload, admission: Admission, evidence: ReceiptEvidence | None
) -> Cell:
    ref = "receipts://" + (evidence.instrument if evidence else "uninstrumented")
    if evidence is None:
        return Cell(
            row=workload.row, column="receipts", verdict=NOT_CHECKED,
            reason="no receipt source was injected; the row's durable evidence is unobserved",
            evidence_ref=ref,
        )
    if not evidence.dispatched:
        return Cell(
            row=workload.row, column="receipts", verdict=NOT_CHECKED,
            reason=(
                "the row was never dispatched (admission "
                f"{admission.state.value}), so there is no receipt to grade; an "
                "unexecuted row is NOT_CHECKED, not a clean refusal"
            ),
            evidence_ref=ref,
        )
    outcomes = tuple(row.verification.value for row in evidence.rows)
    if len(evidence.rows) != evidence.expected_units:
        return Cell(
            row=workload.row, column="receipts", verdict=FAIL,
            reason=(
                f"{len(evidence.rows)} receipt(s) for {evidence.expected_units} expected "
                "unit(s): a contended row must not silently drop or duplicate units"
            ),
            evidence_ref=ref,
        )
    if VerificationOutcome.FAIL.value in outcomes:
        return Cell(
            row=workload.row, column="receipts", verdict=FAIL,
            reason=f"at least one receipt reports {VerificationOutcome.FAIL.value}",
            evidence_ref=ref,
        )
    if any(outcome in _SOFT_OUTCOMES for outcome in outcomes):
        return Cell(
            row=workload.row, column="receipts", verdict=PARTIAL,
            reason=(
                "receipts exist but report "
                f"{sorted(set(outcomes) - _SUCCESS_OUTCOMES)}; contention must not be "
                "recorded as verification"
            ),
            evidence_ref=ref,
        )
    return Cell(
        row=workload.row, column="receipts", verdict=PASS,
        reason=f"{len(evidence.rows)} receipt(s) covering {evidence.expected_units} unit(s)",
        evidence_ref=ref,
    )


def _degradation_cell(
    workload: ContentionWorkload, admission: Admission, reading: DegradationReading | None
) -> Cell:
    ref = "degradation://" + (reading.instrument if reading else "uninstrumented")
    if reading is None or reading.measured is False:
        return Cell(
            row=workload.row, column="degradation", verdict=NOT_CHECKED,
            reason=(
                "no latency instrument reported for this row; observed degradation is "
                "unmeasured and stays NOT_CHECKED"
            ),
            evidence_ref=ref,
        )
    if reading.lost_units > 0:
        return Cell(
            row=workload.row, column="degradation", verdict=FAIL,
            reason=f"{reading.lost_units} unit(s) were lost while sharing the card",
            evidence_ref=ref,
        )
    if reading.observed_ms > 2 * workload.target_latency_ms:
        return Cell(
            row=workload.row, column="degradation", verdict=FAIL,
            reason=(
                f"{reading.observed_ms} ms observed against a {workload.target_latency_ms} ms "
                "target, more than double: the row degraded past tolerance"
            ),
            evidence_ref=ref,
        )
    if reading.observed_ms > workload.target_latency_ms:
        return Cell(
            row=workload.row, column="degradation", verdict=PARTIAL,
            reason=(
                f"{reading.observed_ms} ms observed against a {workload.target_latency_ms} ms "
                "target: degraded but bounded"
            ),
            evidence_ref=ref,
        )
    return Cell(
        row=workload.row,
        column="degradation",
        verdict=PASS,
        reason=(
            f"{reading.observed_ms} ms within the {workload.target_latency_ms} ms target "
            f"at admission {admission.state.value}"
        ),
        evidence_ref=ref,
    )


# --------------------------------------------------------------------------------------
# Matrix
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ContentionMatrix:
    """The HZ-040 record: rows x columns, every cell filled or the build fails."""

    profile: HostProfile
    evidence_kind: str
    cells: tuple[Cell, ...]
    admissions: Mapping[str, Admission]
    workloads: Mapping[str, ContentionWorkload]
    built_at: str

    def __post_init__(self) -> None:
        if not isinstance(self.profile, HostProfile):
            raise TypeError("profile must be a HostProfile")
        if self.evidence_kind not in EVIDENCE_KINDS:
            raise ValueError(f"evidence_kind must be one of {sorted(EVIDENCE_KINDS)}")
        if set(self.admissions) != ROW_SET or set(self.workloads) != ROW_SET:
            raise ContentionMatrixError(
                f"{BLANK_CELL_REASON}: admissions/workloads must name exactly "
                f"{sorted(ROW_SET)}"
            )
        seen: set[tuple[str, str]] = set()
        for cell in self.cells:
            if not isinstance(cell, Cell):
                raise ContentionMatrixError(f"{BLANK_CELL_REASON}: non-Cell entry in the grid")
            key = (cell.row, cell.column)
            if key in seen:
                raise ContentionMatrixError(f"duplicate cell {key} in the grid")
            seen.add(key)
        expected = {(row, column) for row in CONTENTION_ROWS for column in CONTENTION_COLUMNS}
        missing = sorted(expected - seen)
        if missing:
            raise ContentionMatrixError(
                f"{BLANK_CELL_REASON}: {len(missing)} cell(s) were never filled: {missing}"
            )
        extra = sorted(seen - expected)
        if extra:
            raise ContentionMatrixError(f"cells outside the declared axes: {extra}")
        # §5.2, enforced at construction: an illegal world cannot be tabulated.
        if self.profile.below_floor:
            offenders = sorted(
                row
                for row, admission in self.admissions.items()
                if admission.placement is Placement.GPU
            )
            if offenders:
                raise FloorViolation(
                    f"HZ_RESOURCE_SECTION_5_2_FLOOR_BROKEN: host is below the "
                    f"{CPU_MIN_CORES}-core/{CPU_MIN_THREADS}-thread floor yet GPU work was "
                    f"admitted for {offenders}; the floor admits no GPU at all"
                )
        # "GPU absent is a normal profile": on such a host a GPU-needing row must be
        # refused for capacity, never dressed up as an authority denial.
        if self.profile.host.measured and not self.profile.gpu_present:
            for row, admission in self.admissions.items():
                if self.workloads[row].request.needs_gpu and (
                    admission.state.value in NON_SUCCESS_STATES
                ):
                    if admission.failure_class == FAILURE_CLASS_AUTHORITY:
                        raise FloorViolation(
                            f"HZ_RESOURCE_GPU_ABSENT_AS_AUTHORITY_FAILURE: row {row} was "
                            "refused as an authority problem on a host that simply has "
                            "no accelerator"
                        )

    # ---- reads ------------------------------------------------------------
    def cell(self, row: str, column: str) -> Cell:
        for candidate in self.cells:
            if candidate.row == row and candidate.column == column:
                return candidate
        raise ContentionMatrixError(f"{BLANK_CELL_REASON}: no cell for ({row}, {column})")

    def row_cells(self, row: str) -> tuple[Cell, ...]:
        return tuple(self.cell(row, column) for column in CONTENTION_COLUMNS)

    def column_cells(self, column: str) -> tuple[Cell, ...]:
        return tuple(self.cell(row, column) for row in CONTENTION_ROWS)

    def verdict_counts(self) -> dict[str, int]:
        counts = {verdict: 0 for verdict in sorted(CELL_VERDICTS)}
        for cell in self.cells:
            counts[cell.verdict] += 1
        return counts

    def column_summary(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for column in CONTENTION_COLUMNS:
            counts = {verdict: 0 for verdict in sorted(CELL_VERDICTS)}
            for cell in self.column_cells(column):
                counts[cell.verdict] += 1
            out[column] = counts
        return out

    @property
    def physical_acceptance(self) -> str:
        """A matrix over declared profiles can never certify the card.

        This is the honest ceiling for HZ-040 without a measured host: the grid shows
        what the admission policy does, not what the hardware did.
        """
        return PASS if self.evidence_kind == "measured-host" else NOT_CHECKED

    @property
    def matrix_digest(self) -> str:
        return canonical_digest(
            {
                "profile": self.profile.name,
                "evidence_kind": self.evidence_kind,
                "cells": [cell.to_public_dict() for cell in self.cells],
            }
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "requirement": "HZ-040 resource contention matrix",
            "profile": self.profile.to_public_dict(),
            "evidence_kind": self.evidence_kind,
            "rows": list(CONTENTION_ROWS),
            "columns": list(CONTENTION_COLUMNS),
            "cells": [cell.to_public_dict() for cell in self.cells],
            "verdict_counts": self.verdict_counts(),
            "column_summary": self.column_summary(),
            "physical_acceptance": self.physical_acceptance,
            "admissions": {
                row: admission.to_public_dict()
                for row, admission in sorted(self.admissions.items())
            },
            "section_5_2_floor": {
                "cpu_min_cores": CPU_MIN_CORES,
                "cpu_min_threads": CPU_MIN_THREADS,
                "host_below_floor": self.profile.below_floor,
                "gpu_admitted_workloads": self.gpu_admitted_rows(),
                "gpu_absent_is_normal_profile": GPU_ABSENT_IS_NORMAL_PROFILE,
            },
            "built_at": self.built_at,
        }

    def gpu_admitted_rows(self) -> list[str]:
        return sorted(
            row
            for row, admission in self.admissions.items()
            if admission.placement is Placement.GPU
        )

    def render(self) -> str:
        width = max(len(row) for row in CONTENTION_ROWS)
        lines = [
            f"HZ-040 contention matrix (profile={self.profile.name}, "
            f"evidence={self.evidence_kind}, physical={self.physical_acceptance})",
            f"  {'row':<{width}}  " + "  ".join(f"{column:<11}" for column in CONTENTION_COLUMNS),
        ]
        for row in CONTENTION_ROWS:
            cells = self.row_cells(row)
            lines.append(
                f"  {row:<{width}}  " + "  ".join(f"{cell.verdict:<11}" for cell in cells)
            )
        return "\n".join(lines)


def build_contention_matrix(
    workloads: Sequence[ContentionWorkload],
    probes: ContentionProbes,
    *,
    profile: HostProfile,
    evidence_kind: str = "declared-profile",
    built_at: str | None = None,
) -> ContentionMatrix:
    """Grade every (row, column) from the injected sources.  Nothing is measured here."""
    if not workloads:
        raise ContentionMatrixError("at least one workload must be declared")
    if not isinstance(probes, ContentionProbes):
        raise TypeError("probes must be a ContentionProbes")
    if not isinstance(profile, HostProfile):
        raise TypeError("profile must be a HostProfile")
    rows = [workload.row for workload in workloads]
    for workload in workloads:
        if not isinstance(workload, ContentionWorkload):
            raise ContentionMatrixError(f"{BLANK_CELL_REASON}: non-ContentionWorkload entry")
    if len(rows) != len(set(rows)):
        raise ContentionMatrixError("duplicate workload row in one matrix")
    if set(rows) != ROW_SET:
        raise ContentionMatrixError(
            "the matrix must cover exactly the declared rows; missing "
            f"{sorted(ROW_SET - set(rows))}, unexpected {sorted(set(rows) - ROW_SET)}"
        )
    admissions: dict[str, Admission] = {}
    cells: list[Cell] = []
    by_row = {workload.row: workload for workload in workloads}
    for row in CONTENTION_ROWS:
        workload = by_row[row]
        admission = probes.admit(workload.request)
        if not isinstance(admission, Admission):
            raise ContentionMatrixError(
                f"{BLANK_CELL_REASON}: admission source returned "
                f"{type(admission).__name__} for row {row}"
            )
        if admission.request_digest != workload.request.request_digest:
            raise ContentionMatrixError(
                f"HZ_CONTENTION_ADMISSION_ATTRIBUTION: row {row}'s admission is bound to "
                "a different request digest than the row declared"
            )
        admissions[row] = admission
        receipts = probes.receipts(workload, admission) if probes.receipts is not None else None
        degradation = (
            probes.degradation(workload, admission) if probes.degradation is not None else None
        )
        cells.append(_admission_cell(workload, admission))
        cells.append(_receipts_cell(workload, admission, receipts))
        cells.append(_degradation_cell(workload, admission, degradation))
    return ContentionMatrix(
        profile=profile,
        evidence_kind=evidence_kind,
        cells=tuple(cells),
        admissions=admissions,
        workloads=by_row,
        built_at=built_at or utc_now_iso(),
    )


# --------------------------------------------------------------------------------------
# The §5.2 floor audit, reported separately from the grid
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class FloorAudit:
    """Per-profile answer to 'did the floor admit any GPU at all', with the receipts."""

    profile: str
    below_floor: bool
    gpu_present: bool
    measured: bool
    gpu_admitted: int
    gpu_refused: int
    refusal_codes: tuple[str, ...]
    authority_refusals: tuple[str, ...]
    floor_respected: bool
    normal_profile: bool

    def to_public_dict(self) -> dict[str, object]:
        return {
            "profile": self.profile,
            "below_cpu_min_floor": self.below_floor,
            "gpu_present": self.gpu_present,
            "measured": self.measured,
            "gpu_admitted": self.gpu_admitted,
            "gpu_refused": self.gpu_refused,
            "refusal_codes": list(self.refusal_codes),
            "authority_refusals": list(self.authority_refusals),
            "floor_respected": self.floor_respected,
            "normal_profile": self.normal_profile,
        }


def audit_section_5_2_floor(
    profile: HostProfile,
    admit: AdmitFn,
    gpu_requests: Sequence[AdmissionRequest],
) -> FloorAudit:
    """Ask the injected source for GPU work at a named profile and record what came back.

    On a host below the floor the answer must be a refusal for *every* request: no
    placement, no granted batch.  A single GPU placement here is not a FAIL row, it is a
    violation, and it raises.
    """
    if not isinstance(profile, HostProfile):
        raise TypeError("profile must be a HostProfile")
    if not callable(admit):
        raise TypeError("admit must be callable")
    if not gpu_requests:
        raise ValueError("at least one GPU-needing request must be audited")
    admitted = 0
    refused = 0
    codes: list[str] = []
    authority: list[str] = []
    for request in gpu_requests:
        if not isinstance(request, AdmissionRequest):
            raise TypeError("every audited request must be an AdmissionRequest")
        if not request.needs_gpu:
            raise ValueError("the floor audit is only for GPU-needing requests")
        admission = admit(request)
        if not isinstance(admission, Admission):
            raise ContentionMatrixError(
                f"{BLANK_CELL_REASON}: admission source returned "
                f"{type(admission).__name__}"
            )
        if admission.placement is Placement.GPU or admission.allowed:
            admitted += 1
            if profile.below_floor:
                raise FloorViolation(
                    "HZ_RESOURCE_SECTION_5_2_FLOOR_BROKEN: the §5.2 CPU-min floor admits "
                    f"no GPU at all, yet {admission.placement.value} was granted with code "
                    f"{admission.code}"
                )
        else:
            refused += 1
            codes.append(admission.code)
            if admission.failure_class == FAILURE_CLASS_AUTHORITY:
                authority.append(admission.code)
    return FloorAudit(
        profile=profile.name,
        below_floor=profile.below_floor,
        gpu_present=profile.gpu_present,
        measured=bool(profile.host.measured),
        gpu_admitted=admitted,
        gpu_refused=refused,
        refusal_codes=tuple(sorted(set(codes))),
        authority_refusals=tuple(sorted(set(authority))),
        floor_respected=admitted == 0 if profile.below_floor else True,
        normal_profile=profile.name in NORMAL_PROFILES,
    )


def gpu_requests_for(rows: Sequence[str] = ROW_SET) -> tuple[AdmissionRequest, ...]:
    """One representative GPU-needing request per row, for the floor audit.

    Sizes are declared asks, not measurements; the point of the audit is the shape of
    the answer, not its magnitude.
    """
    unknown = sorted(set(rows) - ROW_SET)
    if unknown:
        raise ValueError(f"unknown rows {unknown}")
    out: list[AdmissionRequest] = []
    for row in rows:
        out.append(
            AdmissionRequest(
                cpu_threads=4,
                ram_bytes=2 * 2**30,
                vram_bytes=4 * 2**30,
                disk_bytes=2**30,
                transfer_bytes=2**20,
                batch=1,
                task_id=f"hz040-{row}",
            )
        )
    return tuple(out)


def hz040_gate(matrix: ContentionMatrix, audits: Sequence[FloorAudit]) -> dict[str, object]:
    """The post-condition of HZ-040, as data rather than as a colour."""
    counts = matrix.verdict_counts()
    blank = [
        cell for cell in matrix.cells if cell.verdict not in CELL_VERDICTS
    ]
    floor_ok = all(audit.floor_respected for audit in audits)
    return {
        "requirement": "HZ-040",
        "cells_filled": len(matrix.cells),
        "cells_expected": len(CONTENTION_ROWS) * len(CONTENTION_COLUMNS),
        "blank_cells": len(blank),
        "verdict_counts": counts,
        "physical_acceptance": matrix.physical_acceptance,
        "section_5_2_floor_respected": floor_ok,
        "cpu_min_profile_admits_no_gpu": all(
            audit.gpu_admitted == 0 for audit in audits if audit.below_floor
        ),
        "gpu_absent_is_normal_profile": GPU_ABSENT_IS_NORMAL_PROFILE,
        "gpu_absent_authority_refusals": sorted(
            code
            for audit in audits
            if not audit.gpu_present
            for code in audit.authority_refusals
        ),
        "exit_status": 0 if (counts[FAIL] == 0 and counts[NOT_CHECKED] == 0 and floor_ok) else 1,
        "honesty_note": (
            "cells grade an injected admission source against declared profiles; no "
            "GPU, daemon or device was touched by this lane"
        ),
    }


__all__ = [
    "BLANK_CELL_REASON",
    "CELL_VERDICTS",
    "CONTENTION_COLUMNS",
    "CONTENTION_ROWS",
    "CPU_FLOOR_CODE",
    "CPU_MIN_CORES",
    "CPU_MIN_THREADS",
    "Cell",
    "ContentionMatrix",
    "ContentionMatrixError",
    "ContentionProbes",
    "ContentionWorkload",
    "DegradationReading",
    "FAIL",
    "FloorAudit",
    "FloorViolation",
    "GPU_ABSENT_IS_NORMAL_PROFILE",
    "HostProfile",
    "NORMAL_PROFILES",
    "NOT_CHECKED",
    "PARTIAL",
    "PASS",
    "ReceiptEvidence",
    "TERMINAL_REASON_RESOURCE_CONTENTION",
    "admission_cell_verdict_for_state",
    "audit_section_5_2_floor",
    "below_cpu_min_floor",
    "build_contention_matrix",
    "declared_profiles",
    "gpu_requests_for",
    "hz040_gate",
    "profile_by_name",
]
