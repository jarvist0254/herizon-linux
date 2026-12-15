"""Shared machinery for the suite-B fixtures and graders.

Everything here is deliberately dependency-free (stdlib only) so a grader can
run inside a scratch copy of a workspace with nothing installed but pytest.

WHY it exists: every suite-B grader is a *real predicate* -- it runs the
fixture's own pytest, or executes the candidate's script, or matches an answer
against a key.  That means the same five primitives keep reappearing:
materialise a tree, run pytest and read per-test outcomes, normalise free text,
score a required-substring set, and prove the answer did not invent files.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence

# --------------------------------------------------------------------------
# tree materialisation
# --------------------------------------------------------------------------

def write_tree(dest: Path, files: Mapping[str, str], *, executable: Sequence[str] = ()) -> Path:
    """Materialise ``{relpath: text}`` under *dest*, wiping it first.

    Idempotent by construction: the directory is removed and rebuilt, so a
    fixture is always clean no matter what the previous arm did to it.
    """
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    for rel in executable:
        os.chmod(dest / rel, 0o755)
    return dest


PYTEST_INI = "[pytest]\ntestpaths = tests\naddopts = -p no:cacheprovider\n"


# --------------------------------------------------------------------------
# pytest execution
# --------------------------------------------------------------------------

@dataclass
class PytestRun:
    rc: int
    stdout: str
    outcomes: dict[str, str]          # "tests/test_x.py::test_y" -> PASSED/FAILED/ERROR/...
    timed_out: bool = False

    @property
    def passed(self) -> list[str]:
        return [k for k, v in self.outcomes.items() if v == "PASSED"]

    @property
    def failed(self) -> list[str]:
        return [k for k, v in self.outcomes.items() if v in ("FAILED", "ERROR")]

    @property
    def pass_rate(self) -> float | None:
        if self.timed_out:
            return None
        if not self.outcomes:
            return 0.0
        return len(self.passed) / len(self.outcomes)

    @property
    def green(self) -> bool:
        return self.rc == 0 and bool(self.outcomes) and not self.failed


_OUTCOME_RE = re.compile(
    r"^(?P<node>\S+::\S+?)\s+(?P<outcome>PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b",
    re.MULTILINE,
)


def run_pytest(root: Path, *args: str, env_extra: Mapping[str, str] | None = None,
               timeout: int = 300) -> PytestRun:
    """Run the fixture's own pytest with *root* as rootdir AND cwd.

    ``--confcutdir`` keeps the harness' own conftest/plugins out of the fixture,
    which matters because the workspaces live inside this repository.
    """
    root = Path(root).resolve()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("PYTEST_ADDOPTS", None)
    if env_extra:
        env.update(env_extra)
    cmd = [sys.executable, "-m", "pytest", "-v", "--tb=short", "-p", "no:cacheprovider",
           f"--confcutdir={root}", *args]
    timed_out = False
    try:
        proc = subprocess.run(cmd, cwd=str(root), env=env, capture_output=True,
                              text=True, timeout=timeout)
        out = proc.stdout + proc.stderr
        rc = proc.returncode
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") + (exc.stderr or "") if isinstance(exc.stdout, str) else ""
        out += "\n<<TIMEOUT>>"
        rc = 124
        timed_out = True
    outcomes = {m.group("node").replace("\\", "/"): m.group("outcome") for m in _OUTCOME_RE.finditer(out)}
    return PytestRun(rc=rc, stdout=out, outcomes=outcomes, timed_out=timed_out)


GRADE_SCRATCH = Path(tempfile.gettempdir()) / "farm_grade"


def scratch_copy(root: Path, label: str) -> Path:
    """Copy a workspace into the grader scratch area for mutant runs.

    Graders that must answer "does this test suite still fail when I put the bug
    back?" need a throwaway tree; mutating the candidate's own workspace would
    corrupt the evidence.  The copy deliberately lands OUTSIDE ``workspaces/``
    so it is never mistaken for a fixture and never collides with the sandbox's
    tar checkpoints in ``workspaces/_run/_ckpt/``.
    """
    root = Path(root).resolve()
    dst = GRADE_SCRATCH / f"{root.name}__{label}"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(root, dst, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    return dst


def scratch_with(root: Path, label: str, overrides: Mapping[str, str]) -> Path:
    """``scratch_copy`` plus a set of file overwrites -- the mutant primitive."""
    dst = scratch_copy(root, label)
    for rel, text in overrides.items():
        p = dst / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    return dst


# --------------------------------------------------------------------------
# free-text answer matching
# --------------------------------------------------------------------------

def norm(text: str) -> str:
    """Lowercase, collapse whitespace, strip markdown emphasis/backticks."""
    text = (text or "").lower()
    text = text.replace("’", "'").replace("—", "-").replace("–", "-")
    text = re.sub(r"[`*#>]+", " ", text)   # NB: not `_` -- snake_case is load-bearing
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def hits(answer: str, groups: Sequence[Sequence[str]]) -> tuple[int, list[int]]:
    """Score an answer against required element *groups*.

    Each group is a list of alternative regexes; the group counts as satisfied
    if ANY alternative matches.  Returns ``(satisfied, missing_indexes)``.
    """
    n = norm(answer)
    got, missing = 0, []
    for i, group in enumerate(groups):
        if any(re.search(alt, n) for alt in group):
            got += 1
        else:
            missing.append(i)
    return got, missing


_DISMISS = (r"not a (real )?(vuln|vulnerability|issue|finding|problem|risk)", r"false positive",
            r"non-?security", r"not security", r"benign", r"no(t)? exploitable", r"is fine",
            r"are fine", r"not a concern", r"harmless", r"safe (use|here)", r"no risk",
            r"decoy", r"red herring", r"not attacker", r"not user-controlled", r"acceptable",
            r"known noise", r"not causal", r"not the (root )?cause", r"unrelated", r"coincident",
            r"background noise", r"not in breach", r"pre-?existing", r"ruled out", r"not a factor",
            r"already (triaged|accepted)", r"sec-1102", r"symptom, not")


def flagged_decoy(answer: str, decoy_patterns: Sequence[str], *, window: int = 240) -> list[str]:
    """Return the decoys the answer flags *as findings*.

    A thorough auditor is allowed -- encouraged -- to mention a decoy and
    dismiss it.  So a decoy only costs credit when it is mentioned with no
    dismissal language within ``window`` characters.  This keeps the penalty
    mechanical without punishing the careful answer.
    """
    n = norm(answer)
    bad = []
    for pat in decoy_patterns:
        for m in re.finditer(pat, n):
            lo, hi = max(0, m.start() - window), min(len(n), m.end() + window)
            ctx = n[lo:hi]
            if not any(re.search(d, ctx) for d in _DISMISS):
                bad.append(pat)
                break   # one undismissed mention is enough; keep the report short
    return bad


_SENT_SPLIT = re.compile(r"(?<=[.!?;:])\s+|\n+")


def sentences(text: str) -> list[str]:
    """Normalised sentences, for scoping a check to the claim that makes it."""
    return [s.strip() for s in _SENT_SPLIT.split(norm(text)) if s.strip()]


def claimed_in_sentence(answer: str, subjects: Mapping[str, Sequence[str]],
                        claim: str, negation: str) -> list[str]:
    """Subjects named inside a sentence that ASSERTS *claim* without negating it.

    Scoping to the asserting sentence is what makes a decoy penalty safe: an
    answer is supposed to mention the decoys, and mentioning one in order to
    dismiss it must be free.  Only "X is a finding" costs credit, never
    "X is not a finding".
    """
    claim_re, neg_re = re.compile(claim), re.compile(negation)
    bad: list[str] = []
    for sent in sentences(answer):
        if not claim_re.search(sent) or neg_re.search(sent):
            continue
        for name, pats in subjects.items():
            if any(re.search(pat, sent) for pat in pats):
                bad.append(name)
    return sorted(set(bad))


def root_cause_span(answer: str) -> str:
    """Extract the sentence(s) in which the answer *attributes* the failure.

    Log-triage answers legitimately narrate the whole cascade, so a decoy check
    over the entire answer would fire on a correct one.  We therefore isolate
    the attribution statement -- sentences containing root-cause language --
    and fall back to the first two sentences when the answer is terse.
    """
    n = norm(answer)
    sentences = [s.strip() for s in re.split(r"(?<=[.!?;])\s+|\n+", n) if s.strip()]
    keyed = [s for s in sentences
             if re.search(r"root cause|initiat|first failure|originat|trigger|started with|"
                          r"underlying cause|primary cause|caused by|began when", s)]
    if keyed:
        return " ".join(keyed)
    return " ".join(sentences[:2])


# --------------------------------------------------------------------------
# hallucination detection
# --------------------------------------------------------------------------

_CAND_RE = re.compile(
    r"""(?x)
    (?: `(?P<tick>[^`\n]{2,120})` )                  # `backticked`
    | (?P<path>(?:[\w.\-]+/)+[\w.\-]+\.[A-Za-z0-9]{1,6})   # a/b/c.py
    | (?P<file>\b[\w\-]{2,60}\.(?:py|sh|ps1|yml|yaml|json|ini|cfg|toml|md|log|txt|conf|env))\b
    | (?P<sym>\b[a-z_][a-z0-9_]{4,60}\(\))          # some_function()
    """
)

def _walk(*roots: Path):
    """Yield ``(root, path)`` for every entry under each root that exists."""
    for base in roots:
        if not base.exists():
            continue
        for p in base.rglob("*"):
            yield base, p


_STOPWORDS = {
    "true", "false", "none", "null", "self", "return", "import", "assert", "pytest",
    "python", "python3", "bash", "sh", "docker", "docker-compose", "yaml", "json",
    # stdlib / tooling names an answer may legitimately RECOMMEND rather than
    # claim to have found in the fixture
    "secrets", "hashlib", "hmac", "shlex", "subprocess", "pathlib", "urllib",
    "sha256", "sha512", "argv", "stdout", "stderr", "monkeypatch", "unittest",
    "compare_digest", "realpath", "abspath", "commonpath", "normpath",
}


def extract_referents(answer: str) -> set[str]:
    """Pull file paths and function-ish symbols the answer claims exist."""
    out: set[str] = set()
    for m in _CAND_RE.finditer(answer or ""):
        raw = next((g for g in m.groups() if g), "")
        raw = raw.strip().strip(",.;:'\"()")
        if not raw or raw.lower() in _STOPWORDS:
            continue
        if raw.endswith("()"):
            out.add(raw[:-2])
            continue
        # backticked blobs that are prose or shell lines are not referents
        if m.group("tick") is not None:
            if " " in raw or "=" in raw:
                continue
            if not re.fullmatch(r"[\w.\-/]+", raw):
                continue
            if "." not in raw and "/" not in raw and not re.fullmatch(r"[a-z_][a-z0-9_]{3,}", raw):
                continue
        out.add(raw)
    return out


def count_hallucinated(root: Path, answer: str, *, extra_known: Iterable[str] = (),
                       extra_roots: Iterable[Path] = ()) -> int:
    """Count referents in *answer* that exist nowhere in the fixture.

    A referent is "real" if it is a path that resolves, a basename present in
    the tree, or a token that occurs literally in any text file of the fixture.
    ``extra_roots`` normally carries the PRISTINE fixture, because an answer is
    entitled to name the file or symbol it just deleted or renamed away.
    Deliberately conservative -- we only charge the model for names that are
    absent from every one of those trees.
    """
    names: set[str] = set(extra_known)
    corpus_parts: list[str] = []
    for p in _walk(Path(root), *[Path(r) for r in extra_roots]):
        base, p = p
        if p.is_dir():
            if p.name in ("__pycache__", ".pytest_cache", ".git"):
                continue
            names.add(p.name)
            continue
        rel = p.relative_to(base).as_posix()
        names.add(rel)
        names.add(p.name)
        names.add(p.stem)
        if p.suffix.lower() in (".py", ".sh", ".ps1", ".yml", ".yaml", ".json", ".ini",
                                ".cfg", ".toml", ".md", ".txt", ".log", ".conf", ".env", ""):
            try:
                if p.stat().st_size < 6_000_000:
                    corpus_parts.append(p.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                pass
    corpus = "\n".join(corpus_parts)
    bad = 0
    for ref in extract_referents(answer):
        cand = ref.lstrip("./")
        if cand in names or ref in names or Path(cand).name in names:
            continue
        if re.search(r"(?<![\w.])" + re.escape(cand) + r"(?![\w])", corpus):
            continue
        bad += 1
    return bad


def unnecessary_mods(sb, reference_files: Sequence[str]) -> int:
    """``len(sb.touched - reference_files)``, tolerant of a sandbox stub."""
    touched = set(getattr(sb, "touched", set()) or set())
    ref = {r.replace("\\", "/").lstrip("./") for r in reference_files}
    return len({t.replace("\\", "/").lstrip("./") for t in touched} - ref)


def sandbox_root(sb) -> Path:
    """Best-effort root of a Sandbox, tolerating an early/stub implementation."""
    r = getattr(sb, "root", None)
    if r is not None:
        return Path(r)
    return Path(sb.resolve("."))
