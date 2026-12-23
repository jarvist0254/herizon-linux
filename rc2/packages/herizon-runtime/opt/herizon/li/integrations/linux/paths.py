"""OS-neutral root authority and path screening (HZ-045).

ARCHITECTURE §13 requires a host-specific assumption to stay inside a host adapter.
Two assumptions were measured in the code this module ports, and both are refused
here:

* ``li/local_retrieval.py:21-23`` rewrites ``^([A-Za-z]):\\\\`` to ``/mnt/<drive>/``.
  That is a **WSL-only** rule living in shared code.  Measured on this repository's
  Windows interpreter it still fires and produces ``\\mnt\\c\\Users\\me\\notes.md`` on
  a machine with no WSL mount at all; measured on the Linux interpreter the
  forward-slash spelling ``C:/Users/me/notes.md`` is *not* translated and degrades to
  a path relative to the current directory.  A drive letter is therefore never
  rewritten here: it is classified, and anything that needs a native root refuses it.
* ``li/work_store.py:114-125`` ``explicit_root`` and ``li/projects.py:44-59``
  ``canonical_project_root`` apply the same ``/mnt`` translation from ``os.name``.
  :func:`canonical_root` keeps their injectable-``platform`` signature shape but
  returns a :class:`RootAuthority` instead of silently re-spelling a path.

The rule this module enforces: **a host mount is a different authority, not a
different spelling of the same authority.**  ``/mnt/e/...`` is what a Linux guest sees
of a filesystem owned by another OS, so it classifies as :data:`ROOT_HOST_MOUNT` and
:func:`require_native_root` refuses it.  A suite running from ``/mnt/e`` therefore
cannot certify "native Linux" from that run -- which is the trap
``docs/superpowers/plans/2026-09-13-hz045-workstore-history-design.md`` names
("WSL app success is not distro/ISO readiness").

Screening normalises **both** path grammars into one canonical slash form before
matching, because the measured behaviour of the legacy ``_eligible`` leaves real
secret stores indexable on both interpreters -- see :data:`MEASURED_LEGACY_HOLES`.
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import Iterable

from li.hz.availability import OWNER_PLATFORM, AvailabilityState, CapabilityFault

# --------------------------------------------------------------------------- #
# Root classes                                                                 #
# --------------------------------------------------------------------------- #

ROOT_NATIVE = "native"
ROOT_HOST_MOUNT = "host_mount"
ROOT_UNC = "unc"
ROOT_DRIVE = "drive"
#: The complete answer type of :func:`classify_root`.  There is no fifth value.
ROOT_CLASSES: tuple[str, ...] = (ROOT_NATIVE, ROOT_HOST_MOUNT, ROOT_UNC, ROOT_DRIVE)

#: ``/mnt/<single drive letter>`` is the WSL drive-mount grammar.  ``/mnt/data`` is an
#: ordinary native mount point and must not be swept into the same class.
_HOST_MOUNT_RE = re.compile(r"^/mnt/[A-Za-z](?:/|$)")
#: ``/mnt/wsl`` is the WSL-internal cross-distro share: native to no single distro.
_WSL_SHARE_RE = re.compile(r"^/mnt/wsl(?:/|$)")
_DRIVE_RE = re.compile(r"^[A-Za-z]:[/\\]")
_DRIVE_ONLY_RE = re.compile(r"^[A-Za-z]:")
_UNC_RE = re.compile(r"^[\\/]{2}[^\\/]+")
_WSL_UNC_SERVERS: frozenset[str] = frozenset({"wsl$", "wsl.localhost"})
_CONTROL_IN_PATH = re.compile(r"[\x00-\x1f\x7f]")

NATIVE_ROOT_REQUIRED_CODE = "NATIVE_ROOT_REQUIRED"
HOST_MOUNT_AUTHORITY_CODE = "HOST_MOUNT_AUTHORITY"
REMOTE_ROOT_AUTHORITY_CODE = "REMOTE_ROOT_AUTHORITY"
WINDOWS_VOLUME_AUTHORITY_CODE = "WINDOWS_VOLUME_AUTHORITY"
ROOT_AUTHORITY_NEXT_ACTION = "paths.grant_native_root"


class RootAuthorityError(ValueError):
    """The supplied string cannot hold authority at all (relative, empty, control)."""


@dataclass(frozen=True)
class RootAuthority:
    """What a path *is*, as grammar -- independent of which OS happens to be running."""

    path: str
    cls: str
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path.strip():
            raise RootAuthorityError("path is required")
        if self.cls not in ROOT_CLASSES:
            raise ValueError(f"cls must be one of {list(ROOT_CLASSES)}")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason is required")

    # -- one predicate per class, so a caller cannot string-compare wrongly --- #

    @property
    def native(self) -> bool:
        return self.cls == ROOT_NATIVE

    @property
    def host_mount(self) -> bool:
        return self.cls == ROOT_HOST_MOUNT

    @property
    def unc(self) -> bool:
        return self.cls == ROOT_UNC

    @property
    def drive(self) -> bool:
        return self.cls == ROOT_DRIVE

    @property
    def crosses_host_boundary(self) -> bool:
        """True when the bytes on disk are owned by something other than this OS."""
        return self.cls in (ROOT_HOST_MOUNT, ROOT_UNC)

    def is_local_for(self, os_name: str) -> bool:
        """Whether this grammar names a root local to the given ``os.name`` value."""
        key = (os_name or "").strip().lower()
        if key == "posix":
            return self.cls == ROOT_NATIVE
        if key == "nt":
            return self.cls == ROOT_DRIVE
        return False

    def fault(
        self, capability: str, *, next_action: str = ROOT_AUTHORITY_NEXT_ACTION
    ) -> CapabilityFault | None:
        """``None`` for a native root, else the structured refusal for this class."""
        if self.native:
            return None
        if self.host_mount:
            code = HOST_MOUNT_AUTHORITY_CODE
            reason = (
                self.path + " is a host-owned mount seen from this guest, not a native root"
            )
        elif self.unc:
            code = REMOTE_ROOT_AUTHORITY_CODE
            reason = self.path + " is a remote share root"
        else:
            code = WINDOWS_VOLUME_AUTHORITY_CODE
            reason = self.path + " carries a drive-letter authority"
        return CapabilityFault(
            state=AvailabilityState.UNAVAILABLE,
            capability=capability,
            code=code,
            reason=reason,
            owner=OWNER_PLATFORM,
            next_action=next_action,
            message=(
                "That location belongs to a different system, so this action "
                "cannot run there."
            ),
            evidence_refs=(self.path,),
        )


def _normalize(text: str) -> str:
    cleaned = text.strip()
    while len(cleaned) > 1 and cleaned[-1] in "/\\" and not _DRIVE_RE.match(cleaned):
        trimmed = cleaned[:-1]
        if re.match(r"^[\\/]{2}$", trimmed) or _DRIVE_ONLY_RE.match(trimmed):
            break
        cleaned = trimmed
    return cleaned


def classify_root(path: str) -> str:
    """Return exactly one of :data:`ROOT_CLASSES` for an absolute root.

    Raises :class:`RootAuthorityError` for a string that cannot hold authority: empty,
    control characters, a relative path, a drive-relative ``C:foo``, or a
    single-backslash current-drive root -- the spelling ``docs/HZ045_CONTRACT.md`` §2
    already refuses.
    """
    if not isinstance(path, str):
        raise RootAuthorityError("a root must be a string")
    if _CONTROL_IN_PATH.search(path):
        raise RootAuthorityError("a root may not contain control characters")
    text = _normalize(path)
    if not text:
        raise RootAuthorityError("a root may not be empty")
    if _DRIVE_ONLY_RE.match(text):
        if not _DRIVE_RE.match(text):
            raise RootAuthorityError("a drive root must be absolute")
        return ROOT_DRIVE
    if text[:2] in ("//", "\\\\"):
        if not re.match(r"^[\\/]{2}[^\\/]+", text):
            raise RootAuthorityError("a unc root must name a server")
        return ROOT_UNC
    if text in ("/", "\\"):
        if text == "/":
            return ROOT_NATIVE
        raise RootAuthorityError("a single leading separator is a current-drive root")
    if text[0] != "/":
        if "\\" in text:
            raise RootAuthorityError("a backslash-anchored path needs a drive or unc prefix")
        raise RootAuthorityError("a root must be absolute")
    if _WSL_SHARE_RE.match(text) or _HOST_MOUNT_RE.match(text):
        return ROOT_HOST_MOUNT
    if len(text) > 1 and text[1] == "/":
        raise RootAuthorityError("a posix root may not repeat its separator")
    return ROOT_NATIVE


def root_authority(path: str) -> RootAuthority:
    """The classified form of :func:`classify_root`, with the reason attached."""
    cls = classify_root(path)
    reasons = {
        ROOT_NATIVE: "a native root of this operating system",
        ROOT_HOST_MOUNT: "a host drive mounted into this guest",
        ROOT_UNC: "a remote share root",
        ROOT_DRIVE: "a drive-letter root",
    }
    return RootAuthority(path=_normalize(path), cls=cls, reason=reasons[cls])


def require_native_root(
    path: str, *, capability: str = "linux.native_root"
) -> CapabilityFault | None:
    """``None`` only for a native root; every other authority gets a refusal."""
    return root_authority(path).fault(capability)


def is_host_mount(path: str) -> bool:
    try:
        return classify_root(path) == ROOT_HOST_MOUNT
    except RootAuthorityError:
        return False


def is_wsl_unc(path: str) -> bool:
    """``\\\\wsl$\\...`` / ``\\\\wsl.localhost\\...`` -- the same mount seen from Windows."""
    text = _normalize(path).lower()
    if text[:2] not in ("//", "\\\\"):
        return False
    head = re.split(r"[\\/]", text[2:], maxsplit=1)[0]
    return head in _WSL_UNC_SERVERS


def canonical_root(path: str, *, platform: str | None = None) -> RootAuthority:
    """Port of ``li/projects.py`` ``canonical_project_root(value, *, platform=None)``.

    Same injectable-``platform`` signature shape, no ``/mnt`` rewrite: the authority is
    reported, never re-spelled, so a caller cannot mistake a host mount for a native
    root.  :meth:`RootAuthority.is_local_for` is the question the caller must answer.
    """
    authority = root_authority(path)
    if platform is not None and not authority.is_local_for(platform):
        # The classification is unchanged: a foreign grammar does not become native
        # because the caller named the platform it is foreign *to*.
        return authority
    return authority


def host_mount_view(path: str) -> tuple[RootAuthority, str | None]:
    """``(authority, wsl_view)`` -- the only place the ``/mnt/<drive>`` idea lives.

    It is returned *beside* the classification so a caller cannot consume the
    translation without also seeing that it crossed a host boundary.
    """
    authority = root_authority(path)
    if not authority.drive:
        return authority, None
    spelling = authority.path.replace("/", "\\")
    drive = spelling[0].lower()
    remainder = spelling[3:].replace("\\", "/").strip("/")
    view = posixpath.join("/mnt", drive, remainder) if remainder else "/mnt/" + drive
    return authority, view


# --------------------------------------------------------------------------- #
# Retrieval port: secret screening (``li/local_retrieval.py`` ``_eligible``)    #
# --------------------------------------------------------------------------- #

#: Directory tokens screened in **either** grammar, matched as whole segment runs.
#: The first group is what the legacy ``_eligible`` already knew; the rest is the
#: measured hole (see :data:`MEASURED_LEGACY_HOLES`).
SCREENED_DIRECTORY_TOKENS: frozenset[str] = frozenset(
    {
        ".ssh",
        ".gnupg",
        ".aws",
        ".azure",
        ".gcloud",
        ".kube",
        ".docker",
        ".config/gh",
        ".config/clash",
        ".config/pip",
        ".mozilla",
        ".thunderbird",
        ".local/share/keyrings",
        ".netrc",
        ".pip",
        "appdata",
        "program files",
        "windows",
        "winnt",
        "secrets",
        "credentials",
        "wallet",
        "keyrings",
        "system-connections",
        "networkmanager",
        "secret service",
        "pgdata",
        "serverkeys",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "shadow",
    }
)

#: Filename stems that always screen out.  Matched as a whole delimited segment of
#: the basename (or that segment plus a plural "s"), never as a bare substring:
#: substring matching would refuse ``tokenizer.md`` and ``monkey.csv`` while still
#: missing nothing real, and a screen that over-blocks teaching material is a screen
#: people turn off.
SCREENED_NAME_TOKENS: frozenset[str] = frozenset(
    {
        "token",
        "secret",
        "password",
        "passwd",
        "credential",
        "key",
        "keyring",
        "apikey",
        "api_key",
        "private_key",
        "access_key",
        "session_key",
        "bearer",
        "authorization",
        "hba",
        "keystore",
        "pfx",
        "p12",
        "jwk",
        "otp",
        "kubeconfig",
    }
)
_NAME_SEGMENT_SPLIT = re.compile(r"[^a-z0-9]+")

#: Extensions the local index may read.  ``.ps1`` is kept from the legacy set because
#: screening is about secrets, not about which OS a script targets.
TEXT_SUFFIXES: frozenset[str] = frozenset(
    {".md", ".txt", ".py", ".ps1", ".json", ".yaml", ".yml", ".csv"}
)

_DOTENV_RE = re.compile(r"^\.env(\..+)?$")

#: Inputs for which the legacy ``li.local_retrieval._eligible`` returned ``True`` on
#: BOTH the 3.10/Windows and 3.12/Linux interpreters of this repository (measured
#: 2026-09-24).  Each one is a credential store the port refuses.
MEASURED_LEGACY_HOLES: tuple[str, ...] = (
    "/home/u/.aws/config.json",
    "/home/u/.config/gh/config.yml",
    "/home/u/.docker/config.json",
    "/home/u/.mozilla/signals.json",
    "/home/u/.config/clash/proxies.yaml",
    "/home/u/.azure/azCommon.json",
    "/etc/NetworkManager/system-connections/wifi-keys.json",
    "C:\\Users\\me\\.aws\\config.json",
)


@dataclass(frozen=True)
class PathScreen:
    """The screening answer plus why, for one path spelling."""

    path: str
    eligible: bool
    reasons: tuple[str, ...] = ()
    suffix: str = ""

    def __post_init__(self) -> None:
        if type(self.eligible) is not bool:
            raise ValueError("eligible must be a bool")
        if not isinstance(self.reasons, tuple):
            raise ValueError("reasons must be a tuple")


def canonical_spelling(path: str) -> str:
    """Lowercase, forward-slash, delimiter-padded canonical form of any spelling."""
    return "/" + path.replace("\\", "/").strip("/").lower() + "/"


def _basename(path: str) -> str:
    spelling = canonical_spelling(path)
    segments = [seg for seg in spelling.split("/") if seg]
    return segments[-1] if segments else ""


def _suffix(path: str) -> str:
    name = _basename(path)
    if not name:
        return ""
    tail = posixpath.splitext(name)[1]
    return tail.lower()


def screen_path(path: str) -> PathScreen:
    """ACL-style screening used by the retrieval port before anything is indexed.

    Total and deterministic: an unparsable spelling is refused, never guessed at.
    Matching runs on :func:`canonical_spelling`, so one grammar cannot smuggle a
    segment past a check written for the other.
    """
    if not isinstance(path, str) or not path.strip():
        return PathScreen(path=str(path), eligible=False, reasons=("empty-path",))
    if _CONTROL_IN_PATH.search(path):
        return PathScreen(path=path, eligible=False, reasons=("control-character-in-path",))
    text = path.strip()
    spelling = canonical_spelling(text)
    reasons: list[str] = []
    for token in sorted(SCREENED_DIRECTORY_TOKENS):
        needle = "/" + token.lower().strip("/") + "/"
        if needle in spelling:
            reasons.append("screened-directory:" + token)
    basename = _basename(text)
    segments = tuple(part for part in _NAME_SEGMENT_SPLIT.split(basename) if part)
    for token in sorted(SCREENED_NAME_TOKENS):
        if any(segment in (token, token + "s") for segment in segments):
            reasons.append("screened-name:" + token)
    if _DOTENV_RE.match(basename):
        reasons.append("screened-name:.env")
    suffix = _suffix(text)
    if not suffix:
        reasons.append("unreadable-extension")
    elif suffix not in TEXT_SUFFIXES:
        reasons.append("extension-not-indexable:" + suffix)
    return PathScreen(
        path=text,
        eligible=not reasons,
        reasons=tuple(dict.fromkeys(reasons)),
        suffix=suffix,
    )


def eligible(path: str) -> bool:
    """The OS-neutral replacement for ``li.local_retrieval._eligible``."""
    return screen_path(path).eligible


# --------------------------------------------------------------------------- #
# Retrieval port: source location (``li/local_retrieval.py`` ``_source_path``)  #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SourceLocation:
    """One candidate source path plus the authority it belongs to."""

    requested: str
    authority: RootAuthority
    refused: CapabilityFault | None = None

    @property
    def usable(self) -> bool:
        return self.refused is None


def source_location(
    path: str, *, require_native: bool = False, capability: str = "retrieval.source_root"
) -> SourceLocation:
    """Classify a retrieval candidate without ever re-spelling it.

    ``require_native=True`` is the port's answer to the WSL-only assumption: a host
    mount, a drive or a share is refused with a structured fault instead of being
    quietly translated into ``/mnt/...``.  Without it the caller still sees
    :attr:`RootAuthority.host_mount`, so nothing is hidden -- only demanded on
    request.
    """
    authority = root_authority(path)
    fault = require_native_root(path, capability=capability) if require_native else None
    return SourceLocation(requested=path, authority=authority, refused=fault)


def native_roots_only(
    paths: Iterable[str], *, capability: str = "retrieval.source_root"
) -> tuple[tuple[str, ...], tuple[tuple[str, CapabilityFault], ...]]:
    """``(accepted, refused)`` partition, so a caller cannot lose a refusal."""
    accepted: list[str] = []
    refused: list[tuple[str, CapabilityFault]] = []
    for candidate in paths:
        authority = root_authority(candidate)
        fault = require_native_root(candidate, capability=capability)
        if fault is None:
            accepted.append(authority.path)
        else:
            refused.append((authority.path, fault))
    return tuple(accepted), tuple(refused)


def join_root(root: str, *parts: str) -> str:
    """Join inside one grammar: no drive rewriting and no silent re-spelling.

    The grammar comes from the root, so a POSIX root stays POSIX and a drive or UNC
    root stays Windows-spelled.  An absolute or drive-qualified *part* is refused
    rather than quietly absorbing the root.
    """
    authority = root_authority(root)
    pieces: list[str] = []
    for raw in parts:
        part = str(raw)
        if _CONTROL_IN_PATH.search(part):
            raise RootAuthorityError("a path part may not contain control characters")
        if part.startswith(("/", "\\")) or _DRIVE_ONLY_RE.match(part):
            raise RootAuthorityError("a joined part may not be absolute or drive-qualified")
        trimmed = part.strip("/\\")
        if trimmed in ("", "."):
            continue
        if trimmed == ".." or ".." in re.split(r"[\\/]", trimmed):
            raise RootAuthorityError("a joined part may not traverse upward")
        pieces.append(trimmed)
    if not pieces:
        return authority.path
    if authority.drive or authority.unc:
        base = authority.path.replace("/", "\\").rstrip("\\")
        return "\\".join([base] + [piece.replace("/", "\\") for piece in pieces])
    base = authority.path.rstrip("/") or "/"
    return posixpath.join(base, *[piece.replace("\\", "/") for piece in pieces])


__all__ = [
    "HOST_MOUNT_AUTHORITY_CODE",
    "MEASURED_LEGACY_HOLES",
    "NATIVE_ROOT_REQUIRED_CODE",
    "PathScreen",
    "REMOTE_ROOT_AUTHORITY_CODE",
    "ROOT_AUTHORITY_NEXT_ACTION",
    "ROOT_CLASSES",
    "ROOT_DRIVE",
    "ROOT_HOST_MOUNT",
    "ROOT_NATIVE",
    "ROOT_UNC",
    "RootAuthority",
    "RootAuthorityError",
    "SCREENED_DIRECTORY_TOKENS",
    "SCREENED_NAME_TOKENS",
    "SourceLocation",
    "TEXT_SUFFIXES",
    "WINDOWS_VOLUME_AUTHORITY_CODE",
    "canonical_root",
    "canonical_spelling",
    "classify_root",
    "eligible",
    "host_mount_view",
    "is_host_mount",
    "is_wsl_unc",
    "join_root",
    "native_roots_only",
    "require_native_root",
    "root_authority",
    "screen_path",
    "source_location",
]
