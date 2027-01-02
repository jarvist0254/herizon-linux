"""Existing local tool loop, isolated from desktop-farm configuration and cloud clients.

Ported from the source-bound local_ai_farm client. No model/transport contract is
configured here: the OS controller currently exposes route/guidance responses,
not general tool-call chat. Default inference therefore refuses explicitly.
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

_TOOL_CALL_TAG = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)
_FENCE = re.compile(r"```(?:json|tool_code)?\s*(.*?)```", re.S)
_SCHEMA_ECHO_KEYS = {"type", "value", "description", "required", "enum"}

UNCONFIGURED_REASON = (
    'UNCONFIGURED: no accepted Herizon general tool-call model/transport contract; '
    'no model was started or called.'
)


class LocalRuntimeUnconfigured(RuntimeError):
    """The local tool loop exists, but no accepted inference route is configured."""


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


class LocalClient:
    """The existing tool loop; inference remains unconfigured until OS integration."""

    def __init__(self, model_key='UNCONFIGURED', *, num_ctx=16384):
        self.model_key = self.tag = model_key
        self.num_ctx = num_ctx
        self.actual_ctx = None

    async def chat(self, _messages, **_kwargs):
        raise LocalRuntimeUnconfigured(UNCONFIGURED_REASON)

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
            from li.local_runtime import tools as toolmod           # noqa: PLC0415  (deliberate)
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
