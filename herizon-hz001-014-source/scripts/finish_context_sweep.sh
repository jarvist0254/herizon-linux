#!/bin/bash
# SPEC 393 — the three context cells nobody attempted and nobody explained.
#
# `qwen3-8b` has 6,075 MiB of weights and was measured at 8,192 ONLY. Its 4,096,
# 16,384 and 32,768 cells were never attempted and no reason is recorded --
# silent absence, which §9.5 calls a blocker, sitting inside a deliverable that
# read DONE.
#
# The other three gaps are NOT this: `moe-30b-a3b` hit OFFLOAD_SILENT at 4,096
# (13,977 MiB on a 16,303 MiB card) and `sweep()` halts a model after a failure,
# so its larger contexts were deliberately not attempted. That is a bounded
# result and this script does not touch it.
#
# ADDITIVE ONLY. §360: `model_footprints.json` is an INPUT to admission, so this
# writes only the entries that are absent and never rewrites one that exists. A
# backup is taken first, and the merge is verified before the original is
# replaced.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). Loading an 8B at three"
  echo "  contexts would evict the tournament's model mid-cell."
  exit 3
fi

exec python3 - <<'PY'
import json, pathlib, shutil, sys
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
from farm.bench.measure_models import measure, unload_all

ROOT = pathlib.Path('/mnt/e/python_gpu/local_ai_farm')
FP = ROOT / 'results/model_footprints.json'
data = json.loads(FP.read_text())

MODEL = 'qwen3-8b'
entry = data.get(MODEL) or {}
have = set((entry.get('by_context') or {}))
want = [c for c in (4096, 16384, 32768) if str(c) not in have]
print(f"{MODEL}: has {sorted(have)}, measuring {want}")
if not want:
    print("nothing to do — the gaps closed since this was written")
    raise SystemExit(0)

added = {}
for ctx in want:
    unload_all()
    o = measure(MODEL, ctx)
    print(f"  @{ctx}: status={o.status} static={o.static_vram_mib} "
          f"tok/s={o.gen_tok_s} err={str(o.error)[:60]}")
    # RECORD THE FAILURE TOO. A cell that will not load is a RESULT -- it is the
    # thing that makes moe-30b-a3b's absence legitimate -- and writing only the
    # successes would recreate the silent absence this script exists to remove.
    added[str(ctx)] = {
        "status": o.status,
        "static_mib": o.static_vram_mib,
        "working_mib": o.working_vram_mib,
        "kv_growth_mib": o.kv_mib,
        "activation_mib": o.activation_mib,
        "gen_tok_s": o.gen_tok_s,
        "ttft_ms": o.ttft_ms,
        "effective_ctx": o.num_ctx_effective,
        "detector": o.detector,
        "error": o.error,
    }

shutil.copy2(FP, FP.with_suffix('.json.bak'))
entry.setdefault('by_context', {}).update(added)
data[MODEL] = entry
merged = json.dumps(data, indent=2)
# Verify BEFORE replacing: every pre-existing key must survive untouched.
old = json.loads(FP.with_suffix('.json.bak').read_text())
for k, v in old.items():
    for c, e in (v.get('by_context') or {}).items():
        if (data[k]['by_context'].get(c) != e) and not (k == MODEL and c in added):
            print(f"REFUSING TO WRITE: {k}@{c} would change; this must be additive")
            raise SystemExit(1)
FP.write_text(merged + "\n")
print(f"wrote {len(added)} new cell(s); backup at {FP.with_suffix('.json.bak').name}")
PY
