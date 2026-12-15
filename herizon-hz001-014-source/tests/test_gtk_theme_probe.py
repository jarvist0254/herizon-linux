"""The qualifier accepts only a bound, real GTK window capture receipt."""
from __future__ import annotations

import importlib.util
import hashlib
import json
import struct
import sys
import types
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
QUALIFIER = ROOT / "os_image/installed/qualify_installed.py"
PROBE = ROOT / "os_image/installed/gtk_theme_probe.py"


def _load(path: Path, name: str, monkeypatch):
    if "pwd" not in sys.modules:
        pwd = types.ModuleType("pwd")
        pwd.getpwuid = lambda uid: SimpleNamespace(pw_name="test-user")
        monkeypatch.setitem(sys.modules, "pwd", pwd)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def qualifier(monkeypatch):
    return _load(QUALIFIER, "gtk_probe_qualifier_test", monkeypatch)


@pytest.fixture
def gtk_probe(monkeypatch):
    return _load(PROBE, "gtk_theme_probe_test", monkeypatch)


def _chunk(kind: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def _png(width=320, height=180) -> bytes:
    row = b"\x00" + (b"\x20\x40\x60\xff" * width)
    raw = row * height
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b""))


def _record(png: bytes, *, observed="Greybird-dark"):
    return {
        "schema": "herizon-gtk-theme-render-v1",
        "status": "PASS",
        "reason": "render_verified",
        "expected_theme": "Greybird-dark",
        "observed_theme": observed,
        "theme_stable": True,
        "backend": "x11",
        "window": {"title": "Herizon GTK Render Probe", "mapped": True,
                   "width": 440, "height": 260},
        "widgets": ["GtkLabel", "GtkEntry", "GtkButton"],
        "draw_frames": 2,
        "pixels": {"sample_count": 128, "unique_colors": 12},
        "png": {"bytes": len(png), "sha256": hashlib.sha256(png).hexdigest(),
                "width": 320, "height": 180},
    }


def _run_record(qualifier, tmp_path, monkeypatch, record, *, returncode=0, stdout_override=None):
    stdout = stdout_override if stdout_override is not None else json.dumps(record)
    output = tmp_path / f"gtk-window-{hashlib.sha256(stdout.encode()).hexdigest()[:8]}.png"
    png = _png()
    def fake_command(argv, **kwargs):
        output.write_bytes(png)
        return {"exit_code": returncode, "stdout": stdout, "stderr": ""}
    monkeypatch.setattr(qualifier, "command", fake_command)
    monkeypatch.setattr(qualifier.shutil, "which", lambda name: sys.executable)
    return qualifier._gtk_theme_render_check("Greybird-dark", "a" * 32, output)


def test_render_receipt_requires_bound_theme_and_verified_png(qualifier, tmp_path, monkeypatch):
    png = _png()
    result = _run_record(qualifier, tmp_path, monkeypatch, _record(png))
    assert result["status"] == "PASS", result
    assert result["theme_name"] == "Greybird-dark"
    assert result["capture_sha256"] == hashlib.sha256(png).hexdigest()


def test_theme_mismatch_and_malformed_receipt_fail(qualifier, tmp_path, monkeypatch):
    mismatch = _run_record(qualifier, tmp_path, monkeypatch, _record(_png(), observed="Adwaita"))
    assert mismatch["status"] == "FAIL"
    malformed = _run_record(qualifier, tmp_path, monkeypatch, {}, stdout_override="not-json")
    assert malformed["status"] == "FAIL"


def test_nonzero_not_checked_child_remains_not_checked_and_missing_probe_is_not_checked(
        qualifier, tmp_path, monkeypatch):
    record = {"schema": "herizon-gtk-theme-render-v1", "status": "NOT_CHECKED",
              "reason": "missing_gtk_binding", "expected_theme": "Greybird-dark"}
    result = _run_record(qualifier, tmp_path, monkeypatch, record, returncode=2)
    assert result["status"] == "NOT_CHECKED"

    monkeypatch.setattr(qualifier, "command", lambda *args, **kwargs: {
        "exit_code": -15, "stdout": "", "stderr": "", "timed_out": True})
    bounded = qualifier._gtk_theme_render_check("Greybird-dark", None, tmp_path / "timed-out.png")
    assert bounded["status"] == "NOT_CHECKED"

    monkeypatch.setattr(qualifier, "__file__", str(tmp_path / "qualify_installed.py"))
    missing = qualifier._gtk_theme_render_check("Greybird-dark", None, tmp_path / "other.png")
    assert missing["status"] == "NOT_CHECKED"


