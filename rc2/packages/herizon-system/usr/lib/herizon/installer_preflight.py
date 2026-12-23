#!/usr/bin/python3 -I
"""Typed-role installer preflight for the live user session.

Two surfaces share this one reviewed file (SPEC D1 option b):

- Dialog mode (no arguments): a native PySide6 role-selection dialog naming
  Desktop, Mothership and Sidecar, with Desktop pre-selected, plus the current
  read-only Windows/layout reading. Sidecar selects a headless installed role; 
  enrollment and agent configuration require separate setup.
  Acceptance prints exactly one validated role token on stdout;
  cancellation or an unconfirmed selection prints nothing and launches
  nothing. The dialog itself never escalates, mounts writable, repairs a
  disk, starts Calamares, or activates a service or the network.
- Privileged helper mode (``--launch-privileged <TOKEN>``), invoked through
  ``sudo -n`` or ``pkexec`` by the generated herizon-install launcher at the
  fixed installed path below: validate argv strictly and effective root
  privilege, then exec the fixed Calamares executable with the validated
  role set in the constructed child environment. Because the enum travels
  as argv, a privilege tool that strips the caller environment (pkexec)
  still delivers it; argv never contributes a path or a command. Only a role
  the installer is allowed to offer reaches Calamares. The closed enum stays
  three-valued, because the persisted role and the boot-time generator still
  need it; a token outside the offered set is refused here rather than being
  silently reinterpreted as another role.

The role authority is imported from li.sidecar_mode (source/test context) or
its byte-identical installed copy next to this helper (python3 -I context).
"""

import os
import sys
from enum import Enum
from pathlib import Path

try:
    from li.sidecar_mode import (ENVIRONMENT_VARIABLE, INSTALLER_OFFERED_ROLES,
                                 InstallRole, installer_offered_tokens)
except ImportError:
    from sidecar_mode import (ENVIRONMENT_VARIABLE, INSTALLER_OFFERED_ROLES,
                              InstallRole, installer_offered_tokens)

# Fixed routes. The only executable the privileged path may start and the
# only location the launcher may invoke as helper are constants here.
CALAMARES_EXECUTABLE = '/usr/bin/calamares'
HELPER_PATH = '/usr/lib/herizon/installer-preflight'
PRIVILEGED_ARGUMENT = '--launch-privileged'

ESP_WINDOWS_BOOT_PATH = 'EFI/Microsoft/Boot/bootmgfw.efi'
MAX_ESP_ENTRIES = 2000
MAX_DISKS = 64
MAX_PARTITIONS = 512

# Filesystems that are encrypted or that this preflight cannot interpret.
# They never count toward "no Windows"; they make the layout uncertain.
ENCRYPTED_OR_UNSUPPORTED = frozenset(
    ('bitlocker', 'crypto_luks', 'luks', 'tcrypt', 'lvm2_member',
     'raid_member', 'isw_raid_member', 'unknown'))


class ObservationState(Enum):
    COMPLETE = 'complete'
    INCOMPLETE = 'incomplete'
    UNAVAILABLE = 'unavailable'


class Observation:
    """One bounded answer from an injectable read-only observation source."""

    def __init__(self, state, items=(), reason=''):
        if not isinstance(state, ObservationState):
            raise ValueError('Observation requires an ObservationState')
        self.state = state
        self.items = tuple(items)
        self.reason = reason

    @classmethod
    def complete(cls, items=()):
        return cls(ObservationState.COMPLETE, items)

    @classmethod
    def incomplete(cls, reason):
        return cls(ObservationState.INCOMPLETE, (), reason)

    @classmethod
    def unavailable(cls, reason):
        return cls(ObservationState.UNAVAILABLE, (), reason)

    @property
    def observed(self):
        return self.state is ObservationState.COMPLETE


class LayoutStatus(Enum):
    WINDOWS_PRESENT = 'windows detected'
    WINDOWS_ABSENT = 'no windows observed'
    UNCERTAIN = 'uncertain'


class DiskObservation:
    def __init__(self, disk_id, size_bytes, partitions=()):
        self.disk_id = disk_id
        self.size_bytes = size_bytes
        self.partitions = tuple(partitions)


