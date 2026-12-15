"""Typed voice IPC identity records and late-chunk discard by ID.

Conversation, turn, generation, utterance, and audio sequence IDs stay
independent so interrupted-turn audio cannot leak into the next request.
Raw PCM is held only in-memory on AudioChunk and is omitted from public dicts.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import NewType


ConversationId = NewType("ConversationId", str)
TurnId = NewType("TurnId", str)
GenerationId = NewType("GenerationId", str)
UtteranceId = NewType("UtteranceId", str)
AudioSequenceId = NewType("AudioSequenceId", int)


@dataclass(frozen=True)
class VoiceIds:
    """Stable correlation bundle for one spoken/listened unit of work."""

    conversation_id: ConversationId
    turn_id: TurnId
    generation_id: GenerationId
    utterance_id: UtteranceId
    audio_sequence: AudioSequenceId


@dataclass(frozen=True)
class AudioChunk:
    """Bounded in-memory audio frame. Not persisted; no filesystem path."""

    ids: VoiceIds
    sequence: int
    pcm16le: bytes
    sample_rate_hz: int

    def to_public_dict(self) -> dict[str, object]:
        """Metadata only — never include PCM or recording paths."""
        return {
            "conversation_id": str(self.ids.conversation_id),
            "turn_id": str(self.ids.turn_id),
            "generation_id": str(self.ids.generation_id),
            "utterance_id": str(self.ids.utterance_id),
            "audio_sequence": int(self.ids.audio_sequence),
            "sequence": int(self.sequence),
            "sample_rate_hz": int(self.sample_rate_hz),
            "byte_length": len(self.pcm16le),
        }


class TurnGate:
    """Accept chunks only for the active turn/generation/utterance triple.

    After ``interrupt_turn``, any later chunks carrying that turn_id are
    discarded even if a new turn has not started yet.
    """

    def __init__(self) -> None:
        self._active: VoiceIds | None = None
        self._interrupted: set[str] = set()
        self._discarded = 0

    @property
    def discarded_count(self) -> int:
        return self._discarded

    @property
    def interrupted_turn_ids(self) -> frozenset[str]:
        return frozenset(self._interrupted)

    @property
    def active(self) -> VoiceIds | None:
        return self._active

    def begin_turn(self, ids: VoiceIds) -> None:
        self._active = ids

    def interrupt_turn(self, turn_id: TurnId | str) -> None:
        tid = str(turn_id)
        self._interrupted.add(tid)
        if self._active is not None and str(self._active.turn_id) == tid:
            self._active = None

    def accept(self, chunk: AudioChunk) -> bool:
        """Return True if chunk matches the active IDs; else discard and count."""
        ids = chunk.ids
        tid = str(ids.turn_id)
        if tid in self._interrupted:
            self._discarded += 1
            return False
        active = self._active
        if active is None:
            self._discarded += 1
            return False
        if str(ids.turn_id) != str(active.turn_id):
            self._discarded += 1
            return False
        if str(ids.generation_id) != str(active.generation_id):
            self._discarded += 1
            return False
        if str(ids.utterance_id) != str(active.utterance_id):
            self._discarded += 1
            return False
        if str(ids.conversation_id) != str(active.conversation_id):
            self._discarded += 1
            return False
        return True
