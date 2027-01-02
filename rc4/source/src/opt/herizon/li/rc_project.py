"""Local project review. Never evaluate a model-supplied filename or shell command."""
import hashlib, os, re, secrets, shlex, stat
from pathlib import Path
from li.rc_commands import reply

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

def publish_path(code, name):
    from li.haven_goals import root, write
    folder=root()/('project-'+secrets.token_hex(12))
    folder.mkdir(mode=0o700)
    write(folder,'draft.py',code)
    write(folder,'status','Private draft copy. Use /goals in the original live session for current status.',True)
    return folder/'draft.py'


def numeric_pair_hint(request, prior=None):
    """A draft hint only. Never change the brief or supply a runtime sample."""
    import ast, keyword
    from li.rc_artifact import input_layout
    text=request.casefold()
    if input_layout(text) not in ('','space','line') or re.search(
            r"\b(?:no|not|never|without|don't|avoid|strings?|text|names?|words?|characters?|"
            r"dates?|labels?|digits?|codes?|separate|multiline|csv|comma|tabs?|prompts|decimal|"
            r"fractions?|complex|bool|currency|separately)\b",text):
        return ''
    latest=text.rsplit('\nrevision: ',1)[-1]
    pair=re.search(r'\b(?:reads?|asks? for|takes?|accepts?|inputs?|prompt for) ([a-z]{2,24}) and '
                   r'([a-z]{2,24})[, ]+(?:and |then |and then )?(?:print|show|output|display|'
                   r'compute|calculate|return)s? (.+)',latest)
    if not pair:return ''
    left,right,operation=pair.groups()
    if left==right or any(keyword.iskeyword(x) or x in ('input','print','map','int','float','sum')
                          for x in (left,right)):return ''
    rate=re.search(r'\b'+left+r' per '+right.removesuffix('s')+r's?\b',operation)
    if not rate and not re.match(r'(?:the |their |a )?(?:sum|product|rate|ratio|difference|quotient)\b',operation):
        return ''
    integer=re.search(r'\b(?:ints?|integers?|whole numbers?)\b',text)
    real=re.search(r'\b(?:floats?|floating point|decimals)\b',text)
    if real and integer:return ''
    kind='int' if integer else 'float'
    if prior:
        tree=ast.parse(prior)
        readers=[x for x in ast.walk(tree) if isinstance(x,ast.Name) and x.id=='input']
        if readers and not (integer or real):
            # Preserve only unmistakably numeric input. Skip mixed and untyped readers.
            casts=[]
            for x in ast.walk(tree):
                if not isinstance(x,ast.Call) or not isinstance(x.func,ast.Name) or not x.args:continue
                a=x.args[0]
                if x.func.id in ('int','float') and isinstance(a,ast.Call) and isinstance(a.func,ast.Name) and a.func.id=='input':
                    casts.append(x.func.id)
                if x.func.id=='map' and len(x.args)==2 and isinstance(a,ast.Name) and a.id in ('int','float') and any(
                        n is reader for n in ast.walk(x.args[1]) for reader in readers):
                    casts.append(a.id)
            if len(casts)!=len(readers) or len(set(casts))!=1:return ''
            kind=casts[0]
    return (f'\nRead the requested fields in this order on one line: {left}, {right} = map({kind}, input().split()). '
            'Use the requested units and labels throughout the calculation and output.')


def labeled_input(code, sample):
    """Resolve a spoken numeric list only against ordered, named Python inputs.

    Do not infer units, convert values, reorder fields, or evaluate draft code.
    Return None for ambiguous labeled input. Explicit stdin bypasses this parser.
    """
    import ast
    number=r'[+-]?\d+(?:\.\d+)?'
    pair='('+number+r') +([a-zA-Z][a-zA-Z_-]*)'
    value=sample.strip().rstrip('?!')
    if not re.match(pair+r'\b',value) or not re.search(r'(?i)\band\b|,|\d +\w+ +[+-]?\d',value):
        return sample
    parts=re.split(r' *, *(?:and +)?| +and +',value,flags=re.I)
    fields=[re.fullmatch(pair,part,flags=re.ASCII) for part in parts]
    if not (2<=len(fields)<=6 and all(fields)):
        return None
    labels=[field[2].lower() for field in fields]
    if len(set(labels))!=len(labels):
        return None
    tree=ast.parse(code)
    if sum(isinstance(x,ast.Name) and x.id=='input' for x in ast.walk(tree))!=1:
        return None
    for node in ast.walk(tree):
        if not isinstance(node,ast.Assign) or len(node.targets)!=1 or not isinstance(node.targets[0],ast.Tuple):
            continue
        targets=node.targets[0].elts
        if len(targets)!=len(labels) or any(not isinstance(t,ast.Name) or t.id.lower()!=label
                                            for t,label in zip(targets,labels)):
            continue
        expr=node.value
        if not (isinstance(expr,ast.Call) and isinstance(expr.func,ast.Name) and expr.func.id=='map'
                and len(expr.args)==2 and not expr.keywords and isinstance(expr.args[0],ast.Name)
                and expr.args[0].id in ('int','float')):
            continue
        if expr.args[0].id=='int' and any('.' in f[1] for f in fields):
            return None
        split=expr.args[1]
        if not (isinstance(split,ast.Call) and isinstance(split.func,ast.Attribute) and split.func.attr=='split'
                and not split.keywords and len(split.args)<=1):
            continue
        reader=split.func.value
        if not (isinstance(reader,ast.Call) and isinstance(reader.func,ast.Name) and reader.func.id=='input'):
            continue
        if not split.args:
            sep=' '
        elif isinstance(split.args[0],ast.Constant) and split.args[0].value in (',',' '):
            sep=split.args[0].value
        else:
            return None
        return sep.join(f[1] for f in fields)
    return None


