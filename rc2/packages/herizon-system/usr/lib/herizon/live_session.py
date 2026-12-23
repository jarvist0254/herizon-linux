#!/usr/bin/python3 -I
"""Positive-only live-session detector, shared by the checker and the generator.

A live session is asserted only when three independent facts agree:

1. the kernel command line carries the exact whitespace-delimited field
   ``boot=live``;
2. a mounted medium actually carries ``live/filesystem.squashfs`` as a regular
   file, observed with no-follow ``lstat`` (never by opening or resolving the
   medium);
3. the installed-system marker ``/etc/herizon/installed`` is absent.

Anything else is a veto, and a veto is not the same claim as "not live":
unreadable, empty, contradictory or duplicated evidence is reported as
ambiguous. The installed marker always wins, so an installed system that still
carries a ``boot=live`` line can never be mistaken for a live medium.

Importing this module performs no host operation and reads no environment; it
only defines the closed evidence vocabulary. Detection is read-only: nothing
here mounts, writes, spawns, or opens a network. The three evidence paths are
absolute constants, exactly like the role authority they borrow the installed
marker identity from.
"""

import os
import errno
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path, PurePath

try:
    from li.sidecar_mode import INSTALLED_MARKER_ABSOLUTE_PATH
except ImportError:
    sys.path.insert(0, '/usr/lib/herizon')
    from sidecar_mode import INSTALLED_MARKER_ABSOLUTE_PATH

# Fixed, absolute kernel and mount evidence paths. A caller that wants another
# path must pass it explicitly; nothing here guesses a location.
KERNEL_CMDLINE_PATH = '/proc/cmdline'
MOUNTS_PATH = '/proc/self/mounts'
MOUNTINFO_PATH = '/proc/self/mountinfo'

# The exact token the image boot loaders already carry (isolinux.cfg, grub.cfg).
LIVE_KERNEL_TOKEN = 'boot=live'

# The squashfs is the live medium's own identity: it is what the image build
# writes, relative to the medium's mount point.
LIVE_MEDIUM_MARKER = 'live/filesystem.squashfs'

# The only account a live session may ever auto-sign in. Never root: a
# generated autologin must not become a generic root login.
LIVE_ACCOUNT = 'herizon'

READ_BOUND = 65_536

VERDICT_LIVE = 'live'
VERDICT_NOT_LIVE = 'not-live'
VERDICT_AMBIGUOUS = 'ambiguous'

# Closed vocabulary a live-medium evidence probe may return. A probe is a pure
# observation: it must never open, follow, create or remove anything.
MEDIUM_PRESENT = 'present'
MEDIUM_ABSENT = 'absent'
MEDIUM_SYMLINK = 'symlink'
MEDIUM_UNREADABLE = 'unreadable'
MEDIUM_EVIDENCE = (MEDIUM_PRESENT, MEDIUM_ABSENT, MEDIUM_SYMLINK, MEDIUM_UNREADABLE)

# These kernel diagnostic mounts and systemd's per-unit credential mounts are
# not candidate boot media. Some are intentionally inaccessible to the live
# desktop user, so probing them would let unrelated permission boundaries veto
# a positively identified ISO/USB/toram medium. Other filesystems (including
# vfat, ext4 and ordinary tmpfs mounts) remain candidates.
NON_MEDIUM_FILESYSTEMS = frozenset(('pstore', 'bpf', 'debugfs', 'tracefs'))
NON_MEDIUM_MOUNT_PREFIX = '/run/credentials'

# Per-user runtime tmpfs and the two desktop runtime FUSE mounts are not boot
# media. Polkit runs this helper as polkitd, which cannot traverse a user's
# mode-0700 runtime directory. Match only these exact path/filesystem pairs;
# neither a different runtime mount nor an unreadable real medium is ignored.
# A medium hidden in one of these private mounts cannot establish live mode.
USER_RUNTIME_CHILD_FILESYSTEMS = {
    'gvfs': 'fuse.gvfsd-fuse',
    'doc': 'fuse.portal',
}

