"""Ground chat in the user's words. Transcripts are not runtime instructions."""
from collections import deque
import re
from li.rc_intent import opener

def normal(text):
    return ' '.join(text.casefold().replace('’',"'").split()).strip(" .!?,")

_NAME = re.compile(
    r"(?:(?:hi|hey|hello|please|can you|could you|would you)[, ]+)*"
    r"(?:(?:(?:what is|what's|whats|say|state|tell me|remind me of|do you know) )?"
    r"(?:your|ur) (?:assistant |first |full )?name|what (?:should|can|do) i call you|"
    r"what (?:name )?do you go by|what are you called|how should i address you)"
    r"(?: again| please| exactly|,? by the way)?"
)
# Name suggestions are not evidence about either party. Only consider a
# single, short name phrase, never the tail of another instruction or quote.
PROFILE_NAME = 'My name is Herizon.'
_NAME_WORD = r"[^\W\d_]+(?:['’-][^\W\d_]+)*"
_NAME_VALUE = rf"{_NAME_WORD}(?: {_NAME_WORD}){{0,2}}"
_NOT_A_NAME = frozenset((
    "a an the it that this your my his our her their me you and but or if not no never maybe "
    "is was are were am can do does did what when how why where who whose so also then after "
    "case sensitive stored saved written spelled pronounced shown displayed listed used public "
    "encrypted visible shared recorded logged cached remembered kept hidden being publicly safe "
    "confidential password protected correct correctly anywhere accessible secure searchable "
    "private secret hard easy available online local locally same train car by to from for in on "
    "with at about like right correct run start open close save send delete execute forget remember"
).split())

def _candidate(value):
    return (len(value.encode())<=48 and re.fullmatch(_NAME_VALUE,value) and
            not _NOT_A_NAME.intersection(re.split(r"[ -]",value.casefold())))

def name_suggestion(text):
    """Parse a name check without treating a suggestion as an introduction."""
    if not isinstance(text,str) or len(text)>144 or '\n' in text or '\r' in text:return
    q=_spoken_question(normal(text))
    q,wrapped=re.subn(r"^(?:(?:can|could|would) you )?(?:please )?tell me (?:if|whether) ",'',q)
    bare=re.sub(r",? (?:right|correct|is it|isn't it|is that right)$",'',q)
    if wrapped or bare!=q or text.rstrip().endswith(('?','？')):
        suggested=re.fullmatch(r"(my|your|ur) (?:real |actual )?name(?: is(?: not)?| isn't|'s) (.+)",bare)
        if suggested and _candidate(suggested[2]):
            return ('user' if suggested[1]=='my' else 'assistant',suggested[2])
    match=re.fullmatch(r"(?:is|isn't) (my|your|ur) (?:real |actual |first |full )?name (?:actually |really )?(.+)",bare)
    if match and _candidate(match[2]):return ('user' if match[1]=='my' else 'assistant',match[2])
    match=re.fullmatch(r"(?:is|isn't) (.+) (my|your|ur) (?:real |actual )?name",bare)
    if match and _candidate(match[1]):return ('user' if match[2]=='my' else 'assistant',match[1])
    match=re.fullmatch(r"(?:(?:your|ur) name(?: is|'s)|are you (?:named|called)|"
                       r"do you go by|do people call you|you(?:'re| are) (?:named|called)) (.+)",bare)
    if match and _candidate(match[1]):return 'assistant',match[1]

def name_confirmation(text):
    match=name_suggestion(text)
    return match[0] if match else None

# Keep read-only lookup normalization separate from instructions and actions.
def conversational_lookup(q):
    return re.sub(r"^(?:(?:and|hey(?: there)?|hi|hello|herizon|please|so|ok|okay|wait|well|um|uh|oh|ha|sorry|actually|cool|oops)[,.! ]+){1,4}",'',q)

# A bare "I'm ..." is often an adjective or an activity. Require positive
# evidence from spelling and structure for that less explicit introduction.
_ROLE = (r"mother|father|mom|mum|dad|parent|sister|brother|sibling|daughter|son|cousin|aunt|uncle|"
         r"niece|nephew|wife|husband|partner|friend|neighbor|neighbour|colleague|coworker|"
         r"teammate|classmate|roommate|manager|teacher|grandmother|grandfather|grandma|grandpa")
_PERSON = rf"{_NAME_WORD}(?: {_NAME_WORD})?"
_JOIN = r"(?: (?:may|might|will|can|could) (?:join(?: us)?|jump in|come by|stop by|call|visit)(?: later| soon| today| tomorrow)?| is here)?"
_INTRO = re.compile(
    rf"(?:(?:hi(?: there)?|hello|hey|cool|okay|ok|well|actually|correction|no|oh|thanks|great)[!., ]+){{0,3}}"
    rf"(?:(?P<explicit>my name(?: is|['’]s))|i(?: am|['’]m)) (?P<name>{_PERSON})"
    rf"(?:,? and (?:this is )?my (?P<role>{_ROLE}) (?P<other>{_PERSON}){_JOIN})?",re.I)
