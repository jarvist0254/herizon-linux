import os
import threading
import time
from datetime import datetime, timedelta, timezone

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
pytest.importorskip('PySide6')
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog

from li.os_assistance_protocol import Citation, RootRecord, SearchHit, SearchPage


ROOT = RootRecord('root-a', 'identity-a', '/home/example/Documents', 7)
HIT = SearchHit(Citation('root-a', 'notes/readme.txt', 7, 13, 100, 'a' * 64, 'text'),
                'readme.txt', 'A short local excerpt.')


class FakeStatus:
    def __init__(self, **values):
        self.values = dict(service_state='available', ai_enabled=True, core_enabled=True,
                           privacy_paused=False, root_ids=['root-a'],
                           registered_roots=[ROOT])
        self.values.update(values)
        self.threads = []

    def status(self):
        self.threads.append(threading.get_ident())
        return dict(self.values)


class FakeChooser:
    def __init__(self, answer=True):
        self.answer = answer
        self.proposals = []
        self.thread_ids = []

    def confirm(self, proposal):
        self.proposals.append(proposal)
        self.thread_ids.append(threading.get_ident())
        return self.answer


class FakeSearch:
    def __init__(self, pages=None, chooser=None):
        self.client = self
        self.chooser = chooser or FakeChooser()
        self.pages = list(pages or [SearchPage((HIT,), None, True, None)])
        self.calls = []
        self.added = []
        self.revoked = []
        self.opened = []
        self.cancelled = []
        self._last_request_id = None
        self.search_gate = None
        self.service_stops = 0

    def search(self, query, root_ids, cursor=None):
        self.calls.append((query, list(root_ids), cursor, threading.get_ident()))
        if self.search_gate is not None:
            self.search_gate.wait(2)
        return self.pages.pop(0)

    def add_selected_uri(self, uri):
        from li.os_assistance_protocol import Proposal, TargetIdentity
        proposal = Proposal('add-selected-root', 'scope.add',
            TargetIdentity('root', 'selected-directory', 'Selected folder', 'a' * 64),
            {'uri': uri}, 'b' * 64, 'Add this selected folder to local search', 'user',
            '2099-01-01T00:00:00Z')
        if not self.chooser.confirm(proposal):
            raise PermissionError('Selected folder was not approved')
        self.added.append(uri)
        return RootRecord('root-new', 'identity-new', '/home/example/Shared folder', 1)

    def revoke_root(self, root_id):
        self.revoked.append(root_id)
        return {'state': 'observed', 'message': 'Folder access removed.'}

    def open_result(self, hit, app_id='editor'):
        self.opened.append((hit, app_id))
        return {'state': 'observed', 'message': 'Selected file was reviewed and opened.'}

    def cancel(self, request_id):
        self.cancelled.append(request_id)
        return {'state': 'cancelled'}


def _app():
    return QApplication.instance() or QApplication([])


def _wait(predicate, timeout=2.0):
    app = QApplication.instance()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(.005)
    app.processEvents()
    return predicate()


def test_initial_root_choices_follow_preferences_and_file_uri_is_not_auto_registered():
    from li.search_ui import SearchWindow
    app = _app()
    search = FakeSearch()
    status = FakeStatus()
    window = SearchWindow(search, status_client=status, selected_uri='file:///home/example/Shared%20folder')
    try:
        assert _wait(lambda: not window._status_pending)
        assert window.windowTitle() == 'Herizon Search'
        assert window.root_list.count() == 1
        row = window.root_list.item(0)
        assert row.text() == '/home/example/Documents'
        assert row.checkState() == Qt.CheckState.Checked
        assert window.selected_uri_label.text() == '/home/example/Shared folder'
        assert search.added == []
        assert window.add_selected_button.isEnabled()
    finally:
        window.close()
        app.processEvents()


