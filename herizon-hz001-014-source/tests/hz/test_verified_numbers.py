"""HZ-067 — the closed formula catalog must be pure, exact and deterministic.

Two kinds of assertion live here, and the difference matters:

* **hand-computed expectations** (``test_every_formula_matches_a_hand_computed_
  number``) — the expected string was written out on paper by the test author, so
  a formula cannot pass by agreeing with itself;
* **an independent integer oracle** (``_oracle_minor_units``) — pure ``int``
  arithmetic with its own tie rule, so the property sweep checks the formula
  against a second implementation rather than against a re-run of the first.
"""
from __future__ import annotations

import re
from decimal import Decimal

import pytest

from li.verified_numbers import (
    FORMULA_NAMES,
    MAX_PLACES,
    MONEY_MINOR_PLACES,
    RESULT_KINDS,
    RESULT_SCALES,
    ROUNDING_MODES,
    FormulaSpec,
    NonExactInputError,
    RoundingPolicy,
    UnknownFormulaError,
    as_policy,
    catalog_digest,
    decimal_of,
    evaluate,
    fixed_string,
    formula_names,
    integer_of,
    line_total,
    percentage_of,
    proration_by_day,
    quantity_times_price,
    resolve,
    tax_on_cents,
    unit_cost,
)

#: Every formula the task names, and nothing else may be in the catalog.
REQUIRED_CATALOG: tuple[str, ...] = (
    "line_total",
    "percentage_of",
    "proration_by_day",
    "quantity_times_price",
    "tax_on_cents",
    "unit_cost",
)


def fixed_pattern(places: int) -> re.Pattern[str]:
    if places <= 0:
        return re.compile(r"\A-?\d+\Z")
    return re.compile(r"\A-?\d+\.\d{%d}\Z" % places)


def _oracle_minor_units(numerator: int, denominator: int, mode: str) -> int:
    """``round(numerator/denominator)`` in pure integers, tie rule named.

    Independent of :mod:`li.verified_numbers` on purpose: no ``Decimal``, no
    ``round()``, no thread rounding context.
    """
    if denominator <= 0:
        raise AssertionError("oracle needs a positive denominator")
    if numerator < 0:
        return -_oracle_minor_units(-numerator, denominator, mode)
    whole, remainder = divmod(numerator, denominator)
    twice = 2 * remainder
    if twice > denominator:
        return whole + 1
    if twice < denominator:
        return whole
    if mode == RoundingPolicy.HALF_UP.value:
        return whole + 1
    return whole + 1 if whole % 2 else whole


def _scaled(text: str) -> tuple[int, int]:
    """``"3.5" -> (35, 10)``: an exact integer value and its power-of-ten scale."""
    negative = text.startswith("-")
    body = text[1:] if negative else text
    whole, _, frac = body.partition(".")
    scaled = int(whole or "0") * 10 ** len(frac) + int(frac or "0")
    return (-scaled if negative else scaled), 10 ** len(frac)


# --------------------------------------------------------------------------- #
# The catalog is closed and complete.
# --------------------------------------------------------------------------- #
def test_catalog_is_exactly_the_six_named_formulas():
    assert set(FORMULA_NAMES) == set(REQUIRED_CATALOG)
    assert formula_names() == FORMULA_NAMES
    assert sorted(FORMULA_NAMES) == list(FORMULA_NAMES)


def test_catalog_names_resolve_and_nothing_else_resolves():
    for name in REQUIRED_CATALOG:
        spec = resolve(name)
        assert isinstance(spec, FormulaSpec)
        assert spec.qualified_name == f"li.verified_numbers.{name}"
        assert spec.params and all(isinstance(p, str) for p in spec.params)
        assert spec.summary
    for impostor in ("os_system", "__import__", "eval", "", None, 0, "line total"):
        with pytest.raises(UnknownFormulaError):
            resolve(impostor)


def test_every_spec_declares_its_kind_scale_and_places_explicitly():
    for name in REQUIRED_CATALOG:
        spec = resolve(name)
        assert spec.name == name
        assert spec.result_kind in RESULT_KINDS, name
        assert spec.result_scale in RESULT_SCALES, name
        assert 0 <= spec.places <= MAX_PLACES, name
        assert spec.requires_rounding is True, name
        if spec.result_kind == "quantity":
            assert spec.result_scale == "none", name
        elif spec.result_scale == "minor":
            assert spec.places == MONEY_MINOR_PLACES, name
        else:
            assert spec.places == 2, name
    assert resolve("unit_cost").result_kind == "quantity"
    assert resolve("quantity_times_price").result_scale == "major"
    assert resolve("line_total").result_scale == "minor"


