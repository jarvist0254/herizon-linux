"""Suite-A fixture generators.

Each entry in :data:`FIXTURES_A` maps a *workspace name* (``<fixture>__<variant>``)
to a zero-argument-after-dest builder.  ``materialise(workspace, dest)`` is the
only entry point the task module uses.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import chronofeed, feedstore, metrics_pipeline, orderbook_svc

_BUILDERS: dict[str, Callable[[Path, str], None]] = {
    "metrics_pipeline": metrics_pipeline.build,
    "feedstore": feedstore.build,
    "orderbook_svc": orderbook_svc.build,
    "chronofeed": chronofeed.build,
}

_VARIANTS: dict[str, tuple[str, ...]] = {
    "metrics_pipeline": metrics_pipeline.VARIANTS,
    "feedstore": feedstore.VARIANTS,
    "orderbook_svc": orderbook_svc.VARIANTS,
    "chronofeed": chronofeed.VARIANTS,
}

FIXTURES_A: dict[str, Callable[[Path], None]] = {
    f"{fx}__{var}": (lambda dest, _f=fx, _v=var: _BUILDERS[_f](dest, _v))
    for fx, variants in _VARIANTS.items()
    for var in variants
}


def materialise(workspace: str, dest: Path) -> Path:
    """Wipe and regenerate ``workspace`` at ``dest``.  Idempotent."""
    try:
        builder = FIXTURES_A[workspace]
    except KeyError:
        raise KeyError(f"unknown suite-A workspace {workspace!r}") from None
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    builder(dest)
    return dest
