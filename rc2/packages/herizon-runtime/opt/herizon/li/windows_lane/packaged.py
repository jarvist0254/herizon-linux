"""HZ-039 -- the installed-integrated-acceptance *comparison harness*.

Requirement being served (``docs/portfolio/WINDOWS_SPEC.md``, "Package and maintenance
gate", and ``docs/verification/2026-09-06-jarvis-mvp-acceptance.md`` gate item 5/9): the
installed package must behave like the dev tree over *declared surfaces*, and the record
must be honest about which side of that comparison was actually observed.

This module is a harness, not an acceptance claim.  The decisive property is:

    no installed-run evidence  ->  every row ``NOT_CHECKED`` with one exact reason

and that is enforced by a dataclass invariant (:class:`ParityReport` refuses to be
constructed with a ``PASS`` overall verdict when it holds no evidence), so a PASS cannot
be produced by forgetting to pass the evidence argument.  Hashing the installed
executable is *package identity* evidence and is kept in a separate record
(:class:`PackageIdentityCheck`) that :class:`ParityReport` will not accept as a
substitute -- the acceptance ledger says plainly "No ``NOT_CHECKED`` row may be promoted
from source-only or mock-only evidence."

Nothing here launches, attaches to, or otherwise touches the installed application, any
running operator process, a model, or the GPU.  :func:`collect_installed_evidence`
refuses by default and, even when a human authorizes it, only assembles surfaces an
operator-supplied ``collector`` callable has already captured; the harness has no
launch path to reach for.  That mirrors the existing interlock in
``desktop/tests/e2e/app.spec.ts`` (``packagedExecutable && !packagedE2EReady`` returns
before launch).

stdlib only; Python 3.10 and 3.12.
"""
from __future__ import annotations

import collections.abc
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

from li.hz.receipt import RECEIPT_SCHEMA_VERSION
from li.hz.values import canonical_digest, parse_iso8601_utc
from li.baseline.scope import installed_program_dir

PASS = "PASS"
PARTIAL = "PARTIAL"
FAIL = "FAIL"
NOT_CHECKED = "NOT_CHECKED"

#: The four verdicts this lane may write.  There is no SKIPPED here: an unexercised
#: surface is ``NOT_CHECKED`` with a reason, per ``tests/hz/conftest.py``.
VERDICTS: frozenset[str] = frozenset({PASS, PARTIAL, FAIL, NOT_CHECKED})

#: The exact reason text put on *every* row when no installed-run evidence exists.
#: Kept as one constant so a report cannot vary the excuse per surface.
NO_INSTALLED_EVIDENCE_REASON = (
    "no installed-run evidence was collected; the installed package was not "
    "exercised, so this surface is unobserved on the installed side (HZ-039)"
)

SURFACE_NOT_IN_EVIDENCE_REASON = (
    "the installed-run evidence does not carry this surface; unobserved is "
    "NOT_CHECKED, not equal"
)

#: The declared package under test.  These are the identity facts handed to this lane;
#: they are *inputs to compare against*, not a location this module may execute.
INSTALLED_EXECUTABLE_PATH = str(installed_program_dir() / "Local Intelligence.exe")
INSTALLED_SIZE_BYTES = 245_625_344
INSTALLED_SHA256 = "00ccacd08eee65dc93744cb07f56490190adcd18586357c7da18a4aacdb5c281"
INSTALLED_VERSION = "local-intelligence-installed"

IDENTITY_KINDS: frozenset[str] = frozenset({"installed", "dev_tree"})
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")

#: ``li/factory_adapter.py`` keeps its envelope schema as a literal inside
#: ``_envelope``; this lane pins the string here and asserts its presence in that
#: source read-only (``tests/hz/test_windows_lane.py``) so the two cannot drift.
FACTORY_TASK_ENVELOPE_SCHEMA = "factory/task_envelope/v1"


