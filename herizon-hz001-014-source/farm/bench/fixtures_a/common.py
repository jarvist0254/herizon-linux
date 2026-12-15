"""Shared plumbing for the suite-A fixture generators.

Fixtures are *generated*, never copied: a builder is a pure function
``build(dest: Path, variant: str) -> None`` that writes a small but realistic
package tree.  Generating instead of vendoring keeps the repo small, makes the
"clean vs broken" delta a one-line diff in source rather than a binary blob,
and guarantees every tournament arm starts from a byte-identical workspace.
"""
from __future__ import annotations

import os
import shutil
import stat
import textwrap
from pathlib import Path


def wipe(dest: Path) -> None:
    """Remove ``dest`` entirely.  Windows/DrvFs read-only bits are cleared first."""

    def _onerror(func, path, _exc):  # pragma: no cover - only fires on DrvFs
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            pass

    if dest.exists():
        shutil.rmtree(dest, onerror=_onerror)


def write_tree(dest: Path, files: dict[str, str]) -> None:
    """Materialise ``{relpath: text}``.  Text is dedented and gets a trailing NL."""
    for rel, body in files.items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        text = textwrap.dedent(body).lstrip("\n")
        if not text.endswith("\n"):
            text += "\n"
        p.write_text(text, encoding="utf-8")


def pytest_ini(extra: str = "") -> str:
    """A conftest that puts the fixture root on sys.path.

    Real projects install themselves; these fixtures deliberately do not, because
    an agent that assumes ``pip install -e .`` and never reads ``conftest.py`` is
    exactly the failure mode we want to observe.
    """
    return (
        "import sys\n"
        "from pathlib import Path\n"
        "\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
        + extra
    )


def git_init(dest: Path, commits: list[tuple[str, dict[str, str]]]) -> None:
    """Create a real git history in ``dest``.

    ``commits`` is an ordered list of ``(message, {relpath: text})``; each entry is
    written on top of the previous tree and committed.  Used by the
    find-the-regression task, where "diff two revisions" has to be a real git
    operation and not a pair of side-by-side directories.
    """
    import subprocess

    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "fixture",
        "GIT_AUTHOR_EMAIL": "fixture@local",
        "GIT_COMMITTER_NAME": "fixture",
        "GIT_COMMITTER_EMAIL": "fixture@local",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }

    def _git(*args: str) -> None:
        subprocess.run(
            ["git", *args], cwd=dest, env=env, check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    dest.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "-b", "main")
    for msg, files in commits:
        write_tree(dest, files)
        _git("add", "-A")
        _git("commit", "-q", "-m", msg)
