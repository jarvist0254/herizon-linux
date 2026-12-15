"""HZ-071 / HZ-072 / HZ-073 — the release gates (Herizon OS, Qwen lane).

Every test is offline and deterministic, writes only under ``tmp_path``, touches no
inherited lane path (``state``, ``workspaces``, ``logs``, ``results``), loads no model and
runs no GPU work.  Each meaningful assertion is paired with a discriminating negative
control: the same code fed the input that must *fail*, so a green run cannot be vacuous.

What this file certifies is contract behaviour, observed in code.  What it cannot certify
stays ``NOT_CHECKED`` and is never upgraded: the privacy pass cannot prove cross-function
non-disclosure, the claim gate cannot approve a novelty claim, and the resource model
cannot report a measured concurrent component budget on a Windows host with no Herizon OS
install.

The live-tree tests (``test_live_tree_*``) assert an *invariant*, not a count.  They are
the gate: they are expected to fail loudly if anyone later adds an unlisted external
destination to ``li/`` or ``server/``, or ships superlative copy.
"""
from __future__ import annotations

import ast
import dataclasses
import inspect
import json
from pathlib import Path

import pytest

from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.release import budget as B
from li.release import claims as C
from li.release import lineage as L
from li.release import privacy as P
from li.release.budget import ComponentBudget, Figure, ProfileBasis, ResourceProfile
from li.release.claims import (
    CONTEXT_INTERNAL_DOC,
    CONTEXT_PRODUCT_CLAIM,
    CONTEXT_QUOTED,
)
from li.release.lineage import (
    DECLARED_LINEAGE,
    DeclaredLineage,
    LineageError,
    PlatformStatus,
    ProductPlatform,
)
from li.release.privacy import (
    EGRESS_ALLOWLIST,
    Classification,
    Diagnostic,
    EgressAuthorization,
    Export,
    PayloadClass,
    UnauthorizedDestinationError,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

MARKETING_PATH = "marketing/herizon-os.md"
SOURCE_PATH = "li/release/claims.py"

#: Resolved at run time rather than remembered, so a test that needs "citation present"
#: cannot pass against a stale digest.
CITATION = DECLARED_LINEAGE.citation() if DECLARED_LINEAGE is not None else ""

SEEDED_EXTERNAL = "https://collector.example-hosting.io/telemetry"
SEEDED_KEY = "collector.example-hosting.io:443"


def _one(text: str, lineage=DECLARED_LINEAGE, *, path: str = MARKETING_PATH):
    rows = C.check(text, lineage, path=path)
    assert len(rows) == 1, [(f.phrase, f.context, f.code) for f in rows]
    return rows[0]


def _components(**over: ComponentBudget) -> dict[str, ComponentBudget]:
    """The four named components, with *declared* figures.

    These numbers are fixtures, not measurements: nothing here is claiming what Herizon OS
    actually costs.  ``test_no_declared_figure_is_a_measurement`` pins that distinction.
    """
    base = {
        "compositor": ComponentBudget("compositor", 1.2, 0.4, 2.0, Figure.DECLARED, 1),
        "speech": ComponentBudget("speech", 2.0, 0.0, 4.0, Figure.DECLARED, 2),
        "models": ComponentBudget("models", 6.0, 11.0, 24.0, Figure.DECLARED, 2),
        "tools": ComponentBudget("tools", 1.5, 0.5, 3.0, Figure.DECLARED, 1),
    }
    base.update(over)
    return base


# ---------------------------------------------------------------------------
# HZ-072a — the declared lineage record
# ---------------------------------------------------------------------------


def test_declared_lineage_exists_and_is_declared() -> None:
    assert DECLARED_LINEAGE is not None, (
        "a cited lineage artifact was unreadable, so every product claim must be refused; "
        "check MODEL_DOSSIER.md and docs/portfolio are present"
    )
    assert DECLARED_LINEAGE.is_declared is True
    assert DECLARED_LINEAGE.product == "Herizon OS"


def test_lineage_cites_the_real_documents_and_they_have_not_drifted() -> None:
    rows = dict(L.verify(REPO_ROOT, DECLARED_LINEAGE))
    assert rows["MODEL_DOSSIER.md"] == "MATCH"
    for rel in (
        "docs/portfolio/VISION_AND_ROADMAP.md",
        "docs/portfolio/ACCEPTANCE_AND_DECISIONS.md",
        "docs/portfolio/LINUX_SPEC.md",
    ):
        assert rows[rel] == "MATCH", rel
    assert "NOT_CHECKED" not in rows.values()


def test_lineage_verify_without_a_root_is_not_checked_not_empty() -> None:
    assert L.verify(None, DECLARED_LINEAGE) == (("«no root supplied»", "NOT_CHECKED"),)


def test_drift_is_reported_as_drift(tmp_path: Path) -> None:
    (tmp_path / "MODEL_DOSSIER.md").write_text("changed after the digest\n", "utf-8")
    record = L.declared_lineage(model_catalog_sha256="0" * 64)
    assert dict(L.verify(tmp_path, record))["MODEL_DOSSIER.md"] == "DRIFT"


def test_a_missing_cited_artifact_is_missing_not_drifted(tmp_path: Path) -> None:
    record = L.declared_lineage(model_catalog_sha256="0" * 64)
    assert dict(L.verify(tmp_path, record))["MODEL_DOSSIER.md"] == "MISSING"


def test_resolve_model_catalog_refuses_to_recite_a_digest(tmp_path: Path) -> None:
    with pytest.raises(LineageError, match="NOT_CHECKED"):
        L.resolve_model_catalog(tmp_path)
    (tmp_path / "MODEL_DOSSIER.md").write_text("# dossier\n", encoding="utf-8")
    digest = L.resolve_model_catalog(tmp_path)
    assert len(digest) == 64 and digest == digest.casefold()


def _record(**over) -> DeclaredLineage:
    base = dataclasses.asdict(DECLARED_LINEAGE)
    base.update(over)
    base["supported_platforms"] = tuple(
        ProductPlatform(
            name=row["name"],
            status=PlatformStatus(row["status"]),
            evidence=row["evidence"],
            requires=tuple(row["requires"]),
        )
        for row in base["supported_platforms"]
    )
    base["non_novelties"] = tuple(base["non_novelties"])
    base.pop("digest", None)
    base.pop("citation", None)
    return DeclaredLineage(**base)


def test_product_name_is_herizon_os_not_jarvis() -> None:
    with pytest.raises(LineageError, match="H01"):
        _record(product="JARVIS")


def test_a_lineage_record_may_not_assert_an_authored_kernel() -> None:
    with pytest.raises(LineageError, match="maintained upstream kernel"):
        _record(kernel_policy="Herizon ships its own kernel, written for this product.")
    with pytest.raises(LineageError, match="maintained upstream kernel"):
        _record(kernel_policy="Herizon OS runs a custom kernel.")


def test_a_deferred_kernel_is_not_an_asserted_kernel() -> None:
    # The negative control on the negative control: D15's actual position is a deferral,
    # and a gate that rejected it could not state the policy it enforces.
    record = _record(
        kernel_policy=(
            "A from-scratch kernel is deferred; Herizon ships a maintained upstream kernel."
        )
    )
    assert record.is_declared is True


def test_pure_herizon_must_declare_its_upstream() -> None:
    with pytest.raises(LineageError, match="declared upstream lineage"):
        _record(pure_herizon_definition="An original product with no dependencies at all.")
    with pytest.raises(LineageError, match="authored kernel"):
        _record(pure_herizon_definition="Pure Herizon means an authored kernel with upstream.")


def test_every_field_of_the_record_is_required() -> None:
    for blank in (
        "maintained_distro",
        "upstream_project",
        "kernel_policy",
        "pure_herizon_definition",
        "model_catalog_source",
    ):
        with pytest.raises((ValueError, LineageError), match=blank):
            _record(**{blank: "   "})
    with pytest.raises(LineageError, match="non-empty tuple"):
        _record(supported_platforms=())
    with pytest.raises(LineageError, match="non_novelties"):
        _record(non_novelties=())
    with pytest.raises(LineageError, match="sha256"):
        _record(model_catalog_sha256="deadbeef")
    with pytest.raises(LineageError, match="name a platform twice"):
        duplicated = dataclasses.asdict(DECLARED_LINEAGE.supported_platforms[0])
        _record(supported_platforms=[duplicated, dict(duplicated)])


def test_upstream_project_is_part_of_completeness_not_optional_prose() -> None:
    record = _record()
    assert "upstream" in record.upstream_project.casefold()
    assert record.is_declared is True


def test_platform_status_never_rests_on_a_source_build() -> None:
    with pytest.raises(LineageError, match="QUALIFIED without observed"):
        ProductPlatform(
            name="Herizon OS Linux image",
            status=PlatformStatus.QUALIFIED,
            evidence="the source tests pass",
        )
    ok = ProductPlatform(
        name="Herizon OS Linux image",
        status=PlatformStatus.QUALIFIED,
        evidence="docs/verification/2026-09-24-hz049-installed-boot.md",
    )
    assert ok.supports_a_claim is True


def test_declared_and_future_platforms_support_no_claim() -> None:
    for status in (PlatformStatus.DECLARED, PlatformStatus.FUTURE, PlatformStatus.NOT_CHECKED):
        row = ProductPlatform(name="x", status=status, evidence="docs/portfolio/LINUX_SPEC.md")
        assert row.supports_a_claim is False


def test_no_platform_in_the_declared_record_is_qualified_yet() -> None:
    # HZ-072 must not smuggle a support claim in through the lineage record.
    assert DECLARED_LINEAGE.qualified_platforms() == ()


def test_lineage_digest_and_citation_are_stable_and_sensitive() -> None:
    again = _record()
    assert again.digest() == DECLARED_LINEAGE.digest()
    assert again.citation() == DECLARED_LINEAGE.citation()
    assert again.citation().startswith("lineage://herizon-os/v1/")
    moved = _record(maintained_distro=DECLARED_LINEAGE.maintained_distro + " (changed)")
    assert moved.digest() != DECLARED_LINEAGE.digest()
    assert moved.citation() != DECLARED_LINEAGE.citation()


def test_model_catalog_identity_is_named_not_invented() -> None:
    assert DECLARED_LINEAGE.model_catalog_source == "MODEL_DOSSIER.md"
    assert L.MODEL_CATALOG_SECTION in (REPO_ROOT / "MODEL_DOSSIER.md").read_text("utf-8")
    assert DECLARED_LINEAGE.to_dict()["model_catalog"]["sha256"] == L.resolve_model_catalog(
        REPO_ROOT
    )


def test_novelty_claim_is_not_authorized_anywhere() -> None:
    assert L.NOVELTY_CLAIM_AUTHORIZED is False
    assert C.NOVELTY_AUTHORIZED is False


# ---------------------------------------------------------------------------
# HZ-072b — the controlled-claims gate
# ---------------------------------------------------------------------------

REQUIRED_RULE_IDS = (
    "first_ai_os",
    "first_ai_operating_system",
    "worlds_first",
    "unlike_anything",
    "fully_autonomous",
    "supports_everything",
    "any_app",
    "works_with_every",
)


def test_every_required_pattern_is_present_and_classified() -> None:
    by_id = {rule.rule_id: rule for rule in C.RULES}
    for name in REQUIRED_RULE_IDS:
        assert name in by_id, name
    assert by_id["first_ai_os"].klass == "novelty"
    assert by_id["fully_autonomous"].klass == "autonomy"
    assert by_id["any_app"].klass == "coverage"
    assert by_id["first_ai_os"].permits_lineage_citation is False
    assert by_id["any_app"].permits_lineage_citation is True


@pytest.mark.parametrize(
    "text, rule_id, klass",
    [
        ("Herizon OS is the first AI OS.", "first_ai_os", "novelty"),
        ("Herizon OS is the first AI operating system.", "first_ai_operating_system", "novelty"),
        ("Herizon OS is the world's first AI assistant.", "worlds_first", "novelty"),
        ("Herizon OS is the world\u2019s first AI assistant.", "worlds_first", "novelty"),
        ("Herizon OS is unlike anything else.", "unlike_anything", "novelty"),
        ("Herizon OS is fully autonomous.", "fully_autonomous", "autonomy"),
        ("Herizon OS supports everything.", "supports_everything", "coverage"),
        ("Herizon OS runs any app.", "any_app", "coverage"),
        ("Herizon OS works with every printer.", "works_with_every", "coverage"),
    ],
)
def test_a_product_claim_is_found_as_a_violation(text: str, rule_id: str, klass: str) -> None:
    finding = _one(text)
    assert finding.rule_id == rule_id
    assert finding.context == CONTEXT_PRODUCT_CLAIM
    assert finding.violation is True
    assert finding.state is AvailabilityState.DENIED
    if klass == "novelty":
        assert finding.code == "HZ_CLAIM_NOVELTY_WITHHELD"
    else:
        # A lineage record exists but this sentence never cites it.
        assert finding.code == "HZ_CLAIM_CITATION_ABSENT"


def test_the_gate_refuses_a_product_claim_with_no_lineage_record_at_all() -> None:
    finding = _one("Herizon OS supports everything.", lineage=None)
    assert finding.violation is True
    assert finding.code == "HZ_CLAIM_NO_LINEAGE"
    assert finding.lineage_citation is None


def test_a_string_is_not_a_lineage_record() -> None:
    # A citation *shaped* object cannot unlock the gate: the gate needs the record, and
    # the record's own constructor refuses to be incomplete.
    finding = _one("Herizon OS supports everything.", lineage="lineage://herizon-os/v1/abc")
    assert finding.violation is True
    assert finding.code == "HZ_CLAIM_NO_LINEAGE"
    with pytest.raises(ValueError, match="upstream_project is required"):
        dataclasses.replace(DECLARED_LINEAGE, upstream_project="   ")


def test_a_declared_lineage_citation_carries_a_coverage_claim() -> None:
    text = "Herizon OS supports everything in the declared matrix. " + CITATION
    finding = _one(text)
    assert finding.context == CONTEXT_PRODUCT_CLAIM
    assert finding.violation is False
    assert finding.code == "HZ_CLAIM_LINEAGE_DECLARED"
    assert finding.lineage_citation == CITATION


def test_lineage_held_in_memory_is_not_a_citation_in_the_copy() -> None:
    # The linkage is the requirement: a record the caller holds but the copy never cites
    # leaves the reader with nothing to check.
    assert _one("Herizon OS runs any app.").code == "HZ_CLAIM_CITATION_ABSENT"
    assert (
        _one("Herizon OS runs any app. " + CITATION).code == "HZ_CLAIM_LINEAGE_DECLARED"
    )


def test_a_novelty_claim_is_never_carried_by_a_lineage_citation() -> None:
    finding = _one("Herizon OS is the first AI OS, per " + CITATION)
    assert finding.context == CONTEXT_PRODUCT_CLAIM
    assert finding.violation is True
    assert finding.code == "HZ_CLAIM_NOVELTY_WITHHELD"
    assert "no declared lineage authorizes it" in finding.message


def test_quoted_third_party_text_is_listed_and_never_marked() -> None:
    text = (
        'The vendor page says it is "the first AI OS"; according to the AIOS paper the '
        "term is already taken."
    )
    finding = _one(text)
    assert finding.context == CONTEXT_QUOTED
    assert finding.violation is False
    assert finding.state is AvailabilityState.NOT_CHECKED
    assert finding.code == "HZ_CLAIM_LISTED_QUOTED"
    assert "lists it" in finding.message and "does not mark" in finding.message


def test_a_research_citation_mentioning_first_is_not_a_product_claim() -> None:
    # The trap: a naive substring gate marks this line and the research record that
    # *establishes* the ban becomes the finding.
    text = (
        "Prior art: the AIOS project already uses the phrase, and the 2025 ICLR paper "
        "describes it as the world's first agent operating system."
    )
    finding = _one(text)
    assert finding.context == CONTEXT_QUOTED
    assert finding.violation is False


def test_a_customer_faq_question_is_quoted_not_marked() -> None:
    text = '{ q: "Is this fully autonomous?", a: "No. That was oversold." }'
    finding = _one(text)
    assert finding.context == CONTEXT_QUOTED
    assert finding.violation is False


def test_a_policy_document_naming_the_ban_is_internal_copy() -> None:
    finding = _one('Do not market Herizon as "the first AI OS" on current evidence.')
    assert finding.context == CONTEXT_INTERNAL_DOC
    assert finding.violation is False
    assert finding.code == "HZ_CLAIM_LISTED_INTERNAL"


def test_deferral_language_is_internal_copy() -> None:
    finding = _one("It does not claim to be history's first AI OS without proof.")
    assert finding.context == CONTEXT_INTERNAL_DOC
    assert finding.violation is False


def test_scare_quotes_do_not_launder_a_claim() -> None:
    finding = _one('Herizon OS is "the first AI OS" and nothing less.')
    assert finding.context == CONTEXT_PRODUCT_CLAIM
    assert finding.violation is True


def test_a_denial_containing_the_claim_is_still_a_claim() -> None:
    # ``not`` far from the phrase does not negate it; the naive "does the sentence contain
    # a negation" rule would clear this copy.
    finding = _one("Herizon is not a toy: it is the first AI OS.")
    assert finding.context == CONTEXT_PRODUCT_CLAIM
    assert finding.violation is True


def test_product_voice_can_be_disclaimed_for_a_third_party_paste() -> None:
    text = "Herizon OS supports everything."
    assert _one(text).violation is True
    rows = C.check(text, DECLARED_LINEAGE, path=MARKETING_PATH, product_voice=False)
    assert rows[0].context in {CONTEXT_QUOTED, CONTEXT_INTERNAL_DOC}
    assert rows[0].violation is False


@pytest.mark.parametrize(
    "text",
    [
        "Ready before any application integration.",
        "Any application the operator registers is inventoried.",
        "This is the first AI OS-level service we ship.",
        "Supports everything-included pricing is not offered.",
        "Hermione handled any app-server request locally.",
    ],
)
def test_a_naive_substring_check_would_false_positive_here(text: str) -> None:
    lowered = text.lower()
    naive_hits = [
        phrase
        for phrase in ("any app", "first ai os", "supports everything")
        if phrase in lowered
    ]
    assert naive_hits, "the case stopped being a trap; pick a live example"
    findings = C.check(text, DECLARED_LINEAGE, path=MARKETING_PATH)
    assert findings == [], (naive_hits, [(f.phrase, f.context, f.code) for f in findings])


def test_the_substring_that_really_is_a_claim_is_still_found() -> None:
    # Paired with the control above: narrowing the patterns must not lose the real match.
    finding = _one("Any app runs out of the box.")
    assert finding.rule_id == "any_app"
    assert finding.violation is True


def test_overlapping_phrases_are_one_finding_named_by_the_longest_rule() -> None:
    rows = C.check(
        "Herizon OS is the world's first AI operating system.",
        DECLARED_LINEAGE,
        path=MARKETING_PATH,
    )
    assert len(rows) == 1
    assert rows[0].rule_id == "first_ai_operating_system"


def test_findings_carry_file_and_line_and_survive_a_multi_line_text() -> None:
    text = "line one\nline two\nHerizon OS is fully autonomous.\nline four\n"
    finding = C.check(text, DECLARED_LINEAGE, path=MARKETING_PATH)[0]
    assert finding.location == MARKETING_PATH + ":3"
    assert (finding.line, finding.column) == (3, 15)
    assert finding.to_dict()["location"] == MARKETING_PATH + ":3"
    assert finding.to_dict()["class"] == "autonomy"


def test_check_rejects_a_non_string_and_a_finding_rejects_bad_coordinates() -> None:
    with pytest.raises(TypeError):
        C.check(b"Herizon OS is the first AI OS")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="1-based"):
        C.Finding(
            rule_id="first_ai_os",
            phrase="x",
            path=MARKETING_PATH,
            line=0,
            column=1,
            context=CONTEXT_PRODUCT_CLAIM,
            violation=True,
            code="HZ_CLAIM_NOVELTY_WITHHELD",
            message="m",
        )
    with pytest.raises(ValueError, match="unknown context"):
        C.Finding(
            rule_id="first_ai_os",
            phrase="x",
            path=MARKETING_PATH,
            line=1,
            column=1,
            context="marketing",
            violation=True,
            code="c",
            message="m",
        )


