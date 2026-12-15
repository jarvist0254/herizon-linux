#!/usr/bin/env python3
"""Execute the cloud ESCALATION DENIAL path for real (SPEC §96).

Cloud escalation is a named deliverable and, across every result file on disk,
has **never run once**: zero `escalations`, zero `cloud_used`, zero
`cloud_unavailable`. Its one test asserts that a *source string* is present in
`escalation.py`, which proves the line was typed, not that the branch works.

The SUCCESS path needs a funded account. The DENIAL path does not, and it is
the half that matters for honesty: an outage must be recorded as a denial, never
silently folded into Cloud Avoidance Rate as though the arm had chosen to stay
local (the defect SPEC caught once already). Two denials are exercised here:

  1. no key at all      -> CloudClient.available is False, reason recorded
  2. a syntactically valid but WRONG key -> a real HTTP round trip that fails

Never prints or stores a key. The bogus value is a literal constant, and any
real key present in the environment is neither read nor reported beyond
"present/absent".
"""
from __future__ import annotations
import asyncio, json, os, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from farm import config, secrets                          # noqa: E402
from farm.client import CloudClient                       # noqa: E402

BOGUS = "sk-0000000000000000000000000000000000000000"

#: HTTP status -> failure class. Status codes, NOT prose.
#:
#: The first version of this classifier matched substrings of the exception
#: text and put a 401 in the "payment" bucket, because DeepSeek's auth message
#: ("your api key ... is invalid") does not contain the literal "invalid api
#: key" the auth branch looked for, while a later branch matched first. Measured
#: directly: a wrong key returns **401 Authentication Fails**, and this account's
#: real key returns **402 Insufficient Balance**. Those are different facts about
#: the world and a CAR report that confuses them is worthless -- "we could not
#: reach the cloud" and "we are not paying for the cloud" are not the same
#: sentence. Prose is a rendering; the status code is the measurement.
STATUS_CLASS = {401: "auth", 403: "auth", 402: "payment",
                429: "rate_limit", 500: "provider", 502: "provider",
                503: "provider", 504: "provider"}


def classify(exc: BaseException) -> str:
    """Failure class from the HTTP status where one is recoverable."""
    for attr in ("status", "code", "status_code"):
        v = getattr(exc, attr, None)
        if isinstance(v, int) and v in STATUS_CLASS:
            return STATUS_CLASS[v]
    t = f"{exc}"
    import re as _re
    m = _re.search(r"\b(4\d\d|5\d\d)\b", t)
    if m and int(m.group(1)) in STATUS_CLASS:
        return STATUS_CLASS[int(m.group(1))]
    tl = t.lower()
    if "timeout" in tl or "connect" in tl or "dns" in tl:
        return "network"
    return "unclassified"


async def probe() -> dict:
    out: dict = {"ladder": [e[3] for e in config.CLOUD_LADDER],
                 "keys_present": secrets.available()}

    # -- denial 1: NOT TESTABLE FROM HERE, and that is the finding ------
    # The obvious probe -- pop the env var and construct a CloudClient -- does
    # NOT test what it appears to. `secrets.get()` falls back to the WINDOWS
    # environment for allowlisted names, which `os.environ.pop` cannot touch, so
    # the "no key" branch quietly runs WITH the real key and reports
    # `available: True`. A negative test that cannot produce its negative is
    # worse than no test: it reports the guard working when it never ran.
    out["no_key"] = {
        "tested": False,
        "why": ("os.environ.pop cannot unset a Windows-side variable; "
                "secrets.get() resolves it anyway. Testing this branch requires "
                "a child process with the allowlist disabled."),
    }
    saved = {}

    # -- denial 2: the REAL key, to classify the account's actual state -
    # This is the measurement that matters. I have reported "cloud escalation is
    # blocked on a funded DeepSeek account" for several iterations WITHOUT ever
    # checking -- and the key turns out to be present all along (resolved from
    # the Windows environment). Whether the account is funded is a fact about
    # the world, and it is cheap to ask: a request that fails costs nothing.
    env_var, base_url, model, label = config.CLOUD_LADDER[0]
    for probe_key, tag in ((None, "real_key"), (BOGUS, "bogus_key")):
        if probe_key is not None:
            os.environ[env_var] = probe_key
        else:
            os.environ.pop(env_var, None)
        out[tag] = await _one(env_var, label, model)
        os.environ.pop(env_var, None)
    return out


async def _one(env_var: str, label: str, model: str) -> dict:
    try:
        c = CloudClient()
        rec: dict = {"available": c.available, "label": label, "model": model}
        if not c.available:
            rec["reason"] = c.reason
            return rec
        if c.available:
            try:
                msg, st = await c.chat(
                    [{"role": "user", "content": "reply with exactly: pong"}])
                rec["outcome"] = "UNEXPECTED_SUCCESS"
                rec["content"] = str(msg.get("content"))[:80]
            except Exception as e:
                rec["outcome"] = "denied"
                rec["exception"] = type(e).__name__
                rec["failure_class"] = classify(e)
        return rec
    except Exception as e:
        return {"available": False, "error": type(e).__name__}


def main() -> int:
    res = asyncio.run(probe())
    p = ROOT / "results/cloud_denial_probe.json"
    p.write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2)[:1400])
    print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
