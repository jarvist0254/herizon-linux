"""Typed operation adapter for the Herizon native OS core (Phase 3 source draft).

Trust model
-----------
This module is an *adapter*, not an endpoint. Its only intended caller is the
authenticated same-core Herizon service process, which has already verified the
owner's session, owns the registered-root table, and owns the owner policy
snapshot. Nothing here listens on a socket, spawns a shell, resolves an
executable, or reads a caller-supplied absolute path. Every privilege-bearing
decision is pulled from narrow dependency-injected guards at both the prepare
phase and immediately before the effect; authority is never accepted from a
request payload.

Two-phase contract
------------------
1. ``prepare()`` validates a strict typed envelope, binds the requester
   principal, checks owner policy/pause/generation and the typed capability
   decision, re-resolves the registered root, verifies the exact target
   precondition, and durably records a private receipt in an owner-only SQLite
   journal. The receipt token is returned to the caller only; the journal keeps
   its SHA-256.
2. ``apply()`` requires the operation id, the receipt token and a request whose
   canonical digest matches the receipt binding, plus explicit ``confirmation``
   for destructive operations. Principal, policy, generation, registry
   generation, capability decision, the protected-control-plane decision and
   the exact on-disk target identity are all revalidated under a held
   effect-authorization lease (see below) before any mutation. A policy
   change, owner pause, generation change, control-plane protection or target
   drift invalidates the prepared work.
3. Idempotency: an identical replay of an applied operation returns the cached
   durable result and performs no second effect; a changed payload under a bound
   identity is a conflict. Uncertain post-effect states are reported explicitly
   and never silently retried; ``recover()`` re-observes targets after a restart.

Atomic effect authorization
---------------------------
Every path that can mutate the filesystem -- ``apply()``, ``revert()``, and
``recover()`` whenever it writes a durable classification -- runs inside a
service-injected effect-authorization lease. The adapter asks the mandatory
``EffectLeaseProvider`` for a lease and holds it across fresh authority
revalidation (requester/principal, active owner policy, pause and restrictions,
generation and policy digest, capability decision, and a second live-policy
read so a capability decision that itself revoked or changed the policy cannot
authorize the effect), the registered-root binding and exact target identity
checks, the filesystem commit or rollback, and the durable journal outcome. The
lease still being held is re-attested immediately before the intent marker and
before any recovery classification write; a preliminary check followed by
releasing the lock before the commit never satisfies this contract. The
injected production implementation must serialize on the same lock that owner
policy pause/restriction/generation changes take, so a revocation either
commits before the effect acquires its lease (the effect is then denied with no
write) or waits until the effect and its durable journal outcome have
completed. ``revert()`` and partial-failure recovery obey the same rule.

Protected owner control-plane targets (owner policy files, enrollment and
identity/trust state, policy-management authorization, the core's privileged
service implementation) are refused by a mandatory injected
``ProtectedTargetAuthority`` consulted under the held lease. The denial is an
authorization decision, not an advisory warning: a capability allow cannot
override it, and it blocks generic file create/replace/revert while leaving
full default authority for ordinary OS paths (it is a denial list, never an
allowlist). If the lease provider or the protected-target authority is
missing, malformed, fails to acquire, fails to attest that it is held, or
fails to perform its decision, every effect path fails closed before touching
the target. Phase 1's final same-core service must inject the production lease
implementation under its shared policy/effect lock and its real protected-path
list: this standalone adapter embeds no production protected-path list and is
not yet wired to that lock.

Supported operation families
---------------------------
* ``file.atomic_write_regular`` -- one reversible regular-file transaction inside
  a caller-supplied registered (fixture/test) root: dirfd-only no-follow
  containment, exact ``device``/``inode``/``mode``/``size``/``sha256``
  precondition, bounded private backup of the previous content, ``O_EXCL``
  temporary file, ``fchmod``/``fsync``, atomic ``renameat`` + directory
  ``fsync``, and post-effect verification. UTF-8 text content only, bounded in
  size. Reversible with ``revert()``. Because the transaction publishes a *new*
  inode, it is only integrity-safe if the previous inode's metadata travels with
  it: the adapter fingerprints the target's numeric owner uid/gid, full
  permission mode and xattrs (which include the POSIX ACL entries the kernel
  exposes), binds that fingerprint to the durable receipt at prepare,
  revalidates it under the held lease immediately before the effect, restores
  and verifies it on the private temporary file *before* the atomic rename, and
  verifies it again on the published inode afterwards. ``revert()`` restores the
  fingerprint it bound durably, never whatever happens to be on the file when
  the rollback is asked for. See "Metadata integrity" below for exactly which
  metadata is preservable and what is refused instead of silently dropped.
* ``service.diagnostics_read`` and ``resource.diagnostics_read`` -- read-only,
  bounded, typed observations drawn exclusively from injected provider objects.
  No service names, unit files, commands, packages, sockets or devices are
  accepted from a request, and no mutation is possible on these paths.

Explicitly unsupported (not implemented here, therefore denied fail-closed)
--------------------------------------------------------------------------
Any other privileged family: shell/command execution in any form; arbitrary or
unregistered paths; other file modes (delete, mkdir, rmdir, rename, link,
symlink, chmod/chown as *operations*, sparse/binary/append writes, setting or
clearing extended attributes or ACLs as *operations*); service control
(start/stop/restart/reload/enable); package install/remove or
any package-manager interaction; all network operations (bind, connect, scan,
firewall, route, DNS); storage/device operations (mount, eject, format,
partition, smartctl); accounts, groups, sudoers, PAM; boot, init, systemd
targets, kernel modules, sysctl; broader resource actions (cgroup or limit
writes, OOM tuning, CPU pinning, temperature/actuator control); display, window
and app control; cloud or telemetry egress. ``files.open`` document-opening
semantics belong to ``li.capabilities.action_contracts`` /
``li.capabilities.broker`` and are deliberately *not* redefined or reused as a
write primitive here. This module is only an adapter: it is not wired into the
Phase 1/2 core or client, has never run against root-owned live targets, and
must not be described as universal privileged operation integration.

Metadata integrity
------------------
Preserving metadata is a *consequence* of the atomic replace, never an operation
a caller can request: no uid, gid, xattr or ACL value is ever accepted from a
request (those field names are in ``FORBIDDEN_FIELDS``), and the only metadata
the adapter will write onto the published inode is the metadata it read from the
target it is replacing and bound to its own durable receipt. Everything is done
with the calling credential's ordinary syscalls (``fchown``/``fchmod``/
``setxattr`` plus a read-back verification); there is no setuid, no privilege
helper, no shell and no escalation primitive anywhere in this module.

Preservable and verified, in one fingerprint (``TargetMetadata``):
  * numeric owner uid and gid, exactly as observed;
  * the full 12-bit permission mode;
  * the hard-link count, which for a file this transaction may replace must be
    exactly one (a rename cannot re-establish a shared inode);
  * every ``user.*`` extended attribute the calling credential can read,
    name and value, restored with ``setxattr`` and confirmed by read-back;
  * the kernel's ``system.posix_acl_access`` / ``system.posix_acl_default``
    entries, which are part of the fingerprint bytewise, so a POSIX ACL can
    never be silently dropped: either the published inode reproduces those
    exact bytes (true whenever the ACL is trivial and no xattr is stored at
    all) or the transaction refuses before mutation.

Refused fail-closed *before any content mutation* (and therefore reported as no
effect, never as ``verified``/``reversible``):
  * any xattr outside the ``user.`` namespace that the credential can observe
    (``security.*``, ``trusted.*``, a stored non-trivial ACL): reproducing them
    would mean writing privilege-bearing attributes, which this adapter does
    not do;
  * a worker that cannot prove it sees every attribute namespace of the target
    it is about to replace: the kernel hides ``trusted.*`` from any credential
    whose ``CAP_SYS_ADMIN`` it does not honour, and an attribute invisible to
    the fingerprint is equally invisible to the read-back, so such a replace
    could destroy a privilege-bearing attribute and still advertise itself as
    verified. Every such worker is refused, regardless of the shape of its
    capability bounding set: a confined credential with ``CAP_SYS_ADMIN``
    dropped from the bounding set, a worker presenting as root without the
    view, and an ordinary unprivileged caller whose effective set no longer
    holds ``CAP_SYS_ADMIN`` while its bounding set still nominally contains it
    all share one blind read and one refusal, because the bounding set records
    what a future exec might gain, never what this inspection can see. A
    claimed privileged view is accepted only once the kernel has actually
    honoured a ``trusted.`` write on the target's own filesystem, and a worker
    without that view proceeds only when the same probe shows this filesystem
    refuses to store the privileged namespace at all, since nothing can be
    hidden there;
  * a target reached through more than one hard link;
  * metadata beyond the bounded xattr name/count/value/total limits;
  * ownership the calling credential could not restore (a foreign uid/gid
    without ``CAP_CHOWN``);
  * a filesystem that will not actually store what it was asked to store, which
    the read-back on the private temporary file catches before the rename;
  * any drift of the fingerprint between prepare and effect, which invalidates
    the prepared receipt durably (``target_metadata_mismatch``) and writes
    nothing.

Honest platform limits: an observation can only fingerprint the xattrs its
credential may see (``trusted.*`` is visible to ``CAP_SYS_ADMIN`` only), so a
lower-privileged caller cannot fully fingerprint a root-only attribute; the
visibility attestation above therefore refuses that caller before the replace
instead of letting it advertise a preservation it cannot prove. One residual
that used to be accepted by design -- an ordinary unprivileged caller with an
unconfined bounding set, whose fingerprint covered only what that credential
could read, and which in root's independent probe silently lost a root-planted
``trusted.herizon_fixture`` attribute while still reporting
``metadata_preserved``/``verified``/``reversible`` as true -- is now closed:
that shape is refused before any replace or revert too, because a bounding set
that merely nominally retains ``CAP_SYS_ADMIN`` is not a view, and granting the
caller ``CAP_SYS_ADMIN`` to dodge the refusal remains prohibited. The positive
path is preserved exactly where complete supported metadata can be verified: a
kernel-honoured privileged view, or a filesystem the visibility probe proves
cannot store the privileged namespace at all. A deployment that replaces
metadata-bearing files administered by others must therefore run the preserving
service with a credential that can see them. This draft has no ACL *codec*; it
only proves the ACL bytes survived. Phase 1's final service must re-verify
these statements against its own live credential and filesystem set.
"""
from __future__ import annotations

import base64
import errno
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import stat
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, Self

from li.capabilities.broker import CapabilityDecision, CapabilityResult
from li.os_assistance_protocol import Receipt, TargetIdentity

ADAPTER_VERSION = "os-core-operations-adapter/v2"
OPERATION_SCHEMA_VERSION = "herizon.os-operations/v1"
JOURNAL_SCHEMA_VERSION = "herizon.os-operations-journal/v2"

# --- operation identifiers ---------------------------------------------------
OP_FILE_WRITE = "file.atomic_write_regular"
OP_FILE_REVERT = "file.revert_effect"
OP_SERVICE_DIAGNOSTICS = "service.diagnostics_read"
OP_RESOURCE_DIAGNOSTICS = "resource.diagnostics_read"

EFFECT_OPERATIONS: frozenset[str] = frozenset({OP_FILE_WRITE})
READ_ONLY_OPERATIONS: frozenset[str] = frozenset(
    {OP_SERVICE_DIAGNOSTICS, OP_RESOURCE_DIAGNOSTICS}
)
REVERSIBLE_OPERATIONS: frozenset[str] = frozenset({OP_FILE_WRITE})
DESTRUCTIVE_OPERATIONS: frozenset[str] = frozenset({OP_FILE_WRITE, OP_FILE_REVERT})
SUPPORTED_OPERATIONS: frozenset[str] = EFFECT_OPERATIONS | READ_ONLY_OPERATIONS

# --- bounded limits ----------------------------------------------------------
MAX_ENVELOPE_BYTES = 512 * 1024
MAX_PARAMS_BYTES = 256 * 1024
MAX_JSON_DEPTH = 12
MAX_ID_CHARS = 128
MAX_ROOT_ID_CHARS = 96
MAX_PATH_CHARS = 152
MAX_ROOT_DISPLAY_PATH_CHARS = 512
MAX_SEGMENT_CHARS = 64
MAX_TEXT_CHARS = 512
MAX_CONTENT_CHARS = 64 * 1024
MAX_CONTENT_BYTES = 64 * 1024
MAX_BACKUP_BYTES = 64 * 1024
MAX_JOURNAL_RECORDS = 4_096
MAX_JOURNAL_TEXT_BYTES = 4 * 1024
MAX_JOURNAL_RESULT_BYTES = 16 * 1024
MAX_RECEIPT_FACTS_BYTES = 16 * 1024
MAX_RECEIPT_ITEMS = 16
MAX_RECEIPT_ITEM_CHARS = 512
MAX_DIAGNOSTIC_ROWS = 256
MAX_DIAGNOSTIC_PAGE = 64
MAX_EVENT_FIELDS = 8
MAX_EVENT_KEY_CHARS = 64
MAX_EVENT_VALUE_CHARS = 128
INT64_MAX = 9_223_372_036_854_775_807

# --- preserved target metadata -----------------------------------------------
# One atomic replace publishes a new inode, so the previous inode's metadata has
# to travel onto it. These bounds keep that fingerprint bounded; exceeding any
# of them is a fail-closed refusal *before* the target is mutated.
MAX_XATTR_NAME_CHARS = 256
MAX_XATTR_NAMES = 16
MAX_XATTR_VALUE_BYTES = 4096
MAX_XATTR_TOTAL_BYTES = 8192
MAX_METADATA_BLOB_BYTES = 32 * 1024
# The only extended-attribute namespace this adapter will ever write: values in
# ``security.``/``trusted.``/``system.`` are privilege-bearing or kernel-owned,
# so they are fingerprinted and verified but never re-created.
PRESERVABLE_XATTR_NAMESPACE = "user."
if not (hasattr(os, "listxattr") and hasattr(os, "getxattr")):
    _XATTR_FACILITY = "absent"
elif not hasattr(os, "setxattr"):
    _XATTR_FACILITY = "read_only"
else:
    _XATTR_FACILITY = "supported"

# --- kernel attestation of the worker's metadata visibility ------------------
# The kernel leaves the privileged extended-attribute namespaces out of
# ``listxattr`` for any worker whose ``CAP_SYS_ADMIN`` it does not honour, and a
# hidden ``trusted.*`` attribute is then indistinguishable from no attribute at
# all: getxattr answers ENODATA for both. Such a worker can neither fingerprint
# nor read back an attribute the replace destroys, so completeness of the view
# has to be proved *before* the target is mutated, not assumed afterwards.
# The bit number below is from <linux/capability.h>; the sets themselves are read
# from the kernel's own /proc/self/status and confirmed by a syscall, never from
# argv, the environment, a service label, a cgroup or a claimed identity.
_CAP_SYS_ADMIN = 21
_CAPABILITY_SET_FIELDS = ("CapEff", "CapPrm", "CapAmb", "CapBnd")
# The attribute the visibility probe writes on its own private file, then removes.
_VISIBILITY_PROBE_XATTR = "trusted.herizon.metadata-visibility-probe"
_VISIBILITY_PROBE_PREFIX = ".osop-visibility-"

PRINCIPAL_KINDS: frozenset[str] = frozenset({"core_service"})
PRECONDITION_STATES: frozenset[str] = frozenset({"absent", "present"})
SERVICE_STATES: frozenset[str] = frozenset(
    {"running", "idle", "failed", "inactive", "pending", "masked", "unknown"}
)
RESOURCE_KINDS: frozenset[str] = frozenset(
    {"memory", "cpu", "load", "temperature", "storage", "power"}
)

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_SEGMENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@+-]{0,63}\Z")
_EVENT_CODE_RE = re.compile(r"[a-z][a-z0-9._-]{0,63}\Z")

# Provider-supplied authority and any executable/network/package vocabulary are
# screened before schema validation so a denial never depends on field ordering.
FORBIDDEN_FIELDS: frozenset[str] = frozenset(
    (
        # command / shell execution surface
        "command", "commands", "argv", "args", "arguments", "script", "shell",
        "executable", "exe", "program", "binary", "stdin", "stdout", "stderr",
        "env", "environment", "cwd", "working_directory", "interpreter", "alias",
        # network surface
        "url", "uri", "host", "hostname", "port", "socket", "address", "endpoint",
        "proxy", "dns", "interface", "ssid", "peer",
        # package / service / device / account / boot surface
        "package", "packages", "pkg", "version_spec", "unit", "unit_file",
        "service_name", "service", "mount", "mount_point", "device_node",
        "block_device", "filesystem", "partition", "user", "users",
        "group", "uid", "gid", "sudoers", "boot", "module", "sysctl", "cgroup",
        "limit_bytes", "timer", "cron", "path", "absolute_path", "realpath",
        "display_path", "root_path", "path_prefix",
        # authority that only injected guards may supply
        "authority", "authorized", "allowed", "grant", "granted", "capabilities",
        "capability", "privilege", "policy", "generation", "token", "receipt",
        "receipt_token", "confirmation_required", "bypass", "force", "dry_run",
        # content- and secret-bearing fields that must never enter the journal
        "backup_content", "previous_content", "secret", "secrets", "credential",
        "credentials", "password", "api_key", "apikey", "key", "passphrase",
        "cookie", "certificate", "content_bytes", "content_base64", "blob",
    )
)

_OPERATION_REGISTRY: dict[str, dict[str, object]] = {
    OP_FILE_WRITE: {
        "operation": OP_FILE_WRITE,
        "family": "file",
        "mode": "effect",
        "reversible": True,
        "destructive": True,
        "requires_confirmation": True,
        "durably_recorded": True,
        "status": "supported_and_tested",
        "description": (
            "Atomically create or replace one registered regular file with bounded "
            "UTF-8 text content, keeping a private bounded backup for revert."
        ),
        "limits": {
            "content_bytes": MAX_CONTENT_BYTES,
            "existing_file_bytes": MAX_BACKUP_BYTES,
            "path_chars": MAX_PATH_CHARS,
            "xattr_names": MAX_XATTR_NAMES,
            "xattr_value_bytes": MAX_XATTR_VALUE_BYTES,
            "xattrs_total_bytes": MAX_XATTR_TOTAL_BYTES,
        },
        "preserves": (
            "the target's numeric owner uid/gid, full permission mode, single-inode link count and "
            "user. extended attributes (including any stored POSIX ACL bytes the kernel exposes), bound "
            "at prepare, revalidated under the lease before the effect, restored and read back on the "
            "publishing file before the rename, and verified again afterwards; revert restores that same "
            "bound fingerprint"
        ),
    },
    OP_FILE_REVERT: {
        "operation": OP_FILE_REVERT,
        "family": "file",
        "mode": "effect",
        "reversible": False,
        "destructive": True,
        "requires_confirmation": True,
        "durably_recorded": True,
        "status": "supported_and_tested",
        "description": (
            "Undo one applied file transaction from its private backup, but only "
            "while the target identity still matches the recorded post-effect state."
        ),
        "limits": {"requires_matching_receipt": True},
    },
    OP_SERVICE_DIAGNOSTICS: {
        "operation": OP_SERVICE_DIAGNOSTICS,
        "family": "service",
        "mode": "read",
        "reversible": False,
        "destructive": False,
        "requires_confirmation": False,
        "durably_recorded": False,
        "status": "supported_and_tested",
        "description": (
            "Return bounded typed service snapshots from an injected read-only "
            "provider. No service names, unit files, commands or control actions."
        ),
        "limits": {"rows": MAX_DIAGNOSTIC_ROWS, "page": MAX_DIAGNOSTIC_PAGE},
    },
    OP_RESOURCE_DIAGNOSTICS: {
        "operation": OP_RESOURCE_DIAGNOSTICS,
        "family": "resource",
        "mode": "read",
        "reversible": False,
        "destructive": False,
        "requires_confirmation": False,
        "durably_recorded": False,
        "status": "supported_and_tested",
        "description": (
            "Return bounded typed resource snapshots from an injected read-only "
            "provider. No limit writes, cgroup changes or actuator control."
        ),
        "limits": {"rows": MAX_DIAGNOSTIC_ROWS, "page": MAX_DIAGNOSTIC_PAGE},
    },
}

_UNSUPPORTED_FAMILIES: tuple[dict[str, object], ...] = (
    {"family": "shell", "status": "unsupported", "operations": ("any command, script, pipe or interpreter execution",), "reason": "no process spawn exists in this adapter"},
    {"family": "file", "status": "unsupported", "operations": ("delete", "mkdir", "rmdir", "rename", "link", "symlink", "chmod", "chown", "binary_write", "append", "xattr", "acl", "sparse"), "reason": "only the tested bounded text regular-file create/replace transaction exists"},
    {"family": "file.unregistered", "status": "unsupported", "operations": ("write outside a registered root", "absolute path", "caller-named root"), "reason": "roots come from the injected registry only"},
    {"family": "service.control", "status": "unsupported", "operations": ("start", "stop", "restart", "reload", "enable", "disable", "mask"), "reason": "not implemented or tested; only read snapshots are supported"},
    {"family": "package", "status": "unsupported", "operations": ("install", "remove", "update", "repo change"), "reason": "no package-manager integration exists"},
    {"family": "network", "status": "unsupported", "operations": ("bind", "connect", "scan", "route", "firewall", "dns"), "reason": "the adapter is in-process only and opens no sockets"},
    {"family": "storage.device", "status": "unsupported", "operations": ("mount", "eject", "format", "partition", "smart"), "reason": "not implemented or tested"},
    {"family": "accounts", "status": "unsupported", "operations": ("user", "group", "sudoers", "pam"), "reason": "not implemented or tested"},
    {"family": "boot.kernel", "status": "unsupported", "operations": ("boot target", "initctl", "module load", "sysctl"), "reason": "not implemented or tested"},
    {"family": "resource.control", "status": "unsupported", "operations": ("cgroup write", "cpu pin", "oom tune", "limit set", "fan/actuator"), "reason": "not implemented or tested"},
    {"family": "display.window", "status": "unsupported", "operations": ("window move", "display change", "app launch"), "reason": "delegated to the existing capability broker, not redefined here"},
    {"family": "cloud.telemetry", "status": "unsupported", "operations": ("any egress"), "reason": "local-only by design"},
)

# Any operation whose first dotted component matches an unsupported family is
# refused as a known-unsupported family rather than as an anonymous unknown.
_UNSUPPORTED_FAMILY_ROOTS: frozenset[str] = frozenset(
    str(item["family"]).split(".", 1)[0] for item in _UNSUPPORTED_FAMILIES
)

_STATE_PREPARED = "prepared"
_STATE_EFFECT_STARTED = "effect_started"
_STATE_APPLIED = "applied"
_STATE_APPLIED_UNCERTAIN = "applied_uncertain"
_STATE_FAILED = "failed"
_STATE_REVERT_STARTED = "revert_started"
_STATE_REVERTED = "reverted"
_STATE_INVALIDATED = "invalidated"
_STATE_ABORTED = "aborted"
_STATE_UNCERTAIN = "uncertain"

_JOURNAL_STATES: frozenset[str] = frozenset(
    {
        _STATE_PREPARED, _STATE_EFFECT_STARTED, _STATE_APPLIED,
        _STATE_APPLIED_UNCERTAIN, _STATE_FAILED, _STATE_REVERT_STARTED,
        _STATE_REVERTED, _STATE_INVALIDATED, _STATE_ABORTED, _STATE_UNCERTAIN,
    }
)

_RETRYABLE_STATES: frozenset[str] = frozenset({_STATE_PREPARED, _STATE_FAILED})
_REPLAYABLE_STATES: frozenset[str] = frozenset({_STATE_APPLIED, _STATE_APPLIED_UNCERTAIN})
_REVERTIBLE_STATES: frozenset[str] = frozenset({_STATE_APPLIED, _STATE_APPLIED_UNCERTAIN})
# A target may hold only one unfinished transaction at a time.
_ACTIVE_TARGET_STATES: tuple[str, ...] = (
    _STATE_PREPARED, _STATE_FAILED, _STATE_EFFECT_STARTED, _STATE_REVERT_STARTED, _STATE_UNCERTAIN,
)

# Authoritative revocations invalidate a prepared receipt durably. Transient
# guard or provider failures do not: they stay retryable.
_INVALIDATING_DENIAL_CODES: frozenset[str] = frozenset(
    {
        "policy_paused", "policy_restricted", "generation_changed", "policy_changed",
        "principal_mismatch", "principal_untrusted", "capability_denied",
        "protected_target_denied",
    }
)

# Lease phases in which an effect-authorization lease must be held.
LEASE_PHASE_EFFECT = "effect"
LEASE_PHASE_REVERT = "revert"
LEASE_PHASE_RECOVERY = "recovery"
_LEASE_PHASES: frozenset[str] = frozenset(
    {LEASE_PHASE_EFFECT, LEASE_PHASE_REVERT, LEASE_PHASE_RECOVERY}
)


