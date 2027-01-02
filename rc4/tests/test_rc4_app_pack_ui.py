"""Offline GUI checks for the App Packs chooser; no package helper is run."""
import os
import builtins
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'opt' / 'herizon'))

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLabel, QPushButton, QPlainTextEdit
from li import app_pack_ui as ui


CATALOG = {
    'packs': {'core': 'Core', 'office': 'Office', 'science': 'Science'},
    'entries': [
        {'name': 'base-app', 'pack': 'core', 'core': True},
        {'name': 'office-app', 'pack': 'office', 'core': False},
        {'name': 'science-app', 'pack': 'science', 'core': False},
    ],
}
COMPOSITIONS = [
    {'kind': 'essential', 'id': 'essential', 'label': 'Essential Desktop', 'count': 4},
    {'kind': 'capability', 'id': 'drawing', 'label': 'Drawing', 'count': 2},
]
AVAILABLE = {'state': 'consent-required', 'text': 'Verified offline plan',
             'plan': {'unresolved_required': [], 'partial': False}}
REFUSED = {'state': 'refused', 'text': 'Collection plan\nNo verified closure; nothing was installed.\nMore details.',
           'plan': {'refusals': ['No verified closure; nothing was installed.']}}


def spin_until(predicate, timeout=3):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    QApplication.processEvents()
    return bool(predicate())


def immediate_discovery(compositions, emit, *, stop):
    for item, result in zip(compositions, (AVAILABLE, REFUSED)):
        if not stop.is_set():
            emit(item, result)


class AppPackChooserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_unavailable_compositions_require_explicit_filter(self):
        ordinary = ui.collection_rows(CATALOG, COMPOSITIONS, layer_reason='inputs missing')
        self.assertEqual([value for _, value in ordinary], ['office', 'science'])
        shown = ui.collection_rows(CATALOG, COMPOSITIONS, layer_reason='inputs missing',
                                   show_unavailable=True)
        self.assertEqual(len(shown), 4)
        self.assertEqual(shown[2][1], ('vnext', 'essential', 'essential'))
        self.assertTrue(all(label.endswith('(unavailable)') for label, _ in shown[2:]))

    def test_available_compositions_are_listed_by_default(self):
        rows = ui.collection_rows(CATALOG, COMPOSITIONS, layer_reason=None)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[-1][1], ('vnext', 'capability', 'drawing'))
        self.assertNotIn('unavailable', rows[-1][0])

    def test_collection_count_labels_use_singular_only_for_one(self):
        catalog = {'packs': {'core': 'Core', 'empty': 'Empty', 'single': 'Single', 'multiple': 'Multiple'},
                   'entries': [{'name': 'base', 'pack': 'core', 'core': True},
                               {'name': 'one', 'pack': 'single', 'core': False},
                               {'name': 'two', 'pack': 'multiple', 'core': False},
                               {'name': 'three', 'pack': 'multiple', 'core': False}]}
        choices = [{'kind': 'capability', 'id': 'empty', 'label': 'Empty', 'count': 0},
                   {'kind': 'capability', 'id': 'single', 'label': 'Single', 'count': 1},
                   {'kind': 'capability', 'id': 'multiple', 'label': 'Multiple', 'count': 2}]
        results = {('vnext', 'capability', choice['id']):
                   (REFUSED if choice['id'] == 'single' else AVAILABLE) for choice in choices}
        rows = ui.collection_rows(catalog, choices, results=results, show_unavailable=True)
        self.assertEqual(rows, [('Empty — 0 selections', 'empty'),
                                ('Single — 1 selection', 'single'),
                                ('Multiple — 2 selections', 'multiple'),
                                ('Additional: Empty — 0 items', ('vnext', 'capability', 'empty')),
                                ('Additional: Single — 1 item (unavailable)', ('vnext', 'capability', 'single')),
                                ('Additional: Multiple — 2 items', ('vnext', 'capability', 'multiple'))])
        combo = QComboBox()
        ui.populate_collection_choices(combo, rows)
        self.assertEqual([(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())], rows)

    def test_individual_plan_results_control_visibility(self):
        results = {('vnext', 'essential', 'essential'): AVAILABLE,
                   ('vnext', 'capability', 'drawing'): REFUSED}
        rows = ui.collection_rows(CATALOG, COMPOSITIONS, results=results)
        self.assertEqual([item for _, item in rows], ['office', 'science', ('vnext','essential','essential')])
        rows = ui.collection_rows(CATALOG, COMPOSITIONS, results=results, show_unavailable=True)
        self.assertEqual(rows[-1][1], ('vnext','capability','drawing'))
        self.assertTrue(rows[-1][0].endswith('(unavailable)'))
        pending = ui.collection_rows(CATALOG, COMPOSITIONS, results={}, show_unavailable=True)
        self.assertEqual(len(pending), 2)

    def test_discovery_loads_once_and_keeps_each_plan_result(self):
        calls=[]; results=[]; inputs={'fake':'snapshot'}
        def load():
            calls.append('load'); return inputs
        def describe(kind, ident, received):
            self.assertIs(received, inputs)
            calls.append((kind, ident))
            return AVAILABLE if ident == 'essential' else REFUSED
        ui.discover_compositions(COMPOSITIONS, lambda choice, result: results.append((choice['id'], result)),
                                 load_inputs=load, describe=describe)
        self.assertEqual(calls, ['load', ('essential','essential'), ('capability','drawing')])
        self.assertEqual([result['state'] for _,result in results], ['consent-required','refused'])
        self.assertNotIn('plan', results[0][1])
        failed=[]
        def unavailable(): raise OSError('snapshot missing')
        ui.discover_compositions(COMPOSITIONS, lambda choice, result: failed.append(result), load_inputs=unavailable)
        self.assertEqual(len(failed), 2)
        self.assertTrue(all('snapshot missing' in result['text'] for result in failed))

    def test_discovery_import_error_exception_and_cancellation_are_explicit(self):
        imported = builtins.__import__
        def broken(name, *args, **kwargs):
            if name == 'li.app_pack_task':
                raise ImportError('missing planning module')
            return imported(name, *args, **kwargs)
        failed=[]
        with patch('builtins.__import__', side_effect=broken):
            ui.discover_compositions(COMPOSITIONS, lambda choice, result: failed.append(result))
        self.assertEqual(len(failed), 2)
        self.assertTrue(all(item['state']=='invalid-selection' and 'missing planning module' in item['text']
                            for item in failed))
        records=[]
        def describe(_kind, ident, _inputs):
            if ident=='essential': raise RuntimeError('synthetic')
            return AVAILABLE
        ui.discover_compositions(COMPOSITIONS, lambda choice,result: records.append(result),
                                 load_inputs=lambda: {}, describe=describe)
        self.assertEqual([x['state'] for x in records], ['invalid-selection','consent-required'])
        stopped=threading.Event(); records=[]
        def once(choice,result):
            records.append(result); stopped.set()
        ui.discover_compositions(COMPOSITIONS, once, stop=stopped, load_inputs=lambda: {},
                                 describe=lambda *_: AVAILABLE)
        self.assertEqual(len(records),1)

    def test_filter_retains_selection_without_transient_events(self):
        combo = QComboBox()
        ui.populate_collection_choices(combo, ui.collection_rows(CATALOG, COMPOSITIONS,
                                                                  layer_reason='missing'))
        combo.setCurrentIndex(1)
        events = []
        combo.currentIndexChanged.connect(events.append)
        ui.populate_collection_choices(combo, ui.collection_rows(CATALOG, COMPOSITIONS,
            layer_reason='missing', show_unavailable=True))
        self.assertEqual(combo.currentData(), 'science')
        self.assertEqual(events, [])
        combo.setCurrentIndex(3)
        ui.populate_collection_choices(combo, ui.collection_rows(CATALOG, COMPOSITIONS,
                                                                  layer_reason='missing'))
        self.assertEqual(combo.currentData(), 'office')

    def run_gui(self, callback, *, discovery=immediate_discovery, recheck=None, confirm=None, request=None,
                legacy_request=None, compositions=None, catalog_error=None):
        testcase = self
        threads = []
        thread_type = threading.Thread
        def thread_factory(*args, **kwargs):
            thread = thread_type(*args, **kwargs)
            threads.append(thread)
            return thread
        class FakeApplication:
            def exec(self):
                windows = [w for w in QApplication.topLevelWidgets()
                           if w.windowTitle() == 'Herizon app packs' and w.isVisible()]
                testcase.assertEqual(len(windows), 1)
                window = windows[0]
                try:
                    callback(window)
                finally:
                    window.close()
                    for thread in threads:
                        thread.join(timeout=3)
                    QApplication.processEvents()
                    window.deleteLater()
                    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                    QApplication.processEvents()
                return 0
        with patch.object(ui, 'QApplication', return_value=FakeApplication()), \
             patch.object(ui, 'load_catalog', return_value=CATALOG), \
             patch.object(ui, 'vnext_choices', return_value=compositions if compositions is not None else COMPOSITIONS,
                          side_effect=catalog_error), \
             patch.object(ui, 'discover_compositions', side_effect=discovery), \
             patch.object(ui.threading, 'Thread', side_effect=thread_factory), \
             patch.object(ui, 'describe_installed_selection', side_effect=recheck or (lambda *_: AVAILABLE)), \
             patch.object(ui, 'confirm_installation', side_effect=confirm or (lambda *a, **k: False)), \
             patch.object(ui, 'request_composition', side_effect=request or (lambda *_: ui.PackRequestResult(0))), \
             patch.object(ui, 'request_pack', side_effect=legacy_request or (lambda *_: ui.PackRequestResult(0))), \
             patch.object(ui, 'style_window'):
            self.assertEqual(ui.main(), 0)
            self.assertTrue(all(not thread.is_alive() for thread in threads))

    def test_discovery_is_responsive_and_refused_choices_are_inspectable(self):
        started, release = threading.Event(), threading.Event()
        worker_ids=[]; ui_ids=[]; original=ui.populate_collection_choices
        def blocked(compositions, emit, *, stop):
            worker_ids.append(threading.get_ident()); started.set(); release.wait(2)
            immediate_discovery(compositions, emit, stop=stop)
        def track_ui(*args, **kwargs):
            ui_ids.append(threading.get_ident()); return original(*args, **kwargs)
        def inspect(window):
            combo=window.findChild(QComboBox); toggle=window.findChild(QCheckBox)
            detail=window.findChild(QPlainTextEdit); install=next(b for b in window.findChildren(QPushButton)
                                                                  if b.text()=='Install selected pack')
            self.assertTrue(started.wait(1))
            self.assertEqual(combo.count(),2)
            combo.setCurrentIndex(1); toggle.setChecked(True)
            self.assertEqual(combo.currentData(),'science')
            release.set()
            self.assertTrue(spin_until(lambda: combo.count()==4))
            self.assertEqual(combo.currentData(),'science')
            combo.setCurrentIndex(3)
            self.assertFalse(install.isEnabled())
            self.assertIn('No verified closure', detail.toPlainText())
            toggle.setChecked(False)
            self.assertEqual(combo.count(),3)
            self.assertTrue(install.isEnabled())
        with patch.object(ui, 'populate_collection_choices', side_effect=track_ui):
            self.run_gui(inspect, discovery=blocked)
        self.assertTrue(worker_ids and all(x != threading.get_ident() for x in worker_ids))
        self.assertTrue(ui_ids and all(x == threading.get_ident() for x in ui_ids))

    def test_recheck_rejects_stale_selection_before_confirmation(self):
        started, release, returned = threading.Event(), threading.Event(), threading.Event()
        confirmed=[]; requested=[]
        def recheck(*_):
            started.set(); release.wait(2); returned.set(); return AVAILABLE
        def inspect(window):
            combo=window.findChild(QComboBox); install=next(b for b in window.findChildren(QPushButton)
                                                                  if b.text()=='Install selected pack')
            delivered=[]
            window.findChild(ui.Result).rechecked.connect(lambda *args: delivered.append(args), Qt.QueuedConnection)
            self.assertTrue(spin_until(lambda: combo.count()==3))
            combo.setCurrentIndex(2); install.click(); self.assertTrue(started.wait(1))
            self.assertFalse(install.isEnabled())
            combo.setCurrentIndex(0); combo.setCurrentIndex(2)  # ABA must still invalidate the old check.
            release.set(); self.assertTrue(returned.wait(1))
            self.assertTrue(spin_until(lambda: bool(delivered)))
            self.assertEqual(confirmed,[]); self.assertEqual(requested,[])
        self.run_gui(inspect, recheck=recheck,
                     confirm=lambda *a,**k: confirmed.append(True) or True,
                     request=lambda *a: requested.append(a) or ui.PackRequestResult(0))

    def test_fresh_refusal_never_prompts_or_runs(self):
        confirmed=[]; requested=[]
        def inspect(window):
            combo=window.findChild(QComboBox); install=next(b for b in window.findChildren(QPushButton)
                                                                  if b.text()=='Install selected pack')
            status=window.findChild(QLabel,'packStatus')
            detail=window.findChild(QPlainTextEdit)
            self.assertTrue(spin_until(lambda: combo.count()==3))
            combo.setCurrentIndex(2); install.click()
            self.assertTrue(spin_until(lambda: 'No verified closure' in status.text()))
            self.assertEqual(combo.currentData(),('vnext','essential','essential'))
            self.assertTrue(combo.currentText().endswith('(unavailable)'))
            self.assertFalse(install.isEnabled())
            self.assertEqual(detail.toPlainText(),REFUSED['text'])
            self.assertNotIn('\n',status.text()); self.assertLess(len(status.text()),220)
            install.clicked.emit()  # Defensive: even a programmatic signal stays concise.
            self.assertNotIn('\n',status.text()); self.assertLess(len(status.text()),220)
            self.assertEqual(confirmed,[]); self.assertEqual(requested,[])
        self.run_gui(inspect, recheck=lambda *_: REFUSED,
                     confirm=lambda *a,**k: confirmed.append(True) or True,
                     request=lambda *a: requested.append(a) or ui.PackRequestResult(0))

    def test_recheck_exception_refuses_without_leaving_controls_stuck(self):
        prompts=[]
        def fail(*_): raise RuntimeError('synthetic failure')
        def inspect(window):
            combo=window.findChild(QComboBox);status=window.findChild(QLabel,'packStatus')
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            self.assertTrue(spin_until(lambda:combo.count()==3))
            combo.setCurrentIndex(2);install.click()
            self.assertTrue(spin_until(lambda:'Could not verify' in status.text()))
            self.assertFalse(install.isEnabled());self.assertEqual(prompts,[])
            combo.setCurrentIndex(0);self.assertTrue(install.isEnabled())
        self.run_gui(inspect,recheck=fail,confirm=lambda *a,**k:prompts.append(True) or True)

    def test_fresh_plan_is_confirmed_before_request(self):
        sequence=[]; requested=threading.Event()
        def recheck(*_):
            sequence.append('recheck'); return AVAILABLE
        def confirm(*_args,**_kwargs):
            sequence.append('confirm'); return True
        def request(*_args):
            sequence.append('request'); requested.set(); return ui.PackRequestResult(0)
        def inspect(window):
            combo=window.findChild(QComboBox); install=next(b for b in window.findChildren(QPushButton)
                                                                  if b.text()=='Install selected pack')
            done=[]
            window.findChild(ui.Result).done.connect(lambda result: done.append(result), Qt.QueuedConnection)
            self.assertTrue(spin_until(lambda: combo.count()==3))
            combo.setCurrentIndex(2); install.click()
            self.assertTrue(spin_until(lambda: requested.is_set() and bool(done)))
            self.assertEqual(sequence[:3],['recheck','confirm','request'])
        self.run_gui(inspect, recheck=recheck, confirm=confirm, request=request)

    def test_changed_plan_requires_review_and_another_click(self):
        changed={'state':'consent-required', 'text':'Updated plan\nReview the changed package list.',
                 'plan':{'unresolved_required':[], 'partial':False}}
        prompts=[]; calls=[]; done=[]
        def inspect(window):
            combo=window.findChild(QComboBox); detail=window.findChild(QPlainTextEdit)
            status=window.findChild(QLabel,'packStatus')
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            window.findChild(ui.Result).done.connect(lambda result:done.append(result),Qt.QueuedConnection)
            self.assertTrue(spin_until(lambda:combo.count()==3))
            combo.setCurrentIndex(2); install.click()
            self.assertTrue(spin_until(lambda:'plan changed' in status.text().lower()))
            self.assertEqual(detail.toPlainText(),changed['text'])
            self.assertEqual(prompts,[]);self.assertEqual(calls,[])
            self.assertTrue(install.isEnabled())
            install.click();self.assertTrue(spin_until(lambda:bool(done)))
            self.assertEqual(prompts,[True]);self.assertEqual(len(calls),1)
        self.run_gui(inspect, recheck=lambda *_:changed,
                     confirm=lambda *a,**k:prompts.append(True) or True,
                     request=lambda *a:calls.append(a) or ui.PackRequestResult(0))

    def test_selection_aba_during_confirmation_never_launches(self):
        requested=[]; holder={}
        def confirm(*_args,**_kwargs):
            combo=holder['combo']; combo.setCurrentIndex(0); combo.setCurrentIndex(2)
            return True
        def inspect(window):
            combo=window.findChild(QComboBox);holder['combo']=combo
            status=window.findChild(QLabel,'packStatus')
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            self.assertTrue(spin_until(lambda:combo.count()==3))
            combo.setCurrentIndex(2);install.click()
            self.assertTrue(spin_until(lambda:'No package request was made' in status.text()))
            self.assertEqual(requested,[])
        self.run_gui(inspect, confirm=confirm,
                     request=lambda *a:requested.append(a) or ui.PackRequestResult(0))

    def test_recheck_finishing_with_popup_open_requires_another_click(self):
        started=threading.Event();release=threading.Event();delivered=[];prompts=[]
        def recheck(*_): started.set();release.wait(2);return AVAILABLE
        def inspect(window):
            combo=window.findChild(QComboBox);status=window.findChild(QLabel,'packStatus')
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            window.findChild(ui.Result).rechecked.connect(lambda *a:delivered.append(a),Qt.QueuedConnection)
            self.assertTrue(spin_until(lambda:combo.count()==3))
            combo.setCurrentIndex(2);install.click();self.assertTrue(started.wait(1))
            combo.showPopup();QApplication.processEvents();self.assertTrue(combo.view().isVisible())
            release.set();self.assertTrue(spin_until(lambda:bool(delivered)))
            self.assertEqual(prompts,[]);self.assertIn('select Install again',status.text())
            combo.hidePopup();QApplication.processEvents();self.assertTrue(install.isEnabled())
        self.run_gui(inspect,recheck=recheck,confirm=lambda *a,**k:prompts.append(True) or True)

    def test_popup_container_hide_flushes_deferred_discovery(self):
        started=threading.Event();release=threading.Event()
        def discover(compositions,emit,*,stop):
            emit(compositions[0],AVAILABLE);started.set();release.wait(3)
            if not stop.is_set():emit(compositions[1],AVAILABLE)
        def inspect(window):
            combo=window.findChild(QComboBox);scan=window.findChild(QLabel,'discoveryStatus')
            self.assertTrue(started.wait(1));self.assertTrue(spin_until(lambda:combo.count()==3))
            combo.showPopup();QApplication.processEvents();self.assertTrue(combo.view().isVisible())
            release.set();self.assertTrue(spin_until(lambda:'2 additional collections available' in scan.text()))
            self.assertEqual(combo.count(),3)
            combo.view().window().hide()
            self.assertTrue(spin_until(lambda:combo.count()==4))
        self.run_gui(inspect,discovery=discover)

    def test_popup_container_hide_flushes_recheck_and_enables_install(self):
        started=threading.Event();release=threading.Event();delivered=[]
        def recheck(*_):started.set();release.wait(3);return AVAILABLE
        def inspect(window):
            combo=window.findChild(QComboBox);detail=window.findChild(QPlainTextEdit)
            status=window.findChild(QLabel,'packStatus')
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            window.findChild(ui.Result).rechecked.connect(lambda *a:delivered.append(a),Qt.QueuedConnection)
            self.assertTrue(spin_until(lambda:combo.count()==3))
            combo.setCurrentIndex(2);install.click();self.assertTrue(started.wait(1))
            combo.showPopup();QApplication.processEvents();release.set()
            self.assertTrue(spin_until(lambda:bool(delivered)))
            self.assertIn('select Install again',status.text());self.assertFalse(install.isEnabled())
            combo.view().window().hide()
            self.assertTrue(spin_until(install.isEnabled))
            self.assertEqual(detail.toPlainText(),AVAILABLE['text'])
        self.run_gui(inspect,recheck=recheck)

    def test_popup_container_close_flushes_deferred_discovery(self):
        started=threading.Event();release=threading.Event()
        def discover(compositions,emit,*,stop):
            emit(compositions[0],AVAILABLE);started.set();release.wait(3)
            if not stop.is_set():emit(compositions[1],AVAILABLE)
        def inspect(window):
            combo=window.findChild(QComboBox);scan=window.findChild(QLabel,'discoveryStatus')
            self.assertTrue(started.wait(1));self.assertTrue(spin_until(lambda:combo.count()==3))
            combo.showPopup();QApplication.processEvents();self.assertTrue(combo.view().isVisible())
            release.set();self.assertTrue(spin_until(lambda:'2 additional collections available' in scan.text()))
            self.assertEqual(combo.count(),3)
            combo.view().window().close()
            self.assertTrue(spin_until(lambda:combo.count()==4))
            combo.showPopup();QApplication.processEvents();self.assertTrue(combo.view().isVisible())
            combo.hidePopup()
        self.run_gui(inspect,discovery=discover)

    def test_refresh_during_recheck_cannot_bypass_review_or_leave_bad_label(self):
        changed={'state':'consent-required','text':'Updated verified plan',
                 'plan':{'unresolved_required':[],'partial':False}}
        for refreshed in (changed,REFUSED):
            with self.subTest(refresh_state=refreshed['state']):
                scans=[];refresh_started=threading.Event();release_refresh=threading.Event()
                recheck_started=threading.Event();release_recheck=threading.Event();prompts=[];requests=[]
                def discover(compositions,emit,*,stop):
                    scans.append(stop)
                    if len(scans)==1:immediate_discovery(compositions,emit,stop=stop);return
                    refresh_started.set();release_refresh.wait(3)
                    if not stop.is_set():
                        emit(compositions[0],refreshed);emit(compositions[1],REFUSED)
                def recheck(*_):recheck_started.set();release_recheck.wait(3);return changed
                def inspect(window):
                    combo=window.findChild(QComboBox);detail=window.findChild(QPlainTextEdit)
                    status=window.findChild(QLabel,'packStatus');scan=window.findChild(QLabel,'discoveryStatus')
                    install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
                    self.assertTrue(spin_until(lambda:'1 additional collections available; 1 unavailable.' in scan.text()))
                    install.click();self.assertTrue(spin_until(refresh_started.is_set))
                    combo.setCurrentIndex(2);self.assertEqual(detail.toPlainText(),AVAILABLE['text'])
                    install.click();self.assertTrue(recheck_started.wait(1));release_refresh.set()
                    self.assertTrue(spin_until(lambda:detail.toPlainText()==refreshed['text']))
                    release_recheck.set()
                    self.assertTrue(spin_until(lambda:'plan changed' in status.text().lower()))
                    self.assertEqual(prompts,['office']);self.assertEqual(requests,[])
                    self.assertEqual(detail.toPlainText(),changed['text'])
                    self.assertFalse(combo.currentText().endswith('(unavailable)'))
                    self.assertTrue(install.isEnabled());install.click()
                    self.assertTrue(spin_until(lambda:bool(requests)))
                    self.assertEqual(len(prompts),2)
                self.run_gui(inspect,discovery=discover,recheck=recheck,
                             confirm=lambda _w,label,**_k:prompts.append(label) or True,
                             request=lambda *a:requests.append(a) or ui.PackRequestResult(0))

    def test_old_discovery_cannot_overwrite_new_scan_after_install(self):
        first_started=threading.Event(); release_first=threading.Event(); first_done=threading.Event()
        generations=[]
        def discover(compositions, emit, *, stop):
            generations.append(stop)
            if len(generations)==1:
                first_started.set(); release_first.wait(2)
                emit(compositions[0], REFUSED)
                first_done.set()
            else:
                immediate_discovery(compositions, emit, stop=stop)
        def inspect(window):
            combo=window.findChild(QComboBox); install=next(b for b in window.findChildren(QPushButton)
                                                                  if b.text()=='Install selected pack')
            self.assertTrue(first_started.wait(1))
            self.assertEqual(combo.count(),2)
            install.click()  # The ordinary pack remains usable while discovery runs.
            self.assertTrue(spin_until(lambda: len(generations)>=2 and combo.count()==3))
            self.assertTrue(generations[0].is_set())
            release_first.set(); self.assertTrue(first_done.wait(1))
            QApplication.processEvents()
            self.assertEqual(combo.count(),3)
            self.assertEqual(combo.itemData(2),('vnext','essential','essential'))
        self.run_gui(inspect, discovery=discover, confirm=lambda *a,**k: True)

    def test_auth_cancel_keeps_selection_and_does_not_restart_completed_scan(self):
        scans=[]; done=[]
        def discover(compositions, emit, *, stop):
            scans.append(stop); immediate_discovery(compositions,emit,stop=stop)
        def inspect(window):
            combo=window.findChild(QComboBox); status=window.findChild(QLabel,'packStatus')
            scan_status=window.findChild(QLabel,'discoveryStatus')
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            window.findChild(ui.Result).done.connect(lambda result:done.append(result),Qt.QueuedConnection)
            self.assertTrue(spin_until(lambda:'1 additional collections available; 1 unavailable.' in scan_status.text()))
            combo.setCurrentIndex(2); install.click()
            self.assertTrue(spin_until(lambda:bool(done)))
            self.assertIn('Authentication cancelled',status.text())
            self.assertEqual(combo.currentData(),('vnext','essential','essential'))
            self.assertTrue(install.isEnabled()); self.assertEqual(len(scans),1)
        self.run_gui(inspect, discovery=discover, confirm=lambda *a,**k:True,
                     request=lambda *_:ui.PackRequestResult(126,True))

    def test_auth_cancel_resumes_only_previously_unchecked_choices(self):
        first_started=threading.Event();release_first=threading.Event();scans=[];done=[]
        def discover(compositions,emit,*,stop):
            scans.append([x['id'] for x in compositions])
            if len(scans)==1:
                emit(compositions[0],AVAILABLE);first_started.set();release_first.wait(2)
            else:
                for item in compositions: emit(item,REFUSED)
        def inspect(window):
            combo=window.findChild(QComboBox);status=window.findChild(QLabel,'packStatus')
            scan_status=window.findChild(QLabel,'discoveryStatus')
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            window.findChild(ui.Result).done.connect(lambda result:done.append(result),Qt.QueuedConnection)
            self.assertTrue(first_started.wait(1));self.assertTrue(spin_until(lambda:combo.count()==3))
            combo.setCurrentIndex(2);install.click()
            self.assertTrue(spin_until(lambda:bool(done) and len(scans)==2))
            self.assertEqual(scans,[['essential','drawing'],['drawing']])
            self.assertTrue(spin_until(lambda:'1 additional collections available; 1 unavailable.' in scan_status.text()))
            self.assertEqual(combo.currentData(),('vnext','essential','essential'))
            self.assertIn('Authentication cancelled',status.text());release_first.set()
        self.run_gui(inspect,discovery=discover,confirm=lambda *a,**k:True,
                     request=lambda *_:ui.PackRequestResult(126,True))

    def test_auth_cancel_resumes_incomplete_post_install_refresh(self):
        scans=[];refresh_started=threading.Event();release_old=threading.Event();done=[]
        refreshed={'state':'consent-required','text':'Refreshed drawing plan',
                   'plan':{'unresolved_required':[],'partial':False}}
        def discover(compositions,emit,*,stop):
            scans.append([item['id'] for item in compositions])
            if len(scans)==1:immediate_discovery(compositions,emit,stop=stop);return
            if len(scans)==2:
                emit(compositions[0],AVAILABLE);refresh_started.set();release_old.wait(3)
                if not stop.is_set():emit(compositions[1],REFUSED)
                return
            for item in compositions:emit(item,refreshed)
        def inspect(window):
            combo=window.findChild(QComboBox);status=window.findChild(QLabel,'packStatus')
            scan=window.findChild(QLabel,'discoveryStatus');detail=window.findChild(QPlainTextEdit)
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            window.findChild(ui.Result).done.connect(lambda result:done.append(result),Qt.QueuedConnection)
            self.assertTrue(spin_until(lambda:'1 additional collections available; 1 unavailable.' in scan.text()))
            install.click()
            self.assertTrue(spin_until(lambda:refresh_started.is_set() and '1/2' in scan.text()))
            combo.setCurrentIndex(2);install.click()
            self.assertTrue(spin_until(lambda:len(done)==2 and len(scans)==3))
            self.assertEqual(scans,[['essential','drawing'],['essential','drawing'],['drawing']])
            self.assertTrue(spin_until(lambda:combo.count()==4))
            combo.setCurrentIndex(3);self.assertEqual(detail.toPlainText(),refreshed['text'])
            self.assertIn('Authentication cancelled',status.text())
            release_old.set()
        self.run_gui(inspect,discovery=discover,confirm=lambda *a,**k:True,
                     request=lambda *_:ui.PackRequestResult(126,True))

    def test_auth_cancel_preserves_empty_or_failed_catalog_message(self):
        for error,expected in ((None,'No additional collections are listed.'),
                               (RuntimeError('synthetic'),'Additional collections are unavailable (RuntimeError).')):
            with self.subTest(catalog_error=bool(error)):
                done=[]
                def inspect(window):
                    scan=window.findChild(QLabel,'discoveryStatus')
                    install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
                    window.findChild(ui.Result).done.connect(lambda result:done.append(result),Qt.QueuedConnection)
                    self.assertEqual(scan.text(),expected)
                    install.click();self.assertTrue(spin_until(lambda:bool(done)))
                    self.assertEqual(scan.text(),expected)
                self.run_gui(inspect,compositions=[],catalog_error=error,confirm=lambda *a,**k:True,
                             legacy_request=lambda *_:ui.PackRequestResult(126,True))

    def test_refresh_keeps_selected_item_even_if_it_becomes_unavailable(self):
        scans=[]; refresh_started=threading.Event(); refresh_release=threading.Event(); done=[]
        def discover(compositions, emit, *, stop):
            scans.append(stop)
            if len(scans)==1:
                immediate_discovery(compositions,emit,stop=stop)
            else:
                refresh_started.set(); refresh_release.wait(2)
                for item in compositions:
                    if not stop.is_set(): emit(item,REFUSED)
        def inspect(window):
            combo=window.findChild(QComboBox); detail=window.findChild(QPlainTextEdit)
            scan_status=window.findChild(QLabel,'discoveryStatus')
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            window.findChild(ui.Result).done.connect(lambda result:done.append(result),Qt.QueuedConnection)
            self.assertTrue(spin_until(lambda:'1 additional collections available; 1 unavailable.' in scan_status.text()))
            combo.setCurrentIndex(2); install.click()
            self.assertTrue(spin_until(lambda:bool(done) and refresh_started.is_set()))
            self.assertEqual(combo.currentData(),('vnext','essential','essential'))
            self.assertEqual(detail.toPlainText(),AVAILABLE['text'])
            refresh_release.set()
            self.assertTrue(spin_until(lambda:'0 additional collections available; 2 unavailable.' in scan_status.text()))
            self.assertEqual(combo.currentData(),('vnext','essential','essential'))
            self.assertTrue(combo.currentText().endswith('(unavailable)'))
            self.assertFalse(install.isEnabled());self.assertEqual(detail.toPlainText(),REFUSED['text'])
        self.run_gui(inspect, discovery=discover, confirm=lambda *a,**k:True)

    def test_inflight_refresh_cannot_overwrite_a_newer_recheck(self):
        scans=[];refresh_started=threading.Event();release_refresh=threading.Event()
        changed={'state':'consent-required','text':'Newer verified plan',
                 'plan':{'unresolved_required':[],'partial':False}}
        prompts=[]
        def discover(compositions,emit,*,stop):
            scans.append(stop)
            if len(scans)>1:
                refresh_started.set();release_refresh.wait(2)
            immediate_discovery(compositions,emit,stop=stop)
        def inspect(window):
            combo=window.findChild(QComboBox);detail=window.findChild(QPlainTextEdit)
            status=window.findChild(QLabel,'packStatus');scan=window.findChild(QLabel,'discoveryStatus')
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            self.assertTrue(spin_until(lambda:'1 additional collections available; 1 unavailable.' in scan.text()))
            install.click()  # Finish a standard pack, then hold the refresh.
            self.assertTrue(spin_until(refresh_started.is_set))
            combo.setCurrentIndex(2);install.click()
            self.assertTrue(spin_until(lambda:'plan changed' in status.text().lower()))
            self.assertEqual(detail.toPlainText(),changed['text'])
            release_refresh.set()
            self.assertTrue(spin_until(lambda:'1 additional collections available; 1 unavailable.' in scan.text()))
            self.assertEqual(detail.toPlainText(),changed['text'])
            self.assertEqual(prompts,[True])  # Only the earlier standard pack was confirmed.
        self.run_gui(inspect,discovery=discover,recheck=lambda *_:changed,
                     confirm=lambda *a,**k:prompts.append(True) or True)

    def test_request_error_restores_controls(self):
        def fail(*_):
            raise RuntimeError('synthetic helper failure')
        def inspect(window):
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            status=window.findChild(QLabel,'packStatus')
            install.click()
            self.assertTrue(spin_until(lambda: 'Installation failed.' in status.text()))
            self.assertTrue(install.isEnabled())
        self.run_gui(inspect, confirm=lambda *a,**k: True, legacy_request=fail)

    def test_close_cancels_discovery_and_discards_late_results(self):
        started=threading.Event();release=threading.Event();returned=threading.Event();stops=[]
        def discover(compositions,emit,*,stop):
            stops.append(stop);started.set();release.wait(2)
            emit(compositions[0],AVAILABLE);returned.set()
        def inspect(window):
            combo=window.findChild(QComboBox)
            self.assertTrue(started.wait(1));self.assertEqual(combo.count(),2)
            window.close();self.assertTrue(stops[0].is_set())
            release.set();self.assertTrue(returned.wait(1));QApplication.processEvents()
            self.assertEqual(combo.count(),2);self.assertEqual(len(stops),1)
        self.run_gui(inspect,discovery=discover)

    def test_close_during_recheck_never_prompts(self):
        started=threading.Event();release=threading.Event();prompts=[];requests=[];delivered=[]
        def recheck(*_):
            started.set();release.wait(2);return AVAILABLE
        def inspect(window):
            combo=window.findChild(QComboBox)
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            window.findChild(ui.Result).rechecked.connect(lambda *a:delivered.append(a),Qt.QueuedConnection)
            self.assertTrue(spin_until(lambda:combo.count()==3))
            combo.setCurrentIndex(2);install.click();self.assertTrue(started.wait(1))
            window.close();release.set();self.assertTrue(spin_until(lambda:bool(delivered)))
            self.assertEqual(prompts,[]);self.assertEqual(requests,[])
        self.run_gui(inspect,recheck=recheck,confirm=lambda *a,**k:prompts.append(True) or True,
                     request=lambda *a:requests.append(a) or ui.PackRequestResult(0))

    def test_close_during_confirmation_does_not_update_status_or_request(self):
        requests=[]
        def confirm(window,*_args,**_kwargs):
            window.close()
            return False
        def inspect(window):
            status=window.findChild(QLabel,'packStatus')
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            before=status.text();install.click()
            self.assertEqual(status.text(),before);self.assertEqual(requests,[])
        self.run_gui(inspect,confirm=confirm,legacy_request=lambda *a:requests.append(a) or ui.PackRequestResult(0))

    def test_close_during_install_does_not_restart_discovery(self):
        started=threading.Event();release=threading.Event();scans=[];done=[]
        def discover(compositions,emit,*,stop):
            scans.append(stop);immediate_discovery(compositions,emit,stop=stop)
        def request(*_):
            started.set();release.wait(2);return ui.PackRequestResult(0)
        def inspect(window):
            combo=window.findChild(QComboBox)
            install=next(b for b in window.findChildren(QPushButton) if b.text()=='Install selected pack')
            window.findChild(ui.Result).done.connect(lambda result:done.append(result),Qt.QueuedConnection)
            self.assertTrue(spin_until(lambda:combo.count()==3))
            combo.setCurrentIndex(2);install.click();self.assertTrue(spin_until(started.is_set))
            window.close();release.set();self.assertTrue(spin_until(lambda:bool(done)))
            self.assertEqual(len(scans),1);self.assertTrue(scans[0].is_set())
        self.run_gui(inspect,discovery=discover,confirm=lambda *a,**k:True,request=request)

    def test_streaming_56_choices_preserves_popup_and_detail_selection(self):
        choices=[{'kind':'capability','id':'choice-%d'%i,'label':'Choice %d'%i,'count':1}
                 for i in range(56)]
        long_text='\n'.join('Detailed plan line %03d with package information'%i for i in range(100))
        first={'state':'consent-required','text':long_text}
        started=threading.Event();release=threading.Event()
        def discover(compositions,emit,*,stop):
            emit(compositions[0],first);started.set();release.wait(2)
            for index,item in enumerate(compositions[1:],1):
                if stop.is_set(): return
                emit(item, {'state':'consent-required','text':'Verified %d'%index} if index<12 else REFUSED)
        def inspect(window):
            combo=window.findChild(QComboBox);detail=window.findChild(QPlainTextEdit)
            scan=window.findChild(QLabel,'discoveryStatus')
            self.assertTrue(started.wait(1));self.assertTrue(spin_until(lambda:combo.count()==3))
            combo.setCurrentIndex(2)
            cursor=detail.textCursor();cursor.setPosition(5);cursor.setPosition(24,QTextCursor.KeepAnchor)
            detail.setTextCursor(cursor)
            detail.verticalScrollBar().setValue(detail.verticalScrollBar().maximum()//2)
            combo.showPopup();QApplication.processEvents()
            self.assertTrue(combo.view().isVisible())
            before=(detail.textCursor().selectionStart(),detail.textCursor().selectionEnd(),
                    detail.verticalScrollBar().value())
            release.set()
            self.assertTrue(spin_until(lambda:'12 additional collections available; 44 unavailable.' in scan.text()))
            self.assertEqual(combo.count(),3)
            self.assertEqual((detail.textCursor().selectionStart(),detail.textCursor().selectionEnd(),
                              detail.verticalScrollBar().value()),before)
            combo.hidePopup();QApplication.processEvents()
            self.assertEqual(combo.count(),14)
            self.assertEqual(combo.currentData(),('vnext','capability','choice-0'))
            self.assertEqual((detail.textCursor().selectionStart(),detail.textCursor().selectionEnd(),
                              detail.verticalScrollBar().value()),before)
        with patch.object(ui.CollectionChooser,'clear',side_effect=AssertionError('chooser model reset')):
            self.run_gui(inspect,discovery=discover,compositions=choices)

    def test_failed_install_does_not_claim_no_changes(self):
        status = ui.pack_status_text(ui.PackRequestResult(returncode=1), 'science')
        self.assertIn('authenticated', status)
        self.assertIn('/var/log/herizon/app-packs/science.log', status)
        self.assertNotIn('No package changes were made', status)
        cancelled = ui.pack_status_text(ui.PackRequestResult(126, True), 'science')
        self.assertIn('Authentication cancelled', cancelled)


if __name__ == '__main__':
    unittest.main()
