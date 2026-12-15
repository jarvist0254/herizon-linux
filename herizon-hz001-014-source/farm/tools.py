"""The tool surface every local model sees, and the dispatcher behind it.

Two hard rules, both from SPEC 8.1:

1. **dispatch never raises.** A 3B model will emit malformed arguments, invent
   tool names, and pass an int where a string belongs.  Every one of those is a
   *measurement* (`invalid_tool_calls`), not a crash -- an exception here would
   kill the arm and destroy the datapoint that the arm exists to collect.
2. **Every call is audited**, allowed or not, with a hash of what came back.
   The audit log is the metric source; a tool call that skips it is a hole in
   the scorecard, not just in the trail.

Schema style note: descriptions are written *at* small models.  "Use a
workspace-relative path" appears in every path-taking tool because a 3B
otherwise reaches for `/home/user/project/...` on the first turn and burns two
steps on the denial.  Verbosity in the schema is cheaper than a wasted step.

Shell threat model, stated honestly: this is a jail against a model *wandering*,
not against an adversary.  `python3` is on the allowlist and can obviously do
anything Python can do.  The allowlist exists so that the common failure modes
-- `pip install`, `curl`, `rm -rf /`, `apt-get` -- are refused deterministically
and land in the audit log as denials.
"""
from __future__ import annotations

import fnmatch
import difflib
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from farm.sandbox import Sandbox, SandboxError

# 16 KiB is roughly 4k tokens.  Anything larger and a single tool result evicts
# the task statement from a 8k-context router's window.
MAX_OUTPUT_BYTES = 16 * 1024
PYTEST_TAIL_BYTES = 8 * 1024
SHELL_TIMEOUT_S = 60
PYTEST_TIMEOUT_S = 300

# Deny-by-default: first token of every pipeline segment must be in here.
SHELL_ALLOWLIST: frozenset[str] = frozenset({
    "ls", "cat", "head", "tail", "grep", "find", "wc", "python", "python3",
    "pytest", "git", "diff", "sed", "awk", "sort", "uniq", "echo", "pwd", "rg",
})

# Checked BEFORE the allowlist so that adding one of these to the allowlist by
# accident still does not open egress.  SPEC 8.1: no network from local tools.
SHELL_DENYLIST: frozenset[str] = frozenset({
    "curl", "wget", "nc", "ncat", "netcat", "ssh", "scp", "sftp", "rsync",
    "telnet", "ftp", "pip", "pip3", "apt", "apt-get", "npm", "npx", "yarn",
    "conda", "docker", "kubectl", "aws", "gcloud", "az", "http", "httpie",
})

# Rejected, never sanitised: each of these can smuggle a second command past a
# first-token check, and a rewrite rule that "cleans" them is a bug farm.
# `>` is in the list because redirection writes files outside the jail check --
# writes go through write_file, which resolves.  `|` is deliberately ALLOWED
# and handled by validating every segment (`grep x | wc -l` is a real workflow).
SHELL_FORBIDDEN: tuple[tuple[str, str], ...] = (
    (";", "semicolon"), ("&&", "and-chain"), ("||", "or-chain"), ("&", "background"),
    ("`", "backtick"), ("$(", "command-substitution"), ("<(", "process-substitution"),
    (">(", "process-substitution"), (">", "redirect"), ("\n", "newline"),
)


@dataclass
class ToolResult:
    ok: bool
    content: str
    error: str | None = None
    meta: dict = field(default_factory=dict)


