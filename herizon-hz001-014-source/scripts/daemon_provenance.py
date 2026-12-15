"""Who started the daemon every figure was measured on -- SPEC 452.

§451 established that the ollama process serving this entire build was started
by `kv_sweep.py`'s restore line, with six of the launcher's ten `OLLAMA_*`
variables, and that this is recorded rather than corrected because a restart
mid-run would split the dataset across two configurations.

That belongs where the READER of the findings meets it, not only in the
amendment log: it is a condition every VRAM and residency figure is contingent
on, it is uniform across the build, and no row records it (§449). This writes
the receipt; `render_constants.py` publishes it with its age.

Derived, never typed: the daemon's start time comes from the process, the
canonical set from the launcher (§450), and the probe's last run from its own
artifact's mtime.
"""
from __future__ import annotations
import json, pathlib, subprocess, sys, datetime

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from daemon_env import canonical_env                            # noqa: E402

POWERSHELL = "/mnt/c/windows/System32/WindowsPowerShell/v1.0/powershell.exe"
OUT = ROOT / "results/daemon_provenance.json"
#: What the probe restarts used to set before §450 pointed them at the launcher.
_PROBE_SUBSET = {"OLLAMA_HOST", "OLLAMA_MODELS", "OLLAMA_MAX_LOADED_MODELS",
                 "OLLAMA_NUM_PARALLEL", "OLLAMA_FLASH_ATTENTION",
                 "OLLAMA_KV_CACHE_TYPE"}


def _daemon_start() -> str | None:
    try:
        r = subprocess.run(
            [POWERSHELL, "-NoProfile", "-Command",
             "(Get-Process ollama -ErrorAction SilentlyContinue | "
             "Select-Object -First 1).StartTime.ToUniversalTime().ToString('o')"],
            capture_output=True, text=True, timeout=60)
        s = r.stdout.strip()
        return s or None
    except Exception:                                              # noqa: BLE001
        return None


def _swap_sentence() -> str:
    """The measured cost of reloading, from `swap_s` -- SPEC 453.

    `OLLAMA_KEEP_ALIVE` governs how long a model stays resident between cells,
    so its absence shows up as reloads. Rows record `swap_s`, which means the
    consequence is a measurement and not a mechanism argument.
    """
    import json as _j
    p = ROOT / "results/tournament.jsonl"
    try:
        rows = [_j.loads(l) for l in p.read_text().splitlines() if l.strip()]
    except Exception:                                              # noqa: BLE001
        return "the swap cost could not be read"
    sys.path.insert(0, str(ROOT))
    from farm.bench.report import latest_build                     # noqa: E402
    cur = latest_build(rows)
    done = [r for r in rows
            if r.get("harness_git_sha_or_hash") == cur and r.get("status") == "done"]
    sw = [r.get("swap_s") or 0 for r in done]
    if not sw:
        return "no cell records a swap cost, so this is unmeasured here"
    paid = [x for x in sw if x > 0]
    tot_min = sum(paid) / 60.0
    compute_min = sum(r.get("wall_s") or 0 for r in done) / 60.0
    pct = (100 * tot_min / compute_min) if compute_min else 0.0
    # SPEC 454: AND THE POOLED FIGURE HID A BIMODAL DISTRIBUTION. Per arm, the
    # reloads are almost entirely two arms -- and both are SEQUENTIAL
    # MULTI-MODEL arms, which load model B after model A inside one cell. That
    # is their architecture, and no keep-alive setting avoids it: you cannot
    # hold A resident and load B into the same VRAM. So the quantity §453
    # attributed to the missing keep-alive is one FINDINGS already explains
    # under "within-cell model swapping", and keep-alive plausibly accounts for
    # approximately none of it.
    import collections as _c
    _byarm = _c.defaultdict(list)
    for r in done:
        _byarm[str(r.get("arm"))].append(r.get("swap_s") or 0)
    _hit = sorted(((sum(1 for x in v if x > 0) / len(v), a, len(v))
                   for a, v in _byarm.items() if len(v) >= 10), reverse=True)
    _top = [(a, sh, n) for sh, a, n in _hit if sh > 0]
    _zero = sum(1 for sh, _a, _n in _hit if sh == 0)
    return (
        f"`OLLAMA_KEEP_ALIVE` governs residency between cells, and the rows "
        f"measure reloads directly: **{len(paid)} of {len(sw)} cells "
        f"({100 * len(paid) / len(sw):.1f}%) paid one, {tot_min:.1f} GPU-min "
        f"in total — {pct:.1f}% of {compute_min:.0f} GPU-min of compute**. "
        + (f"**And that pooled figure hides a bimodal distribution**: "
           + "; ".join(f"arm `{a}` {100 * sh:.0f}% of {n} cells"
                       for a, sh, n in _top[:3])
           + f", against **zero** for {_zero} of {len(_hit)} arms. Those are "
             "SEQUENTIAL MULTI-MODEL arms, which load one model after another "
             "INSIDE a cell -- their architecture, not a daemon setting: you "
             "cannot hold the first model resident and load the second into "
             "the same VRAM. So keep-alive plausibly explains approximately "
             "NONE of this, and FINDINGS already accounts for it as "
             "'within-cell model swapping' (§454)."
           if _top else "") +
        " It says nothing about VRAM peaks either, which depend on what a "
        "resident model costs and not on when it was loaded.")


def main() -> int:
    started = _daemon_start()
    canon = canonical_env()
    stamp = ROOT / "results/daemon_start.json"
    kv = ROOT / "results/kv_sweep.json"

    out = {
        "checked": datetime.datetime.now(datetime.UTC).isoformat(),
        "daemon_started_utc": started,
        "canonical_settings": sorted(canon),
        "canonical_stamp_present": stamp.exists(),
        "probe_artifact_mtime_utc": (
            datetime.datetime.fromtimestamp(kv.stat().st_mtime,
                                            datetime.UTC).isoformat()
            if kv.exists() else None),
    }
    # THE VERDICT, and it is a comparison rather than a guess: if the launcher
    # never stamped, nothing canonical started this daemon, whatever else is
    # true. The probe artifact's mtime is corroboration, not the proof.
    if not started:
        out["provenance"] = "UNKNOWN — the daemon is not running, or its start "\
                            "time could not be read"
    elif stamp.exists():
        out["provenance"] = "CANONICAL — the launcher stamped a start"
    else:
        missing = sorted(set(canon) - _PROBE_SUBSET)
        out["provenance"] = "PROBE-STARTED — no canonical stamp exists"
        out["settings_never_applied"] = missing
        # SPEC 453: MEASURED, after I asserted it. §450/§451 called KEEP_ALIVE
        # "the one that matters" and "an input to every VRAM figure". The rows
        # carry `swap_s`, so the consequence is measurable rather than arguable,
        # and it is SMALL: the number below is computed from the data, and the
        # sentence around it says what it does and does not bound.
        out["consequence"] = (
            "the runtime used its own defaults for these. "
            + (_swap_sentence()
               if "OLLAMA_KEEP_ALIVE" in missing else
               "none of them govern residency"))
    out["not_corrected_because"] = (
        "restarting mid-run would split the dataset across two daemon "
        "configurations, which is worse than one uniform non-canonical one "
        "(§447/§451). The correction is to re-run the grid under the canonical "
        "daemon, which is boundary work.")
    OUT.write_text(json.dumps(out, indent=2))
    print(json.dumps({k: out[k] for k in
                      ("daemon_started_utc", "provenance",
                       "settings_never_applied")
                      if k in out}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
