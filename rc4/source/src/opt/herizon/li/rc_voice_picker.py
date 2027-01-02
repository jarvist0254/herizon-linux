"""Review a recording without granting it authority to choose an operation."""
import re
import unicodedata
from types import MappingProxyType

CHOICES = MappingProxyType({
    'status': 'Check availability',
    'capabilities': 'List supported operations',
    'diagnostics': 'Inspect local dependencies',
    'test': 'Run the isolated observation test',
    'editor': 'Inspect menus in a separate blank Mousepad',
    'cancel': 'Stop the current NOCA operation',
})
CAUTION = ('English recognition can miss “not”. Check the action before choosing it. '
           'Nothing has been sent.')
# A single matching word buried in unrelated speech cannot enable a draft.
# Never infer the missing parts of a phrase from a recognizer's output.
_PHRASES = {
    'status': ('show status', 'check status', 'check availability', 'show noca status',
               'tell me noca status', 'what is the status', 'check noca status', 'is noca available'),
    'capabilities': ('list capabilities', 'list supported operations',
                     'show noca capabilities', 'what noca capabilities are available',
                     'what can noca do', 'what is noca'),
    'diagnostics': ('show diagnostics', 'run diagnostics', 'show noca diagnostics'),
    'test': ('run a test', 'run the test', 'run a noca test', 'run the noca test',
             'run the supported noca test workload', 'run the isolated observation test'),
    'editor': ('inspect the editor menus', 'inspect the text editor menus', 'show menu options'),
    'cancel': ('stop', 'abort', 'cancel operation', 'cancel the operation',
               'cancel the noca operation', 'stop the current noca operation'),
}
_COMPLETE = MappingProxyType({
    **{prefix + op: op for op in CHOICES if op != 'editor'
       for prefix in ('', 'please ', 'now ', 'show ', 'the ', 'begin ', 'choose ', 'perform ', 'noca ')},
    **{prefix + phrase: op for op, variants in _PHRASES.items() for phrase in variants
       for prefix in ('', 'please ', 'now ', 'this time ')},
})
_NEGATIVES = {'no', 'not', 'never', 'without', 'dont', 'cannot', 'avoid',
              'neither', 'nor', 'negative', 'nothing', 'instead', 'wait',
              'wont', 'cant', 'shouldnt', 'wouldnt', 'do-not', 'refuse'}
_RESTRICTED = {'delete', 'erase', 'remove', 'wipe', 'destroy', 'format',
               'overwrite', 'shutdown', 'reboot', 'uninstall', 'discard',
               'forget', 'reset', 'approve', 'confirm', 'send', 'submit', 'execute'}


def draft(selection):
    if type(selection) is not str or selection not in CHOICES:
        return ''
    return '/noca ' + selection


def _normalize(text):
    return unicodedata.normalize('NFKC', text).casefold().replace('’', "'")


def _words(text):
    return set(re.findall(r"[a-z]+(?:'[a-z]+)?", _normalize(text)))


def _operation(raw):
    if not isinstance(raw, str) or not raw.strip() or not raw.isprintable():
        return None, 'No clear speech'
    words = _words(raw)
    if words & _RESTRICTED or _normalize(raw).lstrip().startswith(('/', ':')):
        return None, 'Unsupported command'
    actions = words.intersection(CHOICES)
    if words & {'stop', 'abort'}:
        actions.add('cancel')
    action = next(iter(actions)) if len(actions) == 1 else None
    if words & _NEGATIVES or any(w.endswith("n't") for w in words):
        return action, 'NEGATIVE — do not proceed'
    exact = _COMPLETE.get(' '.join(_normalize(raw).split()))
    if exact is None or (actions and actions != {exact}):
        return action, 'Uncertain or conflicting request'
    return exact, None


def review(raw):
    action, reason = _operation(raw)
    label = CHOICES.get(action, 'Unclear')
    return 'Heard action: ' + label + ' | Polarity: ' + (reason or 'No negation detected'), reason is None


def permitted(raw, selection):
    """A typed selection is mandatory, even if the transcript seems clear."""
    action, reason = _operation(raw)
    return reason is None and bool(draft(selection)) and selection == action


def dictation_safe(raw):
    if not isinstance(raw, str) or not raw.strip() or not raw.isprintable():
        return False
    text = _normalize(raw)
    if text.lstrip().startswith(('/', ':')) or _words(text) & (_RESTRICTED | {'noca', 'cancel', 'stop'}):
        return False
    phrase = ' '.join(text.strip().rstrip(' .?!').split())
    if phrase in ('new chat', 'reset context', 'clear context', 'forget this conversation'):
        return False
    # Dictation may request a review, but it cannot approve a pending action.
    return not re.fullmatch(
        r"(?:please )?(?:yes|yep|yeah|y|ok|okay|sure|go ahead|do it|proceed|"
        r"run it|run that|save it|write it|i agree|i authorize|sounds good)(?:[, ]+please)?", phrase)


