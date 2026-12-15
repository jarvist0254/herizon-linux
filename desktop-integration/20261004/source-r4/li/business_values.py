"""Decimal/deterministic business values — HZ-067, ARCHITECTURE §8 and §13 #10.

The rule this module exists to make structurally unrepresentable: **a model may
restate a value the deterministic layer computed; it may never be the source of
one.**  ``li/hz/values.py`` already owns the scalar rules (integer minor units,
fixed-decimal quantities, canonical digests, ``stable_id``) and nothing here
re-implements them.  What was missing estate-side was a *value object* that

* cannot be built without re-running a closed-form formula over its own inputs,
* carries its provenance, and
* is refused by a gate when that provenance is a claim rather than a computation.

Carried disciplines
-------------------
* **OmniHorizon** ``deterministic_recompute`` gate stage: a stored record is
  re-evaluated on rehydration and refused when the stated number disagrees with
  what its inputs produce.  See :meth:`BusinessValue.from_record` and
  :meth:`BusinessValue.recomputed` — a tampered JSON blob cannot become a value.
* **ScopeStamp** ``src/scopestamp/money.py``: integer minor units, decimal-string
  arithmetic only, a *named* rounding mode at every call site, and a governance
  bound instead of an overflow.
* **This lane** ``li/hz/envelope.py``: ``self_reported`` is never a confidence a
  head may grant itself; here it is likewise a provenance a gate must refuse.

Injection point
---------------
The "injected deterministic function" is deliberately **closed**: a value names a
formula in :mod:`li.verified_numbers`` (``computed_by="li.verified_numbers.line_total"``)
and every recomputation resolves that name through ``resolve()``, which refuses
anything outside the catalog.  A caller therefore cannot persist a number plus a
private lambda and call the result verified — the formula must be re-runnable by
any other lane agent from the name and the inputs alone.

Timestamps
----------
``as_of`` is parsed at the boundary with an explicit UTC policy
(:func:`boundary_datetime`).  A naive timestamp is **refused**, not assumed: this
operator's machine is ``America/New_York`` and a silent local assumption moves a
value by an hour at every DST transition.  Day counts are integers derived from
calendar dates (:func:`whole_days_between`), so a 23-hour or 25-hour transition
day still prorates as exactly one day.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal, Mapping, Sequence

from li.hz.values import (
    BusinessValueError,
    canonical_digest,
    cents_to_usd,
    money,
    stable_id,
    usd_to_cents,
)
from li.verified_numbers import (
    FormulaSpec,
    NonExactInputError,
    RoundingPolicy,
    UnknownFormulaError,
    as_policy,
    decimal_of,
    fixed_string,
    integer_of,
    resolve,
)

BUSINESS_VALUE_SCHEMA_VERSION = 1

#: The only provenances a business value may carry (closed set, §13 #10).
PROVENANCE_CODE = "code"
PROVENANCE_MODEL_RESTATED = "model_restated"
PROVENANCE_SELF_REPORTED = "self_reported"
PROVENANCES: tuple[str, ...] = (
    PROVENANCE_CODE,
    PROVENANCE_MODEL_RESTATED,
    PROVENANCE_SELF_REPORTED,
)
#: Provenances that survived a recomputation and may therefore cross the gate.
VERIFIED_PROVENANCES: tuple[str, ...] = (PROVENANCE_CODE, PROVENANCE_MODEL_RESTATED)

Provenance = Literal["code", "model_restated", "self_reported"]

#: Governance bound: a business value needing more than this is a bug, not a large number.
MAX_MONEY_CENTS = 10**15

#: ``stable_id`` kinds minted here.  Any other prefix was not derived by this module.
VALUE_ID_KIND = "hz-bv"
CLAIM_ID_KIND = "hz-claim"

#: The only module a business value may name as its computer.
CATALOG_PREFIX = "li.verified_numbers."

#: Operator zone, named in refusals so the fix at the call site is obvious.
OPERATOR_ZONE = "America/New_York"
EXPLICIT_UTC = "utc"
_ALLOWED_ASSUMPTIONS: tuple[str, ...] = (EXPLICIT_UTC,)

#: ``--ai-degraded``: the AI lane is unavailable and every answer is still code.
MODE_AI = "ai"
MODE_AI_DEGRADED = "ai_degraded"
BUSINESS_MODES: tuple[str, ...] = (MODE_AI, MODE_AI_DEGRADED)

_CENTS_PER_MAJOR = 2  # li.hz.values.MONEY_SCALE is 100; minor units are 2 places.

#: ISO-4217 minor-unit exponents for the codes ``li/hz/values.money`` admits.
#: A code missing here is refused rather than defaulted to two decimals — the
#: ScopeStamp rule.  A code present with an exponent other than
#: :data:`_CENTS_PER_MAJOR` is refused too, because ``values.py`` pins every
#: ``money_cents`` at scale 100 and this lane may not silently disagree with it.
CURRENCY_MINOR_PLACES: dict[str, int] = {
    "USD": 2,
    "EUR": 2,
    "GBP": 2,
    "CAD": 2,
    "AUD": 2,
    "JPY": 0,
}

_OFFSET_TAIL_RE = re.compile(r"(?:[zZ]|[+-]\d{2}:?\d{2})\Z")
_HEX32_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_DOTTED_PATH_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\Z")
_PLAIN_NUMBER_RE = re.compile(r"\A[+-]?(?:\d+(?:\.\d+)?|\.\d+)\Z")
_NUMBER_SCAN_RE = re.compile(r"[+-]?(?:\d+(?:[.,]\d+)*|\.\d+)")
_CURRENCY_TOKENS: tuple[str, ...] = ("USD", "EUR", "GBP", "CAD", "AUD", "JPY")
#: Words that make a number a guess rather than a value; never normalizable.
_HEDGE_TOKENS: tuple[str, ...] = (
    "approx",
    "approximately",
    "about",
    "roughly",
    "around",
    "estimated",
    "estimate",
    "~",
    "\u2248",
)
_INERT_CHARS = "`*_'\" \t\r\n"
#: A date without a time carries no zone to guess, so it is accepted as UTC.
_DATE_ONLY_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")
#: Words that may surround a restated number without changing its meaning.
_CONNECTIVE_RE = re.compile(
    r"\b(?:the|a|an|is|are|equals|equal|total|amount|due|pay|value|of|it|and|for|"
    r"line|tax|cost|subtotal|in|to|as|per|only)\b",
    re.I,
)


class RecomputationMismatch(BusinessValueError):
    """A stated value disagrees with what its own inputs produce."""


class AmbiguousTimestampError(BusinessValueError):
    """A timestamp arrived without a zone, or a day count from wall-clock time."""


class ProvenanceRefused(BusinessValueError):
    """The value's source is a claim, not a computation."""


