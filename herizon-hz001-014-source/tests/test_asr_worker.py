"""ASR worker request contract: bounds, no disk, fail-closed."""
from __future__ import annotations

import base64

from li.voice.asr import AsrResult
from li.voice.asr_worker import handle_request


class _FakeAsr:
    def __init__(self) -> None:
        self.received: bytes | None = None

    def transcribe(self, pcm16le: bytes, *, sample_rate_hz: int = 16000, language: str | None = "en") -> AsrResult:
        self.received = pcm16le
        assert sample_rate_hz == 16000
        return AsrResult(text=" hello thomas ", language=language, duration_s=0.4)


def test_transcribe_returns_stripped_text_without_keeping_a_path():
    pcm = b"\x00\x01" * 2000
    fake = _FakeAsr()
    result = handle_request(
        {
            "op": "transcribe",
            "pcm16le_b64": base64.b64encode(pcm).decode("ascii"),
            "sample_rate_hz": 16000,
        },
        asr=fake,
    )
    assert result["ok"] is True
    assert result["text"] == "hello thomas"
    assert fake.received == pcm
    assert "path" not in result


def test_rejects_wrong_rate_and_oversized_payload():
    tiny = handle_request(
        {"op": "transcribe", "pcm16le_b64": base64.b64encode(b"\x00\x00").decode("ascii"), "sample_rate_hz": 16000},
        asr=_FakeAsr(),
    )
    assert tiny["ok"] is False
    wrong = handle_request(
        {"op": "transcribe", "pcm16le_b64": base64.b64encode(b"\x00\x01" * 2000).decode("ascii"), "sample_rate_hz": 44100},
        asr=_FakeAsr(),
    )
    assert wrong["ok"] is False
    huge = handle_request(
        {"op": "transcribe", "pcm16le_b64": "A" * (16000 * 2 * 20 * 2 + 10), "sample_rate_hz": 16000},
        asr=_FakeAsr(),
    )
    assert huge["ok"] is False


def test_unknown_op_fails_closed():
    result = handle_request({"op": "cloud"}, asr=_FakeAsr())
    assert result["ok"] is False
