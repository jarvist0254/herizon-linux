param(
    [string]$Root = 'E:\python_gpu\local_ai_farm'
)

$ErrorActionPreference = 'Stop'
$log = Join-Path $Root 'logs\absolute_recipe_after_current.log'

function Invoke-WslFarm([string]$Command) {
    & wsl.exe -d Ubuntu-24.04 --exec /bin/sh -c "cd /mnt/e/python_gpu/local_ai_farm && $Command" *>> $log
    if ($LASTEXITCODE -ne 0) {
        throw "WSL farm command failed ($LASTEXITCODE): $Command"
    }
}

while ($true) {
    $live = wsl.exe -d Ubuntu-24.04 --exec /bin/sh -c "ps -eo args= | grep '[r]un_current_model_tournament.py' || true"
    if (-not [string]::IsNullOrWhiteSpace(($live -join "`n"))) {
        Start-Sleep -Seconds 60
        continue
    }
    break
}

Set-Location $Root
Invoke-WslFarm 'python3 scripts/run_absolute_large_model_phase.py'
Invoke-WslFarm 'python3 scripts/run_current_model_tournament.py --profiles results/absolute_recipe_profiles.json --footprints results/absolute_model_footprints.json --out results/absolute_model_tournament.jsonl --config-output results/absolute_model_tournament_config.json --tasks all'
Invoke-WslFarm 'python3 scripts/finalize_final_tournament.py --rows results/absolute_model_tournament.jsonl --profiles results/absolute_recipe_profiles.json --config results/absolute_model_tournament_config.json --output results/absolute_recipe_selection.json --markdown-output results/ABSOLUTE_RECIPE_SELECTION.md --desktop-output /mnt/c/Users/user/Desktop/LOCAL_AI_FARM_STATUS_20260829.md'
