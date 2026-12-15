import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import ModelInspector from "../../src/renderer/features/inspector/ModelInspector";
import type { CatalogEntry } from "../../src/shared/contracts";

const catalog = [
  { number: 1, group: "primary", route: "farm/auto", display_name: "Auto - fastest qualified option", available: true, loaded: false, reason: null, recommended: false, manual_only: false, capabilities: ["completion"] },
  { number: 2, group: "primary", route: "farm/current:qwen", display_name: "Best overall quality - Qwen", available: true, loaded: true, reason: null, context: 16384, roles: ["worker"], evidence_level: "sealed", capabilities: ["completion", "read", "write"], tags: ["qwen:latest"], measured_vram_mib: 12000 },
  { number: 3, group: "primary", route: "farm/arm:arm25", display_name: "Fast test-and-fix", available: true, loaded: false, reason: null },
  { number: 4, group: "primary", route: "farm/arm:arm12", display_name: "Code and testing team", available: true, loaded: false, reason: null },
  { number: 5, group: "primary", route: "farm/arm:arm06", display_name: "Repository builder and reviewer", available: true, loaded: false, reason: null },
  { number: 6, group: "experimental", route: "farm/manual", display_name: "Manual quality alternative", available: true, loaded: false, reason: "Manual only", recommended: true, manual_only: true },
  { number: 7, group: "experimental", route: "ollama:gemma", display_name: "Manual Gemma", available: true, loaded: false, reason: "Manual only", manual_only: true, capabilities: ["attachments"] }
] as CatalogEntry[];

