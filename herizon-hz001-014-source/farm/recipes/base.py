"""Recipe base class + the machinery every one of the 25 arms shares.

WHY a template method instead of 25 independent `run()`s: the envelope around an
arm -- admission control, free-VRAM at admission, telemetry, per-invocation stats,
eviction on exit -- IS the measurement.  An arm that forgets one of those does not
produce a slightly worse datapoint; it produces an uncomparable one, and SPEC 9.2
("every number states its axis") then has no axis to state.  So `Recipe.run()` is
final and arms only implement `execute()`.

The five invariants `run()` enforces, none of them optional:

1. `runtime.require_fit(self.models)` FIRST, before a single token.  Its detail
   (including whether it downgraded concurrent -> sequential) lands in notes.
2. Free VRAM at admission, from nvidia-smi.  SPEC 3: the 8.6-vs-14.7 GiB gap
   means a result without its admission VRAM is irreproducible.
3. The whole run inside a `telemetry.Sampler`.
4. Every `GenStats` appended individually.  `model_invocations` and per-model
   attribution are scored metrics; a merged total destroys both.
5. `runtime.stop_all_models()` on exit unless residency is 'hybrid' -- arm 23
   pins its router deliberately and evicting it would measure a different arm.

Everything here is import-safe without `farm.client`: clients are constructed
lazily inside `Agent`, so this module (and the registry) imports on a box where
the daemon is down and the tests can build every arm without a GPU.
"""
from __future__ import annotations

import asyncio
import json
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Iterable, Sequence

from farm import config, runtime, telemetry

if TYPE_CHECKING:                                    # pragma: no cover
    from farm.client import GenStats, LocalClient
    from farm.sandbox import Sandbox

Residency = str                                       # 'concurrent'|'sequential'|'hybrid'


# --------------------------------------------------------------------------
# errors
# --------------------------------------------------------------------------
def is_infrastructure_failure(message: object) -> bool:
    """True only when the model-serving substrate, rather than an arm, died."""
    text = str(message).lower()
    return any(token in text for token in (
        "llama-server", "server has terminated", "server terminated",
        "connection reset", "connection refused", "broken pipe",
    ))


class RecipeError(RuntimeError):
    """Any arm-level configuration or execution fault."""


class SelfCertificationError(RecipeError):
    """SPEC 9.3: a model that produced a solution may never grade it.

    Raised at CONSTRUCTION time, not at run time, so a mis-filled slot dict is a
    registry import failure rather than a tournament result that quietly means
    nothing."""


class ResidencyError(RecipeError):
    """A sequential arm failed to actually evict between hand-offs.

    Not a warning: the whole point of arms 21/22 is the swap tax.  If the models
    stayed resident the arm measured concurrent residency while claiming to
    measure sequential, which is worse than no datapoint."""


# --------------------------------------------------------------------------
# result
# --------------------------------------------------------------------------
@dataclass
class RecipeResult:
    """One arm's run over one task.  `success` is None until a grader rules.

    `dense` is the SPEC 4.2 firewall: sparse arms (19, 20) answer a different
    question and are never averaged into the dense leaderboard.  It lives on the
    result rather than only on the recipe so a serialised row carries its own
    exclusion flag and cannot be re-merged by a later report."""

    answer: str
    success: bool | None
    stats: list["GenStats"]
    transcript: list[dict]
    telemetry: dict
    models: list[str]
    residency: Residency
    notes: dict
    dense: bool = True

    # -- derived rollups (cheap, computed on demand, never stored twice) ---
    @property
    def model_invocations(self) -> int:
        return sum(int(getattr(s, "invocations", 1) or 0) for s in self.stats)

    @property
    def input_tokens(self) -> int:
        return sum(int(getattr(s, "input_tokens", 0) or 0) for s in self.stats)

    @property
    def output_tokens(self) -> int:
        return sum(int(getattr(s, "output_tokens", 0) or 0) for s in self.stats)

    @property
    def wall_s(self) -> float:
        return float(self.telemetry.get("wall_s", 0.0))

    @property
    def vram_peak_mib(self) -> int:
        return int(self.telemetry.get("vram_mib", {}).get("peak", 0))

    @property
    def per_model(self) -> dict[str, dict]:
        """Per-model attribution.  Scored, so it is derived from the raw stats
        list and never from a running total that could have lost a call."""
        out: dict[str, dict] = {}
        for s in self.stats:
            for key in str(getattr(s, "model", "") or "?").split("+"):
                d = out.setdefault(key, {"invocations": 0, "input_tokens": 0,
                                         "output_tokens": 0, "wall_s": 0.0})
                d["invocations"] += int(getattr(s, "invocations", 1) or 0)
                d["input_tokens"] += int(getattr(s, "input_tokens", 0) or 0)
                d["output_tokens"] += int(getattr(s, "output_tokens", 0) or 0)
                d["wall_s"] = round(d["wall_s"] + float(getattr(s, "wall_s", 0.0) or 0.0), 3)
        return out

    def summary(self) -> dict:
        """Flat, JSON-safe row for results/ -- what the report layer consumes."""
        return {
            "answer_chars": len(self.answer or ""),
            "success": self.success,
            "dense": self.dense,
            "residency": self.residency,
            "models": list(self.models),
            "model_invocations": self.model_invocations,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "wall_s": self.wall_s,
            "vram_peak_mib": self.vram_peak_mib,
            "per_model": self.per_model,
            "telemetry": self.telemetry,
            "notes": self.notes,
        }