def test_search_sends_only_checked_root_ids_and_offloads_ipc_from_qt_thread():
    from li.search_ui import SearchWindow
    app = _app()
    search = FakeSearch()
    status = FakeStatus(registered_roots=[ROOT, RootRecord('root-b', 'identity-b', '/home/example/Other', 4)],
                        root_ids=['root-a'])
    window = SearchWindow(search, status_client=status)
    try:
        assert _wait(lambda: not window._status_pending)
        window.query_edit.setText('release notes')
        qt_thread = threading.get_ident()
        QTest.mouseClick(window.search_button, Qt.MouseButton.LeftButton)
        assert _wait(lambda: len(search.calls) == 1)
        assert search.calls[0][:3] == ('release notes', ['root-a'], None)
        assert search.calls[0][3] != qt_thread
        assert _wait(lambda: window.result_list.count() == 1)
    finally:
        window.close()
        app.processEvents()


def test_paused_core_preserves_folder_choices_but_disables_search():
    from li.search_ui import SearchWindow
    app = _app()
    window = SearchWindow(FakeSearch(), status_client=FakeStatus(core_enabled=False, ai_enabled=False))
    try:
        assert _wait(lambda: not window._status_pending)
        assert window.root_list.count() == 1
        assert window.root_list.item(0).checkState() == Qt.CheckState.Checked
        assert not window.search_button.isEnabled()
        assert 'paused' in window.state_label.text().lower()
    finally:
        window.close()
        app.processEvents()


@pytest.mark.parametrize('status_values', [
    {'service_state': 'unavailable'},
    {'core_enabled': False, 'ai_enabled': False, 'privacy_paused': True},
])
def test_scope_controls_are_disabled_when_service_is_unavailable_or_paused(status_values):
    from li.search_ui import SearchWindow
    app = _app()
    search = FakeSearch()
    status = FakeStatus(**status_values)
    window = SearchWindow(search, status_client=status,
                          selected_uri='file:///home/example/Shared')
    try:
        assert _wait(lambda: not window._status_pending)
        assert not window.root_list.isEnabled()
        assert not window.add_folder_button.isEnabled()
        assert not window.add_selected_button.isEnabled()
        assert not window.remove_root_button.isEnabled()
        assert not window.search_button.isEnabled()
        assert search.added == [] and search.revoked == []
        assert status.values['core_enabled'] is (False if status_values.get('core_enabled') is False else True)
        assert status.values['privacy_paused'] is bool(status_values.get('privacy_paused', False))
    finally:
        window.close()
        app.processEvents()


def test_partial_cursor_continues_and_stale_results_are_labeled(tmp_path):
    from li.search_ui import SearchWindow
    app = _app()
    next_hit = SearchHit(Citation('root-a', 'notes/next.md', 7, 9, 101, 'b' * 64, 'text'),
                         'next.md', 'Another excerpt.')
    search = FakeSearch(pages=[SearchPage((HIT,), 'cursor-1', False, 'A file changed during indexing.'),
                               SearchPage((next_hit,), None, True, None)])
    window = SearchWindow(search, status_client=FakeStatus())
    try:
        assert _wait(lambda: not window._status_pending)
        window.query_edit.setText('notes')
        QTest.mouseClick(window.search_button, Qt.MouseButton.LeftButton)
        assert _wait(lambda: window.result_list.count() == 1 and window.continue_button.isEnabled())
        assert 'changed' in window.state_label.text().lower()
        QTest.mouseClick(window.continue_button, Qt.MouseButton.LeftButton)
        assert _wait(lambda: window.result_list.count() == 2 and not window.continue_button.isEnabled())
        assert search.calls[1][:3] == ('notes', ['root-a'], 'cursor-1')
    finally:
        window.close()


