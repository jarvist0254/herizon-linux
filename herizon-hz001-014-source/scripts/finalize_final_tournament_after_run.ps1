param(
    [string]$Root = 'E:\python_gpu\local_ai_farm'
)

$ErrorActionPreference = 'Stop'
$log = Join-Path $Root 'logs\finalize_final_tournament_after_run.log'

while ($true) {
    $live = wsl.exe -d Ubuntu-24.04 --exec /bin/sh -c "ps -eo args= | grep '[r]un_current_model_tournament.py' || true"
    if (-not [string]::IsNullOrWhiteSpace(($live -join "`n"))) {
        Start-Sleep -Seconds 60
        continue
    }
    break
}

Set-Location $Root
& python scripts\finalize_final_tournament.py `
    --rows results\final_model_tournament.jsonl `
    --profiles results\final_recipe_profiles.json `
    --config results\final_model_tournament_config.json `
    --output results\final_recipe_selection.json `
    --markdown-output results\FINAL_RECIPE_SELECTION.md `
    --desktop-output C:\Users\user\Desktop\LOCAL_AI_FARM_STATUS_20260829.md *>> $log
exit $LASTEXITCODE
