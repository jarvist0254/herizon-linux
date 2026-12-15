"""Arm 25 -- test-driven repair, and the `TDR(...)` modifier that layers it on
any other arm.

SPEC 4.1: `task -> model -> tests -> failure parser -> model -> patch -> tests`,
where **the test suite is the critic**.  The hypothesis this arm exists to test
is a cheap-token one: that a deterministic critic which costs zero tokens beats
an LLM critic that costs thousands.  So the expensive part of the loop is not
the model -- it is *how much text we re-send*, and that is why the failure
parser is the real component here and the prompt is almost an afterthought.

The parser's job: turn a 12 KB pytest log into ~400 characters that name the
failing test ids, the assertion messages, and the implicated file:line -- and
nothing else.  Handing back the whole log would refill the context every round,
which is precisely the cost the arm claims to avoid.  `notes['tdr']` therefore
records `raw_log_chars` vs `digest_chars` every round: if the reduction is not
large the hypothesis is not being tested, it is being asserted.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any

from farm import config
from farm.recipes import prompts
from farm.recipes.base import Agent, Recipe, RecipeError, RunContext

# --------------------------------------------------------------------------
# failure parser
# --------------------------------------------------------------------------
# `____ test_name ____` block separators in the FAILURES/ERRORS section.
_BLOCK_RE = re.compile(r"^_{3,}\s+(?P<title>.+?)\s+_{3,}\s*$")
_SECTION_RE = re.compile(r"^=+\s*(?P<name>FAILURES|ERRORS)\s*=+\s*$", re.I)
_SUMMARY_RE = re.compile(r"^=+\s*short test summary info\s*=+\s*$", re.I)
# `FAILED tests/test_x.py::TestC::test_y[param] - AssertionError: boom`
_SUMMARY_LINE_RE = re.compile(
    r"^(?P<kind>FAILED|ERROR)\s+(?P<id>\S+?)(?:\s+-\s+(?P<msg>.*))?$")
# location trailer: `tests/test_calc.py:14: AssertionError`
_LOC_RE = re.compile(r"^(?P<file>[^\s:][^:]*\.py):(?P<line>\d+):\s*(?P<exc>.*)$")
# in-traceback file marker: `tests/test_calc.py:14: in test_divide`
_TB_RE = re.compile(r"^(?P<file>[^\s:][^:]*\.py):(?P<line>\d+):\s*in\s+\S+")
_E_LINE_RE = re.compile(r"^E\s{0,4}(?P<msg>.*)$")
_STMT_RE = re.compile(r"^>\s{0,4}(?P<stmt>.+)$")


@dataclass
class TestFailure:
    """One failing test, reduced to what a repairing model actually needs."""

    test_id: str
    file: str | None = None
    line: int | None = None
    exc_type: str | None = None
    message: str = ""
    statement: str = ""
    kind: str = "FAILED"          # FAILED | ERROR
    extra_locations: list[str] = field(default_factory=list)

    @property
    def location(self) -> str:
        return f"{self.file}:{self.line}" if self.file and self.line else (self.file or "")

    def as_dict(self) -> dict:
        return {"test_id": self.test_id, "file": self.file, "line": self.line,
                "exc_type": self.exc_type, "message": self.message,
                "statement": self.statement, "kind": self.kind}


def _norm_id(raw: str) -> str:
    return raw.strip().rstrip(":")


def _title_to_id(title: str) -> str:
    """`ERROR at setup of test_x` / `TestC.test_y` -> a usable test id.

    Block titles are prose, not ids; the short summary is the authoritative
    source and this only has to be good enough to JOIN against it."""
    t = title.strip()
    t = re.sub(r"^ERROR at (?:setup|teardown) of\s+", "", t, flags=re.I)
    return t.replace(".", "::")


def parse_pytest_failures(output: str, *, max_message_chars: int = 220) -> list[TestFailure]:
    """Extract failing test ids, assertion messages and file:line from a pytest log.

    Two passes because pytest tells the truth twice, differently:
      * the FAILURES blocks carry the assertion text and the exact file:line,
      * the `short test summary info` block carries the canonical, parametrised
        test ids.
    Neither alone is sufficient -- the blocks' titles lose parametrisation
    (`test_x[3-4]` becomes `test_x`), and the summary loses the line number.
    So we parse both and join on the test *name*.

    Robust to `-q` (which still prints both sections) and to collection errors,
    where there is no FAILURES section at all and only ERROR lines exist."""
    if not output:
        return []
    lines = output.splitlines()

    # ---- pass 1: FAILURES / ERRORS blocks --------------------------------
    blocks: list[TestFailure] = []
    section: str | None = None
    cur: TestFailure | None = None
    e_lines: list[str] = []
    stmts: list[str] = []
    locs: list[tuple[str, int, str]] = []

    def _flush() -> None:
        nonlocal cur, e_lines, stmts, locs
        if cur is not None:
            msg = " ".join(x.strip() for x in e_lines if x.strip())
            cur.message = msg[:max_message_chars]
            cur.statement = (stmts[-1].strip() if stmts else "")[:max_message_chars]
            if locs:
                # LAST location is the failing frame pytest points at; earlier
                # ones are the call chain and are kept as context, not as the fix site.
                f, ln, exc = locs[-1]
                cur.file, cur.line = f, ln
                cur.exc_type = exc.strip() or cur.exc_type
                cur.extra_locations = [f"{a}:{b}" for a, b, _ in locs[:-1]][:3]
            blocks.append(cur)
        cur, e_lines, stmts, locs = None, [], [], []

    for raw in lines:
        line = raw.rstrip()
        m_sec = _SECTION_RE.match(line.strip())
        if m_sec:
            _flush()
            section = m_sec.group("name").upper()
            continue
        if _SUMMARY_RE.match(line.strip()):
            _flush()
            section = None
            continue
        if section is None:
            continue
        m_blk = _BLOCK_RE.match(line.strip())
        if m_blk:
            _flush()
            cur = TestFailure(test_id=_title_to_id(m_blk.group("title")),
                              kind="ERROR" if section == "ERRORS" else "FAILED")
            continue
        if cur is None:
            continue
        m_e = _E_LINE_RE.match(line)
        if m_e:
            e_lines.append(m_e.group("msg"))
            continue
        m_s = _STMT_RE.match(line.strip())
        if m_s:
            stmts.append(m_s.group("stmt"))
            continue
        m_tb = _TB_RE.match(line.strip())
        if m_tb:
            locs.append((m_tb.group("file"), int(m_tb.group("line")), ""))
            continue
        m_loc = _LOC_RE.match(line.strip())
        if m_loc:
            locs.append((m_loc.group("file"), int(m_loc.group("line")), m_loc.group("exc")))
    _flush()

    # ---- pass 2: short test summary ---------------------------------------
    summary: list[TestFailure] = []
    in_summary = False
    for raw in lines:
        s = raw.strip()
        if _SUMMARY_RE.match(s):
            in_summary = True
            continue
        if in_summary and s.startswith("="):
            break
        m = _SUMMARY_LINE_RE.match(s)
        if not m:
            continue
        if not in_summary and m.group("kind") != "ERROR":
            continue                      # avoid matching prose outside the block
        tid = _norm_id(m.group("id"))
        if "::" not in tid and not tid.endswith(".py"):
            continue
        summary.append(TestFailure(test_id=tid, kind=m.group("kind"),
                                   message=(m.group("msg") or "")[:max_message_chars]))

    # ---- join -------------------------------------------------------------
    if not summary:
        return blocks
    by_name: dict[str, TestFailure] = {}
    for b in blocks:
        by_name[b.test_id.split("::")[-1].split("[")[0]] = b
    merged: list[TestFailure] = []
    for s in summary:
        name = s.test_id.split("::")[-1].split("[")[0]
        b = by_name.get(name)
        if b is None:
            if "::" in s.test_id:
                s.file = s.test_id.split("::")[0]
            merged.append(s)
            continue
        merged.append(TestFailure(
            test_id=s.test_id,                       # canonical, parametrised
            file=b.file or (s.test_id.split("::")[0] if "::" in s.test_id else None),
            line=b.line, exc_type=b.exc_type,
            message=b.message or s.message, statement=b.statement,
            kind=s.kind, extra_locations=b.extra_locations))
    seen: set[str] = set()
    out: list[TestFailure] = []
    for f in merged:
        if f.test_id in seen:
            continue
        seen.add(f.test_id)
        out.append(f)
    return out


def failure_digest(failures: list[TestFailure], *, max_failures: int = 5,
                   max_chars: int = 1800) -> str:
    """Render the ONLY thing the repairing model is allowed to see.

    Capped at 5 failures because a model handed 40 fixes one and forgets the
    rest; the loop's next round re-runs the suite and surfaces the remainder
    anyway.  Capped at 1800 chars because the whole claim of this arm is that
    the critic is cheap."""
    if not failures:
        return "All tests pass."
    shown = failures[:max_failures]
    parts = [f"{len(failures)} failing test(s)"
             + (f" (showing first {len(shown)})" if len(shown) < len(failures) else "") + ":"]
    for i, f in enumerate(shown, 1):
        parts.append(f"\n{i}. {f.test_id}   [{f.kind}]")
        if f.location:
            parts.append(f"   at {f.location}" + (f"  {f.exc_type}" if f.exc_type else ""))
        if f.statement:
            parts.append(f"   failing line: {f.statement}")
        if f.message:
            parts.append(f"   error: {f.message}")
        if f.extra_locations:
            parts.append(f"   call chain: {', '.join(f.extra_locations)}")
    text = "\n".join(parts)
    return text[:max_chars]


# --------------------------------------------------------------------------
# running the suite without an LLM in the way
# --------------------------------------------------------------------------
@dataclass
class SuiteRun:
    ok: bool
    output: str
    passed: int = 0
    failed: int = 0
    errors: int = 0
    total: int = 0
    pass_rate: float = 0.0
    no_tests: bool = False
    error: str | None = None

    @property
    def green(self) -> bool:
        return self.ok and not self.no_tests and self.failed == 0 and self.errors == 0


async def run_suite(sb: Any, *, target: str | None = None, k: str | None = None) -> SuiteRun:
    """Run pytest through the sandboxed tool, off the event loop.

    Deliberately the SAME code path the models use (`tools.dispatch`), so the
    critic the harness applies and the critic the model sees cannot diverge --
    and so the run lands in the audit log like any other tool call."""
    try:
        from farm import tools as toolmod
    except Exception as e:
        return SuiteRun(False, "", error=f"tools_unavailable: {type(e).__name__}: {e}")
    args: dict[str, Any] = {}
    if target:
        args["target"] = target
    if k:
        args["k"] = k
    res = await asyncio.to_thread(toolmod.dispatch, "run_pytest", args, sb)
    meta = getattr(res, "meta", None) or {}
    return SuiteRun(
        ok=bool(getattr(res, "ok", False)),
        output=str(getattr(res, "content", "") or ""),
        passed=int(meta.get("passed", 0)), failed=int(meta.get("failed", 0)),
        errors=int(meta.get("errors", 0)), total=int(meta.get("total", 0)),
        pass_rate=float(meta.get("pass_rate", 0.0)),
        no_tests=bool(meta.get("no_tests", False)),
        error=getattr(res, "error", None),
    )


# --------------------------------------------------------------------------
# the modifier
# --------------------------------------------------------------------------
class TDR(Recipe):
    """Layer a test-driven repair loop onto any base arm.

    ONE QUESTION: is verification, not more model, the missing ingredient?
    COMPARE AGAINST: its own base arm, always -- `arm05-tdr` means nothing
    except next to `arm05`.  SPEC 4.1: if the TDR variant wins, the finding
    reframes the whole project.

    Implemented by calling `base.execute(ctx)` inside THIS arm's envelope rather
    than `base.run()`: one admission gate, one Sampler, one stats list.  Nesting
    two envelopes would double-count VRAM-seconds and evict the base's models
    mid-run."""

    def __init__(self, base: Recipe, *, max_rounds: int = 3, id: str | None = None,
                 name: str | None = None, repair_slot: str | None = None,
                 test_target: str | None = None, append_verdict: bool = True):
        if not isinstance(base, Recipe):
            raise RecipeError(f"TDR wraps a Recipe, got {type(base).__name__}")
        # Whether the `[TDR] ...` verdict is appended to the ANSWER STRING.
        #
        # True in the tournament, where the banner is inert -- graders read the
        # sandbox, and the string is compared against nothing. False when the
        # gateway serves a human: a PyCharm user who asked a question received
        # "pong\n\n[TDR] TESTS STILL FAILING: 0 failed / 107 errors after 3
        # repair round(s)", a report about an unrelated workspace stapled to
        # their answer. The same verdict is already in `notes["tdr"]["final"]`
        # as structured data, so nothing is lost by not concatenating it.
        self.append_verdict = bool(append_verdict)
        self.base = base
        self.max_rounds = int(max_rounds)
        self.test_target = test_target
        self.slots = dict(base.slots)
        self.ctx_override = dict(getattr(base, "ctx_override", {}) or {})
        self.residency = base.residency
        self.dense = base.dense
        self.allow_self_review = True     # the critic is pytest, not a model
        self.id = id or f"{base.id}-tdr"
        self.name = name or f"{base.name} + test-driven repair"
        self.question = ("does a zero-token deterministic critic (the test suite) beat "
                         f"adding more model? [{base.id} + TDR]")
        self.compare_to = (base.id,) + tuple(base.compare_to)
        self._repair_slot = repair_slot
        if repair_slot and repair_slot not in self.slots:
            raise RecipeError(f"{self.id}: repair_slot {repair_slot!r} not in slots {self.slots}")

    # -- delegate configuration -------------------------------------------
    @property
    def models(self) -> list[str]:
        return self.base.models

    def pinned_models(self) -> list[str]:
        return self.base.pinned_models()

    def repair_model(self) -> str:
        if self._repair_slot:
            return self.slots[self._repair_slot]
        return self.base.repair_model()

    def with_slots(self, **slots: str) -> "TDR":
        return TDR(self.base.with_slots(**slots), max_rounds=self.max_rounds,
                   id=self.id, name=self.name, repair_slot=self._repair_slot,
                   test_target=self.test_target)

    def _require_fit(self) -> dict:
        return self.base._require_fit()

    # -- the loop ----------------------------------------------------------
    async def execute(self, ctx: RunContext) -> str:
        answer = await self.base.execute(ctx)
        rounds: list[dict] = []
        tdr_notes: dict[str, Any] = {
            "base_arm": self.base.id, "max_rounds": self.max_rounds,
            "repair_model": self.repair_model(), "rounds": rounds,
        }
        ctx.note("tdr", tdr_notes)

        first = await run_suite(ctx.sb, target=self.test_target)
        if first.error and not first.output:
            tdr_notes["skipped"] = f"suite unavailable: {first.error}"
            return answer
        if first.no_tests:
            # SPEC 9.5: silent absence is a failure.  An arm whose critic never
            # ran must SAY so, or it will be read as "TDR added nothing".
            tdr_notes["skipped"] = "no tests in this workspace -- the critic never ran"
            tdr_notes["initial"] = _suite_note(first)
            return answer
        tdr_notes["initial"] = _suite_note(first)

        repairer = Agent(ctx, "repairer", self.repair_model(), prompts.REPAIR)
        suite = first
        tried: list[str] = []

        for rnd in range(1, self.max_rounds + 1):
            if suite.green:
                break
            failures = parse_pytest_failures(suite.output)
            digest = failure_digest(failures)
            raw_chars = len(suite.output)
            # THE measured claim of this arm: how little we re-send.
            entry = {
                "round": rnd,
                "failed_before": suite.failed, "errors_before": suite.errors,
                "pass_rate_before": suite.pass_rate,
                "failing_ids": [f.test_id for f in failures][:10],
                "raw_log_chars": raw_chars,
                "digest_chars": len(digest),
                "reduction_x": round(raw_chars / len(digest), 2) if digest else 0.0,
                "repeat_of_previous": digest in tried,
            }
            tried.append(digest)
            brief = (f"TASK:\n{ctx.prompt}\n\n"
                     f"The test suite is failing. Only the extracted failures are shown; "
                     f"read the named files yourself.\n\n{digest}")
            entry["prompt_chars"] = len(brief)
            try:
                patch_note = await repairer.work(brief, phase=f"tdr-repair-{rnd}",
                                                 max_steps=max(6, ctx.max_steps // 2))
            except Exception as e:
                entry["repair_error"] = f"{type(e).__name__}: {e}"
                rounds.append(entry)
                break
            suite = await run_suite(ctx.sb, target=self.test_target)
            entry.update(failed_after=suite.failed, errors_after=suite.errors,
                         pass_rate_after=suite.pass_rate,
                         improved=suite.failed + suite.errors <
                                  entry["failed_before"] + entry["errors_before"])
            rounds.append(entry)
            if patch_note:
                answer = patch_note
            if suite.green:
                break

        tdr_notes["final"] = _suite_note(suite)
        tdr_notes["green"] = suite.green
        tdr_notes["rounds_used"] = len(rounds)
        raw_total = sum(r.get("raw_log_chars", 0) for r in rounds)
        dig_total = sum(r.get("digest_chars", 0) for r in rounds)
        tdr_notes["chars_saved_vs_full_log"] = raw_total - dig_total
        tdr_notes["digest_share_of_log"] = round(dig_total / raw_total, 4) if raw_total else None
        verdict = "TESTS PASS" if suite.green else (
            f"TESTS STILL FAILING: {suite.failed} failed / {suite.errors} errors "
            f"after {len(rounds)} repair round(s)")
        tdr_notes["verdict"] = verdict
        if not self.append_verdict:
            return answer.strip()
        return f"{answer}\n\n[TDR] {verdict} (pass_rate={suite.pass_rate})".strip()


def _suite_note(s: SuiteRun) -> dict:
    return {"passed": s.passed, "failed": s.failed, "errors": s.errors,
            "total": s.total, "pass_rate": s.pass_rate, "no_tests": s.no_tests,
            "tool_error": s.error}


# --------------------------------------------------------------------------
# arm 25 proper -- the standalone category
# --------------------------------------------------------------------------
class _Arm25Base(Recipe):
    """The bare builder that arm 25 wraps.  Not registered on its own: without
    the TDR loop this is just arm 1 at a different size."""

    id = "arm25-base"
    name = "single builder (TDR substrate)"
    residency = "concurrent"
    default_slots = {"builder": config.ANCHOR_7B}

    async def execute(self, ctx: RunContext) -> str:
        builder = Agent(ctx, "builder", self.slots["builder"], prompts.BUILDER)
        return await builder.work(ctx.prompt, phase="build")


class Arm25(TDR):
    """ARM 25 -- test-driven repair loop, standalone.

    ONE QUESTION: can a test suite replace an LLM critic outright, at a fraction
    of the tokens?
    COMPARE AGAINST: arm 10 (builder -> critic -> validator, the LLM-critic
    equivalent) and arm 2 (self-review).  SPEC 10.4 pairs C9 against C7."""

    def __init__(self, slots: dict[str, str] | None = None, *, max_rounds: int = 3,
                 id: str | None = None, name: str | None = None, **kw):
        super().__init__(_Arm25Base(slots), max_rounds=max_rounds,
                         id=id or "arm25", name=name or "test-driven repair loop", **kw)
        self.question = ("do tests, as the critic, beat an LLM critic per token "
                         "spent?")
        self.compare_to = ("arm10", "arm02", "arm01")
