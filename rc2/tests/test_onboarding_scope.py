"""Exercise the real Qt setup and native policy review in the signed image."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from li.onboarding_ui import OnboardingWindow
from li.os_assistance_preferences import PreferencesStore
from li.os_core_settings import AuthorizationResult, OwnerScope, OwnerSettings, SettingsError
from li.search_ui import SearchScopeDialog


class ReviewFixture:
    def __init__(self, scope):
        self.scope = scope
        self.calls = []
        self.grant = True

    def availability(self):
        return {"state": "available", "scope": self.scope.to_dict()}

    def current_scope(self):
        return self.scope

    def authorize(self, text):
        change = json.loads(text)
        self.calls.append(change)
        if not self.grant:
            raise SettingsError("authorization_refused", "Owner authorization cancelled")
        assert change["expected_generation"] == self.scope.generation
        assert change["release_restrictions"] is False
        self.scope = replace(self.scope, mode=change["mode"], roots=tuple(change["roots"]),
                             exclusions=tuple(change["exclusions"]), indexing_paused=change["indexing_paused"],
                             generation=self.scope.generation + 1)
        return AuthorizationResult(True, "ok", "Owner policy updated", self.scope.generation)


class NativeOnboardingScopeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = TemporaryDirectory(dir="/tmp/lab")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.desktop = self.home / "Desktop"
        self.desktop.mkdir()
        self.documents = self.home / "Documents"
        self.documents.mkdir()
        self.preference = PreferencesStore(self.home / "state")

    def review(self, scope, action, **fixture_options):
        fixture = ReviewFixture(scope)
        for key, value in fixture_options.items():
            setattr(fixture, key, value)
        settings = OwnerSettings(provider=fixture, boundary=fixture)
        window = OnboardingWindow(lambda _: None, "fixture", preferences=self.preference, owner_settings=settings)
        self.addCleanup(window.close)
        window.folder_checks["Desktop"].setChecked(True)

        def opened(dialog):
            self.assertEqual(fixture.calls, [])
            self.assertTrue(dialog.restricted_radio.isChecked())
            self.assertIn(str(self.desktop), dialog._current_list(dialog.roots_list))
            action(dialog, fixture)
            return dialog.result()

        with patch.object(Path, "home", return_value=self.home), patch.object(SearchScopeDialog, "exec", opened):
            window.add_selected_folders.click()
        return window, fixture

    def test_close_discards_proposal_without_authorization(self):
        window, fixture = self.review(OwnerScope("full"), lambda dialog, _: dialog.reject())
        self.assertEqual(fixture.scope.mode, "full")
        self.assertEqual(fixture.calls, [])
        self.assertTrue(window.folder_checks["Desktop"].isChecked())
        self.assertIn("Open native search settings", window.folder_status.text())

    def test_apply_switches_full_to_only_the_reviewed_path(self):
        window, fixture = self.review(OwnerScope("full"), lambda dialog, _: dialog.apply_button.click())
        self.assertEqual(len(fixture.calls), 1)
        self.assertEqual(fixture.scope.mode, "restricted")
        self.assertEqual(fixture.scope.roots, (str(self.desktop),))
        self.assertEqual(fixture.scope.generation, 2)
        self.assertEqual(self.preference.load().root_ids, ())
        self.assertFalse(window.folder_checks["Desktop"].isChecked())
        self.assertIn("Verified in native search scope: Desktop", window.folder_status.text())

    def test_existing_roots_exclusions_and_indexing_pause_are_preserved(self):
        hidden = str(self.documents / "private")
        before = OwnerScope("restricted", (str(self.documents),), (hidden,), True)
        _, fixture = self.review(before, lambda dialog, _: dialog.apply_button.click())
        self.assertEqual(fixture.scope.roots, (str(self.documents), str(self.desktop)))
        self.assertEqual(fixture.scope.exclusions, (hidden,))
        self.assertTrue(fixture.scope.indexing_paused)

    def test_denied_owner_authorization_does_not_report_a_folder(self):
        window, fixture = self.review(OwnerScope("full"), lambda dialog, _: dialog.apply_button.click(), grant=False)
        self.assertEqual(len(fixture.calls), 1)
        self.assertEqual(fixture.scope.generation, 1)
        self.assertTrue(window.folder_checks["Desktop"].isChecked())
        self.assertNotIn("Verified in native search scope", window.folder_status.text())

    def test_stale_dialog_reloads_without_passing_a_change_to_the_agent(self):
        def concurrent_update(dialog, fixture):
            fixture.scope = OwnerScope("restricted", (str(self.documents),), generation=2)
            dialog.apply_button.click()
            self.assertIn("owner policy changed", dialog.details_label.text())

        _, fixture = self.review(OwnerScope("full"), concurrent_update)
        self.assertEqual(fixture.calls, [])
        self.assertEqual(fixture.scope.roots, (str(self.documents),))


if __name__ == "__main__":
    unittest.main(verbosity=2)
