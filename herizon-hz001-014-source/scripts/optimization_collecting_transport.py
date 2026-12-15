"""Bounded real-socket check; isolated lease, no native calls or journal writes.

Run explicitly under .venv-ui, supplying a new --receipt-name for a repeat.
The production listener and its runtime lease are never used by this probe.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import time

ROOT = Path('/mnt/e/python_gpu/local_ai_farm')
sys.path.insert(0, str(ROOT))
TOKEN_PATH = Path('/mnt/c/Users/user/AppData/Roaming/Local Intelligence/gateway.token')
os.environ['LOCAL_AI_FARM_GATEWAY_TOKEN_PATH'] = str(TOKEN_PATH)
import uvicorn
from server import gateway
from server.generation_jobs import GenerationRegistry
from server.runtime_lease import runtime_lease


async def check(state):
    registry = GenerationRegistry()
    gateway.GENERATIONS = registry
    gateway.RUNTIME_STATE_PATH = state
    gateway._runner_live = lambda: None
    entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    jobs = []

    async def start(request):
        job = registry.start()
        jobs.append(job)

        async def runner():
            async with runtime_lease(state):
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    cleaning.set()
                    await release.wait()

        registry.bind_task(job, asyncio.create_task(runner()))
        return gateway.JSONResponse({'id': job})

    gateway.create_generation = start
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(gateway.app, lifespan='off',
        log_level='error', timeout_graceful_shutdown=3))
    serving = asyncio.create_task(server.serve(sockets=[listener]))
    connection = sqlite3.connect(str(state)+'.lifecycle-lock.sqlite3', timeout=0)
    writer = None
    try:
        async with asyncio.timeout(5):
            while not server.started:
                await asyncio.sleep(.01)
        print('server started', flush=True)
        reader, writer = await asyncio.open_connection('127.0.0.1', port)
        body = json.dumps({'model':'farm/operating:qwen38-q2-32k-reasoning-v1',
            'chat_only': True, 'messages':[{'role':'user','content':'isolated transport check'}]}).encode()
        # Preserve the production Host policy while connecting only to this
        # isolated ephemeral listener; the live 8077 listener is untouched.
        headers = ('POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1:8077\r\n'
            f'Authorization: Bearer {TOKEN_PATH.read_text().strip()}\r\n'
            f'Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n')
        writer.write(headers.encode()+body)
        await writer.drain()
        await asyncio.wait_for(entered.wait(), 5)
        print('owned runner entered', flush=True)
        started = time.monotonic()
        writer.close()
        await writer.wait_closed()
        print('client socket closed', flush=True)
        await asyncio.wait_for(cleaning.wait(), 3)
        print('owned cleanup entered', flush=True)
        detected_ms = (time.monotonic()-started)*1000
        try:
            connection.execute('BEGIN IMMEDIATE')
        except sqlite3.OperationalError as error:
            assert 'locked' in str(error)
        else:
            raise AssertionError('Runtime lease released before owned cleanup')
        assert registry.state(jobs[0]) not in {'cancelled','completed','failed'}
        release.set()
        async with asyncio.timeout(3):
            while registry.state(jobs[0]) != 'cancelled':
                await asyncio.sleep(.01)
        connection.execute('BEGIN IMMEDIATE')
        connection.rollback()
        return {'status':'passed', 'transport':'real TCP / uvicorn / actual gateway middleware',
            'disconnect_detection_ms':detected_ms, 'lease_retained_until_cleanup':True,
            'terminal_state':'cancelled', 'native_inference':'NOT_CHECKED - isolated runner',
            'production_gateway_restarted':False, 'journal_writes':False}
    finally:
        release.set()
        if writer is not None:
            writer.close()
        for job in jobs:
            await registry.cancel(job)
        server.should_exit = True
        await asyncio.wait_for(serving, 6)
        connection.close()
        listener.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt-name', default='collecting_disconnect_transport_receive_fixed.json')
    args = parser.parse_args()
    if Path(args.receipt_name).name != args.receipt_name or not args.receipt_name.endswith('.json'):
        parser.error('Receipt name must be a JSON filename, not a path')
    output = ROOT / 'results/optimization_20260905' / args.receipt_name
    if output.exists():
        raise SystemExit('Refusing to overwrite existing receipt')
    with tempfile.TemporaryDirectory(prefix='li-collect-transport-') as temporary:
        try:
            result = asyncio.run(check(Path(temporary)/'managed.json'))
        except Exception as error:
            import traceback
            traceback.print_exc()
            result = {'status':'failed', 'error_type':type(error).__name__}
        with output.open('x') as handle:
            json.dump(result, handle, indent=2)
        print(json.dumps(result))
        raise SystemExit(0 if result['status']=='passed' else 1)