class InstalledEvidenceRefusal(RuntimeError):
    """Raised instead of collecting.  Carries the code a receipt would name."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


class ParityContractError(ValueError):
    """A report that would misrepresent what was observed cannot be constructed."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest_file(path: Path | str, *, chunk: int = 1 << 20) -> str:
    """Lower-case hex SHA-256 of a file, read-only.  Identity, never acceptance."""
    target = Path(path)
    digest = hashlib.sha256()
    with target.open("rb") as stream:
        for block in iter(lambda: stream.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


# --------------------------------------------------------------------------------------
# Identities
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PackageIdentity:
    """Which side of the comparison a set of surfaces came from.

    ``sha256`` is the lower-case hex of the executable for an installed identity and of
    the source-tree digest for a dev-tree identity; either way it is what makes an
    :class:`InstalledEvidence` attributable to exactly one package.
    """

    kind: str
    label: str
    root: str
    sha256: str
    version: str
    size_bytes: int | None = None

    def __post_init__(self) -> None:
        if self.kind not in IDENTITY_KINDS:
            raise ValueError(f"kind must be one of {sorted(IDENTITY_KINDS)}")
        if not isinstance(self.sha256, str) or not _DIGEST_RE.match(self.sha256):
            raise ValueError("sha256 must be 64 lower-case hex characters")
        for name in ("label", "root", "version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        if self.size_bytes is not None:
            if isinstance(self.size_bytes, bool) or not isinstance(self.size_bytes, int):
                raise ValueError("size_bytes must be an int or None")
            if self.size_bytes < 0:
                raise ValueError("size_bytes must not be negative")
        if self.kind == "installed" and self.size_bytes is None:
            raise ValueError(
                "an installed identity must declare the package size, or the digest "
                "it reports cannot be tied to a byte count"
            )

    @property
    def identity_digest(self) -> str:
        return canonical_digest(
            {
                "kind": self.kind,
                "label": self.label,
                "root": str(self.root),
                "sha256": self.sha256,
                "version": self.version,
                "size_bytes": self.size_bytes,
            }
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "label": self.label,
            "root": str(self.root),
            "sha256": self.sha256,
            "version": self.version,
            "size_bytes": self.size_bytes,
            "identity_digest": self.identity_digest,
        }


def declared_installed_identity(
    *, path: str = INSTALLED_EXECUTABLE_PATH, sha256: str = INSTALLED_SHA256,
    size_bytes: int = INSTALLED_SIZE_BYTES, version: str = INSTALLED_VERSION,
) -> PackageIdentity:
    """The identity this lane was handed.  Declared, not observed."""
    return PackageIdentity(
        kind="installed", label="Local Intelligence (installed)",
        root=path, sha256=sha256, version=version, size_bytes=size_bytes,
    )


@dataclass(frozen=True)
class PackageIdentityCheck:
    """Read-only *identity* evidence about bytes on disk.

    This is deliberately a different type from :class:`InstalledEvidence`: matching
    hashes proves the package is the one declared, and proves nothing about how it
    behaves.  :class:`ParityReport` will not accept this in place of an installed run.
    """

    identity: PackageIdentity
    observed_sha256: str | None
    observed_size_bytes: int | None
    readable: bool
    matched: bool
    reason: str

    def to_public_dict(self) -> dict[str, object]:
        return {
            "declared_sha256": self.identity.sha256,
            "observed_sha256": self.observed_sha256,
            "declared_size_bytes": self.identity.size_bytes,
            "observed_size_bytes": self.observed_size_bytes,
            "readable": self.readable,
            "matched": self.matched,
            "certifies_behaviour": False,
            "reason": self.reason,
        }


def check_package_identity(identity: PackageIdentity, *, path: Path | str | None = None) -> PackageIdentityCheck:
    """Hash the declared bytes if they are readable; never execute them."""
    target = Path(path if path is not None else identity.root)
    if not target.is_file():
        return PackageIdentityCheck(
            identity, None, None, False, False,
            f"{target} is not a readable file, so the declared identity is unverified",
        )
    observed_size = target.stat().st_size
    if identity.size_bytes is not None and observed_size != identity.size_bytes:
        return PackageIdentityCheck(
            identity, None, observed_size, True, False,
            f"size differs: declared {identity.size_bytes}, observed {observed_size}",
        )
    observed = digest_file(target)
    matched = observed == identity.sha256
    return PackageIdentityCheck(
        identity, observed, observed_size, True, matched,
        "declared digest and size match the bytes on disk (identity only)"
        if matched
        else f"digest differs: declared {identity.sha256}, observed {observed}",
    )


# --------------------------------------------------------------------------------------
# Declared surfaces
# --------------------------------------------------------------------------------------

SURFACE_KINDS: frozenset[str] = frozenset(
    {"contract_versions", "capability_ids", "model_route_ids", "schema_versions"}
)


@dataclass(frozen=True)
class Surface:
    """One declared comparison surface and the collector that reads it from a tree.

    ``collect`` is injected, so the same surface definition runs against the dev tree
    here and against whatever an installed run exposes.
    """

    name: str
    kind: str
    collect: Callable[[], Sequence[str]]
    evidence_ref: str

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("name is required")
        if self.kind not in SURFACE_KINDS:
            raise ValueError(f"kind must be one of {sorted(SURFACE_KINDS)}")
        if not callable(self.collect):
            raise ValueError("collect must be callable")
        if not isinstance(self.evidence_ref, str) or not self.evidence_ref.strip():
            raise ValueError("evidence_ref is required")
        if not self.evidence_ref.startswith("surface://"):
            raise ValueError("evidence_ref must be a surface:// reference")

    def read(self) -> tuple[str, ...]:
        """Snapshot the surface as a sorted, de-duplicated tuple of ids."""
        raw = self.collect()
        if isinstance(raw, (str, bytes)) or not isinstance(raw, collections.abc.Sequence):
            raise TypeError(f"surface {self.name} must collect a sequence of strings")
        values: list[str] = []
        for item in raw:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"surface {self.name} produced a non-string id")
            values.append(item.strip())
        if len(values) != len(set(values)):
            raise ValueError(f"surface {self.name} produced duplicate ids")
        return tuple(sorted(values))


def _capability_ids() -> tuple[str, ...]:
    from li.capabilities.broker import CapabilityBroker

    return tuple(str(row["capability_id"]) for row in CapabilityBroker().discover())


def _contract_versions() -> tuple[str, ...]:
    from li.capabilities.action_service import PROPOSAL_SCHEMA_VERSION
    from li.capabilities.broker import CapabilityBroker
    from li.capabilities.file_transaction_contracts import TRANSACTION_SCHEMA_VERSION
    from li.resources.checkpoint import CHECKPOINT_SCHEMA, WORKLOAD_SCHEMA
    from li.work_archive_bundle import WORK_ARCHIVE_VERSION

    return (
        CapabilityBroker.VERSION,
        PROPOSAL_SCHEMA_VERSION,
        TRANSACTION_SCHEMA_VERSION,
        WORK_ARCHIVE_VERSION,
        CHECKPOINT_SCHEMA,
        WORKLOAD_SCHEMA,
        FACTORY_TASK_ENVELOPE_SCHEMA,
    )


def _schema_versions() -> tuple[str, ...]:
    from li.capabilities.file_transaction_contracts import (
        RECEIPT_SCHEMA_VERSION as FILES_RECEIPT_SCHEMA,
        STEP_RECEIPT_SCHEMA_VERSION as FILES_STEP_RECEIPT_SCHEMA,
        UNDO_SCHEMA_VERSION as FILES_UNDO_SCHEMA,
    )
    from li.cmdrag.manifest import MANIFEST_SCHEMA_VERSION
    from li.errors.collector import COLLECTOR_SCHEMA_VERSION
    from li.errors.redaction import REDACTION_SCHEMA_VERSION
    from li.migration.schema import SCHEMA_VERSION as MIGRATION_SCHEMA_VERSION
    from li.portable_bundle import BUNDLE_VERSION

    return (
        f"hz_receipt_schema={RECEIPT_SCHEMA_VERSION}",
        f"hz_migration_schema={MIGRATION_SCHEMA_VERSION}",
        f"hz_error_schema={COLLECTOR_SCHEMA_VERSION}",
        f"hz_redaction_schema={REDACTION_SCHEMA_VERSION}",
        f"hz_cmdrag_manifest_schema={MANIFEST_SCHEMA_VERSION}",
        f"portable_bundle_version={BUNDLE_VERSION}",
        f"files_receipt_schema={FILES_RECEIPT_SCHEMA}",
        f"files_step_receipt_schema={FILES_STEP_RECEIPT_SCHEMA}",
        f"files_undo_schema={FILES_UNDO_SCHEMA}",
    )


def _model_route_ids() -> tuple[str, ...]:
    """Route and operating-profile ids declared by ``config/operating_profiles_v1.json``."""
    import json

    path = Path(__file__).resolve().parents[2] / "config" / "operating_profiles_v1.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    profiles = payload.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        raise ValueError(f"{path} declares no operating profiles")
    ids: list[str] = []
    routes: list[str] = []
    for profile in profiles:
        if not isinstance(profile, dict):
            raise ValueError(f"{path} has a non-object profile entry")
        pid = profile.get("id")
        route = profile.get("base_route")
        if not isinstance(pid, str) or not pid.strip():
            raise ValueError(f"{path} has a profile without an id")
        ids.append(pid.strip())
        if isinstance(route, str) and route.strip():
            routes.append(route.strip())
    return tuple(
        [f"route:{route}" for route in dict.fromkeys(routes)]
        + [f"profile:{pid}" for pid in dict.fromkeys(ids)]
    )


DEFAULT_SURFACES: tuple[Surface, ...] = (
    Surface(
        name="capability_ids", kind="capability_ids", collect=_capability_ids,
        evidence_ref="surface://li.capabilities.broker/discover",
    ),
    Surface(
        name="contract_versions", kind="contract_versions", collect=_contract_versions,
        evidence_ref="surface://li.capabilities+resources+baseline/schema-constants",
    ),
    Surface(
        name="model_route_ids", kind="model_route_ids", collect=_model_route_ids,
        evidence_ref="surface://config/operating_profiles_v1.json",
    ),
    Surface(
        name="schema_versions", kind="schema_versions", collect=_schema_versions,
        evidence_ref="surface://li.hz+migration+errors+cmdrag+portable_bundle/versions",
    ),
)


def collect_dev_tree_surfaces(
    surfaces: Sequence[Surface] = DEFAULT_SURFACES,
) -> dict[str, tuple[str, ...]]:
    """Read every declared surface out of the tree this module was imported from."""
    if not surfaces:
        raise ValueError("at least one surface must be declared")
    names = [surface.name for surface in surfaces]
    if len(names) != len(set(names)):
        raise ValueError("surface names must be unique")
    return {surface.name: surface.read() for surface in surfaces}


# --------------------------------------------------------------------------------------
# Installed-run evidence
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class InstalledEvidence:
    """What an authorized installed run reported, keyed by surface name.

    Construction requires an *installed* identity and a ``source`` naming the run it
    came from, so evidence cannot be manufactured from a dev-tree import.
    """

    identity: PackageIdentity
    surfaces: Mapping[str, tuple[str, ...]]
    captured_at: str
    collector: str
    source: str

    def __post_init__(self) -> None:
        if not isinstance(self.identity, PackageIdentity):
            raise TypeError("identity must be a PackageIdentity")
        if self.identity.kind != "installed":
            raise ValueError(
                "installed-run evidence must carry an installed identity; a dev-tree "
                "identity cannot evidence the installed side"
            )
        if not isinstance(self.surfaces, collections.abc.Mapping):
            raise ValueError("surfaces must be a mapping of name to id tuple")
        for name, value in self.surfaces.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("surface names must be non-empty strings")
            if isinstance(value, (str, bytes)) or not isinstance(
                value, collections.abc.Sequence
            ):
                raise ValueError(f"surface {name} must be a sequence of ids")
            if any(not isinstance(item, str) or not item.strip() for item in value):
                raise ValueError(f"surface {name} has a non-string id")
        if not isinstance(self.collector, str) or not self.collector.strip():
            raise ValueError("collector must name the human-supplied collector")
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("source must name the installed run this came from")
        if not self.source.startswith("installed-run://"):
            raise ValueError(
                "source must be an installed-run:// reference; anything else is "
                "source-only or mock-only evidence and may not promote a row"
            )
        parse_iso8601_utc(self.captured_at)

    @property
    def surfaces_complete(self) -> bool:
        return bool(self.surfaces)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "identity": self.identity.to_public_dict(),
            "surfaces": {key: list(value) for key, value in sorted(self.surfaces.items())},
            "captured_at": self.captured_at,
            "collector": self.collector,
            "source": self.source,
        }


