import asyncio
from types import SimpleNamespace


def test_herizon_identity_is_injected_and_knows_local_files(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    from li.herizon_identity import HERIZON_CHAT_SYSTEM
    captured = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
        async def chat_stream(self, messages, **kwargs):
            captured.append(messages)
            yield {"message": {"content": "I am Herizon."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots={"worker": "model"}, _require_fit=lambda: {}, residency="single")
    asyncio.run(run_conversation(recipe, [{"role": "user", "content": "Who are you?"}]))
    system = captured[0][0]["content"]
    assert captured[0][0]["role"] == "system"
    assert "Herizon" in system
    assert "This chat cannot run tools." not in system
    assert "Q-RAG" in system
    assert "desktop" in system.lower()
    assert "never say you lack a qrag system" in system.lower()
    assert "5070" in system
    assert ".manifest" in system.lower()
    assert "offline" in system.lower()
    assert HERIZON_CHAT_SYSTEM.splitlines()[0] in system
    assert "never quote" in system.lower() or "never recite" in system.lower()
    assert "do not invent" in system.lower()


def test_team_system_states_real_gpu_and_how_many_bots(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    captured = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
        async def chat_stream(self, messages, **kwargs):
            captured.append(messages)
            yield {"message": {"content": "Three of us on the 5070 Ti."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(
        slots={"a": "qwen3.5:4b", "b": "qwen3.5:4b-code", "c": "qwen2.5-coder:3b-instruct-q4_K_M"},
        _require_fit=lambda: {}, residency="concurrent")
    asyncio.run(run_conversation(recipe, [{"role": "user", "content": "How many AI are running?"}]))
    system = captured[0][0]["content"]
    assert "5070" in system
    assert "slot 1 of 3" in system
    assert "qwen3.5:4b" in system
    assert "not a 70B" in system.lower() or "not a 70b" in system.lower()
    assert "6900" in system


def test_addressed_scout_runs_only_that_stage(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    from li.herizon_identity import addressed_stage
    used = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
            used.append(key)
        async def chat_stream(self, messages, **kwargs):
            yield {"message": {"content": "Scout found the file."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots={"a": "lead-tag", "b": "review-tag", "c": "scout-tag"},
                             _require_fit=lambda: {}, residency="single")
    assert addressed_stage("Scout, look on the desktop", 3) == 2
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "Scout, look on the desktop"}]))
    assert used == ["scout-tag"]
    assert "Scout found the file." in result.answer


def test_empty_lead_does_not_abort_teammates(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    used = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
            used.append(key)
        async def chat_stream(self, messages, **kwargs):
            if self.tag == "lead-tag":
                yield {"message": {"content": ""}, "done": True, "done_reason": "stop"}
                return
            yield {"message": {"content": "Reviewer checking in."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots={"a": "lead-tag", "b": "review-tag", "c": "scout-tag"},
                             _require_fit=lambda: {}, residency="single")
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "What model are you?"}]))
    assert "lead-tag" in used and "review-tag" in used
    assert "Reviewer checking in." in result.answer


def test_talking_to_scout_runs_only_scout(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    used = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
            used.append(key)
        async def chat_stream(self, messages, **kwargs):
            yield {"message": {"content": "Scout here. I think we should look first."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots={"a": "lead-tag", "b": "review-tag", "c": "scout-tag"},
                             _require_fit=lambda: {}, residency="single")
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "So, what about you, Scout? What do you think?"}]))
    assert used == ["scout-tag"]
    assert "Scout here." in result.answer