# Exact namespace binds observed in the real polkitd live-boot namespace.
# A different root, source, filesystem or stacked mount is never ignored.
SYSTEMD_MASK_ROOT_BY_MOUNTPOINT = {
    '/home': '/systemd/inaccessible/dir',
    '/root': '/systemd/inaccessible/dir',
    '/run/user': '/systemd/inaccessible/dir',
    '/run/credentials': '/systemd/inaccessible/dir',
    '/usr/lib/modules': '/systemd/inaccessible/dir',
    '/proc/kallsyms': '/systemd/inaccessible/reg',
    '/proc/kcore': '/systemd/inaccessible/reg',
    '/proc/kmsg': '/systemd/inaccessible/reg',
    '/run/systemd/incoming': '/systemd/propagate/polkit.service',
}
SYSTEMD_MASK_FILESYSTEM = 'tmpfs'
SYSTEMD_MASK_SOURCE = 'tmpfs'
# Linux also reports these tmpfs-backed systemd binds with source "none".
# Both kernel views must still agree on the exact source and unique mount.
SYSTEMD_MASK_SOURCES = frozenset((SYSTEMD_MASK_SOURCE, 'none'))


@dataclass(frozen=True)
class LiveDecision:
    """One bounded answer about this boot, with the reasons that produced it."""

    verdict: str
    reasons: tuple = ()
    live_root: str = None

    @property
    def is_live(self):
        return self.verdict == VERDICT_LIVE


@dataclass(frozen=True)
class _MountRow:
    device: str
    mount_point: str
    filesystem: str


@dataclass(frozen=True)
class _MountInfoRow:
    mount_id: int
    parent_id: int
    device_id: str
    root: str
    mount_point: str
    filesystem: str
    source: str


def _kernel_fields(text):
    """Split kernel text the way the kernel does: whitespace-delimited fields.

    Exactly one non-empty line is required. Two lines are contradictory
    evidence rather than a longer command line, and are reported as ambiguous.
    """
    if not isinstance(text, str):
        return None
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) != 1:
        return None
    return tuple(lines[0].split())


def requests_live_session(cmdline_text):
    """True only for an exact whole ``boot=live`` field on a one-line cmdline."""
    fields = _kernel_fields(cmdline_text)
    if fields is None:
        return False
    return LIVE_KERNEL_TOKEN in fields


def parse_mount_rows(mounts_text):
    """Parse /proc/mounts style rows without interpreting any of them."""
    if not isinstance(mounts_text, str):
        return ()
    rows = []
    for line in mounts_text.splitlines():
        columns = line.split()
        if len(columns) < 3:
            continue
        fields = tuple(_decode_mount_field(value) for value in columns[:3])
        if any(value is None for value in fields):
            continue
        rows.append(_MountRow(*fields))
    return tuple(rows)


def _decode_mount_field(value):
    """Decode the four octal escapes emitted by Linux mount tables."""
    if not isinstance(value, str):
        return None
    allowed = ('\\040', '\\011', '\\012', '\\134')
    at = 0
    while True:
        at = value.find('\\', at)
        if at < 0:
            break
        if not any(value.startswith(escape, at) for escape in allowed):
            return None
        at += 4
    for escaped, decoded in (('\\040', ' '), ('\\011', '\t'),
                             ('\\012', '\n'), ('\\134', '\\')):
        value = value.replace(escaped, decoded)
    return value


def parse_mountinfo_rows(mountinfo_text):
    """Strictly parse bounded Linux mountinfo rows, or return None on doubt."""
    if not isinstance(mountinfo_text, str) or not mountinfo_text.strip():
        return None
    rows = []
    seen_ids = set()
    for line in mountinfo_text.splitlines():
        if not line or '\x00' in line:
            return None
        halves = line.split(' - ')
        if len(halves) != 2:
            return None
        left, right = halves[0].split(), halves[1].split()
        if len(left) < 6 or len(right) < 3:
            return None
        if (len(left[0]) > 10 or len(left[1]) > 10
                or not left[0].isdecimal() or not left[1].isdecimal()
                or not re.fullmatch(r'[0-9]+:[0-9]+', left[2])):
            return None
        mount_id, parent_id = int(left[0]), int(left[1])
        if mount_id <= 0 or parent_id <= 0 or mount_id in seen_ids:
            return None
        root = _decode_mount_field(left[3])
        mount_point = _decode_mount_field(left[4])
        filesystem = _decode_mount_field(right[0])
        source = _decode_mount_field(right[1])
        if (root is None or mount_point is None or filesystem is None
                or source is None or not _usable_mount_point(root)
                or not _usable_mount_point(mount_point)
                or os.path.normpath(root) != root
                or os.path.normpath(mount_point) != mount_point
                or not left[5] or not right[2]):
            return None
        seen_ids.add(mount_id)
        rows.append(_MountInfoRow(mount_id, parent_id, left[2], root,
                                  mount_point, filesystem, source))
    return tuple(rows) if rows else None


