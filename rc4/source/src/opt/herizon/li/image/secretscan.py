"""HZ-048 / HZ-052 — the no-secrets-in-image gate over an arbitrary tree.

``docs/portfolio/LINUX_SPEC.md`` §Image composition: "Do not bake provider tokens,
personal mail, project databases, machine identity, SSH keys or private user documents
into the image."  This module is the executable form of that sentence for the file
layer: it walks a directory tree and reports secret material.

Three properties this module is built around, each with a test:

1. **It catches the shapes that actually occur in this estate.**  PEM/OpenSSH/PGP
   private key blocks, ``state/gateway.token``-shaped files (a real Herizon runtime
   path), ``.env`` assignments of a named secret, provider-prefixed tokens, JWT-shaped
   values, and high-entropy runs nested arbitrarily deep.
2. **It never echoes a secret back.**  A finding carries the rule id, the file, the
   line, the byte length and a SHA-256 of the matched value — never the value.  The
   report is therefore safe to put in a build log or an evidence file, which is the
   only reason a gate like this can be automated at all.
3. **A partial scan is never a pass.**  An unreadable, oversized or symlinked file sets
   ``coverage_complete`` to False and the verdict becomes ``NOT_CHECKED``.  "0 findings"
   from a scan that did not read the tree is not evidence of a clean image.

Known, deliberate limitation (the false-positive control)
--------------------------------------------------------
A bare base-16 string of a *known digest length* is recorded as **suppressed**, not
flagged.  This lane hashes SHA-256 and writes bare 64-char hex into receipts, manifests
and config files; a gate that fired on those gets switched off inside a day, and a
switched-off gate protects nothing.  A 32-hex secret is therefore genuinely
indistinguishable from an MD5 and is not caught by this rule — which is why the
path-based and name-based rules do *not* honour the suppression, why every suppression is
listed in the report for human review, and why the mixed-alphabet entropy rule still
fires on the same line as a suppressed digest.

Stdlib only.  Read-only by construction: nothing here opens a file for writing, and
symlinks are reported and skipped rather than followed.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Mapping

from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.hz.values import canonical_digest

__all__ = [
    "DEFAULT_EXCLUDE_DIRS",
    "DIGEST_BASE16_LENGTHS",
    "Finding",
    "GATE_CAPABILITY",
    "KNOWN_SECRET_NAMES",
    "KNOWN_TOKEN_PREFIXES",
    "MAX_FILE_BYTES",
    "MAX_LINE_BYTES",
    "REPORT_SCHEMA_VERSION",
    "RULES_VERSION",
    "RedactionRefusal",
    "SCAN_RULES",
    "ScanCoverageRefusal",
    "SecretScanError",
    "SecretScanReport",
    "SecretScanVerdict",
    "Severity",
    "SkippedFile",
    "SuppressedHit",
    "TOKEN_REDACTION",
    "digest_suppression_reason",
    "findings_by_rule",
    "gate",
    "looks_like_secret_material",
    "redact",
    "scan_file",
    "scan_text",
    "scan_tree",
    "shannon_entropy_bits_per_char",
    "suppressed_for_text",
]

REPORT_SCHEMA_VERSION = 1
RULES_VERSION = "hz-048-r3"
GATE_CAPABILITY = "image.secret_scan"

#: A single large file is a legitimate image rootfs member; the cap exists so the
#: scanner cannot be OOM'd by a package pool.  A capped file is reported, not ignored.
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_LINE_BYTES = 8192

#: Directories that are not part of an image root.  Everything excluded is named in the
#: report, so an exclusion can never be used to hide a finding.
DEFAULT_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {".git", ".pytest_cache", "__pycache__", ".mypy_cache", ".venv-ui", "node_modules"}
)

#: The value never appears in a report; this is the only rendering of it.
TOKEN_REDACTION = "***REDACTED***"

#: Named secret variables, matched case-insensitively as a substring of the assigned key
#: so ``HZ_LINE_CHANNEL_ACCESS_TOKEN`` is caught the same way ``password`` is.
KNOWN_SECRET_NAMES: frozenset[str] = frozenset(
    {
        "access_token",
        "apikey",
        "api_key",
        "auth_token",
        "aws_access_key_id",
        "aws_secret_access_key",
        "bearer",
        "channel_access_key",
        "channel_access_token",
        "client_secret",
        "credential",
        "credentials",
        "deploy_key",
        "gh_token",
        "github_token",
        "hf_token",
        "huggingface_token",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "id_rsa",
        "jwt",
        "line_token",
        "machine_secret",
        "openai_api_key",
        "passphrase",
        "password",
        "private_key",
        "pwd",
        "refresh_token",
        "secret",
        "session_token",
        "signing_key",
        "signing_secret",
        "state_encryption_key",
        "token",
    }
)

#: Provider prefixes, conclusive at any entropy.  Matched only at a token boundary so
#: the substring ``sk-`` inside ``task-scale`` cannot raise a finding.
KNOWN_TOKEN_PREFIXES: tuple[str, ...] = (
    "sk_live_",
    "sk_test_",
    "sk-",
    "ghp_",
    "gho_",
    "ghu_",
    "ghs_",
    "ghr_",
    "github_pat_",
    "xoxb-",
    "xoxp-",
    "xoxa-",
    "AKIA",
    "ASIA",
    "AIza",
    "ya29.",
    "glpat-",
    "dckr_pat_",
    "npm_",
    "hf_",
)

#: Base-16 strings of these lengths are digests, not secrets.
#: 32 MD5 / 40 SHA-1 / 56 SHA-224 / 64 SHA-256 / 96 SHA-384 / 128 SHA-512.
DIGEST_BASE16_LENGTHS: frozenset[int] = frozenset({32, 40, 56, 64, 96, 128})

_KEY_CONTEXT_RE = re.compile(
    r"\b(?:sha|sha1|sha224|sha256|sha384|sha512|md5|hash|digest|checksum|merkle|etag|"
    r"commit|tree|blob|content_hash|source_hash|current_hash|before_hash|after_hash)\b",
    re.IGNORECASE,
)
_BASE16_RE = re.compile(r"^[0-9a-fA-F]+$")
_GROUPED_HEX_RE = re.compile(r"^(?:[0-9a-fA-F]{2}[:_-]?)+$")
_CANDIDATE_RE = re.compile(r"[A-Za-z0-9+/_=-]{20,160}")
_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}(?![A-Za-z0-9_-])"
)
_ASSIGNMENT_RE = re.compile(
    r"^[ \t]*(?:export[ \t]+)?(?P<key>[A-Za-z_][A-Za-z0-9_.\-]{0,127})[ \t]*[=:][ \t]*(?P<val>[^\s#'\"]*)"
)
_PEM_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_PGP_RE = re.compile(r"-----BEGIN PGP (?:PRIVATE KEY|SECRET KEY) BLOCK-----")
_PEM_BYTES = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
#: A certificate or public key is *public* material by definition, and its base64 body
#: is exactly as high-entropy as a leaked token.  Without this state the gate would
#: flag every ``/etc/ssl/certs`` bundle in the image.
_PEM_PUBLIC_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*(?:CERTIFICATE|PUBLIC KEY|TRUSTED CERTIFICATE)-----")
_PEM_END_RE = re.compile(r"-----END [A-Z0-9 ]+-----")
_SECRET_PATH_RE = re.compile(r"(?:^|/)(?:state|run|secrets?|credentials)/[^\s]*\.(?:token|key|secret|cred(?:ential)?s?)(?:$|[.\b])")
_SECRET_NAME_RE = re.compile(
    r"\.(?:token|pfx|p12|keystore|jks)$|(^|/)id_(?:rsa|dsa|ec2|ed25519)$|(^|/)\.env(?:\.|$)|\.secret$|\.credential$"
)

SCAN_RULES: frozenset[str] = frozenset(
    {
        "private-key-block",
        "runtime-token-path",
        "secret-named-file",
        "env-secret-assignment",
        "empty-secret-assignment",
        "provider-token-prefix",
        "jwt-shaped-value",
        "high-entropy-token",
    }
)


class Severity:
    """``BLOCKER`` refuses the image; ``ADVISORY`` is reported for review."""

    BLOCKER = "BLOCKER"
    ADVISORY = "ADVISORY"


class SecretScanError(ValueError):
    """The scan could not be performed as asked."""


class RedactionRefusal(RuntimeError):
    """A report rendering contained raw secret material — a defect, not a finding."""


class ScanCoverageRefusal(RuntimeError):
    """Raised when a caller asks this report to claim a pass it cannot support."""


def shannon_entropy_bits_per_char(value: str) -> float:
    """Mean information per character; the discriminator for ``high-entropy-token``."""
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    total = len(value)
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


def redact(value: str) -> str:
    """A renderable stand-in for matched text.

    Only a bounded *provider prefix* from :data:`KNOWN_TOKEN_PREFIXES` is kept, so the
    reader can tell which provider leaked without learning what leaked.
    """
    prefix = ""
    for candidate in sorted(KNOWN_TOKEN_PREFIXES, key=len, reverse=True):
        if value.startswith(candidate):
            prefix = candidate
            break
    return f"{prefix}{TOKEN_REDACTION}(len={len(value)})"


def digest_suppression_reason(token: str, line: str) -> str:
    """Why a high-entropy candidate is base-16 digest material rather than a secret.

    Returns ``""`` when the token is not digest-shaped, i.e. when the entropy rule
    applies.  This function is the whole false-positive control and is tested in both
    directions: a seeded SHA-256 suppresses, a mixed-case secret on the next line does
    not.
    """
    if _BASE16_RE.match(token) and len(token) in DIGEST_BASE16_LENGTHS:
        return "base16 digest length"
    if _GROUPED_HEX_RE.match(token):
        stripped = token.replace(":", "").replace("-", "").replace("_", "")
        if len(stripped) in DIGEST_BASE16_LENGTHS and len(stripped) >= 32:
            return "grouped hex (digest or UUID)"
    if _KEY_CONTEXT_RE.search(line) and _BASE16_RE.match(token) and len(token) >= 24:
        return "long base16 in a hash-named context"
    return ""


@dataclass(frozen=True)
class Finding:
    """One suspected secret.  There is deliberately no field that can hold the value."""

    rule_id: str
    path: str
    line: int
    severity: str
    redacted: str
    value_length: int
    value_digest: str
    note: str = ""

    def __post_init__(self) -> None:
        if self.rule_id not in SCAN_RULES:
            raise SecretScanError(f"unknown rule {self.rule_id!r}")
        if self.severity not in (Severity.BLOCKER, Severity.ADVISORY):
            raise SecretScanError("severity must be BLOCKER or ADVISORY")
        if self.value_length and TOKEN_REDACTION not in self.redacted:
            raise RedactionRefusal(f"finding {self.rule_id} rendered without redaction")
        if not self.value_digest.startswith("sha256:") or len(self.value_digest) != 71:
            raise RedactionRefusal("value_digest must be sha256:<64 hex>")

    def location(self) -> str:
        """``file:line`` — the form acceptance evidence is quoted in."""
        return f"{self.path}:{self.line}"

    def to_dict(self) -> dict[str, object]:
        return {
            "rule": self.rule_id,
            "path": self.path,
            "line": self.line,
            "location": self.location(),
            "severity": self.severity,
            "value": self.redacted,
            "value_length": self.value_length,
            "value_digest": self.value_digest,
            "note": self.note,
        }


@dataclass(frozen=True)
class SuppressedHit:
    """A candidate the digest rule suppressed — recorded, never hidden."""

    path: str
    line: int
    token_length: int
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "line": self.line,
            "length": self.token_length,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class SkippedFile:
    """Something the scan could not read in full.  Blocks a pass."""

    path: str
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {"path": self.path, "reason": self.reason}


def _digest(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


def _mk(rule_id: str, path: str, line: int, token: str, severity: str, note: str = "") -> Finding:
    return Finding(
        rule_id=rule_id,
        path=path,
        line=line,
        severity=severity,
        redacted=redact(token),
        value_length=len(token),
        value_digest=_digest(token),
        note=note,
    )


def _name_finding(rule_id: str, path: str, severity: str, note: str) -> Finding:
    """A finding decided by the *name*, which carries no value to redact."""
    return Finding(
        rule_id=rule_id,
        path=path,
        line=0,
        severity=severity,
        redacted=f"{TOKEN_REDACTION}(name-based rule, no value read)",
        value_length=0,
        value_digest=_digest(path),
        note=note,
    )


def _provider_prefix_hits(line: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for prefix in KNOWN_TOKEN_PREFIXES:
        for match in re.finditer(
            r"(?:^|(?<=[\s=:\"'\[(,]))" + re.escape(prefix) + r"[A-Za-z0-9_=\-]{12,}", line
        ):
            token = match.group(0).rstrip(",;\"')]}")
            out.append((prefix, token))
        if out:
            break
    return out


def _entropy_candidate(raw: str) -> str:
    """Isolate the value inside a matched run.

    ``[A-Za-z0-9+/_=-]`` also swallows an assignment's key, so ``current_hash=<sha256>``
    arrives here as one run.  Trailing base-64 padding is dropped and the text after the
    last ``=`` is taken, because that is the only part that can be a digest.  Without
    this the gate fires on ``HZ_DASHBOARD_PORT=8788`` — and a gate with that false
    positive is a gate that gets disabled.
    """
    token = raw.rstrip("=")
    if "=" in token:
        token = token.rsplit("=", 1)[-1]
    return token


def _entropy_hits(token: str, line: str) -> bool:
    if digest_suppression_reason(token, line):
        return False
    if token.count("/") > 2:
        return False
    has_lower = any(c.islower() for c in token)
    has_upper = any(c.isupper() for c in token)
    has_digit = any(c.isdigit() for c in token)
    if not ((has_lower and has_upper) or (has_lower and has_digit) or (has_upper and has_digit)):
        return False
    return shannon_entropy_bits_per_char(token) >= 3.6


def _scan_document(lines, path: str) -> tuple[list[Finding], list[SuppressedHit]]:
    """Line iterable -> findings, with the PEM block state carried across lines.

    A public block (certificate, public key) is skipped by the entropy rules: its body is
    base64 of public material and is indistinguishable from a leaked token by shape
    alone.  A *private* block reports once at its header and its body is then skipped,
    because "this file contains a private key" is the finding; the key is not.
    """
    findings: list[Finding] = []
    suppressed: list[SuppressedHit] = []
    in_public = False
    in_private = False
    for offset, line in enumerate(lines, start=1):
        truncated = line[:MAX_LINE_BYTES]
        private_marker = bool(_PEM_RE.search(truncated) or _PGP_RE.search(truncated))
        starts_public = bool(_PEM_PUBLIC_RE.search(truncated))
        hits, hits_sup = _scan_line(
            truncated, path, offset, in_public_pem=in_public or starts_public, in_private_pem=in_private
        )
        findings.extend(hits)
        suppressed.extend(hits_sup)
        if private_marker:
            in_private = not _PEM_END_RE.search(truncated)
        elif starts_public:
            in_public = True
        elif _PEM_END_RE.search(truncated):
            in_public = False
            in_private = False
    return findings, suppressed


def _scan_line(
    line: str, path: str, lineno: int, *, in_public_pem: bool = False, in_private_pem: bool = False
) -> tuple[list[Finding], list[SuppressedHit]]:
    findings: list[Finding] = []
    suppressed: list[SuppressedHit] = []
    seen: set[tuple[str, int]] = set()

    def add(finding: Finding) -> None:
        key = (finding.rule_id, finding.line)
        if key not in seen:
            seen.add(key)
            findings.append(finding)

    if _PEM_RE.search(line) or _PGP_RE.search(line):
        add(
            _mk(
                "private-key-block",
                path,
                lineno,
                "-----BEGIN REDACTED PRIVATE KEY-----",
                Severity.BLOCKER,
                "PEM/OpenSSH/PGP private key material",
            )
        )
        return findings, suppressed
    if in_public_pem or in_private_pem:
        return findings, suppressed

    assign = _ASSIGNMENT_RE.match(line)
    if assign:
        key = assign.group("key").lower()
        value = assign.group("val").strip("\"'")
        if any(name in key for name in KNOWN_SECRET_NAMES):
            if value and value.lower() not in ("", "null", "none", "changeme", "placeholder"):
                add(_mk("env-secret-assignment", path, lineno, value, Severity.BLOCKER, f"key {key}"))
            else:
                add(_mk("empty-secret-assignment", path, lineno, value or "empty", Severity.ADVISORY, f"key {key}"))

    for prefix, token in _provider_prefix_hits(line):
        add(_mk("provider-token-prefix", path, lineno, token, Severity.BLOCKER, f"prefix {prefix}"))

    jwt_spans: set[range] = set()
    for match in _JWT_RE.finditer(line):
        add(_mk("jwt-shaped-value", path, lineno, match.group(0), Severity.BLOCKER, "three-segment signed token"))
        jwt_spans.add(range(*match.span()))

    for match in _CANDIDATE_RE.finditer(line):
        if any(match.start() in span for span in jwt_spans):
            continue  # already reported as one signed token, not as three secrets
        token = _entropy_candidate(match.group(0))
        if len(token) < 20:
            continue
        reason = digest_suppression_reason(token, line)
        if reason:
            suppressed.append(
                SuppressedHit(path=path, line=lineno, token_length=len(token), reason=reason)
            )
            continue
        if _entropy_hits(token, line):
            add(_mk("high-entropy-token", path, lineno, token, Severity.BLOCKER))

    return findings, suppressed


def scan_text(text: str, *, path: str = "<text>") -> tuple[Finding, ...]:
    """Findings for one text value: the pure core of :func:`scan_file`."""
    findings, _ = _scan_document(text.splitlines(), path)
    return tuple(findings)


def suppressed_for_text(text: str, *, path: str = "<text>") -> tuple[SuppressedHit, ...]:
    """What the digest rule held back — the reviewer's second look."""
    _, suppressed = _scan_document(text.splitlines(), path)
    return tuple(suppressed)


