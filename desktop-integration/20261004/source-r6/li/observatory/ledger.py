"""Best-feature expansion ledger — HZ-057…060 (LINUX_SPEC "Best-feature observatory",
release gate 12, ARCHITECTURE §13 non-negotiables).

*"Compare user outcomes across desktop/developer/lightweight/gaming/accessibility/
security/atomic/rolling distro categories. Each candidate feature records official
source/version/date, user-reported benefit and pain, prototype result, dependencies,
licensing, maintenance burden, accessibility and rollback."*

*"Promote only features solving a specific problem without breaking offline operation or
maintainability. Mark included, optional, experimental, deferred or rejected with
rationale. Avoid a universal 'best of all distros' marketing claim."*

The promotion rule is three gates, evaluated **independently** so a record cannot trade
one gate against another:

``problem``   — the benefit/pain entry names a specific, evidenced problem (not a
                cosmetic preference, not a speculative "nice to have")
``offline``   — an explicit verdict that offline operation is preserved, *measured*
``rollback``  — a rollback plan that exists, is tested, and covers user data

:func:`assess_expansion` reports every gate plus one refusal per missing field.  A
missing field is never defaulted into satisfaction: :class:`ExpansionRecord` accepts
``None`` so the gap is *representable*, and the assessment turns each gap into
``HZ_EXPANSION_MISSING_FIELD:<name>``.  That is the estate's "skipped precondition =
fake PASS" trap, closed at the assessment layer rather than by trusting a builder.

Nothing here builds, downloads or imports an expansion.  The ledger records evidence and
refuses claims; :func:`promotion_claim` additionally refuses the universal
"best of all distros" phrasing the spec bans.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Mapping, Optional

from li.hz.values import BusinessValueError, parse_iso8601_utc, stable_id
from li.passports.hardware import PassportState, parse_passport_state

__all__ = [
    "BANNED_CLAIM_PHRASES",
    "CATEGORIES",
    "DECISIONS",
    "GATES",
    "MAINTENANCE_SIGNALS",
    "PROMOTABLE_DECISIONS",
    "REQUIRED_FIELDS",
    "SEVERITIES",
    "SOURCE_KINDS",
    "BenefitPain",
    "DependencyFacts",
    "DependencyItem",
    "ExpansionAssessment",
    "ExpansionRecord",
    "LicenseFacts",
    "MaintenanceSignal",
    "OfficialSource",
    "OfflineVerdict",
    "Prototype",
    "Refusal",
    "RollbackPlan",
    "assess_expansion",
    "mark_decision",
    "promotion_claim",
]

#: The distro categories LINUX_SPEC lists for comparison.
CATEGORIES: tuple[str, ...] = (
    "desktop",
    "developer",
    "lightweight",
    "gaming",
    "accessibility",
    "security",
    "atomic",
    "rolling",
)

#: The five marks the spec requires, with rationale.
DECISIONS: tuple[str, ...] = ("included", "optional", "experimental", "deferred", "rejected")

#: The marks that mean "this ships as part of the product or as a choice".
PROMOTABLE_DECISIONS: tuple[str, ...] = ("included", "optional")

#: How real the reported pain is.  The first two can carry a promotion; the last two
#: cannot, which is what "solving a specific problem" means here.
SEVERITIES: tuple[str, ...] = ("blocking", "painful", "cosmetic", "speculative")

REAL_PROBLEM_SEVERITIES: frozenset[str] = frozenset({"blocking", "painful"})

SOURCE_KINDS: tuple[str, ...] = ("upstream_official", "distribution_package", "vendor", "fork", "mirror")

#: Which kinds count as the *official* source the spec asks for.
OFFICIAL_SOURCE_KINDS: frozenset[str] = frozenset({"upstream_official", "distribution_package", "vendor"})

MAINTENANCE_SIGNALS: tuple[str, ...] = ("active", "quiet", "stalled", "unknown")

#: The three promotion gates, named so a refusal can be attributed.
GATES: tuple[str, ...] = ("problem", "offline", "rollback")

#: Every field an assessment reads.  Absent ones become refusals, never defaults.
REQUIRED_FIELDS: tuple[str, ...] = (
    "feature_id",
    "name",
    "category",
    "source",
    "benefit_pain",
    "prototype",
    "dependencies",
    "license",
    "maintenance",
    "rollback",
    "offline",
    "accessibility",
    "decision",
    "rationale",
)

#: Phrases the observatory must never print (§"Avoid a universal 'best of all
#: distros' marketing claim").
BANNED_CLAIM_PHRASES: tuple[str, ...] = (
    "best of all distros",
    "best-of-all-distros",
    "every feature from every distro",
    "no downsides",
    "universally better",
    "works out of the box",
)

_PLACEHOLDER = ("", "-", "n/a", "na", "tbd", "todo", "unknown", "none", "null", "pending", "?")


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _is_filled(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip().lower() not in _PLACEHOLDER
    if isinstance(value, (tuple, list, frozenset, set, dict)):
        return len(value) > 0
    return True


def _tuple_of(value: object, name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (tuple, list)):
        raise ValueError(f"{name} must be a sequence")
    items = tuple(str(item).strip() for item in value)
    if any(not item for item in items):
        raise ValueError(f"{name} entries must be non-empty")
    return items


def _timestamp(value: object, name: str) -> str:
    text = _text(value)
    if not text:
        return ""
    try:
        parse_iso8601_utc(text)
    except BusinessValueError as exc:
        raise ValueError(f"{name}: {exc}") from exc
    return text


@dataclass(frozen=True)
class OfficialSource:
    """Where the idea comes from: project, version, date, and how official it is."""

    project: str = ""
    url: str = ""
    version: str = ""
    published_at: str = ""
    kind: str = "upstream_official"
    observed_at: str = ""
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "project", _text(self.project))
        object.__setattr__(self, "url", _text(self.url))
        object.__setattr__(self, "version", _text(self.version))
        object.__setattr__(self, "published_at", _timestamp(self.published_at, "published_at"))
        object.__setattr__(self, "observed_at", _timestamp(self.observed_at, "observed_at"))
        object.__setattr__(self, "evidence_refs", _tuple_of(self.evidence_refs, "evidence_refs"))
        if self.kind not in SOURCE_KINDS:
            raise ValueError(f"kind must be one of {SOURCE_KINDS}, got {self.kind!r}")

    @property
    def is_official(self) -> bool:
        return self.kind in OFFICIAL_SOURCE_KINDS

    @property
    def declares_version_and_date(self) -> bool:
        return bool(_is_filled(self.version) and _is_filled(self.published_at))


@dataclass(frozen=True)
class BenefitPain:
    """The user-reported benefit and pain, with its evidence and its severity."""

    problem: str = ""
    benefit: str = ""
    pain: str = ""
    severity: str = "speculative"
    affected_personas: tuple[str, ...] = ()
    report_count: int = 0
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "problem", _text(self.problem))
        object.__setattr__(self, "benefit", _text(self.benefit))
        object.__setattr__(self, "pain", _text(self.pain))
        if self.severity not in SEVERITIES:
            raise ValueError(f"severity must be one of {SEVERITIES}, got {self.severity!r}")
        object.__setattr__(self, "affected_personas", _tuple_of(self.affected_personas, "affected_personas"))
        object.__setattr__(self, "evidence_refs", _tuple_of(self.evidence_refs, "evidence_refs"))
        if type(self.report_count) is not int or isinstance(self.report_count, bool):
            raise ValueError("report_count must be an int")
        if self.report_count < 0:
            raise ValueError("report_count cannot be negative")

    @property
    def names_a_real_problem(self) -> bool:
        """A specific, evidenced problem — not a preference, not a hypothesis."""
        return (
            _is_filled(self.problem)
            and self.severity in REAL_PROBLEM_SEVERITIES
            and bool(self.evidence_refs)
            and self.report_count >= 1
            and bool(self.affected_personas)
        )


@dataclass(frozen=True)
class Prototype:
    """What was actually built to test the idea, and what happened."""

    outcome: PassportState = PassportState.NOT_CHECKED
    artifact_ref: str = ""
    result: str = ""
    tested_on: str = ""
    tested_at: str = ""
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "outcome", parse_passport_state(self.outcome))
        object.__setattr__(self, "artifact_ref", _text(self.artifact_ref))
        object.__setattr__(self, "result", _text(self.result))
        object.__setattr__(self, "tested_on", _text(self.tested_on))
        object.__setattr__(self, "tested_at", _timestamp(self.tested_at, "tested_at"))
        object.__setattr__(self, "evidence_refs", _tuple_of(self.evidence_refs, "evidence_refs"))

    @property
    def was_built(self) -> bool:
        return self.outcome is not PassportState.NOT_CHECKED and bool(self.artifact_ref)

    @property
    def succeeded(self) -> bool:
        return self.was_built and self.outcome is PassportState.PASS


@dataclass(frozen=True)
class DependencyItem:
    """One thing this expansion would pull in."""

    name: str = ""
    version_constraint: str = ""
    license_spdx: str = ""
    bundled: bool = False
    offline_self_contained: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _text(self.name))
        object.__setattr__(self, "version_constraint", _text(self.version_constraint))
        object.__setattr__(self, "license_spdx", _text(self.license_spdx))
        if type(self.bundled) is not bool:
            raise ValueError("bundled must be a bool")
        if type(self.offline_self_contained) is not bool:
            raise ValueError("offline_self_contained must be a bool")


@dataclass(frozen=True)
class DependencyFacts:
    """The dependency set, and whether anyone actually audited it."""

    items: tuple[DependencyItem, ...] = ()
    audited: bool = False
    audit_ref: str = ""
    new_services: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        items = tuple(self.items)
        for item in items:
            if not isinstance(item, DependencyItem):
                raise ValueError("dependency entries must be DependencyItem")
        object.__setattr__(self, "items", items)
        object.__setattr__(self, "audited", _flag(self.audited, "audited"))
        object.__setattr__(self, "audit_ref", _text(self.audit_ref))
        object.__setattr__(self, "new_services", _tuple_of(self.new_services, "new_services"))

    @property
    def every_item_has_a_license(self) -> bool:
        return all(_is_filled(item.license_spdx) for item in self.items)

    @property
    def audit_is_recorded(self) -> bool:
        return self.audited and _is_filled(self.audit_ref)


@dataclass(frozen=True)
class LicenseFacts:
    """Licensing, and the redistribution decision the image manifest needs."""

    spdx: str = ""
    redistributable: Optional[bool] = None
    notices: tuple[str, ...] = ()
    source_code_obligation: str = ""
    reviewed_by: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "spdx", _text(self.spdx))
        if self.redistributable is not None and type(self.redistributable) is not bool:
            raise ValueError("redistributable must be a bool or None (None means unreviewed)")
        object.__setattr__(self, "notices", _tuple_of(self.notices, "notices"))
        object.__setattr__(self, "source_code_obligation", _text(self.source_code_obligation))
        object.__setattr__(self, "reviewed_by", _text(self.reviewed_by))


@dataclass(frozen=True)
class MaintenanceSignal:
    """Maintenance burden as observed, never as hoped."""

    state: str = "unknown"
    last_release_at: str = ""
    releases_last_12_months: int = 0
    maintainer_count: int = 0
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.state not in MAINTENANCE_SIGNALS:
            raise ValueError(f"state must be one of {MAINTENANCE_SIGNALS}, got {self.state!r}")
        object.__setattr__(self, "last_release_at", _timestamp(self.last_release_at, "last_release_at"))
        for name in ("releases_last_12_months", "maintainer_count"):
            value = getattr(self, name)
            if type(value) is not int or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative int")
        object.__setattr__(self, "evidence_refs", _tuple_of(self.evidence_refs, "evidence_refs"))

    @property
    def observed(self) -> bool:
        return self.state != "unknown" and bool(self.evidence_refs) and bool(self.last_release_at)


@dataclass(frozen=True)
class RollbackPlan:
    """How this expansion is removed again, and whether that was tested."""

    strategy: str = ""
    tested: bool = False
    covers_user_data: bool = False
    data_safety: str = ""
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "strategy", _text(self.strategy))
        object.__setattr__(self, "tested", _flag(self.tested, "tested"))
        object.__setattr__(self, "covers_user_data", _flag(self.covers_user_data, "covers_user_data"))
        object.__setattr__(self, "data_safety", _text(self.data_safety))
        object.__setattr__(self, "evidence_refs", _tuple_of(self.evidence_refs, "evidence_refs"))

    @property
    def exists(self) -> bool:
        return _is_filled(self.strategy)

    @property
    def proven(self) -> bool:
        """A plan that was actually exercised, and that does not lose the user's data.

        ``tested=True`` alone is not enough: LINUX_SPEC is explicit that a root
        filesystem snapshot does not guarantee database or firmware rollback, so the
        user-data dimension has to be stated.
        """
        return self.exists and self.tested and self.covers_user_data and bool(self.evidence_refs)


@dataclass(frozen=True)
class OfflineVerdict:
    """Whether the expansion preserves offline operation, and how that was established."""

    preserves: Optional[bool] = None
    method: str = ""
    evidence_refs: tuple[str, ...] = ()
    notes: str = ""

    def __post_init__(self) -> None:
        if self.preserves is not None and type(self.preserves) is not bool:
            raise ValueError("preserves must be a bool or None (None means not yet checked)")
        object.__setattr__(self, "method", _text(self.method))
        object.__setattr__(self, "evidence_refs", _tuple_of(self.evidence_refs, "evidence_refs"))
        object.__setattr__(self, "notes", _text(self.notes))

    @property
    def measured(self) -> bool:
        return self.preserves is True and bool(self.method) and bool(self.evidence_refs)


def _flag(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a bool")
    return value


@dataclass(frozen=True)
class ExpansionRecord:
    """One candidate expansion and everything the observatory owes a decision to.

    Fields default to ``None``/empty so an incomplete record is *representable* — that
    is the point.  :meth:`missing_fields` and :func:`assess_expansion` then refuse it;
    no field is defaulted into satisfaction.
    """

    feature_id: str = ""
    name: str = ""
    category: str = ""
    source: Optional[OfficialSource] = None
    benefit_pain: Optional[BenefitPain] = None
    prototype: Optional[Prototype] = None
    dependencies: Optional[DependencyFacts] = None
    license: Optional[LicenseFacts] = None
    maintenance: Optional[MaintenanceSignal] = None
    rollback: Optional[RollbackPlan] = None
    offline: Optional[OfflineVerdict] = None
    accessibility: str = ""
    decision: str = ""
    rationale: str = ""
    decided_at: str = ""
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "feature_id", _text(self.feature_id))
        object.__setattr__(self, "name", _text(self.name))
        object.__setattr__(self, "category", _text(self.category))
        if self.category and self.category not in CATEGORIES:
            raise ValueError(f"category must be one of {CATEGORIES}, got {self.category!r}")
        for name, expected in (
            ("source", OfficialSource),
            ("benefit_pain", BenefitPain),
            ("prototype", Prototype),
            ("dependencies", DependencyFacts),
            ("license", LicenseFacts),
            ("maintenance", MaintenanceSignal),
            ("rollback", RollbackPlan),
            ("offline", OfflineVerdict),
        ):
            value = getattr(self, name)
            if value is not None and not isinstance(value, expected):
                raise ValueError(f"{name} must be a {expected.__name__} or None")
        object.__setattr__(self, "accessibility", _text(self.accessibility))
        object.__setattr__(self, "rationale", _text(self.rationale))
        object.__setattr__(self, "notes", _text(self.notes))
        object.__setattr__(self, "decided_at", _timestamp(self.decided_at, "decided_at"))
        if self.decision and self.decision not in DECISIONS:
            raise ValueError(f"decision must be one of {DECISIONS}, got {self.decision!r}")

    @property
    def record_id(self) -> str:
        return self.feature_id or stable_id("expansion", self.name, self.category)

    def missing_fields(self) -> tuple[str, ...]:
        """Declared fields with no content.  Order is stable (declaration order)."""
        missing = []
        for name in REQUIRED_FIELDS:
            if not _is_filled(getattr(self, name)):
                missing.append(name)
        return tuple(missing)

    def to_evidence_dict(self) -> dict[str, object]:
        """The ledger row, in the order the spec asks a candidate to be recorded."""
        return {
            "feature_id": self.feature_id,
            "name": self.name,
            "category": self.category,
            "official_source": None
            if self.source is None
            else {
                "project": self.source.project,
                "url": self.source.url,
                "version": self.source.version,
                "published_at": self.source.published_at,
                "kind": self.source.kind,
            },
            "benefit_pain": None
            if self.benefit_pain is None
            else {
                "problem": self.benefit_pain.problem,
                "benefit": self.benefit_pain.benefit,
                "pain": self.benefit_pain.pain,
                "severity": self.benefit_pain.severity,
                "reports": self.benefit_pain.report_count,
            },
            "prototype": None
            if self.prototype is None
            else {
                "outcome": self.prototype.outcome.value,
                "artifact_ref": self.prototype.artifact_ref,
                "tested_on": self.prototype.tested_on,
            },
            "dependencies": None
            if self.dependencies is None
            else {
                "count": len(self.dependencies.items),
                "audited": self.dependencies.audited,
            },
            "license": None
            if self.license is None
            else {"spdx": self.license.spdx, "redistributable": self.license.redistributable},
            "maintenance": None if self.maintenance is None else {"state": self.maintenance.state},
            "rollback": None
            if self.rollback is None
            else {"strategy": self.rollback.strategy, "tested": self.rollback.tested},
            "offline": None if self.offline is None else {"preserves": self.offline.preserves},
            "accessibility": self.accessibility,
            "decision": self.decision,
            "rationale": self.rationale,
        }


@dataclass(frozen=True)
class Refusal:
    """One gate's or one field's refusal, with the code automation reads."""

    code: str
    gate: str
    detail: str

    def __post_init__(self) -> None:
        if not _is_filled(self.code):
            raise ValueError("a refusal carries a code")
        if not _is_filled(self.gate) or (
            self.gate not in GATES and self.gate != "evidence"
        ):
            raise ValueError(f"gate must be one of {GATES + ('evidence',)}, got {self.gate!r}")
        object.__setattr__(self, "detail", _text(self.detail))

    def __str__(self) -> str:
        return f"{self.code}: {self.detail}"


MISSING_FIELD = "HZ_EXPANSION_MISSING_FIELD"
PROBLEM_UNNAMED = "HZ_EXPANSION_PROBLEM_UNNAMED"
PROBLEM_NOT_SPECIFIC = "HZ_EXPANSION_PROBLEM_NOT_SPECIFIC"
OFFLINE_UNCHECKED = "HZ_EXPANSION_OFFLINE_UNCHECKED"
OFFLINE_BROKEN = "HZ_EXPANSION_OFFLINE_BROKEN"
ROLLBACK_MISSING = "HZ_EXPANSION_ROLLBACK_MISSING"
ROLLBACK_UNPROVEN = "HZ_EXPANSION_ROLLBACK_UNPROVEN"
SOURCE_NOT_OFFICIAL = "HZ_EXPANSION_SOURCE_NOT_OFFICIAL"
SOURCE_INCOMPLETE = "HZ_EXPANSION_SOURCE_INCOMPLETE"
PROTOTYPE_NOT_BUILT = "HZ_EXPANSION_PROTOTYPE_NOT_BUILT"
DEPENDENCIES_UNAUDITED = "HZ_EXPANSION_DEPENDENCIES_UNAUDITED"
LICENSE_UNREVIEWED = "HZ_EXPANSION_LICENSE_UNREVIEWED"
MAINTENANCE_UNKNOWN = "HZ_EXPANSION_MAINTENANCE_UNKNOWN"
MAINTENANCE_STALLED = "HZ_EXPANSION_MAINTENANCE_STALLED"
ACCESSIBILITY_UNSTATED = "HZ_EXPANSION_ACCESSIBILITY_UNSTATED"
DECISION_RATIONALE_MISSING = "HZ_EXPANSION_DECISION_RATIONALE_MISSING"
BANNED_CLAIM = "HZ_EXPANSION_BANNED_CLAIM"


@dataclass(frozen=True)
class ExpansionAssessment:
    """The result of reading one record against the three gates."""

    feature_id: str
    refusals: tuple[Refusal, ...]
    gate_passed: Mapping[str, bool]
    decision_promotes: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "refusals", tuple(self.refusals))
        status = dict(self.gate_passed)
        if set(status) != set(GATES):
            raise ValueError("an assessment reports every gate in GATES")
        if any(value is not True and value is not False for value in status.values()):
            raise ValueError("a gate reports True or False, never a third value")
        object.__setattr__(self, "gate_passed", status)
        object.__setattr__(self, "decision_promotes", _flag(self.decision_promotes, "decision_promotes"))
        blocked = {refusal.gate for refusal in self.refusals if refusal.gate in GATES}
        for gate in GATES:
            if status[gate] and gate in blocked:
                raise ValueError(f"{gate} cannot pass while a {gate} refusal is recorded")

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(refusal.code for refusal in self.refusals)

    @property
    def missing_fields(self) -> tuple[str, ...]:
        return tuple(
            refusal.detail.split(" ", 2)[1]
            for refusal in self.refusals
            if refusal.code == MISSING_FIELD
        )

    @property
    def eligible(self) -> bool:
        """Every gate passed and nothing refused at all.  This is not a promotion."""

        return all(self.gate_passed[gate] for gate in GATES) and not self.refusals

    @property
    def promoted(self) -> bool:
        """``eligible`` plus a recorded decision that means "this ships"."""

        return self.eligible and self.decision_promotes

    def gate_refusals(self, gate: str) -> tuple[Refusal, ...]:
        if gate not in GATES:
            raise ValueError(f"gate must be one of {GATES}")
        return tuple(refusal for refusal in self.refusals if refusal.gate == gate)

    def statement(self) -> str:
        if self.promoted:
            return f"{self.feature_id}: promoted — all three gates pass with a recorded decision"
        blocked = [gate for gate in GATES if not self.gate_passed[gate]]
        reasons = "; ".join(str(refusal) for refusal in self.refusals)
        return (
            f"{self.feature_id}: not promoted — gates not passed: "
            f"{', '.join(blocked) or 'none'}"
            + (f"; decisions that ship: {'yes' if self.decision_promotes else 'no'}" if not blocked else "")
            + (f"; {reasons}" if reasons else "")
        )


def _gate_problem(record: ExpansionRecord) -> tuple[bool, tuple[Refusal, ...]]:
    entry = record.benefit_pain
    if entry is None:
        return False, (Refusal(PROBLEM_UNNAMED, "problem", "no benefit/pain entry recorded"),)
    if not _is_filled(entry.problem):
        return False, (Refusal(PROBLEM_UNNAMED, "problem", "the entry names no problem"),)
    if entry.severity not in REAL_PROBLEM_SEVERITIES:
        return False, (
            Refusal(
                PROBLEM_NOT_SPECIFIC,
                "problem",
                f"severity '{entry.severity}' is a preference or a hypothesis, not a "
                "specific user-reported problem",
            ),
        )
    if not entry.evidence_refs or entry.report_count < 1 or not entry.affected_personas:
        return False, (
            Refusal(
                PROBLEM_NOT_SPECIFIC,
                "problem",
                "the problem has no report count, no personas and no evidence refs",
            ),
        )
    return True, ()


def _gate_offline(record: ExpansionRecord) -> tuple[bool, tuple[Refusal, ...]]:
    verdict = record.offline
    if verdict is None:
        return False, (Refusal(OFFLINE_UNCHECKED, "offline", "no offline verdict recorded"),)
    if verdict.preserves is False:
        return False, (
            Refusal(OFFLINE_BROKEN, "offline", "the prototype breaks offline operation"),
        )
    if verdict.preserves is None:
        return False, (Refusal(OFFLINE_UNCHECKED, "offline", "offline preservation is not checked"),)
    if not verdict.measured:
        return False, (
            Refusal(
                OFFLINE_UNCHECKED,
                "offline",
                "preserves=True without a method and evidence is an assertion, not a verdict",
            ),
        )
    return True, ()


def _gate_rollback(record: ExpansionRecord) -> tuple[bool, tuple[Refusal, ...]]:
    plan = record.rollback
    if plan is None or not plan.exists:
        return False, (Refusal(ROLLBACK_MISSING, "rollback", "no rollback strategy recorded"),)
    if not plan.proven:
        gaps = []
        if not plan.tested:
            gaps.append("never tested")
        if not plan.covers_user_data:
            gaps.append("does not cover user data")
        if not plan.evidence_refs:
            gaps.append("no evidence")
        return False, (
            Refusal(ROLLBACK_UNPROVEN, "rollback", "rollback plan is " + ", ".join(gaps)),
        )
    return True, ()


def _evidence_refusals(record: ExpansionRecord) -> tuple[Refusal, ...]:
    """The supporting evidence HZ-057…060 requires alongside the three gates."""
    refusals: list[Refusal] = []
    source = record.source
    if source is not None:
        if not source.is_official:
            refusals.append(
                Refusal(
                    SOURCE_NOT_OFFICIAL,
                    "evidence",
                    f"the source is a {source.kind}, not the official source",
                )
            )
        if not source.declares_version_and_date or not _is_filled(source.project) or not _is_filled(source.url):
            refusals.append(
                Refusal(
                    SOURCE_INCOMPLETE,
                    "evidence",
                    "official source must carry project, url, version and date",
                )
            )
    prototype = record.prototype
    if prototype is not None and not prototype.was_built:
        refusals.append(
            Refusal(
                PROTOTYPE_NOT_BUILT,
                "evidence",
                f"prototype outcome is {prototype.outcome.value} with artifact_ref "
                f"'{prototype.artifact_ref or 'unset'}'",
            )
        )
    dependencies = record.dependencies
    if dependencies is not None:
        if not dependencies.audit_is_recorded:
            refusals.append(
                Refusal(DEPENDENCIES_UNAUDITED, "evidence", "the dependency set is unaudited")
            )
        if not dependencies.every_item_has_a_license:
            refusals.append(
                Refusal(
                    DEPENDENCIES_UNAUDITED,
                    "evidence",
                    "at least one dependency carries no license identifier",
                )
            )
    license_facts = record.license
    if license_facts is not None:
        if license_facts.redistributable is not True or not license_facts.notices:
            refusals.append(
                Refusal(
                    LICENSE_UNREVIEWED,
                    "evidence",
                    "redistribution is undecided or the notices are unrecorded",
                )
            )
    maintenance = record.maintenance
    if maintenance is not None:
        if maintenance.state == "unknown" or not maintenance.observed:
            refusals.append(
                Refusal(
                    MAINTENANCE_UNKNOWN,
                    "evidence",
                    "maintenance burden is not observed (no release signal, no evidence)",
                )
            )
        elif maintenance.state == "stalled":
            refusals.append(
                Refusal(MAINTENANCE_STALLED, "evidence", "the upstream is stalled")
            )
    if record.decision in DECISIONS and not _is_filled(record.rationale):
        refusals.append(
            Refusal(
                DECISION_RATIONALE_MISSING,
                "evidence",
                f"a '{record.decision}' mark requires a rationale",
            )
        )
    return tuple(refusals)


def assess_expansion(record: ExpansionRecord) -> ExpansionAssessment:
    """Read one record against the gates.  Refusals are collected, never short-circuited.

    Each gate is evaluated on its own, so breaking ``offline`` leaves ``problem`` and
    ``rollback`` reporting their real state — that independence is the point of the
    three-gate rule.  A field with no content produces
    ``HZ_EXPANSION_MISSING_FIELD`` and blocks the gate that would have read it: an
    absent precondition is never treated as satisfied.
    """
    if not isinstance(record, ExpansionRecord):
        raise ValueError("assess_expansion takes an ExpansionRecord")
    refusals: list[Refusal] = [
        Refusal(MISSING_FIELD, "evidence", f"field {name} is not recorded")
        for name in record.missing_fields()
    ]
    problem_ok, problem_refusals = _gate_problem(record)
    offline_ok, offline_refusals = _gate_offline(record)
    rollback_ok, rollback_refusals = _gate_rollback(record)
    if not problem_ok:
        refusals.extend(problem_refusals)
    if not offline_ok:
        refusals.extend(offline_refusals)
    if not rollback_ok:
        refusals.extend(rollback_refusals)
    refusals.extend(_evidence_refusals(record))
    if not _is_filled(record.accessibility):
        refusals.append(
            Refusal(
                ACCESSIBILITY_UNSTATED,
                "evidence",
                "the accessibility consequence of this expansion is not stated",
            )
        )
    return ExpansionAssessment(
        feature_id=record.record_id,
        refusals=tuple(refusals),
        gate_passed={
            "problem": problem_ok,
            "offline": offline_ok,
            "rollback": rollback_ok,
        },
        decision_promotes=record.decision in PROMOTABLE_DECISIONS,
    )


def mark_decision(
    record: ExpansionRecord, decision: str, rationale: str, decided_at: str = ""
) -> ExpansionRecord:
    """Mark one of the five states, with the rationale the spec requires.

    ``decision`` and ``rationale`` are validated here so an unmarked record cannot be
    promoted by a later edit of the assessment.
    """
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {DECISIONS}, got {decision!r}")
    if not _is_filled(rationale):
        raise ValueError(f"a '{decision}' mark requires a rationale")
    return replace(
        record, decision=decision, rationale=rationale.strip(), decided_at=_timestamp(decided_at, "decided_at")
    )


def promotion_claim(record: ExpansionRecord, assessment: Optional[ExpansionAssessment] = None) -> str:
    """The sentence the observatory may print about a record — or the refusal.

    Refused when the record was not promoted, and refused whenever the copy drifts into
    the universal claim the spec bans.
    """
    verdict = assessment if assessment is not None else assess_expansion(record)
    if not verdict.promoted:
        raise ValueError(verdict.statement())
    text = " ".join(part for part in (record.name, record.benefit_pain.problem if record.benefit_pain else "") if part)
    lowered = text.lower() + " " + record.rationale.lower()
    for phrase in BANNED_CLAIM_PHRASES:
        if phrase in lowered:
            raise ValueError(f"{BANNED_CLAIM}: the copy contains '{phrase}', which the spec bans")
    pain = record.benefit_pain
    source = record.source
    return (
        f"{record.name} ({record.category}) is {record.decision} because it solves "
        f"'{pain.problem}' for {', '.join(pain.affected_personas)}; from {source.project} "
        f"{source.version} ({source.published_at}); offline preserved; rollback "
        f"{record.rollback.strategy}."
    )
