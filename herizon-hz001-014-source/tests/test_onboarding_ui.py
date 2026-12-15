import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from PySide6.QtWidgets import QApplication

from li.os_assistance_preferences import PreferencesStore

@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])

def test_new_onboarding_defaults_chat_visible_and_pause_off(app, tmp_path):
    from li.onboarding_ui import OnboardingWindow
    store = PreferencesStore(tmp_path / 'state')
    ui = OnboardingWindow(lambda request: {'state':'PASS'}, 'owner', preferences=store)
    assert ui.require_password.isChecked()
    assert ui.chat_show.isChecked()
    assert not ui.pause_assistance.isChecked()
    assert store.load().chat_show is True
    assert store.load().privacy_paused is False
    ui.close()

def test_password_policy_is_recommended_and_password_free_requires_acknowledgment(app, tmp_path):
    from li.onboarding_ui import OnboardingWindow
    calls = []
    ui = OnboardingWindow(lambda request: calls.append(request), 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'))
    assert ui.require_password.isChecked()
    assert ui.password.isEnabled()
    ui.require_password.setChecked(False)
    assert not ui.password.isEnabled()
    assert 'administrator access' in ui.warning.text()
    ui.submit()
    assert 'Acknowledge' in ui.status.text()
    assert calls == []
    ui.close()

def test_onboarding_preferences_persist_independently_of_account_submit(app, tmp_path):
    from li.onboarding_ui import OnboardingWindow
    calls = []
    store = PreferencesStore(tmp_path / 'state')
    ui = OnboardingWindow(lambda request: calls.append(request) or {'state':'PASS'}, 'owner', preferences=store)
    ui.chat_show.setChecked(False)
    ui.pause_assistance.setChecked(True)
    loaded = store.load()
    assert loaded.chat_show is False
    assert loaded.privacy_paused is True
    assert loaded.core_enabled is True
    assert calls == []
    ui.close()

def test_password_policy_and_failed_helper_behavior_are_preserved(app, tmp_path):
    from li.onboarding_ui import OnboardingWindow
    ui = OnboardingWindow(lambda request: {'state':'FAILED'}, 'owner', preferences=PreferencesStore(tmp_path/'state'))
    ui.require_password.setChecked(False)
    assert 'administrator access' in ui.warning.text()
    assert not ui.acknowledge.isHidden()
    ui.password.setText('fixture-only')
    ui._finished({'state':'FAILED'})
    assert not ui.completed
    assert ui.password.text() == ''
    assert 'did not finish' in ui.status.text()
    ui.close()

def test_cancelling_or_completing_onboarding_does_not_repeat_account_submit(app, tmp_path):
    from li.onboarding_ui import OnboardingWindow
    calls = []
    ui = OnboardingWindow(lambda request: calls.append(request), 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'))
    ui.close()
    assert calls == []
    ui.show()
    ui._finished({'state': 'PASS'})
    assert ui.finish.text() == 'Continue to desktop'
    ui.submit()
    assert calls == []
    assert ui.isHidden()


def test_folder_scopes_are_separate_unchecked_opt_ins_with_exact_uri(app, tmp_path, monkeypatch):
    from pathlib import Path
    from li.onboarding_ui import OnboardingWindow
    from li.os_assistance_protocol import RootRecord
    calls = []
    home = tmp_path / 'home with café'
    for folder in ('Desktop', 'Documents', 'Downloads'):
        (home / folder).mkdir(parents=True)
    monkeypatch.setattr(Path, 'home', lambda: home)
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'),
                          select_root=lambda uri: calls.append(uri) or RootRecord('root-1', uri, uri, 1))
    try:
        assert set(ui.folder_checks) == {'Desktop', 'Documents', 'Downloads'}
        assert all(not check.isChecked() for check in ui.folder_checks.values())
        ui.folder_checks['Desktop'].setChecked(True)
        ui.folder_checks['Downloads'].setChecked(True)
        ui.add_selected_folders.click()
        assert calls == [(home / 'Desktop').as_uri(), (home / 'Downloads').as_uri()]
        assert 'Added 2 folders after review' in ui.folder_status.text()
        assert not any('Documents' in uri for uri in calls)
    finally:
        ui.close()


def test_folder_add_refusal_and_missing_folders_do_not_claim_success(app, tmp_path, monkeypatch):
    from pathlib import Path
    from li.onboarding_ui import OnboardingWindow
    home = tmp_path / 'home'
    (home / 'Desktop').mkdir(parents=True)
    monkeypatch.setattr(Path, 'home', lambda: home)
    calls = []
    def refuse(uri):
        calls.append(uri)
        raise PermissionError('Selected folder was not approved')
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'), select_root=refuse)
    try:
        ui.folder_checks['Desktop'].setChecked(True)
        ui.folder_checks['Documents'].setChecked(True)
        ui.add_selected_folders.click()
        assert calls == [(home / 'Desktop').as_uri()]
        assert 'was not added' in ui.folder_status.text()
        assert 'added' not in ui.folder_status.text().lower().replace('was not added', '')
        assert not (home / 'Documents').exists()
    finally:
        ui.close()


def test_folder_add_is_disabled_when_core_is_off_or_paused(app, tmp_path):
    from li.onboarding_ui import OnboardingWindow
    prefs = PreferencesStore(tmp_path / 'state')
    prefs.set_core_enabled(False)
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner', preferences=prefs)
    try:
        assert not ui.add_selected_folders.isEnabled()
        assert 'Resume local assistance' in ui.folder_status.text()
    finally:
        ui.close()
    prefs.set_core_enabled(True)
    prefs.set_privacy_paused(True)
    paused = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner', preferences=prefs)
    try:
        assert not paused.add_selected_folders.isEnabled()
        assert 'Resume local assistance' in paused.folder_status.text()
    finally:
        paused.close()


def test_short_workspace_keeps_finish_fixed_and_setup_fields_scrollable(app, tmp_path):
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtWidgets import QScrollArea
    from li.onboarding_ui import OnboardingWindow
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'))
    try:
        ui.show()
        app.processEvents()
        ui.resize(510, 480)
        app.processEvents()
        scroll = ui.findChild(QScrollArea, 'setupScrollArea')
        assert scroll is not None
        assert ui.height() <= 480
        assert ui.finish.isVisible()
        assert ui.finish.mapTo(ui, QPoint(0, ui.finish.height())).y() <= ui.height()
        assert scroll.verticalScrollBar().maximum() > 0
        for field in (ui.password, ui.confirmation):
            scroll.ensureWidgetVisible(field)
            app.processEvents()
            field_rect = QRect(field.mapTo(scroll.viewport(), QPoint(0, 0)), field.size())
            assert field.isVisible()
            assert scroll.viewport().rect().intersects(field_rect)
        ui.require_password.setChecked(False)
        scroll.ensureWidgetVisible(ui.acknowledge)
        app.processEvents()
        assert ui.acknowledge.isVisible()
        assert scroll.viewport().rect().intersects(
            QRect(ui.acknowledge.mapTo(scroll.viewport(), QPoint(0, 0)), ui.acknowledge.size())
        )
    finally:
        ui.close()


def test_onboarding_explains_temporary_calamares_password_before_first_sign_in(app, tmp_path):
    from li.onboarding_ui import OnboardingWindow
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'))
    try:
        disclosure = ui.findChild(type(ui.status), 'installPasswordDisclosure')
        assert disclosure is not None
        assert 'Calamares requires a password during installation' in disclosure.text()
        assert 'Use it for your first desktop sign-in' in disclosure.text()
        assert 'keep a password' in disclosure.text()
        assert 'password-free local administrator access' in disclosure.text()
    finally:
        ui.close()


def test_hiding_chat_in_onboarding_keeps_core_on_and_folder_add_available(app, tmp_path, monkeypatch):
    from pathlib import Path
    from li.onboarding_ui import OnboardingWindow
    home = tmp_path / 'home'
    (home / 'Desktop').mkdir(parents=True)
    monkeypatch.setattr(Path, 'home', lambda: home)
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'))
    try:
        ui.folder_checks['Desktop'].setChecked(True)
        assert ui.add_selected_folders.isEnabled()
        ui.chat_show.setChecked(False)
        prefs = PreferencesStore(tmp_path / 'state').load()
        assert (prefs.chat_show, prefs.core_enabled, prefs.privacy_paused) == (False, True, False)
        assert ui.add_selected_folders.isEnabled()
        assert 'Resume local assistance' not in ui.folder_status.text()
    finally:
        ui.close()


def test_every_interactive_control_is_keyboard_reachable_with_accessible_name(app, tmp_path, monkeypatch):
    from pathlib import Path
    from PySide6.QtCore import Qt
    from li.onboarding_ui import OnboardingWindow
    home = tmp_path / 'home'
    (home / 'Desktop').mkdir(parents=True)
    monkeypatch.setattr(Path, 'home', lambda: home)
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'))
    try:
        ui.folder_checks['Desktop'].setChecked(True)
        ui.show()
        app.processEvents()
        controls = [ui.chat_show, ui.pause_assistance,
                    ui.folder_checks['Desktop'], ui.folder_checks['Documents'], ui.folder_checks['Downloads'],
                    ui.add_selected_folders, ui.require_password, ui.password, ui.confirmation, ui.finish]
        for control in controls:
            assert control.isVisible() and control.isEnabled()
            assert control.accessibleName()
            assert control.focusPolicy() != Qt.FocusPolicy.NoFocus
        expected = [id(c) for c in controls]
        visited = []
        current = ui
        limit = len(expected) * 4 + 4
        for _ in range(limit):
            if not current.focusNextPrevChild(True):
                break
            widget = app.focusWidget()
            if widget is None or id(widget) in visited:
                break
            if id(widget) in expected:
                visited.append(id(widget))
            current = widget
        assert visited == expected
    finally:
        ui.close()


def test_chat_visibility_save_failure_does_not_fake_a_hidden_chat(app, tmp_path):
    from li.onboarding_ui import OnboardingWindow
    state = tmp_path / 'state'

    class FailingStore(PreferencesStore):
        def set_chat_show(self, visible):
            raise OSError('fixture write failure')

    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner', preferences=FailingStore(state))
    try:
        assert ui.chat_show.isChecked()
        ui.chat_show.setChecked(False)
        assert ui.chat_show.isChecked()
        assert 'could not be saved' in ui.status.text()
        assert PreferencesStore(state).load().chat_show is True
    finally:
        ui.close()


def test_pause_save_failure_reverts_pause_checkbox_and_gating(app, tmp_path):
    from li.onboarding_ui import OnboardingWindow
    state = tmp_path / 'state'

    class FailingStore(PreferencesStore):
        def set_privacy_paused(self, paused):
            raise OSError('fixture write failure')

    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner', preferences=FailingStore(state))
    try:
        assert not ui.pause_assistance.isChecked()
        ui.pause_assistance.setChecked(True)
        assert not ui.pause_assistance.isChecked()
        assert 'could not be saved' in ui.status.text()
        assert PreferencesStore(state).load().privacy_paused is False
    finally:
        ui.close()


@pytest.mark.parametrize('control,field,new_value', [
    ('chat_show', 'chat_show', True),
    ('pause_assistance', 'privacy_paused', False),
])
def test_onboarding_checkbox_writes_only_the_field_it_names(app, tmp_path, control, field, new_value):
    """Hiding the chat in setup must not pause, unpause, re-enable or re-scope anything."""
    import json
    from li.onboarding_ui import OnboardingWindow
    state = tmp_path / 'state'
    store = PreferencesStore(state)
    store.set_chat_show(False)
    store.set_privacy_paused(True)
    store.set_retain_conversations(False)
    store.set_retain_receipts(False)
    store.set_root_ids(('docs-a', 'media-b'))
    path = state / 'assistance-preferences.json'
    before = json.loads(path.read_text())
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner', preferences=store)
    try:
        getattr(ui, control).click()
        record = json.loads(path.read_text())
        assert record[field] is new_value
        assert {key for key in record if record[key] != before[key]} == {field, 'revision'}
        assert record['core_enabled'] is True
        assert record['root_ids'] == ['docs-a', 'media-b']
        assert record['retain_conversations'] is False and record['retain_receipts'] is False
        assert record['schema_version'] == 2
        assert list(state.glob('*.tmp')) == []
    finally:
        ui.close()


def test_onboarding_does_not_ask_the_user_to_resume_an_available_core(app, tmp_path):
    """The construction placeholder must never survive into the shown label."""
    from li.onboarding_ui import OnboardingWindow
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'))
    try:
        assert PreferencesStore(tmp_path / 'state').load().core_enabled is True
        assert 'Resume local assistance' not in ui.folder_status.text()
        assert 'only after review' in ui.folder_status.text()
    finally:
        ui.close()


def test_onboarding_does_not_ask_the_user_to_resume_an_available_core(app, tmp_path):
    """A fresh profile has the core on, so setup must not read as if it started off."""
    from li.onboarding_ui import OnboardingWindow
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'))
    try:
        assert PreferencesStore(tmp_path / 'state').load().core_enabled is True
        assert 'Resume local assistance' not in ui.folder_status.text()
        assert 'only after review' in ui.folder_status.text()
    finally:
        ui.close()


def test_onboarding_tab_chain_stops_are_all_named_actionable_controls(app, tmp_path):
    """Every keyboard stop names itself, and the choices come in layout order."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QCheckBox, QLineEdit
    from li.onboarding_ui import OnboardingWindow
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'))
    try:
        ui.show()
        app.processEvents()
        stops = []
        current = ui
        for _ in range(24):
            if not current.focusNextPrevChild(True):
                break
            widget = app.focusWidget()
            if widget is None or any(widget is seen for seen in stops):
                break
            stops.append(widget)
            current = widget
        assert stops, 'the setup window has no keyboard focus stop'
        for widget in stops:
            assert widget.focusPolicy() != Qt.FocusPolicy.NoFocus
            assert widget.accessibleName(), type(widget).__name__
        actionable = [widget for widget in stops
                      if isinstance(widget, (QCheckBox, QLineEdit)) or widget is ui.finish]
        assert actionable == [ui.chat_show, ui.pause_assistance,
                              ui.folder_checks['Desktop'], ui.folder_checks['Documents'],
                              ui.folder_checks['Downloads'], ui.require_password,
                              ui.password, ui.confirmation, ui.finish]
        # Whichever stop the sheet itself occupies, it must not be anonymous:
        # it is the first Tab press after the window opens.
        assert ui.setup_scroll.accessibleName()
    finally:
        ui.close()
        app.processEvents()


def test_onboarding_choice_and_confirmation_need_no_mouse(app, tmp_path):
    """Space on the focused visibility choice persists it; Space on Finish submits."""
    import time
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from li.onboarding_ui import OnboardingWindow
    store = PreferencesStore(tmp_path / 'state')
    calls = []
    # submit() wipes the request dict once the helper has it, so snapshot the payload.
    ui = OnboardingWindow(lambda request: calls.append(dict(request)) or {'state': 'PASS'}, 'owner', preferences=store)
    try:
        ui.show()
        app.processEvents()
        ui.chat_show.setFocus(Qt.TabFocusReason)
        assert app.focusWidget() is ui.chat_show
        QTest.keyClick(ui.chat_show, Qt.Key_Space)
        app.processEvents()
        assert not ui.chat_show.isChecked()
        assert store.load().chat_show is False
        ui.password.setText('fixture-pass-1')
        ui.confirmation.setText('fixture-pass-1')
        ui.finish.setFocus(Qt.TabFocusReason)
        assert app.focusWidget() is ui.finish
        QTest.keyClick(ui.finish, Qt.Key_Space)
        deadline = time.monotonic() + 3
        while not calls and time.monotonic() < deadline:
            app.processEvents()
            QTest.qWait(10)
        assert len(calls) == 1
        assert calls[0]['require_password'] is True and calls[0]['password'] == 'fixture-pass-1'
        while not ui.completed and time.monotonic() < deadline:
            app.processEvents()
            QTest.qWait(10)
        assert ui.completed
        assert ui.finish.text() == 'Continue to desktop'
        assert store.load().chat_show is False
    finally:
        ui.close()
        app.processEvents()


def test_onboarding_shows_a_waiting_account_helper_and_a_saved_one(app, tmp_path):
    """Loading and terminal feedback are distinct, and Finish stays disabled while busy."""
    import threading
    import time
    from PySide6.QtTest import QTest
    from li.onboarding_ui import OnboardingWindow
    started, release = threading.Event(), threading.Event()
    entries = []

    def slow(request):
        entries.append(request.get('username'))
        started.set()
        release.wait(5)
        return {'state': 'PASS'}

    ui = OnboardingWindow(slow, 'owner', preferences=PreferencesStore(tmp_path / 'state'))
    try:
        ui.show()
        app.processEvents()
        ui.password.setText('fixture-pass-1')
        ui.confirmation.setText('fixture-pass-1')
        ui.submit()
        assert started.wait(3), 'setup never reached the account helper'
        assert 'Authenticate to save' in ui.status.text()
        assert not ui.finish.isEnabled()
        ui.submit()
        assert entries == ['owner']
        release.set()
        deadline = time.monotonic() + 3
        while not ui.completed and time.monotonic() < deadline:
            app.processEvents()
            QTest.qWait(10)
        assert ui.completed and 'Setup saved' in ui.status.text()
        assert ui.finish.isEnabled() and ui.finish.text() == 'Continue to desktop'
        assert ui.password.text() == '' and ui.confirmation.text() == ''
    finally:
        ui.close()
        app.processEvents()


def test_onboarding_never_starts_an_inference_owner_or_fabricates_a_root(app, tmp_path, monkeypatch):
    """Setup's default folder wiring may not create a model/head worker or issue a scope."""
    import subprocess
    from pathlib import Path
    from li import onboarding_ui
    from li import os_local_models
    from li.onboarding_ui import OnboardingWindow
    home = tmp_path / 'home'
    (home / 'Desktop').mkdir(parents=True)
    state = tmp_path / 'state'
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    monkeypatch.setattr(Path, 'home', lambda: home)
    monkeypatch.setattr(onboarding_ui, '_state_directory', lambda: state)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(runtime))

    def forbidden(*args, **kwargs):
        raise AssertionError('Onboarding constructed an inference owner')

    for owned in ('LocalControllerModel', 'HeadService'):
        monkeypatch.setattr(getattr(os_local_models, owned), '__init__', forbidden)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    store = PreferencesStore(state)
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner', preferences=store)
    try:
        ui.folder_checks['Desktop'].setChecked(True)
        ui.add_selected_folders.click()
        assert 'was not added' in ui.folder_status.text()
        assert 'Added' not in ui.folder_status.text()
        assert store.load().root_ids == ()
        assert ui.folder_checks['Desktop'].isChecked()
    finally:
        ui.close()
        app.processEvents()


