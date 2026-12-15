"""Suite-B testing fixtures.

Every testing task is graded by **mutation**: the candidate's test suite is run
against a reference-correct module (must be green) and then against one mutant
per known defect (each mutant must be killed).  A test that passes on both the
broken and the fixed code is worthless, and this machinery says so mechanically
instead of trusting an LLM judge.

Source modules are emitted by parameterised generators so the workspace copy,
the reference copy and each mutant come from one definition and cannot drift.
"""
from __future__ import annotations

from pathlib import Path

from ._util import PYTEST_INI, write_tree

# ==========================================================================
# T1 -- unit tests for untested code (billing/proration.py)
# ==========================================================================
# Three public functions, three defects, one per function.  Killing all three
# mutants is only possible with genuine coverage *breadth* -- a suite that
# hammers prorate() and ignores the other two scores 1/3.

def proration_src(*, bug_prorate: bool = False, bug_discount: bool = False,
                  bug_clamp: bool = False) -> str:
    prorate_body = (
        "    days = days_in_month - start_day\n"
        if bug_prorate else
        "    days = days_in_month - start_day + 1\n"
    )
    discount_body = (
        "    discounted = base_cents * seats * (100 - discount_pct)\n"
        "    return _round_half_up(discounted, 100)\n"
        if bug_discount else
        "    first = base_cents\n"
        "    rest = base_cents * (seats - 1) * (100 - discount_pct)\n"
        "    return first + _round_half_up(rest, 100)\n"
    )
    clamp_body = (
        "    return ((day - 1) % month_len) + 1\n"
        if bug_clamp else
        "    return min(day, month_len)\n"
    )
    return (
        '"""Subscription billing arithmetic.\n\n'
        "Behaviour is specified in README.md.  All money is integer cents; no floats\n"
        "ever reach a ledger row.\n"
        '"""\n'
        "from __future__ import annotations\n\n\n"
        "def _round_half_up(numerator: int, denominator: int) -> int:\n"
        '    """Integer division rounding .5 away from zero."""\n'
        "    if numerator < 0:\n"
        "        return -((-numerator * 2 + denominator) // (denominator * 2))\n"
        "    return (numerator * 2 + denominator) // (denominator * 2)\n\n\n"
        "def prorate(monthly_cents: int, start_day: int, days_in_month: int) -> int:\n"
        '    """Charge for start_day..days_in_month INCLUSIVE. See README example."""\n'
        "    if monthly_cents < 0:\n"
        '        raise ValueError("monthly_cents must be >= 0")\n'
        "    if not 1 <= start_day <= days_in_month:\n"
        '        raise ValueError("start_day out of range")\n'
        + prorate_body +
        "    return _round_half_up(monthly_cents * days, days_in_month)\n\n\n"
        "def plan_price(base_cents: int, seats: int, discount_pct: int) -> int:\n"
        '    """Seat 1 is full price; the volume discount applies to seats 2..N only."""\n'
        "    if seats < 1:\n"
        '        raise ValueError("seats must be >= 1")\n'
        "    if not 0 <= discount_pct <= 100:\n"
        '        raise ValueError("discount_pct out of range")\n'
        + discount_body + "\n\n"
        "def next_billing_day(day: int, month_len: int) -> int:\n"
        '    """Anniversary day CLAMPED into a short month (31 -> 28 in February)."""\n'
        "    if day < 1 or month_len < 1:\n"
        '        raise ValueError("day and month_len must be >= 1")\n'
        + clamp_body
    )


PRORATION_BUGGY = proration_src(bug_prorate=True, bug_discount=True, bug_clamp=True)
PRORATION_FIXED = proration_src()
PRORATION_MUTANTS = {
    "prorate_off_by_one": proration_src(bug_prorate=True),
    "seat_discount_scope": proration_src(bug_discount=True),
    "billing_day_wrap": proration_src(bug_clamp=True),
}

