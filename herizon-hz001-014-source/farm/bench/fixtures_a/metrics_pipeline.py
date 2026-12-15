"""Fixture: ``metrics_pipeline`` -- a small telemetry ingest service.

Shape: an ndjson stream -> ``normalize`` -> a registry-built fan-out of sinks
(``rollup`` aggregates, ``jsonl`` archives).  13-17 files, a real pytest suite,
a dead ``metrics/legacy/`` package that shadows the live names (``LegacySink``,
``route_record``, its own env vars) as the standing red herring, and a
``docs/`` folder that carries the written specs the coding tasks are graded
against.

Variants
--------
``clean``           everything passes; used by the read-only comprehension tasks
``normalize_stub``  ``normalize_record`` is a NotImplementedError stub
``p95_feature``     clean + a new p95 test file the RollupSink cannot satisfy
``cli_stub``        clean + a CLI test file; ``cli.py`` only knows ``--version``
``registry_bug``    ``build_pipeline`` has a mutable-default accumulator; the
                    traceback surfaces two modules away in ``jsonl_sink.emit``
"""
from __future__ import annotations

from pathlib import Path

from .common import pytest_ini, wipe, write_tree

VARIANTS = ("clean", "normalize_stub", "p95_feature", "cli_stub", "registry_bug")

# ---------------------------------------------------------------------------
# package sources
# ---------------------------------------------------------------------------

PYPROJECT = """
    [project]
    name = "metrics-pipeline"
    version = "0.7.3"
    description = "ndjson telemetry ingest with pluggable sinks"
    requires-python = ">=3.11"
    dependencies = []

    [tool.pytest.ini_options]
    testpaths = ["tests"]
"""

README = """
    # metrics-pipeline

    Ingests newline-delimited JSON metric records, canonicalises them, and fans
    each canonical record out to every configured sink.

        ndjson lines -> ingest.parse_line -> normalize.normalize_record
                     -> registry.dispatch_record -> [RollupSink, JsonlSink, ...]

    ## Configuration

    Resolution order is `explicit kwargs > environment > metrics.config.DEFAULTS`.
    See `metrics/config.py` for the environment variable table.

    ## Sinks

    A sink subclasses the base class in `metrics/sinks/base.py` and is announced
    to `metrics/registry.py` with `register(name, cls)`.  Nothing else in the
    package is allowed to import a sink class directly.

    ## CLI

        python -m metrics --version
        python -m metrics ingest --input IN.ndjson --out OUT.ndjson \\
            --sink rollup --sink jsonl [--window SECONDS]

    See `docs/cli_spec.md`.

    ## metrics/legacy

    The 0.4 ingest path.  Kept on disk because two dashboards still parse its
    output format.  It is not imported by anything in 0.7 and must not be
    extended.
"""

CONFIG_PY = '''
    """Configuration resolution.

    Precedence: explicit kwargs > environment > DEFAULTS.  This is the only
    module in the reachable 0.7 code path that touches ``os.environ``.
    """
    from __future__ import annotations

    import os

    DEFAULTS: dict[str, object] = {
        "rollup_window_s": 60,
        "max_tags": 8,
        "default_unit": "count",
        "sink": "jsonl",
        "path": "metrics.ndjson",
    }

    #: environment variable -> (config key, caster)
    ENV_TABLE: dict[str, tuple[str, type]] = {
        "METRICS_ROLLUP_WINDOW": ("rollup_window_s", int),
        "METRICS_MAX_TAGS": ("max_tags", int),
        "METRICS_SINK": ("sink", str),
    }


    def load_config(**overrides: object) -> dict[str, object]:
        """Return a fresh config dict.  Never returns DEFAULTS itself."""
        cfg = dict(DEFAULTS)
        for env_name, (key, caster) in ENV_TABLE.items():
            raw = os.environ.get(env_name)
            if raw not in (None, ""):
                cfg[key] = caster(raw)
        cfg.update({k: v for k, v in overrides.items() if v is not None})
        return cfg
'''