class _CodedError:
    """Mixin giving every adapter failure a bounded machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        if type(code) is not str or not _EVENT_CODE_RE.fullmatch(code):
            code = "internal"
        self.code = code
        self.message = (message if type(message) is str else "")[:512]
        super().__init__(f"{code}: {self.message}")


class OperationAdapterError(_CodedError, Exception):
    """Common ancestor of every fail-closed adapter failure."""


class OperationError(OperationAdapterError, ValueError):
    """Strict-schema, type, text, path or payload failure."""


class OperationDenied(OperationAdapterError, PermissionError):
    """Authorization, policy, confirmation, binding or identity refusal."""


class OperationUnavailable(OperationAdapterError, RuntimeError):
    """A required injected dependency is missing, failed or exceeded its bounds."""


class JournalError(OperationAdapterError, RuntimeError):
    """The durable journal rejected a record or could not be transacted."""


# --- validation primitives ---------------------------------------------------
def _type_name(value: object) -> str:
    return type(value).__name__


def _check_bool(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise OperationError("invalid_type", f"{label} must be a bool")
    return value


def _check_int(value: object, label: str, *, minimum: int = 0, maximum: int = INT64_MAX) -> int:
    if value is None or isinstance(value, bool) or type(value) is not int:
        raise OperationError("invalid_type", f"{label} must be an exact integer")
    if not minimum <= value <= maximum:
        raise OperationError("out_of_range", f"{label} must be from {minimum} to {maximum}")
    return value


def _check_optional_int(value: object, label: str, *, minimum: int = 0, maximum: int = INT64_MAX) -> int | None:
    if value is None:
        return None
    return _check_int(value, label, minimum=minimum, maximum=maximum)


_COMMANDISH_MARKERS = ("`", "$(", "${", "&&", "||", ";", "|", "\n\\", "\\n", "\\r")


def _clean_text(
    value: object,
    label: str,
    *,
    maximum: int = MAX_TEXT_CHARS,
    allow_empty: bool = False,
    allow_newline: bool = False,
    commandish: bool = True,
) -> str:
    """Validate one exact-type bounded text field; identifiers get extra screening."""
    if type(value) is not str:
        raise OperationError("invalid_type", f"{label} must be an exact str")
    if not value and not allow_empty:
        raise OperationError("invalid_text", f"{label} must not be empty")
    if len(value) > maximum:
        raise OperationError("text_too_long", f"{label} exceeds {maximum} characters")
    for char in value:
        code = ord(char)
        if code == 0:
            raise OperationError("invalid_text", f"{label} contains NUL")
        if (code < 32 or code == 127) and not (allow_newline and char in "\t\n\r"):
            raise OperationError("invalid_text", f"{label} contains control characters")
        if 0xD800 <= code <= 0xDFFF:
            raise OperationError("invalid_unicode", f"{label} contains a surrogate code point")
    try:
        encoded = value.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise OperationError("invalid_unicode", f"{label} is not valid Unicode text") from exc
    if commandish and any(marker in value for marker in _COMMANDISH_MARKERS):
        raise OperationError("unsafe_text", f"{label} contains command-like punctuation")
    return encoded.decode("utf-8")


def _clean_content(value: object, label: str) -> str:
    """Validate inert file body text. Content is data, never a command string."""
    text = _clean_text(
        value, label, maximum=MAX_CONTENT_CHARS, allow_empty=True,
        allow_newline=True, commandish=False,
    )
    if len(text.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise OperationError("payload_too_large", f"{label} exceeds {MAX_CONTENT_BYTES} bytes")
    return text


def _check_id(value: object, label: str) -> str:
    text = _clean_text(value, label, maximum=MAX_ID_CHARS)
    if _ID_RE.fullmatch(text) is None:
        raise OperationError("invalid_id", f"{label} is not a valid stable ID")
    return text


def _check_digest(value: object, label: str) -> str:
    text = _clean_text(value, label, maximum=64)
    if _SHA256_RE.fullmatch(text) is None:
        raise OperationError("invalid_digest", f"{label} must be a lowercase SHA-256")
    return text


def _canonical_bytes(payload: Mapping[str, Any]) -> bytes:
    try:
        return json.dumps(
            dict(payload), sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        ).encode("utf-8", errors="strict")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise OperationError("invalid_json", "value is not canonical JSON") from exc


def _canonical_digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_bytes(payload)).hexdigest()


def _digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _reject_forbidden_keys(value: object, depth: int = 0) -> None:
    """Screen forbidden vocabulary anywhere in a caller-supplied JSON tree."""
    if depth > MAX_JSON_DEPTH:
        raise OperationError("payload_too_deep", "request nesting exceeds the supported depth")
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise OperationError("invalid_json", "object keys must be exact strings")
            if key in FORBIDDEN_FIELDS:
                raise OperationError("forbidden_field", f"field {key} is never accepted in an operation request")
            _reject_forbidden_keys(item, depth + 1)
        return
    if type(value) is list:
        for item in value:
            _reject_forbidden_keys(item, depth + 1)
        return
    if value is None or isinstance(value, (bool, int, float, str)):
        return
    raise OperationError("unsupported_type", f"request values must be JSON scalars, got {_type_name(value)}")


def _validate_json_tree(value: object, *, depth: int = 0, budget: list[int] | None = None) -> None:
    if budget is None:
        budget = [4_096]
    budget[0] -= 1
    if budget[0] < 0 or depth > MAX_JSON_DEPTH:
        raise OperationError("payload_too_deep", "receipt exceeds structural limits")
    if value is None or type(value) in {bool, int, str}:
        if type(value) is str and len(value) > MAX_TEXT_CHARS:
            raise OperationError("text_too_long", "receipt text is too long")
        if type(value) is int and not -(2**63) <= value <= INT64_MAX:
            raise OperationError("out_of_range", "receipt integer is out of range")
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise OperationError("invalid_json", "receipt numbers must be finite")
        return
    if type(value) is list:
        if len(value) > MAX_RECEIPT_ITEMS:
            raise OperationError("too_many_items", "receipt list is too long")
        for item in value:
            _validate_json_tree(item, depth=depth + 1, budget=budget)
        return
    if type(value) is dict:
        if len(value) > MAX_EVENT_FIELDS * 4:
            raise OperationError("too_many_items", "receipt object is too large")
        for key, item in value.items():
            if type(key) is not str or len(key) > MAX_EVENT_KEY_CHARS:
                raise OperationError("invalid_json", "receipt key is invalid")
            _validate_json_tree(item, depth=depth + 1, budget=budget)
        return
    raise OperationError("unsupported_type", "receipt contains a non-JSON value")


def decode_envelope(raw: object) -> dict[str, Any]:
    """Decode one bounded operation envelope from bytes/str with duplicate-key denial."""
    if type(raw) is bytes:
        data = raw
    elif type(raw) is str:
        try:
            data = raw.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise OperationError("invalid_utf8", "envelope is not valid UTF-8") from exc
    else:
        raise OperationError("invalid_envelope", "encoded envelope must be exact bytes or str")
    if len(data) > MAX_ENVELOPE_BYTES:
        raise OperationError("payload_too_large", "envelope exceeds the byte limit")
    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise OperationError("invalid_utf8", "envelope is not valid UTF-8") from exc

    def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in pairs:
            if key in result:
                raise OperationError("duplicate_key", "envelope JSON contains a duplicate key")
            result[key] = item
        return result

    def _reject_constant(name: str) -> Any:
        raise OperationError("invalid_json", "non-finite JSON numbers are not allowed")

    try:
        decoded = json.loads(
            text, object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
    except OperationError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise OperationError("invalid_json", "envelope is not valid JSON") from exc
    if type(decoded) is not dict:
        raise OperationError("invalid_envelope", "envelope must be a JSON object")
    return decoded


def _as_mapping(payload: object, label: str) -> dict[str, Any]:
    """Accept an already-decoded mapping, rejecting subclasses and nesting tricks."""
    if type(payload) is dict:
        candidate: dict[str, Any] = dict(payload)
    elif type(payload) in {bytes, str}:
        candidate = decode_envelope(payload)
    else:
        raise OperationError("invalid_envelope", f"{label} must be a dict, bytes or str")
    _reject_forbidden_keys(candidate)
    return candidate


def _exact_keys(value: Mapping[str, Any], expected: frozenset[str], label: str) -> None:
    actual = set(value)
    if actual != expected:
        raise OperationError(
            "unknown_field" if actual - expected else "missing_field",
            f"{label} fields are invalid; missing={sorted(expected - actual)}, extra={sorted(actual - expected)}",
        )


# --- typed request values ----------------------------------------------------
@dataclass(frozen=True)
class RequesterPrincipal:
    """Identity claimed by the envelope. It is a claim, never authority."""

    kind: str
    principal_id: str

    def to_public_dict(self) -> dict[str, object]:
        return {"kind": self.kind, "id": self.principal_id}


@dataclass(frozen=True)
class FilePrecondition:
    """Exact current-identity demands for the target of a file transaction."""

    expected_state: str
    device: int | None
    inode: int | None
    mode: int | None
    size: int | None
    sha256: str | None

    def __post_init__(self) -> None:
        if self.expected_state not in PRECONDITION_STATES:
            raise OperationError("invalid_precondition", "precondition.expected_state is invalid")
        if self.expected_state == "present":
            for name in ("device", "inode", "mode", "size", "sha256"):
                if getattr(self, name) is None:
                    raise OperationError("invalid_precondition", f"precondition.{name} is required when present")
            if self.mode is not None and not 0 <= self.mode <= 0o7777:
                raise OperationError("invalid_precondition", "precondition.mode must be a 12-bit permission value")
            if self.size is not None and self.size > MAX_BACKUP_BYTES:
                raise OperationError("out_of_range", "precondition.size exceeds the reversible limit")
        else:
            for name in ("device", "inode", "mode", "size", "sha256"):
                if getattr(self, name) is not None:
                    raise OperationError("invalid_precondition", f"precondition.{name} must be null when absent")

    def to_public_dict(self) -> dict[str, object]:
        return {
            "expected_state": self.expected_state,
            "device": self.device,
            "inode": self.inode,
            "mode": self.mode,
            "size": self.size,
            "sha256": self.sha256,
        }

    @classmethod
    def from_payload(cls, payload: object) -> FilePrecondition:
        value = _as_mapping(payload, "target.precondition")
        _exact_keys(
            value,
            frozenset({"expected_state", "device", "inode", "mode", "size", "sha256"}),
            "target.precondition",
        )
        expected_state = _clean_text(value["expected_state"], "precondition.expected_state", maximum=16)
        return cls(
            expected_state=expected_state,
            device=_check_optional_int(value["device"], "precondition.device"),
            inode=_check_optional_int(value["inode"], "precondition.inode"),
            mode=_check_optional_int(value["mode"], "precondition.mode", maximum=0o7777),
            size=_check_optional_int(value["size"], "precondition.size", maximum=MAX_BACKUP_BYTES),
            sha256=None if value["sha256"] is None else _check_digest(value["sha256"], "precondition.sha256"),
        )

    @classmethod
    def from_observation(cls, observation: TargetObservation) -> FilePrecondition:
        if not observation.present:
            return cls("absent", None, None, None, None, None)
        return cls(
            "present",
            observation.device,
            observation.inode,
            observation.mode,
            observation.size,
            observation.sha256,
        )


@dataclass(frozen=True)
class OperationTarget:
    """Exact registered-file target: root id plus contained relative path."""

    root_id: str
    relative_path: str
    precondition: FilePrecondition

    def __post_init__(self) -> None:
        if not self.segments:
            raise OperationError("invalid_path", "target.relative_path is empty")

    @property
    def segments(self) -> tuple[str, ...]:
        return tuple(self.relative_path.split("/"))

    @property
    def stable_id(self) -> str:
        return f"file:{self.root_id}:{self.relative_path}"

    @property
    def leaf(self) -> str:
        return self.segments[-1]

    def to_public_dict(self) -> dict[str, object]:
        return {
            "root_id": self.root_id,
            "relative_path": self.relative_path,
            "precondition": self.precondition.to_public_dict(),
        }

    def binding_digest(self) -> str:
        return _canonical_digest(self.to_public_dict())

    def target_identity(self) -> TargetIdentity:
        """Canonical protocol identity; its digest binds the precondition too."""
        return TargetIdentity(
            kind="registered_regular_file",
            stable_id=self.stable_id,
            display_name=self.relative_path,
            identity_digest=self.binding_digest(),
        )

    @classmethod
    def from_payload(cls, payload: object) -> OperationTarget:
        value = _as_mapping(payload, "target")
        _exact_keys(value, frozenset({"root_id", "relative_path", "precondition"}), "target")
        root_id = _clean_text(value["root_id"], "target.root_id", maximum=MAX_ROOT_ID_CHARS)
        if _ID_RE.fullmatch(root_id) is None:
            raise OperationError("invalid_id", "target.root_id is not a valid stable ID")
        return cls(
            root_id=root_id,
            relative_path=_validate_relative_path(value["relative_path"]),
            precondition=FilePrecondition.from_payload(value["precondition"]),
        )


@dataclass(frozen=True)
class OperationRequest:
    """One fully validated, immutable operation envelope."""

    schema_version: str
    request_id: str
    operation_id: str
    request_key: str
    principal: RequesterPrincipal
    operation: str
    target: OperationTarget | None
    confirmation: bool
    content: str | None = None
    content_sha256: str | None = None
    desired_mode: int | None = None
    page_limit: int = MAX_DIAGNOSTIC_PAGE

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "request_id": self.request_id,
            "operation_id": self.operation_id,
            "request_key": self.request_key,
            "principal": self.principal.to_public_dict(),
            "operation": self.operation,
            "target": None if self.target is None else self.target.to_public_dict(),
            "params": self._public_params(),
            "confirmation": self.confirmation,
        }

    def _public_params(self) -> dict[str, object]:
        if self.operation == OP_FILE_WRITE:
            return {
                "content_sha256": self.content_sha256,
                "content_bytes": len((self.content or "").encode("utf-8")),
                "mode": self.desired_mode,
            }
        return {"limit": self.page_limit}

    @property
    def digest(self) -> str:
        return _canonical_digest(self.to_public_dict())

    def stable_target_id(self) -> str:
        return "*" if self.target is None else self.target.stable_id


def _validate_relative_path(value: object) -> str:
    text = _clean_text(value, "target.relative_path", maximum=MAX_PATH_CHARS)
    if text.startswith("/") or text.endswith("/") or "\\" in text or ":" in text:
        raise OperationError("unsafe_path", "target.relative_path must be a clean relative path")
    segments = text.split("/")
    if len(segments) > 16:
        raise OperationError("unsafe_path", "target.relative_path is nested too deeply")
    for segment in segments:
        if segment in {"", ".", ".."}:
            raise OperationError("unsafe_path", "target.relative_path contains a traversal segment")
        if len(segment) > MAX_SEGMENT_CHARS:
            raise OperationError("unsafe_path", "target.relative_path segment is too long")
        if _SEGMENT_RE.fullmatch(segment) is None:
            raise OperationError("unsafe_path", "target.relative_path segment contains unsupported characters")
    return text


def _parse_operation_name(value: object) -> str:
    name = _clean_text(value, "operation", maximum=128)
    if name in SUPPORTED_OPERATIONS:
        return name
    family = name.split(".", 1)[0]
    if family in _UNSUPPORTED_FAMILY_ROOTS:
        raise OperationDenied(
            "unsupported_family",
            f"operation family is unsupported and untested: {family}",
        )
    raise OperationError("unknown_operation", "operation is not a registered adapter operation")


def parse_operation_request(payload: object) -> OperationRequest:
    """Validate one strict envelope from a mapping, JSON text or JSON bytes."""
    value = _as_mapping(payload, "operation request")
    _exact_keys(
        value,
        frozenset(
            {
                "schema_version", "request_id", "operation_id", "request_key",
                "principal", "operation", "target", "params", "confirmation",
            }
        ),
        "operation request",
    )
    if value["schema_version"] != OPERATION_SCHEMA_VERSION:
        raise OperationError("unsupported_version", "unsupported operation schema version")

    principal_payload = _as_mapping(value["principal"], "principal")
    _exact_keys(principal_payload, frozenset({"kind", "id"}), "principal")
    kind = _clean_text(principal_payload["kind"], "principal.kind", maximum=32)
    if kind not in PRINCIPAL_KINDS:
        raise OperationDenied("unsupported_principal", "principal.kind is not the same-core service")
    principal = RequesterPrincipal(
        kind=kind,
        principal_id=_check_id(principal_payload["id"], "principal.id"),
    )

    operation = _parse_operation_name(value["operation"])
    confirmation = _check_bool(value["confirmation"], "confirmation")
    params = _as_mapping(value["params"], "params")
    if len(_canonical_bytes(params)) > MAX_PARAMS_BYTES:
        raise OperationError("payload_too_large", "params exceed the byte limit")

    target: OperationTarget | None = None
    content: str | None = None
    content_sha256: str | None = None
    desired_mode: int | None = None
    page_limit = MAX_DIAGNOSTIC_PAGE

    if operation == OP_FILE_WRITE:
        if value["target"] is None:
            raise OperationError("missing_field", "file transactions require a target")
        _exact_keys(params, frozenset({"content", "content_sha256", "mode"}), "params")
        target = OperationTarget.from_payload(value["target"])
        content = _clean_content(params["content"], "params.content")
        content_sha256 = _check_digest(params["content_sha256"], "params.content_sha256")
        if content_sha256 != _digest_bytes(content.encode("utf-8")):
            raise OperationError("content_digest_mismatch", "params.content_sha256 does not match params.content")
        desired_mode = _check_optional_int(params["mode"], "params.mode", minimum=0, maximum=0o7777)
        if desired_mode is not None and desired_mode & ~0o777:
            raise OperationError(
                "invalid_mode", "params.mode may only select regular-file permission bits"
            )
        if not confirmation:
            raise OperationDenied("confirmation_required", "a destructive file transaction requires confirmation")
    else:
        if value["target"] is not None:
            raise OperationError("unknown_field", "read-only diagnostics accept no target")
        _exact_keys(params, frozenset({"limit"}), "params")
        page_limit = _check_int(params["limit"], "params.limit", minimum=1, maximum=MAX_DIAGNOSTIC_PAGE)
        if confirmation:
            raise OperationError("invalid_confirmation", "read-only diagnostics must not claim confirmation")

    request = OperationRequest(
        schema_version=OPERATION_SCHEMA_VERSION,
        request_id=_check_id(value["request_id"], "request_id"),
        operation_id=_check_id(value["operation_id"], "operation_id"),
        request_key=_check_id(value["request_key"], "request_key"),
        principal=principal,
        operation=operation,
        target=target,
        confirmation=confirmation,
        content=content,
        content_sha256=content_sha256,
        desired_mode=desired_mode,
        page_limit=page_limit,
    )
    if len(_canonical_bytes(request.to_public_dict())) > MAX_ENVELOPE_BYTES:
        raise OperationError("payload_too_large", "request exceeds the byte limit")
    return request


def _require_request(value: object, label: str) -> OperationRequest:
    if type(value) is OperationRequest:
        return value
    if isinstance(value, OperationRequest):
        raise OperationError("invalid_type", f"{label} must be an exact OperationRequest")
    return parse_operation_request(value)


# --- injected guard values ---------------------------------------------------
@dataclass(frozen=True)
class PrincipalContext:
    """What the service reports about the caller of this in-process adapter."""

    principal_id: str
    kind: str
    trusted: bool

    def __post_init__(self) -> None:
        if type(self.principal_id) is not str or _ID_RE.fullmatch(self.principal_id) is None:
            raise OperationDenied("invalid_guard_output", "guard principal_id is not a stable ID")
        if type(self.kind) is not str or self.kind not in PRINCIPAL_KINDS:
            raise OperationDenied("invalid_guard_output", "guard principal kind is not a core service")
        if type(self.trusted) is not bool:
            raise OperationDenied("invalid_guard_output", "guard trust flag must be an exact bool")


@dataclass(frozen=True)
class OwnerPolicy:
    """Owner grant snapshot. ``full()`` is the default: no shrink to a whitelist."""

    owner_id: str
    generation: int
    paused: bool
    denied_operations: frozenset[str]
    denied_root_ids: frozenset[str]

    def __post_init__(self) -> None:
        if type(self.owner_id) is not str or _ID_RE.fullmatch(self.owner_id) is None:
            raise OperationDenied("invalid_guard_output", "policy owner_id is not a stable ID")
        if type(self.generation) is not int or isinstance(self.generation, bool) or not 0 <= self.generation <= INT64_MAX:
            raise OperationDenied("invalid_guard_output", "policy generation must be an exact integer")
        if type(self.paused) is not bool:
            raise OperationDenied("invalid_guard_output", "policy pause flag must be an exact bool")
        for name in ("denied_operations", "denied_root_ids"):
            allowed = getattr(self, name)
            if type(allowed) is not frozenset:
                raise OperationDenied("invalid_guard_output", f"policy.{name} must be an exact frozenset")
            for item in allowed:
                if type(item) is not str or _ID_RE.fullmatch(item.replace("/", "-")) is None:
                    raise OperationDenied("invalid_guard_output", f"policy.{name} contains an invalid entry")

    @classmethod
    def full(cls, owner_id: str = "owner", generation: int = 0, paused: bool = False) -> OwnerPolicy:
        return cls(
            owner_id=owner_id,
            generation=generation,
            paused=paused,
            denied_operations=frozenset(),
            denied_root_ids=frozenset(),
        )

    def restricts(self, operation: str, root_id: str | None) -> bool:
        if operation in self.denied_operations:
            return True
        return root_id is not None and root_id in self.denied_root_ids

    def to_public_dict(self) -> dict[str, object]:
        return {
            "owner_id": self.owner_id,
            "generation": self.generation,
            "paused": self.paused,
            "denied_operations": sorted(self.denied_operations),
            "denied_root_ids": sorted(self.denied_root_ids),
        }

    @property
    def digest(self) -> str:
        return _canonical_digest(self.to_public_dict())


@dataclass(frozen=True)
class RegisteredRoot:
    """Service-owned root; the adapter never accepts a path from a request."""

    root_id: str
    display_path: str
    device: int
    inode: int
    generation: int
    writable: bool

    def __post_init__(self) -> None:
        if type(self.root_id) is not str or _ID_RE.fullmatch(self.root_id) is None:
            raise OperationDenied("invalid_guard_output", "root_id is not a stable ID")
        if type(self.display_path) is not str or not self.display_path.startswith("/") or len(self.display_path) > MAX_PATH_CHARS:
            raise OperationDenied("invalid_guard_output", "registered root must be an absolute bounded path")
        for name in ("device", "inode", "generation"):
            item = getattr(self, name)
            if type(item) is not int or isinstance(item, bool) or item < 0:
                raise OperationDenied("invalid_guard_output", f"registered root {name} must be a non-negative int")
        if type(self.writable) is not bool:
            raise OperationDenied("invalid_guard_output", "registered root writability must be an exact bool")

    def binding_digest(self) -> str:
        return compute_root_binding_digest(self.root_id, self.device, self.inode)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "root_id": self.root_id,
            "binding_digest": self.binding_digest(),
            "generation": self.generation,
            "writable": self.writable,
        }


def compute_root_binding_digest(root_id: str, device: int, inode: int) -> str:
    return _digest_bytes(_canonical_bytes({"root_id": root_id, "device": device, "inode": inode}))


@dataclass(frozen=True)
class CapabilityAsk:
    """Narrow typed question the adapter asks its injected capability guard."""

    capability_id: str
    local_task_id: str
    requester: str
    requester_id: str
    root_id: str | None
    target_stable_id: str
    phase: str
    generation: int

    def to_public_dict(self) -> dict[str, object]:
        return {
            "capability_id": self.capability_id,
            "local_task_id": self.local_task_id,
            "requester": self.requester,
            "requester_id": self.requester_id,
            "root_id": self.root_id,
            "target_stable_id": self.target_stable_id,
            "phase": self.phase,
            "generation": self.generation,
        }


def capability_allow(ask: CapabilityAsk, reason: str, data: Mapping[str, Any] | None = None) -> CapabilityDecision:
    """Build a canonical allow decision with the existing broker type."""
    return CapabilityDecision(
        allowed=True,
        capability_id=ask.capability_id,
        reason=reason,
        local_task_id=ask.local_task_id,
        result=CapabilityResult(
            data=dict(data or {"phase": ask.phase, "root_id": ask.root_id}),
            status="allowed",
            provenance="injected.core_service",
        ),
        requester=ask.requester,
        requester_id=ask.requester_id,
    )


def capability_deny(ask: CapabilityAsk, reason: str) -> CapabilityDecision:
    """Build a canonical deny decision with the existing broker type."""
    return CapabilityDecision(
        allowed=False,
        capability_id=ask.capability_id,
        reason=reason,
        local_task_id=ask.local_task_id,
        result=None,
        requester=ask.requester,
        requester_id=ask.requester_id,
    )


class PrincipalGuard(Protocol):
    """Injected identity source for the authenticated same-core caller."""

    def current_principal(self) -> PrincipalContext: ...


class OwnerPolicyGuard(Protocol):
    """Injected owner grant, pause and generation source."""

    def current_policy(self) -> OwnerPolicy: ...


class CapabilityGuard(Protocol):
    """Injected typed capability decision source (broker decision semantics)."""

    def decide(self, ask: CapabilityAsk) -> CapabilityDecision: ...


class RootRegistry(Protocol):
    """Injected registered-root table; resolves ids to service-owned paths."""

    def lookup_root(self, root_id: str) -> RegisteredRoot | None: ...


class ServiceProvider(Protocol):
    """Injected read-only service snapshot provider. No control surface."""

    def service_snapshots(self) -> Sequence[Any]: ...


class ResourceProvider(Protocol):
    """Injected read-only resource snapshot provider. No limit writes."""

    def resource_snapshots(self) -> Sequence[Any]: ...


class EventSink(Protocol):
    """Injected bounded audit sink. Failures here never grant anything."""

    def emit(self, event: OperationEvent) -> None: ...


# --- effect-authorization lease and control-plane protection ------------------
@dataclass(frozen=True)
class EffectLeaseAsk:
    """The typed question the adapter asks its injected lease provider.

    One ask is built per filesystem effect attempt (apply, revert or a
    recovery classification that writes). The provider is expected to
    serialize the returned lease against the same lock that owner policy
    pause/restriction/generation changes take.
    """

    phase: str
    operation: str
    operation_id: str
    request_digest: str
    principal_id: str
    root_id: str | None
    target_stable_id: str

    def __post_init__(self) -> None:
        if self.phase not in _LEASE_PHASES:
            raise OperationError("invalid_lease_ask", "lease phase is not a recognized effect phase")
        for name in ("operation", "operation_id", "principal_id"):
            _check_id(getattr(self, name), f"lease ask {name}")
        _check_digest(self.request_digest, "lease ask request_digest")
        if self.root_id is not None:
            _check_id(self.root_id, "lease ask root_id")
        if type(self.target_stable_id) is not str or not self.target_stable_id:
            raise OperationError("invalid_lease_ask", "lease ask target_stable_id must be non-empty text")

    def to_public_dict(self) -> dict[str, object]:
        return {
            "phase": self.phase,
            "operation": self.operation,
            "operation_id": self.operation_id,
            "request_digest": self.request_digest,
            "principal_id": self.principal_id,
            "root_id": self.root_id,
            "target_stable_id": self.target_stable_id,
        }


class EffectAuthorizationLease(Protocol):
    """One held serialization lease over a filesystem effect attempt.

    The adapter holds it from fresh authority revalidation through the root
    and target identity checks, the filesystem commit or rollback, and the
    durable journal outcome. ``held()`` is an exact bool attestation that the
    serialization lock/lease is still owned at this instant; the adapter
    attests at entry, immediately before the effect intent marker (or a
    recovery classification write) and after the body commits. An
    implementation must map these calls onto the same lock the owner's
    policy-pause/restriction/generation changes acquire.
    """

    def __enter__(self) -> Self: ...

    def __exit__(self, *exc_info: object) -> None: ...

    def held(self) -> bool: ...


class EffectLeaseProvider(Protocol):
    """Mandatory service-owned source of effect-authorization leases.

    Acquisition must block until the serialization lock is actually owned;
    returning an unlocked or attestation-free object is a contract violation
    the adapter refuses fail-closed before any effect.
    """

    def acquire_effect_lease(self, ask: EffectLeaseAsk) -> EffectAuthorizationLease: ...


@dataclass(frozen=True)
class ProtectedTargetAsk:
    """The typed control-plane protection question asked under the held lease."""

    phase: str
    operation: str
    principal_id: str
    root_id: str
    relative_path: str
    target_stable_id: str

    def __post_init__(self) -> None:
        if self.phase not in {LEASE_PHASE_EFFECT, LEASE_PHASE_REVERT}:
            raise OperationError("invalid_protected_ask", "protected ask phase is not an effect phase")
        _check_id(self.operation, "protected ask operation")
        _check_id(self.principal_id, "protected ask principal_id")
        _check_id(self.root_id, "protected ask root_id")
        _validate_relative_path(self.relative_path)
        if type(self.target_stable_id) is not str or not self.target_stable_id:
            raise OperationError("invalid_protected_ask", "protected ask target id must be non-empty text")


class ProtectedTargetAuthority(Protocol):
    """Mandatory service-owned denial of owner control-plane targets.

    ``is_protected`` must return an exact bool. True refuses generic file
    create/replace/revert of owner policy, enrollment/identity/trust state,
    policy-management authorization or the core's privileged service
    implementation, regardless of any capability allow; False leaves full
    default authority for ordinary OS paths. The production protected-path
    list is owned by the same-core service and is never embedded here.
    """

    def is_protected(self, ask: ProtectedTargetAsk) -> bool: ...


# --- durable private journal -------------------------------------------------
MAX_JOURNAL_RECORD_BYTES = 64 * 1024

_JOURNAL_DIRECTORY_MODE = 0o700
_JOURNAL_FILE_MODE = 0o600
_JOURNAL_NAME = "operations.sqlite3"
_BLOBS_DIRECTORY = "blobs"
# Two private blobs make one replacement reversible: the previous bytes and the
# metadata fingerprint those bytes belonged to. Both are 0600 in the 0700 blobs
# directory and both are forgotten the moment a rollback has been verified.
_BLOB_KIND_BACKUP = "pre"
_BLOB_KIND_METADATA = "meta"

_JOURNAL_COLUMNS: tuple[str, ...] = (
    "operation_id", "request_key", "request_digest", "operation", "principal_id",
    "root_id", "target_stable_id", "target_digest", "precondition_json",
    "policy_digest", "generation", "root_generation", "confirmation_required",
    "receipt_digest", "content_digest", "content_size", "desired_mode", "blob_name",
    "metadata_digest", "metadata_blob_name",
    "pre_existed", "observation_json", "effect_performed", "state", "result_json",
    "uncertainty_json", "error_code", "revert_result_json", "created_at_ms",
    "updated_at_ms", "schema_version",
)

# Sentinel: ``finish()`` must distinguish "leave blob_name alone" from "clear it".
_UNSET = object()


def _bounded_column(value: object, label: str, *, limit: int = MAX_JOURNAL_TEXT_BYTES) -> str | None:
    if value is None:
        return None
    if type(value) is not str:
        raise JournalError("invalid_record", f"{label} must be text or null")
    if len(value.encode("utf-8")) > limit:
        raise JournalError("record_too_large", f"{label} exceeds {limit} bytes")
    return value


def _json_column(value: object, label: str, *, limit: int = MAX_JOURNAL_TEXT_BYTES) -> str:
    text = _canonical_bytes({"v": value}).decode("ascii")
    return _bounded_column(text, label, limit=limit) or ""


def _from_json_column(text: object, label: str) -> Any:
    if text is None:
        return None
    if type(text) is not str or len(text.encode("utf-8")) > MAX_JOURNAL_RESULT_BYTES:
        raise JournalError("record_too_large", f"{label} is out of bounds")
    try:
        return json.loads(text).get("v")
    except (ValueError, UnicodeError, AttributeError) as exc:
        raise JournalError("invalid_record", f"{label} is not readable journal JSON") from exc


@dataclass(frozen=True)
class TargetMetadata:
    """One regular file's exact, bounded metadata identity.

    ``xattrs`` is the complete set the calling credential could read, sorted by
    name. It is the fingerprint the transaction must reproduce: the numeric
    owner, the full permission mode and every attribute byte (which is what a
    stored POSIX ACL looks like from here). Values are never shown in a repr and
    never enter a request, a receipt fact or a journal column.
    """

    uid: int
    gid: int
    mode: int
    nlink: int = 1
    xattrs: tuple[tuple[str, bytes], ...] = field(default=(), compare=True, repr=False)

    def __post_init__(self) -> None:
        # A fingerprint must not depend on the order its attributes were handed
        # over, so the set is canonicalised by name at construction.
        object.__setattr__(self, "xattrs", tuple(sorted(self.xattrs)))

    def canonical_payload(self) -> dict[str, object]:
        return {
            "owner_uid": self.uid,
            "owner_gid": self.gid,
            "mode": self.mode,
            "nlink": self.nlink,
            "xattrs": [
                [name, base64.b64encode(value).decode("ascii")] for name, value in self.xattrs
            ],
        }

    def digest(self) -> str:
        return _canonical_digest(self.canonical_payload())

    def bytes_form(self) -> bytes:
        data = _canonical_bytes(self.canonical_payload())
        if len(data) > MAX_METADATA_BLOB_BYTES:
            raise OperationDenied("metadata_too_large", "metadata fingerprint exceeds the private bound")
        return data

    def preserved_xattrs(self) -> tuple[tuple[str, bytes], ...]:
        """Attributes this adapter is allowed to re-create: the user namespace only."""
        return tuple(item for item in self.xattrs if item[0].startswith(PRESERVABLE_XATTR_NAMESPACE))

    def foreign_namespaces(self) -> tuple[str, ...]:
        """Namespaces that are present but that this adapter will never re-create."""
        found = {
            name.split(".", 1)[0]
            for name, _ in self.xattrs
            if not name.startswith(PRESERVABLE_XATTR_NAMESPACE)
        }
        return tuple(sorted(found))


def _metadata_from_blob(data: bytes) -> TargetMetadata:
    """Re-read one persisted fingerprint from its private blob bytes."""
    try:
        payload = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise JournalError("invalid_record", "stored metadata fingerprint is unreadable") from exc
    return _metadata_from_payload(payload)


def _metadata_from_payload(payload: object) -> TargetMetadata:
    """Strictly re-read one persisted fingerprint. Never accepts caller input.

    This is adapter-owned durable data, not a request envelope, so it is checked
    against its own exact schema here instead of through the request screening
    (whose forbidden vocabulary is about what a caller may name).
    """
    if type(payload) is not dict:
        raise JournalError("invalid_metadata", "persisted metadata fingerprint must be an object")
    _exact_keys(
        payload, frozenset({"owner_uid", "owner_gid", "mode", "nlink", "xattrs"}), "target_metadata"
    )
    uid = _check_int(payload["owner_uid"], "metadata.owner_uid")
    gid = _check_int(payload["owner_gid"], "metadata.owner_gid")
    mode = _check_int(payload["mode"], "metadata.mode", maximum=0o7777)
    nlink = _check_int(payload["nlink"], "metadata.nlink", maximum=INT64_MAX)
    raw = payload["xattrs"]
    if type(raw) is not list or len(raw) > MAX_XATTR_NAMES:
        raise JournalError("invalid_metadata", "persisted xattr set is out of bounds")
    items: list[tuple[str, bytes]] = []
    total = 0
    for entry in raw:
        if type(entry) is not list or len(entry) != 2:
            raise JournalError("invalid_metadata", "persisted xattr entry is invalid")
        name, encoded = entry
        if type(name) is not str or not 0 < len(name) <= MAX_XATTR_NAME_CHARS or "\x00" in name:
            raise JournalError("invalid_metadata", "persisted xattr name is out of bounds")
        if type(encoded) is not str:
            raise JournalError("invalid_metadata", "persisted xattr value is not encoded text")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, UnicodeError) as exc:
            raise JournalError("invalid_metadata", "persisted xattr value is not decodable") from exc
        if len(data) > MAX_XATTR_VALUE_BYTES:
            raise JournalError("invalid_metadata", "persisted xattr value is out of bounds")
        total += len(name) + len(data)
        if total > MAX_XATTR_TOTAL_BYTES:
            raise JournalError("invalid_metadata", "persisted xattrs exceed the total bound")
        items.append((name, data))
    items.sort()
    return TargetMetadata(uid=uid, gid=gid, mode=mode, nlink=nlink, xattrs=tuple(items))


def _credential_groups() -> frozenset[int]:
    try:
        return frozenset(os.getgroups())
    except OSError:
        return frozenset()


def _ownership_restore_feasible(uid: int, gid: int) -> bool:
    """Can this credential put exactly this numeric owner/group on a new inode?

    ``chown``-ing a file we just created to a foreign uid needs ``CAP_CHOWN``; a
    non-privileged service can only keep its own uid and pick among its own
    groups. There is no privilege helper here, so anything else is refused.
    """
    if os.geteuid() == 0:
        return True
    if uid != os.geteuid():
        return False
    return gid == os.getegid() or gid in _credential_groups()


def _xattr_view(handle: int) -> str:
    """The one path form of an already-held fd.

    ``os.listxattr``/``os.getxattr`` take no ``dir_fd``, so attribute inspection
    goes through ``/proc/self/fd/N``. The caller holds the descriptor itself and
    has already compared its inode against the dirfd-verified stat, so resolving
    this link can only reach the inode it is standing for; nothing here follows
    a symlink in the target directory.
    """
    return f"/proc/self/fd/{handle}"


def _capture_xattrs(view: str) -> tuple[tuple[str, bytes], ...]:
    if _XATTR_FACILITY != "supported":
        raise OperationDenied(
            "metadata_facility_unsupported",
            f"this platform cannot both read and write extended attributes ({_XATTR_FACILITY})",
        )
    try:
        names = os.listxattr(view)
    except OSError as exc:
        raise OperationUnavailable(
            "target_metadata_unobservable", f"extended attributes could not be listed: {_errno_name(exc)}"
        ) from exc
    if len(names) > MAX_XATTR_NAMES:
        raise OperationDenied(
            "metadata_too_large", f"a target with more than {MAX_XATTR_NAMES} extended attributes is not preservable"
        )
    items: list[tuple[str, bytes]] = []
    total = 0
    for name in names:
        if type(name) is not str or not 0 < len(name) <= MAX_XATTR_NAME_CHARS or "\x00" in name:
            raise OperationDenied("metadata_too_large", "an extended-attribute name exceeds the supported bound")
        try:
            value = os.getxattr(view, name)
        except OSError as exc:
            raise OperationUnavailable(
                "target_metadata_unobservable", f"extended attribute could not be read: {_errno_name(exc)}"
            ) from exc
        if len(value) > MAX_XATTR_VALUE_BYTES:
            raise OperationDenied(
                "metadata_too_large",
                f"the {name.split('.', 1)[0]} namespace exceeds the {MAX_XATTR_VALUE_BYTES}-byte attribute bound",
            )
        total += len(name) + len(value)
        if total > MAX_XATTR_TOTAL_BYTES:
            raise OperationDenied("metadata_too_large", "extended attributes exceed the supported total bound")
        items.append((name, value))
    items.sort()
    return tuple(items)


def _require_metadata_preservable(metadata: TargetMetadata) -> None:
    """Refuse in advance anything this adapter could not faithfully reproduce.

    Read-only: always consulted before a receipt is prepared and again before an
    effect, so an unfulfillable transaction never reaches the target.
    """
    foreign = metadata.foreign_namespaces()
    if foreign:
        raise OperationDenied(
            "metadata_unsupported",
            "cannot faithfully preserve non-user xattr namespace(s): "
            + ", ".join(foreign)
            + " (a stored POSIX ACL or privilege-bearing attribute cannot be re-created here)",
        )
    if metadata.nlink != 1:
        raise OperationDenied(
            "metadata_unsupported",
            f"the target carries {metadata.nlink} hard links; an atomic replace would silently "
            "split them and no rename can restore a link count",
        )
    if not _ownership_restore_feasible(metadata.uid, metadata.gid):
        raise OperationDenied(
            "metadata_unpreservable",
            "this credential cannot restore the target's numeric owner/group without a privilege helper",
        )


@dataclass(frozen=True)
class MetadataVisibility:
    """What the *actual* worker credential can prove about a target's metadata.

    Only ``observable`` answers the question a preserving replace has to answer:
    this worker may enumerate every extended-attribute namespace the kernel can
    store on the target's own filesystem, so the fingerprint it binds is
    complete. ``locked_out`` records that the worker's bounding set no longer
    contains ``CAP_SYS_ADMIN`` at all, which is the shape of a service unit that
    narrowed ``CapabilityBoundingSet`` and can therefore never get the view
    back; it is diagnostic detail for the refusal, never a second acceptance
    path, because every credential that is not ``observable`` is refused
    whatever the shape of its bounding set. Capability numbers are read from
    the kernel and never printed as a claim of authority: a worker whose bits
    say privileged is only accepted once the kernel has actually honoured a
    privileged-namespace write.
    """

    observable: bool
    locked_out: bool
    euid: int
    effective: int
    permitted: int
    ambient: int
    bounding: int

    def credential_text(self) -> str:
        return (
            f"euid {self.euid} CapEff=0x{self.effective:x} CapPrm=0x{self.permitted:x} "
            f"CapAmb=0x{self.ambient:x} CapBnd=0x{self.bounding:x}"
        )


def _kernel_capability_sets() -> dict[str, int]:
    """This worker's real capability sets, exactly as the kernel wrote them."""
    try:
        with open("/proc/self/status", encoding="ascii", errors="strict") as stream:
            lines = stream.readlines()
    except OSError as exc:
        raise OperationUnavailable(
            "target_metadata_unobservable",
            f"the worker credential could not be attested: {_errno_name(exc)}",
        ) from exc
    sets: dict[str, int] = {}
    for line in lines:
        field, separator, value = line.partition(":")
        if not separator or field not in _CAPABILITY_SET_FIELDS:
            continue
        try:
            sets[field] = int(value.split()[0], 16)
        except (IndexError, ValueError) as exc:
            raise OperationUnavailable(
                "target_metadata_unobservable", f"the kernel reported an unparsable {field} set"
            ) from exc
    if set(sets) != set(_CAPABILITY_SET_FIELDS):
        raise OperationUnavailable(
            "target_metadata_unobservable", "the kernel did not report every capability set"
        )
    return sets


