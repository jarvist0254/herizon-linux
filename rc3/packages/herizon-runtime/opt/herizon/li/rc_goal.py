"""One controller and conversation own a volatile project ledger.

Call handle on each turn under the controller turn lock. None means another
route owns it. Send only an explicit UI decision to finish under that same
lock. Tokens cannot be shared, replayed or restored from transcript text.
A hidden window can resume through its live controller. Call cancel on reset,
session switch, controller close or global cancellation. Private draft files
remain inspectable; they never restore authority in a new process/session.
"""
from dataclasses import dataclass, field
import os
import re
import secrets
import time

from li import rc_artifact as artifact, rc_project as project
from li.haven_context import private
from li.haven_guard import guard
from li.rc_commands import reply
from li.rc_intent import classify, creation_body, unsupported_language

_CASUAL = r'(?:(?:ok(?:ay)?|alright|all right|yeah|sure|actually|now)[, ]+)?(?:go ahead and )?'
_POLITE = _CASUAL+r'(?:(?:could|can|would|will) you )?(?:please )?'
_ITEM = (r'(?:it|this|that|(?:(?:my|the|this|that) )?(?:python )?'
         r'(?:program|script|code|source(?: code)?|draft|utility|project))')
_END = r'(?: again| now)?(?: for me)?(?: please)?'
_REFERENCE = re.compile(
    _POLITE+r'(?:(run|execute|test|review|preview|fix|repair|correct|debug) '+_ITEM+
    r'|(save) '+_ITEM+r'(?: (?:on|to) (?:the |my )?desktop)?|'
    r'(show)(?: me)? (?:(?:my|the|this|that) )?(?:python )?(?:source(?: code)?|program|script|code|draft)|'
    r'(run))'+_END)
_SAMPLE = re.compile(_POLITE+r'(?:run|test|execute) '+_ITEM+
                     r' with\s+(?:input(?:\s*:\s*|\s+))?(.+)',re.I)


_SEE = re.compile(_CASUAL+r'(?:(?:(?:can|could|may) i |(?:please )?let me )(?:see|review|inspect|look at) '
    r'|(?:please )?show me )(?:(?:my|the|this|that) )?(?:current |latest )?'
    r'(?:python )?(?:source(?: code)?|program|script|code|draft)'+_END)
_REQUIREMENT = re.compile(_CASUAL+r'(?P<subject>it|this|that|(?:the|this|that|my) (?:python )?'
    r'(?:script|program|code|utility|draft)) (?:should|must|needs to|has to|ought to) '
    r'(?:(?:also|instead|first|only|not) )*(?:ask for|prompt for|read|take|accept|input|print|display|'
    r'output|return|show|calculate|compute|count|convert|sort|parse|handle|validate|reject|include|'
    r'ignore|support|use|format|round|check|sum|remove|filter|split|report|reverse) .+')
_DID = (r'(?:did|have) you (?:really |actually )?(?:run|execute|save|test|saved|executed|tested) (?:'+_ITEM+r'|anything)')
_AUDIT = re.compile(r'(?:(?:so|wait|okay|ok|but)[, ]+)?(?:'
    r'what (?:actually |really )?(?:ran|was (?:run|executed|saved)|did you (?:actually |really )?(?:run|save|execute))'
    r'|'+_DID+r'|(?:was|is|did) '+_ITEM+r' (?:actually |really )?(?:run|executed|tested|saved|saved to disk))'
    r'(?:,? (?:and '+_DID+r"|or (?:is (?:that|this) )?(?:just )?(?:what you(?: would|'d)? expect(?:ed)? (?:it )?to (?:print|show|output)"
    r'|(?:guess|predict|assume|estimate|simulate)(?:ed)? (?:the |its )?(?:output|result|answer))))?')


def cancel_request(text):
    """Only complete, unqualified requests to stop work in this client."""
    q=' '.join(text.casefold().split()).rstrip(' .!?')
    return bool(re.fullmatch(_POLITE+
        r'(?:(?:stop|cancel)(?: it| this| that| the (?:script|project|program))?|never ?mind)'
        r'(?: now| please)?',q))


def followup_command(text):
    """Canonicalize only complete project requests without any free-form arguments."""
    value=' '.join(text.casefold().split()).rstrip('.!?')
    if _SEE.fullmatch(value):return 'review it'
    m=_REFERENCE.fullmatch(value)
    if m:
        verb=next(v for v in m.groups() if v)
        return ('review' if verb=='show' else verb)+' it'


def sample_request(text):
    """Preserve the user's data, including case and spacing. A question mark
    following a numeric argument belongs to the question, not the number.
    """
    match=_SAMPLE.fullmatch(text.strip())
    if not match:return
    value=match[1]
    if re.fullmatch(r'[+-]?\d+(?:\.\d+)?(?:(?: +| *, *)[+-]?\d+(?:\.\d+)?)*\?',value):
        return value[:-1]
    return value

def draft_warning(text):
    from li.rc_artifact import checked_task
    safe=checked_task(text)
    return bool(private(safe) or guard(safe))

