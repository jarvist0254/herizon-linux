"""TDD: cross-system task identity records (U26 foundation)."""
from __future__ import annotations

import pytest


def test_register_and_lookup_by_local_factory_conversation():
    from li.capabilities import TaskIdentityRecord, TaskIdentityRegistry

    registry = TaskIdentityRegistry()
    record = registry.register(
        TaskIdentityRecord(
            local_task_id="li-100",
            factory_task_id="fac-200",
            conversation_id="conv-300",
            capability_id="enumerate_displays",
        )
    )
    assert record.created_at
    assert registry.get("li-100").factory_task_id == "fac-200"
    assert registry.get_by_factory("fac-200").local_task_id == "li-100"
    assert registry.get_by_conversation("conv-300").capability_id == "enumerate_displays"
    assert "li-100" in registry
    assert len(registry) == 1


def test_duplicate_local_task_id_rejected():
    from li.capabilities import (
        TaskIdentityCollision,
        TaskIdentityRecord,
        TaskIdentityRegistry,
    )

    registry = TaskIdentityRegistry()
    registry.register(TaskIdentityRecord(local_task_id="li-1"))
    with pytest.raises(TaskIdentityCollision, match="local_task_id"):
        registry.register(TaskIdentityRecord(local_task_id="li-1"))


def test_factory_task_id_collision_rejected():
    from li.capabilities import (
        TaskIdentityCollision,
        TaskIdentityRecord,
        TaskIdentityRegistry,
    )

    registry = TaskIdentityRegistry()
    registry.register(
        TaskIdentityRecord(local_task_id="li-a", factory_task_id="shared-fac")
    )
    with pytest.raises(TaskIdentityCollision, match="factory_task_id"):
        registry.register(
            TaskIdentityRecord(local_task_id="li-b", factory_task_id="shared-fac")
        )


def test_conversation_id_collision_rejected():
    from li.capabilities import (
        TaskIdentityCollision,
        TaskIdentityRecord,
        TaskIdentityRegistry,
    )

    registry = TaskIdentityRegistry()
    registry.register(
        TaskIdentityRecord(local_task_id="li-a", conversation_id="conv-x")
    )
    with pytest.raises(TaskIdentityCollision, match="conversation_id"):
        registry.register(
            TaskIdentityRecord(local_task_id="li-b", conversation_id="conv-x")
        )


def test_empty_and_illegal_ids_rejected():
    from li.capabilities import TaskIdentityRecord, TaskIdentityValidationError

    with pytest.raises(TaskIdentityValidationError):
        TaskIdentityRecord(local_task_id="")
    with pytest.raises(TaskIdentityValidationError):
        TaskIdentityRecord(local_task_id="bad\nid")
    with pytest.raises(TaskIdentityValidationError):
        TaskIdentityRecord(local_task_id="ok", factory_task_id="  ")


def test_optional_keys_may_be_absent():
    from li.capabilities import TaskIdentityRecord, TaskIdentityRegistry

    registry = TaskIdentityRegistry()
    r1 = registry.register(TaskIdentityRecord(local_task_id="only-local"))
    r2 = registry.register(
        TaskIdentityRecord(local_task_id="with-cap", capability_id="list_apps")
    )
    assert r1.factory_task_id is None
    assert r1.conversation_id is None
    assert r2.capability_id == "list_apps"
    assert len(registry.list_records()) == 2


def test_public_dict_is_stable():
    from li.capabilities import TaskIdentityRecord

    record = TaskIdentityRecord(
        local_task_id="li-9",
        factory_task_id="fac-9",
        conversation_id="conv-9",
        capability_id="speak_local",
        created_at="2026-09-06T00:00:00Z",
    )
    public = record.to_public_dict()
    assert public == {
        "local_task_id": "li-9",
        "factory_task_id": "fac-9",
        "conversation_id": "conv-9",
        "capability_id": "speak_local",
        "created_at": "2026-09-06T00:00:00Z",
    }


def test_missing_lookup_raises_keyerror():
    from li.capabilities import TaskIdentityRegistry

    registry = TaskIdentityRegistry()
    with pytest.raises(KeyError):
        registry.get("missing")
    with pytest.raises(KeyError):
        registry.get_by_factory("missing")
    with pytest.raises(KeyError):
        registry.get_by_conversation("missing")
