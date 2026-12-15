from types import SimpleNamespace


def test_unregistered_model_uses_explicit_conservative_bound_and_reserved_output(tmp_path):
    from li.request_context import request_policy
    policy = request_policy("unknown", 32768, registry_path=tmp_path / "absent.json")
    assert policy.count("漢" * 10) == 30
    assert policy.budget.output_tokens == 4096
    assert policy.estimator == "utf8-byte-upper-bound-v1"
    assert policy.context_tokens == 32768


def test_registered_counter_is_not_used_for_changed_model_digest(tmp_path, monkeypatch):
    import json
    from li import request_context as module
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps([{"model": "tag", "digest": "old", "status": "native_tokenizer_matched",
                                     "file": "missing.json", "sha256": "unused"}]))
    monkeypatch.setattr(module, "current_digest", lambda tag: "new")
    policy = module.request_policy("tag", 32768, registry_path=registry)
    assert policy.estimator == "utf8-byte-upper-bound-v1"
    assert "changed" in policy.note


def test_small_window_reserves_feasible_output_not_entire_window(tmp_path):
    from li.request_context import request_policy
    policy = request_policy("unknown", 4096, registry_path=tmp_path / "absent.json")
    assert policy.budget.output_tokens == 1024
    assert policy.budget.input_limit == 2816


def test_recipe_assembly_accounts_for_each_stage_counter_and_draft(monkeypatch):
    from li import request_context as module
    from li.context_policy import allocate_budget
    def stage(model, context):
        return module.RequestPolicy(model, context, allocate_budget(context, 4096),
            (lambda text: len(text)) if model == "one" else (lambda text: len(text) * 2), "test")
    monkeypatch.setattr(module, "request_policy", stage)
    recipe = SimpleNamespace(slots={"draft": "one", "review": "two"},
                             ctx_override={"one": 32768, "two": 16384})
    policy = module.recipe_request_policy(recipe, "question")
    assert policy.count("abc") == 6
    assert policy.context_tokens == 16384
    assert policy.budget.input_limit < allocate_budget(16384, 4096).input_limit - 4096
    assert "draft" in policy.note


def test_single_stage_assembly_preserves_its_model_policy(monkeypatch):
    from li import request_context as module
    from li.context_policy import allocate_budget
    stage = module.RequestPolicy("exact", 32768, allocate_budget(32768, 4096), len, "test")
    monkeypatch.setattr(module, "request_policy", lambda model, context: stage)
    assert module.recipe_request_policy(SimpleNamespace(slots={"worker": "exact"},
        ctx_override={"__all__": 32768}), "question") is stage


def test_team_input_budget_does_not_reserve_a_second_copy_of_current_request(monkeypatch):
    from li import request_context as module
    from li.context_policy import allocate_budget
    monkeypatch.setattr(module, "request_policy", lambda model, context:
        module.RequestPolicy(model, context, allocate_budget(context, 4096), len, "test"))
    recipe = SimpleNamespace(slots={"draft": "one", "review": "two"},
        ctx_override={"__all__": 32768})
    policy = module.recipe_request_policy(recipe, "x" * 20000)
    # 32768 - 4096 final output - 512 margin - 4096 draft - 256 review overhead.
    assert policy.budget.input_limit == 23808
    assert policy.budget.input_limit > 20000
