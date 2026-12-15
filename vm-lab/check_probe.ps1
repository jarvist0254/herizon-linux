Start-Sleep -Seconds 60
$log = 'C:\Users\user\AppData\Local\Temp\diskprobe.txt'
if (Test-Path $log) { Get-Content $log } else { Write-Host 'NO-PROBE-YET' }
