"""Voice interaction state machine with barge-in and distinct cancel semantics.

``interrupt_speech`` / ``stop_talking`` stop playback only.
``cancel_task`` is a separate operator action that may cancel a bound Factory task.
Stopping audio never automatically terminates Factory work.
"""
from __future__ import annotations

from enum import Enum
from typing import Callable


class VoiceState(str, Enum):
    STARTING = "starting"
    IDLE = "idle"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    REASONING = "reasoning"
    SPEAKING = "speaking"
    MUTED = "muted"
    OFFLINE = "offline"
    INTERRUPTED = "interrupted"
    FAILED = "failed"


class InvalidVoiceTransition(RuntimeError):
    """Illegal state transition (fail closed)."""


StopPlaybackCb = Callable[[str | None], None]
CancelTaskCb = Callable[[str | None], None]


class VoiceSession:
    """Deterministic session controller for local two-way speech."""

    def __init__(
        self,
        *,
        on_stop_playback: StopPlaybackCb | None = None,
        on_cancel_task: CancelTaskCb | None = None,
    ) -> None:
        self._state = VoiceState.STARTING
        self._on_stop_playback = on_stop_playback
        self._on_cancel_task = on_cancel_task
        self._muted = False
        self._failure_reason: str | None = None
        self._active_utterance_id: str | None = None
        self._bound_factory_task_id: str | None = None
        self._playback_active = False

    # --- read-only properties -------------------------------------------------

    @property
    def state(self) -> VoiceState:
        return self._state

    @property
    def is_muted(self) -> bool:
        return self._muted

    @property
    def failure_reason(self) -> str | None:
        return self._failure_reason

    @property
    def active_utterance_id(self) -> str | None:
        return self._active_utterance_id

    @property
    def bound_factory_task_id(self) -> str | None:
        return self._bound_factory_task_id

    @property
    def playback_active(self) -> bool:
        return self._playback_active

    # --- transitions ----------------------------------------------------------

    def mark_ready(self) -> None:
        """Leave starting/offline/failed/interrupted into idle (or muted)."""
        if self._state not in (
            VoiceState.STARTING,
            VoiceState.OFFLINE,
            VoiceState.FAILED,
            VoiceState.INTERRUPTED,
            VoiceState.IDLE,
            VoiceState.MUTED,
        ):
            # Allow recovery from transient states after explicit ready.
            if self._state not in (
                VoiceState.LISTENING,
                VoiceState.TRANSCRIBING,
                VoiceState.REASONING,
                VoiceState.SPEAKING,
            ):
                raise InvalidVoiceTransition(
                    f"cannot mark_ready from {self._state.value}"
                )
        self._failure_reason = None
        if self._muted:
            self._state = VoiceState.MUTED
        else:
            self._state = VoiceState.IDLE
        self._active_utterance_id = None
        self._playback_active = False

    def start_listening(self) -> None:
        self._require_not_muted_for_capture()
        self._require_in(
            VoiceState.IDLE,
            VoiceState.INTERRUPTED,
            VoiceState.REASONING,
            VoiceState.TRANSCRIBING,
            action="start_listening",
        )
        self._stop_playback_if_needed()
        self._state = VoiceState.LISTENING

    def start_transcribing(self) -> None:
        self._require_in(
            VoiceState.LISTENING,
            VoiceState.IDLE,
            action="start_transcribing",
        )
        self._state = VoiceState.TRANSCRIBING

    def start_reasoning(self) -> None:
        self._require_in(
            VoiceState.TRANSCRIBING,
            VoiceState.IDLE,
            VoiceState.LISTENING,
            action="start_reasoning",
        )
        self._state = VoiceState.REASONING

    def start_speaking(self, utterance_id: str) -> None:
        if not utterance_id:
            raise ValueError("utterance_id is required to start speaking")
        self._require_in(
            VoiceState.REASONING,
            VoiceState.IDLE,
            VoiceState.TRANSCRIBING,
            VoiceState.INTERRUPTED,
            action="start_speaking",
        )
        self._active_utterance_id = utterance_id
        self._playback_active = True
        self._state = VoiceState.SPEAKING

    def finish_speaking(self) -> None:
        self._require_in(VoiceState.SPEAKING, action="finish_speaking")
        self._playback_active = False
        self._active_utterance_id = None
        self._state = VoiceState.MUTED if self._muted else VoiceState.IDLE

    def mute(self) -> None:
        self._stop_playback_if_needed()
        self._muted = True
        self._state = VoiceState.MUTED

    def unmute(self) -> None:
        self._muted = False
        if self._state == VoiceState.MUTED:
            self._state = VoiceState.IDLE

    def go_offline(self, reason: str) -> None:
        self._stop_playback_if_needed()
        self._failure_reason = reason
        self._state = VoiceState.OFFLINE

    def fail(self, reason: str) -> None:
        self._stop_playback_if_needed()
        self._failure_reason = reason
        self._state = VoiceState.FAILED

    def bind_factory_task(self, task_id: str) -> None:
        if not task_id:
            raise ValueError("task_id is required")
        self._bound_factory_task_id = task_id

    def interrupt_speech(self) -> None:
        """Barge-in: stop playback only; do not cancel Factory task."""
        self._require_in(
            VoiceState.SPEAKING,
            VoiceState.REASONING,
            action="interrupt_speech",
        )
        self._stop_playback_if_needed()
        self._state = VoiceState.INTERRUPTED

    def stop_talking(self) -> None:
        """Operator 'stop talking' — same playback stop as barge-in, no task cancel."""
        if self._state == VoiceState.SPEAKING or self._playback_active:
            self._stop_playback_if_needed()
            self._state = VoiceState.INTERRUPTED
        elif self._state in (VoiceState.IDLE, VoiceState.INTERRUPTED, VoiceState.MUTED):
            return
        else:
            # Still only stops audio side effects; never cancels tasks.
            self._stop_playback_if_needed()
            if self._state not in (VoiceState.FAILED, VoiceState.OFFLINE):
                self._state = VoiceState.INTERRUPTED

    def cancel_task(self) -> None:
        """Explicit cancel of the bound Factory task — distinct from stop_talking."""
        task_id = self._bound_factory_task_id
        if self._on_cancel_task is not None and task_id is not None:
            self._on_cancel_task(task_id)
        self._bound_factory_task_id = None

    # --- internals ------------------------------------------------------------

    def _require_in(self, *allowed: VoiceState, action: str) -> None:
        if self._state not in allowed:
            names = ", ".join(s.value for s in allowed)
            raise InvalidVoiceTransition(
                f"cannot {action} from state {self._state.value} "
                f"(allowed: {names})"
            )

    def _require_not_muted_for_capture(self) -> None:
        if self._muted or self._state == VoiceState.MUTED:
            raise InvalidVoiceTransition("cannot start listening while muted")

    def _stop_playback_if_needed(self) -> None:
        uid = self._active_utterance_id
        was_active = self._playback_active or self._state == VoiceState.SPEAKING
        self._playback_active = False
        self._active_utterance_id = None
        if was_active and self._on_stop_playback is not None:
            self._on_stop_playback(uid)
