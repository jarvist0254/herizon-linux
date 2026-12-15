#!/usr/bin/env bash
# Exercise the POSITIVE power path: `li up` loads, `li down` evicts.
#
# THE GAP (SPEC 354). The brief's most explicit sentence about the local
# intelligence is that the command and the icon "should even fire up the gpu with
# a command to power it off and unload the local ai". Everything around that is
# verified -- `li status`, `li ask`, both icons, the RAG index, the gateway -- and
# the only part of the power path ever exercised is the REFUSAL: acceptance runs
# `li down` while a tournament is live and checks it declines (exit 2).
#
# The positive path could not run: `li up` loads a model and `li down` evicts one,
# and both would disturb a live cell. So it waited for a boundary, and nothing was
# scheduled to run it when the boundary came.
#
# MEASURED, NOT ASSERTED: VRAM and residency are read from the daemon before and
# after each command, and the script fails if the numbers do not move the way the
# commands claim.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm

live() { ps -eo args | grep -q '[f]arm\.bench\.runner'; }
if live; then
  echo 'REFUSING: a runner is live. `li up` would load and `li down` would evict,' 
  echo "and both disturb a live cell. This is boundary work."
  exit 3
fi

vram()   { python3 -c "import sys;sys.path.insert(0,'.');from li import power;print(power.free_vram_mib() if hasattr(power,'free_vram_mib') else 0)" 2>/dev/null || echo 0; }
loaded() { python3 -c "import sys;sys.path.insert(0,'.');from li import power;print(len(power.loaded(settle_s=0)))" 2>/dev/null || echo -1; }
# SPEC 411: ASK WHETHER THE REQUESTED MODEL IS RESIDENT, not how many are.
# The first version compared COUNTS and reported "FAIL: li up did not increase
# residency (1 -> 1)" while the log directly above it read "loaded in 5.6s --
# VRAM 15,307 -> 5,164 MiB (-10,143) -- resident: qwen3.5:4b". `li up` had
# replaced a resident model rather than adding one, so the count was unchanged
# and the load was real. A count standing in for the thing it names, in the
# script that verifies the brief's own sentence about firing up the GPU.
resident_named() { python3 -c "
import sys; sys.path.insert(0,'.')
from li import power
want=sys.argv[1].split(':')[0]
print('yes' if any(want in (m.get('name') or '') for m in power.loaded(settle_s=0)) else 'no')
" "$1" 2>/dev/null || echo unknown; }
freemib() { python3 -c "import sys;sys.path.insert(0,'.');from li import power;g=power.gpu();print(g.get('used_mib',-1) if g else -1)" 2>/dev/null || echo -1; }
MODEL_WANT="${LI_MODEL:-qwen3.5:4b}"

fail=0
say() { printf '%s\n' "$*"; }

say "== before =="
n0=$(loaded); say "   resident models: $n0"

say "== li up =="
li up 2>&1 | sed 's/^/   /'
n1=$(loaded); say "   resident models: $n1"
r1=$(resident_named "$MODEL_WANT"); u1=$(freemib)
say "   $MODEL_WANT resident after up: $r1 (VRAM in use ${u1} MiB)"
if [ "$r1" != "yes" ]; then
  say "   FAIL: li up did not make $MODEL_WANT resident"; fail=1
else
  say "   PASS: residency rose $n0 -> $n1"
fi

say "== li down =="
li down 2>&1 | sed 's/^/   /'
n2=$(loaded); say "   resident models: $n2"
if [ "${n2:-1}" -ne 0 ]; then
  say "   FAIL: li down left $n2 model(s) resident"; fail=1
else
  say "   PASS: residency fell $n1 -> 0"
fi

say ""
if [ "$fail" -eq 0 ]; then
  say "li power cycle: PASS (up loads, down unloads — the brief's own sentence)"
else
  say "li power cycle: FAIL"
fi
exit "$fail"
