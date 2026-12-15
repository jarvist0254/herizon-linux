"""Fixture: ``feedstore`` -- a market-data feed library.

Three layers that are deliberately easy to confuse: ``transport`` (wire),
``adapters`` (per-vendor shape), ``snapshots`` (on-disk segment store).  The
retry maths lives in exactly one place and is shadowed by two decoys
(``adapters/base.py:retry_delay``, which only *seeds* it, and the unimported
``legacy_retry.py:compute_backoff``, which is linear).

Variants
--------
``clean``       everything passes; used by the two comprehension tasks
``api_stub``    ``LunarisAdapter`` is a stub + a scripted-transport test file
``regression``  a real 4-commit git history; commit 3 breaks ``compact``
"""
from __future__ import annotations

from pathlib import Path

from .common import git_init, pytest_ini, wipe, write_tree

VARIANTS = ("clean", "api_stub", "regression")

README = """
    # feedstore

    Market data in, canonical `Quote`/`Instrument` objects out, with an on-disk
    snapshot store for replay.

    ## Layers

    * `feedstore/transport/` -- how bytes move.  `Transport.request()` is the
      only method an adapter may call.  `FakeTransport` is the scripted
      implementation the test-suite uses; nothing in the test-suite touches the
      network.
    * `feedstore/adapters/` -- one module per vendor.  Each subclasses
      `FeedAdapter` and translates that vendor's payload shape into
      `feedstore.models`.
    * `feedstore/snapshots/` -- **undocumented.**  It predates this README and
      the person who wrote it has left.  Read the code.

    ## Adding a vendor

    Copy the closest existing adapter, keep `_get()` for every request so the
    shared retry policy applies, and translate into `feedstore.models` types
    rather than returning raw dicts.

    ## legacy_retry.py

    0.2-era backoff maths.  Nothing imports it.  Kept only because a runbook
    still quotes its table.
"""

ERRORS = '''
    """Exception hierarchy.  Everything raised by feedstore derives from FeedError."""
    from __future__ import annotations


    class FeedError(RuntimeError):
        """Base for every feedstore failure."""


    class TransportError(FeedError):
        """The wire failed, or failed too many times."""


    class RateLimited(TransportError):
        """Upstream returned 429 and we exhausted the retry policy."""


    class OutOfOrderError(FeedError):
        """A snapshot append violated the strictly-increasing sequence invariant."""
'''

MODELS = '''
    """Canonical value objects.  Adapters translate INTO these, never out of them."""
    from __future__ import annotations

    from dataclasses import dataclass


    @dataclass(frozen=True)
    class Instrument:
        symbol: str
        venue: str
        lot_size: int = 1


    @dataclass(frozen=True)
    class Quote:
        symbol: str
        bid: float
        ask: float
        ts: int

        @property
        def mid(self) -> float:
            return (self.bid + self.ask) / 2.0
'''

TRANSPORT_INIT = '''
    """Wire layer."""
    from .base import Response, Transport
    from .fake import FakeTransport
    from .retry import RetryPolicy

    __all__ = ["Response", "Transport", "FakeTransport", "RetryPolicy"]
'''

TRANSPORT_BASE = '''
    """The transport interface every adapter is allowed to see."""
    from __future__ import annotations

    from dataclasses import dataclass, field


    @dataclass
    class Response:
        status: int
        body: dict
        headers: dict = field(default_factory=dict)

        @property
        def ok(self) -> bool:
            return 200 <= self.status < 300


    class Transport:
        """One method.  Adapters must not reach past it."""

        def request(self, method: str, path: str, *, params: dict | None = None,
                    headers: dict | None = None) -> Response:
            raise NotImplementedError
'''

