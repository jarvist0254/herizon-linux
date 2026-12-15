"""HZ-057…060 — the expansion observatory ledger.

The promotion rule is three gates, and the tests assert they refuse **independently**:
breaking offline leaves the problem and rollback gates reporting their real state, so a
record cannot trade one gate against another.  The second family of tests is the estate's
own trap: a field that was never filled in must come back as a refusal, never as a
satisfied precondition.
"""
from __future__ import annotations

import dataclasses

import pytest

from li.observatory.ledger import (
    ACCESSIBILITY_UNSTATED,
    BANNED_CLAIM,
    CATEGORIES,
    DECISIONS,
    DECISION_RATIONALE_MISSING,
    DEPENDENCIES_UNAUDITED,
    GATES,
    LICENSE_UNREVIEWED,
    MAINTENANCE_STALLED,
    MAINTENANCE_UNKNOWN,
    MISSING_FIELD,
    OFFLINE_BROKEN,
    OFFLINE_UNCHECKED,
    PROBLEM_NOT_SPECIFIC,
    PROBLEM_UNNAMED,
    PROTOTYPE_NOT_BUILT,
    PROMOTABLE_DECISIONS,
    REQUIRED_FIELDS,
    ROLLBACK_MISSING,
    ROLLBACK_UNPROVEN,
    SEVERITIES,
    SOURCE_INCOMPLETE,
    SOURCE_NOT_OFFICIAL,
    BenefitPain,
    DependencyFacts,
    DependencyItem,
    ExpansionAssessment,
    ExpansionRecord,
    LicenseFacts,
    MaintenanceSignal,
    OfficialSource,
    OfflineVerdict,
    Prototype,
    Refusal,
    RollbackPlan,
    assess_expansion,
    mark_decision,
    promotion_claim,
)
from li.passports.hardware import PassportState

TS = "2026-09-24T00:00:00+00:00"

SOURCE = OfficialSource(
    project="bootc",
    url="https://bootc.dev/bootc/",
    version="0.1.9",
    published_at="2026-08-14T00:00:00+00:00",
    kind="upstream_official",
    observed_at=TS,
    evidence_refs=("docs/verification/2026-09-24-hz044-distro-comparison.md",),
)

PAIN = BenefitPain(
    problem="a failed update leaves the machine unbootable with the task store half-migrated",
    benefit="the prior image returns with the store consistent",
    pain="recovery needs a live USB and a manual restore today",
    severity="blocking",
    affected_personas=("single-machine operator", "support desk"),
    report_count=3,
    evidence_refs=("docs/verification/2026-09-24-hz044-distro-comparison.md#recovery",),
)

PROTOTYPE = Prototype(
    outcome=PassportState.PASS,
    artifact_ref="docs/verification/2026-09-24-hz057-prototype.md",
    result="image rollback restored the prior boot while the store stayed readable",
    tested_on="disposable VM, network disabled",
    tested_at="2026-09-20T00:00:00+00:00",
    evidence_refs=("evidence/proto-rollback.log",),
)

DEPENDENCIES = DependencyFacts(
    items=(
        DependencyItem(
            name="ostree",
            version_constraint=">=2024.9",
            license_spdx="LGPL-2.0-or-later",
            bundled=True,
            offline_self_contained=True,
        ),
    ),
    audited=True,
    audit_ref="docs/verification/2026-09-24-hz057-deps.md",
)

LICENSE = LicenseFacts(
    spdx="LGPL-2.0-or-later",
    redistributable=True,
    notices=("LICENSE.bootc", "LICENSE.ostree"),
    source_code_obligation="ship the corresponding sources with the image",
    reviewed_by="legal review 2026-09-22",
)

MAINTENANCE = MaintenanceSignal(
    state="active",
    last_release_at="2026-08-14T00:00:00+00:00",
    releases_last_12_months=7,
    maintainer_count=4,
    evidence_refs=("evidence/upstream-releases.json",),
)

ROLLBACK = RollbackPlan(
    strategy="image swap plus restoring the pre-migration task-store snapshot",
    tested=True,
    covers_user_data=True,
    data_safety="task-store ids preserved; the preimage is verified by digest",
    evidence_refs=("evidence/rollback-run-1.log",),
)

