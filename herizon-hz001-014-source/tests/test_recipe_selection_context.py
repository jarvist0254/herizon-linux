from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("contexts", "expected"),
    [
        ({}, 16384),
        ({"__all__": 12288}, 12288),
        ({"worker": 24576}, 24576),
        ({"__all__": 12288, "worker": 24576}, 24576),
    ],
)
def test_recipe_chat_context_matches_stage_override_precedence(contexts, expected):
    from li.operator_catalog import _recipe_chat_context

    recipe = SimpleNamespace(models=("worker", "reviewer"), ctx_override=contexts)

    assert _recipe_chat_context(recipe) == expected


@pytest.mark.parametrize("route", ("farm/arm:arm25", "farm/arm:arm12", "farm/arm:arm06"))
def test_recipe_selection_preloads_the_context_chat_will_request(route):
    """A confirmed selected load must be reusable by its first chat stage."""
    from farm.recipes import get
    from li.operator_catalog import _recipe_primary

    choice = next(item for item in _recipe_primary(ROOT / "results") if item.route == route)
    recipe = get(route.split(":", 1)[1])

    contexts = recipe.ctx_override or {}
    expected = max(
        contexts.get(model, contexts.get("__all__", 16384))
        for model in recipe.models
    )

    assert choice.num_ctx == expected
