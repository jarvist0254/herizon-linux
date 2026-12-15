import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import stat

import pytest


@pytest.mark.parametrize('state_source', ['xdg', 'home'])
def test_discovers_panel_and_menu_ids_and_sets_typed_properties(tmp_path, state_source):
    source = Path(__file__).parents[1]
    state = tmp_path / 'state.json'
    state.write_text(json.dumps({'/panels/panel-7/size': '26', '/plugins/plugin-42': 'applicationsmenu'}))
    fake = tmp_path / 'query.py'
    fake.write_text('''import json, os, sys
from pathlib import Path
p = Path(os.environ['QUERY_STATE'])
d = json.loads(p.read_text())
a = sys.argv[1:]
if '-l' in a:
    print('\\n'.join(d)); sys.exit(0)
key = a[a.index('-p')+1]
if '-s' in a:
    if key not in d and ('--create' not in a or '-t' not in a): sys.exit(2)
    d[key] = a[a.index('-s')+1]; p.write_text(json.dumps(d)); sys.exit(0)
if key not in d: sys.exit(1)
print(d[key])
''')
    binary = tmp_path / 'bin'
    binary.mkdir()
    executable = binary / 'xfconf-query'
    executable.write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "{fake.as_posix()}" "$@"\n')
    executable.chmod(0o755)
    bash = shutil.which('bash') if os.name != 'nt' else r'C:\Program Files\Git\bin\bash.exe'
    home = tmp_path / 'home'
    home.mkdir(mode=0o700)
    env = dict(os.environ, HOME=home.as_posix(), QUERY_STATE=str(state), MSYS2_ARG_CONV_EXCL='*')
    if state_source == 'xdg':
        env['XDG_STATE_HOME'] = (tmp_path / 'user-state').as_posix()
        state_home = tmp_path / 'user-state'
    else:
        env.pop('XDG_STATE_HOME', None)
        state_home = home / '.local/state'
    result = subprocess.run([bash, '-c', f'umask 002; export PATH="{binary.as_posix()}:$PATH"; bash "$1"', '--', (source / 'os_image/installed/desktop_tune.sh').as_posix()], env=env, capture_output=True, text=True, timeout=15)
    log = state_home / 'herizon/desktop-tune.log'
    assert result.returncode == 0, result.stdout + result.stderr + (log.read_text() if log.exists() else '')
    data = json.loads(state.read_text())
    assert data['/panels/panel-7/size'] == '32'
    assert data['/panels/panel-7/icon-size'] == '24'
    assert data['/plugins/plugin-42/button-icon'] == 'herizon-logo'
    assert data['/plugins/plugin-42/button-title'] == 'Herizon'
    assert not any(key.startswith('/plugin-') for key in data)
    if os.name == 'posix':
        from li.os_assistance_preferences import PreferencesStore
        assert stat.S_IMODE((state_home / 'herizon').stat().st_mode) == 0o700
        assert stat.S_IMODE(log.stat().st_mode) == 0o600
        assert stat.S_IMODE((state_home / 'herizon/desktop-tune-v2.done').stat().st_mode) == 0o600
        # Exercise the consumer that actually failed at first installed login.
        assert PreferencesStore(state_home / 'herizon').load().core_enabled


def test_changed_optional_launcher_does_not_block_panel_tuning(tmp_path):
    source = Path(__file__).parents[1]
    state = tmp_path / 'state.json'
    state.write_text(json.dumps({'/panels/panel-7/size': '26', '/plugins/plugin-42': 'applicationsmenu'}))
    fake = tmp_path / 'query.py'
    fake.write_text('''import json, os, sys
from pathlib import Path
p = Path(os.environ['QUERY_STATE'])
d = json.loads(p.read_text())
a = sys.argv[1:]
if '-l' in a:
    print('\\n'.join(d)); sys.exit(0)
key = a[a.index('-p')+1]
if '-s' in a:
    if key not in d and ('--create' not in a or '-t' not in a): sys.exit(2)
    d[key] = a[a.index('-s')+1]; p.write_text(json.dumps(d)); sys.exit(0)
if key not in d: sys.exit(1)
print(d[key])
''')
    binary = tmp_path / 'bin'
    binary.mkdir()
    query = binary / 'xfconf-query'
    query.write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "{fake.as_posix()}" "$@"\n')
    query.chmod(0o755)
    trust = binary / 'python3'
    trust.write_text("#!/bin/sh\necho 'REFUSED: herizon-app-packs.desktop was modified'\nexit 1\n")
    trust.chmod(0o755)
    bash = shutil.which('bash') if os.name != 'nt' else r'C:\Program Files\Git\bin\bash.exe'
    env = dict(os.environ, QUERY_STATE=str(state), XDG_STATE_HOME=(tmp_path / 'user-state').as_posix(), MSYS2_ARG_CONV_EXCL='*')
    result = subprocess.run([bash, '-c', f'export PATH="{binary.as_posix()}:$PATH"; bash "$1"', '--', (source / 'os_image/installed/desktop_tune.sh').as_posix()], env=env, capture_output=True, text=True, timeout=15)

    log = tmp_path / 'user-state/herizon/desktop-tune.log'
    assert result.returncode == 0, result.stdout + result.stderr + (log.read_text() if log.exists() else '')
    assert 'REFUSED: herizon-app-packs.desktop was modified' in log.read_text()
    assert 'WARN: a launcher was refused; continuing independent panel configuration' in log.read_text()
    assert (tmp_path / 'user-state/herizon/desktop-tune-v2.done').is_file()
    data = json.loads(state.read_text())
    assert data['/panels/panel-7/size'] == '32'
