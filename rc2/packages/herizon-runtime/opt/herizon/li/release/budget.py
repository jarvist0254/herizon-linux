"""Resource-profile model and the *combined* budget — HZ-073.

``docs/portfolio/LINUX_SPEC.md`` "Hardware profiles and resources" states the requirement
in one sentence:

    Define CPU-only minimum and qualified GPU profiles from measurement rather than
    nominal model parameter count.  Budget compositor, speech, model weights/KV, tool
    work, RAM and disk together.

"Together" is the whole point, and it is the failure mode this module exists to prevent.
Four separately plausible numbers (compositor, speech, models, tool work) are not a
budget; the release asks for the one figure the machine has to hold **at the same time**,
because that is the figure that either fits a declared profile or does not.

Three refusals are enforced in the data model, not in prose:

* **Missing input is NOT_CHECKED, never zero.**  :func:`together_total` produces no total
  when a required component is absent, carries an unknown figure, or was measured in
  isolation.  A component that "probably costs nothing" is exactly the silent omission
  that makes a budget look satisfied — and the sum of individual peaks is not the peak of
  the whole, which is why an isolated figure refuses rather than rounds.
* **A no-GPU profile admits no GPU work.**  The §5.2 floor is encoded twice: ``cpu-min``
  cannot be built with ``gpu_required=True`` or a non-zero VRAM figure, and a combined
  total that needs VRAM is not checked against it at all.  Being below the CPU floor is
  not answered by quietly offering the accelerator instead.
* **A total is ``MEASURED`` only when every part is measured and concurrent.**  Summing
  declared figures yields a declared total.  A profile cannot inherit a "measured" label
  by arithmetic, which is how nominal specs become advertised fit.

Scope split, so this is not a second implementation of anything: runtime admission against
a *live* host belongs to HZ-065 (:mod:`li.resources.admission`, whose measured-or-
``NOT_CHECKED`` rule this mirrors deliberately) and the receipt adapter to
:mod:`li.resources.pyre`.  This module owns the **declared release profile** and the
combined figure HZ-073 documents.  The §5.2 CPU floor is imported from HZ-065 rather than
restated, and :data:`CPU_FLOOR_SOURCE` records which module actually supplied it so a
fallback is visible instead of silent.

stdlib only; Python 3.10 and 3.12.  Nothing here measures a device, launches a model or
runs a probe.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Mapping

__all__ = [
    "CPU_FLOOR_CORES",
    "CPU_FLOOR_SOURCE",
    "CPU_FLOOR_THREADS",
    "CPU_MIN",
    "COMPONENT_ORDER",
    "GPU_QUALIFIED",
    "NOT_CHECKED",
    "PROFILES",
    "PROFILES_BY_NAME",
    "REQUIRED_COMPONENTS",
    "ComponentBudget",
    "Figure",
    "ProfileBasis",
    "ResourceProfile",
    "TogetherTotal",
    "profile_floor_refusals",
    "together_total",
]

#: The one verdict this module reaches by refusing to do arithmetic.
NOT_CHECKED = "NOT_CHECKED"

try:  # the §5.2 floor is HZ-065's, so it is imported, not copied
    from li.resources.admission import CPU_MIN_CORES as _FLOOR_CORES
    from li.resources.admission import CPU_MIN_THREADS as _FLOOR_THREADS

    CPU_FLOOR_CORES = int(_FLOOR_CORES)
    CPU_FLOOR_THREADS = int(_FLOOR_THREADS)
    CPU_FLOOR_SOURCE = "li.resources.admission"
except Exception:  # noqa: BLE001 - a sibling lane may be absent; the floor is not optional
    CPU_FLOOR_CORES = 4
    CPU_FLOOR_THREADS = 8
    CPU_FLOOR_SOURCE = "local literal (li.resources.admission unavailable)"

#: The four components the requirement names.  A total without one of them is not the
#: figure HZ-073 asks for, so it is not produced.
REQUIRED_COMPONENTS: tuple[str, ...] = (
    "compositor",
    "speech",
    "models",
    "tools",
)
COMPONENT_ORDER: tuple[str, ...] = REQUIRED_COMPONENTS

CPU_MIN_NAME = "cpu-min"
GPU_QUALIFIED_NAME = "gpu-qualified"


class ProfileBasis(str, Enum):
    """Where a profile's numbers came from.

    ``HOST_FACT`` figures were read off this machine with the commands recorded in
    ``docs/verification/2026-09-24-hz073-resource-measurement.md``.  ``DECLARED`` figures
    are a target the project chose.  The two are never merged into one label, and a
    profile is never called measured just because a machine exists.
    """

    HOST_FACT = "HOST_FACT"
    DECLARED = "DECLARED"
    NOT_CHECKED = "NOT_CHECKED"


class Figure(str, Enum):
    """How one component number was obtained."""

    MEASURED = "MEASURED"
    DECLARED = "DECLARED"
    NOT_CHECKED = "NOT_CHECKED"


@dataclass(frozen=True)
class ResourceProfile:
    """One declared hardware profile.

    VRAM is ``0.0`` exactly when the profile admits no GPU.  That is an invariant, not a
    convention: ``cpu-min`` with a non-zero VRAM figure, or with ``gpu_required`` true,
    contradicts the §5.2 floor and is rejected at construction.
    """

    name: str
    cpu_cores: int
    ram_gb: float
    vram_gb: float
    disk_gb: float
    gpu_required: bool
    basis: ProfileBasis = ProfileBasis.DECLARED
    cpu_threads: int | None = None
    evidence: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("profile name is required")
        if isinstance(self.cpu_cores, bool) or not isinstance(self.cpu_cores, int):
            raise ValueError("cpu_cores must be an int core count")
        if self.cpu_cores < 1:
            raise ValueError("cpu_cores must be at least 1")
        if self.cpu_threads is not None:
            if isinstance(self.cpu_threads, bool) or not isinstance(self.cpu_threads, int):
                raise ValueError("cpu_threads must be None or an int")
            if self.cpu_threads < self.cpu_cores:
                raise ValueError("cpu_threads cannot be below the physical core count")
        for field_name in ("ram_gb", "vram_gb", "disk_gb"):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{field_name} must be a number of gibibytes")
            if value != value or value < 0:  # NaN or negative
                raise ValueError(f"{field_name} must be a non-negative finite number")
        if type(self.gpu_required) is not bool:
            raise ValueError("gpu_required must be bool")
        if not isinstance(self.basis, ProfileBasis):
            raise ValueError("basis must be a ProfileBasis")
        # The §5.2 floor, as data.
        if self.gpu_required is False and self.vram_gb > 0:
            raise ValueError(
                f"profile {self.name!r} admits no GPU but declares {self.vram_gb} GiB of "
                "VRAM; a no-GPU profile carries zero VRAM (ARCHITECTURE §5.2 floor)"
            )
        if self.gpu_required is True and self.vram_gb <= 0:
            raise ValueError(
                f"profile {self.name!r} requires a GPU but declares no VRAM; name the "
                "memory the accelerator actually has"
            )
        if self.name == CPU_MIN_NAME and self.gpu_required:
            raise ValueError("cpu-min admits NO GPU (ARCHITECTURE §5.2)")
        if self.name == CPU_MIN_NAME and (
            self.cpu_cores < CPU_FLOOR_CORES
            or (self.cpu_threads is not None and self.cpu_threads < CPU_FLOOR_THREADS)
        ):
            raise ValueError(
                f"cpu-min is declared at the §5.2 floor of {CPU_FLOOR_CORES} cores / "
                f"{CPU_FLOOR_THREADS} threads, not below it"
            )
        if self.basis is ProfileBasis.HOST_FACT and not self.evidence.strip():
            raise ValueError("a HOST_FACT profile must name the command that produced it")
        object.__setattr__(self, "name", self.name.strip())

    @property
    def admits_gpu(self) -> bool:
        return bool(self.gpu_required) and self.vram_gb > 0

    @property
    def is_measured(self) -> bool:
        """A host fact measures *a* machine, which is not the same as a component budget."""
        return self.basis is ProfileBasis.HOST_FACT

    def shortfall(self, total: "TogetherTotal") -> tuple[str, ...]:
        """Which axes the combined figure does not fit, by name.

        ``()`` is returned only for a total that fits.  A ``NOT_CHECKED`` total returns
        ``("not_checked",)`` rather than an empty tuple: nothing was proven, and "no
        shortfall" would read as a pass.
        """
        if total.status == NOT_CHECKED:
            return ("not_checked",)
        rows: list[str] = []
        if not self.admits_gpu and total.vram_gb > 0:
            # Unreachable through together_total(), which refuses first; belt and braces.
            rows.append("gpu_required_by_workload_but_profile_admits_no_gpu")
        for axis, capacity in (
            ("ram_gb", self.ram_gb),
            ("vram_gb", self.vram_gb),
            ("disk_gb", self.disk_gb),
        ):
            value = getattr(total, axis)
            if value is not None and value > capacity:
                rows.append(axis)
        if total.cpu_cores_needed > self.cpu_cores:
            rows.append("cpu_cores")
        return tuple(rows)

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "cpu_cores": self.cpu_cores,
            "cpu_threads": self.cpu_threads,
            "ram_gb": self.ram_gb,
            "vram_gb": self.vram_gb,
            "disk_gb": self.disk_gb,
            "gpu_required": self.gpu_required,
            "admits_gpu": self.admits_gpu,
            "basis": self.basis.value,
            "evidence": self.evidence,
        }


#: The explicit low-resource profile ``LINUX_SPEC.md`` requires ("Provide an explicit
#: low-resource profile").  Numbers are DECLARED targets sitting at the §5.2 CPU floor,
#: not a measurement: this lane has not installed Herizon OS on a CPU-only machine, so
#: what the four components actually cost there is NOT_CHECKED.
CPU_MIN = ResourceProfile(
    name=CPU_MIN_NAME,
    cpu_cores=CPU_FLOOR_CORES,
    ram_gb=16.0,
    vram_gb=0.0,
    disk_gb=60.0,
    gpu_required=False,
    basis=ProfileBasis.DECLARED,
    cpu_threads=CPU_FLOOR_THREADS,
    evidence=(
        "declared target at the ARCHITECTURE §5.2 floor; no CPU-only install has been "
        "measured, so the component budgets for this profile are NOT_CHECKED (see "
        "docs/verification/2026-09-24-hz073-resource-measurement.md)"
    ),
)

#: The qualified-GPU profile, anchored on the RTX 5070 Ti host this estate actually has.
#: The *host* numbers are measurements recorded in the HZ-073 verification document; what
#: is still not measured is the per-component budget, so this profile declares hardware
#: and does not declare fitness.
GPU_QUALIFIED = ResourceProfile(
    name=GPU_QUALIFIED_NAME,
    cpu_cores=8,
    ram_gb=64.0,
    vram_gb=16.0,
    disk_gb=120.0,
    gpu_required=True,
    basis=ProfileBasis.DECLARED,
    cpu_threads=16,
    evidence=(
        "host facts in docs/verification/2026-09-24-hz073-resource-measurement.md "
        "(nvidia-smi, Win32_Processor, Win32_ComputerSystem, Win32_LogicalDisk); the "
        "ram/disk floors are declarations rounded down from that host, and no concurrent "
        "compositor+speech+models+tools peak has been observed on it"
    ),
)

PROFILES: tuple[ResourceProfile, ...] = (CPU_MIN, GPU_QUALIFIED)
PROFILES_BY_NAME: Mapping[str, ResourceProfile] = {profile.name: profile for profile in PROFILES}


def profile_floor_refusals(profile: ResourceProfile) -> tuple[str, ...]:
    """Every way ``profile`` would break the §5.2 floor, as reason codes.

    Empty means the profile is internally consistent — which says nothing about whether
    any workload fits it.
    """
    rows: list[str] = []
    if profile.name == CPU_MIN_NAME and profile.admits_gpu:
        rows.append("cpu_min_admits_no_gpu")
    if not profile.gpu_required and profile.vram_gb > 0:
        rows.append("no_gpu_profile_declares_vram")
    if profile.gpu_required and profile.vram_gb <= 0:
        rows.append("gpu_profile_without_vram")
    if profile.cpu_cores < CPU_FLOOR_CORES:
        rows.append("below_cpu_floor")
    if profile.cpu_threads is not None and profile.cpu_threads < CPU_FLOOR_THREADS:
        rows.append("below_thread_floor")
    return tuple(rows)


@dataclass(frozen=True)
class ComponentBudget:
    """One component's concurrent peak, with the honest label on how it was obtained.

    ``ram_gb``/``vram_gb``/``disk_gb``/``cpu_cores`` are ``None`` when the figure is
    unknown.  Unknown is **not** zero: keeping the entry while leaving a number out makes
    the combined total unproducible, which is the point.
    """

    component: str
    ram_gb: float | None
    vram_gb: float | None
    disk_gb: float | None
    figure: Figure = Figure.NOT_CHECKED
    cpu_cores: int | None = None
    concurrent: bool = True
    isolated: bool = False
    evidence: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.component, str) or not self.component.strip():
            raise ValueError(
                "component must name one of " + ", ".join(REQUIRED_COMPONENTS)
            )
        if self.component not in REQUIRED_COMPONENTS:
            raise ValueError(
                f"unknown component {self.component!r}; the combined figure is "
                + " + ".join(REQUIRED_COMPONENTS)
                + " and nothing else"
            )
        for field_name in ("ram_gb", "vram_gb", "disk_gb"):
            value = getattr(self, field_name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{field_name} must be a number or None (unknown)")
            if value != value or value < 0:
                raise ValueError(f"{field_name} must be non-negative")
        if self.cpu_cores is not None:
            if isinstance(self.cpu_cores, bool) or not isinstance(self.cpu_cores, int):
                raise ValueError("cpu_cores must be an int or None (unknown)")
            if self.cpu_cores < 0:
                raise ValueError("cpu_cores must be non-negative")
        if not isinstance(self.figure, Figure):
            raise ValueError("figure must be a Figure")
        if type(self.concurrent) is not bool or type(self.isolated) is not bool:
            raise ValueError("concurrent/isolated must be bool")
        if self.figure is Figure.MEASURED:
            if not self.evidence.strip():
                raise ValueError(
                    "a MEASURED component must name the measurement that produced it"
                )
            if self.isolated:
                raise ValueError(
                    "a component measured in isolation may not carry a MEASURED figure "
                    "into a concurrent total; that is the peak-in-isolation trap"
                )
        if self.isolated and self.concurrent:
            raise ValueError(
                "an isolated figure cannot also be counted as concurrent; the combined "
                "peak is not the sum of separate peaks"
            )
        object.__setattr__(self, "component", self.component.strip())

    @property
    def known(self) -> bool:
        """``True`` only when every axis carries a number.

        ``cpu_cores`` counts: a component whose CPU demand is unknown cannot support a
        combined figure, and dropping it from the total would understate the machine.
        """
        return (
            self.ram_gb is not None
            and self.vram_gb is not None
            and self.disk_gb is not None
            and self.cpu_cores is not None
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "component": self.component,
            "ram_gb": self.ram_gb,
            "vram_gb": self.vram_gb,
            "disk_gb": self.disk_gb,
            "cpu_cores": self.cpu_cores,
            "figure": self.figure.value,
            "concurrent": self.concurrent,
            "isolated": self.isolated,
            "evidence": self.evidence,
            "known": self.known,
        }


@dataclass(frozen=True)
class TogetherTotal:
    """The combined figure, or the structured reason there is none.

    ``status`` is ``NOT_CHECKED`` unless every required component contributed a known,
    concurrent number.  In that state every total field is ``None`` — never ``0.0`` —
    because a zero is a claim and a ``None`` is a fact about what was not measured.
    """

    status: str
    ram_gb: float | None
    vram_gb: float | None
    disk_gb: float | None
    cpu_cores_needed: int
    included: tuple[str, ...]
    missing: tuple[str, ...]
    unknown: tuple[str, ...]
    non_concurrent: tuple[str, ...]
    conflicts: tuple[str, ...]
    basis: Figure
    profile: str | None

    def __post_init__(self) -> None:
        if self.status not in (NOT_CHECKED, "TOTAL"):
            raise ValueError("status must be TOTAL or NOT_CHECKED")
        if not isinstance(self.basis, Figure):
            raise ValueError("basis must be a Figure")
        if self.status == NOT_CHECKED:
            if not (
                self.missing
                or self.unknown
                or self.non_concurrent
                or self.conflicts
                or self.included
            ):
                raise ValueError(
                    "a refused total must say what was absent; a silent refusal is "
                    "indistinguishable from an empty result"
                )
            if (
                self.ram_gb is not None
                or self.vram_gb is not None
                or self.disk_gb is not None
                or self.cpu_cores_needed != 0
            ):
                raise ValueError(
                    "a refused total may not carry numbers: missing input is NOT_CHECKED, "
                    "never a partial figure and never zero"
                )
            if self.basis is Figure.MEASURED:
                raise ValueError("a refused total may not be labelled MEASURED")
        else:
            if self.included != REQUIRED_COMPONENTS:
                raise ValueError("TOTAL requires all four required components included")
            if self.ram_gb is None or self.vram_gb is None or self.disk_gb is None:
                raise ValueError("TOTAL carries numbers on every axis")
            if self.missing or self.unknown or self.non_concurrent or self.conflicts:
                raise ValueError("TOTAL may not name a refusal reason")

    @property
    def is_total(self) -> bool:
        return self.status == "TOTAL"

    @property
    def reason(self) -> str:
        if self.status == "TOTAL":
            return (
                "compositor + speech + models + tool budget counted simultaneously "
                f"({self.basis.value})"
            )
        parts: list[str] = []
        if self.missing:
            parts.append("no entry for " + ", ".join(self.missing))
        if self.unknown:
            parts.append("unknown figures for " + ", ".join(self.unknown))
        if self.non_concurrent:
            parts.append(
                "figures that are not a concurrent peak: " + ", ".join(self.non_concurrent)
            )
        if self.conflicts:
            parts.append(
                "the workload needs VRAM on "
                + ", ".join(self.conflicts)
                + f" and profile {self.profile} admits no GPU (§5.2 floor)"
            )
        return NOT_CHECKED + " — " + "; ".join(parts)

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "ram_gb": self.ram_gb,
            "vram_gb": self.vram_gb,
            "disk_gb": self.disk_gb,
            "cpu_cores_needed": self.cpu_cores_needed,
            "included": list(self.included),
            "missing": list(self.missing),
            "unknown": list(self.unknown),
            "non_concurrent": list(self.non_concurrent),
            "conflicts": list(self.conflicts),
            "basis": self.basis.value,
            "profile": self.profile,
            "reason": self.reason,
        }


def _as_components(
    components: Iterable[ComponentBudget] | Mapping[str, ComponentBudget | None],
) -> dict[str, ComponentBudget]:
    rows: dict[str, ComponentBudget] = {}
    if isinstance(components, Mapping):
        for key, value in components.items():
            if value is None:
                continue
            if not isinstance(value, ComponentBudget):
                raise TypeError(f"component {key!r} must be a ComponentBudget or None")
            if value.component != key:
                raise ValueError(
                    f"mapping key {key!r} does not match component {value.component!r}"
                )
            rows[value.component] = value
        return rows
    for item in components:
        if not isinstance(item, ComponentBudget):
            raise TypeError("together_total() takes ComponentBudget values")
        if item.component in rows:
            raise ValueError(
                f"component {item.component!r} appears twice; one figure per component "
                "or the total double-counts"
            )
        rows[item.component] = item
    return rows


def together_total(
    components: Iterable[ComponentBudget] | Mapping[str, ComponentBudget | None],
    *,
    profile: ResourceProfile | None = None,
) -> TogetherTotal:
    """Sum compositor + speech + models + tool budget **simultaneously**.

    Refuses (``status=NOT_CHECKED``, every number ``None``) when:

    * a required component has no entry at all;
    * an entry carries an unknown (``None``) figure;
    * an entry is not a concurrent peak (``concurrent=False`` / ``isolated=True``), since
      the peak of each part taken separately is not the peak of the whole;
    * ``profile`` admits no GPU and the summed workload needs VRAM — the §5.2 floor,
      enforced on the total rather than negotiated.

    A component present with all-zero figures is a *declared* zero and is summed as zero.
    Absence is not a zero, and is never summed.
    """
    rows = _as_components(components)
    missing = tuple(name for name in REQUIRED_COMPONENTS if name not in rows)
    unknown = tuple(
        name for name in REQUIRED_COMPONENTS if name in rows and not rows[name].known
    )
    non_concurrent = tuple(
        name
        for name in REQUIRED_COMPONENTS
        if name in rows and not rows[name].concurrent
    )
    present = tuple(name for name in REQUIRED_COMPONENTS if name in rows)
    if missing or unknown or non_concurrent:
        return TogetherTotal(
            status=NOT_CHECKED,
            ram_gb=None,
            vram_gb=None,
            disk_gb=None,
            cpu_cores_needed=0,
            included=present,
            missing=missing,
            unknown=unknown,
            non_concurrent=non_concurrent,
            conflicts=(),
            basis=Figure.NOT_CHECKED,
            profile=None if profile is None else profile.name,
        )
    ordered = tuple(rows[name] for name in REQUIRED_COMPONENTS)
    ram = sum(float(item.ram_gb or 0.0) for item in ordered)
    vram = sum(float(item.vram_gb or 0.0) for item in ordered)
    disk = sum(float(item.disk_gb or 0.0) for item in ordered)
    cores = sum(int(item.cpu_cores or 0) for item in ordered)
    if profile is not None and not profile.admits_gpu and vram > 0:
        return TogetherTotal(
            status=NOT_CHECKED,
            ram_gb=None,
            vram_gb=None,
            disk_gb=None,
            cpu_cores_needed=0,
            included=(),
            missing=(),
            unknown=(),
            non_concurrent=(),
            conflicts=tuple(
                item.component for item in ordered if (item.vram_gb or 0.0) > 0
            ),
            basis=Figure.NOT_CHECKED,
            profile=profile.name,
        )
    basis = Figure.DECLARED
    if all(item.figure is Figure.MEASURED for item in ordered):
        basis = Figure.MEASURED
    return TogetherTotal(
        status="TOTAL",
        ram_gb=round(ram, 6),
        vram_gb=round(vram, 6),
        disk_gb=round(disk, 6),
        cpu_cores_needed=cores,
        included=REQUIRED_COMPONENTS,
        missing=(),
        unknown=(),
        non_concurrent=(),
        conflicts=(),
        basis=basis,
        profile=None if profile is None else profile.name,
    )
