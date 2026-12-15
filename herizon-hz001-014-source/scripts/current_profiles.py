#!/usr/bin/env python3
"""Render fresh capacity-gated current-model recipe profiles."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from farm import config
from farm.bench.current_profiles import build_combined_footprints, build_combined_profiles, build_profiles
from farm.bench.model_intake import write_manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path,
                        default=config.RESULTS_DIR / "current_model_selection.json")
    parser.add_argument("--footprints", type=Path,
                        default=config.RESULTS_DIR / "current_model_footprints.json")
    parser.add_argument("--output", type=Path,
                        default=config.RESULTS_DIR / "current_recipe_profiles.json")
    parser.add_argument("--research-selection", type=Path,
                        help="research-tier selection receipt for a final combined profile")
    parser.add_argument("--research-footprints", type=Path,
                        help="research-tier footprint receipt for a final combined profile")
    parser.add_argument("--combined-footprints-output", type=Path,
                        help="required with research inputs; writes the matching merged footprint receipt")
    args = parser.parse_args()
    combined_inputs = (args.research_selection, args.research_footprints,
                       args.combined_footprints_output)
    if any(combined_inputs) and not all(combined_inputs):
        parser.error("--research-selection, --research-footprints, and --combined-footprints-output are required together")
    commercial_selection = json.loads(args.selection.read_text())
    commercial_footprints = json.loads(args.footprints.read_text())
    if args.research_selection:
        research_selection = json.loads(args.research_selection.read_text())
        research_footprints = json.loads(args.research_footprints.read_text())
        profiles = build_combined_profiles([
            ("commercial", commercial_selection, commercial_footprints),
            ("research", research_selection, research_footprints),
        ])
        combined_footprints = build_combined_footprints([
            ("commercial", commercial_footprints),
            ("research", research_footprints),
        ])
        write_manifest(args.combined_footprints_output, combined_footprints)
        print(f"[profiles] wrote {args.combined_footprints_output}: "
              f"{len(combined_footprints['candidates'])} candidates")
    else:
        profiles = build_profiles(commercial_selection, commercial_footprints)
    write_manifest(args.output, profiles)
    ready = sum(profile["status"] == "ready" for profile in profiles["profiles"])
    excluded = len(profiles["profiles"]) - ready
    print(f"[profiles] wrote {args.output}: {ready} ready, {excluded} excluded")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
