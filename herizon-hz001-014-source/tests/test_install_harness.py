from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
VM_LAB = ROOT / "vm-lab"
if str(VM_LAB) not in sys.path:
    sys.path.insert(0, str(VM_LAB))

@pytest.fixture
def harness_module():
    try:
        import herizon_install_test
    except ModuleNotFoundError:
        return None
    return herizon_install_test


def test_install_harness_implementation_exists(harness_module):
    assert harness_module is not None, "install harness implementation is missing"


@pytest.fixture
def harness(harness_module):
    if harness_module is None:
        pytest.skip("install harness implementation is not present yet")
    return harness_module


def config(harness, tmp_path: Path, iso: Path, digest: str, *, firmware: str = "bios", name: str | None = None):
    owned_root = tmp_path / "owned-vms"
    vm_name = name or f"herizon-install-{firmware}-20261005-123456"
    return harness.InstallConfig(
        iso=iso,
        expected_sha256=digest,
        firmware=firmware,
        vm_name=vm_name,
        owned_root=owned_root,
        evidence_dir=tmp_path / "evidence" / firmware,
    )


def with_owned_readbacks(harness, cfg, runner, *, vm_uuid='00000000-0000-0000-0000-000000000071'):
    """Add realistic VBox identity/medium readbacks around a scripted action runner."""
    def wrapped(*args):
        result = runner(*args)
        if args[0] == 'showvminfo' and result.returncode == 0:
            text = result.stdout
            if 'VMState=' not in text:
                text += 'VMState="poweroff"\n'
            if 'UUID=' not in text:
                text += f'UUID="{vm_uuid}"\n'
            if 'CfgFile=' not in text:
                text += f'CfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
            if 'storagecontrollername0=' not in text:
                text += 'storagecontrollername0="SATA"\n'
            if '"SATA-0-0"=' not in text:
                text += f'"SATA-0-0"="{cfg.iso.resolve()}"\n'
            if '"SATA-1-0"=' not in text:
                text += f'"SATA-1-0"="{cfg.disk_path}"\n'
            if cfg.data_disk_gib is not None and '"SATA-2-0"=' not in text:
                text += f'"SATA-2-0"="{cfg.data_disk_path}"\n'
            return harness.VBoxResult(result.returncode, text, result.stderr)
        if args[0] == 'showmediuminfo':
            path = Path(args[2]).resolve()
            if path == cfg.disk_path.resolve():
                medium_uuid, size = '00000000-0000-0000-0000-000000000072', cfg.disk_gib * 1024**3
            elif cfg.data_disk_gib is not None and path == cfg.data_disk_path.resolve():
                medium_uuid, size = '00000000-0000-0000-0000-000000000073', cfg.data_disk_gib * 1024**3
            else:
                return harness.VBoxResult(1, '', 'unowned medium in test fixture')
            return harness.VBoxResult(0, f'UUID: {medium_uuid}\nLocation: {path}\nStorage format: VDI\nCapacity: {size // 1024**2} MBytes\n', '')
        return result
    return wrapped


def test_preflight_checks_candidate_iso_digest_and_expected_firmware(tmp_path, harness):
    iso = tmp_path / "candidate.iso"
    iso.write_bytes(b"candidate ISO fixture")
    expected = hashlib.sha256(iso.read_bytes()).hexdigest()
    cfg = config(harness, tmp_path, iso, expected, firmware="efi")

    result = harness.preflight(cfg)

    assert result["state"] == "READY"
    assert result["iso_sha256"] == expected
    assert result["firmware"] == "efi"
    with pytest.raises(ValueError, match="SHA-256"):
        harness.preflight(config(harness, tmp_path, iso, "0" * 64))


def test_reserved_name_and_vm_path_reject_unowned_or_traversing_targets(tmp_path, harness):
    iso = tmp_path / "candidate.iso"
    iso.write_bytes(b"iso")
    cfg = config(harness, tmp_path, iso, hashlib.sha256(b"iso").hexdigest())
    harness.validate_identity(cfg)

    cfg.vm_name = "NET225-Isolated"
    with pytest.raises(ValueError, match="reserved Herizon"):
        harness.validate_identity(cfg)

    cfg.vm_name = "herizon-install-bios-20261005-123456"
    cfg.vm_dir = cfg.owned_root / ".." / "NET225-Isolated"
    with pytest.raises(ValueError, match="owned VM path"):
        harness.validate_identity(cfg)


def test_running_unrelated_vm_blocks_any_mutating_vbox_call(harness):
    calls = []

    def runner(*args):
        calls.append(args)
        if args == ("list", "runningvms"):
            return harness.VBoxResult(0, '"herizon-build-120-20261006" {00000000-0000-0000-0000-000000000002}\n', "")
        return harness.VBoxResult(0, "", "")

    with pytest.raises(RuntimeError, match="unrelated VirtualBox VMs"):
        harness.require_host_idle(runner)
    assert calls == [("list", "runningvms")]


def test_explicit_running_vm_uuid_allowlist_permits_only_the_exact_uuid(harness):
    allowed = "d9c70f75-6c13-4294-819f-08f4d974944e"
    calls = []

    def runner(*args):
        calls.append(args)
        return harness.VBoxResult(0, f'"NET225-Isolated" {{{allowed}}}\n', "")

    harness.require_host_idle(runner, (allowed,))

    assert calls == [("list", "runningvms")]


@pytest.mark.parametrize("row", [
    '"NET225-Isolated" {d9c70f75-6c13-4294-819f-08f4d974944f}',
    '"unknown-vm" {00000000-0000-0000-0000-000000000001}',
    'not a VirtualBox running VM row',
    '"NET225-Isolated" {not-a-uuid}',
])
def test_running_vm_uuid_allowlist_fails_closed_on_unapproved_or_malformed_rows(harness, row):
    allowed = "d9c70f75-6c13-4294-819f-08f4d974944e"

    with pytest.raises(RuntimeError, match="running VM|VirtualBox"):
        harness.require_host_idle(
            lambda *args: harness.VBoxResult(0, row + "\n", ""), (allowed,)
        )