OFFLINE_OK = OfflineVerdict(
    preserves=True,
    method="boot the prototype with the network disabled and repeat the rollback task",
    evidence_refs=("evidence/offline-rollback.log",),
    notes="neither the update nor the rollback path performs a fetch",
)

COMPLETE = ExpansionRecord(
    feature_id="HZ-EXP-001",
    name="transactional update with an independently tested user-data rollback",
    category="atomic",
    source=SOURCE,
    benefit_pain=PAIN,
    prototype=PROTOTYPE,
    dependencies=DEPENDENCIES,
    license=LICENSE,
    maintenance=MAINTENANCE,
    rollback=ROLLBACK,
    offline=OFFLINE_OK,
    accessibility="every rollback choice is reachable from the text-only recovery console",
    decision="included",
    rationale="removes the unbootable-after-update blocker with a tested, data-safe rollback",
    decided_at=TS,
)


def record(**changes: object) -> ExpansionRecord:
    return dataclasses.replace(COMPLETE, **changes)


BLANKS: dict[str, object] = {
    "feature_id": "",
    "name": "",
    "category": "",
    "source": None,
    "benefit_pain": None,
    "prototype": None,
    "dependencies": None,
    "license": None,
    "maintenance": None,
    "rollback": None,
    "offline": None,
    "accessibility": "",
    "decision": "",
    "rationale": "",
}


# ------------------------------------------------------------------------- the shape


class TestRecordShape:
    def test_every_field_the_spec_asks_for_is_a_field(self) -> None:
        names = {field.name for field in dataclasses.fields(ExpansionRecord)}
        assert set(REQUIRED_FIELDS) <= names
        for asked in (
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
        ):
            assert asked in names

    def test_the_categories_are_the_eight_compared(self) -> None:
        assert CATEGORIES == (
            "desktop",
            "developer",
            "lightweight",
            "gaming",
            "accessibility",
            "security",
            "atomic",
            "rolling",
        )

    def test_the_five_marks_are_the_only_decisions(self) -> None:
        assert DECISIONS == ("included", "optional", "experimental", "deferred", "rejected")
        assert PROMOTABLE_DECISIONS == ("included", "optional")
        with pytest.raises(ValueError):
            record(decision="shipped")

    def test_a_wrong_typed_sub_record_is_refused(self) -> None:
        with pytest.raises(ValueError):
            ExpansionRecord(name="x", category="atomic", source="bootc")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            record(category="smartphones")

    def test_the_evidence_row_is_the_order_the_spec_lists(self) -> None:
        row = COMPLETE.to_evidence_dict()
        for key in (
            "official_source",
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
        ):
            assert key in row
        assert row["official_source"]["version"] == "0.1.9"
        assert row["official_source"]["published_at"].startswith("2026-08-14")

    def test_the_record_id_is_the_feature_id_or_a_content_digest(self) -> None:
        assert COMPLETE.record_id == "HZ-EXP-001"
        assert record(feature_id="").record_id.startswith("expansion-")

    def test_a_placeholder_is_not_content(self) -> None:
        for placeholder in ("", "-", "tbd", "unknown", "n/a", "pending"):
            assert record(rationale=placeholder).missing_fields(), placeholder


# ---------------------------------------------------------------------------- the gates


