[CmdletBinding()]
param([switch]$PortableOnly)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$release = Join-Path $repoRoot 'desktop\release'

if ($PortableOnly) {
    $application = Get-ChildItem -LiteralPath $release -Filter 'Local-Intelligence-Portable-*.exe' -File |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $application) { throw 'Portable artifact not found. Run npm run dist in desktop first.' }
    & (Join-Path $PSScriptRoot 'install_desktop_icon.ps1') -ApplicationPath $application.FullName
    Write-Host "Portable shortcuts installed for: $($application.FullName)"
    return
}

$setup = Get-ChildItem -LiteralPath $release -Filter 'Local-Intelligence-Setup-*.exe' -File |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $setup) { throw 'Installer artifact not found. Run npm run dist in desktop first.' }

$process = Start-Process -FilePath $setup.FullName -Wait -PassThru
if ($process.ExitCode -ne 0) { throw "Local Intelligence installer exited $($process.ExitCode)" }
& (Join-Path $PSScriptRoot 'install_desktop_icon.ps1')
