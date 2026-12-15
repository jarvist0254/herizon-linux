"""The estate GPU rule as data — ARCHITECTURE §7/§13 non-negotiable #9 (HZ-065).

One GPU, one owner, at a time.  A claim belonging to another identity is never
deleted and never overwritten by this module; an expired or released lease may be
re-claimed only with the monotonic epoch advanced.  Every refusal names its class:
``authority`` refusals terminate (§13: the caller has no standing and retrying is
not a plan), ``capacity`` refusals may fall through to a cheaper lane and carry
``TERMINAL_REASON=RESOURCE_CONTENTION`` for the request that was refused.

Writes are confined to an explicitly supplied ``root``; a caller that wants the
real estate ledger passes its own path.  Tests pass ``tmp_path``.  This module
never imports ``pyre``; the epoch/heartbeat shape follows the documented PyRe
controller lease (``pyre.controller`` LEASED states, ``pyre.cancellation``
"the lease is released only after final state is known").
"""
from __future__ import annotations

import json
import os
import re
import hashlib
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.values import canonical_digest, canonical_json, parse_iso8601_utc
from li.resources.admission import (
    FAILURE_CLASS_AUTHORITY,
    FAILURE_CLASS_CAPACITY,
    TERMINAL_REASON_RESOURCE_CONTENTION,
    require_disposable_root,
)

#: The estate rule, as machine data.  ``test_gpu_estate_rule_is_stated_as_data``
#: asserts this table against observed behavior so the table cannot drift.
GPU_ESTATE_RULE: dict[str, str] = {
    "single_owner": (
        "one owner holds one accelerator at a time; a second claim receives "
        "failure_class=capacity and TERMINAL_REASON=" + TERMINAL_REASON_RESOURCE_CONTENTION
    ),
    "foreign_claim_immutable": (
        "a record whose owner is not the caller is never deleted and never "
        "overwritten; the refusal leaves the file byte-identical"
    ),
    "monotonic_epoch": (
        "the epoch is monotonic per device; an expired or released lease may be "
        "re-claimed only with the epoch advanced"
    ),
    "heartbeat_cannot_resurrect": (
        "an expired lease cannot be extended by heartbeat; only a claim with an "
        "advanced epoch may take it again"
    ),
    "authority_terminates": (
        "failure_class=authority refusals are terminal for the requesting "
        "identity and never carry TERMINAL_REASON=" + TERMINAL_REASON_RESOURCE_CONTENTION
    ),
    "capacity_falls_through": (
        "failure_class=capacity refusals may fall through to a CPU or text-only "
        "placement without an operator decision"
    ),
}

LEASE_SCHEMA = "hz065.gpu_lease/v1"
LEASE_STATES: tuple[str, ...] = ("active", "released")
DEFAULT_LEASE_SECONDS = 120
MAX_LEASE_SECONDS = 3600
_DEVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def file_digest(path: Path) -> str:
    """``sha256:<hex>`` over the exact bytes on disk."""
    return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


class LeaseRefusalError(RuntimeError):
    """Raised only where a caller asked for exception style (``claim_strict``)."""

    def __init__(self, outcome: "LeaseOutcome") -> None:
        super().__init__(f"{outcome.code}: {outcome.reason}")
        self.outcome = outcome
        self.failure_class = outcome.failure_class


