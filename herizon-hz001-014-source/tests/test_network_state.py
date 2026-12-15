"""Network state for research tools: offline/online/degraded without blocking startup."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from li.research.tools import (
    NetworkState,
    NetworkStatus,
    ResearchTools,
    DEFAULT_PROBE_TIMEOUT_S,
)


def test_research_tools_construct_without_network_probe(monkeypatch):
    """Local startup must never block on a cloud/WAN probe."""
    calls = {"n": 0}

    def boom(*_a, **_k):
        calls["n"] += 1
        raise AssertionError("probe must not run at construction")

    tools = ResearchTools(probe=boom, probe_timeout_s=0.05)
    assert tools.network_status.state is NetworkState.UNKNOWN
    assert tools.network_status.probed is False
    assert calls["n"] == 0


def test_probe_timeout_marks_offline_and_is_bounded():
    def hang(*_a, **_k):
        time.sleep(5.0)
        return True

    tools = ResearchTools(probe=hang, probe_timeout_s=0.05)
    started = time.perf_counter()
    status = tools.refresh_network_state()
    elapsed = time.perf_counter() - started
    assert status.state is NetworkState.OFFLINE
    assert status.reason == "probe_timeout"
    assert elapsed < 1.0
    assert status.probed is True


def test_successful_probe_marks_online():
    tools = ResearchTools(probe=lambda timeout_s: True, probe_timeout_s=0.2)
    status = tools.refresh_network_state()
    assert status.state is NetworkState.ONLINE
    assert status.probed is True
    assert status.reason == "reachable"


def test_partial_failure_marks_degraded():
    def partial(timeout_s: float) -> str:
        return "degraded"

    tools = ResearchTools(probe=partial, probe_timeout_s=0.2)
    status = tools.refresh_network_state()
    assert status.state is NetworkState.DEGRADED
    assert "degraded" in status.reason


def test_dns_or_connection_failure_is_offline():
    def fail(timeout_s: float):
        raise OSError("Name or service not known")

    tools = ResearchTools(probe=fail, probe_timeout_s=0.2)
    status = tools.refresh_network_state()
    assert status.state is NetworkState.OFFLINE
    assert status.reason in {"probe_error", "dns_failure", "connection_failure"}


def test_cached_state_avoids_repeated_blocking_probes():
    calls = {"n": 0}

    def once(timeout_s: float) -> bool:
        calls["n"] += 1
        return True

    tools = ResearchTools(probe=once, probe_timeout_s=0.2, cache_ttl_s=60.0)
    assert tools.refresh_network_state().state is NetworkState.ONLINE
    assert tools.refresh_network_state().state is NetworkState.ONLINE
    assert calls["n"] == 1


def test_force_refresh_bypasses_cache():
    calls = {"n": 0}

    def count(timeout_s: float) -> bool:
        calls["n"] += 1
        return True

    tools = ResearchTools(probe=count, probe_timeout_s=0.2, cache_ttl_s=60.0)
    tools.refresh_network_state()
    tools.refresh_network_state(force=True)
    assert calls["n"] == 2


def test_default_probe_timeout_is_short_and_finite():
    assert 0 < DEFAULT_PROBE_TIMEOUT_S <= 2.0


def test_offline_mode_preserves_local_interactivity(tmp_path: Path):
    """Offline network state must not prevent local document reads."""
    doc = tmp_path / "notes.md"
    doc.write_text("# Local fact\n\nThe vault is offline-capable.\n", encoding="utf-8")

    tools = ResearchTools(
        probe=lambda timeout_s: False,
        probe_timeout_s=0.05,
        approved_roots=(tmp_path,),
    )
    tools.refresh_network_state()
    assert tools.network_status.state is NetworkState.OFFLINE

    record = tools.read_local_source(doc)
    assert record.access_status == "ok"
    assert "offline-capable" in record.extract
    assert record.method == "read_local_source"


def test_network_status_is_typed_snapshot():
    status = NetworkStatus(state=NetworkState.UNKNOWN, probed=False, reason="not_probed")
    assert status.state.value == "unknown"
    assert status.as_dict()["state"] == "unknown"
    assert status.as_dict()["probed"] is False
