"""HZ-067 — business values are recomputed by code and never model-owned.

Almost every test here is a claim about what a *model* (or a tampered record, or a
vendor email) cannot do, checked by trying it: seed a wrong number, forge a digest,
invent an id, hand in a private formula, pass a naive local timestamp, launder a
claim — and observe the refusal.

Pairing rule (same as ``tests/hz/test_hz_contracts.py``): every accepting assertion
has a negative control that must refuse, so no test here can pass vacuously.

Money rendering note: a ``money`` result carries both ``money_cents`` (integer minor
units) and ``quantity`` (the two-decimal major-unit text), so the expectations below
name the major-unit text — 696 cents is ``"6.96"``.
"""
from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from li.business_values import (
    BUSINESS_MODES,
    CLAIM_ID_KIND,
    CURRENCY_MINOR_PLACES,
    MAX_MONEY_CENTS,
    MODE_AI,
    MODE_AI_DEGRADED,
    PROVENANCES,
    PROVENANCE_CODE,
    PROVENANCE_MODEL_RESTATED,
    PROVENANCE_SELF_REPORTED,
    VALUE_ID_KIND,
    AmbiguousTimestampError,
    AnswerRecord,
    BadIdentifier,
    BusinessContext,
    BusinessValue,
    InvalidMode,
    ProvenanceRefused,
    RecomputationMismatch,
    Restatement,
    as_utc_text,
    boundary_datetime,
    compute_value,
    derived_value_id,
    digest_payload,
    from_model_output,
    mode_from_argv,
    normalize_mode,
    normalize_restatement,
    require_all_code_provenance,
    require_code_provenance,
    restate_model_output,
    validate_stable_id,
    vendor_claim,
    whole_days_between,
)
from li.hz.values import BusinessValueError, canonical_digest, stable_id
from li.verified_numbers import RoundingPolicy, UnknownFormulaError

#: A frozen instant so no test can drift with the wall clock.
AS_OF = "2026-09-24T00:00:00+00:00"
HEX32 = re.compile(r"\A[0-9a-f]{32}\Z")


def line_value(**overrides) -> BusinessValue:
    """199c x 3.5 under banker's rounding = 696c ("6.96") — computed by hand."""
    kwargs = {
        "inputs": {"unit_price_cents": 199, "quantity": "3.5"},
        "rounding": RoundingPolicy.HALF_EVEN.value,
        "unit": "each",
        "currency": "USD",
        "as_of": AS_OF,
    }
    kwargs.update(overrides)
    return compute_value("line_total", **kwargs)


def tax_value() -> BusinessValue:
    """1050c at 8.875% = 93.1875c -> 93c HALF_UP ("0.93") — computed by hand."""
    return compute_value(
        "tax_on_cents",
        {"base_cents": 1050, "rate_percent": "8.875"},
        rounding=RoundingPolicy.HALF_UP.value,
        unit="cent",
        currency="USD",
        as_of=AS_OF,
    )


def license_claim(stated: str = "1999.00") -> BusinessValue:
    return vendor_claim(
        stated,
        unit="license",
        currency="USD",
        as_of=AS_OF,
        source="vendor price sheet",
        formula="vendor list price, 1 Sep 2026",
    )


# --------------------------------------------------------------------------- #
# 1. The typed shape, and that construction recomputes.
# --------------------------------------------------------------------------- #
def test_a_currency_must_declare_its_minor_unit_scale_and_match_the_lane_scale():
    # USD/EUR/GBP/CAD/AUD are 2-decimal and match li.hz.values.MONEY_SCALE.
    for code in ("USD", "EUR", "GBP", "CAD", "AUD"):
        assert line_value(currency=code).currency == code
    # JPY is accepted by li.hz.values.money as a *code* but that module pins every
    # money_cents at two decimals, so a 0-decimal currency cannot be represented
    # here yet. It is refused with the reason, never silently rendered as "¥12.00".
    assert CURRENCY_MINOR_PLACES["JPY"] == 0
    with pytest.raises(BusinessValueError) as refused:
        line_value(currency="JPY")
    assert "MONEY_SCALE" in str(refused.value)
    # An undeclared code is refused rather than assumed to be two decimals.
    assert "KWD" not in CURRENCY_MINOR_PLACES
    with pytest.raises(BusinessValueError):
        line_value(currency="KWD")


def test_a_money_value_carries_every_required_typed_field():
    value = line_value()
    assert isinstance(value.money_cents, int) and not isinstance(value.money_cents, bool)
    assert value.money_cents == 696
    assert isinstance(value.quantity, str) and value.quantity == "6.96"
    assert re.fullmatch(r"-?\d+\.\d{2}", value.quantity)
    assert value.unit == "each"
    assert value.currency == "USD"
    assert isinstance(value.as_of, datetime)
    assert value.as_of.tzinfo is not None and value.as_of.utcoffset() == timedelta(0)
    assert value.computed_by == "li.verified_numbers.line_total"
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", value.inputs_digest)
    assert value.provenance == PROVENANCE_CODE
    assert value.formula == (
        "line_total(unit_price_cents=199, quantity=3.5) rounded HALF_EVEN to 0 place(s)"
    )
    kind, _, tail = value.value_id.rpartition("-")
    assert kind == VALUE_ID_KIND and HEX32.match(tail)


def test_the_stored_inputs_are_the_recomputation_not_a_note_about_it():
    value = line_value()
    assert value.inputs == (("quantity", "3.5"), ("unit_price_cents", "199"))
    assert value.inputs_dict() == {"quantity": "3.5", "unit_price_cents": "199"}
    assert value.spec.name == "line_total"
    assert value.recomputed() == value
    assert value.verify() is value


@pytest.mark.parametrize(
    "wrong_cents",
    [697, 695, 0, 6, 69600, -696],
    ids=["off-by-one", "off-by-one-down", "zero", "shifted", "scaled", "negated"],
)
def test_a_number_that_disagrees_with_its_own_inputs_is_rejected(wrong_cents):
    value = line_value()
    with pytest.raises(RecomputationMismatch):
        replace(value, money_cents=wrong_cents)
    with pytest.raises(RecomputationMismatch):
        replace(value, quantity="6.97")


