"""HZ-054 — language packs: six independently-stateful facets, visibly unsupported.

The controls here prove three things the spec asks for and one the spec forbids:

* a candidate with **no assets** is ``not_checked``;
* a UI asset alone does **not** make a pack ready — every facet is needed;
* a non-ready pack always carries a visible unsupported message;
* English may never be handed back *presented as a translation*.

The first additional language is **not chosen by this lane**: the owner has not declared
a priority, so the mechanism is parameterized by locale and every candidate record keeps
``owner_decision_pending=True``.
"""
from __future__ import annotations

import dataclasses

import pytest

from li.i18n.packs import (
    CANDIDATE_LOCALES,
    FACETS,
    FIRST_ADDITIONAL_LANGUAGE,
    LANGUAGE_CANDIDATES,
    SOURCE_LOCALE,
    Asset,
    Candidate,
    CopyResolution,
    FacetReadiness,
    FacetState,
    LanguagePack,
    OwnerDecision,
    OwnerDecisionRequired,
    PackAssets,
    PackRegistry,
    PackState,
    PackStatus,
    SilentFallbackRefused,
    candidate_packs,
    empty_candidate_pack,
    english_source_pack,
    normalize_locale,
    pack_registry,
    pack_registry_with,
    pack_status,
    promote_pack,
    promotion_gate,
    resolve_copy,
    select_first_additional_language,
)

TS = "2026-09-24T00:00:00+00:00"
LOCALES = ("es", "fr", "de", "pt-BR", "zh-CN")


def asset(facet: str, locale: str = "fr", *, reference: str = "", derived: bool = False, reviewed: bool = True) -> Asset:
    tag = normalize_locale(locale).lower().replace("-", "_")
    return Asset(
        facet=facet,
        reference=reference or f"packs/{tag}/{facet}.json",
        locale=locale,
        derived_from=f"packs/en/{facet}.json" if derived else "",
        native_reviewed=reviewed,
    )


def complete_assets(locale: str, **overrides: Asset | None) -> PackAssets:
    fields = {facet: asset(facet, locale) for facet in FACETS}
    fields.update(overrides)
    return PackAssets(**fields)


def pack(locale: str = "fr", assets: PackAssets | None = None, **kw: object) -> LanguagePack:
    return LanguagePack(
        locale=locale,
        english_name=locale.upper(),
        native_name=locale,
        assets=assets if assets is not None else PackAssets(),
        **kw,  # type: ignore[arg-type]
    )


# --------------------------------------------------------------------- the six facets


class TestFacets:
    def test_the_six_facets_are_the_ones_the_spec_names(self) -> None:
        assert FACETS == ("ui", "help", "asr", "tts", "locale", "terminology")

    def test_facet_state_is_binary_and_stated(self) -> None:
        assert {member.value for member in FacetState} == {"ready", "not_ready"}
        with pytest.raises(ValueError):
            FacetReadiness(facet="ui", state=FacetState.NOT_READY, reason="")
        with pytest.raises(ValueError):
            FacetReadiness(facet="ui", state=FacetState.READY, reason="but not really")
        with pytest.raises(ValueError):
            FacetReadiness(facet="menus", state=FacetState.NOT_READY, reason="nope")

    @pytest.mark.parametrize("facet", FACETS)
    def test_each_facet_is_independently_stateful(self, facet: str) -> None:
        """One finished facet, five missing: that facet is ready, nothing else is."""
        only = PackAssets(**{facet: asset(facet)})
        status = pack_status(pack("de", only))
        assert status.facet(facet).state is FacetState.READY
        ready = [item.facet for item in status.facets if item.ready]
        assert ready == [facet]
        assert status.state is PackState.PARTIAL
        assert status.translated is False

    def test_a_status_reports_all_six_facets_in_order(self) -> None:
        status = pack_status(pack("es", complete_assets("es")))
        assert tuple(item.facet for item in status.facets) == FACETS
        with pytest.raises(ValueError):
            PackStatus(
                locale="es",
                state=PackState.READY,
                facets=status.facets[:3],
                visible_unsupported_message="",
            )


# --------------------------------------------------------------------- visibly unsupported