def test_yeah_reviewer_runs_only_reviewer(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    from li.herizon_identity import addressed_stage, conversation_run_indices, strip_speaker_heading
    used = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
            used.append(key)
        async def chat_stream(self, messages, **kwargs):
            yield {"message": {"content": "Herizon Reviewer: Herizon Reviewer, all good."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots={"a": "lead-tag", "b": "review-tag", "c": "scout-tag"},
                             _require_fit=lambda: {}, residency="single")
    assert addressed_stage("Yeah reviewer what's going on", 3) == 1
    assert addressed_stage("So, what about you, Scout? What do you think?", 3) == 2
    assert addressed_stage("While I'm talking to Scout now.", 3) == 2
    assert addressed_stage("Okay, what about the reviewer?", 3) == 1
    assert conversation_run_indices("So, what about you, Scout? What do you think?", 3) == [2]
    assert conversation_run_indices("Okay, what about the reviewer?", 3) == [1]
    assert addressed_stage("Hey, Lee, how many AI are running?", 3) == 0
    assert conversation_run_indices("What's going on", 3) == [0, 1, 2]
    assert conversation_run_indices("work together on this", 3) == [0, 1, 2]
    assert conversation_run_indices("review this complete source", 3) == [0, 1, 2]
    assert conversation_run_indices("find the resume on the desktop", 3) == [0, 1, 2]
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "Yeah reviewer what's going on"}]))
    assert used == ["review-tag"]
    assert result.answer.count("Herizon Reviewer:") == 1
    assert "all good." in result.answer
    assert strip_speaker_heading("Herizon Reviewer: Herizon Reviewer, all good.", "Herizon Reviewer") == "all good."


def test_repeated_team_paragraphs_are_collapsed_once():
    from li.herizon_identity import collapse_repeated_paragraphs, repetition_detected
    paragraph = (
        "The file that opened on your desktop was Resume_Jarvis_2026_Updated.pdf. "
        "This is a PDF file. When you double-click a PDF on Windows, it opens in Adobe."
    )
    looping = "\n\n".join(
        [f"Herizon Lead: {paragraph}", f"Herizon Reviewer: {paragraph}", f"Herizon Scout: {paragraph}"] * 4
    )
    assert repetition_detected(looping)
    collapsed = collapse_repeated_paragraphs(looping)
    assert collapsed.count("This is a PDF file") == 1
    assert "Resume_Jarvis_2026_Updated.pdf" in collapsed


def test_prompt_echo_is_stripped_to_a_short_herizon_reply():
    from li.herizon_identity import strip_prompt_echo
    dumped = (
        "You are Herizon, the local presence for Local Intelligence on this Windows PC owned by JE Horizon LLC. "
        "This chat does not leave the PC. Never say you lack a QRAG system. "
        "Each local drive root carries a file inventory: .MANIFEST.paths.txt"
    )
    assert strip_prompt_echo(dumped) == "I'm Herizon. What should we work on?"
    assert strip_prompt_echo("I'm Herizon.") == "I'm Herizon."


def test_empty_thinking_turn_retries_without_think(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    calls = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
        async def chat_stream(self, messages, **kwargs):
            calls.append(kwargs)
            if kwargs.get("think"):
                yield {"message": {"thinking": "private reasoning"}, "done": True, "done_reason": "stop"}
                return
            yield {"message": {"content": "I am Herizon, running locally."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    profile = SimpleNamespace(think=True, temperature=0, seed=73, output_tokens=2048)
    recipe = SimpleNamespace(slots={"worker": "model"}, _require_fit=lambda: {}, residency="single",
                             operating_profile=profile)
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "with your abilities."}]))
    assert result.answer == "I am Herizon, running locally."
    assert calls[0]["think"] is True
    assert calls[1]["think"] is False


def test_operating_conversation_preserves_measured_reasoning_and_output_settings(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    calls, events = [], []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
            calls.append(kwargs)
        async def chat_stream(self, messages, **kwargs):
            calls.append(kwargs)
            yield {"message": {"thinking": "private reasoning never sent to clients"}, "done": False}
            yield {"message": {"content": "Complete answer."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    profile = SimpleNamespace(think=True, temperature=0, seed=73, output_tokens=2048)
    recipe = SimpleNamespace(slots={"worker": "unregistered-test-model"}, _require_fit=lambda: {},
        residency="single", ctx_override={"__all__": 32768}, operating_profile=profile)
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "Compute carefully."}],
        emit=lambda kind, data: events.append((kind, data))))
    assert result.answer == "Complete answer."
    assert calls[0]["temperature"] == 0 and calls[0]["seed"] == 73
    assert calls[1] == {"think": True, "max_tokens": 2048}
    budgets = [data["context_budget"] for _, data in events if "context_budget" in data]
    assert budgets[0]["output_reserved"] == 2048
    reasoning = [data for kind, data in events if kind == "status" and data.get("state") == "reasoning"]
    assert len(reasoning) == 1
    assert reasoning[0]["stage_first_activity_ms"] >= 0
    assert "private reasoning" not in str(events)
    assert result.stats[0]["stage_first_activity_ms"] <= result.stats[0]["stage_first_token_ms"]
    assert result.stats[0]["generation_includes_reasoning"] is True


