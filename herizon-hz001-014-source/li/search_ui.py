"""Native, selected-scope search window for Herizon's local assistance service."""
from __future__ import annotations

import argparse
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import threading
import time
from urllib.parse import unquote, urlsplit

from PySide6.QtCore import QObject, Qt, Signal, Slot, QThread, QTimer
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QPushButton, QVBoxLayout,
    QWidget,
)

from li.assistance_chooser import AssistanceChooser
from li.desktop_style import STYLE, show_window
from li.os_assistance_protocol import RootRecord, SearchHit, SearchPage


MAX_DISPLAYED_HITS = 1000
CHOOSER_MAX_WAIT_SECONDS = 60.0
CHOOSER_EXPIRY_MARGIN_SECONDS = 0.25


def _field(value, name, default=None):
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _selected_path(uri: str) -> str:
    parsed = urlsplit(uri)
    if parsed.scheme != 'file' or parsed.netloc not in ('', 'localhost'):
        return 'Choose a folder on this computer'
    return unquote(parsed.path)


class _Signals(QObject):
    completed = Signal(int, str, object, object)
    confirm = Signal(object)


class _ChooserCall:
    def __init__(self, proposal, cutoff: float):
        self.proposal = proposal
        self.cutoff = cutoff
        self.done = threading.Event()
        self.abandoned = False
        self.expired = False
        self.result = False


class _MainThreadChooser(QObject):
    """Run the typed action dialog on Qt's thread while callers stay in workers."""

    def __init__(self, chooser):
        super().__init__()
        self.chooser = chooser
        self._stopped = False
        self._active_call = None
        self._guard = threading.Lock()
        self._pending_calls = []
        self._dispatch = _Signals()
        self._dispatch.confirm.connect(self._confirm_on_qt_thread, Qt.ConnectionType.QueuedConnection)

    def confirm(self, proposal):
        expiry_seconds = _proposal_expiry_seconds(proposal)
        if expiry_seconds is None or expiry_seconds <= CHOOSER_EXPIRY_MARGIN_SECONDS:
            return False
        now = time.monotonic()
        cutoff = now + min(CHOOSER_MAX_WAIT_SECONDS,
                           expiry_seconds - CHOOSER_EXPIRY_MARGIN_SECONDS)
        request = _ChooserCall(proposal, cutoff)
        with self._guard:
            if self._stopped:
                return False
            self._pending_calls.append(request)
        if QThread.currentThread() == self._dispatch.thread():
            self._confirm_on_qt_thread(request)
        else:
            try:
                self._dispatch.confirm.emit(request)
            except RuntimeError:
                self._finish(request, False)
                return False
            remaining = max(0.0, cutoff - time.monotonic())
            if not request.done.wait(remaining):
                with self._guard:
                    request.abandoned = True
                    self._discard_request(request)
                return False
        return bool(request.result and not request.abandoned and not request.expired
                    and time.monotonic() < cutoff)

    def _discard_request(self, request):
        try:
            self._pending_calls.remove(request)
        except ValueError:
            pass

    def _finish(self, request, result):
        with self._guard:
            request.result = bool(result and not request.abandoned and not request.expired
                                  and time.monotonic() < request.cutoff)
            request.done.set()
            self._discard_request(request)

    @Slot(object)
    def _confirm_on_qt_thread(self, request):
        with self._guard:
            unavailable = self._stopped or request.abandoned
        if unavailable or time.monotonic() >= request.cutoff:
            request.abandoned = True
            self._finish(request, False)
            return
        self._active_call = request
        timer = QTimer(self)
        timer.setSingleShot(True)

        def expire_dialog():
            request.expired = True
            dialog = getattr(self.chooser, '_active_dialog', None)
            if dialog is not None:
                dialog.reject()

        timer.timeout.connect(expire_dialog)
        remaining_ms = max(1, int((request.cutoff - time.monotonic()) * 1000))
        timer.start(remaining_ms)
        try:
            accepted = bool(self.chooser.confirm(request.proposal))
        except Exception:
            accepted = False
        finally:
            timer.stop()
            timer.deleteLater()
            self._active_call = None
            self._finish(request, accepted)

    def stop(self):
        with self._guard:
            self._stopped = True
            pending = tuple(self._pending_calls)
            self._pending_calls.clear()
            active = self._active_call
            for request in pending:
                request.abandoned = True
                request.done.set()
        if active is not None:
            dialog = getattr(self.chooser, '_active_dialog', None)
            if dialog is not None:
                dialog.reject()


