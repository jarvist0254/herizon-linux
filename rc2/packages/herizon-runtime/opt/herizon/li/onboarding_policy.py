"""Validated installed-account policy; no password persistence or shell calls."""
import json
import os
from pathlib import Path
import re
import subprocess
import stat
import tempfile


def validate_account_request(request: dict, caller_name: str) -> dict:
    allowed = {'username', 'require_password', 'password', 'confirmation', 'acknowledge_local_admin'}
    if not isinstance(request, dict) or set(request) - allowed:
        raise ValueError('Unknown setup fields')
    name = request.get('username')
    if not isinstance(name, str) or not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', name) or name in {'root', 'nobody'} or name != caller_name:
        raise ValueError('Only the authenticated local account may be configured')
    required = request.get('require_password')
    if required is not True:
        raise ValueError('Installed accounts require password authentication')
    result = {'username': name, 'require_password': required}
    password = request.get('password')
    if not isinstance(password, str) or not password.strip() or len(password) > 1024 or any(c in password for c in '\r\n\0') or password != request.get('confirmation'):
        raise ValueError('Enter a nonempty matching password')
    result['password'] = password
    result['confirmation'] = password
    return result


def _atomic(path: Path, text: str, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.herizon-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _previous_password(root, name):
    shadow = root / 'etc/shadow'
    if shadow.is_symlink() or not shadow.resolve().is_relative_to(root) or shadow.stat().st_size > 1024 * 1024:
        raise ValueError('Unsafe account database')
    records = [line.split(':') for line in shadow.read_text().splitlines() if line.split(':', 1)[0] == name]
    if len(records) != 1 or len(records[0]) != 9:
        raise ValueError('Account password state is unavailable')
    fields = records[0]
    if len(fields[1]) > 4096 or any(char in fields[1] for char in '\r\n\0'):
        raise ValueError('Invalid account password state')
    last_change = int(fields[2]) if fields[2] else -1
    if last_change < -1:
        raise ValueError('Invalid password age')
    return fields[1], str(last_change)


def _main_login_policy(text, username):
    """Change the effective seat policy without rewriting unrelated settings."""
    lines = text.splitlines(keepends=True)
    in_seat = False
    seat_found = False
    key_found = False
    result = []
    for line in lines:
        section = re.fullmatch(r'\s*\[([^\]]+)\]\s*(?:[#;].*)?', line.rstrip('\r\n'))
        if section:
            if in_seat and not key_found:
                if result and not result[-1].endswith(('\r', '\n')):
                    result[-1] += '\n'
                result.append(f'autologin-user={username}\n')
            in_seat = section.group(1) == 'Seat:*'
            if in_seat:
                seat_found = True
                key_found = False
        if in_seat and re.match(r'^[ \t]*autologin-user[ \t]*=', line):
            ending = '\r\n' if line.endswith('\r\n') else '\n' if line.endswith('\n') else ''
            prefix = re.match(r'^([ \t]*autologin-user[ \t]*=[ \t]*)', line).group(1)
            result.append(prefix + username + ending)
            key_found = True
        else:
            result.append(line)
    if in_seat and not key_found:
        if result and not result[-1].endswith(('\r', '\n')):
            result[-1] += '\n'
        result.append(f'autologin-user={username}\n')
    elif not seat_found:
        if result and not result[-1].endswith(('\r', '\n')):
            result[-1] += '\n'
        result.append(f'[Seat:*]\nautologin-user={username}\n')
    return ''.join(result)


def apply_account_request(request: dict, *, root=Path('/'), runner=subprocess.run):
    root = Path(root).resolve(strict=True)
    if not (root / 'etc/herizon/installed').is_file():
        raise ValueError('Disk installation is required')
    if root.parent == root and (not hasattr(os, 'geteuid') or os.geteuid() != 0):
        raise PermissionError('Administrator authentication is required')
    name = request.get('username', '')
    # Validate again at the effect boundary even when a caller bypasses the UI.
    validated = validate_account_request(request, name)
    login = root / 'etc/lightdm/lightdm.conf.d/99-herizon-login.conf'
    main_login = root / 'etc/lightdm/lightdm.conf'
    marker = root / 'var/lib/herizon/onboarding.json'
    for path in (login, main_login, marker):
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError('Unsafe configuration path')
    previous = {}
    for path in (login, main_login):
        if path.exists():
            with path.open(encoding='utf-8', newline='') as stream:
                previous[path] = (stream.read(), stat.S_IMODE(path.stat().st_mode))
        else:
            previous[path] = None
    main_text = previous[main_login][0] if previous[main_login] is not None else ''
    main_mode = previous[main_login][1] if previous[main_login] is not None else 0o644
    previous_hash, previous_age = _previous_password(root, name)
    account_change_attempted = False
    marker.unlink(missing_ok=True)
    try:
        runner(['/usr/bin/passwd', '-l', 'root'], check=True, capture_output=True, text=True, timeout=30)
        if validated['require_password']:
            _atomic(login, '[Seat:*]\nautologin-user=\n')
            _atomic(main_login, _main_login_policy(main_text, ''), main_mode)
            account_change_attempted = True
            runner(['/usr/sbin/chpasswd'], input=f"{name}:{validated['password']}\n", check=True, capture_output=True, text=True, timeout=30)
        completed = dict(schema='herizon-setup-v1', username=name, require_password=validated['require_password'], complete=True)
        _atomic(marker, json.dumps(completed) + '\n', 0o644)
        return completed
    except Exception:
        try:
            # Restore the previous authentication state BEFORE removing the
            # new password-free access paths. Never persist or log the hash.
            if account_change_attempted:
                runner(['/usr/sbin/chpasswd', '--encrypted'], input=f'{name}:{previous_hash}\n', check=True, capture_output=True, text=True, timeout=30)
                runner(['/usr/bin/chage', '--lastday', previous_age, name], check=True, capture_output=True, text=True, timeout=30)
            for path, content in previous.items():
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    _atomic(path, content[0], content[1])
        except Exception:
            # Keep current login/sudo access if password compensation failed;
            # the pending setup can be retried from the existing session.
            raise RuntimeError('Account setup failed; recovery is pending. Keep this desktop session open and retry setup.') from None
        raise RuntimeError('Account setup failed; prior account settings restored. Retry setup.') from None


def setup_completed(marker=Path('/var/lib/herizon/onboarding.json'), username=None):
    try:
        data = json.loads(Path(marker).read_text())
        return isinstance(data, dict) and data.get('schema') == 'herizon-setup-v1' and data.get('complete') is True and data.get('require_password') is True and (username is None or data.get('username') == username)
    except (OSError, ValueError, TypeError):
        return False
