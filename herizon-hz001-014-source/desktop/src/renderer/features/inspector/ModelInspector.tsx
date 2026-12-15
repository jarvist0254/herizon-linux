import { useMemo, useState } from "react";
import type { CatalogEntry, DesktopStatus, HealthStatus, JsonObject, SourceMarker } from "../../../shared/contracts";
import "./inspector.css";
import { modelLabel } from "../chat/modelLabel";

type InspectorGeneration = {
  state: string; actualModel: string | null; usage: JsonObject; sources: SourceMarker[];
  telemetry?: { route?: JsonObject; routeChange?: JsonObject; farm?: JsonObject };
};
interface ModelInspectorProps {
  defaultRoute?: string;
  catalog: CatalogEntry[]; selectedRoute: string; onSelect(route: string): void; generation?: InspectorGeneration;
  onUseAuto?(): void; onLoadSelected?(): void; onUnloadSelected?(): void; onUnloadAll?(): void;
  onRefresh?(): void; onCancel?(): void; busy?: boolean; actionMessage?: string; desktopStatus?: DesktopStatus | null; health?: HealthStatus; onOpenChange?(open: boolean): void;
}
const text = (value: unknown, fallback = "NOT_CHECKED") => typeof value === "string" && value ? value : fallback;
const number = (value: unknown, fallback = "Not measured") => typeof value === "number" && Number.isFinite(value) ? value.toLocaleString() : fallback;
const list = (value: unknown) => Array.isArray(value) && value.length ? value.filter((item): item is string => typeof item === "string").join(", ") : "NOT_CHECKED";
const compactAdvancedName = (entry: CatalogEntry) => entry.route === "farm/current:qwen38-q2-16k" ? "Qwen 3.8 27B, 16K — Default" : entry.display_name;
function actualChoice(catalog: CatalogEntry[], selected: CatalogEntry | null, generation?: InspectorGeneration) {
  const route = generation?.telemetry?.route;
  const candidates = [route?.selected_name, generation?.actualModel, route?.selected_route, route?.route]
    .filter((item): item is string => typeof item === "string");
  for (const candidate of candidates) {
    const directTag = candidate.startsWith("direct::") ? candidate.slice("direct::".length) : candidate;
    const found = catalog.find((entry) => entry.route === candidate || entry.route === directTag || entry.display_name === candidate ||
      entry.tags?.includes(directTag) || entry.tag === directTag || directTag.endsWith(entry.route.split(":").at(-1) ?? "\u0000"));
    if (found) return found;
  }
  return null;
}

