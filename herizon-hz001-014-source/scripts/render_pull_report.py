#!/usr/bin/env python3
"""Write a COMPLETE pull report: every slate model ok, or excluded in writing.

PLAN Phase 1's bar is *"`results/pull_report.json` shows every slate model `ok`
or carries an explicit, written exclusion reason. **Silent absence is a
blocker**"* (SPEC §9.5). The file held **2 of 16** models — the other fourteen
were silently absent, which is the condition the plan names as the blocker.

Presence is checked against the daemon rather than remembered, and every model
that is not there gets a reason recorded here, not left to inference.
"""
from __future__ import annotations
import json, pathlib, subprocess, sys, urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from farm import config                                     # noqa: E402
from farm.bench.runner import ARMS                          # noqa: E402
from farm import toolproto                                  # noqa: E402

#: Written exclusions. A model may be absent only if the reason is here.
EXCLUSIONS = {
    "gemma-2b": "candidate router never pulled; no arm references it, and "
                "`router-0.6b`/`router-1.7b` fill that slot in every arm that "
                "has one. Excluded rather than measured.",
    "smol-1.7b": "candidate small model never pulled; no arm references it. "
                 "Excluded rather than measured.",
}


def main() -> int:
    out = subprocess.run(["ip", "route", "show", "default"], capture_output=True,
                         text=True, stdin=subprocess.DEVNULL).stdout.split()
    host = out[2] if len(out) > 2 else "127.0.0.1"
    try:
        with urllib.request.urlopen(f"http://{host}:11434/api/tags", timeout=25) as r:
            tags = {m["name"] for m in json.loads(r.read()).get("models", [])}
    except Exception as e:
        print(f"  daemon unreachable ({type(e).__name__}) — not overwriting", file=sys.stderr)
        return 1

    used = {m for a in ARMS.values() for m in (a.models or ())}
    report, unexplained = {}, []
    for key, spec in sorted(config.MODELS.items()):
        if spec.tag in tags:
            # SPEC 356: "ok" MEANT "THE TAG IS ON THE DAEMON" AND NOTHING MORE.
            # `iquest-7b` downloaded perfectly and produces nothing -- broken
            # chat template in the GGUF conversion, content='' every call -- so
            # `toolproto` marks it broken and the runner blocks all 30 of its
            # cells. This file said `"status": "ok", "referenced_by_an_arm":
            # true` with no mention of that, and PLAN Phase 1 read DONE off it.
            # ACQUIRED IS NOT USABLE. Carry the runtime verdict beside presence.
            report[key] = {"status": "ok", "tag": spec.tag,
                           "runtime": ("usable" if toolproto.is_usable(key)
                                       else "BROKEN_ARTIFACT"),
                           "protocol": toolproto.protocol_for(key),
                           "referenced_by_an_arm": key in used}
            if not toolproto.is_usable(key):
                report[key]["reason"] = (
                    "present on the daemon and unusable: "
                    f"protocol_for() = '{toolproto.protocol_for(key)}'. Pulling "
                    "it succeeded; running it does not. Its arm's cells are "
                    "blocked, not scored (§355).")
        elif key in EXCLUSIONS:
            report[key] = {"status": "excluded", "tag": spec.tag,
                           "reason": EXCLUSIONS[key],
                           "referenced_by_an_arm": key in used}
        else:
            # Silent absence is the blocker. Record it AS a blocker rather than
            # omitting the row, which is how it became invisible the first time.
            report[key] = {"status": "MISSING_NO_REASON", "tag": spec.tag,
                           "referenced_by_an_arm": key in used}
            unexplained.append(key)

    _broken = sorted(k for k, v in report.items()
                     if v.get("runtime") == "BROKEN_ARTIFACT")
    payload = {"slate": len(config.MODELS),
               "ok": sum(1 for v in report.values() if v["status"] == "ok"),
               # The number Phase 1 actually needs: present AND able to answer.
               "usable": sum(1 for v in report.values()
                             if v["status"] == "ok"
                             and v.get("runtime") == "usable"),
               "broken_artifact": _broken,
               "excluded": sum(1 for v in report.values() if v["status"] == "excluded"),
               "missing_without_reason": unexplained,
               "models": report}
    (ROOT / "results/pull_report.json").write_text(json.dumps(payload, indent=2))
    print(f"  pull_report: {payload['ok']} ok ({payload['usable']} usable, "
          f"{len(_broken)} broken artifact), {payload['excluded']} excluded, "
          f"{len(unexplained)} unexplained of {payload['slate']}")
    return 1 if unexplained else 0


if __name__ == "__main__":
    raise SystemExit(main())
