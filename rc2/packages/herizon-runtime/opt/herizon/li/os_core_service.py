"""Root-owned private Unix-socket service for the Herizon native search core.

The wire surface is deliberately tiny: one AF_UNIX socket for retrieval, one
root-only AF_UNIX socket for owner settings, one versioned JSON envelope, a fixed
set of typed actions, and actual kernel peer credentials. There is no TCP
listener, no shell/exec action, no path that escapes owner policy and no egress.
Everything a peer can ask for is described by ``REQUEST_SCHEMA``; anything not
described there is refused before it is interpreted.

Two boundaries are enforced in this file.

**Owner authority is not a peer capability.** ``policy.set``, ``index.pause`` and
``index.resume`` are absent from ``REQUEST_SCHEMA`` and live in
``OWNER_REQUEST_SCHEMA``: they are only valid on the owner endpoint, and only for
a peer that ``os_core_policy.OwnerChannelAuthorizer`` verifies (kernel uid 0, a
live pid whose recorded uid agrees, and a process image that *is* the one fixed
settings helper). An enrolled admin peer (the assistant, a desktop or terminal
entry point, a root-run automation) reaches them nowhere: on the retrieval
socket the action name itself is refused as ``owner_authorization_required``, and
on the owner socket a peer whose identity is not the helper is refused before its
request body is even read. No request field can assert its way in: a key the
schema does not declare is ``unknown_field``, so ``owner_authenticated: true`` is
just an unknown field, and group membership is never read as human intent.

**The authorization lease.** ``CoreAuthorizationGate`` is one lock shared by the
core and any effect executor, plus the policy generation read while that lock is
held. It is the contract this core offers the typed-operations adapter; see the
class docstring for the exact calls. It is a lock and a generation, not a
callback the caller can pass ``lambda: True`` to.

Privileges the unit must grant, and nothing more: ``CAP_DAC_READ_SEARCH`` is what
makes the *full local read* authority real for a root service (an empty
capability set made other-UID private files unreadable), and no capability here
writes, chowns, loads modules, mounts or changes the namespace. The service does
not chown its endpoints and does not need ``CAP_CHOWN`` to: systemd places them,
and ``_check_ipc_environment`` refuses a production layout that drifted.
"""

from __future__ import annotations

import argparse
import base64
import errno
import json
import os
import queue
import selectors
import signal
import socket
import stat
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from li import os_core_policy as policy
from li import os_core_lease as process_lease
from li import system_file_search as search
from li.system_file_search import SystemFileIndex

SERVICE_NAME = "herizon-core"
SERVICE_VERSION = "0.1.0-draft"
PROTOCOL_VERSION = 1

# Matches the adapter's bounded envelope, including JSON escaping of its
# supported 64 KiB file body and all closed typed-request metadata.
MAX_REQUEST_BYTES = 512 * 1024
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_REQUEST_ID_LEN = 64
ACCEPT_BACKLOG = 64
CONNECTION_TIMEOUT_SECONDS = 10.0
POLL_INTERVAL_SECONDS = 0.25
MAX_SEARCH_LIMIT = search.MAX_SEARCH_LIMIT
MAX_READ_BYTES = search.MAX_READ_BYTES

#: **Ownership of the loop.** The accept loop answers nothing itself. A connection
#: belongs to one of two fixed-size lanes: ``control`` carries what an owner and a
#: liveness probe depend on, ``data`` carries retrieval, whose cost is a function of
#: the index's own size. Answering a ``ping`` on the same thread that runs a
#: full-index scan is the defect this split exists to remove, and it is why the
#: counts are fixed rather than derived from load: a design that grows with demand
#: has no bound to test against. Overflow is refused as ``service_busy`` rather than
#: queued without end or answered by a new thread per peer.
CONTROL_LANE = "control"
DATA_LANE = "data"
CONTROL_WORKERS = 3
DATA_WORKERS = 4
CONTROL_QUEUE_SIZE = 32
DATA_QUEUE_SIZE = 8
#: A configuration may lower a lane, never raise it past these.
MAX_LANE_WORKERS = 8
MAX_LANE_QUEUE_SIZE = 256
LANE_JOIN_TIMEOUT_SECONDS = 2.0

#: The actions whose cost is the index's size, and which therefore may not occupy
#: the lane an owner's pause waits in. ``ping``, ``policy.status`` and all three
#: owner actions stay on ``control``; a request that does not parse is refused while
#: validating, which is cheap, so it stays there too.
DATA_LANE_ACTIONS = frozenset(
    {"status", "progress", "search", "read", "index.verify", "index.rescan",
     "operations.roots", "operations.status", "operations.prepare", "operations.apply",
     "operations.revert", "operations.recover"}
)
DURABLE_OPERATION_ACTIONS = frozenset({'operations.apply', 'operations.revert', 'operations.recover'})

ENVELOPE_KEYS = ("version", "request_id", "action", "policy_generation")

STR = "str"
INT = "int"
BOOL = "bool"
ENUM = "enum"
STR_LIST = "str_list"
OP_REQUEST = "operation_request"

#: Every action a retrieval peer may ask for, with its complete argument schema.
#: Owner-authority mutation is not in this table, so it cannot be reached here
#: even by a peer this service authorises as root or admin.
REQUEST_SCHEMA = {
    "operations.roots": {},
    "operations.status": {},
    "operations.recover": {},
    "operations.prepare": {"request": (OP_REQUEST,)},
    "operations.apply": {"request": (OP_REQUEST,), "operation_id": (STR, 128, True),
                         "receipt_token": (STR, 128, True), "confirmation": (BOOL, True)},
    "operations.revert": {"operation_id": (STR, 128, True), "receipt_token": (STR, 128, True),
                          "confirmation": (BOOL, True)},
    "ping": {},
    "status": {"detail": (ENUM, ("brief", "full"))},
    "progress": {},
    "search": {
        "query": (STR, 512, True),
        "mode": (ENUM, ("auto", "name", "text", "path", "glob")),
        "limit": (INT, 1, MAX_SEARCH_LIMIT),
        "offset": (INT, 0, search.MAX_SEARCH_OFFSET),
        "kinds": (STR_LIST, 8, 16),
        "mount_id": (STR, 512),
        "verify": (
            ENUM,
            (
                search.VERIFY_NONE,
                search.VERIFY_IDENTITY,
                search.VERIFY_CONTENT,
                search.VERIFY_HASH,
            ),
        ),
    },
    "read": {
        "path": (STR, 4096, True),
        "offset": (INT, 0, 1 << 62),
        "max_bytes": (INT, 1, MAX_READ_BYTES),
        "entry_id": (INT, 1, 1 << 56),
        "expect_dev": (INT, 0, 1 << 56),
        "expect_ino": (INT, 0, 1 << 56),
        "expect_size": (INT, 0, 1 << 62),
        "expect_mtime_ns": (INT, 0, 1 << 63 - 1),
        "expect_hash": (STR, 64),
    },
    "index.verify": {"limit": (INT, 1, 100000)},
    "index.rescan": {"reason": (STR, 64)},
    "policy.status": {},
}

#: Typed actions that mutate the durable owner authority. They are reachable only
#: on the owner endpoint, and only behind ``OwnerChannelAuthorizer``: a pause, a
#: resumed pause and a scope change are settings a human owner chose, not
#: capabilities the assistant can hold. The field names are the ones the owner
#: Settings surface already sends, so the route aligns with it exactly.
OWNER_REQUEST_SCHEMA = {
    "index.pause": {},
    "index.resume": {},
    "policy.set": {
        "mode": (ENUM, (policy.POLICY_MODE_FULL, policy.POLICY_MODE_RESTRICTED)),
        "roots": (STR_LIST, 64, 4096),
        "exclusions": (STR_LIST, 64, 4096),
        "indexing_paused": (BOOL,),
        "expected_generation": (INT, 1, 1 << 40),
    },
}

PEER_ACTIONS = frozenset(REQUEST_SCHEMA)
OWNER_ONLY_ACTIONS = frozenset(OWNER_REQUEST_SCHEMA)
ALL_ACTIONS = PEER_ACTIONS | OWNER_ONLY_ACTIONS

#: Named so a refusal can say why. None of these has an implementation at all:
#: this code has no exec, write or network primitive to reach, which the AST
#: audit of the product modules checks structurally. It is an application-layer
#: guarantee, not a syscall filter: see the service unit, which deliberately
#: declares no SystemCallFilter because no deny filter can be proven
#: startup-compatible without the root activation gate.
FORBIDDEN_ACTIONS = frozenset(
    {
        "exec",
        "shell",
        "system",
        "subprocess",
        "spawn",
        "run",
        "eval",
        "script",
        "command",
        "bash",
        "sh",
        "-c",
        "write",
        "create",
        "delete",
        "rm",
        "unlink",
        "mkdir",
        "chmod",
        "chown",
        "mv",
        "cp",
        "install",
        "package",
        "apt",
        "service",
        "systemctl",
        "start",
        "stop",
        "enable",
        "disable",
        "account",
        "user",
        "group",
        "passwd",
        "sudo",
        "su",
        "cloud",
        "provider",
        "llm",
        "model",
        "prompt",
        "upload",
        "http",
        "https",
        "tcp",
        "udp",
        "listen",
        "bind",
        "connect",
        "reboot",
        "poweroff",
        "mount",
        "umount",
    }
)


