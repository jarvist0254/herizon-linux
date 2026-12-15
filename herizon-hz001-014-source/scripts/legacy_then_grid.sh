#!/usr/bin/env bash
# Full LEGACY_SLATE control at ONE harness, then hand the card back to the grid.
#
# All 72 cells, not just the 35 the residency bug refused: re-running only those
# would split the control across two harness builds, which is the confound SPEC 86
# exists to prevent. A control worth citing is a control measured under one build.
set -uo pipefail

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
TASKS='c-01-implement-to-spec,c-05-cli-entry-point,d-01-diagnose-traceback,d-05-dependency-upgrade-launch,ops.bash_pipeline,ops.security_audit,refactor.deadcode_jobs,refactor.rename_ledgerd,ru-01-architecture-discovery,ru-05-summarize-subsystem,testing.edgecase_duration,testing.untested_billing'

FARM_LEGACY_SLATE=1 python3 -m farm.bench.runner --arms 5,8,10,11,13,25 \
  --tasks "$TASKS" --repeats 1 --contexts 16384 --vram-state reclaimed \
  --no-resume --out results/legacy_slate_fixed.jsonl --timeout-scale 0.35 \
  > logs/legacy_fixed.log 2>&1

echo "[chain] legacy control finished; restarting the grid" >> logs/legacy_fixed.log
exec python3 -m farm.bench.runner --arms every --tasks all --repeats 1 \
  --contexts 16384 --vram-state dirty --ctx-per-arm --retry-on-overflow \
  --out results/tournament.jsonl --timeout-scale 0.35
