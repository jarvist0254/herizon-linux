"""Per-model tool-call protocol adapters.

Three of the four models added to widen lineage diversity could not talk to the
harness at all, and every one of them was being scored as though it had tried and
failed.  Measured against the live daemon:

    gemma-4b     tools -> HTTP 400 "gemma3:4b does not support tools"
                 no tools -> answers normally
    xlam-3b-fc   tools -> HTTP 500 "does not match the expected peg-native format"
                 no tools -> emits PERFECT xLAM JSON:
                             [{"name": "read_file", "arguments": {...}}]
    iquest-7b    tools accepted, tool_calls=0 AND content='' -- produces nothing
    qwen35-4b    tools -> tool_calls=1, native and clean

So "cannot use tools" was wrong for two of the three.  xLAM in particular is a
function-calling SPECIALIST that was scoring zero because the runtime rejected
its output format -- the harness was the thing that could not speak, not the
model.  That is a harness defect being reported as a model result, which is the
same failure family as SPEC 20.

Four strategies, selected per model:

    native    pass `tools`, read `message.tool_calls`
    coerced   pass `tools`, parse a JSON object out of `content`
              (qwen2.5-coder emits bare JSON without the <tool_call> wrapper its
              own template mandates, so Ollama's parser never fires)
    prompted  do NOT pass `tools` -- the runtime refuses them -- inject the
              schema into the system prompt and parse JSON from content
    xlam      do NOT pass `tools`, parse xLAM's native ARRAY of calls

`prompted` and `xlam` are strictly weaker: no grammar constrains the output, so
malformed calls are likelier.  That is a real disadvantage and it is recorded as
`protocol` on every row rather than hidden, so a model's score is always read
next to how it had to be driven.
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal

Protocol = Literal["native", "coerced", "prompted", "xlam", "broken"]

#: Measured, not assumed.  Each entry is a probe result against this daemon.
PROTOCOL: dict[str, Protocol] = {
    "gemma-4b": "prompted",     # HTTP 400: runtime refuses the tools field
    "gemma-2b": "prompted",
    "xlam-3b-fc": "xlam",       # HTTP 500 with tools; native array without
    "coder-3b": "coerced",      # 0/6 native in the battery, 6/6 coerced
    "coder-7b": "coerced",      # same -- the anchor is coercion-dependent
    "coder-14b": "coerced",
    # iquest-7b is EXCLUDED, not adapted.  Probe: asked "What is 2+2?", it burned
    # its entire 256-token budget inside a `thinking` channel reasoning about
    # "the sum of all possible values of f(100)" -- a problem nobody asked about
    # -- and returned content=''.  done_reason=length, eval_count=256, every
    # time.  A model whose thinking channel is disconnected from the prompt has
    # a broken chat template in this GGUF conversion; the dossier warned about
    # exactly this ("custom HF tokenizer vs generic SPM in the GGUF").  That is
    # a QUANTIZER defect, not a model result, and scoring it would libel IQuest.
    "iquest-7b": "broken",
}
DEFAULT_PROTOCOL: Protocol = "native"


def protocol_for(model_key: str) -> Protocol:
    return PROTOCOL.get(model_key, DEFAULT_PROTOCOL)


def is_usable(model_key: str) -> bool:
    """False for models whose runtime artifact is defective.  Their cells must be
    recorded `blocked` with the reason, never scored -- a broken conversion is
    evidence about the GGUF, not about the model."""
    return protocol_for(model_key) != "broken"


def sends_tools_field(model_key: str) -> bool:
    """Whether the request may carry `tools`.  False is not a preference --
    for gemma and xLAM the request FAILS (400/500) if it is present."""
    return protocol_for(model_key) in ("native", "coerced")


# --------------------------------------------------------------------------
# Prompt-side: describing tools to a model that cannot be handed a schema
# --------------------------------------------------------------------------
_PROMPTED_HEADER = """You have access to these tools. To call one, reply with a
JSON object and NOTHING else:

{"name": "<tool name>", "arguments": {<arguments>}}

Do not wrap it in markdown. Do not explain. One call per reply.

Tools:
"""


def describe_tools(tools: list[dict]) -> str:
    """Render OpenAI tool schemas as prompt text.

    Argument NAMES are spelled out explicitly because an unconstrained model
    invents them -- xLAM answered `{"file_name": ...}` for a tool whose
    parameter is `path`, which the dispatcher would reject as bad_args and score
    against the model rather than against the prompt."""
    lines = [_PROMPTED_HEADER]
    for t in tools:
        fn = t.get("function", t)
        params = (fn.get("parameters") or {}).get("properties") or {}
        required = set((fn.get("parameters") or {}).get("required") or [])
        args = ", ".join(
            f"{k}{'' if k in required else '?'}: {v.get('type', 'string')}"
            for k, v in params.items()) or "none"
        lines.append(f"- {fn.get('name')}({args}) — {fn.get('description', '')}")
        if params:
            lines.append(f"    exact argument names: {list(params)}")
    return "\n".join(lines)


def augment_system(model_key: str, system: str, tools: list[dict] | None) -> str:
    if not tools or sends_tools_field(model_key):
        return system
    return f"{system}\n\n{describe_tools(tools)}"


# --------------------------------------------------------------------------
# Response-side: getting calls back out
# --------------------------------------------------------------------------
def _json_objects(text: str) -> list[dict]:
    out: list[dict] = []
    for m in re.finditer(r"\{(?:[^{}]|\{[^{}]*\})*\}", text or ""):
        try:
            o = json.loads(m.group())
        except Exception:
            continue
        if isinstance(o, dict):
            out.append(o)
    return out


def _json_arrays(text: str) -> list[list]:
    out: list[list] = []
    for m in re.finditer(r"\[(?:[^\[\]]|\[[^\[\]]*\])*\]", text or ""):
        try:
            a = json.loads(m.group())
        except Exception:
            continue
        if isinstance(a, list):
            out.append(a)
    return out


def _normalise(obj: dict) -> dict | None:
    """Accept the shapes models actually emit, reject prose that looks JSON-ish."""
    if not isinstance(obj, dict):
        return None
    name = obj.get("name") or obj.get("tool") or obj.get("function")
    if isinstance(name, dict):                      # {"function": {"name": ...}}
        args = name.get("arguments")
        name = name.get("name")
    else:
        args = obj.get("arguments", obj.get("parameters", obj.get("args")))
    if not isinstance(name, str) or not name:
        return None
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            args = {"_raw": args}
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return None
    return {"name": name, "arguments": args}


def extract_calls(model_key: str, message: dict) -> tuple[list[dict], str]:
    """Return (calls, how) where `how` is the mechanism that actually worked.

    `how` is recorded per row: an arm that only functions via `prompted` is not
    equivalent to one whose model emits native calls, and the report must be
    able to say so."""
    proto = protocol_for(model_key)
    native = message.get("tool_calls") or []
    if native:
        calls = []
        for c in native:
            fn = c.get("function", c)
            a = fn.get("arguments")
            if isinstance(a, str):
                try:
                    a = json.loads(a)
                except Exception:
                    a = {"_raw": a}
            calls.append({"name": fn.get("name"), "arguments": a or {}})
        return calls, "native"

    content = message.get("content") or ""
    if not content.strip():
        return [], "empty_response"

    if proto == "xlam":
        for arr in _json_arrays(content):
            calls = [c for c in (_normalise(o) for o in arr if isinstance(o, dict)) if c]
            if calls:
                return calls, "xlam_array"

    calls = [c for c in (_normalise(o) for o in _json_objects(content)) if c]
    if calls:
        return calls, ("prompted_json" if proto == "prompted" else "coerced_json")
    return [], "no_call_found"