@dataclass(frozen=True)
class LeaseRecord:
    """One durable claim record.  ``digest`` covers everything but itself."""

    device: str
    owner: str
    epoch: int
    nonce: str
    state: str
    acquired_at: str
    heartbeat_at: str
    expires_at: str
    lease_seconds: int
    rule: str = GPU_ESTATE_RULE["single_owner"]

    def __post_init__(self) -> None:
        if not _DEVICE_RE.match(self.device or ""):
            raise ValueError("device must be a stable id")
        if not isinstance(self.owner, str) or not self.owner.strip():
            raise ValueError("owner identity is required")
        if isinstance(self.epoch, bool) or not isinstance(self.epoch, int) or self.epoch < 1:
            raise ValueError("epoch must be an int >= 1")
        if self.state not in LEASE_STATES:
            raise ValueError(f"state must be one of {LEASE_STATES}")
        if isinstance(self.lease_seconds, bool) or not isinstance(self.lease_seconds, int):
            raise ValueError("lease_seconds must be int")
        if not 0 < self.lease_seconds <= MAX_LEASE_SECONDS:
            raise ValueError(f"lease_seconds must be in 1..{MAX_LEASE_SECONDS}")
        for name in ("acquired_at", "heartbeat_at", "expires_at"):
            parse_iso8601_utc(getattr(self, name))
        if not isinstance(self.nonce, str) or not self.nonce:
            raise ValueError("nonce is required")

    @property
    def digest(self) -> str:
        return canonical_digest(self.to_public_dict())

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema": LEASE_SCHEMA,
            "device": self.device,
            "owner": self.owner,
            "epoch": self.epoch,
            "nonce": self.nonce,
            "state": self.state,
            "acquired_at": self.acquired_at,
            "heartbeat_at": self.heartbeat_at,
            "expires_at": self.expires_at,
            "lease_seconds": self.lease_seconds,
            "rule": self.rule,
        }

    def to_json_bytes(self) -> bytes:
        return (canonical_json(self.to_public_dict()) + "\n").encode("utf-8")


@dataclass(frozen=True)
class LeaseOutcome:
    """The answer to one lease verb, with its failure class made explicit."""

    granted: bool
    verb: str
    device: str
    code: str
    reason: str
    record: LeaseRecord | None = None
    failure_class: str | None = None
    terminal_reason: str | None = None
    idempotent: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.granted, bool):
            raise ValueError("granted must be bool")
        if self.granted:
            if self.record is None:
                raise ValueError("a granted outcome must carry the record")
            if self.failure_class is not None or self.terminal_reason is not None:
                raise ValueError("a granted outcome carries no failure class")
        else:
            if self.failure_class not in (FAILURE_CLASS_AUTHORITY, FAILURE_CLASS_CAPACITY):
                raise ValueError(
                    "a refusal must name failure_class=authority|capacity so a "
                    "caller can never confuse them (§13)"
                )
            if self.failure_class == FAILURE_CLASS_AUTHORITY and self.terminal_reason is not None:
                raise ValueError(
                    "an authority refusal must not carry a capacity terminal reason"
                )
            if self.failure_class == FAILURE_CLASS_CAPACITY and (
                self.terminal_reason != TERMINAL_REASON_RESOURCE_CONTENTION
            ):
                raise ValueError(
                    "a capacity lease refusal is a contention refusal and must say so"
                )
        if self.verb not in ("claim", "heartbeat", "release"):
            raise ValueError("verb must be claim|heartbeat|release")
        if not self.code or not self.code.strip():
            raise ValueError("code is required")
        if not self.reason or not self.reason.strip():
            raise ValueError("reason is required — the copy must name the class")

    @property
    def is_terminal(self) -> bool:
        """Authority refusals terminate; capacity refusals may fall through."""
        return not self.granted and self.failure_class == FAILURE_CLASS_AUTHORITY

    @property
    def may_reuse_device(self) -> bool:
        return self.granted

    @property
    def fault(self) -> CapabilityFault:
        return CapabilityFault(
            state=AvailabilityState.AVAILABLE
            if self.granted
            else (
                AvailabilityState.DENIED
                if self.failure_class == FAILURE_CLASS_AUTHORITY
                else AvailabilityState.UNAVAILABLE
            ),
            capability="resources.gpu_lease",
            code=self.code,
            reason=self.reason,
            owner="HEZ",
            next_action="resources.dispatch"
            if self.granted
            else (
                "operator.review"
                if self.failure_class == FAILURE_CLASS_AUTHORITY
                else "resources.fallthrough_cpu"
            ),
            message=self.public_copy()[:400],
            safe_to_retry=False,
        )

    def public_copy(self) -> str:
        """The refusal copy must say which class failed, not merely that it failed."""
        if self.granted:
            return f"{self.verb} granted on {self.device}."
        kind = "an authority" if self.failure_class == FAILURE_CLASS_AUTHORITY else "a capacity"
        tail = (
            " Nothing was changed." if self.failure_class == FAILURE_CLASS_AUTHORITY else ""
        )
        return f"The {self.verb} was refused by {kind} limit: {self.reason}{tail}"

    def to_public_dict(self) -> dict[str, object]:
        return {
            "granted": self.granted,
            "verb": self.verb,
            "device": self.device,
            "code": self.code,
            "reason": self.reason,
            "failure_class": self.failure_class,
            "terminal_reason": self.terminal_reason,
            "is_terminal": self.is_terminal,
            "idempotent": self.idempotent,
            "record": None if self.record is None else self.record.to_public_dict(),
            "record_digest": None if self.record is None else self.record.digest,
        }


