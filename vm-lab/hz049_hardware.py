"""HZ-052 scratch driver: collect the observable hardware passport for this
host (one nvidia-smi call, read-only CIM queries), save raw outputs under
docs/verification/baseline/hz049-raw/hz052-*.txt and print the table.

Interactive/physical checks are recorded NOT_CHECKED with closing commands and
are NEVER executed here (this is the operator's daily workstation).
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

REPO = Path("E:/JE_Horizon/herizon-linux/herizon-hz001-014-source")
sys.path.insert(0, str(REPO))

if "li.image" not in sys.modules:
    try:
        import li.image  # noqa: F401
    except Exception:
        import li  # noqa: F401

        fake = types.ModuleType("li.image")
        fake.__path__ = [str(REPO / "li" / "image")]
        sys.modules["li.image"] = fake

from li.image.vm import hardware as hw  # noqa: E402
from li.image.vm.lab import write_raw_log  # noqa: E402

RAW = REPO / "docs" / "verification" / "baseline" / "hz049-raw"

REQUIRED = {
    "gpu": ("RTX 5070 Ti",),
}


def main() -> int:
    rows = hw.collect_passport(hw.run_command_runner, RAW, REQUIRED)
    table = hw.render_rows(rows)
    headline = hw.headline_verdict(rows, designated_spare=False)
    print(table)
    print()
    print(f"HEADLINE (designated spare hardware qualification): {headline.value}")
    print("REASON: this is the operator's daily workstation, not the designated "
          "spare; and VM graphics never certify physical hardware "
          f"(VM_GRAPHICS_CERTIFIES_PHYSICAL={hw.VM_GRAPHICS_CERTIFIES_PHYSICAL}).")
    write_raw_log(
        RAW,
        "hz052-passport-table",
        table + "\n\nHEADLINE: " + headline.value + " (designated_spare=False)\n",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
