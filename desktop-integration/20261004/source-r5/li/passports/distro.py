"""Declared distribution lineage — HZ-053 (LINUX_SPEC "Product definition", "Base
selection and design alternatives", "Image composition").

The spec sentences this module turns into data:

*"The first releases use a maintained Linux kernel and declared upstream components.
Herizon owns the product identity, user session, desktop experience, AI control plane,
action/evidence contracts, resource policy, updates and recovery. 'Pure Herizon'
describes that original system experience; technical materials must identify its Linux
foundation and license obligations. A from-scratch kernel is deferred unless a measured
requirement cannot be satisfied through an upstream kernel, driver, service or
user-space boundary."*

So ``pure_herizon`` is a claim about the **product experience**, never about the kernel.
The rule that makes a false kernel claim impossible:

* :attr:`DistroLineage.kernel_lineage` must name one of the declared lineages; the
  custom/from-scratch values are in the enumeration precisely so they can be recorded.
* A record with ``pure_herizon=True`` **and** a custom kernel lineage is refused at
  construction (:class:`LineageClaimRefused`, code ``HZ_LINEAGE_CUSTOM_KERNEL``).
* A ``pure_herizon`` record must also *tie* the claim to the declared foundation: the
  statement has to name the base distro and carry license obligations, or it is refused
  with ``HZ_LINEAGE_FOUNDATION_UNNAMED``.
* :func:`assert_no_kernel_originality_claim` refuses marketing copy that reads as
  kernel originality.  There is no field on this record that could set "we wrote the
  kernel" truthfully, because the field that would hold it is the lineage enumeration.

Nothing here measures a running system: it is the *declaration* HZ-044's bounded
comparison and the image manifest must be built from, plus a
:func:`base_selection_status` passport that records the base choice as ``NOT_CHECKED``
until that comparison exists — exactly as LINUX_SPEC states.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, fields
from typing import Mapping, Optional

from li.hz.values import BusinessValueError, parse_iso8601_utc, stable_id
from li.passports.hardware import (
    Measurement,
    Passport,
    PassportState,
    not_checked_passport,
)

__all__ = [
    "CUSTOM_KERNEL_LINEAGES",
    "DECLARED_FIELDS",
    "DistroLineage",
    "KERNEL_LINEAGES",
    "LineageClaimRefused",
    "MAINTENANCE_STATES",
    "MAINTAINED_STATES",
    "UPSTREAM_KERNEL_LINEAGES",
    "assert_no_kernel_originality_claim",
    "base_selection_status",
    "lineage_passport",
    "lineage_from_mapping",
    "kernel_originality_phrases",
]

#: Every lineage a Herizon release may declare.  ``custom`` and ``from_scratch`` are
#: listed so a from-scratch kernel can be *recorded honestly*; the ``pure_herizon``
#: claim then refuses itself (see the module docstring).
KERNEL_LINEAGES: tuple[str, ...] = (
    "upstream_stable",
    "upstream_lts",
    "distribution_kernel",
    "distribution_backport",
    "custom",
    "from_scratch",
)

#: Lineages whose source is a maintained upstream project.
UPSTREAM_KERNEL_LINEAGES: frozenset[str] = frozenset(
    {
        "upstream_stable",
        "upstream_lts",
        "distribution_kernel",
        "distribution_backport",
    }
)

#: Lineages that are Herizon-owned code and therefore cannot be described as the
#: original *system experience* while remaining a maintained release.
CUSTOM_KERNEL_LINEAGES: frozenset[str] = frozenset({"custom", "from_scratch"})

MAINTENANCE_STATES: tuple[str, ...] = (
    "actively_maintained",
    "security_only",
    "out_of_support",
    "unknown",
)

#: The states that may back a "maintained distro" claim.
MAINTAINED_STATES: frozenset[str] = frozenset({"actively_maintained", "security_only"})

#: Copy that reads as "we wrote the kernel", which HZ-053 defers.
_KERNEL_ORIGINALITY = (
    "our own kernel",
    "herizon kernel",
    "custom kernel written",
    "kernel from scratch",
    "written from scratch",
    "no linux kernel",
    "not linux",
)
_ORIGINALITY_RE = re.compile("|".join(re.escape(phrase) for phrase in _KERNEL_ORIGINALITY), re.I)

_PLACEHOLDER_RE = re.compile(r"^\s*(?:-|n/?a|tbd|todo|unknown|none|null|pending|)\s*$", re.I)

#: The fields a lineage declaration must carry.  A missing field is refused rather than
#: defaulted — this is the estate's "skipped precondition = fake PASS" trap.
DECLARED_FIELDS: tuple[str, ...] = (
    "base_distro",
    "base_release",
    "kernel_lineage",
    "kernel_version",
    "kernel_source_project",
    "upstream_project",
    "upstream_release",
    "maintenance_state",
    "linux_foundation_statement",
    "declared_by",
    "declared_at",
)


class LineageClaimRefused(ValueError):
    """A lineage record whose claims contradict its own declaration."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def _text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} is required (declared, not defaulted)")
    if _PLACEHOLDER_RE.match(value):
        raise ValueError(f"{field_name} may not be a placeholder ({value!r})")
    return value.strip()


