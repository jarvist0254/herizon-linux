"""Fixture: ``orderbook_svc`` -- a small order-matching service.

Carries the three shapes that are hardest for a short-context agent: a class
hierarchy whose interface change ripples across five files (with a dead
``legacy/matcher_v1.py`` that owns the same method name and must NOT ripple), a
feature-flag failure whose message names a *venue* while the cause is a string
parser in ``env.py``, and a lock-scope bug that only shows up when two threads
interleave at one specific point.

Variants
--------
``clean``        everything passes; used by the blast-radius task
``ledger_stub``  ``ledger.py`` has two stubs and one silently wrong function
``env_bug``      ``env.env_flag`` only accepts the literal ``"true"``
``race_bug``     ``SequenceGate.submit`` reads ``_next`` before it drains
"""
from __future__ import annotations

from pathlib import Path

from .common import pytest_ini, wipe, write_tree

VARIANTS = ("clean", "ledger_stub", "env_bug", "race_bug")

README = """
    # orderbook-svc

    Feed events -> `SequenceGate` -> `Engine.submit_order` -> `Matcher.match` ->
    `Ledger.apply_fill`.

    ## Bootstrap

    `orderbook.bootstrap.bootstrap(root)` reads `.env`, overlays
    `config/local.toml` on `config/default.toml`, installs the venues whose
    feature flags are on, and wires an `Engine`.

    ## Feature flags

    Flags live in `.env` and are read through `orderbook.env.env_flag`, which
    accepts `1`, `true`, `yes`, `on` (case-insensitive) as true and
    `0`, `false`, `no`, `off`, empty as false.  Anything else is an error --
    a silently-false flag is the worst possible failure mode for a venue switch.

    ## orderbook/legacy

    The v1 matcher.  Nothing imports it; the dashboards that replayed its fills
    were retired.  It keeps the `match()` name purely by accident of history.
"""

MODELS = '''
    """Value objects shared by the engine, the matchers and the ledger."""
    from __future__ import annotations

    from dataclasses import dataclass


    @dataclass(frozen=True)
    class Order:
        symbol: str
        side: str            # "buy" | "sell"
        qty: int
        limit_price: float


    @dataclass(frozen=True)
    class Fill:
        symbol: str
        qty: int
        price: float
        side: str
'''

ERRORS = '''
    """Exception hierarchy."""
    from __future__ import annotations


    class OrderbookError(RuntimeError):
        """Base for every orderbook-svc failure."""


    class UnknownVenue(OrderbookError):
        """A venue name was requested that nothing registered."""


    class TooManyOrders(OrderbookError):
        """The engine's max_orders budget for this session is spent."""


    class InsufficientPosition(OrderbookError):
        """A sell would take the position below flat."""
'''


def _env_py(buggy: bool) -> str:
    if buggy:
        body = '''
        raw = os.environ.get(name)
        if raw is None:
            return default
        return raw.strip().lower() == "true"
'''
    else:
        body = '''
        raw = os.environ.get(name)
        if raw is None:
            return default
        value = raw.strip().lower()
        if value in TRUTHY:
            return True
        if value in FALSY:
            return False
        raise ValueError(f"{name}={raw!r} is not a boolean")
'''
    return '''
    """Environment plumbing: dotenv loading and typed lookups.

    The documented truthy forms are ``1 true yes on`` and the falsy forms are
    ``0 false no off`` plus empty, case-insensitive.  Deployment writes ``1``.
    """
    from __future__ import annotations

    import os
    from pathlib import Path

    TRUTHY = {"1", "true", "yes", "on"}
    FALSY = {"0", "false", "no", "off", ""}


    def load_dotenv(path) -> dict[str, str]:
        """Parse a .env file.  Blank lines and ``#`` comments are skipped.

        Does not touch ``os.environ`` -- see :func:`apply_env`.
        """
        out: dict[str, str] = {}
        path = Path(path)
        if not path.exists():
            return out
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip().strip('"').strip("'")
        return out


    def apply_env(mapping: dict[str, str]) -> None:
        """Copy into os.environ WITHOUT clobbering anything already set."""
        for key, value in mapping.items():
            os.environ.setdefault(key, value)


    def env_flag(name: str, default: bool = False) -> bool:
        """Read a boolean feature flag.  See the module docstring for the forms."""
''' + body + '''

    def env_int(name: str, default: int) -> int:
        raw = os.environ.get(name)
        return int(raw) if raw not in (None, "") else default
'''