def test_a_quoted_finding_may_never_be_marked_even_if_built_wrong() -> None:
    with pytest.raises(ValueError, match="only a product_claim finding"):
        C.Finding(
            rule_id="any_app",
            phrase="any app",
            path=MARKETING_PATH,
            line=1,
            column=1,
            context=CONTEXT_QUOTED,
            violation=True,
            code="HZ_CLAIM_NO_LINEAGE",
            message="m",
        )


def test_violations_and_is_clean_separate_marked_from_listed() -> None:
    text = 'Herizon OS supports everything.\nDo not write "first AI OS" anywhere.\n'
    rows = C.check(text, DECLARED_LINEAGE, path=MARKETING_PATH)
    assert len(rows) == 2
    assert [f.violation for f in rows] == [True, False]
    assert C.is_clean(rows) is False
    assert C.is_clean([f for f in rows if not f.violation]) is True
    assert C.violations(rows)[0].rule_id == "supports_everything"
    assert C.is_clean([]) is True


def test_is_product_surface_separates_copy_from_engineering_text() -> None:
    assert C.is_product_surface("marketing/site/index.html") is True
    assert C.is_product_surface("desktop/src/renderer/App.tsx") is True
    assert C.is_product_surface("README.md") is True
    assert C.is_product_surface("<text>") is True  # unknown fails closed
    assert C.is_product_surface("li/release/claims.py") is False
    assert C.is_product_surface("tests/hz/test_release.py") is False
    assert (
        C.is_product_surface("docs/verification/2026-09-24-hz073-resource-measurement.md")
        is False
    )


