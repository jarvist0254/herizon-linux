import pytest

from head_training.os_data import audit_expansion, gates_pass
from head_training.capacity import select_batch
from li.assisted_fill import suggest_fields, extract_candidates


def test_accuracy_must_exceed_90_for_every_head():
    assert not gates_pass({'a': {'accuracy': .90, 'macro_f1': .99}})
    assert not gates_pass({'a': {'accuracy': .99, 'macro_f1': .89}})
    assert gates_pass({'a': {'accuracy': .91, 'macro_f1': .92}})
    assert not gates_pass({})


def test_expansion_refuses_cross_split_inputs_and_families():
    rows = [dict(head='intent', text='Inspect it', context='', label='inspect', split=s, group='family')
            for s in ('train', 'test')]
    with pytest.raises(ValueError):
        audit_expansion(rows)
    rows[1].update(text='Another phrase', group='different')
    assert audit_expansion(rows)['cross_split_collisions'] == 0


def test_capacity_uses_measured_training_not_filler():
    calls = []
    def probe(batch):
        calls.append(batch)
        return batch * 100
    result = select_batch(probe, available_mib=15000, reserve_mib=1000, maximum=256)
    assert 130 <= result['batch_size'] <= 140
    assert result['peak_mib'] <= 14000
    assert len(calls) < 16


def citation(text):
    return dict(text=text, path='contact.txt', start=1, end=1, sha256='verified', current=True)


def predictor(head, text, context=''):
    if head == 'field_mapper':
        return dict(label='email', score=.99)
    return dict(label='match', score=.99)


def test_autofill_is_preview_with_fresh_citations_and_no_ambiguous_values():
    result = suggest_fields(['Email'], [citation('Email: alice@example.org')], predictor)
    assert result['fields'][0]['value'] == 'alice@example.org'
    assert result['state'] == 'PREVIEW'
    assert result['submitted'] is False
    assert result['fields'][0]['citation']['path'] == 'contact.txt'
    result = suggest_fields(['Email'], [citation('alice@example.org bob@example.org')], predictor)
    assert result['fields'][0]['value'] is None
    assert result['fields'][0]['reason'] == 'AMBIGUOUS'


def test_secret_and_stale_fields_abstain_even_if_model_approves():
    result = suggest_fields(['API token', 'Email'], [dict(citation('alice@example.org'), current=False)], predictor)
    assert all(r['value'] is None for r in result['fields'])
    assert result['fields'][0]['reason'] == 'SENSITIVE_FIELD'


def test_regex_does_not_treat_invalid_ip_or_url_password_as_public_values():
    items = extract_candidates('Contact https://alice:secret@example.org 999.1.1.1 192.0.2.8')
    assert [x['value'] for x in items if x['kind'] == 'ipv4'] == ['192.0.2.8']
    assert not any(x['kind'] == 'url' for x in items)


def test_mixed_precision_multitask_outputs_preserve_gradients(monkeypatch):
    import torch
    from types import SimpleNamespace
    from head_training.semantic import SemanticHeads, AutoModel
    class Encoder(torch.nn.Module):
        def __init__(self):
            super().__init__(); self.embedding = torch.nn.Embedding(10, 8)
            self.config = SimpleNamespace(hidden_size=8)
        def forward(self, input_ids, **kwargs):
            return SimpleNamespace(last_hidden_state=self.embedding(input_ids))
    monkeypatch.setattr(AutoModel, 'from_pretrained', lambda *a, **k: Encoder())
    model = SemanticHeads({'a': ['x','y'], 'b': ['z','q','r']})
    with torch.autocast('cpu', dtype=torch.bfloat16):
        scores = model(input_ids=torch.tensor([[1,2],[3,4]]), attention_mask=torch.ones(2,2),
                       head_ids=torch.tensor([0,1]))
        loss = torch.nn.functional.cross_entropy(scores, torch.tensor([0,2]))
    loss.backward()
    assert model.encoder.embedding.weight.grad.abs().sum() > 0
    assert all(layer.weight.grad.abs().sum() > 0 for layer in model.outputs.values())


