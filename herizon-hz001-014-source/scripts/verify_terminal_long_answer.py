"""Explicit live functional check, not a benchmark or tournament."""
import asyncio
import json
import tempfile
import time
from pathlib import Path

from li.chat_service import ChatTurnService
from li.conversations import ConversationStore


async def main():
    with tempfile.TemporaryDirectory(prefix="li-long-answer-") as directory:
        store = ConversationStore(Path(directory) / "chat.sqlite3")
        conversation = store.create("Long-answer acceptance")
        service = ChatTurnService(store, model_selector=lambda model: (model, None))
        started = time.monotonic()
        answer, first, last, usage = "", None, None, {}
        async for event in service.start(
            conversation.id,
            "Write a complete essay of at least 1000 words about Ada Lovelace. Include a conclusion. Do not stop early.",
            "hf.co/mradermacher/Qwen3.8-27B-GGUF:Qwen3.8-27B.Q2_K", 16384, Path(directory), False,
        ):
            last = event.kind
            if event.kind == "delta":
                first = first if first is not None else round(time.monotonic() - started, 2)
                answer += event.data["content"]
            if event.kind == "usage": usage = event.data
            if event.kind == "error": print(json.dumps(event.data), flush=True)
        print(json.dumps({"terminal_event": last, "words": len(answer.split()), "characters": len(answer),
                          "first_token_s": first, "wall_s": round(time.monotonic() - started, 2),
                          "usage": usage, "ending": answer[-260:]}), flush=True)
        store._conn.close()
        if last != "done" or len(answer.split()) < 1000:
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