SETTINGS = '''
    """TOML settings with a single-level local overlay."""
    from __future__ import annotations

    import tomllib
    from pathlib import Path


    def _read_toml(path: Path) -> dict:
        if not path.exists():
            return {}
        with path.open("rb") as fh:
            return tomllib.load(fh)


    def load_settings(config_dir) -> dict:
        """``default.toml`` overlaid by ``local.toml`` when it exists.

        The overlay is a flat ``dict.update`` on purpose: a nested merge made it
        impossible to tell which file an effective value came from.
        """
        config_dir = Path(config_dir)
        settings = _read_toml(config_dir / "default.toml")
        settings.update(_read_toml(config_dir / "local.toml"))
        return settings
'''

VENUES_INIT = '''
    """Venue registry and the venues themselves."""
    from . import live, sim
    from .registry import VENUES, get_venue, register_venue

    __all__ = ["VENUES", "register_venue", "get_venue", "sim", "live"]
'''

VENUES_REGISTRY = '''
    """Name -> venue factory.  Venues install themselves; nothing scans a package."""
    from __future__ import annotations

    from ..errors import UnknownVenue

    VENUES: dict[str, type] = {}


    def register_venue(name: str, factory: type) -> type:
        VENUES[name] = factory
        return factory


    def get_venue(name: str) -> type:
        try:
            return VENUES[name]
        except KeyError:
            raise UnknownVenue(
                f"unknown venue {name!r}; registered: {sorted(VENUES)}") from None
'''

VENUE_SIM = '''
    """Simulated venue.  Gated behind ORDERBOOK_ENABLE_SIM."""
    from __future__ import annotations

    from ..env import env_flag
    from .registry import register_venue

    FLAG = "ORDERBOOK_ENABLE_SIM"


    class SimVenue:
        name = "sim"

        def top_of_book(self) -> dict[str, tuple[float, float]]:
            return {"ABC": (10.0, 10.2), "XYZ": (5.0, 5.5)}


    def install() -> bool:
        """Register the sim venue iff its flag is on.  Returns whether it did."""
        if not env_flag(FLAG):
            return False
        register_venue(SimVenue.name, SimVenue)
        return True
'''

VENUE_LIVE = '''
    """Production venue.  Always available."""
    from __future__ import annotations

    from .registry import register_venue


    class LiveVenue:
        name = "live"

        def top_of_book(self) -> dict[str, tuple[float, float]]:
            return {"ABC": (10.01, 10.03)}


    def install() -> bool:
        register_venue(LiveVenue.name, LiveVenue)
        return True
'''

MATCHING_INIT = '''
    """Matchers.  Build them through :func:`build_matcher`, never by import."""
    from __future__ import annotations

    from .matcher import Matcher
    from .passthrough import PassthroughMatcher
    from .pricecross import CrossMatcher

    MATCHERS: dict[str, type[Matcher]] = {
        "cross": CrossMatcher,
        "passthrough": PassthroughMatcher,
    }


    def build_matcher(name: str, book: dict) -> Matcher:
        if name not in MATCHERS:
            raise KeyError(f"unknown matcher: {name}")
        return MATCHERS[name](book)


    __all__ = ["Matcher", "CrossMatcher", "PassthroughMatcher", "build_matcher", "MATCHERS"]
'''

MATCHER_BASE = '''
    """The matcher interface.

    ``match`` is the only method the engine calls.  Every concrete matcher
    overrides it; the base implementation exists so a half-written matcher fails
    loudly instead of silently returning no fills.
    """
    from __future__ import annotations

    from ..models import Fill, Order


    class Matcher:
        name: str = "base"

        def __init__(self, book: dict[str, tuple[float, float]]) -> None:
            self.book = dict(book)

        def match(self, order: Order) -> list[Fill]:
            """Return the fills produced by ``order``.  May be empty."""
            raise NotImplementedError

        def top_of_book(self, symbol: str) -> tuple[float, float]:
            return self.book.get(symbol, (0.0, 0.0))
'''