# --------------------------------------------------------------------------
# run context -- the mutable half of a run, so Recipe objects stay stateless
# --------------------------------------------------------------------------
@dataclass
class RunContext:
    """Per-run scratch.  Recipe instances are shared across tasks and MUST stay
    stateless; everything that accumulates lives here.

    Thread-safe by a plain lock rather than an asyncio one: `record()` is called
    from `asyncio.gather` branches *and* from `asyncio.to_thread` tool paths, and
    a lock that only guards the event loop would not cover the second."""

    recipe: "Recipe"
    task: Any
    sb: Any
    notes: dict = field(default_factory=dict)
    stats: list[Any] = field(default_factory=list)
    transcript: list[dict] = field(default_factory=list)
    started: float = field(default_factory=time.time)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def num_ctx_for(self, model_key: str) -> int | None:
        """Context this run wants for `model_key`.

        Precedence: a per-model entry in the recipe's `ctx_override`, then the
        run-wide `__all__` entry the runner sets from the cell, then None --
        which lets the client fall back to `ModelSpec.ctx_default`.  Returning
        None is only correct for an interactive call that named no context; a
        tournament cell always names one."""
        ov = getattr(self.recipe, "ctx_override", None) or {}
        return ov.get(model_key, ov.get("__all__"))

    # -- task shape (bench.tasks may not exist yet -> duck-typed) ----------
    @property
    def prompt(self) -> str:
        return str(getattr(self.task, "prompt", self.task) or "")

    @property
    def task_id(self) -> str:
        return str(getattr(self.task, "id", "adhoc"))

    @property
    def max_steps(self) -> int:
        return int(getattr(self.task, "max_steps", 20) or 20)

    @property
    def timeout_s(self) -> int:
        return int(getattr(self.task, "timeout_s", 600) or 600)

    @property
    def remaining_s(self) -> float:
        return max(0.0, self.timeout_s - (time.time() - self.started))

    # -- recording --------------------------------------------------------
    def record(self, stats: Any, *, role: str, phase: str) -> None:
        """Append one GenStats, never merge.  Role attribution rides alongside
        in notes so the scored `per_model` breakdown can also be read per-ROLE
        (is the 7B earning its slot as the critic, or only as the builder?)."""
        if stats is None:
            return
        with self._lock:
            idx = len(self.stats)
            self.stats.append(stats)
            self.notes.setdefault("role_attribution", []).append({
                "i": idx, "role": role, "phase": phase,
                "model": getattr(stats, "model", "?"),
                "invocations": int(getattr(stats, "invocations", 1) or 0),
                "output_tokens": getattr(stats, "output_tokens", None),
                "wall_s": getattr(stats, "wall_s", None),
            })

    def log(self, phase: str, role: str, model: str, content: str,
            **extra) -> None:
        with self._lock:
            self.transcript.append({"phase": phase, "role": role, "model": model,
                                    "content": content, **extra})

    def extend_transcript(self, phase: str, role: str, model: str,
                          messages: Iterable[dict]) -> None:
        with self._lock:
            for m in messages:
                self.transcript.append({"phase": phase, "role": role,
                                        "model": model, **m})

    def note(self, key: str, value: Any) -> None:
        with self._lock:
            self.notes[key] = value

    def append_note(self, key: str, value: Any) -> None:
        with self._lock:
            self.notes.setdefault(key, []).append(value)


# --------------------------------------------------------------------------
# agent -- one model in one role, lazily bound to a client
# --------------------------------------------------------------------------
def _content_of(msg: Any) -> str:
    """Tolerant extraction: the contract says chat() returns an assistant
    message dict, but be liberal about a raw OpenAI-shaped envelope too."""
    if msg is None:
        return ""
    if isinstance(msg, str):
        return msg
    if isinstance(msg, dict):
        if isinstance(msg.get("content"), str):
            return msg["content"]
        if isinstance(msg.get("message"), dict):
            return _content_of(msg["message"])
        choices = msg.get("choices")
        if isinstance(choices, list) and choices:
            return _content_of(choices[0])
    return str(msg)