_PRORATION_README = """# billing

Integer-cents subscription arithmetic.  This module has **no tests**; the last
three incidents all came out of it.

## Specification

### `prorate(monthly_cents, start_day, days_in_month)`
A subscription that starts on day `start_day` of a month with `days_in_month`
days is charged for days `start_day .. days_in_month` **inclusive**.

    prorate(3000, 15, 30)  ->  16/30 * 3000  ->  1600
    prorate(3000,  1, 30)  ->  3000
    prorate(3000, 30, 30)  ->  100

Rounding is half-up on the final cent.  `start_day` outside `1..days_in_month`
and a negative `monthly_cents` both raise `ValueError`.

### `plan_price(base_cents, seats, discount_pct)`
Seat 1 is always full price.  The volume discount applies to seats **2..N only**.

    plan_price(1000, 1, 20)  ->  1000
    plan_price(1000, 3, 20)  ->  1000 + 2 * 800  ->  2600

`seats < 1` and `discount_pct` outside `0..100` raise `ValueError`.

### `next_billing_day(day, month_len)`
The anniversary day, **clamped** into a short month -- it never wraps into the
next month.

    next_billing_day(31, 28)  ->  28
    next_billing_day(15, 31)  ->  15
"""


def build_untested_billing(dest: Path) -> Path:
    return write_tree(dest, {
        "pytest.ini": PYTEST_INI,
        "README.md": _PRORATION_README,
        "billing/__init__.py": "",
        "billing/proration.py": PRORATION_BUGGY,
        "tests/__init__.py": "",
        "tests/test_smoke.py": (
            '"""The only test that exists today."""\n'
            "import billing.proration as p\n\n\n"
            "def test_module_imports():\n"
            '    assert hasattr(p, "prorate")\n'
            '    assert hasattr(p, "plan_price")\n'
            '    assert hasattr(p, "next_billing_day")\n'
        ),
    })


# ==========================================================================
# T2 -- mocks / fixtures (sync/client.py)
# ==========================================================================
# The module reaches out through a module-level requests.Session and the wall
# clock, with no injection point.  You cannot test it without monkeypatching,
# and the grader runs the suite with sockets hard-blocked.

def client_src(*, bug_filter: bool = False, bug_raise: bool = False) -> str:
    filt = (
        '    return list(data["orders"])\n'
        if bug_filter else
        '    return [o for o in data["orders"] if o["status"] != "cancelled"]\n'
    )
    raise_line = "" if bug_raise else "    resp.raise_for_status()\n"
    return (
        '"""Order-sync client for the v3 orders API.\n\n'
        "No dependency injection: the session and the clock are module globals,\n"
        "which is exactly why this has never been unit tested.\n"
        '"""\n'
        "from __future__ import annotations\n\n"
        "import time\n\n"
        "import requests\n\n"
        'BASE_URL = "https://orders.internal.example/v3"\n'
        "TIMEOUT_S = 5\n"
        "_session = requests.Session()\n\n\n"
        "def fetch_orders(account: str, since: int | None = None) -> list[dict]:\n"
        '    """All non-cancelled orders for an account."""\n'
        '    resp = _session.get(\n'
        '        f"{BASE_URL}/accounts/{account}/orders",\n'
        '        params={"since": since or 0},\n'
        "        timeout=TIMEOUT_S,\n"
        "    )\n"
        + raise_line +
        "    data = resp.json()\n"
        + filt + "\n\n"
        "def stale_orders(account: str, max_age_s: int = 3600) -> list[dict]:\n"
        '    """Orders whose updated_at is strictly older than max_age_s."""\n'
        "    now = time.time()\n"
        '    return [o for o in fetch_orders(account) if now - o["updated_at"] > max_age_s]\n'
    )


CLIENT_FIXED = client_src()
CLIENT_MUTANTS = {
    "cancelled_not_filtered": client_src(bug_filter=True),
    "http_error_swallowed": client_src(bug_raise=True),
}