class TestThreeGates:
    def test_the_gates_are_the_three_named_ones(self) -> None:
        assert GATES == ("problem", "offline", "rollback")
        assessment = assess_expansion(COMPLETE)
        assert set(assessment.gate_passed) == set(GATES)

    def test_a_complete_record_passes_all_three(self) -> None:
        assessment = assess_expansion(COMPLETE)
        assert assessment.gate_passed == {"problem": True, "offline": True, "rollback": True}
        assert assessment.refusals == ()
        assert assessment.eligible is True and assessment.promoted is True

    def test_the_problem_gate(self) -> None:
        assert assess_expansion(record(benefit_pain=None)).gate_passed["problem"] is False
        assert assess_expansion(record(benefit_pain=dataclasses.replace(PAIN, problem=""))).gate_passed["problem"] is False
        for severity in ("cosmetic", "speculative"):
            assessment = assess_expansion(
                record(benefit_pain=dataclasses.replace(PAIN, severity=severity))
            )
            assert assessment.gate_passed["problem"] is False, severity
            assert PROBLEM_NOT_SPECIFIC in assessment.codes
            assert assessment.gate_passed["offline"] is True
            assert assessment.gate_passed["rollback"] is True

    @pytest.mark.parametrize(
        "pain",
        [
            dataclasses.replace(PAIN, evidence_refs=()),
            dataclasses.replace(PAIN, report_count=0),
            dataclasses.replace(PAIN, affected_personas=()),
        ],
    )
    def test_an_unevidenced_pain_is_not_a_real_problem(self, pain: BenefitPain) -> None:
        assessment = assess_expansion(record(benefit_pain=pain))
        assert assessment.gate_passed["problem"] is False
        assert assessment.gate_passed["offline"] is True
        assert assessment.gate_passed["rollback"] is True

    @pytest.mark.parametrize(
        ("verdict", "code"),
        [
            (None, OFFLINE_UNCHECKED),
            (OfflineVerdict(), OFFLINE_UNCHECKED),
            (OfflineVerdict(preserves=True), OFFLINE_UNCHECKED),
            (OfflineVerdict(preserves=True, method="network off"), OFFLINE_UNCHECKED),
            (
                dataclasses.replace(OFFLINE_OK, preserves=False),
                OFFLINE_BROKEN,
            ),
        ],
    )
    def test_the_offline_gate(self, verdict: OfflineVerdict | None, code: str) -> None:
        assessment = assess_expansion(record(offline=verdict))
        assert assessment.gate_passed["offline"] is False
        assert code in assessment.codes
        assert assessment.gate_passed["problem"] is True
        assert assessment.gate_passed["rollback"] is True
        assert assessment.promoted is False

    def test_a_preserves_flag_without_a_measurement_is_not_a_verdict(self) -> None:
        assessment = assess_expansion(record(offline=OfflineVerdict(preserves=True)))
        assert assessment.gate_passed["offline"] is False
        assert "assertion" in assessment.gate_refusals("offline")[0].detail

    @pytest.mark.parametrize(
        ("plan", "code"),
        [
            (None, ROLLBACK_MISSING),
            (RollbackPlan(), ROLLBACK_MISSING),
            (dataclasses.replace(ROLLBACK, tested=False), ROLLBACK_UNPROVEN),
            (dataclasses.replace(ROLLBACK, covers_user_data=False), ROLLBACK_UNPROVEN),
            (dataclasses.replace(ROLLBACK, evidence_refs=()), ROLLBACK_UNPROVEN),
        ],
    )
    def test_the_rollback_gate(self, plan: RollbackPlan | None, code: str) -> None:
        assessment = assess_expansion(record(rollback=plan))
        assert assessment.gate_passed["rollback"] is False
        assert code in assessment.codes
        assert assessment.gate_passed["problem"] is True
        assert assessment.gate_passed["offline"] is True

    @pytest.mark.parametrize("gate", GATES)
    def test_each_gate_refuses_without_touching_the_other_two(self, gate: str) -> None:
        broken = {
            "problem": lambda: record(benefit_pain=dataclasses.replace(PAIN, severity="cosmetic")),
            "offline": lambda: record(offline=dataclasses.replace(OFFLINE_OK, preserves=False)),
            "rollback": lambda: record(rollback=dataclasses.replace(ROLLBACK, tested=False)),
        }[gate]()
        assessment = assess_expansion(broken)
        assert assessment.gate_passed[gate] is False
        for other in GATES:
            if other != gate:
                assert assessment.gate_passed[other] is True, other
        assert assessment.gate_refusals(gate)
        for other in GATES:
            if other != gate:
                assert assessment.gate_refusals(other) == ()
        assert assessment.promoted is False

    def test_a_field_never_recorded_is_refused_not_assumed(self) -> None:
        assessment = assess_expansion(record(benefit_pain=None))
        assert MISSING_FIELD in assessment.codes
        assert PROBLEM_UNNAMED in assessment.codes
        assert "benefit_pain" in assessment.missing_fields
        assert assessment.eligible is False

    @pytest.mark.parametrize("field", REQUIRED_FIELDS)
    def test_every_required_field_has_to_be_present(self, field: str) -> None:
        assessment = assess_expansion(record(**{field: BLANKS[field]}))
        assert MISSING_FIELD in assessment.codes
        assert field in assessment.missing_fields
        assert assessment.eligible is False
        assert assessment.promoted is False

    def test_an_entirely_empty_record_refuses_everything(self) -> None:
        assessment = assess_expansion(ExpansionRecord())
        assert assessment.gate_passed == {"problem": False, "offline": False, "rollback": False}
        assert set(MISSING_FIELD for _ in assessment.missing_fields) == {MISSING_FIELD}
        assert len(assessment.missing_fields) == len(REQUIRED_FIELDS)
        assert assessment.eligible is False and assessment.promoted is False
        assert "not promoted" in assessment.statement()

    def test_the_assessment_cannot_claim_a_gate_passed_while_refusing_it(self) -> None:
        with pytest.raises(ValueError):
            ExpansionAssessment(
                feature_id="HZ-EXP-002",
                refusals=(Refusal("HZ_TEST", "problem", "seeded"),),
                gate_passed={"problem": True, "offline": True, "rollback": True},
                decision_promotes=True,
            )

    def test_an_assessment_must_report_every_gate(self) -> None:
        with pytest.raises(ValueError):
            ExpansionAssessment(
                feature_id="HZ-EXP-002",
                refusals=(),
                gate_passed={"problem": True, "offline": True},
            )

    def test_a_refusal_names_its_gate(self) -> None:
        with pytest.raises(ValueError):
            Refusal(code="HZ_TEST", gate="vibes", detail="seeded")
        with pytest.raises(ValueError):
            Refusal(code="", gate="problem", detail="seeded")


