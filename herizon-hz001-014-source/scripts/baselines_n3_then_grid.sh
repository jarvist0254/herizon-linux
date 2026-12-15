#!/usr/bin/env bash
# Bring the baselines to n=3, then hand the card back to the grid.
#
# PLAN Phase 4's bar is "n=3 per task"; §0 measured a ~50% flip rate and reached
# the same conclusion independently. Nothing running produced repeats: the grid
# is --repeats 1 and the baselines were n=1 across all 108 pairs, so the phase
# could not have closed by waiting.
#
# Cheap, which is why it is worth doing now rather than deferring: baseline cells
# are fast (median 5 s, mean 19 s), so 216 more cells is ~1.1 GPU-hours. The
# baselines are the DENOMINATORS -- every "better than what?" in the report
# resolves to them -- so they are the highest-value place to spend repeats.
#
# Resume is ON: repeat 1 already exists for every pair and is skipped; only r2
# and r3 run.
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
ARMS='base-3b,base-4b,base-7b,base-8b,base-gemma4b,base-polaris,base-qwen35,base-xlam'
TASKS='c-01-implement-to-spec,c-05-cli-entry-point,d-01-diagnose-traceback,d-05-dependency-upgrade-launch,ops.bash_pipeline,ops.security_audit,refactor.deadcode_jobs,refactor.rename_ledgerd,ru-01-architecture-discovery,ru-05-summarize-subsystem,testing.edgecase_duration,testing.untested_billing'

python3 -m farm.bench.runner --arms "$ARMS" --tasks "$TASKS" --repeats 3 \
  --contexts 8192 --vram-state dirty --out results/baselines.jsonl \
  --timeout-scale 0.35 > logs/baselines_n3.log 2>&1

echo "[chain] baselines n=3 finished; restarting the grid" >> logs/baselines_n3.log
exec python3 -m farm.bench.runner --arms every --tasks all --repeats 1 \
  --contexts 16384 --vram-state dirty --ctx-per-arm --retry-on-overflow \
  --out results/tournament.jsonl --timeout-scale 0.35
