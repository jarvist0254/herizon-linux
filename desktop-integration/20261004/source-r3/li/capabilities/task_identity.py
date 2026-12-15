"""Cross-system task identity records (JARVIS U26 foundation).

Links Local Intelligence ``task_id`` with optional Factory task id,
conversation id, and capability id. Collision and duplicate keys are
rejected so one logical unit of work cannot silently fork identities.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from threading import RLock
from typing import Iterable


class TaskIdentityValidationError(ValueError):
    """Raised when a task identity record is malformed."""


class TaskIdentityCollision(ValueError):
    """Raised when a new record collides with an existing key binding."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _require_nonempty_id(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TaskIdentityValidationError(f"{name} must be a non-empty string")
    text = value.strip()
    if any(ch in text for ch in ("\x00", "\n", "\r", "\t")):
        raise TaskIdentityValidationError(f"{name} contains illegal whitespace/control")
    if len(text) > 200:
        raise TaskIdentityValidationError(f"{name} exceeds maximum length")
    return text


def _optional_id(value: object | None, name: str) -> str | None:
    if value is None:
        return None
    return _require_nonempty_id(value, name)


@dataclass(frozen=True)
class TaskIdentityRecord:
    """Checked cross-system correlation for one unit of work."""

    local_task_id: str
    factory_task_id: str | None = None
    conversation_id: str | None = None
    capability_id: str | None = None
    created_at: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "local_task_id", _require_nonempty_id(self.local_task_id, "local_task_id")
        )
        object.__setattr__(
            self,
            "factory_task_id",
            _optional_id(self.factory_task_id, "factory_task_id"),
        )
        object.__setattr__(
            self,
            "conversation_id",
            _optional_id(self.conversation_id, "conversation_id"),
        )
        object.__setattr__(
            self,
            "capability_id",
            _optional_id(self.capability_id, "capability_id"),
        )
        if self.created_at is not None:
            if not isinstance(self.created_at, str) or not self.created_at.strip():
                raise TaskIdentityValidationError("created_at must be a non-empty string when set")
            object.__setattr__(self, "created_at", self.created_at.strip())

    def to_public_dict(self) -> dict[str, object]:
        return {
            "local_task_id": self.local_task_id,
            "factory_task_id": self.factory_task_id,
            "conversation_id": self.conversation_id,
            "capability_id": self.capability_id,
            "created_at": self.created_at,
        }


class TaskIdentityRegistry:
    """In-memory registry with strict uniqueness on every non-null key.

    Uniqueness rules (fail closed on collision):
    - ``local_task_id`` is unique primary key.
    - Non-null ``factory_task_id`` binds to exactly one local task.
    - Non-null ``conversation_id`` binds to exactly one local task.
    - Pair ``(local_task_id, capability_id)`` is unique when capability_id set;
      registering the same local_task_id again is always a collision.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._by_local: dict[str, TaskIdentityRecord] = {}
        self._by_factory: dict[str, str] = {}
        self._by_conversation: dict[str, str] = {}

    def register(self, record: TaskIdentityRecord) -> TaskIdentityRecord:
        if not isinstance(record, TaskIdentityRecord):
            raise TaskIdentityValidationError("record must be TaskIdentityRecord")
        stamped = (
            record
            if record.created_at is not None
            else TaskIdentityRecord(
                local_task_id=record.local_task_id,
                factory_task_id=record.factory_task_id,
                conversation_id=record.conversation_id,
                capability_id=record.capability_id,
                created_at=_now(),
            )
        )
        with self._lock:
            existing = self._by_local.get(stamped.local_task_id)
            if existing is not None:
                if existing == stamped or self._same_binding(existing, stamped):
                    raise TaskIdentityCollision(
                        f"duplicate local_task_id already registered: {stamped.local_task_id}"
                    )
                raise TaskIdentityCollision(
                    f"local_task_id collision: {stamped.local_task_id}"
                )
            if stamped.factory_task_id is not None:
                owner = self._by_factory.get(stamped.factory_task_id)
                if owner is not None and owner != stamped.local_task_id:
                    raise TaskIdentityCollision(
                        f"factory_task_id already bound to {owner}: {stamped.factory_task_id}"
                    )
            if stamped.conversation_id is not None:
                owner = self._by_conversation.get(stamped.conversation_id)
                if owner is not None and owner != stamped.local_task_id:
                    raise TaskIdentityCollision(
                        f"conversation_id already bound to {owner}: {stamped.conversation_id}"
                    )
            self._by_local[stamped.local_task_id] = stamped
            if stamped.factory_task_id is not None:
                self._by_factory[stamped.factory_task_id] = stamped.local_task_id
            if stamped.conversation_id is not None:
                self._by_conversation[stamped.conversation_id] = stamped.local_task_id
            return stamped

    @staticmethod
    def _same_binding(a: TaskIdentityRecord, b: TaskIdentityRecord) -> bool:
        return (
            a.local_task_id == b.local_task_id
            and a.factory_task_id == b.factory_task_id
            and a.conversation_id == b.conversation_id
            and a.capability_id == b.capability_id
        )

    def get(self, local_task_id: str) -> TaskIdentityRecord:
        key = _require_nonempty_id(local_task_id, "local_task_id")
        with self._lock:
            record = self._by_local.get(key)
            if record is None:
                raise KeyError(f"task identity not found: {key}")
            return record

    def get_by_factory(self, factory_task_id: str) -> TaskIdentityRecord:
        key = _require_nonempty_id(factory_task_id, "factory_task_id")
        with self._lock:
            local = self._by_factory.get(key)
            if local is None:
                raise KeyError(f"factory task identity not found: {key}")
            return self._by_local[local]

    def get_by_conversation(self, conversation_id: str) -> TaskIdentityRecord:
        key = _require_nonempty_id(conversation_id, "conversation_id")
        with self._lock:
            local = self._by_conversation.get(key)
            if local is None:
                raise KeyError(f"conversation task identity not found: {key}")
            return self._by_local[local]

    def list_records(self) -> tuple[TaskIdentityRecord, ...]:
        with self._lock:
            return tuple(self._by_local.values())

    def __len__(self) -> int:
        with self._lock:
            return len(self._by_local)

    def __contains__(self, local_task_id: object) -> bool:
        if not isinstance(local_task_id, str):
            return False
        with self._lock:
            return local_task_id in self._by_local

    def extend(self, records: Iterable[TaskIdentityRecord]) -> None:
        for record in records:
            self.register(record)
