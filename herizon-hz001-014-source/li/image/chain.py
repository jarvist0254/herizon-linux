"""HZ-051 — the signed update and rollback chain.

``docs/portfolio/LINUX_SPEC.md`` §Boot, installation and updates:

    "Define one update authority. Signed manifests/artifacts, version policy, trusted
    keys, expiry/revocation and rollback protection are part of HZ-051. User data
    migrations must remain compatible with rollback or provide an independently tested
    forward recovery. Snapshotting the root filesystem alone does not guarantee database
    or firmware rollback."

This module is the executable form of that paragraph over the envelopes
:mod:`li.image.signing` produces.  Six rules, each with a discriminating negative control
in ``tests/hz/test_image.py`` — the same chain that refuses the bad input must accept the
minimal change that makes it good, or the test has only proved the code always says no:

1. **Lineage.**  A manifest names its predecessor's digest, and an update whose parent is
   not the current head is refused (:data:`PARENT_NOT_HEAD`).  A signed, well-formed
   manifest from a trusted key is still refused: the signature proves *who*, only lineage
   proves *what it follows*.
2. **Monotonicity.**  The version must increase, so a captured — still validly signed —
   old manifest cannot be replayed (:data:`VERSION_NOT_MONOTONIC`).
3. **Trust.**  Signature, then key revocation, then key expiry, then manifest expiry, in
   that order, so a revoked key never reaches a MAC comparison.
4. **Data-migration compatibility.**  The target schema must be reachable through the
   manifest's declared steps, one per version; a gap is refused
   (:data:`SCHEMA_STEP_MISSING`) instead of warned about, and a backward schema move is
   sent to the rollback path (:data:`SCHEMA_MOVE_BACKWARD`).
5. **Rollback.**  Only to an entry this device applied and can re-verify; never across a
   migration the manifest declared non-reversible
   (:data:`ROLLBACK_IRREVERSIBLE_MIGRATION`); never while user data needs a newer schema
   than the target provides (:data:`USER_DATA_SCHEMA_AHEAD`).  Those last two are the
   "refuse to overwrite newer user data" requirement.
6. **Ledger integrity.**  A persisted chain re-derives every digest on load and refuses an
   edited entry (:data:`CHAIN_TAMPERED`).

What this module says nothing about — :data:`ARTIFACT_AXIS`, embedded in every
observation so a report cannot drop it: the artifact bytes, whether a partition write
succeeded, whether a filesystem snapshot really restores, whether a firmware downgrade is
safe, and what happens to an install interrupted mid-write.  Those need a built artifact
and a booted device (HZ-048/HZ-049), neither of which exists, so they are ``NOT_CHECKED``.

Stdlib only; no network, no installer, no VM, no writes outside a caller-supplied path.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.hz.values import canonical_digest, parse_iso8601_utc
from li.image.signing import (
    KeyRing,
    SignedManifest,
    SigningKey,
    VerificationPolicy,
    verify_manifest,
)

__all__ = [
    "ARTIFACT_AXIS",
    "CHAIN_SCHEMA_VERSION",
    "CHANNEL_MISMATCH",
    "CHAIN_TAMPERED",
    "ChainEntry",
    "ChainObservation",
    "ChainRefusal",
    "ChainViolation",
    "GENESIS_DIGEST",
    "KEY_EXPIRED",
    "KEY_REVOKED",
    "MANIFEST_EXPIRED",
    "MigrationStep",
    "PARENT_NOT_HEAD",
    "ROLLBACK_IRREVERSIBLE_MIGRATION",
    "ROLLBACK_TARGET_UNKNOWN",
    "SCHEMA_MOVE_BACKWARD",
    "SCHEMA_STEP_MISSING",
    "SCHEMA_VERSION_UNKNOWN",
    "SIGNATURE_INVALID",
    "USER_DATA_SCHEMA_AHEAD",
    "USER_DATA_TOUCHED",
    "UpdateChain",
    "UpdateManifest",
    "UserDataState",
    "VERDICT_CODES",
    "VERSION_NOT_MONOTONIC",
    "digest_tree",
    "genesis",
    "migration_route",
    "missing_schema_steps",
    "user_data_state",
]

#: The digest a first manifest names as its parent.
GENESIS_DIGEST = "sha256:" + ("0" * 64)
CHAIN_SCHEMA_VERSION = 1

PARENT_NOT_HEAD = "PARENT_NOT_HEAD"
VERSION_NOT_MONOTONIC = "VERSION_NOT_MONOTONIC"
CHANNEL_MISMATCH = "CHANNEL_MISMATCH"
KEY_REVOKED = "KEY_REVOKED"
KEY_EXPIRED = "KEY_EXPIRED"
MANIFEST_EXPIRED = "MANIFEST_EXPIRED"
SIGNATURE_INVALID = "SIGNATURE_INVALID"
SCHEMA_STEP_MISSING = "SCHEMA_STEP_MISSING"
SCHEMA_VERSION_UNKNOWN = "SCHEMA_VERSION_UNKNOWN"
SCHEMA_MOVE_BACKWARD = "SCHEMA_MOVE_BACKWARD"
ROLLBACK_TARGET_UNKNOWN = "ROLLBACK_TARGET_UNKNOWN"
ROLLBACK_IRREVERSIBLE_MIGRATION = "ROLLBACK_IRREVERSIBLE_MIGRATION"
USER_DATA_SCHEMA_AHEAD = "USER_DATA_SCHEMA_AHEAD"
USER_DATA_TOUCHED = "USER_DATA_TOUCHED"
CHAIN_TAMPERED = "CHAIN_TAMPERED"
RULE_VIOLATION = "CHAIN_RULE"

#: Verdicts an observation may carry.  A new code has to be listed here to exist.
VERDICT_CODES: frozenset[str] = frozenset(
    {
        "APPLIED",
        "ROLLED_BACK",
        "NO_CHANGE",
        PARENT_NOT_HEAD,
        VERSION_NOT_MONOTONIC,
        CHANNEL_MISMATCH,
        KEY_REVOKED,
        KEY_EXPIRED,
        MANIFEST_EXPIRED,
        SIGNATURE_INVALID,
        SCHEMA_STEP_MISSING,
        SCHEMA_VERSION_UNKNOWN,
        SCHEMA_MOVE_BACKWARD,
        ROLLBACK_TARGET_UNKNOWN,
        ROLLBACK_IRREVERSIBLE_MIGRATION,
        USER_DATA_SCHEMA_AHEAD,
        USER_DATA_TOUCHED,
        CHAIN_TAMPERED,
    }
)

#: What this module cannot speak to, carried in every observation.
ARTIFACT_AXIS: Mapping[str, str] = {
    "state": AvailabilityState.NOT_CHECKED.value,
    "reason": (
        "artifact byte contents, partition write success, snapshot restore fidelity, "
        "firmware rollback safety and interrupted-install recovery are NOT_CHECKED: they "
        "require a built artifact and a booted device (HZ-048/HZ-049), neither of which "
        "exists in this repository"
    ),
}

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+._-]{0,63}$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class ChainRefusal(RuntimeError):
    """Raised only by an input that cannot be part of a chain at all."""


@dataclass(frozen=True)
class ChainViolation(ChainRefusal):
    """A refused construction or transition, with the rule that fired."""

    code: str = RULE_VIOLATION
    detail: str = ""

    def __post_init__(self) -> None:
        ChainRefusal.__init__(self, f"{self.code}: {self.detail}" if self.detail else self.code)

    @property
    def reason(self) -> str:
        return self.detail or self.code


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# --------------------------------------------------------------------------- #
# data-migration compatibility
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class MigrationStep:
    """One declared schema transition, ``source`` -> ``source + 1``.

    ``reversible`` is the operator's assertion about *that step*, not a measured
    property of a database.  The default is therefore ``False``: an unproven
    reversibility must block a rollback rather than license one, because the reversible
    direction is the one that loses the user's newer rows.
    """

    source: int
    label: str = ""
    reversible: bool = False
    verified: str = "NOT_CHECKED"

    def __post_init__(self) -> None:
        if not _is_int(self.source) or self.source < 1:
            raise ChainViolation(SCHEMA_VERSION_UNKNOWN, "migration source must be a schema version >= 1")
        if self.verified not in ("NOT_CHECKED", "tested"):
            raise ChainViolation(RULE_VIOLATION, "a step's verification state must be named")
        if not _NAME_RE.fullmatch(self.label or f"step-{self.source}"):
            raise ChainViolation(RULE_VIOLATION, f"invalid migration step label {self.label!r}")

    @property
    def target(self) -> int:
        return self.source + 1

    @property
    def name(self) -> str:
        return self.label or f"step-{self.source}"

    def to_dict(self) -> dict[str, object]:
        return {
            "from": self.source,
            "to": self.target,
            "label": self.name,
            "reversible": self.reversible,
            "verified": self.verified,
        }


def migration_route(steps: Sequence[MigrationStep], source: int, target: int) -> tuple[MigrationStep, ...]:
    """The unique step-by-step route from ``source`` to ``target``; ``()`` if there is none.

    A route must advance exactly one version per step, so a manifest that jumps
    ``2 -> 4`` declares a gap and yields ``()`` — the caller refuses it.  This is the
    function that makes "skip a required schema version" a hard no.
    """
    if not _is_int(source) or not _is_int(target):
        return ()
    if target < source:
        return ()
    if target == source:
        return ()
    by_source: dict[int, MigrationStep] = {}
    for step in steps:
        if not isinstance(step, MigrationStep):
            return ()
        if step.source in by_source:
            return ()  # two ways to leave one schema version: ambiguous, so no route
        by_source[step.source] = step
    route: list[MigrationStep] = []
    cursor = source
    while cursor < target:
        step = by_source.get(cursor)
        if step is None:
            return ()
        route.append(step)
        cursor = step.target
    return tuple(route)


def missing_schema_steps(steps: Sequence[MigrationStep], source: int, target: int) -> tuple[int, ...]:
    """Which single-version hops the manifest failed to declare."""
    declared = {s.source for s in steps}
    return tuple(v for v in range(source, max(target, source)) if v not in declared)


# --------------------------------------------------------------------------- #
# manifests
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class UpdateManifest:
    """One versioned update: what it replaces, what its data needs, when it dies."""

    version: int
    name: str
    predecessor_digest: str
    artifact_digest: str
    schema_version: int
    migrations: tuple[MigrationStep, ...] = ()
    channel: str = "developer"
    issued_at: str = "NOT_CHECKED"
    expires_at: str | None = None
    known_good: bool = False
    notes: str = ""
    envelope_schema: int = CHAIN_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not _is_int(self.version) or self.version < 1:
            raise ChainViolation(VERSION_NOT_MONOTONIC, "manifest version must be a positive int")
        if not _NAME_RE.fullmatch(str(self.name)):
            raise ChainViolation(RULE_VIOLATION, f"invalid manifest name {self.name!r}")
        if not _NAME_RE.fullmatch(str(self.channel)):
            raise ChainViolation(RULE_VIOLATION, f"invalid channel {self.channel!r}")
        for label, value in (("predecessor_digest", self.predecessor_digest), ("artifact_digest", self.artifact_digest)):
            if not _DIGEST_RE.fullmatch(str(value)):
                raise ChainViolation(RULE_VIOLATION, f"{label} must be sha256:<64 hex>, got {value!r}")
        if not _is_int(self.schema_version) or self.schema_version < 1:
            raise ChainViolation(SCHEMA_VERSION_UNKNOWN, "schema_version must be an int >= 1")
        steps = tuple(self.migrations)
        for step in steps:
            if not isinstance(step, MigrationStep):
                raise ChainViolation(RULE_VIOLATION, "migrations holds MigrationStep only")
        sources = [s.source for s in steps]
        if len(set(sources)) != len(sources):
            raise ChainViolation(SCHEMA_STEP_MISSING, "two migrations start at the same schema version")
        if self.issued_at not in ("NOT_CHECKED", ""):
            parse_iso8601_utc(self.issued_at)
        if self.expires_at:
            parse_iso8601_utc(self.expires_at)
            if self.issued_at not in ("NOT_CHECKED", "") and parse_iso8601_utc(
                self.expires_at
            ) <= parse_iso8601_utc(self.issued_at):
                raise ChainViolation(MANIFEST_EXPIRED, "manifest expires at or before it was issued")
        object.__setattr__(self, "migrations", steps)

    def is_expired(self, now: str) -> bool:
        if not self.expires_at:
            return False
        return parse_iso8601_utc(now) >= parse_iso8601_utc(self.expires_at)

    def to_payload(self) -> dict[str, object]:
        """The signed content.  These field names are what the signature binds."""
        return {
            "chain_schema": self.envelope_schema,
            "version": self.version,
            "name": self.name,
            "channel": self.channel,
            "predecessor_digest": self.predecessor_digest,
            "artifact_digest": self.artifact_digest,
            "data_schema_version": self.schema_version,
            "migrations": [s.to_dict() for s in self.migrations],
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "known_good": self.known_good,
            "notes": self.notes,
        }

    @classmethod
    def from_payload(cls, blob: Mapping[str, object]) -> "UpdateManifest":
        try:
            rows = list(blob.get("migrations") or [])  # type: ignore[arg-type]
            migrations = tuple(
                MigrationStep(
                    source=int(row["from"]),  # type: ignore[arg-type]
                    label=str(row.get("label", "")),
                    reversible=bool(row.get("reversible", False)),
                    verified=str(row.get("verified", "NOT_CHECKED")),
                )
                for row in rows
            )
            expires_at = blob.get("expires_at")
            return cls(
                version=int(blob["version"]),  # type: ignore[arg-type]
                name=str(blob["name"]),
                predecessor_digest=str(blob["predecessor_digest"]),
                artifact_digest=str(blob["artifact_digest"]),
                schema_version=int(blob["data_schema_version"]),  # type: ignore[arg-type]
                migrations=migrations,
                channel=str(blob.get("channel", "developer")),
                issued_at=str(blob.get("issued_at", "NOT_CHECKED")),
                expires_at=(str(expires_at) if expires_at else None),
                known_good=bool(blob.get("known_good", False)),
                notes=str(blob.get("notes", "")),
                envelope_schema=int(blob.get("chain_schema", CHAIN_SCHEMA_VERSION)),  # type: ignore[arg-type]
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ChainViolation(SCHEMA_VERSION_UNKNOWN, f"manifest payload is unreadable: {exc}") from exc

    def digest(self) -> str:
        return canonical_digest(self.to_payload())

    def route_from(self, source: int) -> tuple[MigrationStep, ...]:
        return migration_route(self.migrations, source, self.schema_version)


def genesis(name: str = "herizon-0.0.0", *, schema_version: int = 1) -> UpdateManifest:
    """The installed baseline that every first update must name as its predecessor."""
    if not _NAME_RE.fullmatch(name):
        raise ChainViolation(RULE_VIOLATION, f"invalid baseline name {name!r}")
    return UpdateManifest(
        version=1,
        name=name,
        predecessor_digest=GENESIS_DIGEST,
        artifact_digest="sha256:" + hashlib.sha256(b"herizon-genesis-artifact").hexdigest(),
        schema_version=schema_version,
        known_good=True,
        notes="installed baseline; not an update",
    )


# --------------------------------------------------------------------------- #
# state
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class UserDataState:
    """The user's data as observed.  The chain reads it and never writes it."""

    digest: str
    schema_version: int
    observed_at: str = "NOT_CHECKED"

    def __post_init__(self) -> None:
        if not _DIGEST_RE.fullmatch(str(self.digest)):
            raise ChainViolation(RULE_VIOLATION, "user data digest must be sha256:<64 hex>")
        if not _is_int(self.schema_version) or self.schema_version < 1:
            raise ChainViolation(SCHEMA_VERSION_UNKNOWN, "user data schema_version must be an int >= 1")

    def to_dict(self) -> dict[str, object]:
        return {
            "digest": self.digest,
            "data_schema_version": self.schema_version,
            "observed_at": self.observed_at,
        }


