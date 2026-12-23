"""Windows audio capture/render endpoint enumeration.

Metadata only: device id, name, kind, default flag. No audio samples are
captured or retained by this module. Enumeration is fail-closed.
"""
from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Iterable, Sequence


class DeviceKind(str, Enum):
    CAPTURE = "capture"
    RENDER = "render"


@dataclass(frozen=True)
class AudioDevice:
    """A single capture or render endpoint. Never carries PCM or paths to recordings."""

    device_id: str
    name: str
    kind: DeviceKind
    is_default: bool


class DeviceEnumerationError(RuntimeError):
    """Raised when device enumeration fails or yields no usable endpoints."""


Enumerator = Callable[[], Sequence[AudioDevice]]


def enumerate_devices(*, enumerator: Enumerator | None = None) -> tuple[AudioDevice, ...]:
    """Return capture/render endpoints. Fails closed on error or empty result.

    Pass ``enumerator`` in unit tests. Production uses the default Windows probe.
    """
    probe = enumerator if enumerator is not None else default_windows_enumerator
    try:
        raw = probe()
    except DeviceEnumerationError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed with actionable wrap
        raise DeviceEnumerationError(
            f"Audio device enumeration failed: {exc}"
        ) from exc

    devices = tuple(raw)
    if not devices:
        raise DeviceEnumerationError(
            "Audio device enumeration returned empty device list"
        )
    for d in devices:
        if not isinstance(d, AudioDevice):
            raise DeviceEnumerationError(
                f"Enumerator returned non-AudioDevice entry: {type(d)!r}"
            )
        if not d.device_id or not d.name:
            raise DeviceEnumerationError(
                "Audio device missing required device_id or name"
            )
    return devices


def default_capture(devices: Sequence[AudioDevice]) -> AudioDevice:
    """Return the default capture device, or fail closed."""
    captures = [d for d in devices if d.kind == DeviceKind.CAPTURE]
    if not captures:
        raise DeviceEnumerationError("No capture (microphone) devices available")
    for d in captures:
        if d.is_default:
            return d
    return captures[0]


def default_render(devices: Sequence[AudioDevice]) -> AudioDevice:
    """Return the default render device, or fail closed."""
    renders = [d for d in devices if d.kind == DeviceKind.RENDER]
    if not renders:
        raise DeviceEnumerationError("No render (speaker) devices available")
    for d in renders:
        if d.is_default:
            return d
    return renders[0]


def default_windows_enumerator() -> tuple[AudioDevice, ...]:
    """Probe Windows endpoints: winmm first (true capture/render), then CIM.

    winmm waveIn/waveOut correctly separates microphones from speakers.
    Win32_SoundDevice is a coarser fallback and often lacks capture hints.
    """
    errors: list[str] = []
    best: tuple[AudioDevice, ...] = ()

    for probe in (_enumerate_via_winmm, _enumerate_via_powershell_cim):
        try:
            found = tuple(probe())
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{probe.__name__}: {exc}")
            continue
        if not found:
            errors.append(f"{probe.__name__}: empty")
            continue
        kinds = {d.kind for d in found}
        # Prefer a result that includes both capture and render when available.
        if DeviceKind.CAPTURE in kinds and DeviceKind.RENDER in kinds:
            return found
        if not best:
            best = found
        elif DeviceKind.CAPTURE in kinds and DeviceKind.CAPTURE not in {
            d.kind for d in best
        }:
            best = found

    if best:
        return best
    detail = "; ".join(errors) if errors else "no probes available"
    raise DeviceEnumerationError(
        f"Windows audio device enumeration failed closed ({detail})"
    )


