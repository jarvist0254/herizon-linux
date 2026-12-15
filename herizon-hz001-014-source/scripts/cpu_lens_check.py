#!/usr/bin/env python3
"""Which CPU does the sparse probe actually measure? (SPEC §87.3)

`farm/bench/sparse_probe.py` reports per-core CPU via `psutil` -- which runs
inside WSL and therefore describes the **Linux VM**. Ollama is a **Windows**
process. If those two disagree during a generation that is known to be
CPU-heavy, then the published "CPU max core 4.3%" describes an idle VM watching
someone else work, and FINDINGS §4's "the CPU constraint is satisfied
completely" is an artifact of the lens, not a property of the model.

Both lenses are sampled over the SAME generation, so neither can be excused as
having looked at a different moment.
"""
from __future__ import annotations
import json, pathlib, statistics, subprocess, sys, threading, time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from farm.bench.offload_probe import OffloadProbe                    # noqa: E402
from scripts.sparse_probe import generate, host                      # noqa: E402


def wsl_lens(stop: threading.Event, out: list) -> None:
    try:
        import psutil
    except ImportError:
        out.append({"error": "psutil unavailable"})
        return
    psutil.cpu_percent(percpu=True)
    while not stop.is_set():
        time.sleep(1.0)
        out.append(psutil.cpu_percent(percpu=True))


def main() -> int:
    base = f"http://{host()}:11434"
    model, ngpu = "qwen3:30b-a3b", 24
    print(f"generating on {model} (num_gpu={ngpu}) with both CPU lenses live")
    stop = threading.Event()
    wsl: list = []
    t = threading.Thread(target=wsl_lens, args=(stop, wsl), daemon=True)
    with OffloadProbe() as probe:
        generate(base, model, 8, 900, ngpu)          # untimed warm-up
        time.sleep(2)
        t.start()
        t0 = time.time()
        d = generate(base, model, 192, 900, ngpu)
        t1 = time.time()
        stop.set(); t.join(timeout=3)
        w = probe.window("dual-lens", t0, t1)

    flat = [c for s in wsl if isinstance(s, list) for c in s]
    wsl_max = max(flat) if flat else None
    wsl_mean = round(statistics.mean(flat), 1) if flat else None
    n = d.get("eval_count") or 0
    dur = (d.get("eval_duration") or 0) / 1e9

    res = {
        "model": model, "num_gpu": ngpu,
        "tok_s": round(n / dur, 2) if dur else None,
        "windows_cpu_mean_pct": w.cpu_mean_pct,
        "windows_cpu_peak_core_pct": w.cpu_peak_core_pct,
        "windows_cores_busy_mean": w.cores_busy_mean,
        "windows_n_cores": w.n_cores,
        "wsl_psutil_mean_pct": wsl_mean,
        "wsl_psutil_max_core_pct": wsl_max,
        "wsl_samples": len(wsl),
        "verdict": None,
    }
    if wsl_max is not None and w.cpu_peak_core_pct is not None:
        res["verdict"] = ("LENS_DISAGREE — psutil/WSL is not measuring the "
                          "process doing the work"
                          if w.cpu_peak_core_pct > 3 * max(wsl_max, 1e-6)
                          else "lenses agree")
    p = ROOT / "results/cpu_lens_check.json"
    p.write_text(json.dumps(res, indent=2))
    for k, v in res.items():
        print(f"  {k:28s} {v}")
    print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
