"""Resumable local drafts. No generated program is executed, installed or posted."""
from __future__ import annotations
import ast,fcntl,hashlib,json,os,re,secrets,stat,subprocess,tempfile,time
from pathlib import Path
from li.haven_guard import guard,private_outbound
from li.goal_recipes import recipe

HELP="""Herizon goals · local drafts
/goal create a Python script to inventory files and report duplicates as CSV
/goal write a Bash system health report with JSON output
/goal plan a migration to Linux
/goal status · /goal list · /goal resume ID · /goal cancel ID
Reporting tools use tested templates. Other drafts use Herizon. If a plan fails quality checks, a labeled built-in guide provides suggested milestones. I save progress privately under ~/.local/state/herizon/goals. No generated code runs automatically. Review the file before using it."""
def is_goal(text):
    return bool(re.match(r'^/goal(?:\s|$)',text.strip(),re.I))

def write(folder,name,body,replace=False):
    dest=folder/name
    fd,tmp=tempfile.mkstemp(prefix='.draft-',dir=folder)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(body.encode())
            f.flush()
            os.fsync(f.fileno())
        if replace:os.replace(tmp,dest)
        else:os.link(tmp,dest)
    finally:
        Path(tmp).unlink(missing_ok=True)
def root():
    d=Path.home()/'.local/state/herizon/goals'
    d.mkdir(mode=0o700,parents=True,exist_ok=True)
    meta=d.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid!=os.getuid() or meta.st_mode&0o077 or d.resolve()!=d:
        raise ValueError('Use a private goals directory owned by your account.')
    return d
def read(path):
    st=path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_size>262144:raise ValueError('Invalid saved goal.')
    return path.read_text()
def folders(base):
    for p in sorted(base.iterdir(),reverse=True):
        if re.fullmatch('[0-9]{16}-[a-f0-9]{8}',p.name) and not p.is_symlink() and p.is_dir() and (p/'state.json').is_file():yield p
def load(d):
    s=json.loads(read(d/'state.json'))
    if s['id']!=d.name or s['output'] not in ('draft.py','draft.sh','plan.md','file_inventory.py','system_health.sh','csv_summary.py'):raise ValueError('Invalid saved state.')
    return s
def save(d,s):
    write(d,'state.json',json.dumps(s,indent=2),True)
def summary(d,s):
    count=len(s['parts'])
    lines=[f"Goal {s['id']} · {s['state']} · {count}/{len(s['steps'])} steps",s['goal'],s['source']]
    if (d/'cancel').exists() and s['state']=='working':lines.append('Cancellation requested.')
    if 'digest' in s:
        body=read(d/s['output'])
        if hashlib.sha256(body.encode()).hexdigest()!=s['digest']:lines.append('File changed after creation. Checks are no longer current.')
        lines.extend([str(d/s['output']),f'{len(body.splitlines())} lines. '+s['check'],'Review before use. Nothing ran.'])
    elif s.get('why'):lines.append(s['why'])
    return '\n'.join(lines)
def check(name,body):
    if not body.strip():return False,'Empty result.'
    if name.endswith('.py'):
        try:
            tree=ast.parse(body)
            if not tree.body:return False,'No Python statements.'
            compile(tree,'<draft>','exec')
        except (SyntaxError,ValueError,RecursionError) as e:return False,'Python syntax failed near line '+str(getattr(e,'lineno','?'))
    elif name.endswith('.sh'):
        try:
            result=subprocess.run(['/bin/bash','--noprofile','--norc','-n'],input=body,text=True,env={'PATH':'/usr/bin:/bin'},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=4)
            if result.returncode:return False,'Bash syntax failed.'
        except subprocess.TimeoutExpired:return False,'Bash parser timed out.'
    else:return True,'Draft plan. Verify every recommendation.'
    return True,'Syntax check passed. Behavior has not been verified on your files.'
class DraftRejected(ValueError):
    """Only safe, fixed reasons may be persisted. Never include generated text."""

_QUESTIONS={
    'Objective and constraints':'What tangible outcome should we aim for, and what two constraints should we check?',
    'Preparation':'Which specific supplies and preparations are needed before starting?',
    'Steps':'What should we do first, next, and on a regular schedule?',
    'Verification':'What can we observe or measure to check whether this plan works?',
    'Recovery':'What specific problem might occur and how should we correct it?'
}

def _tokens(text):
    return re.findall(r'[^\W_]+',text.casefold())

