"""Checkpoint / resume envelope — ARCHITECTURE §7 PyRe paragraph (HZ-065).

One append-only, fsynced, identity-bound event record per state change, with a
**monotonic sequence per task**.  An interrupted run resumes without duplicating an
effect: the intent record is written *before* the effect, is never written twice for
one task, and a task left holding an uncompleted intent resumes as ``UNCERTAIN``
needing reconciliation with an observation — never a silent re-run.  That is the
same rule ``li/hz/receipt.py`` enforces for a receipt and the rule PyRe documents in
``pyre.checkpoint.TaskCheckpointStore`` (append-only, identity-bound) and
``pyre.cancellation`` (an ambiguous effect is never shortened to "done").

Storage is confined to an explicitly supplied, disposable ``root``.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from li.hz.values import canonical_digest, canonical_json
from li.resources.admission import require_disposable_root

CHECKPOINT_SCHEMA = "hz065.checkpoint/v1"
WORKLOAD_SCHEMA = "hz065.workload_identity/v1"

#: The per-task event vocabulary.  ``intent`` is written before an effect happens;
#: the three terminal kinds close a task.
EVENT_KINDS: tuple[str, ...] = ("intent", "observed", "failed", "reconciled")
TERMINAL_EVENTS: frozenset[str] = frozenset({"observed", "failed", "reconciled"})

#: What a resume answers when asked for a task's state.  A lone ``intent`` record
#: is UNCERTAIN, not "still running": the process that wrote it may be gone, and
#: nothing may assume the effect did not land.
TASK_STATES: tuple[str, ...] = ("PENDING", "UNCERTAIN", "COMPLETED", "FAILED")

#: Resume permission per state.  Only ``PENDING`` may execute an effect.
RESUME_PERMISSION: dict[str, str] = {
    "PENDING": "execute",
    "UNCERTAIN": "reconcile_only",
    "COMPLETED": "skip",
    "FAILED": "reconcile_only",
}

#: The legal per-task event histories, as data.  A task is waiting, holds an open
#: intent, failed, or is closed with evidence -- and is never re-opened by writing
#: a second terminal event over a completed one.
LEGAL_TASK_HISTORIES: tuple[tuple[str, ...], ...] = (
    ("intent",),
    ("intent", "observed"),
    ("intent", "failed"),
    ("intent", "reconciled"),
    ("intent", "failed", "reconciled"),
)

#: What may be appended after a given last event (``None`` = no records yet).
ALLOWED_NEXT_EVENTS: dict[str | None, frozenset[str]] = {
    None: frozenset({"intent"}),
    "intent": frozenset({"observed", "failed", "reconciled"}),
    "failed": frozenset({"reconciled"}),
    "observed": frozenset(),
    "reconciled": frozenset(),
}


class CheckpointConflictError(RuntimeError):
    """The durable journal contradicts the caller; nothing was appended."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def workload_digest(identity: object) -> str:
    return canonical_digest({"schema": WORKLOAD_SCHEMA, "identity": identity})


