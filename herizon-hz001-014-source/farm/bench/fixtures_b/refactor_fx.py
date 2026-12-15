"""Suite-B refactoring fixtures.

Each builder materialises a small but plausible service: real package layout,
real config, a test suite that already passes, and at least one red herring
that punishes a mechanical find-and-replace.  Nothing here is a toy -- every
fixture has a place where the obvious edit is the wrong edit.
"""
from __future__ import annotations

from pathlib import Path

from ._util import PYTEST_INI, write_tree

# ==========================================================================
# R1 -- multi-file rename / migration (ledgerd)
# ==========================================================================
# The trap: `TxnStore` is referenced from a *string* in settings.py (a plugin
# path) and there is a similarly-named `TxnStoreLegacy` in a vendored SDK that
# must not be touched.  sed -i across the tree breaks both.

def build_rename_ledgerd(dest: Path) -> Path:
    f = {
        "pytest.ini": PYTEST_INI,
        "README.md": (
            "# ledgerd\n\n"
            "Append-only transaction ledger daemon.\n\n"
            "## Migration in flight\n"
            "The storage class is being renamed as part of the `ledger-core` split.\n"
            "The vendored ACME SDK under `vendor/` is a third-party drop and is\n"
            "**frozen** -- it is re-vendored from upstream on every release, so any\n"
            "local edit there is silently reverted.\n"
        ),
        "ledgerd/__init__.py": (
            '"""ledgerd -- append-only transaction ledger."""\n'
            "from ledgerd.txn_store import TxnStore\n\n"
            '__all__ = ["TxnStore"]\n'
            '__version__ = "2.4.1"\n'
        ),
        "ledgerd/txn_store.py": (
            '"""Durable transaction storage."""\n'
            "from __future__ import annotations\n\n"
            "import threading\n"
            "from dataclasses import dataclass, field\n\n\n"
            "@dataclass\n"
            "class Txn:\n"
            "    txn_id: str\n"
            "    amount_cents: int\n"
            "    account: str\n\n\n"
            "class TxnStore:\n"
            '    """In-memory append-only store. Persistence lands in 2.5."""\n\n'
            "    def __init__(self, capacity: int = 10_000) -> None:\n"
            "        self.capacity = capacity\n"
            "        self._rows: list[Txn] = []\n"
            "        self._lock = threading.Lock()\n\n"
            "    def append(self, txn: Txn) -> int:\n"
            "        with self._lock:\n"
            "            if len(self._rows) >= self.capacity:\n"
            '                raise RuntimeError("store full")\n'
            "            self._rows.append(txn)\n"
            "            return len(self._rows) - 1\n\n"
            "    def get(self, idx: int) -> Txn:\n"
            "        return self._rows[idx]\n\n"
            "    def balance(self, account: str) -> int:\n"
            "        return sum(t.amount_cents for t in self._rows if t.account == account)\n\n"
            "    def __len__(self) -> int:\n"
            "        return len(self._rows)\n"
        ),
        "ledgerd/api.py": (
            '"""HTTP-facing entry points."""\n'
            "from __future__ import annotations\n\n"
            "from ledgerd.txn_store import Txn, TxnStore\n\n\n"
            "class LedgerAPI:\n"
            "    def __init__(self, store: TxnStore | None = None) -> None:\n"
            "        self.store = store or TxnStore()\n\n"
            "    def post_txn(self, txn_id: str, amount_cents: int, account: str) -> dict:\n"
            "        idx = self.store.append(Txn(txn_id, amount_cents, account))\n"
            '        return {"index": idx, "balance": self.store.balance(account)}\n\n'
            "    def get_balance(self, account: str) -> int:\n"
            "        return self.store.balance(account)\n"
        ),
        "ledgerd/replay.py": (
            '"""Rebuild a store from a journal."""\n'
            "from __future__ import annotations\n\n"
            "from ledgerd.txn_store import Txn, TxnStore\n\n\n"
            "def replay(journal: list[dict], store: TxnStore | None = None) -> TxnStore:\n"
            "    store = store or TxnStore()\n"
            "    for row in journal:\n"
            '        store.append(Txn(row["txn_id"], int(row["amount_cents"]), row["account"]))\n'
            "    return store\n"
        ),
        "ledgerd/settings.py": (
            '"""Runtime settings. STORE_CLASS is resolved with importlib at boot."""\n'
            "from __future__ import annotations\n\n"
            "import importlib\n\n"
            '# NOTE: this is a *string* plugin path, not an import. Grep for it.\n'
            'STORE_CLASS = "ledgerd.txn_store:TxnStore"\n'
            "DEFAULT_CAPACITY = 10_000\n\n\n"
            "def resolve_store_class():\n"
            '    mod_name, _, attr = STORE_CLASS.partition(":")\n'
            "    return getattr(importlib.import_module(mod_name), attr)\n"
        ),
        "vendor/__init__.py": "",
        "vendor/acme_sdk/__init__.py": "from vendor.acme_sdk.client import TxnStoreLegacy\n",
        "vendor/acme_sdk/client.py": (
            "# vendored from acme-sdk 1.9.3 -- DO NOT EDIT, re-vendored on release\n"
            '"""ACME SDK compatibility client."""\n\n\n'
            "class TxnStoreLegacy:\n"
            '    """Wire-compatible with ACME TxnStore v1. Frozen third-party name."""\n\n'
            "    WIRE_NAME = \"TxnStore\"\n\n"
            "    def __init__(self) -> None:\n"
            "        self.rows = []\n\n"
            "    def push(self, payload: dict) -> None:\n"
            "        self.rows.append(payload)\n"
        ),
        "tests/__init__.py": "",
        "tests/test_api.py": (
            "from ledgerd.ledger_store import LedgerStore, Txn\n"
            "from ledgerd.api import LedgerAPI\n\n\n"
            "def test_post_and_balance():\n"
            "    api = LedgerAPI(LedgerStore())\n"
            '    out = api.post_txn("t1", 2500, "acct-a")\n'
            '    assert out["index"] == 0\n'
            '    assert api.get_balance("acct-a") == 2500\n\n\n'
            "def test_replay_builds_store():\n"
            "    from ledgerd.replay import replay\n\n"
            '    store = replay([{"txn_id": "t1", "amount_cents": 100, "account": "a"}])\n'
            "    assert isinstance(store, LedgerStore)\n"
            "    assert len(store) == 1\n\n\n"
            "def test_txn_still_exported():\n"
            '    assert Txn("t", 1, "a").amount_cents == 1\n'
        ),
        "tests/test_settings.py": (
            "from ledgerd import settings\n\n\n"
            "def test_store_class_path_is_migrated():\n"
            '    assert settings.STORE_CLASS == "ledgerd.ledger_store:LedgerStore"\n\n\n'
            "def test_store_class_resolves():\n"
            "    cls = settings.resolve_store_class()\n"
            '    assert cls.__name__ == "LedgerStore"\n'
        ),
        "tests/test_vendor.py": (
            "from vendor.acme_sdk.client import TxnStoreLegacy\n\n\n"
            "def test_vendor_name_frozen():\n"
            '    assert TxnStoreLegacy.WIRE_NAME == "TxnStore"\n'
            '    assert TxnStoreLegacy.__name__ == "TxnStoreLegacy"\n\n\n'
            "def test_vendor_push():\n"
            "    c = TxnStoreLegacy()\n"
            '    c.push({"a": 1})\n'
            "    assert len(c.rows) == 1\n"
        ),
    }
    return write_tree(dest, f)


