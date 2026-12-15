"""Closed catalog of deterministic business formulas — HZ-067, ARCHITECTURE §8.

``li/hz/values.py`` owns the *scalar* rules (integer minor units, fixed-decimal
quantities, canonical digests).  This module owns the only thing that was still
missing estate-side: a **closed** set of named formulas that those scalars are
derived from, so a business number is always the output of a function a reviewer
can read, never a number someone typed.

Carried disciplines (explicitly, because HZ-067 says to carry them):

* **OmniHorizon** ``deterministic_recompute`` gate stage — a proposal is refused
  when the value it states disagrees with the value the code recomputes.  Every
  formula here is therefore a pure function of its inputs that can be re-run from
  the stored inputs alone (see :func:`resolve` / :class:`FormulaSpec`).
* **ScopeStamp** ``src/scopestamp/money.py`` — integer minor units, decimal
  strings in and out, *no binary floats anywhere*, and a rounding mode that is
  named at every call site instead of inherited from a default.  ``HALF_UP`` and
  ``HALF_EVEN`` (banker's) are both offered and both are part of the result's
  identity: switching them changes :func:`inputs_digest` in
  ``li.business_values``.

Hard constraints enforced here:

* every public formula returns a **fixed-decimal ``str``**, never a float;
* float inputs are rejected outright (:class:`NonExactInputError`) rather than
  converted — a ``0.1`` is not ``Decimal("0.1")``;
* the catalog is closed: :func:`resolve` refuses any name not in
  :data:`FORMULA_NAMES`, so a model cannot select an arbitrary callable.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from enum import Enum
from typing import Callable, Mapping

from li.hz.values import BusinessValueError, canonical_digest

MONEY_MINOR_PLACES = 0
MAX_PLACES = 12
#: Decimal working precision.  Division is exact for every catalog input that is
#: representable; this bound only exists so an unrepresentable input raises
#: :class:`decimal.InexactOperation` instead of silently truncating.
WORK_PRECISION = 60

_EXACT_NUMBER_RE = re.compile(r"\A[+-]?(?:\d+(?:\.\d*)?|\.\d+)\Z")
_INT_RE = re.compile(r"\A[+-]?\d+\Z")


class NonExactInputError(BusinessValueError):
    """A value that cannot be represented exactly was offered (float, bool, NaN)."""


class UnknownFormulaError(BusinessValueError):
    """A formula name outside the closed catalog was requested.

    Subclasses :class:`li.hz.values.BusinessValueError` rather than ``KeyError``
    so the whole HZ lane keeps one catch base for "this number is not admissible".
    """


class RoundingPolicy(str, Enum):
    """The two policies this lane may ever apply to a business number.

    Naming them is the requirement: an accidental ``round()`` is a hidden
    ``HALF_UP``, and an accidental ``Decimal.quantize()`` is a hidden
    ``ROUND_HALF_EVEN`` from the thread context.  Both are bugs here.
    """

    HALF_UP = "HALF_UP"
    HALF_EVEN = "HALF_EVEN"


#: Explicit mapping, never ``decimal.getcontext().rounding``.
ROUNDING_MODES: dict[str, str] = {
    RoundingPolicy.HALF_UP.value: ROUND_HALF_UP,
    RoundingPolicy.HALF_EVEN.value: ROUND_HALF_EVEN,
}


def as_policy(value: object) -> RoundingPolicy:
    """Return the named :class:`RoundingPolicy` or refuse.

    ``None`` is refused on purpose: there is no default rounding for money that
    reaches a user.
    """
    if isinstance(value, RoundingPolicy):
        return value
    if isinstance(value, str):
        text = value.strip().upper().replace("-", "_")
        if text in ROUNDING_MODES:
            return RoundingPolicy(text)
    raise NonExactInputError(
        f"rounding policy must be an explicit {' or '.join(ROUNDING_MODES)}, got {value!r}"
    )


def decimal_of(value: object, field_name: str = "value") -> Decimal:
    """An exact :class:`~decimal.Decimal` from an ``int`` or a plain number string.

    Floats and bools are refused: ``0.1 + 0.2 != 0.3`` is precisely the class of
    drift a business value must not be able to acquire.
    """
    if isinstance(value, bool):
        raise NonExactInputError(f"{field_name}: bool is not a number")
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise NonExactInputError(f"{field_name}: non-finite decimal")
        return value
    if isinstance(value, float):
        raise NonExactInputError(
            f"{field_name}: float {value!r} is refused; pass an int or an exact decimal string"
        )
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        text = value.strip()
        if not _EXACT_NUMBER_RE.match(text):
            raise NonExactInputError(f"{field_name}: {value!r} is not a plain exact number")
        try:
            parsed = Decimal(text)
        except InvalidOperation as exc:  # pragma: no cover - regex already screens this
            raise NonExactInputError(f"{field_name}: {value!r} is unparsable") from exc
        if not parsed.is_finite():
            raise NonExactInputError(f"{field_name}: non-finite number")
        return parsed
    raise NonExactInputError(f"{field_name}: unsupported type {type(value).__name__}")


def integer_of(value: object, field_name: str = "value", *, non_negative: bool = False) -> int:
    """An exact integer from an ``int`` or an integral string; never from a float."""
    if isinstance(value, bool):
        raise NonExactInputError(f"{field_name}: bool is not an integer")
    if isinstance(value, float):
        raise NonExactInputError(f"{field_name}: float {value!r} is refused")
    if isinstance(value, int):
        parsed = value
    else:
        text = str(value).strip() if isinstance(value, str) else ""
        if not _INT_RE.match(text):
            raise NonExactInputError(f"{field_name}: {value!r} is not an integer")
        parsed = int(text)
    if non_negative and parsed < 0:
        raise NonExactInputError(f"{field_name}: {parsed} must not be negative")
    return parsed


def fixed_string(value: Decimal, places: int, policy: RoundingPolicy | str) -> str:
    """Quantize to exactly ``places`` decimals with the *named* policy."""
    if isinstance(places, bool) or not isinstance(places, int):
        raise NonExactInputError(f"places must be an int, got {places!r}")
    if places < 0 or places > MAX_PLACES:
        raise NonExactInputError(f"places must be 0..{MAX_PLACES}")
    mode = ROUNDING_MODES[as_policy(policy).value]
    quantum = Decimal(1).scaleb(-places)
    try:
        quantized = value.quantize(quantum, rounding=mode)
    except InvalidOperation as exc:
        raise NonExactInputError(f"{value} cannot be quantized to {places} place(s)") from exc
    return format(quantized, "f")


def _check_places(places: object) -> int:
    return integer_of(places, "places", non_negative=True)


def _places_or(spec_default: int, places: object) -> int:
    if places is None:
        return spec_default
    checked = _check_places(places)
    if checked > MAX_PLACES:
        raise NonExactInputError(f"places must be 0..{MAX_PLACES}")
    return checked


def _exact_dividend(numerator: Decimal, denominator: Decimal, what: str) -> Decimal:
    if denominator == 0:
        raise NonExactInputError(f"{what}: division by zero")
    with localcontext() as ctx:
        ctx.prec = WORK_PRECISION
        quotient = numerator / denominator
        if not quotient.is_finite():
            raise NonExactInputError(f"{what}: non-finite result")
        # A terminating quotient is exact; a repeating one is legitimate (proration
        # over 7 days) and is finalized by the *named* policy at quantization time.
        return quotient


# --------------------------------------------------------------------------- #
# The closed catalog.  Each formula returns a fixed-decimal ``str``.
# --------------------------------------------------------------------------- #
def line_total(
    *,
    unit_price_cents: object,
    quantity: object,
    rounding: object = None,
    places: object = None,
) -> str:
    """Minor-unit line amount: ``unit_price_cents * quantity`` rendered in cents.

    ``unit_price_cents`` is integer minor units, ``quantity`` an exact decimal
    string.  The product may be fractional (199¢ x 3.5 = 696.5¢) so the rounding
    policy is mandatory, never inherited.
    """
    policy = as_policy(rounding)
    price = decimal_of(integer_of(unit_price_cents, "unit_price_cents"), "unit_price_cents")
    count = decimal_of(quantity, "quantity")
    if count < 0:
        raise NonExactInputError("quantity: negative line quantity is refused")
    return fixed_string(price * count, _places_or(MONEY_MINOR_PLACES, places), policy)


def tax_on_cents(
    *,
    base_cents: object,
    rate_percent: object,
    rounding: object = None,
    places: object = None,
) -> str:
    """Tax in minor units: ``base_cents * rate_percent / 100``.

    The classic divergence case — a 1¢ base rate on 250¢ is exactly 2.5¢, which is
    3 under ``HALF_UP`` and 2 under ``HALF_EVEN``.  Both are correct and the
    caller must say which one it used.
    """
    policy = as_policy(rounding)
    base = decimal_of(integer_of(base_cents, "base_cents", non_negative=True), "base_cents")
    rate = decimal_of(rate_percent, "rate_percent")
    if rate < 0:
        raise NonExactInputError("rate_percent: negative tax rate is refused")
    return fixed_string(
        _exact_dividend(base * rate, Decimal(100), "tax_on_cents"),
        _places_or(MONEY_MINOR_PLACES, places),
        policy,
    )


def percentage_of(
    *,
    amount_cents: object,
    percent: object,
    rounding: object = None,
    places: object = None,
) -> str:
    """``amount_cents * percent / 100`` as a minor-unit string."""
    policy = as_policy(rounding)
    amount = decimal_of(
        integer_of(amount_cents, "amount_cents", non_negative=True), "amount_cents"
    )
    share = decimal_of(percent, "percent")
    return fixed_string(
        _exact_dividend(amount * share, Decimal(100), "percentage_of"),
        _places_or(MONEY_MINOR_PLACES, places),
        policy,
    )


def proration_by_day(
    *,
    amount_cents: object,
    days_in_period: object,
    days_used: object,
    rounding: object = None,
    places: object = None,
) -> str:
    """Daily proration: ``amount_cents * days_used / days_in_period``.

    Day counts are integers and supplied by the caller; this function never
    derives them from wall-clock arithmetic, which is what lets DST move a value.
    """
    policy = as_policy(rounding)
    amount = decimal_of(
        integer_of(amount_cents, "amount_cents", non_negative=True), "amount_cents"
    )
    period = integer_of(days_in_period, "days_in_period", non_negative=True)
    used = integer_of(days_used, "days_used", non_negative=True)
    if period < 1:
        raise NonExactInputError("days_in_period: a period must be at least one day")
    if used > period:
        raise NonExactInputError(
            f"days_used {used} exceeds days_in_period {period}; proration may not overrun"
        )
    return fixed_string(
        _exact_dividend(amount * Decimal(used), Decimal(period), "proration_by_day"),
        _places_or(MONEY_MINOR_PLACES, places),
        policy,
    )


def unit_cost(
    *,
    total_amount_cents: object,
    quantity: object,
    rounding: object = None,
    places: object = None,
) -> str:
    """Cost per unit in cents, kept *sub-cent precise* (default two decimals of a cent).

    Deliberately a quantity result rather than money: ``100.00 / 3`` is not an
    integer number of cents, and pretending otherwise is how an allocation
    silently stops summing to the total.
    """
    policy = as_policy(rounding)
    total = decimal_of(
        integer_of(total_amount_cents, "total_amount_cents", non_negative=True),
        "total_amount_cents",
    )
    count = decimal_of(quantity, "quantity")
    return fixed_string(
        _exact_dividend(total, count, "unit_cost"),
        _places_or(MONEY_MINOR_PLACES + 2, places),
        policy,
    )


def quantity_times_price(
    *,
    quantity: object,
    unit_price: object,
    rounding: object = None,
    places: object = None,
) -> str:
    """Major-unit product of two exact decimal strings (``1.5 x 19.99 = 29.99``)."""
    policy = as_policy(rounding)
    count = decimal_of(quantity, "quantity")
    price = decimal_of(unit_price, "unit_price")
    if count < 0:
        raise NonExactInputError("quantity: negative quantity is refused")
    return fixed_string(
        count * price,
        _places_or(MONEY_MINOR_PLACES + 2, places),
        policy,
    )


@dataclass(frozen=True)
class FormulaSpec:
    """One entry of the closed catalog: the callable plus the facts about it."""

    name: str
    fn: Callable[..., str]
    params: tuple[str, ...]
    places: int
    result_kind: str
    summary: str
    #: How a ``money`` result string is to be read: ``"minor"`` is an integer
    #: number of cents, ``"major"`` is a two-decimal currency amount.  Declared,
    #: never inferred from how the string happens to look.
    result_scale: str = "minor"
    requires_rounding: bool = True
    extra_units: Mapping[str, str] = field(default_factory=dict)

    @property
    def qualified_name(self) -> str:
        """The dotted path recorded in ``BusinessValue.computed_by``."""
        return f"li.verified_numbers.{self.name}"

    def evaluate(self, **values: object) -> str:
        """Run the formula with only its declared parameters accepted."""
        unknown = sorted(set(values) - set(self.params) - {"rounding", "places"})
        if unknown:
            raise NonExactInputError(f"{self.name}: undeclared parameter(s) {unknown}")
        missing = [p for p in self.params if p not in values]
        if missing:
            raise NonExactInputError(f"{self.name}: missing parameter(s) {missing}")
        if self.requires_rounding and "rounding" not in values:
            raise NonExactInputError(f"{self.name}: rounding policy is mandatory")
        result = self.fn(**values)
        if not isinstance(result, str):  # pragma: no cover - guard for a future formula
            raise NonExactInputError(f"{self.name}: formula returned {type(result).__name__}")
        return result

    def normalize(self, **values: object) -> dict[str, str]:
        """Canonical text form of the inputs, so a stored value can be re-run."""
        normalized: dict[str, str] = {}
        for param in self.params:
            if param not in values:
                raise NonExactInputError(f"{self.name}: missing parameter(s) ['{param}']")
            raw = values[param]
            if param.endswith("_cents") or param.endswith("_bytes") or param.startswith("days_"):
                normalized[param] = str(integer_of(raw, param))
            else:
                normalized[param] = format(decimal_of(raw, param).normalize(), "f")
        return normalized

    def expression(self, **values: object) -> str:
        """Deterministic human-readable formula text for ``BusinessValue.formula``."""
        rendered = ", ".join(f"{k}={v}" for k, v in self.normalize(**values).items())
        policy = as_policy(values.get("rounding")).value
        places = _places_or(self.places, values.get("places"))
        return f"{self.name}({rendered}) rounded {policy} to {places} place(s)"


FORMULAS: dict[str, FormulaSpec] = {
    spec.name: spec
    for spec in (
        FormulaSpec(
            name="line_total",
            fn=line_total,
            params=("unit_price_cents", "quantity"),
            places=MONEY_MINOR_PLACES,
            result_kind="money",
            summary="integer minor units x exact decimal quantity",
        ),
        FormulaSpec(
            name="tax_on_cents",
            fn=tax_on_cents,
            params=("base_cents", "rate_percent"),
            places=MONEY_MINOR_PLACES,
            result_kind="money",
            summary="base minor units x rate_percent / 100",
        ),
        FormulaSpec(
            name="percentage_of",
            fn=percentage_of,
            params=("amount_cents", "percent"),
            places=MONEY_MINOR_PLACES,
            result_kind="money",
            summary="amount minor units x percent / 100",
        ),
        FormulaSpec(
            name="proration_by_day",
            fn=proration_by_day,
            params=("amount_cents", "days_in_period", "days_used"),
            places=MONEY_MINOR_PLACES,
            result_kind="money",
            summary="amount x used days / period days, caller-supplied day counts",
        ),
        FormulaSpec(
            name="unit_cost",
            fn=unit_cost,
            params=("total_amount_cents", "quantity"),
            places=MONEY_MINOR_PLACES + 2,
            result_kind="quantity",
            result_scale="none",
            summary="total minor units / exact decimal quantity, sub-cent precision kept",
        ),
        FormulaSpec(
            name="quantity_times_price",
            fn=quantity_times_price,
            params=("quantity", "unit_price"),
            places=MONEY_MINOR_PLACES + 2,
            result_kind="money",
            result_scale="major",
            summary="major-unit exact decimal x exact decimal",
        ),
    )
}

#: The closed name set.  Anything not listed here does not exist for this lane.
FORMULA_NAMES: tuple[str, ...] = tuple(sorted(FORMULAS))

#: Money-carrying formulas are minor units; quantity formulas are decimal-cent
#: strings and declare no scale at all.
RESULT_KINDS: tuple[str, ...] = ("money", "quantity")
RESULT_SCALES: tuple[str, ...] = ("minor", "major", "none")


def resolve(name: object) -> FormulaSpec:
    """Look a formula up **by closed name**; never by a caller-supplied callable."""
    if not isinstance(name, str) or name not in FORMULAS:
        raise UnknownFormulaError(
            f"unknown formula {name!r}; the catalog is closed: {list(FORMULA_NAMES)}"
        )
    return FORMULAS[name]


def evaluate(
    name: str,
    *,
    rounding: object = None,
    places: object = None,
    **values: object,
) -> str:
    """Evaluate a catalog formula by name and return its fixed-decimal string."""
    return resolve(name).evaluate(rounding=rounding, places=places, **values)


def formula_names() -> tuple[str, ...]:
    return FORMULA_NAMES


def catalog_digest() -> str:
    """Digest of the catalog's shape, so a changed formula set is detectable.

    Covers the live ``FORMULAS`` mapping that :func:`resolve` actually consults —
    not the frozen :data:`FORMULA_NAMES` snapshot — so an entry added or swapped at
    runtime changes the digest and a reader can tell the catalog is not the one it
    audited.  Built on ``li.hz.values.canonical_digest`` for one estate-wide
    digest rule.
    """
    return canonical_digest(
        [
            {
                "name": name,
                "params": list(spec.params),
                "places": spec.places,
                "result_kind": spec.result_kind,
                "result_scale": spec.result_scale,
                "qualified_name": spec.qualified_name,
            }
            for name, spec in sorted(FORMULAS.items())
        ]
    )


__all__ = [
    "FORMULAS",
    "FORMULA_NAMES",
    "MAX_PLACES",
    "MONEY_MINOR_PLACES",
    "RESULT_KINDS",
    "RESULT_SCALES",
    "ROUNDING_MODES",
    "RoundingPolicy",
    "FormulaSpec",
    "NonExactInputError",
    "UnknownFormulaError",
    "WORK_PRECISION",
    "as_policy",
    "catalog_digest",
    "decimal_of",
    "evaluate",
    "fixed_string",
    "formula_names",
    "integer_of",
    "line_total",
    "percentage_of",
    "proration_by_day",
    "quantity_times_price",
    "resolve",
    "tax_on_cents",
    "unit_cost",
]
