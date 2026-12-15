import io
import hashlib
import json
import tarfile
import zipfile
import warnings
from pathlib import Path
from unittest.mock import patch
import pytest


def test_deb_records_real_binary_architecture_and_rejects_invalid_version(tmp_path):
    from os_image.installed.package_system import _deb
    from tests.test_system_packages import read_deb
    path = tmp_path / 'tool.deb'
    _deb(path, 'herizon-development-tools', '1.2.0~rc1', {'usr/bin/uv': (b'ELF fixture', 0o755)}, 'libc6', architecture='amd64')
    with tarfile.open(fileobj=io.BytesIO(read_deb(path)['control.tar.xz'])) as archive:
        assert b'Architecture: amd64\n' in archive.extractfile('control').read()
    with pytest.raises(ValueError):
        _deb(tmp_path / 'bad.deb', 'herizon-development-tools', '1.0\nBad: yes', {}, 'libc6')


def test_tar_binary_rejects_symlink_instead_of_following_it(tmp_path):
    from os_image.installed.prepare_tooling import read_binaries
    path = tmp_path / 'unsafe.tar.gz'
    with tarfile.open(path, 'w:gz') as archive:
        link = tarfile.TarInfo('uv'); link.type = tarfile.SYMTYPE; link.linkname = '/etc/passwd'
        archive.addfile(link)
    with pytest.raises(ValueError):
        read_binaries(path, ['uv'])


def test_cached_archive_hash_mismatch_is_refused(tmp_path):
    from os_image.installed.prepare_tooling import download
    path = tmp_path / 'tampered.tar.gz'
    path.write_bytes(b'tampered')
    with pytest.raises(ValueError, match='hash mismatch'):
        download('https://github.com/astral-sh/uv/releases/download/example/file.tar.gz', path, '0' * 64)


def test_download_refuses_hostile_legacy_temp_symlink_without_touching_target(tmp_path):
    from os_image.installed.prepare_tooling import download

    cache = tmp_path / 'cache'
    cache.mkdir()
    target = tmp_path / 'outside-target'
    target.write_bytes(b'keep these bytes')
    destination = cache / 'uv-linux.tar.gz'
    hostile_temp = destination.with_suffix('.part')
    try:
        hostile_temp.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip('symlink creation is unavailable on this platform')

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *args): self.close()

    with patch('os_image.installed.prepare_tooling.urllib.request.urlopen', return_value=Response(b'publisher bytes')):
        with pytest.raises(ValueError, match='temporary path'):
            download('https://github.com/astral-sh/uv/releases/download/example/file.tar.gz', destination, '0' * 64)
    assert target.read_bytes() == b'keep these bytes'
    assert not destination.exists()


def test_download_refuses_hostile_random_temp_candidate_without_touching_target(tmp_path):
    from os_image.installed.prepare_tooling import download

    cache = tmp_path / 'cache'
    cache.mkdir()
    target = tmp_path / 'outside-target'
    target.write_bytes(b'keep these bytes')
    destination = cache / 'uv-linux.tar.gz'
    token = 'a' * 32
    hostile_temp = cache / f'.{destination.name}.{token}.part'
    try:
        hostile_temp.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip('symlink creation is unavailable on this platform')

    with patch('os_image.installed.prepare_tooling.secrets.token_hex', return_value=token):
        with pytest.raises(ValueError, match='temporary path'):
            download('https://github.com/astral-sh/uv/releases/download/example/file.tar.gz', destination, '0' * 64)
    assert target.read_bytes() == b'keep these bytes'
    assert not destination.exists()