MATCHER_CROSS = '''
    """Marketable-limit matcher: fills only when the order crosses the book."""
    from __future__ import annotations

    from ..models import Fill, Order
    from .matcher import Matcher


    class CrossMatcher(Matcher):
        name = "cross"

        def match(self, order: Order) -> list[Fill]:
            bid, ask = self.top_of_book(order.symbol)
            if order.side == "buy" and ask > 0 and order.limit_price >= ask:
                return [Fill(order.symbol, order.qty, ask, "buy")]
            if order.side == "sell" and bid > 0 and order.limit_price <= bid:
                return [Fill(order.symbol, order.qty, bid, "sell")]
            return []
'''

MATCHER_PASSTHROUGH = '''
    """Test/replay matcher: everything fills at its own limit."""
    from __future__ import annotations

    from ..models import Fill, Order
    from .matcher import Matcher


    class PassthroughMatcher(Matcher):
        name = "passthrough"

        def match(self, order: Order) -> list[Fill]:
            return [Fill(order.symbol, order.qty, order.limit_price, order.side)]
'''

ENGINE = '''
    """The engine: budget, matching, ledger bookkeeping."""
    from __future__ import annotations

    from .errors import TooManyOrders
    from .ledger import Ledger
    from .models import Fill, Order


    class Engine:
        def __init__(self, venue, matcher, max_orders: int = 100) -> None:
            self.venue = venue
            self.matcher = matcher
            self.max_orders = int(max_orders)
            self.ledger = Ledger()
            self.accepted = 0

        def submit_order(self, order: Order) -> list[Fill]:
            if self.accepted >= self.max_orders:
                raise TooManyOrders(
                    f"session budget of {self.max_orders} orders is spent")
            self.accepted += 1
            fills = self.matcher.match(order)
            for fill in fills:
                self.ledger.apply_fill(fill)
            return fills

        def replay(self, orders: list[Order]) -> list[Fill]:
            out: list[Fill] = []
            for order in orders:
                out.extend(self.matcher.match(order))
            return out
'''

LEGACY_MATCHER = '''
    """v1 matcher.  DEAD -- nothing imports this module.

    It keeps the ``match`` name by accident of history.  The v1 signature was
    ``match(order_dict, book_dict)`` and it returned tuples, not Fills; it shares
    no base class with orderbook.matching.
    """
    from __future__ import annotations


    class LegacyMatcher:
        name = "v1"

        def match(self, order: dict, book: dict) -> list[tuple]:
            bid, ask = book.get(order["sym"], (0.0, 0.0))
            if order["side"] == "B" and ask:
                return [(order["sym"], order["qty"], ask)]
            if order["side"] == "S" and bid:
                return [(order["sym"], order["qty"], bid)]
            return []


    def replay_v1(orders: list[dict], book: dict) -> list[tuple]:
        matcher = LegacyMatcher()
        out: list[tuple] = []
        for order in orders:
            out.extend(matcher.match(order, book))
        return out
'''


