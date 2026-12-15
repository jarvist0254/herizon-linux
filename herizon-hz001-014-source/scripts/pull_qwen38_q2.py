#!/usr/bin/env python3
"""Pull the explicitly approved Qwen 3.8 Q2 quantization through local Ollama."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from li.power import _api

TAG = "hf.co/mradermacher/Qwen3.8-27B-GGUF:Qwen3.8-27B.Q2_K"

if __name__ == "__main__":
    print(_api("/api/pull", {"name": TAG, "stream": False}, timeout=7200))
