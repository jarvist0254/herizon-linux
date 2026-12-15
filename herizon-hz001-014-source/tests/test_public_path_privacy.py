import os
from pathlib import Path
import subprocess
import sys


SOURCE_ROOT = Path(__file__).resolve().parents[1]


def run_isolated_probe(
    profile: Path,
    account_hint: str | None = None,
    local_app_data: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["USERPROFILE"] = str(profile)
    env["HOME"] = str(profile)
    if local_app_data is None:
        env.pop("LOCALAPPDATA", None)
    else:
        env["LOCALAPPDATA"] = str(local_app_data)
    if account_hint is None:
        env.pop("HERIZON_GEMINI_ACCOUNT_HINT", None)
    else:
        env["HERIZON_GEMINI_ACCOUNT_HINT"] = account_hint
    return subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=SOURCE_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


_PROBE = r"""
import os
from pathlib import Path

from li.baseline import reconcile, rollback, scope
from li.research.gemini_adapter import GeminiAdapter
from li.windows_lane import packaged

profile = Path.home()
local_app_data = Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else profile / "AppData" / "Local"
programs = local_app_data / "Programs" / "Local Intelligence"
expected_exe = programs / "Local Intelligence.exe"
assert reconcile.INSTALLED_PACKAGE == expected_exe
assert Path(packaged.INSTALLED_EXECUTABLE_PATH) == expected_exe
assert str(programs) in rollback.LIVE_TARGETS
assert str(programs) in scope.PROTECTED_ROOTS
assert GeminiAdapter().authentication_status()["account_hint"] == os.environ.get(
    "HERIZON_GEMINI_ACCOUNT_HINT", ""
)
"""


def test_windows_product_paths_follow_the_current_profile(tmp_path):
    completed = run_isolated_probe(tmp_path / "portable-profile")
    assert completed.returncode == 0, "isolated path/config probe failed"


def test_gemini_account_hint_defaults_empty_and_uses_configuration(tmp_path):
    profile = tmp_path / "portable-profile"
    completed = run_isolated_probe(
        profile,
        "configured@example.invalid",
        profile / "custom-local-app-data",
    )
    assert completed.returncode == 0, "isolated path/config probe failed"
