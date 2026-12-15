from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
import time

import pytest

from li.capabilities.broker import CapabilityBroker
from li.os_assistance_protocol import Proposal, Receipt, TargetIdentity


ALLOWED = (
    "storage.mount",
    "storage.eject",
    "apps.open",
    "scope.add",
    "scope.revoke",
    "files.open",
)
NOW = datetime.now(timezone.utc)


def proposal(capability: str, *, args=None, target=None, expires=None, digest=None):
    target = target or TargetIdentity("device", "device-1", "Fixture device", "a" * 64)
    return Proposal(
        proposal_id="proposal-1",
        capability_id=capability,
        target=target,
        arguments=dict(args if args is not None else arguments(capability)),
        precondition_digest=digest or target.identity_digest,
        effect_summary="Fixture action",
        privilege="user",
        expires_at_utc=expires or (NOW + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
    )


def arguments(capability):
    if capability == "storage.mount":
        return {"filesystem": "ext4", "mount_point": None}
    if capability == "storage.eject":
        return {"filesystem_count": 1, "mounted_count": 0}
    if capability == "apps.open":
        return {}
    if capability == "scope.add":
        return {"uri": "file:///home/tester/docs"}
    if capability == "scope.revoke":
        return {}
    if capability == "files.open":
        citation = {
            "root_id": "root-1",
            "relative_path": "guide.txt",
            "generation": 1,
            "size": 10,
            "mtime_ns": 2,
            "digest": "b" * 64,
            "source_kind": "user_document",
        }
        return {"citation": json.dumps(citation), "app_id": "text-editor"}
    raise AssertionError(capability)


def receipt(p, *, state="observed", before=None, after=None, capability=None, target=None):
    return Receipt(
        capability or p.capability_id,
        target or p.target,
        {} if before is None else before,
        {"changed": True} if after is None else after,
        state,
        (),
        ("Review settings",),
    )


@pytest.mark.parametrize("capability", ALLOWED)
def test_assistance_dispatch_authorizes_before_one_effect(capability):
    calls = []
    p = proposal(capability)

    def authorize(candidate):
        calls.append(("authorize", candidate))

    def effect():
        calls.append(("effect", None))
        return receipt(p)

    broker = CapabilityBroker(assistance_authorizer=authorize)
    result = broker.dispatch_assistance(p, effect)
    assert result == receipt(p)
    assert [call[0] for call in calls] == ["authorize", "effect"]
    assert calls[0][1] is not p


def test_absent_authorizer_denies_without_effect():
    p = proposal("apps.open")
    calls = []
    broker = CapabilityBroker()
    with pytest.raises(PermissionError):
        broker.dispatch_assistance(p, lambda: calls.append(1))
    assert calls == []


@pytest.mark.parametrize("capability", ALLOWED[2:])
def test_storage_bridge_rejects_non_storage_capabilities_before_authorization(capability):
    calls = []
    broker = CapabilityBroker(assistance_authorizer=lambda _p: calls.append("auth"))
    with pytest.raises(PermissionError):
        broker.dispatch_storage(proposal(capability), lambda: calls.append("effect"))
    assert calls == []


@pytest.mark.parametrize(
    "p",
    [
        proposal("shell.exec", args={}),
        proposal("storage.mount", args={"filesystem": "ext4", "mount_point": "/etc"}),
        proposal("storage.mount", args={"filesystem": "ext4", "mount_point": None, "extra": 1}),
        proposal("storage.eject", args={"filesystem_count": True, "mounted_count": 0}),
        proposal("storage.eject", args={"filesystem_count": 2, "mounted_count": 3}),
        proposal("scope.add", args={"uri": "https://example.test/"}),
        proposal("scope.add", args={"uri": "file:relative"}),
        proposal("files.open", args={"citation": "{}", "app_id": "text-editor"}),
        proposal("apps.open", args={"argv": ["/bin/sh"]}),
        proposal("scope.revoke", args={"root": "/"}),
        proposal("apps.open", digest="c" * 64),
        proposal("apps.open", expires="2020-01-01T00:00:00Z"),
    ],
)
def test_invalid_proposals_never_reach_authorizer_or_effect(p):
    calls = []
    broker = CapabilityBroker(assistance_authorizer=lambda _p: calls.append("auth"))
    with pytest.raises((TypeError, ValueError, PermissionError)):
        broker.dispatch_assistance(p, lambda: calls.append("effect"))
    assert calls == []


def test_authorizer_mutation_is_detected_before_effect_and_does_not_mutate_caller():
    p = proposal("storage.mount")
    calls = []

    def authorize(candidate):
        candidate.arguments["filesystem"] = "vfat"

    broker = CapabilityBroker(assistance_authorizer=authorize)
    with pytest.raises((TypeError, ValueError, PermissionError)):
        broker.dispatch_assistance(p, lambda: calls.append("effect"))
    assert p.arguments["filesystem"] == "ext4"
    assert calls == []


@pytest.mark.parametrize(
    "bad_receipt",
    [
        lambda p: {"state": "observed", "success": True},
        lambda p: receipt(p, state="success"),
        lambda p: receipt(p, capability="scope.revoke"),
        lambda p: receipt(p, target=TargetIdentity("device", "other", "Other", "d" * 64)),
        lambda p: receipt(p, before={"bad": object()}),
        lambda p: receipt(p, after={"payload": "x" * 20000}),
        lambda p: Receipt(p.capability_id, p.target, {}, {}, "observed", ["not tuple"], ()),
    ],
)
def test_invalid_receipts_fail_after_exactly_one_effect(bad_receipt):
    p = proposal("apps.open")
    calls = []
    broker = CapabilityBroker(assistance_authorizer=lambda _p: None)
    with pytest.raises((TypeError, ValueError, PermissionError)):
        broker.dispatch_assistance(p, lambda: (calls.append("effect"), bad_receipt(p))[1])
    assert calls == ["effect"]


def test_effect_exception_is_propagated_without_retry():
    p = proposal("apps.open")
    calls = []
    broker = CapabilityBroker(assistance_authorizer=lambda _p: None)

    def effect():
        calls.append(1)
        raise RuntimeError("after dispatch")

    with pytest.raises(RuntimeError, match="after dispatch"):
        broker.dispatch_assistance(p, effect)
    assert calls == [1]


def test_proposal_expiring_during_authorization_never_reaches_effect():
    expiry = (datetime.now(timezone.utc) + timedelta(milliseconds=40)).isoformat().replace("+00:00", "Z")
    p = proposal("apps.open", expires=expiry)
    calls = []

    def authorize(_proposal):
        time.sleep(0.06)

    broker = CapabilityBroker(assistance_authorizer=authorize)
    with pytest.raises(PermissionError):
        broker.dispatch_assistance(p, lambda: calls.append("effect"))
    assert calls == []


def test_existing_generic_request_api_remains_default_deny():
    from li.capabilities.broker import CapabilityRequest

    broker = CapabilityBroker()
    result = broker.request(CapabilityRequest("unknown", "local-task"))
    assert result.allowed is False
