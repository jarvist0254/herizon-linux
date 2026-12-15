from __future__ import annotations

import os
import errno
from dataclasses import replace
from pathlib import Path

import pytest

import li.assistance_integration as integration
from li.assistance_integration import IntegrationManager, IntegrationRefused


BASH_HOOK = (
    b"\n# Herizon local command assistance (user opted in)\n"
    b"[ ! -r /usr/share/herizon/shell/herizon-assist.bash ] || "
    b". /usr/share/herizon/shell/herizon-assist.bash\n"
)
GTK_IMPORT = b'@import url("file:///usr/share/herizon/gtk/herizon-focus.css");\n'
pytestmark = pytest.mark.skipif(os.name != "posix", reason="integration ownership and no-follow controls require POSIX")


@pytest.fixture
def setup_manager(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    vendor = tmp_path / "vendor"
    (vendor / "shell").mkdir(parents=True)
    (vendor / "gtk").mkdir()
    (vendor / "shell" / "herizon-assist.bash").write_bytes(b"# trusted Bash hook\n")
    (vendor / "gtk" / "herizon-focus.css").write_bytes(b"entry:focus { color: #fff; }\n")
    state = home / ".local" / "state" / "herizon" / "integration"
    manager = IntegrationManager(
        _home=home,
        _state_dir=state,
        _vendor_root=vendor,
        _vendor_validator=lambda _kind, _path: True,
    )
    return home, state, manager


def test_bash_preview_is_read_only_and_apply_preserves_existing_bytes(setup_manager):
    home, _state, manager = setup_manager
    original = b"# personal shell setup\nalias ll='ls -la'\n"
    bashrc = home / ".bashrc"
    bashrc.write_bytes(original)

    plan = manager.preview("bash")
    assert bashrc.read_bytes() == original
    assert plan.addition == BASH_HOOK
    assert plan.noop is False
    assert plan.proposed_bytes == original + BASH_HOOK

    result = manager.apply(plan)
    assert result.changed is True
    assert bashrc.read_bytes() == original + BASH_HOOK
    assert bashrc.read_bytes().startswith(original)
    status = {row.kind: row for row in manager.status()}
    assert status["bash"].installed is True
    assert status["bash"].restorable is True
    assert status["bash"].drift is False


def test_gtk_preview_prepends_valid_import_without_rewriting_user_stylesheet(setup_manager):
    home, _state, manager = setup_manager
    original = b"/* personal style */\nbutton { color: #abc; }\n"
    gtk_css = home / ".config" / "gtk-3.0" / "gtk.css"
    gtk_css.parent.mkdir(parents=True)
    gtk_css.write_bytes(original)

    plan = manager.preview("gtk")
    assert gtk_css.read_bytes() == original
    assert plan.addition == GTK_IMPORT
    assert plan.proposed_bytes == GTK_IMPORT + original

    manager.apply(plan)
    assert gtk_css.read_bytes() == GTK_IMPORT + original


def test_gtk_import_follows_valid_leading_charset_and_rejects_ambiguous_charset(setup_manager):
    home, _state, manager = setup_manager
    gtk_css = home / ".config" / "gtk-3.0" / "gtk.css"
    gtk_css.parent.mkdir(parents=True)
    charset = b'@charset "UTF-8";\n'
    original = charset + b"button { color: #abc; }\n"
    gtk_css.write_bytes(original)
    plan = manager.preview("gtk")
    assert plan.proposed_bytes == charset + GTK_IMPORT + original[len(charset):]

    gtk_css.write_bytes(b"button { color: #abc; }\n@charset \"UTF-8\";\n")
    with pytest.raises(IntegrationRefused):
        manager.preview("gtk")


def test_reapplying_existing_vendor_block_is_a_noop_without_backup(setup_manager):
    home, state, manager = setup_manager
    bashrc = home / ".bashrc"
    bashrc.write_bytes(BASH_HOOK + b"# user text\n")

    plan = manager.preview("bash")
    assert plan.noop is True
    result = manager.apply(plan)
    assert result.changed is False
    assert bashrc.read_bytes() == BASH_HOOK + b"# user text\n"
    assert not state.exists()


def test_apply_refuses_stale_preview_without_overwriting_concurrent_edit(setup_manager):
    home, _state, manager = setup_manager
    bashrc = home / ".bashrc"
    bashrc.write_bytes(b"original\n")
    plan = manager.preview("bash")
    concurrent = b"editor changed this after preview\n"
    bashrc.write_bytes(concurrent)

    with pytest.raises(IntegrationRefused):
        manager.apply(plan)
    assert bashrc.read_bytes() == concurrent


def test_apply_rejects_forged_preview_bytes(setup_manager):
    home, _state, manager = setup_manager
    bashrc = home / ".bashrc"
    original = b"user shell\n"
    bashrc.write_bytes(original)
    plan = manager.preview("bash")
    forged = replace(plan, proposed_bytes=b"source /tmp/model-supplied.sh\n")

    with pytest.raises(IntegrationRefused):
        manager.apply(forged)
    assert bashrc.read_bytes() == original


def test_preview_refuses_target_symlink_or_hardlink(setup_manager, tmp_path):
    home, _state, manager = setup_manager
    if os.name != "posix":
        pytest.skip("POSIX link-count controls require Linux")
    outside = tmp_path / "outside"
    outside.write_bytes(b"keep me\n")
    (home / ".bashrc").symlink_to(outside)
    with pytest.raises(IntegrationRefused):
        manager.preview("bash")
    (home / ".bashrc").unlink()

    bashrc = home / ".bashrc"
    bashrc.write_bytes(b"keep me\n")
    os.link(bashrc, tmp_path / "second-link")
    with pytest.raises(IntegrationRefused):
        manager.preview("bash")
    assert outside.read_bytes() == b"keep me\n"


def test_preview_rejects_an_unknown_kind_instead_of_accepting_a_path(setup_manager):
    _home, _state, manager = setup_manager
    with pytest.raises(IntegrationRefused):
        manager.preview("../../tmp/attacker")


def test_preview_refuses_symlinked_gtk_ancestor(setup_manager, tmp_path):
    home, _state, manager = setup_manager
    if os.name != "posix":
        pytest.skip("POSIX symlink ancestor control requires Linux")
    external = tmp_path / "external-config"
    external.mkdir()
    (home / ".config").symlink_to(external, target_is_directory=True)
    with pytest.raises(IntegrationRefused):
        manager.preview("gtk")


def test_preview_refuses_group_writable_target_and_unsafe_private_state(setup_manager):
    home, state, manager = setup_manager
    bashrc = home / ".bashrc"
    bashrc.write_bytes(b"user shell\n")
    if os.name == "posix":
        bashrc.chmod(0o664)
        with pytest.raises(IntegrationRefused):
            manager.preview("bash")
        bashrc.chmod(0o600)

        state.mkdir(parents=True)
        state.chmod(0o755)
        with pytest.raises(IntegrationRefused):
            manager.status()


def test_leaf_validator_refuses_metadata_owned_by_another_uid(setup_manager, tmp_path):
    _home, _state, manager = setup_manager
    sample = tmp_path / "owned-by-current-user"
    sample.write_bytes(b"x")
    info = sample.stat()
    foreign_info = os.stat_result((info.st_mode, info.st_ino, info.st_dev, info.st_nlink,
                                   os.getuid() + 1, info.st_gid, info.st_size,
                                   info.st_atime, info.st_mtime, info.st_ctime))
    with pytest.raises(IntegrationRefused):
        manager._validate_leaf_info(foreign_info, os.getuid())


def test_status_refuses_symlinked_private_recovery_directory(setup_manager):
    home, state, manager = setup_manager
    outside = home.parent / "outside-state"
    outside.mkdir()
    state.parent.mkdir(parents=True)
    state.symlink_to(outside, target_is_directory=True)
    with pytest.raises(IntegrationRefused):
        manager.status()


def test_existing_integration_can_be_enabled_and_restored_without_losing_new_file_semantics(setup_manager):
    home, _state, manager = setup_manager
    bashrc = home / ".bashrc"
    assert not bashrc.exists()
    manager.apply(manager.preview("bash"))
    assert bashrc.read_bytes() == BASH_HOOK
    manager.apply(manager.preview("bash", enable=False))
    assert not bashrc.exists()


def test_apply_refuses_vendor_that_fails_trust_validation(setup_manager):
    home, _state, _manager = setup_manager
    manager = IntegrationManager(
        _home=home,
        _state_dir=home / ".local" / "state" / "herizon" / "integration",
        _vendor_root=home.parent / "vendor",
        _vendor_validator=lambda _kind, _path: False,
    )
    with pytest.raises(IntegrationRefused):
        manager.preview("bash")
    assert not (home / ".bashrc").exists()


def test_restore_recovers_exact_preimage_and_removes_only_created_file(setup_manager):
    home, _state, manager = setup_manager
    original = b"# user bytes\r\nalias ll='ls -la'\r\n"
    bashrc = home / ".bashrc"
    bashrc.write_bytes(original)
    manager.apply(manager.preview("bash"))

    restore = manager.preview("bash", enable=False)
    assert restore.proposed_bytes == original
    manager.apply(restore)
    assert bashrc.read_bytes() == original
    assert {row.kind: row for row in manager.status()}["bash"].restorable is False

    created = manager.preview("gtk")
    gtk_css = home / ".config" / "gtk-3.0" / "gtk.css"
    assert not gtk_css.exists()
    manager.apply(created)
    manager.apply(manager.preview("gtk", enable=False))
    assert not gtk_css.exists()


def test_restore_refuses_user_drift_and_retains_original(setup_manager):
    home, _state, manager = setup_manager
    bashrc = home / ".bashrc"
    original = b"# original\n"
    bashrc.write_bytes(original)
    manager.apply(manager.preview("bash"))
    bashrc.write_bytes(b"user edit after opt-in\n")

    with pytest.raises(IntegrationRefused):
        manager.apply(manager.preview("bash", enable=False))
    assert bashrc.read_bytes() == b"user edit after opt-in\n"
    assert {row.kind: row for row in manager.status()}["bash"].drift is True


def test_interrupted_recovery_record_still_allows_exact_restore(setup_manager, monkeypatch):
    home, _state, manager = setup_manager
    original = b"# persistent user config\n"
    bashrc = home / ".bashrc"
    bashrc.write_bytes(original)
    write_state = manager._write_state

    def fail_after_file_write(kind, value):
        if value["phase"] == "applied":
            raise OSError("simulated interrupted applied-state write")
        write_state(kind, value)

    monkeypatch.setattr(manager, "_write_state", fail_after_file_write)
    with pytest.raises(OSError):
        manager.apply(manager.preview("bash"))
    assert bashrc.read_bytes() == original + BASH_HOOK
    status = {row.kind: row for row in manager.status()}["bash"]
    assert status.installed is True
    assert status.restorable is True
    assert status.drift is False

    monkeypatch.setattr(manager, "_write_state", write_state)
    manager.apply(manager.preview("bash", enable=False))
    assert bashrc.read_bytes() == original


def test_interrupted_before_new_file_write_is_retryable_without_false_drift(setup_manager, monkeypatch):
    home, _state, manager = setup_manager
    bashrc = home / ".bashrc"
    atomic_write = manager._atomic_target_write

    def interrupt_before_write(*_args, **_kwargs):
        raise OSError("simulated interruption before target replace")

    monkeypatch.setattr(manager, "_atomic_target_write", interrupt_before_write)
    with pytest.raises(OSError):
        manager.apply(manager.preview("bash"))
    assert not bashrc.exists()
    status = {row.kind: row for row in manager.status()}["bash"]
    assert status.installed is False
    assert status.restorable is False
    assert status.drift is False

    monkeypatch.setattr(manager, "_atomic_target_write", atomic_write)
    manager.apply(manager.preview("bash"))
    assert bashrc.read_bytes() == BASH_HOOK


def test_recovery_reservation_failure_leaves_user_config_untouched(setup_manager, monkeypatch):
    home, state, manager = setup_manager
    original = b"# must survive a failed recovery reservation\n"
    bashrc = home / ".bashrc"
    bashrc.write_bytes(original)

    def fail_reservation(_kind, _value):
        raise OSError("simulated private-state write failure")

    monkeypatch.setattr(manager, "_write_state", fail_reservation)
    with pytest.raises(OSError, match="private-state write failure"):
        manager.apply(manager.preview("bash"))
    assert bashrc.read_bytes() == original
    assert not (state / "bash.json").exists()


def test_existing_bash_seed_is_noop_when_it_sources_the_exact_vendor_hook(setup_manager):
    home, state, manager = setup_manager
    bashrc = home / ".bashrc"
    seed = (
        b"# The installed seed intentionally loads the fixed hook through profile.d.\n"
        b"[ ! -r /etc/profile.d/herizon-assist.sh ] || . /etc/profile.d/herizon-assist.sh\n"
    )
    bashrc.write_bytes(seed)

    plan = manager.preview("bash")
    assert plan.noop is True
    manager.apply(plan)
    assert bashrc.read_bytes() == seed
    assert not (state / "bash.json").exists()


def test_comment_only_bash_reference_is_not_treated_as_an_active_seed(setup_manager):
    home, _state, manager = setup_manager
    bashrc = home / ".bashrc"
    bashrc.write_bytes(b"# [ ! -r /etc/profile.d/herizon-assist.sh ] || . /etc/profile.d/herizon-assist.sh\n")
    with pytest.raises(IntegrationRefused, match="ambiguous Herizon hook"):
        manager.preview("bash")


def test_apply_exchange_preserves_edit_arriving_after_last_leaf_check(setup_manager, monkeypatch):
    home, _state, manager = setup_manager
    target = home / ".bashrc"
    original = b"# original bytes\n"
    concurrent = b"# concurrent editor bytes\n"
    target.write_bytes(original)
    plan = manager.preview("bash")
    real_read = manager._read_leaf
    reads = 0

    def race_after_final_check(parent_fd, leaf):
        nonlocal reads
        result = real_read(parent_fd, leaf)
        reads += 1
        if reads == 6:
            target.write_bytes(concurrent)
        return result

    monkeypatch.setattr(manager, "_read_leaf", race_after_final_check)
    try:
        manager.apply(plan)
        completed = True
    except IntegrationRefused:
        completed = False

    recovery = home / ".herizon-integration-recovery"
    preserved = [path.read_bytes() for path in recovery.iterdir() if path.is_file()] if recovery.exists() else []
    assert reads >= 6
    assert completed is False
    assert target.read_bytes() == concurrent or concurrent in preserved


def test_restore_exchange_preserves_edit_arriving_before_removal(setup_manager, monkeypatch):
    home, _state, manager = setup_manager
    manager.apply(manager.preview("bash"))
    target = home / ".bashrc"
    concurrent = b"# user edit before restore\n"
    plan = manager.preview("bash", enable=False)
    real_read = manager._read_leaf
    reads = 0

    def race_after_restore_check(parent_fd, leaf):
        nonlocal reads
        result = real_read(parent_fd, leaf)
        reads += 1
        if reads == 5:
            target.write_bytes(concurrent)
        return result

    monkeypatch.setattr(manager, "_read_leaf", race_after_restore_check)
    try:
        manager.apply(plan)
        completed = True
    except IntegrationRefused:
        completed = False

    recovery = home / ".herizon-integration-recovery"
    preserved = [path.read_bytes() for path in recovery.iterdir() if path.is_file()] if recovery.exists() else []
    assert reads == 5
    assert completed is False
    assert (target.exists() and target.read_bytes() == concurrent) or concurrent in preserved


def test_absent_create_uses_noreplace_when_user_creates_target_during_apply(setup_manager, monkeypatch):
    home, _state, manager = setup_manager
    target = home / ".bashrc"
    concurrent = b"# created by editor during apply\n"
    plan = manager.preview("bash")
    real_renameat2 = getattr(integration, "_renameat2", None)
    assert real_renameat2 is not None
    injected = False

    def create_collision(old_dir_fd, old_name, new_dir_fd, new_name, flags):
        nonlocal injected
        if (not injected and flags == integration._RENAME_NOREPLACE
                and os.fsdecode(new_name) == ".bashrc"):
            target.write_bytes(concurrent)
            injected = True
        return real_renameat2(old_dir_fd, old_name, new_dir_fd, new_name, flags)

    monkeypatch.setattr(integration, "_renameat2", create_collision)
    with pytest.raises(IntegrationRefused):
        manager.apply(plan)
    assert injected is True
    assert target.read_bytes() == concurrent


def test_unsupported_renameat2_refuses_before_config_write(setup_manager, monkeypatch):
    home, _state, manager = setup_manager
    target = home / ".bashrc"
    original = b"# untouched\n"
    target.write_bytes(original)
    plan = manager.preview("bash")

    def unsupported(*_args, **_kwargs):
        raise OSError(errno.ENOSYS, "renameat2 unavailable")

    monkeypatch.setattr(integration, "_renameat2", unsupported, raising=False)
    with pytest.raises(IntegrationRefused, match="atomic rename support"):
        manager.apply(plan)
    assert target.read_bytes() == original


def test_recovery_directory_entry_cap_refuses_before_config_change(setup_manager):
    home, _state, manager = setup_manager
    target = home / ".bashrc"
    original = b"# unchanged at recovery capacity\n"
    target.write_bytes(original)
    recovery = home / ".herizon-integration-recovery"
    recovery.mkdir(mode=0o700)
    for index in range(integration._RECOVERY_LIMIT):
        (recovery / f"{index:032x}").write_bytes(b"")
        (recovery / f"{index:032x}").chmod(0o600)

    with pytest.raises(IntegrationRefused, match="recovery storage is full"):
        manager.apply(manager.preview("bash"))
    assert target.read_bytes() == original
    assert len(list(recovery.iterdir())) == integration._RECOVERY_LIMIT


def test_repeated_bash_opt_in_cycles_reach_file_cap_then_refuse_before_write(setup_manager):
    home, state_dir, manager = setup_manager
    target = home / ".bashrc"
    recovery = home / ".herizon-integration-recovery"

    for cycle in range(1, integration._RECOVERY_LIMIT + 1):
        try:
            manager.apply(manager.preview("bash", enable=True))
            manager.apply(manager.preview("bash", enable=False))
        except IntegrationRefused as exc:
            pytest.fail(f"ordinary toggle cycle {cycle} failed before the actual file cap: {exc}")
        assert not target.exists()
        saved = manager._read_state("bash")
        entries = list(recovery.iterdir())
        assert saved["pending_token"] is None
        assert len(saved["held_tokens"]) == cycle
        assert len(entries) == cycle

    state_path = state_dir / "bash.json"
    state_before = state_path.read_bytes()
    recovery_before = {entry.name: entry.read_bytes() for entry in recovery.iterdir()}
    with pytest.raises(IntegrationRefused, match="recovery storage is full"):
        manager.apply(manager.preview("bash", enable=True))

    assert not target.exists()
    assert state_path.read_bytes() == state_before
    assert {entry.name: entry.read_bytes() for entry in recovery.iterdir()} == recovery_before


def test_absent_create_pending_token_is_not_recorded_as_a_held_backup(setup_manager, monkeypatch):
    home, _state_dir, manager = setup_manager
    target = home / ".bashrc"
    write_state = manager._write_state

    def interrupt_final_apply_state(kind, value):
        if value["phase"] == "applied":
            raise OSError("simulated interrupted final state write")
        write_state(kind, value)

    monkeypatch.setattr(manager, "_write_state", interrupt_final_apply_state)
    with pytest.raises(OSError, match="interrupted final state"):
        manager.apply(manager.preview("bash", enable=True))
    assert target.read_bytes() == BASH_HOOK
    pending = manager._read_state("bash")
    assert pending["pending_token"] is not None
    recovery = home / ".herizon-integration-recovery"
    assert pending["pending_token"] not in {entry.name for entry in recovery.iterdir()}

    monkeypatch.setattr(manager, "_write_state", write_state)
    manager.apply(manager.preview("bash", enable=False))
    restored = manager._read_state("bash")
    assert not target.exists()
    assert restored["pending_token"] is None
    assert len(restored["held_tokens"]) == 1
    assert len(list(recovery.iterdir())) == 1


def test_unknown_pending_recovery_bytes_are_preserved_and_refuse_new_apply(setup_manager, monkeypatch):
    home, state_dir, manager = setup_manager
    target = home / ".bashrc"
    original = b"# keep the current user bytes\n"
    target.write_bytes(original)
    atomic_write = manager._atomic_target_write

    def interrupt_before_exchange(*_args, **_kwargs):
        raise OSError("simulated interruption before exchange")

    monkeypatch.setattr(manager, "_atomic_target_write", interrupt_before_exchange)
    with pytest.raises(OSError, match="before exchange"):
        manager.apply(manager.preview("bash", enable=True))
    pending = manager._read_state("bash")
    token = pending["pending_token"]
    recovery_file = home / ".herizon-integration-recovery" / token
    recovery_file.write_bytes(b"unexpected recovery contents\n")
    recovery_file.chmod(0o600)
    state_path = state_dir / "bash.json"
    state_before = state_path.read_bytes()

    monkeypatch.setattr(manager, "_atomic_target_write", atomic_write)
    with pytest.raises(IntegrationRefused, match="does not match its recorded digests"):
        manager.apply(manager.preview("bash", enable=True))

    assert target.read_bytes() == original
    assert state_path.read_bytes() == state_before
    assert recovery_file.read_bytes() == b"unexpected recovery contents\n"


def test_status_recognizes_exact_active_seeded_profile_hook(setup_manager):
    home, _state_dir, manager = setup_manager
    content = (
        b"# This account uses the installed profile hook.\n"
        b"[ ! -r /etc/profile.d/herizon-assist.sh ] || . /etc/profile.d/herizon-assist.sh\n"
    )
    (home / ".bashrc").write_bytes(content)

    row = {item.kind: item for item in manager.status()}["bash"]
    assert row.installed is True
    assert row.restorable is False
    assert row.drift is False
