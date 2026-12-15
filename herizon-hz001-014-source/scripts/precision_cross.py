"""The 2x2 the precision sweep's NAME promises and its data never covered.

SPEC 442. The ledger's precision row has said, honestly, for many iterations:

    **Three marginals, not a cross**: the battery varies weight quant on
    `polaris-4b`, the KV sweep varies `kv_type` on `qwen35-4b` at ctx 32768, and
    the iso-VRAM table varies weight quant on `polaris-4b` at ctx 4096. No
    artifact varies two axes at once, so the interaction the name implies --
    does a KV quant cost more at 2-bit weights than at 8? -- is unmeasured, on
    two different models.

Stating a gap is not closing it. Three marginals cannot answer an interaction
question no matter how many rungs each has, and the deliverable is named
"q2_K -> fp16 x KV quant x tool-call battery". This is the smallest artifact
that answers it: TWO weight quants at the ends of the ladder x TWO KV types,
ONE model, ONE context, the SAME tool battery the marginals scored.

Four cells, two daemon restarts. It is deliberately not a full grid: the
question is whether the axes INTERACT, and the corners answer that. If the KV
penalty at q2_K differs from the KV penalty at q8_0 by more than the battery's
own noise, the axes interact and the three marginals were not enough. If it does
not, the marginals were sufficient all along -- and that is a result too, worth
more than the caveat it replaces.

WHY IT MUST WAIT FOR A BOUNDARY: `OLLAMA_KV_CACHE_TYPE` is a per-daemon setting,
so each KV rung restarts the daemon. Doing that beside a live grid cell kills
the model it is using.
"""
import sys, json, time, datetime, pathlib, subprocess, urllib.request

sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm/scripts')
from farm import config                                          # noqa: E402
from farm.bench import precision_sweep as ps                     # noqa: E402

ROOT = pathlib.Path('/mnt/e/python_gpu/local_ai_farm')
OUT = ROOT / 'results/precision_cross.json'
POWERSHELL = "/mnt/c/windows/System32/WindowsPowerShell/v1.0/powershell.exe"

MODEL = "polaris-4b"          # the model both weight-quant marginals used
WEIGHTS = ("q2_K", "q8_0")    # the ends of the ladder, where an interaction shows
KVS = ("f16", "q4_0")         # no quant, and the one the KV sweep found saves 636 MiB
CTX = 32768                   # KV is a rounding error at 4K; it dominates here


def restart_with(kv_type: str) -> bool:
    """Restart the daemon with a given KV type.

    Lifted deliberately from `kv_sweep.py`, whose docstring records why it does
    NOT call start_ollama.ps1 (that script ends in a blocking health check, so
    driving it from here loses the rung to a timeout). Readiness is established
    by polling /api/version, which is the check that actually matters.
    """
    # SPEC 450: THE ENVIRONMENT COMES FROM THE CANONICAL LAUNCHER, not from a
    # hand-typed subset. This block used to set six of the ten `OLLAMA_*`
    # variables `scripts/start_ollama.ps1` sets, so a probe left the daemon
    # running without `OLLAMA_KEEP_ALIVE=10m` and without
    # `OLLAMA_SCHED_SPREAD=0` -- permanently, until someone ran the launcher
    # again. KEEP_ALIVE governs how long a model stays resident, which is the
    # subject of the daemon and residency arms and an input to every VRAM
    # figure, and no row records any of it (§449).
    from daemon_env import env_prelude          # noqa: E402
    cmd = ("Get-Process ollama,llama-server -ErrorAction SilentlyContinue | "
           "Stop-Process -Force; Start-Sleep -Seconds 2; "
           + env_prelude(OLLAMA_KV_CACHE_TYPE=kv_type)
           + "Start-Process -FilePath "
             "'E:\\python_gpu\\local_ai_farm\\runtime\\ollama\\ollama.exe' "
             "-ArgumentList 'serve' -WindowStyle Hidden")
    try:
        subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                       capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        pass
    for _ in range(40):
        try:
            urllib.request.urlopen(f"http://{config.OLLAMA_HOST}/api/version", timeout=3)
            return True
        except Exception:                                          # noqa: BLE001
            time.sleep(2)
    return False


