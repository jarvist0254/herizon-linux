[CmdletBinding()]
param([string]$ApplicationPath = '')

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$desktop = [Environment]::GetFolderPath('Desktop')
$shell = New-Object -ComObject WScript.Shell
$shell32 = Join-Path $env:SystemRoot 'System32\shell32.dll'

if ([string]::IsNullOrWhiteSpace($ApplicationPath)) {
    $installed = Join-Path $env:LOCALAPPDATA 'Programs\Local Intelligence\Local Intelligence.exe'
    $portable = Get-ChildItem -LiteralPath (Join-Path $repoRoot 'desktop\release') -Filter 'Local-Intelligence-Portable-*.exe' -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    $unpacked = Join-Path $repoRoot 'desktop\release\win-unpacked\Local Intelligence.exe'
    if (Test-Path -LiteralPath $installed) { $ApplicationPath = $installed }
    elseif ($portable) { $ApplicationPath = $portable.FullName }
    elseif (Test-Path -LiteralPath $unpacked) { $ApplicationPath = $unpacked }
    else { throw 'No packaged Local Intelligence application was found. Run npm run dist in desktop first.' }
}
$ApplicationPath = [IO.Path]::GetFullPath($ApplicationPath)
if (-not (Test-Path -LiteralPath $ApplicationPath -PathType Leaf)) { throw 'The requested Local Intelligence application does not exist.' }

function New-Shortcut([string]$Name, [string]$Target, [string]$Arguments, [string]$Icon, [string]$Description) {
    $shortcutPath = Join-Path $desktop $Name
    $link = $shell.CreateShortcut($shortcutPath)
    $link.TargetPath = $Target
    $link.Arguments = $Arguments
    $link.WorkingDirectory = Split-Path -Parent $Target
    $link.IconLocation = $Icon
    $link.Description = $Description
    $link.Save()
    if (-not (Test-Path -LiteralPath $shortcutPath)) { throw "Shortcut creation failed: $Name" }
    Write-Host "Created: $shortcutPath"
}

New-Shortcut 'local_intelligence.lnk' $ApplicationPath '' "$ApplicationPath,0" `
    'Local Intelligence native desktop chat. It does not automatically load or evict a model.'

$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
$terminalArgs = '-d Ubuntu-24.04 -- bash -lc "li shell --cold; echo; read -n1 -r -p ''[enter] to close''"'
New-Shortcut 'local_intelligence (terminal fallback).lnk' $wsl $terminalArgs "$shell32,13" `
    'Terminal fallback for Local Intelligence. Starts cold and does not silently warm the GPU.'

$explorer = Join-Path $env:SystemRoot 'explorer.exe'
New-Shortcut 'local_intelligence (browser console fallback).lnk' $explorer 'http://127.0.0.1:8077/' "$shell32,220" `
    'Browser-console fallback for the authenticated local gateway.'

New-Shortcut 'local_intelligence (console).lnk' $explorer 'http://127.0.0.1:8077/' "$shell32,220" `
    'Browser console for the authenticated local gateway.'