class BadIdentifier(BusinessValueError):
    """An identifier or ``computed_by`` path was invented, not derived."""


class InvalidMode(BusinessValueError):
    """A business-answer mode outside the closed set was requested."""


# --------------------------------------------------------------------------- #
# Boundary parsing: timestamps, day counts, identifiers.
# --------------------------------------------------------------------------- #
def _naive_refusal(field_name: str, value: object) -> str:
    return (
        f"{field_name}: {value!r} carries no UTC offset; the machine zone "
        f"({OPERATOR_ZONE}) is never assumed. Pass an aware datetime, an "
        f"offset-bearing ISO-8601 string, or assume={EXPLICIT_UTC!r}."
    )


def boundary_datetime(
    value: object,
    *,
    field_name: str = "as_of",
    assume: str | None = None,
) -> datetime:
    """Parse a timestamp at the boundary into an aware UTC :class:`datetime`.

    ``assume`` is the *explicit* policy for a naive input and accepts only
    ``"utc"`` — never ``"local"`` and never the machine zone.  Without it a naive
    value is refused.  A calendar :class:`~datetime.date` is allowed: it carries
    no time, so there is no offset to guess.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise AmbiguousTimestampError(f"{field_name}: empty timestamp")
        if _DATE_ONLY_RE.match(text):
            # A date with no time component carries no zone to guess, so unlike a
            # bare local *time* it is unambiguous and is taken as that UTC day.
            try:
                parsed_date = date.fromisoformat(text)
            except ValueError as exc:
                raise AmbiguousTimestampError(
                    f"{field_name}: unparsable date {value!r}"
                ) from exc
            return datetime(
                parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=timezone.utc
            )
        if not _OFFSET_TAIL_RE.search(text):
            raise AmbiguousTimestampError(_naive_refusal(field_name, value))
        normalized = text[:-1] + "+00:00" if text[-1] in "zZ" else text
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise AmbiguousTimestampError(
                f"{field_name}: unparsable timestamp {value!r}"
            ) from exc
    else:
        raise AmbiguousTimestampError(
            f"{field_name}: must be a str, date or datetime, not {type(value).__name__}"
        )
    if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
        if assume is None:
            raise AmbiguousTimestampError(_naive_refusal(field_name, value))
        if assume not in _ALLOWED_ASSUMPTIONS:
            raise AmbiguousTimestampError(
                f"{field_name}: an explicit zone assumption must be one of "
                f"{list(_ALLOWED_ASSUMPTIONS)}, got {assume!r}"
            )
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def as_utc_text(value: object, *, field_name: str = "as_of", assume: str | None = None) -> str:
    """Canonical ISO-8601 UTC text for a boundary-parsed timestamp."""
    return boundary_datetime(value, field_name=field_name, assume=assume).isoformat()


def whole_days_between(start: object, end: object) -> int:
    """Calendar days between two boundaries; hour arithmetic is never used.

    2026-03-08 to 2026-03-09 is **one** day even though only 23 hours elapsed on
    the operator's clock, and 2026-11-01 to 2026-11-02 is one day though it spans
    25 hours.  Feeding either through a ``seconds // 86400`` proration moves the
    money; this function cannot.
    """
    first = boundary_datetime(start, field_name="start").date()
    last = boundary_datetime(end, field_name="end").date()
    days = (last - first).days
    if days < 0:
        raise AmbiguousTimestampError("end boundary precedes start; proration would be negative")
    return days


def validate_stable_id(value: object, *, kinds: Sequence[str] = (VALUE_ID_KIND,)) -> str:
    """Accept only the shape ``li.hz.values.stable_id`` mints: ``<kind>-<32 hex>``."""
    if not isinstance(value, str):
        raise BadIdentifier(f"id must be a str, got {type(value).__name__}")
    text = value.strip()
    kind, separator, tail = text.rpartition("-")
    if not separator or not _HEX32_RE.match(tail) or kind not in tuple(kinds):
        raise BadIdentifier(
            f"id {value!r} is not of stable_id shape '<kind>-<32 lowercase hex>' "
            f"for kinds {list(kinds)}"
        )
    return text


def derived_value_id(inputs_digest: str, kind: str = VALUE_ID_KIND) -> str:
    """``stable_id`` over the digest — the only way an id enters this module."""
    return validate_stable_id(stable_id(kind, inputs_digest), kinds=(kind,))


# --------------------------------------------------------------------------- #
# Model restatement text.
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Restatement:
    """The outcome of asking a model to repeat a code-computed number."""

    accepted: bool
    value: "BusinessValue"
    stated_text: str = ""
    expected_text: str = ""
    reason: str = ""

    @property
    def mismatch(self) -> bool:
        return not self.accepted


def normalize_restatement(text: object) -> str | None:
    """Reduce model prose to a bare fixed-decimal number, or ``None``.

    Normalization removes *presentation* noise only: markdown emphasis,
    punctuation, thousands separators, an ISO currency code or symbol, and
    connective words drawn from a closed list.  It never repairs a number, so
    each of these comes back ``None`` and the caller records a mismatch:

    * an approximation hedge ("about", "roughly", "approx", ``~``);
    * a minor-unit spelling ("696 cents"), because re-scaling is not restating;
    * two candidate numbers in one string;
    * a decimal comma or any other unexplained leftover word.
    """
    if not isinstance(text, str):
        return None
    lowered = text.lower()
    if any(hedge in lowered for hedge in _HEDGE_TOKENS):
        return None
    if "cent" in lowered:
        return None
    numbers = _NUMBER_SCAN_RE.findall(text)
    if len(numbers) != 1:
        return None
    token = numbers[0]
    residue = text.replace(token, " ", 1)
    residue = _CONNECTIVE_RE.sub(" ", residue)
    for code in _CURRENCY_TOKENS:
        residue = re.sub(re.escape(code), " ", residue, flags=re.I)
    for noise in _INERT_CHARS + "$\u20ac\u00a3\u00a2=~()[]{}<>!?:;.-+*/\\|":
        residue = residue.replace(noise, " ")
    if re.search(r"[A-Za-z\d]", residue):
        return None
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|[+-]\d{1,3}(?:,\d{3})+(?:\.\d+)?", token.lstrip("+")):
        token = token.replace(",", "")
    if not _PLAIN_NUMBER_RE.match(token):
        return None
    return token


# --------------------------------------------------------------------------- #
# Result coercion: the formula's declared scale, never an inference.
# --------------------------------------------------------------------------- #
def _coerce(result_text: str, spec: FormulaSpec, places: int) -> tuple[int | None, str]:
    """``(money_cents, quantity)`` from a formula result string."""
    if spec.result_kind == "quantity":
        return None, result_text
    if spec.result_kind != "money":  # pragma: no cover - catalog is closed
        raise NonExactInputError(f"unknown result kind {spec.result_kind!r}")
    if spec.result_scale == "minor":
        if places != 0:
            raise NonExactInputError(
                f"{spec.name} yields integer minor units; places must be 0, got {places}"
            )
        cents = integer_of(result_text, "result")
        return cents, cents_to_usd(cents)
    if spec.result_scale != "major":  # pragma: no cover - catalog is closed
        raise NonExactInputError(f"unknown result scale {spec.result_scale!r}")
    if places != _CENTS_PER_MAJOR:
        raise NonExactInputError(
            f"{spec.name} yields major units; places must be {_CENTS_PER_MAJOR}, got {places}"
        )
    cents = usd_to_cents(result_text)
    return cents, cents_to_usd(cents)


def _stated(value: "BusinessValue") -> str:
    return value.quantity


def digest_payload(
    *,
    formula: str,
    inputs: Mapping[str, str],
    places: int,
    rounding: str,
    unit: str,
    currency: str,
    as_of: str,
    result_kind: str,
    effective_from: str | None = None,
) -> dict[str, object]:
    """The exact shape a value's identity is computed from."""
    return {
        "schema_version": BUSINESS_VALUE_SCHEMA_VERSION,
        "computed_by": formula,
        "inputs": {key: inputs[key] for key in sorted(inputs)},
        "places": places,
        "rounding": rounding,
        "unit": unit,
        "currency": currency,
        "as_of": as_of,
        "effective_from": effective_from,
        "result_kind": result_kind,
    }


