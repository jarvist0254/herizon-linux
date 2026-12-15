"""CPU candidate inspection. Predictions are advice, never executable plans."""
import argparse
import hashlib
import json
from pathlib import Path


def load_candidate(directory):
    directory=Path(directory)
    result=json.loads((directory/'RESULT.json').read_text())
    checkpoint=directory/'model.safetensors'
    if hashlib.sha256(checkpoint.read_bytes()).hexdigest()!=result['checkpoint_sha256']:
        raise ValueError('candidate checkpoint digest mismatch')
    if result.get('state')!='completed' or result.get('optimizer_steps',0)<1:
        raise ValueError('candidate has no completed optimization receipt')
    if hashlib.sha256((directory/'config.json').read_bytes()).hexdigest()!=result.get('config_sha256'):
        raise ValueError('candidate inference config digest mismatch')
    from safetensors.torch import load_file
    from .compact import CompactHead
    config=json.loads((directory/'config.json').read_text())
    if config['name'] not in {'intent','error','relevance'} or config['pair']!=(config['name']=='relevance'):
        raise ValueError('candidate head identity/pair config mismatch')
    if (config['buckets'],config['dimension'],config['tokens'])!=(16384,64,96):
        raise ValueError('unsupported encoder configuration')
    model=CompactHead(len(config['labels']),pair=config['pair'])
    model.load_state_dict(load_file(str(checkpoint)));model.eval()
    return model,config,result


def predict(directory,text,context=None):
    import torch
    from .compact import encode,lexical_features
    model,config,result=load_candidate(directory)
    if config['pair'] and context is None:
        raise ValueError('relevance candidate requires supplied context')
    with torch.no_grad():
        probabilities=model(torch.tensor([encode(text)]),
                            torch.tensor([encode(context)]) if config['pair'] else None,
                            torch.tensor([lexical_features(text,context)]) if config['pair'] else None).softmax(-1)[0]
    index=int(probabilities.argmax())
    return dict(head=config['name'],label=config['labels'][index],uncalibrated_score=float(probabilities[index]),
                probabilities=dict(zip(config['labels'],map(float,probabilities))),
                advisory_only=True,promotion=result['promotion'],
                warning='Research candidate. This score is not verified confidence or OS execution authority.',
                artifact_sha256=result['checkpoint_sha256'])


def main():
    p=argparse.ArgumentParser();p.add_argument('--model',type=Path,required=True);p.add_argument('--context')
    p.add_argument('text');args=p.parse_args()
    print(json.dumps(predict(args.model,args.text,args.context),indent=2))


if __name__=='__main__':main()
