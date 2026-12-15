#!/usr/bin/env python3
"""Run a fresh, matched 16K quality comparison for the usable Qwen 27B models."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from farm.bench.current_tournament import (  # noqa: E402
    CURRENT_CONFIG_ENV, build_tournament_config, register_current_arms,
)
from farm.bench.model_intake import write_manifest  # noqa: E402

RUN_ID = "postfinal-qwen27b-16k-v2-wsl"
CONTEXT = 16384
QWEN36_TAG = "hf.co/mradermacher/Qwen3.6-27B-A3B-CoderX-GGUF:Qwen3.6-27B-A3B-CoderX.Q3_K_S"
QWEN38_TAG = "hf.co/mradermacher/Qwen3.8-27B-GGUF:Qwen3.8-27B.Q2_K"


def comparison_documents() -> tuple[dict, dict]:
    """Return independent, resident-measured inputs for the two-arm comparison."""
    candidates = {
        "qwen36_q3": {
            "source_id": "mradermacher/Qwen3.6-27B-A3B-CoderX-GGUF",
            "tag": QWEN36_TAG, "resident_admitted": True,
            "by_context": {"4096": {"static_vram_mib": 10675}, "16384": {"static_vram_mib": 11170}},
        },
        "qwen38_q2": {
            "source_id": "mradermacher/Qwen3.8-27B-GGUF Q2_K post-final qualification",
            "tag": QWEN38_TAG, "resident_admitted": True,
            "by_context": {"4096": {"static_vram_mib": 10909}, "16384": {"static_vram_mib": 13214}},
        },
    }
    profiles = {"selection_manifest_hash": RUN_ID, "profiles": [
        {"id": "qwen36-q3-16k", "kind": "single", "residency": "single", "context": CONTEXT,
         "peak_mib": 11170, "budget_mib": 13700, "status": "ready", "slots": {"worker": "qwen36_q3"}},
        {"id": "qwen38-q2-16k", "kind": "single", "residency": "single", "context": CONTEXT,
         "peak_mib": 13214, "budget_mib": 13700, "status": "ready", "slots": {"worker": "qwen38_q2"}},
    ]}
    return profiles, {"selection_manifest_hash": RUN_ID, "candidates": candidates}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "results" / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl.jsonl")
    parser.add_argument("--config-output", type=Path, default=ROOT / "results" / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json")
    parser.add_argument("--tasks", default="all")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.out.exists() and not args.dry_run:
        raise SystemExit(f"refusing to append to existing comparison rows: {args.out}")
    profiles, footprints = comparison_documents()
    payload = build_tournament_config(profiles, footprints, output=args.out)
    write_manifest(args.config_output, payload)
    os.environ[CURRENT_CONFIG_ENV] = str(args.config_output.resolve())
    register_current_arms(payload)
    from farm.bench import runner
    for profile in payload["profiles"]:
        argv = ["--arms", "current::" + profile["id"], "--tasks", args.tasks, "--repeats", "1",
                "--contexts", str(CONTEXT), "--vram-state", "dirty", "--out", str(args.out)]
        if args.dry_run:
            argv.append("--dry-run")
        if runner.main(argv):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
