#!/usr/bin/env python3
"""Measure current large candidates and mint a fresh absolute tournament manifest.

This script refuses to touch Ollama while a current tournament is live.  Its
outputs bind the fresh 27B/35B commercial receipts and a separately evidenced
real-34B research receipt into their respective sources.  A caller must run a
fresh combined tournament against the emitted profiles; no historical rows are
reused.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from farm import config
from farm.bench.current_intake_pull import execute_pull_plan
from farm.bench.current_model_admission import WORKING_LIMIT_MIB
from farm.bench.current_model_measurement import build_current_footprints
from farm.bench.current_profiles import build_combined_footprints, build_combined_profiles
from farm.bench.measure_models import measure, unload_all
from farm.bench.model_intake import (
    ALLOWED_LICENSES,
    RESEARCH_LICENSES,
    HuggingFaceHub,
    build_manifest,
    write_manifest,
)
from scripts.pull_current_intake import probe, pull, tag_index


LARGE_CANDIDATES = (
    {
        "repo_id": "peculiar-ragdoll/Tiel-Coder-35B-A3B-GGUF",
        "gguf_file": "Tiel-Coder-35B-A3B-UD-Q2_K_XL.gguf",
        "size_class": "35B",
        "role": "coding",
    },
    {
        "repo_id": "mradermacher/Qwen3.6-27B-A3B-CoderX-GGUF",
        "gguf_file": "Qwen3.6-27B-A3B-CoderX.Q3_K_S.gguf",
        "size_class": "27B",
        "role": "coding",
    },
    {
        "repo_id": "mradermacher/Qwen3.8-27B-GGUF",
        "gguf_file": "Qwen3.8-27B.Q3_K_S.gguf",
        # Authenticated resolve-header measurement, 2026-09-01. This leaves
        # room for the mandatory 16K working-residency probe.
        "published_gguf_bytes": 12_256_536_288,
        "size_class": "27B",
        "role": "coding",
    },
    {
        "repo_id": "Terathox-Coder/Qwen3.8-27B-MTP-GGUF",
        "gguf_file": "Qwen3.8-27B-Q4_K_M-MTP.gguf",
        # Authenticated resolve-header measurement, 2026-09-01. This exceeds
        # the 13.7-GiB fully-resident 16K working budget before KV cache.
        "published_gguf_bytes": 16_810_714_432,
        "size_class": "27B",
        "role": "coding",
    },
)
RESEARCH_LARGE_CANDIDATES = (
    {
        "repo_id": "mradermacher/Mistral-Devstral-2507-CODER-Brainstorm20x-34B-i1-GGUF",
        "gguf_file": "Mistral-Devstral-2507-CODER-Brainstorm20x-34B.i1-Q2_K_S.gguf",
        "size_class": "34B",
        "role": "coding",
    },
)
MEASUREMENT_CONTEXTS = (4096, 8192, 16384)
WORKING_LIMIT_BYTES = WORKING_LIMIT_MIB * 1024 * 1024


def large_measurement_candidates() -> tuple[dict, ...]:
    """Return every declared large candidate that the absolute phase must measure."""
    return LARGE_CANDIDATES + RESEARCH_LARGE_CANDIDATES


def _json_hash(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def build_large_selection_from_details(details: list[dict], *, now: datetime) -> dict:
    """Gate the declared large candidates on the normal fresh commercial intake policy."""
    receipt = build_manifest(details, now, tier="commercial")
    records = {record["repo_id"]: record for record in receipt["candidates"]}
    admitted: list[dict] = []
    excluded: list[dict] = []
    for candidate in LARGE_CANDIDATES:
        record = records.get(candidate["repo_id"])
        entry = dict(candidate)
        if record is None:
            excluded.append(entry | {"reason": "missing_hub_detail"})
            continue
        entry |= {
            "created_at": record.get("created_at"),
            "license_id": record.get("license_id"),
        }
        if int(candidate.get("published_gguf_bytes") or 0) > WORKING_LIMIT_BYTES:
            excluded.append(entry | {"reason": "published_gguf_exceeds_13700_mib_working_budget"})
        elif record.get("verdict") != "admit":
            excluded.append(entry | {"reason": record.get("reason")})
        elif candidate["gguf_file"] not in (record.get("gguf_files") or []):
            excluded.append(entry | {"reason": "selected_gguf_not_advertised"})
        else:
            admitted.append(entry)
    binding = {
        "policy_tier": "commercial",
        "window_start": receipt["window_start"],
        "admitted": admitted,
        "excluded": excluded,
    }
    return {
        "schema_version": 2,
        "policy_tier": "commercial",
        "selection_manifest_hash": _json_hash(binding),
        "generated_at": receipt["generated_at"],
        "window_start": receipt["window_start"],
        "admitted": admitted,
        "excluded": excluded,
    }


def build_research_large_selection_from_details(details: list[dict], *, now: datetime) -> dict:
    """Retain a separately declared real-34B GGUF for the expanded research tier.

    Commercial evidence remains subject to the 90-day policy above.  Research
    measures this historical candidate explicitly so its age cannot be confused
    with a commercial admission.
    """
    records = {str(detail.get("id") or detail.get("modelId") or ""): detail for detail in details}
    admitted: list[dict] = []
    excluded: list[dict] = []
    allowed_licenses = ALLOWED_LICENSES | RESEARCH_LICENSES
    for candidate in RESEARCH_LARGE_CANDIDATES:
        detail = records.get(candidate["repo_id"])
        entry = dict(candidate)
        if detail is None:
            excluded.append(entry | {"reason": "missing_hub_detail"})
            continue
        card_data = detail.get("cardData") or {}
        license_id = card_data.get("license")
        if not isinstance(license_id, str) or not license_id.strip():
            license_id = next((tag.split(":", 1)[1] for tag in detail.get("tags") or []
                               if isinstance(tag, str) and tag.startswith("license:")), None)
        license_id = license_id.strip().lower() if isinstance(license_id, str) else None
        entry |= {"created_at": detail.get("createdAt"), "license_id": license_id}
        gguf_files = {
            sibling.get("rfilename") for sibling in detail.get("siblings") or []
            if isinstance(sibling, dict) and isinstance(sibling.get("rfilename"), str)
            and sibling["rfilename"].lower().endswith(".gguf")
        }
        if license_id not in allowed_licenses:
            excluded.append(entry | {"reason": "license_not_research_eligible"})
        elif candidate["gguf_file"] not in gguf_files:
            excluded.append(entry | {"reason": "selected_gguf_not_advertised"})
        else:
            admitted.append(entry)
    binding = {
        "policy_tier": "research",
        "freshness_policy": "research_historical_allowed",
        "admitted": admitted,
        "excluded": excluded,
    }
    return {
        "schema_version": 1,
        "policy_tier": "research",
        "freshness_policy": "research_historical_allowed",
        "selection_manifest_hash": _json_hash(binding),
        "generated_at": now.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "admitted": admitted,
        "excluded": excluded,
    }
def configure_hub_token(dotenv: Path = Path("/mnt/e/.env")) -> bool:
    """Load only the approved Hugging Face token into this process when needed."""
    if os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN"):
        return True
    try:
        lines = dotenv.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        if key.strip() not in {"HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"}:
            continue
        value = value.strip().strip('"').strip("'")
        if value:
            os.environ[key.strip()] = value
            return True
    return False


def collect_large_selection(*, now: datetime | None = None,
                            fetch_detail=None) -> dict:
    """Fetch the declared candidates once and retain both admissions and exclusions."""
    now = now or datetime.now(timezone.utc)
    if fetch_detail is None:
        configure_hub_token()
        fetch_detail = HuggingFaceHub().fetch_detail
    details = [fetch_detail(candidate["repo_id"]) for candidate in LARGE_CANDIDATES]
    return build_large_selection_from_details(details, now=now)


def collect_research_large_selection(*, now: datetime | None = None,
                                     fetch_detail=None) -> dict:
    """Fetch fresh Hub detail for the separately declared real-34B research candidate."""
    now = now or datetime.now(timezone.utc)
    if fetch_detail is None:
        configure_hub_token()
        fetch_detail = HuggingFaceHub().fetch_detail
    details = [fetch_detail(candidate["repo_id"]) for candidate in RESEARCH_LARGE_CANDIDATES]
    return build_research_large_selection_from_details(details, now=now)


def build_absolute_commercial_source(base_selection: dict, base_footprints: dict,
                                     large_selection: dict, large_footprints: dict) -> tuple[dict, dict]:
    """Merge disjoint commercial receipts under one new immutable source identity."""
    base_admitted = list(base_selection.get("admitted") or [])
    large_admitted = list(large_selection.get("admitted") or [])
    admitted = base_admitted + large_admitted
    ids = [entry["repo_id"] for entry in admitted]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate commercial candidate across base and large receipts")
    candidates = {
        **(base_footprints.get("candidates") or {}),
        **(large_footprints.get("candidates") or {}),
    }
    if set(candidates) != set(ids):
        missing = sorted(set(ids) - set(candidates))
        extra = sorted(set(candidates) - set(ids))
        raise ValueError(f"commercial receipt candidate mismatch: missing={missing}, extra={extra}")
    inputs = [
        {"source": "base", "selection": base_selection.get("selection_manifest_hash"),
         "footprints": base_footprints.get("selection_manifest_hash")},
        {"source": "large", "selection": large_selection.get("selection_manifest_hash"),
         "footprints": large_footprints.get("selection_manifest_hash")},
    ]
    manifest_hash = _json_hash(inputs)
    selection = {
        "schema_version": 1,
        "policy_tier": "commercial",
        "input_manifest_hashes": inputs,
        "selection_manifest_hash": manifest_hash,
        "admitted": admitted,
    }
    footprints = {
        "schema_version": 1,
        "input_manifest_hashes": inputs,
        "selection_manifest_hash": manifest_hash,
        "candidates": candidates,
    }
    return selection, footprints


def build_absolute_research_source(base_selection: dict, base_footprints: dict,
                                   large_selection: dict, large_footprints: dict) -> tuple[dict, dict]:
    """Merge the measured real-34B receipt into the existing research source."""
    base_admitted = list(base_selection.get("admitted") or [])
    large_admitted = list(large_selection.get("admitted") or [])
    admitted = base_admitted + large_admitted
    ids = [entry["repo_id"] for entry in admitted]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate research candidate across base and large receipts")
    candidates = {
        **(base_footprints.get("candidates") or {}),
        **(large_footprints.get("candidates") or {}),
    }
    if set(candidates) != set(ids):
        missing = sorted(set(ids) - set(candidates))
        extra = sorted(set(candidates) - set(ids))
        raise ValueError(f"research receipt candidate mismatch: missing={missing}, extra={extra}")
    inputs = [
        {"source": "base", "selection": base_selection.get("selection_manifest_hash"),
         "footprints": base_footprints.get("selection_manifest_hash")},
        {"source": "large", "selection": large_selection.get("selection_manifest_hash"),
         "footprints": large_footprints.get("selection_manifest_hash")},
    ]
    manifest_hash = _json_hash(inputs)
    selection = {
        "schema_version": 1,
        "policy_tier": "research",
        "input_manifest_hashes": inputs,
        "selection_manifest_hash": manifest_hash,
        "admitted": admitted,
    }
    footprints = {
        "schema_version": 1,
        "input_manifest_hashes": inputs,
        "selection_manifest_hash": manifest_hash,
        "candidates": candidates,
    }
    return selection, footprints


def runner_active() -> bool:
    command = subprocess.run(
        ["ps", "-eo", "args="], capture_output=True, text=True, check=False, timeout=15,
    ).stdout
    return any("run_current_model_tournament.py" in line for line in command.splitlines())


def _plan(candidates: tuple[dict, ...]) -> list[dict]:
    return [{
        "manifest_id": candidate["repo_id"],
        "gguf_file": candidate["gguf_file"],
        "tag": f"hf.co/{candidate['repo_id']}:{candidate['gguf_file'].rsplit('.', 1)[0]}",
    } for candidate in candidates]


def _install_specs(pull_receipt: dict, candidates: tuple[dict, ...]) -> None:
    outcomes = {item["manifest_id"]: item for item in pull_receipt["outcomes"]}
    for candidate in candidates:
        outcome = outcomes[candidate["repo_id"]]
        config.MODELS[candidate["repo_id"]] = config.ModelSpec(
            key=candidate["repo_id"], tag=outcome["tag"], tier="large", params_b=0.0,
            weights_mib=max(1, int((outcome.get("byte_count") or 0) // 1048576)),
            ctx_default=4096, tools=False, notes="Absolute large-model measurement spec.",
        )


def measure_large_candidates(selection: dict, *, candidates: tuple[dict, ...], policy_tier: str,
                             pull_output: Path, footprint_output: Path, raw_output: Path) -> dict:
    """Pull, probe, and measure only one tier's admitted large candidates."""
    if runner_active():
        raise RuntimeError("refusing large-model measurement while a tournament runner is active")
    admitted_ids = {entry["repo_id"] for entry in selection.get("admitted") or []}
    admitted_candidates = tuple(candidate for candidate in candidates
                                if candidate["repo_id"] in admitted_ids)
    receipt = execute_pull_plan(_plan(admitted_candidates), tag_index=tag_index, pull=pull, probe=probe,
                                runner_active=runner_active)
    receipt["manifest_hash"] = selection["selection_manifest_hash"]
    receipt["policy_tier"] = policy_tier
    receipt["generated_at_epoch"] = int(time.time())
    write_manifest(pull_output, receipt)
    _install_specs(receipt, admitted_candidates)
    observations: list[dict] = []
    raw_output.parent.mkdir(parents=True, exist_ok=True)
    for item in receipt["outcomes"]:
        if item.get("status") != "ready" or (item.get("runtime_probe") or {}).get("status") != "ok":
            continue
        baseline_tok_s = None
        baseline_static = None
        for context in MEASUREMENT_CONTEXTS:
            observation = measure(item["manifest_id"], context,
                                  baseline_tok_s=baseline_tok_s,
                                  baseline_static=baseline_static)
            data = asdict(observation)
            observations.append(data)
            with raw_output.open("a", encoding="utf-8") as raw_file:
                raw_file.write(json.dumps(data, sort_keys=True) + "\n")
            if baseline_tok_s is None:
                baseline_tok_s = observation.gen_tok_s
                baseline_static = observation.static_vram_mib
        unload_all()
    footprints = build_current_footprints(receipt, observations)
    write_manifest(footprint_output, footprints)
    return footprints


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-selection", type=Path,
                        default=ROOT / "results" / "current_model_selection.json")
    parser.add_argument("--base-footprints", type=Path,
                        default=ROOT / "results" / "current_model_footprints.json")
    parser.add_argument("--research-selection", type=Path,
                        default=ROOT / "results" / "research_model_selection.json")
    parser.add_argument("--research-footprints", type=Path,
                        default=ROOT / "results" / "research_model_footprints.json")
    parser.add_argument("--large-selection-output", type=Path,
                        default=ROOT / "results" / "absolute_large_model_selection.json")
    parser.add_argument("--pull-output", type=Path,
                        default=ROOT / "results" / "absolute_large_model_pull_receipt.json")
    parser.add_argument("--large-footprints-output", type=Path,
                        default=ROOT / "results" / "absolute_large_model_footprints.json")
    parser.add_argument("--raw-output", type=Path,
                        default=ROOT / "results" / "absolute_large_model_footprints_raw.jsonl")
    parser.add_argument("--research-large-selection-output", type=Path,
                        default=ROOT / "results" / "absolute_research_34b_selection.json")
    parser.add_argument("--research-large-pull-output", type=Path,
                        default=ROOT / "results" / "absolute_research_34b_pull_receipt.json")
    parser.add_argument("--research-large-footprints-output", type=Path,
                        default=ROOT / "results" / "absolute_research_34b_footprints.json")
    parser.add_argument("--research-raw-output", type=Path,
                        default=ROOT / "results" / "absolute_research_34b_footprints_raw.jsonl")
    parser.add_argument("--commercial-selection-output", type=Path,
                        default=ROOT / "results" / "absolute_commercial_model_selection.json")
    parser.add_argument("--commercial-footprints-output", type=Path,
                        default=ROOT / "results" / "absolute_commercial_model_footprints.json")
    parser.add_argument("--profiles-output", type=Path,
                        default=ROOT / "results" / "absolute_recipe_profiles.json")
    parser.add_argument("--footprints-output", type=Path,
                        default=ROOT / "results" / "absolute_model_footprints.json")
    args = parser.parse_args()
    if runner_active():
        print("refusing absolute large-model stage while a tournament runner is active", file=sys.stderr)
        return 2
    large_selection = collect_large_selection()
    write_manifest(args.large_selection_output, large_selection)
    research_large_selection = collect_research_large_selection()
    write_manifest(args.research_large_selection_output, research_large_selection)
    large_footprints = measure_large_candidates(
        large_selection, candidates=LARGE_CANDIDATES, policy_tier="commercial",
        pull_output=args.pull_output, footprint_output=args.large_footprints_output,
        raw_output=args.raw_output,
    )
    research_large_footprints = measure_large_candidates(
        research_large_selection, candidates=RESEARCH_LARGE_CANDIDATES, policy_tier="research",
        pull_output=args.research_large_pull_output,
        footprint_output=args.research_large_footprints_output,
        raw_output=args.research_raw_output,
    )
    base_selection = json.loads(args.base_selection.read_text(encoding="utf-8"))
    base_footprints = json.loads(args.base_footprints.read_text(encoding="utf-8"))
    commercial_selection, commercial_footprints = build_absolute_commercial_source(
        base_selection, base_footprints, large_selection, large_footprints,
    )
    write_manifest(args.commercial_selection_output, commercial_selection)
    write_manifest(args.commercial_footprints_output, commercial_footprints)
    research_selection = json.loads(args.research_selection.read_text(encoding="utf-8"))
    research_footprints = json.loads(args.research_footprints.read_text(encoding="utf-8"))
    research_selection, research_footprints = build_absolute_research_source(
        research_selection, research_footprints,
        research_large_selection, research_large_footprints,
    )
    profiles = build_combined_profiles([
        ("commercial", commercial_selection, commercial_footprints),
        ("research", research_selection, research_footprints),
    ])
    footprints = build_combined_footprints([
        ("commercial", commercial_footprints),
        ("research", research_footprints),
    ])
    write_manifest(args.profiles_output, profiles)
    write_manifest(args.footprints_output, footprints)
    print(json.dumps({
        "profiles_output": str(args.profiles_output),
        "footprints_output": str(args.footprints_output),
        "selection_manifest_hash": profiles["selection_manifest_hash"],
        "ready_profiles": sum(item.get("status") == "ready" for item in profiles["profiles"]),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
