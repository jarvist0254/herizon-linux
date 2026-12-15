#!/usr/bin/env python3
"""Pull the tournament model slate over Ollama's HTTP API.

HTTP rather than the CLI on purpose: the Windows ollama.exe does not inherit WSL
environment variables without WSLENV gymnastics, so the CLI would silently write
to C:\\Users\\user\\.ollama instead of the D: model store.  The daemon already
has the right OLLAMA_MODELS; talking to it directly cannot get that wrong.

Ordered by tournament priority so an interrupted pull still leaves a runnable set.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from farm import config  # noqa: E402

PRIORITY = [
    "coder-7b",      # the anchor 7B -- everything depends on this one
    "qwen3-4b",      # 4B slot A (Qwen lineage, thinking toggle, native tools)
    "coder-3b",      # 3B worker
    "llama-3b",      # 3B slot B -- DIFFERENT lineage: error diversity, not a clone
    "gemma-4b",      # 4B slot C -- third lineage (Google)
    "router-1.7b",
    "router-0.6b",
    "qwen3-8b",
    "coder-14b",     # single-large baseline
    "moe-30b-a3b",   # sparse arm, biggest download, goes last
]


def _post(path: str, payload: dict, timeout: int = 7200):
    req = urllib.request.Request(
        f"http://{config.OLLAMA_HOST}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    return urllib.request.urlopen(req, timeout=timeout)


def have() -> set[str]:
    with urllib.request.urlopen(f"http://{config.OLLAMA_HOST}/api/tags", timeout=15) as r:
        return {m["name"] for m in json.loads(r.read()).get("models", [])}


def pull(tag: str) -> tuple[bool, str]:
    t0 = time.time()
    last = ""
    try:
        with _post("/api/pull", {"model": tag, "stream": True}) as resp:
            for raw in resp:
                if not raw.strip():
                    continue
                msg = json.loads(raw)
                if "error" in msg:
                    return False, msg["error"]
                st = msg.get("status", "")
                if st != last and not st.startswith("pulling ") or st == "success":
                    print(f"  [{tag}] {st}", flush=True)
                    last = st
                if st == "success":
                    return True, f"{time.time() - t0:.0f}s"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
    return False, "stream ended without success"


def main(keys: list[str]) -> int:
    keys = keys or PRIORITY
    present = have()
    report: dict[str, str] = {}
    for k in keys:
        spec = config.MODELS[k]
        if spec.tag in present or f"{spec.tag}:latest" in present:
            print(f"[have] {k:14s} {spec.tag}", flush=True)
            report[k] = "present"
            continue
        print(f"[pull] {k:14s} {spec.tag}", flush=True)
        ok, info = pull(spec.tag)
        report[k] = f"ok {info}" if ok else f"FAIL {info}"
        print(f"[{'ok  ' if ok else 'FAIL'}] {k:14s} {info}", flush=True)
    out = config.RESULTS_DIR / "pull_report.json"
    out.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0 if all(v.startswith(("ok", "present")) for v in report.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
