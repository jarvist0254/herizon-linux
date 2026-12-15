[CmdletBinding()]
param(
    [int]$PollSeconds = 30,
    [int]$MaxPolls = 0,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$statePath = Join-Path $root 'state\local_retrieval_refresh.json'
$receiptPath = Join-Path $root 'state\local_retrieval_gateway_refresh.json'
$taskName = 'LocalAIManifestRetrieval'
$gatewayUrl = 'http://127.0.0.1:8077'

function Test-GatewayHealthy {
    try {
        Invoke-RestMethod -Uri "$gatewayUrl/health" -TimeoutSec 3 | Out-Null
        return $true
    } catch {
        return $false
    }
}

function Restart-GatewayAfterSealedRetrieval {
    $gateways = @(Get-CimInstance Win32_Process -Filter "Name='wsl.exe'" |
        Where-Object { $_.CommandLine -match 'python3 server/gateway\.py' })
    $ids = @($gateways | ForEach-Object ProcessId)
    $roots = @($gateways | Where-Object { $_.ParentProcessId -notin $ids })
    if ($roots.Count -ne 1) {
        throw "refusing gateway refresh: expected one gateway process tree, found $($roots.Count)"
    }
    if ($DryRun) {
        Write-Host "Dry run: would restart verified gateway process $($roots[0].ProcessId)."
        return
    }
    Stop-Process -Id $roots[0].ProcessId -Force
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {
        if (-not (Test-GatewayHealthy)) { break }
        Start-Sleep -Milliseconds 500
    }
    if (Test-GatewayHealthy) { throw 'gateway stayed healthy after targeted process stop' }

    & (Join-Path $PSScriptRoot 'start_local_inference_gateway.ps1')
    $deadline = (Get-Date).AddSeconds(45)
    while ((Get-Date) -lt $deadline) {
        try {
            $catalog = Invoke-RestMethod -Uri "$gatewayUrl/v1/model-sets" -TimeoutSec 3
            $winner = @($catalog.data | Where-Object {
                $_.id -eq 'qwen36-q3-16k' -and $_.status -eq 'admitted'
            })
            if ($winner.Count -eq 1) {
                [ordered]@{
                    refreshed_at = (Get-Date).ToUniversalTime().ToString('o')
                    model_set = $winner[0].id
                    status = $winner[0].status
                    retrieval_state = $statePath
                } | ConvertTo-Json | Set-Content -LiteralPath $receiptPath -Encoding utf8
                Write-Host 'Gateway refreshed and Desktop catalog now exposes qwen36-q3-16k.'
                return
            }
        } catch {
            # The new loopback listener may not be ready yet.
        }
        Start-Sleep -Seconds 1
    }
    throw 'gateway restart completed but its Desktop catalog did not expose the sealed Qwen 3.6 winner'
}

for ($poll = 1; $MaxPolls -eq 0 -or $poll -le $MaxPolls; $poll++) {
    try {
        $state = Get-Content -Raw -LiteralPath $statePath | ConvertFrom-Json
        $task = Get-ScheduledTask -TaskName $taskName
        $taskInfo = Get-ScheduledTaskInfo -TaskName $taskName
        $sealed = ($null -eq $state.next_offset)
        $taskSucceeded = ($task.State -ne 'Running' -and $taskInfo.LastTaskResult -eq 0)
        if ($sealed -and $taskSucceeded) {
            Restart-GatewayAfterSealedRetrieval
            exit 0
        }
    } catch {
        Write-Warning "retrieval/gateway refresh check deferred: $($_.Exception.Message)"
    }
    if ($MaxPolls -gt 0 -and $poll -ge $MaxPolls) { exit 3 }
    Start-Sleep -Seconds $PollSeconds
}
