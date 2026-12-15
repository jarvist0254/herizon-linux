import { useCallback, useEffect, useState } from "react";
import type { PresenceDisplayInfo, SavedDisplayPreference } from "./presenceState";
import { resolveDisplayRestore } from "./presenceState";

const STORAGE_KEY = "local-intelligence:presence:display";

export function readSavedDisplayPreference(): SavedDisplayPreference | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<SavedDisplayPreference>;
    if (typeof parsed.id !== "number" || !parsed.bounds
      || ![parsed.bounds.x, parsed.bounds.y, parsed.bounds.width, parsed.bounds.height].every(Number.isFinite)
      || typeof parsed.scaleFactor !== "number") {
      return null;
    }
    return {
      id: parsed.id,
      label: typeof parsed.label === "string" ? parsed.label : undefined,
      bounds: parsed.bounds,
      scaleFactor: parsed.scaleFactor
    };
  } catch {
    return null;
  }
}

export function writeSavedDisplayPreference(display: PresenceDisplayInfo): void {
  const payload: SavedDisplayPreference = {
    id: display.id,
    label: display.label,
    bounds: { ...display.bounds },
    scaleFactor: display.scaleFactor
  };
  localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
}

export default function DisplayPicker({
  selectedId,
  onSelect,
  identify = false
}: {
  selectedId: number | null;
  onSelect(display: PresenceDisplayInfo | null, meta: { restored: boolean; reason: string }): void;
  identify?: boolean;
}) {
  const [displays, setDisplays] = useState<PresenceDisplayInfo[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [identifying, setIdentifying] = useState(false);
  const [restoreNote, setRestoreNote] = useState("");

  const load = useCallback(async (withIdentify = false) => {
    setLoading(true);
    setError("");
    try {
      const api = window.localIntelligence?.presence?.displays;
      if (!api) {
        setDisplays([]);
        setError("Display enumeration is unavailable.");
        onSelect(null, { restored: false, reason: "empty-inventory" });
        return;
      }
      const result = await api(withIdentify ? { identify: true } : undefined);
      if (!result?.ok || !Array.isArray(result.displays)) {
        setDisplays([]);
        setError(result?.error ?? "Display enumeration failed.");
        onSelect(null, { restored: false, reason: "empty-inventory" });
        return;
      }
      const safe = result.displays.flatMap((entry) => {
        if (!entry || typeof entry.id !== "number" || !entry.bounds) return [];
        const { x, y, width, height } = entry.bounds;
        if (![x, y, width, height].every((value) => typeof value === "number" && Number.isFinite(value))) return [];
        return [{
          id: entry.id,
          label: typeof entry.label === "string" && entry.label.trim() ? entry.label : `Display ${entry.id}`,
          bounds: { x, y, width, height },
          scaleFactor: typeof entry.scaleFactor === "number" && Number.isFinite(entry.scaleFactor) ? entry.scaleFactor : 1,
          internal: entry.internal === true,
          primary: entry.primary === true
        } satisfies PresenceDisplayInfo];
      });
      setDisplays(safe);
      const saved = readSavedDisplayPreference();
      const restore = resolveDisplayRestore(saved, safe);
      if (restore.restored && restore.display) {
        setRestoreNote(`Restored monitor ${restore.display.label}.`);
        onSelect(restore.display, { restored: true, reason: restore.reason });
      } else if (saved && restore.reason === "missing") {
        setRestoreNote("Saved monitor is no longer connected. Choose a display.");
        onSelect(null, { restored: false, reason: "missing" });
      } else {
        setRestoreNote(safe.length ? "Select the presence monitor." : "No displays reported.");
        if (selectedId != null) {
          const current = safe.find((display) => display.id === selectedId) ?? null;
          onSelect(current, { restored: false, reason: current ? "restored" : restore.reason });
        } else {
          onSelect(null, { restored: false, reason: restore.reason });
        }
      }
    } catch {
      setDisplays([]);
      setError("Display enumeration failed.");
      onSelect(null, { restored: false, reason: "empty-inventory" });
    } finally {
      setLoading(false);
      setIdentifying(false);
    }
  }, [onSelect, selectedId]);

  useEffect(() => { void load(false); }, []); // eslint-disable-line react-hooks/exhaustive-deps -- mount once

  const choose = (display: PresenceDisplayInfo) => {
    writeSavedDisplayPreference(display);
    setRestoreNote(`Saved monitor ${display.label}.`);
    onSelect(display, { restored: false, reason: "restored" });
  };

  return (
    <section className="display-picker" aria-label="Presence monitor">
      <header className="display-picker-heading">
        <h3>Presence monitor</h3>
        <div className="display-picker-actions">
          <button type="button" disabled={loading || identifying} onClick={() => { setIdentifying(true); void load(true); }}>
            {identifying ? "Identifying…" : "Identify"}
          </button>
          <button type="button" disabled={loading} onClick={() => void load(false)}>Refresh</button>
        </div>
      </header>
      {loading && <p role="status">Reading displays…</p>}
      {error && <p role="alert" className="presence-error">{error}</p>}
      {restoreNote && !error && <p role="status" data-testid="display-restore-note">{restoreNote}</p>}
      {identify && displays.length > 0 && (
        <div className="display-identify-strip" aria-label="Identification overlay">
          {displays.map((display, index) => (
            <span key={display.id} className="display-identify-badge" data-testid={`identify-badge-${display.id}`}>
              {index + 1}
            </span>
          ))}
        </div>
      )}
      <ul className="display-list">
        {displays.map((display, index) => (
          <li key={display.id}>
            <button
              type="button"
              className={selectedId === display.id ? "display-option selected" : "display-option"}
              aria-pressed={selectedId === display.id}
              onClick={() => choose(display)}
            >
              <strong>{display.label}</strong>
              <span>
                {display.bounds.width}×{display.bounds.height}
                {display.scaleFactor !== 1 ? ` · ${display.scaleFactor}x` : ""}
                {display.primary ? " · primary" : ""}
              </span>
              <span className="display-id-chip" aria-hidden="true">{index + 1}</span>
            </button>
          </li>
        ))}
      </ul>
      {!loading && displays.length === 0 && !error && (
        <p role="status">No displays available. Presence will stay on the current window.</p>
      )}
    </section>
  );
}
