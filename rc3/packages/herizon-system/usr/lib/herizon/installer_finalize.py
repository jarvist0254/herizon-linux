"""Remove live-session identity from an explicitly selected Herizon target.

finalize_target(root) keeps the exact legacy Desktop cleanup and persists no
role marker. finalize_target(root, role) performs the same cleanup for a
validated InstallRole and additionally persists the role marker only inside
the already-verified selected target. A missing or malformed role on the
explicit path is refused before the first target mutation.

Live-only state is removed by name: the live sudoers drop-in, the live LightDM
drop-in, the live getty autologin drop-in, the live-only polkit rule that
grants the install action in a live session, and the live-only LightDM
configuration the autologin generator points at. Nothing else is deleted, so
the packaged binaries and the setup/update/pack polkit actions survive.
Because /etc/lightdm/lightdm.conf is consumed as effective configuration even
after its drop-in is gone, an active ``autologin-user`` or
``autologin-user-timeout`` key inside the verified target's main LightDM file
is removed too, with every other line preserved byte for byte. The created
user's own password authentication is never touched: only the live account's
rows are dropped from the identity files.

An explicit role additionally carries that role's own default: a validated
Desktop role applies the persistent fresh-Desktop service default at the
selected root, after the full target preflight above and only as part of a
successful finalization. The entry, its verification and its refusal reasons
belong to the service-default authority -- this module names and checks none of
them, so a default is defined in exactly one place. That authority is reached at
one fixed, product-owned packaged location as well as through any search path
that already offers it, so the isolated installed entry, whose only search path
is the helper directory, still finds it; packaged authority bytes that are
missing, foreign, reachable through a link or writable by anyone other than
their owner fail finalization before the first target write. A deliberate
preservation (a role that is not Desktop, no enablement entry at all, or an
administrator's own nonstandard link) completes finalization; a default the
authority could not establish fails it, raising a useful non-secret refusal
whether or not the caller supplied the optional status collector, so an
installation is never reported as successful while the role's required default
is missing. A role
that is absent, malformed, or not Desktop never selects the Desktop default,
and the legacy one-argument path stays byte-behavioral and dependency-free,
exactly as before.
"""
from pathlib import Path
import shutil


class DesktopServiceDefaultError(ValueError):
    """The role's required service default could not be established on the target.

    Finalization refusals are ``ValueError``s on this surface, so a caller that
    already refuses a bad role or a bad target refuses an unestablished default
    the same way: loudly, and with no file content in the message.
    """


def _desktop_default_refusal(desktop_policy, status):
    """One useful sentence built only from the authority's closed vocabulary."""
    reason = status.get('reason') if isinstance(status, dict) else None
    vocabulary = {value for name, value in vars(desktop_policy).items()
                  if name.startswith('REASON_') and isinstance(value, str)}
    if isinstance(reason, str) and reason in vocabulary:
        return ('The validated Desktop role requires its fresh service default'
                ' and the selected target would not accept it: ' + reason)
    return ('The validated Desktop role requires its fresh service default'
            ' and the service policy reported no usable outcome')


# Live-session state that must never survive into an installed system. Each
# entry is removed by name, never by a positional slice, so adding an entry
# here can never silently change what gets deleted. Everything the installed
# system needs -- the packaged binaries, the setup/update/pack polkit actions,
# the created user's own password authentication -- is deliberately absent.
LIVE_ONLY_PATHS = (
    'etc/sudoers.d/herizon',
    'etc/lightdm/lightdm.conf.d/50-herizon.conf',
    'etc/systemd/system/getty@tty1.service.d/autologin.conf',
    'etc/polkit-1/rules.d/50-herizon-live-install.rules',
    'usr/share/herizon/live/lightdm.conf',
)

# /etc/lightdm/lightdm.conf is consumed as effective configuration even after
# the live drop-in is gone, so a static autologin key that reached it (the
# device capture shows exactly one) must be removed from the main file too.
LIGHTDM_EFFECTIVE_CONFIG = 'etc/lightdm/lightdm.conf'
LIGHTDM_AUTOLOGIN_KEYS = ('autologin-user', 'autologin-user-timeout')
LIGHTDM_CONFIG_BOUND = 262_144