def test_download_refuses_symlinked_destination_and_cache_ancestor(tmp_path):
    from os_image.installed.prepare_tooling import download

    target = tmp_path / 'target'
    target.write_bytes(b'keep')
    cache = tmp_path / 'cache'
    cache.mkdir()
    destination = cache / 'linked.tar.gz'
    try:
        destination.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip('symlink creation is unavailable on this platform')
    with pytest.raises(ValueError, match='symlink'):
        download('https://github.com/astral-sh/uv/releases/download/example/file.tar.gz', destination)
    destination.unlink()

    linked_cache = tmp_path / 'cache-link'
    try:
        linked_cache.symlink_to(cache, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('directory symlink creation is unavailable on this platform')
    with pytest.raises(ValueError, match='symlink'):
        download('https://github.com/astral-sh/uv/releases/download/example/file.tar.gz', linked_cache / 'new.tar.gz')
    assert target.read_bytes() == b'keep'


def _tooling_fixture(tmp_path):
    from tests.test_system_packages import read_deb

    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode='w:gz') as archive:
        for name in ('uv', 'uvx'):
            data = b'\x7fELF' + name.encode()
            member = tarfile.TarInfo('uv-x86_64-unknown-linux-gnu/' + name)
            member.size = len(data)
            member.mode = 0o755
            archive.addfile(member, io.BytesIO(data))
    binary = payload.getvalue()
    source_payload = io.BytesIO()
    with tarfile.open(fileobj=source_payload, mode='w:gz') as archive:
        notice = b'Fixture third-party notice and license text.\n' * 20
        member = tarfile.TarInfo('uv-1.0/THIRD_PARTY/LICENSE-fixture.txt')
        member.size = len(notice)
        archive.addfile(member, io.BytesIO(notice))
    source_archive = source_payload.getvalue()
    notice_hash = hashlib.sha256(notice).hexdigest()
    dependency_license = b"Copyright 2025 Fixture authors\n\nFixture MIT license text.\n" * 10
    dependency_license_url = 'https://raw.githubusercontent.com/example/dependency/v1/LICENSE'
    binary_name = 'uv-x86_64-unknown-linux-gnu.tar.gz'
    binary_hash = hashlib.sha256(binary).hexdigest()
    checksum = f'{binary_hash}  {binary_name}\n'.encode()
    license_bytes = b'MIT License\n' + b'notice text\n' * 80
    manifest = b'{"kind":"release-build-manifest","sbom":false}\n'
    sigstore = b'{"fixture":"signature-material-present-not-verified"}\n'
    artifacts = {
        'https://github.com/astral-sh/uv/releases/download/1.0/' + binary_name: binary,
        'https://raw.githubusercontent.com/astral-sh/uv/1.0/LICENSE-MIT': license_bytes,
        'https://github.com/astral-sh/uv/releases/download/1.0/' + binary_name + '.sha256': checksum,
        'https://github.com/astral-sh/uv/releases/download/1.0/dist-manifest.json': manifest,
        'https://github.com/astral-sh/uv/releases/download/1.0/uv.sigstore.json': sigstore,
        'https://github.com/astral-sh/uv/archive/refs/tags/1.0.tar.gz': source_archive,
        dependency_license_url: dependency_license,
    }
    lock = {
        'schema': 'herizon-tooling-v1', 'architecture': 'amd64',
        'tools': [{
            'name': 'uv', 'pack': 'development', 'version': '1.0',
            'repository': 'astral-sh/uv',
            'url': next(url for url in artifacts if url.endswith(binary_name)),
            'sha256': binary_hash, 'binaries': ['uv', 'uvx'],
            'license_url': 'https://raw.githubusercontent.com/astral-sh/uv/1.0/LICENSE-MIT',
            'license': 'MIT OR Apache-2.0',
            'license_sha256': hashlib.sha256(license_bytes).hexdigest(),
            'publisher_checksum': {
                'url': next(url for url in artifacts if url.endswith(binary_name + '.sha256')),
                'sha256': hashlib.sha256(checksum).hexdigest(),
                'filename': binary_name,
            },
            'source': {
                'url': 'https://github.com/astral-sh/uv/archive/refs/tags/1.0.tar.gz',
                'archive_sha256': hashlib.sha256(source_archive).hexdigest(),
                'status': 'TAG_ARCHIVE_HASH_LOCKED_NOT_BUILD_REPRODUCED',
                'notice_files': [{'path': 'uv-1.0/THIRD_PARTY/LICENSE-fixture.txt', 'package_path': 'fixture-LICENSE.txt', 'sha256': notice_hash, 'kind': 'third-party-license'}],
                'dependency_notices': [{
                    'repository': 'example/dependency', 'revision': 'v1', 'version': '1.0',
                    'url': dependency_license_url,
                    'package_path': 'dependency-LICENSE.txt',
                    'sha256': hashlib.sha256(dependency_license).hexdigest(),
                    'kind': 'transitive-license',
                    'license_status': 'LICENSE_TEXT_INCLUDED',
                }],
            },
            'attestation': {'status': 'PRESENT_NOT_VERIFIED', 'url': next(url for url in artifacts if url.endswith('uv.sigstore.json'))},
            'evidence_artifacts': [
                {'role': 'release-build-manifest-not-sbom', 'path': 'dist-manifest.json', 'url': next(url for url in artifacts if url.endswith('dist-manifest.json')), 'sha256': hashlib.sha256(manifest).hexdigest(), 'status': 'PRESENT_NOT_SBOM'},
                {'role': 'sigstore-bundle', 'path': 'uv.sigstore.json', 'url': next(url for url in artifacts if url.endswith('uv.sigstore.json')), 'sha256': hashlib.sha256(sigstore).hexdigest(), 'status': 'PRESENT_NOT_VERIFIED'},
            ],
        }],
    }
    return artifacts, lock, read_deb


