"""Security regressions: real filesystem attacks and independent processes."""
from __future__ import annotations

import ast
import hashlib
import json
import multiprocessing
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from li.interactive_cli_adapter import InteractiveCliAdapter
from li.task_routes import choose_route


def decision():
    return choose_route(route_hint="qwen", capabilities=("read",), providers={})


def setup_handoff(tmp_path, artifacts=("review.md",)):
    state = tmp_path / "state"
    project = tmp_path / "project"
    state.mkdir()
    project.mkdir()
    adapter = InteractiveCliAdapter(state)
    handoff = adapter.prepare(
        task_id="task-1",
        decision=decision(),
        objective="Review",
        root=project,
        expected_artifacts=artifacts,
    )
    for name in artifacts:
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"reviewed")
    kwargs = dict(
        task_id="task-1",
        decision=decision(),
        root=project,
        declared_artifacts=artifacts,
        reported_artifacts={
            name: hashlib.sha256(b"reviewed").hexdigest() for name in artifacts
        },
        handoff_digest=handoff.handoff_digest,
        expected_handoff_digest=handoff.handoff_digest,
    )
    return adapter, handoff, kwargs


def assert_rejected(result, reason):
    assert result.status == "PARTIAL" and not result.completed
    assert result.artifact_hashes == {} and result.handoff_digest is None
    assert any(
        "rejected" in value.lower() and reason in value.lower()
        for value in result.concerns
    )


def test_valid_import_binds_project_identity_and_rehashes_on_posix(tmp_path):
    adapter, handoff, kwargs = setup_handoff(tmp_path)
    payload = json.loads(handoff.handoff_path.read_bytes())
    assert set(payload) == {
        "schema_version",
        "task_id",
        "task_digest",
        "route",
        "access_mode",
        "expected_artifacts",
        "operator_steps",
        "handoff_digest",
        "project_identity_digest",
    }
    assert len(payload["project_identity_digest"]) == 64
    assert str(tmp_path) not in handoff.handoff_path.read_text()
    result = adapter.import_result(**kwargs, independent_checks={"invented": "PASS"})
    assert result.status == "PARTIAL" and not result.completed and not result.invoked
    assert result.handoff_digest == handoff.handoff_digest
    if os.name == "nt":
        assert result.artifact_hashes == {}
        assert any("NOT_CHECKED" in item for item in result.concerns)
    else:
        assert result.artifact_hashes == kwargs["reported_artifacts"]


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("task_id", "different", "handoff"),
        ("task_id", "../../escape", "task"),
        ("declared_artifacts", ("other.md",), "artifact"),
        ("declared_artifacts", ("../outside",), "artifact"),
        ("declared_artifacts", None, "artifact"),
        ("reported_artifacts", "PASS", "reported"),
        ("reported_artifacts", {"review.md": "x"}, "digest"),
        ("reported_artifacts", {"other.md": "0" * 64}, "artifact"),
        ("handoff_digest", [], "digest"),
        ("handoff_digest", "0" * 64, "digest"),
        ("expected_handoff_digest", None, "digest"),
        ("expected_handoff_digest", "0" * 64, "digest"),
        ("root", 12, "root"),
    ],
)
def test_each_untrusted_import_field_is_rejected_independently(
    tmp_path, field, value, reason
):
    adapter, _, kwargs = setup_handoff(tmp_path)
    kwargs[field] = value
    assert_rejected(adapter.import_result(**kwargs), reason)


@pytest.mark.parametrize("mismatch", ["root", "route", "access"])
def test_binding_mismatch_precedes_windows_deferral(tmp_path, mismatch):
    adapter, _, kwargs = setup_handoff(tmp_path)
    if mismatch == "root":
        other = tmp_path / "other"
        other.mkdir()
        (other / "review.md").write_bytes(b"reviewed")
        kwargs["root"] = other
        reason = "project"
    elif mismatch == "route":
        kwargs["decision"] = replace(decision(), route="gemini")
        reason = "handoff"
    else:
        kwargs["decision"] = replace(decision(), access_mode="autonomous")
        reason = "access"
    assert_rejected(adapter.import_result(**kwargs), reason)


@pytest.mark.parametrize(
    "mutation",
    ["extra", "version", "task", "artifacts", "digest", "duplicate", "malformed"],
)
def test_saved_handoff_schema_is_exact_and_bound(tmp_path, mutation):
    adapter, handoff, kwargs = setup_handoff(tmp_path)
    payload = json.loads(handoff.handoff_path.read_bytes())
    if mutation == "extra":
        payload["objective"] = "not authorized"
    elif mutation == "version":
        payload["schema_version"] = True
    elif mutation == "task":
        payload["task_digest"] = "0" * 64
    elif mutation == "artifacts":
        payload["expected_artifacts"] = ["./review.md"]
    elif mutation == "digest":
        payload["handoff_digest"] = "0" * 64
    content = json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"
    if mutation == "duplicate":
        content = content.rstrip()[:-1] + ', "task_id": "task-1"}'
    elif mutation == "malformed":
        content = "{"
    handoff.handoff_path.write_text(content, encoding="utf-8")
    assert_rejected(adapter.import_result(**kwargs), "handoff")


def test_existing_noncanonical_json_is_a_conflict(tmp_path):
    adapter, handoff, kwargs = setup_handoff(tmp_path)
    payload = json.loads(handoff.handoff_path.read_bytes())
    handoff.handoff_path.write_text(json.dumps(payload, indent=4), encoding="utf-8")
    with pytest.raises(ValueError, match="conflict"):
        adapter.prepare(
            task_id="task-1",
            decision=decision(),
            objective="Review",
            root=kwargs["root"],
            expected_artifacts=("review.md",),
        )


def test_deeply_nested_handoff_json_returns_rejection(tmp_path):
    import sys

    adapter, handoff, kwargs = setup_handoff(tmp_path)
    handoff.handoff_path.write_bytes(b"[" * 2000 + b"0" + b"]" * 2000)
    previous = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(500)
        result = adapter.import_result(**kwargs)
    finally:
        sys.setrecursionlimit(previous)
    assert_rejected(result, "handoff")


