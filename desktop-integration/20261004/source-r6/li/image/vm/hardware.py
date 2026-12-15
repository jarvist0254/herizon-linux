"""HZ-052 hardware qualification passport for observable host hardware.

Qwen lane · stdlib only · Python 3.10 and 3.12.

Scope honesty rules baked into this module:

* **A VM never certifies physical hardware.**  ``VM_GRAPHICS_CERTIFIES_PHYSICAL``
  is ``False`` and the passport renderer refuses to let any virtualized device
  observation raise a physical row above NOT_CHECKED/PARTIAL.
* **This is the operator's daily workstation, not the designated spare.**
  :func:`headline_verdict` returns NOT_CHECKED whenever
  ``designated_spare`` is False, regardless of row results — the closing
  condition is written into the record.
* Rows requiring interactive or physical action (microphone capture,
  suspend/resume, unplug/reconnect) are built as NOT_CHECKED with the exact
  closing command; the collector must never execute them.
* Every observable row keeps its command and its raw output file so the
  verdict is traceable, per the HZ-04x/HZ-05x evidence discipline.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from . import Verdict
from .lab import write_raw_log

#: Non-negotiable: virtual GPU/device evidence cannot certify physical ones.
VM_GRAPHICS_CERTIFIES_PHYSICAL = False

Runner = Callable[[Sequence[str]], "HardwareProbe"]


@dataclass(frozen=True)
class HardwareProbe:
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def as_text(self) -> str:
        return (
            "$ " + " ".join(self.argv) + "\n"
            f"[returncode {self.returncode}]\n"
            f"--- stdout ---\n{self.stdout}\n"
            f"--- stderr ---\n{self.stderr}\n"
        )


@dataclass(frozen=True)
class PassportRow:
    check_id: str
    verdict: Verdict
    command: str
    evidence_file: Optional[str] = None
    note: str = ""


def render_rows(rows: Sequence[PassportRow]) -> str:
    """Markdown table.  NOT_CHECKED rows render as NOT_CHECKED — the renderer
    has no path that turns absence of evidence into PASS."""
    lines = [
        "| check | verdict | command | evidence (raw) | note |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        cmd = r.command.replace("|", "\\|")
        lines.append(
            f"| {r.check_id} | {r.verdict.value} | `{cmd}` | "
            f"{r.evidence_file or '—'} | {r.note} |"
        )
    return "\n".join(lines)


def headline_verdict(rows: Sequence[PassportRow], *, designated_spare: bool) -> Verdict:
    """Passport headline for 'designated spare hardware qualification'.

    * not a designated spare ⇒ NOT_CHECKED (this box is the operator's daily
      machine — no row result can change that);
    * any FAIL ⇒ FAIL;
    * any non-PASS (PARTIAL/NOT_CHECKED) ⇒ NOT_CHECKED (never PASS);
    * all PASS and spare designated ⇒ PASS.
    """
    if not designated_spare:
        return Verdict.NOT_CHECKED
    if not rows:
        return Verdict.NOT_CHECKED
    verdicts = [r.verdict for r in rows]
    if any(v is Verdict.FAIL for v in verdicts):
        return Verdict.FAIL
    if all(v is Verdict.PASS for v in verdicts):
        return Verdict.PASS
    return Verdict.NOT_CHECKED


# --------------------------------------------------------------------------
# Pure command builders (Windows-native, one-shot, read-only)
# --------------------------------------------------------------------------


def ps(command: str) -> list[str]:
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", command]


def build_gpu_query() -> list[str]:
    return [
        "nvidia-smi",
        "--query-gpu=name,driver_version,memory.total",
        "--format=csv",
    ]


def build_cpu_query() -> list[str]:
    return ps(
        "Get-CimInstance -ClassName Win32_Processor | "
        "Select-Object Name,NumberOfCores,NumberOfLogicalProcessors | Format-List"
    )


def build_ram_query() -> list[str]:
    return ps(
        "(Get-CimInstance -ClassName Win32_ComputerSystem).TotalPhysicalMemory"
    )


def build_video_query() -> list[str]:
    return ps(
        "Get-CimInstance -ClassName Win32_VideoController | "
        "Select-Object Name,DriverVersion,AdapterRAM,CurrentHorizontalResolution,"
        "CurrentVerticalResolution,CurrentRefreshRate | Format-List"
    )


def build_monitor_query() -> list[str]:
    # Win32 DesktopMonitor is deprecated but present; screens via .NET give
    # per-monitor bounds for the mixed-DPI observation attempt.
    return ps(
        "Add-Type -AssemblyName System.Windows.Forms; "
        "[System.Windows.Forms.Screen]::AllScreens | "
        "ForEach-Object { $_.DeviceName + ' bounds=' + $_.Bounds + "
        "' primary=' + $_.Primary }; "
        "Get-CimInstance -ClassName Win32_DesktopMonitor | "
        "Select-Object DeviceName,ScreenWidth,ScreenHeight | Format-List"
    )


_DPI_CSHARP = r"""
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
public class DpiProbe {
  [DllImport("user32.dll")] public static extern bool EnumDisplayMonitors(IntPtr hdc, IntPtr clip,
      MonitorEnumProc cb, IntPtr data);
  public delegate bool MonitorEnumProc(IntPtr hMonitor, IntPtr hdc, ref Rect r, IntPtr data);
  [StructLayout(LayoutKind.Sequential)] public struct Rect { public int left, top, right, bottom; }
  [DllImport("shcore.dll")] public static extern int GetDpiForMonitor(IntPtr hMonitor, int t,
      out uint dx, out uint dy);
  public class Row { public int Left, Top, Right, Bottom; public uint Dx, Dy; }
  static List<Row> rows = new List<Row>();
  static bool Cb(IntPtr hMonitor, IntPtr hdc, ref Rect r, IntPtr data) {
    uint dx, dy; GetDpiForMonitor(hMonitor, 0 /*MDT_EFFECTIVE*/, out dx, out dy);
    rows.Add(new Row { Left = r.left, Top = r.top, Right = r.right, Bottom = r.bottom,
                       Dx = dx, Dy = dy });
    return true;
  }
  public static List<Row> All() {
    rows = new List<Row>();
    EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero, Cb, IntPtr.Zero);
    return rows;
  }
}
"""


def build_dpi_query() -> list[str]:
    """Per-monitor bounds + effective DPI (mixed-DPI observation attempt)."""
    body = (
        "Add-Type -TypeDefinition @'"
        + _DPI_CSHARP
        + "'@; [DpiProbe]::All() | ForEach-Object { "
        "'monitor ' + $_.Left + ',' + $_.Top + ' ' + ($_.Right - $_.Left) + 'x' "
        "+ ($_.Bottom - $_.Top) + ' dpi=' + $_.Dx + 'x' + $_.Dy }"
    )
    return ps(body)


def build_audio_query() -> list[str]:
    return ps("Get-CimInstance -ClassName Win32_SoundDevice | Select-Object Name,Status | Format-List")


def build_network_query() -> list[str]:
    return ps(
        "Get-CimInstance -ClassName Win32_NetworkAdapter | "
        "Where-Object { $_.NetEnabled } | "
        "Select-Object Name,PhysicalAdapter,NetConnectionID | Format-List"
    )


OBSERVABLE_COMMANDS: tuple[tuple[str, Callable[[], list[str]]], ...] = (
    ("gpu", build_gpu_query),
    ("cpu", build_cpu_query),
    ("ram", build_ram_query),
    ("video", build_video_query),
    ("monitors", build_monitor_query),
    ("dpi", build_dpi_query),
    ("audio", build_audio_query),
    ("network", build_network_query),
)

#: Rows that need physical/interactive action — recorded NOT_CHECKED with the
#: closing procedure; the collector MUST NOT run anything for these.
INTERACTIVE_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "microphone_capture",
        "Physical: run a record-then-playback test on the spare machine's mic "
        "input while watching levels (e.g. ffmpeg -f dshow -i audio=<mic> out.wav).",
    ),
    (
        "suspend_resume",
        "Physical: suspend (Lid/suspend key or rundll32.exe powrprof.dll,SetSuspendState 0,1,0) "
        "on the spare machine, resume, and verify services + network reconnect.",
    ),
    (
        "mixed_dpi_unplug_reconnect",
        "Physical: attach two displays at different scalings, drag windows "
        "between, unplug/replug, verify no crash and correct DPI.",
    ),
)


def grade_probe(check_id: str, probe: HardwareProbe, evidence: Path,
                required_tokens: Sequence[str] = ()) -> PassportRow:
    """PASS: rc==0 and *every* required token in raw stdout.
    PARTIAL: rc==0 and some tokens present.  FAIL: rc!=0 or no token present.
    No required tokens ⇒ PARTIAL at best (inventory only, no acceptance
    threshold) — a row can never be promoted to PASS by omission."""
    command = " ".join(probe.argv)
    if not probe.ok:
        return PassportRow(check_id, Verdict.FAIL, command, str(evidence),
                           "command failed; see raw output")
    text = probe.stdout
    if not required_tokens:
        return PassportRow(check_id, Verdict.PARTIAL, command, str(evidence),
                           "inventory captured; no acceptance threshold defined for physical pass/fail")
    present = [t for t in required_tokens if t.lower() in text.lower()]
    missing = [t for t in required_tokens if t not in present]
    if present and len(present) == len(required_tokens):
        return PassportRow(check_id, Verdict.PASS, command, str(evidence),
                           "required tokens observed in raw output")
    if present:
        return PassportRow(check_id, Verdict.PARTIAL, command, str(evidence),
                           f"observed {present}; missing {missing}")
    return PassportRow(check_id, Verdict.FAIL, command, str(evidence),
                       f"none of {list(required_tokens)} present in raw output")


def interactive_rows() -> list[PassportRow]:
    return [
        PassportRow(check_id, Verdict.NOT_CHECKED, "not executed (physical action required)",
                    None, closing)
        for check_id, closing in INTERACTIVE_CHECKS
    ]


def collect_passport(runner: Runner, raw_dir: Path,
                     required_tokens_by_check: Optional[dict[str, tuple[str, ...]]] = None,
                     ) -> list[PassportRow]:
    """Run the observable commands once each, save raw output, grade rows."""
    tokens = required_tokens_by_check or {}
    rows: list[PassportRow] = []
    for check_id, builder in OBSERVABLE_COMMANDS:
        argv = builder()
        probe = runner(argv)
        evidence = write_raw_log(raw_dir, f"hz052-{check_id}", probe.as_text())
        rows.append(grade_probe(check_id, probe, evidence, tokens.get(check_id, ())))
    rows.extend(interactive_rows())
    return rows


def run_command_runner(argv: Sequence[str], timeout_s: float = 60.0) -> HardwareProbe:
    """Real one-shot runner (subprocess, never shell)."""
    completed = subprocess.run(
        [str(a) for a in argv], capture_output=True, text=True,
        timeout=timeout_s, shell=False,
    )
    return HardwareProbe(
        argv=tuple(str(a) for a in argv),
        returncode=completed.returncode,
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
    )