def _metadata_visibility() -> MetadataVisibility:
    """Decide the view from the kernel's own numbers, not from a claimed label.

    A missing ``CAP_SYS_ADMIN`` in the effective set is conclusive: the kernel
    will not show this worker the privileged namespaces. A *present* bit is not,
    by itself: capabilities are scoped to the user namespace that owns the mount,
    so a worker inside its own user namespace reports ``CAP_SYS_ADMIN`` the
    kernel still refuses to honour. That claim is therefore only ever provisional
    until :func:`_confirm_metadata_visibility` has asked the filesystem itself.
    """
    sets = _kernel_capability_sets()
    privileged = 1 << _CAP_SYS_ADMIN
    return MetadataVisibility(
        observable=bool(sets["CapEff"] & privileged),
        locked_out=not bool(sets["CapBnd"] & privileged),
        euid=os.geteuid(),
        effective=sets["CapEff"],
        permitted=sets["CapPrm"],
        ambient=sets["CapAmb"],
        bounding=sets["CapBnd"],
    )


def _confirm_metadata_visibility(visibility: MetadataVisibility, directory_handle: int) -> MetadataVisibility:
    """Make the kernel prove the privileged namespace on the target's own filesystem.

    Writing a ``trusted.`` attribute onto a private file in the very directory the
    transaction writes to, and deleting that file again, is the only statement
    here that cannot be faked: the same kernel filter that hides an attribute from
    ``listxattr`` refuses the write. A filesystem that will not store the
    namespace at all is complete by definition - nothing can be hidden there -
    and that completeness holds for every credential, so the probe is asked of
    a worker that does not claim the view as well: only an EOPNOTSUPP answer
    promotes a blind claim, while a write the kernel refuses with EPERM (or an
    honoured write, which proves nothing about a credential whose effective set
    denies it) leaves the view exactly as the kernel's own numbers reported it.
    """
    probe = f"{_VISIBILITY_PROBE_PREFIX}{secrets.token_hex(8)}"
    handle: int | None = None
    try:
        try:
            handle = os.open(
                probe,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=directory_handle,
            )
        except OSError as exc:
            raise OperationUnavailable(
                "target_metadata_unobservable",
                f"metadata visibility could not be probed: {_errno_name(exc)}",
            ) from exc
        try:
            os.setxattr(_xattr_view(handle), _VISIBILITY_PROBE_XATTR, b"1")
        except OSError as exc:
            if exc.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
                # Nothing can be hidden in a namespace this filesystem will not
                # store, so the view over the target is complete whatever the
                # effective bit says about this credential.
                return replace(visibility, observable=True)
            if exc.errno == errno.EPERM:
                return replace(visibility, observable=False)
            raise OperationUnavailable(
                "target_metadata_unobservable",
                f"the privileged attribute namespace could not be probed: {_errno_name(exc)}",
            ) from exc
        return visibility
    finally:
        if handle is not None:
            try:
                os.close(handle)
            except OSError:
                pass
        try:
            os.unlink(probe, dir_fd=directory_handle)
        except OSError:
            pass


def _require_metadata_visibility(visibility: MetadataVisibility) -> None:
    """Refuse, before any mutation, a replace this worker cannot fully see.

    A worker that cannot observe the privileged namespaces can neither bind nor
    read back a hidden ``trusted.*`` attribute, so its ``verified``/``reversible``
    claim would be a claim about a file it has only partly seen. Every such
    credential is refused, regardless of the shape of its capability bounding
    set: the confined service unit that dropped ``CAP_SYS_ADMIN`` from the
    bounding set, a worker presenting as root while the kernel denies it the
    view, and -- the shape this correction closes -- an ordinary unprivileged
    caller with ``CapEff=0`` whose bounding set still nominally contains
    ``CAP_SYS_ADMIN``. That last shape used to be accepted as a documented
    residual and root's probe proved it destroys a planted ``trusted.*``
    attribute while advertising preservation; the bounding set describes what
    a future exec might gain, never what this read can see, so it cannot
    license the claim. Granting ``CAP_SYS_ADMIN`` to dodge the refusal is
    deliberately not offered: widening the service credential is not an answer
    to a blind read. Only an ``observable`` view -- the kernel's own effective
    bit confirmed by a honoured ``trusted.`` write, or a filesystem the probe
    proves cannot store the privileged namespace at all -- proceeds.
    """
    if visibility.observable:
        return
    raise OperationDenied(
        "metadata_visibility_unprovable",
        "this worker cannot prove it observes every extended-attribute namespace of the target "
        f"({visibility.credential_text()}): a hidden trusted.* attribute would be invisible to the "
        "fingerprint, undetectable in the read-back and destroyed by the replace; refused before "
        "the target was mutated, regardless of the shape of its capability bounding set",
    )


@dataclass(frozen=True)
class TargetObservation:
    """Exact observed identity of a target. Content itself is never retained."""

    present: bool
    device: int | None = None
    inode: int | None = None
    mode: int | None = None
    size: int | None = None
    sha256: str | None = None
    regular: bool = False
    uid: int | None = None
    gid: int | None = None
    metadata_digest: str | None = None
    metadata: TargetMetadata | None = field(default=None, repr=False, compare=False)
    content: bytes | None = field(default=None, repr=False, compare=False)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "present": self.present,
            "device": self.device,
            "inode": self.inode,
            "mode": self.mode,
            "size": self.size,
            "sha256": self.sha256,
            "regular": self.regular,
            "owner_uid": self.uid,
            "owner_gid": self.gid,
            "metadata_digest": self.metadata_digest,
        }

    def precondition(self) -> FilePrecondition:
        return FilePrecondition.from_observation(self)

    def metadata_matches(self, expected_digest: str | None) -> bool:
        """Whether the observed fingerprint is the one that was bound.

        ``None`` means the transaction created the file, so there is no earlier
        metadata to preserve; every other case must be proven by digest.
        """
        if expected_digest is None:
            return True
        return self.metadata_digest == expected_digest

    def matches(self, precondition: FilePrecondition) -> tuple[bool, tuple[str, ...]]:
        """Compare against the immutable precondition; name every mismatch."""
        if precondition.expected_state == "absent":
            if self.present:
                return False, ("existence",)
            return True, ()
        if not self.present:
            return False, ("existence",)
        mismatched: list[str] = []
        pairs = (
            ("device", precondition.device, self.device),
            ("inode", precondition.inode, self.inode),
            ("mode", precondition.mode, self.mode),
            ("size", precondition.size, self.size),
            ("sha256", precondition.sha256, self.sha256),
        )
        for name, wanted, observed in pairs:
            if wanted != observed:
                mismatched.append(name)
        return (not mismatched), tuple(mismatched)