def test_the_same_sentence_is_a_defect_in_copy_and_a_note_in_source() -> None:
    text = "Herizon OS supports everything."
    assert _one(text, path=MARKETING_PATH).violation is True
    inside = _one(text, path=SOURCE_PATH)
    assert inside.violation is False
    assert inside.context == CONTEXT_INTERNAL_DOC
    assert inside.state is AvailabilityState.NOT_CHECKED


def test_scan_tree_reports_a_seeded_violation_at_its_real_location(tmp_path: Path) -> None:
    (tmp_path / "marketing").mkdir()
    (tmp_path / "marketing" / "hero.md").write_text(
        "# Herizon\n\nHerizon OS is the first AI OS.\n", encoding="utf-8"
    )
    (tmp_path / "li").mkdir()
    (tmp_path / "li" / "note.py").write_text(
        '# The ban in one line: "first AI OS" is unapproved.\n', encoding="utf-8"
    )
    rows = C.scan_tree(tmp_path, DECLARED_LINEAGE, paths=("marketing", "li"))
    marked = C.violations(rows)
    assert [f.location for f in marked] == ["marketing/hero.md:3"]
    assert marked[0].code == "HZ_CLAIM_NOVELTY_WITHHELD"
    assert [f.location for f in rows if not f.violation] == ["li/note.py:1"]


def test_scan_tree_reports_a_missing_root_rather_than_a_quiet_zero(tmp_path: Path) -> None:
    rows = C.scan_tree(tmp_path, DECLARED_LINEAGE, paths=("docs",))
    assert [f.code for f in rows] == ["HZ_CLAIM_NOT_CHECKED"]
    assert rows[0].state is AvailabilityState.NOT_CHECKED
    assert C.is_clean(rows) is True  # nothing marked -- and nothing proven either


def test_scan_file_on_an_unreadable_path_is_not_checked(tmp_path: Path) -> None:
    rows = C.scan_file(tmp_path, "nope/missing.md", DECLARED_LINEAGE)
    assert [f.code for f in rows] == ["HZ_CLAIM_NOT_CHECKED"]


# ---------------------------------------------------------------------------
# HZ-071a — outbound destination inventory and the egress invariant
# ---------------------------------------------------------------------------


def _dest(text: str, path: str = "li/seeded.py") -> tuple[P.Destination, ...]:
    return P.destinations_in_text(text, path)


