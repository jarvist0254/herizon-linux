import os
import re
from pathlib import Path
import stat
import ctypes

import pytest

from li.os_assistance_protocol import Receipt, TargetIdentity
from li import assistance_apps
from li.assistance_apps import AppUnavailable, RegisteredApps, WindowObservation, _process_matches


pytestmark = pytest.mark.skipif(os.name != "posix", reason="registered desktop launchers require Linux")


class _Process:
    pid = 4321

    def poll(self):
        return None


class _ExitedProcess:
    def __init__(self, returncode):
        self.returncode = returncode

    def poll(self):
        return self.returncode


def _fixture_root(tmp_path: Path) -> Path:
    binary_dir = tmp_path / "usr" / "bin"
    binary_dir.mkdir(parents=True)
    for name in ("xfce4-terminal", "thunar", "mousepad"):
        path = binary_dir / name
        path.write_text("#!/bin/sh\n# inert qualification fixture\n", encoding="utf-8")
        path.chmod(0o755)
    return tmp_path


def _window(window_id: str, identity: TargetIdentity, *, pid: int = 4321, active: bool = True):
    return WindowObservation(window_id, pid, active, identity)


def _launching_apps(root: Path, windows):
    calls = []

    def launcher(argv, **kwargs):
        calls.append((tuple(argv), kwargs))
        return _Process()

    iterator = iter(windows)
    last = []

    def enumerate_windows():
        nonlocal last
        try:
            last = next(iterator)
        except StopIteration:
            pass
        return last

    now = [0.0]
    apps = RegisteredApps(
        system_root=root,
        launcher=launcher,
        window_enumerator=enumerate_windows,
        clock=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
    )
    return apps, calls


class _X11Function:
    def __init__(self, implementation):
        self.implementation = implementation
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self.implementation(*args)


class _X11PropertyFixture:
    """Exercise the native XGetWindowProperty pointer contract without a display."""

    root = 1
    client = 0x220573A
    stacking_atom = 11
    active_atom = 12
    pid_atom = 13

    def __init__(self, active_values, *, active_count=None, active_format=32,
                 active_bytes_after=0, active_status=0):
        self.active_values = tuple(active_values)
        self.active_count = len(self.active_values) if active_count is None else active_count
        self.active_format = active_format
        self.active_bytes_after = active_bytes_after
        self.active_status = active_status
        self.allocations = []
        self.requests = []
        self.XOpenDisplay = _X11Function(lambda _name: 0x1234)
        self.XCloseDisplay = _X11Function(lambda _display: 0)
        self.XDefaultRootWindow = _X11Function(lambda _display: self.root)
        self.XInternAtom = _X11Function(self._intern_atom)
        self.XSetErrorHandler = _X11Function(lambda _handler: None)
        self.XGetWindowProperty = _X11Function(self._get_property)
        self.XFree = _X11Function(lambda _value: 0)

    def _intern_atom(self, _display, name, _only_if_exists):
        return {
            b"_NET_CLIENT_LIST_STACKING": self.stacking_atom,
            b"_NET_ACTIVE_WINDOW": self.active_atom,
            b"_NET_WM_PID": self.pid_atom,
        }[name]

    def _get_property(self, _display, window, atom, _offset, length, _delete,
                      _requested_type, actual_type, actual_format, item_count,
                      bytes_after, value):
        self.requests.append((window, atom, length))
        if window == self.root and atom == self.stacking_atom:
            values, count, fmt, remaining, status = (self.client,), 1, 32, 0, 0
        elif window == self.root and atom == self.active_atom:
            values, count, fmt, remaining, status = (
                self.active_values, self.active_count, self.active_format,
                self.active_bytes_after, self.active_status,
            )
        elif window == self.client and atom == self.pid_atom:
            values, count, fmt, remaining, status = (1464,), 1, 32, 0, 0
        else:
            values, count, fmt, remaining, status = (), 0, 0, 0, 1
        ctypes.cast(actual_type, ctypes.POINTER(ctypes.c_ulong))[0] = 99
        ctypes.cast(actual_format, ctypes.POINTER(ctypes.c_int))[0] = fmt
        ctypes.cast(item_count, ctypes.POINTER(ctypes.c_ulong))[0] = count
        ctypes.cast(bytes_after, ctypes.POINTER(ctypes.c_ulong))[0] = remaining
        if values:
            array = (ctypes.c_ulong * len(values))(*values)
            self.allocations.append(array)
            pointer = ctypes.cast(array, ctypes.POINTER(ctypes.c_ubyte))
            ctypes.cast(value, ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)))[0] = pointer
        else:
            ctypes.cast(value, ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)))[0] = None
        return status


def _enumerate_with_x11_fixture(monkeypatch, fixture):
    monkeypatch.setattr(assistance_apps.ctypes.util, "find_library", lambda _name: "libX11-test.so")
    monkeypatch.setattr(assistance_apps.ctypes, "CDLL", lambda _name: fixture)
    monkeypatch.setenv("DISPLAY", ":fixture")
    return assistance_apps._enumerate_x11_windows()


def test_snapshot_maps_only_fixed_app_ids_to_current_executable_identity(tmp_path):
    root = _fixture_root(tmp_path)
    apps = RegisteredApps(system_root=root)

    target = apps.snapshot("terminal")

    assert target == TargetIdentity("application", "terminal", "Terminal", target.identity_digest)
    assert len(target.identity_digest) == 64
    assert all(character in "0123456789abcdef" for character in target.identity_digest)


@pytest.mark.parametrize("app_id", ["../../etc/passwd", "arbitrary", "editor;id", ""])
def test_snapshot_rejects_unknown_or_path_like_app_ids(tmp_path, app_id):
    apps = RegisteredApps(system_root=_fixture_root(tmp_path))

    with pytest.raises(AppUnavailable):
        apps.snapshot(app_id)


