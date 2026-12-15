"""Bounded deployed-gateway acceptance; never supplies a conversation ID.

Run explicitly with .venv-ui/bin/python -m scripts.optimization_http_acceptance.
Requires the selected managed Qwen 3.8 32K mode and refuses foreign residency.
"""
import asyncio
import json
from pathlib import Path
import sqlite3
import time

import httpx
from li import cli

ROOT = Path('/mnt/e/python_gpu/local_ai_farm')
OUT = ROOT / 'results/optimization_20260905/operating_http_acceptance.json'
TOKEN = Path('/mnt/c/Users/user/AppData/Roaming/Local Intelligence/gateway.token')
ROUTE = 'farm/operating:qwen38-q2-32k-reasoning-v1'


def journal_count():
    with sqlite3.connect((ROOT / 'state/conversations.sqlite3').as_uri() + '?mode=ro', uri=True) as db:
        return db.execute('SELECT COUNT(*) FROM messages').fetchone()[0]


async def main():
    if OUT.exists():
        raise RuntimeError('Refusing to overwrite evidence')
    choice = cli._operator_service().current()
    assert choice.route == ROUTE
    controller = cli._lifecycle_controller()
    assert not set(controller.port.resident()) - set(choice.tags), 'Foreign residency'
    receipt = {'status': 'running', 'scope': 'actual authenticated HTTP jobs, no journal fixtures',
               'journal_before': journal_count(), 'checks': []}
    pending = set()
    async with httpx.AsyncClient(base_url='http://127.0.0.1:8077',
            headers={'Authorization': 'Bearer ' + TOKEN.read_text().strip()}, timeout=180) as client:
        async def job(prompt, cancel_on_delta=False):
            started = time.monotonic()
            response = await client.post('/v1/generations', json={'model': ROUTE, 'chat_only': True,
                'messages': [{'role': 'user', 'content': prompt}]})
            response.raise_for_status()
            job_id = response.json()['id']
            pending.add(job_id)
            result = {'events': []}
            async with client.stream('GET', f'/v1/generations/{job_id}/events') as stream:
                stream.raise_for_status()
                async for line in stream.aiter_lines():
                    if not line.startswith('data: '):
                        continue
                    event = json.loads(line[6:])
                    result['events'].append({'received_s': time.monotonic()-started, **event})
                    if cancel_on_delta and event['type'] == 'delta' and 'cancel' not in result:
                        t = time.monotonic()
                        cancelled = await client.post(f'/v1/generations/{job_id}/cancel')
                        cancelled.raise_for_status()
                        result['cancel'] = {**cancelled.json(), 'ack_s': time.monotonic()-t}
                    if event['type'] == 'done':
                        result['state'] = event['data']['state']
                        pending.remove(job_id)
                        break
            result['wall_s'] = time.monotonic()-started
            result['answer'] = ''.join(e['data'].get('content', '') for e in result['events'] if e['type'] == 'delta')
            receipt['checks'].append(result)
            print(json.dumps({key: result.get(key) for key in ('state', 'wall_s', 'cancel')}), flush=True)
            return result

        try:
            wrong = await client.get('/health', headers={'Authorization': 'Bearer deliberately-wrong'})
            assert wrong.status_code == 401
            with controller._exclusive():
                managed = controller.read_managed()
                assert managed.kind == 'valid' and managed.route == ROUTE
                assert not set(controller.port.resident()) - set(choice.tags)
                for tag in choice.tags:
                    controller.port.unload(tag)
                assert not controller.port.resident()
            cold = await asyncio.wait_for(job('What is 2 + 2? Answer with only the number.'), 420)
            assert cold['state'] == 'completed' and cold['answer'].strip() == '4'
            cancelled = await asyncio.wait_for(job('Write a detailed 2000-word essay about Ada Lovelace.', True), 180)
            assert cancelled['state'] == 'cancelled' and cancelled['cancel']['state'] == 'cancelled'
            assert cli.cmd_down(cli.build().parse_args(['down'])) == 0
            assert not controller.path.exists() and not controller.port.resident()
            stopped = await asyncio.wait_for(job('What is 2 + 2?'), 30)
            assert stopped['state'] == 'failed'
            assert any('Load selected' in e['data'].get('message', '') for e in stopped['events'])
            assert not controller.port.resident(), 'Explicit stop was violated'
            receipt['status'] = 'passed'
        except BaseException as exc:
            receipt.update(status='failed', error=f'{type(exc).__name__}: {exc}')
            raise
        finally:
            for job_id in pending:
                await client.post(f'/v1/generations/{job_id}/cancel')
            restored = await asyncio.to_thread(controller.load, choice)
            receipt['restored'] = restored.status
            receipt['journal_after'] = journal_count()
            if restored.status != 'loaded' or receipt['journal_after'] != receipt['journal_before']:
                receipt['status'] = 'failed'
            OUT.write_text(json.dumps(receipt, indent=2), encoding='utf-8')
            print(json.dumps({k: receipt.get(k) for k in ('status', 'restored', 'journal_before', 'journal_after', 'error')}), flush=True)
            assert receipt['status'] == 'passed'


if __name__ == '__main__':
    asyncio.run(main())
