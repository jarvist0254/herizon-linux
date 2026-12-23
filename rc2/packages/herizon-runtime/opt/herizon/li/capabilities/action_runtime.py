"""Concrete Windows action bindings for the authenticated local gateway.

The runtime reconstructs authority from the durable project registry and a
small fixed application list. Paths never arrive from the browser renderer.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import subprocess
from typing import Callable, Iterable, Mapping, Protocol, TYPE_CHECKING

from li.capabilities.action_service import ActionPreparationService
from li.capabilities.file_transaction_service import FileTransactionPreparationService
from li.capabilities.file_undo_service import FileUndoPreparationService
from li.capabilities.file_checkpoint_service import FileCheckpointService
from li.capabilities.file_checkpoint_vault import FileCheckpointVault
from li.capabilities.file_reconciliation_service import FileReconciliationService
from li.capabilities.file_recovery_service import FileRecoveryService
from li.capabilities.windows_bindings import BindingError, WindowsBindingRegistry
from li.file_operations import DesktopUnavailable, KnownFolderDesktop

if TYPE_CHECKING:
    from li.work_store import WorkStore


AUTHORITY_REFERENCE = "authority:gateway-bearer"
_SIGNATURE_SCHEMA = "herizon.authenticode/v1"
_SIGNATURE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$bytes = [Convert]::FromBase64String([string] $env:HERIZON_SIGNATURE_PATH_B64)
$path = [Text.Encoding]::UTF8.GetString($bytes)
$signature = Get-AuthenticodeSignature -LiteralPath $path -ErrorAction Stop
$signer = if ($null -eq $signature.SignerCertificate) { '' } else { [string] $signature.SignerCertificate.Subject }
$result = [ordered]@{
    schema_version = 'herizon.authenticode/v1'
    status = if ([string] $signature.Status -eq 'Valid') { 'valid' } else { 'invalid' }
    signer = $signer
}
[Console]::Out.Write(($result | ConvertTo-Json -Compress))
"""
_APPX_NOTEPAD_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$package = Get-AppxPackage -Name Microsoft.WindowsNotepad -ErrorAction Stop |
    Where-Object { $_.Status -eq 'Ok' } |
    Sort-Object Version -Descending |
    Select-Object -First 1
