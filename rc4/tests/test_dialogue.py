"""Shared session behavior. IPC alone is replaced, never used as evidence of model quality."""
import os,unittest,tempfile,json
from pathlib import Path
from li.os_controller import CommandCenter
from li.rc_commands import INDEX,help_text
from li.haven_context import WorkingContext

class Transport:
    """A deterministic service boundary for isolating session and routing errors."""
    def __init__(self):
        self.requests=[]
        self.down=False
    def request(self,op,payload,ctx,**kwargs):
        self.requests.append((op,payload))
        if self.down: raise ConnectionRefusedError()
        if op=='status':return dict(state='complete',payload=dict(core_enabled=True,privacy_paused=False))
        if op!='explain': raise AssertionError('unexpected effect '+op)
        # No test can pass by inferring the requested fact from this reply.
        r={'answer':'Local response '+str(len(self.requests)), 'state':'advisory','heads':{'route':'local_model'},'actions':[],'citations':[]}
        return dict(state='complete',request_id='a'*32,payload={'result':r})
    def cancel(self,key):pass

class Routing(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)
        self.ipc=Transport()
        self.c=self.client()
        self.c.preferences.set_core_enabled(True)
        self.c.preferences.set_retain_conversations(True)
    def client(self):
        return CommandCenter(state_dir=self.path,client=self.ipc)
    def ask(self,text):
        r=self.c.request(text)
        self.assertFalse(r.get('error'),r)
        return r.get('answer','')
    def test_greeting_reaches_offline_service_and_has_a_request_id(self):
        r=self.c.request('hi')
        self.assertEqual(r.get('heads',{}).get('route'),'local_model')
        self.assertEqual(r.get('request_id'),'a'*32)
        self.assertEqual(self.ipc.requests[-1][1]['query'],'hi')
    def test_broken_model_is_not_a_talking_greeting(self):
        self.ipc.down=True
        r=self.c.request('hello')
        self.assertTrue(r.get('error'))
        self.assertIn('/doctor',r.get('answer',''))
        self.assertEqual(self.c.history(),[])
    def test_simple_names_reach_inference_beyond_the_client(self):
        from types import SimpleNamespace
        from li.os_assistance_dispatch import AssistanceDispatch
        from li.haven_help import resolve
        dispatch=SimpleNamespace(_enabled=lambda:None,knowledge=SimpleNamespace())
        for q in ('What is your name?', 'what should I call you?', 'Can you tell me your name?',
                  'your name?', 'what do you go by?'):
            with self.subTest(q=q):
                self.assertIsNone(AssistanceDispatch.explain(dispatch,dict(query=q),None))
        for q in ('who made you?', 'Who are you?'):
            self.assertIn('JE Horizon',resolve(q))
            result=AssistanceDispatch.explain(dispatch,dict(query=q),None)
            self.assertIn('JE Horizon',result['answer'])
    def test_identity_speaker_and_followups(self):
        self.ask('hi')
        for text in ('your name?', 'what should I call you?', 'Who are you?', 'remind me of your name','What do you go by?'):
            self.assertIn('Herizon',self.ask(text),text)
        self.ask('Call me Elise.')
        self.assertIn('Elise',self.ask('What is my name?'))
        self.assertNotIn('Elise',self.ask('Your name?'))
    def test_recall_is_local_user_grounded_and_correction_survives_switch(self):
        self.ask("My dog's name is Sable.")
        self.assertIn('Sable',self.ask("What is my dog's name?"))
        answer=self.ask('What did I ask immediately before that?')
        self.assertIn("dog's name",answer)
        self.assertIn('Sable',answer)
        self.ask("Actually, my dog's name is Maple.")
        self.assertIn('Maple',self.ask("What's my dog's name?"))
        self.assertNotIn('Sable',self.ask("What's my dog's name?"))
        self.ask('/new')
        self.assertNotIn('Maple',self.ask("What's my dog's name?"))
        self.ask('/resume main')
        self.assertIn('Maple',self.ask("What's my dog's name?"))
    def test_switch_and_restore_another_clients_conversation(self):
        self.ask('My favorite color is teal.')
        other=self.client()
        self.assertIn('teal',other.request('What is my favorite color?')['answer'])
        other.request('/new')
        self.assertNotIn('teal',other.request('What is my favorite color?')['answer'])
        self.assertIn('teal',self.ask('What is my favorite color?'))
    def test_no_personal_assertion_from_assistant_output(self):
        state=WorkingContext()
        state.remember("Tell a story.","My bicycle's name is Nimbus.")
        self.assertNotIn('Nimbus',state.recall("What is my bicycle's name?") or '')
    def test_do_not_store_secrets_or_revive_omitted_details(self):
        self.ask("My dog's name is Luna.")
        self.c.request('My password is sensitive-example.')
        self.assertNotIn('sensitive-example',json.dumps(self.c.history()))
        self.ask('/reset')
        self.assertNotIn('Luna',self.ask("What's my dog's name?"))
    def test_context_keeps_user_facts_and_unrelated_queries_drop_canned_priming(self):
        self.c._history.append_exchange('hi','Hello! What would you like to work on?')
        self.ask('Explain how a water wheel works.')
        self.assertNotIn('like to work on',json.dumps(self.ipc.requests[-1]))
        self.ask('Can it also produce electricity?')
        self.assertIn('water wheel',json.dumps(self.ipc.requests[-1]))
    def test_never_claim_an_effect_from_free_text(self):
        for question in ('run it','confirm','did you make the python script?'):
            r=self.c.request(question)
            self.assertFalse(r.get('actions'))
            self.assertFalse(r.get('confirm_project'))
            self.assertNotIn('Local response',r.get('answer',''))
    def test_commands_are_visible_and_reachable(self):
        for command in ('/goals','/goal','/review','/run','/save','/desktop','/noca','/reset','/diagnostics','/cancel','/doctor','/status','/new','/help','/resume'):
            self.assertIn(command,INDEX)
            self.assertIn(INDEX[command].syntax,help_text())
            self.assertIn('Example',help_text(command))
        for command in ('/goals','/review p-123456abcdef','/save p-123456abcdef','/run p-123456abcdef'):
            r=self.c.request(command)
            self.assertNotIn('Unknown command',r.get('answer',''))
            self.assertFalse(r.get('confirm_project'))
    def test_goal_is_not_a_bare_greeting_or_template(self):
        r=self.c.request('make me a 3000 line python script')
        self.assertIn('3000',r['answer'].replace(',',''))
        self.assertNotIn('word_counter.py',r['answer'])
        self.assertNotIn('Validated draft',r['answer'])
        self.assertFalse(list(self.path.rglob('draft.py')))
        self.assertFalse(self.c.request('confirm').get('confirm_project'))
        self.assertFalse(self.c.request('run it').get('confirm_project'))
        self.assertNotIn('Local response',self.c.request('did you make the python script?')['answer'])
    def test_no_project_or_action_in_noninteractive_invocation(self):
        r=self.c.request('create a Python word counter',allow_project=False)
        self.assertTrue(r['error'])
        self.assertFalse(list(self.path.rglob('draft.py')))
        for bad in ('<|im_end|>','/run 123','/save foo','/desktop approve 0123456789ab'):
            self.assertTrue(self.c.request(bad,allow_project=False).get('error'),bad)
    def test_pause_drops_old_review_and_does_not_send_fresh_prompts(self):
        self.c.preferences.set_privacy_paused(True)
        r=self.c.request('hi')
        self.assertTrue(r.get('error'))
        self.assertFalse(any(op=='explain' for op,payload in self.ipc.requests))
    def test_sensitive_history_cannot_be_learned_via_restored_session(self):
        self.c._history.append_exchange('My secret is moonlit','I cannot store this.')
        self.ask('Is it sunny in January?')
        self.assertNotIn('moonlit',json.dumps(self.ipc.requests))
if __name__=='__main__':unittest.main()