# ---------------------------------------------------------------- evidence requirements


class TestEvidenceGates:
    def test_a_fork_or_mirror_is_not_the_official_source(self) -> None:
        assessment = assess_expansion(record(source=dataclasses.replace(SOURCE, kind="fork")))
        assert SOURCE_NOT_OFFICIAL in assessment.codes
        assert assessment.eligible is False

    def test_source_version_and_date_are_required(self) -> None:
        for change in (
            dataclasses.replace(SOURCE, version=""),
            dataclasses.replace(SOURCE, published_at=""),
            dataclasses.replace(SOURCE, url=""),
        ):
            assessment = assess_expansion(record(source=change))
            assert SOURCE_INCOMPLETE in assessment.codes

    def test_an_unbuilt_prototype_is_refused(self) -> None:
        assessment = assess_expansion(
            record(prototype=dataclasses.replace(PROTOTYPE, outcome=PassportState.NOT_CHECKED, artifact_ref=""))
        )
        assert PROTOTYPE_NOT_BUILT in assessment.codes

    def test_an_unaudited_dependency_set_is_refused(self) -> None:
        assessment = assess_expansion(record(dependencies=dataclasses.replace(DEPENDENCIES, audited=False)))
        assert DEPENDENCIES_UNAUDITED in assessment.codes
        unlicensed = dataclasses.replace(
            DEPENDENCIES, items=(dataclasses.replace(DEPENDENCIES.items[0], license_spdx=""),)
        )
        assert DEPENDENCIES_UNAUDITED in assess_expansion(record(dependencies=unlicensed)).codes

    def test_an_undecided_license_is_refused(self) -> None:
        for redistribution in (None, False):
            assessment = assess_expansion(
                record(license=dataclasses.replace(LICENSE, redistributable=redistribution))
            )
            assert LICENSE_UNREVIEWED in assessment.codes

    def test_a_stalled_or_unknown_upstream_is_refused(self) -> None:
        assert MAINTENANCE_UNKNOWN in assess_expansion(
            record(maintenance=dataclasses.replace(MAINTENANCE, state="unknown"))
        ).codes
        assert MAINTENANCE_STALLED in assess_expansion(
            record(maintenance=dataclasses.replace(MAINTENANCE, state="stalled"))
        ).codes
        assert MAINTENANCE_UNKNOWN in assess_expansion(
            record(maintenance=dataclasses.replace(MAINTENANCE, evidence_refs=()))
        ).codes

    def test_the_accessibility_consequence_has_to_be_stated(self) -> None:
        assessment = assess_expansion(record(accessibility=""))
        assert ACCESSIBILITY_UNSTATED in assessment.codes
        assert MISSING_FIELD in assessment.codes

    def test_a_mark_without_a_rationale_is_refused(self) -> None:
        assessment = assess_expansion(record(rationale=""))
        assert MISSING_FIELD in assessment.codes
        assert DECISION_RATIONALE_MISSING in assessment.codes

    def test_sub_records_validate_their_own_vocabulary(self) -> None:
        with pytest.raises(ValueError):
            OfficialSource(project="x", url="u", version="1", published_at=TS, kind="rumour")
        with pytest.raises(ValueError):
            BenefitPain(problem="p", severity="nice")
        with pytest.raises(ValueError):
            MaintenanceSignal(state="vibrant")
        with pytest.raises(ValueError):
            OfflineVerdict(preserves="yes")
        with pytest.raises(ValueError):
            RollbackPlan(strategy="s", tested="yes")
        with pytest.raises(ValueError):
            DependencyFacts(items=("ostree",), audited=True, audit_ref="x")
        with pytest.raises(ValueError):
            Prototype(outcome="MAYBE")
        assert SEVERITIES == ("blocking", "painful", "cosmetic", "speculative")


