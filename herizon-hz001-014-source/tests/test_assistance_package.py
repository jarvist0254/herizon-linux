import io
import hashlib
import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
import tarfile
import pytest

def read_deb(path):
    raw = Path(path).read_bytes()
    assert raw[:8] == b'!<arch>\n'
    chunks = {}
    offset = 8
    while offset < len(raw):
        header = raw[offset:offset + 60]
        name = header[:16].decode().strip().rstrip('/')
        size = int(header[48:58])
        chunks[name] = raw[offset + 60:offset + 60 + size]
        offset += 60 + size + size % 2
    return chunks


def _package_files(path, chunk):
    with tarfile.open(fileobj=io.BytesIO(read_deb(path)[chunk])) as archive:
        return {member.name: member for member in archive.getmembers()}


def test_system_package_installs_owned_assistance_session_payloads(tmp_path):
    from os_image.installed.package_system import build_packages
    source = Path(__file__).parents[1]
    _, system = build_packages(source, tmp_path / 'packages', '1.2.0~rc1')
    payloads = {
        'usr/lib/systemd/user/herizon-assistance.service': ('systemd/user/herizon-assistance.service', 0o644),
        'usr/share/herizon/shell/herizon-assist.bash': ('herizon-assist.bash', 0o644),
        'etc/profile.d/herizon-assist.sh': ('herizon-assist-hook.sh', 0o644),
        'etc/xdg/autostart/herizon-assistance-session.desktop': ('herizon-assistance-session.desktop', 0o644),
        'usr/lib/herizon/assistance-session': ('herizon-assistance-session.sh', 0o755),
        'usr/share/herizon/gtk/herizon-focus.css': ('herizon-focus.css', 0o644),
        'usr/share/applications/herizon-search.desktop': ('herizon-search.desktop', 0o644),
    }
    members = _package_files(system, 'data.tar.xz')
    for destination, (source_relative, mode) in payloads.items():
        member = members[destination]
        assert member.isfile()
        assert member.mode == mode
    with tarfile.open(fileobj=io.BytesIO(read_deb(system)['data.tar.xz'])) as archive:
        for destination, (source_relative, _) in payloads.items():
            expected = (source / 'os_image/installed' / source_relative).read_bytes().replace(b'\r\n', b'\n')
            assert archive.extractfile(destination).read() == expected

    with tarfile.open(fileobj=io.BytesIO(read_deb(system)['control.tar.xz'])) as archive:
        fields = archive.extractfile('control').read().decode()
    assert re.search(r'^Depends: .*python3-pyside6\.qtdbus(?:,|$)', fields, re.M)
    assert re.search(r'^Depends: .*util-linux(?:,|$)', fields, re.M)
    for dependency in ('python3-gi', 'gir1.2-gtk-3.0', 'scrot'):
        assert dependency in fields.split('Depends: ', 1)[1].split('\n', 1)[0].split(', ')
    assert 'herizon-runtime (= 1.2.0~rc1)' in fields


@pytest.fixture
def full_capture_inputs(tmp_path):
    """Test-only pinned inputs; these are not production signature/evidence claims."""
    notice_spec = importlib.util.spec_from_file_location(
        'package_capture_notice_fixture', Path(__file__).with_name('test_source_notices.py'))
    notice_module = importlib.util.module_from_spec(notice_spec)
    notice_spec.loader.exec_module(notice_module)
    packet = notice_module.SourceNoticeInstallTests()
    packet.setUp()

    cache_spec = importlib.util.spec_from_file_location(
        'package_capture_cache_fixture', Path(__file__).with_name('test_frozen_app_pack_cache.py'))
    cache_module = importlib.util.module_from_spec(cache_spec)
    cache_spec.loader.exec_module(cache_module)
    cache_root = tmp_path / 'frozen-cache-fixture'
    cache_root.mkdir()
    frozen_cache = cache_module.fixture(cache_root)

    source = Path(__file__).parents[1]
    context = tmp_path / 'builder-context-fixture'
    context.mkdir()
    (context / 'herizon-archive-keyring.asc').write_bytes(
        b'-----BEGIN PGP PUBLIC KEY BLOCK-----\nfixture public key bytes\n'
        b'-----END PGP PUBLIC KEY BLOCK-----\n')
    (context / 'herizon-logo.svg').write_bytes(
        (source / 'os_image/installed/calamares/branding/herizon/herizon-logo.svg').read_bytes())
    (context / 'herizon-wallpaper-official.png').write_bytes(
        b'\x89PNG\r\n\x1a\nfixture wallpaper bytes')
    try:
        yield {
            'source': source,
            'context': context,
            'notice_packet': packet,
            'notice_receipt_sha256': hashlib.sha256(packet.receipt_bytes).hexdigest(),
            'frozen_cache': frozen_cache,
        }
    finally:
        packet.tearDown()


