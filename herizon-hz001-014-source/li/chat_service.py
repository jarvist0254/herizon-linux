"""Shared, cancellable streaming turns for native Local Intelligence clients."""
from __future__ import annotations

import asyncio
import json
import re
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator, Awaitable, Callable

from li.context import assemble
from li.conversations import ConversationStore


@dataclass(frozen=True)
class ChatEvent:
    seq: int
    kind: str
    data: dict
    actual_model: str


StreamFactory = Callable[[list[dict[str, str]], str, int], AsyncIterator[dict]]
ModelSelector = Callable[[str], tuple[str, str | None]]

_SAFE_ROUTE = re.compile(r"(?:farm/[A-Za-z0-9_.:-]{1,160}|ollama:[A-Za-z0-9_.:-]{1,160})\Z")
_SAFE_TEXT = re.compile(r"[A-Za-z0-9_.: -]{1,160}\Z")
_SENSITIVE = re.compile(r"(?:token|secret|password|credential|api[_-]?key|\.env|\.ssh)", re.IGNORECASE)
MAX_STREAM_SOURCES = 64


def _safe_text(value: object) -> str | None:
    return value if isinstance(value, str) and _SAFE_TEXT.fullmatch(value) and not _SENSITIVE.search(value) else None


def _safe_route(value: object) -> str | None:
    return value if isinstance(value, str) and _SAFE_ROUTE.fullmatch(value) else None