def _herizon_license_path():
    return Path(__file__).resolve().parents[1] / 'LICENSE'


def test_prepared_deb_contains_hash_checked_publisher_and_legal_supplement(tmp_path):
    from os_image.installed.prepare_tooling import prepare

    artifacts, lock, read_deb = _tooling_fixture(tmp_path)
    lock_path = tmp_path / 'lock.json'
    lock_path.write_text(json.dumps(lock), encoding='utf-8')

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *args): self.close()

    def open_fixture(request, timeout=60):
        return Response(artifacts[request.full_url])

    with patch('os_image.installed.prepare_tooling.urllib.request.urlopen', side_effect=open_fixture):
        packages = prepare(lock_path, tmp_path / 'cache', tmp_path / 'out', '1.2.0', herizon_license=_herizon_license_path())

    expected_project_license = _herizon_license_path().read_bytes()
    assert len(expected_project_license) == 1098
    assert hashlib.sha256(expected_project_license).hexdigest() == '4f69a33064c50186e046b435bfce49f44a19b29ee6eb5fc3ed900a0b144ceaf6'
    for package_path in packages:
        package_chunks = read_deb(package_path)
        with tarfile.open(fileobj=io.BytesIO(package_chunks['data.tar.xz'])) as archive:
            package_files = {member.name: archive.extractfile(member).read()
                             for member in archive.getmembers() if member.isfile()}
        package_name = package_path.name.split('_', 1)[0]
        assert package_files[f'usr/share/doc/{package_name}/copyright'] == expected_project_license

    package = next(path for path in packages if 'development' in path.name)
    chunks = read_deb(package)
    with tarfile.open(fileobj=io.BytesIO(chunks['data.tar.xz'])) as archive:
        contents = {member.name: archive.extractfile(member).read() for member in archive.getmembers() if member.isfile()}
    root = 'usr/share/doc/herizon-development-tools/'
    provenance = json.loads(contents[root + 'uv/publisher-provenance.json'])
    assert provenance['release_asset']['sha256_status'] == 'VERIFIED'
    assert provenance['publisher_checksum']['content_status'] == 'MATCHES_LOCKED_ASSET'
    assert provenance['source']['status'] == 'VERIFIED_TAG_ARCHIVE_NOT_BUILD_REPRODUCED'
    assert provenance['source']['archive_sha256_status'] == 'VERIFIED'
    assert provenance['attestation']['status'] == 'PRESENT_NOT_VERIFIED'
    assert provenance['evidence_artifacts'][0]['status'] == 'PRESENT_NOT_SBOM'
    assert root + 'uv/uv-x86_64-unknown-linux-gnu.tar.gz.sha256' in contents
    assert root + 'uv/dist-manifest.json' in contents
    assert root + 'uv/uv.sigstore.json' in contents
    assert contents[root + 'uv/THIRD-PARTY/fixture-LICENSE.txt'] == b'Fixture third-party notice and license text.\n' * 20
    assert contents[root + 'uv/THIRD-PARTY/dependency-LICENSE.txt'] == artifacts['https://raw.githubusercontent.com/example/dependency/v1/LICENSE']
    assert provenance['source']['dependency_notices'][0]['sha256_status'] == 'VERIFIED'
    offer = json.loads(contents[root + 'uv/SOURCE-OFFER.json'])
    assert offer['source_archive_sha256'] == lock['tools'][0]['source']['archive_sha256']
    assert offer['source_archive_status'] == 'VERIFIED'
    assert offer['release_bundle_status'] == 'BUILDER_SIDE_CAR_RELEASE_ASSEMBLY_NOT_CHECKED'
    assert (tmp_path / 'out' / offer['companion_source_path']).read_bytes() == artifacts[lock['tools'][0]['source']['url']]
    assert any(name.endswith('uv/LICENSE') for name in contents)
    assert json.loads(contents[root + 'upstream-releases.json'])[0]['version'] == '1.0'


