"""Shared pretrained encoder with twelve independently learned advisory heads."""
import os
os.environ.setdefault('CUBLAS_WORKSPACE_CONFIG', ':4096:8')
import argparse
import gc
import hashlib
import json
import random
import time
from pathlib import Path

import torch
from safetensors.torch import load_file, save_file
from sklearn.metrics import accuracy_score, f1_score, confusion_matrix, classification_report
from transformers import AutoModel, AutoTokenizer, AutoConfig

from .capacity import select_batch
from .data import load_rows, write_json
from .grounded import publish_checkpoint
from .os_data import audit_expansion, gates_pass

BASE = 'sentence-transformers/all-MiniLM-L6-v2'
REVISION = '1110a243fdf4706b3f48f1d95db1a4f5529b4d41'


class SemanticHeads(torch.nn.Module):
    def __init__(self, labels, encoder_config=None):
        super().__init__()
        self.encoder = (AutoModel.from_config(encoder_config,trust_remote_code=False,attn_implementation='sdpa')
                        if encoder_config is not None else
                        AutoModel.from_pretrained(BASE, revision=REVISION, trust_remote_code=False,attn_implementation='sdpa'))
        self.labels = labels
        self.names = sorted(labels)
        self.outputs = torch.nn.ModuleDict({name: torch.nn.Linear(self.encoder.config.hidden_size, len(labels[name]))
                                           for name in self.names})

    def forward(self, input_ids, attention_mask, head_ids, token_type_ids=None):
        output = self.encoder(input_ids=input_ids, attention_mask=attention_mask,
                              token_type_ids=token_type_ids).last_hidden_state
        mask = attention_mask.unsqueeze(-1)
        pooled = (output * mask).sum(1) / mask.sum(1).clamp(min=1)
        logits = pooled.new_full((len(pooled), max(map(len, self.labels.values()))), -10000)
        for i, name in enumerate(self.names):
            selected = head_ids == i
            if selected.any():
                logits[selected, :len(self.labels[name])] = self.outputs[name](pooled[selected]).to(logits.dtype)
        return logits


def encode_rows(tokenizer, rows, labels, length):
    names = sorted(labels)
    encoded = tokenizer([r['text'] for r in rows], [r.get('context', '') for r in rows],
                        padding='max_length', truncation=True, max_length=length, return_tensors='pt')
    encoded['head_ids'] = torch.tensor([names.index(r['head']) for r in rows])
    expected = torch.tensor([labels[r['head']].index(r['label']) for r in rows])
    return encoded, expected


def take(data, indices):
    return {k: v[indices].cuda(non_blocking=True) for k, v in data.items()}


@torch.no_grad()
def evaluate(model, data, expected, rows, labels, batch_size=256):
    model.eval(); predictions = []
    for start in range(0, len(expected), batch_size):
        indices = torch.arange(start, min(start + batch_size, len(expected)))
        with torch.autocast('cuda', dtype=torch.bfloat16):
            predictions.extend(model(**take(data, indices)).argmax(-1).cpu().tolist())
    results = {}
    for name in sorted(labels):
        indices = [i for i, row in enumerate(rows) if row['head'] == name]
        actual = [int(expected[i]) for i in indices]; predicted = [predictions[i] for i in indices]
        vocabulary = labels[name]
        report = classification_report(actual, predicted, labels=list(range(len(vocabulary))),
                                       target_names=vocabulary, zero_division=0, output_dict=True)
        results[name] = dict(accuracy=float(accuracy_score(actual, predicted)),
                             macro_f1=float(f1_score(actual, predicted, labels=list(range(len(vocabulary))),
                                                      average='macro', zero_division=0)),
                             rows=len(indices), independent_families=len({rows[i]['group'] for i in indices}),
                             confusion_matrix=confusion_matrix(actual, predicted, labels=list(range(len(vocabulary)))).tolist(),
                             classes=report)
    return results


