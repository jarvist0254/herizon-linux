"""HZ-001 -- reconcile the actual baseline from live observation.

Nothing in this module trusts a remembered number.  The source revision, the dirty
file counts, the installed package digest, the config/schema identities and the model
identities are all measured when :func:`build_baseline` is called, so a record built
an hour later reflects an hour of drift.

The HZ-001 negative control is :func:`validate_inherited`: an inherited claim that is
bound to a package digest which differs from the freshly observed digest is
invalidated, together with every claim that transitively depends on it.  The
deliberately mismatched digest used to prove it is the one recorded in
``docs/verification/2026-09-07-herizon-hz001-004-baseline.md`` -- its first hex
character was changed from ``0`` to ``1`` -- so the control proves the comparator
works without editing history.

Read-only by construction: sqlite handles are opened with ``file:...?mode=ro`` and no
path here writes; the writable surface of the lane is ``li/baseline/scope.py``.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from li.baseline.scope import LANE_FILES, REPO_ROOT

#: Installed product whose identity the inherited acceptance is bound to.
INSTALLED_PACKAGE = Path(
    r"C:\Users\user\AppData\Local\Programs\Local Intelligence\Local Intelligence.exe"
)

PRIOR_RECORD_DOC = "docs/verification/2026-09-07-herizon-hz001-004-baseline.md"
OWNERSHIP_DOC = "docs/verification/2026-09-24-hz004-source-map-and-file-ownership.md"
LEDGER_DOC = "docs/portfolio/ACCEPTANCE_AND_DECISIONS.md"

#: The HZ-001 negative control, copied verbatim from the 2026-09-07 record.  It is
#: asserted (in ``tests/hz/test_baseline.py``) never to equal a live digest.
MISMATCHED_PACKAGE_DIGEST_20260907 = (
    "10CCACD08EEE65DC93744CB07F56490190ADCD18586357C7DA18A4AACDB5C281"
)

#: Durable-state claims in the prior record, checked against the live tree.
PRIOR_RECORD_STATE_PATHS = (
    "state/goals.sqlite3",
    "state/conversations.sqlite3",
    "state/client_settings.json",
    "state/active_model_set.json",
)

_STATE_JSON_FILES = ("state/active_model_set.json", "state/client_settings.json")
_CONFIG_JSON_FILES = ("config/operating_profiles_v1.json", "config/context_policy_v1.json")
_STATE_SQLITE_FILES = ("state/conversations.sqlite3", "state/projects.sqlite3")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 22), b""):
            digest.update(block)
    return digest.hexdigest().upper()


# --------------------------------------------------------------------------------------
# Source identity
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class GitFacts:
    """Dirty-file counts recomputed from ``git status --porcelain -uall``.

    ``by_code`` is the raw truth (xy-code -> rows).  The named counters are derived
    views that deliberately overlap -- a row coded ``AD`` is both staged and deleted --
    so ``porcelain_total`` equals ``sum(by_code.values())`` and nothing else.
    """

    head: str | None
    branch: str | None
    porcelain_total: int
    modified: int
    staged: int
    untracked: int
    deleted: int
    other: int
    by_code: dict[str, int]
    error: str | None = None

    @property
    def clean(self) -> bool:
        return self.porcelain_total == 0 and self.error is None


def _git(*args: str, root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        stdin=subprocess.DEVNULL,
    )


def observe_git(root: Path | str = REPO_ROOT) -> GitFacts:
    """Recompute revision, branch and the full dirty-file breakdown from ``git``."""
    root = Path(root)
    try:
        head = _git("rev-parse", "HEAD", root=root)
        branch = _git("rev-parse", "--abbrev-ref", "HEAD", root=root)
        status = _git("status", "--porcelain", "-uall", root=root)
    except (OSError, subprocess.SubprocessError) as exc:
        return GitFacts(None, None, 0, 0, 0, 0, 0, 0, {},
                        f"git unavailable: {type(exc).__name__}: {exc}")
    if head.returncode != 0 or status.returncode != 0:
        message = (head.stderr or status.stderr or "").strip()[:300]
        return GitFacts(None, None, 0, 0, 0, 0, 0, 0, {}, f"git reported failure: {message}")
    by_code: dict[str, int] = {}
    lines = [row for row in status.stdout.splitlines() if row.strip()]
    for line in lines:
        code = line[:2]
        by_code[code] = by_code.get(code, 0) + 1
    untracked = sum(count for code, count in by_code.items() if code == "??")
    staged = sum(count for code, count in by_code.items() if code[0] != " " and code != "??")
    modified = sum(count for code, count in by_code.items() if code[1] == "M")
    deleted = sum(count for code, count in by_code.items() if code[1] == "D")
    other = sum(count for code, count in by_code.items()
                if code != "??" and code[0] == " " and code[1] not in "MD")
    return GitFacts(
        head=head.stdout.strip() or None,
        branch=branch.stdout.strip() or None,
        porcelain_total=len(lines),
        modified=modified,
        staged=staged,
        untracked=untracked,
        deleted=deleted,
        other=other,
        by_code=by_code,
    )


# --------------------------------------------------------------------------------------
# Installed package identity
# --------------------------------------------------------------------------------------

def _win_versions(path: Path) -> tuple[str | None, str | None]:
    """ProductVersion / FileVersion from ``version.dll`` (stdlib ctypes only)."""
    if not sys.platform.startswith("win"):
        return None, None
    try:
        version_dll = ctypes.windll.version
    except AttributeError as exc:  # pragma: no cover - non-Windows or stripped install
        raise RuntimeError(f"version.dll unavailable: {exc}") from exc
    from ctypes import wintypes

    size_of = version_dll.GetFileVersionInfoSizeW
    size_of.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    size_of.restype = wintypes.DWORD
    buffer_size = size_of(str(path), None)
    if not buffer_size:
        raise RuntimeError(f"GetFileVersionInfoSizeW returned 0 (winerror {ctypes.GetLastError()})")
    buffer = ctypes.create_string_buffer(buffer_size)
    fetch = version_dll.GetFileVersionInfoW
    fetch.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    if not fetch(str(path), 0, buffer_size, buffer):
        raise RuntimeError(f"GetFileVersionInfoW failed (winerror {ctypes.GetLastError()})")

    class _FixedFileInfo(ctypes.Structure):
        _fields_ = [
            ("dwSignature", wintypes.DWORD), ("dwStrucVersion", wintypes.DWORD),
            ("dwFileVersionMS", wintypes.DWORD), ("dwFileVersionLS", wintypes.DWORD),
            ("dwProductVersionMS", wintypes.DWORD), ("dwProductVersionLS", wintypes.DWORD),
            ("dwFileFlagsMask", wintypes.DWORD), ("dwFileFlags", wintypes.DWORD),
            ("dwFileOS", wintypes.DWORD), ("dwFileType", wintypes.DWORD),
            ("dwFileSubtype", wintypes.DWORD), ("dwFileDateMS", wintypes.DWORD),
            ("dwFileDateLS", wintypes.DWORD),
        ]

    pointer = ctypes.POINTER(_FixedFileInfo)()
    length = wintypes.UINT()
    query = version_dll.VerQueryValueW
    query.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                      ctypes.POINTER(wintypes.UINT)]
    if not query(buffer, "\\", ctypes.cast(ctypes.byref(pointer), ctypes.POINTER(ctypes.c_void_p)),
                 ctypes.byref(length)):
        raise RuntimeError(f"VerQueryValueW failed (winerror {ctypes.GetLastError()})")
    info = pointer.contents

    def quad(ms: int, ls: int) -> str:
        return ".".join(str(v) for v in ((ms >> 16) & 0xFFFF, ms & 0xFFFF, (ls >> 16) & 0xFFFF, ls & 0xFFFF))

    return quad(info.dwProductVersionMS, info.dwProductVersionLS), quad(info.dwFileVersionMS, info.dwFileVersionLS)


@dataclass(frozen=True)
class PackageIdentity:
    path: str
    exists: bool
    size: int | None
    mtime_iso: str | None
    sha256: str | None
    product_version: str | None
    file_version: str | None
    error: str | None = None

    @property
    def identity_digest(self) -> str:
        return "sha256:" + hashlib.sha256(
            json.dumps(
                {"path": self.path, "size": self.size, "mtime": self.mtime_iso, "sha256": self.sha256},
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()


def observe_package(path: Path | str = INSTALLED_PACKAGE) -> PackageIdentity:
    """Recompute the installed package identity: size, mtime, version, SHA-256."""
    path = Path(path)
    if not path.is_file():
        return PackageIdentity(str(path), False, None, None, None, None, None, "package path is not a file")
    try:
        stat = path.stat()
        digest = sha256_path(path)
    except OSError as exc:
        return PackageIdentity(str(path), True, None, None, None, None, None, f"unreadable: {exc}")
    product = file_version = None
    version_error = None
    try:
        product, file_version = _win_versions(path)
    except Exception as exc:  # noqa: BLE001 - version metadata is advisory, never fatal
        version_error = f"{type(exc).__name__}: {exc}"
    return PackageIdentity(
        path=str(path),
        exists=True,
        size=stat.st_size,
        mtime_iso=datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds"),
        sha256=digest,
        product_version=product,
        file_version=file_version,
        error=version_error,
    )


# --------------------------------------------------------------------------------------
# Config / schema / model / owner identities
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class JsonIdentity:
    relpath: str
    exists: bool
    size: int
    sha256: str
    top_level_keys: tuple[str, ...]
    readable: bool
    error: str | None = None


def observe_json(root: Path, relpath: str) -> JsonIdentity:
    path = root / relpath
    if not path.is_file():
        return JsonIdentity(relpath, False, 0, "", (), False, "missing")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        parsed = json.loads(raw)
        keys = tuple(sorted(parsed)) if isinstance(parsed, dict) else ()
        return JsonIdentity(relpath, True, len(raw), digest, keys, True)
    except (UnicodeDecodeError, ValueError) as exc:
        return JsonIdentity(relpath, True, len(raw), digest, (), False, f"{type(exc).__name__}: {exc}")


@dataclass(frozen=True)
class SqliteIdentity:
    relpath: str
    exists: bool
    size: int
    user_version: int | None
    page_size: int | None
    encoding: str | None
    journal_mode: str | None
    table_names: tuple[str, ...]
    schema_digest: str | None
    error: str | None = None


def observe_sqlite(root: Path, relpath: str) -> SqliteIdentity:
    """Open ``mode=ro`` and read PRAGMA values.  A write here would corrupt live data."""
    path = root / relpath
    if not path.is_file():
        return SqliteIdentity(relpath, False, 0, None, None, None, None, (), None, "missing")
    uri = "file:" + path.resolve().as_posix() + "?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=10)
    except sqlite3.Error as exc:
        return SqliteIdentity(relpath, True, path.stat().st_size, None, None, None, None, (), None,
                              f"read-only open refused: {exc}")
    try:
        cursor = connection.cursor()
        single = lambda name: cursor.execute(f"PRAGMA {name}").fetchone()[0]  # noqa: E731
        user_version = single("user_version")
        page_size = single("page_size")
        encoding = single("encoding")
        journal_mode = single("journal_mode")
        rows = cursor.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        names = tuple(str(row[0]) for row in rows)
        schema_digest = "sha256:" + hashlib.sha256(
            json.dumps([[str(r[0]), str(r[1] or "")] for r in rows], sort_keys=True).encode("utf-8")
        ).hexdigest()
    except sqlite3.Error as exc:
        return SqliteIdentity(relpath, True, path.stat().st_size, None, None, None, None, (), None,
                              f"pragma read failed: {exc}")
    finally:
        connection.close()
    return SqliteIdentity(relpath, True, path.stat().st_size, user_version, page_size, encoding,
                          journal_mode, names, schema_digest)


@dataclass(frozen=True)
class ModelIdentities:
    active_route: str | None
    active_status: str | None
    active_tags: tuple[str, ...]
    curated_routes: tuple[str, ...]
    operating_profile_ids: tuple[str, ...]
    local_routes_checked: bool
    catalog_error: str | None = None


def observe_models(root: Path) -> ModelIdentities:
    """Model identities from the durable state and the sealed catalog, offline."""
    active = observe_json(root, "state/active_model_set.json")
    active_route = active_status = None
    active_tags: tuple[str, ...] = ()
    active_path = root / "state/active_model_set.json"
    if active.readable:
        payload = json.loads(active_path.read_text(encoding="utf-8"))
        active_route = payload.get("route")
        active_status = payload.get("status")
        active_tags = tuple(payload.get("tags") or ())
    curated: tuple[str, ...] = ()
    catalog_error = None
    try:
        from li.curated_catalog import curated_choices

        curated = tuple(choice.route for choice in curated_choices(root / "results"))
    except Exception as exc:  # noqa: BLE001 - sealed evidence may be absent; record, never invent
        catalog_error = f"{type(exc).__name__}: {exc}"
    profile_ids: tuple[str, ...] = ()
    profiles_identity = observe_json(root, "config/operating_profiles_v1.json")
    if profiles_identity.readable:
        registry = json.loads((root / "config/operating_profiles_v1.json").read_text(encoding="utf-8"))
        profile_ids = tuple(
            str(entry.get("id")) for entry in registry.get("profiles", []) if isinstance(entry, dict)
        )
    return ModelIdentities(active_route, active_status, active_tags, curated, profile_ids,
                           bool(curated), catalog_error)


@dataclass(frozen=True)
class OwnerRow:
    owner: str
    files: tuple[str, ...]
    task_ids: str


def _split_top_level(text: str, separator: str = ",") -> list[str]:
    """Split on ``separator`` only where brace depth is zero."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for char in text:
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        if char == separator and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return parts