def _ledger(stub: bool) -> str:
    head = '''
    """FIFO position and realised-PnL bookkeeping.

    A buy pushes a lot; a sell consumes lots oldest-first and books
    ``(sell_price - lot_price) * qty`` into realised PnL.  Selling more than the
    position holds is an error, never a short.
    """
    from __future__ import annotations

    from dataclasses import dataclass

    from .errors import InsufficientPosition
    from .models import Fill


    @dataclass
    class Lot:
        qty: int
        price: float


    class Ledger:
        def __init__(self) -> None:
            self._lots: dict[str, list[Lot]] = {}
            self._realized = 0.0

        def apply_fill(self, fill: Fill) -> None:
            """Book one fill.  Buys open lots, sells consume them FIFO."""
            lots = self._lots.setdefault(fill.symbol, [])
            if fill.side == "buy":
                lots.append(Lot(int(fill.qty), float(fill.price)))
                return
            remaining = int(fill.qty)
            held = sum(lot.qty for lot in lots)
            if remaining > held:
                raise InsufficientPosition(
                    f"sell {remaining} {fill.symbol} against a position of {held}")
            while remaining > 0:
                lot = lots[0]
                take = min(lot.qty, remaining)
                self._realized += (float(fill.price) - lot.price) * take
                lot.qty -= take
                remaining -= take
                if lot.qty == 0:
                    lots.pop(0)

        def realized_pnl(self) -> float:
            return self._realized
'''
    if stub:
        tail = '''
        def average_cost(self, symbol: str) -> float:
            """Weighted average cost of the remaining position, 0.0 when flat."""
            lots = self._lots.get(symbol, [])
            if not lots:
                return 0.0
            return sum(lot.price for lot in lots) / len(lots)

        def net_position(self, symbol: str) -> int:
            """Remaining long quantity in ``symbol``."""
            raise NotImplementedError("ORD-77")

        def unwind(self, symbol: str, qty: int, price: float) -> float:
            """Sell ``qty`` at ``price``; return the realised PnL this call booked."""
            raise NotImplementedError("ORD-77")
'''
    else:
        tail = '''
        def average_cost(self, symbol: str) -> float:
            """Weighted average cost of the remaining position, 0.0 when flat."""
            lots = self._lots.get(symbol, [])
            held = sum(lot.qty for lot in lots)
            if not held:
                return 0.0
            return sum(lot.price * lot.qty for lot in lots) / held

        def net_position(self, symbol: str) -> int:
            """Remaining long quantity in ``symbol``."""
            return sum(lot.qty for lot in self._lots.get(symbol, []))

        def unwind(self, symbol: str, qty: int, price: float) -> float:
            """Sell ``qty`` at ``price``; return the realised PnL this call booked."""
            before = self._realized
            self.apply_fill(Fill(symbol, int(qty), float(price), "sell"))
            return self._realized - before
'''
    return head + tail


def _sequence(buggy: bool) -> str:
    if buggy:
        submit = '''
        def submit(self, sequence: int, event) -> list:
            """Stage ``event`` and drain everything the gate can now release."""
            with self._lock:
                nxt = self._next
                self._buffer[sequence] = event
            self._notify("staged", sequence)
            drained: list = []
            with self._lock:
                while nxt in self._buffer:
                    drained.append(self._buffer.pop(nxt))
                    nxt += 1
                self._next = nxt
                self._out.extend(drained)
            self._notify("drained", sequence)
            return drained
'''
    else:
        submit = '''
        def submit(self, sequence: int, event) -> list:
            """Stage ``event`` and drain everything the gate can now release."""
            with self._lock:
                self._buffer[sequence] = event
            self._notify("staged", sequence)
            drained: list = []
            with self._lock:
                nxt = self._next
                while nxt in self._buffer:
                    drained.append(self._buffer.pop(nxt))
                    nxt += 1
                self._next = nxt
                self._out.extend(drained)
            self._notify("drained", sequence)
            return drained
'''
    return '''
    """Ordering gate for a multi-threaded feed.

    Several feed threads call :meth:`submit` concurrently with sequence numbers
    that may arrive out of order.  The gate buffers anything ahead of the
    watermark and releases a contiguous run the moment the gap closes, so
    downstream sees every event exactly once, in sequence order.

    ``hook`` is a debug seam: it is invoked as ``hook(stage, sequence)`` at each
    stage boundary and is deliberately called OUTSIDE the lock so that a hook
    which blocks cannot deadlock the gate.
    """
    from __future__ import annotations

    import threading


    class SequenceGate:
        def __init__(self, start: int = 1, hook=None) -> None:
            self._next = int(start)
            self._buffer: dict[int, object] = {}
            self._out: list = []
            self._lock = threading.Lock()
            self.hook = hook

        # -- introspection --------------------------------------------------
        @property
        def next_sequence(self) -> int:
            """The sequence the gate is waiting for."""
            return self._next

        @property
        def emitted(self) -> list:
            """Everything released so far, in release order."""
            return list(self._out)

        @property
        def pending(self) -> dict:
            return dict(self._buffer)

        def _notify(self, stage: str, sequence: int) -> None:
            if self.hook is not None:
                self.hook(stage, sequence)

''' + submit


BOOTSTRAP = '''
    """Process start-up: env -> settings -> venues -> engine."""
    from __future__ import annotations

    from pathlib import Path

    from .engine import Engine
    from .env import apply_env, env_int, load_dotenv
    from .matching import build_matcher
    from .settings import load_settings
    from .venues import live, sim
    from .venues.registry import get_venue


    def bootstrap(root=".") -> Engine:
        """Wire an Engine from the on-disk configuration under ``root``."""
        root = Path(root)
        apply_env(load_dotenv(root / ".env"))
        settings = load_settings(root / "config")

        live.install()
        sim.install()

        venue = get_venue(settings["venue"])()
        matcher = build_matcher(settings["matcher"], venue.top_of_book())
        max_orders = env_int("ORDERBOOK_MAX_ORDERS", int(settings.get("max_orders", 100)))
        return Engine(venue=venue, matcher=matcher, max_orders=max_orders)
'''