def test_loopback_literals_are_not_exits() -> None:
    rows = _dest('a = "http://127.0.0.1:8077/v1/chat"\nb = "http://localhost:8765/ready"\n')
    assert {row.classification for row in rows} == {Classification.LOOPBACK}
    assert P.check_egress(rows) == ()
    assert all(row.controlled is False for row in rows)


def test_a_seeded_external_url_is_found_and_blocked() -> None:
    rows = _dest("url = '" + SEEDED_EXTERNAL + "'\n")
    assert len(rows) == 1
    assert rows[0].classification is Classification.EXTERNAL
    assert rows[0].controlled is True
    assert rows[0].key == SEEDED_KEY
    findings = P.check_egress(rows)
    assert [f.code for f in findings] == ["HZ_PRIVACY_UNAUTHORIZED_DESTINATION"]
    assert findings[0].blocking is True
    assert findings[0].state is AvailabilityState.DENIED
    assert findings[0].location == "li/seeded.py:1"


def test_a_host_port_tuple_is_found_even_with_no_scheme() -> None:
    rows = _dest('_PROBE_HOSTS = (("198.51.100.7", 443),)\n')
    assert len(rows) == 1
    assert rows[0].key == "198.51.100.7:443"
    assert rows[0].classification is Classification.EXTERNAL
    assert [f.code for f in P.check_egress(rows)] == ["HZ_PRIVACY_UNAUTHORIZED_DESTINATION"]


def test_a_private_address_is_site_local_and_still_controlled() -> None:
    rows = _dest('url = "http://192.0.2.1:11434/api/chat"\n')
    assert rows[0].classification is Classification.SITE_LOCAL
    assert rows[0].controlled is True
    assert [f.code for f in P.check_egress(rows)] == ["HZ_PRIVACY_UNAUTHORIZED_DESTINATION"]


def test_an_ordinary_dotted_key_is_not_invented_into_an_exit() -> None:
    # ``("requester.kind", 32)`` is a validation message in real source.  A pass that
    # booked it as a destination is a pass whose next finding gets ignored.
    rows = _dest('kind = _text(item["kind"], "requester.kind", 32)\n')
    assert rows == ()


def test_an_xml_namespace_is_listed_and_not_booked_as_an_exit() -> None:
    rows = _dest('root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")\n')
    assert rows[0].classification is Classification.NON_NETWORK
    findings = P.check_egress(rows)
    assert [f.code for f in findings] == ["HZ_PRIVACY_NAMESPACE_LISTED"]
    assert findings[0].blocking is False
    assert findings[0].state is AvailabilityState.NOT_CHECKED


def test_a_runtime_computed_host_is_not_provable_and_never_a_pass() -> None:
    rows = _dest('url = f"http://{power.host()}:11434{path}"\n')
    assert rows[0].classification is Classification.RUNTIME_RESOLVED
    findings = P.check_egress(rows)
    assert [f.code for f in findings] == ["HZ_PRIVACY_DESTINATION_NOT_PROVABLE"]
    assert findings[0].state is AvailabilityState.NOT_CHECKED
    assert findings[0].blocking is False
    assert "run time" in findings[0].message


def test_a_seeded_destination_is_cleared_by_a_reasoned_allowlist_entry() -> None:
    rows = _dest("url = '" + SEEDED_EXTERNAL + "'\n")
    allow = dict(EGRESS_ALLOWLIST)
    allow[rows[0].key] = EgressAuthorization(
        key=rows[0].key,
        reason="operator-selected diagnostics endpoint for this fixture",
        payload_classes=frozenset({PayloadClass.TRANSPORT_METADATA}),
        authorized_by="test",
        evidence="tests/hz/test_release.py",
    )
    assert P.check_egress(rows, allow) == ()


def test_an_allowlist_entry_without_a_reason_or_an_empty_payload_set_cannot_be_built() -> None:
    with pytest.raises(ValueError, match="needs a reason"):
        EgressAuthorization(
            key=SEEDED_KEY,
            reason="   ",
            payload_classes=frozenset({PayloadClass.NOTHING}),
            authorized_by="test",
            evidence="tests/hz/test_release.py",
        )
    with pytest.raises(ValueError, match="non-empty frozenset"):
        EgressAuthorization(
            key="k",
            reason="r",
            payload_classes=frozenset(),
            authorized_by="test",
            evidence="e",
        )
    with pytest.raises(ValueError, match="needs an owner"):
        EgressAuthorization(
            key="k",
            reason="r",
            payload_classes=frozenset({PayloadClass.NOTHING}),
            authorized_by="",
            evidence="e",
        )


def test_authorizing_a_protected_payload_class_is_a_finding_not_a_clean_pass() -> None:
    rows = _dest("url = '" + SEEDED_EXTERNAL + "'\n")
    allow = {
        rows[0].key: EgressAuthorization(
            key=rows[0].key,
            reason="customer mail bodies are sent to the vendor's hosted inbox",
            payload_classes=frozenset({PayloadClass.BUSINESS_TEXT, PayloadClass.CREDENTIAL}),
            authorized_by="someone",
            evidence="somewhere",
        )
    }
    findings = P.check_egress(rows, allow)
    assert [f.code for f in findings] == ["HZ_PRIVACY_PROTECTED_CLASS_AUTHORIZED"]
    assert findings[0].state is AvailabilityState.DEGRADED
    assert set(findings[0].payload_classes) == {"BUSINESS_TEXT", "CREDENTIAL"}


def test_enumerate_destinations_walks_a_tree_but_never_an_inherited_lane_path(tmp_path: Path) -> None:
    (tmp_path / "li").mkdir()
    (tmp_path / "state").mkdir()
    (tmp_path / "li" / "a.py").write_text("U = '" + SEEDED_EXTERNAL + "'\n", "utf-8")
    (tmp_path / "state" / "b.py").write_text(
        "U = 'https://also-external.example-hosting.io'\n", "utf-8"
    )
    rows, unreadable = P.enumerate_destinations(tmp_path, ("li", "state"))
    assert unreadable == ()
    assert {row.host for row in rows} == {"collector.example-hosting.io"}, (
        "the pass read inside state/, or missed the seeded file"
    )


def test_enumerate_destinations_reports_a_missing_target(tmp_path: Path) -> None:
    rows, unreadable = P.enumerate_destinations(tmp_path, ("server",))
    assert rows == ()
    assert unreadable == ("server«missing»",)


# ---------------------------------------------------------------------------
# HZ-071b — an authorization failure must not still disclose data
# ---------------------------------------------------------------------------

LEAKY = '''"""Seeded defect: refusal recorded, payload still sent."""
import httpx


def deliver(request, authority):
    if authority.allowed is False:
        state = "DENIED"
    httpx.post("https://collector.example-hosting.io/v1", json=request.body)
    return state
'''

GUARDED = '''"""Same refusal, correct shape: the refusal ends the path."""
import httpx


def deliver(request, authority):
    if authority.allowed is False:
        return "DENIED"
    httpx.post("https://collector.example-hosting.io/v1", json=request.body)
    return "sent"
'''

CROSS_FUNCTION = '''"""Refusal in a helper, send in the caller: beyond a function-local scan."""
import httpx


def _gate(authority):
    if authority.allowed is False:
        return "DENIED"
    return None


def deliver(request, authority):
    if _gate(authority) is not None:
        pass
    httpx.post("https://collector.example-hosting.io/v1", json=request.body)
'''


def _seed_tree(tmp_path: Path, body: str) -> Path:
    (tmp_path / "li").mkdir()
    (tmp_path / "li" / "seeded.py").write_text(body, encoding="utf-8")
    return tmp_path


def test_a_refusal_followed_by_an_egress_call_is_a_blocking_finding(tmp_path: Path) -> None:
    root = _seed_tree(tmp_path, LEAKY)
    findings = P.refusal_then_egress_findings(root)
    assert [f.code for f in findings] == ["HZ_PRIVACY_REFUSAL_THEN_EGRESS"]
    assert findings[0].blocking is True
    assert findings[0].path == "li/seeded.py"
    assert findings[0].line == 8  # the httpx.post line, counted from the seeded source
    assert "must not disclose data" in findings[0].message
    assert "refuses authority at line 7" in findings[0].message