def test_800x600_long_paths_wrap_without_horizontal_scroll_or_clipped_folder_actions():
    from li.search_ui import SearchWindow
    app = _app()
    long_path = '/home/example/' + '/'.join(
        f'project-{index:02d}-' + ('long-folder-name-' * 3) for index in range(1, 9)
    )
    root = RootRecord('root-long', 'identity-long', long_path, 12)
    citation = Citation('root-long', '/'.join(['nested-' * 8 + str(i) for i in range(1, 8)]) + '/report.txt',
                        12, 400, 1712345678901, 'b' * 64, 'text')
    hit = SearchHit(citation, 'A report with a deliberately long displayed filename ' * 2,
                    'A long but bounded result excerpt for checking wrapped details. ' * 8)

    class LongPathStatus(FakeStatus):
        def __init__(self):
            super().__init__(registered_roots=[root], root_ids=['root-long'])

    class LongPathSearch(FakeSearch):
        def __init__(self):
            super().__init__(pages=[SearchPage((hit,), None, False, None)])

    window = SearchWindow(LongPathSearch(), status_client=LongPathStatus())
    window.resize(800, 600)
    window.show()
    try:
        assert _wait(lambda: not window._status_pending)
        window.root_list.item(0).setCheckState(Qt.CheckState.Checked)
        window.query_edit.setText('report')
        window._start_search()
        assert _wait(lambda: not window._busy)

        assert window.root_list.horizontalScrollBar().maximum() == 0
        assert window.result_list.horizontalScrollBar().maximum() == 0
        assert window.root_list.item(0).toolTip().startswith(long_path)
        assert window.root_list.textElideMode() == Qt.TextElideMode.ElideMiddle
        assert window.result_list.textElideMode() == Qt.TextElideMode.ElideRight
        assert window.result_detail.wordWrap()
        assert window.result_detail.width() <= 800
        assert window.result_list.count() == 1
        assert window.result_list.item(0).text() == hit.display_name
        assert citation.relative_path in window.result_detail.text()
        assert hit.excerpt[:480].rstrip() in window.result_detail.text()
        for button in (window.add_folder_button, window.add_selected_button, window.remove_root_button):
            assert button.isVisible()
            assert button.fontMetrics().horizontalAdvance(button.text()) <= button.contentsRect().width()
    finally:
        window.close()
        app.processEvents()


def test_displayed_results_are_bounded_and_cap_never_claims_complete_or_absent():
    from li.search_ui import MAX_DISPLAYED_HITS, SearchWindow
    app = _app()
    window = SearchWindow(FakeSearch(), status_client=FakeStatus())
    try:
        assert _wait(lambda: not window._status_pending)
        too_many = tuple(HIT for _ in range(MAX_DISPLAYED_HITS + 3))
        window._show_page(SearchPage(too_many, None, True, None), append=False)
        assert window.result_list.count() == MAX_DISPLAYED_HITS
        assert len(window._hits) == MAX_DISPLAYED_HITS
        assert not window.continue_button.isEnabled()
        assert '1,000' in window.state_label.text()
        assert 'truncated' in window.state_label.text().lower()
        assert 'no matching' not in window.state_label.text().lower()
    finally:
        window.close()
        app.processEvents()


def test_dynamic_path_citation_and_status_labels_are_plain_text():
    from li.search_ui import SearchWindow
    app = _app()
    dangerous = SearchHit(Citation('root-a', '<b>report</b>.md', 7, 13, 100, 'a' * 64, 'text'),
                          'report', 'A short local excerpt.')
    window = SearchWindow(FakeSearch(), status_client=FakeStatus())
    try:
        assert _wait(lambda: not window._status_pending)
        window.state_label.setText('<img src=x onerror=alert(1)>')
        assert window.state_label.text() == '<img src=x onerror=alert(1)>'
        window._show_page(SearchPage((dangerous,), None, True, None), append=False)
        window.result_list.setCurrentRow(0)
        assert window.state_label.textFormat() == Qt.TextFormat.PlainText
        assert window.result_detail.textFormat() == Qt.TextFormat.PlainText
        assert '<b>report</b>.md' in window.result_detail.text()
    finally:
        window.close()
        app.processEvents()


