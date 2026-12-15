#!/usr/bin/env bash
# Run the nine controls on the EIGHTEEN tasks they have never attempted.
#
# THE GAP (SPEC 325/326). The brief asks for "9 controls run on the 30-task
# suite". They ran TWELVE. 432 rows = 9 arms x 12 tasks x 4, and PLAN Phase 4
# reads DONE because its bar is 108 (arm,task) pairs -- 9 x 12, the plan's own
# subset, not the brief's suite.
#
# WHY IT MATTERS BEYOND THE LEDGER. The baselines are the DENOMINATORS: every
# "better than what?" in the report resolves to them. §288 measured the
# orchestration premium comparing arm 25's 28 tasks against base-qwen35's 12 and
# read the mismatch as a scheduling artefact. It is not -- twelve is all the
# controls ever ran, so every arm-vs-best-constituent comparison in this project
# is confined to those twelve BY DESIGN.
#
# COST: 9 arms x 18 tasks x 3 repeats = 486 cells. Baseline cells are cheap
# (median 8.6 s, mean 22.6 s over 381 measured), so ~3.1 GPU-hours.
# §374 RETRACTS THAT FIGURE: median completed `wall_s` is not elapsed time. It
# omits loads, swaps and timed-out cells, and MEASURED on this run it is 23% of
# the clock -- 53 s/cell elapsed, so 486 cells is ~7 GPU-h, not 3.1. The banner
# below now derives it; this line is kept as the record of what was wrong.
#
# SETTINGS MATCH THE EXISTING BASELINES EXACTLY -- 8192 context, dirty VRAM,
# timeout-scale 0.35, repeats 3 -- so the new rows pool with the old into one
# 30-task control set. They will carry the CURRENT harness build; the report
# partitions by build already, which is the correct behaviour and not a defect.
#
# UPDATED 2026-08-28 (SPEC 338). `--arms every` INCLUDES the base-* controls, and
# the grid has already written control rows into tournament.jsonl at 16,384
# context. So the TASK gap is closing by itself, at the arms' own context.
#
# TWO CONTROL SETS, TWO QUESTIONS. This script uniquely provides **n=3 at 8,192**,
# poolable with the existing baselines; the grid provides n=1 at 16,384, directly
# comparable with the arms. RUN THIS ONE FOR REPEAT DEPTH, NOT FOR COVERAGE --
# §0 measured a ~50% flip rate on n=1 cells, which is what n=3 buys and what the
# grid's control pass will not.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). This would contend for the card"
  echo "and for workspaces/_run (SPEC 322). Nothing was run."
  exit 3
fi

ARMS='base-3b,base-4b,base-7b,base-8b,base-gemma4b,base-polaris,base-qwen35,base-xlam'
TASKS='c-02-feature-behind-tests,c-03-api-integration,c-04-finish-partial-module,d-02-find-the-regression,d-03-config-env-failure,d-04-race-ordering-bug,ops.container_debug,ops.log_triage,ops.metrics_triage,refactor.dedupe_loaders,refactor.extract_formatting,refactor.iface_metrics,ru-02-dependency-tracing,ru-03-locate-implementation,ru-04-interface-blast-radius,testing.flaky_alerts,testing.mock_sync,testing.repro_pricing'

mkdir -p logs
# §374: DERIVED, not typed. The old banner said "~3.1 GPU-h" from the median
# completed `wall_s` (8.6 s) -- which excludes model loads, arm swaps, and every
# cell that timed out without writing a wall_s at all. Measured on this very run:
# 53 s/cell of real elapsed time, so the honest figure is ~7 GPU-h.
#
#: GPU_HOURS = 7
#: SPEC 445 -- declared, so a schedule reads the CURRENT figure rather than
#: scraping the retired 3.1 that still appears above inside its own retraction.
echo -n "[controls] 9 arms x 18 tasks x 3 repeats = "
python3 scripts/schedule_estimate.py 486 results/baselines.jsonl 2>/dev/null \
  || echo "486 cells (no elapsed-time sample yet)"
python3 -m farm.bench.runner --arms "$ARMS" --tasks "$TASKS" --repeats 3 \
  --contexts 8192 --vram-state dirty --out results/baselines.jsonl \
  --timeout-scale 0.35 2>&1 | tee -a logs/controls_full_suite.log

echo "[controls] done. Verify:"
echo "  python3 - <<'PY'"
echo "  import json,collections"
echo "  b=[json.loads(l) for l in open('results/baselines.jsonl') if l.strip()]"
echo "  print(len({r['task'] for r in b}), 'distinct control tasks (want 30)')"
echo "  PY"
echo "  then: bash scripts/audit_all.sh   # SPEC 325/326 rows should close"