@dataclass(frozen=True)
class ChainEntry:
    """One applied update, with enough to re-verify it during a later rollback."""

    manifest: UpdateManifest
    envelope: Mapping[str, object]
    applied_at: str
    data_schema_before: int
    user_data_digest_before: str
    user_data_digest_after: str
    rolled_back: bool = False

    def entry_digest(self) -> str:
        return canonical_digest(
            {
                "manifest_digest": self.manifest.digest(),
                "applied_at": self.applied_at,
                "data_schema_before": self.data_schema_before,
                "user_data_digest_before": self.user_data_digest_before,
                "user_data_digest_after": self.user_data_digest_after,
                "rolled_back": self.rolled_back,
            }
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "manifest": self.manifest.to_payload(),
            "manifest_digest": self.manifest.digest(),
            "envelope": dict(self.envelope),
            "applied_at": self.applied_at,
            "data_schema_before": self.data_schema_before,
            "user_data_digest_before": self.user_data_digest_before,
            "user_data_digest_after": self.user_data_digest_after,
            "rolled_back": self.rolled_back,
            "entry_digest": self.entry_digest(),
        }


@dataclass(frozen=True)
class ChainObservation:
    """The result of one attempted transition.  Never a bare bool."""

    code: str
    state: AvailabilityState
    applied: bool
    head_digest: str
    head_version: int
    reason: str
    detail: Mapping[str, object] = field(default_factory=dict)
    artifact_axis: Mapping[str, str] = field(default_factory=lambda: ARTIFACT_AXIS)

    def __post_init__(self) -> None:
        if self.code not in VERDICT_CODES:
            raise ChainViolation(RULE_VIOLATION, f"unknown verdict code {self.code!r}")
        if self.applied and self.state in NON_SUCCESS_STATES:
            raise ChainViolation(
                RULE_VIOLATION,
                f"a {self.state.value} observation cannot be reported as applied: {self.reason}",
            )

    @property
    def refused(self) -> bool:
        return not self.applied

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "state": self.state.value,
            "applied": self.applied,
            "head_digest": self.head_digest,
            "head_version": self.head_version,
            "reason": self.reason,
            "detail": dict(self.detail),
            "artifact_axis": dict(self.artifact_axis),
        }


