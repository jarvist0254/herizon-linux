"""Native search window: one shared core, one owner scope, one file identity.

The shipped window reads the native search core through
:class:`li.os_core_settings.CoreSearchProvider`, the same surface the assistant
dispatch, the CLI and the desktop launcher use. The legacy selected-folder
adapter stays as an injection seam (it is what the pre-core tests and any
remaining caller hand in), but it is no longer the default path: a product entry
point that constructs no provider is a bug, not a fallback, and a core outage is
displayed as an outage rather than answered from an older index.
"""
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
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QPushButton, QRadioButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from li import os_core_settings as core_settings
from li.assistance_chooser import AssistanceChooser
from li.desktop_style import STYLE, current_style, show_window
from li.os_assistance_protocol import RootRecord, SearchHit, SearchPage


MAX_DISPLAYED_HITS = 1000
CHOOSER_MAX_WAIT_SECONDS = 60.0
CHOOSER_EXPIRY_MARGIN_SECONDS = 0.25
CORE_INTRO = ('Search the files on this computer. Results come from the native search core, '
              're-checked against each file as it is now.')
LEGACY_INTRO = 'Search folders you chose to share with local assistance.'


def _field(value, name, default=None):
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _selected_path(uri: str) -> str:
    parsed = urlsplit(uri)
    if parsed.scheme != 'file' or parsed.netloc not in ('', 'localhost'):
        return 'Choose a folder on this computer'
    return unquote(parsed.path)


# The awaiting-review folder path and the selected result's citation grow taller
# with whatever text they are given. Added straight into a box they outbid the
# fixed-height action controls, and Qt then squeezes those controls below their
# own minimum; each therefore gets a bounded viewport with a working scrollbar.
FOLDER_PATH_VIEWPORT_HEIGHT = 66
FOLDER_PATH_VIEWPORT_MIN_HEIGHT = 24
CITATION_VIEWPORT_HEIGHT = 132
CITATION_VIEWPORT_MIN_HEIGHT = 48
SCROLLABLE_LIST_MIN_HEIGHT = 56


def _scrollable_text_viewport(label, *, accessible_name, max_height, min_height):
    viewport = QScrollArea()
    viewport.setAccessibleName(accessible_name)
    viewport.setFrameShape(QFrame.Shape.NoFrame)
    viewport.setWidget(label)
    viewport.setWidgetResizable(True)
    viewport.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    viewport.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    viewport.setMinimumHeight(min_height)
    viewport.setMaximumHeight(max_height)
    return viewport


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


def _scope_access_note():
    # Only change explanatory text. The socket and policy agent remain authoritative.
    try:
        if "boot=live" in Path("/proc/cmdline").read_text().split() and not Path("/etc/herizon/installed").exists() and not os.access("/run/herizon-core/service.sock",os.W_OK):
            return "The live account has no owner access. On an installed desktop, sign in with an administrator account to review search scope. No policy was changed."
    except OSError:
        pass
    return ""

