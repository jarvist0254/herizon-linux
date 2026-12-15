"""Every model the gateway advertises must dispatch.

`/v1/models` populates the IDE dropdown, and nothing checked that the names in
it resolve to a real recipe -- a renamed arm would advertise fine and 503 only
when a user picked it, putting the failure on the operator mid-task rather than
on the change that caused it.

Checked through `resolve_recipe` (what the request path calls), NOT through
`ARMS` membership. Those two disagree: the alias table uses "arm25" while `ARMS`
is keyed "25", so a membership test reports seven broken aliases that all
dispatch correctly. Testing the wrong oracle would have produced a confident
false alarm here.
"""
from __future__ import annotations
import asyncio
import os
import pathlib
import sys
import threading

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))


def test_every_advertised_model_resolves():
    from server import gateway
    assert gateway._validate_exposed() == []


def test_models_projects_the_primary_catalog_before_manual_entries():
    from server import gateway
    models = gateway._exposed()
    assert [model["selection_number"] for model in models] == list(range(1, 13))
    assert [model["id"] for model in models[:5]] == [
        "farm/auto", "farm/current:qwen36-q3-16k", "farm/arm:arm25",
        "farm/arm:arm12", "farm/arm:arm06",
    ]
    assert models[-1]["id"] == "farm/experimental:qwen35_dual9b"
    assert models[6]["id"] == "farm/experimental:qwen35_2x9b"
    assert models[7]["id"] == "farm/experimental:business_crew"
    assert all(model["manual_only"] is False for model in models[:5])
    assert all(model["manual_only"] is True for model in models[5:])
    by_number = {model["selection_number"]: model for model in models}
    for number in (6, 7, 8, 9, 10, 11, 12):
        model = by_number[number]
        assert model["available"] is True
        assert model["resolver_valid"] is True
    assert by_number[6]["status"] == "manual_measured_quality_alternative"
    assert by_number[7]["status"] == "manual_experimental"
    assert by_number[8]["status"] == "manual_experimental"
    assert by_number[9]["available"] is True
    assert by_number[10]["available"] is True
    assert by_number[11]["available"] is True
    assert by_number[12]["available"] is True
    assert by_number[12]["id"] == "farm/experimental:qwen35_dual9b"


def test_auto_reports_which_branch_routed():
    """`routed_by` was a constant string claiming the exception path was
    involved on every request. The audit log recorded identical provenance for
    every call, so it could not answer the one question it exists to answer."""
    from server import gateway
    arm, meta = gateway._resolve("farm/auto")
    assert arm
    assert meta["routed_by"] in {
        "dpe_exception_known_task", "dpe_default",
        "per_domain_rule_fallback", "legacy_policy_default"}


def test_auto_request_is_classified_from_content_before_recipe_resolution(monkeypatch):
    """Replacing content classification with the former static auto arm breaks this contract."""
    from server import gateway

    choices = (
        type("Choice", (), {"route": "farm/arm:arm06", "group": "primary", "manual_only": False,
                              "available": True, "evidence_level": "weak", "capabilities": ("completion", "read", "review"),
                              "num_ctx": 16384, "display_name": "Reviewer", "tags": ("r",), "roles": ("review",)})(),
        type("Choice", (), {"route": "farm/arm:arm12", "group": "primary", "manual_only": False,
                              "available": True, "evidence_level": "weak", "capabilities": ("completion", "read", "write"),
                              "num_ctx": 16384, "display_name": "Builder", "tags": ("b",), "roles": ("write",)})(),
    )
    from copy import deepcopy
    from tests.test_smart_router import POLICY
    policy = deepcopy(POLICY)
    policy["task_types"]["read_only_audit"] = {"candidates": ["farm/arm:arm06"],
                                                   "required_capabilities": ["completion", "read", "review"]}
    policy["task_types"]["file_creation"] = {"candidates": ["farm/arm:arm12"],
                                                 "required_capabilities": ["completion", "read", "write"]}
    for route in ("farm/arm:arm06", "farm/arm:arm12"):
        policy["route_facts"][route] = {name: {"value": None, "source": "unknown"} for name in
                                         ("context_tokens", "required_vram_mib", "cold_load_seconds", "generation_seconds")}
    monkeypatch.setattr(gateway, "_smart_router_inputs", lambda: (choices, {}, policy))
    audit = gateway._smart_route_for_request("farm/auto", [{"role": "user", "content": "audit this read-only"}], {})
    create = gateway._smart_route_for_request("farm/auto", [{"role": "user", "content": "create a new file"}], {})
    assert audit.selected_route == "farm/arm:arm06"
    assert create.selected_route == "farm/arm:arm12"
    assert audit.public_metadata()["task_profile"]["task_type"] == "read_only_audit"


