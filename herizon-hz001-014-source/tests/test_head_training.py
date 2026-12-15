import pytest

from head_training.data import audit, intent_label, normalize, split_for


def test_cross_split_duplicates_are_rejected():
    with pytest.raises(ValueError, match='duplicate'):
        audit([dict(text='Read a file', group='a', split='train'),
               dict(text=' read A file ', group='b', split='test')])


def test_family_is_never_shared_between_splits():
    with pytest.raises(ValueError, match='group'):
        audit([dict(text='first', group='a', split='train'),
               dict(text='second', group='a', split='test')])


def test_unknown_and_mutations_stay_distinct():
    assert intent_label('unrecognized_tool --option') == 'unknown'
    assert intent_label('find . -exec rm {} \\;') == 'mutation'
    assert intent_label('cat file | grep words') == 'search'
    assert intent_label('ps aux') == 'process_inspection'


def test_normalized_group_split_is_stable():
    assert normalize(' A   File\n') == 'a file'
    assert split_for('same-command') == split_for('same-command')


def test_pair_input_cannot_leak_across_splits():
    with pytest.raises(ValueError, match='duplicate'):
        audit([dict(text='q', context='a passage', group='a', split='train'),
               dict(text='Q', context='other passage', group='b', split='test')])


def test_finite_optimization_and_safe_checkpoint_roundtrip(tmp_path):
    import torch
    from safetensors.torch import load_file, save_file
    from head_training.compact import CompactHead, encode
    torch.manual_seed(19)
    model = CompactHead(3)
    x = torch.tensor([encode('inspect my files'), encode('unknown request')])
    before = model.embedding.weight.detach().clone()
    optimizer = torch.optim.AdamW(model.parameters(), lr=.01)
    loss = torch.nn.functional.cross_entropy(model(x), torch.tensor([0, 2]))
    assert torch.isfinite(loss)
    loss.backward(); optimizer.step()
    assert not torch.equal(before, model.embedding.weight)
    model.eval()
    save_file(model.state_dict(), str(tmp_path/'model.safetensors'))
    restored = CompactHead(3)
    restored.load_state_dict(load_file(str(tmp_path/'model.safetensors')))
    restored.eval()
    assert torch.equal(model(x), restored(x))


def test_pair_head_and_hash_encoding_are_bounded():
    import torch
    from head_training.compact import CompactHead, encode, lexical_features
    assert encode('READ notes.txt') == encode('read notes.txt')
    assert len(encode('word '*10000)) == 96
    model = CompactHead(2, pair=True)
    logits = model(torch.tensor([encode('what kernel')]), torch.tensor([encode('Linux kernel')]),
                   torch.tensor([lexical_features('what kernel','Linux kernel')]))
    assert logits.shape == (1, 2)
    assert torch.isfinite(logits).all()


def test_answer_only_loss_and_prompt_bound():
    from head_training.grounded import answer_example
    class Tokenizer:
        eos_token_id=2
        def encode(self, text, add_special_tokens=False):
            return list(text.encode())
    row=dict(text='What is the kernel?',context='Linux kernel 6.12',answer='6.12')
    result=answer_example(Tokenizer(),row,128)
    assert len(result['input_ids'])<=128
    assert len(result['labels'])==len(result['input_ids'])
    assert result['labels'][-1]==2
    assert all(v==-100 for v in result['labels'][:-5])
    assert result['labels'][-5:-1]==list(b'6.12')


def test_cloud_bundle_secret_scan_and_truthful_completion(tmp_path):
    from head_training.cloud import scan_bundle, training_state
    (tmp_path/'script.py').write_text('print("public code")')
    scan_bundle(tmp_path)
    (tmp_path/'bad.txt').write_text('hf_'+'x'*32)
    with pytest.raises(ValueError,match='secret'):
        scan_bundle(tmp_path)
    assert training_state('complete',None)=='completed_without_training_receipt'
    assert training_state('running',None)=='running_unverified_optimization'
    assert training_state('complete',{'state':'completed','optimizer_steps':17})=='trained'
    assert training_state('error',{'state':'completed','optimizer_steps':17})=='cloud_error'


