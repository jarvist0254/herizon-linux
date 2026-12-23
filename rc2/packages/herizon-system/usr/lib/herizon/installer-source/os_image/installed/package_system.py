"""Build code/system .deb archives without copying personal or runtime state."""
import argparse
import hashlib
import io
import json
import os
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
import tarfile
from li.update_service import _version
from os_image.installed.release_identity import release_text


def stage_sidecar_apt_archives(
    frozen_root: Path | str,
    copied_cache: Path | str,
    manifest_sha256: str,
    catalog: Path | str,
    copy_receipt: Path | str,
    output: Path | str,
    versions_output: Path | str,
    plan_output: Path | str,
) -> dict:
    """Stage the receipt-bound internet APT cache for exact offline client installs."""
    from os_image.installed import install_frozen_app_pack_cache as frozen

    frozen_root = Path(frozen_root)
    copied_cache = Path(copied_cache)
    catalog = Path(catalog)
    copy_receipt = Path(copy_receipt)
    output = Path(os.path.abspath(os.fspath(output)))
    versions_output = Path(os.path.abspath(os.fspath(versions_output)))
    plan_output = Path(os.path.abspath(os.fspath(plan_output)))
    for path in (frozen_root, copied_cache, catalog, copy_receipt, output,
                 versions_output, plan_output):
        frozen._reject_symlink_components(path)
    if not isinstance(manifest_sha256, str) or not frozen.HEX_SHA256.fullmatch(manifest_sha256):
        raise frozen.FrozenCacheInstallError('invalid manifest SHA-256')
    destinations = (output, versions_output, plan_output)
    if len(set(destinations)) != len(destinations):
        raise frozen.FrozenCacheInstallError('output paths must be distinct')
    for destination in destinations:
        if destination.exists() or destination.is_symlink():
            raise frozen.FrozenCacheInstallError('output path must be new')
    if (output == copied_cache.resolve() or copied_cache.resolve() in output.parents
            or output in copied_cache.resolve().parents
            or output == frozen_root.resolve() or frozen_root.resolve() in output.parents
            or output in frozen_root.resolve().parents):
        raise frozen.FrozenCacheInstallError('archive output overlaps a frozen cache input')

    manifest = frozen._read_json(frozen_root / 'manifest.json',
                                 'frozen cache manifest', manifest_sha256)
    if manifest.get('schema') != frozen.MANIFEST_SCHEMA:
        raise frozen.FrozenCacheInstallError('unexpected frozen cache manifest schema')
    pack_ids, catalog_direct = frozen._validate_catalog_binding(manifest, catalog)
    file_rows, _ = frozen._validate_manifest_files(manifest, frozen_root, pack_ids)
    evidence = manifest.get('signed_closure_evidence')
    if not isinstance(evidence, dict):
        raise frozen.FrozenCacheInstallError('signed closure evidence missing')
    metadata_by_sha, metadata_paths = frozen._validate_signed_metadata(evidence, frozen_root)
    versions = frozen._parse_versions(
        frozen_root / frozen.VERSIONS_FILE, file_rows[frozen.VERSIONS_FILE], catalog_direct)
    frozen._validate_direct_identities(
        evidence, catalog_direct, file_rows, versions, metadata_by_sha, metadata_paths)

    receipt = frozen._read_json(copy_receipt, 'frozen cache copy receipt')
    expected_rows = [dict(row) for _, row in sorted(file_rows.items())]
    if (receipt.get('status') != 'FROZEN_CACHE_HASHES_VERIFIED_COPIED'
            or receipt.get('manifest_sha256') != manifest_sha256
            or receipt.get('catalog_sha256') != manifest.get('catalog_sha256')
            or receipt.get('signed_closure_status') != frozen.PACKAGES_STATUS
            or receipt.get('copied_files') != expected_rows):
        raise frozen.FrozenCacheInstallError('frozen cache copy receipt does not match pinned manifest')

    package_names = ('freerdp3-x11', 'openssh-client')
    direct_versions = {}
    for package in package_names:
        key = ('internet', package)
        if key not in catalog_direct or key not in versions or key in direct_versions:
            raise frozen.FrozenCacheInstallError(f'missing or duplicate direct internet package version: {package}')
        version = versions[key]
        if not frozen.VERSION_TOKEN.fullmatch(version):
            raise frozen.FrozenCacheInstallError(f'malformed direct internet package version: {package}')
        direct_versions[package] = version

    internet_rows = [row for row in expected_rows
                     if row['path'].startswith('internet/') and row['path'].endswith('.deb')]
    expected_names = {row['path'].split('/', 1)[1] for row in internet_rows}
    if not internet_rows or len(expected_names) != len(internet_rows):
        raise frozen.FrozenCacheInstallError('internet package archive closure is empty or duplicated')
    internet_dir = copied_cache / 'internet'
    frozen._reject_symlink_components(internet_dir)
    try:
        actual_names = set()
        for child in internet_dir.iterdir():
            frozen._reject_symlink_components(child)
            info = child.lstat()
            if not child.is_file() or child.suffix != '.deb':
                raise frozen.FrozenCacheInstallError('unexpected copied internet cache entry')
            actual_names.add(child.name)
    except OSError as exc:
        raise frozen.FrozenCacheInstallError('copied internet cache unavailable') from exc
    if actual_names != expected_names:
        raise frozen.FrozenCacheInstallError('copied internet archives differ from receipt')

    staged_rows = []
    folded_names = set()
    parent = output.parent
    parent.mkdir(parents=True, exist_ok=True)
    frozen._reject_symlink_components(parent)
    if not parent.is_dir():
        raise frozen.FrozenCacheInstallError('archive output parent must be a directory')
    with tempfile.TemporaryDirectory(prefix='.herizon-sidecar-apt-archives-', dir=parent) as temporary:
        stage = Path(temporary)
        for row in internet_rows:
            name = row['path'].split('/', 1)[1]
            if name.casefold() in folded_names:
                raise frozen.FrozenCacheInstallError('duplicate internet archive filename')
            folded_names.add(name.casefold())
            source = copied_cache / 'internet' / name
            frozen._copy_verified(source, stage / name, row)
            staged_rows.append({'path': name, 'bytes': row['bytes'], 'sha256': row['sha256']})
        staged_rows.sort(key=lambda row: row['path'])
        versions_text = ''.join(f'{name}={direct_versions[name]}\n' for name in sorted(package_names))
        plan = {
            'schema': 'herizon-sidecar-apt-plan-v1',
            'manifest_sha256': manifest_sha256,
            'catalog_sha256': manifest['catalog_sha256'],
            'signed_closure_status': frozen.PACKAGES_STATUS,
            'direct_packages': [f'{name}={direct_versions[name]}' for name in sorted(package_names)],
            'staged_files': staged_rows,
        }
        if output.exists() or output.is_symlink() or versions_output.exists() or plan_output.exists():
            raise frozen.FrozenCacheInstallError('output path appeared during archive staging')
        os.replace(stage, output)
    try:
        with versions_output.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(versions_text)
            stream.flush()
            os.fsync(stream.fileno())
        with plan_output.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(json.dumps(plan, sort_keys=True, separators=(',', ':')) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        raise
    return plan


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


PACKAGE_CONTROL_SCRIPTS = ('preinst', 'postinst', 'prerm', 'postrm')


def _deb(path, package, version, files, depends, architecture='all', scripts=None):
    _version(version)
    if architecture not in {'all', 'amd64'}:
        raise ValueError('Unsupported package architecture')
    control = f'Package: {package}\nVersion: {version}\nArchitecture: {architecture}\nMaintainer: JE Herizon LLC <support@jehorizon.com>\nSection: misc\nPriority: optional\nDepends: {depends}\nDescription: Herizon installed system integration\n'
    controls = {'control': (control.encode(), 0o644)}
    for name, (body, mode) in sorted((scripts or {}).items()):
        if name not in PACKAGE_CONTROL_SCRIPTS:
            raise ValueError(f'Unsupported control member {name}')
        if mode != 0o755:
            # dpkg refuses to run a maintainer script it cannot execute, so an
            # archive carrying one at 0644 would look installed and do nothing.
            raise ValueError(f'Control script {name} must ship 0755')
        if not body.startswith(b'#!/bin/sh\n'):
            raise ValueError(f'Control script {name} must be a /bin/sh script')
        if b'\r\n' in body:
            raise ValueError(f'Control script {name} must not carry CRLF')
        controls[name] = (body, mode)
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


UPDATE_NOTIFIER_SESSION_PATH = '/usr/lib/herizon/update-notifier-session'
UPDATE_CHECK_TIMER_UNIT = 'herizon-update-check.timer'
UPDATE_NOTIFIER_SYSTEMCTL_PATH = '/usr/bin/systemctl'
# The session variables the notifier autostart entry may forward. The list is
# closed here and each name is a literal in the generated file: only names are
# forwarded, never values, so no environment value can become a command word.
UPDATE_NOTIFIER_SESSION_VARIABLES = ('DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS',
                                     'WAYLAND_DISPLAY', 'XDG_SESSION_ID', 'XDG_CURRENT_DESKTOP')


def update_notifier_session_wrapper() -> str:
    """The fixed updater session wiring the notifier autostart entry requires.

    Generated content, not a source asset: the updater owns the desktop entry and
    the two user units, this owns only the one executable they can point at. It
    checks that the caller is a signed-in unprivileged user with a graphical XFCE
    session and that user's own runtime directory, forwards the existing session
    variable names to that user's manager, and starts exactly the passive
    availability timer. It accepts no argument, reads no value into a command,
    builds no shell string, names no manager other than ``--user``, and performs
    no availability refresh, no package operation and no privilege escalation.
    """
    return '\n'.join((
        '#!/bin/sh',
        '# Herizon notifier session wiring. Generated by the Herizon system packager',
        '# and shipped as a root-owned 0755 file at ' + UPDATE_NOTIFIER_SESSION_PATH + '.',
        '# Every path, unit and variable word below is a constant of this file.',
        'set -u',
        'umask 077',
        "readonly SYSTEMCTL_PATH='" + UPDATE_NOTIFIER_SYSTEMCTL_PATH + "'",
        "readonly ID_PATH='/usr/bin/id'",
        "readonly STAT_PATH='/usr/bin/stat'",
        "readonly RUNTIME_DIR_PREFIX='/run/user/'",
        "readonly TIMER_UNIT='" + UPDATE_CHECK_TIMER_UNIT + "'",
        '# The autostart entry takes no parameter, so one is a misuse to refuse.',
        'if [ "$#" -ne 0 ]; then',
        '  exit 1',
        'fi',
        'uid=$("$ID_PATH" -u 2>/dev/null) || exit 1',
        'case "$uid" in',
        "  ''|*[!0-9]*) exit 1 ;;",
        'esac',
        '# Never the privileged manager and never the machine manager.',
        'if [ "$uid" -le 0 ]; then',
        '  exit 1',
        'fi',
        '# A graphical XFCE session only, matching the owning desktop entry.',
        'case "${XDG_CURRENT_DESKTOP:-}" in',
        '  *[Xx][Ff][Cc][Ee]*) ;;',
        '  *) exit 0 ;;',
        'esac',
        'if [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then',
        '  exit 0',
        'fi',
        "# The runtime directory must be this uid's own real directory.",
        'if [ -z "${XDG_RUNTIME_DIR:-}" ] ||',
        '   [ "${XDG_RUNTIME_DIR:-}" != "$RUNTIME_DIR_PREFIX$uid" ]; then',
        '  exit 0',
        'fi',
        'if [ -L "${XDG_RUNTIME_DIR:-}" ] || [ ! -d "${XDG_RUNTIME_DIR:-}" ]; then',
        '  exit 0',
        'fi',
        'if [ "$("$STAT_PATH" -c \'%u\' "${XDG_RUNTIME_DIR:-}" 2>/dev/null)" != "$uid" ]; then',
        '  exit 0',
        'fi',
        '# Names only, and only the ones that exist. The count guard below is what',
        '# keeps import-environment from ever running bare, which would forward the',
        '# whole environment instead of exactly these six names.',
        'set --',
        'if [ -n "${DISPLAY:-}" ]; then set -- "$@" DISPLAY; fi',
        'if [ -n "${XAUTHORITY:-}" ]; then set -- "$@" XAUTHORITY; fi',
        'if [ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ]; then',
        '  set -- "$@" DBUS_SESSION_BUS_ADDRESS',
        'fi',
        'if [ -n "${WAYLAND_DISPLAY:-}" ]; then set -- "$@" WAYLAND_DISPLAY; fi',
        'if [ -n "${XDG_SESSION_ID:-}" ]; then set -- "$@" XDG_SESSION_ID; fi',
        'if [ -n "${XDG_CURRENT_DESKTOP:-}" ]; then set -- "$@" XDG_CURRENT_DESKTOP; fi',
        'if [ "$#" -gt 0 ]; then',
        '  "$SYSTEMCTL_PATH" --user import-environment "$@" >/dev/null 2>&1 || :',
        'fi',
        '"$SYSTEMCTL_PATH" --user start "$TIMER_UNIT"',
        '',
    ))


def _update_notifier_session_files(source: Path | None = None):
    """Ship the fixed wrapper and its three existing user-session assets.

    These files are inert until the signed-in XFCE autostart calls the wrapper;
    the desktop entry only starts the user's passive availability timer. Packaging
    them enables no service and changes no package state.
    """
    root = Path(source) if source is not None else Path(__file__).resolve().parents[2]
    root = root.resolve(strict=True)
    installed = root / 'os_image' / 'installed'
    files = {
        'usr/lib/systemd/user/herizon-update-check.service':
            installed / 'systemd' / 'user' / 'herizon-update-check.service',
        'usr/lib/systemd/user/herizon-update-check.timer':
            installed / 'systemd' / 'user' / 'herizon-update-check.timer',
        'etc/xdg/autostart/herizon-update-notifier-session.desktop':
            installed / 'herizon-update-notifier-session.desktop',
    }
    packaged = {UPDATE_NOTIFIER_SESSION_PATH.lstrip('/'): (
        update_notifier_session_wrapper().encode('utf-8'), 0o755)}
    for destination, path in files.items():
        if path.is_symlink() or not path.resolve(strict=True).is_relative_to(root):
            raise ValueError('Unsafe update notifier session asset')
        packaged[destination] = (path.read_bytes(), 0o644)
    return packaged


def _sidecar_installer_files(source):
    """Own the role handoff, the headless generator, the live-session predicate
    and the fixed mode broker in the signed system cohort.

    Python isolated mode removes the script directory from its import path.
    The fixed bootstrap adds only the administrator-owned helper directory;
    the reviewed implementation and shared role authority remain exact copies.
    Merely packaging these files enrolls no device and starts no service, and
    packaging a fixed helper is not packaging a broker: none of these accepts a
    path, a command or shell input. The live-only polkit rule and the live-only
    LightDM configuration are deliberately NOT packaged here -- they belong to
    the live image only and installed finalization removes them from a target.
    """
    source = Path(source)
    root = source / 'os_image/installed'
    files = {}
    for destination, path, mode in (
        ('usr/lib/herizon/installer_preflight.py', root / 'installer_preflight.py', 0o644),
        ('usr/lib/herizon/sidecar_mode.py', source / 'li/sidecar_mode.py', 0o644),
        ('usr/lib/systemd/system-generators/herizon-sidecar-mode-generator',
         root / 'sidecar_mode_generator.py', 0o755),
        ('usr/lib/herizon/live_session.py', root / 'live_session.py', 0o644),
        ('usr/lib/systemd/system-generators/herizon-live-autologin-generator',
         root / 'live_session_generator.py', 0o755),
        ('usr/lib/herizon/sidecar_mode_control.py', root / 'sidecar_mode_control.py', 0o644),
    ):
        files[destination] = (path.read_bytes().replace(b'\r\n', b'\n'), mode)
    bootstraps = {
        'usr/lib/herizon/installer-preflight': (
            "#!/usr/bin/python3 -I\n"
            "import sys\n"
            "sys.path.insert(0, '/usr/lib/herizon')\n"
            "from installer_preflight import main\n"
            "raise SystemExit(main())\n"
        ),
        'usr/lib/herizon/live-session-check': (
            "#!/usr/bin/python3 -I\n"
            "import sys\n"
            "sys.path.insert(0, '/usr/lib/herizon')\n"
            "from live_session import main\n"
            "raise SystemExit(main())\n"
        ),
        'usr/lib/herizon/sidecar-mode-control': (
            "#!/usr/bin/python3 -I\n"
            "import sys\n"
            "sys.path.insert(0, '/usr/lib/herizon')\n"
            "from sidecar_mode_control import main\n"
            "raise SystemExit(main())\n"
        ),
    }
    for destination, bootstrap in bootstraps.items():
        files[destination] = (bootstrap.encode(), 0o755)
    policy = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE policyconfig PUBLIC "-//freedesktop//DTD polkit Policy Configuration 1.0//EN" '
        '"http://www.freedesktop.org/software/polkit/policyconfig-1.dtd">\n'
        '<policyconfig>\n'
        '  <action id="org.jehorizon.herizon.install">\n'
        '    <description>Install Herizon</description>\n'
        '    <message>Authenticate to install Herizon on your selected disk</message>\n'
        '    <defaults><allow_any>no</allow_any><allow_inactive>no</allow_inactive>'
        '<allow_active>auth_admin</allow_active></defaults>\n'
        '    <annotate key="org.freedesktop.policykit.exec.path">'
        '/usr/lib/herizon/installer-preflight</annotate>\n'
        '    <annotate key="org.freedesktop.policykit.exec.allow_gui">true</annotate>\n'
        '  </action>\n'
        '</policyconfig>\n'
    )
    files['usr/share/polkit-1/actions/org.jehorizon.herizon.install.policy'] = (
        policy.encode(), 0o644)
    return files