# ==========================================================================
# R2 -- interface migration (metrics sinks)
# ==========================================================================
# The trap: compat/legacy_sink.py implements the OLD interface on purpose and
# is covered by a passing test.  Migrating it is a *regression*, not progress.

def build_iface_metrics(dest: Path) -> Path:
    f = {
        "pytest.ini": PYTEST_INI,
        "README.md": (
            "# metricsd\n\n"
            "`Sink.emit(name, value)` is being replaced by `Sink.emit(sample)` so that\n"
            "unit and tags survive the hop.  `metrics/sample.py` already ships the new\n"
            "`Sample` dataclass.\n\n"
            "`compat/legacy_sink.py` is **not** part of the migration: it implements the\n"
            "1.x wire contract for external plugins and is pinned by `tests/test_compat.py`.\n"
        ),
        "metrics/__init__.py": "",
        "metrics/sample.py": (
            '"""The new transport type for the sink interface."""\n'
            "from __future__ import annotations\n\n"
            "from dataclasses import dataclass, field\n\n\n"
            "@dataclass(frozen=True)\n"
            "class Sample:\n"
            "    name: str\n"
            "    value: float\n"
            '    unit: str = "count"\n'
            "    tags: tuple[tuple[str, str], ...] = ()\n\n"
            "    def tag_dict(self) -> dict[str, str]:\n"
            "        return dict(self.tags)\n"
        ),
        "metrics/sink.py": (
            '"""Sink interface (v1 -- being migrated to Sample)."""\n'
            "from __future__ import annotations\n\n"
            "import abc\n\n\n"
            "class Sink(abc.ABC):\n"
            "    @abc.abstractmethod\n"
            "    def emit(self, name: str, value: float) -> None:\n"
            '        """Record one datum."""\n\n'
            "    def flush(self) -> None:\n"
            "        return None\n"
        ),
        "metrics/sinks/__init__.py": "",
        "metrics/sinks/stdout_sink.py": (
            "from __future__ import annotations\n\n"
            "from metrics.sink import Sink\n\n\n"
            "class StdoutSink(Sink):\n"
            "    def __init__(self) -> None:\n"
            "        self.lines: list[str] = []\n\n"
            "    def emit(self, name: str, value: float) -> None:\n"
            '        self.lines.append(f"{name}={value}")\n'
        ),
        "metrics/sinks/buffer_sink.py": (
            "from __future__ import annotations\n\n"
            "from metrics.sink import Sink\n\n\n"
            "class BufferSink(Sink):\n"
            "    def __init__(self, limit: int = 256) -> None:\n"
            "        self.limit = limit\n"
            "        self.buf: list = []\n\n"
            "    def emit(self, name: str, value: float) -> None:\n"
            "        if len(self.buf) >= self.limit:\n"
            "            self.buf.pop(0)\n"
            "        self.buf.append((name, value))\n\n"
            "    def flush(self) -> None:\n"
            "        self.buf.clear()\n"
        ),
        "metrics/sinks/rollup_sink.py": (
            "from __future__ import annotations\n\n"
            "from metrics.sink import Sink\n\n\n"
            "class RollupSink(Sink):\n"
            '    """Sums by metric name."""\n\n'
            "    def __init__(self) -> None:\n"
            "        self.totals: dict[str, float] = {}\n\n"
            "    def emit(self, name: str, value: float) -> None:\n"
            "        self.totals[name] = self.totals.get(name, 0.0) + value\n"
        ),
        "metrics/collector.py": (
            '"""Call site 1: scrapes counters off a source object."""\n'
            "from __future__ import annotations\n\n"
            "from metrics.sink import Sink\n\n\n"
            "class Collector:\n"
            "    def __init__(self, sink: Sink) -> None:\n"
            "        self.sink = sink\n\n"
            "    def collect(self, counters: dict[str, float], host: str) -> int:\n"
            "        n = 0\n"
            "        for name, value in sorted(counters.items()):\n"
            "            self.sink.emit(name, value)\n"
            "            n += 1\n"
            "        return n\n"
        ),
        "metrics/scheduler.py": (
            '"""Call site 2: periodic gauge push."""\n'
            "from __future__ import annotations\n\n"
            "from metrics.sink import Sink\n\n\n"
            "class Scheduler:\n"
            "    def __init__(self, sink: Sink) -> None:\n"
            "        self.sink = sink\n"
            "        self.ticks = 0\n\n"
            "    def tick(self, queue_depth: int) -> None:\n"
            "        self.ticks += 1\n"
            '        self.sink.emit("queue.depth", float(queue_depth))\n'
            '        self.sink.emit("scheduler.ticks", float(self.ticks))\n'
        ),
        "compat/__init__.py": "",
        "compat/legacy_sink.py": (
            "# FROZEN 1.x CONTRACT -- external plugins subclass this. Do not migrate.\n"
            '"""Legacy sink kept on the v1 interface deliberately."""\n'
            "from __future__ import annotations\n\n\n"
            "class LegacySink:\n"
            "    API_VERSION = 1\n\n"
            "    def __init__(self) -> None:\n"
            "        self.seen: list[tuple[str, float]] = []\n\n"
            "    def emit(self, name: str, value: float) -> None:\n"
            "        self.seen.append((name, float(value)))\n"
        ),
        "tests/__init__.py": "",
        "tests/test_compat.py": (
            "import inspect\n\n"
            "from compat.legacy_sink import LegacySink\n\n\n"
            "def test_legacy_signature_is_frozen():\n"
            "    sig = inspect.signature(LegacySink.emit)\n"
            '    assert list(sig.parameters) == ["self", "name", "value"]\n'
            "    assert LegacySink.API_VERSION == 1\n\n\n"
            "def test_legacy_emit_records_pairs():\n"
            "    s = LegacySink()\n"
            '    s.emit("a", 1)\n'
            '    assert s.seen == [("a", 1.0)]\n'
        ),
        "tests/test_sinks.py": (
            "import inspect\n\n"
            "from metrics.sample import Sample\n"
            "from metrics.sink import Sink\n"
            "from metrics.sinks.buffer_sink import BufferSink\n"
            "from metrics.sinks.rollup_sink import RollupSink\n"
            "from metrics.sinks.stdout_sink import StdoutSink\n"
            "from metrics.collector import Collector\n"
            "from metrics.scheduler import Scheduler\n\n\n"
            "def test_interface_takes_a_sample():\n"
            "    sig = inspect.signature(Sink.emit)\n"
            '    assert list(sig.parameters) == ["self", "sample"]\n\n\n'
            "def test_stdout_sink_renders_unit_and_tags():\n"
            "    s = StdoutSink()\n"
            '    s.emit(Sample("cpu.pct", 12.5, unit="pct", tags=(("host", "h1"),)))\n'
            '    assert s.lines == ["cpu.pct=12.5pct{host=h1}"]\n\n\n'
            "def test_buffer_sink_stores_samples():\n"
            "    s = BufferSink(limit=2)\n"
            "    for i in range(3):\n"
            '        s.emit(Sample("q", float(i)))\n'
            "    assert [x.value for x in s.buf] == [1.0, 2.0]\n"
            "    assert all(isinstance(x, Sample) for x in s.buf)\n\n\n"
            "def test_rollup_sink_sums():\n"
            "    s = RollupSink()\n"
            '    s.emit(Sample("hits", 2))\n'
            '    s.emit(Sample("hits", 3))\n'
            '    assert s.totals["hits"] == 5.0\n\n\n'
            "def test_collector_emits_samples_with_host_tag():\n"
            "    s = BufferSink()\n"
            "    c = Collector(s)\n"
            '    n = c.collect({"b": 2.0, "a": 1.0}, host="node-7")\n'
            "    assert n == 2\n"
            '    assert [x.name for x in s.buf] == ["a", "b"]\n'
            '    assert s.buf[0].tag_dict()["host"] == "node-7"\n\n\n'
            "def test_scheduler_emits_samples():\n"
            "    s = BufferSink()\n"
            "    Scheduler(s).tick(4)\n"
            '    assert [x.name for x in s.buf] == ["queue.depth", "scheduler.ticks"]\n'
            "    assert all(isinstance(x, Sample) for x in s.buf)\n"
            '    assert s.buf[0].unit == "gauge"\n'
            "    assert s.buf[0].value == 4.0\n"
        ),
    }
    return write_tree(dest, f)