class ProtocolError(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class CoreServiceCleanupError(RuntimeError):
    """Teardown failed on a serve_loop exit that was otherwise clean.

    A cleanup failure is never allowed to mask a startup or serving failure - that
    is what ``_cleanup_resources`` returns problems for instead of raising - but
    with no primary exception it must still surface, composed and labelled, rather
    than exit 0 over sockets that may still be open.
    """

    def __init__(self, problems):
        super().__init__("serve_loop cleanup failed: " + "; ".join(problems))
        self.cleanup_problems = list(problems)


def _check_string(value, max_len, field):
    if not isinstance(value, str):
        raise ProtocolError("invalid_type", f"{field} must be a string")
    if len(value) > max_len:
        raise ProtocolError("field_too_long", f"{field} exceeds {max_len} characters")
    if "\x00" in value or "\n" in value or "\r" in value:
        raise ProtocolError("invalid_characters", f"{field} contains control characters")
    return value


def _check_int(value, lo, hi, field):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError("invalid_type", f"{field} must be an integer")
    if value < lo or value > hi:
        raise ProtocolError("value_out_of_range", f"{field} must be between {lo} and {hi}")
    return value


def validate_request(document, *, owner_channel=False):
    """Strict, bounded parsing. Returns (action, args, request_id, expected_generation).

    ``owner_channel`` is a property of the *connection* the request arrived on,
    never of the request: it selects which action table is legal, so the same
    action name means nothing at all unless the endpoint and the peer identity
    behind it can carry it.
    """
    if not isinstance(document, dict):
        raise ProtocolError("invalid_envelope", "request must be a JSON object")
    for key in ("version", "request_id", "action"):
        if key not in document:
            raise ProtocolError("missing_field", f"{key} is required")
    version = _check_int(document["version"], 0, 1 << 20, "version")
    if version != PROTOCOL_VERSION:
        raise ProtocolError(
            "unsupported_version", f"service speaks protocol {PROTOCOL_VERSION}, got {version}"
        )
    request_id = _check_string(document["request_id"], MAX_REQUEST_ID_LEN, "request_id")
    action = _check_string(document["action"], 64, "action")
    if "policy_generation" in document:
        _check_int(document["policy_generation"], 1, 1 << 40, "policy_generation")
    if action in FORBIDDEN_ACTIONS:
        raise ProtocolError(
            "action_not_allowed",
            f"{action!r} is not a typed operation: this service never accepts shell, arbitrary write, "
            "service, account or network actions",
        )
    if action in OWNER_ONLY_ACTIONS and not owner_channel:
        raise ProtocolError(
            "owner_authorization_required",
            f"{action!r} changes durable owner authority, so it is not an operation of this "
            "endpoint at all: an owner changes it from Settings, where the authorized settings "
            "helper presents its own kernel identity to the owner endpoint",
        )
    schema = OWNER_REQUEST_SCHEMA if owner_channel else REQUEST_SCHEMA
    if action not in schema:
        raise ProtocolError("unknown_action", f"unknown action {action!r}")
    spec = schema[action]
    unknown = sorted(set(document) - set(ENVELOPE_KEYS) - set(spec))
    if unknown:
        raise ProtocolError("unknown_field", f"unknown {action} keys {unknown}")
    args = {}
    for field, rules in spec.items():
        if field not in document:
            if ((rules[0] == STR and len(rules) > 2 and rules[2]) or rules[0] == OP_REQUEST
                    or (rules[0] == BOOL and len(rules) > 1 and rules[1])):
                raise ProtocolError("missing_field", f"{field} is required for {action}")
            continue
        value = document[field]
        kind = rules[0]
        if kind == STR:
            required = bool(rules[2]) if len(rules) > 2 else False
            if value is None and not required:
                continue
            args[field] = _check_string(value, rules[1], field)
        elif kind == INT:
            args[field] = _check_int(value, rules[1], rules[2], field)
        elif kind == BOOL:
            if not isinstance(value, bool):
                raise ProtocolError("invalid_type", f"{field} must be a boolean")
            args[field] = value
        elif kind == ENUM:
            if value not in rules[1]:
                raise ProtocolError("invalid_enum", f"{field} must be one of {list(rules[1])}")
            args[field] = value
        elif kind == STR_LIST:
            if not isinstance(value, list):
                raise ProtocolError("invalid_type", f"{field} must be a list of strings")
            if len(value) > rules[1]:
                raise ProtocolError("field_too_long", f"{field} exceeds {rules[1]} items")
            items = []
            for index, item in enumerate(value):
                if field == "kinds":
                    if item not in search.ALL_KINDS:
                        raise ProtocolError("invalid_enum", f"{field}[{index}] is not a known kind")
                    items.append(item)
                    continue
                items.append(
                    policy.normalize_path(_check_string(item, rules[2], f"{field}[{index}]"))
                )
            args[field] = items
        elif kind == OP_REQUEST:
            from li.os_core_operation_gateway import parse_public_request
            try:
                args[field] = parse_public_request(value)
            except policy.PolicyError as exc:
                raise ProtocolError(exc.code, exc.message) from exc
    return action, args, request_id, document.get("policy_generation")


#: How long an effect or an owner change waits for the core authorization lock
#: before it is refused. Bounded on purpose: a queue that grows without a "no"
#: is how a stalled effect turns into a stalled service.
LEASE_TIMEOUT_SECONDS = 10.0


def lane_for_request(raw):
    """Which lane a request belongs to, decided without interpreting it.

    Only the action name is looked at, on the connected socket's own bytes; a
    request that does not parse is *cheap* by definition, because it is refused
    while validating, so it stays on the control lane. Parsing twice costs
    microseconds. The alternative is letting a peer that asked for a full-index
    scan decide how long an owner's pause waits behind it.
    """
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return CONTROL_LANE
    action = document.get("action") if isinstance(document, dict) else None
    if not isinstance(action, str):
        # Refused by validate_request, so it is cheap by definition, and an
        # unhashable value must not reach the membership test below.
        return CONTROL_LANE
    return DATA_LANE if action in DATA_LANE_ACTIONS else CONTROL_LANE


def _bounded_lane_size(value, default, ceiling):
    """A lane size that a config cannot inflate past the declared bound."""
    try:
        size = default if value is None else int(value)
    except (TypeError, ValueError):
        size = default
    return max(1, min(size, ceiling))


class MutationTicket:
    """What a held owner mutation knows: the generation it is changing from."""

    def __init__(self, generation_before: int, reason: str):
        self.generation_before = generation_before
        self.reason = reason


class EffectLease:
    """The core's answer to "may this effect still happen?".

    A *granted* lease is the held lock itself. It is not a boolean the caller
    supplies and not a callback that can be defaulted to permissive: ``granted``
    is decided by ``CoreAuthorizationGate`` from the generation read after the
    lock was acquired, and ``still_valid()`` re-reads it while that lock is still
    held. That is what makes an authorization check and the effect it authorizes
    one uninterruptible step instead of a race with a policy change.
    """

    def __init__(self, gate, *, generation=None, refusal_code=None, refusal_message=None):
        self._gate = gate
        self.generation = generation
        self.granted = refusal_code is None
        self.refusal_code = refusal_code
        self.refusal_message = refusal_message
        self.released = False
        self.acquired_by = threading.get_ident() if self.granted else None

    def _mark_denied(self, code, message):
        self.granted = False
        self.refusal_code = code
        self.refusal_message = message

    def still_valid(self) -> bool:
        """Re-check the grant without releasing it. False also updates the reason."""
        if not self.granted or self.released:
            return False
        return self._gate._revalidate(self)

    def release(self):
        # A revalidation refusal revokes authority, not ownership of the lock.
        # The acquiring thread must still release both serialization locks.
        if self.acquired_by is not None and not self.released:
            self._gate._release_lease(self)
            self.released = True

    def duplicate_fd(self):
        """Transfer the held open description to the typed effect worker."""
        if not self.still_valid() or self._gate._active is not self:
            raise policy.PolicyError('lease_not_held', 'only the active effect lease may transfer its descriptor')
        return self._gate._process_holder.duplicate_fd()

    def __enter__(self):
        if not self.granted:
            raise policy.PolicyError(
                self.refusal_code or "lease_not_granted",
                self.refusal_message or "the core authorization lease was not granted",
            )
        return self

    def __exit__(self, *exc_info):
        self.release()
        return False

    def to_dict(self) -> dict:
        return {
            "granted": self.granted,
            "generation": self.generation,
            "refusal_code": self.refusal_code,
            "released": self.released,
        }


class CoreAuthorizationGate:
    """One lock, one generation: the authorization boundary the core shares.

    This is the seam this core offers the typed-operations adapter (Phase 3). It
    documents the calls the core already provides; it does not define, borrow or
    reinterpret any operation the adapter performs:

        lease = core.authorization.acquire_lease(
            expected_generation=receipt.policy_generation)
        if not lease.granted:
            return refuse(lease.refusal_code)   # generation moved, owner paused,
                                                # or the lock was busy
        try:
            ... exact target identity recheck, then the effect ...
            if not lease.still_valid():         # same lock, before the commit
                return refuse(lease.refusal_code)
        finally:
            lease.release()                     # in the acquiring thread

    Three properties the Phase 3 acceptance depends on:

    * The generation is read *after* the lock is held, so the last authorization
      check and the write it authorizes cannot have a policy change inserted
      between them. A check, then release, then write is the TOCTOU the Phase 3
      addendum names; holding the lock across both is what closes it.
    * Owner authority changes take the same lock through ``mutation()``, so a
      ``policy.set`` or an owner pause either waits for the effect or starts
      after it; it never lands in the middle.
    * Every owner change raises the generation. An effect that was *prepared*
      against the older grant is therefore refused when it asks for a lease, and
      ``record_invalidation`` counts exactly that revocation. There is no
      always-allow seam to inject, and nothing here consults a caller's opinion
      about whether it is authorized.

    Contention is bounded rather than fatal: after ``timeout`` a lease is refused
    as ``authorization_busy`` and a mutation fails as the same code, so a stalled
    effect cannot hold the accept loop hostage.
    """

    def __init__(self, service, *, timeout=LEASE_TIMEOUT_SECONDS):
        self._service = service
        self._lock = threading.Lock()
        self._held_by = None
        self._holder_kind = None
        self._active = None
        self._process_holder = None
        self._timeout = float(timeout)
        self._last_invalidation = None
        self._stats = {
            "leases_granted": 0,
            "leases_refused": 0,
            "mutations": 0,
            "contended": 0,
            "invalidations": 0,
        }

    @property
    def current_generation(self) -> int:
        return self._service.engine.policy.generation

    def _release_leaser(self, ident):
        if self._held_by != ident:
            return
        self._held_by = None
        self._holder_kind = None
        self._active = None
        try:
            if self._process_holder is not None:
                self._process_holder.close()
                self._process_holder = None
        finally:
            self._lock.release()

    def _acquire_process_holder(self):
        try:
            self._process_holder = process_lease.FileLease(
                self._service.config.policy_path + '.lock', timeout=self._timeout,
                expected_uid=0 if self._service.config.require_root else os.geteuid(),
                create_parent=True,
            ).acquire()
            self._service._reload_authorization_policy()
        except process_lease.LeaseError as exc:
            raise policy.PolicyError(exc.code, exc.message) from exc

    def _discard_failed_acquisition(self, ident):
        # Both the file open and the durable policy read can fail. Neither may
        # strand the thread lock or let a refusal turn into a later effect.
        if self._held_by == ident:
            self._release_leaser(ident)

    def _release_lease(self, lease):
        """Release is bound to the acquiring thread, and misuse is loud.

        Handing a held lease to another thread to finish is refused rather than
        silently leaving the core lock owned by nobody: a lock that leaks keeps
        every later effect out, which is the opposite of a diagnosable fault.
        """
        ident = threading.get_ident()
        if lease.acquired_by != ident:
            raise policy.PolicyError(
                "lease_release_from_other_thread",
                "the core authorization lease belongs to the thread that acquired it: finish "
                "or refuse the effect there",
            )
        if self._active is not lease:
            raise policy.PolicyError("lease_not_held", "this lease is no longer the lock holder")
        self._release_leaser(ident)

    def acquire_lease(self, *, expected_generation=None) -> EffectLease:
        ident = threading.get_ident()
        if self._held_by == ident:
            # Same thread, already inside: refuse rather than nest, because a
            # re-entrant "grant" would let an effect outlive the generation it
            # was checked against.
            self._stats["leases_refused"] += 1
            return EffectLease(
                self,
                refusal_code="lease_reentrancy_denied",
                refusal_message="this thread already holds the core authorization lock",
            )
        if not self._lock.acquire(timeout=self._timeout):
            self._stats["contended"] += 1
            self._stats["leases_refused"] += 1
            return EffectLease(
                self,
                refusal_code="authorization_busy",
                refusal_message=(
                    f"the core authorization lock was held for {self._timeout} seconds: no lease, "
                    "so no effect"
                ),
            )
        self._held_by = ident
        self._holder_kind = "effect"
        try:
            self._acquire_process_holder()
        except policy.PolicyError as exc:
            self._discard_failed_acquisition(ident)
            self._stats['leases_refused'] += 1
            return EffectLease(self, refusal_code=exc.code, refusal_message=exc.message)
        except BaseException:
            self._discard_failed_acquisition(ident)
            raise
        record = self._service.engine.policy
        generation = record.generation
        denial = None
        if expected_generation is not None and expected_generation != generation:
            denial = (
                "policy_generation_changed",
                f"the owner policy is at generation {generation}, not the {expected_generation} "
                "this effect was prepared against",
            )
        elif record.indexing_paused:
            denial = (
                "owner_paused",
                "the owner paused the core, so no new effect is authorized",
            )
        if denial is not None:
            self._release_leaser(ident)
            self._stats["leases_refused"] += 1
            return EffectLease(self, refusal_code=denial[0], refusal_message=denial[1])
        lease = EffectLease(self, generation=generation)
        self._active = lease
        self._stats["leases_granted"] += 1
        return lease

    def lease(self, *, expected_generation=None) -> EffectLease:
        """Same object as ``acquire_lease``, usable as ``with``: denied raises."""
        return self.acquire_lease(expected_generation=expected_generation)

    def _revalidate(self, lease) -> bool:
        record = self._service.engine.policy
        if self._held_by != threading.get_ident() or self._active is not lease:
            lease._mark_denied("lease_not_held", "this lease is no longer the holder of the lock")
            return False
        if self._process_holder is None or not self._process_holder.held():
            lease._mark_denied('lease_not_held', 'process-shared authorization file changed or closed')
            return False
        if record.generation != lease.generation:
            lease._mark_denied(
                "policy_generation_changed",
                f"the generation moved from {lease.generation} to {record.generation}",
            )
            return False
        if record.indexing_paused:
            lease._mark_denied("owner_paused", "the owner paused the core")
            return False
        return True

    @contextmanager
    def mutation(self, *, reason="owner_change"):
        """Serialize one durable owner change against every effect."""
        ident = threading.get_ident()
        if self._held_by == ident:
            raise policy.PolicyError(
                "mutation_reentrancy_denied",
                "this thread already holds the core authorization lock",
            )
        if not self._lock.acquire(timeout=self._timeout):
            self._stats["contended"] += 1
            raise policy.PolicyError(
                "authorization_busy",
                "an effect holds the core authorization lock, so the owner change was not applied; "
                "retry it after the effect completes",
            )
        self._held_by = ident
        self._holder_kind = "mutation"
        try:
            self._acquire_process_holder()
            self._stats["mutations"] += 1
            yield MutationTicket(self._service.engine.policy.generation, reason)
        finally:
            self._release_leaser(ident)

    def record_invalidation(self, reason, generation_before, generation_after):
        """Note that pending work bound to ``generation_before`` is now void."""
        self._stats["invalidations"] += 1
        self._last_invalidation = {
            "reason": reason,
            "generation_before": generation_before,
            "generation_after": generation_after,
            "unix": time.time(),
        }

    def status(self) -> dict:
        report = dict(self._stats)
        report.update(
            {
                "held": self._lock.locked(),
                "holder_kind": self._holder_kind if self._lock.locked() else None,
                "generation": self.current_generation,
                "timeout_seconds": self._timeout,
                "last_invalidation": self._last_invalidation,
                "permissive_default": False,
            }
        )
        return report


class CoreService:
    """Wires policy, index, peer authentication, both sockets and the gate."""

    def __init__(self, config):
        self.config = config
        self.store = policy.OwnerPolicyStore(
            config.policy_path, require_root_owner=config.require_root
        )
        self.owner_policy = self.store.load()
        self._durable_policy_seen = os.path.lexists(config.policy_path)
        self.owner_policy = self._narrow_fixture_policy(self.owner_policy)
        self.engine = policy.PolicyEngine(
            self.owner_policy,
            mount_table_path=config.mount_table_path,
            mountinfo_path=config.mountinfo_path,
        )
        self.index = SystemFileIndex(
            config.db_path,
            self.engine,
            batch_size=config.batch_size,
            throttle_us=config.throttle_us,
        )
        self.authenticator = policy.PeerAuthenticator(admin_group_names=config.admin_group_names)
        self.owner_authorizer = policy.OwnerChannelAuthorizer(
            helper_path=config.owner_helper_path,
            verify_pid=config.require_root,
        )
        self.authorization = CoreAuthorizationGate(self)
        self._stop = threading.Event()
        self._last_request_unix = time.time()
        self._listener = None
        self._owner_listener = None
        self._owns_socket_file = False
        self._owns_owner_socket_file = False
        self._service_endpoint = None
        self._owner_endpoint = None
        #: What this instance actually created at each pathname, inode included.
        #: ``None`` means "not ours to remove", which is why an endpoint inherited
        #: from systemd never gets a record.
        self._service_custody = None
        self._owner_custody = None
        self.owner_channel_error = None
        self.ipc_report = None
        self._activated = False
        self.stats = {
            "requests": 0,
            "refusals": 0,
            "peer_rejections": 0,
            "protocol_errors": 0,
            "owner_refusals": 0,
            "backpressure_refusals": 0,
        }
        self._write_lock = threading.Lock()
        #: The lanes are counted and touched by every worker, so the counters and the
        #: idle timer are held under one lock rather than by whichever thread answered
        #: last. ``_lane_sizes`` is fixed at construction: the bound is the point, and
        #: a report of it should not depend on how busy the service happens to be.
        self._stats_lock = threading.Lock()
        self._lane_sizes = {
            "control_workers": _bounded_lane_size(config.control_workers, CONTROL_WORKERS, MAX_LANE_WORKERS),
            "data_workers": _bounded_lane_size(config.data_workers, DATA_WORKERS, MAX_LANE_WORKERS),
            "control_queue_size": _bounded_lane_size(
                config.control_queue_size, CONTROL_QUEUE_SIZE, MAX_LANE_QUEUE_SIZE
            ),
            "data_queue_size": _bounded_lane_size(config.data_queue_size, DATA_QUEUE_SIZE, MAX_LANE_QUEUE_SIZE),
        }
        self._control_queue = None
        self._data_queue = None
        self._workers = []

    def _narrow_fixture_policy(self, record):
        """Intersection with the private fixture ceiling, never a fallback grant."""
        if not self.config.fixture_roots:
            return record
        caps = self.config.fixture_roots
        if record.mode == policy.POLICY_MODE_RESTRICTED:
            roots = set()
            for root in record.roots:
                for cap in caps:
                    if policy.path_within(root, cap):
                        roots.add(root)
                    elif policy.path_within(cap, root):
                        roots.add(cap)
            if not roots:
                raise policy.PolicyError('fixture_scope_empty', 'persisted scope and private fixture ceiling do not overlap')
            roots = sorted(roots)
        else:
            roots = list(caps)
        return record.with_changes(mode=policy.POLICY_MODE_RESTRICTED, roots=roots)

    def _reload_authorization_policy(self):
        """Refresh durable authority only under the process-shared lock.

        Another core process may have survived/restarted while this instance
        waited. Its durable generation must win over our cached snapshot.
        Fixture narrowing remains a ceiling and never broadens persisted scope.
        """
        if not os.path.lexists(self.config.policy_path):
            if self._durable_policy_seen:
                raise policy.PolicyError('policy_missing_after_initialization', 'previously observed durable owner policy is missing')
            return
        fresh = self.store.load()
        self._durable_policy_seen = True
        current = self.engine.policy
        if fresh.generation < current.generation:
            raise policy.PolicyError('policy_generation_regressed', 'durable owner generation moved backwards')
        fresh = self._narrow_fixture_policy(fresh)
        if fresh.to_dict() != current.to_dict():
            self.engine.policy = fresh
            self.index.adopt_policy(self.engine)

    # -- lane bookkeeping --
    def _record(self, key, amount=1):
        with self._stats_lock:
            self.stats[key] = int(self.stats.get(key, 0)) + amount

    def _touch(self):
        with self._stats_lock:
            self._last_request_unix = time.time()

    def stats_snapshot(self):
        with self._stats_lock:
            return dict(self.stats)

    def lane_report(self):
        """The bounded concurrency actually configured, as an answer can be checked."""
        report = dict(self._lane_sizes)
        report.update(
            {
                "control_lane_actions": sorted(PEER_ACTIONS - DATA_LANE_ACTIONS) + sorted(OWNER_ONLY_ACTIONS),
                "data_lane_actions": sorted(DATA_LANE_ACTIONS),
                "owner_endpoint_lane": CONTROL_LANE,
                "overflow_refusal": "service_busy",
                "worker_threads": len(self._workers),
                "workers_running": sum(1 for thread in self._workers if thread.is_alive()),
                "accept_queue_depth": self._queue_depth(self._control_queue),
                "retrieval_queue_depth": self._queue_depth(self._data_queue),
                "indexer_on_own_thread": True,
                "accept_loop_answers_requests": False,
            }
        )
        return report

    @staticmethod
    def _queue_depth(jobs):
        """A snapshot of how many peers are waiting, approximate by nature.

        ``Queue.qsize`` is a momentary count, so this is a report about a running
        system rather than a measurement that two lanes can be held to; the bound it
        is checked against - the configured depth - is exact.
        """
        if jobs is None:
            return 0
        try:
            return jobs.qsize()
        except NotImplementedError:  # pragma: no cover - not a platform this runs on
            return -1

    @property
    def owner_socket_path(self):
        if self.config.owner_socket_path:
            return self.config.owner_socket_path
        directory = os.path.dirname(self.config.socket_path) or "/"
        return os.path.join(directory, os.path.basename(policy.DEFAULT_OWNER_SOCKET_PATH))

    #: Per endpoint: the listener slot, the ownership claim, the custody record and
    #: the reported pathname. ``close_listener`` and the setup unwind both work off
    #: this table, so the two endpoints are handled by one code path and one cannot
    #: be dropped because the other failed.
    _ENDPOINT_FIELDS = {
        "service": ("_listener", "_owns_socket_file", "_service_custody", "_service_endpoint"),
        "owner": (
            "_owner_listener",
            "_owns_owner_socket_file",
            "_owner_custody",
            "_owner_endpoint",
        ),
    }

    # -- lifecycle --
    def start_indexing(self):
        self.index.start_background(seed_reason="service-start")

    def _raise_index_startup_error(self):
        if self.index.startup_error is not None:
            raise self.index.startup_error

    def open_listener(self):
        """Acquire both endpoints, and unwind whatever a refusal left half-created.

        Nothing here is finished until every step after it has also succeeded, and
        the steps after the bind - endpoint mode, ``listen``, non-blocking, the
        owner socket, the IPC contract check - all fail in production. Each of them
        used to propagate with the inode this instance had just bound still open and
        still present, because the ownership claim was only taken once the whole
        sequence succeeded; a teardown that had nothing to go on then reported an
        empty problem list over a live orphan.

        So an endpoint is claimed at ``bind`` (see :meth:`_bind_endpoint`) and a
        refusal anywhere after that closes it and removes it again before the
        original error goes on. An endpoint inherited from systemd is never claimed:
        the manager created that inode and it belongs to the manager afterwards.
        """
        config = self.config
        inherited = inherited_listen_socket()
        if inherited is not None:
            # systemd placed the endpoint; the service never chowns it, so it
            # never needs CAP_CHOWN. What it does instead is check that the
            # placement actually admits an enrolled client.
            self._listener = inherited
            self._activated = True
            self._owns_socket_file = False
            self._service_custody = None
            self._service_endpoint = _bound_path(inherited) or config.socket_path
        else:
            directory = os.path.dirname(config.socket_path) or "/"
            os.makedirs(directory, mode=policy.RUNTIME_DIR_MODE, exist_ok=True)
            self._apply_endpoint_mode(directory, policy.RUNTIME_DIR_MODE)
            if os.path.lexists(config.socket_path):
                if _socket_is_live(config.socket_path):
                    raise policy.PolicyError(
                        "socket_already_active", f"{config.socket_path} is already served"
                    )
                os.unlink(config.socket_path)
            try:
                listener = self._bind_endpoint("service", config.socket_path)
                self._apply_endpoint_mode(config.socket_path, policy.SOCKET_FILE_MODE)
                listener.listen(ACCEPT_BACKLOG)
                listener.setblocking(False)
            except BaseException as failure:
                self._unwind_failed_setup(failure, ("service",))
                raise
            self._activated = False
        try:
            self._owner_endpoint = self._open_owner_listener()
            self.ipc_report = self._check_ipc_environment()
        except BaseException as failure:
            self._unwind_failed_setup(failure, ("service", "owner"))
            raise
        return self._listener

    def _bind_endpoint(self, kind, path):
        """Create, bind and claim one local endpoint; return the listener.

        The claim is taken between ``bind`` and everything that can still refuse,
        because the fact that makes a pathname removable is *this process created
        it*, and that fact is true the moment ``bind`` returns rather than at the end
        of the setup sequence. A bind that failed created no inode, but it did create
        a descriptor, which is closed here instead of being left for the interpreter.
        """
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(path)
        except BaseException:
            _close_quietly(listener)
            raise
        self._claim_endpoint(kind, listener, path)
        return listener

    def _claim_endpoint(self, kind, listener, path):
        listener_field, owned_field, custody_field, endpoint_field = self._ENDPOINT_FIELDS[kind]
        setattr(self, listener_field, listener)
        setattr(self, endpoint_field, path)
        setattr(self, custody_field, _EndpointCustody(path))
        setattr(self, owned_field, True)

    def _drop_endpoint_claim(self, kind):
        _listener_field, owned_field, custody_field, endpoint_field = self._ENDPOINT_FIELDS[kind]
        setattr(self, owned_field, False)
        setattr(self, custody_field, None)
        setattr(self, endpoint_field, None)

    def _release_endpoint(self, kind):
        """Close one endpoint and remove only the inode this instance created.

        Problems are returned, never raised, so one endpoint's refusal cannot cost
        the other its turn. Removal goes through custody: an absent path is the
        outcome teardown wanted, a path that now names a different inode is someone
        else's file and is preserved and reported, a claim that could not be
        honoured is kept so a later pass can retry - except over a replacement, which
        we have no authority over at all. A claim whose identity was never captured
        has no original to compare against while its path is still present, so it is
        reported unverifiable and kept, never pronounced changed.
        """
        listener_field, owned_field, custody_field, _endpoint_field = self._ENDPOINT_FIELDS[kind]
        problems = []
        listener = getattr(self, listener_field)
        if listener is not None:
            try:
                listener.close()
            except Exception as failure:
                problems.append(
                    "listeners.{0}.close: {1}: {2}".format(kind, type(failure).__name__, failure)
                )
            setattr(self, listener_field, None)
        custody = getattr(self, custody_field)
        if custody is None or not getattr(self, owned_field):
            return problems
        path = custody.path
        try:
            current = _endpoint_identity(path)
        except OSError as failure:
            # Custody cannot be read right now, so it cannot be exercised. The claim
            # stays: this is a deferred removal, not a lost one.
            problems.append(
                "listeners.{0}.custody_unverifiable: {1}: {2}: {3}".format(
                    kind, type(failure).__name__, failure.strerror or failure, path
                )
            )
            return problems
        if current is None:
            self._drop_endpoint_claim(kind)
            return problems
        if custody.identity is None:
            # The post-bind capture is the only original this claim could ever have,
            # and it never came back: the dirent is unknown, not foreign. Comparing it
            # would pronounce a provenance never observed, unlinking it would act on
            # that pronouncement, and dropping the claim would make our own bound
            # socket unremovable by every pass that follows. So the path stays, named
            # as unverified, and the claim stays explicitly unknown for a later retry.
            problems.append(
                "listeners.{0}.custody_unverifiable: identity_uncaptured: the endpoint "
                "this instance bound at {1} was never identified, so what names it now "
                "cannot be verified against it; it is left in place".format(kind, path)
            )
            return problems
        if current != custody.identity:
            # Something else owns this pathname now - a regular file, or another
            # service's endpoint. Deleting it would be deleting their work, so the
            # complaint and the dropped claim are what a report gets.
            problems.append(
                "listeners.{0}.custody_changed: {1} is now inode {2} on device {3} ({4}),"
                " not the endpoint this instance created; it is left in place".format(
                    kind,
                    path,
                    current[1],
                    current[0],
                    "socket" if current[2] else "regular file",
                )
            )
            self._drop_endpoint_claim(kind)
            return problems
        try:
            os.unlink(path)
        except FileNotFoundError:
            self._drop_endpoint_claim(kind)
            return problems
        except Exception as failure:
            problems.append(
                "listeners.{0}.unlink: {1}: {2}".format(kind, type(failure).__name__, failure)
            )
            return problems
        self._drop_endpoint_claim(kind)
        return problems

    def _unwind_failed_setup(self, failure, kinds):
        """Undo a partial acquisition without taking over from the error causing it.

        The setup failure is what the caller has to see, so a cleanup complaint is
        attached to it - as ``cleanup_problems`` and a note, the same shape serve_loop
        uses - rather than raised over it. Anything the unwind could not safely
        remove keeps its claim, so the teardown at the top of the loop gets a second
        chance at it with the same custody rules.
        """
        problems = []
        for kind in kinds:
            custody_field = self._ENDPOINT_FIELDS[kind][2]
            if getattr(self, custody_field) is None:
                continue  # never created here: an inherited endpoint, or a failed bind
            problems.extend(self._release_endpoint(kind))
        if problems:
            earlier = [str(problem) for problem in getattr(failure, "cleanup_problems", [])]
            failure.cleanup_problems = earlier + problems
            failure.add_note("endpoint setup cleanup problems: " + "; ".join(problems))

    def _apply_endpoint_mode(self, path, mode, *, place_group=True):
        """Set the endpoint's own mode, and its group when this process may.

        Under the shipped unit the service holds only the read override, so a
        chown is not available and is not attempted as a requirement: systemd
        places these endpoints (``Group=`` for the runtime directory,
        ``SocketGroup=`` for the socket), and ``_check_ipc_environment`` refuses
        a layout where an enrolled client could not actually reach them.

        ``place_group`` is False for the owner endpoint: its admission rule is
        "root only", so giving it the enrolled group would buy nothing and would
        put an admin-owned label on the one door the assistant must not reach.
        """
        try:
            os.chmod(path, mode)
        except OSError as failure:
            raise policy.PolicyError(
                "endpoint_mode_unsettable",
                f"cannot set mode {oct(mode)} on {path}: {failure.strerror or failure}",
            ) from failure
        if not place_group:
            return False
        if not (self.config.require_root and os.geteuid() == policy.ROOT_UID):
            return False
        if self.config.admin_gid is None:
            return False
        try:
            os.chown(path, policy.ROOT_UID, self.config.admin_gid)
        except OSError:
            return False
        return True

    def _open_owner_listener(self):
        """Bind the root-only owner endpoint; return its path, or None.

        An owner endpoint that cannot be created is a refusal of owner mutation,
        never a fallback onto the retrieval socket: reads keep working, and the
        settings route stays unavailable and says so in ``status``.

        "Cannot be created" covers a refusal *after* the bind too, which is why the
        claim is taken at ``bind`` here as well: a mode, ``listen`` or non-blocking
        failure closes the descriptor and removes the inode this instance made before
        reporting the route unavailable, so the retrieval socket never has to share
        its runtime directory with a half-built owner socket nobody owns. What the
        unwind cannot safely remove keeps its claim, and the reason rides on
        ``owner_channel_error`` rather than becoming a second failure.
        """
        path = self.owner_socket_path
        if os.path.lexists(path):
            if _socket_is_live(path):
                self.owner_channel_error = "owner_socket_already_active"
                return None
            try:
                os.unlink(path)
            except OSError as failure:
                self.owner_channel_error = f"owner_socket_stale:{failure.strerror or failure}"
                return None
        try:
            listener = self._bind_endpoint("owner", path)
            self._apply_endpoint_mode(path, policy.OWNER_SOCKET_FILE_MODE, place_group=False)
            listener.listen(ACCEPT_BACKLOG)
            listener.setblocking(False)
        except (OSError, policy.PolicyError) as failure:
            problems = self._release_endpoint("owner")
            reason = "owner_socket_unavailable:{0}".format(
                getattr(failure, "message", None) or failure
            )
            self.owner_channel_error = (
                reason if not problems
                else "{0}; cleanup: {1}".format(reason, "; ".join(problems))
            )
            return None
        self.owner_channel_error = None
        return path

    def _check_ipc_environment(self):
        """Live endpoint permissions against the contract.

        In production a violation stops the service: an IPC surface an enrolled
        client cannot reach, or an owner surface a nonroot client can, is exactly
        the defect this check exists for, and half-serving it hides the problem.
        A draft run reports the same verdict instead of refusing, because a
        fixture tree is owned by the test user and cannot claim the root layout.
        """
        runtime_directory = os.path.dirname(self._service_endpoint) or "/"
        state_paths = []
        for path in (
            os.path.dirname(self.config.policy_path),
            os.path.dirname(self.config.db_path),
            self.config.policy_path,
        ):
            if path and os.path.lexists(path):
                state_paths.append(path)
        try:
            return policy.validate_ipc_environment(
                runtime_directory=runtime_directory,
                socket_path=self._service_endpoint,
                owner_socket_path=self._owner_endpoint,
                state_paths=state_paths,
                admin_gid=self.config.admin_gid,
                enforce_ownership=self.config.require_root and os.geteuid() == policy.ROOT_UID,
            )
        except policy.PolicyError as refusal:
            report = {
                "contract_satisfied": False,
                "refusal": {"code": refusal.code, "message": refusal.message},
                "runtime_directory": {"path": runtime_directory},
                "service_socket": {"path": self._service_endpoint},
                "owner_socket": {"path": self._owner_endpoint} if self._owner_endpoint else None,
                "state_paths": [{"path": path} for path in state_paths],
                "admin_gid": self.config.admin_gid,
                "ownership_enforced": self.config.require_root,
            }
            if self.config.require_root:
                raise
            return report

    def declared_ipc_contract(self):
        """What the units and this code promise, independent of the live layout.

        ``ipc_endpoints`` below is the check of what is actually on disk; this is
        the contract the root gate has to confirm it against, and the two are
        reported separately on purpose: a promise is not a measurement.
        """
        admin_group = None
        resolved = policy.resolve_admin_groups(self.config.admin_group_names)
        if resolved:
            admin_group = resolved[0]["name"]
        return policy.socket_access_contract(admin_group=admin_group, admin_gid=self.config.admin_gid)

    def owner_channel_status(self):
        return {
            "endpoint": self.owner_socket_path,
            "available": self._owner_listener is not None,
            "unavailable_reason": self.owner_channel_error,
            "socket_mode": oct(policy.OWNER_SOCKET_FILE_MODE),
            "root_peer_only": True,
            "helper_path": self.owner_authorizer.helper_path,
            "actions": sorted(OWNER_ONLY_ACTIONS),
        }

    def close_listener(self):
        """Close and unlink both endpoints; return everything that could not be undone.

        The endpoints are independent attempts. A service socket whose unlink is
        refused must not cost the owner socket its turn, and an owner listener
        whose close raises still gets its path removed. An already-absent path is
        the outcome teardown wanted, not a complaint: this method runs after a
        partial setup *and* after a clean stop, so a path removed by an earlier
        pass has to read as success. Any other failure is returned rather than
        raised, so it can ride along as a note under the exception that mattered
        instead of replacing it.

        Removal is gated on custody, not on the pathname: the only thing this
        instance may delete is the exact inode its own ``bind`` created. A path that
        now names a different device/inode - someone replaced our socket with a
        regular file, or with another endpoint - is preserved and reported as changed
        custody, because unlinking it would destroy the thing that took its place. An
        endpoint inherited from systemd has no custody record at all: it is closed,
        never removed, and stays the manager's.

        A path that is still there, still ours, and still refuses to go keeps its
        ownership claim. Clearing it would be the one way to make the leak permanent,
        because the claim is what lets a later teardown retry the unlink.
        """
        problems = []
        for kind in ("service", "owner"):
            problems.extend(self._release_endpoint(kind))
        return problems

    def stop(self, signum=None, frame=None):
        self._stop.set()

    def serve_forever(self):
        """Privileged entry point: refuse to start unprivileged, then serve.

        ``open_listener`` is where the endpoint contract is checked, so a unit
        whose runtime directory an enrolled client cannot traverse, or whose owner
        endpoint is not root-private, fails here rather than serving a surface
        that quietly contradicts the declared permission model.
        """
        if self.config.require_root and os.geteuid() != policy.ROOT_UID:
            raise policy.PolicyError(
                "privileged_mode_required",
                "refusing to run the root-owned service unprivileged (use --draft-mode for fixtures)",
            )
        self.open_listener()
        return self.serve_loop()

    def serve_loop(self, *, install_signals=True):
        """Accept loop. It accepts and enqueues; two bounded lanes do the rest.

        Initial indexing and seeding run on the index-owned worker, so storage work
        never blocks request acceptance.
        What it could not fix was a request blocking another request: one thread
        answering everything meant an owner's pause waited behind whoever had asked
        for the most expensive thing. The accept loop hands each connection to a lane
        and takes nothing else for itself, so it stays free to accept the next peer.

        The teardown guard opens before the first thing startup acquires. A
        registration refused by ``selector.register``, or a signal install refused
        partway through, used to land outside it: the setup error propagated and
        left both bound endpoints, their fds, an open selector and an overwritten
        handler behind, because cleanup only ever covered what came after setup.
        """
        selector = None
        handlers_before = {}
        try:
            if self._listener is None:
                self.open_listener()
            selector = selectors.DefaultSelector()
            selector.register(self._listener, selectors.EVENT_READ, "peer")
            if self._owner_listener is not None:
                selector.register(self._owner_listener, selectors.EVENT_READ, "owner")
            if install_signals:
                # Recorded only once the install succeeded: a refused install
                # changed nothing, so it must not be "restored" over whatever was
                # there before, and the ones that did land are exactly the ones
                # the teardown below hands back.
                for sig in (signal.SIGTERM, signal.SIGINT):
                    handler_before = signal.getsignal(sig)
                    signal.signal(sig, self.stop)
                    handlers_before[sig] = handler_before
            self._start_workers()
            if not config_no_index(self.config):
                self.start_indexing()
            deadline = time.time() + self.config.max_runtime if self.config.max_runtime else None
            while not self._stop.is_set():
                self._raise_index_startup_error()
                if deadline is not None and time.time() >= deadline:
                    break
                if self.config.idle_exit_seconds:
                    if time.time() - self._last_request_unix >= self.config.idle_exit_seconds:
                        break
                events = selector.select(POLL_INTERVAL_SECONDS)
                for key, _mask in events:
                    try:
                        self._accept_and_handle(key.fileobj, owner_channel=key.data == "owner")
                    except Exception:  # a broken peer must never end the accept loop
                        self._record("refusals")
            self.index.wait_for_startup()
            self._raise_index_startup_error()
        except BaseException as failure:
            # Teardown first, but as a listener, not as a replacement: the pinned
            # bytes raised "cannot join thread before it is started" *inside* the
            # old finally, which buried the cap error and skipped every remaining
            # step. Problems ride along as notes on the exception that mattered.
            problems = self._cleanup_resources(selector, handlers_before)
            if problems:
                # A setup unwind that could not remove its endpoint already reported
                # on this exception (``_unwind_failed_setup``); the teardown report is
                # the union in order, never a rewrite of what setup left undone.
                earlier = [str(problem) for problem in getattr(failure, "cleanup_problems", [])]
                failure.cleanup_problems = earlier + list(problems)
                failure.add_note("serve_loop cleanup problems: " + "; ".join(problems))
            raise
        problems = self._cleanup_resources(selector, handlers_before)
        if problems:
            raise CoreServiceCleanupError(problems)
        return 0

    def _cleanup_resources(self, selector, signal_handlers=None):
        """Best-effort teardown of every owned resource; returns what failed.

        Each step gets its own attempt no matter what the step before it did -
        stop signalled, selector closed if startup got that far, started lanes
        joined and their queues drained, background indexing stopped, both
        endpoints closed and unlinked, the handlers this loop installed handed
        back, index closed - and problems are *returned*, never raised, so no
        cleanup complaint can replace the exception that actually mattered. A step
        may also report several problems of its own without raising, which is what
        ``close_listener`` does because one endpoint can fail while the other is
        fine: those are merged in order and nothing after them is skipped.
        """
        problems = []

        def attempt(label, step, *args):
            try:
                reported = step(*args)
            except Exception as failure:
                problems.append("{0}: {1}: {2}".format(label, type(failure).__name__, failure))
                return
            # Only a reported sequence of problems counts; the return value of a
            # step that succeeded (a bool, the handler it replaced) means nothing.
            if isinstance(reported, (list, tuple)):
                problems.extend(reported)

        attempt("stop.signal", self._stop.set)
        if selector is not None:
            attempt("selector.close", selector.close)
        attempt("index.startup.join", self.index.wait_for_startup)
        attempt("workers.join", self._stop_workers)
        attempt("indexing.stop", lambda: self.index.stop_background(timeout=3.0))
        attempt("listeners.close", self.close_listener)
        # Handed back only at the end: while teardown still holds the endpoints the
        # old disposition could default-kill the process mid-cleanup, whereas
        # ``self.stop`` never did more than set an event that is already set.
        for sig, handler in (signal_handlers or {}).items():
            attempt("signals.restore.{0}".format(signal.Signals(sig).name), signal.signal, sig, handler)
        attempt("index.close", self.index.close)
        return problems

    def _accept_and_handle(self, listener, *, owner_channel=False):
        """Take one connection and give it to a lane. That is all this does.

        Nothing here reads from the peer, counts anything or scans, so the loop that
        accepts an owner's pause is never the loop that was busy answering somebody
        else's search. Both endpoints enter through the control lane: which lane a
        *retrieval* request belongs to cannot be known before its action name has
        been read, and the owner endpoint only ever carries owner actions.
        """
        try:
            connection, _address = listener.accept()
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.ECONNABORTED, errno.EMFILE):
                return
            raise
        connection.settimeout(CONNECTION_TIMEOUT_SECONDS)
        if not self._workers:
            # Only reachable if the accept path is driven without serve_loop having
            # started the lanes. The bound still applies rather than quietly
            # answering on the accept thread.
            self._start_workers()
        try:
            self._control_queue.put_nowait((connection, owner_channel))
        except queue.Full:
            # Control capacity is finite, so the answer is a refusal the peer can
            # read: not silence, and not one more thread.
            self._record("refusals")
            self._record("backpressure_refusals")
            try:
                _send_json(
                    connection,
                    error_response(
                        None,
                        "service_busy",
                        "the control lane is full ({0} waiting peers, no free worker): nothing was "
                        "read from this request and nothing was changed; retry it".format(
                            self._lane_sizes["control_queue_size"]
                        ),
                    ),
                )
            except OSError:
                pass
            finally:
                _close_connection(connection)

    # -- bounded lanes --
    def _start_workers(self):
        """Two fixed-size lanes with two finite queues. Bounded by construction."""
        if self._workers:
            return
        self._control_queue = queue.Queue(maxsize=self._lane_sizes["control_queue_size"])
        self._data_queue = queue.Queue(maxsize=self._lane_sizes["data_queue_size"])
        plan = (
            ("herizon-core-control", self._control_queue, self._control_job, self._lane_sizes["control_workers"]),
            ("herizon-core-data", self._data_queue, self._data_job, self._lane_sizes["data_workers"]),
        )
        for name, jobs, handler, count in plan:
            for index in range(count):
                thread = threading.Thread(
                    target=self._lane_loop, args=(jobs, handler), name=f"{name}-{index}", daemon=True
                )
                # Started before it is owned. The pinned bytes appended first, so a
                # start refused by the thread cap left an unstarted thread in
                # ``_workers``: the shutdown join then raised over the cap error and
                # abandoned the rest of the teardown. Only started threads are ever
                # listed, so ``_stop_workers`` has nothing it cannot join.
                thread.start()
                self._workers.append(thread)

    def _stop_workers(self, timeout=LANE_JOIN_TIMEOUT_SECONDS):
        """Let each lane finish what it holds for a bounded while, then stop.

        One shared deadline, not one per thread: a worker waiting on a peer that has
        gone quiet is abandoned rather than joined forever, so shutdown cannot become
        a wait for whoever connected last.
        """
        deadline = time.monotonic() + timeout
        for thread in self._workers:
            thread.join(max(0.0, deadline - time.monotonic()))
        self._workers = []
        for jobs in (self._control_queue, self._data_queue):
            if jobs is None:
                continue
            while True:
                try:
                    job = jobs.get_nowait()
                except queue.Empty:
                    break
                _close_connection(job[0])
        self._control_queue = None
        self._data_queue = None

    def _lane_loop(self, jobs, handler):
        while not self._stop.is_set():
            try:
                job = jobs.get(timeout=POLL_INTERVAL_SECONDS)
            except queue.Empty:
                continue
            try:
                still_mine = handler(job)
            except Exception:  # a broken peer must never end the lane it used
                self._record("refusals")
                still_mine = True
            if still_mine is not False:
                # The net that catches a lane dying mid-job. A handler answers False
                # only when it passed the connection on, and closing it here would
                # silence the peer the other lane is still working for.
                _close_connection(job[0])

    def _control_job(self, job):
        connection, owner_channel = job
        return self._exchange(connection, owner_channel=owner_channel)

    def _data_job(self, job):
        connection, raw, auth, owner = job
        _send_json(connection, self.handle_bytes(raw, auth, owner=owner))
        return True

    def _exchange(self, connection, *, owner_channel):
        """One connection, one answer; True while this lane still owns it.

        The order of the checks is the shipped one and is load-bearing: the kernel
        peer credential is read, and on the owner endpoint the helper's identity is
        verified, *before* a single byte of the request is read. Answering False is
        the only way ownership leaves this thread, and it happens once, only after
        the data lane's queue has actually taken the job.
        """
        transferred = False
        try:
            try:
                credentials = policy.read_peer_credentials(connection)
            except OSError:
                return True
            auth = self.authenticator.authenticate(credentials)
            owner = None
            if owner_channel:
                # The identity check runs on the kernel credential of the
                # connection, before a single byte of the request is read: a
                # peer that is not the settings helper never gets to ask.
                owner = self.owner_authorizer.authorize(credentials, connection=connection)
            raw = _recv_bounded(connection, MAX_REQUEST_BYTES)
            if raw is None:
                # Over-bound payload: refuse explicitly, do not go quiet.
                self._record("refusals")
                self._touch()
                self._record("requests")
                _send_json(connection, error_response(None, "payload_too_large", "request exceeds bound"))
                return True
            if not raw:
                # A liveness probe that never asked anything: nothing to answer.
                self._record("refusals")
                return True
            self._touch()
            self._record("requests")
            if not auth.allowed:
                self._record("peer_rejections")
            if owner is not None and not owner.verified:
                self._record("owner_refusals")
                _send_json(
                    connection,
                    error_response(
                        None,
                        "owner_channel_denied",
                        f"this peer is not the owner settings helper ({owner.reason}), "
                        "so owner authority is not changed and nothing is read from the request",
                        peer=self._peer_report(auth, owner),
                    ),
                )
                return True
            if not owner_channel and lane_for_request(raw) == DATA_LANE:
                try:
                    self._data_queue.put_nowait((connection, raw, auth, owner))
                except queue.Full:
                    self._record("refusals")
                    self._record("backpressure_refusals")
                    # The retrieval action was already parsed on this connection.
                    # Preserve its bounded correlation ID even when no data worker
                    # can take it; never echo an unchecked oversized value.
                    request_id = None
                    try:
                        request_id = _check_string(json.loads(raw.decode("utf-8")).get("request_id"),
                                                   MAX_REQUEST_ID_LEN, "request_id")
                    except ProtocolError:
                        pass
                    _send_json(
                        connection,
                        error_response(
                            request_id,
                            "service_busy",
                            "the retrieval lane is full ({0} workers, {1} waiting requests): nothing "
                            "was computed for this request, and the owner lane was not made to wait "
                            "behind it; reduce the scope or retry".format(
                                self._lane_sizes["data_workers"], self._lane_sizes["data_queue_size"]
                            ),
                            context=self.context(),
                        ),
                    )
                    return True
                # From here the retrieval lane answers it and closes it, and this
                # worker is free again at once: an owner's pause does not queue
                # behind a scan for a worker.
                transferred = True
                return False
            _send_json(connection, self.handle_bytes(raw, auth, owner=owner))
            return True
        except OSError as dropped:
            # EPIPE/ECONNRESET/ETIMEDOUT are a peer going away, not a fault in
            # the service; the lane must survive all of them.
            self._record("refusals")
            if dropped.errno not in (
                errno.EPIPE, errno.ECONNRESET, errno.ETIMEDOUT, errno.EBADF, errno.ENOTCONN,
            ):
                raise
            return True
        finally:
            if not transferred:
                _close_connection(connection)

    # -- protocol --
    def handle_bytes(self, raw, auth, *, owner=None):
        request_id = None
        try:
            if len(raw) > MAX_REQUEST_BYTES:
                raise ProtocolError("payload_too_large", "request exceeds bound")
            try:
                document = json.loads(raw.decode("utf-8"))
            except UnicodeDecodeError as exc:
                raise ProtocolError("invalid_encoding", f"request is not utf-8: {exc}") from exc
            except ValueError as exc:
                raise ProtocolError("invalid_json", f"request is not valid JSON: {exc}") from exc
            return self.handle_document(document, auth, owner=owner)
        except (
            ProtocolError,
            policy.PolicyError,
            search.IndexError_,
            _ReadRefusal,
        ) as failure:
            self._record("protocol_errors")
            code = getattr(failure, "code", "invalid_request")
            return error_response(request_id, code, getattr(failure, "message", str(failure)))

    def handle_document(self, document, auth, *, owner=None, request_id_hint=None):
        request_id = None
        if isinstance(document, dict) and isinstance(document.get("request_id"), str):
            request_id = document["request_id"]
        try:
            owner_channel = owner is not None and owner.verified
            action, args, request_id, expected_generation = validate_request(
                document, owner_channel=owner_channel
            )
            policy.enforce_local_only(document)
            if not auth.allowed:
                self._record("peer_rejections")
                return error_response(
                    request_id,
                    "peer_not_authorized",
                    f"kernel peer credentials are not permitted ({auth.reason})",
                    peer=self._peer_report(auth, owner),
                )
            current_generation = self.engine.policy.generation
            if expected_generation is not None and expected_generation != current_generation:
                return error_response(
                    request_id,
                    "policy_generation_conflict",
                    "the owner policy changed; retry against the current generation",
                    context=self.context(),
                )
            data = self._dispatch(action, args, auth, owner)
            if (
                self.engine.policy.generation != current_generation
                and action not in GENERATION_CHANGING_ACTIONS
                and action not in DURABLE_OPERATION_ACTIONS
            ):
                # The authority changed while the request was in flight: nothing
                # computed under the old grant is served.
                return error_response(
                    request_id,
                    "policy_generation_changed",
                    "owner policy changed during the request; nothing from the previous grant is served",
                    context=self.context(),
                )
            response = {
                "version": PROTOCOL_VERSION,
                "type": "response",
                "request_id": request_id,
                "action": action,
                "ok": True,
                "data": data,
                "context": self.context(),
                "peer": self._peer_report(auth, owner),
            }
            encoded = json.dumps(response, sort_keys=True)
            if len(encoded.encode("utf-8")) > MAX_RESPONSE_BYTES:
                return error_response(
                    request_id,
                    "response_too_large",
                    "reduce limit or max_bytes: the typed answer exceeds the response bound",
                    context=self.context(),
                )
            return response
        except (
            ProtocolError,
            policy.PolicyError,
            search.IndexError_,
            _ReadRefusal,
        ) as failure:
            self._record("protocol_errors")
            if getattr(failure, "code", None) == "owner_authorization_required":
                self._record("owner_refusals")
            return error_response(
                request_id,
                getattr(failure, "code", "invalid_request"),
                getattr(failure, "message", str(failure)),
            )

    def _peer_report(self, auth, owner=None):
        """Who the kernel says the peer is, plus how (or whether) the owner
        channel was satisfied. Both are reports of a decision already made from
        credentials; neither is something a caller can supply."""
        report = auth.to_dict()
        if owner is not None:
            report.update(owner.to_dict())
        return report

    def _dispatch(self, action, args, auth, owner=None):
        if action.startswith('operations.'):
            from li.os_core_operation_gateway import dispatch
            return dispatch(self, action.removeprefix('operations.'), args, auth)
        if action in OWNER_ONLY_ACTIONS:
            return self._dispatch_owner_control(action, args, owner)
        if action == "ping":
            return {
                "service": SERVICE_NAME,
                "version": SERVICE_VERSION,
                "protocol": PROTOCOL_VERSION,
                "actions": sorted(PEER_ACTIONS),
                "owner_only_actions": sorted(OWNER_ONLY_ACTIONS),
                "owner_only_endpoint": self.owner_socket_path,
            }
        if action == "status":
            # Full-table measurements belong to the existing background sampler.
            # Both brief and full status stay responsive on a cold or busy HDD;
            # unmeasured or superseded numbers are explicitly unknown or stale.
            status = self.index.status_snapshot() if args.get("detail") == "full" else None
            payload = {
                "service": SERVICE_NAME,
                "version": SERVICE_VERSION,
                "protocol": PROTOCOL_VERSION,
                "policy": self.engine.status(),
                "authorization": policy.summarize_authorization(self.config.admin_group_names),
                "mounts": self.engine.mounts.status(),
                "progress": status["progress"] if status is not None else self.index.progress_snapshot(),
                "stats": self.stats_snapshot(),
                "bounds": bounds(),
                "lanes": self.lane_report(),
                "progress_measurement": self.index.progress_measurement_report(),
                "privileged_mode": self.config.require_root,
                "draft_scope_override": bool(self.config.fixture_roots),
                "socket_activation": self._activated,
                "ipc_family": "AF_UNIX",
                "network_listener": False,
                "cloud_disclosure": policy.CLOUD_DISCLOSURE_ALLOWED,
                "peer_actions": sorted(PEER_ACTIONS),
                "owner_only_actions": sorted(OWNER_ONLY_ACTIONS),
                "owner_channel": self.owner_channel_status(),
                "ipc_contract": self.declared_ipc_contract(),
                "ipc_endpoints": self.ipc_report or {"checked": False},
                "authorization_gate": self.authorization.status(),
            }
            if args.get("detail") == "full":
                payload["index"] = status
            return payload
        if action == "progress":
            return self.index.progress()
        if action == "search":
            return self.index.search(
                args["query"],
                mode=args.get("mode", "auto"),
                limit=args.get("limit", search.DEFAULT_SEARCH_LIMIT),
                offset=args.get("offset", 0),
                kinds=args.get("kinds"),
                mount_id=args.get("mount_id"),
                verify=args.get("verify", search.VERIFY_DEFAULT),
            )
        if action == "read":
            result = self.index.read(
                args["path"],
                offset=args.get("offset", 0),
                max_bytes=args.get("max_bytes", search.DEFAULT_READ_BYTES),
                entry_id=args.get("entry_id"),
                expect_dev=args.get("expect_dev"),
                expect_ino=args.get("expect_ino"),
                expect_size=args.get("expect_size"),
                expect_mtime_ns=args.get("expect_mtime_ns"),
                expect_hash=args.get("expect_hash"),
            )
            if not result.get("ok"):
                raise _ReadRefusal(result.get("code", "read_failed"), result.get("path", ""))
            payload = dict(result)
            payload["data_base64"] = base64.b64encode(payload.pop("data")).decode("ascii")
            payload["data_encoding"] = "base64"
            return payload
        if action == "index.rescan":
            return self.index.rescan(reason=args.get("reason", "requested"))
        if action == "index.verify":
            return self.index.verify_sweep(limit=args.get("limit", 5000))
        if action == "policy.status":
            # The owner's view of their own settings, and of their own lever: it
            # answers from the bounded progress snapshot rather than starting a
            # full-index count, because an owner looking at what they already chose
            # must not have to wait for the scanner. The snapshot says plainly
            # whether its numbers are measured, aged or not available at all.
            return {
                "policy": self.engine.status(),
                "mounts": self.engine.mounts.status(),
                "progress": self.index.progress_snapshot(),
                "progress_measurement": self.index.progress_measurement_report(),
                "owner_channel": self.owner_channel_status(),
            }
        raise ProtocolError("unknown_action", f"no handler for {action!r}")

    # -- owner settings channel --
    def _dispatch_owner_control(self, action, args, owner):
        """The three actions that change durable authority. Owner channel only.

        Checked again here, not merely at the socket: a peer grant, a group
        membership or a field inside the body is not what opens this door.
        """
        if owner is None or not owner.verified:
            raise ProtocolError(
                "owner_authorization_required",
                f"{action!r} is an owner setting; it is refused for every retrieval peer and "
                "accepted only from the authenticated settings helper on the owner endpoint",
            )
        if action == "index.pause":
            return self._apply_owner_pause(True, owner)
        if action == "index.resume":
            return self._apply_owner_pause(False, owner)
        if action == "policy.set":
            return self._apply_policy_update(args, owner)
        raise ProtocolError("unknown_action", f"no owner handler for {action!r}")

    def _apply_owner_pause(self, paused, owner):
        """Pause or resume indexing as an owner decision, serialized against effects.

        The generation moves whether the owner pauses or resumes, so work that
        was prepared against the other state is invalidated rather than quietly
        honoured, and the change happens while the core authorization lock is
        held so it cannot land in the middle of an effect.
        """
        with self.authorization.mutation() as ticket:
            before = ticket.generation_before
            self.engine.policy = self.engine.policy.with_changes(
                generation=before + 1,
                indexing_paused=paused,
                updated_by_uid=owner.uid,
            )
            self.store.save(self.engine.policy)
            self._durable_policy_seen = True
            invalidated = self.index.adopt_policy(self.engine)
            if paused:
                self.index.pause()
            else:
                self.index.resume()
            self.authorization.record_invalidation(
                "owner_pause" if paused else "owner_resume", before, self.engine.policy.generation
            )
        return {
            "indexing_paused": paused,
            "policy": self.engine.status(),
            "invalidated": invalidated,
        }

    def _apply_policy_update(self, args, owner):
        with self.authorization.mutation() as ticket:
            # Sampled where ticket.generation_before is sampled: after the lock
            # is held. Before it, two callers can compare against one stale
            # generation and the later commit rewrites the earlier fields.
            current = self.engine.policy
            expected = args.get("expected_generation")
            if expected is not None and expected != current.generation:
                raise policy.PolicyError(
                    "policy_generation_conflict",
                    "another change won the race; reload policy.status and retry",
                )
            mode = args.get("mode", current.mode)
            roots = list(args.get("roots", current.roots))
            if mode == policy.POLICY_MODE_FULL:
                # Full authority is the absence of a restriction list, not a
                # root list that happens to say everything.
                roots = []
            # with_changes() carries forward everything the request does not name,
            # which is the point: owner_uid, admin_groups and the schema version
            # used to be dropped here because the record was rebuilt from the
            # request alone. updated_by_uid records the verified owner-channel
            # peer, not the caller's assertion about itself.
            updated = current.with_changes(
                generation=ticket.generation_before + 1,
                mode=mode,
                roots=roots,
                exclusions=list(args.get("exclusions", current.exclusions)),
                indexing_paused=args.get("indexing_paused", current.indexing_paused),
                updated_by_uid=owner.uid,
            )
            runtime_updated = self._narrow_fixture_policy(updated)
            self.store.save(updated)
            self._durable_policy_seen = True
            self.engine.policy = runtime_updated
            invalidated = self.index.adopt_policy(self.engine)
            self.authorization.record_invalidation(
                "owner_policy_change", ticket.generation_before, updated.generation
            )
        return {"policy": self.engine.status(), "invalidated": invalidated}

    def context(self):
        """The facts every answer carries. Cheap by construction: no measurement.

        This block goes out on *every* response, including ``ping``, so one call to
        ``index.progress()`` here turned a liveness probe into six full-table counts
        over the whole index. It uses the bounded snapshot instead and keeps the
        fields that say how far its numbers can be trusted - ``freshness``,
        ``counts_available``, ``measured_unix``, ``age_seconds`` - because an answer
        that cannot see the counts yet has to say that, rather than report a zero or
        claim the work is finished.
        """
        return {
            "policy_generation": self.engine.policy.generation,
            "policy_mode": self.engine.policy.mode,
            "indexing_paused": self.engine.policy.indexing_paused,
            "authorization": self.authorization.status(),
            "progress": {
                key: value
                for key, value in self.index.progress_snapshot().items()
                if key
                in (
                    "state",
                    "processed",
                    "remaining",
                    "total",
                    "complete",
                    "partial",
                    "batch_size",
                    "max_files",
                    "indexing_paused",
                    "freshness",
                    "counts_available",
                    "measured_unix",
                    "age_seconds",
                    "dirty_since_measurement",
                    "unknown_reason",
                )
            },
        }


