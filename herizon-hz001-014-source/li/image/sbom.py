"""HZ-048 — SBOM and license inventory over a declared input set.

``docs/portfolio/LINUX_SPEC.md`` §Image composition requires "License notices/SBOM and
redistribution decision for each included component".  This module generates that
inventory from two different kinds of statement and never blurs them:

``declared``
    what ``li.image.config`` says the build should contain.  A declaration is an
    intention; it is not evidence that a package exists.
``observed``
    what a real tree shows (a ``var/lib/dpkg/status``-shaped control file, an
    ``usr/share/doc/<pkg>/copyright``).  An observation is evidence about *that* tree,
    and this repository has no built tree — so every component from this generator's
    own default input is ``declared``, and ``observed`` can only come from a caller
    handing over a root it actually has.

The rule that decides whether this file is worth having:
    **an unknown version is emitted as ``NOT_CHECKED``, never as a guess.**  A guessed
    ``1.0.0`` in an SBOM is worse than an empty field, because downstream license and
    CVE tooling will treat it as fact.  :func:`component_for_pin` enforces this,
    :meth:`SbomDocument.unknown_versions` lists the offenders, and :func:`sbom_gate`
    refuses to return a passing verdict while any remain.

Output shape: CycloneDX-JSON-1.5-shaped.  *Shaped*, not *validated* — offline schema
validation needs the CycloneDX schema document, which is not vendored here, so
:data:`SCHEMA_VALIDATION` is ``NOT_CHECKED``.  The lane fields ``licensesDeclared`` and
the ``NOT_CHECKED`` evidence class ride alongside the CycloneDX ``licenses`` array for
the same reason: they are this repository's claims, and they are named as such rather
than smuggled into a CycloneDX field that would misreport them.

Stdlib only; no network, no package manager, no ``dpkg`` execution.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.hz.values import canonical_digest, parse_iso8601_utc
from li.image.config import VERSION_NOT_CHECKED, ImageConfig, PackagePin

__all__ = [
    "BOM_FORMAT",
    "DECLARED",
    "EVIDENCE_CLASSES",
    "LICENSE_NOT_CHECKED",
    "NOT_CHECKED",
    "OBSERVED",
    "SBOM_SCHEMA_VERSION",
    "SCHEMA_VALIDATION",
    "SPEC_VERSION",
    "SbomDocument",
    "SbomError",
    "SbomVerdict",
    "Component",
    "InventoryDiff",
    "component_for_pin",
    "cross_check",
    "declared_components",
    "dpkg_status_components",
    "gate",
    "observed_components_from_tree",
    "observed_license_from_copyright",
    "sbom_for_config",
    "unknown_components",
]

BOM_FORMAT = "CycloneDX"
#: The shape this generator emits.  Not a claim that a CycloneDX validator accepted it.
SPEC_VERSION = "1.5"
SBOM_SCHEMA_VERSION = 1
SCHEMA_VALIDATION = AvailabilityState.NOT_CHECKED
SCHEMA_VALIDATION_REASON = (
    "CycloneDX JSON schema validation is NOT_CHECKED: the schema document is not "
    "vendored in this repository and this lane does not download it"
)

DECLARED = "declared"
OBSERVED = "observed"
NOT_CHECKED = "NOT_CHECKED"
EVIDENCE_CLASSES: frozenset[str] = frozenset({DECLARED, OBSERVED, NOT_CHECKED})

#: The CycloneDX convention for "no license asserted".  Used instead of inventing one.
LICENSE_NOT_CHECKED = "NOASSERTION"

DOC_TYPE = "operating-system"
DEFAULT_SUPPLIER = "Herizon OS (Herizon LLC)"

_PKG_FIELD_RE = re.compile(r"^Package:\s*(?P<name>\S+)")
_VERSION_FIELD_RE = re.compile(r"^Version:\s*(?P<version>\S+)")
_MAINTAINER_FIELD_RE = re.compile(r"^Maintainer:\s*(?P<maintainer>.+)$")
_ARCH_FIELD_RE = re.compile(r"^Architecture:\s*(?P<arch>\S+)")
_COPYRIGHT_LICENSE_RE = re.compile(
    r"(?:^|\n)\s*(?:License|Copyright)[:\s]",
)
#: A tiny, explicit SPDX-ness probe over a copyright header.  Anything not listed here
#: stays NOASSERTION; this is a name lookup, never a classifier.
_KNOWN_LICENSE_TOKENS: Mapping[str, str] = {
    "mit license": "MIT",
    "apache license 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "gnu general public license": "GPL-3.0-or-later",
    "gnu lesser general public license": "LGPL-2.1-or-later",
    "gnu lesser general public license, version 2.1": "LGPL-2.1-only",
    "bsd 3-clause": "BSD-3-Clause",
    "bsd 2-clause": "BSD-2-Clause",
    "eclipse public license": "EPL-2.0",
    "mozilla public license": "MPL-2.0",
    "isc license": "ISC",
    "zlib": "Zlib",
}
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+._-]{0,127}$")


class SbomError(ValueError):
    """The inventory could not be built as asked."""


@dataclass(frozen=True)
class Component:
    """One SBOM entry.  ``version`` may legitimately be :data:`NOT_CHECKED`."""

    name: str
    version: str
    evidence: str = DECLARED
    licenses_declared: tuple[str, ...] = ()
    supplier: str = ""
    component_type: str = "library"
    purl: str = ""
    source: str = ""
    reason: str = ""
    properties: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not _NAME_RE.match(str(self.name)):
            raise SbomError(f"invalid component name: {self.name!r}")
        if self.evidence not in EVIDENCE_CLASSES:
            raise SbomError(f"evidence must be one of {sorted(EVIDENCE_CLASSES)}")
        if self.version is None:
            raise SbomError("version must be present; use NOT_CHECKED, never None")
        if self.version == "":
            raise SbomError("empty version is how a guessed SBOM starts; use NOT_CHECKED")
        if self.version == VERSION_NOT_CHECKED:
            # An unversioned declaration is not a declared component, it is an unknown.
            if self.evidence != NOT_CHECKED:
                object.__setattr__(self, "evidence", NOT_CHECKED)
            if not self.reason:
                object.__setattr__(
                    self,
                    "reason",
                    "no version was declared or observed; not inferred from the mirror, "
                    "the package list, or the file name",
                )
        elif self.evidence == NOT_CHECKED and self.version != VERSION_NOT_CHECKED:
            raise SbomError("NOT_CHECKED evidence with a concrete version contradicts itself")
        licenses = tuple(str(x) for x in self.licenses_declared)
        for lic in licenses:
            if lic and not re.fullmatch(r"[A-Za-z0-9.+-]{1,64}", lic):
                raise SbomError(f"unusable license identifier {lic!r}; use {LICENSE_NOT_CHECKED}")
        object.__setattr__(self, "licenses_declared", licenses)

    # -- derived views ------------------------------------------------------ #

    @property
    def bom_ref(self) -> str:
        """The evidence class is part of the identity.

        A declared ``sudo@1.9.15p5-1`` and an observed ``sudo@1.9.15p5-1`` are different
        statements and must be different rows; collapsing them is how an inventory hides
        the drift HZ-048's negative control exists to find.
        """
        return f"herizon:{self.evidence}:{self.name}@{self.version}"

    @property
    def version_is_known(self) -> bool:
        return self.version != VERSION_NOT_CHECKED

    @property
    def license_is_known(self) -> bool:
        return bool(self.licenses_declared) and LICENSE_NOT_CHECKED not in self.licenses_declared

    @property
    def is_complete(self) -> bool:
        return self.evidence != NOT_CHECKED and self.version_is_known and self.license_is_known

    def license_field(self) -> list[dict[str, object]]:
        """CycloneDX ``licenses``.

        ``NOASSERTION`` is rendered under ``name``, not ``id``: ``id`` carries the
        promise that the value came from a recognized license set, and this generator
        makes no such promise about a package nobody stated a license for.
        """
        if not self.licenses_declared:
            return [{"license": {"name": LICENSE_NOT_CHECKED}}]
        out: list[dict[str, object]] = []
        for lic in self.licenses_declared:
            if lic == LICENSE_NOT_CHECKED:
                out.append({"license": {"name": LICENSE_NOT_CHECKED}})
            elif re.fullmatch(r"[A-Za-z0-9.+-]+", lic):
                out.append({"license": {"id": lic}})
            else:
                out.append({"license": {"name": lic}})
        return out

    def to_json(self) -> dict[str, object]:
        props: list[dict[str, str]] = [
            {"name": "herizon:evidence", "value": self.evidence},
            {"name": "herizon:supplierDeclared", "value": self.supplier or "NOT_CHECKED"},
        ]
        if self.reason:
            props.append({"name": "herizon:reason", "value": self.reason})
        if self.source:
            props.append({"name": "herizon:source", "value": self.source})
        for key, value in sorted(self.properties.items()):
            props.append({"name": f"herizon:{key}", "value": str(value)})
        out: dict[str, object] = {
            "type": self.component_type,
            "name": self.name,
            "version": self.version,
            "bom-ref": self.bom_ref,
            "supplier": {"name": self.supplier} if self.supplier else {"name": NOT_CHECKED},
            "licensesDeclared": list(self.licenses_declared) or [LICENSE_NOT_CHECKED],
            "licenses": self.license_field(),
            "evidence": {
                "identity": [
                    {
                        "conclusion": self.evidence if self.evidence != NOT_CHECKED else "unknown",
                        "methods": [{"kind": "other", "confidence": 1.0, "value": self.source or self.evidence}],
                    }
                ]
            },
            "properties": props,
        }
        if self.purl:
            out["purl"] = self.purl
        return out


def component_for_pin(
    pin: PackagePin,
    *,
    licenses: Sequence[str] = (),
    supplier: str = "",
    source: str = "",
    component_type: str = "library",
) -> Component:
    """The one place a declared package becomes an SBOM entry.

    An unpinned :class:`~li.image.config.PackagePin` arrives here as
    ``version=NOT_CHECKED`` and leaves as an entry whose evidence class is
    ``NOT_CHECKED``; nothing looks at the mirror, the file name or the neighbouring
    packages to fill the gap in.
    """
    if not isinstance(pin, PackagePin):
        raise SbomError("component_for_pin takes a PackagePin")
    version = pin.version if pin.version_is_declared else VERSION_NOT_CHECKED
    return Component(
        name=pin.name,
        version=version,
        evidence=DECLARED if pin.version_is_declared else NOT_CHECKED,
        licenses_declared=tuple(licenses) or (LICENSE_NOT_CHECKED,),
        supplier=supplier,
        purl=(
            f"pkg:deb/debian/{pin.name}@{version}"
            if pin.version_is_declared
            else ""
        ),
        source=source or "declared by li/image/config.py",
        component_type=component_type,
    )


def declared_components(
    config: ImageConfig,
    *,
    license_map: Mapping[str, Sequence[str]] | None = None,
    supplier_map: Mapping[str, str] | None = None,
) -> tuple[Component, ...]:
    """Every package the config declares, in stable order.

    ``license_map`` is the operator's own statement per package name.  Absent from the
    map means absent from the SBOM as ``NOASSERTION`` — the generator does not know
    Debian's license database and does not pretend to.
    """
    licenses = dict(license_map or {})
    suppliers = dict(supplier_map or {})
    out: list[Component] = []
    seen: set[str] = set()
    for pin in config.package_pins():
        if pin.name in seen:
            continue
        seen.add(pin.name)
        out.append(
            component_for_pin(
                pin,
                licenses=tuple(licenses.get(pin.name, ())),
                supplier=suppliers.get(pin.name, ""),
                source=f"{config.archive.distribution}/{pin.name}",
            )
        )
    return tuple(sorted(out, key=lambda c: (c.name, c.version)))


# --------------------------------------------------------------------------- #
# observation: what a real tree says
# --------------------------------------------------------------------------- #


def observed_license_from_copyright(text: str) -> tuple[str, ...]:
    """License names a copyright header states outright.

    Deliberately a literal token lookup over the first lines, not a similarity match:
    an SBOM that says ``GPL-3.0-or-later`` because a fuzzy matcher liked the wording is
    a licensing claim nobody can defend.  No token, no assertion.
    """
    head = "\n".join(text.splitlines()[:60]).lower()
    found: list[str] = []
    for token, spdx in sorted(_KNOWN_LICENSE_TOKENS.items()):
        if token in head and spdx not in found:
            found.append(spdx)
    return tuple(found)


def dpkg_status_components(status_text: str) -> tuple[Component, ...]:
    """Parse a ``var/lib/dpkg/status``-shaped control stream into observed components."""
    components: list[Component] = []
    for block in re.split(r"\n\s*\n", status_text):
        lines = block.splitlines()
        if not lines:
            continue
        name = ""
        version = ""
        maintainer = ""
        arch = ""
        for line in lines:
            match = _PKG_FIELD_RE.match(line)
            if match:
                name = match.group("name")
                continue
            match = _VERSION_FIELD_RE.match(line)
            if match and not version:
                version = match.group("version")
                continue
            match = _MAINTAINER_FIELD_RE.match(line)
            if match and not maintainer:
                maintainer = match.group("maintainer").strip()
                continue
            match = _ARCH_FIELD_RE.match(line)
            if match and not arch:
                arch = match.group("arch")
        if not name:
            continue
        components.append(
            Component(
                name=name,
                version=version or VERSION_NOT_CHECKED,
                evidence=OBSERVED if version else NOT_CHECKED,
                licenses_declared=(LICENSE_NOT_CHECKED,),
                supplier=maintainer,
                source="var/lib/dpkg/status",
                reason="" if version else "the control record states no Version field",
                properties={"architecture": arch} if arch else {},
            )
        )
    return tuple(sorted(components, key=lambda c: (c.name, c.version)))


def observed_components_from_tree(root, *, doc_root: str = "usr/share/doc") -> tuple[Component, ...]:
    """Observe an installed tree: the dpkg control stream plus per-package copyright files.

    A package present only under ``usr/share/doc/<name>/`` is recorded as observed with
    a ``NOT_CHECKED`` version — the directory proves presence, not release.  That is the
    honest reading of a half-populated rootfs and the reason the two evidence classes
    exist separately.
    """
    base = Path(root)
    if not base.is_dir():
        raise SbomError(f"observation root is not a directory: {base}")
    components: dict[str, Component] = {}
    status = base / "var" / "lib" / "dpkg" / "status"
    if status.is_file():
        for component in dpkg_status_components(status.read_text(encoding="utf-8", errors="replace")):
            components[component.name] = component
    docs = base / Path(*doc_root.split("/"))
    if docs.is_dir():
        for entry in sorted(docs.iterdir()):
            if not entry.is_dir():
                continue
            name = entry.name
            copyright_file = entry / "copyright"
            licenses = (LICENSE_NOT_CHECKED,)
            reason = "present under usr/share/doc only; no control record observed"
            if copyright_file.is_file():
                found = observed_license_from_copyright(
                    copyright_file.read_text(encoding="utf-8", errors="replace")
                )
                if found:
                    licenses = found
                    reason = "license stated by the observed copyright file"
                else:
                    reason = "a copyright file exists but states no recognizable license name"
            existing = components.get(name)
            if existing is None:
                components[name] = Component(
                    name=name,
                    version=VERSION_NOT_CHECKED,
                    evidence=NOT_CHECKED,
                    licenses_declared=licenses,
                    source=str(doc_root),
                    reason=reason,
                )
                continue
            # The control record already established the version; the copyright file can
            # still upgrade the *license* statement, which the control record never holds.
            if not existing.license_is_known and licenses != (LICENSE_NOT_CHECKED,):
                components[name] = Component(
                    **{**existing.__dict__, "licenses_declared": licenses, "source": "var/lib/dpkg/status + " + doc_root}
                )
    return tuple(sorted(components.values(), key=lambda c: (c.name, c.version)))


# --------------------------------------------------------------------------- #
# the document
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SbomDocument:
    """A CycloneDX-shaped inventory with a canonical digest of its own content."""

    components: tuple[Component, ...]
    product: str = "herizon-os"
    product_version: str = VERSION_NOT_CHECKED
    generated_at: str = NOT_CHECKED
    architecture: str = ""
    distribution: str = ""
    input_fingerprint: str = ""
    schema_version: int = SBOM_SCHEMA_VERSION

    def __post_init__(self) -> None:
        comps = tuple(self.components)
        refs = [c.bom_ref for c in comps]
        if len(set(refs)) != len(refs):
            duplicates = sorted({r for r in refs if refs.count(r) > 1})
            raise SbomError(f"duplicate bom-ref in SBOM: {duplicates[:5]}")
        object.__setattr__(self, "components", comps)
        if self.generated_at != NOT_CHECKED:
            parse_iso8601_utc(self.generated_at)  # validated, never model-parsed

    # -- views -------------------------------------------------------------- #

    def counts_by_evidence(self) -> Mapping[str, int]:
        out = {DECLARED: 0, OBSERVED: 0, NOT_CHECKED: 0}
        for component in self.components:
            out[component.evidence] += 1
        return out

    def unknown_versions(self) -> tuple[Component, ...]:
        return tuple(c for c in self.components if not c.version_is_known)

    def unknown_licenses(self) -> tuple[Component, ...]:
        return tuple(c for c in self.components if not c.license_is_known)

    def canonical_payload(self) -> dict[str, object]:
        """Everything except the two fields that must not affect a reproducibility digest.

        ``serialNumber`` is *derived* from this payload (see :attr:`serial_number`), so
        it is stable by construction; ``generatedAt`` is excluded because a re-run at a
        different wall clock is the same inventory.
        """
        return {
            "schema_version": self.schema_version,
            "bomFormat": BOM_FORMAT,
            "specVersion": SPEC_VERSION,
            "product": self.product,
            "product_version": self.product_version,
            "architecture": self.architecture,
            "distribution": self.distribution,
            "input_fingerprint": self.input_fingerprint,
            "components": [c.to_json() for c in self.components],
        }

    def digest(self) -> str:
        """Canonical ``sha256:`` digest of the inventory content."""
        return canonical_digest(self.canonical_payload())

    @property
    def serial_number(self) -> str:
        digest_hex = self.digest().split(":", 1)[1][:32]
        return "urn:uuid:" + "-".join(
            (digest_hex[0:8], digest_hex[8:12], digest_hex[12:16], digest_hex[16:20], digest_hex[20:32])
        )

    def to_json(self) -> dict[str, object]:
        return {
            "bomFormat": BOM_FORMAT,
            "specVersion": SPEC_VERSION,
            "serialNumber": self.serial_number,
            "version": 1,
            "schema_version": self.schema_version,
            "metadata": {
                "timestamp": self.generated_at,
                "supplier": {"name": DEFAULT_SUPPLIER},
                "component": {
                    "type": DOC_TYPE,
                    "bom-ref": f"herizon:{self.product}@{self.product_version}",
                    "name": self.product,
                    "version": self.product_version,
                    "supplier": {"name": DEFAULT_SUPPLIER},
                    "description": (
                        "Herizon OS image inventory generated from declared inputs; "
                        "NOT_CHECKED entries are unknowns, not omissions"
                    ),
                    "properties": [
                        {"name": "herizon:inputFingerprint", "value": self.input_fingerprint or NOT_CHECKED},
                        {"name": "herizon:architecture", "value": self.architecture or NOT_CHECKED},
                        {"name": "herizon:distribution", "value": self.distribution or NOT_CHECKED},
                        {"name": "herizon:schemaValidation", "value": SCHEMA_VALIDATION.value},
                    ],
                },
                "tools": [
                    {"vendor": "Herizon OS", "name": "li/image/sbom.py", "version": f"hz-048-r{SBOM_SCHEMA_VERSION}"}
                ],
                "countsByEvidence": dict(sorted(self.counts_by_evidence().items())),
                "licenseCoverage": {
                    "known": len(self.components) - len(self.unknown_licenses()),
                    "noassertion": len(self.unknown_licenses()),
                },
            },
            "components": [c.to_json() for c in self.components],
            "digest": self.digest(),
            "dependencies": [
                {"ref": f"herizon:{self.product}@{self.product_version}", "dependsOn": [c.bom_ref for c in self.components]}
            ],
        }

    def write(self, path) -> Path:
        """Write the document; the only filesystem write in this module."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(self.to_json(), handle, sort_keys=True, indent=2)
            handle.write("\n")
        return target

    def by_name(self, name: str) -> tuple[Component, ...]:
        return tuple(c for c in self.components if c.name == name)