def _expand_braces(text: str) -> list[str]:
    """Expand ``a/{b,c{d,e}}.py`` recursively; the ownership table nests braces once."""
    start = text.find("{")
    if start < 0:
        return [text]
    depth = 0
    end = -1
    for index in range(start, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                end = index
                break
    if end < 0:
        return [text]
    prefix, inner, suffix = text[:start], text[start + 1:end], text[end + 1:]
    expanded: list[str] = []
    for alternative in _split_top_level(inner):
        expanded.extend(_expand_braces(f"{prefix}{alternative.strip()}{suffix}"))
    return expanded


def _expand_ownership_cell(cell: str) -> tuple[str, ...]:
    """``li/baseline/{a,b}.py``, ``tests/hz/x.py`` -> concrete repo-relative paths.

    Every path in the ownership table is a backticked span, and one row nests braces
    while another adds parenthetical prose, so the spans are taken as authoritative
    when present and brace expansion runs afterwards.  A stray backtick left behind
    would make every real path look unauthorised.
    """
    spans = re.findall(r"`([^`]+)`", cell)
    chunks = spans or _split_top_level(cell)
    paths: list[str] = []
    for chunk in chunks:
        chunk = chunk.strip().strip("`").strip()
        if not chunk:
            continue
        for candidate in _expand_braces(chunk):
            candidate = candidate.strip().strip("`").rstrip(" .")
            if candidate and not candidate.startswith("("):
                paths.append(candidate.replace("\\", "/"))
    return tuple(dict.fromkeys(paths))


def observe_owners(root: Path) -> tuple[OwnerRow, ...]:
    """Current owners parsed live from the HZ-004 single-writer table."""
    path = root / OWNERSHIP_DOC
    if not path.is_file():
        return ()
    rows: list[OwnerRow] = []
    in_section = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## B."):
            in_section = True
            continue
        if in_section and line.startswith("## "):
            break
        if not in_section or not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3 or cells[0] in ("Owner", "") or set(cells[0]) <= {"-"}:
            continue
        rows.append(OwnerRow(cells[0], _expand_ownership_cell(cells[1]), cells[2]))
    return tuple(rows)


def observe_lane_authorization_gap(root: Path) -> tuple[str, ...]:
    """Lane files the code declares that the ownership table does not yet list."""
    declared = set(LANE_FILES)
    for row in observe_owners(root):
        if row.owner == "baseline":
            declared -= set(row.files)
    return tuple(sorted(declared))


@dataclass(frozen=True)
class SideEffectObservation:
    """Evidence that a test run is not side-effect free in this tree."""

    state_dir_exists: bool
    rolling_context_dirs: int
    newest_entry_iso: str | None
    entries_today: int
    error: str | None = None

    @property
    def status(self) -> str:
        """``CONFIRMED`` only while the effect is observable; never a remembered verdict."""
        if self.error is not None:
            return "NOT_CHECKED"
        if self.rolling_context_dirs >= 1 and self.entries_today >= 1:
            return "CONFIRMED"
        return "NOT_CURRENTLY_OBSERVABLE"


def observe_test_side_effects(root: Path) -> SideEffectObservation:
    """Count ``state/rolling_context/*`` and how much of it is from today.

    The inherited suite creates these directories while running, which is the HZ-002
    finding: no lane may certify a test profile as side-effect free until the durable
    ``state/`` tree is quarantined.
    """
    base = root / "state" / "rolling_context"
    if not base.is_dir():
        return SideEffectObservation(False, 0, None, 0)
    try:
        entries = [child for child in base.iterdir() if child.is_dir()]
        stamps = [child.stat().st_mtime for child in entries]
    except OSError as exc:
        return SideEffectObservation(True, 0, None, 0, f"unreadable: {exc}")
    if not stamps:
        return SideEffectObservation(True, 0, None, 0)
    newest = max(stamps)
    today = time.strftime("%Y-%m-%d", time.localtime())
    same_day = sum(1 for stamp in stamps if time.strftime("%Y-%m-%d", time.localtime(stamp)) == today)
    return SideEffectObservation(
        True, len(entries),
        datetime.fromtimestamp(newest, timezone.utc).isoformat(timespec="seconds"),
        same_day,
    )


# --------------------------------------------------------------------------------------
# The record
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class BaselineRecord:
    observed_at: str
    root: str
    git: GitFacts
    package: PackageIdentity
    state_json: tuple[JsonIdentity, ...]
    config_json: tuple[JsonIdentity, ...]
    schemas: tuple[SqliteIdentity, ...]
    models: ModelIdentities
    owners: tuple[OwnerRow, ...]
    side_effects: SideEffectObservation
    authorization_gap: tuple[str, ...]

    def state_path_present(self, relpath: str) -> bool:
        return (Path(self.root) / relpath).is_file()

    def to_dict(self) -> dict[str, object]:
        return {
            "observed_at": self.observed_at,
            "root": self.root,
            "git": {
                "head": self.git.head, "branch": self.git.branch,
                "porcelain_total": self.git.porcelain_total, "modified": self.git.modified,
                "staged": self.git.staged, "untracked": self.git.untracked,
                "deleted": self.git.deleted, "other": self.git.other, "by_code": self.git.by_code,
                "error": self.git.error,
            },
            "package": {
                "path": self.package.path, "size": self.package.size, "mtime": self.package.mtime_iso,
                "sha256": self.package.sha256, "product_version": self.package.product_version,
                "file_version": self.package.file_version, "error": self.package.error,
            },
            "state_json": [{"relpath": j.relpath, "sha256": j.sha256, "readable": j.readable,
                            "keys": list(j.top_level_keys), "error": j.error} for j in self.state_json],
            "config_json": [{"relpath": j.relpath, "sha256": j.sha256, "readable": j.readable,
                             "keys": list(j.top_level_keys), "error": j.error} for j in self.config_json],
            "schemas": [{"relpath": s.relpath, "user_version": s.user_version, "page_size": s.page_size,
                         "encoding": s.encoding, "journal_mode": s.journal_mode,
                         "tables": list(s.table_names), "schema_digest": s.schema_digest,
                         "error": s.error} for s in self.schemas],
            "models": {
                "active_route": self.models.active_route, "active_status": self.models.active_status,
                "active_tags": list(self.models.active_tags), "curated_routes": list(self.models.curated_routes),
                "operating_profile_ids": list(self.models.operating_profile_ids),
                "catalog_error": self.models.catalog_error,
            },
            "owners": [{"owner": r.owner, "files": list(r.files), "tasks": r.task_ids} for r in self.owners],
            "side_effects": {
                "rolling_context_dirs": self.side_effects.rolling_context_dirs,
                "entries_today": self.side_effects.entries_today,
                "newest_entry_iso": self.side_effects.newest_entry_iso,
            },
            "authorization_gap": list(self.authorization_gap),
        }


def build_baseline(root: Path | str = REPO_ROOT, package: Path | str = INSTALLED_PACKAGE) -> BaselineRecord:
    """Measure everything HZ-001 needs, right now, from this machine."""
    root_path = Path(root).resolve()
    return BaselineRecord(
        observed_at=_now_iso(),
        root=str(root_path),
        git=observe_git(root_path),
        package=observe_package(package),
        state_json=tuple(observe_json(root_path, name) for name in _STATE_JSON_FILES),
        config_json=tuple(observe_json(root_path, name) for name in _CONFIG_JSON_FILES),
        schemas=tuple(observe_sqlite(root_path, name) for name in _STATE_SQLITE_FILES),
        models=observe_models(root_path),
        owners=observe_owners(root_path),
        side_effects=observe_test_side_effects(root_path),
        authorization_gap=observe_lane_authorization_gap(root_path),
    )


# --------------------------------------------------------------------------------------
# Inherited-claim reconciliation and the negative control
# --------------------------------------------------------------------------------------

CLAIM_KINDS = ("PACKAGE_IDENTITY", "SOURCE_REVISION", "DURABLE_STATE_PATH", "BUILD_RUN", "LANE_ADMISSION")


@dataclass(frozen=True)
class InheritedClaim:
    """One acceptance statement copied out of an inherited record."""

    claim_id: str
    kind: str
    assertion: str
    source_doc: str
    bound_value: str | None = None
    depends_on: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in CLAIM_KINDS:
            raise ValueError(f"unknown claim kind {self.kind!r}")
        if not self.claim_id.strip() or not self.assertion.strip():
            raise ValueError("a claim needs an id and an assertion")


def _claims_from_prior_record() -> tuple[InheritedClaim, ...]:
    """The claims in the 2026-09-07 record that HZ-001 must now re-verify.

    ``PACKAGE_IDENTITY`` is the one the negative control targets: every later claim in
    that record that leans on the installed package inherits its verdict.  Bound
    values are filled in by :func:`build_inherited_claims` from live observation.
    """
    claims = [
        InheritedClaim("P7-PACKAGE", "PACKAGE_IDENTITY",
                       "installed package identity confirmed", PRIOR_RECORD_DOC),
        InheritedClaim("P7-HEAD", "SOURCE_REVISION",
                       "isolated worktree is at the staging HEAD", PRIOR_RECORD_DOC,
                       bound_value="1067b814aaa6c2e90451c44ded491cb58704761c"),
        InheritedClaim("P7-INSTALLED-GUI", "LANE_ADMISSION",
                       "installed GUI acceptance remains open, bound to package identity",
                       PRIOR_RECORD_DOC, depends_on=("P7-PACKAGE",)),
        InheritedClaim("P7-E2E-MAP", "LANE_ADMISSION",
                       "installed acceptance row of the reusable source map",
                       PRIOR_RECORD_DOC, depends_on=("P7-PACKAGE",)),
        InheritedClaim("P7-A35", "BUILD_RUN",
                       "A35 (isolation) sits on gate G0, held by this baseline",
                       PRIOR_RECORD_DOC, depends_on=("P7-PACKAGE", "P7-HEAD")),
        InheritedClaim("P7-HZ001", "BUILD_RUN",
                       "HZ-001 recorded as IN_PROGRESS", PRIOR_RECORD_DOC,
                       depends_on=("P7-PACKAGE",)),
    ]
    claims.extend(
        InheritedClaim(f"P7-STATE-{index:02d}", "DURABLE_STATE_PATH",
                       f"{relative} is a durable state location", PRIOR_RECORD_DOC,
                       bound_value=relative)
        for index, relative in enumerate(PRIOR_RECORD_STATE_PATHS, start=1)
    )
    return tuple(claims)


def build_inherited_claims(package_sha256: str | None = None) -> tuple[InheritedClaim, ...]:
    """The prior record's claims, bound to a package digest.

    Call with the freshly observed digest for the honest variant; call with
    :data:`MISMATCHED_PACKAGE_DIGEST_20260907` to reproduce the deliberately broken
    HZ-001 negative control.
    """
    claims = _claims_from_prior_record()
    return tuple(
        InheritedClaim(c.claim_id, c.kind, c.assertion, c.source_doc,
                       package_sha256 if c.kind == "PACKAGE_IDENTITY" else c.bound_value,
                       c.depends_on)
        for c in claims
    )


@dataclass(frozen=True)
class InvalidatedClaim:
    claim_id: str
    kind: str
    code: str
    reason: str


@dataclass(frozen=True)
class Verdict:
    observed_package_sha256: str | None
    observed_head: str | None
    retained: tuple[str, ...]
    invalidated: tuple[InvalidatedClaim, ...]
    not_recomputable: tuple[str, ...]

    @property
    def invalidated_ids(self) -> tuple[str, ...]:
        return tuple(item.claim_id for item in self.invalidated)

    @property
    def inherited_acceptance_holds(self) -> bool:
        return not self.invalidated


def validate_inherited(
    record: BaselineRecord,
    evidence: tuple[InheritedClaim, ...] | list[InheritedClaim] | None = None,
) -> Verdict:
    """Invalidate every inherited claim whose recomputed identity no longer matches.

    Kinds checked against live observation: ``PACKAGE_IDENTITY`` (recomputed SHA-256),
    ``SOURCE_REVISION`` (recomputed HEAD), ``DURABLE_STATE_PATH`` (recomputed
    existence).  ``BUILD_RUN`` and ``LANE_ADMISSION`` are historical statements: they
    are never promoted to a live pass, and they inherit any invalidation they depend on.
    """
    claims = tuple(evidence if evidence is not None else build_inherited_claims(record.package.sha256))
    live: dict[str, bool | None] = {}

    def check(claim: InheritedClaim) -> bool | None:
        if claim.kind == "PACKAGE_IDENTITY":
            if not claim.bound_value or not record.package.sha256:
                return None
            return claim.bound_value.replace(":", "").upper() == record.package.sha256.upper()
        if claim.kind == "SOURCE_REVISION":
            if not claim.bound_value or not record.git.head:
                return None
            return claim.bound_value.strip() == record.git.head.strip()
        if claim.kind == "DURABLE_STATE_PATH":
            relative = claim.bound_value
            if not relative or not relative.startswith("state/"):
                return None
            return (Path(record.root) / relative).is_file()
        return None

    reasons: dict[str, InvalidatedClaim] = {}
    retained: list[str] = []
    unknown: list[str] = []
    by_id = {claim.claim_id: claim for claim in claims}

    for claim in claims:
        result = check(claim)
        live[claim.claim_id] = result
        if result is False:
            reasons[claim.claim_id] = InvalidatedClaim(
                claim.claim_id, claim.kind, "HZ_BASELINE_IDENTITY_MISMATCH",
                _mismatch_reason(claim, record),
            )
        elif result is None:
            if claim.kind in ("BUILD_RUN", "LANE_ADMISSION"):
                unknown.append(claim.claim_id)
            else:
                unknown.append(claim.claim_id)
        else:
            retained.append(claim.claim_id)

    # Transitive invalidation: a claim leaning on an invalidated claim falls with it.
    changed = True
    while changed:
        changed = False
        for claim in claims:
            if claim.claim_id in reasons or not claim.depends_on:
                continue
            for parent in claim.depends_on:
                if parent in reasons:
                    reasons[claim.claim_id] = InvalidatedClaim(
                        claim.claim_id, claim.kind, "HZ_BASELINE_BOUND_CLAIM_INVALID",
                        f"depends on invalidated claim {parent}",
                    )
                    if claim.claim_id in unknown:
                        unknown.remove(claim.claim_id)
                    if claim.claim_id in retained:
                        retained.remove(claim.claim_id)
                    changed = True
                    break

    return Verdict(
        observed_package_sha256=record.package.sha256,
        observed_head=record.git.head,
        retained=tuple(sorted(retained)),
        invalidated=tuple(reasons[key] for key in sorted(reasons)),
        not_recomputable=tuple(sorted(unknown)),
    )


def _mismatch_reason(claim: InheritedClaim, record: BaselineRecord) -> str:
    if claim.kind == "PACKAGE_IDENTITY":
        return (f"inherited digest {claim.bound_value} != recomputed digest "
                f"{record.package.sha256}")
    if claim.kind == "SOURCE_REVISION":
        return f"inherited HEAD {claim.bound_value} != recomputed HEAD {record.git.head}"
    return f"{claim.assertion!r} is not present in the live tree"


# --------------------------------------------------------------------------------------
# Inherited U/A ledger mapping
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class LedgerRow:
    item_id: str
    meaning: str
    task_mapping: str
    gate: str | None


_LEDGER_TABLES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    # Matched by prefix: the ledger writes its ranges with an en dash, which must not
    # be a byte-exact dependency of the parser.
    ("## Original U01", "U", ("meaning", "task_mapping")),
    ("## Original A01", "A", ("task_mapping", "gate")),
)


