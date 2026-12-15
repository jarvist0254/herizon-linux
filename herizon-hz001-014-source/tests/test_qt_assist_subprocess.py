from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

PRODUCT_ROOT = Path(__file__).resolve().parents[1]
TEST_DIR = Path(__file__).resolve().parent
HELPER = TEST_DIR / "_run_qt_assist_case.py"


def _run(action: str, payload: bytes) -> subprocess.CompletedProcess[bytes]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PRODUCT_ROOT)
    env["QT_QPA_PLATFORM"] = "offscreen"
    return subprocess.run(
        [sys.executable, str(HELPER), action],
        input=payload,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        timeout=15,
        check=False,
    )


def test_readline_creates_qapplication_before_real_qt_chooser():
    result = _run("readline", b"moun")
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert b"REAL_QDIALOG_READY" in result.stdout
    assert b"HELPER_RETURN=2" in result.stdout
    assert b"cancelled" in result.stdout
    assert b"Must construct a QApplication" not in result.stderr


def test_suggest_creates_qapplication_before_real_qt_chooser():
    result = _run("suggest", b"moun\n")
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert b"REAL_QDIALOG_READY" in result.stdout
    assert b"HELPER_RETURN=2" in result.stdout
    assert b"Suggestion cancelled" in result.stdout
    assert b"Must construct a QApplication" not in result.stderr