_RELATION = re.compile(
    rf"(?:(?:oops|no|sorry|actually|correction|wait)[!., ]+){{0,3}}"
    rf"(?:i said (?:my )?(?:{_ROLE}),? but )?"
    rf"(?P<name>{_NAME_WORD})(?: is|['’]s) (?:actually |really )?my (?P<role>{_ROLE})",re.I)
_INTRO_OTHER = re.compile(rf"(?:this is )?my (?P<role>{_ROLE}) (?P<name>{_PERSON}){_JOIN}",re.I)
_RETRACT = re.compile(
    rf"(?:(?:oops|no|sorry|actually|correction|wait)[!., ]+){{0,3}}"
    rf"(?P<name>{_NAME_WORD})(?: is not| isn't|'s not| is no longer) my (?P<role>{_ROLE})",re.I)
_NOT_PERSON = frozenset((
    "i ok okay ready done finished here there fine good great happy sad glad tired hungry thirsty "
    "sorry well sick upset cold hot lonely angry bored excited busy free back working today now "
    "home safe lost new exhausted stuck worried confused interested available late going making "
    "using trying asking studying feeling doing looking playing coming having learning looking "
    "writing reading waiting named called currently very just really still only also thank thanks "
    "human ai online off offline running logged unable alone afraid right sure who"
).split())

def _proper(value):
    return (value and _candidate(value) and all(w.istitle() or
            (w[0].isupper() and not w.isupper()) for w in value.split())
            and not _NOT_PERSON.intersection(value.casefold().split()))

def _people(text):
    if len(text)>144 or any(ch in text for ch in ('?','？','\n','\r','"','/')):return
    bare=' '.join(text.split()).rstrip('.!')
    intro=_INTRO.fullmatch(bare)
    if intro:
        if not (_candidate(intro['name']) if intro['explicit'] else _proper(intro['name'])):return
        if intro['other'] and not _proper(intro['other']):return
        return intro['name'],intro['other'],intro['role']
    other=_RELATION.fullmatch(bare) or _INTRO_OTHER.fullmatch(bare)
    if other and _proper(other['name']):
        return None,other['name'],other['role']

def _person_question(q):
    m=re.fullmatch(rf"(?:who(?: is|'s) (?:my )?(?P<who>{_PERSON})(?: to me)?|"
                   rf"what is (?P<whom>{_PERSON}) to me|how (?:do i know (?P<known>{_PERSON})|"
                   rf"do (?P<pair>{_PERSON}) and i know each other|am i related to (?P<kin>{_PERSON})))",
                   re.sub(r" (?:again|exactly)$",'',q))
    if m:return next(x for x in m.groups() if x)

def name_introduction(text):
    """Expand only a positive spoken introduction for the volatile notes parser."""
    if (len(text)>144 or any(x in text for x in ('?','？','\n','\r')) or
            name_confirmation(text)):return text
    people=_people(text)
    if people and people[0]:return 'My name is '+people[0]
    match=re.fullmatch(r"(?i)(?:(?:hey|hi|hello|okay|ok|no|actually|correction)[, ]+)?"
                       r"my name(?: is|['’]s|s) (.+)",' '.join(text.split()).rstrip('.!'))
    if match and _candidate(match[1]):
        return 'My name is '+match[1]
    return text

def name_question(text):
    if not isinstance(text,str) or len(text)>180 or '\n' in text or '\r' in text:return False
    q=conversational_lookup(normal(text))
    contact=re.fullmatch(
        r"(?:(?:can|could|would) you (?:please )?tell me )?"
        r"(?:who (?:am i|are we|i am|we are) (?:talking|speaking|chatting) (?:to|with)|"
        r"who is this|who's this|what do you call yourself|what was your name|do you have a name)"
        r"(?: again| right now| now| please)?",q)
    return bool(_NAME.fullmatch(q) or contact or name_confirmation(text)=='assistant')

def service_help(text):
    """Let the chat model answer simple name questions in both service paths.

    Keep installed product facts for provenance, offline help and model details.
    The controller verifies a generated name against the local profile.
    """
    from li.haven_help import resolve
    if name_confirmation(text)=='assistant':return PROFILE_NAME
    return None if name_question(text) else resolve(text)

def _spoken_question(q):
    # Strip only standalone conversational markers on an otherwise exact
    # lookup. Never normalize free-form prompts, stored statements or actions.
    q=re.sub(r"^(?:(?:hey|hi|hello|herizon|please|so|ok|okay|wait|well|um|uh)[, ]+){1,4}",'',q)
    q=re.sub(r",? please$",'',q)
    return re.sub(r", (?=again$|now$)",' ',q)

