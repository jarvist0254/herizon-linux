import asyncio
import threading


def test_desktop_status_collection_runs_off_event_loop(monkeypatch):
    from server import gateway
    async def exercise():
        loop_thread = threading.get_ident()
        observed = []
        def payload():
            observed.append(threading.get_ident())
            return {"isolated": True}
        monkeypatch.setattr(gateway, "_desktop_status_payload", payload)
        response = await gateway.desktop_status()
        assert response.status_code == 200
        assert observed and observed[0] != loop_thread, "status probes must not block the async request thread"
    asyncio.run(exercise())