def test_snapshot_rejects_missing_registered_executable(tmp_path):
    root = _fixture_root(tmp_path)
    (root / "usr" / "bin" / "mousepad").unlink()
    apps = RegisteredApps(system_root=root)

    with pytest.raises(AppUnavailable):
        apps.snapshot("editor")


def test_snapshot_rejects_user_writable_registered_executable(tmp_path):
    root = _fixture_root(tmp_path)
    executable = root / "usr" / "bin" / "thunar"
    executable.chmod(0o775)
    apps = RegisteredApps(system_root=root)

    with pytest.raises(AppUnavailable):
        apps.snapshot("file-manager")


def test_snapshot_rejects_registered_symlink_escaping_fixed_system_root(tmp_path):
    root = _fixture_root(tmp_path)
    outside = tmp_path / "outside"
    outside.write_text("not a registered application", encoding="utf-8")
    link = root / "usr" / "bin" / "mousepad"
    link.unlink()
    link.symlink_to(outside)
    apps = RegisteredApps(system_root=root)

    with pytest.raises(AppUnavailable):
        apps.snapshot("editor")


def test_open_revalidates_replaced_executable_before_any_launch(tmp_path):
    root = _fixture_root(tmp_path)
    calls = []
    apps = RegisteredApps(
        system_root=root,
        launcher=lambda argv, **kwargs: calls.append((argv, kwargs)) or _Process(),
        window_enumerator=lambda: [],
    )
    expected = apps.snapshot("editor")
    executable = root / "usr" / "bin" / "mousepad"
    executable.write_text("#!/bin/sh\n# replaced fixture\n", encoding="utf-8")
    executable.chmod(0o755)

    result = apps.open("editor", expected)

    assert result.state == "failed"
    assert calls == []


def test_open_uses_fixed_terminal_argv_and_requires_a_verified_new_window(tmp_path):
    root = _fixture_root(tmp_path)
    apps = RegisteredApps(system_root=root)
    expected = apps.snapshot("terminal")
    unrelated = WindowObservation("0x1", 77, True, None)
    verified = _window("0x2", expected)
    apps, calls = _launching_apps(root, ([unrelated], [unrelated, verified]))
    expected = apps.snapshot("terminal")

    result = apps.open("terminal", expected)

    assert isinstance(result, Receipt)
    assert result.state == "observed"
    argv = calls[0][0]
    assert argv[:5] == ("/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect")
    assert argv[5].startswith("--unit=herizon-app-") and argv[5].endswith(".scope")
    assert argv[6] == "--"
    assert argv[7:] == (str(root / "usr" / "bin" / "xfce4-terminal"),)
    assert calls[0][1]["pass_fds"] == ()
    assert calls[0][1]["close_fds"] is True
    assert calls[0][1]["start_new_session"] is True
    assert result.after["window_id"] == "0x2"
    assert result.after["executable_identity"] == expected.identity_digest
    assert re.fullmatch(r"herizon-app-[0-9a-f]{32}\.scope", result.after["scope_unit"])


def test_open_with_only_process_start_is_uncertain_not_success(tmp_path):
    root = _fixture_root(tmp_path)
    apps, calls = _launching_apps(root, ([], []))
    expected = apps.snapshot("file-manager")

    result = apps.open("file-manager", expected)

    assert len(calls) == 1
    assert result.state == "uncertain"
    assert result.uncertainty == ("window_not_observed",)


def test_scope_manager_start_failure_does_not_fall_back_to_direct_launch(tmp_path):
    root = _fixture_root(tmp_path)
    calls = []
    apps = RegisteredApps(
        system_root=root,
        launcher=lambda argv, **kwargs: calls.append((argv, kwargs)) or _ExitedProcess(1),
        window_enumerator=lambda: [],
    )
    expected = apps.snapshot("terminal")

    result = apps.open("terminal", expected)

    assert result.state == "failed"
    assert result.uncertainty == ("process_exited_before_window",)
    assert len(calls) == 1
    assert calls[0][0][0:3] == ["/usr/bin/systemd-run", "--user", "--scope"]


def test_open_refuses_ambiguous_matching_windows(tmp_path):
    root = _fixture_root(tmp_path)
    apps = RegisteredApps(system_root=root)
    expected = apps.snapshot("terminal")
    apps, _calls = _launching_apps(root, ([], [_window("0x2", expected), _window("0x3", expected)]))
    expected = apps.snapshot("terminal")

    result = apps.open("terminal", expected)

    assert result.state == "uncertain"
    assert result.uncertainty == ("ambiguous_matching_windows",)


def test_open_can_observe_activation_of_a_prior_registered_window(tmp_path):
    root = _fixture_root(tmp_path)
    apps = RegisteredApps(system_root=root)
    expected = apps.snapshot("editor")
    before = _window("0x4", expected, pid=88, active=False)
    after = _window("0x4", expected, pid=88, active=True)
    apps, _calls = _launching_apps(root, ([before], [after]))
    expected = apps.snapshot("editor")

    result = apps.open("editor", expected)

    assert result.state == "observed"
    assert result.after["window_id"] == "0x4"
    assert result.after["activation"] == "existing_window_became_active"


def test_open_editor_passes_only_verified_document_descriptor_to_child(tmp_path):
    root = _fixture_root(tmp_path)
    document = tmp_path / "selected.txt"
    document.write_text("approved document bytes", encoding="utf-8")
    fd = os.open(document, os.O_RDONLY)
    try:
        apps, calls = _launching_apps(root, ([], []))
        expected = apps.snapshot("editor")
        matching = _window("0x9", expected)
        apps, calls = _launching_apps(root, ([], [matching]))
        expected = apps.snapshot("editor")

        result = apps.open("editor", expected, document_fd=fd)

        argv, options = calls[0]
        assert result.state == "observed"
        assert argv[:5] == ("/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect")
        assert argv[6] == "--"
        # A D-Bus editor server cannot inherit this process's sealed descriptor.
        # Start the registered editor locally so its own /proc/self/fd resolves.
        assert argv[7:] == (str(root / "usr" / "bin" / "mousepad"), "--disable-server", f"/proc/self/fd/{fd}")
        assert options["pass_fds"] == (fd,)
        assert os.read(fd, 1) == b"a"
    finally:
        os.close(fd)


