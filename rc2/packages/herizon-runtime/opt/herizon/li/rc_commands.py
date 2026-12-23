"""One command contract for Qt, terminal, voice and offline documentation."""
from typing import NamedTuple
import json
import shlex
import re
from pathlib import Path

class Command(NamedTuple):
    name: str
    goal: str
    syntax: str
    example: str
    permission: str
    effect: str

def _cmd(syntax,goal,effect='read',permission='current user',example=None):
    return Command(syntax.split()[0],goal,syntax,example or syntax,permission,effect)

COMMANDS=(
    _cmd('/help [command]','Browse commands or show one example',example='/help find'),
    _cmd('/capabilities','List local tools and boundaries'),
    _cmd('/status','Check service and model status'),
    _cmd('/model','Identify the configured CPU model'),
    _cmd('/heads','List advisory heads and roles'),
    _cmd('/settings','Inspect effective privacy settings'),
    _cmd('/doctor','Check runtime, model hash and NOCA'),
    _cmd('/new','Start a separate conversation','session'),
    _cmd('/history','List session IDs and current transcript'),
    _cmd('/resume <id>','Switch to an existing conversation','session',example='/resume main'),
    _cmd('/clear','Clear only this view','view'),
    _cmd('/forget <id>','Delete one saved conversation','delete','local confirmation','/forget main'),
    _cmd('/memory','Show saved personal notes','read','current user'),
    _cmd('/explain <command>','Explain a shell command without running it',example='/explain ls -la'),
    _cmd('/find <query>','Search the configured local scope','read','approved search folders','/find "project notes"'),
    _cmd('/plan <goal>','Preview an application or storage action','preview','registered target','/plan open terminal'),
    _cmd('/run <action-id>','Review a pending proposal from this client','review','local confirmation','/run <id from /plan>'),
    _cmd('/goal <task>','Draft a project. Use /run ID to review a Python Desktop save','draft','private goals folder','/goal list'),
    _cmd('/noca [status|capabilities|diagnostics|test|cancel]','Inspect the local NOCA adapter or isolated test','diagnostic','optional local controller','/noca status'),
    _cmd('/cancel','Stop this client’s pending work','cancel'),
    _cmd('/exit','Close the terminal session or hide chat','view'),
)
INDEX={c.name:c for c in COMMANDS}
def help_text(name=''):
    if name.strip():
        cmd=INDEX.get('/'+name.strip().lower().lstrip('/'))
        if not cmd:return 'Unknown command. Use /help to list available commands.'
        return (f'{cmd.syntax}\n{cmd.goal}\nExample: {cmd.example}\nPermission: {cmd.permission}\nEffect: {cmd.effect}')
    out=[]
    for title,group in [('Discover',COMMANDS[:7]),('Conversations',COMMANDS[7:13]),('Tools',COMMANDS[13:19]),('Controls',COMMANDS[19:])]:
        out.append(title+'\n'+'\n'.join(c.syntax+'  —  '+c.goal for c in group))
    return '\n\n'.join(out)

def reply(text,code=0,**extra):
    return dict(answer=text,state='error' if code else 'available',error=bool(code),code=code,
                message='Check request' if code else 'Local command',heads={},citations=[],actions=[],**extra)

def heads():
    roles=dict(answerability='evidence sufficiency',autofill_match='field fit',compatibility='app support',
        document_kind='file category',entity_kind='entity type',error='failure type',field_mapper='form mapping',
        intent='request type',plan_family='task grouping',query_route='routing',recovery='repair suggestion',
        relevance='retrieval ranking')
    root=Path('/opt/herizon/models')
    data=json.loads((root/'semantic/config.json').read_text())
    names=list(data['labels'])
    lines=[name+' — '+roles.get(name,'advisory') for name in names]
    if Path('/opt/herizon/controller/route-head/manifest.json').is_file():
        lines.append('os_route — operating system request category')
    return f'{len(lines)} configured advisory outputs. No execution authority.\n'+'\n'.join(lines)

