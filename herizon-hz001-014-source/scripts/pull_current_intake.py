#!/usr/bin/env python3
"""Pull only current-intake admissions and write post-pull daemon evidence."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from farm import config
from farm.bench.current_intake_pull import execute_pull_plan, load_intake, render_pull_plan
from farm.bench.model_intake import write_manifest


def _post(path: str, payload: dict, timeout: int = 7200):
    request = urllib.request.Request(
        f"http://{config.OLLAMA_HOST}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    return urllib.request.urlopen(request, timeout=timeout)


def tag_index() -> dict[str, dict]:
    with urllib.request.urlopen(f"http://{config.OLLAMA_HOST}/api/tags", timeout=30) as response:
        return {model["name"]: model for model in json.loads(response.read()).get("models", [])}


def runner_active() -> bool:
    command = subprocess.run(
        ["ps", "-eo", "args="], capture_output=True, text=True, check=False, timeout=15,
    ).stdout
    forbidden = ("full_grid.sh", "run_current_model_tournament", "farm.bench.runner")
    return any(marker in line for line in command.splitlines() for marker in forbidden)


def pull(tag: str) -> None:
    last = ""
    with _post("/api/pull", {"model": tag, "stream": True}) as response:
        for raw in response:
            if not raw.strip():
                continue
            message = json.loads(raw)
            if message.get("error"):
                raise RuntimeError(message["error"])
            status = message.get("status", "")
            if status and status != last and (not status.startswith("pulling ") or status == "success"):
                print(f"[pull] {tag}: {status}", flush=True)
                last = status


def probe(tag: str) -> dict:
    started = time.monotonic()
    try:
        with _post("/api/generate", {
            "model": tag, "prompt": "Reply only with OK.", "stream": False,
            "keep_alive": 0, "options": {"num_predict": 4, "temperature": 0},
        }, timeout=120) as response:
            message = json.loads(response.read())
        return {"status": "ok", "wall_s": round(time.monotonic() - started, 2),
                "done": bool(message.get("done"))}
    except Exception as error:  # noqa: BLE001
        return {"status": "failed", "error": f"{type(error).__name__}: {error}"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tier", choices=("commercial", "research"),
                        help="require this intake policy tier")
    parser.add_argument("--intake", type=Path,
                        help="intake receipt (defaults are tier-specific)")
    parser.add_argument("--output", type=Path,
                        help="pull receipt (defaults are tier-specific)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    research = args.tier == "research"
    intake_path = args.intake or config.RESULTS_DIR / (
        "research_model_intake.json" if research else "current_model_intake.json"
    )
    output_path = args.output or config.RESULTS_DIR / (
        "research_model_pull_receipt.json" if research else "current_model_pull_receipt.json"
    )
    manifest_bytes = intake_path.read_bytes()
    manifest = load_intake(intake_path, required_tier=args.tier)
    plan = render_pull_plan(manifest)
    manifest_hash = "sha256:" + hashlib.sha256(manifest_bytes).hexdigest()
    if args.dry_run:
        print(json.dumps({"manifest_hash": manifest_hash, "pull_plan": plan}, indent=2))
        return 0
    receipt = execute_pull_plan(plan, tag_index=tag_index, pull=pull, probe=probe,
                                runner_active=runner_active)
    receipt["manifest_hash"] = manifest_hash
    receipt["generated_at_epoch"] = int(time.time())
    write_manifest(output_path, receipt)
    ready = sum(item["status"] == "ready" for item in receipt["outcomes"])
    print(f"[pull] wrote {output_path}: {ready}/{len(plan)} ready", flush=True)
    return 0 if ready == len(plan) else 1


if __name__ == "__main__":
    raise SystemExit(main())
