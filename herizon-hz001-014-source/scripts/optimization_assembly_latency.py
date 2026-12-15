"""Isolated source-path event-loop latency comparison; no inference or live journal."""
import asyncio
import json
from pathlib import Path
import tempfile
import time

from li.conversations import ConversationStore
from li.request_context import request_policy
from scripts.optimization_context_quality import build_messages
from server import gateway


async def measure(body, policy, asynchronous):
    gaps = []
    stop = asyncio.Event()

    async def heartbeat():
        previous = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(.01)
            now = time.monotonic()
            gaps.append(now - previous)
            previous = now

    pulse = asyncio.create_task(heartbeat())
    await asyncio.sleep(0)
    started = time.monotonic()
    owned = None
    try:
        args = (body, [{"role": "user", "content": "Summarize the retained discussion."}])
        result = (await gateway._persistent_chat_messages(*args, policy=policy) if asynchronous
                  else gateway._persistent_direct_messages(*args, policy=policy))
        messages, owned, cid, _, _ = result
        elapsed = time.monotonic() - started
        count = len(owned.messages(cid))
        await asyncio.sleep(.02)
        return {"assembly_s": elapsed, "maximum_heartbeat_gap_s": max(gaps),
                "heartbeat_samples": len(gaps), "journal_rows_after": count,
                "supplied_messages": messages}
    finally:
        stop.set()
        await pulse
        if owned is not None:
            owned.close()


async def main():
    root = Path(__file__).resolve().parents[1]
    output = root / "results/optimization_20260905/assembly_event_loop_latency.json"
    if output.exists():
        raise ValueError("refusing to replace previous evidence")
    policy = await asyncio.to_thread(request_policy,
        "hf.co/mradermacher/Qwen3.8-27B-GGUF:Qwen3.8-27B.Q2_K", 32768)
    original_path = gateway.CONVERSATIONS_PATH
    with tempfile.TemporaryDirectory(prefix="li-assembly-latency-") as folder:
        path = Path(folder) / "isolated.sqlite3"
        store = ConversationStore(path)
        try:
            conversation = store.create("Isolated latency fixture")
            text = build_messages(70, 1000)[0][-1]["content"]
            for index in range(100):
                store.append_message(conversation.id, "assistant", f"Turn {index}\n{text}", "fixture")
            gateway.CONVERSATIONS_PATH = path
            body = {"conversation_id": conversation.id}
            before = await measure(body, policy, False)
            after = await measure(body, policy, True)
            assert before["supplied_messages"] == after["supplied_messages"]
            assert before["journal_rows_after"] == after["journal_rows_after"] == 100
            receipt = {"scope": "isolated source gateway prompt assembly; no inference or installed-client acceptance",
                "estimator": policy.estimator, "turns": 100, "utf8_bytes_per_base_turn": len(text.encode()),
                "sample_count_per_path": 1, "sync_control": before, "async_candidate": after}
            output.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
            print(json.dumps({"estimator": policy.estimator,
                "sync_control": {k: v for k, v in before.items() if k != "supplied_messages"},
                "async_candidate": {k: v for k, v in after.items() if k != "supplied_messages"}}), flush=True)
        finally:
            gateway.CONVERSATIONS_PATH = original_path
            store.close()


if __name__ == "__main__":
    asyncio.run(main())