def test_smart_router_inputs_merge_live_installation_residency_gpu_and_policy_facts(monkeypatch):
    """Dropping any live fact lets Auto misrepresent availability, residency, or VRAM."""
    from server import gateway

    choice = type("Choice", (), {"route": "farm/arm:arm25", "tags": ("tag-a",), "available": True,
                                  "num_ctx": None})()
    monkeypatch.setattr("li.operator_catalog.operator_choices", lambda _results: (choice,))
    monkeypatch.setattr(gateway.runtime, "installed_tags", lambda: {"tag-a"})
    monkeypatch.setattr(gateway.runtime, "loaded_models", lambda: [{"name": "tag-a"}])
    monkeypatch.setattr("farm.telemetry.gpu_sample", lambda: (9000, 7000, 12))
    monkeypatch.setattr("li.smart_router.load_policy", lambda _path: {
        "task_types": {}, "route_facts": {"farm/arm:arm25": {
            "context_tokens": {"value": 8192, "source": "completed evidence"},
            "required_vram_mib": {"value": 6000, "source": "completed evidence"},
            "cold_load_seconds": {"value": None, "source": "unknown"},
            "generation_seconds": {"value": 4, "source": "completed evidence"},
        }}})
    choices, facts, _policy = gateway._smart_router_inputs()
    assert choices == (choice,)
    assert facts["farm/arm:arm25"].installed is True
    assert facts["farm/arm:arm25"].resident is True
    assert facts["farm/arm:arm25"].free_vram_mib == 7000
    assert facts["farm/arm:arm25"].required_vram_mib == 6000
    assert facts["farm/arm:arm25"].context_tokens == 8192


@pytest.mark.parametrize("mode", ["buffered", "nonstream", "stream"])
def test_shared_auto_execution_boundary_emits_route_change_before_second_attempt(mode):
    """Bypassing the shared boundary would leave one gateway mode with no bounded fallback."""
    from server import gateway
    from li.smart_router import RuntimeRouteFacts, classify_request, select_route
    from tests.test_smart_router import POLICY, _choices

    async def scenario() -> None:
        facts = {"farm/arm:slow": RuntimeRouteFacts("farm/arm:slow", cold_load_seconds=1, generation_seconds=1),
                 "farm/arm:fast": RuntimeRouteFacts("farm/arm:fast", cold_load_seconds=2, generation_seconds=1)}
        initial = select_route(classify_request("hello"), _choices(), facts, POLICY)
        seen: list[tuple[str, dict]] = []
        attempts: list[str] = []

        async def execute(route: str):
            attempts.append(route)
            if len(attempts) == 1:
                from server.generation_jobs import RouteFailure
                raise RouteFailure("timeout")
            return {"mode": mode, "route": route}

        result, final = await gateway._execute_auto_with_fallback(
            initial, _choices(), facts, POLICY, execute, lambda kind, data: seen.append((kind, data)))
        assert result == {"mode": mode, "route": "farm/arm:fast"}
        assert attempts == ["farm/arm:slow", "farm/arm:fast"]
        assert seen[0][0] == "route_change"
        assert seen[0][1]["route"]["attempt"] == 2
        assert final.attempt == 2

    asyncio.run(scenario())


