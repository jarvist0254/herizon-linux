"""Build code/system .deb archives without copying personal or runtime state."""
import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import tarfile
from li.update_service import _version


def _tar(files):
    result = io.BytesIO()
    with tarfile.open(fileobj=result, mode='w:xz', format=tarfile.GNU_FORMAT) as archive:
        folders = set()
        for name in files:
            if name.startswith('/') or '..' in PurePosixPath(name).parts:
                raise ValueError('Unsafe package path')
            folders.update(parent.as_posix() for parent in PurePosixPath(name).parents if parent.as_posix() != '.')
        for name in sorted(folders, key=lambda item: (len(PurePosixPath(item).parts), item)):
            entry = tarfile.TarInfo(name)
            entry.type = tarfile.DIRTYPE
            entry.uid = entry.gid = entry.mtime = 0
            entry.uname = entry.gname = 'root'
            entry.mode = 0o755
            archive.addfile(entry)
        for name, (data, mode) in sorted(files.items()):
            if name.startswith('/') or '..' in Path(name).parts:
                raise ValueError('Unsafe package path')
            entry = tarfile.TarInfo(name)
            entry.uid = entry.gid = 0
            entry.uname = entry.gname = 'root'
            entry.mode, entry.size, entry.mtime = mode, len(data), 0
            archive.addfile(entry, io.BytesIO(data))
    return result.getvalue()


def _deb(path, package, version, files, depends, architecture='all'):
    _version(version)
    if architecture not in {'all', 'amd64'}:
        raise ValueError('Unsupported package architecture')
    control = f'Package: {package}\nVersion: {version}\nArchitecture: {architecture}\nMaintainer: JE Herizon LLC <support@jehorizon.com>\nSection: misc\nPriority: optional\nDepends: {depends}\nDescription: Herizon installed system integration\n'
    controls = {'control': (control.encode(), 0o644)}
    conffiles = ''.join('/' + name + '\n' for name in sorted(files) if name.startswith('etc/'))
    if conffiles:
        controls['conffiles'] = (conffiles.encode(), 0o644)
    chunks = [('debian-binary', b'2.0\n'), ('control.tar.xz', _tar(controls)), ('data.tar.xz', _tar(files))]
    with path.open('xb') as stream:
        stream.write(b'!<arch>\n')
        for name, data in chunks:
            header = f'{name + "/":<16}{0:<12}{0:<6}{0:<6}{"100644":<8}{len(data):<10}`\n'
            stream.write(header.encode('ascii'))
            stream.write(data)
            if len(data) % 2:
                stream.write(b'\n')


def _calamares_overlay_files(overlay):
    overlay = Path(overlay).resolve(strict=True)
    manifest = json.loads((overlay / 'overlay-inputs.json').read_text())
    calamares_version = manifest['calamares_version']
    _version(calamares_version)
    rows = manifest['files']
    expected = {'partition/module.desc', 'partition/libcalamares_viewmodule_partition.so'}
    if len(rows) != len(expected) or {row['path'] for row in rows} != expected:
        raise ValueError('Unexpected Calamares overlay inputs')
    files = {}
    for row in rows:
        path = overlay / row['path']
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(overlay):
            raise ValueError('Unsafe Calamares overlay input')
        data = path.read_bytes()
        if len(data) != row['bytes'] or hashlib.sha256(data).hexdigest() != row['sha256']:
            raise ValueError('Calamares overlay digest mismatch')
        if path.suffix == '.so' and not (len(data) >= 64 and data[:6] == b'\x7fELF\x02\x01'
                                        and data[16:20] == b'\x03\x00\x3e\x00'):
            raise ValueError('Calamares overlay must be an amd64 shared object')
        files['usr/lib/herizon/calamares/modules/' + row['path']] = (data, 0o644)
    return files, calamares_version


