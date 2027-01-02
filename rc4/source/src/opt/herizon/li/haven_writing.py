"""Small offline drafting helpers. Unrecognized requests fall through to Herizon."""

import re


def _match(pattern, text):
    return re.fullmatch(pattern, text, re.IGNORECASE)


# Keep the words following the request verb intact, including dates and times.
def _kinder(text):
    m = _match(
        r'(?:make|rewrite|rephrase|soften) (?:this |the following )?'
        r'(?:(?:request|message|sentence|email|text) )?(?:sound |to be |to sound |in a )?'
        r'(?:a bit |a little )?(?:more )?(?:polite|politely|kind|kindly|kinder|nicer|friendlier|softer)'
        r'(?: tone)?(?: without changing (?:the )?(?:deadline|meaning|date))?'
        r'\s*[:.]?\s*(?:"([^"]+)"|“([^”]+)”|\x27([^\x27]+)\x27|‘([^’]+)’)(?:[.!?])?', text)
    if not m:
        return None
    original = next(group.strip() for group in m.groups() if group)
    m = _match(
        r'(?:(?:can you|could you|would you|i need you to|you need to|you must) )?'
        r'(?:please )?(send|share|finish|submit|review|check|reply|respond|confirm|call|return|'
        r'bring|provide|give|update|complete|forward|deliver|prepare|pay|turn in|let|email|'
        r'get|upload|schedule|move|reschedule|fix|join|arrive|stop|leave|wait|help|do not)'
        r' (.+)', original)
    if not m:
        return None
    tail = m[2].rstrip('!?')
    if tail.endswith('.') and not re.search(r'\b[aApP]\.[mM]\.$', tail):
        tail = tail[:-1]
    if not tail or re.search(r'[!?]|\.\s+[A-Z]', tail) or tail.endswith('...'):
        return None
    verb = 'not' if m[1].lower() == 'do not' else m[1].lower()
    return f'Could you please {verb} {tail}? Thank you!'


_DRINKS = {
    'tea': 'Put a tea bag in a mug and pour in a cup of hot water. Steep for the time on the package, usually 3 to 5 minutes. Remove the bag and let the tea cool a little before drinking.',
    'black tea': 'Pour one cup of freshly boiled water over a black tea bag. Steep for 3 to 5 minutes, then remove the bag. Let it cool a little before drinking.',
    'green tea': 'Pour one cup of water at about 80 °C (176 °F) over a green tea bag. Steep for 2 to 3 minutes. Remove the bag and let the tea cool a little.',
    'instant coffee': 'Add a teaspoon of instant coffee to a mug. Pour in one cup of hot water, stir until dissolved and let it cool a little.',
}


def _recipe(text):
    m = _match(
        r'(?:how (?:do i|can i|to) (?:make|brew|prepare)|'
        r'(?:show|tell|teach) me how to (?:make|brew|prepare)|'
        r'(?:(?:give me|write|share) )?(?:a )?(?:simple |easy |quick )?(?:recipe for|steps to make)) '
        r'(?:a |one )?(?:simple |easy |quick )?(?:cup of |mug of )?'
        r'(tea|black tea|green tea|instant coffee)(?: at home)?', text)
    return _DRINKS[m[1].lower()] if m else None


_NAME = r"[^\W\d_]+(?:[-'’][^\W\d_]+)*(?: [^\W\d_]+){0,2}"
_NOTE = r'(?:e-?mail|note|message|text|letter|invitation)'
_DAY = (r"(?:(?:this|next|last) )?(?:today|tomorrow|yesterday|tonight|week|"
        r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)")
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
          r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_DATE = (rf"(?:(?:{_DAY},? )?{_MONTH} \d{{1,2}}(?:st|nd|rd|th)?(?:,? \d{{4}})?"
         rf"|{_DAY}|\d{{1,4}}[-/]\d{{1,2}}(?:[-/]\d{{1,4}})?)")
_CLOCK = (r"(?:noon|midnight|morning|afternoon|evening|\d{1,2}(?::\d{2})?"
          r"(?: ?[ap]\.?m\.?)?(?: (?:[ECMP][DS]?T|UTC|GMT))?)")
_WHEN = rf"(?:{_DATE}(?: (?:at )?{_CLOCK})?|{_CLOCK}(?: on {_DATE})?)"
_SUBJECT = rf"(?:(?:a|an|the|our|my|your) )?(?:{_WHEN}(?:['’]s)? )?(?:meeting|call|appointment)"


def _subject(value):
    value = re.sub(r'^an? ', 'our ', value, flags=re.I)
    if value.lower() in ('meeting', 'call', 'appointment'):
        return 'our ' + value
    return value


