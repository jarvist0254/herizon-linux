"""The HZ-071 privacy release pass — destinations, egress authority, diagnostics, export.

``docs/portfolio/ARCHITECTURE.md`` ("Authority, data and trust") carries the sentence this
module is the executable form of:

    Diagnostics redact secrets and message bodies by default; export has a preview and
    user-selected scope.

and the estate invariant underneath it: **no business text, file content, code content or
credential leaves the box without recorded authorization.**

Four checks, each with the verdict it is allowed to render:

* :func:`enumerate_destinations` — every outbound network destination literal in ``li/``
  and ``server/``, classified loopback / site-local / external / runtime-resolved /
  non-network.  Classification is not decoration.  The literal
  ``http://schemas.openxmlformats.org/wordprocessingml/2006/main`` in
  :mod:`li.file_operations` is an XML namespace that is never fetched, and a scanner that
  books it as an external destination is wrong about the tree it just "audited".
* :func:`check_egress` — an external or site-local destination with no allowlist entry
  carrying a reason is a finding, and an allowlist entry that permits a payload class the
  invariant protects is *also* a finding: authorizing a disclosure does not make it
  invisible, it gives it a name.
* :func:`refusal_then_egress_findings` / :func:`refusal_then_egress_verdict` — the estate
  rule that an authorization failure must not still disclose data.  Inside one function
  body that is decidable and is decided.  Across function boundaries this pass cannot
  prove it, so :func:`refusal_then_egress_verdict` returns ``NOT_CHECKED`` and there is no
  code path from it to ``AVAILABLE``.  "I did not find it" is not "it cannot happen".
* :class:`Diagnostic` and :class:`Export` — redaction by default with no bypass
  parameter, and an export that cannot produce a payload until it has previewed the exact
  bytes and received a scope a *person* selected.

Telemetry / triage / export surfaces are enumerated from live source
(:func:`surface_report`) rather than from a hand-maintained list, so a newly added sink or
``state/`` writer shows up as a surface needing a disposition instead of as an invisible
pass.

Scope boundary inside the lane, so nothing here is implemented twice:
``li/image/secretscan.py`` owns secret material in *image bytes*;
``li/windows_lane/offline.py`` owns offline *behaviour*; :mod:`li.release.claims` owns
product-claim wording.  This module owns the release pass over source and documents.

stdlib only; Python 3.10 and 3.12.  Nothing here opens a socket, resolves a name, or reads
or writes an inherited lane path (``state``, ``workspaces``, ``logs``, ``results``).
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from li.errors.redaction import RedactionPolicy, redact_text, redact_value
from li.hz.availability import AvailabilityState
from li.hz.values import canonical_digest
from li.release.lineage import DECLARED_LINEAGE, DeclaredLineage

__all__ = [
    "CLASSIFICATIONS",
    "DEFAULT_TARGETS",
    "EGRESS_ALLOWLIST",
    "Classification",
    "Destination",
    "Diagnostic",
    "EgressAuthorization",
    "Export",
    "Finding",
    "PayloadClass",
    "PrivacyReport",
    "PROTECTED_PAYLOAD_CLASSES",
    "Surface",
    "SurfaceKind",
    "UnauthorizedDestinationError",
    "check_claims",
    "check_egress",
    "destinations_in_text",
    "enumerate_destinations",
    "refusal_then_egress_findings",
    "refusal_then_egress_verdict",
    "release_pass",
    "surface_report",
]

#: The verdict this module reaches by being unable to prove a property.
NOT_CHECKED = AvailabilityState.NOT_CHECKED.value

#: ``li/`` and ``server/``, per HZ-071.  ``farm/``, ``desktop/``, ``scripts/``,
#: ``integrations/`` and ``marketing/`` are outside this pass by scope, not by oversight,
#: and :func:`release_pass` says so in its own words rather than implying coverage.
DEFAULT_TARGETS: tuple[str, ...] = ("li", "server")

_OUTSIDE_PASS_SCOPE: tuple[str, ...] = (
    "farm",
    "desktop",
    "scripts",
    "integrations",
    "runtime",
    "marketing",
    "tests",
)

_SKIPPED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".idea",
        ".pytest_cache",
        ".venv",
        ".venv-ui",
        "__pycache__",
        "node_modules",
        "vendor",
        "dist",
        "build",
    }
)
#: Inherited lane paths: never read, never written, by this module or its tests.
PROTECTED_SEGMENTS: frozenset[str] = frozenset({"state", "workspaces", "logs", "results"})

_SOURCE_SUFFIXES: frozenset[str] = frozenset({".py", ".ts", ".tsx", ".js", ".mjs", ".html"})

_URL_RE = re.compile(r"""https?://[^\s"'<>()\[\]{},;]+""", re.IGNORECASE)
#: ``f"http://{power.host()}:11434/api/chat"`` — a destination whose host is not a literal.
_INTERPOLATED_RE = re.compile(
    r"""https?://\{[^{}]*\}(?::(?P<port>\d{1,5}))?(?:/[^\s"'<>{}]*)?""", re.IGNORECASE
)
#: ``("1.1.1.1", 443)`` — a host beside a port, with no scheme in sight.
_HOST_PORT_TUPLE_RE = re.compile(
    r"""["'](?P<host>[A-Za-z0-9._\-\[\]:]{1,120})["']\s*,\s*(?P<port>\d{1,5})\b"""
)
#: ``"127.0.0.1:8077"`` — a quoted authority.
_QUOTED_AUTHORITY_RE = re.compile(
    r"""["'](?P<host>\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._\-]{1,120}):(?P<port>\d{1,5})["']"""
)
_DOT_QUAD_RE = re.compile(r"^(?P<a>\d{1,3})\.(?P<b>\d{1,3})\.(?P<c>\d{1,3})\.(?P<d>\d{1,3})$")
_DEFAULT_PORTS: Mapping[str, int] = {"http": 80, "https": 443}

_LOOPBACK_HOSTS: frozenset[str] = frozenset(
    {"localhost", "ip6-localhost", "ip6-loopback", "wsl$", "wsl.localhost", "wslhost"}
)

#: Namespace and schema identifiers that look like URLs and are never fetched.
_NON_NETWORK_HOST_RE = re.compile(
    r"^(?:schemas?|ns)\.|^(?:www\.)?(?:w3|openxmlformats|purl|prism|rdfs|"
    r"hibernate|javafx|springframework|oasis-open|dublincore)\.",
    re.IGNORECASE,
)


class Classification(str, Enum):
    """How far a literal's destination is from this machine.

    ``RUNTIME_RESOLVED`` is the honest label for ``f"http://{host()}:11434"``: the port is
    a literal and the host is whatever ``ip route show default`` answers at run time.  It
    is not a violation and it is not a pass, which is exactly why it is its own class.
    """

    NON_NETWORK = "NON_NETWORK"
    LOOPBACK = "LOOPBACK"
    SITE_LOCAL = "SITE_LOCAL"
    EXTERNAL = "EXTERNAL"
    RUNTIME_RESOLVED = "RUNTIME_RESOLVED"
    UNKNOWN = "UNKNOWN"


CLASSIFICATIONS: frozenset[str] = frozenset(item.value for item in Classification)

#: Classes that may only be reached under a recorded authorization.
_CONTROLLED_CLASSES: frozenset[str] = frozenset(
    {Classification.EXTERNAL.value, Classification.SITE_LOCAL.value}
)