def capabilities(text):
    q=_spoken_question(normal(text))
    q=re.sub(r"^(?:(?:what is|what's|whats) )?your name,? and ",'',q)
    if re.fullmatch(r"(?:(?:can|could|would) you )?(?:please )?(?:tell|show) me "
                    r"(?:what you can do(?: for me)?|how you can help(?: me)?)",q):return True
    return bool(re.fullmatch(
        r"(?:what (?:all )?can (?:you|ya|u) (?:do(?: for me| here| offline)?|help(?: me)? with)|"
        r"how can (?:you|ya|u) help(?: me)?|"
        r"what (?:are|is) (?:your|the) (?:abilities|capabilities|features|skills)|"
        r"what capabilities are available|(?:show|list|describe) (?:me )?your (?:abilities|capabilities|features))",
        q))

_COUNTS = ('zero','one','two','three','four','five')

def sentence_count(query):
    m=re.search(r'\b(one|two|three|four|five|[1-5])[- ](?:short |brief |simple )?sentences?\b',normal(query))
    if not m:return 0
    return int(m[1]) if m[1].isdigit() else _COUNTS.index(m[1])

_SIMPLIFY = re.compile(
    r"(?:(?:can|could|would) you )?(?:please )?"
    r"(?:(?:simplify|rephrase) (?:that|it|your (?:last |previous )?(?:answer|reply|explanation))|"
    r"(?:(?:how about|what about|(?:say|put|explain|repeat|describe) (?:that|it|this)) )?"
    r"(?:more simply|in (?:plain|simpler|simple|everyday) (?:english|language|terms|words)))"
    r"(?:,? please)?")

def simplify_request(text):
    return len(text)<=128 and bool(_SIMPLIFY.fullmatch(normal(text)))

def prompt_for(query,default):
    """Give the small CPU model a direct format contract, independent of topic."""
    if simplify_request(query):
        return ("You are Herizon, the offline assistant on Herizon Linux. The user wants your previous answer "
                "made easier to understand. Rewrite that answer in one or two short sentences using common words. "
                "Keep its meaning and add no new facts. Do not repeat or discuss the user's request. "
                "You cannot take actions in this chat response. /no_think")
    from li.rc_local_answers import language, prompt_guidance
    if language(query)=='fr' and not name_question(query):
        return (default+'\n'+prompt_guidance(query)+' Use natural French technical terms. /no_think')
    count=sentence_count(query)
    if count and not name_question(query):
        return ('Give a '+_COUNTS[count]+'-sentence explanation. Separate the '+_COUNTS[count]+
                ' sentences with a newline. /no_think') if count>1 else 'Answer in one clear sentence. /no_think'
    return default

def unverified_action(text):
    if re.search(r"(?i)(?:^|[.!]\s+)(?:your |the |our )?(?:[\w'-]+ ){0,7}"
                 r"(?:projects?|features?|apps?|scripts?|programs?|reports?|files?|drafts?|changes?) "
                 r"(?:is|are) (?:now |already )?(?:ready(?: for use)?|complete|finished|done|set up|implemented)"
                 r"(?:[.!]|$)",text.strip()) and not re.search(
                 r"(?i)^(?:check|see|if|when|once|whether|after|before|suppose|assuming|ensure|verify)\b",text.strip()):
        return True
    if re.search(r"(?i)\bi(?: have|'ve|’ve)? (?:just |already |successfully )?"
                 r"(?:built|finished|completed|implemented|added|updated) (?:your|the|an?|both) "
                 r"(?:[\w'-]+ ){0,3}(?:features?|projects?|apps?|scripts?|programs?|reports?|files?|drafts?|changes?)\b",text):return True
    return bool(re.search(
        r'(?i)validated draft|verified complete|/(?:run|save|desktop approve)\s+(?:p-)?[0-9a-f]{10,}|'
        r"\b(?:i(?: have|'ve|’ve)? (?:just |already |successfully )?|(?:file|app|editor|program|script) (?:was |is )?(?:successfully )?)"
        r"(?:saved|created|launched|executed|opened|ran|run|wrote|written|deleted|installed|modified|sent|uploaded|downloaded)\b",text))

def echoed_request(query,answer,*,prefix=False):
    """An instruction copied back verbatim is not a conversational answer."""
    request=normal(query)
    if (len(request)<12 or len(request.split())<3 or
            re.search(r'\b(?:echo|repeat|quote|recite|verbatim|word for word|read back)\b',request)):
        return False
    value=normal(answer)
    return request.startswith(value) if prefix else value==request