def _timestamp(value: object, field_name: str) -> str:
    try:
        parse_iso8601_utc(_text(value, field_name))
    except BusinessValueError as exc:
        raise ValueError(f"{field_name}: {exc}") from exc
    return str(value).strip()


def _refs(value: object, field_name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (tuple, list)):
        raise ValueError(f"{field_name} must be a sequence of references")
    items = tuple(str(item).strip() for item in value)
    if any(not item for item in items):
        raise ValueError(f"{field_name} entries must be non-empty")
    return items


def kernel_originality_phrases(text: str) -> tuple[str, ...]:
    """Which forbidden kernel-originality phrases appear in ``text`` (case-insensitive)."""
    lowered = text.lower()
    return tuple(phrase for phrase in _KERNEL_ORIGINALITY if phrase in lowered)


def assert_no_kernel_originality_claim(text: object) -> str:
    """Refuse copy that presents Herizon as the author of the kernel."""
    if not isinstance(text, str):
        raise ValueError("a public statement must be a string")
    found = _ORIGINALITY_RE.search(text)
    if found:
        raise LineageClaimRefused(
            "HZ_LINEAGE_CUSTOM_KERNEL",
            f"the statement '{found.group(0)}' claims kernel originality; HZ-053 defers a "
            "from-scratch kernel and 'Pure Herizon' describes the system experience only",
        )
    return text.strip()


