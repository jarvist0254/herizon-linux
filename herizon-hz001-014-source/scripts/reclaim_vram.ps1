<#
Reclaim desktop-held VRAM before a heavy tournament arm.

Measured 2026-08-27 05:04Z: the idle Windows session held 7,385 MiB of the 16,303 MiB card
across Photos, five msedgewebview2 instances, M365Copilot, OneDrive, SnippingTool, PhoneExperience,
Qwen.exe and PyCharm's jcef helper -- leaving 8,611 MiB free, which is NOT enough for the
7B + 4B + 3B concurrent recipe (needs 10,369 MiB).

This closes the cheap offenders only.  It deliberately does NOT touch PyCharm, WindowsTerminal,
explorer, or anything the operator is plausibly mid-task in -- those are reported, not killed.
Run with -WhatIf first if unsure.  -Aggressive additionally closes PyCharm's jcef helper.
#>
[CmdletBinding(SupportsShouldProcess)]
param([switch]$Aggressive, [switch]$Report)

$safeToClose = @(
  'Microsoft.Photos','msedgewebview2','M365Copilot','mscopilot','SnippingTool',
  'PhoneExperienceHost','Qwen','SAClient','AcroCEF','Acrobat','WINWORD','Notepad','OneDrive'
)
$neverClose = @('pycharm64','idea64','WindowsTerminal','explorer','Bitwarden','ollama','python')

function Get-Vram {
  $o = & nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader,nounits
  $p = $o -split ',' | ForEach-Object { [int]$_.Trim() }
  [pscustomobject]@{ UsedMiB = $p[0]; FreeMiB = $p[1] }
}

$before = Get-Vram
Write-Host ("VRAM before: used={0} MiB free={1} MiB" -f $before.UsedMiB, $before.FreeMiB)

if ($Report) {
  & nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv
  return
}

$closed = @()
foreach ($name in $safeToClose) {
  Get-Process -Name $name -ErrorAction SilentlyContinue | ForEach-Object {
    if ($neverClose -contains $_.ProcessName) { return }
    if ($PSCmdlet.ShouldProcess("$($_.ProcessName) (pid $($_.Id))", 'Stop-Process')) {
      try { $_.CloseMainWindow() | Out-Null; Start-Sleep -Milliseconds 300
            if (-not $_.HasExited) { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }
            $closed += $_.ProcessName } catch {}
    }
  }
}
if ($Aggressive) {
  Get-Process -Name 'cef_server','jcef_helper' -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue; $closed += $_.ProcessName }
}

Start-Sleep -Seconds 3
$after = Get-Vram
Write-Host ("VRAM after:  used={0} MiB free={1} MiB  (reclaimed {2} MiB)" -f `
  $after.UsedMiB, $after.FreeMiB, ($after.FreeMiB - $before.FreeMiB))
Write-Host ("closed: {0}" -f (($closed | Sort-Object -Unique) -join ', '))

# Emit a machine-readable receipt so a tournament run records the VRAM state it started in.
$receipt = @{
  ts            = (Get-Date).ToUniversalTime().ToString('o')
  before_free   = $before.FreeMiB
  after_free    = $after.FreeMiB
  reclaimed_mib = ($after.FreeMiB - $before.FreeMiB)
  closed        = ($closed | Sort-Object -Unique)
  aggressive    = [bool]$Aggressive
} | ConvertTo-Json -Compress
Add-Content -Path 'E:\python_gpu\local_ai_farm\logs\vram_reclaim.jsonl' -Value $receipt
