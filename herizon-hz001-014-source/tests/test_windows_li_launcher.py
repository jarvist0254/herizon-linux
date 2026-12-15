"""Windows owns a first-class `li` command, not a copy-pasted WSL incantation."""
from __future__ import annotations

import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WINDOWS_BIN = Path.home() / ".local" / "bin"
WINDOWS_INSTALLER = str(ROOT / "scripts" / "install_windows_li.ps1")
WINDOWS_SHIM = str(WINDOWS_BIN / "li.cmd")


def test_windows_li_shim_delegates_to_the_existing_wsl_command():
    """Replacing the shim with a non-WSL command makes this invocation fail."""
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", WINDOWS_INSTALLER],
        check=True, capture_output=True, text=True,
    )

    shim = WINDOWS_BIN / "li.cmd"
    assert shim.exists()
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", f"& '{WINDOWS_SHIM}' --help"],
                            check=False, capture_output=True, text=True, timeout=30)

    assert result.returncode == 0, result.stderr
    assert "local intelligence" in result.stdout.lower()
