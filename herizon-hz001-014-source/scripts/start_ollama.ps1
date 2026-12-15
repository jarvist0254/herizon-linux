# Launch the farm's Ollama runtime with the exact environment the recipes need.
# Bound to 0.0.0.0 so the WSL-side orchestrator can reach it; the box is behind
# Tailscale + the Windows firewall, and nothing here listens on a public NIC.
$ErrorActionPreference = 'Stop'
$root = 'E:\python_gpu\local_ai_farm'
$env:OLLAMA_HOST              = '0.0.0.0:11434'
$env:OLLAMA_MODELS            = 'D:\DevCache\ollama'
$env:OLLAMA_MAX_LOADED_MODELS = '4'    # concurrent residency is the whole point
$env:OLLAMA_NUM_PARALLEL      = '2'
$env:OLLAMA_KEEP_ALIVE        = '10m'
$env:OLLAMA_FLASH_ATTENTION   = '1'
$env:OLLAMA_KV_CACHE_TYPE     = 'q8_0'
$env:OLLAMA_CONTEXT_LENGTH    = '8192'  # per-request num_ctx overrides this
$env:OLLAMA_SCHED_SPREAD      = '0'
$env:OLLAMA_DEBUG             = 'INFO'
New-Item -ItemType Directory -Force -Path 'D:\DevCache\ollama' | Out-Null
New-Item -ItemType Directory -Force -Path "$root\logs" | Out-Null
Get-Process ollama -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 1
Start-Process -FilePath "$root\runtime\ollama\ollama.exe" -ArgumentList 'serve' `
  -RedirectStandardOutput "$root\logs\ollama_serve.out.log" `
  -RedirectStandardError  "$root\logs\ollama_serve.err.log" `
  -WindowStyle Hidden
Start-Sleep -Seconds 4
try { (Invoke-WebRequest -Uri 'http://127.0.0.1:11434/api/version' -UseBasicParsing).Content }
catch { Write-Error "ollama did not come up: $_" }

# SPEC 451: STAMP, so a later audit can tell whether the daemon it is measuring
# on was started by THIS launcher or by a probe's partial restart. On 2026-08-27
# the serving daemon turned out to have been started by `kv_sweep.py`'s restore
# line -- six of ten OLLAMA_* variables -- and every row of the current build was
# measured on it. Nothing could have detected that, because no row records the
# daemon's environment and the daemon does not expose it.
$stampPath = "E:\python_gpu\local_ai_farm\results\daemon_start.json"
$stamp = @{ started = (Get-Date).ToUniversalTime().ToString("o")
            by = "start_ollama.ps1"
            settings = (Get-ChildItem env: | Where-Object { $_.Name -like "OLLAMA_*" } |
                        ForEach-Object { "$($_.Name)=$($_.Value)" }) } | ConvertTo-Json -Depth 4
Set-Content -Path $stampPath -Value $stamp -Encoding UTF8
