"""Offline, non-executing command retrieval. The index contains only public syntax and original notes."""
from pathlib import Path
from functools import lru_cache
import re,json,math,gzip
@lru_cache(maxsize=1)
def data():
    return json.loads(Path(__file__).with_name('ios_index.json').read_bytes())
def words(text):
    return set(re.findall(r'[a-z0-9]+',text.lower()))-set('how do i what which the a an of my to on for and is in can check verify show command commands cisco ios xe ccnp please router switch linux troubleshoot configure'.split())
def rank(query):
    q=words(query)
    docs=data()['topics']
    vectors=[(words(t),words(k),words(' '.join(c))) for t,k,c,_ in docs]
    weights={w:math.log((1+len(docs))/(.5+sum(w in a|b|c for a,b,c in vectors))) for w in q}
    scores=[]
    for i,(a,b,c) in enumerate(vectors):
        score=sum(weights[w]*(4 if w in a else 2 if w in b else 1) for w in q & (a|b|c))
        if score:scores.append((score,i))
    return sorted(scores,reverse=True)
def evidence(cmd):
    row=data()['commands'][cmd]
    if row['refs']:return row['refs'][0]
    if row['labs']:return 'Course lab '+row['labs'][0]
    return 'Platform-dependent example. Confirm syntax with IOS XE context help.'
def ios(text):
    s=' '.join(text.lower().strip(' .?').split())
    if not s or len(s)>230 or re.search(r'[;|\n\r`$]',text):return None
    clean=re.sub(r'^(?:(?:cisco|ios xe|ios|ccnp|explain|what does|what is|command) )+','',s).removesuffix(' do')
    exact=clean in data()['commands']
    if not exact and clean.startswith('show ') and not re.search(r'\b(cisco|ios|ccnp)\b',s):return None
    matched=next((i for i,x in enumerate(data()['topics']) if clean in x[2]),None)
    if matched is None and clean.startswith('show ') and not exact:
        return None
    if matched is None:
        if exact:return clean+' — Cisco command reference: '+evidence(clean)
        hits=rank(s)
        if re.search(r'\b(configure|enable|implement|set up)\b',s):
            for k,title in [('ospf','OSPF adjacency'),('bgp','BGP sessions'),('eigrp','EIGRP adjacency')]:
                if words(s)=={k}:hits=[(1,next(i for i,t in enumerate(data()['topics']) if t[0]==title))]
        for i,row in enumerate(data()['topics']):
            if words(row[0])==words(s):
                hits=[(1,i)]
                break
        if words(s)=={'trunk'}:hits=[(1,next(i for i,row in enumerate(data()['topics']) if row[0]=='VLAN and trunks'))]
        if not hits or not re.search(r'\b(cisco|ios|ccnp|ospfv3|ospf|eigrp|bgp|ebgp|ibgp|vrrp|hsrp|glbp|mst|lacp|etherchannel|mpls|vrf|rstp|netflow)\b',s):return None
        if len(hits)>1 and hits[0][0]==hits[1][0]:return 'Which topic do you mean: '+ ' or '.join(data()['topics'][i][0] for _,i in hits[:2])+'?'
        matched=hits[0][1]
    title,_,cmds,body=data()['topics'][matched]
    if re.search(r'\b(configure|configuration|setup|set up|implement|how to build|enable|create)\b',s):
        key={'EIGRP topology':'EIGRP adjacency','BGP selection':'BGP sessions','OSPF database':'OSPF adjacency'}.get(title,title)
        if title=='VLAN and trunks' and 'trunk' in words(s):key='VLAN trunk'
        if key in data()['recipes']:
            mode,lines,caution,source=data()['recipes'][key]
            labs=sorted({lab for group in source.values() for lab in group})
            note='Related lab syntax: '+', '.join(labs[:3]) if labs else 'Illustrative syntax. Confirm against your exact device release.'
            return f'Cisco IOS XE lab template: {key}\nMode: {mode}. Replace all placeholders.\n{caution}\n'+'\n'.join(lines)+'\nVerify: '+', '.join(cmds)+'\n'+note+'\nNothing was run.'
    order=[clean]+[c for c in cmds if c!=clean] if exact else cmds
    return 'Cisco IOS XE • '+title+' (read-only checks)\n'+'\n'.join(f'{i}. {c} — {evidence(c)}' for i,c in enumerate(order,1))+'\n'+body
def manual(text,root=Path('/usr/share/man')):
    m=re.fullmatch(r'(?:linux |debian )?(?:man |explain |what does |what is )([a-z0-9][a-z0-9.+_-]{0,32})(?: do)?[?.]?',text.strip().lower())
    if not m:return
    cmd=m[1]
    for section in ('1','8'):
        p=root/('man'+section)/(cmd+'.'+section+'.gz')
        if not p.exists() or not p.resolve().is_relative_to(root.resolve()) or not p.is_file():continue
        with gzip.open(p,'rb') as f:raw=f.read(196608)
        name=re.search(rb'(?im)^\.SH\s+"?NAME"?\s*\n(.*?)(?=\n\.SH\s)',raw,re.S)
        if not name:continue
        plain=re.sub(r'(?m)^\.[^\n]*\n?', '',name[1].decode('utf8','replace'))
        plain=re.sub(r'\\f[BRIP]|\\&','',plain).replace('\\-','-')
        plain=' '.join(plain.split())
        if plain and len(plain)<=350:return plain+'\nSource: man '+section+' '+cmd
def answer(text):
    if not isinstance(text,str) or len(text)>230:return
    return ios(text) or manual(text)
if __name__=='__main__':
    import sys
    print(answer(' '.join(sys.argv[1:])) or 'No supported command match.')