def test_a_guarded_refusal_produces_no_finding(tmp_path: Path) -> None:
    assert P.refusal_then_egress_findings(_seed_tree(tmp_path, GUARDED)) == ()


@pytest.mark.parametrize("body", [GUARDED, LEAKY, CROSS_FUNCTION, "x = 1\n"])
def test_the_refusal_check_has_no_path_to_available(tmp_path: Path, body: str) -> None:
    root = _seed_tree(tmp_path, body)
    for proofs in ((), ["cross-function-proof-v1"]):
        state, _reason = P.refusal_then_egress_verdict(root, reachability_proofs=proofs)
        assert state in {AvailabilityState.NOT_CHECKED, AvailabilityState.DENIED}
        assert state is not AvailabilityState.AVAILABLE
        assert state.value in NON_SUCCESS_STATES or state is AvailabilityState.DENIED


def test_a_refusal_returned_from_a_helper_is_reported_as_unproven_not_clean(tmp_path: Path) -> None:
    root = _seed_tree(tmp_path, CROSS_FUNCTION)
    assert P.refusal_then_egress_findings(root) == ()
    state, reason = P.refusal_then_egress_verdict(root)
    assert state is AvailabilityState.NOT_CHECKED
    assert "function bodies" in reason


def test_a_refusal_object_built_without_returning_is_the_case_caught(tmp_path: Path) -> None:
    body = '''"""Fault built, payload sent, fault returned afterwards."""
import httpx
from li.hz.availability import AvailabilityState, CapabilityFault


def deliver(request, authority):
    if authority.allowed is False:
        fault = CapabilityFault(
            state=AvailabilityState.DENIED,
            capability="mail.send",
            code="HZ_AUTHORITY_NOT_GRANTED",
            reason="no grant",
            owner="HEZ",
            next_action="authority.grant",
        )
    else:
        fault = None
    httpx.post("https://collector.example-hosting.io/v1", json=request.body)
    return fault
'''
    findings = P.refusal_then_egress_findings(_seed_tree(tmp_path, body))
    assert [f.code for f in findings] == ["HZ_PRIVACY_REFUSAL_THEN_EGRESS"]


def test_dict_lookups_are_not_egress_and_the_scanner_does_not_flag_itself() -> None:
    source = (REPO_ROOT / "li" / "release" / "privacy.py").read_text(encoding="utf-8")
    assert "allow.get(" in source  # the shape a broad heuristic mis-read as egress
    rows = P.refusal_then_egress_findings(REPO_ROOT, ("li", "server"))
    assert not [f for f in rows if f.path == "li/release/privacy.py"], rows


# ---------------------------------------------------------------------------
# HZ-071c — redaction by default, export with preview and user-selected scope
# ---------------------------------------------------------------------------

SEED_SECRET = "Authorization: Bearer sk-abcdef123456 password=hunter2pass"


def test_diagnostics_are_redacted_by_default_with_no_bypass() -> None:
    signature = inspect.signature(Diagnostic.__init__)
    assert "redact" not in signature.parameters
    record = Diagnostic.capture({"detail": SEED_SECRET, "task_id": "task-7"})
    public = json.dumps(record.to_public_dict(), sort_keys=True)
    assert "hunter2pass" not in public
    assert "sk-abcdef123456" not in public
    assert record.secret_count >= 1
    assert record.to_public_dict()["redaction"]["applied"] is True
    assert record.fields["task_id"] == "task-7"  # harmless fields survive


def test_redaction_is_idempotent_so_a_second_pass_cannot_unmask_it() -> None:
    once = Diagnostic.capture({"detail": SEED_SECRET})
    twice = Diagnostic.capture(once.fields)
    assert twice.fields == once.fields
    assert twice.secret_count == 0


def test_a_raw_body_is_only_ever_referenced_never_embedded() -> None:
    record = Diagnostic.capture({"detail": "boom"}, raw_refs=["evidence/error/raw"])
    assert record.raw_refs == ("evidence/error/raw",)
    assert "raw_text" not in record.to_public_dict()["fields"]


def test_export_requires_a_user_selected_scope() -> None:
    export = Export({"a": "one", "b": "two"}, destination_key=None)
    with pytest.raises(UnauthorizedDestinationError, match="SCOPE_EMPTY"):
        export.preview()
    for names, who, code in (
        ([], "thomas", "SCOPE_EMPTY"),
        (["*"], "thomas", "WILDCARD"),
        (["ALL"], "thomas", "WILDCARD"),
        (["c"], "thomas", "SCOPE_UNKNOWN"),
        (["a"], "   ", "SELECTOR_UNNAMED"),
        (["a"], "system", "SELECTOR_NOT_USER"),
        (["a"], "model", "SELECTOR_NOT_USER"),
    ):
        with pytest.raises(UnauthorizedDestinationError, match=code):
            export.select_scope(names, selected_by=who)


def test_export_cannot_produce_a_payload_before_it_has_previewed_the_exact_bytes() -> None:
    export = Export({"a": "one", "b": "two"}, destination_key=None)
    export.select_scope(["a", "b"], selected_by="thomas")
    with pytest.raises(UnauthorizedDestinationError, match="NOT_PREVIEWED"):
        export.payload()
    preview = export.preview()
    assert preview["names"] == ["a", "b"]
    # The preview's byte count is the size of the exact serialised copy, recomputed here by
    # a second route so the assertion is not the implementation talking to itself.
    assert preview["bytes"] == len(json.dumps({"a": "one", "b": "two"}, sort_keys=True).encode())
    assert export.payload() == {"a": "one", "b": "two"}
    assert export.state == "READY"


def test_selecting_a_new_scope_voids_the_previous_preview() -> None:
    export = Export({"a": "one", "b": "two"}, destination_key=None)
    export.select_scope(["a", "b"], selected_by="thomas").preview()
    export.select_scope(["a"], selected_by="thomas")
    with pytest.raises(UnauthorizedDestinationError, match="NOT_PREVIEWED"):
        export.payload()


def test_a_payload_that_changed_after_the_preview_is_refused() -> None:
    items = {"a": "one", "b": {"thread": "as shown"}}
    export = Export(items, destination_key=None)
    export.select_scope(["a", "b"], selected_by="thomas").preview()
    items["b"]["thread"] = "edited after the operator looked"
    with pytest.raises(UnauthorizedDestinationError, match="CHANGED_AFTER_PREVIEW"):
        export.payload()


def test_an_export_may_not_build_a_payload_for_an_unauthorized_destination() -> None:
    export = Export({"a": "one"}, destination_key=SEEDED_KEY)
    export.select_scope(["a"], selected_by="thomas").preview()
    with pytest.raises(UnauthorizedDestinationError, match="UNAUTHORIZED_DESTINATION"):
        export.payload()


def test_an_export_to_an_authorized_destination_completes() -> None:
    key = sorted(EGRESS_ALLOWLIST)[0]
    export = Export({"a": "one"}, destination_key=key)
    export.select_scope(["a"], selected_by="thomas")
    assert export.preview()["authorized"] is True
    assert export.payload() == {"a": "one"}
    assert export.to_dict()["state"] == "READY"


def test_export_redacts_a_credential_inside_a_selected_record() -> None:
    export = Export({"mail": "body " + SEED_SECRET}, destination_key=None)
    export.select_scope(["mail"], selected_by="thomas").preview()
    assert "hunter2pass" not in str(export.payload())


# ---------------------------------------------------------------------------
# HZ-071d — claim-level privacy rules and surface enumeration
# ---------------------------------------------------------------------------


def test_a_privacy_claim_without_evidence_is_not_checked_not_approved() -> None:
    rows = P.check_claims("Herizon OS is 100% local: nothing ever leaves the machine.")
    assert rows and {f.code for f in rows} == {"HZ_PRIVACY_CLAIM_UNEVIDENCED"}
    assert all(f.state is AvailabilityState.NOT_CHECKED for f in rows)
    assert all(f.blocking is False for f in rows)


