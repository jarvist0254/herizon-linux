#!/usr/bin/env python3
"""Validate a completed final tournament and select a quality-first winner."""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


SELECTION_ORDER = [
    "successes_desc", "partial_sum_desc", "timeouts_asc", "wall_s_sum_asc",
    "vram_peak_mib_mean_asc", "profile_id_asc",
]


def _profile_maps(profiles: dict, config: dict) -> tuple[dict[str, dict], dict[str, str]]:
    by_id = {item["id"]: item for item in profiles.get("profiles", [])}
    arm_to_profile = {item["id"]: item["profile_id"] for item in config.get("arms", [])}
    return by_id, arm_to_profile


def validate_rows(rows: list[dict], profiles: dict, config: dict, task_ids: list[str]) -> None:
    """Refuse any result that is not one clean final Cartesian experiment."""
    profile_by_id, arm_to_profile = _profile_maps(profiles, config)
    ready = {item["id"] for item in profiles.get("profiles", []) if item.get("status") == "ready"}
    expected_arms = {arm for arm, profile in arm_to_profile.items() if profile in ready}
    if profiles.get("selection_manifest_hash") != config.get("selection_manifest_hash"):
        raise ValueError("profile and config manifest mismatch")
    if not rows:
        raise ValueError("no final tournament rows")
    manifests = {row.get("selection_manifest_hash") for row in rows}
    if manifests != {profiles.get("selection_manifest_hash")}:
        raise ValueError("mixed or incorrect selection manifest")
    harnesses = {row.get("harness_git_sha_or_hash") for row in rows}
    if len(harnesses) != 1 or None in harnesses:
        raise ValueError("mixed or missing harness hash")
    bad = [row for row in rows if row.get("status") != "done"]
    if bad:
        raise ValueError(f"non-done final rows: {len(bad)}")
    bad = [row for row in rows if row.get("ctx_outcome") == "OFFLOAD_SILENT" or row.get("vram_shared")]
    if bad:
        raise ValueError(f"context/residency gate failed: {len(bad)}")
    seen = {(row.get("arm"), row.get("task"), row.get("repeat"), row.get("num_ctx"),
             row.get("vram_state")) for row in rows}
    expected = {(arm, task, 1, profile_by_id[profile]["context"], "dirty")
                for arm, profile in arm_to_profile.items() if profile in ready for task in task_ids}
    if seen != expected:
        raise ValueError(f"coverage mismatch: expected {len(expected)}, observed {len(seen)}")


def _summary(profile_id: str, rows: list[dict], tiers: list[str]) -> dict:
    successes = sum(bool(row.get("success")) for row in rows)
    partial_sum = sum(float(row.get("partial") or 0.0) for row in rows)
    timeouts = sum(bool((row.get("notes") or {}).get("timeout")) for row in rows)
    wall_sum = sum(float(row.get("wall_s") or 0.0) for row in rows)
    vram = [float(row["vram_peak_mib"]) for row in rows if row.get("vram_peak_mib") is not None]
    return {
        "profile_id": profile_id,
        "policy_tiers": tiers,
        "cells": len(rows),
        "successes": successes,
        "success_rate": successes / len(rows) if rows else None,
        "partial_sum": round(partial_sum, 6),
        "timeouts": timeouts,
        "wall_s_sum": round(wall_sum, 6),
        "vram_peak_mib_mean": round(sum(vram) / len(vram), 6) if vram else None,
    }


def _key(item: dict) -> tuple:
    return (-item["successes"], -item["partial_sum"], item["timeouts"], item["wall_s_sum"],
            item["vram_peak_mib_mean"] if item["vram_peak_mib_mean"] is not None else float("inf"),
            item["profile_id"])


def select_winners(rows: list[dict], profiles: dict, config: dict) -> dict:
    """Choose quality first, then partial credit, reliability, time, and VRAM."""
    profile_by_id, arm_to_profile = _profile_maps(profiles, config)
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        grouped[arm_to_profile[row["arm"]]].append(row)
    candidates = []
    ineligible = []
    for profile_id, candidate_rows in grouped.items():
        outcomes = sorted({str(row.get("ctx_outcome")) for row in candidate_rows if row.get("ctx_outcome") != "OK"})
        if outcomes:
            ineligible.append({
                "profile_id": profile_id,
                "reason": "non_ok_context_outcomes:" + ",".join(outcomes),
            })
            continue
        tiers = sorted(set((profile_by_id[profile_id].get("slot_policy_tiers") or {}).values()))
        candidates.append(_summary(profile_id, candidate_rows, tiers))
    candidates.sort(key=_key)
    if not candidates:
        raise ValueError("no final profile completed without a context outcome")
    commercial = [candidate for candidate in candidates if candidate["policy_tiers"] == ["commercial"]]
    if not commercial:
        raise ValueError("no commercial-only final profile")
    return {
        "selection_order": SELECTION_ORDER,
        "overall": candidates[0],
        "commercial_alternative": commercial[0],
        "ranked_profiles": candidates,
        "ineligible_profiles": ineligible,
    }


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def render_markdown(result: dict) -> str:
    overall = result["overall"]
    commercial = result["commercial_alternative"]
    return "\n".join([
        "# Local AI Farm final recipe selection", "",
        "Selection is quality-first: successes, then partial credit, then fewer timeouts, lower wall time, and lower VRAM.", "",
        f"- Overall: `{overall['profile_id']}` ({', '.join(overall['policy_tiers'])}) — {overall['successes']}/{overall['cells']} successes",
        f"- Commercial alternative: `{commercial['profile_id']}` — {commercial['successes']}/{commercial['cells']} successes", "",
        "| profile | tiers | successes | partial | timeouts | total wall s | mean peak MiB |",
        "|---|---|---:|---:|---:|---:|---:|",
        *[f"| `{item['profile_id']}` | {', '.join(item['policy_tiers'])} | {item['successes']}/{item['cells']} | {item['partial_sum']:.3f} | {item['timeouts']} | {item['wall_s_sum']:.3f} | {item['vram_peak_mib_mean']:.1f} |" for item in result["ranked_profiles"]],
        "",
    ])


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=Path, default=root / "results" / "final_model_tournament.jsonl")
    parser.add_argument("--profiles", type=Path, default=root / "results" / "final_recipe_profiles.json")
    parser.add_argument("--config", type=Path, default=root / "results" / "final_model_tournament_config.json")
    parser.add_argument("--output", type=Path, default=root / "results" / "final_recipe_selection.json")
    parser.add_argument("--markdown-output", type=Path, default=root / "results" / "FINAL_RECIPE_SELECTION.md")
    parser.add_argument("--desktop-output", type=Path)
    args = parser.parse_args()
    from farm.bench import tasks

    rows = _read_jsonl(args.rows)
    profiles = json.loads(args.profiles.read_text(encoding="utf-8"))
    config = json.loads(args.config.read_text(encoding="utf-8"))
    task_ids = [task.id for task in tasks.TASKS]
    validate_rows(rows, profiles, config, task_ids)
    result = select_winners(rows, profiles, config)
    result.update({
        "selection_manifest_hash": profiles["selection_manifest_hash"],
        "harness_git_sha_or_hash": rows[0]["harness_git_sha_or_hash"],
        "row_count": len(rows),
    })
    markdown = render_markdown(result)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    args.markdown_output.write_text(markdown, encoding="utf-8")
    if args.desktop_output:
        args.desktop_output.write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
