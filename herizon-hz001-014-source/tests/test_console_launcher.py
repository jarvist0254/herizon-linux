"""The graphical console is a real desktop entry point, not a documented URL."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_desktop_installer_creates_local_console_shortcut():
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(ROOT / "scripts" / "install_desktop_icon.ps1")],
        check=True, capture_output=True, text=True,
    )
    shortcut = Path.home() / "Desktop" / "local_intelligence (console).lnk"
    if not shortcut.exists():
        shortcut = Path("/mnt/c/Users/user/Desktop/local_intelligence (console).lnk")
    deadline = time.monotonic() + 3
    while not shortcut.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert shortcut.exists()
