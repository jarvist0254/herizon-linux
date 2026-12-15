"""Small SSE encoders shared by OpenAI compatibility and generation jobs."""
from __future__ import annotations

import json
from typing import Any


def event_frame(event: dict[str, Any]) -> str:
    """Encode one ordered generation event without exposing implementation state."""
    return (f"id: {event['seq']}\n"
            f"event: {event['type']}\n"
            f"data: {json.dumps(event, separators=(',', ':'))}\n\n")


def openai_delta(req_id: str, model: str, created: int, content: str | None,
                 *, finish_reason: str | None = None) -> str:
    delta: dict[str, Any] = {"role": "assistant"} if content is not None else {}
    if content:
        delta["content"] = content
    payload = {"id": req_id, "object": "chat.completion.chunk", "created": created,
               "model": model,
               "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}
    return f"data: {json.dumps(payload)}\n\n"
