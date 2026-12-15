import type { JsonObject } from "../../../shared/contracts";

const seconds = (value: unknown) => typeof value === "number" && Number.isFinite(value) && value >= 0 ? (value / 1000).toFixed(1) : null;
const labels: Record<string, string> = { connecting: "Connecting to local runtime", waiting: "Waiting for model", loading: "Loading model", reasoning: "Reasoning before answer", retrieving: "Retrieving verified context", generating: "Generating", reviewing: "Reviewing draft", finalizing: "Saving response", cancelling: "Stopping", cancelled: "Stopped", completed: "Ready", failed: "Generation failed", disconnected: "Connection interrupted", partial: "Partial response" };

export default function GenerationProgress({ state, usage, error, onCancel }: { state: string; usage: JsonObject; error: string | null; onCancel?(): void }) {
  if (state === "idle") return null;
  const load = seconds(usage.loading_ms);
  const first = seconds(usage.first_token_ms);
  const activity = seconds(usage.first_activity_ms);
  const speed = typeof usage.tokens_per_second === "number" && Number.isFinite(usage.tokens_per_second) && usage.tokens_per_second >= 0 ? usage.tokens_per_second.toFixed(1) : null;
  return <div className="generation-progress">
    <div className="generation-measurements" role="status"><strong>{labels[state] ?? state}</strong>
      {typeof usage.stage === "number" && typeof usage.stages === "number" && usage.stages > 1 && <span>Stage {usage.stage} of {usage.stages}</span>}
      {load !== null && <span>Load {load}s</span>}{usage.generation_includes_reasoning === true && activity !== null && <span>First activity {activity}s</span>}{first !== null && <span>First token {first}s</span>}{speed !== null && <span>{speed} tokens/s{usage.generation_includes_reasoning === true ? " (includes reasoning)" : ""}</span>}
      {onCancel && ["connecting", "waiting", "loading", "reasoning", "retrieving", "generating", "reviewing", "finalizing"].includes(state) && <button type="button" className="stop-response" onClick={onCancel}>Stop response</button>}</div>
    {error && <div className="generation-error" role="alert">{error}</div>}
  </div>;
}
