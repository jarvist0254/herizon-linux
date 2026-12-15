"""Safe translation of OpenAI-style text/image input to native Ollama messages."""
from __future__ import annotations

import base64
from typing import Any


def _data_url_payload(url: str) -> str:
    prefix, separator, encoded = str(url).partition(",")
    if not separator or not prefix.startswith("data:image/") or ";base64" not in prefix:
        raise ValueError("image input must be a pasted base64 data URL")
    try:
        base64.b64decode(encoded, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("image input is not valid base64") from exc
    return encoded


def normalize_messages(messages: list[dict[str, Any]], attachment_images: list[str] | None = None) -> tuple[list[dict[str, Any]], bool]:
    """Return native messages and whether any image was supplied.

    Remote URLs, files, and untyped objects are refused rather than fetched or
    rendered. Ollama receives only the base64 payload in its `images` field.
    """
    normalized: list[dict[str, Any]] = []
    has_image = False
    for raw in messages:
        if not isinstance(raw, dict):
            raise ValueError("message must be an object")
        role = str(raw.get("role") or "user")
        content = raw.get("content", "")
        if isinstance(content, str):
            normalized.append({"role": role, "content": content})
            continue
        if not isinstance(content, list):
            raise ValueError("message content must be text or typed content parts")
        text: list[str] = []
        images: list[str] = []
        for part in content:
            if not isinstance(part, dict):
                raise ValueError("message content part must be an object")
            if part.get("type") == "text":
                text.append(str(part.get("text") or ""))
            elif part.get("type") == "image_url":
                image = part.get("image_url")
                url = image.get("url") if isinstance(image, dict) else None
                images.append(_data_url_payload(str(url or "")))
                has_image = True
            else:
                raise ValueError("unsupported message content part")
        message: dict[str, Any] = {"role": role, "content": "\n".join(text)}
        if images:
            message["images"] = images
        normalized.append(message)
    if attachment_images:
        for message in reversed(normalized):
            if message["role"] == "user":
                message["images"] = list(message.get("images", [])) + list(attachment_images)
                has_image = True
                break
        else:
            raise ValueError("durable images require a user message")
    return normalized, has_image