Collector = Callable[[Sequence[Surface]], Mapping[str, Sequence[str]]]


def collect_installed_evidence(
    identity: PackageIdentity,
    *,
    surfaces: Sequence[Surface] = DEFAULT_SURFACES,
    authorized: bool = False,
    collector: Collector | None = None,
    collector_name: str = "operator-supplied",
    source: str = "installed-run://unattributed",
    captured_at: str | None = None,
) -> InstalledEvidence:
    """Assemble installed-run evidence -- and refuse unless a human authorized it.

    The default is refusal, checked before anything else happens.  Even authorized, this
    function never launches the installed executable, never attaches to a running
    operator process and never loads a model: it only calls the ``collector`` an operator
    supplies after they have exercised the installed package, and validates what comes
    back.  A refusal is the honest state of HZ-039 on this workstation.
    """
    if authorized is not True:
        raise InstalledEvidenceRefusal(
            "HZ_INSTALLED_EVIDENCE_NOT_AUTHORIZED",
            "collecting installed-run evidence requires an explicit authorized=True "
            "from a human; this lane does not launch, attach to or restart the "
            "installed package or any operator process by default",
        )
    if not isinstance(identity, PackageIdentity):
        raise TypeError("identity must be a PackageIdentity")
    if identity.kind != "installed":
        raise InstalledEvidenceRefusal(
            "HZ_INSTALLED_EVIDENCE_IDENTITY_KIND",
            f"identity kind {identity.kind!r} is not an installed package identity",
        )
    if collector is None:
        raise InstalledEvidenceRefusal(
            "HZ_INSTALLED_EVIDENCE_NO_COLLECTOR",
            "no installed run has been exercised and no operator collector was "
            "supplied; this harness will not start the installed executable itself",
        )
    reported = collector(tuple(surfaces))
    if not isinstance(reported, collections.abc.Mapping) or not reported:
        raise InstalledEvidenceRefusal(
            "HZ_INSTALLED_EVIDENCE_EMPTY",
            "the authorized collector returned no surfaces, which is NOT_CHECKED "
            "rather than evidence",
        )
    known = {surface.name for surface in surfaces}
    unknown = sorted(set(str(key) for key in reported) - known)
    if unknown:
        raise InstalledEvidenceRefusal(
            "HZ_INSTALLED_EVIDENCE_UNDECLARED_SURFACE",
            f"collector reported undeclared surfaces {unknown}; only declared surfaces "
            "may enter a parity report",
        )
    uncovered = sorted(known - {str(key) for key in reported})
    if uncovered:
        raise InstalledEvidenceRefusal(
            "HZ_INSTALLED_EVIDENCE_INCOMPLETE",
            f"the authorized collector did not report {uncovered}; partial evidence may "
            "not be recorded as an installed run",
        )
    normalized = {
        str(key): tuple(str(item).strip() for item in value)
        for key, value in reported.items()
    }
    for name, value in normalized.items():
        if any(not item for item in value):
            raise InstalledEvidenceRefusal(
                "HZ_INSTALLED_EVIDENCE_BLANK_ID",
                f"surface {name} reported a blank id, which is not evidence",
            )
    return InstalledEvidence(
        identity=identity,
        surfaces=normalized,
        captured_at=captured_at or utc_now_iso(),
        collector=collector_name,
        source=source,
    )