def _enumerate_via_powershell_cim() -> tuple[AudioDevice, ...]:
    """Use Get-CimInstance Win32_SoundDevice for a deterministic metadata probe.

    Win32_SoundDevice does not always distinguish capture vs render cleanly;
    we classify by name heuristics and Status, and mark the first of each
    kind as default when the OS does not expose a default flag here.
    """
    if sys.platform != "win32":
        raise DeviceEnumerationError("PowerShell CIM probe requires win32")

    script = (
        "$ErrorActionPreference='Stop'; "
        "Get-CimInstance -ClassName Win32_SoundDevice | "
        "Select-Object DeviceID, Name, Status, Manufacturer | "
        "ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
        raise DeviceEnumerationError(f"PowerShell CIM probe failed: {err}")

    payload = (proc.stdout or "").strip()
    if not payload:
        return ()

    data = json.loads(payload)
    rows: Iterable[dict]
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = [data]
    else:
        raise DeviceEnumerationError("Unexpected CIM JSON shape")

    devices: list[AudioDevice] = []
    saw_capture_default = False
    saw_render_default = False
    for idx, row in enumerate(rows):
        name = str(row.get("Name") or "").strip()
        device_id = str(row.get("DeviceID") or f"cim-{idx}").strip()
        if not name:
            continue
        kind = _classify_sound_device_name(name)
        is_default = False
        if kind == DeviceKind.CAPTURE and not saw_capture_default:
            is_default = True
            saw_capture_default = True
        elif kind == DeviceKind.RENDER and not saw_render_default:
            is_default = True
            saw_render_default = True
        devices.append(
            AudioDevice(
                device_id=device_id,
                name=name,
                kind=kind,
                is_default=is_default,
            )
        )
    return tuple(devices)


def _classify_sound_device_name(name: str) -> DeviceKind:
    lower = name.lower()
    capture_hints = (
        "microphone",
        "mic ",
        " mic",
        "headset mic",
        "array",
        "capture",
        "input",
        "webcam",
    )
    if any(h in lower for h in capture_hints):
        return DeviceKind.CAPTURE
    return DeviceKind.RENDER


def _enumerate_via_winmm() -> tuple[AudioDevice, ...]:
    """ctypes winmm waveIn/waveOut endpoint listing (metadata only)."""
    if sys.platform != "win32":
        raise DeviceEnumerationError("winmm probe requires win32")

    import ctypes
    from ctypes import wintypes

    winmm = ctypes.WinDLL("winmm")

    class WAVEINCAPS(ctypes.Structure):
        _fields_ = [
            ("wMid", wintypes.WORD),
            ("wPid", wintypes.WORD),
            ("vDriverVersion", wintypes.UINT),
            ("szPname", wintypes.WCHAR * 32),
            ("dwFormats", wintypes.DWORD),
            ("wChannels", wintypes.WORD),
            ("wReserved1", wintypes.WORD),
        ]

    class WAVEOUTCAPS(ctypes.Structure):
        _fields_ = [
            ("wMid", wintypes.WORD),
            ("wPid", wintypes.WORD),
            ("vDriverVersion", wintypes.UINT),
            ("szPname", wintypes.WCHAR * 32),
            ("dwFormats", wintypes.DWORD),
            ("wChannels", wintypes.WORD),
            ("wReserved1", wintypes.WORD),
            ("dwSupport", wintypes.DWORD),
        ]

    devices: list[AudioDevice] = []

    n_in = int(winmm.waveInGetNumDevs())
    for i in range(n_in):
        caps = WAVEINCAPS()
        rc = winmm.waveInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps))
        if rc != 0:
            continue
        name = caps.szPname.strip("\x00").strip() or f"Capture {i}"
        devices.append(
            AudioDevice(
                device_id=f"waveIn:{i}",
                name=name,
                kind=DeviceKind.CAPTURE,
                is_default=(i == 0),
            )
        )

    n_out = int(winmm.waveOutGetNumDevs())
    for i in range(n_out):
        caps = WAVEOUTCAPS()
        rc = winmm.waveOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps))
        if rc != 0:
            continue
        name = caps.szPname.strip("\x00").strip() or f"Render {i}"
        devices.append(
            AudioDevice(
                device_id=f"waveOut:{i}",
                name=name,
                kind=DeviceKind.RENDER,
                is_default=(i == 0),
            )
        )

    return tuple(devices)
