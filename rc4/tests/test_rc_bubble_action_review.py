"""Offscreen review controls with synthetic proposals and no desktop effects."""
import os
import sys
from pathlib import Path
import tempfile
import threading
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')

try:
    from PySide6.QtCore import QTimer, QPoint
    from PySide6.QtWidgets import QApplication, QCheckBox, QDialogButtonBox
    from li.assistance_chooser import AssistanceChooser
    from li.desktop_bubble import DesktopBubble
    from li.os_assistance_protocol import Proposal,TargetIdentity
except ImportError:
    QApplication=None


class FakeController:
    def __init__(self):
        self.preferences=SimpleNamespace(load=lambda:SimpleNamespace(chat_show=False,privacy_paused=False,
            retain_conversations=False,retain_receipts=False))
        self.executed=[];self.cancelled=[];self.begin_cancel_calls=0
    def status(self):return {'core_enabled':True,'privacy_paused':False,'service_state':'available'}
    def execute(self,ident):
        self.executed.append(ident)
        return {'state':'observed','message':'The selected action was observed.',
                'receipt':{'state':'observed'},'actions':[]}
    def cancel_proposal(self,ident):self.cancelled.append(ident);return {'state':'cancelled'}
    def cancel_pending(self):return {'state':'cancelled'}
    def begin_cancel(self):
        self.begin_cancel_calls+=1
        return self.cancel_pending
    def close(self):pass


def action(ident,label):
    target=TargetIdentity('app',ident,label,'digest')
    proposal=Proposal(ident,'apps.open',target,{},'digest','Open the selected application',
                      'current user','2099-01-01T00:00:00Z')
    return {'id':ident,'label':label,'proposal':proposal}