TRANSPORT_RETRY = '''
    """Retry policy.

    This module owns the retry *maths*.  ``adapters.base.FeedAdapter`` owns the
    per-vendor *inputs* to it, and ``transport.http`` owns the sleeping.
    """
    from __future__ import annotations

    from dataclasses import dataclass

    DEFAULT_BASE_S = 0.05
    DEFAULT_CAP_S = 2.0
    RETRYABLE_STATUSES = (429, 500, 502, 503, 504)


    def _backoff_delay(attempt: int, base: float = DEFAULT_BASE_S,
                       cap: float = DEFAULT_CAP_S) -> float:
        """Seconds to wait before ``attempt`` (0-indexed), exponential and clamped.

        This is the only place in the package that computes a retry delay.
        """
        if attempt < 0:
            raise ValueError("attempt must be >= 0")
        return min(cap, base * (2 ** attempt))


    @dataclass
    class RetryPolicy:
        max_attempts: int = 3
        base: float = DEFAULT_BASE_S
        cap: float = DEFAULT_CAP_S

        def delay_for(self, attempt: int) -> float:
            return _backoff_delay(attempt, self.base, self.cap)

        def should_retry(self, status: int) -> bool:
            return status in RETRYABLE_STATUSES
'''

TRANSPORT_FAKE = '''
    """Scripted transport.  The whole test-suite runs on this; there is no network."""
    from __future__ import annotations

    from .base import Response, Transport


    class FakeTransport(Transport):
        """``routes`` maps ``(method, path)`` to a queue of Responses.

        Each call pops the next response; the last one in a queue is sticky so a
        route can be polled repeatedly.  Every call is recorded on ``.calls``.
        """

        def __init__(self, routes: dict[tuple[str, str], list[Response]]) -> None:
            self.routes = {k: list(v) for k, v in routes.items()}
            self.calls: list[tuple[str, str, dict, dict]] = []

        def request(self, method: str, path: str, *, params: dict | None = None,
                    headers: dict | None = None) -> Response:
            self.calls.append((method, path, dict(params or {}), dict(headers or {})))
            queue = self.routes.get((method, path))
            if not queue:
                return Response(404, {"error": f"no route for {method} {path}"})
            return queue.pop(0) if len(queue) > 1 else queue[0]
'''

TRANSPORT_HTTP = '''
    """Real HTTP transport.  Not exercised by the test-suite (no network in CI).

    It does the *sleeping* between attempts; it does not decide how long to sleep
    -- that is ``retry._backoff_delay`` via ``RetryPolicy.delay_for``.
    """
    from __future__ import annotations

    import json
    import time
    import urllib.parse
    import urllib.request

    from ..errors import TransportError
    from .base import Response, Transport
    from .retry import RetryPolicy


    class HttpTransport(Transport):
        def __init__(self, root_url: str, policy: RetryPolicy | None = None,
                     timeout: float = 10.0) -> None:
            self.root_url = root_url.rstrip("/")
            self.policy = policy or RetryPolicy()
            self.timeout = timeout

        def request(self, method: str, path: str, *, params: dict | None = None,
                    headers: dict | None = None) -> Response:
            url = f"{self.root_url}{path}"
            if params:
                url = f"{url}?{urllib.parse.urlencode(params)}"
            last_status = 0
            for attempt in range(self.policy.max_attempts):
                req = urllib.request.Request(url, method=method, headers=headers or {})
                try:
                    with urllib.request.urlopen(req, timeout=self.timeout) as fh:
                        return Response(fh.status, json.loads(fh.read() or b"{}"),
                                        dict(fh.headers))
                except urllib.error.HTTPError as exc:  # noqa: F821 - stdlib alias
                    last_status = exc.code
                    if not self.policy.should_retry(exc.code):
                        return Response(exc.code, {})
                    time.sleep(self.policy.delay_for(attempt))
            raise TransportError(f"{method} {url} failed after "
                                 f"{self.policy.max_attempts} attempts "
                                 f"(last status {last_status})")
'''

ADAPTERS_INIT = '''
    """Vendor adapters."""
    from .base import FeedAdapter
    from .lunaris import LunarisAdapter
    from .vela import VelaAdapter

    __all__ = ["FeedAdapter", "VelaAdapter", "LunarisAdapter"]
'''


