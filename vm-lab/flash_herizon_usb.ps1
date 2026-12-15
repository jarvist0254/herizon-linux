#Requires -RunAsAdministrator
<# Whole-disk flash bound to the exact authorized Kingston.
   No drive letter or DiskPart clean. Success requires complete readback. #>
param([int]$DiskNumber = -1, [switch]$ValidateOnly, [switch]$VerifyOnly)
$ErrorActionPreference = 'Stop'
$Iso = 'E:\JE_Horizon\herizon-linux\vm-lab\releases\1.1.9-dev\herizon-os-1.1.9-dev-amd64.iso'
$ExpectedSha = '51ba3f1e9a1d4b7b648748291d0372a3b8c30770f9a4b4a6aa62af631d534e74'
$ExpectedSize = 7275921408
$ExpectedDevice = 'USBSTOR\DISK&VEN_KINGSTON&PROD_DATATRAVELER_3.0&REV_0000\E0D55E6CE77A1A3159B60646&0'
$StatusFile = Join-Path $env:TEMP 'herizon-flash.status.txt'
$ReceiptFile = Join-Path $env:TEMP 'herizon-flash.receipt.json'
$receipt = [ordered]@{ state='RUNNING'; started_at=[DateTime]::UtcNow.ToString('o'); image=$Iso; bytes_written=0; bytes_verified=0; full_readback_sha256=$null }
[IO.File]::WriteAllText($StatusFile, '')
function Say([string]$message) {
    Write-Host $message
    Add-Content -LiteralPath $StatusFile -Value $message
    $receipt.updated_at=[DateTime]::UtcNow.ToString('o')
    $receipt | ConvertTo-Json | Set-Content -LiteralPath $ReceiptFile -Encoding UTF8
}
function Assert-KingstonTarget($Target) {
    $authorized = 'USBSTOR\DISK&VEN_KINGSTON&PROD_DATATRAVELER_3.0&REV_0000\E0D55E6CE77A1A3159B60646&0'
    if ($Target.PNPDeviceID -ine $authorized) { throw 'IDENTITY REFUSED: not the exact authorized Kingston instance.' }
    if ($Target.BusType -ne 'USB' -or $Target.Size -lt 55GB -or $Target.Size -gt 68GB) { throw 'TARGET REFUSED: USB bus/capacity gates failed.' }
    if ($Target.IsBoot -or $Target.IsSystem -or $Target.IsOffline -or $Target.IsReadOnly) { throw 'TARGET REFUSED: boot/system/offline/read-only disk.' }
}
function Read-Target {
    $devices = @(Get-CimInstance Win32_DiskDrive | Where-Object { $_.PNPDeviceID -ieq $ExpectedDevice })
    if ($devices.Count -ne 1) { throw 'IDENTITY REFUSED: expected exactly one authorized Kingston.' }
    $device = $devices[0]
    if ($DiskNumber -ge 0 -and $device.Index -ne $DiskNumber) { throw 'IDENTITY REFUSED: requested disk number belongs to another device.' }
    $info = Get-Disk -Number $device.Index -ErrorAction Stop
    $target = [pscustomobject]@{ Number=$info.Number; PNPDeviceID=$device.PNPDeviceID; BusType=$info.BusType; Size=$info.Size; IsBoot=$info.IsBoot; IsSystem=$info.IsSystem; IsOffline=$info.IsOffline; IsReadOnly=$info.IsReadOnly }
    Assert-KingstonTarget $target
    return $target
}
$drive = $null
$volumeHandles = [Collections.Generic.List[IO.FileStream]]::new()
try {
    Say 'STEP 1/5 verify exact Kingston device identity'
    $target = Read-Target
    $receipt.disk_number = $target.Number
    $receipt.device_identity = $target.PNPDeviceID
    Say "  authorized USB disk $($target.Number), capacity $($target.Size) bytes"
    Say 'STEP 2/5 verify complete ISO size and SHA-256'
    $isoInfo = Get-Item -LiteralPath $Iso -ErrorAction Stop
    if ($isoInfo.Length -ne $ExpectedSize) { throw "ISO size mismatch: $($isoInfo.Length)" }
    $sha = (Get-FileHash -LiteralPath $Iso -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($sha -ne $ExpectedSha) { throw 'ISO SHA-256 mismatch.' }
    Say '  ISO verified'
    if ($ValidateOnly) { $receipt.state='VALIDATED'; Say 'RESULT: VALIDATED -- no device opened or written'; exit 0 }
    Say 'STEP 3/5 lock only volumes belonging to the verified USB disk'
    if (-not $VerifyOnly) {
        if (-not ('Herizon.VolumeControl' -as [type])) {
            Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
namespace Herizon {
 public static class VolumeControl {
  [DllImport("kernel32.dll", SetLastError=true)]
  public static extern bool DeviceIoControl(SafeFileHandle handle, uint code, IntPtr input, uint inputSize, IntPtr output, uint outputSize, out uint bytesReturned, IntPtr overlapped);
 }
}
'@
        }
        $partitionErrors = @()
        $partitions = @(Get-Partition -DiskNumber $target.Number -ErrorAction SilentlyContinue -ErrorVariable partitionErrors)
        foreach ($problem in $partitionErrors) {
            if ($problem.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound*') { throw $problem }
        }
        $paths = @($partitions | ForEach-Object { $_.AccessPaths } | Where-Object { $_ -like '\\?\Volume{*}\' } | Select-Object -Unique)
        foreach ($volumePath in $paths) {
            $handle = [IO.FileStream]::new($volumePath.TrimEnd('\'), [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::ReadWrite)
            $volumeHandles.Add($handle)
            [uint32]$returned = 0
            foreach ($code in @(0x00090018, 0x00090020)) {
                if (-not [Herizon.VolumeControl]::DeviceIoControl($handle.SafeFileHandle, $code, [IntPtr]::Zero, 0, [IntPtr]::Zero, 0, [ref]$returned, [IntPtr]::Zero)) {
                    throw "Volume lock/dismount refused (Win32 $([Runtime.InteropServices.Marshal]::GetLastWin32Error())). No image bytes written."
                }
            }
        }
        Say "  locked $($volumeHandles.Count) target volumes; no partition-table clean"
    }
    $rechecked = Read-Target
    if ($rechecked.Number -ne $target.Number) { throw 'Target disk number changed before opening.' }
    $access = if ($VerifyOnly) { [IO.FileAccess]::Read } else { [IO.FileAccess]::ReadWrite }
    $drive = [IO.FileStream]::new("\\.\PhysicalDrive$($target.Number)", [IO.FileMode]::Open, $access, [IO.FileShare]::ReadWrite)
    $buffer = New-Object byte[] (4MB)
    if (-not $VerifyOnly) {
        Say "STEP 4/5 write $ExpectedSize bytes -- do not remove the USB"
        $source = [IO.File]::OpenRead($Iso)
        try {
            [long]$total = 0
            $nextPercent = 5
            while (($count = $source.Read($buffer, 0, $buffer.Length)) -gt 0) {
                $drive.Write($buffer, 0, $count)
                $total += $count
                $receipt.bytes_written = $total
                $percent = [int][Math]::Floor(100.0 * $total / $ExpectedSize)
                if ($percent -ge $nextPercent) { Say "  write $percent% ($total bytes)"; $nextPercent += 5 }
            }
            $drive.Flush($true)
            if ($total -ne $ExpectedSize) { throw "Short image write: $total bytes." }
        } finally { $source.Dispose() }
        $drive.Dispose()
        $drive = [IO.FileStream]::new("\\.\PhysicalDrive$($target.Number)", [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
    }
    Say 'STEP 5/5 verify the complete image from the USB device'
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        [long]$remaining = $ExpectedSize
        $nextPercent = 10
        while ($remaining -gt 0) {
            $wanted = [int][Math]::Min([long]$buffer.Length, $remaining)
            $count = $drive.Read($buffer, 0, $wanted)
            if ($count -le 0) { throw 'Device ended before the complete image was read.' }
            [void]$hash.TransformBlock($buffer, 0, $count, $null, 0)
            $remaining -= $count
            $receipt.bytes_verified = $ExpectedSize - $remaining
            $percent = [int][Math]::Floor(100.0 * $receipt.bytes_verified / $ExpectedSize)
            if ($percent -ge $nextPercent) { Say "  verify $percent%"; $nextPercent += 10 }
        }
        [void]$hash.TransformFinalBlock([byte[]]@(), 0, 0)
        $readback = [BitConverter]::ToString($hash.Hash).Replace('-', '').ToLowerInvariant()
        $receipt.full_readback_sha256 = $readback
        if ($readback -ne $ExpectedSha) { throw 'Complete USB image readback SHA-256 mismatch.' }
    } finally { $hash.Dispose() }
    $receipt.state = 'PASS'
    $receipt.finished_at = [DateTime]::UtcNow.ToString('o')
    Say "RESULT: PASS -- Herizon 1.1.9 candidate on Kingston disk $($target.Number), complete SHA-256 verified. Physical boot remains NOT_CHECKED."
} catch {
    $receipt.state = if ($receipt.bytes_written -gt 0) { 'FAILED_AFTER_WRITE' } else { 'ABORTED_BEFORE_IMAGE_WRITE' }
    $receipt.finished_at = [DateTime]::UtcNow.ToString('o')
    $receipt.error = $_.Exception.Message
    Say ("RESULT: " + $receipt.state + ' -- ' + $receipt.error)
    exit 1
} finally {
    if ($null -ne $drive) { $drive.Dispose() }
    foreach ($handle in $volumeHandles) { $handle.Dispose() }
}