def unknown_components(document: SbomDocument) -> tuple[Component, ...]:
    return tuple(c for c in document.components if not c.is_complete)


def sbom_for_config(
    config: ImageConfig,
    *,
    license_map: Mapping[str, Sequence[str]] | None = None,
    supplier_map: Mapping[str, str] | None = None,
    observed: Sequence[Component] = (),
    product_version: str = VERSION_NOT_CHECKED,
    generated_at: str = NOT_CHECKED,
) -> SbomDocument:
    """Declared components, plus any observation the caller actually has.

    A name that is both declared and observed keeps *both* entries: collapsing them into
    one row would hide the difference between "we asked for 1.9.15p5-1" and "the tree
    holds 1.9.15p5-2", which is exactly the drift HZ-048's negative control is for.
    """
    declared = declared_components(
        config, license_map=license_map, supplier_map=supplier_map
    )
    extra: list[Component] = []
    for component in observed:
        if not isinstance(component, Component):
            raise SbomError("observed entries must be Component")
        if component.evidence == DECLARED:
            raise SbomError("an observed argument cannot carry declared evidence")
        extra.append(
            Component(
                **{
                    **component.__dict__,
                    "source": component.source or "observed tree",
                    "properties": {**dict(component.properties), "observed": "true"},
                }
            )
        )
    return SbomDocument(
        components=declared + tuple(extra),
        product_version=product_version if product_version != "" else VERSION_NOT_CHECKED,
        generated_at=generated_at,
        architecture=config.binary.architecture,
        distribution=config.archive.distribution,
        input_fingerprint=config.fingerprint(),
    )


