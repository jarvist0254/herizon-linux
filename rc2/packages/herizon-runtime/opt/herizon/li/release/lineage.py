"""The declared lineage of Herizon OS — HZ-072 (``VISION_AND_ROADMAP.md`` "The vision";
``ACCEPTANCE_AND_DECISIONS.md`` D15/D16; ``LINUX_SPEC.md`` "Product definition").

HZ-072 has two halves and this module is the first one: *what Herizon OS actually is*,
written down as data.  :mod:`li.release.claims` refuses a product claim that cannot point
at a record like this one.  The distinction the vision paragraph draws is the whole
design:

    "Pure Herizon" means an original product and system experience with declared
    upstream lineage.  It does not mean a falsely claimed new kernel.

so a record must *name* the upstream it stands on and must not assert an authored kernel.

Two separate axes, deliberately not merged:

* :attr:`DeclaredLineage.is_declared` — the record is complete and honest-shaped.  This
  is what :func:`li.release.claims.check` requires before it will let a product claim
  through at all.
* :func:`verify` — whether the cited artifacts (``MODEL_DOSSIER.md`` and the roadmap
  documents) still match the digests recorded here.  A document that drifted after the
  lineage was declared is ``DRIFT``, not a pass, and drift does not by itself undeclare
  the lineage; it is reported so the operator can re-declare.

The same assertion-versus-deferral discrimination used by :mod:`li.release.claims` is
applied to this module's own text: "a from-scratch kernel is deferred" is the roadmap's
actual position (D15) and is not an assertion that Herizon ships one, while "Herizon
ships its own kernel" is.  A gate that cannot tell those apart would have to be switched
off to state the policy at all, which is how claim gates die.

Nothing here performs I/O at import time except :data:`DECLARED_LINEAGE`, which resolves
the cited digests from the repository it ships in and becomes ``None`` (so the claims
gate keeps refusing) if any cited file is unreadable.

stdlib only; Python 3.10 and 3.12.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Mapping

__all__ = [
    "DECLARED_LINEAGE",
    "KERNEL_FORBIDDEN_TERMS",
    "LINEAGE_SCHEMA",
    "MODEL_CATALOG_SECTION",
    "MODEL_CATALOG_SOURCE",
    "NOVELTY_CLAIM_AUTHORIZED",
    "PLATFORM_STATUSES",
    "PRODUCT_NAME",
    "ProductPlatform",
    "DeclaredLineage",
    "LineageError",
    "PlatformStatus",
    "VerifyOutcome",
    "cited_digest",
    "declared_lineage",
    "resolve_model_catalog",
    "verify",
]

#: The record shape.  Bumped when a field changes meaning, not when one is added.
LINEAGE_SCHEMA = "hz072.lineage/v1"

#: H01 ("Herizon is the selected product/project name; JARVIS remains a discovery
#: filename and historical name") plus the naming sentence in "The vision".
PRODUCT_NAME = "Herizon OS"
PRODUCT_SLUG = "herizon-os"

#: D16: "'First AI OS' is not an approved claim because prior art exists".  Recorded as a
#: literal here so :mod:`li.release.claims` and this module cannot disagree about it.
NOVELTY_CLAIM_AUTHORIZED = False

#: The model catalog identity is read from this file, never recited from memory.
MODEL_CATALOG_SOURCE = "MODEL_DOSSIER.md"
MODEL_CATALOG_SECTION = "0. Box budget used for every fit verdict"

#: Terms that make a lineage record a false statement about the kernel *when asserted*.
#: Guarded by :func:`_asserts_kernel`, which ignores a term sitting in a deferral or
#: negation (the actual D15 position is "a from-scratch kernel is *deferred*").
KERNEL_FORBIDDEN_TERMS: tuple[str, ...] = (
    "own kernel",
    "custom kernel",
    "new kernel",
    "authored kernel",
    "from-scratch kernel",
    "from scratch kernel",
    "scratch kernel",
    "homegrown kernel",
    "no upstream",
    "without upstream",
)

#: Clause-level markers that turn an assertion into a deferral, denial or condition.
NON_ASSERTION_MARKERS: tuple[str, ...] = (
    "defer",
    "not",
    "never",
    "no ",
    "unless",
    "reject",
    "avoid",
    "instead of",
    "does not",
    "cannot",
    "prohibit",
    "forbid",
    "without",
)

#: ``LINUX_SPEC.md`` "Base selection and design alternatives" and decision D08: the
#: initial Linux base is *unselected* until HZ-044's evidence-based comparison lands.
MAINTAINED_DISTRO_DECLARATION = (
    "Maintained upstream Linux distribution base, unselected: Debian-family (trixie) or "
    "Fedora-family candidate; decision D08 stays open until HZ-044 records the "
    "comparison (docs/portfolio/LINUX_SPEC.md, Base selection)"
)

UPSTREAM_PROJECT_DECLARATION = (
    "Upstream Linux kernel plus the upstream hardware, driver, desktop and package "
    "ecosystems it ships with; Herizon authors the session, desktop shell, AI control "
    "plane, semantic workspace, resource policy, action/evidence contracts, updates and "
    "recovery that sit on top of that upstream"
)

KERNEL_POLICY_DECLARATION = (
    "Ship a maintained upstream Linux kernel with declared upstream components; a "
    "from-scratch kernel is deferred unless a measured requirement cannot be met through "
    "upstream kernel, driver, service or user-space boundaries (D15)"
)

PURE_HERIZON_DECLARATION = (
    "An original product and system experience with declared upstream lineage; the "
    "phrase does not mean a newly authored kernel, and technical materials identify the "
    "Linux foundation and its license obligations"
)


class LineageError(ValueError):
    """A lineage record that cannot be declared as written."""


class PlatformStatus(str, Enum):
    """How far a platform actually is, in the lane's non-success vocabulary.

    ``QUALIFIED`` requires observed boot/install/installed-app evidence
    (``ACCEPTANCE_AND_DECISIONS.md``, "Acceptance evidence format").  A source build, a
    unit suite or a WSL launcher is ``DECLARED`` at best, and an absent device is
    ``FUTURE``/``NOT_CHECKED`` — never a support claim (H16).
    """

    QUALIFIED = "QUALIFIED"
    DECLARED = "DECLARED"
    FUTURE = "FUTURE"
    NOT_CHECKED = "NOT_CHECKED"


PLATFORM_STATUSES: frozenset[str] = frozenset(s.value for s in PlatformStatus)

#: Statuses that may never back a "supported on" claim.
UNQUALIFIED_PLATFORM_STATUSES: frozenset[str] = frozenset(
    {
        PlatformStatus.DECLARED.value,
        PlatformStatus.FUTURE.value,
        PlatformStatus.NOT_CHECKED.value,
    }
)


def _clause_of(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[.;:,\n]", text) if part.strip()]


def _asserts_kernel(text: str) -> tuple[str, ...]:
    """Forbidden kernel terms that appear *asserted*, ignoring deferrals and negations."""
    hits: list[str] = []
    for clause in _clause_of(text):
        lowered = clause.casefold()
        for term in KERNEL_FORBIDDEN_TERMS:
            if term not in lowered:
                continue
            before = lowered.split(term, 1)[0]
            if any(marker in before for marker in NON_ASSERTION_MARKERS):
                continue
            if re.search(rf"\b(is|are|will be|remains|stays)\s+(deferred|not|prohibited)", lowered):
                continue
            hits.append(term)
    return tuple(dict.fromkeys(hits))


@dataclass(frozen=True)
class ProductPlatform:
    """One platform in the declared support matrix, with its evidence state."""

    name: str
    status: PlatformStatus
    evidence: str
    requires: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise LineageError("platform name is required")
        if not isinstance(self.status, PlatformStatus):
            raise LineageError(f"platform status must be a PlatformStatus, got {self.status!r}")
        if not isinstance(self.evidence, str) or not self.evidence.strip():
            raise LineageError(
                f"platform {self.name!r} needs an evidence pointer, not an empty one"
            )
        if any(not isinstance(item, str) or not item.strip() for item in self.requires):
            raise LineageError("requires entries must be non-empty strings")
        if self.status is PlatformStatus.QUALIFIED and not re.search(
            r"(observed|installed|boot|receipt|docs/verification/)", self.evidence, re.I
        ):
            raise LineageError(
                f"platform {self.name!r} claims QUALIFIED without observed "
                "boot/install/installed evidence"
            )
        object.__setattr__(self, "name", self.name.strip())
        object.__setattr__(self, "evidence", self.evidence.strip())

    @property
    def supports_a_claim(self) -> bool:
        return self.status.value not in UNQUALIFIED_PLATFORM_STATUSES

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "status": self.status.value,
            "evidence": self.evidence,
            "requires": list(self.requires),
        }


@dataclass(frozen=True)
class DeclaredLineage:
    """The record a product claim must be able to point at.

    Every field is required: the point of HZ-072 is that the honest sentence exists
    *before* the marketing sentence is allowed, so a partly filled record is not a
    declared lineage.
    """

    product: str
    maintained_distro: str
    upstream_project: str
    kernel_policy: str
    pure_herizon_definition: str
    supported_platforms: tuple[ProductPlatform, ...]
    model_catalog_source: str
    model_catalog_sha256: str
    cited_artifacts: Mapping[str, str]
    non_novelties: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.product != PRODUCT_NAME:
            raise LineageError(
                f"product must be {PRODUCT_NAME!r} (H01); JARVIS is a historical name, "
                "not the product identity"
            )
        for field_name in (
            "maintained_distro",
            "upstream_project",
            "kernel_policy",
            "pure_herizon_definition",
            "model_catalog_source",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} is required")
        if not isinstance(self.supported_platforms, tuple) or not self.supported_platforms:
            raise LineageError("supported_platforms must be a non-empty tuple")
        if any(not isinstance(p, ProductPlatform) for p in self.supported_platforms):
            raise LineageError("supported_platforms entries must be ProductPlatform")
        names = [p.name.casefold() for p in self.supported_platforms]
        if len(set(names)) != len(names):
            raise LineageError("supported_platforms must not name a platform twice")
        if not isinstance(self.cited_artifacts, Mapping):
            raise LineageError("cited_artifacts must be a mapping of path -> sha256")
        for path, digest in self.cited_artifacts.items():
            _require_digest(path, digest)
        _require_digest("model_catalog_sha256", self.model_catalog_sha256)
        for field_name in ("kernel_policy", "pure_herizon_definition"):
            text = getattr(self, field_name)
            hits = _asserts_kernel(text)
            if hits:
                raise LineageError(
                    f"{field_name} asserts an authored kernel {list(hits)}; the declared "
                    "lineage is a maintained upstream kernel (D15)"
                )
        if "upstream" not in self.pure_herizon_definition.casefold():
            raise LineageError(
                "'Pure Herizon' must be defined with its declared upstream lineage"
            )
        if not isinstance(self.non_novelties, tuple) or not self.non_novelties:
            raise LineageError(
                "non_novelties must record what this lineage explicitly does not claim"
            )
        if any(not isinstance(item, str) or not item.strip() for item in self.non_novelties):
            raise LineageError("non_novelties entries must be non-empty strings")

    @property
    def is_declared(self) -> bool:
        """``True`` only for a complete, honest-shaped record."""
        return bool(
            self.product
            and self.maintained_distro.strip()
            and self.upstream_project.strip()
            and self.kernel_policy.strip()
            and self.pure_herizon_definition.strip()
            and self.model_catalog_source.strip()
            and self.supported_platforms
            and self.non_novelties
        )

    @property
    def platform_names(self) -> tuple[str, ...]:
        return tuple(p.name for p in self.supported_platforms)

    def qualified_platforms(self) -> tuple[ProductPlatform, ...]:
        return tuple(p for p in self.supported_platforms if p.supports_a_claim)

    def citation(self) -> str:
        """The stable citation string a claim register points at."""
        schema = LINEAGE_SCHEMA.split("/", 1)[1]
        return f"lineage://{PRODUCT_SLUG}/{schema}/{self.digest().split(':', 1)[1][:16]}"

    def digest(self) -> str:
        from li.hz.values import canonical_digest

        return canonical_digest(
            {
                "schema": LINEAGE_SCHEMA,
                "product": self.product,
                "maintained_distro": self.maintained_distro,
                "upstream_project": self.upstream_project,
                "kernel_policy": self.kernel_policy,
                "pure_herizon_definition": self.pure_herizon_definition,
                "supported_platforms": [p.to_dict() for p in self.supported_platforms],
                "model_catalog": {
                    "source": self.model_catalog_source,
                    "sha256": self.model_catalog_sha256,
                },
                "cited_artifacts": dict(sorted(self.cited_artifacts.items())),
                "non_novelties": list(self.non_novelties),
            }
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": LINEAGE_SCHEMA,
            "product": self.product,
            "maintained_distro": self.maintained_distro,
            "upstream_project": self.upstream_project,
            "kernel_policy": self.kernel_policy,
            "pure_herizon_definition": self.pure_herizon_definition,
            "supported_platforms": [p.to_dict() for p in self.supported_platforms],
            "model_catalog": {
                "source": self.model_catalog_source,
                "sha256": self.model_catalog_sha256,
                "section": MODEL_CATALOG_SECTION,
            },
            "cited_artifacts": dict(sorted(self.cited_artifacts.items())),
            "non_novelties": list(self.non_novelties),
            "novelty_claim_authorized": NOVELTY_CLAIM_AUTHORIZED,
            "declared": self.is_declared,
            "digest": self.digest(),
            "citation": self.citation(),
        }


class VerifyOutcome(str, Enum):
    MATCH = "MATCH"
    DRIFT = "DRIFT"
    MISSING = "MISSING"
    NOT_CHECKED = "NOT_CHECKED"


def _require_digest(label: str, value: object) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise LineageError(f"{label} must be a lowercase sha256 hex digest, got {value!r}")


def cited_digest(root: object, relpath: str) -> str:
    """The sha256 a record should carry for ``relpath`` — read, never remembered."""
    path = Path(root) / relpath
    if not path.is_file():
        raise LineageError(f"cited artifact is not a readable file: {relpath}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _platforms() -> tuple[ProductPlatform, ...]:
    """The declared support matrix, stated at the evidence level actually reached.

    No platform is ``QUALIFIED``.  The September 7 baseline record holds installed and
    bootable acceptance open, and this lane has added no observed-installed or
    observed-boot evidence since, so Windows is ``DECLARED`` and the image is
    ``NOT_CHECKED``.
    """
    return (
        ProductPlatform(
            name="Windows (installed Local Intelligence / Herizon desktop)",
            status=PlatformStatus.DECLARED,
            evidence=(
                "docs/verification/2026-09-07-herizon-hz001-004-baseline.md "
                "(installed package identity; installed acceptance open)"
            ),
            requires=("HZ-039-043 installed integrated acceptance",),
        ),
        ProductPlatform(
            name="Herizon OS Linux image (bootable distribution)",
            status=PlatformStatus.NOT_CHECKED,
            evidence=(
                "docs/portfolio/LINUX_SPEC.md maturity table ('NOT BUILT in audited "
                "roots'); HZ-048-052"
            ),
            requires=(
                "HZ-044 base selection",
                "HZ-048-052 image, installer, update and recovery",
            ),
        ),
        ProductPlatform(
            name="Ubuntu 24.04 WSL operator environment",
            status=PlatformStatus.DECLARED,
            evidence=(
                "docs/portfolio/LINUX_SPEC.md ('RUNNABLE / PREFLIGHT PASS'); a WSL "
                "launcher is explicitly not the distribution (same file)"
            ),
            requires=("nothing: this is not the distribution platform",),
        ),
        ProductPlatform(
            name="Intel/CPU-specialization and external-display devices",
            status=PlatformStatus.FUTURE,
            evidence="docs/portfolio/ACCEPTANCE_AND_DECISIONS.md D10 (device absent/unverified)",
            requires=("separate device decision and HZ-056-058 qualification",),
        ),
    )


def declared_lineage(
    *,
    model_catalog_sha256: str,
    cited_artifacts: Mapping[str, str] | None = None,
) -> DeclaredLineage:
    """Build the record with the caller's freshly read digests."""
    _require_digest("model_catalog_sha256", model_catalog_sha256)
    return DeclaredLineage(
        product=PRODUCT_NAME,
        maintained_distro=MAINTAINED_DISTRO_DECLARATION,
        upstream_project=UPSTREAM_PROJECT_DECLARATION,
        kernel_policy=KERNEL_POLICY_DECLARATION,
        pure_herizon_definition=PURE_HERIZON_DECLARATION,
        supported_platforms=_platforms(),
        model_catalog_source=MODEL_CATALOG_SOURCE,
        model_catalog_sha256=model_catalog_sha256,
        cited_artifacts=dict(cited_artifacts or {}),
        non_novelties=(
            "not claimed to be the first AI OS (D16: prior art exists)",
            "not claimed to be history's first AI operating system",
            "not claimed to run any app, every app or every game (HZ-069 route passports)",
            "not claimed to be fully autonomous: consequential effects keep their authority gate",
            "not claimed to have authored the Linux kernel (D15)",
            "not claimed to be a qualified public release (the HZ-074 verdict is open)",
        ),
    )