class Agent:
    """One model, one role, one system prompt.

    Constructed per run (never shared between concurrent runs) because
    `LocalClient` caches `actual_ctx` and residency state, and two arms sharing
    one client would cross-contaminate the CTX_TRUNCATED detector."""

    def __init__(self, ctx: RunContext, role: str, model_key: str, system: str, *,
                 num_ctx: int | None = None, temperature: float = 0.2,
                 keep_alive: str | int | None = None, seed: int | None = None,
                 thinking: bool | None = None, response_schema: dict | None = None):
        self.thinking = thinking
        self.response_schema = response_schema
        self.ctx = ctx
        self.role = role
        self.model_key = model_key
        self.system = system
        # `ctx_override` was stored on every Recipe and NEVER READ -- so no arm
        # has ever honoured a requested context, and every model silently ran at
        # its own ctx_default.  Measured: a cell requesting 8,192 left qwen3-4b
        # resident at 32,768 (7,760 MiB).  That makes the whole context sweep a
        # fiction, the same class of failure as the /v1 route dropping num_ctx.
        if num_ctx is None:
            num_ctx = ctx.num_ctx_for(model_key)
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.keep_alive = keep_alive
        self.seed = seed
        self.operating_profile = getattr(getattr(ctx, "recipe", None), "operating_profile", None)
        if self.operating_profile is not None:
            self.temperature = self.operating_profile.temperature
            self.seed = self.operating_profile.seed
            self.thinking = self.operating_profile.think
        self._client: Any = None

    # -- lazy client ------------------------------------------------------
    @property
    def client(self) -> "LocalClient":
        if self._client is None:
            from farm.client import LocalClient       # lazy: see module docstring
            kw: dict[str, Any] = {"num_ctx": self.num_ctx, "temperature": self.temperature,
                                  "seed": self.seed}
            if self.keep_alive is not None:
                kw["keep_alive"] = self.keep_alive
            # A model larger than VRAM needs an EXPLICIT layer cap. Ollama's
            # automatic split does not degrade gracefully on `qwen3:30b-a3b`,
            # it kills llama-server outright, which would have entered the
            # tournament as three arms' worth of hard failures and read as
            # "sparse MoE does not fit this box" (SPEC 87.2, Amendment BW).
            from farm import config as _cfg
            _layers = getattr(_cfg.MODELS.get(self.model_key), "gpu_layers", None)
            if _layers is not None:
                kw["extra_options"] = {"num_gpu": _layers}
            if getattr(self.operating_profile, "num_batch", None) is not None:
                kw.setdefault("extra_options", {})["num_batch"] = self.operating_profile.num_batch
            self._client = LocalClient(self.model_key, **kw)
        return self._client

    @property
    def spec(self):
        return config.MODELS.get(self.model_key)

    @property
    def has_native_tools(self) -> bool:
        s = self.spec
        return bool(s.tools) if s else True

    def _decode_kw(self) -> dict:
        """Per-call decode controls the frozen `chat()` signature passes through **kw.

        `think` is only sent to models that HAVE a thinking channel: it is a
        qwen3-family option and a model without one has no business being asked."""
        kw: dict[str, Any] = {}
        if self.operating_profile is not None:
            return {"think": self.operating_profile.think,
                    "max_tokens": self.operating_profile.output_tokens}
        s = self.spec
        if self.thinking is not None and s is not None and s.reasoning:
            kw["think"] = bool(self.thinking)
        return kw

    # -- one-shot chat ----------------------------------------------------
    async def say(self, user: str, *, phase: str, history: Sequence[dict] | None = None,
                  max_tokens: int | None = None, **kw) -> str:
        messages = [{"role": "system", "content": self.system}]
        if history:
            messages.extend(history)
        messages.append({"role": "user", "content": user})
        if max_tokens is not None:
            kw["max_tokens"] = max_tokens
        msg, stats = await self.client.chat(messages, **{**self._decode_kw(), **kw})
        self.ctx.record(stats, role=self.role, phase=phase)
        text = _content_of(msg)
        self.ctx.log(phase, self.role, self.model_key, text, prompt_chars=len(user))
        return text

    # -- tool-using loop --------------------------------------------------
    async def work(self, task: str, *, phase: str, sb: Any = None,
                   max_steps: int | None = None, tools: list[dict] | None = None,
                   allow_write: bool = True, allow_shell: bool = True) -> str:
        """Run the agent loop.  Returns the answer.

        NOTE on stats granularity: `LocalClient.agent_loop` returns ONE merged
        GenStats covering the whole loop.  We store it as a single entry that
        still carries `invocations`/`steps`, so `model_invocations` stays exact
        even though the per-turn split is not recoverable.  Recorded in
        notes['stats_granularity'] so no report silently assumes 1 entry = 1 call."""
        sb = sb if sb is not None else self.ctx.sb
        # The sandbox is the final authority.  A recipe's requested flags or a
        # hand-written schema must never advertise a capability its actual run
        # sandbox has withheld.
        effective_write = bool(allow_write) and bool(getattr(sb, "allow_write", True))
        effective_shell = bool(allow_shell) and bool(getattr(sb, "allow_shell", True))
        if tools is None:
            tools = _tools_for(allow_write=effective_write, allow_shell=effective_shell)
        tools = _restricted_tools(tools, allow_write=effective_write, allow_shell=effective_shell)
        generation = {"generation_options": self._decode_kw()} if self.operating_profile is not None else {}
        answer, stats, messages = await self.client.agent_loop(
            self.system, task, sb, max_steps=max_steps or self.ctx.max_steps, tools=tools, **generation)
        self.ctx.record(stats, role=self.role, phase=phase)
        self.ctx.extend_transcript(phase, self.role, self.model_key, messages)
        self.ctx.notes["stats_granularity"] = (
            "agent_loop entries are per-loop merges carrying invocations/steps; "
            "chat entries are per-call")
        return answer or ""

    # -- strict JSON ------------------------------------------------------
    async def json_say(self, user: str, *, phase: str, required: Sequence[str] = (),
                       retries: int = 1, **kw) -> tuple[dict, str]:
        """Ask for JSON and keep the raw text too.

        A retry, not a parser hack: the router's contract IS strict JSON, and a
        model that needs its output regex-rescued has failed the component test.
        We record `json_repairs` so that failure is measured rather than hidden."""
        # Constrain the DECODE rather than trusting compliance: a 0.6B asked
        # politely for JSON returns prose maybe a third of the time, and a
        # regex rescue would hide that in a metric we claim to be measuring.
        kw.setdefault("format", self.response_schema or "json")
        raw = ""
        for attempt in range(retries + 1):
            nudge = user if attempt == 0 else (
                f"{user}\n\nYour previous reply was not a single valid JSON object. "
                f"Reply with the JSON object only, no prose, no code fence.")
            raw = await self.say(nudge, phase=phase if attempt == 0 else f"{phase}-retry", **kw)
            data = extract_json(raw)
            if isinstance(data, dict) and all(k in data for k in required):
                if attempt:
                    self.ctx.notes["json_repairs"] = self.ctx.notes.get("json_repairs", 0) + 1
                return data, raw
        self.ctx.notes["json_repairs"] = self.ctx.notes.get("json_repairs", 0) + 1
        self.ctx.notes.setdefault("json_failures", []).append(
            {"role": self.role, "model": self.model_key, "raw": raw[:400]})
        return {}, raw

    async def evict(self) -> None:
        if self._client is not None:
            try:
                await self._client.evict()
            except Exception:
                pass

    async def pin(self) -> None:
        await self.client.pin()