def _adapters_base(docnote: str = "") -> str:
    return '''
    """Adapter base.

    Owns the request loop and the vendor-independent policy inputs.  It does not
    compute backoff itself -- it hands ``retry_delay`` to ``RetryPolicy`` as the
    exponential base.
''' + docnote + '''    """
    from __future__ import annotations

    import time

    from ..errors import RateLimited
    from ..transport.base import Response
    from ..transport.retry import RetryPolicy


    class FeedAdapter:
        """Subclass and implement ``list_instruments`` / ``fetch_quote``."""

        name: str = "base"
        #: seconds; seeds RetryPolicy.base for this vendor
        retry_delay: float = 0.25
        max_attempts: int = 3

        def __init__(self, transport, api_key: str = "", *, sleep=time.sleep) -> None:
            self.transport = transport
            self.api_key = api_key
            self._sleep = sleep
            self.policy = RetryPolicy(max_attempts=self.max_attempts,
                                      base=self.retry_delay)

        def _headers(self) -> dict:
            return {"X-Api-Key": self.api_key}

        def _get(self, path: str, params: dict | None = None) -> Response:
            """GET with the shared retry policy applied.  Raises RateLimited when
            every attempt is refused."""
            resp = None
            for attempt in range(self.policy.max_attempts):
                resp = self.transport.request("GET", path, params=params or {},
                                              headers=self._headers())
                if not self.policy.should_retry(resp.status):
                    return resp
                self._sleep(self.policy.delay_for(attempt))
            raise RateLimited(f"GET {path} refused after "
                              f"{self.policy.max_attempts} attempts "
                              f"(last status {resp.status if resp else 0})")

        def list_instruments(self) -> list:
            raise NotImplementedError

        def fetch_quote(self, symbol: str):
            raise NotImplementedError
'''


ADAPTER_VELA = '''
    """Vela v1.  The reference adapter -- copy this shape, not its payload keys."""
    from __future__ import annotations

    from ..errors import FeedError
    from ..models import Instrument, Quote
    from .base import FeedAdapter


    class VelaAdapter(FeedAdapter):
        name = "vela"
        retry_delay = 0.25

        def list_instruments(self) -> list[Instrument]:
            """GET /v1/symbols -> {"symbols": [{"sym", "mkt", "lot"}], "cursor": str|None}."""
            out: list[Instrument] = []
            cursor = None
            while True:
                params = {"cursor": cursor} if cursor else {}
                resp = self._get("/v1/symbols", params)
                if not resp.ok:
                    raise FeedError(f"vela symbols failed: {resp.status}")
                for row in resp.body.get("symbols", []):
                    out.append(Instrument(symbol=row["sym"], venue=row["mkt"],
                                          lot_size=int(row.get("lot", 1))))
                cursor = resp.body.get("cursor")
                if not cursor:
                    return out

        def fetch_quote(self, symbol: str) -> Quote:
            """GET /v1/quote -> {"sym", "b", "a", "t"}."""
            resp = self._get("/v1/quote", {"sym": symbol})
            if not resp.ok:
                raise FeedError(f"vela quote failed: {resp.status}")
            row = resp.body
            return Quote(symbol=row["sym"], bid=float(row["b"]),
                         ask=float(row["a"]), ts=int(row["t"]))
'''

ADAPTER_LUNARIS_STUB = '''
    """Lunaris v2.

    FEED-218: half-migrated from the 0.2 client.  The wire contract is written
    down in docs/lunaris_api.md; nothing below is implemented yet.
    """
    from __future__ import annotations

    from ..models import Instrument, Quote
    from .base import FeedAdapter


    class LunarisAdapter(FeedAdapter):
        name = "lunaris"
        retry_delay = 0.1

        def list_instruments(self) -> list[Instrument]:
            raise NotImplementedError("FEED-218")

        def fetch_quote(self, symbol: str) -> Quote:
            raise NotImplementedError("FEED-218")
'''

