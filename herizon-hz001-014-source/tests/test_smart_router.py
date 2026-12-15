"""Contract tests for the deterministic, evidence-limited smart router.

Each assertion below would fail if classification stops respecting explicit
metadata, if a capability/evidence/capacity rejection is bypassed, or if an
unknown cost is treated as a free route.
"""
from __future__ import annotations

from dataclasses import replace
import json
import pathlib

import pytest


POLICY = {
    "schema_version": 1,
    "evidence_threshold": {"minimum_evidence_level": "weak", "exclude_groups": ["experimental"],
                           "exclude_manual_only": True},
    "fallback": {"max_attempts": 2, "only_requested_route": "farm/auto"},
    "route_facts": {
        route: {name: {"value": None, "source": "unknown"} for name in
                ("context_tokens", "required_vram_mib", "cold_load_seconds", "generation_seconds")}
        for route in ("farm/arm:slow", "farm/arm:fast")
    },
    "task_types": {
        "ordinary_question": {"candidates": ["farm/arm:slow", "farm/arm:fast"],
                              "required_capabilities": ["completion"]},
        "file_lookup": {"candidates": ["farm/arm:fast"], "required_capabilities": ["completion", "read"]},
        "project_understanding": {"candidates": ["farm/arm:fast"], "required_capabilities": ["completion", "read"]},
        "read_only_audit": {"candidates": ["farm/arm:fast"], "required_capabilities": ["completion", "read", "review"]},
        "coding": {"candidates": ["farm/arm:fast"], "required_capabilities": ["completion", "read", "write"]},
        "debugging": {"candidates": ["farm/arm:fast"], "required_capabilities": ["completion", "read", "write", "test"]},
        "testing": {"candidates": ["farm/arm:fast"], "required_capabilities": ["completion", "read", "test"]},
        "refactoring": {"candidates": ["farm/arm:fast"], "required_capabilities": ["completion", "read", "write", "test"]},
        "file_creation": {"candidates": ["farm/arm:fast"], "required_capabilities": ["completion", "read", "write"]},
        "file_amendment": {"candidates": ["farm/arm:fast"], "required_capabilities": ["completion", "read", "write", "test"]},
    },
}


def _choices():
    from li.operator_catalog import OperatorChoice
    return (
        OperatorChoice(2, "primary", "farm/arm:slow", ("slow",), "Slow", 8192, "ok", None,
                       ("worker",), "weak", False, False, ("completion", "read", "write", "test", "review")),
        OperatorChoice(3, "primary", "farm/arm:fast", ("fast",), "Fast", 16384, "ok", None,
                       ("worker",), "sealed", False, False, ("completion", "read", "write", "test", "review")),
        OperatorChoice(104, "experimental", "farm/arm:manual", ("manual",), "Manual", 16384, "ok", None,
                       ("worker",), "sealed", False, True, ("completion", "read", "write")),
    )


@pytest.mark.parametrize(("text", "task_type", "flags"), [
    ("What is this?", "ordinary_question", (False, False, False, False)),
    ("find the configuration file", "file_lookup", (True, False, False, False)),
    ("explain this repository architecture", "project_understanding", (True, False, False, False)),
    ("audit the code read-only", "read_only_audit", (True, False, False, True)),
    ("implement a function", "coding", (True, True, False, False)),
    ("debug this failing error", "debugging", (True, True, True, False)),
    ("run pytest for this", "testing", (True, False, True, False)),
    ("refactor this module", "refactoring", (True, True, True, False)),
    ("create a new file", "file_creation", (True, True, False, False)),
    ("amend the file then audit it", "file_amendment", (True, True, True, False)),
])
def test_classify_request_covers_every_task_and_final_flags(text, task_type, flags):
    from li.smart_router import classify_request
    profile = classify_request(text)
    assert profile.task_type == task_type
    assert (profile.needs_tools, profile.needs_write, profile.needs_test, profile.needs_review) == flags


