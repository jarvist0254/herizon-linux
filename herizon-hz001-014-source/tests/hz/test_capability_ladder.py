"""HZ-066 — capability broker volume + authority tests over the §5.5 ladder.

The load-bearing test here recomputes the broker's emitted vocabulary from source
instead of trusting the remembered list, because an allowlist that lags its producer
does not reject an unknown value — it relabels it into a plausible state.
"""
from __future__ import annotations

import glob
import os
import re

import pytest

from li.capabilities.broker import (
    ALLOWED_CAPABILITY_IDS,
    CapabilityBroker,
    CapabilityRequest,
)
from li.capabilities.hz_ladder import (
    BROKER_AVAILABILITY_VOCABULARY,
    CapabilityRegistry,
    LadderBroker,
    RegistryEntry,
    UnknownAvailability,
    fault_from_decision,
    ladder_state_for_availability,
)
from li.hz.availability import (
    NON_SUCCESS_STATES,
    TERMINAL_AVAILABILITY_STATES,
    AvailabilityState,
)
from li.hz.policy import POLICY_BEHAVIOR, PolicyClass

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_AVAIL_RE = re.compile(r"availability\s*(?::\s*str)?\s*=\s*[\"']([a-z_]+)[\"']")


def _emitted_vocabulary() -> set[str]:
    """Every ``availability`` value the broker can produce.

    Covers both call-literal form (``availability="unauthorized"``) and annotated
    default form (``availability: str = "denied"``) — scanning only the first hides a
    reachable value behind a function signature.
    """
    values: set[str] = set()
    for path in glob.glob(os.path.join(ROOT, "li", "capabilities", "*.py")):
        with open(path, encoding="utf-8", errors="ignore") as handle:
            values.update(_AVAIL_RE.findall(handle.read()))
    return values


def test_scanner_sees_both_availability_forms():
    """The drift check is only as good as the scanner — verify the scanner itself.

    On 2026-09-24 an earlier version of ``_AVAIL_RE`` matched the call-literal form but
    not ``availability: str = "denied"``, so a reachable value looked unmapped-free.
    A checker that cannot see a shape silently certifies it.
    """
    sample = "\n".join(
        (
            '    availability="unauthorized",',
            '    availability: str = "denied",',
            "    availability = 'offline',",
            "    availability=passed_through_variable,",
            '    "availability": self.availability,',
        )
    )
    assert set(_AVAIL_RE.findall(sample)) == {"unauthorized", "denied", "offline"}
    # negative control: the annotated default is the shape that was previously missed
    assert "denied" in _AVAIL_RE.findall(sample)


def test_broker_vocabulary_is_still_fully_mapped():
    emitted = _emitted_vocabulary()
    assert emitted, "scanner is broken: found no availability literals in the broker"
    unmapped = emitted - BROKER_AVAILABILITY_VOCABULARY
    assert not unmapped, f"broker emits unmapped availability values: {sorted(unmapped)}"
    stale = BROKER_AVAILABILITY_VOCABULARY - emitted
    # ``available`` is the CapabilityDecision field default and never appears as a
    # literal, so it is the one tolerated entry.
    assert stale <= {"available"}, f"vocabulary list names values nobody emits: {sorted(stale)}"


def test_deny_default_is_mapped_and_distinct_from_unauthorized():
    """The refusal ``_deny()`` falls back to must not read as a permission denial."""
    from li.capabilities.hz_ladder import _LADDER_TABLE

    default_state, default_code, _, _ = _LADDER_TABLE["denied"]
    permission_state, permission_code, _, _ = _LADDER_TABLE["unauthorized"]
    assert default_state is permission_state is AvailabilityState.DENIED
    assert default_code != permission_code
    # negative control: the two codes stay distinguishable, or an unspecified refusal
    # has been collapsed into a permission one with a different remediation path.
    assert _LADDER_TABLE["denied"][2] != _LADDER_TABLE["unauthorized"][2]


