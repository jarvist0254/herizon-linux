"""Resolve API keys without ever writing one to disk.

The keys live in the WINDOWS environment (`DEEPSEEK_API_KEY` is set there), and
this orchestrator runs in WSL, which does not inherit them.  The client layer
correctly refused to reach across on its own -- that is a policy call, not a
client decision -- so the policy is made here, once, explicitly:

  * read from the WSL environment first
  * fall back to querying the Windows environment through cmd.exe
  * hold the value in memory for the life of the process only
  * NEVER write it to a file, a log, a receipt, or a subprocess argv

Values are cached in-process because the cmd.exe round trip costs ~80 ms and the
escalation controller may ask repeatedly.  `describe()` exists so a report can
say WHICH keys were available without saying what they were -- an audit trail
that leaks the thing it audits is worse than none.
"""
from __future__ import annotations

import os
import subprocess
from functools import lru_cache

_CMD = "/mnt/c/Windows/System32/cmd.exe"

#: Keys the farm is allowed to import from the Windows side.  An allowlist, not
#: a pattern: a wildcard would hoover up every credential on the box the first
#: time someone adds one.
IMPORTABLE = (
    "DEEPSEEK_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "HF_TOKEN",
)


@lru_cache(maxsize=32)
def _from_windows(name: str) -> str | None:
    """Read one variable out of the Windows environment.

    `cmd.exe /c echo %VAR%` returns the literal `%VAR%` when unset, which is the
    only reliable "missing" signal -- an empty string can also mean "set to
    empty", and treating those the same would mask a misconfigured key.
    """
    if not os.path.exists(_CMD):
        return None
    try:
        out = subprocess.run([_CMD, "/c", f"echo %{name}%"],
                             capture_output=True, text=True, timeout=15).stdout.strip()
    except Exception:
        return None
    if not out or out == f"%{name}%":
        return None
    return out


def get(name: str) -> str | None:
    """WSL env, then the Windows env for allowlisted names.  None if neither.

    **Not cached at this level** (SPEC 96). It used to be, and the cache covered
    the `os.environ` read as well as the expensive Windows round trip -- so once
    a key had been resolved, changing the environment could not change what this
    returned for the life of the process. Two consequences, both real:

      * a key rotated or corrected mid-process is IGNORED until restart, while
        the process keeps presenting the stale credential; and
      * any test that injects a different key silently exercises the original.
        A probe here set a deliberately invalid key and got back the real
        account's `402 Insufficient Balance` instead of the `401 Authentication
        Fails` that key actually produces -- a negative test that could not
        produce its negative.

    The cost the cache existed for is the ~80 ms `cmd.exe` round trip, and that
    is still paid once: `_from_windows` keeps its own cache. Reading
    `os.environ` is free and is now done live, every call.
    """
    v = os.environ.get(name)
    if v:
        return v
    if name in IMPORTABLE:
        return _from_windows(name)
    return None


def available() -> dict[str, bool]:
    return {k: get(k) is not None for k in IMPORTABLE}


def describe() -> dict[str, str]:
    """Provenance without disclosure: where each key came from and its shape.

    Deliberately reports only the first 3 characters and the length -- enough to
    tell `sk-353...` from `sk-ant-...` when debugging a wrong-key error, not
    enough to be a credential."""
    out: dict[str, str] = {}
    for k in IMPORTABLE:
        wsl = os.environ.get(k)
        v = get(k)
        if v is None:
            out[k] = "absent"
        else:
            out[k] = (f"{'wsl-env' if wsl else 'windows-env'}:"
                      f"{v[:3]}...len={len(v)}")
    return out


def export_into(env: dict[str, str]) -> dict[str, str]:
    """Copy resolved keys into an env dict for a CHILD PROCESS ONLY.

    Used to hand credentials to a spawned worker without them ever touching the
    filesystem.  The caller must not persist the returned dict."""
    for k in IMPORTABLE:
        v = get(k)
        if v:
            env[k] = v
    return env


if __name__ == "__main__":
    import json
    print(json.dumps(describe(), indent=2))
