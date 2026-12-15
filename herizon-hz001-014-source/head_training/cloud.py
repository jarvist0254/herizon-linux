"""Private Kaggle submission. Never puts local credentials in cloud artifacts."""
import argparse
import hashlib
import inspect
import json
import re
import shutil
from pathlib import Path

from .data import write_json


def scan_bundle(folder):
    forbidden=re.compile(r'\bhf_[A-Za-z0-9]{20,}\b|\bgh[pousr]_[A-Za-z0-9]{20,}\b|-----BEGIN .*PRIVATE KEY-----|"key"\s*:\s*"[A-Za-z0-9]{20,}"')
    for path in Path(folder).rglob('*'):
        if path.is_file():
            if path.name in {'.env','kaggle.json','token','stored_tokens'}:
                raise ValueError('secret-bearing filename in cloud bundle')
            if path.suffix in {'.json','.jsonl','.txt','.md','.py'} and forbidden.search(path.read_text(encoding='utf-8')):
                raise ValueError('possible secret in cloud bundle: '+path.name)


def training_state(status,receipt):
    status=str(status).casefold().split('.')[-1]
    if status in {'error','cancelacknowledged','cancelled'}:
        return 'cloud_error'
    trained=bool(receipt and receipt.get('state')=='completed' and receipt.get('optimizer_steps',0)>0)
    if status in {'complete','completed'}:
        return 'trained' if trained else 'completed_without_training_receipt'
    if status=='running':
        return 'running_verified_optimization' if receipt and receipt.get('optimizer_steps',0)>0 else 'running_unverified_optimization'
    return 'submitted_pending'


def verify_attachment(metadata,dataset_id):
    if dataset_id not in metadata.get('dataset_sources',[]):
        raise ValueError('curated dataset was not attached to the remote kernel')


def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True)
    p.add_argument('--submit-only',action='store_true',help='Use the previously created immutable private dataset')
    args=p.parse_args();root=args.root.resolve()
    from kaggle.api.kaggle_api_extended import KaggleApi
    api=KaggleApi();api.authenticate()
    if 'acc' not in inspect.signature(api.kernels_push).parameters:
        raise RuntimeError('Kaggle CLI >=2.2.4 on Python >=3.11 is required for explicit GPU allocation')
    credentials=json.loads((Path.home()/'.kaggle/kaggle.json').read_text())
    user=credentials['username'];dataset_id=f'{user}/herizon-grounded-head-data-20261003';kernel_id=f'{user}/herizon-grounded-head-training-20261003'
    dataset=root/'kaggle-dataset';kernel=root/'kaggle-kernel';dataset.mkdir(exist_ok=True);kernel.mkdir(exist_ok=True)
    # Explicit allowlist: no recursive copying of workspace, model cache or env.
    for name in ('grounded.jsonl','ATTRIBUTION.md'):
        shutil.copy2(root/'data'/name,dataset/name)
    shutil.copy2(root/'DATA_RECEIPT.json',dataset/'DATA_RECEIPT.json')
    write_json(dataset/'dataset-metadata.json',dict(title='Herizon Grounded Head Data 20261003',id=dataset_id,
               licenses=[{'name':'CC-BY-SA-4.0'}]))
    shutil.copy2(Path(__file__).with_name('grounded.py'),kernel/'train_grounded.py')
    write_json(kernel/'kernel-metadata.json',dict(id=kernel_id,title='Herizon Grounded Head Training 20261003',
               code_file='train_grounded.py',language='python',kernel_type='script',is_private=True,
               enable_gpu=True,enable_tpu=False,enable_internet=True,machine_shape='NvidiaTeslaT4',
               docker_image='gcr.io/kaggle-gpu-images/python:latest',docker_image_pinning_type='latest',
               dataset_sources=[dataset_id],kernel_sources=[]))
    scan_bundle(dataset);scan_bundle(kernel)
    manifest={str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest()
              for folder in (dataset,kernel) for p in folder.iterdir() if p.is_file()}
    write_json(root/'CLOUD_BUNDLE.json',dict(dataset=dataset_id,kernel=kernel_id,private=True,files=manifest))
    if not args.submit_only:
        print('Creating private dataset',dataset_id,flush=True)
        result=api.dataset_create_new(str(dataset),public=False,quiet=True,convert_to_csv=False)
        print('Dataset created',str(getattr(result,'url','')),flush=True)
        write_json(root/'CLOUD_DATASET.json',dict(dataset=dataset_id,private=True,url=str(getattr(result,'url',''))))
    print('Submitting private GPU kernel',kernel_id,flush=True)
    if str(api.dataset_status(dataset_id)).casefold()!='ready':
        raise RuntimeError('dataset is still processing; kernel submission deferred')
    response=api.kernels_push(str(kernel),timeout=7200,acc='NvidiaTeslaT4')
    # Response is not evidence that optimization ran. Query status separately.
    write_json(root/'CLOUD_SUBMISSION.json',dict(kernel=kernel_id,private=True,url=f'https://www.kaggle.com/code/{kernel_id}',
               response=str(response),state='submitted_pending',max_seconds=7200))
    api.kernels_pull(kernel_id,path=str(root/'kaggle-pulled-current'),metadata=True,quiet=True)
    verify_attachment(json.loads((root/'kaggle-pulled-current'/'kernel-metadata.json').read_text()),dataset_id)
    status=api.kernels_status(kernel_id)
    write_json(root/'CLOUD_STATUS.json',dict(kernel=kernel_id,response=str(status),interpretation='submitted; optimizer steps not yet observed'))
    print('Remote status',str(status),flush=True)


if __name__=='__main__':
    main()
