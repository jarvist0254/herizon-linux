"""Explicit, single-model capacity evidence; never a ranking/tournament runner.

Uses the application's runtime lease, writes no user journals, and refuses to
evict another resident tag. Context promotion is deliberately not performed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import time

import httpx

from li import power
from server.runtime_lease import runtime_lease


async def measure(args):
    root = Path(__file__).resolve().parents[1]
    output = Path(args.output)
    if output.exists():
        raise ValueError("refusing to overwrite capacity evidence")
    rows = []
    async with runtime_lease(root / "state/active_model_set.json"):
        async with httpx.AsyncClient(base_url=f"http://{power.host()}:11434", timeout=httpx.Timeout(900, connect=10)) as client:
            resident = (await client.get("/api/ps")).json().get("models", [])
            foreign = [item for item in resident if item.get("name") != args.model]
            if foreign and args.replace_model and all(item.get("name") == args.replace_model for item in foreign):
                response = await client.post("/api/chat", json={"model": args.replace_model, "messages": [], "keep_alive": 0})
                response.raise_for_status()
                resident = (await client.get("/api/ps")).json().get("models", [])
            if any(item.get("name") != args.model for item in resident):
                raise RuntimeError("another model is resident; use explicit lifecycle switching before measuring")
            for sample in range(args.samples):
                prompt = "Write a Python clamp(value, lower, upper) function. Raise ValueError for reversed bounds. Include three assert examples. Return code only."
                if args.long_lines:
                    lines = [f"Record {i:05d}: ordinary reference material, no special instruction." for i in range(args.long_lines)]
                    for position, label, value in [(0, "START", "MAPLE-731"), (len(lines)//2, "MIDDLE", "COPPER-482"), (len(lines)-1, "END", "ORBIT-956")]:
                        lines[position] = f"Verified reference {label}: access label {value}."
                    prompt = "Read these reference records and retain the three access labels.\n" + "\n".join(lines) + "\nReturn the START, MIDDLE and END access labels exactly, then explain in one sentence why evidence must be checked against live files."
                request = {"model": args.model, "stream": True, "think": False,
                           "messages": [{"role": "user", "content": prompt}], "keep_alive": "30m",
                           "options": {"num_ctx": args.context, "num_predict": 512, "temperature": 0, "seed": 73}}
                row = {"model": args.model, "requested_context": args.context, "sample": sample+1,
                       "prompt_utf8_bytes": len(prompt.encode()), "long_lines": args.long_lines,
                       "output_allowance": 512, "residency_before": (await client.get("/api/ps")).json(),
                       "status": "running", "total_gpu_peak_mib": None}
                rows.append(row)
                output.write_text(json.dumps(rows, indent=2), encoding="utf-8")
                started, first, pieces, final = time.monotonic(), None, [], None
                stop = asyncio.Event()
                async def sample_gpu():
                    while not stop.is_set():
                        reading = await asyncio.to_thread(power._gpu_once)
                        if reading:
                            row.setdefault("gpu_samples", []).append(reading)
                        try: await asyncio.wait_for(stop.wait(), .5)
                        except TimeoutError: pass
                sampler = asyncio.create_task(sample_gpu())
                try:
                    async with client.stream("POST", "/api/chat", json=request) as response:
                        if response.status_code != 200:
                            raise RuntimeError(f"runtime HTTP {response.status_code}: {(await response.aread()).decode()[:500]}")
                        async for line in response.aiter_lines():
                            if not line: continue
                            part = json.loads(line)
                            if part.get("error"): raise RuntimeError(str(part["error"]))
                            piece = (part.get("message") or {}).get("content", "")
                            if piece:
                                if first is None: first = time.monotonic()-started
                                pieces.append(piece)
                            if part.get("done"): final = part
                    answer = "".join(pieces)
                    if not final or final.get("done_reason") == "length":
                        raise RuntimeError("missing or incomplete final response")
                    row.update(status="completed", answer=answer, first_visible_s=first,
                               wall_s=time.monotonic()-started,
                               final={key: value for key, value in final.items() if key != "message"},
                               residency_after=(await client.get("/api/ps")).json())
                    if args.long_lines:
                        row["recall_pass"] = all(value in answer for value in ("MAPLE-731", "COPPER-482", "ORBIT-956"))
                    print(json.dumps({key: row.get(key) for key in ("model", "requested_context", "sample", "status", "first_visible_s", "wall_s", "recall_pass")}), flush=True)
                except BaseException as exc:
                    row.update(status="failed", error=f"{type(exc).__name__}: {exc}", wall_s=time.monotonic()-started)
                    raise
                finally:
                    stop.set()
                    await sampler
                    output.write_text(json.dumps(rows, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--context", type=int, required=True)
    parser.add_argument("--samples", type=int, default=2)
    parser.add_argument("--long-lines", type=int, default=0)
    parser.add_argument("--output", required=True)
    parser.add_argument("--replace-model", help="Explicit prior measurement tag to unload under the lease; no wildcard")
    options = parser.parse_args()
    if not 512 <= options.context <= 262144 or not 1 <= options.samples <= 3 or not 0 <= options.long_lines <= 16000:
        parser.error("out-of-bounds measurement request")
    asyncio.run(measure(options))
