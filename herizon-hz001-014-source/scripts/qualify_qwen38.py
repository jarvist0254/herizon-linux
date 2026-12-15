#!/usr/bin/env python3
"""Post-final Qwen 3.8 Q3 residency qualification with a durable receipt."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm import config
from farm.bench.measure_models import measure, unload_all

DEFAULT_TAG = "hf.co/mradermacher/Qwen3.8-27B-GGUF:Qwen3.8-27B.Q3_K_S"


def _runner_live() -> bool:
    result = subprocess.run(["ps", "-eo", "args="], capture_output=True, text=True,
                            check=False, timeout=15)
    return any("run_current_model_tournament.py" in line or "farm.bench.runner" in line
               for line in result.stdout.splitlines())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        default=Path("results/qwen38_q3_postfinal_qualification.json"))
    parser.add_argument("--contexts", default="4096,8192")
    parser.add_argument("--tag", default=DEFAULT_TAG)
    parser.add_argument("--key", default="postfinal_qwen38_q3")
    args = parser.parse_args()
    if _runner_live():
        print("refusing Qwen 3.8 qualification while a tournament is live")
        return 2
    config.MODELS[args.key] = config.ModelSpec(key=args.key, tag=args.tag, tier="large", params_b=27.0,
                                          weights_mib=0, ctx_default=8192, tools=False,
                                          notes="post-final Qwen 3.8 Q3 qualification")
    rows = []
    base_rate = base_static = None
    try:
        for context in (int(value) for value in args.contexts.split(",")):
            observation = measure(args.key, context, baseline_tok_s=base_rate,
                                  baseline_static=base_static)
            rows.append(asdict(observation))
            if base_rate is None:
                base_rate, base_static = observation.gen_tok_s, observation.static_vram_mib
    finally:
        unload_all()
    receipt = {"generated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
               "tag": args.tag, "contexts": rows,
               "verdict": ("eligible_at_tested_contexts" if rows and all(
                   row.get("status") == "OK" and (row.get("working_vram_mib") or 99_999) <= 13_700
                   for row in rows) else "not_eligible_at_tested_contexts")}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(".partial")
    temporary.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(args.output)
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