# --------------------------------------------------------------------------- #
# The value object.
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class BusinessValue:
    """A business number the code computed and can re-compute on demand.

    Construction is the enforcement point.  ``__post_init__`` re-runs the named
    catalog formula over the stored ``inputs`` and refuses the object unless the
    stated ``money_cents``/``quantity`` are exactly what that recomputation
    yields — so a value that disagrees with its own inputs cannot exist.
    ``inputs_digest`` and ``value_id`` are likewise re-derived and compared, which
    makes digest and id forgery unrepresentable too.
    """

    money_cents: int | None
    quantity: str
    unit: str
    currency: str
    as_of: datetime
    computed_by: str
    inputs_digest: str
    provenance: str
    formula: str
    inputs: tuple[tuple[str, str], ...] = ()
    places: int = 0
    rounding: str = ""
    result_kind: str = "money"
    effective_from: str | None = None
    value_id: str = ""
    mismatch: str = ""
    claim_source: str = ""
    schema_version: int = field(default=BUSINESS_VALUE_SCHEMA_VERSION, compare=False)

    def __post_init__(self) -> None:
        if self.schema_version != BUSINESS_VALUE_SCHEMA_VERSION:
            raise BusinessValueError(f"schema_version must be {BUSINESS_VALUE_SCHEMA_VERSION}")
        if self.provenance not in PROVENANCES:
            raise BusinessValueError(f"provenance must be one of {list(PROVENANCES)}")
        if not isinstance(self.as_of, datetime):
            raise AmbiguousTimestampError(
                f"as_of must be a datetime from boundary_datetime, not {type(self.as_of).__name__}"
            )
        if self.as_of.tzinfo is None or self.as_of.utcoffset() != timedelta(0):
            raise AmbiguousTimestampError("as_of must be tz-aware UTC")
        object.__setattr__(self, "as_of", self.as_of.replace(microsecond=0))
        if not isinstance(self.unit, str) or not self.unit.strip():
            raise BusinessValueError("unit is required")
        if self.result_kind not in ("money", "quantity"):
            raise BusinessValueError(f"unknown result kind {self.result_kind!r}")
        _check_currency(self.currency, result_kind=self.result_kind)
        if not isinstance(self.formula, str) or not self.formula.strip():
            raise BusinessValueError("formula is required")
        if not isinstance(self.value_id, str) or not self.value_id:
            raise BadIdentifier("value_id is required; build with compute_value()/vendor_claim()")
        if self.provenance == PROVENANCE_SELF_REPORTED:
            if self.inputs:
                raise BusinessValueError(
                    "a self-reported value must not carry formula inputs it never ran"
                )
            validate_stable_id(self.value_id, kinds=(CLAIM_ID_KIND,))
            if not self.claim_source.strip():
                raise BusinessValueError("a self-reported value must name its claim source")
            if self.money_cents is not None:
                _check_cents(self.money_cents)
            return
        if self.result_kind == "money" and self.money_cents is None:
            raise BusinessValueError("a computed money value must carry money_cents")
        if self.result_kind == "quantity" and self.money_cents is not None:
            raise BusinessValueError("a quantity value must not carry money_cents")
        if self.money_cents is not None:
            _check_cents(self.money_cents)
        if not _DOTTED_PATH_RE.match(self.computed_by or ""):
            raise BadIdentifier(
                f"computed_by must be a dotted function path, got {self.computed_by!r}"
            )
        if not self.computed_by.startswith(CATALOG_PREFIX):
            raise BadIdentifier(
                f"computed_by {self.computed_by!r} is outside the closed catalog "
                f"prefix {CATALOG_PREFIX!r}; a private function may not mint a value"
            )
        spec = resolve(self._formula_name())
        if self.computed_by != spec.qualified_name:
            raise BadIdentifier(
                f"computed_by {self.computed_by!r} does not name the formula that "
                f"produced this value ({spec.qualified_name!r})"
            )
        if self.result_kind != spec.result_kind:
            raise BadIdentifier(
                f"result_kind {self.result_kind!r} disagrees with {spec.name}'s "
                f"{spec.result_kind!r}"
            )
        policy = as_policy(self.rounding)
        object.__setattr__(self, "rounding", policy.value)
        inputs = self.inputs_dict()
        authoritative = spec.evaluate(**inputs, rounding=policy.value, places=self.places)
        cents, quantity = _coerce(authoritative, spec, self.places)
        if (cents, quantity) != (self.money_cents, self.quantity):
            raise RecomputationMismatch(
                f"stated {self.quantity}/{self.money_cents} but {spec.name} over "
                f"{inputs} at {policy.value} is {quantity}/{cents}"
            )
        payload = digest_payload(
            formula=spec.qualified_name,
            inputs=inputs,
            places=self.places,
            rounding=policy.value,
            unit=self.unit,
            currency=self.currency,
            as_of=as_utc_text(self.as_of),
            result_kind=self.result_kind,
            effective_from=self.effective_from,
        )
        if self.inputs_digest != canonical_digest(payload):
            raise RecomputationMismatch("inputs_digest does not cover these inputs")
        if self.value_id != derived_value_id(self.inputs_digest):
            raise BadIdentifier("value_id is not stable_id over inputs_digest")

    # -- reading ------------------------------------------------------------ #
    def inputs_dict(self) -> dict[str, str]:
        return {key: value for key, value in self.inputs}

    def _formula_name(self) -> str:
        return self.computed_by.rpartition(".")[2]

    @property
    def spec(self) -> FormulaSpec:
        return resolve(self._formula_name())

    @property
    def is_money(self) -> bool:
        return self.result_kind == "money"

    @property
    def code_provenance(self) -> bool:
        return self.provenance in VERIFIED_PROVENANCES

    @property
    def canonical_text(self) -> str:
        """The only string a model may reproduce verbatim to restate this value."""
        return self.quantity

    @property
    def display(self) -> str:
        if self.is_money:
            return f"{self.currency} {self.quantity}" if self.currency else self.quantity
        return f"{self.quantity} {self.unit}"

    def as_minor_units(self) -> int:
        if not self.is_money or self.money_cents is None:
            raise BusinessValueError("this value is a quantity, not money")
        return self.money_cents

    def as_usd(self) -> str:
        """Major-unit text via ``li.hz.values.cents_to_usd`` (never re-derived here)."""
        return cents_to_usd(self.as_minor_units())

    # -- re-verification ---------------------------------------------------- #
    def recomputed(self) -> "BusinessValue":
        """A fresh ``provenance='code'`` value built from this value's own inputs."""
        if self.provenance == PROVENANCE_SELF_REPORTED:
            raise ProvenanceRefused("a self-reported claim has no inputs to recompute")
        return compute_value(
            self._formula_name(),
            self.inputs_dict(),
            rounding=self.rounding,
            unit=self.unit,
            currency=self.currency,
            as_of=self.as_of,
            places=self.places,
            effective_from=self.effective_from,
        )

    def verify(self) -> "BusinessValue":
        """Return self while the recomputation still agrees; raise otherwise."""
        fresh = self.recomputed()
        if (
            fresh.money_cents != self.money_cents
            or fresh.quantity != self.quantity
            or fresh.inputs_digest != self.inputs_digest
            or fresh.value_id != self.value_id
        ):
            raise RecomputationMismatch(
                f"recomputation disagrees: {fresh.quantity} != {_stated(self)}"
            )
        return self

    # -- persistence -------------------------------------------------------- #
    def to_record(self) -> dict[str, object]:
        """The persisted shape; :meth:`from_record` re-derives every number."""
        return {
            "schema_version": self.schema_version,
            "money_cents": self.money_cents,
            "quantity": self.quantity,
            "unit": self.unit,
            "currency": self.currency,
            "as_of": self.as_of.isoformat(),
            "computed_by": self.computed_by,
            "inputs_digest": self.inputs_digest,
            "provenance": self.provenance,
            "formula": self.formula,
            "inputs": [list(pair) for pair in self.inputs],
            "places": self.places,
            "rounding": self.rounding,
            "result_kind": self.result_kind,
            "effective_from": self.effective_from,
            "value_id": self.value_id,
            "mismatch": self.mismatch,
            "claim_source": self.claim_source,
        }

    to_public_dict = to_record

    @classmethod
    def from_record(cls, record: Mapping[str, object]) -> "BusinessValue":
        """Rehydrate while recomputing: a tampered stored record is refused.

        OmniHorizon's ``deterministic_recompute`` stage refuses rather than
        repairs, and so does this: the stored number is compared with the number
        the stored inputs produce and any disagreement raises.  Identity fields
        (``inputs_digest``, ``value_id``) are never trusted from the record at
        all, and neither is ``provenance`` — a record that *claims* to have been
        model-restated comes back as ``code`` because a restatement event is not
        self-attesting evidence.
        """
        if not isinstance(record, Mapping):
            raise BusinessValueError("record must be a mapping")
        version = record.get("schema_version", BUSINESS_VALUE_SCHEMA_VERSION)
        if version != BUSINESS_VALUE_SCHEMA_VERSION:
            raise BusinessValueError(f"unsupported schema_version {version!r}")
        provenance = record.get("provenance")
        if provenance not in PROVENANCES:
            raise BusinessValueError(
                f"record provenance {provenance!r} is not one of {list(PROVENANCES)}"
            )
        raw_inputs = record.get("inputs") or ()
        if isinstance(raw_inputs, Mapping):
            pairs = {str(key): str(value) for key, value in raw_inputs.items()}
        else:
            pairs = {str(pair[0]): str(pair[1]) for pair in raw_inputs}
        if provenance == PROVENANCE_SELF_REPORTED:
            value: BusinessValue = vendor_claim(
                record.get("quantity"),
                unit=record.get("unit") or "",
                currency=record.get("currency") or "",
                as_of=record.get("as_of"),
                source=record.get("claim_source") or "",
                formula=record.get("formula") or "",
                places=record.get("places", _CENTS_PER_MAJOR),
                result_kind=record.get("result_kind") or "money",
            )
        else:
            value = compute_value(
                str(record.get("computed_by", "")).rpartition(".")[2],
                pairs,
                rounding=record.get("rounding"),
                unit=record.get("unit") or "",
                currency=record.get("currency") or "",
                as_of=record.get("as_of"),
                places=record.get("places", 0),
                effective_from=record.get("effective_from"),
            )
        for key in _RECORD_KEYS:
            if key not in record:
                continue
            stored = record[key]
            actual = getattr(value, key)
            if key == "as_of":
                actual = as_utc_text(actual)
                stored = as_utc_text(stored)
            if key == "inputs":
                stored = sorted((str(p[0]), str(p[1])) for p in (pairs.items() if isinstance(raw_inputs, Mapping) else raw_inputs))
                actual = sorted(value.inputs)
            if stored != actual:
                raise RecomputationMismatch(
                    f"record field {key!r} states {stored!r} but its own inputs "
                    f"recompute to {actual!r}"
                )
        return value


