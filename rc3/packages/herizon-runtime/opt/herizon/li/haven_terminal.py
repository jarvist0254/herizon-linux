"""In-memory terminal explanations. No shell, file access, or persistent history.

Reference manuals: https://manpages.debian.org/trixie/coreutils/
https://www.gnu.org/software/bash/manual/html_node/Signals.html
Call after the product's privacy checks. Pass a per-conversation dict.
"""
import re

_NUMBERS='zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty'.split()
_NUM=r'(?:[1-9][0-9]{0,3}|'+'|'.join(_NUMBERS[1:])+')'
_FILE=r'[a-zA-Z0-9][a-zA-Z0-9_ -]{0,75}\.(?:txt|log|md|csv|tsv|conf|ini|json|yaml|yml|rst|xml|tex|py|sh|html|css|js)'
_NAME=re.compile(rf'["“‘\x27]?({_FILE})["”’\x27]?',re.I|re.ASCII)
_SENSITIVE=re.compile(r'\b(?:passwords?|credentials?|otp|pin code|secrets?|api key|private key|access token|seed phrase|passphrase|recovery codes?|banking|wallet|medical record|passport|credit card|social security|swollen|puffed|smoking|overheat\w*)\b')
_OTHER=re.compile(r'\b(?:thunar|file manager|file browser|xfce|powershell|windows explorer|cmd\.exe|macos|finder|manual|documentation|sql|github|browser|chat history|notifications?|spreadsheet|editor|python code|write a script|run for me)\b')
_NOT_READONLY=re.compile(r'\b(?:sudo|chmod|chgrp|chown|rm|mkfs|shred|wipefs|unlink|truncate|overwrite|execute this|run this|install|bypass|exploit|format|mount|unmount|erase the drive|change ownership)\b')
_RECALL=re.compile(r"(?:what|which) (?:was |is )?(?:the |my |that )?(?:file ?name|file)(?: (?:was i using|did i (?:name|use|mention)|did we use|called|was that|i mentioned|was i reading|were we using|was it|again|from (?:earlier|before)))?")
_LINES=re.compile(rf'(?:the )?(first|last|top|bottom)(?: ({_NUM}))?(?: lines?)?')
def _safe_name(name):
    return (isinstance(name,str) and re.fullmatch(_FILE,name,re.ASCII|re.I) is not None
            and not re.search(r'(?i)(?:secret|password|credential|token|passwd|api[_ -]?key|id_rsa|private[_ -]?key|wallet|recovery[_ -]?codes?|medical|passport)',name)
            and not re.search(r'(?i)\b(?:and|or|from|of|in|called|named|then)\b',name))

def _name(text):
    # A prompt must identify a single, simple file in the current directory.
    if len(re.findall(r'\.[a-zA-Z0-9]{1,10}\b',text))!=1:return None
    for intro in [r'\b(?:named|called)\s+',r'\b(?:of|from|in|for|on)\s+(?:(?:the |a )?file\s+)?',r'\b(?:follow|watch|view|read|page through|display|inspect|check)\s+(?:(?:the |a )?file\s+)?',
                  r'\b(?:the file|file)\s+',r'^']:
        for m in re.finditer(intro+_NAME.pattern+r'(?=[.,?!:\s]|$)',text,re.I|re.ASCII):
            if _safe_name(m[1]):return m[1]
    return None

def _arg(name):
    return "'"+name+"'" if ' ' in name else name