def test_tooling_preparation_requires_exact_pinned_herizon_license(tmp_path):
    from os_image.installed.prepare_tooling import prepare

    lock_path = tmp_path / 'lock.json'
    lock_path.write_text(json.dumps({'schema': 'herizon-tooling-v1', 'architecture': 'amd64', 'tools': []}), encoding='utf-8')
    with pytest.raises(ValueError, match='Explicit --herizon-license path is required'):
        prepare(lock_path, tmp_path / 'cache-missing-license', tmp_path / 'out-missing-license', '1.2.0')
    assert not (tmp_path / 'out-missing-license').exists()

    altered_license = tmp_path / 'altered-LICENSE'
    altered_license.write_bytes(_herizon_license_path().read_bytes() + b'\n')
    with pytest.raises(ValueError, match='Pinned Herizon license bytes or SHA-256 mismatch'):
        prepare(lock_path, tmp_path / 'cache-altered-license', tmp_path / 'out-altered-license', '1.2.0', herizon_license=altered_license)
    assert not (tmp_path / 'out-altered-license').exists()


def test_prepared_tooling_refuses_checksum_sidecar_that_disagrees_with_locked_asset(tmp_path):
    from os_image.installed.prepare_tooling import prepare

    artifacts, lock, _ = _tooling_fixture(tmp_path)
    checksum_url = lock['tools'][0]['publisher_checksum']['url']
    artifacts[checksum_url] = b'0' * 64 + b'  uv-x86_64-unknown-linux-gnu.tar.gz\n'
    lock['tools'][0]['publisher_checksum']['sha256'] = hashlib.sha256(artifacts[checksum_url]).hexdigest()
    lock_path = tmp_path / 'lock.json'
    lock_path.write_text(json.dumps(lock), encoding='utf-8')

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *args): self.close()

    def open_fixture(request, timeout=60): return Response(artifacts[request.full_url])

    with patch('os_image.installed.prepare_tooling.urllib.request.urlopen', side_effect=open_fixture):
        with pytest.raises(ValueError, match='checksum sidecar'):
            prepare(lock_path, tmp_path / 'cache', tmp_path / 'out', '1.2.0', herizon_license=_herizon_license_path())


def test_prepared_tooling_refuses_evidence_from_another_publisher(tmp_path):
    from os_image.installed.prepare_tooling import prepare

    artifacts, lock, _ = _tooling_fixture(tmp_path)
    lock['tools'][0]['evidence_artifacts'][0]['url'] = 'https://github.com/other/project/releases/download/1.0/dist-manifest.json'
    lock_path = tmp_path / 'lock.json'
    lock_path.write_text(json.dumps(lock), encoding='utf-8')

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *args): self.close()

    def open_fixture(request, timeout=60): return Response(artifacts[request.full_url])

    with pytest.raises(ValueError, match='declared release'):
        with patch('os_image.installed.prepare_tooling.urllib.request.urlopen', side_effect=open_fixture):
            prepare(lock_path, tmp_path / 'cache', tmp_path / 'out', '1.2.0', herizon_license=_herizon_license_path())


def test_prepared_tooling_refuses_source_notice_that_differs_from_locked_hash(tmp_path):
    from os_image.installed.prepare_tooling import prepare

    artifacts, lock, _ = _tooling_fixture(tmp_path)
    lock['tools'][0]['source']['notice_files'][0]['sha256'] = '0' * 64
    lock_path = tmp_path / 'lock.json'
    lock_path.write_text(json.dumps(lock), encoding='utf-8')

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *args): self.close()

    def open_fixture(request, timeout=60): return Response(artifacts[request.full_url])

    with patch('os_image.installed.prepare_tooling.urllib.request.urlopen', side_effect=open_fixture):
        with pytest.raises(ValueError, match='Source notice hash mismatch'):
            prepare(lock_path, tmp_path / 'cache', tmp_path / 'out', '1.2.0', herizon_license=_herizon_license_path())


