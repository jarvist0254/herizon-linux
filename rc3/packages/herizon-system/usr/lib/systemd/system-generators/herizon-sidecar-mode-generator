#!/usr/bin/python3
"""systemd generator consuming the persisted installation role.

systemd invokes a generator as ``generator NORMAL_DIR EARLY_DIR LATE_DIR``.
Per systemd.generator(7) only the early-output directory (argv[2]) overrides
the admin configuration in /etc, which is where the installer's
``display-manager.service`` and ``default.target`` symlinks live. This
generator therefore writes, and only writes, unit symlinks inside the
directories it is supplied:

- Sidecar role: ``default.target`` -> multi-user.target and a
  ``display-manager.service`` mask (a /dev/null symlink), both in the early
  output directory, so the existing graphical default does not win.
- Desktop or Mothership role: nothing is emitted; absence cannot override
  the vendor or /etc graphics configuration.
- Missing, malformed, unknown or unreadable persisted role: nothing is
  emitted and no masking happens.

Importing this module performs no host operation. Running it spawns no
process, invokes no service manager, opens no network and writes nothing
outside the three supplied output directories. The persisted role is read
from the marker written by the finalizer inside the already-verified target;
role naming is owned by the shared authority module, and exactly two of its
per-role byte forms are accepted: the canonical ``marker_text()`` bytes (the
token plus one LF) and, for backward compatibility with markers written
before the terminator existed, the exact bare lowercase token. Nothing else
is accepted. The marker is consumed as a bounded regular file that is never
followed through a symlink, and nothing about it is ever decoded, trimmed or
otherwise normalised before that comparison: an accepted form is one of a
short list of known-good byte strings, never the result of cleaning up
whatever bytes were found.
"""

import os
import re
import stat
import sys
from pathlib import Path

try:
    from li.sidecar_mode import (InstallRole, MARKER_ABSOLUTE_PATH,
                                 MARKER_SIZE_BOUND)
except ImportError:
    sys.path.insert(0, '/usr/lib/herizon')
    from sidecar_mode import (InstallRole, MARKER_ABSOLUTE_PATH,
                              MARKER_SIZE_BOUND)

NORMAL_OUTPUT = 0
EARLY_OUTPUT = 1
LATE_OUTPUT = 2

DEFAULT_TARGET_NAME = 'default.target'
DISPLAY_MANAGER_NAME = 'display-manager.service'
MULTI_USER_UNIT = '/lib/systemd/system/multi-user.target'
MASK_LINK_TARGET = '/dev/null'

_UNIT_NAME = re.compile(r'[A-Za-z0-9:@._-]+\Z')

# One marker is a few bytes of a role token; the authority's review bound is
# the ceiling. Reading in small steps means a doubtful file is never slurped.
MARKER_READ_STEP_BYTES = 512

# The accepted marker content, derived from the shared authority itself and
# matched as exact raw bytes. Comparing bytes instead of normalising them
# keeps padded, re-coded, truncated, BOM-prefixed, case-changed, unknown and
# undecodable evidence outside the accepted set instead of normalising it in.
#
# Form one: the canonical text the authority's own writer stores, which is the
# role token plus exactly one LF.
CANONICAL_MARKER_ROLES = {role.marker_text().encode('utf-8'): role
                          for role in InstallRole}

# Form two, backward compatibility: markers written before the terminator
# existed hold the exact bare lowercase token. A bare token names the same
# role as its canonical text, so old installations keep their configured
# identity; anything merely *starting* with a token is still not in this set.
LEGACY_BARE_MARKER_ROLES = {role.token.encode('utf-8'): role
                            for role in InstallRole}

# The two forms cannot name different roles: every canonical key ends with a
# LF and no bare token does, so the union stays unambiguous at exactly two
# accepted byte strings per role.
ACCEPTED_MARKER_ROLES = dict(CANONICAL_MARKER_ROLES)
ACCEPTED_MARKER_ROLES.update(LEGACY_BARE_MARKER_ROLES)


def _marker_open_flags():
    """Return no-follow read flags for the marker, or None if they are absent.

    A platform that cannot promise that an open will not follow a symlink
    cannot be made safe by checking first, because the check is the race.
    Absent ``O_NOFOLLOW`` is therefore a refusal, not a fallback.
    """
    nofollow = getattr(os, 'O_NOFOLLOW', None)
    if nofollow is None:
        return None
    # O_NONBLOCK only matters for a FIFO that appears between the pre-check
    # and the open: it keeps that refusal from blocking on a writer.
    return os.O_RDONLY | nofollow | getattr(os, 'O_NONBLOCK', 0)


