import type { CatalogEntry } from "../../../shared/contracts";

/** Keep each numbered base first so numeric commands retain their meaning. */
export function catalogChoices(entries: CatalogEntry[]): CatalogEntry[] {
  const seen = new Set<string>();
  return [...entries].sort((a, b) => a.number - b.number)
    .flatMap((entry) => [entry, ...(entry.operating_modes ?? [])])
    .filter((entry) => {
      if (seen.has(entry.route)) return false;
      seen.add(entry.route);
      return true;
    });
}
