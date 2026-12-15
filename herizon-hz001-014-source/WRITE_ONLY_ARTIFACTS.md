

- `results/model_footprints.json.bak` — **read by a human, on purpose.** Written by
  `scripts/finish_context_sweep.sh` (§393) immediately before it merges newly measured
  context cells into `model_footprints.json`, which is admission's INPUT (§360). The script
  verifies every pre-existing cell is byte-identical against this copy before replacing the
  original, so it IS read — by the merge — and then kept as the rollback. Deleting it would
  leave an additive edit to a measurement-affecting file with nothing to diff against.