#: Stored fields that must match the value's own recomputation on rehydration.
#: ``provenance`` and ``mismatch`` are deliberately absent: a restatement event is
#: not self-attesting evidence, so it is re-derived rather than believed.
_RECORD_KEYS: tuple[str, ...] = (
    "money_cents",
    "quantity",
    "unit",
    "currency",
    "as_of",
    "computed_by",
    "inputs_digest",
    "formula",
    "inputs",
    "places",
    "rounding",
    "result_kind",
    "effective_from",
    "value_id",
)


def _check_cents(cents: object) -> None:
    parsed = integer_of(cents, "money_cents")
    if abs(parsed) > MAX_MONEY_CENTS:
        raise BusinessValueError(f"money_cents exceeds the {MAX_MONEY_CENTS} bound")


def _check_currency(currency: object, *, result_kind: str) -> None:
    if result_kind != "money":
        if currency not in ("", None):
            raise BusinessValueError("only money results may carry a currency")
        return
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise BusinessValueError(f"currency must be a 3-letter code, got {currency!r}")
    try:
        # li/hz/values.money owns the supported *codes*; this module adds the
        # ScopeStamp rule that a minor-unit exponent is looked up, never assumed.
        money(0, currency=currency)
    except BusinessValueError as exc:
        raise BusinessValueError(f"unsupported currency {currency!r}: {exc}") from exc
    places = CURRENCY_MINOR_PLACES.get(currency)
    if places is None:
        raise BusinessValueError(
            f"currency {currency!r} has no declared minor-unit exponent; refusing to guess it"
        )
    if places != _CENTS_PER_MAJOR:
        raise BusinessValueError(
            f"currency {currency!r} has {places} minor-unit decimal places but "
            f"li.hz.values.MONEY_SCALE fixes every money_cents at {_CENTS_PER_MAJOR}; "
            "this lane cannot represent it yet (values.py must gain a per-currency scale)"
        )