@pytest.mark.parametrize(("result", "kind"), [
    (type("Result", (), {"stats": [type("Stats", (), {"invalid_tool_calls": 1})()], "notes": {}})(), "invalid_tool"),
    (type("Result", (), {"stats": [], "notes": {"tdr": {"green": False, "verdict": "TESTS STILL FAILING"}}})(),
     "failed_verification"),
])
def test_explicit_recipe_result_failures_trigger_one_shared_auto_fallback(result, kind):
    """Removing the post-result check would return a known bad first result as success."""
    from server import gateway
    from li.smart_router import RuntimeRouteFacts, classify_request, select_route
    from tests.test_smart_router import POLICY, _choices

    async def scenario() -> None:
        facts = {"farm/arm:slow": RuntimeRouteFacts("farm/arm:slow", cold_load_seconds=1, generation_seconds=1),
                 "farm/arm:fast": RuntimeRouteFacts("farm/arm:fast", cold_load_seconds=2, generation_seconds=1)}
        initial = select_route(classify_request("hello"), _choices(), facts, POLICY)
        calls, events = [], []

        async def execute(route):
            calls.append(route)
            checked = gateway._checked_route_result(result if len(calls) == 1 else object())
            return checked

        _value, final = await gateway._execute_auto_with_fallback(
            initial, _choices(), facts, POLICY, execute, lambda name, data: events.append((name, data)))
        assert calls == ["farm/arm:slow", "farm/arm:fast"]
        assert events[0][1]["failure_kind"] == kind
        assert final.attempt == 2

    asyncio.run(scenario())


def test_post_result_controls_do_not_infer_failures_from_answer_or_nonfalse_tdr_status():
    """Arbitrary text is not a verifier and must never trigger a second attempt."""
    from server import gateway
    result = type("Result", (), {"answer": "invalid tool and tests failing", "stats": [],
                                  "notes": {"tdr": {"green": None, "verdict": "TESTS STILL FAILING"}}})()
    assert gateway._checked_route_result(result) is result


def test_sse_route_change_frames_precede_route_and_final_content_frames():
    """Buffered stream delivery must not hide a route transition after content is emitted."""
    from server import gateway
    frames = list(gateway._sse_route_change_frames([{"from": "one", "to": "two", "route": {"attempt": 2}}]))
    assert frames[0].startswith("event: route_change\n")
    assert '"attempt": 2' in frames[1]


def test_typed_client_404_causes_one_fallback_but_other_errors_reraise_without_text_parsing():
    """A generic RuntimeError or typed 500 must never be reclassified from its message text."""
    from farm.client import OllamaServiceError, OllamaUnavailableError
    from server import gateway
    from li.smart_router import RuntimeRouteFacts, classify_request, select_route
    from tests.test_smart_router import POLICY, _choices

    assert "token" not in str(OllamaUnavailableError(404, "chat", "ignored body secret-token"))
    assert isinstance(gateway._route_failure_from_exception(OllamaUnavailableError(404, "chat")), Exception)
    assert gateway._route_failure_from_exception(RuntimeError("ollama 404 unavailable")) is None
    assert gateway._route_failure_from_exception(OllamaServiceError(500, "chat")) is None

    async def scenario() -> None:
        facts = {"farm/arm:slow": RuntimeRouteFacts("farm/arm:slow", cold_load_seconds=1, generation_seconds=1),
                 "farm/arm:fast": RuntimeRouteFacts("farm/arm:fast", cold_load_seconds=2, generation_seconds=1)}
        initial = select_route(classify_request("hello"), _choices(), facts, POLICY)
        attempts: list[str] = []

        async def unavailable_then_ok(route):
            attempts.append(route)
            if len(attempts) == 1:
                raise gateway._route_failure_from_exception(OllamaUnavailableError(404, "chat"))
            return object()

        _result, final = await gateway._execute_auto_with_fallback(
            initial, _choices(), facts, POLICY, unavailable_then_ok, lambda _kind, _data: None)
        assert attempts == ["farm/arm:slow", "farm/arm:fast"]
        assert final.attempt == 2

        async def generic(_route):
            raise RuntimeError("ollama 404 unavailable")

        with pytest.raises(RuntimeError, match="ollama 404 unavailable"):
            await gateway._execute_auto_with_fallback(initial, _choices(), facts, POLICY, generic,
                                                       lambda _kind, _data: None)

    asyncio.run(scenario())


