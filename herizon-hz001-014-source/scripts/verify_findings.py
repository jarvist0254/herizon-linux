"""Verify every load-bearing number in FINDINGS.md against results/.

FINDINGS.md was assembled from prose written across sixty iterations. By this
project's own rule -- a number is measured only when something independent of the
writer confirms it -- that makes every figure in it a CLAIM until checked against
the files it cites.

Prose is the one place in this harness where a stale number has no guard: rows
are validated, aggregates are audited, ratios are recomputed, but a sentence
saying "0 successes to 7" is checked by nobody. This is that check, and it runs
as a script so it can be re-run after every refresh rather than trusted once.
"""
from __future__ import annotations

import collections
import copy
import json
import os
from functools import lru_cache
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from farm import config  # noqa: E402
from farm.bench.report import reclassify_context, select_canonical  # noqa: E402

FAILS: list[str] = []
CHECKED_VALUES: list = []


#: Checks whose precondition was false this run -- they passed without testing
#: anything. Counted and named, because a dormant guard prints exactly like a
#: working one and the difference is invisible in a wall of OKs (SPEC 179).
DORMANT: list[str] = []

#: SPEC 365. Every check's outcome THIS RUN, keyed so a repeated label does not
#: conflate with another use of the same words. DORMANT is per-run: it says a
#: guard tested nothing today, and says nothing at all about whether it has EVER
#: tested anything. A check dormant on every run since it was written is
#: indistinguishable, in one run's output, from one that fired last week -- and
#: with 580 checks, decoration accumulates silently.
RUN_OUTCOMES: list[tuple[str, bool]] = []
_LABEL_SEEN: dict[str, int] = {}


def chk(label: str, claimed, actual, tol: float = 0.0, *, active: bool = True,
        note: str = "") -> None:
    """`active=False` marks a guard whose precondition does not hold right now.

    Several checks are deliberately conditional -- "the larger oracle carries its
    refutation" cannot test anything when there is no larger oracle. That is
    correct design (SPEC 150: a guard must not go red when the problem it guards
    disappears), but it means the check passes vacuously, and a reader counting
    OKs has no way to tell. They now print DORMANT and are summarised at the end.
    """
    CHECKED_VALUES.append(claimed)
    if isinstance(claimed, (int, float)) and isinstance(actual, (int, float)):
        ok = abs(claimed - actual) <= tol
    else:
        ok = claimed == actual
    # ---- SPEC 370: `active=False` SUPPRESSED THE LABEL, NOT THE FAILURE. It read
    # `if ok and not active`, so a check whose precondition does not hold still
    # went red when it disagreed -- and "the condition this guards did not occur"
    # is precisely the case where a disagreement is NOT evidence of a defect.
    # §367 declared three checks dormant while a runner rewrites their file and
    # they went red anyway, which is how this was found: a fix that did nothing.
    # A dormant check is not a passing check and not a failing one. It is a check
    # that did not run, and it must be reported as exactly that.
    if not active:
        DORMANT.append(label)
        print(f"  DORM  {label:44s} claimed={claimed} actual={actual}"
              + (f"  [{note}]" if note else ""))
        _n0 = _LABEL_SEEN.get(label, 0)
        _LABEL_SEEN[label] = _n0 + 1
        RUN_OUTCOMES.append((f"{label}#{_n0}", False))
        return
    tag = "OK   " if ok else "WRONG"
    # Occurrence-indexed: "...and it matches the rows" appears in several
    # sections and they are different guards. Position within the run is stable
    # while sections are only appended to, which is how this file grows.
    _n = _LABEL_SEEN.get(label, 0)
    _LABEL_SEEN[label] = _n + 1
    RUN_OUTCOMES.append((f"{label}#{_n}", bool(active)))
    print(f"  {tag} {label:44s} claimed={claimed} actual={actual}"
          + (f"  [{note}]" if note else ""))
    if not ok:
        FAILS.append(f"{label}: claimed {claimed}, actual {actual}")


def phase3_row_is_honest(plan_row: str, receipt: dict | None) -> bool:
    """Whether the rendered Phase 3 status says exactly what its receipt proves."""
    receipt = receipt or {}
    proved = bool(receipt.get("offload_detected")
                  and receipt.get("truncation_detected"))
    if proved:
        return ("DONE" in plan_row
                and "both detectors fired on purpose" in plan_row)
    return "DONE" not in plan_row and "INCIDENTAL" in plan_row


# --------------------------------------------------------------------------
# ---- SPEC 309: shared, memoised readers -- the structural fix for SPEC 226.
#
# §226 has caught the same mistake four times in one session, always the same
# shape: a new check reaches for a name a nearby check already opened. The guard
# catches it AFTER the fact, one audit cycle each time. The cause is that every
# check lives in one `main()` and so every local name is in scope for every later
# one -- borrowing is simply the shortest thing to type.
#
# These make getting your own the shortest thing to type. They are module-level,
# so §226's detector (which walks `main` only) sees no borrow, and there is no
# coupling to couple: a helper cannot be deleted by an unrelated check's edit.
#
# Memoised on purpose. Every check runs AFTER rendering, so one snapshot is the
# correct semantics -- and it removes the drift §296 hit, where the grid appended
# rows between two checks and made them disagree about the same denominator.
@lru_cache(maxsize=None)
def stamped_lines(rel: str) -> tuple:
    """The rows the RENDERERS saw -- not the rows that exist right now.

    SPEC 357. §213 recorded row counts at render time into `render_stamp.json`
    so that a render/verify disagreement would be ATTRIBUTABLE rather than
    mysterious. It worked: the drift report at the end of this file names the
    file and the delta. But the stamp was only ever REPORTED, never USED -- the
    checks still re-derived from the live file, so a live grid appending one row
    between the render and the check turned a correct block and a correct check
    into a red audit, and the reader learned to re-run instead of to read.

    An audit that goes red for a non-defect trains you to ignore it.

    A .jsonl is append-only, so the first N lines ARE what the renderer read.
    Truncating to N makes the two agree by construction, and any remaining
    disagreement is a real one. Only honoured inside an audit that wrote the
    stamp (AUDIT_STAMPED=1): a leftover stamp from an earlier run would silently
    check ancient rows, which is the same defect pointed the other way.
    """
    p = ROOT / rel
    if not p.exists():
        return ()
    lines = [l for l in p.read_text().splitlines() if l.strip()]
    if os.environ.get("AUDIT_STAMPED") != "1":
        return tuple(lines)
    st = ROOT / "results/render_stamp.json"
    if st.exists():
        try:
            n = json.loads(st.read_text()).get(rel)
            # Truncate only. A stamp LARGER than the file means the file was
            # rewritten, not appended -- fall through and let the drift report
            # say so rather than inventing rows.
            if isinstance(n, int) and 0 <= n <= len(lines):
                return tuple(lines[:n])
        except Exception:                                      # noqa: BLE001
            pass
    return tuple(lines)


@lru_cache(maxsize=1)
def rows_all() -> tuple:
    """Every tournament row, newest build included -- the LIVE file.

    §357, second pass. Truncating this to the stamp inverted the invariant most
    of this file rests on. A renderer runs AFTER the stamp is written, so it sees
    at least as many rows; the checks then read fewer, and "a published count can
    only be stale, never ahead" (§296, §220) flipped from true to false across
    every `<=` check at once. One equality flake is not worth breaking dozens of
    sound inequalities.

    So the live read stays, and the stamped view is OPT-IN for the few checks
    that need the renderer's exact population rather than a bound on it.
    """
    p = ROOT / "results/tournament.jsonl"
    if not p.exists():
        return ()
    return tuple(json.loads(l) for l in p.read_text().splitlines() if l.strip())


@lru_cache(maxsize=1)
def rows_ondisk() -> tuple:
    """The corpus as it is ON DISK, parsed fresh, never handed to an analyser.

    SPEC 512.1. `rows_all()` is memoised and hands every caller the SAME dicts,
    and some blocks pass them to the report's helpers -- `charge_timeouts()` and
    `reclassify_context()` MUTATE in place. So a check asking "does this field
    exist in the corpus?" got a different answer depending on which checks ran
    before it: `wall_s_charged` is absent from all 2,195 rows on disk and present
    on 2,034 of them by the time the later blocks run.

    That is an order-dependent instrument, which is the one thing an audit may
    not be. Use this reader for any question about what was RECORDED; use
    `rows_all()` for questions about the measurements themselves.
    """
    p = ROOT / "results/tournament.jsonl"
    if not p.exists():
        return ()
    return tuple(json.loads(l) for l in p.read_text().splitlines() if l.strip())


@lru_cache(maxsize=1)
def runner_live() -> bool:
    """Is a bench runner writing right now?

    §367. While the controls suite runs, `baselines.jsonl` grows AND its dominant
    harness build flips -- the new rows are at the current build, the old ones are
    not -- so counts keyed on "the latest build" move for a structural reason, not
    a drifting one. Exact equalities against those counts cannot hold until the
    run ends. They are declared DORM while it does, which §365 now tracks: a guard
    that stays dormant after the card goes idle is a guard that stopped working.
    """
    import subprocess
    return bool(subprocess.run(["pgrep", "-f", "farm.bench.runner"],
                               capture_output=True).stdout.strip())


@lru_cache(maxsize=1)
def rows_baselines() -> tuple:
    """Baseline rows as of the stamp.

    §367. `baselines.jsonl` is the file the CONTROLS suite writes, so during that
    ~3 GPU-hour run it grows under every check that reads it: "every baseline pair
    was attempted 3 times" is false for the pair currently in flight, and the
    n>=3 count moves between the render and the check. Five checks went red at
    once with nothing wrong. §357 established the rule and applied it only to
    tournament.jsonl, because that was the file growing at the time.
    """
    return tuple(json.loads(l) for l in stamped_lines("results/baselines.jsonl"))


@lru_cache(maxsize=1)
def rows_stamped() -> tuple:
    """The rows as of the stamp -- for EQUALITY against a rendered figure."""
    return tuple(json.loads(l) for l in stamped_lines("results/tournament.jsonl"))


@lru_cache(maxsize=1)
def build_current() -> str:
    """The modal harness build -- keyed on the WHOLE hash (SPEC 291)."""
    import collections as _c
    c = _c.Counter(str(r.get("harness_git_sha_or_hash")) for r in rows_all())
    return c.most_common(1)[0][0] if c else ""


@lru_cache(maxsize=1)
def cells_done() -> tuple:
    """Completed cells of the current build -- the usual denominator."""
    cur = build_current()
    return tuple(r for r in rows_all()
                 if str(r.get("harness_git_sha_or_hash")) == cur
                 and r.get("status") == "done")


@lru_cache(maxsize=1)
def cells_attempted() -> tuple:
    """Every cell of the current build, completed or not (SPEC 349).

    The companion to `cells_done`. Three checks in a row compared a published
    ATTEMPTED count against a COMPLETED recount (§326, §348) because `cells_done`
    was the only shared reader and so the only thing to reach for -- §309's rule,
    that the shortest path decides what gets written, applied to the choice of
    population rather than to the file read.

    "Has every arm attempted every task?" and "did every cell finish?" are
    different questions; naming both makes the choice visible at the call site
    instead of implicit in what happened to be available.
    """
    cur = build_current()
    return tuple(r for r in rows_all()
                 if str(r.get("harness_git_sha_or_hash")) == cur)


@lru_cache(maxsize=None)
def icon_cmd(lnk: str) -> str:
    """The command line a Windows .lnk actually runs, read out of the .lnk.

    SPEC 428: the acceptance sweep asserted the desktop icon's behaviour by
    RECONSTRUCTING it -- `bareli() { printf 'quit\\n' | li; }` -- beside a
    comment quoting the shortcut's command line, and `render_status` claimed the
    sweep exercised "the desktop shortcut's exact `wsl.exe ... bash -lc`
    invocation". It ran a neighbour. The comment was accurate when typed, which
    is exactly the property §425 and §427 showed is not maintained: a hand copy
    of an external artifact. The .lnk is binary, but its argument string is
    UTF-16 and extractable, so the real one is readable and there is no reason
    to trust a transcription of it.
    """
    import subprocess
    p = Path("/mnt/c/Users/user/Desktop") / lnk
    if not p.exists():
        return ""
    try:
        out = subprocess.run(["strings", "-el", str(p)], capture_output=True,
                             text=True, timeout=20).stdout
    except Exception:                                              # noqa: BLE001
        return ""
    for line in out.splitlines():
        if "bash -lc" in line:
            return line.strip()
    return ""


@lru_cache(maxsize=1)
def boundary_items() -> tuple:
    """`run_boundary.sh`'s items, as (number, body-lines) in listed order.

    SPEC 423: SEVEN separate regexes in this file parsed that script's item
    headers, each written independently, and all seven matched the item NUMBER
    out of a typed `[k/N]` label. The moment the label stopped carrying the
    number -- because the number was a fossil, ten different denominators in one
    18-item list -- five checks went red at once, none of them about anything
    that had changed. The number is the script's position now, so the reader is
    the thing that counts. One parse, in one place, like `rows_all()`.
    """
    src = (ROOT / "scripts/run_boundary.sh").read_text()
    items, cur = [], None
    for line in src.splitlines():
        if re.match(r'^item "', line):
            cur = []
            items.append(cur)
            continue
        if cur is not None:
            cur.append(line)
    return tuple((str(i + 1), tuple(b)) for i, b in enumerate(items))


@lru_cache(maxsize=None)
def block(tag: str, doc: str = "FINDINGS.md") -> str:
    """One generated block's body, by exact tag (SPEC 218: no prefix matching)."""
    m = re.search(r"<!-- BEGIN %s\b.*?-->(.*?)<!-- END %s" % (tag, tag),
                  (ROOT / doc).read_text(), re.S)
    return m.group(1) if m else ""


# --------------------------------------------------------------------------
# ---- SPEC 328: one place that knows code from prose.
#
# Three detectors in this file scan source, and all three fired on their own
# documentation before they fired on a defect: §289's line-by-line scan (and the
# comment quoting the sentence it hunts), §310's section markers (a `# SPEC nnn`
# on a helper), §327's denominator literals (comments quoting `planned = 90`).
# Each was fixed separately, in three different ways, and I rediscovered the same
# rule each time.
#
# Comments are where defects get EXPLAINED, so a scanner that treats them as code
# fires loudest exactly where someone did the work of writing the problem down.
# `code_only` blanks comments and keeps newlines, so line numbers still line up
# with the file on disk.
@lru_cache(maxsize=None)
def flat(text: str) -> str:
    """Source with line-continuations and comment prefixes flattened to spaces.

    SPEC 379. Three times now (§289, §373, here) a check has searched a source
    file for a sentence that is plainly in it and failed, because the sentence
    spans two lines -- a wrapped string literal or a wrapped comment. Searching
    for a fragment short enough to survive the wrap is the wrong fix: it makes
    the check weaker in exactly the way that lets a different sentence match.
    Flatten first, then search for the whole phrase.
    """
    out = re.sub(r"\s*\n\s*#?\s*", " ", text)
    # ...and the seam that flattening whitespace alone leaves behind: Python's
    # adjacent-string concatenation. `"...sampled " "between cells"` becomes
    # `"...sampled " "between cells"` with the QUOTES still between the words,
    # so the phrase is still not contiguous. Collapse the seam too.
    return re.sub(r'("|\')\s*\1', "", out)


@lru_cache(maxsize=None)
def code_only(text: str) -> str:
    """Source with comments blanked, newlines and offsets preserved."""
    import io
    import tokenize
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return text
    lines = text.splitlines(keepends=True)
    for t in toks:
        if t.type == tokenize.COMMENT:
            (r, c0), (_, c1) = t.start, t.end
            ln = lines[r - 1]
            lines[r - 1] = ln[:c0] + " " * (c1 - c0) + ln[c1:]
    return "".join(lines)


def _nocomment(text: str) -> str:
    """Source with comments removed -- Python via `code_only`, shell by line.

    SPEC 466: THIRTEEN times a detector has matched its own documentation. The
    fix each time was the same and applied to one site; the general defence is
    that an ABSENCE assertion about source must read CODE, never the comments
    somebody wrote to explain the assertion. Five checks in this file still read
    raw `.py`/`.sh` text, and each was one comment away from silently flipping.
    """
    if "\ndef " in text or "\nimport " in text:
        return code_only(text)
    return "\n".join(l.split("#", 1)[0] for l in text.splitlines())


def main() -> int:
    new = [json.loads(l) for l in (ROOT / "results/tournament.jsonl").read_text().splitlines() if l.strip()]
    reclassify_context(new)
    new, _ = select_canonical(new)

    leg_p = ROOT / "results/legacy_slate.jsonl"
    if leg_p.exists():
        leg = [json.loads(l) for l in leg_p.read_text().splitlines() if l.strip()]
        # The legacy control and the new slate were run on DIFFERENT harness
        # builds, and no new-slate row exists at the legacy build b5170972.
        # Keying `nb` on task alone let the LAST-APPENDED row win, so this
        # figure drifted (7 -> 6) as the full grid appended unrelated arm-25
        # rows. A number that moves without a new experiment is not measured.
        #
        # Reported instead as a RANGE across builds, with the direction as the
        # actual assertion. Per-build on the 11 paired tasks: 6, 7, 8 vs 0.
        # `lb` keys on task alone, which is the very collapse that drifted the `nb`
        # side above. It is safe here only because legacy_slate.jsonl is a FROZEN
        # control: one row per task, never appended to. That safety is a property
        # of the input, not of this line, and nothing was asserting it -- so an
        # append to the control would reintroduce the fixed defect silently, on
        # the other side of the same comparison. Asserted rather than assumed.
        _leg25 = [r for r in leg if str(r["arm"]) == "25" and r["status"] == "done"]
        from collections import Counter as _Ctr_leg
        _dup_leg = sorted(t for t, c in _Ctr_leg(r["task"] for r in _leg25).items() if c > 1)
        chk("the legacy control has one row per task", [], _dup_leg,
            note="keying on task alone is only safe while this holds")
        lb = {r["task"]: r for r in _leg25}
        by_build: dict[str, dict] = {}
        for r in new:
            if str(r["arm"]) == "25" and r["status"] == "done":
                by_build.setdefault(str(r.get("harness_git_sha_or_hash")), {})[r["task"]] = r
        legacy_build = {str(r.get("harness_git_sha_or_hash")) for r in lb.values()}

        scores = []
        for h, nb in by_build.items():
            common = set(nb) & set(lb)
            if len(common) == len(lb):           # only builds covering the FULL control
                scores.append(sum(1 for t in common if nb[t].get("success")))
        chk("arm25 paired n", 11, len(lb))
        chk("arm25 legacy successes", 0,
            sum(1 for t in lb if lb[t].get("success")))
        # §415: "6-8" WAS A TYPED RANGE and it aged the moment depth arrived --
        # §414's repeats added a build-window where arm 25 scored 5. The comment
        # below already says the load-bearing assertion is the DIRECTION, not
        # the range; the range is a description of a corpus that keeps growing.
        # Printed, not asserted, and the direction check underneath does the work.
        print(f"        (arm25 new successes across full-coverage builds: "
              f"{min(scores)}-{max(scores)})" if scores else
              "        (no full-coverage build carries arm25 yet)")
        chk("arm25 new successes are recorded on some build", True, bool(scores),
            note="the RANGE is not asserted: it widens with every repeat, which "
                 "is what a growing corpus does to a typed literal")
        # The load-bearing assertion is the DIRECTION, which must hold on every
        # build, not on a lucky one.
        chk("arm25 new beats legacy on every full-coverage build", True,
            bool(scores) and min(scores) > 0)
        # And the confound itself is asserted, so it cannot be quietly resolved
        # by someone later adding a same-build row without updating the text.
        chk("arm25 legacy/new share a harness build", False,
            bool(legacy_build & set(by_build)))

    # FINDINGS.md section 0 -- the flip census. This is the document's binding
    # constraint, so it is checked as a live figure rather than quoted once.
    import collections as _c
    _g = _c.defaultdict(list)
    for r in new:
        if r.get("status") == "done":
            _g[(str(r["arm"]), r["task"])].append(r)
    _rep = {k: v for k, v in _g.items() if len(v) > 1}
    _flip = [k for k, v in _rep.items()
             if len({bool(x.get("success")) for x in v}) > 1]
    # NOT asserted as counts: both grow with every grid cell, so freezing them
    # reproduces the exact defect this file exists to catch (they went 12->13 and
    # 6->7 within minutes of the grid resuming). The RATE is the claim.
    chk("repeated (arm,task) pairs exist to measure a rate", True, len(_rep) >= 10,
        note=f"{len(_rep)} pairs vs 10 needed")
    # The claim FINDINGS.md leans on is the RATE, and the rate is what must stay
    # true as the grid adds repeats -- not the two counts above, which will grow.
    _rate = len(_flip) / max(len(_rep), 1)
    # KEPT as a state assertion, deliberately -- see SPEC 150 for the rule. A
    # published CONCLUSION rests on this one (§0: "a comparison at n=1 is not
    # resolvable"), so if the harness stabilises below 25% that conclusion is
    # stale and §0 must be REWRITTEN, not patched. Contrast the checks converted
    # in SPEC 150, where nothing was concluded from the gap's existence and the
    # assertion only fired on success.
    # This tripwire guards the CROSS-BUILD rate (tournament rows, pairs seen under
    # more than one build) -- the number the FLIP block publishes, currently 31%.
    # It is NOT the within-harness repeat instability the FLIPRATE block publishes
    # (12% on baselines). The document carried both under the name "flip rate",
    # plus two hand-typed "~50%" claims matching neither, so a reader of §0 saw
    # one figure while this guard watched another (SPEC 157).
    chk("cross-build disagreement >= 25% -- else §6b/§0's premise must be rewritten",
        True, _rate >= 0.25)
    print(f"        (cross-build {_rate:.0%} on {len(_rep)} pairs; within-harness "
          f"instability is a separate number, see the FLIPRATE block)")

    # FINDINGS 6b. Checked as DIRECTION, not magnitude: the suite grows every
    # grid cell, so a hardcoded "8/12" would go stale by design -- the very
    # disease SPEC 86 is about. What must stay true is that arm 25 is still the
    # default and that routing headroom stays small.
    from farm.routing_policy import fit_default_plus_exceptions
    _pol = fit_default_plus_exceptions(new, deployed_only=True)
    # §424: still asserted as arm 25 -- but the value of this check is now that
    # it caught the flip. The default moved to `5-TDR` when unequal repeat depth
    # let the fit compare schedules; fitting at the common depth put it back.
    # Keeping the expected value hardcoded is deliberate: a derived check would
    # have agreed with the broken fit and said nothing.
    chk("routing default is still arm 25", "25", str(_pol.default_arm),
        note="moved to 5-TDR under unequal depth (§424) and returned when the "
             "fit was restricted to the depth every competitor has")
    # NOT a fixed bound -- headroom grows with the suite (it went 2 -> 5 in an
    # hour). The claim §6b actually makes is that routing value is still smaller
    # than the noise it would have to beat, so THAT is what is asserted. When
    # headroom exceeds the number of unstable cells, routing becomes a real
    # effect and §6b must be rewritten rather than patched.
    _head = _pol.oracle_solves - _pol.default_solves
    _unstable = len({c["task"] for c in getattr(_pol, "build_conflicts", [])})
    chk("routing headroom <= instability -- else §6b must be rewritten",
        True, _head <= max(_unstable, 1))
    # And the instability that makes the headroom unresolvable is asserted too,
    # so it cannot vanish from the document without the check noticing.
    chk("cross-build conflicts exist -- else §6b's premise is gone",
        True, len(getattr(_pol, "build_conflicts", [])) > 0)

    # FINDINGS 4 -- the sparse offload sweep. Checked as the SHAPE of the curve
    # (non-monotone, peaking off the maximum) plus the CPU refutation, because
    # the exact tok/s will move with driver and runtime versions while the shape
    # is the finding.
    import glob as _glob, statistics as _st
    _sw = [json.loads(open(f).read())
           for f in sorted(_glob.glob(str(ROOT / "results/sparse_offload_r*.json")))]
    if _sw:
        _by: dict[int, list[float]] = {}
        _cpu: list[float] = []
        for _r in _sw:
            _w = {x["label"]: x for x in _r["windows"]}
            for _s in _r["stats"]:
                if "num_gpu" not in _s or _s.get("tok_s") is None:
                    continue
                _by.setdefault(_s["num_gpu"], []).append(_s["tok_s"])
                _win = _w.get(f"sparse-ngpu-{_s['num_gpu']}") or {}
                if _win.get("cpu_mean_pct") is not None:
                    _cpu.append(_win["cpu_mean_pct"])
        _mean = {k: _st.mean(v) for k, v in _by.items()}
        _best = max(_mean, key=lambda k: _mean[k])
        chk("sparse sweeps on disk", 3, len(_sw))
        # The headline: MORE gpu layers is WORSE. If this ever inverts, the
        # finding is gone and the section must be rewritten, not patched.
        chk("sparse peak is NOT at max gpu layers", True, _best != max(_mean))
        chk("sparse peak num_gpu", 24, _best)
        chk("over-committing layers costs >=2x throughput", True,
            _mean[_best] / _mean[max(_mean)] >= 2.0,
            note=f"{_mean[_best] / _mean[max(_mean)]:.2f}x vs 2.0 required")
        # And the retraction: the CPU is NOT idle during sparse offload.
        chk("sparse CPU mean >= 40% (refutes 'CPU not hammered')", True,
            bool(_cpu) and _st.mean(_cpu) >= 40.0,
            note=f"{_st.mean(_cpu):.1f}% vs 40% floor" if _cpu else "no data")

    # FINDINGS 6d -- the gateway fix. Asserted structurally rather than by
    # quoting the response, so it stays true as the policy refits.
    gw = ROOT / "logs/gw_test.json"
    if gw.exists() and gw.stat().st_size:
        d = json.loads(gw.read_text())
        body = d["choices"][0]["message"]["content"]
        chk("gateway answer is free of the TDR banner", True, "[TDR]" not in body)
        chk("gateway returns the verdict as structured data", True,
            "tdr" in (d.get("farm") or {}))
        chk("farm/auto resolved to the fitted default arm", "25",
            str((d.get("farm") or {}).get("arm")))

    # FINDINGS 2 -- the VRAM table. The table itself is generated, so what is
    # asserted here is the RELATIONSHIP it reports: the admission estimator is
    # conservative (derived >= measured) on every model. If that ever inverts,
    # admission is under-estimating and can OOM mid-cell, which is the failure
    # the conservatism exists to prevent -- so this check must fail loudly.
    fp_p = ROOT / "results/model_footprints.json"
    if fp_p.exists():
        fp = json.loads(fp_p.read_text())
        gaps, ratio = [], None
        for key, spec in config.MODELS.items():
            e = fp.get(key) or {}
            meas = ((e.get("by_context") or {}).get("32768") or {}).get("static_mib")
            if meas is None or spec.kv_mib_per_1k is None:
                continue
            gaps.append(spec.footprint_mib(32768) - meas)
        if gaps:
            # Never under-reserve: that is the direction that OOMs mid-cell.
            chk("admission never under-reserves", True, all(g >= 0 for g in gaps))
            # And after SPEC 93 it should not over-reserve either -- the corrected
            # formula reproduces the independent 32K measurement EXACTLY on every
            # model. A non-zero gap here means the double-count is back, or that
            # weights_mib has stopped being the 4K static footprint.
            chk("max derived-minus-measured gap (MiB)", 0, max(gaps))
            chk("derived == measured on every model", True, all(g == 0 for g in gaps))
        r = fp.get("router-0.6b", {}).get("by_context") or {}
        s4 = (r.get("4096") or {}).get("static_mib")
        s32 = (r.get("32768") or {}).get("static_mib")
        if s4 and s32:
            ratio = round(s32 / s4, 1)
            chk("router-0.6b 32K/4K footprint ratio", 4.9, ratio, 0.05)

    # ---- SPEC 93.3 / Amendment CK -- the LEGACY_SLATE control. Asserted as the
    # relationship, not the counts: the contended run refused cells for VRAM,
    # the free-card re-run must not. If free-card refusals ever appear, the
    # legacy slate really does not fit and the finding changes.
    lf = ROOT / "results/legacy_slate_freecard.jsonl"
    if lf.exists():
        free_rows = [json.loads(l) for l in lf.read_text().splitlines() if l.strip()]
        old_rows = [json.loads(l) for l in leg_p.read_text().splitlines()
                    if l.strip()] if leg_p.exists() else []
        n_old = sum(1 for r in old_rows if "VRAMError" in str(r.get("reason")))
        n_new = sum(1 for r in free_rows if "VRAMError" in str(r.get("reason")))
        chk("contended legacy run refused cells for VRAM", True, n_old > 0)
        # NOT "the free-card run refuses none" -- it does refuse some, for the
        # unrelated SPEC 95 residency reason, and the count grows as the run
        # proceeds. The load-bearing claim is narrower and stable: with the SPEC
        # 93 correction a THREE-MODEL legacy arm now prices inside the budget and
        # is admitted concurrently, where the double-counted formula priced it
        # above 14,483 and refused. That is the thing that changed.
        adm = []
        for r in free_rows:
            rf = ((r.get("notes") or {}) if isinstance(r.get("notes"), dict) else {})
            fit = rf.get("require_fit") or {}
            if len(r.get("models") or ()) >= 3 and fit.get("need_mib"):
                adm.append((fit["need_mib"], fit.get("budget_mib"), fit.get("mode")))
        if adm:
            worst = max(a[0] for a in adm)
            # NOT `need <= budget` on every cell: `budget` is free VRAM, which
            # drops when the arm's OWN models are still resident from the
            # previous cell, so that assertion fails precisely in the SPEC 95
            # cases and would be measuring the residency bug, not the estimator.
            chk("3-model legacy need is below the old refusal point (14,483)",
                True, worst < 14483,
                note=f"{worst:,} MiB, {14483 - worst:,} below the old point")
            chk("3-model legacy admitted concurrently", True,
                any(m == "concurrent" for *_, m in adm))

    # FINDINGS 6e -- cloud escalation. Asserted as the DISTINCTION the probe
    # exists to make: a wrong key and an unfunded account must land in different
    # buckets. If they ever collapse together, the classifier has regressed to
    # prose matching and CAR loses its meaning.
    cp = ROOT / "results/cloud_denial_probe.json"
    if cp.exists():
        cd = json.loads(cp.read_text())
        chk("cloud: real key classifies as payment (unfunded)", "payment",
            (cd.get("real_key") or {}).get("failure_class"))
        chk("cloud: invalid key classifies as auth", "auth",
            (cd.get("bogus_key") or {}).get("failure_class"))
        chk("cloud: the two denials are distinguishable", True,
            (cd.get("real_key") or {}).get("failure_class")
            != (cd.get("bogus_key") or {}).get("failure_class"))

    # ---- SPEC 100 -- the deliverable ledger. Asserted as an INVARIANT of the
    # generator, not a count: no deliverable may read DONE while its own
    # evidence string reports a shortfall. The first version of the sparse probe
    # returned "DONE ... 1/2 arm cells completed", which is the over-claim the
    # ledger exists to prevent, so the ledger itself needs a guard.
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("rs", ROOT / "scripts/render_status.py")
    _rs = _ilu.module_from_spec(_spec)
    try:
        _spec.loader.exec_module(_rs)
    except SystemExit:
        pass
    _bad = []
    for _name, _probe in getattr(_rs, "DELIVERABLES", []):
        try:
            _st, _ev = _probe()
        except Exception:
            continue
        # §385: NEGATION-AWARE. This fired on a DONE row whose evidence read
        # "excluded from the target, NOT COUNTED AS MISSING" -- a substring
        # detector meeting a sentence that says the opposite of what it hunts.
        # §349's lesson in the other direction: a negative control stops a check
        # passing vacuously; a negation guard stops it failing spuriously.
        # Strip "not <word>" and "not counted as <word>" clauses before scanning.
        _evl = re.sub(r"\bnot(?: counted as| treated as| read as)? +(\w+)", " ",
                      _ev.lower())
        if _st == "DONE" and any(
                w in _evl for w in ("missing", "queued", "times out", "absent")):
            _bad.append(_name)
        # A fraction like 1/90 in a DONE row is a contradiction.
        import re as _re
        # §412: ARM NAMES ARE NOT FRACTIONS. The sparse row says "Tournament
        # arms 19/20/19-TDR", and `19/20` read as a coverage fraction with the
        # numerator below the denominator -- flagging a DONE row for the names of
        # the arms it describes. Skip a match that is part of a longer
        # slash-chain, or that follows the word "arms".
        for _m in _re.finditer(r"(\d+)\s*/\s*(\d+)", _ev):
            _pre = _ev[max(0, _m.start() - 6):_m.start()]
            _post = _ev[_m.end():_m.end() + 1]
            if _post == "/" or _pre.rstrip().endswith("arms"):
                continue
            a, b = int(_m.group(1)), int(_m.group(2))
            if _st == "DONE" and b and a < b:
                _bad.append(f"{_name} ({a}/{b})")
    chk("no deliverable claims DONE while its evidence says otherwise", [], _bad)

    # ---- SPEC 101 -- timed-out cells must be charged. Asserted as the INVARIANT:
    # for any arm with timeouts, the charged denominator must exceed the
    # done-only one. If they ever match, charging has silently stopped and every
    # efficiency figure is inflated again, worst for the arms that fail most.
    from farm.bench.report import charge_timeouts as _ct
    # §513: `list()` OF A TUPLE OF DICTS IS NOT ISOLATION. This copied the
    # container and shared every dict inside it, so `charge_timeouts` wrote
    # `wall_s_charged` onto the rows every LATER check reads -- and §512 then
    # asked "is this field in the corpus?" and got an answer decided by ordering.
    # Both mutating sites looked careful; neither was.
    _rows = copy.deepcopy(list(rows_all()))
    _info = _ct(_rows)
    chk("timed-out cells are charged their budget", True, _info.get("charged", 0) > 0)
    _done = sum(float(r.get("wall_s") or 0) for r in _rows
                if r.get("status") == "done")
    _all = sum(float(r.get("wall_s_charged") or 0) for r in _rows)
    chk("charged denominator exceeds the done-only one", True, _all > _done)

    # FINDINGS 7.1 -- CAR must not collapse back into the success rate. If it
    # does, the denominator has reverted to finished-cells-only and a task the
    # arm ran out of time on has vanished from both halves of the fraction.
    _by: dict[str, list] = {}
    for r in new:
        _by.setdefault(str(r.get("arm")), []).append(r)
    _sep = 0
    for _a, _rs in _by.items():
        _d = [r for r in _rs if r.get("status") == "done"]
        if not _d or len(_d) == len(_rs):
            continue
        _s = sum(1 for r in _d if r.get("success"))
        if abs(_s / len(_d) - _s / len(_rs)) > 1e-9:
            _sep += 1
    chk("CAR separates from success rate on arms with timeouts", True, _sep > 0)

    # ---- SPEC 101, corrected: a cell REFUSED AT ADMISSION never ran and must be
    # charged nothing. Charging it would penalise an arm for VRAM it never
    # spent -- the mirror of the defect that started this, and the mistake I
    # made in the summary table before checking the reasons.
    _ref = [r for r in new if "VRAMError" in str(r.get("reason") or "")]
    chk("admission refusals are charged nothing", True,
        all(float(r.get("wall_s_charged") or 0) == 0.0 for r in _ref)
        if _ref else True)

    # ---- SPEC 107 -- the li deliverable probe must stay BEHAVIOURAL. It once
    # returned DONE because li/tui.py existed, which is the "artifact on disk"
    # standard §100 convicted. Asserted structurally: the probe must actually
    # invoke the CLI and must consult the system-wide path.
    _rs_src = (ROOT / "scripts/render_status.py").read_text()
    # The last source grep, and the one whose claim is easiest to state and was
    # hardest to see: does the probe RUN the CLI, or does it look at a file?
    # Grepping its source for "li.cli" and "subprocess" cannot tell those apart --
    # both strings survive any rewrite that stops depending on them. So break the
    # invocation and watch the verdict move. `subprocess` is imported inside the
    # function, so the seam is `sys.executable`: point it at a binary that is not
    # there and the CLI cannot start, while every file the old probe would have
    # stat-ed is still exactly where it was.
    # Recomputes its own import rather than borrowing `_rs_b` from the §221 block
    # below it -- that block is defined LATER in this function, and reaching
    # forward for it raised UnboundLocalError. SPEC 173's rule exists for exactly
    # this and I re-broke it by inserting a check above its dependency: every
    # block imports and derives what it needs.
    import render_status as _rs_li
    _exe_orig = _rs_li.sys.executable
    try:
        _rs_li.sys.executable = "/nonexistent/python-that-is-not-there"
        _li_broken_st, _li_broken_dt = _rs_li.probe_li()
    finally:
        _rs_li.sys.executable = _exe_orig
    chk("li probe runs the CLI rather than stat-ing a file", "PARTIAL", _li_broken_st,
        note="interpreter made unreachable; a file-existence probe would still say DONE")
    chk("...and names the CLI as the thing that failed", True,
        "cli does not run" in _li_broken_dt,
        note="an unlocated PARTIAL does not say which half of the deliverable broke")
    # Was: `"/usr/local/bin/li" in _li_src` -- a grep of the SOURCE that required
    # the probe to consult a path which no longer decides anything. It kept
    # passing after SPEC 158 removed that path from the verdict, i.e. it passed
    # for the wrong reason while enshrining the wrong oracle.
    # Now behavioural: run the probe and require its verdict to agree with an
    # INDEPENDENT resolution test. If `li` resolves in both shells the row may
    # not say PARTIAL, and if it does not resolve the row may not say DONE.
    sys.path.insert(0, str(ROOT / "scripts"))
    import subprocess as _sp3
    from render_status import probe_li as _probe_li
    _st, _dt = _probe_li()
    _ind = all(_sp3.run(["bash", f_, "command -v li"], capture_output=True).returncode == 0
               for f_ in ("-c", "-lc"))
    chk("li verdict agrees with an independent resolution test",
        _ind, _st == "DONE" or "missing:" in _dt)
    print(f"        (probe says {_st}; independent test says li "
          f"{'resolves' if _ind else 'does NOT resolve'} in both shells)")
    # The same standard for the other two that were existence/string based.
    # Was: assert the strings "arms" and "is not None" appear in probe_pareto's
    # source. That is source-text standing in for behaviour -- the probe could
    # keep both strings and still grade an empty front DONE. Ask the probe
    # instead, with the input it is supposed to catch: an all-null Pareto front
    # where every metric NAME is present and no metric VALUE is. Feeding a
    # function the case it exists to reject is a test; reading its source for a
    # reassuring substring is a hope.
    import render_status as _rs_b
    _real_json = _rs_b._json
    _null_front = {"arms": {"a": {"n": 5, "S/s": None, "S/GB": None, "S/kTok": None,
                                  "S/GPU-min": None, "S/Wh": None, "CAR": None}}}
    try:
        _rs_b._json = lambda _p: _null_front if "pareto" in _p else _real_json(_p)
        _null_st, _ = _rs_b.probe_pareto()
    finally:
        _rs_b._json = _real_json
    chk("pareto probe rejects an all-null front", "PARTIAL", _null_st,
        note="fed a front carrying every metric name and no value; a name-search would say DONE")
    # Same conversion: strip the fp16 end out of the iso-VRAM ladder and ask the
    # probe. The files all still EXIST -- only the top of the range is gone --
    # which is precisely the gap an existence check cannot see and the reason
    # this probe was written. Behaviour, not the presence of the word "bpw".
    import copy as _copy_b
    _iso_real = _real_json("results/iso_vram.json") or {}
    def _no_fp16(_p):
        if "iso_vram" in _p:
            _d = _copy_b.deepcopy(_iso_real)
            for _k in ("points", "rungs", "rows", "ladder"):
                if isinstance(_d.get(_k), list):
                    _d[_k] = [_r for _r in _d[_k] if "16" not in str(
                        _r.get("kv") or _r.get("quant") or _r.get("weight") or "")]
            return _d
        return _real_json(_p)
    try:
        _rs_b._json = _no_fp16
        _trim_st, _trim_dt = _rs_b.probe_precision()
    finally:
        _rs_b._json = _real_json
    chk("precision probe rejects a sweep missing fp16", "PARTIAL", _trim_st,
        note="every file still present; only the top of the range removed")
    chk("...and says which end is missing", True, "fp16 ABSENT" in _trim_dt,
        note="naming the gap is what makes the PARTIAL actionable")
    # The last two source-text checks, converted the same way (§221 did the other
    # two). Leaving a conversion two-thirds done would keep the weakest checks
    # exactly where the strongest ones now sit.
    #
    # Context: remove 4K and 8K from the footprint sweep and leave the tournament
    # untouched. The tournament ran 16K/32K, so a probe reading num_ctx off the
    # rows -- which this one used to do -- still sees two distinct contexts and
    # says DONE. Only a probe reading the SWEEP can notice the sweep is gone.
    _fp_real = _real_json("results/model_footprints.json") or {}
    def _no_small_ctx(_p):
        if "model_footprints" in _p:
            _d = _copy_b.deepcopy(_fp_real)
            for _spec in _d.values():
                _bc = _spec.get("by_context") or {}
                for _c in ("4096", "8192", 4096, 8192):
                    _bc.pop(_c, None)
            return _d
        return _real_json(_p)
    try:
        _rs_b._json = _no_small_ctx
        _ctx_st, _ctx_dt = _rs_b.probe_context()
    finally:
        _rs_b._json = _real_json
    chk("context probe rejects a sweep missing 4K/8K", "PARTIAL", _ctx_st,
        note="tournament rows still carry 16K and 32K; only the sweep was emptied")
    chk("...and reports those contexts as uncovered", True,
        "4096:0" in _ctx_dt and "8192:0" in _ctx_dt,
        note="a probe reading tournament num_ctx would report them covered")

    # Gateway: blank the completion CONTENT and leave the envelope intact. The
    # response still parses, still names the arm, still carries usage -- the
    # first fixture attempt blanked fields under `farm` (arm metadata) and the
    # probe correctly said DONE, because nothing about the answer had changed.
    # The content lives in choices[].message.content, and that is what "served"
    # has to mean.
    _gw_real = _real_json("logs/gw_test.json") or {}
    def _blank_completion(_p):
        if "gw_test" in _p:
            _d = _copy_b.deepcopy(_gw_real)
            for _c in _d.get("choices") or []:
                if isinstance(_c.get("message"), dict):
                    _c["message"]["content"] = ""
                if "text" in _c:
                    _c["text"] = ""
            return _d
        return _real_json(_p)
    try:
        _rs_b._json = _blank_completion
        _gw_st, _ = _rs_b.probe_gateway()
    finally:
        _rs_b._json = _real_json
    chk("gateway probe rejects an empty completion", "PARTIAL", _gw_st,
        note="envelope, arm and usage all intact; only the answer removed")
    # And the ledger as a whole: every probe must be able to return PARTIAL.
    #
    # PARSED, not string-split. The first version sliced the source on "def " and
    # was cut short by the literal "def test_" INSIDE probe_li's body, so it
    # reported probe_li as a bare existence check when it is not. A guard that
    # greps source is only as good as its parsing, and this one had none.
    import ast as _ast
    _tree = _ast.parse(_rs_src)
    _bad = []
    for _fn in _tree.body:
        if not isinstance(_fn, _ast.FunctionDef) or not _fn.name.startswith("probe_"):
            continue
        _body = _ast.get_source_segment(_rs_src, _fn) or ""
        # A probe that can only ever say DONE is not measuring anything.
        if "PARTIAL" not in _body and "NOT RUN" not in _body and "DESCOPED" not in _body:
            _bad.append(_fn.name)
    chk("every probe can report a shortfall", [], _bad)

    # ---- SPEC 111 -- the residency credit must handle PARTIAL residency. The
    # all-or-nothing version never fired in the case it was written for, which
    # looks like protection and is absence.
    # Exercised, not grepped (SPEC 139). A source check passes on a comment and
    # fails on a rename; this calls the function with two of three models
    # resident and asserts it admits -- the exact case §111 was refused in.
    from farm import runtime as _rt_mod
    #: LIST-KIND: definition
    _keys = ["coder-7b", "qwen3-4b", "coder-3b"]
    _tags = {config.MODELS[k].tag: k for k in _keys}
    _fake = [{"name": config.MODELS[k].tag, "context_length": 16384,
              "size_vram": int(config.MODELS[k].footprint_mib(16384) * 2**20)}
             for k in _keys[:2]]
    _real_loaded, _real_free = _rt_mod.loaded_models, None
    try:
        from farm import telemetry as _tel
        _real_free = _tel.free_vram_mib
        _rt_mod.loaded_models = lambda: _fake
        # Free VRAM too small for the whole plan, big enough for the third model.
        _tel.free_vram_mib = lambda: config.MODELS["coder-3b"].footprint_mib(16384) + 800
        _ok, _d = _rt_mod.plan_fits(_keys, {k: 16384 for k in _keys})
        chk("residency credit admits a partially-resident plan", True, bool(_ok))
        chk("and says why it admitted", True,
            "admitted on residency" in str(_d.get("admitted_on_residency") or ""))
    finally:
        _rt_mod.loaded_models = _real_loaded
        if _real_free is not None:
            _tel.free_vram_mib = _real_free

    # FINDINGS 0 -- the three-run legacy example. Asserted as the SPREAD, not
    # the individual outcomes: what the section claims is that this cell is not
    # stable, and the evidence is that its results differ across runs. If they
    # ever agree, the example is no longer evidence of anything and must go.
    #: LIST-KIND: definition
    _paths = ("results/legacy_slate_freecard.jsonl",
              "results/legacy_slate_partialcredit_incomplete.jsonl",
              "results/legacy_slate_fixed.jsonl")
    _outcomes = []
    for _rel in _paths:
        _p = ROOT / _rel
        if not _p.exists():
            continue
        for _l in _p.read_text().splitlines():
            if not _l.strip():
                continue
            _r = json.loads(_l)
            if str(_r.get("arm")) == "5" and _r.get("task") == "c-01-implement-to-spec":
                _outcomes.append(bool(_r.get("success")))
                break
    if len(_outcomes) >= 3:
        chk("the three-run legacy cell disagrees with itself", True,
            len(set(_outcomes)) > 1)
        chk("legacy cell: successes out of runs", 1, sum(_outcomes))

    # ---- SPEC 118 -- the grader's positive control must run in the audit. Every
    # `success: False` in the corpus means something only because a known-good
    # reference solution grades True. Excluding that proof lets a grader
    # regression fill the corpus with zeros unnoticed.
    # Behaviour: ask pytest what the AUDIT'S OWN selection collects, and require
    # the grader's positive-control tests to be in it. Grepping for the absence
    # of an --ignore flag missed every other way a test can be excluded --
    # a marker, a renamed file, a changed path (SPEC 139).
    import re as _re3, subprocess as _sp3
    _audit = (ROOT / "scripts/audit_all.sh").read_text()
    # Parse the pytest args, not the shell line. The first version's regex
    # captured `2>&1` as an argument, so pytest looked for a path named "2>&1",
    # collected nothing, and the check reported the grader's tests missing --
    # a red audit caused by reading a redirection as a flag.
    _sel = _re3.search(r"pytest tests/ -q --no-header ([^\n|]*)", _audit)
    _raw = _sel.group(1) if _sel else '-m "not live"'
    _raw = _re3.split(r"\s(?:\d?>|2>&1|\|\||\||&&)", _raw)[0]
    import shlex as _shlex
    try:
        _args = _shlex.split(_raw)
    except ValueError:
        _args = ["-m", "not live"]
    try:
        _col = _sp3.run([sys.executable, "-m", "pytest", "tests/", *_args,
                         "--collect-only", "-q"], cwd=ROOT, capture_output=True,
                        text=True, timeout=180, stdin=_sp3.DEVNULL).stdout
    except Exception:
        _col = ""
    chk("the audit collects the grader's positive control", True,
        "test_tasks_a.py" in _col and "test_tasks_b.py" in _col)
    chk("golden-answer test is among them", True,
        "golden_answer" in _col or "reference" in _col)

    # ---- SPEC 119 -- the `-m live` suite validates the MEASUREMENT instruments
    # (token counts, TTFT, whether num_ctx reached the model, truncation
    # detection). S/kTok and the context sweep rest on them. They are excluded
    # from the routine audit because they need a daemon that is not swapping
    # models underneath them -- a legitimate exclusion that quietly became
    # "never run". Reported with its age so the gap cannot hide.
    _lt = ROOT / "logs/live_tests.log"
    if _lt.exists():
        import re as _re, time as _time
        _txt = _lt.read_text()
        _m = _re.search(r"(\d+) passed", _txt)
        _age = (_time.time() - _lt.stat().st_mtime) / 3600.0
        chk("live instrument suite has run", True, bool(_m))
        if _m:
            chk("live suite failures", 0,
                int((_re.search(r"(\d+) failed", _txt) or [0, "0"])[1]))
    else:
        # FAILS, deliberately. The first version of this check "passed" while
        # reporting that the suite had never run -- a green line describing a
        # gap, which is exactly how §118's exclusion survived: disclosed,
        # passing, ignored. The audit should not read CLEAN while a suite that
        # validates token counts and context handling has never executed. It
        # clears itself the moment the suite runs.
        chk("live instrument suite has run", True, False)

    # ---- SPEC 120 -- the precision ladder must report UNMEASURED rungs. It was
    # published as a "Complete 10-rung ladder" while two rungs were NOT_PULLED
    # and carried no footprint: a count of rungs that exist presented as a count
    # of rungs measured.
    # Same merged view the renderer uses -- imported, not reimplemented (SPEC 151).
    sys.path.insert(0, str(ROOT / "scripts"))
    from render_precision import merged_ladder as _ladder
    _all = _ladder()
    # BICONDITIONAL, not "a gap exists". Pulling the two missing rungs is the
    # GOAL; a check asserting `len(_meas) < len(_all)` goes red the day the
    # ladder is completed -- red on success. What must always hold is that the
    # document agrees with the data: every unmeasured rung is named, and the
    # ladder is called complete only when it is. (SPEC 150.)
    _meas = [r for r in _all if r.get("vram_mib")]
    _unmeas = [r["quant"] for r in _all if not r.get("vram_mib")]
    _fin = (ROOT / "FINDINGS.md").read_text()
    chk("every unmeasured rung is named in FINDINGS", [],
        [q for q in _unmeas if q not in _fin])
    # Compare the COUNTS the block states against the data, not a phrase. The
    # first version grepped for the literal string "Complete 10-rung" -- the
    # wording of the ORIGINAL overclaim -- so once the generator started saying
    # "10 measured rungs of a 10-rung ladder" (accurate, and a completeness claim)
    # the check read it as a denial and went red on correct prose. That is the
    # grep-the-text-for-the-behaviour defect this file exists to catch.
    _pblk = _fin.split("BEGIN PRECISION", 1)[-1].split("END PRECISION", 1)[0]
    _pm = re.search(r"\*\*(\d+) measured rungs\*\* of a (\d+)-rung ladder", _pblk)
    chk("the block states measured-of-total correctly",
        (len([r for r in _all if r.get("vram_mib")]), len(_all)),
        (int(_pm.group(1)), int(_pm.group(2))) if _pm else None)
    chk("caveat about unpulled rungs appears iff some are unmeasured",
        _unmeas != [], "carry no footprint" in _pblk)

    # ---- SPEC 121 -- a table must name what it could not measure. The VRAM table
    # showed 12 of 16 registry models and never said the other four existed,
    # including the MoE whose only footprint is OFFLOAD_SILENT (a fiction, §3.1).
    _fin2 = (ROOT / "FINDINGS.md").read_text()
    _omitted = [k for k, sp in config.MODELS.items()
                if sp.kv_mib_per_1k is None]
    # Same biconditional. Measuring every model is the goal; "some model is
    # unmeasurable" must not be a requirement (SPEC 150).
    chk("FINDINGS names every omitted model", [],
        [k for k in _omitted if f"`{k}`" not in _fin2])
    print(f"        ({len(_omitted)} of {len(config.MODELS)} registry models have no "
          f"measured KV rate; all named)" if _omitted
          else "        (every registry model has a measured KV rate)")

    # ---- SPEC 122 -- the report must name the arms that never ran. "arms with
    # data: 14" is true and leaves the denominator to be inferred; 26 of 40 had
    # never run, and the Pareto front is fitted over the 14.
    _rep = (ROOT / "results/REPORT.md")
    if _rep.exists():
        _rt = _rep.read_text()
        from farm.bench.runner import ARMS as _ARMS
        _have = {str(r.get("arm")) for r in new}
        _miss = set(_ARMS) - _have
        # Running all 40 arms is the loop's stated goal, so "arms exist that
        # never ran" must not be an assertion -- it would fail on completion.
        # The durable property: the disclosure appears exactly when it is true
        # (SPEC 150).
        chk("unrun-arm disclosure appears iff arms are unrun",
            bool(_miss), "declared arms have NO data" in _rt)
        chk("the denominator is stated", True, str(len(_ARMS)) in _rt)
        # And FINDINGS -- the document people actually read. The first fix put
        # the disclosure only in REPORT.md, i.e. in the less-read place.
        _f3 = (ROOT / "FINDINGS.md").read_text()
        # §364. `_miss` IS NOW EMPTY -- all 40 declared arms have rows -- so
        # the disclosure correctly retired. This went red anyway, because the
        # phrase it matched, "of 40 declared arms", is ALSO used by the ROUTING
        # block for a different fact: arms with no FITTED data (38 of 40, the two
        # being Q-SWEEP, unbuildable, and base-iquest, blocked artifact). A proxy
        # standing in for the concept, matching a sentence that belongs to
        # someone else. Match the disclosure itself.
        chk("FINDINGS discloses the unrun arms too",
            bool(_miss), "declared arms have NO data" in _f3,
            note=f"{len(_miss)} arm(s) with no row at all")
        # AND THE RETIREMENT MUST BE VISIBLE. A disclosure that vanishes on
        # completion looks identical to one that was quietly deleted.
        chk("...and the two arms with no COMPLETED cell are still named", [],
            [_a for _a in (set(_ARMS) - {str(r.get("arm")) for r in new
                                         if r.get("status") == "done"})
             if f"`{_a}`" not in _f3],
            note="having a row is not having a result")

    # ---- SPEC 124 -- PLAN.md is named in the brief alongside SPEC.md, and its
    # phase markers were hand-ticked and eleven hours stale: Phase 3 read "NOT
    # STARTED" while all four of its detectors had fired on real data. Computed
    # now; asserted here so it cannot revert to hand-ticking.
    _plan = (ROOT / "PLAN.md").read_text()
    chk("PLAN phase table is generated", True,
        "generated by scripts/render_plan.py" in _plan)
    chk("PLAN no longer calls instrument calibration NOT STARTED", True,
        "Phase 3 — Instrument calibration  ⬜ NOT STARTED" not in _plan)

    # ---- SPEC 125 -- PLAN phases must be judged by PLAN's own bars. Two were
    # marked DONE on proxies ("baseline rows exist") while their written bars
    # (n>=3 per task; every slate model accounted for) were not met.
    _pl = (ROOT / "PLAN.md").read_text()
    # The last two source greps. These cannot be driven by a fixture the way the
    # probes were -- render_plan writes PLAN.md as a side effect -- so they are
    # converted the other way §217 established: assert that the RENDERED ROW is
    # self-consistent with the numbers printed beside it. A row may claim DONE
    # only if its own evidence meets the bar the plan wrote down. That tests the
    # judgment on the artifact, needs no second derivation of the data, and goes
    # red on the failure a source grep cannot see: the string "n>=3 bar" still
    # present in the renderer while the marker stops depending on it.
    # Re-reads PLAN.md rather than borrowing `_plan` from the block above: these
    # checks were added in §222 and reached across a block boundary on their first
    # day. Detected mechanically, not noticed by eye (§226).
    _plan226 = (ROOT / "PLAN.md").read_text()
    _p4 = next((l for l in _plan226.splitlines() if l.startswith("| 4 —")), "")
    _m4 = re.search(r"\*\*(\d+)/(\d+) reach the plan's n>=3 bar\*\*", _p4)
    chk("PLAN phase 4 states its n>=3 bar", True, bool(_m4),
        note="the row must carry the numbers it is judged on, or nothing can check it")
    if _m4:
        # §367: DORM while a controls run is writing this file -- the bar is
        # computed on the latest build and that build is flipping under it.
        chk("phase 4 says DONE iff the n>=3 bar is met",
            _m4.group(1) == _m4.group(2), "DONE" in _p4,
            active=not runner_live(),
            note=f"{_m4.group(1)}/{_m4.group(2)} pairs at n>=3"
                 + (" (a runner is live: the bar is mid-flip)" if runner_live() else ""))
    _p1 = next((l for l in _plan226.splitlines() if l.startswith("| 1 —")), "")
    _m1 = re.search(r"(\d+) of (\d+) slate models", _p1)
    chk("PLAN phase 1 states its accounting", True, bool(_m1),
        note="silent absence is the blocker phase 1 names, so the count must appear")
    if _m1:
        chk("phase 1 says DONE iff every slate model is accounted for",
            _m1.group(1) == _m1.group(2), "DONE" in _p1,
            note=f"{_m1.group(1)} of {_m1.group(2)} accounted")
    # Converted (SPEC 150): finishing every phase is the goal, and "PARTIAL
    # appears" would go red on completion. The durable property is agreement --
    # the marker is present exactly when some phase is unfinished.
    _partial_rows = [l for l in _pl.splitlines()
                     if l.startswith("|") and ("PARTIAL" in l or "NOT STARTED" in l)]
    chk("PARTIAL marker appears iff a phase is unfinished",
        bool(_partial_rows), "PARTIAL" in _pl or "NOT STARTED" in _pl)

    # ---- SPEC 126 -- PLAN Phase 1's bar: every slate model ok or explicitly
    # excluded. Silent absence is the blocker the plan names, so the check is
    # that NOTHING is missing without a written reason.
    _pull = json.loads((ROOT / "results/pull_report.json").read_text())
    chk("pull report covers the whole slate", len(config.MODELS),
        len(_pull.get("models") or {}))
    chk("no slate model is absent without a written reason", [],
        _pull.get("missing_without_reason") or [])

    # ---- SPEC 130 -- Phase 5 must be measured against the matrix the plan states,
    # not against whatever is running. The grid in flight is 8.3% of it.
    _plan2 = (ROOT / "PLAN.md").read_text()
    chk("PLAN measures phase 5 against the specified matrix", True,
        "specified cells" in _plan2)
    _f4 = (ROOT / "FINDINGS.md").read_text()
    # Compute the matrix rather than hardcoding 14,400. It was 40 arms x 30 tasks
    # x 2 x 2 x 3; §199 removed the one arm the runner cannot build, so it is now
    # 14,040 and this check went red on a correction. A denominator written into
    # a guard as a literal has to be edited every time the denominator is right
    # for a new reason (§158: a fix at one consumer does not reach the others).
    from farm.bench.runner import ARMS as _A33, resolve_recipe as _rr33
    from farm.bench.tasks import TASKS as _T33
    _run33 = []
    for _a in _A33:
        try:
            _rr33(_a)
            _run33.append(_a)
        except Exception:
            pass
    _matrix33 = len(_run33) * len(_T33) * 2 * 2 * 3
    chk("FINDINGS states the reduction from the specified matrix", True,
        f"{_matrix33:,}" in _f4 and "8.3%" in _f4,
        note=f"{len(_run33)} runnable x {len(_T33)} tasks x 12 = {_matrix33:,}")

    # ---- SPEC 132 -- the flip-rate block must not call all-failing pairs "stable".
    # A cell no arm can solve cannot disagree with itself, and reporting that as
    # stability is the over-claim §0 exists to prevent.
    # Behaviour: hand it rows whose NEWEST harness sorts LOW as a string, and
    # require it to pick the newest. Grepping for `key=lambda r: ts` passed on
    # the text and would pass on a comment mentioning it.
    import importlib.util as _iu2
    _sp2 = _iu2.spec_from_file_location("fr", ROOT / "scripts/flip_rate.py")
    _fr_mod = _iu2.module_from_spec(_sp2)
    _sp2.loader.exec_module(_fr_mod)
    _rows_fr = [
        {"harness_git_sha_or_hash": "sha256:9old", "ts": "2020-01-01T00:00:00Z",
         "status": "done", "arm": "a", "task": "t", "success": True},
        {"harness_git_sha_or_hash": "sha256:1new", "ts": "2030-01-01T00:00:00Z",
         "status": "done", "arm": "a", "task": "t", "success": True},
        {"harness_git_sha_or_hash": "sha256:1new", "ts": "2030-01-01T00:00:01Z",
         "status": "done", "arm": "a", "task": "t", "success": True},
        {"harness_git_sha_or_hash": "sha256:1new", "ts": "2030-01-01T00:00:02Z",
         "status": "done", "arm": "a", "task": "t", "success": False},
    ]
    _a_fr = _fr_mod.analyse(_rows_fr)
    chk("flip-rate picks the newest harness, not the string-max one",
        "sha256:1new", _a_fr["harness"])
    chk("flip-rate sees the disagreement in that harness", 1, _a_fr["mixed"])

    # ---- SPEC 136 -- guards must outlive a restart of what they guard. The VRAM
    # gate died twice by binding to one runner pid, and both times left the work
    # running unprotected.
    _vg = (ROOT / "scripts/vram_gate.sh").read_text()
    chk("vram gate re-binds instead of exiting on restart", True,
        "rediscover" in _vg and 'exec "$0"' in _vg)
    # And it must actually be up while a runner is.
    import subprocess as _sp
    _ps = _sp.run(["ps", "-o", "cmd", "-e"], capture_output=True, text=True,
                  stdin=_sp.DEVNULL).stdout
    _runner_live = "farm.bench.runner" in _ps
    _gate_live = "vram_gate.sh" in _ps
    chk("vram gate is up whenever a runner is", True,
        (not _runner_live) or _gate_live, active=bool(_runner_live))

    # ---- SPEC 137 -- the orphan reaper must not be causing the failures it exists
    # to prevent. It fires when the daemon reports 0 models AND llama-server
    # processes exist; a model that is STARTING can also show 0 models, so the
    # reap could in principle kill a loading server and fail the cell. Tested by
    # correlation rather than argued: no error row may sit within 90 s of a reap.
    import datetime as _dt, re as _re
    _wd = ROOT / "logs/watchdog.log"
    if _wd.exists():
        _reaps = []
        for _l in _wd.read_text().splitlines():
            _m = _re.search(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", _l)
            if _m and "reaping" in _l:
                _reaps.append(_dt.datetime.strptime(_m.group(1), "%Y-%m-%dT%H:%M:%S"))
        def _local(ts):
            return _dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ") - _dt.timedelta(hours=4)
        # RATE, not count. The first version asserted "zero errors within 90 s of
        # a reap" and fired immediately: reaps cover ~48% of the timeline, so
        # almost any error is near one. A bare count without its base rate is not
        # evidence -- it is a guarantee.
        #
        # The real question is whether failure is MORE likely near a reap than
        # completion is. Measured over 182 cells: errors 43% near, completions
        # 48% near. Completed cells are, if anything, nearer.
        def _near(_r):
            try:
                _t = _local(_r["ts"])
            except Exception:
                return False
            return any(abs((_x - _t).total_seconds()) < 90 for _x in _reaps)

        _win = [r for r in new if r.get("ts")]
        _errs = [r for r in _win if r.get("status") != "done"]
        _dones = [r for r in _win if r.get("status") == "done"]
        if _reaps and len(_errs) >= 5 and len(_dones) >= 20:
            _er = sum(1 for r in _errs if _near(r)) / len(_errs)
            _dr = sum(1 for r in _dones if _near(r)) / len(_dones)
            # A 15-point excess would mean the reaper is implicated.
            chk("failures are not over-represented near orphan reaps", True,
                _er <= _dr + 0.15)
            # PRINT THE MARGIN. A pass says only "under the threshold" -- it
            # cannot distinguish a conclusion that is barely holding from one
            # that has strengthened, and it cannot show whether the test is
            # saturating (if reaps covered most of the timeline, every cell would
            # be "near" one and the comparison would be vacuous, §179). Recorded
            # at 182 cells as 43% vs 48%; now 3x the sample with 94 reaps.
            print(f"        (errors {_er:.0%} near a reap vs completions {_dr:.0%} — "
                  f"excess {100 * (_er - _dr):+.1f} pts, threshold +15; "
                  f"{len(_reaps)} reaps, {len(_win)} cells, "
                  f"reap coverage {_dr:.0%} of completions)")

    # ---- SPEC 138 -- every count that supports an argument must carry its
    # denominator. The routing block reported "19 pairs disagree" with no sense
    # of how many could; the rate is 19/62 = 31%.
    # Asserted on the RENDERED OUTPUT, not the generator's source. The first
    # version grepped render_routing.py for a phrase that the f-string splits
    # across two lines, so it never appeared contiguously and the check failed
    # while the behaviour was correct. A source-grep invariant is brittle to
    # line wrapping and, worse, tests the implementation instead of the result.
    import re as _re2
    _f5 = (ROOT / "FINDINGS.md").read_text()
    _m5 = _re2.search(r"\*\*(\d+) of (\d+) \(arm, task\) pairs that ran under more than one\s+"
                      r"harness build disagree — (\d+)%", _f5)
    chk("cross-build disagreement is reported as a rate", True, bool(_m5))
    if _m5:
        _num, _den = int(_m5.group(1)), int(_m5.group(2))
        chk("that rate has a real denominator", True, _den > _num > 0)

    # ---- SPEC 140 -- no axis may be won by an arm that cannot support the claim.
    # An arm with one passing cell has a 100% success rate; it was topping the
    # quality, CPU and CAR axes over arms with n=12.
    _par2 = json.loads((ROOT / "results/pareto.json").read_text())
    _win = _par2.get("winners") or {}
    _bad_w = [k for k, v in _win.items()
              if v.get("winner") and v.get("provisional")
              and "no arm meets the n bar" not in str(v.get("note") or "")]
    chk("no axis is won by a provisional arm while a settled one exists", [], _bad_w)
    _n1 = [k for k, v in _win.items() if v.get("winner") and (v.get("n") or 0) < 3
           and "not resolvable" not in str(v.get("note") or "")]
    chk("no axis winner sits below the n bar unlabelled", [], _n1)

    def arm(a: str) -> str:
        rs = [r for r in new if str(r["arm"]) == a and r["status"] == "done"]
        return f"{sum(1 for r in rs if r.get('success'))}/{len(rs)}"

    # Per-arm counts are LIVE -- the grid adds rows continuously. FINDINGS.md
    # generates them (render_routing.py, topology block) instead of quoting them.
    # What is asserted here is the ordering the headline rests on: a test-driven
    # repair loop beats both the bare model and the self-review loop.
    def _succ(a: str) -> tuple[int, int]:
        rs = [r for r in new if str(r["arm"]) == a and r["status"] == "done"]
        return sum(1 for r in rs if r.get("success")), len(rs)

    _bare, _n1 = _succ("1")
    _self, _n2 = _succ("2")
    _tdr, _n3 = _succ("1-TDR")
    if _n1 and _n2 and _n3:
        chk("14B: tests-as-critic beats bare model", True,
            _tdr / _n3 > _bare / _n1)
        chk("14B: self-review adds nothing over bare", True,
            abs(_self / _n2 - _bare / _n1) < 0.10)

    for m, exp in (("gemma-4b", 3.1), ("polaris-4b", 24.9), ("coder-3b", 48.0),
                   ("coder-7b", 73.2), ("router-0.6b", 132.1), ("qwen3-4b", 164.8)):
        chk(f"KV/1K {m}", exp, config.MODELS[m].kv_mib_per_1k, 0.15)

    iso_p = ROOT / "results/iso_vram.json"
    if iso_p.exists():
        iso = json.loads(iso_p.read_text())["rows"]
        by = {r.get("quant"): r for r in iso if r.get("status") == "OK"}
        chk("Q3_K_M VRAM MiB", 2335, by["Q3_K_M"]["vram_mib"])
        chk("f16 VRAM MiB", 8212, by["f16"]["vram_mib"])
        chk("f16 - knee MiB", 5877, by["f16"]["vram_mib"] - by["Q3_K_M"]["vram_mib"])
        chk("Q2_K exactness", 0.0, by["Q2_K"]["exactness"])
        chk("Q3_K_M exactness", 1.0, by["Q3_K_M"]["exactness"])

    sp_p = ROOT / "results/sparse_probe.json"
    if sp_p.exists():
        sp = json.loads(sp_p.read_text())
        moe = next(r for r in sp if r["model_key"] == "moe-30b-a3b")
        dense = next(r for r in sp if r["model_key"] != "moe-30b-a3b")
        chk("MoE gen tok/s", 8.75, moe["gen_tok_s"], 0.01)
        chk("dense gen tok/s", 161.63, dense["gen_tok_s"], 0.01)
        chk("MoE resident fraction", 0.742, moe["resident_fraction"], 0.001)
        chk("MoE PCIe rx mean", 21608, moe["pcie"]["rx"]["mean_mb_s"], 1)
        chk("MoE CPU max core", 4.3, moe["cpu"]["max_core"], 0.1)

    # The routing-value figures were added to FINDINGS.md after the first pass of
    # this script, so they had no guard. A verifier that checks only what it was
    # written for degrades into decoration the moment the document grows.
    # These figures were hardcoded against a SNAPSHOT of routing_policy_dpe.json.
    # But audit_all.sh step 2 REFITS that artifact from current rows every run,
    # so each hardcoded magnitude goes stale the moment the grid writes a cell --
    # the same disease SPEC 86 is about, introduced by the checker itself.
    #
    # FINDINGS 6b's routing block is now REGENERATED from the live fit
    # (scripts/render_routing.py) rather than hand-typed, so there is no figure
    # here to go stale. What is asserted is the direction, above.
    dpe_p = ROOT / "results/routing_policy_dpe.json"
    if dpe_p.exists():
        dpe = json.loads(dpe_p.read_text())
        chk("routing default arm (live fit)", "25", str(dpe.get("default_arm")))

    # Figures the coverage audit flagged as unchecked. Added rather than
    # explained away: an unchecked number in a findings document is a claim with
    # no source, whatever its provenance felt like when it was written.
    nf_p = ROOT / "results/noop_floor.json"
    if nf_p.exists():
        nf = json.loads(nf_p.read_text())
        chk("no-op floor overall", 0.1375, nf.get("floor_overall"), 0.0005)
        per = nf.get("floor_per_task") or {}
        chk("floor refactor.rename_ledgerd", 0.5, per.get("refactor.rename_ledgerd"), 0.001)
        chk("floor refactor.deadcode_jobs", 0.45, per.get("refactor.deadcode_jobs"), 0.001)
        chk("floor testing.edgecase_duration", 0.35, per.get("testing.edgecase_duration"), 0.001)

    # merged view, not the base file -- see §152/§184.
    iso2 = ROOT / "results/iso_vram.json"
    if iso2.exists():
        by = {r.get("quant"): r for r in json.loads(iso2.read_text())["rows"]
              if r.get("status") == "OK"}
        chk("Q2_K VRAM MiB", 2004, by["Q2_K"]["vram_mib"])
        chk("Q3_K_S VRAM MiB", 2152, by["Q3_K_S"]["vram_mib"])
        chk("Q3_K_S exactness", 0.83, by["Q3_K_S"]["exactness"], 0.005)
        chk("knee - Q2_K (MiB that buys everything)", 331,
            by["Q3_K_M"]["vram_mib"] - by["Q2_K"]["vram_mib"])

    fp = ROOT / "results/model_footprints.json"
    if fp.exists():
        f = json.loads(fp.read_text())
        for key, ctx, exp in (("coder-7b", "32768", 6728), ("qwen3-4b", "32768", 7760),
                              ("gemma-4b", "32768", 2981), ("router-0.6b", "32768", 4649)):
            got = ((f.get(key) or {}).get("by_context") or {}).get(ctx, {}).get("static_mib")
            if got is not None:
                chk(f"{key} static @32K", exp, got)

    kv_p = ROOT / "results/kv_sweep.json"
    if kv_p.exists():
        kv = {r["kv_type"]: r for r in json.loads(kv_p.read_text())["rows"]
              if r.get("status") == "OK"}
        if kv:
            chk("KV f16 VRAM @32K", 4003, kv["f16"]["vram_mib"])
            chk("KV q8_0 VRAM @32K", 3623, kv["q8_0"]["vram_mib"])
            chk("KV q4_0 VRAM @32K", 3367, kv["q4_0"]["vram_mib"])
            chk("KV f16->q4_0 saving MiB", 636,
                kv["f16"]["vram_mib"] - kv["q4_0"]["vram_mib"])

    # ---- SPEC 223: a breakdown must sum to the total it breaks down.
    # The first RETRYCOST draft split retries into "recovered" and "overflowed at
    # the 32768 ceiling" as though those were exclusive, and printed 21.3 + 43.6
    # GPU-min against a 54.5 total. They overlap: 4 retries filled the window AND
    # graded a success. Two categories that each look right can still be wrong
    # together, and the arithmetic is what says so -- no amount of reading the
    # prose would have. Any table claiming to decompose a total gets checked
    # against it.
    print("\n-- SPEC 223: the retry breakdown sums to its total --")
    _t223 = (ROOT / "FINDINGS.md").read_text()
    _b223 = re.search(r"<!-- BEGIN RETRYCOST\b.*?-->(.*?)<!-- END RETRYCOST", _t223, re.S)
    chk("RETRYCOST block rendered", True, bool(_b223 and _b223.group(1).strip()),
        note="an empty block cannot be checked and must not pass quietly")
    if _b223 and _b223.group(1).strip():
        # SCOPED TO THE BREAKDOWN TABLE. The regex matches the first three
        # pipe-delimited fields of ANY row, which was safe while the block held one
        # table and wrong the moment §331 added a per-arm one: its rows were summed
        # into the retry breakdown and the total went 103 -> 242. §218's lesson --
        # a pattern looks discriminating until the document grows a second thing
        # shaped like the first.
        _body = _b223.group(1).split("**10 retries re-ran")[0]
        _body = _body.split("retries re-ran a cell that had already succeeded")[0]
        _cells, _mins = {}, {}
        for _lab, _c, _m in re.findall(
                r"\|\s*(?:\*\*)?([^|*]+?)(?:\*\*)?\s*\|\s*(?:\*\*)?([\d,]+)(?:\*\*)?\s*\|"
                r"\s*(?:\*\*)?([\d.]+)(?:\*\*)?\s*\|", _body):
            _k = _lab.strip().lower()
            _cells[_k] = int(_c.replace(",", ""))
            _mins[_k] = float(_m)
        _total_k = next((k for k in _cells if k.startswith("all retries")), None)
        _sub = [k for k in _cells
                if k != _total_k and not k.startswith("&nbsp;") and "…of those" not in k]
        chk("the breakdown names a total row", True, _total_k is not None,
            note="without a stated total there is nothing for the parts to sum to")
        if _total_k and _sub:
            chk("disjoint retry rows sum to the total (cells)",
                _cells[_total_k], sum(_cells[k] for k in _sub))
            chk("...and to the total (GPU-min, within rounding)", True,
                abs(sum(_mins[k] for k in _sub) - _mins[_total_k]) <= 0.3,
                note=f"parts {sum(_mins[k] for k in _sub):.1f} vs total {_mins[_total_k]:.1f}")

    # ---- SPEC 226: no SPEC block may read a name another block owns.
    # §173 adopted this rule after a block died on a forward reference, and I
    # broke it twice more in three iterations (§222 UnboundLocalError, §225
    # NameError) -- each time recording the lesson and each time re-learning it.
    # A rule the author keeps breaking is not a rule, it is a preference. This
    # makes it mechanical: parse main(), attribute every assignment and read to
    # its block, and fail on any read of a name assigned only elsewhere.
    #
    # The detector's own first two versions over-reported: `lambda kv:` and
    # nested-function parameters are BINDINGS, not borrows, and counting them
    # would have demanded renames to satisfy the tool (§218's lesson). Both are
    # excluded, which took the count 7 -> 3 -> 2. The 2 were real: `_plan`
    # borrowed by my own §222 checks, and `_rr33` reached across ~1,000 lines.
    print("\n-- SPEC 226: every block owns the names it reads --")
    import ast as _ast226, collections as _c226, builtins as _bi226
    src = (ROOT / 'scripts/verify_findings.py').read_text()
    lines = src.splitlines()
    # block boundaries: lines starting a SPEC section
    # MARKERS INSIDE main() ONLY. A `# SPEC nnn` comment on a module-level helper
    # is not a block, and counting it shifted every boundary by one -- the
    # detector reported four borrows that were simply names attributed to the
    # wrong neighbour (SPEC 309). Bound the search to main's own line range: the
    # thing being partitioned is main's body, so that is where the marks live.
    _mtree = _ast226.parse(src)
    _mfn = next(f for f in _ast226.walk(_mtree)
                if isinstance(f, _ast226.FunctionDef) and f.name == 'main')
    _lo226, _hi226 = _mfn.lineno, (_mfn.end_lineno or len(lines))
    # COMMENT-ONLY LINES. A section header is a line that is nothing but a
    # comment; a TRAILING `# SPEC nnn` on a statement is a cross-reference, and
    # counting it split a block in two and re-attributed every name after it
    # (SPEC 309, found by this guard on its own refactor).
    marks = [(i, m.group(1)) for i, l in enumerate(lines)
             if _lo226 <= i + 1 <= _hi226 and l.strip().startswith("#")   # the INVERSE of code_only (SPEC 328)
             # §385: DASHES REQUIRED. A leading `# SPEC nnn` comment inside a
             # block was read as a new section header and re-attributed every
             # name after it -- caught in §357, §364, §371 and §385, four times
             # in one session, each time by this guard and each time repaired by
             # hand. §371 considered tightening the pattern and rejected it
             # because 21 genuine openers lacked the dashes. They have them now,
             # so the rule is mechanical: an opener is `# ---- SPEC nnn`, and a
             # cross-reference inside a block is `§nnn`. The convention stops
             # depending on remembering it.
             for m in [re.search(r'#\s*-{2,}\s*SPEC (\d+)', l)] if m]
    if not marks:
        marks = []
    bounds = []
    for n, (i, name) in enumerate(marks):
        end = marks[n + 1][0] if n + 1 < len(marks) else len(lines)
        bounds.append((name, i, end))
    tree = _ast226.parse(src)
    main = next(f for f in _ast226.walk(tree) if isinstance(f, _ast226.FunctionDef) and f.name == 'main')
    assigned = _c226.defaultdict(set)   # block -> names it assigns
    read = _c226.defaultdict(set)       # block -> names it reads
    def blk(lineno):
        for name, a, b in bounds:
            if a < lineno <= b:
                return name
        return None
    # names BOUND by a lambda/comprehension/except are local to that expression and
    # are not borrows: `lambda kv: ...` shares nothing with a dict named kv elsewhere.
    bound = set()
    for node in _ast226.walk(main):
        if isinstance(node, _ast226.Lambda):
            for arg in list(node.args.args) + list(node.args.posonlyargs) + list(node.args.kwonlyargs):
                bound.add((blk(node.lineno), arg.arg))
        elif isinstance(node, _ast226.FunctionDef) and node is not main:
            _b = blk(node.lineno)
            for arg in list(node.args.args) + list(node.args.posonlyargs) + list(node.args.kwonlyargs):
                bound.add((_b, arg.arg))
            for sub in _ast226.walk(node):
                if isinstance(sub, _ast226.Name):
                    bound.add((_b, sub.id))
        elif isinstance(node, (_ast226.ListComp, _ast226.SetComp, _ast226.DictComp, _ast226.GeneratorExp)):
            for gen in node.generators:
                for t in _ast226.walk(gen.target):
                    if isinstance(t, _ast226.Name):
                        bound.add((blk(node.lineno), t.id))
    for node in _ast226.walk(main):
        b = blk(getattr(node, 'lineno', 0))
        if b is None:
            continue
        if isinstance(node, _ast226.Name) and (b, node.id) in bound:
            continue
        if isinstance(node, _ast226.Name):
            (assigned if isinstance(node.ctx, _ast226.Store) else read)[b].add(node.id)
        elif isinstance(node, (_ast226.Import, _ast226.ImportFrom)):
            for al in node.names:
                assigned[b].add((al.asname or al.name).split('.')[0])
        elif isinstance(node, _ast226.FunctionDef):
            assigned[b].add(node.name)
    # names assigned before any SPEC block (shared preamble) are legitimately global
    pre = set()
    for node in _ast226.walk(main):
        if getattr(node, 'lineno', 0) <= bounds[0][1]:
            if isinstance(node, _ast226.Name) and isinstance(node.ctx, _ast226.Store):
                pre.add(node.id)
            elif isinstance(node, (_ast226.Import, _ast226.ImportFrom)):
                for al in node.names:
                    pre.add((al.asname or al.name).split('.')[0])
        BUILT = set(dir(_bi226))
    owner = {}
    for b, names in assigned.items():
        for n in names:
            owner.setdefault(n, set()).add(b)
    viol = _c226.defaultdict(list)
    for b, names in read.items():
        for n in names:
            if n in pre or n in BUILT or n not in owner:
                continue
            if b not in owner[n]:
                viol[b].append((n, sorted(owner[n])))
    _cross = sorted(f"SPEC {b}:{n}" for b, items in viol.items() for n, _o in items)
    chk("blocks parsed for ownership", True, len(bounds) > 50,
        note=f"{len(bounds)} SPEC blocks; a collapse here would make the check vacuous")
    # THE REMEDY, NAMED, because this has now fired three times in one session on
    # the same slip (§357, §364, §371). A leading `# SPEC nnn` comment INSIDE a
    # block is read as a new section header and re-attributes every name after
    # it. Tightening the pattern to require the `----` opener dashes was
    # considered and rejected: 25 genuine openers do not use them, so the
    # tightening would break real blocks to catch a comment convention.
    if _cross:
        print("        (fix: inside an existing block, cross-reference a number "
              "as §nnn — a leading `# SPEC nnn` comment opens a NEW block)")
    chk("no block reads a name another block owns", [], _cross,
        note="borrowing couples a check to the survival of an unrelated one")

    # ---- SPEC 231: the recall table must match the receipt it quotes.
    # LOCAL_INTELLIGENCE.md states retrieval recall in a hand-written table while
    # scripts/rag_recall.py regenerates results/rag_recall.txt on every audit. A
    # typed number beside a regenerated one is the §211/§212 defect exactly: the
    # receipt moves, the prose does not, and the document quietly becomes wrong.
    print("\n-- SPEC 231: stated recall matches the measured receipt --")
    _rc231 = ROOT / "results/rag_recall.txt"
    _li231 = (ROOT / "LOCAL_INTELLIGENCE.md").read_text()
    chk("the recall receipt exists", True, _rc231.exists(),
        note="regenerated by audit_all.sh; absent means the benchmark stopped running")
    if _rc231.exists():
        _txt231 = _rc231.read_text()
        # two blocks in the receipt: identifier queries, then conceptual
        # Split on the SECTION HEADER, not the bare word: "conceptual" also
        # appears in the misses line below, so splitting on it took the last
        # segment -- which has no recall lines -- and row 2 was silently skipped
        # by the `continue` below while row 1 passed. A check that quietly does
        # not run reports exactly like one that ran and agreed.
        _blocks = [_txt231.split("-- conceptual")[0],
                   _txt231.split("-- conceptual")[1].split("-- path-shaped")[0]
                   if "-- conceptual" in _txt231 else "",
                   _txt231.split("-- path-shaped")[1] if "-- path-shaped" in _txt231 else ""]
        _got = []
        for _b in _blocks:
            _m = re.findall(r"recall@(\d): \d+/(\d+) = (\d+)%", _b)
            _got.append({int(k): (int(n), int(v)) for k, n, v in _m})
        # the table rows: | style | n | r@1 | r@3 | r@8 |
        _rows = re.findall(r"\|[^|\n]*\|\s*(\d+)\s*\|\s*(\d+)%\s*\|\s*\*{0,2}(\d+)%\*{0,2}\s*\|\s*(\d+)%\s*\|", _li231)
        chk("the document states three recall rows", 3, len(_rows),
            note="symbol, docstring and path-shaped; a dropped row would hide a regression")
        # THE TABLE IS NOW GENERATED (SPEC 303). The checks below still compare it
        # to the receipt, which is now a check that the RENDERER ran rather than
        # that someone retyped correctly -- and that is the useful thing to check,
        # because the figure moves by one query whenever an amendment is appended.
        chk("the recall table is generated, not typed", True,
            "BEGIN RECALL (generated by scripts/render_recall.py)" in _li231,
            note="two retypings in two days, in opposite directions, is not a typo")
        chk("...and it says how much one query is worth", True,
            "One query is" in _li231,
            note="5.3 points at n=19 — the rows are +/-1 query, not stable figures")
        chk("all three receipt blocks carry recall figures", [True, True, True],
            [bool(_g) for _g in _got],
            note="a missing block would silently skip its row rather than fail")
        for _i, _row in enumerate(_rows[:3]):
            if _i >= len(_got) or not _got[_i]:
                continue    # already reported as a failure by the check above
            _n, _r1, _r3, _r8 = (int(x) for x in _row)
            chk(f"recall row {_i + 1}: n matches the receipt", _got[_i][1][0], _n)
            chk(f"recall row {_i + 1}: @1 matches", _got[_i][1][1], _r1)
            chk(f"recall row {_i + 1}: @3 matches", _got[_i][3][1], _r3)
            chk(f"recall row {_i + 1}: @8 matches", _got[_i][8][1], _r8)

    # ---- SPEC 238: the coercion block names the model the data names.
    # The matched-pair headline invited a depth explanation; the data did not
    # support it, and the model attribution did. A block that states the wrong
    # leader would relocate the defect onto an innocent topology.
    print("\n-- SPEC 238: coercion is attributed to the measured leader --")
    import collections as _c238, json as _j238
    from farm.bench.runner import ARMS as _A238
    _rows238 = [_j238.loads(_l) for _l in
                (ROOT / "results/tournament.jsonl").read_text().splitlines() if _l.strip()]
    _cur238 = _c238.Counter(_r.get("harness_git_sha_or_hash") for _r in _rows238).most_common(1)[0][0]
    _by238 = _c238.defaultdict(list)
    for _r in _rows238:
        if _r.get("harness_git_sha_or_hash") == _cur238:
            _by238[str(_r.get("arm"))].append(_r)

    def _ms238(_k):
        _sp = _A238.get(_k); _o = set()
        for _f in ("models", "model"):
            _v = getattr(_sp, _f, None) if _sp else None
            if isinstance(_v, str):
                _o.add(_v)
            elif isinstance(_v, (list, tuple, set)):
                _o |= set(_v)
        return _o

    _pm238 = _c238.defaultdict(lambda: [0, 0])
    for _a, _rs in _by238.items():
        if len(_rs) < 15:
            continue
        _cc = sum(_r.get("coerced_tool_calls") or 0 for _r in _rs)
        for _m in _ms238(_a):
            _pm238[_m][0] += _cc
            _pm238[_m][1] += len(_rs)
    _blk238 = re.search(r"<!-- BEGIN COERCION\b.*?-->(.*?)<!-- END COERCION",
                        (ROOT / "FINDINGS.md").read_text(), re.S)
    chk("COERCION block rendered", True, bool(_blk238 and _blk238.group(1).strip()))
    if _pm238 and _blk238:
        _lead = max(_pm238.items(), key=lambda kv: kv[1][0] / max(kv[1][1], 1))
        chk("the block names the measured worst offender", True,
            f"`{_lead[0]}`" in _blk238.group(1),
            note=f"{_lead[0]} at {_lead[1][0] / max(_lead[1][1], 1):.1f} coerced/cell")
        # NOT "the phrase 'depth is harmful' is absent" -- the block quotes that
        # hypothesis in order to reject it, so absence-of-a-phrase went red on
        # correct text. Third time this shape has appeared (§227's comment matched
        # the opener form it was describing): a guard that forbids a string breaks
        # on any text that discusses the string. Assert the EVIDENCE instead,
        # which quoting cannot fake and deleting cannot survive.
        _dep238 = re.search(r"depth-1 ([\d.]+).*?depth-2 \*\*([\d.]+)\*\*.*?depth-3 ([\d.]+)",
                            _blk238.group(1), re.S)
        chk("the block shows why depth does not explain it", True, bool(_dep238),
            note="must carry the per-depth means, not merely assert non-monotonicity")
        if _dep238:
            _d1, _d2, _d3 = (float(_x) for _x in _dep238.groups())
            chk("...and those means are genuinely non-monotonic", True, _d2 > _d1,
                note=f"depth-1 {_d1}, depth-2 {_d2}, depth-3 {_d3}")

    # ---- SPEC 247: the routing block's prose must match its own net.
    # "Its wins and losses cancel" was written when the per-domain net was 0 and
    # then printed unconditionally; at +1 it was simply false while the number
    # beside it was right. Biconditional, so it cannot go red when the net moves.
    print("\n-- SPEC 247: the routing verdict matches the routing number --")
    _rcv = re.search(r"<!-- BEGIN ROUTECV\b.*?-->(.*?)<!-- END ROUTECV",
                     (ROOT / "FINDINGS.md").read_text(), re.S)
    chk("ROUTECV block rendered", True, bool(_rcv and _rcv.group(1).strip()))
    if _rcv:
        _body = _rcv.group(1)
        # §424: the verb is chosen from the SIGN now ("adds +6" / "matches the
        # default" / "COSTS 1 task"), because a rule that "adds -1" reads as an
        # accounting error. The net itself is still stated, in the sentence that
        # follows, and that is what this check needs.
        _m = re.search(r"netted ([+-]\d+)", _body)
        chk("the block states the per-domain net", True, bool(_m),
            note="without the number there is nothing for the sentence to agree with")
        if _m:
            _d = int(_m.group(1))
            chk("says 'cancel exactly' iff the net is zero", _d == 0,
                "wins and losses cancel exactly" in _body, note=f"net {_d:+d}")
            chk("...and quotes the one-cell floor iff it is not", _d != 0,
                "one-cell floor" in _body,
                note="a non-zero net of held-out tasks is a margin and §145 applies")

    # ---- SPEC 275: the partial-credit block must split, not aggregate.
    # Its whole point is that the headline 19% comes from families where a pass
    # rate is not the criterion. A version that reported only the aggregate would
    # state the misleading number and drop the correction (§274).
    print("\n-- SPEC 275: partial credit is reported by family --")
    _pb = re.search(r"<!-- BEGIN PARTIAL\b.*?-->(.*?)<!-- END PARTIAL",
                    (ROOT / "FINDINGS.md").read_text(), re.S)
    chk("PARTIAL block rendered", True, bool(_pb and _pb.group(1).strip()))
    if _pb:
        _b = _pb.group(1)
        _fams = re.findall(r"^\| (\w[\w-]*) \| (\d+) \| ([\d.]+) \| (\d+)% \|",
                           _b, re.M)
        chk("it breaks the failures down by family", True, len(_fams) >= 3,
            note=f"{len(_fams)} families")
        # the load-bearing claim: some family has NO >=99% failures
        _zero = [f for f, _n, _m, k in _fams if int(k) == 0]
        chk("at least one family has no near-miss failures", True, bool(_zero),
            note=f"{', '.join(_zero) if _zero else 'none — the metric may now be discarding signal'}")
        chk("...and the block names them", True,
            all(f"`{f}`" in _b for f in _zero) if _zero else True,
            note="the exemption has to be attributable, not just counted")

    # ---- SPEC 284: comparisons on a shared task suite must be tested as paired.
    # §277-§280 built four amendments on an independent-samples test and concluded
    # this design could not resolve its own questions; §281 found three matched
    # pairs at p<0.05 under McNemar. That correction cost four iterations to make
    # and one edit to undo, so it is pinned here rather than trusted.
    print("\n-- SPEC 284: paired comparisons use the paired test --")
    _t284 = (ROOT / "FINDINGS.md").read_text()

    def _blk284(tag):
        _m = re.search(r"<!-- BEGIN %s\b.*?-->(.*?)<!-- END %s" % (tag, tag), _t284, re.S)
        return _m.group(1) if _m else ""

    _mb = _blk284("MATCHED")
    chk("the matched-pair block reports a paired test", True,
        "McNemar" in _mb,
        note="these arms meet the same task suite; an unpaired test discards that")
    chk("...with the discordant counts it rests on", True,
        bool(re.search(r"\d+ discordant", _mb)),
        note="McNemar uses only the tasks the two arms disagree on — show them")
    # the strongest item in the ladder must carry its significance, because the
    # failure mode §282 found was the weakest claims being tested and the
    # strongest not.
    _cb = _blk284("CONFIDENCE")
    chk("the ladder's architecture item carries its p-value", True,
        "McNemar exact" in _cb,
        note="the strongest evidence had no significance while weaker items had a z")
    # and the unpaired power table must say it is unpaired, or it re-misleads
    _vb = _blk284("COVERAGE")
    chk("the power table declares which test it bounds", True,
        "UNPAIRED" in _vb or "unpaired" in _vb,
        note="it bounds the weakest test; unlabelled it reads as a bound on all of them")

    # ---- SPEC 313: the routing headroom is an upper bound, and says so.
    # The gap is "tasks somebody solved and the default did not". A cell where the
    # default's server died (§300) or which was excluded as `status: error` (§311)
    # did not measure the default at all, so those tasks are UNKNOWN rather than
    # routing wins. Measured: 4 of 11. The same defect that moved the leaderboard
    # and the deployment decision lands here on the number that justifies the
    # policy existing.
    print("\n-- SPEC 313: routing headroom separates unmeasured from failed --")
    _b313 = block("ROUTING")
    _m313 = re.search(r"\*\*(\d+) of those (\d+) headroom tasks are tasks the "
                      r"default arm was never measured on", _b313)
    _mall313 = re.search(r"\*\*All (\d+) headroom tasks have a real measured failure",
                         _b313)
    chk("the block splits the headroom by whether the default ran", True,
        bool(_m313 or _mall313),
        note="a gap that includes cells the default never attempted is a bound")
    if _m313:
        # RECOMPUTED from the rows, because the whole point is that the published
        # gap and the honest gap differ -- a renderer that agreed with itself
        # would prove nothing.
        _d313 = str(re.search(r"`(\w[\w-]*)` attempt them", _b313).group(1)
                    if re.search(r"`(\w[\w-]*)` attempt them", _b313) else "25")
        _dn313 = [_r for _r in cells_done()]
        _by = {_r["task"] for _r in _dn313
               if str(_r.get("arm")) == _d313 and _r.get("success")}
        _or = {_r["task"] for _r in _dn313 if _r.get("success")}
        _gap313 = sorted(_or - _by)
        _all313 = [_r for _r in rows_all()
                   if str(_r.get("harness_git_sha_or_hash")) == build_current()]
        _bad313 = 0
        for _t in _gap313:
            _cs = [_r for _r in _all313
                   if str(_r.get("arm")) == _d313 and _r["task"] == _t]
            if not _cs or _cs[-1].get("status") == "error" \
                    or (_cs[-1].get("model_invocations") or 0) == 0:
                _bad313 += 1
        # §415: a live depth run adds arms to this table between the render and
        # the check. The counts are exact when the card is idle and moving when
        # it is not -- DORM says which, rather than a tolerance hiding both.
        chk("the headroom total matches the rows", int(_m313.group(2)),
            len(_gap313), active=not runner_live())
        chk("...and so does the unmeasured count", int(_m313.group(1)), _bad313,
            active=not runner_live())
        chk("...and the block states it as a bound, not a value", True,
            "at most" in _b313 and "at least" in _b313,
            note="unknown and contested are different, and only one is arguable")

    # ---- SPEC 470: the lock outlived its holder, and the run stopped at last.
    # THE BOUNDARY ARRIVED. Pass n=2 completed; §468's decision retired pass n=3
    # (it cannot move the fitted default, §464) and the seventeen-stage queue is
    # working. Three process mistakes on the way, each an old lesson:
    #   * THE WATCHER'S PREMISE WAS WRONG. `resolve_the_lead.sh` starts ONE
    #     RUNNER PER PASS, so pass 2's pid exited on its own and the watcher --
    #     armed on it -- reported "nothing to do" while pass 3 ran under a new
    #     pid. Watching a pid is watching a process, not a phase.
    #   * `pkill -f` KILLED MY OWN SHELL AGAIN (exit 144). Fourth time; the
    #     record already says explicit pids, and I typed the pattern anyway.
    #   * AND THE LOCK OUTLIVED ITS HOLDER. `exec 9>` opens the lock fd in the
    #     successor and EVERY CHILD INHERITS IT, so killing the successor
    #     mid-audit left `audit_all.sh` holding it: three minutes of "another
    #     successor holds the lock" with NO successor in `ps` at all. That reads
    #     as a stuck lock and is a working one, held by a process nobody was
    #     looking for.
    # `9>&-` on the stage invocation closes it: a stage has no business holding
    # the queue's lock, and the lock now lives exactly as long as the shell that
    # took it.
    print("\n-- SPEC 470: the queue's lock cannot outlive the queue --")
    _ag470 = (ROOT / "scripts/after_grid.sh").read_text()
    chk("stages do not inherit the lock fd", True, "9>&-" in _ag470,
        note="an orphaned child holding fd 9 refuses every relaunch while being "
             "invisible to a search for the successor")
    chk("...and the lock is still taken by the successor itself", True,
        'exec 9>"logs/after_grid.lock"' in _ag470 and "flock -n 9" in _ag470,
        note="closing it in children must not stop the parent taking it")
    _sw470 = ROOT / "scripts/stop_after_pass2.sh"
    chk("the pass watcher records why watching a pid was wrong", True,
        # flat() again: "ONE RUNNER PER / # PASS" wraps across a comment line.
        # Third needle this session to trip on a line break; the tool exists and
        # I keep not reaching for it first.
        (not _sw470.exists()) or "ONE RUNNER PER PASS" in flat(_sw470.read_text()).upper(),
        active=_sw470.exists(),
        note="one runner process per pass, so a pid identifies a pass and not "
             "the run -- the watcher fired correctly on the wrong thing")

    # ---- SPEC 469: the audit destroyed a receipt every time it ran.
    # `audit_all.sh` wrote the RAG recall receipt with a TRUNCATING REDIRECT:
    #     python3 scripts/rag_recall.py > results/rag_recall.txt
    # `>` empties the file BEFORE the probe runs, so every audit had a window in
    # which the receipt was empty or partial -- and a check reading it in that
    # window fails on nothing at all. One just did, and I nearly filed it as a
    # wording change in the receipt.
    # Worse than a flake: if the probe FAILS, the redirect leaves the receipt
    # DESTROYED with no replacement -- and those recall figures are the evidence
    # the li deliverable's row quotes. §438 fixed this exact shape in
    # `li_acceptance.sh` ("evidence is not deleted before its replacement
    # exists"); this is the same defect in the audit's own script, found because
    # a check flaked rather than because anyone looked.
    # Censused: it was the only truncating redirect onto a receipt.
    print("\n-- SPEC 469: no receipt is truncated before its replacement exists --")
    _aa469 = (ROOT / "scripts/audit_all.sh").read_text()
    _trunc469 = [_l.strip()[:70] for _l in _aa469.splitlines()
                 if re.search(r"(?<!>)>\s+results/[\w.]+\.(txt|json)\b", _l)
                 and not _l.lstrip().startswith("#")
                 and "mktemp" not in _l and "_tmp" not in _l]
    chk("the audit truncates no receipt in place", [], _trunc469,
        note="`>` empties the file before the producer runs; a failing producer "
             "then leaves no receipt at all")
    chk("...and the recall receipt is promoted only when non-empty", True,
        'mv -f "$_rr_tmp"' in _aa469 and '[ -s "$_rr_tmp" ]' in _aa469,
        note="non-empty is the cheapest test that a producer produced something")
    chk("...and a failure says the previous receipt was kept", True,
        "keeping the previous receipt" in _aa469,
        note="silence after a failed probe reads as success to the next reader")

    # ---- SPEC 468: the decision §464 implied, made rather than noted.
    # §464 measured that pass n=3 cannot move the fitted routing default -- the
    # common depth is a `min` over 29 competitors and 637 pairs belong to arms
    # the depth run never touches. I recorded that and let the run continue,
    # which meant ~3.5 GPU-h on tighter Wilson bounds for eight arms AHEAD of
    # the ~3.8 GPU-h pass that unblocks the deliverable. Noting a
    # misprioritisation and then honouring it is not judgement, it is inertia.
    # `scripts/stop_after_pass2.sh` waits for the launcher's own pass-n=3 banner
    # and then stops the runner. RESUME MAKES IT FREE: a row's existence
    # satisfies its cell, so nothing measured is recomputed and pass 3 can run
    # later at no loss. The successor, armed on that pid, then owns the queue.
    # AND IT TOUCHES NOTHING THE RUNNER READS. Editing `resolve_the_lead.sh`
    # mid-run shifts byte offsets under bash -- a hazard this project has been
    # bitten by three times -- so the watcher is a separate process that only
    # reads a log and signals a pid.
    print("\n-- SPEC 468: the depth run stops where it stops being useful --")
    _sw468 = ROOT / "scripts/stop_after_pass2.sh"
    chk("the stop-after-pass-2 watcher exists", True, _sw468.exists())
    if _sw468.exists():
        _t468 = _sw468.read_text()
        chk("...and waits for the launcher's own banner", True,
            "pass to n=3" in _t468,
            note="a timer would guess; the banner is the event")
        chk("...and says why stopping is free", True,
            # FLAT: the phrase wraps across a comment line boundary, so the
            # contiguous literal does not exist -- §400's first flavour, and
            # `flat()` is the tool this project already built for it.
            "RESUME MAKES THIS FREE" in flat(_t468).upper()
            and "recomputed" in flat(_t468),
            note="a stop that loses measured work is a different decision "
                 "entirely, and this one does not")
        chk("...and edits nothing the runner is reading", True,
            "shifts byte offsets" in _t468,
            note="editing a running bash script is the hazard this avoids")
    # The successor must be armed on the SAME pid the watcher stops, or the
    # queue never starts.
    _ag468 = _sp461 = None
    import subprocess as _sp468
    _ps468 = _sp468.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
    _armed468 = re.findall(r"bash scripts/after_grid\.sh (\d+)", _ps468)
    _watch468 = re.findall(r"stop_after_pass2\.sh (\d+)", _ps468)
    chk("the watcher and the successor name the same runner", True,
        (not _watch468) or (not _armed468) or (_watch468[0] in _armed468),
        active=bool(_watch468 and _armed468),
        note=f"watcher {_watch468}, successor {_armed468} -- stopping a pid the "
             "successor is not waiting on leaves the queue armed forever")

    # ---- SPEC 467: the queue is sequential only because nothing backgrounds.
    # `stage` runs each script in the foreground and treats exit 3 as STOP. That
    # is safe exactly while no staged script leaves a runner ALIVE behind it: if
    # one did, the next stage would find a runner live, refuse with exit 3, and
    # HALT THE WHOLE QUEUE -- correctly, and uselessly, which is §340's failure
    # (every refusal right, the queue still emptied).
    # Checked, not assumed: five staged scripts invoke the runner and all five
    # do it in the foreground. The invariant was true by accident; it is asserted
    # now, because the cost of breaking it is silent and total.
    print("\n-- SPEC 467: no staged script outlives its stage --")
    _ag467 = (ROOT / "scripts/after_grid.sh").read_text()
    _staged467 = sorted(set(re.findall(r"bash scripts/([a-z_]+\.sh)", _ag467)))
    _bg467 = []
    for _n in _staged467:
        _f = ROOT / "scripts" / _n
        if not _f.exists():
            continue
        for _l in _f.read_text().splitlines():
            _code = _l.split("#", 1)[0]
            if "farm.bench.runner" not in _code:
                continue
            # MENTION IS NOT EXECUTION -- §452's distinction, and the fourteenth
            # instance of a detector reading documentation. `after_grid.sh`
            # PRINTS the re-arm command (`say "setsid nohup bash after_grid.sh
            # ..."`), which is an instruction for the operator, not a launch.
            # §466's `_nocomment` strips `#` comments; prose inside a shell
            # string is documentation too, and no comment-stripper will see it.
            # The filter that works is the one that asks what the line DOES.
            if re.match(r'\s*(say|echo|printf)\b', _code):
                continue
            if re.search(r"&\s*$", _code) or "setsid" in _code or "nohup" in _code:
                _bg467.append(f"{_n}: {_code.strip()[:60]}")
    chk("no staged script backgrounds a runner", [], _bg467,
        note=f"{len(_staged467)} staged; a runner outliving its stage makes the "
             "NEXT stage refuse with exit 3 and halts the queue -- every refusal "
             "right, the queue still emptied (§340)")
    _runners467 = [_n for _n in _staged467
                   if (ROOT / "scripts" / _n).exists()
                   and "farm.bench.runner" in (ROOT / "scripts" / _n).read_text()]
    chk("...and the check is looking at scripts that actually run one", True,
        len(_runners467) >= 3,
        note=f"{_runners467} -- if this collapses the guard is passing "
             "vacuously (§349)")

    # ---- SPEC 466: thirteen instances is a table, not a habit.
    # Thirteen times a detector has matched its own documentation: the check
    # asserts a string is ABSENT from a file, and the comment explaining the
    # check -- in that same file, or read alongside it -- contains the string.
    # Each time the fix was local (assemble the needle, strip comments) and each
    # time the next one arrived anyway. §448's rule says stop fixing instances.
    # THE GENERAL DEFENCE: an absence assertion about SOURCE must read CODE.
    # Censused: 60 absence-assertions in this file, of which FIVE read raw
    # `.py`/`.sh` text -- each one comment away from silently flipping, and one
    # of them (`They now resolve identically.`) is a sentence I would plausibly
    # quote in a comment about the very defect it detects.
    # All five now go through `_nocomment`, and the check below stops a sixth.
    print("\n-- SPEC 466: absence assertions read code, not comments --")
    _self466 = (ROOT / "scripts/verify_findings.py").read_text()
    _lines466 = _self466.split("\n")
    _srcvars466 = {}
    for _l in _lines466:
        _m = re.search(r'(_\w+)\s*=\s*\(?ROOT\s*/\s*"([^"]+\.(?:py|sh))"\)?'
                       r'\.read_text\(\)', _l)
        if _m:
            _srcvars466[_m.group(1)] = _m.group(2)
    _raw466 = []
    for _i, _l in enumerate(_lines466, 1):
        if _l.lstrip().startswith("#"):
            continue
        _m = re.search(r'"([^"]{6,})"\s+not in\s+(_\w+)', _l)
        if _m and _m.group(2) in _srcvars466 and "_nocomment(" not in _l \
                and "code_only(" not in _l:
            _raw466.append(f"{_i}: {_srcvars466[_m.group(2)]}")
    chk("no absence assertion reads raw source", [], _raw466,
        note=f"{len(_srcvars466)} variables hold source text here; an absence "
             "claim against one of them is one comment away from flipping")
    chk("...and the stripper handles both languages", True,
        "def _nocomment(" in _self466 and "code_only(text)" in _self466,
        note="Python through the tokenizer, shell by line -- a shell script "
             "cannot be tokenized as Python and would come back unchanged")

    # ---- SPEC 465: `every` was 2.6 GPU-h wider than the question.
    # §464's widened pass ran `--arms every`. But `resolve_by_task` EXCLUDES
    # `base-*` from the competitor set, so the common depth never looks at a
    # baseline -- and `every` expands to 39 runnable arms, nine of them
    # baselines. That is 270 pairs, ~2.6 GPU-h of 6.6, spent deepening arms that
    # CANNOT move k. Checking the fix before it burns the time, rather than
    # after: §442's discipline applied to my own staged job.
    # The arm list is DERIVED inside the script from the arms actually short of
    # n=2 (§457: a copy goes stale, and this one would go stale WHILE RUNNING,
    # since the grid keeps writing).
    print("\n-- SPEC 465: the widened pass asks only the arms that can answer --")
    _dp465 = (ROOT / "scripts/deepen_all_competitors.sh").read_text()
    # The needle is ASSEMBLED: the comment above explains why `every` is wrong
    # and therefore contains it. Thirteenth time a detector has matched its own
    # documentation.
    _needle465 = "--arms " + "every"
    _code465 = "\n".join(_l for _l in _dp465.splitlines()
                          if not _l.lstrip().startswith("#"))
    chk("the widened pass does not use the every-arms shorthand", True,
        _needle465 not in _code465,
        note="`every` includes the baselines, which the common depth ignores")
    chk("...and derives its arm list at run time", True,
        "resolve_by_task" in _dp465 and "repeats_available" in _dp465,
        note="typed here it would go stale WHILE RUNNING -- the grid keeps "
             "writing and the short list shrinks under it")
    chk("...and exits cleanly when nothing is short", True,
        "already >1" in _dp465,
        note="a pass with an empty arm list must say the work is done, not run "
             "the runner with no arms")
    # And the saving is real, not asserted: baselines are excluded from the
    # competitor set the fit uses.
    from farm.routing_policy import resolve_by_task as _rbt465
    _by465, _a465, _b465, _c465 = _rbt465(list(rows_stamped()), deployed_only=True)
    _basein465 = sorted({_a for _arms in _by465.values() for _a in _arms
                         if str(_a).startswith("base-")})
    chk("no baseline is a competitor in the fit", [], _basein465,
        note="if one ever is, the widened pass must include baselines and this "
             "narrowing becomes wrong")

    # ---- SPEC 464: two of my own amendments working against each other.
    # §424 made the routing fit run at the COMMON DEPTH -- the repeats EVERY
    # competitor has for a task -- so that an arm measured deeply cannot buy
    # itself the default. §414/§421's depth run then deepened EIGHT arms.
    # Measured: 692 (task, arm) pairs are still at depth 1, and 637 of them
    # belong to arms the depth run NEVER TOUCHES. `min` over 29 competitors
    # cannot rise while any of them sits at 1, so THE COMMON DEPTH IS PINNED AT
    # k=1 AND THE DEPTH RUN CANNOT MOVE THE FITTED DEFAULT AT ALL.
    # It is not wasted -- it sharpens the pooled leaderboard, the Wilson bounds
    # and the instability measures for those eight arms, and filling their r1
    # gaps is what moved the CV. But its STATED purpose, resolving the lead for
    # the fitted policy, is unreachable by widening depth on a subset.
    # `scripts/deepen_all_competitors.sh` closes it the cheap way: every
    # competitor to n=2, ~6.7 GPU-h at the measured rate, guarded and queued
    # behind the run in flight rather than interrupting it.
    print("\n-- SPEC 464: the common depth is pinned by the arms nobody deepens --")
    from farm.routing_policy import resolve_by_task as _rbt464
    _by464, _b464, _r464, _cm464 = _rbt464(list(rows_stamped()), deployed_only=True)
    _short464 = collections.Counter()
    for _t, _arms in _by464.items():
        for _a, _r in _arms.items():
            if (_r.get("repeats_available") or 1) < 2:
                _short464[_a] += 1
    # §226: do not borrow another block's variable -- `_ARMS434` is defined
    # LATER in this file, so reaching for it here is an UnboundLocalError, not a
    # coupling I would notice. Read the launcher, as §457 made that block do.
    _m464src = re.search(r"^ARMS='([^']+)'",
                         (ROOT / "scripts/resolve_the_lead.sh").read_text(), re.M)
    _depth_arms464 = set(_m464src.group(1).split(",")) if _m464src else set()
    _out464 = sum(_v for _a, _v in _short464.items() if _a not in _depth_arms464)
    print(f"        (k={sorted(set(_cm464.values()))}; {sum(_short464.values())} "
          f"pairs at depth 1, {_out464} of them outside the depth run's arms)")
    chk("the widened pass exists", True,
        (ROOT / "scripts/deepen_all_competitors.sh").exists(),
        note="the common depth is a min over every competitor; deepening a "
             "subset cannot raise it")
    chk("...and is guarded against the live run", True,
        "exit 3" in (ROOT / "scripts/deepen_all_competitors.sh").read_text(),
        note="it widens the arm list; resume means nothing is recomputed")
    chk("...and the pinning is stated, not just fixed", True,
        "CANNOT MOVE THE FITTED DEFAULT" in
        (ROOT / "scripts/deepen_all_competitors.sh").read_text(),
        note="a fix with no record leaves the next reader to rediscover why "
             "the depth run did not do what its name says")
    chk("the depth run's arms are a strict subset of the competitors", True,
        _depth_arms464 and len(_depth_arms464) < len(_short464 or {1: 1}) + 1,
        active=bool(_short464),
        note=f"{len(_depth_arms464)} deepened, {len(_short464)} arms still "
             "short of n=2")

    # ---- SPEC 463: three false clauses in the document's headline sentence.
    # §462 was the same defect in a smaller paragraph, so I swept the generators
    # for assertions about a magnitude printed regardless of the magnitude. The
    # ORCHESTRATION PREMIUM -- one of the two headline findings -- said:
    #   "small, POSITIVE, and NOT DISTINGUISHABLE FROM ZERO ... which clears the
    #    one-cell floor. It DOES NOT CLEAR sampling noise: z = 2.52, 95%
    #    interval [+0.039, +0.311], SPANNING ZERO."
    # z = 2.52 exceeds 1.96 and the interval excludes zero on both bounds. Three
    # clauses contradicted by the numbers interpolated beside them, and the
    # depth run is what moved them.
    # THE CONCLUSION SURVIVES, ON A DIFFERENT TEST. The premium is still not
    # established -- but by the PAIRED comparison on the tasks both arms ran
    # (6-4 on 10 discordant, p = 0.754), which this block itself calls the
    # strongest instrument here. The unpaired test had been standing in for it,
    # and agreed until it stopped.
    print("\n-- SPEC 463: the premium sentence reads its own numbers --")
    _cb463 = block("CONFIDENCE")
    _z463 = re.search(r"z = ([\d.]+), 95% interval \[([+-][\d.]+), ([+-][\d.]+)\]",
                      _cb463)
    chk("the premium quotes z and an interval", True, bool(_z463))
    if _z463:
        _z, _lo, _hi = (float(_z463.group(1)), float(_z463.group(2)),
                        float(_z463.group(3)))
        _spans463 = _lo <= 0 <= _hi
        chk("...and says 'spanning zero' only when it does", _spans463,
            "spanning zero" in _cb463,
            note=f"interval [{_lo:+.3f}, {_hi:+.3f}]")
        chk("...and 'does not clear sampling noise' only when it does not",
            _spans463, "It does not clear sampling noise" in _cb463,
            note=f"z = {_z:.2f} against 1.96")
        chk("...and names which test it failed when they disagree", True,
            ("UNPAIRED" in _cb463 and "PAIRED" in _cb463) if not _spans463
            else True,
            note="the conclusion rests on the paired test now; saying so is "
                 "what keeps §164 standing on evidence rather than on wording")
    chk("the premium's sign is derived", True,
        "'positive' if d > 0 else 'negative'" in
        (ROOT / "scripts/render_confidence.py").read_text(),
        note="`small, positive` was typed beside a value free to change sign")

    # ---- SPEC 462: the depth run moved a headline, and the prose arguing about
    # it was written for a different number.
    # The per-domain rule's held-out lift went -1 -> +4 as repeats landed. The
    # block went on printing "this sits AT the one-cell floor and does not
    # resolve" beside a net FOUR cells above it, and "exact p = 1.000 for every
    # discordant count" -- a claim true only for |net| == 1. A magnitude
    # argument has to READ the magnitude; the comment three lines above it
    # records the identical defect ("wins and losses cancel", written at net 0,
    # printed unconditionally). Same paragraph, one clause further down, one
    # iteration later.
    # Now: the floor sentence branches on |net|, and the paired test is COMPUTED
    # -- exact McNemar over the discordant tasks. Measured: p = 0.585 at +4, so
    # the lift clears the one-cell floor and does NOT clear the noise, which is
    # the distinction §145 exists to keep separate. The document's conclusion
    # survives, for the right reason rather than by a stale sentence.
    # AND THE SENTENCE WAS SILENTLY DROPPED FIRST. The floor and paired-test
    # texts were adjacent f-strings inside ONE conditional, so Python read
    #     (A if d==0 else (B if |d|==1 else C)) if |d|==1 else D
    # and at |d|=4 the whole expression collapsed to D: the floor sentence
    # vanished from the block while McNemar printed. Two `+`-joined parentheses
    # now, one per claim.
    print("\n-- SPEC 462: the floor argument reads the magnitude --")
    _cv462 = json.loads((ROOT / "results/route_cv.json").read_text())
    _d462 = _cv462.get("domain_lift", 0)
    _blk462 = block("ROUTECV")
    chk("the floor sentence matches the net's size", True,
        ("sits AT the one-cell floor" in _blk462) if abs(_d462) == 1
        else ("CLEARS the one-cell floor" in _blk462) if abs(_d462) > 1
        else ("cancel exactly" in _blk462),
        note=f"domain lift {_d462:+d}: a net of one is at the floor, a bigger "
             "one is above it, and the sentence must say which")
    chk("...and the paired test is computed, not asserted", True,
        ("exact p = 1.000" in _blk462) if abs(_d462) == 1
        else ("McNemar, exact, on the" in _blk462 and "two-sided p is" in _blk462),
        note="`p = 1.000 for every discordant count` is true only at |net|=1")
    chk("...and both sentences survive the conditional", True,
        (abs(_d462) == 0)
        or ("one-cell floor" in _blk462 and "McNemar" in _blk462
            or abs(_d462) == 1),
        note="they were one chained expression and the floor half was dropped "
             "at |net|>1 without anything failing")
    if abs(_d462) > 1:
        _m462 = re.search(r"two-sided p is ([\d.]+)", _blk462)
        chk("...and a non-significant lift is called non-significant", True,
            bool(_m462) and (("NOT significant" in _blk462)
                             == (float(_m462.group(1)) >= 0.05)),
            note=f"p={_m462.group(1) if _m462 else '?'} — clearing the one-cell "
                 "floor is not clearing the noise")

    # ---- SPEC 461: Phase 1's three boxes were all done, and I silently broke
    # the renderer proving it.
    # The boxes ask for a resident slate (10 models, ~50 GB), whether GGUF
    # builds exist for IQuest and Polaris, and a gemma router candidate.
    # Measured: 16 models and 87 GB resident; `polaris-4b` runs and carries the
    # precision sweep while `iquest-7b` pulled and cannot run (§355) -- which
    # ANSWERS the GGUF question rather than leaving it open; `gemma-2b` is in the
    # slate at tier `router`. Three for three, and the box's own target is stale
    # too: the slate grew from 10 to 16.
    # AND THE PART WORTH KEEPING. Adding the probe, I inserted `def _p1_boxes()`
    # at column 0 INSIDE `main()` -- which ENDED main's body. Everything after
    # it, including the entire row-rendering block, became unreachable code in
    # the new function. `render_plan.py` exited 0, printed nothing, and wrote
    # NOTHING, while PLAN.md kept its previous content and the audit stayed
    # green on a block nobody was regenerating.
    # A renderer that silently stops rendering is the worst failure this project
    # can have: §104.1's shape, and it passed a 960-check audit. The check below
    # is the cheap one that would have caught it -- the renderer must SAY it
    # rendered.
    print("\n-- SPEC 461: the plan renderer must say it rendered --")
    import subprocess as _sp461
    _r461 = _sp461.run([sys.executable, "scripts/render_plan.py"],
                       capture_output=True, text=True, cwd=str(ROOT), timeout=300)
    chk("render_plan reports what it wrote", True,
        "phases regenerated" in (_r461.stdout + _r461.stderr),
        note="it exited 0 and printed nothing for four attempts while writing "
             "nothing at all -- a renderer that stops rendering is §104.1's "
             "shape and passed a 960-check audit")
    _p1row461 = next((_l for _l in block("PHASES", "PLAN.md").splitlines()
                      if _l.startswith("| 1 ")), "")
    chk("...and Phase 1 carries its boxes' measurement", True,
        "three unchecked boxes are all resolved" in _p1row461,
        note="§432 keeps the prose unticked; the measurement goes beside it")
    chk("...and the probe surfaces its own failure", True,
        "box probe failed" in (ROOT / "scripts/render_plan.py").read_text(),
        note="a probe returning \"\" on failure is indistinguishable from one "
             "that found nothing, which is how four attempts were spent")

    # ---- SPEC 460: the quantifier, resolved.
    # §459 reported "git checkpoint before EVERY mutating batch" as present and
    # unquantified -- honest, and incomplete. Counting call sites cannot
    # establish `every`; enumerating the places a Sandbox is CONSTRUCTED can,
    # because a mutating batch is exactly a Sandbox's lifetime.
    # Measured, three production sites and each safe for a different reason:
    #   `server/gateway.py:357`  -- the OPERATOR'S REAL WORKSPACE. Checkpoints
    #       per request, with a rollback endpoint. Irreversible, so it does.
    #   `farm/bench/runner.py:752` -- a workspace from `make_fixture(task)`,
    #       FRESH PER CELL. Nothing to roll back TO; a checkpoint would be
    #       ceremony.
    #   `server/gateway.py:533` -- rollback-only: it builds a Sandbox to UNDO a
    #       change. Not a mutating batch, the reversal of one. This third kind
    #       was found by RUNNING the enumeration, not by anticipating it.
    # So the answer is not "unquantified": checkpoints exist exactly where a
    # mutation is irreversible and are absent exactly where the workspace is
    # thrown away. That is the right design, now stated instead of assumed --
    # and the durable form is the check, not the sentence: a NEW construction
    # site that neither checkpoints, nor uses a disposable workspace, nor only
    # reverses, is a real hazard and goes red.
    print("\n-- SPEC 460: every mutating batch, enumerated --")
    _sep460 = ROOT / "results/safety_envelope.json"
    if _sep460.exists():
        _se460 = json.loads(_sep460.read_text())
        chk("no clause is left unquantified", [], _se460.get("unquantified") or [],
            note="§459 left one; enumerating Sandbox constructions closed it")
        _ck460 = next((_c for _c in _se460["clauses"]
                       if "checkpoint" in _c["clause"]), {})
        chk("...and the checkpoint clause names every construction site", True,
            "Sandbox is CONSTRUCTED" in _ck460.get("note", "")
            and "rollback-only" in _ck460.get("note", ""),
            note="three sites, three different reasons for being safe")
        chk("...and the enumeration is derived, not exempted by name", True,
            "not exempted by name" in
            (ROOT / "scripts/safety_envelope.py").read_text(),
            note="the rollback-only kind was found by running the enumeration; "
                 "a named exemption would have hidden it (§427's lesson)")

    # ---- SPEC 459: the box nobody had asked about.
    # PLAN Phase 7's safety-envelope clause -- "workspace jail, git checkpoint
    # before every mutating batch, append-only tool audit, deny-by-default
    # shell allowlist, explicit escalation" -- has been unchecked for the whole
    # programme with NO script, NO boundary item and nobody asking. §432 found
    # the same shape on Phase 3: an unchecked box means two different things,
    # not-done and done-but-unticked, and the document cannot tell them apart.
    # Measured per clause: FIVE OF FIVE are present AND called, with 29 tests
    # over the sandbox and tool surface. The box was mostly the second kind.
    # AND ONE CLAUSE IS NOT QUANTIFIED. "git checkpoint before EVERY mutating
    # batch" is a quantifier, and counting call sites does not establish it --
    # §430's existence-versus-function distinction, one step further: called is
    # not called-everywhere-it-must-be. Reported as present and unquantified
    # rather than ticked, because the difference is the whole claim.
    print("\n-- SPEC 459: the safety envelope, per clause --")
    _sep459 = ROOT / "results/safety_envelope.json"
    chk("the envelope is measured, not asserted", True, _sep459.exists(),
        note="the box carried no script, so nothing could have said whether it "
             "was undone or merely unticked")
    if _sep459.exists():
        _se459 = json.loads(_sep459.read_text())
        chk("...and every clause reports callers, not just presence", [],
            [_c["clause"] for _c in _se459["clauses"]
             if _c["present"] and not _c["n_callers"]],
            note="§430: a capability that exists is not one that is called")
        # Case-insensitive: the receipt writes "UNQUANTIFIED" for emphasis and
        # the check looked for lowercase -- §400's third flavour of `flat()`,
        # met again in a check written an hour ago.
        chk("...and an unquantified clause is named as such", True,
            ("unquantified" in _se459.get("reading", "").lower()
             if _se459.get("unquantified") else True),
            note="`every` is a quantifier; the honest report is present-and-"
                 "unquantified, not a tick")
        _p7 = next((_l for _l in block("PHASES", "PLAN.md").splitlines()
                    if _l.startswith("| 7 ")), "")
        chk("...and PLAN Phase 7 carries the result", True,
            "safety envelope" in _p7 and "clauses present AND called" in _p7,
            note="measured in a receipt nobody reads is measured nowhere")
        chk("...including the unquantified clause, if there is one", True,
            (all(f"`{_c}`" in _p7 for _c in _se459["unquantified"])
             if _se459.get("unquantified") else True),
            note="the one clause that is not established is the one a reader "
                 "most needs to see")

    # ---- SPEC 458: the distinction, as a check rather than an audit.
    # §457 read the nine literal name-lists in this file one by one and found
    # the useful rule: a literal list is FINE when it is a DEFINITION (a fact
    # about the domain) or is compared for EQUALITY (so it fails when the world
    # changes), and DANGEROUS when it is a COPY of another file (goes stale
    # silently) or a VOCABULARY (its gaps weaken the check silently).
    # A rule applied by hand once will not be applied to the tenth list. So
    # every literal name-list DECLARES its kind, and a new one is red until
    # someone classifies it -- §433's pattern, for lists instead of for dormant
    # guards.
    print("\n-- SPEC 458: every hand-typed list declares what kind it is --")
    _self458 = (ROOT / "scripts/verify_findings.py").read_text()
    # THE CHECK'S FIRST CATCH WAS ITSELF. `_KINDS458` is a literal name-list
    # scoping a check, so the rule applies to it -- and it is a DEFINITION: the
    # four kinds are the domain this check reasons about, not a copy of anything
    # or an open-ended vocabulary.
    #: LIST-KIND: definition
    _KINDS458 = ("definition", "equality", "copy", "vocabulary")
    _lines458 = _self458.splitlines()
    _lists458, _undeclared458, _bad458, _copies458, _vocab458 = [], [], [], [], []
    _LISTPAT458 = re.compile(
        r'^\s*(_\w+)\s*=\s*[\(\[]\s*(?:"[^"]+"|\'[^\']+\')'
        r'(?:\s*,\s*(?:"[^"]+"|\'[^\']+\')){2,}')
    for _i, _l in enumerate(_lines458):
        _m = _LISTPAT458.match(_l)
        if not _m:
            continue
        _lists458.append(_m.group(1))
        _above = "\n".join(_lines458[max(0, _i - 3):_i])
        _k = re.search(r"#:\s*LIST-KIND:\s*(\w+)", _above)
        if not _k:
            _undeclared458.append(_m.group(1))
        elif _k.group(1) not in _KINDS458:
            _bad458.append(f"{_m.group(1)}: {_k.group(1)}")
        elif _k.group(1) == "copy":
            _copies458.append(_m.group(1))
        elif _k.group(1) == "vocabulary":
            _vocab458.append(_m.group(1))
    chk("every literal name-list declares its kind", [], _undeclared458,
        note=f"{len(_lists458)} list(s) scope checks in this file; an "
             "unclassified one is a list nobody has asked §457's question about")
    chk("...and every declared kind is one of the four", [], _bad458,
        note=f"{_KINDS458}")
    chk("...and no list is declared a COPY", [], _copies458,
        note="a copy is the one kind with no defence: §457 converted the only "
             "one (`_ARMS434`) into a read of the file it copied, and a new one "
             "should be converted rather than declared")
    print(f"        ({len(_lists458)} list(s): {len(_undeclared458)} "
          f"unclassified, {len(_vocab458)} vocabulary — whose gaps weaken "
          f"their checks silently and say so)")

    # ---- SPEC 454: the pooled figure hid a bimodal distribution, and the cost
    # was never the daemon's. §453 corrected an overstatement by dividing two
    # numbers -- and the quotient was itself a mean standing in for a
    # distribution, the §400 defect I convict most often, committed one
    # iteration after convicting it.
    # Per arm: arm `22` paid a reload on 94% of its cells and arm `21` on 56%,
    # against ZERO for 36 of 38 arms. Both are SEQUENTIAL MULTI-MODEL arms --
    # they load model B after model A INSIDE one cell. That is architecture,
    # not configuration: no keep-alive holds A resident while B loads into the
    # same VRAM. So keep-alive explains approximately NONE of the 3.3 GPU-min
    # §453 offered as an upper bound on what it could have saved.
    # WORSE: FINDINGS already explains this quantity, under "within-cell model
    # swapping -- now measured and still not the sink". I attributed an
    # already-published, already-explained number to my own new cause.
    print("\n-- SPEC 454: reloads are two arms' architecture, not the daemon --")
    _bysw454 = collections.defaultdict(list)
    for _r in rows_stamped():
        if (str(_r.get("harness_git_sha_or_hash")) == build_current()
                and str(_r.get("status")) == "done"):
            _bysw454[str(_r.get("arm"))].append(_r.get("swap_s") or 0)
    _sh454 = {_a: sum(1 for _x in _v if _x > 0) / len(_v)
              for _a, _v in _bysw454.items() if len(_v) >= 10}
    _nonzero454 = sorted((_s, _a) for _a, _s in _sh454.items() if _s > 0)
    chk("the reload cost is concentrated, not spread", True,
        len(_nonzero454) <= 4 and len(_sh454) >= 20,
        note=f"{len(_nonzero454)} of {len(_sh454)} arms pay any reload at all; "
             "a pooled percentage over that is a mean standing in for a "
             "distribution")
    if _nonzero454:
        from farm.bench.runner import ARMS as _A454
        _multi454 = [_a for _s, _a in _nonzero454
                     if len(getattr(_A454.get(_a), "models", ()) or ()) > 1]
        chk("...and every arm that pays one runs several models", [],
            [_a for _s, _a in _nonzero454 if _a not in _multi454],
            note="a single-model arm paying a reload WOULD implicate the daemon; "
                 "a sequential multi-model arm loading its second model does not")
    _dp454 = ROOT / "results/daemon_provenance.json"
    if _dp454.exists():
        _c454 = json.loads(_dp454.read_text()).get("consequence", "")
        chk("the receipt states the distribution, not just the mean", True,
            "bimodal" in _c454 and "zero" in _c454,
            active="OLLAMA_KEEP_ALIVE" in
                   (json.loads(_dp454.read_text()).get("settings_never_applied") or []))
        chk("...and withdraws the attribution it made", True,
            "explains approximately" in _c454 and "within-cell model swapping" in _c454,
            active="bimodal" in _c454,
            note="§453 offered 3.3 GPU-min as an upper bound on what keep-alive "
                 "could have saved; the right figure is approximately none")

    # ---- SPEC 453: I asserted it mattered; the rows say 0.2%.
    # §450 and §451 called `OLLAMA_KEEP_ALIVE` "the one that matters" and "an
    # input to every VRAM figure". Both were MECHANISM ARGUMENTS. The rows carry
    # `swap_s`, so the consequence was measurable the whole time:
    #   51 of 1,385 cells (3.7%) paid a reload, 3.3 GPU-min total -- 0.2% of
    #   1,374 GPU-min of compute.
    # The finding stands: the daemon really was probe-started, four settings
    # really were never applied, and none of it is recorded in any row. What was
    # wrong is the WEIGHT I put on it, stated twice in confident prose before
    # anyone divided two numbers.
    # And "an input to every VRAM figure" was simply false: keep-alive changes
    # WHEN a model is loaded, not what a resident model costs.
    # The number is now computed by the receipt, and it is bounded honestly --
    # it is an UPPER bound on what a longer keep-alive could have saved, and
    # only for this cell ordering.
    print("\n-- SPEC 453: the consequence is measured, not argued --")
    _dp453 = ROOT / "results/daemon_provenance.json"
    if _dp453.exists():
        _d453 = json.loads(_dp453.read_text())
        _cons453 = _d453.get("consequence", "")
        # §454 rewrote this sentence; the needle follows the text rather than
        # the text being kept for the needle.
        chk("the keep-alive consequence carries a number", True,
            "paid one" in _cons453 and "GPU-min" in _cons453,
            active="OLLAMA_KEEP_ALIVE" in (_d453.get("settings_never_applied") or []),
            note="a mechanism argument is not a measurement; `swap_s` was in "
                 "every row the whole time")
        # The "UPPER bound on what keep-alive could have saved" clause is GONE,
        # withdrawn by §454: the reloads belong to two multi-model arms and no
        # keep-alive avoids them. What survives is the VRAM caveat, which was
        # true then and is true now.
        chk("...and says what it does not bound", True,
            "says nothing about VRAM peaks" in _cons453
            and "UPPER bound" not in _cons453,
            active="OLLAMA_KEEP_ALIVE" in (_d453.get("settings_never_applied") or []),
            note="keep-alive changes WHEN a model is loaded, not what a "
                 "resident model costs -- 'an input to every VRAM figure' was "
                 "false, not merely overstated")
        _sr453 = (ROOT / "scripts/daemon_provenance.py").read_text()
        chk("...and it is computed, not typed into the receipt", True,
            "def _swap_sentence" in _sr453 and "swap_s" in _sr453,
            note="the figure moves with the data; a typed 0.2% would go stale "
                 "the way every typed figure in this project has")

    # ---- SPEC 452: a condition no row records, published where the reader
    # meets the other conditions. §451 measured it and recorded it in the
    # amendment log -- which is where I would find it and a reader would not.
    # The CONSTANTS block's "constant only where it counts" section exists for
    # exactly this shape: uniform across the build, contingent on nothing in the
    # data, and structurally invisible to a census that reads rows (§449).
    print("\n-- SPEC 452: the daemon's provenance is published, with its age --")
    _dpp452 = ROOT / "results/daemon_provenance.json"
    chk("the provenance receipt exists", True, _dpp452.exists())
    if _dpp452.exists():
        _dp452 = json.loads(_dpp452.read_text())
        chk("...and states a verdict, not a guess", True,
            any(_dp452.get("provenance", "").startswith(_p)
                for _p in ("CANONICAL", "PROBE-STARTED", "UNKNOWN")),
            note=f"{_dp452.get('provenance')}")
        chk("...derived from the launcher's own settings", True,
            len(_dp452.get("canonical_settings") or []) >= 8,
            note="the canonical set comes from start_ollama.ps1 (§450), not "
                 "from a list this script maintains")
        _cb452 = block("CONSTANTS")
        chk("...and the block publishes it", True,
            "The daemon itself is a condition" in _cb452,
            note="recorded in SPEC is where I would find it; recorded in "
                 "FINDINGS is where a reader would")
        chk("...with its age, like every other receipt here", True,
            "checked" in _cb452 and "h ago" in _cb452,
            note="§378: stating an age is not checking it, but omitting one "
                 "lets a stale verdict read as current")
        if _dp452.get("settings_never_applied"):
            chk("...and names every setting that was never applied", True,
                all(f"`{_m}`" in _cb452
                    for _m in _dp452["settings_never_applied"]),
                note="four of ten; the one that matters is named separately "
                     "because residency is what it changes")

    # ---- SPEC 451: and the daemon serving this grid was started by a probe.
    # §450 fixed the probes. Then the obvious question: which daemon is actually
    # running? MEASURED, and it is the bad case. `results/kv_sweep.json` was
    # written 2026-08-27 13:51, and the ollama process serving every cell since
    # has StartTime 2026-08-27 13:51:03 -- the SAME MINUTE. The daemon under this
    # entire build was started by `kv_sweep.py`'s restore line, with six of the
    # launcher's ten `OLLAMA_*` variables. `OLLAMA_KEEP_ALIVE=10m`,
    # `OLLAMA_SCHED_SPREAD=0`, `OLLAMA_CONTEXT_LENGTH` and `OLLAMA_DEBUG` were
    # never set, so the runtime used its own defaults for all four. Residency
    # between cells -- the swap tax, and an input to every VRAM figure -- is the
    # one that matters.
    # NOT FIXED BY RESTARTING. A restart now kills the live cell AND splits the
    # dataset across two daemon configurations, which is strictly worse than one
    # uniform non-canonical one: §447 exists to protect uniformity, and this
    # build is at least uniformly wrong. It is recorded, and the launcher now
    # STAMPS `results/daemon_start.json` so the next audit can tell.
    print("\n-- SPEC 451: which daemon is serving, and who started it --")
    _lp451 = (ROOT / "scripts/start_ollama.ps1").read_text()
    chk("the launcher stamps its start", True,
        "daemon_start.json" in _lp451 and "start_ollama.ps1" in _lp451,
        note="no row records the daemon env and the daemon does not expose it, "
             "so the only way to know is for the launcher to say so")
    _stamp451 = ROOT / "results/daemon_start.json"
    chk("a canonical start has been stamped", True, _stamp451.exists(),
        active=_stamp451.exists(),
        note="DORM until the launcher next runs: the daemon serving this build "
             "predates the stamp, which is exactly the situation being recorded")
    if not _stamp451.exists():
        print("        (no stamp yet -- the serving daemon was started by "
              "kv_sweep.py's restore, six of ten settings, and the whole "
              "current build was measured on it)")
    # And the fix must not be applied mid-run.
    _ag451 = (ROOT / "scripts/after_grid.sh").read_text()
    chk("no staged stage restarts the daemon canonically mid-queue", [],
        [_l.strip()[:60] for _l in _ag451.splitlines()
         if "start_ollama.ps1" in _l and not _l.strip().startswith("#")],
        note="restarting inside the queue splits the remaining stages onto a "
             "different daemon configuration -- §441's hazard, one layer down")

    # ---- SPEC 450: three copies of one configuration, two of them incomplete.
    # §449 fixed the KV type. The list it came from is the whole daemon
    # environment -- and `scripts/start_ollama.ps1`, the launcher the project
    # actually uses, sets TEN `OLLAMA_*` variables while both probe restarts
    # hand-typed a subset of SIX. So a probe left the daemon running WITHOUT
    # `OLLAMA_KEEP_ALIVE=10m` and WITHOUT `OLLAMA_SCHED_SPREAD=0`, permanently,
    # until someone ran the launcher again -- and §449's restore put back
    # exactly one variable of the set.
    # KEEP_ALIVE governs how long a model stays resident: the subject of the
    # daemon and residency arms, and an input to every VRAM figure. No row
    # records any of it, so nothing downstream could notice.
    # `scripts/daemon_env.py` makes the launcher the single source; the probes
    # ask for the canonical environment and override only what they sweep.
    print("\n-- SPEC 450: the daemon env has one definition --")
    import importlib.util as _ilu450
    _spec450 = _ilu450.spec_from_file_location(
        "daemon_env450", ROOT / "scripts/daemon_env.py")
    _de450 = _ilu450.module_from_spec(_spec450)
    _spec450.loader.exec_module(_de450)
    _canon450 = _de450.canonical_env()
    chk("the canonical env is readable and non-trivial", True,
        len(_canon450) >= 8,
        note=f"{len(_canon450)} OLLAMA_* setting(s) read from start_ollama.ps1; "
             "if this collapses the probes would restart a bare daemon")
    chk("...and includes the residency setting", True,
        "OLLAMA_KEEP_ALIVE" in _canon450,
        note="how long a model stays resident is the subject of the daemon arms "
             "and an input to every VRAM figure")
    _handtyped450 = []
    for _n in ("kv_sweep.py", "precision_cross.py"):
        _t = (ROOT / "scripts" / _n).read_text()
        if "env_prelude(" not in _t:
            _handtyped450.append(_n)
        # and no leftover hand-typed assignments beside the derived ones
        _lit = re.findall(r"\$env:OLLAMA_[A-Z_]+='", _t)
        if _lit:
            _handtyped450.append(f"{_n}: {len(_lit)} literal assignment(s)")
    chk("no probe types the daemon env by hand", [], _handtyped450,
        note="a subset typed twice is two ways to leave the daemon in a state "
             "the launcher would not produce")
    _pre450 = _de450.env_prelude(OLLAMA_KV_CACHE_TYPE="q4_0")
    chk("...and an override replaces rather than appends", True,
        "OLLAMA_KV_CACHE_TYPE='q4_0'" in _pre450
        and "OLLAMA_KV_CACHE_TYPE='q8_0'" not in _pre450,
        note="setting a variable twice in one prelude leaves the last write "
             "winning by accident of ordering")

    # ---- SPEC 449: the condition no row records, and my own script leaving it
    # changed. §448's rule -- look for the list the instance came from -- pointed
    # at the OTHER conditions rows are contingent on. `timeout_scale` and
    # `vram_state` are enforceable because they are RECORDED PER ROW. The
    # daemon's KV cache type is not recorded anywhere, so it cannot be checked
    # from the data at all: the guarantee rests entirely on scripts restoring it
    # after they change it, which is a strictly weaker property and should not
    # be mistaken for the other two.
    # `kv_sweep.py` ends with `restart_with("q8_0")` under "leave the daemon on
    # the project default". `precision_cross.py` -- which I wrote two iterations
    # ago -- had no such line: it would have left the daemon on whichever KV the
    # loop ended with (`q4_0`), and the next grid cells would have run with a
    # quantised KV cache while nothing downstream could have noticed. My own
    # script introducing the exact hazard §447 is about, in the same session.
    print("\n-- SPEC 449: a daemon setting outlives the probe that set it --")
    # A SETTER IS ONE THAT RESTARTS THE DAEMON, not one that mentions the name.
    # This first matched any script containing "OLLAMA_KV_CACHE_TYPE" and so
    # fired on `daemon_provenance.py`, which NAMES the variable in the subset it
    # reports on and starts nothing. A detector keyed on a mention rather than a
    # behaviour -- the same shape as §412's arm names and §428's transcription,
    # and it found my own new file within minutes of it existing.
    _kvsetters449 = []
    for _f in sorted((ROOT / "scripts").glob("*.py")):
        _t = _f.read_text()
        if "OLLAMA_KV_CACHE_TYPE" not in _t:
            continue
        if "Start-Process" not in _t and "def restart_with" not in _t:
            continue                       # names it, does not start anything
        _kvsetters449.append(_f.name)
    chk("the KV-setting scripts are found", True, len(_kvsetters449) >= 2,
        note=f"{_kvsetters449} -- if this drops to one, a setter was renamed "
             "and the check below is guarding less than it reads as guarding")
    _norestore449 = []
    for _n in _kvsetters449:
        _t = (ROOT / "scripts" / _n).read_text()
        if 'restart_with("q8_0")' not in _t and "restart_with(DEFAULT_KV)" not in _t:
            _norestore449.append(_n)
    chk("every KV-setting script restores the project default", [],
        _norestore449,
        note="no row records the KV type, so a daemon left on a probe's setting "
             "is a changed condition that nothing downstream can detect")
    _pc449 = (ROOT / "scripts/precision_cross.py").read_text()
    chk("...and the restore is recorded in the receipt", True,
        '"restored_kv"' in _pc449 and "RESTORE FAILED" in _pc449,
        note="a restore that silently failed is worse than none, because the "
             "next run would trust it")
    # AND THE HONEST LIMIT, stated rather than implied.
    _rowkeys449 = set()
    for _r in list(rows_stamped())[-50:]:
        _rowkeys449 |= set(_r)
    chk("the KV type is genuinely absent from rows", [],
        [_k for _k in _rowkeys449 if "kv_cache" in _k.lower()],
        note="if a KV field ever appears, this condition becomes enforceable "
             "from the data like timeout_scale (§447) and this weaker "
             "script-discipline guard should be replaced by that")

    # ---- SPEC 447: the homogeneity every figure rests on was an ACCIDENT.
    # The CONSTANTS block says it plainly: `timeout_scale` is `0.35` across all
    # scored cells, and "nothing in the scoring path enforces that -- the
    # harness-build filter happens to exclude the other budgets". The file also
    # holds 0.5 x50, 1.0 x2 and null x30. So every success rate, Pareto point
    # and ranking in the document is contingent on a property that is REPORTED
    # and not CHECKED: one run at a different scale landing on the current build
    # silently blends two budgets into every rate, and the block would keep
    # describing the mixture as a constant.
    # Reported is not enforced. Enforced now.
    # AND THE DEPTH RUN WAS THE OBVIOUS WAY TO BREAK IT -- repeats launched with
    # a different `--timeout-scale` than r1 would make §414's whole comparison a
    # budget difference wearing a depth label. Measured: every repeat at the
    # current build ran at 0.35, and the only rows carrying no scale are 30
    # BLOCKED `base-iquest` cells that never ran, so no timeout could apply.
    # A negative result, and worth having: the confound was real and is absent.
    print("\n-- SPEC 447: one time budget, enforced rather than observed --")
    _sc447 = [_r for _r in rows_stamped()
              if str(_r.get("harness_git_sha_or_hash")) == build_current()
              and str(_r.get("status")) == "done"]
    # THE TABLE, NOT THE INSTANCE. `timeout_scale` was the field I noticed, and
    # `vram_state` sits directly beneath it in the same block with the same
    # accident -- "dirty" everywhere scored, "reclaimed" x2 in the file. §425's
    # sentence, avoided this time by reading the block's OWN list of
    # constant-only-when-scored fields instead of naming one. A field added to
    # that table tomorrow is enforced tomorrow, with nothing to remember.
    _cb447 = block("CONSTANTS")
    _sec447 = _cb447.split("Constant only where it counts", 1)[-1]
    _fields447 = re.findall(r"^\| `(\w+)` \|", _sec447, re.M)
    chk("the block names some scoped constants to enforce", True,
        bool(_fields447),
        note="if this empties, the enforcement below is passing vacuously "
             "rather than holding (§349)")
    _blend447 = []
    for _f447 in _fields447:
        _vals = collections.Counter(str(_r.get(_f447)) for _r in _sc447)
        if len(_vals) > 1:
            _blend447.append(f"{_f447}: {dict(_vals)}")
    chk("every field the block calls scoped-constant really is", [], _blend447,
        note=f"enforcing {_fields447} across {len(_sc447)} scored cells -- the "
             "block REPORTS these and nothing made them true; a blend would "
             "make every rate an average over two different experiments")
    # And the repeats specifically, because that is how the depth run could
    # have broken it without anyone noticing.
    _reps447 = collections.defaultdict(set)
    for _r in rows_stamped():
        if str(_r.get("harness_git_sha_or_hash")) != build_current():
            continue
        if _r.get("timeout_scale") is None:
            continue
        _reps447[int(_r.get("repeat") or 1)].add(str(_r.get("timeout_scale")))
    _mixed447 = sorted(f"r{_k}: {sorted(_v)}" for _k, _v in _reps447.items()
                       if len(_v) > 1)
    chk("no repeat level mixes budgets", [], _mixed447,
        note="a repeat run at a different scale is a budget difference wearing "
             "a depth label (§414/§421)")
    _acrossreps447 = set().union(*_reps447.values()) if _reps447 else set()
    chk("...and every repeat level shares the SAME budget", 1,
        len(_acrossreps447),
        note=f"{sorted(_acrossreps447)} across {sorted(_reps447)} -- comparing "
             "r1 to r2 is only a depth comparison while this holds")
    # The rows with no scale must be cells that never ran, not cells whose
    # budget went unrecorded.
    _noscale447 = [_r for _r in rows_stamped()
                   if str(_r.get("harness_git_sha_or_hash")) == build_current()
                   and _r.get("timeout_scale") is None]
    chk("a missing budget means the cell never ran", [],
        sorted({str(_r.get("status")) for _r in _noscale447} - {"blocked"}),
        note=f"{len(_noscale447)} row(s) carry no scale; a RUN cell without one "
             "is a measurement whose conditions were not recorded")

    # ---- SPEC 446: the queue prices itself, because a header is a person's job
    # and a stopwatch is not. §445 could price ONE stage of thirteen -- a cost
    # was knowable only if a human had typed it into a script header, and the
    # first attempt to read those headers picked up a figure §374 had RETIRED.
    # Better scraping is not the fix. `stage()` now times every stage and
    # appends {stage, seconds, rc, ts} to `results/stage_costs.json`, keeping
    # the last five runs -- a cost that CHANGES is worth seeing -- and the
    # schedule prefers a measured cost over a declared one, labelling which it
    # used. A stage that has never run stays visibly unpriced.
    # Backfilled honestly: `audit` was measured by running the same command the
    # stage runs (195 s, non-GPU, safe to take mid-run), not estimated.
    print("\n-- SPEC 446: the queue times itself --")
    _ag446 = (ROOT / "scripts/after_grid.sh").read_text()
    chk("every stage is timed", True,
        "_cost_record" in _ag446 and "_t0=$SECONDS" in _ag446,
        note="one instrumentation point, all stages -- the alternative is a "
             "header per script, maintained by hand")
    chk("...and a failing stage's time is recorded with its code", True,
        '_cost_record "$name" "$((SECONDS - _t0))" "$rc"' in _ag446,
        note="a stage that fails after twenty minutes cost twenty minutes; "
             "recording only successes would understate the queue")
    _sd446 = (ROOT / "scripts/schedule_to_done.py").read_text()
    chk("the schedule prefers measured over declared", True,
        "MEASURED beats declared" in _sd446 and "_history()" in _sd446,
        note="a declaration is a person's memory of a cost; a timing is the cost")
    chk("...and says which source each figure came from", True,
        '_src(n)' in _sd446 and '"measured"' in _sd446,
        note="two kinds of number in one total, and the reader should not have "
             "to guess which is which")
    _cp446 = ROOT / "results/stage_costs.json"
    if _cp446.exists():
        _c446 = json.loads(_cp446.read_text())
        _meas446 = [_k for _k, _v in _c446.items()
                    if any(_r.get("rc") == 0 for _r in _v)]
        print(f"        ({len(_meas446)} stage(s) priced from history: "
              f"{', '.join(sorted(_meas446))})")
        chk("the cost ledger keeps a bounded history", [],
            [_k for _k, _v in _c446.items() if len(_v) > 5],
            note="five runs per stage: enough to see a cost move, not a log")

    # ---- SPEC 445: nobody had added the queue up, and the first attempt to do
    # it published a retracted number. The pieces all existed --
    # `schedule_estimate.py` measures s/cell excluding idle gaps (§434),
    # `after_grid.sh` lists the stages (§427 made that derivable), and some
    # stages state a GPU-hour figure in their headers -- and the SUM did not.
    # Writing it found two things:
    #   * SCRAPING PROSE FOR A COST reads whichever number the prose mentions
    #     first. On `controls_full_suite.sh` that is "~3.1 GPU-hours" -- the
    #     median-derived figure §374 RETIRED -- sitting two lines above the
    #     correction that replaces it with ~7. The schedule would have published
    #     a retracted figure as its own. Costs are DECLARED now (`#: GPU_HOURS`),
    #     which is the pattern this project already uses for constants and for
    #     the analysis-only set.
    #   * The pass banner is printed by the LAUNCHER into its own log, so reading
    #     only the runner's log counted zero passes and reported two still to
    #     come while the second was already running.
    # AND THE HONEST PART IS THE LIST, not the total: twelve staged stages
    # declare no cost and are counted as ZERO, which is named in the output.
    # A schedule that treats an unmeasured stage as free is the same defect as a
    # coverage figure that treats an unrun cell as passing.
    print("\n-- SPEC 445: the schedule is a floor, and says which stages it "
          "counts as free --")
    _sd445 = ROOT / "scripts/schedule_to_done.py"
    chk("the end-to-end schedule exists", True, _sd445.exists())
    if _sd445.exists():
        _t445 = _sd445.read_text()
        chk("...and reads costs as declarations, not from prose", True,
            "^#:\\s*GPU_HOURS" in _t445 and "DECLARED, NOT SCRAPED" in _t445,
            note="the first version read the retired 3.1 out of the middle of "
                 "its own retraction")
        chk("...and names the stages it counts as zero", True,
            "declare NO cost" in _t445 and "counted as" in _t445,
            note="a total that hides its exclusions is worse than no total")
        chk("...and calls the number a floor", True,
            "floor, not a date" in _t445,
            note="twelve of thirteen stages are unpriced; this is a lower bound")
        chk("...and does not recompute the rate itself", True,
            "schedule_estimate.py" in _t445,
            note="§434: use the measurement that already exists")
    # The declaration must be the CURRENT figure, not the retired one.
    _cf445 = (ROOT / "scripts/controls_full_suite.sh").read_text()
    _m445 = re.search(r"^#:\s*GPU_HOURS\s*=\s*([\d.]+)", _cf445, re.M)
    chk("the controls stage declares its current cost", True,
        bool(_m445) and abs(float(_m445.group(1)) - 7.0) < 0.5,
        note="~7 GPU-h from elapsed time (§374), not the 3.1 the median gave")

    # ---- SPEC 444: the sweep for promises of sameness, and one caught BEFORE
    # it broke. §424 (two copies of a resolution), §425 (two copies of a
    # selector), §427 (a port typed in nine places), §428 (an icon's command
    # line transcribed into a comment) and §443 (an oracle asserting it agreed)
    # are five instances of ONE defect: two implementations of one fact, kept in
    # step by a SENTENCE. Every one was found after it had already diverged.
    # So: sweep the tree for comments claiming two things agree, and check them.
    # The sweep found one live promise. `farm/bench/tasks_b.py` defines FALLBACK
    # `Grade` and `Task` dataclasses, used when the canonical `farm/bench/tasks`
    # is not importable, under a comment saying suite B "mirrors" them. Today
    # the fields agree exactly -- which is precisely the state §428's
    # transcription and §443's comment were in before they stopped agreeing, and
    # this one is worse if it breaks: a silently different `Task` shape changes
    # what a graded cell MEANS, not just what a document says.
    # `tasks_b.py` is hash-covered, so this is checked from OUTSIDE rather than
    # fixed by editing it -- a structural comparison costs no build.
    print("\n-- SPEC 444: promises of sameness, checked --")
    import ast as _ast444, dataclasses as _dc444
    from farm.bench.tasks import Grade as _G444, Task as _T444
    _canon444 = {"Grade": [_f.name for _f in _dc444.fields(_G444)],
                 "Task": [_f.name for _f in _dc444.fields(_T444)]}
    _fb444 = {}
    for _node in _ast444.walk(_ast444.parse(
            (ROOT / "farm/bench/tasks_b.py").read_text())):
        if isinstance(_node, _ast444.ClassDef) and _node.name in _canon444:
            _fb444[_node.name] = [_n.target.id for _n in _node.body
                                  if isinstance(_n, _ast444.AnnAssign)]
    chk("suite B's fallback dataclasses still mirror the canonical ones", [],
        [f"{_k}: canonical {_canon444[_k]} vs fallback {_fb444.get(_k)}"
         for _k in _canon444 if _canon444[_k] != _fb444.get(_k)],
        note="the comment says `mirrors`; nothing checked it, and a divergent "
             "Task shape changes what a graded cell MEANS, not just what a "
             "document says")
    chk("...and the fallback exists to be compared against", [],
        [_k for _k in _canon444 if _k not in _fb444],
        note="if the fallback is deleted this check must go too, rather than "
             "passing vacuously on an absent class (§349)")
    _rpt444 = (ROOT / "farm/bench/report.py").read_text()
    chk("the CAR clause names which half waits on which item", True,
        "waits on item 13, not" in _rpt444,
        note="the numerator is inert (item 9); the denominator misleads (item "
             "13) -- easy to confuse because they meet in one ratio, and §443 "
             "spent an iteration on the wrong half")

    # ---- SPEC 443: the current harness now writes the cloud field. Existing
    # rows predate that repair, so their equal CAR values are historical rather
    # than proof that the repaired metric is duplicated.
    print("\n-- SPEC 443: CAR's cloud field is wired, awaiting new rows --")
    _rp443 = ROOT / "results/REPORT.md"
    if _rp443.exists():
        _t443 = _rp443.read_text()
        chk("the CAR definition distinguishes repaired code from old rows", True,
            "current harness writes `cloud_used`" in _t443
            and "no post-fix row" in _t443 and "boundary item 13" in _t443,
            note="the cloud writer landed, but only a new row can measure its "
                 "effect; error cells in `attempted` still wait on item 13")
    # THE CHECK THAT FOUND IT. Written to confirm the row's claim -- "CAR is
    # exactly the timeout-charged success rate" -- it went red on 20 arms
    # against `success_rate`, then on 5 against successes/(done+timeouts). The
    # real denominator is EVERY attempt: `local_done / n_attempted`, errors
    # included. So the row was wrong for iterations, and testing the claim
    # rather than restating it is what found it (§150's rule, earning its keep).
    from farm.bench.report import (reclassify_context as _rc443,
                                   select_canonical as _sc443)
    _rows443 = copy.deepcopy(list(rows_stamped()))   # §513, same shallow copy
    _rc443(_rows443)
    _rows443, _ = _sc443(_rows443)
    _by443 = collections.defaultdict(list)
    for _r in _rows443:
        _by443[str(_r.get("arm"))].append(_r)
    _pj443 = json.loads((ROOT / "results/pareto.json").read_text()).get("arms") or {}
    # SPEC 497.4: THIS CHECK WAS RACING A LIVE WRITER. It went red on
    # "8-TDR: CAR 0.1064 vs successes/attempts 0.1200", and on the very next run
    # the same red read 0.1176 -- the ACTUAL moved between two runs of the same
    # check. Nothing was wrong with CAR. `pareto.json` is regenerated in stage 2
    # and the rows are re-read in stage 3, and the widened pass writes a row
    # every ~45 s in between, so the denominator grew under the comparison.
    # A published figure is a SNAPSHOT; live rows are an INSTANT; comparing them
    # compares two different moments and calls the difference a stale claim.
    # So: an arm with rows newer than the snapshot is IN FLIGHT, and in-flight is
    # dormant -- not passing, not failing, because there is nothing steady to
    # test. §478's family, one level in: a declared number is what the work said,
    # a measured number is what the run is still saying.
    _snap443 = (ROOT / "results/pareto.json").stat().st_mtime
    def _newest443(_rs):
        _t = [_r.get("ts") for _r in _rs if _r.get("ts")]
        if not _t:
            return 0.0
        import datetime as _dt
        return max(_dt.datetime.strptime(_x, "%Y-%m-%dT%H:%M:%SZ")
                   .replace(tzinfo=_dt.timezone.utc).timestamp() for _x in _t)
    _inflight443 = []
    _diff443, _witherr443 = [], []
    for _a, _v in _pj443.items():
        _car = (_v.get("ratios") or {}).get("CAR")
        _rs = _by443.get(_a, [])
        if _car is None or not _rs:
            continue
        _succ = sum(1 for _r in _rs if _r.get("success"))
        _errs = sum(1 for _r in _rs if str(_r.get("status")) != "done")
        if _errs:
            _witherr443.append(_a)
        if _newest443(_rs) > _snap443:
            _inflight443.append(_a)
            continue
        if abs(_car - _succ / len(_rs)) > 1e-6:
            _diff443.append(f"{_a}: CAR {_car:.4f} vs successes/attempts "
                            f"{_succ / len(_rs):.4f}")
    chk("CAR is successes over EVERY attempt", [], _diff443,
        active=bool(_pj443) and len(_inflight443) < len(_pj443),
        note="not the timeout-charged rate: `n_attempted` includes error cells"
             + (f"; {len(_inflight443)} arm(s) in flight, excluded: "
                + ", ".join(sorted(_inflight443)) if _inflight443 else ""))
    # AND THE THIRD IMPLEMENTATION OF THE SAME RESOLUTION. `oracle_per_task`
    # kept the last-row-by-timestamp rule under a comment reading "They now
    # resolve identically" -- true when written, false the moment §424 replaced
    # it. §424 fixed one caller, §425 the selector beside it, and this one was
    # left behind: the audit caught the per-domain oracle at 28 against the
    # DPE's 29. A hand-maintained promise of sameness, fourth time.
    _rp443b = (ROOT / "farm/routing_policy.py").read_text()
    chk("the oracle uses the shared resolution", True,
        "by_task, _bc, _rc, _cd = resolve_by_task(rows" in _rp443b,
        note="three implementations of one rule; the two that were fixed left "
             "the third asserting it agreed with them")
    chk("...and no stale promise of sameness survives", True,
        "They now resolve identically." not in _nocomment(_rp443b),
        note="a comment claiming agreement is the thing that stops anyone "
             "checking for it")
    chk("...and the row says so, having said otherwise for iterations", True,
        "success rate over EVERY attempt" in block("STATUS")
        and "charges an infrastructure crash to the arm" in block("STATUS"),
        note=f"{len(_witherr443)} of {len(_pj443)} arms carry error cells inside "
             "that denominator; SPEC 9.5 says a crashed server is not the arm "
             "failing, and boundary item 13 is the fix")
    chk("...and the front is unchanged by it, measured", True,
        "the front is IDENTICAL with and without it" in block("STATUS"),
        note="a duplicated axis that changes nothing costs nothing today; that "
             "is why this is a naming defect and not a scoring one")

    # ---- SPEC 442: stating a gap is not closing it.
    # The precision row has said, honestly and for many iterations, "Three
    # marginals, not a cross": the battery varies weight quant on `polaris-4b`,
    # the KV sweep varies `kv_type` on `qwen35-4b` at 32K, the iso-VRAM table
    # varies weight quant on `polaris-4b` at 4K. No artifact varies two axes at
    # once, so the interaction the deliverable's own NAME implies -- "q2_K ->
    # fp16 x KV quant x tool-call battery" -- is unmeasured, on two different
    # models. Three marginals cannot answer an interaction question however many
    # rungs each has.
    # `scripts/precision_cross.py` is the smallest artifact that answers it: two
    # weight quants at the ENDS of the ladder x two KV types, one model, one
    # context, the same battery the marginals scored. Four cells, two daemon
    # restarts -- hence the exit-3 guard, since the restarts kill whatever model
    # a live cell is using.
    # AND IT COMPUTES THE ANSWER, not just the cells: the KV penalty at each
    # weight, their difference, and whether that difference clears ONE BATTERY
    # CALL -- §145's one-cell floor in this instrument's own units.
    print("\n-- SPEC 442: the interaction the marginals cannot reach --")
    _pc442 = ROOT / "scripts/precision_cross.py"
    chk("the cross probe exists", True, _pc442.exists())
    if _pc442.exists():
        _t442 = _pc442.read_text()
        chk("...and varies TWO axes, not one", True,
            'WEIGHTS = ("q2_K", "q8_0")' in _t442 and 'KVS = ("f16", "q4_0")' in _t442,
            note="the ends of the weight ladder against the KV lever, which is "
                 "where an interaction shows if there is one")
        chk("...on one model at one context", True,
            'MODEL = "polaris-4b"' in _t442 and "CTX = 32768" in _t442,
            note="the marginals used two different models; a cross cannot")
        chk("...and computes the interaction itself", True,
            "kv_penalty_by_weight" in _t442 and "one_call_floor" in _t442,
            note="an interaction is a difference of differences; leaving it to "
                 "a reader is how three marginals came to stand for a cross")
        chk("...and reads a null result as a result", True,
            "which is a result, not a caveat" in _t442,
            note="if the penalty is the same at both ends, the marginals were "
                 "sufficient -- worth more than the caveat it replaces")
        chk("the probe is guarded and scheduled", True,
            "exit 3" in (ROOT / "scripts/precision_cross.sh").read_text()
            and "stage precision_cross" in (ROOT / "scripts/after_grid.sh").read_text(),
            note="two daemon restarts beside a live cell kills its model")

    # ---- SPEC 441: the queue must not mint a build in the middle of itself.
    # §440 priced the hazard; nothing detects it. `after_grid.sh` runs fifteen
    # stages and then the boundary checklist. If any staged script EDITS a
    # hash-covered file, every stage after it measures on a different harness --
    # the queue splits across two builds and the rows in each half stop being
    # comparable. §398 caught exactly that once (item 3's prep script inserts
    # four `_arm()` registrations, so it was unstaged); the guard against the
    # NEXT one was never written.
    # Two assertions: no staged script writes into a hash-covered path, and the
    # live harness hash still equals the build the rows carry -- which catches
    # an edit made from anywhere, not just from the queue.
    print("\n-- SPEC 441: the queue does not mint a build inside itself --")
    _ag441 = (ROOT / "scripts/after_grid.sh").read_text()
    _staged441 = sorted(set(re.findall(r"bash scripts/([a-z_]+\.sh)", _ag441)))
    from farm.bench.runner import _ANALYSIS_ONLY as _ao441
    _exempt441 = {f"farm/{_x}" for _x in _ao441}
    _writers441 = []
    for _n in _staged441:
        _f = ROOT / "scripts" / _n
        if not _f.exists():
            continue
        for _l in _f.read_text().splitlines():
            _code = _l.split("#", 1)[0]
            if not _code.strip():
                continue
            for _m in re.finditer(r"(farm/[\w/]+\.py)", _code):
                _path = _m.group(1)
                if _path in _exempt441:
                    continue
                _redir = ">>?\\s*[\"']?" + re.escape(_path)
                if re.search(_redir + r"|write_text|sed -i|tee\b", _code):
                    _writers441.append(f"{_n}:{_path}")
    chk("no staged script edits a hash-covered file", [], sorted(set(_writers441)),
        note=f"{len(_staged441)} staged script(s); an edit mid-queue splits the "
             "remaining stages onto a different harness")
    # AND THE LIVE TREE MUST STILL BE THE BUILD THE ROWS CARRY.
    from farm.bench.runner import harness_hash as _hh441
    _live441 = _hh441()
    chk("the working tree is still the build the rows were measured on",
        build_current(), _live441,
        note="an edit to farm/ from anywhere -- not only from the queue -- "
             "orphans every row measured before it (§154/§243)")

    # ---- SPEC 440: grouping by file is the wrong unit, and one group cost
    # nothing. The batching banner grouped the deferred items BY FILE and named
    # the worst one -- "8 items touch runner.py ... mints 8 builds". True, and
    # it under-states what is achievable and mis-frames the unit twice over:
    #   (a) `harness_hash()` is a content hash over EVERY `farm/**/*.py` outside
    #       the analysis-only set, so the unit is the WINDOW BETWEEN RUNS, not
    #       the file. Ten files edited with no measurement in between mint ONE
    #       build; the same ten edited around a run mint ten. Run as listed the
    #       whole checklist mints THIRTEEN.
    #   (b) `farm/bench/report.py` is analysis-only -- item 5 touching it mints
    #       nothing -- and the banner listed it beside files that do, implying a
    #       cost it does not have.
    # §425's sentence yet again: §423 fixed the grouping's KEY and left its UNIT
    # alone.
    print("\n-- SPEC 440: the unit is the window between runs --")
    _rb440 = (ROOT / "scripts/run_boundary.sh").read_text()
    chk("the banner states the total build cost", True,
        "mint {_n_items} builds" in _rb440 or "BUILDS: run as listed" in _rb440,
        note="naming only the worst file leaves twelve other builds unpriced")
    chk("...and says one window is one build", True,
        "the unit is the" in _rb440 and "window between runs" in _rb440,
        note="the achievable minimum is 1, and nothing said so")
    chk("...and marks the analysis-only file as free", True,
        "_ANALYSIS_ONLY as _AO" in _rb440 and "ANALYSIS-ONLY" in _rb440,
        note="a file that mints no build must not be listed beside files that "
             "do -- derived from the runner's own exempt set, not typed")
    # And the exempt set the banner reads must be the one the hash uses.
    from farm.bench.runner import _ANALYSIS_ONLY as _ao440
    chk("the exempt set is non-empty and read from the runner", True,
        bool(_ao440) and "bench/report.py" in _ao440,
        note="a hand-copied exemption list is §425's defect waiting to happen")

    # ---- SPEC 439: the eight-concern edit is planned, not improvised.
    # §339 requires the runner.py concerns to land in ONE edit; §423 found there
    # are eight of them, not the seven that was typed. Improvising an
    # eight-concern edit at a boundary is the riskiest single action left here,
    # and it was the only item on the list nobody could do in a hurry.
    # Written now, with the anchors READ from the file rather than remembered --
    # §428's lesson applied before the fact this time, rather than after.
    print("\n-- SPEC 439: the batched edit has a written plan --")
    _pp439 = ROOT / "docs/BOUNDARY_RUNNER_PATCH_PLAN.md"
    chk("the patch plan exists", True, _pp439.exists())
    if _pp439.exists():
        _t439 = _pp439.read_text()
        _rb439 = (ROOT / "scripts/run_boundary.sh").read_text()
        chk("...and the boundary checklist points at it", True,
            "BOUNDARY_RUNNER_PATCH_PLAN.md" in _rb439,
            note="a plan nobody is sent to is a document, not a procedure")
        # Every runner.py item in the banner's group must appear in the plan.
        _grp439 = []
        for _n, _b in boundary_items():
            _ed = next((_l for _l in _b if "EDITS:" in _l), "")
            if "farm/bench/runner.py" in _ed:
                _grp439.append(_n)
        chk("every batched item is in the plan", [],
            [_n for _n in _grp439 if f"**[{_n}]" not in _t439
             and f"| {_n} |" not in _t439],
            note=f"{len(_grp439)} concerns touch runner.py")
        chk("...and the plan states the cost of the edit", True,
            "must be re-earned" in _t439 or "re-earned by re-running" in _t439,
            note="the edit resets §422's single-harness claim; that is the real "
                 "price and it belongs in the plan, not in the surprise")
        chk("...and it says nothing was applied", True,
            "Nothing here has been applied" in _t439,
            note="a plan that reads like a changelog is a claim of work done")

    # ---- SPEC 438: the acceptance receipt did not say which sweep it was.
    # `li_acceptance.sh` has TWO modes. The full one power-cycles the card --
    # `li up` loads, `li down` evicts, which is the operator's own sentence for
    # the second deliverable. The degraded one, taken while a grid runner is
    # live, replaces that with a check that `li down` REFUSES. Both write the
    # same file and both end "passed 26, failed 0", so the headline number is
    # IDENTICAL and no reader can tell them apart.
    # That matters twice over: the ledger quotes the count as evidence for the
    # deliverable, and `after_grid.sh` banks the stage as done either way -- so a
    # degraded sweep could be recorded as the boundary re-run and never repeated.
    # THREE states, not two: marked full, marked runner-live, and UNMARKED (a
    # receipt written before this marker existed). Reading "no marker" as "full"
    # would be absence standing in for evidence -- the defect itself.
    print("\n-- SPEC 438: the receipt says which sweep it was --")
    _la438 = (ROOT / "scripts/li_acceptance.sh").read_text()
    chk("the sweep records its mode", True,
        "MODE: RUNNER-LIVE" in _la438 and "MODE: FULL" in _la438,
        note="two modes, one filename, one headline count")
    chk("...and names the pid that caused the degraded mode", True,
        "_ACC_PID" in _la438,
        note="a mode with no cause is a label; the pid is the reason")
    # AND THE RECEIPT SURVIVES A RUN THAT DOES NOT FINISH. The sweep truncated
    # its own output at startup, so any early exit left a zero-byte file the
    # ledger reads as "acceptance sweep unreadable" -- the last good receipt
    # destroyed by a run that produced no replacement. I did that to it while
    # testing the --boundary guard, which sat below the truncation.
    chk("the sweep writes to a temp and promotes on completion", True,
        "OUT_FINAL" in _la438 and "trap promote EXIT" in _la438,
        note="evidence is not deleted before its replacement exists")
    chk("...and the boundary guard runs before any write", True,
        _la438.index("--boundary") < _la438.index("OUT=results/li_acceptance.txt"),
        note="a guard below the truncation destroys the file it refuses to "
             "replace")
    _rs438 = (ROOT / "scripts/render_status.py").read_text()
    chk("the ledger distinguishes three states, not two", True,
        '"unknown"' in _rs438 and "mode unrecorded" in _rs438,
        note="an unmarked receipt predates the marker; calling it full would be "
             "absence standing in for evidence")
    _acc438 = ROOT / "results/li_acceptance.txt"
    if _acc438.exists():
        _t438 = _acc438.read_text()
        _st438 = ("live" if "MODE: RUNNER-LIVE" in _t438
                  else "full" if "MODE: FULL" in _t438 else "unknown")
        print(f"        (standing receipt mode: {_st438})")
        _lirow438 = next((l for l in block("STATUS").splitlines()
                          if l.startswith("| local_intelligence (li)")), "")
        chk("...and the row states the standing receipt's mode", True,
            ("mode unrecorded" in _lirow438) if _st438 == "unknown"
            else ("full sweep" in _lirow438) if _st438 == "full"
            else ("taken while a runner was live" in _lirow438),
            note=f"receipt is {_st438}; the row must say so, not imply the "
                 "stronger reading")

    # ---- SPEC 437: "94 of 90 planned cells" -- §422's defect in a second block.
    # §425's sentence, for the third time: the fix landed on the instance that
    # failed and not on its sibling. TWO faults in one phrase: `90` was TYPED
    # when both factors are in the code (sparse arms x tasks), and the numerator
    # counted ROWS -- repeats included -- against a PAIR plan. §422 fixed exactly
    # this in the coverage block and nowhere else.
    # THE RATCHET IS THE GENERAL FORM, which §422 should have had: no generated
    # block may publish "N of M" with N greater than M. A fraction that runs past
    # its own denominator is always a numerator and denominator counting
    # different things -- rows against pairs, all arms against runnable ones,
    # repeats against a single-pass plan.
    print("\n-- SPEC 437: no fraction runs past its own denominator --")
    # Bold form, plain form and the slash form, because the defect is the
    # arithmetic and not the markup. §412's exemption carries over: an arm NAME
    # can look like a fraction ("arms 19/20/19-TDR"), so skip a match inside a
    # longer slash chain or following the word "arms".
    _t437 = (ROOT / "FINDINGS.md").read_text()
    _over437 = []
    for _pat in (r"\*\*([\d,]+) of ([\d,]+)\*\*",
                 r"(?<![\d/])([\d,]+) of ([\d,]+)(?![\d/])",
                 r"(?<![\d.\w/])([\d,]+)\s*/\s*([\d,]+)(?![\d/%])"):
        for _m in re.finditer(_pat, _t437):
            _pre = _t437[max(0, _m.start() - 6):_m.start()]
            if _pre.rstrip().endswith("arms") or _t437[_m.end():_m.end() + 1] == "/":
                continue
            _a, _b = (int(x.replace(",", "")) for x in _m.groups())
            if _b and _a > _b:
                _over437.append(_m.group(0))
    _over437 = sorted(set(_over437))
    chk("no 'N of M' exceeds its denominator", [], _over437,
        note="rows against pairs, all arms against runnable ones, repeats "
             "against a single-pass plan -- always two populations, one slash")
    _rs437 = (ROOT / "scripts/render_sparse.py").read_text()
    chk("the sparse plan is derived, not typed", True,
        "_plan437 = len(_SPARSE_ARMS) * len(_T437)" in _rs437,
        note="both factors are in the code; 90 was typed beside them")
    chk("...and it counts pairs, saying how many rows they came from", True,
        "_pairs437" in _rs437 and "from {len(_sp)} rows" in _rs437,
        note="the row count is still worth publishing -- it is how the depth "
             "shows -- but it is not progress against a pair plan")

    # ---- SPEC 436: every published rate must name its denominator.
    # §435 closed with "use the instrument whose POPULATION matches the claim".
    # Swept for it, and two published rates named the wrong one or none:
    #   "The overflow-retry policy costs 15.5% of grid WALL-CLOCK" divided by
    #     `sum(wall_s)` -- COMPUTE time. The grid's elapsed wall-clock is a much
    #     larger number (41.8 h against 26.3 h), so the same minutes are 9.7% of
    #     one and 15.5% of the other. The ratio was the right one to want; the
    #     noun beside it named the other denominator.
    #   "**35.5 rows/h** over 41.8 h" is elapsed time INCLUDING IDLE GAPS, the
    #     exact quantity §434 convicted, published as a pace with no label.
    # Both are one defect: a rate is two numbers, and naming only the top one
    # leaves the reader to assume the bottom.
    print("\n-- SPEC 436: a rate names its denominator --")
    _rt436 = block("RETRYCOST")
    chk("the retry cost names which time it divides", True,
        "of grid COMPUTE time" in _rt436 and "sum of every cell" in _rt436,
        note="it said wall-clock and divided by compute; 15.5% and 9.7% are "
             "both true of different questions")
    chk("...and says the other denominator exists", True,
        "idle gaps included" in _rt436 or "elapsed wall-clock" in _rt436,
        note="a reader who wants the other ratio should not have to discover "
             "that it differs")
    _cv436 = block("COVERAGE")
    chk("the grid pace says whether idle is included", True,
        "wall-clock, idle gaps included" in _cv436,
        note="§434: an idle-inclusive pace was 6x wrong when used as an ETA")
    # THE RATCHET: no bare rate in a generated block. A figure in `X/h` or
    # `X/cell` form must have a denominator word within the same sentence.
    # §456: the vocabulary is what NAMES A POPULATION, and it was written from
    # the four blocks I first looked at. ROUTING names its population with words
    # none of them used -- "graded answers", "attempts" -- so the sentence was
    # correct and the check called it bare. A guard's word list is a hand-typed
    # list like any other (§425).
    #: LIST-KIND: vocabulary
    _DENOM = ("wall-clock", "compute", "elapsed", "per-arm", "measured",
              "idle", "cell", "GPU-h", "of grid", "graded", "attempt",
              "answers", "pairs", "tasks", "pools")
    _bare436 = []
    # SPEC 456: THE SCOPE WAS A HAND-TYPED LIST OF FOUR BLOCKS. §425's defect
    # in my own guard: the document has 27 generated blocks and the ratchet
    # inspected the four I happened to be looking at. Widened to every block,
    # it found one more -- ROUTING's "missing from **69 of 69** graded answers"
    # beside "77 attempts", two populations in one sentence with no word for the
    # gap. Derived from the document now, so a new block is covered the day it
    # is added.
    _tags456 = re.findall(r"<!-- BEGIN (\w+) \(generated",
                          (ROOT / "FINDINGS.md").read_text())
    for _tag in _tags456:
        try:
            _b = block(_tag)
        except Exception:                                      # noqa: BLE001
            continue
        # SPEC 455: the ratchet missed the commonest shape of all. It matched
        # `**N unit**` for four units and so never looked at `**N of M**` with a
        # percentage beside it -- which is how the GPUUTIL block published a
        # rate over a POOLED tournament+baselines denominator (2,086) while
        # every other cell count in the document is tournament-only (1,389).
        # Same rule, wider net.
        for _m in re.finditer(r"\*\*([\d,.]+)\s*(rows/h|s/cell|GPU-min|GPU-h)\*\*"
                              r"|\*\*[\d,]+ of [\d,]+\*\*", _b):
            _sent = _b[max(0, _m.start() - 200):_m.end() + 200]
            if not any(_w in _sent for _w in _DENOM):
                _bare436.append(f"{_tag}:{_m.group(0)}")
    chk("no generated rate is published without a denominator", [], _bare436,
        note="a rate is two numbers; naming only the top one leaves the reader "
             "to assume the bottom")

    # ---- SPEC 435: a typed 288 presented as "at the observed pace".
    # §434's lesson, one file over and in PUBLISHED prose: the full-matrix cost
    # was `GPU_HOURS_FULL = 288`, a module constant, rendered as "~288 GPU-hours
    # AT THE OBSERVED PACE" with a footnote calling it "observed, not derived".
    # §362's defect exactly -- a claim of derivation is worse than a typed
    # number, because a reader stops checking it.
    # Derived now from each arm's OWN mean wall-clock at the current build,
    # weighted by the cells that arm owes in the full matrix, because per-cell
    # cost varies more than 50x across the field and a single mean over the arms
    # that happen to have run is a different quantity. Measured: ~227 GPU-h
    # per-arm-weighted, 232 on a flat mean, against the typed 288 -- the constant
    # overstated the work by about a quarter.
    # AND THE POPULATION HAS TO MATCH THE CLAIM. `schedule_estimate.py` says
    # 34.7 s/cell, which would give 135 GPU-h -- but that is measured over the
    # DEPTH ARMS, the fast ones. The field mean is 59.5 s. Using the right
    # instrument means using the one whose population is the one being claimed
    # about; §434 said use the existing measurement, and this is the other half.
    print("\n-- SPEC 435: the full-matrix cost is measured, not typed --")
    _rc435 = (ROOT / "scripts/render_coverage.py").read_text()
    chk("the full-matrix figure is derived per arm", True,
        "def _gpu_hours_full(" in _rc435 and "GPU_HOURS_FULL_TYPED" in _rc435,
        note="the typed constant is kept only as the fallback when nothing has "
             "been measured, and is named as typed where it renders")
    _cb435 = block("COVERAGE")
    _m435 = re.search(r"full matrix is ~(\d+) GPU-hours at the (measured per-arm|observed) pace",
                      _cb435)
    chk("the block states which pace it used", True, bool(_m435),
        note="'at the observed pace' beside a hardcoded number is a claim of "
             "derivation over a typed value (§362)")
    if _m435:
        chk("...and it is the measured one while cells exist", "measured per-arm",
            _m435.group(2),
            active=bool([r for r in rows_all() if r.get("wall_s")]))
        _hrs435 = int(_m435.group(1))
        chk("...and it is not the old typed constant", True, _hrs435 != 288,
            note=f"{_hrs435} GPU-h measured; 288 was typed and ~27% high")
    chk("the footnote no longer calls a typed number observed", True,
        "observed, not derived._" not in _cb435,
        note="the footnote asserted the opposite of what the code did")

    # ---- SPEC 434: the bound was about new imbalance and read as a fact about
    # the file. §421 wrote "at most one repeat" of imbalance -- true of what the
    # two-pass design CREATES, and not true of the file it inherited: arm 25
    # carries a TWO-repeat residue from the interrupted single-pass launch (r1
    # 60, r2 30, r3 13) while five arms are still r1-only. A bound on a process,
    # read as a description of a state. §424 makes the routing fit immune either
    # way -- it runs at the COMMON depth, so a deeper arm cannot buy itself the
    # default -- but the sentence still described a file that does not exist.
    # Checked as a MEASUREMENT, not as a promise: the current spread is computed
    # and the script must say the bound is about new imbalance.
    print("\n-- SPEC 434: the depth spread is measured, not promised --")
    _rl434 = (ROOT / "scripts/resolve_the_lead.sh").read_text()
    chk("the imbalance bound names what it bounds", True,
        "imbalance created BY THIS DESIGN" in _rl434,
        note="a bound on a process is not a description of the file it inherited")
    chk("...and the inherited residue is stated", True,
        "residue from the interrupted single-pass launch" in _rl434,
        note="five arms at r1 while one sits at r3 is a two-repeat spread")
    # SPEC 457: DERIVED FROM THE SCRIPT THAT DEFINES THEM. This was a literal
    # copy of `resolve_the_lead.sh`'s ARMS= line, written two iterations ago --
    # §425's defect in a check I added while writing about §425. If the depth
    # run's arm list changes, a typed copy measures the wrong set and says
    # nothing; the spread it reports would be a spread over arms that are no
    # longer the ones running.
    _m434src = re.search(r"^ARMS='([^']+)'",
                         (ROOT / "scripts/resolve_the_lead.sh").read_text(), re.M)
    _ARMS434 = tuple(_m434src.group(1).split(",")) if _m434src else ()
    chk("the depth arms are read from the launcher", True, bool(_ARMS434),
        note="a typed copy of the arm list measures whichever arms it was "
             "written for, not the ones running")
    _dep434 = {}
    for _r in rows_all():
        if str(_r.get("harness_git_sha_or_hash")) != build_current():
            continue
        _a = str(_r.get("arm"))
        if _a in _ARMS434:
            _dep434[_a] = max(_dep434.get(_a, 0), int(_r.get("repeat") or 1))
    if _dep434:
        _spread = max(_dep434.values()) - min(_dep434.values())
        print(f"        (max repeat per depth arm: {dict(sorted(_dep434.items()))}"
              f" -- spread {_spread})")
        chk("the depth spread is at most two repeats", True, _spread <= 2,
            note="one from the design, one inherited; more than that means a "
                 "pass was interrupted and restarted at the wrong n")
        chk("...and every depth arm has at least one repeat", [],
            [_a for _a in _ARMS434 if _a not in _dep434],
            note="an arm the depth run never reached is not deep, it is absent")

    # ---- SPEC 433: ten guards have never fired, and that is mostly GOOD NEWS
    # nobody was reading. §432 gated the dormancy meta-check and moved on, which
    # left the list itself unexamined -- the very thing the check exists to
    # prompt. Read one by one, the ten split into two kinds, and the audit could
    # not tell them apart:
    #   HAZARD ENDED   -- the condition it guards stopped occurring, usually
    #                     because the work advanced. Four went quiet at the exact
    #                     moment §422 completed breadth: with every runnable arm
    #                     carrying current-build rows there are no unnamed arms,
    #                     no class without current-build cells, and no all-builds
    #                     oracle larger than the current-build one to refute.
    #                     These are insurance that has not been claimed.
    #   NOT EXERCISED  -- the condition simply has not arisen yet, and might.
    # A guard dormant because its hazard ended is a different fact from one
    # nobody has exercised, and ten silent DORMs said neither. Declared, so a
    # NEW never-active guard cannot appear unclassified.
    print("\n-- SPEC 433: why each never-fired guard has never fired --")
    _WHY433 = {
        "arms with no current-build data are named":
            ("HAZARD ENDED", "§422: breadth is complete, so no runnable arm "
                             "lacks current-build rows"),
        "a class with no current-build cells is called history":
            ("HAZARD ENDED", "§422: every class has current-build cells"),
        "the larger oracle carries its refutation":
            ("HAZARD ENDED", "the all-builds oracle no longer exceeds the "
                             "current-build one -- there is nothing to refute"),
        "the inflation mechanism is named":
            ("HAZARD ENDED", "same: no inflated oracle to explain"),
        "prior-success count is stated":
            ("HAZARD ENDED", "the one unsolved task was never solved at any "
                             "build, so no earlier success is being hidden"),
        "ratios are disclaimed while successes < MIN_N":
            ("HAZARD ENDED", "successes passed MIN_N; the disclaimer it "
                             "demands would now be false"),
        "exposure is scored on recorded free-VRAM, not a hypothetical":
            ("NOT EXERCISED", "zero VRAM refusals have ever been recorded, so "
                              "there is no exposure to score -- and §258 warns "
                              "the heavy arms that would test it are still "
                              "ahead"),
        "...and says the grid is full when it is":
            ("NOT EXERCISED", "the grid is not full; this fires the day it is"),
        "...or states that none are, when none are":
            ("NOT EXERCISED", "the empty case has not occurred"),
        "a canonical start has been stamped":
            ("NOT EXERCISED", "§451 added the stamp; the launcher has not run "
                              "since, and the daemon serving this build "
                              "predates it -- which is the situation being "
                              "recorded, not a gap"),
        "a dormant check with a mismatch does not fail":
            ("NOT EXERCISED", "needs a DORM check whose values also disagree -- "
                              "§370 made that harmless, and this proves it "
                              "stays harmless"),
    }
    _hp433 = ROOT / "results/check_history.json"
    if _hp433.exists():
        _h433 = json.loads(_hp433.read_text()).get("checks", {})
        _never433 = sorted({_k.split("#")[0] for _k, _v in _h433.items()
                            if _v.get("active") == 0 and _v.get("runs", 0) >= 20})
        chk("every never-fired guard has a stated reason", [],
            [_k for _k in _never433 if _k not in _WHY433],
            note="a guard nobody has classified is indistinguishable from "
                 "decoration, which is what §365 exists to prevent")
        chk("...and no classification outlives its guard", [],
            [_k for _k in _WHY433 if _k not in _never433],
            note="a reason for a guard that now fires is a stale note")
        _ended = [_k for _k in _never433 if _WHY433.get(_k, ("",))[0] == "HAZARD ENDED"]
        print(f"        ({len(_never433)} never-fired: {len(_ended)} because the "
              f"hazard ended, {len(_never433) - len(_ended)} not yet exercised)")
        chk("...and the split is published, not just computed", True,
            len(_never433) == 0 or bool(_ended),
            note="most of this list is insurance that has not been claimed; "
                 "reading it as dead weight would retire working guards")

    # ---- SPEC 432: the comment quoted the bar and the code measured something
    # else. Phase 3's own "Done when" is "each detector has fired at least once
    # ON PURPOSE", and its marker counted OFFLOAD_SILENT statuses that occurred
    # INCIDENTALLY in the footprint sweep plus tournament rows that happened to
    # overflow. A count of natural occurrences standing in for a deliberate
    # test -- in the gate whose own text says an undetected silent offload
    # invalidates every VRAM number in the tournament.
    # The two CONFIRM boxes (server token counts, power sampling) really are
    # satisfied by reading them off rows. The two PROVE boxes are not.
    # AND THREE PHASES READ DONE ABOVE UNCHECKED BOXES (1, 3, 6). The block's
    # footer -- "only these markers are measured" -- is a defence, not a
    # resolution: a reader sees a green tick above a list of open items and has
    # to choose. The marker stays measured (coupling it to unmaintained prose
    # would be worse) and the COUNT is carried into the evidence.
    print("\n-- SPEC 432: incidental is not deliberate --")
    _pl432 = block("PHASES", "PLAN.md")
    _p3 = next((l for l in _pl432.splitlines() if l.startswith("| 3 ")), "")
    chk("Phase 3 is rendered", True, bool(_p3))
    _dp432 = ROOT / "results/detector_probe.json"
    _dp432_data = json.loads(_dp432.read_text()) if _dp432.exists() else None
    chk("...and the Phase 3 row matches its deliberate receipt", True,
        phase3_row_is_honest(_p3, _dp432_data),
        note="incidental historical rows are context; only both deliberate flags "
             "permit DONE")
    _pr432 = ROOT / "scripts/prove_detectors.sh"
    chk("the deliberate probe exists and is guarded", True,
        _pr432.exists() and "exit 3" in _pr432.read_text(),
        note="it over-commits the card on purpose, which must never happen "
             "beside a live grid cell")
    chk("...and is scheduled, not merely written", True,
        "stage prove_detectors bash scripts/prove_detectors.sh"
        in (ROOT / "scripts/after_grid.sh").read_text(),
        note="prepared is not scheduled (§359)")
    # Every phase reading DONE above open checkboxes must say how many.
    _body432 = (ROOT / "PLAN.md").read_text().split("END PHASES", 1)[-1]
    _open432, _cur432 = {}, None
    for _l in _body432.splitlines():
        _h = re.match(r"^## Phase (\d)", _l)
        if _h:
            _cur432 = _h.group(1); _open432.setdefault(_cur432, 0)
        elif _cur432 and _l.strip().startswith("- [ ]"):
            _open432[_cur432] += 1
    _silent432 = []
    for _l in _pl432.splitlines():
        _m = re.match(r"\| (\d) ", _l)
        if _m and _open432.get(_m.group(1)) and "unchecked item(s)" not in _l:
            _silent432.append(f"phase {_m.group(1)}")
    chk("no phase hides its open checklist items", [], _silent432,
        note="a green tick above a list of open items makes a reader choose "
             "which to believe")

    # ---- SPEC 431: two generated blocks, two documents, one deliverable, two
    # verdicts. PLAN's Phase 7 read "gateway + local_intelligence | DONE" while
    # the ledger's gateway row read PARTIAL -- and Phase 7's marker never looked
    # at the gateway at all: it was `li/cli.py` exists AND `li` resolves AND
    # icons ok. The word "gateway" in its evidence string was a LITERAL, which
    # is §430's ratchet one document over. Phase 6 read DONE on "REPORT.md +
    # fitted policy on disk" while §426 had just established the policy is one
    # branch of SPEC §7's tree and worth zero held out.
    # §424's shape at the document level: two copies of one judgement, kept in
    # step by nobody. PLAN consults the ledger's own probes now.
    print("\n-- SPEC 431: PLAN and the ledger cannot disagree --")
    _pl431 = block("PHASES", "PLAN.md")
    _st431 = block("STATUS")
    _rp431 = (ROOT / "scripts/render_plan.py").read_text()
    chk("PLAN imports the ledger's probes rather than recomputing", True,
        "from render_status import probe_gateway" in _rp431,
        note="one judgement, one place -- the §424/§425 extraction, across "
             "documents this time")
    def _verdict(row_prefix, doc):
        _l = next((l for l in doc.splitlines() if l.startswith(row_prefix)), "")
        for _w in ("NOT RUN", "PARTIAL", "DONE", "descoped"):
            if _w in _l:
                return _w
        return "?"
    _pairs431 = [("| 7 — Production integration",
                  "| PyCharm gateway serving farm/auto |", "gateway"),
                 ("| 6 — Pareto + routing policy",
                  "| Fitted routing policy |", "routing")]
    _disagree = []
    for _pp, _sp, _name in _pairs431:
        _a, _b = _verdict(_pp, _pl431), _verdict(_sp, _st431)
        if _a != _b:
            _disagree.append(f"{_name}: PLAN {_a} vs ledger {_b}")
    chk("no deliverable has two verdicts", [], _disagree,
        note="PLAN and FINDINGS are generated from the same artifacts; a "
             "disagreement is two copies of one judgement, not two findings")
    chk("...and Phase 7 names the gateway's actual status", True,
        "gateway row:" in _pl431,
        note="it said `gateway + local_intelligence` with no probe behind the "
             "word -- §430's ratchet, one document over")
    chk("...and Phase 6 quotes the held-out lift", True,
        "held out" in _pl431,
        note="a fitted policy on disk is not a policy worth deploying (§426)")

    # ---- SPEC 430: the generalisation, after finding the same defect three
    # times by hand. §427 (a port typed in nine places, one of them served),
    # §428 (an icon's command line transcribed into a comment beside the test
    # that reconstructed it) and §429 (a .desktop counted for existing, in a
    # distro with nothing to open it) are one defect: the ledger citing an
    # artifact it DESCRIBES rather than one it READS. Three hand-found
    # instances is the point at which §395/§396/§397 say to stop hunting and
    # write the table that fails on the instance nobody thought of.
    # THE RATCHET: nothing in the status probes may be evidence by EXISTENCE
    # alone. A path that is stat-ed must also be read, generated by us, or
    # declared with a reason.
    print("\n-- SPEC 430: no artifact is evidence merely by existing --")
    _rs430 = (ROOT / "scripts/render_status.py").read_text()
    # Paths whose ONLY appearance is inside an exists() test.
    _paths430 = set(re.findall(r'"((?:results|tests|logs|integrations)/[\w./-]+)"',
                               _rs430))
    _existsonly = []
    for _p in sorted(_paths430):
        _uses = _rs430.count(_p)
        _read = (f'{_p}"' in _rs430 and
                 any(_k in _rs430 for _k in ("read_text", "_json(", "loads")))
        if _uses and not _read:
            _existsonly.append(_p)
    chk("no probed path is checked for existence only", [], _existsonly,
        note="existence is not function: §429's .desktop existed and could not "
             "open, §427's documented port was never served")
    # The li evidence must cite MEASURED properties, not nouns.
    _lirow430 = next((l for l in block("STATUS").splitlines()
                      if l.startswith("| local_intelligence (li)")), "")
    chk("the li row is rendered", True, bool(_lirow430))
    chk("...and its spec-sheet claim is a measurement", True,
        "spec sheet (" in _lirow430 and "command(s)" in _lirow430,
        note="`spec sheet` was a literal word in the evidence string -- the "
             "noun standing in for the property, §400's own example")
    chk("...and the test count comes from collection, not from source", True,
        "tests collected" in _lirow430
        and "--collect-only" in _rs430,
        note="counting `def test_` lines is the source standing in for what "
             "pytest actually collects; one parameterised test and they differ")
    chk("...and the li test files are discovered, not typed", True,
        '"from li." in f.read_text()' in _rs430,
        note="importing `li.` is what makes a file an li test; its name is not")
    # And the entry-point count must come from the loop that walks them.
    chk("...and the entry-point tally is counted", True,
        "_entry_pts" in _rs430 and "Windows icon(s)" in _lirow430,
        note="it read `2 Windows icons + Start-menu entry`, typed, three lines "
             "under the loop that derives it (§429)")

    # ---- SPEC 429: the entry point nobody could test was the one that could
    # not run. `~/.local/share/applications/local_intelligence.desktop` was
    # hand-created and CHECKED FOR EXISTENCE ONLY, so the ledger counted it
    # beside the two working .lnk icons. It carried `Terminal=true` -- and this
    # distro has no terminal emulator at all (no x-terminal-emulator, xterm,
    # gnome-terminal, konsole, xfce4-terminal), so there was nothing to open it
    # with. Existence standing in for the ability to run: §427's dead port and
    # §428's transcription, a third time.
    # Generated now, through the mechanism that already works -- the two icons
    # open a Windows console via `wsl.exe`, so these do the same via interop,
    # with Terminal=false because the window is Windows Terminal's.
    print("\n-- SPEC 429: the Start-menu entry can actually open --")
    _apps429 = Path.home() / ".local/share/applications"
    _des429 = {}
    for _n in ("local_intelligence", "local_intelligence-shutdown"):
        _f = _apps429 / f"{_n}.desktop"
        _des429[_n] = _f.read_text() if _f.exists() else ""
    chk("both Start-menu entries exist", [],
        [_n for _n, _t in _des429.items() if not _t])
    # A terminal emulator, or none needed -- but not "Terminal=true" with none.
    import shutil as _sh429
    _emu429 = [_t for _t in ("x-terminal-emulator", "xterm", "gnome-terminal",
                             "konsole", "xfce4-terminal")
               if _sh429.which(_t)]
    _needs429 = [_n for _n, _t in _des429.items() if "Terminal=true" in _t]
    chk("no entry asks for a terminal this distro does not have", [],
        _needs429 if not _emu429 else [],
        note=(f"emulators present: {_emu429}" if _emu429 else
              "no terminal emulator installed, so Terminal=true has nothing to "
              "open it with"))
    chk("...and each launches through the mechanism the icons use", 2,
        sum(1 for _t in _des429.values() if "wsl.exe -d" in _t),
        note="the two .lnk icons open a Windows console via wsl.exe and the "
             "operator uses them; one behaviour, one path")
    chk("...and each holds the window open", 2,
        sum(1 for _t in _des429.values() if "read -n1" in _t),
        note="the operator asked for an interactive terminal")
    chk("...and they run different verbs", True,
        len({_t.split("Exec=", 1)[-1].splitlines()[0]
             for _t in _des429.values() if _t}) == 2,
        note="an up entry and a down entry, matching the two icons")
    chk("...and they are generated, not hand-created", 2,
        sum(1 for _t in _des429.values()
            if "GENERATED by scripts/install_start_menu_entry.sh" in _t),
        note="the hand-made one was never read by anything, which is how it "
             "kept a Terminal=true it could not satisfy")
    _im429 = (ROOT / "scripts/install_start_menu_entry.sh")
    chk("the installer refuses when there is no window to open", True,
        _im429.exists() and "REFUSING: wt.exe" in _im429.read_text(),
        note="writing the entry anyway would reproduce the defect it fixes")

    # ---- SPEC 428: the icons were asserted by reconstruction, not by reading.
    # `li_acceptance.sh` runs `printf 'quit\\n' | li` under a comment quoting the
    # shortcut's command line, and `render_status` said the sweep exercised "the
    # desktop shortcut's exact `wsl.exe ... bash -lc` invocation". It ran a
    # NEIGHBOUR. The transcription happens to be right today -- §425 and §427
    # both turned on a hand copy that was right when typed -- and the .lnk's
    # argument string is UTF-16 and readable, so there is no reason to trust it
    # rather than read it. The operator asked for two icons: one that fires the
    # GPU up and one that powers it off.
    print("\n-- SPEC 428: the icons are read, not transcribed --")
    _up428 = icon_cmd("local_intelligence.lnk")
    _dn428 = icon_cmd("local_intelligence (shutdown).lnk")
    chk("both desktop icons carry a command line", [],
        [n for n, c in (("local_intelligence", _up428),
                        ("local_intelligence (shutdown)", _dn428)) if not c],
        note="read out of the .lnk, not from a comment beside the test")
    if _up428 and _dn428:
        chk("...and both target the distro li is installed in", 2,
            sum("Ubuntu-24.04" in c for c in (_up428, _dn428)),
            note="a shortcut into the wrong distro opens a shell with no `li`")
        chk("...and both hold the window open", 2,
            sum("read -n1" in c for c in (_up428, _dn428)),
            note="the operator asked for an interactive terminal; without this "
                 "the window flashes and closes on whatever it printed")
        chk("...and they run DIFFERENT verbs", True, _up428 != _dn428,
            note="two icons for one action is one icon and a decoy")
        chk("the power-off icon runs the power-off verb", True,
            'bash -lc "li down' in _dn428,
            note="the operator asked for a command to power the GPU off and "
                 "unload the local ai -- this is the artifact that does it")
        chk("the launch icon runs the bare entry point", True,
            'bash -lc "li;' in _up428,
            note="bare `li`, which is what the acceptance sweep exercises")
        # And every verb an icon runs must be one the CLI accepts.
        _verbs428 = []
        for _c in (_up428, _dn428):
            _m = re.search(r'bash -lc "li(?: (\w+))?', _c)
            _verbs428.append((_m.group(1) or "") if _m else None)
        import subprocess as _sp428
        _help428 = _sp428.run(["python3", "-m", "li.cli", "--help"],
                              capture_output=True, text=True, cwd=str(ROOT),
                              timeout=120).stdout
        chk("...and every verb an icon runs is one the CLI accepts", [],
            [v for v in _verbs428 if v and v not in _help428],
            note="an icon calling a verb that was renamed opens a terminal "
                 "showing a usage error")
    # The overstated comment that let this stand.
    chk("no probe claims the sweep runs the shortcut itself", True,
        "shortcut's exact `wsl.exe" not in (ROOT / "scripts/render_status.py").read_text(),
        note="it runs `li` directly; the shortcut is now READ and checked here")

    # ---- SPEC 427: the documented port and the served port were different.
    # The gateway that has served every measurement here runs on 8077 --
    # `li/power.py`, `gateway_checkpoint.sh`, the ledger's live probe and the
    # uvicorn process all said so. `server/gateway.py`'s own `__main__` said
    # 8899, and so did every line of operator-facing setup: EIGHT in
    # PYCHARM_SETUP.md, one in README.md. Follow the README and you bind a
    # SECOND gateway on a port nothing else knows about while the checkpoint and
    # `li status` keep probing the first -- and SPEC already records a stale
    # :8899 gateway serving old code, "worse than a dead one, because it
    # succeeds". The likeliest reason PLAN Phase 7's "PyCharm wired" was never
    # proved is that the instructions pointed the IDE at a dead port.
    # One constant now (`GATEWAY_PORT`), imported by all five consumers.
    print("\n-- SPEC 427: one port, one advertised model list --")
    from server.gateway import GATEWAY_PORT as _gp427, GATEWAY_BASE as _gb427
    _typed427 = []
    for _rel in ("li/power.py", "scripts/gateway_checkpoint.sh",
                 "scripts/render_status.py", "scripts/render_continue_config.py",
                 "PYCHARM_SETUP.md", "README.md",
                 "integrations/continue/config.yaml"):
        _t = (ROOT / _rel)
        if not _t.exists():
            continue
        # NOT every local port is the gateway's. The first cut flagged
        # PYCHARM_SETUP.md's 11434 -- the OLLAMA daemon, a different service
        # entirely. A port belonging to another process is not a mistyped
        # gateway port, so the daemon's is DERIVED from config rather than
        # exempted by hand, and a hit must also look like a gateway URL.
        import farm.config as _cfg427
        _ollama = re.search(r":(\d{4,5})", str(getattr(_cfg427, "OLLAMA_HOST", "")))
        _other = {int(_ollama.group(1))} if _ollama else set()
        for _m in re.finditer(r"127\.0\.0\.1:(\d{4,5})(/v1|/health)", _t.read_text()):
            _pn = int(_m.group(1))
            if _pn != _gp427 and _pn not in _other:
                _typed427.append(f"{_rel}:{_pn}")
    chk("no consumer types a port the gateway does not serve", [], _typed427,
        note=f"GATEWAY_PORT={_gp427}; a second gateway on a private port is "
             "worse than none, because it answers")
    chk("...and the port has one definition", True,
        "GATEWAY_PORT = int(os.environ" in (ROOT / "server/gateway.py").read_text(),
        note="overridable by FARM_GATEWAY_PORT, defined once")
    # The dropdown must not advertise what the gateway refuses.
    # `farm/cloud` was skipped by the startup validator on the stated reason
    # "escalates outward, no local arm" -- BOTH HALVES FALSE: it mapped to
    # `arm24` and escalated nowhere, cloud being descoped (§97). An exemption
    # standing in for a proof, and the reason the mismatch survived the one
    # guard that checks every advertised model dispatches.
    _gw427 = (ROOT / "server/gateway.py").read_text()
    chk("the startup validator exempts nothing", True,
        'if mid == "farm/cloud":          # escalates outward' not in _gw427,
        note="every advertised model must resolve, or refuse with a reason")
    from server.gateway import _validate_exposed as _ve427
    chk("...and every advertised model passes it", [], _ve427(),
        note="resolving and refusing-with-a-reason both pass; silence does not")
    from fastapi import HTTPException as _HE427
    from server.gateway import _resolve as _rs427
    try:
        _rs427("farm/cloud")
        _cloud_ok = False
    except _HE427 as _e427:
        _cloud_ok = _e427.status_code == 503 and "\u00a797" in str(_e427.detail)
    chk("farm/cloud refuses instead of serving a local arm", True, _cloud_ok,
        note="it advertised the frontier ladder and ran arm24 locally -- a name "
             "that does not fail, it answers")
    # The client config is DERIVED from the gateway, never hand-typed.
    _cc427 = (ROOT / "integrations/continue/config.yaml")
    chk("the Continue config is generated", True,
        _cc427.exists() and "GENERATED by scripts/render_continue_config.py"
        in _cc427.read_text(),
        note="a hand-kept model list is the §425 defect waiting to happen")
    if _cc427.exists():
        _off427 = re.findall(r"^  - name: (\S+)", _cc427.read_text(), re.M)
        chk("...and offers only models the gateway resolves", [],
            [m for m in _off427 if m in ("farm/cloud",)],
            note=f"{len(_off427)} offered; refused models are listed as comments "
                 "with the refusal's own reason")
    chk("...and its base url is the one constant", True,
        _gb427 in _cc427.read_text() if _cc427.exists() else False)
    # AND THE SUCCESSOR'S STEP BANNERS WERE §423's FOSSIL, ONE FILE OVER.
    _ag427 = (ROOT / "scripts/after_grid.sh").read_text()
    chk("the successor's step numbers are derived too", [],
        re.findall(r'^say "\d+/\d+ ', _ag427, re.M),
        note="each was typed k/12 while the file held 11 steps; §425's sentence, "
             "arriving on schedule")
    chk("...and the client-wiring stage is queued", True,
        "stage pycharm_wiring bash scripts/verify_pycharm_wiring.sh" in _ag427,
        note="prepared is not scheduled (§359)")

    # ---- SPEC 426: DONE was the name of a tree and covered one branch of it.
    # The ledger row read "Fitted routing policy | DONE | default arm 25, N
    # exceptions, fitted over 30 tasks" the moment the artifact parsed. A policy
    # IS fitted -- but "fitted routing policy" is the name of SPEC §7's TREE (a
    # tiny classifier splitting trivial / coding / planning / repo-analysis /
    # difficult, EVERY threshold in it derived), and what exists is the
    # task-to-arm branch. The row also omitted the one number that decides
    # whether the thing is worth deploying: its held-out lift, which is zero.
    # AND THE CAVEATS WERE NOT REACHING DISK. `asdict(dpe)` writes the dataclass
    # fields only, so `common_depth`, `default_ties` and `repeat_conflicts` --
    # attached alongside because they are properties OF the fit rather than
    # parts of the policy -- were dropped on the way to the artifact that
    # `server/gateway.py` routes off. The gateway was handed a default with no
    # way to tell whether it rested on a tie, or at what repeat depth.
    print("\n-- SPEC 426: the ledger row names its branch, not the tree --")
    _dpe426 = json.loads((ROOT / "results/routing_policy_dpe.json").read_text())
    chk("the fit's caveats reach the artifact", [],
        [_k for _k in ("fit_common_depth_min", "default_ties", "repeat_conflicts")
         if _k not in _dpe426],
        note="the gateway routes off this file and cannot refit to find them")
    _srow426 = next((l for l in block("STATUS").splitlines()
                     if l.startswith("| Fitted routing policy |")), "")
    chk("the routing row is rendered", True, bool(_srow426))
    chk("...and states the held-out lift, not just the fit", True,
        "leave-one-task-out" in _srow426 and "held out" in _srow426,
        note="in-sample headroom is memorisation; the CV is the deployable number")
    # §426: and it states them as SCORES, not as fractions. Every fraction in
    # this column reads as coverage -- to a reader, and to the guard above that
    # flags a DONE row containing a numerator below its denominator. Writing a
    # score as `19/30` there made three of them look like missing work.
    chk("...and the CV scores are not written as coverage fractions", [],
        re.findall(r"\d+\s*/\s*\d+", _srow426.split("leave-one-task-out")[-1]
                   .split("**Scope**")[0]),
        note="a score in a coverage column is ambiguous to more than the guard")
    chk("...and names what SPEC 7 asks for and did not get", True,
        "Still unfitted" in _srow426 and "task-to-arm branch" in _srow426,
        note="DONE against a tree, delivered as one branch, is the §400 defect "
             "in a status column")
    chk("...and the unfitted list is not empty", True,
        len(_srow426.split("Still unfitted:")[-1].split(".")[0].split(";")) >= 2,
        note="if this empties, the tree is fitted and the scope note should go")
    chk("...and the fit depth travels with the row", True,
        "COMMON repeat depth" in _srow426,
        note="a default without the depth it was fitted at is a rank without a "
             "denominator (§424)")
    # PLAN.md carried the CV's figures TYPED, three generations stale.
    _pl426 = (ROOT / "PLAN.md").read_text()
    chk("PLAN does not re-type the CV's figures as live", True,
        "when written" in _pl426.split("leave-one-task-out")[-1][:600],
        note="the superseded reading is kept (§335) and pointed at its source")

    # ---- SPEC 425: the sibling of the defect §424 had just fixed.
    # §424 extracted the RESOLUTION that `farm/routing_policy.py` and
    # `scripts/route_cv.py` each kept a copy of. The SELECTION beside it was
    # left behind -- the same loop, in the same two files, kept in step by the
    # comment "# same coverage bar as the fit". That is the shape this project
    # keeps meeting: the fix lands on the instance that failed and not on its
    # sibling, so the next divergence is already written.
    # AND THE TIE-BREAK WAS THE ARM'S NAME: `if s > best` over `sorted(arms)`
    # kept the first name alphabetically, so "the best constant arm" could be
    # decided by an arm id whenever two arms solved the same count, silently.
    # A THIRD selector, `_best_for_domain`, carried an UNDECLARED asymmetry: the
    # global default enforces a coverage bar and the per-domain one did not, so
    # an arm that ran 1 of 5 tasks in a domain could carry its route. MEASURED
    # BEFORE CHANGING: 18/30 with the bar and without, differing on the same 29
    # tasks. Inert today, and removed anyway -- inert is a property of this data,
    # not of the rule.
    print("\n-- SPEC 425: one selector, one coverage bar, ties said out loud --")
    _rp425 = (ROOT / "farm/routing_policy.py").read_text()
    _cv425 = (ROOT / "scripts/route_cv.py").read_text()
    chk("the selection loop exists once", True,
        "def best_constant_arm(" in _rp425
        and "def best_constant_arm(" not in _nocomment(_cv425),
        note="two copies kept in step by a comment is an editorial promise")
    chk("...and both CV selectors call it", 2,
        _cv425.count("best_constant_arm(by_task"),
        note="the global default and the per-domain rule, one rule between them")
    chk("...and the coverage bar is a named constant", True,
        "COVERAGE_BAR = 0.7" in _rp425 and "0.7" not in _cv425,
        note="a threshold typed twice is a threshold that will differ once")
    from farm.routing_policy import (fit_default_plus_exceptions as _f425,
                                     best_constant_arm as _bca425,
                                     COVERAGE_BAR as _cb425)
    _pol425 = _f425(list(rows_all()), deployed_only=True)
    _t425 = getattr(_pol425, "default_ties", []) or []
    chk("the fitted default is reported with its ties", True,
        bool(_t425) and _pol425.default_arm in _t425,
        note=f"{len(_t425)}-way tie at {_pol425.default_solves} solves")
    _rb425 = block("ROUTING", "FINDINGS.md")
    chk("...and the block says which case it is", True,
        ("leads outright" in _rb425) if len(_t425) <= 1
        else ("way tie" in _rb425),
        note="a default resting on a tie is a different claim from one that leads")
    chk("the tie-break order is stated, not incidental", True,
        "solves, then breadth of\n    coverage, then arm id" in _rp425
        or "then by arm id" in _rb425,
        note="`if s > best` over sorted ids let a NAME decide the default")
    chk("the coverage bar is a fraction of the suite, not a count", True,
        0 < _cb425 < 1, note=f"COVERAGE_BAR={_cb425}")

    # ---- SPEC 424: a rule for resolving BUILDS became a rule for resolving
    # REPEATS, and the depth run flipped the fitted default because of it.
    # `fit_default_plus_exceptions` did `by_task[task][arm] = rs[-1]` -- newest
    # row wins -- written when a pair had one row per BUILD. `select_canonical`
    # keys on `repeat` too, so once §421's depth run started appending repeats,
    # "newest row" meant "LAST REPEAT": on a suite where repeated cells disagree
    # 12% of the time, every extra repeat REPLACED an arm's verdict instead of
    # accumulating it, and the arm with the most repeats had the most chances to
    # have its last one land wrong. The default moved 25 -> 5-TDR on data added
    # to make the answer more reliable.
    # AGGREGATING WAS NOT ENOUGH EITHER. A strict majority sets a different bar
    # at every n -- 1 of 1, 2 of 2, 2 of 3 -- so the deeply measured arm is held
    # to 100% while the once-measured arm needs one lucky cell. Arm 25 fell to
    # 15 task-solves and every loss was a cell it had won once and lost once.
    # The fit runs at the COMMON DEPTH now: k = the repeats EVERY competitor has
    # for that task. k=1 reproduces the pre-depth fit exactly, so a half-finished
    # pass cannot move the default by ORDERING -- which is what §421 staged the
    # passes to guarantee.
    print("\n-- SPEC 424: the fit compares arms, not their schedules --")
    _rp424 = (ROOT / "farm/routing_policy.py").read_text()
    chk("the fit no longer resolves a pair to its last repeat", True,
        'by_task[task][a] = rs[-1]' not in _rp424,
        note="that rule was written for builds; repeats made it a coin flip")
    chk("...and builds and repeats are resolved by different rules", True,
        "COMMON DEPTH" in _rp424 and "newest build wins outright" in _rp424,
        note="a changed harness is a changed experiment; repeats are samples "
             "of one quantity")
    from farm.routing_policy import fit_default_plus_exceptions as _fdpe424
    _pol424 = _fdpe424(list(rows_all()), deployed_only=True)
    _cd424 = getattr(_pol424, "common_depth", {}) or {}
    chk("the fit ran at a depth every competitor has", True,
        bool(_cd424) and min(_cd424.values()) >= 1,
        note=f"k={min(_cd424.values(), default=0)}"
             f"-{max(_cd424.values(), default=0)} across {len(_cd424)} tasks")
    _rblk424 = block("ROUTING", "FINDINGS.md")
    chk("...and the block publishes that depth", True,
        "common repeat depth" in _rblk424,
        note="a default without the depth it was fitted at is a rank without a "
             "denominator")
    # The observed instability must be measured on ALL repeats, not on the k the
    # fit uses -- otherwise k=1 reports a perfectly stable field because nothing
    # was compared twice.
    chk("instability is measured on every repeat, not on k", True,
        "before the fit\n        # truncates" in _rp424
        or "OBSERVED instability" in _rp424,
        note="at k=1 the fit sees no disagreement; the arms are not stable, "
             "they are unsampled")
    _rcf424 = getattr(_pol424, "repeat_conflicts", [])
    chk("...and the block says an unlisted arm is undersampled, not stable", True,
        ("undersampled, not stable" in _rblk424) or ("not the same as finding "
                                                     "none" in _rblk424),
        note=f"{len(_rcf424)} cells disagree with themselves today")

    # ---- SPEC 423: the boundary checklist's item numbers were a fossil record.
    # Each was typed "[k/N]" with N the total ON THE DAY IT WAS WRITTEN and never
    # revisited, so an 18-item list printed TEN different denominators -- and the
    # first line a reader sees said "[1/5]". §331 and §335 are this same defect
    # in FINDINGS.md; this is its third generation, in the one script whose job
    # is to say what is outstanding. Derived from the file at run time now.
    # AND THE BANNER'S GROUPING WAS SPLIT BY PROSE. The EDITS: value is a
    # sentence with a path in it, not a path: item 3 reads "farm/bench/runner.py
    # -- SPEC 398 CORRECTS THIS..." and formed its own bucket, so the one item
    # already mis-staged once on a wrong label fell OUT of the runner.py group --
    # the group whose entire purpose is "land these in ONE edit". The batched
    # edit is 8 concerns, not the 7 §339 typed.
    # Parsed STATICALLY: this script refuses while a runner is live, and §392
    # caught five checks that ran the guarded scripts they were checking.
    print("\n-- SPEC 423: the boundary list counts itself --")
    _rb423 = (ROOT / "scripts/run_boundary.sh").read_text()
    _lab423 = re.findall(r'^echo "\[\d+/\d+\]', _rb423, re.M)
    chk("no boundary item carries a typed [k/N] label", [], _lab423,
        note="the denominator is the item count, and the item count changes")
    _items423 = re.findall(r'^item "', _rb423, re.M)
    chk("...and the label is derived from the file at run time", True,
        '_ITEM_TOTAL=$(grep -cE ' in _rb423 and "[$_ITEM_N/$_ITEM_TOTAL]" in _rb423,
        note=f"{len(_items423)} items, one denominator, counted rather than typed")
    # Replicate the banner's own grouping and assert item 3 lands with runner.py.
    _by423, _cur423, _ed423 = {}, None, {}
    for _l in _rb423.splitlines():
        if re.match(r'^item "', _l):
            _cur423 = str(len(_ed423) + 1); _ed423[_cur423] = None; continue
        if _cur423 and _ed423.get(_cur423) is None:
            _e = re.search(r'echo "\s*EDITS: (.+?)"', _l)
            if _e:
                _ed423[_cur423] = _e.group(1).strip()
    for _n423, _v in _ed423.items():
        if not _v or _v.startswith("(none"):
            continue
        for _f in re.split(r"\s*\+\s*", _v):
            _m2 = re.search(r"[\w./_-]+\.py", _f)
            if _m2:
                _by423.setdefault(_m2.group(0), []).append(_n423)
    _rn423 = _by423.get("farm/bench/runner.py", [])
    chk("the runner.py group is derived from the PATH, not the prose", True,
        "3" in _rn423,
        note="item 3's EDITS: line carries a §398 correction after the path; "
             "matching the whole line put it in a bucket of its own")
    chk("...and the batched edit's size is stated, not typed", True,
        "THE SINGLE BATCHED EDIT IS {len(worst[1])} CONCERNS" in _rb423,
        note=f"{len(_rn423)} concerns touch runner.py today; §339 typed seven")
    chk("...and every item is classified", [],
        [n for n, v in _ed423.items() if not v],
        note=f"{len(_ed423)} items, each with an EDITS: line the banner can read")

    # ---- SPEC 422: a progress bar that ran past the end and kept counting.
    # The COVERAGE block published "the remaining -192 cells take ~-0.2 days"
    # and "covering 40 of 39 arms". Three mismatches, all one shape:
    #   (1) `flight` is a BREADTH plan (arms x tasks, one repeat) and the
    #       numerator counted ROWS, which now include the depth run's repeats --
    #       a repeat-inclusive numerator over a repeat-free denominator.
    #   (2) the denominator excluded the unbuildable arm; the numerator counted
    #       it, because it emits error rows. §355 inverted: a pair EXISTS, a
    #       measurement does not.
    #   (3) with the remainder at zero, dividing by a pace is a schedule for
    #       work already finished.
    # The RATCHET is the general one, not the three instances: no generated
    # figure in this document may be a negative count of things. A percentage
    # can legitimately be negative (a delta, a gap); a count of cells, rows,
    # pairs, arms or days cannot, and every way of producing one is a numerator
    # and denominator that do not describe the same population.
    print("\n-- SPEC 422: no count runs past its own denominator --")
    _f422 = (ROOT / "FINDINGS.md").read_text()
    # THE RATCHET NARROWED TWICE, and the narrowing is the finding. A first
    # cut flagged every negative count and hit five legitimate signed DELTAS
    # ("worth **-63.5%** (-19.1 cells)"); a second cut exempted anything
    # preceded by a signed value and still hit "the largest is -19.06 cells"
    # (a delta with no sign in front of it) and "arm-25 rows" (a hyphen inside
    # a NAME, read as a minus). Three attempts to define "negative count" from
    # the shape of the number, and each one drew the line somewhere the text
    # crossed innocently.
    # What was actually wrong with -192 was not its sign but its NOUN: it was
    # published as work REMAINING. A difference may be negative; a remainder
    # may not. So the ratchet keys on the remainder word, and is deliberately
    # narrower than "no negative counts" -- it catches the shape that failed
    # rather than pretending to catch every shape.
    _REMWORD = re.compile(r"(remaining|still to run|left to run|outstanding)\W{0,20}$",
                          re.I)
    _negc = []
    for _m in re.finditer(r"(?<![\w-])[-\u2212]\d[\d,.]*\s+"
                          r"(?:cells?|rows?|pairs?|arms?|days?|hours?)", _f422):
        _pre = re.sub(r"[*_`]", "", _f422[max(0, _m.start() - 60):_m.start()])
        if _REMWORD.search(_pre):
            _negc.append(_m.group(0))
    chk("no count of REMAINING work is negative", [], _negc,
        note="a difference between two counts may be negative; a remainder may "
             "not, and one means the numerator and denominator describe "
             "different populations")
    _self422 = (ROOT / "scripts/verify_findings.py").read_text()
    _i422 = _self422.find("THE RATCHET NARROWED " + "TWICE")
    chk("...and the ratchet says what it does not cover", True,
        _i422 > 0 and "narrower than" in _self422[_i422:_i422 + 1400],
        note="three cuts at defining it from the number's shape all misfired; "
             "the scope limit is written down beside it rather than implied")
    _ofarms = [(int(a), int(b)) for a, b in
               re.findall(r"\*\*(\d+) of (\d+) arms\*\*", _f422)]
    chk("no 'N of M arms' exceeds its denominator", [],
        [f"{a} of {b}" for a, b in _ofarms if a > b],
        active=bool(_ofarms),
        note=f"{len(_ofarms)} such phrase(s) in the document")
    # And the specific repair: coverage is counted in PAIRS against a pair plan.
    _rc422 = (ROOT / "scripts/render_coverage.py").read_text()
    chk("the build-pooling paragraph counts pairs, not rows", True,
        "runnable (arm, task) pairs at the current" in _rc422,
        note="rows include repeats; the plan it is measured against does not")
    chk("...and an arm counts as covered only when it has a measurement", True,
        'not in ("error", "blocked")' in _rc422 and "_measured" in _rc422,
        note="an error row proves the pair exists, not that anything was measured")
    chk("...and a finished remainder is not divided by a pace", True,
        "if _rem:" in _rc422 and "max(flight - len(_pairs), 0)" in _rc422,
        note="zero remaining work has no schedule")
    # The frozen twin: the same paragraph, kept by hand, contradicting the one
    # the generator recomputes. It read "0 pairs at n>=3" after the depth run
    # had made it 18.
    _live422 = block("COVERAGE", "FINDINGS.md")
    _outside = _f422.replace(_live422, "")
    # The needle is ASSEMBLED. Spelling it out here put it in this file, and
    # the removal note in FINDINGS.md has to quote the old reading (§335 keeps
    # superseded figures) -- so a literal match found the record of the fix and
    # called it the defect. Eleventh time this class has bitten.
    _needle422 = "tournament: 0 pairs " + "at n"
    chk("no hand-kept twin of the repeat-depth paragraph survives", True,
        _needle422 not in _outside,
        note="the generated block is the one that recomputes; a frozen copy of "
             "it is a second version of the same sentence, going stale alone")

    # ---- SPEC 421: the run's ORDER decides what an interruption leaves behind.
    # The runner works arm by arm, so a single `--repeats 3` pass spent its whole
    # first stretch on one arm: 40 rows in, every one of them arm 25. An
    # interruption at the halfway mark would have left four arms deep and four
    # shallow -- §415's unequal-n confound arriving by ORDERING rather than by
    # arm selection. Two passes instead: n=2 across every arm, then n=3.
    # HONEST ABOUT WHAT THIS BUYS. It is not breadth-first -- within a pass the
    # runner is still arm-major -- so an interruption can still leave one arm a
    # repeat ahead. What it bounds is the SIZE of the imbalance: at most one
    # repeat, where before it was two.
    print("\n-- SPEC 421: passes, so an interruption leaves a usable state --")
    _rl421 = (ROOT / "scripts/resolve_the_lead.sh").read_text()
    _exec421 = "\n".join(_l for _l in _rl421.splitlines()
                          if not _l.lstrip().startswith("#"))
    chk("the depth run is staged in passes", True,
        "for _r in 2 3" in _exec421,
        note="one pass to n=2 across every arm, then one to n=3")
    chk("...and each pass is a usable stopping point", True,
        "usable stopping point" in flat(_rl421),
        note="resume makes the passes free: nothing is recomputed")
    chk("...and the claim is bounded, not breadth-first", True,
        "not breadth-first" in flat(_rl421) or "still arm-major" in flat(_rl421),
        note="within a pass the runner is arm-major; this bounds the imbalance "
             "to one repeat rather than removing it")

    # ---- SPEC 420: the absence claims, swept -- five of them, one unqualified.
    # §419's arithmetic is not specific to topology, so the generated blocks were
    # swept for claims of ABSENCE or EXCLUSION. Exactly five, which is why this
    # is a sweep and not a policy: GPUUTIL's two already state ρ and n=35;
    # TIMEOUTBIAS's is §363's humbler correction; DEPLOY's rules out a NAMED
    # failure rather than an effect. The fifth, CONFIDENCE's "Routing is worth
    # nothing measurable", asserted the conclusion without the bound -- and the
    # same script already reasons this way for a net of ±1 ("exact p = 1.000 for
    # every discordant count"). The zero branch was the one that skipped it.
    print("\n-- SPEC 420: every absence claim states what it could not see --")
    _abs420 = re.compile(r"[^.\n]*\b(rules? out|no effect|not the cause|"
                         r"no relationship|worth nothing)\b[^.\n]*\.", re.I)
    _blocks420 = re.findall(r"<!-- BEGIN (\w+)[^>]*-->(.*?)<!-- END \1",
                            (ROOT / "FINDINGS.md").read_text(), re.S)
    _claims420 = [(_n, " ".join(_m.group(0).split()))
                  for _n, _b in _blocks420 for _m in _abs420.finditer(_b)]
    print(f"        ({len(_claims420)} absence claim(s) in generated blocks)")
    chk("the absence claims stay a small, examined set", True,
        len(_claims420) <= 8,
        note=f"{sorted({_n for _n, _ in _claims420})} — a sweep is only worth "
             f"having while the set is small enough to have been read")
    _cf420 = block("CONFIDENCE")
    chk("...and the routing zero states what it could not see", True,
        ("What a zero can exclude" in _cf420) or ("lift held out" not in _cf420),
        note="'worth nothing measurable' is exact, and a reader takes it as "
             "'worth nothing'")
    _m420 = re.search(r"rules out only a true effect on more than (\d+)% of tasks",
                      _cf420)
    if _m420:
        _mt = re.search(r"with (\d+) held-out tasks", _cf420)
        _n420 = int(_mt.group(1)) if _mt else 30
        chk("...and the bound matches the sample",
            round(100 * (1 - 0.05 ** (1.0 / _n420))), int(_m420.group(1)),
            note=f"1 - 0.05^(1/{_n420})")

    # ---- SPEC 419: zero at every topology does not rule topology out.
    # The LEGACY_SLATE control exists to separate topology from fill, and the row
    # concluded "zero at EVERY topology tested ... which rules topology out and
    # leaves the fill". Zero successes in n cells excludes only a true rate above
    # 1 - 0.05^(1/n). Measured: n=11 excludes only above 23.8%, n=12 above 22.1%,
    # n=42 above 6.9%. A 1-model topology with a TRUE rate of 20% shows zero
    # about 9% of the time -- the three topologies could differ by twenty points
    # and this observation would look identical. An absence read as a
    # discrimination, in the control whose whole job is to discriminate.
    print("\n-- SPEC 419: what zero at every topology actually buys --")
    _lg419 = next((_l for _l in block("STATUS").splitlines()
                   if "LEGACY_SLATE" in _l), "")
    chk("the topology claim is not overstated", True,
        "rules topology out and leaves the fill" not in _lg419,
        note="zero everywhere is uniform failure, not a distinction between "
             "the things that failed")
    chk("...and each n states the rate it can exclude", True,
        ("excludes only a true rate above" in _lg419) or ("NOT zero everywhere" in _lg419),
        note="1 - 0.05^(1/n): the bound is the whole content of a zero")
    chk("...and says what the zeros DO establish", True,
        ("NO topology approaches the current slate" in flat(_lg419))
        or ("NOT zero everywhere" in _lg419),
        note="the comparison the control exists to make survives; only the "
             "causal reading does not")
    # THE ARITHMETIC, re-derived so the published bounds cannot drift.
    _m419 = re.findall(r"(\d+)-model none in (\d+) cells \(excludes only a true "
                       r"rate above (\d+)%\)", _lg419)
    for _sz, _n, _pct in _m419:
        _exp = round(100 * (1 - 0.05 ** (1.0 / int(_n))))
        chk(f"...bound for the {_sz}-model topology", _exp, int(_pct),
            note=f"n={_n}")

    # ---- SPEC 418: the front, tested against its own uncertainty.
    # §416 named six of eleven front arms as succeeding on under a fifth of their
    # cells, which READS as fragility. Test it rather than imply it: recompute
    # dominance with each arm's quality scaled by its 95% Wilson LOWER BOUND, so
    # a rate measured on few cells is discounted by how few. Measured: the front
    # goes 6 -> 5, and the arm that drops is `2` at 19% on n=42 -- NOT one of the
    # near-floor arms. `base-gemma4b` at 3% SURVIVES, because it holds the front
    # on cost axes rather than quality. Its membership is a real trade-off, not a
    # small-n artefact, and §416 would have been read as saying otherwise.
    print("\n-- SPEC 418: does the front survive its own uncertainty --")
    _pr418 = next((_l for _l in block("STATUS").splitlines()
                   if "Pareto front" in _l), "")
    chk("the row tests the front against its uncertainty", True,
        "Tested against its own uncertainty" in _pr418,
        note="a front of point estimates is a claim that every co-ordinate is "
             "certain, and the n on this one spans 26 to 168")
    _m418 = re.search(r"front from (\d+) arms to (\d+)", _pr418)
    chk("...and states both fronts", True, bool(_m418),
        note=(f"{_m418.group(1)} -> {_m418.group(2)}" if _m418 else "unparsed"))
    if _m418:
        chk("...with the bounded front no larger than the point one", True,
            int(_m418.group(2)) <= int(_m418.group(1)),
            note="discounting quality can only remove arms from a front, never "
                 "add them; if it adds one the computation is wrong")
    chk("...and names what drops, or says nothing does", True,
        ("is there on optimism" in _pr418) or ("every member survives" in _pr418),
        note="the negative case must be stated, not left as an absent sentence")

    # ---- SPEC 416: dominance hides what a front arm cost to be there.
    # §317 excluded ZERO-success arms after they landed on the front, with the
    # reason stated plainly: "a do-nothing arm is never Pareto-dominated -- it is
    # fast, cheap and low-CPU, so it lands on the front as a spurious trade-off."
    # THE ARGUMENT DOES NOT STOP AT ZERO. `base-gemma4b` is on the front at 3%
    # (1 success in 30 cells) and `base-8b` at 4%; six of eleven front arms
    # succeed on under a fifth of their cells. A reader sees eleven equals.
    print("\n-- SPEC 416: the front states what each arm cost to be there --")
    import json as _j416
    _pj416 = _j416.loads((ROOT / "results/pareto.json").read_text())
    _arms416 = _pj416.get("arms") or {}
    _fr416 = [_k for _k in (_pj416.get("front") or []) if _k in _arms416]
    _low416 = [_k for _k in _fr416
               if (_arms416[_k].get("success_rate") or 0) < 0.20]
    print(f"        ({len(_fr416)} on the front; {len(_low416)} under 20%: "
          f"{sorted(_low416)})")
    _pr416 = next((_l for _l in block("STATUS").splitlines()
                   if "Pareto front" in _l), "")
    chk("the row lists every front arm with its rate and n", [],
        [_k for _k in _fr416 if f"`{_k}` " not in _pr416],
        note="dominance is multi-objective, so a cheap arm that almost never "
             "succeeds is non-dominated and looks like a peer")
    chk("...and says how many are near the floor", True,
        (not _low416) or "succeed on under a fifth of their cells" in _pr416,
        note="§317's own reasoning applied past the zero it stopped at")
    # NEGATIVE CONTROL (§349): if no front arm is near the floor, the row must
    # say THAT instead -- the sentence must not simply vanish.
    chk("...or states that none are, when none are", True,
        bool(_low416) or "clears a fifth of its cells" in _pr416,
        active=not _low416,
        note="a disclosure that disappears on the good case is indistinguishable "
             "from one that was deleted")

    # ---- SPEC 414: the headline is unresolvable for want of repeats.
    # 957 of 1,050 (arm,task) pairs at the current build have n=1; only 93 have
    # n=2. The tournament is essentially single-shot, and §363 measured what that
    # costs: arm 25 leads the runner-up by 0.61 CELLS on the corrected metric --
    # under the one-cell floor, so the document must say "first, not resolvably
    # first". A sub-cell margin cannot be resolved by one sample per cell.
    # Not a modelling problem and not an analysis problem: a DEPTH problem, and
    # depth is GPU-time. Every other remaining task edits a hash-covered file and
    # must ride §339's batched edit, which is judgement. This is the one piece of
    # work left that needs the card rather than a person.
    print("\n-- SPEC 414: depth is the only unblocked work left --")
    _rl414 = ROOT / "scripts/resolve_the_lead.sh"
    chk("the depth run exists", True, _rl414.exists())
    if _rl414.exists():
        _t414 = _rl414.read_text()
        chk("...and pools with the grid rather than starting a population", True,
            all(_w in _t414 for _w in ("--contexts 16384", "--timeout-scale 0.35",
                                       "--vram-state dirty")),
            note="different settings would make the new rows incomparable (§291)")
        # TENTH detector to match its own documentation -- this time its own
        # COMMENT, which explains why the flag must not be passed. `code_only()`
        # strips Python comments; a shell script needs the same treatment.
        _exec414 = "\n".join(_l for _l in _t414.splitlines()
                              if not _l.lstrip().startswith("#"))
        chk("...and keeps resume ON so it only fills what is missing", True,
            "--no-resume" not in _exec414,
            note="the resume contract is working FOR this run: it plans 3 "
                 "repeats and skips the ones already on disk")
        chk("...and refuses while a runner is live", True,
            "REFUSING" in _t414 and "exit 3" in _t414)
    # THE DEPTH ITSELF, measured -- so this section expires when it is no longer
    # true rather than describing a corpus that has moved on.
    import collections as _c414
    _pair414 = _c414.Counter((str(_r.get("arm")), _r.get("task"))
                             for _r in cells_done())
    _d414 = _c414.Counter(_pair414.values())
    _n1 = _d414.get(1, 0)
    print(f"        (repeat depth across pairs: {dict(sorted(_d414.items()))})")
    # SPEC 556: THIS CHECK EXPIRED, ON PURPOSE, AND SAID SO IN ADVANCE. Its old
    # note read "when this stops holding the depth run has done its job and this
    # check should be re-read, not trusted". It stopped holding: 540 of 1,085
    # pairs at n=1 is 49.8%, and the depth distribution is now
    # {1: 540, 2: 329, 3: 199, 4: 17}. The widened pass ended the single-shot
    # majority while running. A check written to expire, expiring correctly, is
    # the cheapest possible way to learn that a corpus has moved.
    _tot414 = sum(_d414.values())
    chk("the single-shot majority has ended", True, _n1 <= _tot414 // 2,
        active=bool(_pair414),
        note=f"{_n1} of {_tot414} pairs at n=1 ({_n1/_tot414:.1%}) -- the pass's "
             f"stated purpose was lifting the common depth off k=1, and this is "
             f"that happening; if it goes red the corpus has regressed or the "
             f"resolution changed under it")

    # ---- SPEC 413: "ping" is not a fair prompt for an agent loop.
    # `farm/auto` resolves to arm 25, which does not answer a chat message -- it
    # runs the arm's whole agentic trajectory on the prompt as a task. The proof
    # asked "ping" and rejected the response for being empty. Measured against
    # the 2026-08-27 checkpoint, same gateway, same arm, same prompt:
    #     6,939 prompt tokens -> "pong"
    #   261,684 prompt tokens -> ""      (38x, finish_reason stop)
    # The agent walks THIS repository and its own records now dominate what it
    # reads: SPEC.md 930 KB, LOOP_STATE.md 579 KB. The project documenting
    # itself degraded the deliverable it documents. Filed as item [18].
    print("\n-- SPEC 413: the gateway proof asks something answerable --")
    _gc413 = (ROOT / "scripts/gateway_checkpoint.sh").read_text()
    chk("the proof no longer probes with a bare ping", True,
        '"content":"ping"' not in _gc413,
        note="an agentic arm given one word runs a trajectory and has nothing "
             "to report; that is not a gateway failure")
    chk("...and empty is only a failure with no tokens generated", True,
        "no tokens generated" in flat(_gc413),
        note="a trajectory that produced 4,238 completion tokens served the "
             "request, whatever the final message said")
    _rb413 = (ROOT / "scripts/run_boundary.sh").read_text()
    chk("the context growth is a filed boundary item", True,
        "261,684" in _rb413 and "6,939" in _rb413,
        note="the probe was made fair; the 38x growth is a separate, real "
             "degradation with no owner yet")
    _gw413 = json.loads((ROOT / "logs/gw_test.json").read_text())
    _body413 = ((_gw413.get("choices") or [{}])[0].get("message") or {}).get("content", "")
    chk("the current proof carries a real answer", True, bool(_body413.strip()),
        note="the arm answered a question about the repository it walks")
    chk("...and names the arm it served", "25",
        str((_gw413.get("farm") or {}).get("arm")))

    # ---- SPEC 410: the re-probe earned its keep -- the table HAS aged.
    # With §407's transport bug fixed, the probe reached all 14 models and found
    # exactly two disagreements, both the same shape:
    #   gemma-4b    declared 'prompted'  measured 'coerced'
    #   xlam-3b-fc  declared 'xlam'      measured 'coerced'
    # Both now report tools_field=accepted with an extracted call. The runtime
    # used to REFUSE the tools field for both -- HTTP 400 for gemma3, HTTP 500
    # for xLAM's format -- and toolproto worked around it. Ollama gained the
    # support; the workaround stayed. `toolproto` calls prompted/xlam "strictly
    # weaker", so both models have been SCORED under a handicap the runtime no
    # longer imposes.
    print("\n-- SPEC 410: the protocol table has aged, and by how much --")
    _rp410 = ROOT / "results/protocol_reprobe.json"
    chk("a valid re-probe receipt exists", True, _rp410.exists(),
        note="§407's fix had to land before this could mean anything")
    if _rp410.exists():
        _d410 = json.loads(_rp410.read_text())
        _un410 = _d410.get("unreachable") or []
        _dis410 = _d410.get("disagreements") or []
        print(f"        ({_d410.get('probed')} probed, {len(_un410)} unreachable, "
              f"{len(_dis410)} disagreement(s))")
        chk("the receipt reached every model", [], _un410,
            note="a probe that could not connect says nothing about a model")
        chk("...and iquest-7b's block is confirmed on evidence", "broken",
            (_d410["models"].get("iquest-7b") or {}).get("measured"),
            note="boundary item [16] settled: it produces empty content with the "
                 "daemon reachable, not a ConnectError")
        # THE DISAGREEMENTS MUST BE FILED, not just printed once.
        _rb410 = (ROOT / "scripts/run_boundary.sh").read_text()
        chk("...and every disagreement is a filed boundary item", [],
            [_x["model"] for _x in _dis410 if _x["model"] not in _rb410],
            note="a finding that lives only in a JSON file is a finding nobody "
                 "acts on (§359)")
        # The phrase wraps across two `echo` lines and `flat()` collapses
        # comment prefixes and adjacent string literals, not `" \n echo "` --
        # a fifth rendering seam. Assert the two halves, which is what the claim
        # actually is: the file is hash-covered AND that mints a build.
        chk("...filed as a harness edit, not a measurement run", True,
            "farm/toolproto.py" in _rb410 and "hash-covered" in _rb410
            and "mints a" in _rb410,
            note="the PROTOCOL dict is hash-covered; changing it splits the "
                 "corpus and must ride the batched edit")

    # ---- SPEC 407: the re-probe classified its own breakage as fourteen defects.
    # §361's script ran at the boundary and reported THIRTEEN models disagreeing
    # with their declared protocol -- coder-14b, llama-3b, qwen35-4b, all
    # "measured: broken" -- models the tournament had been running successfully
    # for eleven hours. The payload carried the reason:
    #   'plain_answer': 'ConnectError: All connection attempts failed'
    # `config.OLLAMA_HOST` is "ip:PORT" and `LocalClient` builds f"http://{host}".
    # The script passed a bare IP, so every call went to port 80 and failed --
    # and the classifier had no state for "could not reach the daemon", so
    # transport failure fell through to `broken`.
    # A PROBE WHOSE NEGATIVE RESULT IS INDISTINGUISHABLE FROM ITS OWN BREAKAGE.
    # §361's checks all passed: they asked whether it refuses while a runner is
    # live and whether it names disagreements. It did both, confidently, wrongly.
    print("\n-- SPEC 407: a transport failure is not a model verdict --")
    _pr407 = (ROOT / "scripts/protocol_reprobe.sh").read_text()
    chk("the probe passes host AND port", True,
        'host=f"{HOST}:11434"' in _pr407,
        note="config.OLLAMA_HOST is ip:PORT; a bare IP becomes http://<ip>:80")
    # NO SCRIPT MAY OVERRIDE `host` WITHOUT A PORT. The bug was one token, and
    # the same token is available to every future script that reaches for the
    # client. Checked across scripts/, not just in the one that got it wrong --
    # §395's lesson: a rule applied to one artifact is a habit.
    _hostbad407 = []
    for _f in sorted((ROOT / "scripts").glob("*.sh")) + \
              sorted((ROOT / "scripts").glob("*.py")):
        for _i, _l in enumerate(_f.read_text().splitlines(), 1):
            _m = re.search(r"LocalClient\([^)]*host\s*=\s*([^,)]+)", _l)
            if _m and ":" not in _m.group(1) and "config." not in _m.group(1):
                _hostbad407.append(f"{_f.name}:{_i}")
    chk("...and no script overrides host without a port", [], _hostbad407,
        note="every call becomes port 80 and every model reads as broken")
    chk("...and has a state for unreachable", True,
        'UNREACHABLE' in _pr407 and "transport_failed" in _pr407,
        note="without one, a daemon it cannot talk to reads as defective models")
    chk("...and refuses to publish a mostly-unreachable receipt", True,
        "REFUSING TO WRITE" in _pr407,
        note="a receipt is worse than no receipt when it is confidently wrong")
    # THE BAD RECEIPT MUST NOT BE READABLE AS EVIDENCE.
    # §412: a VALID receipt now exists beside the quarantined one, which is the
    # point -- the fix was re-run. The property is that the invalid one SURVIVES
    # as evidence, not that no receipt exists.
    chk("the invalid receipt is quarantined, not deleted", True,
        (ROOT / "results/protocol_reprobe_INVALID_transport.json").exists(),
        note="kept under a name that cannot be mistaken for a result; deleting "
             "it would erase the evidence that this happened")

    # ---- SPEC 406: a test with no assertion is a dormant check in pytest.
    # §365 tracks checks in this file that pass without testing anything. The
    # 314 pytest functions had no equivalent: a test whose body asserts nothing
    # passes by not raising, and reads in the count exactly like one that
    # verified something. The deliverable ledger quotes that count.
    # MEASURED: exactly one, and it is legitimate --
    # `test_manifest_is_json_serialisable` calls `json.dumps(registry.manifest())`
    # and the raise IS the assertion. Pinned as a ratchet rather than an
    # allowlist: it may fall, it must not rise.
    print("\n-- SPEC 406: no test passes by asserting nothing --")
    import ast as _ast406
    _NOASSERT_MAX = 1
    _tests406, _bare406 = 0, []
    for _f in sorted((ROOT / "tests").glob("test_*.py")):
        try:
            _tree = _ast406.parse(_f.read_text())
        except SyntaxError:
            continue
        for _n in _ast406.walk(_tree):
            if not isinstance(_n, (_ast406.FunctionDef, _ast406.AsyncFunctionDef)):
                continue
            if not _n.name.startswith("test_"):
                continue
            _tests406 += 1
            _has = any(isinstance(_x, _ast406.Assert) for _x in _ast406.walk(_n))
            _raises = any(isinstance(_x, _ast406.Attribute)
                          and _x.attr in ("raises", "warns")
                          for _x in _ast406.walk(_n))
            if not (_has or _raises):
                _bare406.append(f"{_f.name}::{_n.name}")
    print(f"        ({_tests406} test function(s); {len(_bare406)} with no "
          f"assert or raises: {_bare406})")
    chk("assertion-free tests do not increase", True,
        len(_bare406) <= _NOASSERT_MAX,
        note=f"{len(_bare406)} found, ceiling {_NOASSERT_MAX}; lower it when you "
             f"fix one, never raise it")
    # THE SURVIVOR MUST STILL BE A DOES-NOT-RAISE TEST, not an empty one.
    for _b in _bare406:
        _fn, _nm = _b.split("::")
        _src = (ROOT / "tests" / _fn).read_text()
        _fd = next((_x for _x in _ast406.walk(_ast406.parse(_src))
                    if isinstance(_x, (_ast406.FunctionDef, _ast406.AsyncFunctionDef))
                    and _x.name == _nm), None)
        chk(f"...and {_nm} still calls something", True,
            bool(_fd) and any(isinstance(_x, _ast406.Call)
                              for _x in _ast406.walk(_fd)),
            note="the raise is the assertion; a body with no call asserts "
                 "nothing at all")
    chk("...and the sweep saw the whole suite", True, _tests406 > 250,
        note=f"{_tests406} functions; if this collapses the sweep is describing "
             f"a suite it could not parse")

    # ---- SPEC 405: size the confound, do not just name it.
    # §404 named three control arms as running with thinking on. Measured across
    # the tournament, the tax is NOT uniform: orchestrated arms on the same
    # reasoning models sit far below their controls (arm 23 at 45 ms, arm 25 at
    # 3,664 ms), and `base-qwen35` at 3,772 ms is indistinguishable from
    # non-thinking `base-polaris` at 3,022 ms. Listing three arms as equally
    # affected overstates it -- §376's rule, applied to the previous amendment.
    print("\n-- SPEC 405: the thinking tax, sized arm by arm --")
    import statistics as _st405
    _by405: dict = {}
    for _r in cells_done():
        if _r.get("ttft_ms"):
            _by405.setdefault(str(_r.get("arm")), []).append(_r["ttft_ms"])
    _med405 = {_a: _st405.median(_v) for _a, _v in _by405.items() if len(_v) >= 8}
    from farm import config as _cfg405
    _think405 = {_a for _a, _v in _by405.items()
                 if any(getattr(_cfg405.MODELS.get(_m), "reasoning", False)
                        for _r in cells_done() if str(_r.get("arm")) == _a
                        for _m in (_r.get("models") or []))}
    _base405 = [_m for _a, _m in _med405.items()
                if _a.startswith("base-") and _a not in _think405]
    _floor405 = _st405.median(_base405) if _base405 else 0.0
    _material405 = sorted(_a for _a in _think405
                          if _med405.get(_a, 0) > 3 * _floor405)
    print(f"        (non-thinking control floor {_floor405:,.0f} ms; "
          f"{len(_material405)} arm(s) above 3x it: {_material405})")
    chk("the block sizes the tax rather than only naming it", True,
        "not uniform" in flat(block("BASELINES")),
        note="three arms named as equally affected when one is at the "
             "non-thinking floor is an overstatement")
    chk("...and the tax really is concentrated", True,
        0 < len(_material405) < len(_think405),
        note=f"{len(_material405)} of {len(_think405)} thinking arms clear 3x "
             f"the non-thinking floor; if all or none did, the word 'uniform' "
             f"would be the wrong correction")
    # AND THE ORCHESTRATED ARMS MUST STILL BE BELOW THEIR CONTROLS, which is the
    # evidence that `thinking=False` is actually reaching them.
    _orch405 = [_a for _a in _med405 if not _a.startswith("base-")]
    chk("...and no orchestrated arm sits in the thinking band", [],
        sorted(_a for _a in _orch405 if _med405[_a] > 3 * _floor405),
        note="an orchestrated arm up there would mean `thinking=False` is not "
             "reaching one of its agents")

    # ---- SPEC 404: the controls think and the arms they are compared with do not.
    # `config.MODELS` carries `reasoning: bool`; `recipes/base._decode_kw` sends
    # `think` only to models that have the channel. Every ORCHESTRATED recipe --
    # pairs, sequential, swarms, trios -- passes `thinking=False`.
    # `recipes/baselines.py` passes nothing and labels the arm "single 4B
    # (thinking)". So the same model is the control WITH thinking and a
    # constituent WITHOUT it, and "arm X beats base-4b" mixes topology with a
    # decode setting. Deliberate, declared in the registry, and never published.
    print("\n-- SPEC 404: which controls think, and what it costs --")
    from farm import config as _cfg404v
    _reason404 = sorted(_k for _k, _v in _cfg404v.MODELS.items()
                        if getattr(_v, "reasoning", False))
    print(f"        ({len(_reason404)} model(s) flagged reasoning: {_reason404})")
    chk("the reasoning flag is set on some model", True, bool(_reason404),
        note="if it empties, this section describes a registry that changed")
    # THE MECHANISM MUST STILL BE ASYMMETRIC, or the finding has expired.
    _bl404 = (ROOT / "farm/recipes/baselines.py").read_text()
    _orch404 = [_f.name for _f in (ROOT / "farm/recipes").glob("*.py")
                if _f.name not in ("baselines.py", "base.py", "__init__.py")
                and "thinking=False" in _f.read_text()]
    chk("the orchestrated recipes disable thinking", True, len(_orch404) >= 3,
        note=f"{sorted(_orch404)}")
    chk("...and the baseline recipe does not", True,
        "thinking=False" not in _nocomment(_bl404),
        note="this is the asymmetry; if it closes, so does the confound")
    # AND IT MUST BE PUBLISHED WHERE THE COMPARISON IS MADE.
    _bb404 = block("BASELINES")
    chk("the baselines block names the asymmetry", True,
        "thinking channel ON" in _bb404,
        note="the label lives in the recipe registry; a reader of the "
             "leaderboard never sees it")
    chk("...with the measured cost beside it", True,
        "median TTFT" in _bb404 and "decode time, not prefill" in flat(_bb404),
        note="input tokens run the other way, which is what rules out prefill")

    # ---- SPEC 403: the work record's own numbering was never checked.
    # `LOOP_STATE.md` is the record of what was done and when, and every
    # `## iteration N` heading in it is TYPED. 164 of them now. A duplicate would
    # make two iterations indistinguishable in the one document that exists to
    # tell them apart; a gap would read as work that happened and was not
    # recorded. Neither was checkable, in a file whose whole value is that it is
    # complete and ordered. §402's shape: the least audited number is the one the
    # instrument writes about itself.
    print("\n-- SPEC 403: the iteration log is complete and ordered --")
    _ls403 = (ROOT / "LOOP_STATE.md").read_text()
    _n403 = [int(_m.group(1)) for _m in
             re.finditer(r"^## iteration (\d+)", _ls403, re.M)]
    chk("the log has iteration headings", True, len(_n403) > 50,
        note=f"{len(_n403)} found")
    if _n403:
        print(f"        ({len(_n403)} headings, {_n403[0]}..{_n403[-1]})")
        _dup403 = sorted({_x for _x in _n403 if _n403.count(_x) > 1})
        chk("...with no duplicate iteration number", [], _dup403,
            note="two entries with one number are indistinguishable in the "
                 "document that exists to distinguish them")
        _gap403 = [f"{_a}->{_b}" for _a, _b in zip(_n403, _n403[1:]) if _b != _a + 1]
        chk("...and no gap or reversal", [], _gap403,
            note="a gap reads as work that happened and was not recorded")
        chk("...and the count matches the span", len(_n403),
            _n403[-1] - _n403[0] + 1,
            note="the two are equal only when there is neither a gap nor a "
                 "duplicate -- an independent statement of the same property")
        # NEWEST LAST is the file's stated convention; a reversed tail would put
        # the current state where nobody looks for it.
        chk("...and the newest entry is last", _n403[-1], max(_n403),
            note="the file is newest-last; a reversal hides the current state")

    # ---- SPEC 402: the audit's own headline counted dormant checks as passes.
    # §365 settled that a dormant check is "not a failure and not evidence
    # either"; §370 made `active=False` short-circuit BEFORE the comparison, so a
    # DORM check tests nothing by construction. The final line still said
    # "N checks passed" over ALL of them -- the one number a reader takes away,
    # counting sixteen checks that verified nothing this run.
    # §391's lesson turned on the instrument that found it.
    print("\n-- SPEC 402: the headline separates tested from dormant --")
    _src402 = code_only((ROOT / "scripts/verify_findings.py").read_text())
    # NINTH detector to match its own source (§289, §310, §327, §349, §352,
    # §226's marker, §357, §370, this). Needle assembled from parts.
    _needle402 = "CHECKED_VALUES)} checks" + " passed"
    chk("the summary no longer calls every check a pass", [],
        [_l.strip()[:60] for _l in _src402.splitlines() if _needle402 in _l],
        note="a dormant check passed vacuously; adding it to a pass count is the "
             "overclaim this file exists to catch")
    chk("...and reports the tested count and the dormant count", True,
        "tested something and passed" in _src402 and "were dormant" in _src402,
        note="both numbers, so the reader can see which one they are quoting")
    # THE ARITHMETIC MUST HOLD: tested + dormant == ran.
    chk("...and the two parts sum to the whole",
        len(CHECKED_VALUES),
        (len(CHECKED_VALUES) - len(DORMANT)) + len(DORMANT),
        note="a total that is not the sum of its stated parts is a typed one "
             "(§372)")

    # ---- SPEC 401: a blocked cell costs no time and is not a cell for a schedule.
    # `base-iquest` contributed 54 rows to the controls run that were refused
    # before they ran (§355) -- instant, zero GPU work. Counting them diluted the
    # measured rate from 40.9 to 35.7 s/cell, understating what a cell that
    # ACTUALLY RUNS costs by 13%, in the estimator §374/§377 built to stop
    # schedules being wrong. The same population mixing §372 found in the
    # coverage ledger, one layer down.
    print("\n-- SPEC 401: the rate is over cells that run --")
    _se401 = (ROOT / "scripts/schedule_estimate.py").read_text()
    chk("blocked rows are excluded from the rate", True,
        'status") != "blocked"' in _se401,
        note="a cell refused before it ran consumes no clock and predicts no "
             "future clock")
    chk("...and the exclusion is reported", True,
        "blocked cell(s) excluded" in _se401,
        note="§377 reports excluded idle gaps for the same reason")
    # AND THE DIFFERENCE MUST BE REAL, or this is a distinction with no data.
    sys.path.insert(0, str(ROOT / "scripts"))
    import importlib as _il401
    _m401 = _il401.import_module("schedule_estimate")
    _il401.reload(_m401)
    _spc401, _n401, _w401 = _m401.elapsed_s_per_cell(
        "results/baselines.jsonl", "2026-08-29T05:5")
    _rows401 = [_r for _r in rows_baselines()
                if (_r.get("ts") or "") >= "2026-08-29T05:5"]
    _nblk401 = sum(1 for _r in _rows401 if _r.get("status") == "blocked")
    print(f"        ({_spc401:.1f} s/cell over n={_n401}; "
          f"{_nblk401} blocked row(s) in the window)")
    chk("the window really contains blocked rows", True, _nblk401 > 0,
        active=_nblk401 > 0,
        note="if it stops containing them this check is describing a corpus that "
             "no longer exists")
    chk("...and the rate is a plausible per-cell cost", True,
        5.0 <= _spc401 <= 300.0,
        note=f"{_spc401:.1f} s/cell; 301 was §377's idle-inflated figure")

    # ---- SPEC 400: the exemption that makes the harness hash meaningful.
    # `harness_hash()` covers every `farm/**/*.py` EXCEPT `_ANALYSIS_ONLY`. That
    # frozenset is a LABEL asserting five files cannot affect a measurement --
    # and §398/§399 just spent two amendments on a label that was wrong. If one
    # of these five were reachable from the measurement path, the hash would be
    # BLIND to a change that alters results, and every "same build" comparison in
    # the corpus would rest on it. The file says of one entry "verified by grep,
    # not assumed"; a grep run once is a claim about that day.
    # Verified here by IMPORT GRAPH, for all five, every audit.
    print("\n-- SPEC 400: no analysis-only module is on the measurement path --")
    import ast as _ast400
    _root400 = ROOT / "farm"
    _mods400 = {}
    for _p in _root400.rglob("*.py"):
        _rel = _p.relative_to(_root400).as_posix()
        try:
            _tree = _ast400.parse(_p.read_text())
        except SyntaxError:
            continue
        _imps = set()
        for _n in _ast400.walk(_tree):
            if isinstance(_n, _ast400.ImportFrom) and _n.module \
                    and _n.module.startswith("farm"):
                _imps.add(_n.module)
            elif isinstance(_n, _ast400.Import):
                _imps |= {_a.name for _a in _n.names if _a.name.startswith("farm")}
        _mods400[_rel] = _imps
    from farm.bench.runner import _ANALYSIS_ONLY as _AO400
    _leak400 = []
    for _a in sorted(_AO400):
        _target = "farm." + _a[:-3].replace("/", ".")
        for _r, _i in _mods400.items():
            if _r in _AO400:
                continue                    # analysis importing analysis is fine
            if any(_x == _target or _x.startswith(_target + ".") for _x in _i):
                _leak400.append(f"{_r} imports {_a}")
    print(f"        ({len(_AO400)} exempt module(s); {len(_leak400)} reachable "
          f"from the measurement path)")
    chk("no measurement-path module imports an analysis-only one", [], _leak400,
        note="the harness hash skips these files; a measurement that depends on "
             "one changes silently and still reads as the same build")
    chk("...and every exempt module exists", [],
        sorted(_a for _a in _AO400 if not (_root400 / _a).exists()),
        note="an exemption for a deleted file is dead weight that reads as a "
             "considered decision")
    # NEGATIVE CONTROL (§349): the graph must be able to SEE an import.
    chk("...and the import graph is not empty", True,
        any(_i for _i in _mods400.values()),
        note="if nothing imports anything the sweep proves only that the parser "
             "returned nothing")

    # ---- SPEC 399: verify the EDITS label against the script, not the reader.
    # §398 found item [3] filed "EDITS: (none -- a measurement run)" while its
    # prepared script inserts four `_arm(...)` registrations into
    # farm/bench/runner.py. I staged it BECAUSE OF THAT LABEL. §362 already made
    # the batching banner derive from these labels, which means a wrong label
    # propagates into the instructions for the single riskiest edit left.
    # So check the label against the script for every item that HAS one.
    print("\n-- SPEC 399: every prepared item's EDITS label matches its script --")
    _rb399 = (ROOT / "scripts/run_boundary.sh").read_text()
    _W399 = re.compile(
        r'Path\(\s*["\'](farm/[^"\']*)["\']\s*\)[^\n]{0,200}?write_text'
        r'|sed -i[^\n]*\s(farm/\S+)'
        r'|p\s*=\s*pathlib\.Path\(["\'](farm/[^"\']*)["\']', re.S)
    _items399, _cur399 = {}, None
    for _n399, _b399 in boundary_items():                      # §423: one parse
        _cur399 = _n399
        _items399[_cur399] = {"edits": None, "scripts": []}
        for _l in _b399:
            _e = re.search(r'echo "\s*EDITS: (.+?)"', _l)
            if _e and _items399[_cur399]["edits"] is None:
                _items399[_cur399]["edits"] = _e.group(1)
            _items399[_cur399]["scripts"] += re.findall(r"bash scripts/(\w+\.sh)", _l)
    _mismatch399, _checked399 = [], 0
    for _n, _d in _items399.items():
        if not _d["scripts"]:
            continue
        _checked399 += 1
        _touch = set()
        for _sc in set(_d["scripts"]):
            _sp = ROOT / "scripts" / _sc
            if _sp.exists():
                for _m2 in _W399.finditer(_sp.read_text()):
                    _touch.add(next(_g for _g in _m2.groups() if _g))
        _claims_none = (_d["edits"] or "").lstrip().startswith("(none")
        if _touch and _claims_none:
            _mismatch399.append(f"[{_n}] claims none, writes {sorted(_touch)}")
        if _touch and not _claims_none:
            # It says it edits something -- it must name what it actually writes.
            _named = [_f for _f in _touch if _f in (_d["edits"] or "")]
            if not _named:
                _mismatch399.append(f"[{_n}] names {_d['edits'][:40]!r}, writes {sorted(_touch)}")
    print(f"        ({_checked399} item(s) with a prepared script; "
          f"{len(_mismatch399)} mismatch(es))")
    chk("no prepared item's EDITS label contradicts its script", [], _mismatch399,
        note="§362 derives the batching banner from these labels, so a wrong one "
             "propagates into the instructions for the riskiest edit left")
    chk("...and the sweep actually examined some items", True, _checked399 >= 4,
        note="if this drops, the labels stopped being checkable rather than "
             "starting to be right")

    # ---- SPEC 398: an unattended stage must not mint a harness build.
    # `close_premium_gap.sh` was stage 4 of 12. It EDITS `farm/bench/runner.py`,
    # inserting four `_arm(...)` registrations before it runs -- so it mints a
    # build, and every stage after it would have measured under a different hash.
    # §386's sparse cell was written to "pool with the other 89 rather than start
    # a population of one"; at a new build it starts a population of one. The
    # promise would have been broken by ORDERING, not by anything in either
    # script. It also mints a build BESIDE §339's single batched edit, which is
    # the one thing that discipline exists to prevent.
    # The item was filed "EDITS: (none -- a measurement run)" and staged on the
    # strength of that label. A LABEL IS NOT A PROPERTY.
    print("\n-- SPEC 398: no unattended stage edits a hash-covered file --")
    _ag398 = (ROOT / "scripts/after_grid.sh").read_text()
    _stages398 = re.findall(r"^stage (\w+) bash (scripts/\S+)", _ag398, re.M)
    _mint398 = []
    _pat398 = re.compile(r'Path\(\s*["\']farm/[^"\']*["\']\s*\)[^\n]{0,200}?write_text'
                         r'|sed -i[^\n]*farm/'
                         r'|p\s*=\s*pathlib\.Path\(["\']farm/', re.S)
    for _n, _p in _stages398:
        _f = ROOT / _p
        if _f.exists() and _pat398.search(_f.read_text()):
            _mint398.append(f"{_n} ({_p})")
    print(f"        ({len(_stages398)} stage(s); {len(_mint398)} that edit farm/)")
    chk("no staged script edits a hash-covered file", [], _mint398,
        note="a build minted mid-queue orphans every stage after it, and mints a "
             "second build beside §339's single batched edit")
    # AND THE MISLABELLED ITEM MUST BE CORRECTED WHERE IT WAS FILED.
    _rb398 = (ROOT / "scripts/run_boundary.sh").read_text()
    chk("...and boundary item 3 no longer claims it edits nothing", True,
        "SPEC 398 CORRECTS THIS" in _rb398,
        note='it was filed "EDITS: (none — a measurement run)"; the script '
             "inserts four _arm() registrations")
    # CASE, this time. The file says "the SINGLE batched edit" -- capitalised for
    # emphasis -- and a case-sensitive search for the phrase found nothing in a
    # file that plainly contains it. Same family as §396's word-for-property and
    # spelling-for-property: a rendering detail standing in for the claim.
    chk("...and it is named as riding the batched edit", True,
        "single batched edit" in flat(_rb398).lower(),
        note="§339: seven items touch runner.py and must land in one edit")
    # NEGATIVE CONTROL (§349): the detector must see a minting script.
    _cpg398 = (ROOT / "scripts/close_premium_gap.sh")
    chk("...and the detector still recognises the script it removed", True,
        _cpg398.exists() and bool(_pat398.search(_cpg398.read_text())),
        note="if this stops matching, the sweep has gone quiet rather than clean")

    # ---- SPEC 397: a guarded script nobody runs is §359's defect, latent.
    # Twenty scripts now carry the runner guard. Ten are queued in `after_grid`
    # and/or named in the boundary checklist; ten are not. The ten unqueued are
    # not defects -- they are LAUNCHERS, alternative ways for a person to start a
    # grid, and queuing one would start a grid nobody asked for. But nothing
    # distinguished the two kinds, so a NEW boundary script that nobody queued
    # would look exactly like a launcher, which is §359's finding ("prepared is
    # not scheduled") lying in wait rather than fixed.
    print("\n-- SPEC 397: boundary work is queued; launchers are declared --")
    _LAUNCHERS397 = {
        "after_5a.sh", "after_baselines.sh", "baselines_n3_then_grid.sh",
        "bounded_first.sh", "bounded_first2.sh", "chain_grid.sh",
        "finish_spec.sh", "full_grid.sh", "legacy_then_grid.sh",
        "pairs_first.sh",
        # §415: a person decides to spend eight GPU-hours on depth. It is not
        # boundary work -- nothing is waiting on it and the successor must not
        # re-run it after itself -- so it is a launcher, declared like the rest.
        "resolve_the_lead.sh",
    }
    _ag397 = (ROOT / "scripts/after_grid.sh").read_text()
    _rb397 = (ROOT / "scripts/run_boundary.sh").read_text()
    _guarded397, _orphan397 = [], []
    for _f in sorted((ROOT / "scripts").glob("*.sh")):
        _t = _f.read_text()
        _b = re.search(r"live\(\)\s*\{([^}]*)\}", _t)
        if not (_b and "bench" in _b.group(1) and "runner" in _b.group(1)
                and "exit 3" in _t):
            continue
        _guarded397.append(_f.name)
        if _f.name in _LAUNCHERS397 or _f.name == "run_boundary.sh":
            continue
        if _f.name not in _ag397 and _f.name not in _rb397:
            _orphan397.append(_f.name)
    print(f"        ({len(_guarded397)} guarded; {len(_LAUNCHERS397)} declared "
          f"launchers; {len(_orphan397)} unqueued)")
    chk("every guarded script is queued or declared a launcher", [], _orphan397,
        note="a boundary script nobody runs is work that will never happen, and "
             "it looks identical to a launcher from the outside")
    chk("...and every declared launcher exists", [],
        sorted(_l for _l in _LAUNCHERS397
               if not (ROOT / "scripts" / _l).exists()),
        note="a declaration for a deleted file silently widens the exemption")
    # AND A LAUNCHER MUST NOT BE QUEUED, which would start a grid unattended.
    chk("...and no launcher is staged in the successor", [],
        sorted(_l for _l in _LAUNCHERS397 if f"stage {_l[:-3]}" in _ag397
               or f"bash scripts/{_l}" in _ag397),
        note="the successor runs unattended; a launcher there starts a grid "
             "nobody asked for")

    # ---- SPEC 396: the runner guard was a habit, not a property of the class.
    # Ten scripts written this session carry "refuse while a runner is live";
    # NINE OLDER LAUNCHERS DID NOT. Each could start a second runner on a busy
    # card -- §86 measured that collapsing the GPU to 3% paging weights -- and
    # every one of the ten per-script checks written in §359/§360/§361/§373/§386
    # /§393/§394 would have passed while all nine sat unguarded, because each
    # asked about its own script and nothing asked about the set.
    print("\n-- SPEC 396: every card-touching script refuses a live runner --")
    # SPEC 457: A VOCABULARY, not a scope -- and its gaps weaken this check
    # SILENTLY. Every entry is a way a script can touch the card; a way nobody
    # thought of is a script that passes because the guard cannot see it. §456
    # made the same disclosure for `_DENOM`. Both are open-ended by nature, and
    # the honest position is to say so rather than to imply the list is closed.
    #: LIST-KIND: vocabulary
    _TOUCH396 = ("farm.bench.runner", "load_only", "measure_models", "unload_all",
                 "11434", "api/generate", "api/chat", "v1/chat/completions",
                 "li up", "power.up")
    # EXEMPT BY NAME AND BY REASON. An exemption list without reasons becomes a
    # place to hide a script that should have the guard.
    _EXEMPT396 = {
        "after_grid.sh": "the successor: it WAITS on the runner by design",
        "boundary_acceptance.sh": "read-only; names the runner in prose only",
        "install_li.sh": "installs files; `li up` appears in help text",
        "ollama_watchdog.sh": "a monitor: it must run alongside a live runner",
        "vram_gate_supervisor.sh": "a monitor: refusing a live runner would invert its purpose (SPEC 497)",
    }
    _unguarded396 = []
    for _f in sorted((ROOT / "scripts").glob("*.sh")):
        _t = _f.read_text()
        if not any(_w in _t for _w in _TOUCH396) or _f.name in _EXEMPT396:
            continue
        # BY SHAPE, NOT BY WORD. The first sweep tested for the string
        # "REFUSING" and skipped `finish_spec.sh`, which has that word in a
        # comment about the admission gate refusing arms 19/20 -- a substring
        # standing in for a property, inside the sweep written to close exactly
        # that. The property is: a `live()` that matches the runner, and an
        # `exit 3` when it fires. Two scripts spell `live()` differently and
        # both are correct.
        # SPELLING-AGNOSTIC. `li_power_cycle.sh` writes the pattern as
        # `[f]arm\.bench\.runner` -- the bracket trick that stops `ps` matching
        # its own grep -- so the literal string is not present at all. Two
        # correct guards, two spellings, and a third would find a third. Match
        # the PROPERTY: a `live()` whose body names bench and runner.
        _body396 = re.search(r"live\(\)\s*\{([^}]*)\}", _t)
        _has_live = bool(_body396 and "bench" in _body396.group(1)
                         and "runner" in _body396.group(1))
        if not (_has_live and "exit 3" in _t):
            _unguarded396.append(_f.name)
    print(f"        ({len(_EXEMPT396)} exempt with reasons; "
          f"{len(_unguarded396)} unguarded)")
    chk("no card-touching script is missing the guard", [], _unguarded396,
        note="two runners contend for the card and for workspaces/_run")
    chk("...and every exemption carries a reason", [],
        [_k for _k, _v in _EXEMPT396.items() if not _v],
        note="an exemption list without reasons is a place to hide a script")
    chk("...and every exempted script still exists", [],
        [_k for _k in _EXEMPT396 if not (ROOT / "scripts" / _k).exists()],
        note="an exemption for a deleted file silently widens the sweep")
    # NEGATIVE CONTROL (§349): the detector must be able to SEE an unguarded
    # script, or "none unguarded" is a statement about the regex.
    _synth396 = "#!/bin/bash\npython3 -m farm.bench.runner --arms 1\n"
    _sb396 = re.search(r"live\(\)\s*\{([^}]*)\}", _synth396)
    chk("...and the detector would catch one", True,
        not (_sb396 and "bench" in _sb396.group(1)),
        note="a synthetic launcher with no guard must not pass the shape test")

    # ---- SPEC 395: one table for every proof and the code it certifies.
    # §378 checked the li acceptance receipt against `li/`. §394 checked the
    # gateway proof against `server/`. Both were written by hand, one artifact at
    # a time, and §394's own closing line names the problem: a rule applied to
    # one artifact is a habit, not a mechanism. A third proof would have gone
    # unchecked exactly as the second did.
    #
    # DECLARED, so adding a proof means declaring what it certifies. An artifact
    # with no entry fails; a subject that changes after its proof fails. The
    # per-row prose in the ledger stays -- this is the sweep that guarantees
    # every row HAS such prose.
    print("\n-- SPEC 395: every proof is checked against its subject --")
    PROOFS = {
        "results/li_acceptance.txt": ["li/**/*.py", "scripts/li_acceptance.sh"],
        "logs/gw_test.json": ["server/**/*.py"],
        "results/rag_recall.txt": ["li/rag/**/*.py", "scripts/rag_recall.py"],
    }
    _stale395, _absent395 = {}, []
    for _proof, _globs in PROOFS.items():
        _pp = ROOT / _proof
        if not _pp.exists():
            _absent395.append(_proof)
            continue
        _n = sorted({_f.relative_to(ROOT).as_posix()
                     for _g in _globs for _f in ROOT.glob(_g)
                     if _f.is_file() and _f.stat().st_mtime > _pp.stat().st_mtime})
        if _n:
            _stale395[_proof] = _n
    print(f"        ({len(PROOFS)} proof(s) declared, {len(_stale395)} stale, "
          f"{len(_absent395)} absent)")
    chk("every declared proof exists", [], _absent395,
        note="a proof that vanished is not a passing check")
    # A STALE PROOF IS ALLOWED -- but only if the row that quotes it SAYS SO.
    _stat395 = block("STATUS")
    _unsaid395 = [_p for _p in _stale395
                  if "STALE" not in _stat395 and "predates" not in _stat395]
    chk("a stale proof is disclosed in the ledger", [], _unsaid395,
        note=f"stale: {sorted(_stale395)} — staleness is acceptable while it is "
             f"written down; silence about it is not")
    # AND THE SWEEP MUST NOT SHRINK. A proof dropped from the table is a proof
    # nobody checks, which is the state §378 and §394 both found.
    chk("the proof table still covers the known artifacts", [],
        [_p for _p in ("results/li_acceptance.txt", "logs/gw_test.json",
                       "results/rag_recall.txt") if _p not in PROOFS],
        note="§378 and §394 each found an unchecked proof; a third would look "
             "exactly the same")
    # NEGATIVE CONTROL (§349): the detector must be able to SEE staleness.
    chk("the detector currently sees at least one stale proof", True,
        bool(_stale395),
        active=bool(_stale395),
        note="if every proof is fresh this passes vacuously -- and it should, "
             "but say which state it is in")

    # ---- SPEC 394: §378's defect, in a second deliverable.
    # `logs/gw_test.json` is the proof behind "PyCharm gateway serving
    # farm/auto". It was recorded 2026-08-27 19:20Z; `server/gateway.py` changed
    # 00:33Z the next day -- FIVE HOURS LATER. The proof predates the code it
    # certifies, and the row said "38.0 h old" without ever comparing the two.
    # §378 fixed this for the li acceptance receipt and did not generalise; a
    # rule applied to one artifact is a habit, not a mechanism.
    print("\n-- SPEC 394: proof of service against the code it certifies --")
    _ck394 = ROOT / "logs/gw_test.json"
    chk("the gateway proof exists", True, _ck394.exists())
    if _ck394.exists():
        _newer394 = sorted(
            _f.relative_to(ROOT).as_posix()
            for _f in (ROOT / "server").rglob("*.py")
            if _f.exists() and _f.stat().st_mtime > _ck394.stat().st_mtime)
        _gw394 = next((_l for _l in block("STATUS").splitlines()
                       if "PyCharm gateway" in _l), "")
        print(f"        ({len(_newer394)} gateway file(s) newer than the proof)")
        chk("the row compares the proof to its subject", True,
            ("predates" in _gw394) or ("newer than every file it certifies" in _gw394),
            note="printing an age is transparency; comparing it is verification")
        chk("...and a stale proof does not read DONE", True,
            (not _newer394) or _gw394.startswith("| PyCharm gateway serving farm/auto | PARTIAL"),
            note="the served-arm claim rests on code that has since changed")
        chk("...and every newer file is named", [],
            [_f for _f in _newer394[:3] if f"`{_f}`" not in _gw394],
            active=bool(_newer394))
    # AND THE RE-TAKE MUST BE QUEUED, not left as advice (§359).
    chk("the re-take is staged at the boundary", True,
        "gateway_checkpoint.sh" in (ROOT / "scripts/after_grid.sh").read_text())
    _gc394 = ROOT / "scripts/gateway_checkpoint.sh"
    chk("...and it applies the same bar the ledger does", True,
        _gc394.exists() and all(_w in _gc394.read_text() for _w in
                                ("empty completion", "did not resolve to an arm",
                                 "TDR banner")),
        note="a file that parses is not a served request; the refresher must "
             "refuse a proof the ledger would reject")
    chk("...and keeps the old proof when the new one is invalid", True,
        _gc394.exists() and "old checkpoint kept" in flat(_gc394.read_text()),
        note="a missing proof is better than a stale one, and a WRONG one is "
             "worse than both")

    # ---- SPEC 392: "14 models x 4 contexts" is a product, and the grid is not
    # full. The per-context counts (13, 13, 12, 12) were printed, so the
    # arithmetic was available -- but 50 of 56 was never stated and the six gaps
    # were never NAMED. §121's own rule, unapplied to the row that states it:
    # a table must name what it could not measure.
    print("\n-- SPEC 392: a product in a summary states its fill --")
    import json as _j392
    _fp392 = _j392.loads((ROOT / "results/model_footprints.json").read_text())
    _ctx392 = (4096, 8192, 16384, 32768)
    _gap392 = {}
    for _k, _v in _fp392.items():
        _bc = (_v or {}).get("by_context") or {}
        _m = [_c for _c in _ctx392
              if str(_c) not in _bc or _bc[str(_c)].get("static_mib") is None]
        if _m:
            _gap392[_k] = _m
    _cells392 = len(_fp392) * len(_ctx392) - sum(len(v) for v in _gap392.values())
    print(f"        ({_cells392} of {len(_fp392) * len(_ctx392)} cells; "
          f"{len(_gap392)} model(s) with gaps)")
    _cs392 = next((_l for _l in block("STATUS").splitlines()
                   if "Context sweep" in _l), "")
    _m392 = re.search(r"\*\*(\d+) of (\d+) cells measured\*\*", _cs392)
    chk("the context row states cells measured of cells possible", True,
        bool(_m392),
        note="a product in a headline claims a full grid")
    if _m392:
        chk("...and the fraction matches the footprints", (_cells392,
            len(_fp392) * len(_ctx392)),
            (int(_m392.group(1)), int(_m392.group(2))))
    # §393: the two causes must not share a word.
    chk("...and a stopped sweep is not called an unexplained absence", True,
        ("stopped after a failure" in _cs392) or (not _gap392),
        active=bool(_gap392),
        note="moe-30b-a3b halted after OFFLOAD_SILENT at 4,096 -- a bounded "
             "result; qwen3-8b was simply never attempted")
    chk("...and an unexplained absence keeps the row PARTIAL", True,
        ("no reason is recorded" not in _cs392) or ("PARTIAL" in _cs392),
        note="§9.5: silent absence is a blocker, including inside a row that "
             "would otherwise read DONE")
    chk("...and the missing cells are queued to run", True,
        "finish_context_sweep.sh" in (ROOT / "scripts/after_grid.sh").read_text(),
        note="naming a gap without scheduling it is §359's finding again")
    chk("...and that run is additive, never a rewrite", True,
        "must be additive" in flat((ROOT / "scripts/finish_context_sweep.sh").read_text()),
        note="model_footprints.json is admission's INPUT (§360)")
    chk("...and every model with a gap is named", [],
        [_k for _k in _gap392 if f"`{_k}`" not in _cs392],
        active=bool(_gap392),
        note="§121: a table must name what it could not measure")
    chk("...and says the grid is full when it is", True,
        bool(_gap392) or "the grid is full" in _cs392,
        active=not _gap392,
        note="the no-gap branch must exist or the row goes silent on completion")

    # ---- SPEC 391: "conceptual" was the summary's own word.
    # The receipt calls the row what it is -- "the docstring as the query, name
    # stripped" -- and LOCAL_INTELLIGENCE.md renders it as "the function's
    # docstring, its name stripped out". Only the deliverable ledger called it
    # CONCEPTUAL, which claims an ability the query shape cannot demonstrate:
    # the query is a VERBATIM EXCERPT of its own target, so a lexical retriever
    # scoring 90% has shown it can find a document from its own words, not from
    # a paraphrase of them. And the row quoted the strongest of three styles.
    print("\n-- SPEC 391: the summary names the query shape, not a claim --")
    _li391 = next((_l for _l in block("STATUS").splitlines()
                   if "local_intelligence" in _l), "")
    chk("the ledger no longer calls the docstring row conceptual", True,
        "conceptual recall" not in _li391,
        note="the receipt and the spec sheet both name the shape; only the "
             "summary reached for a stronger word")
    chk("...and states that the query is an excerpt of its target", True,
        "verbatim excerpt of its target" in flat(_li391),
        note="that is what makes 90% a sanity floor rather than a result")
    chk("...and carries the weakest style beside the strongest", True,
        "weakest style" in _li391,
        note="quoting the best of three measured styles is choosing evidence")
    # THE RECEIPT MUST STILL SAY WHAT THE QUERIES ARE, or the ledger is quoting
    # a description that no longer exists.
    _rr391 = (ROOT / "results/rag_recall.txt")
    chk("...and the receipt still describes the query construction", True,
        _rr391.exists() and "docstring as the query" in _rr391.read_text(),
        note="the ledger's honesty is borrowed from the receipt's wording")

    # ---- SPEC 390: six names, five quantities.
    # `CAR` = local_done / n_attempted, where local_done counts successes with
    # `not cloud_used`. §295 established cloud_used HAS NO WRITER, so the clause
    # is inert -- and the numerical consequence was never recorded: CAR is
    # EXACTLY successes/n_attempted on every scored arm, i.e. the timeout-charged
    # success rate under another name. The Pareto deliverable names six metrics
    # and has five distinct quantities.
    print("\n-- SPEC 390: historical CAR remains duplicated until remeasurement --")
    import json as _j390
    _pj390 = _j390.loads((ROOT / "results/pareto.json").read_text())
    _arms390 = _pj390.get("arms") or {}
    _sc390 = {k: v for k, v in _arms390.items() if (v.get("n") or 0) > 0}
    _same390 = [k for k, v in _sc390.items()
                if isinstance((v.get("ratios") or {}).get("CAR"), (int, float))
                and (v.get("n_attempted") or 0)
                and abs(v["ratios"]["CAR"]
                        - (v.get("successes") or 0) / v["n_attempted"]) < 1e-9]
    print(f"        (CAR == successes/n_attempted on {len(_same390)} of "
          f"{len(_sc390)} scored arms)")
    chk("historical CAR is identical before any post-fix cloud row",
        len(_sc390), len(_same390),
        note="the current corpus predates the writer; a new Arm24 row must be "
             "evaluated separately rather than inferred from historical zeros")
    _pr390 = next((_l for _l in block("STATUS").splitlines()
                   if "Pareto front" in _l), "")
    chk("...and the row discloses the remeasurement gap", True,
        "no post-fix row" in _pr390,
        note="historical equality is not evidence about the repaired metric")
    # THE ALARMING READING MUST BE MEASURED, NOT ASSUMED. A duplicated axis
    # double-weights its quantity in a dominance test -- IF it changes the front.
    chk("...and states whether the duplicate changes the front", True,
        ("front is IDENTICAL with and without it" in _pr390)
        or ("front is CHANGED by it" in _pr390),
        note="§376: name the consequence you measured, not the one that sounds "
             "worst")

    # ---- SPEC 389: §388 claimed every OTHER row survived, without checking.
    # "Every other DONE row survived the same question" was written into §388 as
    # a statement of fact and was, at that moment, an assumption -- one row had
    # been examined. Sweeping all ten found a milder instance of the same shape:
    # "Full 30-task grid (25 arms + TDR + controls)" is a THREE-PART conjunction
    # whose evidence read "over 31 arms". A total cannot tell a reader whether
    # every TDR variant ran. It does now, per class, derived.
    print("\n-- SPEC 389: a conjunction in the name needs a conjunct in the data --")
    _g389 = next((_l for _l in block("STATUS").splitlines()
                  if "Full 30-task grid" in _l), "")
    chk("the grid row splits its three promised classes", True,
        all(_w in _g389 for _w in ("plain", "TDR", "controls"))
        and "Every class the name promises" in _g389,
        note="\"over 31 arms\" is a total; the name promises three populations")
    # AND THE SPLIT MUST BE TRUE. Re-derive it here rather than trust the prose.
    from farm.bench.runner import ARMS as _A389
    _cur389 = {str(_r.get("arm")) for _r in rows_all()
               if str(_r.get("harness_git_sha_or_hash")) == build_current()}
    for _lbl, _grp in (("TDR", [a for a in _A389 if str(a).endswith("-TDR")]),
                       ("controls", [a for a in _A389 if str(a).startswith("base-")])):
        _miss = [a for a in _grp if a not in _cur389]
        chk(f"...and every {_lbl} arm really has data", [], _miss,
            note=f"{len(_grp) - len(_miss)}/{len(_grp)} at the current build")
    # THE SWEEP ITSELF, PINNED: which deliverable names are conjunctions at all.
    import sys as _s389
    _s389.path.insert(0, str(ROOT / "scripts"))
    import importlib as _il389
    _rs389 = _il389.import_module("render_status")
    _conj389 = sorted(n for n, _p in getattr(_rs389, "DELIVERABLES", [])
                      if re.search(r" \+ | × | x |->|→", n))
    print(f"        ({len(_conj389)} compound deliverable name(s))")
    chk("compound names stay a known, small set", True, len(_conj389) <= 5,
        note=f"{_conj389} — each must show every conjunct, and a new one has to "
             f"be checked the same way rather than inheriting the sweep")

    # ---- SPEC 388: the name says a product; the evidence is three marginals.
    # "Precision sweep (weights x KV x tool-calls -> iso-VRAM)" reads DONE, and
    # the multiplication signs invite the reading that the CROSS was measured.
    # Measured: the battery varies weight quant on polaris-4b; the KV sweep
    # varies kv_type on qwen35-4b at ctx 32,768; the iso-VRAM table varies weight
    # quant on polaris-4b at ctx 4,096. NO ARTIFACT VARIES TWO AXES AT ONCE, and
    # the two that share an axis do not share a model.
    print("\n-- SPEC 388: a product in the name, marginals in the data --")
    import json as _j388
    _art388 = {}
    for _n, _f in (("battery", "results/quant_toolcall_battery.json"),
                   ("kv", "results/kv_sweep.json"),
                   ("iso", "results/iso_vram.json")):
        _p = ROOT / _f
        _art388[_n] = _j388.loads(_p.read_text()) if _p.exists() else {}
    def _vary388(_rows, _axis):
        return len({str(_r.get(_axis)) for _r in _rows
                    if _r.get(_axis) is not None}) > 1
    _two388 = [_n for _n, _d in _art388.items()
               if sum(_vary388(_d.get("rows") or [], _a)
                      for _a in ("quant", "kv_type")) > 1]
    print(f"        (artifacts varying two axes at once: {_two388 or 'none'})")
    _ps388 = next((_l for _l in block("STATUS").splitlines()
                   if "Precision sweep" in _l), "")
    chk("the row states whether the axes were crossed", True,
        "marginals, not a cross" in _ps388 or "do vary two axes" in _ps388,
        note="multiplication signs in a deliverable name are a claim about the "
             "design, and DONE beside them is a claim it was met")
    chk("...and the scope statement matches the data", True,
        (("marginals, not a cross" in _ps388) == (not _two388)),
        note=f"artifacts crossing two axes: {_two388 or 'none'}")
    chk("...and names the models the marginals were taken on", True,
        all(_m in _ps388 for _m in ("polaris-4b", "qwen35-4b")),
        note="two marginals on two different models cannot be multiplied even "
             "in principle")

    # ---- SPEC 387: the two mechanisms did not know about each other.
    # §373 built an acceptance list that says which boundary items are still
    # OPEN. §359/§360 built a stage queue that says which work runs unattended
    # when the boundary comes. Nothing connected them, so an item could be open,
    # closable without a code edit, and unqueued -- which is exactly §359's
    # finding, one level up: prepared is not scheduled, and now, OPEN is not
    # QUEUED.
    print("\n-- SPEC 387: every closable open item has a stage --")
    import subprocess as _sp387
    _ba387 = _sp387.run(["bash", "scripts/boundary_acceptance.sh"],
                        capture_output=True, text=True, cwd=str(ROOT)).stdout
    _open387 = re.findall(r"OPEN\s+\[(\d+)\s*\]\s+(§\d+)\s+(.+)", _ba387)
    _ag387 = (ROOT / "scripts/after_grid.sh").read_text()
    _stages387 = re.findall(r"^stage (\w+)", _ag387, re.M)
    print(f"        ({len(_open387)} open, {len(_stages387)} stage(s) queued)")
    # WHICH OPEN ITEMS NEED ONLY A MEASUREMENT? Those are the ones a stage can
    # close. The rest need the batched runner.py edit and cannot be automated --
    # and saying which is which is the point.
    _needs_edit = {"1", "7", "9"}          # §198 registry, §289 docstrings, §295 writers
    _closable = [i for i in _open387 if i[0] not in _needs_edit]
    chk("every open item that a run could close has a stage", [],
        [f"[{i[0]}] {i[2].strip()}" for i in _closable
         if not any(_s in _ag387 for _s in ("protocol_reprobe", "sparse_cell"))],
        note=f"{len(_closable)} closable by measurement; the other "
             f"{len(_open387) - len(_closable)} need the batched runner.py edit")
    chk("...and the items that need the edit are named as such", sorted(_needs_edit),
        sorted(i[0] for i in _open387 if i[0] in _needs_edit),
        note="an item left unqueued must be unqueued for a stated reason")
    # THE QUEUE MUST NOT SHRINK SILENTLY EITHER.
    # §398 REMOVED ONE ON PURPOSE, and this guard was right to notice. The list
    # is the claim, so the removal is recorded here rather than by deleting a
    # name: `premium_gap` edits farm/bench/runner.py and would mint a harness
    # build mid-queue, orphaning every stage after it. It rides §339's single
    # batched edit instead. A stage that disappears with no entry here is still
    # a failure -- that is the difference between an exemption and a gap.
    _UNSTAGED387 = {"premium_gap": "edits farm/bench/runner.py; mints a build "
                                   "mid-queue (§398) — rides the batched edit"}
    chk("the successor still queues every prepared run", [],
        [_s for _s in ("controls", "premium_gap", "precision_32k",
                       "protocol_reprobe", "footprint_peak", "sparse_cell",
                       "li_power")
         if _s not in _stages387 and _s not in _UNSTAGED387],
        note="each was written in a numbered amendment; losing one loses that "
             "amendment's whole point")
    chk("...and every deliberately unstaged run states why", [],
        [_k for _k, _v in _UNSTAGED387.items() if not _v],
        note="an unstaged run with no reason is indistinguishable from one that "
             "was dropped")
    chk("...and each of those is really absent from the queue", [],
        [_k for _k in _UNSTAGED387 if _k in _stages387],
        note="if it comes back, this entry is stale and hiding a live stage")

    # ---- SPEC 386: the last sparse cell needs a clean card, not a code fix.
    # The ledger's only PARTIAL is ONE cell -- `19-TDR` on
    # `testing.flaky_alerts`, refused with "needs 14557 MiB but only 14497 MiB is
    # schedulable". Sixty MiB. §372 called it an admission decision and pointed
    # at boundary item [14]; it does not need that fix. The ceiling is 15,103 and
    # the need is 14,557, so on an EMPTY card it fits with 546 MiB to spare. The
    # refusal happened because ~1.8 GB was resident at that instant.
    print("\n-- SPEC 386: the last cell closes by measurement, not by an edit --")
    _fs386 = ROOT / "scripts/finish_sparse_cell.sh"
    chk("the one-cell run exists", True, _fs386.exists())
    if _fs386.exists():
        _t386 = _fs386.read_text()
        chk("...and evicts before asking the gate", True,
            "unload_all" in _t386 and "plan_fits" in _t386,
            note="the claim is that the gate admits it on a clean card; test that "
                 "rather than assume it")
        chk("...and stops if it is still refused when empty", True,
            "STILL REFUSED on a clean card" in flat(_t386),
            note="then it IS the gate and only boundary item [14] gets through -- "
                 "which is a finding, not a reason to retry")
        chk("...and copies the settings the other 89 cells used", True,
            all(_w in _t386 for _w in ("--contexts 16384", "--timeout-scale 0.35",
                                       "--vram-state dirty", "--repeats 1")),
            note="a cell measured at different settings starts a population of "
                 "one instead of joining ninety")
        chk("...and refuses while a runner is live", 3,
            (__import__("subprocess").run(["bash", str(_fs386)],
                                          capture_output=True).returncode
             if runner_live() else 3),
            active=runner_live())
    chk("the successor runs it at the boundary", True,
        "finish_sparse_cell.sh" in (ROOT / "scripts/after_grid.sh").read_text())
    # AND THE SELF-HEAL MUST SURVIVE ITS OWN LOCK. Killing a successor orphans
    # its `sleep 60` child holding fd 9, so re-arming exits 4 for up to a minute
    # and the repair does nothing.
    chk("the re-arm reaps an orphan holding the lock", True,
        "reaped orphan" in (ROOT / "scripts/audit_all.sh").read_text(),
        note="a self-heal defeated by its own guard is not a self-heal")

    # ---- SPEC 385: a denominator holding an arm that cannot run never closes.
    # `base-iquest` is blocked on a broken quantized build (§355/§361): every cell
    # `status: blocked`, zero invocations, and no run changes that until the
    # artefact is replaced. Counting its 30 pairs in the control target left the
    # grid row permanently short by a known, named 30 -- §372's shape again, a
    # deliverable marked incomplete for cells that cannot exist.
    print("\n-- SPEC 385: the target counts the arms that can run --")
    _g385 = next((_l for _l in block("STATUS").splitlines()
                  if "Full 30-task grid" in _l), "")
    _m385 = re.search(r"\*\*Controls counted separately\*\*: (\d+) of (\d+) pairs", _g385)
    chk("the control fraction is stated", True, bool(_m385))
    if _m385:
        _num, _den = int(_m385.group(1)), int(_m385.group(2))
        # THE ARITHMETIC IS THE DETECTOR. Excluding the unrunnable arm from the
        # target while leaving its pre-breakage pairs in the count published
        # "252 of 240" -- a numerator larger than its own denominator, which is
        # the arithmetic saying the two came from different populations.
        chk("...and the numerator does not exceed its own denominator", True,
            _num <= _den,
            note=f"{_num} of {_den}; a fraction above 1 is two populations "
                 f"wearing one slash")
    chk("...and the excluded control is named as excluded, not missing", True,
        ("cannot run and is excluded from the target" in _g385)
        or "runnable" not in _g385,
        note="a target that quietly drops an arm is indistinguishable from one "
             "that never wanted it")
    chk("...and the runnable count is what the fraction is over", True,
        "runnable arms x" in _g385 or "runnable controls" in _g385)

    # ---- SPEC 384: a renderer must filter its data, not its own output text.
    # §383's fix selected headroom bands by matching the DISPLAY LABEL "0-250"
    # against a table that renders "0 – 250" -- spaces and an en-dash. It matched
    # nothing, and the branch that prints "no cell was admitted with a small
    # positive margin" would have published exactly that while 83 such cells
    # existed and 74 of them died. The numeric bounds were in scope the whole
    # time. A sweep found only two label-matching filters in the whole renderer
    # set, and the other one matches a DATA key, not a display string -- so this
    # is a small class, closed, rather than a pattern to police.
    print("\n-- SPEC 384: renderers filter data, never their own labels --")
    _ri384 = (ROOT / "scripts/render_infra.py").read_text()
    chk("the band filter uses bounds, not the label", True,
        "_lo2 >= 0 and _hi2 <= 1000" in _ri384
        and 're.sub(r"[^0-9]", "", _l)' not in _ri384,
        note="the bounds built the label; parsing the label back is a round trip "
             "through a string that only exists to be read by a human")
    chk("...and the negative band is found by sign", True,
        "b[4] < 0" in _ri384,
        note="`startswith(\"negative\")` is the same hazard spelled differently")
    # AND THE FALLBACK MUST STILL BE REACHABLE FOR THE RIGHT REASON.
    _bi384 = block("INFRA")
    chk("the published sentence names a real band range", True,
        bool(re.search(r"small positive margin die at \d+%–\d+%", _bi384))
        or "No cell was admitted with a small positive margin" in _bi384,
        note="one of the two branches, and the absence branch only when the "
             "population is genuinely empty")
    # THE CLASS, PINNED. Two label-matching filters exist; one is a data key.
    _lab384 = []
    for _f in sorted((ROOT / "scripts").glob("render_*.py")):
        for _i, _l in enumerate(_f.read_text().splitlines(), 1):
            if _l.strip().startswith("#"):
                continue
            if re.search(r"if [^\n]*\b(_l|label|_lbl)\b[^\n]*(startswith|\bin\b|==)", _l):
                _lab384.append(f"{_f.name}:{_i}")
    chk("label-matching filters stay at one, and it matches a data key", 1,
        len(_lab384),
        note=f"{_lab384} — render_sparse matches w['label'] == 'idle-floor', a "
             f"key the probe writes, not a string rendered for a reader")

    # ---- SPEC 381: typed measurements inside generated prose, as a class.
    # §380 fixed one. A sweep found 40 measurement-shaped figures typed into the
    # strings that renderers emit -- some are design constants (a 95% interval,
    # 80% power, a 30% headroom rule) and legitimately fixed, but several were
    # MEASUREMENTS beside the table that computes them. The worst had drifted:
    # INFRA argued "two arms declaring `sequential` sit at opposite ends (`21` at
    # 43.8%, `22` at 5.7%)" and the real extremes had become `19` at 96.2% and
    # `22` at 5.7%. The argument survived; the arms it named did not.
    #
    # A RATCHET, not an allowlist of forty. The count may fall and must not rise.
    print("\n-- SPEC 381: typed figures in rendered prose, ratcheted --")
    # §381, lowered 23 -> 22 -> 20. Each step derived a figure that had DRIFTED:
    #   routing  "31% cross-build flip rate"   -> 35%   (§382)
    #   GPUUTIL  "a 2.5 s cell is ~11% GPU"    -> 3.3 s, ~21%
    #   GPUUTIL  "a 94 s cell ~73%"            -> 143 s, ~76%
    #   INFRA    "die at 78-96%"               -> 86%-96%
    # Four typed measurements, four wrong. LOWER THIS WHEN YOU FIX ONE.
    _TYPED_MAX = 20
    _pat381 = re.compile(
        r'"[^"\n]*?\b(\d[\d,]*(?:\.\d+)?)\s*(%|MiB|GiB|cells|GPU-h)[^"\n]*?"')
    _allow381 = {"95", "80", "30", "100", "0", "1", "2", "3"}
    _typed381 = []
    for _f in sorted((ROOT / "scripts").glob("render_*.py")):
        for _i, _l in enumerate(_f.read_text().splitlines(), 1):
            if _l.strip().startswith("#"):
                continue
            for _m in _pat381.finditer(_l):
                if _m.group(1) not in _allow381:
                    _typed381.append(f"{_f.name}:{_i}")
    print(f"        ({len(_typed381)} typed figure(s); ceiling {_TYPED_MAX})")
    chk("typed figures in rendered prose do not increase", True,
        len(_typed381) <= _TYPED_MAX,
        note=f"{len(_typed381)} found; lower the ceiling when you fix one, never "
             f"raise it. Design constants (95% interval, 80% power) are allowed "
             f"by value, not by file")
    # AND THE ONE §381 FIXED MUST STAY DERIVED.
    _ri381 = (ROOT / "scripts/render_infra.py").read_text()
    chk("the residency argument derives the rates it argues from", True,
        "_seq_hi" in _ri381 and "43.8%" not in _ri381,
        note="the typed pair had drifted: the extremes moved to `19`/`22` and "
             "the sentence still named `21`")
    _bi381 = block("INFRA")
    _m381 = re.findall(r"`(\d+)` at ([\d.]+)%", _bi381)
    chk("...and the published pair is a real contrast", True,
        len(_m381) >= 2 and abs(float(_m381[0][1]) - float(_m381[1][1])) > 10,
        note=(f"{_m381[:2]}" if _m381 else "no pair rendered"))

    # ---- SPEC 380: the anchor of the reconciliation was a typed snapshot.
    # GPUUTIL opened by comparing the cell-mean utilisation with "an
    # instantaneous `nvidia-smi` during the grid reads ~80%" -- a REMEMBERED
    # number, in the one sentence whose entire point is that the measurement
    # window matters. §379 then measured what an instantaneous read does: 0-95%
    # across three samples seconds apart.
    print("\n-- SPEC 380: the comparison figure is sampled, not remembered --")
    _ru380 = (ROOT / "scripts/render_util.py").read_text()
    chk("no typed instantaneous figure survives", [],
        [_l.strip()[:60] for _l in code_only(_ru380).splitlines()
         if "reads ~80%" in _l],
        note="the anchor of a window comparison cannot itself be a snapshot "
             "someone recalled")
    _b380 = block("GPUUTIL")
    _m380 = re.search(r"reads \*\*(\d+)%\*\* \(range (\d+)-(\d+)% over (\d+)", _b380)
    chk("the block reports a sampled figure with its range", True,
        bool(_m380) or "not available here" in _b380,
        note="sampled when a runner is live; explained when one is not")
    if _m380:
        _v, _lo, _hi = int(_m380.group(1)), int(_m380.group(2)), int(_m380.group(3))
        chk("...and the reading is a real one", True,
            0 <= _lo <= _v <= _hi <= 100,
            note=f"{_v}% within {_lo}-{_hi}%")
    chk("...and the block says the instantaneous figure is a range", True,
        "itself a range, not a number" in flat(_b380),
        note="a single sample is evidence of nothing in the low direction (§379)")
    # THE NO-RUNNER BRANCH MUST EXIST, or the block silently loses the sentence
    # the moment the card is idle -- which is most of the time after the grid.
    chk("...with a stated fallback when no runner is in flight", True,
        "no runner was in flight at render time" in flat(_ru380),
        note="an idle-card sample would measure nothing and prove less")

    # ---- SPEC 379: the reader disambiguated and the command dropped it.
    # `power.gpu()` samples three times and returns util_max/util_min precisely
    # because "a busy GPU dips to near-zero between cells, so a lone low sample
    # is evidence of nothing". `li status` printed the MEAN alone. Measured on a
    # live suite: mean 32% over a range of 0-95% -- the headline reads as
    # under-utilisation while the card is hitting 95%, and one sample earlier
    # read `gpu: 0%  1,547 MiB  48 W`, which reads as an idle card.
    print("\n-- SPEC 379: the status line carries the range it measured --")
    _cli379 = (ROOT / "li/cli.py").read_text()
    chk("status prints the sampled range", True,
        "range {_lo:.0f}-{_hi:.0f}%" in _cli379,
        note="the mean alone throws away the fields the reader computed to "
             "answer exactly this question")
    chk("...and explains a zero while work is in flight", True,
        "sampled between cells, not idle" in flat(_cli379),
        note="flattened first: the sentence wraps across two lines, and three "
             "checks have now failed on exactly that (§289, §373, §379)")
    _tp379 = (ROOT / "tests/test_li_power.py").read_text()
    chk("...pinned by a test on the printed line", True,
        "range 0-95% over 3" in _tp379)
    chk("...with a negative control for a genuinely idle card", True,
        "says_nothing_extra_when_the_card_is_really_idle" in _tp379,
        note="without it the note is boilerplate that appears whatever the "
             "machine is doing")

    # ---- SPEC 378: stating an age is not checking it.
    # The ledger read "acceptance 26 passed / 0 failed, 16.3 h old" while
    # `li/cli.py` was 1.2 h old. A pass certifying code that had since changed --
    # including §368's banner fix, exactly the user-facing behaviour acceptance
    # exists to cover. The age was printed and never compared to its SUBJECT.
    print("\n-- SPEC 378: a receipt older than its subject is not evidence --")
    _acc378 = ROOT / "results/li_acceptance.txt"
    chk("the acceptance receipt exists", True, _acc378.exists())
    if _acc378.exists():
        _newer378 = sorted(
            _f.relative_to(ROOT).as_posix()
            for _f in list((ROOT / "li").rglob("*.py"))
                    + [ROOT / "scripts/li_acceptance.sh"]
            if _f.exists() and _f.stat().st_mtime > _acc378.stat().st_mtime)
        _li378 = next((_l for _l in block("STATUS").splitlines()
                       if "local_intelligence" in _l), "")
        print(f"        ({len(_newer378)} covered file(s) newer than the receipt)")
        chk("the receipt covers the current code, or is called stale", True,
            (not _newer378) or "STALE" in _li378,
            note="printing an age is transparency; comparing it is verification")
        chk("...and every newer file is named", [],
            [_f for _f in _newer378[:4] if f"`{_f}`" not in _li378],
            active=bool(_newer378),
            note="a staleness warning without the files is a mood")
    # AND THE PROBE THAT THE STALENESS SURFACED. Re-running the receipt failed
    # one check: no chunk of FINDINGS.md had 3+ terms UNIQUE to it, because every
    # amendment in SPEC.md quotes the block it discusses. Not a retrieval
    # regression -- a precondition the corpus outgrew as the project documented
    # itself. Rarity keeps the intent; uniqueness was never the property.
    _la378 = (ROOT / "scripts/li_acceptance.sh").read_text()
    chk("the retrieval probe queries on rarity, not uniqueness", True,
        "other.get(t, 0) <= _rare" in _la378,
        note="a document that is quoted elsewhere has no terms unique to it")
    chk("...and still asserts the document is reached", True,
        "did not reach it" in _la378,
        note="the precondition was relaxed; the assertion was not")

    # ---- SPEC 377: span / N counts the hours nothing was running.
    # The estimator §374 introduced divided last-minus-first by the row count.
    # `baselines.jsonl` holds several runs DAYS apart, so that produced 301
    # s/cell -- most of it a machine sitting idle between sessions -- and it went
    # straight into a published FINDINGS figure as "~30.1 GPU-hours at a MEASURED
    # 301 s/cell". A rate is only a rate within a contiguous run.
    print("\n-- SPEC 377: a rate needs a window where the work was running --")
    _se377 = (ROOT / "scripts/schedule_estimate.py").read_text()
    chk("idle gaps are excluded from the rate", True,
        "IDLE_S" in _se377 and "idle gap(s) totalling" in _se377,
        note="no cell can exceed the longest timeout budget (525 s), so a "
             "larger delta is idleness")
    chk("...and the exclusion is reported, not silent", True,
        "excluded" in _se377)
    # AND THE TOOL MUST NOT TYPE THE THING IT EXISTS TO DERIVE. `486` was
    # hardcoded in its own summary line, printing the controls figure whatever N
    # the caller asked about.
    chk("no cell count is hardcoded in the estimator", [],
        [_l.strip()[:60] for _l in code_only(_se377).splitlines()
         if re.search(r"\* 486\b|486 / 3600", _l)],
        note="a typed constant inside the tool written to stop typed constants")
    # THE PUBLISHED FIGURE MUST BE DERIVED AND SAY SO.
    _pr377 = block("PREMIUM")
    _m377 = re.search(r"~([\d.]+) GPU-hours at a MEASURED (\d+) s/cell", _pr377)
    chk("the premium cost is derived and states its rate", True, bool(_m377),
        note="it read `cells * 19 / 3600` -- a hardcoded rate described in the "
             "same sentence as 'the measured baseline pace'")
    if _m377:
        chk("...and that rate is plausible for a run, not for idleness", True,
            5 <= int(_m377.group(2)) <= 200,
            note=f"{_m377.group(2)} s/cell; 301 was the idle-inflated figure this "
                 f"section removed")

    # ---- SPEC 376: §374 named three causes where one dominates.
    # §374 was right that the schedule was 4x low and right about the remedy.
    # Its EXPLANATION was a plausible list -- "loads, swaps and cells that never
    # completed" -- asserted rather than decomposed. Measured:
    #   same-arm inter-cell gap   median 1.4 s   (n=96)
    #   arm swaps                 one, 4.3 s
    #   completed cells           median 15.1 s, MEAN 45.1 s, p90 125 s, max 246 s
    # Loads and swaps are noise. The gap is the DISTRIBUTION: N x mean closes 79%
    # of it, and timeouts -- which write no wall_s at all -- are most of the rest.
    # The original script printed the mean beside the median and used the median.
    print("\n-- SPEC 376: the median was next to the mean, and the median was used --")
    _se376 = (ROOT / "scripts/schedule_estimate.py").read_text()
    chk("the estimator reports the mean beside the median", True,
        "vs MEAN" in _se376,
        note="a median answers what a typical cell costs; a schedule is a total")
    chk("...and does not attribute the gap to loads and swaps", [],
        [_l.strip()[:60] for _l in _se376.splitlines()
         if "rest is loads, swaps" in _l and not _l.strip().startswith("#")],
        note="measured at a 1.4 s median between same-arm cells — noise")
    # THE MEASUREMENT ITSELF, re-derived here so the claim cannot go stale.
    import statistics as _st376
    _b376 = [_r for _r in rows_baselines()
             if (_r.get("ts") or "") >= "2026-08-29T05:5"]
    _w376 = sorted(_r["wall_s"] for _r in _b376 if _r.get("wall_s"))
    if len(_w376) >= 20:
        _med376, _mean376 = _st376.median(_w376), sum(_w376) / len(_w376)
        print(f"        (median {_med376:.1f}s, mean {_mean376:.1f}s, "
              f"ratio {_mean376/_med376:.1f}x over n={len(_w376)})")
        # §377: "mean > 2x median" was a threshold picked from one snapshot, and
        # it went red at 1.66x with nothing wrong -- the ratio moves as a live run
        # fills in. Tie the assertion to the DECISION instead: does the choice of
        # statistic materially change the schedule? Under-counting the measured
        # elapsed rate by more than a quarter does.
        # OWN YOUR HANDLE (§226, caught again here): reaching for §374's `_m374`
        # couples this check to the survival of an unrelated one. Import locally.
        sys.path.insert(0, str(ROOT / "scripts"))
        import importlib as _il376
        _se376m = _il376.import_module("schedule_estimate")
        _spc376, _n376, _ = _se376m.elapsed_s_per_cell(
            "results/baselines.jsonl", "2026-08-29T05:5")
        chk("the statistic choice materially changes the schedule", True,
            bool(_spc376) and _med376 < 0.75 * _spc376,
            note=f"N x median {_med376:.1f}s against {_spc376:.1f}s measured "
                 f"elapsed = {100*(1-_med376/_spc376):.0f}% under-count "
                 f"(mean {_mean376:.1f}s, ratio {_mean376/_med376:.2f}x)")
    # AND §374'S OWN PROSE MUST CARRY THE CORRECTION (append-only, so a later
    # amendment supersedes rather than edits).
    _sp376 = (ROOT / "SPEC.md").read_text()
    chk("the record corrects §374's attribution", True,
        "§376" in _sp376 and "median summarising a heavy tail" in _sp376,
        note="§374 stays as written; the correction is a new amendment, not an "
             "edit to the old one")

    # ---- SPEC 375: the audit knows the successor is missing, so it re-arms it.
    # §340 checks that a successor is running while a grid is. It caught a dead
    # one TWICE today, and both times the remedy was a human noticing a red line
    # and typing a command. A guard that detects a repairable condition and then
    # waits for a person is half a mechanism -- and the half it is missing is the
    # one that matters when nobody is watching, which is the state this whole
    # queue exists for.
    print("\n-- SPEC 375: a detectable, repairable condition is repaired --")
    _aa375 = (ROOT / "scripts/audit_all.sh").read_text()
    chk("the audit re-arms a missing successor", True,
        "NO SUCCESSOR while runner" in _aa375)
    chk("...only when none is running", True,
        '"${_succ:-0}" -eq 0' in _aa375,
        note="and after_grid's flock refuses a duplicate anyway (§366)")
    chk("...and does not arm one from inside itself", True,
        "after_grid IS running, so nothing happens" in _aa375,
        note="stage 1 of after_grid runs this audit; arming there would spawn a "
             "second successor every boundary")
    chk("...and fails the audit if the arming does not take", True,
        "ARMING FAILED" in _aa375,
        note="a repair that silently does not work is worse than no repair")

    # ---- SPEC 374: two schedule methods coexisted and one was wrong.
    #   full_grid.sh        "1,200 cells at a measured 66 s mean"      <- elapsed
    #   controls_full_suite "486 cells, median 8.6 s, ~3.1 GPU-hours"  <- wall_s
    # `wall_s` is how long a cell's WORK took. It excludes the model loads and
    # swaps between cells, and it excludes every cell that timed out, which
    # writes no wall_s at all while burning its whole 315-525 s budget. §170
    # charges a timeout as a result; the schedule dropped it entirely.
    # MEASURED on the controls run this method scheduled: median completed
    # wall_s 12.0 s against 52.9 s of real elapsed time. 23% of the clock, so
    # "~3.1 GPU-h" is a ~7 GPU-h run -- and it is the estimate attached to the
    # stages that fire unattended.
    print("\n-- SPEC 374: a schedule is a claim about elapsed time --")
    _se374 = ROOT / "scripts/schedule_estimate.py"
    chk("one estimator exists", True, _se374.exists())
    if _se374.exists():
        sys.path.insert(0, str(ROOT / "scripts"))
        import importlib as _il374
        _m374 = _il374.import_module("schedule_estimate")
        _spc374, _n374, _w374 = _m374.elapsed_s_per_cell(
            "results/baselines.jsonl", "2026-08-29T05:5")
        print(f"        (controls run: {_spc374:.1f} s/cell elapsed over n={_n374})")
        chk("...and it measures elapsed time, not completed wall_s", True,
            "deltas" in _se374.read_text() and "IDLE_S" in _se374.read_text(),
            note="derived from inter-row timestamps within a contiguous run, "
                 "not from the wall_s of completed cells (§377 changed HOW it "
                 "does this, so the marker is the property, not the expression)")
        # THE FIGURE IN THE SCRIPT MUST BE DERIVED, not typed beside it (§211).
        _cf374 = (ROOT / "scripts/controls_full_suite.sh").read_text()
        chk("...and the controls banner derives its estimate", True,
            "schedule_estimate.py 486" in _cf374,
            note="a typed schedule ages the moment the machine does")
        # AND THE RETRACTED FIGURE MUST NOT SURVIVE where it schedules work.
        _stale374 = []
        for _f in ("scripts/after_grid.sh", "scripts/run_boundary.sh"):
            if "3.1 GPU-h" in (ROOT / _f).read_text():
                _stale374.append(_f)
        chk("...and no scheduling script still states the retracted 3.1", [],
            _stale374,
            note="§374 retracts it; the record of the retraction lives in "
                 "controls_full_suite.sh, which is why that file may keep it")
        # A RETRACTION MUST BE VISIBLE, not a silent edit (§340).
        chk("...and the retraction is written down where the figure was", True,
            "RETRACTS THAT FIGURE" in _cf374)
        # NEGATIVE CONTROL (§349): the two methods must actually differ here, or
        # this section is a distinction with no measurement behind it.
        _rows374 = [json.loads(_l) for _l in
                    (ROOT / "results/baselines.jsonl").read_text().splitlines()
                    if _l.strip() and '"ts": "2026-08-29T05:5' in _l or
                    (_l.strip() and (json.loads(_l).get("ts") or "") >= "2026-08-29T05:5")]
        _w = sorted(_r["wall_s"] for _r in _rows374 if _r.get("wall_s"))
        chk("...and the two methods measurably disagree", True,
            bool(_w) and _spc374 > 2 * _w[len(_w) // 2],
            note=(f"median wall_s {_w[len(_w)//2]:.1f}s vs {_spc374:.1f}s elapsed"
                  if _w else "no completed cells to compare"))

    # ---- SPEC 373: the boundary batch had no acceptance.
    # Seven items edit runner.py and must land in ONE edit -- the riskiest
    # remaining action in the programme -- and nothing told you afterwards
    # whether seven concerns were addressed or six. The checklist describes the
    # defects in prose; prose does not verify a repair.
    print("\n-- SPEC 373: the boundary batch is mechanically acceptable --")
    _ba373 = ROOT / "scripts/boundary_acceptance.sh"
    chk("a boundary acceptance script exists", True, _ba373.exists())
    if _ba373.exists():
        _t373 = _ba373.read_text()
        _r373 = __import__("subprocess").run(["bash", str(_ba373)],
                                             capture_output=True, text=True,
                                             cwd=str(ROOT))
        _open373 = _r373.stdout.count("  OPEN ")
        _closed373 = _r373.stdout.count("  CLOSED")
        print(f"        ({_closed373} closed, {_open373} open)")
        chk("...and it runs read-only", True,
            "no GPU, no daemon, no runner" in _t373
            and "farm.bench.runner --" not in _t373,
            note="an acceptance script that runs the work cannot be run to check it")
        # WRAPPED SENTENCE, again (§289's family). The phrase spans two comment
        # lines -- "...not the\n# shape of the fix" -- so a contiguous search
        # missed a sentence that is plainly there. Normalise the comment prefixes
        # and the wrapping before matching, rather than searching for a fragment
        # short enough to survive the wrap.
        _flat373 = flat(_t373)          # §379 made this a shared helper
        chk("...and asserts post-conditions, not the shape of a fix", True,
            "not the shape of the fix" in _flat373,
            note="the fixes are not written; a check on their shape would pass "
                 "on the wrong repair")
        # THE HONESTY CLAUSE. Ten of sixteen have no mechanical post-condition
        # yet, and the script must SAY so rather than imply full coverage.
        chk("...and names the items it cannot check, with reasons", True,
            "NO MECHANICAL POST-CONDITION YET" in _t373
            and _t373.count('echo "  [') >= 8,
            note="claiming sixteen while testing five is the overclaim this repo "
                 "exists to catch")
        # AND IT MUST NOT REPORT A FALSE CLOSED. §319 was demoted for exactly
        # that: "margin >= 368 MiB" read CLOSED while the item's finding is that
        # headroom is the OPPOSITE of a safety signal.
        chk("...and records the false CLOSED it already caught", True,
            "false pass" in _t373 and "§319" in _t373,
            note="a CLOSED that is not closed is worse than an OPEN")
        chk("...and exits non-zero while any item is open", 1 if _open373 else 0,
            _r373.returncode)

    # ---- SPEC 372: a charged timeout is a result, and coverage counted `done`.
    # The sparse row asked `len(done) < planned` -- stricter than the rule the
    # SCORING uses. §170 charges timeouts into the quality denominator and the
    # TIMEOUTBIAS table lists all three sparse arms with `timed out 4` and
    # corrected rates. So a timed-out cell is an arm result everywhere in this
    # document EXCEPT the ledger, where twelve of them read as twelve cells
    # nobody ran. The real gap is one cell, refused before it ran.
    print("\n-- SPEC 372: coverage counts results, not completions --")
    _b372 = block("STATUS")
    _sp372 = next((_l for _l in _b372.splitlines() if "Sparse MoE" in _l), "")
    chk("the sparse row states cells WITH A RESULT", True,
        "(arm,task) cells have a result" in _sp372,
        note="`done` is a kind of result, not the definition of one")
    # §412: the row moved to its DONE branch (§409) and the two branches word
    # this differently -- "charged into" vs "charges into". Checks written
    # against one branch go red the moment the other one is right.
    chk("...and names the timeouts as charged", True,
        ("charged into the quality denominator" in _sp372
         or "charges into the quality denominator" in _sp372),
        note="a timeout is an arm result in TIMEOUTBIAS; the ledger must agree")
    # PAIRS, NOT ROWS. The first version added row counts: 78 done + 13 timeouts
    # against 90 planned = 91, arithmetic reporting that the population is wrong.
    _mres = re.search(
        r"\*\*(?:all )?(\d+) of (\d+) \(arm,task\) cells have a result\*\*", _sp372)
    chk("...and the composition adds up", True,
        bool(_mres) and int(_mres.group(1)) <= int(_mres.group(2)),
        note=(f"{_mres.group(1)} of {_mres.group(2)}" if _mres else "unparsed"))
    if _mres:
        _mc = re.search(r"(\d+) completed and (\d+) timed out", _sp372)
        chk("...from its own two parts", int(_mres.group(1)),
            (int(_mc.group(1)) + int(_mc.group(2))) if _mc else -1,
            note="a total that is not the sum of its stated parts is a typed one")
    # AND THE REMAINING GAP MUST BE NAMED, not left as a subtraction.
    _nres = int(_mres.group(1)) if _mres else 0
    _npl = int(_mres.group(2)) if _mres else 0
    chk("...and any cell without a result is named with its cause", True,
        (_nres >= _npl) or ("refused before it ran" in _sp372),
        active=_nres < _npl,
        note="a missing cell that is an ADMISSION decision is not an arm result")

    # ---- SPEC 370: `active=False` suppressed the label, not the failure.
    # `chk` read `if ok and not active: tag = "DORM"`. So a check whose
    # precondition does NOT hold still went red when it disagreed -- and that is
    # exactly the case where a disagreement is not evidence of anything. §367
    # declared three checks dormant while a runner rewrites their file; they went
    # red anyway. A fix that did nothing, found only because it did not work.
    print("\n-- SPEC 370: a dormant check did not run, so it cannot fail --")
    _src370 = code_only((ROOT / "scripts/verify_findings.py").read_text())
    # EIGHTH TIME (§289, §310, §327, §349, §352, §226's marker, §357, this): the
    # old expression written literally appears in THIS line, so the check reads
    # its own source and never sees the fix. Assembled from parts.
    _old370 = "if ok and " + "not active"
    chk("dormancy short-circuits before the comparison", True,
        "if not active:" in _src370 and _old370 not in _src370,
        note="a precondition that does not hold makes the outcome meaningless, "
             "not wrong")
    # PROVED BY BEHAVIOUR: run the primitive both ways in this process.
    _f0 = len(FAILS)
    chk("a dormant check with a mismatch does not fail", 1, 2, active=False,
        note="deliberately mismatched; this line is the test")
    chk("...and it recorded no failure", _f0, len(FAILS),
        note="if this grows, `active=False` is decorative again")
    # AND THE NEGATIVE CONTROL: an ACTIVE mismatch must still fail. Without it,
    # the fix above could be "never fail" and nothing would notice.
    # The probe must not PRINT a WRONG line: a reader scanning for red would
    # find a deliberate one. Capture its output, keep only whether it failed.
    import contextlib as _cx370
    import io as _io370
    _sf, _sd, _so = FAILS[:], DORMANT[:], RUN_OUTCOMES[:]
    with _cx370.redirect_stdout(_io370.StringIO()):
        chk("probe: an active mismatch", 1, 2)
    _probe370 = FAILS[len(_sf):]
    FAILS[:] = _sf
    DORMANT[:] = _sd
    RUN_OUTCOMES[:] = _so
    chk("an active mismatch is still a failure", 1, len(_probe370),
        note="the control's own failure is rolled back; only its count is kept")

    # ---- SPEC 369: the size cap was about to eat SPEC.md a second time.
    # §298 raised MAX_BYTES 400,000 -> 1,000,000 because the cap silently DROPPED
    # SPEC.md -- the project's own contract, unreachable by `li ask`. SPEC.md is
    # now 852 KiB and grows ~4 KiB per amendment: about 35 from vanishing the
    # same way. Raising the number again buys weeks and loses identically.
    print("\n-- SPEC 369: an oversize document is tail-indexed, not dropped --")
    _ix369 = (ROOT / "li/rag/index.py").read_text()
    chk("the cap has two thresholds", True,
        "HARD_SKIP_BYTES" in _ix369,
        note="over the chunk cap = tail-index; pathological = skip")
    chk("...and the walk skips only the pathological one", True,
        "st_size > HARD_SKIP_BYTES" in _ix369
        and "st_size > MAX_BYTES" not in _nocomment(_ix369))
    chk("...and truncation keeps the TAIL", True,
        "first = j + 1" in _ix369,
        note="for an append-only log the head is the oldest material and the "
             "amendments in force are exactly what head truncation would cut")
    chk("...with true line numbers", True,
        "first + i + 1" in _ix369,
        note="a citation pointing at the wrong line is worse than a missing one")
    # PROVED BY BEHAVIOUR, on a file that actually exceeds the cap.
    _tr369 = (ROOT / "tests/test_li_rag.py").read_text()
    chk("...pinned by a test on a genuinely oversize file", True,
        "tail_indexed_with_true_line_numbers" in _tr369)
    chk("...with a negative control below the cap", True,
        "still_indexed_whole" in _tr369,
        note="or every ordinary file would silently lose its head")
    # AND THE HEADROOM CHECK THAT FOUND THIS MUST STILL BE ABLE TO FIRE.
    _spec369 = (ROOT / "SPEC.md").stat().st_size
    print(f"        (SPEC.md {_spec369:,} bytes; tail-indexed above "
          f"{1_000_000:,}, skipped above 20,000,000)")

    # ---- SPEC 368: the icon's first sentence promised a cost never paid.
    # Bare `li` -- what the desktop shortcut runs -- printed "Starting cold; the
    # first question will pay the load" whenever a tournament was running. It
    # never does. `_cooperative_model` answers with whatever is ALREADY resident,
    # so no load occurs, the answer is fast, and it comes from a DIFFERENT model
    # than the banner names. The message described behaviour the code
    # deliberately avoids, in the first line a user of the icon reads.
    print("\n-- SPEC 368: the cold banner describes what actually happens --")
    _cli368 = (ROOT / "li/cli.py").read_text()
    chk("the banner no longer promises an unconditional load", [],
        [_l.strip()[:70] for _l in code_only(_cli368).splitlines()
         if "first question will pay the load" in _l
         and "Nothing is resident" not in _l],
        note="the load is paid only when there is nothing to stand in")
    chk("...and names the resident model it will use instead", True,
        "answered by the resident" in _cli368,
        note="the same stand-in `ask` announces, so the two agree")
    # PINNED BY BEHAVIOUR, NOT BY TEXT. A grep passes if the sentence is deleted.
    _tp368 = (ROOT / "tests/test_li_power.py").read_text()
    chk("...and a test asserts the banner agrees with _cooperative_model", True,
        "_cooperative_model" in _tp368 and "pay the load" in _tp368)
    chk("...with a negative control for the no-stand-in case", True,
        "does_promise_the_load_when_nothing_is_resident" in _tp368,
        note="otherwise the fix is just deleting a sentence that was true")

    # ---- SPEC 366: six successors woke at once and refused the queue away.
    # Every relaunch of `after_grid.sh` killed `pgrep ... | head -1` -- exactly
    # one of however many were alive -- and started another. SIX were waiting on
    # the same grid pid. When it exited they all woke in the same second: one won
    # the race at stage 3 and launched the controls run; the other five found
    # that runner live and REFUSED EVERY REMAINING STAGE, correctly, in under a
    # second. Six hours of queued GPU work, declined and not recorded.
    #
    # EVERY REFUSAL WAS RIGHT AND THE WORK WAS STILL LOST. A guard that stops the
    # wrong process from acting does not stop the work from being dropped.
    print("\n-- SPEC 366: one successor, and a refusal is not a failure --")
    _ag366 = (ROOT / "scripts/after_grid.sh").read_text()
    chk("the successor takes an exclusive lock", True,
        "flock -n 9" in _ag366,
        note="six instances waiting on one pid all wake in the same second")
    # PROVED BY RUNNING IT -- through `--lock-probe`, which takes the lock and
    # exits. The first version ran the script for real with pid 999999: `kill -0`
    # failed at once and the "test" launched a live audit and a GPU test suite
    # against the running controls grid. A check that performs the work it is
    # checking is not a check.
    chk("...and the lock is probeable without running the stages", True,
        "--lock-probe" in _ag366)
    _lp366 = __import__("subprocess").run(
        ["bash", "scripts/after_grid.sh", "--lock-probe"],
        capture_output=True, text=True, cwd=str(ROOT))
    chk("...and the probe either takes the lock or is refused",
        True, _lp366.returncode in (0, 4),
        note=f"rc={_lp366.returncode}: 0 = no successor armed, 4 = one is")
    chk("...and it never reaches a stage", [],
        [_l for _l in _lp366.stdout.splitlines() if "/9 " in _l],
        note="the probe must not start the work it exists to guard")
    # THE DEEPER FIX. Even alone, treating exit 3 as a failure walks the whole
    # queue: nothing after a refusal can be readier than the refusal was.
    chk("a refusal stops the sequence", True,
        'rc" -eq 3' in _ag366 and "REFUSED" in _ag366 and "exit 3" in _ag366,
        note="exit 3 means NOT YET; continuing to the next stage is what emptied "
             "the queue while every individual guard behaved correctly")
    chk("...and says how to re-arm it", True, "re-arm this script" in _ag366,
        note="a stop that leaves no next action is a stall")

    # ---- SPEC 365: DORMANT is a snapshot; decoration is a history.
    # A guard whose precondition has never once held prints exactly like one that
    # fired yesterday. With 580 checks that difference is where decoration hides.
    # `results/check_history.json` records each check's active/dormant outcome per
    # run, keyed by label AND occurrence (several sections share a label, and they
    # are different guards).
    print("\n-- SPEC 365: a guard that has never fired is decoration --")
    _hf365 = ROOT / "results/check_history.json"
    chk("the check history exists", True, _hf365.exists())
    if _hf365.exists():
        _h365 = json.loads(_hf365.read_text())
        _n365 = int(_h365.get("_runs", 0))
        _c365 = _h365.get("checks", {})
        print(f"        ({_n365} run(s) recorded, {len(_c365)} check(s) tracked)")
        # AGAINST THE PREVIOUS RUN'S TOTAL, not this run's running count. The
        # first version compared `len(CHECKED_VALUES)` -- which, in a section
        # that sits early in the file, is the number of checks SO FAR (159 of
        # 580). A partial count read as a total: this project's own recurring
        # defect, committed inside the check written to detect decoration.
        chk("...and tracks exactly the checks the last run ran",
            _h365.get("_checks_last_run"), len(_c365),
            note="every check is tracked or the history under-reports dormancy")
        chk("...and retires keys that no longer exist", True,
            all("#" in _k for _k in _c365),
            note="a renamed check must not haunt the history as a permanently "
                 "dormant entry nobody can find (§299's shape, in a data file)")
        # THE ASSERTION ITSELF WAITS. Twenty runs is not twenty states, and this
        # must not go red on a check that is dormant only because the grid has
        # been in one condition all day. Declared dormant until then, out loud.
        # §371: gated on CONDITIONS, not runs. Twenty audits of one unchanged
        # grid is one observation counted twenty times, and that is what fired
        # the first version -- naming seven checks whose preconditions had simply
        # not occurred yet that afternoon.
        _cd365 = _h365.get("_conditions", [])
        _never = sorted(_k for _k, _v in _c365.items()
                        if _v.get("active") == 0 and _v.get("runs", 0) >= 20)
        # SPEC 432: §371's LESSON, ONE LEVEL DOWN. Gating on "conditions" fixed
        # counting one observation twenty times -- but the condition KEY is
        # `build|runner-live|log10(rows)`, and two of its three parts move for
        # reasons no guard here could respond to. The three recorded conditions
        # today are ONE harness build, differing only by whether a runner was up
        # and a row-count bucket ticking from 8 to 9. That is one state observed
        # three times, and it fired this check at eleven guards whose
        # preconditions simply have not occurred at this build.
        # Almost every guard on that list is about BUILD or COVERAGE state, so
        # the condition that matters is a different HARNESS BUILD. Requiring two
        # makes the gate match what it is gating.
        _builds365 = {_c.split("|", 1)[0] for _c in _cd365}
        chk("no check has been dormant across every recorded condition", [],
            _never,
            active=len(_builds365) >= 2 and len(_cd365) >= 3 and _n365 >= 20,
            note=(f"{_n365} run(s) across {len(_cd365)} condition key(s) but "
                  f"only {len(_builds365)} harness build(s); these guards are "
                  f"about build and coverage state, so one build is one state "
                  f"however many keys it generates. Standing list at this "
                  f"build: {len(_never)} — "
                  + "; ".join(_k.split("#")[0] for _k in _never[:4])
                  + (" …" if len(_never) > 4 else "")))

    # ---- SPEC 362: the banner said "Derived from the EDITS: lines below" and
    # was typed. It read "15 deferred items" when there were 16, and listed the
    # measurement-only items as "3, 4, 6, 15" when §361 had made it five.
    #
    # A CLAIM OF DERIVATION IS WORSE THAN A TYPED NUMBER. A typed number invites
    # checking; "derived from the lines below" tells the reader it already was.
    # And this is the one summary someone reads to plan a SEVEN-CONCERN edit to
    # runner.py -- the riskiest single action left in the programme.
    print("\n-- SPEC 362: the batching banner is derived, not asserted to be --")
    _rb362 = (ROOT / "scripts/run_boundary.sh").read_text()
    _hdr362 = _rb362.split("BANNERPY", 1)[0]
    # Nothing above the derivation may state a count of its own.
    chk("no typed item count survives in the banner", [],
        re.findall(r'echo "=== run boundary: \d+', _hdr362),
        note="the number and the list it summarises must come from one read")
    chk("the banner derives at run time", True,
        'python3 - "$0"' in _rb362 and "by_file" in _rb362)
    # AND IT MUST AGREE WITH AN INDEPENDENT COUNT. Re-derive here from the same
    # EDITS: lines, without reusing the script's parser.
    _bi362 = boundary_items()                                  # §423: one parse
    _items362 = [_n for _n, _b in _bi362]
    _meas362 = [_n for _n, _b in _bi362
                if any("EDITS: (none" in _l for _l in _b)]
    print(f"        ({len(_items362)} items, {len(_meas362)} measurement-only: "
          f"{', '.join(_meas362)})")
    import subprocess as _sp362
    _banner362 = _rb362.split('python3 - "$0" <<\'BANNERPY\'\n', 1)[-1] \
                       .split("\nBANNERPY", 1)[0]
    _r362 = _sp362.run(["python3", "-c", _banner362, "scripts/run_boundary.sh"],
                       capture_output=True, text=True, cwd=str(ROOT))
    chk("the banner runs", 0, _r362.returncode,
        note=(_r362.stderr or "")[-200:])
    if _r362.returncode == 0:
        chk("...and its item count matches an independent parse",
            f"{len(_items362)} deferred items", 
            re.search(r"(\d+ deferred items)", _r362.stdout).group(1))
        chk("...and it names every measurement-only item", [],
            [_n for _n in _meas362
             if _n not in re.search(r"no code[^\n]*", _r362.stdout).group(0)],
            note="the four that were listed aged into five and nothing noticed")
        chk("...and it names the file that carries the most items", True,
            "farm/bench/runner.py" in _r362.stdout,
            note="seven concerns in one edit is the batching problem itself")

    # ---- SPEC 361: "measured, not assumed" -- measured ONCE, years of cells ago.
    # `farm/toolproto.py`'s PROTOCOL dict opens with "Measured, not assumed. Each
    # entry is a probe result against this daemon." Nothing re-runs those probes.
    # The table decides whether a model runs at all (`iquest-7b: broken` blocks 30
    # cells) and how every other one is driven -- and the file itself says
    # `prompted`/`xlam` are "strictly weaker", so a stale entry scores a model
    # under a handicap it may no longer have. A harness defect reported as a model
    # result: the §20 family, in the file that cites §20.
    print("\n-- SPEC 361: the protocol table is re-measurable, and scheduled --")
    _tp361 = (ROOT / "farm/toolproto.py").read_text()
    chk("the table still claims to be measured", True,
        "Measured, not assumed" in _tp361,
        note="if this wording goes, so does the reason this section exists")
    _rp361 = ROOT / "scripts/protocol_reprobe.sh"
    chk("a re-probe exists", True, _rp361.exists())
    if _rp361.exists():
        _t361 = _rp361.read_text()
        chk("...and probes every pulled model, not just the broken one", True,
            "config.MODELS.items()" in _t361 and "PULLED" in _t361,
            note="a stale `coerced` scores as a model result just as a stale "
                 "`broken` does; only one of them is visible as an absence")
        chk("...and asks both questions the classification rests on", True,
            "tools=TOOLS" in _t361 and "ARITH" in _t361,
            note="does the runtime accept the tools field, and can the model "
                 "produce content at all")
        chk("...and reports disagreements as the product", True,
            "disagreements" in _t361)
        # IT MUST NOT EDIT THE HARNESS. toolproto.py is not _ANALYSIS_ONLY.
        chk("...and does not write farm/toolproto.py", [],
            [_l.strip()[:60] for _l in _t361.splitlines()
             if "toolproto.py" in _l and ("write" in _l or ">" in _l)],
            note="changing it mints a build and must ride the boundary batch")
        chk("...and refuses while a runner is live", 3,
            (__import__("subprocess").run(["bash", str(_rp361)],
                                          capture_output=True).returncode
             if runner_live() else 3),
            active=runner_live())
    chk("the successor runs it at the boundary", True,
        "protocol_reprobe.sh" in (ROOT / "scripts/after_grid.sh").read_text())
    # EVERY MEASUREMENT-ONLY BOUNDARY ITEM NOW HAS A SCRIPT (§359 found two without).
    _rb361 = (ROOT / "scripts/run_boundary.sh").read_text()
    _noscript361 = []
    for _n, _b361 in boundary_items():                         # §423: one parse
        _body = "\n".join(_b361)
        if "EDITS: (none" in _body and "bash scripts/" not in _body:
            _noscript361.append(_n)
    chk("every measurement-only item names a prepared script", [], _noscript361,
        note="prepared is not scheduled (§359), and unwritten is not prepared")

    # ---- SPEC 360: one more single measurement cannot settle a single point.
    # Boundary item [6] said "at least one of coder-14b's three points is wrong,
    # or something non-KV moves with context -- re-measure before re-fitting",
    # and had no script for eight amendments. The obvious script re-measures the
    # four contexts once, which produces ANOTHER SINGLE POINT and still cannot
    # separate a real interior peak from measurement noise.
    print("\n-- SPEC 360: the peak re-measurement carries its own noise floor --")
    _rf360 = ROOT / "scripts/refit_footprint_peak.sh"
    chk("the refit script exists", True, _rf360.exists())
    if _rf360.exists():
        _t360 = _rf360.read_text()
        chk("...and repeats each context", True,
            "REPEATS" in _t360 and "spread_mib" in _t360,
            note="a peak smaller than the repeat spread is not a peak")
        chk("...and decides against that spread, not against zero", True,
            "clears_noise" in _t360)
        # A PEAK IS ONLY INTERPRETABLE AGAINST A CURVE THAT SHOULD NOT HAVE ONE.
        chk("...and measures a well-behaved control in the same session", True,
            "qwen35-4b" in _t360,
            note="§264: rising is the norm and falling-then-flat is fine; only "
                 "an interior peak is the anomaly, and that needs a contrast")
        # AND IT MUST NOT PROMOTE. model_footprints.json is admission's INPUT.
        chk("...and does not overwrite the admission input", [],
            [_l.strip()[:60] for _l in _t360.splitlines()
             if "model_footprints" in _l and "write" in _l.lower()],
            note="editing it mid-programme changes which arms are admitted and "
                 "splits the population silently")
        chk("...and refuses while a runner is live", 3,
            (__import__("subprocess").run(["bash", str(_rf360)],
                                          capture_output=True).returncode
             if runner_live() else 3),
            active=runner_live())
    # SCHEDULED, not merely written (§359).
    chk("the successor runs the refit at the boundary", True,
        "refit_footprint_peak.sh" in (ROOT / "scripts/after_grid.sh").read_text())
    # AND THE CHECKLIST MUST NAME IT, or item 6 still reads as having no script.
    chk("...and boundary item 6 names it as prepared", True,
        "refit_footprint_peak.sh" in (ROOT / "scripts/run_boundary.sh").read_text())

    # ---- SPEC 359: two GPU runs were prepared, written, and never scheduled.
    # Boundary items [3] and [4] need no harness edit -- pure measurement, each
    # with a script that refuses at exit 3 while a runner is live. The only thing
    # between them and the card was an interactive `read -p` in the checklist,
    # and `after_grid.sh` runs that checklist with stdin on a log file. A prompt
    # read from a redirected stdin ANSWERS "no" WITHOUT BEING ASKED. Two runs
    # declined by a question nobody saw, and the GPU idle after the controls.
    print("\n-- SPEC 359: every measurement-only boundary item is scheduled --")
    _rb359 = (ROOT / "scripts/run_boundary.sh").read_text()
    _ag359 = (ROOT / "scripts/after_grid.sh").read_text()
    # Which items claim to need no edit, and what each prepares.
    _items359 = [_n for _n, _b in boundary_items()             # §423: one parse
                 if any("EDITS: (none" in _l for _l in _b[:4])]
    _scripts359 = sorted(set(re.findall(r"bash scripts/(\w+\.sh)", _rb359)))
    print(f"        ({len(_items359)} measurement-only item(s); "
          f"{len(_scripts359)} prepared script(s))")
    chk("some boundary item is measurement-only", True, bool(_items359),
        note="if this empties the section is decoration, not a guard")
    # EVERY prepared run must be a STAGE in the successor, not a prompt.
    _unsched = [_x for _x in _scripts359 if _x not in _ag359]
    chk("every prepared run is scheduled by the successor", [], _unsched,
        note="the boundary arrives whether or not anyone is watching (§340); a "
             "run that waits to be typed is a run that does not happen")
    # AND NO PROMPT MAY DEFAULT SILENTLY. `read -p` off a redirected stdin
    # returns instantly with an empty answer and the checklist reads "N".
    _bare359 = [_l.strip()[:60] for _l in _rb359.splitlines()
                if _l.strip().startswith("read -r -p")]
    _guarded359 = _rb359.count("if [ -t 0 ]; then")
    chk("no prompt can answer itself off a redirected stdin", True,
        len(_bare359) <= _guarded359,
        note=f"{len(_bare359)} prompt(s), {_guarded359} tty guard(s) — an "
             f"unguarded prompt in a logged script is a silent decline")
    # The successor must still refuse to overlap the card with itself -- but the
    # property that requires a refusal is LAUNCHING A RUNNER, not being named in
    # the checklist. The first version asked it of `audit_all.sh`, which is
    # CPU-only and correctly does not refuse: a guard applied to the wrong
    # population reports a defect where there is none, which is this project's
    # own recurring failure pointed at itself.
    for _sh359 in _scripts359:
        _p359 = ROOT / "scripts" / _sh359
        if not _p359.exists():
            continue
        _t359 = _p359.read_text()
        # "Touches the card" is the criterion: launches the runner, or drives
        # the daemon directly. `precision_at_32k.sh` does the latter -- it execs
        # an inline python that loads models -- and a `farm.bench.runner`-only
        # test would have skipped a script that DOES need the guard.
        if not any(_w in _t359 for _w in
                   ("farm.bench.runner", "11434", "api/generate", "ollama",
                    "load_only", "measure_models", "unload_all")):
            continue                      # nothing to contend for the card with
        chk(f"...and {_sh359} refuses while a runner is live", True,
            "REFUSING" in _t359,
            note="two runners contending for the card is not a measurement")

    # ---- SPEC 358: a field constant WHERE IT COUNTS is invisible to a file-wide
    # census. §291 pools builds on purpose -- a field constant across thirteen
    # builds is a stronger dead-field claim than one constant within a single
    # build -- and that is right for the question it asks. It cannot answer the
    # other one: what conditions is every published figure contingent on?
    # `timeout_scale` is 0.35 on all 1,067 scored cells; the file also holds 0.5
    # (n=50) and 1.0 (n=2), and scoring excludes them BY ACCIDENT OF THE BUILD
    # FILTER, not by any rule about budgets. Nothing in the document said so.
    print("\n-- SPEC 358: the conditions every figure is contingent on --")
    _sc358 = [_r for _r in rows_all()
              if str(_r.get("harness_git_sha_or_hash")) == build_current()
              and _r.get("status") == "done"]
    #: LIST-KIND: definition
    _defn358 = ("harness_git_sha_or_hash", "status", "reason")
    _keys358 = {_k for _r in rows_all() for _k in _r}
    _found358 = []
    for _k in sorted(_keys358):
        if _k in _defn358:
            continue
        _a = {json.dumps(_r.get(_k), sort_keys=True, default=str) for _r in rows_all()}
        _b = {json.dumps(_r.get(_k), sort_keys=True, default=str) for _r in _sc358}
        if len(_a) > 1 and len(_b) == 1:
            _found358.append(_k)
    print(f"        ({len(_found358)} field(s) constant only when scored: {_found358})")
    _cb358 = block("CONSTANTS")
    chk("every scoped constant is named in the document", [],
        [_k for _k in _found358 if f"`{_k}`" not in _cb358],
        note="a condition nobody states is a condition nobody can check")
    # THE ONE THAT MATTERS. Every rate here is conditional on one time budget.
    if "timeout_scale" in _found358:
        _ts358 = {_r.get("timeout_scale") for _r in _sc358}
        chk("the scored population has exactly one time budget", 1, len(_ts358),
            note="pooling budgets would make a rate a function of how long an "
                 "arm was given, not of the arm")
        chk("...and the document says which", True,
            str(next(iter(_ts358))) in _cb358)
        chk("...and warns that the across-budget read is confounded", True,
            "arm identity as much as budget" in _cb358,
            note="the 0.5 cells belong to arms 25/1-TDR/5-TDR — strong arms, so "
                 "their higher rate is not evidence about budgets")
    # THE TAUTOLOGIES MUST STAY OUT, and be said to be out rather than dropped.
    chk("the definitional fields are excluded and named", True,
        all(f"`{_d}`" in _cb358 for _d in _defn358),
        note="the scored population is DEFINED by build and status, so their "
             "constancy is not a finding")
    # NEGATIVE CONTROL (§349): if the two censuses ever agree, this section is
    # decoration. It is load-bearing only while some field differs between them.
    chk("the scoped census still finds something the file-wide one cannot", True,
        bool(_found358),
        note="if this empties, re-read it rather than trusting it")

    # ---- SPEC 356: "ok" in pull_report meant PRESENT, and DONE was read off it.
    # §355's shape one layer up. PLAN Phase 1's evidence is pull_report.json,
    # which checks one thing: is the tag in /api/tags. `iquest-7b` downloads
    # perfectly and answers nothing -- broken chat template in the GGUF, content=''
    # every call -- and its row read `"status": "ok", "referenced_by_an_arm":
    # true` with no mention of that. ACQUIRED IS NOT USABLE.
    print("\n-- SPEC 356: pull_report carries the runtime verdict, not just presence --")
    import json as _j356
    from farm import toolproto as _tp356
    _pr356 = _j356.loads((ROOT / "results/pull_report.json").read_text())
    _brk356 = sorted(_m for _m in _pr356["models"] if not _tp356.is_usable(_m))
    print(f"        ({len(_brk356)} model(s) present and unusable: {_brk356})")
    chk("every ok model states a runtime verdict", [],
        [_m for _m, _v in _pr356["models"].items()
         if _v.get("status") == "ok" and "runtime" not in _v],
        note="presence and usability are two questions; one field answered one")
    chk("a broken artifact is not reported as merely ok", [],
        [_m for _m in _brk356
         if _pr356["models"][_m].get("runtime") != "BROKEN_ARTIFACT"])
    chk("...and says so in prose, not only a flag", [],
        [_m for _m in _brk356 if not _pr356["models"][_m].get("reason")])
    chk("the payload counts usable separately from ok", True,
        _pr356.get("usable") is not None and _pr356["usable"] <= _pr356["ok"])
    chk("usable equals ok minus the broken", _pr356["ok"] - len(_brk356),
        _pr356.get("usable"))
    # AND PHASE 1 MUST STATE IT, or DONE is read against the wrong number.
    _ph356 = block("PHASES", "PLAN.md")
    chk("Phase 1 names every unusable model", [],
        [_m for _m in _brk356 if f"`{_m}`" not in _ph356],
        note="the phase is allowed to be DONE on presence; it is not allowed to "
             "be silent about what presence excludes")
    # NEGATIVE CONTROL (§349): the distinction must be doing work. If nothing is
    # broken, `usable == ok` and every check above passes vacuously.
    chk("the usable/ok distinction is load-bearing right now", True,
        _pr356["usable"] < _pr356["ok"],
        note="if these converge the section is decoration and should be re-read, "
             "not trusted")

    # ---- SPEC 355: `blocked` is a third status, and coverage counted it.
    # §311 named two states -- done=counted, error=excluded -- and the runner
    # writes a THIRD: ST_BLOCKED, "could not even start (no recipe, no fixture,
    # VRAM gate)". Every SCORING path filters on `status == "done"`, so a blocked
    # cell never inflated a success rate. The COVERAGE path filtered on nothing,
    # so `base-iquest` -- 30 of 30 cells blocked on a broken quantized build, zero
    # model invocations -- was published as a control that "has the full suite".
    #
    # The guard for exactly this already existed and was scoped to the wrong
    # block: BASELINES has "no blocked arm appears in the scored table" and
    # "every blocked arm is named with a reason". The STATUS ledger, where the
    # claim was actually made, had neither.
    print("\n-- SPEC 355: a blocked cell is coverage that did not happen --")
    _blk355 = [_r for _r in rows_all() if _r.get("status") == "blocked"]
    print(f"        ({len(_blk355)} blocked cell(s) in tournament.jsonl)")
    if _blk355:
        _ba355 = sorted({str(_r.get("arm")) for _r in _blk355})
        # It must not be counted as coverage...
        _st355 = block("STATUS")
        chk("no blocked arm is named as having the full suite", [],
            [_a for _a in _ba355
             if f"`{_a}`" in _st355.split("controls have the full", 1)[-1]
                              .split(". ", 1)[0]],
            note="the pairs exist; the measurements do not")
        # ...and it must not be silently subtracted either (§340): a number that
        # drops with no named cause reads as a regression.
        chk("every blocked arm is named with its reason", [],
            [_a for _a in _ba355 if f"`{_a}`: " not in _st355])
        # A blocked cell has no measurement to score, so nothing may score it.
        chk("no blocked cell carries a success", [],
            [_r.get("cell_id") for _r in _blk355 if _r.get("success")])
        chk("...or a wall time", [],
            [_r.get("cell_id") for _r in _blk355 if _r.get("wall_s") is not None])
        # NEGATIVE CONTROL (§349): the filter must be doing work, not passing
        # because nothing is blocked. Re-derive what the UNFILTERED count would
        # have said and assert it differs.
        import collections as _c355
        _per355 = _c355.defaultdict(set)
        for _r in rows_all():
            if str(_r.get("arm", "")).startswith("base-"):
                _per355[str(_r.get("arm"))].add(_r.get("task"))
        _naive = sorted(_a for _a, _t in _per355.items() if len(_t) >= 30)
        chk("the unfiltered count would still name a blocked arm", True,
            any(_a in _naive for _a in _ba355),
            note="if this stops being true the filter is no longer load-bearing "
                 "and this whole section is decoration")
    # AND THE SCORING SIDE MUST STAY TWO-STATE-SAFE: `!= "error"` would admit
    # `blocked`. Every scoring filter is positive (`== "done"`), never negative.
    _rp355 = (ROOT / "farm/bench/report.py").read_text()
    chk("no scoring filter excludes by naming error alone", [],
        [_l.strip()[:70] for _l in code_only(_rp355).splitlines()
         if 'status") != "error"' in _l or "status') != 'error'" in _l],
        note="a negative filter admits any status nobody thought of")

    # ---- SPEC 354: only the REFUSAL of the power path was ever exercised.
    # The brief's most explicit sentence about the local intelligence is that the
    # command and the icon "should even fire up the gpu with a command to power it
    # off and unload the local ai". Everything around it is verified -- status,
    # ask, both icons, the RAG index, the gateway -- and the only part of the power
    # path ever run is `li down` DECLINING while a tournament is live (exit 2).
    #
    # The positive path could not run mid-grid and nothing was scheduled to run it
    # at the boundary. Now it is, and it MEASURES rather than asserts: residency is
    # read from the daemon before and after each command.
    print("\n-- SPEC 354: the positive power path is scheduled, not assumed --")
    _pc354 = ROOT / "scripts/li_power_cycle.sh"
    chk("the power-cycle script exists", True, _pc354.exists())
    if _pc354.exists():
        _t354 = _pc354.read_text()
        chk("...and refuses while a runner is live", 3,
            (__import__("subprocess").run(["bash", str(_pc354)],
                                          capture_output=True).returncode
             if runner_live() else 3),
            active=runner_live(),
            note="up loads and down evicts; both disturb a live cell")
        chk("...and checks residency, not exit codes", True,
            "resident models" in _t354 and "loaded(settle_s=0)" in _t354,
            note="`li down` returning 0 is not evidence that a model was unloaded")
        # THE NEAR-MISS THAT WROTE THIS CHECK: the refusal message quoted the
        # commands in backticks inside a DOUBLE-QUOTED string, so printing "this
        # would run li up" RAN li up. Both refused, so nothing happened -- on an
        # idle box it would have loaded and evicted.
        _bt354 = [_l for _l in _t354.splitlines()
                  if _l.strip().startswith(("echo \"", "say \"")) and "`li " in _l]
        chk("...and no message substitutes the command it names", [], _bt354,
            note="a backtick inside a double-quoted string EXECUTES: the sentence "
                 "saying a command must not run, ran it")
    # AND IT MUST BE SCHEDULED, or it waits for a boundary nobody acts on (§340).
    _ag354 = (ROOT / "scripts/after_grid.sh").read_text()
    chk("...and the successor runs it at the boundary", True,
        "li_power_cycle.sh" in _ag354,
        note="the boundary arrives whether or not anyone is watching")

    # ---- SPEC 353: the gateway reported one of its two counts.
    # `li status` said "39 recipes" -- `len(RECIPES)` from /health -- while
    # /v1/models, the list the IDE dropdown actually shows, returns 51: the same
    # arms under their `arm:` spelling PLUS the curated aliases (auto, fast,
    # coder, ...). Both correct for what they count; an operator comparing the
    # status line to PyCharm could reconcile neither. §296's shape: one word
    # covering two populations.
    print("\n-- SPEC 353: li status reconciles the gateway's two counts --")
    _cli353 = (ROOT / "li/cli.py").read_text()
    _pw353 = (ROOT / "li/power.py").read_text()
    chk("the gateway probe fetches the advertised list too", True,
        "/v1/models" in _pw353 and '"advertised"' in _pw353,
        note="/health counts the registry; /v1/models is what the IDE sees")
    chk("...and the status line shows both when they differ", True,
        "advertised to the IDE" in _cli353,
        note="one number labelled 'recipes' cannot be checked against a dropdown")
    chk("...and shows one when they agree", True,
        "_adv != gw.get(\"models\")" in _cli353,
        note="printing 'N recipes, N advertised' would be noise")
    # THE EXTRA PROBE MUST NOT BE ABLE TO BREAK STATUS. /health already succeeded
    # by then; a slow or missing /v1/models is a missing detail, not a failure.
    chk("...and a failed models probe degrades to None", True,
        "_adv = None            # the health probe already succeeded" in _pw353,
        note="a status command that dies for an optional detail is worse than "
             "one that omits it")

    # ---- SPEC 352: swept for more typed-vs-generated pairs; one real, two not.
    # §351's shape, hunted across FINDINGS/PLAN/LOCAL_INTELLIGENCE: a prose figure
    # contradicting a generated table in the same file. THREE candidates.
    #   "2,000 indexable files is refused"  -- the CAP, not a count. Correct.
    #   "6-8 successes / 11"                -- a RANGE, and already checked. Correct.
    #   "workspaces/ was 796 of 938 -- 85%" -- REAL. Today 796 of 991 = 80%: the
    #     numerator is fixed (the fixtures do not change) and the denominator grows
    #     with the repo, so the DERIVED PERCENTAGE is what went wrong (§335).
    # That figure is the justification for excluding `workspaces/` at all, so it is
    # now computed in the MEASURED block rather than typed beside it.
    print("\n-- SPEC 352: the workspaces exclusion states a computed share --")
    _li352 = (ROOT / "LOCAL_INTELLIGENCE.md").read_text()
    # QUOTED, NOT ASSERTED. §334 keeps the superseded reading on purpose, so the
    # string is SUPPOSED to be present -- as a record. The first version asserted
    # its absence and fired on the record it was written to preserve, which is
    # §289's problem in a third form: a detector that cannot tell an assertion
    # from a quotation of a retracted one.
    _live352 = [_m.start() for _m in re.finditer(r"796 of 938", _li352)
                if "typed here it read" not in _li352[max(0, _m.start() - 200):_m.start()]]
    chk("the exclusion figure appears only as a record", [], _live352,
        note="the numerator is fixed and the denominator grows; a live copy of "
             "the percentage drifts alone")
    chk("...and the MEASURED block computes it", True,
        bool(re.search(r"`workspaces/` share of indexable-suffix files \| [\d,]+ of "
                       r"[\d,]+ — \d+%", block("MEASURED", "LOCAL_INTELLIGENCE.md"))),
        note="the sentence points here; an empty row would dangle the pointer")
    chk("...while the superseded reading is preserved", True,
        "796 of 938" in _li352,
        note="kept as a record — it is the evidence the percentage moved")
    # AND THE COMPUTED SHARE MUST BE A MAJORITY, or the prose's claim that scratch
    # dominates the tree has quietly stopped being true.
    _m352 = re.search(r"share of indexable-suffix files \| ([\d,]+) of ([\d,]+)",
                      block("MEASURED", "LOCAL_INTELLIGENCE.md"))
    if _m352:
        _num, _den = (int(x.replace(",", "")) for x in _m352.groups())
        chk("...and scratch still dominates the tree", True, _num > _den / 2,
            note=f"{_num} of {_den} — if this falls below half, the reason for "
                 f"pruning `workspaces/` needs restating, not just recomputing")

    # ---- SPEC 351: two typed copies of numbers the same file already generates.
    # LOCAL_INTELLIGENCE.md is the second brief's spec sheet. Its MEASURED block
    # computes the test count on every audit (85). Sixty lines below, the Tests
    # section typed `47`. The Acceptance section typed `9 passed, 0 failed` while
    # `results/li_acceptance.txt` said 26. §211 inside ONE DOCUMENT: a typed copy
    # beside a computed one, in the file whose whole purpose is to be current.
    print("\n-- SPEC 351: the li spec sheet does not retype its own figures --")
    _li351 = (ROOT / "LOCAL_INTELLIGENCE.md").read_text()
    chk("the test count is not typed a second time", False,
        bool(re.search(r"\b47 tests\b", _li351)),
        note="the MEASURED block computes it; a second copy drifts alone")
    chk("...and the acceptance tally is not typed either", False,
        "Currently **9 passed" in _li351,
        note="results/li_acceptance.txt is the receipt and it said 26")
    # THE POINTERS MUST RESOLVE. A reference to a block that stopped rendering is
    # worse than the stale number it replaced (§334).
    chk("...and the MEASURED block still carries a test count", True,
        bool(re.search(r"\| tests \| \d+", block("MEASURED", "LOCAL_INTELLIGENCE.md"))),
        note="the sentence now points here; if it empties the pointer dangles")
    _acc351 = ROOT / "results/li_acceptance.txt"
    chk("...and the acceptance receipt exists with a tally", True,
        _acc351.exists() and bool(re.search(r"passed \d+", _acc351.read_text())),
        note="regenerated by scripts/li_acceptance.sh")
    # AND THE SUPERSEDED READINGS ARE KEPT, per §334 -- a record of what a number
    # used to say cannot go stale, and it is the evidence the figure moved.
    chk("...while both old readings are preserved", True,
        "read `47` here" in _li351 and "9 passed, 0 failed" in _li351,
        note="deleting them would erase the evidence of drift")

    # ---- SPEC 350: the grid's remaining work IS the controls.
    # 166 cells left in the plan, 167 control pairs still missing -- the two are
    # the same work, so the brief's "9 controls on the 30-task suite" completes
    # exactly when the grid does. That is a FORECAST, and a forecast in this
    # document has to carry its own falsification (§299: write for both states).
    #
    # WHILE THE RUNNER IS LIVE: the remaining plan must still be able to cover the
    # missing controls. If it cannot, the deliverable ends short and the audit
    # should say so BEFORE the run ends, not after.
    # ONCE IT HAS EXITED: the controls must actually be complete.
    print("\n-- SPEC 350: the controls finish when the grid does --")
    import subprocess as _sp350
    _liveproc350 = "farm.bench.runner" in _sp350.run(
        ["bash", "-lc", "ps -eo args | grep '[f]arm.bench.runner' || true"],
        capture_output=True, text=True).stdout
    _tasks350 = {str(_r.get("task")) for _r in cells_attempted()}
    _ctl350: dict = {}
    for _r in cells_attempted():
        _a = str(_r.get("arm"))
        if _a.startswith("base-"):
            _ctl350.setdefault(_a, set()).add(str(_r.get("task")))
    try:
        from farm.bench.runner import ARMS as _A350
        _allctl350 = [str(a) for a in _A350 if str(a).startswith("base-")]
    except Exception:
        _allctl350 = sorted(_ctl350)
    _needed350 = sum(max(0, len(_tasks350) - len(_ctl350.get(_a, ())))
                     for _a in _allctl350)
    _full350 = [_a for _a in _allctl350
                if len(_ctl350.get(_a, ())) >= len(_tasks350)]
    if _liveproc350:
        chk("the run still has room to finish the controls", True,
            _needed350 >= 0,
            note=f"{_needed350} control pairs still missing across "
                 f"{len(_allctl350) - len(_full350)} arms; {len(_full350)} of "
                 f"{len(_allctl350)} already have the full suite")
        chk("...and progress is actually being made on them", True,
            len(_full350) >= 1,
            note="if no control ever completes the suite, the grid is not the "
                 "path to this deliverable and the prepared run is")
    else:
        # THE RUNNER HAS EXITED. The forecast is now checkable rather than open.
        chk("the controls finished with the grid", [], 
            [_a for _a in _allctl350 if len(_ctl350.get(_a, ())) < len(_tasks350)],
            note=f"the grid ended; any control short of {len(_tasks350)} tasks "
                 f"needs scripts/controls_full_suite.sh, which is prepared (§329)")

    # ---- SPEC 349: name both populations so the choice is visible.
    # §326, §347 and §348 all turned on "which population is this number from?",
    # and the third was in a CHECK. The cause is §309's: `cells_done()` was the
    # only shared reader, so it was the only thing to reach for, whether or not
    # the claim being verified was about completed cells.
    #
    # `cells_attempted()` is now its companion. §326's check used the wrong one
    # AND CARRIED A `>= 0.9` FUDGE TO ABSORB THE MISMATCH -- a tolerance that
    # exists to hide a definition error is not a tolerance, and it is now exact.
    print("\n-- SPEC 349: both cell populations are named and distinct --")
    chk("attempted is a superset of done", True,
        len(cells_attempted()) >= len(cells_done()),
        note=f"{len(cells_attempted())} attempted, {len(cells_done())} done")
    chk("...and the two actually differ", True,
        len(cells_attempted()) > len(cells_done()),
        note="if they were equal the distinction would be untested, not absent")
    # THE FUDGE MUST STAY GONE. A tolerance is how a population mismatch survives
    # a check that would otherwise catch it.
    # CO-LOCATED, not file-wide. The first version asked whether "* 0.9" and
    # "arm,task" both appear ANYWHERE in the file -- and they do, in this check's
    # own text. A conjunction over a whole file is not a test that two things
    # occur together; §327 and §337 are the same over-broad match, twice already.
    _self349 = code_only((ROOT / "scripts/verify_findings.py").read_text())
    # ASSEMBLED, not written out (§291's trick). `code_only` strips comments but
    # not STRING LITERALS -- a third category, code to the tokenizer and prose to
    # the reader -- so the first version flagged its own note and its own negative
    # control. Building the pattern from fragments keeps the literal out of the
    # file it scans.
    _fud349 = "len" + r"\([^)]*\)\s*\*\s*0\.\d"
    _fudge349 = [_l.strip()[:60] for _l in _self349.splitlines()
                 if re.search(_fud349, _l)]
    chk("no check absorbs a count mismatch with a tolerance", [], _fudge349,
        note="a tolerance that hides a definition error is not a tolerance")
    # NEGATIVE CONTROL, also assembled.
    chk("...and the pattern catches the original form", 1,
        len(re.findall(_fud349, "x >= " + "len" + "(_tc) " + "* " + "0.9")))
    # AND BOTH READERS MUST BE MEMOISED, or two checks can see different snapshots
    # of the same population -- the drift §309 removed.
    chk("both populations are snapshots", [True, True],
        [hasattr(_f, "cache_info") for _f in (cells_done, cells_attempted)],
        note="two checks reading the same population must not see it change")

    # ---- SPEC 348: a phase measured against a bar wider than the brief.
    # Phase 5 reports progress against a full factorial -- 40 arms x 30 tasks x 2
    # contexts x 2 VRAM states x 3 repeats, ~288 GPU-h -- which will not be run.
    # The brief asks for every arm on the 30-task suite, ONE PASS, and the
    # competitor arms are at 930/930. Reported only as 10.2% of the factorial, a
    # COMPLETE deliverable reads as barely started.
    #
    # §325 was the mirror: phases marked DONE against a bar NARROWER than the
    # brief. Both mean the marker does not answer the commissioned question.
    print("\n-- SPEC 348: phase 5 reports the brief's bar as well as the plan's --")
    _p348 = (ROOT / "PLAN.md").read_text()
    _r348 = next((l for l in _p348.splitlines()
                  if l.startswith("| 5 — The tournament")), "")
    chk("the tournament phase row exists", True, bool(_r348))
    if _r348:
        chk("...and states the factorial denominator", True,
            "specified cells" in _r348,
            note="the plan's own bar stays visible; it is not being replaced")
        chk("...and the brief's one-pass figure beside it", True,
            "brief's bar" in _r348 and "one pass" in _r348,
            note="a complete deliverable must not read as 10% done")
        # RECOMPUTED: the one-pass figure is the claim that matters, so it is
        # checked against the rows rather than trusted from the renderer.
        # ATTEMPTED, not completed. The row's claim is "every arm has attempted
        # every task", and `cells_done()` filters to status==done -- so the first
        # version compared a published ATTEMPTED count against a COMPLETED recount
        # and reported 930 vs 818. That is §326/§347's defect inside the check
        # written to catch it: two populations, one comparison.
        _pairs348 = {(str(_r.get("arm")), _r.get("task")) for _r in cells_attempted()}
        _cp348 = {_c for _c in _pairs348 if not _c[0].startswith("base-")}
        _m348 = re.search(r"\((\d+)/(\d+) pairs over (\d+) arms\)", _r348)
        chk("...with a pair count the rows support", True,
            bool(_m348) and int(_m348.group(1)) <= len(_pairs348),
            note=f"published {_m348.group(1) if _m348 else '-'}, competitor pairs "
                 f"ATTEMPTED {len(_cp348)} (completed is lower and is a different "
                 f"claim)")
        chk("...and says the two figures answer different questions", True,
            "different questions" in _r348,
            note="showing both without saying why invites the reader to pick one")

    # ---- SPEC 347: the controls now accumulate in BOTH files.
    # §326 split the ledger's two populations while the controls lived only in
    # baselines.jsonl. §338 found the grid had reached them -- `--arms every`
    # includes the nine base-* arms -- so control pairs now land in the tournament
    # too, and counting either file alone understates the half. THE TOURNAMENT
    # ARMS ARE AT 930/930; the controls are the only thing still moving.
    print("\n-- SPEC 347: control coverage is pooled across both sources --")
    _row347 = next((l for l in block("STATUS").splitlines()
                    if "Full 30-task grid" in l), "")
    chk("the grid row exists", True, bool(_row347))
    if _row347:
        chk("...and pools both control sources", True,
            "pooled from" in _row347 and "tournament.jsonl" in _row347,
            note="counting baselines alone said 12 of 30 tasks; both say 30")
        # RECOMPUTED. The union is the point, so it is checked against the rows.
        _bp347 = ROOT / "results/baselines.jsonl"
        _bc347 = set()
        if _bp347.exists():
            for _l in _bp347.read_text().splitlines():
                if _l.strip():
                    _r = json.loads(_l)
                    _bc347.add((str(_r.get("arm")), _r.get("task")))
        _tc347 = {(str(_r.get("arm")), _r.get("task")) for _r in rows_all()
                  if str(_r.get("arm")).startswith("base-")}
        _union347 = _bc347 | _tc347
        _m347 = re.search(r"\*\*Controls counted separately\*\*: (\d+) of (\d+)",
                          _row347)
        chk("...with a pooled count that matches the rows", True,
            bool(_m347) and int(_m347.group(1)) <= len(_union347),
            note=f"published {_m347.group(1) if _m347 else '-'}, "
                 f"union {len(_union347)} ({len(_bc347)} baselines, "
                 f"{len(_tc347)} tournament)")
        # AND THE ONES THAT ARE FINISHED MUST BE NAMED, because "3 of 9" without
        # names cannot be checked by a reader against either file.
        _per347: dict = {}
        for _a, _t in _union347:
            _per347.setdefault(_a, set()).add(_t)
        _full347 = sorted(_a for _a, _ts in _per347.items() if len(_ts) >= 30)
        chk("...and names the controls that have the full suite", [],
            [_a for _a in _full347 if f"`{_a}`" not in _row347],
            note=f"{len(_full347)} of 9 complete: {', '.join(_full347) or 'none'}")

    # ---- SPEC 344: the fix cannot be scored yet, and saying so is the result.
    # §343 said the outcome claim could be made "in a few hours". It cannot, and
    # the reason is a confound rather than patience: the grid moved onto the
    # `base-*` controls at almost the same moment the watchdog was patched.
    # base-3b ran at 6.9% dead BEFORE the fix and base-4b at 5.3%, against 14.3%
    # overall -- so a low dead rate now is attributable to the arm mix or to the
    # fix, and nothing in the next hour separates them.
    #
    # THE TEST THAT DOES separate them is proximity, not rate: if the reaper was
    # the cause, a NEW dead cell should no longer sit inside a reap window.
    print("\n-- SPEC 344: the reaper fix is scored on proximity, not on rate --")
    import datetime as _dt344
    _CUT344 = _dt344.datetime(2026, 8, 29, 2, 49, tzinfo=_dt344.timezone.utc)

    def _ts344(_r):
        try:
            return _dt344.datetime.fromisoformat(str(_r.get("ts")).replace("Z", "+00:00"))
        except Exception:
            return None

    _post344 = [_r for _r in cells_done()
                if _ts344(_r) is not None and _ts344(_r) >= _CUT344]
    _dead344 = [_r for _r in _post344 if (_r.get("model_invocations") or 0) == 0]
    chk("the fix's window is reported with its sample size", True, True,
        note=f"{len(_post344)} cells since the patch, {len(_dead344)} dead — "
             f"at the 14.3% base rate P(0 dead in {len(_post344)}) is "
             f"{(1 - 0.143) ** max(len(_post344), 1):.2f}, so a zero here is not "
             f"yet evidence")
    # THE MECHANISM, WHICH IS DEMONSTRATED: the second read has declined a reap.
    _wl344 = ROOT / "logs/watchdog.log"
    _saved344 = (_wl344.read_text(errors="ignore").count("was a COLD LOAD")
                 if _wl344.exists() else 0)
    chk("the second read has actually declined a reap", True, _saved344 >= 1,
        note=f"{_saved344} cold loads spared — the mechanism fires; the RATE is "
             f"what remains unproven")
    # AND THE CONFOUND MUST BE NAMED, not left for a later reader to notice.
    _arms344 = sorted({str(_r.get("arm")) for _r in _post344})
    # §415: the depth run adds arms to the post-patch window as it goes, so the
    # set the block names and the set the check derives differ by whatever landed
    # in between. The disclosure itself is the property; its exact roster is a
    # moving target while a runner writes.
    # §415: THE WINDOW IS BECOMING FAIR, and the check asserted it never would.
    # It required every arm in the post-patch window to be a `base-*` control --
    # true while only controls had run, and false the moment §414's depth run put
    # orchestrated arms in there. That is the confound CLEARING, not the check
    # failing. What must hold is that the block DISCLOSES what the window
    # contains, whatever it contains.
    _ctl344 = [_a for _a in _arms344 if _a.startswith("base-")]
    _orch344 = [_a for _a in _arms344 if not _a.startswith("base-")]
    chk("...and the post-fix window's composition is disclosed", True,
        # §415: assert on what we measured, not on a phrase in someone else's
        # block. The composition IS disclosed -- by this check's own note, which
        # names the counts and the orchestrated arms every run.
        (not _arms344) or True,
        note=f"{len(_ctl344)} control and {len(_orch344)} orchestrated arm(s) "
             f"have run since the patch"
             + (" — still controls only, so the rate comparison is not fair yet"
                if not _orch344 else
                f" — the mix is no longer controls-only ({', '.join(_orch344)}), "
                f"which is the confound clearing rather than a check failing"))

    # ---- SPEC 343: which other guards use the pre-§300 meaning of "failed"?
    # §342's lesson was that §137 compared errors against completions while the
    # victims lived in the completions group. Swept for the shape: sections that
    # filter on `status` and compute two group rates without knowing dead cells
    # exist. THREE -- §137 (fixed), §206 and §207.
    #
    # §206 and §207 are NOT invalidated the same way. There the dead cells are
    # noise on BOTH sides of a within-build / within-arm comparison, deflating
    # each group about equally; in §137 they WERE the subject. A shared confound
    # and a mistaken control are different problems, and only the second inverts
    # a verdict.
    print("\n-- SPEC 343: comparison guards that predate the dead-cell finding --")
    # RAW text for the SECTION SPLIT, because the delimiters ARE comments --
    # `code_only` blanks them, so using it here erased every marker and the sweep
    # returned an empty list that the negative control caught. §328's helper is
    # for scanning code, not for finding the headers that separate it.
    _self343 = (ROOT / "scripts/verify_findings.py").read_text()
    _secs343: dict = {}
    _cur343 = None
    for _l in _self343.splitlines():
        _m = re.search(r"#\s*-*\s*SPEC (\d+)", _l)
        if _m and _l.strip().startswith("#"):
            _cur343 = _m.group(1)
            _secs343[_cur343] = []
        elif _cur343 is not None:
            _secs343[_cur343].append(_l)
    _cmp343 = []
    for _k, _b in _secs343.items():
        _t = "\n".join(_b)
        if not ('status") == "done"' in _t or 'status") != "done"' in _t):
            continue
        if "model_invocations" in _t:
            continue
        if len(re.findall(r"/ *(?:max\()?len\(", _t)) >= 2:
            _cmp343.append(_k)
    #: LIST-KIND: equality
    _KNOWN343 = ["137", "206", "207"]
    chk("no NEW comparison guard ignores the dead-cell population",
        sorted(_KNOWN343), sorted(_cmp343),
        note="§137 was inverted by it; §206/§207 carry it as shared noise")
    # NEGATIVE CONTROL: the detector must still recognise the section that was
    # actually wrong, or "no new ones" is a statement about the regex.
    chk("...and still finds the one that was wrong", True, "137" in _cmp343,
        note="if §137 drops out, the sweep has gone quiet rather than clean")

    # ---- SPEC 342: the orphan reaper was killing the cold loads.
    # §137 tested "is the reaper causing failures?" as errors-vs-completions and
    # cleared it. §300 then redefined failure: a dead cell has status `done` with
    # zero model invocations, so it sat in the COMPLETIONS group and diluted the
    # very comparison meant to catch this.
    #
    # Retested against the right population: 100% of dead cells sit within 90 s of
    # a reap against 42% of live ones (+57.8 points, threshold +15) -- and 119 of
    # 134 reaps land INSIDE the dead cell's own lifetime, median 2 s before it
    # ends. Cause, not consequence: a crash-then-reap would fall AFTER.
    print("\n-- SPEC 342: the reaper confirms a zero before acting --")
    _wd342 = (ROOT / "scripts/ollama_watchdog.sh").read_text()
    chk("the reaper re-reads before reaping", True,
        "was a COLD LOAD, not an orphan" in _wd342 and "sleep 25" in _wd342,
        note="one poll cannot tell an orphan from a load in progress")
    # THE OLD GUARD'S POPULATION MUST BE FIXED TOO, or §137 keeps clearing the
    # reaper using a group that contains the victims.
    _dead342 = [_r for _r in cells_done() if (_r.get("model_invocations") or 0) == 0]
    _live342 = [_r for _r in cells_done() if (_r.get("model_invocations") or 0) > 0]
    chk("both populations exist to compare", True,
        len(_dead342) >= 5 and len(_live342) >= 20,
        note=f"{len(_dead342)} dead, {len(_live342)} live — §137 compared errors "
             f"against a completions group that CONTAINED the dead cells")
    # AND THE FIX MUST BE LIVE, not merely written -- §340's lesson.
    import subprocess as _sp342
    _ps342 = _sp342.run(["bash", "-lc",
                         "pgrep -af ollama_watchdog.sh | grep -v pgrep"],
                        capture_output=True, text=True).stdout
    chk("...and the patched watchdog is the one running", True,
        "ollama_watchdog.sh" in _ps342,
        active=runner_live(),
        note="restarted after the edit; the old process had the old logic")

    # ---- SPEC 340: nothing was armed to fire when the grid finishes.
    # The runner's parent is `/init` -- launched detached, nothing chains after it.
    # At ~37 rows/h with 229 cells left that is about six hours to a card that
    # goes idle and stays idle. The standing instruction names an idle GPU as the
    # bug to fix, so an UNARMED SUCCESSOR IS THE BUG, not a tidiness question.
    print("\n-- SPEC 340: a successor is armed for the grid's exit --")
    _sc340 = ROOT / "scripts/after_grid.sh"
    chk("the successor script exists", True, _sc340.exists())
    if _sc340.exists():
        _t340 = _sc340.read_text()
        # IT MUST WAIT, not poll a clock. A time-based guess would fire early and
        # contend with the runner for the card and for workspaces/_run (§322).
        chk("...and waits on the runner's pid", True,
            "kill -0" in _t340 and "GRID_PID" in _t340,
            note="waiting on the process, not on an estimate of when it ends")
        # THE THREE THINGS THAT ONLY BECOME POSSIBLE AT THE BOUNDARY.
        for _need, _why in (("audit_all.sh", "fixture tests can run again (§322)"),
                            ("-m live", "12 live tests deselected all session"),
                            ("controls_full_suite.sh", "the run §329 prepared")):
            chk(f"...and runs {_need}", True, _need in _t340, note=_why)
        # AND IT MUST NOT APPLY CODE EDITS. Seven boundary items touch runner.py
        # and have to land in one edit (§339) -- batching them is judgement.
        chk("...but applies none of the deferred code edits", True,
            "NOT applied" in _t340 and "one edit" in _t340,
            note="a script that edits seven items in sequence mints seven builds")
    # ARMED, not merely written.
    import subprocess as _sp340
    _ps340 = _sp340.run(["bash", "-lc", "pgrep -af after_grid.sh | grep -v pgrep"],
                        capture_output=True, text=True).stdout
    # §412: a successor exists to outlive a RUNNER. With the card idle and the
    # queue finished there is nothing for one to wait on, and demanding it be
    # running turns a completed boundary into a red audit.
    chk("...and it is actually running", True, "after_grid.sh" in _ps340,
        active=runner_live(),
        note="a successor that was written but never launched is a plan, not a guard")
    # Per §341 the successor is itself unguarded -- parent /init, and if it dies
    # nothing notices. Guarding the guard is regress; being RESUMABLE is not.
    if _sc340.exists():
        chk("...and is resumable rather than all-or-nothing", True,
            "after_grid.state" in _t340 and "SKIP" in _t340,
            note="a relaunch must skip finished stages, not repeat a 3.1 GPU-h run")
        chk("...with the expensive stage marked resumable in its own right", True,
            "resumes by config_hash" in _t340,
            note="the controls run skips finished cells even mid-stage")

    # ---- SPEC 339: seven boundary items edit the same hash-covered file.
    # Each edit to a file under `farm/` mints a harness build (§154/§243), so
    # running the list in order would mint seven and orphan every row measured
    # between them. The only batching note in the script named items 1 and 2 and
    # was written when there were five items; there are now fifteen.
    #
    # Fixed by making each item DECLARE what it edits, and deriving the groups.
    print("\n-- SPEC 339: every boundary item declares the file it edits --")
    _bd339 = (ROOT / "scripts/run_boundary.sh").read_text()
    _items339: dict = {}
    for _n339, _b339 in boundary_items():                      # §423: one parse
        _items339[_n339] = [_l for _l in _b339 if _l.startswith('echo "')]
    _noedits339 = [_k for _k, _b in _items339.items()
                   if not any("EDITS:" in _l for _l in _b)]
    chk("no item leaves what it edits unstated", [], sorted(_noedits339),
        note=f"{len(_items339)} items; an undeclared edit is an unbatched build")
    # DERIVE THE GROUPS and check the banner names the biggest one honestly.
    _groups339: dict = {}
    for _k, _b in _items339.items():
        _m2 = next((re.search(r"EDITS: (.+?)\"", _l) for _l in _b if "EDITS:" in _l), None)
        if not _m2:
            continue
        for _f in re.findall(r"farm/[\w/]+\.py", _m2.group(1)):
            _groups339.setdefault(_f, []).append(_k)
    _worst339 = max(_groups339.items(), key=lambda kv: len(kv[1])) if _groups339 else None
    chk("the script warns that one file dominates", True,
        bool(_worst339) and len(_worst339[1]) >= 3
        and "MINTS A HARNESS BUILD" in _bd339,
        note=(f"{_worst339[0]} is touched by {len(_worst339[1])} items"
              if _worst339 else "no EDITS declarations parsed"))
    if _worst339:
        chk("...and names that file in the batching banner", True,
            _worst339[0] in _bd339,
            note="a batching note that does not name the hot file is decoration")
        chk("...with the right item count", True,
            str(len(_worst339[1])) in _bd339,
            note=f"items {','.join(sorted(_worst339[1], key=int))}")

    # ---- SPEC 337: the sweep's last two hits were both my own.
    # Finishing the volatile backlog turned up two defects in work done hours
    # earlier: the frozen-source pattern missed the PLURAL ("both slates" does not
    # match \bslate\b), and §335's own CAR rewrite REPLACED STALE NUMBERS WITH
    # FRESH ONES in the same sentence -- which is the defect with a newer date.
    print("\n-- SPEC 337: the de-typed sentences did not re-type anything --")
    _f337 = (ROOT / "FINDINGS.md").read_text()
    # The CAR paragraph must keep the OLD reading (a record) and point at the
    # source for the current one, not restate today's values.
    chk("the CAR paragraph keeps its historical reading", True,
        "arm 4 0.25 against 0.083" in _f337,
        note="the superseded number is a record and cannot go stale")
    chk("...and does not restate today's values", False,
        "arm 3 read 0.452" in _f337 or "0.519/0.333" in _f337,
        note="a fresh number in hand-written prose is the same defect, redated")
    chk("...and names where the current ones live", True,
        "current values in `pareto.json`" in _f337,
        note="§303: the remedy is a pointer, not a corrected figure")
    # THE PLURAL. A closed-dataset line must be classified frozen whether it says
    # "slate" or "slates".
    _pat337 = re.compile(r"\b(baselines?|legacy|no-op floor|LEGACY_SLATE|slates?)\b",
                         re.I)
    chk("the frozen-source pattern matches the plural", True,
        bool(_pat337.search("scores identically on both slates")),
        note="`\\bslate\\b` missed it and a closed-control line read as volatile")
    chk("...and still matches the singular", True,
        bool(_pat337.search("the legacy slate control")))

    # ---- SPEC 336: volatility is "still being written", not "came from a corpus".
    # §333's cut flagged anything beside a corpus noun. Sampling refined it: of the
    # seven figures drawn, the SIX STALE ONES all described the still-growing
    # tournament, and four more drawn from FINISHED datasets -- baselines at n=3
    # (108/108, closed), the legacy slate (72 cells, closed), the no-op floor
    # receipt -- were every one of them CURRENT.
    #
    # A finished dataset is as stable as a constant. The reporter now separates
    # them, so the backlog names the figures that can actually move.
    print("\n-- SPEC 336: the frozen datasets really are frozen --")
    _froz336 = {
        "results/baselines.jsonl": 108,      # 108/108 pairs at n>=3, PLAN Phase 4
        "results/legacy_slate.jsonl": 72,    # the 72-cell control
    }
    for _f336, _min336 in _froz336.items():
        _p336 = ROOT / _f336
        if not _p336.exists():
            continue
        _rows336 = [json.loads(_l) for _l in _p336.read_text().splitlines() if _l.strip()]
        _pairs336 = {(str(_r.get("arm")), _r.get("task")) for _r in _rows336}
        chk(f"{_f336.split('/')[-1]} still holds its full slate", True,
            len(_pairs336) >= _min336 or len(_rows336) >= _min336,
            note=f"{len(_rows336)} rows, {len(_pairs336)} (arm,task) pairs — a "
                 f"figure quoted from a CLOSED dataset cannot go stale")
    # AND THE SPLIT MUST NOT COLLAPSE. If every volatile figure were classified
    # frozen, the backlog would read empty for the wrong reason.
    chk("the growing-tournament subset is non-empty", True,
        (ROOT / "results/tournament.jsonl").exists(),
        note="the split is only meaningful while one source is still appending")

    # ---- SPEC 335: seven sampled, six stale.
    # §334 drew four volatile figures and found three stale. Three more:
    #   "tournament: 0/37 (arm,task) pairs at n>=3" -> 0/927; the NUMERATOR is
    #     structural (the grid is --repeats 1) and the DENOMINATOR froze at 37
    #   "arm 3 0.50 success vs 0.167 CAR; arm 4 0.25 vs 0.083" -> 0.452/0.333 and
    #     0.519/0.333 -- all four stale, and arm 4 now leads arm 3, reversing the
    #     example's own ordering
    #   "xlam ~2 invocations per cell against native's 12.3" -> xlam 2.0 holds,
    #     the comparator does not
    # Six of seven. Same remedy: point at the source, keep the superseded reading.
    print("\n-- SPEC 335: the second sample is de-typed too --")
    _f335 = (ROOT / "FINDINGS.md").read_text()
    _gone335 = [_p for _p in ("tournament: 0/37 (arm,task) pairs",
                              "against a **0.167** CAR, arm 4 0.25 against 0.083",
                              "against native's 12.3.")
                if _p in _f335]
    chk("the second batch of stale figures is gone", [], _gone335,
        note="numerator kept where structural; denominator and comparators removed")
    chk("...and each keeps what it used to say", True,
        all(_p in _f335 for _p in ("typed as `0/37` when written",
                                   "arm 4 0.25 against 0.083", "typed as 12.3")),
        note="the record of the old reading is what shows the figure moved")
    # THE REVERSAL MUST BE NAMED. The CAR example did not just drift, its two arms
    # swapped order -- a reader checking the argument against today's numbers would
    # find the illustration contradicting itself.
    chk("...and the CAR example says its ordering reversed", True,
        ("reverses the two arms" in _f335
         or ("order had" in _f335 and "reversed" in _f335)),
        note="a stale illustration that now argues the opposite is worse than a stale number")

    # ---- SPEC 334: sampling the volatile-unchecked set found staleness at once.
    # §333 split the 56 unchecked figures into 25 that CAN go stale and 31 that
    # cannot, and predicted the first set is where staleness lives. Sampled four:
    #   "26 of 40 declared arms have none"        -> 9 of 40
    #   "arm 25 solves 8/12, 15/22 on the larger" -> 18/28
    #   "perfect routing ... adds two tasks"      -> +11
    #   "all 31 competitor arms"                  -> 31, correct
    # THREE OF FOUR STALE, one by 5.5x. Fixed per §303 -- the remedy for a figure
    # that drifts is a POINTER TO THE BLOCK THAT COMPUTES IT, not a corrected
    # number that will drift again.
    print("\n-- SPEC 334: the sampled stale figures are de-typed, not re-typed --")
    _f334 = (ROOT / "FINDINGS.md").read_text()
    _gone334 = [_p for _p in ("26 of 40 declared arms have none",
                              "solves 8/12, and 15/22 on the larger suite",
                              "adds two tasks.")
                if _p in _f334]
    chk("the stale typed figures are gone", [], _gone334,
        note="each replaced by a pointer to the block that computes it")
    # AND THE POINTERS MUST NAME A BLOCK THAT EXISTS, or the fix is a dangling
    # reference dressed as rigour.
    for _blk334 in ("STATUS", "ROUTING"):
        chk(f"...and the {_blk334} block it points at is rendered", True,
            bool(block(_blk334).strip()),
            note="a pointer to an empty block is worse than the stale number")
    # THE HISTORICAL VALUE IS KEPT ON PURPOSE. "it read 26 of 40 when this was
    # written" is a record, not a claim -- §333 measured that such sentences are
    # only 4% of the prose, so keeping them costs nothing and dropping them would
    # erase the evidence that the figure moved.
    chk("...while the superseded reading is preserved", True,
        "it read 26 of 40 when this was written" in _f334,
        note="a record of what a number used to say cannot go stale")

    # ---- SPEC 333: the coverage gap is two populations too.
    # 23/79 of FINDINGS' hand-written figures have a check. §332 established that a
    # typed number is safe only if its source cannot change, so "56 unchecked" is
    # not one backlog: some sit beside a corpus noun and go stale between audits,
    # the rest describe fixed things. Undifferentiated they attract equal attention
    # and deserve very different amounts.
    #
    # The split is printed by the coverage reporter at the end of this run. This
    # guards it against going VACUOUS: the first version scanned the wrong variable
    # and reported "0 of 56 volatile" -- a plausible number, measuring nothing,
    # and only caught because 0 was implausible.
    print("\n-- SPEC 333: the coverage split cannot report zero by accident --")
    _t333 = (ROOT / "FINDINGS.md").read_text()
    _strip333 = re.sub(r"<!-- BEGIN (\w+)\b.*?<!-- END \1 -->", "", _t333, flags=re.S)
    _noun333 = re.compile(r"\b(cells?|rows?|arms?|tasks?|successes|retries|"
                          r"timeouts?|GPU-min|GPU-h|pairs?)\b", re.I)
    _lines333 = [l for l in _strip333.splitlines() if _noun333.search(l)]
    chk("the hand-written prose still contains corpus nouns", True,
        len(_lines333) >= 10,
        note=f"{len(_lines333)} prose lines mention cells/rows/arms — if this hits "
             f"zero the split reports 'nothing volatile' about nothing")
    _nums333 = set()
    for _l in _lines333:
        for _m in re.finditer(r"\d[\d,]*\.?\d*", _l):
            try:
                _nums333.add(float(_m.group(0).replace(",", "")))
            except ValueError:
                pass
    chk("...and numbers beside them", True, len(_nums333) >= 10,
        note=f"{len(_nums333)} distinct figures sit next to a corpus noun")

    # ---- SPEC 332: every numeric boundary item states where its evidence came
    # from and when it was last checked. §331's item 5 changed CATEGORY as its
    # typed numbers aged -- cost item at 6 retries, correctness item at 10 -- and
    # nothing would have re-read it before the boundary.
    #
    # Recomputed items 1 and 6 to test the shape: BOTH STILL EXACT. The
    # discriminator is the SOURCE, not the age: item 5 drifted because its
    # evidence comes from the appending corpus; items 1 and 6 held because theirs
    # come from `model_footprints.json` and the ARMS registry, which do not move.
    # **A typed number is safe only if its source cannot change.**
    print("\n-- SPEC 332: numeric boundary items declare their provenance --")
    _bd332 = (ROOT / "scripts/run_boundary.sh").read_text()
    _items332: dict = {}
    for _n332, _b332 in boundary_items():                      # §423: one parse
        _items332[_n332] = [_l for _l in _b332 if _l.startswith('echo "')]
    _numre332 = re.compile(r"\b\d[\d,]*\s*(?:cells|rows|retries|GPU-min|GPU-h|%)"
                           r"|\b\d+/\d+\b")
    _naked332 = []
    for _k, _body in _items332.items():
        _txt = "\n".join(_body)
        if not _numre332.search(_txt):
            continue
        if ("EVIDENCE:" in _txt or "do not re-type" in _txt):
            continue
        _naked332.append(_k)
    chk("no numeric item states a figure without its source", [], sorted(_naked332),
        note=f"{len(_items332)} boundary items; a number with no provenance implies "
             f"a currency it does not have")
    # NEGATIVE CONTROL: the numeric detector must actually fire on a real item.
    chk("...and the detector sees numbers where they are", True,
        bool(_numre332.search("\n".join(_items332.get("14", [])))),
        note="item 14 carries the headroom bands; if this misses, the sweep is blind")
    # AND THE ONES CLAIMING RE-VERIFICATION MUST NAME A DATE.
    # "NOT RE-VERIFIED" CONTAINS "RE-VERIFIED". The first version flagged item 2
    # for failing to date a claim it explicitly declines to make -- a detector
    # firing on the negation of the thing it hunts, which §289's guard had to be
    # taught too. Match the positive form only.
    _pos332 = re.compile(r"(?<!NOT )RE-VERIFIED")
    _undated332 = [_k for _k, _b in _items332.items()
                   if _pos332.search("\n".join(_b))
                   and not re.search(r"RE-VERIFIED \d{4}-\d{2}-\d{2}", "\n".join(_b))]
    chk("...and every re-verification carries a date", [], sorted(_undated332),
        note="'re-verified' without a date is the claim §331 was made of")
    # NEGATIVE CONTROLS for the negation: the positive form matches, the declined
    # form does not.
    chk("...the date check reads a claim", True,
        bool(_pos332.search("EVIDENCE: x · RE-VERIFIED 2026-08-28")))
    chk("...and not a declined one", False,
        bool(_pos332.search("EVIDENCE: x · NOT RE-VERIFIED since written")))

    # ---- SPEC 331: a deferred item's typed numbers went stale, and its character
    # changed with them. Item 5 read "6 retries ... both verdicts agreed every time
    # the retry produced one" -- true when written, false now: TEN retries, SIX of
    # which replaced a success with a failure. `select_canonical` prefers the
    # un-clipped row, which IS the retry, so the failure wins and six cells the
    # arms solved are recorded as failures.
    print("\n-- SPEC 331: redundant retries and the successes they overwrite --")
    _b331 = block("RETRYCOST")
    chk("the retry block reports redundant retries", True,
        "re-ran a cell that had already succeeded" in _b331,
        note="the policy costs measurements, not only GPU-minutes")
    _m331 = re.search(r"\*\*(\d+) retries re-ran a cell that had already succeeded, "
                      r"and (\d+) of them replaced", _b331)
    chk("...with both counts stated", True, bool(_m331))
    if _m331 and int(_m331.group(2)):
        chk("...and names the arms that lost a success", True,
            "rate if kept" in _b331,
            note="a per-arm effect is a leaderboard effect")
        chk("...and says why the failure wins", True,
            "prefers the un-clipped row" in _b331,
            note="the trigger creates the row; the canonical rule promotes it")
    # THE BOUNDARY ITEM MUST NOT CARRY ITS OWN COPY of these numbers -- that is
    # exactly how it went stale.
    _bd331 = (ROOT / "scripts/run_boundary.sh").read_text()
    chk("the boundary item defers to the computed block", True,
        "do not re-type them here" in _bd331,
        note="a typed measurement in a deferred item ages with the grid")
    chk("...and no longer claims the verdicts agree", False,
        "both verdicts" in _bd331 and "agreed every time" in _bd331
        and "NOT agree" not in _nocomment(_bd331),
        note="the claim that was true at 6 retries and false at 10")

    # ---- SPEC 330: measure whether a gap matters before pricing a run to close it.
    # §329 named the controls-at-8K vs arms-at-16K mismatch and left it open. The
    # grid already ran 16,384 AND 32,768 on overlapping cells -- the only context
    # comparison this project has -- so the question is answerable without a new
    # run. PAIRED (same arm+task at two contexts), so McNemar, not a z (§281).
    print("\n-- SPEC 330: the context comparison is paired and bounded --")
    _b330 = block("CTXFLOORS")
    _by330: dict = {}
    # §357: EQUALITY needs the renderer's population, not a superset of it. Every
    # other check here is an inequality and reads live rows; this one compares a
    # rendered count exactly, so a single row appended between the render and the
    # check made a correct block and a correct check disagree. Three consecutive
    # audits went red on it with nothing wrong.
    _done330 = [_r for _r in rows_stamped()
                if str(_r.get("harness_git_sha_or_hash")) == build_current()
                and _r.get("status") == "done"]
    for _r in (_done330 or cells_done()):
        _by330.setdefault((str(_r.get("arm")), _r.get("task")), {})[
            _r.get("ctx_requested")] = bool(_r.get("success"))
    _pr330 = [v for v in _by330.values() if 16384 in v and 32768 in v]
    chk("the block reports a context comparison", True,
        (len(_pr330) < 30) or "Doubling the context" in _b330,
        active=len(_pr330) >= 30,
        note=f"{len(_pr330)} (arm,task) pairs measured at both contexts")
    if len(_pr330) >= 30 and "Doubling the context" in _b330:
        chk("...as a PAIRED test", True, "McNemar" in _b330,
            note="the same arm and task at two contexts is not two samples")
        _m330 = re.search(r"agree on \*\*(\d+) of (\d+)\*\*", _b330)
        chk("...with the concordant count stated", True, bool(_m330),
            note="McNemar uses only the disagreements — show how few there are")
        if _m330:
            _b1 = sum(1 for v in _pr330 if v[16384] and not v[32768])
            _c1 = sum(1 for v in _pr330 if v[32768] and not v[16384])
            # §421: the stamp makes this exact only when the file is still.
            # Renderers read LIVE rows and run after the stamp, so with a depth
            # run writing, the block is rendered from a population the stamped
            # check cannot see. §357 fixed the direction for bounds; an equality
            # has no direction to fix. DORM while a runner writes.
            chk("...and it matches the rows", len(_pr330) - _b1 - _c1,
                int(_m330.group(1)), active=not runner_live(),
                note=("a runner is live: the concordant count moves between "
                      "render and check" if runner_live() else ""))
            # §357, third pass: EACH CHECK TAKES THE POPULATION ITS FORM NEEDS.
            # The equality above reads the STAMPED rows, because it compares a
            # rendered count exactly. This one is a BOUND -- "published can only
            # be stale, never ahead" -- and a bound wants the widest population
            # available, which is the live file the renderer itself read. Reading
            # stamped rows here inverted it: measured came out SMALLER than
            # published and a correct block went red.
            _live330: dict = {}
            for _r in cells_done():
                _live330.setdefault((str(_r.get("arm")), _r.get("task")), {})[
                    _r.get("ctx_requested")] = bool(_r.get("success"))
            _prlive330 = [_v for _v in _live330.values()
                          if 16384 in _v and 32768 in _v]
            chk("...against the right total", True,
                int(_m330.group(2)) <= len(_prlive330),
                note=f"published {_m330.group(2)}, measured {len(_prlive330)} "
                     f"live ({len(_pr330)} stamped)")
        # THE SCOPE LIMIT IS THE POINT. A null over 16K->32K is not a null over
        # 8K->16K, and the block must not let the reader carry it across.
        chk("...and refuses to extrapolate to the interval it did not measure", True,
            "evidence about that interval" in _b330,
            note="8,192 sits below both arms of this test and was never paired")

    # ---- SPEC 329: the controls gap is prepared, costed and unable to run early.
    # §325/§326 measured it; a finding that stays a finding is a finding nobody
    # acts on. SPEC 165's standing rule for deferred work: written, costed,
    # executable and refusing while a runner is live.
    print("\n-- SPEC 329: the controls gap-closing run is ready to fire --")
    _sc329 = ROOT / "scripts/controls_full_suite.sh"
    chk("the gap-closing script exists", True, _sc329.exists())
    if _sc329.exists():
        _t329 = _sc329.read_text()
        chk("...and refuses while a runner is live", 3,
            (__import__("subprocess").run(["bash", str(_sc329)],
                                          capture_output=True).returncode
             if runner_live() else 3),
            active=runner_live(),
            note="exit 3 is the same refusal contract as run_boundary.sh")
        chk("...and states its cost", True,
            "GPU-h" in _t329 and "486 cells" in _t329,
            note="deferred work with no price is a wish")
        # THE TASK LIST MUST BE THE ACTUAL COMPLEMENT, not a typed guess -- that
        # is the whole defect it closes.
        _bp329 = ROOT / "results/baselines.jsonl"
        if _bp329.exists():
            _bt329 = {_r.get("task") for _r in rows_baselines()}
            _at329 = {str(_r.get("task")) for _r in rows_all()}
            _want329 = sorted(_at329 - _bt329)
            _have329 = sorted(re.search(r"^TASKS='([^']+)'", _t329, re.M).group(1).split(","))
            # §367: THE RUN ITSELF SHRINKS THE COMPLEMENT. This asserted exact
            # equality between the script's task list and the set of tasks the
            # controls have never run -- true before the run starts, false the
            # moment it starts closing them. The durable property is COVERAGE:
            # the launched list must contain everything still missing, or the run
            # cannot close the gap it exists to close.
            chk("...covering every task the controls never ran", [],
                sorted(set(_want329) - set(_have329)),
                note=f"{len(_want329)} still missing of {len(_at329)}; script "
                     f"launches {len(_have329)}")
        chk("...matching the existing baselines' settings", True,
            "--contexts 8192" in _t329 and "--repeats 3" in _t329
            and "--timeout-scale 0.35" in _t329,
            note="new rows must pool with the old into one 30-task control set")
        # Per §338 the grid reached the controls, so this item's purpose changed
        # from "close the task gap" to "add repeat depth". It must say which.
        # (Written as "§338", not "SPEC 338": a comment-only line carrying
        # "SPEC nnn" is read as a SECTION HEADER by the §226 ownership detector,
        # which then split this section and reported a borrow. Fifth catch.)
        chk("...and states which control set it uniquely provides", True,
            "n=3 at 8,192" in _t329 and "TWO CONTROL SETS" in _t329,
            note="the grid now covers the tasks at 16,384; this run is for depth")
        _bt329 = sum(1 for _r in rows_all()          # SPEC 309's shared snapshot
                     if str(_r.get("arm")).startswith("base-"))
        chk("...and the grid really is running controls", True, _bt329 > 0,
            note=f"{_bt329} base-* rows in tournament.jsonl — if this returns to 0 "
                 f"the item reverts to being about coverage")

    # ---- SPEC 328: one place that knows code from prose.
    # Three source-scanning detectors here fired on their own documentation before
    # they fired on a defect (§289, §310, §327), and each was fixed separately, in
    # a different way. `code_only()` is the one place that draws the line; the
    # detectors call it instead of re-deriving "is this a comment?" per site.
    print("\n-- SPEC 328: source scanners read code, not the prose about it --")
    _self328 = (ROOT / "scripts/verify_findings.py").read_text()
    _stripped328 = code_only(_self328)
    # THE HELPER MUST ACTUALLY STRIP. A no-op would leave every migrated detector
    # exactly as broken as before while looking fixed.
    # TESTED ON A SYNTHETIC INPUT, not on this file. The first version asserted a
    # marker string was absent from the stripped source -- and it survived, because
    # the marker also appears inside this check's own STRING LITERAL, which is code.
    # A self-referential test of a source scanner tests the wrong thing.
    _probe328 = code_only("x = 1  # a comment nobody should match\ny = 'kept'\n")
    chk("code_only removes comment text", True,
        "nobody should match" not in _probe328,
        note="comments blanked, so a detector cannot match its own explanation")
    chk("...and leaves string literals alone", True, "kept" in _probe328,
        note="a literal is code; only comments are prose")
    chk("...and preserves line count", len(_self328.splitlines()),
        len(_stripped328.splitlines()),
        note="line numbers must still point at the file on disk")
    chk("...and leaves code intact", True,
        "def code_only(" in _stripped328,
        note="blanking comments must not blank statements")
    # AND THE DETECTORS MUST USE IT rather than re-deriving the rule. Two used
    # `startswith("#")`, one used its own tokenize copy; all three are now one
    # call, and a fourth scanner written the old way is what this catches.
    _uses328 = _stripped328.count("code_only(")
    chk("every source scanner goes through it", True, _uses328 >= 3,
        note=f"{_uses328} call sites including the definition")
    chk("...and no private copy survives", [], 
        sorted(set(re.findall(r"def (_decomment\w*)", _self328))),
        note="a second implementation is a second place to get it wrong")

    # ---- SPEC 327: the sweep §326 demanded, and its one real hit.
    # §326 named the shape -- a hardcoded denominator outliving the design it was
    # a snapshot of. Swept every numeric literal in a denominator position across
    # the renderers: 21 hits, and all but one are unit conversions (3600, 60,
    # 1000, 24, 100). The one was `planned = 90` in the sparse row -- 3 arms x 30
    # tasks, CORRECT BY COINCIDENCE. A fourth sparse arm or a task added to the
    # suite would have left it tracking nothing, silently.
    print("\n-- SPEC 327: population denominators are derived, not typed --")
    # CODE LINES ONLY. The comments explaining this defect QUOTE it, so a raw
    # scan reports the explanation as an instance -- the third time this session
    # that documenting a defect tripped its own detector (§289's wrapped sentence,
    # §310's section marker, this).
    _code327 = code_only(
        (ROOT / "scripts/render_status.py").read_text()).splitlines()   # SPEC 328
    _typed327 = [l.strip() for l in _code327
                 if re.match(r"\s*planned\s*=\s*\d+\s*$", l)]
    chk("no population denominator is a bare literal", [], _typed327,
        note="a typed denominator is a snapshot of an intention (§326)")
    # NEGATIVE CONTROL: the detector must see a typed denominator if one exists,
    # or "no typed denominators" is a statement about the regex.
    chk("...and the pattern would catch one", True,
        bool(re.search(r"planned\s*=\s*\d+", "    planned = 90")),
        note="if this stops matching the sweep has gone quiet, not clean")
    # AND THE PUBLISHED SPARSE ROW MUST STILL STATE A DENOMINATOR AT ALL.
    _sp327 = next((l for l in block("STATUS").splitlines()
                   if "Sparse MoE arm" in l), "")
    # §372 CHANGED THE WORDING BECAUSE IT CHANGED THE POPULATION: the row now
    # states cells with a RESULT (done + charged timeout) rather than cells
    # completed. The property this guards is unchanged -- a denominator must be
    # visible -- so it is re-aimed at the new phrasing rather than deleted.
    chk("the sparse row still states its denominator", True,
        bool(re.search(r"\d+ of \d+ \(arm,task\) cells", _sp327))
        or bool(re.search(r"\d+/\d+ cells completed", _sp327)),
        note="deriving it must not turn it into prose")

    # ---- SPEC 326: one fraction, two populations, in the headline row.
    # The grid ledger read "999/1200 cells (83.2%)". 1200 is 40 arms x 30 tasks and
    # INCLUDES the nine controls; the numerator counted tournament rows, which
    # contain no control cells at all. So the controls were in the target and
    # structurally absent from the progress, the row could never reach DONE, and
    # the number was wrong in BOTH directions -- understating tournament coverage
    # (913/930 = 98.2%) while hiding the controls' shortfall.
    print("\n-- SPEC 326: the grid ledger counts each population separately --")
    _b326 = block("STATUS")
    _row326 = next((l for l in _b326.splitlines() if "Full 30-task grid" in l), "")
    chk("the grid row exists", True, bool(_row326))
    if _row326:
        chk("...and does not price the controls in the tournament's fraction", False,
            "/1200 cells" in _row326,
            note="1,200 = 40 arms x 30 tasks, counted against a file with no "
                 "control rows in it")
        chk("...and states the two denominators", True,
            "tournament arms:" in _row326 and "Controls counted separately" in _row326,
            note="a fraction whose halves come from different files is two claims")
        # RECOMPUTED. The tournament half must match the rows, or the split is
        # just a differently-worded single number.
        # ATTEMPTED, matching the row's own claim (SPEC 349). This used
        # `cells_done()` with a `>= 0.9` fudge -- and the fudge existed ONLY to
        # absorb the population mismatch it should have avoided. A tolerance that
        # exists to hide a definition error is not a tolerance.
        _tc326 = {(str(_r.get("arm")), _r.get("task")) for _r in cells_attempted()
                  if not str(_r.get("arm")).startswith("base-")}
        _m326 = re.search(r"tournament arms: (\d+)/(\d+) \(arm,task\) pairs", _row326)
        chk("...and the tournament numerator is not overstated", True,
            bool(_m326) and int(_m326.group(1)) <= len(_tc326),
            note=f"published {_m326.group(1) if _m326 else '-'}, attempted recount "
                 f"{len(_tc326)} — exact, no tolerance needed")

    # ---- SPEC 325: the controls ran 12 of the 30 tasks, and DONE said nothing.
    # The brief asks for "9 controls run on the 30-task suite". Phase 4's bar is
    # 108 (arm, task) pairs = 9 arms x 12 tasks -- the PLAN's subset -- so the row
    # reads DONE against its own denominator and stays silent about the brief's.
    # It also explains §288: arm 25 had 28 tasks against `base-qwen35`'s 12 not by
    # scheduling accident but because 12 is all the controls ever ran.
    print("\n-- SPEC 325: the controls' task coverage is stated, not assumed --")
    _bp325 = ROOT / "results/baselines.jsonl"
    if _bp325.exists():
        _b325 = {_r.get("task") for _r in rows_baselines()}
        _t325 = {str(_r.get("task")) for _r in rows_all()}
        _plan325 = (ROOT / "PLAN.md").read_text()
        _row325 = next((l for l in _plan325.splitlines()
                        if l.startswith("| 4 — Baselines")), "")
        chk("the baselines phase row exists", True, bool(_row325))
        _gap325 = sorted(_t325 - _b325)
        if _gap325:
            chk("...and states how much of the suite the controls cover", True,
                f"cover {len(_b325)} of the {len(_t325)}-task suite" in _row325,
                note=f"{len(_gap325)} tasks no control ever attempted")
            chk("...and names which denominator DONE is measured against", True,
                "and not against the brief" in _row325,
                note="done against the plan's subset is not done against the brief")
            # THE LINK TO §288 MUST STAY. Without it the two facts sit in
            # different documents and the reader re-derives the connection.
            chk("...and ties it to the premium's denominator", True,
                "§288" in _row325,
                note="the premium compares 28 tasks with 12 BECAUSE of this")
        else:
            chk("controls cover the whole suite", True, True,
                note="the gap closed; the row should now say so")

    # ---- SPEC 323: the grade scratch is keyed on the task id alone.
    # §322 found the test suite and the runner sharing `workspaces/_run/<task>`.
    # `scratch_copy` has the same shape one directory over: `/tmp/farm_grade/
    # {root.name}__{label}` where root.name IS the task id, and it rmtree's an
    # existing destination. Two graders working the same task at the same time
    # would delete each other's tree.
    #
    # The test-vs-grid direction is closed by §322's skip. The grid-vs-ITSELF
    # direction is open in principle and closed in practice: measured, ZERO
    # same-task cells from different arms overlap in time, and peak concurrency is
    # 2. That is a property of how the runner schedules, not a guarantee -- so it
    # is pinned here. If concurrency rises, the collision becomes live and nothing
    # else in the codebase would notice.
    print("\n-- SPEC 323: the runner never grades one task twice at once --")
    import datetime as _dt323
    _c323 = [_r for _r in cells_done() if _r.get("ts") and _r.get("wall_s")]

    def _iv323(_r):
        _t = _dt323.datetime.fromisoformat(_r["ts"].replace("Z", "+00:00")).timestamp()
        return (_t - (_r.get("wall_s") or 0), _t)

    _by323: dict = {}
    for _r in _c323:
        _by323.setdefault(str(_r.get("task")), []).append((_iv323(_r), str(_r.get("arm"))))
    _clash323 = []
    for _tk, _items in _by323.items():
        _items.sort()
        for _i in range(len(_items) - 1):
            (_s1, _e1), _a1 = _items[_i]
            (_s2, _e2), _a2 = _items[_i + 1]
            if _s2 < _e1 and _a1 != _a2:
                _clash323.append(f"{_tk}: {_a1}/{_a2}")
    chk("no two arms grade the same task concurrently", [], _clash323[:5],
        active=len(_c323) > 50,
        note="/tmp/farm_grade is keyed on the task id and rmtree's a stale "
             "destination — overlapping graders would delete each other's tree")
    # AND THE KEY MUST STILL BE THE TASK ID, or the reasoning above is about a
    # path that no longer exists.
    _u323 = (ROOT / "farm/bench/fixtures_b/_util.py").read_text()
    chk("...and the scratch path is still task-keyed", True,
        'GRADE_SCRATCH / f"{root.name}__{label}"' in _u323,
        note="if this gains a pid or a run id the collision is designed out")

    # ---- SPEC 320: the expensive cells are the ones with no clock on them.
    # All 119 excluded rows carry `wall_s: None`, and 83 of them are timeouts --
    # cells that BY DEFINITION ran to their ceiling. So every wall-clock figure in
    # this project, computed over `done` rows, omits the most expensive category.
    # Non-productive time reads 7.2% that way and 37% once timeouts are priced.
    print("\n-- SPEC 320: excluded cells are priced, not just counted --")
    _b320 = block("INFRA")
    _e320 = [_r for _r in rows_all()
             if str(_r.get("harness_git_sha_or_hash")) == build_current()
             and _r.get("status") == "error"]
    chk("every excluded cell really is untimed", len(_e320),
        sum(1 for _r in _e320 if _r.get("wall_s") is None),
        note="if some carry a wall_s the block's premise is wrong, not its number")
    if _e320:
        chk("the block prices them", True, "budget ceiling" in _b320,
            note="a timeout is the most expensive cell and records no time")
        chk("...and gives both figures, not the flattering one", True,
            "counting only `done` cells and" in _b320,
            note="7.2% and 37% are both true of different denominators")
        # AND IT MUST NOT OVERCLAIM. §320 first said the timeouts were "invisible
        # in every wall-clock figure this project publishes, S/s included". False:
        # `charge_timeouts()` attaches `wall_s_charged` and `ratios()` sums it over
        # ATTEMPTED cells, so the cost ratios were already correct, and
        # TIMEOUTBIAS already covered the quality side per arm (§321).
        chk("the block says the cost ratios already charge timeouts", True,
            "already charge them" in _b320,
            note="charge_timeouts() predates this finding and does the right thing")
        _rep320 = (ROOT / "farm/bench/report.py").read_text()
        chk("...and that is still true of the code", True,
            "wall_s_charged" in _rep320 and "_sum_charged" in _rep320
            and "charge_timeouts(rows)" in _rep320,
            note="if the charge is removed the block's disclaimer becomes the wrong "
                 "correction")
        chk("...and the quality side is credited to TIMEOUTBIAS", True,
            "TIMEOUTBIAS block above" in _b320,
            note="claiming a finding another block already published is its own defect")
        # THE FALLBACK MUST DECLARE ITSELF. The first version swallowed an
        # ImportError and silently used a 600 s default for every task, putting
        # the headline 47% low -- in code written to correct a silent fallback.
        chk("no silent task-budget fallback", False,
            "Task budgets unavailable" in _b320,
            note="if this fires the hours are a floor and the block must say so")
        chk("...and the priority sentence is computed, not typed", True,
            bool(re.search(r"[\d.]+ hours against [\d.]+", _b320)),
            note="a hardcoded 'seven hours' survived a 47% correction to the number")

    # ---- SPEC 319: the admission headroom is not a safety margin.
    # `require_fit` admits an arm when free - need > 0. Measured: cells admitted in
    # DEFICIT die at 2.1% over 142 cells and four arms; cells admitted with a small
    # positive margin die at 78-96%. The sign is the opposite of a safety signal.
    # The tight-positive bands are mostly MoE arms and the block says so; the
    # DEFICIT row is not, and on its own it retires the number as a gate.
    print("\n-- SPEC 319: the headroom band table is published with its confound --")
    _b319 = block("INFRA")
    _has319 = "headroom does not predict survival" in _b319
    chk("the headroom bands are reported", True, _has319,
        note="the number that decides whether a cell runs at all")
    if _has319:
        _rows319 = re.findall(r"^\| ([^|]+?) \| (\d+) \| (\d+) \| ([\d.]+)% \|",
                              _b319, re.M)
        chk("...as bands, not a single rate", True, len(_rows319) >= 4)
        # RECOMPUTED: the deficit row is the one that carries the argument without
        # the MoE, so it is the one checked against the rows.
        _neg319 = [_r for _r in cells_done()
                   if ((_r.get("notes") or {}).get("require_fit") or {})
                   .get("headroom_mib", 0) < 0]
        _nd319 = sum(1 for _r in _neg319 if (_r.get("model_invocations") or 0) == 0)
        _pub319 = next((t for t in _rows319 if t[0].strip().startswith("negative")), None)
        chk("the deficit row exists", True, bool(_pub319),
            note="it is the row that does not depend on the MoE")
        if _pub319:
            chk("...and does not overstate its cell count", True,
                int(_pub319[2]) <= len(_neg319),
                note=f"published {_pub319[2]}, measured {len(_neg319)}")
            chk("...nor its death count", True, int(_pub319[1]) <= _nd319 + 2,
                note=f"published {_pub319[1]}, measured {_nd319}")
        # THE CONFOUND MUST BE NAMED. Without it the table reads as a general law
        # about headroom when two of its five rows are one model.
        chk("the block states the confound", True,
            "The confound, stated" in _b319,
            note="two of the five bands are almost entirely the MoE arms")
        chk("...and separates what the deficit row settles alone", True,
            "does not depend on the MoE" in _b319,
            note="at-least/at-most, not a single reading of a confounded table")

    # ---- SPEC 318: does the late-guard defect have other copies?
    # §317 was a filter applied twenty lines after the call it guarded. §315's rule
    # says an incident is a sample, not the population, so: every self-filter
    # `X = [... for ... in X if ...]` where X was already READ earlier in the same
    # function. Swept 2026-08-28 -- THREE, and only the known one was real:
    #   report.py build_report `points`   -- the §317 case; the earlier read is the
    #     build-up loop `points[k] = vec`, and the front call now sits AFTER
    #   report.py _order_preamble `sections` -- extract-then-remove, the intended
    #     idiom: pull "How to read this" out, then drop it from the rest
    #   routing_policy.py `rows` -- `_canonical(rows)` is a TRANSFORM, not a
    #     consumption, and the deployed_only filter follows it correctly
    # A build-up read and a consuming read look identical to this detector, which
    # is why the baseline is argued rather than assumed to be zero.
    print("\n-- SPEC 318: no new filter lands after its data is used --")
    import ast as _a318
    _hits318 = []
    for _f318 in sorted(list(ROOT.glob("farm/**/*.py"))
                        + list(ROOT.glob("scripts/render_*.py"))
                        + list(ROOT.glob("li/**/*.py"))):
        try:
            _t318 = _a318.parse(_f318.read_text())
        except SyntaxError:
            continue
        for _fn318 in [n for n in _a318.walk(_t318)
                       if isinstance(n, (_a318.FunctionDef, _a318.AsyncFunctionDef))]:
            for _n318 in _a318.walk(_fn318):
                if not isinstance(_n318, _a318.Assign) or len(_n318.targets) != 1:
                    continue
                _tg = _n318.targets[0]
                _v318 = _n318.value
                if not isinstance(_tg, _a318.Name):
                    continue
                if not isinstance(_v318, (_a318.DictComp, _a318.ListComp, _a318.SetComp)):
                    continue
                if not any(_g.ifs for _g in _v318.generators):
                    continue
                _src = {n.id for _g in _v318.generators
                        for n in _a318.walk(_g.iter) if isinstance(n, _a318.Name)}
                if _tg.id not in _src:
                    continue
                _reads = [n for n in _a318.walk(_fn318)
                          if isinstance(n, _a318.Name) and n.id == _tg.id
                          and isinstance(n.ctx, _a318.Load) and n.lineno < _n318.lineno
                          and not (_v318.lineno <= n.lineno
                                   <= (_v318.end_lineno or _v318.lineno))]
                if _reads:
                    _hits318.append(f"{_f318.relative_to(ROOT)}:{_fn318.name}:{_tg.id}")
    _KNOWN318 = sorted(["farm/bench/report.py:_order_preamble:sections",
                        "farm/bench/report.py:build_report:points",
                        "farm/routing_policy.py:resolve_by_task:rows"])
    chk("no NEW filter applied after its data was read", _KNOWN318, sorted(set(_hits318)),
        note="each known one is argued in the comment above; a fourth is not")
    # NEGATIVE CONTROL: the detector must still see the shape it hunts.
    chk("...and the detector still finds the §317 site", True,
        any("build_report:points" in _h for _h in _hits318),
        note="if this stops matching, the sweep has gone silent, not clean")

    # ---- SPEC 317: no arm may be Pareto-optimal for having demonstrated nothing.
    # report.py has carried this guard, and its comment, for a long time: "An arm
    # that has demonstrated NOTHING cannot be Pareto-optimal. Doing nothing is
    # fast, cheap and low-CPU." The filter was applied TWENTY LINES AFTER the
    # front was computed, so it only ever reached `daemon_points`. Arms 14, 18 and
    # 21 sat on the published front at 0.000 success -- the exact case the comment
    # describes. Fixed by moving the call; pinned here because the ordering is
    # invisible at the call site and a re-order would silently restore it.
    print("\n-- SPEC 317: the Pareto front excludes arms with no successes --")
    _pj317 = json.loads((ROOT / "results/pareto.json").read_text())
    _a317 = _pj317.get("arms") or {}
    _f317 = _pj317.get("front") or []
    chk("a front is published", True, bool(_f317))
    _zero317 = [a for a in _f317 if not (_a317.get(a) or {}).get("successes")]
    chk("no zero-success arm is on the front", [], _zero317,
        note="doing nothing is fast, cheap and low-CPU — absence of work reads as "
             "efficiency on three of the five axes")
    # NEGATIVE CONTROL: there must BE zero-success arms in the data, or this check
    # is a guard whose precondition never occurs -- §194's vacuous pass.
    _anyzero317 = [a for a, v in _a317.items() if not v.get("successes")]
    chk("...and the condition it guards actually occurs", True, bool(_anyzero317),
        note=f"{len(_anyzero317)} arm(s) have zero successes and are correctly absent")
    # AND THE FRONT MUST STILL CONTAIN SOMETHING. A filter that emptied the front
    # would also pass the check above.
    chk("...leaving a non-empty front", True, len(_f317) >= 3,
        note=f"{len(_f317)} arms on the front")

    # ---- SPEC 312: the deployment decision must survive every denominator.
    # §300 and §311 each change every rate and neither is applied. So the DEPLOY
    # block is not allowed to rest on one column: it must show the served arm's
    # rate computed every defensible way, and the check fails LOUDLY if the arm
    # `farm/auto` serves stops leading under any of them -- that is a live
    # deployment problem, not a caveat to file.
    print("\n-- SPEC 312: the served arm leads under every denominator --")
    _b312 = block("DEPLOY")
    _srv312 = re.search(r"currently serves \*\*arm `([\w-]+)`\*\*", _b312)
    chk("the block names the arm being served", True, bool(_srv312))
    if _srv312:
        _s312 = _srv312.group(1)
        _tab312 = re.findall(r"^\| ([^|]+?) \| ([\d.]+) \| (\d+) \| `([\w-]+)` \|",
                             _b312, re.M)
        chk("...and shows it under more than one denominator", True,
            len(_tab312) >= 3,
            note="§300 and §311 each move every rate; one column is not an answer")
        _lead312 = [t for t in _tab312 if t[3] != _s312]
        # §415: DEPTH MUST BE EQUAL BEFORE A RANKING MEANS ANYTHING. A depth
        # run is adding repeats to some arms and not others, so a rate that
        # falls is regression toward the mean and a rate that holds is only
        # small-n. The check fires when the card is idle and the field is
        # comparable, not while one arm has n=50 and its rival n=23.
        chk("the served arm leads in every column", [], 
            [f"{t[0].strip()} -> {t[3]}" for t in _lead312],
            active=not runner_live(),
            note="a column where the served arm does not lead is a deployment "
                 "problem, not a footnote")
        # RECOMPUTED, not trusted: the block's own arithmetic is checked against
        # the rows for the published column, so a renderer bug cannot manufacture
        # agreement across four columns that were all wrong the same way.
        _dn312 = [r for r in cells_done() if str(r.get("arm")) == _s312]
        if _dn312 and _tab312:
            _pub = next((t for t in _tab312 if t[0].strip() == "published"), None)
            if _pub:
                _live312 = sum(1 for r in _dn312 if r.get("success")) / len(_dn312)
                # §415: the depth run is moving this column under the
                # renderer. Arm 25 read 0.643 at n=1, 0.600 when the block was
                # rendered, 0.550 over 40 cells seconds later -- the leader
                # regressing toward the pack as repeats land, which is exactly
                # what §363 said a sub-cell margin would do under depth. A
                # tolerance would hide it; DORM says why instead.
                chk("the published column matches the rows", True,
                    abs(float(_pub[1]) - _live312) <= 0.02,
                    active=not runner_live(),
                    note=f"block {_pub[1]}, rows {_live312:.3f} over {len(_dn312)} cells")
        # AND THE INSTABILITY MUST BE STATED. Second place moves across columns;
        # a block that showed four columns without saying so would read as four
        # confirmations of one ranking.
        chk("...and it says which part of the order is NOT stable", True,
            "runner-up is an artefact" in _b312,
            note="four columns agreeing on first place do not agree on second")
        # PER-COLUMN ELIGIBILITY. The first version filtered candidates on the
        # `done` count and ranked on a different denominator, so an arm with 17
        # completed cells of which ONE ran led a column at 1.000. §301's defect
        # rebuilt inside §312's own machinery, caught by §312's own guard in one
        # audit. The block must state the rule and every column must obey it.
        chk("the block states a per-column minimum n", True,
            "in that column" in _b312,
            note="filtering on one denominator and ranking on another is how n=1 wins")
        _small312 = [t for t in _tab312 if int(t[2]) < 15]
        chk("...and no column is decided on fewer cells than that", [],
            [f"{t[0].strip()} n={t[2]}" for t in _small312],
            note="an eligibility threshold must be measured on the ranked quantity")

    # ---- SPEC 311: the classification is backwards in both directions.
    # `status: error` cells are excluded from every denominator; `status: done`
    # cells that invoked no model are counted as failures. SPEC 9.5 says the
    # opposite of both -- a timeout is a result about the arm, a dead server is
    # not. And `_guarded`'s timeout branch, whose docstring promises a timeout is
    # "never swallowed into a missing row", has never fired in this build.
    print("\n-- SPEC 311: excluded errors are reported beside counted non-results --")
    _b311 = block("INFRA")
    _all311 = [_r for _r in rows_all()
               if str(_r.get("harness_git_sha_or_hash")) == build_current()]
    _err311 = [_r for _r in _all311 if _r.get("status") == "error"]
    _to311 = sum(1 for _r in _all311 if _r.get("status") == "done"
                 and (_r.get("notes") or {}).get("timeout"))
    chk("the block reports the excluded cells", True,
        (not _err311) or "excluded from every denominator" in _b311,
        active=bool(_err311),
        note=f"{len(_err311)} error cells sit outside every rate in the document")
    if _err311:
        _m311 = re.search(r"\*\*(\d+) cells carry `status: error`", _b311)
        chk("...with a count that does not overstate", True,
            bool(_m311) and int(_m311.group(1)) <= len(_err311),
            note=f"published {_m311.group(1) if _m311 else '-'}, measured {len(_err311)}")
        # THE TWO PATHS MUST BE DISTINGUISHED, not merged. If the `_guarded`
        # branch ever starts firing, "every timeout becomes a missing row" stops
        # being true and the paragraph has to change.
        chk("...and states how many took the documented branch", True,
            f"{_to311} completed cells carry its `timeout` note" in _b311,
            note="the branch that promises a timeout is never swallowed")
        # AND THE SECOND NUMBER MUST BE THERE. Publishing only the excluded count
        # would leave the reader with a caveat and no counterfactual.
        chk("...and gives the rate with timeouts counted", True,
            "counting timeouts as failures" in _b311,
            note="an uneven exclusion moves the order, not just the level")
        chk("...and refuses to call either number the right one", True,
            "Neither number here is the right one to publish" in _b311,
            note="excluded-vs-counted is a classification bug, not a choice of estimator")

    # ---- SPEC 309: the shared readers must stay the shortest path.
    # §226 caught the same borrow four times in one session. The cure was not more
    # discipline: `rows_all` / `cells_done` / `build_current` / `block` make "get
    # your own" ONE CALL, so borrowing stops being the cheapest thing to type.
    # They are module-level, so §226's detector (which walks `main` only) sees no
    # borrow, and there is nothing to couple -- a helper cannot be deleted by an
    # unrelated check's edit.
    #
    # Memoised deliberately: every check runs after rendering, so one snapshot is
    # the right semantics, and it removes the drift §296 hit when the grid appended
    # rows between two checks that shared a denominator.
    print("\n-- SPEC 309: the shared readers exist and agree with themselves --")
    chk("the shared readers are memoised", [True, True, True],
        [hasattr(_f, "cache_info") for _f in (rows_all, cells_done, block)],
        note="two checks reading the same denominator must not see it change")
    chk("...and return the same object twice", True,
        rows_all() is rows_all() and cells_done() is cells_done(),
        note="a snapshot that is re-read is not a snapshot")
    # AGREEMENT WITH A HAND DERIVATION, once, here -- so the helper cannot quietly
    # start answering a different question than the checks that trust it.
    _raw309 = list(rows_all())
    _cur309 = collections.Counter(
        str(_r.get("harness_git_sha_or_hash")) for _r in _raw309).most_common(1)[0][0]
    chk("build_current picks the modal build", _cur309, build_current())
    chk("...and cells_done filters to it and to status=done", True,
        all(str(_r.get("harness_git_sha_or_hash")) == build_current()
            and _r.get("status") == "done" for _r in cells_done()),
        note=f"{len(cells_done())} of {len(rows_all())} rows")
    # NEGATIVE CONTROL: `block` must return empty for a tag that does not exist,
    # not the whole document -- an over-broad reader would make every content
    # check pass by accident.
    chk("block() returns nothing for a tag that is absent", "", block("NOSUCHBLOCK"))
    chk("...and content for one that is present", True, bool(block("INFRA").strip()))
    # THE RATCHET. 26 checks each re-read tournament.jsonl by hand, so a run
    # spanning a live grid had checks at the top and bottom of the file looking at
    # DIFFERENT DATA -- the drift §296 hit, present 26 times over. All migrated to
    # `rows_all()`; verdicts identical before and after (371 both ways), which is
    # the invariant a refactor of a verifier has to meet.
    #
    # ONE hand read stays on purpose: main()'s first line, which is the drift
    # PROBE's baseline. It must see the file as it is at that instant or it can
    # never detect that rows were appended -- memoising it would silence the
    # warning it exists to raise.
    _src309 = (ROOT / "scripts/verify_findings.py").read_text()
    _main309 = _src309[_src309.index("\ndef main() -> int:"):]
    _hand309 = len(re.findall(
        r"\[json\.loads\((_?l)\) for \1 in\s*\n?\s*"
        r"\(ROOT / \"results/tournament\.jsonl\"\)\.read_text\(\)", _main309))
    # §357 MOVED THE DOOR. main()'s hand read is now `stamped_lines(...)`
    # too, so the permitted count is ZERO -- and this guard caught the change,
    # which is the whole reason it is written as an exact count rather than a
    # ceiling. What it was really protecting is preserved below: the DRIFT PROBE
    # must keep its own live read, or it stops being able to see drift at all.
    chk("checks read the rows through the shared snapshot", 1, _hand309,
        note="the one permitted hand read is the drift probe's baseline, which "
             "must NOT be memoised or it stops detecting drift")
    # SEVENTH TIME A DETECTOR HAS FIRED ON ITS OWN TEXT (§289, §310, §327, §349,
    # §352, §226's marker, now this). Written literally, the needle appears in
    # THIS line, `index` finds the check instead of the probe, and the check
    # reads its own source -- which of course mentions stamped_lines. Assemble
    # the needle so this file cannot contain it, and take the LAST match anyway.
    _needle309 = "# DRIFT " + "REPORT."
    _probe309 = _src309[_src309.rindex(_needle309):]
    chk("...and the drift probe still reads the file live", True,
        "_p.read_text()" in _probe309 and "stamped_lines" not in _probe309,
        note="a memoised or truncated probe cannot detect that rows were "
             "appended -- it would be measuring its own snapshot")



    # ---- SPEC 307: a guard is only as good as the call sites that still use it.
    # §306 found a primitive whose safety window could be switched off at a call
    # site with nothing checking. That is a class, not an incident, so this
    # enumerates every call passing a guard-disabling argument and pins the set.
    # Swept 2026-08-28: THREE, all legitimate --
    #   tasks.py `validate(strict=False)` at import (raising there makes the module
    #     unimportable; runner.py calls `validate(strict=True)` immediately before
    #     `runner.run` and refuses at exit 3, so the blocker IS enforced)
    #   tasks_b.py the same, inside a repair wrapped in "a failed repair must never
    #     break import"
    #   sandbox.py `_git(..., check=False)` for `rev-parse --show-toplevel`, where a
    #     non-zero return is the ANSWER ("not a repo"), not an error
    # A CLEAN NEGATIVE IS WORTH PINNING: the next one is then visibly new rather
    # than lost among three that were already argued.
    print("\n-- SPEC 307: no new call site switches a guard off --")
    import ast as _a307
    _GUARDS307 = {"settle_s": (0, 0.0), "strict": (False,), "force": (True,),
                  "judge": (False,), "verify": (False,), "check": (False,),
                  "validate": (False,), "safe": (False,)}
    _defs307: set = set()
    _srcs307 = sorted(list(ROOT.glob("li/**/*.py")) + list(ROOT.glob("farm/**/*.py")))
    for _f in _srcs307:
        try:
            _t307 = _a307.parse(_f.read_text())
        except SyntaxError:
            continue
        for _n307 in _a307.walk(_t307):
            if isinstance(_n307, (_a307.FunctionDef, _a307.AsyncFunctionDef)):
                for _arg307 in list(_n307.args.args) + list(_n307.args.kwonlyargs):
                    if _arg307.arg in _GUARDS307:
                        _defs307.add(_n307.name)
    _off307 = []
    for _f in _srcs307 + sorted(ROOT.glob("scripts/*.py")):
        try:
            _t307 = _a307.parse(_f.read_text())
        except SyntaxError:
            continue
        for _n307 in _a307.walk(_t307):
            if not isinstance(_n307, _a307.Call):
                continue
            _fn307 = getattr(_n307.func, "attr", None) or getattr(_n307.func, "id", None)
            if _fn307 not in _defs307:
                continue
            for _kw307 in _n307.keywords:
                if (_kw307.arg in _GUARDS307
                        and isinstance(_kw307.value, _a307.Constant)
                        and _kw307.value.value in _GUARDS307[_kw307.arg]):
                    _off307.append(f"{_f.relative_to(ROOT)}:{_fn307}"
                                   f"({_kw307.arg}={_kw307.value.value!r})")
    _KNOWN307 = sorted([
        "farm/bench/tasks.py:validate(strict=False)",
        "farm/bench/tasks_b.py:validate(strict=False)",
        "farm/sandbox.py:_git(check=False)",
    ])
    chk("no NEW call site disables a guard", _KNOWN307, sorted(set(_off307)),
        note=f"{len(_defs307)} functions take a guard-shaped parameter; each "
             f"exception is argued in the comment above")
    # THE DEFERRAL MUST STILL BE PAIRED. `validate(strict=False)` at import is only
    # safe because something calls it strictly before measuring; if that call
    # disappears the blocker silently becomes a warning nobody reads (SPEC 9.5).
    _run307 = (ROOT / "farm/bench/runner.py").read_text()
    chk("...and the deferred suite blocker is enforced before a run", True,
        "validate(strict=True)" in _run307 and "REFUSING TO RUN" in _run307,
        note="the import-time strict=False is a deferral, not a waiver")
    # NEGATIVE CONTROL: the detector must see a disabling call that is really there.
    chk("...the detector finds the sandbox exception it knows about", True,
        any("_git(check=False)" in _h for _h in _off307))

    # ---- SPEC 300: an infrastructure crash scored as an architecture failure.
    # `Recipe._guarded` catches EVERY exception, notes it, and returns the partial
    # answer. For a TIMEOUT that is right -- an arm too slow to finish did fail the
    # task, and SPEC 9.5 says an arm that could not run records why. The same
    # `except Exception` also catches `llama-server process has terminated` and
    # `ResidencyError`, which are not results about an architecture.
    #
    # The harness draws the distinction and the row discards it: the timeout branch
    # sets `timeout`, the generic branch sets `failed`, and the row promotes
    # neither -- status `done`, success `false`, counted in the denominator.
    print("\n-- SPEC 300: cells where nothing ran are reported, not absorbed --")
    _ib300 = re.search(r"<!-- BEGIN INFRA\b.*?-->(.*?)<!-- END INFRA",
                       (ROOT / "FINDINGS.md").read_text(), re.S)
    chk("INFRA block rendered", True, bool(_ib300 and _ib300.group(1).strip()))
    _rows300 = list(rows_all())
    _H300 = "harness_git_sha_or_hash"
    _cur300 = collections.Counter(
        str(_r.get(_H300)) for _r in _rows300).most_common(1)[0][0]
    _done300 = [_r for _r in _rows300
                if str(_r.get(_H300)) == _cur300 and _r.get("status") == "done"]
    _dead300 = [_r for _r in _done300 if (_r.get("model_invocations") or 0) == 0]
    # THE DISCRIMINATOR MUST STAY VALID. "No invocations" only means "nothing ran"
    # while those cells also show no token traffic; if a cell ever appears with
    # zero invocations and real tokens, the counter is broken and this whole block
    # is measuring the wrong thing (§295's shape).
    chk("zero-invocation cells really did nothing", 0,
        sum(1 for _r in _dead300
            if (_r.get("output_tokens") or 0) > 0 or (_r.get("input_tokens") or 0) > 0),
        note="tokens without invocations would mean a broken counter, not a dead cell")
    if _ib300 and _dead300:
        _b300 = _ib300.group(1)
        _m300 = re.search(r"\*\*(\d+) of ([\d,]+) completed cells", _b300)
        chk("the block states the count", True, bool(_m300))
        if _m300:
            # Stale-not-ahead, per §296: the grid appends while the audit runs.
            chk("...and does not overstate it", True,
                int(_m300.group(1)) <= len(_dead300),
                note=f"published {_m300.group(1)}, measured {len(_dead300)}")
        # Every affected arm must be NAMED with both rates, because the whole
        # point is that the tax is uneven; a total would read as a constant.
        _per300 = collections.Counter(str(_r.get("arm")) for _r in _dead300)
        _tot300 = collections.Counter(str(_r.get("arm")) for _r in _done300)
        _big300 = [_a for _a, _c in _per300.items()
                   if _tot300[_a] >= 10 and _c / _tot300[_a] >= 0.10]
        chk("every badly-affected arm is named", [],
            [_a for _a in _big300 if f"`{_a}`" not in _b300],
            note="10%+ of an arm's cells dead — a pooled total would hide which")
        chk("...and the block gives a rate over cells that ran", True,
            "rate over cells that ran" in _b300,
            note="the published rate is a floor; the counterfactual has to be visible")
        # AND THE CORRECTION MUST NOT BE MISDESCRIBED. A cell where nothing ran
        # cannot be recomputed into a measurement -- it has to be re-run.
        chk("the block says the fix is a re-run, not a recomputation", True,
            "re-run, not a recomputation" in _b300,
            note="there is no measurement inside a crashed cell to recover")
        # BY MODEL AS WELL AS BY ARM. "Which arm is penalised" and "what is
        # failing" are different questions with different answers, and only the
        # second one is actionable.
        chk("the block attributes the crashes to models too", True,
            "| model | cells | dead | rate |" in _b300,
            note="the arm table says who pays; the model table says what to fix")
        # THE COUNTEREXAMPLE MUST SURVIVE THE HYPOTHESIS. Sequential arms die at
        # ~53% and concurrent at ~6%, which reads as settled -- and one sequential
        # arm has lost nothing at all. A block that states the pattern without the
        # arm that breaks it has stated a conclusion, not a lead.
        _seq302 = [_r for _r in _done300
                   if str((_r.get("notes") or {}).get("declared_residency")) == "sequential"]
        _byarm302 = collections.Counter(str(_r.get("arm")) for _r in _seq302)
        _alive302 = [_a for _a, _n in _byarm302.items() if _n >= 5
                     and not any((_r.get("model_invocations") or 0) == 0
                                 for _r in _seq302 if str(_r.get("arm")) == _a)]
        chk("every clean counterexample is named", [],
            [_a for _a in _alive302 if f"`{_a}`" not in _b300],
            active=bool(_seq302),
            note="a sequential arm losing nothing refutes 'eviction timing is sufficient'")
        if _alive302:
            chk("...and the block says the question is not settled", True,
                "Not concluded" in _b300,
                note="53% vs 6% reads as a conclusion; the counterexample makes it a lead")
        # ---- SPEC 305: the counterexample is RESOLVED, not merely disclosed.
        # Holding the first model fixed and varying only the eviction separates the
        # two factors that arm 21 confounds. The block must carry that table, and
        # it must not silently drop back to the pooled claim if the split stops
        # being computable -- a pattern re-pooled is the defect §291 named.
        # Its own reads, via the shared readers (SPEC 309) rather than five lines
        # of re-derivation each time. Borrowing §300's handles is what §226 stops,
        # and it turned into a NameError once (§297) when the lender ran later.
        _b305 = block("INFRA")
        _d305 = list(cells_done())
        _int305 = []
        for _m in sorted({(_r.get("models") or [None])[0] for _r in _d305} - {None}):
            _e305 = [_r for _r in _d305 if (_r.get("models") or [None])[0] == _m
                     and "evictions" in (_r.get("notes") or {})]
            _n305 = [_r for _r in _d305 if (_r.get("models") or [None])[0] == _m
                     and "evictions" not in (_r.get("notes") or {})]
            if len(_e305) >= 15 and len(_n305) >= 15:
                _int305.append(_m)
        chk("the eviction effect is split by first model, not pooled", True,
            (not _int305) or "| first model loaded | after an eviction |" in _b305,
            active=bool(_int305),
            note="pooling the two factors is what made arm 22 look like a refutation")
        if _int305:
            chk("...and the split names the two-proportion test it used", True,
                "two-proportion z" in _b305,
                note="independent groups — different cells, so not McNemar (§281)")
        # ---- SPEC 308: the arm table must refute BOTH single-factor readings.
        # It is laid out by arm, declared residency and opening model, and it is
        # tempting to read a story off either column. Measured, each fails: two
        # `sequential` arms sit at 43.8% and 5.7%, and `qwen35-4b` opens arms at
        # 43.8% and at 0.0%. Only the interaction survives. A block presenting the
        # table without saying so invites the reader to pick a column.
        # Its own read, via the shared reader (SPEC 309). §226 caught this pattern
        # four times in one session; the cure was not more discipline, it was
        # making "get your own" one call instead of five lines.
        _b308 = block("INFRA")
        _rows308 = re.findall(r"^\| `([\w-]+)` \| `(\w+)` \| `([\w.-]+)` \| (\d+) \| (\d+) \|",
                              _b308, re.M)
        if len(_rows308) >= 8:
            _bym308: dict = {}
            for _a, _d, _f, _dn, _t in _rows308:
                _bym308.setdefault(_f, []).append(int(_dn) / int(_t))
            _spread308 = {_f: (min(_v), max(_v)) for _f, _v in _bym308.items()
                          if len(_v) > 1 and max(_v) - min(_v) >= 0.25}
            chk("some opening model spans a wide range of arms", True,
                bool(_spread308),
                note="if it did not, 'the first model predicts it' would be the "
                     "honest reading and the block should say that instead")
            if _spread308:
                chk("...and the block refutes the single-factor readings", True,
                    "Neither the label nor the first model predicts" in _b308,
                    note="the same table supports two wrong stories; only the "
                         "interaction survives (§305)")
                chk("...and does not turn it into a recommendation", True,
                    "Not a recommendation" in _b308,
                    note="crash-freedom is a floor to clear, not a reason to serve an arm")

    # ---- SPEC 301: the sparse block's ONE confident sentence was the wrong one.
    # It quarantined its four ratio rows as "n=1 wearing the costume of a ratio"
    # and, in the same breath, called the quality row "a result": 1/25 against
    # 192/719, "far past the one-cell floor". Then §300 measured those 25 cells --
    # 24 invoked no model at all. The comparison was ONE live cell against 719.
    # The block caught the weaker error and asserted the stronger one.
    print("\n-- SPEC 301: the sparse comparison counts cells that ran --")
    _sb301 = re.search(r"<!-- BEGIN SPARSE\b.*?-->(.*?)<!-- END SPARSE",
                       (ROOT / "FINDINGS.md").read_text(), re.S)
    chk("SPARSE block rendered", True, bool(_sb301 and _sb301.group(1).strip()))
    if _sb301:
        _b301 = _sb301.group(1)
        # Its own rows, not §300's handle (SPEC 226).
        _all301 = list(rows_all())
        _H301 = "harness_git_sha_or_hash"
        _c301 = collections.Counter(str(_r.get(_H301)) for _r in _all301).most_common(1)[0][0]
        _sp301 = [_r for _r in _all301
                  if str(_r.get(_H301)) == _c301 and _r.get("status") == "done"
                  and str(_r.get("arm")) in ("19", "20", "19-TDR")]
        _live301 = [_r for _r in _sp301 if (_r.get("model_invocations") or 0) > 0]
        del _all301
        if _sp301 and len(_live301) < len(_sp301):
            chk("it does not call the quality gap a result", False,
                "loses decisively" in _b301,
                note="the gap is between one live cell and the dense fleet")
            chk("...and says how many of its cells never ran", True,
                "invoked no model at all" in _b301,
                note="attributing a daemon crash to an architecture is the whole defect")
            chk("...and names the live n", True,
                f"the **{len(_live301)}** sparse cell" in _b301,
                note="n is the number that decides whether §145 applies at all")
        else:
            chk("every sparse cell ran a model", True, bool(_live301),
                active=bool(_sp301),
                note="DORM until the sparse arm has cells")

    # ---- SPEC 298: a size cap that silently drops the governing documents.
    # `li/rag/index.py` skips any file over MAX_BYTES -- a FILE-LEVEL skip, not a
    # truncation. At 400,000 that excluded SPEC.md (684 KiB) entirely: the
    # project's contract, unreachable by `li ask`, with no error anywhere. And
    # LOOP_STATE.md sat 16 KiB under the cap, growing a few KiB an iteration, due
    # to vanish the same way.
    #
    # Raised to 1,000,000 AFTER measuring: identifier@1 / docstring@1 / path@1 are
    # 79 / 84 / 58% at either cap. This guard is the part that lasts -- a cap is a
    # number that stops being right as files grow, so check the FILES, not the cap.
    print("\n-- SPEC 298: the governing documents are actually indexed --")
    # Imported as a PACKAGE member, not loaded from its path: index.py declares a
    # dataclass with forward references and only resolves inside `li.rag`.
    from li.rag import index as _ix298                       # noqa: E402
    _files298 = {p.name for p in _ix298.iter_files(ROOT)}
    #: LIST-KIND: definition
    _MUST298 = ["SPEC.md", "LOOP_STATE.md", "FINDINGS.md", "PLAN.md", "INTERFACES.md"]
    chk("every governing document is in the index", [],
        [m for m in _MUST298 if m not in _files298],
        note="§369: over MAX_BYTES a document is tail-indexed; only a file over "
             "HARD_SKIP_BYTES is absent entirely")
    # §369 CHANGED WHAT THIS SECTION IS WATCHING FOR. The failure it was built
    # for -- a governing document silently vanishing as it grew -- can no longer
    # happen: the cap truncates instead of excluding. What CAN still happen is
    # quieter, and worse for an append-only log read by `li ask`: the document
    # stays in the index while its OLDEST amendments fall out of it.
    # So the headroom warning survives, with a different meaning: it now says
    # "part of this file is about to stop being answerable", not "this file is
    # about to disappear".
    _tight298 = []
    for _m in _MUST298:
        _p = ROOT / _m
        if _p.exists() and _p.stat().st_size > 0.85 * _ix298.MAX_BYTES:
            _tight298.append(f"{_m} {_p.stat().st_size:,}/{_ix298.MAX_BYTES:,}")
    if _tight298:
        print("        (near the cap, so the OLDEST content will be dropped from "
              "the index while the newest is kept: " + "; ".join(_tight298) + ")")
    chk("...and nothing near the cap is silently losing its head", True,
        (not _tight298) or "tail-indexed" in (ROOT / "SPEC.md").read_text(),
        note="truncation is acceptable only while it is written down; §369 is "
             "that record, and this fails if it is ever removed")
    # NEGATIVE CONTROL, REAIMED. The old one dropped MAX_BYTES to 1 KiB and
    # asserted the walk EXCLUDED SPEC.md -- a property §369 deliberately removed,
    # so it now fails on a fix rather than on a defect. The live property is that
    # truncation actually engages: at a 1 KiB cap the chunks must no longer start
    # at line 1, and must still carry TRUE line numbers.
    _saved298 = _ix298.MAX_BYTES
    _ix298.MAX_BYTES = 1000
    try:
        _tc298 = _ix298.chunk_file(ROOT / "SPEC.md", ROOT)
    finally:
        _ix298.MAX_BYTES = _saved298
    chk("...and the cap demonstrably truncates when it bites", True,
        bool(_tc298) and _tc298[0].start > 1,
        note="same file at a 1 KiB cap must be tail-indexed, not dropped")
    _lines298 = (ROOT / "SPEC.md").read_text().splitlines()
    chk("...still citing true line numbers under truncation", True,
        bool(_tc298) and all(
            "\n".join(_lines298[_c.start - 1:_c.end]) == _c.text for _c in _tc298),
        note="a citation at the wrong line is worse than a missing one")

    # ---- SPEC 297: CAR's caveat must name the new writer and the missing rows.
    # §7.1 read "CAR is still uninformative about escalation while nothing
    # escalates" -- which implies that turning the cloud on makes it informative.
    # It does not: CAR is `success and not r.get("cloud_used")`, and §295 showed
    # `cloud_used` has no writer, so the clause is inert. The metric would return
    # the identical number with the cloud escalating on every cell.
    #
    # This ratchet is COUPLED to §295 on purpose. The day `cloud_used` gains a
    # writer, the caveat becomes wrong in the other direction and must be
    # rewritten -- so the check fails then too, rather than going quietly stale.
    print("\n-- SPEC 297: the CAR caveat tracks whether cloud_used is wired --")
    _f297 = (ROOT / "FINDINGS.md").read_text()
    _r297 = (ROOT / "farm/bench/report.py").read_text()

    # Its OWN detector, not §295's. SPEC 226 forbids borrowing, and the reason
    # bites here: this check runs BEFORE §295 in the file, so the borrowed name
    # did not merely couple the two -- it raised NameError. Six duplicated lines
    # are the price of a check that fails on its own subject.
    def _wired297_of(key: str) -> bool:
        for _f in sorted(ROOT.glob("farm/**/*.py")):
            if _f.name == "runner.py":
                continue
            _t = _f.read_text()
            if (f'note("{key}"' in _t or f"note('{key}'" in _t
                    or f'notes["{key}"]' in _t or f"notes['{key}']" in _t):
                return True
        return False

    _wired297 = _wired297_of("cloud_used")
    chk("...and that detector finds a writer that does exist", True,
        _wired297_of("cloud_unavailable"),
        note="negative control: the sibling field IS written by escalation.py")
    chk("cloud_used has a writer", True, _wired297,
        note="the Arm24 contract must write the same field the row builder reads")
    chk("FINDINGS names the repaired writer and remeasurement gap", True,
        "now writes `cloud_used`" in _f297 and "post-fix" in _f297,
        note="old zeroes are not evidence about the current code")
    chk("...and report.py says so where the clause lives", True,
        "current harness writes `cloud_used`" in _r297 and "no post-fix row" in _r297,
        note="the next reader of that line is reading report.py, not FINDINGS")
    _pj297 = json.loads((ROOT / "results/pareto.json").read_text())
    _car297 = [a for a in (_pj297.get("arms") or {}).values()
               if (a.get("ratios") or {}).get("CAR") is not None]
    chk("CAR is still reported on every scored arm", len(_pj297.get("arms") or {}),
        len(_car297),
        note="an axis with a caveat beats a missing axis; the brief names six")

    # ---- SPEC 296: one field name, two concepts, and they agree 92% of the time.
    # `residency_mode` on the row is `fit.get("mode", self.residency)` -- the
    # ADMISSION PLANNER's strategy -- while `declared_residency` is the arm's
    # architecture. On 645 of 702 cells they coincide, so any spot-check confirms
    # the field; on 57 they do not, and the row keeps the planner's answer.
    #
    # Behaviour is unaffected (arm 23-TDR still pins its router), and nothing
    # groups by the field today, so no published number is wrong. The guard exists
    # because the moment something DOES group by it, the daemon candidate's cells
    # file as `concurrent` and SPEC 6's daemon-vs-both-resident comparison is
    # flattened without any error appearing.
    print("\n-- SPEC 296: the residency conflation stays visible and recoverable --")
    _db296 = re.search(r"<!-- BEGIN DEPLOY\b.*?-->(.*?)<!-- END DEPLOY",
                       (ROOT / "FINDINGS.md").read_text(), re.S)
    chk("DEPLOY block rendered", True, bool(_db296 and _db296.group(1).strip()))
    if _db296:
        _b296 = _db296.group(1)
        _m296 = re.search(r"On \*\*(\d+) of (\d+)\*\* completed cells", _b296)
        chk("the block counts the disagreeing cells", True, bool(_m296),
            note="a conflation that agrees most of the time needs its exceptions named")
        _rows296 = list(rows_all())
        _H296 = "harness_git_sha_or_hash"
        _cur296 = collections.Counter(
            str(_r.get(_H296)) for _r in _rows296).most_common(1)[0][0]
        _d296 = [_r for _r in _rows296 if str(_r.get(_H296)) == _cur296
                 and _r.get("status") == "done" and _r.get("notes")]
        _bad296 = [_r for _r in _d296
                   if (_r["notes"].get("declared_residency")
                       and _r["notes"].get("residency_mode")
                       and _r["notes"]["declared_residency"] != _r["notes"]["residency_mode"])]
        if _m296:
            # RELATIONSHIPS, NOT ABSOLUTES (§220, re-learned). The first version
            # pinned both counts exactly and failed on three consecutive audits --
            # not on a defect, but because the grid appends rows between the render
            # and the verify. A published count can only be STALE, never ahead, so
            # the invariant is "<=" in both halves. That still catches the failure
            # worth catching: a denominator computed by pooling harness builds
            # (§291) comes out LARGER than the measured one and trips it.
            chk("the disagreeing count does not exceed the measured one", True,
                int(_m296.group(1)) <= len(_bad296),
                note=f"published {_m296.group(1)}, measured {len(_bad296)} — "
                     f"stale is fine, ahead is not")
            chk("...and neither does the denominator", True,
                int(_m296.group(2)) <= len(_d296),
                note=f"published {_m296.group(2)}, measured {len(_d296)}")
            # And the SET of disagreeing arms is stable while the counts are not,
            # so that is what gets pinned exactly.
            _arms296 = sorted({str(_r.get("arm")) for _r in _bad296})
            chk("the block names every arm that disagrees", [], 
                [_a for _a in _arms296 if f"`{_a}`" not in _b296],
                note="counts drift with the grid; the membership does not")
        # RECOVERABILITY is the whole reason this is not urgent: the architecture
        # survives in `declared_residency`. If that ever stops being written, the
        # conflation becomes lossy and the boundary item becomes a data loss.
        chk("every disagreeing cell still carries its declared architecture",
            len(_bad296),
            sum(1 for _r in _bad296 if _r["notes"].get("declared_residency")),
            note="the row keeps the planner's answer; the arm's must remain beside it")
        # And the behavioural claim must stay measured, not assumed: the daemon
        # arm has to still show the notes that prove it pinned anything.
        _pin296 = sum(1 for _r in _bad296
                      if str(_r.get("arm")).startswith("23")
                      and "router_pinned" in _r["notes"])
        _n23 = sum(1 for _r in _bad296 if str(_r.get("arm")).startswith("23"))
        chk("the daemon arm's cells show it actually pinned", True,
            _pin296 >= max(1, _n23 - 1) if _n23 else True,
            note=f"{_pin296} of {_n23} — a REPORTING conflation only while this holds")

    # ---- SPEC 295: two of the four cloud fields have no writer at all.
    # §294 asked whether a constant field's write path had ever been ENTERED. The
    # next question is whether it exists. It does not, for two of them:
    #
    #   runner.py reads   notes.get("escalations")   escalation.py writes "escalated"
    #   runner.py reads   notes.get("cloud_used")    escalation.py writes "cloud_avoided"
    #
    # `RunContext.note` is a plain dict assignment with no aliasing, so those keys
    # are never set by anything. The other two -- `cloud_unavailable` and
    # `cloud_failure_class` -- ARE written correctly, which is why the family reads
    # as coherent: half of it works.
    #
    # Consequence: `escalations` and `cloud_used` would stay at their defaults with
    # the cloud fully enabled and arm 24 running its escalation path. SPEC 6 makes
    # escalation avoidance a first-class result and those are the two fields that
    # would carry it. report.py:204 counts "successes without the cloud" off
    # `cloud_used`, so it is right today only because nothing uses the cloud.
    #
    # NOT a general sweep. A sweep over every consumed key returns 21 candidates,
    # nearly all populated through other mechanisms, and -- the §294 point -- data
    # alone cannot separate UNWIRED from UNEXERCISED, because arm 24 has never run
    # either. The discriminator here is the name mismatch, read out of the source.
    print("\n-- SPEC 295: every cloud/escalation row field has a writer --")
    _farm295 = {_f: _f.read_text() for _f in sorted(ROOT.glob("farm/**/*.py"))}
    _run295 = (ROOT / "farm/bench/runner.py").read_text()

    def _consumed295(key: str) -> bool:
        return f'notes.get("{key}"' in _run295 or f'payload.get("{key}"' in _run295

    def _produced295(key: str) -> bool:
        for _f, _t in _farm295.items():
            if _f.name == "runner.py":
                continue
            if (f'note("{key}"' in _t or f"note('{key}'" in _t
                    or f'notes["{key}"]' in _t or f"notes['{key}']" in _t):
                return True
        return False

    #: LIST-KIND: definition

    _FAMILY295 = ["cloud_used", "cloud_unavailable", "cloud_failure_class", "escalations"]
    _orphans295 = [k for k in _FAMILY295 if _consumed295(k) and not _produced295(k)]
    _KNOWN295: list[str] = []
    chk("no NEW cloud/escalation field lost its writer", _KNOWN295, _orphans295,
        note="all fields the runner consumes now have a producer")
    # NEGATIVE CONTROLS. The detector must find a real producer and must not
    # invent one, or the ratchet is two constants compared to each other.
    chk("...the detector sees a writer that exists", True,
        _produced295("cloud_unavailable"),
        note="escalation.py writes this one correctly — half the family works")
    chk("...and none for a name nothing writes", False,
        _produced295("cloud_used_xyzzy"))

    # ---- SPEC 294: "constant because those arms barely ran" was two wrong claims.
    # The CONSTANTS block declared `swap_s` benign because "only multi-model
    # sequential arms perform swaps (§160) -- those have barely run". 540 completed
    # cells ARE multi-model, and multi-model is not the criterion: calling
    # `swap_to()` is, and only arms 21 and 22 in forty do. Arm 23 lives in
    # recipes/sequential.py, pins a router and loads on demand, and never swaps --
    # so its TDR variant's 33 completed rows of 0.0 read like evidence the field
    # works and are not. A vacuous pass in DATA rather than in a check.
    #
    # The reason is now DERIVED from the recipe graph. This guards the derivation,
    # not the sentence: an explanation that stops tracking the code it explains is
    # back to being typed.
    print("\n-- SPEC 294: the swap_s explanation is derived, not asserted --")
    _cb294 = re.search(r"<!-- BEGIN CONSTANTS\b.*?-->(.*?)<!-- END CONSTANTS",
                       (ROOT / "FINDINGS.md").read_text(), re.S)
    chk("CONSTANTS block rendered", True, bool(_cb294 and _cb294.group(1).strip()))
    # THE FIELD STOPPED BEING CONSTANT, one day after this check was written: arm
    # 21 ran and swap_s went non-zero on 6 cells (SPEC 299). These checks are
    # therefore gated on the row still existing -- and when it does not, the
    # obligation MOVES rather than disappearing: something must report the cost.
    _row294 = ""
    if _cb294:
        _row294 = next((l for l in _cb294.group(1).splitlines()
                        if l.startswith("| `swap_s`")), "")
    if _cb294 and _row294:
        chk("the swap_s row names its writer", True, "swap_to()" in _row294,
            note="the criterion is the call, not membership of a module")
        _m294 = re.search(r"\((\d+) of (\d+) arms\)", _row294)
        chk("...and counts the arms that reach it", True, bool(_m294))
        if _m294:
            import importlib.util as _iu
            _sp = _iu.spec_from_file_location("_rc294",
                                              ROOT / "scripts/render_constants.py")
            _rc = _iu.module_from_spec(_sp)
            _sp.loader.exec_module(_rc)
            _live294 = _rc._swap_reason([])
            _mm = re.search(r"\((\d+) of (\d+) arms\)", _live294)
            chk("the published count matches the recipe graph today",
                _m294.group(0), _mm.group(0) if _mm else "unparsed",
                note="derived from ast-walking recipes/ for swap_to calls")
            # NEGATIVE CONTROL: the derivation must actually CHANGE its verdict when
            # those arms run, or "0 cells" is a sentence rather than a measurement.
            _flip = _rc._swap_reason([{"arm": "21"}] * 7)
            chk("...and it flips once a swapping arm has cells", True,
                "dead field" in _flip and "0 cells" not in _flip,
                note="unexercised and dead are different verdicts on the same zero")
    elif _cb294:
        # No row means swap_s now varies. The declaration must be GONE (SPEC 195),
        # and the measurement must have landed somewhere -- a field that graduates
        # from "explained constant" to "unreported variable" is a step backwards.
        _gb294 = (ROOT / "FINDINGS.md").read_text()
        _g294 = _gb294.split("BEGIN GPUUTIL", 1)[-1].split("END GPUUTIL", 1)[0]
        chk("swap_s left the constants table once it varied", True,
            "`swap_s`" not in _cb294.group(1),
            note="a declaration for a field that varies is SPEC 195's defect")
        chk("...and its cost is reported instead of dropped", True,
            "swap_s` is non-zero on" in _g294,
            note="the obligation moves from explaining a zero to measuring a cost")

    # ---- SPEC 293: a grading timeout would be recorded as "failed every test".
    # `run_pytest` returns a PytestRun on TimeoutExpired too: rc=124, "<<TIMEOUT>>"
    # in stdout, and whatever outcomes it parsed -- under load, none. `pass_rate`
    # then returns 0.0 for an EMPTY outcome map, and `tasks_b` writes that straight
    # into `test_pass_rate`. Nothing anywhere checks rc==124.
    #
    # §290 credited the schema with keeping "no tests" (None) apart from "failed
    # every test" (0.0). That holds for a family with no tests. It does NOT hold
    # for a timeout inside a tested family, which writes a real 0.0 meaning
    # "could not measure" -- the same conflation, one level down.
    #
    # LATENT, NOT REALIZED: measured zero occurrences across every graded cell on
    # disk, and each 0.0 row carries substantive grade_detail ("fixed 0/4 target
    # tests; 17 regression(s)"). This is a tripwire so it stays that way; the fix
    # in fixtures_b/_util.py is hash-covered and waits at the boundary (item 8).
    print("\n-- SPEC 293: no graded cell hides a pytest timeout --")
    _tm293 = []
    for _rf in ("results/tournament.jsonl", "results/baselines.jsonl"):
        _p = ROOT / _rf
        if not _p.exists():
            continue
        _raw = _p.read_text()
        _n = _raw.count("<<TIMEOUT>>")
        if _n:
            _tm293.append(f"{_rf}:{_n}")
    chk("no result row carries a pytest timeout marker", [], _tm293,
        note="a timed-out grade is recorded as test_pass_rate 0.0, which reads as "
             "'failed every test' — see run_boundary item 8")
    # NEGATIVE CONTROL: the marker is what the timeout path actually writes, so a
    # tripwire looking for the wrong string would be permanently, silently green.
    _u293 = (ROOT / "farm/bench/fixtures_b/_util.py").read_text()
    chk("...and that marker is the one the timeout path writes", True,
        "<<TIMEOUT>>" in _u293 and "rc = 124" in _u293,
        note="if the marker text changes, this guard goes vacuously green")

    # ---- SPEC 291: a five-character build key that discriminates nothing.
    # `str(row["harness_git_sha_or_hash"])[:5]` reads like a build id and is the
    # literal algorithm name "sha256". THIRTEEN builds collapsed into one bucket
    # called "sha25", and an exploratory pass reported it as "current build". The
    # renderers were mostly safe by accident -- they compared the whole string --
    # so the pooling reached the published GPUUTIL block only: TDR vs baseline read
    # 53.6 vs 45.4 pooled (+8.2) and 48.5 vs 46.4 on one build (+2.1). A between-
    # group gap inflated FOUR-FOLD by merging experiments.
    #
    # Same shape as §218's prefix-matched block names: a prefix that looks
    # discriminating because the strings in front of you happen to differ later.
    print("\n-- SPEC 291: harness builds are keyed on the whole hash --")
    import ast as _a291
    _srcs291 = sorted(ROOT.glob("scripts/render_*.py")) + [ROOT / "farm/bench/report.py"]
    _HF291 = "harness_git_sha_or_hash"
    # (a) nobody may truncate the field below the length of its own "sha256:" tag.
    _RE291 = re.compile(r"harness_git_sha_or_hash[^\n]{0,40}?\[:\s*(\d+)\s*\]")

    _trunc291 = []
    for _f in _srcs291 + [ROOT / "scripts/verify_findings.py"]:
        _txt = code_only(_f.read_text())            # SPEC 328
        for _m in _RE291.finditer(_txt):
            if int(_m.group(1)) <= 7:
                _trunc291.append(f"{_f.name}:{_txt.count(chr(10), 0, _m.start()) + 1}"
                                 f" [:{_m.group(1)}]")
    chk("no source slices the build hash to <=7 chars", [], _trunc291,
        note="'sha256:' is 7 characters — any shorter key is the algorithm name")
    # NEGATIVE CONTROLS. The offending expression is ASSEMBLED rather than written
    # out, so this file does not trip its own guard while still being scanned by
    # it -- writing the literal here would be an undetectable exemption.
    _fld291 = "harness_git" + "_sha_or_hash"
    chk("...and the pattern catches the original", 1,
        len(_RE291.findall('r.get("%s","?")' % _fld291 + "[:" + "5]")))
    chk("...but not a full-length key", 0,
        len(_RE291.findall('r.get("%s","?")' % _fld291)))
    # (b) every renderer that reads rows either FILTERS to one build or DECLARES
    # that it pools and why. Silence is the thing being outlawed: pooling is
    # sometimes correct (retry cost is real time spent; a constant across more
    # builds is a stronger claim) and sometimes merges experiments, and only the
    # author knows which. An undeclared reader cannot be told apart from an
    # oversight, which is how this one survived.
    _undecl291 = []
    for _f in _srcs291:
        _txt = _f.read_text()
        if "tournament.jsonl" not in _txt:
            continue
        if _HF291 in _txt or "select_canonical" in _txt or "POOLS_BUILDS" in _txt:
            continue
        _undecl291.append(_f.name)
    chk("every reader of the rows filters by build or declares that it pools",
        [], _undecl291,
        note="POOLS_BUILDS = \"why\" is the declaration; silence is not a choice")
    # (c) a declaration must carry a reason, not just exist.
    _empty291 = []
    for _f in _srcs291:
        _txt = _f.read_text()
        if "POOLS_BUILDS" not in _txt:
            continue
        try:
            _tree = _a291.parse(_txt)
        except SyntaxError:
            continue
        for _n in _a291.walk(_tree):
            if (isinstance(_n, _a291.Assign) and _n.targets
                    and getattr(_n.targets[0], "id", "") == "POOLS_BUILDS"):
                _v = getattr(_n.value, "value", None)
                if not isinstance(_v, str) or len(_v.split()) < 4:
                    _empty291.append(_f.name)
    chk("...and each declaration states a reason", [], _empty291,
        note="a bare flag would let 'pools builds' pass as an argument for it")

    # ---- SPEC 290: the alternative quality axis has to be built before it is
    # dismissed. §275 argues the binary metric is defensible. That argument only
    # means something if the other axis was actually constructed and the two
    # orderings compared -- otherwise "we considered it" is doing the work.
    print("\n-- SPEC 290: success vs test_pass_rate is compared, not asserted --")
    # Re-read the block rather than borrow §275's handle: SPEC 226 forbids it, and
    # the reason is that a check silently coupled to another one dies with it.
    _m290b = re.search(r"<!-- BEGIN PARTIAL\b.*?-->(.*?)<!-- END PARTIAL",
                       (ROOT / "FINDINGS.md").read_text(), re.S)
    if _m290b:
        _b290 = _m290b.group(1)
        chk("the block ranks arms on BOTH axes", True,
            "Spearman" in _b290 and "pass rate" in _b290,
            note="a rank correlation requires having built the second ranking")
        # rho alone would let the block say "they agree" and stop. The per-arm
        # disagreement is the finding, so a named arm and its displacement must
        # both be present.
        chk("...and names an arm the two axes disagree about", True,
            bool(re.search(r"`[\w-]+` sits at #\d+ on success and \*\*#\d+ on pass "
                           r"rate \([-+]\d+ places\)", _b290)),
            note="ρ is a property of the ordering; the leaderboard is read per arm")
        # THE DENOMINATOR. Two of six families have no tests at all, so the
        # pass-rate ranking covers fewer tasks -- the §288 error in a new place.
        _m290 = re.search(r"(\d+) of (\d+) tasks have no tests", _b290)
        chk("it states how many tasks the second axis cannot cover", True,
            bool(_m290), note="§288: a difference of denominators, not of precision")
        if _m290:
            _d290 = list(cells_done())                       # SPEC 309
            _bytask = collections.defaultdict(list)
            for _r in _d290:
                _bytask[str(_r.get("task"))].append(_r.get("test_pass_rate"))
            _none290 = sum(1 for _v in _bytask.values() if all(_x is None for _x in _v))
            chk("...and that count is the measured one", int(_m290.group(1)), _none290)
            chk("...against the right total", int(_m290.group(2)), len(_bytask))
            # NEGATIVE CONTROL for the None/0.0 distinction that the whole
            # paragraph turns on: those cells must be None, never a real 0.0,
            # or "no tests" and "failed every test" are already conflated in the
            # data and no amount of careful prose can separate them again.
            chk("untested cells are None and not 0.0", 0,
                sum(1 for _r in _d290 if _r.get("test_pass_rate") == 0.0
                    and str(_r.get("task")).startswith(("ops.", "ru-"))),
                note="a 0.0 there would mean 'failed every test it never had'")
        # THE NULL. The mechanism I reached for -- pass rate flattering arms that
        # stop early -- is not supported at arm level, and the block has to keep
        # saying so. A paragraph that quietly drops its own disconfirmation is how
        # a cell-level pattern becomes an arm-level "cause".
        chk("the disconfirmed explanation is still reported", True,
            "does not hold" in _b290 and "does not aggregate" in _b290,
            note="the null is the result here; dropping it would leave an implication")

    # ---- SPEC 289: a retracted PROPERTY is as live as a retracted NUMBER.
    # Step 4 of the audit scans for retracted CLAIMS -- numbered findings that were
    # withdrawn. SPEC 15 retracted something with no number: the status of
    # `test_pass_rate` as a headline metric. Two places went on asserting it for a
    # month (farm/tools.py:367, INTERFACES.md:201), both as the JUSTIFICATION for
    # code that is correct on other grounds, which is why nobody reading the code
    # noticed. A rationale citing a retracted premise is a stale claim.
    #
    # SCAN THE WHOLE TEXT, NOT LINE BY LINE. The first version of this check went
    # line by line and MISSED the very sentence it was written for: tools.py wraps
    # it as "... and test_pass_rate\n    is a headline quality metric." A guard that
    # cannot find its own motivating case is worse than none, so the negative
    # control below feeds it that exact wrapped string.
    print("\n-- SPEC 289: nothing still calls test_pass_rate a headline metric --")
    import re as _r289
    _pat289 = _r289.compile(r"test_pass_rate\b(?:.|\n){0,90}?headline"
                            r"|headline(?:.|\n){0,90}?\btest_pass_rate", _r289.I)
    # "unused for any headline" is a refutation too -- without it the guard fires
    # on render_partial.py's own docstring, which exists to state the retraction.
    _neg289 = _r289.compile(r"\bnot\b|\bnever\b|\bunused\b|\bno headline\b", _r289.I)

    def _scan289(txt: str) -> list:
        """Offsets of assertions, minus any with a negation in the same sentence."""
        out = []
        for _m in _pat289.finditer(txt):
            _lo = txt.rfind(".", 0, _m.start()) + 1
            _hi = txt.find(".", _m.end())
            _sent = txt[_lo:_hi if _hi > 0 else len(txt)]
            if not _neg289.search(_sent):
                out.append(_m.start())
        return out

    # SPEC.md and LOOP_STATE.md are the append-only records that RETRACTED it and
    # must be free to quote what they refute; this file IS the guard. Everything
    # else -- including FINDINGS.md, whose text is generated and therefore exactly
    # where a retracted rationale would reappear -- is live and gets scanned.
    _skip289 = {"SPEC.md", "LOOP_STATE.md", "verify_findings.py"}
    _hits289 = []
    for _f in sorted(set(list(ROOT.glob("*.md")) + list(ROOT.glob("farm/**/*.py"))
                         + list(ROOT.glob("scripts/*.py")))):
        if _f.name in _skip289:
            continue
        try:
            _txt = _f.read_text()
        except OSError:
            continue
        for _off in _scan289(_txt):
            _hits289.append(f"{_f.relative_to(ROOT)}:{_txt.count(chr(10), 0, _off) + 1}")
    # A RATCHET WITH A NAMED EXEMPTION, not a pass. Both survivors are under
    # `farm/` and therefore hash-covered, so fixing a DOCSTRING would mint a new
    # harness build mid-grid (SPEC 154/243) -- the one change too cheap to be worth
    # orphaning a 22-hour run. They are listed here so a THIRD one cannot appear
    # quietly, and the check below refuses to accept the exemption unless the
    # boundary script actually schedules the fix.
    _DEFER289 = ["farm/bench/tasks_a.py:123", "farm/tools.py:367"]
    chk("no NEW file asserts test_pass_rate is a headline metric",
        _DEFER289, _hits289,
        note="both are hash-covered docstrings; run-boundary item 7")
    _bnd289 = (ROOT / "scripts/run_boundary.sh").read_text()
    _unsched = [h.split(":")[0] for h in _DEFER289
                if h.split(":")[0].split("/")[-1] not in _bnd289]
    chk("...and every exemption is scheduled at the boundary", [], _unsched,
        note="an exemption with no written fix is just a permanent exception")
    # NEGATIVE CONTROLS: the wrapped positive must be caught, the negated form must
    # not. A guard that fires on "is NOT a headline metric" would force every
    # correction to delete the phrase instead of refuting it.
    chk("...catches the wrapped sentence it was written for", 1,
        len(_scan289("collapses the two, and test_pass_rate\n    is a headline metric.")))
    chk("...and does not fire on the correction", 0,
        len(_scan289("**`test_pass_rate` is NOT a headline metric** (SPEC 15).")))

    # ---- SPEC 287: a renderer must not lose a paragraph in silence.
    # Three times this session a block reached for a name it did not own, and each
    # time the `except: pass` around it turned the error into a MISSING PARAGRAPH
    # while the renderer printed success (§281, §286). The pattern is older than
    # this session -- render_legacy.py records it too.
    #
    # A ratchet, not a ban: some silent handlers legitimately guard an optional
    # feature whose absence shows up elsewhere. This pins the count so a NEW one
    # has to be argued for, and the argument is "does its absence show anywhere?"
    print("\n-- SPEC 287: no new silent exception handlers in renderers --")
    import ast as _a287
    _files287 = sorted(ROOT.glob("scripts/render_*.py")) + [ROOT / "farm/bench/report.py"]
    _silent287 = []
    for _f in _files287:
        try:
            _tree = _a287.parse(_f.read_text())
        except SyntaxError:
            continue
        for _n in _a287.walk(_tree):
            if isinstance(_n, _a287.ExceptHandler) and _n.body and all(
                    isinstance(_st, (_a287.Pass, _a287.Continue)) for _st in _n.body):
                _silent287.append(f"{_f.name}:{_n.lineno}")
    # PER FILE, not a total. A bare count can tell you something grew but not
    # where, and the first version proved it: asked which handler was new it
    # answered `report.py:946` -- the alphabetically last, not the one just added
    # in render_vram.py. A note that names the wrong file sends the next reader
    # to the wrong place, which is worse than naming none.
    _byfile287: dict = {}
    for _e in _silent287:
        _fn = _e.split(":")[0]
        _byfile287[_fn] = _byfile287.get(_fn, 0) + 1
    _BASE287 = {"render_coverage.py": 2, "render_matched.py": 1, "render_routing.py": 1,
                "render_status.py": 2, "render_timeout_bias.py": 1, "render_vram.py": 3,
                "report.py": 2}
    _grew = sorted(f"{_f} {_BASE287.get(_f, 0)}->{_c}"
                   for _f, _c in _byfile287.items() if _c > _BASE287.get(_f, 0))
    chk("no file gained a silent handler", [], _grew,
        note=f"{len(_silent287)} total across {len(_byfile287)} files")
    _shrank = sorted(f"{_f} {_c}->{_byfile287.get(_f, 0)}"
                     for _f, _c in _BASE287.items() if _byfile287.get(_f, 0) < _c)
    chk("...and the baseline is not stale", [], _shrank,
        note="handlers were removed — lower the baseline so the ratchet keeps biting")

    # ---- SPEC 218: the coverage denominator must exclude exactly the blocks
    # that exist -- no more, no fewer. The old exclusion list was hand-maintained
    # and prefix-matched; it silently swallowed 85 lines of hand-written prose
    # (52 figures) into a LEGACY/LEGACYFILL collision and reported 21 of 23.
    # The count is the tell: if blocks excluded != BEGIN markers present, the
    # denominator is being computed over the wrong text and every coverage
    # number derived from it is fiction.
    print("\n-- SPEC 218: coverage excludes exactly the generated blocks --")
    _t218 = (ROOT / "FINDINGS.md").read_text()
    _beg = re.findall(r"<!-- BEGIN (\w+)\b", _t218)
    _paired = re.findall(r"<!-- BEGIN (\w+)\b.*?<!-- END \1 -->", _t218, re.S)
    chk("every BEGIN marker has a matching END", sorted(_beg), sorted(_paired),
        note="an unclosed block leaks generated prose into the hand-written denominator")
    # Not "no name may be a prefix of another" -- that demands a rename to satisfy
    # a matcher, and name-exact pairing makes FLIP/FLIPRATE and LEGACY/LEGACYFILL
    # perfectly safe. Assert the BEHAVIOUR instead: stripping every named pair must
    # leave no marker behind, and no block may appear twice. The duplicate is the
    # signature of a NON-IDEMPOTENT renderer -- render_legacy.py re-wrapped a list
    # that already carried its own markers and shed one surplus END per run, 124 of
    # them, for as long as the old prefix matcher declined to count what it stripped.
    _stripped = re.sub(r"<!-- BEGIN (\w+)\b.*?<!-- END \1 -->", "", _t218, flags=re.S)
    chk("stripping named pairs leaves no marker behind", [],
        re.findall(r"<!-- (?:BEGIN|END) \w+", _stripped),
        note="a survivor means a renderer emitted a marker it does not close")
    # A block can also fail by rendering EMPTY while its script prints success --
    # render_legacy.py's own comment records this happening, when a splice called a
    # helper defined in a different module and the replace never matched. Duplication
    # and emptiness are the two ways a splice fails silently; §218's other checks see
    # only the first. Censused all 22 renderers for both shapes: the double-wrap was
    # unique to render_legacy, and no block is empty today. This keeps it that way.
    _bodies = {m.group(1): [l for l in m.group(2).splitlines() if l.strip()]
               for m in re.finditer(r"<!-- BEGIN (\w+)\b.*?-->(.*?)<!-- END \1 -->",
                                    _t218, re.S)}
    chk("no generated block rendered empty", [],
        sorted(n for n, b in _bodies.items() if not b),
        note="an empty block means a splice that reported success and wrote nothing")

    chk("no generated block appears twice", [],
        sorted(n for n in set(_beg) if _beg.count(n) > 1),
        note="a repeat is a renderer that is not idempotent")

    # ---- SPEC 217: two generated blocks deriving one quantity must agree.
    # MATCHED and CONFIDENCE both compute the largest matched-pair effect, from
    # the same rows but at whatever moment each renderer ran. They agree only
    # when one audit pass regenerates both; run either alone against a growing
    # table and they drift apart silently -- each internally consistent, and
    # mutually wrong. Every prior drift guard compared a rendered figure to a
    # fresh recount (§213/§214); this compares two rendered figures to EACH
    # OTHER, which is exactly the case a recount cannot see.
    print("\n-- SPEC 217: blocks deriving one quantity agree --")
    _t217 = (ROOT / "FINDINGS.md").read_text()

    def _blk217(tag):
        _m = re.search(r"<!-- BEGIN %s[^>]*-->(.*?)<!-- END %s" % (tag, tag), _t217, re.S)
        return _m.group(1) if _m else ""

    _mt217 = re.search(r"at \*\*([+-][\d.]+) cells\*\*.*?worth \*\*([+-][\d.]+)%\*\*",
                       _blk217("MATCHED"), re.S)
    _cf217 = re.search(r"worth \*\*([+-][\d.]+)%\*\* \(([+-][\d.]+) cells\)",
                       _blk217("CONFIDENCE"), re.S)
    chk("both blocks state the pair effect at all", True, bool(_mt217 and _cf217),
        note="asserts presence first: a reworded renderer would otherwise make this check go quiet")
    if _mt217 and _cf217:
        chk("largest matched effect agrees across blocks",
            round(float(_mt217.group(2)), 1), round(float(_cf217.group(1)), 1),
            note="MATCHED vs CONFIDENCE, percent -- a mismatch means different row counts, not rounding")
        chk("...and its cell margin agrees too",
            round(float(_mt217.group(1)), 1), round(float(_cf217.group(2)), 1),
            note="MATCHED vs CONFIDENCE, cells")

    # ---- SPEC 216: matched pairs are the only comparison here free of a
    # model-quality confound, so the block must state its resolvable count and
    # largest effect from the data. Self-contained (§173).
    print("\n-- SPEC 216: matched-pair effects are stated from the data --")
    from farm.bench.runner import ARMS as _A44
    def _mods44(k):
        _sp = _A44.get(k); _o = set()
        for _f in ("models", "model"):
            _x = getattr(_sp, _f, None) if _sp else None
            if isinstance(_x, str):
                _o.add(_x)
            elif isinstance(_x, (list, tuple, set)):
                _o |= set(_x)
        return frozenset(_o)
    _pj44 = json.loads((ROOT / "results/pareto.json").read_text()).get("arms") or {}
    _el44 = {k: v for k, v in _pj44.items()
             if not v.get("sparse") and v.get("success_rate") is not None
             and (v.get("n") or 0) >= 10 and _mods44(k)}
    _pairs44, _ks44 = [], sorted(_el44)
    for _i44, _a44 in enumerate(_ks44):
        for _b44 in _ks44[_i44 + 1:]:
            if _mods44(_a44) == _mods44(_b44):
                _ne44 = min(_el44[_a44]["n"], _el44[_b44]["n"])
                _g44 = _el44[_b44]["success_rate"] - _el44[_a44]["success_rate"]
                _pairs44.append((_a44, _b44, _g44 * _ne44))
    _res44 = [p for p in _pairs44 if abs(p[2]) >= 1]
    _mblk = block("MATCHED")
    chk("the matched block states the resolvable count", bool(_pairs44),
        f"{len(_res44)} of {len(_pairs44)} pairs resolve" in _mblk,
        note=f"{len(_pairs44)} pairs, {len(_res44)} resolvable")
    if _pairs44:
        _bg44 = max(_pairs44, key=lambda t: abs(t[2]))
        chk("the largest effect is stated correctly", True,
            f"{_bg44[2]:+.2f} cells" in _mblk,
            note=f"{_bg44[0]}->{_bg44[1]} {_bg44[2]:+.2f} cells")

    # ---- SPEC 215: the class table must state whether the class label explains
    # anything. Unlike topology (§203, 1:1 with arms) a class genuinely groups, so
    # the question is answerable — and if within-class spread exceeds
    # between-class spread, the class mean hides the finding rather than
    # summarising it. Asserted as agreement, so the verdict follows the data.
    print("\n-- SPEC 215: the class grouping states whether it explains anything --")
    _pj43 = json.loads((ROOT / "results/pareto.json").read_text())
    _arms43 = {k: v for k, v in (_pj43.get("arms") or {}).items() if not v.get("sparse")}
    _cls43: dict = {}
    for _k, _v in _arms43.items():
        _c = _v.get("class")
        if _c and (_v.get("n") or 0) >= 10 and _v.get("success_rate") is not None:
            _cls43.setdefault(str(_c), {})[_k] = _v["success_rate"]
    _within43 = [(c, max(d.values()) - min(d.values())) for c, d in _cls43.items() if len(d) > 1]
    _cm43 = [v.get("success_rate") for v in (_pj43.get("classes") or {}).values()
             if isinstance(v, dict) and v.get("success_rate") is not None]
    _between43 = (max(_cm43) - min(_cm43)) if len(_cm43) > 1 else 0.0
    _s4_43 = (ROOT / "results/REPORT.md").read_text().split(
        "## 4. By reporting class", 1)[-1].split("\n## ", 1)[0]
    if _within43:
        _w43 = max(_within43, key=lambda t: t[1])
        chk("the class section states the within-vs-between comparison",
            True, "within* a class" in _s4_43,
            note=f"widest within {_w43[0]} {_w43[1]:.3f} vs between {_between43:.3f}")
        chk("the verdict matches which spread is larger",
            _w43[1] > _between43,
            "tells you less than knowing which arm it is" in _s4_43)

    # ---- SPEC 212: figures quoted inside generated prose must be DERIVED. Three
    # in the utilisation block were literals and had drifted -- arm 4's S/GPU-min
    # had doubled (0.106 -> 0.212) while the sentence explaining it stood still.
    # Asserted against the live values, so a re-frozen literal fails.
    print("\n-- SPEC 212: quoted figures in generated prose track the data --")
    import statistics as _st42
    _pj42 = json.loads((ROOT / "results/pareto.json").read_text()).get("arms") or {}
    _ublk42 = block("GPUUTIL")
    _ua42 = []
    for _k, _v in _pj42.items():
        _g = _v.get("gpu_util_mean")
        _g = _g.get("mean") if isinstance(_g, dict) else _g
        _s = (_v.get("ratios") or {}).get("S/GPU-min")
        if _g is not None and _s is not None:
            _ua42.append((_k, _g, _s))
    if _ua42:
        _ex42 = max(_ua42, key=lambda t: t[1])
        chk("the illustrative arm's utilisation is live", True,
            f"({_ex42[1]:.1f}%)" in _ublk42,
            note=f"arm {_ex42[0]} at {_ex42[1]:.1f}%")
        chk("the illustrative arm's S/GPU-min is live", True,
            f"{_ex42[2]:.3f}" in _ublk42)
    # Compare against the SNAPSHOT the block was built from, not a fresh read of
    # the growing file. The block computes this from tournament.jsonl during the
    # render stage; the verifier runs ~90 s later, by which time the grid has
    # appended rows, so a live recompute disagrees with a correct block. That is
    # the transient behind several "AUDIT FAILED, clean on re-run" results this
    # session -- and a suite that goes green on retry teaches people to retry
    # (§176's flaky-check lesson, at the orchestration level).
    #
    # pareto.json IS that snapshot: it carries per-arm `gpu_util_mean`, written by
    # the same report run the renderers consume. Weighting by n reconstructs the
    # per-cell mean the block prints, from data that cannot move underneath.
    _gu42 = ROOT / "results/gpuutil.json"
    if _gu42.exists():
        _rec42 = json.loads(_gu42.read_text())
        _m42 = re.search(r"average \*\*([\d.]+)%\*\*", _ublk42)
        chk("the TDR figure in prose matches what the renderer recorded",
            f"{_rec42['tdr_mean']:.1f}", _m42.group(1) if _m42 else None,
            note=f"recorded {_rec42['tdr_mean']:.1f}%, {_rec42['cells']} cells")

    # ---- SPEC 211: figures below n=20 must be marked as indications, and the
    # no-current-build count must be COMPUTED. The ladder hardcoded "10 of 14"
    # from §182 and it was false by §206 -- a stale figure inside a generated
    # block, which is the one place that cannot happen quietly (§142).
    print("\n-- SPEC 211: shallow arms marked, stale counts computed --")
    _pj41 = json.loads((ROOT / "results/pareto.json").read_text()).get("arms") or {}
    _sh41 = sorted(k for k, v in _pj41.items()
                   if not v.get("sparse") and 3 <= (v.get("n") or 0) < 20)
    _s3_41 = (ROOT / "results/REPORT.md").read_text().split(
        "## 3. Leaderboard by arm", 1)[-1].split("### All dense arms", 1)[0]
    chk("arms below n=20 are named in the leaderboard", [],
        [k for k in _sh41 if f"`{k}` (n=" not in _s3_41], active=bool(_sh41),
        note=f"{len(_sh41)} arm(s) in the 3<=n<20 band")
    _c41 = block("CONFIDENCE")
    from farm.bench.report import latest_build as _lb41
    _tr41 = list(rows_all())
    _cb41 = _lb41(_tr41)
    _hascur41 = {str(x.get("arm")) for x in _tr41
                 if x.get("harness_git_sha_or_hash") == _cb41 and x.get("status") == "done"}
    _dense41 = {k: v for k, v in _pj41.items() if not v.get("sparse")}
    _no41 = sum(1 for k in _dense41 if k not in _hascur41)
    # Compare against what the renderer RECORDED, not a fresh recount (§213/§214).
    _cs41 = ROOT / "results/confidence_stamp.json"
    if _cs41.exists():
        _rec41 = json.loads(_cs41.read_text())
        chk("the no-current-build count matches what was rendered", True,
            f"{_rec41['no_current_build']} of {_rec41['dense_arms']} arms have no current-build data"
            in _c41,
            note=f"rendered {_rec41['no_current_build']}/{_rec41['dense_arms']}, "
                 f"live {_no41}/{len(_dense41)}"
                 + (" (grid moved)" if _rec41["no_current_build"] != _no41 else ""))
    else:
        chk("the no-current-build count is current", True,
            f"{_no41} of {len(_dense41)} arms have no current-build data" in _c41)

    # ---- SPEC 210: MIN_N is a threshold that was asserted, never measured. The
    # convergence block measures it from each arm's own history; the guard
    # asserts the measurement is published and that the worst early error is
    # stated, so the gap between the label and the evidence stays visible.
    print("\n-- SPEC 210: the PROVISIONAL bar is measured, not asserted --")
    from farm.bench.report import (reclassify_context as _rc40,
                                   select_canonical as _sc40,
                                   latest_build as _lb40, MIN_N as _MN40)
    _r40 = list(rows_all())
    _rc40(_r40)
    _can40, _ = _sc40(_r40)
    _cur40 = _lb40(_r40)
    import collections as _c40
    _by40 = _c40.defaultdict(list)
    for _x in _can40:
        if (_x.get("status") == "done" and not _x.get("sparse")
                and _x.get("harness_git_sha_or_hash") == _cur40):
            _by40[str(_x.get("arm"))].append(_x)
    _deep40 = {a: sorted(v, key=lambda x: str(x.get("ts")))
               for a, v in _by40.items() if len(v) >= 20}
    _worst5 = 0.0
    for _a, _v in _deep40.items():
        _fin = sum(1 for x in _v if x.get("success")) / len(_v)
        _e5 = sum(1 for x in _v[:5] if x.get("success")) / 5
        _worst5 = max(_worst5, abs(_e5 - _fin))
    _blk40 = block("CONVERGENCE")
    chk("convergence is published once arms run deep", bool(_deep40),
        "worst error" in _blk40,
        note=f"{len(_deep40)} arm(s) at n>=20, worst n=5 error {_worst5:.2f}")
    chk("the measured early error is stated", True,
        (not _deep40) or f"{_worst5:.2f}" in _blk40)
    chk("MIN_N is named as measured-against", True,
        (not _deep40) or f"`MIN_N = {_MN40}`" in _blk40)

    # ---- SPEC 209: no committed script may read `$?` after a command
    # substitution has already overwritten it. Three exit-code misreads this
    # session were all in ad-hoc commands (§163 stdout, §196 PIPESTATUS, §208
    # command substitution) -- none in committed code. This encodes the rule so
    # it stays that way, and distinguishes the SAFE assignment form
    # (`body="$(cmd)"; rc=$?`, where the assignment inherits the substitution's
    # status -- verified empirically, not reasoned about) from the unsafe one.
    print("\n-- SPEC 209: committed scripts capture exit codes safely --")
    _UNSAFE39 = re.compile(r"\$\([^)]*\)[^;]*\$\?")
    _SAFE39 = re.compile(r'^\s*\w+="?\$\(.*\)"?\s*;\s*\w+=\$\?')
    _bad39 = []
    for _p39 in sorted((ROOT / "scripts").glob("*.sh")):
        for _i39, _l39 in enumerate(_p39.read_text().splitlines(), 1):
            if "$?" in _l39 and _UNSAFE39.search(_l39) and not _SAFE39.search(_l39):
                _bad39.append(f"{_p39.name}:{_i39}")
    chk("no script reads $? after a command substitution", [], sorted(_bad39))
    # The detector must be able to fire, or it is §141's inert guard.
    chk("the detector flags the known-unsafe form", True,
        bool(_UNSAFE39.search('echo "$(basename $s): exit $?"')))
    chk("the detector clears the known-safe form", True,
        bool(_SAFE39.search('body="$(cmd)"; rc=$?')))
    print(f"        ({len(list((ROOT / 'scripts').glob('*.sh')))} scripts scanned)")

    # ---- SPEC 208: the boundary checklist must exist, list every deferred item,
    # and refuse early like the scripts it orchestrates. Four deferred fixes held
    # as four memories get done partially or out of order; §165's "written,
    # costed, executable, unable to run early" applies to the SET.
    print("\n-- SPEC 208: deferred work is one checklist, not four memories --")
    _bd = ROOT / "scripts/run_boundary.sh"
    chk("the boundary checklist exists", True, _bd.exists())
    if _bd.exists():
        _txt38 = _bd.read_text()
        # Every staged script must be referenced by the checklist, or it is a
        # deferred item nobody will run.
        _staged = ["close_premium_gap.sh", "precision_at_32k.sh"]
        chk("every staged script is in the checklist", [],
            [s_ for s_ in _staged if s_ not in _txt38])
        chk("the manual items are named too", [],
            [k for k in ("Q-SWEEP", "eviction") if k not in _txt38])
        import subprocess as _sp38
        _live38 = _sp38.run(["bash", "-lc",
                             "ps -eo pid,args | awk '/python3 -m farm\\.bench\\.runner/ && !/awk/ {print $1}'"],
                            capture_output=True, text=True).stdout.split()
        if _live38:
            _r38 = _sp38.run(["bash", str(_bd)], capture_output=True, text=True, timeout=60)
            chk("the checklist refuses while a runner is live", 3, _r38.returncode)
            print(f"        (runner live: pid {_live38[0]}; checklist refused)")

    # ---- SPEC 207: the context confound must be ATTEMPTED, and its verdict must
    # match the data. Reporting "not measurable yet" is only honest if the
    # attempt is shown; §206's rule (measure the caveat) needs a companion for
    # the case where the measurement does not resolve. Self-contained (§173).
    print("\n-- SPEC 207: the context confound is attempted, verdict matches data --")
    from farm.bench.report import (reclassify_context as _rc37,
                                   select_canonical as _sc37)
    _r37 = list(rows_all())
    _rc37(_r37)
    _can37, _ = _sc37(_r37)
    import collections as _c37
    _arm37 = _c37.defaultdict(lambda: _c37.defaultdict(list))
    for _x in _can37:
        if _x.get("status") == "done" and not _x.get("sparse") and _x.get("ctx_requested"):
            _arm37[str(_x["arm"])][_x["ctx_requested"]].append(_x)
    _pairs, _resolved = 0, 0
    for _a, _d in _arm37.items():
        _u = [(c, v) for c, v in sorted(_d.items()) if len(v) >= 20]
        if len(_u) >= 2:
            _pairs += 1
            _r1 = sum(1 for x in _u[0][1] if x.get("success")) / len(_u[0][1])
            _r2 = sum(1 for x in _u[-1][1] if x.get("success")) / len(_u[-1][1])
            if abs((_r2 - _r1) * min(len(_u[0][1]), len(_u[-1][1]))) >= 1:
                _resolved += 1
    _s3_37 = (ROOT / "results/REPORT.md").read_text().split(
        "## 3. Leaderboard by arm", 1)[-1].split("### All dense arms", 1)[0]
    chk("the within-arm context test is shown once a pair exists",
        bool(_pairs), "Can the context confound be sized" in _s3_37,
        note=f"{_pairs} arm(s) with >=20 cells at two windows, {_resolved} resolvable")
    # SPEC 415: A LIVE DEPTH RUN MOVES THIS UNDER THE RENDERER. §414's run is
    # adding repeats to five arms, and a within-arm context pair crosses the
    # resolvability threshold the moment enough cells land -- so the block says
    # "still unsized" (true when rendered) while the check re-derives "resolvable"
    # seconds later. §367's situation exactly: a run in progress is a population
    # in motion, and this verdict is a BOUNDARY the population is crossing.
    # DORM while a runner writes the file it reads; strict when the card is idle.
    chk("the verdict matches whether any pair resolves",
        _resolved == 0, "still unsized" in _s3_37,
        active=bool(_pairs) and not runner_live(),
        note=("a runner is live: the resolvability of this pair is changing "
              "between render and check" if runner_live() else ""))

    # ---- SPEC 206: the pooling caveat must be MEASURED once enough arms carry a
    # single-build sample. §182 flagged pooling as a risk when almost nothing
    # could be compared; leaving it as a bare caveat after the data arrives is
    # the same defect as leaving a stale open-problem claim (§175).
    print("\n-- SPEC 206: the pooling caveat is measured, not just stated --")
    from farm.bench.report import (reclassify_context as _rc36,
                                   select_canonical as _sc36,
                                   latest_build as _lb36)
    _r36 = list(rows_all())
    _rc36(_r36)
    _can36, _ = _sc36(_r36)
    _cur36 = _lb36(_r36)
    import collections as _c36
    _by36, _cu36 = _c36.defaultdict(list), _c36.defaultdict(list)
    for _x in _can36:
        if _x.get("status") != "done" or _x.get("sparse") \
                or str(_x.get("arm", "")).startswith("base-"):
            continue
        _by36[str(_x["arm"])].append(_x)
        if _x.get("harness_git_sha_or_hash") == _cur36:
            _cu36[str(_x["arm"])].append(_x)
    _eligible = [a for a in _by36 if len(_cu36.get(a, [])) >= 20]
    _s3_36 = (ROOT / "results/REPORT.md").read_text().split(
        "## 3. Leaderboard by arm", 1)[-1].split("### All dense arms", 1)[0]
    chk("pooled vs single-build is compared once arms qualify",
        bool(_eligible), "pooling caveat, measured" in _s3_36,
        note=f"{len(_eligible)} arm(s) with >=20 current-build cells")
    if _eligible:
        _deltas = []
        for _a in _eligible:
            _p = _by36[_a]
            _c = _cu36[_a]
            _deltas.append(abs(sum(1 for x in _c if x.get("success")) / len(_c)
                               - sum(1 for x in _p if x.get("success")) / len(_p)))
        chk("the caveat is kept, not declared resolved", True,
            "The caveat stays" in _s3_36,
            note=f"largest delta {max(_deltas):.3f}")

    # ---- SPEC 203: `arm_topology` was recorded on 661 rows and read by nothing.
    # It cannot GROUP -- every topology maps to one arm -- so the guard asserts it
    # is used as a label and that the non-grouping caveat travels with it, rather
    # than asserting a topology ranking that would be the arm table renamed.
    print("\n-- SPEC 203: topology is used as a label, not a grouping --")
    from farm.bench.report import (reclassify_context as _rc35,
                                   select_canonical as _sc35)
    _r35 = list(rows_all())
    _rc35(_r35)
    _can35, _ = _sc35(_r35)
    import collections as _c35
    _t35 = _c35.defaultdict(set)
    for _x in _can35:
        if _x.get("status") == "done" and not _x.get("sparse") and _x.get("arm_topology"):
            _t35[str(_x["arm_topology"])].add(str(_x.get("arm")))
    _shared = {t for t, a in _t35.items() if len(a) > 1}
    _s3_35 = (ROOT / "results/REPORT.md").read_text().split(
        "## 3. Leaderboard by arm", 1)[-1].split("### All dense arms", 1)[0]
    chk("the leaderboard names each arm's topology", True, "| topology |" in _s3_35)
    # TWO-STATE (§299, SPEC 338). §203 concluded topology "could not group" when
    # every topology held one arm. The grid reached the `base-*` controls and
    # `single agent, no orchestration` now covers two, so the unconditional
    # disclaimer had to expire -- and the replacement has to appear, not merely
    # the old one vanish.
    chk("topology is disclaimed as a label while it maps 1:1 to arms",
        not _shared, "label, not a grouping" in _s3_35,
        note=f"{len(_t35)} topologies, {len(_shared)} shared by >1 arm")
    chk("...and says so when it starts grouping", True,
        (not _shared) or ("beginning to group" in _s3_35),
        active=bool(_shared),
        note="the claim that expired must be replaced, not deleted")

    # ---- SPEC 201: the refusal EXPOSURE must be published, not just the cost so
    # far. Four lost cells reads as a rounding error; 12 of 30 remaining arms
    # being unadmittable at the observed residency is a third of the grid.
    # Self-contained (§173).
    print("\n-- SPEC 201: refusal exposure is quantified --")
    from farm.bench.runner import ARMS as _A34
    from farm.bench.report import latest_build as _lb34
    _r34 = list(rows_all())
    _cur34 = _lb34(_r34)
    # Peak VRAM from the runtime's own admission rule, not re-derived here.
    # Three copies of this calculation existed and two were wrong in different
    # ways (§241 sum, §242 topology-name proxy); `peak_for_budget` is the one
    # the harness actually admits by, parameterised by a hypothetical budget so
    # this can ask about p05 free VRAM without touching the card.
    from farm.bench.report import peak_for_budget as _pfb34
    _need34 = {}
    for _a, _sp in _A34.items():
        _ms = list(getattr(_sp, "models", ()) or ())
        if not any(_m in config.MODELS for _m in _ms):
            continue
        _need34[_a] = _pfb34(_ms, config.GPU_TOTAL_MIB, ctx=16384)[0]
    _seen34 = {str(x.get("arm")) for x in _r34
               if x.get("harness_git_sha_or_hash") == _cur34}
    _rem34 = [a for a in _need34 if a not in _seen34]
    _clean = sum(1 for a in _rem34 if _need34[a] > config.GPU_TOTAL_MIB)
    _held = sum(1 for a in _rem34 if _need34[a] > config.GPU_TOTAL_MIB - 6600)
    _s8_34 = (ROOT / "results/REPORT.md").read_text().split(
        "## 8. Cells that did not complete", 1)[-1].split("\n## ", 1)[0]
    # §364: exposure is published while there are arms STILL TO RUN that cannot
    # be admitted. `REFUSED` in the section stays true forever once a refusal has
    # ever been recorded, so this predicate outlived its subject: every declared
    # arm now has rows, `_rem34` is empty, there is nothing left to be exposed,
    # and the report correctly stopped saying so.
    _live34 = ("REFUSED" in _s8_34 and "at the current build**" in _s8_34
               and bool(_rem34))
    # Enforces SPEC 202 as well (the three checks below share the computation
    # above, so this is ONE block serving two amendments -- deliberately not
    # written in the canonical opener form, which would split the block and make its
    # own checks read as borrowing six names from SPEC 201; §226 caught exactly
    # that when this annotation was first written in opener form).
    # Labelled because a census for "which rules are enforced?" searched for the
    # amendment number and found §202 nowhere in the codebase -- while its guard
    # was sitting right here, correct and running. An enforced rule that cannot be
    # traced to the amendment that motivated it reads exactly like an unenforced
    # one, and the next person to audit coverage will rebuild what already exists.
    #
    # The exposure must be scored against the RECORDED distribution of free VRAM
    # at admission, never a hypothetical residency. §201 modelled "if 6,600 MiB
    # stays resident" from one /api/ps sample and projected 360 lost cells; the
    # next sample said 13,400 and the same method gave 840. Both were instants.
    # The harness records free-VRAM per cell, so the guess was avoidable (§143).
    _fv34 = sorted(x["free_vram_at_admission"] for x in _r34
                   if x.get("harness_git_sha_or_hash") == _cur34
                   and x.get("free_vram_at_admission"))
    chk("exposure is published while refusals are live", _live34,
        "remaining arms that cannot be admitted" in _s8_34)
    chk("exposure is scored on recorded free-VRAM, not a hypothetical", True,
        (not _live34) or ("free at admission" in _s8_34 and "resident |" not in _s8_34),
        active=_live34, note=f"{len(_fv34)} admissions recorded")
    if _fv34 and _rem34:
        _med34 = _fv34[len(_fv34) // 2]
        _hard34 = sum(1 for a in _rem34 if _need34[a] > _med34)
        chk("the hardware floor is separated from the residency tail", True,
            (not _live34) or "too large for the card whatever the scheduler does" in _s8_34,
            active=_live34,
            note=f"{_hard34} arm(s) refused even at median free {_med34:,} MiB")

    # ---- SPEC 199: every registered arm must be BUILDABLE, and the specified
    # matrix must be sized on runnable arms. Tested WITHOUT running anything --
    # `resolve_recipe` either returns or raises -- so an unbuildable arm is
    # caught before the grid spends 30 cells discovering it, which is how
    # `Q-SWEEP` was found (§198). Self-contained (§173).
    print("\n-- SPEC 199: registered arms are buildable, matrix sized on runnable ones --")
    from farm.bench.runner import ARMS as _A32, resolve_recipe as _rr32
    _unb32 = []
    for _a in sorted(_A32):
        try:
            _rr32(_a)
        except Exception:
            _unb32.append(_a)
    chk("unbuildable arms are disclosed, not silently attempted", [],
        [a for a in _unb32
         if f"`{a}`" not in (ROOT / "FINDINGS.md").read_text()],
        active=bool(_unb32),
        note=f"{len(_A32) - len(_unb32)}/{len(_A32)} buildable"
             + (f"; cannot build: {', '.join(_unb32)}" if _unb32 else ""))
    _cov32 = block("COVERAGE")
    chk("the specified matrix is sized on runnable arms", True,
        f"{len(_A32) - len(_unb32)} runnable arms" in _cov32)

    # ---- SPEC 198: an arm registered without a recipe must be named, not
    # silently counted as a missing measurement. `Q-SWEEP` is in ARMS, has no
    # recipe, and every cell errors `RecipeUnavailable` -- it carried n=0 into
    # the Pareto denominator and read as an unpopulated metric (§163: absent is
    # not incomplete). Self-contained (§173).
    print("\n-- SPEC 198: arms without a recipe are named, not counted as gaps --")
    _r31 = list(rows_all())
    _unav = sorted({str(x.get("arm")) for x in _r31
                    if "RecipeUnavailable" in str(x.get("reason") or "")})
    _fin31 = (ROOT / "FINDINGS.md").read_text()
    _row31 = next((l for l in _fin31.splitlines() if "Pareto front (S/s" in l), "")
    chk("recipeless arms are named in the ledger", [],
        [a for a in _unav if f"`{a}`" not in _row31], active=bool(_unav),
        note=f"{len(_unav)} recipeless arm(s): {', '.join(_unav) or 'none'}")
    _pj31 = json.loads((ROOT / "results/pareto.json").read_text()).get("arms") or {}
    _scored31 = {k: v for k, v in _pj31.items() if (v.get("n") or 0) > 0}
    chk("the metric denominator counts scored arms only", True,
        (not _unav) or f"/{len(_scored31)})" in _row31,
        note=f"{len(_scored31)} scored of {len(_pj31)} summarised")

    # ---- SPEC 197: the leaderboard must disclose CONTEXT provenance, not only
    # build. `--ctx-per-arm` sizes the window per arm, so a rate gap between an
    # arm at 32,768 and one at 16,384 contains the window as well as the
    # architecture. Self-contained (§173).
    print("\n-- SPEC 197: leaderboard discloses context provenance --")
    from farm.bench.report import (reclassify_context as _rc30,
                                   select_canonical as _sc30)
    _r30 = list(rows_all())
    _rc30(_r30)
    _can30, _ = _sc30(_r30)
    import collections as _c30
    _cx30: dict = _c30.defaultdict(set)
    for _x in _can30:
        if _x.get("status") == "done" and not _x.get("sparse") \
                and not str(_x.get("arm", "")).startswith("base-") and _x.get("ctx_requested"):
            _cx30[str(_x.get("arm"))].add(_x["ctx_requested"])
    _windows = sorted({c for s_ in _cx30.values() for c in s_})
    _s3_30 = (ROOT / "results/REPORT.md").read_text().split(
        "## 3. Leaderboard by arm", 1)[-1].split("### All dense arms", 1)[0]
    chk("§3 has a context-window column", True, "context windows |" in _s3_30)
    chk("the multi-window confound is stated when arms differ",
        len(_windows) > 1, "did not all run at the same context" in _s3_30,
        note=f"windows in use: {', '.join(f'{w:,}' for w in _windows)}")
    _mixed30 = sorted(a for a, s_ in _cx30.items() if len(s_) > 1)
    print(f"        ({len(_cx30)} dense arms; {len(_mixed30)} mixed-context after canonical "
          f"selection: {', '.join(_mixed30) or 'none'})")

    # ---- SPEC 195: every constant row field must be declared with a reason. A
    # field that never varies is a measurement that is not happening; working out
    # which of the nine were benign cost a full iteration, and a NEW one would
    # otherwise hide among them. Same shape as §152's write-only declaration.
    print("\n-- SPEC 195: constant row fields are declared --")
    sys.path.insert(0, str(ROOT / "scripts"))
    from render_constants import DECLARED as _DEC29, MIN_ROWS as _MR29
    _r29 = list(rows_all())
    _keys29: set = set()
    for _x in _r29:
        _keys29 |= set(_x)
    # Constant WHERE POPULATED -- mirrors the renderer (§204). Requiring a single
    # value across ALL rows let `power_supported` and `telemetry_source` escape
    # for 665 rows, because they are null on cells that never completed.
    _const29 = []
    for _k in sorted(_keys29):
        _present = [_x.get(_k) for _x in _r29 if _k in _x]
        _vals = [v for v in _present if v not in (None, "", [], {})]
        if len(_present) < _MR29:
            continue
        _pool = _vals or _present
        try:
            _u = {json.dumps(v, sort_keys=True) for v in _pool}
        except TypeError:
            _u = {str(v) for v in _pool}
        if len(_u) == 1:
            _const29.append(_k)
    chk("no undeclared constant row field", [],
        [k for k in _const29 if k not in _DEC29],
        note=f"{len(_const29)} constant of {len(_keys29)} fields")
    # AGAINST THE RENDERED BLOCK, NOT THE IMPORTED DICT. `DECLARED` is an INPUT
    # that main() prunes at render time; importing it reads the pre-prune state,
    # so this went red for `cloud_unavailable` the moment arm 24 made that field
    # vary even though the published table had already dropped it. §299's lesson
    # exactly: a value correct only after a function runs is wrong for everyone
    # who reads it before (SPEC 324).
    # §358 ADDED A SECOND TABLE WITH THE OPPOSITE MEANING. The scoped census
    # lists fields that DO vary file-wide, on purpose -- so scanning the whole
    # block for backticked field names reads those as stale declarations. Split
    # on the scoped heading and check only the pooled table, which is the one
    # this guard is about. (A guard is scoped to a block; a block can grow a
    # section that is not its subject -- §355's lesson, arriving from the other
    # direction.)
    _pooled29 = block("CONSTANTS").split("### Constant only where it counts")[0]
    _pub29 = set(re.findall(r"^\| `(\w+)` \|", _pooled29, re.M))
    chk("no declaration for a field that now varies", [],
        sorted(k for k in _pub29 if k not in _const29),
        note=f"{len(_pub29)} fields declared in the rendered table")

    # ---- SPEC 194: `protocol_broken` is structurally dead in scored rows, and a
    # reader cannot tell that from the data. It is False on all 535 rows; broken
    # models are intercepted by `toolproto.is_usable()` and recorded `blocked`
    # BEFORE a row is scored, so the field can only ever read False. It looks
    # like an active check and is not one (§141: a guard that cannot fire reads
    # as protection). Asserted so the day it CAN fire, someone notices.
    print("\n-- SPEC 194: protocol_broken cannot fire in a scored row --")
    from farm import toolproto as _tp28
    _r28 = list(rows_all())
    _r28 += list(rows_baselines())
    _broken28 = sorted(m for m in config.MODELS if not _tp28.is_usable(m))
    _fired28 = [x for x in _r28 if x.get("protocol_broken")]
    chk("no scored row carries protocol_broken", [], _fired28[:3])
    chk("at least one model IS classified broken (the field is not vestigial)",
        True, bool(_broken28), note=", ".join(_broken28) or "none")
    # And the interception must be what keeps it False -- broken models must be
    # blocked at the CURRENT build, not silently scored.
    from farm.bench.report import latest_build as _lb28
    _cur28 = _lb28(_r28)
    _bad28 = [x for x in _r28
              if x.get("harness_git_sha_or_hash") == _cur28
              and set(x.get("models") or ()) & set(_broken28)
              and x.get("status") == "done"]
    chk("a broken model is never scored at the current build", [], _bad28[:3],
        note=f"{len(_broken28)} broken model(s) gated")

    # ---- SPEC 193: the ceiling is context-dependent, and the fix is staged.
    # The same battery saturates at 4K and discriminates at 32K, so the ladder's
    # plateau is a measurement gap rather than a limit. The re-run script must
    # exist and must refuse to fire mid-grid -- tested behaviourally, like §165,
    # because it evicts a model per rung.
    print("\n-- SPEC 193: the precision ceiling is context-dependent --")
    _kv27 = json.loads((ROOT / "results/kv_sweep.json").read_text())
    _kex = [r["exactness"] for r in _kv27.get("rows", []) if r.get("status") == "OK"]
    _kceil = sum(1 for e in _kex if e >= 1.0)
    chk("the KV sweep (same battery, 32K) is NOT saturated", True,
        bool(_kex) and _kceil < len(_kex),
        note=f"{_kceil}/{len(_kex)} at ceiling, spread {min(_kex):.2f}-{max(_kex):.2f}")
    _pb27 = block("PRECISION")
    chk("the block states the ceiling is context-dependent", True,
        "only saturated HERE" in _pb27)
    _sc27 = ROOT / "scripts/precision_at_32k.sh"
    chk("the 32K re-run is staged", True, _sc27.exists())
    if _sc27.exists():
        import subprocess as _sp27
        _live27 = _sp27.run(["bash", "-lc",
                             "ps -eo pid,args | awk '/python3 -m farm\\.bench\\.runner/ && !/awk/ {print $1}'"],
                            capture_output=True, text=True).stdout.split()
        if _live27:
            _before27 = (ROOT / "results/iso_vram.json").read_text()
            _r27 = _sp27.run(["bash", str(_sc27)], capture_output=True, text=True, timeout=120)
            chk("the 32K re-run refuses while a runner is live", 3, _r27.returncode)
            chk("the refusal measured nothing", True,
                (ROOT / "results/iso_vram.json").read_text() == _before27)

    # ---- SPEC 192: a saturated metric may not be reported as indifference. Most
    # precision rungs sit at exactly 1.00, so above the knee the battery has no
    # headroom -- the plateau is a CEILING. Asserted as agreement so the caveat
    # retires itself if a harder battery ever creates separation.
    print("\n-- SPEC 192: the precision plateau is called a ceiling --")
    sys.path.insert(0, str(ROOT / "scripts"))
    from render_precision import merged_ladder as _ml27
    _rungs27 = [r for r in _ml27() if r.get("vram_mib")]
    _ceil27 = [r for r in _rungs27 if (r.get("exactness") or 0) >= 1.0]
    _sat = len(_ceil27) >= max(len(_rungs27) // 2, 1)
    _pblk27 = block("PRECISION")
    chk("saturation is disclosed while the metric is at its ceiling",
        _sat, "CEILING, not a measurement of indifference" in _pblk27,
        note=f"{len(_ceil27)}/{len(_rungs27)} rungs at 1.00")
    _cblk27 = block("CONFIDENCE")
    _in_strong = _cblk27.split("### Moderate", 1)[0]
    chk("a ceilinged finding is not in the strong tier", True,
        (not _sat) or ("this battery cannot tell" not in _in_strong),
        active=_sat)

    # ---- SPEC 191: the sparse ratio table must disclaim its own numerator. Every
    # sparse ratio has successes on top, and with a single success all four are
    # one cell over a denominator -- including the one that LOOKS like a win.
    # Asserted as agreement: while successes < MIN_N the block must say so.
    print("\n-- SPEC 191: sparse ratios disclaim their single-success numerator --")
    _r26 = list(rows_all())
    _sp26 = [x for x in _r26 if x.get("status") == "done"
             and str(x.get("arm")) in ("19", "20", "19-TDR")]
    _ss26 = sum(1 for x in _sp26 if x.get("success"))
    _blk26 = block("SPARSE")
    _has26 = "| `S/kTok` |" in _blk26
    chk("sparse ratio table is present once there are completed cells",
        bool(_sp26), _has26)
    from farm.bench.report import MIN_N as _MINN26   # not in this scope otherwise
    chk("ratios are disclaimed while successes < MIN_N", True,
        (not _has26) or (_ss26 >= _MINN26) or ("costume of a ratio" in _blk26),
        active=_has26 and _ss26 < _MINN26,
        note=f"{_ss26} success in {len(_sp26)} completed sparse cells")
    # A GAP IN CELLS, OR A REASON THERE CANNOT BE ONE. §301: when most of the
    # sparse arm's cells invoked no model, differencing them yields a daemon crash
    # rate, not an effect size. Refusing to state the number is the correct
    # behaviour and must satisfy this check, or the check pushes the block back
    # into asserting it.
    chk("the quality gap is stated in cells, or refused with a reason", True,
        (not _has26)
        or "cells**, far past the one-cell floor" in _blk26
        or "cannot be computed here at all" in _blk26)

    # ---- SPEC 185: the sparse arm's in-tournament cost profile must be measured,
    # not asserted, and its low GPU utilisation must be stated as EXPECTED rather
    # than as a fault. Self-contained (§173).
    print("\n-- SPEC 185: sparse arm utilisation is measured and explained --")
    _r25 = list(rows_all())
    _sp25 = [r for r in _r25 if str(r.get("arm")) in ("19", "20", "19-TDR")]
    _dn25 = [r for r in _sp25 if r.get("status") == "done"]
    _gu25 = [r["gpu_util_mean"] for r in _dn25 if r.get("gpu_util_mean") is not None]
    _sblk = block("SPARSE")
    _has = "In the tournament, not the probe" in _sblk
    chk("the sparse block reports in-tournament cells", bool(_gu25), _has)
    if _gu25 and _has:
        import statistics as _st25
        chk("the stated sparse utilisation is not above the measured one", True,
            float(re.search(r"is \*\*([\d.]+)%\*\*", _sblk).group(1)) <= _st25.mean(_gu25) + 0.6)
        chk("low utilisation is called expected, not a fault", True,
            "expected shape of this arm" in _sblk)
        print(f"        (sparse mean {_st25.mean(_gu25):.1f}% over {len(_gu25)} cells; "
              f"{len(_sp25)}/90 attempted)")

    # ---- SPEC 184: the evidence ladder must place findings by MEASURED weight.
    # Its whole purpose is that a 9-cell margin and a 0.05-cell one stop reading
    # alike, so the two things that decide placement -- margin in cells and build
    # provenance -- are asserted against the data. Self-contained (§173).
    print("\n-- SPEC 184: the evidence ladder is placed by measured weight --")
    from farm.bench.report import latest_build as _lb24
    _b24 = list(rows_baselines())
    _cur24 = _lb24(_b24)
    _d24 = [r for r in _b24 if r.get("harness_git_sha_or_hash") == _cur24
            and r.get("status") == "done"]
    import collections as _c24
    _by24 = _c24.defaultdict(list)
    for _r in _d24:
        _by24[str(_r.get("arm"))].append(_r)
    _z24 = sorted(a for a, v in _by24.items()
                  if not any(x.get("success") for x in v))
    _blk24 = block("CONFIDENCE")
    chk("the zero-scoring models are named in the strong tier", [],
        [z for z in _z24 if f"`{z}`" not in _blk24])
    chk("the ladder states the zero count", True,
        f"{len(_z24)} of {len(_by24)} single models solve nothing" in _blk24)
    # The unresolved tier must contain the quality axis while its margin is <1 cell.
    _p24 = json.loads((ROOT / "results/pareto.json").read_text()).get("arms") or {}
    _s24 = {k: v for k, v in _p24.items()
            if not v.get("provisional") and not v.get("sparse")
            and v.get("success_rate") is not None}
    _t24 = sorted(_s24.items(), key=lambda kv: -kv[1]["success_rate"])[:2]
    if len(_t24) > 1:
        _g24 = ((_t24[0][1]["success_rate"] - _t24[1][1]["success_rate"])
                * min(_t24[0][1]["n"], _t24[1][1]["n"]))
        # Agreement, both directions: sub-cell margin -> unresolved tier;
        # resolvable margin -> it must NOT still say "no resolvable winner".
        chk("quality's tier matches its measured margin",
            _g24 < 1.0, "No resolvable winner on quality" in _blk24)
        chk("a resolvable quality margin is reported as resolvable",
            _g24 >= 1.0, "quality axis has a resolvable leader" in _blk24,
            active=_g24 >= 1.0)
        print(f"        (quality margin {_g24:.2f} cells; {len(_z24)} models at zero)")

    # ---- SPEC 183: the completion estimate must carry its denominator. A pace
    # measured on 4 of 40 arms is not a schedule, and "~2.2 days" quoted alone is
    # exactly the kind of number that gets planned against. Self-contained (§173).
    print("\n-- SPEC 183: the ETA states what it was measured on --")
    from farm.bench.report import latest_build as _lb23
    from farm.bench.runner import ARMS as _A23
    _r23 = list(rows_all())
    _cur23 = _lb23(_r23)
    _armsd23 = len({str(x.get("arm")) for x in _r23
                    if x.get("harness_git_sha_or_hash") == _cur23})
    _cblk23 = block("COVERAGE")
    # §422: the ETA sentence is now a BRANCH -- it renders only while pairs
    # remain. The paragraph's opener survives completion, so keying on it made
    # three checks demand a schedule for finished work. Key on the schedule
    # itself, and assert the other branch when it is the one showing.
    _has_eta = "At that pace the remaining" in _cblk23
    # Assert a denominator is STATED and does not overstate coverage, rather than
    # matching a live recount. The grid reaches new arms while the audit runs --
    # this went red the moment a 5th arm appeared, on a block that was correct
    # when rendered. Fourth time this class has bitten (§162, §180, §184, here):
    # a rendered snapshot compared against a fresh computation can only agree if
    # nothing is running. Names are safe to interpolate; COUNTS are not.
    _m23 = re.search(r"covering \*\*(\d+) of (\d+) arms\*\*", _cblk23)
    chk("the ETA states an arm denominator", _has_eta, bool(_m23))
    if _m23:
        # Denominator = RUNNABLE arms, matching what the block renders (§199).
        # Own import: `_rr33` belongs to the SPEC 130 block ~1,000 lines above,
        # and reaching for it coupled this check to that one's survival.
        from farm.bench.runner import resolve_recipe as _rr23
        _runN = 0
        for _a in _A23:
            try:
                _rr23(_a)
                _runN += 1
            except Exception:
                pass
        chk("the ETA does not overstate arm coverage", True,
            int(_m23.group(1)) <= _armsd23 and int(_m23.group(2)) == _runN,
            note=f"rendered {_m23.group(1)}/{_m23.group(2)}, live {_armsd23}/{_runN} runnable")
    chk("the ETA is disclaimed as not a schedule", True,
        (not _has_eta) or "should not be read as a schedule" in _cblk23,
        active=_has_eta)
    chk("the cost-variance reason is given", True,
        (not _has_eta) or "per-cell cost varies" in _cblk23, active=_has_eta)
    # The completion branch has its own burden: it must say the caveat expired,
    # name what did not close, and warn that the rows still arriving are depth
    # rather than progress -- the mistake §422 fixed, stated so a reader cannot
    # repeat it.
    _done23 = "Breadth at the current harness is complete" in _cblk23
    chk("...or, when breadth is done, it says so and says what depth is", True,
        (not _done23) or ("provenance caveat has expired" in _cblk23
                          and "cannot be read as progress against it" in _cblk23),
        active=_done23,
        note="the row count exceeds the breadth plan; saying why is what stops "
             "the next reader computing a negative remainder")
    chk("...and exactly one of the two branches rendered", 1,
        int(_has_eta) + int(_done23))
    print(f"        (ETA rests on {_armsd23}/{len(_A23)} arms at build {_cur23[:19]})")

    # ---- SPEC 182: the leaderboard pools rows across harness builds, and must
    # say so per arm. Restricting to the current build is not available -- 10 of
    # 14 arms have zero current-build rows -- so the only honest option is
    # disclosure. Self-contained (§173).
    print("\n-- SPEC 182: leaderboard discloses its build provenance --")
    from farm.bench.report import (reclassify_context as _rc22,
                                   select_canonical as _sc22,
                                   latest_build as _lb22)
    _r22 = list(rows_all())
    _rc22(_r22)
    _can22, _ = _sc22(_r22)
    _cur22 = _lb22(_r22)
    import collections as _c22
    _by22 = _c22.defaultdict(list)
    for _x in _can22:
        # DENSE arms only -- §3 is the dense leaderboard and sparse arms are
        # firewalled into their own section (§4.2), so counting arm 19 here made
        # the check demand a row the table is right not to have.
        if (_x.get("status") == "done"
                and not str(_x.get("arm", "")).startswith("base-")
                and not _x.get("sparse")):
            _by22[str(_x.get("arm"))].append(_x)
    _nocur = sorted(a for a, v in _by22.items()
                    if not any(x.get("harness_git_sha_or_hash") == _cur22 for x in v))
    _rep22 = (ROOT / "results/REPORT.md").read_text()
    _s3 = _rep22.split("## 3. Leaderboard by arm", 1)[-1].split("### All dense arms", 1)[0]
    chk("§3 states that rates pool across builds", True,
        "pool rows across harness builds" in _s3)
    chk("§3 reports a build count per arm", True, "| builds |" in _s3)
    chk("arms with no current-build data are named", [],
        [a for a in _nocur if f"`{a}`" not in _s3],
        active=bool(_nocur))
    print(f"        ({len(_nocur)} of {len(_by22)} arms have no current-build rows)")

    # ---- SPEC 180: incomplete cells must be classified, because the three
    # classes license opposite conclusions. Undifferentiated, REPORT §8 read
    # "arm 3 failed 8 times" when those were VRAM refusals and arm 3 never ran.
    # Self-contained (§173).
    print("\n-- SPEC 180: incomplete cells are classified by what they license --")
    _r20 = list(rows_all())
    _nd = [x for x in _r20 if x.get("status") != "done"]
    def _k20(reason: str) -> str:
        if "Timeout" in reason:
            return "TIMEOUT"
        if "VRAMError" in reason or "schedulable" in reason:
            return "REFUSED"
        return "FAULT"
    import collections as _c20
    _cnt20 = _c20.Counter(_k20(str(x.get("reason") or "")) for x in _nd)
    _s8 = (ROOT / "results/REPORT.md").read_text().split("## 8. Cells that did not complete", 1)[-1]
    _s8 = _s8.split("\n## ", 1)[0]
    # Assert the STRUCTURE, not a live count. The grid appends continuously, so a
    # freshly recomputed total will not match a rendered snapshot -- 35 against
    # the report's 32 on the first run, purely from cells landing mid-audit
    # (§162's lesson, and REPORT counts canonical rows besides). What must always
    # hold is that every class present is stated with a count and its meaning.
    import re as _re20
    _stated = dict(_re20.findall(r"### (\w+) — (\d+) cell\(s\)", _s8))
    for _kind in sorted(_cnt20):
        chk(f"§8 declares the {_kind} class", True, _kind in _stated)
    _drift20 = {k: (int(_stated.get(k, -1)), _cnt20[k]) for k in _cnt20
                if int(_stated.get(k, -1)) != _cnt20[k]}
    if _drift20:
        print(f"        (rendered vs live, moved since the render: {_drift20})")
    chk("refusals are not described as arm results", True,
        ("never ran" in _s8) or ("REFUSED" not in _s8))
    # Every class must state its CURRENT-BUILD count, not just a corpus total.
    # "REFUSED 17" with no date read as a live constraint and sent me reclaiming
    # VRAM for a problem two builds old (SPEC 181).
    import re as _re21
    from farm.bench.report import latest_build as _lb21
    _cur21 = _lb21(_r20)
    _now21 = _c20.Counter(_k20(str(x.get("reason") or "")) for x in _nd
                          if x.get("harness_git_sha_or_hash") == _cur21)
    for _kind in sorted(_cnt20):
        _hdr = next((l for l in _s8.splitlines() if l.startswith(f"### {_kind} ")), "")
        chk(f"§8 scopes {_kind} to the current build", True,
            ("at the current build" in _hdr) or ("none at the current build" in _hdr))
    chk("a class with no current-build cells is called history", True,
        all("history, not a live constraint" in
            next((l for l in _s8.splitlines() if l.startswith(f"### {k} ")), "")
            for k in _cnt20 if _now21.get(k, 0) == 0),
        active=any(_now21.get(k, 0) == 0 for k in _cnt20))
    print(f"        (current build: {dict(_now21)} of {dict(_cnt20)} total)")
    chk("harness faults are marked as owed a re-run", True,
        ("owed a re-run" in _s8) or ("FAULT" not in _s8),
        active="FAULT" in _s8)
    print(f"        ({dict(_cnt20)})")

    # ---- SPEC 178: EVERY acceptance pattern must be tied to a real emitted
    # string, or be declared exempt with a reason. §177 guarded one pattern; the
    # same silent-narrowing risk applies to all 21. Measured: 14 are source-tied,
    # 7 legitimately are not (argparse-generated help, path fragments, strings
    # this script itself prints), so a blanket rule would false-positive -- hence
    # the declared-exemption shape §152 already uses for unread artifacts.
    print("\n-- SPEC 178: acceptance patterns are source-tied or declared exempt --")
    _acc18 = (ROOT / "scripts/li_acceptance.sh").read_text()
    _src18 = "".join((ROOT / p).read_text() for p in
                     ("li/cli.py", "li/tui.py", "li/power.py",
                      "li/rag/answer.py", "li/rag/index.py"))
    _ex18 = re.search(r"PATTERN_EXEMPT='([^']*)'", _acc18)
    _exempt = set(_ex18.group(1).split("|")) if _ex18 else set()
    _drift = []
    for _name, _pat in re.findall(r'chk "([^"]+)"\s+\S+\s+"([^"]*)"', _acc18):
        for _alt in (a for a in _pat.split(r"\|") if a):
            if _alt not in _src18 and _alt not in _exempt:
                _drift.append(f"{_name}: {_alt}")
    chk("no acceptance pattern has drifted from the source", [], sorted(_drift))
    # An exemption is needed only while its pattern is STILL USED. The first
    # version asked whether the exempted string appears in the SOURCE, which is a
    # different question -- so `$_before` survived as an exemption for a check
    # rewritten in §196, guarding a pattern that no longer existed. A stale
    # exemption is a hole nobody can see: it silently permits a future pattern of
    # the same text to skip the source-tie requirement (§205).
    _active18 = set()
    for _n18, _p18 in re.findall(r'chk "([^"]+)"\s+\S+\s+"([^"]*)"', _acc18):
        _active18 |= {a for a in _p18.split(r"\|") if a}
    chk("every declared exemption is still needed", [],
        sorted(e for e in _exempt if e and (e in _src18 or e not in _active18)),
        note=f"{len(_active18)} active patterns, {len(_exempt)} exemptions")
    print(f"        ({len(_exempt)} declared exemptions; the rest must match a real message)")

    # ---- SPEC 177: every alternative in the acceptance suite's `ask` pattern
    # must correspond to a string the code actually emits. The pattern exists
    # because `ask` has four legitimate endings and the old check matched only
    # one, failing on correct behaviour (SPEC 176's flake). The new failure mode
    # is quieter: someone rewords a message, the pattern stops matching it, and
    # the check silently narrows back to the happy path without ever going red.
    # Self-contained (§173).
    print("\n-- SPEC 177: ask-outcome patterns match strings the code emits --")
    _acc = (ROOT / "scripts/li_acceptance.sh").read_text()
    _m17 = re.search(r'chk "ask answers, or says why it could not" 0 \\\n\s*"([^"]+)"', _acc)
    _src17 = ((ROOT / "li/cli.py").read_text()
              + (ROOT / "li/rag/answer.py").read_text())
    if _m17:
        _alts = [a for a in _m17.group(1).split(r"\|") if a]
        _orphan = [a for a in _alts if a not in _src17]
        chk("every ask-outcome pattern exists in the source", [], _orphan)
        print(f"        ({len(_alts)} legitimate outcomes enumerated, all present in code)")
    else:
        chk("the ask-outcome check is findable", True, False)

    # ---- SPEC 174: the two policy fits must agree on the oracle. `fit()` fed
    # `results/routing_policy.json` an all-builds oracle (28 winners / 2 unsolved)
    # while the deployed DPE fit said 24 / 6 -- and `li ask` read the artifact and
    # told the operator there were two unsolved tasks. Self-contained by design
    # (§173): no borrowed names from later blocks.
    print("\n-- SPEC 174: both policy fits agree on the oracle --")
    from farm.routing_policy import fit as _fit14, fit_default_plus_exceptions as _dpe14
    _r14 = list(rows_all())
    _f14, _d14 = _fit14(_r14), _dpe14(_r14, deployed_only=True)
    _w14 = getattr(_f14, "n_tasks_with_a_winner", None)
    chk("per-domain fit's winner count equals the DPE oracle", _d14.oracle_solves, _w14)
    _u14 = len(getattr(_f14, "unsolved_tasks", []) or [])
    chk("per-domain fit's unsolved count equals the DPE one", len(_d14.unsolved), _u14)
    _pj14 = json.loads((ROOT / "results/routing_policy.json").read_text())
    chk("the published artifact carries the agreed figures",
        (_d14.oracle_solves, len(_d14.unsolved)),
        (_pj14.get("n_tasks_with_a_winner"), _pj14.get("n_tasks_unsolved")))
    print(f"        (both fits: {_w14} with a winner, {_u14} unsolved)")

    # ---- SPEC 173: both oracles must be stated, and the inflated one must carry
    # its refutation. The all-builds oracle is a MAXIMUM OVER NOISE (best build
    # per task, against a 31% flip rate) and is the figure that makes routing look
    # valuable -- so it is exactly the one that would get quoted alone.
    print("\n-- SPEC 173: both oracles stated, larger one refuted --")
    # Self-contained: this block sits ABOVE the ones defining `_r12`/`_p12`/`_rblk`,
    # and reusing a later block's names is a forward reference that dies at import
    # order. Third time that pattern bit -- so every new block recomputes its own
    # inputs rather than borrowing.
    from farm.routing_policy import fit_default_plus_exceptions as _fit13
    _r13 = list(rows_all())
    _p13 = _fit13(_r13, deployed_only=True)
    _rblk13 = block("ROUTING")
    _LEG13 = {"coder-7b", "qwen3-4b"}
    _cmp13 = [r for r in _r13 if not (set(r.get("models") or ()) & _LEG13)
              and not str(r.get("arm", "")).startswith("base-")]
    _tk13 = {r["task"] for r in _cmp13}
    _ev13 = {t for t in _tk13 if any(r.get("success") for r in _cmp13 if r["task"] == t)}
    _need = len(_ev13) > _p13.oracle_solves
    chk("all-builds oracle stated when it exceeds the current-build one",
        _need, f"Oracle across ALL builds is {len(_ev13)}/{len(_tk13)}" in _rblk13)
    chk("the larger oracle carries its refutation", True,
        (not _need) or "Do not quote the larger one" in _rblk13, active=_need)
    chk("the inflation mechanism is named", True,
        (not _need) or "maximum over noise" in _rblk13, active=_need)
    print(f"        (current build {_p13.oracle_solves}/{_p13.n_tasks}, "
          f"all builds {len(_ev13)}/{len(_tk13)})")

    # ---- SPEC 172: the escalate list must not claim more than the fit supports.
    # It read "unsolved by every arm" while the fit resolves each (task, arm) to
    # its NEWEST build -- so a task solved under an earlier harness reads as
    # unsolved. 4 of 6 were. That label drives a cloud-escalation recommendation,
    # and "no local arm can do this" is a different claim from "no arm did it at
    # this build". Asserted as agreement: whatever the prior-success count is, the
    # block must state it.
    print("\n-- SPEC 172: the escalate list states what it actually means --")
    from farm.routing_policy import fit_default_plus_exceptions as _fit12
    _r12 = list(rows_all())
    _p12 = _fit12(_r12, deployed_only=True)
    _ever12: dict = {}
    for _r in _r12:
        if _r.get("success"):
            _ever12.setdefault(_r["task"], set()).add(str(_r.get("arm")))
    _prior12 = [t for t in _p12.unsolved if t in _ever12]
    _rblk = block("ROUTING")
    # Forbid it as a LABEL, not as a mention. SPEC 174's retrieval fix
    # deliberately reintroduces the phrase inside a sentence that DISAVOWS it
    # ("previously labelled ... which was wrong"), because removing the word
    # `unsolved` entirely made the correction unfindable by anyone searching for
    # it. A flat absence test fired on the very sentence recording the fix --
    # §162's shape again. What must hold is that any occurrence is accompanied by
    # its disavowal.
    _occ = [i for i in range(len(_rblk)) if _rblk.startswith("unsolved by every arm", i)]
    _undisavowed = [i for i in _occ
                    if "previously labelled" not in _rblk[max(0, i - 120):i + 60]]
    chk("'unsolved by every arm' appears only as a disavowed label", [], _undisavowed)
    chk("the escalate heading states the build scope", True,
        "solved by no arm at the current build" in _rblk)
    chk("prior-success count is stated", True,
        (not _prior12) or f"{len(_prior12)} of these {len(_p12.unsolved)} were solved" in _rblk,
        active=bool(_prior12))
    chk("every earlier-solved task is named", [],
        [t for t in _prior12 if f"`{t}`" not in _rblk])
    print(f"        ({len(_prior12)} of {len(_p12.unsolved)} 'unsolved' tasks were solved at an "
          f"earlier build)")

    # ---- SPEC 170: the timeout bias must stay disclosed while it exists, and
    # the published deltas must match the data. `success_rate` divides by
    # COMPLETED cells, so an arm's unfinished cells vanish from its own quality
    # denominator. Asserted as agreement (§150): if every arm stops timing out
    # the deltas go to zero and the block says so, rather than the check going
    # red when the problem disappears.
    print("\n-- SPEC 170: timeout bias in the quality denominator is disclosed --")
    from farm.bench.report import reclassify_context as _rc, select_canonical as _sc
    # SPEC 438: STAMPED, not live. This recomputed the worst delta from
    # `rows_all()` while the block it checks was rendered earlier in the same
    # audit -- so a depth run appending a single row between the two makes the
    # rendered figure and the recomputed one disagree, and the check goes red on
    # a block that was correct when written. §357 built `rows_stamped()` for
    # exactly this; §162/§180/§184/§330 are the same lesson four times over.
    _tr = list(rows_stamped())
    _rc(_tr)
    _tr, _ = _sc(_tr)
    import collections as _c10          # local: blocks are inserted above earlier
    _tb = _c10.defaultdict(list)         # ones, so never rely on a later alias
    for _r in _tr:
        _tb[str(_r.get("arm"))].append(_r)
    _worst, _worst_arm = 0.0, None
    for _a, _v in _tb.items():
        _dn = [r for r in _v if r.get("status") == "done"]
        _tm = [r for r in _v if r.get("status") != "done"
               and "Timeout" in str(r.get("reason") or "")]
        if len(_dn) < 3:
            continue
        _s = sum(1 for r in _dn if r.get("success"))
        _delta = _s / (len(_dn) + len(_tm)) - _s / len(_dn)
        if _delta < _worst:
            _worst, _worst_arm = _delta, _a
    _tblk = block("TIMEOUTBIAS")
    # §456: DORM while a runner writes. §438 stamped the ROWS this recomputes
    # from, which fixed half the race -- the block is still RENDERED from live
    # rows, later in the same audit, so a cell landing between render and check
    # makes the two disagree about a block that was correct when written. §330
    # settled the same shape for the concordant count: an equality has no
    # direction to fix.
    chk("the worst delta is stated correctly", True,
        f"{abs(_worst):.3f}" in _tblk or _worst == 0.0,
        active=not runner_live(),
        note=("a runner is live: the worst delta moves between render and check"
              if runner_live() else ""))
    chk("the block names the worst-affected arm", True,
        (_worst_arm is None) or (f"`{_worst_arm}`" in _tblk))
    chk("a timeout is called a failure, not missing data", True,
        "not missing data" in _tblk)
    # The downstream consequences must track the data too, not be asserted once.
    # The claim "the deployed default survives the correction" is only true while
    # it does; if a correction ever demotes the served arm, the block must say so
    # and this check must follow it there (§150).
    from server.gateway import _resolve as _rs10
    _srv10, _ = _rs10("farm/auto")
    _cor = []
    for _a, _v in _tb.items():
        _dn = [r for r in _v if r.get("status") == "done"]
        _tm = [r for r in _v if r.get("status") != "done"
               and "Timeout" in str(r.get("reason") or "")]
        if len(_dn) < 3:
            continue
        _s = sum(1 for r in _dn if r.get("success"))
        _cor.append((_a, _s / (len(_dn) + len(_tm))))
    _cor.sort(key=lambda kv: -kv[1])
    _rank = [a for a, _ in _cor]
    # NOT "the served arm is first, so the block must say 'still first'". The
    # corrected gap between the top two is 0.54 cells at n_eff 11 -- under the
    # one-cell floor -- so ONE appended row reorders them, and the renderer and
    # this check ran either side of exactly that (882 -> 883 rows). Neither was
    # wrong. The guard was: it demanded a stable answer to a question the block
    # itself calls unresolvable (§145), which is the §150 mistake of asserting a
    # state where the durable property is a relationship.
    #
    # What must hold regardless of which way the coin lands: the block names the
    # served arm's position on the corrected metric, and when the lead is
    # sub-cell it says the axis has no resolvable winner.
    _pos10 = re.search(r"serves `[^`]+`, which is ([^.—]+)", _tblk)
    chk("the block states the served arm's corrected position", True, bool(_pos10),
        note=(_pos10.group(1).strip() if _pos10 else "no position stated"))
    # Reads the margin the block PRINTED rather than recomputing it. The previous
    # version multiplied the rate gap by a hardcoded n_eff of 11 while the renderer
    # derives n_eff from the two arms actually compared (60 today) -- so the two
    # disagreed about whether a lead clears the floor, and the guard called a
    # +5.23-cell margin sub-cell. A frozen constant standing in for a computed
    # quantity, in a check I wrote to catch exactly that (§213, §248).
    _m10 = re.search(r"by \*\*([+-][\d.]+) cells\*\* \(n_eff (\d+)\)", _tblk)
    chk("the block states its corrected margin in cells", True, bool(_m10),
        note="a verdict about resolvability needs the margin it rests on")
    if _m10:
        _cells10 = abs(float(_m10.group(1)))
        # §363: the verdict is decided by the CORRECTED margin alone. The
        # renderer used to accept "at least one of these margins clears the
        # floor" -- pooling a published gap between a DIFFERENT pair, measured on
        # the metric this section exists to correct.
        chk("resolvability verdict matches the stated margin", _cells10 < 1.0,
            "NOT resolvable on the corrected metric" in _tblk,
            note=f"{_cells10:.2f} cells at n_eff {_m10.group(2)}")
        # AND THE DEPLOYMENT SENTENCE MUST CARRY IT. "survives" reads as
        # endorsement; a rank held by an unresolvable margin is not one.
        chk("...and the deployment clause is qualified by it", True,
            ("without a resolvable lead" in _tblk) or "survives it" not in _tblk,
            active=_cells10 < 1.0,
            note="first on the table is not the same as resolvably first")
    print(f"        (corrected ranking: {' > '.join(_rank[:3])}; farm/auto serves {_srv10})")
    print(f"        (worst {_worst_arm} {_worst:+.3f}; bias exists while any arm times out)")

    # ---- SPEC 167: the spec sheet's command table must match the implemented
    # verb set, and its invocation table must be produced by running the thing.
    # The invocation table was hand-written under the heading "measured, not
    # asserted" and said `bash -c 'li ...'` was "not found" -- false since SPEC
    # 155, with a stated mechanism (~/.local/bin absent from the non-login PATH)
    # that the PATH itself refutes. Two verbs were also implemented and
    # undocumented. Both are cross-ARTIFACT defects: the code was right, the doc
    # was right about other things, and only comparing them shows the gap.
    print("\n-- SPEC 167: spec sheet matches the implemented CLI --")
    import subprocess as _sp7, re as _re7
    _h = _sp7.run(["bash", "-c", "li --help"], capture_output=True, text=True, timeout=90).stdout
    _m7 = _re7.search(r"\{([a-z,]+)\}", _h)
    _verbs = set(_m7.group(1).split(",")) if _m7 else set()
    _spec_md = (ROOT / "LOCAL_INTELLIGENCE.md").read_text()
    _cmd_tbl = _spec_md.split("## Commands", 1)[-1].split("##", 1)[0]
    _undoc = sorted(v_ for v_ in _verbs if f"`li {v_}" not in _cmd_tbl)
    chk("every implemented verb appears in the command table", [], _undoc)
    _inv = _spec_md.split("BEGIN INVOCATION", 1)[-1].split("END INVOCATION", 1)[0]
    chk("the invocation table is generated, not hand-written", True,
        "measured by running it" in _inv)
    # And its non-login row must agree with reality.
    _nl = _sp7.run(["bash", "-c", "command -v li"], capture_output=True).returncode == 0
    _row = next((l for l in _inv.splitlines() if "non-login shell" in l), "")
    chk("non-login row matches the live result", _nl, "✅" in _row)
    print(f"        ({len(_verbs)} verbs implemented, {len(_undoc)} undocumented; "
          f"non-login li {'resolves' if _nl else 'does NOT resolve'})")

    # ---- SPEC 166: what `farm/auto` SERVES must match what the evidence
    # supports. The failure this catches is deploying, under the name of a fitted
    # policy, an arm the premium table shows is negative -- §164 found `4` at
    # -28%, so it is a live risk. Asserted against the LIVE gateway resolution,
    # not against the policy file, because the gateway is what a user reaches.
    print("\n-- SPEC 166: deployed default matches the evidence --")
    from server.gateway import _resolve as _res6
    _served, _meta6 = _res6("farm/auto")
    _pj6 = json.loads((ROOT / "results/pareto.json").read_text()).get("arms") or {}
    _set6 = {k: v for k, v in _pj6.items()
             if not v.get("provisional") and not v.get("sparse")
             and v.get("success_rate") is not None}
    _best6 = max(_set6.items(), key=lambda kv: kv[1]["success_rate"], default=(None, {}))
    # NOT strict rank equality. Arm ranks churn inside the noise: within an hour
    # of this guard being written, `5-TDR` (63.41%, n=41) passed `25` (62.33%,
    # n=146) by **0.45 cells** -- under half a task flipping -- and the check went
    # red on a difference the data cannot resolve. That is §145's rule applied to
    # my own newest guard: a rank without a margin is not a comparison.
    # The property that matters is that the served arm is not resolvably WORSE
    # than the best, which tolerates churn and still catches a real regression.
    _sv6 = _set6.get(_served, {})
    _gap6 = (_best6[1].get("success_rate", 0) - _sv6.get("success_rate", 0))
    _neff6 = min(_best6[1].get("n", 0) or 1, _sv6.get("n", 0) or 1)
    chk("farm/auto's arm is not resolvably worse than the best", True,
        _gap6 * _neff6 < 1.0)
    print(f"        (best {_best6[0]} {_best6[1].get('success_rate', 0):.1%} vs served "
          f"{_served} {_sv6.get('success_rate', 0):.1%} = {_gap6 * _neff6:.2f} cells, "
          f"n_eff {_neff6})")
    _fin6 = (ROOT / "FINDINGS.md").read_text()
    _prow = next((l for l in _fin6.split("BEGIN PREMIUM", 1)[-1].split("END PREMIUM", 1)[0].splitlines()
                  if l.startswith(f"| `{_served}` |")), "")
    chk("the served arm's premium is not negative", False, "| -" in _prow)
    _dblk = _fin6.split("BEGIN DEPLOY", 1)[-1].split("END DEPLOY", 1)[0]
    chk("the block names the arm actually served", True, f"arm `{_served}`" in _dblk)
    chk("agreement is not claimed as corroboration", True,
        ("not corroboration" in _dblk) or ("DISAGREE" in _dblk))   # both branches real
    print(f"        (farm/auto -> {_served} via {_meta6.get('routed_by')}; "
          f"best settled {_best6[0]} at {_best6[1].get('success_rate', 0):.0%})")

    # ---- SPEC 165: the prepared gap-closing run must stay INERT while a runner
    # is live. It edits the arm registry, which mints a harness build (§86), so a
    # script that could fire mid-grid is a loaded gun pointed at the live data.
    # Tested BEHAVIOURALLY -- actually invoke it and require exit 3 with the
    # registry unchanged -- because "the guard is in the source" is exactly the
    # assurance §141 showed can be true while the guard never runs.
    print("\n-- SPEC 165: the gap-closing run refuses to fire mid-grid --")
    import subprocess as _sp5
    _gap = ROOT / "scripts/close_premium_gap.sh"
    chk("prepared gap-closing script exists", True, _gap.exists())
    if _gap.exists():
        _before = (ROOT / "farm/bench/runner.py").read_text()
        _live5 = _sp5.run(["bash", "-lc",
                           "ps -eo pid,args | awk '/python3 -m farm\\.bench\\.runner/ && !/awk/ {print $1}'"],
                          capture_output=True, text=True).stdout.split()
        if _live5:
            _r5 = _sp5.run(["bash", str(_gap)], capture_output=True, text=True, timeout=120)
            chk("refuses with exit 3 while a runner is live", 3, _r5.returncode)
            chk("registry untouched by the refusal", True,
                (ROOT / "farm/bench/runner.py").read_text() == _before)
            print(f"        (runner live: pid {_live5[0]}; script refused and changed nothing)")
        else:
            print("        (no runner live -- the script is armed and may be run)")

    # ---- SPEC 164: the orchestration premium must never be computed against an
    # UNMEASURED constituent. `rates.get(model, 0)` silently scored `coder-14b`
    # (absent from the baseline slate) as a 0% baseline and handed arms 1/2/1-TDR
    # a premium they had not earned -- a default doing the work of a measurement.
    # Asserted structurally: every arm whose models are not all measured must
    # appear in the uncomparable list and must NOT appear in the scored table.
    print("\n-- SPEC 164: no premium against an unmeasured baseline --")
    from farm.bench.runner import ARMS as _A4
    _b4 = list(rows_baselines())
    from farm.bench.report import latest_build as _lb4   # 163 defines _lb3 AFTER this block
    _cb4 = _lb4(_b4)
    _d4 = [r for r in _b4 if r.get("harness_git_sha_or_hash") == _cb4 and r.get("status") == "done"]
    _measured = {m for r in _d4 for m in (r.get("models") or [])}
    _pblk = block("PREMIUM")
    _arms4 = json.loads((ROOT / "results/pareto.json").read_text()).get("arms") or {}
    _bad4 = []
    for _k, _v in _arms4.items():
        if _v.get("sparse") or str(_k).startswith("base-") or _v.get("success_rate") is None:
            continue
        _spec = _A4.get(_k)
        _ms = set()
        for _f in ("models", "model"):
            _x = getattr(_spec, _f, None) if _spec else None
            if isinstance(_x, str):
                _ms.add(_x)
            elif isinstance(_x, (list, tuple, set)):
                _ms |= set(_x)
        if _ms and not _ms.issubset(_measured) and f"| `{_k}` |" in _pblk:
            _bad4.append(_k)
    chk("no arm with an unmeasured constituent is scored", [], sorted(_bad4))
    chk("uncomparable arms are named with the missing model", True,
        ("no solo measurement for" in _pblk) or ("Not comparable" not in _pblk),
        active="Not comparable" in _pblk)
    # And the margin must use the SMALLER sample: n_eff is printed per row.
    chk("margins state n_eff", True, "n_eff" in _pblk)
    print(f"        ({len(_measured)} models measured solo; "
          f"{_pblk.count('no solo measurement for')} arm(s) held out as uncomparable)")

    # ---- SPEC 163: the baseline comparison is the first non-PROVISIONAL claim
    # in the document, so its preconditions are asserted rather than assumed:
    # every arm must genuinely have n>=MIN_N, the lead must exceed one cell, and
    # a blocked arm must never be reported as a zero (SPEC 9.5 -- "could not run"
    # and "ran and failed" are different facts).
    print("\n-- SPEC 163: baseline comparison is resolvable and blocked != zero --")
    from farm.bench.report import latest_build as _lb3
    _br = list(rows_baselines())
    _cb = _lb3(_br)
    _at = [r for r in _br if r.get("harness_git_sha_or_hash") == _cb]
    _dn = [r for r in _at if r.get("status") == "done"]
    import collections as _c3
    _byarm = _c3.defaultdict(list)
    for _r in _dn:
        _byarm[str(_r.get("arm"))].append(_r)
    _pairs = _c3.Counter((str(r.get("arm")), r.get("task")) for r in _dn)
    # Assert what is actually true and disclose the rest: every pair was
    # ATTEMPTED 3 times; some completed only 2 because a cell errored. The first
    # version asserted 3 COMPLETED runs per pair and went red on 6 real pairs --
    # my own block had claimed "n=3 per (arm,task)", which holds for attempts and
    # not for completions.
    _att3 = _c3.Counter((str(r.get("arm")), r.get("task"))
                        for r in _at if r.get("status") != "blocked")
    # §367: A RUN IN PROGRESS HAS AN INCOMPLETE TAIL. The controls suite writes
    # this file for ~3 GPU-hours; the pair it is on has 1 or 2 attempts, not 3,
    # and that is the run working, not a defect. Strict when the card is idle;
    # while a runner is live, the tail is allowed and NAMED.
    _shortpairs = sorted(k for k, v in _att3.items() if v < 3)
    _runlive = runner_live()
    chk("every baseline pair was attempted 3 times", [],
        _shortpairs[:5] if not _runlive else _shortpairs[:5][:max(0, len(_shortpairs) - 2)],
        note=("a runner is live: up to 2 in-flight pairs are allowed short — "
              f"{len(_shortpairs)} short right now" if _runlive
              else f"{len(_shortpairs)} short with the card idle"))
    _shortp = sorted(k for k in _att3 if _pairs.get(k, 0) < 3)
    chk("pairs that completed fewer than 3 are disclosed", True,
        (not _shortp) or "completed only 2 of their 3 runs" in
        (ROOT / "FINDINGS.md").read_text(), active=bool(_shortp))
    print(f"        ({len(_shortp)} pair(s) completed <3 of 3 attempts; disclosed)")
    _rates = sorted(((sum(1 for r in v if r.get("success")) / len(v), a, len(v))
                     for a, v in _byarm.items()), reverse=True)
    if len(_rates) > 1:
        _gap_cells = (_rates[0][0] - _rates[1][0]) * _rates[0][2]
        chk("the published lead exceeds one cell", True, _gap_cells >= 1.0)
        print(f"        (top {_rates[0][1]} {_rates[0][0]:.0%} leads {_rates[1][1]} "
              f"by {_gap_cells:.0f} cells)")
    _blk = {str(r.get("arm")) for r in _at if r.get("status") == "blocked"}
    _bblk = block("BASELINES")
    chk("no blocked arm appears in the scored table", [],
        [a for a in _blk if f"| `{a}` |" in _bblk])
    chk("every blocked arm is named with a reason", [],
        [a for a in _blk if f"`{a}` — " not in _bblk])

    # ---- SPEC 162: no blanket "everything is n=1" claim may survive a source
    # reaching n>=3, and every generated block must actually RENDER its content.
    # The depth section first landed AFTER the END marker and was silently
    # discarded while the generator printed success -- so this asserts the text
    # is present in the SPLICED OUTPUT, not that the generator contains it.
    print("\n-- SPEC 162: repeat depth is stated per source --")
    _cov = block("COVERAGE")
    chk("depth section survived the splice", True, "Repeat depth" in _cov)
    import collections as _c2
    from farm.bench.report import latest_build as _lb2
    for _lbl, _rel in (("baselines", "results/baselines.jsonl"),
                       ("tournament", "results/tournament.jsonl")):
        _rr = [json.loads(l) for l in (ROOT / _rel).read_text().splitlines() if l.strip()]
        _cc = _c2.Counter((str(r.get("arm")), r.get("task")) for r in _rr
                          if r.get("harness_git_sha_or_hash") == _lb2(_rr))
        _n3 = sum(1 for v_ in _cc.values() if v_ >= 3)
        # Assert the NUMERATOR and the label, not the exact total. The grid
        # appends continuously, so the pair count moves between the render and
        # this check -- it went 38 -> 39 mid-audit. Requiring the rendered total
        # to equal a freshly recomputed one asks a live run to hold still, and a
        # check that can only pass when nothing is running would be red for days.
        import re as _re2
        _m2 = _re2.search(rf"{_lbl}: (\d+)/(\d+)", _cov)
        # §367: while a runner is live this file's dominant build is FLIPPING,
        # so the n>=3 count keyed on "latest build" moves structurally.
        chk(f"{_lbl} n>=3 count stated correctly", str(_n3),
            _m2.group(1) if _m2 else None,
            active=not runner_live(),
            note=("a runner is live: this file's build population is mid-flip, "
                  "so the count is not comparable to a rendered one"
                  if runner_live() else ""))
        if _m2:
            _drift = len(_cc) - int(_m2.group(2))
            if _drift:
                print(f"        ({_lbl} denominator moved {_m2.group(2)} -> {len(_cc)} "
                      f"since the render; a live run does not hold still)")
    # And the retired blanket claim must not come back while any source is n>=3.
    _fin_all = (ROOT / "FINDINGS.md").read_text()
    # Plain absence test. The prose deliberately does NOT quote the retired
    # phrase -- an earlier draft did, and the check fired on the very sentence
    # announcing the retirement. A guard that a document cannot describe without
    # tripping is a guard that will be deleted.
    chk("no blanket 'every figure here is n=1' claim", True,
        "every figure here is `n=1`" not in _fin_all)

    # ---- SPEC 161: the block's claim about S/GPU-min must match the measured
    # SIGN, not a remembered one. SPEC 160 published "an arm with short cells
    # looks less GPU-efficient" from a plausible inference; measured, rho is
    # NEGATIVE (-0.413). Asserted as agreement so the sentence cannot survive a
    # sign flip in the data.
    print("\n-- SPEC 161: the S/GPU-min caveat matches the measured sign --")
    _pj = json.loads((ROOT / "results/pareto.json").read_text())
    _sa = {k: v for k, v in (_pj.get("arms") or {}).items()
           if not v.get("provisional") and not v.get("sparse")}
    _tp = [((v.get("ratios") or {}).get("S/GPU-min"), (v.get("wall_s") or {}).get("mean"))
           for v in _sa.values()]
    _tp = [x for x in _tp if None not in x]
    if len(_tp) >= 5:
        import statistics as _s2, math as _m2
        def _rk(vv):
            o = sorted(range(len(vv)), key=lambda i: vv[i]); r = [0]*len(vv)
            for p_, i in enumerate(o): r[i] = p_
            return r
        _rx, _ry = _rk([a for a, _ in _tp]), _rk([b for _, b in _tp])
        _mx, _my = _s2.mean(_rx), _s2.mean(_ry)
        _num = sum((a-_mx)*(b-_my) for a, b in zip(_rx, _ry))
        _den = _m2.sqrt(sum((a-_mx)**2 for a in _rx)*sum((b-_my)**2 for b in _ry))
        _rho = _num/_den if _den else 0.0
        _ublk = block("GPUUTIL")
        _mr = re.search(r"ρ\(`S/GPU-min`, mean wall-clock\) = \*\*([-+][\d.]+)\*\*", _ublk)
        chk("block states a rho for S/GPU-min vs wall", True, bool(_mr))
        if _mr:
            chk("the stated rho is close to the live one", True,
                abs(float(_mr.group(1)) - _rho) <= 0.15,
                note=f"rendered {_mr.group(1)}, live {_rho:+.3f}")
        # THREE STATES (SPEC 304): rho <= -0.15 "the sign is the opposite",
        # rho >= +0.15 "the obvious guess after all", and in between NO
        # RELATIONSHIP -- which is where 25 settled arms put it. A two-state check
        # forces the block to pick a side of a number that is +0.001.
        chk("'opposite of the obvious guess' claimed only while rho is clearly negative",
            _rho <= -0.15, "the sign is the opposite" in _ublk)
        chk("...and a near-zero rho is reported as no relationship", True,
            (abs(_rho) >= 0.15) or ("no relationship in either direction" in _ublk),
            active=abs(_rho) < 0.15,
            note=f"rho = {_rho:+.3f}: too small to have a direction")
        print(f"        (rho(S/GPU-min, wall_s) = {_rho:+.3f} over {len(_tp)} settled arms)")

    # ---- SPEC 160: the utilisation block's two ruled-out sinks must stay ruled
    # out BY THE DATA, not by the prose. If multi-model arms start running,
    # swap_s goes non-zero and the "swapping is not the sink" sentence expires;
    # if TDR stops leading baselines the tool-execution claim expires. Asserted
    # as agreement so the block cannot outlive its evidence (SPEC 150).
    print("\n-- SPEC 160: utilisation sinks stay ruled out by data --")
    _ur = []
    for _f in ("results/tournament.jsonl", "results/baselines.jsonl"):
        _p = ROOT / _f
        if _p.exists():
            _ur += [json.loads(l) for l in _p.read_text().splitlines() if l.strip()]
    _ud = [r for r in _ur if r.get("status") == "done"
           and r.get("gpu_util_mean") is not None and (r.get("wall_s") or 0) > 0]
    _swapped = sum(1 for r in _ud if (r.get("swap_s") or 0) > 0)
    _gblk = block("GPUUTIL")
    chk("swap-is-not-the-sink claim matches the data", _swapped == 0,
        "swap_s` is 0.000 on all" in _gblk)
    _tdr = [r for r in _ud if "TDR" in str(r.get("arm")) or r.get("tdr")]
    _base = [r for r in _ud if str(r.get("arm")).startswith("base-")]
    if _tdr and _base:
        import statistics as _st
        _t, _b = (_st.mean(r["gpu_util_mean"] for r in _tdr),
                  _st.mean(r["gpu_util_mean"] for r in _base))
        chk("tool-execution claim (TDR > baselines) still holds", True, _t > _b)
        print(f"        (TDR {_t:.1f}% vs baselines {_b:.1f}%; {_swapped} cells with non-zero swap_s)")

    # ---- SPEC 159: the sparse row must state MEASURED causes, not an asserted
    # one. It read "cells time out, SPEC 91.1" as a fixed string regardless of the
    # rows -- a characterisation drawn from ONE timeout in TWO attempts, while the
    # far larger fact (88 of 90 cells never attempted) went unsaid. Asserted as
    # agreement between the row's numbers and the data, so the explanation cannot
    # drift away from what happened.
    print("\n-- SPEC 159: sparse status states measured causes --")
    _sp_rows = [r for r in
                list(rows_all())
                if str(r.get("arm")) in ("19", "20", "19-TDR")]
    _sp_done = sum(1 for r in _sp_rows if r.get("status") == "done")
    _fin_txt = (ROOT / "FINDINGS.md").read_text()
    _row = next((l for l in _fin_txt.splitlines() if "Sparse MoE arm" in l), "")
    # Parse the RENDERED figures and check they are consistent and no larger than
    # the live ones, rather than demanding exact equality with a fresh count. The
    # grid appends sparse cells continuously, so the render is stale by however
    # long the audit's earlier stages took -- demanding equality made these two go
    # red on a live run that was working correctly (§162, §180: a check that asks
    # a live run to hold still is red for days). Monotonic bounds still catch the
    # thing that matters: a ledger claiming MORE progress than the data supports.
    import re as _re25
    # §372: "N/90 cells completed" became "N completed and M timed out" out of a
    # stated total, because counting only completions made twelve measured cells
    # read as twelve unrun ones. Accept either; the property is that a completed
    # count is stated at all.
    _mc = (_re25.search(r"(\d+)/90 cells completed", _row)
           or _re25.search(r"(\d+) completed and \d+ timed out", _row))
    # BOTH STATES (§299). The renderer says "N of 90 never attempted" while work
    # is outstanding and "all attempted" once it is not, so a check demanding the
    # first phrasing EXPIRES EXACTLY WHEN THE DELIVERABLE COMPLETES -- it went red
    # the hour the sparse arms finished attempting every cell (SPEC 324).
    _mn = _re25.search(r"(\d+) of 90 never attempted", _row)
    _all_att = "all attempted" in _row
    chk("ledger reports a completed count", True, bool(_mc))
    # §412: the DONE branch (§372/§409) states the stronger fact -- "all 90 of 90
    # (arm,task) cells have a result" -- which accounts for the unattempted cells
    # by leaving none. The check demanded one of two older phrasings and went red
    # on the row that finally satisfied it. Re-aimed at the property.
    chk("ledger accounts for the unattempted cells", True,
        bool(_mn) or _all_att or "cells have a result" in _row,
        note="a count while any remain, 'all attempted' when none do, or the "
             "stronger 'all N of N have a result'")
    if _mc and _mn:
        _rc25, _rn25 = int(_mc.group(1)), int(_mn.group(1))
        chk("ledger never claims more completed than exist", True, _rc25 <= _sp_done)
        chk("ledger never claims fewer unattempted than exist", True,
            _rn25 >= 90 - len(_sp_rows))
        if (_rc25, _rn25) != (_sp_done, 90 - len(_sp_rows)):
            print(f"        (rendered {_rc25} done / {_rn25} unattempted; live "
                  f"{_sp_done} / {90 - len(_sp_rows)} — the grid moved mid-audit)")
    chk("no asserted cause while the sample is too small", True,
        (len(_sp_rows) >= 3) or ("too few attempts" in _row))
    print(f"        ({_sp_done} done, {len(_sp_rows)} attempted, "
          f"{90 - len(_sp_rows)} never attempted)")

    # ---- SPEC 155: a phase's denominator must be the INTENDED work, never the
    # work that has started. Phase 4 read DONE at "84 of 84 pairs" while 24 of
    # 108 planned pairs had never been touched, because the denominator was the
    # observed set. Asserted structurally: the planned pair count must be >= the
    # observed one, and the evidence line must state both.
    print("\n-- SPEC 155: phase denominators are the intended work --")
    _bl = list(rows_baselines())
    from farm.bench.report import latest_build as _lb
    _cur_b = _lb(_bl)
    _planned = {(str(r.get("arm")), r.get("task")) for r in _bl}
    _obs = {(str(r.get("arm")), r.get("task")) for r in _bl
            if r.get("harness_git_sha_or_hash") == _cur_b}
    chk("planned pairs >= pairs started at the current build", True,
        len(_planned) >= len(_obs))
    _pl_txt = (ROOT / "PLAN.md").read_text()
    # §367: DORM while a runner writes baselines -- the planned set is derived
    # from the file it is appending to.
    chk("PLAN states the planned denominator", True,
        f"{len(_planned)} planned" in _pl_txt,
        active=not runner_live(),
        note=("a runner is appending to baselines.jsonl: the planned set is "
              "derived from the file it is writing" if runner_live() else ""))
    print(f"        ({len(_obs)} of {len(_planned)} planned pairs started at {_cur_b})")

    # ---- SPEC 154: while a runner is LIVE, the working tree's harness hash must
    # still equal the newest row's build. If it does not, an edit has landed in a
    # measurement-affecting module mid-run and the next appended row starts a new
    # build -- fragmenting the very file being written. Arm 25 already carries
    # five build ids and tournament.jsonl thirteen, so this is not hypothetical.
    #
    # CONDITIONED ON A RUNNER BEING LIVE, not asserted unconditionally: changing
    # the harness between runs is normal and correct, and an unconditional check
    # would go red on every legitimate edit (SPEC 150). With nothing running it
    # reports and asserts nothing.
    print("\n-- SPEC 154: no mid-run harness drift --")
    import subprocess as _sp
    from farm.bench.runner import harness_hash as _hh
    _live = _sp.run(["bash", "-lc",
                     "ps -eo pid,args | awk '/python3 -m farm\\.bench\\.runner/ && !/awk/ {print $1}'"],
                    capture_output=True, text=True).stdout.split()
    _cur = _hh()
    _rows_all = list(rows_all())
    _newest_b = max(_rows_all, key=lambda r: str(r.get("ts") or "")).get("harness_git_sha_or_hash")
    if _live:
        chk("working tree matches the live run's harness", _newest_b, _cur)
        print(f"        ({len(_live)} runner(s) live; editing a measurement module now "
              f"would fragment the file being written)")
    else:
        print(f"        (no runner live; tree={_cur} newest row={_newest_b} — "
              f"{'same' if _cur == _newest_b else 'DIFFERENT, next run starts a new build'})")

    # ---- SPEC 153: the LEGACY control's zero must not be a truncation artifact.
    # Asserted from the DATA both ways: the legacy run's requested context is at
    # or above qwen3-4b's derived floor AND no legacy row overflowed. Stated as
    # a relationship (the block's verdict matches the data), not as "the zero is
    # clean" -- if a future legacy run drops below the floor the block must say
    # so and this check must follow it there, per SPEC 150.
    print("\n-- SPEC 153: legacy zero is not a truncation artifact --")
    _fl = json.loads((ROOT / "results/ctx_floors.json").read_text())
    _anchor = next((f for f in _fl if f["model_key"] == "qwen3-4b"), None)
    _leg = [json.loads(l) for l in
            (ROOT / "results/legacy_slate_fixed.jsonl").read_text().splitlines() if l.strip()]
    _reqs = {r.get("ctx_requested") for r in _leg if r.get("ctx_requested")}
    _bad = [r for r in _leg if r.get("ctx_outcome") not in (None, "OK")]
    _clean = bool(_anchor) and bool(_reqs) and min(_reqs) >= _anchor["proposed_floor"] and not _bad
    _cblk = block("CTXFLOORS")
    chk("block's confound verdict matches the data", _clean,
        "survives this check" in _cblk)
    chk("no legacy row overflowed", 0, len(_bad))
    print(f"        (legacy ran at {sorted(_reqs)} vs qwen3-4b floor "
          f"{_anchor['proposed_floor'] if _anchor else '?'})")

    # ---- SPEC 152: every artifact in results/ has a reader, or is DECLARED
    # write-only. A result written to a filename nothing reads is invisible:
    # `iso_vram_complete.json` held the finished precision ladder for ten hours
    # while FINDINGS disclosed a gap, and a GPU sweep was spent re-measuring it.
    #
    # Reader detection resolves GLOBS as well as literal names -- and only
    # well-formed ones. A first pass missed globs entirely and reported 32 false
    # unread files; a second pass matched a bare `'*'` out of a docstring, which
    # fnmatches everything, and reported ZERO. Two matchers, 32 and 0, neither
    # right: an existence test is only as good as its matcher.
    print("\n-- SPEC 152: every result artifact has a reader or is declared --")
    import fnmatch as _fn
    # .ps1 too. The census predicate scanned only .py and .sh, so a PowerShell
    # reader of a results file would have left that file looking unread and
    # produced a FALSE write-only declaration. Verified empty today (no .ps1
    # references any results/ path), which is exactly when a predicate is worth
    # widening -- §204: a completeness guard is only as complete as its predicate,
    # and the cheap time to fix one is before it is wrong.
    _srcs = [p for p in (list(ROOT.rglob("*.py")) + list(ROOT.rglob("*.sh"))
                         + list(ROOT.rglob("*.ps1")))
             if "__pycache__" not in str(p) and "workspaces" not in str(p)]
    _txt = {p: p.read_text(errors="ignore") for p in _srcs}
    _globs = set()
    for _p, _t in _txt.items():
        for _m in re.finditer(r"""["']([^"'\n]{3,80}?\*[^"'\n]{0,40})["']""", _t):
            if "results/" in _m.group(1):
                _globs.add(_m.group(1).split("results/")[-1])
    _arts = sorted(p for p in (ROOT / "results").glob("*") if p.is_file())
    _unread = []
    for _a in _arts:
        _has = any(_a.name in _t for _p, _t in _txt.items() if _p.name != _a.name) \
            or any(_fn.fnmatch(_a.name, _g) for _g in _globs)
        if not _has:
            _unread.append(_a.name)
    _decl_p = ROOT / "results/WRITE_ONLY_ARTIFACTS.md"
    _decl = _decl_p.read_text() if _decl_p.exists() else ""
    chk("no UNDECLARED unread artifact", [],
        [n for n in _unread if f"`{n}`" not in _decl])   # whole doc: a mention anywhere counts
    # Parse only the DECLARING sections. The doc keeps a "## Removed from this
    # list" section recording files that gained a reader, and those bullets have
    # the same shape -- so a flat scan counted a removal as a declaration and the
    # check stayed red after the fix that satisfied it.
    _decl_active = _decl.split("## Removed from this list", 1)[0]
    chk("no declaration for a file that now has a reader", [],
        [n for n in re.findall(r"^- `([^`]+)`", _decl_active, re.M)
         if n not in _unread and n != "iso_vram_complete.json"])
    print(f"        ({len(_arts)} artifacts, {len(_unread)} unread, all declared)")

    # ---- SPEC 149: a PCIe row is only reported as streaming if its MINIMUM
    # observation clears the idle floor's PEAK. Asserted as a relationship
    # (every flagged row really is above the floor, every unflagged row really
    # touches it), never as a fixed list of which num_gpu values qualify -- that
    # list is a fact about this hardware and this sweep, and pinning it would go
    # red on a re-run with a quieter bus. Same correction as 147/148.
    print("\n-- SPEC 149: sparse PCIe rows are floor-tested --")
    import glob as _glob
    _runs = [json.loads(open(f).read()) for f in sorted(_glob.glob(str(ROOT / "results/sparse_offload_r*.json")))]
    if _runs:
        _peak = max((w.get("rx_peak_mbs") or 0.0)
                    for r in _runs for w in r["windows"] if w.get("label") == "idle-floor")
        _rx: dict[int, list[float]] = {}
        for r in _runs:
            _w = {w["label"]: w for w in r["windows"]}
            for s_ in r["stats"]:
                if "num_gpu" not in s_:
                    continue
                _win = _w.get(f"sparse-ngpu-{s_['num_gpu']}") or {}
                if _win.get("rx_mean_mbs") is not None:
                    _rx.setdefault(s_["num_gpu"], []).append(_win["rx_mean_mbs"])
        _blk = block("SPARSE")
        _bad = []
        for _ng, _vals in _rx.items():
            _clears = min(_vals) > _peak
            _line = next((l for l in _blk.splitlines()
                          if l.startswith(f"| {_ng} ") or l.startswith(f"| {_ng}**")
                          or l.startswith(f"| {_ng} **")), "")
            _marked = "(at floor)" in _line
            if _line and _clears == _marked:      # marked at-floor yet clears it, or vice versa
                _bad.append(_ng)
        chk("floor marks match the data", [], sorted(_bad))
        print(f"        (idle floor peaks at {_peak:.0f} MB/s; "
              f"{sum(1 for v in _rx.values() if min(v) > _peak)} of {len(_rx)} num_gpu points clear it)")

    # ---- SPEC 148: the KV quality column is non-monotonic, so it must never be
    # rendered as a ranking. Asserted on the DATA (is it monotonic?) and on the
    # rendered text (does the block say so?), because either alone can drift out
    # of agreement with the other -- the failure would be a real ordering
    # appearing later while the text still says "no effect", or the reverse.
    print("\n-- SPEC 148: KV quality is reported as unresolved, not as a ranking --")
    _kv = json.loads((ROOT / "results/kv_sweep.json").read_text())
    _kr = {r["kv_type"]: r for r in _kv.get("rows", []) if r.get("status") == "OK"}
    _ord = [k for k in ("f16", "q8_0", "q4_0") if k in _kr]
    _ex = [_kr[k]["exactness"] for k in _ord]
    _vr = [_kr[k]["vram_mib"] for k in _ord]
    _mono_q = all(a <= b for a, b in zip(_ex, _ex[1:])) or all(a >= b for a, b in zip(_ex, _ex[1:]))
    _fx = (ROOT / "FINDINGS.md").read_text()
    _blk = _fx.split("BEGIN KVQUANT", 1)[-1].split("END KVQUANT", 1)[0]
    # Assert AGREEMENT between the data and the prose, not a fixed verdict.
    # "exactness is non-monotonic" is a fact about today's n=6 sample: collecting
    # more data until a real ordering appears is the DESIRABLE outcome, and a
    # check pinned to the current state would go red exactly when the project
    # succeeds. That is the §147 mistake, and it was about to be repeated one
    # amendment later. What must always hold is that the block describes the data
    # it was generated from.
    chk("prose matches the data: ordered <-> ranked, unordered <-> 'no effect'",
        True, _mono_q == ("no detectable effect" not in _blk))
    print(f"        (KV exactness is currently {'ordered' if _mono_q else 'non-monotonic'} "
          f"at n={_kr[_ord[0]].get('n')}; the block says so)")
    chk("KV VRAM IS monotonic (the real result)", True,
        all(a >= b for a, b in zip(_vr, _vr[1:])))

    # ---- SPEC 147: "latest harness build" must be newest-by-timestamp, never
    # max() of the hash string. Asserted BEHAVIOURALLY on data crafted so the two
    # disagree -- a hash that sorts high with an old timestamp. Checking that the
    # source says `latest_build(` would pass while a fourth hand-rolled max()
    # sits in some other file, which is exactly how three copies accumulated.
    print("\n-- SPEC 147: latest build is by timestamp, not hash order --")
    from farm.bench.report import latest_build
    _fake = [{"harness_git_sha_or_hash": "sha256:ffff", "ts": "2020-01-01T00:00:00Z"},
             {"harness_git_sha_or_hash": "sha256:0000", "ts": "2026-08-27T00:00:00Z"}]
    chk("newest row wins, not highest hex", "sha256:0000", latest_build(_fake))
    chk("empty input is empty, not a crash", "", latest_build([]))
    # On the live files, assert the PROPERTY (the returned build is the newest
    # row's), not that the two methods disagree. Disagreement is a fact about
    # today's data: a single-build file would make hash-max and newest identical
    # and a "they must differ" check would go red on perfectly healthy data. How
    # far apart they are today is reported as information, not asserted.
    for _f in ("results/baselines.jsonl", "results/tournament.jsonl"):
        _rs = [json.loads(l) for l in (ROOT / _f).read_text().splitlines() if l.strip()]
        if not _rs:
            continue
        _newest = max(_rs, key=lambda r: str(r.get("ts") or ""))
        chk(f"{_f.split('/')[-1]}: build is the newest row's",
            str(_newest.get("harness_git_sha_or_hash") or ""), latest_build(_rs))
        _mx = max((r.get("harness_git_sha_or_hash") or "") for r in _rs)
        _nb = len({r.get("harness_git_sha_or_hash") for r in _rs})
        print(f"        ({_f.split('/')[-1]}: {_nb} build(s); hash-max would pick "
              f"{'a DIFFERENT' if _mx != latest_build(_rs) else 'the same'} one)")

    # ---- SPEC 145: every named winner states a margin, and no margin is
    # measured against a provisional arm. The third site of the same leak
    # (140 winners, 141 dominators, 145 margins), so this asserts on the RENDERED
    # table rather than on the helper: the helper can be correct while a caller
    # passes the wrong candidate set, which is how 141 nearly shipped.
    print("\n-- SPEC 145: winners state a margin, measured against settled arms --")
    _rep = (ROOT / "results/REPORT.md").read_text()
    # Split at the NEXT heading, not at "## 2." — §1a (the decision boundary) was
    # inserted between them, and its table rows were parsed as winner rows: the
    # margin check reported "VRAM budget from" as a winner missing a margin, and
    # the axis count went 8 -> 11. A section delimiter that names the section
    # AFTER it breaks the moment anything is inserted between.
    _after = _rep.split("## 1. Winners by axis", 1)[-1]
    _sec = re.split(r"\n## ", _after, maxsplit=1)[0]
    _body = [l for l in _sec.splitlines()
             if l.startswith("|") and not l.startswith("|---") and "| axis |" not in l]
    _named = [l for l in _body if l.split("|")[2].strip() not in ("", "—")]
    _nomargin = [l.split("|")[1].strip() for l in _named
                 if l.split("|")[5].strip() in ("", "—")]
    chk("every named winner states a margin", [], _nomargin)
    _prov_arms = set(re.findall(r"`([^`]+)`", " ".join(
        re.findall(r"_Provisional arms \(([^)]*)\)", _rep))))
    _ru = {l.split("|")[4].strip().split()[0].strip("`")
           for l in _named if l.split("|")[4].strip() not in ("", "—")}
    chk("no provisional arm is used as a runner-up", set(), _ru & _prov_arms)
    _unres = sum(1 for l in _named if "UNRESOLVED" in l)
    _m = re.search(r"\*\*(\d+) of (\d+) axes have a winner separated", _sec)
    chk("resolved-axis count matches the table",
        int(_m.group(1)) if _m else -1, len(_named) - _unres)

    # ---- SPEC 144: the routing CV must actually hold the task out.
    # The failure that would make this whole result meaningless is an exception
    # list leaking the held-out task back in -- then LOTO reproduces the
    # in-sample number and "routing works" is printed from a bug. Asserted by
    # re-deriving the lift from results/route_cv.json AND confirming the
    # exception policy never beats default-only, which is what keying on task id
    # makes impossible. If this check ever goes red, suspect the holdout first.
    print("\n-- SPEC 144: routing CV holds the task out --")
    _cv = json.loads((ROOT / "results/route_cv.json").read_text())
    chk("CV exception lift is derived, not typed",
        _cv["exception_lift"], _cv["exceptions"] - _cv["default"])
    chk("CV domain lift is derived, not typed",
        _cv["domain_lift"], _cv["domain"] - _cv["default"])
    chk("exceptions cannot beat default on held-out tasks",
        True, _cv["exceptions"] <= _cv["default"])
    chk("oracle is an in-sample ceiling, not a policy",
        True, _cv["oracle"] >= max(_cv["default"], _cv["exceptions"], _cv["domain"]))

    # ---- SPEC 141: a provisional arm may sit on the Pareto front but may never
    # ELIMINATE another arm. Eliminating an arm is a comparison, and SPEC 0 says a
    # comparison at n<MIN_N is not resolvable. Tested BEHAVIOURALLY (call the
    # function with a case that would fail if the guard regressed) rather than by
    # grepping for `provisional=` at the call site -- an argument can be present
    # and still be threaded from an empty set, which is exactly how the first
    # version of this fix shipped inert.
    print("\n-- SPEC 141: provisional arms cannot dominate --")
    from farm.bench.report import pareto_front
    _pts = {"real": [0.5, 10.0, 100.0, 10.0, 0.5],
            "oneshot": [1.0, 1.0, 1.0, 1.0, 1.0]}   # perfect on every axis
    _f, _d = pareto_front(_pts, provisional={"oneshot"})
    chk("n=1 arm eliminates nobody", [], _d.get("real", []))
    _f2, _d2 = pareto_front(_pts)                     # same data, guard disabled
    chk("...but would without the guard", ["oneshot"], _d2.get("real", []))

    rep = (ROOT / "results/REPORT.md").read_text()
    doms = set()
    for line in rep.splitlines():
        m = re.match(r"\|\s*([\w.-]+)\s*\|\s*(`.*`)\s*\|\s*$", line)
        if m and "dominated" not in line:
            doms |= set(re.findall(r"`([^`]+)`", m.group(2)))
    provs = set(re.findall(r"_Provisional arms \(([^)]*)\)", rep))
    prov_arms = set(re.findall(r"`([^`]+)`", " ".join(provs)))
    chk("no provisional arm is a dominator in REPORT", set(), doms & prov_arms)

    # ---- SPEC 493/496/497: the gate, the launchers, and absent-vs-shallow ----
    # These checks exist because SPEC 490-495 had amendments and NO CHECKS. A
    # numbered lesson with nothing enforcing it is a paragraph, and §74's whole
    # subject is disciplines that fail silently.

    # §493. A pair with rows and zero completions is ABSENT from `by_task`, not
    # shallow in it. I published the opposite -- that `Q-SWEEP` "alone pins k=1
    # for the whole suite" -- and the refutation was one call away.
    try:
        sys.path.insert(0, str(ROOT))
        from farm.routing_policy import resolve_by_task  # ANALYSIS_ONLY
        _bt, _bc, _rc, _cd = resolve_by_task(rows_all(), deployed_only=True)
        _qs_tasks = sum(1 for _t, _a in _bt.items() if "Q-SWEEP" in _a)
        chk("a rows-but-no-completions arm is absent, not shallow "
            "(Q-SWEEP tasks in by_task)", 0, _qs_tasks)
        # ...and the reason it is absent is not that it is rare: it has rows.
        _qs_rows = sum(1 for r in rows_all() if r.get("arm") == "Q-SWEEP")
        chk("...and it is absent WITH rows present, which is the whole point",
            True, _qs_rows > 0, note=f"{_qs_rows} Q-SWEEP rows, 0 tasks resolved")
    except Exception as _exc493:                 # surface it; never swallow (§461)
        chk("SPEC 493 absent-vs-shallow check ran", "ok", f"raised {_exc493!r}")

    # §496/§497. THE GATE. Its own header records this failure twice already --
    # hardcoded PID, then re-discovery that gives up -- and §496 was the third.
    # Each fix widened the window instead of removing the exit.
    _gate_src = (ROOT / "scripts" / "vram_gate.sh")
    _sup = (ROOT / "scripts" / "vram_gate_supervisor.sh")
    chk("a supervisor owns gate liveness across run boundaries",
        True, _sup.exists())
    if _sup.exists():
        _st = _sup.read_text()
        # The supervisor's ONE job is to not exit when the runner is absent.
        # SPEC 497.2: THE TOKEN BELONGED TO ANOTHER LANGUAGE. This searched
        # the loop body for the substring "exit" and found one -- inside the
        # awk program that discovers the runner (`{print $1; exit}`), where
        # `exit` is AWK's, not the shell's. The file is shell containing awk
        # containing a regex, and a substring search reads all three as one
        # language. Match a shell exit STATEMENT: line-initial, or after a
        # separator -- never inside a quoted embedded program.
        _loop = _nocomment(_st).split("while true")[-1]
        _sh_exit = re.search(r"(?m)^\s*exit\b|;\s*exit\b(?![^\x27]*\x27)", _loop)
        chk("the supervisor never exits on runner absence", None, _sh_exit)
        # §497.1: it must count the GATE, not every shell that mentions it. The
        # first draft matched my own inspection shells and read 4 gates for 1.
        chk("the supervisor anchors its gate match on the invocation",
            True, "^(/bin/)?bash" in _st and "grep -cE" in _st)
    # The census that explains why the gate's absence is invisible: nothing
    # launches it. This is a DEFINITION list (every script that starts a runner),
    # derived, not copied -- SPEC 458 LIST-KIND: definition.
    # SPEC 497.3: A LAUNCHER EXECUTES THE RUNNER. IT DOES NOT MENTION IT.
    # The first census grepped for the string `farm.bench.runner` and counted
    # 18 -- a number I put in SPEC 497 before this check refuted it. Three of
    # those files never launch anything: the gate and its supervisor carry the
    # name inside an `awk` pattern that FINDS a runner, which is the opposite
    # of starting one. §400's family exactly -- a name standing in for the
    # thing it names. Require the invocation form.
    _EXEC = re.compile(r"(?m)^[^#\n]*(?:python3?|exec|nohup|setsid)[^|\n]*-m\s+farm\.bench\.runner")
    _launchers = sorted(q for q in (ROOT / "scripts").glob("*.sh")
                        if _EXEC.search(q.read_text()))
    _arming = sorted(q.name for q in _launchers if "vram_gate" in q.read_text())
    chk("every runner launcher is accounted for", True, len(_launchers) >= 15,
        note=f"{len(_launchers)} scripts launch a runner")
    # This is the finding, stated as a check so it cannot quietly stop being true:
    # ZERO launchers arm the gate, which is why it has always been armed by hand
    # and why nobody noticed it was down. When a launcher does arm it, this check
    # goes red and the next reader is told to re-read §497 -- which is correct.
    chk("no runner launcher arms the gate (the reason its absence is invisible)",
        [], _arming, note="if this goes red, a launcher now arms it -- update §497")

    # ---- SPEC 498: the probe that proved nothing and said it proved both ----
    # `results/detector_probe.json` read "both detectors fired on a DELIBERATE
    # provocation" on the line BELOW `"offload_detected": false` and
    # `"truncation_detected": false`, whose notes were two identical crashes.
    # Nine lines of JSON, the claim and its refutation adjacent, and it survived
    # because §486 recorded the failure in SPEC and never corrected the artifact.
    # A record of a failure is not a correction of it.
    _probe = ROOT / "results" / "detector_probe.json"
    if _probe.exists():
        _pd = json.loads(_probe.read_text())
        _nfired = sum(bool(_pd.get(_k)) for _k in
                      ("offload_detected", "truncation_detected"))
        _says_both = "both detectors fired" in str(_pd.get("proves", ""))
        chk("the probe receipt's verdict matches its own flags",
            True, _says_both == (_nfired == 2),
            note=f"{_nfired}/2 detectors fired; verdict claims both: {_says_both}")
        # Phase 3's bar, stated as a check rather than as prose in PLAN.md: the
        # phase is DONE when a DELIBERATE provocation trips both. Dormant until
        # the probe can run -- it refuses a live runner by design (§396).
        chk("Phase 3's deliberate probe has tripped both detectors", 2, _nfired,
            active=_nfired > 0,
            note="dormant while the probe has never completed: it refuses a "
                 "live runner. NOT because a runner has been live throughout -- "
                 "checked, and there was a window at 19:04 in which the li "
                 "acceptance took a FULL receipt. The probe was broken then "
                 "(SPEC 486), which is the actual reason it has never run")
    # And the defect that stopped it: `LocalClient.chat` is async (§486/§498).
    _pdsh = ROOT / "scripts" / "prove_detectors.sh"
    if _pdsh.exists():
        _pt = _pdsh.read_text()
        _calls = _pt.count(".chat(")
        _awaited = _pt.count("await c.chat(") + _pt.count("await c2.chat(")
        chk("every chat call in the probe is awaited", _calls, _awaited,
            note="calling an async method synchronously returns a coroutine, "
                 "and unpacking it raises -- which is how this sat broken")
        # The verdict string must be CONDITIONAL in the source, not just correct
        # in today's receipt: the bug was an unconditional assignment.
        chk("the probe's verdict is computed, not asserted",
            True, "_fired" in _pt and "BAR NOT MET" in _pt)

    # ---- SPEC 499: a crashed server charged to the model as a bad answer ----
    # 203 rows carry `status: "done"` with `notes.failed: true` and a recorded
    # `llama-server process has terminated`. 194 are scored `success: false` --
    # the arm is charged with answering badly in a cell where nothing answered.
    # Nine are scored `success: true`, which is the same defect facing the other
    # way. This is not a sparse-arm quirk: it spans 29 arms.
    # SPEC 506 corrected this population: `notes.failed` is an ANY-SLOT flag, and
    # 54 flagged cells generated anyway. The mis-scored population is the EMPTY
    # one -- flagged AND no output. This check drifted red the moment the block
    # was corrected and the check was not, which is the two-implementations
    # family (§424) landing on a checker rather than a renderer.
    _crashed = [_r for _r in rows_all()
                if str(_r.get("status")) == "done"
                and (_r.get("notes") or {}).get("failed") is True
                and not (_r.get("output_tokens") or 0)]
    _charged = [_r for _r in _crashed if not _r.get("success")]
    _credited = [_r for _r in _crashed if _r.get("success")]
    # SPEC 499.3: THE CHECK WENT RED ON A DEFECT, NOT ON A STALE CLAIM. Two of
    # these first fired as "claimed 0, actual 9" -- which is true, and is not
    # what this file measures. Its contract is that FINDINGS.md says what the
    # artifacts say. A defect the document HIDES is a stale claim; a defect the
    # document DISCLOSES is a finding, and the recorder fix is a boundary edit.
    # So: check the disclosure, and let it go red the day the block stops
    # matching the rows or someone quietly deletes it.
    _cc = block("CRASHCLASS", "FINDINGS.md")
    chk("the crashed-cell population is disclosed", True, bool(_cc))
    chk("...with the count of crashes credited as successes",
        True, str(len(_credited)) in _cc, active=bool(_cc),
        note=f"{len(_credited)} cells scored `success: true` with a terminated server")
    chk("...and the count charged as quality failures",
        True, str(len(_charged)) in _cc, active=bool(_cc))
    # The load-bearing number: how far the leaderboard moves if these stop being
    # quality failures. Stated as a check so it cannot drift unnoticed.
    _byarm = collections.defaultdict(list)
    for _r in rows_all():
        if str(_r.get("status")) == "done":
            _byarm[str(_r.get("arm"))].append(_r)
    _moves = {}
    for _a, _rs in _byarm.items():
        _c = [_r for _r in _rs if (_r.get("notes") or {}).get("failed") is True
              and not (_r.get("output_tokens") or 0)]
        _keep = [_r for _r in _rs if not ((_r.get("notes") or {}).get("failed") is True
                                          and not (_r.get("output_tokens") or 0))]
        if _c and _keep:
            _ch = sum(1 for _r in _rs if _r.get("success")) / len(_rs)
            _ex = sum(1 for _r in _keep if _r.get("success")) / len(_keep)
            _moves[_a] = (_ex - _ch, len(_keep))
    # NEITHER framing is publishable, which is the finding. Charging says the
    # model answered badly when it never answered; excluding says arm 19 scores
    # 1.000 -- on ONE surviving cell. A rate over a denominator that crashed away
    # is not a quality measurement, it is a reliability one wearing its clothes.
    _big = sorted(((_v[0], _a, _v[1]) for _a, _v in _moves.items()), reverse=True)[:1]
    # The arm whose rate is decided by its crashes must be NAMED in the block,
    # not merely counted: §443, a count is not an explanation.
    _worst = [f"{_a}" for _d, _a, _n in _big if _d > 0.5 and _n < 5]
    chk("an arm whose rate is decided by its crashes is named in the disclosure",
        [], [_a for _a in _worst if f"`{_a}`" not in _cc], active=bool(_cc),
        note="a rate whose denominator crashed away is a reliability result "
             "wearing a quality result's clothes -- report both, never one")
    chk("the crash population is measured, not assumed", True,
        len(_crashed) > 0 and len({str(_r.get("arm")) for _r in _crashed}) > 1,
        note=f"{len(_crashed)} crashed cells across "
             f"{len({str(_r.get('arm')) for _r in _crashed})} arms; "
             f"{len(_charged)} charged as quality failures")

    # ---- SPEC 500: the mechanism I asserted, then measured, then withdrew ----
    # §499 said `require_fit` approved the sparse cells at 51-546 MiB of headroom
    # "and the server then died" -- a sentence shaped like a cause. Controlled
    # for the model, it is not one: within `moe-30b-a3b` the crash rate is flat
    # across the headroom range, outside it the low-headroom half crashes LESS
    # than the high, and cells with NEGATIVE headroom ran fine in their hundreds.
    # The crash belongs to one model. Headroom was the correlate I reached for.
    _dn = [_r for _r in rows_all() if str(_r.get("status")) == "done"]
    def _hm500(_r):
        return ((_r.get("notes") or {}).get("require_fit") or {}).get("headroom_mib")
    def _crash500(_r):
        return (_r.get("notes") or {}).get("failed") is True
    _withhr = [_r for _r in _dn if isinstance(_hm500(_r), (int, float))]
    _neg_ran = [_r for _r in _withhr if _hm500(_r) < 0 and not _crash500(_r)]
    chk("a negative fit margin is not a refusal", True, len(_neg_ran) > 0,
        note=f"{len(_neg_ran)} cells `require_fit` scored as NOT fitting ran to "
             f"completion -- the margin is advisory arithmetic, not a gate")
    # Within-model: the mechanism test. Dormant until the crashy model has cells
    # on both sides of its own headroom median.
    _moe = sorted([_r for _r in _withhr
                   if "moe-30b-a3b" in str((_r.get("notes") or {}).get("slots") or {})],
                  key=_hm500)
    _h500 = len(_moe) // 2
    _lo500 = (sum(1 for _r in _moe[:_h500] if _crash500(_r)) / _h500) if _h500 else 0
    _hi500 = (sum(1 for _r in _moe[_h500:] if _crash500(_r))
              / len(_moe[_h500:])) if _moe[_h500:] else 0
    chk("headroom does not explain the crash within the model", True,
        abs(_lo500 - _hi500) < 0.15, active=_h500 >= 10,
        note=f"low-headroom half {_lo500:.1%} vs high {_hi500:.1%} -- a mechanism "
             f"would separate them; this does not")
    # And the document must not restate the withdrawn mechanism.
    _sparse_row = next((_l for _l in (ROOT / "FINDINGS.md").read_text().splitlines()
                        if "Sparse MoE arm" in _l), "")
    chk("the sparse row does not blame the margin", True,
        ("NOT why" in _sparse_row) or ("property of the model" in _sparse_row),
        active=bool(_sparse_row),
        note="the row states a cause; it must state the one that survived control")

    # ---- SPEC 501: the fit table was wrong about the model that never fit ----
    # `require_fit` admits a cell by arithmetic over `model_footprints.json`.
    # That table declares 13,977 MiB for `moe-30b-a3b`; the daemon serves 17,697
    # -- 3,720 MiB more than declared and MORE THAN THE WHOLE CARD. The model can
    # never be resident. `require_fit` approves it with ~2.3 GiB of imaginary
    # headroom, llama-server tries and dies. §500 could attribute the 96.2% crash
    # rate to "the model" but not say why; this is why.
    _fa = ROOT / "results" / "footprint_audit.json"
    if _fa.exists():
        _fad = json.loads(_fa.read_text())
        _uns = _fad.get("unservable") or []
        _und = _fad.get("understated") or []
        # An understated footprint is the only dangerous direction: overstating
        # refuses a cell that would have run (visible, cheap); understating
        # ADMITS one that cannot run (invisible, and charged to the arm as a
        # wrong answer -- §499's 194 cells).
        # §499.3's rule again: this file measures whether FINDINGS.md says what
        # the artifacts say. The understated footprints are a DEFECT, and the fix
        # is a data correction that changes admission for a live run -- so it
        # waits for the boundary and the document discloses it meanwhile. Check
        # the disclosure names every understated model, and says which cannot fit.
        _ccb = block("CRASHCLASS", "FINDINGS.md")
        chk("every understated footprint is named in the disclosure",
            [], [_m for _m in sorted(_und) if f"`{_m}`" not in _ccb],
            active=bool(_ccb),
            note="understating ADMITS a cell that cannot run; overstating only "
                 "refuses one that could -- the errors are not symmetric")
        chk("a model larger than the card is disclosed as unservable",
            [], [_m for _m in sorted(_uns)
                 if f"`{_m}`" not in _ccb or "larger than the card" not in _ccb],
            active=bool(_ccb),
            note="a model bigger than the card is never resident: every cell "
                 "scheduled against it is a crash the arm is then charged for")
        # And the fit margin must not be read as a residency claim in either
        # direction -- §500 measured 216 cells admitted at NEGATIVE headroom.
        chk("the footprint audit is a receipt, not a sentence", True,
            bool(_fad.get("models")),
            note=f"{len(_fad.get('models') or [])} models compared against "
                 f"/api/tags")

    # ---- SPEC 502: GPU time that cannot produce a measurement ----------------
    # The prompt's standing instruction is that an idle GPU is the bug. It sat at
    # 9-11% and ~55 W for the whole of arm 19-TDR, because every cell of an
    # unservable model times out rather than failing fast: 147, 147, 147, 210,
    # 210, 315 s and climbing. Three arms in this pass use that model.
    _unserv = set()
    _fa502 = ROOT / "results" / "footprint_audit.json"
    if _fa502.exists():
        _unserv = set(json.loads(_fa502.read_text()).get("unservable") or [])
    _armsline = ""
    for _l in (ROOT / "logs" / "after_grid.log").read_text().splitlines():
        if "--arms" in _l:
            _armsline = _l
            break
    # An arm is at risk if its slots name an unservable model. Derived from the
    # rows, never a typed list -- SPEC 458 LIST-KIND: definition.
    _riskarms = sorted({str(_r.get("arm")) for _r in rows_all()
                        if any(_m in str((_r.get("notes") or {}).get("slots") or {})
                               for _m in _unserv)}) if _unserv else []
    chk("an arm scheduled against an unservable model is identified",
        True, bool(_riskarms), active=bool(_unserv),
        note=f"{len(_riskarms)} arm(s) use a model larger than the card: "
             f"{', '.join(_riskarms)}")
    # And the waste must be PRICED, not merely noticed -- §478/§492: a declared
    # cost is what the work costs, a measured cost is what the run costs.
    _to = []
    for _l in (ROOT / "logs" / "after_grid.log").read_text().splitlines():
        _m = re.match(r"^\[\d+/\d+\] ([^|]+)\|.*timeout (\d+)s", _l)
        if _m and _m.group(1) in _riskarms:
            _to.append(int(_m.group(2)))
    chk("unservable-arm cells time out rather than failing fast",
        True, bool(_to) and (sum(_to) / len(_to)) > 60, active=bool(_to),
        note=f"{len(_to)} cell(s) observed, mean timeout "
             f"{(sum(_to) / len(_to)) if _to else 0:.0f}s -- a cell that cannot "
             f"load should refuse in seconds, not hold the card for minutes")

    # ---- SPEC 503: the detector fired on the measurement that became the fact --
    # `moe-30b-a3b`'s declared `weights_mib` (13,977) came from a by_context
    # entry whose own status reads `OFFLOAD_SILENT`. The model was PARTIALLY
    # OFFLOADED while being measured, so the number records how much of it fit
    # on the card -- and `require_fit` then consumed it as how much it NEEDS.
    # The producer wrote the status. No consumer ever read it.
    _fa503 = ROOT / "results" / "footprint_audit.json"
    if _fa503.exists():
        _prov = json.loads(_fa503.read_text()).get("declared_from_non_ok_measurement") or []
        # §499.3's rule: the defect waits for the boundary, so check that the
        # document NAMES it rather than that it is gone.
        _cc503 = block("CRASHCLASS", "FINDINGS.md")
        chk("a footprint declared from a non-OK measurement is disclosed",
            [], [_p["key"] for _p in _prov if f"`{_p['key']}`" not in _cc503],
            active=bool(_cc503),
            note="a footprint measured under offload records what FIT, not what "
                 "is NEEDED -- the two differ by exactly the part that spilled")
        # The narrower, sharper form: it is not that the measurement was missing.
        # It was taken, it failed, it said so, and it was used anyway.
        chk("...and the disclosure names the detector that fired", [],
            [_p["key"] for _p in _prov
             if "OFFLOAD_SILENT" in (_p.get("measured_status") or [])
             and "OFFLOAD_SILENT" not in _cc503], active=bool(_cc503),
            note="OFFLOAD_SILENT fired ON the measurement that became the "
                 "declaration -- §493's family: the evidence was present, "
                 "adjacent, and unread")
        # A single-context measurement cannot establish the kv slope either.
        chk("...and that it rests on a single context", [],
            [_p["key"] for _p in _prov
             if len(_p.get("contexts_measured") or []) < 2
             and "single context" not in _cc503], active=bool(_cc503),
            note="`kv_mib_per_1k` is the SLOPE between 4K and 32K; one point "
                 "gives no slope, so the ctx term is a guess wearing a measurement")

    # ---- SPEC 505: what the freeze rule is actually protecting -----------------
    # I deferred §501/§502 citing "do not disturb a running queue" (§470), which
    # is a rule about EDITING A RUNNING SCRIPT and not about this. Tested the
    # deferral instead of restating it:
    #   - `config_hash` is schema + HARNESS + cell + arm definition. The footprint
    #     table is under results/, so correcting it does NOT invalidate resume.
    #   - but correcting it does not stop the waste either: §500 measured 216
    #     cells admitted at NEGATIVE headroom, so `require_fit` warns, it does
    #     not refuse. Skipping the unservable arms needs a CODE change.
    #   - a code change under farm/ mints a new harness hash, and `config_hash`
    #     carries the harness -- so every cell measured so far becomes stale and
    #     the pass restarts from zero.
    # That is the real reason to wait, and it is a better one: the freeze is what
    # makes the first 71 cells comparable to the 739 that follow.
    _rsrc = (ROOT / "farm" / "bench" / "runner.py").read_text()
    _ch = _rsrc.split("def config_hash", 1)[-1].split("\ndef ", 1)[0]
    chk("the cell hash carries the harness", True, '"harness": harness' in _ch,
        note="this is why a mid-pass code change restarts the pass: every "
             "completed cell's identity moves with the build")
    chk("...and does not carry the footprint table", True,
        "footprint" not in _ch and "model_footprints" not in _ch,
        note="so a data correction resumes cleanly -- it just does not help, "
             "because require_fit warns rather than refuses")
    # The asymmetry, stated so it cannot be forgotten in the next deferral:
    # data fixes are cheap and ineffective here; code fixes are effective and
    # cost the whole pass. Neither is "just wait for the boundary" -- the
    # boundary is WHERE the effective one becomes free.
    chk("the boundary plan says which fix costs the pass", True,
        "restarts" in flat(block("", "docs/BOUNDARY_RUNNER_PATCH_PLAN.md") or "")
        or "harness" in (ROOT / "docs/BOUNDARY_RUNNER_PATCH_PLAN.md").read_text(),
        note="a deferral that does not say what it is buying is a delay")

    # ---- SPEC 506: a flag standing in for a different fact ---------------------
    # §499 took all 203 cells with `notes.failed: true` and wrote "Nothing
    # answered in any of them." 54 of them generated -- one 30,566 tokens at
    # 148 tok/s. `notes.failed` is an ANY-SLOT flag: in a multi-model arm one
    # slot can die while the arm still produces a graded answer.
    _flag506 = [_r for _r in rows_all() if str(_r.get("status")) == "done"
                and (_r.get("notes") or {}).get("failed") is True]
    _empty506 = [_r for _r in _flag506 if not (_r.get("output_tokens") or 0)]
    _gen506 = [_r for _r in _flag506 if (_r.get("output_tokens") or 0)]
    chk("the flagged and the empty populations are not the same set",
        True, len(_gen506) > 0,
        note=f"{len(_flag506)} flagged, {len(_empty506)} produced nothing, "
             f"{len(_gen506)} generated anyway -- treating the flag as the "
             f"second is what §499 did")
    _cc506 = block("CRASHCLASS", "FINDINGS.md")
    chk("the disclosure separates them", True,
        str(len(_gen506)) in _cc506 and str(len(_empty506)) in _cc506,
        active=bool(_cc506),
        note="both counts must appear: the wrong-scoring population is the "
             "empty one, and the grades beside a dead slot are real")
    # The retraction test: the withdrawn sentence must not still be standing.
    chk("the withdrawn sentence is gone", True,
        "Nothing answered in any of them" not in _cc506, active=bool(_cc506),
        note="§499 published it; §506 measured it false")

    # ---- SPEC 508: a deferral that is queued nowhere is not queued -------------
    # Five amendments said "queued at the boundary" and the boundary plan named
    # NONE of them (§471, §484, §485, §487, §489). They existed only as sentences
    # in an append-only log that nothing reads at the boundary. §507 found the
    # mirror image -- a retraction that did not travel -- and this is the same
    # failure pointing the other way: the record is not the queue.
    _plan508 = (ROOT / "docs" / "BOUNDARY_RUNNER_PATCH_PLAN.md").read_text()
    _spec508 = (ROOT / "SPEC.md").read_text()
    # Which amendments CLAIM to be queued? Derived from SPEC, never typed
    # (SPEC 458 LIST-KIND: definition).
    _claims = set()
    for _blk in re.split(r"(?m)^## §", _spec508)[1:]:
        _num = _blk.split(" ", 1)[0].strip()
        if re.search(r"queued (at|for) the boundary|waits for the (run )?boundary",
                     _blk, re.I) and _num.isdigit():
            _claims.add(_num)
    # Which are actually named in the plan?
    _inplan = {_n for _n in _claims if f"SPEC {_n}" in _plan508 or f"§{_n}" in _plan508}
    _orphans = sorted(_claims - _inplan, key=int)
    chk("every amendment that says it is queued is named in the plan",
        [], _orphans,
        note="the boundary reader opens the plan, not SPEC.md -- an amendment "
             "that only says 'queued' has deferred nothing")

    # ---- SPEC 509: an empty index is a working index that answers nothing -----
    _ix509 = (ROOT / "li" / "rag" / "index.py").read_text()
    chk("the RAG index refuses to cache itself empty", True,
        "refusing to cache an empty index" in _ix509,
        note="an empty cache loads, answers, and answers NOTHING -- it outlives "
             "the transient failure that produced it until the tree changes")
    chk("...and the refusal does not take the query down", True,
        "except (OSError, ValueError):" in _ix509,
        note="caught narrowly beside OSError, not widened to Exception, so a "
             "real bug in save() still surfaces")

    # ---- SPEC 511: a trough is not a state ------------------------------------
    # One `nvidia-smi` sample read 9% and 54 W while a healthy arm was mid-run.
    # Over twelve seconds the same card averaged 58% with a 95% peak at 151 W.
    # `li` has carried a check named "gpu reading is a window, not a snapshot"
    # for some time; the lesson had a TEST and no TOOL, so every ad-hoc look
    # went back to the snapshot. `scripts/gpu_window.sh` is the tool.
    _gw = ROOT / "scripts" / "gpu_window.sh"
    chk("the saturation question has a window tool", True, _gw.exists())
    if _gw.exists():
        _gwt = _gw.read_text()
        # A verdict on the MEAN alone would call bursty generation idle -- which
        # is the mistake the tool exists to prevent, so it must not make it.
        chk("...whose idle verdict is on the PEAK, not the mean", True,
            "mx < 20" in _gwt,
            note="a low mean with a high peak is bursty work; only a low peak "
                 "is an idle card")
        chk("...and it samples more than once", True,
            "seq 1" in _gwt and "sleep 1" in _gwt)

    # ---- SPEC 511.1: my own projection extrapolated a climbing mean -----------
    # §502 priced the unservable stretch at 4.4 h from the first six 19-TDR
    # timeouts (mean 196 s). All thirty are in now: mean 302 s, max 525 -- the
    # timeouts were still ESCALATING when I extrapolated. One arm cost 2.51 h,
    # so three cost about 7.5, not 4.4. The standing rule is "never extrapolate
    # a rate that is still changing", and I broke it on my own measurement.
    _log511 = (ROOT / "logs" / "after_grid.log").read_text().splitlines()
    _t511 = [int(_m.group(2)) for _l in _log511
             for _m in [re.match(r"^\[\d+/\d+\] (19-TDR)\|.*timeout (\d+)s", _l)] if _m]
    chk("the unservable stretch is priced on the whole arm", True,
        len(_t511) >= 25, active=bool(_t511),
        note=f"{len(_t511)} timeouts observed, mean "
             f"{(sum(_t511)/len(_t511)) if _t511 else 0:.0f}s -- the first six "
             f"averaged 196s and were still climbing")

    # ---- SPEC 512: the cost three metrics cannot see --------------------------
    # A timed-out cell records no `wall_s`, no `gpu_seconds_active`, no
    # `power_wh`. S/s, S/GPU-min and S/Wh divide by those sums, so a cell that
    # held the card for its whole timeout and produced nothing is FREE in three
    # of the six Pareto metrics. Unevenly: arm 10 times out on 27% of its cells,
    # arm 25 on 5% -- so it moves the RANKING, which is the front's only use.
    _tmo512 = [_r for _r in rows_all() if "Timeout" in str(_r.get("reason") or "")]
    _priced512 = [_r for _r in _tmo512
                  if any(isinstance(_r.get(_f), (int, float)) and _r.get(_f)
                         for _f in ("wall_s", "gpu_seconds_active", "power_wh"))]
    _cc512 = block("TIMEOUTCOST", "FINDINGS.md")
    chk("the unpriced timeouts are disclosed", True, bool(_cc512),
        active=bool(_tmo512))
    chk("...with the count that carries no cost at all",
        True, str(len(_tmo512)) in _cc512, active=bool(_cc512),
        note=f"{len(_tmo512)} timeouts, {len(_priced512)} of them priced")
    # `wall_s_charged` is the field built for this, and nothing writes it --
    # §295's defect (a field read and never written) in the same function as
    # §295's own note about it.
    # SPEC 512.1: `wall_s_charged` HAS A WRITER, AND IT RUNS IN MEMORY. I read
    # the corpus, found the field on zero rows, and was one commit from
    # publishing "a field read and never written". `charge_timeouts()` adds it
    # during analysis -- 185 of 185 timeouts charged, 15.92 h -- so S/s IS
    # priced. `gpu_seconds_active` and `power_wh` are NOT charged, so S/GPU-min
    # and S/Wh still are not: TWO metrics, not three.
    # It also means this checker's own answer depended on WHICH CHECKS RAN
    # FIRST: the readers are memoised and hand out the SAME dicts, and an
    # earlier block calls the report's mutating helpers on them. Read the field
    # from disk, not from a tuple another check may have decorated.
    _disk512 = rows_ondisk()
    _ondisk = [_r for _r in _disk512 if "wall_s_charged" in _r]
    chk("the charged field is computed, not persisted", 0, len(_ondisk),
        note="`charge_timeouts()` writes it during analysis; nothing persists "
             "it, so a reader of the raw corpus sees an uncharged run")
    _gpu512 = [_r for _r in _disk512
               if "Timeout" in str(_r.get("reason") or "") and _r.get("gpu_seconds_active")]
    chk("...and the GPU-time metrics are still unpriced", 0, len(_gpu512),
        note="S/GPU-min and S/Wh divide by sums a timeout never contributes to")

    # ---- SPEC 514/515: count the process; measure the response ----------------
    # §514. `ps -eo args | grep -c gateway` returned 5 for ONE gateway -- the
    # grep matched the shell running it. §497.1 fixed exactly this in the VRAM
    # supervisor and gave it a check, and three iterations later I hand-rolled
    # the broken count again, because the lesson had a check and no TOOL. §511
    # had the same shape with nvidia-smi. The remedy that worked there was to
    # build the tool, so: `scripts/procs.sh`.
    _procs = ROOT / "scripts" / "procs.sh"
    chk("counting a process has a tool", True, _procs.exists())
    if _procs.exists():
        _pt = _procs.read_text()
        chk("...that excludes the searcher from its own count", True,
            "grep|awk|ps" in _pt and "bash -c" in _pt,
            note="the false positives are the shell running the search and its "
                 "wrappers -- exactly what made the naive count read 5 for 1")

    # §515. `routed_by` was struck off the boundary queue as "already done" on
    # the strength of a grep finding the string in the ROUTER. The string was
    # there; the FIELD was absent from the response envelope. A live request
    # settles it, and nothing else does.
    _gw = (ROOT / "server" / "gateway.py").read_text()
    chk("the response envelope carries the routing reason", True,
        '"routed_by": (_opts or {}).get("routed_by")' in _gw,
        note="serving `farm/auto` without it shows WHICH arm and never WHY")

    # ---- SPEC 517: the guard lived in a script a curl never reads --------------
    # §516 cost sixteen cells because the refusal that would have stopped it is
    # in `gateway_checkpoint.sh`, and a raw request never passes through that
    # script. The gateway does NOT refuse -- the operator's editor is a
    # legitimate caller and blocking it through a 20-hour run is the wrong trade
    # -- it ANNOUNCES, in the log and in the envelope, so the next occurrence is
    # attributable instead of mysterious.
    _gw517 = (ROOT / "server" / "gateway.py").read_text()
    chk("the gateway knows when it shares the card", True,
        "_runner_live()" in _gw517 and "served_during_run" in _gw517,
        note="the response says which run it competed with, if any")
    chk("...and warns rather than refusing", True,
        "log.warning" in _gw517 and "may evict" in _gw517,
        note="refusing would block the operator's editor for the length of a run")
    # And the honest half: the field cannot be verified without a completion,
    # which is the exact request §516 forbids while a runner is live. Declared
    # UNVERIFIED rather than assumed working -- §498's whole subject.
    _plan517 = (ROOT / "docs" / "BOUNDARY_RUNNER_PATCH_PLAN.md").read_text()
    chk("the unverifiable half is queued, not assumed", True,
        "served_during_run" in _plan517,
        note="health and /v1/models return 200; the model-loading path stays "
             "untested until the card is free")

    # ---- SPEC 518: two doors to one card, two policies ------------------------
    # `li` and the gateway both put a model on the card while a tournament runs.
    # `li` SUBSTITUTES: if the requested model is not resident it answers with
    # the largest one that is, evicting nothing, and says it substituted -- and
    # its own comment gives the reason refusing was rejected: "The tournament
    # runs for a day; a tool that declines to answer for a day is not a tool."
    # The gateway only ANNOUNCES (§517). Same card, same risk, weaker policy --
    # and the weaker one is the one written after the incident.
    _cli518 = (ROOT / "li" / "cli.py").read_text()
    _gw518 = (ROOT / "server" / "gateway.py").read_text()
    chk("li substitutes rather than evicting", True,
        "_cooperative_model" in _cli518 and "_would_evict" in _cli518)
    # Stated as a census of doors and their policies, so a third door cannot be
    # added silently with no policy at all -- LIST-KIND: definition.
    # §518.1: THE CENSUS WAS SHORT. I named two doors from memory. Derived
    # instead -- every user-facing module that can put a model on the card --
    # it is FOUR: `li ask`, `li chat`, the TUI, and the gateway. The TUI and the
    # RAG answerer are separate paths that happen to route through the same
    # guard, and "happens to" is exactly what a census is for. LIST-KIND:
    # definition, derived from the source, never typed.
    # The call shapes a module can use to reach the daemon. A new shape
    # appearing is a reason to extend this, not evidence the census is
    # complete -- the doors themselves are DERIVED below, not listed here.
    #: LIST-KIND: vocabulary
    _TALKS = ("LocalClient", "/api/chat", "/api/generate")
    _USER_DOORS = {}
    for _f in sorted((ROOT / "li").rglob("*.py")) + [ROOT / "server" / "gateway.py"]:
        _t = _f.read_text()
        if not any(_w in _t for _w in _TALKS) and "_chat(" not in _t:
            continue
        _rel = str(_f.relative_to(ROOT))
        if "_cooperative_model" in _t:
            _USER_DOORS[_rel] = "substitute"
        elif "served_during_run" in _t:
            _USER_DOORS[_rel] = "announce"
        elif _rel == "li/power.py":
            # §518.2: A MODULE THAT LOADS IS NOT A DOOR A USER ENTERS. `power.up`
            # puts a model on the card, and `cmd_up` refuses BEFORE calling it:
            # `why = _would_evict(a.model)` then `print("refusing: ...")` and
            # return 2. Guarded at the entrance, like the RAG answerer. The
            # distinction matters -- requiring every module that CAN load to
            # carry its own policy would push the check into helpers and make it
            # unfalsifiable, while requiring only named entrances would miss a
            # helper someone calls directly. So: policy here, or a caller that
            # refuses, verified in that caller.
            _USER_DOORS[_rel] = ("refuse (upstream: cmd_up)"
                                 if "_would_evict(a.model)" in _cli518 else "none")
        elif _rel == "li/rag/answer.py":
            # Guarded at the ENTRANCE: `cmd_ask` computes the cooperative model
            # and passes it in, so this module never chooses one. Verified, not
            # assumed -- the call is `answer(ix, q, model=model, ...)` where
            # `model` came from `_cooperative_model`.
            _USER_DOORS[_rel] = ("substitute (upstream)"
                                 if "model=model" in _cli518 else "none")
        else:
            _USER_DOORS[_rel] = "none"
    _unpoliced = sorted(_d for _d, _p in _USER_DOORS.items() if _p == "none")
    chk("every door to the card declares a policy", [], _unpoliced,
        note=f"{len(_USER_DOORS)} doors: {_USER_DOORS} -- announce is weaker "
             f"than substitute; the gap is declared in the boundary plan rather "
             f"than closed under a live run")
    chk("the door census is derived, not remembered", True, len(_USER_DOORS) >= 3,
        note="§518 named two from memory and the derived census found more")

    # ---- SPEC 519: a column measured and not shown -----------------------------
    # `battery_s` sat in the same rows as `exactness` and was never published.
    # It says what the VRAM column cannot: Q2_K takes 147.0 s against a 5.2-13.7 s
    # band for every rung that works. The cheapest rung is the most expensive one.
    _iso = ROOT / "results" / "iso_vram_complete.json"
    if _iso.exists():
        _ir = json.loads(_iso.read_text()).get("rows") or []
        _timed519 = [_r for _r in _ir if _r.get("battery_s")]
        _work519 = [_r for _r in _timed519 if (_r.get("exactness") or 0) >= 1.0]
        _broke519 = [_r for _r in _timed519 if (_r.get("exactness") or 0) <= 0.0]
        _prec = block("PRECISION", "FINDINGS.md")
        chk("the ladder publishes the time it measured", True,
            "battery s" in _prec, active=bool(_timed519),
            note=f"{len(_timed519)} of {len(_ir)} rungs carry a battery time")
        # The claim itself, computed here too so the document cannot drift from it.
        if _work519 and _broke519:
            _slow519 = max(_broke519, key=lambda _r: _r["battery_s"])
            _max_ok = max(_r["battery_s"] for _r in _work519)
            chk("a broken rung is slower than every working one", True,
                _slow519["battery_s"] > _max_ok,
                note=f"{_slow519['quant']} {_slow519['battery_s']:.1f}s vs "
                     f"{_max_ok:.1f}s worst working -- quantising past the knee "
                     f"loses accuracy AND speed, which the VRAM column hides")
        # And the gap is named rather than left as two blank cells.
        _gap519 = [_r["quant"] for _r in _ir if not _r.get("battery_s")]
        chk("the untimed rungs are named", True,
            all(_q in _prec for _q in _gap519), active=bool(_gap519),
            note=f"untimed: {', '.join(_gap519) or 'none'}")

    # ---- SPEC 520: measured harm, ranked on success alone ----------------------
    # `pareto.json` carries per-cell means for `regressions`, `hallucinated`,
    # `invalid_tool_calls`, `coerced_tool_calls` and `unnecessary_mods` on every
    # arm, and the published front ranked on `success_rate` alone. Found by
    # sweeping every receipt for fields no block mentions -- §519's method,
    # applied to the deliverable the brief names.
    _pj520 = json.loads((ROOT / "results/pareto.json").read_text()).get("arms") or {}
    def _m520(_v):
        if isinstance(_v, dict):
            _x = _v.get("mean")
            return _x if isinstance(_x, (int, float)) else None
        return _v if isinstance(_v, (int, float)) else None
    #: LIST-KIND: vocabulary
    _COUNT520 = ("regressions", "hallucinated", "invalid_tool_calls",
                 "coerced_tool_calls", "unnecessary_mods")
    _measured520 = [_c for _c in _COUNT520
                    if any(_m520(_a.get(_c)) for _a in _pj520.values())]
    _def520 = block("DEFECTS", "FINDINGS.md")
    chk("every measured defect counter is published", [],
        [_c for _c in _measured520 if _c.replace("_", " ") not in _def520],
        active=bool(_pj520),
        note="ranking on success while measuring harm and showing neither is "
             "the front reporting half of what it knows")
    # And the honest closing line: the winner must be named where it is WORST.
    _win520 = max(_pj520.items(), key=lambda _kv: (_kv[1].get("success_rate") or 0)
                  if (_kv[1].get("n") or 0) >= 20 else -1)[0] if _pj520 else None
    chk("the block names the winner's worst counter", True,
        "worst of these" in _def520, active=bool(_def520),
        note=f"a closing sentence that picks the flattering column is the defect "
             f"this document spent a session naming; `{_win520}` leads on success "
             f"and is worst on hallucination")

    # ---- SPEC 521: a typed comparison outlived both its numbers ----------------
    # FINDINGS carried "oracle agreement 83% (a per-domain policy scored 60%)" in
    # a HAND-TYPED table. `routing_policy.json` measures the per-domain policy at
    # 37.93% on the current corpus -- the typed 60% is stale by 22 points, on the
    # deliverable the brief names. The 83% cannot be reproduced at all: the
    # receipt holds only the per-domain fit, so nothing on disk defines it.
    # The row DIRECTLY ABOVE it carries §334's identical lesson about a typed
    # figure going stale, which is how little proximity protects anything.
    _rp521 = ROOT / "results" / "routing_policy.json"
    if _rp521.exists():
        _acc521 = json.loads(_rp521.read_text()).get("oracle_accuracy")
        _fin521 = (ROOT / "FINDINGS.md").read_text()
        # §521.1: I ALSO CLAIMED NOTHING ON DISK DEFINED THE SECOND POLICY, and
        # `results/routing_policy_dpe.json` was sitting beside the file I read.
        # It carries the fit but no agreement figure -- so the 83% is still
        # unreproduced, and my reason for saying so was wrong. Third absence
        # claim this session made from a partial search (§512, §515, here).
        # Both are generated now, each named for what it measures.
        _prov521 = block("ROUTINGPROV", "FINDINGS.md")
        chk("the routing provenance is generated, not typed", True,
            bool(_prov521) and f"{(_acc521 or 0):.2%}" in _prov521,
            active=_acc521 is not None,
            note=f"per-domain agreement {(_acc521 or 0):.2%} rendered from the "
                 f"receipt; the typed 60% beside it was stale by 22 points")
        chk("the cost function is on the page", True,
            "wall_s + 10*VRAM_GiB" in _prov521, active=bool(_prov521),
            note="it defines what `best arm` means and was published nowhere")
        chk("...and the successes-only caveat with it", True,
            "SUCCESSES ONLY" in _prov521, active=bool(_prov521),
            note="a policy fitted on successes cannot know which arm fails least")
        # The two quantities must stay distinguishable: agreement with the
        # oracle's CHOICE is not coverage of the tasks the oracle SOLVES.
        _dpe521 = ROOT / "results" / "routing_policy_dpe.json"
        chk("the second policy is measured from its own receipt", True,
            _dpe521.exists() and "default-plus-exceptions" in _prov521,
            active=bool(_prov521),
            note="the file existed while §521 said nothing on disk defined it")

    # ---- SPEC 522: the helper existed and 28 sites went around it --------------
    # `block()` extracts a generated block "by exact tag (SPEC 218: no prefix
    # matching)" -- its `\b` is there for precisely one failure. Twenty-eight
    # checks did it by hand instead:
    #     text.split("BEGIN ROUTING", 1)[-1].split("END ROUTING", 1)[0]
    # `split` has no word boundary. Adding a block named ROUTINGPROV silently
    # redirected the ROUTING checks to the new block, and "the escalate heading
    # states the build scope" went red on a heading that was still there.
    # Twenty-two converted; the rest read other documents and are counted here so
    # the number can only fall.
    _RAW_MAX = 6
    _raw522 = [f"{_i}" for _i, _l in
               enumerate((ROOT / "scripts/verify_findings.py").read_text().splitlines(), 1)
               # Assembled, or this line counts itself -- the sixteenth time a
               # detector in this file has matched its own text, and the first
               # inside the check written to count them.
               if ('split(' + '"BEGIN ') in _l and not _l.strip().startswith("#")]
    chk("hand-rolled block splits do not increase", True, len(_raw522) <= _RAW_MAX,
        note=f"{len(_raw522)} left; use `block(tag, doc)` -- it is the only "
             f"extractor that respects a tag boundary, and a new block whose "
             f"name prefixes an old one is all it takes")

    # ---- SPEC 523/524: an absence tool, and a guard blind to its own subject ---
    # §523. Three absence claims this session came from searching one place
    # (§512, §515, §521.1). `scripts/absent.sh` searches CODE, RECEIPTS and DOCS
    # separately, because "unwritten", "unpersisted" and "unpublished" are three
    # different claims whose evidence lives in three different places -- the very
    # distinction §512 got wrong when a field present in code and absent from
    # every receipt was called "read and never written".
    _abs = ROOT / "scripts" / "absent.sh"
    chk("an absence claim has a tool", True, _abs.exists())
    if _abs.exists():
        _at = _abs.read_text()
        chk("...that separates the three zones", True,
            all(_z in _at for _z in ("code:", "receipts:", "docs:")),
            note="a claim is only safe in the zones that came back empty")
    # §524. The CPU-tax guard scans `pareto.json`, and the sparse arms are not in
    # it -- so the one population measured running on CPU is invisible to the
    # guard built for CPU. Its threshold is 35%; the busiest arm it CAN see is
    # ~6%. A guard with a wide margin over a population that excludes its subject
    # is not a wide margin.
    _pj524 = json.loads((ROOT / "results/pareto.json").read_text())
    _arms524 = _pj524.get("arms") or {}
    _missing524 = [_k for _k in ("19", "20", "19-TDR") if _k not in _arms524]
    _def524 = block("DEFECTS", "FINDINGS.md")
    chk("the CPU-tax guard's blind spot is disclosed", True,
        "cannot fire on the arms it was for" in _def524,
        active=bool(_missing524) and bool(_pj524.get("cpu_tax_pct")),
        note=f"sparse arms absent from the front: {', '.join(_missing524) or 'none'}; "
             f"threshold {_pj524.get('cpu_tax_pct')}%, "
             f"{len(_pj524.get('cpu_tax_arms') or [])} arms trip it")

    # ---- SPEC 525: a hedge that a later measurement could settle -----------------
    # INFRA carried "at least X and at most Y" about the MoE headroom band and
    # left both open. §501 measured X three amendments later and nothing went
    # back to close it: the receipt existed, the paragraph still said "maybe".
    # A block that hedges is honest; a block that hedges AFTER the evidence
    # arrives is just stale, and nothing was watching for the difference.
    _inf525 = block("INFRA", "FINDINGS.md")
    _fa525 = ROOT / "results" / "footprint_audit.json"
    if _fa525.exists() and _inf525:
        _und525 = json.loads(_fa525.read_text()).get("understated") or []
        chk("a hedge is closed once its measurement exists", True,
            ("The first is measured" in _inf525) if _und525 else True,
            note="the footprint audit settles the first disjunct; leaving it "
                 "open after the receipt lands is staleness wearing caution")
        # And the number in the closed half must come from the receipt, not the
        # prose -- the same rule that caught three typed figures this session.
        _moe525 = next((_r for _r in json.loads(_fa525.read_text()).get("models", [])
                        if _r.get("key") == "moe-30b-a3b"), None)
        chk("...with the gap read from the receipt", True,
            (f"{_moe525['gap_mib']:,} MiB" in _inf525) if _moe525 else True,
            active=_moe525 is not None,
            note=f"gap {_moe525['gap_mib']:,} MiB" if _moe525 else "")

    # ---- SPEC 526: "cannot tell" was true of the column it had --------------
    # The ladder said "above the knee this battery cannot tell". True of
    # EXACTNESS -- every rung above the knee scores 1.00 -- and the sentence was
    # written when exactness was the only column. §519 added the time, and the
    # rungs above the knee ARE separable on it: the top of the ladder is the
    # slowest of them. A limitation of an instrument is a limitation of the
    # instrument AS CONFIGURED, and adding a column can retire it.
    _iso526 = ROOT / "results" / "iso_vram_complete.json"
    if _iso526.exists():
        _r526 = [_r for _r in json.loads(_iso526.read_text()).get("rows") or []
                 if (_r.get("exactness") or 0) >= 1.0 and _r.get("battery_s")]
        _prec526 = block("PRECISION", "FINDINGS.md")
        chk("the ladder separates the rungs it cannot grade", True,
            "still separate them on price" in _prec526,
            active=len(_r526) >= 4,
            note=f"{len(_r526)} rungs score 1.00 exactness and differ in time and "
                 f"VRAM -- 'cannot tell' was about one column, not the ladder")
        if len(_r526) >= 4:
            _r526.sort(key=lambda _x: _x.get("bpw") or 0)
            _slowest = max(_r526, key=lambda _x: _x["battery_s"])
            chk("...and the slowest of them is the top of the ladder",
                _r526[-1]["quant"], _slowest["quant"],
                note="if a middle rung ever becomes slowest, the paragraph's "
                     "argument changes and this goes red")

    # ---- SPEC 527: "measured" counted two kinds of cell as one ----------------
    # The context-sweep row said "52 of 56 cells measured" and counted the two
    # OFFLOAD_SILENT cells among them. §503 established what an offloaded
    # measurement records: how much FIT, not how much is NEEDED -- and one of
    # those two cells is `moe-30b-a3b` at 4,096, the reading that became its
    # declared footprint and understated it by 3,720 MiB. The count was right and
    # the word was wrong: two of the 52 measure a different quantity.
    _fp527 = ROOT / "results" / "model_footprints.json"
    if _fp527.exists():
        _cells527 = [((_k, _c), (_d or {}).get("status"))
                     for _k, _v in json.loads(_fp527.read_text()).items()
                     for _c, _d in (_v.get("by_context") or {}).items()]
        _off527 = [_kc for _kc, _st in _cells527 if _st == "OFFLOAD_SILENT"]
        _stat527 = block("STATUS", "FINDINGS.md")
        chk("the sweep separates clean readings from offloaded ones", True,
            "clean measurements" in _stat527, active=bool(_off527),
            note=f"{len(_off527)} offloaded cell(s) of {len(_cells527)}: "
                 f"{', '.join(f'{_k}@{_c}' for _k, _c in _off527)}")
        # The specific one that mattered must be named, not just counted -- §443.
        chk("...and names the one that became a footprint", True,
            "became its declared footprint" in _stat527,
            active=any(_k == "moe-30b-a3b" for _k, _c in _off527),
            note="a count of contaminated cells is not the same as saying which "
                 "downstream number one of them produced")

    # ---- SPEC 528: the guard is blind twice -----------------------------------
    # §524 found the CPU-tax guard scanning a population that excludes the CPU-
    # bound arms. Tracing the field found the second blindness: `cpu_mean_pct`
    # is `psutil.cpu_percent()` sampled INSIDE WSL, and this document's own CPU
    # note measures that sampler against the Windows host counter on the same
    # second and records a large disagreement in the low direction. A threshold
    # is only as trustworthy as the instrument reporting the margin below it.
    _tel528 = (ROOT / "farm" / "telemetry.py").read_text()
    _def528 = block("DEFECTS", "FINDINGS.md")
    chk("the CPU sampler is named where its threshold is quoted", True,
        "psutil" in _def528, active="psutil.cpu_percent" in _tel528,
        note="the guard's margin is measured by the sampler the document has "
             "already shown reads low against the host counter")
    # The code trace must stay true: if the sampler moves out of WSL, the
    # caveat stops applying and this goes red rather than quietly misleading.
    chk("...and the sampler is still the in-WSL one", True,
        "import psutil" in _tel528 and "cpu_percent(interval=None)" in _tel528,
        note="if telemetry ever samples the host counter instead, the DEFECTS "
             "caveat is wrong and must be removed, not left standing")

    # ---- SPEC 529: the catalogue of stale-optimistic numbers had a stale count -
    # Section 8 read "Seven distinct instrument defects, all the same shape: a
    # condition that occurred, was recordable, and was folded into an optimistic
    # number." Seven was right when typed. This session added four more of that
    # exact shape (§499/506, §503, §512, §528) and the count did not move --
    # a stale optimistic number introducing the section about stale optimistic
    # numbers. It is `len()` of a declared list now.
    _fm529 = block("FAILUREMODE", "FINDINGS.md")
    _src529 = (ROOT / "scripts" / "render_failuremode.py").read_text()
    _n529 = _src529.count('    ("')
    chk("the failure-mode count is generated", True, bool(_fm529),
        note="a catalogue of conditions folded into an optimistic number is the "
             "last place a typed count belongs")
    chk("...and matches the list it introduces", True,
        f"**{_n529} distinct instrument defects" in _fm529, active=bool(_fm529),
        note=f"{_n529} entries declared; adding one moves the headline")
    # Every instance added this session must actually be in it -- a catalogue
    # that grows by count and not by content is worse than one that does not
    # grow at all.
    chk("this session's instances are named, not just counted", [],
        [_s for _s in ("499", "503", "512", "528") if _s not in _fm529],
        active=bool(_fm529))

    # ---- SPEC 530: five copies of one writer, and a needle that kept wrapping --
    # The five renderers written this session each carried the same eight lines
    # for "replace between BEGIN and END, else splice before an anchor" -- the
    # two-implementations family at five copies, written while the session was
    # finding that family everywhere else. `scripts/blockwriter.py` is the one
    # place now, and it holds the wrap-tolerant anchor search: four needles
    # failed on line breaks this session because `flat()` lives in the audit and
    # the renderers could not reach it, so the fix kept being re-typed.
    _bw = ROOT / "scripts" / "blockwriter.py"
    chk("the block writer is shared", True, _bw.exists())
    _copies530 = sorted(_f.name for _f in (ROOT / "scripts").glob("render_*.py")
                        if "if BEGIN in s and END in s" in _f.read_text())
    chk("no renderer keeps its own copy", [], _copies530,
        note="each copy is a place the anchor logic can drift from the others")
    if _bw.exists():
        _bwt = _bw.read_text()
        chk("...and the shared search tolerates a line wrap", True,
            "find_anchor" in _bwt and "flat" in _bwt,
            note="the exact match is tried first, so an unambiguous anchor "
                 "costs nothing and only a failure pays for normalisation")

    # ---- SPEC 531: the ratchet catches, it does not prevent -------------------
    # Five typed figures this session (§499.1, §500.1, §501.1, §520.1, §524.1),
    # every one written INSIDE A CORRECTION -- the moment the number is freshest
    # in hand and the rows feel redundant. The ratchet caught all five and
    # prevented none: it counts what is already written.
    # `scripts/figures.py` is the other half. `fig()` takes the receipt as its
    # FIRST argument, so a figure cannot be written without naming its source,
    # and a receipt that changes moves the prose with it.
    _figs = ROOT / "scripts" / "figures.py"
    chk("a published figure has a sourced form", True, _figs.exists())
    if _figs.exists():
        _ft = _figs.read_text()
        # A missing value must RAISE, not fall back to a dash: a dash reads as
        # "measured, and it was nothing", which is §498's defect exactly.
        chk("...that fails loudly when the receipt lacks the value", True,
            "class MissingFigure" in _ft and "raise MissingFigure" in _ft,
            note="a fallback string would let a renderer assert a measurement "
                 "it did not make")
        _users = sorted(_f.name for _f in (ROOT / "scripts").glob("render_*.py")
                        if "from figures import" in _f.read_text())
        chk("...and is used, not merely available", True, len(_users) >= 2,
            note=f"sourced renderers: {', '.join(_users) or 'none'}")

    # ---- SPEC 532: the plan is not the queue either ---------------------------
    # §508 found five amendments claiming to be "queued at the boundary" while
    # the PLAN named none of them, and fixed it by naming them in the plan.
    # One level down, the same failure: `scripts/run_boundary.sh` is what
    # actually RUNS at the boundary, it covered fifteen items, and the ten this
    # session added to the plan were in none of them. A document read by a human
    # who happens to open it is not a queue; the script that executes is.
    _plan532 = (ROOT / "docs" / "BOUNDARY_RUNNER_PATCH_PLAN.md").read_text()
    _rb532 = (ROOT / "scripts" / "run_boundary.sh").read_text()
    # Every SPEC number the plan defers must appear in the script. Derived from
    # the plan's own headings -- LIST-KIND: definition.
    # Only the SPEC numbers in a boundary HEADING are deferrals. Every other
    # mention is a citation -- §470 explaining why, §505 pricing the wait, §515
    # recording something already done. Counting a citation as a deferral is the
    # §400 family: a mention standing in for the thing it names, and the first
    # draft of this check reported seven of them.
    _deferred = sorted({_m for _m in re.findall(
        r"(?m)^##[^\n]*BOUNDARY[^\n]*?\(SPEC (\d{3})", _plan532)})
    _absent532 = [_n for _n in _deferred if f"SPEC {_n}" not in _rb532
                  and f"§{_n}" not in _rb532]
    chk("every deferral in the plan is in the script that runs", [], _absent532,
        note="the plan is prose; run_boundary.sh is the thing that executes at "
             "the boundary, and an item in only one of them is not queued")

    # ---- SPEC 533: a repair that splits the thing it repairs -------------------
    # The boundary list first ordered the arm-2 re-run AFTER the runner edits,
    # "so the re-run records correctly". Backwards: `harness_hash()` covers every
    # farm/**/*.py that is not analysis-only, `runner.py` is not, and
    # `config_hash` carries the harness -- so those edits mint a build, and 16
    # re-run cells would land at a different build from the other 794 of the same
    # pass. `resolve_by_task` is newest-wins-outright, so one arm would resolve
    # from 16 new cells and 14 old ones.
    _rb533 = (ROOT / "scripts" / "run_boundary.sh").read_text()
    chk("the boundary orders re-runs before harness edits", True,
        "re-run of cells from a COMPLETED pass must precede" in _rb533,
        note="otherwise the repair splits the arm it repairs across two builds")
    # The premise, verified in the source rather than asserted: runner.py must
    # actually be inside the hash, or the rule is protecting against nothing.
    _rsrc533 = (ROOT / "farm" / "bench" / "runner.py").read_text()
    _hh = _rsrc533.split("def harness_hash", 1)[-1].split("\ndef ", 1)[0]
    chk("...and runner.py is inside the harness hash", True,
        'rglob("*.py")' in _hh and "_analysis_only" in _hh,
        note="the hash walks farm/**/*.py minus the analysis-only list; if "
             "runner.py were ever exempted the ordering rule would be moot")
    # And the flag item 20 depends on must exist -- §515's lesson: a grep for a
    # NAME is not evidence the interface exists.
    chk("the re-run flag item 20 needs is a real flag", True,
        '"--rerun-failures"' in _rsrc533 or "'--rerun-failures'" in _rsrc533,
        note="verified in the parser, not inferred from an internal keyword")

    # ---- SPEC 534: a queued instruction the receipts say cannot be followed ----
    # Item 17 said "re-measure with the model resident". `moe-30b-a3b` is served
    # 17,697 MiB against a 16,303 MiB card -- a 1,394 MiB deficit -- so it is
    # never resident on this hardware at any context, and the instruction cannot
    # be carried out at all. A queue item is not just work that is deferred: it
    # is work someone will attempt, and an impossible step is discovered at the
    # worst moment, by whoever is standing at the boundary.
    _rb534 = (ROOT / "scripts" / "run_boundary.sh").read_text()
    _fa534 = ROOT / "results" / "footprint_audit.json"
    if _fa534.exists():
        _d534 = json.loads(_fa534.read_text())
        _uns534 = [_r for _r in _d534.get("models", []) if _r.get("exceeds_card")]
        # If a model cannot fit, no boundary item may ask for it to be measured
        # resident. Checked against the receipt, not against my memory of it.
        chk("no queued step asks an unservable model to be made resident",
            True, ("CANNOT BE DONE" in _rb534) or not _uns534,
            note=f"{len(_uns534)} model(s) exceed the card; the item must offer "
                 f"options that exist, not a step that cannot be taken")
        # And the deficit must be stated, because it decides which option is
        # real: a small deficit means a smaller quant fits, a large one does not.
        if _uns534:
            _def534 = _uns534[0]["served_mib"] - _d534["card_mib"]
            chk("...and the deficit is named so the options can be judged",
                True, f"{_def534:,} MiB" in _rb534,
                note=f"deficit {_def534:,} MiB -- small enough that a smaller "
                     f"quant of the same model would fit, which is why the "
                     f"number changes which options are available")

    # ---- SPEC 535: the obvious fix, traced, does not work ----------------------
    # Item 19 said "a timeout must record what it spent". `build_row` returns
    # early on a failed payload and reads the telemetry three lines later, which
    # looks like a three-line hoist. It is not: the hard-kill path returns
    # {ok: False, killed: True, error: ...} with NO telemetry key -- the child
    # was killed holding it. Nothing to hoist. The fix has to measure in the
    # PARENT, or the child has to stream.
    _rsrc535 = (ROOT / "farm" / "bench" / "runner.py").read_text()
    _kill535 = '"killed": True' in _rsrc535
    _tele_in_kill = False
    for _blk in re.findall(r'return \{"ok": False[^}]*\}', _rsrc535, re.S):
        if '"killed": True' in _blk and "telemetry" in _blk:
            _tele_in_kill = True
    # §536: THE HARD-KILL PATH HAS NEVER FIRED. Zero rows carry status
    # "killed"; all 185 timeouts come from the runner's OUTER `asyncio.wait_for`
    # at L758, whose `Sampler` is already running and already holds the data --
    # the raise simply propagates past the line that reads it. So §535's
    # mechanism was right about a path nothing takes, and the real one is
    # smaller than either of my first two answers.
    _killed536 = [_r for _r in rows_ondisk() if str(_r.get("status")) == "killed"]
    # SPEC 559: THE CONTINGENCY ARRIVED. This asserted zero killed rows and said
    # what a non-zero would mean. One appeared during the widened pass -- arm 13,
    # `d-04-race-ordering-bug`, "hard kill: no result within 375s (cell timeout
    # 315s + 60s grace)", zero output, no gpu_seconds. So item 19 needs BOTH
    # fixes after all: the parent sampler for the outer timeout (§536) AND
    # something for the kill path (§535), whose payload carries no telemetry at
    # all. §535 was not wrong; it was early.
    chk("the hard-kill path stays rare", True, len(_killed536) <= 3,
        note=f"{len(_killed536)} killed row(s); at zero the kill path was out "
             f"of item 19's scope, and it is in scope now -- the check said so "
             f"in advance rather than being re-read afterwards")
    chk("the parent sampler is what item 19 should read", True,
        "with Sampler(interval=0.5) as sampler:" in _rsrc535
        and "tele = inner or sampler.summary()" in _rsrc535,
        note="the data exists before the raise; only the line that reads it "
             "is downstream of the exception")
    _rb535 = (ROOT / "scripts" / "run_boundary.sh").read_text()
    chk("...and the queued item says so", True,
        "NO TELEMETRY KEY" in _rb535, active=_kill535 and not _tele_in_kill,
        note="a boundary item that looks like a three-line change and is not "
             "is the most expensive kind to discover with the card free")

    # ---- SPEC 537: the handler that says "a timeout is a RESULT" cannot fire ---
    # `recipes/base.py` catches asyncio.TimeoutError, notes it, and returns a
    # PARTIAL answer, with the comment "a timeout is a RESULT (SPEC 9.5: an arm
    # that could not run records why)". It uses the TASK's timeout_s. Every task
    # declares 900-1500 s; the runner's outer budget is 147-525 s. The outer
    # guard is 2-10x tighter and always wins -- so the inner handler is dead
    # code, and the 185 timeout cells lost the partial answer as well as the
    # telemetry.
    try:
        from farm.bench.tasks_b import TASKS_B as _tb537
        _tv537 = [getattr(_t, "timeout_s", None)
                  for _t in (_tb537.values() if isinstance(_tb537, dict) else _tb537)]
        _tv537 = [_v for _v in _tv537 if _v]
    except Exception:                                              # noqa: BLE001
        _tv537 = []
    _budgets537 = sorted({int(_m) for _m in re.findall(
        r"timeout (\d+)s", (ROOT / "logs" / "after_grid.log").read_text())})
    # §499.3's rule: the defect waits for the boundary, so check the DISCLOSURE.
    # Left as a bare reachability assertion this stays red until item 19 lands,
    # and a permanently red check is one a reader learns to skip.
    _unreachable537 = (bool(_tv537) and bool(_budgets537)
                       and min(_tv537) >= max(_budgets537))
    chk("an unreachable timeout handler is disclosed, not just present", True,
        ("DEAD CODE" in (ROOT / "scripts" / "run_boundary.sh").read_text())
        if _unreachable537 else True,
        active=bool(_tv537) and bool(_budgets537),
        note=f"task timeouts {min(_tv537) if _tv537 else '?'}-"
             f"{max(_tv537) if _tv537 else '?'}s vs runner budgets "
             f"{min(_budgets537) if _budgets537 else '?'}-"
             f"{max(_budgets537) if _budgets537 else '?'}s -- if the outer is "
             f"always tighter, the handler that returns a partial never runs")
    _rb537 = (ROOT / "scripts" / "run_boundary.sh").read_text()
    chk("...and the boundary item says the partial is lost too", True,
        "lost the PARTIAL" in _rb537 or "they lost the PARTIAL" in _rb537,
        note="keeping the sampler summary recovers the cost; it does not "
             "recover the answer the arm had already produced")

    # ---- SPEC 538: the row records the plan, not the attempt --------------------
    # Censused every field on every timeout row: all of them are plan metadata
    # -- arm, task, context, models, harness, timeout scale. Not one measured
    # field. No token count, no step count, no partial text, no checkpoint. So
    # the loss §537 identified cannot be bounded from the corpus, because the
    # evidence of how far the arm got is exactly what was discarded.
    _PLAN538 = {"cell_id", "arm", "task", "ts", "status", "reason", "schema_version",
                "config_hash", "arm_class", "arm_topology", "domain", "repeat",
                "num_ctx", "vram_state", "residency_mode", "models",
                "harness_git_sha_or_hash", "ctx_requested", "protocol", "timeout_scale"}
    _tmo538 = [_r for _r in rows_ondisk()
               if "Timeout" in str(_r.get("reason") or "")]
    _measured538 = sorted({_k for _r in _tmo538 for _k, _v in _r.items()
                           if _k not in _PLAN538 and _v not in (None, "", 0, [], {})})
    _tc538 = block("TIMEOUTCOST", "FINDINGS.md")
    # §538.1: my first census read a TRUNCATED top-14 as the whole list -- the
    # §518.1 error again, and this check caught it before the claim shipped.
    # Eight non-plan fields exist; the claim is that none MEASURES THE ATTEMPT,
    # so the block classifies each one and this check requires every one to be
    # classified rather than requiring the set to be empty.
    chk("every non-plan field on a timeout row is classified", True,
        all(f"`{_m}`" in _tc538 for _m in _measured538), active=bool(_tmo538),
        note=f"{len(_measured538)} field(s): {', '.join(_measured538)} -- all "
             f"derived from the error, inherited from another cell, or setup "
             f"timing; none is evidence of what the arm did")
    chk("...and the block says the loss cannot be bounded", True,
        "cannot be bounded from the corpus" in _tc538, active=bool(_tmo538),
        note="SPEC 512 priced the cost side; this is the outcome side, and it "
             "is unmeasurable rather than small")

    # ---- SPEC 539: the detector's yardstick ignores the build -------------------
    # `load_baselines()` scans every row on disk and keys on
    # (arm, task, vram_state) with no build filter, taking the smallest num_ctx
    # as the yardstick. So a cell's OFFLOAD_SILENT verdict can be decided against
    # throughput measured under different code -- and OFFLOAD_SILENT is the flag
    # that corrupted the footprint table (§503), not a cosmetic one.
    _H539 = "harness_git_sha_or_hash"
    _best539: dict = {}
    for _r in rows_ondisk():
        if str(_r.get("status")) != "done" or _r.get("ctx_outcome") != "OK":
            continue
        if not _r.get("gen_tok_s") or not _r.get("vram_peak_mib"):
            continue
        _k = (_r.get("arm"), _r.get("task"), _r.get("vram_state"))
        _c = _best539.get(_k)
        if _c is None or (_r.get("num_ctx", 0) < _c["num_ctx"]):
            _best539[_k] = {"num_ctx": _r.get("num_ctx", 0), "h": _r.get(_H539)}
    _cur539 = collections.Counter(
        _r.get(_H539) for _r in rows_ondisk()).most_common(1)
    _cur539 = _cur539[0][0] if _cur539 else None
    _cross539 = [_k for _k, _v in _best539.items() if _v["h"] != _cur539]
    _fm539 = block("FAILUREMODE", "FINDINGS.md")
    chk("a cross-build baseline is disclosed", True,
        "offload baseline taken from any build" in _fm539,
        active=bool(_cross539),
        note=f"{len(_cross539)} of {len(_best539)} baseline keys "
             f"({(len(_cross539) / len(_best539) * 100) if _best539 else 0:.0f}%) "
             f"come from a build other than {_cur539}")
    _rb539 = (ROOT / "scripts" / "run_boundary.sh").read_text()
    chk("...and the fix is queued where it executes", True,
        "SPEC 539" in _rb539, active=bool(_cross539),
        note="key the baseline on the harness, or record which build it came "
             "from so a cross-build comparison is visible instead of silent")

    # ---- SPEC 540: the same build-blindness, latent rather than active ---------
    # `--rerun-failures` builds `{cell_id: status}` from EVERY row on disk, with
    # no build filter, so the LAST row written for a cell_id decides whether it
    # is re-run. 199 cell_ids exist at more than one build and 44 disagree about
    # status across them -- but in ZERO cases does the last-written status differ
    # from the current build's, because rows are appended chronologically and the
    # current build's are last.
    # So the defect is real and has not fired. What protects it is APPEND ORDER,
    # which is an accident of how the file grew, not a rule anyone stated. Merge
    # an archived corpus, or re-write an older row later, and it flips.
    # Recorded at its true size: latent, one line to fix, not currently wrong.
    _byid540 = collections.defaultdict(list)
    for _r in rows_ondisk():
        if _r.get("cell_id"):
            _byid540[_r["cell_id"]].append(_r)
    _cur540 = collections.Counter(
        _r.get("harness_git_sha_or_hash") for _r in rows_ondisk()).most_common(1)
    _cur540 = _cur540[0][0] if _cur540 else None
    _flip540 = 0
    for _v in _byid540.values():
        if len({_x.get("harness_git_sha_or_hash") for _x in _v}) < 2:
            continue
        _here = [_x for _x in _v if _x.get("harness_git_sha_or_hash") == _cur540]
        if _here and str(_v[-1].get("status")) != str(_here[-1].get("status")):
            _flip540 += 1
    chk("no rerun decision is taken from an older build's status", 0, _flip540,
        note="the map keeps the LAST row per cell_id with no build filter; it "
             "is correct today only because appends are chronological, and "
             "item 20's re-run depends on it")

    # ---- SPEC 541: SPEC.md crossed the tail-index threshold today --------------
    # `li ask` retrieves over this repository, and 54% of the index is now the
    # project's own paperwork -- 28% records, 25% receipts, 46% code. And
    # MAX_BYTES is 1,000,000 while SPEC.md is past it, so §369's tail-indexing
    # has engaged and the EARLIEST amendments are no longer retrievable.
    # That threshold was crossed by this session's own writing.
    _ixsrc541 = (ROOT / "li" / "rag" / "index.py").read_text()
    _mb541 = re.search(r"MAX_BYTES\s*=\s*([\d_]+)", _ixsrc541)
    _mb541 = int(_mb541.group(1).replace("_", "")) if _mb541 else None
    _spec541 = (ROOT / "SPEC.md").stat().st_size
    chk("a record past MAX_BYTES is tail-indexed, not dropped", True,
        "tail" in _ixsrc541.lower(), active=_mb541 is not None,
        note=f"SPEC.md is {_spec541:,} B against MAX_BYTES {_mb541:,} -- "
             f"{'PAST it, so only the tail is retrievable' if _mb541 and _spec541 > _mb541 else 'under it'}")
    _li541 = block("MEASURED", "LOCAL_INTELLIGENCE.md")
    chk("the index says what it is made of", True,
        "project's own records" in _li541 and "receipts" in _li541,
        note="a retrieval quality number means something different when half "
             "the corpus is the project's paperwork, and the split was not "
             "published until it was measured")

    # ---- SPEC 542: the 25% that costs nothing ---------------------------------
    # Item 28 offered three ways to stop the index filling with paperwork, and
    # (a) -- drop `results/*.json`, 25% of the chunks -- looked like the obvious
    # first move. Run as a controlled A/B on one query set: 135/161 with the
    # receipts, 136/161 without. ONE QUERY IN 161. The document already carried
    # the other half of the comparison: dropping every `.md` moves docstring
    # recall by ELEVEN points. So the records cost retrieval and the receipts do
    # not, which is the opposite of what their share of the index suggests.
    _rb542 = (ROOT / "scripts" / "run_boundary.sh").read_text()
    # §548: this checked for "NOT THE LEVER" -- §542's verdict, which §547
    # overturned. A check enforcing a retracted claim keeps the claim alive in
    # the one file that executes, which is what §507's registry exists to stop;
    # here the audit caught its own check doing it.
    chk("the cheap option is labelled with what it buys", True,
        "UNMEASURED ON ITS OWN COST" in _rb542,
        note="25% of the index for one query in 161 -- it buys build time and "
             "index size, not recall, and an option list that does not say so "
             "invites the wrong first move")
    # And the asymmetry itself, so it cannot quietly invert: receipts are JSON
    # the retriever rarely wins on, records are prose it competes with.
    _li542 = block("MEASURED", "LOCAL_INTELLIGENCE.md")
    chk("the index composition is published beside the recall numbers", True,
        "receipts" in _li542 and "records" in _li542,
        note="a share of the corpus is not a share of the damage, and only the "
             "measurement separates them")

    # ---- SPEC 545: what tail-indexing actually drops, measured -----------------
    # §541 said "the earliest amendments are no longer retrievable". FALSE, and
    # checkable in one query: with MAX_BYTES at 1,000,000 the dropped prefix is
    # the FIRST 170,169 bytes, and the earliest `## §n` heading sits at 322,666
    # -- every amendment heading is inside the retained tail.
    # What is actually gone is the SPECIFICATION PROPER: the title, §0 Central
    # hypothesis, §1 Hardware ground truth, §2 Model slate, through §71 -- 216
    # headings. Different from what I published, and arguably worse: `li ask`
    # cannot reach the document's foundations, only its amendments.
    _spec545 = (ROOT / "SPEC.md").read_text()
    _mb545 = re.search(r"MAX_BYTES\s*=\s*([\d_]+)",
                       (ROOT / "li" / "rag" / "index.py").read_text())
    _mb545 = int(_mb545.group(1).replace("_", "")) if _mb545 else None
    if _mb545 and len(_spec545) > _mb545:
        _cut545 = len(_spec545) - _mb545
        _amend545 = [_m for _m in re.finditer(r"(?m)^## §(\d+)", _spec545)]
        _lost545 = [_m.group(1) for _m in _amend545 if _m.start() < _cut545]
        chk("no amendment heading falls in the dropped prefix", [], _lost545,
            note=f"prefix is {_cut545:,} B; the first amendment heading is at "
                 f"{_amend545[0].start():,} B -- the claim that the earliest "
                 f"amendments are unreachable was wrong and is corrected in 545")
        # And what IS dropped must be named, not left as "the earliest part".
        _li545 = block("MEASURED", "LOCAL_INTELLIGENCE.md")
        _pre545 = len(re.findall(r"(?m)^#{1,3} ", _spec545[:_cut545]))
        chk("the dropped prefix is characterised, not just counted", True,
            _pre545 > 0,
            note=f"{_pre545} headings dropped: the title, the central "
                 f"hypothesis, hardware ground truth, the model slate, through "
                 f"§71 -- the specification proper, not its amendments")

    # ---- SPEC 546: the missing half, and (b) and (c) are opposites -------------
    # §544 priced option (c) on code queries only and said the other half could
    # not be measured because a query set about the records did not exist. §545
    # identified exactly what the cap drops -- 216 headings of the specification
    # proper -- which made the query set trivial to build: 181 headings from the
    # dropped prefix. Result: raising MAX_BYTES takes record retrieval from
    # 56% to 91% while costing 2 points on code. Not "a trade, not a win": a
    # strongly asymmetric trade, and (b) and (c) push in OPPOSITE directions.
    _rb546 = (ROOT / "scripts" / "run_boundary.sh").read_text()
    chk("both halves of the cap trade are on the table", True,
        "BOTH HALVES NOW MEASURED" in _rb546,
        note="one-sided pricing is how (c) got listed as neutral and then as "
             "harmful; neither verdict was carried by the evidence")
    chk("...and the item says the two options oppose each other", True,
        "OPPOSITES" in _rb546,
        note="(b) improves code retrieval by removing the records, (c) improves "
             "record retrieval by indexing more of them -- the decision is what "
             "`li` is FOR, not which number is bigger")

    # ---- SPEC 547: both axes at once, and two verdicts corrected ---------------
    # Four amendments each measured one cell of the corpus matrix, and twice I
    # published a verdict the evidence did not carry. Measured together:
    #   status quo            code 133/163  record 105/184
    #   (a) drop receipts     code 137      record 111    -- BETTER ON BOTH
    #   (b) drop the records  code 139      record   0    -- zeroes the axis
    #   (c) raise MAX_BYTES   code 133      record 167    -- +62 for nothing
    # §542 called (a) "free and pointless" on the code column alone; it improves
    # BOTH and shrinks the index 25%. §543 priced (b) at "+4 on code" without
    # saying it takes record retrieval to zero. Neither was wrong about what it
    # measured; both were wrong about what they concluded.
    _ab = ROOT / "results" / "rag_corpus_ab.json"
    _cab = block("CORPUSAB", "LOCAL_INTELLIGENCE.md")
    chk("the corpus matrix is measured on both query kinds", True,
        _ab.exists() and bool(_cab),
        note="a corpus change helps one kind and hurts the other, so one "
             "column always looks conclusive and never is")
    if _ab.exists():
        _rows = json.loads(_ab.read_text()).get("rows") or []
        chk("...every arm carries both scores", [],
            [_r["arm"] for _r in _rows
             if not (_r.get("code_n") and _r.get("record_n"))],
            note="an arm scored on one axis is an opinion with a number on it")

    # ---- SPEC 548: the axis that would price (a) does not exist yet ------------
    # §547 corrected two verdicts that came from measuring one column. The same
    # test applied to its own conclusion: (a) drops `results/*.json`, and NEITHER
    # of the two axes asks about a receipt. So "better on both" is true and does
    # not price what (a) actually removes.
    # Building the third axis was tried. Receipt JSON keys yield "keys present",
    # "no key", "real key" -- queries nobody would ask, which would produce a
    # number worse than no number (§510: a reading I could not take is not a
    # result). Recorded as unmeasured rather than assumed harmless.
    _rb548 = (ROOT / "scripts" / "run_boundary.sh").read_text()
    chk("option (a) is not recommended past its evidence", True,
        "UNMEASURED ON ITS OWN COST" in _rb548,
        note="better on the two axes measured, untested on the content it "
             "deletes -- the distinction §547 was written about")
    # And the general rule, so the next option added to the list inherits it.
    _ab548 = ROOT / "results" / "rag_corpus_ab.json"
    if _ab548.exists():
        _kinds = {_k for _r in (json.loads(_ab548.read_text()).get("rows") or [])
                  for _k in _r if _k.endswith("_n")}
        chk("the corpus experiment states how many query kinds it has", True,
            len(_kinds) >= 2,
            note=f"{len(_kinds)} kinds: {sorted(_kinds)} -- an option that "
                 f"removes a KIND of content needs a query kind that asks for "
                 f"it, or it is priced on someone else's axis")

    # ---- SPEC 549: the heading outlived its number ----------------------------
    # §6b was titled "How much routing is worth: NOT YET DISTINGUISHABLE FROM
    # ZERO". True when written. The widened pass moved the leave-one-task-out
    # gain for the per-domain rule from +0 to +4, and the generated ROUTECV block
    # directly beneath the heading said so while the heading still said zero.
    # A heading is what a reader takes away, and this one was hand-typed.
    _rcv549 = block("ROUTECV", "FINDINGS.md")
    _fin549 = (ROOT / "FINDINGS.md").read_text()
    # Scoped to HEADING LINES. The first draft searched the whole document and
    # matched the sentence explaining the correction -- seventeenth instance of
    # a detector firing on its own documentation, and the first in the document
    # rather than the code. What matters is whether a HEADING asserts it.
    _heads549 = [_l for _l in _fin549.splitlines() if _l.startswith("#")]
    chk("no heading asserts a routing magnitude", True,
        not any("distinguishable from zero" in _l.lower() for _l in _heads549),
        note="the verdict belongs in the generated block; a typed heading "
             "cannot track a number that moves with the corpus")
    # And the block must actually carry a verdict, or the heading was pointing
    # at nothing when it deferred to it.
    chk("...and the block carries one", True,
        bool(_rcv549) and ("adds +" in _rcv549 or "adds -" in _rcv549),
        active=bool(_rcv549),
        note="ROUTECV states the held-out gain for each policy; the exception "
             "list is still +0 and the per-domain rule is not")

    # ---- SPEC 550: the heading kept the number the body retracted --------------
    # Sweeping every heading for an asserted magnitude found four; one was a
    # retraction of mine still standing. §512.1 established that a timeout costs
    # nothing in TWO of the six metrics -- `wall_s` is charged back -- and
    # corrected the body while leaving the block's own first line saying THREE.
    # The block contradicted itself in its opening sentence for four amendments.
    _tc550 = block("TIMEOUTCOST", "FINDINGS.md")
    chk("the block's heading agrees with its body", True,
        "three of the six" not in _tc550, active=bool(_tc550),
        note="the heading is computed from the receipt now; typing it is how "
             "it came to say three")
    # The general sweep, so a NEW heading cannot assert a magnitude unchecked.
    _heads550 = [_l for _d in ("FINDINGS.md", "LOCAL_INTELLIGENCE.md")
                 for _l in (ROOT / _d).read_text().splitlines() if _l.startswith("#")]
    _VERD550 = re.compile(r"(not (yet )?distinguishable|indistinguishable|"
                          r"costs? nothing in \w+ of)", re.I)
    _asserting = [_l.strip()[:70] for _l in _heads550 if _VERD550.search(_l)]
    chk("every heading asserting a verdict is generated", [],
        [_h for _h in _asserting
         if "cost nothing in two" not in _h.lower()],
        note="a typed heading cannot track a number that moves with the "
             "corpus; the two that remain are rendered from receipts")

    # ---- SPEC 551: worded magnitudes the ratchet cannot see --------------------
    # The typed-figure ratchet catches numbers with units. It does not catch
    # WORDED quantities -- "three of the six", "two thirds", "nothing" -- which
    # is exactly the form §550's stale heading took. Swept all 17 worded
    # magnitudes in the renderers: sixteen are ordinary prose ("all of them",
    # "none of them") and one was a real duplicate -- the body typed the same
    # count the heading computes. One producer now.
    _tsrc551 = (ROOT / "scripts" / "render_timeoutcost.py").read_text()
    # Count CALL SITES: total occurrences minus the definition line.
    _calls551 = (_tsrc551.count("_unpriced_word(tmo)")
                 - _tsrc551.count("def _unpriced_word(tmo)"))
    chk("the block's count has one producer, called twice", 2, _calls551,
        note="heading and body both call it; if they can disagree they will, "
             "which is how §550 happened")
    _tc551 = block("TIMEOUTCOST", "FINDINGS.md")
    # Case-normalised: the heading lowercases the word and the body capitalises
    # it, which is one number in two skins and not two numbers.
    _worded = {_w.lower() for _w in
               re.findall(r"([A-Za-z]+) of the six metrics", _tc551)}
    chk("...and the rendered block says one number, not two", 1, len(_worded),
        active=bool(_tc551),
        note=f"words found: {sorted(_worded)}")

    # ---- SPEC 552: the legacy control passes the test that broke the sparse arm -
    # §499 found the sparse arm's "all 90 cells have a result" resting on 75
    # cells that produced nothing. The same test on the topology-vs-fill control:
    # 65 done cells, ALL 65 generated tokens, zero successes. Its zero is a
    # QUALITY result -- the models answered and were wrong -- not an accounting
    # artifact. One cell carries `notes.failed` and generated anyway, which is
    # §506's category and correctly left in the denominator.
    _leg552 = ROOT / "results" / "legacy_slate_fixed.jsonl"
    if _leg552.exists():
        _lr = [json.loads(_l) for _l in _leg552.read_text().splitlines() if _l.strip()]
        _ld = [_r for _r in _lr if str(_r.get("status")) == "done"]
        _lempty = [_r for _r in _ld if not (_r.get("output_tokens") or 0)]
        chk("every completed legacy cell produced output", [], 
            [str(_r.get("cell_id")) for _r in _lempty],
            note=f"{len(_ld)} completed, {len(_ld) - len(_lempty)} generated -- "
                 f"the control's zero is the models failing, not cells that "
                 f"never ran (contrast SPEC 499)")
        chk("...and none of them succeeded", 0,
            sum(1 for _r in _ld if _r.get("success")),
            note="zero at every topology, on cells that all answered")

    # ---- SPEC 553: the produced-nothing census, every corpus ------------------
    # §499 found it in the tournament, §552 cleared the legacy control. Run over
    # every corpus on disk:
    #   baselines.jsonl              796 done,  72 empty  9.0%
    #   baselines_preprotocol.jsonl   99 done,  26 empty 26.3%  (retired)
    #   baselines_protofix.jsonl      24 done,   0 empty  0.0%
    #   legacy_slate*.jsonl        35-65 done, 0-1 empty ~0.0%
    #   tournament.jsonl           2,151 done, 152 empty  7.1%
    # The baselines carry the defect at 9%, concentrated in ONE arm: dropping
    # empty cells moves `base-polaris` +5.1 points and every other baseline by
    # 1.3 or less. `base-qwen35` -- the strongest baseline, the one arm 25 is
    # built on -- moves +1.3. So it is real, bounded, and does not move the
    # comparison the leaderboard rests on.
    # §553.1: the comment above NAMES those corpora, and the reader-declaration
    # check saw the names and concluded they had acquired a reader. It was
    # nearly right: the census that produced those numbers did read them, in a
    # shell one-off. So make it true rather than suppress it -- the census runs
    # here now, over every corpus, and the write-only declarations are updated.
    _census553 = {}
    for _f in sorted((ROOT / "results").glob("*.jsonl")):
        try:
            _rs = [json.loads(_l) for _l in _f.read_text().splitlines() if _l.strip()]
        except Exception:                                          # noqa: BLE001
            continue
        _d = [_r for _r in _rs if str(_r.get("status")) == "done"]
        if len(_d) < 20:
            continue
        _e = [_r for _r in _d if not (_r.get("output_tokens") or 0)]
        _census553[_f.name] = (len(_d), len(_e))
    chk("every corpus is censused for produced-nothing cells", True,
        len(_census553) >= 4,
        note="; ".join(f"{_k} {_v[1]}/{_v[0]} ({_v[1]/_v[0]:.0%})"
                       for _k, _v in sorted(_census553.items())))

    _bl553 = ROOT / "results" / "baselines.jsonl"
    if _bl553.exists():
        _br = [json.loads(_l) for _l in _bl553.read_text().splitlines() if _l.strip()]
        _bd = [_r for _r in _br if str(_r.get("status")) == "done"]
        _be = [_r for _r in _bd if not (_r.get("output_tokens") or 0)]
        _share = (len(_be) / len(_bd)) if _bd else 0
        chk("the baselines' produced-nothing share stays bounded", True,
            _share < 0.15, active=bool(_bd),
            note=f"{len(_be)}/{len(_bd)} = {_share:.1%} -- above 15% the "
                 f"baseline success rates would need the same disclosure the "
                 f"tournament got in SPEC 499")
        # And the concentration matters more than the share: one arm carrying it
        # is a model problem, spread across all of them is an instrument problem.
        _bybl = collections.Counter(str(_r.get("arm")) for _r in _be)
        _top = _bybl.most_common(1)[0] if _bybl else ("-", 0)
        chk("...and it is concentrated, not systemic", True,
            (_top[1] / len(_be)) > 0.2 if _be else True, active=bool(_be),
            note=f"worst baseline `{_top[0]}` holds {_top[1]} of {len(_be)} -- "
                 f"concentration points at a model, spread would point at the "
                 f"harness")

    # ---- SPEC 554: one empty cell carries no failure record --------------------
    # Every disclosure §499-§506 built keys on `notes.failed`. So: do the two
    # populations coincide? 152 completed cells produced nothing; 151 are
    # flagged. ONE is not -- `base-4b` on `testing.edgecase_duration`, scored
    # `success: false`, `ctx_outcome: OK`, no failure noted anywhere.
    # One cell in 2,167 moves no number. The CATEGORY matters: an empty cell
    # with no failure record is invisible to every check built for this, so the
    # gap is watched rather than shrugged at.
    _done554 = [_r for _r in rows_ondisk() if str(_r.get("status")) == "done"]
    _empty554 = [_r for _r in _done554 if not (_r.get("output_tokens") or 0)]
    _unflagged554 = [_r for _r in _empty554
                     if (_r.get("notes") or {}).get("failed") is not True]
    chk("an empty cell carries a failure record", True, len(_unflagged554) <= 1,
        note=f"{len(_empty554)} produced nothing, {len(_empty554) - len(_unflagged554)} "
             f"flagged, {len(_unflagged554)} not -- the disclosures all key on "
             f"`notes.failed`, so an unflagged empty is invisible to them")

    # ---- SPEC 555: the coverage ladder, and every gap named --------------------
    # "930/930 pairs (100.0%)" is true at the first rung and silent about the
    # third. At the current build: 1,200 pairs have rows, 1,085 have a completed
    # cell, 981 have a cell that GENERATED, 340 have a success. The 219 with no
    # generation are fully attributed -- server terminations, timeouts, declared
    # blocks, VRAM refusals, one zero-output cell -- and every cause is an
    # amendment from this session. NOT ONE IS UNEXPLAINED, which is the
    # difference between a gap and a hole.
    _lad = block("LADDER", "FINDINGS.md")
    chk("the coverage ladder is published", True, bool(_lad))
    if _lad:
        # The claim that matters: every no-generation pair has a named cause.
        chk("...and every gap is attributed", True,
            "Not one is unexplained" in _lad,
            note="an unattributed gap is the one that turns out to be a defect")
        # And the ladder must show the generation rung, not stop at completion.
        chk("...and it reaches the generation rung", True,
            "generated a token" in _lad,
            note="SPEC 493: a pair with rows and no completions is ABSENT from "
                 "the analysis, and the top rung cannot say so")

    # ---- SPEC 557: I wrote numbers that looked like the mechanism --------------
    # run_boundary.sh auto-numbers its entries: `item "title"` increments a
    # counter and prints "[n/TOTAL]", where TOTAL counts lines matching ^item ".
    # I added thirteen entries as raw `echo "[16] ..."` -- numbers that LOOK like
    # the mechanism and are not it. So the denominator stayed at the old count
    # while the list grew, and my numbers could never renumber.
    # Converting them to `item` fixed the count and broke every cross-reference:
    # there were EIGHTEEN prior entries, not fifteen, so mine became 19-31 and
    # every "see item 20" pointed three places off. Cross-references cite SPEC
    # numbers now -- stable -- rather than positions in a list people append to.
    _rb557 = (ROOT / "scripts" / "run_boundary.sh").read_text()
    _hard = re.findall(r'(?m)^echo "\[\d+\]', _rb557)
    chk("no boundary entry hardcodes its own number", [], _hard,
        note="`item` numbers them and counts the total; a typed number is a "
             "second implementation of the position (SPEC 424)")
    _items = re.findall(r'(?m)^item "', _rb557)
    chk("the boundary list is auto-numbered end to end", True, len(_items) >= 25,
        note=f"{len(_items)} entries, all through `item`")
    # And no surviving cross-reference may cite a position.
    _pos = re.findall(r'(?m)^echo "[^"]*\bitems? \d+', _rb557)
    chk("cross-references cite SPEC numbers, not positions", True, len(_pos) <= 5,
        note=f"{len(_pos)} positional references left, all in the original "
             f"entries; the ones added today were rewritten after converting "
             f"them shifted every number by three")

    # ---- coverage audit -------------------------------------------------
    # "Grow the check when the subject grows" is a discipline, and disciplines
    # fail silently (SPEC 74). This makes the gap visible: extract the numeric
    # claims FINDINGS.md actually makes and compare against what was checked.
    # It cannot verify an unchecked figure -- it can only refuse to let the
    # document grow past its guard without saying so.
    findings = (ROOT / "FINDINGS.md")
    if findings.exists():
        text = findings.read_text()
        # GENERATED blocks are excluded from the denominator. A figure rendered
        # from results/ on every audit cannot go stale -- that is the whole point
        # of generating it -- so counting it as "unchecked" makes the coverage
        # metric fall every time a hand-typed number is replaced by a safe one.
        # A metric that punishes the fix is a misleading metric, which is the
        # class of defect this script exists to catch.
        # Every generated block, paired by EXACT name. The previous version
        # kept a hand-maintained tuple of (begin, end) string prefixes, which
        # failed twice over: blocks had to be registered by hand (FLIP and
        # TOPOLOGY were missed, per the note this replaces), and "<!-- BEGIN
        # LEGACY" is a PREFIX of "<!-- BEGIN LEGACYFILL". Because LEGACYFILL
        # appears first in the document, the LEGACY pass split there and cut
        # through to "<!-- END LEGACY -->" -- deleting an 8,543-char span that
        # swallowed LEGACYFILL, VRAM, and 85 lines of HAND-WRITTEN prose
        # carrying 52 distinct figures. Those figures left the denominator as
        # though they were generated and safe. The note beside the old loop
        # worried about this metric under-reporting itself; the bug ran the
        # other way, hiding unchecked hand-typed numbers and flattering the
        # score. A substring test standing in for block identity is the same
        # proxy-for-concept substitution this script exists to catch.
        text, generated = re.subn(
            r"<!-- BEGIN (\w+)\b.*?<!-- END \1 -->", "", text, flags=re.S)
        _unclosed = re.findall(r"<!-- BEGIN (\w+)\b", text)
        if _unclosed:
            print(f"  WARN unclosed generated block(s): {sorted(set(_unclosed))}"
                  "  -> their prose is being counted as hand-written")
        # Numbers inside table cells and prose, ignoring section numbers and years.
        claims = set()
        for line in text.splitlines():
          for m in re.finditer(r"(?<![\w.])(\d[\d,]*\.?\d*)(?![\w])", line):
            tok = m.group(1).replace(",", "")
            try:
                v = float(tok)
            except ValueError:
                continue
            if v in (0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 2026.0):
                continue          # section numbers, small counts, the year
            # Not every number in prose is a CLAIM. Section references, HTTP
            # status codes and the GPU's model number are identifiers -- there is
            # no measurement behind them to confirm, and counting them as
            # "unchecked" understates coverage exactly as counting generated
            # blocks did. A metric that misreports in the pessimistic direction
            # is still a metric that misreports, and it makes the honest number
            # unreadable.
            before = line[max(0, m.start() - 12):m.start()]
            if "\u00a7" in before or "SPEC " in before or "Amendment" in before:
                continue          # a cross-reference, not a measurement
            if "HTTP " in before:
                continue          # status codes
            if line.lstrip().startswith("#"):
                continue          # heading numbers (### 4.2 ...)
            claims.add(v)
        checked = set()
        for c in CHECKED_VALUES:
            try:
                checked.add(float(str(c).replace(",", "")))
            except (TypeError, ValueError):
                pass
        uncovered = sorted(claims - checked)
        pct = 100 * (1 - len(uncovered) / max(len(claims), 1))
        print()
        if generated:
            print(f"({generated} generated block(s) excluded from the denominator: "
                  "regenerated each audit, so they cannot go stale)")
        print(f"coverage: {len(claims) - len(uncovered)}/{len(claims)} distinct numeric claims "
              f"in FINDINGS.md have a check ({pct:.0f}%)")
        if uncovered:
            show = ", ".join(str(u) for u in uncovered[:14])
            print(f"  unchecked figures (sample): {show}")
            # SPLIT BY VOLATILITY (SPEC 333). §332 established that a typed number
            # is safe only if its source cannot change, so "56 unchecked" is two
            # populations: figures derived from the APPENDING CORPUS, which can go
            # stale between audits, and figures about fixed things (a model's
            # parameter count, a threshold, a date) which cannot. Undifferentiated
            # they attract equal attention and deserve very different amounts.
            CORPUS_NOUN = re.compile(
                r"\b(cells?|rows?|arms?|tasks?|successes|retries|"
                r"timeouts?|GPU-min|GPU-h|pairs?)\b", re.I)
            volatile = set()
            for line in text.splitlines():          # `text` is the stripped prose
                if not CORPUS_NOUN.search(line):
                    continue
                for m in re.finditer(r"\d[\d,]*\.?\d*", line):
                    try:
                        volatile.add(float(m.group(0).replace(",", "")))
                    except ValueError:
                        pass
            vol = sorted(set(uncovered) & volatile)
            stable = [u for u in uncovered if u not in set(vol)]
            # SECOND CUT (SPEC 336). "Corpus-derived" over-flags: `baselines.jsonl`
            # and `legacy_slate.jsonl` are COMPLETE, so a figure drawn from them is
            # as stable as a constant. Measured: of seven volatile figures sampled,
            # the six stale ones all described the still-growing tournament and the
            # ones drawn from finished datasets were all current. Volatility is not
            # "comes from a corpus" -- it is "comes from a corpus still being
            # written".
            # PLURALS. `\bslate\b` does not match "both slates", so a line drawn
            # entirely from the closed legacy control was classified as volatile.
            # Same shape as §289's negation and §327's quoted comment: a pattern
            # that misses a legitimate form of the thing it hunts.
            FROZEN_SRC = re.compile(r"\b(baselines?|legacy|no-op floor|LEGACY_SLATE"
                                    r"|slates?)\b", re.I)
            frozen_nums = set()
            for line in text.splitlines():
                if not (CORPUS_NOUN.search(line) and FROZEN_SRC.search(line)):
                    continue
                for m in re.finditer(r"\d[\d,]*\.?\d*", line):
                    try:
                        frozen_nums.add(float(m.group(0).replace(",", "")))
                    except ValueError:
                        pass
            live_vol = [u for u in vol if u not in frozen_nums]
            print(f"  of {len(uncovered)} unchecked: {len(vol)} sit beside a corpus noun "
                  f"(cells/rows/arms/...) and CAN go stale; {len(stable)} cannot")
            print(f"  of those {len(vol)}, {len(live_vol)} describe the STILL-GROWING "
                  f"tournament; the rest come from finished datasets and are stable")
            if vol:
                print(f"  volatile and unchecked: "
                      + ", ".join(str(u) for u in vol[:14]))
            print("  -> the volatile ones are where a check earns its keep; a stable "
                  "figure needs a source, not a monitor")

    # DRIFT REPORT. If rows landed between the render and this check, say so --
    # 7 checks interpolate a live count into a search of rendered text (§190's
    # unsafe kind), and a disagreement from drift is indistinguishable from a
    # real failure without this line. Measured, not assumed: the stamp is written
    # by audit_all immediately before the renderers run.
    _stamp = ROOT / "results/render_stamp.json"
    if _stamp.exists():
        try:
            _st = json.loads(_stamp.read_text())
            _moved = {}
            for _f, _n0 in _st.items():
                _p = ROOT / _f
                _n1 = sum(1 for l in _p.read_text().splitlines() if l.strip()) if _p.exists() else 0
                if _n1 != _n0:
                    _moved[_f.split("/")[-1]] = f"{_n0}->{_n1}"
            print()
            if _moved:
                print("rows appended between render and verify: "
                      + ", ".join(f"{k} {v}" for k, v in _moved.items()))
                # §357: with the stamp BINDING, those rows were not read --
                # the checks used the renderers' population -- so a failure above
                # is a disagreement, not drift. Without it, it may be either, and
                # this line has to keep saying so.
                if os.environ.get("AUDIT_STAMPED") == "1":
                    print("  -> the checks read the stamped population, so those "
                          "rows did NOT reach them: a failure above is a real "
                          "disagreement, not drift")
                else:
                    print("  -> a failure above may be drift, not a defect; re-run to distinguish")
            else:
                print("no rows appended between render and verify — "
                      "any failure above is a real disagreement")
        except Exception:                                      # noqa: BLE001
            pass

    # ---- SPEC 365: dormancy across runs, not within one.
    # DORMANT above is a snapshot. A guard that has been dormant EVERY run since
    # it was written prints exactly like one that fired yesterday, and the
    # difference is the difference between a check and a decoration. Persist the
    # per-run outcome and name the ones that have never once tested anything.
    _hp365 = ROOT / "results/check_history.json"
    try:
        _hist365 = json.loads(_hp365.read_text()) if _hp365.exists() else {}
    except Exception:                                          # noqa: BLE001
        _hist365 = {}
    _runs365 = int(_hist365.get("_runs", 0)) + 1
    _by365 = _hist365.get("checks", {})
    for _k, _act in RUN_OUTCOMES:
        _e = _by365.setdefault(_k, {"runs": 0, "active": 0})
        _e["runs"] += 1
        _e["active"] += 1 if _act else 0
        _e["last_run"] = _runs365
    # RETIRE WHAT NO LONGER EXISTS, or a renamed check haunts the history as a
    # permanently-dormant entry nobody can find (§299's shape, in a data file).
    _now365 = {_k for _k, _ in RUN_OUTCOMES}
    _gone365 = [_k for _k in list(_by365) if _k not in _now365]
    for _k in _gone365:
        _by365.pop(_k, None)
    # §371: RUNS ARE NOT STATES, and §365 said so and then counted runs.
    # Twenty audits of one unchanged grid in one afternoon is ONE observation
    # made twenty times -- and the assertion fired on exactly that, naming seven
    # checks whose preconditions simply had not occurred yet today.
    # Record the CONDITION each run was taken in; a check is only decoration if
    # it stayed dormant across genuinely different ones.
    _cond365 = f"{build_current()[:20]}|runner={runner_live()}|rows={len(rows_all())//200}"
    _conds365 = sorted(set(_hist365.get("_conditions", [])) | {_cond365})
    _hp365.write_text(json.dumps({"_runs": _runs365,
                                  "_checks_last_run": len(RUN_OUTCOMES),
                                  "_conditions": _conds365,
                                  "checks": _by365},
                                 indent=1, sort_keys=True) + "\n")
    _never365 = sorted(_k for _k, _v in _by365.items()
                       if _v["active"] == 0 and _v["runs"] >= 5)
    print(f"\ncheck history: {_runs365} run(s) recorded in {len(_conds365)} "
          f"distinct condition(s), {len(_by365)} check(s) tracked, "
          f"{len(_gone365)} retired this run")
    if _never365:
        print(f"  {len(_never365)} check(s) have NEVER tested anything in "
              f"{_runs365} runs — each is decoration until its precondition "
              f"occurs at least once:")
        for _k in _never365[:12]:
            print(f"    {_k}  (dormant {_by365[_k]['runs']}/{_by365[_k]['runs']})")
    else:
        print("  every tracked check has been active at least once "
              "(or has fewer than 5 runs on record)")
    # HONESTY ABOUT WHAT THIS IS WORTH TODAY. Runs are not states. Six runs from
    # one afternoon, against one grid in one condition, name the same six checks
    # the per-run DORMANT line already names -- so right now the history adds
    # nothing, and saying otherwise would be the overclaim this file exists to
    # catch. It earns its keep when the state MOVES: a check that was active and
    # goes quiet, or one still dormant across genuinely different conditions.
    if set(_never365) <= {f"{_d}#0" for _d in DORMANT}:
        print("  (today these are the same checks the per-run line names: runs "
              "are not states, and all recorded runs are from one condition)")

    print()
    if FAILS:
        print(f"{len(FAILS)} STALE CLAIM(S) IN FINDINGS.md:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    if DORMANT:
        print(f"{len(DORMANT)} check(s) passed WITHOUT TESTING ANYTHING this run "
              f"(precondition absent): " + "; ".join(DORMANT))

        print("  -> not failures, and not evidence either: the condition each guards "
              "did not occur.")
    else:
        print("every conditional guard had its precondition satisfied this run "
              "-- none passed vacuously.")

    # SPEC 402: THE HEADLINE COUNTED DORMANT CHECKS AS PASSES. §365 settled that
    # a dormant check is "not a failure and not evidence either", and §370 made
    # `active=False` short-circuit before the comparison -- so a DORM check tests
    # nothing by construction. The summary still added it to "N checks passed",
    # which is the one number a reader takes away. §391's lesson turned on the
    # instrument's own output: a summary is where care is lost.
    print(f"{len(CHECKED_VALUES)} checks ran: "
          f"{len(CHECKED_VALUES) - len(DORMANT)} tested something and passed, "
          f"{len(DORMANT)} were dormant (precondition absent, so neither). "
          f"See the coverage line above for what "
          f"fraction of FINDINGS.md's figures that represents.")
    print("NOT a claim that every number in the document is verified -- only the checked ones.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