def resolve_model_catalog(root: object) -> str:
    """The current sha256 of ``MODEL_DOSSIER.md`` under ``root``.

    Absent is an error, not a remembered digest: a recited value is how a lineage record
    ends up certifying a file that no longer exists.
    """
    path = Path(root) / MODEL_CATALOG_SOURCE
    if not path.is_file():
        raise LineageError(
            f"{MODEL_CATALOG_SOURCE} is not readable under {root}; the model catalog "
            "identity is NOT_CHECKED and no product claim may rest on it"
        )
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(root: object, lineage: DeclaredLineage) -> tuple[tuple[str, str], ...]:
    """Recompute every cited digest under ``root``.

    Returns ``(path, outcome)`` pairs, including the model catalog itself.  A ``None``
    root yields one ``NOT_CHECKED`` row rather than an empty tuple: "nothing to compare"
    must never read as "everything compared clean".
    """
    if root is None:
        return (("«no root supplied»", VerifyOutcome.NOT_CHECKED.value),)
    cited: dict[str, str] = dict(lineage.cited_artifacts)
    cited.setdefault(lineage.model_catalog_source, lineage.model_catalog_sha256)
    rows: list[tuple[str, str]] = []
    for relpath, declared in sorted(cited.items()):
        path = Path(root) / relpath
        if not path.is_file():
            rows.append((relpath, VerifyOutcome.MISSING.value))
            continue
        observed = hashlib.sha256(path.read_bytes()).hexdigest()
        outcome = VerifyOutcome.MATCH if observed == declared else VerifyOutcome.DRIFT
        rows.append((relpath, outcome.value))
    return tuple(rows)


def _default_lineage() -> DeclaredLineage | None:
    root = Path(__file__).resolve().parents[2]
    try:
        catalog = resolve_model_catalog(root)
        artifacts = {
            rel: cited_digest(root, rel)
            for rel in (
                "docs/portfolio/VISION_AND_ROADMAP.md",
                "docs/portfolio/ACCEPTANCE_AND_DECISIONS.md",
                "docs/portfolio/LINUX_SPEC.md",
            )
        }
    except (LineageError, OSError):
        return None
    return declared_lineage(model_catalog_sha256=catalog, cited_artifacts=artifacts)


#: Resolved from the shipping repository.  ``None`` means a cited artifact could not be
#: read, and every product claim is then refused for want of a declared lineage.
DECLARED_LINEAGE: DeclaredLineage | None = _default_lineage()
