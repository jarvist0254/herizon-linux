"""Merge the user-requested chat restore action into Thunar's desktop menu."""
import os
from pathlib import Path
import stat
import tempfile
import xml.etree.ElementTree as ET

ACTION_ID = 'herizon-restore-ai-chat'
COMMAND = '/usr/local/bin/herizon-desktop_bubble --restore'

def _safe_owned(path, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('unsafe desktop action configuration')
    if not directory and info.st_nlink != 1:
        raise ValueError('unsafe desktop action configuration')
    return info

def ensure_restore_action(config: Path, fallback: Path | None = None) -> bool:
    config = Path(config).absolute()
    folder = config / 'Thunar'
    for path in (config, folder):
        if path.exists() or path.is_symlink():
            _safe_owned(path, directory=True)
        else:
            path.mkdir(mode=0o700)
    target = folder / 'uca.xml'
    previous = None
    mode = 0o600
    existed = target.exists() or target.is_symlink()
    if existed:
        info = _safe_owned(target)
        if info.st_size > 128 * 1024:
            raise ValueError('oversized desktop action configuration')
        previous = target.read_bytes()
        mode = stat.S_IMODE(info.st_mode)
    elif fallback is not None and fallback.exists():
        info = fallback.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 128 * 1024:
            raise ValueError('unsafe default desktop action configuration')
        previous = fallback.read_bytes()
    raw = previous if previous is not None else b'<actions/>'
    if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
        raise ValueError('unsupported desktop action XML declarations')
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    root = ET.fromstring(raw, parser=parser)
    if root.tag != 'actions':
        raise ValueError('unsupported desktop action configuration')
    ours = [row for row in root.findall('action') if row.findtext('unique-id') == ACTION_ID]
    if len(ours) > 1:
        raise ValueError('duplicate desktop restore action identity')
    if ours:
        if ours[0].findtext('command') != COMMAND:
            raise ValueError('desktop restore action identity is owned by another command')
        return False
    action = ET.SubElement(root, 'action')
    for name, text in [('icon', 'herizon-logo'), ('name', 'Restore AI Chat'), ('unique-id', ACTION_ID), ('command', COMMAND), ('description', 'Show Herizon chat on this desktop'), ('patterns', '*')]:
        ET.SubElement(action, name).text = text
    ET.SubElement(action, 'directories')
    updated = ET.tostring(root, encoding='utf-8', xml_declaration=True) + b'\n'
    descriptor, staged = tempfile.mkstemp(prefix='.herizon-uca-', dir=folder)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(staged, mode)
        _safe_owned(config, directory=True)
        _safe_owned(folder, directory=True)
        # Do not overwrite a concurrent user edit or an object switched to a
        # symlink/hardlink while the action was being prepared.
        if target.exists() or target.is_symlink():
            _safe_owned(target)
            if target.read_bytes() != previous:
                raise ValueError('desktop action configuration changed during update')
        elif existed:
            raise ValueError('desktop action configuration disappeared during update')
        os.replace(staged, target)
    finally:
        Path(staged).unlink(missing_ok=True)
    return True

def main():
    config = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config')))
    ensure_restore_action(config, Path('/etc/xdg/Thunar/uca.xml'))
    print('Desktop Restore AI Chat action ready.')
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
