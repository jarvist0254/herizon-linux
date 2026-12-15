"""HZ-049 scratch: record the manual poweroff-escalation evidence."""
from __future__ import annotations

import sys
import types
from pathlib import Path

REPO = Path("E:/JE_Horizon/herizon-linux/herizon-hz001-014-source")
sys.path.insert(0, str(REPO))
try:
    import li.image  # noqa: F401
except Exception:
    import li  # noqa: F401

    fake = types.ModuleType("li.image")
    fake.__path__ = [str(REPO / "li" / "image")]
    sys.modules["li.image"] = fake

from li.image.vm import vbox  # noqa: E402
from li.image.vm.lab import write_raw_log  # noqa: E402

RAW = REPO / "docs" / "verification" / "baseline" / "hz049-raw"
LAB = Path("E:/JE_Horizon/herizon-linux/vm-lab")

box = vbox.VBox(vbox.make_subprocess_runner(timeout_s=60), LAB)
r = box.run(vbox.build_showvminfo("hz049-d13"))
write_raw_log(
    RAW,
    "hz049-23-manual-poweroff-confirmed",
    "NOTE: acpipowerbutton (hz049-21) was ignored by d-i at the language prompt; "
    "envelope escalation: VBoxManage controlvm hz049-d13 poweroff executed manually "
    "2026-09-24T16:14 local (progress 0%..100%), then this showvminfo follows.\n\n"
    + r.as_text(),
)
r2 = box.run(vbox.build_showvminfo("hz049-probe"))
write_raw_log(RAW, "hz049-24-probe-final-state", r2.as_text())
print("evidence written")
