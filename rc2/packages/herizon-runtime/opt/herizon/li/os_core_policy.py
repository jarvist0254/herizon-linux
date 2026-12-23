"""Owner authority policy, mount classification and local peer authentication.

This is the authority layer of the Herizon native OS retrieval core. Two defaults
matter and are deliberately opposite to the pre-contract behaviour:

* The runtime scope default is ``POLICY_MODE_FULL``: every locally mounted,
  indexable filesystem is in scope with no folder-registration ceremony. A
  restricted root list is an *owner-supplied reduction*, never the baseline.
* Authority is local-only. ``CLOUD_DISCLOSURE_ALLOWED`` is a constant, not a
  policy field, so no request or persisted document can turn egress on.

Nothing here creates, modifies or deletes accounts or groups; the administrative
mapping is read from the OS's existing group database.

Two authority boundaries are enforced here rather than in a request handler:

* **Endpoint admission.** ``validate_ipc_environment`` checks the live runtime
  directory, service socket, owner socket and state paths against the mode and
  ownership contract, because an enrolled client needs the *directory* to be
  group-searchable before the socket's own group bits are ever consulted.
* **Owner intent.** ``OwnerChannelAuthorizer`` decides who may change durable
  owner authority. Kernel uid, a live pid and the process image of one fixed
  settings helper are the whole test; an administrative-group membership, or a
  boolean inside a request body, is not.
"""

from __future__ import annotations

import grp
import json
import os
import pwd
import re
import socket
import stat
import struct
import time
from dataclasses import dataclass, field, fields, replace

SCHEMA_VERSION = 1

POLICY_MODE_FULL = "full"
POLICY_MODE_RESTRICTED = "restricted"

DEFAULT_STATE_DIR = "/var/lib/herizon-core"
DEFAULT_RUNTIME_DIR = "/run/herizon-core"
DEFAULT_POLICY_PATH = os.path.join(DEFAULT_STATE_DIR, "policy.json")
DEFAULT_DB_PATH = os.path.join(DEFAULT_STATE_DIR, "index.db")
DEFAULT_SOCKET_PATH = os.path.join(DEFAULT_RUNTIME_DIR, "service.sock")
DEFAULT_OWNER_SOCKET_PATH = os.path.join(DEFAULT_RUNTIME_DIR, "settings.sock")
DEFAULT_MOUNT_TABLE = "/proc/self/mounts"
DEFAULT_MOUNTINFO_TABLE = "/proc/self/mountinfo"

#: Existing OS administrative groups, probed in order. The service never adds a
#: group and never invents membership; it only reads ``grp``.
ADMIN_GROUP_NAMES = ("sudo", "wheel", "admin")

#: The one fixed program that may change durable owner authority: the root
#: settings helper that the owner's Settings surface runs behind a single polkit
#: action. Phase 1 binds to its *identity* (it is the only peer accepted on the
#: owner endpoint); it never runs it, never accepts a command line, and never
#: accepts a substitute path from a request.
SETTINGS_HELPER_PATH = "/usr/lib/herizon/herizon-core-settings-helper"

ROOT_UID = 0
ROOT_GID = 0

# --- IPC and state permission contract -------------------------------------
#
# Two different audiences reach two different endpoints, so the modes differ:
#
#   /run/herizon-core            root:<enrolled admin group> 0710
#   /run/herizon-core/service.sock                root:<same> 0660
#   /run/herizon-core/settings.sock               root:root   0600
#   /var/lib/herizon-core                        root:root   0700
#
# The runtime *directory* is the part an enrolled nonroot client has to traverse
# before the socket mode is even consulted, so it carries exactly the group's
# search bit: group ``--x`` admits path resolution through it while forbidding a
# listing, and world bits are zero so nobody outside the enrolled group can even
# see what else lives there. The socket file then does the actual admission. The
# owner endpoint grants nothing to the group at all: a nonroot process cannot
# connect to it, which is the transport half of the owner boundary.
RUNTIME_DIR_MODE = 0o710
SOCKET_FILE_MODE = 0o660
OWNER_SOCKET_FILE_MODE = 0o600
STATE_DIR_MODE = 0o700
POLICY_FILE_MODE = 0o600

#: Local authority can never become external disclosure.
CLOUD_DISCLOSURE_ALLOWED = False

# --- filesystem classification ---------------------------------------------

#: Live OS interfaces rather than documents. Never recursed, never read.
PSEUDO_FSTYPES = frozenset(
    {
        "proc",
        "procfs",
        "sysfs",
        "devtmpfs",
        "devpts",
        "cgroup",
        "cgroup2",
        "pstore",
        "securityfs",
        "debugfs",
        "tracefs",
        "configfs",
        "fusectl",
        "mqueue",
        "hugetlbfs",
        "binfmt_misc",
        "rpc_pipefs",
        "autofs",
        "bpf",
        "nsfs",
        "efivarfs",
        "selinuxfs",
        "ramfs",
        "functionfs",
        "gadgetfs",
        "virtiofs-fake",
    }
)

#: Transient IPC / service-internal namespaces. ``tmpfs`` itself can hold real
#: user data (for example ``/tmp``), so only these mount points are excluded.
TRANSIENT_MOUNT_PREFIXES = ("/run", "/dev", "/proc", "/sys", "/var/run", "/var/lock")

#: Ordinary local storage the core is allowed to index.
LOCAL_INDEXABLE_FSTYPES = frozenset(
    {
        "ext2",
        "ext3",
        "ext4",
        "xfs",
        "btrfs",
        "f2fs",
        "jfs",
        "reiserfs",
        "nilfs2",
        "vfat",
        "exfat",
        "msdos",
        "ntfs",
        "ntfs3",
        "udf",
        "iso9660",
        "erofs",
        "squashfs",
        "zfs",
        "overlay",
        "fuseblk",
        "fuse",
        "fuse.common",
        "tmpfs",
    }
)

#: Not local. Reported explicitly instead of being silently indexed.
REMOTE_FSTYPES = frozenset(
    {
        "nfs",
        "nfs4",
        "cifs",
        "smb",
        "smb2",
        "smb3",
        "ncpfs",
        "afs",
        "ceph",
        "glusterfs",
        "lustre",
        "9p",
        "virtiofs",
        "sshfs",
        "fuse.sshfs",
        "sftpfs",
        "webdav",
        "davfs",
        "rclone",
        "fuse.rclone",
    }
)

READ_ONLY_FSTYPES = frozenset({"squashfs", "iso9660", "erofs", "udf"})

SWAP_FSTYPE = "swap"

#: Name fragments that mean "this file's *contents* are credentials". The file is
#: still discovered and searchable by name and metadata; its bytes are never
#: copied into the index.
PROTECTED_NAME_TOKENS = (
    "password",
    "passwd",
    "secret",
    "credential",
    "credentials",
    "token",
    "apikey",
    "api_key",
    "access_key",
    "private_key",
    "keychain",
    "wallet",
    "keystore",
    "secret_store",
    "secrets",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "authorized_keys",
    "known_hosts",
    "netrc",
    "pgpass",
    "shadow",
    "tpm2-tss",
    "bitwarden",
    "keepassxc",
    "1password",
)