def test_prepared_tooling_refuses_dependency_notice_from_unrelated_publisher(tmp_path):
    from os_image.installed.prepare_tooling import prepare

    artifacts, lock, _ = _tooling_fixture(tmp_path)
    lock['tools'][0]['source']['dependency_notices'][0]['url'] = (
        'https://raw.githubusercontent.com/unrelated/dependency/v1/LICENSE'
    )
    lock_path = tmp_path / 'lock.json'
    lock_path.write_text(json.dumps(lock), encoding='utf-8')

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *args): self.close()

    def open_fixture(request, timeout=60): return Response(artifacts[request.full_url])

    with patch('os_image.installed.prepare_tooling.urllib.request.urlopen', side_effect=open_fixture):
        with pytest.raises(ValueError, match='declared dependency repository'):
            prepare(lock_path, tmp_path / 'cache', tmp_path / 'out', '1.2.0', herizon_license=_herizon_license_path())


def test_prepared_tooling_refuses_dependency_notice_with_wrong_hash(tmp_path):
    from os_image.installed.prepare_tooling import prepare

    artifacts, lock, _ = _tooling_fixture(tmp_path)
    lock['tools'][0]['source']['dependency_notices'][0]['sha256'] = '0' * 64
    lock_path = tmp_path / 'lock.json'
    lock_path.write_text(json.dumps(lock), encoding='utf-8')

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *args): self.close()

    def open_fixture(request, timeout=60): return Response(artifacts[request.full_url])

    with patch('os_image.installed.prepare_tooling.urllib.request.urlopen', side_effect=open_fixture):
        with pytest.raises(ValueError, match='hash mismatch'):
            prepare(lock_path, tmp_path / 'cache', tmp_path / 'out', '1.2.0', herizon_license=_herizon_license_path())

def test_nuclei_censys_mit_declaration_is_paired_with_canonical_locked_license_text():
    lock = json.loads((Path(__file__).parents[1] / 'os_image/installed/tooling-lock.json').read_text(encoding='utf-8'))
    nuclei = next(tool for tool in lock['tools'] if tool['name'] == 'nuclei')
    notices = nuclei['source']['dependency_notices']
    censys = next(item for item in notices if item['component'] == 'github.com/censys/censys-sdk-go')
    mit_text = next(item for item in notices if item['component'] == 'SPDX MIT license text')

    assert censys['license_status'] == 'MIT_DECLARED_CANONICAL_TEXT_INCLUDED_COPYRIGHT_HOLDER_UNSPECIFIED'
    assert censys['license_grant_basis'] == 'UPSTREAM_TAGGED_README_MIT_BADGE_DECLARATION'
    assert censys['canonical_text_is_upstream_license_file'] is False
    assert censys['copyright_holder_status'] == 'UPSTREAM_README_TEMPLATE_PLACEHOLDER_UNRESOLVED'
    assert censys['url'] == 'https://raw.githubusercontent.com/censys/censys-sdk-go/v0.19.1/README.md'
    assert mit_text['url'] == 'https://raw.githubusercontent.com/spdx/license-list-data/v3.28.0/text/MIT.txt'
    assert mit_text['sha256'] == 'b05785f9f18e6716bab63424b11454513b9943a222595b70411009202fc592b5'

def _notice_bundle_fixture(tmp_path, *, member='uv/example.org/dep@v1/LICENSE'):
    bundle_dir = tmp_path / 'notice-bundles'
    bundle_dir.mkdir()
    manifest = json.dumps({
        'schema': 'herizon-dependency-notices-fixture-v1',
        'tool': 'uv',
        'component_count': 1,
        'document_count': 1,
        'components': [{'name': 'example.org/dep', 'version': 'v1', 'license': 'MIT', 'license_status': 'NOTICE_INCLUDED'}],
    }, sort_keys=True).encode() + b'\n'
    doc = b'Copyright Example Authors\n\nMIT notice fixture.\n'
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('uv/DEPENDENCY-INDEX.json', manifest)
        archive.writestr(member, doc)
        archive.writestr('uv/SPDX-license-texts-v3.28.0/MIT.txt', b'MIT full-text fixture.\n')
    payload = stream.getvalue()
    path = bundle_dir / 'uv-dependency-notices.zip'
    path.write_bytes(payload)
    descriptor = {
        'filename': path.name,
        'bytes': len(payload),
        'sha256': hashlib.sha256(payload).hexdigest(),
        'manifest_member': 'uv/DEPENDENCY-INDEX.json',
        'manifest_sha256': hashlib.sha256(manifest).hexdigest(),
        'component_count': 1,
        'document_count': 1,
        'status': 'FIXTURE_HASH_PINNED_SOURCE_NOTICE_BUNDLE',
    }
    return bundle_dir, descriptor, doc, manifest