# --------------------------------------------------------------------------------------
# The parity report
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ParityRow:
    """One surface, both sides, one verdict, one reason."""

    surface: str
    kind: str
    dev_values: tuple[str, ...]
    installed_values: tuple[str, ...] | None
    verdict: str
    reason: str
    evidence_ref: str
    missing: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.verdict not in VERDICTS:
            raise ValueError(f"verdict must be one of {sorted(VERDICTS)}")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("every row must carry a reason, including a PASS")
        if self.installed_values is None and self.verdict != NOT_CHECKED:
            raise ParityContractError(
                f"row {self.surface}: an unobserved installed side cannot be "
                f"{self.verdict}; it is NOT_CHECKED"
            )
        if self.verdict == NOT_CHECKED and self.installed_values is not None:
            raise ParityContractError(
                f"row {self.surface}: NOT_CHECKED requires an absent installed side"
            )
        if self.installed_values is not None:
            overlap = set(self.dev_values) & set(self.installed_values)
            if self.verdict == PASS and (self.missing or self.extra):
                raise ParityContractError(
                    f"row {self.surface}: a PASS may not carry missing or extra ids"
                )
            if self.verdict == PARTIAL and not (self.missing or self.extra):
                raise ParityContractError(
                    f"row {self.surface}: PARTIAL requires an asymmetric difference"
                )
            if self.verdict == FAIL and not self.missing:
                raise ParityContractError(
                    f"row {self.surface}: FAIL requires at least one dev-tree id the "
                    "installed side does not declare"
                )
            if self.verdict == PASS and self.installed_values != self.dev_values:
                raise ParityContractError(
                    f"row {self.surface}: PASS requires exact set equality"
                )
            if self.verdict == PASS and not overlap:
                raise ParityContractError(
                    f"row {self.surface}: an empty intersection is never a PASS"
                )
        if self.missing and set(self.missing) - set(self.dev_values):
            raise ValueError("missing ids must come from the dev-tree side")
        if self.extra and set(self.extra) - set(self.installed_values or ()):
            raise ValueError("extra ids must come from the installed side")

    def to_public_dict(self) -> dict[str, object]:
        return {
            "surface": self.surface,
            "kind": self.kind,
            "verdict": self.verdict,
            "reason": self.reason,
            "evidence_ref": self.evidence_ref,
            "dev_values": list(self.dev_values),
            "installed_values": None if self.installed_values is None else list(self.installed_values),
            "missing_in_installed": list(self.missing),
            "extra_in_installed": list(self.extra),
        }