def _drain_marker(descriptor, seen):
    """Read one already-opened marker, or None when the bytes are in doubt."""
    opened = os.fstat(descriptor)
    if not stat.S_ISREG(opened.st_mode):
        return None
    if (opened.st_dev, opened.st_ino) != (seen.st_dev, seen.st_ino):
        return None
    if opened.st_size > MARKER_SIZE_BOUND:
        return None
    chunks = []
    total = 0
    while total < MARKER_SIZE_BOUND + 1:
        chunk = os.read(descriptor,
                        min(MARKER_READ_STEP_BYTES, MARKER_SIZE_BOUND + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        chunks.append(chunk)
    if total > MARKER_SIZE_BOUND:
        return None
    settled = os.fstat(descriptor)
    if (settled.st_dev, settled.st_ino) != (opened.st_dev, opened.st_ino):
        return None
    if settled.st_size != total:
        return None
    return b''.join(chunks)


def _read_marker_bytes(marker_path):
    """Consume the marker as one bounded regular file, or None on any doubt."""
    flags = _marker_open_flags()
    if flags is None:
        return None
    path = str(marker_path)
    try:
        seen = os.lstat(path)
    except (OSError, TypeError, ValueError):
        return None
    if not stat.S_ISREG(seen.st_mode):
        return None
    if seen.st_size > MARKER_SIZE_BOUND:
        return None
    try:
        descriptor = os.open(path, flags)
    except (OSError, TypeError, ValueError):
        return None
    try:
        return _drain_marker(descriptor, seen)
    except (OSError, TypeError, ValueError):
        return None
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def read_persisted_role(marker_path):
    """Strict read of the persisted role. Any doubt yields None (no effect).

    Only a regular, non-symlinked, bound-sized file whose bytes are exactly
    one role's canonical marker text, or exactly that role's bare lowercase
    token, names a role. Everything else (missing, unreadable, non-regular,
    oversized, short or racing, padded, re-coded, case-changed, unknown or
    undecodable) is doubt: it returns None and raises nothing, so the
    generator can never mask a display manager on a guessed role.
    """
    data = _read_marker_bytes(marker_path)
    if data is None:
        return None
    return ACCEPTED_MARKER_ROLES.get(data)


def plan_for_role(role):
    """Return the (name, symlink target) pairs the role requires."""
    if role is InstallRole.SIDECAR:
        return ((DEFAULT_TARGET_NAME, MULTI_USER_UNIT),
                (DISPLAY_MANAGER_NAME, MASK_LINK_TARGET))
    return ()


def _contained_link(directory, name, target):
    if not _UNIT_NAME.match(name) or Path(name).is_absolute():
        raise ValueError('Generator output name must be a plain unit name')
    real_directory = os.path.realpath(str(directory))
    destination = os.path.join(real_directory, name)
    if os.path.commonpath([real_directory, destination]) != real_directory:
        raise ValueError('Generator output would escape the supplied directory')
    return directory / name, target


def write_link(directory, name, target):
    """Create one generator symlink inside the supplied directory only.

    An existing entry is accepted only when it is already the identical
    symlink; anything else is refused rather than silently clobbered.
    """
    path, link_target = _contained_link(directory, name, target)
    if path.is_symlink():
        try:
            if os.readlink(str(path)) == link_target:
                return path
        except OSError:
            raise ValueError('Generator output identity cannot be verified')
        raise ValueError('Generator output exists with different content')
    if path.exists():
        raise ValueError('Generator output exists with different content')
    os.symlink(link_target, str(path))
    return path


def generate(normal_dir, early_dir, late_dir, role_source=MARKER_ABSOLUTE_PATH):
    """Emit the role plan into the early output directory; touch nothing else."""
    for directory in (normal_dir, early_dir, late_dir):
        path = Path(directory)
        if not path.is_dir():
            raise ValueError('Generator requires the three existing output directories')
    role = read_persisted_role(role_source)
    plan = plan_for_role(role)
    written = []
    for name, target in plan:
        written.append(write_link(Path(early_dir), name, target))
    return role, tuple(written)


def main(argv):
    if len(argv) != 4:
        raise SystemExit('usage: generator NORMAL_DIR EARLY_DIR LATE_DIR')
    generate(argv[1], argv[2], argv[3])
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
