#!/bin/bash
# Keep the Ollama daemon alive for the duration of an unattended run.
#
# The KV-quant sweep restarts the daemon three times (OLLAMA_KV_CACHE_TYPE is a
# per-daemon setting).  If the last restart fails, every remaining cell of a
# ~22-hour grid fails against a dead endpoint -- and the runner records each as a
# legitimate error row, so the failure would look like 1,200 arms losing rather
# than one process being down.
#
# Independent of every chain script on purpose: the thing that guards a run must
# not be inside the thing it guards.  Polls, never restarts pre-emptively, and
# logs each recovery so a run with a restart in it is distinguishable from a
# clean one.
cd /mnt/e/python_gpu/local_ai_farm
HOST=$(python3 -c "import sys;sys.path.insert(0,'.');from farm import config;print(config.OLLAMA_HOST)")
PS1='E:\python_gpu\local_ai_farm\scripts\start_ollama.ps1'
POWERSHELL=/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe
fails=0
while true; do
  if curl -sf --max-time 8 "http://$HOST/api/version" >/dev/null 2>&1; then
    fails=0
    # ORPHAN REAP. Ollama runs one llama-server per loaded model. If the daemon
    # reports zero models but llama-server processes exist, those are abandoned
    # children holding VRAM the scheduler thinks is free -- ten of them held
    # 12.4 GB and every arm was refused while nothing was computing (SPEC 82).
    #
    # Only reaps when the daemon says ZERO models: with any model loaded, a
    # llama-server is legitimate and killing it would abort a live cell.
    # CONFIRM THE ZERO (SPEC 342). "0 models + a llama-server alive" was assumed
    # to mean ORPHAN. It also means COLD LOAD IN PROGRESS: ollama reports no
    # models until the load completes, while the server it just spawned is
    # perfectly legitimate. Measured on this run: 119 of 134 dead cells had a reap
    # land INSIDE their own lifetime, a median of 2 s before they ended having
    # invoked no model. The reaper was killing the loads.
    #
    # A single poll cannot tell the two apart. Two readings 25 s apart can: an
    # orphan stays at zero, a load finishes and reports its model.
    loaded=$(curl -sf --max-time 8 "http://$HOST/api/ps" 2>/dev/null | grep -o '"name"' | wc -l)
    if [ "${loaded:-1}" -eq 0 ]; then
      sleep 25
      loaded=$(curl -sf --max-time 8 "http://$HOST/api/ps" 2>/dev/null | grep -o '"name"' | wc -l)
      if [ "${loaded:-1}" -ne 0 ]; then
        echo "[watchdog] $(date -Is) zero-models reading was a COLD LOAD, not an orphan -- not reaping" >&2
      fi
    fi
    if [ "${loaded:-1}" -eq 0 ]; then
      n=$("$POWERSHELL" -NoProfile -Command           "(Get-Process llama-server -ErrorAction SilentlyContinue | Measure-Object).Count" 2>/dev/null | tr -d ' 
')
      if [ "${n:-0}" -gt 0 ]; then
        echo "[watchdog] $(date -Is) daemon reports 0 models but ${n} llama-server alive -- reaping orphans" >&2
        "$POWERSHELL" -NoProfile -Command           "Get-Process llama-server -ErrorAction SilentlyContinue | Stop-Process -Force" >/dev/null 2>&1
      fi
    fi
  else
    fails=$((fails+1))
    # Two consecutive misses before acting: a single miss is normal while the
    # daemon is loading a 14B, and restarting then would kill a live cell.
    if [ "$fails" -ge 2 ]; then
      echo "[watchdog] $(date -Is) daemon unreachable ${fails}x -- restarting" >&2
      # Kill llama-server too. Ollama spawns one model-runner subprocess per
      # loaded model; stopping ollama.exe leaves them alive holding their VRAM.
      # Ten orphans accumulated across the KV sweep's restarts and held 12.4 GB
      # -- the card looked full while nothing was computing (SPEC 82).
      "$POWERSHELL" -NoProfile -ExecutionPolicy Bypass -Command \
        "Get-Process ollama,llama-server -ErrorAction SilentlyContinue | Stop-Process -Force; Start-Sleep -Seconds 2; \
         \$env:OLLAMA_HOST='0.0.0.0:11434'; \$env:OLLAMA_MODELS='D:\\DevCache\\ollama'; \
         \$env:OLLAMA_MAX_LOADED_MODELS='4'; \$env:OLLAMA_NUM_PARALLEL='2'; \
         \$env:OLLAMA_FLASH_ATTENTION='1'; \$env:OLLAMA_KV_CACHE_TYPE='q8_0'; \
         Start-Process -FilePath 'E:\\python_gpu\\local_ai_farm\\runtime\\ollama\\ollama.exe' \
         -ArgumentList 'serve' -WindowStyle Hidden" >/dev/null 2>&1
      sleep 20
      if curl -sf --max-time 8 "http://$HOST/api/version" >/dev/null 2>&1; then
        echo "[watchdog] $(date -Is) recovered" >&2
      else
        echo "[watchdog] $(date -Is) RESTART FAILED -- run is compromised" >&2
      fi
      fails=0
    fi
  fi
  sleep 30
done