def test_running_vm_list_failure_is_not_exempted_by_allowlist(harness):
    allowed = "d9c70f75-6c13-4294-819f-08f4d974944e"

    with pytest.raises(RuntimeError, match="cannot establish VirtualBox host idleness"):
        harness.require_host_idle(
            lambda *args: harness.VBoxResult(1, '"NET225-Isolated" {' + allowed + '}', "denied"),
            (allowed,),
        )


@pytest.mark.parametrize("allowlist", [
    ("not-a-uuid",),
    ("D9C70F75-6C13-4294-819F-08F4D974944E",),
    ("d9c70f75-6c13-4294-819f-08f4d974944e", "d9c70f75-6c13-4294-819f-08f4d974944e"),
    tuple(f"00000000-0000-0000-0000-{value:012x}" for value in range(9)),
    ["d9c70f75-6c13-4294-819f-08f4d974944e"],
])
def test_invalid_running_vm_uuid_allowlists_are_rejected(tmp_path, harness, allowlist):
    iso = tmp_path / "candidate.iso"
    iso.write_bytes(b"iso")
    cfg = config(harness, tmp_path, iso, hashlib.sha256(b"iso").hexdigest())
    cfg.allowed_running_vm_uuids = allowlist

    with pytest.raises(ValueError, match="UUID|allowlist"):
        harness.validate_identity(cfg)


def test_cli_repeatable_running_vm_uuid_options_reach_host_gate(tmp_path, harness, monkeypatch, capsys):
    lab = tmp_path / "vm-lab"
    release = lab / "releases" / "1.2.0"
    release.mkdir(parents=True)
    iso = release / "herizon.iso"
    iso.write_bytes(b"candidate")
    monkeypatch.setattr(harness, "LAB", lab)
    monkeypatch.setattr(harness, "DEFAULT_OWNED_ROOT", tmp_path / "owned-vms")
    monkeypatch.setattr(harness, "run_vbox", lambda *args: harness.VBoxResult(0, "", ""))
    seen = []

    def host_gate(*, allowed_running_vm_uuids):
        seen.append(allowed_running_vm_uuids)

    monkeypatch.setattr(harness, "require_host_idle", host_gate)
    first = "d9c70f75-6c13-4294-819f-08f4d974944e"
    second = "00000000-0000-0000-0000-000000000001"

    result = harness.main([
        "--iso", str(iso), "--sha256", hashlib.sha256(iso.read_bytes()).hexdigest(),
        "--preflight", "--allow-running-vm-uuid", first,
        "--allow-running-vm-uuid", second,
    ])

    assert result == 0
    assert seen == [(first, second)]
    assert json.loads(capsys.readouterr().out)["state"] == "READY"


def test_registered_name_or_preexisting_vm_directory_is_refused(harness, tmp_path):
    iso = tmp_path / "candidate.iso"
    iso.write_bytes(b"iso")
    cfg = config(harness, tmp_path, iso, hashlib.sha256(b"iso").hexdigest())

    def registered(*args):
        return harness.VBoxResult(0, f'"{cfg.vm_name}" {{existing-guid}}\n', "")

    with pytest.raises(FileExistsError, match="already exists"):
        harness.require_vm_name_unused(cfg, registered)

    cfg.vm_name = "herizon-install-bios-20261005-123457"
    cfg.vm_dir = cfg.owned_root / cfg.vm_name
    cfg.vm_dir.mkdir(parents=True)
    with pytest.raises(FileExistsError, match="VM directory already exists"):
        harness.require_vm_name_unused(cfg, lambda *args: harness.VBoxResult(0, "", ""))


def test_physical_host_disk_paths_are_never_valid_new_vdi_targets(tmp_path, harness):
    cfg = config(harness, tmp_path, tmp_path / "unused.iso", "0" * 64)
    disk = cfg.vm_dir / f"{cfg.vm_name}.vdi"

    for supplied in (r"\\.\PhysicalDrive0", "/dev/sda", "/dev/nvme0n1"):
        with pytest.raises(ValueError, match="physical host disk"):
            harness.validate_disk_target(supplied, cfg)

    harness.validate_disk_target(disk, cfg)


def test_existing_vdi_is_refused_without_overwriting_or_attaching_it(tmp_path, harness):
    iso = tmp_path / "candidate.iso"
    iso.write_bytes(b"iso")
    cfg = config(harness, tmp_path, iso, hashlib.sha256(b"iso").hexdigest())
    cfg.vm_dir.mkdir(parents=True)
    disk = cfg.vm_dir / f"{cfg.vm_name}.vdi"
    disk.write_bytes(b"pre-existing disk sentinel")
    calls = []

    with pytest.raises(FileExistsError, match="refusing existing disk"):
        harness.create_blank_disk(cfg, lambda *args: calls.append(args))

    assert disk.read_bytes() == b"pre-existing disk sentinel"
    assert calls == []


def test_cancellation_creates_no_vm_or_disk_and_runs_no_mutating_command(tmp_path, harness):
    iso = tmp_path / "candidate.iso"
    iso.write_bytes(b"candidate")
    expected = hashlib.sha256(iso.read_bytes()).hexdigest()
    cfg = config(harness, tmp_path, iso, expected)
    calls = []

    def runner(*args):
        calls.append(args)
        if args == ("list", "runningvms"):
            return harness.VBoxResult(0, "", "")
        if args == ("list", "vms"):
            return harness.VBoxResult(0, "", "")
        raise AssertionError(f"unexpected VirtualBox call: {args}")

    outcome = harness.prepare_and_start(cfg, confirm=lambda: False, runner=runner)

    assert outcome["state"] == "CANCELLED"
    assert not cfg.vm_dir.exists()
    assert not (cfg.vm_dir / f"{cfg.vm_name}.vdi").exists()
    assert not cfg.evidence_dir.exists()
    assert calls == [("list", "runningvms"), ("list", "vms")]