def _tools_for(*, allow_write: bool = True, allow_shell: bool = True) -> list[dict] | None:
    """farm.tools is another agent's module -> import lazily, degrade cleanly."""
    try:
        from farm import tools as toolmod
    except Exception:
        return None
    fn = getattr(toolmod, "tools_for", None)
    if fn is not None:
        return fn(allow_write=allow_write, allow_shell=allow_shell)
    return list(getattr(toolmod, "TOOLS", []) or [])


def _restricted_tools(tools: list[dict] | None, *, allow_write: bool, allow_shell: bool) -> list[dict] | None:
    """Remove forbidden tool schemas before the model can call them.

    Normal recipe calls retain a caller-provided schema verbatim.  Any reduced
    capability envelope uses the built-in read-only whitelist, so a custom
    schema cannot reintroduce an edit, test, shell, or unknown capability.
    """
    if tools is None or (allow_write and allow_shell):
        return tools
    allowed = {"read_file", "list_dir", "grep", "finish"}
    if allow_write:
        allowed |= {"write_file", "edit_file"}
    if allow_shell:
        allowed |= {"run_pytest", "run_shell"}
    return [tool for tool in tools
            if isinstance(tool, dict) and isinstance(tool.get("function"), dict)
            and tool["function"].get("name") in allowed]


# --------------------------------------------------------------------------
# JSON extraction
# --------------------------------------------------------------------------
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)
_THINK_RE = re.compile(r"<think>.*?</think>", re.S)


