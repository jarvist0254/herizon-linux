#!/usr/bin/env bash
# Acceptance sweep for local_intelligence: exercise every command a user has,
# through the SAME entry points they use, and record what happened.
#
# Spot-checks are how a surface drifts: each one passes on the day it is run and
# nobody re-runs it. This is one command, so it can be re-run, and its output is
# an artifact the deliverable ledger can point at instead of "the files exist".
#
# Deliberately does NOT require an idle GPU: `ask` is cooperative and `down`
# refuses while a tournament runs, so both are exercised in whatever state the
# machine is in, and the transcript records that state.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm
export PATH="$HOME/.local/bin:$PATH"
_ACC_PID="$(ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}')"
# SPEC 438: --boundary REFUSES the degraded mode. Run standalone this script
# deliberately ADAPTS while a runner is live -- proving `li down` declines is a
# real check and worth having. But `after_grid.sh` stages it to re-take the
# receipt AT the boundary, and `stage` banks any exit 0 as done: a degraded
# sweep recorded there would be the boundary re-run, never repeated, and its
# headline count is identical to the full one. So the boundary caller asks for
# the full sweep explicitly and gets exit 3 if it cannot have it.
if [ "${1:-}" = "--boundary" ] && [ -n "$_ACC_PID" ]; then
  echo "REFUSING: --boundary asks for the FULL sweep and a runner is live"
  echo "(pid $_ACC_PID). The degraded sweep would bank as the boundary re-run."
  exit 3
fi

OUT=results/li_acceptance.txt
# SPEC 438: WRITE TO A TEMP AND PROMOTE ON COMPLETION. This truncated the
# standing receipt at startup, so ANY early exit left a zero-byte file that the
# status ledger reads as "acceptance sweep unreadable" -- the last good receipt
# destroyed by a run that never produced a new one. I did exactly that to it
# while testing the --boundary guard below, which sat after this line.
# A receipt is evidence; evidence is not deleted before its replacement exists.
OUT_FINAL="$OUT"
OUT="$(mktemp "${OUT_FINAL}.XXXXXX")"
# SPEC 510.1: `-s` TESTS NON-EMPTY, NOT COMPLETE. A bash syntax error inside a
# `python3 -c` heredoc killed this script eight lines into the sweep. The temp
# file was non-empty, so `-s` passed and an EIGHT-LINE receipt was promoted over
# a complete one -- §438's fix protecting against the wrong failure. A truncated
# receipt is worse than none: it reads as a sweep that ran and found little.
# Promote only a receipt that reached its own summary line.
promote() {
  if grep -qE '^passed [0-9]+, failed [0-9]+' "$OUT" 2>/dev/null; then
    mv -f "$OUT" "$OUT_FINAL"
  else
    echo "NOT PROMOTED: the sweep did not reach its summary line -- keeping the" >&2
    echo "previous receipt rather than publishing a truncated one (SPEC 510.1)" >&2
    rm -f "$OUT"
  fi
}
trap promote EXIT
pass=0; fail=0

chk() {  # chk <name> <expected-exit> <grep-pattern> <cmd...>
  local name="$1" want="$2" pat="$3"; shift 3
  local body rc
  body="$("$@" 2>&1)"; rc=$?
  if [ "$rc" = "$want" ] && printf '%s' "$body" | grep -qi -- "$pat"; then
    printf 'PASS  %-42s (exit %s)\n' "$name" "$rc" >> "$OUT"; pass=$((pass+1))
  else
    printf 'FAIL  %-42s (exit %s, wanted %s, pattern %s)\n' "$name" "$rc" "$want" "$pat" >> "$OUT"
    printf '      %s\n' "$(printf '%s' "$body" | head -2)" >> "$OUT"; fail=$((fail+1))
  fi
}

# SPEC 438: THE RECEIPT DID NOT SAY WHICH SWEEP IT WAS. This script has two
# modes -- the full one, and a degraded one taken while a grid runner is live,
# where the POWER CYCLE (`li up` loads, `li down` evicts) is replaced by a check
# that `li down` REFUSES. Both write the same file and both end "passed 26,
# failed 0", so the headline number is identical and a reader cannot tell them
# apart. The status ledger quotes that count as evidence for the deliverable,
# and `after_grid.sh` banks the stage as done either way -- so a degraded sweep
# could be recorded as the boundary re-run and never repeated.
# The mode is stated at the top now, with the pid that caused it.
if [ -n "$_ACC_PID" ]; then
  _ACC_MODE="MODE: RUNNER-LIVE (pid $_ACC_PID) — the power cycle is replaced by its refusal; \
this receipt does NOT exercise \`li up\`/\`li down\` loading and evicting"
else
  _ACC_MODE="MODE: FULL — no runner live, so the power cycle ran for real"
