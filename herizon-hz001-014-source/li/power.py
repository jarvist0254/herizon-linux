"""Power control for the local intelligence: bring the GPU up, put it back down.

"Fire up the GPU" and "power it off" are the two operations a person actually
wants around a local model, and neither is free:

  * UP costs a weight load -- several seconds and several GiB -- so doing it
    lazily on the first question makes the first question look broken.
  * DOWN matters more than it sounds. Ollama keeps a model resident for
    `keep_alive` after the last request (5 minutes by default), so a machine
    that "isn't doing anything" can still be holding 12 GiB. On a 16 GiB card
    shared with a tournament, that is the difference between the next job being
    admitted and being refused.

Unloading is `keep_alive: 0` on a zero-token request -- Ollama's documented
eviction path. There is no separate unload endpoint, and killing the daemon
would take the tournament's models with it.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time
import urllib.request

CMD = "/mnt/c/Windows/System32/cmd.exe"


def host() -> str:
    try:
        out = subprocess.run(["ip", "route", "show", "default"], capture_output=True,
                             text=True, stdin=subprocess.DEVNULL).stdout.split()
        return out[2] if len(out) > 2 else "127.0.0.1"
    except (OSError, IndexError):
        return "127.0.0.1"


def _api(path: str, body: dict | None = None, timeout: int = 300) -> dict:
    url = f"http://{host()}:11434{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


#: How many samples `gpu()` averages, and the gap between them. One sample is
#: not a utilisation measurement: during a live tournament run at a sustained
#: 94% the instant between two cells reads 2% and 899 MiB, because the model is
#: being swapped. Measured 2026-08-27 -- a single read taken at that moment was
#: reported as "GPU idle" and nearly sent me hunting a bug that did not exist.
#: The scored path never had this defect (`farm.telemetry.Trace` integrates a
#: time series), but the operator-facing status command did, and it is the one
#: an operator actually reads before deciding the farm is stuck.
#: 3 x 0.25s = ~0.7s per status read. Five samples caught the dip more reliably
#: but cost 1.75s, and `gpu_line()` runs on every `li` startup -- a guard that
#: makes the tool feel broken gets removed later by someone in a hurry. Three is
#: the point where the window still spans a model swap without being felt.
GPU_SAMPLES = 3
GPU_SAMPLE_GAP_S = 0.25


def _gpu_once() -> dict | None:
    out = subprocess.run(
        [CMD, "/c", "nvidia-smi --query-gpu=utilization.gpu,memory.used,"
                    "memory.total,power.draw,memory.free --format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=25,
        stdin=subprocess.DEVNULL).stdout.strip().replace("\r", "")
    line = next((l for l in out.splitlines() if l.strip()), "")
    parts = [x.strip() for x in line.split(",")]
    if len(parts) < 4:
        return None
    try:
        sample = {"util_pct": float(parts[0]), "used_mib": int(parts[1]),
                  "total_mib": int(parts[2]), "power_w": float(parts[3])}
        if len(parts) >= 5:
            sample["free_mib"] = int(parts[4])
        return sample
    except ValueError:      # "[N/A]" on cards without a power sensor
        return None


def gpu(samples: int = GPU_SAMPLES) -> dict:
    """Utilisation, VRAM and power over a short window.

    Returns {} rather than zeros when the query fails -- a zero here reads as
    "idle", which is the wrong conclusion. For the same reason it samples
    `samples` times rather than once and reports the MAX utilisation and VRAM
    alongside the mean: a busy GPU dips to near-zero between cells, so a lone
    low sample is evidence of nothing, while a lone HIGH sample does prove work
    is happening. `util_pct` stays the mean so existing callers keep their
    meaning; `util_max`/`util_min` are what tell you whether it is idle.

    `samples=1` is available for callers that need the old snapshot cost.
    """
    got = []
    for i in range(max(1, samples)):
        if i:
            time.sleep(GPU_SAMPLE_GAP_S)
        try:
            s = _gpu_once()
        except Exception:
            s = None
        if s:
            got.append(s)
    if not got:
        return {}
    u = [g["util_pct"] for g in got]
    return {"util_pct": round(sum(u) / len(u), 1),
            "util_max": max(u), "util_min": min(u),
            "used_mib": max(g["used_mib"] for g in got),
            "total_mib": got[-1]["total_mib"],
            "power_w": round(sum(g["power_w"] for g in got) / len(got), 2),
            "samples": len(got)}


# SPEC 427: the port comes from the gateway module, not a second copy.
try:
    from server.gateway import GATEWAY_PORT as _GATEWAY_PORT
except Exception:  # noqa: BLE001
    _GATEWAY_PORT = 8077


def gateway_authorization_header() -> dict[str, str]:
    """Read the local supervisor credential without exposing it in status output."""
    import os as _os

    candidates = []
    if _os.environ.get("LOCAL_AI_GATEWAY_TOKEN_PATH"):
        candidates.append(Path(_os.environ["LOCAL_AI_GATEWAY_TOKEN_PATH"]))
    candidates.append(
        Path("/mnt/c/Users") / Path.home().name / "AppData/Roaming/Local Intelligence/gateway.token"
    )
    for candidate in candidates:
        try:
            token = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if token:
            return {"Authorization": f"Bearer {token}"}
    return {}


def gateway(port: int = _GATEWAY_PORT, timeout: float = 3.0) -> dict:
    """Is the PyCharm gateway actually SERVING, not merely running?

    It is a background process that can die without anyone noticing until an IDE
    request fails, and `li status` -- the surface an operator checks first -- said
    nothing about it. Tested by ASKING it (SPEC 158's rule: a process being alive
    is not the property that matters; answering is), with a short timeout so a
    hung gateway cannot hang the status command.

    Returns {"up": bool, "models": int|None, "detail": str}.
    """
    import urllib.request as _u
    headers = gateway_authorization_header()

    def request(path: str):
        return _u.Request(f"http://127.0.0.1:{port}{path}", headers=headers)

    try:
        with _u.urlopen(request("/health"), timeout=timeout) as r:
            body = json.loads(r.read() or b"{}")
        # TWO COUNTS, TWO POPULATIONS (SPEC 353). `/health` reports
        # `recipes_available` = len(RECIPES) = 39; `/v1/models` -- the list the
        # IDE dropdown actually shows -- returns 51, the same arms under their
        # `arm:` spelling PLUS the curated aliases (`auto`, `fast`, `coder`, ...).
        # Reporting one as "recipes" left an operator unable to reconcile the
        # status line with what they see in PyCharm.
        _adv = None
        try:
            with _u.urlopen(request("/v1/models"), timeout=timeout) as r2:
                _adv = len((json.loads(r2.read() or b"{}") or {}).get("data") or [])
        except Exception:                                      # noqa: BLE001
            _adv = None            # the health probe already succeeded; this is extra
        return {"up": True, "models": body.get("recipes_available"),
                "advertised": _adv, "detail": f"port {port}"}
    except Exception as exc:                                   # noqa: BLE001
        return {"up": False, "models": None, "advertised": None,
                "detail": f"{type(exc).__name__} on port {port}"}


def current_cell() -> dict:
    """What the tournament is working on right now, parsed from its log.

    `li status` printed "gpu: 11%" beside "tournament RUNNING" and nothing else,
    so an 11% reading looked like a stalled run. It was arm 19-TDR, the sparse
    MoE, which is CPU- and PCIe-bound by construction and correctly sits near 10%
    (SPEC 185). Identifying WHAT is running is the fact that reconciles a low
    number with a healthy run, and it was available in a log the status command
    did not read.

    Returns {} when no grid log exists. Never raises: a status command that dies
    because a log is missing is worse than one that omits a line.
    """
    from pathlib import Path as _P
    root = _P(__file__).resolve().parents[1]
    best: dict = {}
    for rel in ("logs/full_grid.log", "logs/baselines_n3.log"):
        p_ = root / rel
        try:
            if not p_.exists():
                continue
            tail = [l for l in p_.read_text(errors="replace").splitlines() if l.strip()]
            if not tail:
                continue
            # Scan BACKWARDS for the most recent CELL line, do not take the last
            # line and hope. The runner interleaves notices -- the log's tail was
            # "      overflow at 16384 -> retrying at 32768" -- and parsing only
            # `tail[-1]` made the cell vanish from `li status` entirely, silently,
            # exactly when a retry was in progress. A parser that works on the
            # happy path and returns nothing otherwise is the shape this project
            # keeps convicting (§104.1, §141).
            line = next((l for l in reversed(tail) if _CELL_RE.search(l)), tail[-1])
            cand = {"log": rel, "line": line, "mtime": p_.stat().st_mtime}
            if not best or cand["mtime"] > best["mtime"]:
                best = cand
        except OSError:
            continue
    if not best:
        return {}
    # "[122/1189] 19-TDR|d-03-config-env-failure|r1|c16384|dirty (timeout 315s)"
    m = _CELL_RE.search(best["line"])
    if m:
        best.update({"done": int(m.group(1)), "total": int(m.group(2)),
                     "arm": m.group(3).strip(), "task": m.group(4).strip()})
    return best


#: Models that run mostly off the GPU. A low utilisation reading while one of
#: these is resident is the expected shape of the arm, not a stalled run.
OFFLOAD_MARKERS = ("a3b", "30b")

#: One pattern for both the backward scan and the parse -- two regexes for one
#: format is how a scanner finds a line its parser then rejects.
import subprocess as _sp
import time as _time
import re as _re
_CELL_RE = _re.compile(r"\[(\d+)/(\d+)\]\s+([^|]+)\|([^|]+)\|")


def runner_pids() -> list[str]:
    """Tournament runners, matched on the interpreter invocation -- never a bare
    `pgrep -f` substring, which matches the command doing the matching (SPEC 91).

    Lives here rather than in the CLI because it is a query about system state,
    which is this module's job, and because `loaded()` below needs it.
    """
    try:
        ps = _sp.run(["ps", "-o", "pid,cmd", "-e"], capture_output=True,
                     text=True, stdin=_sp.DEVNULL).stdout
    except OSError:
        return []
    out = []
    for line in ps.splitlines():
        is_runner = ("farm.bench.runner" in line
                     or "scripts/run_current_model_tournament.py" in line)
        if is_runner and "awk" not in line and "grep" not in line:
            out.append(line.split(None, 1)[0])
    return out


def loaded(settle_s: float = 3.0) -> list[dict]:
    """Resident models. An EMPTY reading is retried while a tournament is live.

    The grid releases one model before loading the next, so a single sample lands
    in that gap often enough to matter -- §234's benchmark reported "nothing
    resident" twice in a row while two models sat loaded seconds either side, and
    `_would_evict` reads this same primitive to decide whether answering would
    disturb the run. Fixing it at one call site left every other caller taking one
    reading; the window belongs in the primitive (§143, §202, §220, §234 are all
    this one mistake at four different sample sites).

    Costs nothing in the common case: a non-empty reading returns immediately.
    Empty is only ambiguous while something is cycling models, so on an idle box
    -- no runner -- empty is trusted at once and `li status` does not stall.
    Pass `settle_s=0` for a deliberate instant.
    """
    def _once() -> list[dict]:
        try:
            return _api("/api/ps", timeout=20).get("models", []) or []
        except Exception:
            return []

    live = _once()
    if live or settle_s <= 0 or not runner_pids():
        return live
    deadline = _time.monotonic() + settle_s
    while _time.monotonic() < deadline:
        _time.sleep(0.5)
        live = _once()
        if live:
            break
    return live


def daemon_up() -> bool:
    try:
        _api("/api/tags", timeout=8)
        return True
    except Exception:
        return False


def _is_requested_resident(requested: str, resident: str) -> bool:
    """Compare exact model identities, treating only an implicit latest tag alike."""
    def identity(name: str) -> str:
        return name.removesuffix(":latest")
    return identity(requested) == identity(resident)


def up(model: str, *, num_ctx: int = 8192, keep_alive: str = "30m", num_batch: int | None = None,
       telemetry: bool = True) -> dict:
    """Load and verify residency; optional operator before/after utilization.

    Lifecycle callers perform their own fresh memory admission. They may omit
    these slow reporting windows, but not native loading or residency checks.
    """
    options = {"num_ctx": num_ctx}
    if num_batch is not None:
        if type(num_batch) is not int or not 1 <= num_batch <= 2048:
            raise ValueError("num_batch must be an integer between 1 and 2048")
        options["num_batch"] = num_batch
    before = gpu() if telemetry else {}
    t0 = time.time()
    # Ollama's documented LOAD is a request carrying the model and no prompt.
    # The first version sent `prompt: ""` with `num_predict: 0` and Ollama
    # treated it as an eviction -- VRAM went DOWN 4,637 MiB and `/api/ps` came
    # back empty, i.e. the "power up" command powered the model off. Verified by
    # polling rather than assumed, because that failure reported success.
    _api("/api/generate", {"model": model, "keep_alive": keep_alive,
                           "options": options})
    resident: list[str] = []
    for _ in range(30):
        resident = [m["name"] for m in loaded()]
        if any(_is_requested_resident(model, name) for name in resident):
            break
        time.sleep(1.0)
    after = gpu() if telemetry else {}
    return {"model": model, "load_s": round(time.time() - t0, 1),
            "before": before, "after": after, "loaded": resident,
            "ok": any(_is_requested_resident(model, name) for name in resident)}


def down(models: tuple[str, ...] | None = None) -> dict:
    """Evict all resident models, or only explicitly managed names, and report reality.

    Reports what it actually freed rather than asserting success: the caller
    asked for the card back, and "I sent the request" is not the same claim.
    """
    before = gpu()
    resident_before = [m["name"] for m in loaded()]
    names = resident_before if models is None else [name for name in models if name in resident_before]
    for name in names:
        try:
            _api("/api/generate", {"model": name, "prompt": "", "stream": False,
                                   "keep_alive": 0,
                                   "options": {"num_predict": 0}}, timeout=120)
        except Exception:
            pass
    # Eviction is asynchronous; wait for the card to actually give the memory
    # back rather than reporting the request as the result.
    still = resident_before
    for _ in range(15):
        time.sleep(1.0)
        still = [m["name"] for m in loaded()]
        if not any(name in still for name in names):
            break
    after = gpu()
    freed = (before.get("used_mib", 0) - after.get("used_mib", 0)) if (before and after) else None
    return {"unloaded": [n for n in names if n not in still], "still_loaded": still,
            "still_requested": [n for n in names if n in still],
            "freed_mib": freed, "before": before, "after": after}


def status() -> dict:
    return {"daemon": daemon_up(), "gpu": gpu(),
            "models": [{"name": m.get("name"),
                        "vram_gib": round((m.get("size") or 0) / 2**30, 2)}
                       for m in loaded()]}