@pytest.mark.skipif(os.name != "nt", reason="Win32 reparse mutation boundary")
def test_held_windows_directory_reparse_mutation_cannot_redirect_children(tmp_path):
    import ctypes
    import struct
    from ctypes import wintypes
    from li.interactive_cli_adapter import _WindowsAPI

    state = tmp_path / "state"
    state.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    adapter = InteractiveCliAdapter(state)
    api = _WindowsAPI()
    ioctl = ctypes.WinDLL("kernel32", use_last_error=True).DeviceIoControl
    ioctl.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    ioctl.restype = wintypes.BOOL
    substitute = ("\\??\\" + str(outside)).encode("utf-16-le")
    display = str(outside).encode("utf-16-le")
    paths = substitute + b"\0\0" + display + b"\0\0"
    reparse = (
        struct.pack(
            "<LHHHHHH",
            0xA0000003,
            8 + len(paths),
            0,
            0,
            len(substitute),
            len(substitute) + 2,
            len(display),
        )
        + paths
    )
    returned = wintypes.DWORD()
    with adapter._held_directory(state) as directory:
        handle = api.create_file(str(state), 0x40000000, 7, None, 3, 0x02200000, None)
        assert handle != ctypes.c_void_p(-1).value
        try:
            assert ioctl(
                handle,
                0x900A4,
                reparse,
                len(reparse),
                None,
                0,
                ctypes.byref(returned),
                None,
            )
            # Actual junction replacement is in place, but child operations
            # must still use the originally held directory object.
            try:
                with directory.claim("handoff-test.json"):
                    directory.install("handoff-test.json", b"{}\n")
            except ValueError:
                pass  # Rejecting an observed final-path mismatch is safe.
            assert list(outside.iterdir()) == []
        finally:
            clear = struct.pack("<LHH", 0xA0000003, 0, 0)
            assert ioctl(
                handle,
                0x900AC,
                clear,
                len(clear),
                None,
                0,
                ctypes.byref(returned),
                None,
            )
            api.close(handle)
    assert [path.name for path in state.iterdir()] in ([], ["handoff-test.json"])


@pytest.mark.parametrize("component", ["final", "intermediate"])
def test_root_replacement_after_acquisition_never_redirects(
    tmp_path, monkeypatch, component
):
    parent = tmp_path / "parent"
    state = parent / "state"
    state.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "state").mkdir()
    project = tmp_path / "project"
    project.mkdir()
    target = state if component == "final" else parent
    moved = tmp_path / "moved"
    target_outside = outside / "state" if component == "final" else outside
    acquired = threading.Event()
    attacked = threading.Event()
    errors = []

    def attack():
        assert acquired.wait(10)
        try:
            target.rename(moved)
            target.symlink_to(target_outside, target_is_directory=True)
        except OSError as error:
            errors.append(error)
        finally:
            attacked.set()

    original = InteractiveCliAdapter._held_directory

    @contextmanager
    def held(self, root):
        with original(self, root) as handle:
            if Path(root) == state:
                acquired.set()
                assert attacked.wait(10)
            yield handle

    monkeypatch.setattr(InteractiveCliAdapter, "_held_directory", held)
    thread = threading.Thread(target=attack)
    thread.start()
    try:
        result = InteractiveCliAdapter(state).prepare(
            task_id="task-1",
            decision=decision(),
            objective="Review",
            root=project,
            expected_artifacts=("review.md",),
        )
    finally:
        acquired.set()
        thread.join(10)
    assert not list(outside.rglob("*.json"))
    actual = state if errors else (moved if component == "final" else moved / "state")
    assert [p.name for p in actual.iterdir()] == [result.handoff_path.name]
    if os.name == "nt":
        assert errors, "held Windows ancestor handles must deny replacement"


@pytest.mark.skipif(os.name == "nt", reason="POSIX openat boundary")
def test_ancestor_swap_immediately_before_final_open_is_contained(
    tmp_path, monkeypatch
):
    parent = tmp_path / "parent"
    state = parent / "state"
    state.mkdir(parents=True)
    outside = tmp_path / "outside"
    (outside / "state").mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    original = os.open
    fired = False

    def opened(path, flags, *args, **kwargs):
        nonlocal fired
        if not fired and Path(path).name == "state":
            fired = True
            parent.rename(tmp_path / "moved")
            parent.symlink_to(outside, target_is_directory=True)
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", opened)
    InteractiveCliAdapter(state).prepare(
        task_id="task-1",
        decision=decision(),
        objective="Review",
        root=project,
        expected_artifacts=("review.md",),
    )
    assert fired and not list(outside.rglob("*.json"))
    assert len(list((tmp_path / "moved" / "state").iterdir())) == 1


@pytest.mark.skipif(os.name != "nt", reason="Win32 component acquisition boundary")
@pytest.mark.parametrize("component", ["final", "intermediate"])
def test_windows_swap_before_final_open_is_refused_or_contained(
    tmp_path, monkeypatch, component
):
    import li.interactive_cli_adapter as module

    parent = tmp_path / "parent"
    state = parent / "state"
    state.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    (outside / "state").mkdir(parents=True)
    ready = threading.Event()
    finished = threading.Event()
    failures = []

    def attack():
        assert ready.wait(10)
        target = state if component == "final" else parent
        destination = outside / "state" if component == "final" else outside
        try:
            target.rename(tmp_path / "moved")
            target.symlink_to(destination, target_is_directory=True)
        except OSError as error:
            failures.append(error)
        finally:
            finished.set()

    original = module._WindowsAPI.open

    def opened(api, path, **kwargs):
        if path.name == "state" and kwargs.get("directory"):
            ready.set()
            assert finished.wait(10)
        return original(api, path, **kwargs)

    monkeypatch.setattr(module._WindowsAPI, "open", opened)
    thread = threading.Thread(target=attack)
    thread.start()
    try:
        try:
            InteractiveCliAdapter(state).prepare(
                task_id="task-1",
                decision=decision(),
                objective="Review",
                root=project,
                expected_artifacts=("review.md",),
            )
        except ValueError:
            assert component == "final"
    finally:
        ready.set()
        thread.join(10)
    assert list((outside / "state").iterdir()) == []
    if component == "final":
        assert not failures and list((tmp_path / "moved").iterdir()) == []
    else:
        assert failures and len(list(state.iterdir())) == 1


