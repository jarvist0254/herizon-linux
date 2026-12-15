"""Run bounded, local-only functional checks for Herizon's packaged tools.

This script does not install packages, download templates/databases, or scan
remote targets. It writes fixtures and receipts only beneath --work-dir and
--output. Publisher archive provenance is reported separately from behavior.
"""
from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import socketserver
import subprocess
import sys
import threading
import time
from typing import Any


TOOLS = ("uv", "ruff", "nuclei", "trivy")
FEATURE_CHECKS = {
    "uv": ("isolated_venv_created", "isolated_python_positive", "offline_missing_package_negative"),
    "ruff": ("clean_code_positive", "lint_violation_negative"),
    "nuclei": ("local_endpoint_positive", "safe_endpoint_negative"),
    "trivy": ("local_misconfiguration_positive", "clean_iac_negative"),
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class LocalHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        if self.path == "/probe":
            body, code = b"HERIZON_LOCAL_CANARY\n", 200
        elif self.path == "/safe":
            body, code = b"HERIZON_SAFE_FIXTURE\n", 200
        else:
            body, code = b"not found\n", 404
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args: Any) -> None:
        return


def run(command: list[str], *, cwd: Path, env: dict[str, str], timeout: int = 90) -> dict[str, Any]:
    started = time.monotonic()
    try:
        result = subprocess.run(
            command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, text=True, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=timeout, check=False,
        )
        return {
            "command": command,
            "exit_code": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "duration_seconds": round(time.monotonic() - started, 3),
            "timed_out": False,
        }
    except subprocess.TimeoutExpired as error:
        return {
            "command": command,
            "exit_code": None,
            "stdout": (error.stdout or "").decode(errors="replace") if isinstance(error.stdout, bytes) else (error.stdout or ""),
            "stderr": (error.stderr or "").decode(errors="replace") if isinstance(error.stderr, bytes) else (error.stderr or ""),
            "duration_seconds": round(time.monotonic() - started, 3),
            "timed_out": True,
        }


def expectation(name: str, command: dict[str, Any], passed: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "status": "PASS" if passed else "FAIL", "detail": detail, "execution": command}


