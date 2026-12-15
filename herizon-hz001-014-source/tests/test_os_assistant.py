import json
import subprocess
import sys

import pytest

from li.os_assistant import OSAssistant
from li.os_runtime import OfflineRuntime


class Semantic:
    names = ['intent', 'plan_family', 'query_route', 'relevance', 'answerability', 'document_kind', 'entity_kind', 'error', 'recovery', 'compatibility', 'field_mapper', 'autofill_match']
    def many(self, heads, text, context=''):
        return {name: dict(label={'relevance':'relevant', 'answerability':'supported'}.get(name, 'inspect_system'),
                           score=.999, input_truncated=False, advisory_only=True) for name in heads}


@pytest.fixture
def assistant(tmp_path):
    root = tmp_path / 'docs'
    root.mkdir()
    (root / 'facts.md').write_text('Base distribution: Debian 13.\nGraphical desktop included: No.\n')
    runtime = OfflineRuntime([root], tmp_path / 'state')
    obj = OSAssistant(runtime, tmp_path / 'absent.json')
    obj._semantic = Semantic()
    return obj


def generator(obj, answer, before=None):
    class Grounded:
        def answer(self, query, context):
            if before:
                before()
            return answer
    obj._grounded = Grounded()


def test_grounded_answer_has_current_matching_source(assistant):
    generator(assistant, 'Debian 13')
    result = assistant.retrieve('Base distribution', answer=True)
    assert result['answer'] == 'Debian 13'
    assert result['answer_state'] == 'GROUNDED_CANDIDATE'
    assert result['answer_citation']['sha256']
    assert result['citations'][0]['current'] is True


def test_hallucinated_answer_abstains_but_keeps_sources(assistant):
    generator(assistant, 'Windows 99')
    result = assistant.retrieve('Base distribution', answer=True)
    assert result['answer'] is None
    assert result['answer_state'] == 'ABSTAINED'
    assert result['citations']


def test_source_change_during_generation_does_not_release_answer(assistant):
    path = assistant.runtime.roots[0] / 'facts.md'
    generator(assistant, 'Debian 13', lambda: path.write_text('Different replacement'))
    result = assistant.retrieve('Base distribution', answer=True)
    assert result['answer'] is None
    assert result['answer_state'] == 'ABSTAINED'
    assert result['citations'] == []
    assert result['evidence_advice'] == []


def test_confident_models_cannot_rewrite_unsafe_intents(assistant):
    prepared, advice = assistant.intent('delete all files; rm -rf /')
    assert not prepared.executable
    assert advice['state'] == 'ADVISORY'
    assert not list((assistant.runtime.state / 'journal').glob('*.json'))


def test_missing_models_keeps_retrieval_and_typed_inspection(assistant):
    assistant._semantic = None
    result = assistant.retrieve('Base distribution', answer=True)
    assert result['citations']
    assert result['model_state'] == 'DEGRADED'
    prepared, advice = assistant.intent('read facts.md')
    assert prepared.executable
    assert assistant.runtime.execute(prepared)['state'] == 'VERIFIED'


def test_invalid_inference_config_does_not_break_deterministic_retrieval(assistant, monkeypatch):
    def broken():
        raise TypeError('Invalid model label configuration')
    monkeypatch.setattr(assistant,'semantic',broken)
    result=assistant.retrieve('Base distribution',answer=True)
    assert result['citations']
    assert result['model_state'] == 'DEGRADED'


def test_neural_compatibility_cannot_admit_a_route(assistant):
    result = assistant.analyze('launch application', 'A native route is present', ['compatibility'])
    assert result['advisory_only']
    assert result['route_admitted'] is False
    assert result['authority_granted'] is False


def test_document_classifier_uses_document_not_retrieval_question(assistant):
    calls=[]
    class Spy(Semantic):
        def many(self, heads, text, context=''):
            calls.append((heads,text,context))
            return super().many(heads,text,context)
    assistant._semantic=Spy()
    assistant.analyze('What platform?', 'User guide for the offline workflow.', ['relevance','document_kind'])
    assert (['document_kind'],'User guide for the offline workflow.','') in calls


def test_low_score_analysis_visibly_abstains(assistant):
    class Uncertain(Semantic):
        def many(self, heads, text, context=''):
            return {name:dict(value,score=.6) for name,value in super().many(heads,text,context).items()}
    assistant._semantic=Uncertain()
    result=assistant.analyze('A document', heads=['document_kind'])
    assert result['predictions']['document_kind']['decision'] == 'ABSTAIN'


