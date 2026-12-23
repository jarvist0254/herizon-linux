"""Exact already-installed Python dependency identities, never archive authentication.

Only the fixed target's dpkg status supplies provider names. No environment,
argv, caller allowlist, Provides guess or non-installed state is authority.
"""
import os
import re
import stat

STATUS_SIZE_BOUND = 32 * 1024 * 1024
_NAME = re.compile(r'[a-z0-9][a-z0-9+.-]*\Z')
_VERSION = re.compile(r'[A-Za-z0-9.+:~\-]+\Z')
_ARCH = re.compile(r'[a-z0-9][a-z0-9-]*\Z')
_FIELD = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]*\Z')


def _refuse(reason):
    raise ValueError('installed Python dependency providers: ' + reason)


def _requirements(manifest):
    wanted = {}
    if not isinstance(manifest, dict) or not isinstance(manifest.get('packages'), list):
        return wanted  # the existing manifest validator diagnoses its shape
    for row in manifest['packages']:
        if not isinstance(row, dict) or row.get('source_kind') != 'python-plan':
            continue
        plan = row.get('python_plan')
        deps = plan.get('system_dependencies') if isinstance(plan, dict) else None
        if not isinstance(deps, list):
            _refuse('malformed Python dependency identities')
        for dep in deps:
            if not isinstance(dep, dict):
                _refuse('malformed Python dependency identity')
            values = tuple(dep.get(k) for k in ('package', 'version', 'architecture'))
            if any(not isinstance(v, str) for v in values):
                _refuse('malformed Python dependency identity')
            name, version, architecture = values
            if not (_NAME.fullmatch(name) and _VERSION.fullmatch(version) and _ARCH.fullmatch(architecture)):
                _refuse('malformed Python dependency identity')
            if name in wanted and wanted[name] != (version, architecture):
                _refuse('conflicting Python dependency identities')
            wanted[name] = (version, architecture)
    return wanted


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid)


def _stable(info):
    return _identity(info) + (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


def _trusted(info, *, directory=False):
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    return kind(info.st_mode) and info.st_uid == 0 and not stat.S_IMODE(info.st_mode) & 0o022


def _read_status(target_root):
    required = ('O_NOFOLLOW', 'O_DIRECTORY', 'O_NONBLOCK')
    if not all(getattr(os, flag, 0) for flag in required):
        _refuse('safe descriptor operations unavailable')
    root = '/' if target_root is None else os.fspath(target_root)
    if not isinstance(root, str) or not root.startswith('/') or '\x00' in root:
        _refuse('unverified target root')
    parts = root.split('/')
    if any(part in ('.', '..') for part in parts):
        _refuse('unverified target root')
    parts = [part for part in parts if part]
    dflags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_NONBLOCK | getattr(os, 'O_CLOEXEC', 0)
    fflags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, 'O_CLOEXEC', 0)
    chain = []
    fd = None
    try:
        first = os.open('/', dflags)
        chain.append((first, None, None, os.fstat(first), not parts))
        for index, part in enumerate(parts + ['var', 'lib', 'dpkg']):
            parent = chain[-1][0]
            child = os.open(part, dflags, dir_fd=parent)
            info = os.fstat(child)
            chain.append((child, parent, part, info, index >= len(parts)-1))
        for _, _, _, info, trusted in chain:
            if not stat.S_ISDIR(info.st_mode) or (trusted and not _trusted(info, directory=True)):
                _refuse('untrusted status directory')
        parent = chain[-1][0]
        found = os.stat('status', dir_fd=parent, follow_symlinks=False)
        if not _trusted(found) or not 0 < found.st_size <= STATUS_SIZE_BOUND:
            _refuse('untrusted or oversized status file')
        fd = os.open('status', fflags, dir_fd=parent)
        opened = os.fstat(fd)
        if not _trusted(opened) or _stable(opened) != _stable(found):
            _refuse('status identity changed while opening')
        def snapshot():
            chunks = []
            remaining = found.st_size + 1
            while remaining:
                block = os.read(fd, min(1024 * 1024, remaining))
                if not block:
                    break
                chunks.append(block)
                remaining -= len(block)
            return b''.join(chunks)

        body = snapshot()
        # Same-size writes can share a filesystem timestamp tick. Compare a
        # second bounded snapshot through this same held descriptor as well.
        os.lseek(fd, 0, os.SEEK_SET)
        repeated = snapshot()
        if (len(body) != found.st_size or repeated != body
                or _stable(os.fstat(fd)) != _stable(found)
                or _stable(os.stat('status', dir_fd=parent, follow_symlinks=False)) != _stable(found)):
            _refuse('status changed while reading')
        for held, ancestor, name, before, trusted in chain:
            after = os.fstat(held)
            if _identity(after) != _identity(before) or (trusted and not _trusted(after, directory=True)):
                _refuse('status directory changed while reading')
            if ancestor is not None and _identity(os.stat(name, dir_fd=ancestor, follow_symlinks=False)) != _identity(before):
                _refuse('status directory path changed while reading')
        return body
    except (OSError, TypeError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith('installed Python dependency providers:'):
            raise
        _refuse('status unavailable or unsafe')
    finally:
        if fd is not None:
            os.close(fd)
        for held, *_ in reversed(chain):
            os.close(held)


def _installed(body, wanted):
    try:
        text = body.decode('utf-8')
    except UnicodeDecodeError:
        _refuse('malformed status text')
    found = {}
    seen = set()
    for count, block in enumerate(text.split('\n\n')):
        if count > 50000:
            _refuse('status stanza limit exceeded')
        if not block.strip():
            continue
        fields = {}
        previous = None
        for line in block.splitlines():
            if line.startswith((' ', '\t')):
                if previous is None or previous in {'package', 'version', 'architecture', 'status'}:
                    _refuse('malformed status continuation')
                continue
            key, separator, value = line.partition(':')
            if not separator or not _FIELD.fullmatch(key):
                _refuse('malformed status field')
            key = key.lower()
            if key in fields or len(fields) >= 256:
                _refuse('malformed or duplicate status field')
            fields[key] = value.lstrip(' \t')
            previous = key
        package = fields.get('package')
        architecture = fields.get('architecture')
        if not package or not _NAME.fullmatch(package):
            _refuse('malformed status package')
        identity = (package, architecture)
        if identity in seen:
            _refuse('duplicate status package identity')
        seen.add(identity)
        if package in wanted and architecture == wanted[package][1]:
            version, arch = wanted[package]
            if (fields.get('version') != version or architecture != arch
                    or fields.get('status') != 'install ok installed'):
                _refuse('required exact provider is not installed')
            found[package] = (version, arch)
    if found != wanted:
        _refuse('required installed provider is missing')
    return set(found)


def installed_python_dependency_providers(manifest, *, target_root=None):
    """Return only exact already-installed dependencies of Python-plan records."""
    wanted = _requirements(manifest)
    return _installed(_read_status(target_root), wanted) if wanted else set()
