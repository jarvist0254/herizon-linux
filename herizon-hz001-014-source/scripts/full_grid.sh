#!/bin/bash
# The loop prompt's literal definition of done:
#   "all 25 arms + TDR variants + 9 controls run on the 30-task suite"
# 40 arms x 30 tasks = 1,200 cells, ~21 GPU-hours at a measured 66 s mean.
#
# The original handoff waited for one historical PID. That process is long gone,
# which made every later invocation sleep forever before it reached the live
# runner guard below. The guard is the actual dependency: start only when no
# runner is live, regardless of which prior process produced the current rows.
#
# Runs LAST because it answers no new question: every distinct question in the
# spec is already answered by an artifact on disk. This deepens n on answers
# already in hand, which is exactly the work that should be interruptible.
# Config-hash keyed, so an interrupt costs one cell rather than the run.

# SPEC 396: REFUSE WHILE A RUNNER IS LIVE. Ten scripts written this session carry
# this guard and nine older launchers did not -- each able to start a SECOND
# runner on a busy card, which §86 measured as collapsing the GPU to 3% paging
# weights. The guard was a habit applied to new work, not a property of the
# class. Added mechanically, identically, to every launcher.
live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). Two runners contend for the"
  echo "  card and for workspaces/_run; §86 measured the collapse to 3%."
  exit 3
fi
cd /mnt/e/python_gpu/local_ai_farm
echo "[grid] starting from $(wc -l < results/tournament.jsonl) existing rows"

# Controls first: they are the denominators every arm claim is measured against,
# and they are single-model so they are the cheapest cells in the grid.
echo "[grid] controls on all 30 tasks"
python3 -m farm.bench.runner --arms base-3b,base-4b,base-7b,base-8b,base-polaris,base-qwen35,base-xlam,base-gemma4b \
  --tasks all --repeats 1 --contexts 16384 --vram-state dirty \
  --ctx-per-arm --retry-on-overflow --out results/tournament.jsonl --timeout-scale 0.35

echo "[grid] every competitor arm on all 30 tasks"
python3 -m farm.bench.runner --arms every --tasks all --repeats 1 \
  --contexts 16384 --vram-state dirty --ctx-per-arm --retry-on-overflow \
  --out results/tournament.jsonl --timeout-scale 0.35

echo "[grid] final reports + findings verification"
python3 -m farm.routing_policy --src results/tournament.jsonl results/baselines.jsonl results/legacy_slate.jsonl
python3 -m farm.bench.noop_floor --src results/tournament.jsonl
python3 -m farm.bench.report --src results/tournament.jsonl --md results/REPORT.md --json results/pareto.json
python3 scripts/verify_findings.py || echo "[grid] FINDINGS.md has stale numbers -- refresh it"
echo "[grid] FULL GRID DONE"
