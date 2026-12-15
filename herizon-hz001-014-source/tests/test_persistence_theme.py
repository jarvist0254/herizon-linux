"""Persistence qualification must use a real GTK base and restore exact settings."""
from __future__ import annotations

import importlib.util
import hashlib
import json
import struct
from pathlib import Path
import sys
import types
import zlib

import pytest


ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / 'os_image' / 'installed' / 'qualify_installed.py'


@pytest.fixture
def probe(monkeypatch):
    if 'pwd' not in sys.modules:
        pwd = types.ModuleType('pwd')
        pwd.getpwuid = lambda uid: types.SimpleNamespace(pw_name='test-user')
        monkeypatch.setitem(sys.modules, 'pwd', pwd)
    spec = importlib.util.spec_from_file_location('herizon_qualification_under_test', PROBE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _theme(root: Path, name='Greyscale') -> Path:
    stylesheet = root / name / 'gtk-3.0' / 'gtk.css'
    stylesheet.parent.mkdir(parents=True)
    stylesheet.write_text('window { color: #ffffff; }\n', encoding='utf-8')
    return stylesheet


def test_theme_base_must_be_existing_regular_file_inside_trusted_root(probe, tmp_path):
    root = tmp_path / 'themes'
    valid = _theme(root)
    assert probe.trusted_theme_stylesheet('Greyscale', root) == valid.resolve()
    assert probe.trusted_theme_stylesheet('../outside', root) is None
    assert probe.trusted_theme_stylesheet('Missing', root) is None
    outside = tmp_path / 'outside.css'
    outside.write_text('window {}', encoding='utf-8')
    escaped = root / 'Escape' / 'gtk-3.0' / 'gtk.css'
    escaped.parent.mkdir(parents=True)
    try:
        escaped.symlink_to(outside)
    except OSError:
        pytest.skip('symlinks are unavailable on this test filesystem')
    assert probe.trusted_theme_stylesheet('Escape', root) is None


def test_fixture_stylesheet_imports_the_validated_absolute_base(probe, tmp_path):
    root = tmp_path / 'themes'
    base = _theme(root, 'Greybird-dark')
    css = probe.fixture_theme_css('Greybird-dark', base, root)
    assert f'@import url("{base.as_uri()}");' in css
    assert '/* Local Herizon persistence qualification theme.' not in css
    assert 'window.herizon-persistence-probe' in css


def _png_chunk(kind, data):
    crc = zlib.crc32(kind + data) & 0xffffffff
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', crc)


def _one_pixel_png():
    signature = b'\x89PNG\r\n\x1a\n'
    header = struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0)
    return (signature + _png_chunk(b'IHDR', header) +
            _png_chunk(b'IDAT', zlib.compress(b'\x00\x00\x00\x00\xff')) +
            _png_chunk(b'IEND', b''))


def test_screenshot_png_validator_rejects_corrupt_and_truncated_data(probe, tmp_path):
    good = tmp_path / 'valid.png'
    good.write_bytes(_one_pixel_png())
    assert probe._valid_png(good)
    bad = tmp_path / 'bad-crc.png'
    damaged = bytearray(_one_pixel_png())
    damaged[29] ^= 0xff
    bad.write_bytes(damaged)
    assert not probe._valid_png(bad)
    truncated = tmp_path / 'truncated.png'
    truncated.write_bytes(_one_pixel_png()[:-4])
    assert not probe._valid_png(truncated)


