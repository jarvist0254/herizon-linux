"""Bounded local CUDA training, independent validation and test receipts."""
import os
os.environ.setdefault('CUBLAS_WORKSPACE_CONFIG', ':4096:8')
import argparse
import hashlib
import json
import random
import time
from pathlib import Path

import numpy as np
import torch
from safetensors.torch import load_file, save_file
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix, f1_score, roc_auc_score

from .compact import CompactHead, encode, lexical_features
from .data import SPLITS, audit, load_rows, write_json
from .grounded import publish_checkpoint


def qualification(root):
    if not torch.cuda.is_available():
        raise RuntimeError('CUDA unavailable: local GPU training not started')
    torch.manual_seed(19); torch.cuda.reset_peak_memory_stats()
    model=CompactHead(3).cuda(); opt=torch.optim.AdamW(model.parameters(),lr=.01)
    ids=torch.tensor([encode('inspect the system'),encode('find the missing file')],device='cuda')
    before=model.embedding.weight.detach().clone()
    loss=torch.nn.functional.cross_entropy(model(ids),torch.tensor([0,1],device='cuda'))
    loss.backward(); opt.step(); torch.cuda.synchronize()
    updated=not torch.equal(before,model.embedding.weight)
    if not updated or not torch.isfinite(loss):
        raise RuntimeError('GPU optimizer qualification failed')
    model.eval(); predicted=model(ids).detach()
    checkpoint=root/'qualification.safetensors'
    save_file({k:v.detach().cpu().contiguous() for k,v in model.state_dict().items()},str(checkpoint))
    restored=CompactHead(3).cuda(); restored.load_state_dict(load_file(str(checkpoint))); restored.eval()
    equal=torch.equal(predicted,restored(ids))
    if not equal:
        raise RuntimeError('GPU checkpoint roundtrip failed')
    result=dict(device=torch.cuda.get_device_name(),capability=list(torch.cuda.get_device_capability()),
                torch=torch.__version__,cuda=torch.version.cuda,architectures=torch.cuda.get_arch_list(),
                forward_backward_optimizer=True,finite_loss=float(loss.detach()),checkpoint_roundtrip=equal,
                peak_allocated_mib=torch.cuda.max_memory_allocated()/2**20)
    write_json(root/'GPU_QUALIFICATION.json',result)
    print('GPU_QUALIFIED',json.dumps(result),flush=True)
    del model,restored,opt,ids,before,predicted; torch.cuda.empty_cache()


def prepare(rows, labels, pair):
    targets=torch.tensor([labels.index(r['label']) for r in rows],device='cuda')
    ids=torch.tensor([encode(r['text']) for r in rows],device='cuda')
    context=torch.tensor([encode(r['context']) for r in rows],device='cuda') if pair else None
    lexical=torch.tensor([lexical_features(r['text'],r['context']) for r in rows],device='cuda') if pair else None
    return ids,context,lexical,targets


def forward(model, data, indices):
    ids,context,lexical,_=data
    return model(ids[indices],context[indices] if context is not None else None,
                 lexical[indices] if lexical is not None else None)


@torch.no_grad()
def evaluate(model, data, labels):
    model.eval(); batches=[]
    for start in range(0,len(data[0]),512):
        idx=torch.arange(start,min(start+512,len(data[0])),device='cuda')
        batches.append(forward(model,data,idx).softmax(-1).cpu().numpy())
    probs=np.concatenate(batches); expected=data[3].cpu().numpy(); prediction=probs.argmax(-1)
    result=dict(accuracy=float(accuracy_score(expected,prediction)),macro_f1=float(f1_score(expected,prediction,average='macro',zero_division=0)),
                confusion_matrix=confusion_matrix(expected,prediction,labels=range(len(labels))).tolist(),
                classes=classification_report(expected,prediction,labels=range(len(labels)),target_names=labels,output_dict=True,zero_division=0))
    if len(labels)==2:
        result['roc_auc']=float(roc_auc_score(expected,probs[:,1]))
    return result


