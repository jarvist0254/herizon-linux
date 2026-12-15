import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import GenerationProgress from "../../src/renderer/features/generation/GenerationProgress";

it("shows cancellable reasoning and distinguishes activity from visible answer", () => {
  render(<GenerationProgress state="reasoning" usage={{ first_activity_ms: 1500,
    generation_includes_reasoning: true, tokens_per_second: 42 }} error={null} onCancel={vi.fn()} />);
  expect(screen.getByText("Reasoning before answer")).toBeInTheDocument();
  expect(screen.getByText("First activity 1.5s")).toBeInTheDocument();
  expect(screen.getByText("42.0 tokens/s (includes reasoning)")).toBeInTheDocument();
  expect(screen.queryByText(/First token/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Stop response" })).toBeEnabled();
});

it("identifies the current team stage without substituting stage latency for overall first token", () => {
  render(<GenerationProgress state="reviewing" usage={{ stage: 1, stages: 2, first_token_ms: null, stage_first_token_ms: 100 }} error={null} />);
  expect(screen.getByText("Stage 1 of 2")).toBeInTheDocument();
  expect(screen.queryByText(/First token/)).not.toBeInTheDocument();
});

it("offers a visible stop control during loading and removes it after completion", () => {
  const onCancel = vi.fn();
  const { rerender } = render(<GenerationProgress state="loading" usage={{}} error={null} onCancel={onCancel} />);
  fireEvent.click(screen.getByRole("button", { name: "Stop response" }));
  expect(onCancel).toHaveBeenCalledOnce();
  rerender(<GenerationProgress state="completed" usage={{}} error={null} onCancel={onCancel} />);
  expect(screen.queryByRole("button", { name: "Stop response" })).not.toBeInTheDocument();
});

it("separates measured load, first token, and speed from missing measurements", () => {
  render(<GenerationProgress state="generating" usage={{ loading_ms: 4200, first_token_ms: 6000, tokens_per_second: 18.6 }} error={null} />);
  expect(screen.getByText("Load 4.2s")).toBeInTheDocument();
  expect(screen.getByText("First token 6.0s")).toBeInTheDocument();
  expect(screen.getByText("18.6 tokens/s")).toBeInTheDocument();
});

it("shows actionable errors and never invents a speed", () => {
  render(<GenerationProgress state="failed" usage={{}} error="Model capacity exceeded: choose a smaller context." />);
  expect(screen.getByRole("alert")).toHaveTextContent("Model capacity exceeded");
  expect(screen.queryByText(/tokens\/s/)).not.toBeInTheDocument();
});
