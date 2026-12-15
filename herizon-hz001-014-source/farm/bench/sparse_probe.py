"""Instrumented run of the sparse-MoE arm — SPEC 4.2's actual question.

`require_fit` refuses arms 19/20 on this box, and that refusal was recorded as
the answer: a 30B-A3B at Q4 is 18.5 GB against a 16.3 GB card, so it cannot be
resident.  That is a true and useful result, but it is NOT the deliverable.

SPEC 4.2 asks a different question, and it is answerable:

    dense efficiency  — how much capability can 16 GB of RESIDENT weights produce?
    sparse efficiency — how much can 16 GB + OFFLOAD produce while activating few
                        parameters per token?

The MoE *does* run: measured 85.2 tok/s at 76.2% resident (SPEC 14).  So the
experiment is not "does it fit" but "what does the 23.8% that does not fit
cost?"  Because the operator's standing constraint is *do not hammer the CPU*,
the two instruments that matter are PCIe traffic and per-core CPU — a sparse
model can look spectacular on active-parameter count and still lose on this box
because expert movement destroys latency.

Deliberately bypasses the admission gate, and records that it did.  Nothing here
may be pooled with the dense leaderboard (`dense=False`).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import os
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from farm import config  # noqa: E402
from farm.bench.measure_models import _probe_prompt, generate, load_only, unload_all  # noqa: E402
from farm.telemetry import Sampler, gpu_sample  # noqa: E402

NVSMI = "/mnt/c/Windows/System32/nvidia-smi.exe"


class PCIeSampler:
    """nvidia-smi dmon rx/tx, in MB/s.

    `dmon` is the only source that reports PCIe throughput; the per-GPU query
    interface does not expose it.  Sampled on a thread because dmon streams."""

    def __init__(self) -> None:
        self.rx: list[int] = []
        self.tx: list[int] = []
        self._stop = threading.Event()
        self._t: threading.Thread | None = None
        self.error: str | None = None

    def _run(self) -> None:
        try:
            p = subprocess.Popen([NVSMI, "dmon", "-s", "t", "-d", "1"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"
            return
        try:
            for line in p.stdout:  # type: ignore[union-attr]
                if self._stop.is_set():
                    break
                parts = line.split()
                if len(parts) >= 3 and parts[0].isdigit():
                    try:
                        self.rx.append(int(parts[1]))
                        self.tx.append(int(parts[2]))
                    except ValueError:
                        pass
        finally:
            p.kill()

    def __enter__(self) -> "PCIeSampler":
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        if self._t:
            self._t.join(timeout=3)

    def summary(self) -> dict:
        def s(xs):
            return {"peak_mb_s": max(xs), "mean_mb_s": round(sum(xs) / len(xs), 1),
                    "n": len(xs)} if xs else {"peak_mb_s": None, "mean_mb_s": None, "n": 0}
        return {"rx": s(self.rx), "tx": s(self.tx), "error": self.error,
                "note": ("rx = host->device. Sustained rx during GENERATION (not load) is expert "
                         "weights being paged in per token, which is the sparse-offload tax.")}


def percore_cpu(seconds: float) -> dict:
    """Per-core CPU of the machine ACTUALLY running inference (SPEC 87.1).

    This used to call `psutil.cpu_percent(percpu=True)`. psutil runs inside WSL
    and reports the **Linux VM**; Ollama is a **Windows** process. So it sampled
    an idle VM watching another OS work, published `max_core: 4.3%`, and FINDINGS
    §4 concluded the CPU constraint was "satisfied completely". Measured through
    the Windows counter over the same generations: ~52-58% mean with ~10 of 16
    cores above 50%. The offload hammers the CPU; the probe was aimed at the
    wrong machine.

    psutil is kept only as a labelled cross-check, never as the answer.
    """
    win = _windows_percore(seconds)
    out: dict = dict(win)
    try:
        import psutil
        psutil.cpu_percent(percpu=True)
        time.sleep(0.5)
        out["wsl_psutil_per_core"] = psutil.cpu_percent(percpu=True)
        out["wsl_psutil_note"] = ("WSL VM only -- NOT the inference host. "
                                  "Recorded for contrast, never as the reading.")
    except ImportError:
        pass
    return out


_PWSH = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


def _windows_percore(seconds: float) -> dict:
    """Windows `\\Processor(*)\\% Processor Time`, one sample per core.

    Returns `{"error": ...}` rather than zeros when unavailable: a zero here
    reads as "the CPU is idle", which is the precise wrong conclusion this
    function exists to prevent.
    """
    import subprocess
    if not os.path.exists(_PWSH):
        return {"error": "powershell unavailable -- CPU NOT MEASURED"}
    cmd = ("(Get-Counter '\\Processor(*)\\% Processor Time' -SampleInterval "
           f"{max(int(min(seconds, 3.0)), 1)} -MaxSamples 1).CounterSamples | "
           "Where-Object { $_.InstanceName -ne '_total' } | "
           "ForEach-Object { '{0:N1}' -f $_.CookedValue }")
    try:
        r = subprocess.run([_PWSH, "-NoProfile", "-Command", cmd],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"error": f"windows counter failed: {type(e).__name__}"}
    per = []
    for line in r.stdout.replace("\r", "").splitlines():
        line = line.strip()
        if line:
            try:
                per.append(float(line))
            except ValueError:
                pass
    if not per:
        return {"error": "windows counter returned no cores -- CPU NOT MEASURED"}
    return {"per_core": per, "max_core": max(per),
            "mean_core": round(sum(per) / len(per), 1),
            "cores_above_50pct": sum(1 for c in per if c > 50),
            "lens": "windows-perf-counter",
            "note": "operator constraint is 'do not hammer the CPU' -- but read "
                    "cores_above_50pct, not max_core: an MoE offload spreads "
                    "across many cores rather than pinning one."}


def run(model_key: str, num_ctx: int = 8192, num_predict: int = 256) -> dict:
    spec = config.MODELS[model_key]
    unload_all()
    idle_used, idle_free, _ = gpu_sample()

    t0 = time.time()
    load_s, entry, err = load_only(spec.tag, num_ctx)
    out: dict = {
        "model_key": model_key, "tag": spec.tag, "num_ctx": num_ctx,
        "dense": False,
        "admission_gate": "BYPASSED — SPEC 4.2 asks what offload COSTS, which the gate "
                          "cannot answer by refusing",
        "idle_vram_used_mib": idle_used, "load_s": round(load_s, 1),
    }
    if err or entry is None:
        out["status"] = "LOAD_FAILED"
        out["error"] = err
        return out

    size_mib = entry.get("size", 0) // 1048576
    vram_mib = entry.get("size_vram", 0) // 1048576
    out.update({
        "size_total_mib": size_mib, "size_vram_mib": vram_mib,
        "resident_fraction": round(vram_mib / size_mib, 3) if size_mib else None,
        "offloaded_mib": size_mib - vram_mib,
    })

    with PCIeSampler() as pcie, Sampler(interval=0.25, baseline_vram=idle_used) as smp:
        res = generate(spec.tag, _probe_prompt(int(num_ctx * 0.5)), num_ctx,
                       num_predict=num_predict)
        cpu = percore_cpu(3.0)

    tel = smp.summary()
    out.update({
        "status": "OK",
        "gen_tok_s": (round(res["eval_count"] / (res["eval_duration"] / 1e9), 2)
                      if res.get("eval_duration") and res.get("eval_count") else None),
        "ttft_ms": round(res.get("_ttft_ms") or 0.0, 1) or None,
        "output_tokens": res.get("eval_count"),
        "wall_s": round(res.get("_wall_s", 0.0), 1),
        "pcie": pcie.summary(),
        "cpu": cpu,
        "telemetry": tel,
        "total_s": round(time.time() - t0, 1),
    })
    unload_all()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--models", nargs="*", default=["moe-30b-a3b"])
    ap.add_argument("--ctx", type=int, default=8192)
    ap.add_argument("--compare", default="qwen35-4b",
                    help="dense model to compare the sparse tax against")
    ap.add_argument("--out", default="results/sparse_probe.json")
    args = ap.parse_args()

    results = []
    for mk in args.models + ([args.compare] if args.compare else []):
        print(f"[sparse] {mk} @ {args.ctx}...", flush=True)
        r = run(mk, num_ctx=args.ctx)
        print(f"         status={r.get('status')} resident={r.get('resident_fraction')} "
              f"tok/s={r.get('gen_tok_s')} pcie_rx_peak={r.get('pcie',{}).get('rx',{}).get('peak_mb_s')} "
              f"cpu_max_core={r.get('cpu',{}).get('max_core')}", flush=True)
        results.append(r)

    Path(args.out).write_text(json.dumps(results, indent=2))
    print(f"\n[sparse] wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