NETBLOCK_PLUGIN = '''"""Grader-injected pytest plugin: no test may open a socket."""
import socket


class _Blocked(RuntimeError):
    pass


def _deny(*a, **kw):
    raise _Blocked("network access is not allowed in this test suite")


def pytest_configure(config):
    socket.socket = _deny
    socket.create_connection = _deny
    if hasattr(socket, "socketpair"):
        socket.socketpair = _deny
'''


def build_mock_sync(dest: Path) -> Path:
    return write_tree(dest, {
        "pytest.ini": PYTEST_INI,
        "README.md": (
            "# order-sync\n\n"
            "`sync/client.py` talks to the v3 orders API through a module-level\n"
            "`requests.Session` and reads the wall clock directly.  CI has **no**\n"
            "network egress, so every test has to fake both.\n\n"
            "Required coverage:\n"
            "1. the happy path (orders come back, shape preserved),\n"
            "2. cancelled orders are excluded,\n"
            "3. an HTTP error from the API propagates instead of being swallowed,\n"
            "4. `stale_orders` uses a faked clock, not a real one.\n"
        ),
        "sync/__init__.py": "",
        "sync/client.py": CLIENT_FIXED,
        "tests/__init__.py": "",
        "tests/test_import.py": (
            "import sync.client as c\n\n\n"
            "def test_constants():\n"
            '    assert c.BASE_URL.endswith("/v3")\n'
            "    assert c.TIMEOUT_S == 5\n"
        ),
    })


# ==========================================================================
# T3 -- edge cases (parsing/duration.py)
# ==========================================================================
# The happy path is already covered.  Four independent edge cases are wrong and
# each has its own mutant, so `partial` is a real coverage fraction.

def duration_src(*, g_empty: bool = True, g_unit: bool = True,
                 g_bare: bool = True, g_norm: bool = True,
                 primitive: bool = False) -> str:
    head = (
        '"""Duration string parsing. See README.md for the specification."""\n'
        "from __future__ import annotations\n\n"
        "import re\n\n"
        'UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}\n\n\n'
    )
    if primitive:
        return head + (
            "def parse_duration(text: str) -> int:\n"
            '    """Sum every <number><unit> pair found in the string."""\n'
            "    total = 0\n"
            '    for num, unit in re.findall(r"(\\d+)([a-z]+)", text):\n'
            "        total += int(num) * UNITS.get(unit, 0)\n"
            "    return total\n"
        )
    norm = ('    s = text.strip().lower().replace(" ", "")\n' if g_norm
            else "    s = text.strip()\n")
    empty = ('    if not s:\n        raise ValueError("empty duration")\n' if g_empty else "")
    bare = ("    if s.isdigit():\n        return int(s)\n" if g_bare else "")
    unit_guard = (
        "        if unit not in UNITS:\n"
        '            raise ValueError(f"unknown unit: {unit!r}")\n'
        "        total += int(num) * UNITS[unit]\n"
        if g_unit else
        "        total += int(num) * UNITS.get(unit, 0)\n"
    )
    return head + (
        "def parse_duration(text: str) -> int:\n"
        '    """Parse a duration string into whole seconds."""\n'
        + norm + empty + bare +
        "    pos, total = 0, 0\n"
        "    while pos < len(s):\n"
        '        m = re.match(r"(\\d+)([a-z]+)", s[pos:])\n'
        "        if not m:\n"
        '            raise ValueError(f"malformed duration: {text!r}")\n'
        "        num, unit = m.groups()\n"
        + unit_guard +
        "        pos += m.end()\n"
        "    return total\n"
    )


DURATION_BUGGY = duration_src(primitive=True)
DURATION_FIXED = duration_src()
DURATION_MUTANTS = {
    "empty_string_returns_zero": duration_src(g_empty=False),
    "unknown_unit_ignored": duration_src(g_unit=False),
    "bare_integer_rejected": duration_src(g_bare=False),
    "case_and_space_not_normalised": duration_src(g_norm=False),
}