@dataclass(frozen=True)
class Destination:
    """One outbound network destination literal, with where it was found."""

    literal: str
    classification: Classification
    path: str
    line: int
    host: str | None = None
    port: int | None = None
    scheme: str | None = None
    note: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.classification, Classification):
            raise ValueError("classification must be a Classification")
        if self.line < 1:
            raise ValueError("line is 1-based")
        if not isinstance(self.path, str) or not self.path:
            raise ValueError("a destination must name the file it was found in")
        if self.classification in (
            Classification.EXTERNAL,
            Classification.SITE_LOCAL,
        ) and self.host is None:
            raise ValueError("a controlled destination must name its host")

    @property
    def key(self) -> str:
        """The allowlist key: host plus port, never the whole literal."""
        host = self.host or "«unknown»"
        return f"{host}:{self.port}" if self.port else host

    @property
    def controlled(self) -> bool:
        return self.classification.value in _CONTROLLED_CLASSES

    @property
    def location(self) -> str:
        return f"{self.path}:{self.line}"

    def to_dict(self) -> dict[str, object]:
        return {
            "literal": self.literal,
            "key": self.key,
            "class": self.classification.value,
            "host": self.host,
            "port": self.port,
            "scheme": self.scheme,
            "location": self.location,
            "controlled": self.controlled,
            "note": self.note,
        }


class PayloadClass(str, Enum):
    """What may cross the boundary under an authorization."""

    NOTHING = "NOTHING"
    TRANSPORT_METADATA = "TRANSPORT_METADATA"
    PACKAGE_METADATA = "PACKAGE_METADATA"
    OPERATOR_QUERY = "OPERATOR_QUERY"
    BUSINESS_TEXT = "BUSINESS_TEXT"
    FILE_CONTENT = "FILE_CONTENT"
    CODE_CONTENT = "CODE_CONTENT"
    CREDENTIAL = "CREDENTIAL"
    MODEL_WEIGHTS = "MODEL_WEIGHTS"


#: The classes the invariant protects.  An authorization naming one of these is reported as
#: ``protected_class_authorized`` so the lane root confirms it, rather than being accepted
#: silently because somebody wrote it down.
PROTECTED_PAYLOAD_CLASSES: frozenset[PayloadClass] = frozenset(
    {
        PayloadClass.BUSINESS_TEXT,
        PayloadClass.FILE_CONTENT,
        PayloadClass.CODE_CONTENT,
        PayloadClass.CREDENTIAL,
        PayloadClass.MODEL_WEIGHTS,
    }
)


@dataclass(frozen=True)
class EgressAuthorization:
    """A recorded authorization for one destination key.

    ``reason`` is required and is the point of the record: an allowlist entry with no
    reason is a hole with a name on it, not an authorization.
    """

    key: str
    reason: str
    payload_classes: frozenset[PayloadClass]
    authorized_by: str
    evidence: str
    decision: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key.strip():
            raise ValueError("a destination key is required")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError(
                f"authorization for {self.key!r} needs a reason"
            )
        if not isinstance(self.payload_classes, frozenset) or not self.payload_classes:
            raise ValueError(
                "payload_classes must be a non-empty frozenset: say what may go, and say "
                "NOTHING if nothing may"
            )
        if any(not isinstance(item, PayloadClass) for item in self.payload_classes):
            raise ValueError("payload_classes entries must be PayloadClass")
        for name in ("authorized_by", "evidence"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required: an authorization needs an owner")
        object.__setattr__(self, "key", self.key.strip())

    def to_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "reason": self.reason,
            "payload_classes": sorted(item.value for item in self.payload_classes),
            "authorized_by": self.authorized_by,
            "evidence": self.evidence,
            "decision": self.decision,
        }


def _allow(
    key: str,
    reason: str,
    payload_classes: Sequence[PayloadClass],
    evidence: str,
    decision: str = "",
) -> tuple[str, EgressAuthorization]:
    return (
        key,
        EgressAuthorization(
            key=key,
            reason=reason,
            payload_classes=frozenset(payload_classes),
            authorized_by="HZ-071 release pass (Qwen lane, release agent)",
            evidence=evidence,
            decision=decision,
        ),
    )


#: Every controlled destination currently reachable from a literal in ``li/`` or
#: ``server/``.  These four are the complete set the pass finds today: two Debian mirrors
#: declared by the image configuration, and two zero-payload reachability probes.
EGRESS_ALLOWLIST: Mapping[str, EgressAuthorization] = {
    key: value
    for key, value in (
        _allow(
            "deb.debian.org:80",
            "Debian archive mirror declared as the default image-build source. The "
            "request asks upstream for index and package bytes; no local content is "
            "carried in it",
            (PayloadClass.TRANSPORT_METADATA, PayloadClass.PACKAGE_METADATA),
            "li/image/config.py:949 (default mirror)",
            "HZ-048/HZ-049 image build inputs; base selection remains open at D08/HZ-044",
        ),
        _allow(
            "security.debian.org:443",
            "Debian security pocket declared for patch retrieval only, with no local "
            "payload in the request",
            (PayloadClass.TRANSPORT_METADATA, PayloadClass.PACKAGE_METADATA),
            "li/image/config.py:988 (mirror_security)",
            "HZ-059 security/patch ownership review",
        ),
        _allow(
            "cdimage.debian.org:443",
            "Debian release-ISO directory the disposable VM lab pins a netinst image "
            "against. The request is a directory listing and an ISO download; no local "
            "path, content or identity is carried in it",
            (PayloadClass.TRANSPORT_METADATA, PayloadClass.PACKAGE_METADATA),
            "li/image/vm/lab.py:38 (DEBIAN_13_NETINST_DIR)",
            "HZ-049 disposable VM lab; the fetch itself is injected, not performed here",
        ),
        _allow(
            "1.1.1.1:443",
            "Cloudflare reachability address used by the bounded WAN probe: a TCP SYN and "
            "nothing else. No payload, no name resolution, no user content",
            (PayloadClass.NOTHING, PayloadClass.TRANSPORT_METADATA),
            "li/research/tools.py:31 (_PROBE_HOSTS)",
            "JARVIS U16 offline continuity; probe is timeout-bounded and never implicit",
        ),
        _allow(
            "8.8.8.8:53",
            "Google resolver reachability address used by the same probe: a TCP SYN to "
            "port 53, no query bytes",
            (PayloadClass.NOTHING, PayloadClass.TRANSPORT_METADATA),
            "li/research/tools.py:32 (_PROBE_HOSTS)",
            "JARVIS U16 offline continuity; probe is timeout-bounded and never implicit",
        ),
    )
}


@dataclass(frozen=True)
class Finding:
    """One privacy-pass result: a defect, a listing, or a refusal to claim proof."""

    code: str
    state: AvailabilityState
    path: str
    line: int
    message: str
    key: str = ""
    payload_classes: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.state, AvailabilityState):
            raise ValueError("state must be an AvailabilityState")
        if self.state is AvailabilityState.AVAILABLE:
            raise ValueError(
                "a finding may not carry AVAILABLE: a clean result is the absence of a "
                "finding, and this module states its ceiling in a verdict, not in a row"
            )
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("every finding needs a stable code")
        if self.line < 1:
            raise ValueError("line is 1-based")

    @property
    def location(self) -> str:
        return f"{self.path}:{self.line}"

    @property
    def blocking(self) -> bool:
        """Only ``DENIED`` stops the pass; ``NOT_CHECKED`` refuses to certify it."""
        return self.state is AvailabilityState.DENIED

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "state": self.state.value,
            "location": self.location,
            "message": self.message,
            "key": self.key,
            "payload_classes": list(self.payload_classes),
            "evidence": list(self.evidence),
            "blocking": self.blocking,
        }