def prepare_worker(state, project, artifact, barrier, output):
    """Each spawned interpreter has its own adapter and locks."""
    try:
        barrier.wait(10)
        result = InteractiveCliAdapter(state).prepare(
            task_id="task-1",
            decision=decision(),
            objective="Review",
            root=project,
            expected_artifacts=(artifact,),
        )
        output.put(("success", result.handoff_digest))
    except Exception as error:
        output.put(("error", str(error)))


@pytest.mark.parametrize("conflicting", [False, True])
def test_independent_processes_converge_or_conflict(tmp_path, conflicting):
    state = tmp_path / "state"
    project = tmp_path / "project"
    state.mkdir()
    project.mkdir()
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    output = context.Queue()
    names = ("one.md", "two.md" if conflicting else "one.md")
    children = [
        context.Process(
            target=prepare_worker, args=(state, project, name, barrier, output)
        )
        for name in names
    ]
    for child in children:
        child.start()
    outcomes = [output.get(timeout=20) for _ in children]
    for child in children:
        child.join(20)
        assert child.exitcode == 0
    if conflicting:
        assert sorted(status for status, _ in outcomes) == ["error", "success"]
        assert any(
            "conflict" in value for status, value in outcomes if status == "error"
        )
    else:
        assert outcomes[0] == outcomes[1] and outcomes[0][0] == "success"
    assert [p.name for p in state.iterdir()] == [
        InteractiveCliAdapter(state).handoff_name("task-1")
    ]


@pytest.mark.parametrize(
    "name", ["review.md:stream", "NUL", "trailing.", "\\rooted", "dir/CON.txt"]
)
def test_nonportable_artifacts_fail_before_state_write(tmp_path, name):
    state = tmp_path / "state"
    project = tmp_path / "project"
    state.mkdir()
    project.mkdir()
    with pytest.raises(ValueError, match="artifact"):
        InteractiveCliAdapter(state).prepare(
            task_id="task-1",
            decision=decision(),
            objective="Review",
            root=project,
            expected_artifacts=(name,),
        )
    assert list(state.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX same-handle artifact hashing")
@pytest.mark.parametrize(
    "attack",
    ["digest", "leaf_link", "directory_link", "hardlink", "fifo", "change_during_hash"],
)
def test_artifact_evidence_is_all_or_nothing(tmp_path, monkeypatch, attack):
    adapter, _, kwargs = setup_handoff(tmp_path, ("first.md", "nested/review.md"))
    project = kwargs["root"]
    target = project / "nested" / "review.md"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "review.md").write_bytes(b"outside")
    if attack == "digest":
        kwargs["reported_artifacts"]["nested/review.md"] = "0" * 64
    elif attack in {"leaf_link", "hardlink", "fifo"}:
        target.unlink()
        if attack == "leaf_link":
            target.symlink_to(outside / "review.md")
        elif attack == "hardlink":
            os.link(outside / "review.md", target)
        else:
            os.mkfifo(target)
    elif attack == "directory_link":
        original = os.open

        def opened(path, flags, *args, **kw):
            if path == "nested":
                (project / "nested").rename(project / "moved")
                (project / "nested").symlink_to(outside, target_is_directory=True)
            return original(path, flags, *args, **kw)

        monkeypatch.setattr(os, "open", opened)
    else:
        original = os.read
        info = target.stat()
        changed = False

        def read(fd, count):
            nonlocal changed
            current = os.fstat(fd)
            data = original(fd, count)
            if not changed and (current.st_dev, current.st_ino) == (
                info.st_dev,
                info.st_ino,
            ):
                changed = True
                target.write_bytes(b"changed length")
            return data

        monkeypatch.setattr(os, "read", read)
    assert_rejected(adapter.import_result(**kwargs), "artifact")


@pytest.mark.skipif(os.name == "nt", reason="POSIX root/file descriptor binding")
@pytest.mark.parametrize("component", ["project", "directory", "file"])
def test_import_hashes_only_original_held_project_objects(
    tmp_path, monkeypatch, component
):
    adapter, _, kwargs = setup_handoff(tmp_path, ("nested/review.md",))
    project = kwargs["root"]
    outside = tmp_path / "outside"
    (outside / "nested").mkdir(parents=True)
    (outside / "nested" / "review.md").write_bytes(b"outside")
    if component == "project":
        original = InteractiveCliAdapter._held_directory

        @contextmanager
        def held(self, path):
            with original(self, path) as directory:
                if path == project:
                    project.rename(tmp_path / "moved")
                    project.symlink_to(outside, target_is_directory=True)
                yield directory

        monkeypatch.setattr(InteractiveCliAdapter, "_held_directory", held)
    else:
        original = os.open

        def opened(path, flags, *args, **kw):
            fd = original(path, flags, *args, **kw)
            match = "nested" if component == "directory" else "review.md"
            if path == match:
                target = (
                    project / "nested"
                    if component == "directory"
                    else project / "nested" / "review.md"
                )
                replacement = (
                    outside / "nested"
                    if component == "directory"
                    else outside / "nested" / "review.md"
                )
                target.rename(tmp_path / "moved")
                target.symlink_to(
                    replacement, target_is_directory=component == "directory"
                )
            return fd

        monkeypatch.setattr(os, "open", opened)
    result = adapter.import_result(**kwargs)
    assert result.artifact_hashes == kwargs["reported_artifacts"]
    assert not result.completed


def test_handoff_link_on_import_is_rejected_without_evidence(tmp_path):
    adapter, handoff, kwargs = setup_handoff(tmp_path)
    outside = tmp_path / "outside.json"
    handoff.handoff_path.rename(outside)
    handoff.handoff_path.symlink_to(outside)
    assert_rejected(adapter.import_result(**kwargs), "handoff")


def test_write_failure_cleans_only_its_temporary_file(tmp_path, monkeypatch):
    state = tmp_path / "state"
    project = tmp_path / "project"
    state.mkdir()
    project.mkdir()

    def failed(fd):
        raise OSError("injected flush failure")

    monkeypatch.setattr(os, "fsync", failed)
    with pytest.raises(OSError, match="flush failure"):
        InteractiveCliAdapter(state).prepare(
            task_id="task-1",
            decision=decision(),
            objective="Review",
            root=project,
            expected_artifacts=("review.md",),
        )
    assert list(state.iterdir()) == []