def _sidecar_ui_files(source):
    """Install the unprivileged Qt entry point from the runtime source cohort."""
    source = Path(source)
    desktop = source / 'os_image/installed/herizon-sidecar-control.desktop'
    bootstrap = (
        "#!/usr/bin/python3 -I\n"
        "import runpy\n"
        "import sys\n"
        "sys.path.insert(0, '/opt/herizon')\n"
        "runpy.run_module('li.sidecar_control_center', run_name='__main__')\n"
    )
    return {
        'usr/local/bin/herizon-sidecar-control': (bootstrap.encode(), 0o755),
        'usr/share/applications/herizon-sidecar-control.desktop':
            (desktop.read_bytes().replace(b'\r\n', b'\n'), 0o644),
    }


def _download_0ad_files(source):
    """Package only the fixed terminal installer and its Games menu entry."""
    source = Path(source).resolve(strict=True)
    files = {}
    for destination, filename, mode in (
        ('usr/local/bin/herizon-install-0ad', 'herizon-install-0ad.sh', 0o755),
        ('usr/share/applications/herizon-0ad-download.desktop', 'herizon-0ad-download.desktop', 0o644),
    ):
        path = source / 'os_image/installed' / filename
        if path.is_symlink() or not path.resolve(strict=True).is_relative_to(source):
            raise ValueError('Unsafe 0 A.D. download input')
        files[destination] = (path.read_bytes().replace(b'\r\n', b'\n'), mode)
    return files


