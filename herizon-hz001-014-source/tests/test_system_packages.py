import io
from pathlib import Path
import tarfile
import pytest


def read_deb(path):
    raw = Path(path).read_bytes()
    assert raw[:8] == b'!<arch>\n'
    result = {}
    offset = 8
    while offset < len(raw):
        header = raw[offset:offset + 60]
        name = header[:16].decode().strip().rstrip('/')
        size = int(header[48:58])
        result[name] = raw[offset + 60:offset + 60 + size]
        offset += 60 + size + size % 2
    return result


def test_packages_own_code_and_configuration_but_not_user_state(tmp_path):
    from os_image.installed.package_system import build_packages
    source = Path(__file__).parents[1]
    packages = build_packages(source, tmp_path / 'packages', '1.2.0~rc1')
    assert len(packages) == 2
    names = set()
    for package in packages:
        chunks = read_deb(package)
        assert chunks['debian-binary'] == b'2.0\n'
        with tarfile.open(fileobj=io.BytesIO(chunks['data.tar.xz'])) as archive:
            for member in archive.getmembers():
                assert member.uid == member.gid == 0
                assert not member.name.startswith(('home/', 'var/lib/herizon/', 'root/'))
                names.add(member.name)
    assert 'opt/herizon/li/onboarding_ui.py' in names
    assert 'usr/lib/herizon/onboarding-helper' in names
    assert 'etc/calamares/settings.conf' in names
    with tarfile.open(fileobj=io.BytesIO(read_deb(packages[0])['control.tar.xz'])) as archive:
        control = archive.extractfile('control').read().decode()
    # The thread-affinity guard uses the static API introduced in Qt 6.8.
    assert 'python3-pyside6.qtcore (>= 6.8)' in control


def test_herizon_packages_include_the_approved_source_license(tmp_path):
    from os_image.installed.package_system import build_packages
    source = Path(__file__).parents[1]
    packages = build_packages(source, tmp_path / 'licensed', '1.2.0~rc1')
    for package, name in zip(packages, ('herizon-runtime', 'herizon-system')):
        with tarfile.open(fileobj=io.BytesIO(read_deb(package)['data.tar.xz'])) as archive:
            notice = archive.extractfile(f'usr/share/doc/{name}/copyright').read()
            assert b'MIT License' in notice and b'Copyright (c) 2026' in notice
            assert b'THIRD-PARTY' in notice


def test_packs_launcher_is_owned_by_the_signed_system_package(tmp_path):
    from os_image.installed.package_system import build_packages
    packages = build_packages(Path(__file__).parents[1], tmp_path/'packs', '1.2.0')
    with tarfile.open(fileobj=io.BytesIO(read_deb(packages[1])['data.tar.xz'])) as archive:
        member = archive.getmember('usr/local/bin/herizon-app_pack_ui')
        assert member.isfile() and member.uid == member.gid == 0 and member.mode == 0o755
        assert archive.extractfile(member).read().startswith(b'#!/bin/sh\n')


