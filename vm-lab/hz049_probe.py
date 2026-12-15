"""HZ-049 scratch driver: hard-blocker probe.

Creates hz049-probe (empty VM, no disk, 1024 MB, 1 CPU, no NIC), starts it
headless and records whether the VM can RUN at all under the Hyper-V/NEM
backend on this host.  Raw output -> docs/verification/baseline/hz049-raw/.
Always powers the probe off before exiting.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

REPO = Path("E:/JE_Horizon/herizon-linux/herizon-hz001-014-source")
sys.path.insert(0, str(REPO))

from li.image.vm import lab, vbox  # noqa: E402

RAW = REPO / "docs" / "verification" / "baseline" / "hz049-raw"
LAB = Path("E:/JE_Horizon/herizon-linux/vm-lab")


def main() -> int:
    box = vbox.VBox(vbox.make_subprocess_runner(timeout_s=60), LAB)
    name = "hz049-probe"
    results = []

    def step(label, argv):
        r = box.run(argv)
        p = lab.write_raw_log(RAW, "hz049-probe-" + label, r.as_text())
        results.append((label, r.returncode, str(p)))
        print(f"[{r.returncode}] {label}: {' '.join(argv[:3])}")
        return r

    step("01-list-vms-before", vbox.build_list_vms())
    created = step("02-createvm", vbox.build_createvm(name, "Debian_64", LAB, LAB))
    if created.returncode == 0:
        step("03-modifyvm", vbox.build_modifyvm(name, {"memory": 1024, "cpus": 1,
                                                       "nic1": "none"}))
        started = step("04-startvm-headless", vbox.build_startvm(name))
        if started.returncode == 0:
            time.sleep(10)
            info = step("05-showvminfo", vbox.build_showvminfo(name))
            run_line = [ln for ln in info.stdout.splitlines()
                        if "VMState" in ln or "vmstate" in ln.lower()]
            print("RUNLINE:", run_line)
            step("06-screenshotpng", vbox.build_controlvm(
                name, "screenshotpng", [str(LAB / "hz049-probe-boot.png")], LAB))
            step("07-poweroff", vbox.build_controlvm(name, "poweroff"))
            for _ in range(20):
                i = box.run(vbox.build_showvminfo(name))
                if "poweredoff" in i.stdout.lower():
                    break
                time.sleep(2)
            step("08-showvminfo-after", vbox.build_showvminfo(name))
    step("09-list-vms-after", vbox.build_list_vms())
    print("STEPS:", results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
