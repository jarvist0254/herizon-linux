"""Installed-command inventory — HZ-046.

Enumerates executable files found in the declared PATH directories plus one declared
extra root, and records for each whether a passive manifest exists.

The data model has **no field that could carry an "every command" claim** — no
``complete``, ``exhaustive``, ``all_commands`` or ``every_command``.  Coverage is
reported as counts (``manifested`` / ``total``) against *the scanned inventory only*,
and :data:`COVERAGE_NOTICE` is a mandatory, non-removable part of every
:class:`CoverageReport` (constructing a report without it raises).  Coverage below 100%
is the normal, expected state: unscanned roots, package-managed shims, shell
aliases/functions and not-yet-installed commands are permanently outside the
denominator.

Filesystem access here is read-only enumeration (``os.listdir``/``os.stat``), never
execution.
"""
from __future__ import annotations

import collections.abc
import dataclasses
import os
import stat
from dataclasses import dataclass
from fractions import Fraction
from typing import Callable, Iterable, Mapping
from pathlib import Path

from li.hz.values import BusinessValueError, decimal_quantity
from li.cmdrag.manifest import CommandManifest

#: Bound on enumeration; a runaway root is reported as truncated, not silently shortened.
MAX_INVENTORY_ENTRIES = 20_000

#: Every statement this module is allowed to make about coverage.
COVERAGE_NOTICE = (
    "Coverage is manifested/total over the scanned inventory only. It is not a claim "
    "about every command that exists, is installable, or is reachable through a shell "
    "alias, function or unscanned directory. Coverage below 100% is the normal state."
)

ORIGIN_PATH = "path"
ORIGIN_EXTRA = "extra"

#: Windows has no executable bit; the suffix stands in.  POSIX uses the mode bits.
WINDOWS_EXECUTABLE_SUFFIXES: frozenset[str] = frozenset({".exe", ".cmd", ".bat", ".com"})

SKIP_NOT_ABSOLUTE = "NOT_ABSOLUTE"
SKIP_MISSING = "MISSING"
SKIP_NOT_A_DIRECTORY = "NOT_A_DIRECTORY"
SKIP_UNREADABLE = "UNREADABLE"
SKIP_SYMLINK = "SYMLINK_REFUSED"
SKIP_BUDGET = "ENTRY_BUDGET"
_SKIP_REASONS: frozenset[str] = frozenset(
    {
        SKIP_NOT_ABSOLUTE,
        SKIP_MISSING,
        SKIP_NOT_A_DIRECTORY,
        SKIP_UNREADABLE,
        SKIP_SYMLINK,
        SKIP_BUDGET,
    }
)


@dataclass(frozen=True)
class CommandEntry:
    """One installed command as *seen* by enumeration — never a claim about capability."""

    name: str
    exe_path: str
    root: str
    origin: str
    has_manifest: bool
    entry_index: int

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("name is required")
        if not isinstance(self.exe_path, str) or not self.exe_path:
            raise ValueError("exe_path is required")
        if self.origin not in (ORIGIN_PATH, ORIGIN_EXTRA):
            raise ValueError(f"origin must be {ORIGIN_PATH!r} or {ORIGIN_EXTRA!r}")
        if type(self.has_manifest) is not bool:
            raise ValueError("has_manifest must be bool")
        if isinstance(self.entry_index, bool) or not isinstance(self.entry_index, int):
            raise ValueError("entry_index must be int")

    @property
    def manifested(self) -> bool:
        return self.has_manifest

    def to_public_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "exe_path": self.exe_path,
            "root": self.root,
            "origin": self.origin,
            "has_manifest": self.has_manifest,
            "entry_index": self.entry_index,
        }


@dataclass(frozen=True)
class SkippedRoot:
    """A directory that could not contribute, so the denominator says so out loud."""

    root: str
    origin: str
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.root, str) or not self.root:
            raise ValueError("root is required")
        if self.origin not in (ORIGIN_PATH, ORIGIN_EXTRA):
            raise ValueError("origin must be path|extra")
        if self.reason not in _SKIP_REASONS:
            raise ValueError(f"reason must be one of {sorted(_SKIP_REASONS)}")

    def to_public_dict(self) -> dict[str, object]:
        return {"root": self.root, "origin": self.origin, "reason": self.reason}


@dataclass(frozen=True)
class ShadowedEntry:
    """PATH order wins; the loser is recorded rather than dropped silently."""

    name: str
    root: str
    kept_root: str

    def to_public_dict(self) -> dict[str, object]:
        return {"name": self.name, "root": self.root, "kept_root": self.kept_root}


