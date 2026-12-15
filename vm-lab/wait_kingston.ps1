$flag = 'C:\Users\user\AppData\Local\Temp\kingston-ready.txt'
Remove-Item $flag -ErrorAction SilentlyContinue
for ($i = 0; $i -lt 20; $i++) {
    try {
        $d = New-Object IO.DriveInfo('I:\')
        if ($d.IsReady -and $d.DriveType -eq 'Removable') {
            Add-Content $flag 'READY'
            Write-Host 'KINGSTON-READY'
            exit 0
        }
    } catch { }
    Start-Sleep -Seconds 30
}
Write-Host 'KINGSTON-NOT-FOUND'