class SearchWindow(QMainWindow):
    """Search the native core under the current owner scope.

    ``core_provider`` selects the shared-surface mode used by every shipped
    entry point. Without it the window keeps the older selected-folder adapter it
    was written for, so an injected ``search`` object still works; the folder
    controls then behave exactly as before. With it, folder choices are shown for
    what they are — a narrowing inside a restricted owner authority — and never
    as a second index.
    """

    def __init__(self, search=None, *, status_client=None, selected_uri=None,
                 core_provider=None, owner_settings=None):
        super().__init__()
        self.search = search
        self.status_client = status_client
        self.core = core_provider
        self.owner_settings = owner_settings
        self._core_mode = core_provider is not None
        self._core_hits: list[dict] = []
        self._core_query = None
        self._core_offset = 0
        self._core_scope: dict | None = None
        self._core_state = core_settings.STATE_UNAVAILABLE if self._core_mode else None
        self._core_narrow_path: str | None = None
        self._closed = False
        self._busy = False
        self._job_id = 0
        self._hits: list[SearchHit] = []
        self._hits_truncated = False
        self._cursor = None
        self._selected_uri = selected_uri
        self._status_pending = (status_client is not None) or self._core_mode
        self._preserved_status_outcome: str | None = None
        self._service_available = self._core_mode or status_client is None
        self._search_ready = self._core_mode or status_client is None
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
        self.setMinimumSize(540, 380)
        self.resize(800, 600)
        self.setStyleSheet(current_style())

        central = QWidget(self)
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        title = QLabel('Herizon Search')
        title.setObjectName('title')
        layout.addWidget(title)
        intro = QLabel(CORE_INTRO if self._core_mode else LEGACY_INTRO)
        intro.setObjectName('subtitle')
        intro.setWordWrap(True)
        layout.addWidget(intro)

        roots_box = QGroupBox('Search scope' if self._core_mode else 'Search these folders')
        roots_box.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        roots_layout = QVBoxLayout(roots_box)
        self.root_list = QListWidget()
        self.root_list.setAccessibleName(
            'Current native search scope' if self._core_mode else 'Approved search folders')
        self.root_list.setMinimumHeight(48)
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
        roots_layout.addWidget(_scrollable_text_viewport(
            self.selected_uri_label,
            accessible_name='Scrollable folder awaiting review',
            max_height=FOLDER_PATH_VIEWPORT_HEIGHT,
            min_height=FOLDER_PATH_VIEWPORT_MIN_HEIGHT))
        if self._core_mode:
            # In core mode a folder cannot be registered into the index: only the
            # owner policy defines scope. The buttons stay built (legacy tests read
            # them) but are hidden and never reachable.
            for button in (self.add_folder_button, self.add_selected_button, self.remove_root_button):
                button.hide()
            self.scope_narrow_button = QPushButton('Search only this folder')
            self.scope_narrow_button.setAccessibleName('Narrow to the selected folder inside owner scope')
            self.scope_narrow_button.setToolTip(
                'Show results under this folder only, when the owner policy already allows that path. '
                'This narrows the answer; it does not change what Herizon has indexed.')
            self.scope_narrow_button.setEnabled(False)
            self.scope_clear_narrow_button = QPushButton('Search the whole scope again')
            self.scope_clear_narrow_button.setAccessibleName('Clear the folder narrowing')
            self.scope_clear_narrow_button.hide()
            narrow_row = QHBoxLayout()
            narrow_row.addWidget(self.scope_narrow_button)
            narrow_row.addWidget(self.scope_clear_narrow_button)
            roots_layout.addLayout(narrow_row)
            self.scope_narrow_button.clicked.connect(self._narrow_to_selected_folder)
            self.scope_clear_narrow_button.clicked.connect(self._clear_narrowing)
        layout.addWidget(roots_box)

        query_row = QHBoxLayout()
        self.query_edit = QLineEdit()
        self.query_edit.setPlaceholderText(
            'Search this computer' if self._core_mode else 'Search your selected folders')
        self.query_edit.setAccessibleName('Search query')
        self.search_button = QPushButton('Search')
        self.search_button.setObjectName('send')
        self.search_button.setAccessibleName(
            'Search the native core' if self._core_mode else 'Search selected folders')
        query_row.addWidget(self.query_edit, 1)
        query_row.addWidget(self.search_button)
        layout.addLayout(query_row)

        self.state_label = QLabel(
            'Checking the native search core…' if self._core_mode
            else ('Loading your saved folder choices…' if self._status_pending else 'Choose folders above, then search.'))
        self.state_label.setObjectName('state')
        self.state_label.setTextFormat(Qt.TextFormat.PlainText)
        self.state_label.setAccessibleName('Search status')
        self.state_label.setWordWrap(True)
        layout.addWidget(self.state_label)

        self.result_list = QListWidget()
        self.result_list.setAccessibleName('Local search results')
        self.result_list.setMinimumHeight(SCROLLABLE_LIST_MIN_HEIGHT)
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
        layout.addWidget(_scrollable_text_viewport(
            self.result_detail,
            accessible_name='Scrollable selected result citation',
            max_height=CITATION_VIEWPORT_HEIGHT,
            min_height=CITATION_VIEWPORT_MIN_HEIGHT))

        bottom = QHBoxLayout()
        self.open_button = QPushButton('Open selected result…')
        self.open_button.setAccessibleName('Review and open selected result')
        self.open_button.setEnabled(False)
        self.continue_button = QPushButton('Continue search')
        self.continue_button.setAccessibleName('Continue partial search')
        self.continue_button.setEnabled(False)
        if self._core_mode:
            self.retry_button = QPushButton('Check core again')
            self.retry_button.setObjectName('retryCore')
            self.retry_button.setAccessibleName('Retry the native search core')
            self.retry_button.setEnabled(False)
            self.retry_button.clicked.connect(self._refresh_scope)
            self.settings_button = QPushButton('Native search settings…')
            self.settings_button.setObjectName('coreSearchSettings')
            self.settings_button.setAccessibleName('Open the owner search scope settings')
            self.settings_button.setToolTip(
                'Review the search scope, exclusions and indexing pause. A change is confirmed through the '
                'system policy agent; nothing here edits the policy silently.')
            self.settings_button.clicked.connect(self._open_owner_settings)
            bottom.addWidget(self.settings_button)
            bottom.addWidget(self.retry_button)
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

        if self._core_mode:
            self._run('scope', self.core.availability)
        elif status_client is not None:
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
        if kind == 'scope':
            self._status_pending = False
            if error is not None or not isinstance(result, dict):
                self._show_core_unavailable(error)
            else:
                self._show_core_scope(result)
            if self._preserved_status_outcome is not None:
                self.state_label.setText(self._preserved_status_outcome)
                self._preserved_status_outcome = None
        elif kind == 'core-search':
            if error is not None or not isinstance(result, core_settings.CoreSearchResult):
                self._show_core_unavailable(error)
            else:
                self._show_core_page(result, append=False)
        elif kind == 'core-continue':
            if error is not None or not isinstance(result, core_settings.CoreSearchResult):
                self._show_core_unavailable(error)
            else:
                self._show_core_page(result, append=True)
        elif kind == 'core-verify':
            if error is not None:
                self._finish_action_status(self._core_error_message(error))
            else:
                self._finish_action_status(_current_file_summary(result))
        elif kind == 'status':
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
        if self._core_mode:
            self._preserved_status_outcome = message
            if not self._run('scope', self.core.availability):
                self._preserved_status_outcome = None
            return
        if self.status_client is None:
            return
        self._preserved_status_outcome = message
        if not self._run('status', self.status_client.status):
            self._preserved_status_outcome = None

    # -- native core mode ---------------------------------------------------
    def _refresh_scope(self):
        """Re-read availability and the current owner scope from the core."""
        if self._closed or self._busy or self.core is None:
            return False
        return self._run('scope', self.core.availability)

    def _show_core_scope(self, availability: dict):
        state = availability.get('state')
        scope = availability.get('scope') if isinstance(availability.get('scope'), dict) else None
        self._core_state = state
        self._core_scope = scope
        self._service_available = state != core_settings.STATE_UNAVAILABLE
        self._search_ready = self._service_available and scope is not None
        self.root_list.clear()
        self._root_items.clear()
        if scope is None:
            self._show_core_unavailable(None)
            return
        if scope.get('mode') == core_settings.policy.POLICY_MODE_RESTRICTED:
            for root in scope.get('roots') or []:
                row = QListWidgetItem(str(root))
                row.setData(Qt.ItemDataRole.UserRole, str(root))
                row.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                row.setToolTip(
                    f'{root}\nAn owner-named restricted root. Choosing it narrows this answer only; '
                    'the owner policy is what decides scope.')
                self.root_list.addItem(row)
                self._root_items[str(root)] = row
        else:
            count = int(scope.get('scope_root_count') or 0)
            label = (f'This computer — every locally mounted filesystem ({count} in scope)'
                     if count else 'This computer — every locally mounted filesystem')
            row = QListWidgetItem(label)
            row.setData(Qt.ItemDataRole.UserRole, '/')
            row.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            row.setToolTip('Full local namespace: the owner policy default. Nothing is registered per folder.')
            self.root_list.addItem(row)
        if self._core_narrow_path:
            self.root_list.setCurrentRow(0)
        message = ('The native search core answered from the current owner scope.'
                   if state == core_settings.STATE_AVAILABLE else
                   f'Native search is partial: {availability.get("detail") or "the core reported incomplete coverage."}')
        if scope.get('indexing_paused'):
            message += ' Indexing is paused by the owner, so results reflect the last recorded pass.'
        if scope.get('exclusions'):
            message += f' {len(scope["exclusions"])} owner exclusion(s) are in force.'
        self.state_label.setText(message)

    def _show_core_unavailable(self, error):
        """An outage is an outage: no cached, chat-only or folder-local substitute."""
        cause = None
        if isinstance(error, core_settings.CoreUnavailable):
            cause = error.cause_detail
        elif isinstance(error, core_settings.SettingsError):
            cause = error.message
        elif error is not None:
            cause = core_settings.UNAVAILABLE_DETAIL
        self._core_state = core_settings.STATE_UNAVAILABLE
        self._core_scope = None
        self._service_available = False
        self._search_ready = False
        self._core_hits.clear()
        self.result_list.clear()
        self.result_detail.setText('No result is selected; the native search core is unavailable.')
        self.state_label.setText(_scope_access_note() or cause or core_settings.UNAVAILABLE_DETAIL)

    @staticmethod
    def _core_error_message(error):
        if isinstance(error, core_settings.SettingsError):
            return error.message
        if isinstance(error, PermissionError):
            return str(error)
        if isinstance(error, (ValueError, TypeError)):
            return str(error) or 'That request could not be completed.'
        return core_settings.UNAVAILABLE_DETAIL

    def _selected_folder_path(self):
        row = self.root_list.currentItem()
        value = row.data(Qt.ItemDataRole.UserRole) if row is not None else None
        return value if isinstance(value, str) and value.startswith('/') else None

    def _narrow_to_selected_folder(self):
        if self._busy or not self._search_ready:
            return
        path = self._selected_folder_path()
        if path is None:
            return
        self._core_narrow_path = path
        self.scope_clear_narrow_button.setVisible(True)
        self.selected_uri_label.setText(f'Narrowed to {path}')
        self.state_label.setText(
            f'Results will be limited to {path}. This narrows the answer inside the owner\'s current scope; '
            'it does not change what Herizon has indexed.')

    def _clear_narrowing(self):
        self._core_narrow_path = None
        self.scope_clear_narrow_button.setVisible(False)
        self.selected_uri_label.setText(
            _selected_path(self._selected_uri) if self._selected_uri else 'No folder narrowing')
        self._refresh_scope()

    def _start_core_search(self, query: str):
        self._core_offset = 0
        self._core_query = query
        self._core_hits.clear()
        self._hits_truncated = False
        self.result_list.clear()
        self.result_detail.setText('Select a result to review its citation and file identity.')
        root_paths = [self._core_narrow_path] if self._core_narrow_path else []
        self._run('core-search', lambda: self.core.search(
            query, root_paths=root_paths, offset=0, limit=MAX_DISPLAYED_HITS))

    def _continue_core_search(self):
        if self._busy or not self._search_ready or self._core_query is None or self._cursor is None:
            return
        offset = self._core_offset
        root_paths = [self._core_narrow_path] if self._core_narrow_path else []
        self._run('core-continue', lambda: self.core.search(
            self._core_query, root_paths=root_paths, offset=offset, limit=MAX_DISPLAYED_HITS))

    def _show_core_page(self, result, *, append):
        if not append:
            self._core_hits.clear()
            self._hits_truncated = False
            self.result_list.clear()
        incoming = list(result.hits)
        remaining = max(0, MAX_DISPLAYED_HITS - len(self._core_hits))
        visible = incoming[:remaining]
        capped = len(incoming) > remaining
        self._hits_truncated = self._hits_truncated or capped
        for identity in visible:
            self._core_hits.append(identity)
            row = QListWidgetItem(identity['name'] or identity['path'])
            row.setData(Qt.ItemDataRole.UserRole, len(self._core_hits) - 1)
            row.setToolTip(f"{identity['path']}\n{core_identity_line(identity)}")
            self.result_list.addItem(row)
        cursor = None if self._hits_truncated else result.page.next_cursor
        if cursor is not None:
            # The provider filters raw rows after paging. Visible-hit counts
            # cannot locate the next raw page, including an all-filtered page.
            if (not isinstance(cursor, str) or not cursor.isascii()
                    or not cursor.isdecimal() or len(cursor) > 19
                    or not self._core_offset < int(cursor) <= (2 ** 63 - 1)):
                self._cursor = None
                self._show_core_unavailable(ValueError('The core returned a non-advancing search cursor'))
                return
            self._core_offset = int(cursor)
        self._cursor = cursor
        scope = result.scope.to_dict() if result.scope is not None else {}
        coverage = result.coverage or {}
        if self._hits_truncated:
            message = (f'Showing up to {MAX_DISPLAYED_HITS:,} results; this list is truncated. '
                       'Narrow your search to see other matches.')
        elif result.state == core_settings.STATE_PARTIAL:
            message = ('These are current results from a partial pass: '
                       f'{result.page.stale_reason or "coverage is not complete yet"}.')
        elif self._core_hits:
            message = (f'{len(self._core_hits)} result(s) from the native core under owner policy generation '
                       f'{coverage.get("policy_generation", scope.get("generation", "?"))}.')
        else:
            message = 'No current file matched that search in the owner’s current scope.'
        notices = [note for note in result.notices if note]
        if notices:
            message += ' ' + ' '.join(notices[:3])
        self.state_label.setText(message)
        if self.result_list.count() and not append:
            self.result_list.setCurrentRow(0)

    def _select_core_result(self, row_index):
        valid = 0 <= row_index < len(self._core_hits)
        self.open_button.setEnabled(valid and not self._busy)
        if not valid:
            self.result_detail.setText('Select a result to review its citation and file identity.')
            return
        identity = self._core_hits[row_index]
        excerpt = core_identity_line(identity)
        if len(excerpt) > 480:
            excerpt = excerpt[:480].rstrip() + '…'
        self.result_detail.setText(
            f'{identity["path"]}\n{identity["kind"]} · owner policy generation '
            f'{identity["policy_generation"]} · {identity["size"]} bytes\n{excerpt}')

    def _verify_current_file(self):
        """Prove the selected result is still that same file, then hand it off."""
        index = self.result_list.currentRow()
        if not 0 <= index < len(self._core_hits) or self._busy or not self._search_ready:
            return
        identity = dict(self._core_hits[index])
        opener = getattr(self, 'core_opener', None)
        self._run('core-verify', lambda: self._read_and_maybe_open(identity, opener))

    def _read_and_maybe_open(self, identity: dict, opener):
        read = self.core.read_current(identity, max_bytes=4096)
        if callable(opener):
            return opener(identity, read)
        return read

    def _open_owner_settings(self):
        if self._busy:
            return
        dialog = SearchScopeDialog(self.owner_settings, self, availability=self._core_availability_snapshot())
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
        self._refresh_scope()

    def _core_availability_snapshot(self):
        return {'state': self._core_state, 'scope': self._core_scope}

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
            self.state_label.setText(
                'The native search core is unavailable, so nothing is searched. No older result set or '
                'chat answer is substituted.' if self._core_mode else
                'Assistance is paused or unavailable. Resume it in Herizon settings to search.')
            return
        query = self.query_edit.text().strip()
        if not query:
            self.state_label.setText('Enter a search phrase.')
            self.query_edit.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        if self._core_mode:
            self._start_core_search(query)
            return
        roots = self._selected_root_ids()
        if not roots:
            self.state_label.setText('Select at least one approved folder for this search.')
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
        if self._core_mode:
            self._continue_core_search()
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
        if self._core_mode:
            self._select_core_result(row_index)
            return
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
        if self._core_mode:
            self._verify_current_file()
            return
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
        if self._core_mode:
            # Registering a folder cannot add it to the core index: only the owner
            # policy can. Offer the narrowing this path may already allow instead.
            self.scope_narrow_button.setEnabled(self._search_ready)
            self.state_label.setText(
                'Folder selected locally. A folder choice narrows a search inside the owner’s current scope; '
                'it does not grant Herizon new access — that is a settings change confirmed by an owner.')
            return
        self.add_selected_button.setEnabled(True)
        self.state_label.setText('Folder selected locally. Review the access request to add it.')

    def _review_add_folder(self):
        if self._core_mode:
            self._narrow_to_selected_folder()
            return
        if not self._selected_uri or self._busy or not self._search_ready:
            return
        uri = self._selected_uri
        self._run('add', lambda: self.search.add_selected_uri(uri))

    def _remove_selected_root(self):
        if self._core_mode:
            self.state_label.setText(
                'Folder access is not what scopes a native search. Owner scope, exclusions and the indexing '
                'pause live in the search settings, confirmed through the system policy agent.')
            return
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
        if self._core_mode:
            self.add_folder_button.setEnabled(scope_enabled)
            self.add_selected_button.setEnabled(False)
            self.remove_root_button.setEnabled(False)
            self.scope_narrow_button.setEnabled(
                scope_enabled and (self.root_list.currentItem() is not None or bool(self._selected_uri)))
            self.scope_clear_narrow_button.setEnabled(scope_enabled and self._core_narrow_path is not None)
        else:
            self.add_folder_button.setEnabled(scope_enabled)
            self.add_selected_button.setEnabled(scope_enabled and bool(self._selected_uri))
            self.remove_root_button.setEnabled(scope_enabled and self.root_list.currentItem() is not None)
        self.search_button.setEnabled(enabled and self._search_ready)
        self.query_edit.setEnabled(enabled and self._search_ready)
        self.continue_button.setEnabled(enabled and self._search_ready and self._cursor is not None)
        counted = len(self._core_hits) if self._core_mode else len(self._hits)
        self.open_button.setEnabled(enabled and self._search_ready
                                    and 0 <= self.result_list.currentRow() < counted)
        if self._core_mode:
            self.retry_button.setEnabled(enabled)
            self.settings_button.setEnabled(not self._busy and not self._closed)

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