def _welcome(text, single=False):
    length = _match(r'(.+?) in (?:one|1|a single) (?:short )?sentence', text)
    if length:
        text, single = length[1], True
    text = re.sub(rf"^{_NOTE} (?:to |that )?(?:welcoming|welcome|welcomes) ", "welcome ", text, flags=re.I)
    text = re.sub(r" (?:to|for) (?:our |the )?team$", "", text, flags=re.I)
    m = _match(
        rf'(?:welcome|greeting|welcoming)(?: {_NOTE})?(?: for| to)?'
        rf'(?: (?:(?:a |our |the )?(?:new )?(?:colleague|coworker|co-worker|employee|team member|'
        rf'teammate|hire|member|neighbor|student|(?:(?:Herizon )?Linux )?users?|friends?|visitors?|guests?|team|everyone)'
        rf'(?: (?:named |called )?({_NAME}))?|({_NAME})))?(?: to (?:the |our )?team)?', text)
    if not m:
        return None
    name = m[1] or m[2]
    if name and not all(part[0].isupper() for part in name.split()):
        return None
    greeting = f'Welcome, {name}!' if name else 'Welcome!'
    if "linux" in text.lower():
        system = "Herizon Linux" if "herizon" in text.lower() else "Linux"
        greeting = f"Welcome to {system}" + (f", {name}!" if name else "!")
    if single:
        return greeting[:-1] + " — we’re glad you’re here!"
    return f"{greeting} We’re glad you’re here and happy to help you get started."


def _meeting(text):
    # Require a meeting noun and explicit writing intent. Never schedule or send.
    if not re.search(r'\b(?:meeting|call|appointment)\b', text, re.I):
        return None
    if re.search(r'\b(?:and|but|except|instead of|not|unless|including|because|mention)\b', text, re.I):
        return None
    if re.search(r'\b(?:cancel|decline|send|include|ignore|delete|publish|also|instead|then|omit)\b', text, re.I):
        return None
    recipient = ''
    to = _match(rf'{_NOTE} to ({_NAME}) (?:asking |requesting )?to (.+)', text)
    if to and all(p[0].isupper() for p in to[1].split()):
        recipient = f'Hi {to[1]},\n\n'
        text = to[2]
    else:
        text = re.sub(rf'^{_NOTE} (?:asking |requesting )?(?:to )?', '', text, flags=re.I)

    confirm = _match(
        rf'(?:confirm|confirming|to confirm) (?:(?:a|an|the|our|my) )?'
        rf'(meeting|call|appointment) ((?:on |at |for )?{_WHEN})', text)
    if confirm:
        event = confirm[1].lower()
        when = confirm[2]
        if re.search(r'\b(?:yesterday|last)\b',when,re.I):
            return None
        greeting = recipient or 'Hello,\n\n'
        return (f'Subject: {event.capitalize()} confirmation\n\n{greeting}'
                f'I am writing to confirm our {event} {when.rstrip(".")}. '
                'Please let me know if anything changes.\n\nBest regards,\n[Your name]')

    person = _match(rf'(?:thank|thanking) ({_NAME}) for (.+)', text)
    if person and not recipient and all(p[0].isupper() for p in person[1].split()):
        recipient = f'Hi {person[1]},\n\n'
        text = 'thanks for ' + person[2]
    thanks = _match(
        rf'(?:(?:thank[- ]?you|thanks)(?: {_NOTE})?|thanking (?:someone|them|the team))'
        rf'(?: to ({_NAME}))? (?:after|following|for|about) (.+)', text)
    if thanks:
        if thanks[1]:
            if recipient or not all(p[0].isupper() for p in thanks[1].split()):
                return None
            recipient = f'Hi {thanks[1]},\n\n'
        if not _match(rf"{_SUBJECT}(?: (?:on |at )?{_WHEN})?"
                      rf"(?: (?:about|on|to discuss) [\w -]{{1,50}})?", thanks[2]):
            return None
        subject = _subject(thanks[2])
        stop = '' if subject.endswith('.') else '.'
        return recipient + f'Thank you for making time for {subject}{stop} I appreciated hearing your perspective.'

    move = _match(
        rf'(?:reschedule|rescheduling|move|postpone|push back) ({_SUBJECT})'
        rf'(?: ((?:(?:from |on |at |for )?{_WHEN}(?: to {_WHEN})?|to {_WHEN})))?', text)
    if not move:
        return None
    subject = _subject(move[1])
    time = move[2]
    later = text.lower().startswith(('postpone ', 'push back '))
    if time and re.search(r'\bto\b', time, re.I):
        verb = 'postpone' if later else 'move'
        return recipient + f'Could we {verb} {subject} {time}? Please let me know if that works for you.'
    verb = 'postpone' if later else 'reschedule'
    return recipient + f'Could we {verb} {subject}' + (f' {time}' if time else '') + '? What time would work best for you?'


_LENGTH = r'(?:(?:a )?(?:single|one|1) (?:short )?sentence|one-sentence)'
_SHORT = r'(?:(?:short|quick|warm|brief|friendly|simple|polite|professional|two-sentence) ){0,4}'
_WRITE = rf'(?:help me )?(?:write|draft|compose|create|give me) (?:a |an |me a |me an )?{_SHORT}'
_ITEM = r"[\w-]+(?: [\w-]+){0,5}"


