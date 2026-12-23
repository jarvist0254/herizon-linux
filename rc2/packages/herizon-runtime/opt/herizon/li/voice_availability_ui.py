"""Read-only, user-triggered voice availability display."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPushButton, QVBoxLayout
from li.desktop_style import current_style


def probe_linux_voice():
    """Create the existing Linux probe on explicit user request only."""
    from li.integrations.linux.audio import LinuxAudioBackend
    from li.integrations.linux.voice import LinuxVoiceAdapter

    return LinuxVoiceAdapter(audio=LinuxAudioBackend()).probe()


def _bounded_reason(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    clean = " ".join(value.split())
    return clean[:240] + ("…" if len(clean) > 240 else "")


def _state_text(value: object) -> str:
    state = getattr(value, "value", value)
    if not isinstance(state, str) or state not in {
        "AVAILABLE", "UNAVAILABLE", "DEGRADED", "NEEDS_SELECTION",
        "DISABLED", "DENIED", "NOT_CHECKED",
    }:
        return "NOT_CHECKED"
    if state == "UNAVAILABLE":
        return "UNAVAILABLE_OBSERVED"
    return state


def _facet_line(label: str, facet: object | None) -> str:
    if facet is None:
        return f"{label}: NOT_CHECKED — probe returned no result."
    state = _state_text(getattr(facet, "state", None))
    fault = getattr(facet, "fault", None)
    reason = _bounded_reason(getattr(fault, "reason", ""))
    if state == "AVAILABLE":
        return f"{label}: AVAILABLE — endpoint enumeration only; not functionally tested."
    if reason:
        return f"{label}: {state} — {reason}"
    return f"{label}: {state} — no further reason was returned."


def _engine_line(label: str, result: object | None) -> str:
    if result is None:
        return f"{label}: NOT_CHECKED — probe returned no result."
    status = getattr(result, "status", None)
    if not isinstance(status, str) or status not in {
        "OK", "NOT_CHECKED", "UNAVAILABLE", "DEGRADED", "DENIED",
    }:
        status = "NOT_CHECKED"
    reason = _bounded_reason(getattr(result, "reason", ""))
    suffix = f" — {reason}" if reason else ""
    return f"{label}: {status} — readiness probe only; audio was not exercised{suffix}."


class VoiceAvailabilityDialog(QDialog):
    """A compact status dialog which probes only after Check/Refresh is clicked."""

    def __init__(self, parent=None, *, probe: Callable[[], object] | None = None) -> None:
        super().__init__(parent)
        self._probe = probe or probe_linux_voice
        self.setWindowTitle("Voice and audio availability")
        self.setStyleSheet(current_style())
        self.setModal(True)
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)

        explanation = QLabel(
            "This read-only check reports device and local-engine readiness. "
            "It does not record, play, or transcribe audio."
        )
        explanation.setWordWrap(True)
        explanation.setAccessibleName("Voice availability check explanation")
        layout.addWidget(explanation)

        self.summary = QLabel("Not checked. No audio was recorded, played, or transcribed.")
        self.summary.setObjectName("voiceAvailabilitySummary")
        self.summary.setAccessibleName("Voice availability status")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.details = QLabel("Choose Check availability to inspect current device and engine readiness.")
        self.details.setObjectName("voiceAvailabilityDetails")
        self.details.setAccessibleName("Microphone, speaker, speech recognition, and speech output status")
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setWordWrap(True)
        layout.addWidget(self.details)

        self.check_button = QPushButton("Check availability")
        self.check_button.setObjectName("voiceAvailabilityCheck")
        self.check_button.setAccessibleName("Check or refresh voice availability")
        self.check_button.setAutoDefault(False)
        self.check_button.clicked.connect(self._run_check)
        layout.addWidget(self.check_button)
        self.mixer_button = QPushButton("Open Audio Settings…")
        self.mixer_button.setObjectName("voiceOpenAudioMixer")
        self.mixer_button.setAccessibleName("Open system audio mixer and device settings")
        self.mixer_button.setAutoDefault(False)
        self.mixer_button.clicked.connect(self._open_audio_mixer)
        layout.addWidget(self.mixer_button)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        buttons.button(QDialogButtonBox.StandardButton.Close).setAutoDefault(False)
        layout.addWidget(buttons)

    def _run_check(self) -> None:
        self.check_button.setEnabled(False)
        self.summary.setText("Checking current availability…")
        self.details.setText("No audio is being recorded, played, or transcribed.")
        try:
            readiness = self._probe()
            if readiness is None:
                raise LookupError("probe returned no result")
        except Exception as exc:  # a failed probe is unknown, not device absence
            failure = type(exc).__name__
            self.summary.setText(f"NOT_CHECKED — availability probe failed ({failure}).")
            self.details.setText(
                "Microphone, speaker, speech recognition, and speech output remain NOT_CHECKED. "
                "No audio was exercised."
            )
        else:
            self.summary.setText("Availability observations recorded; no audio was functionally tested.")
            rows = (
                _facet_line("Microphone", getattr(readiness, "microphone", None)),
                _facet_line("Speaker", getattr(readiness, "speaker", None)),
                _engine_line("Speech recognition", getattr(readiness, "asr", None)),
                _engine_line("Speech output", getattr(readiness, "tts", None)),
            )
            self.details.setText("\n".join(rows))
        finally:
            self.check_button.setEnabled(True)
            self.check_button.setText("Refresh status")

    def _open_audio_mixer(self) -> None:
        import shutil, subprocess
        for cmd in ("pavucontrol", "xfce4-mixer", "xfce4-settings-manager"):
            path = shutil.which(cmd)
            if path:
                try:
                    subprocess.Popen([path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    self.summary.setText(f"Opened {cmd} to configure audio devices and volume.")
                    return
                except OSError:
                    pass
        self.summary.setText("No graphical audio mixer was found; open Settings -> Audio or run pavucontrol.")
