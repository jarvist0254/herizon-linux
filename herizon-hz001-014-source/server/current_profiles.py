"""Expose measured current profiles without promoting unfinished candidates."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


PROFILES_NAME = "absolute_recipe_profiles.json"
SELECTION_NAME = "absolute_recipe_selection.json"
CONFIG_NAME = "absolute_model_tournament_config.json"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def admitted_profiles(results_dir: Path) -> set[str]:
    """Return finalizer-selected profiles only when both artifacts agree.

    The profile manifest is the authoritative roster. A selection file from a
    different run or a hand-edited malformed file admits nothing.
    """
    profiles_doc = _read_json(results_dir / PROFILES_NAME)
    selection_doc = _read_json(results_dir / SELECTION_NAME)
    if not profiles_doc or not selection_doc:
        return set()
    manifest = profiles_doc.get("selection_manifest_hash")
    if not manifest or selection_doc.get("selection_manifest_hash") != manifest:
        return set()
    known = {
        str(item.get("id")) for item in profiles_doc.get("profiles", [])
        if isinstance(item, dict) and item.get("status") == "ready" and item.get("id")
    }
    selected = set()
    for key in ("overall", "commercial_alternative"):
        result = selection_doc.get(key)
        if isinstance(result, dict) and result.get("profile_id") in known:
            selected.add(str(result["profile_id"]))
    return selected


def current_config_path(results_dir: Path) -> Path | None:
    """Return the dynamic-recipe config only when it matches the roster manifest."""
    profiles_doc = _read_json(results_dir / PROFILES_NAME)
    config_path = results_dir / CONFIG_NAME
    config_doc = _read_json(config_path)
    if not profiles_doc or not config_doc:
        return None
    if config_doc.get("selection_manifest_hash") != profiles_doc.get("selection_manifest_hash"):
        return None
    return config_path


def load_catalog(results_dir: Path) -> list[dict[str, Any]]:
    """Return serializable current profile metadata with an explicit admission bit."""
    profiles_doc = _read_json(results_dir / PROFILES_NAME)
    if not profiles_doc:
        return []
    admitted = admitted_profiles(results_dir)
    catalog = []
    for raw in profiles_doc.get("profiles", []):
        if not isinstance(raw, dict) or not raw.get("id"):
            continue
        profile_id = str(raw["id"])
        is_admitted = profile_id in admitted
        catalog.append({
            "id": profile_id,
            "kind": str(raw.get("kind") or "unknown"),
            "status": str(raw.get("status") or "unknown"),
            "context": raw.get("context"),
            "residency": raw.get("residency"),
            "slots": dict(raw.get("slots") or {}),
            "admitted": is_admitted,
            "route": f"farm/current:{profile_id}" if is_admitted else None,
        })
    return catalog
