[CmdletBinding()]
param(
    [switch]$Apply
)

$ErrorActionPreference = 'Stop'
$sourceRoot = [IO.Path]::GetFullPath('E:\ROLEX_COMPREHENSIVE')
$destinationRoot = [IO.Path]::GetFullPath('E:\vfai-x_3.5_9b\docs\rolex\ROLEX_COMPREHENSIVE')
$ledgerPath = Join-Path $destinationRoot 'MIGRATION_LEDGER_20260907.csv'
$pointerMarker = '<!-- ROLEX_DOCUMENT_AUTHORITY: MOVED_TO_QOVARYX; migration=2026-09-07 -->'

if (-not (Test-Path -LiteralPath $sourceRoot -PathType Container)) {
    throw "Rolex source root is missing: $sourceRoot"
}
if ($destinationRoot.StartsWith($sourceRoot.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Rolex destination must not be inside the standalone source root.'
}

$sourceFiles = [Collections.Generic.List[IO.FileInfo]]::new()
foreach ($name in @('README.md', 'VERSION.md')) {
    $sourceFiles.Add((Get-Item -LiteralPath (Join-Path $sourceRoot $name)))
}
foreach ($directory in @('01_spec', '08_data_plan', '09_factory_plan')) {
    foreach ($file in (Get-ChildItem -LiteralPath (Join-Path $sourceRoot $directory) -Recurse -File -Filter '*.md' | Sort-Object FullName)) {
        $sourceFiles.Add($file)
    }
}

$rows = [Collections.Generic.List[object]]::new()
foreach ($file in ($sourceFiles | Sort-Object FullName -Unique)) {
    $relative = $file.FullName.Substring($sourceRoot.Length).TrimStart('\')
    if ($relative -match '^(02_|03_|04_inputs|05_runs|06_evidence|07_archive)(\\|$)') {
        throw "Excluded Rolex tree entered migration inventory: $relative"
    }
    $destination = [IO.Path]::GetFullPath((Join-Path $destinationRoot $relative))
    if (-not $destination.StartsWith($destinationRoot.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw "Rolex destination escaped target root: $destination"
    }
    $raw = [IO.File]::ReadAllBytes($file.FullName)
    $isPointer = [Text.Encoding]::UTF8.GetString($raw).StartsWith($pointerMarker, [StringComparison]::Ordinal)
    if ($isPointer) {
        if (-not (Test-Path -LiteralPath $destination -PathType Leaf)) {
            throw "Pointer exists without migrated document: $($file.FullName)"
        }
        $sourceHash = (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash
        $status = 'ALREADY_MOVED_POINTER_PRESENT'
    }
    else {
        $sourceHash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
        $status = if ($Apply) { 'MOVE_PENDING' } else { 'WOULD_MOVE_BODY_AND_LEAVE_POINTER' }
    }
    $rows.Add([pscustomobject]@{
        RelativePath = $relative
        SourcePath = $file.FullName
        DestinationPath = $destination
        Sha256 = $sourceHash
        Bytes = if ($isPointer) { (Get-Item -LiteralPath $destination).Length } else { $file.Length }
        Status = $status
        WasPointer = $isPointer
    })
}

if (-not $Apply) {
    $rows | Select-Object RelativePath, Bytes, Status | Format-Table -AutoSize
    Write-Output ("WHATIF Rolex documents: {0} files, {1} bytes" -f $rows.Count, (($rows | Measure-Object Bytes -Sum).Sum))
    Write-Output ("Destination: {0}" -f $destinationRoot)
    exit 0
}

$stageRoot = Join-Path $destinationRoot ('.migration-stage-' + $PID)
New-Item -ItemType Directory -Path $stageRoot -Force | Out-Null
try {
    foreach ($row in ($rows | Where-Object { -not $_.WasPointer })) {
        $stagePath = Join-Path $stageRoot $row.RelativePath
        New-Item -ItemType Directory -Path (Split-Path -Parent $stagePath) -Force | Out-Null
        Copy-Item -LiteralPath $row.SourcePath -Destination $stagePath -Force
        $stageHash = (Get-FileHash -LiteralPath $stagePath -Algorithm SHA256).Hash
        if ($stageHash -ne $row.Sha256) {
            throw "Staged Rolex hash mismatch: $($row.SourcePath)"
        }
    }

    foreach ($row in $rows) {
        New-Item -ItemType Directory -Path (Split-Path -Parent $row.DestinationPath) -Force | Out-Null
        if (-not $row.WasPointer) {
            $stagePath = Join-Path $stageRoot $row.RelativePath
            if (Test-Path -LiteralPath $row.DestinationPath -PathType Leaf) {
                $existingHash = (Get-FileHash -LiteralPath $row.DestinationPath -Algorithm SHA256).Hash
                if ($existingHash -ne $row.Sha256) {
                    throw "Refusing to overwrite divergent Qovaryx Rolex document: $($row.DestinationPath)"
                }
                Remove-Item -LiteralPath $stagePath -Force
            }
            else {
                Move-Item -LiteralPath $stagePath -Destination $row.DestinationPath
            }
            $destinationHash = (Get-FileHash -LiteralPath $row.DestinationPath -Algorithm SHA256).Hash
            if ($destinationHash -ne $row.Sha256) {
                throw "Final Rolex hash mismatch: $($row.DestinationPath)"
            }

            $pointer = @(
                $pointerMarker,
                '# Moved to Qovaryx',
                '',
                'The authoritative document body moved without content changes to:',
                '',
                ('`' + $row.DestinationPath + '`'),
                '',
                ('**SHA-256 of moved body:** `' + $row.Sha256 + '`'),
                '',
                'The standalone Rolex code, inputs, run state, and evidence remain under',
                '`E:\ROLEX_COMPREHENSIVE`; this compatibility pointer preserves old links.'
            ) -join "`r`n"
            [IO.File]::WriteAllText($row.SourcePath, $pointer + "`r`n", [Text.UTF8Encoding]::new($false))
            $row.Status = 'MOVED_BODY_POINTER_LEFT'
        }

        if (-not (Test-Path -LiteralPath $row.DestinationPath -PathType Leaf)) {
            throw "Migrated Rolex document is missing: $($row.DestinationPath)"
        }
        if ((Get-FileHash -LiteralPath $row.DestinationPath -Algorithm SHA256).Hash -ne $row.Sha256) {
            throw "Migrated Rolex document changed after move: $($row.DestinationPath)"
        }
        if (-not ([IO.File]::ReadAllText($row.SourcePath).StartsWith($pointerMarker, [StringComparison]::Ordinal))) {
            throw "Rolex compatibility pointer is missing: $($row.SourcePath)"
        }
    }

    $rows | Select-Object RelativePath, SourcePath, DestinationPath, Sha256, Bytes, Status |
        Export-Csv -LiteralPath $ledgerPath -NoTypeInformation -Encoding utf8
}
finally {
    if (Test-Path -LiteralPath $stageRoot) {
        Remove-Item -LiteralPath $stageRoot -Recurse -Force
    }
}

Write-Output ("MOVED Rolex document bodies: {0}" -f $rows.Count)
Write-Output ("Verified destination: {0}" -f $destinationRoot)
Write-Output ("Migration ledger: {0}" -f $ledgerPath)