def _capture_product_with_test_inputs(output, inputs):
    from os_image.capture_source import capture
    packet = inputs['notice_packet']
    cache = inputs['frozen_cache']
    capture(
        inputs['source'], output,
        build_context=inputs['context'],
        source_notices=packet.input,
        source_notices_manifest_sha256=packet.manifest_sha,
        source_notices_receipt_sha256=inputs['notice_receipt_sha256'],
        frozen_app_pack_cache_manifest_sha256=cache['manifest_sha'],
    )
    manifest = json.loads((output / 'source-inputs.json').read_bytes())
    assert manifest['source_notice_supplement'] == {
        'path': 'source-notice-supplement',
        'manifest_sha256': packet.manifest_sha,
        'assembly_receipt_sha256': inputs['notice_receipt_sha256'],
    }
    assert manifest['frozen_app_pack_cache'] == {'manifest_sha256': cache['manifest_sha']}
    return manifest


def test_source_capture_contains_every_integration_package_input(tmp_path, full_capture_inputs):
    source = full_capture_inputs['source']
    output = tmp_path / 'snapshot'
    manifest = _capture_product_with_test_inputs(output, full_capture_inputs)
    names = {row['path'] for row in manifest['files']}
    required = {
        'os_image/build_iso.sh',
        'os_image/installed/systemd/user/herizon-assistance.service',
        'os_image/installed/herizon-assist.bash',
        'os_image/installed/herizon-assist-hook.sh',
        'os_image/installed/herizon-assistance-session.desktop',
        'os_image/installed/herizon-assistance-session.sh',
        'os_image/installed/herizon-focus.css',
        'os_image/installed/herizon-search.desktop',
    }
    assert required <= names
    assert all(not (name.startswith('/') or PurePosixPath(name).is_absolute()) and '..' not in Path(name).parts for name in names)
    assert not any('private' in name.lower() or name.endswith(('.key', '.pem')) for name in names)
    packet = full_capture_inputs['notice_packet']
    assert (output / 'source-notice-supplement/iso-notices/debian/copyright.txt').read_bytes() == packet.notice
    assert (output / 'source-notice-supplement/iso-notices/tools/licenses.zip').read_bytes() == packet.zip_notice


def test_captured_iso_recipe_installs_complete_system_before_command_inventory(tmp_path, full_capture_inputs):
    """The authoritative snapshot must build an installable ISO with fresh manuals."""
    output = tmp_path / 'snapshot'
    _capture_product_with_test_inputs(output, full_capture_inputs)
    recipe = (output / 'os_image/build_iso.sh').read_text()
    assert 'HERIZON_IMAGE_BUILD' in recipe
    assert '/source/os_image/installed/package_system.py' in recipe
    assert '--calamares-overlay /calamares-overlay' in recipe
    install = recipe.index('apt-get --no-download install -y --no-install-recommends /build/packages/*.deb')
    refresh = recipe.index('/usr/lib/herizon/refresh-command-knowledge')
    assert install < refresh < recipe.index('mksquashfs / ')
    assert '/etc/skel/.bashrc' in recipe
    assert '/etc/profile.d/herizon-assist.sh' in recipe
    assert '/usr/share/herizon/gtk/herizon-focus.css' in recipe
    assert 'AI starts off' not in recipe


def test_system_package_installs_nonroot_cli_and_bubble_wrappers(tmp_path):
    from os_image.installed.package_system import build_packages
    source = Path(__file__).parents[1]
    _, system = build_packages(source, tmp_path / 'packages', '1.2.0~rc1')
    with tarfile.open(fileobj=io.BytesIO(read_deb(system)['data.tar.xz'])) as archive:
        for path, module in (
            ('usr/local/bin/herizon', 'li.herizon_cli'),
            ('usr/local/bin/herizon-desktop_bubble', 'li.desktop_bubble'),
        ):
            member = archive.getmember(path)
            assert member.mode == 0o755
            wrapper = archive.extractfile(path).read().decode()
            assert 'PYTHONPATH=/opt/herizon:/opt/herizon/python' in wrapper
            assert 'HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false' in wrapper
            assert f'exec /usr/bin/python3 -m {module} "$@"' in wrapper
            assert 'sudo' not in wrapper and '/home/' not in wrapper
            if module == 'li.desktop_bubble':
                assert 'LD_LIBRARY_PATH=/opt/herizon/llama' in wrapper