class TestVisiblyUnsupported:
    @pytest.mark.parametrize("locale", LOCALES)
    def test_a_candidate_with_no_assets_is_not_checked(self, locale: str) -> None:
        status = pack_status(empty_candidate_pack(locale))
        assert status.state is PackState.NOT_CHECKED
        assert status.translated is False
        assert status.missing_facets == FACETS
        assert status.visible_unsupported_message.strip()
        assert locale in status.visible_unsupported_message

    def test_a_ui_asset_alone_does_not_make_the_pack_ready(self) -> None:
        status = pack_status(pack("fr", PackAssets(ui=asset("ui", "fr"))))
        assert status.state is PackState.PARTIAL
        assert status.state is not PackState.READY
        assert status.translated is False
        assert set(status.missing_facets) == set(FACETS) - {"ui"}
        assert "help" in status.visible_unsupported_message

    def test_every_facet_is_needed_for_ready(self) -> None:
        for missing in FACETS:
            fields = {facet: asset(facet, "fr") for facet in FACETS if facet != missing}
            status = pack_status(pack("fr", PackAssets(**fields)))
            assert status.state is PackState.PARTIAL, f"{missing} alone must not be enough"
            assert missing in status.missing_facets

    def test_a_non_ready_status_cannot_be_built_without_a_visible_message(self) -> None:
        facets = pack_status(pack("fr", PackAssets(ui=asset("ui", "fr")))).facets
        with pytest.raises(ValueError):
            PackStatus(
                locale="fr",
                state=PackState.PARTIAL,
                facets=facets,
                visible_unsupported_message="   ",
            )

    def test_a_ready_status_cannot_carry_an_unsupported_message(self) -> None:
        facets = pack_status(pack("fr", complete_assets("fr"))).facets
        with pytest.raises(ValueError):
            PackStatus(
                locale="fr",
                state=PackState.READY,
                facets=facets,
                visible_unsupported_message="still missing something",
            )

    def test_payload_marks_the_pack_untranslated(self) -> None:
        for pack_in in (
            empty_candidate_pack("zh-CN"),
            pack("fr", PackAssets(ui=asset("ui", "fr"))),
        ):
            payload = pack_status(pack_in).as_ui_payload()
            assert payload["translated"] is False
            assert payload["visible_unsupported_message"]
            assert payload["untranslated_facets"]
            assert set(payload["facets"]) == set(FACETS)

    def test_a_locale_with_no_pack_at_all_is_still_reported(self) -> None:
        status = pack_registry().status("nl")
        assert status.state is PackState.NOT_CHECKED
        assert "no Herizon language pack" in status.visible_unsupported_message
        assert status.translated is False


# ---------------------------------------------------------------- no silent English


class TestNoSilentFallback:
    def test_english_may_not_be_handed_back_as_a_translation(self) -> None:
        status = pack_status(pack("fr", PackAssets(ui=asset("ui", "fr"))))
        with pytest.raises(SilentFallbackRefused):
            resolve_copy(status, english_copy="Save the file")

    def test_an_allowed_fallback_is_labelled_untranslated(self) -> None:
        status = pack_status(empty_candidate_pack("es"))
        resolution = resolve_copy(
            status, english_copy="Save the file", allow_english_fallback=True
        )
        assert "Save the file" in resolution.text
        assert "not translated" in resolution.text
        assert resolution.presents_as_translated is False
        assert resolution.labelled_untranslated is True

    def test_a_ready_pack_returns_the_translated_copy(self) -> None:
        status = pack_status(pack("fr", complete_assets("fr")))
        resolution = resolve_copy(
            status, translated_copy="Enregistrer le fichier", english_copy="Save the file"
        )
        assert resolution.text == "Enregistrer le fichier"
        assert resolution.presents_as_translated is True

    def test_a_ready_pack_must_actually_supply_the_copy(self) -> None:
        status = pack_status(pack("fr", complete_assets("fr")))
        with pytest.raises(ValueError):
            resolve_copy(status, translated_copy="  ", english_copy="Save the file")

    def test_the_source_locale_is_never_a_translation_claim(self) -> None:
        status = pack_status(english_source_pack())
        resolution = resolve_copy(status, english_copy="Save the file")
        assert resolution.text == "Save the file"
        assert resolution.presents_as_translated is False
        with pytest.raises(ValueError):
            CopyResolution(
                locale=SOURCE_LOCALE,
                text="Save the file",
                presents_as_translated=True,
                labelled_untranslated=False,
            )

    def test_a_resolution_cannot_be_labelled_and_translated_at_once(self) -> None:
        with pytest.raises(ValueError):
            CopyResolution(
                locale="fr",
                text="Enregistrer",
                presents_as_translated=True,
                labelled_untranslated=True,
            )


# ------------------------------------------------- an asset that is not a translation


