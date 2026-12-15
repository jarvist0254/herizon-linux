from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from li.operator_service import LifecycleController


def test_switches_serialize_across_controller_instances(tmp_path):
    entered, release, second_entered = Event(), Event(), Event()
    resident = set()
    class Port:
        def tournament_pids(self): return ()
        def resident(self): return tuple(resident)
        def unload(self, tag, **kwargs): resident.discard(tag)
        def load(self, tag, **kwargs):
            if tag == "a":
                entered.set()
                assert release.wait(3)
            else: second_entered.set()
            resident.add(tag)
    choices = tuple(SimpleNamespace(route=tag, display_name=tag, tags=(tag,), available=True, num_ctx=16384) for tag in ("a", "b"))
    controllers = [LifecycleController(Port(), tmp_path / "state.json", choices=lambda: choices) for _ in choices]
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(controllers[0].switch, choices[0])
        assert entered.wait(2)
        second = pool.submit(controllers[1].switch, choices[1])
        try: assert not second_entered.wait(.15)
        finally: release.set()
        assert first.result().status == second.result().status == "loaded"
    assert resident == {"b"}