def _table_rows(path: Path, heading: str, columns: tuple[str, ...]) -> tuple[LedgerRow, ...]:
    text = path.read_text(encoding="utf-8").splitlines()
    try:
        start = next(index for index, line in enumerate(text) if line.startswith(heading))
    except StopIteration as exc:
        raise ValueError(f"ledger heading {heading!r} not found in {path.name}") from exc
    rows: list[LedgerRow] = []
    for line in text[start + 1:]:
        if line.startswith("## "):
            break
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3 or not re.fullmatch(r"[UA]\d{2}", cells[0]):
            continue
        values = dict(zip(columns, cells[1:3]))
        rows.append(
            LedgerRow(
                item_id=cells[0],
                meaning=values.get("meaning", ""),
                task_mapping=values.get("task_mapping", ""),
                gate=values.get("gate") or None,
            )
        )
    return tuple(rows)


def parse_inherited_ledger(root: Path | str = REPO_ROOT) -> dict[str, tuple[LedgerRow, ...]]:
    """Read the U01-U27 and A01-A40 tables out of the controlling ledger, live."""
    root = Path(root)
    document = root / LEDGER_DOC
    parsed: dict[str, tuple[LedgerRow, ...]] = {}
    for heading, group, columns in _LEDGER_TABLES:
        rows = _table_rows(document, heading, columns)
        parsed[group] = tuple(row for row in rows if row.item_id.startswith(group))
    return parsed