# --------------------------------------------------------------------------- #
# cross-check and gate
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class InventoryDiff:
    """Declared-vs-observed drift.  Empty lists are a result, not a silence."""

    declared_not_observed: tuple[str, ...] = ()
    observed_not_declared: tuple[str, ...] = ()
    version_conflicts: tuple[str, ...] = ()
    license_gaps: tuple[str, ...] = ()

    @property
    def drifted(self) -> bool:
        return bool(
            self.declared_not_observed or self.observed_not_declared or self.version_conflicts
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "declared_not_observed": list(self.declared_not_observed),
            "observed_not_declared": list(self.observed_not_declared),
            "version_conflicts": list(self.version_conflicts),
            "license_gaps": list(self.license_gaps),
            "drifted": self.drifted,
        }


def cross_check(document: SbomDocument) -> InventoryDiff:
    """Compare declared and observed rows of one document."""
    declared = {c.name: c for c in document.components if c.evidence == DECLARED}
    observed = {c.name: c for c in document.components if c.evidence == OBSERVED}
    unresolved = {c.name for c in document.components if c.evidence == NOT_CHECKED}
    conflicts = tuple(
        sorted(
            f"{name}: declared {declared[name].version} observed {observed[name].version}"
            for name in set(declared) & set(observed)
            if declared[name].version != observed[name].version
        )
    )
    return InventoryDiff(
        declared_not_observed=tuple(sorted(set(declared) - set(observed) - unresolved)),
        observed_not_declared=tuple(sorted(set(observed) - set(declared))),
        version_conflicts=conflicts,
        license_gaps=tuple(sorted(c.name for c in document.components if not c.license_is_known)),
    )


