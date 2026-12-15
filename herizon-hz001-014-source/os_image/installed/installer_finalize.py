"""Remove live-session identity from an explicitly selected Herizon target."""
from pathlib import Path
import shutil


def finalize_target(root: Path) -> None:
    root = Path(root).resolve(strict=True)
    if root.parent == root:
        raise ValueError('Refusing the live/root filesystem')
    release = root / 'etc/os-release'
    # Debian ships /etc/os-release as ../usr/lib/os-release. Accept that
    # canonical identity inside the selected target, never a host path.
    identity_paths = {root / 'etc/os-release', root / 'usr/lib/os-release'}
    if not release.is_file() or release.resolve() not in identity_paths:
        raise ValueError('Missing target identity')
    values = dict(line.split('=', 1) for line in release.read_text().splitlines() if '=' in line)
    if values.get('ID', '').strip('"\'') != 'herizon':
        raise ValueError('Target is not a Herizon installation')
    paths = ['etc/passwd', 'etc/shadow', 'etc/group', 'etc/gshadow',
             'etc/sudoers.d/herizon', 'etc/lightdm/lightdm.conf.d/50-herizon.conf',
             'etc/systemd/system/getty@tty1.service.d/autologin.conf',
             'etc/machine-id', 'var/lib/dbus/machine-id', 'home/herizon',
             'etc/herizon', 'etc/skel', 'etc/issue', 'etc/motd',
             'usr/sbin/policy-rc.d', 'usr/share/applications/herizon-install.desktop',
             'var/lib/systemd/random-seed', 'var/lib/urandom/random-seed']
    for relative in paths:
        path = root / relative
        # The D-Bus identity is commonly an absolute symlink. Unlink its
        # directory entry; never resolve or write its destination.
        checked = path.parent if relative == 'var/lib/dbus/machine-id' else path
        if not checked.resolve().is_relative_to(root):
            raise ValueError('Target path escapes selected root')
    config = root / 'home/herizon/.config'
    if config.exists() and (config.is_symlink() or any(p.is_symlink() for p in config.rglob('*'))):
        raise ValueError('Live desktop defaults contain a symlink')
    if not (root / 'etc/skel/.config').resolve().is_relative_to(root):
        raise ValueError('Desktop defaults escape selected root')
    reviewed_defaults = (
        'xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml',
        'xfce4/xfconf/xfce-perchannel-xml/xsettings.xml',
        'xfce4/xfconf/xfce-perchannel-xml/xfce4-desktop.xml',
        'autostart/herizon-chat.desktop',
        'autostart/herizon-wallpaper.desktop',
        'autostart/herizon-desktop-tune.desktop',
        'gtk-3.0/gtk.css',
    )
    defaults = []
    for relative in reviewed_defaults:
        source = config / relative
        destination = root / 'etc/skel/.config' / relative
        if not destination.resolve().is_relative_to(root):
            raise ValueError('Reviewed desktop default escapes selected target')
        if not source.is_file() or destination.exists():
            continue
        data = source.read_bytes()
        if len(data) > 65536:
            raise ValueError('Desktop default exceeds the reviewed size bound')
        if relative == 'gtk-3.0/gtk.css' and data != b'@import url("file:///usr/share/herizon/gtk/herizon-focus.css");\n':
            continue
        defaults.append((destination, data))
    # Complete preflight above before the first target change.
    for name in ('passwd', 'shadow', 'group', 'gshadow'):
        path = root / 'etc' / name
        if not path.exists():
            continue
        cleaned = []
        for line in path.read_text().splitlines():
            fields = line.split(':')
            if fields[0] == 'herizon':
                continue
            if name in ('group', 'gshadow') and len(fields) >= 4:
                fields[3] = ','.join(member for member in fields[3].split(',') if member != 'herizon')
            cleaned.append(':'.join(fields))
        path.write_text('\n'.join(cleaned) + '\n')
    for relative in paths[4:7]:
        (root / relative).unlink(missing_ok=True)
    home = root / 'home/herizon'
    if home.exists():
        for destination, data in defaults:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open('xb') as output:
                output.write(data)
        shutil.rmtree(home)
    (root / 'etc/machine-id').write_bytes(b'')
    (root / 'var/lib/dbus/machine-id').unlink(missing_ok=True)
    for relative in ('usr/sbin/policy-rc.d', 'usr/share/applications/herizon-install.desktop',
                     'var/lib/systemd/random-seed', 'var/lib/urandom/random-seed'):
        (root / relative).unlink(missing_ok=True)
    for name in ('issue', 'motd'):
        (root / 'etc' / name).write_text('Herizon OS disk installation\nUse the account created during installation.\n')
    (root / 'etc/herizon').mkdir(parents=True, exist_ok=True)
    (root / 'etc/herizon/installed').write_text('Herizon disk installation\n')


def main():
    import libcalamares
    target = Path(libcalamares.globalstorage.value('rootMountPoint'))
    if not target.is_mount():
        return ('Invalid installation target', 'Target root is not a mounted filesystem.')
    finalize_target(target)
    return None


run = main