def extract_json(text: str) -> dict | None:
    """Best-effort single JSON object out of a small model's reply.

    Order matters: strip the reasoning channel FIRST.  qwen3 emits <think>...
    containing example JSON, and a naive first-brace scan happily parses the
    model's rehearsal instead of its answer."""
    if not text:
        return None
    body = _THINK_RE.sub(" ", text).strip()
    candidates: list[str] = []
    for m in _FENCE_RE.finditer(body):
        candidates.append(m.group(1).strip())
    candidates.append(body)
    depth, start = 0, -1
    for i, ch in enumerate(body):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start >= 0:
                candidates.append(body[start:i + 1])
                start = -1
    for c in candidates:
        try:
            v = json.loads(c)
        except Exception:
            continue
        if isinstance(v, dict):
            return v
    return None


# --------------------------------------------------------------------------
# self-certification guard (SPEC 9.3)
# --------------------------------------------------------------------------
def assert_distinct(arm_id: str, **roles: str) -> None:
    """Raise unless every named role is filled by a DIFFERENT model.

    Called from `__init__`, so a bad slot fill is an import-time explosion.  The
    alternative -- checking at run time -- yields a tournament row that looks
    normal and is worthless, which is exactly the failure mode SPEC 9.3 exists
    to prevent."""
    seen: dict[str, str] = {}
    for role, model in roles.items():
        if model in seen:
            raise SelfCertificationError(
                f"{arm_id}: SPEC 9.3 violation -- role '{role}' and role "
                f"'{seen[model]}' are both filled by {model!r}. A model that "
                f"produced a solution may never grade it. Fill the slots with "
                f"different models.")
        seen[model] = role


# --------------------------------------------------------------------------
# sequential residency: eviction + swap tax
# --------------------------------------------------------------------------
async def evict_all(ctx: RunContext, *, label: str, strict: bool = True,
                    keep: Sequence[str] = ()) -> float:
    """Unload everything (except `keep`) and return the seconds it cost.

    Verified against `runtime.loaded_models()`, not against the stop command's
    exit code -- an arm that claims sequential residency while its models stayed
    resident is measuring the wrong thing (SPEC 3.2), and exit 0 is not evidence."""
    keep_tags = {config.MODELS[k].tag for k in keep if k in config.MODELS}
    t0 = time.perf_counter()
    await asyncio.to_thread(runtime.stop_all_models)
    still = [m for m in await asyncio.to_thread(runtime.loaded_models)
             if (m.get("name") or m.get("model")) not in keep_tags]
    if still:
        await asyncio.sleep(1.0)                       # the daemon unloads async
        await asyncio.to_thread(runtime.stop_all_models)
        still = [m for m in await asyncio.to_thread(runtime.loaded_models)
                 if (m.get("name") or m.get("model")) not in keep_tags]
    dt = round(time.perf_counter() - t0, 3)
    resident = [m.get("name") or m.get("model") for m in still]
    ctx.append_note("evictions", {"label": label, "unload_s": dt,
                                  "verified_empty": not still, "resident": resident})
    if still and strict:
        raise ResidencyError(
            f"{ctx.recipe.id}: eviction at '{label}' did not take -- still resident: "
            f"{resident}. A sequential arm that leaves models loaded is measuring "
            f"concurrent residency.")
    return dt


def wait_for_vram_release(*, timeout_s: float = 20.0, poll_s: float = 0.5,
                          stable_polls: int = 3) -> int:
    """Block until nvidia-smi's free VRAM stops rising. Returns the settled value.

    MEASURED 2026-08-27, and it cost a live test run: `stop_all_models()` returns
    as soon as the daemon accepts the unload, but the driver releases the
    allocation ASYNCHRONOUSLY -- free VRAM read 0.5 s later was 4,481 MiB and the
    same read 4 s later was 14,267 MiB.  An admission gate fired in that window
    refuses an arm that fits perfectly well.

    Deliberately NOT called from inside `evict_all`: a fixed nap inside the
    measured path would inflate `swap_s` with time the architecture does not
    actually spend.  This belongs BETWEEN arms, in the runner and in tests."""
    best, stable = -1, 0
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            free = telemetry.free_vram_mib()
        except Exception:
            return best if best > 0 else 0
        if free > best:
            best, stable = free, 0
        else:
            stable += 1
            if stable >= stable_polls:
                break
        time.sleep(poll_s)
    return best


