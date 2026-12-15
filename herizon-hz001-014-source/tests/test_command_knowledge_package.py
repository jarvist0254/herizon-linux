try:
    import fcntl
except ImportError:
    fcntl = None
import json
import os
from pathlib import Path
import stat
import tempfile

import pytest

from os_image.installed import refresh_command_knowledge as refresh


pytestmark = pytest.mark.skipif(os.name != "posix", reason="installed refresh helper is Linux-only")


@pytest.fixture
def private_area():
    runtime = Path(f"/run/user/{os.geteuid()}")
    if not runtime.is_dir():
        pytest.skip("no private per-user runtime directory")
    info = runtime.stat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022:
        pytest.skip("runtime directory ownership or write permissions are unsafe")
    with tempfile.TemporaryDirectory(prefix="herizon-command-knowledge-test-", dir=runtime) as name:
        yield Path(name)


def _system_root(base: Path) -> Path:
    root = base / "system"
    binary = root / "usr/bin/tool"
    binary.parent.mkdir(parents=True)
    binary.write_text("passive fixture bytes\n", encoding="utf-8")
    binary.chmod(0o755)
    status = root / "var/lib/dpkg/status"
    status.parent.mkdir(parents=True)
    status.write_text(
        "Package: fixture-tool\nStatus: install ok installed\nVersion: 1.0-1\nArchitecture: amd64\n\n",
        encoding="utf-8",
    )
    info = root / "var/lib/dpkg/info/fixture-tool.list"
    info.parent.mkdir(parents=True)
    info.write_text("/usr/bin/tool\n", encoding="utf-8")
    return root


def _call_refresh(base: Path, root: Path):
    return refresh._refresh_inventory(
        system_root=root,
        inventory_dir=base / "inventory",
        lock_path=base / "refresh.lock",
        owner_uid=os.geteuid(),
    )


def test_cli_rejects_nonroot_before_any_inventory_or_lock_write(monkeypatch, capsys):
    called = []
    monkeypatch.setattr(refresh.os, "geteuid", lambda: 1001)
    monkeypatch.setattr(refresh, "_refresh_inventory", lambda **kwargs: called.append(kwargs))

    result = refresh.main([])

    assert result != 0
    assert "root" in capsys.readouterr().err.lower()
    assert called == []


@pytest.mark.parametrize("arguments", [["--help"], ["/tmp/other-root"], ["--system-root=/tmp"]])
def test_cli_rejects_all_user_arguments_without_running_refresh(monkeypatch, arguments):
    called = []
    monkeypatch.setattr(refresh.os, "geteuid", lambda: 0)
    monkeypatch.setattr(refresh, "_refresh_inventory", lambda **kwargs: called.append(kwargs))

    result = refresh.main(arguments)

    assert result != 0
    assert called == []


def test_cli_uses_only_fixed_root_inventory_and_lock_paths(monkeypatch):
    calls = []
    monkeypatch.setattr(refresh.os, "geteuid", lambda: 0)
    monkeypatch.setattr(refresh, "_refresh_inventory", lambda **kwargs: calls.append(kwargs) or "a" * 64)
    monkeypatch.setenv("HERIZON_SYSTEM_ROOT", "/tmp/untrusted-system")
    monkeypatch.setenv("HERIZON_COMMAND_KNOWLEDGE_DIR", "/tmp/untrusted-inventory")
    monkeypatch.setenv("HERIZON_REFRESH_LOCK", "/tmp/untrusted-lock")

    assert refresh.main([]) == 0
    assert calls == [{
        "system_root": Path("/"),
        "inventory_dir": Path("/usr/share/herizon/command-knowledge"),
        "lock_path": Path("/run/herizon-command-knowledge.lock"),
        "owner_uid": 0,
    }]


