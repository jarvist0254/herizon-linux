"""Pure dataset invariants and weak OS intent labels; never executes commands."""
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

SPLITS = ('train', 'validation', 'test')


def normalize(text):
    return ' '.join(str(text).casefold().split())


def digest(text):
    return hashlib.sha256(str(text).encode('utf-8')).hexdigest()


def split_for(group):
    n = int(digest(group)[:8], 16) % 100
    return 'train' if n < 80 else 'validation' if n < 90 else 'test'


def audit(rows):
    groups, queries, contexts = {}, {}, {}
    counts = Counter()
    for row in rows:
        split = row['split']
        if split not in SPLITS or not normalize(row['text']):
            raise ValueError('invalid split or empty text')
        group = row['group']
        if group in groups and groups[group] != split:
            raise ValueError('group crosses splits')
        groups[group] = split
        for value, seen, name in ((row['text'], queries, 'query'),
                                  (row.get('context', ''), contexts, 'context')):
            if not value:
                continue
            key = digest(normalize(value))
            if key in seen and seen[key] != split:
                raise ValueError('duplicate ' + name + ' crosses splits')
            seen[key] = split
        counts[split] += 1
    return {'rows': dict(counts), 'groups': len(groups), 'cross_split_collisions': 0}


COMMANDS = {
    'mutation': 'rm rmdir mv cp mkdir touch chmod chown chgrp ln truncate dd tee install apt apt-get dpkg kill killall pkill reboot shutdown mount umount useradd userdel passwd',
    'search': 'find grep egrep fgrep locate rg ag ack',
    'process_inspection': 'ps top htop pgrep pstree lsof jobs',
    'network_inspection': 'ping traceroute tracepath ip ifconfig netstat ss dig nslookup host curl wget',
    'archive': 'tar gzip gunzip bzip2 bunzip2 zip unzip xz unxz',
    'system_inspection': 'uname uptime free df du lsblk lscpu lsusb lspci whoami id date hostname env printenv stat file which type wc',
    'file_inspection': 'ls cat head tail less more pwd readlink basename dirname cut sort uniq sed awk paste column strings',
}


def intent_label(command):
    # Weak labels based on the command paired with an independently authored NL
    # request. Arguments can contain command words: these labels are not policy.
    words = set(re.findall(r'[A-Za-z][A-Za-z0-9_-]*', command))
    for label, utilities in COMMANDS.items():
        if words.intersection(utilities.split()):
            return label
    return 'unknown'


def deduplicate_splits(rows):
    seen_queries, seen_contexts, exact = {}, {}, set()
    kept, discarded = [], 0
    for split in SPLITS:
        for row in rows:
            if row['split'] != split:
                continue
            query = digest(normalize(row['text']))
            context = digest(normalize(row['context'])) if row.get('context') else None
            signature = digest(json.dumps(row, sort_keys=True))
            if (query in seen_queries and seen_queries[query] != split) or (
                    context in seen_contexts and seen_contexts[context] != split) or signature in exact:
                discarded += 1
                continue
            seen_queries[query] = split
            if context:
                seen_contexts[context] = split
            exact.add(signature)
            kept.append(row)
    return kept, discarded


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)


def write_rows(path, rows):
    Path(path).write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')


def load_rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]
