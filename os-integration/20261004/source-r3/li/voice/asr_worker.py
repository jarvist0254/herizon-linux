"""Stdin/stdout JSON-lines worker for in-memory faster-whisper transcription.

Never writes microphone recordings. PCM stays in process memory for one
request, then is discarded. Stderr is for diagnostics only; stdout is JSON.
"""
from __future__ import annotations

import base64
import json
import sys
from typing import Any, Callable

from li.voice.asr import AsrNotReady, FasterWhisperAsr, probe_asr

MAX_PCM_BYTES = 16000 * 2 * 20  # 20 seconds of 16 kHz s16le
ALLOWED_RATES = {16000}


def handle_request(
    payload: dict[str, Any],
    *,
    asr: FasterWhisperAsr | None = None,
    asr_factory: Callable[[], FasterWhisperAsr] | None = None,
) -> dict[str, Any]:
    """Pure request handler. Tests inject ``asr`` / ``asr_factory``."""
    op = payload.get("op")
    if op == "probe":
        probe = probe_asr()
        return {
            "ok": probe.status == "OK",
            "reason": probe.reason,
            "status": probe.status,
            "model_id": probe.model_id,
            "device": probe.device,
        }
    if op != "transcribe":
        return {"ok": False, "error": f"Unsupported voice operation: {op!r}"}

    rate = payload.get("sample_rate_hz")
    if rate not in ALLOWED_RATES:
        return {"ok": False, "error": "sample_rate_hz must be 16000"}
    raw_b64 = payload.get("pcm16le_b64")
    if not isinstance(raw_b64, str) or not raw_b64:
        return {"ok": False, "error": "pcm16le_b64 is required"}
    if len(raw_b64) > MAX_PCM_BYTES * 2:
        return {"ok": False, "error": "Audio payload exceeds the 20-second bound"}
    try:
        pcm = base64.b64decode(raw_b64, validate=True)
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "pcm16le_b64 is not valid base64"}
    if len(pcm) < 3200:  # 100 ms
        return {"ok": False, "error": "Audio payload is too short to transcribe"}
    if len(pcm) > MAX_PCM_BYTES:
        return {"ok": False, "error": "Audio payload exceeds the 20-second bound"}
    if len(pcm) % 2:
        return {"ok": False, "error": "PCM payload is not 16-bit aligned"}

    engine = asr
    if engine is None:
        factory = asr_factory or FasterWhisperAsr
        engine = factory()
    try:
        result = engine.transcribe(pcm, sample_rate_hz=int(rate), language="en")
    except AsrNotReady as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"Transcription failed: {exc}"}
    text = (result.text or "").strip()
    return {
        "ok": True,
        "text": text,
        "language": result.language,
        "duration_s": result.duration_s,
    }


def main() -> int:
    engine = FasterWhisperAsr()
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            sys.stdout.write(json.dumps({"ok": False, "error": "Invalid JSON request"}) + "\n")
            sys.stdout.flush()
            continue
        if not isinstance(payload, dict):
            sys.stdout.write(json.dumps({"ok": False, "error": "Request must be a JSON object"}) + "\n")
            sys.stdout.flush()
            continue
        if payload.get("op") == "shutdown":
            sys.stdout.write(json.dumps({"ok": True, "reason": "shutdown"}) + "\n")
            sys.stdout.flush()
            return 0
        response = handle_request(payload, asr=engine)
        sys.stdout.write(json.dumps(response) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