def test_open_uses_typed_search_api_for_selected_hit_not_external_path(tmp_path):
    from li.search_ui import SearchWindow
    app = _app()
    search = FakeSearch()
    window = SearchWindow(search, status_client=FakeStatus())
    try:
        assert _wait(lambda: not window._status_pending)
        window.query_edit.setText('readme')
        QTest.mouseClick(window.search_button, Qt.MouseButton.LeftButton)
        assert _wait(lambda: window.result_list.count() == 1)
        window.result_list.setCurrentRow(0)
        QTest.mouseClick(window.open_button, Qt.MouseButton.LeftButton)
        assert _wait(lambda: len(search.opened) == 1)
        assert search.opened == [(HIT, 'editor')]
        assert window.state_label.text() == 'Selected file was reviewed and opened.'
        assert not hasattr(window, 'xdg_open')
    finally:
        window.close()
        app.processEvents()


def test_open_error_remains_visible_after_status_refresh():
    from li.search_ui import SearchWindow
    app = _app()
    search = FakeSearch()
    def changed_file(*args, **kwargs):
        raise PermissionError('The file changed before opening; review the result again.')
    search.open_result = changed_file
    window = SearchWindow(search, status_client=FakeStatus())
    try:
        assert _wait(lambda: not window._status_pending)
        window._hits[:] = [HIT]
        from PySide6.QtWidgets import QListWidgetItem
        window.result_list.addItem(QListWidgetItem('readme'))
        window.result_list.setCurrentRow(0)
        window._open_selected_result()
        assert _wait(lambda: 'The file changed before opening' in window.state_label.text())
        assert _wait(lambda: not window._busy and not window._status_pending)
        assert 'The file changed before opening' in window.state_label.text()
    finally:
        window.close()
        app.processEvents()


def test_open_refusal_receipt_remains_visible_after_status_refresh():
    from li.search_ui import SearchWindow
    app = _app()
    search = FakeSearch()
    search.open_result = lambda *args, **kwargs: {
        'state': 'refused', 'message': 'Open refused: the file identity changed.'}
    window = SearchWindow(search, status_client=FakeStatus())
    try:
        assert _wait(lambda: not window._status_pending)
        window._hits[:] = [HIT]
        from PySide6.QtWidgets import QListWidgetItem
        window.result_list.addItem(QListWidgetItem('readme'))
        window.result_list.setCurrentRow(0)
        window._open_selected_result()
        assert _wait(lambda: 'Open refused' in window.state_label.text())
        assert _wait(lambda: not window._busy and not window._status_pending)
        assert 'Open refused: the file identity changed.' in window.state_label.text()
    finally:
        window.close()
        app.processEvents()


def test_add_folder_requires_review_and_cancellation_does_not_add_scope(monkeypatch, tmp_path):
    from li.search_ui import SearchWindow
    app = _app()
    search = FakeSearch()
    search.chooser = FakeChooser(False)
    window = SearchWindow(search, status_client=FakeStatus())
    try:
        assert _wait(lambda: not window._status_pending)
        selected = tmp_path / 'Shared folder'
        selected.mkdir()
        monkeypatch.setattr(QFileDialog, 'getExistingDirectory',
                            lambda *args, **kwargs: str(selected))
        QTest.mouseClick(window.add_folder_button, Qt.MouseButton.LeftButton)
        assert window.selected_uri_label.text().endswith('/Shared folder')
        assert search.added == []
        QTest.mouseClick(window.add_selected_button, Qt.MouseButton.LeftButton)
        assert _wait(lambda: 'not approved' in window.state_label.text().lower())
        assert search.added == []
        assert 'not approved' in window.state_label.text().lower()
    finally:
        window.close()
        app.processEvents()


