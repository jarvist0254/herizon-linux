import json
import pytest


def validate(request, caller='owner'):
    from li.onboarding_policy import validate_account_request
    return validate_account_request(request, caller)


def request(**changes):
    data = dict(username='owner', require_password=True, password='example-passphrase', confirmation='example-passphrase')
    data.update(changes)
    return data


@pytest.mark.parametrize('changes', [dict(username='root'), dict(username='other'), dict(username='owner\nroot'), dict(require_password='false'), dict(password=''), dict(confirmation='different'), dict(password='bad\nvalue', confirmation='bad\nvalue'), dict(extra='shell'), dict(require_password=False)])
def test_invalid_or_unauthorized_setup_is_refused(changes):
    with pytest.raises(ValueError):
        validate(request(**changes))


def test_password_free_policy_requires_acknowledgement():
    result = validate(dict(username='owner', require_password=False, acknowledge_local_admin=True))
    assert result['require_password'] is False
    assert result['username'] == 'owner'


def target(tmp_path):
    root = tmp_path / 'root'
    (root / 'etc/herizon').mkdir(parents=True)
    (root / 'etc/herizon/installed').write_text('installed')
    (root / 'etc/sudoers.d').mkdir()
    (root / 'etc/shadow').write_text('root:!:20000:0:99999:7:::\nowner:$6$fixture-original:20001:0:99999:7:::\n')
    return root


def test_password_is_stdin_only_and_not_saved(tmp_path):
    from li.onboarding_policy import apply_account_request
    root = target(tmp_path)
    commands = []
    def run(argv, **kwargs):
        commands.append((argv, kwargs.get('input', '')))
    apply_account_request(validate(request()), root=root, runner=run)
    assert ('/usr/sbin/chpasswd',) in [tuple(argv) for argv, _ in commands]
    assert any(stdin == 'owner:example-passphrase\n' for _, stdin in commands)
    assert all('example-passphrase' not in ' '.join(argv) for argv, _ in commands)
    marker = json.loads((root / 'var/lib/herizon/onboarding.json').read_text())
    assert marker == {'schema': 'herizon-setup-v1', 'username': 'owner', 'require_password': True, 'complete': True}
    assert 'example-passphrase' not in ''.join(p.read_text() for p in root.rglob('*') if p.is_file())


def test_failed_account_change_does_not_complete_setup(tmp_path):
    from li.onboarding_policy import apply_account_request
    root = target(tmp_path)
    def fail(argv, **kwargs):
        raise RuntimeError('sensitive subprocess detail')
    with pytest.raises(RuntimeError, match='Account setup failed'):
        apply_account_request(validate(request()), root=root, runner=fail)
    assert not (root / 'var/lib/herizon/onboarding.json').exists()


def test_password_free_locks_password_and_enables_local_autologin(tmp_path):
    from li.onboarding_policy import apply_account_request
    root = target(tmp_path)
    commands = []
    apply_account_request(validate(dict(username='owner', require_password=False, acknowledge_local_admin=True)), root=root, runner=lambda argv, **kw: commands.append(argv))
    assert ['/usr/bin/passwd', '-l', 'owner'] in commands
    assert (root / 'etc/sudoers.d/herizon-login').read_text() == 'owner ALL=(ALL:ALL) NOPASSWD: ALL\n'
    assert 'autologin-user=owner' in (root / 'etc/lightdm/lightdm.conf.d/99-herizon-login.conf').read_text()


def test_failed_reconfiguration_leaves_setup_pending(tmp_path):
    from li.onboarding_policy import apply_account_request, setup_completed
    root = target(tmp_path)
    apply_account_request(validate(request()), root=root, runner=lambda *args, **kwargs: None)
    marker = root / 'var/lib/herizon/onboarding.json'
    assert setup_completed(marker, 'owner')
    with pytest.raises(RuntimeError):
        apply_account_request(validate(request()), root=root, runner=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('failed')))
    assert not setup_completed(marker, 'owner')


@pytest.mark.parametrize('changes', [dict(require_password=False), dict(confirmation='wrong')])
def test_effect_boundary_does_not_invent_acknowledgement_or_confirmation(tmp_path, changes):
    from li.onboarding_policy import apply_account_request
    commands = []
    with pytest.raises(ValueError):
        apply_account_request(request(**changes), root=target(tmp_path), runner=lambda *args, **kwargs: commands.append(args))
    assert commands == []


@pytest.mark.parametrize('data', [[], None, True, 'complete'])
def test_nonobject_completion_is_pending(tmp_path, data):
    from li.onboarding_policy import setup_completed
    marker = tmp_path / 'marker.json'
    marker.write_text(json.dumps(data))
    assert not setup_completed(marker, 'owner')


@pytest.mark.parametrize('password_required', [True, False])
def test_marker_failure_restores_prior_account_password_and_login_policy(tmp_path, monkeypatch, password_required):
    from li import onboarding_policy as policy
    root = target(tmp_path)
    shadow = root / 'etc/shadow'
    original = shadow.read_text()
    commands = []
    def run(argv, **kwargs):
        commands.append((argv, kwargs.get('input', '')))
        if argv == ['/usr/bin/passwd', '-l', 'owner']:
            shadow.write_text(original.replace('owner:$6$', 'owner:!$6$'))
        elif argv[0] == '/usr/sbin/chpasswd':
            record = kwargs['input'].strip().split(':', 1)
            password_hash = record[1] if '--encrypted' in argv else '$6$fixture-new'
            current = shadow.read_text().splitlines()
            shadow.write_text('\n'.join(':'.join([fields[0], password_hash, fields[2], *fields[3:]]) if fields[0] == 'owner' else line
                                         for line in current for fields in [line.split(':')]) + '\n')
    real_atomic = policy._atomic
    def fail_marker(path, text, mode=0o644):
        if path == root / 'var/lib/herizon/onboarding.json':
            raise OSError('fixture marker commit failed')
        result = real_atomic(path, text, mode)
        # Windows read-only files cannot be unlinked; emulate Linux root's
        # directory-based unlink permission in this filesystem fixture.
        import os
        if os.name == 'nt':
            path.chmod(0o644)
        return result
    monkeypatch.setattr(policy, '_atomic', fail_marker)
    payload = request() if password_required else dict(username='owner', require_password=False, acknowledge_local_admin=True)
    with pytest.raises(RuntimeError, match='Account setup failed'):
        policy.apply_account_request(payload, root=root, runner=run)
    assert shadow.read_text() == original
    assert not (root / 'etc/sudoers.d/herizon-login').exists()
    assert not (root / 'etc/lightdm/lightdm.conf.d/99-herizon-login.conf').exists()
    assert not policy.setup_completed(root / 'var/lib/herizon/onboarding.json', 'owner')
    assert any(argv == ['/usr/sbin/chpasswd', '--encrypted'] and stdin == 'owner:$6$fixture-original\n' for argv, stdin in commands)
    assert all('$6$fixture-original' not in ' '.join(argv) for argv, stdin in commands)
