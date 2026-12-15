import json
from pathlib import Path
import pytest


@pytest.fixture
def notice_packet():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'capture_notice_packet_fixture', Path(__file__).with_name('test_source_notices.py'))
    fixture_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture_module)
    packet = fixture_module.SourceNoticeInstallTests()
    packet.setUp()
    try:
        yield packet
    finally:
        packet.tearDown()


def _minimal_capture_source(tmp_path):
    source = tmp_path / 'source'
    for folder in ('li', 'docs/offline', 'os_image/installed'):
        (source / folder).mkdir(parents=True)
    (source / 'os_image/app_catalog.json').write_text('{}')
    return source


def test_capture_preserves_verified_notice_bytes_and_excludes_both_source_payload_sets(tmp_path, notice_packet):
    from os_image.capture_source import capture
    import hashlib
    source = _minimal_capture_source(tmp_path)
    output = tmp_path / 'snapshot'
    receipt_sha = hashlib.sha256(notice_packet.receipt_bytes).hexdigest()
    capture(source, output, source_notices=notice_packet.input,
            source_notices_manifest_sha256=notice_packet.manifest_sha,
            source_notices_receipt_sha256=receipt_sha,
            frozen_app_pack_cache_manifest_sha256='a' * 64)
    manifest = json.loads((output / 'source-inputs.json').read_bytes())
    supplement = output / 'source-notice-supplement'
    assert (supplement / 'iso-notices/tools/licenses.zip').read_bytes() == notice_packet.zip_notice
    assert (supplement / 'iso-notices/debian/copyright.txt').read_bytes() == notice_packet.notice
    assert not (supplement / 'corresponding-source').exists()
    assert manifest['source_notice_supplement'] == {
        'path': 'source-notice-supplement',
        'manifest_sha256': notice_packet.manifest_sha,
        'assembly_receipt_sha256': receipt_sha,
    }
    assert manifest['frozen_app_pack_cache']['manifest_sha256'] == 'a' * 64
    for row in manifest['files']:
        assert hashlib.sha256((output / row['path']).read_bytes()).hexdigest() == row['sha256']
    assert all('corresponding-source' not in row['path'] for row in manifest['files'])


def test_capture_rejects_same_size_notice_tamper_with_original_packet_pins(tmp_path, notice_packet):
    from os_image.capture_source import capture
    from os_image.installed.install_source_notices import NoticeInstallError
    import hashlib
    source = _minimal_capture_source(tmp_path)
    notice = notice_packet.input / 'iso-notices/debian/copyright.txt'
    raw = notice.read_bytes()
    notice.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    with pytest.raises(NoticeInstallError, match='SHA-256'):
        capture(source, tmp_path / 'snapshot', source_notices=notice_packet.input,
                source_notices_manifest_sha256=notice_packet.manifest_sha,
                source_notices_receipt_sha256=hashlib.sha256(notice_packet.receipt_bytes).hexdigest())


def test_capture_rejects_incomplete_or_invalid_supplement_pins_before_output_write(tmp_path):
    from os_image.capture_source import capture
    source = _minimal_capture_source(tmp_path)
    output = tmp_path / 'snapshot'
    with pytest.raises(ValueError, match='notice'):
        capture(source, output, source_notices_manifest_sha256='a' * 64)
    assert not output.exists()
    with pytest.raises(ValueError, match='frozen'):
        capture(source, output, frozen_app_pack_cache_manifest_sha256='not-a-hash')
    assert not output.exists()


def test_snapshot_contains_installer_updates_and_no_signing_secrets(tmp_path):
    from os_image.capture_source import capture
    source = tmp_path / 'source'
    for folder in ('li', 'docs/offline', 'os_image/installed/calamares/modules',
                   'os_image/installed/calamares/branding/herizon'):
        (source / folder).mkdir(parents=True)
    for path, text in {
        'li/main.py': 'pass\n', 'docs/offline/install.md': 'Install guide',
        'LICENSE': 'MIT License\n',
        'os_image/app_catalog.json': '{}',
        'os_image/prepare_app_packs.sh': '#!/bin/sh\necho captured\n',
        'os_image/installed/onboarding_helper.py': 'pass\n',
        'os_image/installed/desktop_tune.sh': '#!/bin/sh\n',
        'os_image/installed/herizon.sources': 'Enabled: no\n',
        'os_image/installed/calamares/modules/users.conf': 'setRootPassword: false\n',
        'os_image/installed/calamares/branding/herizon/stylesheet.qss': 'PartitionLabelsView { background-color: #e3edf2; }\n',
        'os_image/installed/partition-label-contrast.patch': 'diff --git a/source b/source\n',
        'os_image/installed/signing-private.key': 'NEVER INCLUDE',
        'os_image/installed/secret.env': 'NEVER INCLUDE',
    }.items():
        (source / path).write_text(text)
    output = tmp_path / 'snapshot'
    capture(source, output)
    names = {entry['path'] for entry in json.loads((output / 'source-inputs.json').read_text())['files']}
    assert 'os_image/installed/onboarding_helper.py' in names
    assert 'os_image/installed/calamares/modules/users.conf' in names
    assert 'os_image/installed/calamares/branding/herizon/stylesheet.qss' in names
    assert 'os_image/installed/partition-label-contrast.patch' in names
    assert 'os_image/installed/desktop_tune.sh' in names
    assert 'os_image/installed/herizon.sources' in names
    assert 'LICENSE' in names
    assert 'os_image/prepare_app_packs.sh' in names
    assert (output / 'os_image/prepare_app_packs.sh').read_bytes() == b'#!/bin/sh\necho captured\n'
    assert not any('private' in name or name.endswith('.env') for name in names)