def test_cloud_rejects_unattached_dataset_metadata():
    from head_training.cloud import verify_attachment
    with pytest.raises(ValueError,match='attached'):
        verify_attachment({'dataset_sources':[]},'owner/dataset')
    verify_attachment({'dataset_sources':['owner/dataset']},'owner/dataset')


def test_inference_refuses_checkpoint_hash_mismatch(tmp_path):
    import json
    from head_training.infer import load_candidate
    (tmp_path/'model.safetensors').write_bytes(b'corrupt data')
    (tmp_path/'RESULT.json').write_text(json.dumps({'state':'completed','optimizer_steps':1,'checkpoint_sha256':'bad'}))
    with pytest.raises(ValueError,match='digest'):
        load_candidate(tmp_path)


def test_no_steps_cannot_be_completed_training():
    from head_training.grounded import require_optimization
    with pytest.raises(RuntimeError,match='optimizer'):
        require_optimization(0)
    require_optimization(1)


def test_live_log_parser_observes_real_optimizer_steps():
    import json
    from head_training.status import log_observation
    log=json.dumps([{'stream_name':'stdout','data':'TRAINING {"state":"training","optimizer_steps":10}\n'},
                    {'stream_name':'stdout','data':'TRAINING {"state":"training","optimizer_steps":20}\n'}])
    assert log_observation(log)['optimizer_steps']==20
    assert log_observation('a GPU flag alone is not training') is None


def test_evaluation_prompt_never_uses_gold_answer_length_or_position():
    from head_training.grounded import answer_example
    class Tokenizer:
        eos_token_id=2
        def encode(self,text,add_special_tokens=False):return list(text.encode())
    row=dict(text='Which word?',context='beginning '+'x '*250+' hidden answer at the end',answer='beginning')
    first=answer_example(Tokenizer(),row,256)
    second=answer_example(Tokenizer(),dict(row,answer='hidden answer at the end'),256)
    assert first['prompt']==second['prompt']
    assert len(first['prompt'])<=191


def test_candidate_label_config_is_bound_to_receipt(tmp_path):
    import json,hashlib
    from head_training.infer import load_candidate
    content=b'weights';(tmp_path/'model.safetensors').write_bytes(content)
    config=json.dumps({'labels':['read','mutation']});(tmp_path/'config.json').write_text(config)
    (tmp_path/'RESULT.json').write_text(json.dumps({'state':'completed','optimizer_steps':1,
        'checkpoint_sha256':hashlib.sha256(content).hexdigest(),'config_sha256':hashlib.sha256(config.encode()).hexdigest()}))
    (tmp_path/'config.json').write_text(json.dumps({'labels':['mutation','read']}))
    with pytest.raises(ValueError,match='config'):
        load_candidate(tmp_path)


def test_interrupted_checkpoint_does_not_replace_complete_snapshot(tmp_path):
    import json
    from head_training.grounded import publish_checkpoint
    first=publish_checkpoint(tmp_path,'last',lambda p:(p/'weights').write_text('complete'))
    pointer=(tmp_path/'LAST_CHECKPOINT.json').read_text()
    def interrupted(path):
        (path/'weights').write_text('partial');raise RuntimeError('injected interruption')
    with pytest.raises(RuntimeError,match='interruption'):
        publish_checkpoint(tmp_path,'last',interrupted)
    assert (tmp_path/'LAST_CHECKPOINT.json').read_text()==pointer
    assert (first/'weights').read_text()=='complete'
    assert json.loads(pointer)['files']['weights']


def test_selected_baseline_is_not_a_trained_artifact():
    from head_training.grounded import selected_artifact_state
    assert selected_artifact_state(10,0)=='completed_baseline_selected'
    assert selected_artifact_state(10,7)=='completed'
