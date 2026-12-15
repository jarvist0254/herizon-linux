#!/usr/bin/env bash
# Re-run the precision ladder at 32K context. PREPARED, NOT RUN — see the guard.
#
# Why: SPEC 192 found the ladder's plateau is a CEILING — 8 of 10 rungs score
# exactly 1.00 at 4,096 context, so above Q3_K_M the battery cannot detect a
# difference and "5,877 MiB buys nothing" is a statement about the test.
#
# SPEC 193 found the ceiling is context-dependent, not intrinsic: the SAME
# battery at 32,768 context (the KV sweep, qwen35-4b) puts only 1 of 3 rungs at
# 1.00, spread 0.67-1.00. It discriminates there. So the ladder's ceiling is a
# fixable measurement gap, and this is the fix.
#
# Cost: 10 rungs x 6 tool calls on a 4B model. Small, but each rung loads a
# different quantisation, which evicts whatever the tournament holds — so it
# runs at a run boundary, never mid-grid (SPEC 154/165).
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live))."
  echo "Each rung loads a different quant and would evict the tournament's model mid-cell."
  echo "Run at a run boundary (SPEC 154/165)."
  exit 3
fi

exec python3 - <<'PY'
import sys, json, datetime, pathlib
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
from farm.bench import precision_sweep as ps
from farm.bench.measure_models import load_only, unload_all

REPO = "hf.co/mradermacher/Polaris-V1-GGUF"
RUNGS = {"Q2_K": 2.6, "Q3_K_S": 3.2, "Q3_K_M": 3.5, "Q3_K_L": 3.8, "IQ4_XS": 4.3,
         "Q4_K_M": 4.8, "Q5_K_M": 5.7, "Q6_K": 6.6, "Q8_0": 8.5, "f16": 16.0}
CTX = 32768
OUT = pathlib.Path('/mnt/e/python_gpu/local_ai_farm/results/iso_vram_32k.json')

rows = []
for rung, bpw in RUNGS.items():
    tag = f"{REPO}:{rung}"
    unload_all()
    _, entry, err = load_only(tag, CTX)
    if err or entry is None:
        rows.append({"quant": rung, "bpw": bpw, "status": "LOAD_FAILED", "error": str(err)})
        print(f"{rung:8s} LOAD_FAILED {str(err)[:60]}", flush=True)
        continue
    sc = ps.score_tool_calls(tag, num_ctx=CTX)
    rows.append({"quant": rung, "bpw": bpw, "status": "OK",
                 "vram_mib": entry.get("size_vram", 0) // 1048576,
                 "exactness": sc.exactness, "validity": sc.validity_rate, "n": sc.n})
    print(f"{rung:8s} bpw={bpw:<5} exact={sc.exactness:.2f} valid={sc.validity_rate:.2f}", flush=True)
    OUT.write_text(json.dumps({"ts": datetime.datetime.now(datetime.UTC).isoformat(),
                               "model": "polaris-4b", "ctx": CTX, "rows": rows}, indent=2))
unload_all()
ok = [r for r in rows if r.get("status") == "OK"]
ceil = [r for r in ok if (r.get("exactness") or 0) >= 1.0]
print(f"\ndone: {len(ceil)}/{len(ok)} rungs at ceiling (was 8/10 at 4K)")
print("if that is below 8/10, the 4K ladder's plateau was a measurement artefact")
PY