def _invitation(request):
    m = _match(
        rf'(?:{_LENGTH} )?(?:inviting|invite|invitation (?:inviting|to)) '
        rf'(?:(?:my|our|the) )?({_ITEM}) to ((?:a |an |the |our )?{_ITEM}) '
        rf'((?:at |on )?{_WHEN})(?:[.,] (?:please )?(?:mention|include|ask them to bring) '
        rf'(?:(?:to )?bring(?:ing)? )?({_ITEM}))?', request)
    if not m:
        return None
    audience, event, when, item = m.groups()
    if re.search(r'\b(?:not|except|without|instead|cancel|send|ignore|avoid|no|never)\b', request, re.I):
        return None
    if item and re.search(r'\b(?:parking|address|location|date|time|weather|price|fees?|rules?|RSVP)\b', item, re.I):
        return None
    result = f'{audience[0].upper()}{audience[1:]}, please join us for {event} {when}'
    return result + (f' and bring {item}' if item else '') + '!'


def _contextual(context, request):
    """Use facts only in the kind of draft they support."""
    if _match(r'(?:a |our |the )?(?:(?:first-time|new|first|special) )?'
              r'(?:visitor|guest|colleague|teammate|neighbor|customer) '
              r'(?:is arriving|arrives|is coming|is here|will arrive)'
              r'(?: (?:soon|today|tomorrow|in [\w-]+ (?:minutes?|hours?)))?', context):
        return _welcome(request)

    move = _match(rf"({_SUBJECT}) (?:was|has been|is) (?:moved|rescheduled|postponed) "
                  rf"((?:from {_WHEN} )?to {_WHEN})", context)
    if move and _match(rf'(?:thank[- ]?you|thanks)(?: {_NOTE})?'
                       r'(?: (?:to|for) (?:the |our |my )?(?:organizer|host|scheduler|coordinator))?', request):
        subject = re.sub(r'^(?:My|Our|The|A|An) ', lambda m: m[0].lower(), move[1])
        return f'Thank you for moving {subject} {move[2]}. I appreciate your flexibility.'

    late = _match(rf"I(?: am|[’']m| will be|[’']ll be) (returning|sending|submitting|delivering|bringing) "
                  rf"({_ITEM}) ({_WHEN}) instead of ({_WHEN})", context)
    if late and _match(rf"apology(?: {_NOTE})?(?: to (?:the |my )?{_NAME})?"
                       r"(?: without (?:inventing|making up|giving) (?:an? )?(?:excuse|reason))?", request):
        base = {'returning': 'return', 'sending': 'send', 'submitting': 'submit',
                'delivering': 'deliver', 'bringing': 'bring'}[late[1].lower()]
        item = re.sub(r'^an? ', 'the ', late[2], flags=re.I)
        return f'I’m sorry for the change. I’ll {base} {item} {late[3]} instead of {late[4]}.'
    return None


def _steps(text):
    # Only use supplies already on hand when the user lists them.
    m = _match(r"(?:(?:I have|I[’']ve got) ([\w ,.-]{3,95})\. )?"
               r"(?:(?:give|show) me |write )?(?:two|2) (?:short |simple |easy )?steps "
               r"(?:for (?:making|brewing)|to (?:make|brew)) (?:a cup of )?(tea|black tea|green tea)", text)
    if not m:
        return None
    vessel = 'mug'
    if m[1]:
        supplies = re.split(r',\s*(?:and )?| and ', m[1].lower())
        supplies = {re.sub(r'^an? ', '', item.strip()) for item in supplies}
        vessel = 'cup' if 'cup' in supplies else 'mug'
        if supplies != {vessel, 'tea bag', 'hot water'}:
            return None
    minutes = '2 to 3' if m[2].lower() == 'green tea' else '3 to 5'
    return (f'1. Put the tea bag in the {vessel} and pour hot water over it.\n'
            f'2. Steep for {minutes} minutes, then remove the bag.')


def answer(text: str) -> str | None:
    """Return a standalone draft or instructions, or defer ambiguous input."""
    if not isinstance(text, str) or len(text) > 480 or any(ord(c) < 32 for c in text):
        return None
    text = re.sub(r'^(?:(?:can|could|would) you )?(?:please )?', '', text.strip(), flags=re.I)
    if not text:
        return None
    result = _kinder(text)
    if result:
        return result
    text = text.rstrip('!?')
    if text.endswith('.') and not re.search(r'\b[ap]\.m\.$', text, re.I):
        text = text[:-1]
    result = _steps(text) or _recipe(text)
    if result:
        return result
    m = _match(rf'{_WRITE}(.+)', text)
    if m:
        return _invitation(m[1]) or _welcome(m[1]) or _meeting(m[1])
    m = _match(rf'(.{{1,140}}?)\. {_WRITE}(.+)', text)
    return _contextual(m[1], m[2]) if m else None
