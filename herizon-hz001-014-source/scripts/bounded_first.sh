#!/bin/bash
# The three bounded deliverables, run BEFORE the long screening sweep.
#
# I wrote "bounded first" as the chain's ordering principle and then gated the
# whole chain on the longest item in it.  Each of these answers a DISTINCT
# question in 10-40 minutes; screening answers no new question, it deepens n.
# Running them first means an interrupt leaves three more answers on disk
# instead of two more hours of one arm's coverage.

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
TASKS=$(python3 -c "import json;print(','.join(json.load(open('results/screening_subset.json'))['tasks']))")

echo "=== [1/3] KV-quant axis (needs the quiet card; per-daemon restarts) ==="
python3 scripts/kv_sweep.py

echo "=== [2/3] sparse MoE with PCIe + per-core CPU ==="
python3 -m farm.bench.sparse_probe --models moe-30b-a3b --compare qwen35-4b --ctx 8192

echo "=== [3/3] LEGACY_SLATE topology-vs-fill control ==="
FARM_LEGACY_SLATE=1 python3 -m farm.bench.runner --arms 5,8,10,11,13,25 \
  --tasks "$TASKS" --repeats 1 --contexts 16384 --vram-state dirty \
  --ctx-per-arm --retry-on-overflow --out results/legacy_slate.jsonl --timeout-scale 0.35

echo "=== resuming screening (config-hash keyed, no cells lost) ==="
python3 -m farm.bench.runner --arms 5,6,7,10,11,12,3,4,9,13,23,24,1,2,8,25 \
  --tasks "$TASKS" --repeats 1 --contexts 16384 --vram-state dirty \
  --ctx-per-arm --retry-on-overflow --out results/tournament.jsonl --timeout-scale 0.35

echo "=== reports ==="
python3 -m farm.routing_policy --src results/tournament.jsonl results/baselines.jsonl results/legacy_slate.jsonl
python3 -m farm.bench.report --src results/tournament.jsonl --md results/REPORT.md --json results/pareto.json
echo "=== BOUNDED-FIRST CHAIN DONE ==="
