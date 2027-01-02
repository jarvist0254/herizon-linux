"""Offline UI checks; the injected probe does not inspect audio devices."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'opt' / 'herizon'))

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtCore import QEvent
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QPlainTextEdit
from li.voice_availability_ui import VoiceAvailabilityDialog, probe_linux_voice


class VoiceAvailabilityUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_separate_generic_engine_advice_never_reaches_chat_panel(self):
        # Reproduce the exact generic probe advice seen in the installed panel.
        asr = SimpleNamespace(status='NOT_CHECKED', reason=(
            'faster-whisper package is not installed. Install locally with: pip install faster-whisper '
            '(CPU int8 candidate model: Systran/faster-whisper-small). '
            'Do not load GPU ASR that would evict the resident LLM.'))
        tts = SimpleNamespace(status='OK', reason='Install Kokoro under /home/private/secret-path')
        observed = SimpleNamespace(state='AVAILABLE', fault=None)
        result = SimpleNamespace(microphone=observed, speaker=observed, asr=asr, tts=tts)
        dialog = VoiceAvailabilityDialog(probe=lambda: result)
        try:
            self.assertIn('NOT_CHECKED', dialog.details.toPlainText())
            dialog.check_button.click()
            text = dialog.details.toPlainText()
            self.assertIn('Microphone: ENDPOINT_OBSERVED', text)
            self.assertIn('Speaker: ENDPOINT_OBSERVED', text)
            self.assertIn('Speech recognition: NOT_CHECKED', text)
            self.assertIn('Vosk', text)
            self.assertIn('Speech output: NOT_CHECKED', text)
            self.assertIn('espeak-ng', text)
            self.assertIn('optional generic', text.lower())
            self.assertIn('not functionally tested', text.lower())
            for misleading in ('pip install', 'faster-whisper', 'Kokoro', 'GPU', '/home/private', 'Speech output: OK'):
                self.assertNotIn(misleading, text)
        finally:
            dialog.close()

    def test_default_probe_only_uses_alsa_observations(self):
        mic = SimpleNamespace(state='AVAILABLE')
        speaker = SimpleNamespace(state='NOT_CHECKED')
        with patch('li.integrations.linux.audio.LinuxAudioBackend') as audio, \
             patch('li.integrations.linux.voice.LinuxVoiceAdapter') as generic, \
             patch('li.voice.asr.probe_asr') as asr, patch('li.voice.tts.probe_tts') as tts:
            table = audio.return_value.availability.return_value
            table.observation.side_effect = lambda name: {'microphone': mic, 'speaker': speaker}[name]
            result = probe_linux_voice()
            audio.return_value.availability.assert_called_once_with()
            self.assertIs(result.microphone, mic)
            self.assertIs(result.speaker, speaker)
            generic.assert_not_called()
            asr.assert_not_called()
            tts.assert_not_called()

    def test_generic_ok_does_not_claim_chat_speech_works(self):
        ok = SimpleNamespace(status='OK', reason='A generic engine is ready')
        dialog = VoiceAvailabilityDialog(probe=lambda: SimpleNamespace(asr=ok, tts=ok))
        try:
            dialog.check_button.click()
            text = dialog.details.toPlainText()
            self.assertIn('Speech recognition: NOT_CHECKED', text)
            self.assertIn('Speech output: NOT_CHECKED', text)
            self.assertNotIn('A generic engine is ready', text)
        finally:
            dialog.close()

    def test_synthetic_alsa_parser_is_device_only_and_runs_on_click(self):
        from li.integrations.linux.audio import LinuxAudioBackend
        class SyntheticSystem:
            def __init__(self):
                self.reads = []
            def read_text(self, path):
                self.reads.append(path)
                return '00-00: synthetic-private-name : playback 1 : capture 1\n'
        system = SyntheticSystem()
        backend = LinuxAudioBackend(system=system)
        with patch('li.integrations.linux.audio.LinuxAudioBackend', return_value=backend), \
             patch('li.voice.asr.probe_asr', side_effect=AssertionError('generic ASR probe')), \
             patch('li.voice.tts.probe_tts', side_effect=AssertionError('generic TTS probe')):
            dialog = VoiceAvailabilityDialog()
            try:
                self.assertEqual([], system.reads)
                dialog.check_button.click()
                self.assertEqual(['/proc/asound/pcm'], system.reads)
                text = dialog.details.toPlainText()
                self.assertIn('Microphone: ENDPOINT_OBSERVED', text)
                self.assertIn('Speaker: ENDPOINT_OBSERVED', text)
                self.assertIn('Speech recognition: NOT_CHECKED', text)
                self.assertIn('Speech output: NOT_CHECKED', text)
                self.assertNotIn('synthetic-private-name', text)
            finally:
                dialog.close()

    def test_mixer_is_opened_only_on_explicit_click(self):
        with patch('shutil.which', return_value='/usr/bin/pavucontrol') as which, \
             patch('subprocess.Popen') as launch:
            dialog = VoiceAvailabilityDialog(probe=lambda: self.fail('unexpected probe'))
            try:
                which.assert_not_called()
                launch.assert_not_called()
                dialog.mixer_button.click()
                which.assert_called_once_with('pavucontrol')
                self.assertEqual(['/usr/bin/pavucontrol'], launch.call_args.args[0])
                self.assertIn('Opened pavucontrol', dialog.summary.text())
            finally:
                dialog.close()

    def test_unknown_facet_and_probe_details_do_not_expose_raw_reasons(self):
        private = SimpleNamespace(state='UNAVAILABLE', fault=SimpleNamespace(
            reason='Private device /home/private/serial123; pip install unsafe-helper'))
        dialog = VoiceAvailabilityDialog(probe=lambda: SimpleNamespace(microphone=private, speaker=None))
        try:
            dialog.check_button.click()
            text = dialog.details.toPlainText()
            self.assertIn('Microphone: UNAVAILABLE_OBSERVED', text)
            self.assertIn('Speaker: NOT_CHECKED', text)
            self.assertNotIn('/home/private', text)
            self.assertNotIn('serial123', text)
            self.assertNotIn('pip install', text)
        finally:
            dialog.close()

    def test_long_results_scroll_and_controls_remain_usable_at_small_size(self):
        reason = 'A synthetic device status detail with a long explanation. ' * 5
        unavailable = SimpleNamespace(state='UNAVAILABLE', fault=SimpleNamespace(reason=reason))
        engine = SimpleNamespace(status='DEGRADED', reason=reason)
        result = SimpleNamespace(microphone=unavailable, speaker=unavailable, asr=engine, tts=engine)
        calls = []
        with patch('subprocess.Popen', side_effect=AssertionError('no audio or mixer launch')):
            dialog = VoiceAvailabilityDialog(probe=lambda: calls.append(True) or result)
            try:
                self.assertEqual([], calls)
                self.assertIsInstance(dialog.details, QPlainTextEdit)
                self.assertTrue(dialog.details.isReadOnly())
                self.assertTrue(dialog.details.tabChangesFocus())
                dialog.resize(400, 360)
                dialog.show()
                self.app.processEvents()
                self.assertLessEqual(dialog.width(), 400)
                self.assertLessEqual(dialog.height(), 360)
                dialog.check_button.click()
                self.app.processEvents()
                self.assertEqual([True], calls)
                self.assertTrue(dialog.check_button.isEnabled())
                self.assertEqual('Refresh status', dialog.check_button.text())
                text = dialog.details.toPlainText()
                for label in ('Microphone:', 'Speaker:', 'Speech recognition:', 'Speech output:'):
                    self.assertIn(label, text)
                bar = dialog.details.verticalScrollBar()
                self.assertGreater(bar.maximum(), 0)
                bar.setValue(bar.maximum())
                self.assertEqual(bar.maximum(), bar.value())
                close = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)
                for button in (dialog.check_button, dialog.mixer_button, close):
                    self.assertTrue(button.isVisible())
                    position = button.mapTo(dialog, QPoint(0, 0))
                    self.assertGreaterEqual(position.x(), 0)
                    self.assertGreaterEqual(position.y(), 0)
                    self.assertLessEqual(position.x() + button.width(), dialog.width())
                    self.assertLessEqual(position.y() + button.height(), dialog.height())
            finally:
                dialog.close()

    def test_probe_failure_is_visible_and_can_be_retried(self):
        calls = []
        def failed():
            calls.append(True)
            raise RuntimeError('synthetic failure')
        dialog = VoiceAvailabilityDialog(probe=failed)
        try:
            self.assertEqual([], calls)
            dialog.check_button.click()
            self.assertEqual([True], calls)
            self.assertIn('NOT_CHECKED', dialog.summary.text())
            self.assertIn('remain NOT_CHECKED', dialog.details.toPlainText())
            self.assertTrue(dialog.check_button.isEnabled())
        finally:
            dialog.close()

    def test_keyboard_focus_stays_on_refresh_after_success_and_failure(self):
        for fails in (False, True):
            with self.subTest(fails=fails):
                calls = []
                def check():
                    calls.append(True)
                    if fails:
                        raise RuntimeError('synthetic failure')
                    return SimpleNamespace(microphone=None, speaker=None, asr=None, tts=None)
                with patch.object(VoiceAvailabilityDialog, '_open_audio_mixer') as mixer, \
                     patch('subprocess.Popen', side_effect=AssertionError('no mixer launch')):
                    dialog = VoiceAvailabilityDialog(probe=check)
                    try:
                        dialog.show()
                        dialog.activateWindow()
                        dialog.check_button.setFocus()
                        self.app.processEvents()
                        self.assertTrue(dialog.check_button.hasFocus())
                        for count in (1, 2):
                            for event_type in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                                event = QKeyEvent(event_type, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, ' ')
                                self.app.sendEvent(self.app.focusWidget(), event)
                            self.app.processEvents()
                            self.assertEqual(count, len(calls))
                            self.assertTrue(dialog.check_button.hasFocus())
                            self.assertEqual('Refresh status', dialog.check_button.text())
                        mixer.assert_not_called()
                    finally:
                        dialog.close()

    def test_background_refresh_does_not_steal_other_focus(self):
        dialog = VoiceAvailabilityDialog(probe=lambda: SimpleNamespace())
        try:
            dialog.show()
            dialog.activateWindow()
            dialog.mixer_button.setFocus()
            self.app.processEvents()
            self.assertTrue(dialog.mixer_button.hasFocus())
            dialog._run_check()
            self.assertTrue(dialog.mixer_button.hasFocus())
        finally:
            dialog.close()

    def test_initial_size_respects_smaller_available_screen(self):
        screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 500, 440))
        with patch.object(VoiceAvailabilityDialog, 'screen', return_value=screen):
            dialog = VoiceAvailabilityDialog(probe=lambda: SimpleNamespace())
        try:
            dialog.show()
            self.app.processEvents()
            self.assertLessEqual(dialog.width(), 468)
            self.assertLessEqual(dialog.height(), 392)
            self.assertTrue(dialog.check_button.isVisible())
            self.assertTrue(dialog.mixer_button.isVisible())
        finally:
            dialog.close()


if __name__ == '__main__':
    unittest.main()