def _mount_tables_match(mount_rows, mountinfo_rows):
    """Require both fixed kernel views to describe the same namespace rows."""
    def counts(rows, device, mount_point, filesystem):
        result = {}
        for row in rows:
            key = (getattr(row, device), getattr(row, mount_point),
                   getattr(row, filesystem))
            result[key] = result.get(key, 0) + 1
        return result

    return counts(mount_rows, 'device', 'mount_point', 'filesystem') == counts(
        mountinfo_rows, 'source', 'mount_point', 'filesystem')


def _is_observed_systemd_mask(row, mountinfo_rows):
    """Skip only one uniquely mounted, exactly identified systemd-private bind."""
    at_point = [info for info in mountinfo_rows
                if info.mount_point == row.mount_point]
    if len(at_point) != 1:
        return False
    info = at_point[0]
    return (
        row.device == info.source
        and row.filesystem == info.filesystem
        and info.mount_point in SYSTEMD_MASK_ROOT_BY_MOUNTPOINT
        and info.root == SYSTEMD_MASK_ROOT_BY_MOUNTPOINT.get(info.mount_point)
        and info.filesystem == SYSTEMD_MASK_FILESYSTEM
        and info.source in SYSTEMD_MASK_SOURCES
    )


def _usable_mount_point(mount_point):
    """Only a plain absolute mount point with no traversal may be probed."""
    if not isinstance(mount_point, str) or not mount_point:
        return False
    if '\x00' in mount_point or '\n' in mount_point:
        return False
    if not os.path.isabs(mount_point):
        return False
    parts = PurePath(mount_point).parts
    return not any(part in ('', '.', '..') for part in parts[1:])


def medium_evidence(path):
    """Observe one candidate path with no follow and no open."""
    return _medium_evidence_details(path)[0]


def _medium_evidence_details(path, lstat_func=None):
    """Return evidence plus errno so only proven file-mount ENOTDIR can be classified."""
    lstat_func = lstat_func or os.lstat
    try:
        info = lstat_func(str(path))
    except FileNotFoundError:
        return MEDIUM_ABSENT, None
    except (OSError, TypeError, ValueError) as exc:
        return MEDIUM_UNREADABLE, getattr(exc, 'errno', None)
    if stat.S_ISLNK(info.st_mode):
        return MEDIUM_SYMLINK, None
    if stat.S_ISREG(info.st_mode):
        return MEDIUM_PRESENT, None
    return MEDIUM_UNREADABLE, None


def _mountpoint_proves_file_mount(row, mountinfo_rows, lstat_func):
    """Corroborate ENOTDIR only when both kernel tables identify one file mount."""
    if mountinfo_rows is None:
        return False
    matches = [info for info in mountinfo_rows
               if info.mount_point == row.mount_point]
    if (len(matches) != 1 or matches[0].source != row.device
            or matches[0].filesystem != row.filesystem):
        return False
    try:
        info = lstat_func(row.mount_point)
    except (OSError, TypeError, ValueError):
        return False
    return (not stat.S_ISLNK(info.st_mode)
            and not stat.S_ISDIR(info.st_mode))


def _is_non_medium_mount(row):
    """Skip known diagnostic, credential and private user-runtime mounts."""
    if row.filesystem.lower() in NON_MEDIUM_FILESYSTEMS:
        return True
    mount_point = os.path.normpath(row.mount_point)
    if (mount_point == NON_MEDIUM_MOUNT_PREFIX
            or mount_point.startswith(NON_MEDIUM_MOUNT_PREFIX + os.sep)):
        return True
    # /proc mount paths use POSIX separators. Require the original canonical
    # shape rather than normalizing traversal into an excluded runtime path.
    parts = row.mount_point.split('/')
    if (len(parts) not in (4, 5) or parts[:3] != ['', 'run', 'user']
            or not parts[3].isascii() or not parts[3].isdecimal()):
        return False
    if len(parts) == 4:
        return row.filesystem == 'tmpfs'
    return USER_RUNTIME_CHILD_FILESYSTEMS.get(parts[4]) == row.filesystem