def test_blank_disk_is_created_as_dynamic_vdi_and_attachment_receipt_is_exact(tmp_path, harness):
    iso = tmp_path / "candidate.iso"
    iso.write_bytes(b"candidate")
    cfg = config(harness, tmp_path, iso, hashlib.sha256(iso.read_bytes()).hexdigest(), firmware="efi")
    calls = []

    def runner(*args):
        calls.append(args)
        if args == ("list", "runningvms") or args == ("list", "vms"):
            return harness.VBoxResult(0, "", "")
        if args[:2] == ("showvminfo", cfg.vm_name):
            return harness.VBoxResult(0, 'VMState="poweroff"\n', "")
        if args[0] == "createmedium":
            Path(args[args.index("--filename") + 1]).write_bytes(b"new vdi fixture")
        return harness.VBoxResult(0, "", "")

    result = harness.prepare_and_start(cfg, confirm=lambda: True, runner=with_owned_readbacks(harness, cfg, runner))

    assert result["state"] == "STARTED"
    disk = cfg.vm_dir / f"{cfg.vm_name}.vdi"
    vm_config = next(call for call in calls if call[0] == "modifyvm")
    assert vm_config[vm_config.index("--memory") + 1] == "8192"
    assert vm_config[vm_config.index("--firmware") + 1] == "efi"
    assert any("--vram" in call and call[call.index("--vram") + 1] == "128" for call in calls)
    assert any("--cpus" in call and call[call.index("--cpus") + 1] == "4" for call in calls)
    assert any("--nic1" in call and call[call.index("--nic1") + 1] == "nat" for call in calls)
    assert any(call[0] == "createmedium" and "--format" in call and call[call.index("--format") + 1] == "VDI" for call in calls)
    disk_attach = next(call for call in calls if call[0] == "storageattach" and call[call.index("--type") + 1] == "hdd")
    assert disk_attach[disk_attach.index("--medium") + 1] == str(disk)
    assert result["installation_state"] == "NOT_CHECKED"
    assert result["attachments"] == [
        {"kind": "dvd", "path": str(iso)},
        {"kind": "new_blank_vdi", "path": str(disk)},
    ]
    assert result["receipt"]["action"] == "start_vm_gui"
    assert result["receipt"]["installation_state"] == "NOT_CHECKED"


def test_prepare_start_with_allowed_net_vm_mutates_only_new_owned_herizon_vm_and_vdi(tmp_path, harness):
    iso = tmp_path / "candidate.iso"
    iso.write_bytes(b"candidate")
    allowed = "d9c70f75-6c13-4294-819f-08f4d974944e"
    cfg = config(harness, tmp_path, iso, hashlib.sha256(iso.read_bytes()).hexdigest())
    cfg.allowed_running_vm_uuids = (allowed,)
    calls = []

    def runner(*args):
        calls.append(args)
        if args == ("list", "runningvms"):
            return harness.VBoxResult(0, f'"NET225-Isolated" {{{allowed}}}\n', "")
        if args == ("list", "vms"):
            return harness.VBoxResult(0, "", "")
        if args[0] == "createmedium":
            Path(args[args.index("--filename") + 1]).write_bytes(b"new vdi fixture")
        return harness.VBoxResult(0, "", "")

    result = harness.prepare_and_start(cfg, confirm=lambda: True, runner=with_owned_readbacks(harness, cfg, runner))

    assert result["state"] == "STARTED"
    assert cfg.disk_path.is_file()
    assert not any(call[0] in {"controlvm", "modifyvm"} and "NET225-Isolated" in call for call in calls)
    mutating = [call for call in calls if call[0] in {"createvm", "modifyvm", "storagectl", "storageattach", "createmedium", "startvm"}]
    assert mutating
    for call in mutating:
        if call[0] == "createvm":
            assert call[call.index("--name") + 1] == cfg.vm_name
            assert Path(call[call.index("--basefolder") + 1]).resolve() == cfg.owned_root.resolve()
        elif call[0] == "createmedium":
            assert Path(call[call.index("--filename") + 1]).resolve() == cfg.disk_path.resolve()
        else:
            assert call[1] == cfg.vm_name


def test_reboot_refuses_live_iso_even_for_our_running_vm(tmp_path, harness):
    iso = tmp_path / "candidate.iso"
    iso.write_bytes(b"candidate")
    cfg = config(harness, tmp_path, iso, hashlib.sha256(iso.read_bytes()).hexdigest())
    medium = (f'VMState="running"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
              f'"SATA-0-0"="{iso}"\n"SATA-1-0"="{cfg.disk_path}"\n')
    calls = []

    def runner(*args):
        calls.append(args)
        return harness.VBoxResult(0, medium, "")

    with pytest.raises(RuntimeError, match="live ISO remains attached"):
        harness.reboot(cfg, with_owned_readbacks(harness, cfg, runner))
    assert calls == [
        ("showvminfo", cfg.vm_name, "--machinereadable"),
        ("showmediuminfo", "disk", str(cfg.disk_path.resolve())),
    ]


@pytest.mark.skipif(sys.platform != 'win32', reason='VirtualBox Windows escaped path regression')
def test_real_windows_vbox_escaped_paths_match_owned_media(tmp_path, harness):
    iso = tmp_path / 'candidate.iso'
    cfg = config(harness, tmp_path, iso, '0' * 64)
    def escaped(path):
        return str(path.resolve()).replace('\\', '\\\\')
    machine = (f'VMState="poweroff"\nCfgFile="{escaped(cfg.vm_dir / (cfg.vm_name + ".vbox"))}"\n'
               f'"SATA-0-0"="{escaped(iso)}"\n"SATA-1-0"="{escaped(cfg.disk_path)}"\n')
    state, media = harness._owned_config_state(
        cfg, with_owned_readbacks(harness, cfg, lambda *args: harness.VBoxResult(0, machine, '')))
    assert state == 'poweroff'
    assert str(iso.resolve()) in media
    assert str(cfg.disk_path.resolve()) in media


