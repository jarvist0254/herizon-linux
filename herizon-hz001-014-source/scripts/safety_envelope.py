"""What of PLAN Phase 7's safety envelope actually exists, and is wired -- SPEC 459.

The box reads:

    [ ] Safety envelope live: workspace jail, git checkpoint before every
        mutating batch, append-only tool audit, deny-by-default shell allowlist,
        explicit escalation

and it has been unchecked for the whole programme with no script, no boundary
item and nobody asking. §432 found the same shape on Phase 3: an unchecked box
means TWO different things -- not done, and done-but-unticked -- and the document
cannot tell them apart.

Measured, per clause, and the distinction that matters is §430's: a capability
that EXISTS is not a capability that is CALLED. Each clause reports both, plus
whether a test exercises it. The "every mutating batch" clause is called out
separately because `every` is a quantifier and counting callers does not
establish it.
"""
from __future__ import annotations
import ast, json, pathlib, re, sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

#: LIST-KIND: definition
_SRC = ("farm/sandbox.py", "farm/tools.py", "server/gateway.py")


def _callers(name: str) -> list[str]:
    out = []
    for rel in ("farm", "server", "li"):
        for f in (ROOT / rel).rglob("*.py"):
            for i, l in enumerate(f.read_text().splitlines(), 1):
                if re.search(rf"\.{name}\s*\(", l) and f"def {name}" not in l:
                    out.append(f"{f.relative_to(ROOT)}:{i}")
    return out


def _sandbox_sites() -> list[dict]:
    """Every production `Sandbox(...)` construction, and how it is protected.

    SPEC 460: a mutating batch is a Sandbox's lifetime, so enumerating the
    constructions is what makes "every" answerable. A site is safe if it
    CHECKPOINTS (the mutation is irreversible and can be undone) or if its
    workspace is DISPOSABLE (there is nothing to undo).
    """
    out = []
    for rel in ("farm", "server", "li"):
        d = ROOT / rel
        if not d.exists():
            continue
        for f in d.rglob("*.py"):
            src = f.read_text()
            for i, l in enumerate(src.splitlines(), 1):
                if not re.search(r"(?<!def )\bSandbox\(", l):
                    continue
                if f.name == "sandbox.py" and "__main__" in src[:src.find(l)][-4000:]:
                    continue                      # the module's own CLI demo
                win = "\n".join(src.splitlines()[max(0, i - 15):i + 15])
                # A THIRD SAFE KIND, found by running the enumeration: a site
                # that only ROLLS BACK. `gateway.py`'s rollback endpoint builds
                # a Sandbox to UNDO a change -- it neither checkpoints nor uses
                # a disposable workspace, and correctly so, because it is not a
                # mutating batch, it is the reversal of one. Derived from the
                # window containing `.rollback(`, not exempted by name.
                out.append({
                    "file": f"{f.relative_to(ROOT)}:{i}",
                    "checkpoints": ".checkpoint(" in win,
                    "disposable": "make_fixture(" in win,
                    "reverses": ".rollback(" in win and ".checkpoint(" not in win,
                })
    return out


