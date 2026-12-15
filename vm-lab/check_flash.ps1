Start-Sleep -Seconds 90
$log = 'C:\Users\user\AppData\Local\Temp\flash-transcript.txt'
if (Test-Path $log) { Get-Content $log | Select-Object -Last 20 } else { Write-Host 'NO-TRANSCRIPT-YET' }
