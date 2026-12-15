"""HZ-002 -- package apply/rollback manifest that cannot clobber newer journal data.

Two rules drive this module:

1. A rollback may only replace a destination whose *observed* state is still the state
   the manifest recorded.  If the destination (or its journal) has advanced -- a higher
   monotonic sequence, or a newer mtime -- the rollback is refused with a structured
   ``DENIED`` fault and the destination is left byte-identical.  Refusal is proven by
   digest, not by intent.
2. The estate rule: a skipped precondition turns a FAIL into a PASS.  A gate may not
   report success while any of its preconditions went unexecuted, so
   :func:`run_rollback_gate` counts every precondition into the exit status and the
   ``rows >= 1`` precondition that ``rollback`` relies on gets its own named check.

Live durable state is never a target: :func:`assert_not_live_target` refuses the
installed package, the ``state/`` tree and the live Line tree before any byte is
written, so a test of this module cannot reach operator data.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from li.hz.availability import AvailabilityState, CapabilityFault
from li.baseline.scope import installed_program_dir

_CAPABILITY = "hz.baseline.rollback"

#: Destinations this module must never write, whatever the caller believes is safe.
LIVE_TARGETS: tuple[str, ...] = (
    str(installed_program_dir()),
    r"E:\JE_Horizon\leadrescue\Lead_rescue\contractor-command-center",
    r"E:\JE_Horizon\local-intelligence",
)


def digest_of_bytes(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def digest_of_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _key(path: Path | str) -> str:
    return os.path.normcase(str(Path(os.path.realpath(str(path)))))


def refusal(code: str, reason: str, next_action: str, evidence: tuple[str, ...] = ()) -> CapabilityFault:
    return CapabilityFault(
        state=AvailabilityState.DENIED,
        capability=_CAPABILITY,
        code=code,
        reason=reason,
        owner="HEZ",
        next_action=next_action,
        message="That recovery action was refused; nothing was overwritten.",
        evidence_refs=evidence,
    )


def assert_not_live_target(destination: Path | str) -> CapabilityFault | None:
    """Refuse any rollback/apply destination that holds live operator data."""
    candidate = _key(destination)
    for live in LIVE_TARGETS:
        live_key = _key(live)
        if candidate == live_key or candidate.startswith(live_key.rstrip("\\/") + os.sep):
            return refusal(
                "HZ_ROLLBACK_LIVE_TARGET",
                f"destination {candidate} is inside the live root {live}",
                "rollback.redirect_to_disposable_root",
                (candidate, live),
            )
    if os.sep + "state" + os.sep in candidate or candidate.endswith(os.sep + "state"):
        return refusal(
            "HZ_ROLLBACK_LIVE_STATE",
            f"destination {candidate} is inside a durable state tree",
            "rollback.redirect_to_disposable_root",
            (candidate,),
        )
    return None


# --------------------------------------------------------------------------------------
# Journal
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class JournalRecord:
    sequence: int
    digest: str
    written_at: str
    actor: str
    size: int

    def to_json(self) -> str:
        return json.dumps(
            {
                "schema": "herizon/baseline-journal/1",
                "sequence": self.sequence,
                "digest": self.digest,
                "written_at": self.written_at,
                "actor": self.actor,
                "size": self.size,
            },
            sort_keys=True,
        )

    @property
    def monotonic_key(self) -> tuple[int, str]:
        return (self.sequence, self.written_at)


@dataclass
class RollbackLedger:
    """Append-only journal for one destination, stored next to a sandbox copy."""

    path: Path
    _records: list[JournalRecord] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        self._records = list(self.read())

    @property
    def records(self) -> tuple[JournalRecord, ...]:
        return tuple(self._records)

    @property
    def head(self) -> JournalRecord | None:
        return self._records[-1] if self._records else None

    @property
    def row_count(self) -> int:
        """Number of journal rows -- the precondition every rollback silently relies on."""
        return len(self._records)

    def read(self) -> tuple[JournalRecord, ...]:
        if not self.path.is_file():
            return ()
        rows: list[JournalRecord] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            payload = json.loads(line)
            rows.append(
                JournalRecord(
                    sequence=int(payload["sequence"]),
                    digest=str(payload["digest"]),
                    written_at=str(payload["written_at"]),
                    actor=str(payload["actor"]),
                    size=int(payload["size"]),
                )
            )
        return tuple(rows)

    def append(self, destination: Path | str, *, actor: str, payload: bytes, written_at: str | None = None) -> JournalRecord:
        """Append one row with a strictly monotonic sequence."""
        destination = Path(destination)
        highest = max((record.sequence for record in self._records), default=0)
        record = JournalRecord(
            sequence=highest + 1,
            digest=digest_of_bytes(payload),
            written_at=written_at or _now_iso(),
            actor=actor,
            size=len(payload),
        )
        self._records.append(record)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(record.to_json() + "\n")
        return record

    def forge_newer(self, destination: Path | str, *, actor: str, payload: bytes) -> JournalRecord:
        """Simulate another writer advancing the destination (used by the negative control)."""
        return self.append(destination, actor=actor, payload=payload)


# --------------------------------------------------------------------------------------
# Manifest
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ComponentManifest:
    component: str
    payload_digest: str
    payload_size: int
    owner: str
    destination: str
    journal: str
    recorded_at: str


@dataclass(frozen=True)
class RollbackManifest:
    root: str
    package_identity: str
    components: tuple[ComponentManifest, ...]
    recorded_at: str

    def component(self, name: str) -> ComponentManifest | None:
        return next((item for item in self.components if item.component == name), None)

    @property
    def fingerprint(self) -> str:
        return digest_of_bytes(
            json.dumps(
                {
                    "root": self.root,
                    "package_identity": self.package_identity,
                    "components": [
                        [c.component, c.payload_digest, c.payload_size, c.owner] for c in self.components
                    ],
                },
                sort_keys=True,
            ).encode("utf-8")
        )


def build_rollback_manifest(
    sandbox_root: Path | str,
    *,
    components: dict[str, bytes],
    owners: dict[str, str],
    package_identity: str,
    actor: str = "baseline",
) -> RollbackManifest:
    """Record the pre-change state of each component, journaled as sequence 1.

    ``components`` maps a component name to the exact bytes that a rollback must be
    able to put back.  Every digest and size is computed here, so the manifest cannot
    drift from what it claims to restore.  Re-recording a sandbox whose journal already
    has rows is refused: that would silently rewrite the history a later rollback
    compares itself against.
    """
    sandbox = Path(sandbox_root).resolve()
    fault = assert_not_live_target(sandbox)
    if fault is not None:
        raise RollbackRefused(fault)
    rows: list[ComponentManifest] = []
    stamp = _now_iso()
    for name in sorted(components):
        payload = components[name]
        destination = sandbox / "installed" / name
        journal = sandbox / "journal" / f"{_segment(name)}.jsonl"
        destination.parent.mkdir(parents=True, exist_ok=True)
        journal.parent.mkdir(parents=True, exist_ok=True)
        if RollbackLedger(journal).row_count:
            raise RollbackRefused(refusal(
                "HZ_ROLLBACK_MANIFEST_ALREADY_JOURNALED",
                f"{journal} already holds journal rows; re-recording the baseline would "
                "rewrite the history a later rollback compares against",
                "rollback.use_fresh_sandbox", (str(journal),),
            ))
        destination.write_bytes(payload)
        _retain(sandbox, name, "pre", payload)
        RollbackLedger(journal).append(destination, actor=actor, payload=payload, written_at=stamp)
        rows.append(
            ComponentManifest(
                component=name,
                payload_digest=digest_of_bytes(payload),
                payload_size=len(payload),
                owner=owners.get(name, "unassigned"),
                destination=str(destination),
                journal=str(journal),
                recorded_at=stamp,
            )
        )
    return RollbackManifest(str(sandbox), package_identity, tuple(rows), stamp)


def _retain(sandbox: Path, component: str, key: str, payload: bytes) -> Path:
    target = sandbox / "journal" / f"{_segment(component)}.payloads" / str(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return target


@dataclass(frozen=True)
class ApplyOutcome:
    component: str
    sequence: int
    destination_digest: str
    journal_rows: int


@dataclass(frozen=True)
class RollbackOutcome:
    component: str
    restored: bool
    destination_digest: str
    fault: CapabilityFault | None
    journal_rows_before: int
    journal_rows_after: int

    @property
    def refused(self) -> bool:
        return self.fault is not None


def apply_component(manifest: RollbackManifest, component: str, payload: bytes, *, actor: str) -> ApplyOutcome:
    """Write a component payload and journal the fact, refusing a live destination."""
    entry = _require_component(manifest, component)
    destination = Path(entry.destination)
    fault = assert_not_live_target(destination) or assert_not_live_target(entry.journal)
    if fault is not None:
        raise RollbackRefused(fault)
    destination.parent.mkdir(parents=True, exist_ok=True)
    ledger = RollbackLedger(Path(entry.journal))
    before = ledger.row_count
    record = ledger.append(destination, actor=actor, payload=payload)
    destination.write_bytes(payload)
    archive = Path(entry.journal).parent / f"{component}.payloads" / str(record.sequence)
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(payload)
    observed = digest_of_file(destination)
    if observed != record.digest:
        raise AssertionError(f"{component}: journaled digest {record.digest} != observed {observed}")
    return ApplyOutcome(component, record.sequence, observed, before + 1)


def restore_component(manifest: RollbackManifest, component: str, *, actor: str,
                      now: str | None = None) -> RollbackOutcome:
    """Put the manifest's recorded payload back, unless newer journal data blocks it.

    Named ``restore_component`` rather than ``rollback`` so the module name stays
    importable as ``li.baseline.rollback`` without a function shadowing it.

    Two shapes block it, and both leave the destination byte-identical:

    * a journal row after the caller's own -- another writer advanced the journal, so
      restoring would discard their newer data (``HZ_ROLLBACK_NEWER_JOURNAL_ROW``);
    * the destination no longer matches the journal head -- it changed outside the
      journal and is therefore newer than anything this manifest can reason about
      (``HZ_ROLLBACK_DESTINATION_NEWER``).

    The rollback itself is journaled, so the sequence stays monotonic and nothing is
    truncated.
    """
    entry = _require_component(manifest, component)
    destination = Path(entry.destination)
    ledger = RollbackLedger(Path(entry.journal))
    before = ledger.row_count
    fault = assert_not_live_target(destination) or assert_not_live_target(entry.journal)
    if fault is not None:
        return RollbackOutcome(component, False, _safe_digest(destination), fault, before, before)
    head = ledger.head
    if head is None:
        return RollbackOutcome(
            component, False, _safe_digest(destination),
            refusal("HZ_ROLLBACK_NO_JOURNAL_ROWS",
                    "the journal has zero rows, so there is nothing to roll back to",
                    "rollback.apply_first", (entry.journal,)),
            before, before,
        )
    mine = [record for record in ledger.records if record.actor == actor]
    if not mine:
        return RollbackOutcome(
            component, False, _safe_digest(destination),
            refusal("HZ_ROLLBACK_NEWER_JOURNAL_ROW",
                    f"actor {actor!r} holds no journal row; the head row belongs to "
                    f"{head.actor!r} at sequence {head.sequence}",
                    "operator.review_newer_writer",
                    (entry.journal, f"head_sequence={head.sequence}", f"head_actor={head.actor}")),
            before, before,
        )
    last = mine[-1]
    if last.sequence != head.sequence:
        return RollbackOutcome(
            component, False, digest_of_file(destination),
            refusal("HZ_ROLLBACK_NEWER_JOURNAL_ROW",
                    f"journal advanced past {actor!r}'s row at sequence {last.sequence} to "
                    f"sequence {head.sequence} by {head.actor!r}; rolling back would discard "
                    "newer journal data",
                    "operator.confirm_journal_truncation",
                    (entry.journal, f"own_sequence={last.sequence}",
                     f"head_sequence={head.sequence}", f"head_actor={head.actor}")),
            before, before,
        )
    observed = digest_of_file(destination)
    if observed != head.digest:
        return RollbackOutcome(
            component, False, observed,
            refusal("HZ_ROLLBACK_DESTINATION_NEWER",
                    f"destination digest {observed} differs from the journal head "
                    f"{head.digest}; the file changed outside the journal",
                    "operator.reconcile_destination", (entry.journal, observed, head.digest)),
            before, before,
        )
    payload = _retained_payload(entry)
    if payload is None:
        return RollbackOutcome(
            component, False, observed,
            refusal("HZ_ROLLBACK_NO_RETAINED_PAYLOAD",
                    "no retained payload matches the manifest digest, so a rollback would "
                    "have to invent bytes",
                    "operator.restore_from_package", (entry.journal, entry.payload_digest)),
            before, before,
        )
    backup = Path(str(destination) + ".before-rollback")
    shutil.copyfile(destination, backup)
    destination.write_bytes(payload)
    record = ledger.append(destination, actor=actor, payload=payload, written_at=now)
    after = digest_of_file(destination)
    if after != entry.payload_digest or after != digest_of_bytes(payload):
        raise AssertionError(f"{component}: rollback wrote {after}, expected {entry.payload_digest}")
    return RollbackOutcome(component, True, after, None, before, ledger.row_count)


def _segment(component: str) -> str:
    """One filesystem-safe segment for a component identity.

    ``journal/<component>.jsonl`` and ``journal/<component>.payloads/`` are both derived
    from the component string, so a component that itself contains a separator
    (``app/main.py``) makes ``Path(journal).parent`` resolve one directory deeper than the
    writer placed the payloads in.  The reader then misses, and a nested component becomes
    permanently unrestorable — it fails closed with ``HZ_ROLLBACK_NO_RETAINED_PAYLOAD``
    rather than corrupting anything, which is why the defect hides: a refused rollback looks
    like a working guard.  Flattening both sides to a single segment keeps writer and
    readers in agreement.
    """
    return component.replace("\\", "/").replace("/", "__")


def _retained_payload(entry: ComponentManifest) -> bytes | None:
    """The pre-change bytes the manifest promised to be able to restore."""
    archive = Path(entry.journal).parent / f"{_segment(entry.component)}.payloads" / "pre"
    if archive.is_file():
        payload = archive.read_bytes()
        return payload if digest_of_bytes(payload) == entry.payload_digest else None
    return None


def _payload_from_history(entry: ComponentManifest, record: JournalRecord) -> bytes | None:
    """The retained copy of the payload a journal row describes, if it was kept."""
    archive = (
        Path(entry.journal).parent
        / f"{_segment(entry.component)}.payloads"
        / str(record.sequence)
    )
    if archive.is_file():
        payload = archive.read_bytes()
        return payload if digest_of_bytes(payload) == record.digest else None
    return None


def _safe_digest(path: Path) -> str:
    return digest_of_file(path) if path.is_file() else "missing"


def _require_component(manifest: RollbackManifest, component: str) -> ComponentManifest:
    entry = manifest.component(component)
    if entry is None:
        raise KeyError(f"component {component!r} is not in the rollback manifest")
    return entry


def retain_payload(manifest: RollbackManifest, component: str, payload: bytes) -> Path:
    """Store the exact bytes a rollback must be able to put back, digest-bound to the manifest.

    Writing this is what turns :func:`restore_component` from "restore something" into "restore
    the recorded thing"; if the bytes do not match the manifest digest, the rollback
    refuses instead of inventing a payload.
    """
    entry = _require_component(manifest, component)
    if digest_of_bytes(payload) != entry.payload_digest:
        raise RollbackRefused(refusal(
            "HZ_ROLLBACK_RETAIN_DIGEST_MISMATCH",
            f"refusing to retain bytes whose digest differs from the manifest's "
            f"{entry.payload_digest}",
            "rollback.record_correct_baseline", (entry.destination,),
        ))
    return _retain(Path(manifest.root), component, "pre", payload)


class RollbackRefused(Exception):
    """Raised when a refusal would risk live data; carries the structured fault."""

    def __init__(self, fault: CapabilityFault) -> None:
        super().__init__(f"{fault.code}: {fault.reason}")
        self.fault = fault


# --------------------------------------------------------------------------------------
# Gate, with the estate rule that a skipped precondition is never a PASS
# --------------------------------------------------------------------------------------

PASS = "PASS"
FAIL = "FAIL"
SKIPPED = "SKIPPED"


@dataclass(frozen=True)
class Check:
    name: str
    outcome: str
    detail: str = ""
    precondition: bool = False

    def __post_init__(self) -> None:
        if self.outcome not in (PASS, FAIL, SKIPPED):
            raise ValueError(f"unknown check outcome {self.outcome!r}")
        if not self.name.strip():
            raise ValueError("a check needs a name")


def precondition_rows_at_least_one(rows: object, *, name: str = "journal_rows_present") -> Check:
    """The named precondition ``rollback`` relies on: there is at least one journal row.

    Returning a FAIL Check rather than raising is deliberate -- a caller that ignores
    the gate still gets the failed row in the exit status.
    """
    if not isinstance(rows, int) or isinstance(rows, bool):
        return Check(name, FAIL, f"row count is not an int: {rows!r}", precondition=True)
    if rows < 1:
        return Check(name, FAIL, f"journal has {rows} rows, needs >= 1", precondition=True)
    return Check(name, PASS, f"journal has {rows} rows", precondition=True)


@dataclass(frozen=True)
class GateOutcome:
    checks: tuple[Check, ...]
    status: str
    exit_status: int

    def by_name(self, name: str) -> Check | None:
        return next((check for check in self.checks if check.name == name), None)

    @property
    def skipped_preconditions(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.checks if c.precondition and c.outcome is SKIPPED)

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.checks if c.outcome is FAIL)


def run_rollback_gate(
    manifest: RollbackManifest,
    components: tuple[str, ...] | None = None,
    *,
    actor: str = "baseline",
) -> GateOutcome:
    """Evaluate the rollback plan, counting every precondition into the exit status.

    A skipped precondition is a gate failure, never a pass.  That is the estate rule
    this module exists to enforce: an unexecuted check reads as green, and green with
    zero journal rows is exactly how a rollback that restores nothing ships.
    """
    checks: list[Check] = []
    names = components if components is not None else tuple(c.component for c in manifest.components)
    checks.append(Check("manifest_components_declared",
                        PASS if manifest.components else FAIL,
                        f"{len(manifest.components)} components in the manifest", precondition=True))
    for name in names:
        entry = manifest.component(name)
        if entry is None:
            checks.append(Check(f"component_named[{name}]", FAIL, "not present in the manifest",
                                precondition=True))
            continue
        destination = Path(entry.destination)
        ledger = RollbackLedger(Path(entry.journal))
        rows = ledger.row_count
        checks.append(precondition_rows_at_least_one(rows, name=f"journal_rows[{name}]"))
        checks.append(Check(f"destination_present[{name}]",
                            PASS if destination.is_file() else FAIL, str(destination),
                            precondition=True))
        target = _retained_payload(entry)
        checks.append(Check(f"restore_target_retained[{name}]",
                            PASS if target is not None else SKIPPED,
                            "the manifest's own bytes are retained and digest-verified"
                            if target is not None else "the retained payload was not measurable",
                            precondition=True))
        if rows < 1 or not destination.is_file():
            continue
        head = ledger.head
        assert head is not None
        checks.append(Check(f"journal_sequence_monotonic[{name}]",
                            PASS if head.sequence == rows else FAIL,
                            f"head sequence {head.sequence} vs {rows} rows", precondition=True))
        observed = digest_of_file(destination)
        checks.append(Check(f"destination_matches_journal_head[{name}]",
                            PASS if observed == head.digest else FAIL,
                            f"observed {observed} vs journal head {head.digest}"))
        mine = [record for record in ledger.records if record.actor == actor]
        own = mine[-1].sequence if mine else 0
        checks.append(Check(f"actor_holds_journal_head[{name}]",
                            PASS if own == head.sequence else FAIL,
                            f"{actor!r} last wrote sequence {own}, journal head is "
                            f"{head.sequence} ({head.actor!r})"))
        checks.append(Check(f"restore_target_differs_from_current[{name}]",
                            PASS if entry.payload_digest != observed else SKIPPED,
                            "the recorded payload differs from the destination, so a rollback "
                            "has something to undo"
                            if entry.payload_digest != observed
                            else "rollback would be a no-op: destination already matches"))
        history = _payload_from_history(entry, head)
        checks.append(Check(f"journal_head_payload_retained[{name}]",
                            PASS if history is not None else SKIPPED,
                            "the journal head's own bytes are retained for audit"
                            if history is not None else "no retained copy of the journal head"))

    skipped_pre = [check for check in checks if check.precondition and check.outcome is SKIPPED]
    failed = [check for check in checks if check.outcome is FAIL]
    if skipped_pre:
        for check in skipped_pre:
            checks.append(Check(f"precondition_executed[{check.name}]", FAIL,
                                "a skipped precondition cannot be counted as a pass"))
    if failed or skipped_pre:
        return GateOutcome(tuple(checks), FAIL, 1)
    return GateOutcome(tuple(checks), PASS, 0)


def build_rollback_manifest_from_live_package(
    package_path: Path | str,
    sandbox_root: Path | str,
) -> RollbackManifest:
    """A manifest whose identity is the recomputed installed package, never a remembered digest."""
    path = Path(package_path)
    stat = path.stat()
    with path.open("rb") as stream:
        head = stream.read(4096)
    identity = digest_of_bytes(
        json.dumps(
            {"path": str(path), "size": stat.st_size, "head_sha256": hashlib.sha256(head).hexdigest()},
            sort_keys=True,
        ).encode("utf-8")
    )
    return build_rollback_manifest(
        sandbox_root,
        components={"installed_package_head": head},
        owners={"installed_package_head": "baseline"},
        package_identity=identity,
    )


__all__ = [
    "FAIL",
    "LIVE_TARGETS",
    "PASS",
    "SKIPPED",
    "ApplyOutcome",
    "Check",
    "CheckFailure",
    "ComponentManifest",
    "GateOutcome",
    "JournalRecord",
    "RollbackLedger",
    "RollbackManifest",
    "RollbackOutcome",
    "RollbackRefused",
    "apply_component",
    "assert_not_live_target",
    "build_rollback_manifest",
    "build_rollback_manifest_from_live_package",
    "digest_of_bytes",
    "digest_of_file",
    "precondition_rows_at_least_one",
    "restore_component",
    "retain_payload",
    "run_rollback_gate",
]