def _host_class(host: str) -> Classification:
    lowered = host.strip("[]").casefold().rstrip(".")
    if not lowered:
        return Classification.UNKNOWN
    if lowered in _LOOPBACK_HOSTS or lowered in {"::1", "0.0.0.0", "::"}:
        return Classification.LOOPBACK
    if lowered.startswith("127."):
        return Classification.LOOPBACK
    quad = _DOT_QUAD_RE.match(lowered)
    if quad:
        octets = [int(group) for group in quad.groupdict().values()]
        if any(part > 255 for part in octets):
            return Classification.UNKNOWN
        if octets[0] == 127:
            return Classification.LOOPBACK
        if (
            octets[0] == 10
            or (octets[0] == 172 and 16 <= octets[1] <= 31)
            or (octets[0] == 192 and octets[1] == 168)
        ):
            return Classification.SITE_LOCAL
        return Classification.EXTERNAL
    if _NON_NETWORK_HOST_RE.match(lowered):
        return Classification.NON_NETWORK
    if lowered.endswith((".local", ".localhost", ".wsl")):
        return Classification.LOOPBACK
    if lowered.endswith((".invalid", ".test", ".example", ".localdomain")) or lowered in {
        "example.com",
        "example.org",
        "example.net",
    }:
        # Reserved for documentation and fixtures.  A "destination" using one is a seeded
        # string, and the pass says so rather than allowing it or calling it real.
        return Classification.UNKNOWN
    if ":" in lowered or re.match(r"^[0-9a-f]{2,}", lowered):
        # A bare IPv6 literal or hex token: not classable as a host here.
        return Classification.UNKNOWN if ":" in lowered else Classification.EXTERNAL
    return Classification.EXTERNAL


def _line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


#: A scheme-less ``host, port`` pair is only booked as a destination when its last label is
#: a public suffix this pass recognises, or it is an address literal.  ``requester.kind, 32``
#: is a validation message shaped like a host, and a pass that reports it as an exit is a
#: pass whose next finding gets ignored.  This is a known limit, not a clean answer: a host
#: on an unlisted suffix is under-reported, which is why the invariant is also carried by
#: the payload-class allowlist and by :func:`surface_report`, and why the pass verdict can
#: never be AVAILABLE.
_KNOWN_PUBLIC_SUFFIXES: frozenset[str] = frozenset(
    {
        "ai", "app", "archive", "cloud", "co", "com", "dev", "edu", "eu", "gov", "id",
        "in", "info", "int", "io", "me", "mil", "net", "org", "sh", "tech", "us", "xyz",
    }
)


def _hostish_token(token: str) -> bool:
    """Is this token a host rather than a dotted attribute name? (scheme-less literals)"""
    cleaned = token.strip().strip("[]").casefold()
    if not cleaned or "{" in cleaned:
        return False
    if _DOT_QUAD_RE.match(cleaned) or cleaned in _LOOPBACK_HOSTS:
        return True
    if cleaned.startswith("[") and ":" in cleaned:
        return True
    if cleaned.endswith((".invalid", ".test", ".example", ".localhost", ".local")):
        return True
    last = cleaned.rpartition(".")[2]
    return "." in cleaned and last in _KNOWN_PUBLIC_SUFFIXES


def _destination_from_url(literal: str, relpath: str, lineno: int) -> Destination | None:
    if "{" in literal:
        port_match = re.search(r"""\}:(?P<port>\d{1,5})""", literal)
        return Destination(
            literal=literal,
            classification=Classification.RUNTIME_RESOLVED,
            path=relpath,
            line=lineno,
            host=None,
            port=int(port_match.group("port")) if port_match else None,
            scheme=literal.split("://", 1)[0].casefold(),
            note=(
                "host is computed at run time; this pass cannot prove the value is "
                "loopback, so it may not assert that no bytes leave the box either"
            ),
        )
    authority = re.split(r"://", literal, maxsplit=1)[-1].split("/", 1)[0]
    if not authority:
        return None
    port: int | None = None
    host = authority
    if authority.startswith("["):
        match = re.match(r"^\[(?P<host>[^\]]+)\](?::(?P<port>\d{1,5}))?", authority)
        if not match:
            return None
        host = match.group("host")
        if match.group("port"):
            port = int(match.group("port"))
    elif ":" in authority:
        head, _, tail = authority.rpartition(":")
        host = head
        port = int(tail) if tail.isdigit() else None
    host = host.rstrip(".")
    if not host:
        return None
    scheme = literal.split("://", 1)[0].casefold()
    note = ""
    if literal.endswith(":"):
        # ``f"http://127.0.0.1:{GATEWAY_PORT}/v1"``: the URL pattern stops at the brace, so
        # the port is decided at run time.  Booking it as ``:80`` would invent a destination
        # nobody wrote down; the host stays literal and the port is named as unknown.
        port = None
        note = "port resolved at run time"
    elif port is None:
        port = _DEFAULT_PORTS.get(scheme)
    return Destination(
        literal=literal,
        classification=_host_class(host),
        path=relpath,
        line=lineno,
        host=host,
        port=port,
        scheme=scheme,
        note=note,
    )


def destinations_in_text(text: str, relpath: str) -> tuple[Destination, ...]:
    """Every destination literal in one file's text, in document order, de-duplicated.

    Public because a negative control should be able to seed a string and assert it is
    found without needing a filesystem.
    """
    rows: list[Destination] = []
    seen: set[tuple[str, int, str]] = set()

    def _add(row: Destination | None, marker: str) -> None:
        if row is None:
            return
        key = (row.key, row.line)
        if key in seen:
            return
        seen.add(key)
        rows.append(row)

    # Interpolated hosts first: the plain URL pattern cannot see through ``{...}``, and a
    # scanner that silently dropped them would report "no external destination" for a file
    # whose host is decided at run time.
    for match in _INTERPOLATED_RE.finditer(text):
        _add(_destination_from_url(match.group(0), relpath, _line_number(text, match.start())), "url")
    masked = _INTERPOLATED_RE.sub(lambda m: " " * len(m.group(0)), text)
    for match in _URL_RE.finditer(masked):
        literal = match.group(0).rstrip(".,)]}'\"")
        _add(_destination_from_url(literal, relpath, _line_number(text, match.start())), "url")
    for pattern, marker in ((_HOST_PORT_TUPLE_RE, "host_port"), (_QUOTED_AUTHORITY_RE, "authority")):
        for match in pattern.finditer(masked):
            host = match.group("host")
            if not _hostish_token(host):
                continue
            _add(
                Destination(
                    literal=match.group(0),
                    classification=_host_class(host),
                    path=relpath,
                    line=_line_number(text, match.start()),
                    host=host.strip("[]"),
                    port=int(match.group("port")),
                    note=marker + " literal",
                ),
                marker,
            )
    return tuple(rows)