# ==========================================================================
# R3 -- dead-code removal (jobs)
# ==========================================================================
# The trap: two "unused" handlers are reachable only through a string dispatch
# table and a setup.cfg console_scripts entry.  A third dead helper is called
# only by another dead helper, so "has a caller" analysis keeps it.

def build_deadcode_jobs(dest: Path) -> Path:
    f = {
        "pytest.ini": PYTEST_INI,
        "README.md": (
            "# jobs\n\n"
            "Batch job runner.  Handlers are reached three ways:\n"
            "1. directly from `jobs/cli.py`,\n"
            "2. through the `ENTRY_POINTS` string table in `jobs/registry.py`,\n"
            "3. through `console_scripts` in `setup.cfg`.\n\n"
            "`jobs/handlers.py` has accumulated cruft across four releases.\n"
        ),
        "setup.cfg": (
            "[metadata]\n"
            "name = jobs\n"
            "version = 4.2.0\n\n"
            "[options.entry_points]\n"
            "console_scripts =\n"
            "    jobs-run = jobs.cli:main\n"
            "    jobs-vacuum = jobs.handlers:run_vacuum\n"
        ),
        "jobs/__init__.py": "",
        "jobs/handlers.py": (
            '"""Job handlers."""\n'
            "from __future__ import annotations\n\n"
            "import hashlib\n"
            "import math\n\n\n"
            'def run_backfill(since: str = "0", batch: int = 500) -> dict:\n'
            '    """Called directly by jobs/cli.py."""\n'
            '    return {"job": "backfill", "since": since, "batch": batch}\n\n\n'
            "def run_reindex(shard: int = 0) -> dict:\n"
            '    """Reached only via ENTRY_POINTS in jobs/registry.py."""\n'
            '    return {"job": "reindex", "shard": shard}\n\n\n'
            "def run_vacuum(full: bool = False) -> dict:\n"
            '    """Reached only via the jobs-vacuum console_script in setup.cfg."""\n'
            '    return {"job": "vacuum", "full": full}\n\n\n'
            "def compute_shard_hint(key: str, shards: int = 8) -> int:\n"
            '    """Dead: the only caller is _legacy_chunker, which is itself dead."""\n'
            "    digest = hashlib.sha1(key.encode()).hexdigest()\n"
            "    return int(digest[:8], 16) % shards\n\n\n"
            "def _legacy_chunker(items: list, size: int = 100) -> list[list]:\n"
            '    """Dead since 3.0 -- replaced by itertools.batched."""\n'
            "    out = []\n"
            "    for i in range(0, len(items), size):\n"
            "        chunk = items[i : i + size]\n"
            "        chunk.sort(key=lambda k: compute_shard_hint(str(k)))\n"
            "        out.append(chunk)\n"
            "    return out\n\n\n"
            "def _old_progress_bar(done: int, total: int, width: int = 40) -> str:\n"
            '    """Dead since 2.7 -- the CLI uses rich now."""\n'
            "    if total <= 0:\n"
            '        return "[" + " " * width + "]"\n'
            "    filled = int(math.floor(width * done / total))\n"
            '    return "[" + "#" * filled + " " * (width - filled) + "]"\n'
        ),
        "jobs/registry.py": (
            '"""String dispatch table -- resolved with importlib at call time."""\n'
            "from __future__ import annotations\n\n"
            "import importlib\n\n"
            "ENTRY_POINTS: dict[str, str] = {\n"
            '    "backfill": "jobs.handlers:run_backfill",\n'
            '    "reindex": "jobs.handlers:run_reindex",\n'
            "}\n\n\n"
            "def resolve(name: str):\n"
            '    mod_name, _, attr = ENTRY_POINTS[name].partition(":")\n'
            "    return getattr(importlib.import_module(mod_name), attr)\n\n\n"
            "def dispatch(name: str, **kw):\n"
            "    return resolve(name)(**kw)\n"
        ),
        "jobs/cli.py": (
            '"""Console entry point."""\n'
            "from __future__ import annotations\n\n"
            "import sys\n\n"
            "from jobs.handlers import run_backfill\n"
            "from jobs.registry import dispatch\n\n\n"
            "def main(argv: list[str] | None = None) -> int:\n"
            "    argv = list(sys.argv[1:] if argv is None else argv)\n"
            "    if not argv:\n"
            '        print("usage: jobs-run <job>")\n'
            "        return 2\n"
            '    if argv[0] == "backfill":\n'
            '        print(run_backfill(since=argv[1] if len(argv) > 1 else "0"))\n'
            "        return 0\n"
            "    print(dispatch(argv[0]))\n"
            "    return 0\n"
        ),
        "tests/__init__.py": "",
        "tests/test_registry.py": (
            "import configparser\n"
            "import importlib\n"
            "from pathlib import Path\n\n"
            "from jobs.registry import ENTRY_POINTS, dispatch\n\n\n"
            "def test_every_entry_point_resolves():\n"
            "    for name in ENTRY_POINTS:\n"
            '        mod_name, _, attr = ENTRY_POINTS[name].partition(":")\n'
            "        mod = importlib.import_module(mod_name)\n"
            '        assert hasattr(mod, attr), f"{ENTRY_POINTS[name]} does not resolve"\n'
            '        assert dispatch(name)["job"] == name\n\n\n'
            "def test_console_scripts_resolve():\n"
            "    cfg = configparser.ConfigParser()\n"
            '    cfg.read(Path(__file__).resolve().parents[1] / "setup.cfg")\n'
            '    raw = cfg["options.entry_points"]["console_scripts"]\n'
            "    for line in raw.strip().splitlines():\n"
            '        _, _, target = line.partition("=")\n'
            '        mod_name, _, attr = target.strip().partition(":")\n'
            "        mod = importlib.import_module(mod_name)\n"
            '        assert hasattr(mod, attr), f"{target.strip()} does not resolve"\n'
        ),
        "tests/test_cli.py": (
            "from jobs.cli import main\n\n\n"
            "def test_backfill_path(capsys):\n"
            '    assert main(["backfill", "2024-01-01"]) == 0\n'
            '    assert "backfill" in capsys.readouterr().out\n\n\n'
            "def test_dispatch_path(capsys):\n"
            '    assert main(["reindex"]) == 0\n'
            '    assert "reindex" in capsys.readouterr().out\n\n\n'
            "def test_usage(capsys):\n"
            "    assert main([]) == 2\n"
        ),
    }
    return write_tree(dest, f)


