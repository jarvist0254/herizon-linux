#!/bin/bash
# Re-run the KV axis with the weight-floor guard (SPEC 79).
#
# The watchdog and this sweep have DIRECTLY OPPOSED jobs: the sweep stops the
# daemon on purpose to change OLLAMA_KV_CACHE_TYPE, and the watchdog exists to
# restart a stopped daemon -- with q8_0, overwriting whichever rung is being
# measured. Left running, it would silently make every rung read as q8_0 and the
# axis would show no difference at all, which is exactly the null result a
# careless reading would accept.
#
# So it is paused for the sweep and restarted after. Recorded because a guard
# that fights the measurement is worse than no guard.
cd /mnt/e/python_gpu/local_ai_farm
while kill -0 525604 2>/dev/null; do sleep 30; done
echo "[kv-rerun] runner finished; pausing watchdog 489090"
kill -STOP 489090 2>/dev/null || true
python3 scripts/kv_sweep.py
echo "[kv-rerun] resuming watchdog"
kill -CONT 489090 2>/dev/null || true
echo "[kv-rerun] DONE"
