"""Contract tests for deterministic provider routing."""
from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest


def test_qwen_and_gemini_are_operator_required_without_qualified_session(tmp_path):
    from li.interactive_cli_adapter import InteractiveCliAdapter
    from li.task_routes import choose_route

    for provider in ("qwen", "gemini"):
        decision = choose_route(
            route_hint=provider, capabilities=("read",), providers={}
        )
        assert decision.access_mode == "operator_required"
        handoff = InteractiveCliAdapter(tmp_path).prepare(
            task_id="task-1",
            decision=decision,
            objective="Review calculator.py",
            root=tmp_path,
            expected_artifacts=("review.md",),
        )
        assert handoff.status == "operator_required" and handoff.invoked is False


def test_auto_keeps_unknown_local_baseline_but_refuses_known_unavailable_or_insufficient_local():
    from li.task_routes import choose_route

    unknown = choose_route(
        route_hint="auto", capabilities=("read", "write"), providers={}
    )
    unavailable = choose_route(
        route_hint="auto",
        capabilities=("read",),
        providers={"local": {"status": "unavailable", "capabilities": ("read",)}},
    )
    insufficient = choose_route(
        route_hint="local",
        capabilities=("read", "write"),
        providers={"local": {"status": "available", "capabilities": ("read",)}},
    )
    assert unknown.route == "local" and unknown.access_mode == "autonomous"
    assert unavailable.access_mode == insufficient.access_mode == "unavailable"
    assert (
        "unavailable" in unavailable.reason.lower()
        and "capabilit" in insufficient.reason.lower()
    )


def test_factory_requires_factory_capability_and_truthful_snapshot():
    from li.task_routes import choose_route

    missing = choose_route(route_hint="factory", capabilities=("read",), providers={})
    unavailable = choose_route(
        route_hint="factory",
        capabilities=("factory",),
        providers={"factory": {"status": "unavailable", "capabilities": ("factory",)}},
    )
    available = choose_route(
        route_hint="factory",
        capabilities=("factory",),
        providers={"factory": {"status": "available", "capabilities": ("factory",)}},
    )
    assert missing.access_mode == unavailable.access_mode == "unavailable"
    assert available.route == "factory" and available.access_mode == "autonomous"


def test_frozen_contracts_normalize_caller_owned_iterables():
    from li.task_contracts import AdapterResult
    from li.task_routes import choose_route

    steps, capabilities, concerns = ["step"], ["read"], ["concern"]
    decision = choose_route(route_hint="local", capabilities=capabilities, providers={})
    result = AdapterResult(
        "PARTIAL",
        "local",
        "local",
        "reason",
        "autonomous",
        operator_steps=steps,
        concerns=concerns,
    )
    steps.append("changed")
    capabilities.append("write")
    concerns.append("changed")
    assert decision.capabilities == ("read",)
    assert result.operator_steps == ("step",) and result.concerns == ("concern",)
    with pytest.raises(FrozenInstanceError):
        decision.route = "qwen"