@pytest.mark.parametrize('kind', ['RSA PRIVATE KEY', 'EC PRIVATE KEY', 'OPENSSH PRIVATE KEY', 'ENCRYPTED PRIVATE KEY'])
def test_renamed_private_key_is_refused(tmp_path, kind):
    from os_image.capture_source import capture
    source = tmp_path / 'source'
    for folder in ('li', 'docs/offline', 'os_image/installed'):
        (source / folder).mkdir(parents=True)
    (source / 'os_image/app_catalog.json').write_text('{}')
    (source / 'os_image/installed/innocent.md').write_text(f'-----BEGIN {kind}-----\nsecret\n')
    with pytest.raises(ValueError, match='Private signing material'):
        capture(source, tmp_path / 'snapshot')


@pytest.mark.parametrize('suffix', ['.bash', '.service', '.socket', '.preset', '.css'])
def test_snapshot_includes_declared_session_integration_suffixes(tmp_path, suffix):
    from os_image.capture_source import capture
    source = tmp_path / 'source'
    for folder in ('li', 'docs/offline', 'os_image/installed/systemd/user'):
        (source / folder).mkdir(parents=True)
    (source / 'os_image/app_catalog.json').write_text('{}')
    relative = Path('os_image/installed/systemd/user') / f'herizon-session{suffix}'
    (source / relative).write_text('fixture integration input\n')

    output = tmp_path / 'snapshot'
    capture(source, output)

    names = {entry['path'] for entry in json.loads((output / 'source-inputs.json').read_text())['files']}
    assert relative.as_posix() in names
    assert (output / relative).read_text() == 'fixture integration input\n'


def test_snapshot_excludes_only_disposable_builder_helpers(tmp_path):
    from os_image.capture_source import capture
    source = tmp_path / 'source'
    for folder in ('li', 'docs/offline', 'os_image/installed'):
        (source / folder).mkdir(parents=True)
    (source / 'os_image/app_catalog.json').write_text('{}')
    helpers = ('enable_build_vm_ssh.sh', 'prepare_vm_builder.sh', 'extend_catalog.py')
    for name in helpers:
        (source / 'os_image/installed' / name).write_text('disposable builder fixture\n')
    for name in ('desktop_tune.sh', 'installer_finalize.py'):
        (source / 'os_image/installed' / name).write_text('product fixture\n')
    output = tmp_path / 'snapshot'
    capture(source, output)
    names = {row['path'] for row in json.loads((output / 'source-inputs.json').read_text())['files']}
    assert not any('os_image/installed/' + name in names for name in helpers)
    assert 'os_image/installed/desktop_tune.sh' in names
    assert 'os_image/installed/installer_finalize.py' in names
    assert all((source / 'os_image/installed' / name).read_text() == 'disposable builder fixture\n'
               for name in helpers)


