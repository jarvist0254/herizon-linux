#!/usr/bin/env python3
"""Compare the declared VRAM footprint of every model against what the daemon serves.

SPEC 501. `require_fit` admits a cell by arithmetic over `model_footprints.json`.
For `moe-30b-a3b` that table declares 13,977 MiB; the daemon serves 17,697 MiB --
**3,720 MiB more than declared, and more than the whole 16,303 MiB card**. The
model can never be resident, `require_fit` approves it anyway with ~2.3 GiB of
imaginary headroom, llama-server tries and terminates. That is the mechanism
behind the 96.2% crash rate SPEC 500 could only attribute to "the model".

Read-only: hits `/api/tags`, writes a receipt, never touches the card. Safe to
run beside a live runner, and it says so rather than assuming it.
"""
import json
import pathlib
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CARD_MIB = 16303


def main() -> int:
    import farm.config as cfg
    host = "http://192.0.2.1:11434"
    try:
        tags = json.load(urllib.request.urlopen(f"{host}/api/tags", timeout=20))
    except Exception as e:                                         # noqa: BLE001
        print(f"  FOOTPRINT CHECK SKIPPED: daemon unreachable ({type(e).__name__})")
        return 0
    served = {m["name"]: m["size"] / 1048576 for m in tags.get("models", [])}
    fp = json.loads((ROOT / "results/model_footprints.json").read_text())

    rows, understated = [], []
    for key, spec in cfg.MODELS.items():
        tag = getattr(spec, "tag", None) or getattr(spec, "model", None)
        s = served.get(str(tag))
        f = fp.get(key)
        if isinstance(f, dict):
            f = f.get("vram_mib") or f.get("mib") or f.get("weights_mib")
        if not (s and f):
            continue
        gap = s - f
        rows.append({"key": key, "tag": str(tag), "served_mib": round(s),
                     "declared_mib": round(f), "gap_mib": round(gap),
                     "exceeds_card": s > CARD_MIB})
        if gap > 0:
            understated.append(key)

    # SPEC 503: A DECLARED FOOTPRINT MUST COME FROM AN `OK` MEASUREMENT.
    # `moe-30b-a3b`'s `weights_mib` is 13,977 and the by_context entry it came
    # from carries `"status": "OFFLOAD_SILENT"` -- the measurement was taken
    # WHILE THE MODEL WAS PARTIALLY OFFLOADED, so 13,977 is how much of it fit
    # on the card, not how much it needs. `require_fit` then consumed that as a
    # requirement. The detector fired ON THE VERY MEASUREMENT that became the
    # declaration, and no consumer read the status field the producer wrote.
    provenance = []
    for key, v in fp.items():
        bc = v.get("by_context") or {}
        w = v.get("weights_mib")
        src = [c for c, d in bc.items() if (d or {}).get("static_mib") == w]
        st = [(d or {}).get("status") for c, d in bc.items() if c in src]
        if st and any(x != "OK" for x in st):
            provenance.append({"key": key, "weights_mib": w,
                               "measured_status": [x for x in st if x != "OK"],
                               "contexts_measured": sorted(bc)})

    out = {"card_mib": CARD_MIB, "models": rows,
           "understated": understated,
           "unservable": [r["key"] for r in rows if r["exceeds_card"]],
           "declared_from_non_ok_measurement": provenance}
    (ROOT / "results/footprint_audit.json").write_text(json.dumps(out, indent=2) + "\n")

    print(f"  footprints: {len(rows)} models, {len(understated)} understated, "
          f"{len(out['unservable'])} larger than the card, "
          f"{len(provenance)} declared from a non-OK measurement")
    for pr in provenance:
        print(f"    {pr['key']:<14} weights_mib {pr['weights_mib']:,} came from a "
              f"{'/'.join(pr['measured_status'])} measurement "
              f"({len(pr['contexts_measured'])} context(s) measured)")
    for r in sorted(rows, key=lambda r: -r["gap_mib"])[:3]:
        if r["gap_mib"] > 0:
            print(f"    {r['key']:<14} declared {r['declared_mib']:>6} MiB, served "
                  f"{r['served_mib']:>6} MiB, gap +{r['gap_mib']} MiB"
                  + ("  -- LARGER THAN THE CARD" if r["exceeds_card"] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
