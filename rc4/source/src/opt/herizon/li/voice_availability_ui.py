"""Read-only, user-triggered voice availability display."""
from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout
from li.desktop_style import current_style


def probe_linux_voice():
    """Inspect ALSA endpoints only, on explicit user request."""
    from li.integrations.linux.audio import LinuxAudioBackend
    from li.integrations.linux.devices import FACET_MICROPHONE, FACET_SPEAKER

    table = LinuxAudioBackend().availability()
    return SimpleNamespace(microphone=table.observation(FACET_MICROPHONE),
                           speaker=table.observation(FACET_SPEAKER))


_SPEECH_STATUS = (
    "Speech recognition: NOT_CHECKED — Chat uses bundled offline Vosk; this check does not test it.\n"
    "Speech output: NOT_CHECKED — Chat uses espeak-ng; this check does not test it.\n"
    "Optional generic speech engines: NOT_CHECKED — separate from Chat and not checked here.\n"
    "This check recorded, played, and transcribed no audio; audio was not functionally tested."
)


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
    if state == "AVAILABLE":
        return f"{label}: ENDPOINT_OBSERVED — ALSA endpoint only; audio was not functionally tested."
    if state == "UNAVAILABLE_OBSERVED":
        return f"{label}: {state} — no ALSA endpoint was confirmed by this check."
    return f"{label}: {state} — audio was not functionally tested."


class VoiceAvailabilityDialog(QDialog):
    """A compact status dialog which probes only after Check/Refresh is clicked."""

    def __init__(self, parent=None, *, probe: Callable[[], object] | None = None) -> None:
        super().__init__(parent)
        self._probe = probe or probe_linux_voice
        self.setWindowTitle("Voice and audio availability")
        self.setStyleSheet(current_style())
        self.setModal(True)
        self.setMinimumWidth(320)
        layout = QVBoxLayout(self)

        explanation = QLabel(
            "This read-only check looks for ALSA capture and playback endpoints. "
            "It does not test Chat speech or play or record audio."
        )
        explanation.setWordWrap(True)
        explanation.setAccessibleName("Voice availability check explanation")
        layout.addWidget(explanation)

        self.summary = QLabel("Not checked. No audio was recorded, played, or transcribed.")
        self.summary.setObjectName("voiceAvailabilitySummary")
        self.summary.setAccessibleName("Voice availability status")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.details = QPlainTextEdit(
            "Microphone and speaker: NOT_CHECKED — choose Check availability to inspect ALSA endpoints.\n"
            + _SPEECH_STATUS
        )
        self.details.setObjectName("voiceAvailabilityDetails")
        self.details.setAccessibleName("Microphone, speaker, speech recognition, and speech output status")
        self.details.setReadOnly(True)
        self.details.setTabChangesFocus(True)
        self.details.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.details.setMinimumHeight(80)
        layout.addWidget(self.details, 1)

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
        screen = self.screen()
        area = screen.availableGeometry() if screen is not None else None
        self.resize(min(540, area.width() - 32) if area else 540,
                    min(440, area.height() - 48) if area else 440)

    def _run_check(self) -> None:
        had_focus = self.check_button.hasFocus()
        self.check_button.setEnabled(False)
        self.summary.setText("Checking current availability…")
        self.details.setPlainText("No audio is being recorded, played, or transcribed.")
        try:
            readiness = self._probe()
            if readiness is None:
                raise LookupError("probe returned no result")
        except Exception as exc:  # a failed probe is unknown, not device absence
            failure = type(exc).__name__
            self.summary.setText(f"NOT_CHECKED — availability probe failed ({failure}).")
            self.details.setPlainText(
                "Microphone, speaker, speech recognition, and speech output remain NOT_CHECKED. "
                "No audio was exercised.\n" + _SPEECH_STATUS
            )
        else:
            self.summary.setText("ALSA endpoint observations only; Chat speech was not functionally tested.")
            rows = (
                _facet_line("Microphone", getattr(readiness, "microphone", None)),
                _facet_line("Speaker", getattr(readiness, "speaker", None)),
                _SPEECH_STATUS,
            )
            self.details.setPlainText("\n".join(rows))
        finally:
            self.check_button.setEnabled(True)
            self.check_button.setText("Refresh status")
            if had_focus:
                self.check_button.setFocus()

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
