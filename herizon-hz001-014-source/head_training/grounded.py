"""Standalone, bounded evidence-answer fine-tuning script for private Kaggle."""
import argparse
import hashlib
import json
import math
import os
import random
import re
import time
import uuid
from pathlib import Path

MODEL_ID='HuggingFaceTB/SmolLM2-135M-Instruct'
MODEL_REV='12fd25f77366fa6b3b4b768ec3050bf629380bac'
ABSTAIN='The supplied evidence does not answer this question.'


def write_json(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value,indent=2,ensure_ascii=False),encoding='utf-8');temp.replace(path)


def answer_example(tokenizer,row,max_length=384):
    answer=tokenizer.encode(row['answer'],add_special_tokens=False)[:64]+[tokenizer.eos_token_id]
    prefix=tokenizer.encode('Answer using only the evidence. If unsupported, say: '+ABSTAIN+'\nEvidence:\n',add_special_tokens=False)
    suffix=tokenizer.encode('\nQuestion: '+row['text']+'\nAnswer:',add_special_tokens=False)
    # For tiny unit-test tokenizers preserve the question/answer contract too.
    # Fixed budget shared by training/evaluation/generation. Gold answer length
    # and position cannot affect the inference prompt.
    prompt_budget=max_length-65
    if len(prefix)+len(suffix)>prompt_budget:
        prefix=prefix[:max(0,prompt_budget-len(suffix))]
        suffix=suffix[-prompt_budget:]
    available=prompt_budget-len(prefix)-len(suffix)
    context=tokenizer.encode(row['context'],add_special_tokens=False)
    context=context[:available]
    prompt=prefix+context+suffix
    return {'input_ids':prompt+answer,'labels':[-100]*len(prompt)+answer,'prompt':prompt}


def normalize_answer(text):
    return ' '.join(re.sub(r'\b(a|an|the)\b',' ',re.sub(r'[^\w\s]',' ',text.casefold())).split())


def answer_f1(prediction,expected):
    from collections import Counter
    p,e=normalize_answer(prediction).split(),normalize_answer(expected).split()
    if not p or not e:
        return float(p==e)
    same=sum((Counter(p)&Counter(e)).values())
    if not same:
        return 0.0
    precision,recall=same/len(p),same/len(e)
    return 2*precision*recall/(precision+recall)


def require_optimization(steps):
    if steps<1:
        raise RuntimeError('no optimizer steps completed; no trained head can be reported')


def selected_artifact_state(steps,best_step):
    require_optimization(steps)
    return 'completed' if best_step>0 else 'completed_baseline_selected'


def publish_checkpoint(output,kind,writer):
    """Publish complete components together; current and previous remain valid."""
    output=Path(output).resolve();base=output/'checkpoints';base.mkdir(parents=True,exist_ok=True)
    pointer=output/(kind.upper()+'_CHECKPOINT.json')
    old=json.loads(pointer.read_text()) if pointer.exists() else {}
    directory=base/(kind+'-'+uuid.uuid4().hex);directory.mkdir()
    writer(directory)  # Any exception leaves the last completed pointer unchanged.
    files={str(p.relative_to(directory)):hashlib.sha256(p.read_bytes()).hexdigest()
           for p in directory.rglob('*') if p.is_file()}
    if not files:raise RuntimeError('empty checkpoint cannot be published')
    write_json(directory/'SNAPSHOT.json',dict(owner='herizon-training-v1',files=files))
    write_json(pointer,dict(directory=str(directory.relative_to(output)),files=files,
                            previous_directory=old.get('directory')))
    # Retain two completed snapshots per kind. Only our own older marked snapshot
    # may be removed, after the new pointer is durably published.
    older=old.get('previous_directory')
    if older:
        target=(output/older).resolve()
        marker=target/'SNAPSHOT.json'
        if target.parent==base.resolve() and target.name.startswith(kind+'-') and marker.is_file():
            if json.loads(marker.read_text()).get('owner')=='herizon-training-v1':
                import shutil
                try:shutil.rmtree(target)
                except OSError as exc:print('CHECKPOINT_RETENTION_WARNING',str(exc),flush=True)
    return directory


