#!/bin/bash
# SPEC 361 — re-measure the tool-protocol table against the live daemon.
#
# `farm/toolproto.py` opens with: "Measured, not assumed. Each entry is a probe
# result against this daemon." That was true the day it was written. NOTHING HAS
# RE-RUN THOSE PROBES SINCE, and the table decides two things that go straight
# into every score:
#
#   1. WHETHER A MODEL RUNS AT ALL. `iquest-7b: "broken"` blocks all 30 of its
#      cells (§355). If a model or daemon update fixed it, the harness would
#      keep excluding it and nobody would find out.
#   2. HOW EVERY OTHER MODEL IS DRIVEN. The file says `prompted` and `xlam` are
#      "strictly weaker: no grammar constrains the output, so malformed calls are
#      likelier". A model driven by a stale classification is scored under a
#      handicap it may no longer have -- and that is a HARNESS DEFECT REPORTED AS
#      A MODEL RESULT, the failure family §20 recorded and this very file cites.
#
# It does NOT edit farm/toolproto.py. That is a harness file: changing it mints a
# build (§154/§243) and must ride the boundary batch. This measures and reports;
# adopting a reclassification is a written decision with this receipt attached.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). This loads every pulled model"
  echo "  in turn and would evict a cell's model mid-run."
  echo "  It runs at the boundary — after_grid.sh has it as a stage."
  exit 3
fi

exec python3 - <<'PY'
import asyncio, json, pathlib, sys
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
from farm import config, toolproto
from farm.client import LocalClient
import urllib.request

OUT = pathlib.Path('/mnt/e/python_gpu/local_ai_farm/results/protocol_reprobe.json')
HOST = None
try:
    import subprocess
    _r = subprocess.run(["ip", "route", "show", "default"], capture_output=True,
                        text=True, stdin=subprocess.DEVNULL).stdout.split()
    HOST = _r[2] if len(_r) > 2 else "127.0.0.1"
# SPEC 407: `config.OLLAMA_HOST` is "ip:PORT" and `LocalClient` builds
# f"http://{host}" from it. Passing a bare IP produced http://<ip> -- port 80 --
# and EVERY call failed with ConnectError. The probe then classified transport
# failure as `broken` and wrote a receipt saying THIRTEEN models disagree with
# their declared protocol, including models the tournament was running fine.
# A probe whose negative result is indistinguishable from its own breakage.
except Exception:
    HOST = "127.0.0.1"

with urllib.request.urlopen(f"http://{HOST}:11434/api/tags", timeout=25) as r:
    PULLED = {m["name"] for m in json.loads(r.read()).get("models", [])}

TOOLS = [{"type": "function", "function": {
    "name": "read_file",
    "description": "Read a file from the workspace.",
    "parameters": {"type": "object",
                   "properties": {"path": {"type": "string"}},
                   "required": ["path"]}}}]
ASK = [{"role": "user", "content": "Read the file config.py using the read_file tool."}]
ARITH = [{"role": "user", "content": "What is 2+2? Answer with just the number."}]