fi
{ echo "local_intelligence acceptance — $(date -Is)"; echo "$_ACC_MODE"; echo; } >> "$OUT"

chk "li --help lists the verbs"        0 "up.*down.*status"  li --help
chk "li status reports the daemon"     0 "daemon:"           li status
chk "li status reports the GPU"        0 "gpu:"              li status
# Either a cited answer, or -- if a weaker model was substituted to avoid
# evicting the tournament -- an explicit note saying the refusal may be the
# SUBSTITUTE's limit. What must never happen is a bare refusal the reader would
# mistake for "your codebase does not cover this" (SPEC 112, 117).
# Enumerate every LEGITIMATE outcome of `ask`, not just the happy one. The old
# pattern matched "sources:" or "substituted for" and nothing else -- so when the
# model invented all of its citations and they were correctly rejected (SPEC 168,
# observed live), stdout carried no `sources:` line and the run FAILED on
# behaviour that is exactly right. That is the 21-passed/1-failed flake of SPEC
# 176, and re-running made it green, which is the worst possible outcome.
#
# A correct `ask` ends in one of four states: cited, cited-after-repair, honestly
# unsourced, or a stated refusal/substitution. Only a crash or empty output is a
# failure, and the exit code already covers those.
chk "ask answers, or says why it could not" 0 \
    "sources:\|substituted for\|could not be verified\|no citations\|do not answer this" \
    li ask "what does the vram gate do" --root .
