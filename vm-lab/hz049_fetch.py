"""HZ-049 scratch driver: pin the Debian 13 netinst ISO from the live
cdimage.debian.org listing, download it into the jail, verify SHA-256 against
the published digest from the same directory, record raw evidence.

Run: python E:/JE_Horizon/herizon-linux/vm-lab/hz049_fetch.py
"""
from __future__ import annotations

import sys
import time
import urllib.request
from pathlib import Path

REPO = Path("E:/JE_Horizon/herizon-linux/herizon-hz001-014-source")
sys.path.insert(0, str(REPO))

from li.image.vm import lab, vbox  # noqa: E402

RAW = REPO / "docs" / "verification" / "baseline" / "hz049-raw"
LAB = Path("E:/JE_Horizon/herizon-linux/vm-lab")


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "hz049-vm-lab/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def stream_download(url: str, dest: Path) -> int:
    req = urllib.request.Request(url, headers={"User-Agent": "hz049-vm-lab/1.0"})
    n = 0
    with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as fh:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            n += len(chunk)
    return n


def main() -> int:
    t0 = time.time()
    url, published = lab.pin_iso(fetch)
    name = url.rsplit("/", 1)[-1]
    print(f"PINNED {name}")
    print(f"PUBLISHED_SHA256 {published}")
    dest = LAB / name
    size = stream_download(url, dest)
    print(f"DOWNLOADED {size} bytes in {time.time()-t0:.1f}s -> {dest}")
    computed = lab.sha256_file(dest)
    verdict = lab.verify_iso_digest(dest, published)
    print(f"COMPUTED_SHA256 {computed}")
    print(f"DIGEST_VERDICT {verdict.value}")
    print(f"BOOT_ALLOWED {lab.boot_allowed(verdict)}")
    lab.write_raw_log(
        RAW,
        "hz049-iso-pin-and-digest",
        "$ driver: hz049_fetch.py\n"
        f"pinned_url: {url}\n"
        f"published_sha256 (same directory listing SHA256SUMS): {published}\n"
        f"computed_sha256: {computed}\n"
        f"file_size_bytes: {size}\n"
        f"elapsed_s: {time.time()-t0:.1f}\n"
        f"digest_verdict: {verdict.value}\n"
        f"boot_allowed: {lab.boot_allowed(verdict)}\n",
    )
    return 0 if lab.boot_allowed(verdict) else 2


if __name__ == "__main__":
    raise SystemExit(main())
