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
    _cmd('/diagnostics','Run the same checks as /doctor'),
    _cmd('/new','Start a separate conversation','session'),
    _cmd('/reset','Start a new conversation without deleting the old one','session'),
    _cmd('/history','List session IDs and current transcript'),
    _cmd('/resume <id>','Switch to an existing conversation','session',example='/resume main'),
    _cmd('/clear','Clear only this view','view'),
    _cmd('/forget <id>','Delete one saved conversation','delete','local confirmation','/forget main'),
    _cmd('/memory','Show saved personal notes','read','current user'),
    _cmd('/explain <command>','Explain a shell command without running it',example='/explain ls -la'),
    _cmd('/find <query>','Search the configured local scope','read','approved search folders','/find "project notes"'),
    _cmd('/plan <goal>','Preview an application or storage action','preview','registered target','/plan open terminal'),
    _cmd('/desktop [status|active|screen|files|editor|approve CODE|cancel]','Inspect the focused app, explain file access or review opening Text Editor','review','local X11 user and one-time code','/desktop active'),
    _cmd('/noca [status|capabilities|diagnostics|editor|test|cancel]','Check NOCA, inspect an isolated blank editor or run its self-test','diagnostic','optional local controller','/noca capabilities'),
    _cmd('/goal <task|list [saved]|status ID|resume ID|refine ID change>','Describe a Python project or refine one step','draft','private goals folder','/goal write a Python script that prints the cube of an integer'),
    _cmd('/goals','List projects and check draft, save and run status'),
    _cmd('/review [id]','Inspect source, path, size and execution state','read','original client','/review <project-id>'),
    _cmd('/confirm [id]','Review a project without saving or running it','review','separate approval','/confirm <project-id>'),
    _cmd('/save [id]','Review creating a new Python file on your Desktop','write','local confirmation, no overwrite','/save <project-id>'),
    _cmd('/run <id> [input]','Review one sandboxed Python run or an action from /plan','review','local confirmation','/run <project-id> 42'),
    _cmd('/cancel [id]','Cancel a project or stop this client’s pending work','cancel','original client','/cancel'),
    _cmd('/exit','Close the terminal session or hide chat','view'),
)
INDEX={c.name:c for c in COMMANDS}
def help_text(name=''):
    if name.strip():
        cmd=INDEX.get('/'+name.strip().lower().lstrip('/'))
        if not cmd:return 'Unknown command. Use /help to list available commands.'
        return (f'{cmd.syntax}\n{cmd.goal}\nExample: {cmd.example}\nPermission: {cmd.permission}\nEffect: {cmd.effect}')
    out=[]
    boundaries=[('Discover','/help'),('Conversations','/new'),('Tools','/explain'),('Projects','/goal'),('Controls','/cancel')]
    starts=[COMMANDS.index(INDEX[name]) for _,name in boundaries]+[len(COMMANDS)]
    for i,(title,_) in enumerate(boundaries):
        group=COMMANDS[starts[i]:starts[i+1]]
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
    if name=='/cancel':
        if args:return reply('No matching project. Check /goals.',4)
        result=c.cancel_pending()
        return reply(result['message'],3 if result['state']=='uncertain' else 0)
    if name=='/reset':name='/new'
    if name=='/diagnostics':name='/doctor'
    if name in ('/new','/resume','/history','/forget','/clear'):
        return c._session_command(name,args)
    if name=='/heads':return reply(heads()+'\nGrounded generator is a separate component.')
    if name=='/capabilities':
        return reply('I’m Herizon. I can answer questions offline, explain commands and look up the local manual. '
                     'I can search approved folders with /find, draft Python with /goal, and show work with /goals.\n'
                     'You can review a sandboxed /run and a separate /save to your Desktop. '
                     'I can inspect the focused app with /desktop active or propose registered actions with /plan. '
                     'Changes require approval. I cannot execute arbitrary shell commands.\n'
                     'NVIDIA NOCA is optional. Check /noca capabilities. Use /help for commands or /doctor for status.')
    if name=='/desktop':
        result=c.desktop.query(args)
        r=reply(result['answer'],0 if result['ok'] else 4,desktop_state=result['state'],backend=result['backend'])
        r['heads']={'route':'desktop'}
        return r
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
            if name=='/noca':
                r=reply(n['answer'],0 if n.get('ok') else 3,backend=n.get('backend'),noca_state=n.get('state'))
                r['heads']={'route':'noca'}
                return r
        cfg=Path('/opt/herizon/controller/controller.json')
        try:
            data=json.loads(cfg.read_text())
            model=f"{data['file']} · llama-server · CPU · SHA-256 {data['sha256']}"
        except (OSError,TypeError,KeyError,ValueError):
            return reply('Missing or invalid local model configuration. Restore the signed runtime package.',3)
        if name=='/model':return reply(model)
        status=c.status()
        ok=status.get('service_state') not in ('unavailable','failed','stopped') and bool(status.get('ai_enabled'))
        worker='running' if status.get('model_worker') else 'idle' if 'model_worker' in status else 'unknown'
        lines=[f"Session {c.session_id} · service {status.get('service_state','unknown')} · AI enabled: {status.get('ai_enabled',False)}",
               model+f" · worker: {worker}",n['answer']]
        if status.get('service_state')=='available' and status.get('chat_api')!=2:
            lines.append('Different service version. Finish any work, then restart Herizon assistance or sign out and back in.')
            ok=False
        if name=='/doctor':
            try:
                from li.os_local_models import checked_model
                checked_model(cfg)
                import os
                binary=Path('/opt/herizon/llama/llama-server')
                if not binary.is_file() or not os.access(binary,os.X_OK):raise FileNotFoundError()
                lines.append('Verified local Qwen artifact and found llama-server.')
            except (OSError,ValueError):
                lines.append('Model verification failed. Restore the AI files from verified Herizon installation media.')
                ok=False
        if not ok:lines.append('Check Pause assistance, then systemctl --user status herizon-assistance.service.')
        return reply('\n'.join(lines),0 if ok else 3)
    if name=='/run':
        if not args:return reply(help_text(name),2)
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