def test_process_window_binding_requires_same_effective_user_and_proc_owner(tmp_path):
    root = _fixture_root(tmp_path)
    apps = RegisteredApps(system_root=root)
    executable = apps._inspect("editor")
    proc_root = tmp_path / "proc-fixture"
    process_dir = proc_root / "4321"
    process_dir.mkdir(parents=True)
    (process_dir / "exe").symlink_to(executable.path)
    uid = os.geteuid()
    (process_dir / "status").write_text(f"Name:\ttest\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n", encoding="ascii")

    assert _process_matches(4321, executable, proc_root=proc_root, expected_uid=uid)
    (process_dir / "status").write_text(f"Name:\ttest\nUid:\t{uid}\t{uid + 1}\t{uid}\t{uid}\n", encoding="ascii")
    assert not _process_matches(4321, executable, proc_root=proc_root, expected_uid=uid)
    (process_dir / "status").write_text(f"Name:\ttest\nUid:\t{uid + 1}\t{uid + 1}\t{uid + 1}\t{uid + 1}\n", encoding="ascii")
    assert not _process_matches(4321, executable, proc_root=proc_root, expected_uid=uid + 1)


def test_x11_badwindow_error_is_captured_and_other_displays_keep_prior_handler():
    errors = []
    forwarded = []
    previous = lambda display, event: forwarded.append(display) or 17
    handler = assistance_apps._make_x_error_handler(0x111, errors, [previous])
    event = assistance_apps._XErrorEvent()
    event.error_code = 3
    event.request_code = 20
    event.minor_code = 0

    assert handler(0x111, ctypes.pointer(event)) == 0
    assert errors == [(3, 20, 0)]
    assert handler(0x222, ctypes.pointer(event)) == 17
    assert forwarded == [0x222]


def test_x11_window_enumeration_binds_each_process_once(monkeypatch, tmp_path):
    root = _fixture_root(tmp_path)
    apps = RegisteredApps(system_root=root)
    executable = apps._inspect("editor")
    raw = [WindowObservation("0x1", 123, False), WindowObservation("0x2", 123, True)]
    calls = []
    monkeypatch.setattr(assistance_apps, "_enumerate_x11_windows", lambda: raw)
    monkeypatch.setattr(assistance_apps, "_process_matches", lambda pid, item: calls.append((pid, item)) or True)

    observed = apps._enumerate("editor", executable)

    assert len(calls) == 1
    assert [window.target_identity for window in observed] == [executable.identity, executable.identity]


def test_document_descriptor_is_refused_for_terminal_or_file_manager(tmp_path):
    root = _fixture_root(tmp_path)
    document = tmp_path / "selected.txt"
    document.write_text("selected", encoding="utf-8")
    fd = os.open(document, os.O_RDONLY)
    try:
        apps, calls = _launching_apps(root, ([], []))
        expected = apps.snapshot("terminal")

        result = apps.open("terminal", expected, document_fd=fd)

        assert result.state == "failed"
        assert result.uncertainty == ("document_descriptor_not_supported",)
        assert calls == []
    finally:
        os.close(fd)