def test_real_passive_builder_refreshes_fixture_root_and_preserves_other_json(private_area):
    root = _system_root(private_area)
    inventory_dir = private_area / "inventory"
    inventory_dir.mkdir(mode=0o700)
    unrelated = inventory_dir / "other-data.json"
    unrelated.write_bytes(b'{"keep":"exactly"}\n')

    generation = _call_refresh(private_area, root)

    inventory_path = inventory_dir / "command-inventory.json"
    payload = json.loads(inventory_path.read_text(encoding="utf-8"))
    assert generation == payload["generation"]
    assert payload["commands"]["tool"]["version"] == "1.0-1"
    assert unrelated.read_bytes() == b'{"keep":"exactly"}\n'
    assert stat.S_IMODE(inventory_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE(inventory_path.stat().st_mode) == 0o644
    assert not (inventory_dir / "command-inventory.json.tmp").exists()


@pytest.mark.parametrize("leaf", ["command-inventory.json", "command-inventory.json.tmp"])
def test_refresh_refuses_symlink_inventory_leaf_without_touching_target(private_area, leaf):
    root = _system_root(private_area)
    inventory_dir = private_area / "inventory"
    inventory_dir.mkdir(mode=0o700)
    target = private_area / "must-stay-unchanged"
    target.write_bytes(b"sentinel\n")
    (inventory_dir / leaf).symlink_to(target)

    with pytest.raises(refresh.RefreshRefused):
        refresh._refresh_inventory(system_root=root, inventory_dir=inventory_dir,
                                   lock_path=private_area / "refresh.lock", owner_uid=os.geteuid())

    assert target.read_bytes() == b"sentinel\n"


def test_refresh_refuses_unsafe_private_directory_without_chmodding_it(private_area):
    root = _system_root(private_area)
    inventory_dir = private_area / "inventory"
    inventory_dir.mkdir(mode=0o700)
    inventory_dir.chmod(0o770)

    with pytest.raises(refresh.RefreshRefused):
        _call_refresh(private_area, root)

    assert stat.S_IMODE(inventory_dir.stat().st_mode) == 0o770


def test_refresh_refuses_symlinked_directory_component(private_area):
    root = _system_root(private_area)
    target_dir = private_area / "safe-target"
    target_dir.mkdir(mode=0o700)
    target = target_dir / "sentinel"
    target.write_bytes(b"unchanged\n")
    link = private_area / "inventory-link"
    link.symlink_to(target_dir, target_is_directory=True)

    with pytest.raises(refresh.RefreshRefused):
        refresh._refresh_inventory(system_root=root, inventory_dir=link / "inventory",
                                   lock_path=private_area / "refresh.lock", owner_uid=os.geteuid())

    assert target.read_bytes() == b"unchanged\n"


def test_refresh_refuses_symlinked_lock_leaf(private_area):
    root = _system_root(private_area)
    sentinel = private_area / "lock-target"
    sentinel.write_bytes(b"unchanged\n")
    lock = private_area / "refresh.lock"
    lock.symlink_to(sentinel)

    with pytest.raises(refresh.RefreshRefused):
        refresh._refresh_inventory(system_root=root, inventory_dir=private_area / "inventory",
                                   lock_path=lock, owner_uid=os.geteuid())

    assert sentinel.read_bytes() == b"unchanged\n"


def test_refresh_refuses_unsafe_inventory_file_without_chmodding_it(private_area):
    root = _system_root(private_area)
    inventory_dir = private_area / "inventory"
    inventory_dir.mkdir(mode=0o700)
    inventory = inventory_dir / "command-inventory.json"
    inventory.write_bytes(b'{"old":"snapshot"}\n')
    inventory.chmod(0o666)

    with pytest.raises(refresh.RefreshRefused):
        _call_refresh(private_area, root)

    assert inventory.read_bytes() == b'{"old":"snapshot"}\n'
    assert stat.S_IMODE(inventory.stat().st_mode) == 0o666


def test_refresh_lock_is_exclusive_and_nonblocking(private_area):
    if fcntl is None:
        pytest.skip("flock is Linux-only")
    root = _system_root(private_area)
    lock = private_area / "refresh.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(refresh.RefreshRefused):
            refresh._refresh_inventory(system_root=root, inventory_dir=private_area / "inventory",
                                       lock_path=lock, owner_uid=os.geteuid())
    finally:
        os.close(fd)


def test_apt_hook_is_fixed_absolute_and_does_not_suppress_refresh_failure():
    config = Path(__file__).parents[1] / "os_image/installed/herizon-command-knowledge.conf"
    contents = config.read_text(encoding="utf-8")

    assert 'DPkg::Post-Invoke { "/usr/lib/herizon/refresh-command-knowledge"; };' in contents
    assert "|| true" not in contents
    assert "HERIZON_" not in contents


def test_helper_entrypoint_has_isolated_interpreter_and_fixed_main(monkeypatch):
    script = Path(__file__).parents[1] / "os_image/installed/refresh_command_knowledge.py"
    contents = script.read_text(encoding="utf-8")

    assert contents.startswith("#!/usr/bin/python3 -I\n")
    assert 'if __name__ == "__main__":' in contents
    assert "os.environ" not in contents
