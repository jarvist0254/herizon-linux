"""Local project review. Never evaluate a model-supplied filename or shell command."""
import hashlib, os, re, secrets, shlex, stat, time
from pathlib import Path
from li.rc_commands import reply
from li.haven_goals import root, write

def desktop():
    home=Path.home()
    cfg=Path(os.environ.get('XDG_CONFIG_HOME') or home/'.config')/'user-dirs.dirs'
    path=home/'Desktop'
    if cfg.exists():
        for row in cfg.read_text().splitlines():
            if re.match(r'^\s*XDG_DESKTOP_DIR\s*=',row):
                fields=shlex.split(row.split('=',1)[1],comments=True)
                if len(fields)!=1:raise ValueError('Invalid XDG Desktop setting')
                value=fields[0]
                path=home/value[6:] if value.startswith('$HOME/') else Path(value)
    if (not path.is_absolute() or path.resolve()!=path or path==home or
        any(not c.isprintable() for c in str(path)) or not path.is_dir() or path.stat().st_uid!=os.getuid()):
        raise ValueError('Set an existing, owned XDG Desktop directory and retry')
    return path

def identity(path):
    s=path.stat()
    return s.st_dev,s.st_ino

def digest(data):return hashlib.sha256(data).hexdigest()

def stage(c,request):
    from li.rc_artifact import generate,validate
    c._project=None
    c._stop_goal.clear()
    stop=c._stop_goal.is_set
    old=c._stream.callback
    def infer(prompt):
        if stop():raise InterruptedError()
        result=c._operation('explain',{'query':prompt,'draft':True})
        if stop():raise InterruptedError()
        if result.get('actions') or result.get('request_state')!='complete' or not result.get('answer'):
            raise RuntimeError('Local model unavailable. Check /doctor')
        return result['answer']
    folder=None
    try:
        c._stream.callback=None
        key=secrets.token_hex(12)
        folder=root()/('project-'+key)
        folder.mkdir(mode=0o700)
        def state(label):write(folder,'status',label,True)
        state('planned')
        state('drafting')
        requested=re.findall(r'(?<!\S)([^\s]+\.py)\b',request)
        if len(requested)>1 or (requested and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.py',requested[0])):
            raise ValueError('Use a simple .py filename without a path')
        if re.search(r'(?i)\b(?:calculator|game|scraper|web server|keylogger|rename files|password manager)\b',request):
            raise ValueError('Supported Python projects are a word counter, unit converter, multiplication quiz or task report')
        product=generate(request,infer,stop)
        if stop():raise InterruptedError()
        code=product['code']
        state('validating')
        validate(code)
        name=requested[0] if requested else product['filename']
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.py',name):
            raise ValueError('Invalid Python filename')
        if stop():raise InterruptedError()
        draft=folder/'draft.py'
        write(folder,draft.name,code)
        data=code.encode()
        if draft.read_bytes()!=data:raise ValueError('Draft verification failed')
        dest=desktop()/name
        if os.path.lexists(dest):raise FileExistsError(str(dest))
        review=f'Create {dest} as your account. No overwrite or execution.\n{len(code.splitlines())} lines, {len(data)} bytes, SHA-256 {digest(data)}\nReview source: {draft}'
        if stop():raise InterruptedError()
        state('awaiting approval')
        c._project=(key,c.session_id,time.monotonic(),draft,dest,identity(dest.parent),digest(data),review)
        info=product['diagnostics']
        r=reply(f"{product['description']}\nSource: {info['provenance']}. Model: {info['model_status']}. Length is approximate.\nValidated draft. {review}\n/run {key} to review and confirm, or /cancel.",request_state='complete',project_id=key,diagnostics=product.get('diagnostics'))
        r['heads']={'route':'python_project'}
        return r
    except Exception as exc:
        error='Cancelled' if stop() else str(exc)[:250] or type(exc).__name__
        if folder and folder.is_dir():
            try:write(folder,'status','cancelled' if stop() else 'failed',True)
            except OSError:pass
            if (folder/'draft.py').exists():error+=f". Private draft: {folder/'draft.py'}"
        return reply(f'No Desktop file saved. {error}. Check the target and retry.',130 if stop() else 3)
    finally:c._stream.callback=old

def commit(c,key):
    from li.rc_artifact import validate
    pending,c._project=c._project,None
    if not pending or pending[0]!=key or pending[1]!=c.session_id or time.monotonic()-pending[2]>900:
        return reply('Missing or expired review. Generate another draft.',4)
    _,_,_,draft,dest,expected,sha,_=pending
    linked=False
    try:
        if desktop()!=dest.parent:raise ValueError('Desktop changed')
        data=draft.read_bytes()
        if digest(data)!=sha:raise ValueError('Draft changed')
        validate(data.decode())
        fd=os.open(dest.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        tmp='.herizon-'+secrets.token_hex(16)
        try:
            s=os.fstat(fd)
            if (s.st_dev,s.st_ino)!=expected:raise ValueError('Desktop changed')
            write(draft.parent,'status','writing',True)
            handle=os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600,dir_fd=fd)
            try:
                with os.fdopen(handle,'wb') as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                if c._stop_goal.is_set():raise InterruptedError('Cancelled')
                os.link(tmp,dest.name,src_dir_fd=fd,dst_dir_fd=fd,follow_symlinks=False)
                linked=True
            finally:os.unlink(tmp,dir_fd=fd)
            os.fsync(fd)
            with os.fdopen(os.open(dest.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd),'rb') as saved:
                if not stat.S_ISREG(os.fstat(saved.fileno()).st_mode):raise ValueError('Target changed')
                result=saved.read(len(data)+1)
            if identity(desktop())!=expected or result!=data:raise ValueError('Readback mismatch')
            validate(result.decode())
        finally:os.close(fd)
        write(draft.parent,'status','verified complete',True)
        return reply(f'Verified complete: {dest}\n{len(result)} bytes, SHA-256 {digest(result)}\nRun after review: python3 {shlex.quote(str(dest))}',saved_path=str(dest),sha256=sha)
    except Exception as exc:
        try:write(draft.parent,'status','unverified' if linked else 'failed',True)
        except OSError:pass
        msg=f'Check {dest}. Save unverified' if linked else 'No new file created'
        return reply(f'{msg}. {exc}. Draft: {draft}',3)