def _candidate_mediums(rows, probe, mountinfo_rows=None, candidate_lstat=None):
    """Return (positive live roots, veto kinds) for the mounted rows."""
    positives = []
    vetoes = []
    for row in rows:
        if mountinfo_rows is not None and _is_observed_systemd_mask(row, mountinfo_rows):
            continue
        if _is_non_medium_mount(row) or not _usable_mount_point(row.mount_point):
            continue
        candidate = os.path.normpath(os.path.join(row.mount_point, LIVE_MEDIUM_MARKER))
        if candidate_lstat is not None:
            evidence, error_number = _medium_evidence_details(candidate, candidate_lstat)
            if (error_number == errno.ENOTDIR
                    and _mountpoint_proves_file_mount(row, mountinfo_rows,
                                                      candidate_lstat)):
                evidence = MEDIUM_ABSENT
        else:
            try:
                evidence = probe(candidate)
            except Exception:
                evidence = MEDIUM_UNREADABLE
        if evidence not in MEDIUM_EVIDENCE:
            evidence = MEDIUM_UNREADABLE
        if evidence == MEDIUM_PRESENT:
            if row.mount_point not in positives:
                positives.append(row.mount_point)
        elif evidence in (MEDIUM_SYMLINK, MEDIUM_UNREADABLE):
            vetoes.append(evidence)
    return tuple(positives), tuple(vetoes)


def decide(cmdline=None, mounts=None, installed_marker_present=False,
           live_medium_probe=medium_evidence, mountinfo_text=None,
           require_mountinfo=False, live_medium_lstat=None):
    """The whole predicate as a pure function over already-read evidence.

    Every parameter is data. The probe must be read-only; tests inject one so
    that no host mount is ever touched.
    """
    probe = live_medium_probe or medium_evidence
    candidate_lstat = live_medium_lstat
    if (live_medium_lstat is None
            and (live_medium_probe is None or live_medium_probe is medium_evidence)):
        candidate_lstat = os.lstat
    if installed_marker_present:
        return LiveDecision(VERDICT_NOT_LIVE,
                            ('the installed-system marker is present, which vetoes '
                             'every live reading',))
    fields = _kernel_fields(cmdline)
    if fields is None:
        return LiveDecision(VERDICT_AMBIGUOUS,
                            ('the kernel command line is unreadable, empty or '
                             'contradictory',))
    if LIVE_KERNEL_TOKEN not in fields:
        return LiveDecision(VERDICT_NOT_LIVE,
                            ('no exact %s kernel field' % LIVE_KERNEL_TOKEN,))
    if not isinstance(mounts, str):
        return LiveDecision(VERDICT_AMBIGUOUS, ('the mount table is unreadable',))
    mountinfo_rows = None
    if mountinfo_text is not None or require_mountinfo:
        mountinfo_rows = parse_mountinfo_rows(mountinfo_text)
        if mountinfo_rows is None:
            return LiveDecision(VERDICT_AMBIGUOUS,
                                ('the kernel mount namespace metadata is unreadable or malformed',))
        if not _mount_tables_match(parse_mount_rows(mounts), mountinfo_rows):
            return LiveDecision(VERDICT_AMBIGUOUS,
                                ('the kernel mount tables disagree',))
    positives, vetoes = _candidate_mediums(parse_mount_rows(mounts), probe,
                                            mountinfo_rows, candidate_lstat)
    if vetoes:
        return LiveDecision(VERDICT_AMBIGUOUS,
                            ('live medium evidence is a symlink or unreadable: %s'
                             % ', '.join(sorted(set(vetoes))),))
    if not positives:
        return LiveDecision(VERDICT_AMBIGUOUS,
                            ('%s was requested but no mounted medium carries %s'
                             % (LIVE_KERNEL_TOKEN, LIVE_MEDIUM_MARKER),))
    if len(positives) > 1:
        return LiveDecision(VERDICT_AMBIGUOUS,
                            ('more than one live medium is mounted: %s'
                             % ', '.join(sorted(positives)),))
    return LiveDecision(VERDICT_LIVE,
                        ('the kernel field, the mounted medium and the absent '
                         'installed marker agree',), positives[0])


