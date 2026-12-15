$out = 'C:\Users\user\AppData\Local\Temp\diskprobe.txt'
Remove-Item $out -ErrorAction SilentlyContinue
function Log([string]$m) { Write-Host $m; Add-Content $out $m }
$sig = '[DllImport("kernel32.dll", SetLastError=true)] public static extern Microsoft.Win32.SafeHandles.SafeFileHandle CreateFile(string f, uint a, uint s, System.IntPtr sec, uint c, uint fl, System.IntPtr t); [DllImport("kernel32.dll", SetLastError=true)] public static extern bool DeviceIoControl(Microsoft.Win32.SafeHandles.SafeFileHandle h, uint c, System.IntPtr i, uint il, ref long o, uint ol, ref uint r, System.IntPtr ov);'
$K = Add-Type -MemberDefinition $sig -Name KIO2 -Namespace Win32 -PassThru
$h = $K::CreateFile('\\.\PhysicalDrive5', 0x80000000, 7, [System.IntPtr]::Zero, 3, 0, [System.IntPtr]::Zero)
Log ('handle invalid: ' + $h.IsInvalid)
[long]$len = 0
[uint]$ret = 0
$ok = $K::DeviceIoControl($h, 0x7405C, [System.IntPtr]::Zero, 0, [ref]$len, 8, [ref]$ret, [System.IntPtr]::Zero)
Log ('ioctl ok: ' + $ok + ' length: ' + $len + ' win32err: ' + [Runtime.InteropServices.Marshal]::GetLastWin32Error())
try {
  $fs = New-Object IO.FileStream('\\.\PhysicalDrive5', [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
  try { Log ('filestream Length: ' + $fs.Length + ' CanSeek: ' + $fs.CanSeek) } finally { $fs.Close() }
} catch { Log ('filestream FAILED: ' + $_.Exception.Message) }
Log 'PROBE-DONE'
