"""Only the original, retained conversation may reopen a validated private draft.
No approval, token, pending sample, model output or callable is restored from JSON.
"""
from unittest.mock import patch
import test_dialogue
import os,json,tempfile,unittest
from pathlib import Path

class DraftSessions(unittest.TestCase):
    client=test_dialogue.Routing.client

    def setUp(self):
        test_dialogue.Routing.setUp(self)
        self.home=self.path/'home'
        (self.home/'Desktop').mkdir(parents=True)
        for ctx in (patch.object(Path,'home',return_value=self.home),
                    patch.dict(os.environ,HOME=str(self.home),XDG_CONFIG_HOME=str(self.home/'.config'))):
            ctx.start()
            self.addCleanup(ctx.stop)
    def create(self):
        result=self.c.request('write a Python word counter')
        self.assertFalse(result.get('error'),result)
        self.assertIn('Source preview:',result['answer'])
        return result['project_id']

    def test_reopen_same_conversation_without_approval(self):
        self.c.request('/new')
        key=self.create()
        session=self.c.session_id
        prior=self.c.request('/save '+key)['confirm_project']
        second=self.client()
        self.assertNotIn(key,second.request('/goals')['answer'])
        second.request('/resume '+session)
        self.assertIn(key,second.request('/goals')['answer'])
        self.assertFalse(second.request('confirm').get('confirm_project'))
        self.assertFalse(second.request('run it').get('confirm_project'))
        self.assertIn('Source preview:',second.request('/goal resume '+key)['answer'])
        self.assertTrue(second.finish_project(prior,True).get('error'))
        self.assertFalse(list((self.home/'Desktop').iterdir()))
        token=second.request('save it')['confirm_project']
        self.assertNotEqual(token,prior)
        answer=second.finish_project(token,True)
        self.assertIn('Saved and verified',answer['answer'])
        self.assertTrue(Path(answer['saved_path']).is_file())
        self.assertTrue(self.c.finish_project(prior,True)['error'])

    def test_reject_unsafe_draft_and_session_switch(self):
        key=self.create()
        current=self.c._goal_book.goals[key].product
        old_session=self.c.session_id
        self.c.request('/new')
        self.assertTrue(self.c.request('/goal resume '+key).get('error'))
        self.c.request('/resume '+old_session)
        current['path'].write_text("print('different')\n")
        self.assertTrue(self.c.request('/goal resume '+key).get('error'))
        self.assertFalse(self.c.request('save it').get('confirm_project'))
        self.assertFalse(list((self.home/'Desktop').iterdir()))

    def test_opt_out_and_forget(self):
        self.c.preferences.set_retain_conversations(False)
        key=self.create()
        self.c.preferences.set_retain_conversations(True)
        other=self.client()
        self.assertNotIn(key,other.request('/goals')['answer'])
        key=self.create()
        self.assertIn(key,other.request('/goals')['answer'])
        reviewed=self.c.request('/forget main')
        self.c.forget('main',reviewed['forget_token'])
        self.assertNotIn(key,other.request('/goals')['answer'])
        self.assertTrue(other.request('/goal resume '+key).get('error'))

    def test_cancel_invalidates_second_client_review(self):
        key=self.create()
        second=self.client()
        second.request('/goal resume '+key)
        token=second.request('/save '+key)['confirm_project']
        self.c.request('/cancel '+key)
        self.assertTrue(second.finish_project(token,True).get('error'))
        self.assertFalse(list((self.home/'Desktop').iterdir()))
    def test_reopen_must_check_directory(self):
        key=self.create()
        old=self.home/'Desktop'
        old.rename(self.home/'original')
        old.mkdir()
        second=self.client()
        self.assertTrue(second.request('/goal resume '+key).get('error'))
        self.assertFalse(second.request('save it').get('confirm_project'))

if __name__=='__main__':unittest.main()
