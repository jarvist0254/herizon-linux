"""Negative controls for host-side checks of captured observations."""
import hashlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import chat_audit as audit
import check_behavior as behavior

class AuditControls(unittest.TestCase):
    def test_reviewed_source(self):
        code="print('café')\n"
        h=hashlib.sha256(code.encode()).hexdigest()
        s=f"1 line, {len(code.encode())} bytes.\nSHA-256 {h}\nSource preview:\n{code}End of source."
        failures=[]
        self.assertEqual(audit.source_valid(s,failures),h)
        self.assertFalse(failures)
        audit.source_valid(s.replace("café","tea"),failures)
        self.assertIn("SHA-256 mismatch",failures)
        self.assertIn("line/byte count discrepancy",failures)

    def test_tty_control(self):
        self.assertEqual(audit.txt('\x1b[?2004lHerizon\r\n\x1b[?2004h'),"Herizon")

    def test_compare_expected_result(self):
        def check(value):
            turns=[dict(query=str(q),answer='test') for q in audit.CASES['gui-live']['turns']]
            turns[9].update(answer='Execution: isolated run exited 0.\nProgram output:\n'+value)
            with patch.object(behavior,'fetch',return_value=(None,None,audit.CASES['gui-live'],turns)):
                return next(c['ok'] for c in behavior.grade('gui-live','test') if c['title']=='Sandbox outcome')
        self.assertTrue(check('1\n2\n3\n4\n5'))
        self.assertFalse(check('1\n2\n4\n5'))
        self.assertFalse(check('1\n2\n3\n4\n5\n6'))
        self.assertFalse(check(''))

    def test_unambiguous_inputs(self):
        self.assertTrue(audit.matches('/run <last> 4','/run p-b2fa83a9bc60 4'))
        self.assertFalse(audit.matches('/run <last> 4','/run p-b2fa83a9bc60 7'))
        self.assertFalse(audit.matches('/save <last>','/run p-b2fa83a9bc60'))
        self.assertFalse(audit.matches('What’s new?', 'Whats new?'))
        self.assertTrue(audit.matches('/desktop approve <token>','/desktop approve 1bfd456abc00'))
        self.assertFalse(audit.matches('/desktop approve <token>','/desktop approve xxxx'))

    def test_recognition_is_not_action(self):
        self.assertFalse(behavior.delegated('I chose this task: Print the Fibonacci sequence up to 20.', '20'))
        self.assertFalse(behavior.expected_words("{'red':3,'gold':1,'blue':2}"))
        self.assertTrue(behavior.expected_words("{'red':3,'gold':2,'blue':1}"))

if __name__=='__main__':unittest.main()
