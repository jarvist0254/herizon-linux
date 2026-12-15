"""Return sleeps between attempts; no sleep is needed after the final failure."""


def retry_delays(attempts, base_ms):
    # Intentional fixture defect: this produces one unnecessary final sleep.
    return [base_ms * 2 ** i for i in range(attempts)]