def _protected_path(path: Path, base: Path) -> bool:
    try:
        parts = {part.casefold() for part in path.relative_to(base).parts}
    except ValueError:
        parts = {part.casefold() for part in path.parts}
    return bool(parts & PROTECTED_SEGMENTS)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def enumerate_destinations(
    root: object, targets: Sequence[str] = DEFAULT_TARGETS
) -> tuple[tuple[Destination, ...], tuple[str, ...]]:
    """All destination literals under ``targets``, plus the paths that could not be read.

    Unreadable files come back as an explicit list and turn the verdict into
    ``NOT_CHECKED``: a clean audit of a half-read tree is not a clean audit.
    """
    base = Path(root)
    rows: list[Destination] = []
    unreadable: list[str] = []
    for target in targets:
        start = base / target
        if not start.exists():
            unreadable.append(f"{target}«missing»")
            continue
        for path in sorted(start.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            if _protected_path(path, base):
                continue
            if path.suffix.lower() not in _SOURCE_SUFFIXES:
                continue
            if _SKIPPED_DIRS & {part.casefold() for part in path.parts}:
                continue
            try:
                relpath = path.relative_to(base).as_posix()
            except ValueError:
                relpath = path.as_posix()
            text = _read(path)
            if text is None:
                unreadable.append(relpath)
                continue
            rows.extend(destinations_in_text(text, relpath))
    return tuple(rows), tuple(sorted(set(unreadable)))


def check_egress(
    destinations: Iterable[Destination],
    allowlist: Mapping[str, EgressAuthorization] | None = None,
    *,
    lineage: DeclaredLineage | None = DECLARED_LINEAGE,
) -> tuple[Finding, ...]:
    """Every controlled destination must appear in the allowlist with a reason.

    Loopback and non-network literals are neither blocked nor listed as exits: they are
    not exits, and booking them as findings is how a 200-row report stops being read and
    the one real row inside it stops being seen.
    """
    allow = EGRESS_ALLOWLIST if allowlist is None else allowlist
    findings: list[Finding] = []
    for row in destinations:
        if row.classification is Classification.NON_NETWORK:
            findings.append(
                Finding(
                    code="HZ_PRIVACY_NAMESPACE_LISTED",
                    state=AvailabilityState.NOT_CHECKED,
                    path=row.path,
                    line=row.line,
                    message=(
                        f"{row.literal!r} looks like a destination and is not one (an XML/"
                        "identifier namespace that is never fetched); listed, not blocked"
                    ),
                    key=row.key,
                )
            )
            continue
        if row.classification is Classification.RUNTIME_RESOLVED:
            findings.append(
                Finding(
                    code="HZ_PRIVACY_DESTINATION_NOT_PROVABLE",
                    state=AvailabilityState.NOT_CHECKED,
                    path=row.path,
                    line=row.line,
                    message=(
                        f"{row.literal!r} resolves its host at run time: this pass may not "
                        "call it loopback, and may not call it an exit"
                    ),
                    key=row.key,
                    evidence=(row.location,),
                )
            )
            continue
        if row.classification is Classification.UNKNOWN:
            findings.append(
                Finding(
                    code="HZ_PRIVACY_DESTINATION_UNKNOWN",
                    state=AvailabilityState.NEEDS_SELECTION,
                    path=row.path,
                    line=row.line,
                    message=(
                        f"{row.key} cannot be classified (reserved or malformed host); it "
                        "is neither allowed nor called loopback"
                    ),
                    key=row.key,
                )
            )
            continue
        if not row.controlled:
            continue
        authorization = allow.get(row.key)
        if authorization is None:
            findings.append(
                Finding(
                    code="HZ_PRIVACY_UNAUTHORIZED_DESTINATION",
                    state=AvailabilityState.DENIED,
                    path=row.path,
                    line=row.line,
                    message=(
                        f"{row.classification.value} destination {row.key} has no entry in "
                        "EGRESS_ALLOWLIST: nothing may send business text, file content, "
                        "code content or credentials there without a recorded reason"
                    ),
                    key=row.key,
                    evidence=(row.location,),
                )
            )
            continue
        protected = sorted(
            item.value for item in authorization.payload_classes & PROTECTED_PAYLOAD_CLASSES
        )
        if protected:
            findings.append(
                Finding(
                    code="HZ_PRIVACY_PROTECTED_CLASS_AUTHORIZED",
                    state=AvailabilityState.DEGRADED,
                    path=row.path,
                    line=row.line,
                    message=(
                        f"{row.key} is authorized for {protected}: a named exception needs "
                        "confirmation, not acceptance because it is written down"
                    ),
                    key=row.key,
                    payload_classes=tuple(protected),
                    evidence=(authorization.evidence,),
                )
            )
        if lineage is None and authorization.decision:
            findings.append(
                Finding(
                    code="HZ_PRIVACY_LINEAGE_UNDECLARED",
                    state=AvailabilityState.NOT_CHECKED,
                    path=row.path,
                    line=row.line,
                    message=(
                        f"the authorization for {row.key} cites {authorization.decision!r} "
                        "while no declared lineage record is resolvable to check it against"
                    ),
                    key=row.key,
                )
            )
    return tuple(findings)


# --- the authority-refusal estate rule ------------------------------------------------


#: Bare call names that mean an outbound attempt and nothing else.
_BARE_SEND_NAMES: frozenset[str] = frozenset(
    {"urlopen", "create_connection", "getaddrinfo", "fetch_page"}
)
_SEND_ATTRS: frozenset[str] = frozenset(
    {"urlopen", "create_connection", "getaddrinfo", "request", "post", "stream", "connect", "send", "fetch_page"}
)
#: A dotted path is a network call when it starts with an HTTP/socket module, or when the
#: receiver is client-shaped.  ``allow.get()`` and ``counts.get()`` are dict reads, and a
#: scanner that called them egress would report a refusal-then-egress path in every file
#: that touches a mapping — which is the fastest way to make a privacy report unreadable.
_SEND_MODULES: tuple[str, ...] = ("urllib", "httpx", "requests", "aiohttp", "socket", "http")
_CLIENT_SHAPE_RE = re.compile(r"(client|session|http|transport|adapter)$|^(?:client|session|http)$", re.IGNORECASE)
_REFUSAL_RAISE_RE = re.compile(
    r"(Denied|Denial|Refus|Unauthorized|Forbidden|Permission|Revoked|NotAllowlisted)",
    re.IGNORECASE,
)
_REFUSAL_NAMES: frozenset[str] = frozenset(
    {"CapabilityFault", "LeaseRefusalError", "MeasurementRequiredError", "ClaimRefused"}
)
_REFUSAL_TOKENS: frozenset[str] = frozenset(
    {"DENIED", "not_allowlisted", "unauthorized", "forbidden", "denied"}
)
_REFUSAL_CODE_RE = re.compile(r"^HZ_(AUTHORITY|POLICY|CAPABILITY|LEASE)_")


@dataclass(frozen=True)
class _Mark:
    line: int
    note: str


def _call_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _dotted(func: ast.expr | None) -> str:
    parts: list[str] = []
    cursor = func
    while isinstance(cursor, ast.Attribute):
        parts.append(cursor.attr)
        cursor = cursor.value
    if isinstance(cursor, ast.Name):
        parts.append(cursor.id)
    return ".".join(reversed(parts))


def _send_at(node: ast.AST) -> _Mark | None:
    """A call that can put bytes on a wire.

    Deliberately narrow.  ``get``, ``post``, ``send`` and ``request`` are ordinary method
    names on ordinary objects, so they count only on an HTTP/socket module or on a
    receiver whose name is client-shaped; ``urlopen``/``create_connection``/``getaddrinfo``
    count bare because they have no other meaning.
    """
    if not isinstance(node, ast.Call):
        return None
    dotted = _dotted(node.func)
    if not dotted:
        return None
    head, _, rest = dotted.partition(".")
    if not rest:
        return _Mark(node.lineno, dotted) if dotted in _BARE_SEND_NAMES else None
    receiver = dotted.rpartition(".")[0]
    if head in _SEND_MODULES or _CLIENT_SHAPE_RE.search(head) or _CLIENT_SHAPE_RE.search(receiver):
        if rest.rpartition(".")[2] in _SEND_ATTRS:
            return _Mark(node.lineno, dotted)
    return None


def _refusal_at(node: ast.AST) -> _Mark | None:
    """A structured *refusal of authority*, not any error.

    A capacity or value failure is out of scope: the estate rule names authorization, and
    widening "denied" to "any exception" would flag every ``raise ValueError`` in the tree
    and bury the case that matters.
    """
    if isinstance(node, ast.Raise):
        if node.exc is None:  # a bare ``raise`` re-raises; it names no authority refusal
            return None
        name = _call_name(node.exc)
        dumped = ast.dump(node.exc)[:400]
        dotted = _dotted(node.exc) if isinstance(node.exc, ast.Call) else ""
        if name in _REFUSAL_NAMES or _REFUSAL_RAISE_RE.search(name) or _REFUSAL_RAISE_RE.search(dotted):
            return _Mark(node.lineno, f"raise {name or 'refusal'}")
        if _REFUSAL_CODE_RE.search(_literal_text(node.exc) or "") or "DENIED" in dumped:
            return _Mark(node.lineno, "raise with a refusal code")
        return None
    if isinstance(node, ast.Return):
        name = _call_name(node.value)
        if name in _REFUSAL_NAMES:
            return _Mark(node.lineno, f"return {name}")
        literal = _literal_text(node.value)
        if literal in _REFUSAL_TOKENS or (literal and _REFUSAL_CODE_RE.match(literal)):
            return _Mark(node.lineno, f"return {literal}")
        if isinstance(node.value, ast.Attribute) and node.value.attr == "DENIED":
            return _Mark(node.lineno, "return AvailabilityState.DENIED")
        return None
    if isinstance(node, ast.Call):
        # A refusal *object* being built is a refusal even when the function keeps going —
        # which is precisely the shape of the defect this rule exists to catch.
        name = _call_name(node)
        if name in _REFUSAL_NAMES:
            return _Mark(node.lineno, f"construct {name}")
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        # Exact refusal tokens only.  Matching every ``HZ_*_DENIED``-shaped code string too
        # would flag the privacy module's own finding codes as "refusals", which is the
        # scanner reporting itself as the defect.
        if node.value in _REFUSAL_TOKENS:
            return _Mark(getattr(node, "lineno", 1), f"refusal token {node.value}")
    return None


def _literal_text(node: ast.AST | None) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Call):
        for arg in node.args:
            text = _literal_text(arg)
            if text:
                return text
        for keyword in node.keywords:
            text = _literal_text(keyword.value)
            if text:
                return text
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _guard_lines(node: ast.stmt | Sequence[ast.stmt]) -> set[int]:
    """Lines after which this function's control flow provably ends.

    Only a terminal statement that is the *last* statement of the body, of a branch, or of
    a handler counts.  A terminal statement inside a nested ``if``/``for``/``try`` that has
    siblings afterwards does not: claiming a guard that a sibling statement walks past is
    exactly how a refusal that still discloses gets certified clean.
    """
    if isinstance(node, ast.stmt):
        statements: Sequence[ast.stmt] = [node]
    else:
        statements = list(node)
    ends: set[int] = set()

    def _terminates(block: Sequence[ast.stmt]) -> int | None:
        block = list(block)
        if not block:
            return None
        last = block[-1]
        if isinstance(last, (ast.Return, ast.Raise)):
            return max(inner.lineno for inner in ast.walk(last) if hasattr(inner, "lineno"))
        if isinstance(last, ast.If):
            if _terminates(last.body) is not None and _terminates(last.orelse) is not None:
                return _terminates(last.body)
            return None
        if isinstance(last, ast.With) or isinstance(last, ast.AsyncWith):
            return _terminates(last.body)
        return None

    def _walk_block(block: Sequence[ast.stmt]) -> None:
        for stmt in block:
            if isinstance(stmt, (ast.Return, ast.Raise)):
                ends.add(stmt.lineno)
            if isinstance(stmt, ast.If):
                guard = _terminates(stmt.body)
                if guard is not None:
                    ends.add(guard)
                _walk_block(stmt.body)
                _walk_block(stmt.orelse)
                tail = _terminates(stmt.orelse)
                if tail is not None:
                    ends.add(tail)
            elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                _walk_block(stmt.body)
                _walk_block(stmt.orelse)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                _walk_block(stmt.body)
            elif isinstance(stmt, ast.Try):
                _walk_block(stmt.body)
                for handler in stmt.handlers:
                    _walk_block(handler.body)
                    handler_guard = _terminates(handler.body)
                    if handler_guard is not None:
                        ends.add(handler_guard)
                _walk_block(stmt.orelse)
                _walk_block(stmt.finalbody)

    first = _terminates(statements)
    if first is not None:
        ends.add(first)
    _walk_block(statements)
    return ends


