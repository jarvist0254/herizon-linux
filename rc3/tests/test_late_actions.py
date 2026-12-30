"""Cancellation must survive delayed dispatch, post-approval effects and stale UI callbacks."""
import os,threading,unittest
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
from li import rc_terminal
import test_draft_sessions

class LateActions(unittest.TestCase):
    client=test_draft_sessions.DraftSessions.client
    setUp=test_draft_sessions.DraftSessions.setUp
    create=test_draft_sessions.DraftSessions.create

    def test_queued_before_interrupt_does_not_start(self):
        old=self.c._revision
        self.c.cancel_pending()
        with patch('li.rc_project.publish_path') as write:
            r=self.c.request('write a Python word counter',expected_revision=old)
            write.assert_not_called()
            self.assertTrue(r['error'])
            self.assertEqual(r['code'],130)

    def test_failed_cancel_ipc_is_not_a_success(self):
        self.c._pending.add('unknown')
        with patch.object(self.ipc,'cancel',side_effect=OSError()) as f:
            r=self.c.request('/cancel')
            f.assert_called_once_with('unknown')
            self.assertTrue(r['error'])
            self.assertIn('not be acknowledged',r['answer'])

    def test_cancel_and_reissue_bind_new_forget_token(self):
        k=self.create()
        old=self.c.request('/forget main')['forget_token']
        self.c.cancel_pending()
        self.assertTrue(self.c.forget('main',old).get('error'))
        second=self.c.request('/forget main')['forget_token']
        last=self.c.request('/forget main')['forget_token']
        self.assertNotEqual(second,last)
        self.assertTrue(self.c.forget('main',second).get('error'))
        self.assertIn(k,self.client().request('/goals')['answer'])
        self.c.discard_forget(last)
        self.assertTrue(self.c.forget('main',last).get('error'))
        self.assertIn(k,self.client().request('/goals')['answer'])

    def test_close_forbids_pending_forget(self):
        self.create()
        token=self.c.request('/forget main')['forget_token']
        self.c.close()
        self.assertTrue(self.c.forget('main',token).get('error'))

    def test_sample_cancel_after_save(self):
        with patch.object(self.c,'_operation',return_value={'request_state':'complete','answer':'print(int(input()) * 2)\n'}):
            r=self.c.request('Write a Python script to double an integer')
        save=self.c.request('save it')['confirm_project']
        self.assertIn('saved_path',self.c.finish_project(save,True))
        self.assertIn('What sample',self.c.request('run it')['answer'])
        self.c.request('cancel')
        self.assertNotIn('confirm_project',self.c.request('23'))

    def test_ctrl_c_at_prompt_clears_review(self):
        self.create()
        token=self.c.request('save it')['confirm_project']
        session=rc_terminal.Session(self.c,SimpleNamespace(voice=False,approval='ask'),True)
        with patch('builtins.input',side_effect=[KeyboardInterrupt,EOFError]),patch('builtins.print'):
            session.loop()
        self.assertTrue(self.c.finish_project(token,True).get('error'))
        self.assertFalse(list((self.home/'Desktop').iterdir()))

    def test_ctrl_c_after_atomic_save_does_not_hide_receipt(self):
        key=self.create()
        token=self.c.request('save it')['confirm_project']
        session=rc_terminal.Session(self.c,SimpleNamespace(voice=False,approval='ask'),True)
        linked=threading.Event()
        go=threading.Event()
        real=os.link
        def link(*args,**kw):
            real(*args,**kw)
            linked.set()
            self.assertTrue(go.wait(4))
        import queue
        get=queue.Queue.get
        def interrupted(q,*args,**kw):
            if not go.is_set():
                self.assertTrue(linked.wait(4))
                go.set()
                raise KeyboardInterrupt
            return get(q,*args,**kw)
        with patch('os.link',link),patch('queue.Queue.get',interrupted),patch('builtins.print'):
            r=session._approved(lambda:self.c.finish_project(token,True))
        self.assertTrue(Path(r['saved_path']).is_file(),r)
        self.assertIn('Saved and verified',self.client().request('/goal resume '+key)['answer'])

    def test_negative_cancel_ack_is_not_a_success(self):
        self.c._pending.add('unavailable')
        with patch.object(self.ipc,'cancel',return_value={'state':'unavailable'}) as f:
            result=self.c.request('/cancel')
            f.assert_called_once_with('unavailable')
        self.assertTrue(result['error'])
        self.assertIn('not be acknowledged',result['answer'])

    def test_editor_picker_requires_explicit_inspection(self):
        from li.rc_voice_picker import draft,permitted
        self.assertEqual(draft('editor'),'/noca editor')
        self.assertTrue(permitted('inspect the editor menus','editor'))
        for text in ('editor','open the editor','do not inspect the editor menus','inspect and edit the editor menus'):
            self.assertFalse(permitted(text,'editor'))
        self.assertTrue(self.c.request('/noca editor',allow_project=False)['error'])