@pytest.mark.skipif(__import__('os').name != 'posix', reason='Executes the real Linux shell launcher')
def test_packaged_packs_launcher_ignores_user_import_origin(tmp_path):
    import os
    import subprocess
    from li.assistance_apps import _PACKS_BANNED_ENV_NAMES
    from os_image.installed.package_system import build_packages
    packages = build_packages(Path(__file__).parents[1], tmp_path/'packs', '1.2.0')
    with tarfile.open(fileobj=io.BytesIO(read_deb(packages[1])['data.tar.xz'])) as archive:
        wrapper = archive.extractfile('usr/local/bin/herizon-app_pack_ui').read().decode()
    trusted = tmp_path/'trusted'
    untrusted = tmp_path/'user-cwd'
    for root, message in ((trusted, 'INSTALLED_PACKS_MODULE'), (untrusted, 'WRONG_USER_MODULE')):
        (root/'li').mkdir(parents=True)
        (root/'li/__init__.py').write_text('')
        (root/'li/app_pack_ui.py').write_text(f'print({message!r})\n')
    # Relocate only fixed installation paths into this disposable fixture;
    # preserve the packaged shell logic and actual system interpreter/flags.
    fixture_wrapper = tmp_path/'packaged-launcher.sh'
    fixture_wrapper.write_text(wrapper.replace('/opt/herizon', str(trusted)))
    # Every name the runtime bans is poisoned, derived from the live set so a
    # future addition cannot be missed. The values stay inert: paths are under
    # tmp_path and do not exist, so no loader or interpreter step can load them.
    # PYTHONPATH is not a banned name; it stays pointed at the untrusted origin
    # because overriding that user import origin is what this launcher must prove.
    inert_values = {'PYTHONINSPECT':'1', 'LD_DEBUG':'herizon-poison-inert',
                    '_PYTHON_SYSCONFIGDATA_NAME':'herizon_poison_absent_module'}
    assert set(inert_values) <= set(_PACKS_BANNED_ENV_NAMES)
    environment = {**os.environ, 'PYTHONPATH':str(untrusted)}
    for name in sorted(_PACKS_BANNED_ENV_NAMES):
        value = inert_values.get(name, str(tmp_path/'poison'/name))
        if name not in inert_values:
            assert not Path(value).exists(), value
        environment[name] = value
    result = subprocess.run(['/bin/sh',str(fixture_wrapper)],cwd=untrusted,env=environment,
                            input='',text=True,capture_output=True,timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'INSTALLED_PACKS_MODULE'


def test_existing_package_output_is_not_overwritten(tmp_path):
    from os_image.installed.package_system import build_packages
    source = Path(__file__).parents[1]
    output = tmp_path / 'packages'
    build_packages(source, output, '1.2.0~rc1')
    with pytest.raises(FileExistsError):
        build_packages(source, output, '1.2.0~rc1')


def test_channel_activation_requires_public_key_and_owns_only_public_material(tmp_path):
    from os_image.installed.package_system import build_packages
    source = Path(__file__).parents[1]
    key = tmp_path / 'archive.asc'
    key.write_text('-----BEGIN PGP PUBLIC KEY BLOCK-----\nfixture\n-----END PGP PUBLIC KEY BLOCK-----\n')
    packages = build_packages(source, tmp_path / 'active', '1.2.0~rc1', public_key=key)
    with tarfile.open(fileobj=io.BytesIO(read_deb(packages[1])['data.tar.xz'])) as archive:
        assert archive.extractfile('usr/share/keyrings/herizon-archive-keyring.asc').read() == key.read_bytes()
        assert b'"active": true' in archive.extractfile('etc/herizon/update-channel.json').read()
        assert b'Enabled: yes' in archive.extractfile('etc/apt/sources.list.d/herizon.sources').read()
    key.write_text('-----BEGIN PGP PRIVATE KEY BLOCK-----\nnever\n')
    with pytest.raises(ValueError, match='public archive key'):
        build_packages(source, tmp_path / 'refused', '1.2.0~rc1', public_key=key)


def test_debian_archive_creates_parent_directories_before_new_files():
    from os_image.installed.package_system import _tar
    payload = _tar({'usr/share/doc/new-package/LICENSE': (b'license', 0o644)})
    with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
        members = archive.getmembers()
        names = [member.name.rstrip('/') for member in members]
        for folder in ('usr', 'usr/share', 'usr/share/doc', 'usr/share/doc/new-package'):
            member = archive.getmember(folder)
            assert member.isdir() and member.uid == member.gid == 0 and member.mode == 0o755
            assert names.index(folder) < names.index('usr/share/doc/new-package/LICENSE')


def test_verified_calamares_overlay_is_packaged_without_changing_debian_module(tmp_path):
    import hashlib
    import json
    from os_image.installed.package_system import build_packages
    overlay = tmp_path / 'overlay'
    (overlay / 'partition').mkdir(parents=True)
    elf = bytearray(64)
    elf[:6] = b'\x7fELF\x02\x01'
    elf[16:20] = b'\x03\x00\x3e\x00'
    files = {'partition/libcalamares_viewmodule_partition.so': bytes(elf),
             'partition/module.desc': b'type: view\nname: partition\ninterface: qtplugin\n'}
    rows = []
    for name, data in files.items():
        (overlay / name).write_bytes(data)
        rows.append({'path': name, 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)})
    (overlay / 'overlay-inputs.json').write_text(json.dumps({'files': rows, 'calamares_version': '3.3.14-1'}))
    source = Path(__file__).parents[1]
    packages = build_packages(source, tmp_path / 'with-overlay', '1.2.0~rc1', calamares_overlay=overlay)
    assert packages[1].name.endswith('_amd64.deb')
    with tarfile.open(fileobj=io.BytesIO(read_deb(packages[1])['data.tar.xz'])) as archive:
        names = set(archive.getnames())
        for name, data in files.items():
            assert archive.extractfile('usr/lib/herizon/calamares/modules/' + name).read() == data
        assert not any(name.startswith('usr/lib/calamares/modules/') for name in names)
        assert b'GPL-3.0-or-later' in archive.extractfile('usr/share/doc/herizon-system/copyright').read()
        assert b'GNU GENERAL PUBLIC LICENSE' in archive.extractfile('usr/share/doc/herizon-system/calamares-partition/GPL-3.md').read()
        assert archive.extractfile('usr/share/doc/herizon-system/calamares-partition/partition-label-contrast.patch').read()
    with tarfile.open(fileobj=io.BytesIO(read_deb(packages[1])['control.tar.xz'])) as archive:
        control = archive.extractfile('control').read().decode()
        assert 'calamares (= 3.3.14-1)' in control
    # The installer must retain the integration package's mandatory runtime
    # dependencies; APT removes the dependent package otherwise.
    import re
    import yaml
    depends = next(line.removeprefix('Depends: ') for line in control.splitlines()
                   if line.startswith('Depends: '))
    dependency_names = {re.match(r'[a-z0-9][a-z0-9+.-]*', item.strip()).group()
                        for group in depends.split(',') for item in group.split('|')}
    with tarfile.open(fileobj=io.BytesIO(read_deb(packages[1])['data.tar.xz'])) as archive:
        cleanup = yaml.safe_load(archive.extractfile('etc/calamares/modules/packages.conf'))
    removed = {name for operation in cleanup['operations']
               for name in operation.get('remove', [])}
    assert not removed & dependency_names, 'Installer cleanup removes system dependencies: ' + str(removed & dependency_names)
    (overlay / 'partition/libcalamares_viewmodule_partition.so').write_bytes(b'changed')
    with pytest.raises(ValueError, match='overlay'):
        build_packages(source, tmp_path / 'tampered-overlay', '1.2.0~rc1', calamares_overlay=overlay)


