"""Use the release's signed, fixed App Pack snapshot independently of apt update."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading
from collections import OrderedDict

CACHE = Path("/var/cache/herizon/app-packs")
SNAPSHOT = Path("/usr/share/herizon/offline-apt")
_NAME = re.compile(r"[-+~.a-zA-Z0-9%_]+\Z")
_DIGESTS = OrderedDict()
_DIGEST_LOCK = threading.Lock()
_MAX_DIGESTS = 2048


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _digest_stream(stream, before, *, remember=False):
    key = _identity(before)
    if before.st_ino:
        with _DIGEST_LOCK:
            cached = _DIGESTS.get(key)
            if cached is not None and _identity(os.fstat(stream.fileno())) == key:
                _DIGESTS.move_to_end(key)
                return cached
    digest = hashlib.sha256()
    for chunk in iter(lambda:stream.read(1024*1024), b''):
        digest.update(chunk)
    if _identity(os.fstat(stream.fileno())) != key:
        raise ValueError('Offline file changed while being verified')
    value = digest.hexdigest()
    if remember and before.st_ino:
        with _DIGEST_LOCK:
            _DIGESTS[key] = value
            _DIGESTS.move_to_end(key)
            while len(_DIGESTS)>_MAX_DIGESTS:
                _DIGESTS.popitem(last=False)
    return value


def file_sha256(path: Path) -> str:
    """Hash an artifact, reusing a digest only from the protected snapshot."""
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | getattr(os,'O_NOFOLLOW',0) | getattr(os,'O_NONBLOCK',0)
                 | getattr(os,'O_BINARY',0))
    with os.fdopen(fd,'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or path.is_symlink():
            raise ValueError('Offline artifact is not a regular non-symlink file')
        return _digest_stream(stream,info)


def _file(directory: Path, name: str, sha: str | None) -> bytes:
    if not _NAME.fullmatch(name) or name in (".", ".."):
        raise ValueError("Invalid offline package filename")
    path = directory / name
    if path.resolve(strict=True) != path:
        raise ValueError("Linked offline file or directory")
    for parent in path.parents:
        meta = parent.stat()
        if meta.st_uid or meta.st_mode & 0o022:
            raise PermissionError("Unsafe offline directory: " + str(parent))
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        attrs = os.fstat(fd)
        if not stat.S_ISREG(attrs.st_mode) or attrs.st_uid or attrs.st_mode & 0o022:
            raise PermissionError("Unsafe offline file: " + name)
        if sha is None:
            if not 0 < attrs.st_size <= 4 * 1024 * 1024:
                raise ValueError("Invalid offline package manifest")
            return stream.read()
        if not isinstance(sha,str) or not re.fullmatch(r'[a-f0-9]{64}',sha):
            raise ValueError('Invalid offline checksum')
        if _digest_stream(stream,attrs,remember=True) != sha:
            raise ValueError("Offline file failed checksum: " + name)
    return b""


def check(packs: set[str], *, managed: bool = False) -> None:
    """Check indexes, pins and all selected archives before entering dpkg."""
    data = json.loads(_file(SNAPSHOT, "inventory.json", None))
    packs_to_check = set(packs)
    if managed:
        # Managed APT uses development/ as its archive directory, including
        # that pack's dependency files even for a managed-only selection.
        packs_to_check.add("development")
    if data.get("schema") != 1 or not packs_to_check.issubset(data["packs"]):
        raise ValueError("Unknown App Pack in this release")
    _file(SNAPSHOT, "offline.sources", data["sources"])
    _file(CACHE, "app-pack-versions.tsv", data["table"])
    for name, digest in data["lists"].items():
        _file(SNAPSHOT / "lists", name, digest)
    for pack in sorted(packs_to_check):
        if not re.fullmatch("[a-z0-9-]+", pack):
            raise ValueError("Invalid App Pack")
        for name, digest in data["packs"][pack].items():
            _file(CACHE / pack, name, digest)
    if managed:
        for name, digest in data["extensions"].items():
            _file(CACHE / "development", name, digest)


def command(archives: Path, tokens: list[str]) -> list[str]:
    if archives.parent != CACHE or not re.fullmatch("[a-z0-9-]+", archives.name):
        raise ValueError("Invalid offline archive path")
    if not tokens or not all(re.fullmatch(r"[a-z0-9][a-z0-9+.-]*=[0-9][A-Za-z0-9.+:~-]*", t)
                             for t in tokens):
        raise ValueError("An exact package version is required")
    return [
        "apt-get", "--no-download", "--no-remove", "--yes", "--no-install-recommends",
        "-o", f"Dir::Cache::archives={archives}/", "-o", "Dir::Cache::pkgcache=",
        "-o", "Dir::Cache::srcpkgcache=", "-o", f"Dir::State::lists={SNAPSHOT}/lists/",
        "-o", f"Dir::Etc::sourcelist={SNAPSHOT}/offline.sources",
        "-o", "Dir::Etc::sourceparts=-", "install", *tokens,
    ]
