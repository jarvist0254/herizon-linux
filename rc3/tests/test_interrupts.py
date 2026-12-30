"""Regressions observed during real interrupt, revision and sandbox trials."""
import unittest
from unittest.mock import patch,Mock
from types import SimpleNamespace
from li import rc_goal as goals, rc_terminal
from li.rc_intent import classify
import test_goals
import test_dialogue


class DialogInterrupt(unittest.TestCase):
    client=test_dialogue.Routing.client
    setUp=test_dialogue.Routing.setUp

    def test_interrupt_during_accept_cancels_late_request_and_forgets_preview(self):
        cancelled=[]
        def accept(op,data,context):
            self.c.cancel_pending()
            return dict(state='accepted',request_id='late')
        self.ipc.cancel=cancelled.append
        self.ipc.request=accept
        self.ipc.wait=lambda key:dict(state='complete',payload={'result':{
            'answer':'A late reply','state':'advisory','actions':[{'id':'stale'}]}})
        r=self.c.request('Tell me about rainforests')
        self.assertEqual(cancelled,['late'])
        self.assertFalse(self.c._previews)
        self.assertFalse(self.c.history())
        self.assertTrue(r.get('error'),r)

    def test_terminal_stays_open_while_cancel_drains(self):
        session=rc_terminal.Session(self.c,SimpleNamespace(voice=False,approval='ask'),True)
        t=Mock()
        t.is_alive.return_value=True
        with patch.object(rc_terminal.threading,'Thread',return_value=t), \
             patch.object(rc_terminal.queue.Queue,'get',side_effect=KeyboardInterrupt):
            r,_=session.turn('hi',True)
        self.assertEqual(rc_terminal.rc(r),130)
        self.assertFalse(getattr(session,'blocked',False))
        r,_=session.turn('run it',True)
        self.assertIn('pending',r['message'].casefold())
        self.assertFalse(r.get('confirm_project'))
        t.is_alive.return_value=False
        r,_=session.turn('hi',True)
        self.assertEqual(rc_terminal.rc(r),0,r)

    def test_personal_paraphrase_respects_correction_and_reset(self):
        self.c.request('My favourite colour is green.')
        self.assertIn('green',self.c.request('What color is my favorite?')['answer'])
        self.c.request('Actually, my favorite color is violet.')
        self.assertIn('violet',self.c.request("What's my favourite colour?")['answer'])
        self.c.request('/new')
        self.assertIn('do not have',self.c.request('Which colour is my favourite?')['answer'])


class Followup(unittest.TestCase):
    setUp=test_goals.Lifecycle.setUp
    _patch=test_goals.Lifecycle._patch

    def ask(self,q):
        return goals.handle(self.c,q)

    def prepare(self):
        self.c._operation=lambda *args:dict(request_state='complete',answer='print(int(input()) * 2)\n')
        r=self.ask('Make a python script named double.py to read an integer and print its double')
        self.assertIn('Source preview:',r['answer'])
        self.assertIn('What sample',self.ask('run it')['answer'])
        return r['project_id']

    def test_need_a_script_then_requirements(self):
        for q in ('I want a Python script','I need a program','I would like a script',"I'd like a script",'Please give me a script'):
            self.assertEqual(classify(q,[])['kind'],'artifact')
        for q in ('I need help with a Python script','I want to learn Python','I need a script explained'):
            self.assertNotEqual(classify(q,[])['kind'],'artifact')
        r=self.ask('I need a Python script')
        self.assertIn('requirements',r['answer'])
        self.assertFalse(self.c.calls)
        self.assertIn('Source preview:',self.ask('print cubes from one through four')['answer'])

    def test_sample_answer_is_only_a_new_review(self):
        key=self.prepare()
        with patch('li.rc_artifact.run_reviewed') as execute:
            r=self.ask('-7')
            self.assertEqual(key,r['project_id'])
            self.assertIn('confirm_project',r)
            self.assertIn('-7',r['answer'])
            execute.assert_not_called()
            self.assertNotIn('confirm_project',self.ask('cancel'))
            self.assertIsNone(self.ask('42'))

    def test_sample_cannot_leak_across_question_or_session(self):
        self.prepare()
        self.assertIsNone(self.ask('How do engines work?'))
        self.assertIsNone(self.ask('99'))
        self.ask('run it')
        self.c.session_id='second'
        self.assertIsNone(self.ask('33'))

    def test_bare_yes_without_review_cannot_approve(self):
        self.assertIn('Nothing approved',self.ask('yes')['answer'])
        self.assertFalse(self.c.calls)