class PartitionObservation:
    def __init__(self, partition_id, filesystem=None, uuid=None, label=None,
                 type_name=None, flags=()):
        self.partition_id = partition_id
        self.filesystem = (filesystem or '').lower()
        self.uuid = uuid
        self.label = label
        self.type_name = (type_name or '').lower()
        self.flags = frozenset(flag.lower() for flag in flags)


class LayoutFinding:
    def __init__(self, status, reasons=(), positives=()):
        self.status = status
        self.reasons = tuple(reasons)
        self.positives = tuple(positives)

    def summary(self):
        parts = [self.status.value]
        if self.positives:
            parts.append('evidence: ' + '; '.join(self.positives))
        if self.reasons:
            parts.append('caveats: ' + '; '.join(self.reasons))
        if self.status is LayoutStatus.UNCERTAIN:
            parts.append('uncertain evidence never means "no Windows" and '
                         'never grants overwrite permission')
        return ' | '.join(parts)


def _partition_windows_evidence(partition):
    if partition.filesystem == 'ntfs' and 'microsoft' in partition.type_name:
        return 'Windows data partition on disk %s' % partition.partition_id
    return None


def _partition_blocker(partition):
    if partition.filesystem in ENCRYPTED_OR_UNSUPPORTED:
        return 'encrypted or unsupported filesystem (%s) on %s' % (
            partition.filesystem or 'none', partition.partition_id)
    if not partition.filesystem and (
            'msftres' in partition.flags or 'reserved' in partition.type_name):
        return 'uninterpretable reserved partition on %s' % partition.partition_id
    return None


def assess_disks(disk_observation):
    """Return (state, disks, reasons) with identity/duplicate review applied."""
    if not disk_observation.observed:
        return disk_observation.state, (), (disk_observation.reason or
                                           'disk inventory incomplete')
    if len(disk_observation.items) > MAX_DISKS:
        return (ObservationState.INCOMPLETE, (),
                ('disk inventory exceeds the reviewed bound',))
    reasons = []
    disks = []
    seen_ids = set()
    for disk in disk_observation.items:
        if not isinstance(disk, DiskObservation) or not disk.disk_id:
            reasons.append('disk identity missing')
            continue
        if disk.disk_id in seen_ids:
            reasons.append('duplicate or unstable disk identity %s' % disk.disk_id)
            continue
        seen_ids.add(disk.disk_id)
        if len(disk.partitions) > MAX_PARTITIONS:
            reasons.append('partition set exceeds the reviewed bound on %s' % disk.disk_id)
            continue
        disks.append(disk)
    state = ObservationState.COMPLETE if not reasons else ObservationState.INCOMPLETE
    return state, tuple(disks), tuple(reasons)


def collect_layout(disk_observation, esp_observation, firmware_observation):
    """Pure verdict over three injected read-only observations.

    Positive Windows evidence anywhere wins. A complete, mutually
    consistent observation with no evidence reports no Windows. Unknown,
    inaccessible, encrypted, duplicate-ID or partial evidence is uncertain
    and never means "no Windows".
    """
    positives = []
    caveats = []

    state, disks, disk_reasons = assess_disks(disk_observation)
    caveats.extend(disk_reasons)
    for disk in disks:
        for partition in disk.partitions:
            evidence = _partition_windows_evidence(partition)
            if evidence:
                positives.append(evidence)
            blocker = _partition_blocker(partition)
            if blocker:
                caveats.append(blocker)
                state = ObservationState.INCOMPLETE

    if esp_observation.observed:
        for entry in esp_observation.items:
            if str(entry).replace('\\', '/').upper() == ESP_WINDOWS_BOOT_PATH.upper():
                positives.append('Windows firmware boot loader %s on the ESP' % ESP_WINDOWS_BOOT_PATH)
    else:
        state = ObservationState.INCOMPLETE
        caveats.append(esp_observation.reason or 'EFI System Partition unreadable')

    if firmware_observation.observed:
        for entry in firmware_observation.items:
            name = getattr(entry, 'name', entry)
            if isinstance(name, str) and 'windows' in name.lower():
                positives.append('firmware boot entry %r' % name)
    else:
        state = ObservationState.INCOMPLETE
        caveats.append(firmware_observation.reason or 'firmware boot entries unreadable')

    if positives:
        return LayoutFinding(LayoutStatus.WINDOWS_PRESENT, caveats, positives)
    if state is not ObservationState.COMPLETE:
        return LayoutFinding(LayoutStatus.UNCERTAIN, caveats)
    return LayoutFinding(LayoutStatus.WINDOWS_ABSENT, caveats)


