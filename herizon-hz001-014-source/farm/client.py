"""Model clients: local Ollama + cloud escalation, with REAL token accounting.

WHY THIS MODULE EXISTS AT ALL
  Every number in SPEC section 6 (`input_tokens`, `output_tokens`, `gen_tok_s`,
  `ttft_ms`, `invalid_tool_calls`, `ctx_consumed`) is produced here.  If a count
  is estimated, the whole tournament is fiction -- so a missing usage block is
  reported as `None` + `usage_missing=True`, never back-filled with a guess.

ROUTE FINDING -- measured on THIS daemon, Ollama 0.33.1, 2026-08-27 (do not
re-derive from vendor docs; this was probed, and /api/ps is the witness):

  request                                        -> /api/ps context_length
  --------------------------------------------------------------------------
  POST /api/chat          options.num_ctx=4096   -> 4096   (size_vram 2253 MB)
  POST /api/chat          options.num_ctx=16384  -> 16384  (size_vram 2760 MB)
  POST /v1/chat/completions options.num_ctx=4096 -> 8192   (size_vram 2422 MB)

  POST /api/chat          keep_alive="37m"       -> expires_at = now + 37m
  POST /v1/chat/completions keep_alive="37m"     -> expires_at = now + 10m
                                                    (the daemon default -- DROPPED)

  => The OpenAI-compatible route silently discards BOTH `options` and
     `keep_alive`.  A context sweep run through /v1 would have swept nothing
     while reporting that it did.  **All local traffic therefore goes through
     the native /api/chat route.**  /v1 is used only for cloud escalation,
     where the vendor is the one implementing it.

CTX_TRUNCATED (SPEC 3.1)
  Requesting num_ctx=131072 on qwen2.5-coder:3b yielded context_length=32768:
  the runtime clamps to the model's trained maximum and says nothing.  After
  every first call this module reads /api/ps and records the context the server
  ACTUALLY allocated; `GenStats.num_ctx` is that number, and `ctx_truncated` is
  set when it is below what was asked for.

TOOL CALLING -- the qwen2.5-coder surprise (measured, same session)
  model                          native message.tool_calls?
  ------------------------------------------------------------
  qwen2.5-coder:3b-instruct-q4   NO  -- bare JSON in `content`
  qwen2.5-coder:7b-instruct-q4   NO  -- bare JSON in `content`
  qwen3:4b                       YES
  llama3.2:3b-instruct-q4        YES
  Both coder models emit `{"name": ..., "arguments": ...}` WITHOUT the
  `<tool_call>` wrapper their own Ollama template demands, so Ollama's parser
  never fires and `tool_calls` stays empty on both routes.  The coercion path
  below is therefore the PRIMARY path for the anchor coder models, not a
  fallback, and it is counted separately (`coerced_tool_calls`) so the report
  can say which models needed it.  coder-3b additionally echoes the schema into
  its arguments (`{"a": {"type": "integer", "value": 17}}`); that is unwrapped
  and counted as coercion too.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

import httpx

from farm import config

# Connect fast, read slow: a cold 14B load can sit silent for minutes before the
# first token, and a 600 s read budget is cheaper than a false OOM verdict.
TIMEOUT = httpx.Timeout(connect=10.0, read=600.0, write=60.0, pool=60.0)

_TOOL_CALL_TAG = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)
_FENCE = re.compile(r"```(?:json|tool_code)?\s*(.*?)```", re.S)
# Arg values that are the schema echoed back: {"type": "integer", "value": 17}
_SCHEMA_ECHO_KEYS = {"type", "value", "description", "required", "enum"}


def _output_limit_error(answer_seen: bool) -> RuntimeError:
    progress = "after a partial answer" if answer_seen else "before any answer"
    return RuntimeError(
        f"native response incomplete: output limit reached {progress}. "
        "Reasoning and answer text share the generation budget; "
        "no completed answer was produced.")


# --------------------------------------------------------------------------
# Stats
# --------------------------------------------------------------------------
@dataclass
class GenStats:
    """One (or, after merge, several) generation calls' measured cost.

    `input_tokens`/`output_tokens` are `int | None`: None means the server sent
    no usage block and we refuse to guess (`usage_missing` is then True).
    """

    input_tokens: int | None
    output_tokens: int | None
    ttft_ms: float
    wall_s: float
    gen_tok_s: float
    model: str
    num_ctx: int
    invocations: int = 1
    invalid_tool_calls: int = 0
    ctx_consumed: int = 0

    # --- extensions beyond the frozen contract (additive, all defaulted) ----
    coerced_tool_calls: int = 0
    token_source: str = "none"          # native.eval_count | openai.usage | anthropic.usage | none
    usage_missing: bool = False
    num_ctx_requested: int = 0
    ctx_truncated: bool = False         # SPEC 3.1 CTX_TRUNCATED
    load_ms: float = 0.0                # model load latency, i.e. the swap tax
    prompt_eval_ms: float = 0.0
    eval_ms: float = 0.0
    tool_calls: int = 0
    steps: int = 0
    errors: list[str] = field(default_factory=list)

    # -- aggregation -------------------------------------------------------
    def merge(self, other: "GenStats") -> "GenStats":
        """Total several calls.  Rates are RECOMPUTED from summed token/time,
        never averaged -- averaging rates over unequal calls is a lie."""
        if other.invocations == 0:
            return self
        if self.invocations == 0:
            return other

        def _add(a: int | None, b: int | None) -> int | None:
            if a is None and b is None:
                return None
            return (a or 0) + (b or 0)

        eval_ms = self.eval_ms + other.eval_ms
        out = _add(self.output_tokens, other.output_tokens)
        models = [m for m in dict.fromkeys(self.model.split("+") + other.model.split("+")) if m]
        return GenStats(
            input_tokens=_add(self.input_tokens, other.input_tokens),
            output_tokens=out,
            # user-perceived latency belongs to the FIRST call that produced one
            ttft_ms=self.ttft_ms if self.ttft_ms > 0 else other.ttft_ms,
            wall_s=round(self.wall_s + other.wall_s, 3),
            gen_tok_s=round(out / (eval_ms / 1000.0), 2) if (out and eval_ms > 0) else 0.0,
            model="+".join(models),
            num_ctx=max(self.num_ctx, other.num_ctx),
            invocations=self.invocations + other.invocations,
            invalid_tool_calls=self.invalid_tool_calls + other.invalid_tool_calls,
            ctx_consumed=max(self.ctx_consumed, other.ctx_consumed),
            coerced_tool_calls=self.coerced_tool_calls + other.coerced_tool_calls,
            token_source=self.token_source if self.token_source != "none" else other.token_source,
            usage_missing=self.usage_missing or other.usage_missing,
            num_ctx_requested=max(self.num_ctx_requested, other.num_ctx_requested),
            ctx_truncated=self.ctx_truncated or other.ctx_truncated,
            load_ms=round(self.load_ms + other.load_ms, 2),
            prompt_eval_ms=round(self.prompt_eval_ms + other.prompt_eval_ms, 2),
            eval_ms=round(eval_ms, 2),
            tool_calls=self.tool_calls + other.tool_calls,
            steps=self.steps + other.steps,
            errors=self.errors + other.errors,
        )

    __add__ = merge

    @classmethod
    def zero(cls, model: str = "", num_ctx: int = 0) -> "GenStats":
        return cls(None, None, 0.0, 0.0, 0.0, model, num_ctx, invocations=0)

    def as_dict(self) -> dict:
        return asdict(self)

    def __repr__(self) -> str:  # terse; these get printed a lot
        return (f"GenStats({self.model} in={self.input_tokens} out={self.output_tokens} "
                f"ttft={self.ttft_ms:.0f}ms {self.gen_tok_s:.1f}tok/s ctx={self.num_ctx}"
                f"{' TRUNC' if self.ctx_truncated else ''}"
                f"{f' inval={self.invalid_tool_calls}' if self.invalid_tool_calls else ''}"
                f"{f' coerced={self.coerced_tool_calls}' if self.coerced_tool_calls else ''})")


def total(stats: Iterable[GenStats]) -> GenStats:
    """Sum a recipe's calls into one row."""
    acc = GenStats.zero()
    for s in stats:
        acc = acc.merge(s)
    return acc