CORE_SETTINGS_HELPER_PATH = '/usr/lib/herizon/herizon-core-settings-helper'
CORE_SETTINGS_HELPER_SOURCE = 'os_image/installed/core_settings_helper.c'
CORE_SETTINGS_HELPER_COMPILER = '/usr/bin/cc'
CORE_SETTINGS_HELPER_ARCHITECTURE = 'amd64'
CORE_SETTINGS_HELPER_COMPILE_ARGUMENTS = ('-std=c11', '-O2', '-Wall', '-Wextra', '-Werror')
CORE_SETTINGS_HELPER_COMPILE_TIMEOUT_SECONDS = 120
CORE_SETTINGS_HELPER_MAX_IMAGE_BYTES = 4 * 1024 * 1024
# The ELF header fields a shipped image has to carry: EI_CLASS, EI_DATA, e_type
# and e_machine. ET_DYN is the position-independent executable a current compiler
# produces; a relocatable object is not an image and is refused.
CORE_SETTINGS_HELPER_ELF_CLASS_64 = 2
CORE_SETTINGS_HELPER_ELF_DATA_LITTLE_ENDIAN = 1
CORE_SETTINGS_HELPER_ELF_TYPES = (2, 3)
CORE_SETTINGS_HELPER_ELF_MACHINES = {'amd64': 0x3E}


def native_settings_helper_command(compiler: str, translation_unit: Path, image: Path) -> tuple:
    """The one compile command: an argv list, no shell, no downloaded toolchain.

    Nothing here is selected by the package consumer. The compiler is a fixed
    system path, the translation unit is the packaged source file, and the output
    is a throwaway staging path inside the builder's own temporary directory.
    """
    return (compiler, *CORE_SETTINGS_HELPER_COMPILE_ARGUMENTS,
            '-o', str(image), str(translation_unit))


def native_settings_helper_architecture(payload, architecture: str = CORE_SETTINGS_HELPER_ARCHITECTURE) -> str:
    """Check built bytes against the architecture they would be shipped as.

    Every refusal is about the payload itself, never about a name: a script (the
    failure this correction removes, and an identity the core cannot authorize), a
    relocatable object, a foreign or misaligned ELF, a truncated or oversized image
    and an unsupported package architecture all end the build.
    """
    if architecture not in CORE_SETTINGS_HELPER_ELF_MACHINES:
        raise ValueError(f'Unsupported native settings helper architecture {architecture!r}')
    if not isinstance(payload, (bytes, bytearray)):
        raise ValueError('The native settings helper payload must be compiled bytes')
    if not 0x40 < len(payload) <= CORE_SETTINGS_HELPER_MAX_IMAGE_BYTES:
        raise ValueError('The native settings helper image is not a plausible compiled payload')
    if bytes(payload[:4]) != b'\x7fELF':
        raise ValueError('The native settings helper is not a compiled executable image')
    if payload[4] != CORE_SETTINGS_HELPER_ELF_CLASS_64:
        raise ValueError('The native settings helper is not a 64-bit executable image')
    if payload[5] != CORE_SETTINGS_HELPER_ELF_DATA_LITTLE_ENDIAN:
        raise ValueError('The native settings helper is not a little-endian executable image')
    if int.from_bytes(payload[16:18], 'little') not in CORE_SETTINGS_HELPER_ELF_TYPES:
        raise ValueError('The native settings helper is not an executable image')
    machine = int.from_bytes(payload[18:20], 'little')
    expected = CORE_SETTINGS_HELPER_ELF_MACHINES[architecture]
    if machine != expected:
        raise ValueError(
            f'The native settings helper was built for machine {machine:#06x}, but the '
            f'{architecture} package requires {expected:#06x}')
    return architecture


def compile_native_settings_helper(source: Path | str, *, compiler: str = CORE_SETTINGS_HELPER_COMPILER,
                                   architecture: str = CORE_SETTINGS_HELPER_ARCHITECTURE) -> bytes:
    """Build the owner bridge at package-build time and return the bytes to ship.

    The installed image never compiles anything and needs no compiler: this runs
    while the archive is made, and its output is the packaged file. A missing
    compiler, a compiler that says no, and a payload that is not an executable
    image for the declared architecture all raise here, and nothing they can turn
    into: the generated script this replaces was the bug, never a fallback.
    """
    source = Path(source).resolve(strict=True)
    if architecture not in CORE_SETTINGS_HELPER_ELF_MACHINES:
        raise ValueError(f'Unsupported native settings helper architecture {architecture!r}')
    translation_unit = source / CORE_SETTINGS_HELPER_SOURCE
    if not translation_unit.is_file():
        raise ValueError('The native settings helper source is missing from the package inputs')
    if translation_unit.is_symlink() or not translation_unit.resolve(strict=True).is_relative_to(source):
        raise ValueError('Unsafe native settings helper input')
    image_name = PurePosixPath(CORE_SETTINGS_HELPER_PATH).name
    with tempfile.TemporaryDirectory(prefix='.herizon-core-settings-helper-') as staging:
        image = Path(staging) / image_name
        try:
            outcome = subprocess.run(
                native_settings_helper_command(compiler, translation_unit, image),
                capture_output=True, timeout=CORE_SETTINGS_HELPER_COMPILE_TIMEOUT_SECONDS, check=False)
        except FileNotFoundError:
            raise ValueError(
                f'Building the native settings helper needs {compiler}, which is not installed') from None
        except subprocess.TimeoutExpired:
            raise ValueError('The native settings helper did not finish compiling in time') from None
        except OSError as failure:
            raise ValueError(f'The native settings helper could not be compiled: {failure}') from failure
        if outcome.returncode != 0:
            detail = (outcome.stderr or b'').decode('utf-8', errors='replace')[-500:].strip()
            raise ValueError(
                f'The native settings helper failed to compile (exit {outcome.returncode}): {detail}')
        if image.is_symlink() or not image.is_file():
            raise ValueError('The native settings helper compiler produced no executable image')
        payload = image.read_bytes()
    native_settings_helper_architecture(payload, architecture)
    return payload


CORE_SYSTEMD_PRESET = (
    '# Herizon native search core startup defaults.\n'
    '#\n'
    '# This file only states the default an integrator asks systemd to apply; it\n'
    '# is inert data. Packaging it enables, starts, stops or reinstalls nothing,\n'
    '# and the socket stays a private AF_UNIX endpoint with no network listener.\n'
    'enable herizon-core.socket\n'
    'enable herizon-core.service\n'
    'enable herizon-core-operations.socket\n'
)