def _row_for(
    surface: Surface,
    dev_values: Sequence[str],
    evidence: InstalledEvidence | None,
) -> ParityRow:
    dev = tuple(dev_values)
    if evidence is None:
        return ParityRow(
            surface=surface.name, kind=surface.kind, dev_values=dev,
            installed_values=None, verdict=NOT_CHECKED,
            reason=NO_INSTALLED_EVIDENCE_REASON, evidence_ref=surface.evidence_ref,
        )
    installed = evidence.surfaces.get(surface.name)
    if installed is None:
        return ParityRow(
            surface=surface.name, kind=surface.kind, dev_values=dev,
            installed_values=None, verdict=NOT_CHECKED,
            reason=SURFACE_NOT_IN_EVIDENCE_REASON.format(surface=surface.name),
            evidence_ref=surface.evidence_ref,
        )
    missing = tuple(sorted(set(dev) - set(installed)))
    extra = tuple(sorted(set(installed) - set(dev)))
    if not missing and not extra:
        verdict, reason = PASS, "installed-run surface set is exactly the dev-tree set"
    elif missing:
        verdict = FAIL
        reason = (
            "the installed run does not declare "
            f"{len(missing)} dev-tree id(s) on this surface: {list(missing)[:5]}"
        )
    else:
        verdict = PARTIAL
        reason = (
            "the installed run declares "
            f"{len(extra)} id(s) the dev tree does not: {list(extra)[:5]}"
        )
    return ParityRow(
        surface=surface.name, kind=surface.kind, dev_values=dev,
        installed_values=tuple(installed), verdict=verdict, reason=reason,
        evidence_ref=surface.evidence_ref, missing=missing, extra=extra,
    )