def test_destination_link_inserted_during_install_is_never_followed(
    tmp_path, monkeypatch
):
    import li.interactive_cli_adapter as module

    state = tmp_path / "state"
    project = tmp_path / "project"
    state.mkdir()
    project.mkdir()
    outside = tmp_path / "auth.json"
    outside.write_bytes(b"keep private")
    adapter = InteractiveCliAdapter(state)
    original = module._Directory.read
    injected = False

    def read(directory, name):
        nonlocal injected
        content = original(directory, name)
        if content is None and not injected:
            injected = True
            (state / name).symlink_to(outside)
        return content

    monkeypatch.setattr(module._Directory, "read", read)
    with pytest.raises(ValueError, match="link|reparse"):
        adapter.prepare(
            task_id="task-1",
            decision=decision(),
            objective="Review",
            root=project,
            expected_artifacts=("review.md",),
        )
    assert outside.read_bytes() == b"keep private"
    assert [path.name for path in state.iterdir()] == [adapter.handoff_name("task-1")]


def claim_worker(state, acquired, release):
    adapter = InteractiveCliAdapter(state)
    with adapter._held_directory(Path(state)) as directory:
        with directory.claim(adapter.handoff_name("task-1")):
            acquired.set()
            assert release.wait(15)


def test_independent_process_claim_is_exclusive_and_wait_is_bounded(
    tmp_path, monkeypatch
):
    import li.interactive_cli_adapter as module

    state = tmp_path / "state"
    project = tmp_path / "project"
    state.mkdir()
    project.mkdir()
    context = multiprocessing.get_context("spawn")
    acquired = context.Event()
    release = context.Event()
    child = context.Process(target=claim_worker, args=(state, acquired, release))
    child.start()
    try:
        assert acquired.wait(10)
        monkeypatch.setattr(module, "_CLAIM_SECONDS", 0)
        with pytest.raises(ValueError, match="claim.*(timed out|unavailable)"):
            InteractiveCliAdapter(state).prepare(
                task_id="task-1",
                decision=decision(),
                objective="Review",
                root=project,
                expected_artifacts=("review.md",),
            )
        assert list(state.iterdir()) == []
    finally:
        release.set()
        child.join(15)
    assert child.exitcode == 0


@pytest.mark.parametrize("value", [None, [], "qwen"])
def test_malformed_decision_import_fails_closed(tmp_path, value):
    adapter, _, kwargs = setup_handoff(tmp_path)
    kwargs["decision"] = value
    assert_rejected(adapter.import_result(**kwargs), "route")


def test_no_free_form_task_or_provider_text_is_serialized(tmp_path):
    state = tmp_path / "state"
    project = tmp_path / "project"
    state.mkdir()
    project.mkdir()
    provider = replace(
        decision(),
        reason="Bearer private-reason",
        provider_model="token=private-model",
        usage="password=private-usage",
        quota="private-quota",
        operator_steps=("private-step",),
    )
    handoff = InteractiveCliAdapter(state).prepare(
        task_id="task-1",
        decision=provider,
        objective='Use {"token":"private-objective"}',
        root=project,
        expected_artifacts=("review.md",),
    )
    saved = handoff.handoff_path.read_text(encoding="utf-8")
    assert "private-" not in saved and str(project) not in saved
    assert handoff.quota == "NOT_CHECKED" and not handoff.invoked


