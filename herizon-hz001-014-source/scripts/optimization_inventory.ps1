# Read-only model/hardware inventory; writes only a new diagnostic evidence file.
param([string]$Output = 'E:\python_gpu\local_ai_farm\results\optimization_20260905\inventory.json')
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath $Output) { throw 'Refusing to overwrite an existing inventory receipt' }
$inventoryModels = (Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 30).models
$inventoryRows = foreach ($item in $inventoryModels) {
    try {
        $show = Invoke-RestMethod 'http://127.0.0.1:11434/api/show' -Method Post -ContentType 'application/json' -Body (@{model=$item.name; verbose=$false} | ConvertTo-Json) -TimeoutSec 60
        $metadata = [ordered]@{}
        foreach ($property in $show.model_info.PSObject.Properties) {
            if ($property.Value -is [array]) { $metadata[$property.Name] = @{array_count=$property.Value.Count} }
            else { $metadata[$property.Name] = $property.Value }
        }
        [ordered]@{name=$item.name; digest=$item.digest; artifact_bytes=$item.size; details=$show.details; capabilities=$show.capabilities; parameters=$show.parameters; model_info=$metadata; live_validated_context=$null; status='metadata_only'}
    } catch { [ordered]@{name=$item.name; digest=$item.digest; status='metadata_error'; error=$_.Exception.Message} }
}
$receipt = [ordered]@{
    observed_at=(Get-Date).ToUniversalTime().ToString('o')
    runtime=(Invoke-RestMethod 'http://127.0.0.1:11434/api/version')
    residency=(Invoke-RestMethod 'http://127.0.0.1:11434/api/ps')
    cpu=(Get-CimInstance Win32_Processor | Select-Object Name)
    memory=(Get-CimInstance Win32_OperatingSystem | Select-Object TotalVisibleMemorySize,FreePhysicalMemory,TotalVirtualMemorySize,FreeVirtualMemory)
    storage=(Get-Volume -DriveLetter C,D,E | Select-Object DriveLetter,FileSystem,Size,SizeRemaining)
    gpu=(& nvidia-smi --query-gpu=name,driver_version,memory.total,memory.used,memory.free --format=csv,noheader,nounits)
    models=@($inventoryRows)
}
$receipt | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $Output -Encoding utf8
Write-Output "Recorded $($inventoryRows.Count) metadata entries without model loads: $Output"
