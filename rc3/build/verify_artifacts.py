"""Verify generated files against the on-screen reviews in the clean offline VM."""
from pathlib import Path
from lab import request,ROOT
from chat_audit import E,fetch,DIGEST,SOURCE,txt
import base64,hashlib,json,re,sys,ast

def run(vm,tag,trial_tags):
    assert re.fullmatch('cleaninst[a-z0-9-]*',vm)
    assert re.fullmatch('[a-z0-9-]+',tag)
    expected={}
    sessions=[]
    for trial in trial_tags:
        assert re.fullmatch('[a-z0-9-]+',trial)
        _,_,_,items=fetch(trial)
        for row in items:
            answer=txt(row.get('answer'))
            review=row.get('review')
            approved=review.get("approved") if isinstance(review,dict) else row.get("approved")
            preview=txt(review['preview'] if isinstance(review,dict) else review)
            for content in (answer,preview):
                source=SOURCE.search(content)
                if not source:continue
                data=(source[1]+'\n').encode()
                sha=hashlib.sha256(data).hexdigest()
                assert sha==DIGEST.search(content)[1]
                private=re.search(r'Private draft: (/home/review3/\.local/state/herizon/goals/project-[a-f0-9]{24}/draft\.py)\n',content)
                assert private,(trial,content[:120])
                key=private[1]
                assert expected.setdefault(key,sha)==sha
            if approved and 'Create this new Desktop file' in preview and 'Saved and verified:' in answer:
                saved=re.search(r'Saved and verified: (/home/review3/Desktop/[a-zA-Z0-9_-]+\.py)\.',answer)[1]
                sha=DIGEST.search(preview)[1]
                assert sha==DIGEST.search(answer)[1]
                assert saved not in expected
                expected[saved]=sha
    assert expected
    root=E/tag
    root.mkdir()
    (root/'expected.json').write_text(json.dumps(expected,indent=2))
    args=base64.b64encode(json.dumps(expected).encode()).decode()
    cmd="""python3 -B - <<'PY'
from pathlib import Path
import json,os,stat,hashlib,base64
expected=json.loads(base64.b64decode('"""+args+"""'))
assert os.getuid()==1000 and str(Path.home())=='/home/review3'
desktop=Path.home()/'Desktop'
present=sorted(str(x) for x in desktop.glob('*.py'))
print(json.dumps(dict(desktop=present)))
for name,value in expected.items():
    p=Path(name)
    if not (p.is_file() and p.resolve()==p and p.stat().st_uid==os.getuid()):
        print(json.dumps(dict(path=name,error='missing or ownership changed')))
        continue
    data=p.read_bytes()
    digest=hashlib.sha256(data).hexdigest()
    row=dict(path=name,sha=digest,mode=oct(stat.S_IMODE(p.stat().st_mode)),size=len(data),lines=len(data.splitlines()))
    if value==digest and len(data)<65536:
        compile(data,str(p),'exec')
        row['verified']=True
        if p.parent==desktop:row['saved']=data.decode()
    print(json.dumps(row))
PY"""
    rc,data=request(vm,'user',cmd=cmd)
    (root/'files.jsonl').write_bytes(data)
    assert rc==0,data[-500:]
    records=[json.loads(s) for s in data.splitlines()]
    present=records[0]["desktop"]
    wanted=sorted(k for k in expected if '/Desktop/' in k)
    verified=0
    for row in records[1:]:
        if not row.get('verified'):
            print('Discrepancy',row)
            continue
        verified+=1
        if 'saved' in row:
            value=row['saved'].encode()
            assert hashlib.sha256(value).hexdigest()==expected[row['path']]
            ast.parse(value)
            (root/(Path(row['path']).name+'.txt')).write_bytes(value)
    result=dict(inspected=len(expected),verified=verified,expected_saves=wanted,desktop=present,
                ok=verified==len(expected) and wanted==present)
    (root/'summary.json').write_text(json.dumps(result,indent=2))
    print(result)
    assert result['ok']

if __name__=='__main__':run(sys.argv[1],sys.argv[2],sys.argv[3:])
