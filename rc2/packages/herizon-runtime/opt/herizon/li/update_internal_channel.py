"""Root-controlled, fixed-path internal cohort delivery; never a trust bypass.

The opt-in file is installed only by an authorized administrator. No request,
environment variable, user setting, URI or replacement key can select a channel.
These hashes bind a complete internal cohort before APT runs; APT must still
verify the original archive key, signature, expiry and its complete candidate.
The source-manifest digest is administrator-declared metadata: this consumer
does not prove a build's authorship or independently verify its source tree.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import stat
from dataclasses import dataclass

PROFILE_PATH = '/etc/herizon/internal-update-profile.json'
REPOSITORY_PATH = '/var/lib/herizon/internal-update/repository'
INTERNAL_CHANNEL = 'file:/var/lib/herizon/internal-update/repository/'
ARCHIVE_KEY_PATH = '/usr/share/keyrings/herizon-archive-keyring.asc'
ARCHIVE_KEY_SHA256 = 'edfdb1e4da9536ee9b5ffde4055cc932cf4159968e7f7b3321a1572d77d7e314'
PACKAGES = ('herizon-runtime', 'herizon-system', 'herizon-development-tools', 'herizon-cybersecurity-tools')
INDEX = 'dists/trixie/main/binary-amd64/Packages'
METADATA = frozenset((INDEX, INDEX+'.gz', 'dists/trixie/Release', 'dists/trixie/Release.gpg', 'dists/trixie/InRelease'))
MAX_INDEX = 4*1024*1024
# Native semantic/grounded weights make the measured runtime DEB > 550 MiB.
# Package bytes are streamed, never retained; metadata keeps its smaller bound.
MAX_PACKAGE = 1024*1024*1024
SHA256 = re.compile(r'[0-9a-f]{64}\Z')
VERSION = re.compile(r'[0-9][A-Za-z0-9.+~:-]{0,79}\Z')


class ChannelError(ValueError):
    pass


@dataclass(frozen=True)
class InternalSnapshot:
    version: str
    source_manifest_sha256: str
    profile_sha256: str
    files: tuple[tuple[str, str], ...]
    channel: str = INTERNAL_CHANNEL
    signature_verified: bool = False
    install_authority: bool = False
    source_provenance_verified: bool = False


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ChannelError('Duplicate internal profile key')
        result[key] = value
    return result


def _directory_ok(info, expected_uid):
    # Root-owned sticky temporary directories support isolated local fixtures;
    # every child still has to be root/service-owned with no outside writer.
    sticky = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
    return (stat.S_ISDIR(info.st_mode) and info.st_uid in (0, expected_uid)
            and (not info.st_mode & 0o022 or sticky))


def _secure_file(path, *, expected_uid, max_bytes, retain=True):
    if not isinstance(path, str) or not path.startswith('/') or '\x00' in path:
        raise ChannelError('Invalid internal path')
    parts = path.split('/')[1:]
    if not parts or any(part in ('', '.', '..') for part in parts):
        raise ChannelError('Noncanonical internal path')
    directory = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    fd = None
    try:
        for component in parts[:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                            dir_fd=directory)
            os.close(directory)
            directory = child
            if not _directory_ok(os.fstat(directory), expected_uid):
                raise ChannelError('Internal path has an untrusted writable directory')
        # A nonregular leaf must reach fstat without waiting for a FIFO writer.
        # O_NONBLOCK has no effect on the regular files accepted below.
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC,
                     dir_fd=directory)
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != expected_uid
                or before.st_mode & 0o022 or before.st_nlink != 1 or before.st_size > max_bytes):
            raise ChannelError('Internal file ownership, mode, type, links or size is invalid')
        digest = hashlib.sha256()
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, min(1024*1024, max_bytes+1-total))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ChannelError('Internal file exceeded its bound')
            digest.update(chunk)
            if retain:
                chunks.append(chunk)
        after = os.fstat(fd)
        identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
        if identity(before) != identity(after) or total != before.st_size:
            raise ChannelError('Internal file changed while being read')
        current = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
        if identity(current) != identity(after):
            raise ChannelError('Internal file path changed while being read')
        return digest.hexdigest(), b''.join(chunks) if retain else b'', total
    except OSError as exc:
        raise ChannelError('Internal material cannot be opened safely') from exc
    finally:
        os.close(directory)
        if fd is not None:
            os.close(fd)


def _validate_index(raw, version, inventory, sizes):
    try:
        text = raw.decode('utf-8', errors='strict')
    except UnicodeError as exc:
        raise ChannelError('Internal Packages index is not UTF8') from exc
    found = set()
    fields_needed = {'Package', 'Version', 'Architecture', 'Filename', 'Size', 'SHA256'}
    for stanza in re.split(r'\n[ \t]*\n', text):
        if not stanza.strip():
            continue
        fields = {}
        for line in stanza.splitlines():
            if not line or line[0].isspace() or ':' not in line:
                continue
            key, value = line.split(':', 1)
            if key in fields_needed:
                if key in fields:
                    raise ChannelError('Duplicate Packages field')
                fields[key] = value.strip()
        if set(fields) != fields_needed:
            raise ChannelError('Incomplete internal package record')
        package = fields['Package']
        if package not in PACKAGES or package in found:
            raise ChannelError('Internal package cohort is extra or duplicated')
        arch = 'all' if package == 'herizon-runtime' else 'amd64'
        name = f'pool/main/{package}_{version}_{arch}.deb'
        if (fields['Version'] != version or fields['Architecture'] != arch
                or fields['Filename'] != name or fields['SHA256'] != inventory[name]
                or fields['Size'] != str(sizes[name])):
            raise ChannelError('Internal Packages metadata differs from the pinned cohort')
        found.add(package)
    if found != set(PACKAGES):
        raise ChannelError('Internal package cohort is incomplete')


def load_profile(*, expected_uid=0):
    """Return None only for an absent opt-in. Existing invalid material refuses."""
    try:
        os.lstat(PROFILE_PATH)
    except FileNotFoundError:
        return None
    profile_hash, raw, size = _secure_file(PROFILE_PATH, expected_uid=expected_uid, max_bytes=65536)
    try:
        document = json.loads(raw.decode('utf-8', errors='strict'), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError) as exc:
        raise ChannelError('Invalid internal profile JSON') from exc
    required = {'schema', 'version', 'source_manifest_sha256', 'files'}
    if not isinstance(document, dict) or set(document) != required or document['schema'] != 'herizon/internal-update-channel/v1':
        raise ChannelError('Invalid internal profile schema')
    version = document['version']
    if (not isinstance(version, str) or not VERSION.fullmatch(version)
            or not isinstance(document['source_manifest_sha256'], str)
            or not SHA256.fullmatch(document['source_manifest_sha256'])):
        raise ChannelError('Invalid internal version/source pin')
    inventory = document['files']
    expected = METADATA | {f'pool/main/{package}_{version}_{"all" if package == "herizon-runtime" else "amd64"}.deb' for package in PACKAGES}
    if (not isinstance(inventory, dict) or set(inventory) != expected
            or any(not isinstance(value, str) or not SHA256.fullmatch(value) for value in inventory.values())):
        raise ChannelError('Internal inventory must pin the exact four packages and repository metadata')
    key_hash, key_bytes, key_size = _secure_file(ARCHIVE_KEY_PATH, expected_uid=expected_uid, max_bytes=65536)
    if key_hash != ARCHIVE_KEY_SHA256:
        raise ChannelError('Installed archive key differs from the original pinned key')
    sizes = {}
    metadata = {}
    for name in sorted(expected):
        hashed, data, size = _secure_file(REPOSITORY_PATH+'/'+name, expected_uid=expected_uid,
                                        max_bytes=MAX_PACKAGE if name.endswith('.deb') else MAX_INDEX,
                                        retain=not name.endswith('.deb'))
        if hashed != inventory[name]:
            raise ChannelError('Internal repository bytes differ from their declared hash')
        sizes[name] = size
        if name in (INDEX, INDEX+'.gz'):
            metadata[name] = data
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(metadata[INDEX+'.gz'])) as handle:
            expanded = handle.read(MAX_INDEX+1)
        if len(expanded) > MAX_INDEX or expanded != metadata[INDEX]:
            raise ChannelError('Compressed internal index differs or exceeds its bound')
    except (OSError, EOFError) as exc:
        raise ChannelError('Invalid compressed internal index') from exc
    _validate_index(metadata[INDEX], version, inventory, sizes)
    return InternalSnapshot(version, document['source_manifest_sha256'], profile_hash, tuple(sorted(inventory.items())))


def verify_unchanged(snapshot, *, expected_uid=0):
    fresh = load_profile(expected_uid=expected_uid)
    if fresh is None or fresh != snapshot:
        raise ChannelError('Internal channel changed during the update request')
    return True
