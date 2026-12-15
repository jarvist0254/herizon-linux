#!/bin/bash
# Count the PROCESS, not every shell that mentions it.
#
# SPEC 514. `ps -eo args | grep -c gateway` returned 5 for a single gateway,
# because the grep matched the shell running the grep and its wrappers. §497.1
# already fixed exactly this inside the VRAM-gate supervisor and gave it a
# check -- and three iterations later I hand-rolled the same broken count again,
# because the lesson had a CHECK and no TOOL. §511 had the identical shape with
# nvidia-smi snapshots; the remedy that worked there was to build the tool.
#
#   scripts/procs.sh 'server\.gateway'      -> count
#   scripts/procs.sh 'server\.gateway' -l   -> pid + cmdline for each
#
# Matches against the ARGUMENT VECTOR of real processes and drops anything whose
# command line is a shell running a search -- the family of false positives that
# makes the naive count wrong.
set -u
PAT="${1:?usage: procs.sh <extended-regex> [-l]}"
MODE="${2:-}"
# awk parses `\.` inside a -v string as an escape and warns, then treats it as
# a bare dot -- correct behaviour, noisy output, and the noise would land in
# every caller's stderr. Normalise the escaped dot to a class so the pattern
# means what it says and awk has nothing to complain about.
PAT="${PAT//\\./[.]}"
rows="$(ps -eo pid=,args= | awk -v p="$PAT" '
  $0 ~ p                                   &&
  $0 !~ /(^|[ \/])(grep|awk|ps)( |$)/      &&
  $0 !~ /bash -c/                          &&
  $0 !~ /procs\.sh/                        { print }
')"
if [ "$MODE" = "-l" ]; then
  [ -n "$rows" ] && printf '%s\n' "$rows" || echo "(none)"
else
  [ -n "$rows" ] && printf '%s\n' "$rows" | wc -l || echo 0
fi
