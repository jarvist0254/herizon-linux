import pytest
from os_image.installed import update_helper
import json
import sys
from types import SimpleNamespace


def policy(origin='https://jarvist0254.github.io/herizon-linux/apt/', extra=''):
    return f'''herizon-runtime:
  Installed: 1.2.0
  Candidate: 1.2.1
  Version table:
     1.2.1 500
        500 {origin} trixie/main amd64 Packages
{extra} *** 1.2.0 100
        100 /var/lib/dpkg/status
'''


def test_candidate_accepts_exact_channel_and_architecture(monkeypatch):
    monkeypatch.setattr(update_helper, 'run', lambda argv: policy() if argv[1] == 'policy' else 'Architecture: all\n')
    assert update_helper.candidate('herizon-runtime') == '1.2.1'


def test_candidate_accepts_real_apt_normalized_channel(monkeypatch):
    monkeypatch.setattr(update_helper, 'run', lambda argv: policy('https://jarvist0254.github.io/herizon-linux/apt') if argv[1] == 'policy' else 'Architecture: all\n')
    assert update_helper.candidate('herizon-runtime') == '1.2.1'


@pytest.mark.parametrize('origin,extra,arch', [
    ('https://jarvist0254.github.io/herizon-linux/apt/evil', '', 'all'),
    ('https://other.example/', '', 'all'),
    ('https://jarvist0254.github.io/herizon-linux/apt/', '        500 https://other.example/ trixie/main amd64 Packages\n', 'all'),
    ('https://jarvist0254.github.io/herizon-linux/apt/', '', 'arm64'),
])
def test_candidate_rejects_other_or_ambiguous_origin_and_architecture(monkeypatch, origin, extra, arch):
    monkeypatch.setattr(update_helper, 'run', lambda argv: policy(origin, extra) if argv[1] == 'policy' else f'Architecture: {arch}\n')
    with pytest.raises(ValueError):
        update_helper.candidate('herizon-runtime')


def run_check(monkeypatch, capsys, installed, candidates, statuses=None, apt_update_failure=False):
    statuses = statuses or {}
    account = SimpleNamespace(pw_uid=1000, pw_name='tester', pw_gid=1000)
    monkeypatch.setitem(sys.modules, 'pwd', SimpleNamespace(getpwuid=lambda uid: account))
    monkeypatch.setitem(sys.modules, 'grp', SimpleNamespace(getgrnam=lambda name: SimpleNamespace(gr_gid=27)))
    monkeypatch.setattr(update_helper.os, 'geteuid', lambda: 0, raising=False)
    monkeypatch.setattr(update_helper.os, 'getgrouplist', lambda name, gid: [27], raising=False)
    monkeypatch.setenv('SUDO_UID', '1000')
    monkeypatch.setattr(sys, 'argv', ['update-helper'])
    monkeypatch.setattr(sys, 'stdin', __import__('io').StringIO('{"operation":"check"}'))

    class FixturePath:
        def __init__(self, value):
            self.value = str(value)

        def read_text(self):
            return json.dumps({'active': True, 'url': 'https://jarvist0254.github.io/herizon-linux/apt/'})

        def is_file(self):
            return True

    monkeypatch.setattr(update_helper, 'Path', FixturePath)

    def command(argv):
        if argv[0] == '/usr/bin/apt-get':
            if apt_update_failure:
                raise RuntimeError('network unavailable')
            return ''
        if argv[0] == '/usr/bin/dpkg-query':
            package = argv[-1]
            version = installed[package]
            if 'Status-Abbrev' in argv[2]:
                return f'{statuses.get(package, "ii ")}\t{version}'
            return version
        if argv[:2] == ['/usr/bin/apt-cache', 'policy']:
            package = argv[-1]
            version = candidates.get(package)
            if version is None:
                return f'{package}:\n  Installed: {installed[package]}\n  Candidate: (none)\n  Version table:\n'
            old = installed[package]
            return f'''{package}:
  Installed: {old}
  Candidate: {version}
  Version table:
     {version} 500
        500 https://jarvist0254.github.io/herizon-linux/apt trixie/main amd64 Packages
     {old} 100
        100 /var/lib/dpkg/status
'''
        if argv[:2] == ['/usr/bin/apt-cache', 'show']:
            package = argv[-1].split('=', 1)[0]
            return f'Package: {package}\nArchitecture: amd64\n'
        raise AssertionError(argv)

    monkeypatch.setattr(update_helper, 'run', command)
    assert update_helper.main() == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize('missing,mismatch', [('herizon-development-tools', False), (None, True)])
def test_check_never_offers_incomplete_or_mixed_signed_candidate_cohort(monkeypatch, capsys, missing, mismatch):
    packages = update_helper.PACKAGES
    installed = {package: '1.2.0~rc1' for package in packages}
    candidates = {package: '1.2.0~rc2' for package in packages}
    if missing:
        candidates[missing] = None
    if mismatch:
        candidates['herizon-system'] = '1.2.0~rc1'

    result = run_check(monkeypatch, capsys, installed, candidates)

    assert result['state'] == 'NOT_READY'
    assert result['available'] is False
    assert result['candidate'] is None
    assert 'cohort' in result['message'].lower()


def test_check_requires_all_installed_packages_to_be_configured_and_same_version(monkeypatch, capsys):
    packages = update_helper.PACKAGES
    installed = {package: '1.2.0~rc2' for package in packages}
    installed['herizon-development-tools'] = '1.2.0~rc1'
    candidates = {package: '1.2.0~rc2' for package in packages}

    result = run_check(monkeypatch, capsys, installed, candidates)

    assert result['state'] == 'RECOVERY_REQUIRED'
    assert result['available'] is False
    assert 'recover' in result['message'].lower()


def test_check_rejects_half_configured_installed_package(monkeypatch, capsys):
    packages = update_helper.PACKAGES
    installed = {package: '1.2.0~rc1' for package in packages}
    candidates = {package: '1.2.0~rc2' for package in packages}

    result = run_check(monkeypatch, capsys, installed, candidates,
                       {'herizon-system': 'iU '})

    assert result['state'] == 'RECOVERY_REQUIRED'
    assert result['available'] is False


def test_check_reports_installed_recovery_before_network_refresh(monkeypatch, capsys):
    packages = update_helper.PACKAGES
    installed = {package: '1.2.0~rc2' for package in packages}
    installed['herizon-runtime'] = '1.2.0~rc1'
    candidates = {package: '1.2.0~rc2' for package in packages}

    result = run_check(monkeypatch, capsys, installed, candidates,
                       apt_update_failure=True)

    assert result['state'] == 'RECOVERY_REQUIRED'
    assert result['available'] is False
