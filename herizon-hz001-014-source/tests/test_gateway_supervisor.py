"""Executable, hermetic supervisor checks; fake commands never launch WSL."""
from __future__ import annotations

import os
import base64
import re
import shutil
import subprocess
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "start_local_inference_gateway.ps1"
WSL_LAUNCHER = SCRIPT.with_name("start_gateway_wsl.sh")
WSL_PROBE = SCRIPT.with_name("probe_gateway_wsl.sh")
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")


def _windows_path(path: Path) -> str:
    if os.name == "nt":
        return str(path)
    return subprocess.check_output(["wslpath", "-w", str(path)], text=True).strip()


def _run(script: Path, *arguments: str, inject_token_directory: bool = True,
         env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    if POWERSHELL is None:
        pytest.skip("Windows PowerShell interop is unavailable")
    command = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
               "-File", _windows_path(script)]
    if inject_token_directory and "-DryRun" not in arguments:
        command.extend(["-TokenDirectory", _windows_path(script.parent.parent / "state")])
    command.extend(arguments)
    return subprocess.run(
        command,
        capture_output=True, text=True, timeout=15, check=False, env=env,
    )


def _copy_layout(tmp_path: Path) -> tuple[Path, Path]:
    scripts = tmp_path / "repo" / "scripts"
    scripts.mkdir(parents=True)
    script = scripts / SCRIPT.name
    script.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
    return tmp_path / "repo", script


def _fake_command(tmp_path: Path, name: str, exit_code: int) -> Path:
    command = tmp_path / f"{name}.cmd"
    command.write_text(f"@echo off\r\nexit /b {exit_code}\r\n", encoding="ascii")
    return command


def test_supervisor_ast_parses_and_dry_run_has_no_side_effects(tmp_path):
    repo, script = _copy_layout(tmp_path)
    result = _run(script, "-DryRun")

    assert result.returncode == 0, result.stderr
    assert "Dry run" in result.stdout
    assert not (repo / "state").exists()


def test_supervisor_fails_closed_when_acl_command_fails(tmp_path):
    repo, script = _copy_layout(tmp_path)
    icacls = _fake_command(tmp_path, "fake-icacls-fail", 7)
    wsl = _fake_command(tmp_path, "fake-wsl-never", 99)
    result = _run(script, "-IcaclsExecutable", _windows_path(icacls),
                  "-WslExecutable", _windows_path(wsl), "-ReadinessDelaySeconds", "0")

    assert result.returncode != 0
    assert "user-only gateway token ACL" in (result.stdout + result.stderr)
    assert not (repo / "state" / "gateway.token").exists()
    assert list((repo / "state").glob(".gateway.token.*.tmp")) == []


def test_supervisor_atomically_creates_valid_token_and_accepts_only_discriminating_probe(tmp_path):
    repo, script = _copy_layout(tmp_path)
    icacls = _fake_command(tmp_path, "fake-icacls-ok", 0)
    wsl = _fake_command(tmp_path, "fake-wsl-ready", 0)
    result = _run(script, "-IcaclsExecutable", _windows_path(icacls),
                  "-WslExecutable", _windows_path(wsl), "-ReadinessDelaySeconds", "0")

    assert result.returncode == 0, result.stderr
    token = (repo / "state" / "gateway.token").read_text(encoding="utf-8")
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    assert list((repo / "state").glob(".gateway.token.*.tmp")) == []
    source = script.read_text(encoding="utf-8")
    probe = WSL_PROBE.read_text(encoding="utf-8")
    assert "invalid_status" in probe and "= '401'" in probe
    assert "real_body" in probe and "'\"ok\"[[:space:]]*:[[:space:]]*true'" in probe
    assert "bash $probeHelperWsl $tokenPathB64" in source
    assert "LOCAL_AI_FARM_GATEWAY_TOKEN_PATH" in WSL_LAUNCHER.read_text(encoding="utf-8")
    assert "$tokenPathB64" in source


def test_supervisor_launch_argument_does_not_break_outer_windows_quotes():
    source = SCRIPT.read_text(encoding="utf-8")

    # The complete bash command is wrapped in double quotes for Start-Process.
    # Quoting $token_path again inside that string terminates the Windows
    # argument before bash receives it. Assignment context preserves spaces in
    # the decoded path without inner quotes.
    assert 'LOCAL_AI_FARM_GATEWAY_TOKEN_PATH=`"`$token_path`"' not in source
    assert "bash $launchHelperWsl $tokenPathB64" in source
    launch_line = next(line for line in source.splitlines() if line.startswith("$arguments ="))
    assert "bash -lc" not in launch_line

    launcher = WSL_LAUNCHER.read_text(encoding="utf-8")
    assert "base64 -d" in launcher
    assert 'export LOCAL_AI_FARM_GATEWAY_TOKEN_PATH="$token_path"' in launcher


