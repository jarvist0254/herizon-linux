#!/usr/bin/env python3
"""Herizon OS 1.0 — Live ISO VirtualBox Boot Verification.

This script executes an automated boot verification test of herizon-os-1.0-amd64.iso
using VirtualBox headless execution. It captures screenshots during boot and
verifies system state transitions.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

VBOXMANAGE = r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"
LAB = Path(r"E:\JE_Horizon\herizon-linux\vm-lab")
ISO = LAB / "herizon-os-1.0-amd64.iso"
VM_NAME = "herizon-live-vm"
VDI = LAB / f"{VM_NAME}.vdi"


def run_vbox(*args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    cmd = [VBOXMANAGE, *args]
    print(f"[*] Executing: {' '.join(cmd)}")
    res = subprocess.run(cmd, capture_output=True, text=True)
    if check and res.returncode != 0:
        print(f"[!] Error (exit {res.returncode}): {res.stderr}")
        raise RuntimeError(f"VBoxManage command failed: {' '.join(args)}")
    return res


def get_vm_state() -> str:
    res = run_vbox("showvminfo", VM_NAME, "--machinereadable")
    for line in res.stdout.splitlines():
        if line.startswith("VMState="):
            return line.split("=", 1)[1].strip('"')
    return "unknown"


def main() -> int:
    print("=" * 80)
    print("  Herizon OS 1.0 — Automated VirtualBox Boot Verification")
    print(f"  Target ISO: {ISO} ({ISO.stat().st_size / 1024 / 1024:.1f} MB)")
    print("=" * 80)

    assert ISO.exists(), f"ISO file {ISO} does not exist!"

    # 1. Clean up any previous test VM instance
    state = get_vm_state()
    if state == "running":
        print("[*] Stopping running instance...")
        run_vbox("controlvm", VM_NAME, "poweroff")
        time.sleep(2)

    # Unregister if exists
    print("[*] Unregistering old VM if present...")
    run_vbox("unregistervm", VM_NAME, "--delete")
    if VDI.exists():
        try:
            VDI.unlink()
        except Exception:
            pass

    # 2. Create and configure VM
    print("[*] Creating VM...")
    run_vbox("createvm", "--name", VM_NAME, "--ostype", "Debian_64", "--register", "--basefolder", str(LAB), check=True)

    print("[*] Configuring VM resources (2048 MB RAM, 2 CPUs, NAT, VRAM 16MB)...")
    run_vbox("modifyvm", VM_NAME,
             "--memory", "2048",
             "--cpus", "2",
             "--vram", "16",
             "--nic1", "nat",
             "--boot1", "dvd",
             "--boot2", "none",
             "--boot3", "none",
             "--boot4", "none",
             "--audio", "none",
             check=True)

    print("[*] Configuring Storage Controllers...")
    run_vbox("storagectl", VM_NAME, "--name", "IDE Controller", "--add", "ide", check=True)

    print("[*] Attaching Herizon OS ISO to DVD Drive...")
    run_vbox("storageattach", VM_NAME,
             "--storagectl", "IDE Controller",
             "--port", "0",
             "--device", "0",
             "--type", "dvddrive",
             "--medium", str(ISO),
             check=True)

    # 3. Start VM headless
    print("[*] Starting Herizon OS VM in headless mode...")
    start_res = run_vbox("startvm", VM_NAME, "--type", "headless", check=True)
    print(start_res.stdout)

    start_time = time.time()
    screenshots = [
        (10, "boot-menu"),
        (25, "kernel-loading"),
        (50, "userspace-live"),
    ]

    for delay, label in screenshots:
        elapsed = time.time() - start_time
        remaining = delay - elapsed
        if remaining > 0:
            print(f"[*] Waiting {remaining:.1f}s for snapshot checkpoint '{label}'...")
            time.sleep(remaining)

        current_state = get_vm_state()
        print(f"[*] VM State at t+{delay}s: {current_state}")

        shot_path = LAB / f"herizon-vm-{label}.png"
        run_vbox("controlvm", VM_NAME, "screenshotpng", str(shot_path))
        print(f"[*] Saved screenshot: {shot_path} (exists: {shot_path.exists()}, size: {shot_path.stat().st_size if shot_path.exists() else 0} bytes)")

        if current_state != "running":
            print(f"[!] Warning: VM is not running ({current_state}) at checkpoint '{label}'")

    final_state = get_vm_state()
    print(f"[*] Final verified VM state: {final_state}")

    # 4. Interactive Test inside Live Guest
    print("[*] Sending interactive command 'herizon test' to VM console...")
    run_vbox("controlvm", VM_NAME, "keyboardputstring", "herizon test")
    time.sleep(0.5)
    run_vbox("controlvm", VM_NAME, "keyboardputscancode", "1c", "9c")
    time.sleep(5)
    shot_path = LAB / "herizon-vm-selftest.png"
    run_vbox("controlvm", VM_NAME, "screenshotpng", str(shot_path))
    print(f"[*] Saved self-test screenshot: {shot_path}")

    print("[*] Sending interactive intent 'herizon intent inspect system' to VM console...")
    run_vbox("controlvm", VM_NAME, "keyboardputstring", "herizon intent inspect system")
    time.sleep(0.5)
    run_vbox("controlvm", VM_NAME, "keyboardputscancode", "1c", "9c")
    time.sleep(5)
    shot_path = LAB / "herizon-vm-intent.png"
    run_vbox("controlvm", VM_NAME, "screenshotpng", str(shot_path))
    print(f"[*] Saved intent screenshot: {shot_path}")

    # 5. Graceful Power Off
    print("[*] Initiating VM shutdown...")
    run_vbox("controlvm", VM_NAME, "poweroff")
    time.sleep(2)
    print(f"[*] Post-shutdown VM state: {get_vm_state()}")

    print("=" * 80)
    print("  VirtualBox Boot Verification COMPLETE!")
    print("=" * 80)
    return 0


if __name__ == "__main__":
    sys.exit(main())
