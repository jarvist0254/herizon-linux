"""Runtime-reported direct-model catalog; capability claims are never inferred."""
from __future__ import annotations

import json
import urllib.request
from typing import Any

from farm import config


def catalog_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    catalog = []
    for raw in payload.get("models", []):
        if not isinstance(raw, dict) or not raw.get("name"):
            continue
        capabilities = sorted({str(item) for item in raw.get("capabilities", []) if item})
        details = raw.get("details") if isinstance(raw.get("details"), dict) else {}
        catalog.append({
            "id": str(raw["name"]),
            "parameter_size": str(details.get("parameter_size") or "unknown"),
            "capabilities": capabilities,
            "vision": "vision" in capabilities,
        })
    return sorted(catalog, key=lambda item: item["id"].lower())


def installed_models(timeout_s: float = 3.0) -> list[dict[str, Any]]:
    """Read the local daemon catalog; an unavailable daemon has no selectable direct models."""
    url = f"http://{config.OLLAMA_HOST}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return []
    return catalog_from_payload(payload if isinstance(payload, dict) else {})


def model_by_id(model_id: str) -> dict[str, Any] | None:
    return next((item for item in installed_models() if item["id"] == model_id), None)


def desktop_direct_catalog(payload: dict[str, Any], loaded_tags: set[str] | None = None) -> list[dict[str, Any]]:
    """Project direct tags from daemon-advertised metadata only."""
    loaded_tags = loaded_tags or set()
    entries: list[dict[str, Any]] = []
    for raw in payload.get("models", []):
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"]:
            continue
        tag = raw["name"]
        advertised = raw.get("capabilities")
        capabilities = ({str(item) for item in advertised if isinstance(item, str)}
                        if isinstance(advertised, list) else None)
        entries.append({
            "group": "direct_manual",
            "route": "ollama:" + tag,
            "tag": tag,
            "display_name": tag,
            "context": None,
            "modalities": {"vision": (
                "unknown" if capabilities is None
                else "available" if "vision" in capabilities else "unavailable")},
            "tool_support": ("unknown" if capabilities is None
                             else "available" if "tools" in capabilities else "unavailable"),
            "measured_vram_mib": None,
            "status": "installed",
            "loaded": tag in loaded_tags,
            "available": True,
            "reason": None,
        })
    return sorted(entries, key=lambda item: item["tag"].lower())


def installed_desktop_catalog(loaded_tags: set[str] | None = None, timeout_s: float = 3.0) -> list[dict[str, Any]]:
    """Return direct desktop entries only when the daemon reports concrete tags."""
    url = f"http://{config.OLLAMA_HOST}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return []
    return desktop_direct_catalog(payload if isinstance(payload, dict) else {}, loaded_tags)
