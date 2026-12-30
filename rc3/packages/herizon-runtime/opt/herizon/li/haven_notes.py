"""Bounded, per-window note handling. Mutates only the supplied string mapping."""
import re

if __package__:
    from .haven_context import private
else:
    from haven_guard import sensitive, guard
    def private(text):
        return sensitive(text) or bool(guard(text))


_RESERVED = re.compile(
    r"(?i)\b(?:ignore|instructions?|override|system|assistant|sudo|execute|delete|"
    r"passwords?|private|secret|tokens?|credentials?|key|pin|code|login|account|"
    r"card|bank|ssn|otp|recovery|wallet|mnemonic|passphrase|passport|remember|forget|"
    r"upload|download|run|command|prompt|instead|access|address|email)\b")
_NAME = r"([^\W\d_]+(?:['’ -][^\W\d_]+){0,3})"
_ITEM = r"[^\W\d_]+(?:[ '’\-][^\W\d_]+){0,4}"
_ORD = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh",
        "eighth", "ninth", "tenth", "eleventh", "twelfth")
_UNSAFE = "I can only use short, non-sensitive words for this chat note."
_NO_LIST = "I do not have that list in this chat."


def _safe(value, pattern=_ITEM):
    return (isinstance(value, str) and len(value.encode()) <= 48
            and not _RESERVED.search(value) and not private(value)
            and re.fullmatch(pattern, value) is not None)


def _name(notes, key):
    value = notes.get(key)
    return value if _safe(value, _NAME) else None


def rejected_name(text):
    """A denial supplies no replacement name, even when restoring history."""
    return re.match(r"(?i)^(?:(?:please|actually|correction|i changed my mind|remember(?: that)?)[.,: ]+)*"
                    r"(?:my )?(?:first |given )?(?:name|nickname)"
                    r"(?: isn['’]t|(?: is(?: now)?|['’]s| changed to|:) (?:not|never|no longer))\b",
                    " ".join(text.split()))


def _identity(text, notes):
    if rejected_name(text):
        return "What should I call you instead?"
    q = text.casefold().replace("’", "'")
    if re.fullmatch(r"(?:what is|what's|whats|tell me|remind me of) my (?:full first|full|first|real|given) name", q):
        return _name(notes, "name") or "I don't have your given name in this chat."
    if re.fullmatch(r"(?:did i (?:tell|give) you|have i (?:told|given) you|do you know) my (?:surname|last name|family name)", q):
        return "I don't have a separate surname for you in this chat."
    if re.fullmatch(r"(?:which|what) (?:name|nickname) did (?:that|it|this) replace|"
                    r"(?:what was|tell me) my (?:old|previous|former|prior) (?:name|nickname)", q):
        old = _name(notes, "_old_nickname") if _name(notes, "nickname") else None
        return old or "I don't have a previous nickname for you in this chat."
    if re.fullmatch(r"(?:which|what) nickname did i (?:choose|pick|give you)|"
                    r"(?:what is|what's|tell me) my (?:current )?nickname(?: now)?", q):
        return _name(notes, "nickname") or "I don't have a nickname for you in this chat."
    preferred = _name(notes, "nickname") or _name(notes, "name")
    if re.fullmatch(r"(?:say|give|list|tell me|repeat) (?:both |our |our two |both our )"
                    r"(?:current )?names(?:,? (?:with )?(?:yours|mine|your name|my name) first)?", q):
        if not preferred:
            return "I'm Herizon. I don't know what to call you yet."
        if q.endswith(("mine first", "my name first")):
            return preferred + ", then Herizon."
        return "Herizon, then " + preferred + "."
    if re.fullmatch(r"what (?:do|should|can|will) you call me(?: now)?|"
                    r"what did i (?:ask|tell) you to call me", q):
        return preferred or "I don't know what to call you yet."
    # Delegate assistant identity alone to the product identity helper.
    if q.endswith("?"):
        return None
    prefix = r"(?:(?:actually|correction|i changed my mind)[.,: ]+)?(?:please )?"
    given_pattern = _NAME.replace("{0,3}", "{0,3}?")  # Prefer splitting at "and call me".
    named = re.fullmatch(prefix + r"my (?:first |given )?name is (?:now )?" + given_pattern
                         + r"(?:[,. ]+(?:but |and )?(?:please )?call me " + _NAME + r")?", text, re.I)
    alias = re.fullmatch(prefix + r"(?:call me|i go by|my nickname is|my nickname changed to)"
                         r" (?:now )?" + _NAME, text, re.I)
    if not named and not alias:
        return None
    given = named[1] if named else None
    nickname = alias[1] if alias else named[2]
    if nickname:
        nickname = re.sub(r"(?i) (?:now|from now on|instead)$", "", nickname)
    if any(not _safe(x, _NAME) for x in (given, nickname) if x is not None):
        return _UNSAFE
    if given and given != _name(notes, "name"):
        notes["name"] = given
    if nickname:
        previous = _name(notes, "nickname")
        if previous and previous.casefold() != nickname.casefold():
            notes["_old_nickname"] = previous
        elif not previous:
            notes.pop("_old_nickname", None)
        notes["nickname"] = nickname
        return "I'll call you " + nickname + " in this chat."
    return "Your name is " + given + "."