def test_machine_readable_parser_preserves_actual_vbox_videomode_rendering(harness):
    # Captured from VBoxManage 7.2.20 showvminfo --machinereadable:
    # root-bios-running-showvminfo-083.txt, VideoMode="1280,800,32"@0,0 1
    raw = 'UUID="9f257bfb-dd26-4ff5-af9e-7b1fab7aed63"\nVideoMode="1280,800,32"@0,0 1\n'
    values = harness._machine_readable_values(raw)
    assert values == {
        'UUID': '9f257bfb-dd26-4ff5-af9e-7b1fab7aed63',
        'VideoMode': '"1280,800,32"@0,0 1',
    }


@pytest.mark.parametrize('raw', [
    'VideoMode="1280,800,32"@bad 1\n',
    'UUID="not-json\n',
])
def test_machine_readable_parser_still_rejects_malformed_quoted_values(harness, raw):
    with pytest.raises(RuntimeError, match='invalid VirtualBox machine-readable'):
        harness._machine_readable_values(raw)


def test_screenshot_or_reboot_cannot_control_a_same_named_vm_outside_owned_path(tmp_path, harness):
    iso = tmp_path / "candidate.iso"
    iso.write_bytes(b"candidate")
    cfg = config(harness, tmp_path, iso, hashlib.sha256(iso.read_bytes()).hexdigest())
    machine = f'VMState="running"\nCfgFile="{tmp_path / "unowned" / (cfg.vm_name + ".vbox")}"\n'

    with pytest.raises(RuntimeError, match="exact owned path"):
        harness.reboot(cfg, with_owned_readbacks(
            harness, cfg, lambda *args: harness.VBoxResult(0, machine, "")))


@pytest.mark.parametrize('extra', ['"SATA-2-0"="E:/unrelated.vdi"', 'storagecontrollername1="IDE"\n"IDE-0-0"="E:/physical-disk-wrapper.vmdk"'])
def test_attachment_drift_refuses_all_later_actions(tmp_path, harness, extra):
    iso = tmp_path / 'candidate.iso'
    cfg = config(harness, tmp_path, iso, '0' * 64)
    machine = (f'VMState="running"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
               f'storagecontrollername0="SATA"\n"SATA-0-0"="none"\n"SATA-1-0"="{cfg.disk_path}"\n{extra}\n')
    calls = []
    def run(*args):
        calls.append(args)
        return harness.VBoxResult(0, machine, '')
    with pytest.raises(RuntimeError, match='unowned storage'):
        harness.reboot(cfg, with_owned_readbacks(harness, cfg, run))
    assert calls == [('showvminfo', cfg.vm_name, '--machinereadable')]


def test_host_becomes_busy_after_confirmation_refuses_before_creating_vm(tmp_path, harness):
    iso = tmp_path / 'candidate.iso'
    iso.write_bytes(b'candidate')
    cfg = config(harness, tmp_path, iso, hashlib.sha256(iso.read_bytes()).hexdigest())
    calls = []
    confirmed = False
    def confirm():
        nonlocal confirmed
        confirmed = True
        return True
    def run(*args):
        calls.append(args)
        if args == ('list', 'runningvms'):
            return harness.VBoxResult(0, '"NET225-Isolated" {00000000-0000-0000-0000-000000000003}' if confirmed else '', '')
        return harness.VBoxResult(0, '', '')
    with pytest.raises(RuntimeError, match='unrelated'):
        harness.prepare_and_start(cfg, confirm, run)
    assert not any(call[0] == 'createvm' for call in calls)
    assert not cfg.vm_dir.exists()


def test_later_disk_boot_rechecks_host_exclusion(tmp_path, harness):
    cfg = config(harness, tmp_path, tmp_path / 'candidate.iso', '0' * 64)
    machine = (f'VMState="poweroff"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
               f'"SATA-0-0"="none"\n"SATA-1-0"="{cfg.disk_path}"\n')
    calls = []
    def run(*args):
        calls.append(args)
        return harness.VBoxResult(0, '"NET225-Isolated" {00000000-0000-0000-0000-000000000003}' if args == ('list', 'runningvms') else machine, '')
    with pytest.raises(RuntimeError, match='unrelated'):
        harness.boot_disk(cfg, with_owned_readbacks(harness, cfg, run))
    assert not any(call[0] == 'startvm' for call in calls)


def test_later_disk_boot_tolerates_only_the_explicitly_allowed_vm_uuid(tmp_path, harness):
    allowed = "d9c70f75-6c13-4294-819f-08f4d974944e"
    cfg = config(harness, tmp_path, tmp_path / 'candidate.iso', '0' * 64)
    cfg.allowed_running_vm_uuids = (allowed,)
    machine = (f'VMState="poweroff"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
               f'"SATA-0-0"="none"\n"SATA-1-0"="{cfg.disk_path}"\n')
    calls = []

    def run(*args):
        calls.append(args)
        if args == ('list', 'runningvms'):
            return harness.VBoxResult(0, f'"NET225-Isolated" {{{allowed}}}\n', '')
        if args[0] == 'showvminfo':
            return harness.VBoxResult(0, machine, '')
        return harness.VBoxResult(0, '', '')

    outcome = harness.boot_disk(cfg, with_owned_readbacks(harness, cfg, run))

    assert outcome['state'] == 'STARTED'
    assert ('startvm', cfg.vm_name, '--type', 'gui') in calls
    assert not any(call[0] in {'controlvm', 'modifyvm'} and 'NET225-Isolated' in call for call in calls)


