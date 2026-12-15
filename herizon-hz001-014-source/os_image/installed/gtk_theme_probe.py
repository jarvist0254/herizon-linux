"""Capture a bounded GTK3 render from the current user's existing X11 session."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any


SCHEMA = "herizon-gtk-theme-render-v1"
WINDOW_TITLE = "Herizon GTK Render Probe"
WIDGETS = ["GtkLabel", "GtkEntry", "GtkButton"]


def _report(status: str, reason: str, **fields: Any) -> dict[str, Any]:
    return {"schema": SCHEMA, "status": status, "reason": reason, **fields}


def _load_gtk():
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    disable_legacy = getattr(gi, "disable_legacy_autoinit", None)
    if callable(disable_legacy):
        disable_legacy()
    from gi.repository import Gdk, GLib, Gtk
    return Gtk, Gdk, GLib


def _safe_output(path_text: str) -> Path | None:
    path = Path(path_text)
    try:
        parent = path.parent.resolve(strict=True)
        if not path.is_absolute() or not parent.is_dir():
            return None
        if path.exists() or path.is_symlink():
            return None
        return parent / path.name
    except OSError:
        return None


def _sample_pixels(pixbuf) -> tuple[int, int]:
    width, height = int(pixbuf.get_width()), int(pixbuf.get_height())
    channels = int(pixbuf.get_n_channels())
    rowstride = int(pixbuf.get_rowstride())
    pixels = pixbuf.get_pixels()
    if (width < 160 or height < 120 or width > 1800 or height > 1400
            or channels not in (3, 4) or rowstride < width * channels):
        raise ValueError("pixel_bounds")
    colors: set[tuple[int, ...]] = set()
    sampled = 0
    for gy in range(16):
        y = min(height - 1, (gy * height) // 16)
        for gx in range(16):
            x = min(width - 1, (gx * width) // 16)
            start = y * rowstride + x * channels
            colors.add(tuple(pixels[start:start + min(channels, 3)]))
            sampled += 1
    if len(colors) < 4:
        raise ValueError("blank_or_uniform_capture")
    return sampled, len(colors)


def _write_pixbuf(pixbuf, output: Path) -> tuple[int, str, int, int]:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(output, flags, 0o600)
    os.close(fd)
    try:
        if not pixbuf.savev(str(output), "png", [], []):
            raise OSError("png_save_failed")
        metadata = output.lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size <= 0 or metadata.st_size > 8 * 1024 * 1024:
            raise OSError("png_file_invalid")
        digest = hashlib.sha256(output.read_bytes()).hexdigest()
        return metadata.st_size, digest, int(pixbuf.get_width()), int(pixbuf.get_height())
    except Exception:
        try:
            output.unlink()
        except OSError:
            pass
        raise


def _run(theme_expected: str | None, output: Path) -> dict[str, Any]:
    if not os.environ.get("DISPLAY"):
        return _report("NOT_CHECKED", "missing_display")
    backend = os.environ.get("GDK_BACKEND", "").lower()
    # The invoker may be SSH or a text console with DISPLAY forwarded to the
    # user's X11 session. Trust the initialized GDK display below, not the
    # invoker's XDG_SESSION_TYPE; an explicit Wayland backend is still refused.
    if backend == "wayland":
        return _report("NOT_CHECKED", "not_x11_session")
    try:
        Gtk, Gdk, GLib = _load_gtk()
    except Exception:
        return _report("NOT_CHECKED", "missing_gtk_binding")

    initialized = Gtk.init_check([])
    if isinstance(initialized, tuple):
        initialized = initialized[0]
    if not initialized:
        return _report("NOT_CHECKED", "gtk_init_failed")
    display = Gdk.Display.get_default()
    if display is None:
        return _report("NOT_CHECKED", "missing_display")
    display_name = str(display.get_name() or "")
    if display_name.lower().startswith("wayland"):
        return _report("NOT_CHECKED", "not_x11_session")

    settings = Gtk.Settings.get_default()
    if settings is None:
        return _report("NOT_CHECKED", "missing_gtk_settings")
    observed_before = settings.get_property("gtk-theme-name")
    if not isinstance(observed_before, str) or not observed_before.strip():
        return _report("NOT_CHECKED", "theme_name_unavailable")
    if theme_expected is not None and observed_before != theme_expected:
        return _report("FAIL", "theme_mismatch", expected_theme=theme_expected,
                       observed_theme=observed_before)

    window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
    loop_state: dict[str, Any] = {"draw_frames": 0, "result": None}
    redraw_state = {"scheduled": False}
    timeout_id = None
    try:
        window.set_title(WINDOW_TITLE)
        window.set_default_size(440, 260)
        window.set_position(Gtk.WindowPosition.CENTER)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_border_width(20)
        label = Gtk.Label(label="Herizon desktop appearance")
        label.set_halign(Gtk.Align.START)
        entry = Gtk.Entry()
        entry.set_placeholder_text("A readable text field")
        button = Gtk.Button(label="Theme render check")
        box.pack_start(label, False, False, 0)
        box.pack_start(entry, False, False, 0)
        box.pack_start(button, False, False, 0)
        window.add(box)

        def on_draw(_widget, _context):
            loop_state["draw_frames"] += 1
            if loop_state["draw_frames"] == 1 and not redraw_state["scheduled"]:
                redraw_state["scheduled"] = True

                def request_second_frame():
                    if (loop_state["result"] is None and window.get_realized()
                            and window.get_mapped()):
                        window.queue_draw()
                    return False

                # Draws queued during map/configure can coalesce. Request a
                # separate bounded frame after the first real draw callback.
                GLib.timeout_add(60, request_second_frame)
            return False

        window.connect("draw", on_draw)

        def capture_after_frame():
            try:
                if (loop_state["draw_frames"] < 2 or not window.get_realized()
                        or not window.get_mapped()):
                    loop_state["result"] = _report("NOT_CHECKED", "window_not_mapped_or_drawn")
                else:
                    gdk_window = window.get_window()
                    allocation = window.get_allocation()
                    width, height = int(allocation.width), int(allocation.height)
                    if (gdk_window is None or width < 160 or height < 120
                            or width > 900 or height > 700):
                        loop_state["result"] = _report("NOT_CHECKED", "window_bounds_invalid")
                    else:
                        pixbuf = Gdk.pixbuf_get_from_window(gdk_window, 0, 0, width, height)
                        if pixbuf is None:
                            loop_state["result"] = _report("NOT_CHECKED", "window_pixels_unavailable")
                        else:
                            sample_count, unique_colors = _sample_pixels(pixbuf)
                            theme_after = settings.get_property("gtk-theme-name")
                            if theme_after != observed_before:
                                loop_state["result"] = _report(
                                    "FAIL", "theme_changed_during_capture",
                                    expected_theme=theme_expected, observed_theme=theme_after)
                            elif theme_expected is not None and theme_after != theme_expected:
                                loop_state["result"] = _report(
                                    "FAIL", "theme_mismatch", expected_theme=theme_expected,
                                    observed_theme=theme_after)
                            else:
                                size, digest, pixel_width, pixel_height = _write_pixbuf(pixbuf, output)
                                loop_state["result"] = {
                                    "schema": SCHEMA, "status": "PASS", "reason": "render_verified",
                                    "expected_theme": theme_expected,
                                    "observed_theme": theme_after, "theme_stable": True,
                                    "backend": "x11",
                                    "window": {"title": WINDOW_TITLE, "mapped": True,
                                               "width": width, "height": height},
                                    "widgets": WIDGETS,
                                    "draw_frames": loop_state["draw_frames"],
                                    "pixels": {"sample_count": sample_count,
                                               "unique_colors": unique_colors},
                                    "png": {"bytes": size, "sha256": digest,
                                            "width": pixel_width, "height": pixel_height},
                                }
            except Exception:
                loop_state["result"] = _report("FAIL", "capture_validation_failed")
            Gtk.main_quit()
            return False

        window.show_all()
        window.queue_draw()
        timeout_id = GLib.timeout_add(400, capture_after_frame)
        GLib.timeout_add_seconds(12, lambda: (Gtk.main_quit(), False)[1])
        Gtk.main()
        result = loop_state["result"]
        if result is None:
            return _report("NOT_CHECKED", "gtk_event_loop_timeout")
        return result
    except Exception:
        return _report("FAIL", "gtk_window_probe_failed")
    finally:
        if timeout_id is not None and loop_state["result"] is None:
            try:
                GLib.source_remove(timeout_id)
            except Exception:
                pass
        try:
            window.destroy()
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--theme", default=None)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    if args.theme is not None and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}", args.theme)
                                   or ".." in args.theme):
        result = _report("FAIL", "invalid_theme_argument")
    else:
        output = _safe_output(args.output)
        if output is None:
            result = _report("FAIL", "unsafe_output_path")
        else:
            result = _run(args.theme, output)
            if result.get("status") != "PASS" and output.is_file() and not output.is_symlink():
                try:
                    output.unlink()
                except OSError:
                    result = _report("FAIL", "failed_capture_cleanup")
    sys.stdout.write(json.dumps(result, separators=(",", ":"), sort_keys=True) + "\n")
    return 0 if result.get("status") == "PASS" else (1 if result.get("status") == "FAIL" else 2)


if __name__ == "__main__":
    raise SystemExit(main())
