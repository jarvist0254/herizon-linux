import hashlib
from pathlib import Path
import stat
import sys
from types import SimpleNamespace

import pytest

SOURCE_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(SOURCE_ROOT / 'os_image' / 'installed'))
import desktop_launcher_trust as trust


def fixture_tree(tmp_path, monkeypatch, *, source_modes=None, desktop_mode=None, target_modes=None):
    home = tmp_path / 'home'
    desktop = home / 'Desktop'
    desktop.mkdir(parents=True)
    source_dir = tmp_path / 'system-applications'
    source_dir.mkdir()
    source_bytes = {}
    source_paths = set()
    for name in trust.KNOWN_LAUNCHERS:
        data = f'[Desktop Entry]\nName={name}\nExec=/usr/bin/example\n'.encode()
        source_bytes[name] = data
        source = source_dir / name
        source.write_bytes(data)
        (desktop / name).write_bytes(data)
        source_paths.add(str(source))
    unknown = desktop / 'user-custom.desktop'
    unknown.write_text('[Desktop Entry]\nName=Custom\nExec=custom\n')

    real_lstat = trust.os.lstat
    real_fstat = trust.os.fstat

    def fake_lstat(path):
        observed = real_lstat(path)
        name = Path(path).name
        if str(path) in source_paths:
            mode = (source_modes or {}).get(name, stat.S_IFREG | 0o644)
            return SimpleNamespace(st_mode=mode, st_uid=0, st_size=observed.st_size,
                                   st_dev=observed.st_dev, st_ino=observed.st_ino)
        if Path(path) == desktop and desktop_mode is not None:
            return SimpleNamespace(st_mode=desktop_mode, st_uid=observed.st_uid,
                                   st_size=observed.st_size, st_dev=observed.st_dev,
                                   st_ino=observed.st_ino)
        if Path(path).parent == desktop and target_modes and name in target_modes:
            return SimpleNamespace(st_mode=target_modes[name], st_uid=observed.st_uid,
                                   st_size=observed.st_size, st_dev=observed.st_dev,
                                   st_ino=observed.st_ino)
        return observed

    def fake_fstat(fd):
        observed = real_fstat(fd)
        return SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0,
                               st_size=observed.st_size, st_dev=observed.st_dev,
                               st_ino=observed.st_ino)

    monkeypatch.setattr(trust.os, 'lstat', fake_lstat)
    monkeypatch.setattr(trust.os, 'fstat', fake_fstat)
    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    return home, source_dir, source_bytes, calls, runner, unknown


def test_trusts_only_exact_known_launchers_with_explicit_gio_argv(tmp_path, monkeypatch, capsys):
    home, source_dir, source_bytes, calls, runner, unknown = fixture_tree(tmp_path, monkeypatch)

    result = trust.trust_known_desktop_launchers(home=home, source_directory=source_dir, runner=runner)

    assert result == 0
    assert unknown.exists()
    assert [call[0][4] for call in calls] == [str(home / 'Desktop' / name) for name in trust.KNOWN_LAUNCHERS]
    for (argv, kwargs), name in zip(calls, trust.KNOWN_LAUNCHERS):
        assert argv[:4] == ['gio', 'set', '-t', 'string']
        assert argv[4] == str(home / 'Desktop' / name)
        assert argv[5] == 'metadata::xfce-exe-checksum'
        assert argv[6] == hashlib.sha256(source_bytes[name]).hexdigest()
        assert kwargs.get('shell', False) is False
    assert 'PASS' in capsys.readouterr().out


def test_changed_launcher_is_refused_without_trusting_its_new_digest(tmp_path, monkeypatch, capsys):
    home, source_dir, _, calls, runner, _ = fixture_tree(tmp_path, monkeypatch)
    changed = home / 'Desktop' / 'herizon-install.desktop'
    changed.write_text(changed.read_text() + '# user modification\n')

    result = trust.trust_known_desktop_launchers(home=home, source_directory=source_dir, runner=runner)

    assert result == 1
    assert all(argv[4] != str(changed) for argv, _ in calls)
    assert any(argv[4].endswith('herizon-app-packs.desktop') for argv, _ in calls)
    assert 'REFUSED: herizon-install.desktop' in capsys.readouterr().out


