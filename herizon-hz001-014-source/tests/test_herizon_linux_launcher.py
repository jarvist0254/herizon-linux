from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.name == "nt", reason="launcher runs inside Linux/WSL")
def test_launcher_check_loads_modules_from_its_own_source_tree() -> None:
    """A copied launcher must not silently run an older sibling worktree."""

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "start_herizon_linux.sh"), "--check"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert Path(payload["source_root"]).resolve() == ROOT
    assert payload["status"] == "PASS"
    assert tuple(int(part) for part in payload["python"].split(".")[:2]) >= (3, 12)
    assert payload["modules"] == [
        "li.capabilities.broker",
        "li.cli",
        "li.task_coordinator",
    ]
