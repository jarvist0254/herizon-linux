from pathlib import Path


def test_trius_profile_offers_explicit_non_loading_local_inference_commands():
    target = Path("/mnt/e/tooling/jetbrains-launchers/tri-device-profile.ps1")
    if not target.exists():
        target = Path("E:/tooling/jetbrains-launchers/tri-device-profile.ps1")
    profile = target.read_text(encoding="utf-8")

    assert "function global:tri-start" in profile
    assert "[switch]$LocalInference" in profile
    assert "start_local_inference_gateway.ps1" in profile
    assert "function global:tri-stop-local-inference" in profile
    assert "li.cmd' kill" in profile
    assert "Emergency-release every local model" in profile


def test_gateway_supervisor_script_does_not_load_any_model():
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    supervisor = (scripts / "start_local_inference_gateway.ps1").read_text(encoding="utf-8")
    launcher = (scripts / "start_gateway_wsl.sh").read_text(encoding="utf-8")
    script = supervisor + "\n" + launcher

    assert "server/gateway.py" in script
    assert "127.0.0.1:8077" in script
    assert "li up" not in script.lower()
    assert "ollama" not in script.lower()


def test_manifest_refresh_scheduler_fails_closed_before_overwriting_its_cursor():
    script = (Path(__file__).resolve().parents[1] / "scripts" /
              "refresh_local_retrieval.ps1").read_text(encoding="utf-8")

    assert "$ErrorActionPreference = 'Stop'" in script
    assert "refresh response is missing required fields" in script
    assert "max_paths = 5000" in script
    assert "[int]$RequestTimeoutSeconds = 21600" in script
    assert "-TimeoutSec $RequestTimeoutSeconds" in script


def test_pycharm_installer_is_user_level_and_only_registers_the_terminal_surface():
    script = (Path(__file__).resolve().parents[1] / "scripts" /
              "install_pycharm_local_inference.ps1").read_text(encoding="utf-8")

    assert "PyCharm*" in script
    assert "External Tools.xml" in script
    assert "Local Inference" in script
    assert "li.cmd" in script
    assert "shell --cold --root $ProjectFileDir$" in script
    assert "li load" not in script.lower()


def test_pycharm_installer_writes_the_native_external_tools_toolset_schema():
    script = (Path(__file__).resolve().parents[1] / "scripts" /
              "install_pycharm_local_inference.ps1").read_text(encoding="utf-8")

    assert "<toolSet name=\"External Tools\"/>" in script
    assert "$toolSet = $xml.SelectSingleNode('/toolSet')" in script
    assert "$tool.SetAttribute('showInMainMenu', 'true')" in script
    assert "$tool.SetAttribute('disabled', 'false')" in script
    assert "<application/>" not in script
    assert "$legacyTools = @($xml.SelectNodes" in script
    assert "$replacement.ImportNode($legacyTool, $true)" in script
