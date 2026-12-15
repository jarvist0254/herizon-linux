$ErrorActionPreference = 'Stop'
$VBox = 'C:\Program Files\Oracle\VirtualBox\VBoxManage.exe'
$Name = 'herizon-build-120-20261006'
$VmRoot = 'E:\JE_Horizon\herizon-linux\vm-lab\build-vm-120-20261006'
$Iso = 'E:\JE_Horizon\herizon-linux\vm-lab\releases\1.1.10-dev\herizon-os-1.1.10-dev-amd64.iso'
$Sha = 'e9e27bbdfa767218a6af75be84ebd6e080ca5ed76b8d945706d21bf4038967a4'
function VBox([string[]] $Arguments) {
    & $script:VBox @Arguments
    if ($LASTEXITCODE -ne 0) { throw ('VirtualBox failed: ' + ($Arguments -join ' ')) }
}
if ((& $VBox list runningvms).Length -gt 0) { throw 'Unrelated guest is running; zero changes.' }
if ((& $VBox list vms) -match ('"' + [regex]::Escape($Name) + '"')) { throw 'Owned VM already exists; refusing reuse.' }
if (Test-Path -LiteralPath $VmRoot) { throw 'Build VM directory already exists; refusing overwrite.' }
if ((Get-FileHash -LiteralPath $Iso -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Sha) { throw 'ISO hash mismatch' }
New-Item -ItemType Directory -Path $VmRoot | Out-Null
VBox @('createvm','--name',$Name,'--ostype','Debian_64','--register','--basefolder',$VmRoot)
VBox @('modifyvm',$Name,'--memory','8192','--cpus','4','--vram','128','--graphicscontroller','vmsvga','--nic1','nat','--audio','none','--boot1','dvd','--boot2','disk','--boot3','none','--boot4','none','--firmware','bios','--uart1','0x3F8','4','--uartmode1','file',"$VmRoot\serial.log",'--uart2','0x2F8','3','--uartmode2','file',"$VmRoot\evidence.log",'--natpf1','artifacts,tcp,127.0.0.1,61391,,8080')
VBox @('createmedium','disk','--filename',"$VmRoot\build.vdi",'--size','81920','--format','VDI')
VBox @('storagectl',$Name,'--name','SATA','--add','sata','--controller','IntelAhci')
VBox @('storageattach',$Name,'--storagectl','SATA','--port','0','--device','0','--type','hdd','--medium',"$VmRoot\build.vdi")
VBox @('storageattach',$Name,'--storagectl','SATA','--port','1','--device','0','--type','dvddrive','--medium',$Iso)
VBox @('startvm',$Name,'--type','headless')
'Only the newly created Herizon build VM and its blank VDI were changed.'