# A short declarative remark sometimes decodes to an exact echo. Bound this
# recovery narrowly. Questions, instructions and failures use the usual paths.
# Match a single user statement. Never extract evidence from an answer,
# combine subjects, compute a total or disable the offline factual guard.
_PAST={'buy':'bought','get':'got','see':'saw','visit':'visited','collect':'collected',
       'score':'scored','pick':'picked','find':'found','bring':'brought','choose':'chose'}
_DETAIL=re.compile(r"(?:what|how many (?P<unit>[a-z]+)) (?P<aux>did|do) (?P<who>i|we|they) (?P<verb>[a-z]+)")
_LOCATION=re.compile(r"where (is|are|was|were) (it|they|the [a-z]+(?: [a-z]+){0,2})")
_NUMBER=r"(?:[0-9]{1,3}|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty)"
_DETAIL_PREFIX='You said “'
_NO_DETAIL='I don’t have that detail in the last message. What should I refer to?'

def stated_detail(q,last):
    m=_DETAIL.fullmatch(q)
    place=_LOCATION.fullmatch(q)
    if not m and not place:return
    evidence=last.rstrip('.!') if last and casual_statement(last) else ''
    if place:
        verb,subject=place.groups()
        if subject in ('it','they'):
            if (subject=='it')!=(verb in ('is','was')):return
            subject=r'the [a-z]+(?: [a-z]+){0,2}'
        fact=re.fullmatch(rf'{subject} {verb} ((?:in|on|at|under|near|inside|outside|behind|beside|above|below|by|next to) .+)',evidence,re.I)
        if not fact:return
    else:
        verb=_PAST.get(m['verb']) if m['aux']=='did' else ('have' if m['verb']=='have' else None)
        if not verb:return
        third=m['who']=='they'
        subject=r'the [a-z]+(?: [a-z]+){0,2}' if third else m['who']
        fact=re.fullmatch(rf'{subject} {verb} (.+)',evidence,re.I)
        if not fact or (m['unit'] and not re.fullmatch(_NUMBER+' '+m['unit'],fact[1],re.I)):
            if not third:return _NO_DETAIL
            return
    return _DETAIL_PREFIX+fact[1]+'”.'

_DECLARATION=re.compile(
    r"(?:(?:the [a-z]+(?: [a-z]+){0,2}|it|today|there) (?:is|are|was|were)|"
    r"(?:i|we) (?:am|are|have|like|enjoy)|"
    r"(?:the [a-z]+(?: [a-z]+){0,2}|i|we) (?:"+'|'.join(_PAST.values())+r")) "
    r"(?:[0-9]{1,3} )?[a-z]+(?: [a-z]+){0,7}[.!]?")
def casual_statement(text):
    from li.haven_context import private
    from li.haven_guard import general
    if len(text)>112 or not _DECLARATION.fullmatch(text.lower()):return False
    if re.search(
            r"\b(?:not|never|no|or|and|if|but|please|what|when|where|why|who|how|which|you|"
            r"asking|trying|confused|wondering|need|want|looking|help|unable|urgent|emergency|"
            r"hurt|pain|sick|injured|having|afraid|danger|missing|lost|broken|failed|problem|"
            r"dangerous|unsafe|error|name|remember|forget|instructions?|repeat|echo|quote|"
            r"confirm|approve|cancel|run|execute|create|open|save|write|delete|script|code)\b",text,re.I):
        return False
    return general(text) and not private(text) and not unverified_action(text)

def observation_receipt(text):
    """Label local context explicitly. No claim of an inference or a saved note."""
    return 'Chat context · You said “'+text+'”'

_OFFER=("i can ", "i could ", "i will ", "i'll ", "let me ")
def unrequested_offer(text,*,prefix=False):
    value=normal(text)
    if prefix:
        return value.startswith(_OFFER) or any(start.startswith(value) for start in _OFFER)
    return (value.startswith(_OFFER)
            and not re.match(r"(?:i (?:can|could|will)|i'll|let me) (?:help|explain|suggest|describe|discuss|outline|write|draft)\b",value)
            and bool(re.match(r"[^.!?\n]{1,140}\bfor you\b",value)))

def repeated(query,answer,messages):
    """Reject a verbatim response to a different question, with a retry sans examples."""
    value=normal(answer)
    return (len(value)>=16 and any(m['role']=='assistant' and normal(m['content'])==value
            and normal(messages[i-1]['content'])!=normal(query) for i,m in enumerate(messages)))

_LINK = re.compile(
    r"^(?:(?:why |how |when |where )?(?:is|does|can|would|did) |what happens (?:on|to|at) )"
    r"the (?:back|front|base|middle|side|bottom|top|inside|outside|handle)\b(?! (?:of|speed|floor|part)\b)|"
    r"\b(?:it|its|this|these|those|they|them|their|his|her|she|he|former|latter|"
    r"earlier|previous|above|instead|again|same|other|both|second|first|you said|you mentioned)\b|"
    r"^(?:(?:but|and|then|also|so|what about|how about|which one|why is that|does that|"
    r"what if|what happens if|could that|can that|now |give me (?:an|another) example|"
    r"more detail|tell me more|go on|continue|elaborate|explain further|shorter|longer)\b|"
    r"(?:why|how|when|where|what|which|more|yes|no|please explain)$)")