@dataclass(frozen=True)
class LedgerMapping:
    item_id: str
    disposition: str
    hz_task: str
    retained_evidence: str | None
    remaining_gate: str | None


#: Which recomputable fact carries each item this lane owns.  A predicate that this
#: build cannot recompute offline is listed explicitly as ``not_recomputable`` so the
#: row reports an open gate instead of borrowing someone else's evidence.
_LEDGER_EVIDENCE_RULES: dict[str, tuple[str, str]] = {
    "U07": ("model_identities", "sealed catalog routes recomputed; quantified hardware fit open"),
    "U12": ("not_recomputable", "provider catalog/auth/budget needs the gated live observation"),
    "U13": ("not_recomputable", "deferred Grok row stays open until a compliant Flash route exists"),
    "U21": ("source_observed", "isolated source revision and dirty counts recomputed"),
    "U25": ("source_observed", "isolated worktree and single-writer scope recomputed"),
    "U28": ("source_observed", "other writers preserved: no live-tree write is in scope"),
    "A14": ("not_recomputable", "provider lane admission needs the gated live observation"),
    "A15": ("not_recomputable", "deferred Grok acceptance stays open under the Flash rule"),
    "A35": ("source_observed", "isolation scope recomputed; G0/G5 acceptance open"),
    "A40": ("package_identity", "installed package digest recomputed; G0 acceptance open"),
}