@dataclass(frozen=True)
class ParityReport:
    """The HZ-039 record.  Its overall verdict can only be PASS with evidence."""

    dev_identity: PackageIdentity
    installed_identity: PackageIdentity
    rows: tuple[ParityRow, ...]
    overall: str
    evidence: InstalledEvidence | None
    package_identity_check: PackageIdentityCheck | None
    generated_at: str

    def __post_init__(self) -> None:
        if not self.rows:
            raise ParityContractError("a parity report needs at least one declared surface")
        names = [row.surface for row in self.rows]
        if len(names) != len(set(names)):
            raise ParityContractError("duplicate surface rows in one report")
        if self.dev_identity.kind != "dev_tree":
            raise ValueError("the dev side requires a dev_tree identity")
        if self.installed_identity.kind != "installed":
            raise ValueError("the installed side requires an installed identity")
        if self.evidence is not None:
            if self.evidence.identity.identity_digest != self.installed_identity.identity_digest:
                raise ParityContractError(
                    "installed-run evidence is attributed to a different package "
                    "identity than the report names"
                )
            covered = set(self.evidence.surfaces)
            unbacked = [row.surface for row in self.rows if row.surface not in covered]
            if unbacked:
                raise ParityContractError(
                    f"report claims evidence while {unbacked} went uncollected"
                )
        expected = _overall(tuple(row.verdict for row in self.rows), self.evidence is not None)
        if self.overall != expected:
            raise ParityContractError(
                f"overall verdict {self.overall!r} contradicts the rows, which give {expected!r}"
            )
        if self.overall == PASS and self.evidence is None:
            raise ParityContractError(
                "an installed parity PASS without installed-run evidence is the "
                "overclaim this harness exists to prevent"
            )

    @property
    def evidence_backed(self) -> bool:
        return self.evidence is not None

    def verdicts(self) -> dict[str, str]:
        return {row.surface: row.verdict for row in self.rows}

    def row(self, surface: str) -> ParityRow | None:
        for candidate in self.rows:
            if candidate.surface == surface:
                return candidate
        return None

    @property
    def report_digest(self) -> str:
        return canonical_digest(self.to_public_dict())

    def to_public_dict(self) -> dict[str, object]:
        return {
            "requirement": "HZ-039 installed integrated acceptance",
            "overall": self.overall,
            "evidence_backed": self.evidence_backed,
            "dev_identity": self.dev_identity.to_public_dict(),
            "installed_identity": self.installed_identity.to_public_dict(),
            "installed_evidence": None if self.evidence is None else self.evidence.to_public_dict(),
            "package_identity_check": (
                None
                if self.package_identity_check is None
                else self.package_identity_check.to_public_dict()
            ),
            "rows": [row.to_public_dict() for row in self.rows],
            "generated_at": self.generated_at,
        }

    def render(self) -> str:
        lines = [
            f"HZ-039 parity: overall {self.overall} "
            f"(evidence_backed={self.evidence_backed})",
            f"  dev       {self.dev_identity.label} @ {self.dev_identity.sha256[:12]}",
            f"  installed {self.installed_identity.label} @ {self.installed_identity.sha256[:12]}",
        ]
        width = max(len(row.surface) for row in self.rows)
        for row in self.rows:
            installed = "-" if row.installed_values is None else str(len(row.installed_values))
            lines.append(
                f"  {row.surface:<{width}} {row.verdict:<11} dev={len(row.dev_values):<3} "
                f"installed={installed:<3} {row.reason}"
            )
        return "\n".join(lines)