def test_changed_iso_cannot_be_detached_as_the_verified_candidate(tmp_path, harness):
    iso = tmp_path / 'candidate.iso'
    iso.write_bytes(b'changed')
    cfg = config(harness, tmp_path, iso, hashlib.sha256(b'approved').hexdigest())
    machine = (f'VMState="poweroff"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
               f'"SATA-0-0"="{iso}"\n"SATA-1-0"="{cfg.disk_path}"\n')
    calls = []
    def run(*args):
        calls.append(args)
        return harness.VBoxResult(0, machine, '')
    with pytest.raises(ValueError, match='ISO SHA-256 mismatch'):
        harness.detach_iso(cfg, with_owned_readbacks(harness, cfg, run))
    assert not any(call[0] == 'storageattach' for call in calls)


def test_reboot_observes_graceful_poweroff_and_restart_without_hard_reset(tmp_path, harness):
    cfg = config(harness, tmp_path, tmp_path / 'candidate.iso', '0' * 64)
    state = 'running'
    calls = []
    def run(*args):
        nonlocal state
        calls.append(args)
        if args[0] == 'showvminfo':
            machine = (f'VMState="{state}"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
                       f'"SATA-0-0"="none"\n"SATA-1-0"="{cfg.disk_path}"\n')
            return harness.VBoxResult(0, machine, '')
        if args == ('controlvm', cfg.vm_name, 'acpipowerbutton'):
            state = 'poweroff'
        elif args[0] == 'startvm':
            state = 'running'
        return harness.VBoxResult(0, '', '')
    outcome = harness.reboot(cfg, with_owned_readbacks(harness, cfg, run))
    assert ('controlvm', cfg.vm_name, 'reset') not in calls
    assert ('controlvm', cfg.vm_name, 'acpipowerbutton') in calls
    assert outcome['poweroff_observed'] and outcome['restart_observed']
    assert outcome['installation_state'] == 'NOT_CHECKED'


def test_reboot_retries_only_the_transient_vbox_session_unlock_error(tmp_path, harness, monkeypatch):
    cfg = config(harness, tmp_path, tmp_path / 'candidate.iso', '0' * 64)
    state = 'running'
    start_attempts = 0
    calls = []
    lock_error = ("The machine is already locked by a session (or being locked or unlocked) "
                  "(VBOX_E_INVALID_OBJECT_STATE)")

    def run(*args):
        nonlocal state, start_attempts
        calls.append(args)
        if args[0] == 'showvminfo':
            machine = (f'VMState="{state}"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
                       f'"SATA-0-0"="none"\n"SATA-1-0"="{cfg.disk_path}"\n')
            return harness.VBoxResult(0, machine, '')
        if args == ('controlvm', cfg.vm_name, 'acpipowerbutton'):
            state = 'poweroff'
            return harness.VBoxResult(0, '', '')
        if args[0] == 'startvm':
            start_attempts += 1
            if start_attempts == 1:
                return harness.VBoxResult(1, '', lock_error)
            state = 'running'
            return harness.VBoxResult(0, '', '')
        return harness.VBoxResult(0, '', '')

    monkeypatch.setattr(harness.time, 'sleep', lambda _seconds: None)
    outcome = harness.reboot(cfg, with_owned_readbacks(harness, cfg, run))

    starts = [action for action in outcome['actions'] if action['action'] == 'boot_disk_without_iso']
    assert start_attempts == 2
    assert [action['command_state'] for action in starts] == ['FAIL', 'PASS']
    assert lock_error in starts[0]['stderr']
    assert outcome['restart_observed'] is True
    assert ('controlvm', cfg.vm_name, 'reset') not in calls


def test_reboot_does_not_retry_unrelated_start_failure(tmp_path, harness, monkeypatch):
    cfg = config(harness, tmp_path, tmp_path / 'candidate.iso', '0' * 64)
    state = 'running'
    start_attempts = 0

    def run(*args):
        nonlocal state, start_attempts
        if args[0] == 'showvminfo':
            machine = (f'VMState="{state}"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
                       f'"SATA-0-0"="none"\n"SATA-1-0"="{cfg.disk_path}"\n')
            return harness.VBoxResult(0, machine, '')
        if args == ('controlvm', cfg.vm_name, 'acpipowerbutton'):
            state = 'poweroff'
        elif args[0] == 'startvm':
            start_attempts += 1
            return harness.VBoxResult(1, '', 'VBOX_E_INVALID_OBJECT_STATE: invalid configuration')
        return harness.VBoxResult(0, '', '')

    monkeypatch.setattr(harness.time, 'sleep', lambda _seconds: pytest.fail('unrelated start errors must not retry'))
    with pytest.raises(RuntimeError, match='invalid configuration'):
        harness.reboot(cfg, with_owned_readbacks(harness, cfg, run))
    assert start_attempts == 1