def test_gateway_maps_only_trusted_ollama_and_vram_exception_objects():
    """Matching exception names would retry arbitrary application failures named like route errors."""
    from farm.client import OllamaUnavailableError
    from farm.runtime import VRAMError
    from server import gateway

    assert gateway._route_failure_from_exception(OllamaUnavailableError(404, "chat")).kind == "unavailable"
    assert gateway._route_failure_from_exception(VRAMError("capacity"), auto_request=True).kind == "capacity"
    for name in ("UnavailableError", "VRAMError", "ToolOutputError", "VerificationError"):
        assert gateway._route_failure_from_exception(type(name, (RuntimeError,), {})("fake"), auto_request=True) is None


def test_manual_current_resolvers_are_provenanced_and_restore_temporary_configuration(monkeypatch):
    """A manual catalog check must not leak its config into another request."""
    from farm import config
    from farm.bench.runner import ARMS, resolve_recipe
    from farm.bench.current_tournament import CURRENT_CONFIG_ENV
    from server import gateway

    monkeypatch.setenv(CURRENT_CONFIG_ENV, "sentinel-config")
    initial_models = dict(config.MODELS)
    initial_arms = dict(ARMS)
    expected = {
        "farm/current:qwen38-q2-16k": (
            "current::qwen38-q2-16k", "sealed_manual_quality_alternative",
            "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json",
        ),
    }

    for route, (expected_arm, routed_by, config_name) in expected.items():
        arm, meta = gateway._resolve(route)
        assert arm == expected_arm
        assert meta["routed_by"] == routed_by
        assert meta["current_config_path"].endswith(config_name)
        assert os.environ[CURRENT_CONFIG_ENV] == "sentinel-config"
        with gateway._temporary_current_configuration(meta):
            assert resolve_recipe(arm).id == arm
        assert os.environ[CURRENT_CONFIG_ENV] == "sentinel-config"
        assert config.MODELS == initial_models
        assert ARMS == initial_arms


def test_manual_configuration_validation_serializes_concurrent_resolvers(monkeypatch):
    """Removing the configuration lock would let the second resolver overwrite the first."""
    from farm import config
    from farm.bench.runner import ARMS, resolve_recipe
    from farm.bench.current_tournament import CURRENT_CONFIG_ENV
    from server import gateway

    monkeypatch.setenv(CURRENT_CONFIG_ENV, "sentinel-config")
    initial_models = dict(config.MODELS)
    initial_arms = dict(ARMS)
    qwen_arm, qwen_options = gateway._resolve("farm/current:qwen38-q2-16k")
    from li.operator_catalog import experimental_parallel_config
    parallel_arm = "current::parallel_2x7b"
    parallel_options = {
        "current_config_path": str(experimental_parallel_config(config.RESULTS_DIR)),
        "manual_current_configuration": True,
    }
    first_inside = threading.Event()
    release_first = threading.Event()
    second_inside = threading.Event()
    failures = []

    def first() -> None:
        try:
            with gateway._temporary_current_configuration(qwen_options):
                assert resolve_recipe(qwen_arm).id == qwen_arm
                assert config.MODELS["current_1"].tag.endswith("Qwen3.8-27B.Q2_K")
                first_inside.set()
                assert not second_inside.wait(1), "second resolver entered before the first restored state"
                assert release_first.wait(1)
        except BaseException as exc:  # assertions must reach the parent thread
            failures.append(exc)

    def second() -> None:
        try:
            assert first_inside.wait(1)
            with gateway._temporary_current_configuration(parallel_options):
                assert resolve_recipe(parallel_arm).id == parallel_arm
                assert config.MODELS["current_2"].tag.endswith("qwen2.5-coder-7b-q4_k_m")
                second_inside.set()
        except BaseException as exc:  # assertions must reach the parent thread
            failures.append(exc)

    first_thread = threading.Thread(target=first)
    second_thread = threading.Thread(target=second)
    first_thread.start()
    assert first_inside.wait(1)
    second_thread.start()
    release_first.set()
    first_thread.join(2)
    second_thread.join(2)

    assert not first_thread.is_alive()
    assert not second_thread.is_alive()
    assert failures == []
    assert os.environ[CURRENT_CONFIG_ENV] == "sentinel-config"
    assert config.MODELS == initial_models
    assert ARMS == initial_arms