def _scan_function(node: ast.FunctionDef | ast.AsyncFunctionDef, relpath: str) -> list[Finding]:
    """The decidable half of the estate rule: refusal and send inside one function."""
    refusal_marks: list[_Mark] = []
    sends: list[_Mark] = []
    for child in ast.walk(node):
        found = _refusal_at(child)
        if found is not None:
            refusal_marks.append(found)
        hit = _send_at(child)
        if hit is not None:
            sends.append(hit)
    if not refusal_marks or not sends:
        return []
    # ast.walk is breadth-first, not source-ordered: the *earliest* refusal is the one the
    # estate rule speaks about, and taking the last would hide a leak behind a later fault.
    refusal = min(refusal_marks, key=lambda mark: mark.line)
    guards = _guard_lines(node.body)
    leaked = sorted(
        (
            item
            for item in sends
            if item.line >= refusal.line
            and not any(refusal.line <= guard < item.line for guard in guards)
        ),
        key=lambda mark: mark.line,
    )
    if not leaked:
        return []
    first = leaked[0]
    return [
        Finding(
            code="HZ_PRIVACY_REFUSAL_THEN_EGRESS",
            state=AvailabilityState.DENIED,
            path=relpath,
            line=first.line,
            message=(
                f"{node.name}() refuses authority at line {refusal.line} "
                f"({refusal.note}) and still reaches {first.note}() at line {first.line}: "
                "an authorization failure must not disclose data"
            ),
            evidence=(f"{relpath}:{refusal.line}",),
        )
    ]


def refusal_then_egress_findings(
    root: object, targets: Sequence[str] = DEFAULT_TARGETS
) -> tuple[Finding, ...]:
    """Find a refusal path that still reaches an outbound call, function body by body."""
    base = Path(root)
    findings: list[Finding] = []
    for target in targets:
        start = base / target
        if not start.is_dir():
            continue
        for path in sorted(start.rglob("*.py")):
            if path.is_symlink() or _protected_path(path, base):
                continue
            if _SKIPPED_DIRS & {part.casefold() for part in path.parts}:
                continue
            text = _read(path)
            if text is None:
                continue
            try:
                tree = ast.parse(text, filename=str(path))
            except (SyntaxError, ValueError):
                continue
            try:
                relpath = path.relative_to(base).as_posix()
            except ValueError:
                relpath = path.as_posix()
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    findings.extend(_scan_function(node, relpath))
    return tuple(findings)


def refusal_then_egress_verdict(
    root: object,
    *,
    targets: Sequence[str] = DEFAULT_TARGETS,
    reachability_proofs: Sequence[str] = (),
) -> tuple[AvailabilityState, str]:
    """Whether an authority refusal can still be followed by a disclosure.

    ``DENIED`` when a function-local path exists, ``NOT_CHECKED`` otherwise.  There is no
    path to ``AVAILABLE`` from this function: the analysis is one function body at a time,
    so a refusal that returns to a *caller* which then sends is invisible to it, and a tool
    that cannot see a case must not certify it.  ``reachability_proofs`` names evidence a
    caller supplies; naming a proof does not promote the verdict, it records the claim for
    a person to check.
    """
    findings = refusal_then_egress_findings(root, targets)
    if findings:
        return (
            AvailabilityState.DENIED,
            f"{len(findings)} function-local refusal-then-egress path(s), first at "
            f"{findings[0].location}",
        )
    if reachability_proofs:
        return (
            AvailabilityState.NOT_CHECKED,
            "function-local scan found nothing, and the supplied cross-function proofs are "
            "not evidence this pass can check: " + ", ".join(reachability_proofs),
        )
    return (
        AvailabilityState.NOT_CHECKED,
        "cross-function reachability is not provable by this pass; only function bodies "
        "were analysed, so the absence of a finding is the absence of evidence",
    )


# --- diagnostics and export -----------------------------------------------------------


