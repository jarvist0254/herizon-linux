"""Operating contexts must reach real recipe consumers without mutating legacy arms."""
from types import SimpleNamespace
import pytest


def test_operating_context_binds_every_stage_and_preserves_legacy_specs():
    from farm import config
    from farm.recipes import get
    from farm.recipes.base import RunContext
    from li.operating_profiles import bind_recipe_contexts
    legacy = get("arm12")
    slots = dict(legacy.slots)
    specs = {key: config.MODELS[key] for key in legacy.models}
    contexts = {spec.tag: 32768 for spec in specs.values()}
    operating = bind_recipe_contexts(legacy, contexts, profile_id="code-team-32k-v1")
    assert operating is not legacy
    assert legacy.slots == slots and legacy.ctx_override == {}
    assert config.MODELS["coder-3b"].ctx_default == 4096
    for role, key in operating.slots.items():
        assert config.MODELS[key].tag == specs[slots[role]].tag
        assert config.MODELS[key].ctx_default == 32768
        assert RunContext.num_ctx_for(SimpleNamespace(recipe=operating), key) == 32768
    again = bind_recipe_contexts(legacy, contexts, profile_id="code-team-32k-v1")
    assert again.slots == operating.slots


def test_operating_context_reaches_nested_test_repair_base_without_mutating_it():
    from farm import config
    from farm.recipes import get
    from li.operating_profiles import bind_recipe_contexts
    legacy = get("arm05-tdr")
    original_base = legacy.base
    original_keys = tuple(legacy.models)
    contexts = {config.MODELS[key].tag: 32768 for key in original_keys}
    operating = bind_recipe_contexts(legacy, contexts, profile_id="wrapped-team-32k-v1")
    assert operating.base is not original_base
    assert tuple(legacy.models) == original_keys
    assert operating.slots == operating.base.slots
    assert all(config.MODELS[key].ctx_default == 32768 for key in operating.models)
    assert set(operating.ctx_override) == set(operating.models)


@pytest.mark.parametrize("context", [True, 0, 300000])
def test_operating_context_rejects_invalid_allocations_before_registration(context):
    from farm import config
    from farm.recipes import get
    from li.operating_profiles import bind_recipe_contexts
    legacy = get("arm25")
    before = dict(config.MODELS)
    with pytest.raises(ValueError):
        bind_recipe_contexts(legacy, {config.MODELS[legacy.models[0]].tag: context}, profile_id="invalid-v1")
    assert config.MODELS == before
