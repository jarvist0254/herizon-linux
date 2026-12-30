"""Stateless intent selection. Never execute text, trust assistant turns or grant approval."""
import re
from typing import Literal, TypedDict


class Intent(TypedDict):
    kind: Literal["default", "social", "explain", "artifact"]
    request: str
    command: str
    response: str
    intent: str
    followup: bool


def _user_rows(rows):
    for row in (rows or [])[-10:]:
        if isinstance(row, dict):
            if str(row.get("role", row.get("speaker",""))).casefold() not in ("user","you","human"):
                continue
            q=row.get("content",row.get("text"))
        elif isinstance(row,(list,tuple)) and len(row)==2:
            q=row[0]
        else:
            continue
        if isinstance(q,str):
            yield q


def _words(s):
    return " ".join(s.casefold().replace("\u2019","'").split()).strip(" .!?,;:")


# Recognize conversational openers to keep them out of shell lookup and
# subsequent model examples. The local model supplies their replies.
_OPENING = re.compile(
    r"(?:(?:hey|hello|hi|hiya|howdy|yo|greetings|good (?:morning|evening|afternoon))"
    r"(?:[,! ]+(?:there|herizon|friend|everyone|again))?|"
    r"(?:(?:hi|hello|hey)[ ,!]+)?(?:(?:how|gow) (?:are|r) (?:you|u)(?: doing)?"
    r"(?: today)?|how'?s it going|how do you do|what'?s up)|"
    r"(?:thanks|thank you|thank you very much|thanks a lot)(?: herizon)?)"
)

def opener(text):
    return bool(_OPENING.fullmatch(_words(text)))
# A command name alone in prose is insufficient. Permit explicit CLI help and
# conventional help questions about exact utility names, never shell syntax.
_TOOLS=set("nice date who whoami man echo yes kill which ls cat pwd cp mv rm grep find sed awk sort head tail wc df du top free uptime ps id uname cd chmod chown mkdir rmdir touch git ssh systemctl ip apt ping tar curl python python3 bash history clear less more mount lsblk stat file printf sleep env read test".split())
_NAME=r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,62}"
_HELP=re.compile(r"(?:(?:please|could you|can you|please can you) )?(?:explain|describe|what does|how does|what is|tell me about|help with) (?:the )?(?:(?:linux|shell|terminal|unix) )?(?:command )?("+_NAME+r")(?: (?:command|utility|tool))?(?: do| work| mean)?(?: in (?:linux|bash|the terminal))?",re.I)
_CREATE=r"(?:(?:please|can you|could you|would you|i want you to|i want|i need|let's|actually|instead)[, ]+)*(?:make|write|create|build|generate|choose|pick|give me|draft|code|design|develop|program|put together)"
_OBJECT=r"\b(?:python(?:3)?|script|program|app|application|utility|calculator|converter|quiz|game|tool|word[ -]count(?:er|ing)?|text analy[sz]er|task[ -](?:list|report|planner|tracker|manager)|to[ -]?do list|\.py|python code)\b"
_LENGTH=r"\b(\d{1,7})[ -]*lines?\b"
_CHOOSE=r"(?:su(?:r)?prise me|you (?:pick|choose|decide)|your choice|anything (?:fun|useful|creative)|something (?:fun|useful|creative)|pick (?:one|for me)|choose (?:one|for me)|(?:i'?m |i am )?not sure(?: what to (?:say|choose|make|pick))?|i (?:do not|don'?t) know(?: what to (?:say|choose|make|pick))?)"
_FOLLOW=r"(?:actually[, ]+|instead[, ]+|please )?(?:(?:make|change|turn|expand|update|rewrite|save|put|write|move) (?:it|that|this|the script)\b|(?:save|put) (?:on|to) (?:my |the )?desktop\b|(?:make it )?\d+[ -]*lines?\b|(?:longer|shorter|same thing)\b)"
_LOCATION=r"\b(?:save(?:d)?|put|write|store|place|move)\b[^;!?]{0,45}\b(?:desktop|documents|downloads|folder|directory)\b|[/\\~]|\b\S+\.py\b"
_STOP=r"\b(?:cancel|stop|never mind|nevermind|forget it|changed my mind|don'?t|do not|no longer|without saving|discard|start over|new topic)\b"


_LANGUAGE = re.compile(
    r'\b(?:shell|bash|zsh|powershell|javascript|typescript|ruby|java|rust|perl|php|lua|html)\b'
    r'|\bc(?:\+\+|#)(?!\w)')
_LANG_NAMES = {'powershell':'PowerShell','javascript':'JavaScript','typescript':'TypeScript',
               'c++':'C++','c#':'C#','php':'PHP','html':'HTML'}

_ADDRESS = re.compile(
    r"^(?:(?:hi|hello|hey|hiya|howdy|good (?:morning|afternoon|evening))"
    r"(?:[ ,.!?]+(?:herizon|there))?|herizon)[ ,.!?]+", re.I)