#: Where the runtime directory's creator is declared, and what it is declared in
#: the payload. A .socket unit cannot produce the shape the core needs: its
#: DirectoryMode= does create a missing parent, but SocketGroup= is applied to the
#: socket inode and never to that directory, so fresh activation put
#: /run/herizon-core down root:root and an enrolled nonroot peer was refused with
#: EACCES before the service behind the socket could be activated at all. The one
#: rule beside this constant creates it root:sudo 0710 during sysinit, which the
#: socket unit is ordered after -- the same ownership and mode the service's
#: User=, Group= and RuntimeDirectoryMode= and the socket's SocketGroup= and
#: DirectoryMode= already state, restated and never widened. It ships under
#: /usr/lib, where an integrator's own /etc or /run rule overrides it by name, and
#: it is inert data: packaging it creates no directory and runs no service.
#:
#: Packaging it, though, was the whole of it, and that is the gap this correction
#: closes. tmpfiles.d rules and unit aliases are applied at boot by
#: systemd-tmpfiles-setup.service and by the symlinks under
#: /etc/systemd/system/<target>.wants, so a cohort that only ships the rule and the
#: units leaves a freshly installed system with neither a directory nor an alias
#: until something reboots it: the socket was never enabled, so cold boot activated
#: nothing at all, and after an update the rule had never been applied to the live
#: /run, so the first peer to connect was refused before the service behind the
#: socket could be started. The startup integration below is what makes the two
#: shipped artifacts take effect.
CORE_TMPFILES_DESTINATION = 'usr/lib/tmpfiles.d/herizon-core.conf'
CORE_TMPFILES_SOURCE = 'os_image/installed/tmpfiles.d/herizon-core.conf'

#: The package-owned startup helper, and every fixed word it is allowed to act on.
#: One helper, two actions, no argument but the action: the install root comes only
#: from DPKG_ROOT, which dpkg itself exports, so nothing on the command line can
#: select a path, a command or a unit, and no shell string is ever assembled.
CORE_STARTUP_HELPER_PATH = '/usr/lib/herizon/herizon-core-startup'
CORE_STARTUP_ACTIONS = ('apply', 'undo')
#: The closed set of absolute paths the helper may touch. They are the same paths
#: the pinned units and rule already state, restated here as constants, and the test
#: suite fails if a literal outside this set ever enters the generated file.
CORE_STARTUP_TMPFILES_BINARY = '/usr/bin/systemd-tmpfiles'
CORE_STARTUP_SYSTEMCTL_BINARY = '/usr/bin/systemctl'
CORE_STARTUP_POLICY_RC_D_PATH = '/usr/sbin/policy-rc.d'
CORE_STARTUP_LIVE_MANAGER_PATH = '/run/systemd/system'
CORE_STARTUP_RULE_PATH = '/' + CORE_TMPFILES_DESTINATION
CORE_STARTUP_SOCKET_UNIT = 'herizon-core.socket'
CORE_STARTUP_SOCKET_PATH = '/usr/lib/systemd/system/herizon-core.socket'
CORE_STARTUP_WANTS_PATH = '/etc/systemd/system/sockets.target.wants'
CORE_STARTUP_ALIAS_PATH = CORE_STARTUP_WANTS_PATH + '/' + CORE_STARTUP_SOCKET_UNIT
CORE_OPERATION_SOCKET_PATH = '/usr/lib/systemd/system/herizon-core-operations.socket'
CORE_OPERATION_ALIAS_PATH = CORE_STARTUP_WANTS_PATH + '/herizon-core-operations.socket'
CORE_STARTUP_RUNTIME_PATH = '/run/herizon-core'
CORE_STARTUP_RUNTIME_MODE = '0710'
#: The wants directory the alias is created in. It is a directory systemd reads at
#: boot, so it is 0755 and not the runtime directory's 0710: the two are different
#: contracts and borrowing one mode for both would be a second, unintended rule.
CORE_STARTUP_WANTS_MODE = '0755'
#: Where an integrator overrides or masks the shipped rule by name, per
#: tmpfiles.d(5). Both paths are checked before anything is applied: an empty
#: override file is a deliberate mask, and re-applying /usr/lib's copy over it
#: would put this package in charge of a decision the integrator already made.
CORE_STARTUP_RULE_OVERRIDES = ('/etc/tmpfiles.d/herizon-core.conf',
                               '/run/tmpfiles.d/herizon-core.conf')
#: The owner the shipped rule states, read back the way stat(1) prints it: %u %G is
#: '0 sudo', so root plus the enrolled administrative group and nothing else.
CORE_STARTUP_RUNTIME_OWNER = '0 sudo'
CORE_STARTUP_UTILITIES = {
    'ln': '/usr/bin/ln',
    'mkdir': '/usr/bin/mkdir',
    'chmod': '/usr/bin/chmod',
    'stat': '/usr/bin/stat',
    'readlink': '/usr/bin/readlink',
    'rm': '/usr/bin/rm',
    'id': '/usr/bin/id',
}

#: The manager verbs the helper may ever name. daemon-reload tells the machine
#: manager to re-read unit files; it starts, stops and restarts nothing, so the
#: standing restriction that installing this payload starts no service still holds,
#: and it is additionally gated on policy-rc.d below.
CORE_STARTUP_SYSTEMCTL_COMMAND = 'daemon-reload'
#: The manager verbs no Herizon startup artifact may ever contain. This is the
#: service-start restriction expressed as a build-time refusal rather than a comment.
CORE_STARTUP_FORBIDDEN_SYSTEMCTL_COMMANDS = (
    'start', 'stop', 'restart', 'reload', 'try-restart', 'reload-or-restart',
    'reload-or-try-restart', 'enable', 'disable', 'preset', 'enable-or-start',
    'enable-or-restart', 'kill', 'freeze', 'thaw', 'mask', 'unmask', 'link',
)
#: The dpkg transaction steps each control artifact answers to, declared here so the
#: generated case arms and the tests read from one list. Every other step -- and every
#: abort and failed step -- exits 0 doing nothing, because an interrupted transaction
#: must not be helped into a half-applied state. dpkg always runs configure last, for
#: an install and for an upgrade alike, which is why configure is the only step here
#: that does work.
CORE_POSTINST_STEPS = ('configure',)
CORE_PRERM_STEPS = ('remove', 'purge', 'disappear')