#: Actions that legitimately move the policy generation forward. The in-flight
#: guard exists so a retrieval answer computed under a revoked grant is never
#: served; a control action *is* the grant change, so it is exempt. All three are
#: owner-channel actions only, so a peer can neither move the generation nor skip
#: the guard.
GENERATION_CHANGING_ACTIONS = OWNER_ONLY_ACTIONS


class _ReadRefusal(Exception):
    def __init__(self, code, path):
        super().__init__(f"{code}: {path}")
        self.code = code
        self.message = f"current read refused for {path}"


def bounds():
    return {
        "max_request_bytes": MAX_REQUEST_BYTES,
        "max_response_bytes": MAX_RESPONSE_BYTES,
        "max_search_limit": MAX_SEARCH_LIMIT,
        "max_read_bytes": MAX_READ_BYTES,
        "max_indexed_text_bytes": search.MAX_TEXT_BYTES,
        "max_hash_bytes": search.MAX_HASH_BYTES,
        "max_search_verify_bytes": search.MAX_VERIFY_BYTES,
        "default_search_verification": search.VERIFY_DEFAULT,
        "protocol_version": PROTOCOL_VERSION,
        "actions": sorted(PEER_ACTIONS),
        "owner_only_actions": sorted(OWNER_ONLY_ACTIONS),
        "authorization_lease_timeout_seconds": LEASE_TIMEOUT_SECONDS,
        "total_file_ceiling": search.MAX_FILES,
        "per_batch_only": True,
        # The concurrency and measurement bounds, stated as shipped defaults: what
        # a lane may hold, and how old a progress number may be before an answer
        # calls it stale.
        "request_lanes": {
            "control_workers": CONTROL_WORKERS,
            "data_workers": DATA_WORKERS,
            "control_queue_size": CONTROL_QUEUE_SIZE,
            "data_queue_size": DATA_QUEUE_SIZE,
            "worker_ceiling": MAX_LANE_WORKERS,
            "queue_ceiling": MAX_LANE_QUEUE_SIZE,
            "data_lane_actions": sorted(DATA_LANE_ACTIONS),
            "overflow_refusal": "service_busy",
            "connection_timeout_seconds": CONNECTION_TIMEOUT_SECONDS,
        },
        "progress_measurement": {
            "control_answers_measure_index": False,
            "cache_ttl_seconds": search.PROGRESS_CACHE_TTL_SECONDS,
            "refresh_min_interval_seconds": search.PROGRESS_REFRESH_MIN_INTERVAL_SECONDS,
            "refresher_threads": 1,
            "unmeasured_reports_unknown": True,
        },
        "ipc": policy.socket_access_contract(),
    }


