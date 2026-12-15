#!/usr/bin/env python3
"""Herizon OS 1.1.0-dev guest boot verification (non-destructive).

Creates and drives ONLY the VM named HERIZON_VM; never touches any other
registered VM. Refuses to proceed if HERIZON_VM already exists (so a rerun
must clean up its own prior run first). Safe to keep on disk while the
user's other VMs are running -- RUN ONLY WHEN THE HOST VM LOAD IS FREE:
a second live boot of a 7.2 GB ISO contends for CPU/RAM.

Usage (from an elevated-approval shell, host idle):
  python vm-lab/herizon_110_boot_test.py            # BIOS boot + reboot
  python vm-lab/herizon_110_boot_test.py --efi      # UEFI boot instead
  python vm-lab/herizon_110_boot_test.py --cleanup  # remove only own VM

Evidence lands in vm-lab/releases/1.1.0-dev/verification-results/guest-boot-<bios|efi>/
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

VBOXMANAGE = r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"
LAB = Path(r"E:\JE_Horizon\herizon-linux\vm-lab")
RELEASE_VER = os.environ.get("HERIZON_RELEASE", "1.1.0-dev")
RELEASE = Path(r"E:\JE_Horizon\herizon-linux\vm-lab\releases") / RELEASE_VER
ISO = RELEASE / f"herizon-os-{RELEASE_VER}-amd64.iso"
EXPECTED_SHA256 = os.environ.get(
    "HERIZON_SHA256",
    "7bf7ce42fdb179c2c969437abb7c665db37be1f73ec0a1fbc5c94a431e7c7144")
VM_NAME = "herizon-110-dev-boot"
VM_DIR = LAB / "boot-test-110"
GUEST_MEM_MB = "6144"
GUEST_CPUS = "4"


def run_vbox(*args: str) -> subprocess.CompletedProcess[str]:
    res = subprocess.run([VBOXMANAGE, *args], capture_output=True, text=True)
    return res


def vm_exists() -> bool:
    res = run_vbox("list", "vms")
    return f'"{VM_NAME}"' in res.stdout


def main() -> int:
    efi = "--efi" in sys.argv
    cleanup_only = "--cleanup" in sys.argv
    if cleanup_only:
        print(f"[*] Removing only own VM {VM_NAME} ...")
        run_vbox("controlvm", VM_NAME, "poweroff")
        time.sleep(2)
        res = run_vbox("unregistervm", VM_NAME, "--delete")
        print(res.stdout or res.stderr)
        return 0

    assert ISO.exists(), f"ISO missing: {ISO}"
    print("[*] Hashing ISO (7.2 GB, one pass)...")
    digest = hashlib.sha256()
    with ISO.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != EXPECTED_SHA256:
        print(f"[!] ISO hash mismatch: {digest.hexdigest()}")
        return 2
    print("[*] ISO hash OK")

    if vm_exists():
        print(f"[!] Own VM {VM_NAME} already exists; refusing to proceed. "
              "Run with --cleanup first (removes only this VM).")
        return 3

    running = run_vbox("list", "runningvms").stdout.strip()
    try:
        tasklist = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq VirtualBoxVM.exe"],
            capture_output=True, text=True)
        vm_procs = [ln for ln in tasklist.stdout.splitlines()
                    if "VirtualBoxVM.exe" in ln]
    except Exception:
        vm_procs = []
    if running or vm_procs:
        print("[!] Other VMs appear to be running; aborting to protect host load:")
        if running:
            print(running)
        for ln in vm_procs:
            print("    " + ln.strip())
        print("    Re-run when the host is free.")
        return 4

    tag = "efi" if efi else "bios"
    outdir = RELEASE / "verification-results" / f"guest-boot-{tag}"
    outdir.mkdir(parents=True, exist_ok=True)
    VM_DIR.mkdir(parents=True, exist_ok=True)

    print(f"[*] Creating {VM_NAME} ({tag})...")
    steps = [
        ("createvm", "--name", VM_NAME, "--ostype", "Debian_64",
         "--register", "--basefolder", str(VM_DIR)),
        ("modifyvm", VM_NAME, "--memory", GUEST_MEM_MB, "--cpus", GUEST_CPUS,
         "--vram", "64", "--nic1", "nat", "--audio", "none",
         "--boot1", "dvd", "--boot2", "none", "--boot3", "none",
         "--boot4", "none",
         "--firmware", "efi" if efi else "bios",
         "--uart1", "0x3F8", "4", "--uartmode1", "file",
         str(outdir / "serial-ttyS0.log"),
         "--uart2", "0x2F8", "3", "--uartmode2", "file",
         str(outdir / "serial-ttyS1.log")),
        ("storagectl", VM_NAME, "--name", "IDE", "--add", "ide"),
        ("storageattach", VM_NAME, "--storagectl", "IDE",
         "--port", "0", "--device", "0", "--type", "dvddrive",
         "--medium", str(ISO)),
    ]
    for args in steps:
        res = run_vbox(*args)
        if res.returncode != 0:
            print(f"[!] Failed: {' '.join(args)}\n{res.stderr}")
            return 5

    print("[*] Starting headless...")
    res = run_vbox("startvm", VM_NAME, "--type", "headless")
    if res.returncode != 0:
        print(f"[!] startvm failed:\n{res.stderr}")
        return 6

    start = time.time()
    for delay, label in [(15, "boot-menu"), (45, "kernel"),
                         (120, "desktop"), (240, "acceptance")]:
        remaining = delay - (time.time() - start)
        if remaining > 0:
            time.sleep(remaining)
        shot = outdir / f"screenshot-{label}.png"
        run_vbox("controlvm", VM_NAME, "screenshotpng", str(shot))
        print(f"[*] t+{delay}s -> {shot.name} "
              f"({shot.stat().st_size if shot.exists() else 0} bytes)")

    print("[*] Rebooting guest via reset (reboot evidence)...")
    run_vbox("controlvm", VM_NAME, "reset")
    time.sleep(90)
    shot = outdir / "screenshot-reboot.png"
    run_vbox("controlvm", VM_NAME, "screenshotpng", str(shot))
    print(f"[*] reboot shot: {shot.name} "
          f"({shot.stat().st_size if shot.exists() else 0} bytes)")

    print("[*] Powering off own VM (leaving registration for inspection)...")
    run_vbox("controlvm", VM_NAME, "poweroff")
    print(f"[*] Evidence in {outdir}")
    print("    Next: read serial-ttyS1.log for HERIZON_ACCEPTANCE_JSON, "
          "then run with --cleanup to remove only this VM.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