def core_startup_helper_script() -> str:
    """The generated startup helper the package's own maintainer scripts call.

    Generated content, like the notifier session wrapper beside it, and shipped
    root-owned 0755 at ``CORE_STARTUP_HELPER_PATH``. What it does, in this order:

      1. refuse anything but the two fixed actions, and refuse a DPKG_ROOT that is
         not absolute -- the only root it will ever act on is the one dpkg names;
      2. require the shipped rule and the shipped socket unit to be present, so a
         half-installed cohort cannot be "enabled" into a dangling alias;
      3. apply the shipped rule with the real systemd-tmpfiles, which is the binary
         that will apply it at boot, so install/update and cold boot run one code
         path against one rule;
      4. verify the end state -- a directory, not a symlink, exactly 0710, and when
         the caller is root exactly '0 sudo' -- and stop there if it does not hold;
      5. only then create the /etc/systemd/system/sockets.target.wants alias that
         makes cold boot activate the socket;
      6. notify the manager with daemon-reload alone, and only when a manager is
         actually live, the install is not into a foreign root, and policy-rc.d
         permits it.

    Step 4 before step 5 is the point. systemd-tmpfiles reports a garbled rule with
    exit status 0 (measured on systemd 257: a truncated 'd /run/herizon-core' line
    creates the directory at 0755, world-listable, and says nothing; a path that is
    already a file or a symlink warns and also exits 0), so an exit-status check
    alone would wave a broken layout through to activation. The end state is what
    gets tested, and nothing that can activate a socket happens before it holds.

    Deliberate asymmetries, each one a restriction rather than a convenience:
    policy-rc.d gates manager contact only, never the two inert filesystem steps,
    because the inherited live image ships the blanket deny body
    ``#!/bin/sh\\nexit 101\\n`` as its policy and gating the alias on it would leave
    the socket un-enabled at cold boot -- the very defect being fixed; an unknown
    policy-rc.d return code is treated as refusal, which is stricter than
    deb-systemd-invoke's documented fall-through; no unit is ever started, stopped
    or restarted, so installing, upgrading or removing this package starts nothing;
    and the preset this cohort ships stays inert documentation, because enabling is
    done here explicitly instead of assuming anything applies it.
    """
    lines = [
        '#!/bin/sh',
        '# Herizon native search core startup integration. Generated by the Herizon',
        '# system packager and shipped root-owned 0755 at ' + CORE_STARTUP_HELPER_PATH + '.',
        '# Every path, unit, mode, command and word below is a constant of this file.',
        '#',
        '# The shipped tmpfiles rule and the shipped units are inert until something',
        '# applies them. This helper is that something, and it is the only thing the',
        "# package's maintainer scripts can call.",
        'set -u',
        "readonly TMPFILES_PATH='" + CORE_STARTUP_TMPFILES_BINARY + "'",
        "readonly SYSTEMCTL_PATH='" + CORE_STARTUP_SYSTEMCTL_BINARY + "'",
        "readonly POLICY_RC_D_PATH='" + CORE_STARTUP_POLICY_RC_D_PATH + "'",
        "readonly LIVE_MANAGER_PATH='" + CORE_STARTUP_LIVE_MANAGER_PATH + "'",
        "readonly RULE_PATH='" + CORE_STARTUP_RULE_PATH + "'",
        "readonly SOCKET_UNIT='" + CORE_STARTUP_SOCKET_UNIT + "'",
        "readonly SOCKET_PATH='" + CORE_STARTUP_SOCKET_PATH + "'",
        "readonly WANTS_PATH='" + CORE_STARTUP_WANTS_PATH + "'",
        "readonly WANTS_MODE='" + CORE_STARTUP_WANTS_MODE + "'",
        "readonly ALIAS_PATH='" + CORE_STARTUP_ALIAS_PATH + "'",
        "readonly OP_SOCKET_PATH='" + CORE_OPERATION_SOCKET_PATH + "'",
        "readonly OP_ALIAS_PATH='" + CORE_OPERATION_ALIAS_PATH + "'",
        "readonly RUNTIME_PATH='" + CORE_STARTUP_RUNTIME_PATH + "'",
        "readonly RUNTIME_MODE='" + CORE_STARTUP_RUNTIME_MODE + "'",
        "readonly RUNTIME_OWNER='" + CORE_STARTUP_RUNTIME_OWNER + "'",
        "readonly SYSCTL_ACTION='" + CORE_STARTUP_SYSTEMCTL_COMMAND + "'",
    ]
    for name, path in CORE_STARTUP_UTILITIES.items():
        lines.append("readonly %s_PATH='%s'" % (name.upper(), path))
    lines += [
        '# The two words this helper answers to. Anything else, or anything more,',
        '# is refused before a single path is named.',
        'if [ "$#" -ne 1 ]; then',
        "  printf '%s: exactly one fixed action argument is required\\n' \"$0\" >&2",
        '  exit 2',
        'fi',
        "case \"$1\" in",
        "  '" + CORE_STARTUP_ACTIONS[0] + "'|'" + CORE_STARTUP_ACTIONS[1] + "') ;;",
        '  *)',
        ("    printf '%s: refusing action other than " + CORE_STARTUP_ACTIONS[0] +
         ' or ' + CORE_STARTUP_ACTIONS[1] + "\\n' \"$0\" >&2"),
        '    exit 2',
        '    ;;',
        'esac',
        'action="$1"',
        "# The install root is dpkg's to state and nobody else's. It is never read",
        '# from the arguments, and a value that is not absolute is refused.',
        'root="${DPKG_ROOT:-}"',
        'if [ -n "$root" ]; then',
        '  case "$root" in',
        '    /*) ;;',
        '    *)',
        "      printf '%s: DPKG_ROOT must be an absolute path\\n' \"$0\" >&2",
        '      exit 2',
        '      ;;',
        '  esac',
        'fi',
        '# stat(1) prints a mode without its leading zero, so compare like compares.',
        'runtime_mode_octal="${RUNTIME_MODE#0}"',
        '# A staged root has no running manager inside it, so the manager this',
        '# helper could ever speak to is the one whose files are already live.',
        'if [ -z "$root" ] && [ -d "$LIVE_MANAGER_PATH" ]; then',
        '  manager_live=true',
        'else',
        '  manager_live=false',
        'fi',
        'fail() {',
        "  printf 'herizon-core-startup: %s\\n' \"$1\" >&2",
        '  exit 1',
        '}',
        '# The contracted runtime directory, verified rather than assumed: a real',
        '# directory, never a symlink, at exactly the mode the rule and both units',
        '# state, and owned by root plus the enrolled group whenever the caller is',
        '# root enough to be told otherwise.',
        'verify_runtime_directory() {',
        '  if [ -L "${root}${RUNTIME_PATH}" ] || [ ! -d "${root}${RUNTIME_PATH}" ]; then',
        '    return 1',
        '  fi',
        "  mode=\"$(\"$STAT_PATH\" -c '%a' \"${root}${RUNTIME_PATH}\" 2>/dev/null)\" || return 1",
        '  if [ "$mode" != "$runtime_mode_octal" ]; then',
        "    printf 'herizon-core-startup: %s is mode %s, not %s\\n' \\",
        '      "${root}${RUNTIME_PATH}" "$mode" "$RUNTIME_MODE" >&2',
        '    return 1',
        '  fi',
        "  uid=\"$(\"$ID_PATH\" -u 2>/dev/null)\" || return 1",
        '  if [ "$uid" = "0" ]; then',
        "    owner=\"$(\"$STAT_PATH\" -c '%u %G' \"${root}${RUNTIME_PATH}\" 2>/dev/null)\" || return 1",
        '    if [ "$owner" != "$RUNTIME_OWNER" ]; then',
        "      printf 'herizon-core-startup: %s is owned by %s, not %s\\n' \\",
        '        "${root}${RUNTIME_PATH}" "$owner" "$RUNTIME_OWNER" >&2',
        '      return 1',
        '    fi',
        '  fi',
        '  return 0',
        '}',
        '# An integrator names their own rule over the shipped one, or masks it with',
        '# an empty file of the same name. Either way the decision is theirs and this',
        "# package does not overwrite it: it simply will not enable what it cannot",
        '# see, which the verification step below still enforces.',
        'rule_is_overridden() {',
        '  if [ -e "${root}$1" ]; then',
        '    return 0',
        '  fi',
        '  return 1',
        '}',
        '# policy-rc.d governs talking to a manager and nothing else. It is consulted',
        '# at the staged root when one is in effect, exactly as deb-systemd-invoke',
        '# does, for the one unit this package owns and the one verb it might use.',
        '# 0 and 104 permit; 101 refuses; any other status is treated as refusal too,',
        '# which is stricter than deb-systemd-invoke and cannot start anything.',
        'policy_permits_manager_contact() {',
        '  policy="${root}${POLICY_RC_D_PATH}"',
        '  if [ ! -x "$policy" ]; then',
        '    return 0',
        '  fi',
        '  "$policy" "$SOCKET_UNIT" "$SYSCTL_ACTION" >&2',
        '  status=$?',
        '  if [ "$status" -eq 0 ] || [ "$status" -eq 104 ]; then',
        '    return 0',
        '  fi',
        '  if [ "$status" -ne 101 ]; then',
        "    printf 'herizon-core-startup: %s gave %s, not contacting the manager\\n' \\",
        '      "$policy" "$status" >&2',
        '  fi',
        '  return 1',
        '}',
        'notify_manager() {',
        '# The policy is consulted first, and at the staged root when one is in',
        '# effect, so an integrator or a build that has installed a policy is heard',
        '# by the same code path on a live host and in a chroot. Answering it is not',
        '# a reason to skip the enable above: a refused contact means the unit files',
        '# wait for the manager to re-read them, never that a service is started.',
        '  if ! policy_permits_manager_contact; then',
        "    printf 'herizon-core-startup: policy-rc.d refused manager contact, no unit was started\\n' >&2",
        '    return 0',
        '  fi',
        '  if [ "$manager_live" != true ]; then',
        '    return 0',
        '  fi',
        '  if [ ! -x "$SYSTEMCTL_PATH" ]; then',
        '    return 0',
        '  fi',
        '# daemon-reload re-reads unit files. It is the only manager verb this file',
        '# can ever name, and it starts, stops and restarts nothing.',
        '  "$SYSTEMCTL_PATH" "$SYSCTL_ACTION" >&2 || return 1',
        '  return 0',
        '}',
        'if [ "$action" = "' + CORE_STARTUP_ACTIONS[1] + '" ]; then',
        '  if [ -L "${root}${OP_ALIAS_PATH}" ]; then',
        '    target="$("$READLINK_PATH" "${root}${OP_ALIAS_PATH}" 2>/dev/null)" || fail "cannot read operation socket alias"',
        '    if [ "$target" = "$OP_SOCKET_PATH" ]; then',
        '      "$RM_PATH" -f "${root}${OP_ALIAS_PATH}" || fail "cannot remove operation socket alias"',
        '    fi',
        '  fi',
        '# Removal: drop only the alias this package created, and only when it still',
        '# points exactly where this package put it. Never the runtime directory,',
        '# which a live endpoint is inside of, and never a foreign object.',
        '  if [ -L "${root}${ALIAS_PATH}" ]; then',
        "    target=\"$(\"$READLINK_PATH\" \"${root}${ALIAS_PATH}\" 2>/dev/null)\" || \\",
        "      fail 'cannot read the existing socket alias'",
        '    if [ "$target" != "$SOCKET_PATH" ]; then',
        "      printf 'herizon-core-startup: %s points at %s, not at %s, and is left alone\\n' \\",
        '        "${root}${ALIAS_PATH}" "$target" "$SOCKET_PATH" >&2',
        '    else',
        '      "$RM_PATH" -f "${root}${ALIAS_PATH}" || ' + \
        "fail \"cannot remove ${root}${ALIAS_PATH}\"",
        '    fi',
        '  elif [ -e "${root}${ALIAS_PATH}" ]; then',
        "    printf 'herizon-core-startup: %s is not a symlink and is left alone\\n' \\",
        '      "${root}${ALIAS_PATH}" >&2',
        '  fi',
        '  notify_manager || fail "cannot finish the ' + CORE_STARTUP_SOCKET_UNIT + ' removal cleanly"',
        '  exit 0',
        'fi',
        '# apply. Two artifacts have to exist before anything may be enabled, and a',
        '# missing one means this cohort is not the one the pins describe.',
        'if [ ! -f "${root}${RULE_PATH}" ]; then',
        '  fail "the shipped tmpfiles rule is missing from ${root}${RULE_PATH}"',
        'fi',
        'if [ ! -f "${root}${SOCKET_PATH}" ]; then',
        '  fail "the shipped socket unit is missing from ${root}${SOCKET_PATH}"',
        'fi',
        'if [ ! -f "${root}${OP_SOCKET_PATH}" ]; then',
        '  fail "the shipped operation socket unit is missing from ${root}${OP_SOCKET_PATH}"',
        'fi',
        '# Preflight the second fixed alias before creating either alias.',
        'if [ -L "${root}${OP_ALIAS_PATH}" ]; then',
        '  target="$("$READLINK_PATH" "${root}${OP_ALIAS_PATH}" 2>/dev/null)" || fail "cannot read operation socket alias"',
        '  [ "$target" = "$OP_SOCKET_PATH" ] || fail "refusing to overwrite foreign operation socket alias"',
        'elif [ -e "${root}${OP_ALIAS_PATH}" ]; then',
        '  fail "refusing to overwrite non-symlink operation socket alias"',
        'fi',
        '# Apply the shipped rule with the real tool, so install/update and cold boot',
        '# are the same code path over the same one line. An absent tool is not a',
        '# failure when no manager can be live: the boot-time systemd-tmpfiles-setup',
        '# that the socket unit is ordered after will apply it before first activation.',
        '# Its exit status is deliberately not the gate -- measured on systemd 257, a',
        '# truncated rule returns 0 and lays the directory down at 0755, and a path',
        '# that is already a file or a symlink warns and returns 0 too. The state the',
        '# units contract for is what gets checked, one step below.',
        'overridden=false',
    ]
    for override in CORE_STARTUP_RULE_OVERRIDES:
        lines.append("rule_is_overridden '%s' && overridden=true" % override)
    lines += [
        'if [ "$overridden" = true ]; then',
        '  printf \'herizon-core-startup: the shipped rule is overridden by name, applying nothing\\n\' >&2',
        "elif [ -x \"$TMPFILES_PATH\" ]; then",
        '  if [ -n "$root" ]; then',
        '    "$TMPFILES_PATH" --create --root "$root" "${root}${RULE_PATH}" >&2 || :',
        '  else',
        '    "$TMPFILES_PATH" --create "${RULE_PATH}" >&2 || :',
        '  fi',
        '# The tool only ever clears bits on a path that already exists: measured on',
        '# systemd 257, an existing 0750 or 0711 directory is narrowed to the rule\'s 0710,',
        '# but an existing 0700 directory STAYS 0700 under that same rule -- the group',
        '# search bit is never put back. That is precisely the shape that refused every',
        '# enrolled peer with EACCES, and it can only be sitting there from before this',
        '# correction, because a fresh directory does take the rule\'s mode. So the',
        '# contracted mode is restated on the one path the rule names, and only when that',
        '# path really is a directory: never through a symlink, never over another object,',
        '# and never against an integrator who has overridden the rule by name.',
        '  if [ -d "${root}${RUNTIME_PATH}" ] && [ ! -L "${root}${RUNTIME_PATH}" ]; then',
        "    current=\"$(\"$STAT_PATH\" -c '%a' \"${root}${RUNTIME_PATH}\" 2>/dev/null)\" || current=''",
        '    if [ "$current" != "$runtime_mode_octal" ]; then',
        '      "$CHMOD_PATH" "$RUNTIME_MODE" "${root}${RUNTIME_PATH}" >&2 || :',
        '    fi',
        '  fi',
        'elif [ "$manager_live" = true ]; then',
        '  fail "$TMPFILES_PATH is not usable while a manager is live"',
        'fi',
        '# The gate. Nothing that can put a socket in reach of a peer happens until',
        '# the directory the rule states is provably there, at the contracted mode.',
        'verify_runtime_directory || fail ' + \
        '"refusing to enable ${SOCKET_UNIT}: ${root}${RUNTIME_PATH} is not ${RUNTIME_MODE} as ${RUNTIME_OWNER}"',
        '# Now the alias that makes cold boot activate the socket. mkdir -p and a',
        '# checked link make this idempotent: a fresh install, an update over a',
        '# running system and a repeated configure all land on the same one object.',
        '"$MKDIR_PATH" -p -m "$WANTS_MODE" "${root}${WANTS_PATH}" >&2 || ' + \
        'fail "cannot create ${root}${WANTS_PATH}"',
        'if [ -L "${root}${ALIAS_PATH}" ]; then',
        "  target=\"$(\"$READLINK_PATH\" \"${root}${ALIAS_PATH}\" 2>/dev/null)\" || \\",
        "    fail 'cannot read the existing socket alias'",
        '  if [ "$target" != "$SOCKET_PATH" ]; then',
        '    fail "refusing to overwrite ${root}${ALIAS_PATH}, which points at ${target}"',
        '  fi',
        'elif [ -e "${root}${ALIAS_PATH}" ]; then',
        '  fail "refusing to overwrite ${root}${ALIAS_PATH}, which is not a symlink"',
        'else',
        '  "$LN_PATH" -s "$SOCKET_PATH" "${root}${ALIAS_PATH}" >&2 || ' + \
        'fail "cannot create ${root}${ALIAS_PATH}"',
        'fi',
        'if [ ! -L "${root}${OP_ALIAS_PATH}" ]; then',
        '  "$LN_PATH" -s "$OP_SOCKET_PATH" "${root}${OP_ALIAS_PATH}" >&2 || fail "cannot create operation socket alias"',
        'fi',
        'notify_manager || fail "cannot finish the ' + CORE_STARTUP_SOCKET_UNIT + ' setup cleanly"',
        'exit 0',
        '',
    ]
    return '\n'.join(lines)