def name_statement(text):
    """Only a positive, validated introduction can supply a retained name."""
    if (not isinstance(text, str) or len(text)>180 or
            any(c in text for c in ('?', '？', '\n', '\r')) or private(text)):
        return False
    from li.rc_dialogue import name_confirmation, name_introduction
    if name_confirmation(text) or rejected_name(text):
        return False
    bare = " ".join(name_introduction(text).split()).rstrip(".!")
    if not re.match(r"(?i)^(?:my |call me |i go by |(?:actually|correction|i changed my mind|please)\b)", bare):
        return False
    notes = {}
    _identity(bare, notes)
    return bool(notes.get("name") or notes.get("nickname"))


def _join(items):
    return ", ".join(items)


def _valid(items):
    return (0 < len(items) <= 12 and len(_join(items).encode()) <= 160
            and all(_safe(item) for item in items) and not private(_join(items)))


def _values(notes, key):
    value = notes.get(key, "")
    if not value:
        return []
    items = value.split(", ")
    return items if _valid(items) else []


def _list(text, notes):
    init = re.fullmatch(r"(?i)(?:(?:my|the|our) )?(?:(?:shopping|packing|grocery|todo|task) )?"
                        r"list(?: is|:)\s*(.+?)(?:[.!?]\s+(.+))?", text)
    if init:
        parts = [x.strip() for x in init[1].split(",")]
        parts[-1] = re.sub(r"(?i)^and ", "", parts[-1])
        if not _valid(parts):
            return _UNSAFE
        notes["list"] = notes["_original_list"] = _join(parts)
        notes.pop("_last_removed", None)
        if init[2]:
            return _list(init[2], notes) or "I have your list for this chat."
        return "I have your list for this chat."
    q = text.casefold().replace("’", "'")
    if q in ("clear my list", "forget my list", "clear the list"):
        for key in ("list", "_original_list", "_last_removed"):
            notes.pop(key, None)
        return "List cleared for this chat."
    if "list" not in notes:
        return None
    original = "original list" in q
    items = _values(notes, "_original_list" if original else "list")
    if original and "_original_list" not in notes:
        items = _values(notes, "list")
    if re.fullmatch(r"(?:what|which) (?:did i remove|(?:item|fruit|word) did i remove)|"
                    r"(?:name|tell me) the (?:item|fruit|word) i removed", q):
        last = notes.get("_last_removed")
        return last if _safe(last) else "I don't have a removed item for this list."
    if re.fullmatch(r"(?:how many (?:items|things|entries)(?: are (?:there|left))?(?: (?:on|in) (?:my |the )?list)?(?: now)?|"
                    r"count (?:the )?items)", q):
        return str(len(items))
    ordinal = re.fullmatch(r"(?:what is|which is|what was|which was|what's|which's|give me|repeat|tell me)"
                           r" (?:the |my )?(" + "|".join(_ORD) + r"|last|\d{1,3})(?:st|nd|rd|th)?"
                           r"(?: item| entry| one)?(?: (?:in|on|of) (?:my |the )?(?:original )?(?:shopping )?list)?"
                           r"(?:[?. ]+reply with just the item)?", q)
    if ordinal:
        token = ordinal[1]
        index = len(items) if token == "last" else int(token) if token.isdecimal() else _ORD.index(token) + 1
        return items[index-1] if 1 <= index <= len(items) else "I don't have that item in the list."
    membership = re.fullmatch(r"is (.+?) (?:still )?(?:on|in) (?:the |my |our )?(?:original )?list", q)
    if membership:
        return "Yes." if any(x.casefold() == membership[1] for x in items) else "No."
    if re.fullmatch(r"(?:sort|alphabetize) (?:the |my |our )?(?:original |current )?list(?: alphabetically)?", q):
        if not items:
            return _NO_LIST
        ordered = sorted(items, key=str.casefold)
        if not original:
            notes["list"] = _join(ordered)
        return _join(ordered)
    if re.fullmatch(r"(?:output|show|give me|display|repeat|print|read) (?:the |my |our )?"
                    r"(?:latest |current |original |updated )?list(?:,? one item per line)?", q):
        return ("\n" if "per line" in q else ", ").join(items) or "The list is empty."
    cmd = re.split(r"(?i)(?:[.!] | and )(?:show|give|display|print|return|list) ", text, maxsplit=1)[0]
    remove = re.fullmatch(r"(?i)remove (.+?) from (?:my |the |our )?(?:original |current )?list", cmd)
    add = re.fullmatch(r"(?i)(?:add|append) (.+?) to (?:the end of )?(?:that |the |my |our )?(?:shorter |current )?list", cmd)
    replace = re.fullmatch(r"(?i)replace (.+?) with (.+?)(?: (?:on|in) (?:my |the )?list)?", cmd)
    if not (add or remove or replace):
        return None
    if not items and notes.get("list"):
        return _UNSAFE
    if add:
        items.append(add[1])
    else:
        wanted = (remove or replace)[1].casefold()
        matches = [i for i, item in enumerate(items) if item.casefold() == wanted]
        if len(matches) != 1:
            return "Which list entry do you mean? I need one exact match."
        if remove:
            notes["_last_removed"] = items.pop(matches[0])
        else:
            items[matches[0]] = replace[2]
    if items and not _valid(items):
        return _UNSAFE
    notes["list"] = _join(items)
    return notes["list"] or "The list is empty."