def test_a_formula_may_not_be_selected_by_callable():
    # resolve() takes a name; a caller cannot hand in its own function and have a
    # later lane agent re-run it.
    with pytest.raises(UnknownFormulaError):
        resolve(lambda **kw: "1.00")


# --------------------------------------------------------------------------- #
# Hand-computed expectations.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "call, expected",
    [
        # line total: 199c x 3 = 597c
        (
            lambda: line_total(unit_price_cents=199, quantity="3", rounding="HALF_UP"),
            "597",
        ),
        # 199c x 3.5 = 696.5c -> 697 up, 696 banker's (696 is even)
        (
            lambda: line_total(unit_price_cents=199, quantity="3.5", rounding="HALF_UP"),
            "697",
        ),
        (
            lambda: line_total(unit_price_cents=199, quantity="3.5", rounding="HALF_EVEN"),
            "696",
        ),
        # tax: 1050c x 8.875% = 93.1875c -> 93c either way
        (
            lambda: tax_on_cents(base_cents=1050, rate_percent="8.875", rounding="HALF_UP"),
            "93",
        ),
        # tax tie: 250c x 1% = 2.5c -> 3 up, 2 banker's (2 is even)
        (
            lambda: tax_on_cents(base_cents=250, rate_percent="1", rounding="HALF_UP"),
            "3",
        ),
        (
            lambda: tax_on_cents(base_cents=250, rate_percent="1", rounding="HALF_EVEN"),
            "2",
        ),
        # percentage: 25000c x 7.25% = 1812.5c -> 1813 up, 1812 banker's
        (
            lambda: percentage_of(amount_cents=25000, percent="7.25", rounding="HALF_UP"),
            "1813",
        ),
        (
            lambda: percentage_of(amount_cents=25000, percent="7.25", rounding="HALF_EVEN"),
            "1812",
        ),
        # proration: 100000c x 10/31 = 32258.0645...c -> 32258c
        (
            lambda: proration_by_day(
                amount_cents=100000, days_in_period=31, days_used=10, rounding="HALF_UP"
            ),
            "32258",
        ),
        # 100c x 5/8 = 62.5c -> 63 up, 62 banker's
        (
            lambda: proration_by_day(
                amount_cents=100, days_in_period=8, days_used=5, rounding="HALF_UP"
            ),
            "63",
        ),
        (
            lambda: proration_by_day(
                amount_cents=100, days_in_period=8, days_used=5, rounding="HALF_EVEN"
            ),
            "62",
        ),
        # a whole period prorates to itself with no rounding at all
        (
            lambda: proration_by_day(
                amount_cents=99999, days_in_period=1, days_used=1, rounding="HALF_EVEN"
            ),
            "99999",
        ),
        # unit cost keeps sub-cent precision: 10000c / 3 = 3333.33c
        (
            lambda: unit_cost(total_amount_cents=10000, quantity="3", rounding="HALF_UP"),
            "3333.33",
        ),
        # 1001c / 8 = 125.125c -> 125.13 up, 125.12 banker's
        (
            lambda: unit_cost(total_amount_cents=1001, quantity="8", rounding="HALF_UP"),
            "125.13",
        ),
        (
            lambda: unit_cost(total_amount_cents=1001, quantity="8", rounding="HALF_EVEN"),
            "125.12",
        ),
        # major units: 1.5 x 19.99 = 29.985 -> 29.99 up, 29.98 banker's
        (
            lambda: quantity_times_price(
                quantity="1.5", unit_price="19.99", rounding="HALF_UP"
            ),
            "29.99",
        ),
        (
            lambda: quantity_times_price(
                quantity="1.5", unit_price="19.99", rounding="HALF_EVEN"
            ),
            "29.98",
        ),
        (
            lambda: quantity_times_price(
                quantity="3", unit_price="19.99", rounding="HALF_UP"
            ),
            "59.97",
        ),
    ],
    ids=[
        "line_total-whole",
        "line_total-tie-half-up",
        "line_total-tie-half-even",
        "tax-fractional-down",
        "tax-tie-half-up",
        "tax-tie-half-even",
        "percentage-tie-half-up",
        "percentage-tie-half-even",
        "proration-31-day",
        "proration-tie-half-up",
        "proration-tie-half-even",
        "proration-whole-period",
        "unit_cost-repeating",
        "unit_cost-tie-half-up",
        "unit_cost-tie-half-even",
        "qtp-tie-half-up",
        "qtp-tie-half-even",
        "qtp-whole",
    ],
)
def test_every_formula_matches_a_hand_computed_number(call, expected):
    assert call() == expected