@dataclass(frozen=True)
class DistroLineage:
    """HZ-053 as data: what this release is built from, and what may be said about it."""

    base_distro: str = ""
    base_release: str = ""
    kernel_lineage: str = ""
    kernel_version: str = ""
    kernel_source_project: str = ""
    upstream_project: str = ""
    upstream_release: str = ""
    maintenance_state: str = "unknown"
    linux_foundation_statement: str = ""
    declared_by: str = ""
    declared_at: str = ""
    pure_herizon: bool = False
    herizon_surface: tuple[str, ...] = ()
    license_obligations: tuple[str, ...] = ()
    maintenance_evidence: tuple[str, ...] = ()
    upstream_end_of_support: str = ""
    evidence_refs: tuple[str, ...] = ()
    notes: str = ""

    def __post_init__(self) -> None:
        for name in DECLARED_FIELDS:
            if name == "maintenance_state":
                # ``unknown`` is a legitimate declared maintenance state here, so it is
                # checked for presence only, not against the placeholder rule.
                value = self.maintenance_state
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("maintenance_state is required (declared, not defaulted)")
                object.__setattr__(self, name, value.strip())
                continue
            object.__setattr__(self, name, _text(getattr(self, name), name))
        _timestamp(self.declared_at, "declared_at")
        if self.kernel_lineage not in KERNEL_LINEAGES:
            raise ValueError(
                f"kernel_lineage must be one of {KERNEL_LINEAGES}, got {self.kernel_lineage!r}"
            )
        if self.maintenance_state not in MAINTENANCE_STATES:
            raise ValueError(f"maintenance_state must be one of {MAINTENANCE_STATES}")
        if type(self.pure_herizon) is not bool:
            raise ValueError("pure_herizon must be a bool")
        object.__setattr__(self, "herizon_surface", _refs(self.herizon_surface, "herizon_surface"))
        object.__setattr__(
            self, "license_obligations", _refs(self.license_obligations, "license_obligations")
        )
        object.__setattr__(
            self, "maintenance_evidence", _refs(self.maintenance_evidence, "maintenance_evidence")
        )
        object.__setattr__(self, "evidence_refs", _refs(self.evidence_refs, "evidence_refs"))
        object.__setattr__(self, "notes", str(self.notes).strip())
        if self.upstream_end_of_support:
            _timestamp(self.upstream_end_of_support, "upstream_end_of_support")
        if self.maintenance_state in MAINTAINED_STATES and not self.maintenance_evidence:
            raise LineageClaimRefused(
                "HZ_LINEAGE_MAINTENANCE_UNEVIDENCED",
                f"'{self.maintenance_state}' is a maintenance claim and needs evidence refs",
            )
        if self.maintenance_state == "actively_maintained" and not self.upstream_end_of_support:
            raise LineageClaimRefused(
                "HZ_LINEAGE_MAINTENANCE_UNEVIDENCED",
                "a maintained base must declare an upstream end-of-support date so the "
                "claim stays falsifiable",
            )
        assert_no_kernel_originality_claim(self.linux_foundation_statement)
        if self.pure_herizon:
            self._validate_pure_claim()

    # -- the "no false kernel claim" rule ------------------------------------------
    def _validate_pure_claim(self) -> None:
        if self.kernel_lineage in CUSTOM_KERNEL_LINEAGES:
            raise LineageClaimRefused(
                "HZ_LINEAGE_CUSTOM_KERNEL",
                f"this record declares a '{self.kernel_lineage}' kernel lineage, so it "
                "cannot also claim 'Pure Herizon' as the original system experience: "
                "HZ-053 defers a from-scratch kernel until a measured requirement rules "
                "out an upstream kernel, driver, service or user-space boundary",
            )
        if self.kernel_lineage not in UPSTREAM_KERNEL_LINEAGES:  # pragma: no cover - enum total
            raise LineageClaimRefused(
                "HZ_LINEAGE_UNDECLARED",
                f"'{self.kernel_lineage}' is not a declared upstream lineage",
            )
        if not self.herizon_surface:
            raise LineageClaimRefused(
                "HZ_LINEAGE_SURFACE_UNDECLARED",
                "'Pure Herizon' must name the parts Herizon actually owns (product "
                "identity, session, desktop experience, control plane, contracts, "
                "updates, recovery)",
            )
        if not self.license_obligations:
            raise LineageClaimRefused(
                "HZ_LINEAGE_FOUNDATION_UNNAMED",
                "a 'Pure Herizon' record must carry its Linux license obligations",
            )
        if self.base_distro.lower() not in self.linux_foundation_statement.lower():
            raise LineageClaimRefused(
                "HZ_LINEAGE_FOUNDATION_UNNAMED",
                "the 'original experience' claim must be tied to the declared lineage: "
                f"linux_foundation_statement has to name the base ({self.base_distro})",
            )

    # -- derived views --------------------------------------------------------------
    @property
    def is_upstream_kernel(self) -> bool:
        return self.kernel_lineage in UPSTREAM_KERNEL_LINEAGES

    @property
    def lineage_id(self) -> str:
        return stable_id(
            "lineage",
            self.base_distro,
            self.base_release,
            self.kernel_lineage,
            self.kernel_version,
            self.upstream_project,
            self.upstream_release,
        )

    def missing_for_maintained_claim(self) -> tuple[str, ...]:
        """What still has to exist before "maintained distro" may be stated."""
        missing: list[str] = []
        if self.maintenance_state not in MAINTAINED_STATES:
            missing.append(f"maintenance state is '{self.maintenance_state}'")
        if not self.maintenance_evidence:
            missing.append("maintenance evidence refs")
        if not self.upstream_end_of_support:
            missing.append("upstream end-of-support date")
        if not self.is_upstream_kernel:
            missing.append(f"upstream kernel lineage (declared: {self.kernel_lineage})")
        return tuple(missing)

    def public_statement(self) -> str:
        """The honest sentence a release note may print.  Never claims kernel work."""
        claim = (
            "'Pure Herizon' describes this product's original system experience"
            if self.pure_herizon
            else "This release makes no 'Pure Herizon' experience claim"
        )
        return (
            f"{claim}. It is built on {self.base_distro} {self.base_release} with a "
            f"{self.kernel_lineage} kernel ({self.kernel_version}) sourced from "
            f"{self.kernel_source_project}; upstream components from "
            f"{self.upstream_project} {self.upstream_release}. "
            f"{self.linux_foundation_statement}"
        )

    def to_declared_dict(self) -> dict[str, object]:
        """The manifest block "Image composition" asks for (declared inputs, digests)."""
        return {
            "lineage_id": self.lineage_id,
            "base_distro": self.base_distro,
            "base_release": self.base_release,
            "kernel_lineage": self.kernel_lineage,
            "kernel_version": self.kernel_version,
            "kernel_source_project": self.kernel_source_project,
            "upstream_project": self.upstream_project,
            "upstream_release": self.upstream_release,
            "maintenance_state": self.maintenance_state,
            "maintenance_evidence": list(self.maintenance_evidence),
            "upstream_end_of_support": self.upstream_end_of_support,
            "pure_herizon": self.pure_herizon,
            "herizon_surface": list(self.herizon_surface),
            "license_obligations": list(self.license_obligations),
            "linux_foundation_statement": self.linux_foundation_statement,
            "declared_by": self.declared_by,
            "declared_at": self.declared_at,
            "evidence_refs": list(self.evidence_refs),
        }


