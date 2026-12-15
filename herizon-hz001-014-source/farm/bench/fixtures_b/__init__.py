"""Generated fixture workspaces for benchmark suite B.

Fixtures are CODE, not committed trees: each builder wipes and rebuilds a
directory, so every arm starts from byte-identical state and nothing in the
repository can drift out from under a measurement.  `farm.bench.tasks_b`
registers them in `FIXTURES_B` and `make_fixture()` is the only caller.
"""
from __future__ import annotations

from . import ops_fx, refactor_fx, testing_fx

__all__ = ["ops_fx", "refactor_fx", "testing_fx"]
