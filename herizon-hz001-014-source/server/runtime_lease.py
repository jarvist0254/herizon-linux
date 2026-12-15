"""Cancellable generation ownership shared with the existing model lifecycle lock."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from contextlib import asynccontextmanager
from pathlib import Path
import sqlite3

_owned_path = ContextVar("local_intelligence_runtime_lease", default=None)


def owns_runtime_lease(state_path: Path) -> bool:
    return _owned_path.get() == str(Path(state_path).resolve())


@asynccontextmanager
async def runtime_lease(state_path: Path):
    state_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(state_path) + ".lifecycle-lock.sqlite3", timeout=0)
    owner_token = None
    try:
        while True:
            try:
                connection.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower(): raise
                await asyncio.sleep(.05)
        owner_token = _owned_path.set(str(state_path.resolve()))
        yield
    finally:
        if owner_token is not None:
            _owned_path.reset(owner_token)
        connection.rollback()
        connection.close()
