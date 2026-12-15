"""GPU / CPU telemetry sampler.

Every recipe run is wrapped in a Sampler so that the benchmark can report the
hardware-efficiency half of the metric set: peak VRAM, average VRAM, CPU
utilisation, and (from the client side) context consumed.

nvidia-smi is invoked through the Windows binary because the WSL passthrough
cannot see Windows compute processes (verified 2026-08-27: WSL reported
"No running processes found" while 7,385 MiB was in use).
"""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from statistics import mean

_NVSMI_CANDIDATES = [
    "/mnt/c/Windows/System32/nvidia-smi.exe",
    "/mnt/c/Program Files/NVIDIA Corporation/NVSMI/nvidia-smi.exe",
    "nvidia-smi",
]


def _nvsmi() -> str:
    for c in _NVSMI_CANDIDATES:
        if c == "nvidia-smi":
            found = shutil.which(c)
            if found:
                return found
        elif shutil.os.path.exists(c):
            return c
    raise RuntimeError("nvidia-smi not found")


NVSMI = None
POWER_SUPPORTED: bool | None = None   # None = not probed yet, False = query unsupported


def _gpu_sample_full() -> tuple[int, int, int, float | None]:
    """(used_mib, free_mib, util_pct, power_w).

    power.draw rides along in the SAME nvidia-smi call as the memory query: a
    second subprocess per sample would double the sampler's own CPU cost, and
    CPU is a scored axis here (SPEC 10.1).  Cards that do not expose power
    report `[N/A]`; we record None and never estimate -- an invented watt-hour
    would silently corrupt S/Wh, which decides the always-on-daemon winner.
    """
    global NVSMI, POWER_SUPPORTED
    if NVSMI is None:
        NVSMI = _nvsmi()
    out = subprocess.run(
        [NVSMI, "--query-gpu=memory.used,memory.free,utilization.gpu,power.draw",
         "--format=csv,noheader,nounits", "-i", "0"],
        capture_output=True, text=True, timeout=15,
    ).stdout.strip().splitlines()[0]
    parts = [x.strip() for x in out.split(",")]
    used, free, util = (int(float(x)) for x in parts[:3])
    power: float | None = None
    if len(parts) > 3:
        try:
            power = float(parts[3])
        except ValueError:      # "[N/A]" / "[Not Supported]"
            power = None
    POWER_SUPPORTED = power is not None
    return used, free, util, power


def gpu_sample() -> tuple[int, int, int]:
    """(used_mib, free_mib, util_pct) for GPU 0.  Frozen INTERFACES signature."""
    used, free, util, _p = _gpu_sample_full()
    return used, free, util


def gpu_power_w() -> float | None:
    """Instantaneous board power draw in watts, or None if unsupported."""
    return _gpu_sample_full()[3]


def trapezoid(ts: list[float], ys: list[float]) -> float:
    """Integral of an irregularly-sampled series.  Trapezoid, not rectangle:
    the sampler tick jitters under load, so rectangles bias every integral in
    the same direction as the thing being measured (heavier load -> slower
    ticks -> larger error).  Returns 0.0 for <2 points."""
    if len(ts) < 2 or len(ts) != len(ys):
        return 0.0
    total = 0.0
    for i in range(1, len(ts)):
        dt = ts[i] - ts[i - 1]
        if dt <= 0:
            continue
        total += 0.5 * (ys[i] + ys[i - 1]) * dt
    return total


def free_vram_mib() -> int:
    return gpu_sample()[1]


@dataclass
class Trace:
    vram_used: list[int] = field(default_factory=list)
    gpu_util: list[int] = field(default_factory=list)
    cpu_pct: list[float] = field(default_factory=list)
    # Added 2026-08-27 for the tournament metric schema (SPEC 6).  Wall-clock
    # stamps are what make vram_seconds and power_wh integrals rather than
    # sample counts x a nominal interval -- the interval is never honoured
    # exactly once nvidia-smi is queued behind a busy GPU.
    t: list[float] = field(default_factory=list)
    power_w: list[float | None] = field(default_factory=list)
    ram_mib: list[float] = field(default_factory=list)
    t_start: float = 0.0
    t_end: float = 0.0

    @property
    def wall_s(self) -> float:
        return round(self.t_end - self.t_start, 3)

    def summary(self) -> dict:
        def _stat(xs):
            return {"peak": max(xs), "avg": round(mean(xs), 1)} if xs else {"peak": 0, "avg": 0.0}

        return {
            "wall_s": self.wall_s,
            "vram_mib": _stat(self.vram_used),
            "gpu_util_pct": _stat(self.gpu_util),
            "cpu_pct": _stat(self.cpu_pct),
            "samples": len(self.vram_used),
        }


