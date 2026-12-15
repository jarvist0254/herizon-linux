"""Guest acceptance against the installed CLI; emits independently checkable evidence."""
import hashlib
import json
import os
import subprocess
from pathlib import Path

STATE = Path("/home/herizon/.local/state/herizon-acceptance")
CLI = "/usr/local/bin/herizon"


def command(*arguments, expected=0):
    proc = subprocess.run([CLI, "--json", "--state", str(STATE), *arguments], capture_output=True, text=True, timeout=60)
    if proc.returncode != expected:
        raise RuntimeError(f"CLI {arguments}: exit {proc.returncode}: {proc.stdout} {proc.stderr}")
    return json.loads(proc.stdout)


def accept():
    report = {"state": "FAIL"}
    try:
        report["source_inputs_sha256"] = hashlib.sha256(Path("/opt/herizon/source-inputs.json").read_bytes()).hexdigest()
        report["firmware"] = "efi" if Path("/sys/firmware/efi").is_dir() else "bios"
        report["interfaces"] = sorted(os.listdir("/sys/class/net"))
        report["container_detected"] = subprocess.run(["systemd-detect-virt", "--container"], capture_output=True).returncode == 0
        report["live_boot"] = "boot=live" in Path("/proc/cmdline").read_text() and Path("/run/live").is_dir()
        report["selftest"] = command("test")
        report["status"] = command("status")
        report["retrieval"] = command("ask", "recovery boot media")
        citations = report["retrieval"]["citations"]
        if not citations:
            raise AssertionError("No source evidence")
        for hit in citations:
            path = Path(hit["path"])
            data = path.read_bytes()
            excerpt = "\n".join(data.decode("utf-8").splitlines()[hit["start"] - 1:hit["end"]])
            if hashlib.sha256(data).hexdigest() != hit["sha256"] or excerpt != hit["text"]:
                raise AssertionError("Citation does not match current file bytes and line range")
        report["citations_checked"] = True
        report["preview"] = command("intent", "read", "/opt/herizon/knowledge/guide.md")
        if list((STATE / "journal").glob("*.json")):
            raise AssertionError("Preview dispatched an effect")
        report["file_inspection"] = command("intent", "--execute", "read", "/opt/herizon/knowledge/guide.md")
        report["system_inspection"] = command("intent", "--execute", "inspect system")
        for key in ("file_inspection", "system_inspection"):
            payload = report[key]
            saved = json.loads(Path(payload["receipt_path"]).read_text())
            if saved != payload or not payload["execution"]["receipts"]:
                raise AssertionError("Receipt absent or differs from reported outcome")
        facts = json.loads(report["system_inspection"]["observed_text"])
        if not facts["kernel"] or not facts["measured_at"] or facts["disk_free_bytes"] <= 0:
            raise AssertionError("System inspection lacks measured facts")
        report["receipt_files_checked"] = True
        report["unknown"] = command("intent", "--execute", "invoke impossiblecapabilityzz", expected=2)
        report["unknown"]["exit_code"] = 2
        report["state"] = "PASS"
    except Exception as exc:
        report["reason"] = str(exc)
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / "boot-acceptance.json").write_text(json.dumps(report, indent=2) + "\n")
    print("HERIZON_ACCEPTANCE_JSON=" + json.dumps(report, sort_keys=True), flush=True)
    return 0 if report["state"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(accept())