PROTECTED_NAME_SUFFIXES = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".kdbx",
    ".agp",
    ".secret",
    ".asc",
    ".gpg",
    ".enc",
    # A dotenv file carries no secret-looking *substring* in its name, yet holding
    # credentials is its entire purpose. Both ``.env`` and ``app.env`` end here.
    ".env",
)

#: Dotfiles whose literal name is the credential, plus the ``.env.<variant>``
#: family (``.env.local``, ``.env-production``) that the suffix rule cannot match.
PROTECTED_BASENAMES = frozenset(
    {
        ".env",
        ".envrc",
        ".npmrc",
        ".pypirc",
        ".netrc",
        "_netrc",
        ".git-credentials",
        ".htpasswd",
        ".pgpass",
        "master.key",
    }
)

PROTECTED_BASENAME_PREFIXES = (".env.", ".env-")

#: Recognisable credential *shapes*. Deliberately a bounded best-effort marker
#: list, not generic secret detection: it names the formats that are
#: unambiguously a private key, a vendor API credential, a password hash or an
#: assignment of a password or token, and makes no claim to find anything else.
#: A match means "never copy these bytes into the index"; it does not deny the
#: file, hide it, or stop its name and metadata from being searchable.
CREDENTIAL_CONTENT_PATTERNS = (
    # PEM / OpenSSH private key blocks, encrypted variants included.
    re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    # Cloud and vendor credentials, self-identifying by alphabet.
    re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(rb"\bASIA[0-9A-Z]{16}\b"),
    re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(rb"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(rb"\bsk-(?:live-|test-)?[A-Za-z0-9]{20,}\b"),
    re.compile(rb"Authorization:[ \t]*[Bb]earer[ \t]+[A-Za-z0-9._~+/=-]{20,}"),
    # Password hashes as they appear in credential stores and shadow-style files.
    re.compile(rb"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}"),
    re.compile(rb"\$[56]\$[A-Za-z0-9./]{43,}"),
    # Assignment of a credential-shaped name to a non-trivial value. The line
    # must start with the key and use a ``[:=]`` separator, so prose
    # ("password reset link") does not match while ``DATABASE_PASSWORD=`` or
    # ``SECRET_KEY="..."`` does.
    re.compile(
        rb"^[ \t]*(?:export[ \t]+)?"
        rb"[\w.+-]*"
        rb"(?:pass(?:word|wd|phrase)?|secret|token|apikey|api[_-]?(?:key|secret|token)"
        rb"|access[_-]?(?:key|token|secret)|client[_-]?secret|private[_-]?key"
        rb"|encryption[_-]?key|credential)"
        rb"[\w.+-]*[ \t]*[:=][ \t]*[\"']?[!-~]{6,}",
        re.IGNORECASE | re.MULTILINE,
    ),
)

#: How much of a candidate file the marker scan may look at. Content
#: classification stays bounded like every other read in this core.
CREDENTIAL_CONTENT_SNIFF_BYTES = 64 << 10


class PolicyError(Exception):
    """Authority layer refusal. ``code`` is stable and machine readable."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# --- path helpers -----------------------------------------------------------


def normalize_path(path, *, field_name="path"):
    """Absolute, traversal-free, symlink-*unresolved* path normalisation.

    Deliberately not ``realpath``: resolving symlinks would turn "do not follow
    symlinks" into "follow symlinks to decide policy".
    """
    if not isinstance(path, str):
        raise PolicyError("invalid_type", f"{field_name} must be a string")
    if not path or "\x00" in path or "\n" in path:
        raise PolicyError("invalid_path", f"{field_name} is not a usable path")
    if len(path) > 4096:
        raise PolicyError("path_too_long", f"{field_name} exceeds 4096 bytes")
    if not path.startswith("/"):
        raise PolicyError("path_not_absolute", f"{field_name} must be absolute")
    parts = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise PolicyError("path_traversal", f"{field_name} must not contain '..'")
        parts.append(part)
    return "/" + "/".join(parts)


def path_within(path: str, root: str) -> bool:
    if root == "/":
        return path == "/" or path.startswith("/")
    return path == root or path.startswith(root + "/")


def longest_prefix_root(path: str, roots):
    best = None
    for root in roots:
        if path_within(path, root):
            if best is None or len(root) > len(best):
                best = root
    return best


def _unescape_mount_field(value: str) -> str:
    out = []
    i = 0
    digits = "01234567"
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 3 < len(value) + 1:
            chunk = value[i + 1 : i + 4]
            if len(chunk) == 3 and all(d in digits for d in chunk):
                out.append(chr(int(chunk, 8)))
                i += 4
                continue
        out.append(ch)
        i += 1
    return "".join(out)


# --- mount discovery --------------------------------------------------------


@dataclass(frozen=True)
class MountRecord:
    source: str
    mountpoint: str
    fstype: str
    options: str

    @property
    def option_set(self):
        return frozenset(o for o in self.options.split(",") if o)

    @property
    def read_only(self) -> bool:
        opts = self.option_set
        return "ro" in opts or self.fstype in READ_ONLY_FSTYPES


def parse_mount_table(text: str) -> list:
    records = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) < 4:
            continue
        source, mountpoint, fstype, options = fields[0], fields[1], fields[2], fields[3]
        records.append(
            MountRecord(
                source=_unescape_mount_field(source),
                mountpoint=_unescape_mount_field(mountpoint),
                fstype=_unescape_mount_field(fstype),
                options=_unescape_mount_field(options),
            )
        )
    return records


def read_mount_table(path: str = DEFAULT_MOUNT_TABLE) -> list:
    try:
        with open(path, "r", encoding="utf-8", errors="surrogateescape") as handle:
            return parse_mount_table(handle.read())
    except OSError as exc:
        raise PolicyError("mount_table_unavailable", f"cannot read {path}: {exc.strerror}") from exc


def read_mountinfo_ids(path: str = DEFAULT_MOUNTINFO_TABLE):
    """Map mount point -> kernel mount id, when mountinfo is readable.

    The kernel id is the strongest available "which mount is this" token, so it
    is used when present and simply omitted when the caller supplies a fixture
    table without mountinfo.
    """
    ids = {}
    try:
        with open(path, "r", encoding="utf-8", errors="surrogateescape") as handle:
            for line in handle:
                fields = line.rstrip("\n").split()
                if len(fields) < 6:
                    continue
                try:
                    mount_id = int(fields[0])
                except ValueError:
                    continue
                ids[_unescape_mount_field(fields[4])] = mount_id
    except OSError:
        return {}
    return ids


CATEGORY_INDEXABLE = "indexable"
CATEGORY_PSEUDO = "pseudo_or_transient"
CATEGORY_REMOTE = "remote_not_local"
CATEGORY_UNSUPPORTED = "unsupported"
CATEGORY_UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Classification:
    category: str
    reason: str
    served: bool = False


def transient_namespace_prefix(mountpoint: str):
    """Covering transient IPC/service namespace prefix, if any."""
    best = None
    for prefix in TRANSIENT_MOUNT_PREFIXES:
        if path_within(mountpoint, prefix) and (best is None or len(prefix) > len(best)):
            best = prefix
    return best


def blocked_namespace_prefix(path: str):
    """Prefix of a live OS interface that must never be traversed or read.

    Independent of the mount table on purpose: a fixture table, a stale cache or
    a misconfigured root list must not be able to reclassify ``/proc`` as
    document storage.
    """
    return transient_namespace_prefix(path)


def classify_mount(record: MountRecord) -> Classification:
    fstype = record.fstype
    mountpoint = record.mountpoint
    if fstype == SWAP_FSTYPE:
        return Classification(CATEGORY_UNSUPPORTED, "swap area is not a document namespace")
    if fstype in PSEUDO_FSTYPES:
        return Classification(
            CATEGORY_PSEUDO,
            "live OS interface (pseudo filesystem); indexed through diagnostics, not as streams",
        )
    transient_prefix = transient_namespace_prefix(mountpoint)
    if transient_prefix is not None:
        return Classification(
            CATEGORY_PSEUDO,
            f"transient IPC/service namespace under {transient_prefix}",
        )
    if fstype in REMOTE_FSTYPES:
        return Classification(CATEGORY_REMOTE, "network-backed mount is not local authority")
    if fstype in LOCAL_INDEXABLE_FSTYPES:
        return Classification(CATEGORY_INDEXABLE, "local mounted filesystem", served=True)
    return Classification(
        CATEGORY_UNSUPPORTED, f"filesystem type '{fstype}' is not a supported index target"
    )


@dataclass
class ScopeMount:
    mountpoint: str
    source: str
    fstype: str
    dev: int
    root_ino: int
    read_only: bool
    kernel_mount_id: int | None = None
    volatile: bool = False

    @property
    def mount_id(self) -> str:
        # Source is part of the identity: on tmpfs a recreated mount point can
        # reuse the same inode number, so device+inode alone would miss a
        # replaced filesystem. The source label plus inode together cannot.
        token = f"{self.mountpoint}:src={self.source}:dev={self.dev:x}:root={self.root_ino}"
        if self.kernel_mount_id is not None:
            token += f":kmid={self.kernel_mount_id}"
        return token


@dataclass
class RejectedMount:
    mountpoint: str
    source: str
    fstype: str
    category: str
    reason: str


@dataclass
class MountReport:
    scope: list = field(default_factory=list)
    rejected: list = field(default_factory=list)

    def mount_for_path(self, path: str):
        best = None
        for mount in self.scope:
            if path_within(path, mount.mountpoint):
                if best is None or len(mount.mountpoint) > len(best.mountpoint):
                    best = mount
        return best

    def rejection_for_path(self, path: str):
        best = None
        for mount in self.rejected:
            if path_within(path, mount.mountpoint):
                if best is None or len(mount.mountpoint) > len(best.mountpoint):
                    best = mount
        return best

    def status(self) -> dict:
        return {
            "indexable_mounts": [
                {
                    "mountpoint": m.mountpoint,
                    "fstype": m.fstype,
                    "source": m.source,
                    "read_only": m.read_only,
                    "volatile": m.volatile,
                    "mount_id": m.mount_id,
                }
                for m in self.scope
            ],
            "unavailable_or_refused_mounts": [
                {
                    "mountpoint": m.mountpoint,
                    "fstype": m.fstype,
                    "source": m.source,
                    "category": m.category,
                    "reason": m.reason,
                }
                for m in self.rejected
            ],
        }


def observe_identity(mountpoint: str):
    """Return (dev, ino) of the *current* filesystem at a mount point."""
    info = os.lstat(mountpoint)
    return info.st_dev, info.st_ino


def discover_mounts(records=None, *, mount_table_path=DEFAULT_MOUNT_TABLE, mountinfo_path=None):
    """Split the current mount namespace into indexable and explicitly refused."""
    if records is None:
        records = read_mount_table(mount_table_path)
    if mountinfo_path is None:
        mountinfo_path = DEFAULT_MOUNTINFO_TABLE if mount_table_path == DEFAULT_MOUNT_TABLE else None
    kernel_ids = read_mountinfo_ids(mountinfo_path) if mountinfo_path else {}
    report = MountReport()
    for record in records:
        classification = classify_mount(record)
        if classification.category != CATEGORY_INDEXABLE:
            report.rejected.append(
                RejectedMount(
                    mountpoint=record.mountpoint,
                    source=record.source,
                    fstype=record.fstype,
                    category=classification.category,
                    reason=classification.reason,
                )
            )
            continue
        try:
            dev, root_ino = observe_identity(record.mountpoint)
        except OSError as exc:
            report.rejected.append(
                RejectedMount(
                    mountpoint=record.mountpoint,
                    source=record.source,
                    fstype=record.fstype,
                    category=CATEGORY_UNAVAILABLE,
                    reason=f"mount is listed but not currently accessible: {exc.strerror or exc}",
                )
            )
            continue
        report.scope.append(
            ScopeMount(
                mountpoint=record.mountpoint,
                source=record.source,
                fstype=record.fstype,
                dev=dev,
                root_ino=root_ino,
                read_only=record.read_only,
                kernel_mount_id=kernel_ids.get(record.mountpoint),
                volatile=record.fstype == "tmpfs",
            )
        )
    return report


def mount_identity_changed(mount: ScopeMount) -> bool:
    """True when a different filesystem now sits at this mount point."""
    try:
        dev, ino = observe_identity(mount.mountpoint)
    except OSError:
        return True
    return dev != mount.dev or ino != mount.root_ino


# --- owner policy -----------------------------------------------------------


@dataclass
class OwnerPolicy:
    """Durable owner authority record. Default is full local authority."""

    version: int = SCHEMA_VERSION
    generation: int = 1
    mode: str = POLICY_MODE_FULL
    roots: list = field(default_factory=list)
    exclusions: list = field(default_factory=list)
    indexing_paused: bool = False
    owner_uid: int | None = None
    admin_groups: list = field(default_factory=lambda: list(ADMIN_GROUP_NAMES))
    updated_unix: float = field(default_factory=time.time)
    updated_by_uid: int | None = None

    def __post_init__(self):
        self.validate()

    def validate(self):
        if self.version != SCHEMA_VERSION:
            raise PolicyError("unsupported_policy_version", f"policy version {self.version}")
        if self.mode not in (POLICY_MODE_FULL, POLICY_MODE_RESTRICTED):
            raise PolicyError("invalid_policy_mode", f"unknown mode {self.mode!r}")
        if not isinstance(self.generation, int) or isinstance(self.generation, bool) or self.generation < 1:
            raise PolicyError("invalid_policy_generation", "generation must be a positive integer")
        for key in ("roots", "exclusions", "admin_groups"):
            value = getattr(self, key)
            if not isinstance(value, list):
                raise PolicyError("invalid_policy_field", f"{key} must be a list")
            if len(value) > 256:
                raise PolicyError("policy_field_too_large", f"{key} exceeds 256 entries")
        self.roots = [normalize_path(p, field_name="roots") for p in self.roots]
        self.exclusions = [normalize_path(p, field_name="exclusions") for p in self.exclusions]
        for root in self.roots:
            blocked = blocked_namespace_prefix(root)
            if blocked is not None:
                raise PolicyError(
                    "root_in_live_os_namespace",
                    f"{root} is inside {blocked}, a live OS interface rather than document storage",
                )
        if self.mode == POLICY_MODE_RESTRICTED and not self.roots:
            raise PolicyError(
                "empty_restricted_roots",
                "restricted mode needs at least one explicit root",
            )
        if not isinstance(self.indexing_paused, bool):
            raise PolicyError("invalid_policy_field", "indexing_paused must be boolean")
        for name in self.admin_groups:
            if not isinstance(name, str) or not name or len(name) > 64:
                raise PolicyError("invalid_policy_field", "admin group names must be short strings")

    def to_dict(self) -> dict:
        return {
            "schema_version": self.version,
            "generation": self.generation,
            "mode": self.mode,
            "roots": list(self.roots),
            "exclusions": list(self.exclusions),
            "indexing_paused": self.indexing_paused,
            "owner_uid": self.owner_uid,
            "admin_groups": list(self.admin_groups),
            "updated_unix": self.updated_unix,
            "updated_by_uid": self.updated_by_uid,
            "cloud_disclosure": CLOUD_DISCLOSURE_ALLOWED,
        }

    @classmethod
    def from_dict(cls, data) -> "OwnerPolicy":
        if not isinstance(data, dict):
            raise PolicyError("invalid_policy_document", "policy document must be an object")
        allowed = {
            "schema_version",
            "generation",
            "mode",
            "roots",
            "exclusions",
            "indexing_paused",
            "owner_uid",
            "admin_groups",
            "updated_unix",
            "updated_by_uid",
            "cloud_disclosure",
        }
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise PolicyError("unknown_policy_field", f"unknown policy keys {unknown}")
        if data.get("cloud_disclosure") is True:
            raise PolicyError("cloud_disclosure_forbidden", "local authority is not external disclosure")
        try:
            policy = cls(
                version=data["schema_version"],
                generation=data["generation"],
                mode=data["mode"],
                roots=list(data.get("roots") or []),
                exclusions=list(data.get("exclusions") or []),
                indexing_paused=bool(data.get("indexing_paused", False)),
                owner_uid=data.get("owner_uid"),
                admin_groups=list(data.get("admin_groups") or list(ADMIN_GROUP_NAMES)),
                updated_unix=float(data.get("updated_unix", time.time())),
                updated_by_uid=data.get("updated_by_uid"),
            )
        except KeyError as exc:
            raise PolicyError("missing_policy_field", f"policy document lacks {exc.args[0]!r}") from exc
        if policy.mode == POLICY_MODE_FULL and policy.roots:
            raise PolicyError(
                "invalid_policy_document",
                "full mode must not carry a registration root list",
            )
        return policy

    def reduced_authority(self) -> bool:
        return self.mode == POLICY_MODE_RESTRICTED or bool(self.exclusions) or self.indexing_paused

    def with_changes(self, **changes) -> "OwnerPolicy":
        """Every field not named here is carried forward from this record.

        Owner updates used to rebuild the policy from the request alone, which
        silently dropped ``owner_uid`` (and would drop any later field). Building
        the next record from the current one makes the omission impossible rather
        than merely unlikely, and validation still runs through ``__post_init__``.
        """
        known = {item.name for item in fields(self)}
        unknown = sorted(set(changes) - known)
        if unknown:
            raise PolicyError("unknown_policy_field", f"cannot change {unknown}")
        changes.setdefault("updated_unix", time.time())
        return replace(self, **changes)


class OwnerPolicyStore:
    """Root-owned durable policy file with ownership/mode verification."""

    def __init__(self, path: str = DEFAULT_POLICY_PATH, *, require_root_owner: bool = False):
        self.path = normalize_path(path, field_name="policy_path")
        self.require_root_owner = require_root_owner

    def _guard_existing(self):
        if not os.path.lexists(self.path):
            return
        info = os.lstat(self.path)
        if not stat.S_ISREG(info.st_mode):
            raise PolicyError("policy_not_regular", "policy path is not a regular file")
        if info.st_mode & 0o077:
            raise PolicyError("policy_world_writable", "policy file must not be group/world writable")
        if self.require_root_owner:
            if os.geteuid() != ROOT_UID:
                raise PolicyError("privileged_mode_required", "policy is root-owned but this process is not root")
            if info.st_uid != ROOT_UID:
                raise PolicyError("policy_owner_mismatch", "policy file is not owned by root")
        elif info.st_uid not in (ROOT_UID, os.geteuid()):
            raise PolicyError("policy_owner_mismatch", "policy file belongs to another user")

    def load(self):
        self._guard_existing()
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                raw = handle.read(65536)
        except FileNotFoundError:
            return self.default_policy()
        except OSError as exc:
            raise PolicyError("policy_unreadable", f"cannot read policy: {exc.strerror}") from exc
        try:
            document = json.loads(raw)
        except ValueError as exc:
            raise PolicyError("policy_malformed", f"policy file is not valid JSON: {exc}") from exc
        return OwnerPolicy.from_dict(document)

    def default_policy(self) -> OwnerPolicy:
        return OwnerPolicy(owner_uid=os.geteuid() if os.geteuid() != ROOT_UID else None)

    def save(self, policy: OwnerPolicy):
        policy.validate()
        directory = os.path.dirname(self.path) or "/"
        os.makedirs(directory, mode=STATE_DIR_MODE, exist_ok=True)
        tmp = self.path + ".tmp"
        payload = json.dumps(policy.to_dict(), indent=2, sort_keys=True) + "\n"
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_CLOEXEC", 0)
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(tmp, flags, POLICY_FILE_MODE)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, POLICY_FILE_MODE)
            if self.require_root_owner and os.geteuid() == ROOT_UID:
                os.chown(tmp, ROOT_UID, -1)
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        dir_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        os.chmod(self.path, POLICY_FILE_MODE)


class PolicyEngine:
    """Single decision point shared by indexing, query and current-file read."""

    def __init__(
        self,
        policy: OwnerPolicy,
        mounts: MountReport | None = None,
        *,
        mount_table_path: str | None = None,
        mountinfo_path: str | None = None,
    ):
        self.policy = policy
        if mounts is not None:
            # A pinned report (a fixture, or one the caller already discovered)
            # is never silently replaced by a host read.
            self.mounts = mounts
            self.mount_table_path = None
            self.mountinfo_path = mountinfo_path
        else:
            self.mount_table_path = mount_table_path or DEFAULT_MOUNT_TABLE
            self.mountinfo_path = mountinfo_path
            self.mounts = discover_mounts(
                mount_table_path=self.mount_table_path, mountinfo_path=self.mountinfo_path
            )

    def rediscover_mounts(self) -> MountReport:
        """Re-read the mounted namespaces when this engine is host-driven.

        Called at pass boundaries so a new mount is picked up and a replaced or
        unmounted one stops being trusted. Fixture engines stay pinned.
        """
        if self.mount_table_path is None:
            return self.mounts
        self.mounts = discover_mounts(
            mount_table_path=self.mount_table_path, mountinfo_path=self.mountinfo_path
        )
        return self.mounts

    # -- authority scope --
    def scope_roots(self) -> list:
        if self.policy.mode == POLICY_MODE_FULL:
            return [m.mountpoint for m in self.mounts.scope]
        return list(self.policy.roots)

    def _governing(self, path: str):
        """Longest-prefix mount over both served and refused namespaces."""
        served = self.mounts.mount_for_path(path)
        rejected = self.mounts.rejection_for_path(path)
        if served is None:
            return None, rejected
        if rejected is not None and len(rejected.mountpoint) > len(served.mountpoint):
            return None, rejected
        return served, None

    def evaluate(self, path: str, *, for_read: bool = False) -> "Decision":
        clean = normalize_path(path)
        policy = self.policy

        blocked = blocked_namespace_prefix(clean)
        if blocked is not None:
            # Hard refusal: applies even if a mount table or root list claims
            # these live OS interfaces are ordinary document storage.
            return Decision(
                False,
                "pseudo_or_transient_namespace",
                f"{blocked} is a live OS interface, not indexable document storage",
                None,
                False,
                policy.generation,
            )

        served, rejected = self._governing(clean)

        if rejected is not None:
            return Decision(
                False,
                f"mount_category_{rejected.category}",
                rejected.reason,
                None,
                False,
                policy.generation,
            )

        if policy.mode == POLICY_MODE_RESTRICTED:
            root = longest_prefix_root(clean, policy.roots)
            if root is None:
                return Decision(
                    False,
                    "outside_restricted_roots",
                    "owner restricted the scope; this path is not under a permitted root",
                    None,
                    False,
                    policy.generation,
                )
        else:
            if served is None:
                # Not covered by any indexable local mount (bind-sneaked path,
                # deleted mount, or a namespace this service cannot see).
                return Decision(
                    False,
                    "outside_local_mounts",
                    "path is not inside a currently mounted local filesystem",
                    None,
                    False,
                    policy.generation,
                )

        for excluded in policy.exclusions:
            if path_within(clean, excluded):
                return Decision(
                    False,
                    "excluded_by_owner",
                    f"owner exclusion {excluded} covers this path",
                    None,
                    False,
                    policy.generation,
                )

        protected = protected_content_requested(clean)
        return Decision(
            True,
            "granted",
            "current owner policy permits local access",
            served.mount_id if served else None,
            protected,
            policy.generation,
        )

    def allowed(self, path: str, *, for_read: bool = False) -> bool:
        return self.evaluate(path, for_read=for_read).allowed

    def status(self) -> dict:
        return {
            "generation": self.policy.generation,
            "mode": self.policy.mode,
            "roots": list(self.policy.roots),
            "exclusions": list(self.policy.exclusions),
            "indexing_paused": self.policy.indexing_paused,
            "admin_groups": list(self.policy.admin_groups),
            "reduced_authority": self.policy.reduced_authority(),
            "cloud_disclosure": CLOUD_DISCLOSURE_ALLOWED,
            "scope_root_count": len(self.scope_roots()),
        }


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    detail: str
    mount_id: str | None
    protected: bool
    generation: int

    def to_dict(self) -> dict:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "detail": self.detail,
            "mount_id": self.mount_id,
            "protected_content": self.protected,
            "policy_generation": self.generation,
        }


def protected_content_target(name: str) -> bool:
    lowered = name.lower()
    if lowered in PROTECTED_BASENAMES:
        return True
    for prefix in PROTECTED_BASENAME_PREFIXES:
        if lowered.startswith(prefix):
            return True
    for token in PROTECTED_NAME_TOKENS:
        if token in lowered:
            return True
    for suffix in PROTECTED_NAME_SUFFIXES:
        if lowered.endswith(suffix):
            return True
    return False


def protected_content_requested(path: str) -> bool:
    """True when the file's *contents* must never be copied into the index."""
    name = os.path.basename(path.rstrip("/") or path)
    return protected_content_target(name)


def credential_content_detected(data: bytes) -> bool:
    """True when the *bytes themselves* look like a credential under any name.

    Name rules alone miss an ordinary filename holding a private key or a token
    assignment, which is exactly how leaked credentials reach a search index. The
    scan is bounded to ``CREDENTIAL_CONTENT_SNIFF_BYTES`` and matches only
    unambiguous credential shapes: it is best effort and is never claimed to be
    generic secret detection.
    """
    if not data:
        return False
    window = data[:CREDENTIAL_CONTENT_SNIFF_BYTES]
    return any(pattern.search(window) for pattern in CREDENTIAL_CONTENT_PATTERNS)


# --- peer authentication ----------------------------------------------------


@dataclass(frozen=True)
class PeerCredentials:
    uid: int
    gid: int
    pid: int
    supplementary_gids: tuple = ()

    def to_dict(self) -> dict:
        return {
            "uid": self.uid,
            "gid": self.gid,
            "pid": self.pid,
            "supplementary_gids": list(self.supplementary_gids),
        }


def read_peer_credentials(connection, *, read_groups=True) -> PeerCredentials:
    """Actual kernel credentials of the connected process.

    Nothing in the request body can override these; only the socket does.
    """
    raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    pid, uid, gid = struct.unpack("3i", raw)
    groups = ()
    if read_groups and pid > 0:
        groups = read_process_groups(pid)
    return PeerCredentials(uid=uid, gid=gid, pid=pid, supplementary_gids=groups)


def read_process_groups(pid: int) -> tuple:
    """Supplementary groups of a local process, when /proc exposes them."""
    try:
        with open(f"/proc/{pid}/status", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("Groups:"):
                    return tuple(int(value) for value in line.split()[1:])
    except OSError:
        return ()
    return ()


def process_uid_of(pid: int):
    try:
        return os.stat(f"/proc/{pid}").st_uid
    except OSError:
        return None


def resolve_admin_groups(names=ADMIN_GROUP_NAMES):
    """Existing OS group database only; never created or edited here."""
    resolved = []
    for name in names:
        try:
            entry = grp.getgrnam(name)
        except KeyError:
            continue
        resolved.append({"name": entry.gr_name, "gid": entry.gr_gid, "members": list(entry.gr_mem)})
    return resolved


ROLE_ROOT = "root"
ROLE_ADMIN = "admin"
ROLE_REJECTED = "rejected"


@dataclass(frozen=True)
class AuthResult:
    allowed: bool
    role: str
    reason: str
    uid: int
    pid: int
    groups: tuple = ()

    def to_dict(self) -> dict:
        return {
            "allowed": self.allowed,
            "role": self.role,
            "reason": self.reason,
            "peer_uid": self.uid,
            "peer_pid": self.pid,
            "peer_groups": list(self.groups),
        }


class PeerAuthenticator:
    """Permits root and owner administrative users from the existing mapping.

    ``group_lookup`` and ``credentials_provider`` are injectable so the decision
    table can be exercised without inventing accounts; the shipped service uses
    the real ``grp`` database and real ``SO_PEERCRED`` values.
    """

    def __init__(
        self,
        *,
        admin_group_names=ADMIN_GROUP_NAMES,
        allow_root: bool = True,
        deny_uids=(),
        group_lookup=resolve_admin_groups,
        verify_pid: bool = True,
    ):
        self.admin_group_names = tuple(admin_group_names)
        self.allow_root = allow_root
        self.deny_uids = frozenset(deny_uids)
        self._groups = None
        self._group_lookup = group_lookup
        self.verify_pid = verify_pid

    @property
    def admin_groups(self):
        if self._groups is None:
            self._groups = self._group_lookup(self.admin_group_names)
        return self._groups

    def refresh(self):
        self._groups = None

    def authenticate(self, creds: PeerCredentials) -> AuthResult:
        if creds.uid in self.deny_uids:
            return AuthResult(False, ROLE_REJECTED, "uid_denied_by_policy", creds.uid, creds.pid, ())
        if self.allow_root and creds.uid == ROOT_UID:
            checked = self._pid_guard(creds, ROLE_ROOT, "root_peer")
            return checked
        gids = set(creds.supplementary_gids) | {creds.gid}
        for group in self.admin_groups:
            if group["gid"] in gids or _uid_is_member(creds.uid, group):
                return self._pid_guard(creds, ROLE_ADMIN, f"admin_group_{group['name']}")
        return AuthResult(
            False,
            ROLE_REJECTED,
            "unrelated_peer",
            creds.uid,
            creds.pid,
            creds.supplementary_gids,
        )

    def _pid_guard(self, creds: PeerCredentials, role: str, reason: str) -> AuthResult:
        if self.verify_pid and creds.pid > 0:
            owner = process_uid_of(creds.pid)
            if owner is not None and owner != creds.uid:
                return AuthResult(
                    False,
                    ROLE_REJECTED,
                    "pid_identity_mismatch",
                    creds.uid,
                    creds.pid,
                    creds.supplementary_gids,
                )
        return AuthResult(
            True,
            role,
            reason,
            creds.uid,
            creds.pid,
            creds.supplementary_gids,
        )


def _uid_is_member(uid: int, group: dict) -> bool:
    """Name membership in an existing group record (read-only group database)."""
    if uid == ROOT_UID:
        # Root is authorised as root; membership lists never need to name it.
        return False
    try:
        name = pwd.getpwuid(uid).pw_name
    except KeyError:
        return False
    return name in group["members"]


def summarize_authorization(admin_group_names=ADMIN_GROUP_NAMES) -> dict:
    groups = resolve_admin_groups(admin_group_names)
    return {
        "root_permitted": True,
        "admin_groups_present": [g["name"] for g in groups],
        "admin_group_members": {g["name"]: g["members"] for g in groups},
        "login_unchanged": True,
        "passwordless_root_login_added": False,
        "cloud_disclosure": CLOUD_DISCLOSURE_ALLOWED,
    }


# --- endpoint permission contract ------------------------------------------


def _octal(mode: int) -> str:
    return "0%03o" % (mode & 0o7777)


def admits_group_traversal(mode: int) -> bool:
    """Exactly ``--x`` for the group and nothing for world: search, no listing.

    This is the bit that finding UNIT-SOCKET-DIRECTORY turned on. A client that
    cannot resolve a path through the directory never reaches the socket mode, so
    ``0750 root:root`` and ``0700 root:root`` both strand an enrolled peer even
    though the socket itself says ``0660 root:sudo``.
    """
    return (mode & stat.S_IRWXG) >> 3 == 0o1 and not mode & 0o007


def admits_group_connect(mode: int) -> bool:
    """Exactly ``rw`` for the group and nothing for world."""
    return (mode & stat.S_IRWXG) >> 3 == 0o6 and not mode & 0o007


def admits_owner_only(mode: int) -> bool:
    """No group bit and no world bit at all."""
    return not mode & 0o077


def socket_access_contract(*, admin_group: str | None = None, admin_gid: int | None = None) -> dict:
    """The declared endpoint contract, in the same words the units use."""
    return {
        "runtime_directory": DEFAULT_RUNTIME_DIR,
        "runtime_directory_mode": _octal(RUNTIME_DIR_MODE),
        "runtime_directory_owner": "root",
        "runtime_directory_group": admin_group,
        "runtime_directory_group_bits": "search only (0o010): an enrolled client traverses, nobody lists",
        "service_socket": DEFAULT_SOCKET_PATH,
        "service_socket_mode": _octal(SOCKET_FILE_MODE),
        "service_socket_group": admin_group,
        "owner_socket": DEFAULT_OWNER_SOCKET_PATH,
        "owner_socket_mode": _octal(OWNER_SOCKET_FILE_MODE),
        "owner_socket_group": None,
        "state_directory_mode": _octal(STATE_DIR_MODE),
        "policy_file_mode": _octal(POLICY_FILE_MODE),
        "enrolled_group_gid": admin_gid,
        "root_private_paths_group_readable": False,
    }


def _inspect_endpoint(path: str, code: str):
    try:
        return os.lstat(path)
    except OSError as exc:
        raise PolicyError(code, f"cannot inspect {path}: {exc.strerror or exc}") from exc


def validate_ipc_environment(
    *,
    runtime_directory: str,
    socket_path: str,
    owner_socket_path: str | None = None,
    state_paths=(),
    admin_gid: int | None = None,
    enforce_ownership: bool = True,
) -> dict:
    """Refuse a live endpoint that drifted away from the contract.

    Mode checks always run, because the mode is what admits or refuses a peer.
    Ownership checks only run when the service really is root: a draft run owns
    its own fixture tree, so there ``admin_gid`` is not a claim that can be made.
    A violation is a ``PolicyError`` rather than a warning: a socket that an
    enrolled client cannot reach, or an endpoint that admits a client it should
    not, must stop the service instead of half-working.
    """
    directory = _inspect_endpoint(runtime_directory, "runtime_directory_missing")
    if not stat.S_ISDIR(directory.st_mode):
        raise PolicyError("runtime_directory_not_directory", f"{runtime_directory} is not a real directory")
    directory_mode = stat.S_IMODE(directory.st_mode)
    if not admits_group_traversal(directory_mode):
        raise PolicyError(
            "runtime_directory_mode_not_private",
            f"{runtime_directory} is mode {_octal(directory_mode)}: it must be exactly "
            f"{_octal(RUNTIME_DIR_MODE)}, so that only the enrolled group can traverse it",
        )

    endpoint = _inspect_endpoint(socket_path, "service_socket_missing")
    if not stat.S_ISSOCK(endpoint.st_mode):
        raise PolicyError("service_socket_not_a_socket", f"{socket_path} is not a socket inode")
    socket_mode = stat.S_IMODE(endpoint.st_mode)
    if not admits_group_connect(socket_mode):
        raise PolicyError(
            "service_socket_mode_not_private",
            f"{socket_path} is mode {_octal(socket_mode)}: it must be exactly "
            f"{_octal(SOCKET_FILE_MODE)}, so that only the enrolled group may connect",
        )

    if enforce_ownership:
        for info, label, expected in (
            (directory, "runtime directory", ROOT_UID),
            (endpoint, "service socket", ROOT_UID),
        ):
            if info.st_uid != expected:
                raise PolicyError(
                    "endpoint_not_root_owned",
                    f"the {label} is owned by uid {info.st_uid}, not root",
                )
        if admin_gid is not None:
            for info, label in ((directory, "runtime directory"), (endpoint, "service socket")):
                if info.st_gid != admin_gid:
                    raise PolicyError(
                        "endpoint_group_mismatch",
                        f"the {label} is group {info.st_gid}, not the enrolled group {admin_gid}: "
                        "an enrolled nonroot client cannot reach it",
                    )

    owner_report = None
    if owner_socket_path:
        owner = _inspect_endpoint(owner_socket_path, "owner_socket_missing")
        if not stat.S_ISSOCK(owner.st_mode):
            raise PolicyError("owner_socket_not_a_socket", f"{owner_socket_path} is not a socket inode")
        owner_mode = stat.S_IMODE(owner.st_mode)
        if owner_mode != OWNER_SOCKET_FILE_MODE or not admits_owner_only(owner_mode):
            raise PolicyError(
                "owner_socket_not_root_private",
                f"{owner_socket_path} is mode {_octal(owner_mode)}: the owner endpoint must be "
                f"{_octal(OWNER_SOCKET_FILE_MODE)}, because any peer that can connect to it is "
                "one credential check away from changing owner authority",
            )
        if enforce_ownership and owner.st_uid != ROOT_UID:
            raise PolicyError("endpoint_not_root_owned", "the owner socket is not owned by root")
        owner_report = {
            "path": owner_socket_path,
            "mode": _octal(owner_mode),
            "uid": owner.st_uid,
            "gid": owner.st_gid,
        }

    states = []
    for path in state_paths:
        info = _inspect_endpoint(path, "state_path_missing")
        mode = stat.S_IMODE(info.st_mode)
        if not admits_owner_only(mode):
            raise PolicyError(
                "state_path_group_accessible",
                f"{path} is mode {_octal(mode)}: durable index and policy state stays root-private "
                "and is never group-readable, not even for the enrolled group",
            )
        if stat.S_ISDIR(info.st_mode) and (mode & 0o700) != STATE_DIR_MODE:
            raise PolicyError(
                "state_directory_mode_not_private",
                f"{path} is mode {_octal(mode)}: a state directory must be {_octal(STATE_DIR_MODE)}",
            )
        if enforce_ownership and info.st_uid != ROOT_UID:
            raise PolicyError("state_path_not_root_owned", f"{path} is not owned by root")
        states.append({"path": path, "mode": _octal(mode), "uid": info.st_uid, "gid": info.st_gid})

    return {
        "runtime_directory": {
            "path": runtime_directory,
            "mode": _octal(directory_mode),
            "uid": directory.st_uid,
            "gid": directory.st_gid,
        },
        "service_socket": {
            "path": socket_path,
            "mode": _octal(socket_mode),
            "uid": endpoint.st_uid,
            "gid": endpoint.st_gid,
        },
        "owner_socket": owner_report,
        "state_paths": states,
        "admin_gid": admin_gid,
        "ownership_enforced": enforce_ownership,
        "contract_satisfied": True,
    }


# --- owner channel ----------------------------------------------------------

OWNER_REASON_VERIFIED = "owner_helper_verified"


def read_process_executable(pid: int):
    """``(path, dev, ino)`` of a live process image, from the kernel's own record.

    ``/proc/<pid>/exe`` is maintained by the kernel and cannot be chosen by the
    process, which is what makes it usable as an identity rather than a claim.
    """
    if pid <= 0:
        return None
    try:
        path = os.readlink(f"/proc/{pid}/exe")
        info = os.stat(f"/proc/{pid}/exe")
    except OSError:
        return None
    return (path, info.st_dev, info.st_ino)


def file_identity(path: str):
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (path, info.st_dev, info.st_ino)


@dataclass(frozen=True)
class OwnerAuthResult:
    """Verdict of the owner channel. ``verified`` is earned, never requested."""

    verified: bool
    reason: str
    uid: int
    pid: int
    helper_path: str
    peer_executable: str | None = None

    def to_dict(self) -> dict:
        return {
            "owner_verified": self.verified,
            "owner_reason": self.reason,
            "owner_peer_uid": self.uid,
            "owner_peer_pid": self.pid,
            "owner_helper_path": self.helper_path,
            "owner_peer_executable": self.peer_executable,
        }



def _verified_owner_bridge(connection, creds, helper):
    """Ask the isolated verifier about this accepted socket, never a caller-supplied PID."""
    import array
    if not isinstance(connection, socket.socket) or connection.family != socket.AF_UNIX:
        return False
    try:
        if connection.getsockname() != DEFAULT_OWNER_SOCKET_PATH:
            return False
        fmt = struct.Struct("3i")
        peer = fmt.unpack(connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, fmt.size))
        if peer[:2] != (creds.pid, ROOT_UID) or creds.uid != ROOT_UID:
            return False
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as checker:
            checker.settimeout(2.5)
            checker.connect('/run/herizon-owner-check.sock')
            if fmt.unpack(checker.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, fmt.size))[1] != ROOT_UID:
                return False
            sent = checker.sendmsg([b'V'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                              array.array("i", [connection.fileno()]))])
            if sent != 1:
                return False
            checker.shutdown(socket.SHUT_WR)
            return (checker.recv(2) == b'1' and checker.recv(1) == b'' and
                    file_identity(SETTINGS_HELPER_PATH) == helper and
                    process_uid_of(creds.pid) == creds.uid)
    except (OSError, ValueError, struct.error):
        return False


