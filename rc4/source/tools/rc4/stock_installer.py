"""Retire only the two verified, unowned RC3 Debian Live installer leftovers.

This runs from herizon-system's postinst, including when constructing the live
image. An unexpected or incomplete identity/database leaves files untouched.
The separate Herizon installer is never executed or modified.
"""

import hashlib
import os
from pathlib import Path
import posixpath
import stat
import subprocess
import sys

VERSION = b"1.2.4.1~rc.4-1"
HELPER = b"/usr/lib/herizon/stock-installer-cleanup.py"
OFFICIAL = ("usr/local/bin/herizon-install", 0o755, 573,
            "ad8d20733b7f6f4bb6520fa50ab453091d0be2d8f61350315e9d0d557ce3d536")
STOCK = (
    ("usr/bin/calamares-install-debian", 0o755, 878,
     "f11b09c83560600810acc797c0c39419f1a9b2e7e64cc7bd0613be8dfbf4f6cc"),
    ("usr/share/applications/calamares-install-debian.desktop", 0o644, 327,
     "3cf2bcda86a0b40554acee45c759b5fea89c6efcc6a77b72661544cf0481725e"),
)


class Unsafe(ValueError):
    pass


def _lstat(path):
    return path.lstat()


def _fstat(file, path):
    return os.fstat(file.fileno())


def _signature(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid, s.st_nlink,
            s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _parents(root, rel):
    """Require real, root-owned directories that other users cannot alter."""
    parts = Path(rel).parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        raise Unsafe("invalid path")
    current = root
    for part in (None, *parts[:-1]):
        if part is not None:
            current = current / part
        s = _lstat(current)
        if (not stat.S_ISDIR(s.st_mode) or s.st_uid != 0 or
                s.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            raise Unsafe("unprotected directory: " + str(current))


def _read(root, rel, limit, mode=None, size=None):
    """Read a single-link protected regular file and detect replacement."""
    _parents(root, rel)
    path = root / rel
    before = _lstat(path)
    if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_gid != 0
            or before.st_nlink != 1 or before.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
            or (mode is not None and stat.S_IMODE(before.st_mode) != mode)
            or (size is not None and before.st_size != size)
            or before.st_size > limit):
        raise Unsafe("unexpected file metadata: " + str(path))
    with path.open("rb") as file:
        opened = _fstat(file, path)
        if _signature(opened) != _signature(before):
            raise Unsafe("file changed on open: " + str(path))
        data = file.read(limit + 1)
        if (len(data) > limit or len(data) != before.st_size or
                _signature(_fstat(file, path)) != _signature(before) or
                _signature(_lstat(path)) != _signature(before)):
            raise Unsafe("file changed while reading: " + str(path))
    return data, _signature(before)


def _path(line):
    if not line.startswith(b"/") or b"\x00" in line or b"\r" in line:
        raise Unsafe("invalid dpkg path")
    return b"/" + posixpath.normpath(line).lstrip(b"/")


def _aliases(rel):
    name = b"/" + rel.encode("ascii")
    # On merged-/usr, the historical /bin spelling names the same inode.
    if name.startswith(b"/usr/bin/"):
        return {name, b"/bin/" + name[len(b"/usr/bin/"):]}
    return {name}


def _query(root, *args):
    # Do not parse dpkg's update journal: dpkg-query merges it with status.
    query = root / "usr/bin/dpkg-query"
    _read(root, "usr/bin/dpkg-query", 16 * 1024 * 1024, 0o755)
    return subprocess.run([str(query), "--admindir=" + str(root / "var/lib/dpkg"), *args],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=30, check=False,
                          env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})


def _identity(root):
    fmt = "${Package}\t${Version}\t${db:Status-Want}\t${db:Status-Eflag}\t${db:Status-Status}\\n"
    result = _query(root, "--show", "--showformat=" + fmt, "herizon-system")
    expected = b"herizon-system\t" + VERSION + b"\tinstall\tok\t"
    if (result.returncode != 0 or result.stderr or not result.stdout.startswith(expected)
            or result.stdout[len(expected):] not in
            (b"half-configured\n", b"unpacked\n", b"installed\n")):
        raise Unsafe("herizon-system is not the expected configuring package")


