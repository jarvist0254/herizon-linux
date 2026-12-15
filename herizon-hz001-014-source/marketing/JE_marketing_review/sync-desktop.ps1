$ErrorActionPreference = 'Stop'
$taskDesktop = 'C:\Users\user\Desktop'
$taskAdsSource = 'E:\JE_marketing_ads'
$taskAdsTarget = Join-Path $taskDesktop 'JE_marketing_ads'
$taskBackup = 'E:\JE_marketing_review\desktop-before-sync-20260906'
$taskMappings = [System.Collections.Generic.List[object]]::new()
$taskMappings.Add([pscustomobject]@{ Source='E:\JE_marketing.md'; Target=(Join-Path $taskDesktop 'JE_marketing.md'); Relative='JE_marketing.md' })
foreach ($taskName in @('README_CURRENT.md','FB_PAGE_AMEND.md')) {
    $taskMappings.Add([pscustomobject]@{ Source=(Join-Path $taskAdsSource $taskName); Target=(Join-Path $taskAdsTarget $taskName); Relative=('JE_marketing_ads\' + $taskName) })
}
$taskV2 = Join-Path $taskAdsSource 'v2'
# Bounded enumeration of the newly generated package only. No browser profile or sibling tree is copied.
foreach ($taskFile in Get-ChildItem -LiteralPath $taskV2 -File -Recurse) {
    $taskRelative = $taskFile.FullName.Substring($taskV2.Length + 1)
    $taskMappings.Add([pscustomobject]@{ Source=$taskFile.FullName; Target=(Join-Path (Join-Path $taskAdsTarget 'v2') $taskRelative); Relative=('JE_marketing_ads\v2\' + $taskRelative) })
}
$taskRows = foreach ($taskMap in $taskMappings) {
    $taskResolved = [IO.Path]::GetFullPath($taskMap.Target)
    if (-not $taskResolved.StartsWith(($taskDesktop + '\'), [StringComparison]::OrdinalIgnoreCase)) { throw 'Target escapes the named Desktop scope.' }
    $taskSourceHash = (Get-FileHash -LiteralPath $taskMap.Source -Algorithm SHA256).Hash
    $taskPriorHash = $null
    if (Test-Path -LiteralPath $taskResolved) {
        $taskPriorHash = (Get-FileHash -LiteralPath $taskResolved -Algorithm SHA256).Hash
        if ($taskPriorHash -ne $taskSourceHash) {
            $taskBackupPath = Join-Path $taskBackup $taskMap.Relative
            New-Item -ItemType Directory -Path (Split-Path -Parent $taskBackupPath) -Force | Out-Null
            if (Test-Path -LiteralPath $taskBackupPath) { $taskBackupPath = $taskBackupPath + '.' + $taskPriorHash.Substring(0,12) }
            if (-not (Test-Path -LiteralPath $taskBackupPath)) { Copy-Item -LiteralPath $taskResolved -Destination $taskBackupPath }
        }
    }
    New-Item -ItemType Directory -Path (Split-Path -Parent $taskResolved) -Force | Out-Null
    if ($taskPriorHash -ne $taskSourceHash) { Copy-Item -LiteralPath $taskMap.Source -Destination $taskResolved -Force }
    $taskFinalHash = (Get-FileHash -LiteralPath $taskResolved -Algorithm SHA256).Hash
    if ($taskSourceHash -ne $taskFinalHash) { throw ('Mirror mismatch: ' + $taskResolved) }
    [pscustomobject]@{source=$taskMap.Source; target=$taskResolved; sha256=$taskFinalHash; matched=$true; previous_sha256=$taskPriorHash}
}
$taskReceipt = [pscustomobject]@{checked_at=[DateTime]::UtcNow.ToString('o'); file_count=@($taskRows).Count; mismatches=0; scope='Root plan plus README_CURRENT, FB_PAGE_AMEND and complete v2 package only'; files=@($taskRows)}
$taskReceipt | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath 'E:\JE_marketing_review\desktop-mirror-receipt.json' -Encoding UTF8
[pscustomobject]@{file_count=$taskReceipt.file_count; mismatches=0; receipt='E:\JE_marketing_review\desktop-mirror-receipt.json'} | ConvertTo-Json -Compress
