#!/usr/bin/python3 -I
"""The fixed installed Sidecar-mode broker: four commands, no paths, no shell.

``/usr/lib/herizon/sidecar-mode-control`` is the only surface that changes the
persisted mode of the computer it is installed on. Its entire argv vocabulary
is ``status``, ``help``, ``enable`` and ``disable`` -- exactly one argument,
always one of those four literals. A path, a subcommand-shaped argument, a
service name, a unit, a shell metacharacter or anything else is refused, and
this module contains no process, network or service API at all: it cannot stop
a session and cannot start one.

- ``status`` and ``help`` need no privilege and change nothing.
- ``enable`` and ``disable`` require effective root, which on a normal installed
  system means the operator authenticated through local sudo. Enabling never
  terminates the current graphical session; the change takes effect at the next
  boot only, through the already-packaged role generator.
- ``disable`` restores the saved Desktop/Mothership role, or Desktop when no
  valid saved role exists.

State is three fixed absolute paths owned by root. The active role marker and
the saved previous-role record are deliberately different identities, so a
Desktop installation never reads the saved record as its own role. A path that
is a symlink, not a regular file, or over the reviewed size bound is refused
outright; readable text that is not a role token is honestly reported as "no
valid persisted role" and defaults to Desktop, never as a guessed role. Every
read and validation completes before the first byte is written.

Importing this module performs no host operation and reads no environment.
"""

import os
import sys
from pathlib import Path

try:
    from li.sidecar_mode import (
        DEFAULT_INSTALL_ROLE,
        HEADLESS_STATEMENT,
        INSTALLED_ISSUE_TEXT,
        MARKER_ABSOLUTE_PATH,
        MARKER_SIZE_BOUND,
        MODE_CONTROL_COMMANDS,
        MODE_CONTROL_PATH,
        NEXT_BOOT_STATEMENT,
        RECOVERY_COMMAND,
        RESTORABLE_ROLES,
        SAVED_ROLE_ABSOLUTE_PATH,
        SESSION_STATEMENT,
        SIDECAR_ISSUE_TEXT,
        SUDO_STATEMENT,
        InstallRole,
    )
except ImportError:
    sys.path.insert(0, '/usr/lib/herizon')
    from sidecar_mode import (
        DEFAULT_INSTALL_ROLE,
        HEADLESS_STATEMENT,
        INSTALLED_ISSUE_TEXT,
        MARKER_ABSOLUTE_PATH,
        MARKER_SIZE_BOUND,
        MODE_CONTROL_COMMANDS,
        MODE_CONTROL_PATH,
        NEXT_BOOT_STATEMENT,
        RECOVERY_COMMAND,
        RESTORABLE_ROLES,
        SAVED_ROLE_ABSOLUTE_PATH,
        SESSION_STATEMENT,
        SIDECAR_ISSUE_TEXT,
        SUDO_STATEMENT,
        InstallRole,
    )

COMMANDS = MODE_CONTROL_COMMANDS

# The three fixed absolute state paths. Nothing here is ever derived from argv.
MARKER_PATH = MARKER_ABSOLUTE_PATH
SAVED_PATH = SAVED_ROLE_ABSOLUTE_PATH
ISSUE_PATH = '/etc/issue'

ENABLE_INVOCATION = 'sudo ' + MODE_CONTROL_PATH + ' enable'
DISABLING_STATEMENT = 'Sidecar mode is off for the next boot.'
NO_VALID_ROLE_STATEMENT = 'no valid persisted role'

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_BAD_ARGUMENT = 2

# Closed read vocabulary. PATH_REFUSAL states stop a state change; a readable
# file holding no role token is only "no valid persisted role".
ROLE_READABLE = 'readable'
ROLE_ABSENT = 'absent'
ROLE_NO_TOKEN = 'no-role-token'
PATH_REFUSAL = 'untrustworthy-path'

_ISSUE_READABLE = 'readable'
_ISSUE_ABSENT = 'absent'
_ISSUE_REFUSAL = 'untrustworthy-path'


def parse_command(argv):
    """Accept exactly one literal command and nothing else.

    No prefix, no suffix, no option syntax, no path, no second word. Anything
    else raises before any state is read for mutation.
    """
    if not isinstance(argv, (list, tuple)) or len(argv) != 1:
        raise ValueError('%s accepts exactly one argument' % MODE_CONTROL_PATH)
    command = argv[0]
    if not isinstance(command, str) or command not in COMMANDS:
        raise ValueError('Supported arguments are exactly: %s' % ', '.join(COMMANDS))
    return command


def _default_effective_root():
    geteuid = getattr(os, 'geteuid', None)
    if geteuid is None:
        return lambda: False
    return lambda: geteuid() == 0