_HELP_CREATE = re.compile(
    r"^(?:please[, ]+)?(?:(?:could|can|would|will) you )?(?:please )?help me (?:to )?"
    r"(?=(?:write|make|create|build|draft|develop|design|generate|code|put together) "
    r"(?:(?:a|an|my|the|another) )?(?:(?:simple|short|small|basic|new) )?"
    r"(?:(?:python3?|bash|shell|powershell|javascript|typescript|ruby|rust|java|perl|lua|c\+\+|c#|c) )?"
    r"(?:script|program|application|app|utility|tool|calculator|converter|game|quiz|python code)\b)", re.I)


def creation_body(text):
    """Ignore one greeting for creation matching only, never for action dispatch."""
    match = _ADDRESS.match(text)
    body = text[match.end():] if match else text
    help_request = _HELP_CREATE.match(body)
    if help_request and not re.search(
            _STOP+r"|\b(?:never|not|no|tutorial|learn|learning|lesson|guide|course|explanation|"
            r"example of|essay|story|teach|screenplay|movie|poem|song)\b", body, re.I):
        return body[help_request.end():]
    if match:
        q = ' '.join(body.casefold().split())
        if (re.match(_CREATE+r'\b', q) and re.search(_OBJECT, q)
                and not re.search(_STOP+r"|\b(?:never|not|no)\b", q)):
            return body
    return text


def unsupported_language(text, *, pending=False):
    """Distinguish a build request from a question or a word used as program data."""
    q=_words(creation_body(text))
    goal=q.startswith('/goal ')
    if goal:q=q[6:].lstrip()
    if not q or re.search(_STOP,q) or re.search(r'\b(?:movie|screenplay|poem|essay|story|lesson|tutorial)\b',q):
        return None
    creating=goal or re.match(_CREATE+r'\b',q) or re.match(
        r"(?:please )?i(?: want| need| would like|'d like) (?:a|an|another|some) ",q)
    changing=pending and re.match(
        r'(?:(?:please|instead) )?(?:(?:make|turn|translate|port|rewrite|change|convert|write) '
        r'(?:it|this|that|the (?:script|program))\b|(?:it|the script) (?:should|must|needs to) be\b|'
        r'(?:a|an) (?:[\w+#-]+ ){1,3}(?:script|program)\b)',q)
    if not creating and not changing:return None
    if not (changing or goal or re.search(r'\b(?:script|program|app|application|utility|tool|code|calculator|webpage|page)\b',q)):
        return None
    # Names after a data verb describe input or output, not the implementation.
    target=re.split(r'\b(?:prints?|displays?|outputs?|reads?|returns?|contains?|says?)\b',q,1)[0]
    lang=_LANGUAGE.search(target)
    python=re.search(r'\bpython3?\b',target)
    if not lang or python and python.start()<lang.start():return None
    return _LANG_NAMES.get(lang[0],lang[0].capitalize())


def _project(text, prior):
    """Carry only bounded slots across an uninterrupted chain of user requests."""
    q=_words(creation_body(text))
    goal=q.startswith('/goal ')
    if goal:q=q[6:].lstrip()
    if not q or q.startswith('/') or len(q)>4000:
        return None
    choose=bool(re.fullmatch(_CHOOSE,q) or re.match(r"(?:please )?(?:su(?:r)?prise me|you (?:choose|pick|decide))\b",q))
    follow=bool(prior and (choose or re.match(_FOLLOW,q)))
    if re.search(_STOP,q) and not re.fullmatch(_CHOOSE,q):
        return None
    # Require a concrete deliverable, not a request for help learning a language.
    desired=re.match(r"(?:please )?i(?: want| need| would like|'d like) (?:a|an|another|some) "
                     r"(?!(?:guide|lesson|tutorial|explanation|example of|hand|help)\b)",q)
    building=bool(re.match(_CREATE+r"\b",q) or
                  (desired and re.search(r"\b(?:script|program|app|application|tool|utility|python code)\b",q)
                   and not re.search(r"\b(?:explained|reviewed|debugged|does|translated)\b$",q)))
    explicit=bool(re.search(_OBJECT,q))
    creative=bool(re.fullmatch(_CREATE+r" (?:me )?(?:anything|something)(?: (?:fun|creative|useful|cool|interesting))?",q))
    if (unsupported_language(text,pending=bool(prior))
            or re.search(r"\b(?:movie|screenplay|poem|story|essay|song)\b",q)
            or _LANGUAGE.search(q) and not re.search(r'\bpython3?\b',q)):
        return None
    if not (follow or creative or ((building or goal or choose) and explicit) or
            re.fullmatch(r"(?:please )?(?:su(?:r)?prise me|you choose|you decide|anything (?:fun|useful))",q)):
        return None
    # A fresh task never inherits a destination. No address/filename from a
    # previous turn is synthesized; only an unambiguous Desktop slot survives.
    previous=prior if follow else {}
    length=re.search(_LENGTH,q)
    lines=length[1] if length else (None if re.search(r"\b(?:short|shorter|longer|brief)\b",q) else previous.get('lines'))
    desktop=bool(re.search(r"\bdesktop\b",q) and not re.search(r"[/\\~]|\b\S+\.py\b",q))
    if not re.search(_LOCATION,q) and not desktop:
        desktop=bool(previous.get("desktop"))
    topic=next((x for x in ('word counter','text analyzer','task list','task report','task planner','converter','quiz','calculator','game') if x in q),None)
    if not topic and not choose:topic=previous.get('topic')
    request=text.strip()
    if not re.search(r"\bpython3?\b",q):request+=" Python script"
    if lines and not length:request+=" "+lines+" lines"
    if desktop and not re.search(r"\bdesktop\b",q):request+=" save to desktop"
    if topic and topic not in q:request+=" "+topic
    return dict(request=request,lines=lines,desktop=desktop,topic=topic,followup=follow)


