#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || ! "$1" =~ ^[A-Za-z0-9+/=]+$ ]]; then
    echo "usage: start_gateway_wsl.sh TOKEN_PATH_BASE64" >&2
    exit 64
fi

token_path="$(printf '%s' "$1" | base64 -d)"
if [[ -z "$token_path" || ! -f "$token_path" ]]; then
    echo "gateway token path is unavailable" >&2
    exit 66
fi

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
interpreter="$repo_root/.venv-ui/bin/python"
if [[ ! -x "$interpreter" ]]; then
    echo "Local Intelligence application environment is missing: .venv-ui/bin/python" >&2
    exit 69
fi
cd -- "$repo_root"
export LOCAL_AI_FARM_GATEWAY_TOKEN_PATH="$token_path"
exec "$interpreter" server/gateway.py --host 127.0.0.1
