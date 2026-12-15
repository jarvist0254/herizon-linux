$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot '..\flash_herizon_usb.ps1'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($scriptPath, [ref]$null, [ref]$null)
$definition = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Assert-KingstonTarget' }, $true)
if ($null -eq $definition) { throw 'FAIL: flasher has no independently testable exact-device gate.' }
Invoke-Expression $definition.Extent.Text
$identity = 'USBSTOR\DISK&VEN_KINGSTON&PROD_DATATRAVELER_3.0&REV_0000\E0D55E6CE77A1A3159B60646&0'
function Target([hashtable]$changes) {
    $data = @{ Number=5; PNPDeviceID=$identity; BusType='USB'; Size=61991813120; IsBoot=$false; IsSystem=$false; IsOffline=$false; IsReadOnly=$false }
    foreach ($key in $changes.Keys) { $data[$key]=$changes[$key] }
    return [pscustomobject]$data
}
Assert-KingstonTarget (Target @{})
$cases = @(
    @{ PNPDeviceID='USBSTOR\DISK&VEN_KINGSTON&PROD_DATATRAVELER_3.0&REV_0000\OTHER_SERIAL&0' },
    @{ PNPDeviceID='SCSI\DISK&VEN_NVME&PROD_KINGSTON_SNV3S20\HOST_DISK' },
    @{ BusType='NVMe' }, @{ Size=2000398934016 }, @{ Size=1GB },
    @{ IsBoot=$true }, @{ IsSystem=$true }, @{ IsOffline=$true }, @{ IsReadOnly=$true }
)
foreach ($change in $cases) {
    $refused = $false
    try { Assert-KingstonTarget (Target $change) } catch { $refused = $true }
    if (-not $refused) { throw ('FAIL: unsafe target accepted: ' + ($change | ConvertTo-Json -Compress)) }
}
'PASS: exact Kingston accepted; 9 unsafe target variants refused; no device opened.'
