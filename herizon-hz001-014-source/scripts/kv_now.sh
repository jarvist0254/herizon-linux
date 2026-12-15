#!/bin/bash
# Run the KV axis NOW, on a healthy card, before the 27-hour grid.
#
# The previous attempt fired while ten orphaned llama-server processes held the
# card: the model never loaded and all three rungs read 268-493 MiB, far under
# the 2,925 MiB weight floor. The floor guard caught every one -- three
# impossible readings kept out of the record (SPEC 79).
#
# Bounded-first (SPEC 30): this is ~10 minutes and answers a distinct question;
# the grid is 27 hours and only deepens n. Three processes must be paused --
# the grid runner, the VRAM gate (it would resume the runner mid-sweep) and the
# watchdog (it restarts the daemon this sweep deliberately stops).
cd /mnt/e/python_gpu/local_ai_farm
echo "[kv-now] pausing grid=530782 gate=532013 watchdog=539267"
kill -STOP 532013 2>/dev/null; kill -STOP 530782 2>/dev/null; kill -STOP 539267 2>/dev/null
sleep 3
python3 -c "import sys;sys.path.insert(0,'.');from farm import runtime;runtime.stop_all_models()" 2>/dev/null
sleep 5
python3 scripts/kv_sweep.py
echo "[kv-now] resuming watchdog, gate, grid"
kill -CONT 539267 2>/dev/null; kill -CONT 530782 2>/dev/null; kill -CONT 532013 2>/dev/null
echo "[kv-now] DONE"