def _refusal(
    verb: str,
    device: str,
    code: str,
    reason: str,
    *,
    failure_class: str,
    record: LeaseRecord | None = None,
) -> LeaseOutcome:
    return LeaseOutcome(
        granted=False,
        verb=verb,
        device=device,
        code=code,
        reason=reason,
        record=record,
        failure_class=failure_class,
        terminal_reason=TERMINAL_REASON_RESOURCE_CONTENTION
        if failure_class == FAILURE_CLASS_CAPACITY
        else None,
    )


def _granted(
    verb: str, record: LeaseRecord, *, idempotent: bool = False
) -> LeaseOutcome:
    return LeaseOutcome(
        granted=True,
        verb=verb,
        device=record.device,
        code="HZ_LEASE_" + verb.upper(),
        reason=f"{verb} held by {record.owner} at epoch {record.epoch}",
        record=record,
        idempotent=idempotent,
    )


class GpuLeaseLedger:
    """One durable claim file per device, under a caller-supplied root.

    The root is required and must not be an inherited estate directory: the
    constructor refuses a root whose name matches the protected lanes
    (``state``, ``workspaces``, ``logs``, ``results``) so a test cannot reach a
    real ledger by accident.
    """

    def __init__(
        self,
        root: Path | str,
        *,
        clock: Callable[[], str] = utc_now,
        nonce_factory: Callable[[str, int], str] | None = None,
    ) -> None:
        resolved = require_disposable_root(root)
        self.root = resolved
        self.directory = resolved / "gpu-leases"
        self._clock = clock
        self._nonce = nonce_factory if nonce_factory is not None else _default_nonce
        self.directory.mkdir(parents=True, exist_ok=True)

    # ---- reads -------------------------------------------------------------
    def path_for(self, device: str) -> Path:
        if not _DEVICE_RE.match(device or ""):
            raise ValueError("device must be a stable id")
        return self.directory / f"{device}.json"

    def read(self, device: str) -> LeaseRecord | None:
        path = self.path_for(device)
        if not path.exists():
            return None
        payload = json.loads(path.read_bytes().decode("utf-8"))
        payload.pop("schema", None)
        return LeaseRecord(**payload)

    def _safe_read(self, device: str) -> LeaseRecord | None:
        """Best-effort read taken outside the transaction lock.

        Only used to describe an ongoing claim this caller lost; a record that is
        still being written is reported as "unknown holder", never as "free".
        """
        try:
            return self.read(device)
        except (ValueError, TypeError, KeyError, json.JSONDecodeError, OSError):
            return None

    def holder(self, device: str) -> LeaseRecord | None:
        """The active holder, or ``None`` when nobody holds the device."""
        record = self.read(device)
        if record is None or record.state != "active":
            return None
        if self._expired(record):
            return None
        return record

    def _expired(self, record: LeaseRecord) -> bool:
        return parse_iso8601_utc(record.expires_at) <= parse_iso8601_utc(self._clock())

    # ---- verbs ------------------------------------------------------------
    def claim(
        self,
        device: str,
        owner: str,
        epoch: int,
        *,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> LeaseOutcome:
        """Take the device, or refuse with the class of the limit that failed."""
        problem = self._validate_owner_epoch(owner, epoch, "claim", device)
        if problem is not None:
            return problem
        self._validate_lease_seconds(lease_seconds)
        return self._transact(
            "claim",
            device,
            lambda: self._claim_locked(device, owner, epoch, lease_seconds),
        )

    def heartbeat(
        self, device: str, owner: str, epoch: int, *, lease_seconds: int = DEFAULT_LEASE_SECONDS
    ) -> LeaseOutcome:
        """Extend a live claim.  Never resurrects an expired one."""
        problem = self._validate_owner_epoch(owner, epoch, "heartbeat", device)
        if problem is not None:
            return problem
        self._validate_lease_seconds(lease_seconds)
        return self._transact(
            "heartbeat",
            device,
            lambda: self._heartbeat_locked(device, owner, epoch, lease_seconds),
        )

    def release(self, device: str, owner: str, epoch: int) -> LeaseOutcome:
        """Retire *your own* claim.  A foreign claim is refused and left untouched."""
        problem = self._validate_owner_epoch(owner, epoch, "release", device)
        if problem is not None:
            return problem
        return self._transact(
            "release", device, lambda: self._release_locked(device, owner, epoch)
        )

    def claim_strict(self, device: str, owner: str, epoch: int, **kw) -> LeaseOutcome:
        outcome = self.claim(device, owner, epoch, **kw)
        if not outcome.granted:
            raise LeaseRefusalError(outcome)
        return outcome

    # ---- locked implementations ------------------------------------------
    def _claim_locked(
        self, device: str, owner: str, epoch: int, lease_seconds: int
    ) -> LeaseOutcome:
        existing = self.read(device)
        now = self._clock()
        if existing is None:
            record = LeaseRecord(
                device=device,
                owner=owner,
                epoch=epoch,
                nonce=self._nonce(device, epoch),
                state="active",
                acquired_at=now,
                heartbeat_at=now,
                expires_at=self._expiry(lease_seconds),
                lease_seconds=lease_seconds,
            )
            if not self._create_exclusive(record):
                # Lost the race for a free device: the other claimant holds it.
                holder = self.read(device)
                return self._busy("claim", device, holder)
            return _granted("claim", record)

        if existing.state == "active" and not self._expired(existing):
            if existing.owner == owner and existing.epoch == epoch:
                renewed = replace(
                    existing, heartbeat_at=now, expires_at=self._expiry(lease_seconds)
                )
                self._atomic_write(renewed)
                return _granted("claim", renewed, idempotent=True)
            return self._busy("claim", device, existing)

        if epoch <= existing.epoch:
            return _refusal(
                "claim",
                device,
                "HZ_LEASE_EPOCH_NOT_ADVANCED",
                f"{existing.state} lease reached epoch {existing.epoch}; "
                f"a re-claim must present a higher epoch, got {epoch}",
                failure_class=FAILURE_CLASS_AUTHORITY,
                record=existing,
            )
        record = LeaseRecord(
            device=device,
            owner=owner,
            epoch=epoch,
            nonce=self._nonce(device, epoch),
            state="active",
            acquired_at=now,
            heartbeat_at=now,
            expires_at=self._expiry(lease_seconds),
            lease_seconds=lease_seconds,
        )
        self._atomic_write(record)
        return _granted("claim", record)

    def _heartbeat_locked(
        self, device: str, owner: str, epoch: int, lease_seconds: int
    ) -> LeaseOutcome:
        existing = self.read(device)
        if existing is None:
            return _refusal(
                "heartbeat",
                device,
                "HZ_LEASE_NOT_HELD",
                "no lease record exists for this device",
                failure_class=FAILURE_CLASS_AUTHORITY,
            )
        if existing.owner != owner or existing.epoch != epoch:
            return _refusal(
                "heartbeat",
                device,
                "HZ_LEASE_NOT_HOLDER",
                f"the lease on {device} is held by another identity/epoch",
                failure_class=FAILURE_CLASS_AUTHORITY,
                record=existing,
            )
        if existing.state != "active" or self._expired(existing):
            return _refusal(
                "heartbeat",
                device,
                "HZ_LEASE_EXPIRED",
                f"the claim expired at {existing.expires_at}; re-claim with an "
                "advanced epoch, a heartbeat cannot resurrect it",
                failure_class=FAILURE_CLASS_AUTHORITY,
                record=existing,
            )
        now = self._clock()
        renewed = replace(existing, heartbeat_at=now, expires_at=self._expiry(lease_seconds))
        self._atomic_write(renewed)
        return _granted("heartbeat", renewed)

    def _release_locked(self, device: str, owner: str, epoch: int) -> LeaseOutcome:
        existing = self.read(device)
        if existing is None:
            return _refusal(
                "release",
                device,
                "HZ_LEASE_NOT_HELD",
                "no lease record exists for this device",
                failure_class=FAILURE_CLASS_AUTHORITY,
            )
        if existing.owner != owner or existing.epoch != epoch:
            # The estate rule: a foreign claim is neither deleted nor overwritten.
            return _refusal(
                "release",
                device,
                "HZ_LEASE_FOREIGN_CLAIM",
                f"{device} is claimed by another identity; this ledger never "
                "deletes or overwrites a foreign claim",
                failure_class=FAILURE_CLASS_AUTHORITY,
                record=existing,
            )
        if existing.state == "released":
            return _granted("release", existing, idempotent=True)
        if self._expired(existing):
            return _refusal(
                "release",
                device,
                "HZ_LEASE_EXPIRED",
                f"the claim already expired at {existing.expires_at}; it is not "
                "yours to release, re-claim with an advanced epoch",
                failure_class=FAILURE_CLASS_AUTHORITY,
                record=existing,
            )
        retired = replace(existing, state="released", heartbeat_at=self._clock())
        self._atomic_write(retired)
        return _granted("release", retired)

    def _busy(
        self, verb: str, device: str, holder: LeaseRecord | None
    ) -> LeaseOutcome:
        if holder is None:
            return _refusal(
                verb,
                device,
                "HZ_LEASE_NOT_HELD",
                "the device record vanished mid-claim",
                failure_class=FAILURE_CLASS_CAPACITY,
            )
        return _refusal(
            verb,
            device,
            "HZ_LEASE_DEVICE_BUSY",
            f"{device} is actively claimed by another owner at epoch {holder.epoch}",
            failure_class=FAILURE_CLASS_CAPACITY,
            record=holder,
        )

    # ---- storage primitives ------------------------------------------------
    def _transact(self, verb: str, device: str, action):
        """Serialize read-modify-write on one device across threads/processes."""
        lock = self.path_for(device).with_suffix(".advancing.lock")
        try:
            fd = os.open(str(lock), os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError:
            return self._busy(verb, device, self._safe_read(device))
        try:
            os.write(fd, f"{os.getpid()}:{device}\n".encode("utf-8"))
        finally:
            os.close(fd)
        try:
            return action()
        finally:
            try:
                os.unlink(str(lock))
            except OSError:  # a vanished lock must not mask the decision
                pass

    def _create_exclusive(self, record: LeaseRecord) -> bool:
        path = self.path_for(record.device)
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError:
            return False
        try:
            os.write(fd, record.to_json_bytes())
            os.fsync(fd)
        finally:
            os.close(fd)
        return True

    def _atomic_write(self, record: LeaseRecord) -> None:
        path = self.path_for(record.device)
        temp = path.with_suffix(f".{os.getpid()}.{record.epoch}.tmp")
        with temp.open("wb") as handle:
            handle.write(record.to_json_bytes())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temp), str(path))

    def _expiry(self, lease_seconds: int) -> str:
        from datetime import timedelta

        base = parse_iso8601_utc(self._clock())
        return (base + timedelta(seconds=lease_seconds)).isoformat()

    def _validate_owner_epoch(self, owner, epoch, verb, device):
        if not isinstance(owner, str) or not owner.strip():
            return _refusal(
                verb,
                device,
                "HZ_LEASE_OWNER_REQUIRED",
                "owner identity is required for every lease verb",
                failure_class=FAILURE_CLASS_AUTHORITY,
            )
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 1:
            return _refusal(
                verb,
                device,
                "HZ_LEASE_EPOCH_INVALID",
                "epoch must be an int >= 1",
                failure_class=FAILURE_CLASS_AUTHORITY,
            )
        return None

    @staticmethod
    def _validate_lease_seconds(lease_seconds) -> None:
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int):
            raise ValueError("lease_seconds must be int")
        if not 0 < lease_seconds <= MAX_LEASE_SECONDS:
            raise ValueError(f"lease_seconds must be in 1..{MAX_LEASE_SECONDS}")


def _default_nonce(device: str, epoch: int) -> str:
    return canonical_digest({"device": device, "epoch": epoch}).split(":", 1)[1][:16]
