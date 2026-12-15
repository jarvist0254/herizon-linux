import asyncio
from types import SimpleNamespace
import pytest


def test_cli_catalog_shares_base_with_variants_but_refreshes_each_operation(monkeypatch, tmp_path):
    import json
    from dataclasses import replace
    from li import cli, operator_catalog
    base = operator_catalog.OperatorChoice(6, 'manual', 'farm/current:legacy-16k', ('exact:model',),
        'Qwen 3.8', 16384, 'measured', None, ('worker',), 'measured', False, True, ('completion',))
    (tmp_path/'config').mkdir()
    (tmp_path/'config/operating_profiles_v1.json').write_text(json.dumps({'version':1,'profiles':[]}))
    reads = []
    current = [base]
    def read_base(_):
        reads.append(tuple(current))
        return tuple(current)
    monkeypatch.setattr(operator_catalog, 'operator_choices', read_base)
    monkeypatch.setattr(cli, 'RESULTS_PATH', tmp_path/'results')
    monkeypatch.setattr(cli, 'CONVERSATIONS_PATH', tmp_path/'conversations.sqlite3')
    service = cli._operator_service()
    assert service.all_choices() == (base,)
    assert len(reads) == 1, 'variants must reuse the base already read for this operation'
    current[:] = [replace(base, display_name='Updated live evidence')]
    assert service.all_choices()[0].display_name == 'Updated live evidence'
    assert len(reads) == 2, 'next operation must re-read rather than retain stale choices'
    assert service.resolve('nonexistent operating mode') is None
    assert len(reads) == 3, 'resolution also shares its fresh base with variants'


@pytest.mark.parametrize('already_resident', [False, True])
@pytest.mark.parametrize('free_mib', [2000, 1200])
def test_measured_batch_reaches_native_preload_even_when_context_matches(monkeypatch, tmp_path, already_resident, free_mib):
    from li import cli, power, operating_registry
    from li.operator_service import LifecycleController
    profile = SimpleNamespace(model='exact:model', digest='a'*64, context_tokens=24576,
        num_batch=128, minimum_headroom_mib=1300, id='candidate-v1', evidence_sha256='b'*64)
    row = {'name':profile.model, 'digest':profile.digest, 'context_length':24576,
           'size':1000, 'size_vram':1000}
    residents = [row] if already_resident else []
    sent = []
    def api(path, payload=None, **kwargs):
        if path == '/api/generate':
            sent.append(payload)
            residents[:] = [row]
            return {}
        assert path == '/api/ps'
        return {'models':list(residents)}
    monkeypatch.setattr(power, '_api', api)
    monkeypatch.setattr(power, 'loaded', lambda:list(residents))
    def slow_status_window():
        pytest.fail('request preparation must not sample operator utilization windows')
    monkeypatch.setattr(power, 'gpu', slow_status_window)
    monkeypatch.setattr(power, '_gpu_once', lambda:{'used_mib':14000,'total_mib':16303,'free_mib':free_mib})
    def down(*, models):
        residents[:] = [item for item in residents if item['name'] not in models]
        return {'still_requested': []}
    monkeypatch.setattr(power, 'down', down)
    monkeypatch.setattr(cli, '_runner_pids', lambda:())
    monkeypatch.setattr(operating_registry, 'load_operating_profile', lambda _:profile)
    choice = SimpleNamespace(route='farm/operating:candidate-v1', tags=(profile.model,),
        num_ctx=24576, num_batch=128, display_name='Candidate 24K')
    receipt = LifecycleController(cli._PowerLifecyclePort(), tmp_path/'managed.json').load(choice)
    assert receipt.status == ('loaded' if free_mib == 2000 else 'partial')
    if free_mib == 1200:
        assert '1200' in receipt.error and '1300' in receipt.error
        assert not (tmp_path/'managed.json').exists()
    assert len(sent) == 1
    assert sent[0]['options'] == {'num_ctx':24576,'num_batch':128}


def test_operating_batch_reaches_conversation_native_options(monkeypatch):
    from farm.client import LocalClient
    from server.conversation_recipe import run_conversation
    seen = []
    async def stream(self, messages, **kwargs):
        seen.append((self.num_ctx, dict(self.extra_options), kwargs))
        yield {'message':{'content':'answer'},'done':True,'done_reason':'stop'}
    monkeypatch.setattr(LocalClient, 'chat_stream', stream)
    recipe = SimpleNamespace(slots={'worker':'fixture-model'}, _require_fit=lambda:{},
        residency='single', ctx_override={'fixture-model':24576},
        operating_profile=SimpleNamespace(think=True, output_tokens=4096,
            temperature=0, seed=73, num_batch=128))
    assert asyncio.run(run_conversation(recipe,[{'role':'user','content':'hello'}])).answer == 'answer'
    assert seen[0][0] == 24576
    assert seen[0][1]['num_batch'] == 128
    assert seen[0][2] == {'max_tokens':4096,'think':True}


def test_catalog_labels_intermediate_context_and_carries_measured_batch(monkeypatch, tmp_path):
    import json
    from li import operating_registry
    from li.operator_catalog import OperatorChoice, operating_choices
    base = OperatorChoice(6,'manual','farm/current:legacy-16k',('exact:model',),
        'Qwen 3.8',16384,'measured',None,('worker',),'measured',False,True,('completion',))
    profile = SimpleNamespace(id='quality-24k-v1',base_route=base.route,model='exact:model',
                              context_tokens=24576,num_batch=128)
    (tmp_path/'config').mkdir()
    (tmp_path/'config/operating_profiles_v1.json').write_text(json.dumps({'version':1,'profiles':[{'id':profile.id}]}))
    monkeypatch.setattr(operating_registry,'load_operating_profile',lambda *args,**kwargs:profile)
    choice, = operating_choices(tmp_path/'results',base_choices=(base,))
    assert choice.display_name == 'Qwen 3.8 - 24K reasoning (slower)'
    assert choice.num_ctx == 24576 and choice.num_batch == 128
    assert base.num_ctx == 16384 and base.num_batch is None
