#Requires -RunAsAdministrator
# Read-only probe: bind to the exact authorized Kingston, then read one sector.
param([int]$DiskNumber = 5, [string]$Report = 'E:\tmp\herizon-kingston-probe.json')
$ErrorActionPreference = 'Stop'
$result = [ordered]@{ started_at = [DateTime]::UtcNow.ToString('o'); state = 'RUNNING'; disk_number = $DiskNumber; bytes_read = 0; writes = 0 }
function Save { $result | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $Report -Encoding UTF8 }
Save
try {
    $expected = 'USBSTOR\DISK&VEN_KINGSTON&PROD_DATATRAVELER_3.0&REV_0000\E0D55E6CE77A1A3159B60646&0'
    $device = Get-CimInstance Win32_DiskDrive -Filter "Index=$DiskNumber"
    $diskInfo = Get-Disk -Number $DiskNumber
    if ($null -eq $device -or $device.PNPDeviceID -ine $expected -or $diskInfo.BusType -ne 'USB' -or $diskInfo.IsBoot -or $diskInfo.IsSystem -or $diskInfo.Size -lt 55GB -or $diskInfo.Size -gt 68GB) { throw 'Target identity refused before opening disk.' }
    $result.identity_verified = $true
    $result.size_bytes = $diskInfo.Size
    $result.operation = 'READ_SECTOR_ZERO'
    Save
    $stream = [IO.FileStream]::new("\\.\PhysicalDrive$DiskNumber", [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
    try {
        $sector = New-Object byte[] 512
        $count = $stream.Read($sector, 0, $sector.Length)
        $result.bytes_read = $count
        if ($count -ne 512) { throw "Short sector read: $count bytes." }
        $result.state = 'PASS'
    } finally { $stream.Dispose() }
} catch {
    $result.state = 'FAIL'
    $result.error = $_.Exception.ToString()
} finally {
    $result.finished_at = [DateTime]::UtcNow.ToString('o')
    Save
}
if ($result.state -ne 'PASS') { exit 1 }