def scrub_lightdm_autologin(text):
    """Return (text, removed_count) with every active autologin key dropped.

    Comments, section headers, blank lines and every other key are preserved
    byte for byte: this removes static autologin, it does not restyle an
    administrator's configuration.
    """
    kept = []
    removed = 0
    for line in text.splitlines(keepends=True):
        body = line.strip()
        if body and body[0] not in '#;' and '=' in body:
            key = body.split('=', 1)[0].strip()
            if key in LIGHTDM_AUTOLOGIN_KEYS:
                removed += 1
                continue
        kept.append(line)
    return ''.join(kept), removed


def _resolve_role(role):
    # The role authority is imported lazily so the legacy one-argument path
    # stays byte-behavioral and dependency-free, as before this extension.
    try:
        from li.sidecar_mode import InstallRole, MARKER_RELATIVE_PATH
    except ImportError:
        from sidecar_mode import InstallRole, MARKER_RELATIVE_PATH
    if role is None:
        raise ValueError('An explicit installation role is required')
    if isinstance(role, InstallRole):
        return role, MARKER_RELATIVE_PATH
    return InstallRole.parse(role), MARKER_RELATIVE_PATH


# Where the system cohort packages the service-default authority: every li/*.py
# is written below the fixed product root, so the authority's own file lives at
# exactly this reviewed directory. The installed entry ignores the environment,
# the user site and its own script directory, and adds only the administrator-
# owned helper directory, so the packaged authority is not reachable by name
# there and this constant is the whole of the second route. Nothing else selects
# it: not the environment, not argv, not the target, not the interpreter's
# search path.
PACKAGED_AUTHORITY_DIRECTORY = '/opt/herizon/li'
PACKAGED_AUTHORITY_NAME = 'desktop_service_policy'

# Stated without any path so a refusal about the authority discloses nothing
# beyond the fact that the installation cannot be completed as Desktop.
AUTHORITY_UNAVAILABLE_REFUSAL = ('The validated Desktop role requires its fresh'
                                 ' service default and the packaged service policy'
                                 ' is not available as one trustworthy reviewed file')


def _is_service_default_authority(candidate):
    """True only for a module that can actually answer for the role's default."""
    if not callable(getattr(candidate, 'apply_finalization_desktop_default', None)):
        return False
    return all(isinstance(getattr(candidate, name, None), str)
               for name in ('STATUS_APPLIED', 'STATUS_PRESERVED'))


def _packaged_service_default_authority():
    """Load the authority from its one fixed product path, or refuse to load it.

    Reading that exact file, rather than putting the product root on the
    interpreter's search path, is deliberate twice over. It leaves the isolated
    entry's search path exactly as packaging made it, and it registers no `li`
    package: the authority then resolves the installation role through the same
    module the bridge already validated, instead of meeting a second copy of a
    closed enumeration that would refuse its own role. Every link on the way in
    is refused, and so is a file anyone other than its owner may write -- a
    reviewed location is only trusted while it still holds reviewed bytes.
    """
    import os
    import stat
    directory = PACKAGED_AUTHORITY_DIRECTORY
    path = directory + '/' + PACKAGED_AUTHORITY_NAME + '.py'
    try:
        if not stat.S_ISDIR(os.lstat(directory).st_mode):
            return None
        module_stat = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(module_stat.st_mode) or module_stat.st_mode & 0o022:
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location(PACKAGED_AUTHORITY_NAME, path)
    if spec is None or spec.loader is None:
        return None
    authority = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(authority)
    except Exception:
        # Authority bytes that cannot be executed are unusable packaging, which
        # is a refusal here rather than a traceback from inside an installer.
        return None
    return authority if _is_service_default_authority(authority) else None


