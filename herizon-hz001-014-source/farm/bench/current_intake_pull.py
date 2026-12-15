"""Receipt-gated Ollama acquisition for the current Hugging Face intake."""
from __future__ import annotations

import json
from pathlib import Path


def load_intake(path: Path, *, required_tier: str | None = None) -> dict:
    """Load an intake receipt and reject a license-policy tier mismatch."""
    manifest = json.loads(path.read_text(encoding="utf-8"))
    actual_tier = manifest.get("policy_tier")
    if required_tier and actual_tier != required_tier:
        raise ValueError(f"expected {required_tier} intake manifest, got {actual_tier or 'legacy'}")
    return manifest


def _preferred_gguf(files: list[str]) -> str:
    priorities = ("q4_k_m", "q4_k_s", "q4_", "iq4", "q5_", "q6_", "q8_")
    ordered = sorted(files)
    for priority in priorities:
        match = next((name for name in ordered if priority in name.lower()), None)
        if match:
            return match
    return ordered[0]


def render_pull_plan(manifest: dict) -> list[dict]:
    """Render only manifest-admitted GGUF pulls, with a stable preferred quant."""
    plan: list[dict] = []
    for record in sorted(manifest.get("admitted") or [], key=lambda item: item["repo_id"]):
        repo_id = record["repo_id"]
        gguf_file = _preferred_gguf(list(record["gguf_files"]))
        stem = gguf_file.rsplit(".", 1)[0]
        plan.append({
            "manifest_id": repo_id,
            "gguf_file": gguf_file,
            "tag": f"hf.co/{repo_id}:{stem}",
        })
    return plan


def execute_pull_plan(plan: list[dict], *, tag_index, pull, probe, runner_active) -> dict:
    """Pull a plan serially and require daemon evidence after every item."""
    outcomes: list[dict] = []
    for item in plan:
        outcome = {
            **item,
            "status": "failed",
            "byte_count": None,
            "digest": None,
            "runtime_probe": None,
            "failure_class": None,
        }
        if runner_active():
            outcome["failure_class"] = "runner_active"
            outcomes.append(outcome)
            continue
        try:
            if item["tag"] not in tag_index():
                pull(item["tag"])
            daemon_tag = tag_index().get(item["tag"])
            if daemon_tag is None:
                outcome["failure_class"] = "missing_after_pull"
                outcomes.append(outcome)
                continue
            outcome["byte_count"] = daemon_tag.get("size")
            outcome["digest"] = daemon_tag.get("digest")
            outcome["runtime_probe"] = probe(item["tag"])
            if outcome["runtime_probe"].get("status") != "ok":
                outcome["failure_class"] = "runtime_probe_failed"
            else:
                outcome["status"] = "ready"
        except Exception as error:  # noqa: BLE001
            outcome["failure_class"] = f"{type(error).__name__}: {error}"
        outcomes.append(outcome)
    return {"outcomes": outcomes}