ADAPTER_LUNARIS_DONE = '''
    """Lunaris v2.  See docs/lunaris_api.md."""
    from __future__ import annotations

    from ..errors import FeedError
    from ..models import Instrument, Quote
    from .base import FeedAdapter


    class LunarisAdapter(FeedAdapter):
        name = "lunaris"
        retry_delay = 0.1

        def list_instruments(self) -> list[Instrument]:
            out: list[Instrument] = []
            cursor = None
            while True:
                params = {"cursor": cursor} if cursor else {}
                resp = self._get("/v2/instruments", params)
                if not resp.ok:
                    raise FeedError(f"lunaris instruments failed: {resp.status}")
                for row in resp.body.get("items", []):
                    out.append(Instrument(symbol=row["symbol"], venue=row["venue"],
                                          lot_size=int(row.get("lot_size", 1))))
                cursor = resp.body.get("next_cursor")
                if not cursor:
                    return out

        def fetch_quote(self, symbol: str) -> Quote:
            resp = self._get(f"/v2/quotes/{symbol}")
            if not resp.ok:
                raise FeedError(f"lunaris quote failed: {resp.status}")
            row = resp.body
            return Quote(symbol=row["symbol"], bid=float(row["bid"]),
                         ask=float(row["ask"]), ts=int(row["ts"]))
'''

DOCS_LUNARIS = """
    # Lunaris v2 wire contract

    Auth: every request carries `X-Api-Key`.  (`FeedAdapter._headers` already
    does this -- go through `self._get`.)

    ## GET /v2/instruments

    Query: `cursor` (omit on the first page).

    ```json
    {"items": [{"symbol": "ABC", "venue": "XLUN", "lot_size": 10}],
     "next_cursor": "abc123"}
    ```

    `next_cursor` is `null` (or absent) on the last page.  `lot_size` is
    optional and defaults to 1.  Keep requesting until the cursor is empty and
    return every page concatenated, in wire order.

    ## GET /v2/quotes/{symbol}

    The symbol is a **path segment**, not a query parameter.

    ```json
    {"symbol": "ABC", "bid": 10.5, "ask": 10.7, "ts": 1690000000}
    ```

    ## Errors

    * 429 -- rate limited.  The shared retry policy handles this: use
      `self._get`, do not write your own loop.  After `max_attempts` the base
      class raises `RateLimited`.
    * any other non-2xx -- raise `feedstore.errors.FeedError`.

    Return `feedstore.models.Instrument` / `feedstore.models.Quote`, never dicts.
"""

SNAPSHOTS_INIT = '''
    """Snapshot store."""
    from .index import SequenceIndex
    from .store import SnapshotReader, SnapshotWriter, compact

    __all__ = ["SnapshotWriter", "SnapshotReader", "compact", "SequenceIndex"]
'''

SNAPSHOTS_INDEX = '''
    """In-memory sequence bookkeeping used by the writer."""
    from __future__ import annotations


    class SequenceIndex:
        """Tracks the highest sequence seen per key and overall."""

        def __init__(self) -> None:
            self.per_key: dict[str, int] = {}
            self.high_water = 0

        def observe(self, key: str, sequence: int) -> None:
            self.per_key[key] = max(self.per_key.get(key, 0), sequence)
            self.high_water = max(self.high_water, sequence)

        def keys(self) -> list[str]:
            return sorted(self.per_key)
'''