def test_packs_wrapper_scrubs_the_complete_runtime_banned_environment_set(tmp_path):
    # The runtime owns the banned names; the packaged launcher is a separate
    # entry point, so this compares the generated wrapper against the live set
    # instead of repeating it here.
    from li.assistance_apps import _PACKS_BANNED_ENV_NAMES
    from os_image.installed.package_system import build_packages
    packages = build_packages(Path(__file__).parents[1], tmp_path/'packs-scrub', '1.2.0~rc2')
    with tarfile.open(fileobj=io.BytesIO(read_deb(packages[1])['data.tar.xz'])) as archive:
        member = archive.getmember('usr/local/bin/herizon-app_pack_ui')
        assert member.isfile() and member.uid == member.gid == 0 and member.mode == 0o755
        wrapper = archive.extractfile(member).read().decode()
    lines = wrapper.splitlines()
    unset_indexes = [index for index, line in enumerate(lines) if line.startswith('unset ')]
    scrubbed = {name for index in unset_indexes for name in lines[index].split()[1:]}
    assert scrubbed == set(_PACKS_BANNED_ENV_NAMES)
    for fixed in ('cd /opt/herizon || exit 1',
                  'export PYTHONPATH=/opt/herizon:/opt/herizon/python',
                  'exec /usr/bin/python3 -P -s -m li.app_pack_ui'):
        assert fixed in lines
    assert lines[-1] == 'exec /usr/bin/python3 -P -s -m li.app_pack_ui'
    assert '$@' not in wrapper and '"$@"' not in wrapper
    assert 'export LD_LIBRARY_PATH' not in wrapper
    assert unset_indexes, 'the Packs launcher never unsets the banned environment names'
    assert unset_indexes[0] < lines.index('export PYTHONPATH=/opt/herizon:/opt/herizon/python')
    # Derived from the live set: a banned name may appear only on the line that unsets
    # it, so any future export or assignment of any of them is RED, not just the literal
    # LD_LIBRARY_PATH case. Substring matching is exact enough here because the required
    # PYTHONPATH export shares no banned name (PYTHONPATH is not PYTHONHOME/PYTHONUSERBASE)
    # and LD_DEBUG only ever overlaps LD_DEBUG_OUTPUT inside the exempt unset line.
    for name in sorted(_PACKS_BANNED_ENV_NAMES):
        assert not [line for line in lines if name in line and not line.startswith('unset ')], name
    assert 'export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false' in lines
