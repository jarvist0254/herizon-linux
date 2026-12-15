"""Explicit bounded native profile acceptance; isolated state, real shared lease.

Requires empty starting residency. Does not change live settings or journals.
Uses production switch/load/validation and route resolution, then releases only
the selected managed model. Existing evidence is never overwritten.
"""
import argparse
import asyncio
from contextlib import contextmanager
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import time

from li import power
from li.cli import _PowerLifecyclePort
from li.operator_catalog import operator_choices, operating_choices
from li.operator_service import LifecycleController, OperatorService
from scripts.optimization_context_quality import build_messages, validate_answer
from server import gateway
from server.conversation_recipe import run_conversation
from server.runtime_lease import runtime_lease
from server.settings import SettingsStore

ROOT = Path(__file__).resolve().parents[1]
LIVE_STATE = ROOT / "state/active_model_set.json"


async def main(profile_id):
    output = ROOT / "results/optimization_20260905" / f"{profile_id}_lifecycle_conversation.json"
    if output.exists():
        raise ValueError("refusing to overwrite existing evidence")
    receipt = {"profile_id": profile_id, "scope": "production lifecycle and conversation with isolated settings; not installed-client acceptance",
               "status": "running", "samples": []}
    with tempfile.TemporaryDirectory(prefix="li-profile-acceptance-") as temporary:
        root = Path(temporary)
        service = OperatorService(lambda: operator_choices(ROOT / "results"),
            variants=lambda: operating_choices(ROOT / "results"),
            settings=SettingsStore(root / "settings.json", retrieval_root=ROOT))
        choice = service.resolve("farm/operating:" + profile_id)
        if choice is None:
            raise ValueError("unknown explicit operating profile")
        port = _PowerLifecyclePort()
        owner = LifecycleController(port, LIVE_STATE)
        controller = LifecycleController(port, root / "managed.json", choices=service.all_choices)
        initial = True

        @contextmanager
        def shared_exclusive():
            nonlocal initial
            with owner._exclusive():
                if initial:
                    if port.resident():
                        raise ValueError("acceptance requires empty residency; no implicit replacement")
                    initial = False
                yield

        # Only receipt location is isolated; every native mutation still takes
        # the production lock identity shared by CLI and gateway generation.
        controller._exclusive = shared_exclusive
        try:
            started = time.monotonic()
            loaded = await asyncio.to_thread(controller.switch, choice,
                commit=lambda: service.select(choice.route))
            receipt.update(load=asdict(loaded), load_wall_s=time.monotonic() - started)
            if loaded.status != "loaded" or service.current().route != choice.route:
                raise RuntimeError("profile load or exact selection was not accepted")
            receipt["selected_context"] = service.current().num_ctx
            started = time.monotonic()
            warm = await asyncio.to_thread(controller.load, choice)
            receipt.update(warm_load=asdict(warm), warm_load_wall_s=time.monotonic() - started)
            if warm.status != "loaded":
                raise RuntimeError("warm lifecycle load was not accepted")
            async with runtime_lease(LIVE_STATE):
                arm, options = gateway._resolve(choice.route)
                recipe = gateway._resolve_recipe_for_request(arm, options)
                for variant in (70, 71):
                    messages, sources = build_messages(variant, 1000)
                    events = []
                    result = await run_conversation(recipe, messages, emit=lambda kind, data: events.append(
                        {"kind": kind, "data": {key: value for key, value in data.items() if key != "content"}}))
                    receipt["samples"].append({"variant": variant, "sources": sources,
                        "answer": result.answer, "quality": validate_answer(result.answer, variant),
                        "stats": result.stats, "events": events})
                    await asyncio.to_thread(port.validate_choice, choice)
                    print(json.dumps({"variant": variant, "quality": receipt["samples"][-1]["quality"]["passed"]}), flush=True)
            receipt["status"] = "passed" if all(sample["quality"]["passed"] and
                any(event["data"].get("state") == "reasoning" for event in sample["events"])
                for sample in receipt["samples"]) else "quality_or_activity_not_accepted"
        except BaseException as exc:
            receipt.update(status="failed", error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            if not initial:
                try:
                    receipt["release"] = asdict(await asyncio.to_thread(controller.unload))
                    receipt["residency_after"] = await asyncio.to_thread(power._api, "/api/ps", timeout=5)
                    if any(row.get("name") in choice.tags for row in receipt["residency_after"]["models"]):
                        receipt["status"] = "release_not_accepted"
                except Exception as exc:
                    receipt.update(status="release_not_checked", release_error=type(exc).__name__)
            output.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
            print(json.dumps({key: receipt.get(key) for key in ("profile_id", "status", "load_wall_s", "warm_load_wall_s", "error", "release")}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    asyncio.run(main(parser.parse_args().profile))