def test_packs_wrapper_never_carries_the_image_library_path_or_caller_arguments(tmp_path):
    """The fixed Packs route must not inherit the llama loader value or accept caller arguments."""
    from os_image.installed.package_system import build_packages
    source = Path(__file__).parents[1]
    _, system = build_packages(source, tmp_path / 'packages', '1.2.0~rc1')
    routes = ('usr/local/bin/herizon-app_pack_ui', 'usr/local/bin/herizon',
              'usr/local/bin/herizon-search', 'usr/local/bin/herizon-desktop_bubble')
    with tarfile.open(fileobj=io.BytesIO(read_deb(system)['data.tar.xz'])) as archive:
        wrappers = {}
        for path in routes:
            member = archive.getmember(path)
            assert member.isfile()
            assert member.uid == member.gid == 0 and member.mode == 0o755
            wrappers[path] = archive.extractfile(member).read().decode()
    packs = wrappers['usr/local/bin/herizon-app_pack_ui']
    assert 'cd /opt/herizon || exit 1' in packs
    assert 'exec /usr/bin/python3 -P -s -m li.app_pack_ui\n' in packs
    assert '"$@"' not in packs
    assert '/opt/herizon/llama' not in packs
    # A scrub may name the loader variable on this route, but only ever to unset it; no
    # export or assignment may let the image's LD_LIBRARY_PATH reach the Packs interpreter,
    # including an assignment disguised as a scrub ('unset LD_LIBRARY_PATH=/evil/llama').
    assigned = re.compile(r'\bLD_LIBRARY_PATH\s*=')
    assert not [line for line in packs.splitlines()
                if 'LD_LIBRARY_PATH' in line and (assigned.search(line)
                                                  or not line.strip().startswith('unset'))]
    assert 'export LD_LIBRARY_PATH=/opt/herizon/llama' in wrappers['usr/local/bin/herizon-desktop_bubble']
    for path, tail in (('usr/local/bin/herizon', 'exec /usr/bin/python3 -m li.herizon_cli "$@"'),
                       ('usr/local/bin/herizon-search', 'exec /usr/bin/python3 -m li.search_ui "$@"'),
                       ('usr/local/bin/herizon-desktop_bubble', 'exec /usr/bin/python3 -m li.desktop_bubble "$@"')):
        assert tail in wrappers[path]


def test_system_package_has_no_root_or_unrelated_session_service(tmp_path):
    from os_image.installed.package_system import build_packages
    source = Path(__file__).parents[1]
    _, system = build_packages(source, tmp_path / 'packages', '1.2.0~rc1')
    with tarfile.open(fileobj=io.BytesIO(read_deb(system)['data.tar.xz'])) as archive:
        names = {member.name for member in archive.getmembers()}
        service = archive.extractfile('usr/lib/systemd/user/herizon-assistance.service').read().decode()
    assert 'User=root' not in service
    assert not any(name.startswith('etc/systemd/system/') for name in names)
    assert not any(name.startswith('usr/lib/systemd/system/') for name in names)
    assert not any(name.startswith('home/') or name.startswith('var/lib/herizon/') for name in names)


def test_session_autostart_uses_dependency_for_refuse_manual_target(tmp_path):
    from os_image.installed.package_system import build_packages
    source = Path(__file__).parents[1]
    _, system = build_packages(source, tmp_path / 'packages', '1.2.0~rc1')
    with tarfile.open(fileobj=io.BytesIO(read_deb(system)['data.tar.xz'])) as archive:
        desktop = archive.extractfile('etc/xdg/autostart/herizon-assistance-session.desktop').read().decode()
        launcher = archive.extractfile('usr/lib/herizon/assistance-session').read().decode()
        service = archive.extractfile('usr/lib/systemd/user/herizon-assistance.service').read().decode()
    assert 'OnlyShowIn=XFCE;' in desktop
    assert 'Exec=/usr/lib/herizon/assistance-session' in desktop
    # XFCE's graphical-session target refuses direct starts, so the supervisor
    # starts only its service and systemd brings the target in as a dependency.
    assert 'BindsTo=graphical-session.target' in service
    assert 'After=graphical-session.target' in service
    assert 'PartOf=graphical-session.target' in service
    assert 'systemctl --user start graphical-session.target' not in launcher
    assert 'systemctl --user stop graphical-session.target' not in launcher
    assert 'herizon-assistance.service' in launcher
    assert '/proc/' in launcher and 'xfce4-session' in launcher
    assert 'kill ' not in launcher and 'pkill' not in launcher
    assert '/usr/bin/systemctl --user stop "$SERVICE_UNIT"' in launcher
    assert 'InvocationID' in launcher and 'flock' in launcher
    assert 'systemctl --user enable' not in launcher
    assert "trap 'exit 0' HUP INT TERM" in launcher


def test_bash_hook_loads_readline_assistance_only_in_interactive_bash(tmp_path):
    source = Path(__file__).parents[1]
    hook = (source / 'os_image/installed/herizon-assist-hook.sh').read_text()
    helper = (source / 'os_image/installed/herizon-assist.bash').read_text()
    assert 'BASH_VERSION' in hook and '*i*' in hook
    assert '. /usr/share/herizon/shell/herizon-assist.bash' in hook
    assert '_HERIZON_ASSIST_INSTALLED' in helper
    assert 'return 0' in helper


def test_focus_css_sets_readable_keyboard_and_menu_states_without_motion_override(tmp_path):
    source = Path(__file__).parents[1]
    css = (source / 'os_image/installed/herizon-focus.css').read_text()
    assert 'entry:focus' in css and 'button:focus' in css
    assert 'menu menuitem:hover' in css and 'menu menuitem:selected' in css
    assert '#79d4d9' in css and '#101819' in css and '#a8bac4' in css
    assert 'transition:' not in css and 'animation:' not in css