def classify(text:str,history:list[dict])->Intent:
    raw=text.strip()
    q=_words(raw)
    result=Intent(kind='default',request=raw,command='',response='',intent='chat',followup=False)
    if not raw or len(raw)>4000:return result
    if raw.startswith('/'):
        result['intent']='slash'
        if q.startswith('/explain ') and raw.split(None,1)[0].lower()=='/explain':
            return dict(result,kind='explain',command=raw.split(None,1)[1],intent='command')
        if not q.startswith('/goal '):return result
    if opener(raw):
        return dict(result,kind='social',intent='social')
    match=_HELP.fullmatch(q)
    if match and (match[1] in _TOOLS or re.search(r'\b(?:command|utility|linux|unix|terminal)\b',q)):
        return dict(result,kind='explain',command=match[1],intent='command')
    opt=re.fullmatch(r'(?i:(?:please )?(?:explain|what does|describe) )('+_NAME+r'(?: +-[A-Za-z0-9_-]+)+)(?: do)?[?.!]*',raw)
    if opt:return dict(result,kind='explain',command=opt[1],intent='command')
    prior=None
    for row in _user_rows(history):
        prior=_project(row,prior)
    project=_project(raw,prior)
    if project:
        return dict(result,kind='artifact',intent='artifact',request=project['request'],followup=project['followup'])
    if re.match(r'^(?:what|where|why|how|when|which|who|explain)\b',q):result['intent']='factual'
    elif re.match(r'^(?:open|save|delete|run|launch|start|stop|install|remove|move)\b',q):result['intent']='action'
    return result



# The registered inventory decides whether a utility is actually installed.
# Gate only its generic argv parser, after the independent high-impact checks.
_COLLISIONS=set("nice date yes which who man kill echo read file time test more less true false link join sort head tail cut clear watch make last find sleep look command type host users groups touch free top screen install send open write say help history play reset start stop".split())
_RAW=set("ls pwd uname mkdir cp mv cat grep awk sed git ssh curl wget apt apt-get dpkg dnf systemctl journalctl systemd-run mount umount sudo chmod chown rm dd mkfs tar cd ip ps wc du df ping printf python3 env bash sh nohup timeout xargs".split())


def command_candidate(query: str) -> bool:
    """Read-only lookup eligibility. Never an execution or approval decision."""
    raw=query.strip()
    if not raw or len(raw)>4000 or opener(raw):return False
    parts=raw.split()
    first=parts[0].casefold()
    # Explicit wrapper syntax accepts arbitrary command arguments, including
    # paths and translated manual examples. The inventory validates the name.
    if re.match(r'^(?:/explain|explain|help with|what does)\s+\S',raw,re.I):
        target=re.sub(r'^(?:/explain|explain|help with|what does)\s+','',raw,flags=re.I)
        words=target.strip(' ?.').split()
        if not words:return False
        if words[0].casefold() in _COLLISIONS and len(words)>1:
            return bool(_HELP.fullmatch(_words(raw)) or
                        re.search(r'(?:^|\s)(?:-|[/~.]|[0-9]|["\x27\{\$])',target)
                        or raw.casefold().startswith(('/explain ','explain ')))
        return True
    if _HELP.fullmatch(_words(raw)) and classify(raw,[])['kind']=='explain':
        return True
    if len(parts)==1 and first.startswith(('/bin/','/usr/bin/','/usr/sbin/','/sbin/')):return True
    if len(parts)==1:
        return first not in _COLLISIONS and bool(re.fullmatch(_NAME,raw))
    if first in _RAW or first.startswith(('/bin/','/usr/bin/','/usr/sbin/','/sbin/')):
        return True
    if not re.fullmatch(_NAME,first):return False
    if re.match(r'(?:--?[\w-]|[/~]|\.\.?/)',parts[1]):return True
    if first in ('kill','nice') and parts[1].isdecimal():return True
    if first=='man' and len(parts)==2 and parts[1] in _TOOLS:return True
    return first=='echo' and parts[1].startswith(('"',"'",'$'))
