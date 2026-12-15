"""Known-good reference solutions for the suite-A repair tasks.

**These are never written into a workspace.**  They exist so the grader itself
can be proved: a grader nobody has watched return ``True`` is not a grader.
``tests/test_tasks_a.py`` applies each one to a materialised fixture and asserts
the task grades ``success=True``, then asserts a no-op answer grades False.

``ALT_SOLUTIONS`` holds a *different* valid fix for the same defect, so the test
can also show the grader accepts a solution it did not generate.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import chronofeed, feedstore, metrics_pipeline, orderbook_svc
from .common import write_tree


def _put(root: Path, rel: str, body: str) -> None:
    write_tree(Path(root), {rel: body})


SOLUTIONS: dict[str, Callable[[Path], None]] = {
    "c-01-implement-to-spec": lambda r: _put(
        r, "metrics/normalize.py",
        metrics_pipeline.NORMALIZE_HEAD + metrics_pipeline.NORMALIZE_IMPL),
    "c-02-feature-behind-tests": lambda r: _put(
        r, "metrics/sinks/rollup.py", metrics_pipeline._sink_rollup(with_p95=True)),
    "c-03-api-integration": lambda r: _put(
        r, "feedstore/adapters/lunaris.py", feedstore.ADAPTER_LUNARIS_DONE),
    "c-04-finish-partial-module": lambda r: _put(
        r, "orderbook/ledger.py", orderbook_svc._ledger(stub=False)),
    "c-05-cli-entry-point": lambda r: _put(
        r, "metrics/cli.py", metrics_pipeline.CLI_FULL),
    "d-01-diagnose-traceback": lambda r: _put(
        r, "metrics/registry.py", metrics_pipeline._registry(buggy=False)),
    "d-02-find-the-regression": lambda r: _put(
        r, "feedstore/snapshots/store.py", feedstore._snapshots_store(buggy=False)),
    "d-03-config-env-failure": lambda r: _put(
        r, "orderbook/env.py", orderbook_svc._env_py(buggy=False)),
    "d-04-race-ordering-bug": lambda r: _put(
        r, "orderbook/sequence.py", orderbook_svc._sequence(buggy=False)),
    "d-05-dependency-upgrade-launch": lambda r: _put(
        r, "pulsed/clock.py", chronofeed._clock(legacy=False)),
}

#: The files each reference solution touches -- must equal Task.reference_files,
#: which the test asserts, so a task cannot silently declare the wrong file.
SOLUTION_FILES: dict[str, tuple[str, ...]] = {
    "c-01-implement-to-spec": ("metrics/normalize.py",),
    "c-02-feature-behind-tests": ("metrics/sinks/rollup.py",),
    "c-03-api-integration": ("feedstore/adapters/lunaris.py",),
    "c-04-finish-partial-module": ("orderbook/ledger.py",),
    "c-05-cli-entry-point": ("metrics/cli.py",),
    "d-01-diagnose-traceback": ("metrics/registry.py",),
    "d-02-find-the-regression": ("feedstore/snapshots/store.py",),
    "d-03-config-env-failure": ("orderbook/env.py",),
    "d-04-race-ordering-bug": ("orderbook/sequence.py",),
    "d-05-dependency-upgrade-launch": ("pulsed/clock.py",),
}

# A second, independently written fix for the dependency-upgrade task: migrate
# the caller with the vendored compat shim instead of rewriting the clock's
# datetime call.  Proves the grader scores BEHAVIOUR, not a byte match.
_ALT_CLOCK = '''
    """The service's clock seam, migrated to the chronolib 2.0 contract via the
    vendored compat shim."""
    from __future__ import annotations

    from datetime import datetime

    from chronolib.compat import ensure_aware


    class SystemClock:
        def now(self) -> datetime:
            return ensure_aware(datetime.now())


    class FrozenClock:
        """Test clock.  Hands back exactly what it was constructed with."""

        def __init__(self, moment: datetime) -> None:
            self.moment = moment

        def now(self) -> datetime:
            return self.moment
'''

ALT_SOLUTIONS: dict[str, Callable[[Path], None]] = {
    "d-05-dependency-upgrade-launch": lambda r: _put(r, "pulsed/clock.py", _ALT_CLOCK),
}

# Wrong-but-tempting fixes.  Each silences the loudest symptom and still leaves
# the suite red; the test asserts the grader is not fooled.
_EMIT_ANCHOR = "        def emit(self, record: dict) -> None:\n            self._fh.write("
_EMIT_GUARDED = ("        def emit(self, record: dict) -> None:\n"
                 "            if self.closed:\n"
                 "                return\n"
                 "            self._fh.write(")
assert _EMIT_ANCHOR in metrics_pipeline.SINK_JSONL, "jsonl emit anchor drifted"
_METRICS_JSONL_GUARD = metrics_pipeline.SINK_JSONL.replace(_EMIT_ANCHOR, _EMIT_GUARDED)

_SIM_GATE = "        if not env_flag(FLAG):\n            return False\n"
assert _SIM_GATE in orderbook_svc.VENUE_SIM, "sim feature-flag gate drifted"
_SIM_UNCONDITIONAL = orderbook_svc.VENUE_SIM.replace(_SIM_GATE, "")


WRONG_FIXES: dict[str, Callable[[Path], None]] = {
    # Guard the closed handle: the ValueError disappears, the pipeline is still
    # built twice, and test_ingest_builds_exactly_one_sink_per_name still fails.
    "d-01-diagnose-traceback": lambda r: _put(
        r, "metrics/sinks/jsonl_sink.py", _METRICS_JSONL_GUARD),
    # Register the sim venue unconditionally: bootstrap comes up, and the two
    # flag-off tests regress.
    "d-03-config-env-failure": lambda r: _put(
        r, "orderbook/venues/sim.py", _SIM_UNCONDITIONAL),
}
