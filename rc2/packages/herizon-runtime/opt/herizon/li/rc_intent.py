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


_GREETINGS = (
    (r"(?:oh |wow )?man[,! ]+that was (?:close|scary|intense|lucky|wild|amazing|crazy)",
     "Sounds like quite a moment. What happened?"),
    (r"(?:yes|yeah|yep|sure)(?:,? please|,? thanks|,? thank you|,? of course)?",
     "What would you like to try next?"),
    (r"which (?:story|book|novel|genre) (?:would you recommend|should i (?:pick|read|try)(?: next)?)",
     "For a short adventure, try Arthur Conan Doyle's The Red-Headed League. Do you prefer mysteries or another genre?"),
    (r"(?:(?:an?|the|i heard (?:an?|the)|what is (?:an?|the)) )?echo(?:es)? (?:of|from|in|across) .+",
     "An echo is reflected sound. A delayed repeat can also give music a sense of space."),
    (r"(?:(?:i need to|i want to|how can i|how do i|ways to|let's) )?kill (?:some |a little )?time(?: .+)?",
     "Try a quick word game. Pick a letter and name a city, a food and an animal that start with it."),
    (r"(?:hey|hello|hi|hiya|howdy|good (?:morning|evening|afternoon))(?: there| herizon| friend)?",
     "Hello! What would you like to work on?"),
    (r"(?:(?:hi|hello|hey)[ ,!]+)?(?:(?:how|gow) (?:are|r) (?:you|u)(?: doing)?(?: today)?|how'?s it going|how do you do|what'?s up)",
     "I'm doing well, thanks for asking. How are you?"),
    (r"(?:(?:it'?s|was|so|really|very) )?(?:nice|good|great|lovely|pleased|delighted|a pleasure) (?:to (?:meet|see)|meeting|seeing|talking to) (?:you|u)(?: again| too| herizon)?",
     "Nice to meet you too!"),
    (r"(?:thanks|thank you|thank you very much|thanks a lot)(?: herizon)?","You're welcome!"),
    (r"(?:what can you do(?: for me)?|how can you help(?: me)?|what are your capabilities)",
     "I can explain Linux commands, help troubleshoot your desktop and prepare Python projects for review. Type /help to see commands."),
    (r"(?:who am i as a person|who am i really|what kind of person am i)",
     "I can't judge that from a chat. What matters most to you when you make a difficult choice?"),
    (r"(?:a |our |it's |its |i need |plan |ideas for )?date night(?: ideas| tonight| tomorrow)?",
     "For a relaxed date night, try cooking a new recipe together and taking turns picking music."),
    (r"i(?:'ve| have| already)? read the man(?:ual)? page(?: already)?",
     "What part of the manual would you like to work through?"),
)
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


def _project(text, prior):
    """Carry only bounded slots across an uninterrupted chain of user requests."""
    q=_words(text)
    goal=q.startswith('/goal ')
    if goal:q=q[6:].lstrip()
    if not q or q.startswith('/') or len(q)>4000:
        return None
    choose=bool(re.fullmatch(_CHOOSE,q) or re.match(r"(?:please )?(?:su(?:r)?prise me|you (?:choose|pick|decide))\b",q))
    follow=bool(prior and (choose or re.match(_FOLLOW,q)))
    if re.search(_STOP,q) and not re.fullmatch(_CHOOSE,q):
        return None
    building=bool(re.match(_CREATE+r"\b",q))
    explicit=bool(re.search(_OBJECT,q))
    creative=bool(re.fullmatch(_CREATE+r" (?:me )?(?:anything|something)(?: (?:fun|creative|useful|cool|interesting))?",q))
    if re.search(r"\b(?:bash|powershell|javascript|typescript|shell script|ruby|java|rust|c\+\+|html|movie|screenplay|poem|story|essay|song)\b",q):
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
    for pattern,response in _GREETINGS:
        if re.fullmatch(pattern,q) and not re.search(r'\b(?:command|terminal|bash|shell|linux|sudo)\b|[|;$\x60]',q):return dict(result,kind='social',response=response,intent='social')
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
    if not raw or len(raw)>4000:return False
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
