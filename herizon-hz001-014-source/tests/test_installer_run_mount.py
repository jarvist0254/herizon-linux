from pathlib import Path

import yaml


def test_calamares_run_tmpfs_is_private_for_root_owned_refresh_lock():
    config_path = (
        Path(__file__).parents[1]
        / 'os_image/installed/calamares/modules/mount.conf'
    )
    config = yaml.safe_load(config_path.read_text(encoding='utf-8'))
    extra_mounts = config['extraMounts']

    run_mounts = [entry for entry in extra_mounts if entry.get('mountPoint') == '/run']
    assert len(run_mounts) == 1
    run_mount = run_mounts[0]
    assert run_mount['device'] == 'tmpfs'
    assert run_mount['fs'] == 'tmpfs'

    # The refresh helper rejects directories writable by group or others.
    # Calamares passes extraMounts.options to mount(8); setting the tmpfs
    # root directory to 0755 keeps it root-owned and private to root writes.
    options = run_mount['options']
    mode_options = [item for item in options if item.startswith('mode=')]
    assert mode_options == ['mode=0755']
    mode = int(mode_options[0].split('=', 1)[1], 8)
    assert mode & 0o022 == 0
    assert mode & 0o700 == 0o700

    # This change must not remove the installer runtime mounts.
    assert any(entry.get('mountPoint') == '/dev' and 'bind' in entry.get('options', [])
               for entry in extra_mounts)
    assert any(entry.get('mountPoint') == '/run/udev'
               and 'bind' in entry.get('options', []) for entry in extra_mounts)
