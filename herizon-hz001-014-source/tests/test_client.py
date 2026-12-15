"""Live tests for farm.client -- run against the REAL Ollama daemon.

These are not mocks on purpose: the whole point of the module is that its
numbers come off the wire.  A mocked test would have happily confirmed that the
OpenAI route honours num_ctx, which it does not.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from farm import client as C          # noqa: E402
from farm import config, runtime      # noqa: E402

def _install_stub_tools():
    """Inject the stub as farm.tools (module + package attribute)."""
    import farm
    sys.modules["farm.tools"] = StubTools
    farm.tools = StubTools


class _NoFarmTools:
    """Simulate farm.tools not existing yet.  Popping sys.modules is NOT
    enough on two counts: the import machinery leaves the attribute on the
    `farm` package, and the file is on disk now that the other agent has
    landed it.  `sys.modules[name] = None` is the documented way to make an
    import raise ImportError."""

    def __enter__(self):
        import farm
        self._farm = farm
        self._saved_mod = sys.modules.get("farm.tools")
        self._saved_attr = getattr(farm, "tools", None)
        sys.modules["farm.tools"] = None
        if hasattr(farm, "tools"):
            del farm.tools
        return self

    def __exit__(self, *exc):
        if self._saved_mod is not None:
            sys.modules["farm.tools"] = self._saved_mod
        else:
            sys.modules.pop("farm.tools", None)
        if self._saved_attr is not None:
            self._farm.tools = self._saved_attr


def _remove_farm_tools():
    import farm
    sys.modules.pop("farm.tools", None)
    if hasattr(farm, "tools"):
        del farm.tools


# Every test in this file drives the REAL Ollama daemon -- the module fixture
# even asserts the tags are pulled. None of them carried the `live` marker, so
# `audit_all.sh -m "not live"` ran them anyway and its verdict depended on
# whether a tournament happened to be churning models at that moment: the same
# two tests passed alone and failed under a running grid ("/api/ps did not
# report this model", the model evicted between request and check).
#
# An audit whose result depends on unrelated background load is not an audit.
# Marked at module scope so the exclusion cannot drift per-test again.
pytestmark = pytest.mark.live

SMALL = "coder-3b"
BIG = "coder-7b"

STUB_TOOLS = [{
    "type": "function",
    "function": {
        "name": "add",
        "description": "Add two integers and return the sum.",
        "parameters": {"type": "object",
                       "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                       "required": ["a", "b"]},
    },
}, {
    "type": "function",
    "function": {
        "name": "finish",
        "description": "Return the final answer to the user.",
        "parameters": {"type": "object",
                       "properties": {"answer": {"type": "string"}},
                       "required": ["answer"]},
    },
}]


class StubTools:
    """Stands in for farm.tools (written by another agent)."""
    TOOLS = STUB_TOOLS
    calls: list[tuple[str, dict]] = []

    @staticmethod
    def dispatch(name, args, sb):
        StubTools.calls.append((name, args))
        if name == "add":
            return C._StubResult(True, str(int(args["a"]) + int(args["b"])))
        return C._StubResult(False, "unknown", "unknown_tool")


def _ps(tag: str) -> dict:
    r = httpx.get(f"http://{config.OLLAMA_HOST}/api/ps", timeout=10)
    for m in r.json().get("models", []):
        if m.get("model") == tag:
            return m
    return {}


def _unload(tag: str) -> None:
    try:
        httpx.post(f"http://{config.OLLAMA_HOST}/api/chat",
                   json={"model": tag, "messages": [], "keep_alive": 0}, timeout=30)
    except Exception:
        pass
    time.sleep(1.5)


@pytest.fixture(scope="session", autouse=True)
def daemon():
    if not runtime.server_up():
        pytest.skip(f"no Ollama at {config.OLLAMA_HOST}")
    have = runtime.installed_tags()
    for k in (SMALL, BIG):
        if config.MODELS[k].tag not in have:
            pytest.skip(f"{k} not pulled")
    yield


# --------------------------------------------------------------------------
# 1. real token counts
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_real_token_counts():
    c = C.LocalClient(SMALL, num_ctx=4096, temperature=0.0, keep_alive="5m")
    msg, st = await c.chat([{"role": "user", "content": "Reply with exactly: pong"}])
    print(f"\n[1] {st}  source={st.token_source} content={msg['content']!r}")
    assert st.input_tokens is not None and st.input_tokens > 0
    assert st.output_tokens is not None and st.output_tokens > 0
    assert st.token_source == "native.eval_count"
    assert st.usage_missing is False
    assert st.ctx_consumed == st.input_tokens + st.output_tokens
    assert st.gen_tok_s > 0
    # merge / __add__ / as_dict
    two = st + st
    assert two.invocations == 2
    assert two.input_tokens == 2 * st.input_tokens
    assert two.gen_tok_s == pytest.approx(st.gen_tok_s, rel=0.02)   # rate, not sum
    assert C.total([st, st, st]).invocations == 3
    assert json.loads(json.dumps(st.as_dict()))["model"] == SMALL


# --------------------------------------------------------------------------
# 2. TTFT is measured, not derived
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_ttft_from_stream():
    c = C.LocalClient(SMALL, num_ctx=4096, temperature=0.0, keep_alive="5m")
    _, st = await c.chat([{"role": "user", "content": "Count from 1 to 30, comma separated."}])
    print(f"\n[2] ttft={st.ttft_ms:.1f}ms wall={st.wall_s:.2f}s "
          f"tok/s={st.gen_tok_s} load={st.load_ms:.0f}ms")
    assert st.ttft_ms > 0
    assert st.ttft_ms < st.wall_s * 1000 + 1     # first token precedes the last
    assert st.output_tokens and st.output_tokens > 5


# --------------------------------------------------------------------------
# 3. WHICH ROUTE HONOURS num_ctx  (the load-bearing finding)
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_num_ctx_route_evidence():
    tag = config.MODELS[SMALL].tag
    q = [{"role": "user", "content": "hi"}]
    evidence = {}

    # -- native route, 4096 --
    _unload(tag)
    c4 = C.LocalClient(SMALL, num_ctx=4096, temperature=0.0, keep_alive="5m")
    _, s4 = await c4.chat(q)
    evidence["native_4096"] = {"ps_ctx": _ps(tag).get("context_length"),
                               "stats_ctx": s4.num_ctx,
                               "vram_b": _ps(tag).get("size_vram")}

    # -- native route, 16384 --
    _unload(tag)
    c16 = C.LocalClient(SMALL, num_ctx=16384, temperature=0.0, keep_alive="5m")
    _, s16 = await c16.chat(q)
    evidence["native_16384"] = {"ps_ctx": _ps(tag).get("context_length"),
                                "stats_ctx": s16.num_ctx,
                                "vram_b": _ps(tag).get("size_vram")}

    # -- OpenAI-compatible route, same options payload --
    _unload(tag)
    async with httpx.AsyncClient(timeout=120) as h:
        await h.post(f"{config.OLLAMA_BASE_URL}/chat/completions",
                     json={"model": tag, "messages": q, "options": {"num_ctx": 16384},
                           "keep_alive": "5m"})
    evidence["openai_16384"] = {"ps_ctx": _ps(tag).get("context_length"),
                                "vram_b": _ps(tag).get("size_vram")}

    print("\n[3] num_ctx route evidence (ollama "
          f"{httpx.get(f'http://{config.OLLAMA_HOST}/api/version', timeout=5).json()['version']}):")
    for k, v in evidence.items():
        print(f"     {k:16s} -> /api/ps context_length={v['ps_ctx']:<7}"
              f" size_vram={v['vram_b']}")

    # native honours it, and the KV cost moves with it
    assert evidence["native_4096"]["ps_ctx"] == 4096
    assert evidence["native_16384"]["ps_ctx"] == 16384
    assert s4.num_ctx == 4096 and s16.num_ctx == 16384
    assert evidence["native_16384"]["vram_b"] > evidence["native_4096"]["vram_b"]
    # /v1 silently drops it -> proves the native route is the only correct one
    assert evidence["openai_16384"]["ps_ctx"] != 16384, \
        "/v1 unexpectedly honoured num_ctx -- re-derive the route finding"

    # keep_alive: same shape of evidence
    _unload(tag)
    ck = C.LocalClient(SMALL, num_ctx=4096, keep_alive="37m")
    await ck.chat(q)
    native_exp = _ps(tag).get("expires_at")
    _unload(tag)
    async with httpx.AsyncClient(timeout=120) as h:
        await h.post(f"{config.OLLAMA_BASE_URL}/chat/completions",
                     json={"model": tag, "messages": q, "keep_alive": "37m"})
    openai_exp = _ps(tag).get("expires_at")
    print(f"     keep_alive=37m native expires={native_exp}")
    print(f"     keep_alive=37m /v1    expires={openai_exp}  (daemon default => dropped)")
    assert native_exp and openai_exp and native_exp[:19] != openai_exp[:19]


# --------------------------------------------------------------------------
# 3b. CTX_TRUNCATED detection (SPEC 3.1)
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_ctx_truncation_flag():
    tag = config.MODELS[SMALL].tag
    _unload(tag)
    c = C.LocalClient(SMALL, num_ctx=131072, keep_alive="2m")   # above trained max
    _, st = await c.chat([{"role": "user", "content": "hi"}])
    print(f"\n[3b] requested=131072 actual={st.num_ctx} truncated={st.ctx_truncated} "
          f"errors={st.errors}")
    assert st.ctx_truncated is True
    assert st.num_ctx < 131072 and st.num_ctx == _ps(tag).get("context_length")
    assert any("CTX_TRUNCATED" in e for e in st.errors)
    _unload(tag)


# --------------------------------------------------------------------------
# 4. real tool-calling round trip
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_agent_loop_tool_round_trip():
    _install_stub_tools()
    StubTools.calls.clear()
    try:
        c = C.LocalClient(BIG, num_ctx=8192, temperature=0.0, keep_alive="5m")
        answer, st, transcript = await c.agent_loop(
            "You are a calculator agent. Use the `add` tool to compute sums, then "
            "call `finish` with the numeric answer. Never do arithmetic yourself.",
            "What is 17 plus 25?", sb=None, max_steps=6, tools=STUB_TOOLS)
        print(f"\n[4] {BIG} answer={answer!r}")
        print(f"     {st}")
        print(f"     dispatched={StubTools.calls}")
        print(f"     tool msgs={[m for m in transcript if m['role'] == 'tool']}")
        assert st.tool_calls > 0, "coder-7b produced no tool calls at all"
        assert ("add", {"a": 17, "b": 25}) in StubTools.calls
        assert any(m["role"] == "tool" and m["content"] == "42" for m in transcript)
        assert st.invocations >= 2 and st.input_tokens and st.output_tokens
    finally:
        _remove_farm_tools()


@pytest.mark.asyncio
async def test_coder_3b_tool_call_shape():
    """Does coder-3b emit NATIVE tool_calls, or does it need coercion?"""
    c = C.LocalClient(SMALL, num_ctx=4096, temperature=0.0, keep_alive="5m")
    msg, _ = await c.chat([{"role": "user", "content": "What is 17 plus 25?"}], tools=STUB_TOOLS)
    native = C._native_calls(msg)
    coerced = C.coerce_tool_calls(msg.get("content", ""))
    print(f"\n[4b] coder-3b native_tool_calls={len(native)} coerced={len(coerced)} "
          f"content={msg.get('content','')[:160]!r}")
    print(f"     coerced parse -> {coerced}")
    assert native or coerced, "coder-3b produced neither a native nor a parseable tool call"
    # whichever it is, the coercion parser must never invent a call from prose
    assert C.coerce_tool_calls("The answer is 42, no tools needed.") == []


def test_coercion_unit():
    """Shapes actually observed from small models."""
    assert C.coerce_tool_calls('{"name": "add", "arguments": {"a": 1, "b": 2}}') == \
        [{"name": "add", "arguments": {"a": 1, "b": 2}, "_repaired": False}]
    tagged = C.coerce_tool_calls('<tool_call>\n{"name":"add","arguments":{"a":1,"b":2}}\n</tool_call>')
    assert tagged[0]["name"] == "add"
    fenced = C.coerce_tool_calls('sure!\n```json\n{"name":"finish","arguments":{"answer":"x"}}\n```')
    assert fenced[0]["arguments"] == {"answer": "x"}
    # schema echo -- coder-3b does this
    echo = C.coerce_tool_calls('{"name":"add","arguments":{"a":{"type":"integer","value":17},'
                               '"b":{"type":"integer","value":25}}}')
    assert echo[0]["arguments"] == {"a": 17, "b": 25} and echo[0]["_repaired"] is True
    # arguments as a JSON string
    assert C.coerce_tool_calls('{"name":"add","arguments":"{\\"a\\":1,\\"b\\":2}"}')[0]["arguments"] \
        == {"a": 1, "b": 2}
    assert C.coerce_tool_calls("no json here") == []
    assert C.coerce_tool_calls('{"unrelated": 1}') == []


# --------------------------------------------------------------------------
# 5. concurrency
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_concurrent_two_models():
    a = C.LocalClient(SMALL, num_ctx=4096, temperature=0.0, keep_alive="5m")
    b = C.LocalClient(BIG, num_ctx=4096, temperature=0.0, keep_alive="5m")
    t0 = time.perf_counter()
    (ma, sa), (mb, sb_) = await asyncio.gather(
        a.chat([{"role": "user", "content": "Name one primary colour. One word."}]),
        b.chat([{"role": "user", "content": "Name one prime number under 10. One number."}]),
    )
    wall = time.perf_counter() - t0
    print(f"\n[5] gathered wall={wall:.2f}s (sum of parts {sa.wall_s + sb_.wall_s:.2f}s)")
    print(f"     {sa}  -> {ma['content'][:40]!r}")
    print(f"     {sb_} -> {mb['content'][:40]!r}")
    assert sa.model == SMALL and sb_.model == BIG          # no cross-talk
    assert sa.input_tokens and sb_.input_tokens
    assert ma["content"] and mb["content"]
    assert C.total([sa, sb_]).invocations == 2


# --------------------------------------------------------------------------
# 6. degradation + cloud ladder
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_agent_loop_without_farm_tools():
    """farm.tools does not exist yet -> loop must still answer, and say why."""
    with _NoFarmTools():
        c = C.LocalClient(SMALL, num_ctx=4096, temperature=0.0, keep_alive="5m")
        answer, st, transcript = await c.agent_loop(
            "You are terse.", "Say the word: ready", sb=None, max_steps=3)
    print(f"\n[6] degraded answer={answer[:60]!r} errors={st.errors} "
          f"invocations={st.invocations}")
    assert answer and st.invocations == 1
    assert any(e.startswith("tools_unavailable") for e in st.errors)
    assert st.input_tokens is not None


def test_cloud_client_never_fails_at_import():
    cc = C.CloudClient()
    print(f"\n[7] cloud available={cc.available} label={cc.label} "
          f"reason={cc.reason!r} skipped={cc.skipped}")
    assert isinstance(cc.available, bool)
    if not cc.available:
        assert cc.reason and cc.skipped     # absence is RECORDED, never silent


@pytest.mark.asyncio
async def test_agent_loop_against_real_farm_tools(tmp_path):
    """farm.tools landed mid-build -- prove the loop drives the REAL dispatcher
    and a REAL Sandbox, not just the stub."""
    tools = pytest.importorskip("farm.tools")
    from farm.sandbox import Sandbox

    (tmp_path / "answer.txt").write_text("the magic word is BANANA\n")
    sb = Sandbox(tmp_path, tmp_path / "audit.jsonl")
    c = C.LocalClient(BIG, num_ctx=8192, temperature=0.0, keep_alive="5m")
    answer, st, transcript = await c.agent_loop(
        "You are a file-reading agent. Use read_file to read the workspace file, "
        "then call finish with the magic word you found.",
        "Read answer.txt and tell me the magic word.", sb, max_steps=6,
        tools=tools.TOOLS)
    used = [m.get("tool_name") for m in transcript if m["role"] == "tool"]
    print(f"\n[8] real-tools answer={answer[:80]!r} tools_used={used}")
    print(f"     {st}")
    assert st.tool_calls > 0
    assert "BANANA" in (answer + " ".join(
        m.get("content", "") for m in transcript if m["role"] == "tool"))


@pytest.fixture(autouse=True, scope="session")
def _report(request):
    yield
    try:
        asyncio.run(C.aclose_pools())
    except Exception:
        pass