def test_approved_folder_uses_exact_selected_uri_and_main_thread_chooser(monkeypatch, tmp_path):
    from li.search_ui import SearchWindow
    app = _app()
    chooser = FakeChooser(True)
    search = FakeSearch(chooser=chooser)
    window = SearchWindow(search, status_client=FakeStatus())
    try:
        assert _wait(lambda: not window._status_pending)
        selected = tmp_path / 'Shared folder'
        selected.mkdir()
        monkeypatch.setattr(QFileDialog, 'getExistingDirectory',
                            lambda *args, **kwargs: str(selected))
        QTest.mouseClick(window.add_folder_button, Qt.MouseButton.LeftButton)
        QTest.mouseClick(window.add_selected_button, Qt.MouseButton.LeftButton)
        assert _wait(lambda: bool(search.added))
        assert search.added == [selected.as_uri()]
        assert chooser.thread_ids == [threading.get_ident()]
    finally:
        window.close()
        app.processEvents()


def test_remove_selected_root_uses_confirmed_typed_revoke():
    from li.search_ui import SearchWindow
    app = _app()
    search = FakeSearch()
    window = SearchWindow(search, status_client=FakeStatus())
    try:
        assert _wait(lambda: not window._status_pending)
        window.root_list.setCurrentRow(0)
        QTest.mouseClick(window.remove_root_button, Qt.MouseButton.LeftButton)
        assert _wait(lambda: search.revoked == ['root-a'])
        assert 'removed' in window.state_label.text().lower()
    finally:
        window.close()
        app.processEvents()


def test_refused_revoke_receipt_remains_visible_after_status_refresh():
    from li.search_ui import SearchWindow
    app = _app()
    search = FakeSearch()
    search.revoke_root = lambda root_id: {
        'state': 'refused', 'message': 'Removal refused while an affected filesystem is busy.'}
    window = SearchWindow(search, status_client=FakeStatus())
    try:
        assert _wait(lambda: not window._status_pending)
        window.root_list.setCurrentRow(0)
        window._remove_selected_root()
        assert _wait(lambda: 'Removal refused' in window.state_label.text())
        assert _wait(lambda: not window._busy and not window._status_pending)
        assert 'Removal refused while an affected filesystem is busy.' in window.state_label.text()
    finally:
        window.close()
        app.processEvents()


def test_cancelled_revoke_error_text_remains_visible_after_refresh():
    from li.search_ui import SearchWindow
    app = _app()
    search = FakeSearch()
    def cancelled(root_id):
        raise PermissionError('Folder removal was cancelled; no access changed.')
    search.revoke_root = cancelled
    window = SearchWindow(search, status_client=FakeStatus())
    try:
        assert _wait(lambda: not window._status_pending)
        window.root_list.setCurrentRow(0)
        window._remove_selected_root()
        assert _wait(lambda: 'cancelled' in window.state_label.text().lower())
        assert _wait(lambda: not window._busy and not window._status_pending)
        assert 'no access changed' in window.state_label.text()
    finally:
        window.close()
        app.processEvents()


def test_close_cancels_only_this_clients_own_pending_request_and_never_stops_core():
    from li.search_ui import SearchWindow
    app = _app()
    search = FakeSearch()
    search._last_request_id = 'window-request-1'
    search.search_gate = threading.Event()
    window = SearchWindow(search, status_client=FakeStatus())
    assert _wait(lambda: not window._status_pending)
    window.query_edit.setText('slow search')
    QTest.mouseClick(window.search_button, Qt.MouseButton.LeftButton)
    assert _wait(lambda: bool(search.calls))
    window.close()
    assert _wait(lambda: search.cancelled == ['window-request-1'])
    assert search.service_stops == 0
    search.search_gate.set()
    app.processEvents()


def test_actual_typed_receipt_is_reported_as_observed_not_uncertain():
    from li.search_ui import SearchWindow
    from li.os_assistance_protocol import Receipt,TargetIdentity
    receipt=Receipt('files.open',TargetIdentity('file','root-a','readme.txt','a'*64),{}, {'read_only_snapshot':True},'observed',(),())
    assert 'observed' in SearchWindow._receipt_message(receipt,'Selected file')
    assert 'uncertain' not in SearchWindow._receipt_message(receipt,'Selected file')