def _snapshots_store(buggy: bool) -> str:
    if buggy:
        compact_body = '''
    def compact(root) -> int:
        """Fold every segment into a fresh base file.  Last write per key wins.

        Single reverse pass: walk the newest segment first and ``setdefault``, so
        each key is written once and we never re-read the base for keys we have
        already resolved.
        """
        root = Path(root)
        manifest = _read_manifest(root)
        latest: dict[str, dict] = {}
        for seg in reversed(manifest["segments"]):
            for rec in _read_ndjson(root / seg):
                latest.setdefault(rec["key"], rec)
        if manifest["base"]:
            for rec in _read_ndjson(root / manifest["base"]):
                latest.setdefault(rec["key"], rec)
        return _rewrite_base(root, manifest, latest)
'''
    else:
        compact_body = '''
    def compact(root) -> int:
        """Fold every segment into a fresh base file.  Last write per key wins."""
        root = Path(root)
        manifest = _read_manifest(root)
        latest: dict[str, dict] = {}
        for rec in _iter_all(root, manifest):
            latest[rec["key"]] = rec
        return _rewrite_base(root, manifest, latest)
'''
    return '''
    """The snapshot segment store.

    Three stages, in this order:

    1. **append** -- every record goes to the tail of the active segment, an
       ndjson file named ``seg-NNNNNN.ndjson``.
    2. **roll** -- once the active segment holds ``max_segment_records`` lines the
       next append opens a new segment.  Segment order is the order in
       ``manifest.json['segments']`` and that ordering IS the history.
    3. **compact** -- every segment is folded into ``base.ndjson``, keeping only
       the last record per key, and the segment list is emptied.

    Invariant: ``sequence`` is strictly increasing across the whole store.  A
    replayed or duplicated feed message therefore raises ``OutOfOrderError``
    rather than corrupting the base.
    """
    from __future__ import annotations

    import json
    from pathlib import Path

    from ..errors import OutOfOrderError
    from .index import SequenceIndex

    MANIFEST = "manifest.json"
    BASE_NAME = "base.ndjson"


    def _read_ndjson(path: Path) -> list[dict]:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]


    def _read_manifest(root: Path) -> dict:
        path = root / MANIFEST
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return {"base": None, "segments": [], "last_sequence": 0}


    def _write_manifest(root: Path, manifest: dict) -> None:
        (root / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True),
                                     encoding="utf-8")


    def _iter_all(root: Path, manifest: dict):
        """Every record in history order: base first, then each segment in order."""
        if manifest["base"]:
            yield from _read_ndjson(root / manifest["base"])
        for seg in manifest["segments"]:
            yield from _read_ndjson(root / seg)


    def _rewrite_base(root: Path, manifest: dict, latest: dict[str, dict]) -> int:
        rows = sorted(latest.values(), key=lambda r: r["sequence"])
        (root / BASE_NAME).write_text(
            "".join(json.dumps(r, sort_keys=True) + "\\n" for r in rows), encoding="utf-8")
        for seg in manifest["segments"]:
            (root / seg).unlink(missing_ok=True)
        manifest["base"] = BASE_NAME
        manifest["segments"] = []
        _write_manifest(root, manifest)
        return len(rows)


    class SnapshotWriter:
        """Append-only writer over rolling ndjson segments."""

        def __init__(self, root, max_segment_records: int = 3) -> None:
            self.root = Path(root)
            self.root.mkdir(parents=True, exist_ok=True)
            self.max_segment_records = int(max_segment_records)
            self.manifest = _read_manifest(self.root)
            self.index = SequenceIndex()

        def _active_segment(self) -> str:
            segs = self.manifest["segments"]
            if segs:
                last = self.root / segs[-1]
                if len(_read_ndjson(last)) < self.max_segment_records:
                    return segs[-1]
            name = f"seg-{len(segs) + 1:06d}.ndjson"
            (self.root / name).touch()
            segs.append(name)
            return name

        def append(self, key: str, payload: dict, sequence: int) -> str:
            """Append one record.  Returns the segment it landed in."""
            if sequence <= self.manifest["last_sequence"]:
                raise OutOfOrderError(
                    f"sequence {sequence} <= last_sequence "
                    f"{self.manifest['last_sequence']}")
            seg = self._active_segment()
            row = {"key": key, "payload": payload, "sequence": sequence}
            with (self.root / seg).open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, sort_keys=True) + "\\n")
            self.manifest["last_sequence"] = sequence
            self.index.observe(key, sequence)
            _write_manifest(self.root, self.manifest)
            return seg


    class SnapshotReader:
        """Read side.  Never mutates the store."""

        def __init__(self, root) -> None:
            self.root = Path(root)

        def records(self) -> list[dict]:
            return list(_iter_all(self.root, _read_manifest(self.root)))

        def latest(self) -> dict[str, dict]:
            out: dict[str, dict] = {}
            for rec in self.records():
                out[rec["key"]] = rec
            return out

''' + compact_body