def test_reboot_session_unlock_retries_stop_within_30_seconds(tmp_path, harness, monkeypatch):
    cfg = config(harness, tmp_path, tmp_path / 'candidate.iso', '0' * 64)
    state = 'running'
    now = 100.0
    sleeps = []
    start_attempts = 0
    lock_error = ("The machine is already locked by a session (or being locked or unlocked) "
                  "(VBOX_E_INVALID_OBJECT_STATE)")

    def monotonic():
        return now

    def sleep(seconds):
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    def run(*args):
        nonlocal state, start_attempts
        if args[0] == 'showvminfo':
            machine = (f'VMState="{state}"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
                       f'"SATA-0-0"="none"\n"SATA-1-0"="{cfg.disk_path}"\n')
            return harness.VBoxResult(0, machine, '')
        if args == ('controlvm', cfg.vm_name, 'acpipowerbutton'):
            state = 'poweroff'
            return harness.VBoxResult(0, '', '')
        if args[0] == 'startvm':
            start_attempts += 1
            return harness.VBoxResult(1, '', lock_error)
        return harness.VBoxResult(0, '', '')

    monkeypatch.setattr(harness.time, 'monotonic', monotonic)
    monkeypatch.setattr(harness.time, 'sleep', sleep)
    with pytest.raises(RuntimeError, match='VBOX_E_INVALID_OBJECT_STATE'):
        harness.reboot(cfg, with_owned_readbacks(harness, cfg, run))

    assert sum(sleeps) == 30.0
    assert all(0 < delay <= 1.0 for delay in sleeps)
    assert start_attempts == 30
    actions = [json.loads(line) for line in (cfg.evidence_dir / 'actions.jsonl').read_text().splitlines()]
    starts = [action for action in actions if action['action'] == 'boot_disk_without_iso']
    assert len(starts) == 30
    assert all(action['command_state'] == 'FAIL' for action in starts)


def test_optional_data_disk_size_is_bounded_to_one_through_eight_gib(tmp_path, harness):
    cfg = config(harness, tmp_path, tmp_path / 'candidate.iso', '0' * 64)
    for size in (1, 8):
        cfg.data_disk_gib = size
        harness.validate_identity(cfg)
    for size in (0, 9, -1, True, 1.5):
        cfg.data_disk_gib = size
        with pytest.raises(ValueError, match='data disk.*1.*8'):
            harness.validate_identity(cfg)


def test_data_vdi_creation_uses_only_exact_owned_path_and_configured_size(tmp_path, harness):
    iso = tmp_path / 'candidate.iso'
    iso.write_bytes(b'candidate')
    cfg = config(harness, tmp_path, iso, hashlib.sha256(iso.read_bytes()).hexdigest())
    cfg.data_disk_gib = 3
    calls = []

    def runner(*args):
        calls.append(args)
        if args == ('list', 'runningvms'):
            return harness.VBoxResult(0, '', '')
        if args[0] == 'createmedium':
            Path(args[args.index('--filename') + 1]).write_bytes(b'new data vdi')
        return harness.VBoxResult(0, '', '')

    path = harness.create_blank_disk(cfg, runner, data=True)

    assert path == cfg.data_disk_path
    assert path.parent == cfg.vm_dir
    create = next(call for call in calls if call[0] == 'createmedium')
    assert create[create.index('--filename') + 1] == str(cfg.data_disk_path)
    assert create[create.index('--size') + 1] == str(3 * 1024)
    assert not cfg.disk_path.exists()


def test_owned_snapshot_binds_vm_and_each_vdi_uuid_path_and_virtual_size(tmp_path, harness):
    iso = tmp_path / 'candidate.iso'
    cfg = config(harness, tmp_path, iso, '0' * 64)
    cfg.data_disk_gib = 2
    cfg.vm_dir.mkdir(parents=True)
    vm_uuid = '00000000-0000-0000-0000-000000000041'
    system_uuid = '00000000-0000-0000-0000-000000000042'
    data_uuid = '00000000-0000-0000-0000-000000000043'
    machine = (
        f'VMState="poweroff"\nUUID="{vm_uuid}"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
        'storagecontrollername0="SATA"\n'
        f'"SATA-0-0"="{iso}"\n"SATA-1-0"="{cfg.disk_path}"\n"SATA-2-0"="{cfg.data_disk_path}"\n'
    )
    outputs = {
        str(cfg.disk_path): f'UUID: {system_uuid}\nLocation: {cfg.disk_path}\nStorage format: VDI\nCapacity: 81920 MBytes\n',
        str(cfg.data_disk_path): f'UUID: {data_uuid}\nLocation: {cfg.data_disk_path}\nStorage format: VDI\nCapacity: 2048 MBytes\n',
    }
    calls = []

    def runner(*args):
        calls.append(args)
        if args[0] == 'showvminfo':
            return harness.VBoxResult(0, machine, '')
        if args[0] == 'showmediuminfo':
            return harness.VBoxResult(0, outputs[args[2]], '')
        raise AssertionError(args)

    recorder = harness.ActionRecorder(cfg)
    snapshot = harness._owned_config_snapshot(cfg, runner, recorder)

    assert snapshot['vm_uuid'] == vm_uuid
    assert {row['kind']: (row['uuid'], row['path'], row['virtual_size_bytes']) for row in snapshot['media']} == {
        'system_vdi': (system_uuid, str(cfg.disk_path.resolve()), 80 * 1024**3),
        'data_vdi': (data_uuid, str(cfg.data_disk_path.resolve()), 2 * 1024**3),
    }
    assert len(snapshot['raw_output_bindings']) == 3
    assert all(row['sha256'] and row['bytes'] > 0 for row in snapshot['raw_output_bindings'])
    assert all(Path(row['path']).read_bytes() == result for row, result in zip(
        snapshot['raw_output_bindings'], [machine.encode(), outputs[str(cfg.disk_path)].encode(),
                                           outputs[str(cfg.data_disk_path)].encode()]))
    assert len(calls) == 3


