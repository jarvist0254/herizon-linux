# Install a Windows-facing `li` command without duplicating the WSL runtime.
$ErrorActionPreference = 'Stop'

$bin = Join-Path $env:USERPROFILE '.local\bin'
$shim = Join-Path $bin 'li.cmd'
$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'

New-Item -ItemType Directory -Force -Path $bin | Out-Null
if (-not (Test-Path -LiteralPath $wsl)) {
  throw "wsl.exe not found at $wsl"
}

# The WSL user-local launcher is intentional. `/usr/local/bin/li` requires a
# separate sudo install, while this user launcher is already verified and this
# Windows shim has a stable absolute target.
$body = @"
@echo off
"$wsl" -d Ubuntu-24.04 -- /home/user/.local/bin/li %*
exit /b %ERRORLEVEL%
"@
Set-Content -LiteralPath $shim -Value $body -Encoding ascii

if (-not (Test-Path -LiteralPath $shim)) {
  throw "failed to create $shim"
}
Write-Output "installed: $shim"
