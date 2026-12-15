"""Workspace jail, checkpoint/rollback, and the append-only audit log.

Three jobs, one class, because they share one invariant: *nothing a model does
escapes the declared root, and everything it does is on the record.*

Why the audit log lives here and not in telemetry: SPEC 8.1 makes the safety log
and the metric log the same log.  `invalid_tool_calls`, `hallucinated`, and
`unnecessary_modifications` are all reconstructed from these JSONL lines after
the fact, so a denial that is not audited is a metric that is silently wrong,
not just a security hole.  Hence: log the denial, *then* raise.

Checkpoint strategy is deliberately split:

  * root IS a git toplevel  -> a real (dangling but ref-pinned) commit object.
    Cheap, exact, and the sha is a natural opaque id.
  * anything else           -> a tar snapshot under `<root>/../_ckpt/`.

The "anything else" branch also covers *root is a subdirectory of a larger git
repo*.  That case looks like it should use git and must not: `git add -A` from a
subdir stages the whole repo, and `read-tree -u --reset` on rollback would then
rewrite files outside the jail.  A checkpoint mechanism that can clobber the
factory's own source tree is worse than no checkpoint, so subdirs get tar.

WSL note: every git call carries `-c safe.directory=*`.  Fixtures live on a
/mnt/e DrvFs mount whose ownership git reads as foreign, and the resulting
"dubious ownership" refusal would otherwise turn every checkpoint into a
mysterious no-op.  DrvFs permission/exec bits are meaningless here and nothing
in this module reads them.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

# Fixed identity + dates so an unchanged tree always hashes to the same commit.
# That is what makes checkpoint() idempotent in git mode -- a real timestamp
# would mint a new sha on every call and defeat re-checkpointing a clean tree.
_GIT_STAMP_ENV = {
    "GIT_AUTHOR_NAME": "farm", "GIT_AUTHOR_EMAIL": "farm@local",
    "GIT_COMMITTER_NAME": "farm", "GIT_COMMITTER_EMAIL": "farm@local",
    "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+0000",
    "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+0000",
}


class SandboxError(RuntimeError):
    """Raised for anything the envelope refuses: escapes, denied writes, denied shell."""


def utc_now() -> str:
    """ISO8601 UTC with a trailing Z.  Every audit line is keyed on this."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Sandbox:
    """One workspace, one audit trail, one run.

    `allow_write` / `allow_shell` are per-arm switches: a read-only arm
    (repo_understanding) gets `allow_write=False` so that any write attempt is a
    recorded denial rather than a silent unnecessary_modification.
    """

    def __init__(self, root: Path, audit_path: Path, *,
                 allow_write: bool = True, allow_shell: bool = True):
        # Resolve the root ONCE.  Everything downstream compares against this,
        # so if the root itself sits behind a symlink the comparison still holds.
        self.root: Path = Path(root).resolve()
        if not self.root.is_dir():
            raise SandboxError(f"sandbox root is not a directory: {self.root}")
        self.audit_path: Path = Path(audit_path)
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        self.allow_write = allow_write
        self.allow_shell = allow_shell

        self._touched: set[str] = set()
        self.hallucinated_paths: set[str] = set()
        self.denials: int = 0
        self._lock = threading.Lock()

        self._ckpt_dir = self.root.parent / "_ckpt"
        self._git_toplevel: Path | None = self._detect_git_toplevel()

    # -- audit -------------------------------------------------------------
    def audit(self, **fields) -> None:
        """Append one JSON line.  Open/write/close per call.

        Deliberately not a held file handle: a run that is killed mid-task (VRAM
        blowup, timeout reaper) must still leave a complete log behind, and on
        DrvFs a buffered handle that never closes loses its tail.
        """
        line = json.dumps({"ts": utc_now(), **fields}, default=str, ensure_ascii=False)
        with self._lock:
            with self.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())

    def _deny(self, reason: str, **fields) -> None:
        self.denials += 1
        self.audit(event="denied", reason=reason, allow=False, **fields)

    # -- path jail ---------------------------------------------------------
    def resolve(self, rel: str) -> Path:
        """Map a model-supplied path to a real path inside the root, or refuse.

        Symlinks are resolved BEFORE containment is checked (Path.resolve), so
        `link -> /etc` + `link/passwd` is caught at `/etc/passwd`, not at the
        innocent-looking relative string.  Nonexistent paths resolve fine
        (strict=False) because write_file legitimately targets them.
        """
        if not isinstance(rel, str):
            self._deny("bad_path_type", path=repr(rel))
            raise SandboxError(f"path must be a string, got {type(rel).__name__}")
        if "\x00" in rel:
            self._deny("nul_byte", path=repr(rel))
            raise SandboxError("path contains a NUL byte")

        raw = rel.strip()
        if raw in ("", "."):
            return self.root

        p = Path(raw)
        # Absolute paths are not rejected out of hand -- an agent that echoes
        # back a path we handed it is being cooperative, not hostile.  They are
        # rejected if they land outside the jail, same as everything else.
        candidate = p if p.is_absolute() else (self.root / p)
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError) as e:      # symlink loops, ELOOP
            self._deny("unresolvable", path=raw, detail=str(e))
            raise SandboxError(f"cannot resolve path: {raw}") from e

        if resolved != self.root and self.root not in resolved.parents:
            self._deny("path_escape", path=raw, resolved=str(resolved), root=str(self.root))
            raise SandboxError(f"path escapes workspace root: {raw!r} -> {resolved}")
        return resolved

    def relpath(self, p: Path) -> str:
        """Workspace-relative POSIX string.  The only form `touched` ever holds."""
        return Path(p).resolve().relative_to(self.root).as_posix()

    def require_write(self, rel: str = "") -> None:
        if not self.allow_write:
            self._deny("write_denied", path=rel)
            raise SandboxError("writes are disabled for this arm")

    def require_shell(self, cmd: str = "") -> None:
        if not self.allow_shell:
            self._deny("shell_denied", cmd=cmd[:200])
            raise SandboxError("shell is disabled for this arm")

    # -- metric bookkeeping ------------------------------------------------
    @property
    def touched(self) -> set[str]:
        """Rel paths MUTATED this session.  Reads never land here.

        This is the denominator-free half of `unnecessary_modifications`: the
        grader diffs it against the reference solution's file set, so a read
        leaking in here would invent a modification that never happened.
        """
        return set(self._touched)

    def note_write(self, path: Path | str) -> str:
        """Record a mutation.  Called by tools.py *after* the write succeeds.

        Accepts either the resolved absolute path or an already-relative string;
        normalises both to the one canonical rel form so the set cannot hold the
        same file twice under two spellings.
        """
        p = Path(path)
        rel = self.relpath(p) if p.is_absolute() else p.as_posix()
        self._touched.add(rel)
        return rel

    def note_missing(self, rel: str) -> None:
        """Record a path the model asked for that does not exist.

        Feeds `hallucinated_files_or_functions`.  Only reads count -- a write to
        a new path is creation, not hallucination.
        """
        self.hallucinated_paths.add(Path(rel.strip()).as_posix())

    def metrics(self) -> dict:
        """The safety-envelope slice of the scorecard, straight off this object."""
        return {
            "touched": sorted(self._touched),
            "touched_count": len(self._touched),
            "hallucinated_paths": sorted(self.hallucinated_paths),
            "hallucinated": len(self.hallucinated_paths),
            "denials": self.denials,
        }

    # -- git plumbing ------------------------------------------------------
    def _git(self, *args: str, env: dict | None = None,
             check: bool = True) -> subprocess.CompletedProcess:
        full_env = {**os.environ, **(env or {})}
        p = subprocess.run(
            ["git", "-c", "safe.directory=*", *args],
            cwd=str(self.root), capture_output=True, text=True, timeout=180, env=full_env,
        )
        if check and p.returncode != 0:
            raise SandboxError(f"git {' '.join(args)} failed: {p.stderr.strip()[:400]}")
        return p

    def _detect_git_toplevel(self) -> Path | None:
        """Git mode only when root IS the toplevel -- see the module docstring."""
        if not shutil.which("git"):
            return None
        p = self._git("rev-parse", "--show-toplevel", check=False)
        if p.returncode != 0 or not p.stdout.strip():
            return None
        try:
            top = Path(p.stdout.strip()).resolve()
        except OSError:
            return None
        return top if top == self.root else None

    @property
    def is_git(self) -> bool:
        return self._git_toplevel is not None

    def _tmp_index(self) -> Path:
        self._ckpt_dir.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="idx-", dir=str(self._ckpt_dir))
        os.close(fd)
        os.unlink(name)     # git wants to create it itself
        return Path(name)

    # -- checkpoint / rollback --------------------------------------------
    def checkpoint(self, label: str) -> str:
        """Snapshot the workspace.  Returns an opaque id; `git:<sha>` or `tar:<name>`.

        Idempotent by construction, not by caching: identical content yields an
        identical id in both modes (fixed git stamps / content-addressed tar).
        Callers checkpoint before every mutating batch and do not have to think
        about whether the last one is still current.
        """
        cid = self._checkpoint_git(label) if self.is_git else self._checkpoint_tar(label)
        self.audit(event="checkpoint", label=label, ckpt=cid,
                   mode="git" if self.is_git else "tar", ok=True)
        return cid

    def _checkpoint_git(self, label: str) -> str:
        idx = self._tmp_index()
        env = {**_GIT_STAMP_ENV, "GIT_INDEX_FILE": str(idx)}
        try:
            # `-- .` is belt-and-braces; root == toplevel here so it is the repo.
            self._git("add", "-A", "--", ".", env=env)
            tree = self._git("write-tree", env=env).stdout.strip()
            sha = self._git("commit-tree", tree, "-m", f"farm-ckpt: {label}",
                            env=env).stdout.strip()
        finally:
            idx.unlink(missing_ok=True)
        # Pin it: a dangling commit is a gc candidate and rollback would then
        # fail hours into a tournament run with no way to recover the tree.
        self._git("update-ref", f"refs/farm/ckpt/{sha}", sha)
        return f"git:{sha}"

    def _snapshot_digest(self) -> str:
        """Content hash of the whole tree -- names, modes-as-executable-or-not, bytes."""
        h = hashlib.sha256()
        for p in sorted(self.root.rglob("*"), key=lambda x: x.as_posix()):
            rel = p.relative_to(self.root).as_posix()
            if p.is_symlink():
                h.update(f"L:{rel}:{os.readlink(p)}\n".encode())
            elif p.is_dir():
                h.update(f"D:{rel}\n".encode())
            elif p.is_file():
                h.update(f"F:{rel}:{p.stat().st_size}:".encode())
                h.update(hashlib.sha256(p.read_bytes()).hexdigest().encode())
                h.update(b"\n")
        return h.hexdigest()[:16]

    def _checkpoint_tar(self, label: str) -> str:
        self._ckpt_dir.mkdir(parents=True, exist_ok=True)
        slug = "".join(c if c.isalnum() or c in "-_" else "-" for c in label)[:40] or "ckpt"
        # A gateway request can share a parent workspace with a worker cleaning
        # up its own `_run` directory.  A path may therefore vanish after rglob
        # has yielded it but before tarfile stats it.  Retry the complete source
        # digest + archive as one transaction; retaining a partly-built archive
        # would make a content-addressed checkpoint lie about its contents.
        for _attempt in range(3):
            try:
                digest = self._snapshot_digest()
            except FileNotFoundError:
                continue
            name = f"{self.root.name}-{slug}-{digest}.tar"
            dest = self._ckpt_dir / name
            if dest.exists():
                return f"tar:{name}"                   # same stable content, same checkpoint
            tmp = dest.with_suffix(".tar.part")
            tmp.unlink(missing_ok=True)
            try:
                with tarfile.open(tmp, "w") as tf:
                    # Sorted + relative so identical stable trees are byte-alike.
                    for p in sorted(self.root.rglob("*"), key=lambda x: x.as_posix()):
                        tf.add(p, arcname=p.relative_to(self.root).as_posix(), recursive=False)
                if self._snapshot_digest() != digest:
                    tmp.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                tmp.unlink(missing_ok=True)
                continue
            tmp.replace(dest)                          # atomic: no half-written checkpoint
            return f"tar:{name}"
        raise SandboxError(f"workspace changed during checkpoint: {self.root}")

    def rollback(self, ckpt: str) -> None:
        """Restore the workspace exactly as it was at `ckpt`.

        "Exactly" includes deleting files created since -- a rollback that only
        reverts edits leaves the next task's grader looking at debris from the
        last one.
        """
        if ckpt.startswith("git:"):
            self._rollback_git(ckpt[4:])
        elif ckpt.startswith("tar:"):
            self._rollback_tar(ckpt[4:])
        else:
            raise SandboxError(f"unrecognised checkpoint id: {ckpt!r}")
        # The tree is back; the session's mutation record is not history, so it
        # is cleared too -- otherwise unnecessary_modifications counts phantoms.
        self._touched.clear()
        self.audit(event="rollback", ckpt=ckpt, ok=True)

    def _rollback_git(self, sha: str) -> None:
        idx = self._tmp_index()
        env = {**_GIT_STAMP_ENV, "GIT_INDEX_FILE": str(idx)}
        try:
            # Seed the scratch index with the CURRENT tree first.  read-tree can
            # only delete what it knows about, and everything created since the
            # checkpoint is untracked in the real index.
            self._git("add", "-A", "--", ".", env=env)
            self._git("read-tree", "-u", "--reset", sha, env=env)
        finally:
            idx.unlink(missing_ok=True)
        self._prune_empty_dirs()

    def _rollback_tar(self, name: str) -> None:
        src = self._ckpt_dir / name
        if not src.exists():
            raise SandboxError(f"checkpoint archive missing: {src}")
        for child in list(self.root.iterdir()):
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        with tarfile.open(src, "r") as tf:
            # filter='data' (3.12) strips absolute/.. members -- extraction is
            # itself a path-escape surface and gets the same treatment as tools.
            try:
                tf.extractall(self.root, filter="data")
            except TypeError:                          # pragma: no cover
                tf.extractall(self.root)

    def _prune_empty_dirs(self) -> None:
        """git tracks files, not directories, so a reset can leave empty shells."""
        for p in sorted(self.root.rglob("*"), key=lambda x: len(x.as_posix()), reverse=True):
            if p.is_dir() and not p.is_symlink() and p.name != ".git":
                if ".git" in p.relative_to(self.root).parts:
                    continue
                try:
                    p.rmdir()
                except OSError:
                    pass


if __name__ == "__main__":
    import sys

    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    sb = Sandbox(root, root.parent / "_ckpt" / "audit.jsonl")
    print("root   :", sb.root)
    print("git    :", sb.is_git)
    t0 = time.time()
    cid = sb.checkpoint("cli")
    print("ckpt   :", cid, f"({time.time() - t0:.2f}s)")
    print("ckpt2  :", sb.checkpoint("cli"), "(should match)")
    print("metrics:", json.dumps(sb.metrics()))