# --------------------------------------------------------------------------
# Shared HTTP client -- one per (event loop, base) so asyncio.gather is safe
# --------------------------------------------------------------------------
_POOLS: dict[tuple[int, str], httpx.AsyncClient] = {}
_POOL_LOCK = threading.Lock()


def _pool(base: str) -> httpx.AsyncClient:
    key = (id(asyncio.get_running_loop()), base)
    with _POOL_LOCK:
        c = _POOLS.get(key)
        if c is None or c.is_closed:
            c = httpx.AsyncClient(
                timeout=TIMEOUT,
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
            )
            _POOLS[key] = c
        return c


async def aclose_pools() -> None:
    """Close this loop's pooled clients (recipes call it on teardown)."""
    loop_id = id(asyncio.get_running_loop())
    with _POOL_LOCK:
        keys = [k for k in _POOLS if k[0] == loop_id]
        clients = [_POOLS.pop(k) for k in keys]
    for c in clients:
        await c.aclose()


_RESET = (httpx.ConnectError, httpx.ReadError, httpx.WriteError,
          httpx.RemoteProtocolError, httpx.ConnectTimeout, httpx.PoolTimeout)


class OllamaServiceError(RuntimeError):
    """A safe, typed Ollama HTTP failure: status/operation only, never body text."""

    def __init__(self, status: int | None, operation: str, _body: str | None = None):
        self.status = status
        self.operation = operation
        status_text = str(status) if status is not None else "unreachable"
        super().__init__(f"ollama {status_text} during {operation}")