class _ManualRouteRequest:
    def __init__(self, model: str):
        self.model = model

    async def json(self) -> dict:
        return {"model": self.model, "messages": [], "stream": False}


def test_manual_namespace_preserves_per_model_context_at_recipe_consumer(monkeypatch, tmp_path):
    """Renaming a slot without its context key silently restores the wrong window."""
    from types import SimpleNamespace
    from farm import config
    from farm.bench import runner
    from farm.recipes.base import RunContext
    from server import gateway

    path = tmp_path / "manual.json"
    path.write_text("{}", encoding="utf-8")
    # Keep the real namespace isolation and the real RunContext consumer.
    # Only the external sealed-config resolver is replaced with its output.
    recipe = SimpleNamespace(models=["coder-3b", "qwen35-4b"],
        slots={"worker": "coder-3b", "reviewer": "qwen35-4b"},
        ctx_override={"coder-3b": 32768, "__all__": 16384})
    monkeypatch.setattr(runner, "resolve_recipe", lambda arm: recipe)
    initial_specs = dict(config.MODELS)
    resolved = gateway._resolve_recipe_for_request("current::isolated", {"current_config_path": str(path)})
    ctx = SimpleNamespace(recipe=resolved)
    assert RunContext.num_ctx_for(ctx, resolved.slots["worker"]) == 32768
    assert RunContext.num_ctx_for(ctx, resolved.slots["reviewer"]) == 16384
    assert "coder-3b" not in resolved.ctx_override
    assert all(config.MODELS[key] == value for key, value in initial_specs.items())


def test_business_crew_resolves_without_tournament_config():
    from server import gateway
    arm, options = gateway._resolve("farm/experimental:business_crew")
    assert arm == "crew-business"
    assert options["routed_by"] == "manual_experimental_business_crew"
    assert "current_config_path" not in options
    recipe = gateway._resolve_recipe_for_request(arm, options)
    assert recipe.id == "crew-business"
    assert list(recipe.slots) == ["manager", "alpha", "alpha_review", "beta", "beta_review", "gamma", "gamma_review"]
    assert recipe.slots["manager"] == "coder-7b"
    assert recipe.slots["alpha"] == "qwen35-4b"
    assert recipe.slots["alpha_review"] == "gemma-4b"
    assert recipe.slots["gamma"] == "xlam-3b-fc"
    assert "qwen3-4b" not in recipe.slots.values()
    assert recipe.ctx_override.get("coder-7b") == 16384
    assert recipe.routed_conversation is True
    assert recipe.residency == "sequential"
    assert recipe.dense is False


@pytest.mark.parametrize("route", [
    "farm/current:qwen38-q2-16k",
])
def test_manual_current_routes_resolve_request_locally_and_reach_workspace(monkeypatch, route):
    """A validated numbered route must resolve without leaking config or refusing dispatch."""
    from farm import config
    from farm.bench.runner import ARMS
    from farm.bench.current_tournament import CURRENT_CONFIG_ENV
    from server import gateway

    monkeypatch.setenv(CURRENT_CONFIG_ENV, "sentinel-config")
    initial_models = dict(config.MODELS)
    initial_arms = dict(ARMS)
    arm, options = gateway._resolve(route)
    recipe = gateway._resolve_recipe_for_request(arm, options)
    assert recipe.id == arm
    assert os.environ[CURRENT_CONFIG_ENV] == "sentinel-config"
    assert all(key in config.MODELS for key in recipe.models)
    assert all(key.startswith("manual_") for key in recipe.models)
    assert all(config.MODELS[key] is value for key, value in initial_models.items())
    assert ARMS == initial_arms

    class WorkspaceReached(RuntimeError):
        pass

    monkeypatch.setattr(gateway, "_workspace_root", lambda _body: (_ for _ in ()).throw(
        WorkspaceReached("manual route reached workspace setup")))

    with pytest.raises(WorkspaceReached, match="reached workspace"):
        asyncio.run(gateway.chat_completions(_ManualRouteRequest(route)))
