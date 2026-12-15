import json
import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WATCHER = ROOT / "scripts" / "watch_finalize_qwen27b_head_to_head.sh"


def _row(arm: str, *, exact: bool) -> dict:
    return {
        "arm": arm,
        "success": exact,
        "partial": 1.0 if exact else 0.5,
        "ctx_outcome": "OK" if exact else "CTX_OVERFLOW",
        "wall_s": 10.0,
        "vram_peak_mib": 11000,
    }


def _to_wsl(p: Path) -> str:
    if os.name == "nt":
        s = p.resolve().as_posix()
        if len(s) >= 2 and s[1] == ":":
            return f"/mnt/{s[0].lower()}{s[2:]}"
    return str(p)


def test_watcher_finalizes_a_complete_matched_result_without_polling(tmp_path):
    input_path = tmp_path / "matched.jsonl"
    output_path = tmp_path / "selection.json"
    rows = [
        *[_row("current::qwen36-q3-16k", exact=True) for _ in range(30)],
        *[_row("current::qwen38-q2-16k", exact=False) for _ in range(30)],
    ]
    input_path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    environment = os.environ | {
        "QWEN27B_HEAD_TO_HEAD_INPUT": _to_wsl(input_path),
        "QWEN27B_HEAD_TO_HEAD_OUTPUT": _to_wsl(output_path),
        "QWEN27B_HEAD_TO_HEAD_POLL_SECONDS": "0",
    }

    if os.name == "nt":
        cmd = [
            "bash",
            "-c",
            f"QWEN27B_HEAD_TO_HEAD_INPUT='{_to_wsl(input_path)}' "
            f"QWEN27B_HEAD_TO_HEAD_OUTPUT='{_to_wsl(output_path)}' "
            f"QWEN27B_HEAD_TO_HEAD_POLL_SECONDS=0 "
            f"bash '{_to_wsl(WATCHER)}'",
        ]
    else:
        cmd = ["bash", str(WATCHER)]

    completed = subprocess.run(
        cmd, cwd=ROOT, env=environment, text=True,
        capture_output=True, check=False,
    )

    assert completed.returncode == 0, completed.stderr
    selection = json.loads(output_path.read_text(encoding="utf-8"))
    assert selection["winner"]["arm"] == "current::qwen36-q3-16k"