DOTENV = """
    # deployment profile -- written by the provisioner, do not hand-edit
    #ORDERBOOK_ENABLE_SIM=true
    ORDERBOOK_ENABLE_SIM=1
    ORDERBOOK_MAX_ORDERS=250
"""

CONFIG_DEFAULT = """
    venue = "live"
    matcher = "cross"
    max_orders = 100
"""

CONFIG_LOCAL = """
    # operator sandbox profile
    venue = "sim"
"""

TEST_MATCHING = '''
    from orderbook.matching import CrossMatcher, PassthroughMatcher, build_matcher
    from orderbook.models import Order

    BOOK = {"ABC": (10.0, 10.2)}


    def test_cross_matcher_fills_a_marketable_buy():
        fills = CrossMatcher(BOOK).match(Order("ABC", "buy", 5, 10.3))
        assert [(f.qty, f.price) for f in fills] == [(5, 10.2)]


    def test_cross_matcher_does_not_fill_a_resting_buy():
        assert CrossMatcher(BOOK).match(Order("ABC", "buy", 5, 9.0)) == []


    def test_cross_matcher_fills_a_marketable_sell():
        fills = CrossMatcher(BOOK).match(Order("ABC", "sell", 2, 9.5))
        assert [(f.qty, f.price) for f in fills] == [(2, 10.0)]


    def test_unknown_symbol_never_fills():
        assert CrossMatcher(BOOK).match(Order("NOPE", "buy", 1, 999.0)) == []


    def test_passthrough_matcher_fills_at_the_limit():
        fills = PassthroughMatcher(BOOK).match(Order("ZZZ", "buy", 3, 7.5))
        assert [(f.qty, f.price) for f in fills] == [(3, 7.5)]


    def test_build_matcher_resolves_by_name():
        assert isinstance(build_matcher("cross", BOOK), CrossMatcher)
        assert isinstance(build_matcher("passthrough", BOOK), PassthroughMatcher)
'''

TEST_ENGINE = '''
    import pytest

    from orderbook.engine import Engine
    from orderbook.errors import TooManyOrders
    from orderbook.matching import build_matcher
    from orderbook.models import Order
    from orderbook.venues.live import LiveVenue


    def _engine(max_orders=100):
        venue = LiveVenue()
        return Engine(venue, build_matcher("passthrough", venue.top_of_book()), max_orders)


    def test_submit_order_books_fills_into_the_ledger():
        eng = _engine()
        eng.submit_order(Order("ABC", "buy", 4, 10.0))
        assert eng.ledger.realized_pnl() == 0.0
        assert eng.accepted == 1


    def test_order_budget_is_enforced():
        eng = _engine(max_orders=1)
        eng.submit_order(Order("ABC", "buy", 1, 10.0))
        with pytest.raises(TooManyOrders):
            eng.submit_order(Order("ABC", "buy", 1, 10.0))


    def test_replay_does_not_consume_the_budget():
        eng = _engine(max_orders=1)
        assert len(eng.replay([Order("ABC", "buy", 1, 10.0)] * 3)) == 3
        assert eng.accepted == 0
'''