def _safe_relative(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 300 or _SENSITIVE.search(value):
        return None
    path = Path(value)
    if path.is_absolute() or value.startswith(("/", "\\")) or ".." in value.replace("\\", "/").split("/") or not value.strip():
        return None
    return value if re.fullmatch(r"[A-Za-z0-9_./-]{1,300}", value) else None


def _safe_usage(value: object) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    return {key: item for key, item in value.items()
            if key in {"prompt_tokens", "completion_tokens", "total_tokens"}
            and isinstance(item, int) and not isinstance(item, bool) and 0 <= item <= 10_000_000}


def _safe_sources(value: object) -> list[dict[str, str]]:
    rows, seen = [], set()
    for source in (value if isinstance(value, list) else ())[:MAX_STREAM_SOURCES]:
        if not isinstance(source, dict):
            continue
        label, kind, source_id = _safe_text(source.get("label")), _safe_text(source.get("kind")), _safe_text(source.get("id"))
        key = (label, kind, source_id)
        if label and kind and source_id and key not in seen:
            seen.add(key); rows.append({"label": label, "kind": kind, "id": source_id})
    return rows


def _safe_diff(value: object) -> dict | None:
    if not isinstance(value, dict): return None
    status = _safe_text(value.get("status"))
    files = [path for path in (_safe_relative(item) for item in value.get("files", ()) if isinstance(value.get("files"), list)) if path][:16]
    counts = {key: item for key, item in value.items() if key in {"added", "removed", "changed"} and isinstance(item, int) and not isinstance(item, bool) and 0 <= item <= 100000}
    return {"status": status, "files": files, **counts} if status and (files or counts) else None


def _safe_metadata(item: dict, expected_conversation_id: str | None = None) -> dict | None:
    """Fail closed on gateway facts that are not safe structured provenance."""
    farm = item.get("farm")
    if not isinstance(farm, dict):
        return None
    route_info = farm.get("route")
    route_info = route_info if isinstance(route_info, dict) else {}
    route = _safe_route(route_info.get("selected_route"))
    label = _safe_text(route_info.get("selected_name"))
    sources = _safe_sources(farm.get("retrieval_sources"))
    touched = [path for path in (_safe_relative(value) for value in farm.get("touched", ()) if isinstance(farm.get("touched"), list)) if path][:32]
    checkpoint = _safe_text(farm.get("checkpoint"))
    verification = _safe_text(farm.get("tdr"))
    diff = _safe_diff(farm.get("diff"))
    project = farm.get("project")
    safe_project = ({"id": _safe_text(project.get("id")), "name": _safe_text(project.get("name"))}
                    if isinstance(project, dict) and _safe_text(project.get("id")) and _safe_text(project.get("name")) else None)
    retrieval = farm.get("retrieval")
    safe_retrieval = ({"status": _safe_text(retrieval.get("status")), "source_count": retrieval.get("source_count")}
                      if isinstance(retrieval, dict) and _safe_text(retrieval.get("status")) and isinstance(retrieval.get("source_count"), int) and 0 <= retrieval["source_count"] <= 64 else None)
    conversation = farm.get("conversation_id")
    safe_conversation = conversation if isinstance(conversation, str) and conversation == expected_conversation_id else "NOT_CHECKED"
    result = {"usage": _safe_usage(item.get("usage")), "sources": sources, "touched": touched,
              "checkpoint": checkpoint, "diff": diff, "verification": verification,
              "project": safe_project, "retrieval": safe_retrieval, "conversation_id": safe_conversation}
    if route and label:
        result["route"] = route
        result["display_name"] = label
    if not (result["usage"] or sources or touched or checkpoint or verification or route or diff or safe_project or safe_retrieval):
        return None
    return result


class ChatTurnService:
    """Own one terminal generation and commit only complete assistant turns."""

    def __init__(self, store: ConversationStore, *, stream_factory: StreamFactory | None = None,
                 model_selector: ModelSelector | None = None):
        self.store = store
        self._stream_factory = stream_factory
        self._model_selector = model_selector or self._cooperative_model
        self._cancelled = asyncio.Event()
        self._active_stream: AsyncIterator[dict] | None = None
        self._running = False
        self._gateway_job_id: str | None = None
        self._gateway_cancel_task: asyncio.Task | None = None

    @staticmethod
    def _cooperative_model(model: str) -> tuple[str, str | None]:
        from li.cli import _cooperative_model
        return _cooperative_model(model)

    async def _ollama_stream(self, messages: list[dict[str, str]], model: str,
                             num_ctx: int) -> AsyncIterator[dict]:
        import httpx
        from li import power

        tag = model.removeprefix("ollama:")
        from li.context import leading_system_message
        body = {"model": tag, "stream": True, "think": False, "messages": leading_system_message(messages),
                "options": {"temperature": 0.2, "num_predict": max(32, min(4096, num_ctx // 4)), "num_ctx": num_ctx}}
        timeout = httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", f"http://{power.host()}:11434/api/chat", json=body) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    payload = json.loads(line)
                    content = ((payload.get("message") or {}).get("content") or "")
                    if content:
                        yield {"type": "delta", "content": content}
                    if payload.get("done"):
                        yield {"type": "usage", "prompt_tokens": payload.get("prompt_eval_count", 0),
                               "completion_tokens": payload.get("eval_count", 0),
                               "total_tokens": payload.get("prompt_eval_count", 0) + payload.get("eval_count", 0)}
                        yield {"type": "done", "finish_reason": payload.get("done_reason", "stop")}

    async def _gateway_stream(self, messages: list[dict[str, str]], model: str,
                              num_ctx: int, root: Path) -> AsyncIterator[dict]:
        """Stream a curated farm recipe through the authenticated loopback gateway."""
        import httpx
        from li import power

        headers = {"Accept": "text/event-stream", **power.gateway_authorization_header()}
        if "Authorization" not in headers:
            raise RuntimeError("local gateway credential is unavailable")
        body = {"model": model, "stream": True, "messages": messages, "chat_only": True,
                "options": {"num_ctx": num_ctx}, "metadata": {"workspace": str(root), "terminal_root": str(root)}}
        conversation_id = getattr(self, "_terminal_conversation_id", None)
        if conversation_id is not None:
            body["conversation_id"] = conversation_id
        body["qrag_retrieval"] = getattr(self, "_terminal_retrieval", False)
        timeout = httpx.Timeout(connect=10.0, read=900.0, write=30.0, pool=10.0)
        emitted_done = False
        event_name = ""
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream(
                "POST", "http://127.0.0.1:8077/v1/chat/completions",
                json=body, headers=headers,
            ) as response:
                response.raise_for_status()
                job_id = getattr(response, "headers", {}).get("x-generation-id")
                if isinstance(job_id, str) and re.fullmatch(r"[0-9a-fA-F-]{36}", job_id):
                    self._gateway_job_id = job_id
                async for line in response.aiter_lines():
                    if line.startswith("event:"):
                        event_name = line.removeprefix("event:").strip()
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line.removeprefix("data:").strip()
                    if data == "[DONE]":
                        if not emitted_done:
                            yield {"type": "done"}
                        return
                    try:
                        payload = json.loads(data)
                    except (ValueError, TypeError):
                        event_name = ""
                        continue
                    if event_name == "route_change" and isinstance(payload, dict):
                        yield {"type": "route_change", **payload}
                        event_name = ""
                        continue
                    if event_name == "route" and isinstance(payload, dict):
                        yield {"type": "route", **payload}
                        event_name = ""
                        continue
                    if event_name == "farm_metadata" and isinstance(payload, dict):
                        yield {"type": "metadata", **payload}
                        event_name = ""
                        continue
                    if event_name in {"status", "timing", "error", "snapshot"} and isinstance(payload, dict):
                        yield {**payload, "type": event_name}
                        event_name = ""
                        continue
                    event_name = ""
                    choices = payload.get("choices") if isinstance(payload, dict) else None
                    first = choices[0] if isinstance(choices, list) and choices else {}
                    delta = first.get("delta") if isinstance(first, dict) else {}
                    content = delta.get("content") if isinstance(delta, dict) else None
                    if isinstance(content, str) and content:
                        yield {"type": "delta", "content": content}
                    if isinstance(first, dict) and first.get("finish_reason"):
                        emitted_done = True
                        yield {"type": "done", "finish_reason": first["finish_reason"]}

    async def start(self, conversation_id: str, text: str, model: str, num_ctx: int,
                    root: Path, retrieval) -> AsyncIterator[ChatEvent]:
        if self._running:
            raise RuntimeError("a generation is already active")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("message must not be empty")
        self._running = True
        self._cancelled = asyncio.Event()
        self._gateway_job_id = None
        self._gateway_cancel_task = None
        actual_model, substitution = self._model_selector(model)
        actual_route = actual_model
        gateway_owned = self._stream_factory is None
        sequence = 0

        def event(kind: str, data: dict | None = None) -> ChatEvent:
            nonlocal sequence
            sequence += 1
            return ChatEvent(sequence, kind, data or {}, actual_route)

        try:
            yield event("status", {"state": "connecting", "note": substitution})
            if gateway_owned:
                if type(retrieval) is not bool:
                    raise ValueError("gateway retrieval must be enabled or disabled explicitly")
                # The shared gateway resolves Auto before assembling history,
                # owns verified evidence, and journals exactly once on success.
                # Do not pre-trim a second copy using a client-side estimate.
                self._terminal_conversation_id = conversation_id
                self._terminal_retrieval = retrieval
                if not actual_model.startswith(("farm/", "ollama:")):
                    actual_model = "ollama:" + actual_model
                    actual_route = actual_model
                self._active_stream = self._gateway_stream(
                    [{"role": "user", "content": text}], actual_model, num_ctx, root)
            else:
                # Explicit injected adapters own their isolated store. This is
                # not a fallback when the production gateway is unavailable.
                retrieve = retrieval if callable(retrieval) else (lambda _query: ())
                evidence = None
                if retrieval is True:
                    from li.verified_context import verified_context
                    yield event("status", {"state": "retrieving", "note": "Checking Q-RAG candidates against live files"})
                    evidence = await asyncio.to_thread(verified_context, text, root)
                    retrieve = lambda _query: evidence["contexts"]
                package = assemble(self.store, conversation_id, text, num_ctx,
                                   max(32, min(4096, num_ctx // 4)), retrieve)
                if evidence is not None:
                    selected = set(package.source_ids)
                    supplied = [source for source in evidence["sources"] if source["id"] in selected]
                    omitted = len(evidence["sources"]) - len(supplied)
                    yield event("sources", {"sources": supplied,
                        "status": evidence["status"] if supplied else "NOT_CHECKED", "omitted_count": omitted})
                    if omitted:
                        yield event("status", {"state": "retrieving", "note":
                            f"{omitted} verified sources omitted from model context because the input budget was full"})
                yield event("status", {"state": "generating", "budget": package.budget})
                self._active_stream = self._stream_factory(package.messages, actual_model, num_ctx)
            answer: list[str] = []
            iterator = self._active_stream.__aiter__()
            fallback_emitted = False
            seen_sources: set[tuple[str, str, str]] = set()
            def fresh_sources(values):
                kept = []
                for source in values:
                    key = (source["label"], source["kind"], source["id"])
                    if len(seen_sources) >= MAX_STREAM_SOURCES:
                        break
                    if key not in seen_sources:
                        seen_sources.add(key); kept.append(source)
                return kept
            while True:
                next_item = asyncio.create_task(anext(iterator))
                cancelled = asyncio.create_task(self._cancelled.wait())
                finished, _pending = await asyncio.wait(
                    {next_item, cancelled}, return_when=asyncio.FIRST_COMPLETED
                )
                if cancelled in finished:
                    try:
                        if self._gateway_cancel_task is not None:
                            await asyncio.shield(self._gateway_cancel_task)
                    finally:
                        next_item.cancel()
                        with suppress(asyncio.CancelledError, StopAsyncIteration):
                            await next_item
                    yield event("cancelled", {"partial": "".join(answer)})
                    return
                cancelled.cancel()
                with suppress(asyncio.CancelledError):
                    await cancelled
                try:
                    item = next_item.result()
                except StopAsyncIteration:
                    break
                kind = str(item.get("type", ""))
                if kind == "error":
                    raise RuntimeError(str(item.get("message") or "model runtime failed")[:500])
                elif kind in {"status", "timing"}:
                    yield event(kind, {key: value for key, value in item.items() if key != "type"})
                elif kind == "snapshot":
                    answer = [str(item.get("content", ""))]
                    yield event("snapshot", {"content": answer[0]})
                elif kind == "delta":
                    content = str(item.get("content", ""))
                    answer.append(content)
                    yield event("delta", {"content": content})
                elif kind == "sources":
                    sources = _safe_sources(item.get("sources"))
                    sources = fresh_sources(sources)
                    yield event("sources", {"sources": sources, "status": "CONFIRMED" if sources else "NOT_CHECKED"})
                elif kind == "usage":
                    usage = _safe_usage({key: value for key, value in item.items() if key != "type"})
                    if usage:
                        yield event("usage", usage)
                elif kind == "route":
                    route = _safe_route(item.get("selected_route") or item.get("route"))
                    label = _safe_text(item.get("selected_name") or item.get("display_name"))
                    if route and label:
                        actual_route = route
                        yield event("provenance", {"display_name": label, "route": route})
                elif kind == "route_change":
                    from_route, to_route = _safe_route(item.get("from")), _safe_route(item.get("to"))
                    failure = _safe_text(item.get("failure_kind"))
                    if not fallback_emitted and from_route and to_route and failure:
                        fallback_emitted = True
                        actual_route = to_route
                        yield event("route_change", {"from": from_route, "to": to_route, "failure_kind": failure})
                elif kind == "metadata":
                    metadata = _safe_metadata(item, conversation_id)
                    if metadata is not None:
                        metadata["sources"] = fresh_sources(metadata["sources"])
                        if metadata.get("route"):
                            actual_route = metadata["route"]
                            yield event("provenance", {"display_name": metadata["display_name"], "route": actual_route})
                        if metadata["usage"]:
                            yield event("usage", metadata["usage"])
                        yield event("metadata", metadata)
                elif kind == "done":
                    if item.get("finish_reason") == "length":
                        yield event("error", {"message": "Response reached the output limit; the partial answer is shown below"})
                        return
                    completed = "".join(answer).strip()
                    if not completed:
                        raise RuntimeError("model returned no content")
                    if not gateway_owned:
                        from li.cli import record_turn
                        record_turn(self.store, conversation_id, text, completed, actual_route)
                    yield event("done", {"content": completed})
                    return
            if self._cancelled.is_set():
                yield event("cancelled", {"partial": "".join(answer)})
            else:
                raise RuntimeError("model stream ended without completion")
        except asyncio.CancelledError:
            yield event("cancelled", {})
        except Exception as exc:
            message = str(exc).strip() or type(exc).__name__
            # Never echo credential values from HTTP/runtime diagnostics.
            message = re.sub(r"(?i)(bearer\s+|(?:token|password|secret|api[_-]?key)\s*[:=]\s*)\S+",
                             r"\1[redacted]", message)
            message = re.sub(r"[\x00-\x1f\x7f]", " ", message)[:500]
            yield event("error", {"message": f"{type(exc).__name__}: {message}"})
        finally:
            self._active_stream = None
            self._running = False

    async def cancel(self) -> None:
        if self._gateway_job_id is not None and self._gateway_cancel_task is None:
            self._gateway_cancel_task = asyncio.create_task(self._cancel_gateway_job(self._gateway_job_id))
        self._cancelled.set()
        if self._gateway_cancel_task is not None:
            # The consumer reports an acknowledgement failure through its normal
            # useful-error path; the UI command itself must not crash Textual.
            with suppress(Exception):
                await asyncio.shield(self._gateway_cancel_task)
        stream = self._active_stream
        if stream is not None:
            closer = getattr(stream, "aclose", None)
            if closer:
                try:
                    result = closer()
                    if isinstance(result, Awaitable):
                        await result
                except RuntimeError:
                    # The consumer will observe the cancellation flag at the
                    # next safe yield boundary.
                    pass

    async def _cancel_gateway_job(self, job_id: str) -> None:
        import httpx
        from li import power
        timeout = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(f"http://127.0.0.1:8077/v1/generations/{job_id}/cancel",
                                         headers=power.gateway_authorization_header())
            response.raise_for_status()
            if response.json().get("state") not in {"cancelled", "completed", "failed"}:
                raise RuntimeError("Gateway did not acknowledge generation cancellation")
