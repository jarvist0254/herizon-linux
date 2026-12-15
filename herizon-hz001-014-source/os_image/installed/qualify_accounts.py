#!/usr/bin/env python3
"""Run real account-policy checks in a disposable Linux container only.

The source tree is mounted read-only. The script changes account databases and
login policy only in its disposable container; its sole writable bind mount is
the explicit receipt directory at /probe/out.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pty
import secrets
import select
import signal
import subprocess
import sys
import time


OUT = Path('/probe/out')
SOURCE = Path('/probe/li/onboarding_policy.py')
TESTER = 'tester'
CHALLENGER = 'challenger'
ROOT = Path('/')
SUDO_POLICY = Path('/etc/sudoers.d/herizon-login')
LOGIN_POLICY = Path('/etc/lightdm/lightdm.conf.d/99-herizon-login.conf')
MARKER = Path('/var/lib/herizon/onboarding.json')
EVENTS: list[dict] = []
CHECKS: list[dict] = []


class QualificationError(RuntimeError):
    pass


def record_check(name: str, passed: bool, detail: str, **evidence) -> None:
    CHECKS.append({
        'name': name,
        'status': 'PASS' if passed else 'FAIL',
        'detail': detail,
        **evidence,
    })


def _event(binary: str, result: subprocess.CompletedProcess | None = None,
           *, exit_code: int | None = None, error: str | None = None) -> None:
    EVENTS.append({
        'binary': binary,
        'exit_code': result.returncode if result is not None else exit_code,
        'timed_out': bool(result and result.returncode is None),
        'error_type': error,
    })


def run(argv: list[str], *, input_text: str | None = None,
        timeout: int = 30, check: bool = True) -> subprocess.CompletedProcess:
    """Run a command without retaining or emitting its arguments or output."""
    binary = Path(argv[0]).name
    try:
        result = subprocess.run(
            argv, input=input_text, capture_output=True, text=True,
            timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        _event(binary, exit_code=None, error='TimeoutExpired')
        raise QualificationError(f'{binary} timed out') from None
    except OSError as exc:
        _event(binary, exit_code=None, error=type(exc).__name__)
        raise QualificationError(f'{binary} could not start') from None
    _event(binary, result)
    if check and result.returncode != 0:
        raise QualificationError(f'{binary} exited with status {result.returncode}')
    return result


def policy_runner(argv: list[str], **kwargs):
    """Runner passed into production policy; capture only safe process metadata."""
    binary = Path(argv[0]).name
    try:
        result = subprocess.run(argv, **kwargs)
    except subprocess.CalledProcessError as exc:
        _event(binary, exit_code=exc.returncode, error='CalledProcessError')
        raise
    except subprocess.TimeoutExpired:
        _event(binary, exit_code=None, error='TimeoutExpired')
        raise
    except OSError as exc:
        _event(binary, exit_code=None, error=type(exc).__name__)
        raise
    _event(binary, result)
    return result


def _account_absent(name: str) -> bool:
    return subprocess.run(
        ['/usr/bin/getent', 'passwd', name], capture_output=True, text=True,
        timeout=10, check=False,
    ).returncode != 0


def _shadow_state(name: str) -> tuple[str, str]:
    rows = [line.split(':') for line in Path('/etc/shadow').read_text().splitlines()
            if line.split(':', 1)[0] == name]
    if len(rows) != 1 or len(rows[0]) != 9:
        raise QualificationError(f'unexpected shadow record count for {name}')
    return rows[0][1], rows[0][2]


def _password_status(name: str) -> tuple[int, str | None]:
    result = run(['/usr/bin/passwd', '-S', name], check=False)
    fields = result.stdout.split()
    state = fields[1] if len(fields) >= 2 and fields[0] == name else None
    return result.returncode, state


def _user_run(user: str, command: list[str], *, input_text: str | None = None):
    return run(['/usr/sbin/runuser', '-u', user, '--', *command],
               input_text=input_text, check=False)


def _sudo_password_attempt(password: str) -> dict:
    result = _user_run(
        TESTER,
        ['/usr/bin/sudo', '-k', '-S', '-p', '', '--', '/usr/bin/id', '-u'],
        input_text=password + '\n',
    )
    return {
        'exit_code': result.returncode,
        'root_identity_observed': result.stdout.strip() == '0',
        'stderr_nonempty': bool(result.stderr),
    }


def _sudo_noninteractive_attempt() -> dict:
    result = _user_run(
        TESTER,
        ['/usr/bin/sudo', '-k', '-n', '--', '/usr/bin/id', '-u'],
    )
    return {
        'exit_code': result.returncode,
        'root_identity_observed': result.stdout.strip() == '0',
        'stderr_nonempty': bool(result.stderr),
    }


def _su_pam_attempt(password: str) -> dict:
    """Attempt tester authentication through su/PAM as the separate challenger."""
    pid, master = pty.fork()
    if pid == 0:
        try:
            os.execv('/usr/sbin/runuser', [
                '/usr/sbin/runuser', '-u', CHALLENGER, '--',
                '/usr/bin/su', '-', TESTER, '-c', '/usr/bin/id -u',
            ])
        except BaseException:
            os._exit(127)

    started = time.monotonic()
    prompt_tail = ''
    sent_password = False
    timed_out = False
    status = None
    try:
        while time.monotonic() - started < 15:
            waited, raw_status = os.waitpid(pid, os.WNOHANG)
            if waited:
                status = os.waitstatus_to_exitcode(raw_status)
                break
            ready, _, _ = select.select([master], [], [], 0.2)
            if ready:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    chunk = b''
                prompt_tail = (prompt_tail + chunk.decode('utf-8', errors='ignore'))[-128:]
                if not sent_password and 'password:' in prompt_tail.lower():
                    os.write(master, password.encode('utf-8') + b'\n')
                    sent_password = True
        else:
            timed_out = True
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _, raw_status = os.waitpid(pid, 0)
            status = os.waitstatus_to_exitcode(raw_status)
    finally:
        os.close(master)
    _event('runuser', exit_code=status,
           error='Timeout' if timed_out else None)
    return {
        'exit_code': status,
        'password_prompt_observed': sent_password,
        'timed_out': timed_out,
    }


def _new_password() -> str:
    # URL-safe output excludes ':' and line separators required by chpasswd input.
    return secrets.token_urlsafe(24)


def _set_password(name: str, password: str) -> None:
    run(['/usr/sbin/chpasswd'], input_text=f'{name}:{password}\n')
    previous_day = (dt.date.today() - dt.date(1970, 1, 1) - dt.timedelta(days=2)).days
    run(['/usr/bin/chage', '--lastday', str(previous_day), name])


def _seed_config(suffix: str) -> tuple[str, str]:
    SUDO_POLICY.parent.mkdir(parents=True, exist_ok=True)
    LOGIN_POLICY.parent.mkdir(parents=True, exist_ok=True)
    sudo_text = f'# prior sudo policy {suffix}\n'
    login_text = f'# prior LightDM policy {suffix}\n[Seat:*]\nautologin-user=\n'
    SUDO_POLICY.write_text(sudo_text, encoding='utf-8')
    SUDO_POLICY.chmod(0o440)
    LOGIN_POLICY.write_text(login_text, encoding='utf-8')
    LOGIN_POLICY.chmod(0o644)
    MARKER.unlink(missing_ok=True)
    return sudo_text, login_text


def _apply(payload: dict, *, fail_marker: bool = False,
           fail_compensation: bool = False) -> tuple[str | None, bool]:
    module = _load_policy()
    original_atomic = module._atomic
    marker_failure_seen = False

    def injected_atomic(path, text, mode=0o644):
        nonlocal marker_failure_seen
        if fail_marker and Path(path) == MARKER:
            marker_failure_seen = True
            raise OSError('qualification marker commit failure')
        return original_atomic(path, text, mode)

    def injected_runner(argv, **kwargs):
        if (fail_compensation and Path(argv[0]).name == 'chpasswd'
                and '--encrypted' in argv):
            _event('chpasswd', exit_code=97, error='InjectedCompensationFailure')
            raise RuntimeError('injected compensation failure')
        return policy_runner(argv, **kwargs)

    module._atomic = injected_atomic
    try:
        try:
            module.apply_account_request(payload, root=ROOT, runner=injected_runner)
            return None, marker_failure_seen
        except Exception as exc:
            # Exception text from policy is fixed and must never include credentials.
            return str(exc), marker_failure_seen
    finally:
        module._atomic = original_atomic


def _load_policy():
    spec = importlib.util.spec_from_file_location('li.onboarding_policy', SOURCE)
    if spec is None or spec.loader is None:
        raise QualificationError('cannot load mounted onboarding policy source')
    module = importlib.util.module_from_spec(spec)
    sys.modules['li.onboarding_policy'] = module
    spec.loader.exec_module(module)
    return module


def _prepare_fixture() -> None:
    required = [
        '/usr/sbin/useradd', '/usr/sbin/chpasswd', '/usr/bin/passwd',
        '/usr/bin/chage', '/usr/sbin/visudo', '/usr/bin/sudo',
        '/usr/sbin/runuser', '/usr/bin/su', '/usr/bin/getent',
    ]
    missing = [path for path in required if not Path(path).is_file()]
    if missing:
        raise QualificationError('missing required fixture commands: ' + ', '.join(missing))
    if not SOURCE.is_file():
        raise QualificationError('read-only onboarding source mount is missing')
    for user in (TESTER, CHALLENGER):
        if not _account_absent(user):
            raise QualificationError(f'fixture account already exists: {user}')
    Path('/etc/herizon').mkdir(parents=True, exist_ok=True)
    Path('/etc/herizon/installed').write_text('disposable account-policy fixture\n', encoding='utf-8')
    Path('/var/lib/herizon').mkdir(parents=True, exist_ok=True)
    run(['/usr/sbin/groupadd', '-f', 'sudo'])
    run(['/usr/sbin/useradd', '-m', '-s', '/bin/bash', '-G', 'sudo', TESTER])
    run(['/usr/sbin/useradd', '-m', '-s', '/bin/bash', CHALLENGER])
    tester_password = _new_password()
    challenger_password = _new_password()
    _set_password(TESTER, tester_password)
    _set_password(CHALLENGER, challenger_password)
    # Keep plaintext only in the current process memory; callers do not persist it.
    global _TESTER_BASELINE_PASSWORD
    _TESTER_BASELINE_PASSWORD = tester_password


_TESTER_BASELINE_PASSWORD = ''


def _check_root_locked(label: str) -> None:
    code, state = _password_status('root')
    record_check(label, code == 0 and state == 'L',
                 'actual passwd -S reports the root password locked',
                 passwd_status_exit_code=code, root_password_state=state)


def _run_successful_password_mode() -> None:
    password = _new_password()
    original_sudo = '# previous password-required policy\n'
    original_login = '# previous login policy\n[Seat:*]\nautologin-user=\n'
    SUDO_POLICY.parent.mkdir(parents=True, exist_ok=True)
    SUDO_POLICY.write_text(original_sudo, encoding='utf-8')
    SUDO_POLICY.chmod(0o440)
    LOGIN_POLICY.parent.mkdir(parents=True, exist_ok=True)
    LOGIN_POLICY.write_text(original_login, encoding='utf-8')
    LOGIN_POLICY.chmod(0o644)
    MARKER.unlink(missing_ok=True)
    before_events = len(EVENTS)
    module = _load_policy()
    request = module.validate_account_request({
        'username': TESTER, 'require_password': True,
        'password': password, 'confirmation': password,
    }, TESTER)
    result = module.apply_account_request(request, root=ROOT, runner=policy_runner)
    change_events = EVENTS[before_events:]
    code, tester_state = _password_status(TESTER)
    root_locked = _password_status('root')[1] == 'L'
    no_sudo_file = not SUDO_POLICY.exists()
    no_autologin = LOGIN_POLICY.is_file() and 'autologin-user=\n' in LOGIN_POLICY.read_text(encoding='utf-8')
    marker_ok = module.setup_completed(MARKER, TESTER)
    record_check('password_mode_real_chpasswd',
                 any(event['binary'] == 'chpasswd' and event['exit_code'] == 0 for event in change_events)
                 and code == 0 and tester_state == 'P',
                 'policy changed the real tester password with chpasswd',
                 passwd_status_exit_code=code, tester_password_state=tester_state,
                 chpasswd_event_count=sum(event['binary'] == 'chpasswd' for event in change_events))
    record_check('password_mode_root_locked_no_nopasswd_autologin',
                 root_locked and no_sudo_file and no_autologin,
                 'root is locked, Herizon NOPASSWD rule is absent, and LightDM autologin is empty',
                 root_password_state='L' if root_locked else _password_status('root')[1],
                 herizon_sudo_policy_present=SUDO_POLICY.exists(),
                 lightdm_autologin_empty=no_autologin)
    record_check('password_mode_completion_marker',
                 result.get('complete') is True and marker_ok,
                 'successful policy writes the actual completion marker',
                 marker_complete=marker_ok)
    correct = _sudo_password_attempt(password)
    incorrect = _sudo_password_attempt(_new_password())
    record_check('password_mode_sudo_password_positive_negative',
                 correct['exit_code'] == 0 and correct['root_identity_observed']
                 and incorrect['exit_code'] != 0,
                 'actual sudo accepts tester password and rejects a distinct incorrect password',
                 correct_password_exit_code=correct['exit_code'],
                 correct_password_root_identity=correct['root_identity_observed'],
                 incorrect_password_exit_code=incorrect['exit_code'])
    noninteractive = _sudo_noninteractive_attempt()
    record_check('password_mode_sudo_requires_authentication',
                 noninteractive['exit_code'] != 0,
                 'actual sudo -n refuses without a password in password-required mode',
                 sudo_noninteractive_exit_code=noninteractive['exit_code'])
    _check_root_locked('password_mode_root_locked')


def _run_marker_restore_case(require_password: bool) -> None:
    _set_password(TESTER, _TESTER_BASELINE_PASSWORD)
    sudo_text, login_text = _seed_config('before-marker-failure')
    before_hash, before_age = _shadow_state(TESTER)
    before_events = len(EVENTS)
    module = _load_policy()
    if require_password:
        new_password = _new_password()
        payload = {
            'username': TESTER, 'require_password': True,
            'password': new_password, 'confirmation': new_password,
        }
        mode = 'password'
    else:
        payload = {
            'username': TESTER, 'require_password': False,
            'acknowledge_local_admin': True,
        }
        mode = 'no_password'
    error, marker_failure_seen = _apply(payload, fail_marker=True)
    after_hash, after_age = _shadow_state(TESTER)
    events = EVENTS[before_events:]
    account_change_seen = (
        any(event['binary'] == 'chpasswd' and event['exit_code'] == 0 for event in events)
        if require_password else
        sum(event['binary'] == 'passwd' and event['exit_code'] == 0 for event in events) >= 2
    )
    configs_restored = (
        SUDO_POLICY.is_file() and SUDO_POLICY.read_text(encoding='utf-8') == sudo_text
        and LOGIN_POLICY.is_file() and LOGIN_POLICY.read_text(encoding='utf-8') == login_text
    )
    restored = before_hash == after_hash and before_age == after_age
    marker_pending = not MARKER.exists() and not module.setup_completed(MARKER, TESTER)
    record_check(f'{mode}_marker_failure_injected_after_real_change',
                 marker_failure_seen and account_change_seen,
                 'completion marker failure was injected after the actual account command succeeded',
                 account_change_command_observed=account_change_seen,
                 marker_failure_observed=marker_failure_seen)
    record_check(f'{mode}_marker_failure_restores_shadow_and_policy',
                 error is not None and restored and configs_restored and marker_pending,
                 'marker failure restores the original shadow hash/last-change and both prior config files without completing setup',
                 shadow_restored=restored, prior_configs_restored=configs_restored,
                 completion_marker_pending=marker_pending,
                 failure_reported=error is not None)


def _run_compensation_failure_case() -> None:
    _set_password(TESTER, _TESTER_BASELINE_PASSWORD)
    _seed_config('before-compensation-failure')
    before_events = len(EVENTS)
    module = _load_policy()
    payload = {
        'username': TESTER, 'require_password': False,
        'acknowledge_local_admin': True,
    }
    error, marker_failure_seen = _apply(
        payload, fail_marker=True, fail_compensation=True,
    )
    events = EVENTS[before_events:]
    actual_locked = _password_status(TESTER)[1] == 'L'
    rule_present = SUDO_POLICY.is_file() and f'{TESTER} ALL=(ALL:ALL) NOPASSWD: ALL\n' == SUDO_POLICY.read_text(encoding='utf-8')
    login_present = LOGIN_POLICY.is_file() and f'autologin-user={TESTER}' in LOGIN_POLICY.read_text(encoding='utf-8')
    retry_access = _sudo_noninteractive_attempt()
    marker_pending = not MARKER.exists() and not module.setup_completed(MARKER, TESTER)
    injected_failure = any(event['error_type'] == 'InjectedCompensationFailure' for event in events)
    passed = (
        error is not None and marker_failure_seen and injected_failure and actual_locked
        and rule_present and login_present and retry_access['exit_code'] == 0
        and retry_access['root_identity_observed'] and marker_pending
    )
    record_check('no_password_compensation_failure_keeps_retry_access', passed,
                 'failed shadow compensation leaves actual local NOPASSWD and autologin retry paths while setup marker remains pending',
                 marker_failure_observed=marker_failure_seen,
                 compensation_failure_injected=injected_failure,
                 tester_password_state='L' if actual_locked else _password_status(TESTER)[1],
                 local_nopasswd_rule_present=rule_present,
                 lightdm_autologin_present=login_present,
                 retry_sudo_exit_code=retry_access['exit_code'],
                 retry_sudo_root_identity=retry_access['root_identity_observed'],
                 completion_marker_pending=marker_pending,
                 recovery_error_reported=error is not None)


def _run_password_free_success() -> None:
    _set_password(TESTER, _TESTER_BASELINE_PASSWORD)
    MARKER.unlink(missing_ok=True)
    module = _load_policy()
    payload = {
        'username': TESTER, 'require_password': False,
        'acknowledge_local_admin': True,
    }
    before_events = len(EVENTS)
    result = module.apply_account_request(payload, root=ROOT, runner=policy_runner)
    events = EVENTS[before_events:]
    state_code, tester_state = _password_status(TESTER)
    locked = state_code == 0 and tester_state == 'L'
    root_locked = _password_status('root')[1] == 'L'
    rule_present = SUDO_POLICY.is_file() and f'{TESTER} ALL=(ALL:ALL) NOPASSWD: ALL\n' == SUDO_POLICY.read_text(encoding='utf-8')
    autologin_present = LOGIN_POLICY.is_file() and f'autologin-user={TESTER}' in LOGIN_POLICY.read_text(encoding='utf-8')
    sudo = _sudo_noninteractive_attempt()
    record_check('no_password_mode_real_passwd_lock_and_access',
                 any(event['binary'] == 'passwd' and event['exit_code'] == 0 for event in events)
                 and locked and root_locked and rule_present and autologin_present
                 and sudo['exit_code'] == 0 and sudo['root_identity_observed'],
                 'actual passwd -l locks tester; root is locked; local NOPASSWD sudo and LightDM autologin are configured and sudo -n reaches uid 0',
                 tester_password_state=tester_state,
                 root_password_state='L' if root_locked else _password_status('root')[1],
                 local_nopasswd_rule_present=rule_present,
                 lightdm_autologin_present=autologin_present,
                 sudo_noninteractive_exit_code=sudo['exit_code'],
                 sudo_root_identity=sudo['root_identity_observed'],
                 passwd_command_observed=any(event['binary'] == 'passwd' and event['exit_code'] == 0 for event in events))
    record_check('no_password_mode_completion_marker',
                 result.get('complete') is True and module.setup_completed(MARKER, TESTER),
                 'successful no-password policy writes actual completion marker',
                 marker_complete=module.setup_completed(MARKER, TESTER))
    pam = _su_pam_attempt(_TESTER_BASELINE_PASSWORD)
    record_check('locked_account_pam_password_negative',
                 locked and pam['exit_code'] not in (None, 0) and not pam['timed_out'],
                 'separate challenger attempted tester authentication through su/PAM using tester prior valid password; locked account was denied',
                 tester_password_state=tester_state,
                 pam_attempt_exit_code=pam['exit_code'],
                 pam_password_prompt_observed=pam['password_prompt_observed'],
                 pam_attempt_timed_out=pam['timed_out'])


def _version(binary: str, argv: list[str]) -> dict:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
        _event(binary, result)
        first_line = (result.stdout or result.stderr).splitlines()
        return {
            'exit_code': result.returncode,
            'version_line': first_line[0][:240] if first_line else '',
        }
    except Exception as exc:
        _event(binary, exit_code=None, error=type(exc).__name__)
        return {'exit_code': None, 'version_line': '', 'error_type': type(exc).__name__}


def _package_version(package: str) -> dict:
    result = run([
        '/usr/bin/dpkg-query', '-W',
        '-f=${binary:Package}\t${Version}\t${db:Status-Abbrev}', package,
    ], check=False)
    fields = result.stdout.rstrip('\n').split('\t')
    valid = (result.returncode == 0 and len(fields) == 3
             and fields[0].split(':', 1)[0] == package
             and fields[2][:2] == 'ii')
    return {
        'exit_code': result.returncode,
        'package': package,
        'version': fields[1] if valid else None,
        'dpkg_status': fields[2] if valid else None,
    }


def _mount_options(mountpoint: str) -> set[str]:
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        left, separator, _ = line.partition(' - ')
        fields = left.split()
        if separator and len(fields) >= 6 and fields[4] == mountpoint:
            return set(fields[5].split(','))
    return set()


def main() -> int:
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    receipt = {
        'schema': 'herizon-account-policy-qualification-v1',
        'started_at': started,
        'fixture_scope': 'disposable Linux container only; source mounted read-only',
        'production_edit': False,
        'secrets_recorded': False,
        'password_or_shadow_hash_recorded': False,
        'installed_lightdm_login_acceptance': 'NOT_CHECKED',
        'installed_vm_or_ssh_acceptance': 'NOT_CHECKED',
        'checks': CHECKS,
        'process_events': EVENTS,
    }
    try:
        OUT.mkdir(parents=True, exist_ok=True)
        if not os.geteuid() == 0:
            raise QualificationError('fixture must run as root inside its disposable container')
        container_name = os.environ.get('HERIZON_ACCOUNT_QUAL_NAME', '')
        image_tag = os.environ.get('HERIZON_ACCOUNT_QUAL_IMAGE', '')
        if (not Path('/.dockerenv').is_file()
                or container_name != 'herizon-account-qual-20261006-run2'
                or image_tag != 'herizon-installed-builder:20261006-r16'):
            raise QualificationError('refusing to run outside the exact named disposable qualification container')
        if not OUT.is_dir() or OUT.resolve() != Path('/probe/out').resolve():
            raise QualificationError('receipt output must be the dedicated /probe/out mount')
        source_mount = _mount_options('/probe/li')
        output_mount = _mount_options('/probe/out')
        script_mount = _mount_options('/probe/qualify_accounts.py')
        if 'ro' not in source_mount or 'rw' not in output_mount or 'ro' not in script_mount:
            raise QualificationError('source/script must be read-only and receipt directory must be the sole writable bind mount')
        receipt['container_image'] = image_tag
        receipt['container_image_id'] = os.environ.get('HERIZON_ACCOUNT_QUAL_IMAGE_ID', 'NOT_PROVIDED')
        receipt['container_name'] = container_name
        receipt['container_os_release'] = {
            line.split('=', 1)[0]: line.split('=', 1)[1].strip().strip('"')
            for line in Path('/etc/os-release').read_text().splitlines()
            if line.startswith(('ID=', 'VERSION_ID=', 'PRETTY_NAME='))
        }
        receipt['kernel'] = subprocess.run(
            ['/usr/bin/uname', '-srmo'], capture_output=True, text=True, timeout=10, check=False,
        ).stdout.strip()
        receipt['script_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        receipt['policy_source_sha256'] = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
        receipt['versions'] = {
            'python3': _version('python3', ['/usr/bin/python3', '--version']),
            'sudo': _version('sudo', ['/usr/bin/sudo', '-V']),
            'su': _version('su', ['/usr/bin/su', '--version']),
            'visudo': _version('visudo', ['/usr/sbin/visudo', '-V']),
            'shadow_utilities_package': _package_version('passwd'),
            'sudo_package': _package_version('sudo'),
            'util_linux_package': _package_version('util-linux'),
            'pam_modules_package': _package_version('libpam-modules'),
            'python_runtime_package': _package_version('python3-minimal'),
        }
        _prepare_fixture()
        _run_successful_password_mode()
        _run_marker_restore_case(require_password=True)
        _run_password_free_success()
        _run_marker_restore_case(require_password=False)
        _run_compensation_failure_case()
    except Exception as exc:
        receipt['execution_failure'] = {
            'type': type(exc).__name__,
            'detail': str(exc)[:240],
        }
        CHECKS.append({
            'name': 'fixture_execution', 'status': 'FAIL',
            'detail': f'{type(exc).__name__}: {str(exc)[:200]}',
        })
    receipt['finished_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
    receipt['status'] = 'PASS' if CHECKS and all(item['status'] == 'PASS' for item in CHECKS) else 'FAIL'
    receipt['checks'] = CHECKS
    receipt['process_events'] = EVENTS
    receipt['process_exit_summary'] = {
        'commands_observed': len(EVENTS),
        'nonzero_exits': sum(event['exit_code'] not in (0, None) for event in EVENTS),
        'start_failures_or_timeouts': sum(event['exit_code'] is None for event in EVENTS),
    }
    path = OUT / 'account-policy-qualification.json'
    path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    log = OUT / 'account-policy-qualification.log'
    log.write_text(
        '\n'.join([
            f"Result: {receipt['status']}",
            f"Container: {receipt.get('container_name', 'NOT_PROVIDED')}",
            f"Script SHA-256: {receipt.get('script_sha256', 'NOT_COMPUTED')}",
            *[f"{item['status']}: {item['name']} — {item['detail']}" for item in CHECKS],
            f"Observed subprocess events: {len(EVENTS)}",
            'Secrets and shadow hashes are not recorded.',
            'LightDM screen login and installed VM/SSH acceptance are NOT_CHECKED.',
        ]) + '\n', encoding='utf-8',
    )
    print(json.dumps({
        'status': receipt['status'], 'receipt': str(path), 'log': str(log),
        'script_sha256': receipt.get('script_sha256'), 'check_count': len(CHECKS),
        'failed_checks': [item['name'] for item in CHECKS if item['status'] != 'PASS'],
    }, sort_keys=True))
    return 0 if receipt['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
