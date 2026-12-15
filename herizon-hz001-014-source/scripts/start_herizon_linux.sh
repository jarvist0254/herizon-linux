#!/usr/bin/env bash
# Herizon Linux operator environment on Ubuntu WSL.
# This is not a bootable ISO. It runs Local Intelligence / JARVIS against the
# existing local gateway on 127.0.0.1:8077.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"
VENV="/mnt/e/python_gpu/local_ai_farm/.venv-ui/bin/python"
TOKEN="/mnt/c/Users/user/AppData/Roaming/Local Intelligence/gateway.token"

if [[ ! -x "$VENV" ]]; then
  echo "Herizon Linux: UI venv python is missing: $VENV" >&2
  exit 2
fi
if [[ ! -d "$ROOT" ]]; then
  echo "Herizon Linux: isolated Local Intelligence tree is missing: $ROOT" >&2
  exit 2
fi

export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
export HERIZON_LINUX=1
if [[ -f "$TOKEN" ]]; then
  export LOCAL_AI_GATEWAY_TOKEN_PATH="$TOKEN"
fi

if [[ "${1:-}" == "--check" ]]; then
  export HERIZON_SOURCE_ROOT="$ROOT"
  exec "$VENV" - <<'PY'
import importlib
import json
import os
from pathlib import Path
import sys

root = Path(os.environ["HERIZON_SOURCE_ROOT"]).resolve()
sys.path.insert(0, str(root))
modules = sorted(
    name
    for name in ("li.cli", "li.task_coordinator", "li.capabilities.broker")
    if importlib.import_module(name)
)
print(
    json.dumps(
        {
            "status": "PASS",
            "source_root": str(root),
            "python": ".".join(str(part) for part in sys.version_info[:3]),
            "modules": modules,
        },
        sort_keys=True,
    )
)
PY
fi

cd "$ROOT"
printf '\n'
printf '  Herizon Linux  ·  Ubuntu 24.04 WSL operator environment\n'
printf '  JARVIS / Local Intelligence  ·  not a Marvel product  ·  no ISO\n'
printf '  Gateway: 127.0.0.1:8077  ·  type help  ·  Esc cancels generation\n'
printf '\n'

exec "$VENV" -m li.cli shell --cold --root "$ROOT"
