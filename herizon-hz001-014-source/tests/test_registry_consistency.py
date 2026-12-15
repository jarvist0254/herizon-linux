"""The planner and the recipe must agree about what an arm runs.

`ARMS[...].models` is a hand-written declaration used to plan (admission gate,
per-arm context, VRAM estimate); the recipe is what executes.  They drifted on
**12 of 31 arms** and nothing caught it, because the drift corrupts SCHEDULING
and not RESULTS -- rows carry the recipe's real models, so the data stayed
correct while every VRAM decision behind it was made against the wrong set.

A defect that produces correct data leaves no trace in the data.  This test is
the trace.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from farm.bench.runner import ARMS, arm_models  # noqa: E402


def _recipe_ids():
    from farm.recipes.registry import RECIPES
    return RECIPES


def test_planner_resolves_models_from_the_recipe():
    """`arm_models()` must return what the RECIPE runs, not what ARMS declares.

    Checked on an arm where the two are known to differ, so the test fails if the
    lookup silently reverts to the declaration."""
    recipes = _recipe_ids()
    disagreements = []
    for arm_id in ARMS:
        if arm_id not in recipes and f"arm{arm_id.zfill(2)}" not in recipes:
            continue
        planned = set(arm_models(arm_id))
        declared = set(ARMS[arm_id].models)
        if planned != declared:
            disagreements.append(arm_id)
    # Some disagreement is EXPECTED -- the declaration is stale on 12 arms and
    # the point of arm_models() is to prefer the recipe. What must not happen is
    # arm_models() agreeing with the declaration everywhere, which would mean it
    # is reading the wrong source.
    assert disagreements, (
        "arm_models() matched the stale declaration on every arm -- it is "
        "reading ARMS, not the recipe registry")


@pytest.mark.parametrize("arm_id", ["8", "10", "11", "13", "base-7b"])
def test_known_drifted_arms_resolve_to_the_recipe(arm_id):
    from farm.recipes.registry import RECIPES
    key = arm_id if arm_id in RECIPES else f"arm{arm_id.zfill(2)}"
    if key not in RECIPES:
        pytest.skip(f"{arm_id} not in the recipe registry")
    assert set(arm_models(arm_id)) == set(RECIPES[key].models)


def test_every_planned_model_is_a_real_model_key():
    """A typo in either registry must fail here, not at admission time on the GPU."""
    from farm import config
    for arm_id in ARMS:
        for m in arm_models(arm_id):
            assert m in config.MODELS, f"arm {arm_id} plans unknown model {m!r}"


def test_base_arms_run_their_named_model():
    """The C0 controls are named after the model they measure.

    `base-7b` declared `qwen35-4b` after the re-seat (it uses the ANCHOR_7B
    constant) while running `coder-7b`. A control whose name and contents
    disagree is worse than no control."""
    from farm.recipes.registry import RECIPES
    from farm.recipes.baselines import BASELINE_SLATE
    for model_key, (arm_id, _name) in BASELINE_SLATE.items():
        assert arm_id in RECIPES, f"{arm_id} missing from the registry"
        assert set(RECIPES[arm_id].models) == {model_key}, (
            f"control {arm_id} is named for {model_key} but runs "
            f"{RECIPES[arm_id].models}")


# --------------------------------------------------------------------------
# cross-slate guard
# --------------------------------------------------------------------------
def test_cross_slate_guard_has_no_false_positives_on_a_single_slate_group():
    """A grouping drawn entirely from one fill must NOT be flagged.

    `coder-3b` is ANCHOR_SMALL_A in BOTH slates. Treating it as legacy flagged
    every new-slate three-model arm, and a guard that cries wolf is one nobody
    reads -- which is the same as not having it."""
    from farm.bench.report import audit_cross_slate
    clean = [{"arm": "13", "models": ["qwen35-4b", "polaris-4b", "coder-3b"]}] * 3
    assert audit_cross_slate(clean, {"per-arm": {"13": clean}}) == []


def test_cross_slate_guard_fires_on_a_genuinely_mixed_group():
    from farm.bench.report import audit_cross_slate
    mixed = [{"arm": "x", "models": ["qwen35-4b"]},
             {"arm": "x", "models": ["coder-7b"]}]
    hits = audit_cross_slate(mixed, {"per-class": {"C1": mixed}})
    assert len(hits) == 1
    assert set(hits[0]["slates"]) == {"new", "legacy"}


def test_slate_neutral_models_never_carry_a_slate():
    """Anything in both fills, or used only as a helper, must be slate-free."""
    from farm.bench.report import SLATE_NEUTRAL, SLATE_OF
    for m in SLATE_NEUTRAL:
        assert m not in SLATE_OF, f"{m} is both slate-neutral and slate-bearing"


def test_every_slate_bearing_model_is_real():
    from farm import config
    from farm.bench.report import SLATE_NEUTRAL, SLATE_OF
    for m in list(SLATE_OF) + list(SLATE_NEUTRAL):
        assert m in config.MODELS, f"slate map references unknown model {m!r}"
