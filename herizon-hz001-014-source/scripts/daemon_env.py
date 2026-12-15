"""The daemon's environment, read from the canonical launcher -- SPEC 450.

`scripts/start_ollama.ps1` is the launcher the project actually uses and it sets
TEN `OLLAMA_*` variables. `kv_sweep.py` and `precision_cross.py` each restart the
daemon with their own hand-typed subset of SIX, and their "restore" line puts
back exactly one of them -- the KV cache type.

So a probe leaves the daemon running WITHOUT `OLLAMA_KEEP_ALIVE=10m` and
WITHOUT `OLLAMA_SCHED_SPREAD=0`, permanently, until someone runs the launcher
again. `KEEP_ALIVE` governs how long a model stays resident, which is the whole
subject of the daemon and residency arms and a direct input to every VRAM
figure. No row records any of it (§449), so nothing downstream can notice.

Three copies of one configuration, two of them incomplete, in the one place
where divergence changes measurement conditions invisibly. This module makes the
launcher the single source: the probes ask for the canonical environment and
override only the variable they are deliberately sweeping.
"""
from __future__ import annotations
import pathlib, re

ROOT = pathlib.Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "scripts/start_ollama.ps1"


def canonical_env() -> dict[str, str]:
    """Every `$env:OLLAMA_* = '...'` the canonical launcher sets."""
    out: dict[str, str] = {}
    if not LAUNCHER.exists():
        return out
    for m in re.finditer(r"\$env:(OLLAMA_[A-Z_]+)\s*=\s*'([^']*)'",
                         LAUNCHER.read_text()):
        out[m.group(1)] = m.group(2)
    return out


def env_prelude(**override: str) -> str:
    """PowerShell assignments for the canonical env, with overrides applied.

    Returns a `$env:X='v'; ` string ready to prepend to a Start-Process command.
    An override for a variable the launcher does not set is still applied, and is
    the caller's business -- but it will show up in `canonical_env()` diffs, which
    is the point.
    """
    env = canonical_env()
    env.update(override)
    return "".join(f"$env:{k}='{v}'; " for k, v in sorted(env.items()))


if __name__ == "__main__":
    e = canonical_env()
    print(f"{len(e)} canonical OLLAMA_* setting(s) from "
          f"{LAUNCHER.relative_to(ROOT)}:")
    for k, v in sorted(e.items()):
        print(f"  {k}={v}")
