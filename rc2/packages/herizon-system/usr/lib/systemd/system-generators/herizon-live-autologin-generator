#!/usr/bin/python3
"""systemd generator that supplies live-session sign-in only in live mode.

systemd invokes a generator as ``generator NORMAL_DIR EARLY_DIR LATE_DIR``.
This generator emits, and only emits, unit drop-in files inside the
directories it is supplied -- the early output directory, which is the one
that overrides vendored ``/etc`` configuration -- and only after the shared
positive-only detector in ``live_session.py`` has agreed that this boot is a
live session:

- an exact ``boot=live`` kernel field,
- a actually mounted medium carrying ``live/filesystem.squashfs``,
- no installed-system marker.

Anything else -- absent token, missing or ambiguous medium, a symlinked
medium, a contradiction, or an installed marker -- emits nothing at all, so
an installed system never gains an autologin drop-in and the graphical
default is untouched.

Two drop-ins are produced in live mode: the console auto-sign-in for the
dedicated live account, and a ``lightdm.service`` override that points the
display manager at the live-image-only configuration file. LightDM reads its
own configuration from a path this generator never writes: generator
directories are unit directories, so the live LightDM configuration is a
packaged live-image file (removed at installed finalization) and the only
generated output stays inside the supplied directories, as required.

Importing this module performs no host operation. Running it spawns no
process, invokes no service manager, opens no network, and writes nothing
outside the three supplied output directories. It never creates a generic
root login: the only account it can name is the dedicated live account.
"""

import os
import re
import sys
from pathlib import Path

try:
    from os_image.installed.live_session import LIVE_ACCOUNT as _LIVE_ACCOUNT
    from os_image.installed import live_session
except ImportError:
    sys.path.insert(0, '/usr/lib/herizon')
    from live_session import LIVE_ACCOUNT as _LIVE_ACCOUNT
    import live_session

NORMAL_OUTPUT = 0
EARLY_OUTPUT = 1
LATE_OUTPUT = 2

LIVE_ACCOUNT = _LIVE_ACCOUNT

GETTY_DROPIN_UNIT = 'getty@tty1.service'
LIGHTDM_DROPIN_UNIT = 'lightdm.service'
GETTY_DROPIN_DIRECTORY = GETTY_DROPIN_UNIT + '.d'
LIGHTDM_DROPIN_DIRECTORY = LIGHTDM_DROPIN_UNIT + '.d'
DROPIN_FILE_NAME = '60-herizon-live-session.conf'

# The live-image-only LightDM configuration. It is inert unless this generator
# points the unit at it, which happens only in a positively detected live
# session, and installed finalization removes it from the target.
LIVE_LIGHTDM_CONFIG_PATH = '/usr/share/herizon/live/lightdm.conf'

CONSOLE_AUTOSTART = ('/sbin/agetty --autologin %s --noclear %%I $TERM' % LIVE_ACCOUNT)
DISPLAY_MANAGER_EXECUTABLE = '/usr/sbin/lightdm'

_NAME = re.compile(r'[A-Za-z0-9:@._-]+\Z')


def getty_dropin_text():
    """Console sign-in for the dedicated live account, next boot only."""
    return ('[Service]\n'
            'ExecStart=\n'
            'ExecStart=-%s\n'
            'Type=idle\n' % CONSOLE_AUTOSTART)


def lightdm_dropin_text():
    """Point the display manager at the live-image-only configuration."""
    return ('[Service]\n'
            'ExecStart=\n'
            'ExecStart=%s --config=%s\n'
            % (DISPLAY_MANAGER_EXECUTABLE, LIVE_LIGHTDM_CONFIG_PATH))


def plan_for_decision(decision):
    """The (relative path parts, text) pairs this decision allows, if any."""
    if decision is None or not getattr(decision, 'is_live', False):
        return ()
    return (
        ((GETTY_DROPIN_DIRECTORY, DROPIN_FILE_NAME), getty_dropin_text()),
        ((LIGHTDM_DROPIN_DIRECTORY, DROPIN_FILE_NAME), lightdm_dropin_text()),
    )


def _validated_parts(parts):
    """Reject anything that is not a plain, traversal-free relative path."""
    if isinstance(parts, (str, bytes)) or not parts:
        raise ValueError('Generator output must be a non-empty sequence of name parts')
    checked = []
    for part in parts:
        if not isinstance(part, str) or not part:
            raise ValueError('Generator output name parts must be non-empty text')
        if part in ('.', '..') or not _NAME.match(part):
            raise ValueError('Generator output name must be a plain unit or file name')
        checked.append(part)
    return tuple(checked)


def _contained_path(directory, parts):
    parts = _validated_parts(parts)
    real_directory = os.path.realpath(str(directory))
    destination = os.path.join(real_directory, *parts)
    if os.path.commonpath([real_directory, destination]) != real_directory:
        raise ValueError('Generator output would escape the supplied directory')
    return Path(destination), parts


def _ensure_dropin_directory(root, parts):
    """Create only the drop-in directory, refusing to follow any symlink."""
    current = Path(root)
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ValueError('Generator output directory must not be a symlink')
        if current.exists() and not current.is_dir():
            raise ValueError('Generator output path is not a directory')
        if not current.exists():
            os.mkdir(str(current), 0o755)
    return current


def write_dropin(directory, parts, text):
    """Write one drop-in file inside the supplied directory only.

    An existing file is accepted only when it already carries these exact
    bytes; anything else -- a symlink, a directory, a different file -- is
    refused instead of being clobbered, so an administrator override always
    survives.
    """
    destination, parts = _contained_path(directory, parts)
    _ensure_dropin_directory(Path(os.path.realpath(str(directory))), parts)
    payload = text.encode('utf-8')
    if destination.is_symlink():
        raise ValueError('Generator output must not be a symlink')
    if destination.exists():
        if not destination.is_file():
            raise ValueError('Generator output path is not a regular file')
        if destination.read_bytes() != payload:
            raise ValueError('Generator output exists with different content')
        return destination
    with destination.open('xb') as stream:
        stream.write(payload)
    return destination


def generate(normal_dir, early_dir, late_dir, decision=None):
    """Emit the live plan into the early output directory; touch nothing else."""
    for directory in (normal_dir, early_dir, late_dir):
        if not Path(directory).is_dir():
            raise ValueError('Generator requires the three existing output directories')
    if decision is None:
        decision = live_session.detect()
    written = []
    for parts, text in plan_for_decision(decision):
        written.append(write_dropin(Path(early_dir), parts, text))
    return tuple(written)


def main(argv):
    if len(argv) != 4:
        raise SystemExit('usage: generator NORMAL_DIR EARLY_DIR LATE_DIR')
    generate(argv[1], argv[2], argv[3])
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
