#!/usr/bin/env python3
"""Run fresh current-model profile cells through the existing fixtures and grader."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from farm import config
from farm.bench.current_tournament import (
    CURRENT_CONFIG_ENV,
    build_tournament_config,
    register_current_arms,
)
from farm.bench.model_intake import write_manifest


def has_other_runner(lines: list[str], *, current_pid: int) -> bool:
    """Detect a different runner process without mistaking this launcher for one."""
    processes: dict[int, tuple[int, str]] = {}
    for line in lines:
        parts = line.strip().split(maxsplit=2)
        if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        processes[int(parts[0])] = (int(parts[1]), parts[2])
    own_tree = {current_pid}
    parent = processes.get(current_pid, (0, ""))[0]
    while parent and parent not in own_tree:
        own_tree.add(parent)
        parent = processes.get(parent, (0, ""))[0]
    for pid, (_, command) in processes.items():
        if pid in own_tree:
            continue
        if "run_current_model_tournament" in command or "farm.bench.runner" in command:
            return True
    return False


def runner_active() -> bool:
    command = subprocess.run(
        ["ps", "-eo", "pid=,ppid=,args="], capture_output=True, text=True, check=False, timeout=15,
    ).stdout
    return has_other_runner(command.splitlines(), current_pid=os.getpid())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profiles", type=Path,
                        default=config.RESULTS_DIR / "current_recipe_profiles.json")
    parser.add_argument("--footprints", type=Path,
                        default=config.RESULTS_DIR / "current_model_footprints.json")
    parser.add_argument("--out", type=Path,
                        default=config.RESULTS_DIR / "current_model_tournament.jsonl")
    parser.add_argument("--config-output", type=Path,
                        default=config.RESULTS_DIR / "current_model_tournament_config.json")
    parser.add_argument("--tasks", default="all")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--smoke", action="store_true",
                        help="run only the first validated task for each ready profile")
    args = parser.parse_args()
    if runner_active():
        print("refusing to collide with a live tournament runner", file=sys.stderr)
        return 2

    payload = build_tournament_config(json.loads(args.profiles.read_text()),
                                      json.loads(args.footprints.read_text()), output=args.out)
    args.config_output.parent.mkdir(parents=True, exist_ok=True)
    write_manifest(args.config_output, payload)
    os.environ[CURRENT_CONFIG_ENV] = str(args.config_output.resolve())
    register_current_arms(payload)

    from farm.bench import runner
    task_selector = args.tasks
    if args.smoke:
        from farm.bench import tasks
        task_selector = tasks.TASKS[0].id
    for profile in payload["profiles"]:
        arm = "current::" + profile["id"]
        argv = ["--arms", arm, "--tasks", task_selector, "--repeats", str(args.repeats),
                "--contexts", str(profile["context"]), "--vram-state", "dirty",
                "--out", str(args.out)]
        if args.dry_run:
            argv.append("--dry-run")
        result = runner.main(argv)
        if result:
            return result
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