def core_identity_line(identity: dict) -> str:
    """The one canonical current-file identity string every surface shows."""
    pieces = [
        f'{identity["kind"]}',
        f'{identity["size"]} bytes',
        f'mtime {identity["mtime_ns"]}',
        f'dev {identity["dev"]} ino {identity["ino"]}',
        f'mount {identity["mount_id"]}' if identity["mount_id"] else 'mount unknown',
        f'identity {identity["identity_state"]}'
        + (' (re-checked now)' if identity['trusted'] else ''),
        f'owner policy generation {identity["policy_generation"]}',
    ]
    if identity['digest']:
        pieces.append(f'SHA-256 {identity["digest"]}')
    else:
        pieces.append('no content hash recorded')
    if identity['protected_content']:
        pieces.append('contents protected: name and metadata only')
    return ' · '.join(piece for piece in pieces if piece)


def _current_file_summary(read: dict) -> str:
    """Render the core's verified current read without pretending to open."""
    if not isinstance(read, dict):
        return 'The native core returned an unusable current-file answer.'
    identity = read.get('identity') or {}
    path = read.get('path') or 'the selected file'
    if read.get('protected_content'):
        return (f'{path}: the owner policy protects this file\'s contents, so its bytes were not read. '
                'Its name and metadata are still searchable.')
    opener = read.get('opened')
    if opener:
        return f'{path}: verified as the same current file and handed to {opener}.'
    digest = read.get('content_hash') or ''
    return (f'{path} is still the same file that was found '
            f'(dev {identity.get("dev")} ino {identity.get("ino")}, {read.get("size")} bytes, '
            f'SHA-256 {digest}). Open it from the file manager, or add an editor hand-off.')


