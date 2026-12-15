"""Passive command manifests — HZ-046 (Command RAG, "passive manifests first").

``docs/portfolio/LINUX_SPEC.md`` ("Command RAG and terminal assistance") requires
passive manifests/docs *first* and treats an arbitrary ``--help`` invocation as not
guaranteed harmless.  This module therefore holds only what is already captured:

* a :class:`CommandManifest` is built from ``-h``/``--help`` text handed in as a
  :class:`HelpCapture` that already sits in the manifest record;
* building a manifest **cannot execute a probe** — there is no runner parameter, no
  callable parameter and no ``subprocess`` import in this file (asserted by
  ``tests/hz/test_command_rag.py``);
* ``version`` is never accepted from the caller.  It is parsed out of the captured
  help text by a deterministic parser that refuses to guess: an unobserved version
  stays ``""`` with ``version_state="NOT_OBSERVED"``, and two different observed
  versions become ``CONFLICTING`` rather than a chosen one (§8: a model may restate a
  value, never invent one).

The record shape is ``(name, version, exe_path, source, observed_at, digest)`` plus the
captures the digest binds.  ``digest`` is :func:`li.hz.values.canonical_digest` over the
whole record, so a changed capture moves the digest and a stale manifest is detectable.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Mapping

from li.hz.values import BusinessValueError, canonical_digest, parse_iso8601_utc

MANIFEST_SCHEMA_VERSION = 1

#: The only help surfaces this lane treats as passive captures.
HELP_FLAGS: tuple[str, ...] = ("-h", "--help")

#: A manifest may not carry an unbounded paste of terminal output.
HELP_TEXT_CAP = 65_536
HELP_CAPTURE_CAP = 8

#: ``source`` says where the *capture* came from.  These are the passive origins; an
#: origin that claims execution is rejected so a probe result cannot be laundered into
#: a passive manifest.
PASSIVE_SOURCE_PREFIXES: tuple[str, ...] = (
    "captured:",
    "declared:",
    "package:",
    "image:",
    "fixture:",
)
_EXECUTION_SOURCE_TOKENS: tuple[str, ...] = ("probe", "exec", "run", "eval", "subprocess")

VERSION_OBSERVED = "OBSERVED"
VERSION_NOT_OBSERVED = "NOT_OBSERVED"
VERSION_CONFLICTING = "CONFLICTING"
VERSION_STATES: frozenset[str] = frozenset(
    {VERSION_OBSERVED, VERSION_NOT_OBSERVED, VERSION_CONFLICTING}
)

#: Only the head of the help text is scanned; the tail is full of unrelated numbers.
_VERSION_SCAN_LINES = 5
_VERSION_BODY = r"\d+\.\d+(?:\.\d+){0,2}[0-9A-Za-z._+-]*"
_VERSION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:\bversion\b|\bver\.|\brelease\b)[\s:=]+v?(" + _VERSION_BODY + ")", re.I),
    re.compile(r"\([^()]*\)\s+v?(" + _VERSION_BODY + ")"),
    re.compile(r"^[^\s]+\s+v?(" + _VERSION_BODY + ")"),
)

_NAME_MAX = 128
_PATH_MAX = 512
_SOURCE_MAX = 200
_ABS_PATH_RE = re.compile(r"^(?:/[^\s]+|[A-Za-z]:[\\/][^\s]+)$")


class PassiveManifestError(ValueError):
    """A manifest record that would overstate what this lane actually observed."""


@dataclass(frozen=True)
class HelpCapture:
    """``-h``/``--help`` text that was captured *earlier* and is only being filed here."""

    flag: str
    text: str
    captured_at: str

    def __post_init__(self) -> None:
        if self.flag not in HELP_FLAGS:
            raise PassiveManifestError(f"flag must be one of {HELP_FLAGS}")
        if not isinstance(self.text, str) or not self.text.strip():
            raise PassiveManifestError("help text is required; an empty capture is no evidence")
        if len(self.text) > HELP_TEXT_CAP:
            raise PassiveManifestError(f"help text exceeds the {HELP_TEXT_CAP} byte-record cap")
        try:
            parse_iso8601_utc(self.captured_at)
        except BusinessValueError as exc:
            raise PassiveManifestError(f"captured_at: {exc}") from exc

    @property
    def byte_size(self) -> int:
        return len(self.text.encode("utf-8"))

    def to_public_dict(self) -> dict[str, object]:
        return {"flag": self.flag, "captured_at": self.captured_at, "byte_size": self.byte_size}


def parse_version(captures: Iterable[HelpCapture]) -> tuple[str, str]:
    """Return ``(version, version_state)`` read only from text already on the record."""
    candidates: list[str] = []
    for capture in captures:
        lines = [line.strip() for line in capture.text.splitlines() if line.strip()]
        for line in lines[:_VERSION_SCAN_LINES]:
            for pattern in _VERSION_PATTERNS:
                match = pattern.search(line)
                if match is None:
                    continue
                value = match.group(1).rstrip(".-_+")
                if value and value not in candidates:
                    candidates.append(value)
                break  # first matching pattern per line wins; no pattern shopping
        if candidates:
            break  # the first capture that speaks is the authority; no cherry-picking
    if not candidates:
        return "", VERSION_NOT_OBSERVED
    if len(candidates) > 1:
        return "", VERSION_CONFLICTING
    return candidates[0], VERSION_OBSERVED


@dataclass(frozen=True)
class CommandManifest:
    """One passive manifest row.  Frozen, content-addressed, execution-free."""

    schema_version: int
    name: str
    exe_path: str
    source: str
    observed_at: str
    version: str
    version_state: str
    help_captures: tuple[HelpCapture, ...] = ()
    extra: Mapping[str, str] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        if self.schema_version != MANIFEST_SCHEMA_VERSION:
            raise PassiveManifestError(f"schema_version must be {MANIFEST_SCHEMA_VERSION}")
        _require_name(self.name)
        _require_exe_path(self.exe_path)
        _require_source(self.source)
        try:
            observed = parse_iso8601_utc(self.observed_at)
        except BusinessValueError as exc:
            raise PassiveManifestError(f"observed_at: {exc}") from exc
        if not isinstance(self.help_captures, tuple) or not self.help_captures:
            raise PassiveManifestError("a manifest needs at least one captured help text")
        if len(self.help_captures) > HELP_CAPTURE_CAP:
            raise PassiveManifestError(f"at most {HELP_CAPTURE_CAP} captures per manifest")
        newest = max(_moment(c.captured_at) for c in self.help_captures)
        if observed < newest:
            raise PassiveManifestError(
                "observed_at precedes a capture timestamp; a record cannot be older than its evidence"
            )
        if self.version_state not in VERSION_STATES:
            raise PassiveManifestError(f"version_state must be one of {sorted(VERSION_STATES)}")
        if self.version_state == VERSION_OBSERVED and not self.version:
            raise PassiveManifestError("OBSERVED requires a non-empty version")
        if self.version_state != VERSION_OBSERVED and self.version:
            raise PassiveManifestError(
                f"{self.version_state} must not carry a version; that would invent one"
            )
        if not isinstance(self.extra, dict):
            raise PassiveManifestError("extra must be a mapping")

    @property
    def version_observed(self) -> bool:
        return self.version_state == VERSION_OBSERVED

    @property
    def byte_size(self) -> int:
        return sum(c.byte_size for c in self.help_captures)

    def payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "name": self.name,
            "exe_path": self.exe_path,
            "source": self.source,
            "observed_at": self.observed_at,
            "version": self.version,
            "version_state": self.version_state,
            "help_captures": [
                {"flag": c.flag, "text": c.text, "captured_at": c.captured_at}
                for c in self.help_captures
            ],
        }

    @property
    def digest(self) -> str:
        return canonical_digest(self.payload())

    def excerpt(self, lines: int = 3) -> str:
        """Bounded operator copy; automation must use :meth:`to_public_dict`."""
        text = self.help_captures[0].text
        kept = [line for line in text.splitlines() if line.strip()][: max(1, lines)]
        return " | ".join(kept)[:400]

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "name": self.name,
            "exe_path": self.exe_path,
            "source": self.source,
            "observed_at": self.observed_at,
            "version": self.version,
            "version_state": self.version_state,
            "digest": self.digest,
            "captures": [c.to_public_dict() for c in self.help_captures],
        }


def _moment(value: str):
    try:
        return parse_iso8601_utc(value)
    except BusinessValueError as exc:
        raise PassiveManifestError(str(exc)) from exc


def _require_name(name: object) -> None:
    if not isinstance(name, str) or not name or len(name) > _NAME_MAX:
        raise PassiveManifestError(f"name must be a non-empty str of at most {_NAME_MAX} chars")
    if "\x00" in name or "\n" in name or "\r" in name:
        raise PassiveManifestError("name must not contain a NUL or newline")
    if "/" in name or "\\" in name:
        raise PassiveManifestError("name is a command name, not a path; use exe_path")


def _require_exe_path(exe_path: object) -> None:
    if not isinstance(exe_path, str) or not exe_path or len(exe_path) > _PATH_MAX:
        raise PassiveManifestError("exe_path is required")
    if not _ABS_PATH_RE.match(exe_path):
        raise PassiveManifestError(
            "exe_path must be an absolute path with no whitespace; a bare name is not evidence"
        )


def _require_source(source: object) -> None:
    if not isinstance(source, str) or not source.strip() or len(source) > _SOURCE_MAX:
        raise PassiveManifestError(f"source must be a non-empty str of at most {_SOURCE_MAX} chars")
    lowered = source.strip().lower()
    for token in _EXECUTION_SOURCE_TOKENS:
        if token in lowered:
            raise PassiveManifestError(
                f"source {source!r} claims execution; manifests are passive (HZ-046)"
            )
    if not lowered.startswith(PASSIVE_SOURCE_PREFIXES):
        raise PassiveManifestError(
            "source must name a passive origin, one of " + ", ".join(PASSIVE_SOURCE_PREFIXES)
        )


def build_manifest(
    *,
    name: str,
    exe_path: str,
    source: str,
    observed_at: str,
    help_captures: Iterable[HelpCapture],
    extra: Mapping[str, str] | None = None,
    schema_version: int = MANIFEST_SCHEMA_VERSION,
) -> CommandManifest:
    """File already-captured help text as a manifest.

    Deliberately: no runner, no command, no shell, no ``version`` argument.  The only
    way a version enters a manifest is by being parsed out of the text that is already
    on the record.
    """
    captures = tuple(help_captures)
    if not captures:
        raise PassiveManifestError("no captures supplied; nothing was passively observed")
    version, version_state = parse_version(captures)
    return CommandManifest(
        schema_version=schema_version,
        name=name,
        exe_path=exe_path,
        source=source,
        observed_at=observed_at,
        version=version,
        version_state=version_state,
        help_captures=captures,
        extra=dict(extra or {}),
    )


def digest_matches(manifest: CommandManifest, expected_digest: str) -> bool:
    """Whether the record still is the record that was filed."""
    if not isinstance(expected_digest, str) or not expected_digest:
        return False
    return canonical_digest(manifest.payload()) == expected_digest


def manifests_by_name(manifests: Iterable[CommandManifest]) -> dict[str, CommandManifest]:
    """Index manifests by command name, rejecting a duplicate identity silently."""
    indexed: dict[str, CommandManifest] = {}
    for manifest in manifests:
        if not isinstance(manifest, CommandManifest):
            raise PassiveManifestError("expected CommandManifest")
        if manifest.name in indexed:
            raise PassiveManifestError(f"duplicate manifest for {manifest.name!r}")
        indexed[manifest.name] = manifest
    return indexed
