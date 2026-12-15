"""Bounded private cloud evidence collection, without starting any worker lane."""
import argparse
import json
import time
from pathlib import Path

from .cloud import training_state
from .data import write_json


def log_observation(log):
    try:
        events=json.loads(log)
        content=''.join(e.get('data','') for e in events) if isinstance(events,list) else log
    except (ValueError,TypeError):
        content=log
    last=None
    for line in content.splitlines():
        for tag in ('TRAINING ','COMPLETED '):
            if line.startswith(tag):
                try: last=json.loads(line[len(tag):])
                except ValueError: pass
    return last


def refresh(api,root):
    kernel=json.loads((root/'CLOUD_SUBMISSION.json').read_text())['kernel']
    response=api.kernels_status(kernel)
    raw=json.loads(str(response));status=raw['status']
    log=api.kernels_logs(kernel)
    (root/'cloud-live.log').write_text(log,encoding='utf-8')
    observed=log_observation(log)
    interpretation=training_state(status,observed)
    result=dict(kernel=kernel,remote_status=status,observed=observed,interpretation=interpretation,
                checked_at_utc=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),failure_message=raw.get('failureMessage'))
    write_json(root/'CLOUD_STATUS.json',result)
    if str(status).casefold() in {'complete','completed','error','cancelled','cancelacknowledged'}:
        destination=root/'kaggle-final-output';destination.mkdir(exist_ok=True)
        api.kernels_output(kernel,path=str(destination),force=True,quiet=True)
        receipts=list(destination.rglob('RESULT.json'))
        if len(receipts)==1:
            receipt=json.loads(receipts[0].read_text())
            result['result']=receipt;result['interpretation']=training_state(status,receipt)
            write_json(root/'CLOUD_STATUS.json',result)
    print(json.dumps(result),flush=True)
    return result


def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True)
    p.add_argument('--watch',action='store_true');p.add_argument('--seconds',type=int,default=7200)
    args=p.parse_args()
    if not 1<=args.seconds<=7200: raise ValueError('watch bounds must be 1..7200 seconds')
    from kaggle.api.kaggle_api_extended import KaggleApi
    api=KaggleApi();api.authenticate();root=args.root.resolve();deadline=time.time()+args.seconds
    while True:
        try:
            result=refresh(api,root)
            if result['interpretation'] in {'trained','cloud_error','completed_without_training_receipt'}:return
        except Exception as exc:
            write_json(root/'CLOUD_COLLECTION_ERROR.json',dict(error=type(exc).__name__+': '+str(exc)))
            print('COLLECTION_ERROR',type(exc).__name__,str(exc),flush=True)
        if not args.watch or time.time()>=deadline:return
        time.sleep(min(45,max(0,deadline-time.time())))


if __name__=='__main__':main()