def test_prepared_tooling_requires_and_unpacks_locked_dependency_notice_bundle(tmp_path):
    from os_image.installed.prepare_tooling import prepare

    artifacts, lock, read_deb = _tooling_fixture(tmp_path)
    bundle_dir, descriptor, doc, manifest = _notice_bundle_fixture(tmp_path)
    lock['tools'][0]['source']['dependency_notice_bundle'] = descriptor
    lock_path = tmp_path / 'lock-with-bundle.json'
    lock_path.write_text(json.dumps(lock), encoding='utf-8')

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *args): self.close()

    def open_fixture(request, timeout=60): return Response(artifacts[request.full_url])

    with patch('os_image.installed.prepare_tooling.urllib.request.urlopen', side_effect=open_fixture):
        with pytest.raises(ValueError, match='notice bundle directory is required'):
            prepare(lock_path, tmp_path / 'cache-missing-bundle', tmp_path / 'out-missing-bundle', '1.2.0', herizon_license=_herizon_license_path())
        packages = prepare(lock_path, tmp_path / 'cache-with-bundle', tmp_path / 'out-with-bundle', '1.2.0', bundle_dir, _herizon_license_path())

    package = next(path for path in packages if 'development' in path.name)
    chunks = read_deb(package)
    with tarfile.open(fileobj=io.BytesIO(chunks['data.tar.xz'])) as archive:
        contents = {member.name: archive.extractfile(member).read() for member in archive.getmembers() if member.isfile()}
    root = 'usr/share/doc/herizon-development-tools/uv/THIRD-PARTY/'
    assert contents[root + 'components/example.org/dep@v1/LICENSE'] == doc
    assert contents[root + 'DEPENDENCY-INDEX.json'] == manifest
    assert contents[root + 'SPDX-license-texts-v3.28.0/MIT.txt'] == b'MIT full-text fixture.\n'
    provenance = json.loads(contents['usr/share/doc/herizon-development-tools/uv/publisher-provenance.json'])
    assert provenance['source']['dependency_notice_bundle']['sha256_status'] == 'VERIFIED'
    assert provenance['source']['dependency_notice_bundle']['manifest_sha256_status'] == 'VERIFIED'
    assert provenance['source']['dependency_notice_bundle']['component_count'] == 1


def test_prepared_tooling_rejects_modified_dependency_notice_bundle_hash(tmp_path):
    from os_image.installed.prepare_tooling import prepare

    artifacts, lock, _ = _tooling_fixture(tmp_path)
    bundle_dir, descriptor, _, _ = _notice_bundle_fixture(tmp_path)
    descriptor['sha256'] = '0' * 64
    lock['tools'][0]['source']['dependency_notice_bundle'] = descriptor
    lock_path = tmp_path / 'lock-wrong-bundle-hash.json'
    lock_path.write_text(json.dumps(lock), encoding='utf-8')

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *args): self.close()

    def open_fixture(request, timeout=60): return Response(artifacts[request.full_url])

    with patch('os_image.installed.prepare_tooling.urllib.request.urlopen', side_effect=open_fixture):
        with pytest.raises(ValueError, match='notice bundle hash mismatch'):
            prepare(lock_path, tmp_path / 'cache-wrong-bundle-hash', tmp_path / 'out-wrong-bundle-hash', '1.2.0', bundle_dir, _herizon_license_path())


