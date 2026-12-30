"""Run the installed entry point in a real TTY. Record what its user saw."""
from pathlib import Path
import sys,os,pexpect,time,json,re,subprocess,signal,hashlib
assert os.getuid()!=0
path=Path(sys.argv[1])
suite=json.loads(path.read_text())
dest=Path(sys.argv[2])
assert dest.name.startswith('chat-') and dest.parent==Path('/tmp')
dest.mkdir()
env=dict(os.environ,TERM='dumb',LANG='C.UTF-8')
def signals():
    # Detached QA launchers may inherit SIGINT ignored. Restore a normal login TTY.
    signal.signal(signal.SIGINT,signal.SIG_DFL)
proc=pexpect.spawn('herizon',suite.get('args',['--new']),env=env,encoding='utf-8',timeout=210,dimensions=(80,220),preexec_fn=signals)
def metrics(start):
    items=subprocess.run(['journalctl','--user','--no-pager','-u','herizon-assistance.service','--since',
                           '@'+format(start,'.6f'),'-o','cat'],capture_output=True,text=True,timeout=8)
    return [s for s in items.stdout.splitlines() if s.startswith('Herizon request ')]
log=(dest/'tty.log').open('x',buffering=1)
proc.logfile=log
msgs=(dest/'turns.jsonl').open('x',buffering=1)
prompt=re.compile(r'herizon> ')
approve=re.compile(r'Type "((?:approve|delete) [a-f0-9]{6})" to confirm, or Enter to cancel: ')
def save(**row):
    print(json.dumps(row,ensure_ascii=False),file=msgs)
    print(row.get('query','start'),row.get('elapsed',0),row.get('answer','')[:155],flush=True)
known=set()
def source_hash(body):
    source=re.search(r'Source preview:\n(.*?)\nEnd of source\.',body,re.S)
    sha=re.search(r'SHA-256 ([a-f0-9]{64})',body)
    if sha and source and hashlib.sha256((source[1]+'\n').encode()).hexdigest()==sha[1]:
        return sha[1]
def process(turn,action=None):
    t=time.monotonic()
    started=time.time()
    proc.sendline(turn)
    if action in ('interrupt','early','midstream'):
        time.sleep({'early':.026, 'interrupt':.4,'midstream':1.3}[action])
        proc.sendcontrol('c')
    idx=proc.expect([prompt,approve,pexpect.EOF])
    answer=proc.before.replace('\r','')
    if answer.startswith(turn+'\n'):answer=answer[len(turn)+1:]
    disconnected=idx==2
    review=decision=None
    if idx==1:
        review=answer
        stage=('Create this new Desktop file' if re.match(r'(?i)^/?save\b',turn)
               else 'Run this private draft in isolated Python')
        if (action=='approve' and proc.match[1].startswith('approve ') and stage in review
                and source_hash(review) in known):
            decision=proc.match[1]
        else:decision=''
        proc.sendline(decision)
        idx=proc.expect([prompt,pexpect.EOF])
        disconnected=idx==1
        answer=proc.before.replace('\r','')
    sha=source_hash(answer)
    if sha:known.add(sha)
    save(query=turn,answer=answer.strip(),elapsed=round(time.monotonic()-t,2),review=review,approved=bool(decision),
         time=started,metrics=metrics(started),disconnected=disconnected)
    if disconnected:raise RuntimeError('Unexpected terminal exit while handling '+turn)
    if action=='approve' and not decision:print('Requested approval had no valid review',flush=True)
    return answer
try:
    proc.expect(prompt)
    save(banner=proc.before)
    goals=[]
    token=None
    for row in suite['turns']:
        if type(row)==str:row=dict(q=row)
        q=row['q']
        if row.get('pause'):time.sleep(row['pause'])
        if '<first>' in q:q=q.replace('<first>',goals[0])
        if '<last>' in q:
            if goals:q=q.replace('<last>',goals[-1])
            else:raise RuntimeError('No goal id')
        if '<token>' in q:
            if not token:raise RuntimeError('No action review')
            q=q.replace('<token>',token)
        answer=process(q,row.get('action'))
        for key in re.findall(r'\bp-[0-9a-f]{12}\b',answer):
            if key not in goals:goals.append(key)
        found=re.search(r'/desktop approve ([0-9a-f]{12})\b',answer)
        if found:token=found[1]
    proc.sendline('/exit')
    proc.expect(pexpect.EOF)
    proc.close()
    assert proc.exitstatus==0
    print('PTY_FINISHED',flush=True)
finally:
    if proc.isalive():proc.close(force=True)
    log.close()
    msgs.close()
