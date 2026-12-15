#!/usr/bin/env bash
# Prove the Continue config's endpoint answers -- SPEC 427.
#
# WHY THIS IS GUARDED. It needs the gateway up, and the gateway loads a model
# onto the card. Doing that while a grid runner is live evicts a resident model
# mid-cell and corrupts the measurement it was in the middle of taking, so this
# refuses with exit 3 the way every other boundary step does (SPEC 408: exit 3
# means "not yet", and it stops the queue rather than failing it).
#
# WHAT IT PROVES, EXACTLY: that every model the generated config OFFERS resolves
# through the gateway over HTTP, and that one real chat completion comes back
# with content. It does NOT prove PyCharm's plugin read the file -- only the
# operator selecting the model in the IDE proves that, and this script says so
# rather than letting an installed file stand in for a working dropdown.
set -uo pipefail
cd "$(dirname "$0")/.."

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). Starting the gateway would"
  echo "evict a resident model mid-cell. Nothing was run."
  exit 3
fi

BASE=$(grep -m1 'apiBase:' integrations/continue/config.yaml | awk '{print $2}')
[ -n "$BASE" ] || { echo "no apiBase in the generated config"; exit 1; }
echo "base: $BASE"

if ! curl -s -m 5 "$BASE/models" -o /dev/null; then
  echo "REFUSING: nothing is listening at $BASE."
  echo "Start the gateway first:  python3 -m server.gateway"
  exit 3
fi

python3 - "$BASE" <<'PY'
import json, sys, urllib.request, pathlib, re
base = sys.argv[1]
cfg = pathlib.Path("integrations/continue/config.yaml").read_text()
offered = re.findall(r"^  - name: (\S+)", cfg, re.M)
served = json.load(urllib.request.urlopen(f"{base}/models", timeout=10))
ids = {m["id"] for m in served.get("data", served.get("models", []))}
missing = [m for m in offered if m not in ids]
out = {"base": base, "offered": offered, "missing_from_gateway": missing}

# One REAL completion, through the config's own base url and its first model --
# a listing agreeing with a listing proves only that two lists match.
req = urllib.request.Request(
    f"{base}/chat/completions",
    data=json.dumps({"model": offered[0],
                     "messages": [{"role": "user",
                                   "content": "Reply with the single word: ready"}],
                     "max_tokens": 16}).encode(),
    headers={"Content-Type": "application/json"})
try:
    r = json.load(urllib.request.urlopen(req, timeout=600))
    body = ((r.get("choices") or [{}])[0].get("message") or {}).get("content", "")
    usage = r.get("usage") or {}
    out["completion_model"] = offered[0]
    out["completion_chars"] = len(body)
    out["completion_tokens"] = usage.get("completion_tokens")
    # An empty body with zero completion tokens is a served ERROR, not an answer
    # (the shape SPEC's gateway checkpoint was rewritten to catch).
    out["ok"] = bool(body.strip()) and (usage.get("completion_tokens") or 0) > 0
except Exception as e:                                             # noqa: BLE001
    out["ok"] = False
    out["error"] = f"{type(e).__name__}: {e}"

out["proves"] = ("every offered model resolves through the gateway over HTTP, "
                 "and one real completion returned content")
out["does_not_prove"] = ("that PyCharm's Continue plugin read the installed "
                         "file -- only selecting the model in the IDE shows that")
pathlib.Path("results/pycharm_wiring.json").write_text(json.dumps(out, indent=2))
print(json.dumps({k: out[k] for k in ("ok", "missing_from_gateway",
                                      "completion_tokens")}, indent=2))
sys.exit(0 if out["ok"] and not missing else 1)
PY
