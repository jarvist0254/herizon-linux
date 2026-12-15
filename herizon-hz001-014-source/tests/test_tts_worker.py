from li.voice.tts_worker import handle_request


def test_speak_uses_injected_synth_and_play_without_disk():
    played: list[bytes] = []

    def synth(text: str, _voice: object, length_scale: float) -> tuple[bytes, int]:
        assert text == "Hello there."
        assert 0.65 <= length_scale <= 1.1
        return (b"\x00\x01" * 800, 22050)

    result = handle_request(
        {"op": "speak", "text": "  Hello there.  "},
        voice=object(),
        play=played.append,
        synthesizer=synth,
    )
    assert result["ok"] is True
    assert result["engine"] == "piper"
    assert played and played[0].startswith(b"RIFF")


def test_speak_rejects_empty_and_huge_text():
    assert handle_request({"op": "speak", "text": "   "}, voice=object())["ok"] is False
    assert handle_request({"op": "speak", "text": "x" * 2001}, voice=object())["ok"] is False
