[CmdletBinding()]
param(
    [switch]$DryRun,
    [string]$WslExecutable = 'wsl.exe',
    [string]$IcaclsExecutable = 'icacls.exe',
    [string]$TokenDirectory = '',
    [switch]$RequireExistingGateway,
    [ValidateRange(1, 60)][int]$ReadinessAttempts = 10,
    [ValidateRange(0, 60)][int]$ReadinessDelaySeconds = 1
)

$ErrorActionPreference = 'Stop'

# A dry run is observational: it must not create state, change an ACL, probe a
# listener, or launch a process.
if ($DryRun) {
    Write-Host 'Dry run: would secure a gateway bearer and request the WSL loopback gateway at 127.0.0.1:8077.'
    return
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$legacyTokenPath = Join-Path (Join-Path $repoRoot 'state') 'gateway.token'
$usingDefaultTokenDirectory = [string]::IsNullOrWhiteSpace($TokenDirectory)
if ($usingDefaultTokenDirectory) {
    if ([string]::IsNullOrWhiteSpace($env:APPDATA)) {
        throw 'APPDATA is unavailable; cannot locate the Local Intelligence user-data directory'
    }
    $resolvedTokenDirectory = Join-Path $env:APPDATA 'Local Intelligence'
}
else {
    $resolvedTokenDirectory = [IO.Path]::GetFullPath($TokenDirectory)
}
$tokenPath = Join-Path $resolvedTokenDirectory 'gateway.token'

function Test-GatewayToken {
    param([AllowNull()][string]$Value)
    return ($null -ne $Value -and $Value -cmatch '^[A-Za-z0-9_-]{43}$')
}

function Protect-GatewayToken {
    param([Parameter(Mandatory)][string]$Path)
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    & $IcaclsExecutable $Path '/inheritance:r' '/grant:r' "${identity}:(R,W)" '/remove:g' 'Users' 'Authenticated Users' 'Everyone' | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to apply the user-only gateway token ACL (icacls exit $LASTEXITCODE)"
    }
}

function New-GatewayTokenValue {
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    }
    finally {
        $rng.Dispose()
    }
    return [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
}

New-Item -ItemType Directory -Path $resolvedTokenDirectory -Force | Out-Null
if (-not (Test-Path -LiteralPath $tokenPath)) {
    $temporaryPath = Join-Path $resolvedTokenDirectory ('.gateway.token.' + [Guid]::NewGuid().ToString('N') + '.tmp')
    try {
        # One-time migration keeps an already-running gateway and the newly
        # installed client on the same credential. The legacy file is neither
        # deleted nor weakened; both copies retain user-only ACLs.
        $value = $null
        if ($usingDefaultTokenDirectory -and (Test-Path -LiteralPath $legacyTokenPath)) {
            $legacyValue = [IO.File]::ReadAllText($legacyTokenPath).Trim()
            if (Test-GatewayToken $legacyValue) {
                $value = $legacyValue
            }
        }
        if (-not $value) {
            $value = New-GatewayTokenValue
        }
        if (-not (Test-GatewayToken $value)) {
            throw 'Generated gateway token failed validation'
        }
        $encoding = New-Object System.Text.UTF8Encoding($false)
        $stream = New-Object System.IO.FileStream($temporaryPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        try {
            $payload = $encoding.GetBytes($value)
            $stream.Write($payload, 0, $payload.Length)
            $stream.Flush($true)
        }
        finally {
            $stream.Dispose()
        }
        Protect-GatewayToken $temporaryPath
        try {
            [IO.File]::Move($temporaryPath, $tokenPath)
        }
        catch [System.IO.IOException] {
            # A concurrent supervisor may have published first. Never overwrite
            # its credential; validate and secure the winner below.
            if (-not (Test-Path -LiteralPath $tokenPath)) {
                throw
            }
        }
    }
    finally {
        if ($temporaryPath -and (Test-Path -LiteralPath $temporaryPath)) {
            Remove-Item -LiteralPath $temporaryPath -Force
        }
    }
}

$tokenValue = [IO.File]::ReadAllText($tokenPath).Trim()
if (-not (Test-GatewayToken $tokenValue)) {
    throw 'Existing gateway token is empty, malformed, or not a 32-byte base64url credential'
}
Protect-GatewayToken $tokenPath

function ConvertTo-WslPath {
    param([Parameter(Mandatory)][string]$WindowsPath)
    $absolute = [IO.Path]::GetFullPath($WindowsPath)
    if ($absolute -match '^\\\\wsl(?:\.localhost|\$)\\[^\\]+\\(.*)$') {
        return '/' + $Matches[1].Replace('\', '/')
    }
    if ($absolute -notmatch '^([A-Za-z]):\\(.*)$') {
        throw 'Gateway token path must be on a local Windows drive or this WSL distribution'
    }
    $drive = $Matches[1].ToLowerInvariant()
    $tail = $Matches[2].Replace('\', '/')
    return "/mnt/$drive/$tail"
}

$tokenPathWsl = ConvertTo-WslPath $tokenPath
$tokenPathB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($tokenPathWsl))
$probeHelperWsl = ConvertTo-WslPath (Join-Path $PSScriptRoot 'probe_gateway_wsl.sh')
$launchHelperWsl = ConvertTo-WslPath (Join-Path $PSScriptRoot 'start_gateway_wsl.sh')

function Test-AuthenticatedGateway {
    # The helper proves both halves of the boundary: a deliberately wrong
    # bearer is refused with 401, while the path-read real bearer returns the
    # protected health marker. Only the non-secret encoded path is an argument.
    & $WslExecutable -d Ubuntu-24.04 -u user -- bash $probeHelperWsl $tokenPathB64 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

if (Test-AuthenticatedGateway) {
    Write-Host 'Local inference gateway already serving with authenticated readiness at 127.0.0.1:8077'
    return
}

if ($RequireExistingGateway) {
    throw 'Existing gateway failed discriminating local authentication'
}

$arguments = "-d Ubuntu-24.04 -u user -- bash $launchHelperWsl $tokenPathB64"
$process = Start-Process -FilePath $WslExecutable -ArgumentList $arguments -WindowStyle Hidden -PassThru
Write-Host "Local inference gateway start requested at 127.0.0.1:8077 (Windows pid $($process.Id))"

$ready = $false
for ($attempt = 1; $attempt -le $ReadinessAttempts; $attempt++) {
    if ($ReadinessDelaySeconds -gt 0) {
        Start-Sleep -Seconds $ReadinessDelaySeconds
    }
    if (Test-AuthenticatedGateway) {
        $ready = $true
        break
    }
}
if (-not $ready) {
    throw 'Gateway did not become ready with discriminating local authentication'
}
Write-Host 'Local inference gateway authenticated readiness confirmed at 127.0.0.1:8077'