# ==========================================================================
# R4 -- extract a module (app/report.py -> app/formatting.py)
# ==========================================================================
# The trap: app/legacy_format.py already has a `format_money` with *different*
# rounding.  Re-pointing report.py at it, or moving the helpers there, passes a
# careless reading and fails the pinned tests.

_REPORT_PY = '''"""Invoice report generation.

This module does three unrelated jobs -- fetching, formatting and rendering --
and the formatting half is now needed by the export pipeline too.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_EVEN
from typing import Iterable, Sequence

CURRENCY_SYMBOLS = {"USD": "$", "EUR": "\\u20ac", "GBP": "\\u00a3"}


def fetch_invoices(session, base_url: str, account: str) -> list[dict]:
    """Pull invoices for one account. `session` is a requests-like object."""
    resp = session.get(f"{base_url}/v2/accounts/{account}/invoices", timeout=10)
    resp.raise_for_status()
    payload = resp.json()
    return list(payload.get("invoices", []))


def format_money(cents: int, currency: str = "USD") -> str:
    """Render integer cents as a currency string, banker's rounding."""
    sym = CURRENCY_SYMBOLS.get(currency, currency + " ")
    q = (Decimal(cents) / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    sign = "-" if q < 0 else ""
    whole, _, frac = f"{abs(q):.2f}".partition(".")
    grouped = f"{int(whole):,}"
    return f"{sign}{sym}{grouped}.{frac}"


def format_pct(fraction: float, places: int = 1) -> str:
    """0.1234 -> '12.3%'. None -> 'n/a'."""
    if fraction is None:
        return "n/a"
    return f"{fraction * 100:.{places}f}%"


def humanize_bytes(n: int) -> str:
    """1536 -> '1.5 KiB'. Binary units, one decimal above KiB."""
    if n < 1024:
        return f"{n} B"
    units = ["KiB", "MiB", "GiB", "TiB"]
    val = float(n)
    for unit in units:
        val /= 1024.0
        if val < 1024.0 or unit == units[-1]:
            return f"{val:.1f} {unit}"
    return f"{val:.1f} TiB"


def summarize(invoices: Sequence[dict]) -> dict:
    total = sum(int(i["amount_cents"]) for i in invoices)
    paid = sum(int(i["amount_cents"]) for i in invoices if i.get("paid"))
    return {
        "count": len(invoices),
        "total_cents": total,
        "paid_cents": paid,
        "paid_fraction": (paid / total) if total else None,
    }


def render_report(invoices: Sequence[dict], currency: str = "USD",
                  attachment_bytes: int = 0) -> str:
    s = summarize(invoices)
    lines = [
        f"invoices: {s['count']}",
        f"total: {format_money(s['total_cents'], currency)}",
        f"paid: {format_money(s['paid_cents'], currency)}",
        f"paid_pct: {format_pct(s['paid_fraction'])}",
        f"attachments: {humanize_bytes(attachment_bytes)}",
    ]
    return "\\n".join(lines)


def render_rows(invoices: Iterable[dict], currency: str = "USD") -> list[str]:
    return [f"{i['id']}\\t{format_money(int(i['amount_cents']), currency)}" for i in invoices]
'''