def test_a_value_rebuilt_from_the_same_inputs_is_the_same_value():
    value = line_value()
    assert compute_value(
        "line_total",
        value.inputs_dict(),
        rounding=value.rounding,
        unit="each",
        currency="USD",
        as_of=AS_OF,
    ) == value


def test_a_quantity_value_has_no_money_and_a_money_value_has_no_ambiguity():
    unit = compute_value(
        "unit_cost",
        {"total_amount_cents": 10000, "quantity": "3"},
        rounding=RoundingPolicy.HALF_UP.value,
        unit="cents/each",
        as_of=AS_OF,
    )
    assert unit.result_kind == "quantity"
    assert unit.money_cents is None
    # 10000/3 stays sub-cent precise; rounding it to 3333 would break the
    # allocation the moment three of them are summed.
    assert unit.quantity == "3333.33"
    assert unit.currency == ""
    assert unit.display == "3333.33 cents/each"
    with pytest.raises(BusinessValueError):
        unit.as_minor_units()
    money = line_value()
    assert money.is_money and money.money_cents == 696
    assert money.as_minor_units() == 696
    assert money.as_usd() == "6.96"
    assert money.display == "USD 6.96"


@pytest.mark.parametrize(
    "patch, error",
    [
        (lambda v: replace(v, provenance="model_authored"), BusinessValueError),
        (lambda v: replace(v, provenance="SELF_REPORTED"), BusinessValueError),
        (lambda v: replace(v, provenance=""), BusinessValueError),
        (lambda v: replace(v, money_cents=True), BusinessValueError),
        (lambda v: replace(v, money_cents=1.0), BusinessValueError),
        (lambda v: replace(v, money_cents=None), BusinessValueError),
        (lambda v: replace(v, money_cents=MAX_MONEY_CENTS + 1), BusinessValueError),
        (lambda v: replace(v, unit="   "), BusinessValueError),
        (lambda v: replace(v, currency="usd"), BusinessValueError),
        (lambda v: replace(v, currency="ZZZ"), BusinessValueError),
        (lambda v: replace(v, currency=""), BusinessValueError),
        (lambda v: replace(v, result_kind="quantity"), BusinessValueError),
        (lambda v: replace(v, result_kind="percent"), BusinessValueError),
        (lambda v: replace(v, places=2), BusinessValueError),
        (lambda v: replace(v, formula=""), BusinessValueError),
        (lambda v: replace(v, rounding=""), BusinessValueError),
        (lambda v: replace(v, rounding="bankers"), BusinessValueError),
        (lambda v: replace(v, schema_version=2), BusinessValueError),
        (lambda v: replace(v, value_id=""), BadIdentifier),
        (lambda v: replace(v, value_id="INV-12345"), BadIdentifier),
        (lambda v: replace(v, as_of=v.as_of.replace(tzinfo=None)), AmbiguousTimestampError),
        (
            lambda v: replace(v, as_of=v.as_of.replace(tzinfo=timezone(timedelta(hours=-4)))),
            AmbiguousTimestampError,
        ),
        (lambda v: replace(v, as_of="2026-09-24T00:00:00+00:00"), AmbiguousTimestampError),
    ],
    ids=[
        "invented-provenance",
        "case-shifted-provenance",
        "empty-provenance",
        "bool-cents",
        "float-cents",
        "missing-cents",
        "over-bound-cents",
        "blank-unit",
        "lowercase-currency",
        "unknown-currency",
        "missing-currency",
        "relabelled-as-quantity",
        "invented-result-kind",
        "money-at-two-places",
        "blank-formula",
        "no-rounding-policy",
        "unnamed-rounding-policy",
        "future-schema",
        "empty-id",
        "invented-id",
        "naive-as-of",
        "non-utc-as-of",
        "text-as-of",
    ],
)
def test_malformed_values_cannot_be_constructed(patch, error):
    with pytest.raises(error):
        patch(line_value())


def test_the_computed_by_path_must_name_the_catalog_formula_that_ran():
    value = line_value()
    # Claiming a different catalog formula fails: that formula's own parameters
    # are not the ones stored, so the recomputation cannot be reproduced.
    with pytest.raises(BusinessValueError):
        replace(value, computed_by="li.verified_numbers.tax_on_cents")
    with pytest.raises(UnknownFormulaError):
        replace(value, computed_by="li.verified_numbers.helper_that_is_not_in_the_catalog")
    # A private function outside the catalog module is refused by prefix, before
    # any lookup: the value may only name the closed catalog as its computer.
    for private in ("my.private.helper", "os.system", "li.business_values.compute_value"):
        with pytest.raises(BadIdentifier):
            replace(value, computed_by=private)
    with pytest.raises(BadIdentifier):
        replace(value, computed_by="line_total")  # not a dotted path
    with pytest.raises(BadIdentifier):
        replace(value, computed_by="")


def test_a_forged_inputs_digest_is_refused():
    value = line_value()
    with pytest.raises(RecomputationMismatch):
        replace(value, inputs_digest=canonical_digest({"evil": True}))
    with pytest.raises(RecomputationMismatch):
        replace(value, inputs_digest="sha256:" + "0" * 64)
    with pytest.raises(RecomputationMismatch):
        replace(value, inputs_digest=canonical_digest(value.inputs_dict()))


def test_a_forged_value_id_is_refused_even_in_the_right_shape():
    value = line_value()
    with pytest.raises(BadIdentifier):
        replace(value, value_id=tax_value().value_id)
    with pytest.raises(BadIdentifier):
        replace(value, value_id=f"{VALUE_ID_KIND}-{'0' * 32}")
    with pytest.raises(BadIdentifier):
        replace(value, value_id=license_claim().value_id)
    # A single flipped hex character keeps the shape and still fails.
    flipped = ("f" if value.value_id[-1] == "0" else "0")
    with pytest.raises(BadIdentifier):
        replace(value, value_id=value.value_id[:-1] + flipped)
    # The correct id still validates.
    assert validate_stable_id(value.value_id) == value.value_id