def train(args):
    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise RuntimeError('qualified BF16 CUDA GPU required')
    torch.set_num_threads(4); torch.manual_seed(20261004); random.seed(20261004)
    output = args.output.resolve(); output.mkdir(parents=True, exist_ok=True)
    rows = load_rows(args.data); audit = audit_expansion(rows)
    labels = {name: sorted({r['label'] for r in rows if r['head'] == name}) for name in sorted({r['head'] for r in rows})}
    data_hash = hashlib.sha256(args.data.read_bytes()).hexdigest()
    tokenizer = AutoTokenizer.from_pretrained(BASE, revision=REVISION, trust_remote_code=False)
    splits = {s: [r for r in rows if r['split'] == s] for s in ('train', 'validation', 'test')}
    tensors = {s: encode_rows(tokenizer, r, labels, args.length) for s, r in splits.items()}
    model = SemanticHeads(labels).cuda()
    if args.resume:
        pointer = json.loads((args.resume / 'BEST_CHECKPOINT.json').read_text())
        model.load_state_dict(load_file(str(args.resume / pointer['directory'] / 'model.safetensors')))
    initial = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
    def optimizer():
        return torch.optim.AdamW([dict(params=model.encoder.parameters(), lr=args.learning_rate),
                                  dict(params=model.outputs.parameters(), lr=.001)], weight_decay=.01)
    opt = optimizer()
    training, targets = tensors['train']
    # Probe the longest real examples, cycling only if a candidate batch exceeds
    # the dataset. Same BF16, sequence length, model, loss and AdamW as training.
    longest = training['attention_mask'].sum(-1).argsort(descending=True)
    baseline_free, total = torch.cuda.mem_get_info()
    available = baseline_free / 2**20 + torch.cuda.memory_allocated() / 2**20
    def probe(batch_size):
        inputs = loss = logits = None
        model.train(); torch.cuda.reset_peak_memory_stats()
        try:
            indices = longest[torch.arange(batch_size) % len(longest)]
            inputs = take(training, indices)
            with torch.autocast('cuda', dtype=torch.bfloat16):
                logits = model(**inputs)
                loss = torch.nn.functional.cross_entropy(logits, targets[indices].cuda())
            loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(),1); opt.step(); torch.cuda.synchronize()
            return torch.cuda.max_memory_allocated() / 2**20
        finally:
            inputs = loss = logits = None
            opt.zero_grad(set_to_none=True); opt.state.clear()
            model.load_state_dict(initial)
            gc.collect(); torch.cuda.empty_cache()
    capacity = select_batch(probe, available_mib=available, reserve_mib=args.reserve_mib, maximum=2048)
    batch_size = capacity['batch_size']; del initial
    opt = optimizer(); torch.cuda.reset_peak_memory_stats()
    config = dict(base=BASE, revision=REVISION, labels=labels, length=args.length, seed=20261004,
                  parameters=sum(p.numel() for p in model.parameters()),
                  output_parameters={k: sum(p.numel() for p in v.parameters()) for k, v in model.outputs.items()},
                  data_sha256=data_hash, batch_size=batch_size, capacity=capacity,
                  device=torch.cuda.get_device_name(), torch=torch.__version__, cuda=torch.version.cuda,
                  precision='BF16 mixed precision with FP32 optimizer', learning_rate=args.learning_rate,
                  sampling='inverse class frequency within each task, replacement',
                  epochs=args.epochs, advisory_only=True,
                  source_sha256={n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest()
                                 for n in ['semantic.py', 'os_data.py', 'capacity.py']})
    write_json(output / 'config.json', config)
    tokenizer.save_pretrained(output / 'tokenizer')
    model.encoder.config.save_pretrained(output / 'encoder_config')
    write_json(output / 'GPU_CAPACITY.json', capacity)
    print('REAL_BATCH_CAPACITY', json.dumps(capacity), flush=True)
    best = -1; steps = 0; history = []; started = time.time(); selected = None; all_pass_epochs = 0
    from collections import Counter
    frequencies = Counter((r['head'],r['label']) for r in splits['train'])
    sample_weights = torch.tensor([1/frequencies[(r['head'],r['label'])] for r in splits['train']],dtype=torch.double)
    for epoch in range(args.epochs):
        model.train(); order = torch.multinomial(sample_weights,len(targets),replacement=True); running_loss = 0
        for start in range(0, len(order), batch_size):
            idx = order[start:start + batch_size]; opt.zero_grad(set_to_none=True)
            with torch.autocast('cuda', dtype=torch.bfloat16):
                loss = torch.nn.functional.cross_entropy(model(**take(training, idx)), targets[idx].cuda())
            if not torch.isfinite(loss):
                raise RuntimeError('nonfinite loss')
            loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(), 1); opt.step()
            running_loss += float(loss.detach()) * len(idx); steps += 1
            if torch.cuda.mem_get_info()[0]/2**20 < args.reserve_mib:
                torch.cuda.empty_cache()
        validation = evaluate(model, *tensors['validation'], splits['validation'], labels)
        minimum = min(min(r['accuracy'], r['macro_f1']) for r in validation.values())
        record = dict(epoch=epoch + 1, steps=steps, loss=running_loss / len(targets),
                      validation={n: {k: v[k] for k in ['accuracy', 'macro_f1']} for n, v in validation.items()},
                      minimum_validation_gate=minimum, seconds=time.time()-started,
                      peak_allocated_mib=torch.cuda.max_memory_allocated()/2**20,
                      driver_free_mib=torch.cuda.mem_get_info()[0]/2**20)
        history.append(record); print('EPOCH', json.dumps(record), flush=True)
        if minimum > best + .00001:
            best = minimum
            def writer(directory):
                save_file({k:v.detach().cpu().contiguous() for k,v in model.state_dict().items()},
                          str(directory/'model.safetensors'))
            selected = publish_checkpoint(output, 'best', writer)
        # Preserve resumable optimizer states without overwriting selected weights.
        def last_writer(directory):
            torch.save(dict(model=model.state_dict(), optimizer=opt.state_dict(), steps=steps, epoch=epoch+1),
                       directory/'training-state.pt')
        publish_checkpoint(output, 'last', last_writer)
        write_json(output/'progress.json', dict(state='training', **record))
        all_pass_epochs = all_pass_epochs + 1 if gates_pass(validation) else 0
        if all_pass_epochs >= 2:
            break
    model.load_state_dict(load_file(str(selected/'model.safetensors')))
    validation = evaluate(model, *tensors['validation'], splits['validation'], labels)
    test = evaluate(model, *tensors['test'], splits['test'], labels)
    if hashlib.sha256(args.data.read_bytes()).hexdigest()!=data_hash:
        raise RuntimeError('data changed during optimization')
    result = dict(state='completed', optimizer_steps=steps, validation=validation, test=test,
                  validation_gates_pass=gates_pass(validation), test_gates_pass=gates_pass(test),
                  selected_directory=str(selected), checkpoint_sha256=hashlib.sha256((selected/'model.safetensors').read_bytes()).hexdigest(),
                  config_sha256=hashlib.sha256((output/'config.json').read_bytes()).hexdigest(),
                  audit=audit, history=history, parameters=config['parameters'],
                  seconds=time.time()-started, peak_allocated_mib=torch.cuda.max_memory_allocated()/2**20,
                  promotion='synthetic_development_candidate_only')
    write_json(output/'RESULT.json',result); write_json(output/'progress.json',dict(state='completed',steps=steps))
    export_bundle(output)
    print('HEADS_COMPLETED', json.dumps(dict(steps=steps, test_gates_pass=result['test_gates_pass'],
          test={n:{k:v[k] for k in ['accuracy','macro_f1']} for n,v in test.items()})),flush=True)


