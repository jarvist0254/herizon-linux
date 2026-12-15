#!/bin/bash
# SPEC 360 — re-measure the models whose KV curve has an INTERIOR PEAK.
#
# Boundary item [6] is a measurement task with no script. Its finding: the
# admission estimate is a straight line through two anchors (weights_mib at
# 4,096 and the 4K->32K slope), and at 16,384 -- the context this grid runs at --
# coder-14b comes out 368 MiB BELOW measured, so admission believes the arm fits
# in less than it takes.
#
# WHY IT IS A MEASUREMENT AND NOT A FORMULA. KV cache is LINEAR in context, so a
# marginal rate that RISES and then FALLS is not a KV curve:
#     coder-14b   176.2 -> 212.1 -> 146.5 MiB/1K   (a 65.6 MiB/1K drop, MATERIAL)
#     qwen35-4b    36.5 ->  23.0 ->  23.0          (well-behaved, for contrast)
# At least one of coder-14b's points is wrong, or something non-KV moves with
# context. No interpolation can fix mutually inconsistent points.
#
# §264 CORRECTED THE ACCEPTANCE and it is worth restating: rising is NOT the
# anomaly (pure linear KV gives a CONSTANT rate; rising is the norm here, and
# monotone-non-increasing failed 10 of 12 models). Falling-then-flat is not the
# anomaly either. THE ANOMALY IS AN INTERIOR PEAK.
#
# WHAT THIS SCRIPT ADDS THAT A RE-MEASURE DOES NOT. One more measurement is one
# more single point: it cannot separate a real peak from noise. So each context
# is measured REPEATS times and the spread is reported next to the rates -- a
# peak smaller than the spread is not a peak. A well-behaved model is measured
# the same way in the same session, because a peak is only interpretable against
# a curve that should not have one.
#
# IT DOES NOT PROMOTE. `model_footprints.json` is an INPUT to admission; editing
# it mid-programme changes which arms are admitted and silently splits the
# population. This writes its own artifact and states the verdict; adopting it is
# a separate, written decision.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). This loads and unloads 9.2 GB"
  echo "  repeatedly and would evict a cell's model mid-run."
  echo "  It runs at the boundary — after_grid.sh has it as a stage."
  exit 3
fi

REPEATS="${REPEATS:-3}"
MODELS="${MODELS:-coder-14b,qwen35-4b}"
echo "refit_footprint_peak: models=$MODELS repeats=$REPEATS contexts=4096,8192,16384,32768"

exec python3 - "$MODELS" "$REPEATS" <<'PY'
import json, pathlib, statistics, sys
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
from farm.bench.measure_models import measure, unload_all

MODELS = sys.argv[1].split(",")
REPEATS = int(sys.argv[2])
CONTEXTS = (4096, 8192, 16384, 32768)
OUT = pathlib.Path('/mnt/e/python_gpu/local_ai_farm/results/footprint_refit.json')

out = {"repeats": REPEATS, "contexts": list(CONTEXTS), "models": {}}
for mk in MODELS:
    per_ctx = {}
    for ctx in CONTEXTS:
        statics = []
        for i in range(REPEATS):
            unload_all()
            o = measure(mk, ctx)
            if o.status != "OK" or o.static_vram_mib is None:
                print(f"  {mk} @{ctx} rep{i+1}: {o.status} {o.error or ''}")
                continue
            statics.append(o.static_vram_mib)
            print(f"  {mk} @{ctx} rep{i+1}: static={o.static_vram_mib} MiB "
                  f"tok/s={o.gen_tok_s}")
        if statics:
            per_ctx[ctx] = {
                "n": len(statics), "static_mib": statics,
                "median": statistics.median(statics),
                # THE SPREAD IS THE POINT. A peak smaller than the repeat spread
                # is not a peak, and a single measurement cannot say which.
                "spread_mib": max(statics) - min(statics),
            }
    # Marginal MiB per 1K context between consecutive anchors.
    rates, spreads = [], []
    for a, b in zip(CONTEXTS, CONTEXTS[1:]):
        if a in per_ctx and b in per_ctx:
            rates.append(round((per_ctx[b]["median"] - per_ctx[a]["median"])
                               / ((b - a) / 1024), 1))
            spreads.append(per_ctx[a]["spread_mib"] + per_ctx[b]["spread_mib"])
    peak = None
    if len(rates) >= 3:
        for i in range(1, len(rates) - 1):
            if rates[i] > rates[i - 1] and rates[i] > rates[i + 1]:
                drop = round(min(rates[i] - rates[i - 1], rates[i] - rates[i + 1]), 1)
                # Only call it a peak if it clears the measurement noise.
                noise = max(spreads[i - 1:i + 1] or [0])
                peak = {"at_index": i, "drop_mib_per_1k": drop,
                        "noise_mib": noise,
                        "clears_noise": drop > noise}
    out["models"][mk] = {"per_ctx": {str(k): v for k, v in per_ctx.items()},
                         "marginal_mib_per_1k": rates,
                         "interior_peak": peak}
    print(f"\n{mk}: rates={rates}  interior_peak={peak}")

OUT.write_text(json.dumps(out, indent=2) + "\n")
print(f"\nwrote {OUT}")
# The acceptance from boundary item [6]: coder-14b's rates must be monotone in
# ONE direction -- no interior peak that clears the noise floor.
c = out["models"].get("coder-14b", {})
pk = c.get("interior_peak")
if pk and pk["clears_noise"]:
    print("VERDICT: the interior peak REPRODUCES and clears the repeat spread — "
          "the curve is real and the linear admission model is wrong for this model.")
elif pk:
    print("VERDICT: an interior peak appears but does NOT clear the repeat spread — "
          "the original 65.6 MiB/1K drop is consistent with measurement noise.")
else:
    print("VERDICT: no interior peak on re-measurement — the original was a bad point.")
PY
