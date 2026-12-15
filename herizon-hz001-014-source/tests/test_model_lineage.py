"""Distinct-family lineage scaffolding — JARVIS U08/U09/U10/U24 and A10.

A10 negative control: two Qwen2.5-Coder aliases MUST be rejected.
Live recipes and saved defaults are not mutated by this module.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_model_lineage_module_importable():
    mod = importlib.import_module("li.model_lineage")
    assert hasattr(mod, "reject_same_family")
    assert hasattr(mod, "SameFamilyError")
    assert hasattr(mod, "FAMILIES")
    assert hasattr(mod, "ARTIFACTS")


def test_family_identity_records_cover_jarvis_candidates():
    from li.model_lineage import ARTIFACTS, FAMILIES

    required_lineages = {
        "alibaba-qwen",
        "mistralai",
        "meta-llama",
        "google-gemma",
        "microsoft-phi",
    }
    assert required_lineages <= set(FAMILIES)

    required_keys = {
        "qwen25-coder-7b",
        "mistral-7b-instruct-v03",
        "qwen3-4b",
        "llama32-3b-instruct",
        "gemma3-4b-it",
        "phi35-mini-instruct",
    }
    assert required_keys <= set(ARTIFACTS)

    # Qualified existing 7B member is marked.
    assert ARTIFACTS["qwen25-coder-7b"].qualified_member is True
    assert ARTIFACTS["qwen25-coder-7b"].lineage_id == "alibaba-qwen"
    assert ARTIFACTS["mistral-7b-instruct-v03"].lineage_id == "mistralai"

    # Licenses stay unknown until cards are fetched.
    for art in ARTIFACTS.values():
        assert art.license == "unknown_until_card_fetched"


def test_a10_negative_control_rejects_two_qwen25_coder_aliases():
    """A10: two aliases of one base family are not independent."""
    from li.model_lineage import (
        PROPOSED_TEAMS,
        SameFamilyError,
        reject_same_family,
    )

    pair = PROPOSED_TEAMS["a10_negative_control_qwen25_coder_aliases"]
    assert len(pair) == 2

    with pytest.raises(SameFamilyError) as excinfo:
        reject_same_family(pair)

    err = excinfo.value
    assert err.lineage_id == "alibaba-qwen"
    assert err.collision is not None
    assert "qwen" in str(err).lower() or "same-family" in str(err).lower()


def test_a10_negative_control_rejects_alias_tags_directly():
    """Same gate must fire on the exact outgoing choice-9 Ollama tags."""
    from li.model_lineage import SameFamilyError, reject_same_family

    dark = (
        "hf.co/DarkJanissary/Qwen2.5-Coder-7B-Q4_K_M-GGUF:qwen2.5-coder-7b-q4_k_m"
    )
    promex = (
        "hf.co/moinonin/qwen2.5-coder-7b-promex-gguf:merged_model.Q4_K_M"
    )
    with pytest.raises(SameFamilyError) as excinfo:
        reject_same_family((dark, promex))
    assert excinfo.value.lineage_id == "alibaba-qwen"


def test_a10_also_rejects_library_coder7b_with_promex_alias():
    from li.model_lineage import SameFamilyError, reject_same_family

    with pytest.raises(SameFamilyError):
        reject_same_family((
            "qwen2.5-coder:7b-instruct-q4_K_M",
            "hf.co/moinonin/qwen2.5-coder-7b-promex-gguf:merged_model.Q4_K_M",
        ))


def test_u08_proposed_pair_is_distinct_lineage():
    from li.model_lineage import (
        PROPOSED_TEAMS,
        assert_distinct_family_team,
        reject_same_family,
    )

    pair = PROPOSED_TEAMS["u08_two_7b"]
    reject_same_family(pair)  # must not raise
    lineages = assert_distinct_family_team(pair)
    assert lineages == ("alibaba-qwen", "mistralai")


def test_u09_three_and_four_small_teams_are_distinct():
    from li.model_lineage import PROPOSED_TEAMS, assert_distinct_family_team

    three = assert_distinct_family_team(PROPOSED_TEAMS["u09_three_small"])
    assert three == ("alibaba-qwen", "meta-llama", "google-gemma")

    four = assert_distinct_family_team(PROPOSED_TEAMS["u09_four_small"])
    assert four == (
        "alibaba-qwen",
        "meta-llama",
        "google-gemma",
        "microsoft-phi",
    )


def test_two_qwen_series_still_same_house():
    """Qwen3-4B + Qwen2.5-Coder share Alibaba-Qwen — not independent seats."""
    from li.model_lineage import SameFamilyError, reject_same_family

    with pytest.raises(SameFamilyError) as excinfo:
        reject_same_family(("qwen3-4b", "qwen25-coder-7b"))
    assert excinfo.value.lineage_id == "alibaba-qwen"


def test_unknown_member_fails_closed():
    from li.model_lineage import reject_same_family

    with pytest.raises(KeyError, match="independence unproven"):
        reject_same_family(("qwen25-coder-7b", "totally-unknown-model-xyz"))


def test_reject_same_family_requires_two_members():
    from li.model_lineage import reject_same_family

    with pytest.raises(ValueError, match="at least two"):
        reject_same_family(("qwen25-coder-7b",))


def test_roster_records_mark_scaffold_only_and_licenses_unknown():
    from li.model_lineage import roster_records

    installed = {
        "qwen2.5-coder:7b-instruct-q4_K_M",
        "qwen3:4b",
        "llama3.2:3b-instruct-q4_K_M",
        "gemma3:4b",
        # A10 pair present on this box:
        "hf.co/DarkJanissary/Qwen2.5-Coder-7B-Q4_K_M-GGUF:qwen2.5-coder-7b-q4_k_m",
        "hf.co/moinonin/qwen2.5-coder-7b-promex-gguf:merged_model.Q4_K_M",
    }
    doc = roster_records(installed_tags=installed)
    assert doc["scaffold_only"] is True
    assert doc["live_recipe_mutation"] is False
    assert doc["license_policy"] == "unknown_until_card_fetched"

    by_key = {c["key"]: c for c in doc["candidates"]}
    assert by_key["qwen25-coder-7b"]["install_status"] == "installed"
    assert by_key["mistral-7b-instruct-v03"]["install_status"] == "missing"
    assert by_key["phi35-mini-instruct"]["install_status"] == "missing"
    assert by_key["llama32-3b-instruct"]["install_status"] == "installed"
    assert by_key["gemma3-4b-it"]["install_status"] == "installed"
    assert by_key["qwen3-4b"]["install_status"] == "installed"

    teams = {t["team_id"]: t for t in doc["proposed_teams"]}
    assert teams["u08_two_7b"]["independence"] == "distinct"
    assert teams["u08_two_7b"]["live_recipe_bound"] is False
    assert teams["a10_negative_control_qwen25_coder_aliases"]["independence"] == (
        "rejected_same_family"
    )
    assert all(
        lic == "unknown_until_card_fetched"
        for t in doc["proposed_teams"]
        for lic in t["licenses"]
    )


def test_scaffold_does_not_touch_live_recipe_modules():
    """Importing lineage must not rebind farm recipe registries."""
    import farm.recipes.registry as reg
    before = dict(getattr(reg, "RECIPES", {}))
    importlib.import_module("li.model_lineage")
    # Re-import path used by tests should leave registry identity stable.
    importlib.reload(importlib.import_module("li.model_lineage"))
    after = dict(getattr(reg, "RECIPES", {}))
    assert before.keys() == after.keys()


def test_results_roster_json_round_trip(tmp_path: Path):
    from li.model_lineage import roster_records

    path = tmp_path / "jarvis_distinct_family_roster.json"
    doc = roster_records(installed_tags=["qwen2.5-coder:7b-instruct-q4_K_M"])
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["schema"] == "jarvis/distinct-family-roster/v1"
    assert loaded["scaffold_only"] is True
