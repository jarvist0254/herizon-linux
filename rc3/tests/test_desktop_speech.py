"""Natural desktop turns must stay inside the reviewed desktop boundary."""
import unittest
from unittest.mock import Mock, patch

from li import rc_desktop as desktop


class DesktopSpeech(unittest.TestCase):
    def setUp(self):
        self.owner = Mock()
        self.service = desktop.Desktop(self.owner)

    def test_screen_is_not_vision(self):
        for text in ("what's on my screen?", "What’s on my screen right now?",
                     "Can you see my screen?", "Tell me what is on my screen.",
                     "What do you see on my desktop?"):
            self.assertEqual(desktop.route(text), '/desktop screen', text)
        with patch.object(desktop, '_windows') as windows:
            answer = self.service.query('screen')['answer']
            self.assertIn("can't see", answer)
            self.assertIn('/desktop active', answer)
            self.assertIn('X11', answer)
            windows.assert_not_called()
        self.assertEqual(desktop.route("What's my active window?"), '/desktop active')
        self.owner._operation.assert_not_called()

    def test_polite_requests_only_preview(self):
        with patch.object(self.service, '_preview', return_value={'state':'review'}) as preview:
            for text in ('can you open the text editor for me?', 'Could you please open Mousepad for me, please?',
                         'Please, launch the editor for me.', 'Would you open the text editor, please?'):
                self.assertEqual(desktop.route(text), '/desktop editor', text)
                self.assertEqual(self.service.query('editor')['state'], 'review')
            self.assertEqual(preview.call_count, 4)
        self.owner._operation.assert_not_called()

    def test_editor_negatives_cancel_only(self):
        for text in ("please don't open the text editor for me", "do not launch Mousepad",
                     "Could you please not open the editor?", "Don’t open the editor."):
            self.assertEqual(desktop.route(text), '/desktop cancel', text)
        self.assertIsNone(desktop.route('no thanks'))  # Requires a pending review in the client.

    def test_file_guidance_never_searches(self):
        for text in ('how can i see my files?', 'How do I browse my files?',
                     'Where can I find my files?', 'Show me my files, please.',
                     'How do I open the file manager?'):
            self.assertEqual(desktop.route(text), '/desktop files', text)
        answer = self.service.query('files')['answer']
        for word in ('Thunar', 'Home', '/find', 'approved'):
            self.assertIn(word, answer)
        self.assertEqual(self.owner.mock_calls, [])

    def test_no_collateral_capture(self):
        for text in ('How do I see my files in Python?', 'What is on my screen in a remote desktop session?',
                     'How do I open the editor in git?', 'How do I see hidden files?',
                     'Can you explain what a screen reader does?', 'What is a file manager?',
                     'What is on my desktop computer’s hard drive?', 'no thanks'):
            self.assertIsNone(desktop.route(text), text)
        for text in ('open editor for me and type abc', 'open editor for me; exit',
                     'open editor for me with my files', 'open editor for me, no thanks',
                     'please approve the editor for me', 'yes please'):
            self.assertNotEqual(desktop.route(text), '/desktop editor', text)