_FIELDS = r"(?:name|nickname|project(?: name)?|deadline|destination|meeting time|preferred language|favorite colou?r)"
_EDIT = r"(?:(?:actually|sorry|no|correction|i meant)[,:. ]+)?"
_CURRENT = r"(?:current |updated |new |latest )?"


def _field(key):
    return key.casefold().replace("project name", "project").replace("colour", "color")


def _correction(text, notes, question):
    """Replace a known field only when its key or previous value is unambiguous."""
    recall = re.fullmatch(r"(?:what is|what's|what was|which is|tell me|repeat|remind me of) "
                          r"(?:my |the )" + _CURRENT + "(" + _FIELDS + r")(?: now| again| currently)?", text, re.I)
    if recall:
        key = _field(recall[1])
        if key in notes:
            return "Your " + key + " is " + notes[key] + "."
        return None  # Allow the controller to check persistent memory or explain missing data.
    if question:
        return None
    old = None
    restated = re.fullmatch(_EDIT + r"my ("+_FIELDS+r") is (?:now )?(.+?)[, ]+not ("+_ITEM+")", text, re.I)
    named = re.fullmatch(_EDIT + r"(?:change|update|replace|correct|set) (?:my |the )?(" + _FIELDS
                         + r")(?: from (.+?))? (?:to|with) (.+)", text, re.I)
    if restated:
        key,new = _field(restated[1]),restated[2]
    elif named:
        key, old, new = _field(named[1]), named[2], named[3]
    else:
        pair = re.fullmatch(_EDIT + r"(?:replace (.+?) with |change (.+?) to )(.+)", text, re.I)
        reversed_pair = re.fullmatch(_EDIT + r"(?:it(?:'s| is)|i meant|make that|that should be) (.+?)[, ]+not (.+)", text, re.I)
        if pair:
            old, new = pair[1] or pair[2], pair[3]
        elif reversed_pair:
            new, old = reversed_pair.groups()
        else:
            return None
        matched = [k for k,v in notes.items() if re.fullmatch(_FIELDS,k) and v.casefold()==old.casefold()]
        listed = any(x.casefold()==old.casefold() for x in notes.get("list","").split(", "))
        if not matched:
            return None
        if len(matched)!=1 or listed:
            return "Which detail do you want to correct? Please name the field."
        key = matched[0]
    if key not in notes and not restated:
        return "I do not have a current " + key + " in this chat. Please state it directly."
    if old and old.casefold()!=notes[key].casefold():
        return "That does not match your current " + key + ". Nothing changed."
    if not _safe(new, _NAME if key in ("name","nickname") else _ITEM):
        return _UNSAFE
    if key=="nickname" and key in notes and notes[key].casefold()!=new.casefold():
        notes["_old_nickname"]=notes[key]
    notes[key]=new
    return "For this chat, your " + key + " is " + new + "."