def test_owned_snapshot_accepts_vbox_7_2_20_slot_metadata_without_relaxing_attachment_checks(tmp_path, harness):
    iso = tmp_path / 'candidate.iso'
    cfg = config(harness, tmp_path, iso, '0' * 64)
    cfg.data_disk_gib = 2
    cfg.vm_dir.mkdir(parents=True)
    vm_uuid = '00000000-0000-0000-0000-000000000081'
    iso_uuid = '00000000-0000-0000-0000-000000000082'
    system_uuid = '00000000-0000-0000-0000-000000000083'
    data_uuid = '00000000-0000-0000-0000-000000000084'
    # VBoxManage 7.2.20 emits these per-slot metadata keys alongside the
    # actual SATA-n-d attachment fields. Keep the spelling/value shapes from
    # the captured showvminfo snapshot; older harness regex mistook them for
    # foreign storage slots such as SATA-ImageUUID-0-0.
    slot_metadata = ''
    for slot, image_uuid in ((0, iso_uuid), (1, system_uuid), (2, data_uuid)):
        slot_metadata += (
            f'"SATA-ImageUUID-{slot}-0"="{image_uuid}"\n'
            f'"SATA-tempeject-{slot}-0"="off"\n'
            f'"SATA-IsEjected-{slot}-0"="off"\n'
            f'"SATA-hot-pluggable-{slot}-0"="off"\n'
            f'"SATA-nonrotational-{slot}-0"="off"\n'
            f'"SATA-discard-{slot}-0"="off"\n'
        )
    machine = (
        f'VMState="poweroff"\nUUID="{vm_uuid}"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
        'storagecontrollername0="SATA"\n'
        f'"SATA-0-0"="{iso}"\n"SATA-1-0"="{cfg.disk_path}"\n'
        f'"SATA-2-0"="{cfg.data_disk_path}"\n{slot_metadata}'
    )
    medium_output = {
        str(cfg.disk_path.resolve()): f'UUID: {system_uuid}\nLocation: {cfg.disk_path.resolve()}\nStorage format: VDI\nCapacity: 81920 MBytes\n',
        str(cfg.data_disk_path.resolve()): f'UUID: {data_uuid}\nLocation: {cfg.data_disk_path.resolve()}\nStorage format: VDI\nCapacity: 2048 MBytes\n',
    }

    def runner(*args):
        if args[0] == 'showvminfo':
            return harness.VBoxResult(0, machine, '')
        if args[0] == 'showmediuminfo':
            return harness.VBoxResult(0, medium_output[args[2]], '')
        raise AssertionError(args)

    snapshot = harness._owned_config_snapshot(cfg, runner)

    assert snapshot['vm_uuid'] == vm_uuid
    assert snapshot['attachments'] == {
        'SATA-0-0': str(iso.resolve()),
        'SATA-1-0': str(cfg.disk_path.resolve()),
        'SATA-2-0': str(cfg.data_disk_path.resolve()),
    }
    assert {row['kind']: row['uuid'] for row in snapshot['media']} == {
        'system_vdi': system_uuid,
        'data_vdi': data_uuid,
    }
    machine = machine.replace(
        f'"SATA-ImageUUID-1-0"="{system_uuid}"',
        '"SATA-ImageUUID-1-0"="00000000-0000-0000-0000-000000000099"',
    )
    with pytest.raises(RuntimeError, match='slot image UUID'):
        harness._owned_config_snapshot(cfg, runner)


@pytest.mark.parametrize('bad_metadata', [
    '"SATA-ImageUUID-0-0"="not-a-uuid"\n',
    '"SATA-IsEjected-0-0"="maybe"\n',
    '"SATA-ImageUUID-3-0"="00000000-0000-0000-0000-000000000085"\n',
    '"SATA-unrecognized-0-0"="off"\n',
    '"SATA-unrecognized-0-0"="none"\n',
])
def test_owned_snapshot_refuses_invalid_or_unknown_vbox_slot_metadata(tmp_path, harness, bad_metadata):
    iso = tmp_path / 'candidate.iso'
    cfg = config(harness, tmp_path, iso, '0' * 64)
    cfg.data_disk_gib = 2
    cfg.vm_dir.mkdir(parents=True)
    machine = (
        f'VMState="poweroff"\nUUID="00000000-0000-0000-0000-000000000086"\n'
        f'CfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
        'storagecontrollername0="SATA"\n'
        f'"SATA-0-0"="{iso}"\n"SATA-1-0"="{cfg.disk_path}"\n'
        f'"SATA-2-0"="{cfg.data_disk_path}"\n{bad_metadata}'
    )

    def runner(*args):
        return harness.VBoxResult(0, machine, '')

    with pytest.raises(RuntimeError, match='metadata|storage attachments|image UUID'):
        harness._owned_config_snapshot(cfg, runner)


def test_start_optional_data_disk_attaches_only_new_owned_vdi_on_sata_port_two(tmp_path, harness):
    iso = tmp_path / 'candidate.iso'
    iso.write_bytes(b'candidate')
    cfg = config(harness, tmp_path, iso, hashlib.sha256(iso.read_bytes()).hexdigest())
    cfg.data_disk_gib = 4
    calls = []

    def runner(*args):
        calls.append(args)
        if args == ('list', 'runningvms') or args == ('list', 'vms'):
            return harness.VBoxResult(0, '', '')
        if args[0] == 'createmedium':
            Path(args[args.index('--filename') + 1]).write_bytes(b'new VDI fixture')
        return harness.VBoxResult(0, '', '')

    outcome = harness.prepare_and_start(
        cfg, confirm=lambda: True, runner=with_owned_readbacks(harness, cfg, runner))

    storage = next(call for call in calls if call[0] == 'storagectl')
    assert storage[storage.index('--portcount') + 1] == '3'
    data_create = next(call for call in calls if call[0] == 'createmedium'
                       and Path(call[call.index('--filename') + 1]) == cfg.data_disk_path)
    assert data_create[data_create.index('--size') + 1] == str(4 * 1024)
    data_attach = next(call for call in calls if call[0] == 'storageattach'
                       and call[call.index('--type') + 1] == 'hdd'
                       and call[call.index('--port') + 1] == '2')
    assert data_attach[data_attach.index('--medium') + 1] == str(cfg.data_disk_path)
    assert outcome['attachments'][-1] == {
        'kind': 'new_data_vdi', 'path': str(cfg.data_disk_path), 'disk_gib': 4,
    }
    assert outcome['receipt']['media'][1]['kind'] == 'data_vdi'
    assert outcome['receipt']['vm_uuid']