@dataclass(frozen=True)
class SbomVerdict:
    """The HZ-048 license-inventory gate."""

    state: AvailabilityState
    passed: bool
    reason: str
    offenders: tuple[str, ...] = ()
    counts: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.passed and self.state in NON_SUCCESS_STATES:
            raise SbomError(f"{self.state.value} cannot be reported as a passing SBOM")

    def to_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "passed": self.passed,
            "reason": self.reason,
            "offenders": list(self.offenders),
            "counts": dict(self.counts),
            "schema_validation": SCHEMA_VALIDATION.value,
        }


def gate(document: SbomDocument, *, require_complete_licenses: bool = True) -> SbomVerdict:
    """An SBOM with unknown versions is *incomplete*, and incomplete is not a pass.

    ``NOT_CHECKED`` is returned rather than ``DENIED`` because the deficiency is an
    absence of measurement, not a discovered violation — an SBOM that lists
    ``herizon-core NOT_CHECKED`` is telling the truth about a build that has not run.
    """
    counts = document.counts_by_evidence()
    offenders: list[str] = []
    for component in document.components:
        if not component.version_is_known:
            offenders.append(f"{component.name}:version")
        elif component.evidence == NOT_CHECKED:
            offenders.append(f"{component.name}:evidence")
        if require_complete_licenses and not component.license_is_known:
            offenders.append(f"{component.name}:license")
    all_offenders = tuple(sorted(offenders))
    flagged = sorted({offender.split(":", 1)[0] for offender in all_offenders})
    if all_offenders:
        return SbomVerdict(
            state=AvailabilityState.NOT_CHECKED,
            passed=False,
            reason=(
                f"{len(flagged)} of {len(document.components)} component(s) carry "
                f"{len(all_offenders)} unproven field(s) ({', '.join(sorted({o.split(':', 1)[1] for o in all_offenders}))}); "
                "the generator refuses to invent either"
            ),
            offenders=all_offenders,
            counts=counts,
        )
    return SbomVerdict(
        state=AvailabilityState.AVAILABLE,
        passed=True,
        reason=(
            f"{len(document.components)} component(s), every one with a version and a "
            f"declared license; digest={document.digest()}"
        ),
        counts=counts,
    )