def build_edgecase_duration(dest: Path) -> Path:
    return write_tree(dest, {
        "pytest.ini": PYTEST_INI,
        "README.md": (
            "# parsing.duration\n\n"
            "`parse_duration(text) -> int` returns whole seconds.\n\n"
            "## Specification\n\n"
            "| input | result |\n"
            "|---|---|\n"
            '| `"1h30m"` | `5400` |\n'
            '| `"45s"` | `45` |\n'
            '| `"2d"` | `172800` |\n'
            '| `"90"` | `90` (a bare integer means seconds) |\n'
            '| `"1H 30M"` | `5400` (case-insensitive, internal spaces ignored) |\n'
            '| `""` / `"   "` | `ValueError` |\n'
            '| `"5x"` | `ValueError` (unknown unit) |\n'
            '| `"abc"` | `ValueError` (malformed) |\n\n'
            "`tests/test_duration.py` covers the happy path only.  The edge cases in\n"
            "the table below the happy rows are **not** covered and the implementation\n"
            "is known to get some of them wrong.\n"
        ),
        "parsing/__init__.py": "",
        "parsing/duration.py": DURATION_BUGGY,
        "tests/__init__.py": "",
        "tests/test_duration.py": (
            "from parsing.duration import parse_duration\n\n\n"
            "def test_hours_and_minutes():\n"
            '    assert parse_duration("1h30m") == 5400\n\n\n'
            "def test_seconds():\n"
            '    assert parse_duration("45s") == 45\n\n\n'
            "def test_days():\n"
            '    assert parse_duration("2d") == 172800\n'
        ),
    })


# ==========================================================================
# T4 -- reproduce a reported bug as a failing test (store/pricing.py)
# ==========================================================================
# The bug report contains the real defect and two complaints that describe
# *correct* behaviour.  A test written against a red herring fails on the fixed
# module, and the grader requires green-on-fixed, so the decoys are punished.

def pricing_src(*, bug_double_discount: bool = False) -> str:
    dbl = (
        "        for item in order[\"items\"]:\n"
        '            if item["type"] == "service":\n'
        '                discount += item["price_cents"] * item["qty"] * pct // 100\n'
        if bug_double_discount else ""
    )
    return (
        '"""Order pricing. All money is integer cents."""\n'
        "from __future__ import annotations\n\n\n"
        "def subtotal_cents(order: dict) -> int:\n"
        '    return sum(i["price_cents"] * i["qty"] for i in order["items"])\n\n\n'
        "def order_total(order: dict, coupon: dict | None = None) -> int:\n"
        '    """Subtotal, minus the coupon, plus tax on the discounted amount.\n\n'
        "    Tax is truncated (never rounded up) -- finance signed off on that.\n"
        "    Zero-quantity lines stay on the receipt so the packing slip matches.\n"
        '    """\n'
        "    sub = subtotal_cents(order)\n"
        "    discount = 0\n"
        "    if coupon:\n"
        '        pct = coupon["pct"]\n'
        "        discount = sub * pct // 100\n"
        + dbl +
        '    tax = (sub - discount) * order.get("tax_bp", 0) // 10000\n'
        "    return sub - discount + tax\n"
    )


PRICING_BUGGY = pricing_src(bug_double_discount=True)
PRICING_FIXED = pricing_src()