def test_owned_snapshot_fails_closed_without_vm_uuid(tmp_path, harness):
    cfg = config(harness, tmp_path, tmp_path / 'candidate.iso', '0' * 64)
    cfg.vm_dir.mkdir(parents=True)
    machine = (f'VMState="poweroff"\nCfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
               f'"SATA-1-0"="{cfg.disk_path}"\n')

    with pytest.raises(RuntimeError, match='VM UUID is missing'):
        harness._owned_config_snapshot(cfg, lambda *args: harness.VBoxResult(0, machine, ''))


@pytest.mark.parametrize('attachment_mutation', [
    'missing_data', 'foreign_extra', 'duplicate_alias', 'wrong_data_path',
])
def test_owned_snapshot_refuses_missing_foreign_or_aliased_data_attachments(tmp_path, harness, attachment_mutation):
    iso = tmp_path / 'candidate.iso'
    cfg = config(harness, tmp_path, iso, '0' * 64)
    cfg.data_disk_gib = 1
    cfg.vm_dir.mkdir(parents=True)
    data_path = cfg.data_disk_path
    if attachment_mutation == 'missing_data':
        slot2 = '"SATA-2-0"="none"\n'
    elif attachment_mutation == 'wrong_data_path':
        slot2 = '"SATA-2-0"="E:/foreign.vdi"\n'
    else:
        slot2 = f'"SATA-2-0"="{data_path}"\n'
    extra = f'"SATA-3-0"="{data_path}"\n' if attachment_mutation in {'foreign_extra', 'duplicate_alias'} else ''
    machine = (
        f'VMState="poweroff"\nUUID="00000000-0000-0000-0000-000000000051"\n'
        f'CfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
        'storagecontrollername0="SATA"\n'
        f'"SATA-0-0"="{iso}"\n"SATA-1-0"="{cfg.disk_path}"\n{slot2}{extra}'
    )

    def runner(*args):
        if args[0] == 'showvminfo':
            return harness.VBoxResult(0, machine, '')
        path = args[2]
        return harness.VBoxResult(0, f'UUID: 00000000-0000-0000-0000-000000000052\nLocation: {path}\nStorage format: VDI\nCapacity: 81920 MBytes\n', '')

    with pytest.raises(RuntimeError, match='storage|attachment|medium'):
        harness._owned_config_snapshot(cfg, runner)


def test_screenshot_action_binds_hash_and_bytes_after_output_exists(tmp_path, harness):
    iso = tmp_path / 'candidate.iso'
    cfg = config(harness, tmp_path, iso, '0' * 64)
    cfg.vm_dir.mkdir(parents=True)
    image_bytes = b'PNG screenshot fixture bytes'
    machine = (
        f'VMState="running"\nUUID="00000000-0000-0000-0000-000000000061"\n'
        f'CfgFile="{cfg.vm_dir / (cfg.vm_name + ".vbox")}"\n'
        'storagecontrollername0="SATA"\n"SATA-0-0"="none"\n'
        f'"SATA-1-0"="{cfg.disk_path}"\n'
    )

    def runner(*args):
        if args[0] == 'showvminfo':
            return harness.VBoxResult(0, machine, '')
        if args[0] == 'showmediuminfo':
            path = args[2]
            return harness.VBoxResult(0, f'UUID: 00000000-0000-0000-0000-000000000062\nLocation: {path}\nStorage format: VDI\nCapacity: 81920 MBytes\n', '')
        if args[0] == 'controlvm' and args[2] == 'screenshotpng':
            Path(args[3]).write_bytes(image_bytes)
        return harness.VBoxResult(0, 'captured', '')

    result = harness.capture_screenshot(cfg, 'install', with_owned_readbacks(harness, cfg, runner))

    assert result['screenshot_sha256'] == hashlib.sha256(image_bytes).hexdigest()
    assert result['screenshot_bytes'] == len(image_bytes)
    assert result['action']['screenshot_sha256'] == hashlib.sha256(image_bytes).hexdigest()
    assert result['action']['screenshot_bytes'] == len(image_bytes)
    assert result['action']['vm_uuid'] == '00000000-0000-0000-0000-000000000061'
    assert result['action']['raw_output_sha256'] == hashlib.sha256(b'captured').hexdigest()
    actions = [json.loads(line) for line in (cfg.evidence_dir / 'actions.jsonl').read_text().splitlines()]
    screenshot_action = next(row for row in actions if row['action'] == 'capture_screenshot')
    assert Path(screenshot_action['screenshot']).read_bytes() == image_bytes
    assert screenshot_action['screenshot_sha256'] == hashlib.sha256(image_bytes).hexdigest()
    assert all(Path(ref['path']).is_file() for ref in screenshot_action['raw_output_bindings'])


def test_cli_threads_data_disk_size_to_start_and_later_actions(tmp_path, harness, monkeypatch, capsys):
    lab = tmp_path / 'vm-lab'
    release = lab / 'releases' / '1.2.0'
    release.mkdir(parents=True)
    iso = release / 'herizon.iso'
    iso.write_bytes(b'candidate')
    monkeypatch.setattr(harness, 'LAB', lab)
    monkeypatch.setattr(harness, 'DEFAULT_OWNED_ROOT', tmp_path / 'owned-vms')
    captured = []

    def action(config, *args, **kwargs):
        captured.append(config.data_disk_gib)
        return {'state': 'OBSERVED'}

    monkeypatch.setattr(harness, 'capture_screenshot', action)
    result = harness.main([
        '--iso', str(iso), '--sha256', hashlib.sha256(iso.read_bytes()).hexdigest(),
        '--name', 'herizon-install-bios-20261007-121212', '--data-disk-gib', '4', '--screenshot', 'after-install',
    ])

    assert result == 0
    assert captured == [4]
    assert json.loads(capsys.readouterr().out)['state'] == 'OBSERVED'



