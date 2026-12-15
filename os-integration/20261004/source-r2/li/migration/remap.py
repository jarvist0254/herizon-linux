"""Root remapping for migrated absolute paths (HZ-047 req. 3).

A migrated row must keep its *identity* (primary key, logical root id, relative
location) while its *location* changes with the host.  Export therefore never ships
a host path: it ships a :class:`PortablePath` (``logical_root_id`` +
``relative_path``) and import rebuilds an absolute path from the destination
:class:`RootMap`.  Identity fields are untouched by that translation, which is what
"preserve IDs" means operationally.

The two directions are pure lexical functions: nothing here touches the filesystem,
so a bundle produced on Windows can be consumed on Linux and back.

Case rules (§13: "preserve IDs" means never let two records land on one file):

* a Windows-shaped destination (``X:\\`` or ``\\\\server\\share``) is compared
  case-**insensitively**, so ``Notes.txt`` and ``notes.txt`` are the same target;
* a POSIX destination (``/srv/...``) is compared case-**exactly**;
* :class:`RootMap` accepts an explicit ``case_insensitive`` override, whose default
  is the host that runs the import (``os.name == "nt"``).

A remap that would collapse two distinct record identities onto one destination path
raises :class:`RootRemapCollisionRefusal` naming **both** identities.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from li.hz.values import canonical_json
from li.migration.schema import (
    MigrationError,
    RootRemapCollisionRefusal,
    UnmappedPathRefusal,
)

_DRIVE_RE = re.compile(r"^([A-Za-z]:)([/\\].*)?$")
_UNC_RE = re.compile(r"^[/\\]{2}([^/\\]+)[/\\]([^/\\]+)([/\\].*)?$")
_WINDOWS_ABSOLUTE_RE = re.compile(r"^(?:[A-Za-z]:[/\\]|[/\\]{2}[^/\\]+[/\\])")
_WINDOWS_STREAM_RE = re.compile(r"^[A-Za-z]:[/\\]")

PORTABLE_ROOT_KEY = "logical_root_id"
PORTABLE_RELATIVE_KEY = "relative_path"
PORTABLE_FORM_KEY = "source_form"
SOURCE_FORMS: frozenset[str] = frozenset({"absolute", "relative"})


def is_windows_absolute(value: str) -> bool:
    """Drive-absolute or UNC: a path shape that only exists on Windows hosts."""
    return bool(_WINDOWS_ABSOLUTE_RE.match(str(value)))


def is_posix_absolute(value: str) -> bool:
    text = str(value)
    return text.startswith("/") and not text.startswith("//")


def is_absolute_form(value: str) -> bool:
    text = str(value)
    return is_windows_absolute(text) or is_posix_absolute(text)


def normalize_separators(value: str) -> str:
    """Windows and Linux agree on ``/``; drive letters keep their case, not their slash."""
    text = str(value)
    drive = _DRIVE_RE.match(text)
    if drive:
        head = drive.group(1).upper()
        tail = drive.group(2) or "/"
        return head + tail.replace("\\", "/")
    unc = _UNC_RE.match(text)
    if unc:
        server, share, tail = unc.group(1), unc.group(2), unc.group(3) or ""
        return f"//{server}/{share}" + tail.replace("\\", "/")
    return text.replace("\\", "/") if is_windows_absolute(text) else text


def _collapse_slashes(text: str) -> str:
    preserved = text[1:] if text.startswith("//") else text
    parts = [segment for segment in preserved.split("/") if segment not in ("", ".")]
    if text.startswith("//"):
        return "//" + "/".join(parts)
    if text.startswith("/"):
        return "/" + "/".join(parts)
    return "/".join(parts)


def split_absolute(value: str) -> tuple[str, str]:
    """``(anchor, relative)`` for a stored absolute path, purely lexically.

    The anchor keeps a trailing slash (``D:/``, ``//server/share/`` or ``/``) so
    ``anchor + relative`` is the original path; ``relative`` may be empty.  Nothing
    here touches the host filesystem.
    """
    text = str(value)
    if not is_absolute_form(text):
        raise UnmappedPathRefusal(f"not an absolute stored path: {text!r}")
    normalized = normalize_separators(text)
    if _DRIVE_RE.match(text):
        return normalized[:3], normalized[3:].lstrip("/")
    unc = _UNC_RE.match(text)
    if unc:
        head = f"//{unc.group(1)}/{unc.group(2)}"
        return head + "/", normalized[len(head):].lstrip("/")
    return "/", normalized[1:].lstrip("/")


def normalize_root(value: str, *, field: str = "root") -> str:
    """An absolute root, slash-normalized, without traversal and without a trailing slash."""
    text = str(value)
    if not text.strip():
        raise MigrationError(f"{field} must be a non-empty absolute path")
    if "\x00" in text or any(ord(char) < 32 for char in text):
        raise MigrationError(f"{field} contains a control character")
    if not is_absolute_form(text):
        raise MigrationError(f"{field} must be absolute (drive-absolute, UNC or POSIX): {text!r}")
    normalized = normalize_separators(text)
    if ".." in [segment for segment in normalized.split("/") if segment]:
        raise MigrationError(f"{field} may not contain traversal segments: {text!r}")
    drive = _DRIVE_RE.match(normalized)
    if drive:
        parts = [segment for segment in (drive.group(2) or "").split("/") if segment not in ("", ".")]
        return drive.group(1).upper() + "/" + "/".join(parts)
    unc = _UNC_RE.match(normalized)
    if unc:
        parts = [segment for segment in (unc.group(3) or "").split("/") if segment not in ("", ".")]
        head = f"//{unc.group(1)}/{unc.group(2)}"
        return head + ("/" + "/".join(parts) if parts else "")
    body = [segment for segment in normalized.split("/") if segment not in ("", ".")]
    return "/" + "/".join(body)


def fold_path(value: str, *, case_insensitive: bool) -> str:
    """The comparison key: case-folded on a case-insensitive host, byte-exact on POSIX.

    The policy is the *destination host's*, never the shape of one path, so a
    Windows-authored relative segment cannot smuggle a case-only collision past a
    POSIX import (and the reverse).
    """
    normalized = normalize_separators(value)
    return normalized.casefold() if case_insensitive else normalized


def host_is_case_insensitive() -> bool:
    return os.name == "nt"


@dataclass(frozen=True)
class PortablePath:
    """A location split into identity (which root) and place (where inside it)."""

    root_id: str
    relative_path: str
    source_form: str = "absolute"

    def __post_init__(self) -> None:
        if not isinstance(self.root_id, str) or not self.root_id.strip():
            raise MigrationError("portable path requires a logical_root_id")
        if self.source_form not in SOURCE_FORMS:
            raise MigrationError(f"unknown source_form {self.source_form!r}")
        relative = str(self.relative_path)
        if "\x00" in relative or any(char < " " for char in relative):
            raise MigrationError("portable relative path contains a control character")
        if relative.startswith(("/", "\\")) or _WINDOWS_STREAM_RE.match(relative):
            raise MigrationError(f"portable relative path must be relative: {relative!r}")
        segments = relative.split("/") if relative not in ("", ".") else []
        for segment in segments:
            if segment in ("", ".", ".."):
                raise MigrationError(
                    f"portable relative path may not contain empty, '.' or '..' segments: {relative!r}"
                )
            if ":" in segment:
                raise MigrationError(
                    f"portable relative path segment carries a stream/drive marker: {segment!r}"
                )

    @property
    def segments(self) -> tuple[str, ...]:
        return tuple() if self.relative_path in ("", ".") else tuple(self.relative_path.split("/"))

    def to_json(self) -> str:
        """The exact text stored in a migrated path column (canonical, key-sorted)."""
        return canonical_json(
            {
                PORTABLE_ROOT_KEY: self.root_id,
                PORTABLE_RELATIVE_KEY: self.relative_path or ".",
                PORTABLE_FORM_KEY: self.source_form,
            }
        )

    @staticmethod
    def from_json(value: str) -> "PortablePath":
        import json

        if not isinstance(value, str):
            raise MigrationError("portable path must be stored as a JSON string")
        try:
            parsed = json.loads(value)
        except ValueError as exc:
            raise MigrationError(f"portable path is not valid JSON: {value!r}") from exc
        if not isinstance(parsed, dict) or set(parsed) != {
            PORTABLE_ROOT_KEY,
            PORTABLE_RELATIVE_KEY,
            PORTABLE_FORM_KEY,
        }:
            raise MigrationError(f"portable path fields differ: {value!r}")
        return PortablePath(
            root_id=parsed[PORTABLE_ROOT_KEY],
            relative_path=parsed[PORTABLE_RELATIVE_KEY],
            source_form=parsed[PORTABLE_FORM_KEY],
        )


def portable_to_json(portable: PortablePath) -> str:
    return portable.to_json()


def portable_from_json(value: str) -> PortablePath:
    return PortablePath.from_json(value)


@dataclass(frozen=True)
class RootEntry:
    root_id: str
    source_root: str
    dest_root: str

    @property
    def dest_is_windows(self) -> bool:
        return is_windows_absolute(self.dest_root)

    def to_public(self) -> dict[str, str]:
        return {
            "logical_root_id": self.root_id,
            "source_root": self.source_root,
            "dest_root": self.dest_root,
        }

    @staticmethod
    def from_public(value: Mapping[str, object]) -> "RootEntry":
        if not isinstance(value, Mapping):
            raise MigrationError("root map entry must be an object")
        try:
            return RootEntry(
                root_id=str(value["logical_root_id"]),
                source_root=str(value["source_root"]),
                dest_root=str(value["dest_root"]),
            )
        except KeyError as exc:
            raise MigrationError(f"root map entry missing field {exc.args[0]!r}") from exc


@dataclass(frozen=True)
class RootMap:
    """``source_root -> dest_root`` for every logical root, with the host's case policy."""

    entries: tuple[RootEntry, ...]
    case_insensitive: bool

    @classmethod
    def build(
        cls,
        source_roots: Mapping[str, str],
        dest_roots: Mapping[str, str],
        *,
        case_insensitive: bool | None = None,
    ) -> "RootMap":
        if not isinstance(source_roots, Mapping) or not isinstance(dest_roots, Mapping):
            raise MigrationError("root remap needs two mappings of logical root id -> absolute path")
        if not source_roots:
            raise MigrationError("root remap requires at least one logical root")
        if set(source_roots) != set(dest_roots):
            missing = sorted(set(source_roots) - set(dest_roots))
            extra = sorted(set(dest_roots) - set(source_roots))
            raise MigrationError(
                "root remap needs exactly the source's logical roots "
                f"(missing destinations: {missing}, unexpected: {extra})"
            )
        fold = host_is_case_insensitive() if case_insensitive is None else bool(case_insensitive)
        entries: list[RootEntry] = []
        for root_id in sorted(source_roots):
            if not isinstance(root_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", root_id):
                raise MigrationError(f"invalid logical root id {root_id!r}")
            entries.append(
                RootEntry(
                    root_id=root_id,
                    source_root=normalize_root(source_roots[root_id], field=f"source root {root_id}"),
                    dest_root=normalize_root(dest_roots[root_id], field=f"destination root {root_id}"),
                )
            )
        _reject_collisions(
            ((entry.root_id, entry.root_id, entry.dest_root) for entry in entries),
            case_insensitive=fold,
            kind="logical root",
        )
        return cls(entries=tuple(entries), case_insensitive=fold)

    @classmethod
    def for_export(
        cls,
        source_roots: Mapping[str, str],
        *,
        case_insensitive: bool | None = None,
    ) -> "RootMap":
        """An identity remap: export needs root *matching*, not a destination."""
        return cls.build(
            source_roots, dict(source_roots), case_insensitive=case_insensitive
        )

    @property
    def root_ids(self) -> tuple[str, ...]:
        return tuple(entry.root_id for entry in self.entries)

    def entry(self, root_id: str) -> RootEntry:
        for candidate in self.entries:
            if candidate.root_id == root_id:
                return candidate
        raise UnmappedPathRefusal(
            f"bundle references logical root {root_id!r} that the destination remap does not provide",
            detail={"logical_root_id": root_id},
        )

    def to_public(self) -> list[dict[str, str]]:
        return [entry.to_public() for entry in self.entries]

    @classmethod
    def from_public(
        cls, value: Iterable[Mapping[str, object]], *, case_insensitive: bool = False
    ) -> "RootMap":
        entries = tuple(RootEntry.from_public(item) for item in value)
        if not entries:
            raise MigrationError("root map is empty")
        ids = [entry.root_id for entry in entries]
        if len(set(ids)) != len(ids):
            raise MigrationError(f"root map has duplicate logical root ids: {sorted(ids)}")
        normalized = tuple(
            RootEntry(
                root_id=entry.root_id,
                source_root=normalize_root(entry.source_root, field="source root"),
                dest_root=normalize_root(entry.dest_root, field="destination root"),
            )
            for entry in sorted(entries, key=lambda e: e.root_id)
        )
        _reject_collisions(
            ((entry.root_id, entry.root_id, entry.dest_root) for entry in normalized),
            case_insensitive=case_insensitive,
            kind="logical root",
        )
        return cls(entries=normalized, case_insensitive=bool(case_insensitive))

    def source_entries(self) -> dict[str, str]:
        return {entry.root_id: entry.source_root for entry in self.entries}

    def dest_entries(self) -> dict[str, str]:
        return {entry.root_id: entry.dest_root for entry in self.entries}

    def match_source(self, value: str, *, field: str = "path") -> PortablePath:
        """Portability: the longest declared source root that contains ``value``."""
        text = str(value)
        if not is_absolute_form(text):
            raise UnmappedPathRefusal(
                f"{field} must be an absolute stored path: {text!r}", detail={"field": field}
            )
        normalized = normalize_separators(text)
        segments = [segment for segment in normalized.split("/") if segment]
        candidates: list[tuple[int, RootEntry, list[str]]] = []
        for entry in self.entries:
            root_segments = [segment for segment in entry.source_root.split("/") if segment]
            compares = (
                [segment.casefold() for segment in root_segments]
                if self.case_insensitive
                else root_segments
            )
            target = (
                [segment.casefold() for segment in segments] if self.case_insensitive else segments
            )
            if target[: len(compares)] != compares:
                continue
            remainder = segments[len(compares):]
            candidates.append((len(compares), entry, remainder))
        if not candidates:
            raise UnmappedPathRefusal(
                f"{field} {text!r} is outside every declared source root",
                detail={"field": field, "declared_roots": sorted(self.source_entries())},
            )
        candidates.sort(key=lambda item: (-item[0], item[1].root_id))
        _length, entry, remainder = candidates[0]
        return PortablePath(
            root_id=entry.root_id,
            relative_path="/".join(remainder) or ".",
            source_form="absolute",
        )

    def materialize(self, portable: PortablePath) -> str:
        """The destination absolute path for a portable reference, in the host's shape."""
        return join_root(self.entry(portable.root_id).dest_root, portable.relative_path)

    def remap(self, value: str, *, field: str = "path") -> str:
        return self.materialize(self.match_source(value, field=field))

    def check_row_collisions(
        self, pairs: Sequence[tuple[str, str]]
    ) -> None:
        """``pairs`` are ``(record identity, destination path)``; two identities may not share one."""
        _reject_collisions(
            ((identity, identity, destination) for identity, destination in pairs),
            case_insensitive=self.case_insensitive,
            kind="record",
        )


def build_root_map(
    source_roots: Mapping[str, str],
    dest_roots: Mapping[str, str],
    *,
    case_insensitive: bool | None = None,
) -> RootMap:
    return RootMap.build(source_roots, dest_roots, case_insensitive=case_insensitive)


def to_portable(
    value: str, root_map: RootMap, *, field: str = "path"
) -> PortablePath:
    return root_map.match_source(value, field=field)


def from_portable(portable: PortablePath, root_map: RootMap) -> str:
    return root_map.materialize(portable)


def join_root(root: str, relative: str = "") -> str:
    """Lexical join of a normalized absolute root and a ``/``-separated relative path.

    Roots stay exactly as normalized (forward slashes), so a remapped value re-reads
    through :func:`normalize_separators` on either host and the round trip is a fixpoint.
    """
    body = _collapse_slashes(normalize_separators(relative or ""))
    if body.startswith("/") or _WINDOWS_STREAM_RE.match(body):
        raise MigrationError(f"cannot join an absolute remainder onto {root!r}: {relative!r}")
    normalized = normalize_root(root)
    if not body or body == ".":
        return normalized
    if normalized == "/":
        return "/" + body
    return normalized + "/" + body


def _reject_collisions(
    items: Iterable[tuple[str, str, str]],
    *,
    case_insensitive: bool,
    kind: str,
) -> None:
    seen: dict[str, list[tuple[str, str]]] = {}
    for identity, label, destination in items:
        key = fold_path(destination, case_insensitive=case_insensitive)
        seen.setdefault(key, []).append((identity, label))
    for key, holders in sorted(seen.items()):
        if len(holders) < 2:
            continue
        distinct = sorted({identity for identity, _label in holders})
        if len(distinct) < 2:
            continue
        names = ", ".join(f"{identity}->{destination}" for identity, destination in holders)
        raise RootRemapCollisionRefusal(
            f"root remap would collapse {len(holders)} distinct {kind} identities onto one "
            f"destination {key!r} on a "
            f"{'case-insensitive' if case_insensitive else 'case-exact'} host: {names}; "
            "remap refused so no record identity is lost (§13 preserve IDs)",
            detail={
                "collision_key": key,
                "identities": distinct,
                "holders": [{"identity": i, "destination": d} for i, d in holders],
                "case_insensitive": case_insensitive,
            },
        )
