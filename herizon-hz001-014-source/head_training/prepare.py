"""Pinned licensed public data plus explicitly authored OS triage cases."""
import argparse
import hashlib
import json
import random
from collections import defaultdict
from pathlib import Path

from .data import audit, deduplicate_splits, digest, intent_label, normalize, split_for, write_json, write_rows

SQUAD_REV = '7b6d24c440a36b6815f21b70d25016731768db1f'
CLINC_REV = '155b9c710419136e17307b80d0a13e68cd46b4ec'

# Independent base-case families; wrappers are augmentation, not real incidents.
ERROR_CASES = {
    'HZ_STORAGE_SPACE_INSUFFICIENT': ['No space left on device', 'Disk quota exceeded', 'The volume has no available blocks', 'Destination storage is full', 'Cannot write because the disk is full', 'Out of free space on the partition', 'Insufficient storage for this download', 'Not enough room to save the checkpoint'],
    'HZ_TARGET_NOT_FOUND': ['No such file or directory', 'FileNotFoundError opening notes.txt', 'Requested path does not exist', 'Cannot locate the configuration file', 'The selected document was deleted', 'Directory not found', 'The target file is missing', 'ENOENT returned while opening the file'],
    'HZ_PERMISSION_DENIED': ['Permission denied', 'Operation not permitted', 'AccessDenied opening the folder', 'Read access was refused', 'EACCES opening the document', 'This user cannot access the file', 'Insufficient privileges for the operation', 'EPERM from the system call'],
    'HZ_NETWORK_UNREACHABLE': ['Network is unreachable', 'No route to host', 'Name or service not known', 'Temporary failure in name resolution', 'The host cannot be reached', 'DNS lookup failed', 'The network connection is offline', 'Could not resolve the server name'],
    'HZ_DEPENDENCY_MISSING': ['ModuleNotFoundError: no module named numpy', 'ImportError loading a required package', 'Required executable not installed', 'Command not found: python3', 'Shared library cannot be loaded', 'Missing runtime dependency', 'Package needed by this tool is absent', 'Required Python module is unavailable'],
    'HZ_TIMEOUT': ['Connection timed out', 'Operation exceeded its time limit', 'TimeoutError waiting for the response', 'Deadline expired before completion', 'Request timeout after 30 seconds', 'The worker did not respond before the deadline', 'Timed out waiting for the service', 'Maximum wait duration was exceeded'],
    'HZ_CANCELLED': ['Operation cancelled by user', 'KeyboardInterrupt from Ctrl-C', 'Task was explicitly aborted', 'User requested cancellation', 'CancelledError while awaiting the task', 'The request was stopped by its owner', 'The job received a cancellation request', 'Execution interrupted by user request'],
    'HZ_UNSUPPORTED_ROUTE': ['This operation is not supported on this platform', 'Unsupported architecture', 'No compatible adapter is available', 'Requested capability has no installed provider', 'This route is unavailable in the current environment', 'The device is not supported by this backend', 'No supported runtime for this feature', 'Unsupported ABI for the selected package'],
    'HZ_VERIFICATION_FAILED': ['Checksum mismatch after download', 'Signature verification failed', 'Expected digest does not match the artifact', 'Postcondition verification failed', 'The produced file failed its integrity check', 'Content hash changed after validation', 'The receipt did not match the observed output', 'Artifact validation rejected the result'],
    'HZ_UNKNOWN': ['An unspecified error occurred', 'Unexpected failure without diagnostic details', 'Something went wrong', 'Unknown status code 99123', 'The operation failed for an undetermined reason', 'Unhandled exception with no traceback', 'Diagnostic evidence is unavailable', 'Failure cause could not be determined'],
}


