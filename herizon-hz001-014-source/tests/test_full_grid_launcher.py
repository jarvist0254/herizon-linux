"""The full-grid launcher must not wait forever on a historical process id."""
from __future__ import annotations

import re
from pathlib import Path


def test_full_grid_uses_the_live_runner_guard_not_a_stale_pid():
    source = (Path(__file__).resolve().parents[1] / "scripts" / "full_grid.sh").read_text()

    assert "live()" in source
    assert not re.search(r"while\s+kill\s+-0\s+\d+", source)
