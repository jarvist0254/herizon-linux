$out = 'C:\Users\user\AppData\Local\Temp\diskprobe2.txt'
Remove-Item $out -ErrorAction SilentlyContinue
function Log([string]$m) { Write-Host $m; Add-Content $out $m }
$fs = New-Object IO.FileStream('\\.\PhysicalDrive5', [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
try
{
    $v = $fs.Length
    if ($null -eq $v) { Log 'VERDICT: Length is NULL' }
    else
    {
        Log ('VERDICT: Length has value, type ' + $v.GetType().FullName)
        if ($v -gt 55000000000) { Log 'VERDICT: SIZE-CLASS BIG (over 55GB)' }
        else { Log 'VERDICT: SIZE-CLASS SMALL (under 55GB)' }
    }
}
catch { Log 'VERDICT: EXCEPTION while reading Length' }
finally { $fs.Close() }
Log 'PROBE2-DONE'
