#!/usr/bin/env bash
# Finalize the matched Qwen comparison as soon as both 30-row arms are present.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INPUT="${QWEN27B_HEAD_TO_HEAD_INPUT:-$ROOT/results/absolute_model_postfinal_qwen27b_16k_head_to_head_wsl.jsonl}"
OUTPUT="${QWEN27B_HEAD_TO_HEAD_OUTPUT:-$ROOT/results/qwen27b_16k_head_to_head_selection.json}"
POLL_SECONDS="${QWEN27B_HEAD_TO_HEAD_POLL_SECONDS:-20}"

case "$POLL_SECONDS" in
  ''|*[!0-9]*)
    printf 'QWEN27B_HEAD_TO_HEAD_POLL_SECONDS must be a non-negative integer\n' >&2
    exit 2
    ;;
esac

while true; do
  rows=$(wc -l < "$INPUT")
  if [ "$rows" -ge 60 ]; then
    exec python3 "$ROOT/scripts/finalize_qwen27b_head_to_head.py" --input "$INPUT" --output "$OUTPUT"
  fi
  sleep "$POLL_SECONDS"
done