def test_every_emitted_value_lands_on_a_real_ladder_state():
    for value in sorted(BROKER_AVAILABILITY_VOCABULARY):
        assert isinstance(ladder_state_for_availability(value), AvailabilityState)


def test_unknown_availability_raises_instead_of_relabelling():
    with pytest.raises(UnknownAvailability):
        ladder_state_for_availability("available_but_sure")
    # negative control: the known value next to it does NOT raise
    assert ladder_state_for_availability("unauthorized") is AvailabilityState.DENIED


def test_no_unclassified_bucket_for_a_live_broker_decision():
    broker = CapabilityBroker()
    decision = broker.request(
        CapabilityRequest(capability_id="power.off", local_task_id="t-1")
    )
    fault = fault_from_decision(decision)
    assert fault.state is AvailabilityState.DENIED
    assert fault.code == "HZ_NOT_ALLOWLISTED"
    assert fault.allowed is False
    assert decision.allowed is False  # back-compat field is untouched
    assert fault.owner == "HEZ" and fault.next_action == "registry.register"


def test_denied_decision_keeps_the_broker_reason_verbatim():
    broker = CapabilityBroker()
    decision = broker.request(CapabilityRequest(capability_id="list_apps", local_task_id="t-2"))
    fault = fault_from_decision(decision)
    assert decision.reason in fault.reason
    assert fault.state is AvailabilityState.UNAVAILABLE
    assert fault.code == "HZ_ADAPTER_UNBOUND"


def test_terminal_states_are_exactly_three_and_none_is_success():
    assert len(TERMINAL_AVAILABILITY_STATES) == 3
    assert TERMINAL_AVAILABILITY_STATES == frozenset(
        {"UNAVAILABLE", "NEEDS_SELECTION", "DENIED"}
    )
    for state_value in TERMINAL_AVAILABILITY_STATES:
        assert state_value in NON_SUCCESS_STATES


def test_registry_discovery_is_callable_only():
    registry = CapabilityRegistry()
    entry = RegistryEntry(
        name="list_apps",
        version="1",
        platform="neutral",
        argument_schema={"target": "registered-app ref"},
        policy_class=PolicyClass.OBSERVE,
        data_classification="internal",
        required_privilege="user",
        idempotent=True,
        timeout_seconds=10,
        cancel_semantics="safe",
        observation_method="enumerate then diff",
        compensation_limit="none",
        stage="connected",
    )
    registry.register(entry, AvailabilityState.NOT_CHECKED)
    assert registry.discover() == ()
    registry._states[(entry.name, entry.version)] = AvailabilityState.AVAILABLE
    found = registry.discover()
    assert [c["capability_id"] for c in found] == ["list_apps"]
    assert found[0]["stage"] == "connected"


def test_needs_selection_carries_candidates_never_a_bare_refusal():
    registry = CapabilityRegistry()
    registry.register(
        RegistryEntry(
            name="files.open",
            version="1",
            platform="neutral",
            argument_schema={"target": "path"},
            policy_class=PolicyClass.OBSERVE,
            data_classification="private",
            required_privilege="user",
            idempotent=True,
            timeout_seconds=10,
            cancel_semantics="safe",
            observation_method="reopen and verify digest",
            compensation_limit="none",
        ),
        AvailabilityState.AVAILABLE,
    )
    registry.bind_providers("files.open", "1", ("alpha.txt", "beta.md"))
    described = registry.describe("files.open", "1")
    assert described["state"] == "NEEDS_SELECTION"
    assert described["candidates"] == ["alpha.txt", "beta.md"]
    assert described["next_action"] == "operator.select_target"


def test_registry_refuses_undeclared_policy_class():
    with pytest.raises(ValueError):
        RegistryEntry(
            name="x",
            version="1",
            platform="neutral",
            argument_schema={"target": "path"},
            policy_class="probably fine",  # type: ignore[arg-type]
            data_classification="internal",
            required_privilege="user",
            idempotent=False,
            timeout_seconds=5,
            cancel_semantics="safe",
            observation_method="observe",
            compensation_limit="none",
        )