@dataclass(frozen=True)
class CheckpointRecord:
    """One durable event.  ``record_digest`` covers every other field."""

    task_id: str
    sequence: int
    event: str
    at: str
    workload: str
    index: int
    previous_digest: str | None
    effect_digest: str | None = None
    observation_ref: str | None = None
    reason: str | None = None
    schema: str = CHECKPOINT_SCHEMA

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id is required")
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or self.sequence < 1:
            raise ValueError("sequence must be an int >= 1 (monotonic per task)")
        if self.event not in EVENT_KINDS:
            raise ValueError(f"event must be one of {EVENT_KINDS}")
        if isinstance(self.index, bool) or not isinstance(self.index, int) or self.index < 0:
            raise ValueError("index must be an int >= 0")
        if self.event == "intent" and not self.effect_digest:
            raise ValueError("an intent record must carry the digest of the effect it declares")
        if self.event in TERMINAL_EVENTS - {"failed"} and not self.observation_ref:
            raise ValueError(f"{self.event} requires an observation reference")
        if self.event == "failed" and not self.reason:
            raise ValueError("a failed record must carry a reason")

    def payload(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "index": self.index,
            "task_id": self.task_id,
            "sequence": self.sequence,
            "event": self.event,
            "at": self.at,
            "workload": self.workload,
            "previous_digest": self.previous_digest,
            "effect_digest": self.effect_digest,
            "observation_ref": self.observation_ref,
            "reason": self.reason,
        }

    @property
    def record_digest(self) -> str:
        return canonical_digest(self.payload())

    def to_json_line(self) -> str:
        row = self.payload()
        row["record_digest"] = self.record_digest
        return canonical_json(row)

    @staticmethod
    def from_json_line(line: str) -> "CheckpointRecord":
        row = json.loads(line)
        row.pop("record_digest", None)
        row.pop("schema", None)
        record = CheckpointRecord(**row, schema=CHECKPOINT_SCHEMA)
        return record


@dataclass(frozen=True)
class UnitOutcome:
    """The answer to one ``run_unit`` call, including why it did not execute."""

    task_id: str
    performed: bool
    state: str
    code: str
    detail: str
    intent: CheckpointRecord | None = None
    value: object = None

    @property
    def effect_count(self) -> int:
        """How many times this call put an effect into the world: 0 or 1, never 2."""
        return 1 if self.performed else 0