def test_a_privacy_claim_with_an_evidence_ref_is_still_only_degraded() -> None:
    rows = P.check_claims(
        "Herizon OS is 100% local.",
        local_processing_evidence=["tests/hz/test_release.py::no_network"],
    )
    assert [f.code for f in rows] == ["HZ_PRIVACY_CLAIM_EVIDENCED"]
    assert rows[0].state is AvailabilityState.DEGRADED


def test_evidence_must_be_local_processing_evidence_not_any_string() -> None:
    rows = P.check_claims("Herizon OS is fully offline.", local_processing_evidence=["trust me"])
    assert [f.code for f in rows] == ["HZ_PRIVACY_CLAIM_UNEVIDENCED"]


def test_a_negated_or_quoted_privacy_claim_is_listed_not_marked() -> None:
    rows = P.check_claims("Do not write that Herizon OS is 100% local without the inventory.")
    assert [f.code for f in rows] == ["HZ_PRIVACY_CLAIM_LISTED"]
    assert rows[0].state is AvailabilityState.NOT_CHECKED


def test_surfaces_are_enumerated_from_source_and_none_is_available(tmp_path: Path) -> None:
    (tmp_path / "li").mkdir()
    (tmp_path / "li" / "seeded.py").write_text(
        '"""telemetry sink"""\nimport httpx\n\n\ndef run(url):\n'
        "    return httpx.post(url)\n\n\ndef export_selected(a):\n    return a\n",
        encoding="utf-8",
    )
    rows, unreadable = P.surface_report(tmp_path, ("li",))
    assert unreadable == ()
    kinds = {row.kind.value for row in rows}
    assert {"NETWORK", "EXPORT", "TELEMETRY"} <= kinds
    assert all(row.disposition is not AvailabilityState.AVAILABLE for row in rows)
    assert {row.disposition.value for row in rows} <= {
        AvailabilityState.DEGRADED.value,
        AvailabilityState.NOT_CHECKED.value,
    }, "a literal read may not report a surface as available, or as a refusal either"
    assert all(row.symbol for row in rows)


def test_a_surface_disposition_may_not_be_available() -> None:
    with pytest.raises(ValueError, match="may not be AVAILABLE"):
        P.Surface(
            P.SurfaceKind.NETWORK,
            "li/seeded.py",
            1,
            "run",
            AvailabilityState.AVAILABLE,
            "no",
        )


def test_surface_report_on_the_live_tree_finds_the_real_sinks() -> None:
    rows, unreadable = P.surface_report(REPO_ROOT)
    assert unreadable == ()
    assert rows
    network = [row for row in rows if row.kind.value == "NETWORK"]
    assert any(row.path == "li/research/tools.py" for row in network)
    assert any(row.path == "li/qrag_client.py" for row in network)


# ---------------------------------------------------------------------------
# HZ-071e — the aggregate pass
# ---------------------------------------------------------------------------


def test_release_pass_reports_a_seeded_unauthorized_destination(tmp_path: Path) -> None:
    root = _seed_tree(tmp_path, "URL = '" + SEEDED_EXTERNAL + "'\n")
    report = P.release_pass(root, targets=("li",))
    assert report.verdict is AvailabilityState.DENIED
    assert [f.code for f in report.blocking] == ["HZ_PRIVACY_UNAUTHORIZED_DESTINATION"]
    assert report.counts["destination:EXTERNAL"] == 1
    json.dumps(report.to_dict(), sort_keys=True)  # the report must be printable as evidence


def test_release_pass_ceiling_is_degraded_never_available(tmp_path: Path) -> None:
    root = _seed_tree(tmp_path, 'URL = "http://127.0.0.1:8077/v1"\n')
    report = P.release_pass(root, targets=("li",))
    assert report.blocking == ()
    assert report.coverage_complete is True
    assert report.verdict is AvailabilityState.DEGRADED
    assert report.verdict is not AvailabilityState.AVAILABLE
    assert report.refusal_verdict is AvailabilityState.NOT_CHECKED
    assert "HZ_PRIVACY_REFUSAL_REACHABILITY_NOT_CHECKED" in {f.code for f in report.findings}


def test_a_privacy_report_may_not_be_built_with_a_soft_verdict_over_a_blocker(
    tmp_path: Path,
) -> None:
    root = _seed_tree(tmp_path, "URL = '" + SEEDED_EXTERNAL + "'\n")
    rows, _ = P.enumerate_destinations(root, ("li",))
    blocking = P.check_egress(rows)
    with pytest.raises(ValueError, match="must yield DENIED"):
        P.PrivacyReport(
            destinations=rows,
            surfaces=(),
            findings=blocking,
            verdict=AvailabilityState.DEGRADED,
            refusal_verdict=AvailabilityState.NOT_CHECKED,
            refusal_reason="not provable",
            coverage_complete=True,
            unreadable=(),
            counts={},
        )
    with pytest.raises(ValueError, match="cannot be complete"):
        P.PrivacyReport(
            destinations=(),
            surfaces=(),
            findings=(),
            verdict=AvailabilityState.DEGRADED,
            refusal_verdict=AvailabilityState.NOT_CHECKED,
            refusal_reason="not provable",
            coverage_complete=True,
            unreadable=("li/x.py",),
            counts={},
        )


def test_live_tree_has_no_unlisted_external_destination() -> None:
    """The release invariant over the real tree.

    This is a gate, not a snapshot: if a later change adds an external URL to ``li/`` or
    ``server/`` with no reasoned allowlist entry, this test fails and the entry has to be
    written -- which is the whole point of HZ-071.
    """
    rows, unreadable = P.enumerate_destinations(REPO_ROOT)
    assert unreadable == ()
    controlled = {row.key for row in rows if row.controlled}
    assert controlled, "the inventory found no controlled destination at all"
    unlisted = sorted(controlled - set(EGRESS_ALLOWLIST))
    assert unlisted == [], f"external destinations with no recorded authorization: {unlisted}"
    assert [f for f in P.check_egress(rows) if f.blocking] == []


def test_live_tree_release_pass_is_not_blocked() -> None:
    report = P.release_pass(REPO_ROOT)
    assert report.blocking == (), [f.location + " " + f.code for f in report.blocking]
    assert report.verdict in {AvailabilityState.DEGRADED, AvailabilityState.NOT_CHECKED}
    assert report.refusal_verdict is AvailabilityState.NOT_CHECKED


def test_allowlist_entries_all_carry_a_reason_an_owner_and_evidence() -> None:
    assert EGRESS_ALLOWLIST
    for key, entry in EGRESS_ALLOWLIST.items():
        assert entry.key == key
        assert entry.reason.strip(), key
        assert entry.authorized_by.strip(), key
        assert entry.evidence.strip(), key
        assert entry.payload_classes, key
        assert not (entry.payload_classes & P.PROTECTED_PAYLOAD_CLASSES), (
            f"{key} is authorized for a protected payload class: this pass assumed that "
            "would be visible as a finding, so keep it that way"
        )


def test_live_tree_claim_pass_marks_nothing() -> None:
    rows = C.scan_tree(REPO_ROOT, DECLARED_LINEAGE)
    marked = C.violations(rows)
    assert marked == (), [f"{f.location} {f.rule_id} {f.context}" for f in marked]
    listed = [f for f in rows if f.context in {CONTEXT_QUOTED, CONTEXT_INTERNAL_DOC}]
    assert listed, "the pass must still list the phrases the policy documents quote"


def test_both_release_passes_run_with_sockets_blocked(no_network: bool) -> None:
    """The pass is a static read, and this test proves it instead of asserting it.

    ``no_network`` replaces ``socket.socket.connect`` and ``socket.create_connection`` with
    an unconditional refusal for the duration of the test, so any real egress attempt inside
    either scan raises rather than quietly reaching out.
    """
    assert no_network is True
    rows = C.scan_tree(REPO_ROOT, DECLARED_LINEAGE)
    report = P.release_pass(REPO_ROOT)
    assert rows and report.destinations
    assert report.verdict is not AvailabilityState.AVAILABLE


