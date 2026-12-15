"""HZ-049 scratch driver: build the disposable lab VM and attempt a real
headless boot of the digest-verified Debian 13.7.0 netinst ISO.

Everything goes through li.image.vm (guarded VBoxManage wrapper).  Raw
VBoxManage output is saved under docs/verification/baseline/hz049-raw/.
The VM is never left running.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

REPO = Path("E:/JE_Horizon/herizon-linux/herizon-hz001-014-source")
sys.path.insert(0, str(REPO))

# Scratch-lane bootstrap: the sibling-owned li/image/__init__.py currently
# fails to import on Python 3.10 (mutable dataclass default in their
# chain.py, not ours).  Load li.image.vm without executing their package
# init; the durable pytest file imports normally.
import types  # noqa: E402

if "li.image" not in sys.modules or not hasattr(sys.modules["li.image"], "vm"):
    try:
        import li.image  # noqa: F401
    except Exception:  # pragma: no cover - sibling breakage window
        import li  # noqa: F401

        fake = types.ModuleType("li.image")
        fake.__path__ = [str(REPO / "li" / "image")]
        sys.modules["li.image"] = fake

from li.image.vm import lab, vbox  # noqa: E402

RAW = REPO / "docs" / "verification" / "baseline" / "hz049-raw"
LAB = Path("E:/JE_Horizon/herizon-linux/vm-lab")
ISO = LAB / "debian-13.7.0-amd64-netinst.iso"

PLAN = lab.LabPlan(
    vm_name="hz049-d13",
    ostype="Debian_64",
    memory_mb=2048,
    cpus=2,
    disk_mb=12 * 1024,
    iso_name=ISO.name,
)


def main() -> int:
    box = vbox.VBox(vbox.make_subprocess_runner(timeout_s=120), LAB)
    machine = lab.BootLab(box, RAW, LAB)

    published = "a7ef94ac2fb9a7fec454552abd629b7cc9d5155c886165a45649f5ce6167e355"
    computed = lab.sha256_file(ISO)
    print("COMPUTED", computed)
    assert computed == published, "digest gate: DO NOT BOOT"
    assert lab.boot_allowed(lab.verify_iso_digest(ISO, published)), "digest gate closed"

    vdi = LAB / (PLAN.vm_name + ".vdi")
    steps = []
    steps.append(machine.execute_step(
        vbox.build_createhd(PLAN.vm_name, PLAN.disk_mb, LAB), "hz049-10-createmedium"))
    steps.append(machine.execute_step(
        vbox.build_createvm(PLAN.vm_name, PLAN.ostype, LAB, LAB), "hz049-11-createvm"))
    steps.append(machine.execute_step(
        vbox.build_modifyvm(PLAN.vm_name, {"memory": PLAN.memory_mb, "cpus": PLAN.cpus,
                                           "nic1": "nat", "vram": 16,
                                           "boot1": "dvd", "boot2": "disk",
                                           "boot3": "none", "boot4": "none"}),
        "hz049-12-modifyvm"))
    steps.append(machine.execute_step(
        vbox.build_storagectl(PLAN.vm_name, PLAN.sata_controller, "sata"),
        "hz049-13-storagectl-sata"))
    steps.append(machine.execute_step(
        vbox.build_storagectl(PLAN.vm_name, PLAN.ide_controller, "ide"),
        "hz049-14-storagectl-ide"))
    steps.append(machine.execute_step(
        vbox.build_storage_attach(PLAN.vm_name, PLAN.sata_controller, 0, 0, "disk",
                                  vdi, LAB), "hz049-15-attach-vdi"))
    steps.append(machine.execute_step(
        vbox.build_storage_attach(PLAN.vm_name, PLAN.ide_controller, 1, 0, "dvd",
                                  ISO, LAB), "hz049-16-attach-iso"))
    def benign(s):
        if s.returncode == 0:
            return True
        err = s.error.lower()
        if "already exists" in err:
            return True
        # createmedium reports a generic file error when the VDI exists
        if s.argv[0] == "createmedium" and vdi.exists():
            return True
        return False

    for s in steps:
        print(s.returncode, s.argv[:2], s.error[:160])
    if any(not benign(s) for s in steps):
        print("SETUP FAILED — aborting before boot")
        return 1

    machine.execute_step(vbox.build_showvminfo(PLAN.vm_name), "hz049-17-showvminfo-config")
    start = machine.execute_step(vbox.build_startvm(PLAN.vm_name), "hz049-18-startvm")
    if start.returncode != 0:
        print("START FAILED:", start.error)
        return 1

    boot_t = time.time()
    for t_s, label in ((15, "t15"), (45, "t45"), (90, "t90")):
        time.sleep(max(0.0, t_s - (time.time() - boot_t)))
        r = machine.execute_step(
            vbox.build_controlvm(PLAN.vm_name, "screenshotpng",
                                 [str(LAB / f"hz049-d13-{label}.png")], LAB),
            f"hz049-19-screenshot-{label}")
        print("shot", label, r.returncode)
        info = machine.execute_step(vbox.build_showvminfo(PLAN.vm_name),
                                    f"hz049-20-showvminfo-{label}")
        runline = [ln for ln in Path(info.evidence_file).read_text(
            encoding="utf-8").splitlines() if "VMState=" in ln]
        print("state", label, runline)
        if not runline or "running" not in runline[0]:
            break

    machine.execute_step(vbox.build_controlvm(PLAN.vm_name, "acpipowerbutton"),
                         "hz049-21-acpipowerbutton")
    for _ in range(30):
        i = box.run(vbox.build_showvminfo(PLAN.vm_name))
        if 'VMState="poweroff"' in i.stdout:
            break
        time.sleep(2)
    machine.execute_step(vbox.build_showvminfo(PLAN.vm_name), "hz049-22-showvminfo-final")
    print("DONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