def test_the_digest_binds_everything_that_changes_the_number():
    base = line_value()
    payload = digest_payload(
        formula=base.computed_by,
        inputs=base.inputs_dict(),
        places=base.places,
        rounding=base.rounding,
        unit=base.unit,
        currency=base.currency,
        as_of=as_utc_text(base.as_of),
        result_kind=base.result_kind,
    )
    assert canonical_digest(payload) == base.inputs_digest
    for label, override in {
        "inputs": {"inputs": {**base.inputs_dict(), "quantity": "4.5"}},
        "rounding": {"rounding": RoundingPolicy.HALF_UP.value},
        "places": {"places": 2},
        "unit": {"unit": "case"},
        "currency": {"currency": "EUR"},
        "as_of": {"as_of": "2026-09-25T00:00:00+00:00"},
        "formula": {"formula": "li.verified_numbers.tax_on_cents"},
        "result_kind": {"result_kind": "quantity"},
        "effective_from": {"effective_from": "2026-09-25T00:00:00+00:00"},
    }.items():
        assert canonical_digest({**payload, **override}) != base.inputs_digest, label


def test_a_different_rounding_policy_is_a_different_value():
    up = line_value(rounding=RoundingPolicy.HALF_UP.value)
    even = line_value(rounding=RoundingPolicy.HALF_EVEN.value)
    assert (up.money_cents, even.money_cents) == (697, 696)
    assert (up.quantity, even.quantity) == ("6.97", "6.96")
    assert up.inputs_digest != even.inputs_digest
    assert up.value_id != even.value_id
    assert "HALF_UP" in up.formula and "HALF_EVEN" in even.formula


# --------------------------------------------------------------------------- #
# 2. The closed catalog is the only thing that may compute.
# --------------------------------------------------------------------------- #
def test_a_private_formula_cannot_be_injected():
    with pytest.raises(UnknownFormulaError):
        compute_value(
            "my_total",
            {"unit_price_cents": 199, "quantity": "3"},
            rounding=RoundingPolicy.HALF_UP.value,
            unit="each",
            currency="USD",
            as_of=AS_OF,
        )
    with pytest.raises(UnknownFormulaError):
        compute_value(
            "__import__",
            {"unit_price_cents": 199, "quantity": "3"},
            rounding=RoundingPolicy.HALF_UP.value,
            unit="each",
            currency="USD",
            as_of=AS_OF,
        )


def test_undeclared_inputs_and_a_claim_provenance_are_refused():
    with pytest.raises(BusinessValueError):
        compute_value(
            "line_total",
            {"unit_price_cents": 199, "quantity": "3", "discount_cents": 500},
            rounding=RoundingPolicy.HALF_UP.value,
            unit="each",
            currency="USD",
            as_of=AS_OF,
        )
    with pytest.raises(BusinessValueError):
        line_value(provenance=PROVENANCE_SELF_REPORTED)
    with pytest.raises(BusinessValueError):
        line_value(provenance=PROVENANCE_MODEL_RESTATED)
    with pytest.raises(BusinessValueError):
        line_value(inputs=object())


@pytest.mark.parametrize(
    "name, inputs, rounding, unit, currency, cents, quantity",
    [
        ("line_total", {"unit_price_cents": 199, "quantity": "3"}, "HALF_UP", "each", "USD", 597, "5.97"),
        ("tax_on_cents", {"base_cents": 1050, "rate_percent": "8.875"}, "HALF_UP", "cent", "USD", 93, "0.93"),
        ("percentage_of", {"amount_cents": 25000, "percent": "7.25"}, "HALF_EVEN", "cent", "USD", 1812, "18.12"),
        (
            "proration_by_day",
            {"amount_cents": 100000, "days_in_period": 31, "days_used": 10},
            "HALF_UP",
            "cent",
            "USD",
            32258,
            "322.58",
        ),
        ("quantity_times_price", {"quantity": "1.5", "unit_price": "19.99"}, "HALF_UP", "each", "USD", 2999, "29.99"),
        ("unit_cost", {"total_amount_cents": 10000, "quantity": "3"}, "HALF_UP", "cents/each", "", None, "3333.33"),
    ],
    ids=sorted(
        [
            "line_total",
            "tax_on_cents",
            "percentage_of",
            "proration_by_day",
            "quantity_times_price",
            "unit_cost",
        ]
    ),
)
def test_every_catalog_formula_can_mint_a_verified_value(
    name, inputs, rounding, unit, currency, cents, quantity
):
    value = compute_value(
        name, inputs, rounding=rounding, unit=unit, currency=currency, as_of=AS_OF
    )
    assert value.quantity == quantity, name
    assert value.money_cents == cents, name
    assert value.verify() is value, name
    assert value.provenance == PROVENANCE_CODE
    assert value.computed_by == f"li.verified_numbers.{name}"


# --------------------------------------------------------------------------- #
# 3. Identifiers are derived, never invented.
# --------------------------------------------------------------------------- #
def test_value_ids_have_the_stable_id_shape_and_reproduce_from_the_digest():
    value = line_value()
    assert value.value_id == stable_id(VALUE_ID_KIND, value.inputs_digest)
    assert value.value_id == derived_value_id(value.inputs_digest)
    assert validate_stable_id(value.value_id) == value.value_id
    assert value.value_id == "hz-bv-426415067bb084ab02da18aabf97d77d"


@pytest.mark.parametrize(
    "impostor",
    [
        "INV-12345",
        "hz-bv-XYZ",
        f"hz-bv-{'0' * 31}",
        f"hz-bv-{'0' * 32}extra",
        f"made-up-{'a' * 32}",
        f"hz-bv-{'A' * 32}",
        f"hz-claim-{'a' * 32}",
        "",
        "   ",
    ],
    ids=[
        "operator-style-id",
        "non-hex-tail",
        "short-tail",
        "long-tail",
        "wrong-kind",
        "uppercase-hex",
        "claim-kind-for-a-value",
        "empty",
        "blank",
    ],
)
def test_invented_identifiers_are_refused(impostor):
    with pytest.raises(BadIdentifier):
        validate_stable_id(impostor)
    with pytest.raises(BadIdentifier):
        replace(line_value(), value_id=impostor)