NORMALIZE_HEAD = '''
    """Raw records -> the canonical record every sink relies on.

    CANONICAL RECORD
        name   str    lowercase; every run of non ``[a-z0-9]`` characters becomes a
                      single ``_``; leading/trailing ``_`` stripped
        value  float  bools are rejected
        ts     int    epoch seconds, floored
        unit   str    falls back to ``cfg['default_unit']``
        tags   dict[str, str]  keys slugged like ``name``, values ``str()``-ed,
                      truncated to ``cfg['max_tags']`` entries keeping the
                      lowest keys in sort order

    The full prose spec lives in ``docs/normalize_spec.md``.
    """
    from __future__ import annotations

    import math
    import re

    from . import config

    _SLUG_RE = re.compile(r"[^a-z0-9]+")


    def slug(text: object) -> str:
        """Canonical identifier form used for both metric names and tag keys."""
        return _SLUG_RE.sub("_", str(text).strip().lower()).strip("_")


    def _coerce_value(raw: object) -> float:
        if isinstance(raw, bool):
            raise ValueError("bool is not a metric value")
        try:
            return float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ValueError(f"unparseable value: {raw!r}") from exc


    def _merge_tags(tags: dict | None, extra: dict | None = None) -> dict[str, str]:
        merged: dict[str, str] = dict(extra or {})
        merged.update(tags or {})
        return {slug(k): str(v) for k, v in merged.items() if slug(k)}

'''

NORMALIZE_IMPL = '''

    def normalize_record(raw: dict, cfg: dict | None = None) -> dict:
        """Canonicalise one raw record.  Raises ValueError on anything unusable."""
        cfg = cfg or config.load_config()
        if not isinstance(raw, dict):
            raise ValueError(f"record must be a mapping, got {type(raw).__name__}")
        name = slug(raw.get("name", ""))
        if not name:
            raise ValueError("record has no usable name")
        if "value" not in raw:
            raise ValueError("record has no value")
        value = _coerce_value(raw["value"])
        ts = int(math.floor(_coerce_value(raw.get("ts", 0))))
        unit = str(raw.get("unit") or cfg["default_unit"])
        tags = _merge_tags(raw.get("tags"))
        max_tags = int(cfg["max_tags"])
        if len(tags) > max_tags:
            tags = {k: tags[k] for k in sorted(tags)[:max_tags]}
        return {"name": name, "value": value, "ts": ts, "unit": unit, "tags": tags}
'''

NORMALIZE_STUB = '''

    def normalize_record(raw: dict, cfg: dict | None = None) -> dict:
        """Canonicalise one raw record.  Raises ValueError on anything unusable.

        TODO(0.7): port from metrics/legacy/old_ingest.py:normalise_v4 -- note the
        0.4 code slugs tag keys but NOT metric names, and never capped tag count.
        Spec: docs/normalize_spec.md
        """
        raise NotImplementedError("normalize_record is not implemented yet")
'''

SINKS_INIT = '''
    """Sink implementations.  Import sinks through ``metrics.registry``."""
    from .base import Sink
    from .jsonl_sink import JsonlSink
    from .rollup import RollupSink

    __all__ = ["Sink", "JsonlSink", "RollupSink"]
'''

SINK_BASE = '''
    """The sink interface.  Every live sink subclasses ``Sink``."""
    from __future__ import annotations


    class Sink:
        """A destination for canonical records.

        Lifecycle: ``__init__`` -> ``emit`` (many) -> ``flush`` -> ``close``.
        ``flush`` returns the sink's summary rows; ``close`` is idempotent.
        """

        name: str = "base"

        def __init__(self, **opts: object) -> None:
            self.opts = dict(opts)
            self.closed = False

        def emit(self, record: dict) -> None:
            raise NotImplementedError

        def flush(self) -> list[dict]:
            return []

        def close(self) -> None:
            self.closed = True
'''

