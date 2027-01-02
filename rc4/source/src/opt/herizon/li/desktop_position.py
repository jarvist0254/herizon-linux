"""Persisted desktop launcher/panel geometry; private, bounded, owner-safe.

The launcher position survives panel toggles, display changes, and restart.
Load failures never erase saved bytes; the caller keeps the default instead.
"""
from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

_NAME = "desktop-launcher-geometry.json"
_LIMIT = 4096
_COORD_BOUND = 32768
_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class ScreenRect:
    x: int
    y: int
    width: int
    height: int


def _valid_int(value) -> bool:
    return type(value) is int and -_COORD_BOUND <= value <= _COORD_BOUND


def screens_from_rects(values) -> list[ScreenRect]:
    """Coerce Qt-free rect tuples into validated screen rects."""
    rects: list[ScreenRect] = []
    for item in values or []:
        try:
            x, y, width, height = item
        except (TypeError, ValueError):
            continue
        if not all(type(part) is int for part in (x, y, width, height)):
            continue
        if width <= 0 or height <= 0 or width > 16384 or height > 16384:
            continue
        if not all(-_COORD_BOUND <= part <= _COORD_BOUND for part in (x, y)):
            continue
        rects.append(ScreenRect(x, y, width, height))
    return rects


def is_visible(x: int, y: int, width: int, height: int, screens: list[ScreenRect]) -> bool:
    """True when any part of the window rect intersects any available screen."""
    if not screens or width <= 0 or height <= 0:
        return False
    for screen in screens:
        if x < screen.x + screen.width and screen.x < x + width \
                and y < screen.y + screen.height and screen.y < y + height:
            return True
    return False


def clamp_to_screens(x: int, y: int, width: int, height: int,
                     screens: list[ScreenRect], *, margin: int = 16) -> tuple[int, int]:
    """Keep a persisted position, or recover to the primary screen corner.

    A position that still intersects any screen is returned unchanged, so
    negative desktop coordinates and secondary monitors survive. Otherwise
    the window is placed at the primary screen bottom-right with a margin
    and clamped inside that screen even when the window is oversized.
    """
    if is_visible(x, y, width, height, screens):
        return (x, y)
    if not screens:
        return (x, y)
    primary = screens[0]
    place_width = min(width, primary.width)
    place_height = min(height, primary.height)
    fallback_x = primary.x + primary.width - place_width - margin
    fallback_y = primary.y + primary.height - place_height - margin
    fallback_x = min(max(fallback_x, primary.x), primary.x + primary.width - place_width)
    fallback_y = min(max(fallback_y, primary.y), primary.y + primary.height - place_height)
    return (fallback_x, fallback_y)


def fully_contained(x: int, y: int, width: int, height: int, screens: list[ScreenRect]) -> bool:
    """True when the whole rect lies inside a single available screen.

    This is the panel policy: unlike the launcher (which persists on any
    partial intersection), a chat panel left 1px onscreen after a resize or
    monitor removal is clipped, not placed.
    """
    if not screens or width <= 0 or height <= 0:
        return False
    for screen in screens:
        if (x >= screen.x and y >= screen.y
                and x + width <= screen.x + screen.width
                and y + height <= screen.y + screen.height):
            return True
    return False


def _intersection_area(x: int, y: int, width: int, height: int, screen: ScreenRect) -> int:
    left, top = max(x, screen.x), max(y, screen.y)
    right, bottom = min(x + width, screen.x + screen.width), min(y + height, screen.y + screen.height)
    return max(0, right - left) * max(0, bottom - top)


def contain_panel(x: int, y: int, width: int, height: int,
                  screens: list[ScreenRect]) -> tuple[int, int, int, int]:
    """Reposition (and shrink, if needed) a panel so it is fully onscreen.

    A fully contained placement is returned unchanged. Otherwise the panel
    anchors to the screen holding its largest visible part (primary on ties),
    clamped inside that screen; when the screen is smaller than the panel the
    size shrinks to fit and the panel scroll area keeps controls reachable.
    Launcher positions never flow through here: partial launcher intersections
    stay persistent under ``clamp_to_screens``.
    """
    if not screens:
        return (x, y, width, height)
    if fully_contained(x, y, width, height, screens):
        return (x, y, width, height)
    best = screens[0]
    best_area = -1
    for screen in screens:
        area = _intersection_area(x, y, width, height, screen)
        if area > best_area:
            best, best_area = screen, area
    fitted_width = min(width, best.width)
    fitted_height = min(height, best.height)
    placed_x = min(max(x, best.x), best.x + best.width - fitted_width)
    placed_y = min(max(y, best.y), best.y + best.height - fitted_height)
    return (placed_x, placed_y, fitted_width, fitted_height)


def default_launcher_position(launcher_width: int, launcher_height: int,
                              screens: list[ScreenRect], *, margin: int = 16) -> tuple[int, int]:
    """Bottom-right default used only when no persisted position exists."""
    if not screens:
        return (0, 0)
    primary = screens[0]
    place_width = min(launcher_width, primary.width)
    place_height = min(launcher_height, primary.height)
    x = min(max(primary.x + primary.width - place_width - margin, primary.x),
            primary.x + primary.width - place_width)
    y = min(max(primary.y + primary.height - place_height - margin, primary.y),
            primary.y + primary.height - place_height)
    return (x, y)


class LauncherGeometryStore:
    """Atomic owner-safe storage for one launcher point.

    Directory ancestry is private (0700 leaf); the file is 0600. Writes are
    bounded JSON through exclusive temp creation plus atomic replace. Reads
    validate exact schema and return None on any problem without deleting
    or rewriting the saved bytes.
    """

    def __init__(self, state_dir: Path | None):
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self._memory: tuple[int, int] | None = None

    @property
    def path(self) -> Path | None:
        if self.state_dir is None:
            return None
        return self.state_dir / _NAME

    def load(self) -> tuple[int, int] | None:
        if self._memory is not None:
            return self._memory
        path = self.path
        if path is None:
            return None
        try:
            if path.is_symlink():
                return None
            raw = path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            return None
        if len(raw) > _LIMIT:
            return None
        try:
            info = path.stat()
        except OSError:
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        if os.name == "posix" and (
                info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
            return None
        try:
            value = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        if type(value) is not dict or set(value) != {"version", "x", "y"}:
            return None
        if value.get("version") != _SCHEMA_VERSION:
            return None
        x, y = value.get("x"), value.get("y")
        if not _valid_int(x) or not _valid_int(y):
            return None
        return (x, y)

    def save(self, x: int, y: int) -> None:
        if not _valid_int(x) or not _valid_int(y):
            raise ValueError("Launcher position is outside its bounded range")
        self._memory = (x, y)
        path = self.path
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            return
        payload = json.dumps({"version": _SCHEMA_VERSION, "x": x, "y": y},
                             separators=(",", ":")).encode("utf-8")
        try:
            if os.name == "posix":
                fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    info = os.fstat(fd)
                    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                        return
                finally:
                    os.close(fd)
        except OSError:
            return
        tmp = path.parent / (f"{_NAME}.{os.getpid()}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError:
            return
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                try:
                    os.fsync(stream.fileno())
                except OSError:
                    pass
            try:
                os.replace(tmp, path)
            except OSError:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return
            try:
                if os.name == "posix":
                    os.chmod(path, 0o600)
            except OSError:
                pass
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def reset(self) -> None:
        self._memory = None
        path = self.path
        if path is None:
            return
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