def valid_input(value):
    """Only for the isolated, local stdin preview. Never put samples into history."""
    if len(value)>512 or not value.isprintable():return False
    if not private(value) and not guard(value):return True
    # Distinguish a short column of small integers from a long uninterrupted
    # identifier. Keep digit-by-digit codes and identity/card patterns blocked.
    if not re.fullmatch(r'-?\d{1,3}(?: +-?\d{1,3}){2,5}',value,re.ASCII):return False
    lengths=[len(v.lstrip('-')) for v in value.split()]
    return 6<sum(lengths)<10 and max(lengths)>1 and lengths!=[3,2,4]

TTL = 900
MAX_GOALS = 12


@dataclass
class Goal:
    request: str
    lines: int
    key: str = field(default_factory=lambda: 'p-'+secrets.token_hex(6))
    product: dict = None
    state: str = 'needs requirements'
    updated: float = field(default_factory=lambda: time.monotonic())
    saved: bool = False
    execution: str = 'not run'
    failure_kind: str = ''
    detail: str = ''
    revision: int = 1
    previous_lines: int = 0
    previous_save: str = ''
    previous_sha: str = ''

    @property
    def active(self):
        return self.state not in ('cancelled','expired','failed')


@dataclass(frozen=True)
class Review:
    token: str
    key: str
    action: str
    sample: str
    target: tuple
    cases: tuple


def _target(product):
    return tuple(product[k] for k in ('sha','path','dest','parent_id','utility'))


@dataclass
class Ledger:
    session: str
    goals: dict = field(default_factory=dict)
    review: Review = None
    awaiting_sample: str = ''
    # A bare "it" in a question can refer to ordinary chat after a topic switch.
    project_turn: bool = False
    # A failed or unsupported request supersedes the conversational reference,
    # not the stored file. An explicit review can reselect an older draft.
    unresolved: str = ''
    # User-delegated ideas expire with this conversation. Keep only the
    # disclosed task and the digest of the syntax, never any run permission.
    ideas: dict = field(default_factory=dict)
    examples: set = field(default_factory=set)


def _ledger(c):
    book = getattr(c,'_goal_book',None)
    if book is None or book.session != c.session_id:
        book = c._goal_book = Ledger(c.session_id)
    for g in book.goals.values():
        if g.active and time.monotonic()-g.updated >= TTL:
            g.state = 'expired'
            if book.review and book.review.key == g.key:
                book.review = None
    return book


def pending(c):
    book=_ledger(c)
    return bool(book.review or book.awaiting_sample) or any(g.active and not g.saved for g in book.goals.values())


def cancel(c):
    c._stop_goal.set()
    c._goal_book = Ledger(c.session_id)


def _reply(text, g=None, code=0, **kw):
    if g:
        kw['project_id'] = g.key
    r = reply(text, code, **kw)
    r['heads'] = {'route':'python_project'}
    return r


def _summary(g):
    p = g.product
    qualifier = _constraint(g.request)
    scope = f' Requested {qualifier}{g.lines} lines.' if g.lines else ''
    start = f'{g.key} · {g.state}.{scope}'
    detail = '' if g.state in ('expired','cancelled') else g.detail
    if not p:
        return start+' No Desktop file created. '+detail
    if g.revision > 1:
        start += f' Revision {g.revision}. Previous draft: {g.previous_lines} lines.'
        if g.previous_sha == p['sha']:
            start += ' Source unchanged from the previous draft.'
    if g.previous_save:
        start += ' Earlier save: '+g.previous_save+'.'
    lines = len(p['code'].splitlines())
    try:
        present=project.matches(p['path'],p['code'].encode())
    except (OSError,RuntimeError):
        present=False
    note='' if present else 'Private draft missing or changed. The figures refer to the reviewed source. '
    if g.saved:
        try:
            path = p['dest']
            current = project.matches(path,p['code'].encode())
        except (OSError,RuntimeError):
            current = False
        saved = ('Saved and verified' if current else 'Saved earlier, now missing or changed')+f": {p['dest']}"
    else:
        saved = f"No verified Desktop save. Target: {p['dest']}"
    return (f"{start} {lines} {'line' if lines==1 else 'lines'}, {len(p['code'].encode())} bytes. {saved}. {note}\n"
            f"Private draft: {p['path']}\nSHA-256 {p['sha']}\nSyntax validated. Execution: {g.execution}. "+detail)


def _preview(g):
    code = project.verified(g.product)
    return _summary(g)+'\nSource preview:\n'+code.rstrip()+'\nEnd of source.'


def _menu(g):
    return (f'/review {g.key} to inspect, /save {g.key} to review a new Desktop file, '
            f'/run {g.key} [sample input] to review an isolated test, or /cancel {g.key}. '
            'Separate approval required for each action. Expires after 15 minutes.')


_SIZE = re.compile(r'\b(?:(at most|up to|no more than|under|fewer than|less than|at least|over|more than)\s+)?'
                   r'(\d[\d,]*)(k?)[ -]*(?:lines?|loc)\b',re.I)


def _scope(text):
    m = _SIZE.search(text)
    return int(m[2].replace(',','')) * (1000 if m[3] else 1) if m else 0