def lineage_from_mapping(raw: Mapping[str, object]) -> DistroLineage:
    """Parse a declared record.  Unknown keys and missing fields are refused, not defaulted."""
    if not isinstance(raw, Mapping):
        raise ValueError("a lineage record must be a mapping")
    known = {field.name for field in fields(DistroLineage)}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ValueError(f"unknown lineage field(s): {unknown}")
    missing = sorted(field_name for field_name in DECLARED_FIELDS if field_name not in raw)
    if missing:
        raise ValueError(f"lineage record omits required field(s): {missing}")
    return DistroLineage(**dict(raw))


def lineage_passport(
    lineage: DistroLineage, measurement: Optional[Measurement] = None
) -> Passport:
    """HZ-053's recorded state for "this is a maintained distro with declared lineage".

    A declaration alone is never PASS: the claim needs a measurement (the maintainer
    comparison HZ-044 owns) behind it.  Without one the passport is ``NOT_CHECKED`` and
    its reason names what is missing.
    """
    missing = list(lineage.missing_for_maintained_claim())
    if measurement is None:
        missing.append("a maintainer/update-path measurement (HZ-044)")
    subject = f"maintained-lineage:{lineage.base_distro} {lineage.base_release}"
    if missing:
        return not_checked_passport(
            subject,
            subject_kind="distro_lineage",
            missing=tuple(missing),
        )
    state = PassportState.PASS if not measurement.unmet else PassportState.PARTIAL
    return Passport(
        subject=subject,
        state=state,
        subject_kind="distro_lineage",
        measurement=measurement,
        reason="; ".join(measurement.unmet),
    )


def base_selection_status() -> Passport:
    """The truthful state of the base choice in this repository today.

    LINUX_SPEC: *"Final suitability stays NOT_CHECKED until HZ-044 runs the declared
    build, driver, recovery and maintainer comparisons."*  The function exists so no
    caller can render the Debian/Fedora comparison as decided.
    """
    return not_checked_passport(
        "base-selection:debian-family vs fedora-family",
        subject_kind="distro_lineage",
        missing=(
            "the HZ-044 declared build comparison",
            "driver/runtime compatibility on the target hardware",
            "update and recovery path evidence",
            "maintainer workload comparison",
        ),
        reason="two candidate families are kept open by LINUX_SPEC; neither is selected",
    )