def test_probe_reports_missing_display_or_gi_without_claiming_render(gtk_probe, monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setattr(gtk_probe, "_load_gtk", lambda: pytest.fail("must check display first"))
    code = gtk_probe.main(["--output", str(tmp_path / "never.png")])
    report = json.loads(capsys.readouterr().out)
    assert code != 0
    assert report["status"] == "NOT_CHECKED"
    assert report["reason"] == "missing_display"
    assert not (tmp_path / "never.png").exists()


def test_probe_missing_gtk_binding_is_not_checked(gtk_probe, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setattr(gtk_probe, "_load_gtk", lambda: (_ for _ in ()).throw(ImportError("GI missing")))
    code = gtk_probe.main(["--output", str(tmp_path / "never.png")])
    report = json.loads(capsys.readouterr().out)
    assert code != 0
    assert report["status"] == "NOT_CHECKED"
    assert report["reason"] == "missing_gtk_binding"
    assert not (tmp_path / "never.png").exists()


def _fake_gtk_stack(display_name=":0"):
    class FakePixbuf:
        def get_width(self): return 320
        def get_height(self): return 180
        def get_n_channels(self): return 4
        def get_rowstride(self): return 320 * 4
        def get_pixels(self):
            return bytes(channel for y in range(180) for x in range(320)
                         for channel in (x % 256, y % 256, (x + y) % 256, 255))
        def savev(self, path, _kind, _keys, _values):
            Path(path).write_bytes(b"test-png")
            return True

    class FakeWindow:
        def __init__(self, **_kwargs):
            self.draw = None
            self.frames = 0
            self.queue_calls = 0
            self.realized = False
            self.mapped = False
        def set_title(self, _value): pass
        def set_default_size(self, _width, _height): pass
        def set_position(self, _value): pass
        def add(self, _child): pass
        def connect(self, signal, callback):
            if signal == "draw": self.draw = callback
        def show_all(self):
            self.realized = self.mapped = True
            self._draw()
        def queue_draw(self):
            self.queue_calls += 1
            # GTK may coalesce the immediate queue_draw after show_all.
            if self.queue_calls > 1: self._draw()
        def _draw(self):
            self.frames += 1
            if self.draw: self.draw(self, None)
        def get_realized(self): return self.realized
        def get_mapped(self): return self.mapped
        def get_window(self): return self
        def get_allocation(self): return SimpleNamespace(width=440, height=260)
        def destroy(self): pass

    class FakeGLib:
        callbacks = []
        @classmethod
        def timeout_add(cls, milliseconds, callback):
            cls.callbacks.append((milliseconds, callback))
            return len(cls.callbacks)
        @classmethod
        def timeout_add_seconds(cls, seconds, callback):
            cls.callbacks.append((seconds * 1000, callback))
            return len(cls.callbacks)
        @classmethod
        def source_remove(cls, _source_id): pass
        @classmethod
        def run(cls, gtk):
            while cls.callbacks and not gtk.quit:
                cls.callbacks.sort(key=lambda item: item[0])
                _, callback = cls.callbacks.pop(0)
                callback()

    class FakeGtk:
        class WindowType: TOPLEVEL = 1
        class WindowPosition: CENTER = 1
        class Orientation: VERTICAL = 1
        class Align: START = 1
        Window = FakeWindow
        Box = lambda **_kwargs: SimpleNamespace(set_border_width=lambda _n: None,
                                                 pack_start=lambda *_args: None)
        Label = lambda **_kwargs: SimpleNamespace(set_halign=lambda _value: None)
        Entry = lambda **_kwargs: SimpleNamespace(set_placeholder_text=lambda _value: None)
        Button = lambda **_kwargs: object()
        quit = False
        @staticmethod
        def init_check(_argv): return True
        @staticmethod
        def main(): FakeGLib.run(FakeGtk)
        @staticmethod
        def main_quit(): FakeGtk.quit = True

    FakeGLib.callbacks = []
    FakeGtk.quit = False
    FakeGdk = SimpleNamespace(Display=SimpleNamespace(get_default=lambda: SimpleNamespace(get_name=lambda: display_name)),
                              pixbuf_get_from_window=lambda *_args: FakePixbuf())
    settings = SimpleNamespace(get_property=lambda name: "Greybird-dark" if name == "gtk-theme-name" else None)
    FakeGtk.Settings = SimpleNamespace(get_default=lambda: settings)
    return FakeGtk, FakeGdk, FakeGLib


def test_ssh_tty_invoker_can_measure_actual_x11_display_and_second_draw(
        gtk_probe, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("XDG_SESSION_TYPE", "tty")
    monkeypatch.delenv("GDK_BACKEND", raising=False)
    fake_stack = _fake_gtk_stack(":0")
    monkeypatch.setattr(gtk_probe, "_load_gtk", lambda: fake_stack)

    code = gtk_probe.main(["--theme", "Greybird-dark", "--output", str(tmp_path / "probe.png")])

    report = json.loads(capsys.readouterr().out)
    assert code == 0, report
    assert report["status"] == "PASS"
    assert report["backend"] == "x11"
    assert report["draw_frames"] >= 2
    assert (tmp_path / "probe.png").is_file()


def test_explicit_wayland_backend_remains_not_checked_without_loading_gtk(
        gtk_probe, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("XDG_SESSION_TYPE", "tty")
    monkeypatch.setenv("GDK_BACKEND", "wayland")
    monkeypatch.setattr(gtk_probe, "_load_gtk", lambda: pytest.fail("explicit Wayland must be rejected"))

    code = gtk_probe.main(["--output", str(tmp_path / "never.png")])

    report = json.loads(capsys.readouterr().out)
    assert code == 2
    assert report["status"] == "NOT_CHECKED"
    assert report["reason"] == "not_x11_session"
    assert not (tmp_path / "never.png").exists()


def test_actual_wayland_gdk_display_remains_not_checked_for_tty_invoker(
        gtk_probe, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("XDG_SESSION_TYPE", "tty")
    monkeypatch.delenv("GDK_BACKEND", raising=False)
    fake_stack = _fake_gtk_stack("wayland-0")
    monkeypatch.setattr(gtk_probe, "_load_gtk", lambda: fake_stack)

    code = gtk_probe.main(["--output", str(tmp_path / "never.png")])

    report = json.loads(capsys.readouterr().out)
    assert code == 2
    assert report["status"] == "NOT_CHECKED"
    assert report["reason"] == "not_x11_session"
    assert not (tmp_path / "never.png").exists()
