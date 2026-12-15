import asyncio
import json
import sqlite3
import pytest
from types import SimpleNamespace


def test_collecting_operating_call_uses_prepared_owned_job(monkeypatch, tmp_path):
    from server import gateway
    from server.generation_jobs import GenerationRegistry
    from server.runtime_lease import owns_runtime_lease
    from li import cli
    real_chat = gateway.chat_completions
    state = tmp_path / 'managed.json'
    route = 'farm/operating:qwen38-q2-32k-reasoning-v1'
    choice = SimpleNamespace(route=route, tags=('fixture:model',))
    prepared = []
    class Controller:
        path = state
        def read_managed(self): return SimpleNamespace(kind='valid',route=route,tags=choice.tags)
        def _load(self, selected):
            prepared.append(selected)
            return SimpleNamespace(status='loaded',error=None)
    monkeypatch.setattr(gateway, 'RUNTIME_STATE_PATH', state)
    monkeypatch.setattr(gateway, 'GENERATIONS', GenerationRegistry())
    monkeypatch.setattr(gateway, '_runner_live', lambda: None)
    monkeypatch.setattr(cli, '_lifecycle_controller', Controller)
    monkeypatch.setattr(cli, '_operator_service', lambda: SimpleNamespace(resolve=lambda _:choice))
    async def engine(request):
        assert prepared == [choice]
        assert owns_runtime_lease(state)
        request.emit('delta', {'content':'answer'})
        return gateway.JSONResponse({'choices':[{'message':{'content':'answer'}}],
                                      'usage':{'completion_tokens':1},'farm':{'proof':'retained'}})
    monkeypatch.setattr(gateway, 'chat_completions', engine)
    # The old collecting path must not fall through into unowned workspace work.
    def unowned_workspace(_): raise AssertionError('collecting request bypassed owned generation')
    monkeypatch.setattr(gateway, '_workspace_root', unowned_workspace)
    async def exercise():
        request = gateway._GenerationRequest({'model':route,'chat_only':True,'stream':False,
            'messages':[{'role':'user','content':'isolated'}]})
        response = await real_chat(request)
        assert json.loads(response.body)['farm']['proof']=='retained'
        assert json.loads(response.body)['choices'][0]['message']['content']=='answer'
        assert gateway.GENERATIONS.state(response.headers['x-generation-id'])=='completed'
    asyncio.run(exercise())


def test_http_disconnect_cancels_collecting_job_before_releasing_lease(monkeypatch, tmp_path):
    """Removing disconnect observation must leave the job running and fail this test."""
    from starlette.requests import Request
    from server import gateway
    from server.generation_jobs import GenerationRegistry
    from server.runtime_lease import runtime_lease

    registry = GenerationRegistry()
    state = tmp_path / 'managed.json'
    monkeypatch.setattr(gateway, 'GENERATIONS', registry)
    monkeypatch.setattr(gateway, 'RUNTIME_STATE_PATH', state)
    monkeypatch.setattr(gateway, '_runner_live', lambda: None)

    async def exercise():
        entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        incoming = asyncio.Queue()
        body = {'model':'farm/operating:qwen38-q2-32k-reasoning-v1',
                'chat_only':True, 'messages':[{'role':'user','content':'isolated'}]}
        await incoming.put({'type':'http.request', 'body':json.dumps(body).encode(),
                            'more_body':False})
        async def receive():
            # Middleware can checkpoint before reading an already queued event.
            # A pre-cancelled is_disconnected probe then misses it forever.
            await asyncio.sleep(0)
            return await incoming.get()
        request = Request({'type':'http', 'method':'POST', 'path':'/v1/chat/completions',
                           'headers':[]}, receive)
        job = registry.start()

        async def runner():
            async with runtime_lease(state):
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    cleaning.set()
                    await release.wait()

        async def start(request):
            registry.bind_task(job, asyncio.create_task(runner()))
            return gateway.JSONResponse({'id':job})

        monkeypatch.setattr(gateway, 'create_generation', start)
        caller = asyncio.create_task(gateway.chat_completions(request))
        connection = sqlite3.connect(str(state)+'.lifecycle-lock.sqlite3', timeout=0)
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await incoming.put({'type':'http.disconnect'})
            await asyncio.wait_for(cleaning.wait(), 1)
            assert not caller.done()
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                connection.execute('BEGIN IMMEDIATE')
            release.set()
            with pytest.raises(gateway.HTTPException) as error:
                await asyncio.wait_for(caller, 2)
            assert error.value.status_code == 499
            assert registry.state(job) == 'cancelled'
            connection.execute('BEGIN IMMEDIATE')
            connection.rollback()
        finally:
            release.set()
            if not caller.done():
                caller.cancel()
            await asyncio.gather(caller, return_exceptions=True)
            await registry.cancel(job)
            connection.close()

    asyncio.run(exercise())


def test_collecting_cancellation_waits_for_owned_cleanup(monkeypatch, tmp_path):
    from server import gateway
    from server.generation_jobs import GenerationRegistry
    from server.runtime_lease import runtime_lease
    registry = GenerationRegistry()
    state = tmp_path / 'managed.json'
    monkeypatch.setattr(gateway, 'GENERATIONS', registry)
    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        job = registry.start()
        async def runner():
            async with runtime_lease(state):
                entered.set()
                try: await asyncio.Future()
                finally: await release.wait()
        async def start(request):
            registry.bind_task(job, asyncio.create_task(runner()))
            return gateway.JSONResponse({'id':job})
        monkeypatch.setattr(gateway, 'create_generation', start)
        caller = asyncio.create_task(gateway._collect_operating_generation({}))
        await entered.wait()
        caller.cancel()
        await asyncio.sleep(.02)
        caller.cancel()
        await asyncio.sleep(.02)
        assert not caller.done()
        connection = sqlite3.connect(str(state)+'.lifecycle-lock.sqlite3', timeout=0)
        try:
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                connection.execute('BEGIN IMMEDIATE')
            release.set()
            with pytest.raises(asyncio.CancelledError): await caller
            connection.execute('BEGIN IMMEDIATE')
            connection.rollback()
        finally: connection.close()
        assert registry.state(job)=='cancelled'
    asyncio.run(exercise())