def test_stage_uses_model_counter_and_reserves_small_window_output(monkeypatch):
    from server.conversation_recipe import run_conversation
    from li import request_context
    from li.context_policy import allocate_budget
    from farm import client
    observed = []
    monkeypatch.setattr(request_context, "request_policy", lambda model, context: SimpleNamespace(
        count=lambda text: len(text) // 10 + 1, budget=allocate_budget(context, 1024),
        estimator="test-counter", note=None))
    class Client:
        def __init__(self, model, **kwargs):
            self.tag, self.extra_options = model, {}
            observed.append(kwargs)
        async def chat_stream(self, messages, **kwargs):
            assert len(messages[-1]["content"]) == 10000
            observed.append(kwargs)
            yield {"message": {"content": "Complete answer."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots={"worker": "model"}, _require_fit=lambda: {},
                             residency="single", ctx_override={"__all__": 4096})
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "x" * 10000}]))
    assert result.answer == "Complete answer."
    assert observed[0]["num_ctx"] == 4096
    assert observed[1]["max_tokens"] == 1024


def test_long_current_request_reaches_reviewer_once_without_journal_mutation(monkeypatch):
    """Duplicating the current request wastes half the reviewer's real window."""
    from server.conversation_recipe import run_conversation
    from farm import client
    calls = []
    request = "Review this complete source: " + "x" * 20000
    messages = [{"role": "user", "content": request}]
    class Client:
        def __init__(self, key, **kwargs): self.tag, self.extra_options = key, {}
        async def chat_stream(self, turns, **kwargs):
            calls.append(turns)
            yield {"message": {"content": "Complete draft."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots={"builder": "unknown-builder", "reviewer": "unknown-reviewer"},
        _require_fit=lambda: {}, residency="concurrent", ctx_override={"__all__": 32768})
    result = asyncio.run(run_conversation(recipe, messages))
    assert "Complete draft." in result.answer
    assert len(calls) == 2
    assert sum(turn["content"].count(request) for turn in calls[1]) == 1
    assert calls[1][-2]["role"] == "assistant"
    assert "Complete draft." in calls[1][-2]["content"]
    assert messages == [{"role": "user", "content": request}]


def test_conversation_uses_selected_components_without_tools_or_eviction(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    calls = []
    class Client:
        def __init__(self, key, **kwargs):
            self.key, self.tag, self.extra_options = key, "Qwen2.5-Coder", {}
        async def chat_stream(self, messages, **kwargs):
            assert kwargs == {"max_tokens": 4096, "think": False}
            assert "<|im_end|>" in self.extra_options["stop"]
            assert self.extra_options["repeat_penalty"] >= 1.1
            calls.append((self.key, messages))
            yield {"message": {"content": "Hello there."}, "done": True, "done_reason": "stop", "eval_count": 3, "prompt_eval_count": 5}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(models=["builder-tag", "critic-tag"], slots={"builder": "builder-tag", "critic": "critic-tag"},
                             _require_fit=lambda: {"mode": "concurrent"}, residency="concurrent", ctx_override={"__all__": 16384})
    messages = [{"role": "user", "content": "Say hello."}]
    result = asyncio.run(run_conversation(recipe, messages))
    assert "Hello there." in result.answer
    assert "Herizon Lead" in result.answer and "Herizon Reviewer" in result.answer
    assert [key for key, _ in calls] == ["builder-tag", "critic-tag"]
    assert result.notes["mode"] == "conversation"
    assert calls[1][1][-2]["role"] == "assistant"
    assert "Hello there." in calls[1][1][-2]["content"]
    assert "Hello there." not in calls[1][1][-1]["content"]
    assert "Teammate turn" in calls[1][1][-1]["content"]
    assert sum(turn["content"].count("Say hello.") for turn in calls[1][1]) == 1
    assert calls[0][1][-1] == messages[0]
    assert messages == [{"role": "user", "content": "Say hello."}]


def test_stage_refuses_oversized_context_before_runtime(monkeypatch):
    import pytest
    from server.conversation_recipe import run_conversation
    from farm import client
    class Client:
        def __init__(self, *args, **kwargs): self.tag, self.extra_options = "model", {}
        async def chat_stream(self, *args, **kwargs):
            raise AssertionError("oversized input reached model")
            yield {}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots={"worker": "model"}, _require_fit=lambda: {},
                             residency="single", ctx_override={"__all__": 8192})
    with pytest.raises(RuntimeError, match="context budget"):
        asyncio.run(run_conversation(recipe, [{"role": "user", "content": "x" * 9000}]))


def test_final_stage_streams_before_completion_and_closes_on_cancel(monkeypatch):
    """Buffering deltas or leaking the active upstream fails before its finish gate opens."""
    from server.conversation_recipe import run_conversation
    from farm import client
    async def scenario():
        first, release, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        events = []
        class Client:
            def __init__(self, key, **kwargs):
                self.tag, self.extra_options = key, {}
            async def chat_stream(self, messages, **kwargs):
                try:
                    yield {"message": {"content": "draft" if self.tag == "builder" else "Final "}}
                    if self.tag == "critic":
                        await release.wait()
                    yield {"done": True, "done_reason": "stop"}
                finally:
                    if self.tag == "critic": closed.set()
        monkeypatch.setattr(client, "LocalClient", Client)
        recipe = SimpleNamespace(slots={"builder": "builder", "critic": "critic"},
                                 _require_fit=lambda: {}, residency="concurrent")
        def emit(kind, data):
            events.append((kind, data))
            if kind == "delta" and data.get("content") == "Final ":
                first.set()
        task = asyncio.create_task(run_conversation(recipe, [{"role": "user", "content": "hello"}], emit=emit))
        await asyncio.wait_for(first.wait(), .5)
        assert not task.done()
        streamed = [data["content"] for kind, data in events if kind == "delta"]
        assert "draft" in streamed and "Final " in streamed
        task.cancel()
        import pytest
        with pytest.raises(asyncio.CancelledError): await task
        assert closed.is_set()
    asyncio.run(scenario())


def test_conversation_reports_measured_runtime_timings(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    events = []
    class Client:
        def __init__(self, key, **kwargs): self.tag, self.extra_options = key, {}
        async def chat_stream(self, *args, **kwargs):
            yield {"message": {"content": "Hello"}, "done": True, "done_reason": "stop",
                   "load_duration": 200_000_000, "eval_duration": 2_000_000_000, "eval_count": 10,
                   "prompt_eval_duration": 500_000_000, "prompt_eval_count": 100,
                   "context_budget": {"requested_context": 16384, "effective_context": 16384}}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots={"worker": "model"}, _require_fit=lambda: {}, residency="single")
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "hello"}],
                                         emit=lambda kind, data: events.append((kind, data))))
    timing = [data for kind, data in events if kind == "timing"][-1]
    assert timing["loading_ms"] == 200
    assert timing["tokens_per_second"] == 5
    assert timing["prompt_tokens_per_second"] == 200
    assert timing["prompt_processing_ms"] == 500
    assert timing["output_termination"] == "stop"
    assert timing["context_budget"]["effective_context"] == 16384
    assert timing["first_token_ms"] >= 0
    assert result.stats[0]["loading_ms"] == 200