class OwnerChannelAuthorizer:
    """Who may change durable owner authority. No request field qualifies.

    Three conditions, all taken from the kernel rather than from the body:

    * the peer uid is root, because the owner's Settings surface crosses polkit
      and runs the fixed helper setuid-root;
    * the peer pid is live and its recorded uid agrees with ``SO_PEERCRED``;
    * the peer's process image *is* that one helper binary, matched by device and
      inode, so an unrelated root process - including a root-run assistant - is
      not the owner channel either.

    Membership in an administrative group proves that a peer is enrolled, not
    that a human asked for anything, so it is deliberately not consulted here.
    If the helper is not installed the channel fails closed: an absent identity
    to match is a refusal, never a default allow.
    """

    def __init__(
        self,
        *,
        helper_path: str = SETTINGS_HELPER_PATH,
        require_root_peer: bool = True,
        verify_pid: bool = True,
        peer_identity_reader=read_process_executable,
        helper_identity_reader=file_identity,
    ):
        if not isinstance(helper_path, str) or not helper_path.startswith("/"):
            raise PolicyError("invalid_helper_path", "the settings helper path must be absolute")
        if any(mark in helper_path for mark in ("\x00", "\n", "\r", " ", "\t")):
            raise PolicyError("invalid_helper_path", "the settings helper path must be one literal path")
        self.helper_path = helper_path
        self.require_root_peer = require_root_peer
        self.verify_pid = verify_pid
        self._peer_identity_reader = peer_identity_reader
        self._helper_identity_reader = helper_identity_reader

    def _refusal(self, creds: PeerCredentials, reason: str) -> OwnerAuthResult:
        return OwnerAuthResult(
            False,
            reason,
            creds.uid,
            creds.pid,
            self.helper_path,
        )

    def authorize(self, creds: PeerCredentials, *, connection=None) -> OwnerAuthResult:
        if self.require_root_peer and creds.uid != ROOT_UID:
            # An enrolled admin peer, an assistant, or any other nonroot process:
            # kernel uid cannot be spoofed, and this is the check that refuses it.
            return self._refusal(creds, "owner_peer_not_root")
        if self.verify_pid:
            if creds.pid <= 0:
                return self._refusal(creds, "owner_peer_pid_unverified")
            if process_uid_of(creds.pid) != creds.uid:
                return self._refusal(creds, "owner_peer_pid_unverified")
        helper = self._helper_identity_reader(self.helper_path)
        if helper is None:
            return self._refusal(creds, "owner_helper_unavailable")
        if (connection is not None and self.verify_pid and self.require_root_peer
                and self.helper_path == SETTINGS_HELPER_PATH):
            if not _verified_owner_bridge(connection, creds, helper):
                return self._refusal(creds, "owner_helper_not_verified")
            return OwnerAuthResult(True, OWNER_REASON_VERIFIED, creds.uid, creds.pid,
                                   self.helper_path, self.helper_path)
        peer_image = self._peer_identity_reader(creds.pid)
        if peer_image is None:
            return self._refusal(creds, "owner_peer_executable_unreadable")
        if peer_image[1:] != helper[1:]:
            return self._refusal(creds, "owner_helper_identity_mismatch")
        return OwnerAuthResult(
            True,
            OWNER_REASON_VERIFIED,
            creds.uid,
            creds.pid,
            self.helper_path,
            peer_image[0],
        )