def train_head(root,name,epochs):
    torch.manual_seed(20261003); random.seed(20261003); np.random.seed(20261003)
    path=root/'data'/f'{name}.jsonl'; data_hash=hashlib.sha256(path.read_bytes()).hexdigest()
    rows=load_rows(path); split_receipt=audit(rows); labels=sorted({r['label'] for r in rows})
    pair=name=='relevance'; splits={s:[r for r in rows if r['split']==s] for s in SPLITS}
    if any(not r for r in splits.values()):
        raise ValueError('empty train/validation/test split')
    tensors={s:prepare(r,labels,pair) for s,r in splits.items()}
    model=CompactHead(len(labels),pair=pair).cuda()
    optimizer=torch.optim.AdamW(model.parameters(),lr=.003,weight_decay=.01)
    counts=torch.bincount(tensors['train'][3],minlength=len(labels)).float()
    if (counts==0).any():
        raise ValueError('a label has no training examples')
    weights=(counts.sum()/counts).sqrt(); weights=(weights/weights.mean()).clamp(.25,4)
    criterion=torch.nn.CrossEntropyLoss(weight=weights)
    output=root/'models'/name; output.mkdir(parents=True,exist_ok=True)
    config=dict(name=name,labels=labels,pair=pair,buckets=16384,dimension=64,tokens=96,
                parameters=sum(p.numel() for p in model.parameters()),data_sha256=data_hash,
                training_only_advisory=True,seed=20261003,optimizer='AdamW',learning_rate=.003,
                batch_size=256,max_epochs=epochs,early_stopping_patience=3,
                source_sha256={n:hashlib.sha256((Path(__file__).parent/n).read_bytes()).hexdigest() for n in ('compact.py','train.py','data.py')})
    write_json(output/'config.json',config)
    best=-1; stale=0; history=[]; steps=0; began=time.time(); torch.cuda.reset_peak_memory_stats()
    for epoch in range(epochs):
        model.train(); order=torch.randperm(len(tensors['train'][0]),device='cuda'); total=0; n=0
        for start in range(0,len(order),256):
            idx=order[start:start+256]; optimizer.zero_grad(set_to_none=True)
            loss=criterion(forward(model,tensors['train'],idx),tensors['train'][3][idx])
            if not torch.isfinite(loss):
                raise RuntimeError('non-finite training loss')
            loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(),1.0); optimizer.step()
            total+=float(loss.detach())*len(idx); n+=len(idx); steps+=1
        validation=evaluate(model,tensors['validation'],labels)
        record=dict(head=name,epoch=epoch+1,steps=steps,training_loss=total/n,
                    validation_macro_f1=validation['macro_f1'],seconds=time.time()-began)
        history.append(record); print(json.dumps(record),flush=True)
        def writer(directory):
            torch.save(dict(model=model.state_dict(),optimizer=optimizer.state_dict(),epoch=epoch+1,
                            steps=steps,torch_rng=torch.get_rng_state(),cuda_rng=torch.cuda.get_rng_state_all(),
                            python_rng=random.getstate(),history=history,config=config),directory/'training-state.pt')
        publish_checkpoint(output,'last',writer)
        if validation['macro_f1']>best+1e-5:
            best=validation['macro_f1']; best_epoch=epoch+1; stale=0
            def writer(directory):
                save_file({k:v.detach().cpu().contiguous() for k,v in model.state_dict().items()},str(directory/'model.safetensors'))
            best_directory=publish_checkpoint(output,'best',writer)
        else:
            stale+=1
        write_json(output/'progress.json',dict(state='running',**record,best_validation_macro_f1=best))
        if stale>=3:
            break
    model.load_state_dict(load_file(str(best_directory/'model.safetensors')))
    # Inference export also uses atomic file replacement.
    import shutil
    shutil.copy2(best_directory/'model.safetensors',output/'model.safetensors.tmp')
    (output/'model.safetensors.tmp').replace(output/'model.safetensors')
    validation=evaluate(model,tensors['validation'],labels); test=evaluate(model,tensors['test'],labels)
    majority=int(counts.argmax()); y=tensors['test'][3].cpu().numpy()
    baselines={'majority_accuracy':float((y==majority).mean()),'majority_macro_f1':float(f1_score(y,np.full_like(y,majority),average='macro',zero_division=0))}
    if pair:
        val_overlap=np.array([lexical_features(r['text'],r['context'])[0] for r in splits['validation']])
        val_y=tensors['validation'][3].cpu().numpy()
        thresholds=np.linspace(0,1,101)
        threshold=max(thresholds,key=lambda t:f1_score(val_y,(val_overlap>=t).astype(int),average='macro',zero_division=0))
        overlap=np.array([lexical_features(r['text'],r['context'])[0] for r in splits['test']])
        baselines.update(lexical_threshold=float(threshold),lexical_accuracy=float(accuracy_score(y,overlap>=threshold)),
                         lexical_macro_f1=float(f1_score(y,overlap>=threshold,average='macro',zero_division=0)),lexical_roc_auc=float(roc_auc_score(y,overlap)))
    if hashlib.sha256(path.read_bytes()).hexdigest()!=data_hash:
        raise RuntimeError('dataset changed during training')
    result=dict(state='completed',head=name,optimizer_steps=steps,best_epoch=best_epoch,history=history,
                validation=validation,test=test,baselines=baselines,split_receipt=split_receipt,
                parameters=config['parameters'],seconds=time.time()-began,peak_allocated_mib=torch.cuda.max_memory_allocated()/2**20,
                checkpoint_sha256=hashlib.sha256((output/'model.safetensors').read_bytes()).hexdigest(),
                config_sha256=hashlib.sha256((output/'config.json').read_bytes()).hexdigest(),
                promotion='research_candidate_only')
    write_json(output/'RESULT.json',result); write_json(output/'progress.json',dict(state='completed',steps=steps))
    print('HEAD_COMPLETED',json.dumps({k:result[k] for k in ('head','optimizer_steps','parameters','seconds','peak_allocated_mib')}),flush=True)
    del model,optimizer,tensors; torch.cuda.empty_cache()
    return result


def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);p.add_argument('--epochs',type=int,default=12)
    args=p.parse_args()
    if not 1<=args.epochs<=12:
        raise ValueError('epochs must be 1..12')
    root=args.root.resolve();torch.set_num_threads(4)
    write_json(root/'LOCAL_STATE.json',dict(state='starting',pid=os.getpid(),started_at=time.time()))
    try:
        qualification(root)
        results=[train_head(root,n,args.epochs) for n in ('intent','error','relevance')]
        write_json(root/'LOCAL_STATE.json',dict(state='completed',pid=os.getpid(),heads=[r['head'] for r in results]))
    except Exception as e:
        write_json(root/'LOCAL_STATE.json',dict(state='failed',pid=os.getpid(),error=type(e).__name__+': '+str(e)))
        raise


if __name__=='__main__':
    main()