def _constraint(text):
    m = _SIZE.search(text)
    return m[1].lower()+' ' if m and m[1] else ''


def _range(g):
    q = _constraint(g.request).strip()
    if not g.lines:
        return 0,None
    if q in ('at most','up to','no more than'):
        return 0,g.lines
    if q in ('under','fewer than','less than'):
        return 0,g.lines-1
    if q=='at least':
        return g.lines,None
    if q in ('over','more than'):
        return g.lines+1,None
    return g.lines,g.lines


def _topic_only(text):
    """A short subject without a task does not specify the input, units or output."""
    if '\n' in text or '\r' in text:return False
    words=' '.join(text.casefold().split()).rstrip('.!?')
    match=re.search(r'\b(?:script|program) for ((?:[a-z-]+ ){0,3}[a-z-]+)$',words)
    if not match or artifact._exact(text) or _outside_workspace(text):return False
    topic=match[1]
    return not re.search(
        r'\b(?:to|with|that|which|and|or|from|into|per|using|by|[a-z-]+ing|'
        r'calculator|counter|converter|tracker|planner|quiz|game|report|analyzer|generator|'
        r'parser|timer|sorter|validator|reader|formatter|simulator|checker|manager|editor|'
        r'sum|difference|product|quotient|average|mean|minimum|maximum|total|input|output|'
        r'sort|count|convert|read|print|calculate|compute|reverse|display|list|add|'
        r'filter|remove|extract|find|generate|rename|download|copy|move|delete|open|save)\b',topic)


def _unspecified(text):
    text = creation_body(text)
    if _topic_only(text):return True
    words = re.sub(r'[\w-]+\.py\b|\d[\d,]*k?[ -]*(?:lines?|loc)\b', '', text.casefold())
    keep = set(re.findall(r'[a-z]+',words)) - set((
        'please can could would will you i want need like give me lets us make create build generate code '
        'write program develop put together design draft an a my this that it the in of on at to for '
        'python python script scripts file project app application tool utility example called named '
        'save desktop and as short long large small simple useful executable working complete with exactly '
        'about around roughly at least more than up no under over something anything cool new another basic huge that does impressive interesting fun creative'
    ).split())
    return not keep


def _outside_workspace(request):
    """Do not offer a simulation as a working file, network or device utility."""
    task=' '.join(request.casefold().split())
    return bool(re.search(
        r'\b(?:rename|renames|renaming|delete|deletes|move|moves|organize|organizes|copy|copies|open|opens|scan|scans|edit|edits)'
        r'\b[^.!?]{0,55}\b(?:my |these |all |local |the )?(?:photos?|pictures?|files?|folders?|directories|documents?)\b'
        r'|\b(?:in|from|under|across) (?:a |my |the )?(?:directory|folder|filesystem)\b'
        r'|\b(?:downloads?|uploads?|web scraping|scrape|scrapes|http requests?|from the internet|sends? emails?)\b',
        task))


def _draft(c,book,g,prior=None):
    if draft_warning(g.request):
        g.state = 'failed'
        g.request = ''
        return _reply('Remove private or unsafe details. No project generated.',g,4)
    if artifact.input_layout(g.request)=='multiline':
        g.state='failed'
        g.detail='The sandbox accepts one line of input. Can the values share a line with a space or comma between them? No code generated.'
        return _reply(_summary(g),g,4)
    if _outside_workspace(g.request):
        g.state='failed'
        g.detail=('The Python sandbox cannot access files, devices or the internet. '
                  'I can work with one line of pasted text or numbers. No code generated.')
        return _reply(_summary(g),g,4)
    if c._goal_book is not book or not getattr(c,'_current_turn',lambda:True)():
        return _reply('Cancelled before drafting.',code=130)
    c._stop_goal.clear()
    if c._goal_book is not book:
        return _reply('Cancelled before drafting.',code=130)
    g.state = 'drafting'
    minimum,maximum = _range(g)
    large = minimum > 60 or bool(re.search(r'\b(?:large|multi-file|full-scale)\b',g.request,re.I))
    try:
        idea=book.ideas.get(g.key)
        if not prior and idea and g.request.endswith('\n'+idea):
            p=project.draft(c,g.request,large,idea=idea,exclude=book.examples)
            book.examples.add(project.source_id(p['code']))
        else:
            p=project.draft(c,g.request,large,prior=prior) if prior else project.draft(c,g.request,large)
        if c._stop_goal.is_set() or c._goal_book is not book:
            raise InterruptedError('Cancelled')
        g.product = p
        g.updated = time.monotonic()
        actual = len(p['code'].splitlines())
        mismatch = actual < minimum or (maximum is not None and actual > maximum)
        g.state = 'partial draft' if large or mismatch else 'draft'
        if large or mismatch:
            g.detail = ('Scope still open. Inspect this draft, test it with sample input, '
                        'then name the next change with /goal refine '+g.key+' <change>. '
                        'I can draft a small standalone step at a time, without padding.')
        if os.path.lexists(p['dest']):
            g.detail += ' Destination occupied. Saving will not overwrite it.'
        return _reply(p['description']+'\n'+_preview(g)+'\n'+_menu(g),g,diagnostics=p['diagnostics'])
    except Exception as exc:
        g.state = 'cancelled' if isinstance(exc,InterruptedError) or c._stop_goal.is_set() else 'failed'
        g.detail = ('Cancelled.' if g.state=='cancelled' else
                    f'{str(exc)[:250] or type(exc).__name__}. Try a smaller offline Python utility.')
        return _reply(_summary(g),g,130 if g.state=='cancelled' else 3)


