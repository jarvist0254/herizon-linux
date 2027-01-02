"""Explicit per-account facts. No saved text enters the model prompt."""
import fcntl,json,os,re,secrets,stat
from pathlib import Path
from li.haven_context import private

FIELDS='name|nickname|project|deadline|destination|meeting time|preferred language|favorite color|favorite food|favorite game|timezone|occupation|pet name'
def valid(k,v):
    return (k in FIELDS.split('|') and type(v)==str and len(v.encode())<=68
            and re.fullmatch(r"[\w][\w .':-]{0,60}",v) and not private(v)
            and not re.search(r"(?i)\d{5}|\b(?:ignore|instructions?|sudo|forget|system|run|key|login|recovery|account|ssn|card)\b",v))

def load(d):
    try:fd=os.open('facts.json',os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW,dir_fd=d)
    except FileNotFoundError:return {}
    with os.fdopen(fd,'rb') as f:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or st.st_nlink!=1 or st.st_size>8192:raise ValueError
        data=json.load(f)
        if type(data)!=dict or not all(valid(k,v) for k,v in data.items()):raise ValueError
        return data

def write(d,data):
    if not data:
        try:os.unlink('facts.json',dir_fd=d)
        except FileNotFoundError:pass
    else:
        tmp='.tmp-'+secrets.token_hex(12)
        fd=os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600,dir_fd=d)
        try:
            with os.fdopen(fd,'wb') as f:
                f.write(json.dumps(data,ensure_ascii=False).encode())
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp,'facts.json',src_dir_fd=d,dst_dir_fd=d)
        finally:
            try:os.unlink(tmp,dir_fd=d)
            except FileNotFoundError:pass
    os.fsync(d)

def _command(text):
    if not isinstance(text,str):return
    raw=' '.join(text.split())
    question='?' in raw or '？' in raw
    raw=re.sub(r'^please[ ,]+','',raw,flags=re.I).rstrip('.?!？')
    # Match the original spelling. Case folding and synonym replacement can
    # change string lengths, so never slice a value using normalized offsets.
    save=re.fullmatch(rf"remember(?: that)? (?:my )?({FIELDS}|favorite colour|project name) is (.+)",raw,re.I)
    q=raw.casefold().replace('’',"'").replace('colour','color').replace('project name','project')
    remove=re.fullmatch(rf"forget (?:my )?({FIELDS})",q)
    clear=q in ('forget all saved memories','clear saved memories')
    show=q in ('show memories','show saved memories','what do you remember about me','/memory')
    # A conversational prefix can introduce a lookup, never a write.
    from li.rc_dialogue import conversational_lookup
    lookup=conversational_lookup(q) if len(q)<=180 and '\n' not in text and '\r' not in text else q
    if re.fullmatch(r"(?:my name|what did i (?:tell you|say) my name (?:is|was))(?: again)?",lookup):
        return 'ask','name',None
    ask=re.fullmatch(rf"(?:what is|what was|what's|whats|tell me|do you remember|remind me of) my ({FIELDS}|first name)(?: again| called| now)?",lookup)
    from li.rc_dialogue import name_suggestion
    suggestion=name_suggestion(text)
    if suggestion and suggestion[0]=='user':return 'check','name',suggestion[1]
    if re.fullmatch(r"what are (?:both our names|our (?:two )?names|my name and yours)(?: again)?",lookup):
        return 'both','name',None
    if re.fullmatch(r"(?:(?:can|could|would) you )?(?:please )?(?:tell me )?"
                    r"what (?:do you think |you think )?my name is(?: again)?",q):
        return 'ask','name',None
    if q in ('what do i do for a living','what is my job','what is my profession'):return 'ask','occupation',None
    who=(lookup in ('who am i','what do you call me','do you know my name','what should you call me') or
         re.fullmatch(r'(?:(?:hey|wait|so|okay|ok)[, ]+)?(?:(?:can|could|would) you )?'
                      r'(?:(?:say|repeat) my name|what do you call me)(?: again| please)?',q))
    both=re.fullmatch(r"(?:could you |can you )?(?:repeat|tell me|remind me of) my (name|nickname)[, ]+(?:and |then )?(?:tell me )?(?:your name|yours)",q)
    if question and (save or remove or clear):return 'question',None,None
    if save:return 'save',save[1].casefold().replace('colour','color').replace('project name','project'),save[2]
    if remove:return 'remove',remove[1],None
    if clear:return 'clear',None,None
    if show:return 'show',None,None
    if both:return 'both',both[1],None
    if ask:return 'ask','name' if ask[1]=='first name' else ask[1],None
    if who:return 'who',None,None
    if q.startswith('remember '):return 'unsupported',None,None