async def swap_to(ctx: RunContext, agent: Agent, *, label: str, strict: bool = True,
                  keep: Sequence[str] = ()) -> float:
    """Evict, then load `agent`'s model, charging the whole tax to the arm.

    `swap_s` = unload + cold load.  The cold load is measured by a 1-token
    generation, whose GenStats.load_duration the daemon reports honestly; we
    record that call like any other because it really did consume the GPU."""
    unload_s = await evict_all(ctx, label=f"{label}:unload", strict=strict, keep=keep)
    t0 = time.perf_counter()
    msg, stats = await agent.client.chat(
        [{"role": "system", "content": "Reply with the single word: ready"},
         {"role": "user", "content": "ready?"}], max_tokens=1)
    load_s = round(time.perf_counter() - t0, 3)
    ctx.record(stats, role=agent.role, phase=f"{label}:load")
    swap = round(unload_s + load_s, 3)
    ctx.append_note("swaps", {
        "label": label, "to": agent.model_key, "unload_s": unload_s,
        "load_s": load_s, "swap_s": swap,
        "daemon_load_ms": getattr(stats, "load_ms", 0.0),
    })
    ctx.notes["swap_s"] = round(ctx.notes.get("swap_s", 0.0) + swap, 3)
    return swap


# --------------------------------------------------------------------------
# sparse instrumentation (SPEC 4.2) -- arms 19/20 only
# --------------------------------------------------------------------------
class SparseProbe:
    """PCIe throughput + per-core CPU, sampled for the duration of a sparse arm.

    WHY these two and nothing else: a MoE that keeps its experts off-GPU pays in
    PCIe traffic and in CPU cycles moving them.  Active-parameter count -- the
    number the model card sells -- is silent about both.  Without these the
    sparse result is uninterpretable on this box (operator constraint: do not
    hammer the CPU), so the probe is mandatory, not optional."""

    def __init__(self, interval: float = 1.0, max_samples: int = 3600):
        self.interval = interval
        self.max_samples = max_samples
        self.rx_mib_s: list[float] = []
        self.tx_mib_s: list[float] = []
        self.per_core: list[list[float]] = []
        self.link: dict = {}
        self._proc: subprocess.Popen | None = None
        self._thr: threading.Thread | None = None
        self._stop = threading.Event()
        self._err: str | None = None

    # -- static link state -------------------------------------------------
    def _query_link(self) -> dict:
        try:
            smi = telemetry._nvsmi()
            out = subprocess.run(
                [smi, "--query-gpu=pcie.link.gen.current,pcie.link.width.current,"
                      "pcie.link.gen.max,pcie.link.width.max",
                 "--format=csv,noheader,nounits", "-i", "0"],
                capture_output=True, text=True, timeout=15).stdout.strip().splitlines()[0]
            gen, width, gen_max, width_max = (x.strip() for x in out.split(","))
            return {"gen_current": gen, "width_current": width,
                    "gen_max": gen_max, "width_max": width_max}
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}

    # -- dmon rx/tx --------------------------------------------------------
    def _dmon(self) -> None:
        try:
            smi = telemetry._nvsmi()
            self._proc = subprocess.Popen(
                [smi, "dmon", "-c", str(self.max_samples), "-s", "t",
                 "-d", str(max(1, int(self.interval))), "-i", "0"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            for line in self._proc.stdout:              # type: ignore[union-attr]
                if self._stop.is_set():
                    break
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                # `dmon -s t` columns: gpu rxpci txpci  (MiB/s)
                if len(parts) >= 3:
                    try:
                        self.rx_mib_s.append(float(parts[1]))
                        self.tx_mib_s.append(float(parts[2]))
                    except ValueError:
                        continue
        except Exception as e:
            self._err = f"{type(e).__name__}: {e}"

    def _cpu(self) -> None:
        try:
            import psutil
        except Exception:
            return
        psutil.cpu_percent(percpu=True, interval=None)   # prime
        while not self._stop.is_set():
            self.per_core.append(psutil.cpu_percent(percpu=True, interval=None))
            self._stop.wait(self.interval)

    def __enter__(self) -> "SparseProbe":
        self.link = self._query_link()
        self._thr = threading.Thread(target=self._dmon, daemon=True)
        self._thr.start()
        self._cpu_thr = threading.Thread(target=self._cpu, daemon=True)
        self._cpu_thr.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:
                pass
        for t in (self._thr, getattr(self, "_cpu_thr", None)):
            if t:
                t.join(timeout=3)

    def summary(self) -> dict:
        def _stat(xs: list[float]) -> dict:
            return ({"peak": round(max(xs), 1), "avg": round(sum(xs) / len(xs), 2)}
                    if xs else {"peak": 0.0, "avg": 0.0})

        cores = len(self.per_core[0]) if self.per_core else 0
        per_core_mean = [round(sum(s[i] for s in self.per_core) / len(self.per_core), 1)
                         for i in range(cores)] if self.per_core else []
        return {
            "pcie_link": self.link,
            "pcie_rx_mib_s": _stat(self.rx_mib_s),
            "pcie_tx_mib_s": _stat(self.tx_mib_s),
            "pcie_samples": len(self.rx_mib_s),
            "cpu_cores": cores,
            "cpu_per_core_mean_pct": per_core_mean,
            "cpu_core_peak_pct": round(max((max(s) for s in self.per_core), default=0.0), 1),
            "cpu_saturated_cores": sum(1 for m in per_core_mean if m >= 80.0),
            "error": self._err,
        }


# --------------------------------------------------------------------------
# the base class
# --------------------------------------------------------------------------
class Recipe:
    """One tournament arm.  Subclasses implement `execute()`; `run()` is final.

    `slots` is the whole point of the parameterisation requirement: an arm says
    "7B + 4B + 4B" as a *topology*, and which concrete lineages fill those slots
    is a variable (SPEC 2 demands error diversity, so the same topology is re-run
    with Qwen/Meta/Google fills).  Re-filling is `RECIPES['arm10'].with_slots(
    critic='llama-3b')` -- one line, not a rewrite."""

    id: str = "arm00"
    name: str = "unnamed"
    question: str = ""                 # the ONE question this arm answers
    compare_to: tuple[str, ...] = ()   # which arm(s) it is meaningless without
    residency: Residency = "concurrent"
    dense: bool = True
    default_slots: dict[str, str] = {}
    #: roles that must never be filled by the same model as another role
    distinct_roles: tuple[tuple[str, ...], ...] = ()
    allow_self_review: bool = False    # arm 2 only: self-review IS the treatment

    def __init__(self, slots: dict[str, str] | None = None, *, id: str | None = None,
                 name: str | None = None, ctx_override: dict[str, int] | None = None):
        self.slots: dict[str, str] = {**self.default_slots, **(slots or {})}
        if id:
            self.id = id
        if name:
            self.name = name
        self.ctx_override = dict(ctx_override or {})
        unknown = [v for v in self.slots.values() if v not in config.MODELS]
        if unknown:
            raise RecipeError(f"{self.id}: unknown model key(s) {unknown}; "
                              f"known: {sorted(config.MODELS)}")
        self._check_self_certification()

    # -- configuration ----------------------------------------------------
    def _check_self_certification(self) -> None:
        if self.allow_self_review:
            return
        for group in self.distinct_roles:
            assert_distinct(self.id, **{r: self.slots[r] for r in group if r in self.slots})

    def with_slots(self, **slots: str) -> "Recipe":
        """A copy of this arm with different lineages in the same topology."""
        return type(self)({**self.slots, **slots}, id=self.id, name=self.name,
                          ctx_override=self.ctx_override)

    @property
    def models(self) -> list[str]:
        """Distinct model keys, in slot order.  Deduplicated because
        `require_fit` costs VRAM per DISTINCT model, not per role."""
        return list(dict.fromkeys(self.slots.values()))

    def repair_model(self) -> str:
        """Which slot the TDR wrapper hands failures to.  Default: the biggest
        model in the arm, because repair is the hardest step in the loop."""
        return max(self.models, key=lambda k: config.MODELS[k].params_b)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.id} {self.slots}>"

    # -- the envelope (final) ---------------------------------------------
    async def run(self, task: Any, sb: Any) -> RecipeResult:
        """Admission -> telemetry -> execute -> eviction.  Do not override."""
        ctx = RunContext(recipe=self, task=task, sb=sb)
        ctx.notes["arm"] = self.id
        ctx.notes["arm_name"] = self.name
        ctx.notes["slots"] = dict(self.slots)
        ctx.notes["task_id"] = ctx.task_id
        ctx.notes["declared_residency"] = self.residency

        # 1. Admission FIRST -- before a single token.
        fit = await asyncio.to_thread(self._require_fit)
        ctx.notes["require_fit"] = fit
        # The architecture and this cell's admission strategy are different
        # facts. Keeping both prevents a temporary sequential downgrade from
        # relabelling a concurrent arm in its result row.
        ctx.notes["residency_mode"] = self.residency
        ctx.notes["planner_residency_mode"] = fit.get("mode", self.residency)
        ctx.notes["downgraded_to_sequential"] = (
            fit.get("mode") == "sequential" and self.residency == "concurrent")

        # 2. Free VRAM at admission -- SPEC 3, results are irreproducible without it.
        try:
            used, free, util = await asyncio.to_thread(telemetry.gpu_sample)
        except Exception as e:
            used, free, util = 0, int(fit.get("free_mib", 0)), 0
            ctx.notes["vram_probe_error"] = f"{type(e).__name__}: {e}"
        ctx.notes["free_vram_at_admission_mib"] = free
        ctx.notes["vram_used_at_admission_mib"] = used
        ctx.notes["gpu_util_at_admission_pct"] = util

        effective = self.residency
        answer, sparse = "", None
        probe_cm = SparseProbe() if not self.dense else None

        # 3. Everything inside one Sampler.
        with telemetry.Sampler(interval=0.5, baseline_vram=used) as sampler:
            try:
                if probe_cm is not None:
                    with probe_cm:
                        answer = await self._guarded(ctx)
                    sparse = probe_cm.summary()
                else:
                    answer = await self._guarded(ctx)
            finally:
                # 5. Evict unless hybrid: arm 23 pins its router on purpose.
                if self.residency != "hybrid":
                    try:
                        await asyncio.to_thread(runtime.stop_all_models)
                        ctx.notes["stopped_models_on_exit"] = True
                    except Exception as e:
                        ctx.notes["stop_all_models_error"] = f"{type(e).__name__}: {e}"
                else:
                    ctx.notes["stopped_models_on_exit"] = False
                    ctx.notes["hybrid_pinned"] = self.pinned_models()

        if sparse is not None:
            ctx.notes["sparse_instrumentation"] = sparse
        ctx.notes["elapsed_s"] = round(time.time() - ctx.started, 3)
        return RecipeResult(
            answer=answer, success=None, stats=ctx.stats, transcript=ctx.transcript,
            telemetry=sampler.summary(), models=self.models, residency=effective,
            notes=ctx.notes, dense=self.dense,
        )

    def _require_fit(self) -> dict:
        return runtime.require_fit(self.models)

    async def _guarded(self, ctx: RunContext) -> str:
        """Run the arm body under the task timeout.

        A timeout is a RESULT (SPEC 9.5: an arm that could not run records why),
        so it is caught, noted, and the partial answer is returned -- never
        swallowed into a missing row."""
        try:
            return await asyncio.wait_for(self.execute(ctx), timeout=ctx.timeout_s or None)
        except asyncio.TimeoutError:
            ctx.notes["timeout"] = True
            ctx.notes["failure"] = f"timeout after {ctx.timeout_s}s"
            return _best_partial(ctx)
        except Exception as e:
            ctx.notes["failure"] = f"{type(e).__name__}: {e}"
            ctx.notes["failed"] = True
            if is_infrastructure_failure(ctx.notes["failure"]):
                ctx.notes["infra_failure"] = True
            return _best_partial(ctx)

    def pinned_models(self) -> list[str]:
        """Which models a hybrid arm deliberately leaves resident."""
        return []

    # -- the arm body -----------------------------------------------------
    async def execute(self, ctx: RunContext) -> str:
        raise NotImplementedError


def _best_partial(ctx: RunContext) -> str:
    for entry in reversed(ctx.transcript):
        c = entry.get("content")
        if isinstance(c, str) and c.strip():
            return c
    return ""


# --------------------------------------------------------------------------
# small shared helpers used by several families
# --------------------------------------------------------------------------
def route_of(data: dict, default: str = "coding") -> tuple[str, float]:
    """(route, confidence) out of a router payload, defensively.

    Confidence is clamped rather than trusted: a 0.6B asked for a probability
    will occasionally answer 95, and an escalation controller keying off 95.0
    would never escalate anything."""
    route = str(data.get("route") or default).strip().lower()
    try:
        conf = float(data.get("confidence", 0.0))
    except (TypeError, ValueError):
        conf = 0.0
    if conf > 1.0:
        conf = conf / 100.0 if conf <= 100.0 else 1.0
    return route, max(0.0, min(1.0, conf))


def verdict_of(text: str) -> bool | None:
    """PASS/FAIL out of a critic's reply.  None = the critic did not rule.

    Reads the LAST verdict token, not the first: critics preamble with "I will
    decide PASS or FAIL" and a first-match parser scores that."""
    if not text:
        return None
    found = re.findall(r"\bVERDICT\s*:\s*(PASS|FAIL)\b", text, re.I)
    if found:
        return found[-1].upper() == "PASS"
    found = re.findall(r"\bSTATUS\s*:\s*(DONE|NOT_DONE)\b", text, re.I)
    if found:
        return found[-1].upper() == "DONE"
    return None


async def gather_agents(coros: Sequence[Any]) -> list[Any]:
    """asyncio.gather that returns exceptions instead of cancelling siblings.

    A panel where one 3B blows up must still report the other two -- losing the
    whole arm to one member's HTTP reset would systematically bias swarm arms
    toward looking worse than they are."""
    return await asyncio.gather(*coros, return_exceptions=True)


def ok_results(results: Sequence[Any], labels: Sequence[str], ctx: RunContext,
               phase: str) -> list[tuple[str, str]]:
    """Filter a gather result to (label, text), noting every casualty."""
    out: list[tuple[str, str]] = []
    for label, r in zip(labels, results):
        if isinstance(r, BaseException):
            ctx.append_note("agent_failures",
                            {"phase": phase, "agent": label,
                             "error": f"{type(r).__name__}: {r}"})
            continue
        out.append((label, str(r or "")))
    return out
