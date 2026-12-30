"""Exercise the NOCA/native boundary without starting a process or using a display."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/opt/herizon'))
from li import rc_noca, rc_desktop as desk
from li.rc_voice_picker import dictation_safe, draft, permitted


class Routing(unittest.TestCase):
    def test_noca(self):
        for text, command in [
            ('NOCA', 'capabilities'), ('What is NOCA?', 'capabilities'),
            ('what can NOCA do?', 'capabilities'), ('Is NOCA installed?', 'status'),
            ('tell me NOCA status', 'status'), ('show NOCA diagnostics', 'diagnostics'),
            ('run the supported NOCA test workload', 'test'), ('NOCA test', 'test'),
            ('stop the current NOCA operation', 'cancel'), ('stop NOCA', 'cancel'),
        ]:
            self.assertEqual(desk.route(text), '/noca '+command, text)
        for text in ('never run NOCA test', 'NOCA open the editor', 'NOCA send this email',
                     'NOCA test and cancel', 'NOCA test\nrun', 'NOCA approve abc'):
            self.assertNotIn(desk.route(text), ('/noca test','/noca cancel','/desktop editor'))
        with patch.object(rc_noca, '_availability', return_value='Controller missing.'), \
             patch.object(rc_noca, '_run') as launch:
            r=rc_noca.query('capabilities')
            self.assertFalse(r['test_prerequisites_present'])
            for msg in ['Controller missing.', '/desktop active', '/desktop editor','/noca test']:
                self.assertIn(msg, r['answer'])
            self.assertFalse(rc_noca.query('status')['ok'])
            launch.assert_not_called()

    def test_desktop(self):
        for text in ['What window is active?', 'Which app is in focus?', 'show the active window',
                     'What is my current window?']:
            self.assertEqual(desk.route(text), '/desktop active')
        for text in ['Open the text editor', 'please start Mousepad', 'can you launch a text editor?']:
            self.assertEqual(desk.route(text), '/desktop editor')
        for text in ['do not open the text editor', 'open text editor with a file',
                     'open editor; shutdown', 'explain how to open the editor', '/plan open text editor',
                     'write a text editor', 'tell me about calculators', 'approve abc', 'yes']:
            self.assertNotEqual(desk.route(text), '/desktop editor')
        self.assertIsNone(desk.route('why is the sky blue?'))

    def test_record_is_not_approval(self):
        for text in ['yes','sure','ok','go ahead','yes please','Confirm!','/desktop approve abc',
                     'approve the desktop action','noca status','/noca test','clear context']:
            self.assertFalse(dictation_safe(text), text)
        for text in ['What is my name?', 'Open text editor','Which window is active?']:
            self.assertTrue(dictation_safe(text),text)
        self.assertEqual(draft('status'), '/noca status')
        self.assertTrue(permitted('show noca status','status'))
        for phrase,choice in [('what can NOCA do','capabilities'),('what is NOCA','capabilities'),
                              ('is NOCA available','status'),('check NOCA status','status')]:
            self.assertTrue(permitted(phrase,choice),phrase)
            self.assertFalse(permitted('do not '+phrase,choice))
            self.assertFalse(permitted(phrase,'test'))
        for phrase in ['please yes please', 'yes .', 'ok !', 'confirm?', 'approve', 'tell me NOCA status']:
            self.assertFalse(dictation_safe(phrase),phrase)
        self.assertFalse(permitted('never run the noca test','test'))


class Desktop(unittest.TestCase):
    def setUp(self):
        self.owner=Mock(_closed=False,_revision=1)
        self.owner.status.return_value=dict(ai_enabled=True,service_state='available',privacy_paused=False)
        self.client=self.owner.client
        self.desktop=desk.Desktop(self.owner)
        patcher=patch.object(desk,'_local_display',return_value=':0')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.identity=dict(kind='application',stable_id='editor',display_name='Text Editor',
                           identity_digest='a'*64)
        self.proposal=dict(proposal_id='1'*32,capability_id='apps.open',target=self.identity,
                           arguments={},precondition_digest='a'*64,effect_summary='Open Text Editor on this desktop',
                           privilege='Current user',expires_at_utc=(datetime.now(timezone.utc)+timedelta(seconds=60)).isoformat())
        self.client.request.return_value={'state':'accepted','request_id':'a'*32}
        self.client.wait.return_value={'state':'complete','payload':{'result':{'proposal':self.proposal}}}
        self.owner._operation.return_value=dict(request_state='complete',receipt_id='2'*32,receipt={
            'state':'observed','capability_id':'apps.open','target':self.identity.copy(),
            'before':{'identity_digest':'a'*64,'window_ids':[]},
            'after':{'window_id':'0x2001','pid':24,'activation':'new_window','identity_digest':'a'*64,
                     'executable_identity':'a'*64},'uncertainty':[],'recovery_options':[]})

    def preview(self):
        p=self.desktop.query('editor')
        self.assertEqual(p['state'],'review',p)
        self.assertIn('/desktop approve '+p['token'],p['answer'])
        self.assertTrue(self.desktop.pending)
        self.owner._operation.assert_not_called()
        return 'approve '+p['token']

    def test_already_open_matching_editor_is_not_launched_twice(self):
        from li.assistance_apps import WindowObservation
        token=self.preview()
        identity=self.desktop._pending[-1].target
        with patch('li.assistance_apps.RegisteredApps') as registered:
            apps=registered.return_value
            apps._inspect.return_value.identity=identity
            apps._enumerate.return_value=[WindowObservation('0x21',85,True,identity)]
            apps._window_process_unverified.return_value=False
            r=self.desktop.query(token)
            self.assertEqual(r['activation'],'already_active')
            self.assertIn('already active',r['answer'])
            self.assertIn('PID 85',r['answer'])
            self.owner._operation.assert_not_called()
            self.client.cancel.assert_called_once_with('a'*32)
            self.assertFalse(self.desktop.query(token)['ok'])

    def test_active_unrelated_app_is_not_a_success(self):
        from li.assistance_apps import WindowObservation
        token=self.preview()
        identity=self.desktop._pending[-1].target
        with patch('li.assistance_apps.RegisteredApps') as registered:
            apps=registered.return_value
            apps._inspect.return_value.identity=identity
            apps._enumerate.return_value=[WindowObservation('0x21',85,True,None)]
            self.owner._operation.return_value={}
            self.assertFalse(self.desktop.query(token)['ok'])
            self.owner._operation.assert_called_once()

    def test_receipt(self):
        token=self.preview()
        r=self.desktop.query(token)
        self.assertTrue(r['ok'],r)
        self.assertIn('0x2001',r['answer'])
        self.assertIn('PID 24',r['answer'])
        self.owner._operation.assert_called_once_with('confirm',{'proposal_id':'1'*32})
        self.assertFalse(self.desktop.query(token)['ok'])

    def test_missing_receipt_evidence(self):
        for key in ('pid','window_id','activation','executable_identity'):
            with self.subTest(key=key):
                self.owner._operation.reset_mock()
                with patch.dict(self.owner._operation.return_value['receipt']['after'],{key:None}):
                    self.assertFalse(self.desktop.query(self.preview())['ok'])

    def test_cancel(self):
        token=self.preview()
        self.assertTrue(self.desktop.cancel())
        self.client.cancel.assert_called_once_with('a'*32)
        self.assertFalse(self.desktop.query(token)['ok'])
        self.owner._operation.assert_not_called()

    def test_wrong_and_expired_token(self):
        token=self.preview()
        self.assertFalse(self.desktop.query(token+'0')['ok'])
        self.assertFalse(self.desktop.query(token)['ok'])
        token=self.preview()
        with patch.object(desk.time,'monotonic',return_value=10**12):
            self.assertFalse(self.desktop.query(token)['ok'])
        self.owner._operation.assert_not_called()

    def test_context_and_policy(self):
        for key,new in [('_revision',2),('_closed',True),('client',Mock())]:
            token=self.preview()
            with patch.object(self.owner,key,new):
                self.assertFalse(self.desktop.query(token)['ok'])
        token=self.preview()
        self.owner.status.return_value['ai_enabled']=False
        self.assertFalse(self.desktop.query(token)['ok'])
        self.assertFalse(self.desktop.query('active')['ok'])
        self.owner._operation.assert_not_called()

    def test_wrong_proposal(self):
        self.proposal['target']['stable_id']='terminal'
        self.assertFalse(self.desktop.query('editor')['ok'])
        self.assertFalse(self.desktop.pending)
        self.owner._operation.assert_not_called()

    def test_client_replacement_during_policy_recheck(self):
        token=self.preview()
        def switch():
            self.owner.client=Mock()
            return dict(ai_enabled=True,privacy_paused=False,service_state='available')
        self.owner.status.side_effect=switch
        self.assertFalse(self.desktop.query(token)['ok'])
        self.owner._operation.assert_not_called()

    def test_uncertain_launch(self):
        token=self.preview()
        self.owner._operation.return_value['request_state']='error'
        self.assertEqual(self.desktop.query(token)['state'],'uncertain')
        self.assertFalse(self.desktop.query(token)['ok'])

    def test_activation_evidence(self):
        token=self.preview()
        r=self.owner._operation.return_value['receipt']
        r['after']['activation']='existing_window_became_active'
        r['before'].update(active_window_id='0x2000',window_ids=['0x2001'])
        self.assertIn('Activated',self.desktop.query(token)['answer'])
        self.owner._operation.reset_mock()
        r['before']['active_window_id']='0x2001'
        self.assertFalse(self.desktop.query(self.preview())['ok'])

    def test_tampered_preview(self):
        for fields in (dict(arguments={'filename':'anything'}),dict(precondition_digest='0'*64),
                       dict(privilege='root'),dict(capability_id='files.open')):
            with patch.dict(self.proposal, fields):
                self.assertFalse(self.desktop.query('editor')['ok'])
                self.assertFalse(self.desktop.pending)
        self.owner._operation.assert_not_called()

    def test_denials(self):
        for arg in ('calculator','unknown','editor /etc/passwd','approve x','yes','editor; id'):
            self.assertFalse(self.desktop.query(arg)['ok'])
        self.client.request.assert_not_called()
        self.owner._operation.assert_not_called()

    def test_active(self):
        win=SimpleNamespace(window_id='0x17',pid=481,active=True,title='private words')
        with patch.object(desk,'_windows',return_value=[win]), \
             patch.object(desk,'_process_name',return_value='mousepad'):
            result=self.desktop.query('active')
            self.assertTrue(result['ok'],result)
            self.assertIn('mousepad',result['answer'])
            self.assertIn('PID 481',result['answer'])
            self.assertNotIn('private words',str(result))
            win.active=False
            self.assertFalse(self.desktop.query('active')['ok'])
        self.client.request.assert_not_called()


if __name__=='__main__':
    unittest.main()