def build_packages(source: Path, output: Path, version: str, public_key: Path | None = None,
                   calamares_overlay: Path | None = None):
    _version(version)
    source = Path(source).resolve(strict=True)
    license_data = (source / 'LICENSE').read_bytes().replace(b'\r\n', b'\n')
    copyright_notice = (b'Herizon-owned source and integration:\n\n' + license_data +
                        b'\nTHIRD-PARTY components retain their own licenses and notices.\n'
                        b'See their /usr/share/doc/<package>/copyright and bundled model/tool notices.\n')
    key_data = None
    if public_key is not None:
        key_data = Path(public_key).read_bytes()
        if not key_data.startswith(b'-----BEGIN PGP PUBLIC KEY BLOCK-----') or b'-----END PGP PUBLIC KEY BLOCK-----' not in key_data or b'PRIVATE KEY' in key_data:
            raise ValueError('A public archive key is required')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    system_architecture = 'amd64' if calamares_overlay is not None else 'all'
    paths = [output / f'{name}_{version.replace(":", "%3a")}_{architecture}.deb'
             for name, architecture in [('herizon-runtime', 'all'), ('herizon-system', system_architecture)]]
    if any(path.exists() for path in paths):
        raise FileExistsError('Refusing existing package output')
    runtime = {'usr/share/doc/herizon-runtime/copyright': (copyright_notice, 0o644)}
    for path in sorted((source / 'li').rglob('*.py')):
        if path.is_symlink() or '__pycache__' in path.parts or not path.resolve().is_relative_to(source):
            continue
        runtime['opt/herizon/li/' + path.relative_to(source / 'li').as_posix()] = (path.read_bytes().replace(b'\r\n', b'\n'), 0o644)
    if not any(name.startswith('opt/herizon/li/') for name in runtime):
        raise ValueError('Missing Herizon application source')
    knowledge = source / 'knowledge' if (source / 'knowledge').is_dir() else source / 'docs/offline'
    for path in knowledge.glob('*.md'):
        if path.is_symlink() or not path.resolve().is_relative_to(source):
            raise ValueError('Unsafe knowledge input')
        runtime['opt/herizon/knowledge/' + path.name] = (path.read_bytes().replace(b'\r\n', b'\n'), 0o644)
    catalog = source / 'app-packs/catalog.json' if (source / 'app-packs/catalog.json').is_file() else source / 'os_image/app_catalog.json'
    runtime['opt/herizon/app-packs/catalog.json'] = (catalog.read_bytes(), 0o644)
    runtime['opt/herizon/runtime-version.json'] = (json.dumps({'version': version}).encode() + b'\n', 0o644)
    root = source / 'os_image/installed'
    system = {'usr/share/doc/herizon-system/copyright': (copyright_notice, 0o644)}
    if calamares_overlay is not None:
        overlay_files, calamares_version = _calamares_overlay_files(calamares_overlay)
        system.update(overlay_files)
        notice_root = root / 'calamares-patch'
        notice = (notice_root / 'NOTICE.md').read_bytes().replace(b'\r\n', b'\n')
        system['usr/share/doc/herizon-system/copyright'] = (copyright_notice + b'\n' + notice, 0o644)
        for path in sorted(notice_root.rglob('*')):
            if path.is_file():
                if path.is_symlink() or not path.resolve().is_relative_to(notice_root):
                    raise ValueError('Unsafe Calamares notice input')
                destination = 'usr/share/doc/herizon-system/calamares-partition/' + path.relative_to(notice_root).as_posix()
                system[destination] = (path.read_bytes().replace(b'\r\n', b'\n'), 0o755 if path.suffix == '.sh' else 0o644)
    def add(destination, source_name, mode=0o644):
        system[destination] = ((root / source_name).read_bytes().replace(b'\r\n', b'\n'), mode)
    for path in (root / 'calamares').rglob('*'):
        if path.is_file() and not path.is_symlink():
            add('etc/calamares/' + path.relative_to(root / 'calamares').as_posix(), path.relative_to(root).as_posix())
    for destination, filename, mode in [
        ('usr/lib/herizon/onboarding-helper', 'onboarding_helper.py', 0o755),
        ('usr/lib/herizon/update-helper', 'update_helper.py', 0o755),
        ('usr/lib/herizon/installer_finalize.py', 'installer_finalize.py', 0o644),
        ('usr/lib/herizon/installer-finalize', 'installer_finalize_entry.py', 0o755),
        ('usr/share/polkit-1/actions/org.jehorizon.herizon.setup.policy', 'org.jehorizon.herizon.setup.policy', 0o644),
        ('usr/share/polkit-1/actions/org.jehorizon.herizon.update.policy', 'org.jehorizon.herizon.update.policy', 0o644),
        ('usr/share/polkit-1/actions/org.jehorizon.herizon.pack.policy', 'org.jehorizon.herizon.pack.policy', 0o644),
        ('usr/share/applications/herizon-setup.desktop', 'herizon-setup.desktop', 0o644),
        ('etc/xdg/autostart/herizon-first-login.desktop', 'herizon-first-login.desktop', 0o644),
        ('usr/share/applications/herizon-updates.desktop', 'herizon-updates.desktop', 0o644),
        ('etc/apt/sources.list.d/herizon.sources', 'herizon.sources', 0o644),
        ('etc/apt/sources.list.d/herizon-backports.sources', 'herizon-backports.sources', 0o644),
        ('etc/apt/preferences.d/herizon-backports', 'backports.conf', 0o644),
    ]:
        add(destination, filename, mode)
    for destination, filename, mode in [
        ('usr/lib/systemd/user/herizon-assistance.service', 'systemd/user/herizon-assistance.service', 0o644),
        ('usr/share/herizon/shell/herizon-assist.bash', 'herizon-assist.bash', 0o644),
        ('etc/profile.d/herizon-assist.sh', 'herizon-assist-hook.sh', 0o644),
        ('etc/xdg/autostart/herizon-assistance-session.desktop', 'herizon-assistance-session.desktop', 0o644),
        ('usr/lib/herizon/assistance-session', 'herizon-assistance-session.sh', 0o755),
        ('usr/share/herizon/gtk/herizon-focus.css', 'herizon-focus.css', 0o644),
        ('usr/share/herizon/resource-policy.json', 'resource-policy.json', 0o644),
        ('usr/share/applications/herizon-search.desktop', 'herizon-search.desktop', 0o644),
        ('usr/lib/herizon/refresh-command-knowledge', 'refresh_command_knowledge.py', 0o755),
        ('etc/apt/apt.conf.d/90herizon-command-knowledge', 'herizon-command-knowledge.conf', 0o644),
    ]:
        add(destination, filename, mode)
    for name, module in [('setup', 'onboarding_ui'), ('updates', 'update_ui')]:
        wrapper = f'#!/bin/sh\nexport PYTHONPATH=/opt/herizon\nexec /usr/bin/python3 -m li.{module} "$@"\n'
        system[f'usr/local/bin/herizon-{name}'] = (wrapper.encode(), 0o755)
    # This fixed app route is updated with the signed system cohort. Exclude
    # user import origins so the observed Packs process has one installed origin.
    # The unset names mirror li.assistance_apps._PACKS_BANNED_ENV_NAMES, the
    # runtime authority for the loader and interpreter redirections that must
    # never reach the Packs process; tests/test_system_packages.py fails if the
    # two sets drift. The names are written out rather than imported because
    # this module also runs inside the ISO build recipe, which must not pull in
    # the ctypes/X11-touching runtime module. A launch started outside
    # RegisteredApps uses this line to scrub the interpreter environment. The
    # caller must also scrub before starting this shell: an unset cannot undo
    # a loader side effect that happened before the first script line.
    packs_wrapper = ('#!/bin/sh\n'
                     'unset LD_AUDIT LD_DEBUG LD_DEBUG_OUTPUT LD_LIBRARY_PATH LD_ORIGIN_PATH LD_PRELOAD PYTHONHOME PYTHONINSPECT PYTHONPYCACHEPREFIX PYTHONSTARTUP PYTHONUSERBASE _PYTHON_SYSCONFIGDATA_NAME\n'
                     'export PYTHONPATH=/opt/herizon:/opt/herizon/python\n'
                     'export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false\n'
                     'cd /opt/herizon || exit 1\n'
                     'exec /usr/bin/python3 -P -s -m li.app_pack_ui\n')
    system['usr/local/bin/herizon-app_pack_ui'] = (packs_wrapper.encode(), 0o755)
    for name, module in [('herizon', 'herizon_cli'), ('herizon-desktop_bubble', 'desktop_bubble'), ('herizon-search','search_ui')]:
        wrapper = ('#!/bin/sh\nexport PYTHONPATH=/opt/herizon:/opt/herizon/python\n'
                   'export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false\n')
        if name == 'herizon-desktop_bubble':
            wrapper += 'export LD_LIBRARY_PATH=/opt/herizon/llama\n'
        wrapper += f'exec /usr/bin/python3 -m li.{module} "$@"\n'
        system[f'usr/local/bin/{name}'] = (wrapper.encode(), 0o755)
    if key_data is not None:
        system['usr/share/keyrings/herizon-archive-keyring.asc'] = (key_data, 0o644)
        source_bytes, mode = system['etc/apt/sources.list.d/herizon.sources']
        system['etc/apt/sources.list.d/herizon.sources'] = (source_bytes.replace(b'Enabled: no', b'Enabled: yes'), mode)
    system['etc/herizon/update-channel.json'] = ((json.dumps({'active': key_data is not None, 'url': 'https://jarvist0254.github.io/herizon-linux/apt/'}) + '\n').encode(), 0o644)
    _deb(paths[0], 'herizon-runtime', version, runtime, 'python3 (>= 3.13), python3-pyside6.qtwidgets, python3-pyside6.qtgui, python3-pyside6.qtcore (>= 6.8)')
    overlay_dependencies = (f', calamares (= {calamares_version}), libc6 (>= 2.32), '
                            'libgcc-s1 (>= 3.0), libkpmcore12 (>= 24.05.2), libqt6core6t64 (>= 6.8.2), '
                            'libqt6gui6 (>= 6.4.0), libqt6widgets6 (>= 6.7.2), libstdc++6 (>= 11)'
                            if calamares_overlay is not None else '')
    _deb(paths[1], 'herizon-system', version, system, f'herizon-runtime (= {version}), herizon-development-tools (= {version}), herizon-cybersecurity-tools (= {version}), sudo, pkexec, polkitd, lightdm, polkit-1-auth-agent, python3-pyside6.qtdbus, util-linux, systemd, dbus-user-session, libx11-6, udisks2, python3-gi, gir1.2-gtk-3.0, scrot' + overlay_dependencies, architecture=system_architecture)
    return paths


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--public-key', type=Path)
    parser.add_argument('--calamares-overlay', type=Path)
    args = parser.parse_args()
    for package in build_packages(args.source, args.output, args.version, args.public_key, args.calamares_overlay):
        print(package)