@dataclass(frozen=True)
class CoverageReport:
    """Counts, an exact ratio, and the mandatory partial-coverage statement."""

    total: int
    manifested: int
    roots_scanned: int
    skipped_roots: int
    shadowed: int
    truncated: bool
    notice: str = COVERAGE_NOTICE

    def __post_init__(self) -> None:
        for name in ("total", "manifested", "roots_scanned", "skipped_roots", "shadowed"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative int")
        if self.manifested > self.total:
            raise ValueError("manifested cannot exceed total; the denominator would be a lie")
        if type(self.truncated) is not bool:
            raise ValueError("truncated must be bool")
        if self.notice != COVERAGE_NOTICE:
            raise ValueError("the partial-coverage notice may not be dropped or reworded")

    @property
    def unmanifested(self) -> int:
        return self.total - self.manifested

    @property
    def ratio(self) -> Fraction:
        """Exact rational, never a float that could round 99.96% up to 1.0."""
        if self.total == 0:
            return Fraction(0, 1)
        return Fraction(self.manifested, self.total)

    @property
    def is_partial(self) -> bool:
        """True for an empty inventory too: nothing scanned proves nothing covered."""
        return self.ratio < 1

    def percent_text(self, places: int = 2) -> str:
        """A percent string, or a refusal when the exact value needs more places."""
        if self.total == 0:
            return decimal_quantity("0", unit="percent", places=places)
        scaled, remainder = divmod(self.manifested * 100 * (10 ** places), self.total)
        if remainder:
            raise BusinessValueError(
                f"{self.manifested}/{self.total} has no exact {places}-place percent; "
                "refusing to round a coverage claim"
            )
        text = str(scaled).rjust(places + 1, "0")
        whole, frac = (text[:-places], text[-places:]) if places else (text, "")
        return decimal_quantity(f"{whole}.{frac}" if places else whole, unit="percent", places=places)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "total": self.total,
            "manifested": self.manifested,
            "unmanifested": self.unmanifested,
            "roots_scanned": self.roots_scanned,
            "skipped_roots": self.skipped_roots,
            "shadowed": self.shadowed,
            "truncated": self.truncated,
            "ratio_numerator": self.ratio.numerator,
            "ratio_denominator": self.ratio.denominator,
            "is_partial": self.is_partial,
            "notice": self.notice,
        }


@dataclass(frozen=True)
class Inventory:
    """The scanned inventory.  Deliberately has no completeness field of any kind."""

    entries: tuple[CommandEntry, ...] = ()
    skipped_roots: tuple[SkippedRoot, ...] = ()
    shadowed: tuple[ShadowedEntry, ...] = ()
    truncated: bool = False
    path_dirs: tuple[str, ...] = ()
    extra_roots: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.entries, tuple) or any(
            not isinstance(e, CommandEntry) for e in self.entries
        ):
            raise ValueError("entries must be a tuple of CommandEntry")
        names = [e.name for e in self.entries]
        if len(names) != len(set(names)):
            raise ValueError("duplicate command name in inventory; PATH order must dedupe")
        if type(self.truncated) is not bool:
            raise ValueError("truncated must be bool")

    def names(self) -> tuple[str, ...]:
        """Exact command texts, in scan order.  Nothing here is normalized or rendered."""
        return tuple(entry.name for entry in self.entries)

    @property
    def exact_names(self) -> frozenset[str]:
        return frozenset(entry.name for entry in self.entries)

    def entry_for(self, name: str) -> CommandEntry | None:
        for entry in self.entries:
            if entry.name == name:
                return entry
        return None

    def coverage(self) -> CoverageReport:
        return CoverageReport(
            total=len(self.entries),
            manifested=sum(1 for e in self.entries if e.has_manifest),
            roots_scanned=len(self.path_dirs) + len(self.extra_roots),
            skipped_roots=len(self.skipped_roots),
            shadowed=len(self.shadowed),
            truncated=self.truncated,
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "entries": [e.to_public_dict() for e in self.entries],
            "skipped_roots": [s.to_public_dict() for s in self.skipped_roots],
            "shadowed": [s.to_public_dict() for s in self.shadowed],
            "truncated": self.truncated,
            "coverage": self.coverage().to_public_dict(),
        }


def default_is_executable(path: Path) -> bool:
    """Platform rule for "looks runnable"; injected in tests so they stay portable."""
    try:
        info = os.stat(str(path))
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    if os.name == "nt":
        return Path(path).suffix.lower() in WINDOWS_EXECUTABLE_SUFFIXES
    return bool(info.st_mode & 0o111)


def path_dirs_from_env(raw: str | None) -> tuple[str, ...]:
    """Split a PATH string.  Pure text work: nothing is opened or executed."""
    if not isinstance(raw, str) or not raw:
        return ()
    return tuple(part for part in raw.split(os.pathsep) if part)