# --------------------------------------------------------------------------- #
# the chain
# --------------------------------------------------------------------------- #


class UpdateChain:
    """A linear, digest-linked history with one head and one known-good fallback.

    Mutable on purpose: a chain is a ledger under construction.  Every transitioning
    method returns a :class:`ChainObservation` and changes nothing unless it applied, so a
    refusal leaves the device exactly where it was.
    """

    def __init__(
        self,
        *,
        baseline: UpdateManifest | None = None,
        channel: str = "developer",
        user_data: UserDataState | None = None,
    ) -> None:
        root = baseline or genesis()
        if root.predecessor_digest != GENESIS_DIGEST:
            raise ChainViolation(PARENT_NOT_HEAD, "a baseline must name the genesis digest")
        if not root.known_good:
            raise ChainViolation(
                ROLLBACK_TARGET_UNKNOWN,
                "a device with no known-good baseline cannot be given a recovery chain",
            )
        if channel != root.channel:
            raise ChainViolation(
                CHANNEL_MISMATCH,
                f"baseline is on channel {root.channel!r}, chain asked for {channel!r}",
            )
        self.channel = channel
        self.baseline = root
        self.entries: list[ChainEntry] = []
        self.head: UpdateManifest = root
        self.user_data: UserDataState | None = user_data
        #: The user-data digest as observed when the device was at its baseline.  Needed
        #: so ``protect_newer_user_data`` can be evaluated when the rollback target *is*
        #: the baseline; without it that guard would have nothing honest to compare to.
        self.baseline_user_data_digest: str | None = user_data.digest if user_data else None
        self.known_good_digest: str = root.digest()
        self.audit: list[dict[str, object]] = []
        self._note("BASELINE", root.digest())

    # -- helpers ------------------------------------------------------------ #

    def _note(self, code: str, digest: str) -> None:
        self.audit.append({"code": code, "digest": digest, "at": _now_utc()})

    @property
    def head_digest(self) -> str:
        return self.head.digest()

    @property
    def head_version(self) -> int:
        return self.head.version

    @property
    def schema_version(self) -> int:
        """The data schema the current head provides."""
        return self.head.schema_version

    def lineage(self) -> tuple[UpdateManifest, ...]:
        return (self.baseline,) + tuple(e.manifest for e in self.entries if not e.rolled_back)

    def known_good(self) -> UpdateManifest | None:
        for manifest in self.lineage():
            if manifest.digest() == self.known_good_digest and manifest.known_good:
                return manifest
        return None

    def _refuse(self, code: str, reason: str, **detail: object) -> ChainObservation:
        candidate = str(detail.get("candidate") or self.head_digest)
        self._note(code, candidate)
        return ChainObservation(
            code=code,
            state=AvailabilityState.DENIED,
            applied=False,
            head_digest=self.head_digest,
            head_version=self.head_version,
            reason=reason,
            detail=detail,
        )

    # -- the update path ---------------------------------------------------- #

    def apply_update(
        self,
        envelope: SignedManifest | Mapping[str, object],
        *,
        keys: Sequence[SigningKey],
        ring: KeyRing | None = None,
        policy: VerificationPolicy | None = None,
        user_data: UserDataState | None = None,
    ) -> ChainObservation:
        """Verify and apply one update, or refuse it naming the rule that fired.

        Order is deliberate: trust first, so an unverified candidate cannot probe the
        lineage rules; then lineage, monotonicity, expiry, and finally the data-schema
        compatibility check that can strand a user's records.
        """
        moment = (policy or VerificationPolicy()).now
        if isinstance(envelope, Mapping):
            envelope = SignedManifest.from_dict(envelope)
        verdict = verify_manifest(envelope, keys=keys, ring=ring, policy=policy)
        if not verdict.passed:
            code = {
                KEY_REVOKED: KEY_REVOKED,
                KEY_EXPIRED: KEY_EXPIRED,
                "ENVELOPE_EXPIRED": MANIFEST_EXPIRED,
                "ENVELOPE_NOT_YET_VALID": MANIFEST_EXPIRED,
            }.get(verdict.code, SIGNATURE_INVALID)
            return self._refuse(
                code,
                verdict.reason,
                verification_code=verdict.code,
                key_id=verdict.key_id,
                scheme=verdict.scheme,
                candidate=canonical_digest(dict(envelope.payload)),
            )
        try:
            manifest = UpdateManifest.from_payload(envelope.payload)
        except ChainRefusal as exc:
            return self._refuse(SCHEMA_VERSION_UNKNOWN, f"the signed manifest is not usable: {exc}")

        if manifest.channel != self.channel:
            return self._refuse(
                CHANNEL_MISMATCH,
                f"candidate is for channel {manifest.channel!r}; this device is on {self.channel!r}",
                candidate=manifest.digest(),
            )
        if manifest.predecessor_digest != self.head_digest:
            return self._refuse(
                PARENT_NOT_HEAD,
                "the candidate names a predecessor that is not this device's head: it is a "
                "fork, a stale download, or a replay",
                candidate=manifest.digest(),
                named_parent=manifest.predecessor_digest,
                head=self.head_digest,
            )
        if manifest.version <= self.head.version:
            return self._refuse(
                VERSION_NOT_MONOTONIC,
                f"candidate version {manifest.version} does not exceed head version {self.head.version}",
                candidate=manifest.digest(),
            )
        if manifest.is_expired(moment):
            return self._refuse(
                MANIFEST_EXPIRED,
                f"manifest {manifest.name} expired at {manifest.expires_at}",
                candidate=manifest.digest(),
                now=moment,
            )

        current_schema = self.schema_version
        route = manifest.route_from(current_schema)
        if manifest.schema_version < current_schema:
            return self._refuse(
                SCHEMA_MOVE_BACKWARD,
                f"an update may not move the data schema backwards ({current_schema} -> "
                f"{manifest.schema_version}); that is a rollback and must use the rollback path",
                candidate=manifest.digest(),
            )
        if manifest.schema_version != current_schema and len(route) != manifest.schema_version - current_schema:
            return self._refuse(
                SCHEMA_STEP_MISSING,
                f"the update would take data schema {current_schema} to {manifest.schema_version} "
                f"with no declared step for {list(missing_schema_steps(manifest.migrations, current_schema, manifest.schema_version))}",
                candidate=manifest.digest(),
                missing_steps=list(missing_schema_steps(manifest.migrations, current_schema, manifest.schema_version)),
            )
        untested = [s.name for s in route if s.verified != "tested"]
        for step in route:
            if step.verified != "tested":
                self._note("MIGRATION_NOT_TESTED", step.name)

        observed = user_data or self.user_data
        if observed is None:
            observed = UserDataState(
                digest="sha256:" + hashlib.sha256(b"herizon-no-user-data-yet").hexdigest(),
                schema_version=current_schema,
                observed_at=moment,
            )
        elif observed.schema_version > manifest.schema_version:
            # The data is ahead of what the update provides: applying it would strand rows.
            return self._refuse(
                USER_DATA_SCHEMA_AHEAD,
                f"user data is at schema {observed.schema_version} but {manifest.name} provides "
                f"{manifest.schema_version}; refusing to move software underneath newer data",
                candidate=manifest.digest(),
                user_data_digest=observed.digest,
            )
        elif observed.schema_version < current_schema:
            return self._refuse(
                SCHEMA_VERSION_UNKNOWN,
                f"user data claims schema {observed.schema_version} behind the head's "
                f"{current_schema}; the ledger and the data disagree and neither is trusted",
                candidate=manifest.digest(),
            )

        entry = ChainEntry(
            manifest=manifest,
            envelope=envelope.to_dict(),
            applied_at=moment,
            data_schema_before=current_schema,
            user_data_digest_before=self.user_data.digest if self.user_data else observed.digest,
            user_data_digest_after=observed.digest,
        )
        self.entries.append(entry)
        self.head = manifest
        self.user_data = observed
        if manifest.known_good:
            self.known_good_digest = manifest.digest()
        self._note("APPLIED", manifest.digest())
        return ChainObservation(
            code="APPLIED",
            state=AvailabilityState.DEGRADED if untested else AvailabilityState.AVAILABLE,
            applied=True,
            head_digest=self.head_digest,
            head_version=self.head_version,
            reason=(
                f"{manifest.name} -> version {manifest.version}, data schema {manifest.schema_version}"
                + (f"; {len(untested)} declared migration step(s) are not tested" if untested else "")
            ),
            detail={
                "manifest_digest": manifest.digest(),
                "artifact_digest": manifest.artifact_digest,
                "user_data_digest": observed.digest,
                "known_good_digest": self.known_good_digest,
                "migration_steps": [s.name for s in route],
                "untested_steps": untested,
            },
        )

    # -- the rollback path -------------------------------------------------- #

    def rollback_to_known_good(
        self,
        *,
        keys: Sequence[SigningKey],
        ring: KeyRing | None = None,
        policy: VerificationPolicy | None = None,
        user_data: UserDataState | None = None,
        protect_newer_user_data: bool = False,
    ) -> ChainObservation:
        """Return to the known-good entry without touching the user's data.

        Guards, in order: a known-good entry must exist; the span being undone must have
        a declared, fully *reversible* migration route; and the user data must not need a
        schema newer than the target provides.  With
        ``protect_newer_user_data=True`` the caller additionally refuses whenever the
        observed data digest differs from the one recorded when the target was live — the
        byte-exact reading of "do not overwrite newer user data", offered as opt-in
        because ordinary user edits at the same schema must not make rollback impossible.

        A rollback never writes user data: the caller can digest its own tree before and
        after and must see the same value.  ``detail.user_data_written_by_rollback`` is
        ``False`` in the applied observation and the test proves it.
        """
        moment = (policy or VerificationPolicy()).now
        observed = user_data or self.user_data
        target = self.known_good()
        if target is None:
            return self._refuse(
                ROLLBACK_TARGET_UNKNOWN,
                "this device has no known-good entry to fall back to",
            )
        if target.digest() == self.head_digest:
            self._note("NO_CHANGE", target.digest())
            return ChainObservation(
                code="NO_CHANGE",
                state=AvailabilityState.DEGRADED,
                applied=False,
                head_digest=self.head_digest,
                head_version=self.head_version,
                reason="already at the known-good entry; there is nothing to roll back",
            )

        forward: list[MigrationStep] = []
        for entry in self.entries:
            if entry.rolled_back or entry.manifest.version <= target.version:
                continue
            if entry.manifest.schema_version == entry.data_schema_before:
                continue  # this update moved no data schema, so it reverses trivially
            route = migration_route(entry.manifest.migrations, entry.data_schema_before, entry.manifest.schema_version)
            if not route:
                return self._refuse(
                    ROLLBACK_IRREVERSIBLE_MIGRATION,
                    f"{entry.manifest.name} moved the data schema with no declared reversible "
                    "route, so undoing it is unknowable; forward recovery is required",
                    candidate=entry.manifest.digest(),
                )
            forward.extend(route)
        blocking = [s.name for s in forward if not s.reversible]
        if blocking:
            return self._refuse(
                ROLLBACK_IRREVERSIBLE_MIGRATION,
                f"rolling back to {target.name} would cross migration(s) declared "
                f"non-reversible ({', '.join(blocking)}); the user's newer data is left "
                "untouched and forward recovery is required",
                candidate=target.digest(),
                blocking_steps=blocking,
            )
        if observed is not None and observed.schema_version > target.schema_version:
            return self._refuse(
                USER_DATA_SCHEMA_AHEAD,
                f"user data is at schema {observed.schema_version} but the rollback target "
                f"{target.name} provides {target.schema_version}; applying it would overwrite "
                "newer user data",
                candidate=target.digest(),
                user_data_digest=observed.digest,
            )
        if protect_newer_user_data and observed is not None:
            target_entry = next((e for e in self.entries if e.manifest.digest() == target.digest()), None)
            if target_entry is not None:
                reference = target_entry.user_data_digest_before
            else:
                reference = self.baseline_user_data_digest
            if reference is None:
                return self._refuse(
                    USER_DATA_TOUCHED,
                    "byte-exact user-data protection was asked for but no reference digest "
                    f"was recorded at {target.name}; the guard cannot be evaluated, so the "
                    "rollback is refused rather than attempted blind",
                    candidate=target.digest(),
                    observed_user_data=observed.digest,
                    reference_user_data="NOT_RECORDED",
                )
            if observed.digest != reference:
                return self._refuse(
                    USER_DATA_TOUCHED,
                    "user data has changed since the target was live and "
                    "protect_newer_user_data is set; refusing to move the software back over it",
                    candidate=target.digest(),
                    observed_user_data=observed.digest,
                    reference_user_data=reference,
                )

        target_entry = next((e for e in self.entries if e.manifest.digest() == target.digest()), None)
        if target_entry is None:
            if target.digest() != self.baseline.digest():
                return self._refuse(
                    ROLLBACK_TARGET_UNKNOWN,
                    "the known-good entry is not present in this device's history",
                    candidate=target.digest(),
                )
        else:
            try:
                envelope = SignedManifest.from_dict(target_entry.envelope)
            except ChainRefusal as exc:
                return self._refuse(SIGNATURE_INVALID, f"the stored envelope is unusable: {exc}")
            at_moment = replace(policy or VerificationPolicy(), now=moment)
            verdict = verify_manifest(envelope, keys=keys, ring=ring, policy=at_moment)
            if not verdict.passed:
                code = {
                    KEY_REVOKED: KEY_REVOKED,
                    KEY_EXPIRED: KEY_EXPIRED,
                    "ENVELOPE_EXPIRED": MANIFEST_EXPIRED,
                    "ENVELOPE_NOT_YET_VALID": MANIFEST_EXPIRED,
                }.get(verdict.code, SIGNATURE_INVALID)
                return self._refuse(
                    code,
                    "the rollback target can no longer be verified: " + verdict.reason,
                    candidate=target.digest(),
                    verification_code=verdict.code,
                )

        for index, entry in enumerate(self.entries):
            if not entry.rolled_back and entry.manifest.version > target.version:
                self.entries[index] = replace(entry, rolled_back=True)
        self.head = target
        if observed is not None:
            self.user_data = observed
        self._note("ROLLED_BACK", target.digest())
        return ChainObservation(
            code="ROLLED_BACK",
            state=AvailabilityState.DEGRADED if forward else AvailabilityState.AVAILABLE,
            applied=True,
            head_digest=self.head_digest,
            head_version=self.head_version,
            reason=(
                f"rolled back to known-good {target.name} (version {target.version}); "
                "user data untouched"
            ),
            detail={
                "target_digest": target.digest(),
                "user_data_digest": observed.digest if observed is not None else "NOT_OBSERVED",
                "user_data_written_by_rollback": False,
                "crossed_steps": [s.name for s in forward],
            },
        )

    # -- persistence -------------------------------------------------------- #

    def to_dict(self) -> dict[str, object]:
        return {
            "chain_schema": CHAIN_SCHEMA_VERSION,
            "channel": self.channel,
            "baseline": self.baseline.to_payload(),
            "baseline_digest": self.baseline.digest(),
            "entries": [e.to_dict() for e in self.entries],
            "head_digest": self.head_digest,
            "known_good_digest": self.known_good_digest,
            "baseline_user_data_digest": self.baseline_user_data_digest,
            "user_data": self.user_data.to_dict() if self.user_data else None,
            "audit": list(self.audit),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=2) + "\n"

    def write(self, path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.to_json(), encoding="utf-8", newline="\n")
        return target

    @classmethod
    def from_dict(cls, blob: Mapping[str, object]) -> "UpdateChain":
        """Load a persisted chain, re-deriving every digest it asserts.

        The point of this constructor is the refusal: a hand-edited ledger — an entry
        whose manifest changed, a head pointer rewound to a pre-revocation state — is
        rejected rather than trusted, because an update system that trusts its own cached
        ledger is the classic downgrade path.
        """
        try:
            baseline = UpdateManifest.from_payload(dict(blob["baseline"]))  # type: ignore[arg-type]
        except (KeyError, ChainRefusal) as exc:
            raise ChainViolation(CHAIN_TAMPERED, f"baseline unreadable: {exc}") from exc
        if canonical_digest(baseline.to_payload()) != str(blob.get("baseline_digest")):
            raise ChainViolation(CHAIN_TAMPERED, "baseline digest does not match its content")
        user_data_raw = blob.get("user_data")
        user_data = None
        if isinstance(user_data_raw, Mapping):
            row = dict(user_data_raw)
            user_data = UserDataState(
                digest=str(row["digest"]),
                schema_version=int(row["data_schema_version"]),
                observed_at=str(row.get("observed_at", "NOT_CHECKED")),
            )
        chain = cls(
            baseline=baseline,
            channel=str(blob.get("channel", baseline.channel)),
            user_data=user_data,
        )
        replay_head = baseline
        seen_digests = {baseline.digest()}
        for raw in list(blob.get("entries") or []):  # type: ignore[arg-type]
            row = dict(raw)  # type: ignore[arg-type]
            manifest = UpdateManifest.from_payload(dict(row["manifest"]))  # type: ignore[arg-type]
            if canonical_digest(manifest.to_payload()) != str(row.get("manifest_digest")):
                raise ChainViolation(CHAIN_TAMPERED, f"entry {manifest.name} content does not match its digest")
            if manifest.predecessor_digest not in seen_digests:
                raise ChainViolation(
                    CHAIN_TAMPERED,
                    f"entry {manifest.name} names a predecessor that is not in this ledger",
                )
            entry = ChainEntry(
                manifest=manifest,
                envelope=dict(row.get("envelope") or {}),  # type: ignore[arg-type]
                applied_at=str(row.get("applied_at", "NOT_CHECKED")),
                data_schema_before=int(row.get("data_schema_before", manifest.schema_version)),  # type: ignore[arg-type]
                user_data_digest_before=str(row.get("user_data_digest_before", "")),
                user_data_digest_after=str(row.get("user_data_digest_after", "")),
                rolled_back=bool(row.get("rolled_back", False)),
            )
            if entry.entry_digest() != str(row.get("entry_digest")):
                raise ChainViolation(CHAIN_TAMPERED, f"entry {manifest.name} has a broken entry digest")
            chain.entries.append(entry)
            seen_digests.add(manifest.digest())
            if not entry.rolled_back:
                replay_head = manifest
        chain.head = replay_head
        if canonical_digest(replay_head.to_payload()) != str(blob.get("head_digest")):
            raise ChainViolation(CHAIN_TAMPERED, "declared head digest does not match the replayed ledger")
        declared_known_good = str(blob.get("known_good_digest", ""))
        if not any(m.digest() == declared_known_good and m.known_good for m in chain.lineage()):
            raise ChainViolation(CHAIN_TAMPERED, "declared known-good pointer names no known-good entry")
        chain.known_good_digest = declared_known_good
        # The baseline observation is history, not the current state: restore it from the
        # ledger instead of letting the constructor derive it from today's user data.
        recorded = blob.get("baseline_user_data_digest")
        chain.baseline_user_data_digest = str(recorded) if recorded else None
        chain.audit = [dict(row) for row in list(blob.get("audit") or [])]  # type: ignore[arg-type]
        return chain

    @classmethod
    def load(cls, path) -> "UpdateChain":
        target = Path(path)
        if not target.is_file():
            raise ChainViolation(CHAIN_TAMPERED, f"no chain ledger at {target}")
        return cls.from_dict(json.loads(target.read_text(encoding="utf-8")))


# --------------------------------------------------------------------------- #
# user-data observation
# --------------------------------------------------------------------------- #


def digest_tree(root, *, exclude: Sequence[str] = ()) -> str:
    """Canonical digest of a directory tree's paths and bytes.

    mtimes and modes are excluded deliberately: the digest of an *untouched* tree has to
    survive a rollback attempt unchanged for the assertion to mean anything, and it must
    change the moment a byte is written.
    """
    base = Path(root)
    if not base.is_dir():
        raise ChainViolation(RULE_VIOLATION, f"digest root is not a directory: {base}")
    skip = set(exclude)
    rows: list[tuple[str, str]] = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in skip)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.is_symlink():
                continue
            rows.append(
                (
                    path.relative_to(base).as_posix(),
                    "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
                )
            )
    return canonical_digest(sorted(rows))


def user_data_state(root, *, schema_version: int, now: str | None = None) -> UserDataState:
    """Observe a user-data tree as a :class:`UserDataState`."""
    return UserDataState(
        digest=digest_tree(root),
        schema_version=schema_version,
        observed_at=now or _now_utc(),
    )