@dataclass(frozen=True)
class JournalRecord:
    """One durable operation row. Receipt tokens are stored only as digests."""

    operation_id: str
    request_key: str
    request_digest: str
    operation: str
    principal_id: str
    root_id: str | None
    target_stable_id: str | None
    target_digest: str | None
    precondition: FilePrecondition | None
    policy_digest: str
    generation: int
    root_generation: int
    confirmation_required: bool
    receipt_digest: str
    content_digest: str | None
    content_size: int | None
    desired_mode: int | None
    blob_name: str | None
    metadata_digest: str | None
    metadata_blob_name: str | None
    pre_existed: bool
    observation: Mapping[str, Any]
    effect_performed: bool
    state: str
    result: Mapping[str, Any] | None
    uncertainty: tuple[str, ...]
    error_code: str | None
    revert_result: Mapping[str, Any] | None
    created_at_ms: int
    updated_at_ms: int
    schema_version: str

    @property
    def reversible(self) -> bool:
        if self.operation != OP_FILE_WRITE or self.state not in _REPLAYABLE_STATES:
            return False
        if self.pre_existed:
            # A replacement is only undoable with *both* private halves of the
            # original: its bytes and the metadata fingerprint they belong to.
            return self.blob_name is not None and self.metadata_blob_name is not None
        return True

    def root_binding(self) -> str | None:
        value = self.observation.get("root_binding") if isinstance(self.observation, Mapping) else None
        if value is None:
            return None
        if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
            raise JournalError("invalid_record", "recorded root binding digest is invalid")
        return value

    def target(self) -> OperationTarget | None:
        """Rebuild the immutable target binding from durable columns."""
        if self.root_id is None or self.target_stable_id is None or self.precondition is None:
            return None
        prefix = f"file:{self.root_id}:"
        if not self.target_stable_id.startswith(prefix):
            raise JournalError("invalid_record", "recorded target id does not match its root")
        target = OperationTarget(
            root_id=self.root_id,
            relative_path=self.target_stable_id[len(prefix):],
            precondition=self.precondition,
        )
        if self.target_digest is not None and target.binding_digest() != self.target_digest:
            raise JournalError("invalid_record", "recorded target digest does not match its binding")
        return target

    def to_public_dict(self) -> dict[str, object]:
        return {
            "operation_id": self.operation_id,
            "request_key": self.request_key,
            "request_digest": self.request_digest,
            "operation": self.operation,
            "principal_id": self.principal_id,
            "root_id": self.root_id,
            "target_stable_id": self.target_stable_id,
            "target_digest": self.target_digest,
            "precondition": None if self.precondition is None else self.precondition.to_public_dict(),
            "policy_digest": self.policy_digest,
            "generation": self.generation,
            "root_generation": self.root_generation,
            "confirmation_required": self.confirmation_required,
            "receipt_digest": self.receipt_digest,
            "content_digest": self.content_digest,
            "content_size": self.content_size,
            "metadata_digest": self.metadata_digest,
            "state": self.state,
            "effect_performed": self.effect_performed,
            "reversible": self.reversible,
            "uncertainty": list(self.uncertainty),
            "error_code": self.error_code,
            "created_at_ms": self.created_at_ms,
            "updated_at_ms": self.updated_at_ms,
            "schema_version": self.schema_version,
        }


