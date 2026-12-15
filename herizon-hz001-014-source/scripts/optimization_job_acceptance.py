"""Bounded real jobs: expired managed reload, stream, cancel and queue cancel.

No conversation ID is supplied; user journals are never used as fixtures.
Native eviction simulates expiry without deleting the managed selection receipt.
"""
import asyncio
import json
from pathlib import Path
import sqlite3
import time

from li import cli, power
from server import gateway
from server.runtime_lease import runtime_lease

ROOT = Path(__file__).resolve().parents[1]


def journal_count():
    db = sqlite3.connect((ROOT / "state/conversations.sqlite3").as_uri() + "?mode=ro", uri=True)
    try: return db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    finally: db.close()


async def main():
    output = ROOT / "results/optimization_20260905/operating_job_acceptance.json"
    if output.exists(): raise ValueError("refusing to overwrite evidence")
    receipt = {"status": "running", "scope": "real generation registry with native runtime; no conversation ID; expiry simulated by exact-tag eviction"}
    choice = cli._operator_service().current()
    if choice.route != "farm/operating:qwen38-q2-32k-reasoning-v1":
        raise ValueError("Qwen 3.8 32K must remain selected")
    controller = cli._lifecycle_controller()
    before = journal_count()
    async def start(prompt):
        response = await gateway.create_generation(gateway._GenerationRequest({"model": choice.route,
            "messages": [{"role": "user", "content": prompt}], "chat_only": True}))
        job = json.loads(response.body)["id"]
        return job, gateway.GENERATIONS.task(job)
    try:
        async with runtime_lease(gateway.RUNTIME_STATE_PATH):
            managed = controller.read_managed()
            if managed.kind != "valid" or managed.route != choice.route: raise ValueError("selection is not managed")
            if set(controller.port.resident()) - set(choice.tags): raise ValueError("foreign residency: refusing interference")
            for tag in choice.tags: await asyncio.to_thread(controller.port.unload, tag)
            if controller.port.resident(): raise ValueError("simulated expiry did not release residency")
        started = time.monotonic()
        job, task = await start("What is 2 + 2? Answer with only the number.")
        await asyncio.wait_for(task, 420)
        events = gateway.GENERATIONS.replay(job, 0)
        answer = "".join(event["data"].get("content", "") for event in events if event["type"] == "delta").strip()
        receipt["cold_job"] = {"state": gateway.GENERATIONS.state(job), "wall_s": time.monotonic()-started,
            "answer": answer, "events": events}
        if gateway.GENERATIONS.state(job) != "completed" or answer != "4":
            raise RuntimeError("cold job did not complete the arithmetic request")
        print(json.dumps({"cold_state": "completed", "wall_s": receipt["cold_job"]["wall_s"]}), flush=True)
        job, task = await start("Write a detailed 2000-word essay about Ada Lovelace, her mathematical reasoning, and the Analytical Engine.")
        deadline = time.monotonic()+120
        while time.monotonic() < deadline:
            events = gateway.GENERATIONS.replay(job, 0)
            if any(event["type"] == "delta" or event["data"].get("state") == "reasoning" for event in events): break
            if task.done(): raise RuntimeError("job ended before cancellation exercise")
            await asyncio.sleep(.05)
        else: raise RuntimeError("no native activity before cancellation deadline")
        started = time.monotonic()
        state = await gateway.GENERATIONS.cancel(job)
        receipt["active_cancel"] = {"state": state, "ack_s": time.monotonic()-started,
            "events": gateway.GENERATIONS.replay(job, 0)}
        if state != "cancelled": raise RuntimeError("active cancellation was not acknowledged")
        async with runtime_lease(gateway.RUNTIME_STATE_PATH):
            job, task = await start("This queued request must never run.")
            await asyncio.sleep(.1)
            receipt["queued_cancel"] = await gateway.GENERATIONS.cancel(job)
            if receipt["queued_cancel"] != "cancelled": raise RuntimeError("queued cancellation failed")
        receipt["journal_rows_before"] = before
        receipt["journal_rows_after"] = journal_count()
        if receipt["journal_rows_after"] != before: raise RuntimeError("journal row count changed during no-journal acceptance")
        receipt["residency_after"] = await asyncio.to_thread(power._api, "/api/ps", timeout=5)
        await asyncio.to_thread(controller.port.validate_choice, choice)
        receipt["status"] = "passed"
    except BaseException as exc:
        receipt.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        output.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        print(json.dumps({key: receipt.get(key) for key in ("status", "error", "queued_cancel", "journal_rows_before", "journal_rows_after")}), flush=True)


if __name__ == "__main__": asyncio.run(main())