def validate_plan(goal,part,prior):
    words=_tokens(part)
    normalized=' '.join(words)
    if len(words)<8 or len(set(words))<6:
        raise DraftRejected('Herizon returned too little detail for a useful section.')
    if re.search(r'\b(?:your (?:project|task|goal) is (?:now )?(?:complete|done|finished)|(?:i|we|you) (?:have )?(?:already )?(?:shared|posted|completed|installed|executed)|my name is haven|i am haven|as an ai|let me know if|write (?:only|a short|this section)|return plain source|earlier draft ending)\b',normalized):
        raise DraftRejected('Herizon returned boilerplate or claimed work was done.')
    if 'source code' in normalized and not re.search(r'\b(?:code|coding|software|programming|developer|repository)\b',goal,re.I):
        raise DraftRejected('Herizon returned unrelated instructions.')
    grams=set()
    for i in range(len(words)-5):
        phrase=tuple(words[i:i+6])
        if phrase in grams:raise DraftRejected('Herizon repeated part of the section.')
        grams.add(phrase)
    for saved in prior:
        previous=_tokens(saved.partition('\n\n')[2])
        other={tuple(previous[i:i+6]) for i in range(len(previous)-5)}
        if grams and len(grams & other)>=0.45*len(grams):
            raise DraftRejected('Herizon repeated an earlier section.')
    goalwords=set(_tokens(goal))
    ignored=set('plan make create write prepare with from about that this small steps help project into should want would like could have need include including schedule using please'.split())
    topic={w for w in goalwords-ignored if len(w)>=4}
    if topic and not any(w[:5] in {x[:5] for x in words} for w in topic):
        raise DraftRejected('Herizon did not address the requested topic.')
    if len(set(words)-goalwords)<5 or normalized.startswith(' '.join(_tokens(goal))+' what '):
        raise DraftRejected('Herizon repeated the request without a useful answer.')

PLAN_SOURCE='Built-in planning guide · model draft withheld'
def plan_sections(goal):
    """Five hand-authored milestones, each with a test. No model prose is reused."""
    if private_outbound(goal) or guard(goal):raise ValueError('Review the goal.')
    clean=' '.join(goal.split()).replace(chr(96),"'")
    text=clean.casefold()
    def quote(value):return chr(96)+' '+value+' '+chr(96)
    clauses=[x.strip(' .,;') for x in re.split(r'\s+(?:and then|then|and|with|including|plus)\s+|[,;]\s+',clean,flags=re.I) if x.strip(' .,;')]
    main=quote(clauses[0] if clauses else clean)
    requirements=', '.join(map(quote,clauses[1:])) or main
    if re.search(r'\b(?:garden(?:ing)?|raised beds?|vegetable plots?)\b',text):
        rows=[
            ('Map the site','Confirm permission, measure the available ground and mark sunlight, paths and the water source on a sketch.','A volunteer can locate the growing area and reach the tap.'),
            ('Prepare one trial bed','Mark out one raised bed or planting row. Check soil suitability, list materials and compare their cost with the agreed budget.','Every planting spot is reachable from a path without stepping on the soil.'),
            ('Set the watering schedule','Assign a morning checker and a backup for each day of the first week. Check soil moisture first. Water at the roots only when needed and note rainfall.','All seven days have coverage and a shared place to record each check.'),
            ('Review the first week','Compare soil moisture and plant condition across the bed. Ask the volunteers which shifts were hard to cover.','Record one observation per day and agree on adjustments before expanding.'),
            ('Cover missed shifts','Give the backup the site contact and access instructions. If water or coverage fails, pause new planting and reassign checks.','Walk through a missed morning with the backup and confirm the next check.')]
    elif re.search(r'\b(?:migration|migrate|move|switch|transfer|backups?|restore)\b',text) and re.search(r'\b(?:linux|windows|files?|photos?|data|disk|system|laptop|computer|server|backup)\b',text):
        rows=[
            ('Inventory the original','List source folders, essential applications and the destination. Record file counts, free space and any compatibility questions.','For each required item identify a destination or a blocker.'),
            ('Prove recovery first','Prepare a separate backup. Restore sample files to a new folder and open them without touching the originals.','The samples match the original sizes and checksums.'),
            ('Run a small trial','Copy a representative folder into an isolated test location. Try opening its most important files in the destination applications.','Document which formats, permissions and settings worked.'),
            ('Compare before switching','Compare the file list, checksums and one complete everyday workflow on both systems.','No required file is missing and the workflow can be repeated.'),
            ('Keep a return path','Keep the original intact. If a check fails, stop the migration, return to the original and record the first discrepancy.','Demonstrate access to the original before deciding on a cutover.')]
    elif re.search(r'\b(?:workshop|conference|meetup|event|seminar|webinar|fundraiser)\b',text):
        rows=[
            ('Define the audience','Write a one-sentence invitation describing who should attend and what they will take away.','A potential attendee can explain the purpose and time commitment.'),
            ('Check logistics','Confirm capacity, accessibility, equipment and a backup venue or remote link. Draft a cost estimate.','Each expense and room requirement has an owner and a limit.'),
            ('Rehearse the agenda','Assign a host, timekeeper and backup. Walk through arrival, the main activity, questions and closing.','The rehearsal fits the reserved time with room for questions.'),
            ('Test the attendee experience','Ask someone unfamiliar with the event to follow the invitation and find the venue or joining instructions.','They can join without asking the organizer for directions.'),
            ('Prepare for cancellations','Draft a fallback notice and a revised agenda for a missing speaker or venue.','The backup host can identify the decision time and contact route.')]
    else:
        rows=[
            ('Define the smallest result',f'For {main}, describe one observable result and who will review it. Record the starting point before changing anything.','Write one example that counts as success and one that falls short.'),
            ('Turn requirements into a checklist',f'List the inputs, constraints and dependencies for {requirements}. Mark each available, missing or awaiting permission.','Give every missing item a next action and an owner.'),
            ('Make a small example',f'Spend one short session on a reversible sample for {main}. Record the time, inputs and first obstacle.','Keep a sample or rehearsal note that another person can inspect.'),
            ('Check the result',f'Compare the example with {requirements}. Mark each requirement met or unmet and attach the observation that supports it.','Repeat the check on a second example and identify any differences.'),
            ('Decide what comes next','If a check failed, keep the starting point intact and retry the smallest failed part. Otherwise schedule the next increment.','Record a decision, the next action, its owner and a review date.')]
    intro='# Planning guide\n\n'+PLAN_SOURCE+'\n\nRequested goal: '+quote(clean)+'\n\nSuggested steps only. No work has been carried out.\n\n'
    sections=[f'## {i}. {title}\n\n{action}\n\n**Acceptance check** — {test}\n\n' for i,(title,action,test) in enumerate(rows,1)]
    sections[0]=intro+sections[0]
    if len(clauses)>1:
        sections[3]+=f'Check the original requirements individually: {requirements}.\n\n'
    return sections

