"""Session-scoped links to private source. Never persist an action or a review.

Saved links are discovered in /goals. Reopening one is explicit, validates the
artifact again and requires a new choice and approval in the current client.
"""
import json,os,re,time
from li import rc_artifact,rc_goal as goals,rc_project as project
from li.os_assistance_preferences import _read,_replace_json,private_directory

INDEX='python-drafts.json'
_ERRORS=(OSError,ValueError,RuntimeError,TypeError,KeyError,RecursionError)

def _read_index(c,directory,*,key=None):
    try:data=json.loads(_read(c._folder(key or c.session_id),INDEX,directory))
    except FileNotFoundError:return {}
    if (not isinstance(data,dict) or len(data)>goals.MAX_GOALS or
            any(not re.fullmatch('p-[0-9a-f]{12}',k) or not isinstance(v,dict)
                or type(v.get('time')) is not int for k,v in data.items())):
        raise ValueError('Invalid project list')
    return data

def _record(g):
    p=g.product
    return dict(folder=p['path'].parent.name,sha=p['sha'],filename=p['dest'].name,
                directory=list(p['parent_id']),state=g.state,request=g.request,
                saved=g.saved,revision=g.revision,previous=g.previous_lines,time=time.time_ns(),
                execution=g.execution)

def _write(c,directory,table):
    newest=sorted(table.items(),key=lambda pair:pair[1]['time'],reverse=True)[:goals.MAX_GOALS]
    while len(json.dumps(dict(newest),ensure_ascii=False).encode())>60000:newest.pop()
    _replace_json(c._folder(c.session_id),directory,INDEX,dict(newest))

def _load(key,row):
    from li.haven_goals import root
    name=row['filename']
    folder=row['folder']
    request=row['request']
    revision=row['revision']
    previous=row['previous']
    if (not re.fullmatch('project-[0-9a-f]{24}',folder)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.py',name)
            or row['state'] not in ('draft','partial draft')
            or type(request) is not str or len(request.encode())>4096 or goals.draft_warning(request)
            or type(revision) is not int or revision<1 or type(previous) is not int or previous<0
            or type(row['saved']) is not bool or not re.fullmatch('[0-9a-f]{64}',row['sha'])):
        raise ValueError('Invalid retained draft')
    path=root()/folder/'draft.py'
    if path.resolve()!=path or not path.parent.exists():raise ValueError('Draft moved')
    with private_directory(path.parent) as directory:
        data=_read(path.parent,'draft.py',directory)
    desk=project.desktop()
    if project.digest(data)!=row['sha'] or list(project.identity(desk))!=row['directory']:
        raise ValueError('Draft or target changed')
    code=data.decode()
    rc_artifact.validate(code)
    utility=next((k for k,v in rc_artifact._SOURCES.items() if v==code),None)
    product=dict(code=code,utility=utility,dest=desk/name,path=path,sha=row['sha'],parent_id=project.identity(desk))
    g=goals.Goal(request,goals._scope(request),key=key,product=product,state=row['state'],
                 revision=revision,previous_lines=previous,saved=row['saved'],
                 detail='Reopened private source. Review each action again.')
    # Retain only a bounded state, never stdout, approval data, or stdin.
    outcome=row.get('execution')
    if outcome in ('not run','cancelled','failed','isolated fixture checks passed',
                   'isolated run exited 0, output not automatically checked'):
        g.execution=outcome
    else:g.execution='no recorded run status'
    g.retained=row
    return g

def handle(c,text,*,allow_project=True):
    book=goals._ledger(c)
    q=' '.join(text.casefold().split())
    resume=re.fullmatch(r'/goal resume (p-[0-9a-f]{12})',q)
    retain=c.preferences.load().retain_conversations
    if resume and allow_project and retain:
        key=resume[1]
        book.review=None
        if key not in book.goals or not book.goals[key].active:
            if key not in book.goals and len(book.goals)>=goals.MAX_GOALS:
                return goals._reply('This client has reached its project limit. Start a new client and resume the session.',code=4)
            try:
                with c._lease(c.session_id) as d:
                    goal=_load(key,_read_index(c,d)[key])
                c._stop_goal.clear()
                book.goals[key]=goal
            except _ERRORS:
                return goals._reply('No matching verified draft in this conversation. Check /goals, the original draft and Desktop.',code=4)
    prior={key:getattr(g,'retained',None) for key,g in book.goals.items()}
    result=goals.handle(c,text,allow_project=allow_project)
    if result is None or not retain or c._closed or c._goal_book is not book:return result
    try:
        g=book.goals.get(result.get('project_id'))
        if g and g.product and (g.state=='cancelled' or
                (g.active and not result.get('error') and not getattr(g,'retained',None))):
            with c._lease(c.session_id) as d:
                table=_read_index(c,d)
                if prior.get(g.key)!=table.get(g.key):
                    g.state='expired'
                    return goals._reply('This project changed in another client. Reopen it with /goal resume '+g.key+'.',g,4)
                if not g.active:table.pop(g.key,None)
                else:table[g.key]=_record(g)
                _write(c,d,table)
                g.retained=table.get(g.key)
        elif q in ('/goals','/goal list','/goal status') or 'No Python goals in this session.' in result.get('answer',''):
            with c._lease(c.session_id) as d:
                table=_read_index(c,d)
            others=[key for key in table if key not in book.goals or not book.goals[key].active]
            if others:
                result['answer']=result['answer'].replace('No Python goals in this session.','No active Python goals in this client.')
                result['answer']+='\nRetained drafts in this conversation. Reopen to inspect, then choose an action:\n'
                result['answer']+='\n'.join('/goal resume '+key for key in others)
    except _ERRORS:
        result['answer']+='\nSession links unavailable. Check private storage. Keep this client open for review.'
    return result

def finish(c,token,approved):
    book=goals._ledger(c)
    review=book.review
    g=book.goals.get(review.key) if review else None
    if not approved or not g or not getattr(g,'retained',None):
        return goals.finish(c,token,approved)
    # Compare under the same session lease as edit, cancellation and /forget.
    result=None
    try:
        with c._lease(c.session_id) as d:
            table=_read_index(c,d)
            if table.get(g.key)!=g.retained or not c.preferences.load().retain_conversations:
                raise ValueError('Retained project changed')
            result=goals.finish(c,token,approved)
            if result.get('saved_path') or (review.action=='run' and
                    g.execution!=g.retained.get('execution','not run')):
                table[g.key]=_record(g)
                _write(c,d,table)
                g.retained=table[g.key]
            return result
    except _ERRORS:
        book.review=None
        if result:
            result['answer']+='\nThe session link could not be refreshed.'
            return result
        g.state='expired'
        return goals._reply('The retained draft is busy, changed or unavailable. Nothing approved. Check /goals.',g,4)