def test_metadata_is_authoritative_but_invalid_type_and_context_fail_clearly():
    from li.smart_router import classify_request
    profile = classify_request("audit this", {"task_type": "file_amendment", "estimated_context_tokens": 42,
                                               "needs_tools": True})
    assert profile.task_type == "file_amendment"
    assert profile.estimated_context_tokens == 42
    assert profile.needs_write is True
    assert profile.needs_tools is True
    with pytest.raises(ValueError, match="task_type"):
        classify_request("hello", {"task_type": "invented"})
    with pytest.raises(ValueError, match="estimated_context_tokens"):
        classify_request("hello", {"estimated_context_tokens": -1})


def test_explicit_metadata_flags_add_and_remove_capabilities_from_one_effective_set():
    """Ignoring a false metadata flag leaves the classifier claiming a capability the caller revoked."""
    from li.smart_router import classify_request
    coding = classify_request("implement this", {"needs_write": False, "needs_test": False})
    assert coding.needs_write is False and coding.needs_test is False
    assert "write" not in coding.required_capabilities and "test" not in coding.required_capabilities
    ordinary = classify_request("hello", {"needs_write": True, "needs_tools": True})
    assert ordinary.needs_write is True and ordinary.needs_tools is True
    assert {"completion", "read", "write"}.issubset(ordinary.required_capabilities)
    combined = classify_request("debug this", {"needs_write": False, "needs_review": True})
    assert combined.needs_write is False and combined.needs_review is True
    assert "write" not in combined.required_capabilities and "review" in combined.required_capabilities


@pytest.mark.parametrize(("mutate", "message"), [
    (lambda policy: policy.__setitem__("schema_version", 2), "schema_version"),
    (lambda policy: policy["task_types"].pop("testing"), "exactly the required task types"),
    (lambda policy: policy["task_types"]["coding"].__setitem__("candidates", ["farm/arm:arm12", "farm/arm:arm12"]),
     "candidates must be a nonempty unique string list"),
    (lambda policy: policy["evidence_threshold"].__setitem__("exclude_manual_only", False), "exclude_manual_only"),
    (lambda policy: policy["route_facts"].pop("farm/arm:arm25"), "route_facts missing"),
    (lambda policy: policy["route_facts"]["farm/arm:arm25"]["generation_seconds"].__setitem__("source", ""),
     "generation_seconds source"),
    (lambda policy: policy["fallback"].__setitem__("max_attempts", 3), "fallback max_attempts"),
])
def test_load_policy_rejects_schema_and_semantic_corruption(mutate, message):
    """Loosening policy validation would let malformed routing evidence reach production selection."""
    from li.smart_router import load_policy
    policy_path = pathlib.Path(__file__).resolve().parents[1] / "results" / "smart_routing_policy.json"
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    mutate(policy)
    with pytest.raises(ValueError, match=message):
        load_policy(policy)


def test_selection_uses_lowest_known_complete_time_and_policy_order_breaks_ties():
    from li.smart_router import RuntimeRouteFacts, classify_request, select_route
    runtime = {
        "farm/arm:slow": RuntimeRouteFacts("farm/arm:slow", cold_load_seconds=1, generation_seconds=9),
        "farm/arm:fast": RuntimeRouteFacts("farm/arm:fast", cold_load_seconds=3, generation_seconds=2),
    }
    selected = select_route(classify_request("hello"), _choices(), runtime, POLICY)
    assert selected.selected_route == "farm/arm:fast"
    assert selected.expected_total_seconds == 5
    tied = select_route(classify_request("hello"), _choices(),
                         {route: replace(fact, cold_load_seconds=1, generation_seconds=1)
                          for route, fact in runtime.items()}, POLICY)
    assert tied.selected_route == "farm/arm:slow"


