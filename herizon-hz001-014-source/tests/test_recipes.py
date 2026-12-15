"""Recipe-layer tests.

Two halves, deliberately:

  * everything here EXCEPT the last class runs against fakes -- no GPU, no
    daemon, milliseconds.  Those tests guard the invariants that make a
    tournament row comparable (admission first, stats never merged away, no
    self-certification, sequential arms actually evict).  A harness bug in any
    of them produces results that look fine and mean nothing, which is the
    failure mode SPEC 9 exists to prevent.
  * `TestLiveArm05` runs one real arm against the live daemon, because an arm
    that has only ever been exercised by a mock is not an arm.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import tempfile
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from farm import config, runtime, telemetry                      # noqa: E402
from farm.client import GenStats                                 # noqa: E402
from farm.recipes import base as rbase                           # noqa: E402
from farm.recipes import prompts, registry                       # noqa: E402
from farm.recipes.base import (Recipe, RecipeError, ResidencyError,  # noqa: E402
                               SelfCertificationError, assert_distinct, evict_all,
                               extract_json, is_infrastructure_failure, verdict_of)
from farm.recipes.registry import CLASSES, RECIPES, TDR_BASES     # noqa: E402
from farm.recipes.tdr import (TDR, failure_digest,                # noqa: E402
                              parse_pytest_failures)
from farm.sandbox import Sandbox                                  # noqa: E402


# ==========================================================================
# fakes
# ==========================================================================
CALLS: list[tuple[str, str]] = []          # (event, detail) in strict order


@pytest.mark.parametrize("message", [
    "ollama 500: llama-server process has terminated",
    "ConnectionResetError: connection reset by peer",
    "server terminated unexpectedly",
])
def test_infrastructure_failure_classifier(message):
    assert is_infrastructure_failure(message)


def test_recipe_error_is_not_mistaken_for_infrastructure_failure():
    assert not is_infrastructure_failure("RecipeError: invalid task contract")


def test_agent_work_intersects_custom_schemas_with_read_only_sandbox():
    """A recipe cannot smuggle mutable tools by supplying its own schemas."""
    captured = []
    class Client:
        async def agent_loop(self, _system, _task, _sb, *, max_steps, tools):
            captured.extend(tools)
            return "done", _stats("fake"), []
    ctx = types.SimpleNamespace(
        sb=types.SimpleNamespace(allow_write=False, allow_shell=False), max_steps=3,
        num_ctx_for=lambda _key: 8192, record=lambda *_args, **_kwargs: None,
        extend_transcript=lambda *_args, **_kwargs: None, notes={},
    )
    agent = rbase.Agent(ctx, "audit", "fake", "system")
    agent._client = Client()
    custom = [{"function": {"name": name}} for name in (
        "read_file", "list_dir", "grep", "finish", "write_file", "edit_file", "run_pytest", "run_shell", "smuggled")]
    run(agent.work("inspect", phase="audit", tools=custom, allow_write=True, allow_shell=True))
    assert {item["function"]["name"] for item in captured} == {"read_file", "list_dir", "grep", "finish"}


def test_agent_work_keeps_custom_schemas_for_normal_writable_sandbox():
    captured = []
    class Client:
        async def agent_loop(self, _system, _task, _sb, *, max_steps, tools):
            captured.extend(tools)
            return "done", _stats("fake"), []
    ctx = types.SimpleNamespace(
        sb=types.SimpleNamespace(allow_write=True, allow_shell=True), max_steps=3,
        num_ctx_for=lambda _key: 8192, record=lambda *_args, **_kwargs: None,
        extend_transcript=lambda *_args, **_kwargs: None, notes={},
    )
    agent = rbase.Agent(ctx, "normal", "fake", "system")
    agent._client = Client()
    custom = [{"function": {"name": name}} for name in ("read_file", "write_file", "smuggled")]
    run(agent.work("work", phase="normal", tools=custom))
    assert captured == custom


def _stats(model: str, *, invocations: int = 1, out: int = 40) -> GenStats:
    return GenStats(input_tokens=120, output_tokens=out, ttft_ms=12.0, wall_s=0.05,
                    gen_tok_s=100.0, model=model, num_ctx=8192,
                    invocations=invocations, steps=invocations)


class FakeClient:
    """Stands in for LocalClient. Replies by ROLE, inferred from the system prompt.

    Inferring from the prompt rather than taking a role argument keeps the fake
    honest: if an arm sends a critic prompt to a builder slot, the fake answers
    like a critic and the test notices."""

    scripted: dict[str, str] = {}

    def __init__(self, model_key: str, **kw):
        self.model_key = model_key
        self.kw = kw
        self.keep_alive = kw.get("keep_alive", "10m")
        self.actual_ctx = 8192

    # -- role sniffing ---------------------------------------------------
    @staticmethod
    def _reply_for(system: str, user: str) -> str:
        if system.startswith("You are a task router"):
            return json.dumps({"route": "coding", "difficulty": "moderate",
                               "confidence": 0.82, "needs_tools": True,
                               "rationale": "edits a python module"})
        if "VERDICT: PASS or FAIL" in system or "SCORE: 0-10" in system:
            return "VERDICT: PASS\nSCORE: 8\nNo defects found."
        if "STATUS: DONE or NOT_DONE" in system:
            return "STATUS: DONE\nEVIDENCE: pytest 3 passed."
        return f"[{system.splitlines()[0][:28]}] handled: {user[:40]}"

    async def chat(self, messages, tools=None, **kw):
        CALLS.append(("chat", self.model_key))
        await asyncio.sleep(0.005)      # so measured swap_s is a real number, not 0.0
        system = next((m["content"] for m in messages if m.get("role") == "system"), "")
        user = next((m["content"] for m in reversed(messages)
                     if m.get("role") == "user"), "")
        return ({"role": "assistant", "content": self._reply_for(system, user)},
                _stats(self.model_key))

    async def agent_loop(self, system, task, sb, *, max_steps=20, tools=None):
        CALLS.append(("agent_loop", self.model_key))
        answer = self._reply_for(system, task)
        # 3 invocations in ONE merged GenStats -- exactly what the real client
        # returns, so the invocation-accounting test is testing reality.
        return answer, _stats(self.model_key, invocations=3), [
            {"role": "assistant", "content": answer}]

    async def pin(self):
        CALLS.append(("pin", self.model_key))

    async def evict(self):
        CALLS.append(("evict", self.model_key))


class FakeDaemon:
    """Stateful stand-in for the runtime's residency view."""

    def __init__(self, loaded: list[str] | None = None, sticky: bool = False):
        self.loaded = list(loaded or [])
        self.sticky = sticky          # sticky = stop_all_models does not work
        self.stops = 0

    def stop_all_models(self):
        self.stops += 1
        if not self.sticky:
            self.loaded = []

    def loaded_models(self):
        return [{"name": t} for t in self.loaded]