def _classify_dir(root: str, origin: str) -> tuple[SkippedRoot | None, Path | None]:
    if not os.path.isabs(root):
        return SkippedRoot(root=root, origin=origin, reason=SKIP_NOT_ABSOLUTE), None
    path = Path(root)
    try:
        info = os.lstat(str(path))
    except OSError:
        return SkippedRoot(root=root, origin=origin, reason=SKIP_MISSING), None
    if stat.S_ISLNK(info.st_mode):
        return SkippedRoot(root=root, origin=origin, reason=SKIP_SYMLINK), None
    if not stat.S_ISDIR(info.st_mode):
        return SkippedRoot(root=root, origin=origin, reason=SKIP_NOT_A_DIRECTORY), None
    return None, path


def build_inventory(
    *,
    path_dirs: Iterable[str] = (),
    extra_roots: Iterable[str] = (),
    manifests: Mapping[str, CommandManifest] | None = None,
    is_executable: Callable[[Path], bool] = default_is_executable,
    max_entries: int = MAX_INVENTORY_ENTRIES,
) -> Inventory:
    """Enumerate executables in ``path_dirs`` then ``extra_roots``, PATH order first.

    ``manifests`` is the passive manifest index keyed by command name; presence there is
    the only thing that sets ``has_manifest``.  A name that is merely installed is
    never treated as known (see :mod:`li.cmdrag.surface`).
    """
    if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries <= 0:
        raise ValueError("max_entries must be a positive int")
    if manifests is None:
        manifests = {}
    if not isinstance(manifests, collections.abc.Mapping):
        raise ValueError("manifests must be a mapping of name -> CommandManifest")
    for name, manifest in manifests.items():
        if not isinstance(name, str) or not isinstance(manifest, CommandManifest):
            raise ValueError("manifests must map str -> CommandManifest")
        if name != manifest.name:
            raise ValueError(f"manifest key {name!r} disagrees with manifest name {manifest.name!r}")

    entries: list[CommandEntry] = []
    skipped: list[SkippedRoot] = []
    shadowed: list[ShadowedEntry] = []
    truncated = False
    seen: dict[str, str] = {}
    used = 0

    for origin, roots in ((ORIGIN_PATH, tuple(path_dirs)), (ORIGIN_EXTRA, tuple(extra_roots))):
        for root in roots:
            if not isinstance(root, str) or not root:
                skipped.append(SkippedRoot(root=str(root), origin=origin, reason=SKIP_NOT_ABSOLUTE))
                continue
            skip, directory = _classify_dir(root, origin)
            if skip is not None:
                skipped.append(skip)
                continue
            assert directory is not None
            try:
                names = sorted(os.listdir(str(directory)))
            except OSError:
                skipped.append(SkippedRoot(root=root, origin=origin, reason=SKIP_UNREADABLE))
                continue
            for name in names:
                candidate = directory / name
                try:
                    if not is_executable(candidate):
                        continue
                except Exception:  # a predicate that blows up must not abort the scan
                    skipped.append(SkippedRoot(root=root, origin=origin, reason=SKIP_UNREADABLE))
                    continue
                if used >= max_entries:
                    truncated = True
                    break
                if name in seen:
                    shadowed.append(ShadowedEntry(name=name, root=root, kept_root=seen[name]))
                    continue
                seen[name] = root
                used += 1
                entries.append(
                    CommandEntry(
                        name=name,
                        exe_path=str(candidate),
                        root=root,
                        origin=origin,
                        has_manifest=name in manifests,
                        entry_index=len(entries),
                    )
                )
            if truncated:
                skipped.append(SkippedRoot(root=root, origin=origin, reason=SKIP_BUDGET))
                break

    return Inventory(
        entries=tuple(entries),
        skipped_roots=tuple(skipped),
        shadowed=tuple(shadowed),
        truncated=truncated,
        path_dirs=tuple(path_dirs),
        extra_roots=tuple(extra_roots),
    )


# The field names below are what the single-writer ownership test asserts against: the
# inventory data model must not be able to carry an "every command" claim at all.
FORBIDDEN_COMPLETENESS_FIELDS: frozenset[str] = frozenset(
    {
        "complete",
        "completed",
        "every_command",
        "all_commands",
        "exhaustive",
        "universal",
        "supports_everything",
    }
)


def _model_fields(cls: type) -> frozenset[str]:
    return frozenset(f.name for f in dataclasses.fields(cls))


#: The public dataclass fields this module exposes, for the negative-control test.
INVENTORY_MODEL_FIELDS: dict[str, frozenset[str]] = {
    "CommandEntry": _model_fields(CommandEntry),
    "SkippedRoot": _model_fields(SkippedRoot),
    "ShadowedEntry": _model_fields(ShadowedEntry),
    "CoverageReport": _model_fields(CoverageReport),
    "Inventory": _model_fields(Inventory),
}