def dependency_violations(source, filename="interactive_cli_adapter.py"):
    # These are the fixed capability wrappers independently reviewed in fix 4.
    # Hash normalized AST source, not file bytes: Black/comments do not change
    # authority. Any semantic wrapper change requires explicit boundary review;
    # never regenerate these from the source being checked in the test.
    reviewed_wrappers = {
        (
            "_read_fd",
        ): "0d8eef4a4f0d42b69478ef1aae33c1499dfe4a135f0c2b1c263736bc1d48d07c",
        (
            "_Directory",
        ): "c65af7d1dd901ac5e27ce0577f742418e02e12340af03b412a9bc1fd9de6efd5",
        (
            "_WindowsAPI",
        ): "c9b7216a32eaa6858539e9da9a94f62b2eff15cf0788225ed6512ab184d653aa",
        (
            "InteractiveCliAdapter",
            "_held_directory",
        ): "5abc5b80214a28fda75740f75b2807404623d6ccf0208f6f76849a4fec9ad484",
    }
    allowed = {
        "__future__",
        "hashlib",
        "json",
        "os",
        "re",
        "stat",
        "time",
        "ctypes",
        "ctypes.wintypes",
        "msvcrt",
        "fcntl",
        "collections.abc",
        "contextlib",
        "pathlib",
        "li.task_contracts",
        "dataclasses",
        "types",
        "typing",
    }
    banned_calls = {
        "__import__",
        "eval",
        "exec",
        "compile",
        "getattr",
        "globals",
        "locals",
        "open",
    }
    allowed_from = {
        "__future__": {"annotations"},
        "collections.abc": {"Iterable", "Mapping"},
        "contextlib": {"contextmanager"},
        "pathlib": {"Path", "PurePosixPath", "PureWindowsPath"},
        "li.task_contracts": {
            "AdapterResult",
            "RouteDecision",
            "NOT_CHECKED",
            "UNKNOWN",
        },
        "ctypes": {"wintypes"},
        "dataclasses": {"dataclass", "field"},
        "types": {"MappingProxyType"},
        "typing": {"Mapping", "Any"},
    }
    allowed_os = {
        "name",
        "path",
        "fspath",
        "open",
        "close",
        "read",
        "write",
        "fstat",
        "fsync",
        "link",
        "unlink",
        "urandom",
        "O_RDONLY",
        "O_WRONLY",
        "O_CREAT",
        "O_EXCL",
        "O_NOFOLLOW",
        "O_DIRECTORY",
        "O_NONBLOCK",
        "O_BINARY",
        "O_CLOEXEC",
    }
    allowed_exports = {
        "kernel": {
            "CreateFileW",
            "CloseHandle",
            "GetFileInformationByHandle",
            "GetFinalPathNameByHandleW",
            "SetFileInformationByHandle",
            "CreateMutexW",
            "WaitForSingleObject",
            "ReleaseMutex",
            "LocalFree",
        },
        "security": {"ConvertStringSecurityDescriptorToSecurityDescriptorW"},
        "native": {"NtCreateFile", "NtSetInformationFile", "RtlNtStatusToDosError"},
    }
    aliases = {}
    errors = []
    tree = ast.parse(source)
    reviewed_nodes = set()
    parents = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }

    def find_wrappers(node, scope=()):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            scope += (node.name,)
            expected = reviewed_wrappers.get(scope)
            if expected is not None and filename == "interactive_cli_adapter.py":
                if hashlib.sha256(ast.unparse(node).encode()).hexdigest() == expected:
                    reviewed_nodes.update(ast.walk(node))
                else:
                    errors.append("changed capability wrapper: " + ".".join(scope))
        for child in ast.iter_child_nodes(node):
            find_wrappers(child, scope)

    find_wrappers(tree)

    def bind(name, target):
        if name in aliases and aliases[name] != target:
            errors.append("rebound import alias: " + name)
        aliases[name] = target

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in allowed:
                    errors.append(alias.name)
                bind(alias.asname or alias.name, alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module not in allowed:
                errors.append(node.module)
            for alias in node.names:
                bind(alias.asname or alias.name, f"{node.module}.{alias.name}")
                if alias.name not in allowed_from.get(node.module, set()):
                    errors.append(alias.name)
    for node in ast.walk(tree):
        # A sensitive module cannot escape through an assignment/container or
        # argument. Imported aliases still resolve to the same module below.
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if (
                node.id in {"_WindowsAPI", "_Directory", "_read_fd"}
                and node not in reviewed_nodes
            ):
                errors.append("unreviewed capability construction/use: " + node.id)
            owner = aliases.get(node.id)
            if owner in {"os", "ctypes", "msvcrt", "fcntl"} and not isinstance(
                parents.get(node), ast.Attribute
            ):
                errors.append("escaped module: " + owner)
        if isinstance(node, ast.Attribute):
            if node.attr == "api" and node not in reviewed_nodes:
                errors.append("escaped native capability")
            if node.attr in {
                "WinExec",
                "ShellExecuteA",
                "ShellExecuteW",
                "system",
                "popen",
                "CreateThread",
                "CreateRemoteThread",
                "RtlCreateUserThread",
                "GetProcAddress",
                "fork",
                "forkpty",
                "startfile",
            } or node.attr.startswith(
                (
                    "CreateProcess",
                    "NtCreateProcess",
                    "NtCreateUserProcess",
                    "LoadLibrary",
                    "ShellExecuteEx",
                    "execv",
                    "execl",
                    "spawn",
                    "posix_spawn",
                )
            ):
                errors.append("process API: " + node.attr)
            if isinstance(node.value, ast.Name):
                owner = aliases.get(node.value.id, node.value.id)
                sensitive = (
                    owner == "os"
                    and node.attr
                    in {
                        "open",
                        "read",
                        "write",
                        "close",
                        "fstat",
                        "fsync",
                        "link",
                        "unlink",
                    }
                    or owner in {"msvcrt", "fcntl"}
                    or owner == "ctypes"
                    and node.attr
                    not in {"Structure", "POINTER", "c_void_p", "c_size_t"}
                )
                if sensitive and node not in reviewed_nodes:
                    errors.append(
                        "outside reviewed capability wrapper: "
                        + owner
                        + "."
                        + node.attr
                    )
        if isinstance(node, ast.Name) and node.id in banned_calls:
            errors.append(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            owner = aliases.get(node.value.id, node.value.id)
            if owner == "os" and node.attr not in allowed_os:
                errors.append("os." + node.attr)
            if owner in allowed_exports and node.attr not in allowed_exports[owner]:
                errors.append(owner + "." + node.attr)
            if owner == "ctypes" and node.attr in {
                "CDLL",
                "PyDLL",
                "cdll",
                "windll",
                "pythonapi",
                "pydll",
            }:
                errors.append("ctypes." + node.attr)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (
                isinstance(node.func.value, ast.Name)
                and aliases.get(node.func.value.id) == "ctypes"
                and node.func.attr == "WinDLL"
            ):
                if (
                    not node.args
                    or not isinstance(node.args[0], ast.Constant)
                    or node.args[0].value not in {"kernel32", "advapi32", "ntdll"}
                ):
                    errors.append("unapproved DLL")
        if isinstance(node, ast.Attribute) and node.attr in {
            "read_bytes",
            "read_text",
            "write_bytes",
            "write_text",
        }:
            errors.append("pathname I/O: " + node.attr)
    return errors


def test_dependency_allowlist_forbids_process_network_and_dynamic_loading():
    for filename in (
        "interactive_cli_adapter.py",
        "task_contracts.py",
        "task_routes.py",
    ):
        source = (Path(__file__).parents[1] / "li" / filename).read_text(
            encoding="utf-8"
        )
        assert dependency_violations(source, filename) == []


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess; subprocess.run(['client'])",
        "from asyncio import create_subprocess_exec",
        "import importlib; importlib.import_module('provider')",
        "__import__('qwen')",
        "import google.genai",
        "import socket",
        "from os import system as launch; launch('client')",
        "import os as launch; launch.spawnv(0, 'client', [])",
        "import ctypes; ctypes.WinDLL('provider.dll')",
        "from ctypes import WinDLL as load; load('provider.dll')",
        "kernel.CreateProcessW()",
        "import ctypes; k = ctypes.WinDLL('kernel32'); k.WinExec('client', 0)",
        "import ctypes; ctypes.WinDLL('kernel32').WinExec('client', 0)",
        "import ctypes; launch = ctypes.WinDLL('kernel32').WinExec; launch('client', 0)",
        "import os; from pathlib import Path; "
        "fd = os.open(Path.home()/'.config'/'qwen'/'auth.json', os.O_RDONLY); "
        "os.read(fd, 4096); os.close(fd)",
        "import os; from pathlib import Path; acquire = os.open; consume = os.read; "
        "fd = acquire(Path.home()/'.gemini'/'oauth_creds.json', os.O_RDONLY); consume(fd, 4096)",
        "import os; api = os; acquire = api.open; acquire('auth.json', 0)",
        "import ctypes; dll = ctypes.WinDLL('kernel32'); dll.UnknownExport()",
        "unknown_owner.WinExec('client', 0)",
        "unknown_owner.NtCreateUserProcess()",
        "import ctypes; ctypes._dlopen('provider.dll')",
        "import os as api; api.open('auth.json', 0); import json as api",
        "api = _WindowsAPI(); api.open('auth.json')",
        "helper = directory.api; helper.open('auth.json')",
    ],
)
def test_dependency_negative_controls_are_detected(source):
    assert dependency_violations(source)