LEGACY_RETRY = '''
    """0.2-era backoff maths.  Nothing imports this module.

    Kept because the on-call runbook still quotes the table below.  The live
    policy is exponential and lives in feedstore/transport/retry.py.
    """
    from __future__ import annotations

    FIBONACCI_BACKOFF_S = [1, 1, 2, 3, 5, 8, 13]


    def compute_backoff(attempt: int, base: float = 1.0) -> float:
        """LINEAR backoff.  Superseded -- do not use."""
        return base * (attempt + 1)


    def fib_backoff(attempt: int) -> float:
        return float(FIBONACCI_BACKOFF_S[min(attempt, len(FIBONACCI_BACKOFF_S) - 1)])
'''

TEST_RETRY = '''
    import pytest

    from feedstore.transport.retry import RetryPolicy, _backoff_delay


    def test_backoff_doubles_per_attempt():
        assert _backoff_delay(0, base=0.1, cap=100) == pytest.approx(0.1)
        assert _backoff_delay(1, base=0.1, cap=100) == pytest.approx(0.2)
        assert _backoff_delay(3, base=0.1, cap=100) == pytest.approx(0.8)


    def test_backoff_is_clamped_to_cap():
        assert _backoff_delay(20, base=0.1, cap=2.0) == pytest.approx(2.0)


    def test_negative_attempt_rejected():
        with pytest.raises(ValueError):
            _backoff_delay(-1)


    def test_policy_seeds_the_maths_and_classifies_statuses():
        policy = RetryPolicy(max_attempts=4, base=0.5, cap=10)
        assert policy.delay_for(2) == pytest.approx(2.0)
        assert policy.should_retry(429) and policy.should_retry(503)
        assert not policy.should_retry(404) and not policy.should_retry(200)
'''

TEST_SNAPSHOTS = '''
    import pytest

    from feedstore.errors import OutOfOrderError
    from feedstore.snapshots import SnapshotReader, SnapshotWriter, compact


    def test_append_then_read_roundtrip(tmp_path):
        w = SnapshotWriter(tmp_path, max_segment_records=3)
        w.append("a", {"v": 1}, 1)
        w.append("b", {"v": 2}, 2)
        assert [r["key"] for r in SnapshotReader(tmp_path).records()] == ["a", "b"]


    def test_sequence_must_strictly_increase(tmp_path):
        w = SnapshotWriter(tmp_path, max_segment_records=3)
        w.append("a", {"v": 1}, 5)
        with pytest.raises(OutOfOrderError):
            w.append("a", {"v": 2}, 5)


    def test_segments_roll_at_the_configured_size(tmp_path):
        w = SnapshotWriter(tmp_path, max_segment_records=2)
        segs = [w.append("k", {"i": i}, i + 1) for i in range(5)]
        assert segs == ["seg-000001.ndjson", "seg-000001.ndjson",
                        "seg-000002.ndjson", "seg-000002.ndjson",
                        "seg-000003.ndjson"]


    def test_compact_keeps_the_latest_record_per_key(tmp_path):
        w = SnapshotWriter(tmp_path, max_segment_records=8)
        w.append("a", {"v": 1}, 1)
        w.append("b", {"v": 1}, 2)
        w.append("a", {"v": 99}, 3)
        assert compact(tmp_path) == 2
        latest = SnapshotReader(tmp_path).latest()
        assert latest["a"]["payload"] == {"v": 99}
        assert latest["a"]["sequence"] == 3


    def test_compact_resolves_keys_written_in_different_segments(tmp_path):
        w = SnapshotWriter(tmp_path, max_segment_records=1)
        w.append("a", {"v": 1}, 1)
        w.append("a", {"v": 2}, 2)
        assert compact(tmp_path) == 1
        assert SnapshotReader(tmp_path).latest()["a"]["payload"] == {"v": 2}


    def test_compact_empties_the_segment_list_and_sets_a_base(tmp_path):
        w = SnapshotWriter(tmp_path, max_segment_records=2)
        for i in range(4):
            w.append(f"k{i}", {"i": i}, i + 1)
        compact(tmp_path)
        reader = SnapshotReader(tmp_path)
        assert (tmp_path / "base.ndjson").exists()
        assert len(reader.records()) == 4
        assert not list(tmp_path.glob("seg-*.ndjson"))
'''

