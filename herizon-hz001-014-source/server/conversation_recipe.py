"""Bounded, tool-free conversation using the operator's selected components.

This is deliberately separate from engineering recipe execution and does not
change tournament recipes or imply that their benchmark results cover chat.
"""
from __future__ import annotations

import asyncio
import time


async def run_conversation(recipe, messages: list[dict], emit=None, session_id: str | None = None):
    from farm.client import LocalClient
    from farm.recipes.base import RecipeResult
    from li.context import leading_system_message
    from li import request_context

    emit = emit or (lambda kind, data: None)
    overall_started = time.monotonic()
    emit("status", {"state": "loading", "note": "Checking selected model capacity"})
    await asyncio.to_thread(recipe._require_fit)
    slot_items = list(recipe.slots.items())
    roles = [role for role, _ in slot_items]
    models = [model for _, model in slot_items]
    answer, stats = "", []
    visible_first_token_ms = None
    first_activity_ms = None
    total_loading_ms = 0.0
    all_loads_measured = True
    contexts = getattr(recipe, "ctx_override", None) or {}
    operating = getattr(recipe, "operating_profile", None)
    team_log = []
    from li.herizon_identity import (
        collapse_repeated_paragraphs, conversation_run_indices,
        herizon_stage_handoff, herizon_stage_system, looks_like_work,
        parse_manager_assignments, parse_manager_board, repetition_detected,
        speakers_for_slots, stack_all_pairs, strip_prompt_echo, strip_speaker_heading,
        wants_team_collab,
    )
    speakers = speakers_for_slots(roles)
    stages = len(slot_items)
    latest_user = next((str(message.get("content", "")) for message in reversed(messages) if message.get("role") == "user"), "")
    routed = bool(getattr(recipe, "routed_conversation", False))
    run_indices = conversation_run_indices(latest_user, stages, routed=routed, roles=roles)
    sequential = getattr(recipe, "residency", None) == "sequential"
    crew_board = [{"role": role, "task": "idle", "status": "idle"} for role in roles]
    from li.rolling_context import RollingContextSession, compact_team_context
    session = RollingContextSession(session_id=session_id)
    session.init_session(
        title="Local Intelligence Session",
        query=latest_user,
        recipe_id=getattr(recipe, "id", "chat"),
        roles=roles,
        models=models,
    )
    routed_wrap = False
    loop_i = 0
    while loop_i < len(run_indices):
        index = run_indices[loop_i]
        model = models[index]
        system = herizon_stage_system(index, stages, models, speakers=speakers, roles=roles)
        turns = [dict(message) for message in messages]
        team_content = ""
        if loop_i:
            team_content = "\n\n".join(team_log) if routed and team_log else answer
            turns.append({"role": "assistant", "content": team_content})
            turns.append({"role": "user", "content": herizon_stage_handoff(index, stages, speakers=speakers, roles=roles)})
        context = contexts.get(roles[index] if index < len(roles) else "", None)
        if context is None:
            context = contexts.get(model, contexts.get("__all__", 16384))
        stage_messages = leading_system_message([{"role": "system", "content": system}, *turns])
        # Resolve the actual stage model off the event loop. Validated artifact
        # counters count content; per-message overhead and the policy margin
        # separately reserve chat-template space.
        policy_options = {"output_tokens": operating.output_tokens} if operating is not None else {}
        policy = await asyncio.to_thread(request_context.request_policy, model, context, **policy_options)
        def message_cost(turn):
            return policy.count(str(turn.get("content", ""))) + 32
        input_bound = await asyncio.to_thread(lambda: sum(map(message_cost, stage_messages)))
        last_user = max((position for position, turn in enumerate(messages) if turn.get("role") == "user"), default=0)
        removable = {id(turn) for turn in turns[:last_user] if turn.get("role") != "system"}
        dropped = 0
        while input_bound > policy.budget.input_limit and removable:
            position = next(position for position, turn in enumerate(stage_messages) if id(turn) in removable)
            removed = stage_messages.pop(position)
            removable.remove(id(removed))
            input_bound -= await asyncio.to_thread(message_cost, removed)
            dropped += 1
        if dropped:
            emit("status", {"state": "loading", "note": f"Using recent context; {dropped} older messages omitted from this request, full history preserved"})
        if input_bound > policy.budget.input_limit and loop_i and session.stage_records:
            non_team_cost = input_bound - (policy.count(team_content) + 32)
            target_budget = max(128, policy.budget.input_limit - non_team_cost - 16)
            speaker_name = speakers[index] if index < len(speakers) else f"Herizon {index + 1}"
            compacted_content, was_compacted, tokens_saved = compact_team_context(
                stage_records=session.stage_records,
                current_index=index,
                current_role=roles[index] if index < len(roles) else speaker_name,
                current_speaker=speaker_name,
                target_budget=target_budget,
                count_fn=policy.count,
                session=session,
            )
            if was_compacted:
                for turn in stage_messages:
                    if turn.get("role") == "assistant" and turn.get("content") == team_content:
                        turn["content"] = compacted_content
                        break
                input_bound = await asyncio.to_thread(lambda: sum(map(message_cost, stage_messages)))
                emit("status", {"state": "loading", "stage": index + 1, "stages": stages,
                                "model": model, "role": roles[index] if index < len(roles) else speaker_name,
                                "note": f"Context compacted for {speaker_name} ({policy.budget.input_limit} limit, {tokens_saved} tokens saved); full transcript persisted to {session.rolling_file_name}"})
        if input_bound > policy.budget.input_limit:
            raise RuntimeError("conversation context budget exceeded; start a new chat or shorten the request")
        generation = {"temperature": operating.temperature, "seed": operating.seed} if operating is not None else {}
        client = LocalClient(model, num_ctx=context, keep_alive=0 if sequential else "30m", **generation)
        if getattr(operating, "num_batch", None) is not None:
            client.extra_options["num_batch"] = operating.num_batch
        speaker = speakers[index] if index < len(speakers) else f"Herizon {index + 1}"
        stops = ["<|im_end|>", "<|endoftext|>", "<|im_start|>"]
        for name in speakers:
            if name != speaker:
                stops.append(f"\n{name}:")
                stops.append(f"{name}:")
        client.extra_options["stop"] = list(dict.fromkeys([*client.extra_options.get("stop", []), *stops]))
        client.extra_options["repeat_penalty"] = max(float(client.extra_options.get("repeat_penalty", 1.0)), 1.18)
        started = time.monotonic()
        pieces, final, first_token_ms = [], None, None
        stage_first_activity_ms, reasoning_seen = None, False
        stage = {"model": model, "stage": index + 1, "stages": stages,
                 "role": roles[index] if index < len(roles) else speaker, "crew_board": crew_board}
        emit("status", {"state": "loading", **stage,
                        "context_budget": {"requested_context": context,
                            "input_used": input_bound, "input_limit": policy.budget.input_limit,
                            "output_reserved": policy.budget.output_tokens,
                            "margin_tokens": policy.budget.margin_tokens,
                            "estimator": policy.estimator, "note": policy.note},
                        "note": "Preparing final answer" if index == run_indices[-1] else "Preparing draft"})
        upstream = client.chat_stream(stage_messages, max_tokens=policy.budget.output_tokens,
                                      think=operating.think if operating is not None else False)
        try:
            async for chunk in upstream:
                if chunk.get("error"):
                    err = str(chunk["error"])
                    if pieces and "output limit" in err.lower():
                        final = {"done": True, "done_reason": "stop"}
                        break
                    raise RuntimeError("selected model runtime error: " + err[:400])
                piece = (chunk.get("message") or {}).get("content", "")
                thinking = bool((chunk.get("message") or {}).get("thinking"))
                if (piece or thinking) and stage_first_activity_ms is None:
                    stage_first_activity_ms = (time.monotonic() - started) * 1000
                    if first_activity_ms is None:
                        first_activity_ms = (time.monotonic() - overall_started) * 1000
                if thinking and not reasoning_seen:
                    reasoning_seen = True
                    emit("status", {"state": "reasoning", **stage,
                        "first_activity_ms": first_activity_ms,
                        "stage_first_activity_ms": stage_first_activity_ms,
                        "generation_includes_reasoning": True,
                        "note": "Reasoning before the answer; you can cancel at any time"})
                if piece:
                    if first_token_ms is None:
                        first_token_ms = (time.monotonic() - started) * 1000
                        if visible_first_token_ms is None:
                            visible_first_token_ms = (time.monotonic() - overall_started) * 1000
                        emit("status", {"state": "generating" if index == run_indices[-1] else "reviewing",
                                        **stage, "first_token_ms": visible_first_token_ms,
                                        "stage_first_token_ms": first_token_ms})
                    pieces.append(piece)
                    joined = "".join(pieces)
                    if repetition_detected(joined):
                        collapsed = collapse_repeated_paragraphs(joined)
                        pieces = [collapsed]
                        emit("snapshot", {"content": collapsed, **stage})
                        final = {"done": True, "done_reason": "stop"}
                        break
                    emit("delta", {"content": piece, **stage})
                if chunk.get("done"): final = chunk
        finally:
            close = getattr(upstream, "aclose", None)
            if close is not None:
                await close()
        if final is None:
            raise RuntimeError("conversation stream ended without completion")
        if final.get("done_reason") == "length" and not pieces:
            raise RuntimeError("conversation reached its output limit; answer is incomplete")
        answer = strip_speaker_heading(
            collapse_repeated_paragraphs(strip_prompt_echo("".join(pieces).strip())), speaker)
        used_think = operating.think if operating is not None else False
        if not answer and used_think:
            # Reasoning-only turns (common on short follow-ups) must still speak.
            emit("status", {"state": "generating", **stage, "note": "Retrying audible reply"})
            upstream = client.chat_stream(stage_messages, max_tokens=policy.budget.output_tokens, think=False)
            try:
                async for chunk in upstream:
                    if chunk.get("error"):
                        raise RuntimeError("selected model runtime error: " + str(chunk["error"])[:400])
                    piece = (chunk.get("message") or {}).get("content", "")
                    if piece:
                        if first_token_ms is None:
                            first_token_ms = (time.monotonic() - started) * 1000
                            if visible_first_token_ms is None:
                                visible_first_token_ms = (time.monotonic() - overall_started) * 1000
                            emit("status", {"state": "generating" if index == run_indices[-1] else "reviewing",
                                            **stage, "first_token_ms": visible_first_token_ms,
                                            "stage_first_token_ms": first_token_ms})
                        pieces.append(piece)
                        emit("delta", {"content": piece, **stage})
                    if chunk.get("done"):
                        final = chunk
            finally:
                close = getattr(upstream, "aclose", None)
                if close is not None:
                    await close()
            answer = strip_speaker_heading(
                collapse_repeated_paragraphs(strip_prompt_echo("".join(pieces).strip())), speaker)
        if not answer:
            emit("status", {"state": "generating", **stage,
                            "note": f"{speaker} returned no text; continuing with teammates"})
        else:
            team_log.append(f"{speaker}:\n{answer}" if stages > 1 else answer)
            session.record_stage(
                index=index,
                stage_num=index + 1,
                total_stages=stages,
                role=roles[index] if index < len(roles) else speaker,
                speaker=speaker,
                model=model,
                content=answer,
            )
        duration = final.get("eval_duration")
        prompt_duration = final.get("prompt_eval_duration")
        prompt_measured = isinstance(prompt_duration, (int, float)) and prompt_duration > 0
        stage_loading_ms = final["load_duration"] / 1_000_000 if isinstance(final.get("load_duration"), (int, float)) else None
        if stage_loading_ms is None:
            all_loads_measured = False
        else:
            total_loading_ms += stage_loading_ms
        timing = {**stage, "first_token_ms": visible_first_token_ms,
                  "first_activity_ms": first_activity_ms,
                  "stage_first_activity_ms": stage_first_activity_ms,
                  "generation_includes_reasoning": reasoning_seen,
                  "stage_first_token_ms": first_token_ms, "stage_loading_ms": stage_loading_ms,
                  "loading_ms": total_loading_ms if all_loads_measured else None,
                  "elapsed_ms": (time.monotonic() - overall_started) * 1000,
                  "prompt_processing_ms": prompt_duration / 1_000_000 if prompt_measured else None,
                  "prompt_tokens_per_second": final.get("prompt_eval_count", 0) / (prompt_duration / 1_000_000_000) if prompt_measured else None,
                  "output_termination": final.get("done_reason"),
                  "tokens_per_second": final.get("eval_count", 0) / (duration / 1_000_000_000) if isinstance(duration, (int, float)) and duration > 0 else None}
        if isinstance(final.get("context_budget"), dict):
            timing["context_budget"] = final["context_budget"]
        emit("timing", timing)
        stats.append({**timing, "input_tokens": final.get("prompt_eval_count"),
                      "output_tokens": final.get("eval_count"), "wall_s": time.monotonic() - started})
        role_name = roles[index] if index < len(roles) else ""
        if routed and role_name in {"manager", "lead"} and loop_i == 0:
            crew_board = parse_manager_board(answer, roles)
            assigned = parse_manager_assignments(answer, roles)
            if not assigned and (looks_like_work(latest_user) or wants_team_collab(latest_user)):
                assigned = stack_all_pairs(roles)
                for extra in assigned:
                    if crew_board[extra]["status"] == "idle":
                        crew_board[extra]["task"] = "stacked work package"
                        crew_board[extra]["status"] = "queued"
            for extra in assigned:
                if extra not in run_indices:
                    run_indices.append(extra)
                    crew_board[extra]["status"] = "queued"
            if assigned and not routed_wrap:
                run_indices.append(0)
                routed_wrap = True
            emit("status", {"state": "reviewing", **stage, "crew_board": crew_board,
                            "note": "Manager assigned work" if assigned else "Manager holding the board"})
        elif routed and index < len(crew_board):
            crew_board[index]["status"] = "completed" if answer else "idle"
            emit("status", {"state": "reviewing", **stage, "crew_board": crew_board})
        loop_i += 1
    if not team_log:
        raise RuntimeError("selected model returned no conversational content")
    return RecipeResult(answer="\n\n".join(team_log), success=None, stats=stats, transcript=[], telemetry={},
                        models=list(dict.fromkeys(models)), residency=recipe.residency,
                        notes={"mode": "conversation", "tools": False, "retained_residency": not sequential,
                               "hats": roles, "ran_slots": run_indices, "crew_board": crew_board,
                               "routed": routed,
                               "rolling_context_file": str(session.session_file),
                               "latest_rolling_work_file": str(session.global_latest_file),
                               "compacted_stages": list(session.compacted_stages)})
