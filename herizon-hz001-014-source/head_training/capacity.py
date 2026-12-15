"""Select an actual training batch from measured peaks, never filler tensors."""


def select_batch(probe, available_mib, reserve_mib=1024, maximum=1024, minimum=1):
    if available_mib <= reserve_mib or maximum < minimum:
        raise ValueError('insufficient GPU capacity')
    limit = available_mib - reserve_mib
    low, high = minimum - 1, maximum + 1
    measurements = []
    while high - low > 1:
        batch = (low + high) // 2
        try:
            peak = float(probe(batch))
        except RuntimeError as exc:
            if 'out of memory' not in str(exc).lower():
                raise
            peak = float('inf')
        measurements.append(dict(batch_size=batch, peak_mib=peak if peak != float('inf') else None))
        if peak <= limit:
            low = batch
        else:
            high = batch
    if low < minimum:
        raise RuntimeError('no real training batch fits the GPU reserve')
    measured = next(r['peak_mib'] for r in measurements if r['batch_size'] == low)
    return dict(batch_size=low, peak_mib=measured, reserve_mib=reserve_mib,
                available_mib=available_mib, probes=measurements)