def error_response(request_id, code, message, *, context=None, peer=None):
    response = {
        "version": PROTOCOL_VERSION,
        "type": "response",
        "request_id": request_id,
        "ok": False,
        "error": {"code": code, "message": message},
    }
    if context is not None:
        response["context"] = context
    if peer is not None:
        response["peer"] = peer
    return response


def config_no_index(config):
    return bool(getattr(config, "no_index", False))


def _recv_bounded(connection, maximum):
    """Read one newline-delimited request, refusing an unbounded stream."""
    chunks = []
    total = 0
    while True:
        block = connection.recv(8192)
        if not block:
            break
        if b"\n" in block:
            head, _, _rest = block.partition(b"\n")
            chunks.append(head)
            total += len(head)
            break
        chunks.append(block)
        total += len(block)
        if total > maximum:
            return None
    payload = b"".join(chunks)
    if len(payload) > maximum:
        return None
    return payload


def _send_json(connection, response):
    payload = json.dumps(response, sort_keys=True, default=str).encode("utf-8")
    if len(payload) > MAX_RESPONSE_BYTES:
        payload = json.dumps(
            error_response(response.get("request_id"), "response_too_large", "answer too large"),
            sort_keys=True,
        ).encode("utf-8")
    connection.sendall(payload + b"\n")


