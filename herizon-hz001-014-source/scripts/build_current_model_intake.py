#!/usr/bin/env python3
"""Survey recent Hugging Face coding/agent models into a durable intake receipt."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from farm import config
from farm.bench.model_intake import discover_current_models, write_manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tier", choices=("commercial", "research"), default="commercial",
                        help="license-policy tier to classify (default: commercial)")
    parser.add_argument("--max-pages-per-term", type=int, default=20,
                        help="bounded public-API pages per search term (default: 20)")
    parser.add_argument("--output", type=Path,
                        help="receipt path (defaults are tier-specific and never overlap)")
    args = parser.parse_args()
    if args.max_pages_per_term < 1:
        parser.error("--max-pages-per-term must be positive")
    try:
        manifest = discover_current_models(
            max_pages_per_term=args.max_pages_per_term, tier=args.tier,
        )
    except Exception as error:  # noqa: BLE001
        print(f"[intake] discovery failed; existing receipt left untouched: {type(error).__name__}: {error}",
              file=sys.stderr)
        return 1
    output = args.output or config.RESULTS_DIR / (
        "research_model_intake.json" if args.tier == "research" else "current_model_intake.json"
    )
    write_manifest(output, manifest)
    receipt = manifest["search_receipt"]
    print(
        f"[intake] wrote {output}: {len(manifest['admitted'])} admitted, "
        f"{len(manifest['excluded'])} excluded; {receipt['unique_search_models']} unique search models, "
        f"{receipt['detail_requests']} details",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
