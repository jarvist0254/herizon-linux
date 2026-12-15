"""Receipt-backed desktop catalog contracts."""
from __future__ import annotations

import pytest


def test_sealed_qwen_receipt_projects_exact_selected_route_tag_and_measurements():
    """Changing a sealed route, tag, context, or VRAM value must be visible."""
    from farm import config
    from li.model_sets import receipt_catalog

    entries = receipt_catalog(config.RESULTS_DIR)
    winner = next(item for item in entries if item["route"] == "farm/current:qwen36-q3-16k")

    assert winner == {
        "group": "admitted",
        "route": "farm/current:qwen36-q3-16k",
        "tag": "hf.co/mradermacher/Qwen3.6-27B-A3B-CoderX-GGUF:Qwen3.6-27B-A3B-CoderX.Q3_K_S",
        "display_name": "qwen36-q3-16k",
        "context": 16384,
        "modalities": {"vision": "unknown"},
        "tool_support": "unknown",
        "measured_vram_mib": 11170,
        "status": "admitted",
        "loaded": False,
        "available": False,
        "reason": "route_not_accepted_by_current_resolver",
    }


def test_measured_but_unselected_receipt_is_not_silently_promoted():
    from farm import config
    from li.model_sets import receipt_catalog

    entries = receipt_catalog(config.RESULTS_DIR)
    measured = next(item for item in entries if item["route"] == "farm/current:qwen38-q2-16k")

    assert measured["group"] == "measured"
    assert measured["tag"] == "hf.co/mradermacher/Qwen3.8-27B-GGUF:Qwen3.8-27B.Q2_K"
    assert measured["available"] is False
    assert measured["reason"] == "not_selected_by_sealed_receipt"
    assert measured["modalities"] == {"vision": "unknown"}
    assert measured["tool_support"] == "unknown"


def test_sealed_receipt_route_uses_postfinal_configuration(monkeypatch):
    import os
    from farm.bench.current_tournament import CURRENT_CONFIG_ENV
    from server import gateway

    monkeypatch.delenv(CURRENT_CONFIG_ENV, raising=False)
    arm, detail = gateway._resolve("farm/current:qwen36-q3-16k")

    assert arm == "current::qwen36-q3-16k"
    assert detail == {"routed_by": "sealed_postfinal_selection"}
    assert os.environ[CURRENT_CONFIG_ENV].endswith(
        "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json")


def test_direct_catalog_uses_only_runtime_capabilities_without_family_inference():
    from server.ollama_catalog import desktop_direct_catalog

    entries = desktop_direct_catalog({"models": [
        {"name": "opaque-text", "details": {"parameter_size": "9B"},
         "capabilities": ["completion"]},
        {"name": "opaque-vision", "capabilities": ["completion", "vision", "tools"]},
    ]}, loaded_tags={"opaque-vision"})

    assert entries == [
        {"group": "direct_manual", "route": "ollama:opaque-text", "tag": "opaque-text",
         "display_name": "opaque-text", "context": None,
         "modalities": {"vision": "unavailable"}, "tool_support": "unavailable",
         "measured_vram_mib": None, "status": "installed", "loaded": False,
         "available": True, "reason": None},
        {"group": "direct_manual", "route": "ollama:opaque-vision", "tag": "opaque-vision",
         "display_name": "opaque-vision", "context": None,
         "modalities": {"vision": "available"}, "tool_support": "available",
         "measured_vram_mib": None, "status": "installed", "loaded": True,
         "available": True, "reason": None},
    ]


def test_direct_catalog_marks_missing_or_malformed_capability_evidence_unknown():
    """Only an explicit capability list can make a direct capability unavailable."""
    from server.ollama_catalog import desktop_direct_catalog

    entries = {item["tag"]: item for item in desktop_direct_catalog({"models": [
        {"name": "no-evidence"},
        {"name": "malformed-evidence", "capabilities": "vision"},
        {"name": "explicit-text", "capabilities": ["completion"]},
    ]})}

    for tag in ("no-evidence", "malformed-evidence"):
        assert entries[tag]["modalities"] == {"vision": "unknown"}
        assert entries[tag]["tool_support"] == "unknown"
    assert entries["explicit-text"]["modalities"] == {"vision": "unavailable"}
    assert entries["explicit-text"]["tool_support"] == "unavailable"


def test_receipt_loaded_state_uses_exact_runtime_tag_even_when_route_is_unavailable():
    from farm import config
    from li.model_sets import receipt_catalog

    tag = "hf.co/mradermacher/Qwen3.6-27B-A3B-CoderX-GGUF:Qwen3.6-27B-A3B-CoderX.Q3_K_S"
    entries = receipt_catalog(config.RESULTS_DIR, loaded_tags={tag})
    winner = next(item for item in entries if item["route"] == "farm/current:qwen36-q3-16k")

    assert winner["loaded"] is True
    assert winner["available"] is False


