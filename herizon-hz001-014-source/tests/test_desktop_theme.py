"""Herizon desktop-identity consistency: every brand asset the ISO build
references must be installed by the same build script."""
import re
from pathlib import Path

BUILD = Path(__file__).resolve().parent.parent / 'os_image' / 'build_iso.sh'
TUNE = Path(__file__).resolve().parent.parent / 'os_image' / 'installed' / 'desktop_tune.sh'


def test_brand_icons_referenced_are_installed():
    text = BUILD.read_text(encoding='utf-8')
    referenced = set(re.findall(r'^Icon=(herizon-[A-Za-z-]+)\s*$', text, re.M))
    assert referenced, 'expected herizon-* desktop icons in build_iso.sh'
    for name in sorted(referenced):
        assert f'/hicolor/scalable/apps/{name}.svg' in text, name


def test_window_chrome_matches_dark_gtk_theme():
    text = BUILD.read_text(encoding='utf-8')
    assert 'value="Greybird-dark"' in text
    assert 'name="theme" type="string" value="Greybird"' not in text


def test_desktop_tune_brands_menu_button_and_grows_panel_icons():
    text = BUILD.read_text(encoding='utf-8') + (TUNE.read_text(encoding='utf-8') if TUNE.exists() else '')
    assert ('/plugin-1/button-icon' in text or 'button-icon' in text) and 'herizon-logo' in text
    assert ('/panels/panel-1/icon-size' in text or 'icon-size' in text)