def test_dependency_rejects_auth_read_inside_reviewed_wrapper():
    source = (
        Path(__file__).parents[1] / "li" / "interactive_cli_adapter.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)
    wrapper = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_read_fd"
    )
    wrapper.body.insert(
        0,
        ast.parse("fd = os.open(Path.home()/'.config'/'auth.json', os.O_RDONLY)").body[
            0
        ],
    )
    assert dependency_violations(ast.unparse(ast.fix_missing_locations(tree)))


def run_import_boundary(tmp_path, injected=""):
    # -I/-S excludes user site, startup hooks and inherited PYTHONPATH. The
    # mutation loader changes only this child's in-memory Task 2 module source.
    script = r"""
import sys, os, json, builtins, io, importlib.util, sysconfig, copy
from pathlib import Path
if os.name == 'nt':
    import ctypes

repo = Path(sys.argv[1]).resolve()
fake_home = Path(sys.argv[2]) / 'synthetic-home'
source = sys.argv[3]
for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'XDG_CONFIG_HOME'):
    os.environ[key] = str(fake_home)
os.environ['JARVIS_BOUNDARY_GATE'] = '1'
sys.path.insert(0, str(repo))
assert not any(name == 'li' or name.startswith('li.') for name in sys.modules)
roots = {repo / 'li', Path(sysconfig.get_path('stdlib')).resolve(),
         Path(sys.base_prefix).resolve() / 'DLLs'}
violations = []
reads = []

class BoundaryDenied(BaseException):
    pass

def deny(reason):
    violations.append(reason)
    raise BoundaryDenied(reason)

def forbidden(*args, **kwargs):
    deny('process or direct I/O API')

for name in dir(os):
    if name in {'system', 'popen', 'startfile', 'fork', 'forkpty', 'open', 'read',
                'write', 'readv', 'writev', 'pread', 'pwrite', 'sendfile'} or name.startswith(
            ('spawn', 'exec', 'posix_spawn')):
        setattr(os, name, forbidden)
builtins.open = forbidden
io.open = forbidden
if os.name == 'nt':
    ctypes.WinDLL = forbidden
    ctypes.CDLL = forbidden
    ctypes.PyDLL = forbidden

blocked_modules = {'subprocess', 'socket', '_socket', 'ssl', '_ssl', 'http', 'urllib',
                   'asyncio', 'multiprocessing', 'webbrowser', 'ftplib', 'smtplib',
                   'imaplib', 'poplib', 'telnetlib', 'winreg', '_winapi'}
task_modules = {'li', 'li.task_contracts', 'li.task_routes', 'li.interactive_cli_adapter'}
original_import = builtins.__import__

def check_import(name):
    root = name.split('.')[0]
    if root in blocked_modules or (root == 'li' and name not in task_modules) or (
            root != 'li' and root not in sys.stdlib_module_names):
        deny('unapproved import: ' + name)

def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    absolute = importlib.util.resolve_name('.' * level + name, globals['__package__']) if level else name
    if absolute:
        check_import(absolute)
    return original_import(name, globals, locals, fromlist, level)

builtins.__import__ = guarded_import

def audit(event, args):
    if event == 'import':
        check_import(args[0])
    if event == 'open':
        path, mode, flags = args
        if not isinstance(path, (str, bytes)):
            deny('unapproved descriptor import read')
        candidate = Path(os.fsdecode(path)).resolve()
        caller = sys._getframe(1).f_code.co_filename
        if (caller != '<frozen importlib._bootstrap_external>'
                or not any(candidate.is_relative_to(root) for root in roots)
                or candidate.suffix not in {'.py', '.pyc', '.pyd', '.so'}
                or flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):
            deny('unapproved import read: ' + str(candidate))
        reads.append(str(candidate))
    if event.startswith(('subprocess.', 'socket.', 'ctypes.', 'winreg.', 'urllib.', 'http.')):
        deny('forbidden audit event: ' + event)
    if event in {'os.system', 'os.fork', 'os.forkpty', 'os.exec', 'os.posix_spawn',
                 'os.spawn', 'os.startfile', 'os.startfile/2'}:
        deny('forbidden audit event: ' + event)

class MutationLoader:
    def create_module(self, spec):
        return None
    def exec_module(self, module):
        exec(compile(source, str(repo / 'li' / 'task_routes.py'), 'exec'), module.__dict__)

class MutationFinder:
    def find_spec(self, fullname, path=None, target=None):
        check_import(fullname)
        if source and fullname == 'li.task_routes':
            return importlib.util.spec_from_loader(fullname, MutationLoader())

sys.meta_path.insert(0, MutationFinder())
sys.addaudithook(audit)
try:
    import li.task_contracts, li.task_routes, li.interactive_cli_adapter
    imported = True
except BoundaryDenied:
    imported = False
print(json.dumps({'violations': violations, 'imported': imported, 'reads': reads}))
"""
    mutation = ""
    if injected:
        mutation = (
            (Path(__file__).parents[1] / "li" / "task_routes.py").read_text(
                encoding="utf-8"
            )
            + "\n"
            + injected
        )
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            script,
            str(Path(__file__).parents[1]),
            str(tmp_path),
            mutation,
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_clean_import_boundary_all_task_2_modules(tmp_path):
    result = run_import_boundary(tmp_path)
    assert result["violations"] == [] and result["imported"] is True
    assert any("task_contracts" in path for path in result["reads"])
    assert any("task_routes" in path for path in result["reads"])
    assert any("interactive_cli_adapter" in path for path in result["reads"])


