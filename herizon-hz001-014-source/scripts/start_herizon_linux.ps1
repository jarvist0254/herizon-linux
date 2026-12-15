param([switch]$Check)

# Canonical launcher for the latest JE_horizon source authority.
$ErrorActionPreference = "Stop"
$wsl = Join-Path $env:SystemRoot "System32\wsl.exe"
$script = "/mnt/e/python_gpu/jarvis_staging/20260907/herizon-hz001-014-source/scripts/start_herizon_linux.sh"
if (-not (Test-Path $wsl)) { throw "wsl.exe is missing" }
if ($Check) {
    & $wsl -d Ubuntu-24.04 -- bash $script --check
    if ($LASTEXITCODE -ne 0) { throw "Herizon Linux source preflight failed with exit code $LASTEXITCODE" }
    exit 0
}
$wt = Get-Command wt.exe -ErrorAction SilentlyContinue
if ($null -ne $wt) {
    & $wt.Source @(
        "new-tab",
        "--title", "HerizonLinux",
        "--",
        $wsl,
        "-d", "Ubuntu-24.04",
        "--",
        "bash", $script
    )
} else {
    Start-Process -FilePath $wsl -ArgumentList @("-d", "Ubuntu-24.04", "--", "bash", $script)
}
Write-Output "Herizon Linux operator session launching (Ubuntu-24.04 WSL, not an ISO)."
