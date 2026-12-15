import asyncio
import sqlite3
import pytest


def test_generation_lease_excludes_lifecycle_and_releases_on_cancellation(tmp_path):
    from server.runtime_lease import runtime_lease
    state = tmp_path / "active_model_set.json"
    async def scenario():
        entered = asyncio.Event()
        async def hold():
            async with runtime_lease(state):
                entered.set()
                await asyncio.Event().wait()
        task = asyncio.create_task(hold())
        await entered.wait()
        connection = sqlite3.connect(str(state) + ".lifecycle-lock.sqlite3", timeout=0)
        with pytest.raises(sqlite3.OperationalError): connection.execute("BEGIN IMMEDIATE")
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        connection.execute("BEGIN IMMEDIATE")
        connection.rollback()
        connection.close()
    asyncio.run(scenario())