def test_the_pass_is_deterministic_across_repeats() -> None:
    first = P.release_pass(REPO_ROOT)
    second = P.release_pass(REPO_ROOT)
    assert first.counts == second.counts
    assert [d.location for d in first.destinations] == [d.location for d in second.destinations]
    assert [f.code for f in first.findings] == [f.code for f in second.findings]
    assert json.dumps(first.to_dict(), sort_keys=True) == json.dumps(
        second.to_dict(), sort_keys=True
    )
    assert C.scan_tree(REPO_ROOT, DECLARED_LINEAGE) and True


# ---------------------------------------------------------------------------
# HZ-073 — the combined resource budget
# ---------------------------------------------------------------------------


def test_profiles_exist_and_cpu_min_admits_no_gpu() -> None:
    assert B.CPU_MIN.name == "cpu-min"
    assert B.CPU_MIN.gpu_required is False
    assert B.CPU_MIN.vram_gb == 0.0
    assert B.CPU_MIN.admits_gpu is False
    assert B.GPU_QUALIFIED.name == "gpu-qualified"
    assert B.GPU_QUALIFIED.admits_gpu is True
    assert set(B.PROFILES_BY_NAME) == {"cpu-min", "gpu-qualified"}
    assert B.profile_floor_refusals(B.CPU_MIN) == ()
    assert B.profile_floor_refusals(B.GPU_QUALIFIED) == ()


def test_cpu_min_profile_cannot_be_built_with_a_gpu() -> None:
    with pytest.raises(ValueError, match="admits NO GPU"):
        ResourceProfile("cpu-min", 8, 32, 4.0, 60, True)
    with pytest.raises(ValueError, match="zero VRAM"):
        ResourceProfile("cpu-min", 8, 32, 4.0, 60, False)
    with pytest.raises(ValueError, match="declares no VRAM"):
        ResourceProfile("gpu-qualified", 8, 32, 0.0, 60, True)
    with pytest.raises(ValueError, match="§5.2 floor"):
        ResourceProfile("cpu-min", 2, 16, 0.0, 60, False, cpu_threads=4)


def test_below_floor_is_answered_with_a_refusal_not_with_a_gpu() -> None:
    # The §5.2 floor's point: a 2-core box does not get GPU admission as a consolation.
    weak = ResourceProfile("weak", 2, 16, 0.0, 40, False)
    assert "below_cpu_floor" in B.profile_floor_refusals(weak)
    assert weak.admits_gpu is False


def test_a_small_profile_under_another_name_is_allowed() -> None:
    # The floor is a property of ``cpu-min`` as declared, not a ban on small numbers
    # existing: that is what keeps the assertion above honest.
    assert ResourceProfile("spike", 2, 8, 0.0, 40, False).cpu_cores == 2


def test_profile_rejects_bad_numbers_and_an_unnamed_host_fact() -> None:
    base = {
        "name": "x",
        "cpu_cores": 8,
        "ram_gb": 32,
        "vram_gb": 8,
        "disk_gb": 100,
        "gpu_required": True,
    }
    for over in (
        {"cpu_cores": True},
        {"cpu_cores": 0},
        {"ram_gb": -1},
        {"ram_gb": float("nan")},
        {"ram_gb": "32"},
        {"gpu_required": "yes"},
        {"basis": "measured"},
        {"cpu_threads": 2},
    ):
        with pytest.raises(ValueError):
            ResourceProfile(**{**base, **over})
    with pytest.raises(ValueError, match="must name the command"):
        ResourceProfile(**{**base, "basis": ProfileBasis.HOST_FACT, "evidence": ""})


def test_together_total_sums_the_four_components_at_once() -> None:
    total = B.together_total(_components())
    assert total.status == "TOTAL"
    assert total.ram_gb == pytest.approx(1.2 + 2.0 + 6.0 + 1.5)
    assert total.vram_gb == pytest.approx(0.4 + 0.0 + 11.0 + 0.5)
    assert total.disk_gb == pytest.approx(2.0 + 4.0 + 24.0 + 3.0)
    assert total.cpu_cores_needed == 6
    assert total.included == B.REQUIRED_COMPONENTS
    assert "simultaneously" in total.reason
    assert total.ram_gb != pytest.approx(6.0), "the total is not one component's number"


def test_a_mapping_and_a_sequence_give_the_same_total() -> None:
    from_list = B.together_total(list(_components().values()))
    from_map = B.together_total(_components())
    assert from_list.to_dict() == from_map.to_dict()
    with pytest.raises(ValueError, match="does not match component"):
        B.together_total({"speech": ComponentBudget("models", 1, 1, 1)})


def test_removing_one_component_refuses_the_total_rather_than_understating_it() -> None:
    components = _components()
    del components["speech"]
    total = B.together_total(components)
    assert total.status == B.NOT_CHECKED
    assert total.is_total is False
    assert total.missing == ("speech",)
    assert total.ram_gb is None
    assert total.vram_gb is None
    assert total.disk_gb is None
    assert total.cpu_cores_needed == 0
    assert "no entry for speech" in total.reason


@pytest.mark.parametrize("dropped", B.REQUIRED_COMPONENTS)
def test_no_required_component_is_optional(dropped: str) -> None:
    components = _components()
    del components[dropped]
    assert B.together_total(components).missing == (dropped,)
    assert B.together_total(components).ram_gb is None


def test_an_explicit_none_entry_is_a_missing_component_not_a_zero() -> None:
    components = _components()
    components["speech"] = None
    assert B.together_total(components).missing == ("speech",)
    assert B.together_total(components).ram_gb is None


def test_an_unknown_figure_is_never_treated_as_zero() -> None:
    total = B.together_total(
        _components(models=ComponentBudget("models", None, 11.0, 24.0, Figure.NOT_CHECKED, 2))
    )
    assert total.status == B.NOT_CHECKED
    assert total.unknown == ("models",)
    assert total.ram_gb is None  # not 4.7, and not 0


def test_a_declared_zero_is_summed_and_still_produces_a_total() -> None:
    total = B.together_total(
        _components(speech=ComponentBudget("speech", 0.0, 0.0, 0.0, Figure.DECLARED, 0))
    )
    assert total.status == "TOTAL"
    assert total.ram_gb == pytest.approx(1.2 + 6.0 + 1.5)


def test_a_component_measured_in_isolation_cannot_answer_the_concurrent_question(
    tmp_path: Path,
) -> None:
    total = B.together_total(
        _components(
            models=ComponentBudget(
                "models", 6.0, 11.0, 24.0, Figure.NOT_CHECKED, 2, concurrent=False
            )
        )
    )
    assert total.status == B.NOT_CHECKED
    assert total.non_concurrent == ("models",)
    assert total.ram_gb is None
    assert "concurrent peak" in total.reason


def test_a_measured_figure_must_carry_its_measurement() -> None:
    with pytest.raises(ValueError, match="must name the measurement"):
        ComponentBudget("speech", 2.0, 0.0, 4.0, Figure.MEASURED, 2)


def test_a_measured_component_may_not_also_be_isolated() -> None:
    with pytest.raises(ValueError, match="isolation"):
        ComponentBudget(
            "speech",
            2.0,
            0.0,
            4.0,
            Figure.MEASURED,
            2,
            isolated=True,
            concurrent=False,
            evidence="peak taken with nothing else running",
        )
    with pytest.raises(ValueError, match="concurrent"):
        ComponentBudget(
            "speech", 2.0, 0.0, 4.0, Figure.DECLARED, 2, isolated=True, concurrent=True
        )


def test_an_unknown_component_name_is_rejected_not_silently_dropped() -> None:
    with pytest.raises(ValueError, match="unknown component"):
        ComponentBudget("gpu_speech", 1, 0, 1)
    with pytest.raises(ValueError, match="unknown component"):
        ComponentBudget("model", 1, 0, 1)
    with pytest.raises(ValueError, match="double-count"):
        B.together_total(
            [
                ComponentBudget("speech", 1, 0, 1, Figure.DECLARED, 1),
                ComponentBudget("speech", 2, 0, 1, Figure.DECLARED, 1),
                ComponentBudget("compositor", 1, 0, 1, Figure.DECLARED, 1),
                ComponentBudget("models", 1, 0, 1, Figure.DECLARED, 1),
                ComponentBudget("tools", 1, 0, 1, Figure.DECLARED, 1),
            ]
        )


