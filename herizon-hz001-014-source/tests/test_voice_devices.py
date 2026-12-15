"""Unit tests for Windows audio device enumeration (injected enumerator)."""
from __future__ import annotations

import pytest


def test_enumerate_returns_capture_and_render_with_default_flags():
    from li.voice.devices import AudioDevice, DeviceKind, enumerate_devices

    def fake_enum():
        return (
            AudioDevice(
                device_id="cap-0",
                name="Headset Mic",
                kind=DeviceKind.CAPTURE,
                is_default=True,
            ),
            AudioDevice(
                device_id="ren-0",
                name="Speakers",
                kind=DeviceKind.RENDER,
                is_default=True,
            ),
            AudioDevice(
                device_id="ren-1",
                name="HDMI Out",
                kind=DeviceKind.RENDER,
                is_default=False,
            ),
        )

    devices = enumerate_devices(enumerator=fake_enum)
    assert len(devices) == 3
    assert devices[0].kind == DeviceKind.CAPTURE
    assert devices[0].is_default is True
    assert devices[0].device_id == "cap-0"
    assert devices[0].name == "Headset Mic"
    renders = [d for d in devices if d.kind == DeviceKind.RENDER]
    assert len(renders) == 2
    assert sum(1 for d in renders if d.is_default) == 1


def test_enumerate_fails_closed_when_enumerator_raises():
    from li.voice.devices import DeviceEnumerationError, enumerate_devices

    def boom():
        raise RuntimeError("winmm unavailable")

    with pytest.raises(DeviceEnumerationError, match="winmm|enumerat|fail"):
        enumerate_devices(enumerator=boom)


def test_enumerate_fails_closed_on_empty_list():
    from li.voice.devices import DeviceEnumerationError, enumerate_devices

    with pytest.raises(DeviceEnumerationError, match="empty|no device|none"):
        enumerate_devices(enumerator=lambda: ())


def test_audio_device_is_frozen_and_has_no_audio_payload():
    from li.voice.devices import AudioDevice, DeviceKind

    dev = AudioDevice(
        device_id="id-1",
        name="Mic",
        kind=DeviceKind.CAPTURE,
        is_default=False,
    )
    assert not hasattr(dev, "samples")
    assert not hasattr(dev, "waveform")
    assert not hasattr(dev, "recording")
    with pytest.raises(Exception):
        dev.name = "mutated"  # type: ignore[misc]


def test_default_enumerator_is_callable_without_injection():
    """Default path exists; may raise DeviceEnumerationError on bare hosts."""
    from li.voice.devices import DeviceEnumerationError, enumerate_devices

    try:
        result = enumerate_devices()
    except DeviceEnumerationError as exc:
        assert str(exc)
        return
    assert isinstance(result, tuple)
    assert len(result) >= 1
    for d in result:
        assert d.device_id
        assert d.name
        assert d.kind.value in ("capture", "render")


def test_select_default_helpers():
    from li.voice.devices import (
        AudioDevice,
        DeviceKind,
        default_capture,
        default_render,
    )

    devices = (
        AudioDevice("c0", "Mic A", DeviceKind.CAPTURE, False),
        AudioDevice("c1", "Mic B", DeviceKind.CAPTURE, True),
        AudioDevice("r0", "Spk", DeviceKind.RENDER, True),
    )
    assert default_capture(devices).device_id == "c1"
    assert default_render(devices).device_id == "r0"


def test_select_default_missing_kind_fails_closed():
    from li.voice.devices import (
        AudioDevice,
        DeviceEnumerationError,
        DeviceKind,
        default_capture,
    )

    only_render = (AudioDevice("r0", "Spk", DeviceKind.RENDER, True),)
    with pytest.raises(DeviceEnumerationError):
        default_capture(only_render)