def _packs_fixture_root(tmp_path: Path) -> Path:
    root = _fixture_root(tmp_path)
    # Debian-style interpreter chain: python3 links to the versioned binary.
    target = root / "usr" / "bin" / "python3.13"
    target.write_text("#!/bin/sh\n# inert interpreter fixture\n", encoding="utf-8")
    target.chmod(0o755)
    (root / "usr" / "bin" / "python3").symlink_to("python3.13")
    module_dir = root / "opt" / "herizon" / "li"
    module_dir.mkdir(parents=True, exist_ok=True)
    for ancestor in (root / "opt", root / "opt" / "herizon", module_dir):
        ancestor.chmod(0o755)
    module = module_dir / "app_pack_ui.py"
    module.write_text("# inert installed module fixture\n", encoding="utf-8")
    module.chmod(0o644)
    packs_dir = root / "usr" / "local" / "bin"
    packs_dir.mkdir(parents=True, exist_ok=True)
    launcher = packs_dir / "herizon-app_pack_ui"
    launcher.write_text(
        "#!/bin/sh\nPYTHONPATH=/opt/herizon:/opt/herizon/python\n"
        "unset PYTHONHOME PYTHONUSERBASE PYTHONSTARTUP PYTHONINSPECT\n"
        "cd /opt/herizon || exit\n"
        "exec /usr/bin/python3 -P -s -m li.app_pack_ui\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return root


FIXED_PYTHONPATH_ENV = b"PYTHONPATH=/opt/herizon:/opt/herizon/python\x00PATH=/usr/bin\x00"
FIXED_ARGV = b"/usr/bin/python3\x00-P\x00-s\x00-m\x00li.app_pack_ui\x00"


def _packs_proc_fixture(tmp_path: Path, *, interpreter: Path, uid: int,
                        cmdline: bytes, environ: bytes = FIXED_PYTHONPATH_ENV,
                        cwd: Path | None = None) -> Path:
    proc_root = tmp_path / "proc-fixture"
    process_dir = proc_root / "4321"
    process_dir.mkdir(parents=True, exist_ok=True)
    link = process_dir / "exe"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(interpreter)
    (process_dir / "status").write_text(f"Name:\tpython3\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n", encoding="ascii")
    (process_dir / "cmdline").write_bytes(cmdline)
    (process_dir / "environ").write_bytes(environ)
    if cwd is not None:
        working = process_dir / "cwd"
        if working.is_symlink() or working.exists():
            working.unlink()
        working.symlink_to(cwd)
    return proc_root


def _packs_interpreter_for(root: Path):
    apps = RegisteredApps(system_root=root)
    return apps._packs_interpreter()


def test_packs_snapshot_binds_fixed_launcher_identity(tmp_path):
    apps = RegisteredApps(system_root=_packs_fixture_root(tmp_path))

    target = apps.snapshot("packs")

    assert target == TargetIdentity("application", "packs", "App Packs", target.identity_digest)
    assert len(target.identity_digest) == 64


def test_packs_snapshot_refuses_launcher_without_fixed_module(tmp_path):
    root = _packs_fixture_root(tmp_path)
    launcher = root / "usr" / "local" / "bin" / "herizon-app_pack_ui"
    launcher.write_text("#!/bin/sh\nexec /usr/bin/python3 -m li.something_else\n", encoding="utf-8")
    launcher.chmod(0o755)
    apps = RegisteredApps(system_root=root)

    with pytest.raises(AppUnavailable):
        apps.snapshot("packs")


def test_packs_snapshot_refuses_missing_launcher(tmp_path):
    root = _packs_fixture_root(tmp_path)
    (root / "usr" / "local" / "bin" / "herizon-app_pack_ui").unlink()
    apps = RegisteredApps(system_root=root)

    with pytest.raises(AppUnavailable):
        apps.snapshot("packs")


def test_packs_open_uses_fixed_argv_with_no_caller_arguments(tmp_path):
    root = _packs_fixture_root(tmp_path)
    apps = RegisteredApps(system_root=root)
    expected = apps.snapshot("packs")
    verified = _window("0x2", expected)
    apps, calls = _launching_apps(root, ([], [verified]))
    expected = apps.snapshot("packs")

    result = apps.open("packs", expected)

    assert result.state == "observed"
    argv = calls[0][0]
    assert argv[:5] == ("/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect")
    assert argv[6] == "--"
    assert argv[7:] == (str(root / "usr" / "local" / "bin" / "herizon-app_pack_ui"),)
    assert calls[0][1]["pass_fds"] == ()
    assert result.after["executable_identity"] == expected.identity_digest


def test_packs_open_with_only_process_start_is_uncertain_not_success(tmp_path):
    root = _packs_fixture_root(tmp_path)
    apps, calls = _launching_apps(root, ([], []))
    expected = apps.snapshot("packs")

    result = apps.open("packs", expected)

    assert len(calls) == 1
    assert result.state == "uncertain"
    assert result.uncertainty == ("window_not_observed",)


def test_packs_open_refuses_document_descriptor(tmp_path):
    root = _packs_fixture_root(tmp_path)
    document = tmp_path / "selected.txt"
    document.write_text("selected", encoding="utf-8")
    fd = os.open(document, os.O_RDONLY)
    try:
        apps, calls = _launching_apps(root, ([], []))
        expected = apps.snapshot("packs")

        result = apps.open("packs", expected, document_fd=fd)

        assert result.state == "failed"
        assert result.uncertainty == ("document_descriptor_not_supported",)
        assert calls == []
    finally:
        os.close(fd)


def test_packs_interpreter_resolves_canonical_root_owned_identity(tmp_path):
    root = _packs_fixture_root(tmp_path)
    interpreter = _packs_interpreter_for(root)

    # The Debian-style python3 link traverses to the versioned binary.
    assert interpreter.path == (root / "usr" / "bin" / "python3").resolve(strict=True)
    assert interpreter.path.name == "python3.13"
    assert interpreter.uid == os.geteuid()
    assert interpreter.mode & 0o111 and not interpreter.mode & 0o022

    (root / "usr" / "bin" / "python3").unlink()
    with pytest.raises(AppUnavailable):
        _packs_interpreter_for(root)


DESKTOP_UID = 1000


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0,
                    reason="needs root to stage installed owners")
def test_packs_binding_separates_process_uid_from_install_owner(tmp_path):
    from li.assistance_apps import _process_matches_packs
    root = _packs_fixture_root(tmp_path)
    installed = root / "opt" / "herizon"
    module = installed / "li" / "app_pack_ui.py"
    interpreter_file = root / "usr" / "bin" / "python3.13"
    for path in (installed, installed / "li", module, interpreter_file,
                 root / "usr" / "local" / "bin" / "herizon-app_pack_ui"):
        os.chown(path, 0, 0)
    proc_root = tmp_path / "proc-fixture"
    process_dir = proc_root / "4321"
    process_dir.mkdir(parents=True, exist_ok=True)
    (process_dir / "exe").symlink_to(interpreter_file)
    (process_dir / "status").write_text(
        f"Name:\tpython3\nUid:\t{DESKTOP_UID}\t{DESKTOP_UID}\t{DESKTOP_UID}\t{DESKTOP_UID}\n",
        encoding="ascii",
    )
    (process_dir / "cmdline").write_bytes(FIXED_ARGV)
    (process_dir / "environ").write_bytes(FIXED_PYTHONPATH_ENV)
    (process_dir / "cwd").symlink_to(installed)
    os.chown(process_dir, DESKTOP_UID, DESKTOP_UID)
    interpreter = _packs_interpreter_for(root)
    assert interpreter.uid == 0

    def check():
        return _process_matches_packs(4321, interpreter, proc_root=proc_root,
                                      expected_uid=DESKTOP_UID, system_root=root)

    assert check()
    os.chown(module, DESKTOP_UID, DESKTOP_UID)
    assert not check()
    os.chown(module, 0, 0)
    assert check()
    os.chown(installed / "li", DESKTOP_UID, DESKTOP_UID)
    assert not check()
    os.chown(installed / "li", 0, 0)
    assert check()
    os.chown(installed, DESKTOP_UID, DESKTOP_UID)
    assert not check()