def finalize_tool_statuses(receipt: dict[str, Any]) -> str:
    """Fail closed unless each tool completed every version and feature check."""
    runner_error = receipt.get("runner_error")
    tool_receipts = receipt.get("tools", {})
    for name in TOOLS:
        result = tool_receipts.get(name)
        if not isinstance(result, dict):
            result = {"checks": []}
            tool_receipts[name] = result
        checks = result.get("checks", [])
        observed = {item.get("name") for item in checks if isinstance(item, dict)}
        required = {"locked_version", *FEATURE_CHECKS[name]}
        missing = sorted(required - observed)
        result["missing_checks"] = missing
        if runner_error is not None:
            result["status"] = "FAIL"
            result["runner_error"] = runner_error
        elif missing or any(item.get("status") != "PASS" for item in checks if isinstance(item, dict)):
            result["status"] = "FAIL"
        else:
            result["status"] = "PASS"

    if runner_error is not None or any(tool_receipts[name]["status"] == "FAIL" for name in TOOLS):
        return "FAIL"
    return "PASS" if all(tool_receipts[name]["status"] == "PASS" for name in TOOLS) else "NOT_CHECKED"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True, help="source tooling-lock.json")
    parser.add_argument("--bin-dir", type=Path, required=True, help="directory containing extracted tool binaries")
    parser.add_argument("--work-dir", type=Path, required=True, help="dedicated scratch directory for local fixtures")
    parser.add_argument("--output", type=Path, required=True, help="JSON receipt path")
    parser.add_argument("--log", type=Path, help="diagnostic log path; defaults beside the receipt")
    args = parser.parse_args()

    lock = json.loads(args.lock.read_text(encoding="utf-8"))
    if lock.get("schema") != "herizon-tooling-v1" or lock.get("architecture") != "amd64":
        parser.error("unsupported or malformed tooling lock")
    expected = {entry["name"]: entry["version"] for entry in lock.get("tools", [])}
    if set(expected) != set(TOOLS):
        parser.error("tool lock must contain exactly uv, ruff, nuclei, and trivy")

    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    log_path = (args.log or output.with_suffix(".log")).resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    bin_dir = args.bin_dir.resolve()
    # Do not inherit proxy or package-manager settings that could lead a tool to
    # a service. All feature checks point at local fixtures and disable updates.
    env = os.environ.copy()
    for key in tuple(env):
        if key.lower() in {"http_proxy", "https_proxy", "all_proxy", "ftp_proxy"}:
            env.pop(key, None)
    env.update({
        "NO_PROXY": "*", "no_proxy": "*", "UV_NO_CACHE": "1",
        "UV_NO_SYNC": "1", "UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never",
        "TRIVY_SKIP_DB_UPDATE": "true", "TRIVY_SKIP_JAVA_DB_UPDATE": "true",
        "TRIVY_SKIP_CHECK_UPDATE": "true", "TRIVY_CACHE_DIR": str(work / "trivy-cache"),
        "NUCLEI_CONFIG": str(work / "nuclei-config.yaml"),
    })
    (work / "nuclei-config.yaml").write_text("disable-update-check: true\n", encoding="utf-8")
    log_lines: list[str] = ["Scope: local fixtures only; no package installs, template feeds, DB downloads, or remote targets."]
    receipt: dict[str, Any] = {
        "schema": "herizon-tool-qualification-v1",
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "scope": {
            "targets": "loopback HTTP fixture, local Python files, and local Dockerfiles",
            "network_scanning": "NOT_PERFORMED",
            "template_or_database_downloads": "DISABLED",
            "publisher_archive_provenance": "NOT_CHECKED by this functional run; release hashes belong to source lock and build evidence",
        },
        "tools": {},
    }

    commands: dict[str, list[dict[str, Any]]] = {}

    for name in TOOLS:
        binary = bin_dir / name
        if not binary.is_file() or not os.access(binary, os.X_OK):
            receipt["tools"][name] = {
                "status": "NOT_CHECKED", "expected_version": expected[name],
                "reason": f"executable missing or not executable: {binary}", "checks": [],
                "binary_sha256": sha256(binary) if binary.is_file() else None,
            }
            continue
        version_run = run([str(binary), "--version"], cwd=work, env=env, timeout=30)
        version_text = version_run["stdout"] + version_run["stderr"]
        version_pattern = rf"(?<![0-9.])v?{re.escape(expected[name])}(?![0-9.])"
        version_ok = version_run["exit_code"] == 0 and re.search(version_pattern, version_text) is not None
        checks = [expectation("locked_version", version_run, version_ok,
                              f"expected exact locked version {expected[name]}; version text: {version_text.strip()[:500]}")]
        commands[name] = [version_run]
        receipt["tools"][name] = {
            "status": "PASS" if version_ok else "FAIL", "expected_version": expected[name],
            "binary": str(binary), "binary_sha256": sha256(binary), "checks": checks,
        }

    def execute(tool: str, title: str, command: list[str], success: bool, detail: str,
                predicate: Any | None = None, timeout: int = 90) -> dict[str, Any]:
        result = run(command, cwd=work, env=env, timeout=timeout)
        commands.setdefault(tool, []).append(result)
        actual = (result["exit_code"] == (0 if success else 1))
        if predicate is not None:
            actual = actual and bool(predicate(result))
        entry = expectation(title, result, actual, detail)
        receipt["tools"][tool]["checks"].append(entry)
        return result

    try:
        # uv: create a fresh isolated environment without selecting/downloading Python.
        if receipt["tools"].get("uv", {}).get("status") == "PASS":
            uv = str(bin_dir / "uv")
            venv = work / "uv-venv"
            uv_make = execute("uv", "isolated_venv_created", [uv, "venv", "--offline", "--no-python-downloads", "--python", sys.executable, str(venv)], True,
                              "uv created a project-independent venv with network/downloads disabled",
                              lambda r: (venv / "bin" / "python").is_file())
            py = str(venv / "bin" / "python")
            source = work / "uv-positive.py"
            source.write_text("assert sum((2, 3)) == 5\nprint('UV_LOCAL_OK')\n", encoding="utf-8")
            if uv_make["exit_code"] == 0:
                execute("uv", "isolated_python_positive", [py, str(source)], True,
                        "Python in the uv-created isolated environment executed the local fixture",
                        lambda r: "UV_LOCAL_OK" in r["stdout"])
                missing = execute("uv", "offline_missing_package_negative", [uv, "pip", "install", "--offline", "--no-index", "--python", py, "herizon-qualification-package-that-does-not-exist==0"], False,
                                  "a missing package request failed with networking disabled; no package was fetched",
                                  lambda r: "offline" in (r["stdout"] + r["stderr"]).lower() or "no solution" in (r["stdout"] + r["stderr"]).lower())

        # Ruff: clean source succeeds, a known lint violation is rejected.
        if receipt["tools"].get("ruff", {}).get("status") == "PASS":
            clean = work / "ruff-clean.py"
            bad = work / "ruff-invalid.py"
            clean.write_text("def add(left: int, right: int) -> int:\n    return left + right\n", encoding="utf-8")
            bad.write_text("import os\n\ndef unused():\n    pass\n", encoding="utf-8")
            ruff = str(bin_dir / "ruff")
            execute("ruff", "clean_code_positive", [ruff, "check", "--isolated", "--select", "F", str(clean)], True,
                    "Ruff accepted a clean local Python fixture")
            execute("ruff", "lint_violation_negative", [ruff, "check", "--isolated", "--select", "F", str(bad)], False,
                    "Ruff returned exit 1 for unused import and unused function")

        # Nuclei: bound the only requested host to loopback and use a local template.
        if receipt["tools"].get("nuclei", {}).get("status") == "PASS":
            def write_template(path: Path, endpoint: str) -> None:
                path.write_text(
                    "id: herizon-local-canary\n"
                    "info:\n  name: Herizon local canary\n  author: herizon-qualification\n  severity: info\n"
                    f"http:\n  - method: GET\n    path:\n      - '{{{{BaseURL}}}}/{endpoint}'\n"
                    "    matchers:\n      - type: word\n        part: body\n        words:\n          - HERIZON_LOCAL_CANARY\n", encoding="utf-8")
            template = work / "local-canary.yaml"
            safe_template = work / "local-safe-canary.yaml"
            write_template(template, "probe")
            write_template(safe_template, "safe")
            class Server(socketserver.TCPServer):
                allow_reuse_address = True
            server = Server(("127.0.0.1", 0), LocalHandler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            port = server.server_address[1]
            nuclei = str(bin_dir / "nuclei")
            base_args = [nuclei, "-silent", "-jsonl", "-no-color", "-duc"]

            def has_canary_match(result: dict[str, Any], endpoint: str) -> bool:
                for line in result["stdout"].splitlines():
                    if not line.strip():
                        continue
                    finding = json.loads(line)
                    if (finding.get("template-id") == "herizon-local-canary"
                            and finding.get("matcher-status") is True
                            and finding.get("matched-at", "").endswith(endpoint)):
                        return True
                return False

            positive = execute("nuclei", "local_endpoint_positive", [*base_args, "-t", str(template), "-u", f"http://127.0.0.1:{port}"], True,
                               "the custom template matched the loopback canary endpoint",
                               lambda r: has_canary_match(r, "/probe"))
            negative = execute("nuclei", "safe_endpoint_negative", [*base_args, "-t", str(safe_template), "-u", f"http://127.0.0.1:{port}"], True,
                               "the equivalent template produced no finding on the safe loopback endpoint",
                               lambda r: not has_canary_match(r, "/safe"))
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        # Trivy: scan two local Dockerfiles with its embedded rules and no DB updates.
        if receipt["tools"].get("trivy", {}).get("status") == "PASS":
            vulnerable = work / "docker-vulnerable"
            clean = work / "docker-clean"
            vulnerable.mkdir(exist_ok=True)
            clean.mkdir(exist_ok=True)
            (vulnerable / "Dockerfile").write_text("FROM alpine:latest\nUSER root\n", encoding="utf-8")
            (clean / "Dockerfile").write_text("FROM alpine:3.20\nUSER 10001\nHEALTHCHECK CMD true\n", encoding="utf-8")
            trivy = str(bin_dir / "trivy")
            common = [trivy, "config", "--skip-check-update", "--disable-telemetry", "--skip-version-check", "--misconfig-scanners", "dockerfile", "--format", "json", "--exit-code", "1"]

            def trivy_has_failure(result: dict[str, Any]) -> bool:
                try:
                    report = json.loads(result["stdout"])
                except json.JSONDecodeError:
                    return False
                return any(
                    misconfig.get("Status") == "FAIL"
                    for scan_result in report.get("Results") or []
                    for misconfig in scan_result.get("Misconfigurations") or []
                )

            positive = execute("trivy", "local_misconfiguration_positive", [*common, str(vulnerable)], False,
                               "Trivy exit 1 confirmed a finding in the local Dockerfile fixture",
                               trivy_has_failure, timeout=180)
            clean_run = execute("trivy", "clean_iac_negative", [*common, str(clean)], True,
                                "Trivy accepted the clean local Dockerfile fixture without a misconfiguration finding",
                                lambda r: not trivy_has_failure(r) and r["exit_code"] == 0, timeout=180)
    except Exception as error:  # preserve partial per-tool receipts and diagnostics
        receipt["runner_error"] = f"{type(error).__name__}: {error}"

    receipt["status"] = finalize_tool_statuses(receipt)
    for tool, result in receipt["tools"].items():
        log_lines.append(f"[{tool}] {result['status']}")
        for check in result["checks"]:
            log_lines.append(f"  {check['status']} {check['name']}: {check['detail']}")
    receipt["finished_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    receipt["diagnostic_log"] = str(log_path)
    output.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for tool, calls in commands.items():
        for call in calls:
            log_lines.extend([
                f"$ {' '.join(call['command'])}",
                f"exit={call['exit_code']} timed_out={call['timed_out']} duration={call['duration_seconds']}s",
                "stdout:", call["stdout"].rstrip(), "stderr:", call["stderr"].rstrip(),
            ])
    log_path.write_text("\n".join(log_lines).rstrip() + "\n", encoding="utf-8")
    print(json.dumps({"status": receipt["status"], "receipt": str(output), "log": str(log_path)}, sort_keys=True))
    return 0 if receipt["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