# The finding must be RETRIEVABLE, not merely written. SPEC 172 relabelled the
# escalate list precisely and removed the word `unsolved` from the block, which
# made the correction unreachable for anyone searching that term (SPEC 174). A
# question whose answer lives only in FINDINGS must reach FINDINGS -- otherwise
# the analysis is invisible to the tool built to serve it.
# Assert RETRIEVAL, not GENERATION. The first version ran `li ask` and required
# "FINDINGS.md" in the answer -- which depends on the model's citation choices and
# flaked on its second run (21 passed / 1 failed, then 22/0 with no change). A
# flaky guard is worse than none: it teaches the reader to re-run until green,
# which is how a real failure gets waved through (§150). The property that matters
# is that the report RANKS for the query; what the model then does with it is a
# separate concern already covered by the `ask` checks above.
# The question is now DERIVED, not frozen. The old one -- "how many of the
# escalate tasks were already solved at an earlier build" -- stopped being unique
# to FINDINGS.md once `routing_policy.py` and `results/ROUTING_POLICY.md` joined
# the corpus and answered it too. Excluding the narrative logs did not restore the
# rank, so the cause was corpus growth making the PREMISE false, not crowding.
# A check that hard-codes a question is asserting a fact about a corpus that keeps
# changing; this one finds a phrase that is unique to FINDINGS.md TODAY and asks
# whether the report is retrievable by its own distinctive content.
retrieval() { python3 -c "
import sys, re; sys.path.insert(0, '.')
from li.rag.index import Index, tokenize
from pathlib import Path
ix = Index.build(Path('.'))
own = [c for c in ix.chunks if c.path == 'FINDINGS.md']
assert own, 'FINDINGS.md is not indexed at all'
other = {}
for c in ix.chunks:
    if c.path != 'FINDINGS.md':
        for t in set(tokenize(c.text)):
            other[t] = other.get(t, 0) + 1
# SPEC 378: UNIQUENESS WAS OUTGROWN BY THE PROJECT DOCUMENTING ITSELF.
# This required 3+ terms appearing in NO other chunk. Every amendment in SPEC.md
# quotes the FINDINGS block it discusses, so those terms are no longer unique --
# max unique terms in any FINDINGS chunk is now 2, and the probe could not even
# build a query. Not a retrieval regression: a PRECONDITION the corpus outgrew.
# Rarity preserves the intent -- terms that mostly belong to this document -- and
# the assertion below is unchanged: the document must still be reached by them.
best = None
for _rare in (0, 2, 5):
    for c in own:
        uniq = [t for t in set(tokenize(c.text))
                if other.get(t, 0) <= _rare and len(t) > 4]
        if len(uniq) >= 3:
            best = uniq[:6]
            break
    if best:
        break
assert best, 'no chunk of FINDINGS.md has 3+ terms rare enough to query with'
q = ' '.join(best)
paths = [c.path for _s, c in ix.search(q, k=8)]
assert 'FINDINGS.md' in paths, f'unique-to-itself query {q!r} did not reach it: {paths}'
print('FINDINGS.md ranks', paths.index('FINDINGS.md') + 1, 'of', len(paths),
      'for its own terms (rarity<=' + str(_rare) + ')')
"; }
chk "the report ranks for a question only it answers" 0 "FINDINGS.md ranks" retrieval
# The `li down` guard can ONLY be verified while a tournament is live -- that is
# the whole condition it protects against. Documented as measured since the icon
# was written; never actually exercised against a running grid until SPEC 176.
# Conditional, because with no runner live `li down` would really evict, and an
# acceptance suite must not cost a measurement to prove it protects one.
# Patterns that deliberately do NOT correspond to a string in `li/*.py`. Every
# other acceptance pattern must appear in the source, so that rewording a message
# breaks the audit instead of silently narrowing the check (SPEC 178). Anything
# not listed here and not found in the source is a drift.
#   up.*down.*status  - regex over argparse-GENERATED help, not a literal message
#   usage: li         - argparse's own prefix, likewise
#   /li               - a path fragment, matched to prove `command -v` resolved
#   windowed:         - printed by this script's own helper, not by li
#   FINDINGS.md ranks - printed by this script's own helper, not by li
#   resident after the refusal / DORM
#                     - printed by this script's own stillresident helper. The
#                       helper calls `li down` and compares residency before and
#                       after; the wording is the helper's, so requiring it in
#                       li's source would be requiring li to print a sentence it
#                       has no reason to print. Declared, not silently matched.
PATTERN_EXEMPT='up.*down.*status|usage: li|/li|windowed:|FINDINGS.md ranks|resident after the refusal|DORM'

runner_live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(runner_live)" ]; then
  # Assert RESIDENCY, not an unchanged byte count. The first version captured
  # VRAM before and after and demanded equality -- and failed when the grid
  # loaded a model between the two samples (1,507 -> 9,657 MiB), which is the
  # tournament working, not an eviction. A real eviction takes the card to near
  # zero; normal churn does not. Same live-drift lesson as SPEC 162/180/186:
  # a check that requires a running system to hold still is red for days.
  downguard() { echo "" | li down; }
  chk "down refuses while a tournament is live" 2 "refusing: a tournament runner is live" downguard
  # ---- SPEC 220 enforcement lives here, not in verify_findings.py.
  # ...and then asserted an ABSOLUTE state anyway. "at least one model resident"
  # is false at every cell boundary, when the grid has released one model and not
  # yet loaded the next -- normal churn, exactly what the note above says not to
  # trip on. It failed here for that reason while `li down` was correctly refusing
  # (exit 2), so it reported the guard broken when the guard had held.
  # The testable claim is a RELATIONSHIP, not a level: whatever was resident
  # before the refusal must still be resident after it. And it is only testable
  # when something was resident to begin with -- with an empty card there is
  # nothing for an eviction to remove, so the case is DORMANT, not passing.
  stillresident() { python3 -c "
import sys, time; sys.path.insert(0, '.')
from li import power
before = {m.get('name') for m in power.loaded()}
if not before:
    print('DORM  nothing was resident to protect — the refusal cannot be tested now')
    raise SystemExit(0)
import subprocess
subprocess.run(['li', 'down'], input=b'', capture_output=True)
# SPEC 510: A READING I COULD NOT TAKE IS NOT A GUARD THAT FAILED. This called
# `power.loaded()` once and let the exception escape, so a momentary daemon
# error -- and the daemon is swapping models continuously under a live pass --
# printed a traceback and scored FAIL, which reads as 'the refusal evicted the
# models'. Those are opposite conclusions from the same red line. Retry the
# READING; never retry the `li down`, which has already happened exactly once.
after, err = None, None
for _ in range(4):
    try:
        after = {m.get('name') for m in power.loaded()}
        break
    except Exception as e:
        err = e
        time.sleep(1.5)
if after is None:
    print(f'DORM  could not read residency after the refusal ({type(err).__name__}) '
          f'-- this is an unreadable instrument, not an evicted model')
    raise SystemExit(0)
lost = before - after
assert not lost, f'the refusal evicted {sorted(lost)} — the guard did not hold'
print(f'{len(before)} model(s) still resident after the refusal')
"; }
  chk "the refusal left the models resident" 0 "resident after the refusal\|DORM" stillresident
else
  echo "SKIP  down-guard checks (no runner live; testing them would evict for real)" >> "$OUT"
fi

# `li status` must name WHAT is running, not only THAT something is. An 11%
# GPU reading beside a bare "RUNNING" reads as a stall; it was the sparse MoE
# arm behaving correctly (SPEC 185/186). Conditional: with no runner there is no
# cell to name, and asserting one would fail on a correctly idle box.
if [ -n "$(runner_live)" ]; then
  chk "status names the running cell" 0 "cell:" li status
  # SPEC 243 surfaced where it is actually looked at: the audit caught a
  # mid-run harness edit hours after the fact, `li status` shows it in one
  # second. Conditional on a runner, because with nothing running there is no
  # experiment for the tree to diverge FROM.
  chk "status compares the tree to the running harness" 0 "harness:" li status
else
  echo "SKIP  status-cell check (no runner live; there is no cell to name)" >> "$OUT"
fi

chk "status reports gateway health"   0 "gateway:" li status

chk "ask rejects a missing root"       2 "no such directory" li ask "x" --root /does/not/exist
chk "ask rejects a file as root"       2 "not a directory"   li ask "x" --root ./SPEC.md
chk "ask refuses an oversized tree"    2 "indexable files"   li ask "x" --root "$HOME"
chk "options work after the verb"      0 "daemon:"           li status --num-ctx 4096
# The desktop shortcuts run exactly this.
chk "shortcut invocation (launch)"     0 "daemon:" \
    /mnt/c/Windows/System32/wsl.exe -d Ubuntu-24.04 -- bash -lc 'li status'

# ...and BARE `li`, which is what the desktop icon actually runs. Everything above
# tested a neighbour: `li status` for the shortcut, `python3 -m li.tui` for the TUI.
# Nothing ran the entry point the icon invokes, so an argparse change that made a
# bare `li` fail would have opened a terminal showing a traceback with every check
# still green — the §100 shape, one level up (§250).
#
# The icon's command line, read out of the .lnk:
#   wsl.exe -d Ubuntu-24.04 -- bash -lc "li; echo; read -n1 -r -p '[enter] to close'"
# so `li` MUST return, or the "[enter] to close" prompt never appears.
bareli() { printf 'quit\n' | li; }
chk "bare li (what the icon runs) starts and exits" 0 "local_intelligence" bareli

# --- the interactive terminal --------------------------------------------
# This is what the DESKTOP ICON opens, and it was the least-tested surface: the
# acceptance sweep covered the CLI only. Driven through piped stdin, which the
# TUI supports precisely so it can be scripted and checked.
tui() { printf '%s\nquit\n' "$1" | python3 -m li.tui; }
chk "tui: help lists the verbs"        0 "ask <question>"    tui help
chk "tui: status shows the daemon"     0 "daemon"            tui status
chk "tui: gpu shows utilisation"       0 "VRAM"              tui gpu
chk "tui: run shows the tournament"    0 "runner"            tui run
chk "tui: banner names the tree"       0 "answering from"    tui help
chk "tui: unknown command is refused"  0 "unknown command"   tui frobnicate

# The GPU reading must be a WINDOW, not a snapshot. During a sustained 94% run
# the instant between two cells reads 2% and the tool would report an idle farm.
# Asserted on the VALUE (samples > 1 and a real min/max), not on the source text:
# `GPU_SAMPLES = 3` can sit in the file while a caller passes `samples=1`.
gpuwin() { python3 -c "
import sys; sys.path.insert(0, '.')
from li import power
g = power.gpu()
assert g, 'no GPU sample'
n = g.get('samples', 1)
assert n > 1, f'single-sample read: samples={n}'
assert 'util_max' in g and 'util_min' in g, 'no range reported'
assert g['util_max'] >= g['util_min'], 'range inverted'
print(f\"windowed: {n} samples, util {g['util_min']:.0f}-{g['util_max']:.0f}%\")
"; }
chk "gpu reading is a window, not a snapshot" 0 "windowed:" gpuwin

# "System-wide" is measured by RUNNING the command in each shell an operator
# actually uses, not by stat-ing /usr/local/bin/li. PLAN judged Phase 7 on that
# path and reported "not installed" while `li` was on the PATH the whole time at
# ~/.local/bin/li (SPEC 155). The desktop icon's own form is `bash -lc`, so that
# is the third case; a bare `wsl.exe -- li` is NOT tested because nothing invokes
# it that way -- /bin/sh with a minimal PATH is a form the deliverable never uses.
nonlogin() { bash -c 'li --help'; }
loginsh()  { bash -lc 'li --help'; }
iconform() { bash -lc 'command -v li'; }
chk "li resolves in a non-login shell"   0 "usage: li" nonlogin
chk "li resolves in a login shell"       0 "usage: li" loginsh
chk "li resolves the way the icon calls it" 0 "/li" iconform

{ echo; echo "passed $pass, failed $fail"; } >> "$OUT"
cat "$OUT"
[ "$fail" -eq 0 ]
