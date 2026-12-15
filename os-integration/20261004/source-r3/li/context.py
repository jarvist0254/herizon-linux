"""Assemble bounded model context without deleting conversation history."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Callable, Iterable

from li.conversations import Checkpoint, ConversationStore, Message


@dataclass(frozen=True)
class ContextPackage:
    messages: list[dict[str, str]]
    source_ids: list[int | str]
    budget: dict[str, int]


def leading_system_message(messages: list[dict]) -> list[dict]:
    """Local chat templates require at most one system turn, at the start.

    Keep reference delimiters and relative instruction order; do not mutate
    the journal/context package or turn reference text into a user request.
    """
    systems = [message for message in messages if message.get("role") == "system"]
    if not systems:
        return list(messages)
    leading = {**systems[0], "content": "\n\n".join(str(message.get("content", "")) for message in systems)}
    return [leading, *(message for message in messages if message.get("role") != "system")]


def _tokens(text: str) -> int:
    """Legacy word estimate; operating request paths supply a model counter."""
    return max(1, len(text.split()))


def assemble(store: ConversationStore, conversation_id: str, query: str,
             context_budget: int, response_reserve: int,
             retrieve: Callable[[str], Iterable[tuple[int | str, str]]], *,
             count_tokens: Callable[[str], int] | None = None,
             evidence_budget: int | None = None) -> ContextPackage:
    if context_budget < 2 or response_reserve < 1 or response_reserve >= context_budget:
        raise ValueError("context budget must leave room for input and output")
    limit = context_budget - response_reserve
    count = count_tokens or _tokens
    if evidence_budget is not None and (type(evidence_budget) is not int or evidence_budget < 0):
        raise ValueError("evidence budget must be a non-negative token count")
    used = count(query)
    if used > limit:
        raise ValueError("query exceeds available input budget")

    selected: list[dict[str, str]] = [{"role": "user", "content": query}]
    sources: list[int | str] = []
    evidence_used = 0
    # Operating callers reserve evidence before filling remaining space with
    # recent history. This prevents a long journal from starving verified files.
    reserved: list[dict[str, str]] = []
    if evidence_budget is not None:
        for source_id, content in retrieve(query):
            if source_id in sources:
                continue
            cost = count(content)
            if used + cost > limit or evidence_used + cost > evidence_budget:
                continue
            reserved.append({"role": "system", "content": content})
            sources.append(source_id)
            used += cost
            evidence_used += cost
    # Add the newest durable turns first, but render them in chronological order.
    recent = store.recent(conversation_id, 100)
    chosen_recent: list[dict[str, str]] = []
    for message in reversed(recent):
        if message.id in sources:
            continue
        cost = count(message.content)
        if used + cost > limit:
            continue
        chosen_recent.append({"role": message.role, "content": message.content})
        sources.append(message.id)
        used += cost
    selected = list(reversed(chosen_recent)) + reserved + selected

    # Older retrieved text gets a synthetic system context entry and retains the
    # original raw-message ID for reversible provenance.
    for message_id, content in (() if evidence_budget is not None else retrieve(query)):
        if message_id in sources:
            continue
        cost = count(content)
        if used + cost > limit:
            continue
        selected.insert(-1, {"role": "system", "content": content})
        sources.append(message_id)
        used += cost
        evidence_used += cost

    return ContextPackage(messages=selected, source_ids=sources,
                          budget={"input_limit": limit, "used": used,
                                  "response_reserve": response_reserve,
                                  "evidence_used": evidence_used})


def compress_due(store: ConversationStore, conversation_id: str,
                 compressor: Callable[[list[Message]], dict],
                 threshold_tokens: int) -> Checkpoint | None:
    """Checkpoint durable source turns only; a failure leaves raw history intact."""
    messages = store.messages(conversation_id)
    if not messages or sum(_tokens(message.content) for message in messages) <= threshold_tokens:
        return None
    try:
        summary = compressor(messages)
    except Exception:  # A compressor is an optional context aid, never a data owner.
        return None
    if not isinstance(summary, dict):
        raise ValueError("compressor must return a structured summary")
    source = json.dumps(
        [{"id": message.id, "role": message.role, "content": message.content}
         for message in messages], sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return store.checkpoint(conversation_id, summary, messages[0].id, messages[-1].id,
                            "sha256:" + hashlib.sha256(source).hexdigest())