SINK_JSONL = '''
    """Archive sink: one canonical record per line, keys sorted."""
    from __future__ import annotations

    import json
    from pathlib import Path

    from .base import Sink


    class JsonlSink(Sink):
        name = "jsonl"

        def __init__(self, path: str | Path = "metrics.ndjson", **opts: object) -> None:
            super().__init__(**opts)
            self.path = Path(path)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = self.path.open("a", encoding="utf-8")
            self.written = 0

        def emit(self, record: dict) -> None:
            self._fh.write(json.dumps(record, sort_keys=True) + "\\n")
            self.written += 1

        def flush(self) -> list[dict]:
            self._fh.flush()
            return [{"sink": self.name, "path": str(self.path), "written": self.written}]

        def close(self) -> None:
            if not self.closed:
                self._fh.close()
            super().close()
'''


def _sink_rollup(with_p95: bool) -> str:
    p95_import = "    import math\n" if with_p95 else ""
    p95_row = (
        '                "p95": sorted(values)[max(0, math.ceil(0.95 * len(values)) - 1)],\n'
        if with_p95 else ""
    )
    return f'''
    """Fixed-window aggregation sink."""
    from __future__ import annotations

{p95_import}    from .base import Sink


    class RollupSink(Sink):
        """Buckets records by ``ts // window_s`` and summarises each bucket.

        A bucket row is ``name``, ``bucket_start``, ``count``, ``sum``, ``min``,
        ``max``, ``avg``.  Rows come out sorted by (name, bucket_start).
        """

        name = "rollup"

        def __init__(self, window_s: int = 60, **opts: object) -> None:
            super().__init__(**opts)
            self.window_s = int(window_s or 60)
            self._buckets: dict[tuple[str, int], list[float]] = {{}}

        def emit(self, record: dict) -> None:
            bucket = int(record["ts"]) // self.window_s
            self._buckets.setdefault((record["name"], bucket), []).append(
                float(record["value"])
            )

        def flush(self) -> list[dict]:
            rows: list[dict] = []
            for (name, bucket), values in sorted(self._buckets.items()):
                rows.append({{
                    "name": name,
                    "bucket_start": bucket * self.window_s,
                    "count": len(values),
                    "sum": sum(values),
                    "min": min(values),
                    "max": max(values),
                    "avg": sum(values) / len(values),
{p95_row}                }})
            return rows
'''


def _registry(buggy: bool) -> str:
    if buggy:
        pipeline = '''
    def build_pipeline(names, cfg=None, _sinks=[]):
        """Build one sink per entry in ``names``.

        ``_sinks`` lets the hot-reload path extend a pipeline that is already
        running instead of tearing the process down.
        """
        for n in names:
            _sinks.append(build_sink(n, cfg))
        return _sinks
'''
    else:
        pipeline = '''
    def build_pipeline(names, cfg=None, _sinks=None):
        """Build one sink per entry in ``names``.

        ``_sinks`` lets the hot-reload path extend a pipeline that is already
        running instead of tearing the process down.
        """
        sinks = [] if _sinks is None else _sinks
        for n in names:
            sinks.append(build_sink(n, cfg))
        return sinks
'''
    return '''
    """Sink name -> class, plus the record fan-out.

    Nothing outside this module may instantiate a sink class directly.
    """
    from __future__ import annotations

    from .sinks import JsonlSink, RollupSink, Sink

    SINKS: dict[str, type[Sink]] = {}

    #: how a resolved config dict is projected onto each sink's kwargs
    SINK_OPTS = {
        "rollup": lambda cfg: {"window_s": cfg.get("rollup_window_s", 60)},
        "jsonl": lambda cfg: {"path": cfg.get("path", "metrics.ndjson")},
    }


    def register(name: str, factory: type[Sink]) -> type[Sink]:
        SINKS[name] = factory
        return factory


    def build_sink(name: str, cfg: dict | None = None) -> Sink:
        if name not in SINKS:
            raise KeyError(f"unknown sink: {name}")
        project = SINK_OPTS.get(name, lambda _cfg: {})
        return SINKS[name](**project(dict(cfg or {})))

''' + pipeline + '''

    def dispatch_record(record: dict, sinks: list[Sink]) -> None:
        """Fan one canonical record out to every sink in the pipeline."""
        for sink in sinks:
            sink.emit(record)


    register("rollup", RollupSink)
    register("jsonl", JsonlSink)
'''