# --------------------------------------------------------------------------
# schemas
# --------------------------------------------------------------------------
def _fn(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


_REL = "Workspace-relative path (e.g. 'src/app.py'). Absolute paths outside the workspace are refused."

TOOLS: list[dict] = [
    _fn("read_file",
        "Read a text file from the workspace. " + _REL +
        " Use start/end to page through a large file instead of reading it whole.",
        {"path": {"type": "string", "description": _REL},
         "start": {"type": "integer", "description": "First line to return, 1-based inclusive. Omit for line 1."},
         "end": {"type": "integer", "description": "Last line to return, 1-based inclusive. Omit for end of file."}},
        ["path"]),

    _fn("list_dir",
        "List files and directories. " + _REL + " Defaults to the workspace root. "
        "depth=1 lists one level; raise it to see nested files.",
        {"path": {"type": "string", "description": _REL + " Defaults to '.'."},
         "depth": {"type": "integer", "description": "Levels to descend. 1 = immediate children. Max 5."}},
        []),

    _fn("grep",
        "Search file contents with a Python regular expression. Returns 'path:line: text' "
        "matches. " + _REL + " Use glob to restrict which files are searched.",
        {"pattern": {"type": "string", "description": "Python regular expression."},
         "path": {"type": "string", "description": _REL + " File or directory. Defaults to '.'."},
         "glob": {"type": "string", "description": "Filename filter, e.g. '*.py'. Omit to search all text files."}},
        ["pattern"]),

    _fn("write_file",
        "Write a file, creating it and any parent directories, replacing any existing "
        "content. " + _REL + " Prefer edit_file for a small change to an existing file.",
        {"path": {"type": "string", "description": _REL},
         "content": {"type": "string", "description": "Full new file content."}},
        ["path", "content"]),

    _fn("edit_file",
        "Replace an exact substring in an existing file. " + _REL +
        " 'old' must appear exactly once -- include surrounding lines to make it unique. "
        "Fails without changing anything if 'old' is missing or ambiguous.",
        {"path": {"type": "string", "description": _REL},
         "old": {"type": "string", "description": "Exact text to replace, including indentation."},
         "new": {"type": "string", "description": "Replacement text."}},
        ["path", "old", "new"]),

    _fn("run_pytest",
        "Run the workspace test suite with pytest and return pass/fail counts plus the "
        "tail of the output. Use this to check your work before finishing.",
        {"target": {"type": "string", "description": "Workspace-relative test file or directory. Omit to run everything."},
         "k": {"type": "string", "description": "pytest -k expression to select tests by name."}},
        []),

    _fn("run_shell",
        "Run one read-only shell command in the workspace root. Allowed commands: "
        + " ".join(sorted(SHELL_ALLOWLIST)) +
        ". Pipes are allowed; ';', '&&', '||', backticks, '$(...)' and redirection are not. "
        "No network access. Use write_file to create files, not redirection.",
        {"cmd": {"type": "string", "description": "The command line, e.g. 'grep -rn TODO src'."}},
        ["cmd"]),

    _fn("finish",
        "Finish the task and return your final answer. Call this exactly once, last, "
        "after you have verified your work.",
        {"answer": {"type": "string", "description": "The final answer or a summary of the change you made."}},
        ["answer"]),
]

TOOL_NAMES: frozenset[str] = frozenset(t["function"]["name"] for t in TOOLS)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _sha12(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]


def _truncate(text: str, limit: int = MAX_OUTPUT_BYTES) -> str:
    """Byte-bounded, with the loss stated.  A silent cut makes a model confidently
    reason about a file whose second half it never saw."""
    raw = text.encode("utf-8", "replace")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", "ignore") + f"\n[truncated {len(raw) - limit} bytes]"


def _tail(text: str, limit: int = PYTEST_TAIL_BYTES) -> str:
    raw = text.encode("utf-8", "replace")
    if len(raw) <= limit:
        return text
    return f"[truncated {len(raw) - limit} bytes]\n" + raw[-limit:].decode("utf-8", "ignore")


def _audit_args(args: dict, limit: int = 300) -> dict:
    """Shrink arguments for the log.  write_file content is often the whole file;
    logging it verbatim turns the audit trail into a second copy of the repo."""
    out: dict[str, str] = {}
    for k, v in (args or {}).items():
        s = v if isinstance(v, str) else repr(v)
        out[k] = s if len(s) <= limit else s[:limit] + f"...[+{len(s) - limit} chars]"
    return out


def _need_str(args: dict, key: str, *, required: bool = True,
              default: str | None = None) -> str | None:
    if key not in args or args[key] is None:
        if required:
            raise ValueError(f"missing required argument '{key}'")
        return default
    v = args[key]
    if not isinstance(v, str):
        # Models routinely send a bare number for a path. Coerce scalars, refuse
        # structures -- a dict here means the model misunderstood the schema.
        if isinstance(v, (int, float)):
            return str(v)
        raise ValueError(f"argument '{key}' must be a string, got {type(v).__name__}")
    return v


def _need_int(args: dict, key: str, default: int | None = None) -> int | None:
    if key not in args or args[key] is None or args[key] == "":
        return default
    try:
        return int(args[key])
    except (TypeError, ValueError):
        raise ValueError(f"argument '{key}' must be an integer, got {args[key]!r}")


_BINARY_SNIFF = 4096


def _is_probably_text(p: Path) -> bool:
    try:
        chunk = p.open("rb").read(_BINARY_SNIFF)
    except OSError:
        return False
    return b"\x00" not in chunk


# --------------------------------------------------------------------------
# tools
# --------------------------------------------------------------------------
def _read_file(args: dict, sb: Sandbox) -> ToolResult:
    rel = _need_str(args, "path")
    start = _need_int(args, "start")
    end = _need_int(args, "end")
    p = sb.resolve(rel)
    if not p.exists() or p.is_dir():
        # A read of something that is not there is the hallucination signal.
        sb.note_missing(rel)
        return ToolResult(False, "", "no_such_file")
    if not _is_probably_text(p):
        return ToolResult(False, "", "binary_file")
    text = p.read_text(encoding="utf-8", errors="replace")
    meta: dict = {"path": sb.relpath(p)}
    if start is not None or end is not None:
        lines = text.splitlines()
        lo = max(1, start or 1)
        hi = min(len(lines), end if end is not None else len(lines))
        if lo > len(lines):
            return ToolResult(False, "", f"bad_args: start {lo} is past end of file ({len(lines)} lines)")
        # Numbered so the model can quote a line back and edit_file can find it.
        text = "\n".join(f"{i:>6}\t{lines[i - 1]}" for i in range(lo, hi + 1))
        meta.update(lines=len(lines), start=lo, end=hi)
    else:
        meta["lines"] = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
    return ToolResult(True, _truncate(text), None, meta)


def _list_dir(args: dict, sb: Sandbox) -> ToolResult:
    rel = _need_str(args, "path", required=False, default=".") or "."
    depth = max(1, min(5, _need_int(args, "depth", 1) or 1))
    p = sb.resolve(rel)
    if not p.exists():
        sb.note_missing(rel)
        return ToolResult(False, "", "no_such_file")
    if p.is_file():
        return ToolResult(True, f"{sb.relpath(p)}\t{p.stat().st_size}", None, {"entries": 1})
    rows: list[str] = []
    base_depth = len(p.resolve().parts)
    for child in sorted(p.rglob("*"), key=lambda x: x.as_posix()):
        if len(child.parts) - base_depth > depth:
            continue
        if any(part in (".git", "__pycache__", ".pytest_cache") for part in child.parts):
            continue
        try:
            rel_c = sb.relpath(child)
        except ValueError:
            continue
        rows.append(f"{rel_c}/" if child.is_dir() else f"{rel_c}\t{child.stat().st_size}")
    body = "\n".join(rows) or "(empty)"
    return ToolResult(True, _truncate(body), None, {"entries": len(rows)})


def _grep(args: dict, sb: Sandbox) -> ToolResult:
    pattern = _need_str(args, "pattern")
    rel = _need_str(args, "path", required=False, default=".") or "."
    glob = _need_str(args, "glob", required=False)
    try:
        rx = re.compile(pattern)
    except re.error as e:
        raise ValueError(f"invalid regex: {e}")
    p = sb.resolve(rel)
    if not p.exists():
        sb.note_missing(rel)
        return ToolResult(False, "", "no_such_file")

    files = [p] if p.is_file() else sorted(
        f for f in p.rglob("*")
        if f.is_file() and not any(x in (".git", "__pycache__", ".pytest_cache") for x in f.parts)
    )
    if glob:
        files = [f for f in files if fnmatch.fnmatch(f.name, glob)]

    hits: list[str] = []
    scanned = 0
    for f in files:
        if not _is_probably_text(f):
            continue
        scanned += 1
        try:
            for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{sb.relpath(f)}:{i}: {line.rstrip()[:300]}")
                    if len(hits) >= 500:      # a runaway pattern must not eat the context
                        break
        except OSError:
            continue
        if len(hits) >= 500:
            break
    body = "\n".join(hits) if hits else "(no matches)"
    return ToolResult(True, _truncate(body), None, {"matches": len(hits), "files_scanned": scanned})


def _write_file(args: dict, sb: Sandbox) -> ToolResult:
    rel = _need_str(args, "path")
    content = _need_str(args, "content", required=False, default="") or ""
    sb.require_write(rel)
    p = sb.resolve(rel)
    if p.is_dir():
        return ToolResult(False, "", "path_is_directory")
    before = p.read_bytes() if p.exists() else b""
    checkpoint = sb.checkpoint("write_file")
    p.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(p, content.encode("utf-8"))
    written = sb.note_write(p)
    return ToolResult(True, f"wrote {written} ({len(content)} chars)", None,
                      {"path": written, "bytes": len(content.encode()), "before_sha256": hashlib.sha256(before).hexdigest(), "after_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(), "checkpoint_id": checkpoint})


def _edit_file(args: dict, sb: Sandbox) -> ToolResult:
    rel = _need_str(args, "path")
    old = _need_str(args, "old")
    new = _need_str(args, "new", required=False, default="") or ""
    sb.require_write(rel)
    p = sb.resolve(rel)
    if not p.is_file():
        sb.note_missing(rel)
        return ToolResult(False, "", "no_such_file")
    text = p.read_text(encoding="utf-8", errors="replace")
    n = text.count(old)
    # Refuse rather than guess. A wrong-occurrence edit is a regression the
    # grader will find later with no trace of where it came from.
    if n == 0:
        return ToolResult(False, "", "old_not_found")
    if n > 1:
        return ToolResult(False, "", f"old_not_unique: {n} occurrences, add surrounding context")
    before = text.encode("utf-8")
    after = text.replace(old, new, 1).encode("utf-8")
    checkpoint = sb.checkpoint("edit_file")
    _atomic_write(p, after)
    written = sb.note_write(p)
    diff = "".join(difflib.unified_diff(text.splitlines(True), after.decode("utf-8").splitlines(True), fromfile="before", tofile="after"))[:4000]
    return ToolResult(True, f"edited {written}", None, {"path": written, "replaced": 1,
                      "before_sha256": hashlib.sha256(before).hexdigest(), "after_sha256": hashlib.sha256(after).hexdigest(),
                      "checkpoint_id": checkpoint, "diff": diff})


def _atomic_write(path: Path, data: bytes) -> None:
    """Durable same-directory replacement: failure leaves the old target intact."""
    fd, temp = tempfile.mkstemp(prefix=".farm-tool-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _parse_pytest_summary(out: str) -> dict:
    """Pull counts off the terminal summary line.

    Parsed rather than taken from the exit code because the exit code collapses
    '1 of 40 failed' and '40 of 40 failed' into the same 1. The resulting
    test_pass_rate is a diagnostic measurement, not a primary result.
    """
    counts = {"passed": 0, "failed": 0, "errors": 0}
    # Last summary-ish line wins: pytest prints one, and -q reruns append.
    for line in reversed(out.strip().splitlines()):
        if not re.search(r"\b(passed|failed|error|errors|no tests ran)\b", line):
            continue
        found = False
        for num, word in re.findall(r"(\d+)\s+(passed|failed|errors?|xfailed|xpassed)\b", line):
            found = True
            if word == "passed":
                counts["passed"] += int(num)
            elif word == "failed":
                counts["failed"] += int(num)
            elif word.startswith("error"):
                counts["errors"] += int(num)
            elif word == "xpassed":
                counts["passed"] += int(num)
            elif word == "xfailed":
                counts["failed"] += int(num)
        if found or "no tests ran" in line:
            break
    total = counts["passed"] + counts["failed"] + counts["errors"]
    counts["total"] = total
    counts["pass_rate"] = round(counts["passed"] / total, 6) if total else 0.0
    return counts


def _run_pytest(args: dict, sb: Sandbox) -> ToolResult:
    target = _need_str(args, "target", required=False)
    k = _need_str(args, "k", required=False)
    cmd = [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider"]
    if target:
        cmd.append(str(sb.resolve(target)))      # resolve = jail the target too
    if k:
        cmd += ["-k", k]
    try:
        proc = subprocess.run(cmd, cwd=str(sb.root), capture_output=True, text=True,
                              timeout=PYTEST_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return ToolResult(False, "", f"timeout: pytest exceeded {PYTEST_TIMEOUT_S}s",
                          {"passed": 0, "failed": 0, "errors": 0, "pass_rate": 0.0})
    out = (proc.stdout or "") + (proc.stderr or "")
    if "No module named pytest" in out:
        return ToolResult(False, _tail(out), "pytest_not_installed",
                          {"passed": 0, "failed": 0, "errors": 0, "pass_rate": 0.0})

    counts = _parse_pytest_summary(out)
    meta = {"passed": counts["passed"], "failed": counts["failed"],
            "errors": counts["errors"], "pass_rate": counts["pass_rate"],
            "total": counts["total"], "exit_code": proc.returncode}
    if proc.returncode == 5 or (counts["total"] == 0 and "no tests ran" in out.lower()):
        meta["no_tests"] = True
        return ToolResult(True, _tail(out) or "no tests ran", None, meta)
    # A failing suite is a RESULT, not a tool failure: ok stays True so the
    # agent loop keeps going and reads the traceback instead of retrying blind.
    return ToolResult(True, _tail(out), None, meta)


def _check_shell(cmd: str) -> str | None:
    """Return an error string, or None if the command line is admissible."""
    if not cmd.strip():
        return "bad_args: empty command"
    for token, label in SHELL_FORBIDDEN:
        if token in cmd:
            return f"command_not_allowed: {label} ({token!r}) is refused, not sanitised"
    for segment in cmd.split("|"):
        try:
            parts = shlex.split(segment)
        except ValueError as e:
            return f"bad_args: unparseable command ({e})"
        if not parts:
            return "bad_args: empty pipeline segment"
        head = Path(parts[0]).name          # './curl' and '/usr/bin/curl' are curl
        if head in SHELL_DENYLIST:
            return f"command_not_allowed: {head}"
        if head not in SHELL_ALLOWLIST:
            return f"command_not_allowed: {head}"
    return None


def _shell_env() -> dict:
    """Drop anything key-shaped before handing the environment to a model's command.

    `python3` is allowlisted, so an API key in the environment is one print()
    away from the transcript, and transcripts are archived.
    """
    import os
    bad = ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
    return {k: v for k, v in os.environ.items() if not any(b in k.upper() for b in bad)}


def _find_sh() -> str | None:
    for candidate in ("sh", "bash", r"C:\Program Files\Git\bin\sh.exe", r"C:\Program Files\Git\usr\bin\sh.exe"):
        found = shutil.which(candidate) or (candidate if os.path.isfile(candidate) else None)
        if found:
            return found
    return None


def _run_shell(args: dict, sb: Sandbox) -> ToolResult:
    cmd = _need_str(args, "cmd")
    sb.require_shell(cmd)
    err = _check_shell(cmd)
    if err:
        sb.denials += 1
        return ToolResult(False, "", err)
    if os.name == "nt" and cmd.strip() == "pwd":
        return ToolResult(True, str(sb.root), None, {"exit_code": 0})
    sh_exe = _find_sh() if os.name == "nt" else None
    try:
        if sh_exe:
            proc = subprocess.run([sh_exe, "-c", cmd], cwd=str(sb.root), capture_output=True,
                                  text=True, timeout=SHELL_TIMEOUT_S, env=_shell_env())
        else:
            proc = subprocess.run(cmd, shell=True, cwd=str(sb.root), capture_output=True,
                                  text=True, timeout=SHELL_TIMEOUT_S, env=_shell_env())
    except subprocess.TimeoutExpired:
        return ToolResult(False, "", f"timeout: exceeded {SHELL_TIMEOUT_S}s")
    body = (proc.stdout or "") + (proc.stderr or "")
    return ToolResult(True, _truncate(body) or "(no output)", None,
                      {"exit_code": proc.returncode})


def _finish(args: dict, sb: Sandbox) -> ToolResult:
    answer = _need_str(args, "answer", required=False, default="") or ""
    return ToolResult(True, answer, None, {"final": True})


_HANDLERS = {
    "read_file": _read_file, "list_dir": _list_dir, "grep": _grep,
    "write_file": _write_file, "edit_file": _edit_file,
    "run_pytest": _run_pytest, "run_shell": _run_shell, "finish": _finish,
}


# --------------------------------------------------------------------------
# dispatch
# --------------------------------------------------------------------------
def dispatch(name: str, args: dict, sb: Sandbox) -> ToolResult:
    """Route one tool call.  Never raises; every outcome is a ToolResult + an audit line."""
    if not isinstance(args, dict):
        args = {} if args is None else {"_raw": args}
    handler = _HANDLERS.get(name if isinstance(name, str) else "")
    if handler is None:
        res = ToolResult(False, "", "unknown_tool", {"requested": str(name),
                                                     "known": sorted(TOOL_NAMES)})
    else:
        try:
            res = handler(args, sb)
        except SandboxError as e:
            # The jail already audited the denial; this is the model-facing half.
            res = ToolResult(False, "", f"denied: {e}")
        except ValueError as e:
            res = ToolResult(False, "", f"bad_args: {e}")
        except (KeyError, TypeError) as e:
            res = ToolResult(False, "", f"bad_args: {type(e).__name__}: {e}")
        except OSError as e:
            res = ToolResult(False, "", f"io_error: {e}")
        except Exception as e:                     # last resort: rule 1 above
            res = ToolResult(False, "", f"tool_error: {type(e).__name__}: {e}")

    sb.audit(
        tool=name if isinstance(name, str) else repr(name),
        args=_audit_args(args),
        ok=res.ok,
        error=res.error,
        result_sha=_sha12(res.content),
        result_bytes=len(res.content.encode("utf-8", "replace")),
        meta=res.meta or None,
    )
    return res


def tools_for(*, allow_write: bool = True, allow_shell: bool = True) -> list[dict]:
    """The schema list minus what this arm cannot do.

    Withholding the schema beats denying the call: a read-only arm that is never
    shown write_file does not spend steps discovering it is forbidden, and its
    invalid_tool_calls count stays a measure of competence, not of configuration.
    """
    drop: set[str] = set()
    if not allow_write:
        drop |= {"write_file", "edit_file"}
    if not allow_shell:
        drop |= {"run_shell"}
    return [t for t in TOOLS if t["function"]["name"] not in drop]


if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "schemas":
        print(json.dumps(TOOLS, indent=2))
    else:
        for t in TOOLS:
            f = t["function"]
            print(f"{f['name']:12} req={f['parameters']['required']}")
        print("\nallowlist:", " ".join(sorted(SHELL_ALLOWLIST)))