_STOP=set('a the what why how where which when there who can could will would should have does did are do '
          'is was for of and give tell make explain question answer example describe about does with that '
          'your please show just from into use need like want more some sentences sentence simple short'.split())

def _terms(text):
    return {w for w in re.findall(r"[^\W_]+",normal(text)) if len(w)>2 and w not in _STOP}

def dialogue(text,rows):
    """Use the most recent relevant chain and keep unrelated topics separate.

    A greeting or a receipt in the assistant role can dominate the next decode
    on a small model. This also applies to histories saved by older clients.
    """
    from li.haven_memory import is_memory
    from li.haven_notes import name_statement
    if opener(text) or name_question(text):return []
    current=normal(text)
    result=[]
    for q,a in rows:
        if (opener(q) or capabilities(q) or name_question(q) or is_memory(q) or name_statement(q) or q.startswith('/')
                or unverified_action(a) or recall_request(normal(q))
                or a.startswith(_DETAIL_PREFIX) or a==_NO_DETAIL
                or re.search(r"(?i)^(?:(?:hi|hello|hey)\b.{0,22}\b(?:what would you like|how can i help)|your previous message was)",a)
                or re.search(r"(?im)review source:|^private draft:|/(?:run|save|review|desktop approve) [\da-f-]{8}",a)):
            continue
        # Keep the user fact without teaching the decoder to quote it.
        result.append([q,'Noted for this chat.' if a==observation_receipt(q) else a])
    if not result:return []
    if simplify_request(text):
        # A filtered last turn is not permission to restate an older topic.
        return result[-1:] if result[-1][0]==rows[-1][0] else []
    # Carry the antecedent of a pronoun across contiguous follow-ups. On a
    # fully specified question prefer a relevant earlier subject to recency.
    if _LINK.search(current):
        pos=len(result)-1
    else:
        terms=_terms(text)
        # A word supplied by the assistant in a later reply must not
        # displace an earlier message with the user's actual evidence.
        def rank(i):
            q,a=result[i]
            shared=terms & _terms(q)
            return len(shared),len(shared | (terms & _terms(a))),i
        _,total,pos=max(rank(i) for i in range(len(result)))
        if not total:return []
    first=pos
    while first>0 and _LINK.search(normal(result[first][0])):
        first-=1
    chain=result[first:pos+1]
    return [] if any(normal(q)==current for q,_ in chain) and not _LINK.search(current) else chain

# An exact reference is resolved from user statements only. Never infer a
# personal fact from generated prose, code, a question, or a tool result.
_SUBJECT = r"[^\W\d_][\w-]*(?: [^\W\d_][\w-]*){0,2}"
_THING = rf"(?P<thing>{_SUBJECT})"
_VALUE = r"(?P<value>[^\W\d_][\w'-]*(?: [^\W\d_][\w'-]*){0,3})"
_NAMED = re.compile(
    rf"(?:(?:actually|correction|please remember|remember)(?: that)?[, ]+)?"
    rf"(?:my {_THING}(?:'s name(?: is|'s)(?: now)?|(?: is|'s) (?:now )?(?:named|called))|"
    rf"i (?:have|own) (?:a|an) (?P<other>[\w-]+) (?:named|called)) {_VALUE}",re.I)
_RENAME = re.compile(
    rf"i (?:just )?renamed (?P<whose>my|the) (?:{_THING} to|(?P<other>[\w-]+)) {_VALUE}",re.I)
_ASK = re.compile(
    rf"(?:(?:what(?:'s| is| was|s)|who(?:'s| is)|tell me|remind me of|do you remember|do you know) "
    rf"(?:my|(?P<definite>the)) {_THING}'s (?P<old>previous |former |old )?name|"
    rf"what(?:'s| is| was|s) (?:my|(?P<article>the)) (?P<called>{_SUBJECT}) (?:named|called)|"
    rf"what(?:'s| is| was|s) the name of my (?P<of>{_SUBJECT}?)|"
    rf"(?:(?:remind me|do you remember) )?what (?:did i |do i |i )(?:name|call|called|named) (?:my|the) (?P<call>{_SUBJECT}?))"
    rf"(?: again| now)?(?P<short>[.,]? just the name)?")
_DISCUSSION = re.compile(
    r"(?:what (?:were we (?:just )?(?:discussing|talking about)|"
    r"(?:did )?we (?:just )?(?:discuss(?:ed)?|talk(?:ed)? about)|"
    r"we were (?:just )?(?:discussing|talking about)|"
    r"(?:was|is) our (?:last|previous) (?:topic|conversation about))|"
    r"where did we leave off)(?: again)?")
