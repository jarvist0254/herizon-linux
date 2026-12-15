"""Allowlisted offline app-pack catalog and installer for Herizon Linux."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable


CATALOG_PATH = Path(__file__).resolve().parents[1] / "os_image" / "app_catalog.json"
DEFAULT_CACHE = Path("/var/cache/herizon/app-packs")
_PACKAGE = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")


def load_catalog(path: str | Path = CATALOG_PATH) -> dict[str, Any]:
    """Load and validate the static catalog before exposing package names."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or data.get("selection_count") != 200:
        raise ValueError("unsupported or incomplete app catalog")
    packs = data.get("packs")
    entries = data.get("entries")
    if not isinstance(packs, dict) or not isinstance(entries, list):
        raise ValueError("catalog packs and entries are required")
    if len(entries) != 200:
        raise ValueError("catalog must contain exactly 200 direct package selections")
    names: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("catalog entry must be an object")
        name, pack = entry.get("name"), entry.get("pack")
        if not isinstance(name, str) or not _PACKAGE.fullmatch(name):
            raise ValueError("invalid Debian binary package name")
        if name in names:
            raise ValueError(f"duplicate direct package selection: {name}")
        names.add(name)
        if pack not in packs or bool(entry.get("core")) != (pack == "core"):
            raise ValueError(f"invalid pack assignment for {name}")
    if not any(e["pack"] == "core" for e in entries):
        raise ValueError("catalog has no core packages")
    return data


def list_packs(catalog: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return pack labels and counts for a UI; core is listed but not selectable."""
    data = catalog or load_catalog()
    return [
        {
            "id": pack,
            "label": description,
            "core": pack == "core",
            "count": sum(1 for entry in data["entries"] if entry["pack"] == pack),
        }
        for pack, description in data["packs"].items()
    ]


def packages_for_pack(pack: str, catalog: dict[str, Any] | None = None) -> list[str]:
    """Resolve exactly one known optional pack to its direct allowlisted packages."""
    data = catalog or load_catalog()
    if not isinstance(pack, str) or pack not in data["packs"] or pack == "core":
        raise ValueError("select one available optional app pack")
    return [entry["name"] for entry in data["entries"] if entry["pack"] == pack]


def install_pack(
    pack: str,
    *,
    catalog: dict[str, Any] | None = None,
    cache_root: str | Path = DEFAULT_CACHE,
    runner: Callable[..., Any] = subprocess.run,
) -> Any:
    """Install a user-selected pack using only its offline APT cache.

    No command-line options or arbitrary package names are accepted from callers.
    APT is forced offline and uses the standard dpkg database. Package maintainer
    scripts may configure packages, while Debian's policy-rc.d integration blocks
    automatic service start requests during package installation.
    """
    packages = packages_for_pack(pack, catalog)
    archive_dir = Path(cache_root) / pack
    if not archive_dir.is_dir() or not any(archive_dir.glob("*.deb")):
        raise FileNotFoundError(f"offline cache is missing for selected pack: {pack}")
    command = [
        "apt-get",
        "--no-download",
        "--yes",
        "--no-install-recommends",
        "-o",
        f"Dir::Cache::archives={archive_dir}/",
        "install",
        *packages,
    ]
    env = os.environ.copy()
    env.update({"DEBIAN_FRONTEND": "noninteractive", "SYSTEMD_OFFLINE": "1"})
    return runner(
        command,
        check=True,
        text=True,
        env=env,
    )
