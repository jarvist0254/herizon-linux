"""Non-destructive disposable VM verification using checked guest serial evidence."""
import argparse
import hashlib
import json
import re
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

MARKER = "HERIZON_ACCEPTANCE_JSON="


def validate_report(report, expected_source, firmware):
    def require(condition, message):
        if not condition:
            raise ValueError(message)
    require(report.get("state") == "PASS", "Guest acceptance failed or absent")
    require(report.get("source_inputs_sha256") == expected_source, "Guest source does not match build snapshot")
    require(report.get("firmware") == firmware, "Boot firmware differs from requested mode")
    require(report.get("interfaces") == ["lo"], "Guest has a network device")
    require(report.get("container_detected") is False, "Live image still identifies as a build container")
    for flag in ("live_boot", "citations_checked", "receipt_files_checked"):
        require(report.get(flag) is True, "Required evidence missing: " + flag)
    test = report.get("selftest", {})
    require(test.get("state") == "PASS" and test.get("passed") == test.get("total") and test.get("total", 0) >= 10,
            "Behavioral self-tests did not all pass")
    citations = report.get("retrieval", {}).get("citations", [])
    require(bool(citations), "No retrieval citations")
    for citation in citations:
        require(bool(citation.get("path")) and citation.get("start", 0) > 0 and citation.get("end", 0) >= citation["start"]
                and re.fullmatch("[a-f0-9]{64}", citation.get("sha256", "")), "Invalid source citation")
    require(report.get("preview", {}).get("state") == "PREPARED", "Read preview missing")
    for name in ("file_inspection", "system_inspection"):
        result = report.get(name, {})
        receipts = result.get("execution", {}).get("receipts", [])
        require(result.get("state") == "VERIFIED" and bool(receipts), "Observed receipt missing: " + name)
        require(all(r.get("verification") == "PASS" and r.get("effect_state") == "observed" for r in receipts), "Non-pass receipt: " + name)
    unknown = report.get("unknown", {})
    require(unknown.get("exit_code", 0) != 0 and unknown.get("state") == "REFUSED", "Unknown intent was accepted")
    status = report.get("status", {})
    require(status.get("version") == "1.0.1-dev" and status.get("heads", {}).get("trained_models_loaded") == 0,
            "Wrong version or unsupported model claim")


def boot(iso, source_manifest, destination, firmware, vbox, timeout):
    destination.mkdir(parents=True, exist_ok=False)
    name = "herizon-offline-" + firmware + "-" + uuid.uuid4().hex[:10]
    serial = destination / "serial.log"
    acceptance_serial = destination / "acceptance.log"
    commands = []
    created = started = False
    report = {"state": "FAIL", "vm": name, "firmware": firmware,
              "iso_sha256": hashlib.sha256(iso.read_bytes()).hexdigest()}

    def run(*arguments):
        command = [str(vbox), *map(str, arguments)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        commands.append({"arguments": list(map(str, arguments)), "exit_code": result.returncode,
                         "stdout": result.stdout, "stderr": result.stderr})
        if result.returncode:
            raise RuntimeError("VirtualBox command failed: " + " ".join(map(str, arguments)) + "\n" + result.stderr)
        return result.stdout

    try:
        run("createvm", "--name", name, "--ostype", "Debian_64", "--basefolder", destination / "vm", "--register")
        created = True
        run("modifyvm", name, "--memory", "2048", "--cpus", "2", "--firmware", firmware,
            "--nic1", "none", "--boot1", "dvd", "--boot2", "none", "--boot3", "none", "--boot4", "none",
            "--uart1", "0x3F8", "4", "--uart-mode1", "file", serial,
            "--uart2", "0x2F8", "3", "--uart-mode2", "file", acceptance_serial)
        run("storagectl", name, "--name", "IDE", "--add", "ide")
        run("storageattach", name, "--storagectl", "IDE", "--port", "0", "--device", "0", "--type", "dvddrive", "--medium", iso)
        (destination / "vm-settings.txt").write_text(run("showvminfo", name, "--machinereadable"), encoding="utf-8")
        run("startvm", name, "--type", "headless")
        started = True
        deadline = time.monotonic() + timeout
        guest = None
        while time.monotonic() < deadline:
            if acceptance_serial.exists():
                lines = acceptance_serial.read_text(encoding="utf-8", errors="replace").splitlines()
                for line in lines:
                    if MARKER in line:
                        try:
                            guest = json.loads(line.split(MARKER, 1)[1])
                        except json.JSONDecodeError:
                            continue
                        break
            if guest is not None:
                break
            time.sleep(2)
        if guest is None:
            raise TimeoutError("No complete guest acceptance record before deadline")
        (destination / "guest-acceptance.json").write_text(json.dumps(guest, indent=2) + "\n", encoding="utf-8")
        validate_report(guest, hashlib.sha256(source_manifest.read_bytes()).hexdigest(), firmware)
        run("controlvm", name, "screenshotpng", destination / "console.png")
        report.update(state="PASS", guest_checks="all required outcomes observed", finished_at=datetime.now(timezone.utc).isoformat())
    except Exception as exc:
        report["reason"] = str(exc)
    finally:
        if started:
            try:
                run("controlvm", name, "poweroff")
                report["vm_stopped"] = True
            except Exception as exc:
                report.update(state="FAIL", stop_error=str(exc))
        # Retain the uniquely named stopped VM for audit; never unregister/delete another VM.
        report["vm_created_by_this_run"] = created
        (destination / "commands.json").write_text(json.dumps(commands, indent=2) + "\n", encoding="utf-8")
        (destination / "verification.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iso", type=Path, required=True)
    parser.add_argument("--source-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--firmware", choices=("bios", "efi"), required=True)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--vbox", type=Path, default=Path(r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"))
    args = parser.parse_args()
    report = boot(args.iso.resolve(strict=True), args.source_manifest.resolve(strict=True), args.output.resolve(), args.firmware, args.vbox, args.timeout)
    print(json.dumps(report, indent=2))
    return 0 if report["state"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
