#!/usr/bin/python3
"""Trust only the shipped Herizon launchers after checking their exact bytes."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys

KNOWN_LAUNCHERS = ('herizon-install.desktop', 'herizon-app-packs.desktop')
SOURCE_DIRECTORY = Path('/usr/share/applications')
MAX_FILE_BYTES = 64 * 1024


def _read_regular_file(path: Path, *, root_owned: bool) -> bytes:
    try:
        before = os.lstat(path)
    except OSError as exc:
        raise ValueError('file is unavailable') from exc
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('file is not a regular non-symlink file')
    if root_owned and before.st_uid != 0:
        raise ValueError('system launcher is not root-owned')
    if root_owned and before.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise ValueError('system launcher is writable by group or other')
    if before.st_size > MAX_FILE_BYTES:
        raise ValueError('launcher exceeds 64 KiB')

    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode):
                raise ValueError('opened file is not regular')
            if root_owned and opened.st_uid != 0:
                raise ValueError('opened system launcher is not root-owned')
            if root_owned and opened.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise ValueError('opened system launcher is writable by group or other')
            if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                raise ValueError('file changed during validation')
            data = stream.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise ValueError('file could not be opened safely') from exc
    if len(data) > MAX_FILE_BYTES:
        raise ValueError('launcher exceeds 64 KiB')
    if len(data) != opened.st_size:
        raise ValueError('file changed during validation')
    return data


def trust_known_desktop_launchers(*, home: Path | None = None,
                                  source_directory: Path = SOURCE_DIRECTORY,
                                  runner=subprocess.run, report=print) -> int:
    """Trust matching shipped launchers on this user's Desktop, with bounded diagnostics."""
    try:
        home_path = Path(home) if home is not None else Path.home()
        home_path = home_path.resolve(strict=True)
        desktop = home_path / 'Desktop'
        try:
            desktop_info = os.lstat(desktop)
        except FileNotFoundError:
            report('NOT_PRESENT: Desktop directory is absent')
            return 0
        if not stat.S_ISDIR(desktop_info.st_mode):
            report('REFUSED: Desktop directory is not a regular non-symlink directory')
            return 1
        desktop_path = desktop.resolve(strict=True)
        if not desktop_path.is_relative_to(home_path):
            report('REFUSED: Desktop directory escapes the current home')
            return 1
    except (OSError, RuntimeError, ValueError):
        report('REFUSED: current home or Desktop directory is unavailable')
        return 1

    failed = False
    for name in KNOWN_LAUNCHERS:
        user_file = desktop_path / name
        try:
            user_info = os.lstat(user_file)
        except FileNotFoundError:
            continue
        except OSError:
            report(f'REFUSED: {name}: Desktop launcher cannot be inspected')
            failed = True
            continue
        if not stat.S_ISREG(user_info.st_mode):
            report(f'REFUSED: {name}: Desktop launcher is not a regular non-symlink file')
            failed = True
            continue

        source = Path(source_directory) / name
        try:
            source_bytes = _read_regular_file(source, root_owned=True)
            user_bytes = _read_regular_file(user_file, root_owned=False)
        except ValueError as exc:
            report(f'REFUSED: {name}: {exc}')
            failed = True
            continue
        source_digest = hashlib.sha256(source_bytes).hexdigest()
        if hashlib.sha256(user_bytes).hexdigest() != source_digest:
            report(f'REFUSED: {name}: Desktop launcher differs from the root-controlled source')
            failed = True
            continue
        try:
            result = runner(
                ['gio', 'set', '-t', 'string', str(user_file),
                 'metadata::xfce-exe-checksum', source_digest],
                capture_output=True, text=True, timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            report(f'REFUSED: {name}: gio could not set trusted-launcher metadata')
            failed = True
            continue
        if result.returncode != 0:
            report(f'REFUSED: {name}: gio rejected trusted-launcher metadata')
            failed = True
            continue
        report(f'PASS: {name}: exact root-controlled launcher trusted')
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments:
        print('REFUSED: this helper accepts no path or operation arguments')
        return 2
    return trust_known_desktop_launchers()


if __name__ == '__main__':
    raise SystemExit(main())
