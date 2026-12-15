import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
pytest.importorskip("PySide6")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from li.desktop_bubble import DesktopBubble

_APPLICATION = None


def _application():
    global _APPLICATION
    if _APPLICATION is None:
        _APPLICATION = QApplication.instance() or QApplication([])
    return _APPLICATION


class Controller:
    def status(self):
        return {
            "core_enabled": True,
            "ai_enabled": True,
            "privacy_paused": False,
            "chat_show": True,
            "retain_conversations": True,
            "retain_receipts": True,
            "message": "Ready",
        }

    def history(self):
        return []

    def close(self):
        return {"state": "closed"}


def test_voice_probe_runs_only_after_explicit_check_and_renders_observed_states(monkeypatch):
    from types import SimpleNamespace

    from li import voice_availability_ui

    calls = []
    readiness = SimpleNamespace(
        microphone=SimpleNamespace(
            state=SimpleNamespace(value="UNAVAILABLE"),
            fault=SimpleNamespace(reason="No input endpoint was reported."),
        ),
        speaker=SimpleNamespace(
            state=SimpleNamespace(value="AVAILABLE"),
            fault=None,
        ),
        asr=SimpleNamespace(status="NOT_CHECKED", reason="No local model probe was requested."),
        tts=SimpleNamespace(status="NOT_CHECKED", reason="No local voice probe was requested."),
    )

    def probe():
        calls.append("probe")
        if len(calls) > 1:
            raise OSError("temporary probe failure")
        return readiness

    monkeypatch.setattr(voice_availability_ui, "probe_linux_voice", probe)
    app = _application()
    bubble = DesktopBubble(Controller())
    seen = {}

    def inspect_status_dialog():
        settings = app.activeModalWidget()
        entry = settings.findChild(QPushButton, "voiceAvailabilitySettings")
        assert entry is not None
        seen["entry_text"] = entry.text()

        def inspect_voice_dialog():
            dialog = app.activeModalWidget()
            assert dialog is not None
            seen["dialog"] = dialog
            check = dialog.findChild(QPushButton, "voiceAvailabilityCheck")
            assert check is not None
            seen["check"] = check
            seen["before"] = dialog.findChild(QLabel, "voiceAvailabilitySummary").text()
            assert calls == []
            check.click()
            seen["after"] = dialog.findChild(QLabel, "voiceAvailabilitySummary").text()
            seen["details"] = dialog.findChild(QLabel, "voiceAvailabilityDetails").text()
            check.click()
            seen["failed_summary"] = dialog.findChild(QLabel, "voiceAvailabilitySummary").text()
            seen["failed_details"] = dialog.findChild(QLabel, "voiceAvailabilityDetails").text()
            dialog.reject()

        QTimer.singleShot(0, inspect_voice_dialog)
        # Clicking the entry runs a nested modal event loop. The voice dialog
        # callback closes it, after which the settings dialog can be dismissed.
        entry.click()
        settings.reject()

    try:
        QTimer.singleShot(0, inspect_status_dialog)
        bubble.privacy_button.click()
        assert calls == ["probe", "probe"]
        assert "Not checked" in seen["before"]
        assert seen["entry_text"] == "Voice and audio availability…"
        assert "Availability observations recorded" in seen["after"]
        assert "AVAILABLE" in seen["details"]
        assert "UNAVAILABLE_OBSERVED" in seen["details"]
        assert "NOT_CHECKED" in seen["details"]
        assert "not functionally tested" in seen["details"].lower()
        assert "NOT_CHECKED" in seen["failed_summary"]
        assert "probe failed" in seen["failed_summary"].lower()
        assert "NOT_CHECKED" in seen["failed_details"]
        assert "UNAVAILABLE_OBSERVED" not in seen["failed_details"]
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()