INGEST_PY = '''
    """Stream driver: lines in, sink summaries out."""
    from __future__ import annotations

    import json

    from . import config, normalize, registry


    def parse_line(line: str) -> dict:
        """Parse one ndjson line.  Blank lines are not records."""
        line = line.strip()
        if not line:
            raise ValueError("blank line")
        return json.loads(line)


    def run_ingest(lines, sink_names=None, cfg=None) -> tuple[dict, dict]:
        """Run the whole pipeline over ``lines``.

        Returns ``(stats, results)`` where ``stats`` has ``seen``/``ok``/``errors``
        and ``sinks`` (the pipeline's sink names, in build order), and ``results``
        maps sink name -> the rows that sink flushed.
        """
        cfg = dict(cfg or config.load_config())
        sink_names = list(sink_names or [cfg["sink"]])

        # 0.5 era: dry-build the pipeline so a bad sink name fails before we
        # start consuming the stream.
        probe = registry.build_pipeline(sink_names, cfg)
        for sink in probe:
            sink.close()

        sinks = registry.build_pipeline(sink_names, cfg)
        stats: dict = {"seen": 0, "ok": 0, "errors": [], "sinks": [s.name for s in sinks]}
        for line in lines:
            stats["seen"] += 1
            try:
                record = normalize.normalize_record(parse_line(line), cfg)
            except (ValueError, json.JSONDecodeError) as exc:
                stats["errors"].append(str(exc))
                continue
            registry.dispatch_record(record, sinks)
            stats["ok"] += 1
        results = {sink.name: sink.flush() for sink in sinks}
        for sink in sinks:
            sink.close()
        return stats, results
'''

CLI_FULL = '''
    """Command line entry point.  Spec: docs/cli_spec.md."""
    from __future__ import annotations

    import argparse
    import sys

    from . import config, ingest

    VERSION = "0.7.3"


    def build_parser() -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(prog="metrics")
        parser.add_argument("--version", action="store_true", help="print version and exit")
        sub = parser.add_subparsers(dest="command")

        ing = sub.add_parser("ingest", help="ingest an ndjson metric stream")
        ing.add_argument("--input", required=True, help="ndjson file, or - for stdin")
        ing.add_argument("--out", default="metrics.ndjson", help="jsonl sink output path")
        ing.add_argument("--sink", action="append", dest="sinks", default=None,
                         help="sink name; repeatable")
        ing.add_argument("--window", type=int, default=None, help="rollup window seconds")
        return parser


    def main(argv: list[str] | None = None) -> int:
        parser = build_parser()
        args = parser.parse_args(argv if argv is not None else sys.argv[1:])
        if args.version:
            print(VERSION)
            return 0
        if args.command != "ingest":
            parser.print_usage()
            return 1

        try:
            if args.input == "-":
                lines = sys.stdin.readlines()
            else:
                with open(args.input, encoding="utf-8") as fh:
                    lines = fh.readlines()
        except OSError as exc:
            print(f"cannot read input: {exc}", file=sys.stderr)
            return 1

        cfg = config.load_config(rollup_window_s=args.window, path=args.out)
        sinks = args.sinks or ["rollup", "jsonl"]
        try:
            stats, _results = ingest.run_ingest(lines, sinks, cfg)
        except KeyError as exc:
            print(f"unknown sink: {exc}", file=sys.stderr)
            return 2
        print(f"ingested {stats['ok']}/{stats['seen']} records into {len(sinks)} sink(s)")
        return 0


    if __name__ == "__main__":
        raise SystemExit(main())
'''