class Sampler:
    """Context manager that polls GPU+CPU on a background thread."""

    def __init__(self, interval: float = 0.5, baseline_vram: int | None = None):
        self.interval = interval
        self.trace = Trace()
        self._stop = threading.Event()
        self._thr: threading.Thread | None = None
        self.baseline_vram = baseline_vram

    def _loop(self) -> None:
        try:
            import psutil
        except ImportError:
            psutil = None
        proc = psutil.Process() if psutil else None
        if psutil:
            psutil.cpu_percent(interval=None)  # prime
        while not self._stop.is_set():
            try:
                used, _free, util, power = _gpu_sample_full()
                self.trace.t.append(time.time())
                self.trace.vram_used.append(used)
                self.trace.gpu_util.append(util)
                self.trace.power_w.append(power)
                if psutil:
                    self.trace.cpu_pct.append(psutil.cpu_percent(interval=None))
                    self.trace.ram_mib.append(_tree_rss_mib(proc))
            except Exception:
                pass
            self._stop.wait(self.interval)

    def __enter__(self) -> "Sampler":
        if self.baseline_vram is None:
            try:
                self.baseline_vram = gpu_sample()[0]
            except Exception:
                self.baseline_vram = 0
        self.trace.t_start = time.time()
        self._thr = threading.Thread(target=self._loop, daemon=True)
        self._thr.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        if self._thr:
            self._thr.join(timeout=3)
        self.trace.t_end = time.time()

    def summary(self) -> dict:
        s = self.trace.summary()
        base = self.baseline_vram or 0
        s["vram_baseline_mib"] = self.baseline_vram
        s["vram_attributable_mib"] = {
            "peak": max(0, s["vram_mib"]["peak"] - base),
            "avg": round(max(0.0, s["vram_mib"]["avg"] - base), 1),
        }
        s.update(integrals(self.trace, baseline_vram=base))
        s["ram_mib"] = round(max(self.trace.ram_mib), 1) if self.trace.ram_mib else None
        s["interval_s"] = self.interval
        return s

    def raw_trace(self) -> dict:
        """The unreduced series.  Stored alongside every tournament row so any
        later ratio recomputes without re-running the tournament (SPEC 10.5)."""
        return {
            "t": list(self.trace.t),
            "vram_used_mib": list(self.trace.vram_used),
            "gpu_util_pct": list(self.trace.gpu_util),
            "cpu_pct": list(self.trace.cpu_pct),
            "power_w": list(self.trace.power_w),
            "vram_baseline_mib": self.baseline_vram,
        }


def _tree_rss_mib(proc) -> float:
    """RSS of the harness process tree in MiB.

    CAVEAT recorded in every row: inference runs in the WINDOWS Ollama process,
    which a WSL psutil cannot see.  This number is the orchestrator/tool/pytest
    side only -- host RAM held by model weights is NOT included.
    """
    if proc is None:
        return 0.0
    total = 0.0
    try:
        total = proc.memory_info().rss
        for c in proc.children(recursive=True):
            try:
                total += c.memory_info().rss
            except Exception:
                pass
    except Exception:
        return 0.0
    return total / (1024 * 1024)


def integrals(trace: "Trace", *, baseline_vram: int = 0,
              util_active_pct: int = 5) -> dict:
    """The resource integrals of SPEC 6, computed from the raw trace.

    `vram_seconds` is stored in MiB*s (raw) AND GiB*s; `gpu_seconds_active` is
    wall seconds with GPU utilisation above the activity floor, which is the
    honest denominator for S/GPU-min (SPEC 6 writes that denominator as
    "vram_seconds at util>5%", conflating a MiB*s integral with minutes -- both
    quantities are therefore stored separately rather than silently picked).
    """
    ts, vram, util, power = trace.t, trace.vram_used, trace.gpu_util, trace.power_w
    attributable = [max(0.0, v - baseline_vram) for v in vram]
    vram_seconds = trapezoid(ts, attributable)
    vram_seconds_total = trapezoid(ts, [float(v) for v in vram])

    active_s = 0.0
    for i in range(1, len(ts)):
        dt = ts[i] - ts[i - 1]
        if dt > 0 and (util[i] > util_active_pct or util[i - 1] > util_active_pct):
            active_s += dt

    have_power = [p for p in power if p is not None]
    if len(have_power) >= 2 and len(have_power) == len(power):
        power_wh = trapezoid(ts, [float(p) for p in power]) / 3600.0
        power_supported = True
    else:
        power_wh = None
        power_supported = bool(have_power) and False

    return {
        "vram_seconds": round(vram_seconds, 3),
        "vram_gb_seconds": round(vram_seconds / 1024.0, 4),
        "vram_seconds_total_mib": round(vram_seconds_total, 3),
        "gpu_seconds_active": round(active_s, 3),
        "power_wh": (round(power_wh, 6) if power_wh is not None else None),
        "power_supported": power_supported,
        "power_w": ({"peak": max(have_power), "avg": round(sum(have_power) / len(have_power), 1)}
                    if have_power else None),
    }


if __name__ == "__main__":
    import json
    with Sampler(interval=0.25) as s:
        time.sleep(2)
    print(json.dumps(s.summary(), indent=2))