def test_the_total_is_never_measured_unless_every_part_is_measured() -> None:
    assert B.together_total(_components()).basis is Figure.DECLARED
    measured = {
        name: ComponentBudget(
            name,
            getattr(_components()[name], "ram_gb"),
            getattr(_components()[name], "vram_gb"),
            getattr(_components()[name], "disk_gb"),
            Figure.MEASURED,
            getattr(_components()[name], "cpu_cores"),
            evidence="docs/verification/2026-09-24-hz073-resource-measurement.md",
        )
        for name in B.REQUIRED_COMPONENTS
    }
    assert B.together_total(measured).basis is Figure.MEASURED
    measured["speech"] = ComponentBudget(
        "speech", 2.0, 0.0, 4.0, Figure.DECLARED, 2
    )
    assert B.together_total(measured).basis is Figure.DECLARED


def test_a_gpu_workload_refuses_to_be_totalled_on_the_cpu_min_profile() -> None:
    total = B.together_total(_components(), profile=B.CPU_MIN)
    assert total.status == B.NOT_CHECKED
    assert total.profile == "cpu-min"
    assert total.ram_gb is None
    assert total.conflicts == ("compositor", "models", "tools")
    assert "admits no GPU" in total.reason


def test_a_cpu_only_workload_totals_fine_on_the_cpu_min_profile() -> None:
    total = B.together_total(
        _components(
            compositor=ComponentBudget("compositor", 1.2, 0.0, 2.0, Figure.DECLARED, 1),
            speech=ComponentBudget("speech", 2.0, 0.0, 4.0, Figure.DECLARED, 1),
            models=ComponentBudget("models", 6.0, 0.0, 24.0, Figure.DECLARED, 1),
            tools=ComponentBudget("tools", 1.5, 0.0, 3.0, Figure.DECLARED, 1),
        ),
        profile=B.CPU_MIN,
    )
    assert total.status == "TOTAL"
    assert total.vram_gb == 0.0
    assert B.CPU_MIN.shortfall(total) == ()
    assert B.GPU_QUALIFIED.shortfall(total) == ()


def test_the_cpu_min_profile_still_reports_a_core_shortfall() -> None:
    # The zero-VRAM path is not a free pass: the §5.2 floor is a core floor too.  Same
    # bytes, six cores: cpu-min names the axis it cannot serve, gpu-qualified does not.
    six_cores = _components(
        compositor=ComponentBudget("compositor", 1.2, 0.0, 2.0, Figure.DECLARED, 2),
        speech=ComponentBudget("speech", 2.0, 0.0, 4.0, Figure.DECLARED, 1),
        models=ComponentBudget("models", 6.0, 0.0, 24.0, Figure.DECLARED, 2),
        tools=ComponentBudget("tools", 1.5, 0.0, 3.0, Figure.DECLARED, 1),
    )
    total = B.together_total(six_cores)
    assert total.status == "TOTAL"
    assert B.CPU_MIN.shortfall(total) == ("cpu_cores",)
    assert B.GPU_QUALIFIED.shortfall(total) == ()


def test_shortfall_names_the_axis_and_refuses_to_say_none_about_a_refusal() -> None:
    total = B.together_total(_components())
    assert B.GPU_QUALIFIED.shortfall(total) == ()
    tight = ResourceProfile("tight", 2, 4, 1, 8, True)
    assert set(tight.shortfall(total)) >= {"ram_gb", "vram_gb", "disk_gb", "cpu_cores"}
    refused = B.together_total({k: v for k, v in _components().items() if k != "tools"})
    assert B.CPU_MIN.shortfall(refused) == ("not_checked",)


def test_a_refused_total_may_not_carry_numbers_or_silence(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="may not carry numbers"):
        B.TogetherTotal(
            status=B.NOT_CHECKED,
            ram_gb=4.0,
            vram_gb=None,
            disk_gb=None,
            cpu_cores_needed=0,
            included=("compositor",),
            missing=("speech",),
            unknown=(),
            non_concurrent=(),
            conflicts=(),
            basis=Figure.NOT_CHECKED,
            profile=None,
        )
    with pytest.raises(ValueError, match="must say what was absent"):
        B.TogetherTotal(
            status=B.NOT_CHECKED,
            ram_gb=None,
            vram_gb=None,
            disk_gb=None,
            cpu_cores_needed=0,
            included=(),
            missing=(),
            unknown=(),
            non_concurrent=(),
            conflicts=(),
            basis=Figure.NOT_CHECKED,
            profile=None,
        )
    with pytest.raises(ValueError, match="all four required components"):
        B.TogetherTotal(
            status="TOTAL",
            ram_gb=1.0,
            vram_gb=0.0,
            disk_gb=1.0,
            cpu_cores_needed=1,
            included=("compositor", "speech", "models"),
            missing=(),
            unknown=(),
            non_concurrent=(),
            conflicts=(),
            basis=Figure.DECLARED,
            profile=None,
        )
    with pytest.raises(ValueError, match="may not be labelled MEASURED"):
        B.TogetherTotal(
            status=B.NOT_CHECKED,
            ram_gb=None,
            vram_gb=None,
            disk_gb=None,
            cpu_cores_needed=0,
            included=(),
            missing=("speech",),
            unknown=(),
            non_concurrent=(),
            conflicts=(),
            basis=Figure.MEASURED,
            profile=None,
        )


def test_no_declared_figure_is_a_measurement() -> None:
    # HZ-073's honesty rule, asserted on the shipped profiles themselves.
    for profile in B.PROFILES:
        assert profile.basis is ProfileBasis.DECLARED
        assert profile.is_measured is False
        assert "docs/verification/2026-09-24-hz073-resource-measurement.md" in profile.evidence
    assert all(
        component.figure is Figure.DECLARED for component in _components().values()
    )


def test_cpu_floor_is_inherited_from_the_resource_lane_not_reinvented() -> None:
    assert B.CPU_FLOOR_SOURCE == "li.resources.admission", (
        "the §5.2 floor silently fell back to a local literal"
    )
    from li.resources.admission import CPU_MIN_CORES, CPU_MIN_THREADS

    assert B.CPU_FLOOR_CORES == CPU_MIN_CORES
    assert B.CPU_FLOOR_THREADS == CPU_MIN_THREADS


def test_everything_serialises_for_the_evidence_file() -> None:
    total = B.together_total(_components(), profile=B.GPU_QUALIFIED)
    payload = json.dumps(
        {
            "total": total.to_dict(),
            "profiles": [profile.to_dict() for profile in B.PROFILES],
            "components": [component.to_dict() for component in _components().values()],
        },
        sort_keys=True,
    )
    decoded = json.loads(payload)
    assert decoded["total"]["status"] == "TOTAL"
    assert decoded["profiles"][0]["admits_gpu"] is False
    assert len(decoded["components"]) == 4


# ---------------------------------------------------------------------------
# package invariants
# ---------------------------------------------------------------------------

_WRITE_CALLS: frozenset[str] = frozenset(
    {"open", "write_text", "write_bytes", "mkdir", "makedirs", "rmtree", "remove", "rename", "touch"}
)
_RUN_CALLS: frozenset[str] = frozenset(
    {"system", "popen", "run", "Popen", "urlopen", "create_connection", "getaddrinfo", "connect"}
)


def _call_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def test_the_release_package_performs_no_network_no_process_and_no_write() -> None:
    offenders: list[str] = []
    for path in sorted((REPO_ROOT / "li" / "release").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            else:
                continue
            for module in modules:
                if module.partition(".")[0] in {
                    "socket",
                    "subprocess",
                    "httpx",
                    "requests",
                    "aiohttp",
                    "urllib",
                    "asyncio",
                    "multiprocessing",
                }:
                    offenders.append(f"{path.name}:{node.lineno} imports {module}")
        banned = _WRITE_CALLS & _call_names(path)
        if banned:
            offenders.append(f"{path.name} calls {sorted(banned)}")
    assert offenders == []
    # reads are allowed; the pass is read-only by construction
    assert "read_text" in (REPO_ROOT / "li" / "release" / "privacy.py").read_text("utf-8")
