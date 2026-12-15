#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || ! "$1" =~ ^[A-Za-z0-9+/=]+$ ]]; then
    exit 64
fi

token_path="$(printf '%s' "$1" | base64 -d)"
token="$(tr -d '\r\n' < "$token_path")"
invalid_status="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 \
    -H 'Authorization: Bearer local-ai-farm-invalid-probe' \
    http://127.0.0.1:8077/health)"
real_body="$(curl -fs --max-time 3 \
    -H "Authorization: Bearer $token" \
    http://127.0.0.1:8077/health)"

[[ "$invalid_status" = '401' ]]
printf '%s' "$real_body" | grep -Eq '"ok"[[:space:]]*:[[:space:]]*true'
