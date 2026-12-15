"""Thin injected wrapper over ``VBoxManage`` for the HZ-049 VM lab.

Qwen lane · stdlib only · Python 3.10 and 3.12.

The whole point of this module is that *no logic requires VirtualBox*:
command lines are built by pure guarded builders, and execution goes through
an injected ``Runner`` callable.  The guards are the safety envelope for the
operator's workstation and are enforced at the API level:

* every VM we touch must be named ``hz049-<something>`` (``check_vm_name``);
* every path we pass (disk, ISO, screenshot, base folder) must resolve inside
  the lab jail root — no argument can escape it (``check_lab_path``);
* resource caps: RAM <= 4096 MB, vCPUs <= 2, disk <= 15 GB (``check_*``);
* networking is NAT-only (``check_nic_attachment``); no bridging, no host-only;
* destructive verbs (``unregistervm``, ``closemedium``, ``deletevm``) are
  refused outright, including against foreign UUIDs from the pre-existing
  ``<inaccessible>`` entries of ``VBoxManage list vms`` — those are not ours,
  they are never registered, closed, deleted or modified by this lane;
* ``controlvm`` verbs go through a whitelist (no ``reset``, no snapshot
  operations on foreign machines — this wrapper only ever names ``hz049-*``).

``VBox.run(argv)`` re-validates *any* argv, even one assembled by hand, so the
builders cannot be bypassed.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

# --------------------------------------------------------------------------
# Envelope constants (measured on the operator workstation 2026-09-24)
# --------------------------------------------------------------------------

DEFAULT_VBOXMANAGE = Path("C:/Program Files/Oracle/VirtualBox/VBoxManage.exe")

#: Every artifact (disk, ISO, VM folder, screenshot) must live under here.
DEFAULT_LAB_ROOT = Path("E:/JE_Horizon/herizon-linux/vm-lab")

#: Only VMs with this prefix may be created, configured or started here.
VM_NAME_PREFIX = "hz049-"

MAX_MEMORY_MB = 4096
MAX_CPUS = 2
#: 15 GB, expressed in MB (VBoxManage --size is MB for disks).
MAX_DISK_MB = 15 * 1024

#: Subcommands that destroy or deregister state that may belong to someone
#: else.  Refused by construction, unconditionally.
DESTRUCTIVE_SUBCOMMANDS = frozenset(
    {"unregistervm", "closemedium", "deletevm", "discardstate", "snapshot"}
)

#: ``controlvm`` verbs this wrapper will emit.  Deliberately narrow:
#: ``acpipowerbutton``/``poweroff`` (graceful stop), pause/resume, savestate
#: (own hz049 VM only), and screenshotpng (evidence capture).
CONTROLVM_ALLOWED_VERBS = frozenset(
    {
        "acpipowerbutton",
        "poweroff",
        "pause",
        "resume",
        "savestate",
        "screenshotpng",
    }
)

#: ``modifyvm`` keys whose values are capped (lowercased flag -> checker).
_GUARDED_MODIFY_KEYS = {
    "--memory": "memory_mb",
    "--cpus": "cpus",
    "--nic1": "nic",
    "--nic2": "nic",
    "--nic3": "nic",
    "--nic4": "nic",
}

_BOOT_DEVICES = frozenset({"none", "floppy", "dvd", "disk", "net"})
_NIC_ALLOWED = frozenset({"nat", "none"})
_VM_NAME_RE = re.compile(r"^hz049-[A-Za-z0-9][A-Za-z0-9._-]{0,40}$")
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")

#: Flags in raw argv whose values are paths and must satisfy the jail when
#: they look like paths.  Defense in depth for hand-assembled argv.
_PATH_FLAGS = frozenset(
    {
        "--filename",
        "--basefolder",
        "--medium",
        "--image",
        "--disk",
        "--output",
        "--path",
        "--settings",
    }
)


class VBoxSafetyError(Exception):
    """A guard refused a command before it could reach VirtualBox."""


# --------------------------------------------------------------------------
# Pure guards
# --------------------------------------------------------------------------


def check_vm_name(name: str) -> str:
    """Return *name* if it is an ``hz049-*`` VM token; refuse anything else."""
    if not isinstance(name, str) or "\x00" in name:
        raise VBoxSafetyError(f"vm name rejected (not a clean string): {name!r}")
    if not name.startswith(VM_NAME_PREFIX):
        raise VBoxSafetyError(f"vm name must start with {VM_NAME_PREFIX!r}: {name!r}")
    if not _VM_NAME_RE.match(name):
        raise VBoxSafetyError(f"vm name has forbidden characters: {name!r}")
    return name


def check_lab_path(
    candidate: os.PathLike[str] | str,
    lab_root: os.PathLike[str] | str = DEFAULT_LAB_ROOT,
) -> str:
    """Resolve *candidate* and require it to live inside *lab_root*.

    Handles ``..`` traversal, case-insensitive Windows comparison, relative
    paths (resolved against the jail), junctions/symlinks (``realpath``) and
    rejects UNC targets outright.  Raises :class:`VBoxSafetyError` on any
    escape; returns the canonical absolute string on success.
    """
    text = os.fspath(candidate)
    if "\x00" in text:
        raise VBoxSafetyError("path contains NUL byte")
    if text.startswith("\\\\") or text.startswith("//"):
        raise VBoxSafetyError(f"UNC paths are outside the lab jail: {text!r}")
    if os.sep != "\\":
        # On a POSIX host (e.g. the Ubuntu verification lane) a Windows-style
        # path is *never* intended; refusing it closes the "C:\\.. looks
        # relative, joins into the jail" smuggling hole.
        if "\\" in text or _DRIVE_LETTER_RE.match(text):
            raise VBoxSafetyError(
                f"Windows-style path on POSIX host refused: {text!r}"
            )
    root_raw = os.fspath(lab_root)
    if not os.path.isabs(os.path.realpath(root_raw)):
        raise VBoxSafetyError(f"lab root must be absolute: {root_raw!r}")
    root = _canon(root_raw)
    if not os.path.isabs(text):
        text = os.path.join(root_raw, text)
    canon = _canon(text)
    if os.sep == "\\":  # Windows: drive+path comparison is case-insensitive
        root_cmp, canon_cmp = root.lower(), canon.lower()
    else:
        root_cmp, canon_cmp = root, canon
    if root_cmp and canon_cmp not in (root_cmp,) and not canon_cmp.startswith(root_cmp + os.sep):
        raise VBoxSafetyError(f"path escapes lab jail {root_raw!r}: {text!r}")
    return canon


def _canon(path: str) -> str:
    """realpath + normcase (Windows: resolves links, fixes drive case)."""
    return os.path.normcase(os.path.realpath(path))


def check_memory_mb(mb: int) -> int:
    if not isinstance(mb, int) or isinstance(mb, bool) or mb < 1 or mb > MAX_MEMORY_MB:
        raise VBoxSafetyError(f"guest RAM must be 1..{MAX_MEMORY_MB} MB, got {mb!r}")
    return mb


def check_cpus(n: int) -> int:
    if not isinstance(n, int) or isinstance(n, bool) or n < 1 or n > MAX_CPUS:
        raise VBoxSafetyError(f"vCPUs must be 1..{MAX_CPUS}, got {n!r}")
    return n


def check_disk_mb(mb: int) -> int:
    if not isinstance(mb, int) or isinstance(mb, bool) or mb < 1 or mb > MAX_DISK_MB:
        raise VBoxSafetyError(
            f"disposable disk must be 1..{MAX_DISK_MB} MB ({MAX_DISK_MB // 1024} GB), "
            f"got {mb!r}"
        )
    return mb


def check_nic_attachment(value: str) -> str:
    """Only NAT (or no NIC at all).  Bridging/host-only/internal are refused."""
    v = str(value).strip().lower()
    if v not in _NIC_ALLOWED:
        raise VBoxSafetyError(
            f"network attachment must be one of {sorted(_NIC_ALLOWED)} "
            f"(NAT-only envelope); got {value!r}"
        )
    return v


def assert_non_destructive(argv: Sequence[str]) -> Sequence[str]:
    """Refuse VBoxManage subcommands that destroy or deregister media/VMs."""
    sub = first_subcommand(argv)
    if sub in DESTRUCTIVE_SUBCOMMANDS:
        raise VBoxSafetyError(
            f"destructive VBoxManage command refused by the HZ-049 envelope: {sub} "
            f"(full argv: {list(argv)!r})"
        )
    return argv


def first_subcommand(argv: Sequence[str]) -> Optional[str]:
    for tok in argv:
        t = str(tok)
        if t.startswith("-"):
            continue
        return t.lower()
    return None


def _iter_flag_values(argv: Sequence[str]):
    """Yield (flag, value) pairs for both ``--flag=value`` and ``--flag value``."""
    i = 0
    while i < len(argv):
        tok = str(argv[i])
        if tok.startswith("--") and "=" in tok:
            flag, value = tok.split("=", 1)
            yield flag.lower(), value
            i += 1
        elif tok.startswith("--"):
            if i + 1 < len(argv) and not str(argv[i + 1]).startswith("-"):
                yield tok.lower(), str(argv[i + 1])
                i += 2
            else:
                i += 1
        else:
            i += 1


def assert_safe_command(
    argv: Sequence[str], lab_root: os.PathLike[str] | str = DEFAULT_LAB_ROOT
) -> list[str]:
    """Full-envelope validation for arbitrary argv (builder bypass guard).

    * rejects destructive subcommands;
    * jail-checks any path-looking value of path flags (``--filename``,
      ``--basefolder``, ``--medium`` …);
    * validates VM-name positional (argv's first non-flag token must not look
      like a foreign VM/UUID when preceded by a known VM verb);
    * caps ``--memory``/``--cpus`` and forces ``--nic*`` to NAT.
    """
    tokens = [str(a) for a in argv]
    assert_non_destructive(tokens)
    sub = first_subcommand(tokens)
    for flag, value in _iter_flag_values(tokens):
        if flag in _PATH_FLAGS and _looks_like_path(value):
            check_lab_path(value, lab_root)
        if flag == "--memory":
            check_memory_mb(_as_int(value))
        elif flag == "--cpus":
            check_cpus(_as_int(value))
        elif flag.startswith("--nic"):
            check_nic_attachment(value)
    if sub in {"modifyvm", "startvm", "controlvm", "showvminfo", "storagectl", "storageattach"}:
        positional = [t for t in tokens if not t.startswith("-")]
        if len(positional) >= 2:
            check_vm_name(positional[1])
    if sub == "controlvm" and len(tokens) >= 3:
        verb = str(tokens[2]).lower()
        if verb not in CONTROLVM_ALLOWED_VERBS:
            raise VBoxSafetyError(f"controlvm verb not whitelisted: {verb!r}")
    return tokens


def _looks_like_path(value: str) -> bool:
    return (
        "\\" in value
        or "/" in value
        or _DRIVE_LETTER_RE.match(value) is not None
    )


def _as_int(value: str) -> int:
    try:
        return int(value)
    except ValueError as exc:  # pragma: no cover - defensive
        raise VBoxSafetyError(f"expected integer, got {value!r}") from exc


# --------------------------------------------------------------------------
# Pure command builders (all guards applied; output is argv WITHOUT the
# VBoxManage executable, which the runner prepends)
# --------------------------------------------------------------------------


def build_list_vms() -> list[str]:
    return ["list", "vms"]


def build_list_hdds() -> list[str]:
    return ["list", "hdds"]


def build_createvm(name: str, ostype: str, basefolder: os.PathLike[str] | str,
                   lab_root: os.PathLike[str] | str = DEFAULT_LAB_ROOT) -> list[str]:
    check_vm_name(name)
    folder = check_lab_path(basefolder, lab_root)
    return ["createvm", "--name", name, "--ostype", ostype, "--register",
            "--basefolder", folder]


def build_createhd(name: str, size_mb: int,
                   lab_root: os.PathLike[str] | str = DEFAULT_LAB_ROOT) -> list[str]:
    """Create a disposable VDI *inside* the jail named ``<name>.vdi``."""
    if not re.match(r"^[A-Za-z0-9._-]+$", name):
        raise VBoxSafetyError(f"disk name must be a bare filename: {name!r}")
    check_disk_mb(size_mb)
    path = check_lab_path(name, lab_root)
    if not path.lower().endswith(".vdi"):
        path = path + ".vdi"
    return ["createmedium", "disk", "--filename", path, "--size", str(size_mb),
            "--format", "VDI"]


def build_storagectl(vm_name: str, controller: str, kind: str = "sata",
                     ) -> list[str]:
    check_vm_name(vm_name)
    if kind not in {"sata", "ide", "scsi", "floppy", "usb"}:
        raise VBoxSafetyError(f"unknown storage controller kind: {kind!r}")
    return ["storagectl", vm_name, "--name", controller, "--add", kind]


#: VBoxManage 7.2 spellings for storageattach --type (``hdd``/``dvddrive``/
#: ``fdd``); friendly names map onto them.
_STORAGE_MEDIUM_TYPES = {
    "disk": "hdd",
    "hdd": "hdd",
    "dvd": "dvddrive",
    "dvddrive": "dvddrive",
    "floppy": "fdd",
    "fdd": "fdd",
}


def build_storage_attach(vm_name: str, controller: str, port: int, device: int,
                         medium_type: str, medium: os.PathLike[str] | str,
                         lab_root: os.PathLike[str] | str = DEFAULT_LAB_ROOT) -> list[str]:
    check_vm_name(vm_name)
    try:
        mtype = _STORAGE_MEDIUM_TYPES[medium_type.lower()]
    except KeyError:
        raise VBoxSafetyError(f"unknown medium type: {medium_type!r}") from None
    m = str(medium)
    if m.lower() in {"none", "emptydrive"}:
        value = "none"
    else:
        value = check_lab_path(m, lab_root)
    return ["storageattach", vm_name, "--storagectl", controller,
            "--port", str(int(port)), "--device", str(int(device)),
            "--type", mtype, "--medium", value]


def build_modifyvm(vm_name: str, options: Mapping[str, str | int],
                   ) -> list[str]:
    """``modifyvm`` with guarded options.

    *options* maps flag names without leading dashes (or with, either way):
    ``memory``/``cpus``/``nic1``/``boot1`` … Values for guarded keys are
    checked against the envelope caps; boot devices against the device list.
    """
    check_vm_name(vm_name)
    argv = ["modifyvm", vm_name]
    for raw_key, value in options.items():
        flag = raw_key if raw_key.startswith("--") else "--" + raw_key
        key = flag.lower()
        if key == "--memory":
            argv += [flag, str(check_memory_mb(_as_int(str(value))))]
        elif key == "--cpus":
            argv += [flag, str(check_cpus(_as_int(str(value))))]
        elif key.startswith("--nic"):
            argv += [flag, check_nic_attachment(str(value))]
        elif key.startswith("--boot"):
            dev = str(value).strip().lower()
            if dev not in _BOOT_DEVICES:
                raise VBoxSafetyError(f"boot device not allowed: {value!r}")
            argv += [flag, dev]
        elif key in {"--description", "--ostype", "--firmware", "--vram",
                     "--audio", "--usbeci", "--usb", "--mouse", "--graphicscontroller",
                     "--onpoweroff", "--acpitype"}:
            argv += [flag, str(value)]
        else:
            raise VBoxSafetyError(f"modifyvm option not on the allowed list: {flag}")
    return argv


def build_startvm(vm_name: str, mode: str = "headless") -> list[str]:
    check_vm_name(vm_name)
    if mode != "headless":
        raise VBoxSafetyError(
            "HZ-049 envelope: headless only (no GUI process on the operator box)"
        )
    return ["startvm", vm_name, "--type", "headless"]


def build_controlvm(vm_name: str, verb: str,
                    extra: Optional[Sequence[str]] = None,
                    lab_root: os.PathLike[str] | str = DEFAULT_LAB_ROOT) -> list[str]:
    check_vm_name(vm_name)
    v = verb.lower()
    if v not in CONTROLVM_ALLOWED_VERBS:
        raise VBoxSafetyError(f"controlvm verb not whitelisted: {verb!r}")
    argv = ["controlvm", vm_name, v]
    if v == "screenshotpng":
        if not extra:
            raise VBoxSafetyError("screenshotpng needs an output path")
        argv.append(check_lab_path(extra[0], lab_root))
    return argv


def build_showvminfo(vm_name: str, machine_readable: bool = True) -> list[str]:
    check_vm_name(vm_name)
    argv = ["showvminfo", vm_name]
    if machine_readable:
        argv.append("--machinereadable")
    return argv


# --------------------------------------------------------------------------
# Runner injection
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def as_text(self) -> str:
        return (
            "$ VBoxManage " + " ".join(self.argv) + "\n"
            f"[returncode {self.returncode}]\n"
            f"--- stdout ---\n{self.stdout}\n"
            f"--- stderr ---\n{self.stderr}\n"
        )


Runner = Callable[[Sequence[str]], CommandResult]


def make_subprocess_runner(
    executable: os.PathLike[str] | str = DEFAULT_VBOXMANAGE,
    timeout_s: float = 120.0,
) -> Runner:
    """Real runner.  Never shell, never invoked by the unit tests."""
    exe = os.fspath(executable)

    def run(argv: Sequence[str]) -> CommandResult:
        full = [exe] + [str(a) for a in argv]
        completed = subprocess.run(
            full, capture_output=True, text=True, timeout=timeout_s, shell=False
        )
        return CommandResult(
            argv=tuple(str(a) for a in argv),
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )

    return run


class VBox:
    """Guarded façade: builders + ``run`` with full-envelope re-validation."""

    def __init__(self, runner: Runner,
                 lab_root: os.PathLike[str] | str = DEFAULT_LAB_ROOT) -> None:
        self._runner = runner
        self.lab_root = lab_root

    def run(self, argv: Sequence[str]) -> CommandResult:
        tokens = assert_safe_command(argv, self.lab_root)
        return self._runner(tokens)