def test_old_history_is_bounded_without_losing_latest_request(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    observed, events = [], []
    class Client:
        def __init__(self, key, **kw): self.tag, self.extra_options = key, {}
        async def chat_stream(self, messages, **kw):
            observed.extend(messages)
            yield {"message": {"content": "answer"}, "done": True}
    monkeypatch.setattr(client, "LocalClient", Client)
    messages = [{"role": "user" if index % 2 == 0 else "assistant", "content": str(index) + "x" * 1000} for index in range(20)]
    messages.append({"role": "user", "content": "latest request must remain"})
    recipe = SimpleNamespace(slots={"worker": "model"}, _require_fit=lambda: {}, residency="single", ctx_override={"__all__": 8192})
    result = asyncio.run(run_conversation(recipe, messages, emit=lambda kind, data: events.append((kind, data))))
    assert result.answer == "answer"
    assert observed[-1]["content"] == "latest request must remain"
    budget = next(data["context_budget"] for kind, data in events if "context_budget" in data)
    assert budget["requested_context"] == 8192
    assert budget["output_reserved"] == 2048
    assert budget["margin_tokens"] == 256
    assert sum(len(m["content"].encode()) + 32 for m in observed) == budget["input_used"]
    assert budget["input_used"] + budget["output_reserved"] + budget["margin_tokens"] <= 8192
    assert len(messages) == 21
    assert any(kind == "status" and "history" in data.get("note", "").lower() for kind, data in events)


def test_team_timings_include_draft_latency_and_all_model_loads(monkeypatch):
    from server import conversation_recipe
    from farm import client
    clock = [0.0]
    events = []
    monkeypatch.setattr(conversation_recipe.time, "monotonic", lambda: clock[0])
    class Client:
        def __init__(self, key, **kw): self.tag, self.extra_options = key, {}
        async def chat_stream(self, *args, **kw):
            clock[0] += 5 if self.tag == "draft" else 2
            yield {"message": {"content": self.tag}}
            clock[0] += 1
            yield {"done": True, "load_duration": 200_000_000,
                   "eval_duration": 1_000_000_000, "eval_count": 10}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots={"builder": "draft", "critic": "final"},
                             _require_fit=lambda: {}, residency="concurrent")
    asyncio.run(conversation_recipe.run_conversation(recipe, [{"role": "user", "content": "hello"}],
                emit=lambda kind, data: events.append((kind, data))))
    timings = [data for kind, data in events if kind == "timing"]
    assert timings[0]["first_token_ms"] == 5000
    assert timings[-1]["first_token_ms"] == 5000
    assert timings[-1]["stage_first_token_ms"] == 2000
    assert timings[-1]["loading_ms"] == 400


