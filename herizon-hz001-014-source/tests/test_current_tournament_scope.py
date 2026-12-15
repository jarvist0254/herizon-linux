from pathlib import Path

import pytest


def _profiles(hash_value="sha256:fresh"):
    return {
        "selection_manifest_hash": hash_value,
        "profiles": [
            {"id": "parallel_3x4b", "kind": "3x4b", "status": "ready",
             "slots": {"planner": "small-a", "coder": "small-b", "reviewer": "small-c"},
             "residency": "concurrent", "context": 16384},
            {"id": "single::bad", "kind": "single", "status": "excluded"},
        ],
    }


def _footprints(hash_value="sha256:fresh"):
    return {
        "selection_manifest_hash": hash_value,
        "candidates": {
            key: {"tag": f"hf.co/vendor/{key}:Q4_K_M", "resident_admitted": True,
                  "by_context": {"4096": {"static_vram_mib": 3000},
                                 "32768": {"static_vram_mib": 3600}}}
            for key in ("small-a", "small-b", "small-c")
        },
    }


def test_current_tournament_config_refuses_mixed_manifest_and_historical_output_path():
    """Fresh rows must never share a file or selection identity with the old tournament."""
    from farm.bench.current_tournament import build_tournament_config

    with pytest.raises(ValueError, match="manifest hash"):
        build_tournament_config(_profiles(), _footprints("sha256:other"),
                                output=Path("results/current_model_tournament.jsonl"))
    with pytest.raises(ValueError, match="historical"):
        build_tournament_config(_profiles(), _footprints(), output=Path("results/tournament.jsonl"))


def test_final_tournament_output_is_a_fresh_namespace():
    """The final research-inclusive tournament must not overwrite commercial smoke rows."""
    from farm.bench.current_tournament import build_tournament_config

    actual = build_tournament_config(_profiles(), _footprints(),
                                     output=Path("results/final_model_tournament.jsonl"))

    assert actual["arms"][0]["id"] == "current::parallel_3x4b"


def test_absolute_tournament_output_is_a_fresh_namespace():
    """The absolute fresh pass may use its own output namespace without reusing history."""
    from farm.bench.current_tournament import build_tournament_config

    actual = build_tournament_config(_profiles(), _footprints(),
                                     output=Path("results/absolute_model_tournament.jsonl"))

    assert actual["arms"][0]["id"] == "current::parallel_3x4b"


def test_current_tournament_config_keeps_only_ready_profiles_and_mints_profile_arms():
    """An excluded profile cannot become a runnable arm through a registry fallback."""
    from farm.bench.current_tournament import build_tournament_config

    actual = build_tournament_config(_profiles(), _footprints(),
                                     output=Path("results/current_model_tournament.jsonl"))

    assert actual["selection_manifest_hash"] == "sha256:fresh"
    assert actual["arms"] == [{
        "id": "current::parallel_3x4b",
        "profile_id": "parallel_3x4b",
        "models": ["current_0", "current_1", "current_2"],
    }]


def test_runner_collision_check_ignores_its_own_command_line():
    """The current launcher itself is not evidence of a competing live runner."""
    from scripts.run_current_model_tournament import has_other_runner

    lines = [
        "100 50 python3 scripts/run_current_model_tournament.py --smoke",
        "50 1 /bin/sh -c python3 scripts/run_current_model_tournament.py --smoke",
        "200 1 python3 -m farm.bench.runner --arms 1",
    ]
    assert has_other_runner(lines, current_pid=100) is True
    assert has_other_runner(lines[:2], current_pid=100) is False


def test_settle_gpu_retries_when_the_daemon_still_reports_a_model(monkeypatch):
    """A late Ollama unload must not leak residency into the following arm."""
    from farm import runtime
    from farm.bench import runner
    from farm.recipes import base

    state = {"loaded": [{"name": "stale-model"}]}
    stops = []

    def stop_all():
        stops.append(True)
        if len(stops) == 2:
            state["loaded"] = []

    monkeypatch.setattr(runtime, "stop_all_models", stop_all)
    monkeypatch.setattr(runtime, "loaded_models", lambda: list(state["loaded"]))
    monkeypatch.setattr(base, "wait_for_vram_release", lambda **_kw: 14000)
    monkeypatch.setattr("farm.telemetry.free_vram_mib", lambda: 14000)

    settled = runner.settle_gpu(reason="test")

    assert len(stops) == 2
    assert settled["ok"] is True
    assert settled["still_loaded"] == []


def test_settle_gpu_polls_for_delayed_daemon_roster_clearance(monkeypatch):
    """A stop acknowledged by Ollama can take several roster polls to disappear."""
    from farm import runtime
    from farm.bench import runner
    from farm.recipes import base

    calls = {"loaded": 0, "stops": 0}

    def loaded():
        calls["loaded"] += 1
        return [] if calls["loaded"] >= 4 else [{"name": "late-model"}]

    monkeypatch.setattr(runtime, "stop_all_models", lambda: calls.__setitem__("stops", calls["stops"] + 1))
    monkeypatch.setattr(runtime, "loaded_models", loaded)
    monkeypatch.setattr(base, "wait_for_vram_release", lambda **_kw: 14000)
    monkeypatch.setattr("farm.telemetry.free_vram_mib", lambda: 14000)
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)

    settled = runner.settle_gpu(reason="late-roster")

    assert settled["ok"] is True
    assert settled["still_loaded"] == []
    assert calls["stops"] == 1
    assert calls["loaded"] >= 4


def test_runner_blocks_a_cell_when_the_gpu_cannot_be_made_model_free(tmp_path, monkeypatch):
    """No profile may inherit unknown residency from the preceding profile."""
    from farm.bench import runner

    monkeypatch.setattr(runner, "settle_gpu", lambda **_kw: {
        "ok": False,
        "reason": "test",
        "error": "models remained after eviction",
        "still_loaded": ["stale-model"],
        "free_after_mib": 4000,
    })
    invoked = []
    harness = runner.Runner(
        out=tmp_path / "current.jsonl",
        repeats=1,
        contexts=[4096],
        vram_states=["dirty"],
        harness="current-harness",
        executor=lambda cell, timeout: invoked.append((cell, timeout)) or {"ok": True},
        task_timeout=lambda _task: 1,
    )

    harness.run(["25"], ["t01"], progress=lambda _line: None)

    rows = list(runner.ResultStore(tmp_path / "current.jsonl").rows())
    assert invoked == []
    assert rows[0]["status"] == runner.ST_BLOCKED
    assert "models remained after eviction" in rows[0]["reason"]


def test_recipe_timeout_grace_preserves_inner_recipe_deadline():
    """The outer executor must give the recipe guard time to persist a partial outcome."""
    from farm.bench.runner import recipe_timeout_with_grace

    assert recipe_timeout_with_grace(420) == 435
    assert recipe_timeout_with_grace(1) == 16