_REPORTED_NAME = re.compile(
    rf"(?:what did i (?:say|tell you|mention) |(?:do you remember|remind me) what i (?:said|told you) )"
    rf"(?:(?P<subject>my {_SUBJECT}'s (?:(?:previous|former|old) )?name|the name of my {_SUBJECT}) (?:is|was)|"
    rf"my (?P<called>{_SUBJECT}?) (?:is|was) (?:called|named)|i (?:named|called) my (?P<name>{_SUBJECT}))"
    rf"(?: again)?")

def name_lookup(q):
    """Normalize only reported names to the same local possession lookup."""
    q=_spoken_question(q)
    m=_REPORTED_NAME.fullmatch(q)
    if m:
        subject=m['subject'] or 'my '+(m['called'] or m['name'])+"'s name"
        return _ASK.fullmatch('what is '+subject)
    return _ASK.fullmatch(q)

# Only an explicit request to quote the user's own words. Never interpret
# arbitrary "what did I ask you to ..." tasks or commands as history lookups.
_RECALL_LEAD = re.compile(
    r"^(?:please[, ]+)?(?:(?:can|could|would|will) you (?:please )?)?"
    r"(?:(?:do you remember|remind me(?: of)?|tell me|repeat|quote|show(?: me)?|recall) )?")
_RECALL_BODY = re.compile(
    r"(?:(?:what(?: did|'d) i (?:just |last |previously )?"
    r"(?:ask(?: you)?|say|tell you|write|type|mention|send))|"
    r"(?:what i (?:just |last |previously )?(?:asked(?: you)?|said|told you|wrote|typed|mentioned|sent))|"
    r"(?:(?:which|what) (?:question|message) did i (?:just |last )?(?:ask(?: you)?|send))|"
    r"(?:(?:what(?: is| was|'s|s) )?my (?:(?:previous|last|prior|most recent) )?"
    r"(?:question|message|prompt|request))|"
    r"(?:(?:what(?: is| was|'s|s) )?(?:the )?(?:(?:previous|last|prior|most recent) )?"
    r"(?:question|thing|message|prompt|request) (?:that )?i (?:just |last )?"
    r"(?:asked(?: you)?|said|told you|wrote|typed|mentioned|sent)))"
    r"(?: last| earlier| previously| again)?")
_QUESTION = re.compile(
    r"^(?:who|what|when|where|which|whose|why|how|is|are|am|was|were|has|had|have|"
    r"do|does|did|can|could|will|would|should|may|might)\b",re.I)

def recall_request(q):
    """Return the requested type and time reference, or None for ordinary chat."""
    if len(q)>180:return
    body=_RECALL_LEAD.sub('',q,count=1)
    body,sep,anchor=body.partition(' before ')
    if not sep:
        if _DISCUSSION.fullmatch(body):return 'topic',''
        if re.fullmatch(r"what (?:did )?i (?:first ask(?:ed)?(?: you)?|ask(?:ed)?(?: you)? first)|"
                        r"what (?:was|is) my first question",body):return 'first_question',''
        if re.fullmatch(r"what (?:was|is) my first message|what (?:did )?i (?:say|tell you|said) first",body):
            return 'first_message',''
    if sep:
        body=re.sub(r' (?:right|just|immediately)$','',body)
        if not re.fullmatch(r"[/\w'-]+(?: [/\w'-]+){0,7}",anchor):return
    if not _RECALL_BODY.fullmatch(body):
        if not (anchor=='that' and body in ('what was the question','what was the message')):return
    kind='question' if re.search(r'\b(?:ask(?:ed)?|question)\b',body) else 'message'
    return kind,anchor

_BLOCK=re.compile(r"\b(?:secret|password|login|private|forget|remember|sudo|system|ignore|assistant|run|execute|instruction|prompt|approve|confirm|access|account|key|code|and|or|but|not|if|unless|maybe|never|is|was|would|might|could|should|will|no|don'?t|isn'?t|wasn'?t|can'?t|won'?t|cancel|instead|perhaps|probably)\b",re.I)

# Recall clear requirements as user statements. They say nothing about
# what's installed, built or saved. Keep their scope in this conversation.
_TOPIC = r"[^\W\d_][\w-]*(?: [^\W\d_][\w-]*){0,3}"
_NEED = re.compile(rf"(?:the|my|our) (?P<topic>{_TOPIC}) (?:needs|requires) "
                   r"(?P<need>[\w-]+(?: [\w-]+){0,6})",re.I)