def _overall(verdicts: Sequence[str], has_evidence: bool) -> str:
    if not has_evidence:
        # Without an installed run there is no installed side to grade, whatever the
        # dev-tree rows say.  This is the requirement, not a default.
        return NOT_CHECKED
    if FAIL in verdicts:
        return FAIL
    if NOT_CHECKED in verdicts:
        return PARTIAL
    if PARTIAL in verdicts:
        return PARTIAL
    return PASS


def build_parity_report(
    *,
    dev_identity: PackageIdentity,
    installed_identity: PackageIdentity,
    dev_surfaces: Mapping[str, Sequence[str]],
    surfaces: Sequence[Surface] = DEFAULT_SURFACES,
    evidence: InstalledEvidence | None = None,
    package_identity_check: PackageIdentityCheck | None = None,
    generated_at: str | None = None,
) -> ParityReport:
    """Compare declared surfaces, downgrading honestly where the installed side is blank."""
    if package_identity_check is not None:
        if package_identity_check.identity.identity_digest != installed_identity.identity_digest:
            raise ParityContractError(
                "the package identity check belongs to a different identity than the report"
            )
    missing = [surface.name for surface in surfaces if surface.name not in dev_surfaces]
    if missing:
        raise ValueError(f"the dev side did not supply surfaces {missing}")
    rows = tuple(
        _row_for(surface, dev_surfaces[surface.name], evidence) for surface in surfaces
    )
    overall = _overall(tuple(row.verdict for row in rows), evidence is not None)
    return ParityReport(
        dev_identity=dev_identity,
        installed_identity=installed_identity,
        rows=rows,
        overall=overall,
        evidence=evidence,
        package_identity_check=package_identity_check,
        generated_at=generated_at or utc_now_iso(),
    )