def test_a_claim_id_and_a_value_id_are_not_interchangeable():
    claim = license_claim()
    value = line_value()
    assert claim.value_id.startswith(f"{CLAIM_ID_KIND}-")
    assert not claim.value_id.startswith(f"{VALUE_ID_KIND}-")
    with pytest.raises(BadIdentifier):
        validate_stable_id(claim.value_id)  # default kinds exclude hz-claim
    assert validate_stable_id(claim.value_id, kinds=(CLAIM_ID_KIND,)) == claim.value_id
    with pytest.raises(BadIdentifier):
        validate_stable_id(value.value_id, kinds=(CLAIM_ID_KIND,))


def test_the_same_inputs_always_mint_the_same_value_on_every_platform():
    assert line_value() == line_value()
    assert line_value().inputs_digest == line_value().inputs_digest


# --------------------------------------------------------------------------- #
# 4. Dates: parsed at the boundary, UTC by policy, DST cannot move a value.
# --------------------------------------------------------------------------- #
def test_naive_timestamps_are_refused_rather_than_assumed_local():
    for naive in (
        "2026-11-01T01:30:00",  # ambiguous in America/New_York: occurs twice
        "2026-03-08T02:30:00",  # nonexistent there: the hour is skipped
        "2026-09-24 12:00:00",
        AS_OF.replace("+00:00", ""),
        AS_OF.replace("+00:00", "").replace("T", " "),
        datetime(2026, 9, 24, 12, 0, 0),
    ):
        with pytest.raises(AmbiguousTimestampError):
            boundary_datetime(naive)
        with pytest.raises(AmbiguousTimestampError):
            line_value(as_of=naive)


def test_only_an_explicit_utc_assumption_is_accepted_for_a_naive_value():
    assert boundary_datetime(datetime(2026, 11, 1, 1, 30), assume="utc").utcoffset() == timedelta(0)
    with pytest.raises(AmbiguousTimestampError):
        boundary_datetime(datetime(2026, 11, 1, 1, 30), assume="local")
    with pytest.raises(AmbiguousTimestampError):
        boundary_datetime(datetime(2026, 11, 1, 1, 30), assume="America/New_York")
    with pytest.raises(AmbiguousTimestampError):
        boundary_datetime(object())
    with pytest.raises(AmbiguousTimestampError):
        boundary_datetime("")
    with pytest.raises(AmbiguousTimestampError):
        boundary_datetime("2026-13-45T00:00:00+00:00")


def test_a_calendar_date_carries_no_zone_to_guess_and_is_accepted():
    assert as_utc_text(date(2026, 11, 1)) == "2026-11-01T00:00:00+00:00"
    assert as_utc_text("2026-11-01") == "2026-11-01T00:00:00+00:00"
    assert line_value(as_of=date(2026, 9, 24)) == line_value()
    assert line_value(as_of="2026-09-24") == line_value()


def test_the_same_instant_written_in_any_zone_is_the_same_value():
    utc = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)
    edt = utc.astimezone(timezone(timedelta(hours=-4)))
    est = utc.astimezone(timezone(timedelta(hours=-5)))
    assert edt.utcoffset() == timedelta(hours=-4) and est.utcoffset() == timedelta(hours=-5)
    a, b, c = (line_value(as_of=stamp) for stamp in (utc, edt, est))
    assert a == b == c
    assert a.value_id == b.value_id == c.value_id
    assert as_utc_text(edt) == as_utc_text(est) == "2026-11-01T06:00:00+00:00"


def test_two_different_instants_never_collapse_even_when_the_number_matches():
    early = line_value(as_of="2026-11-01T01:30:00-04:00")
    late = line_value(as_of="2026-11-01T01:30:00-05:00")
    assert early.as_of == datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)
    assert late.as_of == datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)
    assert early != late
    assert early.inputs_digest != late.inputs_digest
    # ...and the number itself is the formula's, not the clock's.
    assert early.money_cents == late.money_cents == 696


def test_dst_transitions_do_not_move_a_prorated_day_count():
    assert whole_days_between("2026-03-08", "2026-03-09") == 1  # 23-hour day
    assert whole_days_between("2026-11-01", "2026-11-02") == 1  # 25-hour day
    assert whole_days_between("2026-03-08T00:00:00-05:00", "2026-03-09T00:00:00-04:00") == 1
    spring = datetime.fromisoformat("2026-03-09T00:00:00-04:00") - datetime.fromisoformat(
        "2026-03-08T00:00:00-05:00"
    )
    fall = datetime.fromisoformat("2026-11-02T00:00:00-05:00") - datetime.fromisoformat(
        "2026-11-01T00:00:00-04:00"
    )
    assert spring == timedelta(hours=23) and fall == timedelta(hours=25)
    # A seconds-based proration would move the money on exactly these days.
    assert spring.days == 0 and fall.days == 1


def test_a_prorated_value_is_identical_whether_days_come_from_dates_or_offsets():
    ctx = BusinessContext(mode=MODE_AI)
    from_dates = ctx.prorate(
        amount_cents=100000,
        period_start="2026-03-01",
        period_end="2026-04-01",
        usage_start="2026-03-08",
        usage_end="2026-03-09",
        rounding=RoundingPolicy.HALF_UP.value,
        as_of=AS_OF,
    )
    from_offsets = ctx.prorate(
        amount_cents=100000,
        period_start="2026-03-01T00:00:00-05:00",
        period_end="2026-04-01T00:00:00-04:00",
        usage_start="2026-03-08T00:00:00-05:00",
        usage_end="2026-03-09T00:00:00-04:00",
        rounding=RoundingPolicy.HALF_UP.value,
        as_of=AS_OF,
    )
    assert from_dates == from_offsets
    assert from_dates.inputs_dict() == {
        "amount_cents": "100000",
        "days_in_period": "31",
        "days_used": "1",
    }
    assert from_dates.money_cents == 3226 and from_dates.quantity == "32.26"
    assert from_dates.computed_by == "li.verified_numbers.proration_by_day"


