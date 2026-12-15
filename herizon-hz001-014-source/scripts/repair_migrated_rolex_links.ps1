[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$sourceRoot = 'E:\ROLEX_COMPREHENSIVE'
$destinationRoot = 'E:\vfai-x_3.5_9b\docs\rolex\ROLEX_COMPREHENSIVE'
$ledgerPath = Join-Path $destinationRoot 'MIGRATION_LEDGER_20260907.csv'
$pointerMarker = '<!-- ROLEX_DOCUMENT_AUTHORITY: MOVED_TO_QOVARYX; migration=2026-09-07 -->'

if (-not (Test-Path -LiteralPath $ledgerPath -PathType Leaf)) {
    throw "Migration ledger is missing: $ledgerPath"
}

$legacyRows = Import-Csv -LiteralPath $ledgerPath
$repairRows = [Collections.Generic.List[object]]::new()
$totalReplacements = 0
$pattern = '(?<![A-Za-z]:\\)(02_ported_gates|02_source_snapshot|03_replay_engine|04_inputs|05_runs|06_evidence|07_archive)[\\/]'

foreach ($row in $legacyRows) {
    $destination = [IO.Path]::GetFullPath($row.DestinationPath)
    if (-not $destination.StartsWith(([IO.Path]::GetFullPath($destinationRoot).TrimEnd('\') + '\'), [StringComparison]::OrdinalIgnoreCase)) {
        throw "Ledger destination escaped Rolex document root: $destination"
    }
    if (-not (Test-Path -LiteralPath $destination -PathType Leaf)) {
        throw "Migrated Rolex document is missing: $destination"
    }

    $before = [IO.File]::ReadAllText($destination)
    $replacementCount = [Text.RegularExpressions.Regex]::Matches($before, $pattern).Count
    $after = [Text.RegularExpressions.Regex]::Replace(
        $before,
        $pattern,
        { param($match) 'E:\ROLEX_COMPREHENSIVE\' + $match.Groups[1].Value + '\' }
    )
    if ($after -ne $before) {
        [IO.File]::WriteAllText($destination, $after, [Text.UTF8Encoding]::new($false))
    }
    $totalReplacements += $replacementCount
    $destinationHash = (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash

    $source = [IO.Path]::GetFullPath($row.SourcePath)
    if (-not $source.StartsWith(([IO.Path]::GetFullPath($sourceRoot).TrimEnd('\') + '\'), [StringComparison]::OrdinalIgnoreCase)) {
        throw "Ledger source escaped standalone Rolex root: $source"
    }
    $pointer = @(
        $pointerMarker,
        '# Moved to Qovaryx',
        '',
        'The authoritative document body moved to:',
        '',
        ('`' + $destination + '`'),
        '',
        ('**Original SHA-256 before path repair:** `' + $row.Sha256 + '`'),
        ('**Current destination SHA-256:** `' + $destinationHash + '`'),
        '',
        'Only references to excluded standalone Rolex code, input, run, evidence,',
        'and archive paths were normalized after the move. Those trees remain under',
        '`E:\ROLEX_COMPREHENSIVE`; this compatibility pointer preserves old links.'
    ) -join "`r`n"
    [IO.File]::WriteAllText($source, $pointer + "`r`n", [Text.UTF8Encoding]::new($false))

    $repairRows.Add([pscustomobject]@{
        RelativePath = $row.RelativePath
        SourcePath = $source
        DestinationPath = $destination
        OriginalSha256 = $row.Sha256
        DestinationSha256 = $destinationHash
        Bytes = (Get-Item -LiteralPath $destination).Length
        LinkRepairCount = $replacementCount
        Status = 'MOVED_BODY_POINTER_LEFT_PATHS_REPAIRED'
    })
}

$repairRows | Export-Csv -LiteralPath $ledgerPath -NoTypeInformation -Encoding utf8
Write-Output ("Rolex migrated documents verified: {0}" -f $repairRows.Count)
Write-Output ("Excluded-tree references normalized: {0}" -f $totalReplacements)
