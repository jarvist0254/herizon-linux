Start-Sleep -Seconds 45
$log = 'C:\Users\user\AppData\Local\Temp\diskprobe2.txt'
if (Test-Path $log) { Get-Content $log } else { Write-Host 'NO-PROBE2-YET' }