BUSINESS_SLOTS = {
    "lead": "qwen35-4b",
    "reviewer": "polaris-4b",
    "research": "coder-3b",
    "ops": "qwen35-4b",
    "finance": "polaris-4b",
}


def test_business_crew_defaults_to_lead_and_reviewer_unless_named(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    from li.herizon_identity import addressed_stage, conversation_run_indices
    used = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
            used.append(key)
        async def chat_stream(self, messages, **kwargs):
            yield {"message": {"content": f"{self.tag} checking in."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots=dict(BUSINESS_SLOTS), _require_fit=lambda: {}, residency="concurrent")
    assert conversation_run_indices("What's going on", 3) == [0, 1, 2]
    assert conversation_run_indices("What's going on", 5) == [0, 1]
    assert conversation_run_indices("work together on this", 5) == [0, 1, 2, 3, 4]
    assert addressed_stage("Hey ops, what's the schedule?", 5) == 3
    assert addressed_stage("Finance, check the quote", 5) == 4
    assert addressed_stage("talking to research now", 5) == 2
    assert addressed_stage("Scout, look on the desktop", 5) == 2
    assert addressed_stage("Hey ops, what's the schedule?", 3) is None
    assert addressed_stage("I need to research this later", 5) is None
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "What's the shop status?"}]))
    assert used == ["qwen35-4b", "polaris-4b"]
    assert "Herizon Lead" in result.answer and "Herizon Reviewer" in result.answer
    assert "Herizon Ops" not in result.answer


def test_business_crew_keeps_duplicate_hats_and_runs_named_ops(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    used, systems = [], []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
            used.append(key)
        async def chat_stream(self, messages, **kwargs):
            systems.append(messages[0]["content"])
            yield {"message": {"content": "Schedule is on the floor."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots=dict(BUSINESS_SLOTS), _require_fit=lambda: {}, residency="concurrent")
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "Hey ops, what's the schedule?"}]))
    assert used == ["qwen35-4b"]
    assert "Herizon Ops" in result.answer
    assert "you are herizon ops" in systems[0].lower()
    assert "slot 4 of 5" in systems[0]