def test_an_incoherent_window_is_refused():
    ctx = BusinessContext()
    with pytest.raises(AmbiguousTimestampError):
        ctx.prorate(
            amount_cents=1000,
            period_start="2026-03-01",
            period_end="2026-04-01",
            usage_start="2026-02-01",
            usage_end="2026-04-01",
            rounding=RoundingPolicy.HALF_UP.value,
            as_of=AS_OF,
        )
    with pytest.raises(AmbiguousTimestampError):
        whole_days_between("2026-04-01", "2026-03-01")
    with pytest.raises(AmbiguousTimestampError):
        whole_days_between("2026-04-01T00:00:00", "2026-04-02")
    assert ctx.days_between(date(2026, 3, 8), date(2026, 3, 9)) == 1


# --------------------------------------------------------------------------- #
# 5. Model restatement: a model may repeat, never replace.
# --------------------------------------------------------------------------- #
def test_an_exact_restatement_is_accepted_and_tagged_as_restated():
    value = line_value()
    outcome = restate_model_output("6.96", value)
    assert outcome.accepted and outcome.reason == "RESTATED_EXACTLY"
    assert outcome.mismatch is False
    restated = outcome.value
    assert restated.provenance == PROVENANCE_MODEL_RESTATED
    assert restated.money_cents == value.money_cents == 696
    assert restated.value_id == value.value_id
    assert restated.inputs_digest == value.inputs_digest
    assert restated.verify() is restated
    assert require_code_provenance(restated) is restated


@pytest.mark.parametrize(
    "text",
    [
        "6.96",
        "$6.96",
        "USD 6.96",
        "6.96 USD",
        "**6.96**",
        "`6.96`",
        " the total is 6.96 ",
        "6.96.",
        "=6.96",
        "Total: 6.96",
        "it is 6.96",
        "**$6.96** USD",
        "6.96 USD (due)",
    ],
    ids=[
        "bare",
        "dollar",
        "code-prefix",
        "code-suffix",
        "bold",
        "code-span",
        "prose-wrapped",
        "trailing-period",
        "equals-prefix",
        "labelled",
        "copula",
        "bold-dollar-code",
        "parenthetical-due",
    ],
)
def test_presentation_noise_is_normalized_away(text):
    assert normalize_restatement(text) == "6.96"
    assert restate_model_output(text, line_value()).accepted is True


@pytest.mark.parametrize(
    "text, expected",
    [
        ("$1,234.56", "1234.56"),
        ("1,234.56 USD", "1234.56"),
        ("USD 1,234.56", "1234.56"),
        ("the total is 1,234.56", "1234.56"),
        ("1,234", "1234"),
        ("1234.56", "1234.56"),
        ("12,34.56", None),  # not a thousands grouping: never guessed
        ("1,234.5.6", None),
        ("1,234.56 and 78", None),
    ],
    ids=[
        "thousands-dollar",
        "thousands-code-suffix",
        "thousands-code-prefix",
        "thousands-prose",
        "thousands-integer",
        "no-separator",
        "indian-grouping",
        "two-decimal-points",
        "second-number",
    ],
)
def test_thousands_separators_are_stripped_and_odd_groupings_refused(text, expected):
    assert normalize_restatement(text) == expected


@pytest.mark.parametrize(
    "text, reason",
    [
        ("6.97", "MODEL_NUMBER_DISAGREES"),
        ("99.99", "MODEL_NUMBER_DISAGREES"),
        ("0.696", "MODEL_NUMBER_DISAGREES"),
        ("6.960", "MODEL_NUMBER_DISAGREES"),
        ("696", "MODEL_NUMBER_DISAGREES"),
        ("$6.95", "MODEL_NUMBER_DISAGREES"),
        ("about 6.96", "MODEL_TEXT_NOT_EXACT"),
        ("approximately 6.96", "MODEL_TEXT_NOT_EXACT"),
        ("~6.96", "MODEL_TEXT_NOT_EXACT"),
        ("6.96 cents", "MODEL_TEXT_NOT_EXACT"),
        ("6.96 or 6.97", "MODEL_TEXT_NOT_EXACT"),
        ("6,96", "MODEL_TEXT_NOT_EXACT"),
        ("six ninety-six", "MODEL_TEXT_NOT_EXACT"),
        ("", "MODEL_TEXT_NOT_EXACT"),
        ("6.96 plus 0.04 shipping", "MODEL_TEXT_NOT_EXACT"),
        ("per the vendor 6.96", "MODEL_TEXT_NOT_EXACT"),
        (None, "MODEL_TEXT_NOT_EXACT"),
        (6.96, "MODEL_TEXT_NOT_EXACT"),
        (696, "MODEL_TEXT_NOT_EXACT"),
    ],
    ids=[
        "off-by-one-cent",
        "invented-number",
        "shifted-decimal",
        "extra-precision",
        "minor-units",
        "dollar-wrong-number",
        "hedged",
        "approximately",
        "tilde",
        "re-scaled",
        "two-candidates",
        "decimal-comma",
        "words",
        "empty",
        "extra-arithmetic",
        "provenance-word",
        "none",
        "float",
        "int",
    ],
)
def test_a_model_cannot_change_a_number(text, reason):
    value = line_value()
    outcome = restate_model_output(text, value)
    assert outcome.accepted is False
    assert outcome.reason == reason
    kept = outcome.value
    # The emitted value is still the code value, with the code number intact.
    assert kept.money_cents == 696
    assert kept.quantity == "6.96"
    assert kept.provenance == PROVENANCE_CODE
    assert kept.value_id == value.value_id
    assert kept.inputs_digest == value.inputs_digest
    assert kept.verify() is kept
    # ...and the dispute is on the record, never silently dropped.
    assert reason in kept.mismatch