def _unresolved(book):
    hint=(' Use /goals, then /review ID to select an earlier project.'
          if any(g.active for g in book.goals.values()) else '')
    return _reply(book.unresolved+' No pending Python action for this request.'+hint,code=4,_project_choice=True)


def _prepare(c,book,text,g=None):
    book.unresolved=('The revision failed. Previous source unchanged.' if g else
                     'The latest request failed to produce a new Python draft.')
    result=_refine(c,book,g,text) if g else _new(c,book,text)
    if not result.get('error'):
        book.unresolved=''
    return result


def _new(c,book,text):
    if draft_warning(text) or len(text.encode())>4000:
        return _reply('Remove private or unsafe details and keep the task under 4000 characters.',code=4)
    if len(book.goals)>=MAX_GOALS:
        old = next((k for k,g in book.goals.items() if not g.active or g.saved), None)
        if old is None:
            return _reply('Cancel a goal before starting another. Use /goals.',code=4)
        del book.goals[old]
    g = Goal(text,_scope(text))
    book.goals[g.key] = g
    if _unspecified(text):
        g.detail = ('What should the script do? Give an example input and expected output, or say “you choose” for an example. '
                    'For a large request I can draft and test one useful component at a time. '
                    'I will report actual line counts without padding.')
        return _reply(_summary(g),g)
    return _draft(c,book,g)


def _refine(c,book,g,extra):
    """Stage edits independently. Replace the live revision only after validation."""
    prior = _SIZE.sub('',g.request) if _scope(extra) else g.request
    request = prior+('\nRevision: ' if g.product else '\n')+extra
    if len(request.encode())>4000 or draft_warning(request):
        return _reply('Remove private or unsafe details and keep the task under 4000 characters.',g,4)
    if not g.product and _unspecified(request):
        g.request = request
        g.lines = _scope(request)
        return _reply(_summary(g),g)
    next_goal = Goal(request,_scope(request),key=g.key)
    if g.product:
        next_goal.revision = g.revision+1
        next_goal.previous_lines = len(g.product['code'].splitlines())
        next_goal.previous_sha = g.product['sha']
        next_goal.previous_save = str(g.product['dest']) if g.saved else g.previous_save
    try:source=project.verified(g.product) if g.product else None
    except (OSError,ValueError,RuntimeError):
        return _reply('Private draft changed. Nothing revised. Inspect the original file.',g,4)
    result = _draft(c,book,next_goal,prior=source)
    if result['error']:
        return _reply('Revision failed. Previous goal unchanged. '+next_goal.detail,g,result['code'])
    if c._goal_book is not book or c._stop_goal.is_set():
        return _reply('Revision cancelled.',g,130)
    book.goals[g.key] = next_goal
    return result


def _choose(book,key):
    if key:
        return book.goals.get(key)
    live = [g for g in book.goals.values() if g.active]
    if len(live)==1:
        return live[0]


def _list(book):
    order = sorted(book.goals.values(),key=lambda g:(g.active,g.updated),reverse=True)
    return '\n'.join(_summary(g) for g in order) or 'No Python goals in this session.'


def _waiting(g,action):
    """Explain the requested operation without replaying the initial brief."""
    messages={
        'confirm':"There is no source or action to approve yet. Tell me what the script should do.",
        'run':"There is no program to run yet. What should it read and what should it print?",
        'save':"There is no script to save yet. Give me the task first, then review the file.",
        'review':"There is no source to review yet. Describe the task to start a draft.",
        'status':"No draft yet. I still need the program's purpose and expected result.",
    }
    scope=f' Requested {_constraint(g.request)}{g.lines} lines.' if g.lines else ''
    return f'{g.key} · needs requirements.{scope} '+messages[action]+' No Desktop file created.'


# These are questions about the requested behavior, not instructions to act.
# Match the whole utterance. A question about e.g. "a script" is general help.
_TASK = r'(?:(?:my|the|this|that) (?:python )?(?:script|project|program|code|utility|draft))'
_BRIEF = re.compile(_POLITE+r'(?:(?:tell|remind) me )?(?:'
    r'what (?:did i (?:just )?ask|i (?:just )?asked) you to (?:write|make|create|build|program|develop|code)'
    r'|what (?:did i (?:ask for|request)|i (?:asked for|requested)) (?:in|for) '+_TASK+
    r'|what did i (?:want|ask) '+_TASK+r' to do'
    r'|what (?:is|was|should|does|will) '+_TASK+r' (?:supposed to |meant to |intended to )?do'
    r"|what(?:'s| is| was) the (?:purpose|goal|task) (?:of|for) "+_TASK+
    r'|what (?:are|were) the (?:requirements|instructions) for '+_TASK+
    r'|(?:describe|explain) (?:what '+_TASK+r' (?:does|will do)|'+_TASK+r')'
    r')(?: again| please)?')