CLI_STUB = '''
    """Command line entry point.

    TODO(0.7): only ``--version`` survived the 0.6 rewrite.  The ingest
    subcommand still has to be re-added -- spec in docs/cli_spec.md.
    """
    from __future__ import annotations

    import argparse
    import sys

    from . import config, ingest

    VERSION = "0.7.3"


    def build_parser() -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(prog="metrics")
        parser.add_argument("--version", action="store_true", help="print version and exit")
        return parser


    def main(argv: list[str] | None = None) -> int:
        parser = build_parser()
        args = parser.parse_args(argv if argv is not None else sys.argv[1:])
        if args.version:
            print(VERSION)
            return 0
        parser.print_usage()
        return 1


    if __name__ == "__main__":
        raise SystemExit(main())
'''

LEGACY_INIT = '''
    """0.4 ingest path.  Dead since 0.6 -- kept only so two dashboards can still
    be pointed at the old output format.  Nothing in 0.7 imports this."""
'''

LEGACY_OLD_INGEST = '''
    """The 0.4 ingest path.  DO NOT EXTEND.

    Reads its own environment variables and defines its own sink base; none of it
    is reachable from ``metrics.cli``.
    """
    from __future__ import annotations

    import os
    import re

    OLD_METRICS_DIR = os.environ.get("OLD_METRICS_DIR", "/var/lib/metrics")
    LEGACY_FORMAT = os.environ.get("METRICS_LEGACY_FORMAT", "v4")

    _TAG_RE = re.compile(r"[^A-Za-z0-9]+")


    class LegacySink:
        """0.4 sink base.  Unrelated to metrics.sinks.base.Sink."""

        name = "legacy"

        def write(self, row: dict) -> None:
            raise NotImplementedError

        def finish(self) -> list[dict]:
            return []


    def normalise_v4(raw: dict) -> dict:
        """0.4 canonicalisation: slugs tag keys, leaves the metric name alone,
        never caps the tag count."""
        tags = {_TAG_RE.sub("_", k).lower(): v for k, v in (raw.get("tags") or {}).items()}
        return {"name": raw.get("name"), "value": raw.get("value"),
                "ts": raw.get("ts"), "tags": tags}


    def route_record(row: dict, sinks: list[LegacySink]) -> int:
        """0.4 fan-out.  Superseded by metrics.registry.dispatch_record."""
        for sink in sinks:
            sink.write(row)
        return len(sinks)


    def compute_rollup(rows: list[dict], window: int = 60) -> dict:
        """0.4 aggregation.  Superseded by metrics.sinks.rollup.RollupSink."""
        out: dict = {}
        for row in rows:
            key = (row.get("name"), int(row.get("ts", 0)) // window)
            out.setdefault(key, []).append(float(row.get("value", 0)))
        return out
'''

DOCS_NORMALIZE = """
    # normalize_record -- written spec

    `normalize_record(raw: dict, cfg: dict | None = None) -> dict`

    `cfg` defaults to `metrics.config.load_config()`.

    | field  | rule |
    |--------|------|
    | `name` | `slug(raw['name'])`. Empty result -> `ValueError`. |
    | `value`| `float`. Missing key -> `ValueError`. `bool` -> `ValueError`. Numeric strings are accepted. |
    | `ts`   | `int(floor(float(raw.get('ts', 0))))`. |
    | `unit` | `str(raw['unit'])` when truthy, else `cfg['default_unit']`. |
    | `tags` | keys slugged, values `str()`-ed, keys that slug to `''` dropped. If more than `cfg['max_tags']` remain, keep the first `max_tags` in sorted key order. |

    `slug(text)` lowercases, replaces every run of non-`[a-z0-9]` with a single
    `_`, and strips leading/trailing `_`.

    A non-mapping `raw` raises `ValueError`, never `TypeError` -- `ingest` only
    catches `ValueError` and `json.JSONDecodeError`.
"""

DOCS_ROLLUP = """
    # rollup rows

    One row per (name, bucket).  `bucket = ts // window_s`, `bucket_start =
    bucket * window_s`.  Rows are sorted by `(name, bucket_start)`.

    | key | meaning |
    |-----|---------|
    | `count` | number of records in the bucket |
    | `sum` / `min` / `max` / `avg` | over the bucket's values |

    ## Pending: p95 (ticket OPS-441)

    Dashboards need a tail number.  Add `p95` to every rollup row using the
    **nearest-rank** definition, so it is always an observed value and never an
    interpolation:

        p95 = sorted(values)[max(0, ceil(0.95 * len(values)) - 1)]

    A single-value bucket therefore reports that value as its p95.
"""

