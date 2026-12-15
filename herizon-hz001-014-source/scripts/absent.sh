#!/bin/bash
# Check an ABSENCE claim before writing it down.
#
# SPEC 523. Three times this session I wrote that something did not exist, from
# a search of one place:
#   §512  "a field read and never written"  -- `charge_timeouts()` writes it, in memory
#   §515  routed_by "already done"          -- the string was in the router, the field
#                                              was absent from the response
#   §521  "nothing on disk defines it"      -- routing_policy_dpe.json was in the
#                                              same directory as the file I read
# Each time the shape was identical: grep one place, find nothing, generalise to
# nothing. §511 and §514 had the same root -- a lesson with a check and no tool --
# and building the tool is what stopped them recurring.
#
#   scripts/absent.sh <needle> [more needles...]
#
# Searches CODE, RECEIPTS and DOCS separately, because "unpublished" and
# "unwritten" and "uncomputed" are three different claims and the evidence for
# each lives somewhere different. Reports counts per zone: a claim is only safe
# in the zones that came back empty, and the tool says which.
set -u
cd "$(dirname "$0")/.." || exit 1
[ $# -ge 1 ] || { echo "usage: absent.sh <needle> [...]"; exit 2; }
rc=0
for needle in "$@"; do
  echo "=== $needle ==="
  for zone in "code:farm li server scripts" "receipts:results" "docs:."; do
    label="${zone%%:*}"; paths="${zone#*:}"
    if [ "$label" = docs ]; then
      hits=$(grep -rl --include=*.md -F -- "$needle" $paths 2>/dev/null | grep -v '^\./results/' | head -8)
    else
      hits=$(grep -rl -F --exclude-dir=__pycache__ --exclude=*.pyc -- "$needle" $paths 2>/dev/null | head -8)
    fi
    n=$(printf '%s' "$hits" | grep -c . || true)
    if [ "$n" -eq 0 ]; then
      printf '  %-9s ABSENT\n' "$label"
    else
      rc=1
      printf '  %-9s PRESENT in %s file(s): %s\n' "$label" "$n" "$(printf '%s' "$hits" | tr '\n' ' ')"
    fi
  done
done
# Exit 1 when ANY needle was found anywhere: an absence claim about it is unsafe
# as written, and the caller has to say which zone it means.
exit $rc