if ($null -eq $package) { throw 'Active Notepad package is unavailable' }
$result = [ordered]@{
    schema_version = 'herizon.appx-binding/v1'
    status = 'observed'
    install_location = [string] $package.InstallLocation
}
[Console]::Out.Write(($result | ConvertTo-Json -Compress))
"""


class ProjectLike(Protocol):
    id: str
    name: str
    root: str


Runner = Callable[..., object]
ConversationProjectLookup = Callable[[str], tuple[bool, str | None]]


def _encoded_powershell(script: str) -> str:
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def verify_authenticode_signature(
    path: Path,
    *,
    runner: Runner = subprocess.run,
    powershell_path: Path | None = None,
) -> dict[str, str]:
    executable = Path(path).resolve(strict=True)
    if not executable.is_file() or executable.suffix.lower() != ".exe":
        raise BindingError("Authenticode verification requires an existing .exe")
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell = powershell_path or (
        system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    )
    environment = {
        key: value
        for key in ("SystemRoot", "WINDIR", "TEMP", "TMP")
        if (value := os.environ.get(key))
    }
    environment["HERIZON_SIGNATURE_PATH_B64"] = base64.b64encode(
        str(executable).encode("utf-8")
    ).decode("ascii")
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = runner(
            [
                str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive",
                "-EncodedCommand", _encoded_powershell(_SIGNATURE_SCRIPT),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=10,
            check=False,
            shell=False,
            env=environment,
            creationflags=creation_flags,
        )
    except Exception as exc:
        raise BindingError("Authenticode signature verification failed") from exc
    if getattr(completed, "returncode", 1) != 0:
        raise BindingError("Authenticode signature verification failed")
    output = getattr(completed, "stdout", "")
    if not isinstance(output, str) or not output.strip() or len(output.encode("utf-8")) > 16_384:
        raise BindingError("Authenticode signature output is invalid")
    try:
        payload = json.loads(output)
    except (json.JSONDecodeError, TypeError, UnicodeError) as exc:
        raise BindingError("Authenticode signature output is invalid") from exc
    if (
        not isinstance(payload, dict)
        or set(payload) != {"schema_version", "status", "signer"}
        or payload.get("schema_version") != _SIGNATURE_SCHEMA
        or payload.get("status") != "valid"
        or not isinstance(payload.get("signer"), str)
        or not payload["signer"].strip()
        or len(payload["signer"]) > 1000
        or any(ord(char) < 32 or ord(char) == 127 for char in payload["signer"])
    ):
        raise BindingError("Authenticode signature was not valid")
    return {
        "status": "valid",
        "signer": payload["signer"].strip(),
        "source": "powershell.get-authenticodesignature",
    }


def resolve_active_notepad_path(
    environment: Mapping[str, str] = os.environ,
    *,
    runner: Runner = subprocess.run,
) -> Path | None:
    system_root = Path(environment.get("SystemRoot", r"C:\Windows"))
    powershell = system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    command_environment = {
        key: value for key in (
            "SystemDrive", "SystemRoot", "WINDIR", "TEMP", "TMP", "USERPROFILE",
            "LOCALAPPDATA", "APPDATA", "ProgramData",
        )
        if (value := environment.get(key))
    }
    try:
        completed = runner(
            [
                str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive",
                "-EncodedCommand", _encoded_powershell(_APPX_NOTEPAD_SCRIPT),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=10,
            check=False,
            shell=False,
            env=command_environment,
            cwd=str(system_root),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return None
    if getattr(completed, "returncode", 1) != 0:
        return None
    output = getattr(completed, "stdout", "")
    if not isinstance(output, str) or len(output.encode("utf-8")) > 16_384:
        return None
    try:
        payload = json.loads(output)
    except (json.JSONDecodeError, TypeError, UnicodeError):
        return None
    if (
        not isinstance(payload, dict)
        or set(payload) != {"schema_version", "status", "install_location"}
        or payload.get("schema_version") != "herizon.appx-binding/v1"
        or payload.get("status") != "observed"
        or not isinstance(payload.get("install_location"), str)
    ):
        return None
    try:
        location = Path(payload["install_location"]).resolve(strict=True)
        executable = (location / "Notepad" / "Notepad.exe").resolve(strict=True)
    except OSError:
        return None
    program_files = environment.get("ProgramFiles")
    if program_files:
        try:
            executable.relative_to((Path(program_files) / "WindowsApps").resolve(strict=True))
        except (OSError, ValueError):
            return None
    return executable if executable.is_file() else None


def _candidate_applications(
    environment: Mapping[str, str],
    *,
    active_notepad_path: Path | None,
) -> tuple[dict[str, object], ...]:
    system_root = Path(environment.get("SystemRoot", r"C:\Windows"))
    program_files = Path(environment["ProgramFiles"]) if environment.get("ProgramFiles") else None
    program_files_x86 = (
        Path(environment["ProgramFiles(x86)"])
        if environment.get("ProgramFiles(x86)") else None
    )
    notepad_path = active_notepad_path or system_root / "System32" / "notepad.exe"
    candidates = [
        {
            "app_id": "windows.notepad",
            "name": "Windows Notepad",
            "path": notepad_path,
            "extensions": (".csv", ".ini", ".json", ".log", ".md", ".txt"),
            "processes": ("notepad.exe",),
            "provenance": (
                "signed.windows-app-package"
                if notepad_path != system_root / "System32" / "notepad.exe"
                else "fixed.windows-system32"
            ),
        },
    ]
    if program_files is not None:
        candidates.extend(({
            "app_id": "windows.notepad-plus-plus",
            "name": "Notepad++",
            "path": program_files / "Notepad++" / "notepad++.exe",
            "extensions": (".csv", ".ini", ".json", ".log", ".md", ".py", ".txt"),
            "processes": ("notepad++.exe",),
            "provenance": "fixed.program-files",
        }, {
            "app_id": "windows.adobe-acrobat",
            "name": "Adobe Acrobat",
            "path": program_files / "Adobe" / "Acrobat DC" / "Acrobat" / "Acrobat.exe",
            "extensions": (".pdf",),
            "processes": ("Acrobat.exe", "AcroRd32.exe"),
            "provenance": "fixed.program-files",
        }))
    if program_files_x86 is not None:
        candidates.append({
            "app_id": "windows.adobe-reader",
            "name": "Adobe Acrobat Reader",
            "path": program_files_x86 / "Adobe" / "Acrobat Reader DC" / "Reader" / "AcroRd32.exe",
            "extensions": (".pdf",),
            "processes": ("AcroRd32.exe",),
            "provenance": "fixed.program-files-x86",
        })
    return tuple(candidates)


def build_windows_binding_registry(
    *,
    projects: Iterable[ProjectLike],
    signature_verifier=verify_authenticode_signature,
    environment: Mapping[str, str] = os.environ,
    packaged_notepad_resolver=resolve_active_notepad_path,
    desktop_resolver: Callable[[], Path] | None = None,
) -> WindowsBindingRegistry:
    registry = WindowsBindingRegistry(signature_verifier=signature_verifier)
    for project in projects:
        try:
            registry.register_root(
                root_id=project.id, name=project.name, native_path=Path(project.root)
            )
        except (BindingError, OSError):
            # A stale project record is not authority. Other current projects
            # remain usable and the stale one is absent from public inventory.
            continue
    try:
        desktop = Path(
            desktop_resolver() if desktop_resolver is not None
            else KnownFolderDesktop().desktop()
        )
        if desktop.is_dir():
            registry.register_root(
                root_id="known-folder:desktop",
                name="Desktop",
                native_path=desktop,
            )
    except (BindingError, DesktopUnavailable, OSError, ValueError):
        pass
    try:
        active_notepad_path = packaged_notepad_resolver(environment)
    except Exception:
        active_notepad_path = None
    for candidate in _candidate_applications(
        environment, active_notepad_path=active_notepad_path
    ):
        path = candidate["path"]
        if not isinstance(path, Path) or not path.is_file():
            continue
        try:
            registry.register_application(
                app_id=str(candidate["app_id"]),
                name=str(candidate["name"]),
                executable_path=path,
                supported_extensions=tuple(candidate["extensions"]),
                expected_process_names=tuple(candidate["processes"]),
                installed="OBSERVED",
                callable="OBSERVED",
                tested="NOT_CHECKED",
                provenance=str(candidate["provenance"]),
            )
        except (BindingError, OSError):
            continue
    return registry


class WindowsActionRuntime:
    """Own one registry and preparation service for a gateway process."""

    def __init__(
        self,
        *,
        store: WorkStore,
        bindings: WindowsBindingRegistry,
        conversation_project_lookup: ConversationProjectLookup,
    ):
        self.store = store
        self.bindings = bindings
        self.conversation_project_lookup = conversation_project_lookup
        self.service = ActionPreparationService(
            store=store,
            bindings=bindings,
            authority_validator=self.authority_validator,
        )
        self.file_transactions = FileTransactionPreparationService(
            store=store,
            bindings=bindings,
            authority_validator=self.authority_validator,
        )
        self.file_undos = FileUndoPreparationService(
            store=store,
            bindings=bindings,
            authority_validator=self.authority_validator,
        )
        self.file_checkpoints = FileCheckpointService(
            store=store,
            vault=FileCheckpointVault(
                (store.path.parent / "file_transaction_checkpoints").resolve()
            ),
        )
        self.file_reconciliation = FileReconciliationService(
            store=store,
            bindings=bindings,
            authority_validator=self.authority_validator,
        )
        self.file_recovery = FileRecoveryService(
            store=store,
            bindings=bindings,
            authority_validator=self.authority_validator,
            checkpoint_service=self.file_checkpoints,
        )

    def authority_validator(
        self,
        *,
        reference: str,
        requester_kind: str,
        requester_id: str,
        conversation_id: str,
        project_id: str,
    ) -> bool:
        if (
            reference != AUTHORITY_REFERENCE
            or requester_kind != "operator_ui"
            or requester_id != "desktop-main"
            or not isinstance(conversation_id, str)
            or not conversation_id
            or not self.bindings.has_root(project_id)
        ):
            return False
        try:
            exists, conversation_project_id = self.conversation_project_lookup(
                conversation_id
            )
        except Exception:
            return False
        if not exists:
            return False
        return (
            project_id == "known-folder:desktop"
            or conversation_project_id == project_id
        )

    def inventory(self) -> dict[str, object]:
        return self.bindings.public_inventory()

    def select(self, *, root_id: str, document_ref: str) -> dict[str, object]:
        selection = self.bindings.select_file(
            root_id=root_id, document_ref=document_ref
        )
        return {
            "selection": selection.to_public_dict(),
            "applications": self.bindings.compatible_applications(selection.selection_id),
        }


__all__ = [
    "AUTHORITY_REFERENCE",
    "WindowsActionRuntime",
    "build_windows_binding_registry",
    "resolve_active_notepad_path",
    "verify_authenticode_signature",
]