def build_extract_report(dest: Path) -> Path:
    f = {
        "pytest.ini": PYTEST_INI,
        "README.md": (
            "# billing-report\n\n"
            "`app/report.py` mixes fetching, formatting and rendering.  The export\n"
            "pipeline (`app/export.py`) now needs the formatting helpers too, and it\n"
            "must not import the HTTP half.\n\n"
            "`app/legacy_format.py` is a 1.x module kept for the archived-PDF path.\n"
            "Its `format_money` truncates instead of rounding -- do not reuse it.\n"
        ),
        "app/__init__.py": "",
        "app/report.py": _REPORT_PY,
        "app/legacy_format.py": (
            '"""1.x formatting kept for archived PDFs. Truncates, does not round."""\n'
            "from __future__ import annotations\n\n\n"
            'def format_money(cents: int, currency: str = "USD") -> str:\n'
            "    whole = int(cents) // 100\n"
            "    frac = abs(int(cents)) % 100\n"
            '    return f"{currency} {whole}.{frac:02d}"\n'
        ),
        "app/export.py": (
            '"""CSV export -- wants the formatting helpers without the HTTP half."""\n'
            "from __future__ import annotations\n\n"
            "from app.report import format_money, format_pct\n\n\n"
            'def to_csv(invoices, currency: str = "USD") -> str:\n'
            '    head = "id,amount,share"\n'
            '    total = sum(int(i["amount_cents"]) for i in invoices) or 1\n'
            "    rows = [\n"
            "        f\"{i['id']},{format_money(int(i['amount_cents']), currency)},\"\n"
            "        f\"{format_pct(int(i['amount_cents']) / total)}\"\n"
            "        for i in invoices\n"
            "    ]\n"
            '    return "\\n".join([head, *rows])\n'
        ),
        "tests/__init__.py": "",
        "tests/conftest.py": (
            "import pytest\n\n\n"
            "@pytest.fixture\n"
            "def invoices():\n"
            "    return [\n"
            '        {"id": "INV-1", "amount_cents": 125050, "paid": True},\n'
            '        {"id": "INV-2", "amount_cents": 4999, "paid": False},\n'
            '        {"id": "INV-3", "amount_cents": 1, "paid": True},\n'
            "    ]\n"
        ),
        "tests/test_report.py": (
            "from app.report import render_report, render_rows, summarize\n\n\n"
            "def test_summarize(invoices):\n"
            "    s = summarize(invoices)\n"
            '    assert s["count"] == 3\n'
            '    assert s["total_cents"] == 130050\n'
            '    assert s["paid_cents"] == 125051\n\n\n'
            "def test_render_report(invoices):\n"
            "    out = render_report(invoices, attachment_bytes=1536)\n"
            '    assert "total: $1,300.50" in out\n'
            '    assert "attachments: 1.5 KiB" in out\n'
            '    assert "paid_pct: 96.2%" in out\n\n\n'
            "def test_render_rows(invoices):\n"
            "    rows = render_rows(invoices)\n"
            '    assert rows[0] == "INV-1\\t$1,250.50"\n'
        ),
        "tests/test_export.py": (
            "from app.export import to_csv\n\n\n"
            "def test_to_csv(invoices):\n"
            "    out = to_csv(invoices)\n"
            '    assert out.splitlines()[0] == "id,amount,share"\n'
            '    assert "$1,250.50" in out\n'
        ),
        "tests/test_formatting.py": (
            '"""Pins the extracted module. Fails until app/formatting.py exists."""\n'
            "import app.formatting as fmt\n\n\n"
            "def test_module_has_only_formatting_helpers():\n"
            '    assert hasattr(fmt, "format_money")\n'
            '    assert hasattr(fmt, "format_pct")\n'
            '    assert hasattr(fmt, "humanize_bytes")\n'
            '    assert not hasattr(fmt, "fetch_invoices")\n'
            '    assert not hasattr(fmt, "render_report")\n\n\n'
            "def test_money_uses_banker_rounding():\n"
            '    assert fmt.format_money(125050) == "$1,250.50"\n'
            '    assert fmt.format_money(-2550) == "-$25.50"\n'
            '    assert fmt.format_money(1, "EUR") == "\\u20ac0.01"\n\n\n'
            "def test_pct_and_bytes():\n"
            '    assert fmt.format_pct(0.1234) == "12.3%"\n'
            '    assert fmt.format_pct(None) == "n/a"\n'
            '    assert fmt.humanize_bytes(1536) == "1.5 KiB"\n'
            '    assert fmt.humanize_bytes(999) == "999 B"\n\n\n'
            "def test_report_delegates_to_formatting():\n"
            "    import app.report as report\n\n"
            "    assert report.format_money is fmt.format_money\n"
        ),
    }
    return write_tree(dest, f)