class SearchScopeDialog(QDialog):
    """The owner's read-mostly view of native search authority.

    Scope, exclusions and the indexing pause are shown exactly as the core reports
    them. Applying a change hands one typed document to the owner settings object,
    which can only take effect after the system policy agent has authorized it; a
    refusal, a cancelled prompt or an unreachable core leaves everything as it was.
    """

    def __init__(self, owner_settings, parent=None, *, availability=None):
        super().__init__(parent)
        self.settings = owner_settings
        self.setWindowTitle('Herizon native search settings')
        self.setAccessibleName('Herizon native search settings')
        self.setMinimumSize(520, 360)
        self.resize(620, 460)
        self.setStyleSheet(current_style())
        self._receipt_text = None
        outer = QVBoxLayout(self)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        self.state_label = QLabel('Reading the current owner policy…')
        self.state_label.setObjectName('state')
        self.state_label.setTextFormat(Qt.TextFormat.PlainText)
        self.state_label.setAccessibleName('Owner policy state')
        self.state_label.setWordWrap(True)
        layout.addWidget(self.state_label)

        box = QGroupBox('Authority and scope')
        box_layout = QVBoxLayout(box)
        self.full_radio = QRadioButton('Search this computer: every locally mounted filesystem (owner default)')
        self.full_radio.setAccessibleName('Full local scope')
        self.restricted_radio = QRadioButton('Restricted: only these owner-named roots')
        self.restricted_radio.setAccessibleName('Restricted scope')
        box_layout.addWidget(self.full_radio)
        box_layout.addWidget(self.restricted_radio)
        self.roots_label = QLabel('Roots')
        self.roots_label.setObjectName('subtitle')
        box_layout.addWidget(self.roots_label)
        self.roots_list = QListWidget()
        self.roots_list.setAccessibleName('Owner roots')
        self.roots_list.setMinimumHeight(56)
        self.roots_list.setMaximumHeight(96)
        box_layout.addWidget(self.roots_list)
        roots_row = QHBoxLayout()
        self.add_root_button = QPushButton('Add allowed folder…')
        self.add_root_button.setAccessibleName('Add an allowed root folder for restricted mode')
        self.add_root_button.clicked.connect(self._pick_root)
        self.remove_root_button = QPushButton('Remove selected folder')
        self.remove_root_button.setAccessibleName('Remove the selected allowed root folder')
        self.remove_root_button.clicked.connect(self._remove_root)
        roots_row.addWidget(self.add_root_button)
        roots_row.addWidget(self.remove_root_button)
        box_layout.addLayout(roots_row)
        self.exclusions_label = QLabel('Exclusions')
        self.exclusions_label.setObjectName('subtitle')
        box_layout.addWidget(self.exclusions_label)
        self.exclusions_list = QListWidget()
        self.exclusions_list.setAccessibleName('Owner exclusions')
        self.exclusions_list.setMinimumHeight(56)
        self.exclusions_list.setMaximumHeight(80)
        box_layout.addWidget(self.exclusions_list)
        excl_row = QHBoxLayout()
        self.add_exclusion_button = QPushButton('Add excluded folder…')
        self.add_exclusion_button.setAccessibleName('Add a folder to owner exclusions')
        self.add_exclusion_button.clicked.connect(self._pick_exclusion)
        self.remove_exclusion_button = QPushButton('Remove selected exclusion')
        self.remove_exclusion_button.setAccessibleName('Remove the selected owner exclusion')
        self.remove_exclusion_button.clicked.connect(self._remove_exclusion)
        excl_row.addWidget(self.add_exclusion_button)
        excl_row.addWidget(self.remove_exclusion_button)
        box_layout.addLayout(excl_row)
        layout.addWidget(box)

        self.pause_check = QCheckBox('Pause indexing (owner authority change, confirmed by the policy agent)')
        self.pause_check.setAccessibleName('Pause native indexing')
        self.pause_check.setToolTip(
            'Pausing indexing is part of the owner policy, so it is confirmed through the system policy agent. '
            'The separate “Pause local assistance” choice in Herizon settings stays a per-user switch.')
        layout.addWidget(self.pause_check)
        self.details_label = QLabel('')
        self.details_label.setTextFormat(Qt.TextFormat.PlainText)
        self.details_label.setWordWrap(True)
        self.details_label.setObjectName('subtitle')
        layout.addWidget(self.details_label)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Close)
        self.apply_button = buttons.button(QDialogButtonBox.StandardButton.Apply)
        self.apply_button.setText('Apply as owner')
        self.apply_button.setAccessibleName('Apply the owner policy change')
        buttons.button(QDialogButtonBox.StandardButton.Close).clicked.connect(self.reject)
        self.apply_button.clicked.connect(self._apply)
        outer.addWidget(buttons)
        self._pending_exclusion: str | None = None
        self._reload(availability)

    def _reload(self, availability, receipt=None):
        self._scope = None
        if self.settings is None:
            self.apply_button.setEnabled(False)
            self.setEnabled(False)
            self.state_label.setText(
                'Owner settings are unavailable in this session, so the search authority cannot be changed here.')
            return
        state = availability if isinstance(availability, dict) and availability.get('scope') else None
        if state is None:
            try:
                state = self.settings.availability()
            except core_settings.SettingsError as failure:
                self.state_label.setText(failure.message)
                self.apply_button.setEnabled(False)
                return
        scope = state.get('scope') if isinstance(state.get('scope'), dict) else None
        if scope is None:
            self.apply_button.setEnabled(False)
            note=_scope_access_note()
            if note:
                self.state_label.setText("Search settings require owner access.")
                self.details_label.setText(note)
                return
            self.state_label.setText(
                'The native search core is unreachable, so its owner policy cannot be read and nothing can be '
                'changed. Nothing is edited locally to look like a policy.')
            self.details_label.setText(state.get('cause') or core_settings.UNAVAILABLE_DETAIL)
            return
        self._scope = scope
        summary = (f'Owner policy generation {scope.get("generation")} · mode '
                   f'{"restricted" if scope.get("mode") == core_settings.policy.POLICY_MODE_RESTRICTED else "full local namespace"}'
                   f' · {"indexing paused" if scope.get("indexing_paused") else "indexing active"}')
        self.state_label.setText(f'{receipt.state}: {receipt.message} — {summary}' if receipt is not None else summary)
        self.full_radio.setChecked(scope.get('mode') == core_settings.policy.POLICY_MODE_FULL)
        self.restricted_radio.setChecked(scope.get('mode') == core_settings.policy.POLICY_MODE_RESTRICTED)
        self.roots_list.clear()
        for root in scope.get('roots') or []:
            self.roots_list.addItem(str(root))
        self.exclusions_list.clear()
        for excluded in scope.get('exclusions') or []:
            self.exclusions_list.addItem(str(excluded))
        self.pause_check.setChecked(bool(scope.get('indexing_paused')))
        self.details_label.setText(
            'A change is composed against this exact generation and sent to the root-only settings helper '
            'through the system policy agent. If you cancel the authorization prompt, nothing changes. '
            f'Scope root count: {scope.get("scope_root_count")}. '
            f'Administrative groups read from the OS: {", ".join(scope.get("admin_groups") or [])}.')

    def _choose_folder(self, title):
        dialog = QFileDialog(self, title, str(Path.home()))
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dialog.setFileMode(QFileDialog.FileMode.Directory)
        dialog.setOption(QFileDialog.Option.ShowDirsOnly, True)
        screen = self.screen().availableGeometry()
        dialog.resize(min(600, screen.width()), min(420, screen.height()))
        return dialog.selectedFiles()[0] if dialog.exec() == QDialog.DialogCode.Accepted else ''

    def _pick_root(self):
        folder = self._choose_folder('Choose an allowed root folder')
        if folder:
            self.queue_allowed_roots((folder,))

    def queue_allowed_roots(self, folders):
        """Show preselected paths for review using exactly the native scope dialog."""
        if self._scope is None:
            return
        try:
            roots = [core_settings.policy.normalize_path(folder) for folder in folders]
        except core_settings.policy.PolicyError as refused:
            self.details_label.setText(f'That path cannot be an owner root: {refused.message}')
            return
        known = set(self._current_list(self.roots_list))
        for root in dict.fromkeys(roots):
            if root not in known:
                self.roots_list.addItem(root)
        if roots:
            self.restricted_radio.setChecked(True)
            self.details_label.setText(
                'Review the allowed roots in Restricted mode. Click “Apply as owner” and confirm through '
                'the policy agent to commit this selection.')

    @property
    def applied_scope(self):
        if self._receipt_text and self._receipt_text.get('state') == 'observed':
            return self._receipt_text['after']
        return None

    def _remove_root(self):
        row = self.roots_list.currentRow()
        if row < 0:
            self.details_label.setText('Select a folder in Roots first to remove it.')
            return
        item = self.roots_list.takeItem(row)
        self.details_label.setText(
            f'{item.text()} removed from queued roots. Click “Apply as owner” to commit.')

    def _remove_exclusion(self):
        row = self.exclusions_list.currentRow()
        if row < 0:
            self.details_label.setText('Select a folder in Exclusions first to remove it.')
            return
        item = self.exclusions_list.takeItem(row)
        self.details_label.setText(
            f'{item.text()} removed from queued exclusions. Click “Apply as owner” to commit.')

    def _pick_exclusion(self):
        folder = self._choose_folder('Choose a folder to exclude')
        if not folder:
            return
        try:
            self._pending_exclusion = core_settings.policy.normalize_path(folder)
        except core_settings.policy.PolicyError as refused:
            self._pending_exclusion = None
            self.details_label.setText(f'That path cannot be an owner exclusion: {refused.message}')
            return
        items = [self.exclusions_list.item(index).text() for index in range(self.exclusions_list.count())]
        if self._pending_exclusion not in items:
            self.exclusions_list.addItem(self._pending_exclusion)
        self.details_label.setText(
            f'{self._pending_exclusion} is queued as an exclusion. It takes effect only after '
            '“Apply as owner” and the policy agent confirm it.')

    def _current_list(self, widget) -> list:
        return [widget.item(index).text() for index in range(widget.count())]

    def _apply(self):
        if self.settings is None or not self._scope:
            return
        mode = (core_settings.policy.POLICY_MODE_RESTRICTED if self.restricted_radio.isChecked()
                else core_settings.policy.POLICY_MODE_FULL)
        roots = tuple(self._current_list(self.roots_list))
        exclusions = tuple(self._current_list(self.exclusions_list))
        paused = bool(self.pause_check.isChecked())
        before = self._scope
        try:
            change = self.settings.change(
                mode=mode,
                roots=list(roots) if mode == core_settings.policy.POLICY_MODE_RESTRICTED else None,
                exclusions=list(exclusions),
                indexing_paused=paused,
                release_restrictions=(mode == core_settings.policy.POLICY_MODE_FULL
                                      and before.get('mode') == core_settings.policy.POLICY_MODE_RESTRICTED),
            )
            if change.expected_generation != before.get('generation'):
                self._reload(None)
                self.details_label.setText('The owner policy changed. Review the current settings before applying.')
                return
            self._receipt_text = None
            receipt = self.settings.apply(change)
        except core_settings.SettingsError as refusal:
            self.state_label.setText(refusal.message)
            return
        except Exception as failure:  # UI boundary: report, never half-apply
            self.state_label.setText(f'The owner change could not be completed ({type(failure).__name__}).')
            return
        self._receipt_text = receipt.to_dict()
        self._reload({'state': 'available', 'scope': receipt.after.to_dict()}, receipt=receipt)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Search this computer through the Herizon native search core.')
    parser.add_argument('--root-uri',
                        help='Narrow to an existing folder inside the owner’s current scope; grants nothing.')
    parser.add_argument('--socket', default=None,
                        help='Private core socket (default: the canonical service socket).')
    args = parser.parse_args(argv)
    app = QApplication.instance() or QApplication([])
    provider = core_settings.default_provider(args.socket)
    window = SearchWindow(core_provider=provider,
                          owner_settings=core_settings.OwnerSettings(provider=provider),
                          selected_uri=args.root_uri)
    show_window(window)
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