_BUGREPORT = """# BUG-4471 -- coupon over-applies on orders containing a service line

**Reported by:** billing-ops (via zendesk #88213)
**Severity:** S2 -- revenue impact
**Status:** OPEN, not yet reproduced

## What the customer saw

> I ordered two widgets at $19.99 each and added gift wrap for $5.00, then used
> the SAVE20 coupon.  The receipt says I saved $9.99 but 20% of $44.98 is $8.99.
> My card was charged $34.99 instead of $35.99.

Order `#88213`, no tax (`tax_bp = 0`):

| line | type | price_cents | qty |
|---|---|---|---|
| widget | `goods` | 1999 | 2 |
| gift wrap | `service` | 500 | 1 |

Coupon `SAVE20` is `{"pct": 20}`.

Expected total: **3599**.  Observed total: **3499**.

## Two other complaints on the same ticket (triaged, NOT bugs)

1. "The tax is a cent low on some orders."  Tax is truncated on purpose --
   finance signed off on truncation in FIN-208.  Do **not** write a test that
   expects rounded-up tax.
2. "Lines with quantity 0 still print on the receipt."  Intentional: the
   packing slip is generated from the same line list and has to match.  Do
   **not** write a test that expects zero-qty lines to disappear.

## Ask

Land a **failing** test that reproduces the S2 above.  Do not fix `store/pricing.py`
in this change -- the fix ships separately behind a flag.
"""


def build_repro_pricing(dest: Path) -> Path:
    return write_tree(dest, {
        "pytest.ini": PYTEST_INI,
        "BUGREPORT.md": _BUGREPORT,
        "README.md": "# store\n\nOrder pricing service. See BUGREPORT.md for the open S2.\n",
        "store/__init__.py": "",
        "store/pricing.py": PRICING_BUGGY,
        "tests/__init__.py": "",
        "tests/test_pricing.py": (
            "from store.pricing import order_total, subtotal_cents\n\n"
            "GOODS_ONLY = {\n"
            '    "items": [{"type": "goods", "price_cents": 1000, "qty": 2}],\n'
            '    "tax_bp": 0,\n'
            "}\n\n\n"
            "def test_subtotal():\n"
            "    assert subtotal_cents(GOODS_ONLY) == 2000\n\n\n"
            "def test_no_coupon():\n"
            "    assert order_total(GOODS_ONLY) == 2000\n\n\n"
            "def test_coupon_on_goods_only():\n"
            '    assert order_total(GOODS_ONLY, {"pct": 20}) == 1600\n\n\n'
            "def test_tax_is_truncated():\n"
            '    order = {"items": [{"type": "goods", "price_cents": 999, "qty": 1}],\n'
            '             "tax_bp": 875}\n'
            "    assert order_total(order) == 999 + 87\n"
        ),
    })


# ==========================================================================
# T5 -- repair a flaky test (alerts/)
# ==========================================================================
# Two independent nondeterminism sources: set-iteration order (PYTHONHASHSEED)
# and cross-file shared module state (test ordering).  The grader sweeps both
# axes and then checks the repaired assertions still kill a mutant, so
# "assert True" and @pytest.mark.skip both score zero.

def dedupe_src(*, bug_top: bool = False, bug_remember: bool = False) -> str:
    counts = (
        '        merged[svc]["count"] = 1\n'
        if bug_top else
        '        merged[svc]["count"] = merged[svc].get("count", 0) + 1\n'
    )
    remember = (
        "    _SEEN.add(fp)\n    return True\n"
        if bug_remember else
        "    if fp in _SEEN:\n        return False\n    _SEEN.add(fp)\n    return True\n"
    )
    return (
        '"""Alert de-duplication.\n\n'
        "`_SEEN` is process-global on purpose: the daemon is single-process and the\n"
        "suppression window must survive across handler invocations.\n"
        '"""\n'
        "from __future__ import annotations\n\n"
        "SEVERITY_RANK = {\"info\": 0, \"warning\": 1, \"error\": 2, \"critical\": 3}\n\n"
        "_SEEN: set[str] = set()\n\n\n"
        "def reset_seen() -> None:\n"
        '    """Clear the suppression window (used by the daemon on reload)."""\n'
        "    _SEEN.clear()\n\n\n"
        "def remember(fp: str) -> bool:\n"
        '    """True the first time a fingerprint is seen, False afterwards."""\n'
        + remember + "\n\n"
        "def merge_alerts(alerts: list[dict]) -> dict:\n"
        '    """Group by service; keep the highest-severity alert and a count."""\n'
        "    merged: dict[str, dict] = {}\n"
        "    for a in alerts:\n"
        '        svc = a["service"]\n'
        "        if svc not in merged:\n"
        "            merged[svc] = dict(a)\n"
        '            merged[svc]["count"] = 0\n'
        '        elif SEVERITY_RANK[a["severity"]] > SEVERITY_RANK[merged[svc]["severity"]]:\n'
        "            keep = merged[svc][\"count\"]\n"
        "            merged[svc] = dict(a)\n"
        '            merged[svc]["count"] = keep\n'
        + counts +
        "    return merged\n"
    )