_WHAT_IT_DOES = re.compile(_POLITE+
    r'(?:what (?:is|was|should|does|will) it (?:supposed to |meant to |intended to )?do'
    r'|what did i (?:want it to do|ask you to do|ask for)|what was my (?:original )?request'
    r'|explain what it (?:does|will do))(?: again| please)?')


def _brief(g):
    """Quote only the task and accepted changes. Never expose sample data or repair prompts."""
    request=g.request
    if (not g.active or not request or draft_warning(request) or
            not request.replace('\n',' ').isprintable()):
        return 'Project description unavailable.'
    parts=request.split('\nRevision: ')
    title='Requested task'
    original=parts[0].strip()
    first,_,last=original.rpartition('\n')
    if last in _IDEAS and first and _unspecified(first):
        original=last
        title='Chosen example'
    def quote(value):
        s=' '.join(value.split())
        return '“'+(s[:480]+'…' if len(s)>480 else s)+'”'
    lines=[title+': '+quote(original)]
    edits=[a for a in parts[1:] if not artifact.repair_kind(a)]
    if edits:
        lines.append(('Latest requested change: ' if len(edits)>1 else 'Requested change: ')+quote(edits[-1]))
    if g.state=='needs requirements':
        lines.append('I still need to know what the program should do.')
    else:
        lines.append('Use /review '+g.key+' to compare the code with the request.')
    return '\n'.join(lines)


def _purpose(book):
    if book.unresolved:return _unresolved(book)
    g=_choose(book,'')
    if g:return _reply(f'{g.key} · {g.state}.\n'+_brief(g),g)
    keys=[x.key for x in book.goals.values() if x.active]
    if keys:
        return _reply('Which project? Use /goal status ID. Active IDs: '+', '.join(keys))
    return _reply('No active Python project here. Use /goals to check this conversation.')


def _status(book):
    if book.unresolved:return _unresolved(book)
    g=_choose(book,'')
    if g and g.state=='needs requirements':
        return _reply(_waiting(g,'status'),g)
    return _reply(_list(book),g,_project_choice=bool(book.goals and not g))


def _repair(c,book,allow,other):
    if book.unresolved:return _unresolved(book)
    if not allow or other:
        return _reply('Choose a single project and review any pending action first. Nothing approved.',code=4)
    g=_choose(book,'')
    if not g:
        if any(x.active for x in book.goals.values()):
            return _reply('Which project? Use /goal refine ID <change>.\n'+_list(book),code=4)
        return _reply('No active Python project to repair. Check /goals.',code=4)
    if not g.product:return _reply(_waiting(g,'status'),g)
    if (g.execution!='failed' or g.failure_kind not in artifact.ProgramFailure.KINDS or
            g.product.get('utility')):
        return _reply(f'{g.key} · What needs to change? Use /goal refine {g.key} <change>. '
                      f'Last execution: {g.execution}. Nothing changed.',g)
    # Never pass exception text, stdin or stdout back to the model.
    return _prepare(c,book,artifact.repair_request(g.failure_kind),g)

def _action(c,book,action,key='',stdin=None,allow=True,*,spoken=False):
    if book.unresolved and not key:
        return _unresolved(book)
    g = _choose(book,key)
    if not g:
        if key:
            return _reply('Unknown project ID. See /goals.',code=4)
        if not any(g.active for g in book.goals.values()):
            return _reply('No pending Python action. Nothing approved.\n'+_list(book),code=4)
        return _reply('Which project? Specify the ID. Nothing approved.\n'+_list(book),code=4,_project_choice=True)
    if action=='status':
        return _reply(_summary(g)+('\n'+_brief(g) if g.active else ''),g)
    if not g.active:
        return _reply(_summary(g),g,4)
    if action=='cancel':
        g.state = 'cancelled'
        return _reply(_summary(g),g)
    if key and allow and action in ('review','run','save'):
        book.unresolved=''
    if not g.product:
        return _reply(_waiting(g,action),g)
    if not allow:
        return _reply('Use an interactive session with project review enabled.',g,4)
    try:
        preview = _preview(g)
    except Exception as exc:
        g.state = 'failed'
        return _reply(f'Draft verification failed. No action taken. {exc}',g,4)
    if action in ('review','confirm'):
        return _reply(preview+'\n'+_menu(g),g)
    if action=='save':
        if g.saved or os.path.lexists(g.product['dest']):
            return _reply('Destination already exists or was previously saved. No overwrite.\n'+_summary(g),g,4)
        details = 'Create this new Desktop file as your account? No overwrite. No execution.'
        cases = None
    elif action=='run':
        if stdin is not None and not valid_input(stdin):
            return _reply('Use a short, non-sensitive input line.',g,4)
        if stdin is None and not g.product.get('utility') and artifact.needs_input(g.product['code']):
            book.awaiting_sample=g.key
            return _reply(f'{g.key} · This draft reads standard input. What sample should it use? '
                          f'Reply with numbers, “input: Hello World” or /run {g.key} 7. '
                          'Use one non-sensitive line. Nothing has run.',g)
        if spoken and stdin is not None:
            mapped=project.labeled_input(g.product['code'],stdin)
            if mapped is None or not valid_input(mapped):
                return _reply(f'{g.key} - I could not match the labels and input order to this draft. '
                              f'Check /review {g.key}. Use /run {g.key} followed by the exact input line, '
                              f'or /goal refine {g.key} to specify the fields in order on one line. '
                              'Nothing has run from this request.',g,4)
            stdin=mapped
        cases = artifact.run_cases(g.product, None if stdin is None else stdin+'\n')
        details = (f'Run this private draft in isolated Python ({len(cases)} '
                   f'{"test" if len(cases)==1 else "tests"})? No network, home access or Desktop save.\n'
                   + '\n'.join(f'Arguments {args!r}, stdin {inp!r}, output checks {checks!r}'
                               for args,inp,checks in cases))
    else:
        return _reply('Choose /save or /run with a project ID.',g,4)
    token = secrets.token_hex(16)
    fixed_cases = tuple((tuple(args), inp, tuple(checks)) for args,inp,checks in (cases or ()))
    book.review = Review(token,g.key,action,stdin,_target(g.product),fixed_cases)
    return _reply(preview+'\n'+details,g,confirm_project=token,project_action=action)