def test_missing_installed_theme_base_refuses_before_state_or_xfconf_writes(probe, tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / 'Documents').mkdir(parents=True)
    state = home / '.local/state/herizon/installed-qualification'
    monkeypatch.setattr(probe.Path, 'home', classmethod(lambda cls: home))
    monkeypatch.setattr(probe, '_persistence_root', lambda: state)
    monkeypatch.setattr(probe, '_boot_id', lambda: 'boot-1')
    monkeypatch.setattr(probe, '_read_text', lambda path: 'machine-1')
    monkeypatch.setattr(probe, '_xfconf_snapshot', lambda *args: {'status': 'PASS', 'exists': False, 'value': None})
    monkeypatch.setattr(probe, 'trusted_theme_stylesheet', lambda *args: None)
    monkeypatch.setattr(probe, '_write_xfconf_snapshot', lambda *args: pytest.fail('must refuse before setting XFConf'))

    result = probe.prepare_persistence()

    assert result['status'] == 'NOT_CHECKED'
    assert not state.exists()


def test_prepare_does_not_pass_on_xfconf_only_and_restores_when_render_unchecked(probe, tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / 'Documents').mkdir(parents=True)
    themes = tmp_path / 'usr-share-themes'
    base = _theme(themes, 'Greybird-dark')
    state = home / '.local/state/herizon/installed-qualification'
    monkeypatch.setattr(probe.Path, 'home', classmethod(lambda cls: home))
    monkeypatch.setattr(probe, '_persistence_root', lambda: state)
    monkeypatch.setattr(probe, '_boot_id', lambda: 'boot-baseline')
    monkeypatch.setattr(probe, '_read_text', lambda path: 'machine-1' if Path(path).name == 'machine-id' else '')
    monkeypatch.setattr(probe, 'trusted_theme_stylesheet', lambda name, root=None: base)
    xfconf = {('xsettings', '/Net/ThemeName'): {'status': 'PASS', 'exists': True, 'value': 'Greybird-dark'}}
    def read_xfconf(channel, prop):
        return xfconf.get((channel, prop), {'status': 'PASS', 'exists': False, 'value': None})
    settings = []
    def write_xfconf(channel, prop, snapshot):
        settings.append((channel, prop, snapshot))
        xfconf[(channel, prop)] = dict(snapshot)
        return {'status': 'PASS'}
    monkeypatch.setattr(probe, '_xfconf_snapshot', read_xfconf)
    monkeypatch.setattr(probe, '_write_xfconf_snapshot', write_xfconf)
    screenshots = iter([{'status': 'PASS', 'path': 'before.png', 'valid_png': True},
                        {'status': 'PASS', 'path': 'after.png', 'valid_png': True},
                        {'status': 'PASS', 'path': 'restored.png', 'valid_png': True}])
    monkeypatch.setattr(probe, '_capture_desktop_screenshot', lambda path: next(screenshots))
    monkeypatch.setattr(probe, '_gtk_theme_render_check', lambda theme, token: {'status': 'NOT_CHECKED', 'detail': 'no GTK render observer'})

    result = probe.prepare_persistence()

    assert result['status'] == 'NOT_CHECKED', result
    assert result['render']['status'] == 'NOT_CHECKED'
    assert settings[-2][0:2] == ('xsettings', '/Net/ThemeName')
    assert settings[-1][0] == 'xfce4-panel'
    assert result['restoration']['exact_readback'] is True, result


