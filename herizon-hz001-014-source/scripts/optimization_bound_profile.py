"""Exercise a measured profile through the real conversation recipe, in isolation."""
import argparse
import asyncio
import json
from pathlib import Path
import time

from li import power
from li.operating_profiles import bind_measured_profile
from li.operating_registry import load_operating_profile, validate_operating_residency
from scripts.optimization_context_quality import build_messages, validate_answer
from server import gateway
from server.conversation_recipe import run_conversation
from server.runtime_lease import runtime_lease

ROOT = Path(__file__).resolve().parents[1]


async def main(profile_id):
    profile = load_operating_profile(profile_id)
    output = ROOT / "results/optimization_20260905" / f"{profile_id}_bound_conversation.json"
    if output.exists():
        raise ValueError("refusing to replace prior evidence")
    receipt = {"profile_id": profile_id, "scope": "real bound conversation engine; no journal or installed-client acceptance",
        "status": "running", "samples": [], "admission": []}
    async with runtime_lease(ROOT / "state/active_model_set.json"):
        try:
            tags = await asyncio.to_thread(power._api, "/api/tags", timeout=5)
            if not any(row.get("name") == profile.model and row.get("digest") == profile.digest for row in tags["models"]):
                raise ValueError("installed artifact differs from measured profile")
            residents = await asyncio.to_thread(power._api, "/api/ps", timeout=5)
            if any(row.get("name") != profile.model for row in residents["models"]):
                raise ValueError("foreign residency: refusing implicit replacement")
            started = time.monotonic()
            await asyncio.to_thread(power._api, "/api/chat", {"model": profile.model, "messages": [],
                "keep_alive": "30m", "options": {"num_ctx": profile.context_tokens}}, timeout=180)
            receipt["explicit_load_s"] = time.monotonic() - started

            def admit():
                result = validate_operating_residency(profile, power._api("/api/ps", timeout=5)["models"], power._gpu_once())
                receipt["admission"].append(result)
                return result

            arm, options = gateway._resolve(profile.base_route)
            legacy = gateway._resolve_recipe_for_request(arm, options)
            bound = bind_measured_profile(legacy, profile, live_admission=admit)
            for variant in (70, 71):
                messages, sources = build_messages(variant, 1000)
                started = time.monotonic()
                events = []
                result = await run_conversation(bound, messages, emit=lambda kind, data: events.append(
                    {"kind": kind, "data": {key: value for key, value in data.items() if key != "content"}}))
                sample = {"variant": variant, "sources": sources, "answer": result.answer,
                    "quality": validate_answer(result.answer, variant), "wall_s": time.monotonic() - started,
                    "events": events}
                receipt["samples"].append(sample)
                await asyncio.to_thread(admit)
            receipt["status"] = "passed" if all(sample["quality"]["passed"] for sample in receipt["samples"]) else "quality_not_accepted"
        except BaseException as exc:
            receipt.update(status="failed", error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            output.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
            print(json.dumps({key: receipt.get(key) for key in ("profile_id", "status", "explicit_load_s", "error")}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    asyncio.run(main(parser.parse_args().profile))
