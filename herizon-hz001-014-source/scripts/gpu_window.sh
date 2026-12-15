#!/bin/bash
# Answer "is the GPU saturated?" with a WINDOW, never a snapshot.
#
# SPEC 511. A single `nvidia-smi` sample read 9% and 54 W while a healthy arm
# was mid-run, and I was one sentence from reporting an idle GPU. Over twelve
# seconds the same card averaged 58% with a 95% peak at 151 W: generation is
# bursty, and the trough between bursts is not a state.
#
# `li` already carries a check named "gpu reading is a window, not a snapshot".
# The lesson had a test and no TOOL, so every ad-hoc look went back to the
# snapshot. This is the tool.
#
#   scripts/gpu_window.sh [seconds]     default 12
set -u
N="${1:-12}"
for _ in $(seq 1 "$N"); do
  nvidia-smi --query-gpu=utilization.gpu,memory.used,power.draw \
             --format=csv,noheader,nounits 2>/dev/null
  sleep 1
done | awk -F, '
  {u+=$1; m+=$2; p+=$3; if($1>mx)mx=$1; if($1<mn||n==0)mn=$1; n++}
  END {
    if (n==0) { print "no samples -- nvidia-smi unavailable"; exit 1 }
    printf "gpu over %ds: mean %.0f%% (min %d%%, peak %d%%)  mem %.0f MiB  %.0f W\n",
           n, u/n, mn, mx, m/n, p/n
    # The verdict is about the MEAN and the PEAK together: a low mean with a
    # high peak is bursty work, not an idle card. Only a low peak is idle.
    if (mx < 20)      print "  IDLE: nothing ran in the window -- this is the bug to fix"
    else if (u/n < 25) print "  BURSTY: peaks are real work; the mean is trough-weighted"
    else               print "  SATURATED"
  }'