def is_memory(text):
    """Allow the desktop to defer memory requests to the account controller."""
    return _command(text) is not None

def respond(state,ctx,text):
    command=_command(text)
    if not command:return
    action,key,v=command
    if action=='question':
        return 'No changes made. Use a direct instruction without a question mark to save or forget a detail.'
    if action=='unsupported':
        return 'Nothing saved. Try “Remember that my project is Cedar”. Supported details include '+FIELDS.replace('|',', ')+'.'
    if action=='save':
        from li.haven_notes import rejected_name
        if (private(text) or rejected_name(text) or not valid(key,v) or re.fullmatch(r"(?:\d[ .-]*){4,}",v)
                or re.search(r"(?i)\b(?:remember|forget|clear saved memories)\b",v)):
            return 'Nothing saved. Use a short non-sensitive description.'
    folder=Path(state)/'haven-memory'
    try:
        if action=='save':folder.mkdir(mode=0o700,parents=True,exist_ok=True)
        try:d=os.open(folder,os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
        except FileNotFoundError:
            if action=='clear':
                ctx.reset()
                return 'No saved memories. Working context cleared. Chat history is separate.'
            if action=='show':return 'No saved memories.'
            if action=='remove':
                ctx.notes.pop(key,None)
                if key=='nickname':ctx.notes.pop('_old_nickname',None)
                ctx.recent.clear()
                ctx.generation+=1
                return 'No saved value for that detail.'
            return _recall(ctx,{},action,key,v)
        try:
            st=os.fstat(d)
            if st.st_uid!=os.getuid() or st.st_mode&0o077:raise ValueError
            fcntl.flock(d,fcntl.LOCK_EX)
            data=load(d)
            if action=='show':return '\n'.join(k.capitalize()+': '+data[k] for k in sorted(data)) or 'No saved memories.'
            if action=='clear':
                write(d,{})
                ctx.reset()
                return 'Saved memories and working context cleared. Chat history is separate.'
            if action in ('save','remove'):
                if action=='save':data[key]=v
                else:data.pop(key,None)
                write(d,data)
                ctx.notes.pop(key,None)
                if key=='nickname':ctx.notes.pop('_old_nickname',None)
                ctx.recent.clear()
                ctx.generation+=1
                return ('Saved your '+key+' on this device.' if action=='save' else 'Forgot your '+key+'. Chat history is separate.')
            return _recall(ctx,data,action,key,v)
        finally:os.close(d)
    except (OSError,ValueError,RecursionError):
        return 'Saved memory unavailable. Check ownership and permissions in haven-memory.'

def _recall(ctx,data,action,key,v=None):
    if action=='who':
        for source in (ctx.notes,data):
            value=source.get('nickname') or source.get('name')
            if value:return 'You asked me to call you '+value+'.'
        return 'I do not know your name unless you tell me.'
    value=ctx.notes.get(key) or data.get(key)
    if action=='check':
        if not value:return 'I do not have your name in this chat.'
        return ('That matches the name I have.' if value.casefold().replace('’',"'")==v else
                'That does not match the name I have.')
    if action=='ask' and key=='name' and not value:
        nickname=ctx.notes.get('nickname') or data.get('nickname')
        if nickname:return 'You asked me to call you '+nickname+'.'
    if action=='both':
        value=ctx.notes.get(key) or ctx.notes.get('nickname') or ctx.notes.get('name') or data.get(key) or data.get('nickname')
        return ('You asked me to call you '+value+'. ' if value else 'I do not know your '+key+'. ')+'My name is Herizon.'
    return 'Your '+key+' is '+value+'.' if value else 'I do not have your '+key+' in this chat.'