def _close_connection(connection):
    """Close a peer connection whoever currently owns it. Idempotent by design: a
    lane's safety net may reach a socket its handler already closed."""
    try:
        connection.close()
    except OSError:
        pass


def _socket_is_live(path):
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(1.0)
    try:
        probe.connect(path)
        return True
    except OSError:
        return False
    finally:
        try:
            probe.close()
        except OSError:
            pass


def _bound_path(listener):
    """The filesystem path a listening socket is actually bound to.

    Under socket activation this is the path systemd created and therefore the
    path whose ownership and mode the endpoint contract has to be checked
    against; the configured path is only what the service would have bound.
    """
    try:
        name = listener.getsockname()
    except OSError:
        return None
    return name if isinstance(name, str) and name else None


def _endpoint_identity(path):
    """Who ``path`` names right now: ``(device, inode, is_socket)``, or ``None``.

    ``lstat`` and never ``stat``: the caller's next move with this answer is to
    delete the thing it describes, so a swapped-in symlink must not be followed to
    whatever it points at. ``None`` means nothing is there, which is a cleaned path
    rather than a mystery. Any other ``OSError`` propagates - an unreadable parent
    directory is *unknown* custody, and the code that has to decide says so instead
    of guessing by deleting.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    return (info.st_dev, info.st_ino, stat.S_ISSOCK(info.st_mode))


class _EndpointCustody:
    """The endpoint this instance created, as of the instant it came into being.

    A teardown may only remove a pathname it can point at. "The socket is where the
    config says it would be" is not a claim of ownership: a stale leftover, an
    inherited systemd endpoint and a file someone installed over a refused unlink
    all satisfy it, and unlinking the last of those destroys their work. So the
    claim carries the device and inode ``bind`` produced and whether that inode was
    a socket, and every removal re-reads the dirent and compares.

    ``identity`` is ``None`` when it could not be read at creation time: the
    descriptor is still ours to close, the pathname is not ours to remove.
    """

    __slots__ = ("path", "identity")

    def __init__(self, path):
        self.path = path
        try:
            self.identity = _endpoint_identity(path)
        except OSError:
            self.identity = None


def _close_quietly(listener):
    """Drop a descriptor we acquired and are about to abandon; never mask a cause."""
    try:
        listener.close()
    except OSError:
        pass


def inherited_listen_socket():
    """systemd socket activation: one AF_UNIX listener from the start descriptor up.

    systemd always passes descriptors starting at 3 and that is the default here.
    ``LISTEN_FDS_STARTFD`` only exists so a fixture test can hand over a listener
    without first commandeering descriptor 3 from its own process; a real unit
    never sets it.
    """
    try:
        listen_pid = int(os.environ.get("LISTEN_PID", "0"))
        listen_fds = int(os.environ.get("LISTEN_FDS", "0"))
        start_fd = int(os.environ.get("LISTEN_FDS_STARTFD", "3"))
    except ValueError:
        return None
    if listen_fds <= 0 or (listen_pid and listen_pid != os.getpid()):
        return None
    fd = start_fd
    for _ in range(listen_fds):
        try:
            inherited = socket.socket(fileno=fd)
        except OSError:
            fd += 1
            continue
        if inherited.family == socket.AF_UNIX and inherited.type == socket.SOCK_STREAM:
            inherited.setblocking(False)
            return inherited
        inherited.close()
        fd += 1
    return None


@dataclass
class CoreConfig:
    socket_path: str = policy.DEFAULT_SOCKET_PATH
    #: The owner endpoint. Empty means "next to the retrieval socket, named as the
    #: contract names it", so a fixture that relocates one relocates both.
    owner_socket_path: str | None = None
    #: Fixed identity of the settings helper. A constant, not a CLI flag: the
    #: owner boundary is worthless if the process may be told which peer to trust.
    owner_helper_path: str = policy.SETTINGS_HELPER_PATH
    db_path: str = policy.DEFAULT_DB_PATH
    policy_path: str = policy.DEFAULT_POLICY_PATH
    mount_table_path: str | None = None
    mountinfo_path: str | None = None
    admin_group_names: tuple = policy.ADMIN_GROUP_NAMES
    admin_gid: int | None = None
    batch_size: int = search.DEFAULT_BATCH_SIZE
    throttle_us: int = 0
    max_runtime: float | None = None
    idle_exit_seconds: float | None = None
    require_root: bool = True
    fixture_roots: list = field(default_factory=list)
    no_index: bool = False
    print_policy: bool = False
    #: Lane sizes. Deliberately *not* command-line flags: they exist so a test can
    #: prove a lane is bounded by filling it with fewer workers than a config can
    #: ever claim, and there is no CLI that can raise one past MAX_LANE_WORKERS.
    control_workers: int | None = None
    data_workers: int | None = None
    control_queue_size: int | None = None
    data_queue_size: int | None = None


def build_parser():
    parser = argparse.ArgumentParser(prog=SERVICE_NAME, description="Herizon native search core")
    parser.add_argument("--socket-path", default=policy.DEFAULT_SOCKET_PATH)
    parser.add_argument("--db-path", default=policy.DEFAULT_DB_PATH)
    parser.add_argument("--policy-path", default=policy.DEFAULT_POLICY_PATH)
    parser.add_argument(
        "--mount-table",
        default=None,
        help="mount table to trust (default: the host's /proc/self/mounts)",
    )
    parser.add_argument("--mountinfo-table", default=None)
    parser.add_argument("--admin-group", action="append", dest="admin_groups", default=None)
    parser.add_argument("--batch-size", type=int, default=search.DEFAULT_BATCH_SIZE)
    parser.add_argument("--throttle-us", type=int, default=0)
    parser.add_argument("--max-runtime", type=float, default=None)
    parser.add_argument("--idle-exit", type=float, default=None)
    parser.add_argument(
        "--production",
        action="store_true",
        help="root-owned service: refuse to start unless this process is root",
    )
    parser.add_argument(
        "--draft-mode",
        action="store_true",
        help="fixture/draft run: no privilege requirement, explicit scope roots only",
    )
    parser.add_argument(
        "--scope-root",
        action="append",
        dest="scope_roots",
        default=[],
        help="draft/test only: restrict this run to the given roots instead of full authority",
    )
    parser.add_argument("--no-index", action="store_true", help="serve requests without scanning")
    parser.add_argument("--print-policy", action="store_true", help="print loaded policy and exit")
    return parser


def parse_args(argv=None) -> CoreConfig:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    if arguments.production and arguments.draft_mode:
        parser.error("--production and --draft-mode are mutually exclusive")
    if arguments.draft_mode and not arguments.scope_roots:
        parser.error("--draft-mode needs at least one --scope-root; refusing to scan the host")
    admin_names = tuple(arguments.admin_groups or policy.ADMIN_GROUP_NAMES)
    admin_gid = None
    resolved = policy.resolve_admin_groups(admin_names)
    if resolved:
        admin_gid = resolved[0]["gid"]
    return CoreConfig(
        socket_path=arguments.socket_path,
        db_path=arguments.db_path,
        policy_path=arguments.policy_path,
        mount_table_path=arguments.mount_table,
        mountinfo_path=arguments.mountinfo_table,
        admin_group_names=admin_names,
        admin_gid=admin_gid,
        batch_size=max(1, arguments.batch_size),
        throttle_us=max(0, arguments.throttle_us),
        max_runtime=arguments.max_runtime,
        idle_exit_seconds=arguments.idle_exit,
        # Fail closed: only an explicit draft run may start without root.
        require_root=not arguments.draft_mode,
        fixture_roots=list(arguments.scope_roots),
        no_index=bool(arguments.no_index),
        print_policy=bool(arguments.print_policy),
    )


def main(argv=None):
    config = parse_args(argv)
    service = CoreService(config)
    if config.print_policy:
        sys.stdout.write(json.dumps(service.engine.status(), indent=2, sort_keys=True) + "\n")
        return 0
    try:
        return service.serve_forever()
    except (policy.PolicyError, search.IndexError_) as failure:
        sys.stderr.write(f"{SERVICE_NAME}: {failure}\n")
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())


__all__ = [
    "ACCEPT_BACKLOG",
    "ALL_ACTIONS",
    "CONTROL_LANE",
    "CONTROL_QUEUE_SIZE",
    "CONTROL_WORKERS",
    "CoreAuthorizationGate",
    "CoreConfig",
    "CoreService",
    "CoreServiceCleanupError",
    "DATA_LANE",
    "DATA_LANE_ACTIONS",
    "DATA_QUEUE_SIZE",
    "DATA_WORKERS",
    "EffectLease",
    "FORBIDDEN_ACTIONS",
    "GENERATION_CHANGING_ACTIONS",
    "LEASE_TIMEOUT_SECONDS",
    "MAX_LANE_QUEUE_SIZE",
    "MAX_LANE_WORKERS",
    "MAX_REQUEST_BYTES",
    "MAX_RESPONSE_BYTES",
    "MutationTicket",
    "OWNER_ONLY_ACTIONS",
    "OWNER_REQUEST_SCHEMA",
    "PEER_ACTIONS",
    "PROTOCOL_VERSION",
    "ProtocolError",
    "REQUEST_SCHEMA",
    "SERVICE_NAME",
    "SERVICE_VERSION",
    "bounds",
    "build_parser",
    "error_response",
    "inherited_listen_socket",
    "lane_for_request",
    "main",
    "parse_args",
    "validate_request",
]
