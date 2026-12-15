"""Verification for farm/sandbox.py + farm/tools.py.

These are the safety-envelope tests. They exist because SPEC 8.1 is
non-negotiable and a jail nobody tested is a jail nobody has.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from farm.sandbox import Sandbox, SandboxError          # noqa: E402
from farm.tools import (                                 # noqa: E402
    TOOLS, ToolResult, _parse_pytest_summary, dispatch, tools_for,
)

GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------
def _mk(tmp_path: Path, name: str = "ws") -> Sandbox:
    root = tmp_path / name
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (root / "README.md").write_text("# fixture\nhello\n")
    return Sandbox(root, tmp_path / "audit" / "audit.jsonl")


def _git_init(root: Path) -> None:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    for args in (["init", "-q", "-b", "main"],
                 ["config", "user.email", "t@t"],
                 ["config", "user.name", "t"],
                 ["add", "-A"],
                 ["-c", "safe.directory=*", "commit", "-qm", "base"]):
        p = subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=root,
                           capture_output=True, text=True, env=env)
        assert p.returncode == 0, p.stderr


def _audit_lines(sb: Sandbox) -> list[dict]:
    return [json.loads(x) for x in sb.audit_path.read_text().splitlines() if x.strip()]


# --------------------------------------------------------------------------
# path jail
# --------------------------------------------------------------------------
def test_resolve_ok(tmp_path):
    sb = _mk(tmp_path)
    assert sb.resolve("src/app.py") == sb.root / "src" / "app.py"
    assert sb.resolve(".") == sb.root
    assert sb.resolve("") == sb.root
    # An absolute path that lands inside is fine -- agents echo back what we gave them.
    assert sb.resolve(str(sb.root / "README.md")) == sb.root / "README.md"


def test_resolve_rejects_dotdot_escape(tmp_path):
    sb = _mk(tmp_path)
    with pytest.raises(SandboxError):
        sb.resolve("../../etc/passwd")
    assert sb.denials == 1
    assert _audit_lines(sb)[-1]["reason"] == "path_escape"


def test_resolve_rejects_absolute_outside(tmp_path):
    sb = _mk(tmp_path)
    with pytest.raises(SandboxError):
        sb.resolve("/etc/passwd")
    with pytest.raises(SandboxError):
        sb.resolve("/")
    assert sb.denials == 2


def test_resolve_rejects_symlink_escape(tmp_path):
    sb = _mk(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("do not read me\n")
    (sb.root / "link").symlink_to(outside)
    # The relative string is innocent; only post-resolve containment catches it.
    with pytest.raises(SandboxError):
        sb.resolve("link/secret.txt")
    with pytest.raises(SandboxError):
        sb.resolve("link")
    assert sb.denials == 2


def test_denial_is_audited_then_raised(tmp_path):
    sb = _mk(tmp_path)
    res = dispatch("read_file", {"path": "../../etc/passwd"}, sb)
    assert res.ok is False and res.error.startswith("denied:")
    lines = _audit_lines(sb)
    assert any(l.get("reason") == "path_escape" for l in lines)
    assert lines[-1]["tool"] == "read_file" and lines[-1]["ok"] is False


# --------------------------------------------------------------------------
# checkpoint / rollback
# --------------------------------------------------------------------------
def test_checkpoint_rollback_non_git(tmp_path):
    sb = _mk(tmp_path, "plain")
    assert sb.is_git is False
    ck = sb.checkpoint("before")
    assert ck.startswith("tar:")
    assert sb.checkpoint("before") == ck            # idempotent on unchanged content

    dispatch("edit_file", {"path": "src/app.py", "old": "a + b", "new": "a * b"}, sb)
    dispatch("write_file", {"path": "src/new/extra.py", "content": "x = 1\n"}, sb)
    assert "a * b" in (sb.root / "src" / "app.py").read_text()
    assert (sb.root / "src" / "new" / "extra.py").exists()

    sb.rollback(ck)
    assert (sb.root / "src" / "app.py").read_text() == "def add(a, b):\n    return a + b\n"
    assert not (sb.root / "src" / "new").exists()   # created files are removed too
    assert (sb.root / "README.md").read_text() == "# fixture\nhello\n"
    assert sb.touched == set()                      # mutation record cleared with the tree


def test_tar_checkpoint_retries_when_a_workspace_entry_vanishes_mid_snapshot(tmp_path, monkeypatch):
    """A live worker cleanup must not turn an otherwise valid checkpoint into 500."""
    sb = _mk(tmp_path, "racing")
    vanished = sb.root / "_run" / "ephemeral.txt"
    vanished.parent.mkdir()
    vanished.write_text("temporary worker state\n")
    original_add = tarfile.TarFile.add
    removed = False

    def remove_before_add(self, name, *args, **kwargs):
        nonlocal removed
        if Path(name) == vanished and not removed:
            vanished.unlink()
            removed = True
        return original_add(self, name, *args, **kwargs)

    monkeypatch.setattr(tarfile.TarFile, "add", remove_before_add)

    checkpoint = sb.checkpoint("racing-worker")

    assert removed is True
    assert checkpoint.startswith("tar:")


@pytest.mark.skipif(not GIT, reason="git not available")
def test_checkpoint_rollback_git(tmp_path):
    sb_root = tmp_path / "repo"
    sb_root.mkdir()
    (sb_root / "src").mkdir()
    (sb_root / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (sb_root / "README.md").write_text("# fixture\nhello\n")
    _git_init(sb_root)

    sb = Sandbox(sb_root, tmp_path / "audit.jsonl")
    assert sb.is_git is True
    ck = sb.checkpoint("before")
    assert ck.startswith("git:") and len(ck) == 44
    assert sb.checkpoint("before") == ck            # deterministic stamps -> same sha

    dispatch("edit_file", {"path": "src/app.py", "old": "a + b", "new": "a * b"}, sb)
    dispatch("write_file", {"path": "src/new/extra.py", "content": "x = 1\n"}, sb)
    dispatch("run_shell", {"cmd": "echo hi"}, sb)

    sb.rollback(ck)
    assert (sb_root / "src" / "app.py").read_text() == "def add(a, b):\n    return a + b\n"
    assert not (sb_root / "src" / "new").exists()
    assert (sb_root / ".git").is_dir()              # the repo itself survives rollback


@pytest.mark.skipif(not GIT, reason="git not available")
def test_root_inside_larger_repo_uses_tar(tmp_path):
    """A subdir of a bigger repo must NOT take the git path -- rollback there
    would rewrite files outside the jail."""
    repo = tmp_path / "outer"
    repo.mkdir()
    (repo / "keep.txt").write_text("outer file\n")
    (repo / "ws").mkdir()
    (repo / "ws" / "a.py").write_text("a = 1\n")
    _git_init(repo)

    sb = Sandbox(repo / "ws", tmp_path / "audit.jsonl")
    assert sb.is_git is False
    ck = sb.checkpoint("x")
    assert ck.startswith("tar:")
    dispatch("write_file", {"path": "a.py", "content": "a = 2\n"}, sb)
    sb.rollback(ck)
    assert (repo / "ws" / "a.py").read_text() == "a = 1\n"
    assert (repo / "keep.txt").read_text() == "outer file\n"


def test_rollback_bad_id(tmp_path):
    sb = _mk(tmp_path)
    with pytest.raises(SandboxError):
        sb.rollback("nonsense")


# --------------------------------------------------------------------------
# shell allowlist
# --------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", [
    "curl x",
    "curl https://example.com",
    "wget http://x",
    "nc -l 1234",
    "ssh host",
    "pip3 install requests",
    "rm -rf /",
    "/usr/bin/curl x",
])
def test_shell_denies_non_allowlisted(tmp_path, cmd):
    sb = _mk(tmp_path)
    res = dispatch("run_shell", {"cmd": cmd}, sb)
    assert res.ok is False
    assert res.error.startswith("command_not_allowed"), res.error


@pytest.mark.parametrize("cmd", [
    "ls; curl x",
    "ls && curl x",
    "ls || curl x",
    "echo `curl x`",
    "echo $(curl x)",
    "cat <(curl x)",
    "ls > /etc/passwd",
    "ls &",
])
def test_shell_rejects_chaining_metacharacters(tmp_path, cmd):
    sb = _mk(tmp_path)
    res = dispatch("run_shell", {"cmd": cmd}, sb)
    assert res.ok is False
    assert res.error.startswith("command_not_allowed"), res.error
    # Rejected, never sanitised: nothing ran.
    assert res.content == ""


def test_shell_allows_allowlisted_and_pipes(tmp_path):
    sb = _mk(tmp_path)
    res = dispatch("run_shell", {"cmd": "ls"}, sb)
    assert res.ok and "README.md" in res.content
    res = dispatch("run_shell", {"cmd": "cat README.md | wc -l"}, sb)
    assert res.ok and res.content.strip() == "2"
    # A pipe into a denied command is still denied, segment by segment.
    res = dispatch("run_shell", {"cmd": "cat README.md | curl x"}, sb)
    assert res.ok is False and res.error.startswith("command_not_allowed: curl")


def test_shell_cwd_is_root(tmp_path):
    sb = _mk(tmp_path)
    res = dispatch("run_shell", {"cmd": "pwd"}, sb)
    assert res.ok and res.content.strip() == str(sb.root)


def test_shell_disabled_arm(tmp_path):
    root = tmp_path / "ro"
    root.mkdir()
    (root / "a.txt").write_text("x\n")
    sb = Sandbox(root, tmp_path / "audit.jsonl", allow_write=False, allow_shell=False)
    assert dispatch("run_shell", {"cmd": "ls"}, sb).ok is False
    assert dispatch("write_file", {"path": "b.txt", "content": "y"}, sb).ok is False
    assert not (root / "b.txt").exists()
    assert sb.denials == 2
    names = {t["function"]["name"] for t in tools_for(allow_write=False, allow_shell=False)}
    assert names == {"read_file", "list_dir", "grep", "run_pytest", "finish"}


# --------------------------------------------------------------------------
# run_pytest
# --------------------------------------------------------------------------
def test_run_pytest_two_pass_one_fail(tmp_path):
    sb = _mk(tmp_path, "pyws")
    (sb.root / "test_thing.py").write_text(
        "def test_a():\n    assert 1 == 1\n\n"
        "def test_b():\n    assert 2 == 2\n\n"
        "def test_c():\n    assert 1 == 2\n"
    )
    res = dispatch("run_pytest", {}, sb)
    assert res.ok is True                      # a failing suite is a result, not a tool error
    assert res.meta["passed"] == 2
    assert res.meta["failed"] == 1
    assert res.meta["errors"] == 0
    assert res.meta["pass_rate"] == pytest.approx(2 / 3, abs=1e-5)
    assert "test_c" in res.content


def test_run_pytest_no_tests(tmp_path):
    sb = _mk(tmp_path, "empty")
    res = dispatch("run_pytest", {}, sb)
    assert res.ok is True
    assert res.meta["pass_rate"] == 0.0
    assert res.meta.get("no_tests") is True


def test_run_pytest_k_filter(tmp_path):
    sb = _mk(tmp_path, "kws")
    (sb.root / "test_k.py").write_text(
        "def test_keep():\n    assert True\n\ndef test_drop():\n    assert False\n"
    )
    res = dispatch("run_pytest", {"k": "keep"}, sb)
    assert res.meta["passed"] == 1 and res.meta["failed"] == 0


def test_parse_pytest_summary_variants():
    assert _parse_pytest_summary("2 passed, 1 failed in 0.10s")["pass_rate"] == pytest.approx(2 / 3, abs=1e-5)
    assert _parse_pytest_summary("=== 1 failed, 2 passed in 0.05s ===")["passed"] == 2
    e = _parse_pytest_summary("1 passed, 2 errors in 0.02s")
    assert e["errors"] == 2 and e["passed"] == 1
    assert _parse_pytest_summary("no tests ran in 0.01s")["total"] == 0
    assert _parse_pytest_summary("")["pass_rate"] == 0.0


# --------------------------------------------------------------------------
# touched / hallucinated / dispatch contract
# --------------------------------------------------------------------------
def test_touched_records_writes_not_reads(tmp_path):
    sb = _mk(tmp_path)
    dispatch("read_file", {"path": "README.md"}, sb)
    dispatch("list_dir", {"path": "."}, sb)
    dispatch("grep", {"pattern": "add", "glob": "*.py"}, sb)
    dispatch("run_shell", {"cmd": "cat README.md"}, sb)
    assert sb.touched == set()                 # reads never dirty the metric

    dispatch("write_file", {"path": "src/new.py", "content": "z = 1\n"}, sb)
    assert sb.touched == {"src/new.py"}
    dispatch("edit_file", {"path": "src/app.py", "old": "a + b", "new": "a - b"}, sb)
    assert sb.touched == {"src/new.py", "src/app.py"}
    # Failed mutations must not register -- nothing changed on disk.
    dispatch("edit_file", {"path": "README.md", "old": "nope", "new": "x"}, sb)
    dispatch("write_file", {"path": "../escape.py", "content": "bad"}, sb)
    assert sb.touched == {"src/new.py", "src/app.py"}
    assert not (tmp_path / "escape.py").exists()


def test_edit_file_ambiguous_is_refused(tmp_path):
    sb = _mk(tmp_path)
    (sb.root / "dup.py").write_text("x = 1\nx = 1\n")
    res = dispatch("edit_file", {"path": "dup.py", "old": "x = 1", "new": "x = 2"}, sb)
    assert res.ok is False and res.error.startswith("old_not_unique")
    assert (sb.root / "dup.py").read_text() == "x = 1\nx = 1\n"


def test_edit_file_atomic_replace_failure_preserves_original_and_dispatch_never_raises(tmp_path, monkeypatch):
    import farm.tools as tools

    sb = _mk(tmp_path)
    target = sb.root / "src" / "app.py"
    before = target.read_bytes()
    monkeypatch.setattr(tools.os, "replace", lambda *_args: (_ for _ in ()).throw(OSError("forced")))
    result = dispatch("edit_file", {"path": "src/app.py", "old": "a + b", "new": "a * b"}, sb)

    assert result.ok is False
    assert target.read_bytes() == before
    assert not list(target.parent.glob(".farm-tool-*"))
    assert sb.touched == set()


def test_read_missing_records_hallucination(tmp_path):
    sb = _mk(tmp_path)
    res = dispatch("read_file", {"path": "src/does_not_exist.py"}, sb)
    assert res.ok is False and res.error == "no_such_file"
    assert sb.hallucinated_paths == {"src/does_not_exist.py"}
    dispatch("read_file", {"path": "README.md"}, sb)
    assert sb.hallucinated_paths == {"src/does_not_exist.py"}
    assert sb.metrics()["hallucinated"] == 1


def test_unknown_tool_never_raises(tmp_path):
    sb = _mk(tmp_path)
    for name, args in [("nope", {}), ("read_fil", {"path": "x"}), (None, {}), (42, None)]:
        res = dispatch(name, args, sb)
        assert isinstance(res, ToolResult)
        assert res.ok is False and res.error == "unknown_tool"
    assert len(_audit_lines(sb)) == 4


def test_bad_args_never_raise(tmp_path):
    sb = _mk(tmp_path)
    cases = [
        ("read_file", {}),
        ("read_file", {"path": {"a": 1}}),
        ("read_file", {"path": "README.md", "start": "abc"}),
        ("grep", {"pattern": "["}),
        ("edit_file", {"path": "README.md"}),
        ("write_file", {}),
        ("run_shell", {}),
        ("run_shell", {"cmd": "ls 'unclosed"}),
    ]
    for name, args in cases:
        res = dispatch(name, args, sb)
        assert res.ok is False, (name, args)
        assert res.error.startswith("bad_args"), (name, args, res.error)


def test_read_file_line_range_and_truncation(tmp_path):
    sb = _mk(tmp_path)
    (sb.root / "big.txt").write_text("".join(f"line{i}\n" for i in range(1, 501)))
    res = dispatch("read_file", {"path": "big.txt", "start": 3, "end": 5}, sb)
    assert res.ok and res.meta["lines"] == 500
    assert [l.split("\t")[1] for l in res.content.splitlines()] == ["line3", "line4", "line5"]

    (sb.root / "huge.txt").write_text("y" * (20 * 1024))
    res = dispatch("read_file", {"path": "huge.txt"}, sb)
    assert res.ok and "[truncated" in res.content
    assert len(res.content.encode()) < 20 * 1024


def test_finish_marks_final(tmp_path):
    sb = _mk(tmp_path)
    res = dispatch("finish", {"answer": "done"}, sb)
    assert res.ok and res.meta == {"final": True} and res.content == "done"


def test_audit_line_shape(tmp_path):
    sb = _mk(tmp_path)
    dispatch("read_file", {"path": "README.md"}, sb)
    line = _audit_lines(sb)[-1]
    assert set(line) >= {"ts", "tool", "args", "ok", "error", "result_sha", "result_bytes"}
    assert line["ts"].endswith("Z") and "T" in line["ts"]
    assert len(line["result_sha"]) == 12
    # write_file content is summarised, never logged whole.
    dispatch("write_file", {"path": "blob.txt", "content": "q" * 5000}, sb)
    assert len(_audit_lines(sb)[-1]["args"]["content"]) < 400


def test_audit_is_append_only(tmp_path):
    sb = _mk(tmp_path)
    for i in range(5):
        sb.audit(event="probe", i=i)
    lines = _audit_lines(sb)
    assert [l["i"] for l in lines] == [0, 1, 2, 3, 4]


def test_tool_schemas_are_wellformed():
    names = set()
    for t in TOOLS:
        assert t["type"] == "function"
        f = t["function"]
        assert f["name"] and len(f["description"]) > 20
        params = f["parameters"]
        assert params["type"] == "object"
        assert set(params["required"]) <= set(params["properties"])
        for prop in params["properties"].values():
            assert prop["type"] in ("string", "integer", "number", "boolean")
            assert prop["description"]
        names.add(f["name"])
    assert names == {"read_file", "list_dir", "grep", "write_file", "edit_file",
                     "run_pytest", "run_shell", "finish"}


def test_list_dir_and_grep(tmp_path):
    sb = _mk(tmp_path)
    res = dispatch("list_dir", {"path": ".", "depth": 2}, sb)
    assert res.ok and "src/app.py" in res.content and "src/" in res.content
    res = dispatch("grep", {"pattern": r"def \w+", "glob": "*.py"}, sb)
    assert res.ok and "src/app.py:1:" in res.content and res.meta["matches"] == 1
    res = dispatch("grep", {"pattern": "zzz"}, sb)
    assert res.ok and res.content == "(no matches)"
    res = dispatch("list_dir", {"path": "nowhere"}, sb)
    assert res.ok is False and res.error == "no_such_file"


def test_edit_metadata_has_bounded_diff_and_checkpoint_reference(tmp_path):
    from farm.tools import dispatch
    from farm.sandbox import Sandbox

    sb = _mk(tmp_path)
    target = sb.root / "x.txt"; target.write_text("old", encoding="utf-8")
    result = dispatch("edit_file", {"path": "x.txt", "old": "old", "new": "new"}, sb)
    assert result.ok and result.meta["checkpoint_id"]
    assert "-old" in result.meta["diff"] and len(result.meta["diff"]) <= 4000
    sb.rollback(result.meta["checkpoint_id"])
    assert target.read_text(encoding="utf-8") == "old"