def test_the_mismatch_record_names_both_numbers_and_is_not_part_of_identity():
    value = line_value()
    kept = restate_model_output("7.00", value).value
    assert "MODEL_NUMBER_DISAGREES" in kept.mismatch
    assert "stated 7.00" in kept.mismatch and "expected 6.96" in kept.mismatch
    assert kept.mismatch != value.mismatch
    assert kept.mismatch != ""
    # The mismatch is evidence about a restatement, not a change to the value.
    assert kept.inputs_digest == value.inputs_digest
    assert kept.value_id == value.value_id


def test_from_model_output_returns_a_business_value_and_never_the_model_number():
    value = tax_value()
    assert isinstance(from_model_output("0.93", value), BusinessValue)
    assert from_model_output("0.93", value).provenance == PROVENANCE_MODEL_RESTATED
    wrong = from_model_output("1.00", value)
    assert isinstance(wrong, BusinessValue)
    assert wrong.money_cents == 93 and wrong.quantity == "0.93"
    assert isinstance(restate_model_output("0.93", value), Restatement)


def test_a_model_may_not_restate_a_claim_or_a_non_value():
    with pytest.raises(ProvenanceRefused):
        from_model_output("1999.00", license_claim())
    with pytest.raises(ProvenanceRefused):
        from_model_output("6.96", "not-a-value")
    with pytest.raises(ProvenanceRefused):
        from_model_output("6.96", None)


def test_a_restated_value_persists_and_comes_back_as_code():
    restated = from_model_output("6.96", line_value())
    assert restated.provenance == PROVENANCE_MODEL_RESTATED
    record = json.loads(json.dumps(restated.to_record(), sort_keys=True))
    assert record["provenance"] == PROVENANCE_MODEL_RESTATED
    back = BusinessValue.from_record(record)
    # A restatement event is not self-attesting, so rehydration re-derives "code".
    assert back.provenance == PROVENANCE_CODE
    assert back == line_value()


def test_a_model_cannot_invent_an_identifier_through_restatement():
    value = line_value()
    invented = f"hz-bv-{'f' * 32}"
    outcome = restate_model_output(invented, value)
    assert outcome.accepted is False
    assert outcome.value.value_id == value.value_id
    assert normalize_restatement(invented) is None  # two numbers in one string


# --------------------------------------------------------------------------- #
# 6. Persistence: recomputed on the way in, never trusted.
# --------------------------------------------------------------------------- #
def test_a_record_round_trips_through_json(tmp_path):
    value = line_value()
    path = tmp_path / "value.json"
    path.write_text(json.dumps(value.to_record(), sort_keys=True), encoding="utf-8")
    loaded = json.loads(path.read_text(encoding="utf-8"))
    restored = BusinessValue.from_record(loaded)
    assert restored == value
    assert restored.value_id == value.value_id
    assert require_code_provenance(restored) is restored
    assert value.to_public_dict() == value.to_record()


@pytest.mark.parametrize(
    "field, wrong",
    [
        ("money_cents", 697),
        ("money_cents", 1),
        ("quantity", "6.97"),
        ("inputs", [["unit_price_cents", "199"], ["quantity", "4.5"]]),
        ("inputs", {"unit_price_cents": "200", "quantity": "3.5"}),
        ("rounding", "HALF_UP"),
        ("places", 2),
        ("as_of", "2026-09-25T00:00:00+00:00"),
        ("currency", "EUR"),
        ("unit", "case"),
        ("computed_by", "li.verified_numbers.tax_on_cents"),
        ("value_id", f"hz-bv-{'a' * 32}"),
        ("inputs_digest", "sha256:" + "b" * 64),
        ("schema_version", 99),
        ("provenance", "model_authored"),
    ],
    ids=[
        "cents-off-by-one",
        "cents-arbitrary",
        "quantity-drift",
        "swapped-input-pairs",
        "swapped-input-mapping",
        "swapped-rounding",
        "swapped-places",
        "moved-as_of",
        "moved-currency",
        "moved-unit",
        "relabelled-formula",
        "forged-value-id",
        "forged-digest",
        "future-schema",
        "invented-provenance",
    ],
)
def test_a_tampered_record_is_refused(field, wrong):
    record = json.loads(json.dumps(line_value().to_record(), sort_keys=True))
    record[field] = wrong
    with pytest.raises(BusinessValueError):
        BusinessValue.from_record(record)


def test_a_record_may_not_self_declare_a_stronger_provenance():
    claim_record = json.loads(json.dumps(license_claim().to_record(), sort_keys=True))
    claim_record["provenance"] = PROVENANCE_CODE
    # Relabelling a claim as computed is refused: there are no inputs to re-run.
    with pytest.raises(BusinessValueError):
        BusinessValue.from_record(claim_record)
    # The untouched claim still comes back as a claim, and is still refused.
    laundered = BusinessValue.from_record(
        json.loads(json.dumps(license_claim().to_record(), sort_keys=True))
    )
    assert laundered.provenance == PROVENANCE_SELF_REPORTED
    with pytest.raises(ProvenanceRefused):
        require_code_provenance(laundered)


def test_a_claim_record_round_trips_and_stays_refused(tmp_path):
    claim = license_claim()
    path = tmp_path / "claim.json"
    path.write_text(json.dumps(claim.to_record(), sort_keys=True), encoding="utf-8")
    back = BusinessValue.from_record(json.loads(path.read_text(encoding="utf-8")))
    assert back == claim
    assert back.provenance == PROVENANCE_SELF_REPORTED
    with pytest.raises(ProvenanceRefused):
        require_code_provenance(back)


def test_from_record_refuses_non_mappings_and_unnamed_formulas():
    for junk in (["not", "a", "mapping"], "text", None, 7):
        with pytest.raises(BusinessValueError):
            BusinessValue.from_record(junk)
    with pytest.raises(BusinessValueError):
        BusinessValue.from_record({"computed_by": "li.verified_numbers.line_total"})
    with pytest.raises(BusinessValueError):
        BusinessValue.from_record(
            {"computed_by": "li.verified_numbers.not_here", "quantity": "1.00"}
        )