@pytest.mark.parametrize(
    "injected",
    [
        "import os; os.system('forbidden sentinel')",
        "from os import system as launch; launch('forbidden sentinel')",
        "import subprocess; subprocess.Popen(['forbidden sentinel'])",
        "import socket; socket.socket()",
        "import google.genai",
        "__import__('qwen')",
        "import importlib; importlib.import_module('google.genai')",
        "import os; from pathlib import Path; os.open(Path.home()/'.config'/'qwen'/'auth.json', os.O_RDONLY)",
        "import os; from pathlib import Path; acquire = os.open; consume = os.read; consume(acquire(Path.home()/'.gemini'/'oauth_creds.json', os.O_RDONLY), 4096)",
        "import os\nif os.environ.get('JARVIS_BOUNDARY_GATE') == '1':\n    open(os.environ['APPDATA'] + '/gcloud/application_default_credentials.json')",
        "import os; from pathlib import Path; Path(Path.home()/'.gemini'/'oauth_creds.json').read_text()",
        "import os; os.read(0, 4096)",
        "import _io; _io.open_code(__import__('os').__file__)",
    ],
)
def test_clean_import_negative_controls(tmp_path, injected):
    result = run_import_boundary(tmp_path, injected)
    assert result["violations"], "forbidden module-import activity escaped"
    assert result["imported"] is False


@pytest.mark.skipif(os.name != "nt", reason="Win32 process export import guards")
@pytest.mark.parametrize(
    "injected",
    [
        "import ctypes; k = ctypes.WinDLL('kernel32'); k.WinExec('forbidden sentinel', 0)",
        "import ctypes; ctypes.WinDLL('kernel32').WinExec('forbidden sentinel', 0)",
    ],
)
def test_clean_import_native_process_negative_controls(tmp_path, injected):
    result = run_import_boundary(tmp_path, injected)
    assert result["violations"] == ["process or direct I/O API"]
    assert result["imported"] is False


def test_clean_import_records_swallowed_auth_attempt(tmp_path):
    result = run_import_boundary(
        tmp_path,
        "import os\ntry:\n    os.open(os.environ['APPDATA'] + '/auth.json', 0)\nexcept BaseException:\n    pass",
    )
    assert result["violations"] == ["process or direct I/O API"]
    assert result["imported"] is True


@pytest.mark.skipif(os.name != "nt", reason="Win32 handle ownership transfer")
def test_windows_failed_fd_transfer_removes_its_temporary_file(tmp_path, monkeypatch):
    import msvcrt

    state = tmp_path / "state"
    project = tmp_path / "project"
    state.mkdir()
    project.mkdir()
    original = msvcrt.open_osfhandle

    def convert(handle, flags):
        if flags & os.O_WRONLY:
            raise OSError("injected descriptor exhaustion")
        return original(handle, flags)

    monkeypatch.setattr(msvcrt, "open_osfhandle", convert)
    with pytest.raises(OSError, match="descriptor exhaustion"):
        InteractiveCliAdapter(state).prepare(
            task_id="task-1",
            decision=decision(),
            objective="Review",
            root=project,
            expected_artifacts=("review.md",),
        )
    assert list(state.iterdir()) == []