def work(d,s,generate,stopped):
    with open(d/'state.json','rb') as state:
        # Lock a stable inode across atomic state replacements.
        fd=os.open(d,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return 'This goal is already running.'
            s=load(d)
            if 'digest' in s:return summary(d,s)
            if s['state']=='cancelled':(d/'cancel').unlink(missing_ok=True)
            s.update(state='working',why='')
            save(d,s)
            def cancelled():return stopped() or (d/'cancel').exists()
            try:
                preset=recipe(s['goal']) if s['source']=='Built-in reporting template' else None
                if s['source']=='Built-in reporting template' and (not preset or preset[0]!=s['output']):
                    raise ValueError('The template changed.')
                guide=plan_sections(s['goal']) if s['source']==PLAN_SOURCE and s['output']=='plan.md' else None
                while len(s['parts'])<len(s['steps']):
                    i=len(s['parts'])
                    if cancelled():break
                    step=s['steps'][i]
                    if guide:
                        part=guide[i]
                    elif preset:
                        chunks=preset[1].splitlines(keepends=True)
                        part=''.join(chunks[i*48:(i+1)*48])
                    else:
                        context='\n'.join(s['parts'])[-1100:]
                        prompt=f"Objective: {s['goal']}\nTarget: {s['output']}\nEarlier draft ending:\n{context}\nWrite this section only: {step}. Keep it concise. Do not repeat prior sections."
                        if s['output']=='plan.md':
                            prompt=f"Planning question: I want to {s['goal'].rstrip('.?!')}. {_QUESTIONS[step]} Mention the topic and give two concrete sentences."
                        part=generate(prompt)
                        if not isinstance(part,str) or not part.strip():raise ValueError('No text received.')
                        part=re.sub(r'^'+chr(96)*3+r'\w*\s*\n?|'+chr(96)*3+r'\s*$','',part.strip())
                        if private_outbound(part) or not part.strip():raise DraftRejected('No private-safe draft was returned.')
                        if s['output']=='plan.md':
                            try:validate_plan(s['goal'],part,s['parts'])
                            except DraftRejected:
                                if cancelled():break
                                guide=plan_sections(s['goal'])
                                s.update(source=PLAN_SOURCE,parts=[],steps=[next(x for x in section.splitlines() if x.startswith('## '))[3:] for section in guide])
                                save(d,s)
                                continue
                            part='## '+step+'\n\n'+part+'\n'
                        elif any(part.strip()==old.strip() for old in s['parts']):raise DraftRejected('Herizon repeated an earlier section.')
                        else:part=part+'\n\n'
                    if cancelled():break
                    if sum(map(len,s['parts']))+len(part)>96000:raise ValueError('Draft is too large.')
                    s['parts'].append(part)
                    save(d,s)
                if cancelled():
                    s['state']='cancelled'
                    s['why']='Progress retained. Use /goal resume '+d.name
                else:
                    body=''.join(s['parts'])
                    valid,note=check(s['output'],body)
                    if not valid:
                        s.update(state='needs review',why=note+' See '+str(d/'draft.txt'))
                        write(d,'draft.txt',body,True)
                    else:
                        output=d/s['output']
                        if not output.exists():write(d,s['output'],body)
                        if read(output)!=body:raise ValueError('A file already exists.')
                        s.update(state='ready for review',digest=hashlib.sha256(body.encode()).hexdigest(),check=note)
            except (OSError,ValueError,RuntimeError,TimeoutError) as exc:
                s['state']='cancelled' if cancelled() else 'paused'
                s['why']='Progress retained. Review the goal and use /goal resume '+d.name
                if s['state']=='paused':
                    reason=str(exc) if isinstance(exc,DraftRejected) else 'The local draft could not be completed.'
                    s['why']=reason+' '+s['why']
            save(d,s)
            return summary(d,s)
        finally:os.close(fd)
def run(text,generate,stopped=lambda:False):
    if not is_goal(text):raise ValueError('Not a goal')
    subject=text.strip()[5:].strip()
    if subject.lower() in ('','help','?'):return HELP
    base=root()
    if subject.lower()=='list':
        return '\n'.join(f"{d.name} · {load(d)['state']} · {load(d)['goal'][:70]}" for d in list(folders(base))[:15]) or 'No saved goals.'
    cmd,_,key=subject.partition(' ')
    if cmd.lower() in ('status','resume','cancel'):
        key=key.strip()
        d=next((d for d in folders(base) if not key or d.name==key),None)
        if not d:return 'No matching goal. Try /goal list.'
        s=load(d)
        if cmd.lower()=='status' or 'digest' in s:return summary(d,s)
        if cmd.lower()=='cancel':
            write(d,'cancel','stop',True)
            return 'Stop requested for '+d.name+'. The current model call may finish first.'
        return work(d,s,generate,stopped)
    if len(subject.encode())>850 or any(ord(c)<32 for c in subject):return 'Please use one short goal on a single line.'
    if private_outbound(subject) or guard(subject):return guard(subject) or 'Remove private information before saving a goal.'
    preset=recipe(subject)
    if preset:
        name,body=preset
        steps=['Assemble section '+str(i+1) for i in range((len(body.splitlines())+47)//48)]
    elif re.search(r'\b(?:python|bash|shell script)\b',subject,re.I):
        name='draft.py' if re.search(r'\bpython\b',subject,re.I) else 'draft.sh'
        steps=['Imports and configuration','Input handling and validation','Core functions','Main flow and error handling','Entry point']
    else:
        name='plan.md'
        steps=['Objective and constraints','Preparation','Steps','Verification','Recovery']
    ident=f'{time.time_ns()//1000:016d}-'+secrets.token_hex(4)
    d=base/ident
    d.mkdir(mode=0o700)
    s=dict(id=ident,goal=subject,state='planned',steps=steps,parts=[],output=name,source='Built-in reporting template' if preset else 'Herizon local draft')
    save(d,s)
    return work(d,s,generate,stopped)

def reply(answer):
    return dict(state='advisory',request_state='complete',message='Herizon goals · local only',answer=answer,actions=[],citations=[],heads={})

if __name__=='__main__':
    import sys
    from li.os_controller import CommandCenter
    controller=CommandCenter()
    try:
        result=controller.request('/'+'goal '+' '.join(sys.argv[1:]))
        print(result.get('answer') or result.get('message'))
    except KeyboardInterrupt:
        controller.cancel_pending()
        print('Progress saved. Check herizon-goal status.')
        raise SystemExit(130)
    finally:
        controller.close()