def core_startup_maintainer_scripts() -> dict:
    """The two control artifacts that make the shipped payload take effect.

    Package-owned control members, not a configuration hook and not a generated
    shell endpoint: each names the one fixed helper path and nothing else, passes it
    exactly one of the two fixed startup actions. Successful configure also runs
    the fixed release-identity helper. Both inherit dpkg's own DPKG_ROOT without
    ever accepting a path or a command from a caller. They are deliberately thin --
    the ordering, the verification and the policy-rc.d gate live in the helper, where
    the suite can run them directly instead of trusting a script only dpkg executes.

    dpkg runs a maintainer script with $1 naming the transaction step, so the case
    lists below are a closed mapping from those steps to the two helper actions.
    Only the successful configure step applies startup. Upgrade and abort steps are
    left untouched; dpkg invokes configure after a successful upgrade. Missing helper
    and helper failures are surfaced only on the configure path.
    """
    helper = CORE_STARTUP_HELPER_PATH
    postinst = '\n'.join((
        '#!/bin/sh',
        '# Herizon native search core: put the shipped runtime rule and the shipped',
        '# socket alias in place before this cohort can be activated. Generated by',
        '# the Herizon system packager and shipped 0755 in the control archive.',
        '# The behaviour lives in ' + helper + '; this script only maps the dpkg',
        '# transaction step to its one fixed action and starts no unit of anything.',
        'set -u',
        "readonly HELPER_PATH='" + helper + "'",
        'case "$1" in',
        '  configure)',
        "    if [ ! -x \"$HELPER_PATH\" ]; then",
        "      printf 'herizon-core postinst: %s is missing or not executable\\n' \\",
        '        "$HELPER_PATH" >&2',
        '      exit 1',
        '    fi',
        '    "$HELPER_PATH" apply || exit $?',
        '    /usr/lib/herizon/release-identity',
        '    ;;',
        '  *)',
        '    exit 0',
        '    ;;',
        'esac',
        '',
    ))
    prerm = '\n'.join((
        '#!/bin/sh',
        '# Herizon native search core: drop this package\'s own alias when the',
        '# package is going away, so no dangling wants-link is left naming a unit',
        '# file that has been removed. Generated by the Herizon system packager and',
        '# shipped 0755 in the control archive. Nothing is stopped here, and the',
        '# runtime directory is left exactly as the shipped rule states it.',
        'set -u',
        "readonly HELPER_PATH='" + helper + "'",
        "if [ ! -x \"$HELPER_PATH\" ]; then",
        '  exit 0',
        'fi',
        'case "$1" in',
        '  remove|purge|disappear)',
        '    "$HELPER_PATH" undo',
        '    ;;',
        '  *)',
        '    exit 0',
        '    ;;',
        'esac',
        '',
    ))
    return {
        'postinst': (postinst.encode('utf-8'), 0o755),
        'prerm': (prerm.encode('utf-8'), 0o755),
    }