def test_confirmation_wait_closes_expired_dialog_without_approval():
    from li.search_ui import _MainThreadChooser
    from li.os_assistance_protocol import Proposal, TargetIdentity
    app = _app()
    class DelayedDialogChooser:
        def __init__(self):
            self._active_dialog = None
            self.calls = 0
            self.dialog_results = []

        def confirm(self, proposal):
            self.calls += 1
            dialog = QDialog()
            self._active_dialog = dialog
            QTimer.singleShot(1200, dialog.accept)
            try:
                result = dialog.exec()
                self.dialog_results.append(result)
                return result == QDialog.DialogCode.Accepted
            finally:
                self._active_dialog = None
                dialog.deleteLater()

    chooser = DelayedDialogChooser()
    bridge = _MainThreadChooser(chooser)
    expires = (datetime.now(timezone.utc) + timedelta(seconds=.55)).isoformat()
    proposal = Proposal('p-expiring', 'files.open',
        TargetIdentity('file', 'root-a', 'report.txt', 'a' * 64), {}, 'b' * 64,
        'Open reviewed file', 'user', expires)
    results = []
    worker = threading.Thread(target=lambda: results.append(bridge.confirm(proposal)), daemon=True)
    worker.start()
    try:
        assert _wait(lambda: bool(results), timeout=1.5)
        worker.join(.1)
        assert results == [False]
        assert chooser.calls == 1
        assert chooser.dialog_results == [QDialog.DialogCode.Rejected]
        assert chooser._active_dialog is None
    finally:
        bridge.stop()
        app.processEvents()


def test_confirmation_dialog_keyboard_cancel_never_approves():
    from li.search_ui import _MainThreadChooser
    from li.assistance_chooser import AssistanceChooser
    from li.os_assistance_protocol import Proposal, TargetIdentity
    app = _app()
    chooser = AssistanceChooser()
    bridge = _MainThreadChooser(chooser)
    proposal = Proposal('p-key-cancel', 'files.open',
        TargetIdentity('file', 'root-a', 'report.txt', 'a' * 64), {}, 'b' * 64,
        'Open reviewed file', 'user', '2099-01-01T00:00:00Z')
    results = []
    def press_escape_when_ready():
        if chooser._active_dialog is not None:
            QTest.keyClick(chooser._active_dialog, Qt.Key.Key_Escape)
        else:
            QTimer.singleShot(10, press_escape_when_ready)
    QTimer.singleShot(0, press_escape_when_ready)
    worker = threading.Thread(target=lambda: results.append(bridge.confirm(proposal)), daemon=True)
    worker.start()
    try:
        assert _wait(lambda: bool(results))
        assert results == [False]
    finally:
        bridge.stop()
        app.processEvents()


def test_confirmation_wait_cap_abandons_queued_dialog(monkeypatch):
    import li.search_ui as search_ui
    from li.search_ui import _MainThreadChooser
    from li.os_assistance_protocol import Proposal, TargetIdentity
    app = _app()
    class ImmediateChooser:
        def __init__(self):
            self.calls = 0
        def confirm(self, proposal):
            self.calls += 1
            return True
    chooser = ImmediateChooser()
    monkeypatch.setattr(search_ui, 'CHOOSER_MAX_WAIT_SECONDS', .05)
    bridge = _MainThreadChooser(chooser)
    proposal = Proposal('p-later', 'files.open', TargetIdentity('file', 'root-a', 'a', 'a' * 64),
                        {}, 'b' * 64, 'Open reviewed file', 'user',
                        (datetime.now(timezone.utc) + timedelta(seconds=10)).isoformat())
    results = []
    worker = threading.Thread(target=lambda: results.append(bridge.confirm(proposal)), daemon=True)
    worker.start()
    worker.join(.5)  # Deliberately keep the Qt thread from dispatching the queued dialog yet.
    assert results == [False]
    app.processEvents()
    assert chooser.calls == 0
    bridge.stop()
