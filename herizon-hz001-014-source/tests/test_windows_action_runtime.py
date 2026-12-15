import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from li.capabilities.action_runtime import (
    WindowsActionRuntime,
    build_windows_binding_registry,
    resolve_active_notepad_path,
    verify_authenticode_signature,
)
from li.capabilities.windows_bindings import BindingError
from li.work_store import WorkStore


class Result:
    def __init__(self, *, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_authenticode_verifier_uses_fixed_encoded_script_and_environment_data(tmp_path):
    executable = tmp_path / "Editor & safe.exe"
    executable.write_bytes(b"fixture")
    calls = []

    def run(args, **options):
        calls.append((args, options))
        return Result(stdout=json.dumps({
            "schema_version": "herizon.authenticode/v1",
            "status": "valid",
            "signer": "CN=Fixture Publisher",
        }))

    result = verify_authenticode_signature(
        executable,
        runner=run,
        powershell_path=Path("C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"),
    )

    assert result == {
        "status": "valid",
        "signer": "CN=Fixture Publisher",
        "source": "powershell.get-authenticodesignature",
    }
    args, options = calls[0]
    assert "-EncodedCommand" in args
    assert str(executable) not in json.dumps(args)
    decoded = base64.b64decode(options["env"]["HERIZON_SIGNATURE_PATH_B64"]).decode("utf-8")
    assert decoded == str(executable.resolve())
    assert options["shell"] is False
    assert options["timeout"] == 10


@pytest.mark.parametrize(
    "result",
    [
        Result(returncode=1, stderr="failure"),
        Result(stdout="not json"),
        Result(stdout=json.dumps({
            "schema_version": "herizon.authenticode/v1",
            "status": "invalid",
            "signer": "Unknown",
        })),
        Result(stdout=json.dumps({
            "schema_version": "herizon.authenticode/v1",
            "status": "valid",
            "signer": "Fixture",
            "path": "C:/leak",
        })),
    ],
)
def test_authenticode_verifier_fails_closed_on_unproved_or_extra_output(tmp_path, result):
    executable = tmp_path / "Editor.exe"
    executable.write_bytes(b"fixture")
    with pytest.raises(BindingError, match="signature|Authenticode"):
        verify_authenticode_signature(executable, runner=lambda *args, **kwargs: result)


def test_runtime_registers_project_roots_and_only_verified_fixed_apps(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    windows = tmp_path / "Windows"
    notepad = windows / "System32" / "notepad.exe"
    notepad.parent.mkdir(parents=True)
    notepad.write_bytes(b"notepad")
    program_files = tmp_path / "Program Files"
    adobe = program_files / "Adobe" / "Acrobat DC" / "Acrobat" / "Acrobat.exe"
    adobe.parent.mkdir(parents=True)
    adobe.write_bytes(b"adobe")

    registry = build_windows_binding_registry(
        projects=[SimpleNamespace(id="project-01", name="Project One", root=str(project_root))],
        signature_verifier=lambda path: {
            "status": "valid", "signer": "Fixture", "source": "fixture"
        },
        environment={"SystemRoot": str(windows), "ProgramFiles": str(program_files)},
        packaged_notepad_resolver=lambda environment: None,
        desktop_resolver=lambda: tmp_path / "missing-desktop",
    )
    inventory = registry.public_inventory()
    assert [root["root_id"] for root in inventory["roots"]] == ["project-01"]
    assert [app["app_id"] for app in inventory["applications"]] == [
        "windows.adobe-acrobat", "windows.notepad"
    ]
    assert all(app["installed"] == "OBSERVED" for app in inventory["applications"])
    assert all(app["tested"] == "NOT_CHECKED" for app in inventory["applications"])
    assert str(project_root) not in json.dumps(inventory)


def test_runtime_selection_and_authority_are_bound_to_registered_project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "proposal.txt").write_text("proposal", encoding="utf-8")
    windows = tmp_path / "Windows"
    notepad = windows / "System32" / "notepad.exe"
    notepad.parent.mkdir(parents=True)
    notepad.write_bytes(b"notepad")
    registry = build_windows_binding_registry(
        projects=[SimpleNamespace(id="project-01", name="Project One", root=str(root))],
        signature_verifier=lambda path: {
            "status": "valid", "signer": "Fixture", "source": "fixture"
        },
        environment={"SystemRoot": str(windows)},
        packaged_notepad_resolver=lambda environment: None,
        desktop_resolver=lambda: tmp_path / "missing-desktop",
    )
    runtime = WindowsActionRuntime(
        store=WorkStore(tmp_path / "work.sqlite3"),
        bindings=registry,
        conversation_project_lookup=lambda conversation_id: (
            conversation_id == "conversation-01", "project-01"
        ),
    )

    selected = runtime.select(root_id="project-01", document_ref="proposal.txt")
    assert selected["selection"]["document_ref"] == "proposal.txt"
    assert [app["app_id"] for app in selected["applications"]] == ["windows.notepad"]
    assert runtime.authority_validator(
        reference="authority:gateway-bearer",
        requester_kind="operator_ui",
        requester_id="desktop-main",
        conversation_id="conversation-01",
        project_id="project-01",
    ) is True
    assert runtime.authority_validator(
        reference="authority:forged",
        requester_kind="operator_ui",
        requester_id="desktop-main",
        conversation_id="conversation-01",
        project_id="project-01",
    ) is False

    for requester_kind, requester_id, conversation_id, project_id in (
        ("main_model", "qwen", "conversation-01", "project-01"),
        ("team_member", "member-01", "conversation-01", "project-01"),
        ("operator_ui", "forged-window", "conversation-01", "project-01"),
        ("operator_ui", "desktop-main", "missing", "project-01"),
        ("operator_ui", "desktop-main", "conversation-01", "other-project"),
    ):
        assert runtime.authority_validator(
            reference="authority:gateway-bearer",
            requester_kind=requester_kind,
            requester_id=requester_id,
            conversation_id=conversation_id,
            project_id=project_id,
        ) is False


def test_runtime_registers_the_observed_desktop_known_folder(tmp_path):
    redirected = tmp_path / "OneDrive - Example"
    desktop = redirected / "Work Surface"
    desktop.mkdir(parents=True)
    profile = tmp_path / "profile"
    (profile / "Desktop").mkdir(parents=True)
    windows = tmp_path / "Windows"
    notepad = windows / "System32" / "notepad.exe"
    notepad.parent.mkdir(parents=True)
    notepad.write_bytes(b"notepad")
    registry = build_windows_binding_registry(
        projects=[],
        signature_verifier=lambda path: {
            "status": "valid", "signer": "Fixture", "source": "fixture"
        },
        environment={"SystemRoot": str(windows), "USERPROFILE": str(profile)},
        packaged_notepad_resolver=lambda environment: None,
        desktop_resolver=lambda: desktop,
    )
    assert [root["root_id"] for root in registry.public_inventory()["roots"]] == [
        "known-folder:desktop"
    ]


def test_packaged_notepad_probe_has_complete_windows_cache_environment_and_safe_cwd(tmp_path):
    windows = tmp_path / "Windows"
    powershell = windows / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    powershell.parent.mkdir(parents=True)
    powershell.write_bytes(b"powershell")
    program_files = tmp_path / "Program Files"
    install = program_files / "WindowsApps" / "Microsoft.WindowsNotepad_fixture"
    executable = install / "Notepad" / "Notepad.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"notepad")
    calls = []

    def run(args, **options):
        calls.append((args, options))
        return Result(stdout=json.dumps({
            "schema_version": "herizon.appx-binding/v1",
            "status": "observed",
            "install_location": str(install),
        }))

    environment = {
        "SystemDrive": "C:",
        "SystemRoot": str(windows),
        "ProgramFiles": str(program_files),
        "ProgramData": str(tmp_path / "ProgramData"),
    }
    assert resolve_active_notepad_path(environment, runner=run) == executable.resolve()
    _, options = calls[0]
    assert options["env"]["SystemDrive"] == "C:"
    assert options["env"]["ProgramData"] == str(tmp_path / "ProgramData")
    assert options["cwd"] == str(windows)


def test_runtime_prefers_the_signed_packaged_notepad_runtime_when_present(tmp_path):
    windows = tmp_path / "Windows"
    system_notepad = windows / "System32" / "notepad.exe"
    system_notepad.parent.mkdir(parents=True)
    system_notepad.write_bytes(b"system proxy")
    program_files = tmp_path / "Program Files"
    packaged = (
        program_files / "WindowsApps"
        / "Microsoft.WindowsNotepad_11.2606.15.0_x64__8wekyb3d8bbwe"
        / "Notepad" / "Notepad.exe"
    )
    packaged.parent.mkdir(parents=True)
    packaged.write_bytes(b"packaged runtime")
    registry = build_windows_binding_registry(
        projects=[],
        signature_verifier=lambda path: {
            "status": "valid", "signer": "Fixture", "source": "fixture"
        },
        environment={"SystemRoot": str(windows), "ProgramFiles": str(program_files)},
        packaged_notepad_resolver=lambda environment: packaged,
        desktop_resolver=lambda: tmp_path / "missing-desktop",
    )
    app = next(
        item for item in registry.public_inventory()["applications"]
        if item["app_id"] == "windows.notepad"
    )
    assert app["executable_sha256"] != __import__("hashlib").sha256(b"system proxy").hexdigest()
    assert app["provenance"] == "signed.windows-app-package"