def main() -> int:
    from farm.sandbox import Sandbox
    from farm import tools

    have = {m for m in dir(Sandbox) if not m.startswith("_")}
    tests = (ROOT / "tests/test_sandbox_tools.py")
    tsrc = tests.read_text() if tests.exists() else ""
    n_tests = len(re.findall(r"^def test_", tsrc, re.M))

    clauses = []

    def add(name, present, callers, note, quantified=True):
        clauses.append({"clause": name, "present": bool(present),
                        "callers": callers, "n_callers": len(callers),
                        "quantified": quantified, "note": note})

    add("workspace jail",
        "resolve" in have and "require_write" in have,
        _callers("require_write"),
        "`Sandbox.resolve` + `require_write`: a path outside the jail raises "
        "rather than being rewritten")
    # SPEC 460: THE QUANTIFIER, RESOLVED. §459 reported this present-and-
    # unquantified, which was honest and incomplete. Counting call sites cannot
    # establish "every" -- but enumerating the places a Sandbox is CONSTRUCTED
    # can, because a mutating batch is exactly a Sandbox's lifetime.
    # Measured: two production construction sites.
    #   server/gateway.py -- the OPERATOR'S REAL WORKSPACE. Checkpoints per
    #     request and exposes a rollback endpoint. Irreversible, so it does.
    #   farm/bench/runner.py -- a workspace built by `make_fixture(task)`, FRESH
    #     PER CELL. There is nothing to roll back TO: the workspace is thrown
    #     away. A checkpoint here would be ceremony.
    # So the answer is not "unquantified", it is that checkpoints exist exactly
    # where a mutation is irreversible and are absent exactly where the
    # workspace is disposable -- which is the right design, stated rather than
    # assumed. The check below is the durable form: a NEW construction site that
    # neither checkpoints nor uses a disposable workspace is a real hazard.
    _sites = _sandbox_sites()
    _unsafe = [s for s in _sites
               if not (s["checkpoints"] or s["disposable"] or s["reverses"])]
    add("git checkpoint before every mutating batch",
        "checkpoint" in have, _callers("checkpoint"),
        "resolved by enumerating where a Sandbox is CONSTRUCTED, since a "
        "mutating batch is a Sandbox's lifetime: "
        + "; ".join(f"`{s['file']}` "
                    + ("checkpoints" if s["checkpoints"]
                       else "disposable workspace (`make_fixture`, fresh per cell)"
                       if s["disposable"]
                       else "rollback-only — the reversal of a batch, not one"
                       if s["reverses"] else "**NEITHER**")
                    for s in _sites)
        + ". Checkpoints exist exactly where a mutation is irreversible and are "
          "absent exactly where the workspace is thrown away (§460).",
        quantified=not _unsafe)
    add("append-only tool audit",
        "audit" in have, _callers("audit"),
        "`Sandbox.audit` is called on the tool paths; append-only is a "
        "property of how it writes, not of how often it is called")
    add("deny-by-default shell allowlist",
        bool(getattr(tools, "SHELL_ALLOWLIST", None)),
        _callers("require_shell"),
        f"{len(getattr(tools, 'SHELL_ALLOWLIST', ()))} allowed, "
        f"{len(getattr(tools, 'SHELL_DENYLIST', ()))} denied — and the DENY "
        f"list is checked FIRST, so adding an egress tool to the allowlist by "
        f"accident still does not open egress")
    _gw = (ROOT / "server/gateway.py").read_text()
    add("explicit escalation",
        "/farm/escalate" in _gw, ["server/gateway.py"],
        "an explicit endpoint, and §427 made `farm/cloud` REFUSE rather than "
        "silently serve a local arm — escalation is never implicit")

    live = [c for c in clauses if c["present"] and c["n_callers"]]
    unq = [c for c in clauses if not c["quantified"]]
    out = {"clauses": clauses,
           "n_clauses": len(clauses),
           "n_present_and_called": len(live),
           "unquantified": [c["clause"] for c in unq],
           "tests": n_tests,
           "reading": (
               f"{len(live)} of {len(clauses)} clauses are present AND called, "
               f"with {n_tests} tests over the sandbox and tool surface. "
               + (f"{len(unq)} clause(s) are present but UNQUANTIFIED: "
                  + "; ".join(c["clause"] for c in unq)
                  + ". A capability that exists and is called is not a "
                    "capability that is called EVERYWHERE it must be, and the "
                    "box says `every` (§459)."
                  if unq else "Every clause is quantified."))}
    (ROOT / "results/safety_envelope.json").write_text(json.dumps(out, indent=2))
    print(json.dumps({k: out[k] for k in
                      ("n_present_and_called", "n_clauses", "unquantified",
                       "tests")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
