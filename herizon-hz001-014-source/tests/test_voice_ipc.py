"""Unit tests for voice IPC identity records and late-chunk discard."""
from __future__ import annotations

import pytest


def test_identity_records_are_typed_and_immutable():
    from li.voice.ipc import (
        AudioChunk,
        AudioSequenceId,
        ConversationId,
        GenerationId,
        TurnId,
        UtteranceId,
        VoiceIds,
    )

    ids = VoiceIds(
        conversation_id=ConversationId("conv-1"),
        turn_id=TurnId("turn-1"),
        generation_id=GenerationId("gen-1"),
        utterance_id=UtteranceId("utt-1"),
        audio_sequence=AudioSequenceId(0),
    )
    assert ids.conversation_id == "conv-1"
    assert ids.turn_id == "turn-1"
    assert ids.generation_id == "gen-1"
    assert ids.utterance_id == "utt-1"
    assert ids.audio_sequence == 0
    with pytest.raises(Exception):
        ids.turn_id = TurnId("x")  # type: ignore[misc]

    chunk = AudioChunk(ids=ids, sequence=0, pcm16le=b"\x00\x01", sample_rate_hz=16000)
    assert chunk.ids.utterance_id == "utt-1"
    assert chunk.pcm16le == b"\x00\x01"


def test_turn_gate_accepts_active_turn_chunks():
    from li.voice.ipc import (
        AudioChunk,
        AudioSequenceId,
        ConversationId,
        GenerationId,
        TurnGate,
        TurnId,
        UtteranceId,
        VoiceIds,
    )

    gate = TurnGate()
    active = VoiceIds(
        conversation_id=ConversationId("c"),
        turn_id=TurnId("t1"),
        generation_id=GenerationId("g1"),
        utterance_id=UtteranceId("u1"),
        audio_sequence=AudioSequenceId(0),
    )
    gate.begin_turn(active)
    chunk = AudioChunk(
        ids=active, sequence=0, pcm16le=b"\x00\x00", sample_rate_hz=16000
    )
    assert gate.accept(chunk) is True
    assert gate.discarded_count == 0


def test_turn_gate_discards_late_chunks_from_interrupted_turn():
    from li.voice.ipc import (
        AudioChunk,
        AudioSequenceId,
        ConversationId,
        GenerationId,
        TurnGate,
        TurnId,
        UtteranceId,
        VoiceIds,
    )

    gate = TurnGate()
    old = VoiceIds(
        conversation_id=ConversationId("c"),
        turn_id=TurnId("t-old"),
        generation_id=GenerationId("g-old"),
        utterance_id=UtteranceId("u-old"),
        audio_sequence=AudioSequenceId(3),
    )
    new = VoiceIds(
        conversation_id=ConversationId("c"),
        turn_id=TurnId("t-new"),
        generation_id=GenerationId("g-new"),
        utterance_id=UtteranceId("u-new"),
        audio_sequence=AudioSequenceId(0),
    )
    gate.begin_turn(old)
    gate.interrupt_turn(old.turn_id)
    gate.begin_turn(new)

    late = AudioChunk(
        ids=old, sequence=4, pcm16le=b"\xff\xff", sample_rate_hz=16000
    )
    current = AudioChunk(
        ids=new, sequence=0, pcm16le=b"\x01\x00", sample_rate_hz=16000
    )
    assert gate.accept(late) is False
    assert gate.accept(current) is True
    assert gate.discarded_count >= 1
    assert old.turn_id in gate.interrupted_turn_ids


def test_turn_gate_discards_wrong_generation_and_utterance():
    from li.voice.ipc import (
        AudioChunk,
        AudioSequenceId,
        ConversationId,
        GenerationId,
        TurnGate,
        TurnId,
        UtteranceId,
        VoiceIds,
    )

    gate = TurnGate()
    active = VoiceIds(
        conversation_id=ConversationId("c"),
        turn_id=TurnId("t1"),
        generation_id=GenerationId("g1"),
        utterance_id=UtteranceId("u1"),
        audio_sequence=AudioSequenceId(0),
    )
    gate.begin_turn(active)

    wrong_gen = VoiceIds(
        conversation_id=ConversationId("c"),
        turn_id=TurnId("t1"),
        generation_id=GenerationId("g-stale"),
        utterance_id=UtteranceId("u1"),
        audio_sequence=AudioSequenceId(1),
    )
    wrong_utt = VoiceIds(
        conversation_id=ConversationId("c"),
        turn_id=TurnId("t1"),
        generation_id=GenerationId("g1"),
        utterance_id=UtteranceId("u-stale"),
        audio_sequence=AudioSequenceId(1),
    )
    assert gate.accept(
        AudioChunk(ids=wrong_gen, sequence=1, pcm16le=b"\x00", sample_rate_hz=16000)
    ) is False
    assert gate.accept(
        AudioChunk(ids=wrong_utt, sequence=1, pcm16le=b"\x00", sample_rate_hz=16000)
    ) is False


def test_audio_chunk_does_not_persist_path_or_secret_fields_by_default():
    from li.voice.ipc import (
        AudioChunk,
        AudioSequenceId,
        ConversationId,
        GenerationId,
        TurnId,
        UtteranceId,
        VoiceIds,
    )

    ids = VoiceIds(
        conversation_id=ConversationId("c"),
        turn_id=TurnId("t"),
        generation_id=GenerationId("g"),
        utterance_id=UtteranceId("u"),
        audio_sequence=AudioSequenceId(0),
    )
    chunk = AudioChunk(ids=ids, sequence=0, pcm16le=b"abc", sample_rate_hz=16000)
    dumped = chunk.to_public_dict()
    assert "pcm16le" not in dumped
    assert "samples" not in dumped
    assert "path" not in dumped
    assert dumped["utterance_id"] == "u"
    assert dumped["sequence"] == 0