def test_model_set_loaded_requires_every_exact_runtime_tag():
    from li.model_sets import ModelSet
    from server import gateway

    model_set = ModelSet("pair", ("first:latest", "second:latest"), 8192, "admitted")
    assert gateway._model_set_catalog_entry(model_set, {"first:latest"})["loaded"] is False
    assert gateway._model_set_catalog_entry(model_set, {"first:latest", "second:latest"})["loaded"] is True


def test_catalog_refuses_stale_admitted_current_route(monkeypatch):
    from fastapi import HTTPException
    from server import gateway

    entry = {"group": "admitted", "route": "farm/current:stale", "available": True, "reason": None}
    monkeypatch.setattr(gateway, "_resolve", lambda _route: (_ for _ in ()).throw(
        HTTPException(503, "current profile is stale")))

    checked = gateway._checked_catalog_entry(entry)
    assert checked["available"] is False
    assert checked["reason"] == "gateway_refused_503"


def test_catalog_refuses_broken_recipe_dispatch(monkeypatch):
    from server import gateway
    from farm.bench import runner

    entry = {"group": "winning_recipes", "route": "farm/arm:broken", "available": True, "reason": None}
    monkeypatch.setattr(gateway, "_resolve", lambda _route: ("broken", {}))
    monkeypatch.setattr(runner, "resolve_recipe", lambda _arm: (_ for _ in ()).throw(RuntimeError("broken")))

    checked = gateway._checked_catalog_entry(entry)
    assert checked["available"] is False
    assert checked["reason"] == "recipe_dispatch_failed_RuntimeError"


def test_catalog_keeps_current_direct_arm_available_without_recipe_dispatch(monkeypatch):
    from server import gateway
    from farm.bench import runner

    entry = {"group": "admitted", "route": "farm/current:valid", "available": True, "reason": None}
    monkeypatch.setattr(gateway, "_resolve", lambda _route: ("direct::exact-tag", {}))
    called = []
    monkeypatch.setattr(runner, "resolve_recipe", lambda _arm: called.append(_arm))

    checked = gateway._checked_catalog_entry(entry)
    assert checked["available"] is True
    assert called == []


def test_gateway_catalog_projects_primary_before_manual_choices(monkeypatch):
    from farm import runtime
    from server import gateway, ollama_catalog

    monkeypatch.setattr(runtime, "loaded_models", lambda: [])
    monkeypatch.setattr(ollama_catalog, "model_by_id", lambda _tag: {"vision": False})
    entries = gateway._desktop_catalog()

    assert [item["number"] for item in entries] == list(range(1, 13))
    assert len(entries) == 12
    assert [item["group"] for item in entries[:5]] == ["primary"] * 5
    assert [item["group"] for item in entries[5:]] == ["experimental"] * 7
    assert all(item["manual_only"] is False for item in entries[:5])
    assert all(item["manual_only"] is True for item in entries[5:])
    by_number = {item["number"]: item for item in entries}
    for number in (6, 7, 8, 9, 10, 11, 12):
        entry = by_number[number]
        assert entry["available"] is True
        assert entry["resolver_valid"] is True
    assert by_number[6]["status"] == "manual_measured_quality_alternative"
    assert by_number[7]["status"] == "manual_experimental"
    assert by_number[8]["status"] == "manual_experimental"
    assert by_number[8]["route"] == "farm/experimental:business_crew"
    assert by_number[9]["available"] is True
    assert by_number[10]["available"] is True
    assert by_number[11]["available"] is True
    assert by_number[12]["available"] is True
    assert by_number[12]["route"] == "farm/experimental:qwen35_dual9b"


def test_curated_catalog_loaded_requires_every_recipe_component(monkeypatch):
    from farm import runtime
    from server import gateway, ollama_catalog

    monkeypatch.setattr(runtime, "loaded_models", lambda: [{
        "name": "qwen3.5:4b", "context_length": 16384,
    }])
    monkeypatch.setattr(ollama_catalog, "model_by_id", lambda _tag: {"vision": False})
    entries = gateway._desktop_catalog()

    assert next(item for item in entries if item["number"] == 3)["loaded"] is True
    assert next(item for item in entries if item["number"] == 4)["loaded"] is False


@pytest.mark.parametrize("loaded", [
    {"name": "qwen3.5:4b"},
    {"name": "qwen3.5:4b", "context_length": 8192},
])
def test_curated_catalog_loaded_requires_matching_recipe_context(monkeypatch, loaded):
    from farm import runtime
    from server import gateway, ollama_catalog

    monkeypatch.setattr(runtime, "loaded_models", lambda: [loaded])
    monkeypatch.setattr(ollama_catalog, "model_by_id", lambda _tag: {"vision": False})

    entries = gateway._desktop_catalog()

    assert next(item for item in entries if item["number"] == 3)["loaded"] is False