def finish(c,token,approved):
    book = _ledger(c)
    review,book.review = book.review,None
    if not review or not isinstance(token,str) or token!=review.token:
        return _reply('Missing, expired or superseded review. Nothing approved.',code=4)
    action = review.action
    g = book.goals[review.key]
    if approved is not True or not g.active or c._stop_goal.is_set():
        return _reply(f'{action.capitalize()} denied. No new action taken.\n'+_summary(g),g,4)
    try:
        product = g.product.copy()
        if _target(product)!=review.target:
            raise ValueError('Review changed')
        code = project.verified(product)
        if c._goal_book is not book or book.session != c.session_id or c._stop_goal.is_set():
            raise InterruptedError('Session changed or cancelled')
        if action=='save':
            result = project.save_reviewed(c,product)
            if result['error']:
                return _reply(result['answer'],g,result['code'])
            g.saved = True
            return _reply(_summary(g),g,saved_path=result['saved_path'],sha256=product['sha'])
        output = artifact.run_reviewed(code,review.cases,c._stop_goal.is_set)
        g.failure_kind = ''
        checked = any(checks for _,_,checks in review.cases)
        g.execution = ('isolated fixture checks passed' if checked else
                       'isolated run exited 0, output not automatically checked')
        return _reply(_summary(g)+'\nProgram output:\n'+(output or '(empty)'),g)
    except Exception as exc:
        if action=='run':
            g.execution = 'cancelled' if isinstance(exc,InterruptedError) else 'failed'
            g.failure_kind=exc.kind if isinstance(exc,artifact.ProgramFailure) else ''
        return _reply(f'{action.capitalize()} failed. {str(exc)[:500]}\n'+_summary(g),g,3)


_DELEGATE = (_CASUAL+r"(?:please )?(?:just )?(?:(?:anything|something) (?:simple|basic|useful|fun)[, ]+)?"
             r"(?:surprise me|you (?:choose|pick|decide)(?: what it (?:does|should do))?|your (?:choice|call)|"
             r"(?:pick|choose) (?:one|something)(?: simple| basic| useful| fun)?(?: for me)?|whatever you (?:want|like)|anything useful)")
_IDEAS = (
    'Print all the even numbers from 2 to 20.',
    'Print the sum of all integers from 1 through 100.',
    'Print the Fibonacci sequence up to 20.',
    'Print the prime numbers less than 30.',
)


def _suggest(c,book,g,allow):
    """A delegated example chooses a brief, never a prewritten program."""
    if not allow:return _reply('Project drafting requires an interactive session.',g,4)
    options=[item for item in _IDEAS if item not in book.ideas.values()]
    if not options:
        return _reply(g.key+' · I’ve used all my example ideas in this chat. Give me an example input and expected output to make a different script.',g)
    task=secrets.choice(options)
    book.ideas[g.key]=task
    result=_prepare(c,book,task,g)
    result['answer']='I chose this task: '+task+'\n'+result['answer']
    return result


def handle(c,text,*,allow_project=True):
    book = _ledger(c)
    recent,book.project_turn=book.project_turn,False
    result=_dispatch(c,book,text,recent,allow_project)
    book.project_turn=bool(result and (result.pop('_project_choice',False) or result.get('project_id')))
    return result