# ------------------------------------------------------------------ decision + claims


class TestDecisionsAndClaims:
    @pytest.mark.parametrize("mark", DECISIONS)
    def test_every_mark_needs_a_rationale(self, mark: str) -> None:
        marked = mark_decision(record(decision="", rationale=""), mark, "measured on the prototype", TS)
        assert marked.decision == mark
        with pytest.raises(ValueError):
            mark_decision(COMPLETE, mark, "   ")

    def test_an_unknown_mark_is_refused(self) -> None:
        with pytest.raises(ValueError):
            mark_decision(COMPLETE, "later", "because")

    @pytest.mark.parametrize("mark", ("experimental", "deferred", "rejected"))
    def test_a_non_ship_mark_never_promotes(self, mark: str) -> None:
        assessment = assess_expansion(record(decision=mark))
        assert assessment.eligible is True, assessment.statement()
        assert assessment.promoted is False
        with pytest.raises(ValueError):
            promotion_claim(record(decision=mark), assessment)

    def test_a_promoted_record_states_what_it_solves_and_where_it_came_from(self) -> None:
        claim = promotion_claim(COMPLETE)
        assert "included" in claim
        assert PAIN.problem in claim
        assert "bootc" in claim and "0.1.9" in claim
        assert "best of all distros" not in claim

    @pytest.mark.parametrize(
        "text",
        [
            "the best of all distros in one image",
            "universally better than the base",
            "every feature from every distro, no downsides",
        ],
    )
    def test_the_universal_marketing_claim_is_refused(self, text: str) -> None:
        with pytest.raises(ValueError) as excinfo:
            promotion_claim(record(name=text))
        assert BANNED_CLAIM in str(excinfo.value)

    def test_a_record_that_is_not_promoted_makes_no_claim(self) -> None:
        with pytest.raises(ValueError):
            promotion_claim(record(offline=dataclasses.replace(OFFLINE_OK, preserves=False)))

    def test_an_offline_broken_expansion_cannot_be_claimed_around(self) -> None:
        assessment = assess_expansion(record(offline=dataclasses.replace(OFFLINE_OK, preserves=False)))
        assert OFFLINE_BROKEN in assessment.codes
        assert assessment.promoted is False
        assert not assessment.gate_passed["offline"]


def test_the_ledger_stays_offline_and_writes_nothing(no_network: bool, tmp_path) -> None:
    assert no_network is True
    assessment = assess_expansion(COMPLETE)
    assert assessment.promoted is True
    assert list(tmp_path.iterdir()) == []