@pytest.fixture
def farm_fakes(monkeypatch):
    """Patch the whole outside world: client, daemon, GPU probe."""
    CALLS.clear()
    daemon = FakeDaemon()

    import farm.client as client_mod
    monkeypatch.setattr(client_mod, "LocalClient", FakeClient)

    def fake_require_fit(keys, **kw):
        CALLS.append(("require_fit", ",".join(keys)))
        return {"need_mib": 5000, "free_mib": 9000, "budget_mib": 9000,
                "headroom_mib": 4000, "per_model": {k: 1000 for k in keys},
                "mode": "concurrent"}

    def fake_stop_all():
        CALLS.append(("stop_all_models", ""))
        daemon.stop_all_models()

    def fake_loaded():
        return daemon.loaded_models()

    for mod in (runtime, rbase.runtime):
        monkeypatch.setattr(mod, "require_fit", fake_require_fit)
        monkeypatch.setattr(mod, "stop_all_models", fake_stop_all)
        monkeypatch.setattr(mod, "loaded_models", fake_loaded)
    monkeypatch.setattr(telemetry, "gpu_sample", lambda: (4000, 9000, 17))
    return types.SimpleNamespace(daemon=daemon, calls=CALLS)


def make_task(prompt="add a divide() function to src/calc.py", **kw):
    return types.SimpleNamespace(id=kw.pop("id", "t-fake"), domain="coding",
                                 prompt=prompt, workspace="fixture",
                                 max_steps=kw.pop("max_steps", 6),
                                 timeout_s=kw.pop("timeout_s", 60), **kw)