@pytest.mark.parametrize("environment_present", [True, False])
def test_wsl_launcher_uses_app_environment_or_refuses(tmp_path, environment_present):
    if os.name == "nt":
        pytest.skip("WSL Bash execution test")
    repo, _ = _copy_layout(tmp_path)
    launcher = repo / "scripts" / WSL_LAUNCHER.name
    launcher.write_text(WSL_LAUNCHER.read_text(), encoding="utf-8")
    interpreter = repo / ".venv-ui/bin/python"
    if environment_present:
        interpreter.parent.mkdir(parents=True)
        interpreter.write_text("#!/bin/sh\nexit 99\n")
        interpreter.chmod(0o700)
    token_path = tmp_path / "token with spaces"
    token_path.write_text("isolated-fixture")
    # Intercept only the process replacement. Never start a real gateway,
    # including against the old hardcoded working directory in the red phase.
    result = subprocess.run(["bash", "-c",
        'exec() { printf "%s\\n" "$PWD" "$LOCAL_AI_FARM_GATEWAY_TOKEN_PATH" "$@"; }; source "$1" "$2"',
        "launcher-test", str(launcher), base64.b64encode(str(token_path).encode()).decode()],
        capture_output=True, text=True, timeout=5)
    if environment_present:
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [str(repo), str(token_path), str(interpreter),
                                               "server/gateway.py", "--host", "127.0.0.1"]
    else:
        assert result.returncode != 0
        assert "environment" in result.stderr.lower()
        assert not result.stdout


def test_supervisor_rejects_malformed_existing_token_before_probe(tmp_path):
    repo, script = _copy_layout(tmp_path)
    state = repo / "state"
    state.mkdir()
    (state / "gateway.token").write_text("weak", encoding="utf-8")
    icacls = _fake_command(tmp_path, "fake-icacls-ok", 0)
    wsl = _fake_command(tmp_path, "fake-wsl-ready", 0)
    result = _run(script, "-IcaclsExecutable", _windows_path(icacls),
                  "-WslExecutable", _windows_path(wsl), "-ReadinessDelaySeconds", "0")

    assert result.returncode != 0
    assert "empty, malformed" in (result.stdout + result.stderr)


def test_supervisor_does_not_accept_failed_auth_probe(tmp_path):
    _repo, script = _copy_layout(tmp_path)
    icacls = _fake_command(tmp_path, "fake-icacls-ok", 0)
    wsl = _fake_command(tmp_path, "fake-wsl-refuses", 1)
    result = _run(script, "-IcaclsExecutable", _windows_path(icacls),
                  "-WslExecutable", _windows_path(wsl), "-RequireExistingGateway",
                  "-ReadinessAttempts", "1",
                  "-ReadinessDelaySeconds", "0")

    assert result.returncode != 0
    assert "discriminating local authentication" in (result.stdout + result.stderr)


def test_local_auth_reads_token_without_exposing_it(tmp_path):
    from server.local_auth import LocalAuth

    path = tmp_path / "gateway.token"
    path.write_text("opaque-value\n", encoding="utf-8")
    auth = LocalAuth(path)

    assert auth.bearer_matches("opaque-value")
    assert not auth.bearer_matches("opaque-valuE")
    assert "opaque-value" not in auth.bootstrap_payload()


def test_supervisor_and_packaged_app_share_deterministic_user_data_token_location():
    supervisor = SCRIPT.read_text(encoding="utf-8")
    main = (SCRIPT.parents[1] / "desktop" / "src" / "main" / "main.ts").read_text(encoding="utf-8")
    security = (SCRIPT.parents[1] / "desktop" / "src" / "main" / "security.ts").read_text(encoding="utf-8")

    assert "Join-Path $env:APPDATA 'Local Intelligence'" in supervisor
    assert "gateway.token" in supervisor
    assert 'app.setPath("userData",' in main
    assert 'path.join(app.getPath("appData"), "Local Intelligence")' in main
    assert 'userDataPath: app.getPath("userData")' in main
    assert 'path.join(options.userDataPath, "gateway.token")' in security


def test_supervisor_executes_default_appdata_provisioning_and_legacy_migration(tmp_path):
    repo, script = _copy_layout(tmp_path)
    legacy = repo / "state" / "gateway.token"
    legacy.parent.mkdir()
    legacy_value = "A" * 43
    legacy.write_text(legacy_value, encoding="ascii")
    roaming = tmp_path / "roaming"
    icacls = _fake_command(tmp_path, "fake-icacls-ok", 0)
    wsl = _fake_command(tmp_path, "fake-wsl-ready", 0)
    ps_literal = lambda value: "'" + value.replace("'", "''") + "'"
    wrapper = tmp_path / "invoke-with-isolated-appdata.ps1"
    wrapper.write_text(
        f"$env:APPDATA = {ps_literal(_windows_path(roaming))}\n"
        f"& {ps_literal(_windows_path(script))} "
        f"-IcaclsExecutable {ps_literal(_windows_path(icacls))} "
        f"-WslExecutable {ps_literal(_windows_path(wsl))} -ReadinessDelaySeconds 0\n"
        "exit $LASTEXITCODE\n",
        encoding="utf-8",
    )

    result = _run(wrapper, inject_token_directory=False)

    assert result.returncode == 0, result.stderr
    installed_token = roaming / "Local Intelligence" / "gateway.token"
    assert installed_token.read_text(encoding="ascii") == legacy_value
    assert legacy.read_text(encoding="ascii") == legacy_value
    assert list(installed_token.parent.glob(".gateway.token.*.tmp")) == []