class TestAssetHonesty:
    def test_an_asset_that_is_the_english_source_verbatim_is_not_ready(self) -> None:
        renamed = Asset(
            facet="ui",
            reference="packs/en/ui.json",
            locale="fr",
            derived_from="packs/en/ui.json",
        )
        assert renamed.is_source_copy is True
        assert "verbatim" in renamed.deficiency()
        fields = {
            facet: Asset(
                facet=facet,
                reference=f"packs/en/{facet}.json",
                locale="fr",
                derived_from=f"packs/en/{facet}.json",
            )
            for facet in FACETS
        }
        status = pack_status(pack("fr", PackAssets(**fields)))
        assert status.state is PackState.NOT_CHECKED
        assert status.translated is False
        assert all("verbatim" in item.reason for item in status.facets)

    def test_a_slot_only_holds_its_own_facet(self) -> None:
        with pytest.raises(ValueError):
            PackAssets(ui=asset("help", "fr"))

    def test_an_asset_must_name_its_own_locale(self) -> None:
        suspect = Asset(facet="ui", reference="packs/ui.json", locale="fr")
        assert "does not name its locale" in suspect.deficiency()

    @pytest.mark.parametrize("reference", ["packs/fr/en_asr_large.bin", "english-asr-fr.pt"])
    def test_an_english_speech_asset_cannot_serve_another_language(self, reference: str) -> None:
        for facet in ("asr", "tts"):
            deficiency = Asset(facet=facet, reference=reference, locale="fr").deficiency()
            assert "English model" in deficiency, deficiency

    @pytest.mark.parametrize("reference", ["tbd", "-", "n/a", "TODO", "same", ""])
    def test_a_placeholder_asset_reference_is_refused(self, reference: str) -> None:
        if not reference:
            with pytest.raises(ValueError):
                Asset(facet="ui", reference=reference, locale="fr")
            return
        assert "placeholder" in Asset(facet="ui", reference=reference, locale="fr").deficiency()

    def test_an_asset_for_the_wrong_facet_is_refused(self) -> None:
        with pytest.raises(ValueError):
            PackAssets(ui=Asset(facet="help", reference="packs/fr/help.json", locale="fr"))

    def test_a_facet_name_outside_the_six_is_refused(self) -> None:
        with pytest.raises(ValueError):
            Asset(facet="menus", reference="packs/fr/menus.json", locale="fr")
        with pytest.raises(ValueError):
            PackAssets().asset_for("menus")

    def test_the_declared_facet_set_is_closed(self) -> None:
        assert {field.name for field in dataclasses.fields(PackAssets)} == set(FACETS)


# ------------------------------------------------------------------ the open decision


class TestOwnerDecisionStaysOpen:
    def test_the_first_additional_language_is_not_chosen_here(self) -> None:
        assert FIRST_ADDITIONAL_LANGUAGE.pending is True
        with pytest.raises(OwnerDecisionRequired) as excinfo:
            select_first_additional_language()
        text = str(excinfo.value)
        assert "HZ-054" in text
        for locale in CANDIDATE_LOCALES:
            assert locale in text

    def test_the_candidates_are_the_five_the_brief_lists(self) -> None:
        assert [item.locale for item in LANGUAGE_CANDIDATES] == list(LOCALES)
        assert CANDIDATE_LOCALES == LOCALES

    def test_a_candidate_list_is_not_a_priority(self) -> None:
        """Every candidate is recorded the same way, so the order carries no ranking."""
        assert all(item.owner_decision_pending for item in LANGUAGE_CANDIDATES)
        statements = {promotion_gate(candidate.pack()).statement().split("—", 1)[1].strip() for candidate in LANGUAGE_CANDIDATES}
        assert len(statements) == 1, "the blockers must not differ between candidates"
        gate = promotion_gate(empty_candidate_pack("es"))
        assert any("owner" in block for block in gate.blocking)

    @pytest.mark.parametrize("locale", LOCALES)
    def test_every_candidate_pack_carries_the_pending_flag(self, locale: str) -> None:
        pack_in = empty_candidate_pack(locale)
        assert pack_in.owner_decision_pending is True
        assert pack_status(pack_in).owner_decision_pending is True
        assert pack_status(pack_in).as_ui_payload()["owner_decision_pending"] is True

    def test_a_candidate_cannot_mark_itself_decided(self) -> None:
        with pytest.raises(ValueError):
            Candidate(locale="es", english_name="Spanish", native_name="espanol", owner_decision_pending=False)

    def test_a_pending_decision_carries_no_outcome(self) -> None:
        with pytest.raises(ValueError):
            OwnerDecision(question="q", options=("es", "fr"), pending=True, decided_locale="es")
        with pytest.raises(ValueError):
            OwnerDecision(
                question="q", options=("es", "fr"), pending=True, decided_by="owner"
            )

    def test_the_owner_may_record_a_decision_and_only_then_is_it_settled(self) -> None:
        settled = FIRST_ADDITIONAL_LANGUAGE.record("fr", decided_by="owner", decided_at=TS)
        assert settled.pending is False
        assert select_first_additional_language(settled) == "fr"
        with pytest.raises(OwnerDecisionRequired):
            select_first_additional_language()  # the module record is still open

    def test_a_settled_decision_must_choose_an_option(self) -> None:
        with pytest.raises(ValueError):
            FIRST_ADDITIONAL_LANGUAGE.record("it", decided_by="owner", decided_at=TS)
        with pytest.raises(ValueError):
            FIRST_ADDITIONAL_LANGUAGE.record("fr", decided_by="  ", decided_at=TS)
        with pytest.raises(ValueError):
            FIRST_ADDITIONAL_LANGUAGE.record("fr", decided_by="owner", decided_at="")

    def test_another_authority_may_not_settle_it(self) -> None:
        with pytest.raises(ValueError):
            OwnerDecision(
                question="q", options=("es", "fr"), pending=False, decided_locale="es",
                decided_by="lane agent", decided_at=TS, authority="PLATFORM",
            )

    def test_promotion_is_refused_for_every_candidate(self) -> None:
        for locale in LOCALES:
            gate = promotion_gate(empty_candidate_pack(locale))
            assert gate.eligible is False
            assert any("facets not ready" in block for block in gate.blocking)

    def test_a_complete_pack_is_still_not_promoted_while_the_decision_is_open(self) -> None:
        pack_in = pack("fr", complete_assets("fr"))
        gate = promotion_gate(pack_in)
        assert gate.eligible is False
        assert any("owner decision" in block for block in gate.blocking)
        with pytest.raises(OwnerDecisionRequired):
            promote_pack(pack_in)

    def test_after_the_owner_chooses_the_compatible_pack_promotes(self) -> None:
        settled = FIRST_ADDITIONAL_LANGUAGE.record("fr", decided_by="owner", decided_at=TS)
        pack_in = pack("fr", complete_assets("fr"))
        assert promote_pack(pack_in, settled) == "fr"
        other = pack("de", complete_assets("de"))
        with pytest.raises(OwnerDecisionRequired):
            promote_pack(other, settled)

    def test_a_pack_without_native_review_does_not_promote(self) -> None:
        settled = FIRST_ADDITIONAL_LANGUAGE.record("fr", decided_by="owner", decided_at=TS)
        unreviewed = pack(
            "fr",
            PackAssets(**{facet: asset(facet, "fr", reviewed=False) for facet in FACETS}),
        )
        gate = promotion_gate(unreviewed, decision=settled)
        assert gate.eligible is False
        assert any("native-speaker review" in block for block in gate.blocking)
        with pytest.raises(ValueError):
            promote_pack(unreviewed, settled)


