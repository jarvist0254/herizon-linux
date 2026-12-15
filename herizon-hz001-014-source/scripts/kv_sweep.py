"""KV-cache quant axis — the second half of the precision sweep (SPEC 11.2).

KV quant is a SEPARATE lever from weight quant and often the better one: weights
are a fixed cost paid once, while KV grows linearly with context AND with the
number of concurrent agents.  On a 3-agent recipe at 32K, halving KV can free
more VRAM than dropping every weight a full bit.

`OLLAMA_KV_CACHE_TYPE` is a PER-DAEMON setting, so each rung needs a restart.
That is why this cannot run alongside the tournament and why it is measured here
in one bounded pass: restart, load at a long context, read the runtime's own
accounting, score the tool battery, move on.

The KV effect is only visible at LONG context -- at 4K the cache is a rounding
error.  Measured at 32K, where SPEC 13 showed KV dominating the footprint.
"""
import subprocess, sys, json, time, datetime, pathlib, urllib.request
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm/scripts')
from farm import config
from farm.bench import precision_sweep as ps
from farm.bench.measure_models import _ps as _ps_models

PS1 = r'E:\python_gpu\local_ai_farm\scripts\start_ollama.ps1'
POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
MODEL = "qwen35-4b"
CTX = 32768
OUT = pathlib.Path('/mnt/e/python_gpu/local_ai_farm/results/kv_sweep.json')


def restart_with(kv_type: str) -> bool:
    """Restart the daemon with a given KV type.

    Deliberately does NOT call start_ollama.ps1: that script ends with an
    Invoke-WebRequest health check which blocks, so driving it from here hangs
    for the full timeout and the rung is lost.  Same trap as Iteration 1.
    Start-Process returns immediately; readiness is established by polling
    /api/version below, which is the check that actually matters."""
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
        pass  # Start-Process should not block; if it did, the poll below decides
    for _ in range(40):
        try:
            urllib.request.urlopen(f"http://{config.OLLAMA_HOST}/api/version", timeout=3)
            return True
        except Exception:
            time.sleep(2)
    return False


rows = []
for kv in ("f16", "q8_0", "q4_0"):
    print(f"[kv] restarting daemon with OLLAMA_KV_CACHE_TYPE={kv}", flush=True)
    if not restart_with(kv):
        print(f"[kv] {kv}: daemon did not come back", flush=True)
        rows.append({"kv_type": kv, "status": "DAEMON_DOWN"}); continue
    from farm.bench.measure_models import load_only, unload_all
    unload_all()
    tag = config.MODELS[MODEL].tag
    _, entry, err = load_only(tag, CTX)
    if err or entry is None:
        rows.append({"kv_type": kv, "status": "LOAD_FAILED", "error": err})
        print(f"[kv] {kv}: LOAD_FAILED {str(err)[:80]}", flush=True); continue
    vram = entry.get("size_vram", 0) // 1048576

    # A reading below the model's own weight floor is impossible, not a KV saving.
    # `/api/ps` can answer while the daemon is still paging weights in after a
    # restart, and the partial figure is indistinguishable from a real one except
    # that it violates a bound we already measured. Re-read until it settles.
    floor = config.MODELS[MODEL].weights_mib
    for _ in range(20):
        if vram >= floor:
            break
        time.sleep(3)
        again = next((m for m in _ps_models() if m["name"] == tag), None)
        if again:
            vram = again.get("size_vram", 0) // 1048576
    settled = vram >= floor

    sc = ps.score_tool_calls(tag, num_ctx=4096)
    rows.append({"kv_type": kv, "status": "OK" if settled else "SUSPECT_PARTIAL_LOAD",
                 "model": MODEL, "ctx": CTX,
                 "vram_mib": vram, "weight_floor_mib": floor,
                 "below_weight_floor": not settled,
                 "exactness": sc.exactness, "validity": sc.validity_rate, "n": sc.n})
    print(f"[kv] {kv:5s} vram@{CTX}={vram:5d} MiB  exact={sc.exactness:.2f} "
          f"valid={sc.validity_rate:.2f}", flush=True)
    OUT.write_text(json.dumps({"ts": datetime.datetime.now(datetime.UTC).isoformat(),
                               "model": MODEL, "ctx": CTX, "rows": rows}, indent=2))

ok = [r for r in rows if r.get("status") == "OK"]
if len(ok) >= 2:
    base = max(ok, key=lambda r: r["vram_mib"])
    best = min(ok, key=lambda r: r["vram_mib"])
    print(f"\nheaviest KV: {base['kv_type']} {base['vram_mib']} MiB  exact={base['exactness']:.2f}")
    print(f"lightest KV: {best['kv_type']} {best['vram_mib']} MiB  exact={best['exactness']:.2f}")
    print(f"saving: {base['vram_mib']-best['vram_mib']} MiB "
          f"for {best['exactness']-base['exactness']:+.2f} exactness")
# leave the daemon on the project default
restart_with("q8_0")
print("done", flush=True)