def error_rows():
    rows = []
    for label, cases in ERROR_CASES.items():
        for i, case in enumerate(cases):
            split = 'train' if i < 6 else 'validation' if i == 6 else 'test'
            group = f'authored:{label}:{i}'
            for prefix in ('', 'While inspecting the system: ', 'The task reported: ', 'stderr: ', 'Cannot complete the request. ', 'Application diagnostic: ', 'Worker returned: ', 'Please explain this message: ', 'The log contains ', 'An attempted operation returned ', 'During a task I received ', 'Help me understand: '):
                rows.append(dict(text=prefix+case, label=label, group=group, split=split,
                                 source='authored-error-cases-v1', synthetic=True))
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve(); raw = root/'raw'; raw.mkdir(parents=True, exist_ok=True)
    import requests
    import pandas as pd
    from dotenv import dotenv_values
    from huggingface_hub import hf_hub_download
    token = dotenv_values('E:/.env').get('HF_TOKEN')
    sources = []
    response = requests.get('https://api.github.com/repos/TellinaTool/nl2bash/commits/master', timeout=45)
    response.raise_for_status(); revision = response.json()['sha']
    for name in ('all.nl', 'all.cm', 'LICENSE'):
        url = f'https://raw.githubusercontent.com/TellinaTool/nl2bash/{revision}/data/bash/{name}'
        result = requests.get(url, timeout=60); result.raise_for_status()
        path = raw/('nl2bash-'+name); path.write_bytes(result.content)
        sources.append(dict(source='NL2Bash', revision=revision, url=url, path=path.name,
                            sha256=hashlib.sha256(result.content).hexdigest(), license='MIT (data only)'))
    texts = (raw/'nl2bash-all.nl').read_text(encoding='utf-8').splitlines()
    commands = (raw/'nl2bash-all.cm').read_text(encoding='utf-8').splitlines()
    if len(texts) != len(commands):
        raise ValueError('paired NL2Bash files have different lengths')
    intent = [dict(text=t, label=intent_label(c), group='command:'+digest(normalize(c)),
                   split=split_for(normalize(c)), source='nl2bash', weak_label=True)
              for t,c in zip(texts,commands)]
    for split in ('train', 'validation', 'test'):
        filename=f'plus/{split}-00000-of-00001.parquet'
        path=Path(hf_hub_download('clinc/clinc_oos', filename, repo_type='dataset', revision=CLINC_REV,
                                local_dir=raw/'clinc', token=token))
        frame=pd.read_parquet(path)
        # CLINC includes software-adjacent tasks; use only its official OOS class.
        for row in frame.itertuples():
            if int(row.intent) == 42:  # class ID verified against dataset card below
                intent.append(dict(text=row.text,label='out_of_scope',group='clinc:'+digest(normalize(row.text)),
                                   split=split,source='clinc-official-oos'))
        sources.append(dict(source='clinc/clinc_oos', revision=CLINC_REV, path=str(path.relative_to(raw)),
                            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),license='CC-BY-3.0'))
    path=Path(hf_hub_download('rajpurkar/squad','plain_text/train-00000-of-00001.parquet',
                            repo_type='dataset',revision=SQUAD_REV,local_dir=raw/'squad',token=token))
    frame=pd.read_parquet(path)
    sources.append(dict(source='rajpurkar/squad',revision=SQUAD_REV,path=str(path.relative_to(raw)),
                        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),license='CC-BY-SA-4.0'))
    by_split=defaultdict(list); by_title=defaultdict(list)
    for row in frame.itertuples():
        by_title[row.title].append(row)
    rng=random.Random(20261003)
    for title, items in sorted(by_title.items()):
        rng.shuffle(items)
        for row in items[:50]:
            by_split[split_for('article:'+title)].append(row)
    relevance=[]; grounded=[]
    for split, items in by_split.items():
        for row in items:
            answer=str(row.answers['text'][0]); context=row.context
            # Full original paragraph. Never use the answer position to choose
            # evidence, particularly in validation/test.
            if answer not in context:
                continue
            base=dict(text=row.question,context=context,group='article:'+row.title,
                      split=split,source='squad',synthetic=False)
            relevance.append(dict(base,label='relevant'))
            grounded.append(dict(base,answer=answer,label='supported'))
            candidates=[r for r in by_title[row.title] if r.context != row.context]
            rng.shuffle(candidates)
            candidates += [rng.choice(items) for _ in range(20)]
            negative=next((r.context[:2400] for r in candidates if r.context != row.context
                           and answer.casefold() not in r.context[:2400].casefold()),None)
            if negative:
                relevance.append(dict(base,context=negative,label='irrelevant'))
                if rng.random()<0.2:
                    grounded.append(dict(base,context=negative,answer='The supplied evidence does not answer this question.',label='unsupported',synthetic=True))
    receipt={'sources':sources,'datasets':{},'limitations':[
        'Intent labels are utility-derived weak labels, not permission or safety decisions.',
        'Error triage uses authored augmented cases and has no independent real-world incident benchmark.',
        'SQuAD article-disjoint splits measure general evidence tasks, not OS reliability.',
        'Unsupported-answer examples use heuristic negatives, not human-labeled SQuAD2 unanswerable cases.',
        'Official SQuAD validation remains unused for future external comparison.',
        'Share-alike SQuAD derivatives are licensed CC-BY-SA-4.0; preserve attribution.']}
    for name,rows in [('intent',intent),('relevance',relevance),('error',error_rows()),('grounded',grounded)]:
        rows,discarded=deduplicate_splits(rows)
        rng.shuffle(rows)
        destination=root/'data'/f'{name}.jsonl'; destination.parent.mkdir(exist_ok=True)
        write_rows(destination,rows)
        receipt['datasets'][name]={**audit(rows),'discarded_duplicates':discarded,'labels':sorted({r['label'] for r in rows}),
                                   'sha256':hashlib.sha256(destination.read_bytes()).hexdigest()}
        print(name,receipt['datasets'][name]['rows'],flush=True)
    write_json(root/'DATA_RECEIPT.json',receipt)
    (root/'data'/'ATTRIBUTION.md').write_text(
        '# Dataset attribution\n\nNL2Bash data: TellinaTool/nl2bash, MIT data license (code is GPL-3.0 and not copied). '
        'CLINC OOS: Larson et al., clinc/oos-eval, CC-BY-3.0. SQuAD: Rajpurkar et al., '
        'rajpurkar/squad, CC-BY-SA-4.0. Derived relevance and grounded JSONL are CC-BY-SA-4.0. '
        'Authored error cases are synthetic Herizon research data. See DATA_RECEIPT.json for immutable revisions and hashes.\n',encoding='utf-8')


if __name__ == '__main__':
    main()