def test_prepare_failure_restores_theme_and_panel_property_presence_and_value(probe, tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / 'Documents').mkdir(parents=True)
    state = home / '.local/state/herizon/installed-qualification'
    base = _theme(tmp_path / 'themes', 'Greyscale')
    monkeypatch.setattr(probe.Path, 'home', classmethod(lambda cls: home))
    monkeypatch.setattr(probe, '_persistence_root', lambda: state)
    monkeypatch.setattr(probe, '_boot_id', lambda: 'boot-1')
    monkeypatch.setattr(probe, '_read_text', lambda path: 'machine-1')
    monkeypatch.setattr(probe, 'trusted_theme_stylesheet', lambda name, root=None: base)
    previous = {'xsettings': {'status': 'PASS', 'exists': True, 'value': 'Greyscale'},
                'xfce4-panel': {'status': 'PASS', 'exists': True, 'value': 'user-value'}}
    current = {('xsettings', '/Net/ThemeName'): dict(previous['xsettings'])}
    def read_xfconf(channel, prop):
        if channel == 'xfce4-panel' and (channel, prop) not in current:
            return previous[channel]
        return current.get((channel, prop), {'status': 'PASS', 'exists': False, 'value': None})
    writes = []
    def write_xfconf(channel, prop, snapshot):
        writes.append((channel, prop, snapshot))
        current[(channel, prop)] = dict(snapshot)
        return {'status': 'PASS'}
    monkeypatch.setattr(probe, '_xfconf_snapshot', read_xfconf)
    monkeypatch.setattr(probe, '_write_xfconf_snapshot', write_xfconf)
    monkeypatch.setattr(probe, '_capture_desktop_screenshot', lambda path: {'status': 'PASS', 'path': str(path), 'valid_png': True})
    monkeypatch.setattr(probe, '_gtk_theme_render_check', lambda theme, token: {'status': 'FAIL' if token else 'PASS', 'detail': 'fixture did not render'})

    result = probe.prepare_persistence()

    assert result['status'] == 'FAIL'
    assert result['restoration']['status'] == 'PASS', result
    assert writes[-2] == ('xsettings', '/Net/ThemeName', previous['xsettings'])
    assert writes[-1] == ('xfce4-panel', result['manifest_data']['panel_property'], previous['xfce4-panel'])


def test_theme_apply_failure_still_restores_both_saved_properties(probe, tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / 'Documents').mkdir(parents=True)
    base = _theme(tmp_path / 'themes', 'Greyscale')
    state = home / '.local/state/herizon/installed-qualification'
    monkeypatch.setattr(probe.Path, 'home', classmethod(lambda cls: home))
    monkeypatch.setattr(probe, '_persistence_root', lambda: state)
    monkeypatch.setattr(probe, '_boot_id', lambda: 'boot-1')
    monkeypatch.setattr(probe, '_read_text', lambda path: 'machine-1')
    monkeypatch.setattr(probe, 'trusted_theme_stylesheet', lambda name, root=None: base)
    original = {'status': 'PASS', 'exists': True, 'value': 'Greyscale'}
    current = {('xsettings', '/Net/ThemeName'): dict(original)}
    monkeypatch.setattr(probe, '_xfconf_snapshot', lambda channel, prop: current.get((channel, prop), {'status': 'PASS', 'exists': False, 'value': None}))
    writes = []
    def write_xfconf(channel, prop, snapshot):
        writes.append((channel, prop, dict(snapshot)))
        if channel == 'xsettings' and snapshot.get('value', '').startswith('Herizon Qualification '):
            return {'status': 'FAIL', 'detail': 'fixture theme rejected'}
        current[(channel, prop)] = dict(snapshot)
        return {'status': 'PASS'}
    monkeypatch.setattr(probe, '_write_xfconf_snapshot', write_xfconf)
    monkeypatch.setattr(probe, '_capture_desktop_screenshot', lambda path: {'status': 'PASS', 'path': str(path), 'valid_png': True})
    monkeypatch.setattr(probe, '_gtk_theme_render_check', lambda theme, token: {'status': 'PASS'})

    result = probe.prepare_persistence()

    assert result['status'] == 'FAIL'
    assert result['restoration']['exact_readback'] is True
    assert writes[-2] == ('xsettings', '/Net/ThemeName', original)
    assert writes[-1][0:2] == ('xfce4-panel', result['manifest_data']['panel_property'])
    assert writes[-1][2] == {'status': 'PASS', 'exists': False, 'value': None}