def test_packs_process_binding_refuses_unsafe_module_file(tmp_path):
    from li.assistance_apps import _process_matches_packs
    uid = os.geteuid()
    root = _packs_fixture_root(tmp_path)
    interpreter = _packs_interpreter_for(root)
    module = root / "opt" / "herizon" / "li" / "app_pack_ui.py"

    def check():
        proc_root = _packs_proc_fixture(tmp_path, interpreter=root / "usr" / "bin" / "python3.13",
                                        uid=uid, cmdline=FIXED_ARGV,
                                        cwd=root / "opt" / "herizon")
        return _process_matches_packs(4321, interpreter, proc_root=proc_root,
                                      expected_uid=uid, system_root=root)

    assert check()
    module.chmod(0o664)
    assert not check()
    module.chmod(0o644)
    assert check()
    module.parent.chmod(0o775)
    assert not check()
    module.parent.chmod(0o755)
    assert check()
    module.unlink()
    assert not check()


def test_packs_process_binding_pins_origin_and_hardened_argv(tmp_path):
    from li.assistance_apps import _process_matches_packs
    uid = os.geteuid()
    root = _packs_fixture_root(tmp_path)
    interpreter = _packs_interpreter_for(root)
    fixed_cwd = root / "opt" / "herizon"

    def check(cmdline: bytes, environ: bytes = FIXED_PYTHONPATH_ENV, cwd: Path | None = None):
        proc_root = _packs_proc_fixture(tmp_path, interpreter=root / "usr" / "bin" / "python3.13",
                                        uid=uid, cmdline=cmdline, environ=environ,
                                        cwd=fixed_cwd if cwd is None else cwd)
        return _process_matches_packs(4321, interpreter, proc_root=proc_root,
                                      expected_uid=uid, system_root=root)

    assert check(FIXED_ARGV)
    # Old unhardened argv (no -P -s) no longer qualifies.
    assert not check(b"/usr/bin/python3\x00-m\x00li.app_pack_ui\x00")
    assert not check(b"/usr/bin/python3\x00-P\x00-s\x00-m\x00li.app_pack_ui\x00extra-arg\x00")
    assert not check(b"/usr/bin/python3\x00-P\x00-s\x00-m\x00li.app_pack_ui\x00install\x00")
    assert not check(b"/usr/bin/python3\x00-c\x00print(1)\x00")
    assert not check(b"/usr/bin/python3\x00-P\x00-s\x00-m\x00li.other_module\x00")
    assert not check(b"/bin/sh\x00/usr/local/bin/herizon-app_pack_ui\x00")
    assert not check(b"\xff\xd8\x00-P\x00-s\x00-m\x00li.app_pack_ui\x00")
    # Absent PYTHONPATH cannot have produced the fixed import.
    assert not check(FIXED_ARGV, b"PATH=/usr/bin\x00")


def test_packs_process_binding_refuses_spoofed_interpreter(tmp_path):
    from li.assistance_apps import _process_matches_packs
    uid = os.geteuid()
    root = _packs_fixture_root(tmp_path)
    interpreter = _packs_interpreter_for(root)
    spoof = tmp_path / "spoof-python3"
    spoof.write_bytes((root / "usr" / "bin" / "python3.13").read_bytes())
    spoof.chmod(0o755)

    proc_root = _packs_proc_fixture(tmp_path, interpreter=spoof, uid=uid, cmdline=FIXED_ARGV,
                                    cwd=root / "opt" / "herizon")
    assert not _process_matches_packs(4321, interpreter, proc_root=proc_root,
                                      expected_uid=uid, system_root=root)


def test_packs_process_binding_refuses_redirected_environment(tmp_path):
    from li.assistance_apps import _process_matches_packs
    uid = os.geteuid()
    root = _packs_fixture_root(tmp_path)
    interpreter = _packs_interpreter_for(root)

    def check(environ: bytes):
        proc_root = _packs_proc_fixture(tmp_path, interpreter=root / "usr" / "bin" / "python3.13",
                                        uid=uid, cmdline=FIXED_ARGV, environ=environ,
                                        cwd=root / "opt" / "herizon")
        return _process_matches_packs(4321, interpreter, proc_root=proc_root,
                                      expected_uid=uid, system_root=root)

    assert not check(b"PYTHONPATH=/tmp/evil-packs\x00PATH=/usr/bin\x00")
    assert not check(FIXED_PYTHONPATH_ENV + b"\x00PYTHONHOME=/tmp/evil-home\x00")
    assert not check(FIXED_PYTHONPATH_ENV + b"\x00PYTHONUSERBASE=/tmp/evil-base\x00")
    assert not check(FIXED_PYTHONPATH_ENV + b"\x00PYTHONSTARTUP=/tmp/evil-rc\x00")
    assert not check(FIXED_PYTHONPATH_ENV + b"\x00LD_PRELOAD=/tmp/evil.so\x00")
    # Loader and import-origin redirection must fail the same way: these inert
    # negatives never load a library, they only prove the environment check.
    assert not check(FIXED_PYTHONPATH_ENV + b"\x00LD_AUDIT=/tmp/evil-audit.so\x00")
    assert not check(FIXED_PYTHONPATH_ENV + b"\x00LD_LIBRARY_PATH=/tmp/evil-libs\x00")
    assert not check(FIXED_PYTHONPATH_ENV + b"\x00LD_ORIGIN_PATH=/tmp/evil-origin\x00")
    assert not check(FIXED_PYTHONPATH_ENV + b"\x00LD_DEBUG=files\x00")
    assert not check(FIXED_PYTHONPATH_ENV + b"\x00LD_DEBUG_OUTPUT=/tmp/evil-ld.log\x00")
    assert not check(FIXED_PYTHONPATH_ENV + b"\x00PYTHONPYCACHEPREFIX=/tmp/evil-cache\x00")
    assert not check(FIXED_PYTHONPATH_ENV + b"\x00_PYTHON_SYSCONFIGDATA_NAME=evil_config\x00")


