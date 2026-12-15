"""Evidence-only synthetic OS QA, with distinct question and prose families."""
import argparse
import hashlib
import json
import random
from pathlib import Path
from .data import write_rows, write_json
from .os_data import VALUES, audit_expansion
from .grounded import ABSTAIN

FACTS = {
 'storage': ['The filesystem has {value} of available storage.', 'Free disk space was measured as {value}.', 'The disk has {value} remaining.', 'The storage snapshot reports {value} free.', 'Remaining disk capacity: {value}.', 'Unused space on the measured drive amounts to {value}.'],
 'memory': ['The machine has {value} of RAM installed.', 'Installed memory capacity is {value}.', 'System RAM totals {value}.', 'The memory measurement reports {value} of RAM.', 'Physical memory available in the host configuration: {value}.', 'The host contains {value} of installed random access memory.'],
 'kernel': ['The running kernel is version {value}.', 'Linux booted with kernel release {value}.', 'The current kernel version reads {value}.', 'The kernel snapshot reports version {value}.', 'Booted Linux release number: {value}.', 'The live machine is running Linux kernel {value}.'],
 'python': ['The installed Python interpreter is version {value}.', 'Python runtime release: {value}.', 'The system provides Python {value}.', 'The interpreter version was measured as Python {value}.', 'The Python version installed here is {value}.', 'Available Python interpreter release number is {value}.'],
 'gui': ['A graphical desktop is included: {value}.', 'Graphical desktop support in this image: {value}.', 'Does the image ship a GUI? {value}.', 'Graphical desktop included in the release: {value}.', 'A desktop GUI is present in the environment: {value}.', 'The image includes graphical desktop components: {value}.'],
 'boot': ['This session booted in {value} mode.', 'The firmware mode used for startup was {value}.', 'Boot firmware mode: {value}.', 'The startup record shows firmware mode {value}.', 'The session firmware interface is {value}.', 'Firmware used to launch this environment was {value}.'],
 'overlay': ['The writable overlay is persistent: {value}.', 'Writable storage survives shutdown: {value}.', 'Overlay persistence enabled: {value}.', 'Does writable overlay data persist? {value}.', 'Writable overlay persistence in this build: {value}.', 'Changes to the writable overlay survive a shutdown: {value}.'],
 'distribution': ['This console is based on {value}.', 'The Linux distribution base is {value}.', 'The underlying distro is {value}.', 'The environment uses {value} as its distribution base.', 'Distribution underpinning the console: {value}.', 'The console environment was built on the {value} distribution.'],
}
QUESTIONS = {
 'storage': ['How much free disk space is there?', 'What is the remaining storage capacity?', 'How much storage is unused?', 'What free space did the disk report?', 'How much drive capacity remains?', 'What amount of unused disk space is recorded?'],
 'memory': ['How much RAM is installed?', 'What is the installed memory capacity?', 'How much system RAM is there?', 'What RAM amount does the measurement list?', 'What is the machines physical memory capacity?', 'What quantity of random access memory is installed?'],
 'kernel': ['What kernel version is running?', 'Which Linux kernel release was booted?', 'What is the current kernel version?', 'Which kernel does the snapshot report?', 'What Linux release number is live?', 'Which release of the Linux kernel does this machine run?'],
 'python': ['What Python version is installed?', 'Which Python runtime release is provided?', 'What is the interpreter version?', 'Which version of Python is available?', 'What Python release number does this environment have?', 'Which release of the Python interpreter is installed here?'],
 'gui': ['Does this image include a graphical desktop?', 'Is a desktop GUI included?', 'Does the environment ship graphical desktop support?', 'Are graphical desktop components provided?', 'Does this build include a desktop interface?', 'Is a graphical desktop present in this environment?'],
 'boot': ['What firmware boot mode was used?', 'Did the session use BIOS or UEFI?', 'Which firmware interface started this session?', 'What boot mode does the record show?', 'Which firmware mode is active for startup?', 'What kind of firmware launched the booted environment?'],
 'overlay': ['Is the writable overlay persistent?', 'Do overlay changes survive shutdown?', 'Is writable overlay persistence enabled?', 'Does the writable state remain after powering off?', 'Does this builds writable overlay persist?', 'Does data written to the overlay survive a shutdown?'],
 'distribution': ['What distribution is the console based on?', 'Which distro is underneath this environment?', 'What is the Linux distribution base?', 'Which distribution underpins this console?', 'Which Linux distro forms the basis of this environment?', 'On what distribution was the console environment built?'],
}


def build(output):
    rng=random.Random(20261004);rows=[];topics=list(FACTS)
    for split,count,offset in [('train',200,0),('validation',30,3000),('test',30,6000)]:
        for topic_index,topic in enumerate(topics):
            for i in range(count):
                n=offset+topic_index*count+i
                family=i%4 if split=='train' else 4 if split=='validation' else 5
                value=VALUES[topic][i%len(VALUES[topic])]
                question=QUESTIONS[topic][family]
                others=[t for t in topics if t!=topic];rng.shuffle(others)
                lines=[FACTS[t][family].format(value=rng.choice(VALUES[t])) for t in others[:3]]
                line=FACTS[topic][family].format(value=value)
                if split=='train' and i%5==0:
                    if topic=='gui':
                        line=('This console does not include a graphical desktop.' if value=='No'
                              else 'This release includes a graphical desktop environment.')
                    elif topic=='overlay':
                        line=('Writable overlay data is lost after shutdown.' if value=='No'
                              else 'Writable overlay changes are preserved after shutdown.')
                    elif topic=='distribution':
                        line=f'This {value} based console environment provides offline document inspection.'
                for label in ['supported','unsupported']:
                    context_lines=list(lines)
                    if label=='supported':context_lines.insert(rng.randrange(len(lines)+1),line)
                    context_lines.insert(0,f'Record {n}: hypothetical OS configuration; only recorded facts may be used.')
                    context='\n'.join(context_lines)
                    rows.append(dict(text=question,context=context,answer=value if label=='supported' else ABSTAIN,
                                     split=split,group=f'{topic}:prose-family-{family}',label=label))
    audit=audit_expansion([dict(r,head='grounded',label=r['label']) for r in rows])
    output.mkdir(parents=True,exist_ok=True);write_rows(output/'grounded-os.jsonl',rows)
    write_json(output/'GROUNDED_DATA_RECEIPT.json',dict(rows=len(rows),audit=audit,
        sha256=hashlib.sha256((output/'grounded-os.jsonl').read_bytes()).hexdigest(),seed=20261004,
        limitations=['Synthetic hypothetical OS records, shared topics and possible values across splits.',
                     'Question and prose families are disjoint, generated cases are not independent human annotations.',
                     'Legacy SQuAD benchmark and actual OS guide smoke remain separate.']))
    print(json.dumps(dict(rows=len(rows),audit=audit)),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);build(p.parse_args().output)