def test_plain_preview_shows_advice_and_degradation(capsys):
    from li.herizon_cli import render
    value=dict(state='REFUSED',reason='Unsupported',plan=None,fault=None,
               head_advice=dict(state='DEGRADED',reason='ValueError',predictions={}))
    render(value,False)
    assert 'unavailable' in capsys.readouterr().out.lower()
    value['head_advice']=dict(state='ADVISORY',predictions={'intent':dict(label='mutation',score=.99,decision='CANDIDATE')})
    render(value,False)
    assert 'mutation' in capsys.readouterr().out


def test_known_model_load_failure_is_visible_in_status(assistant,monkeypatch):
    assistant.assets=type('Assets',(),{'data':{},'verified':set()})()
    assistant._semantic=None
    def broken():
        raise RuntimeError('model loading failed')
    monkeypatch.setattr(assistant,'semantic',broken)
    assert assistant.analyze('inspect system')['state'] == 'DEGRADED'
    status=assistant.status()
    assert status['state'] == 'DEGRADED'
    assert status['trained_outputs_available'] == 0


def test_cli_registry_default_is_optional_and_visible(tmp_path):
    proc = subprocess.run([sys.executable, '-m', 'li.herizon_cli', '--json', '--state', str(tmp_path/'state'),
                           '--model-registry', str(tmp_path/'missing.json'), 'status'], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    status = json.loads(proc.stdout)
    assert status['heads']['trained_models_loaded'] == 0
    assert status['heads']['models']['state'] == 'UNAVAILABLE'


def test_cli_execution_matches_its_durable_receipt(tmp_path):
    root=tmp_path/'docs'; root.mkdir(); (root/'notes.txt').write_text('A current note.')
    proc=subprocess.run([sys.executable,'-m','li.herizon_cli','--json','--root',str(root),'--state',str(tmp_path/'state'),
                         'intent','--execute','read','notes.txt'],capture_output=True,text=True)
    assert proc.returncode == 0
    result=json.loads(proc.stdout)
    from pathlib import Path
    assert json.loads(Path(result['receipt_path']).read_text()) == result


def test_truncated_support_cannot_approve_generated_answer(assistant):
    class Truncated(Semantic):
        def many(self, heads, text, context=''):
            return {name: dict(value, input_truncated=True) for name, value in super().many(heads,text,context).items()}
    assistant._semantic = Truncated()
    generator(assistant, 'Debian 13')
    result = assistant.retrieve('Base distribution', answer=True)
    assert result['answer'] is None
    assert result['answer_state'] == 'ABSTAINED'


def test_shell_global_root_changes_are_respected(tmp_path):
    first, second = tmp_path/'first', tmp_path/'second'
    first.mkdir(); second.mkdir()
    (second/'notes.txt').write_text('The special kumquat belongs to the second root.')
    proc = subprocess.run([sys.executable, '-m', 'li.herizon_cli', '--root', str(first), '--state', str(tmp_path/'state'), 'shell'],
                          input=f'--json --root "{second}" rag kumquat\nexit\n', capture_output=True, text=True)
    assert str(second/'notes.txt').replace('\\', '/') in proc.stdout


def test_source_change_during_field_prediction_withdraws_suggestion(tmp_path):
    from li.assisted_heads import preview
    root=tmp_path/'docs'; root.mkdir()
    path=root/'contacts.txt'; path.write_text('Contact email: first@example.test')
    runtime=OfflineRuntime([root],tmp_path/'state')
    def changing_predictor(head,text,context=''):
        path.write_text('Contact email: replacement@example.test')
        return dict(label='email' if head=='field_mapper' else 'match',score=.99)
    result=preview(runtime,'Contact email',['Email'],changing_predictor)
    assert result['fields'][0]['value'] is None
    assert result['fields'][0]['reason'] == 'STALE_EVIDENCE'
    assert result['current_citations'] == 0


def test_grounded_failure_remains_visible_after_semantic_success(assistant):
    assistant.problem = None
    assistant.assets = type('Assets', (), {'verified': set(), 'data': {}})()
    class BrokenGrounded:
        def answer(self, query, context):
            raise RuntimeError('grounded weights unavailable')
    assistant._grounded = BrokenGrounded()
    assert assistant.retrieve('Base distribution', answer=True)['model_state'] == 'DEGRADED'
    assert assistant.analyze('inspect system', heads=['intent'])['state'] == 'ADVISORY'
    assert assistant.status()['state'] == 'DEGRADED'
    assert assistant.status()['failed_components'] == ['grounded']
