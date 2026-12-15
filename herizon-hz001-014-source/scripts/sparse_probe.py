#!/usr/bin/env python3
"""Measure what the sparse MoE arm actually costs on a 16 GiB card (SPEC §4.2).

`qwen3:30b-a3b` is 18.56 GB of stored weights against 16 GiB of VRAM, so it
cannot be resident. "3B activated" describes the arithmetic, not the residency:
the experts still have to arrive from somewhere for every token. This script
measures where that traffic goes, against a dense control that DOES fit, so the
sparse arm's cost is attributed to a bus rather than inferred from a slowdown.

Run order matters. The dense control runs first, on a warm daemon, so its
numbers describe steady-state generation rather than a load transient; then the
sparse model is loaded (evicting it) and measured the same way. Each model is
given an untimed warm-up generation whose window is discarded -- otherwise the
one-off weight load lands inside the measured window and every byte of it is
misattributed to per-token streaming, which would overstate the very effect
this script exists to size.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from farm.bench.offload_probe import OffloadProbe, Window, dump   # noqa: E402

PROMPT = ("Write a Python function `merge_intervals(intervals)` that merges "
          "overlapping intervals and returns them sorted by start. Include a "
          "short docstring and three assert-based tests. Explain your approach "
          "in two sentences first.")


def host() -> str:
    out = subprocess.run(["ip", "route", "show", "default"],
                         capture_output=True, text=True).stdout.split()
    return out[2] if len(out) > 2 else "127.0.0.1"


def generate(base: str, model: str, num_predict: int, timeout: int,
             num_gpu: int | None = None) -> dict:
    import urllib.request
    opts = {"num_predict": num_predict, "temperature": 0.0, "num_ctx": 4096}
    # Ollama's AUTOMATIC split crashes this model on a 16 GiB card
    # ("llama-server process has terminated: NTSTATUS 0xffffffff"). An explicit
    # cap loads and generates fine, so the arm is schedulable and the default
    # is the defect -- recorded rather than worked around silently.
    if num_gpu is not None:
        opts["num_gpu"] = num_gpu
    body = json.dumps({
        "model": model, "prompt": PROMPT, "stream": False, "options": opts,
    }).encode()
    req = urllib.request.Request(f"{base}/api/generate", data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    d["_wall_s"] = time.time() - t0
    return d


def measure(probe: OffloadProbe, base: str, model: str, label: str,
            num_predict: int, timeout: int,
            num_gpu: int | None = None) -> tuple[Window, dict]:
    # Untimed warm-up: pays the weight load so it cannot be counted as streaming.
    try:
        generate(base, model, 8, timeout, num_gpu)
    except Exception as e:
        print(f"  {label}: warm-up failed: {e}", file=sys.stderr)
    time.sleep(2)
    t0 = time.time()
    try:
        d = generate(base, model, num_predict, timeout, num_gpu)
    except Exception as e:
        t1 = time.time()
        w = probe.window(label, t0, t1)
        w.note = (w.note + f" GENERATE_FAILED:{type(e).__name__}").strip()
        return w, {"error": str(e)}
    t1 = time.time()
    w = probe.window(label, t0, t1)
    n = d.get("eval_count") or 0
    dur = (d.get("eval_duration") or 0) / 1e9
    stats = {
        "model": model, "eval_count": n,
        "tok_s": round(n / dur, 2) if dur > 0 else None,
        "wall_s": round(d.get("_wall_s", 0), 1),
        "load_ns": d.get("load_duration"),
    }
    return w, stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sparse", default="qwen3:30b-a3b")
    ap.add_argument("--dense", default="qwen3.5:4b")
    ap.add_argument("--num-predict", type=int, default=128)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--gpu-layers", default="48,36,24,12,0",
                    help="num_gpu sweep for the sparse model; 0 = all CPU")
    ap.add_argument("--out", default="results/sparse_offload.json")
    a = ap.parse_args()

    base = f"http://{host()}:11434"
    print(f"daemon {base}")
    windows: list[Window] = []
    stats: list[dict] = []
    with OffloadProbe() as probe:
        # Idle floor first: PCIe is never zero on a desktop (the display alone
        # moves hundreds of MB/s), so a raw rx number means nothing without it.
        t0 = time.time(); time.sleep(8); t1 = time.time()
        w = probe.window("idle-floor", t0, t1)
        windows.append(w)
        floor = w.rx_mean_mbs or 0.0
        print(f"  idle-floor      rx={w.rx_mean_mbs} MB/s  cpu={w.cpu_mean_pct}%  "
              f"busy_cores={w.cores_busy_mean}")

        w, s = measure(probe, base, a.dense, "dense-control",
                       a.num_predict, a.timeout, None)
        windows.append(w); stats.append(s)
        print(f"  {'dense-control':22s} rx={w.rx_mean_mbs} cpu={w.cpu_mean_pct}% "
              f"busy={w.cores_busy_mean} tok/s={s.get('tok_s')} {w.note}")

        # The sweep IS the instrument. One offloaded run tells you it is slow;
        # a monotone series in num_gpu tells you the slowness is the offload.
        for ng in [int(x) for x in a.gpu_layers.split(",") if x.strip() != ""]:
            label = f"sparse-ngpu-{ng}"
            print(f"  {label} ...", flush=True)
            w, s = measure(probe, base, a.sparse, label,
                           a.num_predict, a.timeout, ng)
            s["num_gpu"] = ng
            s["rx_above_floor_mbs"] = (round(w.rx_mean_mbs - floor, 1)
                                       if w.rx_mean_mbs is not None else None)
            windows.append(w); stats.append(s)
            print(f"  {label:22s} rx={w.rx_mean_mbs} (+{s['rx_above_floor_mbs']} "
                  f"over floor) cpu={w.cpu_mean_pct}% busy={w.cores_busy_mean} "
                  f"tok/s={s.get('tok_s')} {w.note}")

    out = ROOT / a.out
    out.write_text(json.dumps(
        {"idle_floor_rx_mbs": floor,
         "windows": [w.__dict__ for w in windows], "stats": stats,
         "num_predict": a.num_predict}, indent=2))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
