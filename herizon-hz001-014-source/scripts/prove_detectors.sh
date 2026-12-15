#!/usr/bin/env bash
# Fire Phase 3's two PROVE detectors ON PURPOSE -- SPEC 432.
#
# The plan's bar is "each detector has fired at least once on purpose", and the
# marker was reading counts of INCIDENTAL firings: OFFLOAD_SILENT statuses that
# happened during the footprint sweep, and tournament rows that happened to
# overflow. A count of natural occurrences is not a deliberate test, and the
# plan's own words say an undetected silent offload invalidates every VRAM
# number in the tournament.
#
# GUARDED: this deliberately over-commits VRAM, which is the one thing that must
# never happen beside a live grid cell. Exit 3 while a runner is live.
set -uo pipefail
cd "$(dirname "$0")/.."

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). This over-commits the card on"
  echo "purpose. Nothing was run."
  exit 3
fi

python3 - <<'PYBLOCK'
import asyncio
import json, pathlib, sys
sys.path.insert(0, ".")
import farm.config as config
from farm.client import LocalClient, aclose_pools

# SPEC 432/407: the client takes a MODEL KEY, and its host default already
# carries the port. The first draft of this script passed a BARE HOST to the
# client constructor -- §407's exact defect, the one that made fourteen models
# read "measured: broken" -- and §407's guard caught it here before it ever ran.
# That is a check earning its keep: by refusing the NEXT instance, not by
# explaining the last one.
async def main():
    # SPEC 498: `LocalClient.chat` IS ASYNC. The first version called it
    # synchronously and died on `cannot unpack non-iterable coroutine
    # object` -- recorded as a clean failure (SPEC 486) rather than a
    # false pass, and then left broken, which is why Phase 3 is still
    # PARTIAL. One loop for the whole probe: `_pool` keys its httpx
    # pools by `id(asyncio.get_running_loop())`, so a loop per call
    # would leak a pool per call.
    out = {"offload_detected": False, "truncation_detected": False, "notes": []}
    KEY = next(k for k, m in config.MODELS.items()
               if getattr(m, "tier", "") != "router")

    # 1. CTX_TRUNCATED: ask for far more context than the model is configured for
    #    and confirm the harness reports what was ACTUALLY used, not what we asked.
    try:
        c = LocalClient(KEY, num_ctx=1000000, temperature=0.0)
        _msg, st = await c.chat([{"role": "user", "content": "say ok"}], num_predict=8)
        asked = getattr(st, "num_ctx_requested", 0) or 1000000
        out["truncation_asked"] = asked
        out["truncation_got"] = st.num_ctx
        out["truncation_flag"] = bool(getattr(st, "ctx_truncated", False))
        out["truncation_detected"] = bool(st.num_ctx and st.num_ctx < asked)
        out["notes"].append(f"asked num_ctx={asked} on {KEY}, server used "
                            f"{st.num_ctx}, ctx_truncated={out['truncation_flag']}")
    except Exception as e:                                             # noqa: BLE001
        out["notes"].append(f"truncation probe failed: {type(e).__name__}: {e}")

    # 2. OFFLOAD_SILENT: force layers off the GPU and confirm the >2x-tok/s-drop
    #    signature appears. Measured as a RATIO against the same model fully
    #    resident, because the detector's claim is a relative one.
    try:
        c = LocalClient(KEY, temperature=0.0)
        _m1, full = await c.chat([{"role": "user", "content": "count to twenty"}],
                           num_predict=64)
        c2 = LocalClient(KEY, temperature=0.0, extra_options={"num_gpu": 1})
        _m2, part = await c2.chat([{"role": "user", "content": "count to twenty"}],
                            num_predict=64)
        f, p = full.gen_tok_s or 0.0, part.gen_tok_s or 0.0
        out["offload_full_tok_s"] = f
        out["offload_partial_tok_s"] = p
        out["offload_ratio"] = (f / p) if p else None
        out["offload_detected"] = bool(p and f and f / p > 2.0)
        out["notes"].append(f"num_gpu=1 on {KEY}: {f:.1f} -> {p:.1f} tok/s")
    except Exception as e:                                             # noqa: BLE001
        out["notes"].append(f"offload probe failed: {type(e).__name__}: {e}")
    await aclose_pools()
    return out


out = asyncio.run(main())

# SPEC 498.1: THIS SENTENCE ASSERTED THE RESULT BEFORE READING IT. `proves` was
# written unconditionally, so a probe where NEITHER detector fired still wrote
# "both detectors fired on a DELIBERATE provocation" into the receipt, and only
# the exit code disagreed. A reader meets the sentence, not the exit code. The
# §485/§487/§495 family exactly: a sentence claiming what the artifact beside it
# does not show. Say what happened instead.
_fired = [_n for _n, _k in (("OFFLOAD_SILENT", "offload_detected"),
                            ("CTX_TRUNCATED", "truncation_detected")) if out[_k]]
out["proves"] = (
    ("both detectors fired on a DELIBERATE provocation, which is Phase 3's "
     "stated bar; the incidental counts in the phase row are context, not proof")
    if len(_fired) == 2 else
    (f"PHASE 3 BAR NOT MET: fired {_fired or 'nothing'} on a deliberate "
     f"provocation. Incidental counts do not substitute -- see notes."))
pathlib.Path("results/detector_probe.json").write_text(json.dumps(out, indent=2))
print(json.dumps({k: out[k] for k in
                  ("offload_detected", "truncation_detected", "notes")}, indent=2))
sys.exit(0 if out["offload_detected"] and out["truncation_detected"] else 1)
PYBLOCK