@pytest.mark.parametrize('mode', [stat.S_IFREG | 0o664, stat.S_IFREG | 0o644])
def test_untrusted_source_permissions_or_owner_are_refused(tmp_path, monkeypatch, mode, capsys):
    unowned = mode == (stat.S_IFREG | 0o644)
    source_modes = {'herizon-install.desktop': mode}
    home, source_dir, _, calls, runner, _ = fixture_tree(tmp_path, monkeypatch, source_modes=source_modes)
    if unowned:
        real_lstat = trust.os.lstat

        def unowned_lstat(path):
            observed = real_lstat(path)
            if str(path) == str(source_dir / 'herizon-install.desktop'):
                return SimpleNamespace(st_mode=observed.st_mode, st_uid=1000,
                                       st_size=observed.st_size, st_dev=observed.st_dev,
                                       st_ino=observed.st_ino)
            return observed

        monkeypatch.setattr(trust.os, 'lstat', unowned_lstat)

    result = trust.trust_known_desktop_launchers(home=home, source_directory=source_dir, runner=runner)

    assert result == 1
    assert all(argv[4] != str(home / 'Desktop' / 'herizon-install.desktop') for argv, _ in calls)
    assert 'REFUSED: herizon-install.desktop' in capsys.readouterr().out


def test_symlink_desktop_launcher_is_refused(tmp_path, monkeypatch, capsys):
    mode = stat.S_IFLNK | 0o777
    home, source_dir, _, calls, runner, _ = fixture_tree(
        tmp_path, monkeypatch, target_modes={'herizon-install.desktop': mode})

    result = trust.trust_known_desktop_launchers(home=home, source_directory=source_dir, runner=runner)

    assert result == 1
    assert all(argv[4] != str(home / 'Desktop' / 'herizon-install.desktop') for argv, _ in calls)
    assert 'REFUSED: herizon-install.desktop' in capsys.readouterr().out


def test_desktop_directory_symlink_is_refused(tmp_path, monkeypatch, capsys):
    home, source_dir, _, calls, runner, _ = fixture_tree(
        tmp_path, monkeypatch, desktop_mode=stat.S_IFLNK | 0o777)

    result = trust.trust_known_desktop_launchers(home=home, source_directory=source_dir, runner=runner)

    assert result == 1
    assert calls == []
    assert 'Desktop directory' in capsys.readouterr().out


def test_symlink_system_source_is_refused(tmp_path, monkeypatch, capsys):
    home, source_dir, _, calls, runner, _ = fixture_tree(
        tmp_path, monkeypatch, source_modes={'herizon-install.desktop': stat.S_IFLNK | 0o777})

    result = trust.trust_known_desktop_launchers(home=home, source_directory=source_dir, runner=runner)

    assert result == 1
    assert all(argv[4] != str(home / 'Desktop' / 'herizon-install.desktop') for argv, _ in calls)
    assert 'REFUSED: herizon-install.desktop' in capsys.readouterr().out


def test_source_larger_than_limit_is_refused(tmp_path, monkeypatch, capsys):
    home, source_dir, _, calls, runner, _ = fixture_tree(tmp_path, monkeypatch)
    (source_dir / 'herizon-install.desktop').write_bytes(b'x' * (trust.MAX_FILE_BYTES + 1))

    result = trust.trust_known_desktop_launchers(home=home, source_directory=source_dir, runner=runner)

    assert result == 1
    assert all(argv[4] != str(home / 'Desktop' / 'herizon-install.desktop') for argv, _ in calls)
    assert 'REFUSED: herizon-install.desktop' in capsys.readouterr().out


def test_desktop_launcher_larger_than_limit_is_refused(tmp_path, monkeypatch, capsys):
    home, source_dir, _, calls, runner, _ = fixture_tree(tmp_path, monkeypatch)
    (home / 'Desktop' / 'herizon-install.desktop').write_bytes(b'x' * (trust.MAX_FILE_BYTES + 1))

    result = trust.trust_known_desktop_launchers(home=home, source_directory=source_dir, runner=runner)

    assert result == 1
    assert all(argv[4] != str(home / 'Desktop' / 'herizon-install.desktop') for argv, _ in calls)
    assert 'REFUSED: herizon-install.desktop' in capsys.readouterr().out


def test_desktop_tune_checks_launcher_trust_before_done_marker():
    script = SOURCE_ROOT / 'os_image' / 'installed' / 'desktop_tune.sh'
    text = script.read_text()

    assert text.index('herizon-trust-desktop-launchers') < text.index('[ "${1:-}" = \'--force\' ]')


def test_builder_installs_executable_trust_helper():
    builder = SOURCE_ROOT / 'os_image' / 'build_iso.sh'
    text = builder.read_text()

    assert 'cp /source/os_image/installed/desktop_launcher_trust.py /usr/local/bin/herizon-trust-desktop-launchers' in text
    assert 'chmod 0755 /usr/local/bin/herizon-trust-desktop-launchers' in text
