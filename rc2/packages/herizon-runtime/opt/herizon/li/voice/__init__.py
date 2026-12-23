"""Local two-way speech foundation for JARVIS (CPU-first, no default cloud).

Modules:
- devices: Windows capture/render endpoint enumeration
- session: voice interaction state machine and barge-in
- asr: faster-whisper CPU int8 wrapper (fail-closed)
- tts: Kokoro-82M CPU wrapper (fail-closed)
- ipc: typed turn/utterance IDs and late-chunk discard
"""
from __future__ import annotations

from li.voice.asr import AsrNotReady, AsrProbeResult, FasterWhisperAsr, probe_asr
from li.voice.devices import (
    AudioDevice,
    DeviceEnumerationError,
    DeviceKind,
    default_capture,
    default_render,
    enumerate_devices,
)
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
from li.voice.session import (
    InvalidVoiceTransition,
    VoiceSession,
    VoiceState,
)
from li.voice.tts import KokoroTts, TtsNotReady, TtsProbeResult, probe_tts

__all__ = [
    "AsrNotReady",
    "AsrProbeResult",
    "AudioChunk",
    "AudioDevice",
    "AudioSequenceId",
    "ConversationId",
    "DeviceEnumerationError",
    "DeviceKind",
    "FasterWhisperAsr",
    "GenerationId",
    "InvalidVoiceTransition",
    "KokoroTts",
    "TtsNotReady",
    "TtsProbeResult",
    "TurnGate",
    "TurnId",
    "UtteranceId",
    "VoiceIds",
    "VoiceSession",
    "VoiceState",
    "default_capture",
    "default_render",
    "enumerate_devices",
    "probe_asr",
    "probe_tts",
]