def test_real_builder_context_capture_pins_docker_boot_and_external_assets(tmp_path):
    from os_image.capture_source import capture
    import hashlib

    source = _minimal_capture_source(tmp_path)
    (source / 'os_image/Dockerfile').write_bytes(b'FROM debian:trixie\r\n')
    (source / 'os_image/isolinux.cfg').write_bytes(
        b'MENU TITLE Herizon 1.2.0 Desktop Live\r\n')
    (source / 'os_image/grub.cfg').write_bytes(
        b'menuentry "Herizon 1.2.0 Desktop Live" {}\r\n')
    (source / 'os_image/grub-early.cfg').write_bytes(b'search --file /live/filesystem.squashfs\r\n')
    (source / 'os_image/installed/calamares/branding/herizon').mkdir(parents=True)
    logo = b'<svg xmlns="http://www.w3.org/2000/svg"><title>fixture</title></svg>\r\n'
    (source / 'os_image/installed/calamares/branding/herizon/herizon-logo.svg').write_bytes(logo)
    (source / 'os_image/installed/calamares/branding/herizon/branding.desc').write_text(
        'strings:\n  version: 1.2.0\n', encoding='utf-8')
    context = tmp_path / 'builder-context'
    context.mkdir()
    (context / 'herizon-archive-keyring.asc').write_bytes(
        b'-----BEGIN PGP PUBLIC KEY BLOCK-----\r\npublic-key-fixture\r\n'
        b'-----END PGP PUBLIC KEY BLOCK-----\r\n')
    (context / 'herizon-logo.svg').write_bytes(logo)
    (context / 'herizon-wallpaper-official.png').write_bytes(b'\x89PNG\r\n\x1a\nfixture-bytes')

    with pytest.raises(ValueError, match='builder context must be separate'):
        capture(source, context / 'nested-snapshot', build_context=context)
    assert not (context / 'nested-snapshot').exists()

    output = tmp_path / 'snapshot'
    capture(source, output, build_context=context)

    manifest = json.loads((output / 'source-inputs.json').read_bytes())
    names = {row['path'] for row in manifest['files']}
    expected = {
        'os_image/Dockerfile', 'os_image/isolinux.cfg', 'os_image/grub.cfg',
        'os_image/grub-early.cfg',
        'builder-context/herizon-archive-keyring.asc',
        'builder-context/herizon-logo.svg',
        'builder-context/herizon-wallpaper-official.png',
    }
    assert expected <= names
    assert manifest['release_version'] == '1.2.0'
    for path, raw in {
        'os_image/Dockerfile': b'FROM debian:trixie\n',
        'os_image/isolinux.cfg': b'MENU TITLE Herizon 1.2.0 Desktop Live\n',
        'os_image/grub.cfg': b'menuentry "Herizon 1.2.0 Desktop Live" {}\n',
        'os_image/grub-early.cfg': b'search --file /live/filesystem.squashfs\n',
        'builder-context/herizon-archive-keyring.asc': (context / 'herizon-archive-keyring.asc').read_bytes(),
        'builder-context/herizon-logo.svg': logo,
        'builder-context/herizon-wallpaper-official.png': b'\x89PNG\r\n\x1a\nfixture-bytes',
    }.items():
        assert (output / path).read_bytes() == raw
        row = next(row for row in manifest['files'] if row['path'] == path)
        assert row['bytes'] == len(raw)
        assert row['sha256'] == hashlib.sha256(raw).hexdigest()


