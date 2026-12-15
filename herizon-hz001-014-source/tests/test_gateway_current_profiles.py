"""Current tournament profiles are visible but callable only after final admission."""
from __future__ import annotations

import json

import pytest


def _write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def test_catalog_marks_only_manifest_matched_final_selection_as_admitted(tmp_path):
    """A missing or mismatched selection must never turn a measured profile into a live route."""
    from server.current_profiles import load_catalog

    _write_json(tmp_path / "absolute_recipe_profiles.json", {
        "selection_manifest_hash": "sha256:measured",
        "profiles": [
            {"id": "single::qwen36", "kind": "single", "status": "ready",
             "context": 16384, "residency": "single", "slots": {"worker": "qwen36"}},
            {"id": "parallel_3x4b", "kind": "3x4b", "status": "ready",
             "context": 32768, "residency": "concurrent", "slots": {"planner": "a"}},
        ],
    })
    _write_json(tmp_path / "absolute_recipe_selection.json", {
        "selection_manifest_hash": "sha256:measured",
        "overall": {"profile_id": "single::qwen36"},
        "commercial_alternative": {"profile_id": "parallel_3x4b"},
    })

    catalog = {item["id"]: item for item in load_catalog(tmp_path)}

    assert catalog["single::qwen36"]["admitted"] is True
    assert catalog["parallel_3x4b"]["admitted"] is True
    assert catalog["single::qwen36"]["route"] == "farm/current:single::qwen36"


def test_catalog_refuses_selection_with_wrong_manifest(tmp_path):
    """Changing the selection manifest is the production mutation this test catches."""
    from server.current_profiles import load_catalog

    _write_json(tmp_path / "absolute_recipe_profiles.json", {
        "selection_manifest_hash": "sha256:measured",
        "profiles": [{"id": "single::qwen36", "kind": "single", "status": "ready",
                      "context": 16384, "residency": "single", "slots": {}}],
    })
    _write_json(tmp_path / "absolute_recipe_selection.json", {
        "selection_manifest_hash": "sha256:other",
        "overall": {"profile_id": "single::qwen36"},
    })

    catalog = load_catalog(tmp_path)

    assert catalog[0]["admitted"] is False
    assert catalog[0]["route"] is None


def test_gateway_resolves_only_a_finally_admitted_current_profile(monkeypatch, tmp_path):
    """Removing the selection check would turn a typed URL into an unsafe live route."""
    from server import gateway

    _write_json(tmp_path / "absolute_recipe_profiles.json", {
        "selection_manifest_hash": "sha256:measured",
        "profiles": [{"id": "single::qwen36", "kind": "single", "status": "ready",
                      "context": 16384, "residency": "single", "slots": {"worker": "qwen36"}}],
    })
    _write_json(tmp_path / "absolute_recipe_selection.json", {
        "selection_manifest_hash": "sha256:measured",
        "overall": {"profile_id": "single::qwen36"},
    })
    _write_json(tmp_path / "absolute_model_tournament_config.json", {
        "selection_manifest_hash": "sha256:measured",
    })
    monkeypatch.setattr(gateway.config, "RESULTS_DIR", tmp_path)

    arm, metadata = gateway._resolve("farm/current:single::qwen36")

    assert arm == "current::single::qwen36"
    assert metadata["routed_by"] == "current_final_selection"


def test_gateway_refuses_an_unadmitted_current_profile(monkeypatch, tmp_path):
    """A profile can be measured and visible without becoming a dispatchable model."""
    from fastapi import HTTPException
    from server import gateway

    _write_json(tmp_path / "absolute_recipe_profiles.json", {
        "selection_manifest_hash": "sha256:measured",
        "profiles": [{"id": "single::qwen36", "kind": "single", "status": "ready",
                      "context": 16384, "residency": "single", "slots": {}}],
    })
    monkeypatch.setattr(gateway.config, "RESULTS_DIR", tmp_path)

    with pytest.raises(HTTPException) as exc:
        gateway._resolve("farm/current:single::qwen36")

    assert exc.value.status_code == 503