def safe_call_to_observation(source, label):
    """Invoke one injected production source without ever writing anywhere."""
    try:
        result = source()
    except Exception:
        return Observation.unavailable('%s source unavailable' % label)
    if isinstance(result, Observation):
        return result
    return Observation.complete(result)


def bounded_esp_listing(esp_root):
    """List ESP file paths up to the reviewed bound. Read-only walk."""
    root = Path(esp_root)
    if not root.is_dir():
        raise OSError('ESP mount point is not a readable directory')
    entries = []
    for path in root.rglob('*'):
        if len(entries) >= MAX_ESP_ENTRIES:
            return Observation.incomplete('EFI System Partition exceeds the reviewed listing bound')
        if path.is_file():
            entries.append(str(path.relative_to(root)))
    return Observation.complete(entries)


def probe_esp_read_only(device, mount):
    """Probe one ESP device through an injected read-only mount session.

    The session must mount with exactly ro,nosuid,nodev,noexec and the
    session is released cleanly even when listing fails. The production
    session below is Linux-only; tests inject recording fixtures.
    """
    session = None
    try:
        try:
            device_text = str(device)
        except Exception:
            return Observation.unavailable('EFI System Partition identity invalid')
        if not device_text.startswith('/dev/') or not _is_safe_device_path(device_text):
            return Observation.unavailable('EFI System Partition device name rejected')
        try:
            session = mount.mount_read_only(device_text)
            return bounded_esp_listing(session)
        except Exception:
            return Observation.unavailable('EFI System Partition could not be read')
    finally:
        if session is not None:
            mount.release(session)


def _is_safe_device_path(text):
    extra = set(text[len('/dev/'):])
    return not extra - set('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789/._-')


def find_esp_candidates(disk_observation):
    candidates = []
    if not disk_observation.observed:
        return candidates
    for disk in disk_observation.items:
        for partition in disk.partitions:
            if partition.filesystem in ('vfat', 'fat32') and (
                    'esp' in partition.flags or 'boot' in partition.flags):
                candidates.append(partition)
    return candidates


class LinuxReadOnlyMount:
    """Production ESP session: exactly ro,nosuid,nodev,noexec on Linux.

    Not exercised by the authoring tests (Windows host); image behavior is
    NOT_CHECKED until a real live session runs it. Any failure surfaces as
    an unavailable observation, which keeps the layout uncertain.
    """

    OPTIONS = ('ro', 'nosuid', 'nodev', 'noexec')

    def __init__(self):
        if sys.platform != 'linux':
            raise RuntimeError('ESP read-only probe requires a Linux image session')

    def mount_read_only(self, device):
        import subprocess
        import tempfile
        directory = Path(tempfile.mkdtemp(prefix='herizon-esp-probe-'))
        try:
            subprocess.run(
                ['/bin/mount', '-o', ','.join(self.OPTIONS), '--', device, str(directory)],
                check=True, timeout=30)
        except Exception:
            directory.rmdir()
            raise
        return directory

    def release(self, directory):
        import subprocess
        try:
            subprocess.run(['/bin/umount', '--', str(directory)], check=True, timeout=30)
        finally:
            try:
                directory.rmdir()
            except OSError:
                pass


class LinuxDiskInventory:
    """Read-only lsblk inventory (no device opens, no writes)."""

    def __init__(self):
        if sys.platform != 'linux':
            raise RuntimeError('Disk inventory requires a Linux image session')

    def __call__(self):
        import json
        import subprocess
        result = subprocess.run(
            ['lsblk', '-J', '-b', '-o',
             'NAME,KNAME,TYPE,SIZE,FSTYPE,UUID,LABEL,PARTTYPENAME,PARTFLAGS,MOUNTPOINT'],
            check=True, capture_output=True, timeout=60)
        payload = json.loads(result.stdout.decode('utf-8'))
        disks = []
        for block in payload.get('blockdevices', []):
            if block.get('TYPE') != 'disk':
                continue
            partitions = []
            for child in block.get('children', []) or []:
                if child.get('TYPE') != 'part':
                    continue
                flags = [item for item in (child.get('PARTFLAGS') or '').split(',') if item]
                if child.get('MOUNTPOINT') == '/boot/efi':
                    flags.append('esp')
                partitions.append(PartitionObservation(
                    child.get('KNAME') or child.get('NAME'),
                    filesystem=child.get('FSTYPE'),
                    uuid=child.get('UUID'),
                    label=child.get('LABEL'),
                    type_name=child.get('PARTTYPENAME'),
                    flags=flags))
            disks.append(DiskObservation(
                block.get('KNAME') or block.get('NAME'),
                block.get('SIZE'), partitions))
        return Observation.complete(disks)