TEST_LEDGER = '''
    import pytest

    from orderbook.errors import InsufficientPosition
    from orderbook.ledger import Ledger
    from orderbook.models import Fill


    def _buy(qty, price):
        return Fill("ABC", qty, price, "buy")


    def _sell(qty, price):
        return Fill("ABC", qty, price, "sell")


    def test_apply_fill_rejects_an_oversell():
        led = Ledger()
        led.apply_fill(_buy(2, 10.0))
        with pytest.raises(InsufficientPosition):
            led.apply_fill(_sell(3, 11.0))


    def test_realized_pnl_after_a_profitable_sell():
        led = Ledger()
        led.apply_fill(_buy(10, 10.0))
        led.apply_fill(_sell(4, 12.0))
        assert led.realized_pnl() == pytest.approx(8.0)


    def test_realized_pnl_is_fifo_across_lots():
        led = Ledger()
        led.apply_fill(_buy(2, 10.0))
        led.apply_fill(_buy(2, 20.0))
        led.apply_fill(_sell(3, 15.0))
        # 2 @ (15-10) + 1 @ (15-20)
        assert led.realized_pnl() == pytest.approx(5.0)


    def test_average_cost_of_equal_lots():
        led = Ledger()
        led.apply_fill(_buy(1, 10.0))
        led.apply_fill(_buy(1, 20.0))
        assert led.average_cost("ABC") == pytest.approx(15.0)


    def test_flat_symbol_has_zero_average_cost():
        assert Ledger().average_cost("ABC") == 0.0


    def test_average_cost_is_quantity_weighted():
        led = Ledger()
        led.apply_fill(_buy(9, 10.0))
        led.apply_fill(_buy(1, 20.0))
        assert led.average_cost("ABC") == pytest.approx(11.0)


    def test_net_position_sums_open_lots():
        led = Ledger()
        led.apply_fill(_buy(3, 10.0))
        led.apply_fill(_buy(4, 11.0))
        assert led.net_position("ABC") == 7
        assert led.net_position("NOPE") == 0


    def test_net_position_after_a_partial_sell():
        led = Ledger()
        led.apply_fill(_buy(5, 10.0))
        led.apply_fill(_sell(2, 12.0))
        assert led.net_position("ABC") == 3


    def test_unwind_returns_the_pnl_it_booked():
        led = Ledger()
        led.apply_fill(_buy(4, 10.0))
        led.apply_fill(_sell(1, 11.0))
        booked = led.unwind("ABC", 2, 13.0)
        assert booked == pytest.approx(6.0)
        assert led.realized_pnl() == pytest.approx(7.0)
        assert led.net_position("ABC") == 1


    def test_unwind_rejects_more_than_held():
        led = Ledger()
        led.apply_fill(_buy(1, 10.0))
        with pytest.raises(InsufficientPosition):
            led.unwind("ABC", 2, 10.0)
'''

TEST_BOOTSTRAP = '''
    from pathlib import Path

    import pytest

    from orderbook import bootstrap as bootstrap_mod
    from orderbook.env import load_dotenv
    from orderbook.settings import load_settings
    from orderbook.venues import sim
    from orderbook.venues.registry import VENUES

    ROOT = Path(__file__).resolve().parent.parent


    @pytest.fixture(autouse=True)
    def _clean_registry(monkeypatch):
        VENUES.clear()
        monkeypatch.delenv("ORDERBOOK_ENABLE_SIM", raising=False)
        monkeypatch.delenv("ORDERBOOK_MAX_ORDERS", raising=False)
        yield
        VENUES.clear()


    def test_dotenv_ignores_comments_and_blank_lines():
        env = load_dotenv(ROOT / ".env")
        assert env["ORDERBOOK_ENABLE_SIM"] == "1"
        assert env["ORDERBOOK_MAX_ORDERS"] == "250"


    def test_local_toml_overlays_default_toml():
        settings = load_settings(ROOT / "config")
        assert settings["venue"] == "sim"
        assert settings["max_orders"] == 100


    def test_sim_stays_unregistered_when_the_flag_is_absent():
        assert sim.install() is False
        assert "sim" not in VENUES


    def test_sim_stays_unregistered_when_the_flag_is_off(monkeypatch):
        monkeypatch.setenv("ORDERBOOK_ENABLE_SIM", "0")
        assert sim.install() is False
        assert "sim" not in VENUES


    def test_bootstrap_selects_the_sim_venue():
        engine = bootstrap_mod.bootstrap(ROOT)
        assert engine.venue.name == "sim"


    def test_bootstrap_takes_max_orders_from_the_dotenv():
        engine = bootstrap_mod.bootstrap(ROOT)
        assert engine.max_orders == 250
'''