def test_packs_environment_predicate_refuses_loader_origin_without_proc():
    from li.assistance_apps import _PACKS_BANNED_ENV, _PACKS_BANNED_ENV_NAMES, _packs_environment_is_fixed

    # One name set: the launch-boundary scrub and the live verifier cannot drift.
    assert _PACKS_BANNED_ENV_NAMES == {name.decode("ascii") for name in _PACKS_BANNED_ENV}

    assert _packs_environment_is_fixed(FIXED_PYTHONPATH_ENV)
    # Absent fixed PYTHONPATH cannot have produced the fixed import.
    assert not _packs_environment_is_fixed(b"PATH=/usr/bin\x00")
    assert not _packs_environment_is_fixed(b"")
    assert not _packs_environment_is_fixed(FIXED_PYTHONPATH_ENV + b"\x00LD_AUDIT=/tmp/evil-audit.so\x00")
    assert not _packs_environment_is_fixed(FIXED_PYTHONPATH_ENV + b"\x00LD_LIBRARY_PATH=/tmp/evil-libs\x00")
    # Position in the environ block must not matter.
    assert not _packs_environment_is_fixed(b"\x00LD_AUDIT=/tmp/evil-audit.so\x00" + FIXED_PYTHONPATH_ENV)
    for name in _PACKS_BANNED_ENV:
        assert not _packs_environment_is_fixed(FIXED_PYTHONPATH_ENV + b"\x00" + name + b"=/tmp/evil\x00")


def test_packs_verifier_and_pure_predicate_are_one_authority(tmp_path):
    from li.assistance_apps import _packs_environment_is_fixed, _process_matches_packs
    uid = os.geteuid()
    root = _packs_fixture_root(tmp_path)
    interpreter = _packs_interpreter_for(root)
    candidates = [
        FIXED_PYTHONPATH_ENV,
        FIXED_PYTHONPATH_ENV + b"\x00DISPLAY=:0\x00XDG_RUNTIME_DIR=/run/user/1000\x00",
        FIXED_PYTHONPATH_ENV + b"\x00LD_AUDIT=/tmp/evil-audit.so\x00",
        FIXED_PYTHONPATH_ENV + b"\x00LD_LIBRARY_PATH=/tmp/evil-libs\x00",
        FIXED_PYTHONPATH_ENV + b"\x00LD_PRELOAD=/tmp/evil.so\x00",
        b"PATH=/usr/bin\x00",
        b"PYTHONPATH=/tmp/evil-packs\x00PATH=/usr/bin\x00",
        b"PYTHONPATH=/opt/herizon:/opt/herizon/python:/tmp/extra\x00",
    ]
    for environ in candidates:
        proc_root = _packs_proc_fixture(tmp_path, interpreter=root / "usr" / "bin" / "python3.13",
                                        uid=uid, cmdline=FIXED_ARGV, environ=environ,
                                        cwd=root / "opt" / "herizon")
        assert _process_matches_packs(4321, interpreter, proc_root=proc_root,
                                      expected_uid=uid, system_root=root
                                      ) is _packs_environment_is_fixed(environ)


def test_packs_scrubbed_launch_environment_satisfies_the_live_verifier():
    from li.assistance_apps import _packs_environment_is_fixed, _scrubbed_launch_environment
    poisoned = {
        "LD_AUDIT": "/tmp/evil-audit.so",
        "LD_LIBRARY_PATH": "/tmp/evil-libs",
        "LD_ORIGIN_PATH": "/tmp/evil-origin",
        "LD_PRELOAD": "/tmp/evil.so",
        "PYTHONHOME": "/tmp/evil-home",
        "PYTHONUSERBASE": "/tmp/evil-base",
        "PYTHONSTARTUP": "/tmp/evil-rc",
        "PYTHONINSPECT": "1",
        "PYTHONPATH": "/tmp/evil-packs",
        "DISPLAY": ":0",
        "XAUTHORITY": "/run/user/1000/.Xauthority",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "XDG_CURRENT_DESKTOP": "XFCE",
        "PATH": "/usr/bin",
    }
    shipped = _scrubbed_launch_environment("packs", poisoned)
    environ_blob = b"".join(name.encode("ascii") + b"=" + value.encode("ascii") + b"\x00"
                            for name, value in shipped.items())

    # The environment we hand the child is the environment the verifier accepts:
    # scrubbing cannot leave a fixed route that always fails closed.
    assert _packs_environment_is_fixed(environ_blob)
    for name in ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS",
                 "XDG_RUNTIME_DIR", "XDG_CURRENT_DESKTOP", "PATH"):
        assert shipped[name] == poisoned[name]


def test_packs_process_binding_allows_only_innocent_graphical_session_variables(tmp_path):
    from li.assistance_apps import _process_matches_packs
    uid = os.geteuid()
    root = _packs_fixture_root(tmp_path)
    interpreter = _packs_interpreter_for(root)

    def check(environ: bytes):
        proc_root = _packs_proc_fixture(tmp_path, interpreter=root / "usr" / "bin" / "python3.13",
                                        uid=uid, cmdline=FIXED_ARGV, environ=environ,
                                        cwd=root / "opt" / "herizon")
        return _process_matches_packs(4321, interpreter, proc_root=proc_root,
                                      expected_uid=uid, system_root=root)

    # Required graphical/session variables and the packaged offline flags are
    # not loader/import redirection; a child carrying them still qualifies.
    assert check(FIXED_PYTHONPATH_ENV + b"\x00DISPLAY=:0\x00")
    assert check(FIXED_PYTHONPATH_ENV + b"\x00WAYLAND_DISPLAY=wayland-0\x00")
    assert check(FIXED_PYTHONPATH_ENV + b"\x00XDG_RUNTIME_DIR=/run/user/1000\x00")
    assert check(FIXED_PYTHONPATH_ENV + b"\x00DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus\x00")
    assert check(FIXED_PYTHONPATH_ENV + b"\x00XAUTHORITY=/run/user/1000/.Xauthority\x00")
    assert check(FIXED_PYTHONPATH_ENV + b"\x00HF_HUB_OFFLINE=1\x00TRANSFORMERS_OFFLINE=1\x00TOKENIZERS_PARALLELISM=false\x00")