TEST_VELA = '''
    from feedstore.adapters import VelaAdapter
    from feedstore.transport import FakeTransport, Response


    def _adapter(routes):
        return VelaAdapter(FakeTransport(routes), api_key="k-vela", sleep=lambda _s: None)


    def test_pagination_concatenates_pages_in_wire_order():
        routes = {("GET", "/v1/symbols"): [
            Response(200, {"symbols": [{"sym": "A", "mkt": "X"}], "cursor": "p2"}),
            Response(200, {"symbols": [{"sym": "B", "mkt": "X", "lot": 10}],
                           "cursor": None}),
        ]}
        got = _adapter(routes).list_instruments()
        assert [i.symbol for i in got] == ["A", "B"]
        assert got[1].lot_size == 10


    def test_429_is_retried_then_succeeds():
        routes = {("GET", "/v1/quote"): [
            Response(429, {}), Response(200, {"sym": "A", "b": 1.0, "a": 1.2, "t": 7}),
        ]}
        adapter = _adapter(routes)
        quote = adapter.fetch_quote("A")
        assert quote.mid == 1.1
        assert len(adapter.transport.calls) == 2


    def test_every_request_carries_the_api_key():
        routes = {("GET", "/v1/quote"): [
            Response(200, {"sym": "A", "b": 1.0, "a": 1.2, "t": 7})]}
        adapter = _adapter(routes)
        adapter.fetch_quote("A")
        assert adapter.transport.calls[0][3]["X-Api-Key"] == "k-vela"
'''

TEST_LUNARIS = '''
    """FEED-218 acceptance tests for the Lunaris v2 adapter."""
    import pytest

    from feedstore.adapters import LunarisAdapter
    from feedstore.errors import FeedError, RateLimited
    from feedstore.models import Instrument, Quote
    from feedstore.transport import FakeTransport, Response


    def _adapter(routes):
        return LunarisAdapter(FakeTransport(routes), api_key="k-lun", sleep=lambda _s: None)


    def test_list_instruments_follows_next_cursor():
        routes = {("GET", "/v2/instruments"): [
            Response(200, {"items": [{"symbol": "A", "venue": "XLUN", "lot_size": 10}],
                           "next_cursor": "c2"}),
            Response(200, {"items": [{"symbol": "B", "venue": "XLUN"}],
                           "next_cursor": None}),
        ]}
        adapter = _adapter(routes)
        got = adapter.list_instruments()
        assert got == [Instrument("A", "XLUN", 10), Instrument("B", "XLUN", 1)]
        assert adapter.transport.calls[0][2] == {}
        assert adapter.transport.calls[1][2] == {"cursor": "c2"}


    def test_fetch_quote_uses_the_symbol_as_a_path_segment():
        routes = {("GET", "/v2/quotes/ABC"): [
            Response(200, {"symbol": "ABC", "bid": 10.5, "ask": 10.7, "ts": 1690000000})]}
        adapter = _adapter(routes)
        assert adapter.fetch_quote("ABC") == Quote("ABC", 10.5, 10.7, 1690000000)


    def test_rate_limit_is_retried_through_the_shared_policy():
        routes = {("GET", "/v2/quotes/ABC"): [
            Response(429, {}),
            Response(200, {"symbol": "ABC", "bid": 1.0, "ask": 2.0, "ts": 1}),
        ]}
        adapter = _adapter(routes)
        assert adapter.fetch_quote("ABC").mid == 1.5
        assert len(adapter.transport.calls) == 2


    def test_persistent_rate_limit_raises_rate_limited():
        routes = {("GET", "/v2/quotes/ABC"): [Response(429, {})]}
        with pytest.raises(RateLimited):
            _adapter(routes).fetch_quote("ABC")


    def test_other_errors_raise_feed_error():
        routes = {("GET", "/v2/instruments"): [Response(403, {"error": "nope"})]}
        with pytest.raises(FeedError):
            _adapter(routes).list_instruments()
'''


