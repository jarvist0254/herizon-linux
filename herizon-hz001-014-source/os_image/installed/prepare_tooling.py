"""Fetch explicit publisher releases, verify hashes, and package fixed binaries."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
from urllib.parse import urlparse
import tarfile
import urllib.request
import zipfile

from os_image.installed.package_system import _deb

_HERIZON_LICENSE_SHA256 = '4f69a33064c50186e046b435bfce49f44a19b29ee6eb5fc3ed900a0b144ceaf6'
_HERIZON_LICENSE_BYTES = 1098


def _read_herizon_license(path):
    if path is None:
        raise ValueError('Explicit --herizon-license path is required')
    candidate = Path(path)
    if candidate.is_symlink():
        raise ValueError('Herizon license path cannot be a symlink')
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise ValueError('Pinned Herizon license file is unavailable') from exc
    if not resolved.is_file():
        raise ValueError('Pinned Herizon license path must be a regular file')
    payload = resolved.read_bytes()
    if len(payload) != _HERIZON_LICENSE_BYTES or hashlib.sha256(payload).hexdigest() != _HERIZON_LICENSE_SHA256:
        raise ValueError('Pinned Herizon license bytes or SHA-256 mismatch')
    return payload


def _verified_cache_path(path):
    candidate = Path(os.path.abspath(path))
    for component in (candidate, *candidate.parents):
        if component.is_symlink():
            raise ValueError('Publisher cache path contains a symlink')
    if not candidate.parent.is_dir():
        raise ValueError('Publisher cache parent must be a directory')
    if candidate.exists() and not candidate.is_file():
        raise ValueError('Publisher cache destination must be a regular file')
    return candidate


def _file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def read_binaries(path, names):
    result = {}
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            for member in archive.infolist():
                if member.filename in names and not member.is_dir():
                    if member.file_size > 300_000_000 or (member.external_attr >> 16) & 0o170000 == 0o120000:
                        raise ValueError('Unsafe release binary')
                    result[member.filename] = archive.read(member)
    else:
        with tarfile.open(path) as archive:
            for member in archive:
                name = Path(member.name).name
                if name in names:
                    if not member.isfile() or '..' in Path(member.name).parts or member.size > 300_000_000 or name in result:
                        raise ValueError('Unsafe release binary')
                    result[name] = archive.extractfile(member).read()
    if set(result) != set(names) or any(not value.startswith(b'\x7fELF') for value in result.values()):
        raise ValueError('Missing Linux executable in publisher archive')
    return result


def download(url, destination, digest=None):
    if urlparse(url).scheme != 'https' or urlparse(url).hostname not in {'github.com', 'raw.githubusercontent.com'}:
        raise ValueError('Publisher HTTPS URL required')
    destination = _verified_cache_path(destination)
    if destination.is_symlink():
        raise ValueError('Publisher cache destination cannot be a symlink')
    legacy_temporary = destination.with_suffix('.part')
    if legacy_temporary.exists() or legacy_temporary.is_symlink():
        raise ValueError('Publisher cache temporary path already exists or is unsafe')
    if destination.exists():
        if digest and _file_sha256(destination) != digest:
            raise ValueError('Publisher release hash mismatch')
        return destination

    temporary = destination.parent / f'.{destination.name}.{secrets.token_hex(16)}.part'
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, 'O_NOFOLLOW'):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(temporary, flags, 0o600)
    except FileExistsError as exc:
        raise ValueError('Publisher cache temporary path already exists or is unsafe') from exc
    original_stat = os.fstat(fd)
    identity = (original_stat.st_dev, original_stat.st_ino)
    fd_open = True
    try:
        request = urllib.request.Request(url, headers={'User-Agent': 'Herizon-release-builder'})
        with urllib.request.urlopen(request, timeout=60) as response:
            stream = os.fdopen(fd, 'wb')
            fd_open = False
            byte_count = 0
            content_digest = hashlib.sha256()
            with stream:
                while data := response.read(1024 * 1024):
                    byte_count += len(data)
                    content_digest.update(data)
                    stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        if digest and content_digest.hexdigest() != digest:
            raise ValueError('Publisher release hash mismatch')
        temp_stat = os.stat(temporary, follow_symlinks=False)
        if not stat.S_ISREG(temp_stat.st_mode):
            raise ValueError('Publisher cache temporary path was replaced')
        if (temp_stat.st_dev, temp_stat.st_ino) != identity or temp_stat.st_size != byte_count:
            raise ValueError('Publisher cache temporary path was replaced')
        destination = _verified_cache_path(destination)
        if destination.is_symlink():
            raise ValueError('Publisher cache destination cannot be a symlink')
        os.replace(temporary, destination)
        promoted_stat = os.stat(destination, follow_symlinks=False)
        if not stat.S_ISREG(promoted_stat.st_mode) or (promoted_stat.st_dev, promoted_stat.st_ino) != identity:
            raise ValueError('Publisher cache destination changed during atomic promotion')
        return destination
    finally:
        if fd_open:
            os.close(fd)
        try:
            temp_stat = os.stat(temporary, follow_symlinks=False)
            if (temp_stat.st_dev, temp_stat.st_ino) == identity:
                os.unlink(temporary)
        except FileNotFoundError:
            pass


def _safe_doc_path(value):
    if not isinstance(value, str) or not value or value.startswith('/') or '\\' in value:
        raise ValueError('Invalid tooling evidence path')
    parts = Path(value).parts
    if any(part in {'', '.', '..'} for part in parts):
        raise ValueError('Invalid tooling evidence path')
    return value


def _verify_publisher_checksum(sidecar, filename, expected_digest):
    text = sidecar.read_text(encoding='utf-8', errors='strict')
    matches = re.findall(r'^\s*([a-fA-F0-9]{64})\s+\*?' + re.escape(filename) + r'\s*$', text, re.MULTILINE)
    if len(matches) != 1 or matches[0].lower() != expected_digest.lower():
        raise ValueError('Publisher checksum sidecar does not match the locked asset')


def _extract_source_notice(archive_path, member_name, expected_digest):
    if not isinstance(member_name, str) or member_name.startswith('/') or '\\' in member_name or '..' in Path(member_name).parts:
        raise ValueError('Invalid source notice path')
    with tarfile.open(archive_path, 'r:gz') as archive:
        matches = [member for member in archive.getmembers() if member.name == member_name]
        if len(matches) != 1 or not matches[0].isfile() or matches[0].size > 10_000_000:
            raise ValueError('Missing or unsafe source notice file')
        payload = archive.extractfile(matches[0]).read()
    if hashlib.sha256(payload).hexdigest() != expected_digest:
        raise ValueError('Source notice hash mismatch')
    return payload



_NOTICE_BUNDLE_MAX_BYTES = 10_000_000
_NOTICE_BUNDLE_MAX_MEMBERS = 10_000
_NOTICE_BUNDLE_MAX_MEMBER_BYTES = 16_000_000
_NOTICE_BUNDLE_MAX_EXPANDED_BYTES = 100_000_000


def _safe_notice_member(name, tool_name):
    if not isinstance(name, str) or not name or '\\' in name or name.startswith('/') or ':' in name:
        raise ValueError('unsafe notice bundle member path')
    parts = name.split('/')
    if parts[0] != tool_name or any(part in {'', '.', '..'} for part in parts):
        raise ValueError('unsafe notice bundle member path')
    return parts[1:]


def _read_dependency_notice_bundle(bundle_dir, tool_name, descriptor):
    if not isinstance(descriptor, dict):
        raise ValueError('Invalid dependency notice bundle lock entry')
    filename = descriptor.get('filename')
    if not isinstance(filename, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*\.zip', filename):
        raise ValueError('Invalid dependency notice bundle filename')
    if not re.fullmatch(r'[0-9a-f]{64}', descriptor.get('sha256', '')):
        raise ValueError('Locked dependency notice bundle SHA-256 required')
    if not isinstance(descriptor.get('bytes'), int) or descriptor['bytes'] < 1 or descriptor['bytes'] > _NOTICE_BUNDLE_MAX_BYTES:
        raise ValueError('Dependency notice bundle size is outside supported bounds')
    root = Path(bundle_dir) if bundle_dir is not None else None
    if root is None:
        raise ValueError('notice bundle directory is required')
    if root.is_symlink():
        raise ValueError('Dependency notice bundle directory cannot be a symlink')
    try:
        root = root.resolve(strict=True)
    except OSError as exc:
        raise ValueError('Dependency notice bundle directory is unavailable') from exc
    if not root.is_dir():
        raise ValueError('Dependency notice bundle path must be a directory')
    candidate = root / filename
    if candidate.is_symlink():
        raise ValueError('Dependency notice bundle file cannot be a symlink')
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise ValueError('Locked dependency notice bundle is missing') from exc
    if resolved.parent != root or not resolved.is_file():
        raise ValueError('Dependency notice bundle must be a regular file inside the supplied directory')
    if resolved.stat().st_size != descriptor['bytes']:
        raise ValueError('Dependency notice bundle byte count mismatch')
    digest = hashlib.sha256()
    with resolved.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    if digest.hexdigest() != descriptor['sha256']:
        raise ValueError('Dependency notice bundle hash mismatch')
    manifest_member = descriptor.get('manifest_member')
    _safe_notice_member(manifest_member, tool_name)
    if not re.fullmatch(r'[0-9a-f]{64}', descriptor.get('manifest_sha256', '')):
        raise ValueError('Locked dependency notice bundle manifest SHA-256 required')

    files = {}
    seen = set()
    total_size = 0
    try:
        with zipfile.ZipFile(resolved) as archive:
            infos = archive.infolist()
            if len(infos) > _NOTICE_BUNDLE_MAX_MEMBERS:
                raise ValueError('Dependency notice bundle contains too many entries')
            for info in infos:
                if info.is_dir():
                    _safe_notice_member(info.filename.rstrip('/'), tool_name)
                    continue
                parts = _safe_notice_member(info.filename, tool_name)
                key = info.filename.casefold()
                if key in seen:
                    raise ValueError('Dependency notice bundle has duplicate member paths')
                seen.add(key)
                file_type = (info.external_attr >> 16) & 0o170000
                if file_type == 0o120000:
                    raise ValueError('Dependency notice bundle contains a symlink')
                if file_type not in {0, 0o100000} or info.file_size < 0 or info.file_size > _NOTICE_BUNDLE_MAX_MEMBER_BYTES:
                    raise ValueError('Dependency notice bundle member exceeds safe size bounds')
                total_size += info.file_size
                if total_size > _NOTICE_BUNDLE_MAX_EXPANDED_BYTES:
                    raise ValueError('Dependency notice bundle expands beyond safe size bounds')
                payload = archive.read(info)
                if len(payload) != info.file_size:
                    raise ValueError('Dependency notice bundle member size mismatch')
                files[info.filename] = (parts, payload)
    except zipfile.BadZipFile as exc:
        raise ValueError('Dependency notice bundle is not a valid ZIP archive') from exc

    manifest_data = files.get(manifest_member)
    if manifest_data is None:
        raise ValueError('Dependency notice bundle manifest is missing')
    manifest_bytes = manifest_data[1]
    if hashlib.sha256(manifest_bytes).hexdigest() != descriptor['manifest_sha256']:
        raise ValueError('Dependency notice bundle manifest hash mismatch')
    try:
        manifest = json.loads(manifest_bytes.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError('Dependency notice bundle manifest must be UTF-8 JSON') from exc
    if not isinstance(manifest, dict) or manifest.get('tool') != tool_name:
        raise ValueError('Dependency notice bundle manifest tool mismatch')
    serialized = manifest_bytes.decode('utf-8', 'strict')
    if re.search(r'(?:[A-Za-z]:\\(?:Users|tmp)\\|/(?:home|tmp)/[^/\\s]+)', serialized, re.IGNORECASE):
        raise ValueError('Dependency notice bundle manifest includes a private local path')
    component_count = manifest.get('component_count', manifest.get('module_count', manifest.get('registry_package_count')))
    document_count = manifest.get('document_count', manifest.get('license_document_count'))
    if document_count is None and isinstance(manifest.get('packages'), list):
        document_count = sum(len(item.get('license_docs', [])) for item in manifest['packages'] if isinstance(item, dict))
    if component_count != descriptor.get('component_count') or document_count != descriptor.get('document_count'):
        raise ValueError('Dependency notice bundle manifest counts disagree with lock')

    installed = {}
    for member, (parts, payload) in files.items():
        relative = '/'.join(parts)
        if relative in {'DEPENDENCY-INDEX.json', 'DEPENDENCY-NOTICE-MANIFEST.json', 'SPDX-TEXT-MANIFEST.json'}:
            destination = f'{tool_name}/THIRD-PARTY/{relative}'
        elif relative.startswith('SPDX-license-texts-v'):
            destination = f'{tool_name}/THIRD-PARTY/{relative}'
        else:
            destination = f'{tool_name}/THIRD-PARTY/components/{relative}'
        if destination in installed:
            raise ValueError('Dependency notice bundle maps duplicate installed paths')
        installed[destination] = (payload, 0o644)
    record = {
        'filename': filename, 'bytes': descriptor['bytes'], 'sha256': descriptor['sha256'],
        'sha256_status': 'VERIFIED', 'manifest_member': manifest_member,
        'manifest_sha256': descriptor['manifest_sha256'], 'manifest_sha256_status': 'VERIFIED',
        'component_count': component_count, 'document_count': document_count,
        'installed_file_count': len(installed), 'coverage_status': descriptor.get('status', 'SOURCE_NOTICE_BUNDLE_HASH_VERIFIED'),
        'note': 'Hash-pinned readable component notices and public manifest are included. The pinned graph may be a build-info/Cargo.lock superset and is not proof of exact compiled binary linkage or reproducible compilation.'
    }
    return installed, record

def prepare(lock, cache, output, version, dependency_notice_bundle_dir=None, herizon_license=None):
    lock = json.loads(Path(lock).read_text())
    if lock.get('schema') != 'herizon-tooling-v1' or lock.get('architecture') != 'amd64':
        raise ValueError('Unsupported tooling lock')
    project_license = _read_herizon_license(herizon_license)
    cache, output = Path(cache), Path(output)
    cache.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    packages = {pack: {} for pack in ('development', 'cybersecurity')}
    for tool in lock['tools']:
        if tool['pack'] not in packages or not re.fullmatch('[0-9a-f]{64}', tool['sha256']):
            raise ValueError('Invalid tooling entry')
        bundle_files = {}
        dependency_notice_bundle_record = None
        bundle_descriptor = tool.get('source', {}).get('dependency_notice_bundle')
        if bundle_descriptor is not None:
            bundle_files, dependency_notice_bundle_record = _read_dependency_notice_bundle(
                dependency_notice_bundle_dir, tool['name'], bundle_descriptor
            )
        prefix = f"https://github.com/{tool['repository']}/releases/download/"
        if not tool['url'].startswith(prefix) or not tool['license_url'].startswith(f"https://raw.githubusercontent.com/{tool['repository']}/"):
            raise ValueError('Release and license must belong to the declared publisher')
        archive_name = tool['url'].rsplit('/', 1)[1]
        archive = download(tool['url'], cache / archive_name, tool['sha256'])
        if not re.fullmatch('[0-9a-f]{64}', tool.get('license_sha256', '')):
            raise ValueError('Locked publisher license SHA-256 required')
        for name, data in read_binaries(archive, tool['binaries']).items():
            packages[tool['pack']][f'usr/bin/{name}'] = (data, 0o755)
        license_path = download(tool['license_url'], cache / f"{tool['name']}-{tool['version']}-LICENSE", tool['license_sha256'])
        if len(license_path.read_bytes()) < 500:
            raise ValueError('Missing publisher license notice')
        tool_doc = f"usr/share/doc/herizon-{tool['pack']}-tools/{tool['name']}"
        packages[tool['pack']][f"{tool_doc}/LICENSE"] = (license_path.read_bytes(), 0o644)

        source = tool.get('source')
        if not isinstance(source, dict) or not re.fullmatch('[0-9a-f]{64}', source.get('archive_sha256', '')):
            raise ValueError('Locked publisher source archive SHA-256 required')
        source_prefix = f"https://github.com/{tool['repository']}/archive/refs/tags/"
        if not source.get('url', '').startswith(source_prefix) or not source['url'].endswith('.tar.gz'):
            raise ValueError('Source archive must belong to the declared publisher tag')
        source_name = f"{tool['name']}-{tool['version']}-source.tar.gz"
        source_archive = download(source['url'], cache / source_name, source['archive_sha256'])
        companion_source_path = f"sources/{source_name}"
        companion = output / companion_source_path
        companion.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_archive, companion)
        source_notices = []
        for notice in source.get('notice_files', []):
            if not isinstance(notice, dict) or not re.fullmatch('[0-9a-f]{64}', notice.get('sha256', '')):
                raise ValueError('Locked source notice SHA-256 required')
            notice_path = _safe_doc_path(notice.get('package_path'))
            payload = _extract_source_notice(source_archive, notice['path'], notice['sha256'])
            installed_path = f"{tool_doc}/THIRD-PARTY/{notice_path}"
            packages[tool['pack']][installed_path] = (payload, 0o644)
            source_notices.append({
                'path': notice['path'], 'package_path': installed_path,
                'sha256': notice['sha256'], 'sha256_status': 'VERIFIED_IN_LOCKED_SOURCE_ARCHIVE',
                'kind': notice.get('kind', 'license-or-notice'),
            })
        dependency_notices = []
        for notice in source.get('dependency_notices', []):
            if not isinstance(notice, dict) or not re.fullmatch('[0-9a-f]{64}', notice.get('sha256', '')):
                raise ValueError('Locked dependency notice SHA-256 required')
            repository = notice.get('repository', '')
            revision = notice.get('revision', '')
            if (not isinstance(repository, str) or not isinstance(revision, str)
                    or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository)
                    or not re.fullmatch(r'[A-Za-z0-9_.-]+', revision)):
                raise ValueError('Dependency notice requires a pinned repository and revision')
            url_prefix = f'https://raw.githubusercontent.com/{repository}/{revision}/'
            if not notice.get('url', '').startswith(url_prefix):
                raise ValueError('Dependency notice URL must match the declared dependency repository and revision')
            relative = _safe_doc_path(notice.get('package_path'))
            artifact = download(notice['url'], cache / f"{tool['name']}-dependency-{relative.replace('/', '-')}", notice['sha256'])
            installed_path = f"{tool_doc}/THIRD-PARTY/{relative}"
            if installed_path in packages[tool['pack']]:
                raise ValueError('Duplicate dependency notice package path')
            packages[tool['pack']][installed_path] = (artifact.read_bytes(), 0o644)
            dependency_notices.append({
                'component': notice.get('component'), 'version': notice.get('version'),
                'kind': notice.get('kind', 'license-or-notice'),
                'license_status': notice.get('license_status', 'PRESENT_NOT_CLASSIFIED'),
                'license': notice.get('license'),
                'license_grant_basis': notice.get('license_grant_basis'),
                'canonical_text_is_upstream_license_file': notice.get('canonical_text_is_upstream_license_file'),
                'canonical_license_text_package_path': notice.get('canonical_license_text_package_path'),
                'copyright_holder_status': notice.get('copyright_holder_status'),
                'path': relative, 'url': notice['url'], 'repository': repository,
                'revision': revision, 'sha256': notice['sha256'], 'sha256_status': 'VERIFIED',
            })

        for relative, payload in bundle_files.items():
            destination = f"{tool_doc}/{relative.split('/', 1)[1]}"
            if destination in packages[tool['pack']]:
                raise ValueError('Dependency notice bundle collides with an installed package path')
            packages[tool['pack']][destination] = payload

        packages[tool['pack']][f"{tool_doc}/SOURCE-OFFER.json"] = (
            json.dumps({
                'companion_source_path': companion_source_path,
                'source_archive_url': source['url'],
                'source_archive_sha256': source['archive_sha256'],
                'source_archive_status': 'VERIFIED',
                'release_bundle_status': 'BUILDER_SIDE_CAR_RELEASE_ASSEMBLY_NOT_CHECKED',
                'correspondence_status': 'TAG_SOURCE_SNAPSHOT_NOT_REPRODUCIBLY_BUILT',
                'note': 'The builder emitted the exact publisher tag source archive as a separate sidecar at companion_source_path. Release assembly must retain the sidecar. Source hash matches the reviewed lock; binary reproducibility/build correspondence is not established.',
            }, indent=2, sort_keys=True).encode() + b'\n', 0o644
        )

        checksum = tool.get('publisher_checksum')
        if not isinstance(checksum, dict) or not re.fullmatch('[0-9a-f]{64}', checksum.get('sha256', '')):
            raise ValueError('Locked publisher checksum sidecar required')
        if not checksum.get('url', '').startswith(prefix):
            raise ValueError('Publisher checksum must belong to the declared release')
        sidecar = download(checksum['url'], cache / f"{tool['name']}-{tool['version']}-publisher-checksum.txt", checksum['sha256'])
        _verify_publisher_checksum(sidecar, checksum.get('filename', archive_name), tool['sha256'])
        packages[tool['pack']][f"{tool_doc}/{archive_name}.sha256"] = (sidecar.read_bytes(), 0o644)

        evidence_records = []
        for evidence in tool.get('evidence_artifacts', []):
            if not isinstance(evidence, dict) or not re.fullmatch('[0-9a-f]{64}', evidence.get('sha256', '')):
                raise ValueError('Locked evidence artifact SHA-256 required')
            if not evidence.get('url', '').startswith(prefix):
                raise ValueError('Publisher evidence must belong to the declared release')
            relative = _safe_doc_path(evidence.get('path'))
            artifact = download(evidence['url'], cache / f"{tool['name']}-{relative.replace('/', '-')}", evidence['sha256'])
            destination = f"{tool_doc}/{relative}"
            packages[tool['pack']][destination] = (artifact.read_bytes(), 0o644)
            evidence_records.append({
                'role': evidence['role'], 'path': relative, 'url': evidence['url'],
                'sha256': evidence['sha256'], 'sha256_status': 'VERIFIED',
                'status': evidence.get('status', 'PRESENT_NOT_VERIFIED'),
            })

        packages[tool['pack']][f"{tool_doc}/publisher-provenance.json"] = (
            json.dumps({
                'schema': 'herizon-publisher-provenance-v1',
                'name': tool['name'], 'version': tool['version'],
                'repository': tool['repository'], 'release_url': tool.get('release_url'),
                'release_asset': {
                    'url': tool['url'], 'filename': archive_name,
                    'sha256': tool['sha256'], 'sha256_status': 'VERIFIED',
                },
                'publisher_checksum': {
                    'url': checksum['url'], 'sha256': checksum['sha256'],
                    'content_status': 'MATCHES_LOCKED_ASSET',
                },
                'license': {
                    'expression_or_label': tool['license'], 'url': tool['license_url'],
                    'sha256': tool['license_sha256'], 'sha256_status': 'VERIFIED',
                    'notice_path': f"{tool_doc}/LICENSE",
                    'coverage_note': 'Publisher top-level license is included. A separately hash-pinned source-derived dependency notice bundle is included when declared; its build-info/Cargo.lock graph may be a superset, and it does not prove the exact compiled component set or publisher binary correspondence.',
                },
                'source': {
                    **tool.get('source', {}),
                    'status': 'VERIFIED_TAG_ARCHIVE_NOT_BUILD_REPRODUCED',
                    'archive_sha256_status': 'VERIFIED',
                    'companion_source_path': companion_source_path,
                    'notice_files': source_notices,
                    'dependency_notices': dependency_notices,
                    'dependency_notice_bundle': dependency_notice_bundle_record,
                    'note': 'The exact publisher tag source archive, selected source notices, and declared dependency notice bundle match reviewed SHA-256 locks. Bundle graph coverage is build-info/Cargo.lock based and may be a superset; exact linked component set and binary reproducibility are not established.',
                },
                'evidence_artifacts': evidence_records,
                'attestation': tool.get('attestation', {
                    'status': 'NOT_PROVIDED_OR_NOT_CHECKED',
                    'note': 'No cryptographic publisher signature/attestation verification is claimed.'
                }),
                'functional_status': 'NOT_CHECKED_ON_TARGET_LINUX',
            }, indent=2, sort_keys=True).encode() + b'\n', 0o644
        )
    built = []
    for pack, files in packages.items():
        name = f'herizon-{pack}-tools'
        selected = [entry for entry in lock['tools'] if entry['pack'] == pack]
        files[f'usr/share/doc/{name}/upstream-releases.json'] = (json.dumps(selected, indent=2).encode(), 0o644)
        files[f'usr/share/doc/{name}/DISTRIBUTION-NOTICE.txt'] = (
            b"Herizon includes third-party executables and publisher notices. See each tool's LICENSE and publisher-provenance.json. The included top-level license may not enumerate every embedded component. Review component-level notices and corresponding-source obligations before redistribution. Listed source references and attestations are not independently verified unless the record explicitly says so.\n",
            0o644,
        )
        files[f'usr/share/doc/{name}/copyright'] = (project_license, 0o644)
        path = output / f'{name}_{version}_amd64.deb'
        _deb(path, name, version, files, 'libc6 (>= 2.36)', architecture='amd64')
        built.append(path)
    return built


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--lock', type=Path, required=True)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--dependency-notice-bundle-dir', type=Path)
    parser.add_argument('--herizon-license', type=Path, required=True)
    args = parser.parse_args()
    for package in prepare(args.lock, args.cache, args.output, args.version, args.dependency_notice_bundle_dir, args.herizon_license):
        print(package)