def _core_search_files(source: Path, *, helper_binary: bytes | None = None):
    """Ship the Phase 1 search core payload: units, runtime rule, policy, helper, action.

    The service and socket units are the exact reviewed Phase 1 files, so the
    package carries one authority path rather than a second copy of it. The
    tmpfiles rule beside them is the only thing that puts the runtime directory in
    place before the socket is activated, and it is shipped as one line naming one
    directory at one mode. The owner settings helper is the compiled native bridge:
    it is packaged at the polkit action's annotated path, root-owned 0755, as the
    executable image the build just produced -- not as text, and not as a wrapper
    that would put the interpreter in its place. The fixed Python module that
    parses the document ships beside it at 0644 and is only ever reached through
    that bridge. Nothing else executable is introduced here beyond that bridge and
    the one fixed startup helper core_startup_helper_script generates: the helper
    names no path that is not a constant of its own file, takes no argument but its
    two fixed actions, and is the only entry point the maintainer scripts can reach.
    The durable policy itself stays in root-owned state under /var/lib.
    """
    source = Path(source).resolve(strict=True)
    root = source / 'os_image/installed'
    files = {}
    for destination, path, mode in (
        ('usr/lib/systemd/system/herizon-core.service',
         root / 'systemd' / 'system' / 'herizon-core.service', 0o644),
        ('usr/lib/systemd/system/herizon-core.socket',
         root / 'systemd' / 'system' / 'herizon-core.socket', 0o644),
        ('usr/lib/systemd/system/herizon-core-operations.service',
         root / 'systemd' / 'system' / 'herizon-core-operations.service', 0o644),
        ('usr/lib/systemd/system/herizon-core-operations.socket',
         root / 'systemd' / 'system' / 'herizon-core-operations.socket', 0o644),
        (CORE_TMPFILES_DESTINATION, root / 'tmpfiles.d' / 'herizon-core.conf', 0o644),
        ('etc/herizon-core/policy.default.json', root / 'herizon-core-policy.default.json', 0o644),
        ('usr/lib/herizon/core_settings_helper.py', root / 'core_settings_helper.py', 0o644),
        ('usr/share/polkit-1/actions/org.jehorizon.herizon.core.settings.policy',
         root / 'org.jehorizon.herizon.core.settings.policy', 0o644),
    ):
        path = Path(path)
        if path.is_symlink() or not path.resolve(strict=True).is_relative_to(source):
            raise ValueError('Unsafe native search core input')
        files[destination] = (path.read_bytes().replace(b'\r\n', b'\n'), mode)
    payload = (helper_binary if helper_binary is not None
               else compile_native_settings_helper(source))
    files[CORE_SETTINGS_HELPER_PATH.lstrip('/')] = (payload, 0o755)
    files['usr/lib/systemd/system-preset/50-herizon-core.preset'] = (CORE_SYSTEMD_PRESET.encode(), 0o644)
    # The startup integration beside the settings helper: one generated, fixed-path
    # helper that applies the shipped rule and creates the socket's alias, at 0755.
    # It is the only executable thing this payload adds beyond the settings bridge.
    files[CORE_STARTUP_HELPER_PATH.lstrip('/')] = (core_startup_helper_script().encode('utf-8'), 0o755)
    return files

def _reviewed_native_runtime_files(source):
    source = Path(source).resolve(strict=True)
    root = source / 'native-runtime'
    manifest_path = root / 'MANIFEST.json'
    if manifest_path.is_symlink() or not manifest_path.resolve(strict=True).is_relative_to(source):
        raise ValueError('Unsafe native manifest')
    pins = json.loads(manifest_path.read_text(encoding='utf8'))
    if not isinstance(pins, dict) or len(pins) != 20:
        raise ValueError('Invalid native manifest')
    files = {}
    for destination, pin in pins.items():
        rel = PurePosixPath(destination)
        if rel.is_absolute() or '..' in rel.parts or not destination.startswith(('usr/lib/herizon/native/', 'usr/bin/herizon-native-', 'usr/lib/systemd/', 'usr/lib/sysusers.d/', 'usr/lib/tmpfiles.d/', 'usr/share/herizon/')):
            raise ValueError('Unsafe native destination')
        path = root.joinpath(*rel.parts)
        if path.is_symlink() or not path.resolve(strict=True).is_relative_to(root.resolve(strict=True)):
            raise ValueError('Unsafe native input')
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != pin:
            raise ValueError('Native input pin mismatch')
        executable = destination.startswith('usr/bin/') or destination.endswith(('/service-launch', '/service-launch-secure', '/prepare-guest-secure')) or '/system-generators/' in destination
        if executable and (data.startswith(b'\xef\xbb\xbf') or not data.startswith(b'#!') or b'\r' in data.split(b'\n', 1)[0]):
            raise ValueError('Invalid executable shebang')
        files[destination] = (data, 0o755 if executable else 0o644)
    # Replace live-only mirror bytes with current captured source, not stale copies.
    mirror = ('li/desktop_service_policy.py', 'li/sidecar_mode.py', 'os_image/installed/installer_finalize.py', 'os_image/installed/installer_finalize_entry.py', 'os_image/installed/installer_preflight.py', 'os_image/installed/package_system.py', 'os_image/installed/sidecar_mode_control.py', 'os_image/installed/sidecar_mode_generator.py', 'os_image/installed/live_session.py', 'os_image/installed/live_session_generator.py')
    for name in mirror:
        path = source / name
        if path.is_symlink() or not path.resolve(strict=True).is_relative_to(source):
            raise ValueError('Unsafe installer-source mirror')
        files['usr/lib/herizon/installer-source/' + name] = (path.read_bytes(), 0o644)
    return files