def test_packs_launch_scrubs_loader_environment_at_the_boundary(monkeypatch, tmp_path):
    root = _packs_fixture_root(tmp_path)
    apps, calls = _launching_apps(root, ([], []))
    expected = apps.snapshot("packs")
    poisoned = {
        "LD_AUDIT": "/tmp/evil-audit.so",
        "LD_LIBRARY_PATH": "/tmp/evil-libs",
        "LD_PRELOAD": "/tmp/evil.so",
        "LD_ORIGIN_PATH": "/tmp/evil-origin",
        "LD_DEBUG": "files",
        "LD_DEBUG_OUTPUT": "/tmp/evil-ld.log",
        "PYTHONHOME": "/tmp/evil-home",
        "PYTHONUSERBASE": "/tmp/evil-base",
        "PYTHONSTARTUP": "/tmp/evil-rc",
        "PYTHONINSPECT": "1",
        "PYTHONPYCACHEPREFIX": "/tmp/evil-cache",
        "_PYTHON_SYSCONFIGDATA_NAME": "evil_config",
        "PYTHONPATH": "/tmp/evil-packs",
        "DISPLAY": ":0",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "PATH": "/usr/bin",
    }
    for name, value in poisoned.items():
        monkeypatch.setenv(name, value)

    result = apps.open("packs", expected)

    assert result.state == "uncertain"
    assert result.uncertainty == ("window_not_observed",)
    argv, options = calls[0]
    assert argv[6] == "--"
    assert argv[7:] == (str(root / "usr" / "local" / "bin" / "herizon-app_pack_ui"),)
    shipped = options["env"]
    # Every loader/import-origin variable is gone; the fixed PYTHONPATH is set.
    for name in ("LD_AUDIT", "LD_LIBRARY_PATH", "LD_PRELOAD", "LD_ORIGIN_PATH",
                 "LD_DEBUG", "LD_DEBUG_OUTPUT", "PYTHONHOME", "PYTHONUSERBASE",
                 "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONPYCACHEPREFIX",
                 "_PYTHON_SYSCONFIGDATA_NAME"):
        assert name not in shipped
    assert shipped["PYTHONPATH"] == "/opt/herizon:/opt/herizon/python"
    # Required graphical/session variables survive the scrub.
    assert shipped["DISPLAY"] == ":0"
    assert shipped["XDG_RUNTIME_DIR"] == "/run/user/1000"


def test_registered_launch_scrubs_loader_variables_but_preserves_session_environment(monkeypatch, tmp_path):
    root = _fixture_root(tmp_path)
    apps, calls = _launching_apps(root, ([], []))
    expected = apps.snapshot("terminal")
    for name, value in {
        "LD_PRELOAD": "/tmp/evil.so",
        "LD_AUDIT": "/tmp/evil-audit.so",
        "LD_LIBRARY_PATH": "/tmp/evil-libs",
        "PYTHONHOME": "/tmp/evil-home",
        "DISPLAY": ":0",
        "XDG_SESSION_TYPE": "x11",
        "XDG_RUNTIME_DIR": "/run/user/1000",
    }.items():
        monkeypatch.setenv(name, value)

    result = apps.open("terminal", expected)

    assert result.state == "uncertain"
    assert result.uncertainty == ("window_not_observed",)
    shipped = calls[0][1]["env"]
    for name in ("LD_PRELOAD", "LD_AUDIT", "LD_LIBRARY_PATH", "PYTHONHOME"):
        assert name not in shipped
    assert shipped["DISPLAY"] == ":0"
    assert shipped["XDG_SESSION_TYPE"] == "x11"
    assert shipped["XDG_RUNTIME_DIR"] == "/run/user/1000"


@pytest.mark.skipif(__import__("sys").platform != "linux", reason="glibc loader observation requires Linux")
@pytest.mark.parametrize("app_id", ["packs", "terminal"])
def test_registered_boundary_scrubs_before_real_shell_loader(monkeypatch, tmp_path, app_id):
    """Observe a harmless real loader side effect, including an unsanitized control.

    The launcher seam executes the scope's fixed child in this unit namespace;
    it does not certify systemd/X11 or the installed Packs window. LD_DEBUG is
    processed before /bin/sh can run any unset line, making this control detect
    protection added too late inside a wrapper.
    """
    import subprocess
    import li.assistance_apps as module

    wrapper = tmp_path / "loader-probe.sh"
    wrapper.write_text("#!/bin/sh\nunset LD_DEBUG LD_DEBUG_OUTPUT\nexec /bin/true\n")
    probe_prefix = tmp_path / "loader-observation"
    monkeypatch.setenv("LD_DEBUG", "files")
    monkeypatch.setenv("LD_DEBUG_OUTPUT", str(probe_prefix))
    monkeypatch.setenv("DISPLAY", ":0")
    native_calls = []

    def native_child(scope_argv, **options):
        assert scope_argv[0] == "/usr/bin/systemd-run"
        assert scope_argv[6] == "--"
        native_calls.append(options["env"])
        return subprocess.Popen(scope_argv[7:], **options)

    apps = RegisteredApps(system_root=_fixture_root(tmp_path), launcher=native_child)
    real_scrub = module._scrubbed_launch_environment
    # A legacy boundary that only supplies a wrapper unset still runs the
    # shell loader with the poisoned input; prove the probe can observe it.
    with monkeypatch.context() as legacy:
        legacy.setattr(module, "_scrubbed_launch_environment", lambda _: dict(os.environ))
        handle = apps._launch(app_id, ["/bin/sh", str(wrapper)], ())
        assert handle.process.wait(timeout=3) == 0
    control_logs = set(tmp_path.glob("loader-observation.*"))
    assert control_logs, "positive control did not reach the real dynamic loader"
    assert any("/bin/sh" in path.read_text() for path in control_logs)
    assert module._scrubbed_launch_environment is real_scrub

    handle = apps._launch(app_id, ["/bin/sh", str(wrapper)], ())
    assert handle.process.wait(timeout=3) == 0
    assert set(tmp_path.glob("loader-observation.*")) == control_logs
    assert "LD_DEBUG" not in native_calls[-1] and "LD_DEBUG_OUTPUT" not in native_calls[-1]
    assert native_calls[-1]["DISPLAY"] == ":0"