export default function ModelInspector({ catalog, selectedRoute, defaultRoute, onSelect, generation, onUseAuto, onLoadSelected,
  onUnloadSelected, onUnloadAll, onRefresh, onCancel, busy = false, actionMessage, desktopStatus, health, onOpenChange }: ModelInspectorProps) {
  const [open, setOpen] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const primary = useMemo(() => {
    const byNumber = new Map<number, CatalogEntry>();
    for (const entry of [...catalog].sort((a, b) => a.number - b.number)) {
      if (!Number.isInteger(entry.number) || entry.number < 1) continue;
      if (entry.group === "operating_mode") continue;
      if (!byNumber.has(entry.number)) byNumber.set(entry.number, entry);
    }
    return [...byNumber.values()];
  }, [catalog]);
  const advanced = useMemo(() => catalog.filter((entry) => entry.group !== "primary").sort((a, b) => a.number - b.number), [catalog]);
  const selected = catalog.find((entry) => entry.route === selectedRoute) ?? null;
  const selectedAdvanced = selected && !primary.some((entry) => entry.route === selected.route) ? selected : null;
  const actual = actualChoice(catalog, selected, generation);
  const telemetry = generation?.telemetry?.route ?? {};
  const farm = generation?.telemetry?.farm ?? {};
  const budget = (generation?.usage.context_budget as JsonObject | undefined) ?? {};
  const residency = desktopStatus?.residency;
  const residentTags = Array.isArray(residency) ? residency : [];
  const desktopDiscovery = desktopStatus?.discovery as JsonObject | undefined;
  const retrieval = (farm.retrieval as JsonObject | undefined) ?? desktopDiscovery;
  const retrievalBounds = (retrieval?.bounds as JsonObject | undefined) ?? (desktopDiscovery?.bounds as JsonObject | undefined);
  const retrievalCount = retrieval?.source_count ?? retrievalBounds?.retrieval_count;
  const retrievalComplete = retrieval?.complete ?? retrievalBounds?.complete;
  const retrievalMode = retrieval?.fallback_mode ?? retrieval?.mode ?? desktopDiscovery?.mode;
  const actualRaw = generation?.actualModel ?? actual?.route;
  const canLoad = Boolean(selected?.available && selected.route !== "farm/auto");
  const canCancel = Boolean(generation && ["connecting", "waiting", "loading", "reasoning", "reviewing", "retrieving", "generating", "finalizing"].includes(generation.state));
  return <aside className="model-tools" aria-label="Model and context controls">
    <label className="model-picker"><span>Model</span>
      <div className="model-select">
        <select aria-label="Model" disabled={busy} value={selectedRoute}
          onMouseDown={(event) => { if (!busy) { event.preventDefault(); setPickerOpen((value) => !value); } }}
          onChange={(event) => { onSelect(event.target.value); setPickerOpen(false); }}
          onBlur={() => window.setTimeout(() => setPickerOpen(false), 180)}>
          {selectedAdvanced && <option value={selectedAdvanced.route} disabled={!selectedAdvanced.available}>
            {selectedAdvanced.number} - {compactAdvancedName(selectedAdvanced)}{selectedAdvanced.route === defaultRoute ? " (default)" : ""}{selectedAdvanced.available ? "" : ` — ${selectedAdvanced.reason ?? "unavailable"}`}
          </option>}
          {primary.map((entry) => <option key={entry.route} value={entry.route} disabled={!entry.available}>
            {entry.number} - {modelLabel(entry.route, catalog)}{entry.route === defaultRoute ? " (default)" : ""}{entry.available ? "" : ` — ${entry.reason ?? "unavailable"}`}
          </option>)}
        </select>
        {pickerOpen && <ul className="model-select-menu" aria-label="All numbered models">
          {primary.map((entry) => {
            const label = `${entry.number} - ${modelLabel(entry.route, catalog)}${entry.route === defaultRoute ? " (default)" : ""}${entry.available ? "" : ` — ${entry.reason ?? "unavailable"}`}`;
            return <li key={entry.route}>
              <button type="button" disabled={!entry.available || busy} aria-current={entry.route === selectedRoute ? "true" : undefined}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => { onSelect(entry.route); setPickerOpen(false); }}>{label}</button>
            </li>;
          })}
        </ul>}
      </div>
    </label>
    <button type="button" className="inspector-toggle" aria-expanded={open} onClick={() => setOpen((value) => { const next = !value; onOpenChange?.(next); return next; })}>Inspector</button>
    {open && <div className="inspector-panel" role="region" aria-label="Model inspector">
      <section className="inspector-actions" aria-label="Local model controls">
        <button type="button" disabled={busy} onClick={onUseAuto}>Use Auto</button><button type="button" disabled={busy || !canLoad} onClick={onLoadSelected}>Load selected</button>
        <button type="button" disabled={busy || !selected || selected.route === "farm/auto"} onClick={onUnloadSelected}>Unload selected</button>
        <button type="button" disabled={busy} onClick={onUnloadAll}>Unload all</button><button type="button" onClick={onRefresh}>Refresh residency/VRAM</button>
        <button type="button" disabled={!canCancel} onClick={onCancel}>Cancel current generation</button>
      </section>
      {actionMessage && <p className="inspector-reason" role="status">{actionMessage}</p>}
      <dl>
        <div><dt>Selected model</dt><dd>{selected?.display_name ?? "NOT_CHECKED"}</dd></div><div><dt>Actual model/team</dt><dd>{actual?.display_name ?? "NOT_CHECKED"}</dd></div><div><dt>State</dt><dd>{generation?.state ?? "Idle"}</dd></div>
        <div><dt>Purpose / capabilities</dt><dd>{list(selected?.capabilities)}</dd></div><div><dt>Selected roles / components</dt><dd>{list(selected?.roles)} / {number(selected?.tags?.length, "NOT_CHECKED")}</dd></div>
        <div><dt>Selected context</dt><dd>{number(selected?.context)}</dd></div><div><dt>Selected measured VRAM</dt><dd>{typeof selected?.measured_vram_mib === "number" ? `${(selected.measured_vram_mib / 1024).toFixed(1)} GiB` : "Not measured"}</dd></div>
        <div><dt>Selected evidence / reason</dt><dd>{text(selected?.evidence_level, "Not measured")} / {text(selected?.reason, "Not measured")}</dd></div><div><dt>Selected availability</dt><dd>{selected ? selected.available ? selected.loaded ? "Available and resident" : "Available, not resident" : selected.reason ?? "Unavailable" : "NOT_CHECKED"}</dd></div>
        <div><dt>Actual roles / profile context</dt><dd>{list(telemetry.roles ?? actual?.roles)} / {number(telemetry.context_tokens ?? actual?.context, "Not measured")}</dd></div><div><dt>Confidence</dt><dd>{number(telemetry.confidence, "Not measured")}</dd></div>
        <div><dt>Requested stage context</dt><dd>{number(budget.requested_context)} tokens</dd></div>
        <div><dt>Effective runtime context</dt><dd>{typeof budget.effective_context === "number" ? `${number(budget.effective_context)} tokens` : "Not measured"}</dd></div>
        <div><dt>Input budget</dt><dd>{number(budget.input_used)} / {number(budget.input_limit)} tokens</dd></div>
        <div><dt>Reserved output</dt><dd>{number(budget.output_reserved)} tokens</dd></div>
        <div><dt>Text counter</dt><dd>{text(budget.estimator, "Not measured")}</dd></div>
        <div><dt>Prompt processing</dt><dd>{number(generation?.usage.prompt_processing_ms)} ms / {number(generation?.usage.prompt_tokens_per_second)} tokens/s</dd></div>
        <div><dt>Model preparation</dt><dd>{number(generation?.usage.preparation_ms, "Not measured")} ms</dd></div>
        <div><dt>Native stage load</dt><dd>{number(generation?.usage.stage_loading_ms, "Not measured")} ms</dd></div>
        {generation?.usage.timing_scope === "job-after-runtime-lease" && <div><dt>Job elapsed (after queue)</dt><dd>{number(generation.usage.elapsed_ms, "Not measured")} ms</dd></div>}
        <div><dt>Output termination</dt><dd>{text(generation?.usage.output_termination, "Not reported")}</dd></div>
        <div><dt>Residency</dt><dd>{residentTags.length ? `${residentTags.length} resident` : "NOT_CHECKED"}</dd></div><div><dt>VRAM</dt><dd>{health ? `${number(health.vram.used_mib)} MiB used / ${number(health.vram.free_mib)} MiB free` : "Not measured"}</dd></div>
        <div><dt>Fallback</dt><dd>{text((telemetry.fallback_history as Array<JsonObject> | undefined)?.[0]?.failure_kind ?? (generation?.telemetry?.routeChange ?? {}).failure_kind)}</dd></div>
        <div><dt>Touched files</dt><dd>{list(farm.touched)}</dd></div><div><dt>Checkpoint / diff / verification</dt><dd>{text(farm.checkpoint)} / {text((farm.diff as JsonObject | undefined)?.status)} / {text((farm.tdr as JsonObject | undefined)?.green === true ? "verified" : undefined)}</dd></div>
        <div><dt>Tokens</dt><dd>{number(generation?.usage.total_tokens, "NOT_CHECKED")}</dd></div><div><dt>Project</dt><dd>{text((farm.project as JsonObject | undefined)?.name ?? (desktopStatus?.project as JsonObject | undefined)?.name)}</dd></div><div><dt>Retrieval</dt><dd>{text(retrieval?.status)} / {text(retrieval?.truth)}</dd></div><div><dt>Retrieval bounds</dt><dd>{number(retrievalCount, "NOT_CHECKED")} / {typeof retrievalComplete === "boolean" ? retrievalComplete ? "complete" : "partial" : "NOT_CHECKED"}</dd></div><div><dt>Retrieval mode</dt><dd>{text(retrievalMode)}</dd></div>
      </dl>
      <details className="advanced-models"><summary>Advanced / Experimental models</summary>{advanced.map((entry) => <div className="advanced-choice" key={entry.route}>
        <span>{entry.number} - {entry.display_name}</span><small>{entry.available ? entry.manual_only ? "Manual only" : "Available" : entry.reason ?? "Unavailable"}</small>
        <button type="button" disabled={!entry.available} onClick={() => onSelect(entry.route)}>Use this model</button>
      </div>)}</details>
      <details className="technical-information"><summary>Technical information</summary><p>Selected route <code>{text(selected?.route)}</code></p><p>Actual route <code>{text(actualRaw)}</code></p><p>Component tags <code>{list(actual?.tags)}</code></p><p>Resident tags <code>{list(residentTags)}</code></p>
        {actualRaw && <button type="button" onClick={() => void window.localIntelligence.clipboard.writeText(actualRaw)}>Copy route</button>}</details>
    </div>}
  </aside>;
}