describe("ModelInspector", () => {
  it("marks the persisted mode as default rather than hardcoding legacy 16K", () => {
    const route = "farm/operating:qwen38-q2-32k-reasoning-v1";
    render(<ModelInspector catalog={[{ ...catalog[5]!, route, display_name: "Qwen 3.8 32K reasoning" }]}
      selectedRoute={route} defaultRoute={route} onSelect={vi.fn()} />);
    expect(screen.getByRole("option")).toHaveTextContent("(default)");
  });
  it("separates requested context from unmeasured runtime context and shows budget units", () => {
    render(<ModelInspector catalog={catalog} selectedRoute="farm/current:qwen" onSelect={vi.fn()}
      generation={{ state: "generating", actualModel: "farm/current:qwen", sources: [], usage: {
        context_budget: { requested_context: 32768, input_used: 20000, input_limit: 28160,
          output_reserved: 4096, estimator: "artifact-bpe-content-v1" },
        prompt_processing_ms: 500, prompt_tokens_per_second: 200, output_termination: "stop",
        preparation_ms: 6000, elapsed_ms: 10000, stage_loading_ms: 100,
        timing_scope: "job-after-runtime-lease",
      } }} />);
    fireEvent.click(screen.getByRole("button", { name: /inspector/i }));
    expect(screen.getByText("Requested stage context").nextElementSibling).toHaveTextContent("32,768 tokens");
    expect(screen.getByText("Effective runtime context").nextElementSibling).toHaveTextContent("Not measured");
    expect(screen.getByText("Input budget").nextElementSibling).toHaveTextContent("20,000 / 28,160 tokens");
    expect(screen.getByText("Reserved output").nextElementSibling).toHaveTextContent("4,096 tokens");
    expect(screen.getByText("Prompt processing").nextElementSibling).toHaveTextContent("500 ms / 200 tokens/s");
    expect(screen.getByText("Model preparation").nextElementSibling).toHaveTextContent("6,000 ms");
    expect(screen.getByText("Native stage load").nextElementSibling).toHaveTextContent("100 ms");
    expect(screen.getByText("Job elapsed (after queue)").nextElementSibling).toHaveTextContent("10,000 ms");
  });
  it("disables selection during an active generation or model transition", () => {
    render(<ModelInspector catalog={catalog} selectedRoute="farm/auto" onSelect={vi.fn()} busy />);
    expect(screen.getByRole("combobox", { name: "Model" })).toBeDisabled();
  });
  it("does not present selected intent as an actual runtime model", () => {
    render(<ModelInspector catalog={catalog} selectedRoute="farm/current:qwen" onSelect={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /inspector/i }));
    expect(screen.getByText("Actual model/team").nextElementSibling).toHaveTextContent("NOT_CHECKED");
    expect(screen.getByText("Selected model").nextElementSibling).toHaveTextContent("Best overall quality - Qwen");
  });

  it("uses the changed runtime route over stale selection and keeps selected catalog facts honest", () => {
    render(<ModelInspector catalog={catalog} selectedRoute="farm/current:qwen" onSelect={vi.fn()}
      desktopStatus={{ selection: {}, managed: {}, residency: [], tournament: {}, project: { name: "Demo" }, discovery: { status: "OK", truth: "PARTIAL", retrieval_count: 2, complete: false } }}
      generation={{ state: "generating", actualModel: "farm/arm:arm06", usage: {}, sources: [], telemetry: {
        route: { selected_name: "Repository builder and reviewer", selected_route: "farm/arm:arm06" }, routeChange: { from: "farm/arm:arm25", to: "farm/arm:arm06", failure_kind: "timeout" },
        farm: { retrieval: { status: "OK", truth: "PARTIAL", source_count: 2, complete: false, fallback_mode: "manifest" } }
      } }} />);
    fireEvent.click(screen.getByRole("button", { name: /inspector/i }));
    expect(screen.getByText("Actual model/team").nextElementSibling).toHaveTextContent("Repository builder and reviewer");
    expect(screen.getByText("Fallback").nextElementSibling).toHaveTextContent("timeout");
    expect(screen.getByText("Purpose / capabilities").nextElementSibling).toHaveTextContent("completion, read, write");
    expect(screen.getByText("Retrieval").nextElementSibling).toHaveTextContent("OK / PARTIAL");
    expect(screen.getByText("Retrieval bounds").nextElementSibling).toHaveTextContent("2 / partial");
    fireEvent.click(screen.getByText("Technical information"));
    expect(screen.getByText("Actual route").parentElement).toHaveTextContent("farm/arm:arm06");
  });

  it("reads durable nested Desktop discovery bounds and mode without treating routing fallback as retrieval", () => {
    render(<ModelInspector catalog={catalog} selectedRoute="farm/auto" onSelect={vi.fn()}
      desktopStatus={{ selection: {}, managed: {}, residency: [], tournament: {}, project: { name: "Demo" },
        discovery: { status: "incomplete", truth: "PARTIAL", mode: "manifest_then_live",
          bounds: { retrieval_count: 7, complete: false } } }} />);
    fireEvent.click(screen.getByRole("button", { name: /inspector/i }));
    expect(screen.getByText("Retrieval").nextElementSibling).toHaveTextContent("incomplete / PARTIAL");
    expect(screen.getByText("Retrieval bounds").nextElementSibling).toHaveTextContent("7 / partial");
    expect(screen.getByText("Retrieval mode").nextElementSibling).toHaveTextContent("manifest_then_live");
    expect(screen.getByText("Fallback").nextElementSibling).toHaveTextContent("NOT_CHECKED");
  });

  it("lists catalog 10 in the model dropdown", () => {
    const withTen = [...catalog, {
      number: 10, group: "experimental", route: "farm/experimental:business_crew",
      display_name: "Work crew - 7B manager, three coder/reviewer pairs", available: true, loaded: false,
      reason: "Manual only", manual_only: true
    }] as CatalogEntry[];
    const withModes = [...withTen, {
      number: 11, group: "operating_mode", route: "farm/maintenance",
      display_name: "Maintenance mode", available: true, loaded: false, reason: "Operator mode", manual_only: true
    }] as CatalogEntry[];
    render(<ModelInspector catalog={withModes} selectedRoute="farm/auto" onSelect={vi.fn()} />);
    expect(screen.getByRole("option", { name: /10 - Work crew/i })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: /11 - / })).not.toBeInTheDocument();
  });

  it("opens a complete numbered picker and names the two-model 9B team explicitly", () => {
    const allTwelve = Array.from({ length: 12 }, (_, index) => ({
      number: index + 1,
      group: index < 5 ? "primary" : "experimental",
      route: index === 6 ? "farm/experimental:qwen35_2x9b" : `farm/test:${index + 1}`,
      display_name: index === 6
        ? "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4 (sequential, 32K each)"
        : `Choice ${index + 1}`,
      available: true,
      loaded: false,
      reason: index < 5 ? null : "Manual only",
      manual_only: index >= 5,
    })) as CatalogEntry[];
    const onSelect = vi.fn();

    render(<ModelInspector catalog={allTwelve} selectedRoute="farm/test:1" onSelect={onSelect} />);
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "Model" }));

    const picker = screen.getByRole("list", { name: "All numbered models" });
    expect(picker.querySelectorAll("li")).toHaveLength(12);
    const team = screen.getByRole("button", { name: /7 - Qwen 3\.5 9B Q5 \+ Qwen 3\.5 9B Q4/ });
    fireEvent.click(team);
    expect(onSelect).toHaveBeenCalledWith("farm/experimental:qwen35_2x9b");
  });

  it("makes every numbered catalog choice directly selectable while retaining advanced evidence", () => {
    render(<ModelInspector catalog={catalog} selectedRoute="farm/auto" onSelect={vi.fn()} />);
    expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual([
      expect.stringMatching(/^1 - Auto/), expect.stringMatching(/^2 - Best overall quality/), expect.stringMatching(/^3 - Test/),
      expect.stringMatching(/^4 - Code/), expect.stringMatching(/^5 - Builder/), expect.stringMatching(/^6 - Manual/), expect.stringMatching(/^7 - Manual/)
    ]);
    fireEvent.click(screen.getByRole("button", { name: /inspector/i }));
    const advanced = screen.getByText(/advanced.*experimental/i).closest("details");
    expect(advanced).not.toHaveAttribute("open"); expect(advanced).toHaveTextContent("6 - Manual quality alternative");
  });

  it("keeps a selected advanced choice valid with all numbered choices accessible", () => {
    render(<ModelInspector catalog={catalog} selectedRoute="ollama:gemma" onSelect={vi.fn()} />);
    expect(screen.getByRole("combobox", { name: /model/i })).toHaveValue("ollama:gemma");
    expect(screen.getAllByRole("option")).toHaveLength(7);
    expect(screen.getAllByRole("option").map((node) => node.textContent).join(" ")).toContain("Manual quality alternative");
  });

  it("shows a friendly telemetry-resolved actual model and routes lifecycle actions without force", () => {
    const load = vi.fn(); const cancel = vi.fn();
    render(<ModelInspector catalog={catalog} selectedRoute="farm/current:qwen" onSelect={vi.fn()} onLoadSelected={load} onCancel={cancel} busy
      generation={{ state: "generating", actualModel: "qwen:latest", usage: { total_tokens: 42 }, sources: [], telemetry: { route: { selected_name: "farm/current:qwen", roles: ["worker"], confidence: "high" } } }} />);
    fireEvent.click(screen.getByRole("button", { name: /inspector/i }));
    expect(screen.getAllByText("Best overall quality - Qwen")).toHaveLength(2);
    expect(screen.getByText("Selected evidence / reason").nextElementSibling).toHaveTextContent("sealed");
    fireEvent.click(screen.getByRole("button", { name: /^load selected$/i })); fireEvent.click(screen.getByRole("button", { name: /cancel current/i }));
    expect(screen.getByRole("button", { name: /^load selected$/i })).toBeDisabled();
    expect(load).not.toHaveBeenCalled(); expect(cancel).toHaveBeenCalledOnce(); expect(screen.queryByRole("button", { name: /force/i })).not.toBeInTheDocument();
  });

  it("prefers telemetry friendly labels and renders bounded residency, verification, and fallback facts", () => {
    render(<ModelInspector catalog={catalog} selectedRoute="farm/auto" onSelect={vi.fn()}
      desktopStatus={{ selection: {}, managed: {}, residency: ["qwen:latest"], tournament: {}, project: { name: "Demo project" }, discovery: { truth: "PARTIAL" } }}
      generation={{ state: "completed", actualModel: "direct::qwen:latest", usage: {}, sources: [], telemetry: {
        route: { selected_name: "Best overall quality - Qwen", confidence: 0.92, fallback_history: [{ route: "farm/arm:arm25", failure_kind: "timeout" }] },
        farm: { project: { name: "Demo project" }, retrieval: { status: "PARTIAL" }, touched: ["src/app.py"], checkpoint: "PRESENT", diff: { status: "PRESENT", files: ["src/app.py"] }, tdr: { green: true } }
      } }} />);
    fireEvent.click(screen.getByRole("button", { name: /inspector/i }));
    expect(screen.getByText("Best overall quality - Qwen")).toBeInTheDocument();
    expect(screen.getByText("0.92")).toBeInTheDocument();
    expect(screen.getAllByText("qwen:latest")).not.toHaveLength(0);
    expect(screen.getByText("src/app.py")).toBeInTheDocument();
    expect(screen.getByText("timeout")).toBeInTheDocument();
  });
});