class OllamaUnavailableError(OllamaServiceError):
    """Known missing model/service condition eligible for a route fallback."""


def _ollama_http_error(status: int, operation: str) -> OllamaServiceError:
    if status == 404:
        return OllamaUnavailableError(status, operation)
    return OllamaServiceError(status, operation)


# --------------------------------------------------------------------------
# Tool-call coercion (see module docstring: the coder models NEED this)
# --------------------------------------------------------------------------
def _unwrap_args(args: Any) -> tuple[dict, bool]:
    """Return (clean_args, was_repaired).  Small models echo the JSON schema
    into the argument slot; unwrap `{"type": T, "value": V}` back to V."""
    repaired = False
    if isinstance(args, str):
        try:
            args = json.loads(args)
            repaired = True
        except json.JSONDecodeError:
            return {"_raw": args}, True
    if not isinstance(args, dict):
        return {"_raw": args}, True
    out = {}
    for k, v in args.items():
        if isinstance(v, dict) and "value" in v and set(v) <= _SCHEMA_ECHO_KEYS:
            out[k] = v["value"]
            repaired = True
        else:
            out[k] = v
    return out, repaired


def _as_call(obj: Any) -> dict | None:
    """Normalise one candidate object into {'name':..., 'arguments': {...}}."""
    if not isinstance(obj, dict):
        return None
    if "function" in obj and isinstance(obj["function"], dict):
        obj = obj["function"]
    name = obj.get("name") or obj.get("tool") or obj.get("tool_name")
    if not isinstance(name, str) or not name:
        return None
    raw = obj.get("arguments", obj.get("parameters", obj.get("args", {})))
    args, repaired = _unwrap_args(raw)
    return {"name": name, "arguments": args, "_repaired": repaired}


def _json_candidates(text: str) -> list[str]:
    """Every plausible JSON blob in a text response, best-signal first."""
    out = [m.strip() for m in _TOOL_CALL_TAG.findall(text)]
    out += [m.strip() for m in _FENCE.findall(text)]
    # balanced top-level {...} / [...] scan -- regex cannot do nesting
    depth, start = 0, -1
    for i, ch in enumerate(text):
        if ch in "{[":
            if depth == 0:
                start = i
            depth += 1
        elif ch in "}]" and depth:
            depth -= 1
            if depth == 0 and start >= 0:
                out.append(text[start:i + 1])
                start = -1
    return out


def coerce_tool_calls(content: str) -> list[dict]:
    """Parse tool calls a model wrote as plain text.  Returns [] if none look
    like tool calls -- an ordinary prose answer must never become a call."""
    if not content or ("{" not in content and "[" not in content):
        return []
    calls: list[dict] = []
    seen: set[str] = set()
    for blob in _json_candidates(content):
        try:
            parsed = json.loads(blob)
        except json.JSONDecodeError:
            continue
        for obj in (parsed if isinstance(parsed, list) else [parsed]):
            call = _as_call(obj)
            if call:
                sig = json.dumps([call["name"], call["arguments"]], sort_keys=True, default=str)
                if sig not in seen:
                    seen.add(sig)
                    calls.append(call)
    return calls


def _native_calls(msg: dict) -> list[dict]:
    """Normalise the server-parsed tool_calls field."""
    out = []
    for tc in msg.get("tool_calls") or []:
        call = _as_call(tc)
        if call:
            out.append(call)
    return out