def build_packages(source: Path, output: Path, version: str, public_key: Path | None = None,
                   calamares_overlay: Path | None = None, enable_public_channel: bool = False):
    _version(version)
    if enable_public_channel and public_key is None:
        raise ValueError('Enabling the public channel requires a public archive key')
    source = Path(source).resolve(strict=True)
    from os_image.installed.model_cohort import captured_model_payload
    model_payload = captured_model_payload(source)
    from os_image.installed.managed_app_delivery import captured_managed_payload
    managed_payload = captured_managed_payload(source)
    from os_image.essential_cache_build import essential_runtime_dependencies
    essential_dependencies = essential_runtime_dependencies(source)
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
    settings_helper_binary = compile_native_settings_helper(source)
    system_architecture = native_settings_helper_architecture(settings_helper_binary)
    paths = [output / f'{name}_{version.replace(":", "%3a")}_{architecture}.deb'
             for name, architecture in [('herizon-runtime', 'all'), ('herizon-system', system_architecture)]]
    if any(path.exists() for path in paths):
        raise FileExistsError('Refusing existing package output')
    runtime = {'usr/share/doc/herizon-runtime/copyright': (copyright_notice, 0o644)}
    runtime.update(model_payload)
    for path in sorted((source / 'li').rglob('*.py')):
        if path.is_symlink() or '__pycache__' in path.parts or not path.resolve().is_relative_to(source):
            continue
        runtime['opt/herizon/li/' + path.relative_to(source / 'li').as_posix()] = (path.read_bytes().replace(b'\r\n', b'\n'), 0o644)
    fetch_manifest = source / 'li/fetch_manifest.json'
    if fetch_manifest.is_symlink() or not fetch_manifest.resolve(strict=True).is_relative_to(source):
        raise ValueError('Unsafe public fetch manifest input')
    runtime['opt/herizon/li/fetch_manifest.json'] = (
        fetch_manifest.read_bytes().replace(b'\r\n', b'\n'), 0o644)
    schema = source / 'li/work_archive_schema.json'
    if ((source / 'li/work_archive_bundle.py').exists() or schema.exists() or schema.is_symlink()):
        if schema.parent.is_symlink() or not schema.resolve().is_relative_to(source):
            raise ValueError('Unsafe work archive schema input')
        from li.work_archive_bundle import load_frozen_archive_schema
        schema_bytes, _schema_inventory = load_frozen_archive_schema(schema)
        runtime['opt/herizon/li/work_archive_schema.json'] = (schema_bytes, 0o644)

    if not any(name.startswith('opt/herizon/li/') for name in runtime):
        raise ValueError('Missing Herizon application source')
    knowledge = source / 'knowledge' if (source / 'knowledge').is_dir() else source / 'docs/offline'
    for path in knowledge.glob('*.md'):
        if path.is_symlink() or not path.resolve().is_relative_to(source):
            raise ValueError('Unsafe knowledge input')
        runtime['opt/herizon/knowledge/' + path.name] = (path.read_bytes().replace(b'\r\n', b'\n'), 0o644)
    catalog = source / 'app-packs/catalog.json' if (source / 'app-packs/catalog.json').is_file() else source / 'os_image/app_catalog.json'
    runtime['opt/herizon/app-packs/catalog.json'] = (catalog.read_bytes(), 0o644)
    runtime_catalog = source / 'app-packs/vnext-catalog.json'
    source_lock = source / 'app-packs/app_sources.lock.json'
    if any(path.exists() or path.is_symlink() for path in (runtime_catalog, source_lock)):
        if (source / 'app-packs').is_symlink():
            raise ValueError('Unsafe app-pack runtime data parent')
        app_data = {}
        for path in (catalog, runtime_catalog, source_lock):
            if (path.is_symlink() or not path.is_file()
                    or not path.resolve(strict=True).is_relative_to(source)):
                raise ValueError('App-pack catalogs and lock must be regular contained files together')
            app_data[path] = path.read_bytes()
        inputs = source / 'source-inputs.json'
        if inputs.exists() or inputs.is_symlink():
            if inputs.is_symlink() or not inputs.is_file():
                raise ValueError('Unsafe captured source manifest')
            recorded = json.loads(inputs.read_bytes())['files']
            for path, data in app_data.items():
                relative = path.relative_to(source).as_posix()
                pins = [row for row in recorded if isinstance(row, dict) and row.get('path') == relative]
                if (len(pins) != 1 or pins[0].get('bytes') != len(data)
                        or pins[0].get('sha256') != hashlib.sha256(data).hexdigest()):
                    raise ValueError('Captured app-pack data digest differs: ' + relative)
        runtime['opt/herizon/app-packs/frozen-catalog.json'] = (app_data[catalog], 0o644)
        runtime['opt/herizon/app-packs/catalog.json'] = (app_data[runtime_catalog], 0o644)
        runtime['opt/herizon/app-packs/app_sources.lock.json'] = (app_data[source_lock], 0o644)
    runtime['opt/herizon/runtime-version.json'] = (json.dumps({'version': version}).encode() + b'\n', 0o644)
    root = source / 'os_image/installed'
    system = {'usr/share/doc/herizon-system/copyright': (copyright_notice, 0o644)}
    system['usr/share/herizon/os-release'] = (release_text(version).encode(), 0o644)
    system['usr/lib/herizon/release-identity'] = ((root / 'release_identity.py').read_bytes().replace(b'\r\n', b'\n'), 0o755)
    system['usr/lib/herizon/boot-identity'] = ((root / 'boot_identity.py').read_bytes().replace(b'\r\n', b'\n'), 0o755)
    system['etc/default/grub.d/90-herizon-identity.cfg'] = ((root / 'herizon-grub-identity.conf').read_bytes().replace(b'\r\n', b'\n'), 0o644)
    native_files = _reviewed_native_runtime_files(source)
    if set(system).intersection(native_files):
        raise ValueError('Native payload destination collision')
    system.update(native_files)
    system.update(_sidecar_installer_files(source))
    system.update(_sidecar_ui_files(source))
    system.update(_update_notifier_session_files(source))
    system.update(_download_0ad_files(source))
    system.update(_core_search_files(source, helper_binary=settings_helper_binary))
    for name in ('agent.schema.json', 'controller.schema.json',
                 'workload_registry.disabled.json', 'workload_registry.schema.json'):
        path = root / 'sidecar' / name
        if path.is_symlink() or not path.resolve(strict=True).is_relative_to(source):
            raise ValueError('Unsafe sidecar documentation input')
        system['usr/share/doc/herizon-system/sidecar/' + name] = (
            path.read_bytes().replace(b'\r\n', b'\n'), 0o644)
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
        ('etc/dpkg/dpkg.cfg.d/zz-herizon-command-manuals', 'herizon-command-manuals.conf', 0o644),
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
    for name, module in [('herizon', 'herizon_cli'), ('herizon-desktop_bubble', 'desktop_bubble'), ('herizon-desktop-actions', 'desktop_actions'), ('herizon-search','search_ui')]:
        wrapper = ('#!/bin/sh\nexport PYTHONPATH=/opt/herizon:/opt/herizon/python\n'
                   'export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false\n')
        if name == 'herizon-desktop_bubble':
            wrapper += 'export LD_LIBRARY_PATH=/opt/herizon/llama\n'
        wrapper += f'exec /usr/bin/python3 -m li.{module} "$@"\n'
        system[f'usr/local/bin/{name}'] = (wrapper.encode(), 0o755)
    system['usr/share/applications/herizon-chat.desktop'] = (b'[Desktop Entry]\nType=Application\nName=Herizon Chat\nComment=Local assistance for your desktop\nExec=/usr/local/bin/herizon-desktop_bubble --restore\nIcon=herizon-chat\nCategories=Utility;\nTerminal=false\n', 0o644)
    if key_data is not None:
        system['usr/share/keyrings/herizon-archive-keyring.asc'] = (key_data, 0o644)
    if enable_public_channel:
        source_bytes, mode = system['etc/apt/sources.list.d/herizon.sources']
        system['etc/apt/sources.list.d/herizon.sources'] = (source_bytes.replace(b'Enabled: no', b'Enabled: yes'), mode)
    system['etc/herizon/update-channel.json'] = ((json.dumps({'active': enable_public_channel, 'url': 'https://jarvist0254.github.io/herizon-linux/apt/'}) + '\n').encode(), 0o644)
    # One package-owned mapping supplies the identical cache/trust/list bytes to
    # both a clean image and the native updater. Never overwrite another owner.
    for destination in managed_payload:
        parents = {p.as_posix() for p in PurePosixPath(destination).parents}
        if (destination in system or any(parent in system for parent in parents)
                or any(path.startswith(destination + '/') for path in system)):
            raise ValueError('Managed app delivery collides with system payload: '+destination)
    system.update(managed_payload)
    _deb(paths[0], 'herizon-runtime', version, runtime,
         'python3 (>= 3.13), python3-pyside6.qtwidgets, python3-pyside6.qtgui, '
         'python3-pyside6.qtcore (>= 6.8), python3-psutil, fonts-noto-cjk, xz-utils')
    overlay_dependencies = (f', calamares (= {calamares_version}), libc6 (>= 2.32), '
                            'libgcc-s1 (>= 3.0), libkpmcore12 (>= 24.05.2), libqt6core6t64 (>= 6.8.2), '
                            'libqt6gui6 (>= 6.4.0), libqt6widgets6 (>= 6.7.2), libstdc++6 (>= 11)'
                            if calamares_overlay is not None else '')
    _deb(paths[1], 'herizon-system', version, system, f'herizon-runtime (= {version}), herizon-development-tools (= {version}), herizon-cybersecurity-tools (= {version}), sudo, pkexec, polkitd, lightdm, polkit-1-auth-agent, python3-pyside6.qtdbus, util-linux, systemd, dbus-user-session, libx11-6, udisks2, python3-gi, gir1.2-gtk-3.0, librsvg2-common, scrot, xfce4-terminal, freerdp3-x11, firmware-iwlwifi, firmware-realtek, firmware-misc-nonfree, firmware-linux-free, firmware-intel-graphics, firmware-sof-signed, intel-microcode, wpasupplicant, iw, rfkill, ethtool, openssh-server, openssh-client, gdisk, smartmontools, efibootmgr, pipewire-audio, alsa-utils, pulseaudio-utils, rtkit, systemd-timesyncd | time-daemon' + overlay_dependencies + essential_dependencies, architecture=system_architecture, scripts=core_startup_maintainer_scripts())
    return paths


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--public-key', type=Path)
    parser.add_argument('--enable-public-channel', action='store_true',
                        help='enable the public APT source (requires --public-key)')
    parser.add_argument('--calamares-overlay', type=Path)
    args = parser.parse_args()
    for package in build_packages(args.source, args.output, args.version, args.public_key,
                                  args.calamares_overlay, args.enable_public_channel):
        print(package)