def test_business_crew_team_collab_runs_all_five_hats(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    used = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
            used.append(key)
        async def chat_stream(self, messages, **kwargs):
            yield {"message": {"content": f"{self.tag} ready."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots=dict(BUSINESS_SLOTS), _require_fit=lambda: {}, residency="concurrent")
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "work together on this quote"}]))
    assert used == ["qwen35-4b", "polaris-4b", "coder-3b", "qwen35-4b", "polaris-4b"]
    assert "Herizon Research" in result.answer
    assert "Herizon Finance" in result.answer
    assert result.notes["hats"] == ["lead", "reviewer", "research", "ops", "finance"]
    assert result.notes["ran_slots"] == [0, 1, 2, 3, 4]
    assert result.models == ["qwen35-4b", "polaris-4b", "coder-3b"]


ROUTED_SLOTS = {
    "manager": "coder-7b",
    "alpha": "qwen35-4b",
    "alpha_review": "gemma-4b",
    "beta": "polaris-4b",
    "beta_review": "llama-3b",
    "gamma": "xlam-3b-fc",
    "gamma_review": "coder-3b",
}


def test_manager_routes_a_pair_coder_then_different_family_reviewer(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    from li.herizon_identity import parse_manager_assignments
    used = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
            used.append(key)
        async def chat_stream(self, messages, **kwargs):
            if self.tag == "coder-7b" and used.count("coder-7b") == 1:
                yield {"message": {"content": (
                    "I'll give this to Alpha.\n\nBOARD\nalpha: implement the parser\nbeta: idle\ngamma: idle"
                )}, "done": True, "done_reason": "stop"}
                return
            yield {"message": {"content": f"{self.tag} done."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    board = "BOARD\nalpha: implement the parser\nbeta: idle\ngamma: idle"
    assert parse_manager_assignments(board, list(ROUTED_SLOTS)) == [1, 2]
    recipe = SimpleNamespace(slots=dict(ROUTED_SLOTS), _require_fit=lambda: {},
                             residency="sequential", routed_conversation=True,
                             ctx_override={"__all__": 8192, "coder-7b": 32768})
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "Add a parser."}]))
    assert used[0] == "coder-7b"
    assert used[1] == "qwen35-4b"
    assert used[2] == "gemma-4b"
    assert used.count("coder-7b") == 2
    assert "polaris-4b" not in used
    assert result.notes["routed"] is True


def test_routed_crew_stays_on_manager_when_board_is_idle(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    used = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
            used.append(key)
        async def chat_stream(self, messages, **kwargs):
            yield {"message": {"content": "Morning.\n\nBOARD\nalpha: idle\nbeta: idle\ngamma: idle"},
                   "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots=dict(ROUTED_SLOTS), _require_fit=lambda: {},
                             residency="sequential", routed_conversation=True)
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "Good morning."}]))
    assert used == ["coder-7b"]
    assert "Herizon Manager" in result.answer
    assert result.notes["ran_slots"] == [0]


