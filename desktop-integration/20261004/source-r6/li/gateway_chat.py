"""Synchronous compatibility adapter for legacy terminal conversation callers."""
import json
import urllib.request
from li import power


def chat(model: str, messages: list[dict], *, num_ctx=16384, timeout=300) -> str:
    body = {"model": model, "messages": messages, "chat_only": True, "stream": False,
            "options": {"num_ctx": num_ctx}}
    request = urllib.request.Request("http://127.0.0.1:8077/v1/chat/completions",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **power.gateway_authorization_header()})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        result = json.load(response)
    choice = result["choices"][0]
    if choice.get("finish_reason") == "length":
        raise RuntimeError("Response reached the output limit; answer is incomplete")
    content = (choice.get("message", {}).get("content") or "").strip()
    if not content:
        raise RuntimeError("Selected route returned no content")
    return content