def _regular_file(path):
    """Return the path plus its stat, or None when it must not be read."""
    candidate = Path(path)
    if candidate.is_symlink():
        return None
    if not candidate.is_file():
        return None
    info = candidate.stat()
    if info.st_size > MARKER_SIZE_BOUND:
        return None
    return candidate


def read_role(path):
    """Read one role file as (state, role). Ambiguity is never a guessed role."""
    try:
        if Path(path).is_symlink():
            return PATH_REFUSAL, None
        if not Path(path).exists():
            return ROLE_ABSENT, None
        source = _regular_file(path)
        if source is None:
            return PATH_REFUSAL, None
        text = source.read_text(encoding='utf-8')
    except (OSError, TypeError, ValueError, UnicodeError):
        return PATH_REFUSAL, None
    role = InstallRole.try_parse(text.strip())
    if role is None:
        return ROLE_NO_TOKEN, None
    return ROLE_READABLE, role


def read_issue(path):
    """Read the notice file as (state, text), refusing a symlinked target."""
    try:
        if Path(path).is_symlink():
            return _ISSUE_REFUSAL, None
        if not Path(path).exists():
            return _ISSUE_ABSENT, None
        source = _regular_file(path)
        if source is None:
            return _ISSUE_REFUSAL, None
        return _ISSUE_READABLE, source.read_text(encoding='utf-8')
    except (OSError, TypeError, ValueError, UnicodeError):
        return _ISSUE_REFUSAL, None


def _write_role(path, role):
    marker = Path(path)
    if marker.is_symlink():
        raise ValueError('Refusing to write through a symlinked role path')
    if marker.exists() and not marker.is_file():
        raise ValueError('Refusing to overwrite a non-file role path')
    marker.write_text(role.marker_text(), encoding='utf-8')


def _write_issue(path, text):
    issue = Path(path)
    if issue.is_symlink():
        raise ValueError('Refusing to write through a symlinked notice path')
    if issue.exists() and not issue.is_file():
        raise ValueError('Refusing to overwrite a non-file notice path')
    issue.write_text(text, encoding='utf-8')


def _state_directories_are_usable(*paths):
    """Every state parent must already exist as a real, non-symlink directory."""
    for path in paths:
        parent = Path(path).parent
        try:
            if parent.is_symlink() or not parent.is_dir():
                return False
        except OSError:
            return False
    return True


def _role_line(role):
    if role is None:
        return 'This computer has %s.' % NO_VALID_ROLE_STATEMENT
    return 'This computer role: %s' % role.token


def _saved_line(saved):
    return 'Saved previous role: %s' % (saved.token if saved is not None
                                       else DEFAULT_INSTALL_ROLE.token)


def help_text():
    """The whole operator contract, including the fixed recovery invocation."""
    return '\n'.join((
        'Usage: %s {%s}' % (MODE_CONTROL_PATH, '|'.join(COMMANDS)),
        '  status   show the persisted mode for this computer (no privilege needed)',
        '  help     show this text',
        '  enable   persist Sidecar for the next boot (needs sudo)',
        '  disable  restore the saved Desktop/Mothership role (needs sudo)',
        'Supported arguments are exactly: %s. No path, command or shell input.'
        % ', '.join(COMMANDS),
        SUDO_STATEMENT,
        HEADLESS_STATEMENT,
        NEXT_BOOT_STATEMENT,
        SESSION_STATEMENT,
        'To return to a graphical boot, run:',
        RECOVERY_COMMAND,
    )) + '\n'


def status_text(active, saved):
    """Status is rendered from the shared authority, never from a guess."""
    lines = [_role_line(active)]
    if active is None:
        lines.append('Nothing is changed and nothing is started.')
        return '\n'.join(lines) + '\n'
    lines.append(_saved_line(saved))
    if active is InstallRole.SIDECAR:
        lines.extend((
            'Sidecar mode is enabled for this computer.',
            'Enrollment and agent configuration are pending verification; no agent status is inferred.',
            HEADLESS_STATEMENT,
            NEXT_BOOT_STATEMENT + ' ' + SESSION_STATEMENT,
            'To return to a graphical boot, run:',
            RECOVERY_COMMAND,
        ))
    else:
        lines.extend((
            'Sidecar mode is not enabled for this computer.',
            HEADLESS_STATEMENT,
            'To turn it on for the next boot, run:',
            ENABLE_INVOCATION,
        ))
    lines.append(SUDO_STATEMENT)
    return '\n'.join(lines) + '\n'