def test_work_request_with_idle_board_stacks_all_three_pairs(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    used = []
    class Client:
        def __init__(self, key, **kwargs):
            self.tag, self.extra_options = key, {}
            used.append(key)
        async def chat_stream(self, messages, **kwargs):
            if self.tag == "coder-7b" and used.count("coder-7b") == 1:
                yield {"message": {"content": "On it.\n\nBOARD\nalpha: idle\nbeta: idle\ngamma: idle"},
                       "done": True, "done_reason": "stop"}
                return
            yield {"message": {"content": f"{self.tag} done."}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client, "LocalClient", Client)
    recipe = SimpleNamespace(slots=dict(ROUTED_SLOTS), _require_fit=lambda: {},
                             residency="sequential", routed_conversation=True)
    result = asyncio.run(run_conversation(recipe, [{"role": "user", "content": "Implement the parser and write tests."}]))
    assert used[0] == "coder-7b"
    assert "qwen35-4b" in used and "gemma-4b" in used
    assert "polaris-4b" in used and "llama-3b" in used
    assert "xlam-3b-fc" in used and "coder-3b" in used
    assert "qwen3-4b" not in used
    assert used.count("coder-7b") == 2
    assert result.notes["ran_slots"] == [0, 1, 2, 3, 4, 5, 6, 0]


def test_retrieval_system_context_is_merged_into_single_leading_message(monkeypatch):
    from server.conversation_recipe import run_conversation
    from farm import client
    calls = []
    class Client:
        def __init__(self, key, **kw): self.tag, self.extra_options = key, {}
        async def chat_stream(self, messages, **kw):
            calls.append(messages)
            assert [i for i, message in enumerate(messages) if message["role"] == "system"] == [0]
            assert "verified reference canary" in messages[0]["content"]
            yield {"message": {"content": "answer"}, "done": True}
    monkeypatch.setattr(client, "LocalClient", Client)
    messages = [{"role": "user", "content": "old question"}, {"role": "assistant", "content": "old answer"},
                {"role": "system", "content": "verified reference canary"}, {"role": "user", "content": "new question"}]
    recipe = SimpleNamespace(slots={"worker": "model"}, _require_fit=lambda: {}, residency="single")
    asyncio.run(run_conversation(recipe, messages))
    assert len(messages) == 4 and messages[2]["role"] == "system"
    assert calls[0][-1]["content"] == "new question"


def test_multi_stage_context_compaction_prevents_overflow_and_persists_to_disk(monkeypatch, tmp_path):
    from pathlib import Path
    from server.conversation_recipe import run_conversation
    from farm import client
    calls = []
    events = []
    stage_outputs = [
        "Manager planning.\n\nBOARD\nalpha: build subsystem A\nbeta: build subsystem B\n",
        "Alpha output:\n" + ("x = 10\n" * 400),
        "Alpha review:\n" + ("Critique of alpha code.\n" * 200),
        "Beta output:\n" + ("y = 20\n" * 400),
        "Beta review:\nFinal verification.",
    ]
    call_idx = 0

    class Client:
        def __init__(self, key, **kw):
            self.tag, self.extra_options = key, {}
        async def chat_stream(self, messages, **kw):
            nonlocal call_idx
            calls.append((self.tag, messages))
            out = stage_outputs[call_idx] if call_idx < len(stage_outputs) else "Done"
            call_idx += 1
            yield {"message": {"content": out}, "done": True, "done_reason": "stop"}

    monkeypatch.setattr(client, "LocalClient", Client)
    slots = {
        "manager": "coder-7b",
        "alpha": "qwen35-4b",
        "alpha_review": "gemma-4b",
        "beta": "polaris-4b",
        "beta_review": "llama-3b",
    }
    recipe = SimpleNamespace(
        slots=slots,
        _require_fit=lambda: {},
        residency="sequential",
        routed_conversation=True,
        ctx_override={"__all__": 8192},
    )
    result = asyncio.run(run_conversation(
        recipe,
        [{"role": "user", "content": "Build both subsystems and review"}],
        emit=lambda k, d: events.append((k, d)),
        session_id="compaction_integration_test",
    ))
    assert result is not None
    assert len(calls) == 6
    # Confirm compaction event was emitted
    compact_events = [data for kind, data in events if kind == "status" and "Context compacted" in data.get("note", "")]
    assert len(compact_events) >= 1
    # Confirm notes point to valid rolling work file
    rolling_file = Path(result.notes["rolling_context_file"])
    assert rolling_file.exists()
    content = rolling_file.read_text(encoding="utf-8")
    assert "Stage 1/5: Herizon Manager" in content
    assert "Stage 4/5: Herizon Beta" in content
    assert "Stage 5/5: Herizon Beta Review" in content
    assert len(result.notes["compacted_stages"]) >= 1


def test_manager_board_parsing_markdown_formatting():
    from li.herizon_identity import parse_manager_assignments, parse_manager_board
    roles = ["manager", "alpha", "alpha_review", "beta", "beta_review", "gamma", "gamma_review"]
    text = (
        "Herizon Manager:\n"
        "Understood! I'll put the work on the crew_test desktop for review once completed.\n\n"
        "**BOARD:**\n"
        "- **Alpha:** Qwen 3.5 4B + Gemma review.\n"
        "- **Beta:** Polaris 4B + Llama review.\n"
        "- **Gamma:** xLAM 3B tools + Coder-3B review.\n\n"
        "I'll keep you updated on their progress."
    )
    board = parse_manager_board(text, roles)
    assert board[1]["task"] == "Qwen 3.5 4B + Gemma review."
    assert board[1]["status"] == "queued"
    assert board[3]["task"] == "Polaris 4B + Llama review."
    assert board[5]["task"] == "xLAM 3B tools + Coder-3B review."
    assigned = parse_manager_assignments(text, roles)
    assert assigned == [1, 2, 3, 4, 5, 6]