@pytest.mark.parametrize('available', [(0, 0, 1280, 720), (0, 32, 1440, 868)])
def test_onboarding_window_stays_inside_release_screen_sizes(app, tmp_path, monkeypatch, available):
    """SOURCE_UI_PREVIEW geometry only: the whole window fits, and Finish never scrolls away.

    Offscreen Qt has no usable font directory, so this pins structural geometry,
    never typography, contrast or the two independent >9.00 visual reviews.
    """
    from PySide6.QtCore import QPoint, QRect
    from li.desktop_style import show_window
    from li.onboarding_ui import OnboardingWindow

    class FakeScreen:
        def availableGeometry(self):
            return QRect(*available)

    monkeypatch.setattr(OnboardingWindow, 'screen', lambda self: FakeScreen())
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'))
    try:
        show_window(ui)
        app.processEvents()
        _, top, width, height = available
        assert ui.minimumSizeHint().height() <= height
        assert ui.height() <= height and ui.width() <= width
        assert ui.geometry().y() >= top
        assert ui.geometry().bottom() <= top + height - 1
        assert ui.finish.isVisible() and ui.status.isVisible()
        assert ui.finish.mapTo(ui, QPoint(0, ui.finish.height())).y() <= ui.height()
        assert ui.status.mapTo(ui, QPoint(0, ui.status.height())).y() <= ui.height()
    finally:
        ui.close()
        app.processEvents()


def test_onboarding_uses_the_shared_visible_focus_chrome(app, tmp_path):
    """The setup window must carry the same focus ring contract as the chat panel."""
    from li.onboarding_ui import OnboardingWindow
    ui = OnboardingWindow(lambda request: {'state': 'PASS'}, 'owner',
                          preferences=PreferencesStore(tmp_path / 'state'))
    try:
        sheet = ui.styleSheet()
        assert '#79d4d9' in sheet
        for selector in ('QLineEdit:focus', 'QCheckBox:focus', 'QPushButton:focus'):
            assert selector in sheet, selector
        margins = ui.layout().contentsMargins()
        assert (margins.left(), margins.top()) == (24, 22)
    finally:
        ui.close()
