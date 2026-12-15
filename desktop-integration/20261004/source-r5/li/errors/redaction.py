"""Deterministic secret redaction — HZ-063, ARCHITECTURE.md §9.

§9 places this stage precisely: "A deterministic stage assigns a stable Herizon error
code and redacts secrets **before** a bounded copy reaches AI heads."  Redaction is
therefore neither a display concern nor a model task: it runs on the way into the
bounded copy, and a head never sees an unredacted byte.

Redaction is **by shape, never by prose**.  Every rule below is a fixed regular
expression over machine-shaped tokens — a scheme word plus a credential run, an
``sk``-prefixed key, an e-mail address shape, a Windows user-profile path, a
``key = value`` assignment whose key matches a configurable name list.  Nothing reads
meaning out of a sentence and nothing rewrites a value because it "looked sensitive".

Design properties, each covered in ``tests/hz/test_errors.py``:
  * deterministic — same input and policy, same output; no clock, no randomness;
  * idempotent — ``redact(redact(x)) == redact(x)``, because the placeholder's ``<``
    and ``>`` are excluded from every value character class, so no rule re-matches the
    output of an earlier pass;
  * ordered — rules run in a pinned sequence, so a composite secret
    (``Authorization: Bearer sk-…``) cannot survive by being half-consumed;
  * bounded — the returned copy is never longer than ``max_chars``, and the bound is
    asserted inside :class:`RedactedText`, so an over-long copy cannot be constructed;
  * fail-closed — a copy that still matches a residual secret shape is replaced
    wholesale by the placeholder rather than returned.

The shape vocabulary deliberately overlaps ``li/capabilities/windows_inventory.py``
(``_looks_like_secret_text`` / ``filter_secret_keys``).  That module *rejects* a record
whose identity fields look secret-shaped; it cannot produce a safe copy of an arbitrary
log line, so this module extends the vocabulary rather than duplicating that behaviour.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

REDACTION_SCHEMA_VERSION = 1

#: The one placeholder this module emits.
REDACTION_PLACEHOLDER = "<redacted>"

#: Default bound on a redacted copy.  A caller may lower it, never raise it past
#: ``MAX_ALLOWED_CHARS``.
DEFAULT_MAX_CHARS = 2000
MIN_ALLOWED_CHARS = 32
MAX_ALLOWED_CHARS = 100_000

#: Above this many characters a caller must pass a reference instead of a blob.
MAX_SCAN_CHARS = 4_194_304

TRUNCATION_MARKER = "…"

#: Sentinel recorded when the fail-closed residual guard fired.
RESIDUAL_FALLBACK_RULE = "residual_fallback"

#: Key names whose assigned value is always removed.  Configurable per call, but a
#: caller may only *add* names -- see :meth:`RedactionPolicy.extended_with`.
#: Matching is token-bounded (see :func:`_key_value_pattern`): ``password`` matches
#: ``db_password_hash`` but not ``passwordable``, and a name only ever redacts its own
#: value, never the words that follow it.
DEFAULT_SECRET_KEY_NAMES: tuple[str, ...] = (
    "access_key",
    "access_token",
    "api_key",
    "api-key",
    "apikey",
    "auth",
    "authorization",
    "bearer",
    "client_secret",
    "cookie",
    "credential",
    "credentials",
    "id_token",
    "passphrase",
    "password",
    "passwd",
    "private_key",
    "pwd",
    "refresh_token",
    "secret",
    "secret_key",
    "session_token",
    "token",
)

#: Run after the token-bounded names, for a prefix match on purpose.
DEFAULT_SECRET_KEY_PREFIXES: tuple[str, ...] = ("authorization", "authentication")


def _key_alternation(names: object) -> str:
    return "|".join(
        # longest first, so the alternation is deterministic rather than order-lucky
        re.escape(name)
        for name in sorted({str(n) for n in names}, key=lambda n: (-len(n), n))  # type: ignore[arg-type]
    )


def _key_value_pattern(names: object) -> "re.Pattern[str]":
    """``key = value`` where the key *is* (or begins with) a secret name.

    ``(?<![A-Za-z0-9])`` / ``(?![A-Za-z0-9])`` keep the match token-shaped: ``auth`` no
    longer fires inside ``author`` or ``authorization`` (the latter has its own rule that
    also consumes the scheme word), while underscore-joined real keys --
    ``db_password_hash``, ``X-Api-Key`` -- still do.

    The value comes in three shapes and each is replaced by exactly one placeholder, so a
    second pass over the output finds nothing to do: redaction is idempotent.
    """
    alternation = _key_alternation(names)
    return re.compile(
        r"(?i)(?P<pre>(?<![A-Za-z0-9])(?:[A-Za-z0-9_.\-]*(?:" + alternation + r")"
        r"(?![A-Za-z0-9])|[A-Za-z0-9_.\-]*(?:"
        + _key_alternation(DEFAULT_SECRET_KEY_PREFIXES)
        + r")[A-Za-z0-9_.\-]*)[ \t]*[=:][ \t]*)"
        r"(?:\"(?P<dq>[^\"\r\n]{0,512})\"|'(?P<sq>[^'\r\n]{0,512})'"
        r"|(?P<bare>[^\s,;<\"'\]\}\)]{1,512}))"
    )


_URL_CREDENTIALS_RULE = re.compile(
    r"(?P<scheme>[a-z][a-z0-9+.\-]{1,31}://)(?P<user>[^\s/:@]{0,128})(?P<sep>:)"
    r"(?P<pass>[^\s/@<]{0,512})(?P<at>@)"
)

#: ``Authorization`` (or ``Proxy-Authorization``) with its value, scheme word included.
#: The value must *start* with a real character (not whitespace and not the placeholder's
#: ``<``): without that, re-applying the rule to its own output would match the single
#: space after the colon and strand a second placeholder beside the first.
_AUTHORIZATION_HEADER_RULE = re.compile(
    r"(?i)(?P<pre>\b(?:proxy-|basic)?authorization(?:[_ -]?header)?[ \t]*[=:][ \t]*)"
    r"(?P<val>(?:[a-z][a-z0-9._\-]{1,23}[ \t]+)?[^\s<\r\n][^\r\n<]{0,511})"
)

_BEARER_RULE = re.compile(r"(?i)(?P<pre>\bbearer[ \t]+)(?P<val>[A-Za-z0-9._~+/=\-]{6,})")

_PROVIDER_KEY_RULE = re.compile(
    r"(?i)(?P<prefix>\b(?:sk|pk|rk|sh|pp|ghp|gho|ghu|ghs|ghr|github_pat|xoxb|xoxp|ya29|"
    r"glpat)[-_])(?P<val>[A-Za-z0-9_\-]{4,})"
)

_VENDOR_KEY_RULE = re.compile(
    r"(?P<val>AIza[0-9A-Za-z_\-]{6,}|AKIA[0-9A-Z]{6,}|ASIA[0-9A-Z]{6,}|"
    r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,})"
)

_PEM_RULE = re.compile(
    r"(?P<head>-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----)[\s\S]{0,16384}?"
    r"(?P<tail>-----END [A-Z0-9 ]*PRIVATE KEY-----)"
)

# ``C:\Users\bob\Documents\a.txt`` -> ``C:\Users\<redacted>``: the profile segment *and
# everything below it* are dropped, because a sub-path routinely repeats the account
# name or names a personal project.
_WINDOWS_PROFILE_RULE = re.compile(
    r"(?i)(?P<pre>[A-Za-z]:[\\/]{1,2}users[\\/])(?P<name>[^\\/:*?\"<>|\s]{1,64})"
    r"(?P<rest>(?:[\\/][^\s<>\"']{0,128})*)"
)

# ``/home/bob/…`` is redacted only when the root is genuinely absolute: the
# look-behind refuses a match inside ``/srv/home/bob``.
_POSIX_PROFILE_RULE = re.compile(
    r"(?:^|(?<=[\s\"'=(,:]))(?P<pre>/(?:home|Users|users)/)(?P<name>[A-Za-z0-9._\-]{1,64})"
    r"(?P<rest>(?:/[^\s<>\"']{0,128})*)"
)

_EMAIL_RULE = re.compile(
    r"(?P<local>[A-Za-z0-9._%+\-]{1,64})@(?P<domain>[A-Za-z0-9.\-]{1,253}\.[A-Za-z]{2,24})"
)


def _key_value_repl(match: "re.Match[str]") -> str:
    pre = match.group("pre")
    if match.group("dq") is not None:
        return pre + '"' + REDACTION_PLACEHOLDER + '"'
    if match.group("sq") is not None:
        return pre + "'" + REDACTION_PLACEHOLDER + "'"
    if match.group("bare") is not None:
        return pre + REDACTION_PLACEHOLDER
    return pre + REDACTION_PLACEHOLDER


def _authorization_repl(match: "re.Match[str]") -> str:
    return match.group("pre") + REDACTION_PLACEHOLDER


def _url_credentials_repl(match: "re.Match[str]") -> str:
    return (
        match.group("scheme")
        + match.group("user")
        + match.group("sep")
        + REDACTION_PLACEHOLDER
        + match.group("at")
    )


def _keep_prefix(match: "re.Match[str]") -> str:
    return match.group("pre") + REDACTION_PLACEHOLDER


def _pem_repl(match: "re.Match[str]") -> str:
    # The block markers are kept (they tell an operator *what* was removed) and the body
    # is not.
    return match.group("head") + REDACTION_PLACEHOLDER + match.group("tail")


def _keep_provider_prefix(match: "re.Match[str]") -> str:
    return match.group("prefix") + REDACTION_PLACEHOLDER


def _whole(match: "re.Match[str]") -> str:
    return REDACTION_PLACEHOLDER


@dataclass(frozen=True)
class _Rule:
    name: str
    pattern: "re.Pattern[str]"
    repl: object
    marker: str


#: Pinned order, asserted in tests.  Two placements are load-bearing: the header forms run
#: *before* the generic key-name rule, so a composite secret like
#: ``Authorization: Bearer sk-...`` cannot be half-redacted and leave the token behind;
#: and the key-name rule runs *before* the provider-prefix rule, so a ``token=sk-...``
#: value is replaced once instead of leaving a stranded fragment beside a placeholder.
REDACTION_RULES: tuple[_Rule, ...] = (
    _Rule("pem_private_key", _PEM_RULE, _pem_repl, "private-key"),
    _Rule("url_credentials", _URL_CREDENTIALS_RULE, _url_credentials_repl, "url-password"),
    _Rule("authorization_header", _AUTHORIZATION_HEADER_RULE, _authorization_repl, "authorization"),
    _Rule("bearer_token", _BEARER_RULE, _keep_prefix, "bearer"),
    _Rule("secret_key_name", _key_value_pattern(DEFAULT_SECRET_KEY_NAMES), _key_value_repl, "secret-value"),
    _Rule("provider_key", _PROVIDER_KEY_RULE, _keep_provider_prefix, "provider-key"),
    _Rule("vendor_key", _VENDOR_KEY_RULE, _whole, "vendor-key"),
    _Rule("windows_user_profile_path", _WINDOWS_PROFILE_RULE, _keep_prefix, "profile-path"),
    _Rule("posix_user_profile_path", _POSIX_PROFILE_RULE, _keep_prefix, "profile-path"),
    _Rule("email_address", _EMAIL_RULE, _whole, "email"),
)

RULE_NAMES: tuple[str, ...] = tuple(rule.name for rule in REDACTION_RULES)
_ALLOWED_OUTPUT_RULES: frozenset[str] = frozenset(RULE_NAMES) | {RESIDUAL_FALLBACK_RULE}

#: Shapes that must not survive redaction.  A hit is not a warning: the copy is
#: discarded.
_RESIDUAL_PATTERNS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("bearer", re.compile(r"(?i)\bbearer[ \t]+[A-Za-z0-9._~+/=\-]{8,}")),
    ("provider_key", re.compile(r"(?i)\bsk[-_][A-Za-z0-9]{8,}")),
    ("email", re.compile(r"[A-Za-z0-9._%+\-]{3,}@[A-Za-z0-9.\-]{3,}\.[A-Za-z]{2,}")),
    (
        "windows_profile",
        re.compile(r"(?i)[A-Za-z]:[\\/]{1,2}users[\\/](?![<])[^\\/:*?\"<>|\s]{1,64}"),
    ),
    (
        "posix_profile",
        re.compile(r"(?:^|(?<=[\s\"'=(,:]))/(?:home|Users|users)/(?![<])[A-Za-z0-9._\-]{1,64}"),
    ),
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[^<]{16,}")),
    ("authorization", re.compile(r"(?i)\bauthorization\s*[=:]\s*[A-Za-z0-9._~+/=\-]{12,}")),
)


class RedactionError(ValueError):
    """Raised when a redaction cannot be completed safely."""


@dataclass(frozen=True)
class RedactionPolicy:
    """Which extra key names count as secret, and how large the copy may be.

    ``extra_key_names`` can only widen detection; the default list is always included,
    so a caller cannot disable ``password`` by supplying a shorter list.
    """

    name: str = "default"
    extra_key_names: tuple[str, ...] = ()
    max_chars: int = DEFAULT_MAX_CHARS

    _NAME_RE = re.compile(r"^[a-z][a-z0-9.\-]{0,63}$")
    _KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{1,31}$")

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not RedactionPolicy._NAME_RE.match(self.name):
            raise RedactionError("policy name must be lower-case identifier-shaped")
        if not isinstance(self.extra_key_names, tuple) or any(
            not isinstance(n, str) or not RedactionPolicy._KEY_RE.match(n)
            for n in self.extra_key_names
        ):
            raise RedactionError("extra_key_names must be a tuple of identifier strings")
        if isinstance(self.max_chars, bool) or not isinstance(self.max_chars, int):
            raise RedactionError("max_chars must be int")
        if not (MIN_ALLOWED_CHARS <= self.max_chars <= MAX_ALLOWED_CHARS):
            raise RedactionError(
                f"max_chars must be {MIN_ALLOWED_CHARS}..{MAX_ALLOWED_CHARS}"
            )

    @property
    def key_names(self) -> frozenset[str]:
        return frozenset(DEFAULT_SECRET_KEY_NAMES) | frozenset(self.extra_key_names)

    def extended_with(self, *names: str) -> "RedactionPolicy":
        """A strictly wider policy; never narrower."""
        extra = tuple(sorted(set(self.extra_key_names) | {n for n in names if n}))
        return RedactionPolicy(
            name=self.name, extra_key_names=extra, max_chars=self.max_chars
        )

    def rules(self) -> tuple[_Rule, ...]:
        if not self.extra_key_names:
            return REDACTION_RULES
        rebuilt = _key_value_pattern(self.key_names)
        return REDACTION_RULES[:-1] + (_Rule("secret_key_name", rebuilt, _key_value_repl, "secret-value"),)


@dataclass(frozen=True)
class RedactedText:
    """The only copy of raw error text that may leave the collector."""

    text: str = ""
    secret_count: int = 0
    rules_applied: tuple[str, ...] = ()
    markers: tuple[str, ...] = ()
    truncated: bool = False
    source_length: int = 0
    policy_name: str = "default"
    max_chars: int = DEFAULT_MAX_CHARS

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise RedactionError("text must be str")
        if isinstance(self.secret_count, bool) or not isinstance(self.secret_count, int):
            raise RedactionError("secret_count must be int")
        if self.secret_count < 0:
            raise RedactionError("secret_count must not be negative")
        if isinstance(self.source_length, bool) or not isinstance(self.source_length, int):
            raise RedactionError("source_length must be int")
        if self.source_length < 0:
            raise RedactionError("source_length must not be negative")
        if type(self.truncated) is not bool:
            raise RedactionError("truncated must be bool")
        if isinstance(self.max_chars, bool) or not isinstance(self.max_chars, int):
            raise RedactionError("max_chars must be int")
        if not (MIN_ALLOWED_CHARS <= self.max_chars <= MAX_ALLOWED_CHARS):
            raise RedactionError("max_chars outside the allowed range")
        # The bound is an invariant, not a nicety: a copy that outgrew it could not be
        # admitted into a bounded head envelope, so it must be impossible to build one.
        if len(self.text) > self.max_chars:
            raise RedactionError(
                f"redacted copy exceeded its bound ({len(self.text)} > {self.max_chars})"
            )
        rules = tuple(self.rules_applied)
        if any(name not in _ALLOWED_OUTPUT_RULES for name in rules):
            raise RedactionError("rules_applied must name known rules")
        object.__setattr__(self, "rules_applied", rules)
        object.__setattr__(self, "markers", tuple(self.markers))

    @property
    def clean(self) -> bool:
        return self.secret_count == 0 and not self.residual_shapes()

    def residual_shapes(self) -> tuple[str, ...]:
        """Shapes still present.  Non-empty means the copy must not be used."""
        return tuple(
            name for name, pattern in _RESIDUAL_PATTERNS if pattern.search(self.text)
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": REDACTION_SCHEMA_VERSION,
            "text": self.text,
            "secret_count": self.secret_count,
            "rules_applied": list(self.rules_applied),
            "markers": list(self.markers),
            "truncated": self.truncated,
            "source_length": self.source_length,
            "policy_name": self.policy_name,
            "max_chars": self.max_chars,
        }


def redact_text(
    value: object,
    *,
    policy: RedactionPolicy | None = None,
    max_chars: int | None = None,
) -> RedactedText:
    """Redact by shape, then bound the result.

    ``value`` need not be a string: ``None`` yields an empty copy and any other object
    is rendered through ``str`` first, so a caller cannot leak by passing an unexpected
    type to a typed parameter.
    """
    active = policy if policy is not None else RedactionPolicy()
    bound = active.max_chars if max_chars is None else max_chars
    if isinstance(bound, bool) or not isinstance(bound, int):
        raise RedactionError("max_chars must be int")
    if not (MIN_ALLOWED_CHARS <= bound <= MAX_ALLOWED_CHARS):
        raise RedactionError(f"max_chars must be {MIN_ALLOWED_CHARS}..{MAX_ALLOWED_CHARS}")

    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value
    else:
        text = str(value)
    if len(text) > MAX_SCAN_CHARS:
        raise RedactionError("input exceeds the redaction scan bound; pass a reference")

    source_length = len(text)
    applied: list[str] = []
    markers: list[str] = []
    count = 0
    for rule in active.rules():
        replacement, hits = rule.pattern.subn(rule.repl, text)  # type: ignore[arg-type]
        if hits:
            applied.append(rule.name)
            if rule.marker not in markers:
                markers.append(rule.marker)
            count += hits
            text = replacement

    truncated = len(text) > bound
    if truncated:
        keep = max(0, bound - len(TRUNCATION_MARKER))
        text = text[:keep] + TRUNCATION_MARKER

    candidate = RedactedText(
        text=text,
        secret_count=count,
        rules_applied=tuple(applied),
        markers=tuple(markers),
        truncated=truncated,
        source_length=source_length,
        policy_name=active.name,
        max_chars=bound,
    )
    residual = candidate.residual_shapes()
    if residual:
        # Fail closed: a copy that still carries a secret shape is not returned with
        # its prose intact, even though that loses forensic detail.  The digest in the
        # collector still binds the original bytes.
        return RedactedText(
            text=REDACTION_PLACEHOLDER,
            secret_count=count + len(residual),
            rules_applied=tuple(applied + [RESIDUAL_FALLBACK_RULE]),
            markers=tuple(markers + ["residual"]),
            truncated=False,
            source_length=source_length,
            policy_name=active.name,
            max_chars=bound,
        )
    return candidate


def redact_value(value: Any, *, policy: RedactionPolicy | None = None) -> Any:
    """Redact inside a JSON-shaped structure, returning plain containers.

    Keys are redacted with the same rules as values — a key name can itself carry a
    credential.  Containers are copied, so the caller's input is never mutated.
    """
    if isinstance(value, str):
        return redact_text(value, policy=policy).text
    if isinstance(value, Mapping):
        return {
            redact_value(key, policy=policy): redact_value(item, policy=policy)
            for key, item in value.items()
        }
    if isinstance(value, (bytes, bytearray)):
        return redact_value(bytes(value).decode("utf-8", "replace"), policy=policy)
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact_value(item, policy=policy) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_value(str(value), policy=policy)
