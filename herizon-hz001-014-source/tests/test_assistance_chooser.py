import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from li.assistance_chooser import AssistanceChooser
from li.os_assistance_protocol import InsertText, Proposal, Suggestion, SuggestionSet, TargetIdentity


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def _suggestions():
    item = Suggestion("s1", "Show disk space", "df", ("-h",), "1.0", ({"title": "df manual"},), ("Read filesystem usage",), "user", "ordinary", ("Output can vary by mount namespace",))
    return SuggestionSet("available", (item,), "generation-1", ())


def _proposal():
    return Proposal(
        "p1", "storage.mount", TargetIdentity("block", "volume-1", "Archive drive", "a" * 64),
        {"filesystem": "ext4", "mount_point": None}, "b" * 64,
        "Mount the selected data volume read/write", "Polkit authorization may be requested",
        "2026-10-06T12:00:00Z",
    )


def test_choose_returns_only_explicit_selected_insert_text(app):
    chooser = AssistanceChooser()
    details = []
    def select_and_inspect():
        chooser.list_widget.setCurrentRow(0)
        details.append(chooser.suggestion_details.text())
    QTimer.singleShot(0, select_and_inspect)
    QTimer.singleShot(10, lambda: chooser.select_button.click())
    assert chooser.choose(_suggestions()) == InsertText("Show disk space", len("Show disk space"))
    assert "Read filesystem usage" in details[0]
    assert "df manual" in details[0]
    assert "Output can vary" in details[0]


def test_choose_unknown_or_cancelled_set_has_no_selection(app):
    chooser = AssistanceChooser()
    unavailable = SuggestionSet("unknown", (), "generation-1", ("Sources are unavailable",))
    assert chooser.choose(unavailable) is None


def test_navigation_enables_insert_but_cancel_never_inserts(app):
    chooser = AssistanceChooser()
    observed = []

    def navigate_then_cancel():
        chooser.list_widget.setCurrentRow(0)
        observed.append(chooser.select_button.isEnabled())
        chooser.cancel_button.click()

    QTimer.singleShot(0, navigate_then_cancel)
    assert chooser.choose(_suggestions()) is None
    # Moving to a suggestion only arms the explicit Insert button; it never
    # inserts by itself, and cancelling still returns no selection.
    assert observed == [True]


def test_return_key_on_list_does_not_implicitly_insert(app):
    chooser = AssistanceChooser()

    def navigate_and_press_return():
        chooser.list_widget.setCurrentRow(0)
        chooser.list_widget.setFocus()
        QTest.keyClick(chooser.list_widget, Qt.Key.Key_Return)

    QTimer.singleShot(0, navigate_and_press_return)
    # If Return ever became an implicit accept, choose() would return an
    # InsertText and the assertion below would turn RED. The guard timer only
    # closes the dialog if Return neither accepted nor rejected it.
    QTimer.singleShot(30, lambda: chooser._active_dialog.reject() if chooser._active_dialog else None)
    assert chooser.choose(_suggestions()) is None


def test_confirmation_displays_bound_fields_and_defaults_to_cancel(app):
    chooser = AssistanceChooser()
    dialog = chooser._confirmation_dialog(_proposal())
    assert chooser.cancel_button.isDefault()
    rendered = " ".join(label.text() for label in dialog.findChildren(QLabel))
    assert "Archive drive" in rendered
    assert "ext4" in rendered
    assert "read/write" in rendered
    assert "Polkit" in rendered
    assert chooser.approve_button.isEnabled() is False
    assert chooser.confirm_checkbox.accessibleName()
    dialog.close()


def test_cancel_and_enter_never_confirm_unchecked_proposal(app):
    chooser = AssistanceChooser()
    results = []
    QTimer.singleShot(0, lambda: QTest.keyClick(chooser.cancel_button, Qt.Key.Key_Return))
    results.append(chooser.confirm(_proposal()))
    assert results == [False]


def test_confirmation_requires_explicit_checkbox_and_button(app):
    chooser = AssistanceChooser()
    def approve_explicitly():
        chooser.confirm_checkbox.setChecked(True)
        chooser.approve_button.click()
    QTimer.singleShot(0, approve_explicitly)
    assert chooser.confirm(_proposal()) is True