_LANE_TASKS = ("HZ-001", "HZ-002", "HZ-003")


def _predicates(record: BaselineRecord, verdict: Verdict) -> dict[str, bool]:
    return {
        "source_observed": record.git.error is None and bool(record.git.head),
        "package_identity": record.package.sha256 is not None
        and "P7-PACKAGE" not in verdict.invalidated_ids,
        "model_identities": bool(record.models.curated_routes),
        "not_recomputable": False,
    }


def map_inherited_ledger(
    record: BaselineRecord,
    verdict: Verdict,
    *,
    root: Path | str = REPO_ROOT,
) -> tuple[LedgerMapping, ...]:
    """Map every inherited U/A item to retained evidence or the remaining gate.

    Only items whose controlling row names HZ-001, HZ-002 or HZ-003 are claimed by
    this lane; every other item is reported as ``OWNED_ELSEWHERE`` with its ledger
    gate preserved, so the mapping is complete and auditable rather than silent.  A
    stale package digest turns every package-carried row back into an open gate.
    """
    ledger = parse_inherited_ledger(root)
    holds = _predicates(record, verdict)
    mappings: list[LedgerMapping] = []
    for group in ("U", "A"):
        for row in ledger[group]:
            task = next((name for name in _LANE_TASKS if name in row.task_mapping), "")
            rule = _LEDGER_EVIDENCE_RULES.get(row.item_id)
            if not task or rule is None:
                mappings.append(LedgerMapping(row.item_id, "OWNED_ELSEWHERE", task, None, row.gate))
                continue
            predicate, description = rule
            if holds.get(predicate, False):
                mappings.append(
                    LedgerMapping(row.item_id, "RETAINED_EVIDENCE", task,
                                  f"{PRIOR_RECORD_DOC}#{row.item_id}: {description}", row.gate)
                )
            else:
                mappings.append(
                    LedgerMapping(row.item_id, "REMAINING_GATE", task,
                                  f"predicate {predicate} is false for this build", row.gate)
                )
    return tuple(mappings)