#: SPEC 449: THE PROJECT DEFAULT, and the reason this constant exists here.
#: `kv_sweep.py` ends with `restart_with("q8_0")` under the comment "leave the
#: daemon on the project default". The first version of THIS script had no such
#: line: it would have left the daemon on whichever KV the loop ended with
#: (`q4_0`), and the next grid cells would have run with a quantised KV cache
#: while NO ROW RECORDS THE KV TYPE -- so nothing downstream could have noticed.
#: My own script, introducing the exact hazard §447 is about.
DEFAULT_KV = "q8_0"


def main() -> int:
    rows = []
    for kv in KVS:
        print(f"[cross] restarting daemon with OLLAMA_KV_CACHE_TYPE={kv}", flush=True)
        if not restart_with(kv):
            rows.append({"kv": kv, "error": "daemon did not come back"})
            continue
        for w in WEIGHTS:
            tag = ps.quant_tag(MODEL, w)
            t0 = time.time()
            try:
                sc = ps.score_tool_calls(tag, num_ctx=CTX)
            except Exception as e:                                 # noqa: BLE001
                rows.append({"kv": kv, "weight": w, "tag": tag,
                             "error": f"{type(e).__name__}: {str(e)[:120]}"})
                print(f"  {w:6s} kv={kv:5s} FAIL {type(e).__name__}", flush=True)
                continue
            rows.append({"kv": kv, "weight": w, "tag": tag,
                         "bpw": ps._BPW.get(w), "n": sc.n,
                         "structured": sc.structured, "coerced": sc.coerced,
                         "malformed": sc.malformed,
                         "validity": sc.validity_rate,
                         "exactness": sc.exactness,
                         "wall_s": round(time.time() - t0, 1)})
            print(f"  {w:6s} kv={kv:5s} validity={sc.validity_rate:.2f} "
                  f"exact={sc.exactness:.2f} ({rows[-1]['wall_s']}s)", flush=True)

    # THE INTERACTION, computed here rather than left to a reader. The question
    # is not "is q2_K worse" -- both marginals already say so -- it is whether
    # the KV penalty DEPENDS on the weight quant.
    def cell(w, kv):
        return next((r for r in rows if r.get("weight") == w and r.get("kv") == kv
                     and "validity" in r), None)
    out = {"ts": datetime.datetime.now(datetime.UTC).isoformat(),
           "model": MODEL, "ctx": CTX, "weights": list(WEIGHTS), "kvs": list(KVS),
           "rows": rows}
    _c = {(w, kv): cell(w, kv) for w in WEIGHTS for kv in KVS}
    if all(_c.values()):
        pen = {w: _c[(w, KVS[0])]["validity"] - _c[(w, KVS[1])]["validity"]
               for w in WEIGHTS}
        out["kv_penalty_by_weight"] = pen
        out["interaction"] = pen[WEIGHTS[0]] - pen[WEIGHTS[1]]
        # The battery is 6 calls, so one call is 1/6 = 0.167 of validity. An
        # interaction smaller than that is a difference the instrument cannot
        # resolve -- the one-cell floor (SPEC 145), in this instrument's units.
        _floor = 1.0 / max(_c[(WEIGHTS[0], KVS[0])]["n"], 1)
        out["one_call_floor"] = _floor
        out["resolvable"] = abs(out["interaction"]) > _floor
        out["reading"] = (
            "the axes INTERACT: the KV penalty differs by weight quant by more "
            "than one battery call, so three marginals could not have answered "
            "this" if out["resolvable"] else
            "no resolvable interaction: the KV penalty is the same at both ends "
            "of the weight ladder to within one battery call, so the three "
            "marginals were sufficient -- which is a result, not a caveat")
    else:
        out["reading"] = ("incomplete: at least one corner did not score, so the "
                          "interaction is not computed rather than computed from "
                          "three corners")
    # RESTORE BEFORE REPORTING, and restore even if scoring threw: a daemon
    # left on a probe's KV setting outlives the probe, and the rows that follow
    # carry no field that would show it.
    print(f"[cross] restoring OLLAMA_KV_CACHE_TYPE={DEFAULT_KV}", flush=True)
    out["restored_kv"] = DEFAULT_KV if restart_with(DEFAULT_KV) else None
    if out["restored_kv"] is None:
        out["notes"].append("RESTORE FAILED: the daemon did not come back on "
                            f"{DEFAULT_KV}; do not run a grid until it does")
    OUT.write_text(json.dumps(out, indent=2))
    print(json.dumps({k: out[k] for k in
                      ("kv_penalty_by_weight", "interaction", "resolvable", "reading")
                      if k in out}, indent=2), flush=True)
    return 0 if all(_c.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
