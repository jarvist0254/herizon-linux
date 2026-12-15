"""Unit tests for voice session state machine and barge-in semantics."""
from __future__ import annotations

import pytest


def test_session_states_cover_required_set():
    from li.voice.session import VoiceState

    required = {
        "starting",
        "idle",
        "listening",
        "transcribing",
        "reasoning",
        "speaking",
        "muted",
        "offline",
        "interrupted",
        "failed",
    }
    names = {s.value for s in VoiceState}
    assert required.issubset(names)


def test_session_starts_in_starting_then_idle():
    from li.voice.session import VoiceSession, VoiceState

    session = VoiceSession()
    assert session.state == VoiceState.STARTING
    session.mark_ready()
    assert session.state == VoiceState.IDLE


def test_listen_transcribe_reason_speak_cycle():
    from li.voice.session import VoiceSession, VoiceState

    session = VoiceSession()
    session.mark_ready()
    session.start_listening()
    assert session.state == VoiceState.LISTENING
    session.start_transcribing()
    assert session.state == VoiceState.TRANSCRIBING
    session.start_reasoning()
    assert session.state == VoiceState.REASONING
    session.start_speaking(utterance_id="utt-1")
    assert session.state == VoiceState.SPEAKING
    assert session.active_utterance_id == "utt-1"
    session.finish_speaking()
    assert session.state == VoiceState.IDLE
    assert session.active_utterance_id is None


def test_mute_and_unmute():
    from li.voice.session import VoiceSession, VoiceState

    session = VoiceSession()
    session.mark_ready()
    session.mute()
    assert session.state == VoiceState.MUTED
    assert session.is_muted is True
    session.unmute()
    assert session.state == VoiceState.IDLE
    assert session.is_muted is False


def test_offline_and_recover():
    from li.voice.session import VoiceSession, VoiceState

    session = VoiceSession()
    session.mark_ready()
    session.go_offline(reason="speech assets unavailable")
    assert session.state == VoiceState.OFFLINE
    assert "unavailable" in (session.failure_reason or "")
    session.mark_ready()
    assert session.state == VoiceState.IDLE


def test_failed_state_records_reason():
    from li.voice.session import VoiceSession, VoiceState

    session = VoiceSession()
    session.mark_ready()
    session.fail("device enumeration failed")
    assert session.state == VoiceState.FAILED
    assert "enumeration" in (session.failure_reason or "")


def test_interrupt_speech_stops_playback_without_cancelling_factory_task():
    from li.voice.session import VoiceSession, VoiceState

    cancelled_tasks: list[str] = []
    stopped_playback: list[str] = []

    session = VoiceSession(
        on_stop_playback=lambda uid: stopped_playback.append(uid or ""),
        on_cancel_task=lambda tid: cancelled_tasks.append(tid or ""),
    )
    session.mark_ready()
    session.bind_factory_task("factory-task-9")
    session.start_speaking(utterance_id="utt-speak")
    assert session.state == VoiceState.SPEAKING

    session.interrupt_speech()
    assert session.state == VoiceState.INTERRUPTED
    assert stopped_playback == ["utt-speak"]
    assert cancelled_tasks == []
    assert session.bound_factory_task_id == "factory-task-9"
    assert session.playback_active is False


def test_stop_talking_distinct_from_cancel_task():
    from li.voice.session import VoiceSession, VoiceState

    cancelled_tasks: list[str] = []
    stopped_playback: list[str] = []

    session = VoiceSession(
        on_stop_playback=lambda uid: stopped_playback.append(uid or ""),
        on_cancel_task=lambda tid: cancelled_tasks.append(tid or ""),
    )
    session.mark_ready()
    session.bind_factory_task("ft-42")
    session.start_speaking(utterance_id="utt-a")

    session.stop_talking()
    assert session.state in (VoiceState.INTERRUPTED, VoiceState.IDLE)
    assert stopped_playback == ["utt-a"]
    assert cancelled_tasks == []
    assert session.bound_factory_task_id == "ft-42"

    # Explicit cancel is a separate operator action.
    session.cancel_task()
    assert cancelled_tasks == ["ft-42"]
    assert session.bound_factory_task_id is None


def test_cancel_task_does_not_require_speaking():
    from li.voice.session import VoiceSession

    cancelled: list[str] = []
    session = VoiceSession(on_cancel_task=lambda tid: cancelled.append(tid or ""))
    session.mark_ready()
    session.bind_factory_task("ft-1")
    session.start_reasoning()
    session.cancel_task()
    assert cancelled == ["ft-1"]


def test_illegal_transition_from_starting_to_speaking_fails_closed():
    from li.voice.session import InvalidVoiceTransition, VoiceSession

    session = VoiceSession()
    assert session.state.value == "starting"
    with pytest.raises(InvalidVoiceTransition):
        session.start_speaking(utterance_id="too-early")


def test_barge_in_allows_listening_after_interrupt():
    from li.voice.session import VoiceSession, VoiceState

    session = VoiceSession()
    session.mark_ready()
    session.start_speaking(utterance_id="u1")
    session.interrupt_speech()
    assert session.state == VoiceState.INTERRUPTED
    session.start_listening()
    assert session.state == VoiceState.LISTENING


def test_asr_probe_not_checked_when_missing(monkeypatch):
    """ASR wrapper must not pretend success when package/weights are absent."""
    from li.voice import asr as asr_mod

    monkeypatch.setattr(asr_mod, "_probe_faster_whisper", lambda: None)
    result = asr_mod.probe_asr()
    assert result.status == "NOT_CHECKED"
    assert result.reason
    assert "faster-whisper" in result.reason.lower() or "install" in result.reason.lower()


def test_tts_probe_not_checked_when_missing(monkeypatch):
    from li.voice import tts as tts_mod

    monkeypatch.setattr(tts_mod, "_probe_kokoro", lambda: None)
    result = tts_mod.probe_tts()
    assert result.status == "NOT_CHECKED"
    assert result.reason
    assert "kokoro" in result.reason.lower() or "install" in result.reason.lower()


def test_asr_transcribe_fails_closed_without_backend(monkeypatch):
    from li.voice import asr as asr_mod
    from li.voice.asr import AsrNotReady

    monkeypatch.setattr(
        asr_mod,
        "probe_asr",
        lambda model_dir=None: asr_mod.AsrProbeResult(
            status="NOT_CHECKED",
            reason="faster-whisper not installed",
            model_id=asr_mod.CANDIDATE_MODEL_ID,
            device="cpu",
            compute_type="int8",
        ),
    )
    engine = asr_mod.FasterWhisperAsr()
    with pytest.raises(AsrNotReady, match="NOT_CHECKED|not installed|not ready"):
        engine.transcribe(b"\x00\x00", sample_rate_hz=16000)


def test_tts_synthesize_fails_closed_without_backend(monkeypatch):
    from li.voice import tts as tts_mod
    from li.voice.tts import TtsNotReady

    monkeypatch.setattr(
        tts_mod,
        "probe_tts",
        lambda model_dir=None: tts_mod.TtsProbeResult(
            status="NOT_CHECKED",
            reason="kokoro not installed",
            model_id=tts_mod.CANDIDATE_MODEL_ID,
            device="cpu",
        ),
    )
    engine = tts_mod.KokoroTts()
    with pytest.raises(TtsNotReady, match="NOT_CHECKED|not installed|not ready"):
        engine.synthesize("hello")