def source_id(code):
    """Compare validated source without comments, line numbers or formatting."""
    import ast
    return digest(ast.dump(ast.parse(code)).encode())


def draft(c, request, partial=False, *, prior=None, idea=None, exclude=()):
    from li.rc_artifact import generate
    request_ids = []
    hint=numeric_pair_hint(request,prior)
    def infer(prompt):
        if c._stop_goal.is_set():
            raise InterruptedError('Cancelled')
        if hint and len((prompt+hint).encode())<=4096:prompt+=hint
        r=c._operation('explain',{'query':prompt,'draft':True})
        if r.get('request_id'):
            request_ids.append(r['request_id'])
        if r.get('request_state')!='complete' or r.get('error') or r.get('actions') or not r.get('answer'):
            raise RuntimeError('Local model unavailable or interrupted. Check /doctor')
        return r['answer']

    names=re.findall(r'(?i)(?<!\S)([^\s]+\.py)\b',request)
    if len(names)>1 or names and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.py',names[0]):
        raise ValueError('Use one simple .py filename without a path')
    if re.search(r'(?i)\b(?:save|write|create|put)\b.{0,80}\b(?:in|to|on|under)\s+(?:(?:my|the) )?(?:downloads|documents|/|~)',request):
        raise ValueError('Only a new file on your Desktop is supported')
    old=c._stream.callback
    try:
        c._stream.callback=None
        # Keep scope and destination in the original request. Only a delegated
        # task uses this unambiguous brief as model input.
        brief='make a script\n'+idea if idea else request
        product=generate(brief,infer,c._stop_goal.is_set,partial=partial,prior=prior)
    finally:
        c._stream.callback=old
    product['diagnostics']['request_ids'] = request_ids
    code=product['code']
    if exclude and source_id(code) in exclude:
        raise ValueError('The model repeated an earlier example. No new draft was saved')
    # Bind the suggested name to the actual source. A new custom script must
    # not silently point at an unrelated goal's default Desktop target.
    name=names[0] if names else product['filename']
    if not names and not product.get('utility'):
        name='herizon_script_'+digest(code.encode())[:12]+'.py'
        product['filename']=name
    dest=desktop()/name
    if c._stop_goal.is_set():
        raise InterruptedError('Cancelled')
    path=publish_path(code,name)
    data=code.encode()
    if not matches(path,data):
        raise ValueError('Private draft readback mismatch')
    product.update(path=path,dest=dest,parent_id=identity(dest.parent),sha=digest(data))
    return product


def matches(path, data):
    """Bound reads and reject replaced symlinks, pipes, devices and stale content."""
    if path.resolve()!=path or not stat.S_ISREG(path.lstat().st_mode):
        return False
    flags = os.O_RDONLY | getattr(os,'O_NOFOLLOW',0) | getattr(os,'O_NONBLOCK',0)
    with os.fdopen(os.open(path,flags | getattr(os,'O_BINARY',0)), 'rb') as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_size!=len(data):
            return False
        return stream.read(len(data)+1)==data


def verified(product):
    from li.rc_artifact import validate
    path=product['path']
    data=product['code'].encode()
    if digest(data)!=product['sha'] or not matches(path,data):
        raise ValueError('Private draft changed')
    validate(product['code'])
    return product['code']


def save_reviewed(c,product):
    from li.rc_artifact import validate
    draft,dest,expected,sha=(product[k] for k in ('path','dest','parent_id','sha'))
    linked=False
    try:
        if desktop()!=dest.parent:raise ValueError('Desktop changed')
        data=verified(product).encode()
        fd=os.open(dest.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        tmp='.herizon-'+secrets.token_hex(16)
        try:
            s=os.fstat(fd)
            if (s.st_dev,s.st_ino)!=expected:raise ValueError('Desktop changed')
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
        return reply(f'Verified save: {dest}\n{len(result)} bytes, SHA-256 {digest(result)}',saved_path=str(dest),sha256=sha)
    except Exception as exc:
        msg=f'Check {dest}. Save unverified' if linked else 'No new file created'
        return reply(f'{msg}. {exc}. Draft: {draft}',3)
