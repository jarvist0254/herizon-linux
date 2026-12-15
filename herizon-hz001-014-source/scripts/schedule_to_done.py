"""End to end: what is left, in measured GPU-hours -- SPEC 445.

Every stage in the queue knows its own cost or does not, and until now nobody
added them up. The pieces existed: `schedule_estimate.py` measures s/cell
excluding idle gaps (§434), `after_grid.sh` lists the stages (§427 made the list
derivable), and four of those stages declare a GPU-hour figure in their own
headers. What was missing is the sum -- and, more to the point, the NAMES of the
stages that declare nothing, because a schedule that silently treats an
unmeasured stage as free is the same defect as a coverage figure that treats an
unrun cell as passing.

So this prints three numbers and one list:
  * the depth run's remaining cells at the measured rate,
  * the staged work that DECLARES a cost,
  * the total of those two,
  * and every stage that declares nothing, by name.

The third number is a LOWER BOUND and says so. It is not a completion date.
"""
from __future__ import annotations
import re, pathlib, subprocess, sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def measured_rate() -> float | None:
    """s/cell from the existing estimator, not recomputed here (§434/§435)."""
    try:
        out = subprocess.run([sys.executable, "scripts/schedule_estimate.py"],
                             capture_output=True, text=True, cwd=str(ROOT),
                             timeout=300).stdout
    except Exception:                                              # noqa: BLE001
        return None
    m = re.search(r"MEASURED ([\d.]+) s/cell", out)
    return float(m.group(1)) if m else None


def depth_remaining() -> tuple[int, int, int]:
    """(done, total, passes_left) from the runner's own progress line."""
    log = ROOT / "logs/resolve_the_lead.log"
    if not log.exists():
        return 0, 0, 0
    prog = [l for l in log.read_text(errors="ignore").splitlines()
            if re.match(r"\[\d+/\d+\]", l)]
    if not prog:
        return 0, 0, 0
    m = re.match(r"\[(\d+)/(\d+)\]", prog[-1])
    done, total = int(m.group(1)), int(m.group(2))
    # `for _r in 2 3` -- two passes. Which one is running is visible in the log.
    # The pass banner is printed by the LAUNCHER, into its own log -- reading
    # only the runner's log counted zero passes and reported two still to come
    # while the second was already running.
    _txt = log.read_text(errors="ignore")
    _lp = ROOT / "logs/resolve_launch.log"
    if _lp.exists():
        _txt += _lp.read_text(errors="ignore")
    passes_seen = len(re.findall(r"pass to n=\d", _txt))
    return done, total, max(0, 2 - passes_seen)


def _history() -> dict:
    """Measured stage costs, if the queue has run any of them (SPEC 446)."""
    import json
    p = ROOT / "results/stage_costs.json"
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except Exception:                                              # noqa: BLE001
        return {}


def staged() -> list[tuple[str, float | None]]:
    """Each staged script and the GPU-hour figure it declares, if any."""
    ag = (ROOT / "scripts/after_grid.sh").read_text()
    names = []
    for m in re.finditer(r"stage (\w+) bash scripts/([\w_]+\.sh)", ag):
        names.append((m.group(1), m.group(2)))
    out = []
    for stage_name, script in names:
        p = ROOT / "scripts" / script
        cost = None
        # SPEC 446: MEASURED beats declared. The queue times every stage into
        # results/stage_costs.json, so a stage that has run before is priced
        # from its own history rather than from a header a human maintains.
        _h = _history().get(stage_name) or []
        _ok = [r["seconds"] for r in _h if r.get("rc") == 0]
        if _ok:
            cost = sum(_ok) / len(_ok) / 3600.0
            out.append((stage_name, cost))
            continue
        if p.exists():
            # SPEC 445: DECLARED, NOT SCRAPED. The first version read the first
            # "N GPU-h" in each header -- and on `controls_full_suite.sh` that is
            # "~3.1 GPU-hours", the median-derived figure §374 RETIRED, two lines
            # above the correction that replaces it with ~7. Scraping prose for a
            # cost picks up whichever number the prose mentions first, including
            # one it is in the middle of retracting, and this schedule would have
            # published a retracted figure as its own.
            # A cost is a declaration now: `#: GPU_HOURS = 7`. Everything else is
            # undeclared, and undeclared is listed by name rather than assumed.
            m = re.search(r"^#:\s*GPU_HOURS\s*=\s*([\d.]+)",
                          p.read_text(), re.M)
            if m:
                cost = float(m.group(1))
        out.append((stage_name, cost))
    return out


def main() -> int:
    rate = measured_rate()
    done, total, passes_left = depth_remaining()
    rows = staged()
    known = [(n, c) for n, c in rows if c is not None]
    unknown = [n for n, c in rows if c is None]

    print("== what is left ==")
    if rate and total:
        left_this_pass = max(total - done, 0)
        print(f"depth run: {done}/{total} in the current pass, "
              f"{left_this_pass} cell(s) left "
              f"= {left_this_pass * rate / 3600:.1f} GPU-h at {rate:.1f} s/cell")
        if passes_left:
            print(f"           plus {passes_left} further pass(es) of up to "
                  f"{total} cells = {passes_left * total * rate / 3600:.1f} GPU-h "
                  f"before resume credits anything already deep")
    else:
        print("depth run: no measured rate or no progress line -- not estimated")

    tot_known = sum(c for _n, c in known)
    _hist = _history()
    def _src(n):
        return "measured" if [r for r in (_hist.get(n) or []) if r.get("rc") == 0] \
            else "declared"
    print(f"staged work with a known cost: {tot_known:.1f} GPU-h across "
          f"{len(known)} stage(s) -- "
          + ", ".join(f"{n} {c:.2f}h ({_src(n)})" for n, c in known))
    print(f"LOWER BOUND on what remains: "
          f"{(max(total - done, 0) * (rate or 0)) / 3600 + tot_known:.1f} GPU-h")
    print()
    print(f"{len(unknown)} staged stage(s) declare NO cost, and are counted as "
          f"ZERO above:")
    for n in unknown:
        print(f"  - {n}")
    print("A schedule that treats an unmeasured stage as free is the same defect")
    print("as a coverage figure that treats an unrun cell as passing. The number")
    print("above is a floor, not a date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