def validate_training_args(args):
    if not 1<=args.max_steps<=5000 or not 1<=args.max_seconds<=6900 or not 1<=args.batch_size<=128 or not 1<=args.accumulation<=8:
        raise ValueError('training bounds exceeded')
    if not 128<=args.max_length<=384 or args.evaluate_every<1 or not 1<=args.epochs<=32:
        raise ValueError('invalid context/evaluation/epoch bound')
    if args.reserve_mib<768 or not 0<args.learning_rate<=.0002:
        raise ValueError('invalid GPU reserve or learning rate')


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--data',type=Path);p.add_argument('--output',type=Path,default=Path('/kaggle/working/grounded-head'))
    p.add_argument('--max-steps',type=int,default=1000);p.add_argument('--max-seconds',type=int,default=6900)
    p.add_argument('--batch-size',type=int,default=8);p.add_argument('--accumulation',type=int,default=2)
    p.add_argument('--evaluate-every',type=int,default=100);p.add_argument('--max-length',type=int,default=384)
    p.add_argument('--epochs',type=int,default=1);p.add_argument('--auto-batch',action='store_true')
    p.add_argument('--reserve-mib',type=int,default=1024);p.add_argument('--learning-rate',type=float,default=2e-5)
    args=p.parse_args()
    validate_training_args(args)
    output=args.output.resolve();output.mkdir(parents=True,exist_ok=True)
    data=args.data
    if data is None:
        matches=list(Path('/kaggle/input').rglob('grounded.jsonl'))
        print('CURATED_DATA_PATHS',json.dumps([str(p) for p in matches]),flush=True)
        if len(matches)!=1:
            raise ValueError('expected exactly one curated grounded.jsonl dataset')
        data=matches[0]
    import torch
    from transformers import AutoTokenizer,AutoModelForCausalLM
    torch.set_num_threads(4);random.seed(20261003);torch.manual_seed(20261003)
    import subprocess,shutil
    diagnostics=dict(torch=torch.__version__,cuda_runtime=torch.version.cuda,visible_gpu_count=torch.cuda.device_count())
    if shutil.which('nvidia-smi'):
        probe=subprocess.run(['nvidia-smi','--query-gpu=name,driver_version,memory.total','--format=csv'],
                             capture_output=True,text=True,timeout=15)
        diagnostics['nvidia_smi']=probe.stdout[:2000];diagnostics['nvidia_smi_returncode']=probe.returncode
    print('DEVICE_DIAGNOSTICS',json.dumps(diagnostics),flush=True)
    if not torch.cuda.is_available():
        raise RuntimeError('GPU required: refusing an accidental CPU cloud run')
    began=time.time(); steps=0
    data_hash=hashlib.sha256(data.read_bytes()).hexdigest()
    write_json(output/'STATE.json',dict(state='loading',pid=os.getpid(),data_sha256=data_hash,started_at=began))
    try:
        rows=[json.loads(line) for line in data.read_text(encoding='utf-8').splitlines() if line.strip()]
        tokenizer=AutoTokenizer.from_pretrained(MODEL_ID,revision=MODEL_REV,trust_remote_code=False)
        tokenizer.pad_token=tokenizer.eos_token
        model=AutoModelForCausalLM.from_pretrained(MODEL_ID,revision=MODEL_REV,trust_remote_code=False,
                                                  torch_dtype=torch.float32,attn_implementation='sdpa').cuda()
        model.config.use_cache=False
        dtype=torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        scaler=torch.amp.GradScaler('cuda',enabled=dtype==torch.float16)
        optimizer=torch.optim.AdamW(model.parameters(),lr=args.learning_rate,weight_decay=.01)
        splits={s:[r for r in rows if r['split']==s] for s in ('train','validation','test')}
        for s in splits: random.shuffle(splits[s])
        training=splits['train'][:16000]
        val=splits['validation'][:128]; test=splits['test'][:256]
        encoded=[answer_example(tokenizer,r,args.max_length) for r in training]
        val_encoded=[answer_example(tokenizer,r,args.max_length) for r in val]
        def batch(examples):
            n=max(len(r['input_ids']) for r in examples)
            ids=torch.tensor([r['input_ids']+[tokenizer.pad_token_id]*(n-len(r['input_ids'])) for r in examples],device='cuda')
            labels=torch.tensor([r['labels']+[-100]*(n-len(r['labels'])) for r in examples],device='cuda')
            attention=torch.tensor([[1]*len(r['input_ids'])+[0]*(n-len(r['input_ids'])) for r in examples],device='cuda')
            return dict(input_ids=ids,attention_mask=attention,labels=labels)
        capacity=None
        if args.auto_batch:
            from head_training.capacity import select_batch
            initial={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
            longest=sorted(encoded,key=lambda r:len(r['input_ids']),reverse=True)
            free,total=torch.cuda.mem_get_info()
            available=free/2**20+torch.cuda.memory_allocated()/2**20
            def probe(size):
                loss=None;inputs=None
                model.train();torch.cuda.reset_peak_memory_stats()
                try:
                    inputs=batch([longest[i%len(longest)] for i in range(size)])
                    with torch.autocast('cuda',dtype=dtype):loss=model(**inputs).loss
                    loss.backward();torch.nn.utils.clip_grad_norm_(model.parameters(),1.0);optimizer.step();torch.cuda.synchronize()
                    return torch.cuda.max_memory_allocated()/2**20
                finally:
                    loss=inputs=None;optimizer.zero_grad(set_to_none=True);optimizer.state.clear()
                    model.load_state_dict(initial)
                    import gc
                    gc.collect();torch.cuda.empty_cache()
            capacity=select_batch(probe,available,args.reserve_mib,maximum=128)
            args.batch_size=capacity['batch_size'];del initial
            optimizer=torch.optim.AdamW(model.parameters(),lr=args.learning_rate,weight_decay=.01)
            write_json(output/'GPU_CAPACITY.json',capacity)
            print('REAL_BATCH_CAPACITY',json.dumps(capacity),flush=True)
        torch.cuda.reset_peak_memory_stats()
        @torch.no_grad()
        def validation_loss():
            model.eval();total=0;tokens=0
            for start in range(0,len(val_encoded),args.batch_size):
                inputs=batch(val_encoded[start:start+args.batch_size]);count=int((inputs['labels'][:,1:]!=-100).sum())
                with torch.autocast('cuda',dtype=dtype): loss=model(**inputs).loss
                total+=float(loss)*count;tokens+=count
            return total/max(1,tokens)
        config=dict(model=MODEL_ID,revision=MODEL_REV,parameters=sum(p.numel() for p in model.parameters()),
                    device=torch.cuda.get_device_name(),gpu_count=torch.cuda.device_count(),torch=torch.__version__,
                    cuda=torch.version.cuda,dtype=str(dtype),data_sha256=data_hash,seed=20261003,
                    max_steps=args.max_steps,optimization_loop_budget_seconds=args.max_seconds,batch_size=args.batch_size,accumulation=args.accumulation,
                    max_length=args.max_length,training_rows=len(training),validation_rows=len(val),test_rows=len(test),
                    epochs=args.epochs,capacity=capacity,optimizer='AdamW',learning_rate=args.learning_rate,
                    advisory_only=True,script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
        write_json(output/'CONFIG.json',config)
        before=validation_loss();best=before;best_step=0;history=[];stale=0;grad_norm=None
        def save_best():
            def writer(directory):
                model.save_pretrained(directory,safe_serialization=True);tokenizer.save_pretrained(directory)
            return publish_checkpoint(output,'best',writer)
        best_directory=save_best()
        print('BASELINE',json.dumps(dict(validation_answer_nll=before,**config)),flush=True)
        model.train();optimizer.zero_grad(set_to_none=True);loss_total=0;micro=0
        def save_last():
            def writer(directory):
                model.save_pretrained(directory,safe_serialization=True);tokenizer.save_pretrained(directory)
                torch.save(dict(optimizer=optimizer.state_dict(),scaler=scaler.state_dict(),steps=steps,
                                torch_rng=torch.get_rng_state(),cuda_rng=torch.cuda.get_rng_state_all(),python_rng=random.getstate(),
                                config=config,history=history),directory/'training-state.pt')
            return publish_checkpoint(output,'last',writer)
        repeated=[]
        for epoch in range(args.epochs):
            one=list(encoded);random.shuffle(one);repeated.extend(one)
        for start in range(0,len(repeated),args.batch_size):
            if time.time()-began>args.max_seconds or steps>=args.max_steps:
                break
            with torch.autocast('cuda',dtype=dtype):
                loss=model(**batch(repeated[start:start+args.batch_size])).loss/args.accumulation
            if not torch.isfinite(loss): raise RuntimeError('non-finite grounded training loss')
            scaler.scale(loss).backward();loss_total+=float(loss.detach())*args.accumulation;micro+=1
            if micro%args.accumulation:
                continue
            scaler.unscale_(optimizer);grad_norm=float(torch.nn.utils.clip_grad_norm_(model.parameters(),1.0))
            if not math.isfinite(grad_norm): raise RuntimeError('non-finite grounded gradient norm')
            scaler.step(optimizer);scaler.update();optimizer.zero_grad(set_to_none=True);steps+=1
            if torch.cuda.mem_get_info()[0]/2**20<args.reserve_mib:torch.cuda.empty_cache()
            if steps==1 or steps%10==0:
                status=dict(state='training',optimizer_steps=steps,loss=loss_total/micro,gradient_norm=grad_norm,
                            elapsed_seconds=time.time()-began,peak_allocated_mib=torch.cuda.max_memory_allocated()/2**20)
                write_json(output/'STATE.json',status);print('TRAINING',json.dumps(status),flush=True)
            if steps%args.evaluate_every==0:
                val_loss=validation_loss();history.append(dict(step=steps,validation_answer_nll=val_loss))
                if val_loss<best-.001:
                    best=val_loss;best_step=steps;stale=0
                    best_directory=save_best()
                else: stale+=1
                save_last();print('VALIDATION',json.dumps(history[-1]),flush=True);model.train()
                if stale>=3: break
        # Flush an incomplete accumulation group at end with the correct scale.
        if micro%args.accumulation and steps<args.max_steps:
            scaler.unscale_(optimizer)
            factor=args.accumulation/(micro%args.accumulation)
            for parameter in model.parameters():
                if parameter.grad is not None: parameter.grad.mul_(factor)
            grad_norm=float(torch.nn.utils.clip_grad_norm_(model.parameters(),1.0))
            if not math.isfinite(grad_norm): raise RuntimeError('non-finite final gradient norm')
            scaler.step(optimizer);scaler.update();optimizer.zero_grad(set_to_none=True);steps+=1
        require_optimization(steps)
        after=validation_loss()
        if after<best:
            best=after;best_step=steps;best_directory=save_best()
        save_last()
        del model;torch.cuda.empty_cache()
        model=AutoModelForCausalLM.from_pretrained(best_directory,trust_remote_code=False,
                                                  torch_dtype=dtype,attn_implementation='sdpa').cuda();model.eval()
        model.config.use_cache=True
        predictions=[]
        for row in test:
            example=answer_example(tokenizer,row,args.max_length)
            ids=torch.tensor([example['prompt']],device='cuda')
            with torch.no_grad(): generated=model.generate(ids,attention_mask=torch.ones_like(ids),max_new_tokens=64,
                                                           do_sample=False,pad_token_id=tokenizer.pad_token_id)
            answer=tokenizer.decode(generated[0,len(example['prompt']):],skip_special_tokens=True).strip()
            predictions.append(dict(question=row['text'],expected=row['answer'],prediction=answer,
                                    exact_match=float(normalize_answer(answer)==normalize_answer(row['answer'])),
                                    f1=answer_f1(answer,row['answer']),label=row.get('label','unspecified')))
        if hashlib.sha256(data.read_bytes()).hexdigest()!=data_hash: raise RuntimeError('dataset changed during training')
        completion=selected_artifact_state(steps,best_step)
        result=dict(state=completion,optimizer_steps=steps,best_step=best_step,baseline_validation_answer_nll=before,
                    best_validation_answer_nll=best,last_validation_answer_nll=after,history=history,
                    test_rows=len(predictions),test_exact_match=sum(r['exact_match'] for r in predictions)/max(1,len(predictions)),
                    test_answer_f1=sum(r['f1'] for r in predictions)/max(1,len(predictions)),
                    test_gate_pass=sum(r['exact_match'] for r in predictions)/max(1,len(predictions))>.90,
                    elapsed_seconds=time.time()-began,peak_allocated_mib=torch.cuda.max_memory_allocated()/2**20,
                    selected_checkpoint=str(best_directory.relative_to(output)),
                    artifact_sha256=hashlib.sha256((best_directory/'model.safetensors').read_bytes()).hexdigest(),
                    config_sha256=hashlib.sha256((output/'CONFIG.json').read_bytes()).hexdigest(),
                    promotion='research_candidate_only' if best_step>0 else 'untrained_baseline_selected')
        write_json(output/'PREDICTIONS.json',predictions);write_json(output/'RESULT.json',result);write_json(output/'STATE.json',result)
        print('COMPLETED',json.dumps(result),flush=True)
    except Exception as exc:
        write_json(output/'STATE.json',dict(state='failed',optimizer_steps=steps,error=type(exc).__name__+': '+str(exc),elapsed_seconds=time.time()-began))
        raise


if __name__=='__main__':
    main()