class OperationJournal:
    """Owner-only SQLite intent/result journal with rollback and restart recovery.

    Durable guarantees:
      * directory is ``0700`` and the database plus backup blobs are ``0600``;
        an existing directory or file that is group/world accessible is refused;
      * every state change is one ``BEGIN IMMEDIATE`` transaction with
        ``synchronous=FULL``; a failure inside a transaction leaves the previous
        row untouched;
      * ``operation_id`` is the primary key and ``request_key`` is unique, so a
        replay cannot fork a second record for the same intent;
      * record counts, per-column byte sizes and per-record byte size are bounded.

    Content hygiene: request bodies and file bytes never enter the database;
    only digests, identities and small enums are stored. The exceptions are the
    private, size-bounded backup blob that makes a file transaction reversible
    and the private, size-bounded metadata fingerprint blob (numeric owner, mode
    and extended-attribute bytes) that makes it *safely* reversible, which are
    the two things a rollback needs and which therefore live in the ``0700``
    blobs directory as ``0600`` files.
    """

    VERSION = JOURNAL_SCHEMA_VERSION

    def __init__(
        self,
        directory: str,
        *,
        max_records: int = MAX_JOURNAL_RECORDS,
        clock: Callable[[], int] = lambda: int(time.time() * 1000),
        debug_fault: Callable[[str], None] | None = None,
    ) -> None:
        if type(directory) is not str or not directory.startswith("/"):
            raise JournalError("invalid_directory", "journal directory must be an absolute path")
        if type(max_records) is not int or isinstance(max_records, bool) or not 1 <= max_records <= MAX_JOURNAL_RECORDS:
            raise JournalError("invalid_limit", "max_records must be a positive bounded integer")
        if debug_fault is not None and not callable(debug_fault):
            raise JournalError("invalid_fault_hook", "debug_fault must be callable")
        self._directory = directory
        self._blobs_directory = os.path.join(directory, _BLOBS_DIRECTORY)
        self._database_path = os.path.join(directory, _JOURNAL_NAME)
        self._max_records = max_records
        self._clock = clock
        self._debug_fault = debug_fault
        self._closed = False
        self._ensure_private_layout()
        self._db = sqlite3.connect(self._database_path, isolation_level=None, timeout=5.0)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=DELETE")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS operations (
                operation_id TEXT PRIMARY KEY,
                request_key TEXT NOT NULL UNIQUE,
                request_digest TEXT NOT NULL,
                operation TEXT NOT NULL,
                principal_id TEXT NOT NULL,
                root_id TEXT,
                target_stable_id TEXT,
                target_digest TEXT,
                precondition_json TEXT,
                policy_digest TEXT NOT NULL,
                generation INTEGER NOT NULL,
                root_generation INTEGER NOT NULL,
                confirmation_required INTEGER NOT NULL,
                receipt_digest TEXT NOT NULL,
                content_digest TEXT,
                content_size INTEGER,
                desired_mode INTEGER,
                blob_name TEXT,
                metadata_digest TEXT,
                metadata_blob_name TEXT,
                pre_existed INTEGER,
                observation_json TEXT,
                effect_performed INTEGER NOT NULL,
                state TEXT NOT NULL,
                result_json TEXT,
                uncertainty_json TEXT,
                error_code TEXT,
                revert_result_json TEXT,
                created_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL,
                schema_version TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_operations_state ON operations(state);
            CREATE INDEX IF NOT EXISTS idx_operations_receipt ON operations(receipt_digest);
            """
        )
        with self._transaction():
            row = self._db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            if row is None:
                self._db.execute(
                    "INSERT INTO meta (key, value) VALUES ('schema_version', ?)", (JOURNAL_SCHEMA_VERSION,)
                )
            elif row["value"] != JOURNAL_SCHEMA_VERSION:
                raise JournalError("journal_version_mismatch", "journal schema version is not supported")

    # -- layout and permissions ------------------------------------------------
    def _ensure_private_layout(self) -> None:
        if not os.path.isdir(self._directory):
            os.makedirs(self._directory, mode=_JOURNAL_DIRECTORY_MODE, exist_ok=True)
        for path in (self._directory, self._blobs_directory):
            try:
                existing = os.stat(path)
            except FileNotFoundError:
                os.mkdir(path, mode=_JOURNAL_DIRECTORY_MODE)
                existing = os.stat(path)
            if not stat.S_ISDIR(existing.st_mode):
                raise JournalError("journal_path_invalid", "journal path is not a directory")
            if existing.st_uid != os.geteuid():
                raise JournalError("journal_not_owned", "journal directory is not owned by this uid")
            if stat.S_IMODE(existing.st_mode) & 0o077:
                raise JournalError("journal_insecure", "journal directory must not be group or world accessible")
            if stat.S_IMODE(existing.st_mode) != _JOURNAL_DIRECTORY_MODE:
                os.chmod(path, _JOURNAL_DIRECTORY_MODE)
        if os.path.exists(self._database_path):
            self._assert_private_file(self._database_path, _JOURNAL_FILE_MODE)
        else:
            handle = os.open(self._database_path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, _JOURNAL_FILE_MODE)
            os.close(handle)
            os.chmod(self._database_path, _JOURNAL_FILE_MODE)
        if not os.access(self._directory, os.W_OK | os.X_OK):
            raise JournalError("journal_unwritable", "journal directory is not writable by this uid")

    @staticmethod
    def _assert_private_file(path: str, expected_mode: int) -> None:
        info = os.stat(path)
        if info.st_uid != os.geteuid():
            raise JournalError("journal_not_owned", "journal file is not owned by this uid")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise JournalError("journal_insecure", "journal file must not be group or world accessible")
        if stat.S_IMODE(info.st_mode) != expected_mode:
            os.chmod(path, expected_mode)

    def directory_mode(self) -> int:
        return stat.S_IMODE(os.stat(self._directory).st_mode)

    def blobs_directory_mode(self) -> int:
        return stat.S_IMODE(os.stat(self._blobs_directory).st_mode)

    def database_mode(self) -> int:
        return stat.S_IMODE(os.stat(self._database_path).st_mode)

    def journal_mode(self) -> str:
        self._require_open()
        return str(self._db.execute("PRAGMA journal_mode").fetchone()[0]).lower()

    def synchronous(self) -> int:
        self._require_open()
        return int(self._db.execute("PRAGMA synchronous").fetchone()[0])

    def blob_mode(self, blob_name: str) -> int:
        return stat.S_IMODE(os.stat(self._blob_path(blob_name)).st_mode)

    @property
    def directory(self) -> str:
        return self._directory

    @property
    def max_records(self) -> int:
        return self._max_records

    def close(self) -> None:
        if not self._closed:
            self._db.close()
            self._closed = True

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _require_open(self) -> None:
        if self._closed:
            raise JournalError("journal_closed", "journal is closed")

    # -- transactions ----------------------------------------------------------
    @contextmanager
    def _transaction(self, point: str = "journal.transaction") -> Iterator[sqlite3.Connection]:
        self._require_open()
        self._fault(f"{point}.begin")
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield self._db
        except BaseException:
            self._db.rollback()
            raise
        self._fault(f"{point}.commit")
        try:
            self._db.execute("COMMIT")
        except sqlite3.Error as exc:
            self._db.rollback()
            raise JournalError("journal_write_failed", "journal transaction could not be committed") from exc

    def _fault(self, point: str) -> None:
        """QA fault seam. Injected faults become journal failures, never partial writes."""
        if self._debug_fault is None:
            return
        try:
            self._debug_fault(point)
        except OperationAdapterError:
            raise
        except Exception as exc:
            raise JournalError("fault_injected", f"journal fault at {point}: {type(exc).__name__}") from exc

    # -- reads -----------------------------------------------------------------
    def record_count(self) -> int:
        self._require_open()
        return int(self._db.execute("SELECT COUNT(*) FROM operations").fetchone()[0])

    def fetch(
        self,
        *,
        operation_id: str | None = None,
        request_key: str | None = None,
        receipt_digest: str | None = None,
    ) -> JournalRecord | None:
        self._require_open()
        clauses = (
            ("operation_id", operation_id),
            ("request_key", request_key),
            ("receipt_digest", receipt_digest),
        )
        selected = [(name, value) for name, value in clauses if value is not None]
        if len(selected) != 1:
            raise JournalError("invalid_lookup", "exactly one lookup key is required")
        name, value = selected[0]
        row = self._db.execute(f"SELECT * FROM operations WHERE {name} = ?", (value,)).fetchone()
        return None if row is None else _record_from_row(row)

    def active_for_target(self, target_stable_id: str) -> JournalRecord | None:
        """Return an unfinished row bound to the same target, if one exists."""
        self._require_open()
        placeholders = ", ".join("?" for _ in _ACTIVE_TARGET_STATES)
        row = self._db.execute(
            f"SELECT * FROM operations WHERE target_stable_id = ? AND state IN ({placeholders}) "
            "ORDER BY created_at_ms LIMIT 1",
            (target_stable_id, *_ACTIVE_TARGET_STATES),
        ).fetchone()
        return None if row is None else _record_from_row(row)

    def records(self, *, states: Sequence[str] | None = None) -> tuple[JournalRecord, ...]:
        self._require_open()
        if states is None:
            rows = self._db.execute("SELECT * FROM operations ORDER BY created_at_ms").fetchall()
        else:
            for state in states:
                if state not in _JOURNAL_STATES:
                    raise JournalError("invalid_state", "unknown journal state")
            placeholders = ",".join("?" for _ in states)
            rows = self._db.execute(
                f"SELECT * FROM operations WHERE state IN ({placeholders}) ORDER BY created_at_ms",
                tuple(states),
            ).fetchall()
        return tuple(_record_from_row(row) for row in rows)

    # -- writes ----------------------------------------------------------------
    def insert_prepared(self, record: JournalRecord) -> None:
        self._require_open()
        if record.state != _STATE_PREPARED:
            raise JournalError("invalid_state", "only prepared records may be inserted")
        if self.record_count() >= self._max_records:
            raise JournalError("journal_full", "journal record bound reached")
        values: dict[str, object] = {
            "operation_id": _bounded_column(record.operation_id, "operation_id"),
            "request_key": _bounded_column(record.request_key, "request_key"),
            "request_digest": _bounded_column(record.request_digest, "request_digest", limit=64),
            "operation": _bounded_column(record.operation, "operation"),
            "principal_id": _bounded_column(record.principal_id, "principal_id"),
            "root_id": _bounded_column(record.root_id, "root_id"),
            "target_stable_id": _bounded_column(record.target_stable_id, "target_stable_id"),
            "target_digest": _bounded_column(record.target_digest, "target_digest", limit=64),
            "precondition_json": None
            if record.precondition is None
            else _json_column(record.precondition.to_public_dict(), "precondition_json"),
            "policy_digest": _bounded_column(record.policy_digest, "policy_digest", limit=64),
            "generation": record.generation,
            "root_generation": record.root_generation,
            "confirmation_required": int(record.confirmation_required),
            "receipt_digest": _bounded_column(record.receipt_digest, "receipt_digest", limit=64),
            "content_digest": _bounded_column(record.content_digest, "content_digest", limit=64),
            "content_size": record.content_size,
            "desired_mode": record.desired_mode,
            "blob_name": _bounded_column(record.blob_name, "blob_name"),
            "metadata_digest": _bounded_column(record.metadata_digest, "metadata_digest", limit=64),
            "metadata_blob_name": _bounded_column(record.metadata_blob_name, "metadata_blob_name"),
            "pre_existed": int(record.pre_existed),
            "observation_json": _json_column(dict(record.observation), "observation_json"),
            "effect_performed": int(record.effect_performed),
            "state": _bounded_column(record.state, "state", limit=32),
            "result_json": None if record.result is None else _json_column(record.result, "result_json", limit=MAX_JOURNAL_RESULT_BYTES),
            "uncertainty_json": _json_column({"items": list(record.uncertainty)}, "uncertainty_json"),
            "error_code": _bounded_column(record.error_code, "error_code", limit=64),
            "revert_result_json": None,
            "created_at_ms": record.created_at_ms,
            "updated_at_ms": record.updated_at_ms,
            "schema_version": _bounded_column(record.schema_version, "schema_version", limit=64),
        }
        total = sum(len(str(item).encode("utf-8")) for item in values.values() if item is not None)
        if total > MAX_JOURNAL_RECORD_BYTES:
            raise JournalError("record_too_large", "journal record exceeds the byte bound")
        names = ", ".join(_JOURNAL_COLUMNS)
        marks = ", ".join("?" for _ in _JOURNAL_COLUMNS)
        try:
            with self._transaction("journal.insert_prepared"):
                self._db.execute(
                    f"INSERT INTO operations ({names}) VALUES ({marks})",
                    tuple(values[column] for column in _JOURNAL_COLUMNS),
                )
        except sqlite3.IntegrityError as exc:
            # A primary-key or unique-request-key collision means the caller must
            # classify it as either an identical replay or a conflicting payload.
            raise JournalError("journal_conflict", "journal already binds this identity") from exc

    def update_state(
        self,
        operation_id: str,
        *,
        expect: Sequence[str],
        state: str,
        columns: Mapping[str, object] | None = None,
        fault_point: str = "journal.update_state",
    ) -> bool:
        """Atomically move one row to ``state`` only if it is in ``expect``."""
        self._require_open()
        if state not in _JOURNAL_STATES:
            raise JournalError("invalid_state", "unknown journal state")
        for previous in expect:
            if previous not in _JOURNAL_STATES:
                raise JournalError("invalid_state", "unknown journal state")
        assignments = ["state = ?", "updated_at_ms = ?"]
        parameters: list[object] = [state, self._clock()]
        for name, value in (columns or {}).items():
            if name not in _JOURNAL_COLUMNS:
                raise JournalError("invalid_column", "unknown journal column")
            if name in {"state", "updated_at_ms", "operation_id", "request_key", "created_at_ms"}:
                raise JournalError("invalid_column", f"{name} is not mutable")
            if name.endswith("_json"):
                limit = MAX_JOURNAL_RESULT_BYTES if name in {"result_json", "revert_result_json"} else MAX_JOURNAL_TEXT_BYTES
                value = None if value is None else _json_column(value, name, limit=limit)
            elif name in {
                "request_digest", "receipt_digest", "content_digest", "policy_digest",
                "target_digest", "metadata_digest",
            }:
                value = _bounded_column(value, name, limit=64)
            elif name in {"confirmation_required", "effect_performed", "pre_existed"}:
                value = None if value is None else int(bool(value))
            elif type(value) is str:
                value = _bounded_column(value, name)
            elif value is not None and type(value) is not int:
                raise JournalError("invalid_record", f"{name} has an unsupported journal type")
            assignments.append(f"{name} = ?")
            parameters.append(value)
        placeholders = ", ".join("?" for _ in expect)
        with self._transaction(fault_point):
            cursor = self._db.execute(
                f"UPDATE operations SET {', '.join(assignments)} "
                f"WHERE operation_id = ? AND state IN ({placeholders})",
                (*parameters, operation_id, *expect),
            )
            return cursor.rowcount == 1

    def set_effect_started(
        self,
        operation_id: str,
        *,
        observation: Mapping[str, Any],
        blob_name: str | None,
        pre_existed: bool,
        content_digest: str,
        content_size: int,
        desired_mode: int | None,
        metadata_digest: str | None,
        metadata_blob_name: str | None,
    ) -> None:
        """Durably record the intent to mutate. Nothing may touch the target before this."""
        if not self.update_state(
            operation_id,
            expect=(_STATE_PREPARED, _STATE_FAILED),
            state=_STATE_EFFECT_STARTED,
            columns={
                "blob_name": blob_name,
                "pre_existed": pre_existed,
                "observation_json": dict(observation),
                "content_digest": content_digest,
                "content_size": content_size,
                "desired_mode": desired_mode,
                "metadata_digest": metadata_digest,
                "metadata_blob_name": metadata_blob_name,
                "effect_performed": 0,
                "error_code": None,
            },
            fault_point="journal.effect_started",
        ):
            raise JournalError("state_conflict", "operation is no longer in a preparable state")

    def set_effect_performed(self, operation_id: str) -> None:
        if not self.update_state(
            operation_id,
            expect=(_STATE_EFFECT_STARTED,),
            state=_STATE_EFFECT_STARTED,
            columns={"effect_performed": 1},
            fault_point="journal.effect_performed",
        ):
            raise JournalError("state_conflict", "operation lost its effect intent")

    def finish(
        self,
        operation_id: str,
        *,
        expect: Sequence[str],
        state: str,
        result: Mapping[str, Any] | None = None,
        observation: Mapping[str, Any] | None = None,
        uncertainty: Sequence[str] = (),
        error_code: str | None = None,
        blob_name: object = _UNSET,
        metadata_blob_name: object = _UNSET,
        revert: bool = False,
        fault_point: str = "journal.finish",
    ) -> bool:
        columns: dict[str, object] = {"error_code": error_code}
        if observation is not None:
            columns["observation_json"] = dict(observation)
        if uncertainty or state in (_STATE_APPLIED_UNCERTAIN, _STATE_UNCERTAIN):
            columns["uncertainty_json"] = {"items": list(uncertainty)}
        if blob_name is not _UNSET:
            columns["blob_name"] = blob_name
        if metadata_blob_name is not _UNSET:
            columns["metadata_blob_name"] = metadata_blob_name
        if revert:
            columns["revert_result_json"] = result
        else:
            columns["result_json"] = result
        return self.update_state(
            operation_id, expect=expect, state=state, columns=columns, fault_point=fault_point
        )

    # -- private backup blobs --------------------------------------------------
    def _blob_path(self, blob_name: str) -> str:
        bounded = _bounded_column(blob_name, "blob_name", limit=128)
        if bounded is None or _BLOB_NAME_RE.fullmatch(bounded) is None:
            raise JournalError("invalid_blob", "blob name is not a safe private filename")
        return os.path.join(self._blobs_directory, bounded)

    def store_blob(self, operation_id: str, data: bytes, *, kind: str = _BLOB_KIND_BACKUP) -> str:
        self._require_open()
        if type(data) is not bytes:
            raise JournalError("invalid_blob", "backup blob must be bytes")
        if kind not in (_BLOB_KIND_BACKUP, _BLOB_KIND_METADATA):
            raise JournalError("invalid_blob", "unknown private blob kind")
        bound = MAX_BACKUP_BYTES if kind == _BLOB_KIND_BACKUP else MAX_METADATA_BLOB_BYTES
        if len(data) > bound:
            raise JournalError("blob_too_large", "backup blob exceeds the reversible bound")
        if _ID_RE.fullmatch(operation_id) is None:
            raise JournalError("invalid_blob", "operation id is not a stable ID")
        name = f"{operation_id}.{kind}"
        path = self._blob_path(name)
        if os.path.lexists(path):
            # A retried effect must reuse the identical durable backup, never fork a second one.
            existing = self.read_blob(name)
            if existing != data:
                raise JournalError("blob_conflict", "a different backup blob is already recorded")
            return name
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, _JOURNAL_FILE_MODE)
        try:
            with os.fdopen(handle, "wb", closefd=True) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as exc:
            _silent_unlink(path)
            raise JournalError("blob_write_failed", "backup blob could not be written") from exc
        os.chmod(path, _JOURNAL_FILE_MODE)
        directory_fd = os.open(self._blobs_directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return name

    def read_blob(self, blob_name: str) -> bytes:
        self._require_open()
        path = self._blob_path(blob_name)
        bound = (
            MAX_METADATA_BLOB_BYTES
            if blob_name.endswith(f".{_BLOB_KIND_METADATA}")
            else MAX_BACKUP_BYTES
        )
        try:
            self._assert_private_file(path, _JOURNAL_FILE_MODE)
            handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError as exc:
            raise JournalError("blob_unreadable", "backup blob is not readable") from exc
        try:
            with os.fdopen(handle, "rb", closefd=True) as stream:
                data = stream.read(bound + 1)
        except OSError as exc:
            raise JournalError("blob_unreadable", "backup blob could not be read") from exc
        if len(data) > bound:
            raise JournalError("blob_too_large", "backup blob exceeds the reversible bound")
        return data

    def forget_blob(self, blob_name: str) -> None:
        self._require_open()
        _silent_unlink(self._blob_path(blob_name))


_BLOB_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.(pre|meta)\Z")


def _silent_unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _checked_digest_column(value: object, label: str) -> str | None:
    """A persisted binding digest must be a SHA-256 or the row is not trustworthy."""
    if value is None:
        return None
    if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
        raise JournalError("invalid_record", f"{label} is not a valid binding digest")
    return value


def _record_from_row(row: sqlite3.Row) -> JournalRecord:
    precondition_payload = _from_json_column(row["precondition_json"], "precondition_json")
    observation = _from_json_column(row["observation_json"], "observation_json") or {}
    uncertainty_payload = _from_json_column(row["uncertainty_json"], "uncertainty_json")
    return JournalRecord(
        operation_id=str(row["operation_id"]),
        request_key=str(row["request_key"]),
        request_digest=str(row["request_digest"]),
        operation=str(row["operation"]),
        principal_id=str(row["principal_id"]),
        root_id=row["root_id"],
        target_stable_id=row["target_stable_id"],
        target_digest=row["target_digest"],
        precondition=None
        if precondition_payload is None
        else FilePrecondition.from_payload(precondition_payload),
        policy_digest=str(row["policy_digest"]),
        generation=int(row["generation"]),
        root_generation=int(row["root_generation"]),
        confirmation_required=bool(row["confirmation_required"]),
        receipt_digest=str(row["receipt_digest"]),
        content_digest=row["content_digest"],
        content_size=None if row["content_size"] is None else int(row["content_size"]),
        desired_mode=None if row["desired_mode"] is None else int(row["desired_mode"]),
        blob_name=row["blob_name"],
        metadata_digest=_checked_digest_column(row["metadata_digest"], "metadata_digest"),
        metadata_blob_name=row["metadata_blob_name"],
        pre_existed=bool(row["pre_existed"]),
        observation=dict(observation) if isinstance(observation, dict) else {},
        effect_performed=bool(row["effect_performed"]),
        state=str(row["state"]),
        result=_from_json_column(row["result_json"], "result_json"),
        uncertainty=tuple((uncertainty_payload or {}).get("items", ()))
        if isinstance(uncertainty_payload, dict)
        else (),
        error_code=row["error_code"],
        revert_result=_from_json_column(row["revert_result_json"], "revert_result_json"),
        created_at_ms=int(row["created_at_ms"]),
        updated_at_ms=int(row["updated_at_ms"]),
        schema_version=str(row["schema_version"]),
    )


# --- adapter results --------------------------------------------------------
_CONFIRMATION_INSTRUCTION = (
    "call apply(operation_id=..., receipt_token=..., request=<the identical prepared request>, "
    "confirmation=True)"
)
_REVERT_INSTRUCTION = (
    "call revert(operation_id=..., receipt_token=..., confirmation=True) only while the target "
    "identity still matches the recorded post-effect state"
)


@dataclass(frozen=True)
class OperationEvent:
    """One bounded, sanitized audit event. Never carries paths or content."""

    code: str
    operation_id: str | None
    outcome: str
    at_ms: int
    fields: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if type(self.code) is not str or _EVENT_CODE_RE.fullmatch(self.code) is None:
            raise OperationError("invalid_event", "event code is invalid")
        if self.operation_id is not None and (type(self.operation_id) is not str or _ID_RE.fullmatch(self.operation_id) is None):
            raise OperationError("invalid_event", "event operation id is invalid")
        if type(self.outcome) is not str or _ID_RE.fullmatch(self.outcome.replace("/", "-").replace(".", "-")) is None:
            raise OperationError("invalid_event", "event outcome is invalid")
        if type(self.at_ms) is not int or isinstance(self.at_ms, bool) or not 0 <= self.at_ms <= INT64_MAX:
            raise OperationError("invalid_event", "event timestamp must be a non-negative int")
        if type(self.fields) is not dict or len(self.fields) > MAX_EVENT_FIELDS:
            raise OperationError("invalid_event", "event fields must be a bounded dict")
        for key, value in self.fields.items():
            if type(key) is not str or len(key) > MAX_EVENT_KEY_CHARS:
                raise OperationError("invalid_event", "event field key is invalid")
            if type(value) is not str or len(value) > MAX_EVENT_VALUE_CHARS:
                raise OperationError("invalid_event", "event field value must be bounded text")


@dataclass(frozen=True)
class PreparedOperation:
    """Durable receipt for prepared work. The token is returned, never logged."""

    operation_id: str
    request_digest: str
    receipt_token: str
    receipt_digest: str
    confirmation_required: bool
    confirmation_instruction: str
    operation: str
    state: str
    target: OperationTarget | None
    generation: int
    root_generation: int
    policy_digest: str
    root_binding_digest: str | None
    metadata_digest: str | None
    capability_reason: str
    created_at_ms: int
    replayed: bool

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": OPERATION_SCHEMA_VERSION,
            "operation_id": self.operation_id,
            "request_digest": self.request_digest,
            "operation": self.operation,
            "state": self.state,
            "confirmation_required": self.confirmation_required,
            "confirmation_instruction": self.confirmation_instruction,
            "target": None if self.target is None else self.target.to_public_dict(),
            "generation": self.generation,
            "root_generation": self.root_generation,
            "policy_digest": self.policy_digest,
            "root_binding_digest": self.root_binding_digest,
            "metadata_digest": self.metadata_digest,
            "capability_reason": self.capability_reason,
            "receipt_digest": self.receipt_digest,
            "replayed": self.replayed,
            "created_at_ms": self.created_at_ms,
            "journal_version": JOURNAL_SCHEMA_VERSION,
        }


@dataclass(frozen=True)
class OperationResult:
    """Durable or read-only outcome. ``state`` distinguishes cached and uncertain."""

    operation_id: str
    request_digest: str
    operation: str
    state: str
    receipt: Receipt | None
    facts: Mapping[str, object]
    uncertainty: tuple[str, ...]
    error_code: str | None
    reversible: bool
    cached_replay: bool
    at_ms: int

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": OPERATION_SCHEMA_VERSION,
            "operation_id": self.operation_id,
            "request_digest": self.request_digest,
            "operation": self.operation,
            "state": self.state,
            "receipt": None if self.receipt is None else _receipt_dict(self.receipt),
            "facts": dict(self.facts),
            "uncertainty": list(self.uncertainty),
            "error_code": self.error_code,
            "reversible": self.reversible,
            "cached_replay": self.cached_replay,
            "at_ms": self.at_ms,
        }


@dataclass(frozen=True)
class RecoveryEntry:
    operation_id: str
    classification: str
    detail: str
    target_stable_id: str | None


@dataclass(frozen=True)
class RecoveryReport:
    scanned: int
    entries: tuple[RecoveryEntry, ...]

    def to_public_dict(self) -> dict[str, object]:
        return {
            "scanned": self.scanned,
            "entries": [
                {
                    "operation_id": item.operation_id,
                    "classification": item.classification,
                    "detail": item.detail,
                    "target_stable_id": item.target_stable_id,
                }
                for item in self.entries
            ],
        }


@dataclass(frozen=True)
class ServiceSnapshot:
    """Provider-supplied read-only service fact. Validated by the adapter."""

    service_id: str
    state: str
    enabled: bool | None
    observed_unix_ms: int
    detail: str | None


@dataclass(frozen=True)
class ResourceSnapshot:
    """Provider-supplied read-only resource fact. Validated by the adapter."""

    kind: str
    used_bytes: int | None
    available_bytes: int | None
    limit_bytes: int | None
    observed_unix_ms: int
    detail: str | None


def _digest_text(token: str) -> str:
    return hashlib.sha256(token.encode("ascii", errors="strict")).hexdigest()


def _errno_name(exc: OSError) -> str:
    return exc.__class__.__name__ if exc.errno is None else f"errno {exc.errno}"


def _receipt_dict(receipt: Receipt) -> dict[str, object]:
    return {
        "capability_id": receipt.capability_id,
        "operation": receipt.capability_id,
        "target": {
            "kind": receipt.target.kind,
            "stable_id": receipt.target.stable_id,
            "display_name": receipt.target.display_name,
            "identity_digest": receipt.target.identity_digest,
        },
        "before": dict(receipt.before),
        "after": dict(receipt.after),
        "state": receipt.state,
        "uncertainty": list(receipt.uncertainty),
        "recovery_options": list(receipt.recovery_options),
    }


def _safe_json_size(value: object) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError, UnicodeError) as exc:
        raise OperationError("invalid_receipt", "receipt facts are not safe JSON") from exc


def _build_receipt(
    operation: str,
    target: OperationTarget | None,
    before: Mapping[str, object],
    after: Mapping[str, object],
    state: str,
    uncertainty: Sequence[str],
    recovery_options: Sequence[str],
) -> Receipt:
    """Assemble the canonical protocol receipt with its own bounded validation."""
    if state not in {"observed", "failed", "uncertain"}:
        raise OperationError("invalid_receipt", "receipt state is invalid")
    if len(uncertainty) > MAX_RECEIPT_ITEMS or len(recovery_options) > MAX_RECEIPT_ITEMS:
        raise OperationError("invalid_receipt", "receipt item count exceeds the bound")
    for item in (*uncertainty, *recovery_options):
        if type(item) is not str or len(item) > MAX_RECEIPT_ITEM_CHARS:
            raise OperationError("invalid_receipt", "receipt item is not bounded text")
    payload = {"before": dict(before), "after": dict(after)}
    if _safe_json_size(payload) > MAX_RECEIPT_FACTS_BYTES:
        raise OperationError("invalid_receipt", "receipt facts exceed the byte bound")
    _validate_json_tree(dict(before))
    _validate_json_tree(dict(after))
    identity = (
        TargetIdentity(kind="adapter_scope", stable_id=f"adapter:{operation}", display_name=operation, identity_digest=_canonical_digest({"operation": operation}))
        if target is None
        else target.target_identity()
    )
    return Receipt(
        capability_id=operation,
        target=identity,
        before=dict(before),
        after=dict(after),
        state=state,
        uncertainty=tuple(uncertainty),
        recovery_options=tuple(recovery_options),
    )


# --- dirfd-only containment --------------------------------------------------
def _open_dir(path: str, dir_fd: int | None = None) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    if dir_fd is None:
        return os.open(path, flags)
    return os.open(path, flags, dir_fd=dir_fd)


class _DirectoryChain:
    """Opens one registered root and descends with dirfds and no symlink follow."""

    def __init__(self, root: RegisteredRoot) -> None:
        self._root = root
        self._fds: list[int] = []
        self.leaf: str | None = None

    def __enter__(self) -> Self:
        self.open_root()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        for fd in reversed(self._fds):
            try:
                os.close(fd)
            except OSError:
                pass
        self._fds.clear()

    @property
    def root_fd(self) -> int:
        if not self._fds:
            raise OperationUnavailable("container_closed", "container is not open")
        return self._fds[0]

    @property
    def final_fd(self) -> int:
        if not self._fds:
            raise OperationUnavailable("container_closed", "container is not open")
        return self._fds[-1]

    def open_root(self) -> None:
        try:
            self._fds.append(_open_dir(self._root.display_path))
        except OSError as exc:
            raise OperationUnavailable("root_unopenable", f"registered root could not be opened: {_errno_name(exc)}") from exc
        self.verify_binding()

    def verify_binding(self) -> str:
        """Confirm the live root is the exact registered directory."""
        try:
            info = os.fstat(self.root_fd)
        except OSError as exc:
            raise OperationUnavailable("root_unopenable", f"registered root is not statable: {_errno_name(exc)}") from exc
        if not stat.S_ISDIR(info.st_mode):
            raise OperationDenied("root_binding_mismatch", "registered root is not a directory")
        if info.st_dev != self._root.device or info.st_ino != self._root.inode:
            raise OperationDenied("root_binding_mismatch", "registered root identity changed")
        return compute_root_binding_digest(self._root.root_id, info.st_dev, info.st_ino)

    def descend(self, segments: Sequence[str]) -> str:
        if not segments:
            raise OperationError("invalid_path", "target path has no leaf")
        for segment in segments[:-1]:
            try:
                self._fds.append(_open_dir(segment, dir_fd=self.final_fd))
            except OSError as exc:
                raise OperationDenied(
                    "path_component_unsafe",
                    "a path component is missing, not a directory or a symlink",
                ) from exc
        self.leaf = segments[-1]
        return self.leaf


def _digest_fact(value: object) -> str | None:
    """A persisted fingerprint may only ever be a SHA-256, otherwise it is absent."""
    if type(value) is str and _SHA256_RE.fullmatch(value) is not None:
        return value
    return None


def _metadata_digest_from_facts(payload: Mapping[str, Any] | None) -> str | None:
    if payload is None:
        return None
    return _digest_fact(payload.get("metadata_digest"))


def _precondition_from_facts(payload: Mapping[str, Any] | None) -> FilePrecondition | None:
    if payload is None:
        return None
    facts = {
        "expected_state": "present" if payload.get("present") else "absent",
        "device": payload.get("device"),
        "inode": payload.get("inode"),
        "mode": payload.get("mode"),
        "size": payload.get("size"),
        "sha256": payload.get("sha256"),
    }
    return FilePrecondition.from_payload(facts)


# --- effect machinery --------------------------------------------------------
class _EffectError(Exception):
    """Internal: one file mutation attempt, with whether the rename committed."""

    def __init__(self, code: str, message: str, *, performed: bool) -> None:
        self.code = code
        self.message = message
        self.performed = performed
        super().__init__(f"{code}: {message}")


_RESULT_STATES: frozenset[str] = frozenset(
    {"applied", "cached_replay", "read_only", "uncertain", "reverted", "revert_cached_replay"}
)


def _safe_id(value: object) -> str | None:
    if type(value) is str and _ID_RE.fullmatch(value) is not None:
        return value
    return None


_REASON_SCRUBBER = re.compile(r"[^A-Za-z0-9 ._:/=@+-]")


def _sanitize_reason(value: object, limit: int = 160) -> str:
    text = value if type(value) is str else ""
    return _REASON_SCRUBBER.sub("_", text)[:limit]


def _read_bounded(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        piece = os.read(fd, 64 * 1024)
        if not piece:
            break
        total += len(piece)
        if total > limit:
            raise OperationDenied("target_too_large", "existing target exceeds the reversible bound")
        chunks.append(piece)
    return b"".join(chunks)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


# --- the adapter -------------------------------------------------------------
class CoreOperationsAdapter:
    """Two-phase typed operations adapter for the authenticated same-core service."""

    VERSION = ADAPTER_VERSION

    def __init__(
        self,
        *,
        journal: OperationJournal,
        effect_lease: EffectLeaseProvider,
        protected_targets: ProtectedTargetAuthority,
        principal_guard: PrincipalGuard | None = None,
        policy_guard: OwnerPolicyGuard | None = None,
        capability_guard: CapabilityGuard | None = None,
        registry: RootRegistry | None = None,
        service_provider: ServiceProvider | None = None,
        resource_provider: ResourceProvider | None = None,
        events: EventSink | None = None,
        receipt_factory: Callable[[], str] = lambda: secrets.token_hex(16),
        clock: Callable[[], int] = lambda: int(time.time() * 1000),
    ) -> None:
        if not isinstance(journal, OperationJournal):
            raise TypeError("journal must be an OperationJournal")
        # The effect-authorization lease and the protected control-plane denial are
        # mandatory: no optional None, no lambda True, no unlocked test-only fallback.
        # The production implementations are injected by the Phase 1 same-core service
        # under its shared policy/effect lock; this standalone adapter wires none itself.
        if effect_lease is None or not callable(getattr(effect_lease, "acquire_effect_lease", None)):
            raise TypeError("effect_lease must be a service-owned provider with acquire_effect_lease")
        if protected_targets is None or not callable(getattr(protected_targets, "is_protected", None)):
            raise TypeError("protected_targets must be a service-owned authority with is_protected")
        self._journal = journal
        self._effect_lease_provider = effect_lease
        self._protected_targets = protected_targets
        self._principal_guard = principal_guard
        self._policy_guard = policy_guard
        self._capability_guard = capability_guard
        self._registry = registry
        self._service_provider = service_provider
        self._resource_provider = resource_provider
        self._events = events
        self._receipt_factory = receipt_factory
        self._clock = clock
        self._closed = False
        self._audit_failures = 0
        self._audit_failure_codes: tuple[str, ...] = ()

    # -- lifecycle -------------------------------------------------------------
    def close(self) -> None:
        self._closed = True

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _require_open(self) -> None:
        if self._closed:
            raise OperationUnavailable("adapter_closed", "adapter is closed")

    def _timestamp(self) -> int:
        value = self._clock()
        if type(value) is not int or isinstance(value, bool) or not 0 <= value <= INT64_MAX:
            raise OperationUnavailable("clock_invalid", "clock must return a non-negative int")
        return value

    # -- audit -----------------------------------------------------------------
    def _emit(
        self,
        code: str,
        outcome: str,
        *,
        operation_id: str | None = None,
        fields: Mapping[str, str] | None = None,
    ) -> None:
        """Best-effort bounded audit. Sink failures never change a decision."""
        if self._events is None:
            return
        emit = getattr(self._events, "emit", None)
        if not callable(emit):
            return
        event = OperationEvent(
            code=code,
            operation_id=_safe_id(operation_id),
            outcome=outcome,
            at_ms=self._timestamp(),
            fields=dict(fields or {}),
        )
        try:
            emit(event)
        except Exception as exc:  # noqa: BLE001 - audit is advisory; no decision depends on it
            # Counting the loss keeps the sink observable instead of silently swallowing it.
            self._audit_failures += 1
            self._audit_failure_codes = (
                self._audit_failure_codes + (type(exc).__name__,))[-8:]
            return

    # -- guards ----------------------------------------------------------------
    def _guard_principal(self, claim: RequesterPrincipal) -> PrincipalContext:
        guard = self._principal_guard
        if guard is None:
            raise OperationDenied("guard_missing", "no principal guard is injected")
        current = getattr(guard, "current_principal", None)
        if not callable(current):
            raise OperationDenied("guard_invalid", "principal guard lacks current_principal")
        try:
            context = current()
        except OperationAdapterError:
            raise
        except Exception as exc:
            raise OperationDenied("guard_failed", f"principal guard failed: {type(exc).__name__}") from exc
        if type(context) is not PrincipalContext:
            raise OperationDenied("guard_output_invalid", "principal guard must return an exact PrincipalContext")
        if not context.trusted:
            raise OperationDenied("principal_untrusted", "caller is not an authenticated same-core principal")
        if context.kind != claim.kind or context.principal_id != claim.principal_id:
            raise OperationDenied("principal_mismatch", "requester identity does not match the live principal")
        return context

    def _guard_policy(self) -> OwnerPolicy:
        guard = self._policy_guard
        if guard is None:
            raise OperationDenied("guard_missing", "no owner policy guard is injected")
        current = getattr(guard, "current_policy", None)
        if not callable(current):
            raise OperationDenied("guard_invalid", "policy guard lacks current_policy")
        try:
            policy = current()
        except OperationAdapterError:
            raise
        except Exception as exc:
            raise OperationDenied("guard_failed", f"policy guard failed: {type(exc).__name__}") from exc
        if type(policy) is not OwnerPolicy:
            raise OperationDenied("guard_output_invalid", "policy guard must return an exact OwnerPolicy")
        return policy

    def _check_policy(
        self,
        policy: OwnerPolicy,
        operation: str,
        root_id: str | None,
        *,
        binding: tuple[int, str] | None = None,
    ) -> None:
        if policy.paused:
            raise OperationDenied("policy_paused", "owner paused privileged operations")
        if policy.restricts(operation, root_id):
            raise OperationDenied("policy_restricted", "owner policy restricts this operation or root")
        if binding is not None:
            recorded_generation, recorded_digest = binding
            if policy.generation != recorded_generation:
                raise OperationDenied("generation_changed", "owner generation changed after prepare")
            if policy.digest != recorded_digest:
                raise OperationDenied("policy_changed", "owner policy changed after prepare")

    def _check_capability(
        self,
        *,
        capability_id: str,
        local_task_id: str,
        principal: RequesterPrincipal,
        root_id: str | None,
        target_stable_id: str,
        phase: str,
        generation: int,
    ) -> str:
        guard = self._capability_guard
        if guard is None:
            raise OperationDenied("guard_missing", "no capability guard is injected")
        decide = getattr(guard, "decide", None)
        if not callable(decide):
            raise OperationDenied("guard_invalid", "capability guard lacks decide")
        ask = CapabilityAsk(
            capability_id=capability_id,
            local_task_id=local_task_id,
            requester=principal.kind,
            requester_id=principal.principal_id,
            root_id=root_id,
            target_stable_id=target_stable_id,
            phase=phase,
            generation=generation,
        )
        try:
            decision = decide(ask)
        except OperationAdapterError:
            raise
        except Exception as exc:
            raise OperationDenied("guard_failed", f"capability guard failed: {type(exc).__name__}") from exc
        if type(decision) is not CapabilityDecision:
            raise OperationDenied("guard_output_invalid", "capability guard must return an exact CapabilityDecision")
        if type(decision.allowed) is not bool:
            raise OperationDenied("guard_output_invalid", "capability decision allowed must be an exact bool")
        if decision.capability_id != ask.capability_id:
            raise OperationDenied("guard_output_invalid", "capability decision is not for the asked capability")
        if decision.local_task_id != ask.local_task_id:
            raise OperationDenied("guard_output_invalid", "capability decision task binding mismatch")
        if decision.requester_id != ask.requester_id:
            raise OperationDenied("guard_output_invalid", "capability decision requester binding mismatch")
        if not decision.allowed:
            raise OperationDenied("capability_denied", _sanitize_reason(decision.reason))
        if decision.result is None:
            raise OperationDenied("guard_output_invalid", "allow decision carries no result payload")
        return _sanitize_reason(decision.reason)

    # -- effect-authorization lease --------------------------------------------
    @contextmanager
    def _effect_lease_scope(self, ask: EffectLeaseAsk) -> Iterator[EffectAuthorizationLease]:
        """Hold one service lease across revalidation, commit and journal outcome.

        The scope is strict in both directions: the provider must return a real
        context-manager lease that attests it is held, the body may only commit
        while the attestation still holds, and an early self-release is reported
        instead of being trusted. A check performed before a released lock never
        reaches an effect through this scope.
        """
        provider = self._effect_lease_provider
        if provider is None or not callable(getattr(provider, "acquire_effect_lease", None)):
            raise OperationUnavailable(
                "lease_provider_missing", "the effect-authorization lease provider is missing or malformed"
            )
        try:
            lease = provider.acquire_effect_lease(ask)
        except OperationAdapterError:
            raise
        except Exception as exc:
            raise OperationUnavailable(
                "lease_acquire_failed", f"effect lease could not be acquired: {type(exc).__name__}"
            ) from exc
        enter = getattr(lease, "__enter__", None)
        exit_lease = getattr(lease, "__exit__", None)
        attest = getattr(lease, "held", None)
        if lease is None or not (callable(enter) and callable(exit_lease) and callable(attest)):
            self._discard_lease(lease)
            raise OperationUnavailable(
                "lease_invalid", "effect lease is not a context manager with a held() attestation"
            )
        entered = None
        try:
            entered = enter()
        except Exception as exc:
            raise OperationUnavailable(
                "lease_entry_failed", f"effect lease could not be entered: {type(exc).__name__}"
            ) from exc
        if entered is not lease or not self._lease_attestation_ok(lease):
            self._discard_lease(lease)
            raise OperationUnavailable(
                "lease_not_held", "effect lease did not bind its context or is not attested as held"
            )
        try:
            yield lease
        except BaseException:
            try:
                exit_lease(*sys.exc_info())
            except Exception:  # noqa: BLE001, S110 - the body failure is the honest outcome
                pass
            raise
        # The body committed. The lease must still attest held across the durable
        # outcome; if it silently dropped, the serialization guarantee was broken
        # and the caller is told rather than handed a falsely clean success.
        if not self._lease_attestation_ok(lease):
            self._discard_lease(lease)
            raise OperationUnavailable(
                "lease_dropped_before_commit", "effect lease was released before its durable outcome completed"
            )
        try:
            exit_lease(None, None, None)
        except Exception as exc:
            raise OperationUnavailable(
                "lease_release_failed", f"effect lease could not be released: {type(exc).__name__}"
            ) from exc

    def _discard_lease(self, lease: object) -> None:
        """Best-effort release of an acquired-but-untrusted lease."""
        exit_lease = getattr(lease, "__exit__", None)
        if callable(exit_lease):
            try:
                exit_lease(None, None, None)
            except Exception:  # noqa: BLE001, S110 - release of an invalid lease is advisory
                pass

    @staticmethod
    def _lease_attestation_ok(lease: EffectAuthorizationLease) -> bool:
        try:
            return lease.held() is True
        except Exception:  # noqa: BLE001 - an attestable failure is a closed failure
            return False

    def _require_lease_held(self, lease: EffectAuthorizationLease, point: str) -> None:
        """Re-attest immediately before a durable commit or classification write."""
        if not self._lease_attestation_ok(lease):
            raise OperationUnavailable(
                "lease_dropped_before_commit", f"effect lease was released before {point}"
            )

    # -- protected owner control-plane denial -----------------------------------
    def _check_protected_target(self, ask: ProtectedTargetAsk) -> None:
        """Mandatory authorization decision; never an optional caller-side warning."""
        authority = self._protected_targets
        if authority is None or not callable(getattr(authority, "is_protected", None)):
            raise OperationUnavailable(
                "protected_authority_missing", "the protected control-plane target authority is missing or malformed"
            )
        try:
            protected = authority.is_protected(ask)
        except OperationAdapterError:
            raise
        except Exception as exc:
            raise OperationUnavailable(
                "protected_authority_failed", f"protected target authority failed: {type(exc).__name__}"
            ) from exc
        if type(protected) is not bool:
            raise OperationUnavailable(
                "protected_authority_output_invalid", "protected target decision must be an exact bool"
            )
        if protected:
            raise OperationDenied(
                "protected_target_denied",
                "the owner control plane protects this target from generic file effects",
            )

    def _resolve_root(self, root_id: object, *, writable: bool) -> RegisteredRoot:
        registry = self._registry
        if registry is None:
            raise OperationDenied("registry_missing", "no registered-root registry is injected")
        lookup = getattr(registry, "lookup_root", None)
        if not callable(lookup):
            raise OperationDenied("registry_invalid", "registry lacks lookup_root")
        if type(root_id) is not str or _ID_RE.fullmatch(root_id) is None:
            raise OperationDenied("root_not_registered", "root id is not a stable ID")
        try:
            root = lookup(root_id)
        except OperationAdapterError:
            raise
        except Exception as exc:
            raise OperationDenied("registry_failed", f"registry lookup failed: {type(exc).__name__}") from exc
        if root is None:
            raise OperationDenied("root_not_registered", "root is not registered by the service")
        if type(root) is not RegisteredRoot:
            raise OperationDenied("registry_output_invalid", "registry must return an exact RegisteredRoot")
        if root.root_id != root_id:
            raise OperationDenied("registry_output_invalid", "registry returned a different root id")
        if root.binding_digest() != compute_root_binding_digest(root.root_id, root.device, root.inode):
            raise OperationDenied("registry_output_invalid", "registered root binding digest is inconsistent")
        if writable and not root.writable:
            raise OperationDenied("root_not_writable", "registered root is not writable")
        return root

    # -- target observation ----------------------------------------------------
    def _observe(self, container: _DirectoryChain, leaf: str) -> TargetObservation:
        try:
            info = os.stat(leaf, dir_fd=container.final_fd, follow_symlinks=False)
        except FileNotFoundError:
            return TargetObservation(present=False)
        except OSError as exc:
            raise OperationUnavailable("target_unobservable", f"target could not be inspected: {_errno_name(exc)}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise OperationDenied("target_symlink", "target is a symlink; only regular files are supported")
        if not stat.S_ISREG(info.st_mode):
            raise OperationDenied("target_not_regular", "target is not a regular file")
        if info.st_size > MAX_BACKUP_BYTES:
            raise OperationDenied("target_too_large", "existing target exceeds the reversible bound")
        try:
            fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=container.final_fd)
        except OSError as exc:
            if isinstance(exc, PermissionError):
                raise OperationDenied("target_unreadable", "target is not readable by this uid") from exc
            raise OperationUnavailable("target_unobservable", f"target could not be opened: {_errno_name(exc)}") from exc
        try:
            opened = os.fstat(fd)
            data = _read_bounded(fd, MAX_BACKUP_BYTES)
            # The metadata fingerprint must be taken while this descriptor is
            # open: the attribute view below is this very inode, not a name that
            # someone else may already have swapped out from under us.
            metadata = self._metadata_of(fd, opened)
        except OperationAdapterError:
            raise
        except OSError as exc:
            if isinstance(exc, PermissionError):
                raise OperationDenied("target_unreadable", "target is not readable by this uid") from exc
            raise OperationUnavailable("target_unobservable", f"target could not be read: {_errno_name(exc)}") from exc
        finally:
            os.close(fd)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise OperationDenied("target_identity_unstable", "target identity changed while it was inspected")
        if (metadata.uid, metadata.gid, metadata.mode, metadata.nlink) != (
            opened.st_uid, opened.st_gid, stat.S_IMODE(opened.st_mode), opened.st_nlink
        ):
            raise OperationDenied(
                "target_identity_unstable", "target ownership or permissions changed while it was inspected"
            )
        return TargetObservation(
            present=True,
            device=info.st_dev,
            inode=info.st_ino,
            mode=stat.S_IMODE(info.st_mode),
            size=info.st_size,
            sha256=_digest_bytes(data),
            regular=True,
            uid=metadata.uid,
            gid=metadata.gid,
            metadata_digest=metadata.digest(),
            metadata=metadata,
            content=data,
        )

    @staticmethod
    def _metadata_of(handle: int, opened: os.stat_result) -> TargetMetadata:
        """Fingerprint the metadata of one already-verified, already-held inode.

        The descriptor was opened no-follow from the verified container fd and
        its identity has just been compared with the target stat, so the
        attribute view below can only reach that inode.
        """
        view = _xattr_view(handle)
        try:
            linked = os.stat(view)
        except OSError as exc:
            raise OperationUnavailable(
                "target_metadata_unobservable", f"target metadata could not be inspected: {_errno_name(exc)}"
            ) from exc
        if (linked.st_dev, linked.st_ino) != (opened.st_dev, opened.st_ino):
            raise OperationDenied("target_identity_unstable", "target inode changed while its metadata was inspected")
        if not stat.S_ISREG(linked.st_mode):
            raise OperationDenied("target_not_regular", "target is not a regular file")
        return TargetMetadata(
            uid=linked.st_uid,
            gid=linked.st_gid,
            mode=stat.S_IMODE(linked.st_mode),
            nlink=linked.st_nlink,
            xattrs=_capture_xattrs(view),
        )

    def _require_visible_metadata(self, container: _DirectoryChain) -> None:
        """Prove this worker can see the whole of the target it is about to replace.

        Consulted on every path that destroys the inode currently at the target:
        preparation and the effect revalidation under the held lease before a
        replace publishes over it, and before any rollback -- whether it
        republishes a previous revision or removes an inode this transaction
        created. The worker's capability sets are read from the kernel and the
        filesystem is then asked to prove the privileged namespace itself -- of
        a worker claiming the view and of a blind one alike, so only a
        filesystem that cannot store the namespace may complete a view the
        effective set denies. Every credential still left blind is refused
        regardless of the shape of its capability bounding set, because no
        credential may advertise a replacement of metadata it was never able to
        observe.
        """
        visibility = _metadata_visibility()
        visibility = _confirm_metadata_visibility(visibility, container.final_fd)
        _require_metadata_visibility(visibility)

    def _observation_payload(self, root_binding: str | None, before: TargetObservation | None, after: TargetObservation | None) -> dict[str, object]:
        return {
            "root_binding": root_binding,
            "before": None if before is None else before.to_public_dict(),
            "after": None if after is None else after.to_public_dict(),
        }

    # -- public API ------------------------------------------------------------
    def supported_operations(self) -> tuple[str, ...]:
        return tuple(sorted(SUPPORTED_OPERATIONS))

    def api_inventory(self) -> dict[str, object]:
        return _inventory(self._journal.directory)

    def prepare(self, request: object) -> PreparedOperation:
        """Validate, authorize and durably record one effect operation."""
        self._require_open()
        parsed = _require_request(request, "request")
        try:
            return self._prepare(parsed)
        except OperationAdapterError as exc:
            self._emit("prepare.denied", "denied", operation_id=parsed.operation_id, fields={"code": exc.code})
            raise

    def apply(
        self,
        *,
        request: object,
        operation_id: str,
        receipt_token: str,
        confirmation: bool,
    ) -> OperationResult:
        """Recheck everything, then perform the single recorded effect."""
        self._require_open()
        parsed = _require_request(request, "request")
        try:
            return self._apply(parsed, operation_id, receipt_token, confirmation)
        except OperationAdapterError as exc:
            self._emit("apply.denied", "denied", operation_id=operation_id, fields={"code": exc.code})
            raise

    def revert(self, *, operation_id: str, receipt_token: str, confirmation: bool) -> OperationResult:
        """Undo one applied file transaction from its private backup."""
        self._require_open()
        try:
            return self._revert(operation_id, receipt_token, confirmation)
        except OperationAdapterError as exc:
            self._emit("revert.denied", "denied", operation_id=operation_id, fields={"code": exc.code})
            raise

    def read(self, request: object) -> OperationResult:
        """Run one read-only diagnostics operation. Nothing is journaled."""
        self._require_open()
        parsed = _require_request(request, "request")
        try:
            return self._read(parsed)
        except OperationAdapterError as exc:
            self._emit("read.denied", "denied", operation_id=parsed.operation_id, fields={"code": exc.code})
            raise

    def record(self, operation_id: str) -> JournalRecord | None:
        self._require_open()
        if type(operation_id) is not str or _ID_RE.fullmatch(operation_id) is None:
            raise OperationError("invalid_id", "operation_id is not a stable ID")
        return self._journal.fetch(operation_id=operation_id)

    @property
    def audit_failures(self) -> int:
        """How many injected audit sinks failed. Decisions never depended on them."""
        return self._audit_failures

    def journal_status(self) -> dict[str, object]:
        self._require_open()
        return {
            "journal_version": JOURNAL_SCHEMA_VERSION,
            "journal_mode": self._journal.journal_mode(),
            "synchronous": self._journal.synchronous(),
            "directory_mode": oct(self._journal.directory_mode()),
            "blobs_directory_mode": oct(self._journal.blobs_directory_mode()),
            "database_mode": oct(self._journal.database_mode()),
            "record_count": self._journal.record_count(),
            "max_records": self._journal.max_records,
            "max_record_bytes": MAX_JOURNAL_RECORD_BYTES,
            "max_result_bytes": MAX_JOURNAL_RESULT_BYTES,
            "content_storage": "digests only; bounded private backup blobs for reversibility",
            "audit_failures": self._audit_failures,
            "audit_failure_codes": list(self._audit_failure_codes),
        }

    def recover(self) -> RecoveryReport:
        """Classify unfinished journal rows after a restart. Never re-attempts effects.

        Recovery can write durable classification outcomes, so each pending row
        is re-observed and classified under its own effect-authorization lease:
        the same serialization lock apply and revert take, never bypassed.
        """
        self._require_open()
        pending = self._journal.records(
            states=(_STATE_EFFECT_STARTED, _STATE_REVERT_STARTED, _STATE_APPLIED_UNCERTAIN, _STATE_UNCERTAIN)
        )
        entries: list[RecoveryEntry] = []
        for record in pending:
            lease_ask = EffectLeaseAsk(
                phase=LEASE_PHASE_RECOVERY,
                operation=record.operation,
                operation_id=record.operation_id,
                request_digest=record.request_digest,
                principal_id=record.principal_id,
                root_id=record.root_id,
                target_stable_id=record.target_stable_id or "unbound-recovery-row",
            )
            with self._effect_lease_scope(lease_ask) as lease:
                entries.append(self._recover_one(record, lease))
        return RecoveryReport(scanned=len(pending), entries=tuple(entries))

    # -- prepare ---------------------------------------------------------------
    def _prepare(self, request: OperationRequest) -> PreparedOperation:
        if request.operation not in EFFECT_OPERATIONS:
            raise OperationError(
                "wrong_operation", "only file transactions are prepared; diagnostics use read()"
            )
        target = request.target
        if target is None:
            raise OperationError("missing_field", "file transactions require an exact target")
        principal = self._guard_principal(request.principal)
        policy = self._guard_policy()
        self._check_policy(policy, request.operation, target.root_id)
        if request.operation in DESTRUCTIVE_OPERATIONS and not request.confirmation:
            raise OperationDenied("confirmation_required", "destructive operations require explicit confirmation")
        reason = self._check_capability(
            capability_id=request.operation,
            local_task_id=request.request_id,
            principal=request.principal,
            root_id=target.root_id,
            target_stable_id=target.stable_id,
            phase="prepare",
            generation=policy.generation,
        )
        # Journal binding checks come first so a conflict never depends on filesystem state.
        existing = self._journal.fetch(request_key=request.request_key)
        if existing is not None:
            if existing.request_digest != request.digest or existing.operation_id != request.operation_id:
                raise OperationError("request_conflict", "request_key is already bound to a different payload")
            if existing.state not in _RETRYABLE_STATES:
                raise OperationError("request_conflict", f"bound operation is already {existing.state}")
            self._emit("prepare.replayed", "replayed", operation_id=existing.operation_id)
            return self._prepared_from_record(existing, token="", capability_reason=reason)
        if self._journal.fetch(operation_id=request.operation_id) is not None:
            raise OperationError("request_conflict", "operation_id is already bound to another request")
        busy = self._journal.active_for_target(target.stable_id)
        if busy is not None:
            raise OperationDenied("target_busy", "another transaction already holds this target")

        root = self._resolve_root(target.root_id, writable=True)
        with _DirectoryChain(root) as container:
            binding = container.verify_binding()
            container.descend(target.segments)
            observation = self._observe(container, target.leaf)
            matched, mismatched = observation.matches(target.precondition)
            if not matched:
                raise OperationDenied(
                    "target_identity_mismatch",
                    f"precondition mismatch on: {', '.join(mismatched)}",
                )
            # Bind the metadata that a rename would otherwise destroy, and refuse
            # here if this adapter could not faithfully preserve and verify it:
            # unfulfillable work never becomes a receipt, let alone an effect.
            if observation.metadata is not None:
                self._require_visible_metadata(container)
                _require_metadata_preservable(observation.metadata)
            token = self._receipt_token()
            digest = _digest_text(token)
            now = self._timestamp()
            record = JournalRecord(
                operation_id=request.operation_id,
                request_key=request.request_key,
                request_digest=request.digest,
                operation=request.operation,
                principal_id=principal.principal_id,
                root_id=target.root_id,
                target_stable_id=target.stable_id,
                target_digest=target.binding_digest(),
                precondition=target.precondition,
                policy_digest=policy.digest,
                generation=policy.generation,
                root_generation=root.generation,
                confirmation_required=request.operation in DESTRUCTIVE_OPERATIONS,
                receipt_digest=digest,
                content_digest=request.content_sha256,
                content_size=len((request.content or "").encode("utf-8")),
                desired_mode=request.desired_mode,
                blob_name=None,
                metadata_digest=None if observation.metadata is None else observation.metadata.digest(),
                metadata_blob_name=None,
                pre_existed=observation.present,
                observation=self._observation_payload(binding, observation, None),
                effect_performed=False,
                state=_STATE_PREPARED,
                result=None,
                uncertainty=(),
                error_code=None,
                revert_result=None,
                created_at_ms=now,
                updated_at_ms=now,
                schema_version=JOURNAL_SCHEMA_VERSION,
            )
            try:
                self._journal.insert_prepared(record)
            except JournalError as exc:
                if exc.code != "journal_conflict":
                    raise
                raced = self._journal.fetch(request_key=request.request_key)
                if raced is not None and raced.request_digest == request.digest:
                    self._emit("prepare.replayed", "replayed", operation_id=raced.operation_id)
                    return self._prepared_from_record(raced, token="", capability_reason=reason)
                raise OperationError("request_conflict", "operation identity is already bound") from exc
        self._emit("prepare.recorded", "recorded", operation_id=request.operation_id)
        return self._prepared_from_record(
            self._journal.fetch(operation_id=request.operation_id) or record,
            token=token,
            capability_reason=reason,
        )

    def _receipt_token(self) -> str:
        token = self._receipt_factory()
        if type(token) is not str or not 16 <= len(token) <= 128:
            raise OperationUnavailable("receipt_factory_invalid", "receipt token must be 16-128 characters")
        return token

    def _prepared_from_record(self, record: JournalRecord, *, token: str, capability_reason: str) -> PreparedOperation:
        target = record.target()
        return PreparedOperation(
            operation_id=record.operation_id,
            request_digest=record.request_digest,
            receipt_token=token,
            receipt_digest=record.receipt_digest,
            confirmation_required=record.confirmation_required,
            confirmation_instruction=_CONFIRMATION_INSTRUCTION,
            operation=record.operation,
            state=record.state,
            target=target,
            generation=record.generation,
            root_generation=record.root_generation,
            policy_digest=record.policy_digest,
            root_binding_digest=record.root_binding(),
            metadata_digest=record.metadata_digest,
            capability_reason=capability_reason,
            created_at_ms=record.created_at_ms,
            replayed=not bool(token),
        )

    # -- apply -----------------------------------------------------------------
    def _revalidate_metadata_binding(
        self, record: JournalRecord, observation: TargetObservation, *, mode: int, container: _DirectoryChain
    ) -> TargetMetadata | None:
        """Prove the live target still carries the fingerprint prepare bound.

        Returns the metadata the published inode must carry (the bound one, with
        only the caller's explicitly requested permission mode changed), or
        ``None`` when the transaction creates the file and there is no earlier
        metadata to preserve. Every refusal here happens before any write.
        """
        if not observation.present or observation.metadata is None:
            if record.metadata_digest is not None:
                self._mark_invalidated(record, "target_metadata_mismatch")
                raise OperationDenied(
                    "target_metadata_mismatch", "recorded metadata binding has no observed fingerprint to match"
                )
            return None
        if record.metadata_digest is None or observation.metadata.digest() != record.metadata_digest:
            self._mark_invalidated(record, "target_metadata_mismatch")
            raise OperationDenied(
                "target_metadata_mismatch",
                "ownership, permissions or extended attributes changed after prepare: the bound metadata "
                "fingerprint no longer matches the target",
            )
        try:
            self._require_visible_metadata(container)
            _require_metadata_preservable(observation.metadata)
        except OperationDenied as refusal:
            self._mark_invalidated(record, refusal.code)
            raise
        return replace(observation.metadata, mode=mode)

    def _expected_post_effect_metadata(
        self, record: JournalRecord, effective_mode: int | None
    ) -> tuple[bool, str | None]:
        """Recover the digest a committed effect must have left on the target.

        ``established`` is false when the private halves needed to reconstruct
        the fingerprint are missing or corrupt: recovery then has to classify the
        row as uncertain instead of claiming the metadata was preserved.
        """
        if record.metadata_digest is None:
            return True, None
        if record.metadata_blob_name is None:
            return False, None
        try:
            stored = self._journal.read_blob(record.metadata_blob_name)
            metadata = _metadata_from_blob(stored)
        except (JournalError, OperationAdapterError):
            return False, None
        if metadata.digest() != record.metadata_digest:
            return False, None
        mode = metadata.mode if effective_mode is None else effective_mode
        return True, replace(metadata, mode=mode).digest()

    def _apply(
        self,
        request: OperationRequest,
        operation_id: str,
        receipt_token: str,
        confirmation: bool,
    ) -> OperationResult:
        if type(operation_id) is not str or _ID_RE.fullmatch(operation_id) is None:
            raise OperationError("invalid_id", "operation_id is not a stable ID")
        if type(receipt_token) is not str or not 16 <= len(receipt_token) <= 128:
            raise OperationError("invalid_token", "receipt token is not bounded text")
        if request.operation != OP_FILE_WRITE:
            raise OperationError("wrong_operation", "only file transactions can be applied")
        if request.operation_id != operation_id:
            raise OperationDenied("receipt_binding_mismatch", "operation id is not bound to this request")
        record = self._journal.fetch(operation_id=operation_id)
        if record is None:
            raise OperationDenied("receipt_not_found", "no durable receipt binds this operation")
        if record.request_digest != request.digest:
            raise OperationDenied("receipt_request_mismatch", "request does not match the durable receipt binding")
        if _digest_text(receipt_token) != record.receipt_digest:
            raise OperationDenied("receipt_binding_mismatch", "receipt token does not match the durable binding")
        if record.confirmation_required and confirmation is not True:
            raise OperationDenied("confirmation_required", "destructive effect requires explicit confirmation")

        target = record.target()
        if target is None or record.precondition is None:
            raise JournalError("invalid_record", "recorded target or precondition is incomplete")
        lease_ask = EffectLeaseAsk(
            phase=LEASE_PHASE_EFFECT,
            operation=record.operation,
            operation_id=record.operation_id,
            request_digest=request.digest,
            principal_id=request.principal.principal_id,
            root_id=record.root_id,
            target_stable_id=target.stable_id,
        )
        with self._effect_lease_scope(lease_ask) as lease:
            # Fresh authority revalidation happens only while the service lease is
            # held. A preliminary snapshot followed by a released lock never
            # authorizes a write: everything committed below runs in this scope.
            self._guard_principal(request.principal)
            policy = self._guard_policy()
            try:
                self._check_policy(
                    policy, record.operation, record.root_id, binding=(record.generation, record.policy_digest)
                )
                reason = self._check_capability(
                    capability_id=record.operation,
                    local_task_id=request.request_id,
                    principal=request.principal,
                    root_id=record.root_id,
                    target_stable_id=target.stable_id,
                    phase="effect",
                    generation=policy.generation,
                )
                # A capability decision that paused, restricted, revoked or
                # otherwise changed the owner policy while it was asked cannot
                # authorize this effect: read the live policy again under the
                # lease and apply the full binding check to that fresh read.
                policy_now = self._guard_policy()
                if (policy_now.generation, policy_now.digest) != (policy.generation, policy.digest):
                    self._check_policy(
                        policy_now, record.operation, record.root_id,
                        binding=(record.generation, record.policy_digest),
                    )
                self._check_protected_target(
                    ProtectedTargetAsk(
                        phase=LEASE_PHASE_EFFECT,
                        operation=record.operation,
                        principal_id=request.principal.principal_id,
                        root_id=str(record.root_id),
                        relative_path=target.relative_path,
                        target_stable_id=target.stable_id,
                    )
                )
            except OperationDenied as denial:
                # Owner revocations are authoritative: invalidate the prepared receipt durably so it
                # can never be applied later. Transient guard failures leave it retryable.
                if denial.code in _INVALIDATING_DENIAL_CODES:
                    self._mark_invalidated(record, denial.code)
                raise

            if record.state in _REPLAYABLE_STATES:
                if not isinstance(record.result, dict):
                    # A committed effect with an unreadable result is reported, never replayed blind.
                    raise OperationUnavailable(
                        "effect_state_uncertain",
                        f"operation is {record.state} with no durable result; run recover()",
                    )
                cached = self._result_from_record(record, cached=True)
                self._emit("apply.cached_replay", "replayed", operation_id=record.operation_id)
                return cached
            if record.state in (_STATE_EFFECT_STARTED, _STATE_REVERT_STARTED, _STATE_UNCERTAIN):
                raise OperationUnavailable(
                    "effect_state_uncertain",
                    f"operation is {record.state}; run recover() before any retry",
                )
            if record.state not in _RETRYABLE_STATES:
                raise OperationDenied("operation_state_invalid", f"operation is {record.state}")

            root = self._resolve_root(record.root_id, writable=True)
            with _DirectoryChain(root) as container:
                binding = container.verify_binding()
                if record.root_binding() is not None and binding != record.root_binding():
                    self._mark_invalidated(record, "root_binding_changed")
                    raise OperationDenied("root_binding_changed", "registered root binding changed after prepare")
                if root.generation != record.root_generation:
                    self._mark_invalidated(record, "root_generation_changed")
                    raise OperationDenied("root_generation_changed", "registry generation changed after prepare")
                container.descend(target.segments)
                observation = self._observe(container, target.leaf)
                matched, mismatched = observation.matches(record.precondition)
                if not matched:
                    self._mark_invalidated(record, "target_identity_mismatch")
                    raise OperationDenied(
                        "target_identity_mismatch", f"precondition mismatch on: {', '.join(mismatched)}"
                    )

                content = (request.content or "").encode("utf-8")
                if _digest_bytes(content) != record.content_digest or len(content) != record.content_size:
                    raise OperationDenied("receipt_request_mismatch", "content binding does not match the receipt")
                mode = record.desired_mode
                if mode is None:
                    mode = observation.mode if observation.present else 0o644

                # Revalidate the bound metadata fingerprint now, under the held
                # lease. A chown or an attribute edit leaves device, inode, mode,
                # size and content bytes all untouched, so this is the only check
                # that can see it; it must run before anything is written.
                expected_metadata = self._revalidate_metadata_binding(
                    record, observation, mode=mode, container=container
                )

                # Last attestation before any durable effect: the lease must still be
                # held now, so no revoked or changed authority could have committed
                # between the checks above and the commit below.
                self._require_lease_held(lease, "the effect intent marker")
                blob_name: str | None = None
                metadata_blob_name: str | None = None
                if observation.present:
                    blob_name = self._journal.store_blob(record.operation_id, observation.content or b"")
                    # A rollback must restore the fingerprint the original bytes
                    # belonged to, not whatever the file happens to carry when the
                    # rollback is asked for, so it is kept privately and durably.
                    if observation.metadata is not None:
                        metadata_blob_name = self._journal.store_blob(
                            record.operation_id,
                            observation.metadata.bytes_form(),
                            kind=_BLOB_KIND_METADATA,
                        )
                self._journal.set_effect_started(
                    record.operation_id,
                    observation=self._observation_payload(binding, observation, None),
                    blob_name=blob_name,
                    pre_existed=observation.present,
                    content_digest=record.content_digest or "",
                    content_size=len(content),
                    desired_mode=mode,
                    metadata_digest=record.metadata_digest,
                    metadata_blob_name=metadata_blob_name,
                )
                try:
                    self._effect_write(
                        container, leaf=target.leaf, content=content, mode=mode, preserve=expected_metadata
                    )
                except _EffectError as exc:
                    if exc.performed:
                        return self._uncertain_result(
                            record, before=observation, code=exc.code, detail=exc.message
                        )
                    self._journal.finish(
                        record.operation_id,
                        expect=(_STATE_EFFECT_STARTED,),
                        state=_STATE_FAILED,
                        error_code=exc.code,
                        observation=self._observation_payload(binding, observation, None),
                    )
                    self._emit("effect.not_performed", "failed", operation_id=record.operation_id, fields={"code": exc.code})
                    raise OperationUnavailable(exc.code, exc.message) from exc

                self._journal.set_effect_performed(record.operation_id)
                after = self._observe(container, target.leaf)
                expected_digest = None if expected_metadata is None else expected_metadata.digest()
                content_verified = (
                    after.present
                    and after.sha256 == record.content_digest
                    and after.size == len(content)
                    and after.mode == mode
                )
                metadata_verified = after.metadata_matches(expected_digest)
                verified = content_verified and metadata_verified
                uncertainty: tuple[str, ...] = ()
                if not verified:
                    notes = ["post_effect_verification_failed: the file does not match the intended identity"]
                    if not metadata_verified:
                        notes.append(
                            "metadata_not_preserved: the published inode does not carry the bound numeric "
                            "owner, permission mode or extended-attribute fingerprint"
                        )
                    notes.append("run recover(); revert is available while a backup blob exists")
                    uncertainty = tuple(notes)
                result = self._build_applied_result(
                    record,
                    target=target,
                    before=observation,
                    after=after,
                    mode=mode,
                    blob_name=blob_name,
                    metadata_blob_name=metadata_blob_name,
                    verified=verified,
                    metadata_preserved=metadata_verified,
                    uncertainty=uncertainty,
                    capability_reason=reason,
                )
                payload = result.to_public_dict()
                if _safe_json_size(payload) > MAX_JOURNAL_RESULT_BYTES:
                    payload = {**payload, "facts": {"result_too_large": True}}
                try:
                    committed = self._journal.finish(
                        record.operation_id,
                        expect=(_STATE_EFFECT_STARTED,),
                        state=_STATE_APPLIED if verified else _STATE_APPLIED_UNCERTAIN,
                        result=payload,
                        observation=self._observation_payload(binding, observation, after),
                        uncertainty=uncertainty,
                    )
                except JournalError:
                    return self._uncertain_result(record, before=observation, code="result_not_committed")
                if not committed:
                    return self._uncertain_result(record, before=observation, code="result_state_conflict")
                self._emit(
                    "effect.performed" if verified else "effect.performed_unverified",
                    "applied" if verified else "uncertain",
                    operation_id=record.operation_id,
                )
                return result

    def _effect_write(
        self,
        container: _DirectoryChain,
        *,
        leaf: str,
        content: bytes,
        mode: int,
        preserve: TargetMetadata | None = None,
    ) -> None:
        """Create an exclusive temporary file, publish its exact metadata, then rename it.

        An atomic replace publishes a *new* inode, so ownership, permissions and
        extended attributes have to be complete on the temporary file before the
        rename: the rename is the only moment the target changes, and it must not
        be able to expose a half-restored inode. Every restoration is proved by
        reading the same inode back. Anything that fails or fails to verify is
        reported with ``performed=False`` after unlinking the temporary file, so
        the target still holds its original bytes and metadata.
        """
        temporary = f".osop-{secrets.token_hex(8)}.tmp"
        handle: int | None = None
        publishing = False
        try:
            try:
                handle = os.open(
                    temporary,
                    os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                    0o600,
                    dir_fd=container.final_fd,
                )
            except OSError as exc:
                raise _EffectError(
                    "temporary_create_failed",
                    f"temporary file could not be created: {_errno_name(exc)}",
                    performed=False,
                ) from exc
            try:
                _write_all(handle, content)
                os.fsync(handle)
                if preserve is None:
                    os.fchmod(handle, mode)
                else:
                    self._restore_metadata(handle, preserve)
                os.fsync(handle)
            except OperationAdapterError as exc:
                raise _EffectError(
                    exc.code, f"the publishing file could not be prepared: {exc.message}", performed=False
                ) from exc
            except OSError as exc:
                raise _EffectError(
                    "temporary_write_failed",
                    f"temporary file could not be written: {_errno_name(exc)}",
                    performed=False,
                ) from exc
            publishing = True
        finally:
            if handle is not None:
                try:
                    os.close(handle)
                except OSError:
                    pass
            if not publishing:
                # An incomplete or unverifiable publishing file is discarded; the
                # target keeps its original bytes and its original metadata.
                self._remove_temporary(container, temporary)
        try:
            os.replace(temporary, leaf, src_dir_fd=container.final_fd, dst_dir_fd=container.final_fd)
        except OSError as exc:
            self._remove_temporary(container, temporary)
            raise _EffectError(
                "rename_failed", f"atomic rename could not be performed: {_errno_name(exc)}", performed=False
            ) from exc
        try:
            os.fsync(container.final_fd)
        except OSError as exc:
            raise _EffectError(
                "directory_sync_unverified", f"directory sync failed after rename: {_errno_name(exc)}", performed=True
            ) from exc

    @staticmethod
    def _restore_metadata(handle: int, expected: TargetMetadata) -> None:
        """Put the bound fingerprint on the inode that is about to be published.

        Owner first, because ``fchown`` clears the setuid/setgid bits, then the
        mode, then the ``user.`` attributes the adapter is allowed to re-create;
        finally the inode is read back through the very descriptor that holds it
        and compared field by field. Nothing here uses a privilege helper: if the
        calling credential cannot restore this ownership, the syscall fails and
        the transaction is refused before the rename.
        """
        try:
            os.fchown(handle, expected.uid, expected.gid)
            os.fchmod(handle, expected.mode)
            view = _xattr_view(handle)
            for name, value in expected.preserved_xattrs():
                os.setxattr(view, name, value)
        except OperationAdapterError:
            raise
        except OSError as exc:
            raise OperationUnavailable(
                "metadata_restore_failed", f"metadata could not be restored on the publishing file: {_errno_name(exc)}"
            ) from exc
        published = CoreOperationsAdapter._metadata_of(handle, os.fstat(handle))
        if published.digest() != expected.digest():
            raise OperationUnavailable(
                "metadata_restore_unverified",
                "the publishing file does not carry the bound owner/mode/xattr fingerprint",
            )

    @staticmethod
    def _remove_temporary(container: _DirectoryChain, temporary: str) -> None:
        try:
            os.unlink(temporary, dir_fd=container.final_fd)
        except OSError:
            pass

    def _build_applied_result(
        self,
        record: JournalRecord,
        *,
        target: OperationTarget,
        before: TargetObservation,
        after: TargetObservation,
        mode: int,
        blob_name: str | None,
        metadata_blob_name: str | None,
        verified: bool,
        metadata_preserved: bool,
        uncertainty: tuple[str, ...],
        capability_reason: str,
    ) -> OperationResult:
        # An effect is only ever "verified" when its metadata preservation was
        # verified too; a replaced file that lost its owner or attributes is an
        # unverified effect, never a successful reversible one.
        verified = bool(verified) and bool(metadata_preserved)
        # A replacement is only truly undoable when both private halves of the
        # original survived: its bytes *and* the metadata fingerprint they belong
        # to. Anything less must never be advertised as reversible.
        reversible = True if not before.present else bool(blob_name and metadata_blob_name)
        facts = {
            "target_stable_id": target.stable_id,
            "target_digest": target.binding_digest(),
            "pre_existed": before.present,
            "backup_retained": bool(blob_name),
            "content_digest": record.content_digest,
            "content_size": record.content_size,
            "mode": mode,
            "device": after.device,
            "inode": after.inode,
            "owner_uid": after.uid,
            "owner_gid": after.gid,
            "metadata_digest": after.metadata_digest,
            "metadata_preserved": metadata_preserved,
            "verified": verified,
            "reversible": reversible,
            "capability_reason": capability_reason,
        }
        recovery = (_REVERT_INSTRUCTION,) if reversible else ()
        receipt = _build_receipt(
            record.operation,
            target,
            before.to_public_dict(),
            after.to_public_dict(),
            "observed" if verified else "uncertain",
            uncertainty,
            recovery,
        )
        return OperationResult(
            operation_id=record.operation_id,
            request_digest=record.request_digest,
            operation=record.operation,
            state="applied" if verified else "uncertain",
            receipt=receipt,
            facts=facts,
            uncertainty=uncertainty,
            error_code=None if verified else "post_effect_verification_failed",
            reversible=reversible,
            cached_replay=False,
            at_ms=self._timestamp(),
        )

    def _uncertain_result(
        self, record: JournalRecord, *, before: TargetObservation, code: str, detail: str = ""
    ) -> OperationResult:
        """Report an effect whose durability cannot be established. Never retried silently."""
        target = record.target()
        uncertainty = (
            (
                "effect_state_uncertain: the effect may have been performed while its durable "
                "result could not be committed; run recover()"
            ),
            f"durability_code: {code}",
        )
        recovery = (
            _REVERT_INSTRUCTION,
            "run recover() to re-observe the exact target identity before retrying",
        )
        receipt = _build_receipt(
            record.operation,
            target,
            before.to_public_dict(),
            {"durable_record_committed": False, "state": _STATE_EFFECT_STARTED},
            "uncertain",
            uncertainty,
            recovery,
        )
        # Best-effort durable marker so the next caller cannot re-run the effect.
        try:
            self._journal.update_state(
                record.operation_id,
                expect=(_STATE_EFFECT_STARTED,),
                state=_STATE_APPLIED_UNCERTAIN,
                columns={"error_code": code, "uncertainty_json": {"items": list(uncertainty)}},
                fault_point="journal.mark_uncertain",
            )
        except JournalError:
            pass
        self._emit("effect.uncertain", "uncertain", operation_id=record.operation_id, fields={"code": code})
        return OperationResult(
            operation_id=record.operation_id,
            request_digest=record.request_digest,
            operation=record.operation,
            state="uncertain",
            receipt=receipt,
            facts={
                "operation": record.operation,
                "request_id": record.operation_id,
                "target_stable_id": None if target is None else target.stable_id,
                "durable_record_committed": False,
                "durability_code": code,
                "content_digest": record.content_digest,
            },
            uncertainty=uncertainty,
            error_code=code,
            reversible=record.reversible,
            cached_replay=False,
            at_ms=self._timestamp(),
        )

    def _mark_invalidated(self, record: JournalRecord, code: str) -> bool:
        """Durably invalidate prepared work. Guards are rechecked on every attempt anyway."""
        state = (
            _STATE_ABORTED
            if code in {"target_identity_mismatch", "target_metadata_mismatch", "revert_identity_mismatch"}
            else _STATE_INVALIDATED
        )
        marked = False
        try:
            marked = self._journal.update_state(
                record.operation_id,
                expect=(record.state,),
                state=state,
                columns={"error_code": code},
                fault_point="journal.invalidate",
            )
        except JournalError:
            marked = False
        if not marked:
            self._emit("journal.invalidate_failed", "degraded", operation_id=record.operation_id, fields={"code": code})
        return marked

    def _result_from_record(self, record: JournalRecord, *, cached: bool) -> OperationResult:
        payload = record.result if isinstance(record.result, dict) else {}
        receipt = _rebuild_receipt(payload.get("receipt"))
        state = payload.get("state", record.state)
        if state not in _RESULT_STATES:
            state = record.state if record.state in _RESULT_STATES else "uncertain"
        if cached:
            state = "cached_replay" if record.state == _STATE_APPLIED else "uncertain"
        elif record.state == _STATE_APPLIED_UNCERTAIN:
            state = "uncertain"
        facts = payload.get("facts") if isinstance(payload.get("facts"), dict) else {}
        uncertainty = payload.get("uncertainty") if isinstance(payload.get("uncertainty"), list) else list(record.uncertainty)
        return OperationResult(
            operation_id=record.operation_id,
            request_digest=record.request_digest,
            operation=record.operation,
            state=state,
            receipt=receipt,
            facts=dict(facts),
            uncertainty=tuple(item for item in uncertainty if type(item) is str),
            error_code=record.error_code,
            reversible=record.reversible,
            cached_replay=cached,
            at_ms=record.updated_at_ms,
        )

    # -- revert ----------------------------------------------------------------
    def _revert(self, operation_id: str, receipt_token: str, confirmation: bool) -> OperationResult:
        if type(operation_id) is not str or _ID_RE.fullmatch(operation_id) is None:
            raise OperationError("invalid_id", "operation_id is not a stable ID")
        if type(receipt_token) is not str or not 16 <= len(receipt_token) <= 128:
            raise OperationError("invalid_token", "receipt token is not bounded text")
        if confirmation is not True:
            raise OperationDenied("confirmation_required", "revert is destructive and requires explicit confirmation")
        record = self._journal.fetch(operation_id=operation_id)
        if record is None:
            raise OperationDenied("receipt_not_found", "no durable receipt binds this operation")
        if _digest_text(receipt_token) != record.receipt_digest:
            raise OperationDenied("receipt_binding_mismatch", "receipt token does not match the durable binding")
        if record.operation != OP_FILE_WRITE:
            raise OperationDenied("wrong_operation", "only file transactions can be reverted")

        # Revert is bound to the principal that prepared the original transaction.
        claim = RequesterPrincipal(kind="core_service", principal_id=record.principal_id)
        target = record.target()
        if target is None:
            raise JournalError("invalid_record", "recorded target is incomplete")
        lease_ask = EffectLeaseAsk(
            phase=LEASE_PHASE_REVERT,
            operation=OP_FILE_REVERT,
            operation_id=record.operation_id,
            request_digest=record.request_digest,
            principal_id=record.principal_id,
            root_id=record.root_id,
            target_stable_id=target.stable_id,
        )
        with self._effect_lease_scope(lease_ask) as lease:
            # The rollback is an effect too: fresh authority revalidation, root and
            # target identity checks, the restore/remove commit and the durable
            # revert outcome all run while this lease is held.
            self._guard_principal(claim)
            policy = self._guard_policy()
            self._check_policy(
                policy, OP_FILE_REVERT, record.root_id, binding=(record.generation, record.policy_digest)
            )
            reason = self._check_capability(
                capability_id=OP_FILE_REVERT,
                local_task_id=record.operation_id,
                principal=claim,
                root_id=record.root_id,
                target_stable_id=target.stable_id,
                phase="revert",
                generation=policy.generation,
            )
            # Same rule as apply: a capability decision that changed the live
            # policy while it was asked cannot authorize this rollback.
            policy_now = self._guard_policy()
            if (policy_now.generation, policy_now.digest) != (policy.generation, policy.digest):
                self._check_policy(
                    policy_now, OP_FILE_REVERT, record.root_id,
                    binding=(record.generation, record.policy_digest),
                )
            self._check_protected_target(
                ProtectedTargetAsk(
                    phase=LEASE_PHASE_REVERT,
                    operation=OP_FILE_REVERT,
                    principal_id=record.principal_id,
                    root_id=str(record.root_id),
                    relative_path=target.relative_path,
                    target_stable_id=target.stable_id,
                )
            )

            if record.state == _STATE_REVERTED:
                payload = record.revert_result if isinstance(record.revert_result, dict) else None
                if payload is None:
                    raise OperationUnavailable(
                        "effect_state_uncertain", "reverted operation has no durable result; run recover()"
                    )
                result = self._result_from_payload(payload, record, cached=True, revert=True)
                self._emit("revert.cached_replay", "replayed", operation_id=record.operation_id)
                return result
            if record.state not in _REVERTIBLE_STATES:
                raise OperationDenied("operation_state_invalid", f"operation is {record.state}")
            if not record.reversible:
                raise OperationDenied("not_reversible", "no private backup is available for this operation")

            root = self._resolve_root(record.root_id, writable=True)
            with _DirectoryChain(root) as container:
                binding = container.verify_binding()
                if record.root_binding() is not None and binding != record.root_binding():
                    raise OperationDenied("root_binding_changed", "registered root binding changed")
                if root.generation != record.root_generation:
                    raise OperationDenied("root_generation_changed", "registry generation changed")
                container.descend(target.segments)
                current = self._observe(container, target.leaf)
                recorded_after = _precondition_from_facts(record.observation.get("after"))
                if recorded_after is None:
                    raise JournalError("invalid_record", "post-effect identity was never recorded")
                matched, mismatched = current.matches(recorded_after)
                if not matched:
                    if record.state == _STATE_APPLIED_UNCERTAIN:
                        # The effect was never confirmed and the target has since moved on: only
                        # owner review can resolve it, so escalate the row durably for recovery.
                        self._journal.update_state(
                            operation_id,
                            expect=(_STATE_APPLIED_UNCERTAIN,),
                            state=_STATE_UNCERTAIN,
                            columns={"error_code": "revert_identity_mismatch"},
                            fault_point="journal.escalate_uncertain",
                        )
                    raise OperationDenied(
                        "revert_identity_mismatch",
                        f"target changed after the effect; mismatch on: {', '.join(mismatched)}",
                    )
                # A rollback may only ever be applied to the *metadata-bound*
                # target it recorded. Ownership or attributes moved since the
                # effect means someone else owns this file's state now and this
                # adapter would be overwriting their change.
                bound_post_effect = _metadata_digest_from_facts(record.observation.get("after"))
                if not current.metadata_matches(bound_post_effect):
                    if record.state == _STATE_APPLIED_UNCERTAIN:
                        # The same owner-review escalation the identity check uses:
                        # an unconfirmed effect whose target has since moved on in
                        # *any* way must not stay replayable.
                        self._journal.update_state(
                            operation_id,
                            expect=(_STATE_APPLIED_UNCERTAIN,),
                            state=_STATE_UNCERTAIN,
                            columns={"error_code": "revert_metadata_mismatch"},
                            fault_point="journal.escalate_uncertain",
                        )
                    raise OperationDenied(
                        "revert_metadata_mismatch",
                        "target ownership or extended attributes changed after the effect; the recorded "
                        "metadata fingerprint no longer matches",
                    )
                recorded_before = _precondition_from_facts(record.observation.get("before"))
                if recorded_before is None:
                    raise JournalError("invalid_record", "pre-effect identity was never recorded")

                # Every rollback destroys the inode that is there now: a
                # replacement republishes over it, a creation undo removes it.
                # Either can discard a privilege-bearing attribute this worker
                # cannot even enumerate -- a planted one stays invisible to the
                # post-effect digest match above -- so the same visibility
                # proof that guards the replace guards the remove too, before
                # the rollback intent marker is written.
                self._require_visible_metadata(container)

                restore: bytes | None = None
                restore_metadata: TargetMetadata | None = None
                restore_mode = recorded_before.mode if recorded_before.mode is not None else 0o644
                if record.pre_existed:
                    if record.blob_name is None or record.metadata_blob_name is None:
                        raise JournalError("invalid_record", "a replacement is missing its private backup blobs")
                    blob = self._journal.read_blob(record.blob_name)
                    if _digest_bytes(blob) != recorded_before.sha256:
                        raise OperationDenied("backup_digest_mismatch", "private backup does not match the recorded identity")
                    restore = blob
                    # The fingerprint to restore is the one bound before the effect,
                    # read back from the private durable copy and re-proved by digest.
                    if record.metadata_digest is None:
                        raise JournalError("invalid_record", "a replacement has no bound metadata fingerprint")
                    stored = self._journal.read_blob(record.metadata_blob_name)
                    restore_metadata = _metadata_from_blob(stored)
                    if restore_metadata.digest() != record.metadata_digest:
                        raise OperationDenied(
                            "backup_metadata_mismatch",
                            "the stored metadata fingerprint is not the one bound to this receipt",
                        )
                    if restore_metadata.mode != restore_mode:
                        raise OperationDenied(
                            "backup_metadata_mismatch", "the stored metadata mode is not the recorded pre-effect mode"
                        )
                    _require_metadata_preservable(restore_metadata)

                # Last attestation before the rollback intent marker: the lease must
                # still be held, so a revocation cannot slip between check and undo.
                self._require_lease_held(lease, "the revert intent marker")
                self._journal.update_state(
                    operation_id,
                    expect=(_STATE_APPLIED, _STATE_APPLIED_UNCERTAIN),
                    state=_STATE_REVERT_STARTED,
                    columns={"error_code": None},
                    fault_point="journal.revert_started",
                )
                try:
                    if restore is None:
                        self._effect_remove(container, leaf=target.leaf)
                    else:
                        self._effect_write(
                            container,
                            leaf=target.leaf,
                            content=restore,
                            mode=restore_mode,
                            preserve=restore_metadata,
                        )
                except _EffectError as exc:
                    if exc.performed:
                        self._emit("revert.uncertain", "uncertain", operation_id=operation_id, fields={"code": exc.code})
                        raise OperationUnavailable(
                            "revert_state_uncertain", "revert may have been performed; run recover()"
                        ) from exc
                    self._journal.update_state(
                        operation_id,
                        expect=(_STATE_REVERT_STARTED,),
                        state=_STATE_APPLIED,
                        columns={"error_code": exc.code},
                        fault_point="journal.revert_failed",
                    )
                    raise OperationUnavailable(exc.code, exc.message) from exc

                after = self._observe(container, target.leaf)
                if restore is None:
                    verified = not after.present
                    expected_facts = {"present": False}
                    restored_digest: str | None = None
                else:
                    restored_digest = None if restore_metadata is None else restore_metadata.digest()
                    verified = (
                        after.present
                        and after.sha256 == recorded_before.sha256
                        and after.mode == restore_mode
                        and restored_digest is not None
                        and after.metadata_digest == restored_digest
                    )
                    expected_facts = after.to_public_dict()
                if not verified:
                    self._emit("revert.uncertain", "uncertain", operation_id=operation_id, fields={"code": "revert_unverified"})
                    raise OperationUnavailable(
                        "revert_unverified",
                        "revert could not be verified against the recorded content and metadata identity; run recover()",
                    )
                if record.blob_name is not None:
                    self._journal.forget_blob(record.blob_name)
                if record.metadata_blob_name is not None:
                    self._journal.forget_blob(record.metadata_blob_name)
                facts = {
                    "operation": OP_FILE_REVERT,
                    "request_id": operation_id,
                    "target_stable_id": target.stable_id,
                    "restored_previous": restore is not None,
                    "removed_created_file": restore is None,
                    "mode": restore_mode if restore is not None else None,
                    "device": after.device,
                    "inode": after.inode,
                    "owner_uid": after.uid,
                    "owner_gid": after.gid,
                    "metadata_digest": after.metadata_digest,
                    "metadata_restored": (
                        None if restore is None
                        else restored_digest is not None and after.metadata_digest == restored_digest
                    ),
                    "backup_retained": False,
                    "capability_reason": reason,
                }
                receipt = _build_receipt(
                    OP_FILE_REVERT,
                    target,
                    current.to_public_dict(),
                    expected_facts,
                    "observed",
                    (),
                    (),
                )
                result = OperationResult(
                    operation_id=operation_id,
                    request_digest=record.request_digest,
                    operation=OP_FILE_REVERT,
                    state="reverted",
                    receipt=receipt,
                    facts=facts,
                    uncertainty=(),
                    error_code=None,
                    reversible=False,
                    cached_replay=False,
                    at_ms=self._timestamp(),
                )
                committed = self._journal.finish(
                    operation_id,
                    expect=(_STATE_REVERT_STARTED,),
                    state=_STATE_REVERTED,
                    result=result.to_public_dict(),
                    observation=self._observation_payload(binding, current, after),
                    blob_name=None,
                    metadata_blob_name=None,
                    revert=True,
                    fault_point="journal.revert_finish",
                )
                if not committed:
                    raise OperationUnavailable(
                        "revert_result_not_committed", "revert succeeded but the durable result could not be recorded"
                    )
                self._emit("revert.performed", "reverted", operation_id=operation_id)
                return result

    def _effect_remove(self, container: _DirectoryChain, *, leaf: str) -> None:
        try:
            os.unlink(leaf, dir_fd=container.final_fd)
        except OSError as exc:
            raise _EffectError(
                "unlink_failed", f"created file could not be removed: {_errno_name(exc)}", performed=False
            ) from exc
        try:
            os.fsync(container.final_fd)
        except OSError as exc:
            raise _EffectError(
                "directory_sync_unverified", f"directory sync failed after unlink: {_errno_name(exc)}", performed=True
            ) from exc

    def _result_from_payload(self, payload: Mapping[str, Any], record: JournalRecord, *, cached: bool, revert: bool) -> OperationResult:
        state = payload.get("state")
        if type(state) is not str or state not in _RESULT_STATES:
            raise JournalError("invalid_record", "stored result state is invalid")
        receipt = _rebuild_receipt(payload.get("receipt"))
        facts = payload.get("facts") if isinstance(payload.get("facts"), dict) else {}
        uncertainty = payload.get("uncertainty") if isinstance(payload.get("uncertainty"), list) else []
        return OperationResult(
            operation_id=record.operation_id,
            request_digest=record.request_digest,
            operation=OP_FILE_REVERT if revert else str(payload.get("operation", record.operation)),
            state="revert_cached_replay" if revert else "cached_replay",
            receipt=receipt,
            facts=dict(facts),
            uncertainty=tuple(item for item in uncertainty if type(item) is str),
            error_code=None,
            reversible=False if revert else record.reversible,
            cached_replay=cached,
            at_ms=record.updated_at_ms,
        )

    # -- read-only diagnostics -------------------------------------------------
    def _read(self, request: OperationRequest) -> OperationResult:
        if request.operation not in READ_ONLY_OPERATIONS:
            raise OperationError("wrong_operation", "read() accepts diagnostics operations only")
        self._guard_principal(request.principal)
        policy = self._guard_policy()
        self._check_policy(policy, request.operation, None)
        self._check_capability(
            capability_id=request.operation,
            local_task_id=request.request_id,
            principal=request.principal,
            root_id=None,
            target_stable_id="read_only_diagnostics",
            phase="read",
            generation=policy.generation,
        )
        rows, total, truncated, provenance = self._diagnostics(request)
        facts: dict[str, object] = {
            "items": rows,
            "count": total,
            "returned": len(rows),
            "truncated": truncated,
            "page_limit": request.page_limit,
            "provenance": provenance,
            "mutation_performed": False,
            "journal_written": False,
            "control_surface": "none",
        }
        receipt = _build_receipt(
            request.operation,
            None,
            {"mutation_performed": False, "journal_written": False, "provider": provenance},
            {"count": total, "returned": len(rows), "truncated": truncated},
            "observed",
            ("read-only observation only; no service, package, network or device control is exposed",),
            (),
        )
        self._emit(
            "read.performed",
            "observed",
            operation_id=request.operation_id,
            fields={"operation": request.operation, "returned": str(len(rows))},
        )
        return OperationResult(
            operation_id=request.operation_id,
            request_digest=request.digest,
            operation=request.operation,
            state="read_only",
            receipt=receipt,
            facts=facts,
            uncertainty=(),
            error_code=None,
            reversible=False,
            cached_replay=False,
            at_ms=self._timestamp(),
        )

    def _diagnostics(self, request: OperationRequest) -> tuple[list[dict[str, object]], int, bool, str]:
        if request.operation == OP_SERVICE_DIAGNOSTICS:
            provider, getter, kind, validate = (
                self._service_provider, "service_snapshots", "service", self._validate_service_row,
            )
        else:
            provider, getter, kind, validate = (
                self._resource_provider, "resource_snapshots", "resource", self._validate_resource_row,
            )
        if provider is None:
            raise OperationUnavailable("provider_missing", f"no {kind} diagnostics provider is injected")
        call = getattr(provider, getter, None)
        if not callable(call):
            raise OperationUnavailable("provider_invalid", f"{kind} provider lacks {getter}")
        try:
            raw = call()
        except OperationAdapterError:
            raise
        except Exception as exc:
            raise OperationUnavailable("provider_failed", f"{kind} provider failed: {type(exc).__name__}") from exc
        if type(raw) not in {list, tuple}:
            raise OperationUnavailable("provider_output_invalid", "provider must return a list or tuple")
        if len(raw) > MAX_DIAGNOSTIC_ROWS:
            raise OperationUnavailable("provider_over_limit", "provider exceeded the row bound")
        rows = [validate(item) for item in raw]
        truncated = len(rows) > request.page_limit
        page = rows[: request.page_limit]
        provenance = f"injected.read_only.{kind}_provider"
        return page, len(rows), truncated, provenance

    @staticmethod
    def _validate_enum(value: object, allowed: frozenset[str], label: str) -> str:
        text = _clean_text(value, label, maximum=32)
        if text not in allowed:
            raise OperationUnavailable("provider_output_invalid", f"{label} is outside the typed enumeration")
        return text

    @staticmethod
    def _bounded_fact(fact: dict[str, object], label: str) -> dict[str, object]:
        _validate_json_tree(fact)
        if _safe_json_size(fact) > 1024:
            raise OperationUnavailable("provider_over_limit", f"{label} row exceeds the per-row byte bound")
        return fact

    def _validate_service_row(self, row: object) -> dict[str, object]:
        if type(row) is not ServiceSnapshot:
            raise OperationUnavailable("provider_output_invalid", "service row must be an exact ServiceSnapshot")
        return self._bounded_fact(
            {
                "service_id": _check_id(row.service_id, "service_id"),
                "state": self._validate_enum(row.state, SERVICE_STATES, "service state"),
                "enabled": None if row.enabled is None else _check_bool(row.enabled, "service enabled"),
                "observed_unix_ms": _check_int(row.observed_unix_ms, "service observed_unix_ms"),
                "detail": None if row.detail is None else _clean_text(row.detail, "service detail", maximum=256),
            },
            "service",
        )

    def _validate_resource_row(self, row: object) -> dict[str, object]:
        if type(row) is not ResourceSnapshot:
            raise OperationUnavailable("provider_output_invalid", "resource row must be an exact ResourceSnapshot")
        return self._bounded_fact(
            {
                "kind": self._validate_enum(row.kind, RESOURCE_KINDS, "resource kind"),
                "used_bytes": _check_optional_int(row.used_bytes, "resource used_bytes"),
                "available_bytes": _check_optional_int(row.available_bytes, "resource available_bytes"),
                "limit_bytes": _check_optional_int(row.limit_bytes, "resource limit_bytes"),
                "observed_unix_ms": _check_int(row.observed_unix_ms, "resource observed_unix_ms"),
                "detail": None if row.detail is None else _clean_text(row.detail, "resource detail", maximum=256),
            },
            "resource",
        )

    # -- restart recovery ------------------------------------------------------
    def _recover_one(self, record: JournalRecord, lease: EffectAuthorizationLease) -> RecoveryEntry:
        target = record.target()
        if target is None or record.root_id is None or record.precondition is None:
            return RecoveryEntry(record.operation_id, "unobservable", "record has no registered target", None)
        try:
            root = self._resolve_root(record.root_id, writable=False)
            with _DirectoryChain(root) as container:
                container.descend(target.segments)
                current = self._observe(container, target.leaf)
        except OperationAdapterError as exc:
            return RecoveryEntry(record.operation_id, "unobservable", exc.code, target.stable_id)
        # Classification writes durable journal outcomes, so the lease must still
        # be held here; recovery cannot bypass the effect serialization either.
        self._require_lease_held(lease, "the recovery classification write")

        intended = (
            current.present
            and current.sha256 == record.content_digest
            and current.size == record.content_size
            and record.desired_mode is not None
            and current.mode == record.desired_mode
        )
        # The effect only counts as committed when the metadata the receipt bound
        # is also what the target now carries; otherwise recovery must not claim
        # the transaction preserved the file.
        established, expected_digest = self._expected_post_effect_metadata(record, record.desired_mode)
        intended = intended and established and current.metadata_matches(expected_digest)
        matches_precondition, mismatched = current.matches(record.precondition)
        recorded_after = _precondition_from_facts(record.observation.get("after"))
        bound_after_digest = _metadata_digest_from_facts(record.observation.get("after"))
        matches_post_effect = (
            recorded_after is not None
            and current.matches(recorded_after)[0]
            and current.metadata_matches(bound_after_digest)
        )

        if record.state == _STATE_EFFECT_STARTED:
            if intended:
                return self._classify_applied(record, current, target, "effect_committed")
            if matches_precondition:
                self._journal.update_state(
                    record.operation_id,
                    expect=(_STATE_EFFECT_STARTED,),
                    state=_STATE_PREPARED,
                    columns={"effect_performed": 0, "error_code": "recovery_not_performed"},
                    fault_point="journal.recover_not_performed",
                )
                return RecoveryEntry(record.operation_id, "effect_not_performed", "target still matches the precondition", target.stable_id)
            return RecoveryEntry(
                record.operation_id, "uncertain", f"target drifted on: {', '.join(mismatched) or 'identity'}", target.stable_id
            )
        if record.state == _STATE_REVERT_STARTED:
            if matches_precondition and record.precondition.expected_state == "absent" and not current.present:
                self._journal.finish(
                    record.operation_id,
                    expect=(_STATE_REVERT_STARTED,),
                    state=_STATE_REVERTED,
                    result=None,
                    observation=self._observation_payload(record.root_binding(), current, None),
                    uncertainty=("reverted_after_restart: the created file was removed before the result was committed",),
                    revert=True,
                    fault_point="journal.recover_reverted",
                )
                return RecoveryEntry(record.operation_id, "revert_committed", "created file is absent again", target.stable_id)
            if matches_post_effect:
                self._journal.update_state(
                    record.operation_id,
                    expect=(_STATE_REVERT_STARTED,),
                    state=_STATE_APPLIED,
                    columns={"error_code": "recovery_revert_not_performed"},
                    fault_point="journal.recover_revert_not_performed",
                )
                return RecoveryEntry(record.operation_id, "revert_not_performed", "target still matches the post-effect identity", target.stable_id)
            return RecoveryEntry(record.operation_id, "uncertain", "revert state cannot be established", target.stable_id)
        if record.state == _STATE_APPLIED_UNCERTAIN:
            if intended:
                return self._classify_applied(record, current, target, "effect_committed")
            return RecoveryEntry(record.operation_id, "uncertain", "applied result could not be verified", target.stable_id)
        return RecoveryEntry(record.operation_id, "uncertain", "operation requires owner review", target.stable_id)

    def _classify_applied(self, record: JournalRecord, current: TargetObservation, target: OperationTarget, detail: str) -> RecoveryEntry:
        established, expected_digest = self._expected_post_effect_metadata(record, record.desired_mode)
        metadata_preserved = established and current.metadata_matches(expected_digest)
        uncertainty = (
            (
                "recovered_after_restart: the effect was confirmed by re-observing the exact target identity",
                "the bound owner/permission/xattr fingerprint was re-observed on the target",
            )
            if metadata_preserved
            else (
                "recovered_after_restart: the effect was confirmed by re-observing the exact target identity",
                (
                    "metadata_unconfirmed: the bound owner/permission/xattr fingerprint could not be "
                    "reconstructed and re-observed; the original metadata is not proven preserved"
                ),
            )
        )
        result = self._build_applied_result(
            record,
            target=target,
            before=_observation_from_facts(record.observation.get("before")) or current,
            after=current,
            mode=record.desired_mode if record.desired_mode is not None else 0o644,
            blob_name=record.blob_name,
            metadata_blob_name=record.metadata_blob_name,
            verified=metadata_preserved,
            metadata_preserved=metadata_preserved,
            uncertainty=uncertainty,
            capability_reason="recovery",
        )
        payload = result.to_public_dict()
        if _safe_json_size(payload) > MAX_JOURNAL_RESULT_BYTES:
            payload = {**payload, "facts": {"result_too_large": True}}
        self._journal.finish(
            record.operation_id,
            expect=(_STATE_EFFECT_STARTED, _STATE_APPLIED_UNCERTAIN),
            state=_STATE_APPLIED,
            result=payload,
            observation=self._observation_payload(
                record.root_binding(),
                _observation_from_facts(record.observation.get("before")),
                current,
            ),
            uncertainty=uncertainty,
            error_code=None,
            fault_point="journal.recover_applied",
        )
        self._emit("recovery.classified", "applied", operation_id=record.operation_id, fields={"code": detail})
        return RecoveryEntry(record.operation_id, "applied_recovered", detail, target.stable_id)


def _observation_from_facts(payload: object) -> TargetObservation | None:
    if type(payload) is not dict or not payload.get("present"):
        return None
    return TargetObservation(
        present=True,
        device=payload.get("device"),
        inode=payload.get("inode"),
        mode=payload.get("mode"),
        size=payload.get("size"),
        sha256=payload.get("sha256"),
        regular=bool(payload.get("regular")),
        uid=payload.get("owner_uid"),
        gid=payload.get("owner_gid"),
        metadata_digest=_digest_fact(payload.get("metadata_digest")),
    )


def _rebuild_receipt(payload: object) -> Receipt | None:
    """Reconstruct one canonical protocol receipt from durable journal JSON."""
    if payload is None:
        return None
    if type(payload) is not dict:
        raise JournalError("invalid_record", "stored receipt must be an object")
    _exact_keys(
        payload,
        frozenset(
            {"capability_id", "operation", "target", "before", "after", "state",
             "uncertainty", "recovery_options"}
        ),
        "stored receipt",
    )
    identity = payload["target"]
    if type(identity) is not dict:
        raise JournalError("invalid_record", "stored receipt target must be an object")
    _exact_keys(
        identity,
        frozenset({"kind", "stable_id", "display_name", "identity_digest"}),
        "stored receipt target",
    )
    target = TargetIdentity(
        kind=_clean_text(identity["kind"], "receipt target kind", maximum=64),
        stable_id=_clean_text(identity["stable_id"], "receipt target stable_id", maximum=256),
        display_name=_clean_text(identity["display_name"], "receipt target display_name", maximum=256),
        identity_digest=_check_digest(identity["identity_digest"], "receipt target identity_digest"),
    )
    state = _clean_text(payload["state"], "receipt state", maximum=16)
    if state not in {"observed", "failed", "uncertain"}:
        raise JournalError("invalid_record", "stored receipt state is invalid")
    for name in ("before", "after"):
        if type(payload[name]) is not dict:
            raise JournalError("invalid_record", f"stored receipt {name} must be an object")
        _validate_json_tree(payload[name])
        if _safe_json_size(payload[name]) > MAX_RECEIPT_FACTS_BYTES:
            raise JournalError("record_too_large", f"stored receipt {name} is too large")
    items: dict[str, tuple[str, ...]] = {}
    for name in ("uncertainty", "recovery_options"):
        values = payload[name]
        if type(values) is not list or len(values) > MAX_RECEIPT_ITEMS:
            raise JournalError("invalid_record", f"stored receipt {name} is invalid")
        items[name] = tuple(
            _clean_text(item, f"receipt {name}", maximum=MAX_RECEIPT_ITEM_CHARS) for item in values
        )
    return Receipt(
        capability_id=_clean_text(payload["capability_id"], "receipt capability_id", maximum=128),
        target=target,
        before=dict(payload["before"]),
        after=dict(payload["after"]),
        state=state,
        uncertainty=items["uncertainty"],
        recovery_options=items["recovery_options"],
    )


# --- public API metadata ----------------------------------------------------
def _inventory(journal_directory: str | None) -> dict[str, object]:
    return {
        "adapter_version": ADAPTER_VERSION,
        "operation_schema_version": OPERATION_SCHEMA_VERSION,
        "journal_schema_version": JOURNAL_SCHEMA_VERSION,
        "supported_operations": [dict(item) for item in _OPERATION_REGISTRY.values()],
        "supported_families": ["file (one reversible regular-file transaction)", "service (read diagnostics)", "resource (read diagnostics)"],
        "unsupported_families": [
            {**item, "operations": list(item["operations"])} for item in _UNSUPPORTED_FAMILIES
        ],
        "reused_canonical_apis": {
            "li.capabilities.broker.CapabilityDecision": "typed capability allow/deny semantics are consumed, not redefined",
            "li.capabilities.broker.CapabilityResult": "allow decisions must carry a result payload",
            "li.os_assistance_protocol.Receipt": "effect and read receipts are returned as the canonical protocol type",
            "li.os_assistance_protocol.TargetIdentity": "exact target identity uses the canonical protocol type",
            "li.capabilities.action_contracts": "files.open read-action semantics are deliberately not reused for write transactions",
        },
        "trust_model": [
            "in-process adapter for the authenticated same-core service only; no socket, shell, IPC or endpoint",
            "authority comes only from injected principal, owner policy and capability guards, rechecked at prepare and effect",
            "requests carry identity claims and targets, never authority",
            "targets resolve through the injected registered-root table; absolute paths are never accepted from a request",
            (
                "every filesystem effect (apply, revert, recovery classification writes) runs under a mandatory "
                "injected effect-authorization lease held from fresh authority revalidation through commit and "
                "durable journal outcome"
            ),
            (
                "protected owner control-plane targets are refused by a mandatory injected authority under the "
                "lease; the denial overrides any capability allow and is a denial list, never an allowlist over "
                "ordinary paths"
            ),
            (
                "an atomic replace publishes a new inode, so the target's numeric owner uid/gid, permission mode "
                "and readable extended attributes (which include any stored POSIX ACL bytes) are fingerprinted "
                "at prepare, revalidated under the lease immediately before the effect, restored and read back "
                "on the private publishing file before the rename, and verified again afterwards; metadata that "
                "cannot be faithfully preserved is refused before any content mutation"
            ),
            (
                "metadata preservation only ever rewrites what the adapter itself observed on that target: no "
                "uid, gid, xattr or ACL value is accepted from a request and no privilege helper is used"
            ),
        ],
        "limits": {
            "envelope_bytes": MAX_ENVELOPE_BYTES,
            "params_bytes": MAX_PARAMS_BYTES,
            "content_bytes": MAX_CONTENT_BYTES,
            "reversible_backup_bytes": MAX_BACKUP_BYTES,
            "relative_path_chars": MAX_PATH_CHARS,
            "root_id_chars": MAX_ROOT_ID_CHARS,
            "journal_records": MAX_JOURNAL_RECORDS,
            "journal_record_bytes": MAX_JOURNAL_RECORD_BYTES,
            "journal_result_bytes": MAX_JOURNAL_RESULT_BYTES,
            "diagnostic_rows": MAX_DIAGNOSTIC_ROWS,
            "diagnostic_page": MAX_DIAGNOSTIC_PAGE,
            "receipt_facts_bytes": MAX_RECEIPT_FACTS_BYTES,
            "xattr_names": MAX_XATTR_NAMES,
            "xattr_name_chars": MAX_XATTR_NAME_CHARS,
            "xattr_value_bytes": MAX_XATTR_VALUE_BYTES,
            "xattrs_total_bytes": MAX_XATTR_TOTAL_BYTES,
            "metadata_blob_bytes": MAX_METADATA_BLOB_BYTES,
        },
        "journal": {
            "directory_provided": journal_directory is not None,
            "directory_mode": oct(_JOURNAL_DIRECTORY_MODE),
            "file_mode": oct(_JOURNAL_FILE_MODE),
            "sqlite_journal_mode": "delete",
            "sqlite_synchronous": "FULL",
            "content_storage": (
                "digests and identities only; two bounded private blobs per reversible replacement: the previous "
                "bytes and the metadata fingerprint those bytes belonged to"
            ),
        },
        "metadata_preservation": {
            "fingerprint": [
                "numeric owner uid", "numeric owner gid", "12-bit permission mode",
                "hard-link count", "readable xattrs bytewise",
            ],
            "restorable": ["uid", "gid", "mode", f"{PRESERVABLE_XATTR_NAMESPACE}* extended attributes"],
            "verified_by": "owner, group, mode and every attribute name/value read back from the publishing inode",
            "posix_acl_handling": (
                "the system.posix_acl_access/system.posix_acl_default bytes are part of the fingerprint, so a "
                "stored non-trivial ACL is never silently dropped; this build has no ACL codec and therefore "
                "refuses the transaction before mutation instead of re-creating it"
            ),
            "refused_before_mutation": [
                "metadata_facility_unsupported",
                "target_metadata_unobservable",
                "metadata_too_large",
                "metadata_unsupported",
                "metadata_unpreservable",
                "metadata_visibility_unprovable",
                "target_metadata_mismatch",
                "metadata_restore_failed",
                "metadata_restore_unverified",
                "revert_metadata_mismatch",
                "backup_metadata_mismatch",
            ],
            "xattr_facility": _XATTR_FACILITY,
            "visibility_attestation": (
                "the capability sets of the worker performing the replace are read from the kernel's own "
                "/proc/self/status (CapEff/CapPrm/CapAmb/CapBnd) and a claimed privileged view is confirmed "
                "by an actual trusted.-namespace write on the target's own filesystem; the capability "
                "bounding set is diagnostic only and never licenses the claim, because it records what a "
                "future exec might gain, not what this inspection can see; argv, the environment, "
                "the uid, a service label and any self-reported profile are never consulted"
            ),
            "credential_note": (
                "trusted.* is only enumerable by a credential the kernel honours with CAP_SYS_ADMIN, so a "
                "worker that cannot prove that view cannot fingerprint or read back a hidden attribute: a "
                "credential whose bounding set dropped CAP_SYS_ADMIN, any worker presenting as root without "
                "the view, and an ordinary unprivileged caller whose effective set holds no CAP_SYS_ADMIN "
                "while its bounding set nominally still does are all refused, regardless of the shape of "
                "the capability bounding set, with metadata_visibility_unprovable before the target is "
                "mutated rather than reported as verified/reversible; only a kernel-honoured privileged "
                "view, or a filesystem the probe proves cannot store the privileged namespace at all, may "
                "proceed; CAP_SYS_ADMIN is deliberately not granted to the service to avoid the refusal"
            ),
        },
        "integration_status": {
            "phase1_phase2_core_client_wiring": "not_wired",
            "live_privileged_effects": "not_tested",
            "root_owned_targets": (
                "synthetic root-credential fixtures only (a root service credential replacing a file owned by an "
                "unprivileged numeric uid/gid, plus unrestoreable-attribute refusal); no live host target"
            ),
            "foreign_uid_refusal": (
                "the preservability rule is unit-tested directly and its end-to-end refusal was exercised only "
                "through the synthetic root-credential fixture; an unprivileged fixture cannot own a foreign file"
            ),
            "metadata_preservation": (
                "tested against synthetic root-credential and unprivileged fixtures only; the live service "
                "credential, its filesystem set and any SELinux/immutable/ACL-bearing production targets are "
                "untested here"
            ),
            "metadata_visibility": (
                "refusal is proven end-to-end through real child processes the kernel confined -- one "
                "bounded to a CAP_DAC_READ_SEARCH-only effective and bounding credential, one presenting "
                "as root without the view, and one running as an ordinary uid with an empty effective set "
                "while its bounding set nominally still holds CAP_SYS_ADMIN -- over a synthetic "
                "trusted.-bearing fixture, with each credential read back from the kernel inside that "
                "child rather than asserted from a label, and with the gate removed from a private "
                "rebuild of the shipped source reproducing the silent attribute loss as the negative "
                "control; no live service target is involved"
            ),
            "effect_authorization_lease": (
                "mandatory injected provider; the production implementation must acquire the Phase 1 same-core "
                "service's shared policy/effect lock; not wired to that lock in this standalone draft"
            ),
            "protected_control_plane_authority": (
                "mandatory injected denial; the production protected-path list is service-owned and is not "
                "embedded in or known by this adapter"
            ),
            "required_gate": "reviewed service integration checkpoint before any production use",
        },
        "claims_not_made": [
            "not universal privileged operation integration",
            "no unsupported family has been implemented or tested",
            "no systemd, package-manager, network or device interaction has been exercised",
            "this standalone adapter does not know the production protected control-plane path list",
            "the injected test lease is not the final Phase 1 policy/effect lock integration",
            (
                "metadata preservation covers only what the calling credential could read and this filesystem "
                "could store; it is not a claim that arbitrary xattr, ACL, SELinux-label or capability-bearing "
                "metadata can be re-created"
            ),
            "no ACL codec exists here, so a stored non-trivial POSIX ACL is refused rather than restored",
            (
                "the visibility attestation refuses every credential the kernel leaves blind, including an "
                "ordinary unprivileged caller whose bounding set nominally still holds CAP_SYS_ADMIN; it "
                "does not claim such a caller can ever detect a trusted.* attribute planted by a "
                "privileged principal on a target it is replacing -- it refuses the replace and the revert "
                "before mutation instead of pretending to see it"
            ),
            (
                "metadata was never tested against a live service target, an immutable file, or a "
                "cross-filesystem rename"
            ),
        ],
    }


def api_inventory() -> dict[str, object]:
    """Enumerate supported and unsupported families honestly, without a journal."""
    return _inventory(None)


__all__ = [
    "ADAPTER_VERSION",
    "DESTRUCTIVE_OPERATIONS",
    "EFFECT_OPERATIONS",
    "FORBIDDEN_FIELDS",
    "JOURNAL_SCHEMA_VERSION",
    "MAX_XATTR_NAMES",
    "MAX_XATTR_NAME_CHARS",
    "MAX_XATTR_TOTAL_BYTES",
    "MAX_XATTR_VALUE_BYTES",
    "OPERATION_SCHEMA_VERSION",
    "OP_FILE_REVERT",
    "OP_FILE_WRITE",
    "OP_RESOURCE_DIAGNOSTICS",
    "OP_SERVICE_DIAGNOSTICS",
    "READ_ONLY_OPERATIONS",
    "SUPPORTED_OPERATIONS",
    "CapabilityAsk",
    "CapabilityGuard",
    "CoreOperationsAdapter",
    "EffectAuthorizationLease",
    "EffectLeaseAsk",
    "EffectLeaseProvider",
    "EventSink",
    "FilePrecondition",
    "JournalError",
    "JournalRecord",
    "MetadataVisibility",
    "OperationAdapterError",
    "OperationDenied",
    "OperationError",
    "OperationEvent",
    "OperationJournal",
    "OperationRequest",
    "OperationResult",
    "OperationTarget",
    "OperationUnavailable",
    "OwnerPolicy",
    "OwnerPolicyGuard",
    "PreparedOperation",
    "PrincipalContext",
    "PrincipalGuard",
    "ProtectedTargetAsk",
    "ProtectedTargetAuthority",
    "RecoveryEntry",
    "RecoveryReport",
    "RegisteredRoot",
    "RequesterPrincipal",
    "ResourceProvider",
    "ResourceSnapshot",
    "RootRegistry",
    "ServiceProvider",
    "ServiceSnapshot",
    "TargetMetadata",
    "TargetObservation",
    "api_inventory",
    "capability_allow",
    "capability_deny",
    "compute_root_binding_digest",
    "decode_envelope",
    "parse_operation_request",
]