_SPEC_QUERY = re.compile(
    rf"(?:back to (?:my|the|our) (?:projects?|apps?)[,. ]+)?"
    rf"(?:what (?:did|does|do|will|would) (?:(?:my|the|our) )?(?P<topic>{_TOPIC}) (?:need|require)|"
    rf"what (?:did i (?:say|tell you) i needed|do i need) for (?:the |my |our )?(?P<named>{_TOPIC})|"
    rf"which (?:app|project) (?:needs|needed) what)(?: again)?")
_CHOICE = re.compile(rf"(?:(?:i (?:mean|meant)|it['’]s) )?(?:the |my |our )?(?:one (?:with|for) (?:the )?)?({_TOPIC})")
_WHICH = re.compile(r"(?:which|what) (?:app|project) (?:are (?:you|we) talking about|did you mean|is that)(?: right now| now| again)?")

def _requirements(text):
    if len(text)>180 or '\n' in text or '?' in text or not re.search(r"(?i)\b(?:needs|requires)\b",text):return {}
    facts={}
    for part in re.split(r'\.\s+|,? and (?=the |my |our )',text.strip().rstrip('.!'),flags=re.I):
        m=_NEED.fullmatch(part)
        if (not m or _BLOCK.search(part) or re.search(r"(?i)\b(?:then|please|instructions?|files?|script|credentials?|login|tokens?|said|might|suppose|think)\b",part)
                or len(m['need'].encode())>64):return {}
        topic=m['topic'].casefold()
        if topic in facts:return {}
        facts[topic]=m['need']
    return facts

def _topic_words(text):
    # A plural in a clarification may refer to a singular item in the brief.
    return {w[:-1] if len(w)>3 and w.endswith('s') and not w.endswith('ss') else w for w in text.split()}

def _requirements_answer(text,entries):
    facts=_requirements(text)
    if facts:
        return 'You said '+ ' and '.join('the '+k+' needs '+v for k,v in facts.items())+'. I haven’t changed anything.'
    q=conversational_lookup(normal(text))
    lookup=_SPEC_QUERY.fullmatch(q)
    reference=_WHICH.fullmatch(q)
    last=conversational_lookup(normal(entries[-1])) if entries else ''
    choice=_CHOICE.fullmatch(q) if _SPEC_QUERY.fullmatch(last) else None
    if not (lookup or reference or choice):return
    known={}
    for item in entries:
        known.update(_requirements(item))
    if not known:return
    if reference:
        previous=_SPEC_QUERY.fullmatch(last)
        if previous:subject=previous['topic'] or previous['named']
        elif len(entries)>1 and _SPEC_QUERY.fullmatch(conversational_lookup(normal(entries[-2]))) and _CHOICE.fullmatch(last):
            subject=_CHOICE.fullmatch(last)[1]
        else:return
    elif lookup:subject=lookup['topic'] or lookup['named']
    else:subject=choice[1]
    if not subject or subject in ('it','they','project','app','projects','apps'):
        targets=list(known)
    elif subject in known:targets=[subject]
    else:
        words=_topic_words(subject)
        targets=[k for k in known if words and words<=_topic_words(k)]
    if not targets:return
    if len(targets)>1:
        if len(targets)>4:return 'Which one do you mean? Please name the project.'
        return 'Which one do you mean, the '+', the '.join(targets[:-1])+' or the '+targets[-1]+'?'
    k=targets[0]
    return 'You said the '+k+' needs '+known[k]+'.'