# --------------------------------------------------------------------------------------
# Estate findings that HZ-002 must carry forward
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class EstateFinding:
    finding_id: str
    title: str
    observed_on: str
    impact: str
    evidence: str


ESTATE_FINDINGS: tuple[EstateFinding, ...] = (
    EstateFinding(
        "HZ002-F1",
        "A test run is not side-effect free in this tree",
        "2026-09-24",
        "The inherited pytest suite created new state/rolling_context/<id>/ directories "
        "while running, so no lane may treat a suite pass as a read-only observation and "
        "the durable state tree must be quarantined before the suite is called side-effect free.",
        "live count from li.baseline.reconcile.observe_test_side_effects",
    ),
    EstateFinding(
        "HZ002-F2",
        "The isolated worktree's git metadata was prunable before repair",
        "2026-09-24",
        "``.git`` pointed at a stale staging worktree admin directory, so any revision "
        "identity taken from the tree before ``git worktree repair`` was unverifiable.",
        "docs/verification/2026-09-24-hz004-source-map-and-file-ownership.md",
    ),
    EstateFinding(
        "HZ002-F3",
        "Durable state is not schema-versioned",
        "2026-09-24",
        "PRAGMA user_version is 0 on the live databases, so a rollback cannot tell a "
        "newer journal from an older schema by version alone and must compare monotonic "
        "record sequence and mtime instead.",
        "PRAGMA read of state/*.sqlite3 opened with file:...?mode=ro",
    ),
    EstateFinding(
        "HZ002-F4",
        "The prior record names a durable state file that is not in the tree",
        "2026-09-24",
        "state/goals.sqlite3 is listed as a durable state location in the 2026-09-07 "
        "record but does not exist in the isolated tree today, so that claim must not be "
        "restated as current.",
        "validate_inherited DURABLE_STATE_PATH check",
    ),
)


__all__ = [
    "CLAIM_KINDS",
    "CONFIG_JSON_FILES",
    "ESTATE_FINDINGS",
    "INSTALLED_PACKAGE",
    "LEDGER_DOC",
    "MISMATCHED_PACKAGE_DIGEST_20260907",
    "OWNERSHIP_DOC",
    "PRIOR_RECORD_DOC",
    "PRIOR_RECORD_STATE_PATHS",
    "BaselineRecord",
    "EstateFinding",
    "GitFacts",
    "InheritedClaim",
    "InvalidatedClaim",
    "JsonIdentity",
    "LedgerMapping",
    "LedgerRow",
    "ModelIdentities",
    "OwnerRow",
    "PackageIdentity",
    "SideEffectObservation",
    "SqliteIdentity",
    "Verdict",
    "build_baseline",
    "build_inherited_claims",
    "map_inherited_ledger",
    "observe_git",
    "observe_json",
    "observe_models",
    "observe_owners",
    "observe_package",
    "observe_sqlite",
    "observe_test_side_effects",
    "parse_inherited_ledger",
    "sha256_path",
    "validate_inherited",
]

#: Public alias of the config identities :func:`build_baseline` measures.
CONFIG_JSON_FILES = _CONFIG_JSON_FILES