def _dispatch(c,book,text,recent,allow_project):
    previous,book.review = book.review,None
    awaiting,book.awaiting_sample=book.awaiting_sample,''
    if not recent and _SEE.fullmatch(' '.join(text.casefold().split()).rstrip('.!?')) and not _REFERENCE.fullmatch(
            ' '.join(text.casefold().split()).rstrip('.!?')):
        return None
    raw = followup_command(text) or text.strip()
    q = ' '.join(raw.casefold().split()).rstrip(' .!?')
    if q in ('/goals','/goal list') or (q in ('/goal status','/goal') and book.goals):
        return _reply(_list(book)+'\nFor older saved goals, use /goal list saved.')
    if q=='/goal list saved':
        from li.haven_goals import run
        try:
            return _reply(run('/goal list',None))
        except (OSError,ValueError,KeyError):
            return _reply('Could not read saved goals. Check your private goals folder.',code=4)
    m = re.fullmatch(r'/(?:goal\s+)?(status|review|resume|save|run|cancel|confirm|refine)(?:\s+(\S+))?(?:\s+(.+))?',raw,re.I|re.S)
    if m:
        action,key,extra = m.groups()
        action = action.lower()
        if not key and action in ('cancel','status','resume','run'):
            return None
        if key and key not in book.goals and action in ('run','resume','cancel','status') and not key.startswith('p-'):
            return None
        if action=='refine':
            g = _choose(book,key)
            if not g or not g.active or not extra or not allow_project:
                return _reply('Use /goal refine ID <change> for an active goal.',code=4)
            language=unsupported_language('/goal '+extra,pending=True)
            if language:
                book.unresolved=f'I can revise Python here. No {language} program was created or run.'
                return _unresolved(book)
            return _prepare(c,book,extra,g)
        if extra and action!='run':
            return _reply('Unexpected arguments. Nothing approved.',code=4)
        return _action(c,book,'review' if action=='resume' else action,key,extra,allow_project)
    if raw.startswith('/') and not q.startswith('/goal '):
        return None
    question=q.replace('’',"'")
    if (recent and not book.unresolved and not any(g.active for g in book.goals.values())
            and any(g.state=='cancelled' for g in book.goals.values())
            and re.fullmatch(_POLITE+r'(?:try|pick|choose|do) (?:something else|another one|a different one)',q)):
        return _reply('The previous project stays cancelled. Would you like a new Python script or a different task?')
    if book.goals and _AUDIT.fullmatch(question) and (recent or
            re.search(r'\b(?:program|script|code|draft|project|utility)\b',question)):
        if book.unresolved:return _unresolved(book)
        current=_choose(book,'')
        if current:return _reply(_summary(current),current)
        if any(g.active for g in book.goals.values()):
            return _reply('Which project? Use /goal status ID.\n'+_list(book),_project_choice=True)
        return _status(book)
    if _BRIEF.fullmatch(question) or (recent and _WHAT_IT_DOES.fullmatch(question)):
        return _purpose(book)
    if q.startswith('/goal ') and not _scope(raw):
        from li.goal_recipes import recipe
        if recipe(raw[6:]):
            book.unresolved='The latest request uses a separate saved goal. Check /goal list saved.'
            return None
    language=unsupported_language(raw,pending=any(g.active for g in book.goals.values()))
    if language:
        book.unresolved=(f'I can explain {language} code. Custom projects here support Python only. '
                         f'No {language} file was created or run.')
        return _unresolved(book)
    other = bool(getattr(c,'_previews',None) or getattr(getattr(c,'desktop',None),'pending',False))
    if awaiting and not other:
        sample=re.fullmatch(r'(?:input|sample) *: *(.+)',raw,re.I)
        if sample or re.fullmatch(r'[+-]?\d+(?:\.\d+)?(?:(?: +| *, *)[+-]?\d+(?:\.\d+)?)*',raw,re.ASCII):
            return _action(c,book,'run',awaiting,sample[1] if sample else raw,allow_project)
    if re.fullmatch(r'(?:please )?(?:confirm|approve|yes|yes please|okay|ok)',q) and (book.goals or q not in ('ok','okay')):
        if other:
            return _reply('Specify the action and ID. Nothing approved.',code=4)
        if previous and len([g for g in book.goals.values() if g.active])==1 and allow_project:
            g = book.goals[previous.key]
            # Restore only the reviewed parameters, never authority to execute.
            if _target(g.product)!=previous.target:
                return _reply('Review changed. Nothing approved.',g,4)
            return _action(c,book,previous.action,g.key,previous.sample)
        return _action(c,book,'confirm',allow=allow_project)
    if book.goals and re.fullmatch(r"(?:please )?(?:don't|don’t|dont|do not|never) "
                                    r"(?:save|run|execute|publish|write|approve)(?: .*)?",q):
        return _reply('Nothing approved. No new file saved or code run.')
    if book.goals and re.fullmatch(r'(?:(?:can|could|would|will) you )?(?:please )?(?:fix|repair|correct|debug) '
                                   r'(?:it|this|that|(?:the |my )?(?:python )?(?:script|program|draft|code|error|bug))(?: please)?',q):
        return _repair(c,book,allow_project,other)
    if book.goals and (cancel_request(q) or q in ('reject','deny','no','no thanks','no, thanks','no thank you','no, thank you')):
        return _action(c,book,'cancel',previous.key if previous else '')
    if re.fullmatch(r'(?:please )?(?:did you (?:make|write|save|create|finish|run)|have you (?:made|written|saved|created|finished|run)|where is|where.s|what happened to|show|check|status of|what.s the status of) (?:my |the |that )?(?:python )?(?:script|program|project|file|draft|goal|it)',q):
        return _status(book)
    if (q in ('what did you make','what did you create','what did you build','what did you run') or
            book.goals and re.fullmatch(
                r"(?:how many (?:lines|bytes)(?: (?:of code|is it|did you (?:write|make)|are there|does it have|in (?:the )?(?:script|draft)))?"
                r"|how (?:long|big) is (?:it|the (?:script|program|file|draft))|where (?:did you (?:put|save|write) it|is it)"
                r"|did it (?:run|work|finish|pass|fail)|is it (?:ready|done|saved|complete)|what (?:do i run|was the (?:result|output))"
                r"|what(?:'s| is) (?:the )?(?:filename|file name|file called|output|status|result|path))",q)):
        return _status(book)
    if book.goals or not other:
        sample=sample_request(raw)
        if sample is not None:
            if other:
                return _reply('Specify the action and ID. Nothing approved.',code=4)
            literal=re.match(_POLITE+r'(?:run|test|execute) '+_ITEM+r' with\s+input(?:\s*:|\s+)',raw,re.I)
            return _action(c,book,'run',stdin=sample,allow=allow_project,spoken=not literal)
        m = re.fullmatch(r'(?:please )?(save|run|review|execute|test|publish|preview) (?:the |my |that )?(?:python )?(?:script|file|draft|project|it|this|that)(?: on (?:the |my )?desktop)?(?: please)?',q)
        if m:
            if other:
                return _reply('Specify the action and ID. Nothing approved.',code=4)
            action = {'execute':'run','test':'run','publish':'save','preview':'review'}.get(m[1],m[1])
            return _action(c,book,action,allow=allow_project)
    change=_REQUIREMENT.fullmatch(question) if book.goals else None
    if change and (recent or ' ' in change['subject']) and any(g.active and g.product for g in book.goals.values()):
        if book.unresolved:return _unresolved(book)
        if other:return _reply('Review or cancel the pending action first. Nothing changed.',code=4)
        current=_choose(book,'')
        if not current:return _reply('Which project? Use /goal refine ID <change>.\n'+_list(book),_project_choice=True)
        return handle(c,'/goal refine '+current.key+' '+raw,allow_project=allow_project)
    waiting = [] if book.unresolved else [g for g in book.goals.values() if g.state=='needs requirements']
    if waiting:
        followup = re.match(
            r'^(?:(?:make|build|turn|change|write) (?:it|that|this)\b|'
            r'(?:it|the script|the program|that) (?:should|needs to|must|will|takes?|reads?|prints?|counts?)\b|'
            r'(?:i want (?:it|a script) to |(?:a|an|the) (?:[\w,-]+[ -]){0,4}'
            r'(?:calculator|counter|tool|utility|program|script|converter|tracker|planner|quiz)\b)|'
            r'(?:read|count|print|calculate|convert|take|accept|compute|input|output|sort|sum|parse)\b)', q)
        delegated=re.fullmatch(_DELEGATE,q)
        if (followup or delegated) and not re.search(r'\b(bash|powershell|javascript|typescript|ruby|java|rust|poem|story|essay|song)\b',q):
            if len(waiting)>1:
                return _reply('Which project? Use /goal refine ID <requirements>.\n'+_list(book))
            if delegated:return _suggest(c,book,waiting[0],allow_project)
            return handle(c,'/goal refine '+waiting[0].key+' '+raw,allow_project=allow_project)
    # Inline delegation is valid only when the initial request has no
    # substantive requirements. Never discard an existing specification.
    inline=re.fullmatch(r"(.+?)[.,! ]+"+_DELEGATE+r"[.!?]*",raw,re.I)
    if (inline and _unspecified(inline[1]) and classify(inline[1],[])['kind']=='artifact'
            and not draft_warning(raw)):
        if not allow_project:return _reply('Project drafting requires an interactive session.',code=4)
        result=_prepare(c,book,inline[1])
        if result.get('error'):return result
        return _suggest(c,book,book.goals[result['project_id']],allow_project)
    if book.goals and re.match(r'^(?:please )?(?:change|modify|update|extend|revise|rewrite|make|refine|fix|correct|repair) '
                               r'(?:it|the (?:python )?(?:program|script|utility)) (?:to |by |with |so |also |print |read |calculate |count |accept )',q):
        if book.unresolved:return _unresolved(book)
        g = _choose(book,'')
        if g:
            return handle(c,'/goal refine '+g.key+' '+raw,allow_project=allow_project)
        return _reply('Which project? Use /goal refine ID <change>.\n'+_list(book),_project_choice=True)
    route = classify(raw,[])
    if route['kind']=='artifact':
        if not allow_project:
            return _reply('Project drafting requires an interactive session.',code=4)
        return _prepare(c,book,re.sub(r'(?i)^/goal\s+','',raw))
    return None