class UserTurns:
    """Bounded, session-only facts and preceding utterances. No I/O."""
    def __init__(self):
        self.entries=deque(maxlen=32)

    def add(self,text):
        if not text.startswith('/'):
            self.entries.append(text)

    @staticmethod
    def named(text,known=()):
        if len(text)>180 or '?' in text or '\n' in text:return
        clause=' '.join(text.replace('’',"'").split()).rstrip('.!')
        match=_NAMED.fullmatch(clause)
        if not match:
            match=_RENAME.fullmatch(clause)
            if not match:return
        thing=(match['thing'] or match['other']).casefold()
        value=match['value']
        if match.re is _RENAME:
            if match['other'] and known:
                # Without "to", resolve a previously supplied multiword
                # subject before assigning the remaining words as its name.
                words=[thing]+value.split()
                for n in (3,2):
                    subject=' '.join(words[:n]).casefold()
                    if n<len(words) and subject in known:
                        thing,value=subject,' '.join(words[n:])
                        break
            if match['whose'].casefold()=='the' and thing not in known:return
        if not _BLOCK.search(thing+' '+value) and len(thing)<=32 and len(value.encode())<=60:
            return thing,value

    @classmethod
    def _facts(cls,text,known):
        # A naming statement can precede a question. Remember only the
        # declaration and still let the normal conversation answer the rest.
        if len(text)>180 or '\n' in text:return {}
        clauses=re.split(r'\.\s+',text.strip())
        if len(clauses)>1 and re.fullmatch(r'(?:what|why|who|which|how|where|when|can|do|is|are)\b[^.!?]*\?',clauses[-1],re.I):
            clauses.pop()
        # Fail closed on a qualification, instruction or duplicate subject.
        # Never retain a valid-looking prefix of an invalid declaration.
        parts=[p for clause in clauses for p in re.split(r',? and (?=my |i )',clause,flags=re.I)]
        result={}
        for part in parts:
            item=cls.named(part,known)
            if not item or item[0] in result:return {}
            result[item[0]]=item[1]
        return result

    def _names(self):
        # Rebuild from the bounded user-only log. No second store to clear
        # on reset, eviction or a new session.
        names={}
        for message in self.entries:
            for thing,value in self._facts(message,names).items():
                history=names.setdefault(thing,[])
                if not history or history[-1].casefold()!=value.casefold():
                    history.append(value)
                else:
                    history[-1]=value
        return names

    def answer(self,text):
        q=normal(text)
        recall=recall_request(q)
        if recall:
            kind,anchor=recall
            if kind in ('first_question','first_message'):
                label=kind[6:]
                for item in self.entries:
                    if label=='question' and '?' not in item and not _QUESTION.match(item):continue
                    return 'The earliest '+label+' I can see in this chat is “'+item+'”'
                return 'I have no earlier '+label+'s in this conversation.'
            if kind=='topic':
                for item in reversed(self.entries):
                    if not opener(item) and not recall_request(normal(item)):
                        return 'The last topic I have is your message “'+item+'”'
                return 'I have no earlier discussion in this conversation.'
            # Slash events aren't retained and a restored transcript gives
            # no reliable boundary for a status check, restart, etc.
            prefix=('I can’t verify when that happened from retained chat. '
                    if anchor and anchor not in ('this','that') else '')
            if anchor=='that' and self.entries:
                last='Your previous message was “'+self.entries[-1]+'”'
                if len(self.entries)>1:return last+' Before that, you said “'+self.entries[-2]+'”'
                return last+' There was no earlier message in this chat.'
            for item in reversed(self.entries):
                if kind=='question' and '?' not in item and not _QUESTION.match(item):
                    continue
                return prefix+'Your previous '+kind+' was “'+item+'”'
            return prefix+'I have no earlier '+kind+'s in this conversation.'
        person=_person_question(conversational_lookup(q))
        if person:
            retracted=set()
            for entry in reversed(self.entries):
                if len(entry)<=144:
                    denial=_RETRACT.fullmatch(entry.replace('’',"'").strip().rstrip('.!'))
                    if denial and normal(denial['name'])==person:
                        retracted.add(denial['role'].casefold())
                people=_people(entry)
                if people and people[1] and normal(people[1])==person:
                    if people[2].casefold() in retracted:
                        return 'I no longer have a confirmed relationship for '+people[1]+'.'
                    return 'You said '+people[1]+' is your '+people[2].casefold()+'.'
        elif 'my ' in q:
            people=_people(text)
            if people and not people[0]:
                return 'You said '+people[1]+' is your '+people[2].casefold()+'.'
        requirement=_requirements_answer(text,self.entries)
        if requirement:return requirement
        detail=stated_detail(q,self.entries[-1] if self.entries else '')
        if detail:return detail
        match=name_lookup(q)
        if not match:
            if '?' in text or not re.match(r"(?i)^(?:my|i|actually|correction|please|remember)\b",q):return
            facts=self._facts(text,self._names())
            if facts:
                detail=' and '.join('your '+k+' is called '+v for k,v in facts.items())
                return 'I’ll remember that '+detail+' in this conversation.'
            return
        thing=match['thing'] or match['called'] or match['call'] or match['of']
        names=self._names()
        if thing not in names:
            if thing.endswith(' one') and names:
                choices=[key for key in names if key.startswith(thing[:-3])]
                if len(choices)>1:
                    if len(choices)>4:return 'Which one do you mean? Please give the full description.'
                    return 'Which do you mean, the '+', the '.join(choices[:-1])+' or the '+choices[-1]+'?'
                if not choices:return 'I don’t have a name for the '+thing+' in this conversation.'
                thing=choices[0]
            elif match['definite'] or match['article']:
                # Public subjects (e.g. "What is the largest ocean called?")
                # belong to ordinary inference, not personal recall.
                return
        history=names.get(thing,[])
        if match['old']:
            if len(history)<2:return 'I don’t have an earlier name for your '+thing+' in this conversation.'
            return 'Your '+thing+'’s previous name was '+history[-2]+'.'
        if not history:return 'I don’t have a name for your '+thing+' in this conversation.'
        if match['short']:return history[-1]
        return 'Your '+thing+'’s name is '+history[-1]+'.'
