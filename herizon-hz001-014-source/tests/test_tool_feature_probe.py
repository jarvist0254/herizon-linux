import json
from pathlib import Path
import sys

from os_image.installed import qualify_tools


VERSIONS = {
    "uv": "0.12.23",
    "ruff": "0.16.10",
    "nuclei": "3.11.1",
    "trivy": "0.75.0",
}


def test_runner_exception_after_successful_feature_cannot_report_pass(tmp_path, monkeypatch, capsys):
    lock = tmp_path / "tooling-lock.json"
    lock.write_text(json.dumps({
        "schema": "herizon-tooling-v1",
        "architecture": "amd64",
        "tools": [{"name": name, "version": version} for name, version in VERSIONS.items()],
    }), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in VERSIONS:
        (bin_dir / name).write_bytes(b"qualified fixture binary")

    def fake_run(command, *, cwd, env, timeout=90):
        if command[-1] == "--version":
            name = Path(command[0]).name
            return {"command": command, "exit_code": 0, "stdout": f"{name} {VERSIONS[name]}\n",
                    "stderr": "", "duration_seconds": 0, "timed_out": False}
        if command[1:3] == ["venv", "--offline"]:
            venv = Path(command[-1])
            python = venv / "bin" / "python"
            python.parent.mkdir(parents=True)
            python.write_text("", encoding="utf-8")
            return {"command": command, "exit_code": 0, "stdout": "", "stderr": "",
                    "duration_seconds": 0, "timed_out": False}
        if command[-1].endswith("uv-positive.py"):
            return {"command": command, "exit_code": 0, "stdout": "UV_LOCAL_OK\n", "stderr": "",
                    "duration_seconds": 0, "timed_out": False}
        if "herizon-qualification-package-that-does-not-exist==0" in command:
            raise RuntimeError("injected runner failure after successful uv checks")
        raise AssertionError(f"unexpected subprocess request in isolated unit test: {command!r}")

    monkeypatch.setattr(qualify_tools.os, "access", lambda _path, _mode: True)
    monkeypatch.setattr(qualify_tools, "run", fake_run)
    output = tmp_path / "receipt.json"
    monkeypatch.setattr(sys, "argv", [
        "qualify_tools.py", "--lock", str(lock), "--bin-dir", str(bin_dir),
        "--work-dir", str(tmp_path / "work"), "--output", str(output),
    ])

    exit_code = qualify_tools.main()
    capsys.readouterr()
    receipt = json.loads(output.read_text(encoding="utf-8"))

    assert exit_code == 1
    assert receipt["status"] == "FAIL"
    assert receipt["runner_error"].startswith("RuntimeError:")
    assert receipt["tools"]["uv"]["status"] == "FAIL"
    assert "offline_missing_package_negative" in receipt["tools"]["uv"]["missing_checks"]
    assert all(tool["status"] == "FAIL" for tool in receipt["tools"].values())


def test_incomplete_expected_feature_checks_cannot_be_finalized_as_pass():
    receipt = {"tools": {
        "uv": {"status": "PASS", "checks": [
            {"name": "locked_version", "status": "PASS"},
            {"name": "isolated_venv_created", "status": "PASS"},
            {"name": "isolated_python_positive", "status": "PASS"},
        ]},
    }}

    status = qualify_tools.finalize_tool_statuses(receipt)

    assert status == "FAIL"
    assert receipt["tools"]["uv"]["status"] == "FAIL"
    assert receipt["tools"]["uv"]["missing_checks"] == ["offline_missing_package_negative"]


def test_complete_positive_feature_matrix_can_be_finalized_as_pass():
    checks = {
        "uv": ["locked_version", "isolated_venv_created", "isolated_python_positive", "offline_missing_package_negative"],
        "ruff": ["locked_version", "clean_code_positive", "lint_violation_negative"],
        "nuclei": ["locked_version", "local_endpoint_positive", "safe_endpoint_negative"],
        "trivy": ["locked_version", "local_misconfiguration_positive", "clean_iac_negative"],
    }
    receipt = {"tools": {
        name: {"status": "NOT_CHECKED", "checks": [{"name": check, "status": "PASS"} for check in names]}
        for name, names in checks.items()
    }}

    status = qualify_tools.finalize_tool_statuses(receipt)

    assert status == "PASS"
    assert all(tool["status"] == "PASS" and tool["missing_checks"] == []
               for tool in receipt["tools"].values())