def _desktop_service_default_authority():
    # Imported on the explicit path before the first target mutation, so a
    # deployment missing the authority refuses the finalization instead of
    # silently skipping the role's default. A search path that already offers
    # the module -- a test or development checkout -- keeps answering for it
    # unchanged; the installed entry runs the isolated interpreter and falls
    # through to the packaged product location below.
    try:
        from li import desktop_service_policy
        authority = desktop_service_policy
    except ImportError:
        authority = None
    if authority is None:
        try:
            import desktop_service_policy
            authority = desktop_service_policy
        except ImportError:
            authority = None
    if authority is None:
        authority = _packaged_service_default_authority()
    if authority is None or not _is_service_default_authority(authority):
        raise DesktopServiceDefaultError(AUTHORITY_UNAVAILABLE_REFUSAL)
    return authority


# The Mothership role installs and enables its controller service. The units are
# packaged in the image; finalization only enables them in the selected target.
MOTHERSHIP_UNIT_DIRECTORY = 'usr/lib/systemd/system'
MOTHERSHIP_WANTS_DIRECTORY = 'etc/systemd/system/multi-user.target.wants'
MOTHERSHIP_UNITS = ('herizon-mothership-provision.service', 'herizon-mothership.service')


def _require_mothership_units(root):
    """Refuse, before any target write, a target that lacks the packaged units."""
    import os
    import stat
    for name in MOTHERSHIP_UNITS:
        unit = root / MOTHERSHIP_UNIT_DIRECTORY / name
        try:
            info = os.lstat(unit)
        except OSError:
            raise ValueError('Mothership service unit is missing from the target')
        if not stat.S_ISREG(info.st_mode) or not unit.resolve().is_relative_to(root):
            raise ValueError('Mothership service unit is not a regular file inside the target')


def _enable_mothership_units(root):
    """Create the multi-user.target.wants links inside the verified root, never following links."""
    import os
    import stat
    _require_mothership_units(root)
    current = root
    for part in Path(MOTHERSHIP_WANTS_DIRECTORY).parts:
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            current.mkdir()
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError('Refusing a linked or non-directory service wants path')
    for name in MOTHERSHIP_UNITS:
        link = current / name
        destination = '/' + MOTHERSHIP_UNIT_DIRECTORY + '/' + name
        if link.is_symlink():
            link.unlink()
        elif os.path.lexists(link):
            raise ValueError('Refusing to replace a non-link service enablement entry')
        os.symlink(destination, link)


