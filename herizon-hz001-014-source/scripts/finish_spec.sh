#!/bin/bash
# Drive every remaining SPEC/PLAN deliverable to done, in dependency order.
# PID wait, never a pattern (Iterations 4/6).

# SPEC 396: REFUSE WHILE A RUNNER IS LIVE. This file was SKIPPED by the first
# mechanical pass because the word "REFUSING" already appears in a comment forty
# lines below, about the admission gate refusing arms 19/20. A substring test for
# the word instead of the SHAPE of the guard -- the defect family this repo keeps
# finding, inside the sweep written to close it.
live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). Two runners contend for the"
  echo "  card and for workspaces/_run; §86 measured the collapse to 3%."
  exit 3
fi
cd /mnt/e/python_gpu/local_ai_farm
TASKS=$(python3 -c "import json;print(','.join(json.load(open('results/screening_subset.json'))['tasks']))")
while kill -0 398421 2>/dev/null; do sleep 30; done
echo "[finish] screening done: $(wc -l < results/tournament.jsonl) rows"

# 1. PRECISION SWEEP — the largest untouched deliverable.
#    Run on polaris-4b: it is the only top-2 model with a FULL Q2_K->f16 ladder
#    published, so it is the only one that can show where the quant cliff is.
#    Needs a quiet card (it measures VRAM per quant), hence it runs here.
echo "[finish] precision sweep: q2_K -> fp16 x tool-call battery"
python3 -m farm.bench.precision_sweep --models polaris-4b --ctx 8192 --kv q8_0

# 2. LEGACY_SLATE — topology-vs-fill control (SPEC 25.2). Until this runs, no
#    topology may be called better than another.
echo "[finish] LEGACY_SLATE lineage control"
FARM_LEGACY_SLATE=1 python3 -m farm.bench.runner --arms 5,8,10,11,13,25 \
  --tasks "$TASKS" --repeats 1 --contexts 16384 --vram-state dirty \
  --ctx-per-arm --retry-on-overflow --out results/legacy_slate.jsonl --timeout-scale 0.35

# 2a. KV-QUANT AXIS — the other half of the precision sweep (SPEC 11.2).
#     Per-daemon setting, so it needs restarts and cannot run alongside the
#     tournament.  Measured at 32K because at 4K the KV cache is a rounding error.
echo "[finish] KV-quant axis (f16 / q8_0 / q4_0)"
python3 scripts/kv_sweep.py

# 2b. SPARSE MoE with PCIe + per-core CPU instrumentation (SPEC 4.2).
#     The admission gate REFUSING arms 19/20 is a true result but not the
#     deliverable: the question is what the 23.8% that does not fit COSTS.
echo "[finish] sparse MoE instrumented probe"
python3 -m farm.bench.sparse_probe --models moe-30b-a3b --compare qwen35-4b --ctx 8192

# 2c. Retry the quant rungs that failed with a transient HTTP 500.
echo "[finish] retry failed quant pulls"
python3 /tmp/pull_quants.py || true

# 3. xlam footprint (measured identical to coder-3b -- suspect since Iteration 15)
echo "[finish] xlam re-measure"
python3 -m farm.bench.measure_models --models xlam-3b-fc --contexts 4096,8192,16384 --keep-going

# 4. Refit the routing policy on everything, then all reports.
echo "[finish] refit policy + reports"
python3 -m farm.routing_policy --src results/tournament.jsonl results/baselines.jsonl results/legacy_slate.jsonl
python3 -m farm.bench.noop_floor --src results/tournament.jsonl
python3 -m farm.bench.ctx_floors --src results/tournament.jsonl results/baselines.jsonl
python3 -m farm.bench.report --src results/tournament.jsonl --md results/REPORT.md --json results/pareto.json
# 5. THE FULL GRID — the loop prompt's literal definition of done:
#    "all 25 arms + TDR variants + 9 controls run on the 30-task suite".
#    1,200 cells at a measured 66 s mean = ~21 GPU-hours.  It runs LAST because
#    everything above is bounded and answers a distinct question, while this is
#    bulk coverage that only deepens answers already in hand.  Resumable: every
#    cell is keyed by config hash, so an interrupt costs one cell, not the run.
echo "[finish] FULL GRID: every arm x all 30 tasks (~21 GPU-hours, resumable)"
python3 -m farm.bench.runner --arms every --tasks all --repeats 1 \
  --contexts 16384 --vram-state dirty --ctx-per-arm --retry-on-overflow \
  --out results/tournament.jsonl --timeout-scale 0.35

echo "[finish] final reports"
python3 -m farm.routing_policy --src results/tournament.jsonl results/baselines.jsonl results/legacy_slate.jsonl
python3 -m farm.bench.report --src results/tournament.jsonl --md results/REPORT.md --json results/pareto.json
echo "[finish] ALL DELIVERABLES ATTEMPTED"
