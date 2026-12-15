#!/usr/bin/env bash
# Guard for the 2x2 precision cross — SPEC 442.
# It RESTARTS THE DAEMON twice (OLLAMA_KV_CACHE_TYPE is per-daemon), which kills
# whatever model a live grid cell is using. Exit 3 while a runner is live.
set -uo pipefail
cd "$(dirname "$0")/.."
live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). This restarts the daemon twice."
  exit 3
fi
exec python3 scripts/precision_cross.py
