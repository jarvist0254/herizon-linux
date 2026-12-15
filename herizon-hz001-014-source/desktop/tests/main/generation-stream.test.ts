import { afterEach, describe, expect, it, vi } from "vitest";
import { GenerationEventParser, projectGenerationEvent } from "../../src/main/generation-stream";
import { GatewayClient } from "../../src/main/gateway-client";

it("retains bounded preparation and whole-job scope without private telemetry", () => {
  expect(projectGenerationEvent({seq: 1, type: "timing" as any, data: {
    preparation_ms: 6000, recipe_elapsed_ms: 1000, timing_scope: "job-after-runtime-lease", private: "hidden",
  }}).data).toEqual({preparation_ms: 6000, recipe_elapsed_ms: 1000, timing_scope: "job-after-runtime-lease"});
  expect(projectGenerationEvent({seq: 2, type: "timing" as any, data: {
    preparation_ms: -1, recipe_elapsed_ms: Infinity, timing_scope: "private-path",
  }}).data).toEqual({});
});

it("projects reasoning activity but never reasoning text", () => {
  const projected = projectGenerationEvent({ seq: 1, type: "status", data: {
    state: "reasoning", first_activity_ms: 1200, stage_first_activity_ms: 500,
    generation_includes_reasoning: true, thinking: "private trace", note: "private note",
  } });
  expect(projected.data).toEqual({ state: "reasoning", first_activity_ms: 1200,
    stage_first_activity_ms: 500, generation_includes_reasoning: true });
});

it("parses and projects replay snapshots without treating them as ordinary deltas", () => {
  const parser = new GenerationEventParser();
  const events = parser.push('event: snapshot\ndata: {"seq":300,"type":"snapshot","data":{"content":"Recovered answer","private":"omit"}}\n\n');
  expect(events).toHaveLength(1);
  expect(projectGenerationEvent(events[0]!)).toEqual({ seq: 300, type: "snapshot", data: { content: "Recovered answer" } });
});

it("retains bounded actionable error punctuation while rejecting credentials", () => {
  expect(projectGenerationEvent({ seq: 1, type: "error", data: { message: "Model capacity exceeded: reduce context (16K)." } }).data.message)
    .toBe("Model capacity exceeded: reduce context (16K).");
  expect(projectGenerationEvent({ seq: 2, type: "error", data: { message: "API key=private-value" } }).data.message).toBe("Generation failed");
  expect(projectGenerationEvent({ seq: 3, type: "error", data: { message: "Output token budget reached. Increase the output limit." } }).data.message)
    .toBe("Output token budget reached. Increase the output limit.");
});

it("projects bounded context and prompt timing without carrying private fields", () => {
  const result = projectGenerationEvent({ seq: 1, type: "status", data: {
    state: "loading", prompt_processing_ms: 500, prompt_tokens_per_second: 200,
    output_termination: "stop", context_budget: { requested_context: 32768,
      input_used: 20000, input_limit: 28160, output_reserved: 4096, margin_tokens: 512,
      estimator: "artifact-bpe-content-v1", private_path: "E:/private", effective_context: -1 },
  } });
  expect(result.data.context_budget).toEqual({ requested_context: 32768, input_used: 20000,
    input_limit: 28160, output_reserved: 4096, margin_tokens: 512, estimator: "artifact-bpe-content-v1" });
  expect(result.data.prompt_processing_ms).toBe(500);
  expect(result.data.prompt_tokens_per_second).toBe(200);
  expect(result.data.output_termination).toBe("stop");
});

it("preserves stage diagnostics independently from overall timings", () => {
  expect(projectGenerationEvent({ seq: 1, type: "status", data: {
    state: "reviewing", stage: 1, stages: 2, model: "qwen2.5-coder:7b",
    stage_loading_ms: 25, stage_first_token_ms: 100, first_token_ms: null,
    secret: "hidden"
  } }).data).toEqual({ state: "reviewing", stage: 1, stages: 2, model: "qwen2.5-coder:7b",
    stage_loading_ms: 25, stage_first_token_ms: 100, first_token_ms: null });
});