# --------------------------------------------------------------------------- #
# 7. SELF_REPORTED tagging and the gate.
# --------------------------------------------------------------------------- #
def test_a_vendor_claim_is_tagged_and_carries_no_recomputation():
    claim = license_claim()
    assert claim.provenance == PROVENANCE_SELF_REPORTED
    assert claim.claim_source == "vendor price sheet"
    assert claim.inputs == ()
    assert claim.places == 2 and claim.rounding == ""
    assert claim.value_id.startswith(f"{CLAIM_ID_KIND}-")
    assert claim.money_cents == 199900 and claim.quantity == "1999.00"
    assert claim.formula == "vendor list price, 1 Sep 2026"
    assert not claim.code_provenance
    with pytest.raises(ProvenanceRefused):
        claim.recomputed()
    with pytest.raises(ProvenanceRefused):
        claim.verify()
    # A claim may be unverified but never ambiguous.
    for junk in ("about 1999", "1,999.00 USD", "", "19.99.00", None, 1.5, True, [1999]):
        with pytest.raises(BusinessValueError):
            vendor_claim(
                junk,
                unit="license",
                currency="USD",
                as_of=AS_OF,
                source="vendor price sheet",
                formula="vendor list price",
            )
    for bad in ("", "   ", None):
        with pytest.raises(BusinessValueError):
            vendor_claim(
                "1999.00",
                unit="license",
                currency="USD",
                as_of=AS_OF,
                source=bad,
                formula="vendor list price",
            )


def test_a_quantity_claim_is_rendered_at_its_declared_places():
    claim = vendor_claim(
        "7.004",
        unit="hours",
        as_of=AS_OF,
        source="timesheet export",
        formula="hours the contractor reported",
        result_kind="quantity",
        places=3,
    )
    assert claim.quantity == "7.004" and claim.money_cents is None
    assert claim.provenance == PROVENANCE_SELF_REPORTED
    # A 3-place claim may not be silently flattened to 2.
    with pytest.raises(BusinessValueError):
        vendor_claim(
            "7.004",
            unit="hours",
            as_of=AS_OF,
            source="timesheet export",
            formula="hours reported",
            result_kind="quantity",
            places=2,
        )


def test_the_gate_refuses_self_reported_and_accepts_computed_both_arms():
    computed = line_value()
    claim = vendor_claim(
        "6.96",
        unit="each",
        currency="USD",
        as_of=AS_OF,
        source="chat thread",
        formula="what the model typed",
    )
    assert require_code_provenance(computed) is computed
    with pytest.raises(ProvenanceRefused) as excinfo:
        require_code_provenance(claim)
    assert "self_reported" in str(excinfo.value)
    assert "chat thread" in str(excinfo.value)
    # A claim whose number happens to match a real value is *still* refused.
    assert claim.quantity == computed.quantity
    with pytest.raises(ProvenanceRefused):
        require_code_provenance(claim)


def test_the_gate_can_demand_an_unrestated_code_value():
    restated = from_model_output("6.96", line_value())
    assert require_code_provenance(restated) is restated
    with pytest.raises(ProvenanceRefused):
        require_code_provenance(restated, allow_restated=False)
    assert require_code_provenance(line_value(), allow_restated=False) is not None


def test_the_batch_gate_is_all_or_nothing():
    good = [line_value(), tax_value()]
    claim = vendor_claim(
        "5.00",
        unit="each",
        currency="USD",
        as_of=AS_OF,
        source="supplier email",
        formula="supplier quote",
    )
    assert len(require_all_code_provenance(good)) == 2
    with pytest.raises(ProvenanceRefused):
        require_all_code_provenance([good[0], claim, good[1]])
    with pytest.raises(ProvenanceRefused):
        require_code_provenance("6.96")
    with pytest.raises(ProvenanceRefused):
        require_code_provenance(None)


def test_provenance_is_a_closed_set_and_code_is_never_the_default_for_a_claim():
    assert PROVENANCES == (PROVENANCE_CODE, PROVENANCE_MODEL_RESTATED, PROVENANCE_SELF_REPORTED)
    assert line_value().provenance == PROVENANCE_CODE
    assert license_claim().provenance == PROVENANCE_SELF_REPORTED
    with pytest.raises(BusinessValueError):
        line_value(provenance="vendor")


# --------------------------------------------------------------------------- #
# 8. ``--ai-degraded``: no AI lane, same answers.
# --------------------------------------------------------------------------- #
def test_modes_are_a_closed_pair_and_the_cli_flag_maps_onto_them():
    assert BUSINESS_MODES == (MODE_AI, MODE_AI_DEGRADED)
    assert mode_from_argv(["--ai-degraded", "answer"]) == MODE_AI_DEGRADED
    assert mode_from_argv(["answer"]) == MODE_AI
    assert mode_from_argv([]) == MODE_AI
    assert mode_from_argv(["--ai-degraded"]) == MODE_AI_DEGRADED
    for alias in ("ai-degraded", "AI_DEGRADED", "degraded", "no-ai", "  ai-degraded  "):
        assert normalize_mode(alias) == MODE_AI_DEGRADED
    for alias in ("ai", "AI", "normal"):
        assert normalize_mode(alias) == MODE_AI
    for impostor in ("", "offline", "ai_available", None, 0, "yes"):
        with pytest.raises(InvalidMode):
            normalize_mode(impostor)
    with pytest.raises(InvalidMode):
        BusinessContext(mode="no-such-mode")
    assert BusinessContext().mode == MODE_AI


ANSWER_SET = [
    ("line_total", {"unit_price_cents": 199, "quantity": "3"}, "HALF_UP", "each", "USD", "5.97"),
    ("tax_on_cents", {"base_cents": 1050, "rate_percent": "8.875"}, "HALF_UP", "cent", "USD", "0.93"),
    ("percentage_of", {"amount_cents": 25000, "percent": "7.25"}, "HALF_EVEN", "cent", "USD", "18.12"),
    (
        "proration_by_day",
        {"amount_cents": 100000, "days_in_period": 31, "days_used": 10},
        "HALF_UP",
        "cent",
        "USD",
        "322.58",
    ),
    ("quantity_times_price", {"quantity": "1.5", "unit_price": "19.99"}, "HALF_UP", "each", "USD", "29.99"),
    ("unit_cost", {"total_amount_cents": 10000, "quantity": "3"}, "HALF_UP", "cents/each", "", "3333.33"),
]