def test_selection_rejects_manual_evidence_capability_context_availability_and_vram():
    from li.smart_router import RuntimeRouteFacts, classify_request, select_route
    choices = _choices()
    profile = classify_request("implement code", {"estimated_context_tokens": 9000})
    runtime = {
        "farm/arm:slow": RuntimeRouteFacts("farm/arm:slow", available=False),
        "farm/arm:fast": RuntimeRouteFacts("farm/arm:fast", installed=True, free_vram_mib=100,
                                            required_vram_mib=200, context_tokens=8000),
        "farm/arm:manual": RuntimeRouteFacts("farm/arm:manual"),
    }
    decision = select_route(profile, choices, runtime, POLICY)
    assert decision.selected_route is None
    rejected = {item["route"]: item["reasons"] for item in decision.rejections}
    assert "unavailable" in rejected["farm/arm:slow"]
    assert "context_too_small" in rejected["farm/arm:fast"]
    assert "manual_only" in rejected["farm/arm:manual"]


def test_known_context_rejects_routes_with_unknown_capacity_even_for_a_huge_request():
    """Treating an absent context receipt as sufficient would silently truncate an Auto request."""
    from li.smart_router import RuntimeRouteFacts, classify_request, select_route
    unknown_context_choices = tuple(replace(choice, num_ctx=None) for choice in _choices()[:2])
    decision = select_route(classify_request("hello", {"estimated_context_tokens": 1_000_000}),
                            unknown_context_choices,
                            {choice.route: RuntimeRouteFacts(choice.route) for choice in unknown_context_choices}, POLICY)
    assert decision.selected_route is None
    assert all("context_unknown" in item["reasons"] for item in decision.rejections)


def test_unknown_cost_is_visible_and_ranked_after_known_cost_not_as_zero():
    from li.smart_router import RuntimeRouteFacts, classify_request, select_route
    decision = select_route(classify_request("hello"), _choices(), {
        "farm/arm:slow": RuntimeRouteFacts("farm/arm:slow"),
        "farm/arm:fast": RuntimeRouteFacts("farm/arm:fast", cold_load_seconds=2, generation_seconds=3),
    }, POLICY)
    assert decision.selected_route == "farm/arm:fast"
    unknown = next(score for score in decision.candidate_scores if score["route"] == "farm/arm:slow")
    assert unknown["expected_total_seconds"] is None
    assert unknown["cost_known"] is False


def test_resident_known_generation_has_zero_cold_without_a_cold_estimate_and_real_topology():
    """Treating resident work as unknown/route-named breaks honest completion cost metadata."""
    from li.smart_router import RuntimeRouteFacts, classify_request, select_route
    decision = select_route(classify_request("hello"), _choices(), {
        "farm/arm:slow": RuntimeRouteFacts("farm/arm:slow", resident=True, generation_seconds=3),
        "farm/arm:fast": RuntimeRouteFacts("farm/arm:fast", cold_load_seconds=5, generation_seconds=3),
    }, POLICY)
    assert decision.selected_route == "farm/arm:slow"
    assert decision.expected_cold_seconds == 0
    assert decision.expected_total_seconds == 3
    assert decision.topology == "worker"


def test_fallback_is_exactly_once_for_auto_and_never_for_explicit_or_programmer_error():
    from li.smart_router import RuntimeRouteFacts, classify_request, fallback_for, select_route
    facts = {"farm/arm:slow": RuntimeRouteFacts("farm/arm:slow", cold_load_seconds=1, generation_seconds=1),
             "farm/arm:fast": RuntimeRouteFacts("farm/arm:fast", cold_load_seconds=2, generation_seconds=1)}
    decision = select_route(classify_request("hello"), _choices(), facts, POLICY)
    fallback = fallback_for(decision, {"kind": "timeout"}, _choices(), facts, POLICY)
    assert fallback.selected_route == "farm/arm:fast"
    assert fallback.attempt == 2
    assert fallback.fallback_history == ({"route": "farm/arm:slow", "failure_kind": "timeout"},)
    assert fallback_for(fallback, {"kind": "timeout"}, _choices(), facts, POLICY) is None
    assert fallback_for(decision, {"kind": "timeout", "requested_route": "farm/arm:slow"}, _choices(), facts, POLICY) is None
    assert fallback_for(decision, {"kind": "programmer_error"}, _choices(), facts, POLICY) is None