# --------------------------------------------------------------------------- #
# Constructor paths — every one of them computes.
# --------------------------------------------------------------------------- #
def compute_value(
    formula: str,
    inputs: Mapping[str, object],
    *,
    rounding: object,
    unit: str,
    currency: str = "",
    as_of: object,
    places: object = None,
    effective_from: object = None,
    provenance: str = PROVENANCE_CODE,
) -> BusinessValue:
    """The one real constructor: run a catalog formula, record what it produced.

    ``formula`` names a closed catalog entry and ``inputs`` its parameters; the
    returned value *stores the inputs*, so any later reader can re-run it.
    """
    if provenance != PROVENANCE_CODE:
        raise BusinessValueError(
            f"compute_value only mints {PROVENANCE_CODE!r}; {provenance!r} is granted "
            "by restate_model_output() after an exact restatement is observed, never "
            "by the caller"
        )
    spec = resolve(formula)
    if not isinstance(inputs, Mapping):
        raise BusinessValueError("inputs must be a mapping")
    unknown = sorted(str(key) for key in inputs if str(key) not in spec.params)
    if unknown:
        raise NonExactInputError(f"{spec.name}: undeclared parameter(s) {unknown}")
    policy = as_policy(rounding)
    resolved_places = spec.places if places is None else integer_of(places, "places", non_negative=True)
    clean = spec.normalize(**inputs)
    result_text = spec.evaluate(**clean, rounding=policy.value, places=resolved_places)
    cents, quantity = _coerce(result_text, spec, resolved_places)
    stamp = boundary_datetime(as_of, field_name="as_of")
    effective = (
        None if effective_from is None else as_utc_text(effective_from, field_name="effective_from")
    )
    payload = digest_payload(
        formula=spec.qualified_name,
        inputs=clean,
        places=resolved_places,
        rounding=policy.value,
        unit=unit,
        currency=currency,
        as_of=as_utc_text(stamp),
        result_kind=spec.result_kind,
        effective_from=effective,
    )
    digest = canonical_digest(payload)
    return BusinessValue(
        money_cents=cents,
        quantity=quantity,
        unit=unit,
        currency=currency,
        as_of=stamp,
        computed_by=spec.qualified_name,
        inputs_digest=digest,
        provenance=provenance,
        formula=spec.expression(**clean, rounding=policy.value, places=resolved_places),
        inputs=tuple(sorted(clean.items())),
        places=resolved_places,
        rounding=policy.value,
        result_kind=spec.result_kind,
        effective_from=effective,
        value_id=derived_value_id(digest),
    )


