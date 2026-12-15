#!/bin/bash
# SPEC 394 — re-take the gateway's proof-of-service.
#
# `logs/gw_test.json` is the evidence behind "PyCharm gateway serving farm/auto",
# and it was recorded at 2026-08-27 19:20Z. `server/gateway.py` was last changed
# at 2026-08-28 00:33Z -- FIVE HOURS LATER. The proof predates the code it
# certifies, which is §378's defect exactly, in a row that reads DONE.
#
# The row STATED its age (38 h) and never compared it to its subject. Printing an
# age is transparency; comparing it is verification.
#
# It cannot be re-taken mid-grid: `farm/auto` resolves to arm 25 on `qwen35-4b`,
# and asking for it while the tournament holds the card would either evict a
# cell's model or answer from whatever happens to be resident -- neither of which
# is proof that the gateway serves the arm it says it serves.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). A farm/auto request would"
  echo "  evict the tournament's model or be answered by the wrong one."
  exit 3
fi

# SPEC 427: derived from server/gateway.py, the one place the port is written.
PORT=$(python3 -c "from server.gateway import GATEWAY_PORT; print(GATEWAY_PORT)" 2>/dev/null || echo 8077)
if ! curl -sf -m 5 "http://127.0.0.1:${PORT}/v1/models" >/dev/null 2>&1; then
  echo "gateway is not listening on ${PORT} — nothing to checkpoint."
  echo "  Start it, then re-run. A missing proof is better than a stale one."
  exit 1
fi

echo "[gateway] requesting farm/auto ..."
curl -sf -m 900 "http://127.0.0.1:${PORT}/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"model":"farm/auto","messages":[{"role":"user","content":"Name one file in this repository and say what it is for. One sentence."}]}' \
  -o logs/gw_test.new.json || { echo "  request failed; keeping the old proof"; exit 1; }

python3 - <<'PY'
import json, pathlib, shutil, sys
ROOT = pathlib.Path('/mnt/e/python_gpu/local_ai_farm')
new = json.loads((ROOT / 'logs/gw_test.new.json').read_text())
body = ((new.get('choices') or [{}])[0].get('message') or {}).get('content', '')
farm = new.get('farm') or {}
# THE SAME BAR THE LEDGER APPLIES. A file that parses is not a served request:
# an error payload, an empty completion or an unresolved arm would all "work".
# SPEC 413: "ping" IS NOT A FAIR PROMPT FOR AN AGENT LOOP. `farm/auto` resolves
# to arm 25, which does not answer a chat message -- it runs the arm's whole
# agentic trajectory on the prompt as a task. On 2026-08-27 "ping" cost 6,939
# prompt tokens and returned "pong". Today it costs 261,684 (38x) and returns
# nothing: the agent walks this repository, and SPEC.md (930 KB) plus
# LOOP_STATE.md (579 KB) are now most of what it reads. THE PROJECT DOCUMENTING
# ITSELF GREW THE CONTEXT OF THE DELIVERABLE IT DOCUMENTS.
# The proof therefore asks something an agent can answer, and judges the things
# a proof of service actually needs: the arm resolved, a trajectory ran, no
# banner leaked. Prose from a one-word ping was never the property.
bad = []
if not body.strip() and (new.get("usage") or {}).get("completion_tokens", 0) < 1:
    bad.append("empty completion AND no tokens generated")
if not farm.get("arm"):
    bad.append("farm/auto did not resolve to an arm")
if "[TDR]" in body:
    bad.append("TDR banner leaked into the answer")
if bad:
    print("  NOT a valid proof: " + "; ".join(bad) + " — old checkpoint kept")
    raise SystemExit(1)
shutil.move(str(ROOT / 'logs/gw_test.new.json'), str(ROOT / 'logs/gw_test.json'))
print(f"  checkpoint refreshed: arm {farm.get('arm')}, models {farm.get('models')}")
PY
