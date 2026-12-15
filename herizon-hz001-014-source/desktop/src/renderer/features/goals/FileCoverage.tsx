import { useState } from "react";
import type { GoalEntry } from "../../../shared/contracts";

export default function FileCoverage({ goalId }: { goalId: string }) {
  const [open, setOpen] = useState(false);
  const [entries, setEntries] = useState<GoalEntry[]>([]);
  const [busy, setBusy] = useState(false);
  const [more, setMore] = useState(false);
  const [error, setError] = useState("");
  const load = async (offset = 0) => {
    setBusy(true); setError("");
    try {
      const result = await window.localIntelligence.goals.entries(goalId, offset);
      setEntries((current) => offset ? [...current, ...result.entries] : result.entries);
      setMore(result.entries.length === result.limit);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Coverage could not be loaded; completeness is not confirmed."); }
    finally { setBusy(false); }
  };
  return <div className="file-coverage">
    <button type="button" aria-expanded={open} onClick={() => { if (!open) void load(); setOpen(!open); }}>File coverage</button>
    {open && <div className="coverage-details">
      <p>Recorded file status, not a claim that every file was semantically reviewed. Refresh to see newer results.</p>
      <button type="button" disabled={busy} onClick={() => void load()}>Refresh coverage</button>
      {error && <p role="alert" className="goal-error">{error}</p>}
      <table><thead><tr><th>File</th><th>Status</th><th>Reason</th></tr></thead>
        <tbody>{entries.map((entry) => <tr key={entry.path}><td title={entry.sha256 ? `SHA-256: ${entry.sha256}` : undefined}>{entry.path}</td>
          <td>{entry.status}</td><td>{entry.reason ?? (entry.status === "read" ? "Text read and hashed" : "")}</td></tr>)}</tbody></table>
      {busy && <p role="status">Loading coverage…</p>}
      <p>{entries.length.toLocaleString()} entries shown{more ? "; more entries are available" : ""}.</p>
      {more && <button type="button" disabled={busy} onClick={() => void load(entries.length)}>Load next 100</button>}
    </div>}
  </div>;
}