def test_enter_on_focused_armed_continue_does_not_approve(app):
    chooser = AssistanceChooser()
    def press_enter():
        chooser.confirm_checkbox.setChecked(True)
        chooser.approve_button.setFocus()
        QTest.keyClick(chooser.approve_button, Qt.Key.Key_Return)
    QTimer.singleShot(0, press_enter)
    QTimer.singleShot(30, lambda: chooser._active_dialog.reject() if chooser._active_dialog else None)
    assert chooser.confirm(_proposal()) is False


def test_installed_document_path_and_version_are_visible_sources(app):
    chooser = AssistanceChooser()
    item = Suggestion('s1','df -h','df',('-h',),'9.4',({'path':'/usr/share/man/man1/df.1.gz','package':'coreutils','version':'9.4'},),(), 'user','ordinary',())
    rendered = []
    def inspect():
        chooser.list_widget.setCurrentRow(0)
        rendered.append(chooser.suggestion_details.text())
        chooser.cancel_button.click()
    QTimer.singleShot(0,inspect)
    assert chooser.choose(SuggestionSet('available',(item,),'generation-1',())) is None
    assert '/usr/share/man/man1/df.1.gz' in rendered[0] and '9.4' in rendered[0]


def test_scope_confirmation_uses_folder_language_not_storage_labels(app):
    chooser = AssistanceChooser()
    proposal = Proposal('p1','scope.add',TargetIdentity('directory','selected-directory','Documents','a'*64),{'uri':'file:///home/tester/Documents'},'a'*64,'Index this folder for local search','Current user','2099-01-01T00:00:00Z')
    dialog = chooser._confirmation_dialog(proposal)
    try:
        rendered = ' '.join(label.text() for label in dialog.findChildren(QLabel))
        assert 'storage' not in dialog.windowTitle().lower()
        assert 'Filesystem:' not in rendered
        assert 'Index this folder' in rendered
    finally:
        dialog.close()


# --- Task Q4 (A7) additions: chooser content honesty. The rendered detail block must
#     carry exactly the fields li/terminal_assistance.py validates and
#     li/command_knowledge.py produces (version, risk, effects, privilege, sources,
#     uncertainty) and must never present a drive or file "target" for a suggestion:
#     the bound target belongs to the action review, not the command line. ---

def test_suggestion_details_render_every_grounded_field_and_no_invented_target(app):
    chooser = AssistanceChooser()
    item = Suggestion(
        "s1",
        "rm -rf --no-preserve-root /",
        "rm",
        ("-rf", "--no-preserve-root", "/"),
        "9.4",
        ({"path": "/usr/share/man/man1/rm.1.gz", "package": "coreutils", "version": "9.4"},),
        ("This can wipe the OS! Recursive deletion disables root preservation.",),
        "elevated",
        "destructive",
        ("redirection effect requires review",),
    )
    rendered = []

    def inspect():
        chooser.list_widget.setCurrentRow(0)
        rendered.append(chooser.suggestion_details.text())
        chooser.cancel_button.click()

    QTimer.singleShot(0, inspect)
    assert chooser.choose(SuggestionSet("available", (item,), "generation-1", ())) is None
    text = rendered[0]
    assert "Suggestion: rm -rf --no-preserve-root /" in text
    assert "Installed version: 9.4" in text
    assert "Risk: destructive" in text
    assert "Effects: This can wipe the OS! Recursive deletion disables root preservation." in text
    assert "Privilege: elevated" in text
    assert "Sources: /usr/share/man/man1/rm.1.gz" in text
    assert "Uncertainty: redirection effect requires review" in text
    assert "Target:" not in text
    assert "Filesystem:" not in text


def test_suggestion_details_do_not_invent_version_sources_or_privilege(app):
    chooser = AssistanceChooser()
    item = Suggestion("s1", "brand-unknown --flag", None, None, None, (), (), "unknown", "unknown", ())
    rendered = []

    def inspect():
        chooser.list_widget.setCurrentRow(0)
        rendered.append(chooser.suggestion_details.text())
        chooser.cancel_button.click()

    QTimer.singleShot(0, inspect)
    assert chooser.choose(SuggestionSet("available", (item,), "generation-1", ())) is None
    text = rendered[0]
    assert "Installed version: Not established" in text
    assert "Effects: Not specified" in text
    assert "Sources: No linked documentation" in text
    assert "Uncertainty: None reported" in text
    assert "9.4" not in text and "coreutils" not in text