def test_the_two_rounding_policies_are_distinct_and_both_named():
    assert set(ROUNDING_MODES) == {"HALF_UP", "HALF_EVEN"}
    assert as_policy("half_up") is RoundingPolicy.HALF_UP
    assert as_policy("HALF-EVEN") is RoundingPolicy.HALF_EVEN
    assert RoundingPolicy.HALF_UP.value == "HALF_UP"
    for impostor in (None, "", "bankers", "HALF_DOWN", "round", 0, True, 1.0):
        with pytest.raises(NonExactInputError):
            as_policy(impostor)


def test_rounding_policy_is_mandatory_not_defaulted():
    # The functions take rounding=None and refuse it, so a call site cannot get an
    # accidental policy from decimal's thread context.
    for call in (
        lambda: line_total(unit_price_cents=199, quantity="3"),
        lambda: tax_on_cents(base_cents=250, rate_percent="1"),
        lambda: percentage_of(amount_cents=25000, percent="7.25"),
        lambda: proration_by_day(amount_cents=100, days_in_period=8, days_used=5),
        lambda: unit_cost(total_amount_cents=1001, quantity="8"),
        lambda: quantity_times_price(quantity="1.5", unit_price="19.99"),
    ):
        with pytest.raises(NonExactInputError):
            call()
    with pytest.raises(NonExactInputError):
        evaluate("line_total", unit_price_cents=199, quantity="3")


def test_the_thread_rounding_context_cannot_leak_in():
    import decimal

    line = line_total(unit_price_cents=199, quantity="3.5", rounding="HALF_EVEN")
    saved = decimal.getcontext().rounding
    try:
        decimal.getcontext().rounding = decimal.ROUND_UP
        assert line_total(unit_price_cents=199, quantity="3.5", rounding="HALF_EVEN") == line
    finally:
        decimal.getcontext().rounding = saved


# --------------------------------------------------------------------------- #
# Property-style sweep.
# --------------------------------------------------------------------------- #
def _quantity_inputs() -> list[str]:
    values = ["0", "1", "2", "3", "7", "12"]
    values += [f"{n / 8:.3f}" for n in range(1, 25)]
    values += ["0.5", "1.25", "3.333", "99.999", "1000", "0.001"]
    return values


def _price_inputs() -> list[str]:
    values = ["0", "1", "10", "19.99", "0.01", "0.07"]
    values += [f"{n / 100:.2f}" for n in range(1, 40)]
    values += ["1234.56", "9999.99", "0.001"]
    return values


def _percent_inputs() -> list[str]:
    return ["0", "1", "7.25", "8.875", "6.25", "12.5", "33.333", "100", "150"]


def _cents_inputs() -> list[int]:
    return [0, 1, 7, 99, 100, 199, 250, 1001, 25000, 100000, 999999, 10**9]


