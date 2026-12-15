$target = 'E:\JE_Horizon\herizon-linux\vm-lab\flash_herizon_usb.ps1'
$tokens = $null
$errors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile($target, [ref]$tokens, [ref]$errors)
if ($errors.Count -eq 0) { Write-Host 'PARSE-OK' } else { $errors | ForEach-Object { Write-Host $_.Message } }