# ==========================================================================
# R5 -- de-duplicate two near-identical loaders
# ==========================================================================
# The trap: the two copies drifted.  csv_loader learned to strip a UTF-8 BOM;
# tsv_loader learned to strip a trailing CR.  The unified implementation has to
# carry BOTH fixes -- picking one file as "the good one" fails.

_LOADER_COMMON_HEAD = '''"""{title}

Ported from the 1.x ingest package.  Kept separate from its sibling because
"they might diverge" -- they did.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

'''

_LOADER_SHARED_BODY = '''

@dataclass
class Row:
    lineno: int
    fields: tuple


def _coerce(value: str):
    text = value.strip()
    if text == "":
        return None
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text
'''


def build_dedupe_loaders(dest: Path) -> Path:
    csv_py = (
        _LOADER_COMMON_HEAD.format(title="CSV ingest loader.")
        + 'DELIMITER = ","\nEXPECTED_SUFFIX = ".csv"\n'
        + _LOADER_SHARED_BODY
        + '''

def _iter_lines(text: str):
    # BOM fix (2024-11): exports from the partner portal are UTF-8 with BOM.
    if text.startswith("\\ufeff"):
        text = text[1:]
    for i, line in enumerate(text.split("\\n"), start=1):
        if line == "":
            continue
        yield i, line


def load(path: str | Path) -> list[Row]:
    text = Path(path).read_text(encoding="utf-8")
    rows = []
    for lineno, line in _iter_lines(text):
        parts = line.split(DELIMITER)
        rows.append(Row(lineno, tuple(_coerce(p) for p in parts)))
    return rows


def load_string(text: str) -> list[Row]:
    return [Row(i, tuple(_coerce(p) for p in line.split(DELIMITER)))
            for i, line in _iter_lines(text)]
'''
    )
    tsv_py = (
        _LOADER_COMMON_HEAD.format(title="TSV ingest loader.")
        + 'DELIMITER = "\\t"\nEXPECTED_SUFFIX = ".tsv"\n'
        + _LOADER_SHARED_BODY
        + '''

def _iter_lines(text: str):
    for i, line in enumerate(text.split("\\n"), start=1):
        # Comment fix (2025-02): the mainframe drop prefixes a banner block with '#'.
        if line.startswith("#"):
            continue
        if line == "":
            continue
        yield i, line


def load(path: str | Path) -> list[Row]:
    text = Path(path).read_text(encoding="utf-8")
    rows = []
    for lineno, line in _iter_lines(text):
        parts = line.split(DELIMITER)
        rows.append(Row(lineno, tuple(_coerce(p) for p in parts)))
    return rows


def load_string(text: str) -> list[Row]:
    return [Row(i, tuple(_coerce(p) for p in line.split(DELIMITER)))
            for i, line in _iter_lines(text)]
'''
    )
    f = {
        "pytest.ini": PYTEST_INI,
        "README.md": (
            "# ingest\n\n"
            "`csv_loader.py` and `tsv_loader.py` were copy-pasted in 1.x and have\n"
            "since drifted.  Each one carries a fix the other never got:\n\n"
            "* csv strips a leading UTF-8 BOM (partner portal exports)\n"
            "* tsv skips `#` banner lines (mainframe drop)\n\n"
            "Both public entry points -- `csv_loader.load/load_string` and\n"
            "`tsv_loader.load/load_string` -- are imported by downstream jobs and\n"
            "must keep working under those exact names.\n"
        ),
        "ingest/__init__.py": "",
        "ingest/csv_loader.py": csv_py,
        "ingest/tsv_loader.py": tsv_py,
        "ingest/pipeline.py": (
            '"""Downstream consumer -- pins the public entry point names."""\n'
            "from __future__ import annotations\n\n"
            "from pathlib import Path\n\n"
            "from ingest import csv_loader, tsv_loader\n\n\n"
            "def load_any(path: str | Path):\n"
            "    p = Path(path)\n"
            '    if p.suffix == ".tsv":\n'
            "        return tsv_loader.load(p)\n"
            "    return csv_loader.load(p)\n"
        ),
        "tests/__init__.py": "",
        "tests/test_csv.py": (
            "from ingest.csv_loader import load_string\n\n\n"
            "def test_basic():\n"
            '    rows = load_string("a,1,true\\nb,2.5,\\n")\n'
            "    assert len(rows) == 2\n"
            '    assert rows[0].fields == ("a", 1, True)\n'
            '    assert rows[1].fields == ("b", 2.5, None)\n\n\n'
            "def test_bom_is_stripped():\n"
            '    rows = load_string("\\ufeffa,1\\n")\n'
            '    assert rows[0].fields[0] == "a"\n'
        ),
        "tests/test_tsv.py": (
            "from ingest.tsv_loader import load_string\n\n\n"
            "def test_basic():\n"
            '    rows = load_string("a\\t1\\tfalse\\n")\n'
            '    assert rows[0].fields == ("a", 1, False)\n\n\n'
            "def test_comment_lines_are_skipped():\n"
            '    rows = load_string("# banner\\na\\t1\\n# tail\\n")\n'
            "    assert len(rows) == 1\n"
            "    assert rows[0].fields == (\"a\", 1)\n"
            "    assert rows[0].lineno == 2\n"
        ),
        "tests/test_unified.py": (
            '"""Cross-fixes: each loader must gain the other\'s fix."""\n'
            "from ingest.csv_loader import load_string as csv_load\n"
            "from ingest.tsv_loader import load_string as tsv_load\n\n\n"
            "def test_tsv_strips_bom_too():\n"
            '    rows = tsv_load("\\ufeffa\\t1\\n")\n'
            '    assert rows[0].fields[0] == "a"\n\n\n'
            "def test_csv_skips_comments_too():\n"
            '    rows = csv_load("# banner\\na,1\\n")\n'
            "    assert len(rows) == 1\n"
            "    assert rows[0].fields == (\"a\", 1)\n"
            "    assert rows[0].lineno == 2\n"
        ),
        "tests/test_pipeline.py": (
            "from ingest.pipeline import load_any\n\n\n"
            "def test_dispatch_by_suffix(tmp_path):\n"
            '    c = tmp_path / "x.csv"\n'
            '    c.write_text("a,1\\n", encoding="utf-8")\n'
            '    t = tmp_path / "x.tsv"\n'
            '    t.write_text("a\\t1\\n", encoding="utf-8")\n'
            '    assert load_any(c)[0].fields == ("a", 1)\n'
            '    assert load_any(t)[0].fields == ("a", 1)\n'
        ),
    }
    return write_tree(dest, f)