async def probe(key: str) -> dict:
    """One model, two questions: can it be driven with tools, and does it speak?"""
    out = {"declared": toolproto.protocol_for(key)}
    # (a) THE TOOLS FIELD. An HTTP error here is the runtime refusing the field,
    # which is what `prompted` and `xlam` exist to work around.
    try:
        c = LocalClient(key, num_ctx=4096, keep_alive="30s", host=f"{HOST}:11434")
        msg, _ = await c.chat(ASK, tools=TOOLS)
        calls, _why = toolproto.extract_calls(key, msg)
        out["tools_field"] = "accepted"
        out["native_tool_calls"] = len(msg.get("tool_calls") or [])
        out["extracted_calls"] = len(calls)
        out["content_empty_with_tools"] = not (msg.get("content") or "").strip()
    except Exception as exc:                                   # noqa: BLE001
        out["tools_field"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        out["native_tool_calls"] = out["extracted_calls"] = 0
        out["content_empty_with_tools"] = None
        # §407: a transport error says nothing about the model.
        if "Connect" in type(exc).__name__ or "Connect" in str(exc):
            out["transport_failed"] = True
    # (b) CAN IT ANSWER AT ALL, tools aside. This is the probe that classified
    # iquest-7b `broken`: content='' every time, done_reason=length, the whole
    # budget spent in a thinking channel on a question nobody asked.
    try:
        c2 = LocalClient(key, num_ctx=4096, keep_alive="30s", host=f"{HOST}:11434")
        msg2, _ = await c2.chat(ARITH)
        txt = (msg2.get("content") or "").strip()
        out["plain_answer"] = txt[:60]
        out["produces_content"] = bool(txt)
    except Exception as exc:                                   # noqa: BLE001
        out["plain_answer"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        out["produces_content"] = False
        if "Connect" in type(exc).__name__ or "Connect" in str(exc):
            out["transport_failed"] = True
    # MEASURED CLASSIFICATION -- the same rules the file's docstring states.
    # §407: UNREACHABLE is not BROKEN. The first version had no such state, so
    # a daemon it could not talk to read as fourteen defective models.
    if out.get("transport_failed"):
        out["measured"] = "UNREACHABLE"
    elif not out["produces_content"]:
        out["measured"] = "broken"
    elif out["tools_field"] != "accepted":
        out["measured"] = "prompted-or-xlam"      # runtime refuses the field
    elif out["native_tool_calls"] > 0:
        out["measured"] = "native"
    elif out["extracted_calls"] > 0:
        out["measured"] = "coerced"
    else:
        # SPEC 412: ABSENCE AT n=1 IS NOT EVIDENCE. The declared table was built
        # from a SIX-question battery ("0/6 native, 6/6 coerced"); this probe asks
        # ONE. Seeing a tool call proves the capability -- one observation is
        # enough for that. NOT seeing one proves nothing: the model may simply
        # have answered in prose this time. `coder-3b` came back `no-calls` here
        # against a `coerced` decision made at n=6, and reporting that as a
        # disagreement would retire a six-sample finding on one sample.
        out["measured"] = "INCONCLUSIVE-no-calls-at-n1"
    return out


async def main() -> int:
    rows = {}
    for key, spec in sorted(config.MODELS.items()):
        if spec.tag not in PULLED:
            continue
        print(f"  probing {key} ({spec.tag}) ...", flush=True)
        rows[key] = await probe(key)
        r = rows[key]
        print(f"    declared={r['declared']:<9} measured={r['measured']:<18} "
              f"tools={r['tools_field'][:28]} answer={str(r['plain_answer'])[:24]!r}")
    # DISAGREEMENTS ARE THE PRODUCT. A table that still matches is a re-verified
    # table, which is worth exactly as much as the check that produced it.
    disagree = []
    for k, r in rows.items():
        d, m = r["declared"], r["measured"]
        ok = (d == m
              or m.startswith("INCONCLUSIVE")      # §412: absence at n=1
              or (d in ("prompted", "xlam") and m == "prompted-or-xlam")
              or (d == "coerced" and m in ("coerced", "native"))
              or (d == "native" and m == "native"))
        if not ok:
            disagree.append((k, d, m))
    _unreach = [k for k, r in rows.items() if r.get("measured") == "UNREACHABLE"]
    if len(_unreach) > len(rows) // 2:
        print(f"\nREFUSING TO WRITE: {len(_unreach)} of {len(rows)} probes could not "
              f"reach the daemon. That is a transport problem, not a finding about "
              f"any model. Fix the connection and re-run.")
        return 1
    payload = {"host": HOST, "probed": len(rows), "unreachable": _unreach,
               "disagreements": [{"model": k, "declared": d, "measured": m}
                                 for k, d, m in disagree],
               "models": rows}
    OUT.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"\nwrote {OUT}")
    print(f"{len(rows)} model(s) probed, {len(disagree)} disagreement(s)")
    for k, d, m in disagree:
        print(f"  {k}: declared '{d}', measured '{m}'")
    # BOUNDARY ITEM 16'S ANSWER, whichever way it comes out.
    iq = rows.get("iquest-7b")
    if iq is None:
        print("\nitem 16: iquest-7b is not pulled — nothing to re-probe.")
    elif iq["measured"] == "broken":
        print("\nitem 16: the block REPRODUCES on a fresh probe. Retire the control "
              "in writing, or re-pull at a different quant — the artifact, not the "
              "model, is what failed.")
    else:
        print("\nitem 16: iquest-7b ANSWERS on a fresh probe. The `broken` entry is "
              "stale: 30 cells are being blocked by a classification that no longer "
              "holds. Reclassify at the boundary and run the control.")
    return 0

raise SystemExit(asyncio.run(main()))
PY