def export_bundle(directory):
    """Export trained assets with local tokenizer/config; no base weights needed."""
    directory=Path(directory)
    encoder=directory/'encoder_config'
    if not (encoder/'config.json').is_file():
        AutoConfig.from_pretrained(BASE,revision=REVISION,trust_remote_code=False).save_pretrained(encoder)
    pointer=json.loads((directory/'BEST_CHECKPOINT.json').read_text())
    weight=(directory/pointer['directory']/'model.safetensors').resolve()
    if not weight.is_relative_to((directory/'checkpoints').resolve()):
        raise ValueError('checkpoint path outside owned snapshots')
    assets=[directory/'config.json',directory/'RESULT.json',weight]
    assets.extend(p for folder in ['tokenizer','encoder_config'] for p in (directory/folder).rglob('*') if p.is_file())
    write_json(directory/'INFERENCE_BUNDLE.json',dict(schema='herizon-semantic-bundle-v1',
        files={str(p.relative_to(directory.resolve()) if p.is_absolute() else p.relative_to(directory)):
               hashlib.sha256(p.read_bytes()).hexdigest() for p in assets},
        offline_ready=True))


class Predictor:
    """Hash-bound CPU inference; never loads pickled training state."""
    def __init__(self, directory):
        directory = Path(directory).resolve()
        bundle=json.loads((directory/'INFERENCE_BUNDLE.json').read_text())
        for relative,expected in bundle['files'].items():
            path=(directory/relative).resolve()
            if not path.is_relative_to(directory) or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
                raise ValueError('inference asset digest mismatch')
        result = json.loads((directory/'RESULT.json').read_text())
        config_path = directory/'config.json'
        if hashlib.sha256(config_path.read_bytes()).hexdigest()!=result['config_sha256']:
            raise ValueError('inference configuration digest mismatch')
        self.config = json.loads(config_path.read_text())
        pointer = json.loads((directory/'BEST_CHECKPOINT.json').read_text())
        weight = directory/pointer['directory']/'model.safetensors'
        if not weight.resolve().is_relative_to((directory/'checkpoints').resolve()):
            raise ValueError('inference checkpoint escapes snapshot directory')
        if hashlib.sha256(weight.read_bytes()).hexdigest()!=result['checkpoint_sha256']:
            raise ValueError('inference weight digest mismatch')
        self.tokenizer = AutoTokenizer.from_pretrained(directory/'tokenizer',trust_remote_code=False,local_files_only=True)
        encoder_config=AutoConfig.from_pretrained(directory/'encoder_config',trust_remote_code=False,local_files_only=True)
        self.model = SemanticHeads(self.config['labels'],encoder_config=encoder_config).eval()
        self.model.load_state_dict(load_file(str(weight)))
        torch.set_num_threads(4)

    @torch.no_grad()
    def __call__(self, head, text, context=''):
        if len(text)>4096 or len(context)>262144:
            raise ValueError('inference input bound exceeded')
        names = self.model.names
        inputs = self.tokenizer(text,context,truncation=True,max_length=self.config['length'],return_tensors='pt')
        probabilities = self.model(**inputs,head_ids=torch.tensor([names.index(head)]))[0,:len(self.config['labels'][head])].softmax(-1)
        index=int(probabilities.argmax())
        return dict(label=self.config['labels'][head][index],score=float(probabilities[index]),advisory_only=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--data',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--epochs',type=int,default=20)
    parser.add_argument('--length',type=int,default=96);parser.add_argument('--reserve-mib',type=int,default=1024)
    parser.add_argument('--learning-rate',type=float,default=3e-5);parser.add_argument('--resume',type=Path)
    args=parser.parse_args()
    if not 1<=args.epochs<=100 or not 64<=args.length<=256 or args.reserve_mib<768:
        raise ValueError('training bounds exceeded')
    train(args)