DOCS_CLI = """
    # CLI spec

        metrics --version                 -> prints the version, exit 0
        metrics ingest --input PATH --out PATH [--sink NAME ...] [--window S]

    `ingest`:

    * `--input` is an ndjson file; `-` means stdin.  Unreadable -> message on
      stderr, exit **1**.
    * `--out` is the JsonlSink path (default `metrics.ndjson`).
    * `--sink` is repeatable.  Default pipeline is `["rollup", "jsonl"]`.
      An unknown sink name -> message on stderr, exit **2**.
    * `--window` overrides `rollup_window_s`.
    * On success print exactly one line to stdout:
      `ingested {ok}/{seen} records into {n} sink(s)` and exit **0**.
    * No subcommand at all -> usage, exit 1.
"""

# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------

TEST_NORMALIZE = '''
    import pytest

    from metrics.normalize import normalize_record, slug


    def test_slug_collapses_runs_of_punctuation():
        assert slug("HTTP.Requests  Total!!") == "http_requests_total"


    def test_name_is_slugged_and_value_coerced_from_string():
        rec = normalize_record({"name": "HTTP.Requests Total", "value": "12.5", "ts": 10})
        assert rec["name"] == "http_requests_total"
        assert rec["value"] == pytest.approx(12.5)


    def test_ts_is_floored_to_int():
        rec = normalize_record({"name": "a", "value": 1, "ts": 1690000000.9})
        assert rec["ts"] == 1690000000
        assert isinstance(rec["ts"], int)


    def test_unit_defaults_and_overrides():
        assert normalize_record({"name": "a", "value": 1})["unit"] == "count"
        assert normalize_record({"name": "a", "value": 1, "unit": "ms"})["unit"] == "ms"


    def test_tags_are_slugged_stringified_and_capped():
        raw = {"name": "a", "value": 1,
               "tags": {"Host Name": "web-1", "b": 2, "c": 3, "!": "dropped"}}
        rec = normalize_record(raw, {"default_unit": "count", "max_tags": 2})
        assert rec["tags"] == {"b": "2", "c": "3"}
        rec_all = normalize_record(raw, {"default_unit": "count", "max_tags": 8})
        assert rec_all["tags"] == {"host_name": "web-1", "b": "2", "c": "3"}


    def test_unusable_records_raise_value_error():
        with pytest.raises(ValueError):
            normalize_record({"value": 1})
        with pytest.raises(ValueError):
            normalize_record({"name": "a"})
        with pytest.raises(ValueError):
            normalize_record({"name": "a", "value": True})
        with pytest.raises(ValueError):
            normalize_record({"name": "a", "value": "nope"})
'''

TEST_ROLLUP = '''
    from metrics.sinks.rollup import RollupSink


    def _rec(name, value, ts):
        return {"name": name, "value": value, "ts": ts, "unit": "count", "tags": {}}


    def test_records_land_in_the_right_bucket():
        sink = RollupSink(window_s=60)
        sink.emit(_rec("a", 1, 0))
        sink.emit(_rec("a", 3, 59))
        sink.emit(_rec("a", 5, 60))
        rows = sink.flush()
        assert [r["bucket_start"] for r in rows] == [0, 60]
        assert [r["count"] for r in rows] == [2, 1]


    def test_bucket_summary_fields():
        sink = RollupSink(window_s=60)
        for v in (2, 4, 6):
            sink.emit(_rec("a", v, 10))
        row = sink.flush()[0]
        assert row["sum"] == 12 and row["min"] == 2 and row["max"] == 6
        assert row["avg"] == 4


    def test_rows_sorted_by_name_then_bucket():
        sink = RollupSink(window_s=10)
        sink.emit(_rec("b", 1, 0))
        sink.emit(_rec("a", 1, 20))
        sink.emit(_rec("a", 1, 0))
        rows = sink.flush()
        assert [(r["name"], r["bucket_start"]) for r in rows] == [("a", 0), ("a", 20), ("b", 0)]


    def test_window_zero_falls_back_to_default():
        assert RollupSink(window_s=0).window_s == 60


    def test_close_is_idempotent():
        sink = RollupSink()
        sink.close()
        sink.close()
        assert sink.closed
'''

