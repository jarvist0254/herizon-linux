"""Contracts for the single user-facing Local Intelligence catalog."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
QWEN = (
    "hf.co/mradermacher/Qwen3.6-27B-A3B-CoderX-GGUF:"
    "Qwen3.6-27B-A3B-CoderX.Q3_K_S"
)
POLARIS = "hf.co/mradermacher/Polaris-V1-GGUF:Q4_K_M"


def test_all_fourteen_displayed_choices_are_sequential_selectable_and_qwen38_is_default():
    """Skipping a number or leaving a displayed route unavailable breaks model switching."""
    from li.operator_catalog import operator_choices

    choices = operator_choices(RESULTS)

    assert [choice.number for choice in choices] == list(range(1, 13))
    assert all(choice.available for choice in choices)
    assert [choice.number for choice in choices if choice.recommended] == [6]
    assert choices[5].route == "farm/current:qwen38-q2-16k"


def test_operator_catalog_has_the_exact_primary_order_and_friendly_labels():
    """A reordered selector would send the operator to the wrong route."""
    from li.operator_catalog import operator_choices

    choices = operator_choices(RESULTS)

    assert [(item.number, item.group, item.route, item.display_name) for item in choices[:5]] == [
        (1, "primary", "farm/auto", "Auto - fastest qualified option"),
        (2, "primary", "farm/current:qwen36-q3-16k",
         "Best overall quality - Qwen 3.6 27B, 16K"),
        (3, "primary", "farm/arm:arm25",
         "Fast test-and-fix - Qwen 3.5 4B runs tests after edits"),
        (4, "primary", "farm/arm:arm12",
         "Code and testing team - Polaris 4B + Qwen 3.5 4B + Coder 3B"),
        (5, "primary", "farm/arm:arm06",
         "Repository builder and reviewer - Polaris 4B + Qwen 3.5 4B"),
    ]
    assert [item.number for item in choices[5:]] == [6, 7, 8, 9, 10, 11, 12]
    assert all(item.group == "experimental" and item.manual_only
               for item in choices[5:])


def test_auto_is_virtual_and_primary_recipes_derive_runtime_components():
    """A fixed Auto tag or historical arm labels would misrepresent runtime."""
    from li.operator_catalog import choice_by_key, operator_choices

    choices = operator_choices(RESULTS)
    auto = choices[0]
    arm25 = choice_by_key(RESULTS, "farm/arm:arm25")
    arm12 = choice_by_key(RESULTS, "farm/arm:arm12")
    arm06 = choice_by_key(RESULTS, "farm/arm:arm06")

    assert auto.tags == ()
    assert auto.roles == ()
    assert auto.recommended is False
    assert auto.manual_only is False
    assert arm25.tags == ("qwen3.5:4b",)
    assert arm25.roles == ("builder",)
    assert arm12.tags == (POLARIS, "qwen3.5:4b", "qwen2.5-coder:3b-instruct-q4_K_M")
    assert arm12.roles == ("router", "specialist_code", "specialist_repo")
    assert arm06.tags == (POLARIS, "qwen3.5:4b")
    assert arm06.roles == ("builder", "reviewer")
    assert all("WEAK" in (item.reason or "") for item in (arm25, arm12, arm06))


def test_manual_entries_are_isolated_from_auto_and_keep_honest_warnings():
    """A manual experiment entering Auto would silently promote weak evidence."""
    from li.operator_catalog import auto_candidates, operator_choices

    choices = operator_choices(RESULTS)
    manual = choices[5:]

    assert [item.route for item in auto_candidates(RESULTS, "coding")] == [
        "farm/current:qwen36-q3-16k", "farm/arm:arm25", "farm/arm:arm12", "farm/arm:arm06",
    ]
    assert [item.number for item in manual if item.recommended] == [6]
    assert all(item.manual_only is True for item in manual)
    assert all("manual" in (item.reason or "").lower() for item in manual)
    pair = next(item for item in manual if item.route == "farm/experimental:qwen35_2x9b")
    assert pair.num_ctx == 32768
    assert pair.residency == "sequential"
    assert len(pair.tags) == 2
    assert "not tournament-ranked" in (pair.reason or "").lower()
    business = next(item for item in manual if item.route == "farm/experimental:business_crew")
    assert business.number == 8
    assert len(business.tags) == 7
    assert business.roles[0] == "manager"
    assert business.roles == ("manager", "alpha", "alpha_review", "beta", "beta_review", "gamma", "gamma_review")
    assert "qwen3:4b" not in business.tags
    assert any("xLAM" in tag or "xlam" in tag.lower() for tag in business.tags)
    assert business.num_ctx == 16384
    assert business.residency == "sequential"
    assert next(item for item in manual if item.number == 7).route == "farm/experimental:qwen35_2x9b"
    assert next(item for item in manual if item.number == 9).route == "farm/experimental:qwen35_9b_q5"
    assert next(item for item in manual if item.number == 10).route == "farm/experimental:coder14_4b"
    assert next(item for item in manual if item.number == 11).route == "farm/experimental:qwen3_14b_q5"
    assert next(item for item in manual if item.number == 12).route == "farm/experimental:qwen35_dual9b"


def test_manual_current_routes_are_selectable_and_resolver_valid():
    """Every numbered catalog route must be selectable and dispatch-resolvable."""
    from li.operator_catalog import operator_choices

    choices = {choice.number: choice for choice in operator_choices(RESULTS)}

    for number in (6, 7, 8, 9, 10, 11, 12):
        choice = choices[number]
        assert choice.available is True
        assert choice.resolver_valid is True
    assert choices[6].status == "manual_measured_quality_alternative"
    assert choices[7].status == "manual_experimental"
    assert choices[8].status == "manual_experimental"
    assert choices[8].route == "farm/experimental:business_crew"
    assert choices[12].route == "farm/experimental:qwen35_dual9b"
    assert choices[12].residency == "concurrent" 


def test_available_manual_direct_choices_advertise_attachment_capability_only():
    """Desktop attachment affordances are data-driven, never route-inferred."""
    from li.operator_catalog import operator_choices, _manual_family_choices

    choices = {choice.number: choice for choice in operator_choices(RESULTS)}
    assert "attachments" not in choices[1].capabilities
    assert "attachments" not in choices[6].capabilities
    assert "attachments" not in choices[7].capabilities
    family = _manual_family_choices(RESULTS)
    assert all("attachments" in choice.capabilities for choice in family)
    assert all(choice.available is True for choice in family)


def test_lookup_accepts_number_case_insensitive_name_and_exact_route():
    """A selector accepting only one key form would break existing clients."""
    from li.operator_catalog import choice_by_key

    assert choice_by_key(RESULTS, 2).tags == (QWEN,)
    assert choice_by_key(RESULTS, "1").route == "farm/auto"
    assert choice_by_key(RESULTS, "6").route == "farm/current:qwen38-q2-16k"
    assert choice_by_key(RESULTS, "AUTO - FASTEST QUALIFIED OPTION").route == "farm/auto"
    assert choice_by_key(RESULTS, "farm/experimental:qwen35_2x9b").number == 7
    assert choice_by_key(RESULTS, "farm/experimental:business_crew").number == 8
    assert choice_by_key(RESULTS, "8").route == "farm/experimental:business_crew"
    assert choice_by_key(RESULTS, "9").route == "farm/experimental:qwen35_9b_q5"
    assert choice_by_key(RESULTS, "10").route == "farm/experimental:coder14_4b"
    assert choice_by_key(RESULTS, "11").route == "farm/experimental:qwen3_14b_q5"
    assert choice_by_key(RESULTS, "101") is None
    assert choice_by_key(RESULTS, 100) is None
    assert choice_by_key(RESULTS, "01") is None
    assert choice_by_key(RESULTS, "+1") is None
    assert choice_by_key(RESULTS, "1.0") is None
    assert choice_by_key(RESULTS, "not a route") is None


def test_catalog_refuses_a_stale_sealed_qwen_selection(monkeypatch, tmp_path):
    """A mismatched sealed winner must fail before it can become a primary route."""
    import li.operator_catalog as catalog

    selection = json.loads((RESULTS / "qwen27b_16k_head_to_head_selection.json").read_text())
    selection["winner"]["exact_successes"] = 21
    (tmp_path / "qwen27b_16k_head_to_head_selection.json").write_text(json.dumps(selection))
    shutil.copy2(RESULTS / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json", tmp_path)
    monkeypatch.setattr(catalog, "_recipe_primary", lambda _results: ())

    with pytest.raises(RuntimeError, match="sealed Qwen winner evidence"):
        catalog.operator_choices(tmp_path)


def test_manual_qwen_config_refuses_mismatched_selection_linkage(tmp_path):
    """A Qwen arm detached from its exact profile slots must not be accepted."""
    from li.operator_catalog import manual_qwen_config

    config = json.loads((RESULTS / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json").read_text())
    qwen38_arm = next(item for item in config["arms"] if item["id"] == "current::qwen38-q2-16k")
    qwen38_arm["models"] = ["current_0"]
    (tmp_path / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json").write_text(json.dumps(config))
    shutil.copy2(RESULTS / "qwen27b_16k_head_to_head_selection.json", tmp_path)

    with pytest.raises(RuntimeError, match="sealed Qwen profile evidence"):
        manual_qwen_config(tmp_path, "qwen38-q2-16k")


def test_parallel_config_refuses_rows_that_contradict_the_manual_selection(monkeypatch, tmp_path):
    """A 0/30 manual record cannot mask a successful row in its source evidence."""
    import li.operator_catalog as catalog

    shutil.copy2(RESULTS / "absolute_recipe_selection.json", tmp_path)
    shutil.copy2(RESULTS / "absolute_model_tournament_config.json", tmp_path)
    selection = json.loads((RESULTS / "absolute_recipe_selection.json").read_text())
    manifest = selection["selection_manifest_hash"]
    rows = ([{"selection_manifest_hash": manifest, "profile_id": "parallel_2x7b", "success": True}]
            + [{"selection_manifest_hash": manifest, "profile_id": "parallel_2x7b", "success": False}] * 29
            + [{"selection_manifest_hash": manifest, "profile_id": "other", "success": False}] * 510)
    monkeypatch.setattr(catalog, "_jsonl", lambda _path: rows)

    with pytest.raises(RuntimeError, match="parallel_2x7b selection/config evidence"):
        catalog.experimental_parallel_config(tmp_path)


def test_smart_routing_policy_is_complete_and_only_admits_compatible_primary_routes():
    """A manual or incapable policy candidate would violate Auto's safety boundary."""
    from li.operator_catalog import operator_choices

    policy = json.loads((RESULTS / "smart_routing_policy.json").read_text())
    required = {
        "ordinary_question", "file_lookup", "project_understanding", "read_only_audit",
        "coding", "debugging", "testing", "refactoring", "file_creation", "file_amendment",
    }
    choices = {choice.route: choice for choice in operator_choices(RESULTS)}
    primary = {route: choice for route, choice in choices.items()
               if choice.group == "primary" and not choice.manual_only and route != "farm/auto"}

    assert set(policy["task_types"]) == required
    assert policy["evidence_threshold"] == {
        "minimum_evidence_level": "weak",
        "exclude_groups": ["experimental"],
        "exclude_manual_only": True,
    }
    for rule in policy["task_types"].values():
        assert rule["candidates"]
        assert rule["required_capabilities"]
        assert set(rule["candidates"]) <= set(primary)
        assert all(set(rule["required_capabilities"]) <= set(primary[route].capabilities)
                   for route in rule["candidates"])
