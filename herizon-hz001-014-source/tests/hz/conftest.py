"""Shared fixtures for the HZ lane test suite (``tests/hz/``).

Owner: Qwen lane root agent.  Lane agents must not edit this file; add
area-specific helpers inside your own test module.

The suite is deliberately offline and deterministic: no gateway, no model, no GPU,
no network.  Anything that would need one is ``NOT_CHECKED``, not skipped.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.plan import EffectClass, IntentRequest, Plan, PlanStep, PrivilegeClass, Reversibility
from li.hz.policy import Authority
from li.hz.receipt import ActionReceipt, VerificationOutcome
from li.hz.values import canonical_digest

FROZEN_NOW = "2026-09-24T00:00:00+00:00"


@pytest.fixture()
def frozen_now() -> str:
    return FROZEN_NOW


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    """A real, disposable root with one readable file and one empty directory.

    Written with ``newline=""`` on purpose: ``write_text("...\\n")`` translates the
    newline to CRLF on Windows, so a test comparing the file against ``b"...\\n"`` fails
    on the platform the suite is primarily run on, and a byte-length or digest assertion
    disagrees between the Windows and Linux arms for a reason that has nothing to do
    with the contract under test.
    """
    (tmp_path / "documents").mkdir()
    with (tmp_path / "documents" / "alpha.txt").open("w", encoding="utf-8", newline="") as fh:
        fh.write("alpha contents\n")
    with (tmp_path / "documents" / "beta.md").open("w", encoding="utf-8", newline="") as fh:
        fh.write("# beta\n")
    (tmp_path / "inbox").mkdir()
    return tmp_path


@pytest.fixture()
def workspace_root(workspace: Path) -> str:
    return workspace.resolve().as_posix()


def abs_target(workspace_root: str, name: str = "documents/alpha.txt") -> str:
    return (Path(workspace_root) / name).resolve().as_posix()


@pytest.fixture()
def make_step(workspace_root: str):
    def _make(
        step_id: str = "step-01",
        *,
        capability: str = "files.open",
        effect: EffectClass = EffectClass.READ,
        privilege: PrivilegeClass = PrivilegeClass.USER,
        reversibility: Reversibility = Reversibility.REVERSIBLE,
        compensation: str | None = None,
        target: str | None = None,
        depends_on: tuple[str, ...] = (),
        postcondition: str = "window with the target title is observed",
    ) -> PlanStep:
        return PlanStep(
            step_id=step_id,
            capability=capability,
            capability_version="1",
            target=target if target is not None else abs_target(workspace_root),
            arguments={},
            privilege=privilege,
            effect=effect,
            reversibility=reversibility,
            postcondition=postcondition,
            depends_on=depends_on,
            compensation=compensation,
        )

    return _make


@pytest.fixture()
def make_request():
    def _make(objective: str = "open the alpha document", **kw) -> IntentRequest:
        return IntentRequest(
            request_id=kw.pop("request_id", "req-0001"),
            objective=objective,
            **kw,
        )

    return _make


@pytest.fixture()
def make_authority(workspace_root: str):
    def _make(
        capabilities: tuple[str, ...] = ("files.open",),
        *,
        authority_id: str = "auth-0001",
        roots: tuple[str, ...] | None = None,
        elevated: bool = False,
        standing_policy: bool = False,
        expiry: str | None = None,
        limit_effects: int | None = None,
    ) -> Authority:
        return Authority(
            authority_id=authority_id,
            task_id="task-0001",
            capabilities=frozenset(capabilities),
            allowed_roots=roots if roots is not None else (workspace_root,),
            purpose="lane test",
            expiry=expiry,
            standing_policy=standing_policy,
            elevated=elevated,
            limit_effects=limit_effects,
        )

    return _make


@pytest.fixture()
def make_receipt():
    def _make(**kw) -> ActionReceipt:
        kw.setdefault("schema_version", 1)
        kw.setdefault("task_id", "task-0001")
        kw.setdefault("action_id", "action-0001")
        kw.setdefault("capability", "files.open")
        kw.setdefault("request_digest", "sha256:" + ("a" * 64))
        kw.setdefault("effect_state", "observed")
        kw.setdefault("target_ref", "registered-file://documents/alpha.txt")
        kw.setdefault("started_at", FROZEN_NOW)
        kw.setdefault("finished_at", FROZEN_NOW)
        kw.setdefault("observation_refs", ("evidence/window-identity",))
        kw.setdefault("verification", VerificationOutcome.PASS)
        return ActionReceipt(**kw)

    return _make


@pytest.fixture()
def make_fault():
    def _make(
        state: AvailabilityState = AvailabilityState.UNAVAILABLE,
        **kw,
    ) -> CapabilityFault:
        kw.setdefault("capability", "files.open")
        kw.setdefault("code", "HZ_TEST_FAULT")
        kw.setdefault("reason", "test fixture")
        kw.setdefault("owner", "HEZ")
        kw.setdefault("next_action", "operator.review")
        if state is AvailabilityState.NEEDS_SELECTION:
            kw.setdefault("candidates", ("a", "b"))
        return CapabilityFault(state=state, **kw)

    return _make


@pytest.fixture()
def jsonl(tmp_path: Path):
    def _write(name: str, rows: list[dict]) -> Path:
        path = tmp_path / name
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            for row in rows:
                handle.write(json.dumps(row, sort_keys=True) + "\n")
        return path

    return _write


@pytest.fixture()
def no_network(monkeypatch: pytest.MonkeyPatch):
    """Hard guard: an HZ-lane test that reaches the network is a bug, not a skip.

    ``socket.getaddrinfo`` is the load-bearing patch: ``socket.create_connection``
    resolves through it unconditionally, and ``http.client`` keeps its own reference
    to ``create_connection`` from import time — so patching only
    ``socket.create_connection`` leaves ``urlopen`` wide open.  ``socket.socket.connect``
    is patched as well for a raw ``socket().connect()`` on a literal address.
    Proven live by ``tests/hz/test_hz_contracts.py::test_no_network_guard_actually_blocks``.
    """
    import socket

    def _blocked(*args, **kwargs):
        raise AssertionError("HZ lane tests must not open a network socket")

    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    return True


def digest_of(**payload) -> str:
    return canonical_digest(payload)