def _sweep_calls() -> list[tuple[str, dict[str, object], int]]:
    """(formula, inputs, expected places) for a wide but bounded input grid."""
    cases: list[tuple[str, dict[str, object], int]] = []
    for cents in _cents_inputs():
        for quantity in _quantity_inputs():
            cases.append(("line_total", {"unit_price_cents": cents, "quantity": quantity}, 0))
            if quantity != "0":
                cases.append(
                    ("unit_cost", {"total_amount_cents": cents, "quantity": quantity}, 2)
                )
        for percent in _percent_inputs():
            cases.append(("tax_on_cents", {"base_cents": cents, "rate_percent": percent}, 0))
            cases.append(
                ("percentage_of", {"amount_cents": cents, "percent": percent}, 0)
            )
        for period in (1, 7, 28, 29, 30, 31, 365):
            for used in (0, 1, period // 2, period - 1, period):
                cases.append(
                    (
                        "proration_by_day",
                        {
                            "amount_cents": cents,
                            "days_in_period": period,
                            "days_used": used,
                        },
                        0,
                    )
                )
    # The major-unit product is the only formula whose two inputs are both free
    # decimals, so its full cross is walked here as well.
    for price in _price_inputs():
        for quantity in _quantity_inputs():
            cases.append(
                (
                    "quantity_times_price",
                    {"quantity": quantity, "unit_price": price},
                    2,
                )
            )
    return cases


SWEEP = _sweep_calls()

#: Every catalog name and both policies must appear in the sweep.
SWEEP_COVERAGE = {name for name, _values, _places in SWEEP}
SWEEP_POLICIES = ("HALF_UP", "HALF_EVEN")


def test_the_sweep_is_wide_and_covers_every_formula_and_policy():
    assert len(SWEEP) >= 3_000, len(SWEEP)
    assert SWEEP_COVERAGE == set(REQUIRED_CATALOG)
    assert SWEEP_POLICIES == tuple(ROUNDING_MODES)
    per_formula = {name: 0 for name in REQUIRED_CATALOG}
    for name, _values, _places in SWEEP:
        per_formula[name] += 1
    assert min(per_formula.values()) >= 100, per_formula


@pytest.mark.parametrize("policy", SWEEP_POLICIES)
@pytest.mark.parametrize("name, values, places", SWEEP)
def test_every_formula_returns_a_fixed_decimal_string(name, values, places, policy):
    out = evaluate(name, rounding=policy, **values)
    assert isinstance(out, str), f"{name} returned {type(out).__name__}"
    assert type(out) is str
    assert fixed_string_pattern(places).match(out), f"{name} -> {out!r} is not fixed-decimal"


def fixed_string_pattern(places: int) -> re.Pattern[str]:
    return fixed_pattern(places)


@pytest.mark.parametrize("name, values, places", SWEEP)
def test_formulas_are_pure_and_deterministic_across_repeated_calls(name, values, places):
    first = evaluate(name, rounding="HALF_UP", **values)
    second = evaluate(name, rounding="HALF_UP", **values)
    third = resolve(name).evaluate(**values, rounding="HALF_UP", places=places)
    assert first == second == third
    # and a re-run after an unrelated call cannot drift
    evaluate("proration_by_day", rounding="HALF_EVEN", amount_cents=1, days_in_period=3, days_used=1)
    assert evaluate(name, rounding="HALF_UP", **values) == first


@pytest.mark.parametrize("name, values, places", SWEEP[::37])
def test_no_formula_ever_returns_or_requires_a_float(name, values, places):
    out = evaluate(name, rounding="HALF_UP", **values)
    assert not isinstance(out, float)
    assert "e" not in out.lower(), f"{name} rendered {out!r} in scientific notation"
    assert "E" not in out
    for key, value in values.items():
        assert not isinstance(value, float)
    with pytest.raises(NonExactInputError):
        evaluate(name, rounding="HALF_UP", **{**values, next(iter(values)): 1.0})


def test_decimal_oracle_agrees_with_the_catalog_under_both_policies():
    # An independent check that the named policy is the one actually applied.
    for policy in ("HALF_UP", "HALF_EVEN"):
        for cents in _cents_inputs():
            for quantity in _quantity_inputs():
                expected = _oracle_minor_units(cents * _scaled(quantity)[0], _scaled(quantity)[1], policy)
                assert line_total(unit_price_cents=cents, quantity=quantity, rounding=policy) == str(expected)
        for base in _cents_inputs():
            for percent in _percent_inputs():
                scaled, scale = _scaled(percent)
                expected = _oracle_minor_units(base * scaled, scale * 100, policy)
                assert tax_on_cents(base_cents=base, rate_percent=percent, rounding=policy) == str(expected)
                expected = _oracle_minor_units(base * scaled, scale * 100, policy)
                assert percentage_of(amount_cents=base, percent=percent, rounding=policy) == str(expected)
        for period in (1, 7, 28, 29, 30, 31, 365):
            for used in (0, 1, period // 2, period - 1, period):
                expected = _oracle_minor_units(100000 * used, period, policy)
                assert proration_by_day(
                    amount_cents=100000, days_in_period=period, days_used=used, rounding=policy
                ) == str(expected)


def test_the_two_policies_differ_only_on_a_true_tie():
    diverging = 0
    agreeing = 0
    for cents in _cents_inputs():
        for quantity in _quantity_inputs():
            up = line_total(unit_price_cents=cents, quantity=quantity, rounding="HALF_UP")
            even = line_total(unit_price_cents=cents, quantity=quantity, rounding="HALF_EVEN")
            if up == even:
                agreeing += 1
                continue
            diverging += 1
            # A policy disagreement may never be worth more than one minor unit.
            assert abs(int(up) - int(even)) == 1, (cents, quantity, up, even)
            # ...and it only happens when the exact product is a half.
            scaled, scale = _scaled(quantity)
            assert (cents * scaled * 2) % scale == 0, (cents, quantity)
    assert diverging >= 2 and agreeing > diverging, "both arms must be exercised"


def test_tie_half_up_and_half_even_on_the_same_input_pair():
    # The named pair from the brief, side by side, on one input.
    args = {"base_cents": 250, "rate_percent": "1"}
    assert tax_on_cents(rounding="HALF_UP", **args) == "3"
    assert tax_on_cents(rounding="HALF_EVEN", **args) == "2"
    assert int(tax_on_cents(rounding="HALF_UP", **args)) - int(
        tax_on_cents(rounding="HALF_EVEN", **args)
    ) == 1


# --------------------------------------------------------------------------- #
# Refusals: the catalog rejects inexact or out-of-domain input.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "call",
    [
        lambda: line_total(unit_price_cents=19.99, quantity="3", rounding="HALF_UP"),
        lambda: tax_on_cents(base_cents=1.5, rate_percent="8", rounding="HALF_UP"),
        lambda: percentage_of(amount_cents="7.25", percent="8", rounding="HALF_UP"),
        lambda: quantity_times_price(quantity=0.1, unit_price="19.99", rounding="HALF_UP"),
        lambda: quantity_times_price(quantity="1", unit_price=True, rounding="HALF_UP"),
        lambda: line_total(unit_price_cents=199, quantity="NaN", rounding="HALF_UP"),
        lambda: line_total(unit_price_cents=199, quantity="1e3", rounding="HALF_UP"),
        lambda: line_total(unit_price_cents=199, quantity="$3", rounding="HALF_UP"),
        lambda: line_total(unit_price_cents=199, quantity=None, rounding="HALF_UP"),
        lambda: unit_cost(total_amount_cents=100, quantity=Decimal("Infinity"), rounding="HALF_UP"),
    ],
    ids=[
        "float-price",
        "float-base",
        "decimal-cents",
        "float-quantity",
        "bool-price",
        "nan",
        "scientific",
        "currency-in-number",
        "none",
        "infinity",
    ],
)
def test_inexact_input_is_refused_not_coerced(call):
    with pytest.raises(NonExactInputError):
        call()


@pytest.mark.parametrize(
    "name, values",
    [
        ("unit_cost", {"total_amount_cents": 100, "quantity": "0"}),
        ("proration_by_day", {"amount_cents": 100, "days_in_period": 0, "days_used": 0}),
        ("proration_by_day", {"amount_cents": 100, "days_in_period": 30, "days_used": 31}),
        ("line_total", {"unit_price_cents": 100, "quantity": "-1"}),
        ("tax_on_cents", {"base_cents": -1, "rate_percent": "5"}),
        ("percentage_of", {"amount_cents": -1, "percent": "5"}),
    ],
    ids=[
        "unit-cost-zero-quantity",
        "zero-day-period",
        "proration-overruns-period",
        "negative-quantity",
        "negative-base",
        "negative-amount",
    ],
)
def test_out_of_domain_input_is_refused(name, values):
    with pytest.raises(NonExactInputError):
        evaluate(name, rounding="HALF_UP", **values)


def test_undeclared_and_missing_parameters_are_refused():
    spec = resolve("line_total")
    with pytest.raises(NonExactInputError):
        spec.evaluate(unit_price_cents=199, quantity="3", rounding="HALF_UP", evil="1")
    with pytest.raises(NonExactInputError):
        spec.evaluate(unit_price_cents=199, rounding="HALF_UP")
    with pytest.raises(NonExactInputError):
        evaluate("line_total", unit_price_cents=199, quantity="3", rounding="HALF_UP", evil=1)


def test_places_are_bounded_and_validated():
    with pytest.raises(NonExactInputError):
        fixed_string(Decimal("1.5"), MAX_PLACES + 1, "HALF_UP")
    with pytest.raises(NonExactInputError):
        fixed_string(Decimal("1.5"), -1, "HALF_UP")
    with pytest.raises(NonExactInputError):
        fixed_string(Decimal("1.5"), "2", "HALF_UP")
    assert fixed_string(Decimal("1.5"), 2, "HALF_UP") == "1.50"
    assert fixed_string(Decimal("-0.001"), 2, "HALF_UP") == "-0.00"


def test_integer_and_decimal_helpers_reject_bool_and_float():
    for impostor in (True, False, 1.0, 0.5, [1], (1,), {"a": 1}, "1.5", "", None):
        with pytest.raises(NonExactInputError):
            integer_of(impostor, "x")
    assert integer_of("7", "x") == 7
    assert integer_of(7, "x") == 7
    assert integer_of(-7, "x") == -7
    assert decimal_of("7.250", "x") == Decimal("7.25")
    assert decimal_of(7, "x") == Decimal("7")
    for impostor in (True, 0.1, None, [1], "abc", ""):
        with pytest.raises(NonExactInputError):
            decimal_of(impostor, "x")


# --------------------------------------------------------------------------- #
# Canonicalization and the catalog digest.
# --------------------------------------------------------------------------- #
def test_normalize_makes_spelling_irrelevant_to_the_result():
    spec = resolve("line_total")
    assert spec.normalize(unit_price_cents=199, quantity="3.500") == spec.normalize(
        unit_price_cents="199", quantity="3.5"
    )
    assert evaluate("line_total", rounding="HALF_UP", unit_price_cents="199", quantity="3.500") == line_total(
        unit_price_cents=199, quantity="3.5", rounding="HALF_UP"
    )
    tax = resolve("tax_on_cents")
    assert tax.normalize(base_cents=250, rate_percent="1.0") == {
        "base_cents": "250",
        "rate_percent": "1",
    }


def test_expression_text_names_the_rounding_policy():
    spec = resolve("tax_on_cents")
    text = spec.expression(base_cents=250, rate_percent="1", rounding="HALF_EVEN", places=0)
    assert "HALF_EVEN" in text
    assert text == spec.expression(
        base_cents="250", rate_percent="1.0", rounding="HALF_EVEN", places=0
    )
    assert "HALF_UP" not in text


def test_catalog_digest_is_stable_and_shape_revealing():
    first = catalog_digest()
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", first)
    assert catalog_digest() == first
    # Adding or renaming a formula must change it, so a value can be checked
    # against the catalog a lane agent actually loaded.
    import li.verified_numbers as module

    original = dict(module.FORMULAS)
    try:
        module.FORMULAS["extra"] = resolve("line_total")
        assert catalog_digest() != first
    finally:
        module.FORMULAS.clear()
        module.FORMULAS.update(original)
    assert catalog_digest() == first
    assert MONEY_MINOR_PLACES == 0


def test_the_catalog_imports_only_the_allowed_stdlib_and_the_hz_values_module():
    """HARD RULE audit, executed rather than asserted in prose.

    ``float``, ``random``, ``time`` and any third-party package must not appear as
    an import in either HZ-067 module, and neither module may reach the network or
    the filesystem.
    """
    import ast
    import pathlib

    import li.business_values
    import li.verified_numbers

    allowed = {
        "__future__",
        "dataclasses",
        "datetime",
        "decimal",
        "enum",
        "hashlib",
        "json",
        "li",
        "re",
        "typing",
    }
    for module in (li.business_values, li.verified_numbers):
        path = pathlib.Path(str(module.__file__))
        assert path.is_file(), path
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert imported <= allowed, f"{path.name} imports {sorted(imported - allowed)}"
        source = path.read_text(encoding="utf-8")
        for forbidden in ("float(", "import random", "time.time", "socket", "subprocess", "open("):
            assert forbidden not in source, f"{path.name} uses {forbidden}"
