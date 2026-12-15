#!/usr/bin/env python3
"""Finalize the matched Qwen 3.6 Q3 versus Qwen 3.8 Q2 comparison."""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path


def summarize(rows: list[dict]) -> dict:
    """Rank complete-row evidence quality-first, with deterministic tie-breaks."""
    by_arm: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        arm = row.get("arm")
        if isinstance(arm, str) and arm:
            by_arm[arm].append(row)
    arms: dict[str, dict] = {}
    for arm, entries in by_arm.items():
        count = len(entries)
        arms[arm] = {
            "rows": count,
            "exact_successes": sum(row.get("success") is True and row.get("ctx_outcome") == "OK"
                                   and float(row.get("partial") or 0) >= 1.0 for row in entries),
            "partial_score": round(sum(float(row.get("partial") or 0) for row in entries), 3),
            "ctx_non_ok": sum(row.get("ctx_outcome") != "OK" for row in entries),
            "mean_wall_s": round(sum(float(row.get("wall_s") or 0) for row in entries) / count, 3),
            "mean_peak_mib": round(sum(float(row.get("vram_peak_mib") or 0) for row in entries) / count, 3),
        }
    ranked = sorted(arms, key=lambda arm: (-arms[arm]["exact_successes"], -arms[arm]["partial_score"],
                                            arms[arm]["ctx_non_ok"], arms[arm]["mean_wall_s"],
                                            arms[arm]["mean_peak_mib"], arm))
    return {"arms": arms, "winner": {"arm": ranked[0], **arms[ranked[0]]} if ranked else None}


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=root / "results" / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl.jsonl")
    parser.add_argument("--output", type=Path, default=root / "results" / "qwen27b_16k_head_to_head_selection.json")
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.input.read_text(encoding="utf-8").splitlines() if line.strip()]
    result = summarize(rows)
    expected = {"current::qwen36-q3-16k", "current::qwen38-q2-16k"}
    if set(result["arms"]) != expected or any(result["arms"][arm]["rows"] != 30 for arm in expected):
        raise SystemExit("refusing to select: expected exactly 30 completed rows for each matched Qwen arm")
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
