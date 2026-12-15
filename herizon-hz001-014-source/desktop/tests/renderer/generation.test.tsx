import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useGeneration } from "../../src/renderer/features/generation/useGeneration";
import type { GenerationEvent, LocalIntelligenceApi } from "../../src/shared/contracts";

describe("useGeneration", () => {
  it.each([
    [{ model: "farm/operating:qwen38-q2-24k-b128-reasoning-v1", arm: "current::qwen38-q2-16k" }, "farm/operating:qwen38-q2-24k-b128-reasoning-v1"],
    [{ model: "farm/auto", arm: "arm25", route: { selected_route: "farm/arm:arm25" } }, "farm/arm:arm25"],
  ])("retains the resolved public route for live model provenance", async (metadata, expected) => {
    let emit!: (event: GenerationEvent) => void;
    window.localIntelligence = { generations: {
      start: vi.fn().mockResolvedValue({ id: "identity", state: "queued" }),
      subscribe: vi.fn((_id, handler) => { emit = handler; return vi.fn(); })
    } } as unknown as LocalIntelligenceApi;
    const { result } = renderHook(() => useGeneration({ onComplete: vi.fn() }));
    await act(() => result.current.start({}));
    act(() => emit({ seq: 1, type: "meta", data: metadata }));
    expect(result.current.actualModel).toBe(expected);
  });
  it("replaces partial text from a replay snapshot and appends only subsequent deltas", async () => {
    let emit!: (event: GenerationEvent) => void;
    window.localIntelligence = { generations: { start: vi.fn().mockResolvedValue({ id: "replay", state: "queued" }),
      subscribe: vi.fn((_id, handler) => { emit = handler; return vi.fn(); }) } } as unknown as LocalIntelligenceApi;
    const { result } = renderHook(() => useGeneration({ onComplete: vi.fn() }));
    await act(() => result.current.start({}));
    act(() => emit({ seq: 1, type: "delta", data: { content: "Prefix" } }));
    act(() => emit({ seq: 300, type: "snapshot" as any, data: { content: "Prefix recovered" } }));
    act(() => emit({ seq: 301, type: "delta", data: { content: " end" } }));
    expect(result.current.text).toBe("Prefix recovered end");
  });
  it("does not resurrect a cancelled job when a late delta arrives", async () => {
    let emit!: (event: GenerationEvent) => void;
    window.localIntelligence = { generations: { start: vi.fn().mockResolvedValue({ id: "cancelled", state: "queued" }),
      cancel: vi.fn().mockResolvedValue({ id: "cancelled", state: "cancelled" }),
      subscribe: vi.fn((_id, handler) => { emit = handler; return vi.fn(); }) } } as unknown as LocalIntelligenceApi;
    const { result } = renderHook(() => useGeneration({ onComplete: vi.fn() }));
    await act(() => result.current.start({}));
    await act(() => result.current.cancel());
    act(() => emit({ seq: 1, type: "delta", data: { content: "late" } }));
    expect(result.current.state).toBe("cancelled");
    expect(result.current.text).toBe("");
  });
  it("retains loading and review phases and measured timing without treating them as prose", async () => {
    let emit!: (event: GenerationEvent) => void;
    window.localIntelligence = { generations: { start: vi.fn().mockResolvedValue({ id: "timed", state: "queued" }),
      subscribe: vi.fn((_id, handler) => { emit = handler; return vi.fn(); }) } } as unknown as LocalIntelligenceApi;
    const { result } = renderHook(() => useGeneration({ onComplete: vi.fn() }));
    await act(() => result.current.start({}));
    act(() => emit({ seq: 1, type: "status", data: { state: "loading", stage: 1, stages: 2 } }));
    expect(result.current.state).toBe("loading");
    expect(result.current.usage).toMatchObject({ stage: 1, stages: 2 });
    act(() => emit({ seq: 2, type: "timing" as any, data: { loading_ms: 400, first_token_ms: 700 } }));
    expect(result.current.usage).toMatchObject({ loading_ms: 400, first_token_ms: 700 });
    act(() => emit({ seq: 3, type: "status", data: { state: "reviewing" } }));
    expect(result.current.state).toBe("reviewing");
    act(() => emit({ seq: 4, type: "status", data: { state: "reasoning", first_activity_ms: 300 } }));
    expect(result.current.state).toBe("reasoning");
    expect(result.current.usage.first_activity_ms).toBe(300);
    expect(result.current.text).toBe("");
  });
  it("latches cancellation while start is still resolving and cancels the returned job", async () => {
    let resolveStart!: (value: { id: string; state: string }) => void;
    const start = vi.fn().mockReturnValue(new Promise((resolve) => { resolveStart = resolve; }));
    const cancel = vi.fn().mockResolvedValue({ id: "late-job", state: "cancelled" });
    const subscribe = vi.fn().mockReturnValue(vi.fn());
    window.localIntelligence = { generations: { start, cancel, subscribe } } as unknown as LocalIntelligenceApi;
    const { result } = renderHook(() => useGeneration({ onComplete: vi.fn() }));

    let starting!: Promise<boolean>;
    act(() => { starting = result.current.start({ model: "farm/auto", messages: [] }); });
    await act(() => result.current.cancel());
    expect(result.current.state).toBe("cancelling");
    await act(async () => { resolveStart({ id: "late-job", state: "queued" }); await starting; });

    expect(cancel).toHaveBeenCalledWith("late-job");
    expect(subscribe).not.toHaveBeenCalled();
    expect(result.current.state).toBe("cancelled");
  });

  it("accumulates ordered deltas once and exposes sources, usage, and completion", async () => {
    let emit!: (event: GenerationEvent) => void;
    let close!: (reason?: string) => void;
    const start = vi.fn().mockResolvedValue({ id: "job", state: "queued" });
    const subscribe = vi.fn((_id, onEvent, onClose) => { emit = onEvent; close = onClose; return vi.fn(); });
    window.localIntelligence = { generations: { start, cancel: vi.fn(), subscribe } } as unknown as LocalIntelligenceApi;
    const completed = vi.fn();
    const { result } = renderHook(() => useGeneration({ onComplete: completed }));
    await act(() => result.current.start({ model: "farm/auto", messages: [{ role: "user", content: "Hi" }] }));
    act(() => {
      emit({ seq: 1, type: "status", data: { state: "running" } });
      emit({ seq: 2, type: "delta", data: { content: "Hel" } });
      emit({ seq: 2, type: "delta", data: { content: "Hel" } });
      emit({ seq: 3, type: "delta", data: { content: "lo" } });
      emit({ seq: 4, type: "sources", data: { sources: [{ label: "Local note" }] } });
      emit({ seq: 5, type: "usage", data: { total_tokens: 9 } });
      emit({ seq: 6, type: "done", data: { state: "completed" } });
    });
    expect(result.current.text).toBe("Hello");
    expect(result.current.state).toBe("completed");
    expect(result.current.sources).toEqual([{ label: "Local note" }]);
    expect(result.current.usage).toMatchObject({ total_tokens: 9 });
    expect(completed).toHaveBeenCalledWith("job");
    close();
  });

  it("exposes bounded route and farm telemetry without treating it as model prose", async () => {
    let emit!: (event: GenerationEvent) => void;
    window.localIntelligence = { generations: { start: vi.fn().mockResolvedValue({ id: "job", state: "queued" }), cancel: vi.fn(),
      subscribe: vi.fn((_id, onEvent) => { emit = onEvent; return vi.fn(); }) } } as unknown as LocalIntelligenceApi;
    const { result } = renderHook(() => useGeneration({ onComplete: vi.fn() }));
    await act(() => result.current.start({ model: "farm/auto", messages: [] }));
    act(() => emit({ seq: 1, type: "route_change", data: { from: "farm/arm:arm25", to: "farm/arm:arm06", failure_kind: "timeout", route: { attempt: 2 } } }));
    expect(result.current.telemetry.routeChange?.to).toBe("farm/arm:arm06");
  });

  it("replaces stale route telemetry and actual model when a route change supplies the fallback decision", async () => {
    let emit!: (event: GenerationEvent) => void;
    window.localIntelligence = { generations: { start: vi.fn().mockResolvedValue({ id: "job", state: "queued" }), cancel: vi.fn(),
      subscribe: vi.fn((_id, onEvent) => { emit = onEvent; return vi.fn(); }) } } as unknown as LocalIntelligenceApi;
    const { result } = renderHook(() => useGeneration({ onComplete: vi.fn() }));
    await act(() => result.current.start({ model: "farm/auto", messages: [] }));
    act(() => {
      emit({ seq: 1, type: "meta", data: { model: "farm/arm:arm25", route: { selected_name: "Fast test-and-fix" } } });
      emit({ seq: 2, type: "route_change", data: { from: "farm/arm:arm25", to: "farm/arm:arm06", failure_kind: "timeout", route: { selected_route: "farm/arm:arm06", selected_name: "Repository builder" } } });
    });
    expect(result.current.actualModel).toBe("farm/arm:arm06");
    expect(result.current.telemetry.route).toMatchObject({ selected_name: "Repository builder" });
    expect(result.current.telemetry.routeChange).toMatchObject({ failure_kind: "timeout" });
  });

  it("latches safe route metadata carried by an ordinary done event", async () => {
    let emit!: (event: GenerationEvent) => void;
    window.localIntelligence = { generations: { start: vi.fn().mockResolvedValue({ id: "job", state: "queued" }), cancel: vi.fn(),
      subscribe: vi.fn((_id, onEvent) => { emit = onEvent; return vi.fn(); }) } } as unknown as LocalIntelligenceApi;
    const { result } = renderHook(() => useGeneration({ onComplete: vi.fn() }));
    await act(() => result.current.start({ model: "farm/auto", messages: [] }));
    act(() => emit({ seq: 1, type: "done", data: { state: "completed", route: { selected_route: "farm/arm:arm25", selected_name: "Fast test-and-fix" } } }));
    expect(result.current.telemetry.route?.selected_name).toBe("Fast test-and-fix");
  });

  it("keeps normal delta and completion handling when ordinary frames also carry route metadata", async () => {
    let emit!: (event: GenerationEvent) => void;
    const completed = vi.fn();
    window.localIntelligence = { generations: { start: vi.fn().mockResolvedValue({ id: "job", state: "queued" }), cancel: vi.fn(),
      subscribe: vi.fn((_id, onEvent) => { emit = onEvent; return vi.fn(); }) } } as unknown as LocalIntelligenceApi;
    const { result } = renderHook(() => useGeneration({ onComplete: completed }));
    await act(() => result.current.start({ model: "farm/auto", messages: [] }));
    act(() => {
      emit({ seq: 1, type: "delta", data: { content: "hello", route: { selected_route: "farm/arm:arm25" } } });
      emit({ seq: 2, type: "done", data: { state: "completed", route: { selected_route: "farm/arm:arm25" } } });
    });
    expect(result.current.text).toBe("hello");
    expect(result.current.state).toBe("completed");
    expect(completed).toHaveBeenCalledWith("job");
  });

  it("cancels the backend job and marks a disconnected answer partial", async () => {
    let emit!: (event: GenerationEvent) => void; let close!: (reason?: string) => void;
    const cancel = vi.fn().mockResolvedValue({ id: "job", state: "cancelled" });
    window.localIntelligence = { generations: { start: vi.fn().mockResolvedValue({ id: "job", state: "queued" }), cancel,
      subscribe: vi.fn((_id, onEvent, onClose) => { emit = onEvent; close = onClose; return vi.fn(); }) } } as unknown as LocalIntelligenceApi;
    const { result } = renderHook(() => useGeneration({ onComplete: vi.fn() }));
    await act(() => result.current.start({ model: "farm/auto", messages: [] }));
    act(() => emit({ seq: 1, type: "delta", data: { content: "partial" } }));
    act(() => close("disconnected"));
    expect(result.current.state).toBe("partial");
    await act(() => result.current.cancel());
    await waitFor(() => expect(cancel).toHaveBeenCalledWith("job"));
  });
});
