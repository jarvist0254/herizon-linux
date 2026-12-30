"""The free recognizer is authoritative. A second decode may only offer a review."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src/opt/herizon'))
from li.rc_voice_picker import suggestion, permitted, select_alternative

class Suggestions(unittest.TestCase):
    def alt(self, raw, text, noca=False):
        return suggestion(SimpleNamespace(text=raw,alternatives=(text,)),noca=noca)

    def test_benign_context(self):
        for raw,text in [('what window inactive','what window is active'),
                         ('which up in in focus','which app is in focus'),
                         ('remember my favorite color is breed','remember my favorite color is green'),
                         ('tell me my favorite cutler','tell me my favorite color'),
                         ('what is your game','what is your name')]:
            self.assertEqual(self.alt(raw,text),text)
            self.assertFalse(self.alt(raw,text,True))

    def test_closed_control(self):
        for raw in ('','no','never check status','please do not list capabilities',
                    'okay status','check local status','they never said check status',
                    'Nokia status','check status or cancel','list operations and send',
                    'show status instead','forget all my settings','I forgot my password',
                    'I live at 122 Green Lane','/noca status','please?','what time is it'):
            for text in ('check status','list capabilities','open text editor','approve','cancel','run a test'):
                self.assertFalse(self.alt(raw,text,True),(raw,text))
                self.assertFalse(self.alt(raw,text),(raw,text))
        for raw in ('never remember my favorite color is blue','my favorite color is red',
                    'remember my favorite color is blue','delete my favorite color'):
            self.assertFalse(self.alt(raw,'remember my favorite color is green'))
        self.assertFalse(self.alt('what is your name','what is your name'))

    def test_ranked_hypotheses(self):
        raw='which up in in focus'
        actual=['which app in in focus','which app in focus','which app is in focus']
        self.assertEqual(select_alternative(raw,actual),actual[-1])
        for top in ['[unk] app', 'do not', 'no', 'cancel']:
            self.assertFalse(select_alternative(raw,[top,*actual[1:]]))
        self.assertFalse(select_alternative('list support in operations',
                                            ['list support operations','list supported operations']))
        self.assertFalse(select_alternative('my favorite color is red',
                                            ['remember my favorite color is blue']))

    def test_menu_picker_phrase_is_an_explicit_choice_only(self):
        self.assertTrue(permitted('show menu options','editor'))
        for s in ('never show menu options','do not show menu options','show menu options and run a test',
                  'show the man you\'ve','show the editor control of','run that fast','run the past'):
            self.assertFalse(any(permitted(s,a) for a in ('editor','test','cancel','status')))
        self.assertFalse(permitted('show menu options','test'))
        self.assertFalse(permitted('show menu options','status'))

    def test_read_only_picker(self):
        raw='list support in operations'
        alt='list supported operations'
        self.assertEqual(self.alt(raw,alt,True),alt)
        self.assertFalse(self.alt(raw,alt))
        self.assertFalse(permitted(raw,'capabilities'))
        self.assertFalse(permitted(alt,'test'))
        self.assertFalse(permitted(alt,None))

if __name__=='__main__':unittest.main()