class Diagnostic:
    """A diagnostic record with redaction on and no way to turn it off.

    There is deliberately no ``redact=False`` parameter and no raw-text field: raw bytes
    are only ever *referenced*, never embedded.  This is the release-pass shape of the
    invariant; :mod:`li.errors.redaction` remains the single implementation of the rules,
    and this class calls it instead of restating it.
    """

    __slots__ = ("_fields", "_refs", "_policy", "_secret_count", "_rules")

    def __init__(
        self,
        fields: Mapping[str, object],
        *,
        raw_refs: Sequence[str] = (),
        policy: RedactionPolicy | None = None,
        secret_count: int = 0,
        rules: tuple[str, ...] = (),
    ) -> None:
        if not isinstance(fields, Mapping):
            raise TypeError("diagnostic fields must be a mapping")
        self._fields = dict(fields)
        self._refs = tuple(str(ref) for ref in raw_refs)
        self._policy = policy
        self._secret_count = int(secret_count)
        self._rules = tuple(rules)

    @classmethod
    def capture(
        cls,
        fields: Mapping[str, object],
        *,
        raw_refs: Sequence[str] = (),
        policy: RedactionPolicy | None = None,
    ) -> "Diagnostic":
        """Redact every value, then keep only the redacted copy.

        The count comes from the *original* strings: redacting the copy again always finds
        nothing, and a record that reports ``secret_count = 0`` because it counted its own
        output would be the most misleading shape this class could take.
        """
        if not isinstance(fields, Mapping):
            raise TypeError("diagnostic fields must be a mapping")
        redacted = redact_value(fields, policy=policy)
        count = 0
        rules: list[str] = []
        for value in fields.values():
            if isinstance(value, str) and value:
                outcome = redact_text(value, policy=policy)
                count += outcome.secret_count
                rules.extend(outcome.rules_applied)
        return cls(
            redacted,
            raw_refs=raw_refs,
            policy=policy,
            secret_count=count,
            rules=tuple(dict.fromkeys(rules)),
        )

    @property
    def fields(self) -> Mapping[str, object]:
        return dict(self._fields)

    @property
    def secret_count(self) -> int:
        return self._secret_count

    @property
    def raw_refs(self) -> tuple[str, ...]:
        return self._refs

    def to_public_dict(self) -> dict[str, object]:
        return {
            "fields": redact_value(self._fields, policy=self._policy),
            "raw_refs": list(self._refs),
            "redaction": {
                "applied": True,
                "secret_count": self._secret_count,
                "rules": list(self._rules),
                "policy": getattr(self._policy, "name", "default"),
            },
        }