it("preserves numeric timing and loading stages while removing extra telemetry", () => {
  expect(projectGenerationEvent({ seq: 1, type: "timing" as any, data: { loading_ms: 400, first_token_ms: 700,
    elapsed_ms: 2000, tokens_per_second: 12.5, secret: "hidden" } }).data).toEqual({
      loading_ms: 400, first_token_ms: 700, elapsed_ms: 2000, tokens_per_second: 12.5 });
  expect(projectGenerationEvent({ seq: 2, type: "status", data: { state: "loading" } }).data.state).toBe("loading");
});

describe("incremental generation SSE", () => {
  afterEach(() => vi.unstubAllGlobals());
  it("parses fragmented frames and accepts only typed generation events", () => {
    const parser = new GenerationEventParser();
    expect(parser.push('id: 1\nevent: status\ndata: {"seq":1,"type":"status","data":{"state":"run')).toEqual([]);
    expect(parser.push('ning"}}\n\nid: 2\nevent: delta\ndata: {"seq":2,"type":"delta","data":{"content":"Hi"}}\n\n')).toEqual([
      { seq: 1, type: "status", data: { state: "running" } },
      { seq: 2, type: "delta", data: { content: "Hi" } }
    ]);
  });

  it("accepts route-change and farm-metadata telemetry while projecting roots and secrets away", () => {
    const parser = new GenerationEventParser();
    const events = parser.push('event: route_change\ndata: {"seq":1,"type":"route_change","data":{"route":{"selected_route":"farm/arm:arm25"}}}\n\nevent: farm_metadata\ndata: {"seq":2,"type":"farm_metadata","data":{"farm":{"project":{"name":"Demo","root":"E:\\\\private"},"token":"secret"}}}\n\n');
    expect(events.map((event) => event.type)).toEqual(["route_change", "farm_metadata"]);
    expect(JSON.stringify(projectGenerationEvent(events[1]))).not.toMatch(/private|secret/i);
  });

  it("projects nested route metadata in ordinary generation frames without retaining workspace fields", () => {
    const projected = projectGenerationEvent({ seq: 8, type: "delta", data: {
      content: "hello", route: { selected_route: "farm/arm:arm25", workspace: "E:\\private", token: "secret" }
    } });
    expect(projected.data.route).toEqual({ selected_route: "farm/arm:arm25" });
    expect(JSON.stringify(projected)).not.toMatch(/private|secret/i);
  });

  it("keeps the real top-level route-change fields and only project-relative touched/source facts", () => {
    const change = projectGenerationEvent({ seq: 9, type: "route_change", data: {
      from: "farm/arm:arm25", to: "farm/arm:arm06", failure_kind: "timeout", route: { attempt: 2 }, root: "E:\\private"
    } });
    expect(change.data).toEqual({ from: "farm/arm:arm25", to: "farm/arm:arm06", failure_kind: "timeout", route: { attempt: 2 } });
    const metadata = projectGenerationEvent({ seq: 10, type: "farm_metadata", data: { farm: {
      touched: ["src/main.py", "E:/private", "../secret"], retrieval_sources: [{ label: "note", id: "token=secret", kind: "../../escape" }]
    } } });
    expect(metadata.data.farm).toMatchObject({ touched: ["src/main.py"] });
    expect(JSON.stringify(metadata)).not.toMatch(/private|secret|escape/i);
  });

  it("projects bounded inspector telemetry while dropping routing prose and candidate internals", () => {
    const projected = projectGenerationEvent({ seq: 11, type: "done", data: { route: {
      selected_route: "farm/arm:arm25", selected_name: "Fast test-and-fix", roles: ["builder", "tester"], topology: "single agent",
      components: ["qwen3.5:4b"], tags: ["qwen3.5:4b"], evidence_level: "weak", reason: "evidence-backed", confidence: 0.75,
      context_tokens: 8192, expected_cold_seconds: 2, expected_generation_seconds: 4, expected_total_seconds: 6, residency: "cold_or_unknown",
      vram: { required_mib: 6000, free_mib: 7000 }, fallback_history: [{ route: "farm/arm:arm25", failure_kind: "timeout" }],
      candidate_scores: ["secret"], rejections: ["private"], task_profile: { text: "do not expose" }
    }, farm: { checkpoint: "checkpoint-secret", tdr: { green: true, verdict: "private" }, diff: { status: "changed", files: ["src/app.py", "E:/private"] } } } });
    expect(projected.data.route).toMatchObject({ selected_name: "Fast test-and-fix", roles: ["builder", "tester"], confidence: 0.75, context_tokens: 8192,
      fallback_history: [{ route: "farm/arm:arm25", failure_kind: "timeout" }] });
    expect(projected.data.farm).toMatchObject({ checkpoint: "PRESENT", tdr: { green: true }, diff: { status: "changed", files: ["src/app.py"] } });
    expect(JSON.stringify(projected)).not.toMatch(/candidate_scores|rejections|private|secret|do not expose/i);
  });

  it("does not spread unsafe ordinary error fields or secret-bearing source labels", () => {
    const error = projectGenerationEvent({ seq: 12, type: "error", data: {
      message: "failed at E:/private token=secret", token: "secret", path: "E:/private"
    } });
    expect(error.data).toEqual({ message: "Generation failed" });
    const sources = projectGenerationEvent({ seq: 13, type: "sources", data: { sources: [
      { label: "token secret", id: "source-1", kind: "retrieval" }
    ] } });
    expect(sources.data).toEqual({ sources: [] });
    expect(JSON.stringify({ error, sources })).not.toMatch(/private|secret|E:\//i);
  });

  it("refuses malformed, mismatched, and oversized events", () => {
    const parser = new GenerationEventParser({ maxFrameBytes: 100 });
    expect(() => parser.push('event: delta\ndata: {"seq":1,"type":"done","data":{}}\n\n')).toThrow(/mismatch/i);
    expect(() => parser.push(`event: delta\ndata: ${"x".repeat(101)}`)).toThrow(/large/i);
  });

  it("refuses an oversized partial frame after a valid frame in the same chunk", () => {
    const parser = new GenerationEventParser({ maxFrameBytes: 100 });
    const valid = 'event: done\ndata: {"seq":1,"type":"done","data":{}}\n\n';
    expect(() => parser.push(valid + `event: delta\ndata: ${"x".repeat(101)}`)).toThrow(/large/i);
  });

  it("projects source events to path-free renderer metadata", () => {
    const projected = projectGenerationEvent({ seq: 4, type: "sources", data: { sources: [{
      label: "Local note", path: "E:\\private\\research.md", absolute_path: "E:\\private\\research.md",
      content_hash: "private-digest", kind: "retrieval", id: "source-1", url: "https://example.com/source"
    }] } });
    expect(projected).toEqual({ seq: 4, type: "sources", data: { sources: [{
      label: "Local note", kind: "retrieval", id: "source-1", url: "https://example.com/source"
    }] } });
    expect(JSON.stringify(projected)).not.toContain("E:\\private");
    expect(JSON.stringify(projected)).not.toContain("private-digest");
  });

  it("delivers fetch body chunks incrementally through the authenticated main client", async () => {
    const encoder = new TextEncoder();
    const chunks = [
      'id: 1\nevent: delta\ndata: {"seq":1,"type":"delta","data":{"content":"A"}}\n\n',
      'id: 2\nevent: done\ndata: {"seq":2,"type":"done","data":{"state":"completed"}}\n\n'
    ];
    const fetch = vi.fn().mockResolvedValue(new Response(new ReadableStream({
      start(controller) { for (const chunk of chunks) controller.enqueue(encoder.encode(chunk)); controller.close(); }
    }), { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    const client = new GatewayClient({ baseUrl: "http://127.0.0.1:8077", token: "private-token" });
    const events: unknown[] = [];
    await client.streamEvents("/v1/generations/job/events", new AbortController().signal, (event) => events.push(event));
    expect(events).toHaveLength(2);
    const headers = new Headers(fetch.mock.calls[0][1].headers);
    expect(headers.get("Authorization")).toBe("Bearer private-token");
    expect(JSON.stringify(client)).not.toContain("private-token");
  });
});