def vendor_claim(
    stated: object,
    *,
    unit: str,
    as_of: object,
    source: str,
    formula: str,
    currency: str = "",
    places: object = _CENTS_PER_MAJOR,
    result_kind: str = "money",
) -> BusinessValue:
    """A vendor- or model-supplied number: tagged ``self_reported`` and inert.

    This path runs no formula *by design*, which is exactly why
    :func:`require_code_provenance` refuses it.  It records who said the number
    and never that anything checked it.
    """
    if result_kind not in ("money", "quantity"):
        raise BusinessValueError(f"unknown result kind {result_kind!r}")
    if not isinstance(source, str) or not source.strip():
        raise BusinessValueError("a claim must name its source")
    if isinstance(stated, bool) or not isinstance(stated, (str, int, Decimal)):
        raise BusinessValueError(
            f"a claim must be stated as an exact number, not {type(stated).__name__}"
        )
    text = str(stated).strip().replace(",", "")
    if not _PLAIN_NUMBER_RE.match(text):
        raise BusinessValueError(f"stated claim {stated!r} is not a plain exact number")
    resolved_places = integer_of(places, "places", non_negative=True)
    if result_kind == "money":
        if resolved_places not in (0, _CENTS_PER_MAJOR):
            raise NonExactInputError("a money claim must be stated at 0 or 2 places")
        cents, quantity = _coerce_claim(text, places=resolved_places, currency=currency)
    else:
        cents = None
        quantity = fixed_string(decimal_of(text, "stated"), resolved_places, RoundingPolicy.HALF_UP)
        if decimal_of(quantity, "rendered") != decimal_of(text, "stated"):
            # A claim may be unverified but never re-scaled: "7.004" at 2 places
            # would turn a vendor's own number into a different vendor's number.
            raise NonExactInputError(
                f"claim {text!r} cannot be rendered at {resolved_places} place(s) exactly"
            )
    stamp = boundary_datetime(as_of, field_name="as_of")
    payload = digest_payload(
        formula=f"claim:{source.strip()}",
        inputs={"stated": quantity},
        places=resolved_places,
        rounding="",
        unit=unit,
        currency=currency,
        as_of=as_utc_text(stamp),
        result_kind=result_kind,
    )
    digest = canonical_digest(payload)
    return BusinessValue(
        money_cents=cents,
        quantity=quantity,
        unit=unit,
        currency=currency,
        as_of=stamp,
        computed_by="claim." + re.sub(r"[^A-Za-z0-9._-]+", "_", source.strip()),
        inputs_digest=digest,
        provenance=PROVENANCE_SELF_REPORTED,
        formula=formula,
        inputs=(),
        places=resolved_places,
        rounding="",
        result_kind=result_kind,
        value_id=derived_value_id(digest, kind=CLAIM_ID_KIND),
        claim_source=source.strip(),
    )


