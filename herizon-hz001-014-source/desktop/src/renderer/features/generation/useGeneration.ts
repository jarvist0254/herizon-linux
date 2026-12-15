import { useCallback, useEffect, useRef, useState } from "react";
import type { GenerationEvent, JsonObject, SourceMarker } from "../../../shared/contracts";

export type GenerationState = "idle" | "connecting" | "waiting" | "loading" | "reasoning" | "reviewing" | "retrieving" | "generating" |
  "finalizing" | "cancelling" | "cancelled" | "completed" | "disconnected" | "partial" | "failed";

export interface GenerationView {
  state: GenerationState;
  jobId: string | null;
  text: string;
  sources: SourceMarker[];
  usage: JsonObject;
  actualModel: string | null;
  error: string | null;
  telemetry: { routeChange?: JsonObject; route?: JsonObject; farm?: JsonObject };
}

export function useGeneration({ onComplete }: { onComplete(jobId: string): void }) {
  const [view, setView] = useState<GenerationView>({ state: "idle", jobId: null, text: "", sources: [], usage: {}, actualModel: null, error: null, telemetry: {} });
  const viewRef = useRef(view);
  const unsubscribe = useRef<(() => void) | null>(null);
  const lastSeq = useRef(0);
  const terminal = useRef(false);
  const cancelRequested = useRef(false);
  useEffect(() => { viewRef.current = view; }, [view]);
  useEffect(() => () => unsubscribe.current?.(), []);

  const connect = useCallback((jobId: string) => {
    unsubscribe.current?.();
    unsubscribe.current = window.localIntelligence.generations.subscribe(jobId, (event: GenerationEvent) => {
      if (terminal.current) return;
      if (event.seq <= lastSeq.current) return;
      lastSeq.current = event.seq;
      if (event.type !== "route_change" && event.type !== "farm_metadata" && typeof event.data.route === "object" && event.data.route !== null) {
        setView((current) => ({ ...current, telemetry: { ...current.telemetry, route: event.data.route as JsonObject } }));
      }
      if (event.type === "route_change") {
        const nextRoute = typeof event.data.route === "object" && event.data.route !== null ? event.data.route as JsonObject : null;
        const selectedRoute = nextRoute?.selected_route;
        const destination = typeof selectedRoute === "string" ? selectedRoute : typeof event.data.to === "string" ? event.data.to : null;
        setView((current) => ({ ...current, actualModel: destination ?? current.actualModel,
          telemetry: { ...current.telemetry, routeChange: event.data, ...(nextRoute ? { route: nextRoute } : {}) } }));
      } else if (event.type === "farm_metadata" && typeof event.data.farm === "object" && event.data.farm !== null) {
        setView((current) => ({ ...current, telemetry: { ...current.telemetry, farm: event.data.farm as JsonObject } }));
      } else if (event.type === "meta") {
        const route = typeof event.data.route === "object" && event.data.route !== null ? event.data.route as JsonObject : null;
        const actual = typeof route?.selected_route === "string" ? route.selected_route :
          typeof event.data.model === "string" ? event.data.model : event.data.arm;
        if (typeof actual === "string") setView((current) => ({ ...current, actualModel: actual }));
      } else if (event.type === "status") {
        const raw = event.data.state;
        const state: GenerationState = raw === "queued" ? "waiting" : raw === "retrieving" ? "retrieving" :
          raw === "loading" ? "loading" : raw === "reasoning" ? "reasoning" : raw === "reviewing" ? "reviewing" :
          raw === "finalizing" ? "finalizing" : raw === "cancelling" ? "cancelling" : "generating";
        const { state: _state, ...measurements } = event.data;
        setView((current) => ({ ...current, state, usage: { ...current.usage, ...measurements } }));
      } else if (event.type === "snapshot" && typeof event.data.content === "string") {
        setView((current) => ({ ...current, state: "generating", text: event.data.content as string }));
      } else if (event.type === "delta" && typeof event.data.content === "string") {
        setView((current) => ({ ...current, state: "generating", text: current.text + event.data.content }));
      } else if (event.type === "sources" && Array.isArray(event.data.sources)) {
        const sources = event.data.sources.filter((source): source is SourceMarker =>
          typeof source === "object" && source !== null && typeof (source as SourceMarker).label === "string");
        setView((current) => ({ ...current, sources }));
      } else if (event.type === "usage" || event.type === "timing") {
        setView((current) => ({ ...current, usage: { ...current.usage, ...event.data } }));
      } else if (event.type === "error") {
        setView((current) => ({ ...current, state: "failed",
          error: typeof event.data.message === "string" ? event.data.message : "Generation failed" }));
      } else if (event.type === "done") {
        const terminalState = event.data.state;
        const state: GenerationState = terminalState === "completed" ? "completed" : terminalState === "cancelled" ? "cancelled" : "failed";
        terminal.current = true;
        setView((current) => ({ ...current, state }));
        if (state === "completed") onComplete(jobId);
      }
    }, (reason?: string) => {
      const current = viewRef.current;
      if (terminal.current || ["completed", "cancelled", "failed"].includes(current.state)) return;
      setView((value) => ({ ...value, state: value.text ? "partial" : "disconnected", error: reason ?? "Generation stream disconnected" }));
    });
  }, [onComplete]);

  const start = useCallback(async (input: JsonObject) => {
    unsubscribe.current?.(); lastSeq.current = 0; terminal.current = false; cancelRequested.current = false;
    setView({ state: "connecting", jobId: null, text: "", sources: [], usage: {}, actualModel: null, error: null, telemetry: {} });
    try {
      const job = await window.localIntelligence.generations.start(input);
      if (cancelRequested.current) {
        setView((current) => ({ ...current, state: "cancelling", jobId: job.id }));
        try {
          const result = await window.localIntelligence.generations.cancel(job.id);
          setView((current) => ({ ...current, state: result.state === "cancelled" ? "cancelled" : "failed" }));
        } catch {
          setView((current) => ({ ...current, state: "failed", error: "Unable to cancel generation" }));
        }
        return true;
      }
      setView((current) => ({ ...current, state: "waiting", jobId: job.id }));
      connect(job.id);
      return true;
    } catch (error) {
      setView((current) => ({ ...current, state: "failed", error: error instanceof Error ? error.message : "Generation failed" }));
      return false;
    }
  }, [connect]);

  const cancel = useCallback(async () => {
    cancelRequested.current = true;
    const jobId = viewRef.current.jobId;
    setView((current) => ({ ...current, state: "cancelling" }));
    if (!jobId) return;
    try {
      const result = await window.localIntelligence.generations.cancel(jobId);
      if (result.state === "cancelled") terminal.current = true;
      setView((current) => ({ ...current, state: result.state === "cancelled" ? "cancelled" : current.state }));
    } catch {
      setView((current) => ({ ...current, state: current.text ? "partial" : "failed", error: "Unable to cancel generation" }));
    }
  }, []);

  const reconnect = useCallback(() => { if (viewRef.current.jobId) connect(viewRef.current.jobId); }, [connect]);
  return { ...view, start, cancel, reconnect };
}