def test_packs_process_binding_refuses_wrong_origin(tmp_path):
    from li.assistance_apps import _process_matches_packs
    uid = os.geteuid()
    root = _packs_fixture_root(tmp_path)
    interpreter = _packs_interpreter_for(root)
    # Attacker working directory shadowing li/ with a fake module.
    attacker = tmp_path / "attacker-cwd"
    (attacker / "li").mkdir(parents=True)
    (attacker / "li" / "app_pack_ui.py").write_text("# fake module\n", encoding="utf-8")

    def check(cwd: Path | None):
        proc_root = _packs_proc_fixture(tmp_path, interpreter=root / "usr" / "bin" / "python3.13",
                                        uid=uid, cmdline=FIXED_ARGV, cwd=cwd)
        return _process_matches_packs(4321, interpreter, proc_root=proc_root,
                                      expected_uid=uid, system_root=root)

    assert not check(attacker)
    assert not check(None)


def test_packs_open_verifies_window_through_default_observer_path(monkeypatch, tmp_path):
    root = _packs_fixture_root(tmp_path)
    uid = os.geteuid()
    proc_root = _packs_proc_fixture(tmp_path, interpreter=root / "usr" / "bin" / "python3.13",
                                    uid=uid, cmdline=FIXED_ARGV,
                                    cwd=root / "opt" / "herizon")
    frames = iter(([], [WindowObservation("0x2", 4321, True)]))
    last = []
    def enumerate_windows():
        nonlocal last
        try:
            last = next(frames)
        except StopIteration:
            pass
        return last
    monkeypatch.setattr(assistance_apps, "_enumerate_x11_windows", enumerate_windows)
    calls = []
    now = [0.0]
    apps = RegisteredApps(
        system_root=root,
        launcher=lambda argv, **kwargs: calls.append((argv, kwargs)) or _Process(),
        clock=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        proc_root=proc_root,
    )
    expected = apps.snapshot("packs")

    result = apps.open("packs", expected)

    assert result.state == "observed"
    assert result.after["window_id"] == "0x2"
    assert result.after["executable_identity"] == expected.identity_digest
    argv = calls[0][0]
    assert argv[6] == "--"
    assert argv[7:] == [str(root / "usr" / "local" / "bin" / "herizon-app_pack_ui")]


def test_packs_open_through_default_path_reports_spoofed_window_as_uncertain(monkeypatch, tmp_path):
    root = _packs_fixture_root(tmp_path)
    uid = os.geteuid()
    spoof = tmp_path / "spoof-python3"
    spoof.write_bytes((root / "usr" / "bin" / "python3.13").read_bytes())
    spoof.chmod(0o755)
    proc_root = _packs_proc_fixture(tmp_path, interpreter=spoof, uid=uid, cmdline=FIXED_ARGV,
                                    cwd=root / "opt" / "herizon")
    frames = iter(([], [WindowObservation("0x2", 4321, True)]))
    last = []
    def enumerate_windows():
        nonlocal last
        try:
            last = next(frames)
        except StopIteration:
            pass
        return last
    monkeypatch.setattr(assistance_apps, "_enumerate_x11_windows", enumerate_windows)
    calls = []
    now = [0.0]
    apps = RegisteredApps(
        system_root=root,
        launcher=lambda argv, **kwargs: calls.append((argv, kwargs)) or _Process(),
        clock=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        proc_root=proc_root,
    )
    expected = apps.snapshot("packs")

    result = apps.open("packs", expected)

    assert len(calls) == 1
    assert result.state == "uncertain"
    assert result.uncertainty == ("window_not_observed",)


def test_missing_or_mismatched_window_observer_never_launches_unobserved_app(tmp_path):
    root = _fixture_root(tmp_path)
    calls = []
    apps = RegisteredApps(
        system_root=root,
        launcher=lambda argv, **kwargs: calls.append(argv) or _Process(),
        window_enumerator=lambda: (_ for _ in ()).throw(OSError("no display")),
    )
    expected = apps.snapshot("terminal")

    result = apps.open("terminal", expected)

    assert result.state == "uncertain"
    assert result.uncertainty == ("window_observer_unavailable",)
    assert calls == []


def test_xfwm_active_window_pair_accepts_only_bounded_trailing_none(monkeypatch):
    # Current Xfwm writes [active-window, None] as two 32-bit WINDOWs.
    # The EWMH active value is the first word; None is a validated second word.
    fixture = _X11PropertyFixture((0x220573A, 0))

    windows = _enumerate_with_x11_fixture(monkeypatch, fixture)

    assert windows == [WindowObservation("0x220573a", 1464, True)]
    requests = {atom: length for _window, atom, length in fixture.requests}
    assert requests[fixture.stacking_atom] == assistance_apps._MAX_WINDOWS + 1
    assert requests[fixture.active_atom] == 3
    assert requests[fixture.pid_atom] == 2


@pytest.mark.parametrize(
    "fixture_options",
    [
        {"active_values": (0x220573A, 0x220573B)},
        {"active_values": (0x220573A, 0, 0), "active_count": 3},
        {"active_values": (0x220573A, 0), "active_bytes_after": 4},
        {"active_values": (0x220573A, 0), "active_format": 8},
        {"active_values": (0x220573A, 0), "active_status": 1},
    ],
)
def test_xfwm_active_window_rejects_bad_padding_overflow_and_x11_refusal(
        monkeypatch, fixture_options):
    fixture = _X11PropertyFixture(**fixture_options)

    with pytest.raises(OSError):
        _enumerate_with_x11_fixture(monkeypatch, fixture)
