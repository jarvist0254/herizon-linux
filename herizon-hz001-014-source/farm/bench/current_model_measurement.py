"""Fresh-only footprint receipt construction for the current model intake."""
from __future__ import annotations

from farm.bench.current_model_admission import resident_admission


def ready_measurement_plan(pull_receipt: dict) -> list[dict]:
    """Return only current candidates proven by both tag lookup and generation."""
    return [
        {"model_key": outcome["manifest_id"], "tag": outcome["tag"]}
        for outcome in pull_receipt.get("outcomes", [])
        if outcome.get("status") == "ready"
        and (outcome.get("runtime_probe") or {}).get("status") == "ok"
    ]


def build_current_footprints(pull_receipt: dict, observations: list[dict]) -> dict:
    """Join current daemon evidence with only observations from this measurement run."""
    observations_by_model: dict[str, dict[str, dict]] = {}
    for observation in observations:
        model_key = observation["model_key"]
        context = str(observation["num_ctx_requested"])
        observations_by_model.setdefault(model_key, {})[context] = {
            key: value for key, value in observation.items()
            if key not in {"model_key", "tag", "num_ctx_requested"}
        }

    candidates: dict[str, dict] = {}
    for outcome in pull_receipt.get("outcomes", []):
        model_key = outcome["manifest_id"]
        tag = outcome["tag"]
        if outcome.get("status") != "ready" or (outcome.get("runtime_probe") or {}).get("status") != "ok":
            candidates[model_key] = {
                "tag": tag,
                "acquisition_status": outcome.get("status", "failed"),
                "resident_admitted": False,
                "resident_reason": "acquisition_failed:" + (outcome.get("failure_class") or "runtime_probe_failed"),
            }
            continue

        by_context = observations_by_model.get(model_key, {})
        decision = resident_admission(by_context)
        candidates[model_key] = {
            "tag": tag,
            "byte_count": outcome.get("byte_count"),
            "digest": outcome.get("digest"),
            "acquisition_status": "ready",
            "by_context": by_context,
            **decision,
            "resident_reason": decision["reason"],
        }
        candidates[model_key].pop("reason")

    return {
        "schema_version": 1,
        "selection_manifest_hash": pull_receipt.get("manifest_hash"),
        "candidates": candidates,
    }