def invoke(c,text):
    name,_,args=text.partition(' ')
    name=name.casefold()
    args=args.strip()
    if name not in INDEX:return reply(help_text(name),2)
    if name=='/help':
        return reply(help_text(args),2 if args and '/'+args.lower().lstrip('/') not in INDEX else 0)
    if name=='/exit':return reply('Session closed.',exit=True)
    if name=='/cancel':return reply(c.cancel_pending()['message'])
    if name in ('/new','/resume','/history','/forget','/clear'):
        return c._session_command(name,args)
    if name=='/heads':return reply(heads()+'\nGrounded generator is a separate component.')
    if name=='/capabilities':return reply('Offline chat, command help, local manual, scoped search, private drafts and reviewed app or storage proposals. No arbitrary shell execution.\n'+heads())
    if name=='/settings':
        p=c.preferences.load()
        return reply(f'Enabled: {p.core_enabled} · paused: {p.privacy_paused} · chat bubble: {p.chat_show}\nRetain conversations: {p.retain_conversations} · receipts: {p.retain_receipts}')
    if name in ('/noca','/doctor','/status','/model'):
        if name!='/model':
            try:
                from li.rc_noca import query
                n=query((args or 'status') if name=='/noca' else 'status')
                n['answer']='NVIDIA NOCA '+str(n.get('version','0.0.1'))+' · '+n['answer']
            except (ImportError,OSError,RuntimeError,ValueError):
                n={'ok':False,'answer':'NOCA adapter or dependencies unavailable.'}
            if name=='/noca':return reply(n['answer'],0 if n.get('ok') else 3)
        cfg=Path('/opt/herizon/controller/controller.json')
        data=json.loads(cfg.read_text())
        model=f"{data['file']} · llama-server · CPU · SHA-256 {data['sha256']}"
        if name=='/model':return reply(model)
        status=c.status()
        ok=status.get('service_state') not in ('unavailable','failed','stopped') and bool(status.get('ai_enabled'))
        lines=[f"Session {c.session_id} · service {status.get('service_state','unknown')} · AI enabled: {status.get('ai_enabled',False)}",
               model+f" · loaded: {status.get('model_loaded',False)}",n['answer']]
        if name=='/doctor':
            try:
                from li.os_local_models import checked_model
                checked_model(cfg)
                if not Path('/opt/herizon/llama/llama-server').is_file():raise FileNotFoundError()
                lines.append('Verified local Qwen artifact and found llama-server.')
            except (OSError,ValueError):
                lines.append('Model verification failed. Restore the signed runtime package.')
                ok=False
        if not ok:lines.append('Check Pause assistance, then systemctl --user status herizon-assistance.service.')
        return reply('\n'.join(lines),0 if ok else 3)
    if name=='/run':
        project=getattr(c,'_project',None)
        if project and args==project[0]:
            c._project_review=args
            return reply(project[-1],confirm_project=args)
        a=c._plans.get(args)
        if not a or args not in c._previews:return reply('No pending proposal with that ID. Use /plan again.',4)
        r=reply('Review the exact target before continuing. Nothing has run.')
        r['actions']=[a]
        return r
    if not args:return reply(help_text(name),2)
    if name in ('/find','/explain'):
        try:words=shlex.split(args)
        except ValueError:return reply('Close the quote and try again.',2)
        if name=='/find' and any(w.startswith(('/', '~')) or '..' in w.split('/') for w in words):
            return reply('Use a filename or topic within the configured search scope.',2)
        if not words or not ' '.join(words).strip():return reply(help_text(name),2)
        query='find files containing '+' '.join(words) if name=='/find' else 'explain '+args
        return c._operation('explain',{'query':query})
    if name=='/plan':
        if not re.fullmatch(r'(?i)(?:open (?:terminal|text editor|file manager|app packs)|(?:eject|mount|unmount) (?:drive|disk|usb|volume))',args):
            return reply('Supported previews: open terminal, open text editor, open file manager, open app packs, mount drive or eject drive. No shell evaluation.',2)
        return c._operation('explain',{'query':args})
    return reply('Use /help for available commands.',2)