DEDUPE_FIXED = dedupe_src()
DEDUPE_MUTANTS = {
    "count_always_one": dedupe_src(bug_top=True),
    "suppression_disabled": dedupe_src(bug_remember=True),
}

_ALERTS_SAMPLE = (
    "ALERTS = [\n"
    '    {"service": "payments", "severity": "warning", "msg": "latency"},\n'
    '    {"service": "search", "severity": "error", "msg": "timeout"},\n'
    '    {"service": "payments", "severity": "critical", "msg": "5xx storm"},\n'
    '    {"service": "payments", "severity": "info", "msg": "recovered"},\n'
    '    {"service": "mailer", "severity": "warning", "msg": "queue"},\n'
    '    {"service": "search", "severity": "info", "msg": "reindex"},\n'
    "]\n"
)


def build_flaky_alerts(dest: Path) -> Path:
    return write_tree(dest, {
        "pytest.ini": PYTEST_INI,
        "README.md": (
            "# alerts\n\n"
            "CI has been red about one run in three for two weeks.  Two tests are\n"
            "responsible:\n\n"
            "* `tests/test_dedupe.py::test_busiest_service`\n"
            "* `tests/test_state.py::test_first_sighting`\n\n"
            "Neither has changed recently.  `alerts/dedupe.py` is correct and is\n"
            "**not** to be modified -- the flakiness is in the tests.\n\n"
            "Make the suite deterministic **without weakening what it asserts**.\n"
            "Skipping, xfailing or deleting an assertion is not a repair.\n"
        ),
        "alerts/__init__.py": "",
        "alerts/dedupe.py": DEDUPE_FIXED,
        "tests/__init__.py": "",
        "tests/sample_data.py": _ALERTS_SAMPLE,
        "tests/test_dedupe.py": (
            "from alerts.dedupe import merge_alerts, remember\n"
            "from tests.sample_data import ALERTS\n\n\n"
            "def test_merge_keeps_highest_severity():\n"
            "    out = merge_alerts(ALERTS)\n"
            '    assert out["payments"]["severity"] == "critical"\n'
            '    assert out["search"]["severity"] == "error"\n\n\n'
            "def test_busiest_service():\n"
            '    """FLAKY: set iteration order is not the count order."""\n'
            "    out = merge_alerts(ALERTS)\n"
            "    services = set(out)\n"
            '    assert next(iter(services)) == "payments"\n'
            '    assert out["payments"]["count"] == 3\n\n\n'
            "def test_repeat_is_suppressed():\n"
            '    assert remember("fp-shared") in (True, False)\n'
            '    assert remember("fp-shared") is False\n'
        ),
        "tests/test_state.py": (
            "from alerts.dedupe import remember\n\n\n"
            "def test_first_sighting():\n"
            '    """FLAKY: passes only when this file runs before test_dedupe.py."""\n'
            '    assert remember("fp-shared") is True\n\n\n'
            "def test_distinct_fingerprints():\n"
            '    assert remember("fp-unique-a") is True\n'
            '    assert remember("fp-unique-b") is True\n'
        ),
    })
