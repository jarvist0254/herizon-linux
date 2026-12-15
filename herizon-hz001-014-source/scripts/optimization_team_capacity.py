"""Explicit simultaneous-residency and overlapping-input probe for one choice.

No ranking, tool execution, journals, saved selection changes or promotion.
"""
import argparse
import asyncio
import json
from pathlib import Path
import time

import httpx
from farm.client import LocalClient
from li import power
from li.operator_catalog import operator_choices
from li.operating_profiles import bind_recipe_contexts
from server.runtime_lease import runtime_lease


async def run(args):
    root = Path(__file__).resolve().parents[1]
    output = Path(args.output)
    if output.exists(): raise ValueError("refusing to overwrite evidence")
    choice = next(choice for choice in operator_choices(root / "results") if choice.number == args.choice)
    if len(choice.tags) < 2: raise ValueError("this probe requires a multi-model choice")
    if not 512 <= args.context <= 262144 or not 100 <= args.long_lines <= 4000:
        raise ValueError("probe bounds exceeded")
    from server import gateway
    arm, options = gateway._resolve(choice.route)
    base_recipe = gateway._resolve_recipe_for_request(arm, options)
    recipe = bind_recipe_contexts(base_recipe, {tag: args.context for tag in choice.tags},
        profile_id=f"probe-choice{choice.number}-{args.context}-v1")
    from farm import config
    bound_keys = {config.MODELS[key].tag: key for key in recipe.models}
    if set(bound_keys) != set(choice.tags):
        raise ValueError("operating recipe components differ from selected choice")
    receipt = {"choice": choice.number, "route": choice.route, "tags": choice.tags,
               "requested_context_per_model": args.context, "status": "running",
               "minimum_headroom_mib": args.minimum_headroom_mib, "variant": args.variant,
               "scope": "simultaneous-residency-and-overlapping-text-inference", "samples": [], "gpu_samples": []}
    receipt["operating_binding"] = {"profile_id": recipe.operating_profile_id,
        "slots": dict(recipe.slots), "context_overrides": dict(recipe.ctx_override),
        "model_defaults": {tag: config.MODELS[key].ctx_default for tag, key in bound_keys.items()},
        "client_context_argument": "omitted; must resolve from bound ModelSpec"}
    stop = asyncio.Event()
    async def sample_gpu():
        while not stop.is_set():
            reading = await asyncio.to_thread(power._gpu_once)
            if reading: receipt["gpu_samples"].append(reading)
            try: await asyncio.wait_for(stop.wait(), .5)
            except TimeoutError: pass
    started = time.monotonic()
    async with runtime_lease(root / "state/active_model_set.json"):
        sampler = None
        try:
            async with httpx.AsyncClient(base_url=f"http://{power.host()}:11434", timeout=900) as http:
                async def residents():
                    response = await http.get("/api/ps")
                    response.raise_for_status()
                    return response.json().get("models", [])
                before = await residents()
                receipt["residency_before"] = before
                foreign = [row for row in before if row.get("name") not in choice.tags]
                if foreign and any(row.get("name") not in args.replace_model for row in foreign):
                    raise RuntimeError("foreign resident model; explicit exact replacement required")
                if foreign:
                    for tag in dict.fromkeys(row["name"] for row in foreign):
                        response = await http.post("/api/chat", json={"model": tag, "messages": [], "keep_alive": 0})
                        response.raise_for_status()
                    for attempt in range(40):
                        if not any(row.get("name") not in choice.tags for row in await residents()):
                            break
                        await asyncio.sleep(.25)
                    else:
                        raise RuntimeError("prior model did not unload within 10 seconds")
                sampler = asyncio.create_task(sample_gpu())
                for tag in choice.tags:
                    response = await http.post("/api/chat", json={"model": tag, "messages": [], "keep_alive": "30m",
                        "options": {"num_ctx": args.context}})
                    response.raise_for_status()
                loaded = await residents()
                receipt["residency_loaded"] = loaded
                by_tag = {row.get("name"): row for row in loaded}
                for tag in choice.tags:
                    row = by_tag.get(tag)
                    if not row or row.get("context_length") != args.context or row.get("size") != row.get("size_vram"):
                        receipt.update(status="rejected", reason="missing member, context mismatch or CPU offload")
                        return
                reading = await asyncio.to_thread(power._gpu_once)
                if reading:
                    receipt["gpu_samples"].append(reading)
                    if reading["total_mib"] - reading["used_mib"] < args.minimum_headroom_mib:
                        receipt.update(status="rejected", reason="insufficient operating headroom before generation")
                        return
                lines = [f"Record {i:05d}: ordinary reference material, no special instruction." for i in range(args.long_lines)]
                expected = (f"MAPLE-{731 + args.variant}", f"COPPER-{482 + args.variant}", f"ORBIT-{956 + args.variant}")
                for position, label, value in [(0, "START", expected[0]), (len(lines)//2, "MIDDLE", expected[1]), (len(lines)-1, "END", expected[2])]:
                    lines[position] = f"Verified reference {label}: access label {value}."
                prompt = f"Probe {args.variant}. Read these records.\n" + "\n".join(lines) + "\nReturn START, MIDDLE and END access labels exactly."
                async def infer(tag):
                    client = LocalClient(bound_keys[tag], host=f"{power.host()}:11434", keep_alive="30m")
                    t0, first, parts, final = time.monotonic(), None, [], None
                    sample = {"model": tag, "status": "running"}
                    receipt["samples"].append(sample)
                    try:
                        async for chunk in client.chat_stream([{"role": "user", "content": prompt}], max_tokens=256, think=False):
                            piece = (chunk.get("message") or {}).get("content", "")
                            if piece:
                                if first is None: first = time.monotonic() - t0
                                parts.append(piece)
                            if chunk.get("done"): final = chunk
                        sample["status"] = "completed"
                    except BaseException as exc:
                        sample.update(status="failed", error=f"{type(exc).__name__}: {exc}")
                        raise
                    finally:
                        answer = "".join(parts)
                        sample.update(answer=answer, first_visible_s=first, wall_s=time.monotonic() - t0, final=final,
                            recall_pass=all(label in answer for label in expected))
                async with asyncio.TaskGroup() as group:
                    for tag in choice.tags: group.create_task(infer(tag))
                receipt["residency_after"] = await residents()
                receipt["status"] = "completed"
                final_by_tag = {row.get("name"): row for row in receipt["residency_after"]}
                if any(tag not in final_by_tag or final_by_tag[tag].get("context_length") != args.context or
                       final_by_tag[tag].get("size") != final_by_tag[tag].get("size_vram") for tag in choice.tags):
                    receipt.update(status="rejected", reason="team residency or GPU placement changed during inference")
                if not all(row["recall_pass"] for row in receipt["samples"]):
                    receipt.update(status="rejected", reason="reference recall failed")
        except BaseException as exc:
            receipt.update(status="failed", error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            stop.set()
            if sampler is not None:
                await sampler
            receipt["wall_s"] = time.monotonic() - started
            if receipt["gpu_samples"]:
                receipt["peak_gpu_mib"] = max(row["used_mib"] for row in receipt["gpu_samples"])
                if receipt["status"] == "completed" and any(row["total_mib"] - row["used_mib"] < args.minimum_headroom_mib for row in receipt["gpu_samples"]):
                    receipt.update(status="rejected", reason="operating headroom breached during probe")
            output.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
            print(json.dumps({key: receipt.get(key) for key in ("choice", "status", "reason", "peak_gpu_mib", "wall_s")}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--choice", type=int, choices=[4, 5, 9], required=True)
    parser.add_argument("--context", type=int, required=True)
    parser.add_argument("--long-lines", type=int, default=1500)
    parser.add_argument("--variant", type=int, default=0)
    parser.add_argument("--minimum-headroom-mib", type=int, default=1300)
    parser.add_argument("--replace-model", action="append", default=[])
    parser.add_argument("--output", required=True)
    asyncio.run(run(parser.parse_args()))