def plan_enable(active, saved):
    """The (active, saved) roles an enable request writes."""
    if active is InstallRole.SIDECAR:
        keep = saved if saved in RESTORABLE_ROLES else DEFAULT_INSTALL_ROLE
        return (InstallRole.SIDECAR, keep)
    restore = active if active in RESTORABLE_ROLES else DEFAULT_INSTALL_ROLE
    return (InstallRole.SIDECAR, restore)


def plan_disable(active, saved):
    """The (active, saved) roles a disable request writes."""
    restore = saved if saved in RESTORABLE_ROLES else DEFAULT_INSTALL_ROLE
    return (restore, restore)


def run_command(command, *, marker_path=MARKER_PATH, saved_path=SAVED_PATH,
                issue_path=ISSUE_PATH, is_effective_root=None, write=None):
    """Perform exactly one of the four commands. Returns the process exit code."""
    emit = write if callable(write) else sys.stdout.write
    try:
        command = parse_command([command])
    except ValueError as error:
        emit('%s: %s\n' % (MODE_CONTROL_PATH, error))
        return EXIT_BAD_ARGUMENT
    if command == 'help':
        emit(help_text())
        return EXIT_OK

    marker_state, active = read_role(marker_path)
    saved_state, saved = read_role(saved_path)
    if command == 'status':
        if marker_state in (PATH_REFUSAL, ROLE_NO_TOKEN, ROLE_ABSENT):
            emit(_role_line(None) + '\n')
            emit('%s: the persisted role at %s is not a valid role state.\n'
                 % (MODE_CONTROL_PATH, marker_path))
            return EXIT_OK
        emit(status_text(active, saved))
        return EXIT_OK

    root = is_effective_root if callable(is_effective_root) else _default_effective_root()
    if not root():
        emit('%s: %s requires effective root privilege.\n' % (MODE_CONTROL_PATH, command))
        emit(SUDO_STATEMENT + '\n')
        return EXIT_REFUSED

    if marker_state == PATH_REFUSAL or saved_state == PATH_REFUSAL:
        emit('%s: refusing while a persisted role path is a symlink or is otherwise '
             'untrustworthy; nothing was changed.\n' % MODE_CONTROL_PATH)
        return EXIT_REFUSED
    issue_state, issue_text = read_issue(issue_path)
    for managed in (INSTALLED_ISSUE_TEXT, SIDECAR_ISSUE_TEXT):
        if issue_text == managed.replace("Herizon Linux by JE Horizon disk installation",
                                         "Herizon OS disk installation", 1):
            issue_text = managed
            break
    if issue_state == _ISSUE_REFUSAL:
        emit('%s: refusing because %s is a symlink or is otherwise untrustworthy; '
             'nothing was changed.\n' % (MODE_CONTROL_PATH, issue_path))
        return EXIT_REFUSED
    if not _state_directories_are_usable(marker_path, saved_path, issue_path):
        emit('%s: the fixed state paths are not usable directories; nothing was '
             'changed.\n' % MODE_CONTROL_PATH)
        return EXIT_REFUSED

    if command == 'enable':
        if issue_text is not None and issue_text not in (INSTALLED_ISSUE_TEXT,
                                                         SIDECAR_ISSUE_TEXT):
            emit('%s: refusing to overwrite notice content this helper does not own; '
                 'nothing was changed.\n' % MODE_CONTROL_PATH)
            return EXIT_REFUSED
        active_role, saved_role = plan_enable(active, saved)
        _write_role(saved_path, saved_role)
        _write_role(marker_path, active_role)
        _write_issue(issue_path, SIDECAR_ISSUE_TEXT)
        emit('Sidecar mode is now the persisted role for this computer.\n')
        emit(HEADLESS_STATEMENT + '\n')
        emit(NEXT_BOOT_STATEMENT + ' ' + SESSION_STATEMENT + '\n')
        emit('Saved previous role: %s\n' % saved_role.token)
        emit('To undo this, run:\n')
        emit(RECOVERY_COMMAND + '\n')
        return EXIT_OK

    active_role, saved_role = plan_disable(active, saved)
    _write_role(marker_path, active_role)
    if issue_text == SIDECAR_ISSUE_TEXT:
        _write_issue(issue_path, INSTALLED_ISSUE_TEXT)
    emit(DISABLING_STATEMENT + '\n')
    emit('This computer role: %s\n' % active_role.token)
    emit('Saved previous role: %s\n' % saved_role.token)
    emit(NEXT_BOOT_STATEMENT + ' ' + SESSION_STATEMENT + '\n')
    return EXIT_OK


def main(argv=None, **kwargs):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        command = parse_command(argv)
    except ValueError as error:
        sys.stderr.write('%s: %s\n' % (MODE_CONTROL_PATH, error))
        return EXIT_BAD_ARGUMENT
    return run_command(command, **kwargs)


if __name__ == '__main__':
    raise SystemExit(main())