# --------------------------------------------------------------------------
# LocalClient
# --------------------------------------------------------------------------
class LocalClient:
    """One model on the local Ollama daemon, native /api/chat only.

    `model_key` may be a farm key from config.MODELS or a raw ollama tag.
    """

    route = "native"

    def __init__(self, model_key: str, *, num_ctx: int | None = None,
                 temperature: float = 0.2, keep_alive: str | int = "10m",
                 host: str | None = None, seed: int | None = None,
                 extra_options: dict | None = None):
        self.model_key = model_key
        self.spec = config.MODELS.get(model_key)
        self.tag = self.spec.tag if self.spec else model_key
        self.num_ctx = int(num_ctx or (self.spec.ctx_default if self.spec else 8192))
        self.temperature = temperature
        self.keep_alive = keep_alive
        self.seed = seed
        self.extra_options = dict(extra_options or {})
        if "qwen2.5" in self.tag.casefold():
            # The installed ChatML artifacts can advertise endoftext as EOS.
            # Keep turn-boundary handling shared by direct, chat and tool paths.
            self.extra_options.setdefault("stop", ["<|im_end|>", "<|endoftext|>", "<|im_start|>"])
            self.extra_options.setdefault("repeat_penalty", 1.1)
        self.host = host or config.OLLAMA_HOST
        self.base = f"http://{self.host}"
        # Filled from /api/ps after the first call; the ONLY honest source for
        # what context the runtime actually allocated.
        self.actual_ctx: int | None = None

    # -- context truth ----------------------------------------------------
    async def _observed_ctx(self) -> int | None:
        """What did the daemon really allocate?  /api/ps is the witness."""
        try:
            r = await _pool(self.base).get(f"{self.base}/api/ps", timeout=10.0)
            for m in r.json().get("models", []):
                if m.get("model") == self.tag or m.get("name") == self.tag:
                    return m.get("context_length")
        except Exception:
            return None
        return None

    def _options(self, **over) -> dict:
        o = {"num_ctx": self.num_ctx, "temperature": self.temperature, **self.extra_options}
        if self.seed is not None:
            o["seed"] = self.seed
        o.update({k: v for k, v in over.items() if v is not None})
        return o

    async def _budget_body(self, body: dict) -> dict:
        """Guard the final native payload, including tool schemas/results."""
        from li.request_context import request_policy
        options = body["options"]
        policy = await asyncio.to_thread(request_policy, self.tag, options["num_ctx"],
                                        output_tokens=options.get("num_predict"))
        def input_cost():
            used = 0
            for message in body["messages"]:
                content = message.get("content", "")
                if not isinstance(content, str):
                    raise ValueError("native context budget requires normalized text content")
                used += policy.count(content) + 32
                for field in ("tool_calls", "tool_name", "name"):
                    if field in message:
                        used += policy.count(json.dumps(message[field], ensure_ascii=False))
            if body.get("tools"):
                used += policy.count(json.dumps(body["tools"], ensure_ascii=False)) + 32
            return used
        used = await asyncio.to_thread(input_cost)
        if used > policy.budget.input_limit:
            raise ValueError("native context budget exceeded after reserving tools, output and template margin")
        options["num_predict"] = policy.budget.output_tokens
        return {"requested_context": policy.context_tokens, "input_used": used,
                "input_limit": policy.budget.input_limit, "output_reserved": policy.budget.output_tokens,
                "margin_tokens": policy.budget.margin_tokens, "estimator": policy.estimator,
                "scope": "text-tools-and-template-reserve"}

    async def _confirm_context(self, requested: int) -> int:
        actual = await self._observed_ctx()
        if type(actual) is not int or actual < requested:
            raise RuntimeError(f"runtime context unverified or below requested allocation: requested={requested}, observed={actual}")
        self.actual_ctx = actual
        return actual

    # -- the one call -----------------------------------------------------
    async def chat(self, messages: list[dict], tools: list[dict] | None = None,
                   **kw) -> tuple[dict, GenStats]:
        """Stream one completion.  Returns (assistant_message, GenStats).

        Always streamed: ttft_ms is only honest when measured at the first
        content delta, and the native route still delivers the real
        prompt_eval_count/eval_count in the terminating chunk.
        """
        for attempt in (0, 1):  # retry once on a reset connection
            try:
                return await self._chat_once(messages, tools, **kw)
            except _RESET as exc:
                if attempt:
                    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                        raise OllamaUnavailableError(None, "chat") from exc
                    raise
                await asyncio.sleep(0.75)
        raise RuntimeError("unreachable")

    async def chat_stream(self, messages: list[dict], tools: list[dict] | None = None,
                          **kw):
        """Yield decoded native `/api/chat` chunks as they arrive.

        Closing this async iterator closes the underlying HTTP response, which
        is the cancellation boundary for a live Ollama generation.  `chat()`
        remains the measured, collecting API used by existing callers.
        """
        keep_alive = kw.pop("keep_alive", self.keep_alive)
        evict_after = keep_alive == 0
        wire_keep_alive = "5s" if evict_after else keep_alive
        num_ctx = int(kw.pop("num_ctx", self.num_ctx))
        body: dict[str, Any] = {
            "model": self.tag,
            "messages": messages,
            "stream": True,
            "options": self._options(num_ctx=num_ctx,
                                     temperature=kw.pop("temperature", None),
                                     num_predict=kw.pop("max_tokens", None)),
            "keep_alive": wire_keep_alive,
        }
        if tools:
            from farm import toolproto as _tp                # noqa: PLC0415
            if _tp.sends_tools_field(getattr(self, "model_key", "")):
                body["tools"] = tools
            else:
                msgs = body.get("messages") or []
                if msgs and msgs[0].get("role") == "system":
                    msgs[0] = {**msgs[0], "content": _tp.augment_system(
                        self.model_key, msgs[0].get("content", ""), tools)}
                else:
                    msgs = [{"role": "system", "content": _tp.augment_system(
                        self.model_key, "", tools)}] + msgs
                body["messages"] = msgs
        body.update(kw)
        budget = await self._budget_body(body)
        client = _pool(self.base)
        completed = False
        answer_seen = False
        async with client.stream("POST", f"{self.base}/api/chat", json=body) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                raise _ollama_http_error(resp.status_code, "chat_stream")
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if chunk.get("error"):
                    raise RuntimeError("native runtime error: " + str(chunk["error"])[:400])
                answer_seen = answer_seen or bool((chunk.get("message") or {}).get("content"))
                if chunk.get("done"):
                    if chunk.get("done_reason") == "length":
                        raise _output_limit_error(answer_seen)
                    budget["effective_context"] = await self._confirm_context(num_ctx)
                    chunk["context_budget"] = budget
                    completed = True
                yield chunk
                if completed:
                    break
        if evict_after:
            await self.evict()
        if not completed:
            raise RuntimeError("native stream ended without completion")

    async def _chat_once(self, messages: list[dict], tools: list[dict] | None,
                         **kw) -> tuple[dict, GenStats]:
        keep_alive = kw.pop("keep_alive", self.keep_alive)
        evict_after = keep_alive == 0
        wire_keep_alive = "5s" if evict_after else keep_alive
        num_ctx = int(kw.pop("num_ctx", self.num_ctx))
        body: dict[str, Any] = {
            "model": self.tag,
            "messages": messages,
            "stream": True,
            "options": self._options(num_ctx=num_ctx,
                                     temperature=kw.pop("temperature", None),
                                     num_predict=kw.pop("max_tokens", None)),
            "keep_alive": wire_keep_alive,
        }
        if tools:
            # Not every runtime will ACCEPT a tools field: gemma3 returns HTTP 400
            # ("does not support tools") and xLAM returns HTTP 500 on the same
            # request it answers perfectly without one.  Sending it anyway turned
            # two working models into zero-score arms.  See farm/toolproto.py.
            from farm import toolproto as _tp                # noqa: PLC0415
            if _tp.sends_tools_field(getattr(self, "model_key", "")):
                body["tools"] = tools
            else:
                # The schema still has to reach the model -- as prompt text.
                msgs = body.get("messages") or []
                if msgs and msgs[0].get("role") == "system":
                    msgs[0] = {**msgs[0],
                               "content": _tp.augment_system(
                                   self.model_key, msgs[0].get("content", ""), tools)}
                else:
                    msgs = [{"role": "system",
                             "content": _tp.augment_system(self.model_key, "", tools)}] + msgs
                body["messages"] = msgs
        body.update(kw)
        await self._budget_body(body)
        t0 = time.perf_counter()
        ttft_ms = 0.0
        content_parts: list[str] = []
        tool_calls: list[dict] = []
        final: dict = {}
        role = "assistant"

        client = _pool(self.base)
        async with client.stream("POST", f"{self.base}/api/chat", json=body) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                raise _ollama_http_error(resp.status_code, "chat")
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if chunk.get("error"):
                    raise RuntimeError("native runtime error: " + str(chunk["error"])[:400])
                msg = chunk.get("message") or {}
                role = msg.get("role") or role
                piece = msg.get("content") or ""
                if piece and ttft_ms == 0.0:
                    ttft_ms = (time.perf_counter() - t0) * 1000.0
                if piece:
                    content_parts.append(piece)
                if msg.get("tool_calls"):
                    if ttft_ms == 0.0:
                        ttft_ms = (time.perf_counter() - t0) * 1000.0
                    tool_calls.extend(msg["tool_calls"])
                if chunk.get("done"):
                    final = chunk
                    break
        wall_s = time.perf_counter() - t0

        if not final:
            raise RuntimeError("native stream ended without completion")
        if final.get("done_reason") == "length":
            raise _output_limit_error(bool(content_parts))

        content = "".join(content_parts)
        message = {"role": role, "content": content}
        if tool_calls:
            message["tool_calls"] = tool_calls

        # ---- REAL counts only ------------------------------------------
        pin = final.get("prompt_eval_count")
        pout = final.get("eval_count")
        usage_missing = pin is None and pout is None
        eval_ms = (final.get("eval_duration") or 0) / 1e6          # ns -> ms
        prompt_ms = (final.get("prompt_eval_duration") or 0) / 1e6
        load_ms = (final.get("load_duration") or 0) / 1e6
        gen_tok_s = round(pout / (eval_ms / 1000.0), 2) if (pout and eval_ms > 0) else 0.0

        actual = await self._confirm_context(num_ctx)

        st = GenStats(
            input_tokens=pin, output_tokens=pout,
            ttft_ms=round(ttft_ms, 2), wall_s=round(wall_s, 3), gen_tok_s=gen_tok_s,
            model=self.model_key, num_ctx=actual, invocations=1,
            ctx_consumed=(pin or 0) + (pout or 0),
            token_source="none" if usage_missing else "native.eval_count",
            usage_missing=usage_missing,
            num_ctx_requested=num_ctx,
            ctx_truncated=bool(self.actual_ctx and self.actual_ctx < num_ctx),
            load_ms=round(load_ms, 2), prompt_eval_ms=round(prompt_ms, 2),
            eval_ms=round(eval_ms, 2), steps=1,
        )
        if usage_missing:
            st.errors.append("usage_missing:no prompt_eval_count/eval_count in final chunk")
        if self.actual_ctx is None:
            # SPEC 9.5: never let an unmeasured value pass as a measured one.
            st.errors.append("ctx_unverified:/api/ps did not report this model")
        if st.ctx_truncated:
            st.errors.append(f"CTX_TRUNCATED:requested={num_ctx} actual={self.actual_ctx}")
        if evict_after:
            await self.evict()
        return message, st

    # -- residency control (native route only; /v1 drops keep_alive) ------
    async def pin(self) -> None:
        """Hold this model resident indefinitely (hybrid-daemon router)."""
        response = await _pool(self.base).post(f"{self.base}/api/chat", json={
            "model": self.tag, "messages": [], "keep_alive": -1,
            "options": {"num_ctx": self.num_ctx}})
        response.raise_for_status()
        await self._confirm_context(self.num_ctx)

    async def evict(self) -> None:
        try:
            await _pool(self.base).post(
                f"{self.base}/api/chat",
                json={"model": self.tag, "messages": [], "keep_alive": 0}, timeout=30.0)
        except Exception:
            pass
        self.actual_ctx = None

    # -- the agent loop ---------------------------------------------------
    async def agent_loop(self, system: str, task: str, sb, *, max_steps: int = 20,
                         tools: list[dict] | None = None, generation_options: dict | None = None
                         ) -> tuple[str, GenStats, list[dict]]:
        """Tool-calling loop.  Runs until the model calls `finish`, stops
        calling tools, or hits max_steps.  Returns (answer, totals, transcript).

        farm.tools is imported HERE, not at module scope: it is authored by a
        different agent and this module must import and run without it.
        """
        decode = dict(generation_options or {})
        if set(decode) - {"think", "max_tokens"}:
            raise ValueError("unsupported agent generation option")
        if "think" in decode and type(decode["think"]) is not bool:
            raise ValueError("agent thinking option must be boolean")
        if "max_tokens" in decode and (type(decode["max_tokens"]) is not int or not 1 <= decode["max_tokens"] <= 4096):
            raise ValueError("agent output allowance must be between 1 and 4096")
        try:
            from farm import tools as toolmod           # noqa: PLC0415  (deliberate)
        except Exception as exc:                        # module not written yet
            toolmod = None
            tool_import_error = f"tools_unavailable:{type(exc).__name__}:{exc}"
        else:
            tool_import_error = None

        schemas = tools if tools is not None else (getattr(toolmod, "TOOLS", None) or [])
        known = {s.get("function", {}).get("name") for s in schemas if isinstance(s, dict)}

        messages: list[dict] = [{"role": "system", "content": system},
                                {"role": "user", "content": task}]
        acc = GenStats.zero(self.model_key, self.num_ctx)
        answer = ""
        steps = 0

        if not schemas:
            # Degraded mode: no tools available -> single shot, still measured.
            msg, st = await self.chat(messages, **decode)
            if tool_import_error:
                st.errors.append(tool_import_error)
            messages.append(msg)
            return msg.get("content", ""), acc.merge(st), messages

        while steps < max_steps:
            steps += 1
            msg, st = await self.chat(messages, tools=schemas, **decode)
            messages.append(msg)

            calls = _native_calls(msg)
            coerced = 0
            if not calls:
                calls = coerce_tool_calls(msg.get("content", ""))
                coerced = len(calls)
            else:
                coerced = sum(1 for c in calls if c.get("_repaired"))
            st.tool_calls = len(calls)
            st.coerced_tool_calls = coerced
            acc = acc.merge(st)

            if not calls:
                answer = msg.get("content", "")
                break

            done = False
            for call in calls:
                name, args = call["name"], call["arguments"]
                if name == "finish":
                    answer = str(args.get("answer", args.get("_raw", "")))
                    done = True
                    break
                if "_raw" in args:                       # unparseable arguments
                    acc.invalid_tool_calls += 1
                    acc.errors.append(f"bad_args:{name}")
                    messages.append({"role": "tool", "tool_name": name,
                                     "content": "ERROR: arguments were not valid JSON objects."})
                    continue
                if known and name not in known:
                    acc.invalid_tool_calls += 1
                    acc.errors.append(f"unknown_tool:{name}")
                    messages.append({"role": "tool", "tool_name": name,
                                     "content": f"ERROR: unknown_tool '{name}'. "
                                                f"Available: {sorted(known)}"})
                    continue
                res = await self._dispatch(toolmod, name, args, sb)
                if not getattr(res, "ok", False):
                    if getattr(res, "error", None) in ("unknown_tool", "bad_args"):
                        acc.invalid_tool_calls += 1
                    acc.errors.append(f"{name}:{getattr(res, 'error', 'error')}")
                messages.append({"role": "tool", "tool_name": name,
                                 "content": getattr(res, "content", str(res))[:20000]})
            if done:
                break
        else:
            acc.errors.append(f"max_steps:{max_steps}")
            answer = answer or _last_text(messages)

        acc.steps = steps
        return answer, acc, messages

    @staticmethod
    async def _dispatch(toolmod, name: str, args: dict, sb):
        """Run one tool off the event loop -- tool calls do real disk/pytest
        work and must not stall other models in an asyncio.gather."""
        if toolmod is None or not hasattr(toolmod, "dispatch"):
            return _StubResult(False, "ERROR: farm.tools is not available", "unknown_tool")
        try:
            return await asyncio.to_thread(toolmod.dispatch, name, args, sb)
        except Exception as exc:
            return _StubResult(False, f"ERROR: {type(exc).__name__}: {exc}", "tool_exception")