def _unowned(root, path):
    name = path.decode("ascii")
    result = _query(root, "--search", "--", name)
    if result.returncode == 0 and result.stdout:
        return False
    absent = b"dpkg-query: no path found matching pattern " + path + b"\n"
    if result.returncode == 1 and not result.stdout and result.stderr == absent:
        return True
    raise Unsafe("dpkg ownership query failed for " + name)


def _database(root):
    _read(root, "var/lib/dpkg/status", 64 * 1024 * 1024)
    _identity(root)
    diversions, _ = _read(root, "var/lib/dpkg/diversions", 4 * 1024 * 1024)
    overrides, _ = _read(root, "var/lib/dpkg/statoverride", 4 * 1024 * 1024)
    lines = diversions.splitlines()
    if len(lines) % 3:
        raise Unsafe("incomplete dpkg diversions")
    guarded = set()
    for i in range(0, len(lines), 3):
        if not lines[i + 2]:
            raise Unsafe("incomplete dpkg diversion owner")
        guarded.update((_path(lines[i]), _path(lines[i + 1])))
    for line in overrides.splitlines():
        fields = line.split(None, 3)
        if len(fields) != 4 or not fields[2] or any(c not in b"01234567" for c in fields[2]):
            raise Unsafe("invalid dpkg statoverride")
        guarded.add(_path(fields[3]))

    info = root / "var/lib/dpkg/info"
    _parents(root, "var/lib/dpkg/info/placeholder")
    lists = sorted(p.name for p in info.iterdir() if p.name.endswith(".list"))
    if "herizon-system.list" not in lists:
        raise Unsafe("missing herizon-system file list")
    owned = set()
    for name in lists:
        data, _ = _read(root, "var/lib/dpkg/info/" + name, 16 * 1024 * 1024)
        entries = {_path(line) for line in data.splitlines()}
        if name == "herizon-system.list" and HELPER not in entries:
            raise Unsafe("herizon-system does not own the cleanup helper")
        owned.update(entries)
    return owned, guarded


def _marked(root, item):
    rel, mode, size, digest = item
    data, signature = _read(root, rel, size, mode, size)
    if hashlib.sha256(data).hexdigest() != digest:
        raise Unsafe("file content differs: " + rel)
    return signature


def _protected_paths(rel):
    paths = set(_aliases(rel))
    for path in tuple(paths):
        while path != b"/":
            path = posixpath.dirname(path)
            paths.add(path)
    return paths


def clean(root):
    """Return removed paths; leave ambiguous or locally changed files alone."""
    root = Path(root).absolute()
    removed = []
    try:
        for rel, *_ in STOCK:
            try:
                _parents(root, rel)
                _lstat(root / rel)
            except FileNotFoundError:
                continue
            break
        else:
            return removed
        # RC3 removes the .desktop file on installation, leaving the guarded
        # Herizon executable. A missing or modified executable is nonstock.
        owned, guarded = _database(root)
        _marked(root, OFFICIAL)
        if guarded & _protected_paths(OFFICIAL[0]):
            raise Unsafe("official installer is diverted or overridden")
        candidates = []
        for item in STOCK:
            rel = item[0]
            if (_aliases(rel) & owned) or (guarded & _protected_paths(rel)):
                continue
            if not all(_unowned(root, path) for path in sorted(_aliases(rel))):
                continue
            try:
                signature = _marked(root, item)
            except (FileNotFoundError, Unsafe):
                continue
            candidates.append((item, signature))
        for item, signature in candidates:
            # Recheck contents and identity immediately before the unlink.
            if _marked(root, item) != signature:
                raise Unsafe("candidate changed before unlink: " + item[0])
            (root / item[0]).unlink()
            removed.append(item[0])
        return removed
    except (OSError, Unsafe, subprocess.SubprocessError) as exc:
        print("Herizon: Debian Live installer cleanup skipped: " + str(exc), file=sys.stderr)
        return removed


if __name__ == "__main__":
    clean("/")