def _coerce_claim(text: str, *, places: int, currency: str) -> tuple[int, str]:
    """Read a claimed money number in the scale the claim itself declares."""
    if places == 0:
        cents = integer_of(text, "stated")
        return cents, cents_to_usd(cents)
    checked = money(text, currency=currency or "USD", exact=True)
    return checked, cents_to_usd(checked)


# --------------------------------------------------------------------------- #
# The gate.
# --------------------------------------------------------------------------- #
def require_code_provenance(
    value: object,
    *,
    allow_restated: bool = True,
    context: str = "business answer",
) -> BusinessValue:
    """Refuse anything whose source is a claim rather than a computation."""
    if not isinstance(value, BusinessValue):
        raise ProvenanceRefused(f"{context}: only a BusinessValue may pass the gate")
    if value.provenance == PROVENANCE_SELF_REPORTED:
        raise ProvenanceRefused(
            f"{context}: value {value.value_id} is self_reported"
            + (f" (source {value.claim_source!r})" if value.claim_source else "")
            + "; recompute it from a catalog formula instead"
        )
    if not allow_restated and value.provenance != PROVENANCE_CODE:
        raise ProvenanceRefused(
            f"{context}: value {value.value_id} is {value.provenance} and this gate "
            "accepts code provenance only"
        )
    value.verify()
    return value


def require_all_code_provenance(
    values: Sequence[BusinessValue], **kw
) -> tuple[BusinessValue, ...]:
    """All-or-nothing gate: one claim in a batch refuses the batch."""
    return tuple(require_code_provenance(value, **kw) for value in values)


# --------------------------------------------------------------------------- #
# Model restatement (requirement 2).
# --------------------------------------------------------------------------- #
def from_model_output(text: object, expected: BusinessValue) -> BusinessValue:
    """Let a model *repeat* a code-computed value, never replace it.

    Returns ``expected`` either way.  The only thing a correct restatement buys is
    the ``model_restated`` provenance; an incorrect one is recorded on the value
    as ``mismatch`` while the number stays the code's.  Use
    :func:`restate_model_output` when the caller wants the full verdict.
    """
    return restate_model_output(text, expected).value


def restate_model_output(text: object, expected: BusinessValue) -> Restatement:
    """:func:`from_model_output` with the verdict exposed."""
    if not isinstance(expected, BusinessValue):
        raise ProvenanceRefused(
            "a model restatement must be checked against a code-computed BusinessValue"
        )
    if expected.provenance == PROVENANCE_SELF_REPORTED:
        raise ProvenanceRefused(
            f"value {expected.value_id} is self_reported; a model repeating a claim "
            "does not make it computed"
        )
    authoritative = expected.recomputed()
    normalized = normalize_restatement(text)
    if normalized is None:
        return Restatement(
            accepted=False,
            value=replace(expected, mismatch=f"MODEL_TEXT_NOT_EXACT: {str(text)[:200]!r}"),
            stated_text="" if text is None else str(text)[:200],
            expected_text=authoritative.canonical_text,
            reason="MODEL_TEXT_NOT_EXACT",
        )
    if normalized != authoritative.canonical_text:
        return Restatement(
            accepted=False,
            value=replace(
                expected,
                mismatch=(
                    f"MODEL_NUMBER_DISAGREES: stated {normalized} "
                    f"expected {authoritative.canonical_text}"
                ),
            ),
            stated_text=normalized,
            expected_text=authoritative.canonical_text,
            reason="MODEL_NUMBER_DISAGREES",
        )
    return Restatement(
        accepted=True,
        value=replace(expected, provenance=PROVENANCE_MODEL_RESTATED, mismatch=""),
        stated_text=normalized,
        expected_text=authoritative.canonical_text,
        reason="RESTATED_EXACTLY",
    )


