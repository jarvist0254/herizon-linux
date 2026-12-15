"""Bounded live check of the production native client; no journal writes."""
import argparse
import asyncio
import json
from pathlib import Path
import time

from farm.client import LocalClient
from li import power
from server.runtime_lease import runtime_lease


async def run(args):
    output = Path(args.output)
    if output.exists(): raise ValueError("refusing to overwrite evidence")
    root = Path(__file__).resolve().parents[1]
    async with runtime_lease(root / "state/active_model_set.json"):
        residents = await asyncio.to_thread(power._api, "/api/ps")
        if any(row.get("name") != args.model for row in residents.get("models", [])):
            raise RuntimeError("another model is resident; no implicit eviction")
        started = time.monotonic()
        receipt = {"model": args.model, "requested_context": args.context, "status": "running"}
        try:
            client = LocalClient(args.model, num_ctx=args.context, host=f"{power.host()}:11434", keep_alive="30m")
            chunks = [chunk async for chunk in client.chat_stream(
                [{"role": "user", "content": "Reply exactly: LOCAL_CONTEXT_OK"}], max_tokens=128, think=False)]
            answer = "".join((chunk.get("message") or {}).get("content", "") for chunk in chunks)
            receipt.update(status="completed", answer=answer, exact_match=answer.strip() == "LOCAL_CONTEXT_OK",
                           context_budget=chunks[-1].get("context_budget"), done=chunks[-1].get("done"))
        except BaseException as exc:
            receipt.update(status="failed", error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            receipt["wall_s"] = time.monotonic() - started
            output.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
            print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--context", type=int, required=True)
    parser.add_argument("--output", required=True)
    asyncio.run(run(parser.parse_args()))