def _iter_files(root: Path, exclude: frozenset[str]) -> Iterator[tuple[Path, str]]:
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in exclude)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            yield path, path.relative_to(root).as_posix()


def scan_file(path: Path, relative: str) -> tuple[tuple[Finding, ...], tuple[SuppressedHit, ...], tuple[SkippedFile, ...]]:
    """Scan one file, returning findings, suppressions and any skip reason."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        return (), (), (SkippedFile(relative, f"unstatable: {exc.strerror or type(exc).__name__}"),)
    if size > MAX_FILE_BYTES:
        return (), (), (SkippedFile(relative, f"exceeds MAX_FILE_BYTES ({size} B)"),)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return (), (), (SkippedFile(relative, f"unreadable: {exc.strerror or type(exc).__name__}"),)

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        # Binary content gets the private-key rule only.  Guessing at strings inside a
        # squashfs member produces noise, and noise is how gates get disabled.
        hits: list[Finding] = []
        for offset, match in enumerate(_PEM_BYTES.finditer(raw), start=1):
            hits.append(
                _mk(
                    "private-key-block",
                    relative,
                    offset,
                    match.group(0).decode("ascii", "replace"),
                    Severity.BLOCKER,
                    "binary container",
                )
            )
        return tuple(hits), (), (SkippedFile(relative, "binary: only the private-key block rule applied"),)

    findings, suppressed = _scan_document(text.splitlines(), relative)
    return tuple(findings), tuple(suppressed), ()


def _name_findings(relative: str) -> tuple[Finding, ...]:
    """Rules decided by the path alone — ``state/gateway.token`` is a Herizon runtime path."""
    needle = "/" + relative
    if _SECRET_PATH_RE.search(needle):
        return (
            _name_finding(
                "runtime-token-path",
                relative,
                Severity.BLOCKER,
                "token/credential file under a state/, run/, secrets/ or credentials/ root",
            ),
        )
    if _SECRET_NAME_RE.search(Path(relative).name.lower()) or _SECRET_NAME_RE.search(needle.lower()):
        return (
            _name_finding(
                "secret-named-file",
                relative,
                Severity.ADVISORY,
                "key/token/.env-shaped filename outside a secret root",
            ),
        )
    return ()


@dataclass(frozen=True)
class SecretScanReport:
    """Everything a build log may say about a scan — and it says no secrets."""

    root: str
    schema_version: int = REPORT_SCHEMA_VERSION
    rules_version: str = RULES_VERSION
    files_scanned: int = 0
    findings: tuple[Finding, ...] = ()
    suppressed: tuple[SuppressedHit, ...] = ()
    skipped: tuple[SkippedFile, ...] = ()
    excluded_dirs: tuple[str, ...] = ()
    #: False whenever something could not be read, which is not the same as clean.
    coverage_complete: bool = True

    def __post_init__(self) -> None:
        self.assert_redacted()

    @property
    def blocker_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.BLOCKER)

    @property
    def advisory_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.ADVISORY)

    def locations(self) -> tuple[str, ...]:
        return tuple(sorted(f.location() for f in self.findings))

    def assert_redacted(self) -> "SecretScanReport":
        """Fail loudly if any rendering of this report could echo a secret."""
        for finding in self.findings:
            if finding.value_length and TOKEN_REDACTION not in finding.redacted:
                raise RedactionRefusal(f"{finding.rule_id} at {finding.location()} is unredacted")
        rendered = json.dumps(self.to_dict(), sort_keys=True)
        for finding in self.findings:
            if finding.value_length and TOKEN_REDACTION not in rendered:
                raise RedactionRefusal("rendered report lost its redaction marker")
        return self

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "rules_version": self.rules_version,
            "root": self.root,
            "files_scanned": self.files_scanned,
            "coverage_complete": self.coverage_complete,
            "excluded_dirs": sorted(self.excluded_dirs),
            "findings": [f.to_dict() for f in self.findings],
            "suppressed": [s.to_dict() for s in self.suppressed],
            "skipped": [s.to_dict() for s in self.skipped],
        }

    def to_json(self) -> str:
        self.assert_redacted()
        return json.dumps(self.to_dict(), sort_keys=True, indent=2)

    def digest(self) -> str:
        return canonical_digest(self.to_dict())


@dataclass(frozen=True)
class SecretScanVerdict:
    """The HZ-048 gate outcome."""

    state: AvailabilityState
    passed: bool
    reason: str
    blocker_count: int = 0
    advisory_count: int = 0
    uncovered: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.passed and self.state in NON_SUCCESS_STATES:
            raise ScanCoverageRefusal(
                f"a verdict of {self.state.value} cannot also be passed: {self.reason}"
            )
        if self.passed and self.blocker_count:
            raise ScanCoverageRefusal("a report with blockers cannot pass")

    def to_dict(self) -> dict[str, object]:
        return {
            "capability": GATE_CAPABILITY,
            "state": self.state.value,
            "passed": self.passed,
            "reason": self.reason,
            "blocker_count": self.blocker_count,
            "advisory_count": self.advisory_count,
            "uncovered": list(self.uncovered),
        }


def gate(report: SecretScanReport, *, fail_on_advisory: bool = False) -> SecretScanVerdict:
    """Blockers fail; an incomplete scan is ``NOT_CHECKED``, never a pass."""
    uncovered = tuple(s.path for s in report.skipped)
    if report.blocker_count:
        return SecretScanVerdict(
            state=AvailabilityState.DENIED,
            passed=False,
            reason=f"{report.blocker_count} blocker finding(s): {'; '.join(report.locations()[:8])}",
            blocker_count=report.blocker_count,
            advisory_count=report.advisory_count,
            uncovered=uncovered,
        )
    if not report.coverage_complete:
        detail = "; ".join(f"{s.path} ({s.reason})" for s in report.skipped[:8])
        return SecretScanVerdict(
            state=AvailabilityState.NOT_CHECKED,
            passed=False,
            reason="scan incomplete: " + detail + " — an unread file is not an absent secret",
            blocker_count=0,
            advisory_count=report.advisory_count,
            uncovered=uncovered,
        )
    if report.advisory_count and fail_on_advisory:
        return SecretScanVerdict(
            state=AvailabilityState.DEGRADED,
            passed=False,
            reason=f"{report.advisory_count} advisory finding(s) and fail_on_advisory is set",
            blocker_count=0,
            advisory_count=report.advisory_count,
            uncovered=uncovered,
        )
    return SecretScanVerdict(
        state=AvailabilityState.AVAILABLE,
        passed=True,
        reason=(
            f"{report.files_scanned} file(s) read in full, 0 blocker findings, "
            f"{len(report.suppressed)} digest-shaped candidate(s) suppressed by rule"
        ),
        blocker_count=0,
        advisory_count=report.advisory_count,
        uncovered=(),
    )


def findings_by_rule(report: SecretScanReport) -> Mapping[str, tuple[Finding, ...]]:
    buckets: dict[str, list[Finding]] = {}
    for finding in report.findings:
        buckets.setdefault(finding.rule_id, []).append(finding)
    return {k: tuple(v) for k, v in sorted(buckets.items())}


def scan_tree(
    root,
    *,
    exclude_dirs: frozenset[str] = DEFAULT_EXCLUDE_DIRS,
) -> SecretScanReport:
    """Scan every regular file under ``root``, plus every name-based rule."""
    base = Path(root)
    if not base.exists():
        raise SecretScanError(f"scan root does not exist: {base}")
    if not base.is_dir():
        raise SecretScanError(f"scan root is not a directory: {base}")

    findings: list[Finding] = []
    suppressed: list[SuppressedHit] = []
    skipped: list[SkippedFile] = []
    scanned = 0
    for path, relative in _iter_files(base, frozenset(exclude_dirs)):
        if path.is_symlink():
            findings.extend(_name_findings(relative))
            skipped.append(SkippedFile(relative, "symlink not followed"))
            continue
        findings.extend(_name_findings(relative))
        file_findings, file_suppressed, file_skipped = scan_file(path, relative)
        findings.extend(file_findings)
        suppressed.extend(file_suppressed)
        if file_skipped:
            skipped.extend(file_skipped)
        else:
            scanned += 1
    return SecretScanReport(
        root=base.resolve().as_posix(),
        files_scanned=scanned,
        findings=tuple(sorted(findings, key=lambda f: (f.path, f.line, f.rule_id))),
        suppressed=tuple(sorted(suppressed, key=lambda s: (s.path, s.line))),
        skipped=tuple(sorted(skipped, key=lambda s: s.path)),
        excluded_dirs=tuple(sorted(exclude_dirs)),
        coverage_complete=not skipped,
    )


def looks_like_secret_material(text: str) -> Finding | None:
    """The one-item probe :mod:`li.image.config` uses to refuse a poisoned overlay.

    Suppressions are honoured here too, so a declared input containing a SHA-256 is not
    rejected as a secret — the config tree is full of digests.
    """
    hits = scan_text(text, path="<declared-input>")
    for hit in hits:
        if hit.severity == Severity.BLOCKER:
            return hit
    return hits[0] if hits else None