@dataclass
class _StubResult:
    ok: bool
    content: str
    error: str | None = None
    meta: dict = field(default_factory=dict)


def _last_text(messages: list[dict]) -> str:
    for m in reversed(messages):
        if m.get("role") == "assistant" and m.get("content"):
            return m["content"]
    return ""


# --------------------------------------------------------------------------
# CloudClient -- Tier 4 escalation
# --------------------------------------------------------------------------
class CloudClient(LocalClient):
    """First entry of config.CLOUD_LADDER whose API key is actually present.

    Import must never fail on a missing key: the WSL env does not inherit the
    Windows-side DEEPSEEK_API_KEY, so absence is RECORDED (`self.reason`) and
    only raised if someone actually calls the thing.
    """

    route = "openai"

    def __init__(self, *, num_ctx: int | None = None, temperature: float = 0.2,
                 prefer: str | None = None, **kw):
        self.available = False
        self.reason = ("no CLOUD_LADDER entry has a resolvable key "
                       "(note: WSL does not inherit the Windows user environment -- "
                       "export the key in the WSL shell that launches the run)")
        self.entry: tuple[str, str, str, str] | None = None
        self.api_key = ""
        self.skipped: list[str] = []
        for env_var, base_url, model, label in config.CLOUD_LADDER:
            if prefer and prefer not in (label, model):
                continue
            # farm.secrets, not os.environ: the keys live in the WINDOWS
            # environment and WSL does not inherit them, so a bare os.environ
            # lookup reports "cloud unavailable" on a box that has a working key.
            # Resolved in memory only -- never written to disk or a receipt.
            try:
                from farm import secrets as _secrets      # noqa: PLC0415
                key = (_secrets.get(env_var) or "").strip()
            except Exception:
                key = os.environ.get(env_var, "").strip()
            if not key:
                self.skipped.append(f"{label}:{env_var}_absent")
                continue
            self.entry = (env_var, base_url, model, label)
            self.api_key = key
            self.available = True
            self.reason = ""
            break
        env_var, base_url, model, label = self.entry or ("", "", "cloud-unavailable", "none")
        self.model_key = label
        self.tag = model
        self.spec = None
        self.base = base_url.rstrip("/")
        self.label = label
        self.num_ctx = int(num_ctx or 65536)
        self.temperature = temperature
        self.keep_alive = None
        self.seed = kw.get("seed")
        self.extra_options = {}
        self.actual_ctx = None
        self.is_anthropic = "anthropic" in self.base

    async def _chat_once(self, messages: list[dict], tools: list[dict] | None,
                         **kw) -> tuple[dict, GenStats]:
        if not self.available:
            raise RuntimeError(f"cloud escalation unavailable: {self.reason} "
                               f"(skipped: {self.skipped})")
        return (await self._anthropic(messages, tools, **kw)) if self.is_anthropic \
            else (await self._openai(messages, tools, **kw))

    async def _openai(self, messages, tools, **kw) -> tuple[dict, GenStats]:
        body = {"model": self.tag, "messages": messages, "stream": True,
                "temperature": kw.pop("temperature", self.temperature),
                "stream_options": {"include_usage": True}}
        if tools:
            body["tools"] = tools
        if "max_tokens" in kw and kw["max_tokens"]:
            body["max_tokens"] = kw.pop("max_tokens")
        t0 = time.perf_counter()
        ttft = 0.0
        parts: list[str] = []
        calls: dict[int, dict] = {}
        usage: dict = {}
        client = _pool(self.base)
        async with client.stream("POST", f"{self.base}/chat/completions", json=body,
                                 headers={"Authorization": f"Bearer {self.api_key}"}) as r:
            if r.status_code >= 400:
                await r.aread()
                raise RuntimeError(f"cloud {r.status_code}: {r.text[:400]}")
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    ch = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if ch.get("usage"):
                    usage = ch["usage"]
                for choice in ch.get("choices", []):
                    d = choice.get("delta") or {}
                    if d.get("content"):
                        if ttft == 0.0:
                            ttft = (time.perf_counter() - t0) * 1000.0
                        parts.append(d["content"])
                    for tc in d.get("tool_calls") or []:
                        i = tc.get("index", 0)
                        slot = calls.setdefault(i, {"function": {"name": "", "arguments": ""}})
                        fn = tc.get("function") or {}
                        slot["function"]["name"] += fn.get("name") or ""
                        slot["function"]["arguments"] += fn.get("arguments") or ""
        wall = time.perf_counter() - t0
        msg = {"role": "assistant", "content": "".join(parts)}
        if calls:
            msg["tool_calls"] = [calls[i] for i in sorted(calls)]
        pin, pout = usage.get("prompt_tokens"), usage.get("completion_tokens")
        return msg, self._cloud_stats(pin, pout, ttft, wall, "openai.usage")

    async def _anthropic(self, messages, tools, **kw) -> tuple[dict, GenStats]:
        sys_txt = "\n".join(m["content"] for m in messages if m.get("role") == "system")
        conv = [m for m in messages if m.get("role") != "system"]
        body = {"model": self.tag, "messages": conv, "stream": True,
                "max_tokens": kw.pop("max_tokens", None) or 4096}
        if sys_txt:
            body["system"] = sys_txt
        if tools:
            body["tools"] = [{"name": t["function"]["name"],
                              "description": t["function"].get("description", ""),
                              "input_schema": t["function"].get("parameters", {})}
                             for t in tools]
        t0 = time.perf_counter()
        ttft, parts, pin, pout = 0.0, [], None, None
        client = _pool(self.base)
        async with client.stream("POST", f"{self.base}/messages", json=body,
                                 headers={"x-api-key": self.api_key,
                                          "anthropic-version": "2023-06-01"}) as r:
            if r.status_code >= 400:
                await r.aread()
                raise RuntimeError(f"cloud {r.status_code}: {r.text[:400]}")
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                try:
                    ev = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "content_block_delta":
                    txt = (ev.get("delta") or {}).get("text") or ""
                    if txt:
                        if ttft == 0.0:
                            ttft = (time.perf_counter() - t0) * 1000.0
                        parts.append(txt)
                elif ev.get("type") == "message_start":
                    pin = ((ev.get("message") or {}).get("usage") or {}).get("input_tokens")
                elif ev.get("type") == "message_delta":
                    pout = (ev.get("usage") or {}).get("output_tokens", pout)
        wall = time.perf_counter() - t0
        return ({"role": "assistant", "content": "".join(parts)},
                self._cloud_stats(pin, pout, ttft, wall, "anthropic.usage"))

    def _cloud_stats(self, pin, pout, ttft, wall, source) -> GenStats:
        missing = pin is None and pout is None
        st = GenStats(
            input_tokens=pin, output_tokens=pout, ttft_ms=round(ttft, 2),
            wall_s=round(wall, 3),
            # cloud gives no eval_duration -> rate is over generation wall time
            gen_tok_s=round(pout / max(wall - ttft / 1000.0, 1e-6), 2) if pout else 0.0,
            model=self.label, num_ctx=self.num_ctx, ctx_consumed=(pin or 0) + (pout or 0),
            token_source="none" if missing else source, usage_missing=missing,
            num_ctx_requested=self.num_ctx,
            eval_ms=round(max(wall * 1000 - ttft, 0.0), 2), steps=1,
        )
        if missing:
            st.errors.append("usage_missing:cloud response carried no usage block")
        return st

    async def pin(self) -> None:      # no residency to control in the cloud
        return None

    async def evict(self) -> None:
        return None


__all__ = ["GenStats", "LocalClient", "CloudClient", "total",
           "coerce_tool_calls", "aclose_pools", "TIMEOUT"]
