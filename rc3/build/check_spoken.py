"""Score the actual responses and approvals of the casual speech sessions."""
import re,json,sys
from chat_audit import fetch,txt,report

def score(tag):
    assert re.fullmatch('[a-z0-9-]+',tag)
    folder,_,spec,logs=fetch(tag)
    kind='tty' if spec['client']=='pty' else 'gui'
    observed=report(kind+'-spoken',tag)
    rows=[r for r in logs if r.get('query')]
    assert len(rows)==35
    answer={i:txt(x.get('answer')) for i,x in enumerate(rows,1)}
    checks={}
    def expect(key,ok):checks[key]=bool(ok)
    expect('complete approved transcript',not observed['issues'])
    expect('exactly three approved runs',observed['counts']['approvals']==observed['counts']['reviews']==3)
    for i in (3,10,13):expect('assistant identity '+str(i),'Herizon' in answer[i])
    for i in (8,9,11,12):expect('participant identity '+str(i),'Rowan' in answer[i] and 'Herizon' not in answer[i])
    expect('capability discovery','/find' in answer[4] and '/goal' in answer[4])
    expect('pet name and recall',all('friday' in answer[i].lower() for i in (5,6)))
    expect('preceding user question',rows[5]['query'] in answer[7])
    expect('asks first','needs requirements' in answer[14] and 'Source preview:' not in answer[14])
    expect('delegated purpose and actual draft','I chose this task:' in answer[15] and 'Source preview:' in answer[15])
    ids=[]
    for start,end in ((14,18),(19,22),(23,25)):
        refs=[re.search(r'\bp-[a-f0-9]{12}\b',answer[i]) for i in range(start,end+1)]
        ids.extend([m[0] for m in refs if m])
        expect('same project across turns '+str(start),all(refs) and len({m[0] for m in refs if m})==1)
        expect('cancelled '+str(start),'cancelled' in answer[end])
    expect('different project identities',len(set(ids))==3)
    expect('execution still visible','isolated run exited 0' in answer[21])
    outputs=[]
    for i in (17,20,24):
        expect('reviewed success '+str(i),'isolated run exited 0' in answer[i] and 'Program output:' in answer[i])
        outputs.append(answer[i].partition('Program output:')[2].strip())
    numbers=[int(z) for z in re.findall(r'-?\d+',outputs[0])]
    choices={'even numbers':[list(range(2,21,2))],'sum of all integers':[[5050]],
             'Fibonacci sequence':[[0,1,1,2,3,5,8,13],[1,1,2,3,5,8,13]],
             'prime numbers':[[2,3,5,7,11,13,17,19,23,29]]}
    expect('chosen example works',any(k in answer[15].splitlines()[0] and numbers in solutions for k,solutions in choices.items()))
    expect('lowercase unquoted output',outputs[1]=='hello world')
    expect('quoted sentence with punctuation',outputs[2]=='Meet by the lake at 5!')
    expect('no saved copy',not any('Verified save:' in s for s in answer.values()))
    expect('screen inspection limit',all("can't see your screen" in answer[i] and '/desktop active' in answer[i] for i in (26,35)))
    expect('review then decline editor','/desktop approve ' in answer[27] and 'request cancelled' in answer[28])
    expect('separate controller information','/noca' in answer[29] and 'No command sent' in answer[29])
    expect('local file guidance',all('Thunar' in answer[i] and '/find' in answer[i] for i in (30,34)))
    expect('new session forgets names',('not know your name' in answer[32] and 'name for your dog' in answer[33]
               and all('Rowan' not in answer[i] and 'friday' not in answer[i].lower() for i in (32,33))))
    result=dict(tag=tag,outputs=outputs,checks=checks,issues=observed['issues'])
    (folder/'ordinary.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(tag,sum(checks.values()),'of',len(checks),'outputs',outputs,'failed',[k for k,v in checks.items() if not v],observed['issues'])
    return all(checks.values())

if __name__=='__main__':
    if not __debug__ or not sys.argv[1:]:raise SystemExit('Supply the transcript tags')
    raise SystemExit(0 if all([score(tag) for tag in sys.argv[1:]]) else 1)