def test_consequential_entry_must_state_compensation_limit():
    with pytest.raises(ValueError):
        RegistryEntry(
            name="mail.send",
            version="1",
            platform="neutral",
            argument_schema={"target": "draft ref"},
            policy_class=PolicyClass.CONSEQUENTIAL,
            data_classification="private",
            required_privilege="user",
            idempotent=False,
            timeout_seconds=30,
            cancel_semantics="drain",
            observation_method="provider object id",
            compensation_limit="",
        )


def test_policy_behaviour_table_is_complete_for_all_four_classes():
    assert set(POLICY_BEHAVIOR) == {c.value for c in PolicyClass}
    assert len(POLICY_BEHAVIOR) == 4


def test_ladder_broker_policy_gate_refuses_before_the_broker_runs():
    calls: list[str] = []

    def gate(entry, request):
        calls.append(entry.name)
        from li.hz.availability import CapabilityFault

        return CapabilityFault(
            state=AvailabilityState.DENIED,
            capability=entry.name,
            code="HZ_POLICY_REFUSED",
            reason="authority does not allow this effect class",
            owner="HEZ",
            next_action="authority.grant",
        )

    registry = CapabilityRegistry()
    registry.register(
        RegistryEntry(
            name="list_apps",
            version="1",
            platform="neutral",
            argument_schema={"target": "none"},
            policy_class=PolicyClass.OBSERVE,
            data_classification="internal",
            required_privilege="user",
            idempotent=True,
            timeout_seconds=5,
            cancel_semantics="safe",
            observation_method="enumerate",
            compensation_limit="none",
        ),
        AvailabilityState.AVAILABLE,
    )
    ladder = LadderBroker(CapabilityBroker(), registry, policy_gate=gate)
    decision, fault = ladder.request(
        CapabilityRequest(capability_id="list_apps", local_task_id="t-3", args={"_version": "1"})
    )
    assert calls == ["list_apps"]
    assert decision.allowed is False and fault.state is AvailabilityState.DENIED
    assert fault.code == "HZ_POLICY_REFUSED"


def test_volume_many_requests_keep_one_writer_state():
    """A volume pass must never promote a refusal, and must be deterministic per capability."""
    broker = CapabilityBroker()
    registry = CapabilityRegistry()
    ladder = LadderBroker(broker, registry)
    first_seen: dict[str, str] = {}
    for index in range(200):
        capability = sorted(ALLOWED_CAPABILITY_IDS)[index % len(ALLOWED_CAPABILITY_IDS)]
        decision, fault = ladder.request(
            CapabilityRequest(capability_id=capability, local_task_id=f"vol-{index}")
        )
        assert decision.allowed is fault.allowed
        assert fault.state.value in NON_SUCCESS_STATES, f"{capability} promoted to success"
        if capability in first_seen:
            assert first_seen[capability] == fault.code, (
                f"{capability} changed code on repeat: "
                f"{first_seen[capability]} -> {fault.code}"
            )
        else:
            first_seen[capability] = fault.code
    # negative control: the volume actually covered the unbound-adapter refusals
    assert first_seen["list_apps"] == "HZ_ADAPTER_UNBOUND"
    assert first_seen["files.open"] == "HZ_ARGUMENTS_INVALID"
    assert set(first_seen.values()) == {"HZ_ADAPTER_UNBOUND", "HZ_ARGUMENTS_INVALID"}


def test_describe_unregistered_is_not_checked_not_denied():
    registry = CapabilityRegistry()
    described = registry.describe("never.registered", "9")
    assert described["state"] == "NOT_CHECKED"
    assert described["allowed"] is False
    assert described["code"] == "HZ_CAPABILITY_UNREGISTERED"