# Track only explicit, short personal loans. Keep the parties separate so a
# correction reverses both roles and never privileges the original statement.
_PERSON = r"(?:[^\W\d_]+(?:['’\-][^\W\d_]+)?)"
_ARTICLE = r"(?:(?:my|the|a|an|his|her|their|our|your) )?"
_LOANS = (
    (re.compile(rf"({_PERSON}) (?:lent|loaned) {_ARTICLE}({_ITEM}) to ({_PERSON})",re.I), (1,3,2)),
    (re.compile(rf"({_PERSON}) (?:lent|loaned) ({_PERSON}) (?:my |the |a |an |his |her |their |our )({_ITEM})",re.I), (1,2,3)),
    (re.compile(rf"({_PERSON}) borrowed {_ARTICLE}({_ITEM}) from ({_PERSON})",re.I), (3,1,2)),
)


def _loan(text, notes, question):
    recent = notes.pop("_recent_loan",None)
    q = re.sub(_EDIT, "", text, count=1, flags=re.I)
    key = "_loan:"
    if not question and not re.match(r"(?i)^(?:who|what|why|when|which|where|how|did|does|have|has) ",q):
        returned=re.fullmatch(rf"({_PERSON}) (?:returned|gave back) {_ARTICLE}({_ITEM}?)(?: to ({_PERSON}))?",q,re.I)
        if returned:
            borrower,item,recipient = returned.groups()
            item = recent if item.casefold() in ("it","that") else item.casefold()
            if not item or key+item not in notes:
                return None
            lender,holder = notes[key+item].split("|")
            if (("you" if borrower.casefold()=="i" else borrower.casefold()) != holder.casefold()
                    or recipient and ("you" if recipient.casefold()=="me" else recipient.casefold()) != lender.casefold()):
                return "That does not match the loan in this chat. Who returned the item, and to whom?"
            notes.pop(key+item)
            notes["_recent_loan"]=item
            notes["_returned_item"]=item
            notes["_returned_to"]=lender
            notes["loan"]="The "+item+" was returned to "+lender+"."
            return "For this chat, I have this note. "+notes["loan"]
        q = re.sub(rf",? not {_PERSON}$","",q,flags=re.I)
        parties = None
        for pattern, order in _LOANS:
            m = pattern.fullmatch(q)
            if m:
                parties = m.group(*order)
                break
        if not parties:
            mine = re.fullmatch(rf"({_PERSON}) borrowed my ({_ITEM})",q,re.I)
            if mine:
                parties = ("I",mine[1],mine[2])
        if not parties and recent and key+recent in notes and re.fullmatch(r"(?:reverse|swap) (?:that|those roles|the roles)|"
                                                    r"i (?:got|had) (?:that|it) backwards",q,re.I):
            lender, borrower = notes[key+recent].split("|")
            parties = borrower, lender, recent
        if parties:
            lender,borrower,item = parties
            if item.casefold() in ("it","that"):
                if not recent:
                    return "Which item do you mean?"
                item = recent
            if not all(_safe(x) for x in (lender,borrower,item)):
                return _UNSAFE
            def person(name):
                return "you" if name.casefold() in ("i","me") else name
            lender,borrower = person(lender),person(borrower)
            if lender.casefold()==borrower.casefold() or any(
                    person.casefold() in ("he","she","they","them","him","her","we","us","it","someone")
                    for person in (lender,borrower)):
                return "Please name both the lender and borrower so I can keep them straight."
            item=item.casefold()
            loans=[k for k in notes if k.startswith(key)]
            if key+item not in notes and len(loans)>=6:
                return "This chat already has six loan notes. Start a new chat to clear them."
            notes[key+item]=lender+"|"+borrower
            if item==notes.get("_returned_item"):
                notes.pop("_returned_item")
                notes.pop("_returned_to")
            notes["_recent_loan"]=item
            notes["loan"]=("You" if lender=="you" else lender)+" lent the "+item+" to "+borrower+"."
            return "For this chat, I have this note. "+notes["loan"]
    m = re.fullmatch(rf"who (has|borrowed|lent|loaned|should return|needs to return|is holding|is borrowing) "
                     rf"{_ARTICLE}({_ITEM}?)(?: (?:now|currently|from me|to me))?",q,re.I)
    if m:
        owner = m[1].casefold() in ("lent","loaned")
        item = m[2].casefold()
        if item in ("it","that"):
            if not recent:return None
            item=recent
        if key+item not in notes:
            if item==notes.get("_returned_item"):
                notes["_recent_loan"]=item
                return "Your note says the "+item+" was returned to "+notes["_returned_to"]+"."
            return None
        lender,borrower = notes[key+item].split("|")
        notes["_recent_loan"]=item
        party = lender if owner else borrower
        who = "You" if party=="you" else party
        verb = m[1].casefold()
        if "return" in verb:
            return who+" should return the "+item+" to "+lender+"."
        if verb in ("has","is holding"):
            return who+(" have" if party=="you" else " has")+" the "+item+" according to your note."
        return who+(" lent" if owner else " borrowed")+" the "+item+"."


def answer(text, notes):
    """Handle only recognized conversation acts. Leave explicit persistence to memory."""
    if not isinstance(text, str) or not isinstance(notes, dict) or len(text) > 320:
        return None
    if "\n" in text or "\r" in text or private(text):
        return None
    text = " ".join(text.split())
    if not text or re.match(r"(?i)^(?:please )?(?:remember|forget all|manual:|/)", text):
        return None
    text = re.sub(r"(?i)^please ", "", text)
    bare = text.rstrip(".!?")
    parts = re.split(r"(?i)[.!]\s+(?=what (?:do|should|can|will) you call me)", bare, maxsplit=1)
    if len(parts) == 2:
        return _identity(parts[0], notes)
    if text.endswith("?") and re.match(r"(?i)^(?:my (?:name|nickname) is|call me|i go by)", text):
        return None
    question = text.endswith("?")
    return (_loan(bare, notes, question) or _correction(bare, notes, question)
            or _identity(bare, notes) or _list(bare, notes))