class LinuxFirmwareEntries:
    """Read-only efibootmgr view of firmware boot entries."""

    def __init__(self):
        if sys.platform != 'linux':
            raise RuntimeError('Firmware boot entries require a Linux image session')

    def __call__(self):
        import subprocess
        result = subprocess.run(['efibootmgr', '-v'], capture_output=True, timeout=60)
        if result.returncode != 0:
            # BIOS systems and restricted live sessions legitimately fail;
            # that keeps the layout uncertain, never "no Windows".
            return Observation.incomplete(
                'firmware boot entries not readable in this session')
        names = []
        for line in result.stdout.decode('utf-8', 'replace').splitlines():
            if line.lower().startswith('boot'):
                names.append(line)
        return Observation.complete(names)


def collect_live_layout(sources):
    """Run the bounded live pipeline over injected sources (never a host probe
    from the author session; tests pass fakes or omit this path)."""
    disks, esp_probe, firmware = sources
    disk_obs = safe_call_to_observation(disks, 'disk')
    candidates = find_esp_candidates(disk_obs)
    if len(candidates) > 1:
        esp_obs = Observation.incomplete('multiple EFI System Partition candidates')
    elif len(candidates) == 1:
        esp_obs = probe_esp_read_only(candidates[0].partition_id, esp_probe)
    elif not disk_obs.observed:
        esp_obs = Observation.incomplete('EFI System Partition not identified')
    else:
        esp_obs = Observation.complete(())
    firmware_obs = safe_call_to_observation(firmware, 'firmware')
    return collect_layout(disk_obs, esp_obs, firmware_obs)


ROLE_PRESENTATION = (
    (InstallRole.DESKTOP, 'Desktop',
     'Start with the full graphical desktop. This is the default choice.'),
    (InstallRole.MOTHERSHIP, 'Mothership',
     'Creates a local controller and operator credentials on first boot. Remote nodes need separate network setup and enrollment.'),
    (InstallRole.SIDECAR, 'Sidecar',
     'Starts without a desktop. Configure the agent and enroll it separately. ' 
     'To restore Desktop, sign in at the console, run sudo sidecar-mode-control disable and reboot.'),
)


def build_preflight_dialog(layout_summary):
    from PySide6.QtWidgets import (QDialog, QRadioButton, QVBoxLayout,
                                   QLabel, QHBoxLayout, QPushButton, QGroupBox)
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QScrollArea, QWidget, QFrame
    dialog = QDialog()
    dialog.setWindowTitle('Install Herizon Linux by JE Horizon')
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(18, 16, 18, 14)
    layout.setSpacing(12)
    area = QScrollArea(dialog)
    area.setFrameShape(QFrame.NoFrame)
    area.setWidgetResizable(True)
    inner = QWidget()
    body = QVBoxLayout(inner)
    body.setContentsMargins(0, 0, 8, 0)
    body.setSpacing(10)
    heading = QLabel('Choose an installation role', inner)
    heading.setStyleSheet('font-size: 18px; font-weight: 600;')
    heading.setWordWrap(True)
    body.addWidget(heading)
    summary = QLabel(inner)
    summary.setTextFormat(Qt.PlainText)
    summary.setText('Windows and disk layout (read only)' + chr(10) + str(layout_summary))
    summary.setWordWrap(True)
    body.addWidget(summary)
    group = QGroupBox('Installed role', inner)
    roles = QVBoxLayout(group)
    roles.setSpacing(5)
    radios = {}
    for role, title, meaning in ROLE_PRESENTATION:
        radio = QRadioButton(title, group)
        radio.setObjectName('role-%s' % role.token)
        radio.setAccessibleDescription(meaning)
        radio.setStyleSheet('font-weight: 600;')
        radios[role] = radio
        roles.addWidget(radio)
        description = QLabel(meaning, group)
        description.setWordWrap(True)
        description.setTextFormat(Qt.PlainText)
        description.setObjectName('details-%s' % role.token)
        description.setContentsMargins(23, 0, 4, 7)
        roles.addWidget(description)
    body.addWidget(group)
    body.addStretch(1)
    area.setWidget(inner)
    layout.addWidget(area, 1)
    bounds = dialog.screen().availableGeometry()
    dialog.resize(min(720, bounds.width() - 32), min(438, bounds.height() - 80))
    # Desktop is pre-selected so the operator always sees a concrete default,
    # and Install still needs an explicit click: a pre-selection is an offer,
    # never a consent. Sidecar requires an explicit selection.
    default_radio = radios[INSTALLER_OFFERED_ROLES[0]]
    default_radio.setChecked(True)
    buttons = QHBoxLayout()
    cancel = QPushButton('Cancel', dialog)
    confirm = QPushButton('Install', dialog)
    confirm.setObjectName('confirm-install')
    buttons.addStretch(1)
    buttons.addWidget(cancel)
    buttons.addWidget(confirm)
    layout.addLayout(buttons)

    dialog.radios = radios
    dialog.selected_role = None
    dialog.default_role = INSTALLER_OFFERED_ROLES[0]

    def current_selection():
        for role, radio in radios.items():
            if radio.isChecked():
                return role
        return None

    def confirm_selection():
        dialog.selected_role = current_selection()
        if dialog.selected_role is None:
            dialog.reject()
            return
        dialog.accept()

    cancel.clicked.connect(dialog.reject)
    confirm.clicked.connect(confirm_selection)
    dialog.current_selection = current_selection
    dialog.confirm_selection = confirm_selection
    return dialog