class CheckpointJournal:
    """Append-only per-task journal bound to one workload identity."""

    def __init__(
        self,
        root: Path | str,
        workload_identity: object,
        *,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.root = require_disposable_root(root)
        self.directory = self.root / "checkpoints"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.events_path = self.directory / "events.jsonl"
        self.identity_path = self.directory / "workload_identity.json"
        self.workload = workload_digest(workload_identity)
        self._clock = clock
        self._bind_identity(workload_identity)

    # ---- identity ---------------------------------------------------------
    def _bind_identity(self, identity: object) -> None:
        if self.identity_path.exists():
            existing = json.loads(self.identity_path.read_text(encoding="utf-8"))
            if existing.get("workload") != self.workload:
                raise CheckpointConflictError(
                    "HZ_CHECKPOINT_IDENTITY_MISMATCH: this journal belongs to "
                    f"workload {existing.get('workload')}"
                )
            return
        payload = {
            "schema": WORKLOAD_SCHEMA,
            "workload": self.workload,
            "identity": identity,
        }
        temp = self.identity_path.with_suffix(f".{os.getpid()}.tmp")
        temp.write_text(canonical_json(payload) + "\n", encoding="utf-8", newline="\n")
        os.replace(str(temp), str(self.identity_path))

    # ---- reads ------------------------------------------------------------
    def records(self) -> tuple[CheckpointRecord, ...]:
        if not self.events_path.exists():
            return ()
        out: list[CheckpointRecord] = []
        with self.events_path.open("r", encoding="utf-8", newline="\n") as handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    record = CheckpointRecord.from_json_line(line)
                except (ValueError, TypeError, json.JSONDecodeError) as exc:
                    raise CheckpointConflictError(
                        f"HZ_CHECKPOINT_MALFORMED_LINE:{line_number}: {exc}"
                    ) from exc
                if record.workload != self.workload:
                    raise CheckpointConflictError(
                        f"HZ_CHECKPOINT_EVENT_IDENTITY_MISMATCH:{line_number}"
                    )
                out.append(record)
        return tuple(out)

    def records_for(self, task_id: str) -> tuple[CheckpointRecord, ...]:
        return tuple(r for r in self.records() if r.task_id == task_id)

    def sequences_for(self, task_id: str) -> tuple[int, ...]:
        return tuple(r.sequence for r in self.records_for(task_id))

    def state_of(self, task_id: str) -> str:
        rows = self.records_for(task_id)
        if not rows:
            return "PENDING"
        last = rows[-1]
        if last.event in ("observed", "reconciled"):
            return "COMPLETED"
        if last.event == "failed":
            return "FAILED"
        return "UNCERTAIN"

    def completed_task_ids(self) -> frozenset[str]:
        return frozenset(
            task for task in {r.task_id for r in self.records()}
            if self.state_of(task) == "COMPLETED"
        )

    def pending(self, tasks: Iterable[str]) -> list[str]:
        """Only what may legally execute: never a task with an intent on record."""
        return [task for task in tasks if RESUME_PERMISSION[self.state_of(task)] == "execute"]

    # ---- writes -----------------------------------------------------------
    def append(self, task_id: str, event: str, **fields) -> CheckpointRecord:
        if event not in EVENT_KINDS:
            raise ValueError(f"event must be one of {EVENT_KINDS}")
        rows = self.records_for(task_id)
        last_event = rows[-1].event if rows else None
        if event not in ALLOWED_NEXT_EVENTS[last_event]:
            raise CheckpointConflictError(
                f"HZ_CHECKPOINT_ILLEGAL_EVENT: {task_id} cannot go "
                f"{last_event} -> {event}; a closed task is never re-opened by a "
                "later writer"
            )
        sequence = (rows[-1].sequence + 1) if rows else 1
        previous = rows[-1].record_digest if rows else None
        index = len(self.records())
        record = CheckpointRecord(
            task_id=task_id,
            sequence=sequence,
            event=event,
            at=self._clock(),
            workload=self.workload,
            index=index,
            previous_digest=previous,
            **fields,
        )
        self._append_durable(record)
        return record

    def begin(self, task_id: str, effect_digest: str) -> tuple[CheckpointRecord, bool]:
        """Return the task's intent record, writing it only if it does not exist.

        ``(record, False)`` means "this call wrote the intent"; ``(record, True)``
        means "an intent was already on record and nothing was appended" — which is
        how a resume avoids duplicating an effect.
        """
        if not isinstance(effect_digest, str) or not effect_digest.strip():
            raise ValueError("effect_digest is required")
        existing = [r for r in self.records_for(task_id) if r.event == "intent"]
        if existing:
            if existing[0].effect_digest != effect_digest:
                raise CheckpointConflictError(
                    f"HZ_CHECKPOINT_EFFECT_CONTRADICTION: {task_id} already has an "
                    f"intent for {existing[0].effect_digest}, not {effect_digest}"
                )
            return existing[0], True
        return self.append(task_id, "intent", effect_digest=effect_digest), False

    def observe(self, task_id: str, observation_ref: str) -> CheckpointRecord:
        return self.append(task_id, "observed", observation_ref=observation_ref)

    def fail(self, task_id: str, reason: str) -> CheckpointRecord:
        return self.append(task_id, "failed", reason=reason[:300])

    def reconcile(self, task_id: str, observation_ref: str) -> CheckpointRecord:
        """Close an ``UNCERTAIN`` task with evidence, never by re-running it."""
        state = self.state_of(task_id)
        if state not in ("UNCERTAIN", "FAILED"):
            raise CheckpointConflictError(
                f"HZ_CHECKPOINT_NOT_UNCERTAIN: {task_id} is {state}; reconciliation "
                "is only for an effect whose outcome is unknown"
            )
        return self.append(task_id, "reconciled", observation_ref=observation_ref)

    def run_unit(self, task_id: str, effect: Callable[[], object], *, effect_digest: str | None = None) -> UnitOutcome:
        """Execute ``effect`` exactly once per intent, with a truthful resume.

        ``effect_digest`` names the effect content; two callers that pass different
        digests for one task id are told they contradict the durable record.
        """
        state = self.state_of(task_id)
        permission = RESUME_PERMISSION[state]
        if permission == "skip":
            return UnitOutcome(
                task_id=task_id,
                performed=False,
                state=state,
                code="HZ_CHECKPOINT_ALREADY_COMPLETED",
                detail="the effect is already on record; a resume never repeats it",
            )
        if permission == "reconcile_only":
            return UnitOutcome(
                task_id=task_id,
                performed=False,
                state=state,
                code="HZ_CHECKPOINT_EFFECT_UNCERTAIN",
                detail=(
                    "an intent is on record without an outcome; re-running would "
                    "duplicate an effect. Reconcile with an observation first."
                ),
                intent=self._intent(task_id),
            )
        digest = effect_digest if effect_digest is not None else canonical_digest(task_id)
        prior = [r for r in self.records_for(task_id) if r.event == "intent"]
        if prior and prior[0].effect_digest != digest:
            raise CheckpointConflictError(
                "HZ_CHECKPOINT_EFFECT_CONTRADICTION: task "
                f"{task_id} already has intent digest {prior[0].effect_digest}"
            )
        intent, already = self.begin(task_id, digest)
        if already:
            return UnitOutcome(
                task_id=task_id,
                performed=False,
                state=self.state_of(task_id),
                code="HZ_CHECKPOINT_INTENT_ON_RECORD",
                detail="the intent existed before this call; nothing was executed",
                intent=intent,
            )
        try:
            value = effect()
        except BaseException as exc:  # noqa: BLE001 - the failure must be durable
            self.fail(task_id, f"{type(exc).__name__}: {exc}")
            raise
        self.observe(task_id, f"evidence/checkpoint/{task_id}")
        return UnitOutcome(
            task_id=task_id,
            performed=True,
            state="COMPLETED",
            code="HZ_CHECKPOINT_EXECUTED",
            detail="one effect, one intent, one observation",
            intent=intent,
            value=value,
        )

    def _intent(self, task_id: str) -> CheckpointRecord | None:
        for row in self.records_for(task_id):
            if row.event == "intent":
                return row
        return None

    def _append_durable(self, record: CheckpointRecord) -> None:
        line = record.to_json_line() + "\n"
        with self.events_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())

    # ---- verification -----------------------------------------------------
    def verify(self) -> tuple[bool, str]:
        """Contiguity, monotonicity, one intent per task, and an intact chain."""
        rows = self.records()
        if not rows:
            return True, "EMPTY"
        seen_index: list[int] = []
        per_task: dict[str, list[CheckpointRecord]] = {}
        for row in rows:
            seen_index.append(row.index)
            per_task.setdefault(row.task_id, []).append(row)
        if seen_index != list(range(len(rows))):
            return False, "INDEX_NOT_CONTIGUOUS"
        for task_id, task_rows in per_task.items():
            sequences = [r.sequence for r in task_rows]
            if sequences != list(range(1, len(task_rows) + 1)):
                return False, f"SEQUENCE_NOT_MONOTONIC:{task_id}"
            if sum(1 for r in task_rows if r.event == "intent") != 1:
                return False, f"INTENT_NOT_UNIQUE:{task_id}"
            if task_rows[0].event != "intent":
                return False, f"INTENT_NOT_FIRST:{task_id}"
            for position, row in enumerate(task_rows):
                expected_previous = None if position == 0 else task_rows[position - 1].record_digest
                if row.previous_digest != expected_previous:
                    return False, f"LINK_MISMATCH:{task_id}"
            if tuple(r.event for r in task_rows) not in LEGAL_TASK_HISTORIES:
                return False, f"HISTORY_NOT_LEGAL:{task_id}"
        return True, "OK"


def journal_digest(journal: CheckpointJournal) -> str:
    """Digest over the exact bytes of the durable journal, for byte-identity tests."""
    path = journal.events_path
    if not path.exists():
        return canonical_digest({"events": []})
    return canonical_digest({"events": path.read_bytes().decode("utf-8").splitlines()})