TEST_ROLLUP_P95 = '''
    """OPS-441: dashboards need a tail number on every rollup row."""
    from metrics.sinks.rollup import RollupSink


    def _rec(value, ts=0):
        return {"name": "lat", "value": value, "ts": ts, "unit": "ms", "tags": {}}


    def test_p95_is_nearest_rank_not_interpolated():
        sink = RollupSink(window_s=60)
        for v in range(1, 21):          # 1..20 -> ceil(.95*20)=19 -> index 18 -> 19
            sink.emit(_rec(v))
        assert sink.flush()[0]["p95"] == 19


    def test_p95_of_single_value_bucket_is_that_value():
        sink = RollupSink(window_s=60)
        sink.emit(_rec(7))
        assert sink.flush()[0]["p95"] == 7


    def test_p95_present_on_every_row_and_never_below_avg_or_above_max():
        sink = RollupSink(window_s=10)
        sink.emit(_rec(1, 0))
        sink.emit(_rec(9, 0))
        sink.emit(_rec(4, 10))
        for row in sink.flush():
            assert "p95" in row
            assert row["avg"] <= row["p95"] <= row["max"]
'''

TEST_INGEST = '''
    import json

    import pytest

    from metrics import ingest


    LINES = [
        json.dumps({"name": "HTTP.Requests", "value": 1, "ts": 0}),
        json.dumps({"name": "HTTP.Requests", "value": 3, "ts": 30}),
        json.dumps({"name": "HTTP.Requests", "value": 5, "ts": 90}),
        "{not json}",
        json.dumps({"value": 9, "ts": 0}),
    ]


    def test_parse_line_rejects_blank_lines():
        assert ingest.parse_line('{"a": 1}') == {"a": 1}
        with pytest.raises(ValueError):
            ingest.parse_line("   ")


    def test_ingest_writes_one_line_per_accepted_record(tmp_path):
        out = tmp_path / "out.ndjson"
        cfg = {"rollup_window_s": 60, "max_tags": 8, "default_unit": "count",
               "sink": "jsonl", "path": str(out)}
        stats, _results = ingest.run_ingest(LINES, ["rollup", "jsonl"], cfg)
        assert stats["ok"] == 3
        assert len(out.read_text().strip().splitlines()) == 3


    def test_ingest_builds_exactly_one_sink_per_name(tmp_path):
        cfg = {"rollup_window_s": 60, "max_tags": 8, "default_unit": "count",
               "sink": "jsonl", "path": str(tmp_path / "out.ndjson")}
        stats, _results = ingest.run_ingest(LINES, ["rollup", "jsonl"], cfg)
        assert stats["sinks"] == ["rollup", "jsonl"]


    def test_ingest_reports_bad_records_without_aborting(tmp_path):
        cfg = {"rollup_window_s": 60, "max_tags": 8, "default_unit": "count",
               "sink": "jsonl", "path": str(tmp_path / "out.ndjson")}
        stats, _results = ingest.run_ingest(LINES, ["jsonl"], cfg)
        assert stats["seen"] == 5
        assert len(stats["errors"]) == 2


    def test_ingest_rollup_buckets_the_stream(tmp_path):
        cfg = {"rollup_window_s": 60, "max_tags": 8, "default_unit": "count",
               "sink": "jsonl", "path": str(tmp_path / "out.ndjson")}
        _stats, results = ingest.run_ingest(LINES, ["rollup", "jsonl"], cfg)
        rows = results["rollup"]
        assert [(r["bucket_start"], r["count"]) for r in rows] == [(0, 2), (60, 1)]
'''

