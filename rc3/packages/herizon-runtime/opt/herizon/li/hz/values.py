"""Deterministic business values and canonical digests — ARCHITECTURE.md §8, §12.

Money is integer minor units.  A model may restate a value the deterministic layer
computed; it may never be the source of one.  ``exact=True`` is mandatory for model
output, which is why :func:`money` refuses to round silently.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone

MONEY_SCALE = 100
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class BusinessValueError(ValueError):
    """Raised for any value that cannot be proven exact."""


def canonical_json(value: object) -> str:
    """Stable serialization used for every digest in the HZ lane.

    Key order, separators and non-finite floats are pinned so a receipt digest
    computed on Windows equals the one computed on Linux.  The top-level guard below
    is not enough on its own: ``json`` rejects a *nested* non-finite float itself, and
    that error is re-raised as :class:`BusinessValueError` so every rejection of a
    canonizable value is one type.
    """
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        raise BusinessValueError("non-finite float is not canonical")
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
            default=_default,
        )
    except (TypeError, ValueError) as exc:
        raise BusinessValueError(f"not canonicalizable: {exc}") from exc


def _default(value: object) -> object:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, frozenset) or isinstance(value, set):
        return sorted(str(v) for v in value)
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, bytes):
        return "sha256:" + hashlib.sha256(value).hexdigest()
    raise BusinessValueError(f"not canonicalizable: {type(value).__name__}")


def canonical_digest(value: object) -> str:
    """``sha256:<hex>`` over :func:`canonical_json`."""
    return "sha256:" + hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def money(value: object, *, currency: str = "USD", exact: bool = True) -> int:
    """Return integer cents.  Never rounds unless ``exact`` is explicitly False.

    ``exact=False`` exists for measured physics (for example a token count divided
    for a budget), never for money that reaches a user.  Callers that pass
    ``exact=False`` must say so in the surrounding brief.
    """
    if isinstance(value, bool):
        raise BusinessValueError("bool is not money")
    if isinstance(value, int):
        cents = value * MONEY_SCALE
    elif isinstance(value, str):
        text = value.strip()
        match = re.fullmatch(r"([+-]?)(\d+)(?:\.(\d{1,9}))?", text)
        if not match:
            raise BusinessValueError(f"unparsable money string: {text!r}")
        sign, whole, frac = match.groups()
        frac = (frac or "")
        if len(frac) > 2 and exact:
            raise BusinessValueError(f"sub-cent precision needs exact=False: {text!r}")
        scaled = int(frac.ljust(2, "0")[:2]) if frac else 0
        cents = int(whole) * MONEY_SCALE + scaled
        if sign == "-":
            cents = -cents
    elif isinstance(value, float):
        if not exact:
            cents = int(round(value * MONEY_SCALE))
        else:
            raise BusinessValueError(
                "float money is rejected; pass a str or int, or exact=True is required for measurement"
            )
    else:
        raise BusinessValueError(f"unsupported money type: {type(value).__name__}")
    if currency not in ("USD", "EUR", "GBP", "CAD", "AUD", "JPY"):
        raise BusinessValueError(f"unsupported currency {currency}")
    return cents


def cents_to_usd(cents: object) -> str:
    """Minor units to a fixed two-decimal string, truncating nothing."""
    if not isinstance(cents, int) or isinstance(cents, bool):
        raise BusinessValueError("cents must be int")
    sign = "-" if cents < 0 else ""
    magnitude = abs(cents)
    return f"{sign}{magnitude // MONEY_SCALE}.{magnitude % MONEY_SCALE:02d}"


def usd_to_cents(dollars: object) -> int:
    if isinstance(dollars, int) and not isinstance(dollars, bool):
        return dollars * MONEY_SCALE
    return money(dollars, exact=True)


def decimal_quantity(value: object, *, unit: str, places: int = 2) -> str:
    """A non-money exact quantity (inventory counts, hours) pinned to fixed places.

    Rejected rather than rounded: a silent round here is how an on-hand count of
    ``7.004`` becomes a claim of ``7.00``.
    """
    if not isinstance(unit, str) or not unit.strip():
        raise BusinessValueError("unit is required")
    if places < 0 or places > 9:
        raise BusinessValueError("places must be 0..9")
    if isinstance(value, bool):
        raise BusinessValueError("bool is not a quantity")
    text = str(value).strip()
    match = re.fullmatch(r"([+-]?)(\d+)(?:\.(\d+))?", text)
    if not match:
        raise BusinessValueError(f"unparsable quantity: {text!r}")
    sign, whole, frac = match.groups()
    frac = frac or ""
    if len(frac) > places:
        raise BusinessValueError(f"{text!r} needs more than {places} decimal place(s)")
    return f"{'-' if sign == '-' else ''}{whole}.{frac.ljust(places, '0')}" if places else f"{'-' if sign == '-' else ''}{whole}"


def stable_id(kind: str, *parts: object) -> str:
    """Content-derived identifier: same parts, same id, on every platform."""
    if not isinstance(kind, str) or not _ID_RE.match(kind):
        raise BusinessValueError(f"invalid id kind {kind!r}")
    digest = canonical_digest([str(p) for p in parts])
    return f"{kind}-{digest.split(':', 1)[1][:32]}"


def parse_iso8601_utc(value: object) -> datetime:
    """Dates are validated at the boundary and never model-parsed (§8)."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise BusinessValueError(f"unparsable timestamp: {value!r}") from exc
    else:
        raise BusinessValueError("timestamp must be str or datetime")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