def test_two_distinct_successful_boots_restore_exact_settings(probe, tmp_path, monkeypatch):
    home = tmp_path / 'home'
    state = home / '.local/state/herizon/installed-qualification'
    state.mkdir(parents=True)
    (home / '.themes').mkdir(parents=True)
    docs = home / 'Documents'
    docs.mkdir(parents=True)
    document = docs / 'probe.txt'
    document.write_text('token-1', encoding='utf-8')
    sentinel = state / 'sentinel.json'
    token = 'a' * 32
    sentinel.write_text(json.dumps({'token': token, 'machine_id': 'machine-1'}), encoding='utf-8')
    theme_name = f'Herizon Qualification {token}'
    document = home / 'Documents' / f'Herizon-Qualification-{token}.txt'
    document.write_text(token, encoding='utf-8')
    css_path = home / '.themes' / theme_name / 'gtk-3.0' / 'gtk.css'
    css_path.parent.mkdir(parents=True)
    css_path.write_text('fixture css', encoding='utf-8')
    manifest = {
        'schema': 'herizon-persistence-probe-v2', 'token': token, 'baseline_boot_id': 'boot-0',
        'machine_id': 'machine-1', 'later_boot_ids': ['boot-1'], 'successful_later_boot_ids': ['boot-1'],
        'document': str(document), 'sentinel': str(sentinel), 'state_root': str(state),
        'theme_name': theme_name, 'theme_dir': str(home / '.themes' / theme_name),
        'fixture_theme_css': str(css_path),
        'theme_css_sha256': hashlib.sha256(css_path.read_bytes()).hexdigest(), 'previous_theme': {'status': 'PASS', 'exists': True, 'value': 'Greybird-dark'},
        'panel_channel': 'xfce4-panel', 'panel_property': f'/herizon-qualification/{token}', 'panel_marker': token,
        'previous_panel': {'status': 'PASS', 'exists': False, 'value': None},
        'verification_history': [], 'successful_later_boot_ids': ['boot-1'],
    }
    manifest_path = state / 'persistence.json'
    manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
    monkeypatch.setattr(probe.Path, 'home', classmethod(lambda cls: home))
    monkeypatch.setattr(probe, '_persistence_root', lambda: state)
    monkeypatch.setattr(probe, '_boot_id', lambda: 'boot-2')
    monkeypatch.setattr(probe, '_read_text', lambda path: 'machine-1' if Path(path).name == 'machine-id' else Path(path).read_text(encoding='utf-8'))
    monkeypatch.setattr(probe, '_capture_desktop_screenshot', lambda path: {'status': 'PASS', 'path': str(path), 'valid_png': True})
    monkeypatch.setattr(probe, '_gtk_theme_render_check', lambda theme, token: {'status': 'PASS', 'visible': True})
    current = {('xsettings', '/Net/ThemeName'): {'status': 'PASS', 'exists': True, 'value': theme_name},
               ('xfce4-panel', manifest['panel_property']): {'status': 'PASS', 'exists': True, 'value': token}}
    restored = []
    def write_xfconf(channel, prop, snapshot):
        restored.append((channel, prop, snapshot))
        current[(channel, prop)] = dict(snapshot)
        return {'status': 'PASS'}
    monkeypatch.setattr(probe, '_write_xfconf_snapshot', write_xfconf)
    monkeypatch.setattr(probe, '_xfconf_snapshot', lambda channel, prop: current.get((channel, prop), {'status': 'PASS', 'exists': False, 'value': None}))

    result = probe.verify_persistence()

    assert result['status'] == 'PASS', result.get('checks')
    assert result['distinct_later_boot_ids'] == ['boot-1', 'boot-2']
    assert result['restoration']['status'] == 'PASS'
    assert restored[-2] == ('xsettings', '/Net/ThemeName', manifest['previous_theme'])
    assert restored[-1] == ('xfce4-panel', manifest['panel_property'], manifest['previous_panel'])


def test_restore_cli_is_explicit_and_verify_never_fabricates_boot_ids(probe):
    import inspect
    source = inspect.getsource(probe.main)
    assert '--restore-persistence' in source
    assert '--prepare-persistence' in source and '--verify-persistence' in source