def _proposal_expiry_seconds(proposal) -> float | None:
    value = getattr(proposal, 'expires_at_utc', None)
    if not isinstance(value, str):
        return None
    try:
        expires = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if expires.tzinfo is None:
        return None
    return (expires.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds()


class SearchWindow(QMainWindow):
    """Search only checked, previously approved roots; changes remain typed actions."""

    def __init__(self, search, *, status_client=None, selected_uri=None):
        super().__init__()
        self.search = search
        self.status_client = status_client
        self._closed = False
        self._busy = False
        self._job_id = 0
        self._hits: list[SearchHit] = []
        self._hits_truncated = False
        self._cursor = None
        self._selected_uri = selected_uri
        self._status_pending = status_client is not None
        self._preserved_status_outcome: str | None = None
        self._service_available = status_client is None
        self._search_ready = status_client is None
        self._root_items: dict[str, QListWidgetItem] = {}
        self._base_chooser = getattr(search, 'chooser', None) or AssistanceChooser(self)
        # AssistanceSearch calls confirm inside a blocking protocol worker. Queue only
        # the user dialog back to Qt; effects and protocol waits stay off this thread.
        self._chooser_bridge = _MainThreadChooser(self._base_chooser)
        if hasattr(search, 'chooser'):
            search.chooser = self._chooser_bridge
        self._signals = _Signals(self)
        self._signals.completed.connect(self._job_completed, Qt.ConnectionType.QueuedConnection)

        self.setWindowTitle('Herizon Search')
        self.setAccessibleName('Herizon Search')
        self.setMinimumSize(800, 600)
        self.resize(800, 600)
        self.setStyleSheet(STYLE)

        central = QWidget(self)
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        title = QLabel('Herizon Search')
        title.setObjectName('title')
        layout.addWidget(title)
        intro = QLabel('Search folders you chose to share with local assistance.')
        intro.setObjectName('subtitle')
        intro.setWordWrap(True)
        layout.addWidget(intro)

        roots_box = QGroupBox('Search these folders')
        roots_layout = QVBoxLayout(roots_box)
        self.root_list = QListWidget()
        self.root_list.setAccessibleName('Approved search folders')
        self.root_list.setMaximumHeight(112)
        self.root_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.root_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        roots_layout.addWidget(self.root_list)
        root_buttons = QVBoxLayout()
        add_buttons = QHBoxLayout()
        self.add_folder_button = QPushButton('Choose folder…')
        self.add_folder_button.setAccessibleName('Choose an existing folder')
        self.add_selected_button = QPushButton('Review and add folder')
        self.add_selected_button.setAccessibleName('Review and add selected folder')
        self.add_selected_button.setEnabled(bool(selected_uri))
        self.remove_root_button = QPushButton('Remove selected folder')
        self.remove_root_button.setAccessibleName('Review removal of selected folder')
        add_buttons.addWidget(self.add_folder_button)
        add_buttons.addWidget(self.add_selected_button)
        root_buttons.addLayout(add_buttons)
        root_buttons.addWidget(self.remove_root_button)
        roots_layout.addLayout(root_buttons)
        self.selected_uri_label = QLabel(_selected_path(selected_uri) if selected_uri else 'No folder selected')
        self.selected_uri_label.setTextFormat(Qt.TextFormat.PlainText)
        self.selected_uri_label.setAccessibleName('Folder awaiting review')
        self.selected_uri_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.selected_uri_label.setWordWrap(True)
        roots_layout.addWidget(self.selected_uri_label)
        layout.addWidget(roots_box)

        query_row = QHBoxLayout()
        self.query_edit = QLineEdit()
        self.query_edit.setPlaceholderText('Search your selected folders')
        self.query_edit.setAccessibleName('Search query')
        self.search_button = QPushButton('Search')
        self.search_button.setObjectName('send')
        self.search_button.setAccessibleName('Search selected folders')
        query_row.addWidget(self.query_edit, 1)
        query_row.addWidget(self.search_button)
        layout.addLayout(query_row)

        self.state_label = QLabel('Loading your saved folder choices…' if self._status_pending else 'Choose folders above, then search.')
        self.state_label.setObjectName('state')
        self.state_label.setTextFormat(Qt.TextFormat.PlainText)
        self.state_label.setAccessibleName('Search status')
        self.state_label.setWordWrap(True)
        layout.addWidget(self.state_label)

        self.result_list = QListWidget()
        self.result_list.setAccessibleName('Local search results')
        self.result_list.setSpacing(3)
        self.result_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.result_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        layout.addWidget(self.result_list, 1)
        self.result_detail = QLabel('Select a result to review its citation and file identity.')
        self.result_detail.setObjectName('subtitle')
        self.result_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.result_detail.setAccessibleName('Selected result citation')
        self.result_detail.setWordWrap(True)
        self.result_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.result_detail)

        bottom = QHBoxLayout()
        self.open_button = QPushButton('Open selected result…')
        self.open_button.setAccessibleName('Review and open selected result')
        self.open_button.setEnabled(False)
        self.continue_button = QPushButton('Continue search')
        self.continue_button.setAccessibleName('Continue partial search')
        self.continue_button.setEnabled(False)
        bottom.addStretch(1)
        bottom.addWidget(self.continue_button)
        bottom.addWidget(self.open_button)
        layout.addLayout(bottom)

        self.add_folder_button.clicked.connect(self._choose_folder)
        self.add_selected_button.clicked.connect(self._review_add_folder)
        self.remove_root_button.clicked.connect(self._remove_selected_root)
        self.search_button.clicked.connect(self._start_search)
        self.query_edit.returnPressed.connect(self._start_search)
        self.continue_button.clicked.connect(self._continue_search)
        self.root_list.currentRowChanged.connect(lambda _row: self._refresh_controls())
        self.result_list.currentRowChanged.connect(self._select_result)
        self.open_button.clicked.connect(self._open_selected_result)

        if status_client is not None:
            self._run('status', status_client.status)
        self._refresh_controls()

    def _run(self, kind, callback):
        if self._closed or self._busy:
            return False
        self._busy = True
        self._job_id += 1
        job_id = self._job_id
        self._refresh_controls()

        def work():
            try:
                result, error = callback(), None
            except Exception as exc:  # UI boundary: show a bounded useful status.
                result, error = None, exc
            if not self._closed:
                try:
                    self._signals.completed.emit(job_id, kind, result, error)
                except RuntimeError:
                    pass  # Qt has already disposed the window during shutdown.

        threading.Thread(target=work, name=f'Herizon-search-{kind}', daemon=True).start()
        return True

    @Slot(int, str, object, object)
    def _job_completed(self, job_id, kind, result, error):
        if self._closed or job_id != self._job_id:
            return
        self._busy = False
        if kind == 'status':
            self._status_pending = False
            if error is None:
                self._show_roots(result or {})
            else:
                self._service_available = False
                self._search_ready = False
                self.state_label.setText('Saved folders are unavailable right now. Try again after local assistance is ready.')
            if self._preserved_status_outcome is not None:
                self.state_label.setText(self._preserved_status_outcome)
                self._preserved_status_outcome = None
        elif kind == 'search':
            if error is not None:
                self._cursor = None
                self.continue_button.setEnabled(False)
                self.state_label.setText(self._error_message(error))
            else:
                self._show_page(result, append=False)
        elif kind == 'continue':
            if error is not None:
                self.state_label.setText(self._error_message(error))
                self.continue_button.setEnabled(self._cursor is not None)
            else:
                self._show_page(result, append=True)
        elif kind == 'add':
            if error is not None:
                self._finish_action_status(self._error_message(error))
            else:
                self._selected_uri = None
                self.selected_uri_label.setText('No folder selected')
                self.add_selected_button.setEnabled(False)
                self._finish_action_status('Folder access was added after your review.')
        elif kind == 'revoke':
            message = self._error_message(error) if error is not None else self._receipt_message(result, 'Folder access removal')
            self._finish_action_status(message)
        elif kind == 'open':
            message = self._error_message(error) if error is not None else self._receipt_message(result, 'Selected file')
            self._finish_action_status(message)
        self._refresh_controls()

    def _finish_action_status(self, message):
        self.state_label.setText(message)
        if self.status_client is None:
            return
        self._preserved_status_outcome = message
        if not self._run('status', self.status_client.status):
            self._preserved_status_outcome = None

    @staticmethod
    def _error_message(error):
        if isinstance(error, PermissionError):
            return str(error)
        if isinstance(error, (ValueError, TypeError)):
            return str(error) or 'That request could not be completed.'
        return 'Local search is unavailable. Check assistance status and try again.'

    @staticmethod
    def _receipt_message(receipt, label):
        if is_dataclass(receipt):
            receipt=asdict(receipt)
        if isinstance(receipt, dict):
            message = receipt.get('message')
            state = receipt.get('state') or (receipt.get('receipt') or {}).get('state')
            if isinstance(message, str) and message:
                return message
            if state == 'observed':
                return f'{label} action was observed.'
            if state == 'uncertain':
                return f'{label} outcome is uncertain. Review its receipt before trying again.'
            if state == 'failed':
                return f'{label} action failed. Review its receipt before trying again.'
        return f'{label} outcome is uncertain. Review its receipt before trying again.'

    def _show_roots(self, status):
        self._service_available = isinstance(status, dict) and status.get('service_state') == 'available'
        self._search_ready = bool(self._service_available and status.get('core_enabled') and not status.get('privacy_paused'))
        saved = status.get('root_ids', []) if isinstance(status, dict) else []
        saved = set(saved) if isinstance(saved, (list, tuple, set)) else set()
        records = status.get('registered_roots', []) if isinstance(status, dict) else []
        self.root_list.clear()
        self._root_items.clear()
        for record in records if isinstance(records, (list, tuple)) else ():
            root_id = _field(record, 'root_id')
            display_path = _field(record, 'display_path')
            if not isinstance(root_id, str) or not root_id or not isinstance(display_path, str):
                continue
            row = QListWidgetItem(display_path)
            row.setData(Qt.ItemDataRole.UserRole, root_id)
            row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            row.setCheckState(Qt.CheckState.Checked if root_id in saved else Qt.CheckState.Unchecked)
            row.setToolTip(
                f'{display_path}\nThis saved folder can be selected for a search. '
                'Checking it only selects it for this query.'
            )
            self.root_list.addItem(row)
            self._root_items[root_id] = row
        if not self.root_list.count():
            self.state_label.setText('No folders are approved for search. Choose an existing folder and review the access request first.')
        else:
            if not self._service_available:
                self.state_label.setText('Local assistance is unavailable; saved folder choices are unchanged.')
            elif not self._search_ready:
                self.state_label.setText('Assistance is paused. Resume it in Herizon settings to search; folder choices are unchanged.')
            else:
                self.state_label.setText('Choose the folders for this search.')

    def _selected_root_ids(self):
        ids = []
        for index in range(self.root_list.count()):
            row = self.root_list.item(index)
            if row.checkState() == Qt.CheckState.Checked:
                root_id = row.data(Qt.ItemDataRole.UserRole)
                if isinstance(root_id, str):
                    ids.append(root_id)
        return ids

    def _start_search(self):
        if self._busy or self._status_pending:
            return
        if not self._search_ready:
            self.state_label.setText('Assistance is paused or unavailable. Resume it in Herizon settings to search.')
            return
        roots = self._selected_root_ids()
        query = self.query_edit.text().strip()
        if not roots:
            self.state_label.setText('Select at least one approved folder for this search.')
            return
        if not query:
            self.state_label.setText('Enter a search phrase.')
            self.query_edit.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        self._query, self._query_roots = query, roots
        self._cursor = None
        self._hits_truncated = False
        self._hits.clear()
        self.result_list.clear()
        self.result_detail.setText('Select a result to review its citation and file identity.')
        self._run('search', lambda: self.search.search(query, list(roots), None))

    def _continue_search(self):
        if self._busy or not self._search_ready or self._cursor is None:
            return
        cursor = self._cursor
        self._run('continue', lambda: self.search.search(self._query, list(self._query_roots), cursor))

    def _show_page(self, page: SearchPage, *, append):
        if not isinstance(page, SearchPage):
            self.state_label.setText('Local search returned an invalid result page.')
            self._cursor = None
            return
        if not append:
            self._hits.clear()
            self._hits_truncated = False
            self.result_list.clear()
        incoming = tuple(page.results)
        remaining = max(0, MAX_DISPLAYED_HITS - len(self._hits))
        visible = incoming[:remaining]
        capped = len(incoming) > remaining
        if page.next_cursor is not None and len(self._hits) + len(incoming) >= MAX_DISPLAYED_HITS:
            capped = True
        self._hits_truncated = self._hits_truncated or capped
        for hit in visible:
            self._hits.append(hit)
            citation = hit.citation
            row = QListWidgetItem(hit.display_name)
            row.setData(Qt.ItemDataRole.UserRole, len(self._hits) - 1)
            row.setToolTip(
                f'{citation.relative_path}\nSource: {citation.source_kind}\n\n{hit.excerpt}'
            )
            self.result_list.addItem(row)
        self._cursor = None if self._hits_truncated else page.next_cursor
        self.continue_button.setEnabled(self._cursor is not None)
        if self._hits_truncated:
            message = (f'Showing up to {MAX_DISPLAYED_HITS:,} results; this list is truncated. '
                       'Narrow your search to see other matches.')
            if page.stale_reason:
                message += f' Results may also be stale: {page.stale_reason}'
            self.state_label.setText(message)
        elif page.stale_reason:
            self.state_label.setText(f'Search results may be stale: {page.stale_reason}')
        elif not page.complete:
            self.state_label.setText('This search is partial. Continue to request the next page.' if self._cursor
                                     else 'This search is partial; further results are not available in this response.')
        elif self._hits:
            self.state_label.setText(f'{len(self._hits)} local result(s). Each item shows its current indexed citation.')
        else:
            self.state_label.setText('No matching files in the folders selected for this search.')
        if self.result_list.count() and not append:
            self.result_list.setCurrentRow(0)

    def _select_result(self, row_index):
        valid = 0 <= row_index < len(self._hits)
        self.open_button.setEnabled(valid and not self._busy)
        if not valid:
            self.result_detail.setText('Select a result to review its citation and file identity.')
            return
        hit = self._hits[row_index]
        citation = hit.citation
        excerpt = hit.excerpt
        if len(excerpt) > 480:
            excerpt = excerpt[:480].rstrip() + '…'
        self.result_detail.setText(
            f'{citation.relative_path}\n'
            f'{citation.source_kind} · generation {citation.generation} · {citation.size} bytes\n'
            f'SHA-256 {citation.digest}\n{excerpt}'
        )

    def _open_selected_result(self):
        index = self.result_list.currentRow()
        if not 0 <= index < len(self._hits) or self._busy or not self._search_ready:
            return
        hit = self._hits[index]
        opener = getattr(self.search, 'open_result', None)
        if not callable(opener):
            self.state_label.setText('Opening search results is not available in this local service yet.')
            return
        self._run('open', lambda: opener(hit, app_id='editor'))

    def _choose_folder(self):
        if self._busy or not self._search_ready:
            return
        folder = QFileDialog.getExistingDirectory(self, 'Choose an existing folder', str(Path.home()))
        if not folder:
            return
        try:
            uri = Path(folder).resolve(strict=True).as_uri()
        except (OSError, ValueError):
            self.state_label.setText('The selected folder is unavailable. No access was added.')
            return
        self._selected_uri = uri
        self.selected_uri_label.setText(_selected_path(uri))
        self.add_selected_button.setEnabled(True)
        self.state_label.setText('Folder selected locally. Review the access request to add it.')

    def _review_add_folder(self):
        if not self._selected_uri or self._busy or not self._search_ready:
            return
        uri = self._selected_uri
        self._run('add', lambda: self.search.add_selected_uri(uri))

    def _remove_selected_root(self):
        if self._busy or not self._search_ready:
            return
        row = self.root_list.currentItem()
        if row is None:
            self.state_label.setText('Select a saved folder to review its removal.')
            return
        root_id = row.data(Qt.ItemDataRole.UserRole)
        remover = getattr(self.search, 'revoke_root', None)
        if not isinstance(root_id, str) or not callable(remover):
            self.state_label.setText('Removing folder access is not available in this local service yet.')
            return
        self._run('revoke', lambda: remover(root_id))

    def _refresh_controls(self):
        enabled = not self._busy and not self._closed and not self._status_pending
        scope_enabled = enabled and self._search_ready
        self.root_list.setEnabled(scope_enabled)
        self.add_folder_button.setEnabled(scope_enabled)
        self.add_selected_button.setEnabled(scope_enabled and bool(self._selected_uri))
        self.remove_root_button.setEnabled(scope_enabled and self.root_list.currentItem() is not None)
        self.search_button.setEnabled(enabled and self._search_ready)
        self.query_edit.setEnabled(enabled and self._search_ready)
        self.continue_button.setEnabled(enabled and self._search_ready and self._cursor is not None)
        self.open_button.setEnabled(enabled and self._search_ready and 0 <= self.result_list.currentRow() < len(self._hits))

    def closeEvent(self, event):
        if self._closed:
            event.accept()
            return
        self._closed = True
        self._job_id += 1
        self._chooser_bridge.stop()
        active_dialog = getattr(self._base_chooser, '_active_dialog', None)
        if active_dialog is not None:
            active_dialog.reject()
        request_id = getattr(self.search, '_last_request_id', None)
        client = getattr(self.search, 'client', None)
        cancel = getattr(client, 'cancel', None)
        if request_id and callable(cancel):
            threading.Thread(target=lambda: self._cancel_own(cancel, request_id),
                             name='Herizon-search-close', daemon=True).start()
        event.accept()

    @staticmethod
    def _cancel_own(cancel, request_id):
        try:
            cancel(request_id)
        except Exception:
            pass


def main(argv=None):
    parser = argparse.ArgumentParser(description='Search folders explicitly approved for Herizon local assistance.')
    parser.add_argument('--root-uri', help='Select an existing folder for review; does not grant access automatically.')
    args = parser.parse_args(argv)
    app = QApplication.instance() or QApplication([])
    from li.assistance_search import AssistanceSearch
    from li.os_controller import CommandCenter
    controller = CommandCenter(roots=[])
    search = AssistanceSearch(controller.client)
    window = SearchWindow(search, status_client=controller, selected_uri=args.root_uri)
    show_window(window)
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
