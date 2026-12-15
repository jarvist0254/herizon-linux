from dataclasses import dataclass, field
import json
from pathlib import Path

import pytest

from li.model_sets import ModelSet
from li.set_controller import SetController


@dataclass
class FakePower:
    events: list[str] = field(default_factory=list)

    def down(self, models=()):
        self.events.append("down:" + ",".join(models))
        return {"still_loaded": []}

    def up(self, model, *, num_ctx):
        self.events.append(f"up:{model}:{num_ctx}")
        return {"ok": True, "loaded": [model]}


def test_load_unloads_managed_set_before_loading_exact_tags():
    power = FakePower()
    controller = SetController(
        {"agents-gemma": ModelSet("agents-gemma", ("agents-a1:4b", "gemma:4b"), 8192,
                                   "manual_measured")},
        power=power, runner_pids=lambda: [], active_tags=("previous:4b",),
    )

    receipt = controller.load("agents-gemma")

    assert receipt.set_id == "agents-gemma"
    assert power.events == ["down:previous:4b", "up:agents-a1:4b:8192", "up:gemma:4b:8192"]


def test_load_refuses_while_tournament_is_live():
    controller = SetController(
        {"qwen": ModelSet("qwen", ("qwen:4b",), 8192, "manual_measured")},
        power=FakePower(), runner_pids=lambda: ["3662"],
    )

    with pytest.raises(RuntimeError, match="tournament"):
        controller.load("qwen")


def test_unload_releases_only_controller_managed_tags():
    power = FakePower()
    controller = SetController({}, power=power, runner_pids=lambda: [],
                               active_tags=("agents-a1:4b", "gemma:4b"))

    receipt = controller.unload()

    assert receipt.unloaded == ("agents-a1:4b", "gemma:4b")
    assert power.events == ["down:agents-a1:4b,gemma:4b"]


def test_catalog_admits_only_a_final_selection_with_matching_manifests(tmp_path: Path):
    from li.model_sets import load_catalog

    (tmp_path / "absolute_recipe_profiles.json").write_text(json.dumps({
        "selection_manifest_hash": "sha256:roster",
        "profiles": [{"id": "winner", "status": "ready", "context": 16384,
                      "slots": {"worker": "source-winner"}},
                     {"id": "measured", "status": "ready", "context": 8192,
                      "slots": {"worker": "source-other"}}],
    }))
    (tmp_path / "absolute_model_tournament_config.json").write_text(json.dumps({
        "selection_manifest_hash": "sha256:roster",
        "candidates": {"current_1": {"tag": "winner:4b"},
                       "current_2": {"tag": "other:4b"}},
        "profiles": [{"id": "winner", "slots": {"worker": "current_1"}},
                     {"id": "measured", "slots": {"worker": "current_2"}}],
    }))
    (tmp_path / "absolute_recipe_selection.json").write_text(json.dumps({
        "selection_manifest_hash": "sha256:roster", "overall": {"profile_id": "winner"},
    }))

    catalog = load_catalog(tmp_path)

    assert catalog["winner"].tags == ("winner:4b",)
    assert catalog["winner"].status == "admitted"
    assert catalog["measured"].status == "experimental"


def test_catalog_adds_qwen38_q2_only_after_an_eligible_16k_receipt(tmp_path: Path):
    from li.model_sets import load_catalog

    for name in ("absolute_recipe_profiles.json", "absolute_model_tournament_config.json"):
        (tmp_path / name).write_text(json.dumps({"profiles": [], "candidates": {}}))
    (tmp_path / "qwen38_q2_postfinal_qualification.json").write_text(json.dumps({
        "tag": "qwen38:q2", "verdict": "eligible_at_tested_contexts",
        "contexts": [{"num_ctx_requested": 16384, "num_ctx_effective": 16384,
                      "status": "OK", "working_vram_mib": 13214}],
    }))

    catalog = load_catalog(tmp_path)

    assert catalog["qwen38-q2-16k"].tags == ("qwen38:q2",)
    assert catalog["qwen38-q2-16k"].status == "manual_measured"


def test_catalog_promotes_only_the_complete_qwen_head_to_head_winner(tmp_path: Path):
    """A 60-row finalizer receipt, not an in-progress score, chooses the default set."""
    from li.model_sets import load_catalog

    (tmp_path / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json").write_text(json.dumps({
        "candidates": {
            "current_0": {"tag": "qwen36:q3", "resident_admitted": True},
            "current_1": {"tag": "qwen38:q2", "resident_admitted": True},
        },
        "profiles": [
            {"id": "qwen36-q3-16k", "status": "ready", "context": 16384,
             "budget_mib": 13700, "slots": {"worker": "current_0"}},
            {"id": "qwen38-q2-16k", "status": "ready", "context": 16384,
             "budget_mib": 13700, "slots": {"worker": "current_1"}},
        ],
    }))
    (tmp_path / "qwen27b_16k_head_to_head_selection.json").write_text(json.dumps({
        "arms": {
            "current::qwen36-q3-16k": {"rows": 30},
            "current::qwen38-q2-16k": {"rows": 30},
        },
        "winner": {"arm": "current::qwen36-q3-16k", "rows": 30},
    }))

    catalog = load_catalog(tmp_path)

    assert catalog["qwen36-q3-16k"] == ModelSet(
        "qwen36-q3-16k", ("qwen36:q3",), 16384, "admitted")
    assert catalog["qwen38-q2-16k"].status == "manual_measured"


def test_catalog_hides_a_generic_profile_that_duplicates_sealed_qwen_winner(tmp_path: Path):
    from li.model_sets import load_catalog

    (tmp_path / "absolute_recipe_profiles.json").write_text(json.dumps({
        "profiles": [{"id": "single::qwen36", "status": "ready", "context": 16384,
                      "slots": {"worker": "generic"}}],
    }))
    (tmp_path / "absolute_model_tournament_config.json").write_text(json.dumps({
        "candidates": {"generic": {"tag": "qwen36:q3"}},
        "profiles": [{"id": "single::qwen36", "slots": {"worker": "generic"}}],
    }))
    (tmp_path / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json").write_text(json.dumps({
        "candidates": {"winner": {"tag": "qwen36:q3", "resident_admitted": True},
                       "other": {"tag": "qwen38:q2", "resident_admitted": True}},
        "profiles": [
            {"id": "qwen36-q3-16k", "status": "ready", "context": 16384,
             "budget_mib": 13700, "slots": {"worker": "winner"}},
            {"id": "qwen38-q2-16k", "status": "ready", "context": 16384,
             "budget_mib": 13700, "slots": {"worker": "other"}},
        ],
    }))
    (tmp_path / "qwen27b_16k_head_to_head_selection.json").write_text(json.dumps({
        "arms": {"current::qwen36-q3-16k": {"rows": 30},
                 "current::qwen38-q2-16k": {"rows": 30}},
        "winner": {"arm": "current::qwen36-q3-16k", "rows": 30},
    }))

    catalog = load_catalog(tmp_path)

    assert catalog["qwen36-q3-16k"].status == "admitted"
    assert "single::qwen36" not in catalog