@pytest.mark.parametrize("formula, inputs, rounding, unit, currency, expected", ANSWER_SET)
@pytest.mark.parametrize(
    "model_text",
    [None, "999.99", "the total is 6.97", "about 1.00", "0.00"],
    ids=["none", "wrong-number", "wrong-prose", "hedged", "zero"],
)
def test_degraded_output_equals_normal_output_for_the_same_inputs(
    formula, inputs, rounding, unit, currency, expected, model_text
):
    kwargs = {"rounding": rounding, "unit": unit, "currency": currency, "as_of": AS_OF}
    normal = BusinessContext(mode=MODE_AI).answer(formula, inputs, **kwargs)
    degraded = BusinessContext(mode=MODE_AI_DEGRADED)
    plain = degraded.answer(formula, inputs, **kwargs)
    ignoring = degraded.answer(formula, inputs, model_text=model_text, **kwargs)
    assert normal == plain == ignoring
    assert normal.quantity == plain.quantity == ignoring.quantity == expected
    assert normal.value_id == ignoring.value_id
    assert normal.inputs_digest == ignoring.inputs_digest
    assert ignoring.provenance == PROVENANCE_CODE
    assert ignoring.mismatch == ""
    assert require_code_provenance(ignoring) is ignoring


def test_degraded_mode_never_even_reads_the_model_text():
    degraded = BusinessContext(mode=MODE_AI_DEGRADED)
    record = degraded.explain(
        "line_total",
        {"unit_price_cents": 199, "quantity": "3.5"},
        rounding="HALF_EVEN",
        unit="each",
        currency="USD",
        as_of=AS_OF,
        model_text="the total is 6.97",
    )
    assert isinstance(record, AnswerRecord)
    assert record.mode == MODE_AI_DEGRADED
    assert record.model_text_ignored is True
    assert record.restatement_reason == "AI_LANE_UNAVAILABLE"
    assert record.value.provenance == PROVENANCE_CODE
    assert record.value.quantity == "6.96"
    assert record.value.mismatch == ""
    quiet = degraded.explain(
        "line_total",
        {"unit_price_cents": 199, "quantity": "3.5"},
        rounding="HALF_EVEN",
        unit="each",
        currency="USD",
        as_of=AS_OF,
    )
    assert quiet.model_text_ignored is False
    assert quiet.restatement_reason == "DEGRADED_CODE_ONLY"
    assert quiet.value == record.value
    # In the normal lane the same prose becomes a recorded mismatch.
    normal = BusinessContext(mode=MODE_AI).explain(
        "line_total",
        {"unit_price_cents": 199, "quantity": "3.5"},
        rounding="HALF_EVEN",
        unit="each",
        currency="USD",
        as_of=AS_OF,
        model_text="the total is 6.97",
    )
    assert normal.model_text_ignored is False
    assert normal.restatement_reason == "MODEL_NUMBER_DISAGREES"
    assert "6.97" in normal.value.mismatch
    assert normal.value.quantity == "6.96"


def test_degraded_mode_still_produces_a_whole_invoice():
    degraded = BusinessContext(mode=MODE_AI_DEGRADED)
    invoice = degraded.answer(
        "line_total",
        {"unit_price_cents": 199, "quantity": "3"},
        rounding="HALF_UP",
        unit="each",
        currency="USD",
        as_of=AS_OF,
    )
    tax = degraded.answer(
        "tax_on_cents",
        {"base_cents": invoice.money_cents, "rate_percent": "8.875"},
        rounding="HALF_UP",
        unit="cent",
        currency="USD",
        as_of=AS_OF,
    )
    # 199 x 3 = 597c; 597 x 8.875% = 52.98375c -> 53c.
    assert (invoice.quantity, tax.quantity) == ("5.97", "0.53")
    batch = require_all_code_provenance([invoice, tax])
    assert [v.provenance for v in batch] == [PROVENANCE_CODE, PROVENANCE_CODE]
    assert degraded.days_between("2026-03-08", "2026-03-09") == 1
    assert degraded.ai_degraded and not degraded.ai_lane_available
    assert BusinessContext().ai_lane_available and not BusinessContext().ai_degraded


def test_degraded_mode_does_not_weaken_the_gate_or_the_calendar():
    degraded = BusinessContext(mode=MODE_AI_DEGRADED)
    with pytest.raises(ProvenanceRefused):
        require_code_provenance(license_claim())
    with pytest.raises(AmbiguousTimestampError):
        degraded.answer(
            "line_total",
            {"unit_price_cents": 199, "quantity": "3"},
            rounding="HALF_UP",
            unit="each",
            currency="USD",
            as_of="2026-11-01T01:30:00",
        )
    with pytest.raises(UnknownFormulaError):
        degraded.answer(
            "not_a_formula",
            {"unit_price_cents": 199, "quantity": "3"},
            rounding="HALF_UP",
            unit="each",
            currency="USD",
            as_of=AS_OF,
        )
    with pytest.raises(BusinessValueError):
        degraded.answer(
            "line_total",
            {"unit_price_cents": 199, "quantity": "3"},
            rounding=None,
            unit="each",
            currency="USD",
            as_of=AS_OF,
        )


def test_the_context_is_frozen_so_its_mode_cannot_be_widened_late():
    ctx = BusinessContext(mode=MODE_AI_DEGRADED)
    assert ctx.mode == MODE_AI_DEGRADED
    with pytest.raises(Exception):
        ctx.mode = MODE_AI
    with pytest.raises(BusinessValueError):
        replace(ctx, mode="nonsense")


def test_nothing_here_touches_the_network_or_the_repository_disk(tmp_path, no_network, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert no_network is True
    value = line_value()
    assert require_code_provenance(value) is value
    assert list(tmp_path.iterdir()) == []
    path = tmp_path / "roundtrip.json"
    path.write_text(json.dumps(value.to_record()), encoding="utf-8")
    assert BusinessValue.from_record(json.loads(path.read_text(encoding="utf-8"))) == value
