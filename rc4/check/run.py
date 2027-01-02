#!/usr/bin/env python3
"""Stage pinned RC4 tests and run them in an unprivileged, offline Linux sandbox."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
SELECTION_SHA256 = '0ac02831e4bbe049f47b4628235d6d8ef5b4f6b957dd1ce9e18b594c18b22370'
MAX_FILE = 64 * 1024 * 1024
HEX = re.compile(r'[0-9a-f]{64}\Z')
NAME = re.compile(r'test_[a-zA-Z0-9_]+\.py\Z')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_regular(root, relative, maximum=MAX_FILE):
    """Read a bounded regular file; reject path traversal and symlinks."""
    require(isinstance(relative, str) and '\\' not in relative, 'invalid path')
    parts = PurePosixPath(relative).parts
    require(parts and not relative.startswith('/') and all(p not in ('.', '..', '') for p in parts)
            and '/'.join(parts) == relative, 'invalid path')
    root = Path(root)
    require(not root.is_symlink() and root.is_dir(), 'input root')
    path = root
    for part in parts:
        path = path / part
        require(not path.is_symlink(), 'symbolic input')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0)
    fd = os.open(str(path), flags)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_size <= maximum, 'input type or size')
        with os.fdopen(fd, 'rb') as stream:
            fd = -1
            data = stream.read(maximum + 1)
            after = os.fstat(stream.fileno())
        identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
        require(len(data) == before.st_size and identity(before) == identity(after), 'input changed')
        return data
    finally:
        if fd != -1:
            os.close(fd)


def selection():
    data = read_regular(HERE, 'selection.json', 100_000)
    require(digest(data) == SELECTION_SHA256, 'selection digest differs')
    value = json.loads(data)
    require(value.get('schema') == 'rc4-public-tests-v1' and HEX.fullmatch(value.get('source_manifest_sha256', '')),
            'invalid selection metadata')
    tests = value.get('tests')
    require(isinstance(tests, dict) and len(tests) == 23 and
            all(NAME.fullmatch(k) and HEX.fullmatch(v) for k, v in tests.items()), 'invalid test selection')
    return value


def source_members(data):
    try:
        lines = data.decode('ascii').splitlines(keepends=True)
    except UnicodeError:
        raise ValueError('invalid source manifest') from None
    rows = {}
    for line in lines:
        match = re.fullmatch(r'([0-9a-f]{64})  ([^\r\n]+)\n', line)
        require(match is not None, 'invalid source manifest row')
        sha, name = match.groups()
        require(name not in rows, 'duplicate source manifest row')
        rows[name] = sha
    require(len(rows) == 406 and list(rows) == sorted(rows), 'source manifest order or count')
    chosen = {name: sha for name, sha in rows.items() if name.startswith(('src/', 'tools/'))}
    require(sum(name.startswith('src/') for name in chosen) == 348 and
            sum(name.startswith('tools/') for name in chosen) == 23, 'source selection count')
    return chosen


def stage(rc4, work, config):
    rc4 = Path(rc4)
    require(rc4.is_dir() and not rc4.is_symlink(), 'rc4 input directory')
    for name in ('.home', '.runtime', '.tmp'):
        (Path(work) / name).mkdir(mode=0o700)
    source = rc4 / 'source'
    tests = rc4 / 'tests'
    manifest = read_regular(source, 'SHA256SUMS', 1_000_000)
    require(digest(manifest) == config['source_manifest_sha256'], 'source manifest digest differs')
    items = source_members(manifest)
    # Only manifest-listed source files and the exact approved test modules are copied.
    for name, sha in items.items():
        data = read_regular(source, name)
        require(digest(data) == sha, 'source file digest differs: ' + name)
        target = Path(work).joinpath(*PurePosixPath(name).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    for name, sha in config['tests'].items():
        data = read_regular(tests, name, 2 * 1024 * 1024)
        require(digest(data) == sha, 'test file digest differs: ' + name)
        target = Path(work) / 'tests' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (Path(work) / 'suite.py').write_bytes(read_regular(HERE, 'suite.py', 100_000))
    return len(items), len(config['tests'])


def sandbox_command(work, tests, *, uid, gid, bwrap='/usr/bin/bwrap'):
    cmd = [bwrap, '--die-with-parent', '--new-session', '--unshare-all', '--uid', str(uid), '--gid', str(gid),
           '--cap-drop', 'ALL', '--clearenv', '--ro-bind', '/usr', '/usr', '--dir', '/etc',
           '--proc', '/proc', '--dev', '/dev', '--dir', '/run']
    for path in ('/bin', '/sbin', '/lib', '/lib64'):
        if os.path.islink(path):
            cmd += ['--symlink', os.readlink(path), path]
        elif os.path.isdir(path):
            cmd += ['--ro-bind', path, path]
    for path in ('/etc/ld.so.cache', '/etc/fonts'):
        if os.path.exists(path):
            cmd += ['--ro-bind', path, path]
    cmd += ['--bind', str(work), '/work', '--bind', str(Path(work) / '.tmp'), '/tmp', '--chdir', '/work',
            '--setenv', 'HOME', '/work/.home', '--setenv', 'XDG_RUNTIME_DIR', '/work/.runtime',
            '--setenv', 'XDG_CONFIG_HOME', '/work/.home/config', '--setenv', 'XDG_STATE_HOME', '/work/.home/state',
            '--setenv', 'XDG_CACHE_HOME', '/work/.home/cache', '--setenv', 'PATH', '/usr/bin:/bin',
            '--setenv', 'LANG', 'C.UTF-8', '--setenv', 'LC_ALL', 'C.UTF-8',
            '--setenv', 'QT_QPA_PLATFORM', 'offscreen', '--setenv', 'HF_HUB_OFFLINE', '1',
            '--setenv', 'TRANSFORMERS_OFFLINE', '1',
            '/usr/bin/python3', '-I', '-B', '/work/suite.py', *sorted(tests)]
    return cmd


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rc4', help='path to rc4/ containing source/ and tests/')
    args = parser.parse_args(argv)
    try:
        require(sys.platform == 'linux' and hasattr(os, 'geteuid') and os.geteuid() != 0,
                'run on Linux as an unprivileged user')
        require(Path('/usr/bin/python3').is_file() and Path('/usr/bin/bwrap').is_file(),
                'system Python 3 and bubblewrap are required')
        config = selection()
        with tempfile.TemporaryDirectory(prefix='herizon-rc4-tests-', dir='/tmp') as directory:
            work = Path(directory) / 'work'
            work.mkdir(mode=0o700)
            nsrc, ntest = stage(args.rc4, work, config)
            print('Verified and staged', nsrc, 'source/tool files and', ntest, 'test modules.', flush=True)
            cmd = sandbox_command(work, config['tests'], uid=os.getuid(), gid=os.getgid())
            result = subprocess.run(cmd, env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}, timeout=900)
            return result.returncode
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print('Refused:', str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