class UnauthorizedDestinationError(RuntimeError):
    """An export asked to send somewhere nobody authorized, or skipped a control."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def _payload_bytes(payload: Mapping[str, object]) -> int:
    return len(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8"))


class Export:
    """A user-scoped export that must show its preview before it can carry payload.

    The state machine *is* the control: ``PREVIEW_REQUIRED -> SCOPED -> READY``.  No
    transition to ``READY`` skips a preview of the exact bytes, and no scope is chosen by
    the code.  A payload that changed after it was previewed is refused rather than sent,
    because at that point neither the copy nor the promise about it is trustworthy.
    """

    def __init__(
        self,
        items: Mapping[str, object],
        *,
        destination_key: str | None = None,
        allowlist: Mapping[str, EgressAuthorization] | None = None,
    ) -> None:
        if not isinstance(items, Mapping):
            raise TypeError("export items must be a mapping of name -> content")
        # Held by reference, not copied.  The defect this class guards against is the record
        # changing after the operator looked at it, and copying the caller's mapping would
        # freeze the very thing that has to be re-checked at :meth:`payload`.
        self._items = items
        self._destination_key = destination_key
        self._allowlist = EGRESS_ALLOWLIST if allowlist is None else allowlist
        self._scope: tuple[str, ...] = ()
        self._selected_by: str | None = None
        self._preview: Mapping[str, object] | None = None
        self._preview_digest: str | None = None
        self._state = "PREVIEW_REQUIRED"

    @property
    def state(self) -> str:
        return self._state

    @property
    def scope(self) -> tuple[str, ...]:
        return self._scope

    @property
    def selected_by(self) -> str | None:
        return self._selected_by

    @property
    def destination_key(self) -> str | None:
        return self._destination_key

    def _payload(self) -> dict[str, object]:
        # Redaction applies to exports too: "user-selected scope" is a scope control, not
        # a licence to send a credential that happened to sit inside a selected record.
        return {
            name: redact_value(self._items[name])
            for name in sorted(self._scope)
            if name in self._items
        }

    def select_scope(self, names: Iterable[str], *, selected_by: str) -> "Export":
        """Record a *person*-selected scope.  ``selected_by`` is required and not defaulted.

        Refuses an empty scope, a wildcard scope, a scope naming something that is not
        there, and a scope "selected" by the system — a select-everything convenience is
        precisely the control this class exists to remove.
        """
        chosen = tuple(dict.fromkeys(str(name) for name in names))
        if not chosen:
            raise UnauthorizedDestinationError(
                "HZ_PRIVACY_EXPORT_SCOPE_EMPTY",
                "no scope was selected; an export may not choose one on the user's behalf",
            )
        if any(name.strip().casefold() in {"*", "all", "__all__"} for name in chosen):
            raise UnauthorizedDestinationError(
                "HZ_PRIVACY_EXPORT_SCOPE_WILDCARD",
                "a wildcard scope is not a user-selected scope",
            )
        unknown = sorted(name for name in chosen if name not in self._items)
        if unknown:
            raise UnauthorizedDestinationError(
                "HZ_PRIVACY_EXPORT_SCOPE_UNKNOWN",
                "the scope names nothing exportable: " + ", ".join(unknown),
            )
        if not isinstance(selected_by, str) or not selected_by.strip():
            raise UnauthorizedDestinationError(
                "HZ_PRIVACY_EXPORT_SELECTOR_UNNAMED",
                "who selected the scope is recorded, or the selection is not attributable",
            )
        stamp = selected_by.strip().casefold()
        if stamp in {"system", "default", "automatic", "auto", "herizon", "model"}:
            raise UnauthorizedDestinationError(
                "HZ_PRIVACY_EXPORT_SELECTOR_NOT_USER",
                f"{selected_by!r} is not a person: this export needs a user's selection",
            )
        self._scope = chosen
        self._selected_by = stamp
        self._preview = None
        self._preview_digest = None
        self._state = "SCOPED"
        return self

    def authorized_destination(self) -> EgressAuthorization | None:
        if self._destination_key is None:
            return None
        return self._allowlist.get(self._destination_key)

    def preview(self) -> Mapping[str, object]:
        """What would leave, byte for byte, before anything leaves."""
        if not self._scope:
            raise UnauthorizedDestinationError(
                "HZ_PRIVACY_EXPORT_SCOPE_EMPTY",
                "no scope selected: there is nothing to preview, and this class does not "
                "invent one",
            )
        payload = self._payload()
        rendered: dict[str, object] = {
            "names": sorted(payload),
            "bytes": _payload_bytes(payload),
            "digest": canonical_digest(payload),
            "destination": self._destination_key,
            "authorized": self.authorized_destination() is not None,
        }
        self._preview = rendered
        self._preview_digest = str(rendered["digest"])
        self._state = "SCOPED"
        return dict(rendered)

    def payload(self) -> Mapping[str, object]:
        """The copy that may be handed to a writer — only once every control has run."""
        if self._preview_digest is None:
            raise UnauthorizedDestinationError(
                "HZ_PRIVACY_EXPORT_NOT_PREVIEWED",
                "an export is previewed before it produces a payload",
            )
        rebuilt = self._payload()
        if canonical_digest(rebuilt) != self._preview_digest:
            raise UnauthorizedDestinationError(
                "HZ_PRIVACY_EXPORT_CHANGED_AFTER_PREVIEW",
                "the content changed after the preview: what was shown is not what would "
                "leave, so neither can be trusted",
            )
        if self._destination_key is not None and self.authorized_destination() is None:
            raise UnauthorizedDestinationError(
                "HZ_PRIVACY_UNAUTHORIZED_DESTINATION",
                f"{self._destination_key} has no recorded authorization; refusing to build "
                "a payload for a destination nobody allowed",
            )
        self._state = "READY"
        return rebuilt

    def to_dict(self) -> dict[str, object]:
        return {
            "state": self._state,
            "scope": list(self._scope),
            "selected_by": self._selected_by,
            "preview": dict(self._preview) if self._preview else None,
            "destination": self._destination_key,
            "authorized": self.authorized_destination() is not None,
        }


# --- claim-level privacy rules --------------------------------------------------------

_PRIVACY_CLAIM_RE = re.compile(
    r"""\b(?:
        (?:100\s*%|fully|entirely|completely|purely)\s+(?:local|private|offline|on-?device)
      | (?:never|doesn'?t|does\s+n'?t|cannot)\s+(?:leave|exit|transmit|send|upload|phone\s+home)
      | no\s+data\s+(?:ever\s+)?(?:leaves|is\s+sent|is\s+transmitted)
      | (?:zero|no)\s+(?:telemetry|tracking|analytics|phone[-\s]home)
      | nothing\s+(?:ever\s+)?(?:leaves|is\s+sent|goes\s+out)
      | air[-\s]?gapped
      | (?:cannot|can'?t)\s+be\s+read\s+by\s+(?:anyone|third\s+parties)
      | (?:private|secure)\s+by\s+default
    )""",
    re.VERBOSE | re.IGNORECASE,
)
_NEGATED_RE = re.compile(
    r"""\b(?:do\s+not|don'?t|does\s+n'?t|cannot|never\s+claim|not\s+a\s+claim|unapproved|
        unsupported|risk|avoid|must\s+not|false|misleading|according\s+to|vendor\s+claims|
        marketing|oversold|forbid|prohibit)\b""",
    re.VERBOSE | re.IGNORECASE,
)
_LOCAL_EVIDENCE_RE = re.compile(
    r"(no_network|offline|network_hard_disabled|NOT_CHECKED|test_|tmp_path|egress|allowlist|privacy\.py)",
    re.IGNORECASE,
)


def check_claims(
    text: str,
    *,
    path: str = "<text>",
    local_processing_evidence: Sequence[str] = (),
) -> tuple[Finding, ...]:
    """Privacy copy is held to the same evidence discipline as capability copy.

    ``local-only``, ``never leaves the machine``, ``air-gapped`` and ``no telemetry`` are
    claims about the destination inventory, so each must arrive with an evidence ref naming
    the check that established it.  Quoted, negated or attributed usage is listed and not
    marked — a document that forbids the sentence must not trip the gate that forbids it.
    Missing evidence yields ``NOT_CHECKED``, not ``DENIED``: unproven is not disproven.
    """
    if not isinstance(text, str):
        raise TypeError("check_claims() takes the text to scan; pass str")
    findings: list[Finding] = []
    for match in _PRIVACY_CLAIM_RE.finditer(text):
        phrase = match.group(0).strip()
        line = _line_number(text, match.start())
        window = text[max(0, match.start() - 160) : min(len(text), match.end() + 160)]
        if _NEGATED_RE.search(window):
            findings.append(
                Finding(
                    code="HZ_PRIVACY_CLAIM_LISTED",
                    state=AvailabilityState.NOT_CHECKED,
                    path=path,
                    line=line,
                    message=(
                        f"{phrase!r} sits in a negated, quoted or attributed sentence; "
                        "listed and not marked"
                    ),
                )
            )
            continue
        refs = [
            ref
            for ref in local_processing_evidence
            if isinstance(ref, str) and _LOCAL_EVIDENCE_RE.search(ref)
        ]
        if not refs:
            findings.append(
                Finding(
                    code="HZ_PRIVACY_CLAIM_UNEVIDENCED",
                    state=AvailabilityState.NOT_CHECKED,
                    path=path,
                    line=line,
                    message=(
                        f"{phrase!r} is a privacy claim with no local-processing evidence "
                        "ref; only the destination inventory can support it"
                    ),
                )
            )
            continue
        findings.append(
            Finding(
                code="HZ_PRIVACY_CLAIM_EVIDENCED",
                state=AvailabilityState.DEGRADED,
                path=path,
                line=line,
                message=(
                    f"{phrase!r} carries evidence {refs[0]!r}; DEGRADED, not AVAILABLE: "
                    "approving the sentence stays a human decision"
                ),
                evidence=tuple(refs),
            )
        )
    return tuple(findings)


# --- surface enumeration --------------------------------------------------------------

_NETWORK_CALL_RE = re.compile(
    r"""\b(?:urlopen|urllib\.request|httpx\.(?:Async)?Client|httpx\.\w+|requests\.\w+|
        aiohttp\.\w+|socket\.create_connection|socket\.getaddrinfo)\b|
        \bfetch_page\b|\.stream\(|\bclient\.(?:get|post|put|request)\(""",
    re.VERBOSE,
)
_LOCAL_WRITE_RE = re.compile(
    r"""(?:open|write_text|write_bytes|touch|mkdir)\s*\(\s*(?:[^)]*[/\\])?["']?"""
    r"""(?:state|logs|workspaces|results)[/\\]""",
    re.IGNORECASE,
)
#: ``to_public_dict`` is a serializer, not an export surface: counting it made the report
#: shout 323 "export" lines and bury the handful of real ones.
_EXPORT_RE = re.compile(r"\b(?:export_[a-z0-9_]+|export_bundle|build_bundle)\b")
_TELEMETRY_RE = re.compile(
    r"\b(?:telemetry|analytics|track(?:ing)?_(?:event|s|sink)|report_event)\b", re.IGNORECASE
)
_TRIAGE_RE = re.compile(r"\b(?:triage|classify|summar(?:ize|ise)|draft_repl)\w*\b", re.IGNORECASE)


class SurfaceKind(str, Enum):
    NETWORK = "NETWORK"
    LOCAL_WRITE = "LOCAL_WRITE"
    EXPORT = "EXPORT"
    TELEMETRY = "TELEMETRY"
    TRIAGE = "TRIAGE"


@dataclass(frozen=True)
class Surface:
    """One code path that can touch data or the boundary, found in live source."""

    kind: SurfaceKind
    path: str
    line: int
    symbol: str
    disposition: AvailabilityState
    note: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, SurfaceKind):
            raise ValueError("kind must be a SurfaceKind")
        if not isinstance(self.disposition, AvailabilityState):
            raise ValueError("disposition must be an AvailabilityState")
        if self.disposition is AvailabilityState.AVAILABLE:
            raise ValueError(
                "a surface enumerated by literal inspection may not be AVAILABLE; that "
                "would be a behavioural verdict from a static read"
            )

    @property
    def location(self) -> str:
        return f"{self.path}:{self.line}"

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "location": self.location,
            "symbol": self.symbol,
            "disposition": self.disposition.value,
            "note": self.note,
        }


_DEF_SYMBOL_RE = re.compile(r"^(?:async\s+)?def\s+([A-Za-z_]\w*)")
_DEF_CLASS_RE = re.compile(r"^class\s+([A-Za-z_]\w*)")


def _enclosing_symbol(lines: Sequence[str], index: int) -> str:
    for back in range(index, -1, -1):
        match = _DEF_SYMBOL_RE.match(lines[back])
        if match:
            return match.group(1)
        match = _DEF_CLASS_RE.match(lines[back])
        if match:
            return match.group(1)
    return "<module>"


def surface_report(
    root: object, targets: Sequence[str] = DEFAULT_TARGETS
) -> tuple[tuple[Surface, ...], tuple[str, ...]]:
    """Enumerate the telemetry / triage / export / write surfaces that actually exist.

    Dispositions are conditional and the condition is written into ``note``: a loopback
    client is local-only *if the destination inventory confirms every literal there is
    loopback* — which is exactly what :func:`enumerate_destinations` produces, so the two
    halves of the pass check each other instead of one restating the other's conclusion.
    """
    base = Path(root)
    rows: list[Surface] = []
    unreadable: list[str] = []
    for target in targets:
        start = base / target
        if not start.is_dir():
            unreadable.append(f"{target}«missing»")
            continue
        for path in sorted(start.rglob("*.py")):
            if path.is_symlink() or _protected_path(path, base):
                continue
            if _SKIPPED_DIRS & {part.casefold() for part in path.parts}:
                continue
            try:
                relpath = path.relative_to(base).as_posix()
            except ValueError:
                relpath = path.as_posix()
            text = _read(path)
            if text is None:
                unreadable.append(relpath)
                continue
            lines = text.splitlines()
            for index, line in enumerate(lines):
                if line.lstrip().startswith("#"):
                    continue
                lineno = index + 1
                symbol = _enclosing_symbol(lines, index)
                if _NETWORK_CALL_RE.search(line):
                    rows.append(
                        Surface(
                            SurfaceKind.NETWORK,
                            relpath,
                            lineno,
                            symbol,
                            AvailabilityState.DEGRADED,
                            "outbound call site: LOCAL_ONLY only if the destination "
                            "inventory shows every literal at this site is loopback",
                        )
                    )
                elif _LOCAL_WRITE_RE.search(line):
                    rows.append(
                        Surface(
                            SurfaceKind.LOCAL_WRITE,
                            relpath,
                            lineno,
                            symbol,
                            AvailabilityState.NOT_CHECKED,
                            "names an inherited lane path; this pass neither reads nor "
                            "writes it (hard lane rule), so its contents are unseen",
                        )
                    )
                elif _EXPORT_RE.search(line):
                    rows.append(
                        Surface(
                            SurfaceKind.EXPORT,
                            relpath,
                            lineno,
                            symbol,
                            AvailabilityState.DEGRADED,
                            "export surface: ARCHITECTURE requires preview + "
                            "user-selected scope; enforced for exports built through "
                            "li.release.privacy.Export, NOT_CHECKED for the rest",
                        )
                    )
                elif _TELEMETRY_RE.search(line):
                    rows.append(
                        Surface(
                            SurfaceKind.TELEMETRY,
                            relpath,
                            lineno,
                            symbol,
                            AvailabilityState.NOT_CHECKED,
                            "telemetry-named code; the destination inventory found no "
                            "outbound telemetry sink, which is not the same as no telemetry",
                        )
                    )
                elif _TRIAGE_RE.search(line):
                    rows.append(
                        Surface(
                            SurfaceKind.TRIAGE,
                            relpath,
                            lineno,
                            symbol,
                            AvailabilityState.NOT_CHECKED,
                            "triage/summarise surface: whether business text reaches a "
                            "cloud packet is decided by the caller's authority, not here",
                        )
                    )
    return tuple(rows), tuple(sorted(set(unreadable)))


@dataclass(frozen=True)
class PrivacyReport:
    """The whole pass, with an aggregate that cannot be read as a pass it did not earn."""

    destinations: Sequence[Destination]
    surfaces: Sequence[Surface]
    findings: Sequence[Finding]
    verdict: AvailabilityState
    refusal_verdict: AvailabilityState
    refusal_reason: str
    coverage_complete: bool
    unreadable: Sequence[str]
    counts: Mapping[str, int] = field(default_factory=dict)
    outside_scope: Sequence[str] = _OUTSIDE_PASS_SCOPE

    def __post_init__(self) -> None:
        if self.coverage_complete and tuple(self.unreadable):
            raise ValueError("coverage cannot be complete while paths went unread")
        blocking = any(item.blocking for item in self.findings)
        if blocking and self.verdict is not AvailabilityState.DENIED:
            raise ValueError(
                "a blocking finding must yield DENIED; a privacy pass may not average "
                "itself into a softer answer"
            )
        if not blocking and self.verdict not in (
            AvailabilityState.DEGRADED,
            AvailabilityState.NOT_CHECKED,
        ):
            raise ValueError(
                "with nothing blocking, the verdict is still DEGRADED or NOT_CHECKED: a "
                "literal scan cannot establish AVAILABLE about data it cannot see leaving"
            )
        if self.refusal_verdict not in (
            AvailabilityState.NOT_CHECKED,
            AvailabilityState.DENIED,
        ):
            raise ValueError("the refusal verdict is NOT_CHECKED or DENIED, never a pass")

    @property
    def blocking(self) -> tuple[Finding, ...]:
        return tuple(item for item in self.findings if item.blocking)

    def to_dict(self) -> dict[str, object]:
        return {
            "verdict": self.verdict.value,
            "counts": dict(self.counts),
            "destinations": [row.to_dict() for row in self.destinations],
            "findings": [row.to_dict() for row in self.findings],
            "surfaces": [row.to_dict() for row in self.surfaces],
            "refusal": {"verdict": self.refusal_verdict.value, "reason": self.refusal_reason},
            "coverage_complete": self.coverage_complete,
            "unreadable": list(self.unreadable),
            "outside_pass_scope": list(self.outside_scope),
        }


def release_pass(
    root: object,
    *,
    targets: Sequence[str] = DEFAULT_TARGETS,
    allowlist: Mapping[str, EgressAuthorization] | None = None,
    lineage: DeclaredLineage | None = DECLARED_LINEAGE,
) -> PrivacyReport:
    """Run every privacy check over ``root`` and return the aggregate.

    ``DENIED`` if anything blocks; otherwise ``NOT_CHECKED`` when the tree was not fully
    read and ``DEGRADED`` when it was.  ``AVAILABLE`` is not reachable from here: the pass
    reads literals, not behaviour, and the honest ceiling for that is "every destination I
    can name is accounted for".
    """
    destinations, unread_destinations = enumerate_destinations(root, targets)
    surfaces, unread_surfaces = surface_report(root, targets)
    findings: list[Finding] = list(check_egress(destinations, allowlist, lineage=lineage))
    state, reason = refusal_then_egress_verdict(root, targets=targets)
    findings.extend(refusal_then_egress_findings(root, targets))
    if state is AvailabilityState.NOT_CHECKED:
        findings.append(
            Finding(
                code="HZ_PRIVACY_REFUSAL_REACHABILITY_NOT_CHECKED",
                state=AvailabilityState.NOT_CHECKED,
                path="li/release/privacy.py",
                line=1,
                message=(
                    "the estate rule that an authority refusal must not still disclose "
                    f"data is not provable by this pass: {reason}"
                ),
            )
        )
    unreadable = tuple(sorted(set(unread_destinations) | set(unread_surfaces)))
    for rel in unreadable:
        findings.append(
            Finding(
                code="HZ_PRIVACY_COVERAGE_INCOMPLETE",
                state=AvailabilityState.NOT_CHECKED,
                path=rel,
                line=1,
                message=f"{rel} could not be read; the pass did not look at it",
            )
        )
    counts: dict[str, int] = {}
    for row in destinations:
        key = f"destination:{row.classification.value}"
        counts[key] = counts.get(key, 0) + 1
    for surface in surfaces:
        key = f"surface:{surface.kind.value}"
        counts[key] = counts.get(key, 0) + 1
    for finding in findings:
        key = f"finding:{finding.code}"
        counts[key] = counts.get(key, 0) + 1
    blocking = any(item.blocking for item in findings)
    if blocking:
        verdict = AvailabilityState.DENIED
    elif unreadable:
        verdict = AvailabilityState.NOT_CHECKED
    else:
        verdict = AvailabilityState.DEGRADED
    return PrivacyReport(
        destinations=destinations,
        surfaces=surfaces,
        findings=tuple(findings),
        verdict=verdict,
        refusal_verdict=state,
        refusal_reason=reason,
        coverage_complete=not unreadable,
        unreadable=unreadable,
        counts=counts,
    )
