"""Clean up the two inert RC3 Cockpit login banners before a first install."""
from pathlib import Path
import hashlib
import stat

STOCK = "0a15ee896a5b835f8f5712406653a0f6d4e0f4e5a2c17d1d4649d29bfbefd8bd"
BANNERS = ("etc/motd.d/cockpit", "etc/issue.d/cockpit.issue")


def clean(root):
    """Act only on the exact RC3 leftovers when no Cockpit package owns the setup."""
    root = Path(root).resolve(strict=True)
    status = root / "var/lib/dpkg/status"
    if status.resolve() != status or not status.is_file():
        return
    packages = status.read_bytes().split(b"\n\n")
    if not any(p.startswith(b"Package: herizon-system\n") for p in packages):
        return
    if any(p.startswith((b"Package: cockpit\n", b"Package: cockpit-ws\n")) for p in packages):
        return
    block = root / "etc/cockpit/disallowed-users"
    if (block.resolve() != block or not block.is_file() or block.stat().st_size != 63
            or hashlib.sha256(block.read_bytes()).hexdigest() != STOCK):
        return
    banners = [root / name for name in BANNERS]
    for item in banners:
        if (item.parent.resolve() != item.parent or not item.is_symlink()
                or item.readlink() != Path("../../run/cockpit/issue")
                or (root / "run/cockpit/issue").exists()):
            return
        if item.lstat().st_uid != 0 or any(p.stat().st_uid != 0 or
                p.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH)
                for p in (item.parent, root / "etc")):
            return
    for item in banners:
        item.unlink()


if __name__ == "__main__":
    clean("/")