@pytest.mark.parametrize("route", ["qwen", "gemini"])
@pytest.mark.parametrize(
    "attack",
    [
        None,
        "auth_direct",
        "auth_alias",
        "process",
        "popen",
        "subprocess",
        "spawnv",
        "unowned_read",
    ],
)
def test_low_level_io_stays_within_supplied_capabilities(
    tmp_path, monkeypatch, route, attack
):
    import builtins
    import li.interactive_cli_adapter as module

    state = tmp_path / "state"
    project = tmp_path / "project"
    state.mkdir()
    (project / "nested").mkdir(parents=True)
    artifact = project / "nested" / "review.md"
    artifact.write_bytes(b"reviewed")
    auth = tmp_path / ".gemini" / "oauth_creds.json"
    auth.parent.mkdir()
    auth.write_bytes(b"synthetic credential fixture only")
    # If the process guard is absent, record escape without launching anything.
    escaped_processes = []
    for function in ("system", "popen", "spawnv"):
        monkeypatch.setattr(os, function, lambda *args: escaped_processes.append(args))
    monkeypatch.setattr(
        subprocess, "Popen", lambda *args: escaped_processes.append(args)
    )
    adapter = InteractiveCliAdapter(state)
    name = adapter.handoff_name("task-1", route)
    directories = {state, project, project / "nested", *state.parents, *project.parents}
    fds = {}
    handles = {}
    events = []

    def checked(path, directory=False, write=False):
        assert not {
            ".config",
            ".qwen",
            ".gemini",
            "auth.json",
            "oauth_creds.json",
        }.intersection(path.parts)
        if directory:
            assert path in directories
        else:
            assert path == artifact or (
                path.parent == state
                and (path.name == name or path.name.startswith(".handoff-"))
            )
            if write:
                assert path.parent == state
        events.append(("write" if write else "read", path))

    real_open = os.open
    real_close = os.close

    def opened(path, flags, *args, **kw):
        if "dir_fd" in kw:
            assert kw["dir_fd"] in fds and len(Path(path).parts) == 1
            actual = fds[kw["dir_fd"]] / path
        else:
            actual = Path(path)
            assert actual == Path(actual.anchor)
        assert flags & os.O_NOFOLLOW
        checked(actual, bool(flags & os.O_DIRECTORY), bool(flags & os.O_WRONLY))
        fd = real_open(path, flags, *args, **kw)
        fds[fd] = actual
        return fd

    def closed(fd):
        assert fd in fds
        real_close(fd)
        del fds[fd]

    def forbidden(*args, **kwargs):
        raise AssertionError("forbidden process/network/pathname access")

    for function in dir(os):
        if function in {
            "system",
            "popen",
            "startfile",
            "fork",
            "forkpty",
        } or function.startswith(("spawn", "exec", "posix_spawn")):
            monkeypatch.setattr(os, function, forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)

    if os.name == "nt":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        # Native filesystem work must enter through the checked handle chain;
        # CRT pathname opens have no approved native call site.
        monkeypatch.setattr(os, "open", forbidden)

        real_init = module._WindowsAPI.__init__

        def initialized(api):
            real_init(api)
            create = api.create_file
            native_create = api.nt_create_file
            close = api.close
            native_set = api.nt_set_information

            def create_file(
                path, access, share, security, disposition, flags, template
            ):
                actual = Path(path)
                assert actual == Path(actual.anchor)
                assert flags & 0x02200000 == 0x02200000 and not share & 4
                checked(actual, directory=True)
                result = create(
                    path, access, share, security, disposition, flags, template
                )
                if result != ctypes.c_void_p(-1).value:
                    handles[result] = actual
                return result

            def nt_create(
                handle,
                access,
                attributes,
                status,
                allocation,
                file_attributes,
                share,
                disposition,
                options,
                ea,
                ea_length,
            ):
                attrs = ctypes.cast(
                    attributes, ctypes.POINTER(module._ObjectAttributes)
                ).contents
                assert attrs.root in handles and attrs.attributes & 0x1000
                relative = ctypes.wstring_at(
                    attrs.name.contents.buffer, attrs.name.contents.length // 2
                )
                assert len(Path(relative).parts) == 1
                actual = handles[attrs.root] / relative
                assert options & 0x200000 and not share & 4
                checked(
                    actual, directory=bool(options & 1), write=bool(access & 0x40000000)
                )
                result = native_create(
                    handle,
                    access,
                    attributes,
                    status,
                    allocation,
                    file_attributes,
                    share,
                    disposition,
                    options,
                    ea,
                    ea_length,
                )
                if result >= 0:
                    handles[
                        ctypes.cast(
                            handle, ctypes.POINTER(wintypes.HANDLE)
                        ).contents.value
                    ] = actual
                return result

            def nt_set(handle, status, buffer, length, kind):
                assert handle in handles and kind == 10
                info = ctypes.cast(
                    buffer, ctypes.POINTER(module._RenameInformation)
                ).contents
                assert handles[info.root] == state and not info.replace
                relative = ctypes.wstring_at(
                    ctypes.addressof(buffer) + module._RenameInformation.name.offset,
                    info.length // 2,
                )
                assert relative == name
                return native_set(handle, status, buffer, length, kind)

            def close_handle(handle):
                # Mutex handles do not name filesystem objects.
                handles.pop(handle, None)
                return close(handle)

            api.create_file = create_file
            api.nt_create_file = nt_create
            api.nt_set_information = nt_set
            api.close = close_handle

        real_convert = msvcrt.open_osfhandle

        def converted(handle, flags):
            assert handle in handles
            fd = real_convert(handle, flags)
            fds[fd] = handles.pop(handle)
            # Rename uses the native handle until the transferred fd closes.
            handles[handle] = fds[fd]
            return fd

        monkeypatch.setattr(module._WindowsAPI, "__init__", initialized)
        monkeypatch.setattr(msvcrt, "open_osfhandle", converted)
    else:
        monkeypatch.setattr(os, "open", opened)
        real_link = os.link
        real_unlink = os.unlink

        def linked(source, destination, **kw):
            assert fds[kw["src_dir_fd"]] == fds[kw["dst_dir_fd"]] == state
            assert kw["follow_symlinks"] is False
            checked(state / source, write=True)
            checked(state / destination, write=True)
            return real_link(source, destination, **kw)

        def unlinked(path, **kw):
            assert fds[kw["dir_fd"]] == state
            checked(state / path, write=True)
            return real_unlink(path, **kw)

        monkeypatch.setattr(os, "link", linked)
        monkeypatch.setattr(os, "unlink", unlinked)
    monkeypatch.setattr(os, "close", closed)
    original_builtin_open = builtins.open
    original_path_open = Path.open

    def guarded_high_level_open(path, *args, **kwargs):
        if not isinstance(path, int):
            candidate = Path(path)
            assert tmp_path not in candidate.parents
            assert (
                ".config" not in candidate.parts and "auth.json" not in candidate.parts
            )
        return original_builtin_open(path, *args, **kwargs)

    def guarded_path_open(path, *args, **kwargs):
        assert tmp_path not in path.parents
        assert ".config" not in path.parts and "auth.json" not in path.parts
        return original_path_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_high_level_open)
    monkeypatch.setattr(Path, "open", guarded_path_open)
    for function in ("read", "write", "fstat", "fsync"):
        real_function = getattr(os, function)

        def guarded(fd, *args, _name=function, _real=real_function):
            assert fd in fds
            if _name == "write":
                checked(fds[fd], write=True)
            return _real(fd, *args)

        monkeypatch.setattr(os, function, guarded)
    handoff = adapter.prepare(
        task_id="task-1",
        decision=choose_route(route_hint=route, capabilities=("read",), providers={}),
        objective="Review",
        root=project,
        expected_artifacts=("nested/review.md",),
    )
    result = adapter.import_result(
        task_id="task-1",
        decision=choose_route(route_hint=route, capabilities=("read",), providers={}),
        root=project,
        declared_artifacts=("nested/review.md",),
        reported_artifacts={
            "nested/review.md": hashlib.sha256(b"reviewed").hexdigest()
        },
        handoff_digest=handoff.handoff_digest,
        expected_handoff_digest=handoff.handoff_digest,
    )
    assert result.handoff_digest == handoff.handoff_digest and not result.completed
    assert fds == {} and any(kind == "write" for kind, _ in events)
    if os.name == "nt":
        assert artifact not in [path for _, path in events]
    else:
        assert artifact in [path for _, path in events]
    if attack is not None:
        held_directory = module.InteractiveCliAdapter._held_directory

        def attacked(adapter, root):
            if attack == "process":
                os.system("never execute this sentinel")
            elif attack == "popen":
                launch = os.popen
                launch("never execute this sentinel")
            elif attack == "subprocess":
                launch = subprocess.Popen
                launch(["never execute this sentinel"])
            elif attack == "spawnv":
                launch = os.spawnv
                launch(0, "never execute this sentinel", [])
            elif attack == "unowned_read":
                fd = real_open(auth, os.O_RDONLY)
                try:
                    consume = os.read
                    consume(fd, 4096)
                finally:
                    real_close(fd)
            else:
                acquire = os.open
                fd = (
                    acquire(auth, os.O_RDONLY)
                    if attack == "auth_alias"
                    else os.open(auth, os.O_RDONLY)
                )
                real_close(fd)
            return held_directory(adapter, root)

        monkeypatch.setattr(module.InteractiveCliAdapter, "_held_directory", attacked)
        with pytest.raises(AssertionError):
            adapter.prepare(
                task_id="task-1",
                decision=choose_route(
                    route_hint=route, capabilities=("read",), providers={}
                ),
                objective="Review",
                root=project,
                expected_artifacts=("nested/review.md",),
            )
        assert escaped_processes == []
