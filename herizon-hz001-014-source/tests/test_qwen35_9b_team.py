"""Contracts for the bounded 32K Qwen 3.5 9B coding team."""
from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
Q5 = "hf.co/unsloth/Qwen3.5-9B-GGUF:Q5_K_M"
Q4 = "qwen3.5:9b"


def test_two_9b_coder_team_is_sequential_and_uses_32k_per_stage():
    from farm.recipes import get

    recipe = get("crew-qwen35-2x9b")

    assert recipe.name == "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4"
    assert recipe.slots == {"builder": "qwen35-9b-q5", "reviewer": "qwen35-9b"}
    assert recipe.residency == "sequential"
    assert recipe.ctx_override == {"__all__": 32768}


def test_catalog_replaces_failed_2x7b_team_with_explicit_2x9b_team():
    from li.operator_catalog import choice_by_key, operator_choices, required_resident_tags

    choices = operator_choices(RESULTS)
    team = choice_by_key(RESULTS, 7)

    assert [choice.number for choice in choices] == list(range(1, 13))
    assert team.route == "farm/experimental:qwen35_2x9b"
    assert team.display_name == "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4 (sequential, 32K each)"
    assert team.tags == (Q5, Q4)
    assert team.num_ctx == 32768
    assert team.residency == "sequential"
    assert required_resident_tags(team) == (Q5,)
    assert "not tournament-ranked" in (team.reason or "").lower()
    assert all(choice.route != "farm/experimental:parallel_2x7b" for choice in choices)


def test_gateway_resolves_all_new_crew_routes_without_mutating_sealed_config():
    from server import gateway

    expected = {
        "farm/experimental:qwen35_2x9b": "crew-qwen35-2x9b",
        "farm/experimental:qwen35_9b_q5": "crew-qwen35-9b-q5",
        "farm/experimental:qwen35_9b_q4": "crew-qwen35-9b-q4",
        "farm/experimental:coder14_4b": "crew-coder-14b",
        "farm/experimental:qwen3_14b_q5": "crew-qwen3-14b",
        "farm/experimental:qwen35_dual9b": "crew-qwen35-dual9b",
    }

    for route, recipe_id in expected.items():
        arm, options = gateway._resolve(route)
        assert arm == recipe_id
        assert options["routed_by"].startswith("manual_experimental_")
        assert "current_config_path" not in options


def test_work_crew_no_longer_requests_unverified_32k_manager_context():
    from farm.recipes import get
    from li.operator_catalog import choice_by_key

    recipe = get("crew-business")
    choice = choice_by_key(RESULTS, 8)

    assert recipe.ctx_override["coder-7b"] == 16384
    assert choice.num_ctx == 16384


def test_dual_9b_working_pair_is_concurrent_as_choice_12():
    from farm.recipes import get
    from li.operator_catalog import choice_by_key

    recipe = get("crew-qwen35-dual9b")
    choice = choice_by_key(RESULTS, 12)

    assert recipe.name == "Dual 9B - Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4"
    assert recipe.residency == "concurrent"
    assert recipe.slots == {"builder": "qwen35-9b-q5", "reviewer": "qwen35-9b"}
    assert recipe.ctx_override == {"__all__": 8192}
    assert choice.number == 12
    assert choice.route == "farm/experimental:qwen35_dual9b"
    assert choice.residency == "concurrent"