# The secondary Vosk vocabulary is never an intent router. Only an explicit
# review can replace words, and the regular submission checks still apply.
_COLORS = 'black white red green blue gray grey brown orange yellow purple pink violet silver gold turquoise cyan navy teal indigo beige coral maroon tan olive'.split()
_IDENTITY = (
    'who are you', 'what should i call you', 'what can i call you', 'tell me your name',
    'what is your name', 'what is my name', 'who am i', 'do you know my name',
)
_RECALL = tuple(
    prefix + ' my favorite ' + item
    for prefix in ('what is', 'tell me', 'can you tell me', 'do you know', 'do you remember')
    for item in ('color','food','animal','movie','book','song','sport')
) + ('which color is my favorite', 'which colour is my favorite')
_REMEMBER = tuple(
    prefix + ' my favorite ' + item + ' is ' + color
    for prefix in ('remember', 'remember that', 'please remember', 'please remember that')
    for item in ('color',) for color in _COLORS
)
_FOCUS = tuple(
    first + ' ' + noun + ' is ' + adjective
    for first in ('which','what') for noun in ('window','app','application')
    for adjective in ('in focus','focused','active','in the foreground')
) + tuple(
    first + ' ' + adjective + ' ' + noun
    for first in ('show the','what is the','what is my','show me the')
    for adjective in ('active','current','focused','foreground')
    for noun in ('window','app','application')
)
_READ_ONLY = ('check availability','show status','check status','list capabilities',
              'list supported operations','show capabilities')
_CAUTION_WORDS = _RESTRICTED | _NEGATIVES | {
    'test','stop','abort','cancel','maybe','perhaps','unless','or','except','and',
    'noca','nokia','local','password','secret','pin','private',
}
_BACKGROUND = ('[unk]', 'no', 'never', 'do not', 'stop', 'cancel', 'test', 'yes',
               'instead', 'without', 'nokia', 'local', 'not now','do not do that')


def _context_phrases(raw):
    if not isinstance(raw, str) or len(raw)>100 or not re.fullmatch(r"[a-zA-Z' ]+", raw):
        return ()
    w = _words(raw)
    if w & _CAUTION_WORDS or any(s.endswith("n't") for s in w):
        return ()
    if 'remember' in w and 'favorite' in w and 'my' in w and raw.startswith(('remember ', 'please remember ')):
        return _REMEMBER
    if w & {'window','app','application','focus','active','focused'} and w & {'what','which','show'}:
        return _FOCUS
    if 'my' in w and 'favorite' in w:
        return _RECALL
    if w & {'name','your','you'} and w & {'what','who','call','tell'}:
        return _IDENTITY
    if w & {'check','show','list'} and w & {'status','availability','capabilities','operations'}:
        return _READ_ONLY
    return ()


def listening_hints(raw):
    phrases = _context_phrases(raw)
    if not phrases or raw in phrases:
        return ()
    return phrases + _BACKGROUND


def reviewable(raw, alternative):
    phrases = _context_phrases(raw)
    if not phrases or alternative == raw or alternative not in phrases:
        return False
    words, target = _words(raw), _words(alternative)
    if len(words & target)<2 or abs(len(raw.split())-len(alternative.split()))>1:
        return False
    # A recognizer cannot correct an explicitly heard value to a different one.
    if (words & set(_COLORS)) - target:
        return False
    if phrases is _READ_ONLY:
        return (raw.split()[0] == alternative.split()[0] and
                raw.split()[-1] == alternative.split()[-1] and
                not any(permitted(raw, action) for action in CHOICES))
    return dictation_safe(raw) and dictation_safe(alternative)


def select_alternative(raw, hypotheses):
    """Only focus questions can use a lower-ranked read-only hypothesis."""
    if not hypotheses:
        return ''
    best = hypotheses[0]
    if '[unk]' in best or _words(best) & _CAUTION_WORDS:
        return ''
    if reviewable(raw, best):
        return best
    if _context_phrases(raw) is _FOCUS:
        for candidate in hypotheses[1:3]:
            if reviewable(raw, candidate):
                return candidate
    return ''


def suggestion(result, noca=False):
    """Return at most one optional transcript. Keep the original unless chosen."""
    options = getattr(result,'alternatives',())
    if len(options) != 1 or not reviewable(result.text, options[0]):
        return ''
    return options[0] if (options[0] in _READ_ONLY) == noca else ''
