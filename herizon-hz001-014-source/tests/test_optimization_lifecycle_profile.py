import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace


def test_probe_uses_shared_lock_and_isolated_state(monkeypatch, tmp_path):
    from scripts import optimization_lifecycle_profile as probe
    from li.operator_catalog import operating_choices
    from server.runtime_lease import runtime_lease
    choice = next(item for item in operating_choices(probe.ROOT / "results") if item.number == 6)
    choice = replace(choice, tags=("isolated:test",))
    (tmp_path / "results/optimization_20260905").mkdir(parents=True)
    live = tmp_path / "state/active_model_set.json"
    residents, actions = set(), []
    class Port:
        def tournament_pids(self): return ()
        def resident(self): return tuple(residents)
        def load(self, tag, **kw): actions.append("load"); residents.add(tag)
        def unload(self, tag, **kw): actions.append("unload"); residents.discard(tag)
        def validate_choice(self, selected): assert selected == choice
    monkeypatch.setattr(probe, "ROOT", tmp_path)
    monkeypatch.setattr(probe, "LIVE_STATE", live)
    monkeypatch.setattr(probe, "operator_choices", lambda root: ())
    monkeypatch.setattr(probe, "operating_choices", lambda root: (choice,))
    monkeypatch.setattr(probe, "_PowerLifecyclePort", Port)
    monkeypatch.setattr(probe.power, "_api", lambda *a, **kw: {"models": [{"name": tag} for tag in residents]})
    monkeypatch.setattr(probe.gateway, "_resolve", lambda route: ("isolated", {}))
    monkeypatch.setattr(probe.gateway, "_resolve_recipe_for_request", lambda *a: object())
    monkeypatch.setattr(probe, "build_messages", lambda *a: ([], []))
    monkeypatch.setattr(probe, "validate_answer", lambda *a: {"passed": True})
    async def conversation(recipe, messages, emit):
        emit("status", {"state": "reasoning"})
        return SimpleNamespace(answer="isolated", stats=[])
    monkeypatch.setattr(probe, "run_conversation", conversation)
    async def exercise():
        async with runtime_lease(live):
            task = asyncio.create_task(probe.main(choice.route.removeprefix("farm/operating:")))
            await asyncio.sleep(.15)
            assert not actions and not task.done()
        await task
    asyncio.run(exercise())
    receipt = json.loads(next((tmp_path / "results/optimization_20260905").glob("*.json")).read_text())
    assert receipt["status"] == "passed"
    assert len(receipt["samples"]) == 2
    assert not residents and actions == ["load", "load", "unload"]
    assert not live.exists()
    assert not (tmp_path / "state/client_settings.json").exists()