def hz039_gate(report: ParityReport) -> dict[str, object]:
    """The post-condition of HZ-039, as data.

    It reports the count of rows in each verdict rather than a single colour, because
    ``scripts/boundary_acceptance.sh`` is right that a gate which claims four surfaces
    while testing none is the overclaim itself.
    """
    counts = {verdict: 0 for verdict in sorted(VERDICTS)}
    for row in report.rows:
        counts[row.verdict] += 1
    return {
        "requirement": "HZ-039",
        "overall": report.overall,
        "row_counts": counts,
        "surfaces_declared": len(report.rows),
        "installed_run_exercised": report.evidence_backed,
        "identity_verified": bool(
            report.package_identity_check is not None and report.package_identity_check.matched
        ),
        "exit_status": 0 if report.overall == PASS else 1,
        "honesty_note": (
            "NOT_CHECKED rows are unexercised installed surfaces, not passing ones; "
            "no installed package was launched by this lane"
        ),
    }


__all__ = [
    "DEFAULT_SURFACES",
    "FACTORY_TASK_ENVELOPE_SCHEMA",
    "FAIL",
    "INSTALLED_EXECUTABLE_PATH",
    "INSTALLED_SHA256",
    "INSTALLED_SIZE_BYTES",
    "InstalledEvidence",
    "InstalledEvidenceRefusal",
    "NO_INSTALLED_EVIDENCE_REASON",
    "NOT_CHECKED",
    "PackageIdentity",
    "PackageIdentityCheck",
    "ParityContractError",
    "ParityReport",
    "ParityRow",
    "PARTIAL",
    "PASS",
    "SURFACE_NOT_IN_EVIDENCE_REASON",
    "Surface",
    "VERDICTS",
    "build_parity_report",
    "check_package_identity",
    "collect_dev_tree_surfaces",
    "collect_installed_evidence",
    "declared_installed_identity",
    "digest_file",
    "hz039_gate",
]