def enforce_local_only(request_document) -> None:
    """Reject any request field that would turn local authority into egress."""
    if not isinstance(request_document, dict):
        return
    for key, value in request_document.items():
        if key in ("cloud", "provider", "egress", "upload", "remote_llm", "prompt_external"):
            raise PolicyError("cloud_disclosure_forbidden", f"field {key!r} requests external disclosure")
        if isinstance(value, dict):
            enforce_local_only(value)


__all__ = [
    "ADMIN_GROUP_NAMES",
    "AuthResult",
    "CATEGORY_INDEXABLE",
    "CATEGORY_PSEUDO",
    "CATEGORY_REMOTE",
    "CATEGORY_UNAVAILABLE",
    "CATEGORY_UNSUPPORTED",
    "CLOUD_DISCLOSURE_ALLOWED",
    "CREDENTIAL_CONTENT_PATTERNS",
    "CREDENTIAL_CONTENT_SNIFF_BYTES",
    "DEFAULT_DB_PATH",
    "DEFAULT_MOUNTINFO_TABLE",
    "DEFAULT_MOUNT_TABLE",
    "DEFAULT_OWNER_SOCKET_PATH",
    "DEFAULT_POLICY_PATH",
    "DEFAULT_SOCKET_PATH",
    "DEFAULT_STATE_DIR",
    "Decision",
    "MountRecord",
    "MountReport",
    "OWNER_REASON_VERIFIED",
    "OWNER_SOCKET_FILE_MODE",
    "OwnerAuthResult",
    "OwnerChannelAuthorizer",
    "OwnerPolicy",
    "OwnerPolicyStore",
    "PeerAuthenticator",
    "PeerCredentials",
    "POLICY_FILE_MODE",
    "POLICY_MODE_FULL",
    "POLICY_MODE_RESTRICTED",
    "PolicyEngine",
    "PolicyError",
    "PROTECTED_BASENAMES",
    "PROTECTED_BASENAME_PREFIXES",
    "PROTECTED_NAME_SUFFIXES",
    "PROTECTED_NAME_TOKENS",
    "PSEUDO_FSTYPES",
    "ROOT_GID",
    "ROOT_UID",
    "ROLE_ADMIN",
    "ROLE_REJECTED",
    "ROLE_ROOT",
    "RUNTIME_DIR_MODE",
    "SETTINGS_HELPER_PATH",
    "SOCKET_FILE_MODE",
    "STATE_DIR_MODE",
    "LOCAL_INDEXABLE_FSTYPES",
    "REMOTE_FSTYPES",
    "SCHEMA_VERSION",
    "ScopeMount",
    "TRANSIENT_MOUNT_PREFIXES",
    "admits_group_connect",
    "admits_group_traversal",
    "admits_owner_only",
    "blocked_namespace_prefix",
    "classify_mount",
    "credential_content_detected",
    "discover_mounts",
    "enforce_local_only",
    "file_identity",
    "longest_prefix_root",
    "mount_identity_changed",
    "normalize_path",
    "observe_identity",
    "parse_mount_table",
    "path_within",
    "process_uid_of",
    "protected_content_requested",
    "protected_content_target",
    "read_mount_table",
    "read_mountinfo_ids",
    "read_peer_credentials",
    "read_process_executable",
    "read_process_groups",
    "resolve_admin_groups",
    "socket_access_contract",
    "summarize_authorization",
    "transient_namespace_prefix",
    "validate_ipc_environment",
]
