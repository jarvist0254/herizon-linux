"""TDD: installed-app inventory with injected registry/shortcut enumerators (U22)."""
from __future__ import annotations

import pytest


def test_merge_registry_and_shortcut_inventory():
    from li.capabilities import (
        AppInventorySource,
        AppPresenceState,
        InstalledAppRecord,
        enumerate_installed_apps,
    )

    def fake_registry():
        return (
            InstalledAppRecord(
                app_id="reg:HKLM\\Uninstall\\Demo",
                name="Demo Suite",
                source=AppInventorySource.REGISTRY_UNINSTALL,
                publisher="Acme",
                version="2.1",
                install_location="C:\\Program Files\\Demo",
            ),
        )

    def fake_shortcuts():
        return (
            InstalledAppRecord(
                app_id="lnk:C:\\Start Menu\\Programs\\Demo Suite.lnk",
                name="Demo Suite",
                source=AppInventorySource.START_MENU_SHORTCUT,
                shortcut_path="C:\\Start Menu\\Programs\\Demo Suite.lnk",
            ),
            InstalledAppRecord(
                app_id="lnk:C:\\Start Menu\\Programs\\Other.lnk",
                name="Other Tool",
                source=AppInventorySource.START_MENU_SHORTCUT,
                shortcut_path="C:\\Start Menu\\Programs\\Other.lnk",
            ),
        )

    apps = enumerate_installed_apps(
        registry_enumerator=fake_registry,
        shortcut_enumerator=fake_shortcuts,
    )
    assert len(apps) == 3
    sources = {a.source for a in apps}
    assert AppInventorySource.REGISTRY_UNINSTALL in sources
    assert AppInventorySource.START_MENU_SHORTCUT in sources
    assert all(a.presence == AppPresenceState.INSTALLED for a in apps)
    public = apps[0].to_public_dict()
    assert public["connected"] == "NOT_CHECKED"
    assert public["callable"] == "NOT_CHECKED"
    assert public["tested"] == "NOT_CHECKED"


def test_dedupe_same_source_and_app_id():
    from li.capabilities import (
        AppInventorySource,
        InstalledAppRecord,
        enumerate_installed_apps,
    )

    dup = InstalledAppRecord(
        app_id="reg:same",
        name="Same",
        source=AppInventorySource.REGISTRY_UNINSTALL,
    )

    apps = enumerate_installed_apps(
        registry_enumerator=lambda: (dup, dup),
        shortcut_enumerator=lambda: (),
    )
    assert len(apps) == 1


def test_registry_probe_error_does_not_fabricate_apps_when_shortcuts_ok():
    from li.capabilities import (
        AppInventoryError,
        AppInventorySource,
        InstalledAppRecord,
        enumerate_installed_apps,
    )

    def boom():
        raise AppInventoryError("registry locked")

    apps = enumerate_installed_apps(
        registry_enumerator=boom,
        shortcut_enumerator=lambda: (
            InstalledAppRecord(
                app_id="lnk:only",
                name="Only Shortcut",
                source=AppInventorySource.START_MENU_SHORTCUT,
            ),
        ),
    )
    assert len(apps) == 1
    assert apps[0].name == "Only Shortcut"


def test_require_any_fails_closed_when_both_empty_or_errors():
    from li.capabilities import AppInventoryError, enumerate_installed_apps

    with pytest.raises(AppInventoryError):
        enumerate_installed_apps(
            registry_enumerator=lambda: (),
            shortcut_enumerator=lambda: (),
            require_any=True,
        )

    def boom():
        raise RuntimeError("nope")

    with pytest.raises(AppInventoryError, match="fail|closed|empty|nope"):
        enumerate_installed_apps(
            registry_enumerator=boom,
            shortcut_enumerator=boom,
            require_any=True,
        )


def test_secret_like_fields_rejected_on_record():
    from li.capabilities import (
        AppInventoryError,
        AppInventorySource,
        InstalledAppRecord,
    )

    with pytest.raises(AppInventoryError, match="secret"):
        InstalledAppRecord(
            app_id="reg:x",
            name="App",
            source=AppInventorySource.REGISTRY_UNINSTALL,
            install_location="C:\\app;password=supersecret",
        )


def test_filter_secret_keys_strips_sensitive_map_entries():
    from li.capabilities.windows_inventory import filter_secret_keys

    cleaned = filter_secret_keys(
        {
            "DisplayName": "Safe App",
            "Publisher": "Acme",
            "Password": "should-drop",
            "API_KEY": "should-drop",
            "DisplayVersion": "1.0",
            "Token": "abc",
            "InstallLocation": "C:\\Safe",
        }
    )
    assert "DisplayName" in cleaned
    assert "Publisher" in cleaned
    assert "DisplayVersion" in cleaned
    assert "InstallLocation" in cleaned
    assert "Password" not in cleaned
    assert "API_KEY" not in cleaned
    assert "Token" not in cleaned


def test_non_record_items_fail_closed():
    from li.capabilities import AppInventoryError, enumerate_installed_apps

    with pytest.raises(AppInventoryError, match="InstalledAppRecord"):
        enumerate_installed_apps(
            registry_enumerator=lambda: [{"name": "dict-not-allowed"}],  # type: ignore[arg-type]
            shortcut_enumerator=lambda: (),
        )


def test_record_frozen_and_public_dict_has_no_secrets_keys():
    from li.capabilities import AppInventorySource, InstalledAppRecord

    rec = InstalledAppRecord(
        app_id="reg:1",
        name="Editor",
        source=AppInventorySource.REGISTRY_UNINSTALL,
        publisher="Vendor",
        version="3",
    )
    public = rec.to_public_dict()
    for banned in ("password", "token", "secret", "api_key", "credential"):
        assert banned not in {k.lower() for k in public}
    with pytest.raises(Exception):
        rec.name = "mutated"  # type: ignore[misc]


def test_empty_without_require_any_returns_empty_tuple():
    from li.capabilities import enumerate_installed_apps

    apps = enumerate_installed_apps(
        registry_enumerator=lambda: (),
        shortcut_enumerator=lambda: (),
        require_any=False,
    )
    assert apps == ()