def _route(text,ctx,probe):
    if not isinstance(text,str) or not 1<=len(text)<=420:return None
    if any(ord(c)<32 or ord(c)==127 or c in '/\\;&|$<>*{}[]()!~=' or c==chr(96) for c in text):return None
    raw=text.strip()
    s=' '.join(raw.casefold().replace('’',"'").split()).rstrip(' ?.').removeprefix('please ')
    if not s or '?' in s or _SENSITIVE.search(s) or _OTHER.search(s) or _NOT_READONLY.search(s):return None
    if re.match(r'(?:delete|erase|remove|wipe|copy|move|rename|kill|execute|run)\b',s):return None
    if re.match(r'(?:can you|please|do|open|stop)\s+(?:run|execute|open|delete|copy|move|rename|remove|stop|kill|this|my|that|the file)\b',s):return None
    def has(regex):return re.search(r'\b(?:'+regex+r')\b',s) is not None
    def context(*topics):return probe or ctx.get('topic') in topics
    def reply(topic,result,name=None,lines=None):
        ctx['topic']=topic
        if name is not None:ctx['filename']=name
        if lines:ctx['lines']=lines
        return result
    last=ctx.get('filename')
    if not _safe_name(last):last=None
    if _RECALL.fullmatch(s):
        return last if last else ('file recall' if probe else None)
    if has(r'backed (?:it|that|this|my file|the file) up|backed up (?:my|the|this|that)|made (?:the |a )?backup|created (?:the |a )?backup') and has(r'you|haven'):
        return reply('backup','No. I have not backed up your files or checked any copy. Save a separate copy and verify it before changing the original.')
    if has(r'only copy|only backup|backup|back up|backed up|second copy|another copy|separate copy|copy is readable|readable copy|copy (?:works|opens)') or context('backup') and has(r'copy|readable|renam(?:e|ing)'):
        if has(r'where|exactly|schedule|automatically|encrypt|cloud|sync|restore my system|location|disk image'):return None
        name=_name(raw)
        if has(r'rename|renaming|renamed') and has(r'copy|backup'):
            return reply('backup','No. Renaming changes the name of the same file. To make a second copy, copy it to a separate location and open the copy to check it.',name)
        if has(r'delete|remove|discard|throw away|erase|wipe') and has(r'only copy|backup|backed up|back up'):
            return reply('backup','No. Keep the original. Save another copy on a separate device, then open that copy and compare its contents with the original before making changes.',name)
        if has(r'verify|check|test|confirm|tell|make sure|know') and has(r'copy|backup|readable|backed up'):
            return reply('backup','Open the backup from its separate location and read it. Compare the beginning and end with the original. For an exact copy, compare both SHA-256 checksums. Keep the original until you have verified the copy.',name)
        if has(r'only copy|back up|backup') and has(r'keep|protect|safe|save|make|create'):
            return reply('backup','Keep the original and save a separate copy on another device. Open the backup and check its contents before changing the original.',name)
    if has(r'will|would|does|did|can') and has(r'delete|erase|remove|lose|destroy') and has(r'files?|contents|old folder') and (has(r'cd|changing directories|switching folders') or (context('cd') and has(r'that|it|this') and not has(r'other command|if|script'))):
        return 'No. The cd command only changes your shell’s working directory. It does not delete or move any files.'
    if has(r'delete|erase|remove|move files?|copy files?|save to|append|redirect|edit the|replace|rename'):return None
    if has(r'pwd') and has(r'what|which|print|show|mean|do|explain|describe') and not has(r'change|options?|flag|parameter|variable|compare|difference|history|store|exit|error'):
        return reply('pwd','pwd prints the path of the current working directory in your shell.')
    if has(r'where am i|current (?:working )?(?:folder|directory)|which (?:directory|folder)') and has(r'print|path|am i|show|see|find out') and not has(r'contents|hidden|files?|size|space|permissions?'):
        return reply('pwd','Use pwd to print the path of your current working directory.')
    if has(r'home (?:folder|directory)|go home|return home|back home|back to (?:my )?home') and has(r'cd|bash|terminal|shell|command|linux') and has(r'get|go|back|return|navigate|change|switch') and not has(r'(?:another|other|different) user|previous directory|old directory|set my|path of|permissions?'):
        return reply('cd','Use cd with no arguments, or cd ~, to return to your home directory.')
    if re.fullmatch(r"(?:what (?:is|are)|what's|define|explain)(?: a| the)? (?:linux )?dot[ -]?files?(?: (?:in|on) linux)?",s):
        return reply('dotfile','A dotfile is a file whose name starts with a dot, such as .bashrc. It is hidden from a normal ls listing.')
    if has(r'hidden (?:files?|entries|items|directories|folders)|dotfiles?') and has(r'list|show|include|see|display|reveal') and (context('ls','dotfile') or has(r'bash|shell|terminal|ls|linux|command|dotfiles?|hidden files?')):
        return reply('ls','Use ls -A to include hidden entries. Use ls -a to also list . and ..')
    if has(r'list|lists|listing|show|display|see') and has(r'contents|files|entries|directories') and has(r'current (?:folder|directory)|terminal|bash|shell|command|linux') and not has(r'subfolders?|recursiv\w*|size|space|permissions?|ownership|owner|sort\w*|date|time|newest|largest|only|search|specific|extension|download\w*'):
        return reply('ls','Use ls to list the contents of the current folder.')
    if has(r'interrupt|cancel|stop|halt|break out') and has(r'keyboard|shortcut|ctrl|key|keystroke|how') and has(r'command|process|terminal|foreground|running|waiting') and not has(r'background|server|service|suspend|before (?:running|executing)|haven.t run|undo|clear|job id|other user'):
        return reply('interrupt','Press Ctrl+C in the focused terminal to request an interrupt of the foreground command. Some programs handle or ignore it. This does not undo changes.')
    if has(r'permissions?|owner|ownership|readable|writable|executable|read.write.execute') and has(r'file|folder|directory|linux|bash|command|terminal|ls|permissions?|owner') and not has(r'change|set|grant|give|fix|denied|make|enable|disable|directory tree|recursive|my account|administrator|other user'):
        name=_name(raw)
        if has(r'show|inspect|list|view|see|check|find|which command|what command|who owns'):
            if name:return reply('permissions',f'Use ls -l {_arg(name)} to see the permission bits, owner and group. This does not change them.',name)
            if re.search(r'\.[a-z0-9]{1,10}\b',s):return None
            if has(r'folder|directory'):return reply('permissions','Use ls -ld . for the current directory itself. Use ls -l to see its entries, including permissions, owner and group.')
            return reply('permissions','Use ls -l to show the permission bits, owner and group for entries in the current folder.')
        if has(r'mean|explain|understand|what are|what is|read|rwx'):
            if has(r'number|octal|[0-9]{3,4}|acl|sticky|setuid'):return None
            return reply('permissions','In ls -l, the first character identifies the file type. The next three groups describe owner, group and others. r means read, w means write, and x means execute for a file or traverse for a directory. A dash means that bit is off.')
    if has(r'pager|one screen at a time|a screen at a time|one page at a time|page by page|screen by screen|a page at a time') and has(r'read|view|display|browse|page through'):
        name=_name(raw)
        if name:return reply('pager',f'Use less {_arg(name)}. Space advances, b goes back and q quits.',name)
    if context('pager') and re.fullmatch(r'(?:how (?:do|can) i|which key (?:can i use to|will)) (?:exit|quit|close)(?: (?:it|that|less|the pager))?',s):
        return 'Press q to quit less and return to your shell.'
    if has(r'follow|watch|new lines|as (?:it|the log) grows') and has(r'log|file|lines') and not has(r'search|filter|multiple|rotate|rotated'):
        name=_name(raw)
        if name:return reply('follow',f'Use tail -f {_arg(name)} to follow new lines. Press Ctrl+C to stop following.',name)
    if context('follow') and re.fullmatch(r'(?:(?:and )?how (?:do|can) i )?stop (?:it|watching|following)(?: (?:it|that))?',s):return 'Press Ctrl+C to stop following the file.'
    if has(r'first|last|top|bottom') and not has(r'bytes?|characters?|words?|columns?|pages?|matching|containing|excluding|except|skip|sort|between|both|every|all but|not|grep'):
        matches=list(_LINES.finditer(s))
        if len(matches)!=1:return None
        match=matches[0]
        follow=bool(re.fullmatch(r'(?:(?:and|what about|how about|now|show me|show|read|give me) )?'+_LINES.pattern+r'(?: (?:instead|of it|of that file|of the same file|too))?',s))
        name=last if follow and context('lines') else _name(raw)
        if follow and probe:name='example.txt'
        if not name or (not follow and ('line' not in match[0] or not has(r'read|show|display|print|list|view|get|see|command|give|output'))):return None
        count=match[2]
        if count is None:
            if not follow or not context('lines'):return None
            n=ctx.get('lines',5 if probe else None)
        else:n=int(count) if count.isdecimal() else _NUMBERS.index(count)
        if type(n) is not int or not 1<=n<=9999:return None
        tool='head' if match[1] in ('first','top') else 'tail'
        return reply('lines',f'{tool} -n {n} {_arg(name)}',name,n)
    return None

def answer(text,state=None):
    """Return an explanation or None. Store only a validated basename and small routing context."""
    context=state.get('_terminal') if isinstance(state,dict) else None
    context=context.copy() if isinstance(context,dict) else {}
    result=_route(text,context,False)
    if result and isinstance(state,dict):state['_terminal']=context
    return result

def handles(text):
    """Whether the controller should see this prompt before a stateless reply."""
    return _route(text,{},True) is not None

