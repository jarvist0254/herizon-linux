<#
.SYNOPSIS
Downloads a published Herizon release and assembles its ISO after hash checks.
.DESCRIPTION
Uses a public GitHub release manifest to locate the ISO parts. The Python assembler checks every part and the full ISO SHA-256, refuses traversal and refuses to overwrite an existing ISO. Downloaded parts are retained under the destination for later inspection.
.EXAMPLE
./Download-Herizon.ps1 -Tag v1.2.0-rc1 -Destination ./herizon-release
#>
[CmdletBinding()]
param(
    [string]$Repository = 'jarvist0254/herizon-linux',
    [string]$Tag = 'v1.2.0-rc1',
    [string]$Destination = (Join-Path (Get-Location) 'herizon-download')
)

$ErrorActionPreference = 'Stop'

if ($Tag -notmatch '^[A-Za-z0-9._-]+$') {
    throw 'Tag may contain only letters, numbers, dot, underscore, and hyphen.'
}

function Get-AssetByName {
    param([object[]]$Assets, [string]$Name)
    $matches = @($Assets | Where-Object { $_.name -ceq $Name })
    if ($matches.Count -ne 1) {
        throw "Expected exactly one release asset named '$Name'; found $($matches.Count)."
    }
    return $matches[0]
}

$apiHeaders = @{
    Accept = 'application/vnd.github+json'
    'X-GitHub-Api-Version' = '2022-11-28'
    'User-Agent' = 'Herizon-Linux-Release-Downloader'
}
$releaseUrl = "https://api.github.com/repos/$Repository/releases/tags/$([uri]::EscapeDataString($Tag))"
$release = Invoke-RestMethod -Uri $releaseUrl -Headers $apiHeaders
$candidateTag = $Tag -match 'rc|alpha|beta'
if ($release.draft -or $release.prerelease -or $candidateTag) {
    Write-Warning 'This is a prerelease candidate. Verify the release notes and checksums before use.'
}
$manifestAssets = @($release.assets | Where-Object { $_.name -like '*.parts.json' })
if ($manifestAssets.Count -ne 1) {
    throw "Expected one *.parts.json release manifest; found $($manifestAssets.Count)."
}

$destinationPath = [System.IO.Path]::GetFullPath($Destination)
$partsPath = Join-Path $destinationPath "parts-$Tag"
New-Item -ItemType Directory -Path $partsPath -Force | Out-Null
$manifestAsset = $manifestAssets[0]
if ([System.IO.Path]::GetFileName([string]$manifestAsset.name) -cne [string]$manifestAsset.name -or
    [string]$manifestAsset.name -match '[\\/]') {
    throw 'Release manifest asset name contains a path component.'
}
$manifestPath = Join-Path $partsPath $manifestAsset.name
if (Test-Path -LiteralPath $manifestPath) {
    throw "Refusing to overwrite downloaded manifest: $manifestPath"
}
Invoke-WebRequest -Uri $manifestAsset.browser_download_url -Headers $apiHeaders -OutFile $manifestPath
$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json

if ($manifest.format -cne 'herizon-release-parts/v1' -or -not $manifest.artifact -or
    [System.IO.Path]::GetFileName([string]$manifest.artifact) -cne [string]$manifest.artifact -or
    [System.IO.Path]::GetExtension([string]$manifest.artifact) -cne '.iso' -or
    ($manifest.part_count -isnot [int] -and $manifest.part_count -isnot [long]) -or $manifest.part_count -le 0 -or
    ($manifest.total_size -isnot [int] -and $manifest.total_size -isnot [long]) -or $manifest.total_size -le 0 -or
    @($manifest.parts).Count -ne $manifest.part_count) {
    throw 'Release manifest format or artifact name is invalid.'
}
$seenParts = @{}
$expectedIndex = 1
$declaredPartBytes = [long]0
foreach ($part in $manifest.parts) {
    if (-not $part.filename -or [System.IO.Path]::GetFileName([string]$part.filename) -cne [string]$part.filename -or
        [string]$part.filename -match '[\\/]' -or $part.filename -ceq $manifestAsset.name -or
        ($part.index -isnot [int] -and $part.index -isnot [long]) -or
        ($part.size -isnot [long] -and $part.size -isnot [int]) -or $part.size -le 0 -or
        $part.size -ge 2147483648 -or [string]$part.sha256 -notmatch '^[0-9a-fA-F]{64}$') {
        throw 'Manifest contains an invalid part record.'
    }
    if ([long]$part.index -ne $expectedIndex) { throw 'Manifest part indexes must be contiguous and start at 1.' }
    $expectedIndex++
    $declaredPartBytes += [long]$part.size
    if ($seenParts.ContainsKey([string]$part.filename)) { throw 'Manifest contains duplicate part filenames.' }
    $seenParts[[string]$part.filename] = $true
    $asset = Get-AssetByName -Assets $release.assets -Name $part.filename
    if ($asset.size -ne $part.size) { throw "Release asset size disagrees with manifest: $($part.filename)" }
    $partPath = Join-Path $partsPath $part.filename
    if (Test-Path -LiteralPath $partPath) { throw "Refusing to overwrite downloaded part: $partPath" }
    Invoke-WebRequest -Uri $asset.browser_download_url -Headers $apiHeaders -OutFile $partPath
}
if ($declaredPartBytes -ne [long]$manifest.total_size) {
    throw 'Manifest part sizes do not add up to total_size.'
}

$outputPath = Join-Path $destinationPath $manifest.artifact
if (Test-Path -LiteralPath $outputPath) {
    throw "Refusing to overwrite existing ISO: $outputPath"
}
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { throw 'Python 3 is required to verify and assemble the downloaded parts.' }
$assembler = Join-Path $PSScriptRoot 'assemble_release.py'
if (-not (Test-Path -LiteralPath $assembler -PathType Leaf)) {
    throw "Release assembler is missing: $assembler"
}
& $python.Source $assembler assemble --manifest $manifestPath --parts-dir $partsPath --output $outputPath
if ($LASTEXITCODE -ne 0) {
    throw "ISO assembly and verification failed with exit code $LASTEXITCODE."
}

Write-Host "Verified ISO created at: $outputPath"
Write-Host 'Compare the printed SHA-256 with the release notes before booting the image.'