def choose_role(app, layout_summary):
    """Open the modal role dialog; return an InstallRole or None (cancel)."""
    from PySide6.QtWidgets import QDialog
    dialog = build_preflight_dialog(layout_summary)
    if dialog.exec() != QDialog.Accepted:
        return None
    return dialog.selected_role


def privileged_request(argv_tail, environ, is_effective_root):
    """Pure privileged-route contract: fixed argv, fixed executable,
    constructed child environment. Raises before anything is launched."""
    if len(argv_tail) != 2 or argv_tail[0] != PRIVILEGED_ARGUMENT:
        raise ValueError('Privileged launch requires exactly one role token after %s'
                         % PRIVILEGED_ARGUMENT)
    role = InstallRole.parse(argv_tail[1])
    # A token outside the closed installer-offered set is refused.
    if role not in INSTALLER_OFFERED_ROLES:
        raise ValueError('%s is not an installer role (offered: %s)'
                         % (role.token, '|'.join(installer_offered_tokens())))
    if not is_effective_root():
        raise PermissionError('Privileged launch requires effective root privilege')
    child_env = dict(environ)
    # The caller environment may have been stripped (pkexec) or filtered
    # (sudoers env_reset); the child environment is built here, from argv.
    child_env['GTK_THEME'] = 'Greybird-dark'
    child_env['QT_QPA_PLATFORMTHEME'] = 'gtk3'
    child_env[ENVIRONMENT_VARIABLE] = role.token
    return CALAMARES_EXECUTABLE, [CALAMARES_EXECUTABLE], child_env


def run_privileged(argv_tail, environ, execute, is_effective_root):
    executable, argv, child_env = privileged_request(argv_tail, environ, is_effective_root)
    execute(executable, argv, child_env)


def _default_effective_root():
    geteuid = getattr(os, 'geteuid', None)
    if geteuid is None:
        return lambda: False
    return lambda: geteuid() == 0


def main(argv=None, environ=None, sources=None, execute=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    environ = dict(os.environ if environ is None else environ)
    if argv and argv[0] == PRIVILEGED_ARGUMENT:
        if execute is None:
            execute = os.execve
        run_privileged(argv, environ, execute, _default_effective_root())
        return 0
    try:
        import PySide6  # noqa: F401
    except ImportError:
        sys.stderr.write('PySide6 is required for the installer preflight dialog\n')
        return 2
    if sources is None:
        sources = (LinuxDiskInventory(), LinuxReadOnlyMount(), LinuxFirmwareEntries())
    finding = collect_live_layout(sources)
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    role = choose_role(app, finding.summary())
    if role is None:
        return 1
    sys.stdout.write(role.token + '\n')
    return 0
