#!/bin/bash
# PID-based wait -- never a pattern (Iterations 4 and 6).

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
while kill -0 398421 2>/dev/null; do sleep 30; done
echo "[after5a] 5a done: $(wc -l < results/tournament.jsonl) rows"

# 1. Re-run every cell that outgrew its 16K window, at 32K.  These cells measured
#    a TRUNCATED architecture, not the architecture.  Both rows are kept.
echo "[after5a] overflow retry pass at 32K"
OVF=$(python3 - <<'PYEOF'
import sys, json; sys.path.insert(0,'.')
from farm.bench.report import reclassify_context
rows=[json.loads(l) for l in open('results/tournament.jsonl')]
reclassify_context(rows)
arms=sorted({str(r['arm']) for r in rows if r.get('ctx_outcome')=='CTX_OVERFLOW'})
print(','.join(arms))
PYEOF
)
if [ -n "$OVF" ]; then
  echo "[after5a] arms that clipped: $OVF"
  python3 -m farm.bench.runner --arms "$OVF" --tasks "$TASKS" --repeats 1 \
    --contexts 32768 --vram-state dirty --out results/tournament.jsonl --timeout-scale 0.5
fi

# 2. THE TOPOLOGY-VS-FILL CONTROL (SPEC 25.2/27.2).
echo "[after5a] LEGACY_SLATE lineage sweep"
FARM_LEGACY_SLATE=1 python3 -m farm.bench.runner --arms 5,8,10,11,13,25 \
  --tasks "$TASKS" --repeats 1 --contexts 16384 --vram-state dirty \
  --out results/legacy_slate.jsonl --timeout-scale 0.5 --retry-on-overflow

echo "[after5a] xlam re-measure (footprint was identical to coder-3b -- suspect)"
python3 -m farm.bench.measure_models --models xlam-3b-fc --contexts 4096,8192,16384 --keep-going

echo "[after5a] reports"
python3 -m farm.bench.report --src results/tournament.jsonl --md results/REPORT.md --json results/pareto.json
python3 -m farm.bench.noop_floor --src results/tournament.jsonl --md results/NOOP_FLOOR.md --json results/noop_floor.json
python3 -m farm.bench.ctx_floors --src results/tournament.jsonl results/baselines.jsonl
echo "[after5a] DONE"