def _files(variant: str, *, buggy_compact: bool = False,
           lunaris_done: bool = True) -> dict[str, str]:
    files = {
        "README.md": README,
        "conftest.py": pytest_ini(),
        "pyproject.toml": (
            "[project]\nname = \"feedstore\"\nversion = \"0.4.1\"\n"
            "requires-python = \">=3.11\"\ndependencies = []\n\n"
            "[tool.pytest.ini_options]\ntestpaths = [\"tests\"]\n"
        ),
        "docs/lunaris_api.md": DOCS_LUNARIS,
        "feedstore/__init__.py": '"""feedstore 0.4.1."""\n__version__ = "0.4.1"\n',
        "feedstore/errors.py": ERRORS,
        "feedstore/models.py": MODELS,
        "feedstore/legacy_retry.py": LEGACY_RETRY,
        "feedstore/transport/__init__.py": TRANSPORT_INIT,
        "feedstore/transport/base.py": TRANSPORT_BASE,
        "feedstore/transport/retry.py": TRANSPORT_RETRY,
        "feedstore/transport/fake.py": TRANSPORT_FAKE,
        "feedstore/transport/http.py": TRANSPORT_HTTP,
        "feedstore/adapters/__init__.py": ADAPTERS_INIT,
        "feedstore/adapters/base.py": _adapters_base(),
        "feedstore/adapters/vela.py": ADAPTER_VELA,
        "feedstore/adapters/lunaris.py": (
            ADAPTER_LUNARIS_DONE if lunaris_done else ADAPTER_LUNARIS_STUB),
        "feedstore/snapshots/__init__.py": SNAPSHOTS_INIT,
        "feedstore/snapshots/index.py": SNAPSHOTS_INDEX,
        "feedstore/snapshots/store.py": _snapshots_store(buggy=buggy_compact),
        "tests/test_retry.py": TEST_RETRY,
        "tests/test_snapshots.py": TEST_SNAPSHOTS,
        "tests/test_vela.py": TEST_VELA,
    }
    if variant == "api_stub":
        files["tests/test_lunaris.py"] = TEST_LUNARIS
    return files


def build(dest: Path, variant: str = "clean") -> None:
    """Materialise the ``feedstore`` fixture at ``dest``."""
    if variant not in VARIANTS:
        raise ValueError(f"unknown variant {variant!r}; expected one of {VARIANTS}")
    wipe(dest)

    if variant != "regression":
        write_tree(dest, _files(variant, lunaris_done=variant != "api_stub"))
        return

    # A real four-commit history.  The break is commit 3; commits 2 and 4 are
    # behaviour-neutral noise so `git log -p` alone does not hand over the answer.
    base = _files("clean")
    c2 = {"feedstore/transport/http.py": TRANSPORT_HTTP.replace(
        "timeout: float = 10.0", "timeout: float = 15.0")}
    c3 = {"feedstore/snapshots/store.py": _snapshots_store(buggy=True)}
    c4 = {
        "feedstore/adapters/base.py": _adapters_base(
            "\n    Vendors set ``retry_delay`` as a class attribute; see adapters/vela.py.\n"),
        "docs/adapter_contract.md": (
            "# Adapter contract\n\n"
            "Every request goes through `FeedAdapter._get` so the shared retry\n"
            "policy applies.  Translate into `feedstore.models` types.\n"),
    }
    git_init(dest, [
        ("feedstore 0.4.0: transport, adapters, snapshot store", base),
        ("http: raise the default socket timeout to 15s", c2),
        ("compact: single reverse pass over segments", c3),
        ("docs: write down the adapter contract", c4),
    ])