def finalize_target(root: Path, role=None, desktop_default_status=None) -> None:
    persist_role = None
    marker_relative = None
    desktop_policy = None
    if role is not None:
        persist_role, marker_relative = _resolve_role(role)
        desktop_policy = _desktop_service_default_authority()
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
    if persist_role is not None and persist_role.token == 'mothership':
        _require_mothership_units(root)
    paths = ['etc/passwd', 'etc/shadow', 'etc/group', 'etc/gshadow',
             'etc/sudoers.d/herizon', 'etc/lightdm/lightdm.conf.d/50-herizon.conf',
             'etc/systemd/system/getty@tty1.service.d/autologin.conf',
             'etc/machine-id', 'var/lib/dbus/machine-id', 'home/herizon',
             'etc/herizon', 'etc/skel', 'etc/issue', 'etc/motd',
             'usr/sbin/policy-rc.d', 'usr/share/applications/herizon-install.desktop',
             'var/lib/systemd/random-seed', 'var/lib/urandom/random-seed',
             'etc/polkit-1/rules.d/50-herizon-live-install.rules',
             'usr/share/herizon/live/lightdm.conf',
             'etc/lightdm/lightdm.conf']
    for relative in paths:
        path = root / relative
        # The D-Bus identity is commonly an absolute symlink. Unlink its
        # directory entry; never resolve or write its destination.
        checked = path.parent if relative == 'var/lib/dbus/machine-id' else path
        if not checked.resolve().is_relative_to(root):
            raise ValueError('Target path escapes selected root')
    # The live-only set must be exactly the entries named above, still inside
    # the selected root; a positional slice would let an inserted path silently
    # change what gets deleted.
    for relative in LIVE_ONLY_PATHS:
        if relative not in paths:
            raise ValueError('Live-only removal is not a reviewed target path')
    lightdm_config = root / LIGHTDM_EFFECTIVE_CONFIG
    effective_config = None
    if lightdm_config.is_symlink():
        raise ValueError('Refusing a symlinked LightDM effective configuration')
    if lightdm_config.is_file():
        raw_config = lightdm_config.read_bytes()
        if len(raw_config) > LIGHTDM_CONFIG_BOUND:
            raise ValueError('LightDM effective configuration exceeds the reviewed bound')
        try:
            text_config = raw_config.decode('utf-8')
        except UnicodeDecodeError:
            raise ValueError('LightDM effective configuration is not text')
        scrubbed, removed = scrub_lightdm_autologin(text_config)
        if removed:
            effective_config = (lightdm_config, scrubbed, removed)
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
    for relative in LIVE_ONLY_PATHS:
        (root / relative).unlink(missing_ok=True)
    if effective_config is not None:
        lightdm_config, scrubbed, _removed = effective_config
        # newline='' writes back exactly the lines that were read: an
        # administrator's CRLF or LF endings are never re-encoded on the way
        # out, so every preserved line stays byte for byte.
        lightdm_config.write_text(scrubbed, encoding='utf-8', newline='')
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
    if persist_role is not None and persist_role.token == 'sidecar':
        try:
            from li.sidecar_mode import SIDECAR_ISSUE_TEXT
        except ImportError:
            from sidecar_mode import SIDECAR_ISSUE_TEXT
        issue_text = SIDECAR_ISSUE_TEXT
    else:
        issue_text = 'Herizon Linux by JE Horizon disk installation\nUse the account created during installation.\n'
    for name in ('issue', 'motd'):
        # The mode broker owns these exact notice strings and can restore
        # the Desktop notice when Sidecar is disabled.
        (root / 'etc' / name).write_text(issue_text)
    (root / 'etc/herizon').mkdir(parents=True, exist_ok=True)
    (root / 'etc/herizon/installed').write_text('Herizon disk installation\n')
    if persist_role is not None:
        # The preflight above already verified etc/herizon stays inside the
        # selected root; the role token is persisted nowhere else. Any
        # planted symlink at the marker entry is unlinked, never followed.
        marker = root.joinpath(*Path(marker_relative).parts)
        if marker.is_symlink():
            marker.unlink()
        import os as _role_os
        import tempfile as _role_temp
        with _role_temp.NamedTemporaryFile(mode="w", dir=marker.parent, delete=False) as role_tmp:
            role_tmp.write(persist_role.marker_text())
            role_tmp.flush()
            _role_os.fchmod(role_tmp.fileno(), 0o644)
        try:
            _role_os.replace(role_tmp.name, marker)
        finally:
            Path(role_tmp.name).unlink(missing_ok=True)
        # Successful finalization is the only moment the role's own default may
        # act, and it acts inside the root verified above. A refusal or a
        # preservation is reported, never inferred by the caller.
        status = desktop_policy.apply_finalization_desktop_default(
            root, role=persist_role)
        if desktop_default_status is not None:
            desktop_default_status.update(status)
        # A deliberate preservation -- another role, no entry at all, or an
        # administrator's own link -- is a completed finalization. Anything the
        # authority could not establish fails it, with or without a collector:
        # an installed Desktop must never be reported successful while its
        # required service default is missing.
        outcome = status.get('status') if isinstance(status, dict) else None
        if outcome not in (desktop_policy.STATUS_APPLIED, desktop_policy.STATUS_PRESERVED):
            raise DesktopServiceDefaultError(_desktop_default_refusal(desktop_policy, status))
        if persist_role.token == 'mothership':
            _enable_mothership_units(root)


def main():
    import libcalamares
    target = Path(libcalamares.globalstorage.value('rootMountPoint'))
    if not target.is_mount():
        return ('Invalid installation target', 'Target root is not a mounted filesystem.')
    finalize_target(target)
    return None


run = main
