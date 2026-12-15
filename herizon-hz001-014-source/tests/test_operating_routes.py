import pytest


def test_explicit_operating_route_binds_profile_without_relabeling_legacy():
    from server import gateway
    from farm import config
    route = "farm/operating:qwen38-q2-32k-reasoning-v1"
    arm, options = gateway._resolve(route)
    assert arm == "current::qwen38-q2-16k"
    assert options["operating_profile_id"] == "qwen38-q2-32k-reasoning-v1"
    recipe = gateway._resolve_recipe_for_request(arm, options)
    assert recipe.operating_profile.think is True
    assert set(recipe.ctx_override.values()) == {32768}
    assert all(config.MODELS[key].ctx_default == 32768 for key in recipe.models)
    old_arm, old_options = gateway._resolve("farm/current:qwen38-q2-16k")
    old_recipe = gateway._resolve_recipe_for_request(old_arm, old_options)
    assert not hasattr(old_recipe, "operating_profile")
    from farm.client import LocalClient
    assert all(LocalClient(key).num_ctx == 16384 for key in old_recipe.models)


def test_unknown_operating_route_does_not_fallback_to_legacy():
    from server import gateway
    with pytest.raises(gateway.HTTPException) as error:
        gateway._resolve("farm/operating:missing-v1")
    assert error.value.status_code == 503


def test_measured_variants_keep_nine_stable_numbers_and_are_desktop_routes():
    from farm import config
    from li.operator_catalog import operator_choices, operating_choices
    from server import gateway
    numbered = operator_choices(config.RESULTS_DIR)
    variants = operating_choices(config.RESULTS_DIR)
    assert [choice.number for choice in numbered] == list(range(1, 13))
    assert {choice.number for choice in variants} == {2, 6}
    assert all(choice.manual_only for choice in variants)
    assert {(choice.route, choice.num_ctx, choice.num_batch) for choice in variants} == {
        ('farm/operating:qwen36-q3-32k-reasoning-v1', 32768, None),
        ('farm/operating:qwen38-q2-32k-reasoning-v1', 32768, None),
        ('farm/operating:qwen38-q2-24k-b128-reasoning-v1', 24576, 128),
    }
    assert all(gateway._desktop_route_valid(choice.route) for choice in variants)


def test_operating_route_preserves_existing_gpu_owner_refusal(monkeypatch):
    import asyncio
    from server import gateway
    monkeypatch.setattr(gateway, "_runner_live", lambda: 12345)
    def unexpected_workspace(body):
        raise AssertionError("operating request bypassed GPU ownership guard")
    monkeypatch.setattr(gateway, "_workspace_root", unexpected_workspace)
    request = gateway._GenerationRequest({"model": "farm/operating:qwen38-q2-32k-reasoning-v1",
        "messages": [{"role": "user", "content": "hello"}], "stream": False})
    with pytest.raises(gateway.HTTPException) as error:
        asyncio.run(gateway.chat_completions(request))
    assert error.value.status_code == 409


def test_desktop_mode_residency_requires_its_actual_context(monkeypatch):
    from farm import config
    from li.operator_catalog import operating_choices
    from server import gateway, ollama_catalog
    mode = next(choice for choice in operating_choices(config.RESULTS_DIR) if choice.number == 6)
    monkeypatch.setattr(ollama_catalog, "model_by_id", lambda tag: {"name": tag})
    row = {"name": mode.tags[0], "context_length": 16384}
    monkeypatch.setattr(gateway.runtime, "loaded_models", lambda: [row])
    base = next(entry for entry in gateway._desktop_catalog() if entry["number"] == 6)
    assert base["loaded"] is True
    assert base["operating_modes"][0]["loaded"] is False
    row["context_length"] = 32768
    base = next(entry for entry in gateway._desktop_catalog() if entry["number"] == 6)
    assert base["loaded"] is False
    assert base["operating_modes"][0]["loaded"] is True