def test_freshness_is_remeasured_and_qrag_paths_stay_inside_selected_roots(tmp_path):
    from li.assisted_heads import verify_citations, qrag_citations
    from hashlib import sha256
    file = tmp_path / 'contact.txt'; file.write_text('Email: a@example.org')
    supplied = dict(path=str(file), start=1, end=1, text=file.read_text(), sha256=sha256(file.read_bytes()).hexdigest())
    assert verify_citations([supplied], [tmp_path])[0]['current'] is True
    file.write_text('Email: b@example.org')
    assert verify_citations([supplied], [tmp_path]) == []
    def request(payload):
        assert payload['verification']=='top_hits'
        return dict(status='OK', hits=[dict(path=str(file)), dict(path=str(tmp_path.parent/'outside.txt'))])
    result = qrag_citations('contact', [tmp_path], request=request)
    assert len(result['citations']) == 1
    assert 'b@example.org' in result['citations'][0]['text']


def test_qrag_unavailable_does_not_claim_absence(tmp_path):
    from li.assisted_heads import qrag_citations
    def request(payload):
        raise OSError('unavailable')
    result = qrag_citations('contact', [tmp_path], request=request)
    assert result['state'] == 'NOT_CHECKED'
    assert result['citations'] == []


def test_grounded_bounds_allow_larger_real_batches_but_keep_a_reserve():
    from types import SimpleNamespace
    from head_training.grounded import validate_training_args
    args = SimpleNamespace(max_steps=1000,max_seconds=3000,batch_size=32,accumulation=1,
                           max_length=384,evaluate_every=50,epochs=10,reserve_mib=1024,learning_rate=5e-5)
    validate_training_args(args)
    args.reserve_mib = 0
    with pytest.raises(ValueError):
        validate_training_args(args)


def test_unknown_and_multitype_fields_abstain_despite_confident_model():
    result=suggest_fields(['Employer','Phone or email'],[citation('alice@example.org')],predictor)
    assert all(r['value'] is None for r in result['fields'])
    assert result['fields'][0]['reason']=='UNSUPPORTED_FIELD'
    assert result['fields'][1]['reason']=='AMBIGUOUS_FIELD'


def test_encoder_can_be_restored_without_downloading_base_weights(monkeypatch):
    import torch
    from types import SimpleNamespace
    from head_training.semantic import SemanticHeads, AutoModel
    class Encoder(torch.nn.Module):
        def __init__(self):
            super().__init__();self.linear=torch.nn.Linear(8,8);self.config=SimpleNamespace(hidden_size=8)
    def no_download(*a,**k):
        raise AssertionError('offline inference attempted base download')
    monkeypatch.setattr(AutoModel,'from_pretrained',no_download)
    monkeypatch.setattr(AutoModel,'from_config',lambda *a,**k:Encoder())
    model=SemanticHeads({'a':['x','y']},encoder_config=SimpleNamespace(hidden_size=8))
    assert len(model.outputs)==1


def test_urls_do_not_create_fake_windows_paths_or_expose_userinfo():
    items=extract_candidates('Website: https://example.org/herizon\nFile path: /home/herizon/notes.txt\nhttps://alice:secret@example.org')
    assert [i['value'] for i in items if i['kind']=='path']==['/home/herizon/notes.txt']
    assert not any(i['kind']=='email' for i in items)


def test_matching_uses_candidate_type_not_an_ambiguous_form_label():
    def trained_contract(head,text,context=''):
        if head=='field_mapper':return dict(label='phone',score=.99)
        return dict(label='match' if context.startswith('Phone number: ') else 'mismatch',score=.99)
    result=suggest_fields(['Telephone'],[citation('Phone: +1-202-555-0142')],trained_contract)
    assert result['fields'][0]['value']=='+1-202-555-0142'


def test_complete_spaced_paths_and_semver_suffixes_are_not_truncated():
    items=extract_candidates('File path: C:\\Program Files\\Acme\\config.ini\nRelease version: 1.2.3-beta.4+build.8')
    assert [x['value'] for x in items if x['kind']=='path']==['C:\\Program Files\\Acme\\config.ini']
    assert [x['value'] for x in items if x['kind']=='version']==['1.2.3-beta.4+build.8']
    assert not any(x['kind']=='path' for x in extract_candidates('Unlabelled C:\\Program Files\\Acme\\config.ini exists.'))


def test_malformed_urls_are_rejected_without_losing_unrelated_fields():
    items=extract_candidates('Website: https://[bad\nLink: https://?q=hello\nOther: https://example.org:99999\nEmail: a@example.org')
    assert not any(x['kind']=='url' for x in items)
    assert [x['value'] for x in items if x['kind']=='email']==['a@example.org']


def test_malformed_qrag_hit_paths_do_not_abort_local_fallback(tmp_path):
    from li.assisted_heads import qrag_citations
    result=qrag_citations('contact',[tmp_path],request=lambda _:dict(hits=[dict(path=42),dict(path=['wrong'])]))
    assert result['citations']==[]