@unittest.skipIf(QApplication is None,'PySide6 is not installed')
class BubbleActionReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        home=Path(temporary.name)
        environment=patch.dict(os.environ,HOME=str(home),USERPROFILE=str(home),
                               XDG_CONFIG_HOME=str(home/'config'),XDG_STATE_HOME=str(home/'state'),
                               XDG_RUNTIME_DIR=str(home/'runtime'))
        environment.start();self.addCleanup(environment.stop)
        self.controller=FakeController()
        with patch.object(DesktopBubble,'_start_job',return_value=0):
            self.view=DesktopBubble(self.controller,state_dir=home/'state')
        self.view._apply_status(self.controller.status())
        self.view.show();self.app.processEvents()
        self.jobs=[]
        def enqueue(kind,operation):
            self.jobs.append((kind,operation))
            job=len(self.jobs)
            self.view._job_epochs[job]=(dict(self.view._preference_epochs),self.view._history_epoch)
            return job
        self.job_patch=patch.object(self.view,'_start_job',side_effect=enqueue)
        self.job_patch.start();self.addCleanup(self.job_patch.stop)
        self.addCleanup(self.cleanup_view)

    def cleanup_view(self):
        self.view._theme_timer.stop();self.view._startup_status_timer.stop()
        self.view.bubble.hide();self.view.hide();self.view.deleteLater();self.app.processEvents()

    def button(self):return self.view.actions_layout.itemAt(0).widget()

    def pump_until(self,predicate):
        deadline=time.monotonic()+2
        while not predicate() and time.monotonic()<deadline:
            self.app.processEvents();threading.Event().wait(.005)
        self.app.processEvents()
        self.assertTrue(predicate())

    def test_final_local_model_answer_has_inline_provenance_without_changing_answer(self):
        from li.rc_trace import describe
        answer='  Synthetic answer · réponse 🌍\n'
        result={'answer':answer,'state':'advisory','error':False,
                'heads':{'route':'local_model','generated':True},'citations':['source.txt'],'actions':[]}
        self.view._show_response(result)
        visible=self.view.transcript.toPlainText()
        self.assertIn('Herizon: Local AI · Unverified / IA locale · Non vérifié\nSynthetic answer · réponse 🌍',visible)
        self.assertIn('Sources: source.txt',visible)
        self.assertEqual(answer,result['answer'])
        self.assertEqual(answer,self.view.voice.last)
        self.assertIn('Answer source: Local Qwen model',describe(result,False,0))

    def test_provenance_uses_same_source_precedence_as_trace(self):
        from li.rc_trace import describe
        for heads,marked in (({'route':'local_model'},True),
                             ({'source':'local_model','route':'documents'},True),
                             ({'source':'reference','route':'local_model'},False),
                             ({'source':{'label':'local_model'},'route':'local_model'},False),
                             ({'route':{'label':'local_model','decision':'CANDIDATE'}},False)):
            with self.subTest(heads=heads):
                self.view.transcript.clear()
                result={'answer':'A synthetic answer.','heads':heads,'state':'advisory'}
                self.view._show_response(result)
                self.assertEqual(marked,'Local AI · Unverified' in self.view.transcript.toPlainText())
                self.assertEqual(marked,'Answer source: Local Qwen model' in describe(result,False,0))

    def test_nonmodel_errors_and_history_without_metadata_are_unchanged(self):
        for heads in ({'route':route} for route in ('documents','local_answers','manual','action_guard',
                      'policy_guard','uncertainty','observation_ack','product_identity','command')):
            with self.subTest(heads=heads):
                self.view.transcript.clear()
                self.view._show_response({'answer':'Synthetic result','heads':heads,'state':'advisory'})
                self.assertEqual('Herizon: Synthetic result',self.view.transcript.toPlainText())
        self.view.transcript.clear()
        self.view._show_response({'answer':'Unavailable','heads':{'route':'local_model'},'error':True,'state':'error'})
        self.assertEqual('Herizon: Unavailable',self.view.transcript.toPlainText())
        self.view._handle_session({'clear_view':True,'history':[{'speaker':'Herizon','text':'Restored answer'}]})
        self.assertEqual('Herizon: Restored answer',self.view.transcript.toPlainText())

    def test_streaming_final_replaces_deltas_with_one_label_and_keeps_receipt(self):
        self.view._active_request=self.view._inflight_request=77
        self.view._request_generation=self.view._generation
        self.view._job_epochs[77]=(dict(self.view._preference_epochs),self.view._history_epoch)
        self.view._turn+=1
        self.view._append('You','Question 🌍')
        self.view._stream_delta(self.view._turn,'partial 🍋')
        self.view._append('Action receipt','observed 🌟')
        self.view._stream_delta(self.view._turn,' continuation')
        result={'answer':'Final answer 🌊','heads':{'route':'local_model','generated':True},'state':'advisory'}
        self.view._job_done(77,'request',result,None)
        visible=self.view.transcript.toPlainText()
        self.assertIn('Action receipt: observed 🌟',visible)
        self.assertIn('Local AI · Unverified / IA locale · Non vérifié\nFinal answer 🌊',visible)
        self.assertEqual(1,visible.count('Local AI · Unverified'))
        self.assertNotIn('partial 🍋',visible)
        self.assertNotIn('continuation',visible)
        self.assertEqual('Final answer 🌊',self.view.voice.last)

    def test_real_async_stream_labels_only_the_final_model_response(self):
        self.job_patch.stop()
        self.controller.session_id='main'
        started=threading.Event();finish=threading.Event()
        answer='Final local response 🌊'
        def request(_text,on_delta=None,**_kwargs):
            on_delta('partial model text 🍋');started.set();finish.wait(3)
            return {'answer':answer,'heads':{'route':'local_model','generated':True},'state':'advisory'}
        try:
            with patch.object(self.controller,'request',side_effect=request,create=True), \
                 patch.dict(sys.modules,{'fcntl':ModuleType('fcntl')}):
                self.view.entry.setPlainText('What happens to a frozen lake?');self.view._send()
                self.assertTrue(started.wait(1))
                self.pump_until(lambda:'partial model text 🍋' in self.view.transcript.toPlainText())
                self.assertNotIn('Local AI · Unverified',self.view.transcript.toPlainText())
                finish.set();self.pump_until(lambda:self.view._inflight_request is None)
        finally:
            finish.set()
        visible=self.view.transcript.toPlainText()
        self.assertIn('Local AI · Unverified / IA locale · Non vérifié\n'+answer,visible)
        self.assertEqual(1,visible.count('Local AI · Unverified'))
        self.assertNotIn('partial model text 🍋',visible)
        self.assertEqual(answer,self.view.voice.last)

    def test_approved_review_disappears_before_dispatch_and_cannot_be_reused(self):
        self.view._show_actions([action('first','Review Text Editor')])
        button=self.button()
        self.assertFalse(self.view.actions_frame.isHidden())
        with patch.object(AssistanceChooser,'confirm',return_value=True) as confirm:
            button.click()
            self.assertTrue(self.view.actions_frame.isHidden())
            self.assertEqual(0,self.view.actions_layout.count())
            self.assertEqual(1,len(self.jobs));self.assertEqual('action',self.jobs[0][0])
            button.click()
        self.assertEqual(1,confirm.call_count);self.assertEqual(1,len(self.jobs))
        result=self.jobs[0][1]()
        self.view._job_done(1,'action',result,None)
        self.assertEqual(['first'],self.controller.executed)
        self.assertIn('Action receipt',self.view.transcript.toPlainText())
        self.assertIn('observed',self.view.transcript.toPlainText())
        self.assertTrue(self.view.actions_frame.isHidden())

    def test_real_async_action_completion_shows_receipt_once(self):
        self.job_patch.stop()
        self.view._show_actions([action('first','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().click()
        self.pump_until(lambda:'Action receipt' in self.view.transcript.toPlainText())
        self.assertEqual(['first'],self.controller.executed)
        self.assertTrue(self.view.actions_frame.isHidden())

    def test_real_async_global_cancel_blocks_new_review_until_acknowledged(self):
        self.job_patch.stop()
        entered=threading.Event();release=threading.Event()
        original_cancel=self.controller.cancel_proposal
        def slow_cancel(ident):
            entered.set();release.wait(2)
            return original_cancel(ident)
        self.view._show_actions([action('old','Review Text Editor')])
        try:
            with patch.object(self.controller,'cancel_proposal',side_effect=slow_cancel):
                with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
                self.assertTrue(entered.wait(1))
                self.view._show_actions([action('fresh','Review Fresh')])
                self.assertTrue(self.view.actions_frame.isHidden())
                release.set()
                self.pump_until(lambda:not self.view._preview_cancel_pending)
        finally:
            release.set()
        self.view._show_actions([action('fresh','Review Fresh')])
        self.assertEqual('Review Fresh',self.button().text())

    def test_cancel_keeps_existing_cancellation_behavior(self):
        self.view._show_actions([action('cancelled','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        self.assertEqual(['preview_cancel'],[kind for kind,_ in self.jobs])
        result=self.jobs[0][1]()
        self.view._job_done(1,'preview_cancel',result,None)
        self.assertEqual(['cancelled'],self.controller.cancelled)
        self.assertEqual([],self.controller.executed)
        self.assertTrue(self.view.actions_frame.isHidden())

    def test_cancel_then_fresh_review_approves_once(self):
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        result=self.jobs[0][1]()
        self.view._job_done(1,'preview_cancel',result,None)
        self.view._show_actions([action('fresh','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().click()
        self.assertTrue(self.view.actions_frame.isHidden())
        result=self.jobs[1][1]()
        self.view._job_done(2,'action',result,None)
        self.assertEqual(['old'],self.controller.cancelled)
        self.assertEqual(['fresh'],self.controller.executed)
        self.assertIn('observed',self.view.transcript.toPlainText())

    def test_replaced_review_is_not_submitted_after_dialog_returns(self):
        self.view._show_actions([action('old','Review Text Editor')])
        def replace(_chooser,_proposal):
            self.view._show_actions([action('fresh','Review Fresh')])
            return True
        with patch.object(AssistanceChooser,'confirm',autospec=True,side_effect=replace):self.button().click()
        self.assertEqual([],self.jobs)
        self.assertEqual([],self.controller.executed)
        self.assertEqual('Review Fresh',self.button().text())

    def test_replaced_review_cancel_does_not_cancel_or_clear_new_review(self):
        self.view._show_actions([action('old','Review Text Editor')])
        def replace(_chooser,_proposal):
            self.view._show_actions([action('fresh','Review Fresh')])
            self.view.state_label.setText('Fresh status')
            return False
        with patch.object(AssistanceChooser,'confirm',autospec=True,side_effect=replace):self.button().click()
        self.assertEqual([],self.jobs);self.assertEqual([],self.controller.cancelled)
        self.assertEqual('Review Fresh',self.button().text())
        self.assertEqual('Fresh status',self.view.state_label.text())

    def test_global_cancel_clears_siblings_and_blocks_new_reviews_until_settled(self):
        self.view._show_actions([action('first','Review Text Editor'),action('second','Review Other')])
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().menu().actions()[0].trigger()
        self.assertTrue(self.view.actions_frame.isHidden())
        self.view._show_actions([action('fresh','Review Fresh')])
        self.assertTrue(self.view.actions_frame.isHidden())
        self.view.entry.setPlainText('synthetic question');self.view._send()
        self.assertEqual(['preview_cancel'],[kind for kind,_ in self.jobs])
        result=self.jobs[0][1]()
        self.view._job_done(1,'preview_cancel',result,None)
        self.view._show_actions([action('fresh','Review Fresh')])
        self.assertEqual('Review Fresh',self.button().text())
        self.assertEqual(['first'],self.controller.cancelled)

    def test_queued_cancel_does_not_fire_after_shutdown(self):
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        self.view._shutdown_client()
        result=self.jobs[0][1]()
        self.assertEqual('skipped',result['state'])
        self.assertEqual([],self.controller.cancelled)

    def test_approval_preserves_other_review_choices_and_later_receipt(self):
        self.view._show_actions([action('first','Review Text Editor'),action('second','Review Other')])
        menu=self.button().menu()
        self.assertEqual(2,len(menu.actions()))
        with patch.object(AssistanceChooser,'confirm',return_value=True):menu.actions()[0].trigger()
        self.assertEqual('Review Other',self.button().text())
        self.assertEqual(1,len(self.jobs))
        result=self.jobs[0][1]()
        self.view._job_done(1,'action',result,None)
        self.assertEqual('Review Other',self.button().text())
        self.assertIn('observed',self.view.transcript.toPlainText())

    def test_late_result_does_not_remove_a_fresh_review(self):
        self.view._show_actions([action('first','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().click()
        result=self.jobs[0][1]()
        self.view._show_actions([action('fresh','Review Fresh')])
        self.view.state_label.setText('Fresh review available')
        self.view._job_done(1,'action',result,None)
        self.assertEqual('Review Fresh',self.button().text())
        self.assertIn('Action receipt',self.view.transcript.toPlainText())
        self.assertEqual('Fresh review available',self.view.state_label.accessibleName())

    def test_pause_during_dialog_clears_review_and_never_dispatches(self):
        self.view._show_actions([action('old','Review Text Editor')])
        def pause(_chooser,_proposal):
            self.view._set_paused(True)
            return True
        with patch.object(AssistanceChooser,'confirm',autospec=True,side_effect=pause):self.button().click()
        self.assertTrue(self.view.actions_frame.isHidden())
        self.assertNotIn('action',[kind for kind,_ in self.jobs])
        self.assertEqual([],self.controller.executed)

    def test_deletion_during_cancelled_dialog_preserves_deletion_status(self):
        self.view._show_actions([action('old','Review Text Editor')])
        def delete(_chooser,_proposal):
            self.view._privacy_chat_deleted()
            return False
        with patch.object(AssistanceChooser,'confirm',autospec=True,side_effect=delete):self.button().click()
        self.assertTrue(self.view.actions_frame.isHidden());self.assertEqual([],self.jobs)
        self.assertEqual('Saved chat history deleted',self.view.state_label.accessibleName())

    def test_shutdown_during_dialog_never_dispatches_approval_or_cancel(self):
        self.view._show_actions([action('old','Review Text Editor')])
        def shutdown(_chooser,_proposal):
            self.view._shutdown_client()
            return False
        with patch.object(AssistanceChooser,'confirm',autospec=True,side_effect=shutdown):self.button().click()
        self.assertTrue(self.view.actions_frame.isHidden());self.assertEqual([],self.jobs)
        self.assertEqual([],self.controller.cancelled);self.assertEqual([],self.controller.executed)

    def test_status_and_retention_resets_clear_reviews(self):
        for status in ({'core_enabled':False}, {'privacy_paused':True}, {'service_state':'unavailable'}):
            with self.subTest(status=status):
                self.view._apply_status({'core_enabled':True,'privacy_paused':False,'service_state':'available'})
                self.view._show_actions([action('old','Review Text Editor')])
                self.view._apply_status(status)
                self.assertTrue(self.view.actions_frame.isHidden())
        self.view._apply_status({'core_enabled':True,'privacy_paused':False,'service_state':'available'})
        self.view._show_actions([action('old','Review Text Editor')])
        self.view._update_retention_view(True,False)
        self.assertTrue(self.view.actions_frame.isHidden())

    def test_late_receipt_after_delete_does_not_enter_new_view(self):
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().click()
        result=self.jobs[0][1]()
        self.view._privacy_chat_deleted()
        self.view._job_done(1,'action',result,None)
        self.assertNotIn('Action receipt',self.view.transcript.toPlainText())
        self.assertEqual('Saved chat history deleted',self.view.state_label.accessibleName())

    def test_pause_before_queued_action_prevents_dispatch_and_stale_receipt(self):
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().click()
        self.view._set_paused(True)
        self.assertEqual(1,self.controller.begin_cancel_calls)
        result=self.jobs[0][1]()
        self.view._job_done(1,'action',result,None)
        self.assertEqual([],self.controller.executed)
        self.assertNotIn('Action receipt',self.view.transcript.toPlainText())
        self.assertEqual('Pausing local assistance…',self.view.state_label.accessibleName())

    def test_completed_action_receipt_after_pause_and_resume_is_not_replayed(self):
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().click()
        result=self.jobs[0][1]()
        self.view._set_paused(True)
        self.view._pending_preferences.pop('privacy_paused',None)
        self.view._apply_status({'core_enabled':True,'privacy_paused':False,'service_state':'available'})
        self.view._job_done(1,'action',result,None)
        self.assertEqual(['old'],self.controller.executed)
        self.assertNotIn('Action receipt',self.view.transcript.toPlainText())

    def test_same_session_receipt_survives_other_review_cancellation(self):
        self.view._show_actions([action('first','Review Text Editor'),action('second','Review Other')])
        with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().menu().actions()[0].trigger()
        result=self.jobs[0][1]()
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        self.view._job_done(1,'action',result,None)
        self.assertTrue(self.view._preview_cancel_pending)
        self.assertIn('Action receipt',self.view.transcript.toPlainText())
        self.assertEqual('Finishing action cancellation…',self.view.state_label.accessibleName())

    def test_retention_toggle_does_not_drop_queued_backend_cancellation(self):
        self.view.entry.setPlainText('synthetic question')
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        self.assertFalse(self.view.send_button.isEnabled())
        self.view._update_retention_view(True,False)
        self.view.state_label.setText('Privacy choices saved')
        result=self.jobs[0][1]()
        self.assertEqual(['old'],self.controller.cancelled)
        self.view._job_done(1,'preview_cancel',result,None)
        self.assertFalse(self.view._preview_cancel_pending)
        self.assertTrue(self.view.send_button.isEnabled())
        self.assertEqual('Privacy choices saved',self.view.state_label.accessibleName())

    def test_cancel_completion_does_not_overwrite_an_active_request_status(self):
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        result=self.jobs[0][1]()
        self.view._active_request=99
        self.view.state_label.setText('New work in progress')
        self.view._job_done(1,'preview_cancel',result,None)
        self.assertFalse(self.view._preview_cancel_pending)
        self.assertEqual('New work in progress',self.view.state_label.accessibleName())

    def test_cancel_completion_after_deletion_does_not_overwrite_new_status(self):
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        result=self.jobs[0][1]()
        self.view._privacy_chat_deleted()
        self.view._job_done(1,'preview_cancel',result,None)
        self.assertFalse(self.view._preview_cancel_pending)
        self.assertEqual('Saved chat history deleted',self.view.state_label.accessibleName())

    def test_cancel_completion_after_clear_view_preserves_new_status(self):
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        result=self.jobs[0][1]()
        self.view._handle_session({'clear_view':True,'message':'View cleared'})
        self.view._job_done(1,'preview_cancel',result,None)
        self.assertFalse(self.view._preview_cancel_pending)
        self.assertEqual('View cleared',self.view.state_label.accessibleName())

    def test_skipped_cancel_after_pause_resume_does_not_replace_status(self):
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        self.view._set_paused(True)
        result=self.jobs[0][1]()
        self.view._pending_preferences.pop('privacy_paused',None)
        self.view._apply_status({'core_enabled':True,'privacy_paused':False,'service_state':'available'})
        self.view.state_label.setText('Ready again')
        self.view._job_done(1,'preview_cancel',result,None)
        self.assertFalse(self.view._preview_cancel_pending)
        self.assertEqual('Ready again',self.view.state_label.accessibleName())

    def test_queued_sibling_does_not_dispatch_after_global_cancel_settles(self):
        self.view._show_actions([action('first','Review Text Editor'),action('second','Review Other')])
        with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().menu().actions()[0].trigger()
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        result=self.jobs[1][1]()
        self.view._job_done(2,'preview_cancel',result,None)
        self.assertEqual('Action review cancelled',self.view.state_label.accessibleName())
        skipped=self.jobs[0][1]()
        self.view._job_done(1,'action',skipped,None)
        self.assertEqual([],self.controller.executed)
        self.assertEqual('Action review cancelled',self.view.state_label.accessibleName())

    def test_dispatched_receipt_after_global_cancel_is_still_visible(self):
        self.view._show_actions([action('first','Review Text Editor'),action('second','Review Other')])
        with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().menu().actions()[0].trigger()
        receipt=self.jobs[0][1]()
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        cancelled=self.jobs[1][1]()
        self.view._job_done(2,'preview_cancel',cancelled,None)
        self.view._job_done(1,'action',receipt,None)
        self.assertEqual(['first'],self.controller.executed)
        self.assertIn('Action receipt',self.view.transcript.toPlainText())
        self.assertEqual('Action review cancelled',self.view.state_label.accessibleName())

    def test_real_async_queued_sibling_stays_cancelled_after_cancel_settles(self):
        self.job_patch.stop()
        entered=threading.Event();release=threading.Event()
        start_job=self.view._start_job
        def delayed_start(kind,operation):
            if kind=='action':
                def delayed():
                    entered.set();release.wait(2)
                    return operation()
                return start_job(kind,delayed)
            return start_job(kind,operation)
        self.view._show_actions([action('first','Review Text Editor'),action('second','Review Other')])
        try:
            with patch.object(self.view,'_start_job',side_effect=delayed_start):
                with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().menu().actions()[0].trigger()
                self.assertTrue(entered.wait(1))
                with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
                self.pump_until(lambda:not self.view._preview_cancel_pending)
                release.set()
                self.pump_until(lambda:not self.view._action_job_cancel_epochs)
        finally:release.set()
        self.assertEqual([],self.controller.executed)
        self.assertEqual('Action review cancelled',self.view.state_label.accessibleName())

    def test_real_async_dispatched_receipt_survives_later_global_cancel(self):
        self.job_patch.stop()
        entered=threading.Event();release=threading.Event()
        def execute(ident):
            self.controller.executed.append(ident);entered.set();release.wait(2)
            return {'state':'observed','message':'Observed','receipt':{'state':'observed'}}
        self.view._show_actions([action('first','Review Text Editor'),action('second','Review Other')])
        try:
            with patch.object(self.controller,'execute',side_effect=execute):
                with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().menu().actions()[0].trigger()
                self.assertTrue(entered.wait(1))
                with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
                self.pump_until(lambda:not self.view._preview_cancel_pending)
                release.set()
                self.pump_until(lambda:'Action receipt' in self.view.transcript.toPlainText())
        finally:release.set()
        self.assertEqual(['first'],self.controller.executed)
        self.assertEqual('Action review cancelled',self.view.state_label.accessibleName())

    def test_cancel_without_backend_method_still_blocks_queued_sibling(self):
        self.view._show_actions([action('first','Review Text Editor'),action('second','Review Other')])
        with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().menu().actions()[0].trigger()
        self.controller.cancel_proposal=None
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        skipped=self.jobs[0][1]()
        self.view._job_done(1,'action',skipped,None)
        self.assertEqual([],self.controller.executed)
        self.assertEqual('Action review closed. Request a new plan.',self.view.state_label.accessibleName())

    def test_initialize_error_invalidates_review_and_old_receipt_after_recovery(self):
        self.view._show_actions([action('first','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().click()
        receipt=self.jobs[0][1]()
        self.view._show_actions([action('fresh','Review Fresh')])
        generation=self.view._generation
        self.view._job_done(999,'initialize',None,RuntimeError('synthetic unavailable'))
        self.assertTrue(self.view.actions_frame.isHidden())
        self.assertGreater(self.view._generation,generation)
        self.view._apply_status(self.controller.status())
        self.view._job_done(1,'action',receipt,None)
        self.assertNotIn('Action receipt',self.view.transcript.toPlainText())

    def test_initialize_outage_during_modal_cannot_cancel_or_approve_after_recovery(self):
        self.view._show_actions([action('old','Review Text Editor')])
        def outage(_chooser,_proposal):
            self.view._job_done(999,'initialize',None,RuntimeError('synthetic unavailable'))
            self.view._apply_status(self.controller.status())
            return True
        with patch.object(AssistanceChooser,'confirm',autospec=True,side_effect=outage):self.button().click()
        self.assertTrue(self.view.actions_frame.isHidden())
        self.assertEqual([],self.jobs);self.assertEqual([],self.controller.executed)
        self.assertEqual([],self.controller.cancelled)

    def test_equal_replacement_invalidates_old_chooser_for_both_outcomes(self):
        for approved in (True,False):
            with self.subTest(approved=approved):
                original=action('same','Review Text Editor')
                self.view._show_actions([original])
                def replace(_chooser,_proposal):
                    self.view._show_actions([action('same','Review Text Editor'),action('other','Review Other')])
                    self.view.state_label.setText('Fresh status')
                    return approved
                with patch.object(AssistanceChooser,'confirm',autospec=True,side_effect=replace):self.button().click()
                self.assertEqual([],self.jobs)
                self.assertEqual([],self.controller.cancelled);self.assertEqual([],self.controller.executed)
                self.assertEqual(2,len(self.button().menu().actions()))
                self.assertEqual('Fresh status',self.view.state_label.accessibleName())

    def test_real_cancel_completion_preserves_newer_privacy_status_and_refresh(self):
        self.job_patch.stop()
        for failure in (False, True):
            with self.subTest(failure=failure):
                entered=threading.Event();release=threading.Event()
                def cancel(ident):
                    entered.set();release.wait(2)
                    return {'state':'cancelled'}
                def save(conversations,receipts):
                    if failure:raise OSError('synthetic')
                self.view.entry.setPlainText('synthetic question')
                self.view._show_actions([action('old','Review Text Editor')])
                try:
                    with patch.object(self.controller,'cancel_proposal',side_effect=cancel), \
                         patch.object(self.controller,'set_retention_choices',side_effect=save,create=True):
                        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
                        self.assertTrue(entered.wait(1))
                        self.view._apply_status(self.controller.status())
                        self.assertEqual('Finishing action cancellation…',self.view.state_label.accessibleName())
                        def choose():
                            dialog=self.app.activeModalWidget()
                            dialog.findChild(QCheckBox,'retainReceipts').setChecked(True)
                            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Apply).click()
                            if failure:dialog.reject()
                        QTimer.singleShot(0,choose)
                        self.view._open_privacy_settings()
                        expected=('Privacy choices could not be saved (OSError)' if failure else 'Privacy choices saved')
                        self.assertEqual(expected,self.view.state_label.accessibleName())
                        release.set();self.pump_until(lambda:not self.view._preview_cancel_pending)
                        self.assertEqual(expected,self.view.state_label.accessibleName())
                        self.assertTrue(self.view.send_button.isEnabled())
                finally:release.set()

    def test_real_cancel_completion_preserves_failed_visibility_and_theme_status(self):
        self.job_patch.stop()
        for change in ('visibility','theme'):
            with self.subTest(change=change):
                entered=threading.Event();release=threading.Event()
                def cancel(ident):
                    entered.set();release.wait(2)
                    return {'state':'cancelled'}
                self.view.entry.setPlainText('synthetic question')
                self.view._show_actions([action('old','Review Text Editor')])
                try:
                    with patch.object(self.controller,'cancel_proposal',side_effect=cancel):
                        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
                        self.assertTrue(entered.wait(1))
                        if change=='visibility':
                            with patch.object(self.controller,'set_chat_show',side_effect=TimeoutError(),create=True), \
                                 patch.object(self.view,'_queue_initialize',return_value=False):
                                self.view._set_chat_show(True)
                                self.pump_until(lambda:'Choice could not be applied:' in self.view.state_label.accessibleName())
                            expected='Choice could not be applied: TimeoutError'
                        else:
                            with patch('subprocess.run'),patch.object(self.view,'_sync_theme'):
                                self.view._switch_desktop_theme('dark')
                            expected='Switched desktop and Herizon theme to dark'
                        self.assertEqual(expected,self.view.state_label.accessibleName())
                        release.set();self.pump_until(lambda:not self.view._preview_cancel_pending)
                        self.assertEqual(expected,self.view.state_label.accessibleName())
                        self.assertTrue(self.view.send_button.isEnabled())
                finally:release.set()

    def test_empty_exception_during_real_initialize_invalidates_both_dialog_outcomes(self):
        self.job_patch.stop()
        for approved in (True,False):
            with self.subTest(approved=approved):
                self.view._apply_status(self.controller.status())
                self.view._show_actions([action('same','Review Text Editor')])
                observed=[]
                def outage(_chooser,_proposal):
                    with patch.object(self.controller,'status',side_effect=TimeoutError()):
                        self.view._start_job('initialize',self.controller.status)
                        self.pump_until(lambda:not self.view._enabled)
                        observed.append(not self.view._enabled)
                    self.view._apply_status(self.controller.status())
                    self.view._show_actions([action('same','Review Text Editor')])
                    return approved
                with patch.object(AssistanceChooser,'confirm',autospec=True,side_effect=outage):self.button().click()
                self.assertEqual([True],observed)
                self.assertEqual([],self.controller.executed)
                self.assertEqual([],self.controller.cancelled)
                self.assertEqual('Review Text Editor',self.button().text())

    def test_invalid_status_result_is_unavailable(self):
        self.job_patch.stop()
        for result in (None, {}, 'invalid', {'service_state': []},
                       {'service_state':'available','privacy_paused':'false'}):
            with self.subTest(result=result):
                self.view._apply_status(self.controller.status())
                self.view._show_actions([action('old','Review Text Editor')])
                self.view._start_job('initialize',lambda:result)
                self.pump_until(lambda:not self.view._enabled)
                self.assertTrue(self.view.actions_frame.isHidden())
                self.assertIn('unavailable',self.view.state_label.accessibleName().casefold())

    def test_empty_exception_from_real_action_reports_failure(self):
        self.job_patch.stop()
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(self.controller,'execute',side_effect=TimeoutError()):
            with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().click()
            self.pump_until(lambda:'Action failed:' in self.view.state_label.accessibleName())
        self.assertEqual('Action failed: TimeoutError',self.view.state_label.accessibleName())

    def test_old_menu_and_single_button_callbacks_cannot_open_equal_replacement(self):
        for multiple in (False,True):
            with self.subTest(multiple=multiple):
                old=[action('same','Review Text Editor')]
                if multiple:old.append(action('other','Review Other'))
                self.view._show_actions(old)
                button=self.button();menu=button.menu()
                if multiple:
                    item=menu.actions()[0]
                    menu.popup(QPoint(20,20));self.app.processEvents()
                self.view._show_actions([action('same','Review Text Editor'),action('new','Review New')])
                with patch.object(AssistanceChooser,'confirm') as confirm:
                    if multiple:
                        self.assertFalse(menu.isVisible())
                        self.assertFalse(item.isEnabled())
                        item.triggered.emit()
                    else:button.clicked.emit()
                    confirm.assert_not_called()
                self.assertEqual(2,len(self.button().menu().actions()))

    def test_real_cancelled_chat_preserves_dispatched_receipt_but_skips_queued_action(self):
        self.job_patch.stop()
        action_started=threading.Event();action_release=threading.Event()
        queued_started=threading.Event();queued_release=threading.Event()
        request_started=threading.Event();request_release=threading.Event()
        start_job=self.view._start_job
        action_jobs=[]
        def delayed_start(kind,operation):
            if kind=='action':
                action_jobs.append(True)
                if len(action_jobs)==2:
                    def delayed():
                        queued_started.set();queued_release.wait(2)
                        return operation()
                    return start_job(kind,delayed)
            return start_job(kind,operation)
        def execute(ident):
            self.controller.executed.append(ident);action_started.set();action_release.wait(2)
            return {'receipt':{'state':'observed'},'message':'Action observed'}
        self.controller.session_id='main'
        def request(_text,**_kwargs):
            request_started.set();request_release.wait(2)
            return {'answer':'cancelled answer must not be shown'}
        self.view._show_actions([action('first','Review First'),action('second','Review Second')])
        try:
            with patch.object(self.view,'_start_job',side_effect=delayed_start), \
                 patch.object(self.controller,'execute',side_effect=execute), \
                 patch.object(self.controller,'request',side_effect=request,create=True):
                with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().menu().actions()[0].trigger()
                self.assertTrue(action_started.wait(1))
                with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().click()
                self.assertTrue(queued_started.wait(1))
                # Windows has no fcntl; no file-lock operation is used by this fake request.
                with patch.dict(sys.modules,{'fcntl':ModuleType('fcntl')}):
                    self.view.entry.setPlainText('What is 6 + 7?');self.view._send()
                self.assertTrue(request_started.wait(1))
                self.view._cancel_request()
                queued_release.set();action_release.set();request_release.set()
                self.pump_until(lambda:self.view._inflight_request is None and not self.view._action_job_generations)
        finally:
            action_release.set();queued_release.set();request_release.set()
        self.assertEqual(['first'],self.controller.executed)
        self.assertIn('Action receipt',self.view.transcript.toPlainText())
        self.assertNotIn('cancelled answer must not be shown',self.view.transcript.toPlainText())

    def test_cancelled_request_receipt_does_not_cross_privacy_deletion(self):
        self.view._active_request=self.view._inflight_request=77
        self.view._request_generation=self.view._generation
        self.view._job_epochs[77]=(dict(self.view._preference_epochs),self.view._history_epoch)
        self.view._cancel_request()
        self.view._privacy_chat_deleted()
        self.view._job_done(77,'request',{'receipt':{'state':'observed'},'answer':'old receipt'},None)
        self.assertNotIn('old receipt',self.view.transcript.toPlainText())
        self.assertEqual('Saved chat history deleted',self.view.state_label.accessibleName())

    def test_cancelled_request_completed_effect_cannot_revive_proposals(self):
        self.view._active_request=self.view._inflight_request=77
        self.view._request_generation=self.view._generation
        self.view._job_epochs[77]=(dict(self.view._preference_epochs),self.view._history_epoch)
        self.view._cancel_request()
        self.view._job_done(77,'request',{'receipt':{'state':'observed'},'answer':'completed effect',
            'actions':[action('stale','Review Stale')]},None)
        self.assertIn('completed effect',self.view.transcript.toPlainText())
        self.assertTrue(self.view.actions_frame.isHidden())

    def test_cancelled_request_completed_effect_preserves_a_new_review(self):
        self.view._active_request=self.view._inflight_request=77
        self.view._request_generation=self.view._generation
        self.view._job_epochs[77]=(dict(self.view._preference_epochs),self.view._history_epoch)
        self.view._cancel_request()
        self.view._show_actions([action('fresh','Review Fresh')])
        self.view._job_done(77,'request',{'receipt':{'state':'observed'},'answer':'completed effect',
            'actions':[action('stale','Review Stale')]},None)
        self.assertIn('completed effect',self.view.transcript.toPlainText())
        self.assertEqual('Review Fresh',self.button().text())

    def test_cancelled_request_receipt_does_not_cross_pause_and_resume(self):
        self.view._active_request=self.view._inflight_request=77
        self.view._request_generation=self.view._generation
        self.view._job_epochs[77]=(dict(self.view._preference_epochs),self.view._history_epoch)
        self.view._cancel_request()
        self.view._set_paused(True)
        self.view._pending_preferences.pop('privacy_paused',None)
        self.view._apply_status(self.controller.status())
        self.view._job_done(77,'request',{'receipt':{'state':'observed'},'answer':'old receipt'},None)
        self.assertNotIn('old receipt',self.view.transcript.toPlainText())

    def test_cancelled_request_invalidates_an_already_open_review_dialog(self):
        for approved in (False,True):
            with self.subTest(approved=approved):
                self.view._active_request=self.view._inflight_request=77
                self.view._request_generation=self.view._generation
                self.view._job_epochs[77]=(dict(self.view._preference_epochs),self.view._history_epoch)
                self.view._show_actions([action('old','Review Text Editor')])
                def cancel(_chooser,_proposal):
                    self.view._cancel_request()
                    return approved
                with patch.object(AssistanceChooser,'confirm',autospec=True,side_effect=cancel):self.button().click()
                self.assertTrue(self.view.actions_frame.isHidden())
                self.assertEqual([],self.controller.executed)
                self.assertEqual([],self.controller.cancelled)
                self.assertNotIn('action',[kind for kind,_ in self.jobs])

    def test_status_recovers_while_old_cancel_is_still_pending(self):
        self.view._show_actions([action('old','Review Text Editor')])
        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
        self.view._set_paused(True)
        self.view._pending_preferences.pop('privacy_paused',None)
        self.view._apply_status(self.controller.status())
        self.assertEqual('Ready to help on this desktop',self.view.state_label.accessibleName())
        result=self.jobs[0][1]()
        self.view._job_done(1,'preview_cancel',result,None)
        self.assertEqual('Ready to help on this desktop',self.view.state_label.accessibleName())

    def test_real_stream_keeps_action_result_across_completion_cancel_and_errors(self):
        self.job_patch.stop()
        self.controller.session_id='main'
        for action_fails in (False,True):
            for ending in ('complete','cancel','error'):
                with self.subTest(action_fails=action_fails,ending=ending):
                    self.view.transcript.clear()
                    self.view._append('You','Prior \U0001f30d message')
                    action_started=threading.Event();action_release=threading.Event()
                    stream_started=threading.Event();stream_next=threading.Event()
                    stream_next_done=threading.Event();request_release=threading.Event()
                    def execute(ident):
                        action_started.set();action_release.wait(3)
                        if action_fails:raise TimeoutError('action \U0001f31f failed')
                        return {'receipt':{'state':'observed \U0001f31f'}}
                    def request(_text,on_delta=None,**_kwargs):
                        on_delta('stream \U0001f34b first ');stream_started.set();stream_next.wait(3)
                        on_delta('second');stream_next_done.set();request_release.wait(3)
                        if ending=='cancel':on_delta('late withdrawn chunk')
                        if ending=='error':raise TimeoutError('request failure')
                        return {'answer':'final \U0001f30a answer'}
                    self.view._show_actions([action('old','Review Text Editor')])
                    try:
                        with patch.object(self.controller,'execute',side_effect=execute), \
                             patch.object(self.controller,'request',side_effect=request,create=True):
                            with patch.object(AssistanceChooser,'confirm',return_value=True):self.button().click()
                            self.assertTrue(action_started.wait(1))
                            with patch.dict(sys.modules,{'fcntl':ModuleType('fcntl')}):
                                self.view.entry.setPlainText('What is 6 + 7?');self.view._send()
                            self.assertTrue(stream_started.wait(1))
                            self.pump_until(lambda:'stream \U0001f34b first' in self.view.transcript.toPlainText())
                            action_release.set()
                            recorded=('Action failed: action \U0001f31f failed' if action_fails else 'Action receipt: observed \U0001f31f')
                            self.pump_until(lambda:recorded in self.view.transcript.toPlainText())
                            stream_next.set();self.assertTrue(stream_next_done.wait(1))
                            self.pump_until(lambda:'second' in self.view.transcript.toPlainText())
                            visible=self.view.transcript.toPlainText()
                            self.assertLess(visible.index(recorded),visible.index('stream \U0001f34b first'))
                            if ending=='cancel':self.view._cancel_request()
                            request_release.set()
                            self.pump_until(lambda:self.view._inflight_request is None)
                    finally:
                        action_release.set();stream_next.set();request_release.set()
                    visible=self.view.transcript.toPlainText()
                    self.assertIn('Prior \U0001f30d message',visible)
                    self.assertIn(recorded,visible)
                    self.assertNotIn('stream \U0001f34b first',visible)
                    self.assertNotIn('second',visible)
                    self.assertNotIn('late withdrawn chunk',visible)
                    if ending=='complete':self.assertIn('final \U0001f30a answer',visible)
                    elif ending=='error':self.assertIn('Request failed: request failure',visible)
                    else:self.assertNotIn('final \U0001f30a answer',visible)

    def test_history_clear_during_stream_cannot_erase_new_history(self):
        self.view._active_request=self.view._inflight_request=77
        self.view._request_generation=self.view._generation
        self.view._job_epochs[77]=(dict(self.view._preference_epochs),self.view._history_epoch)
        self.view._turn+=1
        self.view._append('You','old prefix \U0001f30d')
        self.view._stream_delta(self.view._turn,'old stream')
        self.view._update_retention_view(True,False)
        self.view._append('Saved','new history \U0001f30a')
        self.view._stream_delta(self.view._turn,'new stream')
        self.assertNotIn('new stream',self.view.transcript.toPlainText())
        self.view._job_done(77,'request',{'answer':'final answer'},None)
        visible=self.view.transcript.toPlainText()
        self.assertIn('Saved: new history \U0001f30a',visible)
        self.assertNotIn('final answer',visible)
        self.assertNotIn('old stream',visible)
        self.assertNotIn('new stream',visible)

    def test_deleted_chat_drops_late_stream_without_erasing_new_view(self):
        self.view._active_request=self.view._inflight_request=77
        self.view._request_generation=self.view._generation
        self.view._job_epochs[77]=(dict(self.view._preference_epochs),self.view._history_epoch)
        self.view._turn+=1
        self.view._append('You','old \U0001f30d')
        self.view._stream_delta(self.view._turn,'old stream')
        self.view._privacy_chat_deleted()
        self.view._append('Saved','new view \U0001f30a')
        self.view._stream_delta(self.view._turn,'late private stream')
        self.view._job_done(77,'request',{'answer':'stale final'},None)
        visible=self.view.transcript.toPlainText()
        self.assertIn('Saved: new view \U0001f30a',visible)
        self.assertNotIn('old stream',visible)
        self.assertNotIn('late private stream',visible)
        self.assertNotIn('stale final',visible)

    def test_multiple_utf16_receipts_remain_in_order_after_stream_ends(self):
        self.view._active_request=77
        self.view._request_generation=self.view._generation
        self.view._job_epochs[77]=(dict(self.view._preference_epochs),self.view._history_epoch)
        self.view._turn+=1
        self.view._append('You','before \U0001f30d')
        self.view._stream_delta(self.view._turn,'stream \U0001f34b')
        self.view._append('Action receipt','first \U0001f31f')
        self.view._append('Action','failed \U0001f680')
        self.view._stream_delta(self.view._turn,' continuation')
        self.view._end_stream()
        self.assertEqual('You: before \U0001f30d\n\nAction receipt: first \U0001f31f\n\nAction: failed \U0001f680',
                         self.view.transcript.toPlainText())

    def test_session_clear_during_stream_preserves_replacement_history(self):
        self.view._active_request=self.view._inflight_request=77
        self.view._request_generation=self.view._generation
        self.view._job_epochs[77]=(dict(self.view._preference_epochs),self.view._history_epoch)
        self.view._turn+=1
        self.view._append('You','old \U0001f30d')
        self.view._stream_delta(self.view._turn,'old stream')
        self.view._handle_session({'clear_view':True,'message':'New conversation',
            'history':[{'speaker':'Saved','text':'new history \U0001f30a'}]})
        self.view._stream_delta(self.view._turn,'new stream')
        self.assertNotIn('new stream',self.view.transcript.toPlainText())
        self.view._cancel_request()
        visible=self.view.transcript.toPlainText()
        self.assertIn('Saved: new history \U0001f30a',visible)
        self.assertNotIn('old stream',visible)
        self.assertNotIn('new stream',visible)

    def test_real_queued_delta_after_privacy_reset_cannot_reappear(self):
        self.job_patch.stop()
        self.controller.session_id='main'
        first=threading.Event();send_late=threading.Event();late_sent=threading.Event();finish=threading.Event()
        def request(_text,on_delta=None,**_kwargs):
            on_delta('old stream \U0001f34b');first.set();send_late.wait(3)
            on_delta('late private stream');late_sent.set();finish.wait(3)
            return {'answer':'stale final'}
        try:
            with patch.object(self.controller,'request',side_effect=request,create=True):
                with patch.dict(sys.modules,{'fcntl':ModuleType('fcntl')}):
                    self.view.entry.setPlainText('What is 6 + 7?');self.view._send()
                self.assertTrue(first.wait(1))
                self.pump_until(lambda:'old stream' in self.view.transcript.toPlainText())
                self.view._privacy_chat_deleted()
                self.view._append('Saved','new view \U0001f30a')
                send_late.set();self.assertTrue(late_sent.wait(1))
                self.app.processEvents()
                self.assertNotIn('late private stream',self.view.transcript.toPlainText())
                finish.set();self.pump_until(lambda:self.view._inflight_request is None)
        finally:send_late.set();finish.set()
        visible=self.view.transcript.toPlainText()
        self.assertIn('Saved: new view \U0001f30a',visible)
        self.assertNotIn('old stream',visible)
        self.assertNotIn('late private stream',visible)
        self.assertNotIn('stale final',visible)

    def test_real_older_initialize_cannot_override_retry_during_or_after_completion(self):
        self.job_patch.stop()
        for mode in ('error','invalid','malformed_history'):
            for order in ('during','after'):
                with self.subTest(mode=mode,order=order):
                    init_started=threading.Event();init_release=threading.Event()
                    retry_started=threading.Event();retry_release=threading.Event()
                    self.view._status_pending=False
                    self.view._retain_conversations=(mode=='malformed_history')
                    self.view._history_loaded=False
                    self.view._history_retry_requested=False
                    def initialize():
                        init_started.set();init_release.wait(3)
                        if mode=='error':raise TimeoutError()
                        if mode=='invalid':return {}
                        return {'core_enabled':True,'privacy_paused':False,'service_state':'available',
                                'retain_conversations':True,'conversation':None,'message':'stale ready'}
                    def retry():
                        retry_started.set();retry_release.wait(3)
                        return {'core_enabled':True,'privacy_paused':False,'service_state':'available'}
                    try:
                        with patch.object(self.controller,'status',side_effect=initialize), \
                             patch.object(self.controller,'recover_status',side_effect=retry,create=True):
                            self.assertTrue(self.view._queue_initialize())
                            self.assertTrue(init_started.wait(1))
                            self.view._retry_status();self.assertTrue(retry_started.wait(1))
                            if order=='during':
                                init_release.set();self.pump_until(lambda:not self.view._status_pending)
                                self.assertTrue(self.view._retry_pending)
                                self.assertEqual('Checking local assistance…',self.view.state_label.accessibleName())
                            retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                            self.view._show_actions([action('fresh','Review Fresh')])
                            if order=='after':
                                init_release.set();self.pump_until(lambda:not self.view._status_pending)
                            self.assertTrue(self.view._enabled)
                            self.assertEqual('Review Fresh',self.button().text())
                            self.assertEqual('Ready to help on this desktop',self.view.state_label.accessibleName())
                    finally:init_release.set();retry_release.set()

    def test_history_retry_waits_until_retry_and_stale_initialize_settle(self):
        self.job_patch.stop()
        init_started=threading.Event();init_release=threading.Event()
        retry_started=threading.Event();retry_release=threading.Event()
        calls=[]
        self.view._status_pending=False
        self.view._update_retention_view(True,False)
        def status():
            calls.append(1)
            if len(calls)==1:
                init_started.set();init_release.wait(3)
                return {}
            return {'core_enabled':True,'privacy_paused':False,'service_state':'available',
                    'retain_conversations':True}
        def retry():
            retry_started.set();retry_release.wait(3)
            return {'core_enabled':True,'privacy_paused':False,'service_state':'available',
                    'retain_conversations':True}
        try:
            with patch.object(self.controller,'status',side_effect=status), \
                 patch.object(self.controller,'recover_status',side_effect=retry,create=True), \
                 patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'saved \U0001f30d'}],create=True):
                self.assertTrue(self.view._queue_initialize());self.assertTrue(init_started.wait(1))
                self.view._retry_status();self.assertTrue(retry_started.wait(1))
                init_release.set();self.pump_until(lambda:not self.view._status_pending)
                self.assertEqual(1,len(calls))
                self.assertTrue(self.view._history_retry_requested)
                retry_release.set();self.pump_until(lambda:self.view._history_loaded)
                self.assertEqual(2,len(calls))
                self.assertIn('saved \U0001f30d',self.view.transcript.toPlainText())
        finally:init_release.set();retry_release.set()

    def test_history_retry_waits_for_late_stale_initialize_after_retry(self):
        self.job_patch.stop()
        init_started=threading.Event();init_release=threading.Event()
        retry_started=threading.Event();retry_release=threading.Event()
        calls=[]
        self.view._status_pending=False
        self.view._update_retention_view(True,False)
        def status():
            calls.append(1)
            if len(calls)==1:
                init_started.set();init_release.wait(3)
                return {}
            return {'core_enabled':True,'privacy_paused':False,'service_state':'available',
                    'retain_conversations':True}
        def retry():
            retry_started.set();retry_release.wait(3)
            return {'core_enabled':True,'privacy_paused':False,'service_state':'available',
                    'retain_conversations':True}
        try:
            with patch.object(self.controller,'status',side_effect=status), \
                 patch.object(self.controller,'recover_status',side_effect=retry,create=True), \
                 patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'saved \U0001f30d'}],create=True):
                self.assertTrue(self.view._queue_initialize());self.assertTrue(init_started.wait(1))
                self.view._retry_status();self.assertTrue(retry_started.wait(1))
                retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                self.assertTrue(self.view._status_pending)
                self.assertTrue(self.view._history_retry_requested)
                self.assertEqual(1,len(calls))
                init_release.set();self.pump_until(lambda:self.view._history_loaded)
                self.assertEqual(2,len(calls))
                self.assertIn('saved \U0001f30d',self.view.transcript.toPlainText())
        finally:init_release.set();retry_release.set()

    def test_real_cancel_finishes_after_background_retention_transition(self):
        self.job_patch.stop()
        for failure in (False,True):
            with self.subTest(failure=failure):
                entered=threading.Event();release=threading.Event()
                self.view._update_retention_view(True,False)
                self.view.entry.setPlainText('synthetic question')
                def cancel(_ident):
                    entered.set();release.wait(3)
                    if failure:raise TimeoutError()
                    return {'state':'cancelled'}
                self.view._show_actions([action('old','Review Text Editor')])
                try:
                    with patch.object(self.controller,'cancel_proposal',side_effect=cancel):
                        with patch.object(AssistanceChooser,'confirm',return_value=False):self.button().click()
                        self.assertTrue(entered.wait(1))
                        self.view._apply_status({'core_enabled':True,'privacy_paused':False,
                            'service_state':'available','retain_conversations':False})
                        self.assertEqual('Finishing action cancellation…',self.view.state_label.accessibleName())
                        release.set();self.pump_until(lambda:not self.view._preview_cancel_pending)
                        expected=('Action cancellation could not be confirmed. Request a new plan.' if failure
                                  else 'Action review cancelled')
                        self.assertEqual(expected,self.view.state_label.accessibleName())
                        self.assertTrue(self.view.send_button.isEnabled())
                finally:release.set()

    def test_failed_retry_keeps_deferred_history_until_success_in_both_orders(self):
        self.job_patch.stop()
        for failure in ('exception','invalid','unavailable'):
            for order in ('initialize_first','retry_first'):
                with self.subTest(failure=failure,order=order):
                    self.view._status_pending=False;self.view._retry_pending=False
                    self.view._retain_conversations=True;self.view._history_loaded=False
                    self.view._history_retry_requested=True
                    self.view.transcript.clear()
                    unavailable={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                        'service_state':'unavailable','retry_available':True,'availability_cause':'connection_refused'}
                    available={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                        'service_state':'available','retry_available':False}
                    self.view._apply_status(unavailable)
                    init_started=threading.Event();init_release=threading.Event()
                    retry_started=threading.Event();retry_release=threading.Event()
                    status_calls=[];recover_calls=[];history_calls=[]
                    def status():
                        status_calls.append(1)
                        if len(status_calls)==1:
                            init_started.set();init_release.wait(3)
                            return unavailable
                        return available
                    def recover():
                        recover_calls.append(1)
                        if len(recover_calls)==1:
                            retry_started.set();retry_release.wait(3)
                            if failure=='exception':raise TimeoutError()
                            if failure=='invalid':return {}
                            return unavailable
                        return available
                    def history():
                        history_calls.append(1)
                        return [{'speaker':'You','text':'saved offline conversation'}]
                    try:
                        with patch.object(self.controller,'status',side_effect=status), \
                             patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                             patch.object(self.controller,'history',side_effect=history,create=True):
                            self.assertTrue(self.view._queue_initialize(status));self.assertTrue(init_started.wait(1))
                            self.view._retry_status();self.assertTrue(retry_started.wait(1))
                            if order=='initialize_first':
                                init_release.set();self.pump_until(lambda:not self.view._status_pending)
                            retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                            if order=='retry_first':
                                init_release.set();self.pump_until(lambda:not self.view._status_pending)
                            self.app.processEvents()
                            self.assertEqual(1,len(status_calls))
                            self.assertTrue(self.view._history_retry_requested)
                            self.assertFalse(self.view._history_loaded)
                            self.assertFalse(self.view.retry_button.isHidden())
                            self.assertTrue(self.view.retry_button.isEnabled())
                            self.assertFalse(self.view._startup_status_timer.isActive())
                            self.view._probe_startup_status()
                            self.assertEqual(1,len(status_calls))
                            self.view._retry_status()
                            self.pump_until(lambda:self.view._history_loaded)
                            self.assertEqual(2,len(recover_calls))
                            self.assertEqual(2,len(status_calls))
                            self.assertEqual(1,len(history_calls))
                            self.assertIn('saved offline conversation',self.view.transcript.toPlainText())
                    finally:init_release.set();retry_release.set()

    def test_pending_retry_coalesces_panel_restore_and_failed_preference(self):
        self.job_patch.stop()
        for trigger in ('reopen','restore','restore_hidden','preference','pause_preference'):
            with self.subTest(trigger=trigger):
                self.view._status_pending=False;self.view._retry_pending=False
                self.view._retain_conversations=True;self.view._history_loaded=False
                self.view._history_retry_requested=False
                self.view.transcript.clear();self.view.show();self.app.processEvents()
                self.view._set_checkbox(self.view.chat_show_toggle,True)
                started=threading.Event();release=threading.Event();status_calls=[];history_calls=[]
                def recover():
                    started.set();release.wait(3)
                    return {'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                            'service_state':'available'}
                def status():
                    status_calls.append(1)
                    return {'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                            'service_state':'available'}
                def history():
                    history_calls.append(1)
                    return [{'speaker':'You','text':'saved offline conversation'}]
                try:
                    with patch.object(self.controller,'status',side_effect=status), \
                         patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                         patch.object(self.controller,'history',side_effect=history,create=True), \
                         patch.object(self.controller,'set_chat_show',side_effect=TimeoutError(),create=True), \
                         patch.object(self.controller,'set_paused',side_effect=TimeoutError(),create=True):
                        self.view._retry_status();self.assertTrue(started.wait(1))
                        if trigger=='reopen':
                            self.view.toggle_panel();self.view.toggle_panel()
                        elif trigger in ('restore','restore_hidden'):
                            if trigger=='restore_hidden':self.view._hide_panel()
                            self.assertTrue(self.view.restore_chat())
                        elif trigger=='preference':
                            self.view._history_retry_requested=True
                            self.view._set_chat_show(True)
                            self.pump_until(lambda:'chat_show' not in self.view._pending_preferences)
                        else:
                            self.view._history_retry_requested=True
                            self.view._set_paused(False)
                            self.pump_until(lambda:'privacy_paused' not in self.view._pending_preferences)
                        self.app.processEvents()
                        self.assertTrue(self.view._retry_pending)
                        self.assertFalse(self.view._status_pending)
                        self.assertEqual([],status_calls)
                        self.assertTrue(self.view._history_retry_requested)
                        release.set();self.pump_until(lambda:self.view._history_loaded)
                        self.assertEqual(1,len(status_calls));self.assertEqual(1,len(history_calls))
                        self.assertIn('saved offline conversation',self.view.transcript.toPlainText())
                finally:release.set()

    def test_history_can_load_normally_while_service_is_offline(self):
        self.job_patch.stop()
        self.view._status_pending=False
        self.view._retain_conversations=True;self.view._history_loaded=False
        offline={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                 'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'}
        self.view._apply_status(offline)
        with patch.object(self.controller,'status',return_value=offline), \
             patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'local history'}],create=True):
            self.view.toggle_panel();self.view.toggle_panel()
            self.pump_until(lambda:self.view._history_loaded)
        self.assertFalse(self.view._enabled)
        self.assertFalse(self.view.retry_button.isHidden())
        self.assertIn('local history',self.view.transcript.toPlainText())

    def test_reopen_during_unavailable_retry_defers_until_later_recovery(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retain_conversations=True
        self.view._history_loaded=False;self.view._history_retry_requested=False
        offline={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                 'service_state':'unavailable','retry_available':True,'availability_cause':'connection_refused'}
        online={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                'service_state':'available'}
        self.view._apply_status(offline)
        started=threading.Event();release=threading.Event();calls=[]
        def recover():
            calls.append(1)
            if len(calls)==1:
                started.set();release.wait(3)
                return offline
            return online
        try:
            with patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                 patch.object(self.controller,'status',return_value=online) as status, \
                 patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'local saved'}],create=True) as history:
                self.view._retry_status();self.assertTrue(started.wait(1))
                self.view.toggle_panel();self.view.toggle_panel()
                self.assertTrue(self.view._history_retry_requested)
                self.assertEqual(0,status.call_count)
                release.set();self.pump_until(lambda:not self.view._retry_pending)
                self.assertFalse(self.view._history_loaded)
                self.assertTrue(self.view._history_retry_requested)
                self.assertFalse(self.view.retry_button.isHidden())
                self.assertFalse(self.view._startup_status_timer.isActive())
                self.assertEqual(0,status.call_count);self.assertEqual(0,history.call_count)
                self.view._retry_status();self.pump_until(lambda:self.view._history_loaded)
                self.assertEqual(2,len(calls));self.assertEqual(1,status.call_count);self.assertEqual(1,history.call_count)
                self.assertIn('local saved',self.view.transcript.toPlainText())
        finally:release.set()

    def test_nonretryable_status_stays_hidden_but_explicit_restore_still_checks(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retain_conversations=True
        self.view._history_loaded=False;self.view._history_retry_requested=True
        self.view._set_checkbox(self.view.chat_show_toggle,True)
        blocked={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                 'service_state':'unavailable','retry_available':True,'availability_cause':'permission_denied'}
        self.view._apply_status({'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                                 'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'})
        with patch.object(self.controller,'recover_status',return_value=blocked,create=True) as recover, \
             patch.object(self.controller,'status',return_value=blocked) as status, \
             patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'offline saved'}],create=True):
            self.view._retry_status();self.pump_until(lambda:not self.view._retry_pending)
            self.assertTrue(self.view.retry_button.isHidden())
            self.assertEqual(0,status.call_count)
            self.assertTrue(self.view._history_retry_requested)
            self.assertTrue(self.view.restore_chat())
            self.pump_until(lambda:self.view._history_loaded)
            self.assertEqual(2,recover.call_count)
            self.assertTrue(self.view.retry_button.isHidden())
            self.assertIn('offline saved',self.view.transcript.toPlainText())

    def test_available_preference_status_completes_deferred_history_once(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retain_conversations=True
        self.view._history_loaded=False;self.view._history_retry_requested=True
        unavailable={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                     'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'}
        available={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                   'service_state':'available'}
        self.view._apply_status(unavailable)
        with patch.object(self.controller,'recover_status',return_value=unavailable,create=True), \
             patch.object(self.controller,'set_chat_show',return_value=available,create=True), \
             patch.object(self.controller,'status',return_value=available) as status, \
             patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'recovered history'}],create=True) as history:
            self.view._retry_status();self.pump_until(lambda:not self.view._retry_pending)
            self.assertTrue(self.view._history_retry_requested)
            self.assertEqual(0,status.call_count)
            self.view._set_chat_show(True)
            self.pump_until(lambda:self.view._history_loaded)
            self.assertEqual(1,status.call_count);self.assertEqual(1,history.call_count)
            self.assertIn('recovered history',self.view.transcript.toPlainText())

    def test_old_preference_status_cannot_override_newer_retry_policy(self):
        self.job_patch.stop()
        for order in ('during','after'):
            with self.subTest(order=order):
                self.view._status_pending=False;self.view._retry_pending=False
                self.view._history_retry_requested=False;self.view._retain_conversations=False
                offline={'core_enabled':True,'privacy_paused':False,'service_state':'unavailable',
                         'retry_available':True,'availability_cause':'timeout'}
                blocked={'core_enabled':True,'privacy_paused':False,'service_state':'unavailable',
                         'retry_available':False,'availability_cause':'permission_denied','message':'Access denied'}
                stale={'core_enabled':True,'privacy_paused':False,'service_state':'available',
                       'retry_available':False,'chat_show':True}
                self.view._apply_status(offline)
                pref_started=threading.Event();pref_release=threading.Event()
                retry_started=threading.Event();retry_release=threading.Event()
                def save(_value):
                    pref_started.set();pref_release.wait(3)
                    return stale
                def recover():
                    retry_started.set();retry_release.wait(3)
                    return blocked
                try:
                    with patch.object(self.controller,'set_chat_show',side_effect=save,create=True), \
                         patch.object(self.controller,'recover_status',side_effect=recover,create=True):
                        self.view._set_chat_show(True);self.assertTrue(pref_started.wait(1))
                        self.view._retry_status();self.assertTrue(retry_started.wait(1))
                        if order=='during':
                            pref_release.set();self.pump_until(lambda:'chat_show' not in self.view._pending_preferences)
                            self.assertTrue(self.view._retry_pending)
                            self.assertFalse(self.view._enabled)
                            self.assertEqual('Checking local assistance…',self.view.state_label.accessibleName())
                        retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                        if order=='after':
                            pref_release.set();self.pump_until(lambda:'chat_show' not in self.view._pending_preferences)
                        self.assertFalse(self.view._enabled)
                        self.assertTrue(self.view.retry_button.isHidden())
                        self.assertEqual('Access denied',self.view.state_label.accessibleName())
                finally:pref_release.set();retry_release.set()

    def test_preference_started_during_retry_cannot_override_later_denial(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._history_retry_requested=False
        offline={'core_enabled':True,'privacy_paused':False,'service_state':'unavailable',
                 'retry_available':True,'availability_cause':'timeout'}
        blocked={'core_enabled':True,'privacy_paused':False,'service_state':'unavailable',
                 'retry_available':False,'availability_cause':'permission_denied','message':'Access denied'}
        stale={'core_enabled':True,'privacy_paused':False,'service_state':'available','chat_show':True}
        self.view._apply_status(offline)
        pref_started=threading.Event();pref_release=threading.Event()
        retry_started=threading.Event();retry_release=threading.Event()
        def save(_value):
            pref_started.set();pref_release.wait(3)
            return stale
        def recover():
            retry_started.set();retry_release.wait(3)
            return blocked
        try:
            with patch.object(self.controller,'set_chat_show',side_effect=save,create=True), \
                 patch.object(self.controller,'recover_status',side_effect=recover,create=True):
                self.view._retry_status();self.assertTrue(retry_started.wait(1))
                self.view._set_chat_show(True);self.assertTrue(pref_started.wait(1))
                retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                pref_release.set();self.pump_until(lambda:'chat_show' not in self.view._pending_preferences)
                self.assertFalse(self.view._enabled)
                self.assertTrue(self.view._chat_show)
                self.assertTrue(self.view.retry_button.isHidden())
                self.assertEqual('Access denied',self.view.state_label.accessibleName())
        finally:pref_release.set();retry_release.set()

    def test_preference_failure_after_denied_retry_does_not_start_status_probe(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retain_conversations=True
        self.view._history_loaded=False;self.view._history_retry_requested=True
        offline={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                 'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'}
        blocked={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                 'service_state':'unavailable','retry_available':False,'availability_cause':'permission_denied'}
        self.view._apply_status(offline)
        pref_started=threading.Event();pref_release=threading.Event()
        def save(_value):
            pref_started.set();pref_release.wait(3)
            raise TimeoutError()
        try:
            with patch.object(self.controller,'set_chat_show',side_effect=save,create=True), \
                 patch.object(self.controller,'recover_status',return_value=blocked,create=True), \
                 patch.object(self.controller,'status',return_value=offline) as status:
                self.view._set_chat_show(True);self.assertTrue(pref_started.wait(1))
                self.view._retry_status();self.pump_until(lambda:not self.view._retry_pending)
                self.assertTrue(self.view.retry_button.isHidden())
                pref_release.set();self.pump_until(lambda:'chat_show' not in self.view._pending_preferences)
                self.assertEqual(0,status.call_count)
                self.assertFalse(self.view._status_pending)
                self.assertTrue(self.view.retry_button.isHidden())
                self.assertFalse(self.view._enabled)
                self.assertTrue(self.view._history_retry_requested)
                self.assertIn('Choice could not be applied',self.view.state_label.accessibleName())
        finally:pref_release.set()

    def test_preference_failure_does_not_enable_offline_assistance(self):
        self.job_patch.stop()
        self.view._status_pending=False
        self.view._apply_status({'core_enabled':True,'privacy_paused':False,
            'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'})
        with patch.object(self.controller,'set_chat_show',side_effect=TimeoutError(),create=True), \
             patch.object(self.view,'_queue_initialize',return_value=False):
            self.view._set_chat_show(True)
            self.pump_until(lambda:'chat_show' not in self.view._pending_preferences)
        self.assertFalse(self.view._enabled)

    def test_failed_pause_reverts_to_previously_available_service(self):
        self.job_patch.stop()
        self.view._status_pending=False
        self.view._apply_status({'core_enabled':True,'privacy_paused':False,
                                 'service_state':'available','ai_enabled':True})
        with patch.object(self.controller,'set_paused',side_effect=TimeoutError(),create=True), \
             patch.object(self.view,'_queue_initialize',return_value=False):
            self.view._set_paused(True)
            self.pump_until(lambda:'privacy_paused' not in self.view._pending_preferences)
        self.assertTrue(self.view._enabled)

    def test_stale_resume_preference_refreshes_once_after_successful_retry(self):
        self.job_patch.stop()
        for field in ('paused','core'):
            for order in ('during','after'):
                with self.subTest(field=field,order=order):
                    self.view._status_pending=False;self.view._retry_pending=False
                    self.view._history_retry_requested=False;self.view._retain_conversations=False
                    before={'core_enabled':field!='core','privacy_paused':field=='paused',
                            'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'}
                    stale={'core_enabled':True,'privacy_paused':False,'service_state':'available','ai_enabled':True}
                    retry_status={'core_enabled':field!='core','privacy_paused':field=='paused',
                                  'service_state':'available','ai_enabled':False}
                    fresh={'core_enabled':True,'privacy_paused':False,'service_state':'available','ai_enabled':True}
                    self.view._apply_status(before)
                    pref_started=threading.Event();pref_release=threading.Event()
                    retry_started=threading.Event();retry_release=threading.Event();status_calls=[]
                    def save(_value):
                        pref_started.set();pref_release.wait(3)
                        return stale
                    def recover():
                        retry_started.set();retry_release.wait(3)
                        return retry_status
                    def status():
                        status_calls.append(1)
                        return fresh
                    method='set_paused' if field=='paused' else 'set_ai_enabled'
                    try:
                        with patch.object(self.controller,method,side_effect=save,create=True), \
                             patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                             patch.object(self.controller,'status',side_effect=status):
                            if field=='paused':self.view._set_paused(False)
                            else:self.view._resume_core()
                            self.assertTrue(pref_started.wait(1))
                            self.view._retry_status();self.assertTrue(retry_started.wait(1))
                            key='privacy_paused' if field=='paused' else 'core_enabled'
                            if order=='during':
                                pref_release.set();self.pump_until(lambda:key not in self.view._pending_preferences)
                                self.assertEqual([],status_calls)
                            retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                            if order=='after':
                                pref_release.set();self.pump_until(lambda:key not in self.view._pending_preferences)
                            self.pump_until(lambda:self.view._enabled and not self.view._status_pending)
                            self.assertEqual(1,len(status_calls))
                            self.assertFalse(self.view._deferred_preference_refresh)
                    finally:pref_release.set();retry_release.set()

    def test_stale_resume_waits_for_explicit_restore_after_failed_retry(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retain_conversations=True
        self.view._history_loaded=False;self.view._history_retry_requested=True
        self.view._set_checkbox(self.view.chat_show_toggle,True)
        offline={'core_enabled':True,'privacy_paused':True,'retain_conversations':True,
                 'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'}
        online={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                'service_state':'available','ai_enabled':True}
        self.view._apply_status(offline)
        pref_started=threading.Event();pref_release=threading.Event()
        retry_started=threading.Event();retry_release=threading.Event();recover_calls=[]
        def save(_value):
            pref_started.set();pref_release.wait(3)
            return online
        def recover():
            recover_calls.append(1)
            if len(recover_calls)==1:
                retry_started.set();retry_release.wait(3)
                return offline
            return online
        try:
            with patch.object(self.controller,'set_paused',side_effect=save,create=True), \
                 patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                 patch.object(self.controller,'status',return_value=online) as status, \
                 patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'local saved'}],create=True) as history:
                self.view._set_paused(False);self.assertTrue(pref_started.wait(1))
                self.view._retry_status();self.assertTrue(retry_started.wait(1))
                pref_release.set();self.pump_until(lambda:'privacy_paused' not in self.view._pending_preferences)
                retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                self.assertFalse(self.view._enabled)
                self.assertTrue(self.view._deferred_preference_refresh)
                self.assertTrue(self.view._history_retry_requested)
                self.assertEqual(0,status.call_count);self.assertEqual(0,history.call_count)
                self.assertTrue(self.view.restore_chat())
                self.pump_until(lambda:self.view._history_loaded and not self.view._status_pending)
                self.assertTrue(self.view._enabled)
                self.assertFalse(self.view._deferred_preference_refresh)
                self.assertEqual(2,len(recover_calls));self.assertEqual(1,status.call_count);self.assertEqual(1,history.call_count)
                self.assertIn('local saved',self.view.transcript.toPlainText())
        finally:pref_release.set();retry_release.set()

    def test_failed_preference_preserves_retry_visibility_during_and_after_retry(self):
        self.job_patch.stop()
        for outcome in ('retryable','denied','exception'):
            for order in ('during','after'):
                with self.subTest(outcome=outcome,order=order):
                    self.view._status_pending=False;self.view._retry_pending=False
                    self.view._history_retry_requested=False;self.view._retain_conversations=False
                    self.view._apply_status({'core_enabled':True,'privacy_paused':False,'service_state':'unavailable',
                        'retry_available':True,'availability_cause':'timeout'})
                    pref_started=threading.Event();pref_release=threading.Event()
                    retry_started=threading.Event();retry_release=threading.Event()
                    def save(_value):
                        pref_started.set();pref_release.wait(3)
                        raise OSError('save failed')
                    def recover():
                        retry_started.set();retry_release.wait(3)
                        if outcome=='exception':raise TimeoutError()
                        return {'core_enabled':True,'privacy_paused':False,'service_state':'unavailable',
                                'retry_available':outcome=='retryable',
                                'availability_cause':'timeout' if outcome=='retryable' else 'permission_denied'}
                    try:
                        with patch.object(self.controller,'set_chat_show',side_effect=save,create=True), \
                             patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                             patch.object(self.controller,'status') as status:
                            self.view._set_chat_show(True);self.assertTrue(pref_started.wait(1))
                            self.view._retry_status();self.assertTrue(retry_started.wait(1))
                            if order=='during':
                                pref_release.set();self.pump_until(lambda:'chat_show' not in self.view._pending_preferences)
                                self.assertFalse(self.view.retry_button.isHidden())
                            retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                            if order=='after':
                                pref_release.set();self.pump_until(lambda:'chat_show' not in self.view._pending_preferences)
                            self.assertEqual(outcome=='denied',self.view.retry_button.isHidden())
                            self.assertTrue(self.view.retry_button.isEnabled())
                            self.assertFalse(self.view._enabled)
                            self.assertEqual(0,status.call_count)
                    finally:pref_release.set();retry_release.set()

    def test_late_resume_shows_authoritative_unavailable_message(self):
        self.job_patch.stop()
        for field in ('paused','core'):
            for cause in ('permission_denied','timeout'):
                with self.subTest(field=field,cause=cause):
                    self.view._status_pending=False;self.view._retry_pending=False
                    self.view._history_retry_requested=False;self.view._retain_conversations=False
                    self.view._apply_status({'core_enabled':field!='core','privacy_paused':field=='paused',
                        'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'})
                    pref_started=threading.Event();pref_release=threading.Event()
                    retry_started=threading.Event();retry_release=threading.Event()
                    message='Access denied' if cause=='permission_denied' else 'Temporary outage'
                    def save(_value):
                        pref_started.set();pref_release.wait(3)
                        return {'core_enabled':True,'privacy_paused':False,'service_state':'available'}
                    def recover():
                        retry_started.set();retry_release.wait(3)
                        return {'core_enabled':field!='core','privacy_paused':field=='paused',
                                'service_state':'unavailable','retry_available':cause=='timeout',
                                'availability_cause':cause,'message':message}
                    method='set_paused' if field=='paused' else 'set_ai_enabled'
                    try:
                        with patch.object(self.controller,method,side_effect=save,create=True), \
                             patch.object(self.controller,'recover_status',side_effect=recover,create=True):
                            if field=='paused':self.view._set_paused(False)
                            else:self.view._resume_core()
                            self.assertTrue(pref_started.wait(1))
                            self.view._retry_status();self.assertTrue(retry_started.wait(1))
                            retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                            if field=='core':self.assertFalse(self.view.enable_core_button.isEnabled())
                            pref_release.set()
                            key='privacy_paused' if field=='paused' else 'core_enabled'
                            self.pump_until(lambda:key not in self.view._pending_preferences)
                            self.assertFalse(self.view._enabled)
                            self.assertEqual(cause=='permission_denied',self.view.retry_button.isHidden())
                            self.assertEqual(message,self.view.state_label.accessibleName())
                            if field=='paused':self.assertFalse(self.view.pause_toggle.isChecked())
                            else:self.assertTrue(self.view.enable_core_button.isHidden())
                    finally:pref_release.set();retry_release.set()

    def test_superseded_open_history_load_is_retried_after_success(self):
        self.job_patch.stop()
        for trigger in ('open','settings'):
            for order in ('initialize_first','retry_first'):
                for outcome in ('available','unavailable'):
                    with self.subTest(trigger=trigger,order=order,outcome=outcome):
                        self.view._status_pending=False;self.view._retry_pending=False
                        self.view._retry_unavailable=False;self.view._deferred_preference_refresh=False
                        self.view._retain_conversations=(trigger=='open');self.view._history_loaded=False
                        self.view._history_retry_requested=False
                        self.view.transcript.clear();self.view.show();self.app.processEvents()
                        started=threading.Event();release=threading.Event()
                        retry_started=threading.Event();retry_release=threading.Event()
                        statuses=[];histories=[]
                        def status():
                            statuses.append(1)
                            if len(statuses)==1:started.set();release.wait(3)
                            return {'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                                    'service_state':'available'}
                        def recover():
                            retry_started.set();retry_release.wait(3)
                            return {'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                                    'service_state':outcome,'retry_available':outcome=='unavailable',
                                    'availability_cause':'timeout' if outcome=='unavailable' else None}
                        def history():
                            histories.append(1)
                            return [{'speaker':'You','text':'saved before retry'}]
                        try:
                            with patch.object(self.controller,'status',side_effect=status), \
                                 patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                                 patch.object(self.controller,'history',side_effect=history,create=True), \
                                 patch.object(self.controller,'set_retention_choices',return_value=None,create=True):
                                if trigger=='open':
                                    self.view.toggle_panel();self.view.toggle_panel()
                                else:
                                    def choose():
                                        dialog=self.app.activeModalWidget()
                                        dialog.findChild(QCheckBox,'retainConversations').setChecked(True)
                                        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Apply).click()
                                    QTimer.singleShot(0,choose);self.view._open_privacy_settings()
                                self.assertTrue(started.wait(1))
                                self.view._retry_status();self.assertTrue(retry_started.wait(1))
                                if order=='initialize_first':
                                    release.set();self.pump_until(lambda:not self.view._status_pending)
                                retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                                if order=='retry_first':
                                    release.set();self.pump_until(lambda:not self.view._status_pending or self.view._history_loaded)
                                if outcome=='available':
                                    self.pump_until(lambda:self.view._history_loaded)
                                    self.assertEqual(1,len(histories))
                                    self.assertIn('saved before retry',self.view.transcript.toPlainText())
                                else:
                                    self.assertFalse(self.view._history_loaded)
                                    self.assertTrue(self.view._history_retry_requested)
                                    self.assertEqual(1,len(statuses))
                        finally:release.set();retry_release.set()

    def test_explicit_offline_retention_opt_in_loads_local_history_without_status_probe(self):
        self.job_patch.stop()
        for cause in ('permission_denied','timeout'):
            with self.subTest(cause=cause):
                self.view._status_pending=False;self.view._retry_pending=False
                self.view._retain_conversations=False;self.view._history_loaded=False
                self.view._history_retry_requested=False;self.view.transcript.clear()
                denied={'core_enabled':True,'privacy_paused':False,'retain_conversations':False,
                        'service_state':'unavailable','retry_available':cause=='timeout',
                        'availability_cause':cause,'message':'offline'}
                self.view._apply_status(denied)
                with patch.object(self.controller,'recover_status',return_value=denied,create=True), \
                     patch.object(self.controller,'set_retention_choices',return_value=None,create=True), \
                     patch.object(self.controller,'status') as status, \
                     patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'previously saved'}],create=True) as history:
                    self.view._retry_status();self.pump_until(lambda:not self.view._retry_pending)
                    def choose():
                        dialog=self.app.activeModalWidget()
                        dialog.findChild(QCheckBox,'retainConversations').setChecked(True)
                        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Apply).click()
                    QTimer.singleShot(0,choose);self.view._open_privacy_settings()
                    self.pump_until(lambda:self.view._history_loaded)
                    self.assertIn('previously saved',self.view.transcript.toPlainText())
                    self.assertEqual(1,history.call_count);self.assertEqual(0,status.call_count)
                    self.assertFalse(self.view._enabled)
                    self.assertEqual(cause=='permission_denied',self.view.retry_button.isHidden())

    def test_local_history_read_is_guarded_before_start_by_consent_and_epoch(self):
        self.job_patch.stop()
        for reset in ('optout','delete'):
            with self.subTest(reset=reset):
                self.view._retain_conversations=True;self.view._history_loaded=False
                self.view._history_retry_requested=False;self.view._retry_unavailable=True
                self.view.transcript.clear();self.view.show();self.app.processEvents()
                entered=threading.Event();release=threading.Event()
                start_job=self.view._start_job
                def delayed(kind,operation):
                    if kind=='history':
                        def wait_before_read():
                            entered.set();release.wait(3)
                            return operation()
                        return start_job(kind,wait_before_read)
                    return start_job(kind,operation)
                try:
                    with patch.object(self.view,'_start_job',side_effect=delayed), \
                         patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'old saved'}],create=True) as history, \
                         patch.object(self.controller,'status') as status:
                        self.assertTrue(self.view._queue_local_history());self.assertTrue(entered.wait(1))
                        if reset=='optout':self.view._update_retention_view(False,False)
                        else:self.view._privacy_chat_deleted()
                        release.set();self.pump_until(lambda:not self.view._history_pending)
                        self.assertEqual(0,history.call_count);self.assertEqual(0,status.call_count)
                        self.assertNotIn('old saved',self.view.transcript.toPlainText())
                finally:release.set()

    def test_local_history_result_is_dropped_after_consent_changes(self):
        self.job_patch.stop()
        self.view._retain_conversations=True;self.view._history_loaded=False
        self.view._history_retry_requested=False;self.view._retry_unavailable=True
        entered=threading.Event();release=threading.Event()
        def history():
            entered.set();release.wait(3)
            return [{'speaker':'You','text':'old saved'}]
        try:
            with patch.object(self.controller,'history',side_effect=history,create=True):
                self.assertTrue(self.view._queue_local_history());self.assertTrue(entered.wait(1))
                self.view._update_retention_view(False,False)
                release.set();self.pump_until(lambda:not self.view._history_pending)
                self.assertFalse(self.view._history_loaded)
                self.assertNotIn('old saved',self.view.transcript.toPlainText())
        finally:release.set()

    def test_local_history_error_preserves_structured_retry_status(self):
        self.job_patch.stop()
        self.view._retain_conversations=True;self.view._history_loaded=False
        self.view._history_retry_requested=False;self.view._retry_unavailable=True
        denied={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                'service_state':'unavailable','retry_available':False,
                'availability_cause':'permission_denied','message':'Access denied'}
        self.view._apply_status(denied)
        with patch.object(self.controller,'history',side_effect=OSError('local read failed'),create=True), \
             patch.object(self.controller,'status') as status:
            self.assertTrue(self.view._queue_local_history())
            self.pump_until(lambda:not self.view._history_pending)
            self.assertEqual(0,status.call_count)
        self.assertFalse(self.view._enabled)
        self.assertTrue(self.view.retry_button.isHidden())
        self.assertEqual('Access denied',self.view.state_label.accessibleName())
        self.assertIn('Saved conversations are temporarily unavailable',self.view.transcript.toPlainText())

    def test_new_opt_in_waits_for_stale_local_history_job_without_duplicate_read(self):
        self.job_patch.stop()
        self.view._retain_conversations=True;self.view._history_loaded=False
        self.view._history_retry_requested=False;self.view._retry_unavailable=True
        entered=threading.Event();release=threading.Event();jobs=[]
        start_job=self.view._start_job
        def delayed(kind,operation):
            if kind=='history':
                jobs.append(1)
                if len(jobs)==1:
                    def wait_before_read():
                        entered.set();release.wait(3)
                        return operation()
                    return start_job(kind,wait_before_read)
            return start_job(kind,operation)
        try:
            with patch.object(self.view,'_start_job',side_effect=delayed), \
                 patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'new saved'}],create=True) as history, \
                 patch.object(self.controller,'status') as status:
                self.assertTrue(self.view._queue_local_history());self.assertTrue(entered.wait(1))
                self.view._update_retention_view(False,False)
                self.view._update_retention_view(True,False)
                self.view._history_retry_requested=not self.view._queue_local_history()
                release.set();self.pump_until(lambda:self.view._history_loaded)
                self.assertEqual(2,len(jobs));self.assertEqual(1,history.call_count);self.assertEqual(0,status.call_count)
                self.assertEqual(1,self.view.transcript.toPlainText().count('new saved'))
        finally:release.set()

    def test_explicit_offline_reopen_loads_history_without_status_probe(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retain_conversations=True;self.view._history_loaded=False
        offline={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                 'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'}
        self.view._apply_status(offline)
        with patch.object(self.controller,'recover_status',return_value=offline,create=True), \
             patch.object(self.controller,'status') as status, \
             patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'offline saved'}],create=True):
            self.view._retry_status();self.pump_until(lambda:not self.view._retry_pending)
            self.view.toggle_panel();self.view.toggle_panel()
            self.pump_until(lambda:self.view._history_loaded)
            self.assertEqual(0,status.call_count)
            self.assertFalse(self.view._enabled)
            self.assertFalse(self.view.retry_button.isHidden())
            self.assertIn('offline saved',self.view.transcript.toPlainText())

    def test_superseded_visible_restore_preserves_history_intent(self):
        self.job_patch.stop()
        for order in ('initialize_first','retry_first'):
            with self.subTest(order=order):
                self.view._status_pending=False;self.view._retry_pending=False;self.view._retry_unavailable=False
                self.view._retain_conversations=True;self.view._history_loaded=False
                self.view._history_retry_requested=False;self.view.transcript.clear()
                self.view._set_checkbox(self.view.chat_show_toggle,True)
                first=threading.Event();first_release=threading.Event()
                retry=threading.Event();retry_release=threading.Event();calls=[]
                available={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,'service_state':'available'}
                def recover():
                    calls.append(1)
                    if len(calls)==1:first.set();first_release.wait(3)
                    else:retry.set();retry_release.wait(3)
                    return available
                try:
                    with patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                         patch.object(self.controller,'status',return_value=available), \
                         patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'restore history'}],create=True) as history:
                        self.assertTrue(self.view.restore_chat());self.assertTrue(first.wait(1))
                        self.view._retry_status();self.assertTrue(retry.wait(1))
                        if order=='initialize_first':
                            first_release.set();self.pump_until(lambda:not self.view._status_pending)
                        retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                        if order=='retry_first':first_release.set()
                        self.pump_until(lambda:self.view._history_loaded)
                        self.assertEqual(1,history.call_count)
                        self.assertIn('restore history',self.view.transcript.toPlainText())
                finally:first_release.set();retry_release.set()

    def test_initial_history_read_does_not_start_after_consent_or_epoch_changes(self):
        self.job_patch.stop()
        for reset in ('optout','delete'):
            with self.subTest(reset=reset):
                self.view._status_pending=False;self.view._retry_pending=False
                self.view._retain_conversations=True;self.view._history_loaded=False
                self.view._history_retry_requested=False
                entered=threading.Event();release=threading.Event()
                def status():
                    entered.set();release.wait(3)
                    return {'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                            'service_state':'available'}
                try:
                    with patch.object(self.controller,'status',side_effect=status), \
                         patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'old saved'}],create=True) as history:
                        self.assertTrue(self.view._queue_initialize(request_history=True));self.assertTrue(entered.wait(1))
                        if reset=='optout':
                            self.view._preference_epochs['retain_conversations']+=1
                            self.view._update_retention_view(False,False)
                        else:self.view._privacy_chat_deleted()
                        release.set();self.pump_until(lambda:not self.view._status_pending)
                        self.assertEqual(0,history.call_count)
                        self.assertNotIn('old saved',self.view.transcript.toPlainText())
                finally:release.set()

    def test_newer_status_is_not_overwritten_by_late_unpause(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retry_pending=False
        self.view._apply_status({'core_enabled':True,'privacy_paused':True,'service_state':'unavailable',
                                 'retry_available':True,'availability_cause':'timeout'})
        pref_started=threading.Event();pref_release=threading.Event()
        def save(_value):
            pref_started.set();pref_release.wait(3)
            return {'core_enabled':True,'privacy_paused':False,'service_state':'available'}
        denied={'core_enabled':True,'privacy_paused':True,'service_state':'unavailable',
                'retry_available':False,'availability_cause':'permission_denied','message':'Access denied'}
        try:
            with patch.object(self.controller,'set_paused',side_effect=save,create=True), \
                 patch.object(self.controller,'recover_status',return_value=denied,create=True):
                self.view._set_paused(False);self.assertTrue(pref_started.wait(1))
                self.view._retry_status();self.pump_until(lambda:not self.view._retry_pending)
                self.view.state_label.setText('Privacy choices saved')
                pref_release.set();self.pump_until(lambda:'privacy_paused' not in self.view._pending_preferences)
                self.assertFalse(self.view._enabled)
                self.assertTrue(self.view.retry_button.isHidden())
                self.assertEqual('Privacy choices saved',self.view.state_label.accessibleName())
        finally:pref_release.set()

    def test_hidden_restore_after_unavailable_retry_uses_one_history_load(self):
        self.job_patch.stop()
        for cause in ('timeout','permission_denied'):
            with self.subTest(cause=cause):
                self.view._status_pending=False;self.view._retry_pending=False
                self.view._retain_conversations=True;self.view._history_loaded=False
                self.view._history_retry_requested=False;self.view.transcript.clear()
                self.view._set_checkbox(self.view.chat_show_toggle,True)
                offline={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                         'service_state':'unavailable','retry_available':cause=='timeout',
                         'availability_cause':cause,'message':'Offline'}
                self.view._apply_status(offline)
                with patch.object(self.controller,'recover_status',return_value=offline,create=True):
                    self.view._retry_status();self.pump_until(lambda:not self.view._retry_pending)
                self.view._hide_panel()
                entered=threading.Event();release=threading.Event();early=threading.Event()
                def recover():
                    entered.set();release.wait(3)
                    return offline
                def history():
                    if not release.is_set():early.set()
                    return [{'speaker':'You','text':'saved once'}]
                try:
                    with patch.object(self.controller,'recover_status',side_effect=recover,create=True) as recovery, \
                         patch.object(self.controller,'history',side_effect=history,create=True) as history_call:
                        self.assertTrue(self.view.restore_chat());self.assertTrue(entered.wait(1))
                        self.assertFalse(early.wait(.1))
                        self.assertFalse(self.view._history_pending)
                        release.set();self.pump_until(lambda:self.view._history_loaded)
                        self.assertEqual(1,recovery.call_count);self.assertEqual(1,history_call.call_count)
                        self.assertEqual(1,self.view.transcript.toPlainText().count('saved once'))
                        self.assertNotIn('temporarily unavailable',self.view.transcript.toPlainText())
                        self.assertEqual(cause=='permission_denied',self.view.retry_button.isHidden())
                finally:release.set()

    def test_hidden_restore_respects_reported_optout_and_newer_retry(self):
        self.job_patch.stop()
        for scenario in ('reported_optout','superseded'):
            with self.subTest(scenario=scenario):
                self.view._status_pending=False;self.view._retry_pending=False
                self.view._retain_conversations=True;self.view._history_loaded=False
                self.view._history_retry_requested=False;self.view.transcript.clear()
                self.view._set_checkbox(self.view.chat_show_toggle,True)
                offline={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                         'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'}
                self.view._apply_status(offline)
                with patch.object(self.controller,'recover_status',return_value=offline,create=True):
                    self.view._retry_status();self.pump_until(lambda:not self.view._retry_pending)
                self.view._hide_panel()
                entered=threading.Event();release=threading.Event();calls=[]
                def recover():
                    calls.append(1)
                    if len(calls)==1:
                        entered.set();release.wait(3)
                        return {**offline,'retain_conversations':scenario!='reported_optout'}
                    return offline
                try:
                    with patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                         patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'must not appear'}],create=True) as history:
                        self.assertTrue(self.view.restore_chat());self.assertTrue(entered.wait(1))
                        if scenario=='superseded':
                            self.view._retry_status();self.pump_until(lambda:not self.view._retry_pending)
                        release.set();self.pump_until(lambda:not self.view._status_pending)
                        self.assertEqual(0,history.call_count)
                        self.assertNotIn('must not appear',self.view.transcript.toPlainText())
                finally:release.set()

    def test_reopen_after_failed_retry_ignores_older_superseded_history_init(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retry_pending=False
        self.view._retain_conversations=True;self.view._history_loaded=False
        self.view._history_retry_requested=False;self.view.transcript.clear()
        entered=threading.Event();release=threading.Event();status_calls=[]
        offline={'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                 'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'}
        def status():
            status_calls.append(1);entered.set();release.wait(3)
            return offline
        try:
            with patch.object(self.controller,'status',side_effect=status), \
                 patch.object(self.controller,'recover_status',return_value=offline,create=True), \
                 patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'offline saved'}],create=True) as history:
                self.assertTrue(self.view._queue_initialize(request_history=True));self.assertTrue(entered.wait(1))
                self.view._retry_status();self.pump_until(lambda:not self.view._retry_pending)
                self.view.toggle_panel();self.view.toggle_panel()
                self.pump_until(lambda:self.view._history_loaded)
                self.assertEqual(1,len(status_calls));self.assertEqual(1,history.call_count)
                release.set();self.pump_until(lambda:not self.view._status_pending)
                self.assertEqual(1,self.view.transcript.toPlainText().count('offline saved'))
        finally:release.set()

    def test_restore_supersedes_a_queued_local_history_read(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retry_unavailable=True
        self.view._retain_conversations=True;self.view._history_loaded=False
        self.view._history_retry_requested=False;self.view.transcript.clear()
        self.view._set_checkbox(self.view.chat_show_toggle,True)
        local_entered=threading.Event();local_release=threading.Event()
        restore_entered=threading.Event();restore_release=threading.Event()
        start_job=self.view._start_job
        def delayed(kind,operation):
            if kind=='history':
                def queued():
                    local_entered.set();local_release.wait(3)
                    return operation()
                return start_job(kind,queued)
            return start_job(kind,operation)
        def recover():
            restore_entered.set();restore_release.wait(3)
            return {'core_enabled':True,'privacy_paused':False,'retain_conversations':True,'service_state':'available'}
        try:
            with patch.object(self.view,'_start_job',side_effect=delayed), \
                 patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                 patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'current saved'}],create=True) as history:
                self.assertTrue(self.view._queue_local_history());self.assertTrue(local_entered.wait(1))
                old_job=self.view._history_job
                self.assertTrue(self.view.restore_chat());self.assertTrue(restore_entered.wait(1))
                local_release.set();self.pump_until(lambda:old_job not in self.view._signals)
                self.assertEqual(0,history.call_count)
                restore_release.set();self.pump_until(lambda:self.view._history_loaded)
                self.assertEqual(1,history.call_count)
                self.assertEqual(1,self.view.transcript.toPlainText().count('current saved'))
        finally:local_release.set();restore_release.set()

    def test_restore_discards_an_already_running_local_read_before_optout_status(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retry_unavailable=True
        self.view._retain_conversations=True;self.view._history_loaded=False
        self.view._history_retry_requested=False;self.view.transcript.clear()
        self.view._set_checkbox(self.view.chat_show_toggle,True)
        local_entered=threading.Event();local_release=threading.Event()
        restore_entered=threading.Event();restore_release=threading.Event()
        def history():
            local_entered.set();local_release.wait(3)
            return [{'speaker':'You','text':'stale saved'}]
        def recover():
            restore_entered.set();restore_release.wait(3)
            return {'core_enabled':True,'privacy_paused':False,'retain_conversations':False,
                    'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'}
        try:
            with patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                 patch.object(self.controller,'history',side_effect=history,create=True) as history_call:
                self.assertTrue(self.view._queue_local_history());self.assertTrue(local_entered.wait(1))
                old_job=self.view._history_job
                self.assertTrue(self.view.restore_chat());self.assertTrue(restore_entered.wait(1))
                local_release.set();self.pump_until(lambda:old_job not in self.view._signals)
                self.assertNotIn('stale saved',self.view.transcript.toPlainText())
                restore_release.set();self.pump_until(lambda:not self.view._status_pending)
                self.assertEqual(1,history_call.call_count)
                self.assertFalse(self.view._retain_conversations)
                self.assertNotIn('stale saved',self.view.transcript.toPlainText())
        finally:local_release.set();restore_release.set()

    def test_explicit_offline_opt_in_is_not_blocked_by_older_epoch_restore(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retry_unavailable=True
        self.view._retain_conversations=True;self.view._history_loaded=False
        self.view._history_retry_requested=False;self.view.transcript.clear()
        self.view._set_checkbox(self.view.chat_show_toggle,True)
        entered=threading.Event();release=threading.Event()
        def recover():
            entered.set();release.wait(3)
            return {'core_enabled':True,'privacy_paused':False,'retain_conversations':False,
                    'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'}
        try:
            with patch.object(self.controller,'recover_status',side_effect=recover,create=True), \
                 patch.object(self.controller,'set_retention_choices',return_value=None,create=True), \
                 patch.object(self.controller,'history',return_value=[{'speaker':'You','text':'new epoch saved'}],create=True) as history:
                self.assertTrue(self.view.restore_chat());self.assertTrue(entered.wait(1))
                self.view._update_retention_view(False,False)
                self.view._preference_epochs['retain_conversations']+=1
                def choose():
                    dialog=self.app.activeModalWidget()
                    dialog.findChild(QCheckBox,'retainConversations').setChecked(True)
                    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Apply).click()
                QTimer.singleShot(0,choose);self.view._open_privacy_settings()
                self.pump_until(lambda:self.view._history_loaded)
                self.assertEqual(1,history.call_count)
                release.set();self.pump_until(lambda:not self.view._status_pending)
                self.assertTrue(self.view._retain_conversations)
                self.assertEqual(1,history.call_count)
                self.assertEqual(1,self.view.transcript.toPlainText().count('new epoch saved'))
        finally:release.set()

    def test_retry_supersedes_running_local_history_before_it_can_display(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retry_unavailable=True
        self.view._retain_conversations=True;self.view._history_loaded=False
        self.view._history_retry_requested=False;self.view.transcript.clear()
        local_started=threading.Event();local_release=threading.Event()
        retry_started=threading.Event();retry_release=threading.Event()
        def history():
            local_started.set();local_release.wait(3)
            return [{'speaker':'You','text':'stale during retry'}]
        def recover():
            retry_started.set();retry_release.wait(3)
            return {'core_enabled':True,'privacy_paused':False,'retain_conversations':True,
                    'service_state':'unavailable','retry_available':True,'availability_cause':'timeout'}
        try:
            with patch.object(self.controller,'history',side_effect=history,create=True), \
                 patch.object(self.controller,'recover_status',side_effect=recover,create=True):
                self.assertTrue(self.view._queue_local_history());self.assertTrue(local_started.wait(1))
                old_job=self.view._history_job
                self.view._retry_status();self.assertTrue(retry_started.wait(1))
                local_release.set();self.pump_until(lambda:old_job not in self.view._signals)
                self.assertNotIn('stale during retry',self.view.transcript.toPlainText())
                retry_release.set();self.pump_until(lambda:not self.view._retry_pending)
                self.assertFalse(self.view._history_loaded)
                self.assertTrue(self.view._history_retry_requested)
                self.assertNotIn('stale during retry',self.view.transcript.toPlainText())
        finally:local_release.set();retry_release.set()

    def test_reopen_reuses_pending_local_history_after_service_recovers(self):
        self.job_patch.stop()
        self.view._status_pending=False;self.view._retry_unavailable=True
        self.view._retain_conversations=True;self.view._history_loaded=False
        self.view._history_retry_requested=False;self.view.transcript.clear()
        entered=threading.Event();release=threading.Event()
        def history():
            entered.set();release.wait(3)
            return [{'speaker':'You','text':'one local history'}]
        try:
            with patch.object(self.controller,'history',side_effect=history,create=True) as history_call, \
                 patch.object(self.controller,'status') as status:
                self.assertTrue(self.view._queue_local_history());self.assertTrue(entered.wait(1))
                self.view._apply_status({'core_enabled':True,'privacy_paused':False,
                    'retain_conversations':True,'service_state':'available'})
                self.view.toggle_panel();self.view.toggle_panel()
                self.assertEqual(0,status.call_count)
                release.set();self.pump_until(lambda:self.view._history_loaded)
                self.assertEqual(1,history_call.call_count);self.assertEqual(0,status.call_count)
                self.assertEqual(1,self.view.transcript.toPlainText().count('one local history'))
        finally:release.set()


if __name__=='__main__':unittest.main()