def test_real_builder_context_capture_refuses_stale_boot_labels_before_output(tmp_path):
    from os_image.capture_source import capture
    source = _minimal_capture_source(tmp_path)
    (source / 'os_image/Dockerfile').write_text('FROM debian:trixie\n')
    (source / 'os_image/isolinux.cfg').write_text('MENU TITLE Herizon 1.1.0-dev Desktop Live\n')
    (source / 'os_image/grub.cfg').write_text('menuentry "Herizon 1.1.0-dev Desktop Live" {}\n')
    (source / 'os_image/grub-early.cfg').write_text('search --file /live/filesystem.squashfs\n')
    (source / 'os_image/installed/calamares/branding/herizon').mkdir(parents=True)
    (source / 'os_image/installed/calamares/branding/herizon/branding.desc').write_text(
        'strings:\n  version: 1.2.0\n', encoding='utf-8')
    (source / 'os_image/installed/calamares/branding/herizon/herizon-logo.svg').write_bytes(b'<svg/>')
    context = tmp_path / 'builder-context'
    context.mkdir()
    (context / 'herizon-archive-keyring.asc').write_bytes(
        b'-----BEGIN PGP PUBLIC KEY BLOCK-----\nfixture\n-----END PGP PUBLIC KEY BLOCK-----\n')
    (context / 'herizon-logo.svg').write_bytes(b'<svg/>')
    (context / 'herizon-wallpaper-official.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    output = tmp_path / 'snapshot'

    with pytest.raises(ValueError, match='boot menu.*release version'):
        capture(source, output, build_context=context)
    assert not output.exists()


def test_real_builder_context_capture_requires_all_public_build_assets(tmp_path):
    from os_image.capture_source import capture
    source = _minimal_capture_source(tmp_path)
    (source / 'os_image/Dockerfile').write_text('FROM debian:trixie\n')
    output = tmp_path / 'snapshot'

    with pytest.raises(ValueError, match='build context'):
        capture(source, output)
    assert not output.exists()


def test_real_builder_context_capture_refuses_unlisted_or_private_assets(tmp_path):
    from os_image.capture_source import capture
    source = _minimal_capture_source(tmp_path)
    (source / 'os_image/Dockerfile').write_text('FROM debian:trixie\n')
    (source / 'os_image/isolinux.cfg').write_text('MENU TITLE Herizon 1.2.0 Desktop Live\n')
    (source / 'os_image/grub.cfg').write_text('menuentry "Herizon 1.2.0 Desktop Live" {}\n')
    (source / 'os_image/grub-early.cfg').write_text('search --file /live/filesystem.squashfs\n')
    brand = source / 'os_image/installed/calamares/branding/herizon'
    brand.mkdir(parents=True)
    (brand / 'branding.desc').write_text('strings:\n  version: 1.2.0\n', encoding='utf-8')
    (brand / 'herizon-logo.svg').write_bytes(b'<svg/>')
    context = tmp_path / 'builder-context'
    context.mkdir()
    (context / 'herizon-archive-keyring.asc').write_bytes(
        b'-----BEGIN PGP PRIVATE KEY BLOCK-----\nprivate\n-----END PGP PRIVATE KEY BLOCK-----\n')
    (context / 'herizon-logo.svg').write_bytes(b'<svg/>')
    (context / 'herizon-wallpaper-official.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    (context / 'unreviewed.env').write_text('secret=fixture\n')
    output = tmp_path / 'snapshot'

    with pytest.raises(ValueError, match='exactly the three approved'):
        capture(source, output, build_context=context)
    assert not output.exists()

    (context / 'unreviewed.env').unlink()
    with pytest.raises(ValueError, match='armored public key'):
        capture(source, output, build_context=context)
    assert not output.exists()


def test_real_builder_context_capture_refuses_logo_drift(tmp_path):
    from os_image.capture_source import capture
    source = _minimal_capture_source(tmp_path)
    (source / 'os_image/Dockerfile').write_text('FROM debian:trixie\n')
    (source / 'os_image/isolinux.cfg').write_text('MENU TITLE Herizon 1.2.0 Desktop Live\n')
    (source / 'os_image/grub.cfg').write_text('menuentry "Herizon 1.2.0 Desktop Live" {}\n')
    (source / 'os_image/grub-early.cfg').write_text('search --file /live/filesystem.squashfs\n')
    brand = source / 'os_image/installed/calamares/branding/herizon'
    brand.mkdir(parents=True)
    (brand / 'branding.desc').write_text('strings:\n  version: 1.2.0\n', encoding='utf-8')
    (brand / 'herizon-logo.svg').write_bytes(b'<svg>selected</svg>')
    context = tmp_path / 'builder-context'
    context.mkdir()
    (context / 'herizon-archive-keyring.asc').write_bytes(
        b'-----BEGIN PGP PUBLIC KEY BLOCK-----\nfixture\n-----END PGP PUBLIC KEY BLOCK-----\n')
    (context / 'herizon-logo.svg').write_bytes(b'<svg>different</svg>')
    (context / 'herizon-wallpaper-official.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    output = tmp_path / 'snapshot'

    with pytest.raises(ValueError, match='logo must match'):
        capture(source, output, build_context=context)
    assert not output.exists()


def test_catalog_capture_preserves_pinned_raw_crlf_bytes(tmp_path):
    import hashlib
    from os_image.capture_source import capture
    source = _minimal_capture_source(tmp_path)
    raw = b'{"schema":"test-catalog",\r\n"value":1}\r\n'
    (source / 'os_image/app_catalog.json').write_bytes(raw)
    output = tmp_path / 'capture'
    capture(source, output)
    copied = output / 'app-packs/catalog.json'
    assert copied.read_bytes() == raw
    manifest = json.loads((output / 'source-inputs.json').read_bytes())
    row = next(r for r in manifest['files'] if r['path'] == 'app-packs/catalog.json')
    assert row['bytes'] == len(raw)
    assert row['sha256'] == hashlib.sha256(raw).hexdigest()


def test_catalog_raw_copy_does_not_bypass_source_containment(tmp_path):
    from os_image.capture_source import capture
    source = _minimal_capture_source(tmp_path)
    outside = tmp_path / 'outside-catalog.json'
    outside.write_bytes(b'{}\r\n')
    catalog = source / 'os_image/app_catalog.json'
    catalog.unlink()
    try:
        catalog.symlink_to(outside)
    except OSError:
        pytest.skip('host does not allow symlink fixture')
    with pytest.raises(ValueError, match='outside selected workspace'):
        capture(source, tmp_path / 'capture')
