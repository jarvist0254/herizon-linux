"""Verify real recorded chat turns for disambiguation, recall and action handling."""
import json
import re
import sys
from chat_audit import fetch, report, txt


def score(tag):
    m=re.fullmatch(r'([gt])-(identity|casual)\d+',tag)
    assert m
    folder,_,spec,logs=fetch(tag)
    kind='tty' if spec['client']=='pty' else 'gui'
    assert kind[0]==m[1]
    observed=report(kind+'-'+m[2],tag)
    rows=[r for r in logs if r.get('query')]
    assert len(rows)==41
    a={i:txt(r.get('answer')) for i,r in enumerate(rows,1)}
    checks={}
    def check(label,result):
        assert label not in checks
        checks[label]=bool(result)
    def has(i,*words):
        return all(w.casefold() in a[i].casefold() for w in words)
    def project(start,end):
        ids=[re.search(r'\bp-[a-f0-9]{12}\b',a[i]) for i in range(start,end+1)]
        check('same project from '+str(start),all(ids) and len({x[0] for x in ids})==1)
    counts=observed['counts']
    check('transcript',not observed['issues'])
    check('approval count',counts.get('approvals',0)==int(m[2]=='casual'))
    check('cancellation of run',counts.get('denials',0)==1)
    check('no saves','Saved and verified:' not in '\n'.join(a.values()))
    if m[2]=='identity':
        for i in [5,6,*range(11,23),27,29,30,31,32,33,41]:
            check('assistant '+str(i),has(i,'Herizon'))
        for i in (3,4,9):
            check('participant '+str(i),has(i,'jack'))
        check('explains topic',has(7,'bird'))
        check('capabilities',has(22,'/goals') and has(29,'/goals'))
        check('new participant',has(23,'Oscar') and has(25,'Oscar'))
        check('confirmation',has(24,'matches') and has(26,'does not match') and
              not any('Oscar' in a[i] or 'Edward' in a[i] for i in [24,26]))
        check('first question',rows[28]['query'] in a[34])
        check('last question',rows[33]['query'] in a[35])
        check('new request',has(37,'needs requirements'))
        check('idea',has(38,'I chose this task','Source preview'))
        check('cancel',has(40,'cancelled'))
        project(37,40)
    else:
        for i in (4,8,20,29,30):
            check('assistant '+str(i),has(i,'Herizon'))
        check('contracted introduction',has(3,'Rae') and has(5,'Rae'))
        check('does not disclose',has(6,'does not match') and 'Rae' not in a[6])
        check('correction',has(7,'Dee') and has(9,'Dee','Herizon') and 'Rae' not in a[9])
        check('first question',rows[3]['query'] in a[10])
        check('help',has(12,'needs requirements') and has(13,'Source preview'))
        check('purpose',all(has(i,'square') for i in [14,15]))
        check('sample',has(16,'input') and 'Program output:' not in a[16])
        check('actual square of eight',has(17,'isolated run exited 0','Program output:') and
              re.search(r'(?<!\d)64(?:\.0+)?(?!\d)',a[17].partition('Program output:')[2]))
        check('execution recall',has(18,'isolated run exited 0'))
        check('cancel first',has(19,'cancelled'))
        project(12,19)
        check('greeting and choice',has(22,'needs requirements') and has(23,'Source preview','I chose this task'))
        project(22,25)
        check('cancellation persists',has(25,'cancelled') and has(26,'cancelled') and 'Source preview:' not in a[26])
        check('no replacement guessed',has(27,'call you') and 'Edward' not in a[27])
        check('actual capabilities',has(30,'/goals','/find'))
        check('pet',has(31,'Scout') and has(32,'Scout'))
        check('user distinct',all(has(i,'Robin') for i in (33,40,41)))
        check('previous question',rows[31]['query'] in a[34])
        check('local model',has(35,'CPU','offline') and has(36,'not checked','offline'))
        check('screen',has(37,'screen') and has(38,'No pending editor') and has(39,'X11'))
    (folder/'identity.json').write_text(json.dumps(dict(checks=checks,issues=observed['issues']),indent=2),encoding='utf8')
    print(tag,sum(checks.values()),'of',len(checks),'failed',[k for k,v in checks.items() if not v])
    return all(checks.values())


if __name__=='__main__':
    if not __debug__ or not sys.argv[1:]:raise SystemExit('Supply transcript tags')
    raise SystemExit(0 if all([score(tag) for tag in sys.argv[1:]]) else 1)
