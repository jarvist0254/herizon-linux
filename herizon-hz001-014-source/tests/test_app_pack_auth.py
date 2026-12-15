from types import SimpleNamespace
from pathlib import Path
import pytest


@pytest.fixture(autouse=True)
def current_catalog(monkeypatch):
    from li import app_pack_ui
    from li.app_packs import load_catalog
    catalog = load_catalog(Path(__file__).parents[1] / 'os_image' / 'app_catalog.json')
    # Authentication tests use the source catalog rather than an older catalog
    # installed in the reusable disposable builder.
    monkeypatch.setattr(app_pack_ui, 'load_catalog', lambda *_: catalog)


@pytest.mark.parametrize('authorized,executable', [(True, '/usr/bin/sudo'), (False, '/usr/bin/pkexec')])
def test_selected_pack_uses_local_account_authentication(authorized, executable):
    from li.app_pack_ui import request_pack
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0 if len(calls) > 1 or authorized else 1)
    assert request_pack('cybersecurity', runner=runner).returncode == 0
    assert calls[-1][0] == executable
    assert calls[-1][-1] == 'cybersecurity'
    assert '/usr/local/bin/herizon-app-pack' in calls[-1]


def test_locked_passwordless_sudo_user_uses_noninteractive_command_probe():
    from li.app_pack_ui import request_pack
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        if argv == ['/usr/bin/sudo', '-n', '-v']:
            return SimpleNamespace(returncode=1)
        if argv == ['/usr/bin/sudo', '-n', '--', '/bin/true']:
            return SimpleNamespace(returncode=0)
        if argv[0] == '/usr/bin/pkexec':
            return SimpleNamespace(returncode=126)
        return SimpleNamespace(returncode=0)

    assert request_pack('cybersecurity', runner=runner).returncode == 0
    assert calls == [
        ['/usr/bin/sudo', '-n', '--', '/bin/true'],
        ['/usr/bin/sudo', '-n', '--', '/usr/local/bin/herizon-app-pack', 'cybersecurity'],
    ]


def _pkexec_result(exit_code):
    from li.app_pack_ui import request_pack

    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=1 if argv[-1] == '/bin/true' else exit_code)

    result = request_pack('office', runner=runner)
    assert calls == [
        ['/usr/bin/sudo', '-n', '--', '/bin/true'],
        ['/usr/bin/pkexec', '/usr/local/bin/herizon-app-pack', 'office'],
    ]
    return result


def test_dismissed_pkexec_authentication_has_cancelled_status_without_failure_log():
    from li.app_pack_ui import PackRequestResult, pack_status_text

    result = _pkexec_result(126)

    assert result == PackRequestResult(returncode=126, authentication_cancelled=True)
    assert pack_status_text(result, 'office') == 'Authentication cancelled. No package changes were made.'


def test_genuine_pkexec_install_failure_still_points_to_pack_log():
    from li.app_pack_ui import PackRequestResult, pack_status_text

    result = _pkexec_result(1)

    assert result == PackRequestResult(returncode=1, authentication_cancelled=False)
    assert pack_status_text(result, 'office') == (
        'Installation failed. Read /var/log/herizon/app-packs/office.log for details. '
        'Offline caches can become stale after online updates.'
    )


def test_sudo_helper_exit_126_is_not_misclassified_as_authentication_cancellation():
    from li.app_pack_ui import PackRequestResult, pack_status_text, request_pack

    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0 if argv[-1] == '/bin/true' else 126)

    result = request_pack('office', runner=runner)

    assert calls[-1] == ['/usr/bin/sudo', '-n', '--', '/usr/local/bin/herizon-app-pack', 'office']
    assert result == PackRequestResult(returncode=126, authentication_cancelled=False)
    assert 'Installation failed.' in pack_status_text(result, 'office')
