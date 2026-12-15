#!/usr/bin/env python3
"""Measure only receipt-proven current-intake tags into a fresh footprint file."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from farm import config
from farm.bench.current_model_measurement import (
    build_current_footprints,
    ready_measurement_plan,
)
from farm.bench.measure_models import CONTEXTS, measure, unload_all
from farm.bench.model_intake import write_manifest


def runner_active() -> bool:
    command = subprocess.run(
        ["ps", "-eo", "args="], capture_output=True, text=True, check=False, timeout=15,
    ).stdout
    forbidden = ("full_grid.sh", "run_current_model_tournament", "farm.bench.runner")
    return any(marker in line for line in command.splitlines() for marker in forbidden)


def install_ephemeral_specs(plan: list[dict], pull_receipt: dict) -> None:
    """Register receipt tags in-memory only; legacy config/results remain untouched."""
    outcomes = {outcome["manifest_id"]: outcome for outcome in pull_receipt["outcomes"]}
    for item in plan:
        outcome = outcomes[item["model_key"]]
        config.MODELS[item["model_key"]] = config.ModelSpec(
            key=item["model_key"], tag=item["tag"], tier="small", params_b=0.0,
            weights_mib=max(1, int((outcome.get("byte_count") or 0) // 1048576)),
            ctx_default=16384, tools=False, notes="Current-intake ephemeral measurement spec.",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path,
                        default=config.RESULTS_DIR / "current_model_pull_receipt.json")
    parser.add_argument("--output", type=Path,
                        default=config.RESULTS_DIR / "current_model_footprints.json")
    parser.add_argument("--raw-output", type=Path,
                        default=config.RESULTS_DIR / "current_model_footprints_raw.jsonl")
    parser.add_argument("--contexts", default=",".join(str(context) for context in CONTEXTS))
    args = parser.parse_args()

    if runner_active():
        print("refusing measurement while a tournament runner is active", file=sys.stderr)
        return 2
    pull_receipt = json.loads(args.receipt.read_text())
    plan = ready_measurement_plan(pull_receipt)
    if not plan:
        print("no receipt-proven current candidates", file=sys.stderr)
        return 2
    contexts = tuple(int(context) for context in args.contexts.split(","))
    install_ephemeral_specs(plan, pull_receipt)
    observations: list[dict] = []
    args.raw_output.parent.mkdir(parents=True, exist_ok=True)

    for item in plan:
        baseline_tok_s = None
        baseline_static = None
        for context in contexts:
            print(f"[current-measure] {item['model_key']} @ {context}", flush=True)
            observation = measure(item["model_key"], context,
                                  baseline_tok_s=baseline_tok_s,
                                  baseline_static=baseline_static)
            data = asdict(observation)
            observations.append(data)
            with args.raw_output.open("a", encoding="utf-8") as raw_file:
                raw_file.write(json.dumps(data, sort_keys=True) + "\n")
            write_manifest(args.output, build_current_footprints(pull_receipt, observations))
            if context == contexts[0]:
                baseline_tok_s = observation.gen_tok_s
                baseline_static = observation.static_vram_mib
        unload_all()

    print(f"[current-measure] wrote {args.output}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