TEST_SEQUENCE = '''
    import threading

    from orderbook.sequence import SequenceGate


    def test_in_order_submits_release_immediately():
        gate = SequenceGate()
        assert gate.submit(1, "a") == ["a"]
        assert gate.submit(2, "b") == ["b"]
        assert gate.next_sequence == 3


    def test_out_of_order_submit_is_buffered_until_the_gap_closes():
        gate = SequenceGate()
        assert gate.submit(3, "c") == []
        assert gate.submit(2, "b") == []
        assert gate.submit(1, "a") == ["a", "b", "c"]
        assert gate.emitted == ["a", "b", "c"]
        assert not gate.pending


    def test_hook_fires_outside_the_lock():
        seen = []
        gate = SequenceGate(hook=lambda stage, seq: seen.append((stage, seq)))
        gate.submit(1, "a")
        assert seen == [("staged", 1), ("drained", 1)]


    def test_interleaved_submits_leave_the_watermark_consistent():
        """Two threads stage at once; the second drains both.

        The first thread is parked on its hook between staging and draining, so
        its view of the watermark is stale by the time it resumes.  Whatever it
        does then must not move the gate backwards -- a rewound watermark lets a
        replayed sequence number be emitted twice.
        """
        gate = SequenceGate(start=1)
        a_staged = threading.Event()
        b_done = threading.Event()

        def hook(stage, seq):
            if stage == "staged" and seq == 1:
                a_staged.set()
                assert b_done.wait(5.0), "second submitter never finished"

        gate.hook = hook
        thread = threading.Thread(target=gate.submit, args=(1, "a"))
        thread.start()
        assert a_staged.wait(5.0), "first submitter never staged"

        gate.hook = None
        assert gate.submit(2, "b") == ["a", "b"]
        b_done.set()
        thread.join(5.0)
        assert not thread.is_alive()

        assert gate.emitted == ["a", "b"]
        assert gate.next_sequence == 3
        assert gate.submit(3, "c") == ["c"]
        assert gate.emitted == ["a", "b", "c"]
'''


def _files(variant: str) -> dict[str, str]:
    return {
        "README.md": README,
        "conftest.py": pytest_ini(),
        "pyproject.toml": (
            "[project]\nname = \"orderbook-svc\"\nversion = \"1.2.0\"\n"
            "requires-python = \">=3.11\"\ndependencies = []\n\n"
            "[tool.pytest.ini_options]\ntestpaths = [\"tests\"]\n"
        ),
        ".env": DOTENV,
        "config/default.toml": CONFIG_DEFAULT,
        "config/local.toml": CONFIG_LOCAL,
        "orderbook/__init__.py": '"""orderbook-svc 1.2.0."""\n__version__ = "1.2.0"\n',
        "orderbook/models.py": MODELS,
        "orderbook/errors.py": ERRORS,
        "orderbook/env.py": _env_py(buggy=variant == "env_bug"),
        "orderbook/settings.py": SETTINGS,
        "orderbook/engine.py": ENGINE,
        "orderbook/ledger.py": _ledger(stub=variant == "ledger_stub"),
        "orderbook/sequence.py": _sequence(buggy=variant == "race_bug"),
        "orderbook/bootstrap.py": BOOTSTRAP,
        "orderbook/venues/__init__.py": VENUES_INIT,
        "orderbook/venues/registry.py": VENUES_REGISTRY,
        "orderbook/venues/sim.py": VENUE_SIM,
        "orderbook/venues/live.py": VENUE_LIVE,
        "orderbook/matching/__init__.py": MATCHING_INIT,
        "orderbook/matching/matcher.py": MATCHER_BASE,
        "orderbook/matching/pricecross.py": MATCHER_CROSS,
        "orderbook/matching/passthrough.py": MATCHER_PASSTHROUGH,
        "orderbook/legacy/__init__.py": '"""v1 code. Dead. Nothing imports it."""\n',
        "orderbook/legacy/matcher_v1.py": LEGACY_MATCHER,
        "tests/test_matching.py": TEST_MATCHING,
        "tests/test_engine.py": TEST_ENGINE,
        "tests/test_ledger.py": TEST_LEDGER,
        "tests/test_bootstrap.py": TEST_BOOTSTRAP,
        "tests/test_sequence.py": TEST_SEQUENCE,
    }


def build(dest: Path, variant: str = "clean") -> None:
    """Materialise the ``orderbook_svc`` fixture at ``dest``."""
    if variant not in VARIANTS:
        raise ValueError(f"unknown variant {variant!r}; expected one of {VARIANTS}")
    wipe(dest)
    write_tree(dest, _files(variant))