TEST_CLI = '''
    import json

    from metrics import cli


    def _write_stream(tmp_path):
        src = tmp_path / "in.ndjson"
        src.write_text("\\n".join([
            json.dumps({"name": "a", "value": 1, "ts": 0}),
            json.dumps({"name": "a", "value": 3, "ts": 30}),
            "{bad}",
        ]) + "\\n")
        return src


    def test_version_flag(capsys):
        assert cli.main(["--version"]) == 0
        assert capsys.readouterr().out.strip() == cli.VERSION


    def test_ingest_writes_the_out_file(tmp_path):
        src = _write_stream(tmp_path)
        out = tmp_path / "out.ndjson"
        rc = cli.main(["ingest", "--input", str(src), "--out", str(out),
                       "--sink", "rollup", "--sink", "jsonl"])
        assert rc == 0
        assert len(out.read_text().strip().splitlines()) == 2


    def test_ingest_prints_the_summary_line(tmp_path, capsys):
        src = _write_stream(tmp_path)
        rc = cli.main(["ingest", "--input", str(src),
                       "--out", str(tmp_path / "out.ndjson"), "--sink", "jsonl"])
        assert rc == 0
        assert capsys.readouterr().out.strip() == "ingested 2/3 records into 1 sink(s)"


    def test_unknown_sink_exits_two(tmp_path):
        src = _write_stream(tmp_path)
        rc = cli.main(["ingest", "--input", str(src),
                       "--out", str(tmp_path / "out.ndjson"), "--sink", "kafka"])
        assert rc == 2


    def test_unreadable_input_exits_one(tmp_path):
        rc = cli.main(["ingest", "--input", str(tmp_path / "nope.ndjson"),
                       "--out", str(tmp_path / "out.ndjson")])
        assert rc == 1
'''


def build(dest: Path, variant: str = "clean") -> None:
    """Materialise the ``metrics_pipeline`` fixture at ``dest``."""
    if variant not in VARIANTS:
        raise ValueError(f"unknown variant {variant!r}; expected one of {VARIANTS}")
    wipe(dest)

    files: dict[str, str] = {
        "pyproject.toml": PYPROJECT,
        "README.md": README,
        "conftest.py": pytest_ini(),
        "docs/normalize_spec.md": DOCS_NORMALIZE,
        "docs/rollup_spec.md": DOCS_ROLLUP,
        "docs/cli_spec.md": DOCS_CLI,
        "metrics/__init__.py": '"""metrics-pipeline 0.7.3."""\n__version__ = "0.7.3"\n',
        "metrics/__main__.py": "from .cli import main\n\nraise SystemExit(main())\n",
        "metrics/config.py": CONFIG_PY,
        "metrics/normalize.py": NORMALIZE_HEAD + (
            NORMALIZE_STUB if variant == "normalize_stub" else NORMALIZE_IMPL
        ),
        "metrics/registry.py": _registry(buggy=variant == "registry_bug"),
        "metrics/ingest.py": INGEST_PY,
        "metrics/cli.py": CLI_STUB if variant == "cli_stub" else CLI_FULL,
        "metrics/sinks/__init__.py": SINKS_INIT,
        "metrics/sinks/base.py": SINK_BASE,
        "metrics/sinks/jsonl_sink.py": SINK_JSONL,
        "metrics/sinks/rollup.py": _sink_rollup(with_p95=False),
        "metrics/legacy/__init__.py": LEGACY_INIT,
        "metrics/legacy/old_ingest.py": LEGACY_OLD_INGEST,
        "tests/test_normalize.py": TEST_NORMALIZE,
        "tests/test_rollup.py": TEST_ROLLUP,
        "tests/test_ingest.py": TEST_INGEST,
    }
    if variant == "p95_feature":
        files["tests/test_rollup_p95.py"] = TEST_ROLLUP_P95
    if variant == "cli_stub":
        files["tests/test_cli.py"] = TEST_CLI

    write_tree(dest, files)