@pytest.fixture
def sandbox(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    return Sandbox(root, tmp_path / "audit.jsonl")


def run(coro):
    return asyncio.run(coro)


# ==========================================================================
# 1. registry completeness
# ==========================================================================
class TestRegistry:
    def test_all_25_arms_present(self):
        for n in range(1, 26):
            assert f"arm{n:02d}" in RECIPES, f"arm{n:02d} missing from the registry"

    def test_five_tdr_variants_present(self):
        assert TDR_BASES == ("arm01", "arm05", "arm08", "arm19", "arm23")
        for base in TDR_BASES:
            assert f"{base}-tdr" in RECIPES
            assert isinstance(RECIPES[f"{base}-tdr"], TDR)

    def test_thirty_arms_and_ids_unique(self):
        # 25 SPEC-4 arms + 5 TDR variants.  The C0 single-model CONTROLS are
        # denominators, not competitors, and are excluded from this count -- but
        # the count itself must stay exact, or an arm can go missing unnoticed.
        competitors = {k: r for k, r in RECIPES.items() if not k.startswith("base-")}
        assert len(competitors) == 30, sorted(competitors)
        ids = [r.id for r in RECIPES.values()]
        assert len(set(ids)) == len(ids)
        assert all(k == r.id for k, r in RECIPES.items())

    def test_every_arm_declares_its_question_and_a_comparison(self):
        for arm_id, r in RECIPES.items():
            assert r.question, f"{arm_id} does not say which question it answers"
            assert r.compare_to, f"{arm_id} names no arm to compare against"
            assert r.residency in ("concurrent", "sequential", "hybrid")

    def test_sparse_arms_marked_not_dense(self):
        assert registry.RECIPES["arm19"].dense is False
        assert registry.RECIPES["arm20"].dense is False
        assert registry.RECIPES["arm19-tdr"].dense is False
        assert set(registry.sparse_arms()) == {"arm19", "arm20", "arm19-tdr"}
        assert not set(registry.dense_arms()) & set(registry.sparse_arms())

    def test_eleven_reporting_classes_cover_every_arm(self):
        # Eleven COMPETITOR classes (SPEC 10.4) plus C0, the control group.
        competitor_classes = {c: m for c, m in CLASSES.items() if not m.get("control")}
        assert len(competitor_classes) == 11, sorted(competitor_classes)
        # Every arm, control or not, must belong to exactly one class: an arm
        # with no class silently vanishes from the report.
        covered = {a for m in CLASSES.values() for a in m["arms"]}
        assert covered == set(RECIPES), f"uncovered: {set(RECIPES) ^ covered}"
        seen: dict[str, str] = {}
        for cls, meta in CLASSES.items():
            for a in meta["arms"]:
                assert a not in seen, f"{a} is in both {seen[a]} and {cls}"
                seen[a] = cls

    def test_models_are_real_keys_and_slots_parameterised(self):
        for arm_id, r in RECIPES.items():
            for key in r.models:
                assert key in config.MODELS, f"{arm_id} references unknown model {key}"
            assert r.slots, f"{arm_id} has no slots -- models must be parameterised"

    def test_slots_are_a_one_line_relineage(self):
        arm = RECIPES["arm10"].with_slots(critic="llama-3b")
        assert arm.slots["critic"] == "llama-3b"
        assert RECIPES["arm10"].slots["critic"] != "llama-3b"   # original untouched
        assert "llama-3b" in arm.models

    def test_manifest_is_json_serialisable(self):
        json.dumps(registry.manifest())


# ==========================================================================
# 2. self-certification guard (SPEC 9.3)
# ==========================================================================
class TestSelfCertification:
    def test_assert_distinct_raises_on_collision(self):
        with pytest.raises(SelfCertificationError) as e:
            assert_distinct("armXX", builder="coder-7b", critic="coder-7b")
        assert "9.3" in str(e.value)

    def test_builder_equals_critic_raises_at_construction(self):
        from farm.recipes.trios import Arm10
        with pytest.raises(SelfCertificationError):
            Arm10({"builder": "coder-7b", "critic": "coder-7b"})

    @pytest.mark.parametrize("arm_id,roles", [
        ("arm03", ("builder", "critic")),
        ("arm06", ("builder", "reviewer")),
        ("arm09", ("solver_a", "reviewer")),
        ("arm11", ("executor", "validator")),
        ("arm14", ("coder", "reviewer")),
    ])
    def test_every_critic_arm_guards_its_pair(self, arm_id, roles):
        arm = RECIPES[arm_id]
        cls = type(arm)
        collide = arm.slots[roles[0]]
        with pytest.raises(SelfCertificationError):
            cls({roles[1]: collide, roles[0]: collide})

    def test_registered_arms_never_violate_it(self):
        for arm_id, r in RECIPES.items():
            if getattr(r, "allow_self_review", False):
                continue
            for group in getattr(r, "distinct_roles", ()):
                fills = [r.slots[x] for x in group if x in r.slots]
                assert len(set(fills)) == len(fills), f"{arm_id} self-certifies"

    def test_arm02_self_review_is_the_sanctioned_exception(self, farm_fakes, sandbox):
        arm = RECIPES["arm02"]
        assert arm.allow_self_review is True
        res = run(arm.run(make_task(), sandbox))
        assert res.notes["self_certified_review"] is True
        assert "spec_9_3_exception" in res.notes

    def test_unknown_model_key_is_a_construction_error(self):
        from farm.recipes.pairs import Arm05
        with pytest.raises(RecipeError):
            Arm05({"worker": "not-a-model"})


# ==========================================================================
# 3. the TDR failure parser
# ==========================================================================
PYTEST_LOG = """\
..F.F                                                                    [100%]
=================================== FAILURES ===================================
_________________________________ test_divide __________________________________

    def test_divide():
>       assert divide(10, 0) == 0
E       ZeroDivisionError: division by zero

src/calc.py:22: in divide
    return a / b
tests/test_calc.py:14: ZeroDivisionError
______________________________ test_add[2-2-5] _________________________________

    @pytest.mark.parametrize("a,b,want", [(2, 2, 5)])
    def test_add(a, b, want):
>       assert add(a, b) == want
E       assert 4 == 5
E        +  where 4 = add(2, 2)

tests/test_calc.py:7: AssertionError
=========================== short test summary info ============================
FAILED tests/test_calc.py::test_divide - ZeroDivisionError: division by zero
FAILED tests/test_calc.py::test_add[2-2-5] - assert 4 == 5
2 failed, 3 passed in 0.41s
"""

COLLECTION_ERROR_LOG = """\
==================================== ERRORS ====================================
_________________ ERROR collecting tests/test_service.py _______________________
ImportError while importing test module '/ws/tests/test_service.py'.
Traceback:
tests/test_service.py:3: in <module>
    from app.service import Service
E   ModuleNotFoundError: No module named 'app.service'
=========================== short test summary info ============================
ERROR tests/test_service.py
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!!
1 error in 0.08s
"""


class TestFailureParser:
    def test_extracts_test_ids(self):
        fs = parse_pytest_failures(PYTEST_LOG)
        assert [f.test_id for f in fs] == [
            "tests/test_calc.py::test_divide", "tests/test_calc.py::test_add[2-2-5]"]

    def test_keeps_parametrisation_from_the_summary(self):
        fs = parse_pytest_failures(PYTEST_LOG)
        assert "[2-2-5]" in fs[1].test_id, "parametrised id was lost"

    def test_extracts_file_and_line(self):
        fs = parse_pytest_failures(PYTEST_LOG)
        assert (fs[0].file, fs[0].line) == ("tests/test_calc.py", 14)
        assert (fs[1].file, fs[1].line) == ("tests/test_calc.py", 7)
        assert fs[0].location == "tests/test_calc.py:14"

    def test_extracts_assertion_message_and_exception_type(self):
        fs = parse_pytest_failures(PYTEST_LOG)
        assert fs[0].exc_type == "ZeroDivisionError"
        assert "division by zero" in fs[0].message
        assert fs[1].exc_type == "AssertionError"
        assert "assert 4 == 5" in fs[1].message

    def test_extracts_the_failing_statement(self):
        fs = parse_pytest_failures(PYTEST_LOG)
        assert fs[0].statement == "assert divide(10, 0) == 0"

    def test_keeps_the_call_chain_as_context(self):
        fs = parse_pytest_failures(PYTEST_LOG)
        assert "src/calc.py:22" in fs[0].extra_locations

    def test_handles_a_collection_error(self):
        fs = parse_pytest_failures(COLLECTION_ERROR_LOG)
        assert fs, "collection errors must not vanish"
        assert any("test_service" in f.test_id for f in fs)
        assert any(f.kind == "ERROR" for f in fs)

    def test_empty_and_green_logs_are_safe(self):
        assert parse_pytest_failures("") == []
        assert parse_pytest_failures("5 passed in 0.10s") == []
        assert failure_digest([]) == "All tests pass."

    def test_digest_is_small_and_carries_the_load_bearing_facts(self):
        fs = parse_pytest_failures(PYTEST_LOG)
        d = failure_digest(fs)
        assert "tests/test_calc.py::test_divide" in d
        assert "tests/test_calc.py:14" in d
        assert "division by zero" in d
        # the cheap-token hypothesis: the digest must be a fraction of the log
        assert len(d) < len(PYTEST_LOG)
        assert len(d) <= 1800

    def test_digest_caps_the_failure_count(self):
        many = PYTEST_LOG + "\n".join(
            f"FAILED tests/test_x.py::test_{i} - boom" for i in range(20))
        fs = parse_pytest_failures(many)
        d = failure_digest(fs, max_failures=5)
        assert "showing first 5" in d
        assert len(re.findall(r"^\d+\. ", d, re.M)) == 5


# ==========================================================================
# 4. the envelope: admission first, telemetry, stats, eviction
# ==========================================================================
class TestEnvelope:
    def test_require_fit_is_called_before_any_generation(self, farm_fakes, sandbox):
        run(RECIPES["arm05"].run(make_task(), sandbox))
        events = [e for e, _ in farm_fakes.calls]
        assert "require_fit" in events, "admission gate never ran"
        gen = [i for i, e in enumerate(events) if e in ("chat", "agent_loop", "pin")]
        assert gen, "the arm never generated anything"
        assert events.index("require_fit") < min(gen), \
            "a token was generated before the VRAM admission gate"

    def test_notes_carry_admission_detail_and_mode(self, farm_fakes, sandbox):
        res = run(RECIPES["arm05"].run(make_task(), sandbox))
        assert res.notes["require_fit"]["mode"] == "concurrent"
        assert res.notes["residency_mode"] == "concurrent"
        assert res.notes["downgraded_to_sequential"] is False

    def test_downgrade_to_sequential_is_recorded(self, farm_fakes, sandbox, monkeypatch):
        def seq(keys, **kw):
            CALLS.append(("require_fit", ",".join(keys)))
            return {"mode": "sequential", "free_mib": 3000, "budget_mib": 3000,
                    "need_mib": 9000, "note": "downgraded"}
        monkeypatch.setattr(rbase.runtime, "require_fit", seq)
        res = run(RECIPES["arm05"].run(make_task(), sandbox))
        assert res.notes["downgraded_to_sequential"] is True
        assert res.notes["planner_residency_mode"] == "sequential"
        assert res.notes["residency_mode"] == "concurrent"
        assert res.residency == "concurrent"

    def test_free_vram_at_admission_is_recorded(self, farm_fakes, sandbox):
        res = run(RECIPES["arm05"].run(make_task(), sandbox))
        assert res.notes["free_vram_at_admission_mib"] == 9000
        assert res.notes["vram_used_at_admission_mib"] == 4000

    def test_telemetry_summary_is_present(self, farm_fakes, sandbox):
        res = run(RECIPES["arm05"].run(make_task(), sandbox))
        for key in ("wall_s", "vram_mib", "gpu_util_pct", "cpu_pct", "samples",
                    "vram_baseline_mib", "vram_attributable_mib"):
            assert key in res.telemetry, f"telemetry missing {key}"

    def test_every_invocation_is_accumulated_never_merged(self, farm_fakes, sandbox):
        res = run(RECIPES["arm10"].run(make_task(), sandbox))
        # builder(agent_loop=3) + critic(3) + validator(3) = 3 entries, 9 invocations
        assert len(res.stats) == 3
        assert res.model_invocations == 9
        assert set(res.per_model) == set(RECIPES["arm10"].models)
        roles = [e["role"] for e in res.notes["role_attribution"]]
        assert roles == ["builder", "critic", "validator"]

    def test_stop_all_models_on_exit_for_non_hybrid(self, farm_fakes, sandbox):
        res = run(RECIPES["arm05"].run(make_task(), sandbox))
        assert res.notes["stopped_models_on_exit"] is True
        assert farm_fakes.daemon.stops >= 1

    def test_hybrid_arm_keeps_its_router_pinned(self, farm_fakes, sandbox):
        res = run(RECIPES["arm23"].run(make_task(), sandbox))
        assert res.residency == "hybrid"
        assert res.notes["stopped_models_on_exit"] is False
        assert res.notes["hybrid_pinned"] == ["router-0.6b"]
        assert res.notes["router_pinned"]["keep_alive"] == -1
        assert ("pin", "router-0.6b") in farm_fakes.calls

    def test_failure_inside_an_arm_is_recorded_not_swallowed(self, farm_fakes, sandbox,
                                                             monkeypatch):
        async def boom(self, ctx):
            raise RuntimeError("model exploded")
        monkeypatch.setattr(type(RECIPES["arm05"]), "execute", boom)
        res = run(RECIPES["arm05"].run(make_task(), sandbox))
        assert res.notes["failed"] is True
        assert "model exploded" in res.notes["failure"]
        assert res.notes["stopped_models_on_exit"] is True   # cleanup still happened

    def test_recipes_are_stateless_across_runs(self, farm_fakes, sandbox):
        arm = RECIPES["arm05"]
        a = run(arm.run(make_task(id="t1"), sandbox))
        b = run(arm.run(make_task(id="t2"), sandbox))
        assert a.notes is not b.notes and a.stats is not b.stats
        assert b.notes["task_id"] == "t2"


# ==========================================================================
# 5. concurrency safety (panel / swarm arms)
# ==========================================================================
class TestConcurrency:
    @pytest.mark.parametrize("arm_id,expected_entries", [
        ("arm04", 4),    # 2 solvers + 2 cross judges
        ("arm15", 6),    # 3 panelists + 3 round-robin judges
        ("arm17", 4),    # 3 swarm members + merger
    ])
    def test_gathered_arms_record_every_branch(self, farm_fakes, sandbox,
                                               arm_id, expected_entries):
        res = run(RECIPES[arm_id].run(make_task(), sandbox))
        assert len(res.stats) == expected_entries
        assert res.answer

    def test_a_dead_panelist_does_not_kill_the_panel(self, farm_fakes, sandbox,
                                                     monkeypatch):
        real = FakeClient.agent_loop

        async def flaky(self, system, task, sb, *, max_steps=20, tools=None):
            if self.model_key == "llama-3b":
                raise RuntimeError("connection reset")
            return await real(self, system, task, sb, max_steps=max_steps, tools=tools)

        monkeypatch.setattr(FakeClient, "agent_loop", flaky)
        res = run(RECIPES["arm15"].run(make_task(), sandbox))
        assert res.answer, "the whole panel died with one member"
        assert any(f["agent"] == "panel_c" for f in res.notes["agent_failures"])


# ==========================================================================
# 6. sequential arms actually evict
# ==========================================================================
class TestSequential:
    def test_evict_all_verifies_against_loaded_models(self, farm_fakes, sandbox):
        ctx = rbase.RunContext(recipe=RECIPES["arm21"], task=make_task(), sb=sandbox)
        farm_fakes.daemon.loaded = ["qwen2.5-coder:7b-instruct-q4_K_M"]
        run(evict_all(ctx, label="t"))
        assert ctx.notes["evictions"][0]["verified_empty"] is True
        assert farm_fakes.daemon.loaded == []

    def test_eviction_that_did_not_take_raises(self, farm_fakes, sandbox):
        farm_fakes.daemon.sticky = True
        farm_fakes.daemon.loaded = ["qwen2.5-coder:7b-instruct-q4_K_M"]
        ctx = rbase.RunContext(recipe=RECIPES["arm21"], task=make_task(), sb=sandbox)
        with pytest.raises(ResidencyError) as e:
            run(evict_all(ctx, label="t"))
        assert "sequential" in str(e.value)

    def test_arm21_evicts_between_handoffs_and_charges_swap_s(self, farm_fakes, sandbox):
        res = run(RECIPES["arm21"].run(make_task(), sandbox))
        assert res.notes.get("failed") is not True, res.notes.get("failure")
        labels = [e["label"] for e in res.notes["evictions"]]
        assert "cold-start" in labels
        assert "plan->execute:unload" in labels
        assert all(e["verified_empty"] for e in res.notes["evictions"])
        assert res.notes["swap_s"] > 0
        assert res.notes["swap_s"] == round(
            sum(s["swap_s"] for s in res.notes["swaps"]), 3)
        swap = res.notes["swaps"][0]
        assert swap["to"] == RECIPES["arm21"].slots["executor"]
        assert swap["unload_s"] >= 0 and swap["load_s"] > 0

    def test_arm22_swaps_once_per_phase(self, farm_fakes, sandbox):
        res = run(RECIPES["arm22"].run(make_task(), sandbox))
        assert res.notes.get("failed") is not True, res.notes.get("failure")
        assert [s["label"] for s in res.notes["swaps"]] == [
            "route->analyse", "analyse->code", "code->test"]

    def test_sequential_arms_use_keep_alive_zero(self, farm_fakes, sandbox):
        """A 'sequential' arm holding keep_alive=10m would stay resident and the
        swap tax it reports would be fiction."""
        ctx = rbase.RunContext(recipe=RECIPES["arm21"], task=make_task(), sb=sandbox)
        ag = rbase.Agent(ctx, "planner", "coder-7b", prompts.PLANNER, keep_alive=0)
        assert ag.client.keep_alive == 0

    def test_sequential_admission_checks_only_the_largest_model(self, farm_fakes,
                                                               sandbox):
        # Slate-independent on purpose.  The invariant is "a sequential arm asks
        # admission for ONE model -- the biggest -- not the sum", which must hold
        # whatever fills the slots.  Hard-coding a model name here meant every
        # re-seat of the slate broke a test that has nothing to do with the slate.
        arm = RECIPES["arm21"]
        res = run(arm.run(make_task(), sandbox))
        asked = [d for e, d in farm_fakes.calls if e == "require_fit"][0]
        assert isinstance(asked, str), f"expected one model key, got {asked!r}"
        assert asked in arm.models, f"sequential arm asked for {asked}, not one of {arm.models}"
        biggest = max(arm.models, key=lambda m: config.MODELS[m].footprint_mib())
        assert asked == biggest, (
            f"sequential arm asked for {asked}; the largest of {arm.models} is {biggest}")
        assert res.notes["require_fit"]["mode"] == "sequential"


# ==========================================================================
# 7. the TDR modifier
# ==========================================================================
class _FakeSuite:
    """Green after `flip_after` runs; failing before."""

    def __init__(self, flip_after: int = 1):
        self.n = 0
        self.flip_after = flip_after

    async def __call__(self, sb, *, target=None, k=None):
        from farm.recipes.tdr import SuiteRun
        self.n += 1
        if self.n > self.flip_after:
            return SuiteRun(True, "5 passed in 0.1s", passed=5, total=5, pass_rate=1.0)
        return SuiteRun(True, PYTEST_LOG, passed=3, failed=2, total=5, pass_rate=0.6)


class TestTDR:
    def test_tdr_wraps_any_arm_and_keeps_one_envelope(self, farm_fakes, sandbox,
                                                      monkeypatch):
        suite = _FakeSuite(flip_after=1)
        monkeypatch.setattr("farm.recipes.tdr.run_suite", suite)
        arm = RECIPES["arm05-tdr"]
        res = run(arm.run(make_task(), sandbox))
        assert res.notes["tdr"]["base_arm"] == "arm05"
        assert res.notes["tdr"]["green"] is True
        assert res.notes["tdr"]["rounds_used"] == 1
        # ONE admission gate, not two
        assert [e for e, _ in farm_fakes.calls].count("require_fit") == 1

    def test_tdr_resends_only_the_digest(self, farm_fakes, sandbox, monkeypatch):
        monkeypatch.setattr("farm.recipes.tdr.run_suite", _FakeSuite(flip_after=1))
        res = run(RECIPES["arm05-tdr"].run(make_task(), sandbox))
        rnd = res.notes["tdr"]["rounds"][0]
        assert rnd["digest_chars"] < rnd["raw_log_chars"]
        assert rnd["reduction_x"] > 1.0
        assert rnd["failing_ids"] == ["tests/test_calc.py::test_divide",
                                      "tests/test_calc.py::test_add[2-2-5]"]
        assert res.notes["tdr"]["digest_share_of_log"] < 1.0

    def test_tdr_stops_at_max_rounds(self, farm_fakes, sandbox, monkeypatch):
        monkeypatch.setattr("farm.recipes.tdr.run_suite", _FakeSuite(flip_after=99))
        arm = TDR(RECIPES["arm05"], max_rounds=2, id="arm05-tdr2")
        res = run(arm.run(make_task(), sandbox))
        assert res.notes["tdr"]["rounds_used"] == 2
        assert res.notes["tdr"]["green"] is False
        assert "TESTS STILL FAILING" in res.answer

    def test_no_tests_is_recorded_not_silently_skipped(self, farm_fakes, sandbox,
                                                       monkeypatch):
        from farm.recipes.tdr import SuiteRun

        async def none(sb, *, target=None, k=None):
            return SuiteRun(True, "no tests ran", no_tests=True)

        monkeypatch.setattr("farm.recipes.tdr.run_suite", none)
        res = run(RECIPES["arm25"].run(make_task(), sandbox))
        assert "no tests" in res.notes["tdr"]["skipped"]

    def test_tdr_preserves_the_bases_dense_flag(self):
        assert RECIPES["arm19-tdr"].dense is False
        assert RECIPES["arm05-tdr"].dense is True

    def test_tdr_rejects_a_non_recipe(self):
        with pytest.raises(RecipeError):
            TDR("arm05")

    def test_arm25_is_a_tdr_and_names_its_comparison(self):
        assert isinstance(RECIPES["arm25"], TDR)
        assert "arm10" in RECIPES["arm25"].compare_to


# ==========================================================================
# 8. small shared helpers
# ==========================================================================
class TestHelpers:
    def test_extract_json_ignores_the_thinking_channel(self):
        raw = ('<think>maybe {"route": "trivial", "confidence": 0.1}</think>\n'
               '```json\n{"route": "coding", "confidence": 0.9}\n```')
        assert extract_json(raw) == {"route": "coding", "confidence": 0.9}

    def test_route_of_clamps_a_percentage(self):
        assert rbase.route_of({"route": "coding", "confidence": 95})[1] == 0.95
        assert rbase.route_of({"route": "coding", "confidence": "nonsense"})[1] == 0.0
        assert rbase.route_of({})[0] == "coding"

    def test_verdict_reads_the_last_ruling(self):
        assert verdict_of("I will say VERDICT: FAIL or VERDICT: PASS\nVERDICT: PASS")
        assert verdict_of("VERDICT: FAIL") is False
        assert verdict_of("STATUS: NOT_DONE") is False
        assert verdict_of("no ruling here") is None

    def test_every_router_constrains_the_decode(self):
        """A router that merely ASKS for JSON is a component that fails a third
        of the time. Measured on this box: qwen3-4b free-running spent its whole
        200-token budget inside <think> and returned an empty string."""
        import farm.recipes as pkg
        srcs = "".join((Path(pkg.__file__).parent / f"{m}.py").read_text()
                       for m in ("pairs", "trios", "swarms", "sequential"))
        assert srcs.count("prompts.ROUTER") == srcs.count("ROUTE_JSON_SCHEMA")
        assert srcs.count("prompts.ROUTER") == srcs.count("thinking=False")

    def test_json_say_sets_format_and_disables_thinking(self, farm_fakes, sandbox):
        seen = {}

        class Spy(FakeClient):
            async def chat(self, messages, tools=None, **kw):
                seen.update(kw)
                return await FakeClient.chat(self, messages, tools, **{})

        import farm.client as client_mod
        client_mod.LocalClient = Spy
        try:
            ctx = rbase.RunContext(recipe=RECIPES["arm05"], task=make_task(),
                                   sb=sandbox)
            ag = rbase.Agent(ctx, "router", "qwen3-4b", prompts.ROUTER,
                             thinking=False,
                             response_schema=prompts.ROUTE_JSON_SCHEMA)
            run(ag.json_say("classify", phase="route", required=("route",)))
        finally:
            client_mod.LocalClient = FakeClient
        assert seen["format"] is prompts.ROUTE_JSON_SCHEMA
        assert seen["think"] is False

    def test_think_is_never_sent_to_a_non_reasoning_model(self, farm_fakes, sandbox):
        ctx = rbase.RunContext(recipe=RECIPES["arm05"], task=make_task(), sb=sandbox)
        ag = rbase.Agent(ctx, "coder", "coder-3b", prompts.CODER, thinking=False)
        assert ag._decode_kw() == {}

    def test_wait_for_vram_release_settles_on_a_rising_read(self, monkeypatch):
        seq = iter([4481, 9000, 14267, 14267, 14267, 14267])
        monkeypatch.setattr(telemetry, "free_vram_mib", lambda: next(seq))
        monkeypatch.setattr(rbase.time, "sleep", lambda *_: None)
        assert rbase.wait_for_vram_release(poll_s=0) == 14267

    def test_router_prompt_demands_json_and_confidence(self):
        assert "confidence" in prompts.ROUTER
        assert "JSON" in prompts.ROUTER
        assert "prose" in prompts.ROUTER.lower()

    def test_prompts_are_centralised_not_inline(self):
        """No arm module may build a system prompt out of a bare f-string."""
        import farm.recipes as pkg
        for mod in ("single", "pairs", "trios", "swarms", "sparse",
                    "sequential", "escalation", "tdr"):
            src = (Path(pkg.__file__).parent / f"{mod}.py").read_text()
            assert "You are a" not in src, f"{mod}.py inlines a system prompt"


# ==========================================================================
# 9. LIVE -- one real arm, one real daemon
# ==========================================================================
def _daemon_up() -> bool:
    try:
        return runtime.server_up(timeout=3.0)
    except Exception:
        return False


@pytest.mark.live
@pytest.mark.skipif(not _daemon_up(), reason="ollama daemon not reachable")
class TestLiveArm05:
    """arm05 (4B router -> 7B worker), the cheapest arm that exercises two real
    models, a real tool loop, and the real admission gate."""

    def test_end_to_end(self, tmp_path, capsys):
        runtime.stop_all_models()                    # start from a clean GPU
        # The driver releases asynchronously: reading free VRAM immediately after
        # the unload saw 4,481 MiB where the settled value was 14,267 MiB, and the
        # admission gate then refused an arm that fits. Settle before admitting.
        free = rbase.wait_for_vram_release()
        assert free > 6000, f"only {free} MiB free after eviction; reclaim VRAM first"
        root = tmp_path / "ws"
        (root / "src").mkdir(parents=True)
        (root / "src" / "calc.py").write_text(
            "def add(a, b):\n    return a + b\n")
        sb = Sandbox(root, tmp_path / "audit.jsonl")
        task = make_task(
            prompt=("Read src/calc.py and add a function `multiply(a, b)` that returns "
                    "a * b. Keep the existing add() function. Then finish."),
            id="live-arm05", max_steps=8, timeout_s=420)

        res = asyncio.run(RECIPES["arm05"].run(task, sb))
        report = {
            "answer": res.answer[:400],
            "wall_s": res.wall_s,
            "input_tokens": res.input_tokens,
            "output_tokens": res.output_tokens,
            "model_invocations": res.model_invocations,
            "vram_peak_mib": res.vram_peak_mib,
            "free_vram_at_admission_mib": res.notes["free_vram_at_admission_mib"],
            "route": res.notes.get("route"),
            "per_model": res.per_model,
            "telemetry": res.telemetry,
            "touched": sorted(sb.touched),
        }
        (config.RESULTS_DIR / "live_arm05_smoke.json").write_text(
            json.dumps(report, indent=2, default=str))
        with capsys.disabled():
            print("\n=== LIVE arm05 ===\n" + json.dumps(report, indent=2, default=str))

        assert res.notes.get("failed") is not True, res.notes.get("failure")
        assert res.answer.strip(), "empty answer from a live run"
        assert res.stats, "no GenStats recorded"
        assert res.model_invocations >= 2
        assert res.output_tokens > 0, "token counts must be real, never estimated"
        assert all(getattr(s, "token_source", "") != "none" for s in res.stats), \
            "a GenStats came back without real prompt_eval_count/eval_count"
        assert res.telemetry["samples"] > 0
        assert res.telemetry["vram_mib"]["peak"] > 0
        assert res.notes["free_vram_at_admission_mib"] > 0
        assert set(res.per_model) == set(RECIPES["arm05"].models)
        assert res.notes["stopped_models_on_exit"] is True


def test_ok_results_never_drops_a_casualty_silently():
    """SPEC 257: the filter every parallel arm's results pass through.

    `ok_results` exists to turn a `gather` result into (label, text) pairs, and
    its docstring names the obligation: "noting every casualty". Dropping an
    exception is correct — a crashed agent has no text to contribute — but
    dropping it QUIETLY is not. An arm whose agents died would then look merely
    less productive, with nothing in the record to say three of its four models
    raised. Same shape as §256: the mutation is the job, the silence is the bug.
    """
    import threading

    from farm.recipes.base import ok_results

    class _Ctx:
        def __init__(self):
            self.notes = {}
            self._lock = threading.Lock()

        def append_note(self, key, value):
            self.notes.setdefault(key, []).append(value)

    ctx = _Ctx()
    boom = ValueError("model refused")
    out = ok_results(["fine", boom, None], ["a", "b", "c"], ctx, "review")

    assert [lbl for lbl, _ in out] == ["a", "c"], "the crashed agent has no text to add"
    assert dict(out)["a"] == "fine"
    assert dict(out)["c"] == "", "a None result is empty text, never the string 'None'"

    fails = ctx.notes.get("agent_failures") or []
    assert len(fails) == 1, "every casualty must be noted, and only casualties"
    assert fails[0]["agent"] == "b", "the note must name WHICH agent died"
    assert fails[0]["phase"] == "review", "...and in which phase"
    assert "ValueError" in fails[0]["error"] and "model refused" in fails[0]["error"], \
        "the note must carry the error, not merely that one happened"

    # nothing to report when nothing failed
    clean = _Ctx()
    assert ok_results(["x"], ["a"], clean, "build") == [("a", "x")]
    assert clean.notes == {}