# ---------------------------------------------------------------------- registry + tags


class TestRegistry:
    def test_the_default_registry_is_the_honest_one(self) -> None:
        registry = pack_registry()
        assert registry.locales() == tuple(sorted([SOURCE_LOCALE, *CANDIDATE_LOCALES]))
        report = registry.report()
        assert [status for status in report if status.locale == SOURCE_LOCALE][0].state is PackState.READY
        assert {status.state for status in report if status.locale != SOURCE_LOCALE} == {
            PackState.NOT_CHECKED
        }

    def test_a_duplicate_pack_is_refused(self) -> None:
        registry = PackRegistry()
        registry.register(english_source_pack())
        with pytest.raises(ValueError):
            registry.register(english_source_pack())

    def test_the_registry_reports_a_pack_it_was_given(self) -> None:
        registry = pack_registry_with([pack("fr", complete_assets("fr"))])
        status = registry.status("fr")
        assert status.state is PackState.READY
        assert status.translated is True
        assert status.visible_unsupported_message == ""

    def test_register_rejects_a_non_pack(self) -> None:
        with pytest.raises(ValueError):
            PackRegistry().register("fr")  # type: ignore[arg-type]


class TestLocaleTags:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("pt_BR", "pt-BR"), ("pt-br", "pt-BR"), ("ES", "es"), ("zh_CN", "zh-CN")],
    )
    def test_tags_are_normalized(self, raw: str, expected: str) -> None:
        assert normalize_locale(raw) == expected

    @pytest.mark.parametrize("raw", ["", "  ", "english", "e", "fr--", "fr-Brazilian-something-extra-long-tag", "12"])
    def test_bad_tags_are_refused(self, raw: str) -> None:
        with pytest.raises(ValueError):
            normalize_locale(raw)

    def test_a_pack_for_the_source_must_be_the_source(self) -> None:
        with pytest.raises(ValueError):
            LanguagePack(locale="fr", english_name="x", native_name="y", is_source=True)

    def test_declared_at_must_be_a_timestamp(self) -> None:
        with pytest.raises(ValueError):
            pack("fr", declared_at="last tuesday")
        assert pack("fr", declared_at=TS).declared_at == TS


def test_the_pack_api_stays_offline(no_network: bool, tmp_path) -> None:
    assert no_network is True
    status = pack_status(candidate_packs()[0])
    assert status.state is PackState.NOT_CHECKED
    assert list(tmp_path.iterdir()) == []