# --------------------------------------------------------------------------- #
# ``--ai-degraded`` business context (requirement 4).
# --------------------------------------------------------------------------- #
def normalize_mode(mode: object) -> str:
    """Map a requested mode onto the closed set; ``--ai-degraded`` included."""
    if not isinstance(mode, str):
        raise InvalidMode(f"mode must be a str, got {type(mode).__name__}")
    text = mode.strip().lower().replace("_", "-")
    if text in ("ai", "ai-lane", "normal"):
        return MODE_AI
    if text in ("ai-degraded", "degraded", "no-ai"):
        return MODE_AI_DEGRADED
    raise InvalidMode(f"mode must be one of {list(BUSINESS_MODES)}, got {mode!r}")


def mode_from_argv(argv: Sequence[str], *, flag: str = "--ai-degraded") -> str:
    """The flag a CLI passes in; its absence means the AI lane is available."""
    return MODE_AI_DEGRADED if flag in tuple(argv) else MODE_AI


@dataclass(frozen=True)
class AnswerRecord:
    """What a business answer cost, and whether prose influenced it."""

    mode: str
    value: BusinessValue
    model_text_ignored: bool = False
    restatement_reason: str = ""


@dataclass(frozen=True)
class BusinessContext:
    """Ask a business question; the number always comes from the catalog.

    ``mode="ai_degraded"`` ignores any supplied model text entirely — it is not
    normalized, not compared, not recorded as a restatement — so the degraded
    answer and the normal answer are the *same value* for the same inputs.
    """

    mode: str = MODE_AI

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", normalize_mode(self.mode))

    @property
    def ai_degraded(self) -> bool:
        return self.mode == MODE_AI_DEGRADED

    @property
    def ai_lane_available(self) -> bool:
        return not self.ai_degraded

    def answer(
        self,
        formula: str,
        inputs: Mapping[str, object],
        *,
        rounding: object,
        unit: str,
        currency: str = "",
        as_of: object,
        places: object = None,
        model_text: object = None,
        effective_from: object = None,
    ) -> BusinessValue:
        return self.explain(
            formula,
            inputs,
            rounding=rounding,
            unit=unit,
            currency=currency,
            as_of=as_of,
            places=places,
            model_text=model_text,
            effective_from=effective_from,
        ).value

    def explain(
        self,
        formula: str,
        inputs: Mapping[str, object],
        *,
        rounding: object,
        unit: str,
        currency: str = "",
        as_of: object,
        places: object = None,
        model_text: object = None,
        effective_from: object = None,
    ) -> AnswerRecord:
        value = compute_value(
            formula,
            inputs,
            rounding=rounding,
            unit=unit,
            currency=currency,
            as_of=as_of,
            places=places,
            effective_from=effective_from,
        )
        if self.ai_degraded:
            return AnswerRecord(
                mode=self.mode,
                value=value,
                model_text_ignored=model_text is not None,
                restatement_reason="AI_LANE_UNAVAILABLE"
                if model_text is not None
                else "DEGRADED_CODE_ONLY",
            )
        if model_text is None:
            return AnswerRecord(mode=self.mode, value=value)
        outcome = restate_model_output(model_text, value)
        return AnswerRecord(mode=self.mode, value=outcome.value, restatement_reason=outcome.reason)

    def days_between(self, start: object, end: object) -> int:
        """Calendar-day proration input, identical in both modes."""
        return whole_days_between(start, end)

    def prorate(
        self,
        *,
        amount_cents: object,
        period_start: object,
        period_end: object,
        usage_start: object,
        usage_end: object,
        rounding: object,
        currency: str = "USD",
        as_of: object,
    ) -> BusinessValue:
        """Proration wired to calendar days, never to hour arithmetic."""
        period_days = whole_days_between(period_start, period_end)
        used_days = whole_days_between(usage_start, usage_end)
        if used_days > period_days:
            raise AmbiguousTimestampError("usage window exceeds the billing period")
        return compute_value(
            "proration_by_day",
            {
                "amount_cents": amount_cents,
                "days_in_period": period_days,
                "days_used": used_days,
            },
            rounding=rounding,
            unit="cent",
            currency=currency,
            as_of=as_of,
        )


__all__ = [
    "BUSINESS_MODES",
    "BUSINESS_VALUE_SCHEMA_VERSION",
    "AnswerRecord",
    "AmbiguousTimestampError",
    "BadIdentifier",
    "BusinessContext",
    "BusinessValue",
    "BusinessValueError",
    "CATALOG_PREFIX",
    "CLAIM_ID_KIND",
    "CURRENCY_MINOR_PLACES",
    "EXPLICIT_UTC",
    "InvalidMode",
    "MAX_MONEY_CENTS",
    "MODE_AI",
    "MODE_AI_DEGRADED",
    "NonExactInputError",
    "OPERATOR_ZONE",
    "PROVENANCES",
    "PROVENANCE_CODE",
    "PROVENANCE_MODEL_RESTATED",
    "PROVENANCE_SELF_REPORTED",
    "Provenance",
    "ProvenanceRefused",
    "RecomputationMismatch",
    "Restatement",
    "RoundingPolicy",
    "UnknownFormulaError",
    "VERIFIED_PROVENANCES",
    "VALUE_ID_KIND",
    "as_utc_text",
    "boundary_datetime",
    "compute_value",
    "derived_value_id",
    "digest_payload",
    "from_model_output",
    "mode_from_argv",
    "normalize_mode",
    "normalize_restatement",
    "require_all_code_provenance",
    "require_code_provenance",
    "restate_model_output",
    "validate_stable_id",
    "vendor_claim",
    "whole_days_between",
]