def read_bounded_text(path):
    """Read one regular evidence file without following links and cap actual I/O."""
    descriptor = None
    try:
        source = Path(path)
        before = os.lstat(str(source))
        if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
            return None
        flags = (os.O_RDONLY | getattr(os, 'O_CLOEXEC', 0)
                 | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
        descriptor = os.open(str(source), flags)
        opened = os.fstat(descriptor)
        if (not stat.S_ISREG(opened.st_mode)
                or (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino)
                or opened.st_size > READ_BOUND):
            return None
        chunks = []
        total = 0
        while total <= READ_BOUND:
            block = os.read(descriptor, min(8192, READ_BOUND + 1 - total))
            if not block:
                break
            chunks.append(block)
            total += len(block)
        if total > READ_BOUND:
            return None
        return b''.join(chunks).decode('utf-8', errors='replace')
    except (OSError, TypeError, ValueError):
        return None
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass


def installed_marker_is_present(installed_marker_path=INSTALLED_MARKER_ABSOLUTE_PATH):
    """Any installed marker at the fixed path vetoes live mode, including a
    symlink planted there, which is never followed."""
    try:
        os.lstat(str(installed_marker_path))
        return True
    except FileNotFoundError:
        return False
    except (OSError, TypeError, ValueError):
        return True


def detect(cmdline_path=KERNEL_CMDLINE_PATH, mounts_path=MOUNTS_PATH,
           installed_marker_path=INSTALLED_MARKER_ABSOLUTE_PATH,
           live_medium_probe=medium_evidence, mountinfo_path=None):
    """Read fixed boot, mount and installed-marker evidence; never use host paths for fixtures."""
    if mountinfo_path is None and cmdline_path == KERNEL_CMDLINE_PATH \
            and mounts_path == MOUNTS_PATH:
        mountinfo_path = MOUNTINFO_PATH
    mountinfo = (read_bounded_text(mountinfo_path)
                 if mountinfo_path is not None else None)
    return decide(cmdline=read_bounded_text(cmdline_path),
                  mounts=read_bounded_text(mounts_path),
                  mountinfo_text=mountinfo, require_mountinfo=True,
                  installed_marker_present=installed_marker_is_present(installed_marker_path),
                  live_medium_probe=live_medium_probe)


def check_live_session(cmdline_path=KERNEL_CMDLINE_PATH, mounts_path=MOUNTS_PATH,
                       installed_marker_path=INSTALLED_MARKER_ABSOLUTE_PATH,
                       mountinfo_path=None):
    """Exit status for the fixed read-only predicate.

    Zero means exactly one thing: live mode is positively verified. Every veto
    -- absent token, missing medium, ambiguous evidence, an installed marker --
    is a non-zero exit. Nothing is printed, because the predicate's whole
    contract is its exit status and it has no install side effect of any kind.
    """
    decision = detect(cmdline_path=cmdline_path, mounts_path=mounts_path,
                      installed_marker_path=installed_marker_path,
                      mountinfo_path=mountinfo_path)
    return 0 if decision.is_live else 1


# Deliberately closed, non-secret categories. Raw reasons can contain mount paths
# and must not be forwarded into a desktop authentication dialog or journal.
DENIAL_CODES = (
    'installed-marker', 'no-live-token', 'kernel-evidence', 'mount-evidence',
    'namespace-metadata', 'namespace-mismatch', 'medium-unreadable',
    'medium-missing', 'medium-ambiguous', 'unverified',
)


def denial_code(decision):
    if getattr(decision, 'is_live', False):
        return None
    reasons = getattr(decision, 'reasons', ())
    reason = reasons[0] if reasons and isinstance(reasons[0], str) else ''
    prefixes = (
        ('the installed-system marker is present', 'installed-marker'),
        ('no exact boot=live kernel field', 'no-live-token'),
        ('the kernel command line is unreadable', 'kernel-evidence'),
        ('the mount table is unreadable', 'mount-evidence'),
        ('the kernel mount namespace metadata is unreadable', 'namespace-metadata'),
        ('the kernel mount tables disagree', 'namespace-mismatch'),
        ('live medium evidence is a symlink or unreadable', 'medium-unreadable'),
        ('boot=live was requested but no mounted medium', 'medium-missing'),
        ('more than one live medium is mounted', 'medium-ambiguous'),
    )
    return next((code for prefix, code in prefixes if reason.startswith(prefix)), 'unverified')


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv:
        # The predicate accepts no argument at all: never a path, a command or
        # shell input. Refusing is the only safe answer to extra argv.
        sys.stderr.write('live-session-check accepts no arguments\n')
        return 2
    decision = detect()
    if decision.is_live:
        return 0
    # polkit.spawn captures helper stderr when reporting failure. This identifies
    # the failed predicate category without publishing mount paths or credentials.
    sys.stderr.write('HERIZON_LIVE_DENIED=' + denial_code(decision) + '\n')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
