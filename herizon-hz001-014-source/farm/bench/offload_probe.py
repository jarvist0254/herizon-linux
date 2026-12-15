"""PCIe and per-core CPU instrumentation for the sparse MoE arms (SPEC §4.2).

Arm 19's registry note has claimed "PCIe + per-core CPU instrumented" since the
arm was declared, but no PCIe measurement existed anywhere in the harness. The
runner infers offload from a *heuristic* -- a >=2x tok/s drop with flat VRAM --
which is an inference, not an instrument, and the whole point of the sparse arm
is that its cost lives on a bus the dense arms never touch.

A 30B-A3B MoE cannot fit 16 GiB. Its experts stream, so the discriminating
signature is:

  * sustained PCIe **rx** long after weight load has finished, and
  * several CPU cores busy at once, doing the layers that did not fit,

against a dense model that fits, where rx falls to idle once loaded and CPU
stays near one core of orchestration. That contrast is the measurement; a
tok/s drop alone cannot distinguish "streaming experts" from "thermally
throttled" or "thrashing a too-small context".

Inference runs in the Windows Ollama daemon, so neither number is visible from
WSL's own /proc: PCIe comes from `nvidia-smi dmon -s t` and per-core CPU from
the Windows `\\Processor(*)\\% Processor Time` counter. Both are sampled by
long-lived streaming subprocesses and attributed to cells offline by wall-clock
window, so probe startup cost is paid once rather than per cell.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

NVSMI = "/mnt/c/Windows/System32/cmd.exe"
PWSH = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


@dataclass
class Sample:
    t: float
    rx_mbs: float | None = None
    tx_mbs: float | None = None
    cores: list[float] = field(default_factory=list)


@dataclass
class Window:
    """What the probe measured over one bracketed interval."""
    label: str
    t0: float
    t1: float
    n_pcie: int = 0
    n_cpu: int = 0
    rx_mean_mbs: float | None = None
    rx_peak_mbs: float | None = None
    tx_mean_mbs: float | None = None
    rx_total_mib: float | None = None
    cpu_mean_pct: float | None = None
    cpu_peak_core_pct: float | None = None
    cores_busy_mean: float | None = None      # cores above BUSY_PCT, averaged
    n_cores: int | None = None
    note: str = ""

    @property
    def duration_s(self) -> float:
        return self.t1 - self.t0


BUSY_PCT = 50.0


class OffloadProbe:
    """Streams PCIe and per-core CPU in the background; slices by time window.

    Deliberately fail-soft: if a telemetry source is unavailable the affected
    fields stay `None` and `note` says which. A missing instrument must read as
    missing, never as a zero -- a zero here would look like "no offload", which
    is the exact wrong conclusion.
    """

    def __init__(self, hz: float = 1.0) -> None:
        self.hz = hz
        self._samples: list[Sample] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.notes: list[str] = []

    # -- collectors ------------------------------------------------------
    def _pcie_loop(self) -> None:
        if not Path(NVSMI).exists():
            self.notes.append("pcie:no-cmd.exe")
            return
        try:
            p = subprocess.Popen(
                [NVSMI, "/c", f"nvidia-smi dmon -s t -d {max(int(1/self.hz),1)}"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError as e:
            self.notes.append(f"pcie:spawn-failed:{e}")
            return
        assert p.stdout is not None
        for line in p.stdout:
            if self._stop.is_set():
                break
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 3:
                continue
            try:
                rx, tx = float(parts[1]), float(parts[2])
            except ValueError:
                continue          # '-' when the counter is briefly unavailable
            with self._lock:
                self._samples.append(Sample(time.time(), rx_mbs=rx, tx_mbs=tx))
        try:
            p.terminate()
        except Exception:
            pass

    def _cpu_loop(self) -> None:
        if not Path(PWSH).exists():
            self.notes.append("cpu:no-powershell")
            return
        cmd = ("Get-Counter '\\Processor(*)\\% Processor Time' "
               f"-SampleInterval {max(int(1/self.hz),1)} -Continuous | "
               "ForEach-Object { ($_.CounterSamples | Where-Object "
               "{ $_.InstanceName -ne '_total' } | ForEach-Object "
               "{ '{0:N1}' -f $_.CookedValue }) -join ',' }")
        try:
            p = subprocess.Popen([PWSH, "-NoProfile", "-Command", cmd],
                                 stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, text=True)
        except OSError as e:
            self.notes.append(f"cpu:spawn-failed:{e}")
            return
        assert p.stdout is not None
        for line in p.stdout:
            if self._stop.is_set():
                break
            line = line.strip().replace("\r", "")
            if not line or "," not in line:
                continue
            try:
                cores = [float(x) for x in line.split(",") if x]
            except ValueError:
                continue
            with self._lock:
                self._samples.append(Sample(time.time(), cores=cores))
        try:
            p.terminate()
        except Exception:
            pass

    # -- lifecycle -------------------------------------------------------
    def start(self) -> "OffloadProbe":
        for fn in (self._pcie_loop, self._cpu_loop):
            t = threading.Thread(target=fn, daemon=True)
            t.start()
            self._threads.append(t)
        time.sleep(2.5)           # let both streams produce a first sample
        return self

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=3)

    def __enter__(self) -> "OffloadProbe":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # -- attribution -----------------------------------------------------
    def window(self, label: str, t0: float, t1: float) -> Window:
        with self._lock:
            s = [x for x in self._samples if t0 <= x.t <= t1]
        w = Window(label=label, t0=t0, t1=t1)
        pc = [x for x in s if x.rx_mbs is not None]
        cp = [x for x in s if x.cores]
        w.n_pcie, w.n_cpu = len(pc), len(cp)
        if pc:
            rx = [x.rx_mbs for x in pc if x.rx_mbs is not None]
            tx = [x.tx_mbs for x in pc if x.tx_mbs is not None]
            w.rx_mean_mbs = round(sum(rx) / len(rx), 1)
            w.rx_peak_mbs = round(max(rx), 1)
            w.tx_mean_mbs = round(sum(tx) / len(tx), 1) if tx else None
            # MB/s sampled at ~1 Hz over the window -> MiB moved.
            w.rx_total_mib = round(w.rx_mean_mbs * w.duration_s * 1e6 / 2**20, 1)
        else:
            w.note += "pcie:no-samples "
        if cp:
            w.n_cores = len(cp[0].cores)
            allc = [c for x in cp for c in x.cores]
            w.cpu_mean_pct = round(sum(allc) / len(allc), 1)
            w.cpu_peak_core_pct = round(max(allc), 1)
            w.cores_busy_mean = round(
                sum(sum(1 for c in x.cores if c >= BUSY_PCT) for x in cp) / len(cp), 2)
        else:
            w.note += "cpu:no-samples "
        w.note = (w.note + " ".join(self.notes)).strip()
        return w


def dump(windows: list[Window], path: Path) -> None:
    path.write_text(json.dumps([asdict(w) for w in windows], indent=2))