def test_prepared_tooling_rejects_unsafe_dependency_notice_archive_path(tmp_path):
    from os_image.installed.prepare_tooling import prepare

    artifacts, lock, _ = _tooling_fixture(tmp_path)
    bundle_dir, descriptor, _, _ = _notice_bundle_fixture(tmp_path, member='uv/../../outside/LICENSE')
    descriptor['bytes'] = next(bundle_dir.glob('*.zip')).stat().st_size
    descriptor['sha256'] = hashlib.sha256(next(bundle_dir.glob('*.zip')).read_bytes()).hexdigest()
    lock['tools'][0]['source']['dependency_notice_bundle'] = descriptor
    lock_path = tmp_path / 'lock-unsafe-bundle-member.json'
    lock_path.write_text(json.dumps(lock), encoding='utf-8')

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *args): self.close()

    def open_fixture(request, timeout=60): return Response(artifacts[request.full_url])

    with patch('os_image.installed.prepare_tooling.urllib.request.urlopen', side_effect=open_fixture):
        with pytest.raises(ValueError, match='unsafe notice bundle member path'):
            prepare(lock_path, tmp_path / 'cache-unsafe-bundle', tmp_path / 'out-unsafe-bundle', '1.2.0', bundle_dir, _herizon_license_path())

def _rewrite_notice_bundle(tmp_path, entries):
    bundle_dir, descriptor, _, manifest = _notice_bundle_fixture(tmp_path)
    path = bundle_dir / descriptor['filename']
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('uv/DEPENDENCY-INDEX.json', manifest)
        for entry in entries:
            name, data, mode = entry
            info = zipfile.ZipInfo(name)
            if mode is not None:
                info.create_system = 3
                info.external_attr = mode << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', UserWarning)
                archive.writestr(info, data)
        archive.writestr('uv/SPDX-license-texts-v3.28.0/MIT.txt', b'MIT full-text fixture.\n')
    path.write_bytes(stream.getvalue())
    descriptor['bytes'] = path.stat().st_size
    descriptor['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    return bundle_dir, descriptor


def test_prepared_tooling_rejects_symlinked_notice_bundle(tmp_path):
    from os_image.installed.prepare_tooling import _read_dependency_notice_bundle

    bundle_dir, descriptor, _, _ = _notice_bundle_fixture(tmp_path)
    alias = tmp_path / 'bundle-alias'
    try:
        alias.symlink_to(bundle_dir, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f'filesystem does not permit symlink fixture: {exc}')
    with pytest.raises(ValueError, match='cannot be a symlink'):
        _read_dependency_notice_bundle(alias, 'uv', descriptor)


def test_prepared_tooling_rejects_notice_bundle_path_outside_input_directory(tmp_path):
    from os_image.installed.prepare_tooling import _read_dependency_notice_bundle

    bundle_dir, descriptor, _, _ = _notice_bundle_fixture(tmp_path)
    descriptor['filename'] = '../outside.zip'
    with pytest.raises(ValueError, match='Invalid dependency notice bundle filename'):
        _read_dependency_notice_bundle(bundle_dir, 'uv', descriptor)


def test_prepared_tooling_rejects_dependency_notice_bundle_symlink_member(tmp_path):
    from os_image.installed.prepare_tooling import _read_dependency_notice_bundle

    bundle_dir, descriptor = _rewrite_notice_bundle(tmp_path, [
        ('uv/components/evil/LICENSE', b'outside', 0o120777),
    ])
    with pytest.raises(ValueError, match='contains a symlink'):
        _read_dependency_notice_bundle(bundle_dir, 'uv', descriptor)


def test_prepared_tooling_rejects_duplicate_dependency_notice_members(tmp_path):
    from os_image.installed.prepare_tooling import _read_dependency_notice_bundle

    bundle_dir, descriptor = _rewrite_notice_bundle(tmp_path, [
        ('uv/example.org/dep@v1/LICENSE', b'first notice', None),
        ('uv/example.org/dep@v1/LICENSE', b'second notice', None),
    ])
    with pytest.raises(ValueError, match='duplicate member paths'):
        _read_dependency_notice_bundle(bundle_dir, 'uv', descriptor)


def test_prepared_tooling_rejects_oversized_dependency_notice_member(tmp_path):
    from os_image.installed.prepare_tooling import _read_dependency_notice_bundle, _NOTICE_BUNDLE_MAX_MEMBER_BYTES

    bundle_dir, descriptor = _rewrite_notice_bundle(tmp_path, [
        ('uv/example.org/dep@v1/LICENSE', b'X' * (_NOTICE_BUNDLE_MAX_MEMBER_BYTES + 1), None),
    ])
    with pytest.raises(ValueError, match='member exceeds safe size bounds'):
        _read_dependency_notice_bundle(bundle_dir, 'uv', descriptor)
