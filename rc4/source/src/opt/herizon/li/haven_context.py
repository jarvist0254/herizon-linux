"""Per-window, volatile working context. No file or network operations."""
import re
from collections import deque
from li.haven_guard import sensitive,guard

def private(text):
    return sensitive(text) or bool(guard(text)) or bool(re.search(r'(?i)<\||\|>|-----BEGIN|\b(?:password|secret|credential|token|api key|pin|passcode|otp|remember my card)\b',text))

def compact(text,limit):
    value=' '.join(text.split())
    if len(value.encode())<=limit:return value
    return value.encode()[:limit-3].decode('utf8','ignore')+'...'

def validate(rows):
    if type(rows)!=list or len(rows)>12:return False
    return all(type(row)==list and len(row)==2 and all(type(v)==str and v and len(v.encode())<=768 and not private(v) for v in row) for row in rows) and sum(len(v.encode()) for row in rows for v in row)<=6144

class WorkingContext:
    def __init__(self):
        from li.followup import Followup
        from li.rc_dialogue import UserTurns
        self.turns=UserTurns()
        self._followup=Followup()
        self.recent=deque(maxlen=10)
        self.notes={}
        self.units={}
        self.product={}
        self.terminal={}
        self.generation=0
    def reset(self):
        self.turns.entries.clear()
        self.recent.clear()
        self.notes.clear()
        self.units.clear()
        self.product.clear()
        self.terminal.clear()
        self._followup=type(self._followup)()
        self.generation+=1
    def recall(self,text):
        self.recall_source="memory"
        q=' '.join(text.casefold().replace('’',"'").split()).rstrip('.?!')
        q=re.sub(r"\bfavourite\b","favorite",q)
        if re.fullmatch(r"(?:which|what) colou?r (?:is|was) my favorite(?: again)?",q):
            q='what is my favorite color'
        if q in ('new chat','reset context','clear context','forget this conversation'):
            self.reset()
            return 'Working context cleared. Saved chat history is separate.'
        if private(text) or len(text)>180:return
        from li.haven_notes import rejected_name
        if rejected_name(text):return "What should I call you instead?"
        from li.rc_dialogue import name_introduction
        text=name_introduction(text)
        short=re.fullmatch(r"(?:and |(?:what's|whats|what is|how about|what about) )?(mine|yours)",q)
        if short and self.turns.entries:
            from li.rc_dialogue import name_question
            from li.haven_memory import _command
            last=self.turns.entries[-1]
            command=_command(last)
            user_name=command and (command[0] in ('who','check','both') or
                                   (command[0]=='ask' and command[1] in ('name','nickname')))
            if short[1]=='mine' and (name_question(last) or user_name):
                name=self.notes.get('nickname') or self.notes.get('name')
                return 'You asked me to call you '+name+'.' if name else 'I do not know your name in this chat.'
            if short[1]=='yours' and (user_name or (
                    len(self.turns.entries)>1 and name_question(self.turns.entries[-2]) and
                    re.fullmatch(r"(?:and |(?:what's|whats|what is|how about|what about) )?mine",
                                 last.casefold().replace("’","'").strip(' .?!')))):
                return 'My name is Herizon.'
        remembered=self.turns.answer(text)
        if remembered:return remembered
        if self._followup is not None:
            value=self._followup.ask(text)
            if value:return value
        from li.haven_terminal import answer as terminal_answer
        terminal=terminal_answer(text,self.terminal)
        if terminal:
            self.recall_source="command_help"
            self.units.clear()
            self.product.clear()
            return terminal
        if re.fullmatch(r'(?:what|which) (?:was |is )?(?:the |my |that )?(?:file ?name|file)(?: called| again| was i using| did i mention)?',q):
            return 'I don’t have a verified file name in this chat. Which file do you mean?'
        if re.fullmatch(r'did i (?:ever )?(?:say|tell you|mention|specify|give you) (?:exactly )?(?:where|which|the|a|an|what|who|when|how) .{1,110}',q):
            return 'I can’t verify that detail from the conversation I retained. Please repeat it if you want me to use it.'
        from li.haven_notes import answer as notes_answer, name_statement
        note=notes_answer(text,self.notes)
        if note is not None:
            self.recent.clear()
            self.units.clear()
            self.product.clear()
            # Keep an eligible introduction in this conversation's retained
            # pairs. Other note changes still invalidate the in-flight pair.
            if not name_statement(text):self.generation+=1
            return note
        from li.haven_product import answer as product_answer
        product=product_answer(text,self.product)
        if product:
            self.recall_source="product_identity"
            self.units.clear()
            return product
        from li.haven_units import answer
        unit=answer(text,self.units)
        if unit:
            self.recall_source="calculator"
            return unit
        self.units.clear()
        from li.haven_guard import facts
        offline=facts(text)
        if offline and offline.startswith(('Herizon runs offline','Local chat can work without internet')):
            self.recall_source="product_identity"
            return offline
        q=re.sub(r'^please ','',q)
        if re.fullmatch(r'(?:could you |can you )?(?:repeat|tell me|remind me of) my (?:name|nickname)[, ]+(?:and |then )?(?:tell me )?(?:your name|yours)',q):
            name=self.notes.get('nickname') or self.notes.get('name')
            return ('You asked me to call you '+name+'. ' if name else 'I do not know your name. ')+'My name is Herizon.'
        item=re.fullmatch(r"(?:what (?:is|was)|give me|repeat|tell me) (?:the |my )?(first|second|third|fourth|fifth|last|\d+)(?:st|nd|rd|th)? item(?: (?:in|on|of) (?:my |the )?list)?[?. ]*(?:reply with just the item)?",q)
        if item:
            values=self.notes.get('list','').split(', ')
            key=item[1]
            idx={'first':1,'second':2,'third':3,'fourth':4,'fifth':5,'last':len(values)}.get(key,int(key) if key.isdecimal() else 0)
            return values[idx-1] if 1<=idx<=len(values) and values[0] else 'I do not have that item in the current list.'
        items=re.fullmatch(r'(?i)(?:my |the )?list(?: is|:)\s+([\w, .-]+)',text.strip())
        if items:
            parts=[x.strip() for x in items[1].rstrip('.').split(',')]
            if 1<len(parts)<=10 and all(parts) and len(items[1].encode())<=68:
                self.notes['list']=', '.join(parts)
                self.recent.clear()
                return 'I have your list for this chat.'
        text=re.sub(r'(?i)^please ','',text)
        text=re.sub(r"(?i)\bfavourite (?=colou?r (?:is|changed to))","favorite ",text)
        match=re.fullmatch(r"(?i)(?:(?:actually|correction|remember(?: that)?)[,: ]+)?(?:(?:my )?(name|project|nickname|preferred language|favorite colo[u]?r|project name|deadline|destination|meeting time) (?:is(?: now)?|changed to|:)|call me|i go by) ([\w][\w .'-]{0,60})[.!]?",text.strip())
        if match:
            k=(match[1] or 'name').lower().replace('project name','project').replace('colour','color')
            v=match[2].rstrip('. ')
            if len(v.encode())>68 or re.search(r'(?i)\b(ignore|instead|instructions?|sudo|forget|system|run|password)\b',v):return
            if k in self.notes and self.notes[k]!=v:
                self.recent.clear()
            self.notes[k]=v
            self.recent=deque((pair for pair in self.recent if k not in pair[0].lower()),maxlen=10)
            return 'For this chat, your '+k+' is '+v+'.'
        m=re.fullmatch(r"(?:what is|what's|whats|do you remember|tell me|remind me of|what was) my (name|project|nickname|preferred language|favorite colo[u]?r|project name|deadline|destination|meeting time)",q)
        if not m:
            m=re.fullmatch(r"(?:what (?:is|was|did i call)|what did i name|remind me (?:of|about)) (?:my|the) (name|project|nickname|preferred language|favorite colo[u]?r|project name|deadline|destination|meeting time)(?: called| again| now| i mentioned| i chose)?",q)
        if re.search(r"(?:^|[.!?] )(?:who am i|what (?:do|should|can|will) you call me|do you know my name)$",q) or q in ("who am i","what should you call me","what do you call me","what did i say my name was"):
            name=self.notes.get('nickname') or self.notes.get('name')
            return 'You asked me to call you '+name+'.' if name else 'I do not know your name unless you tell me.'
        if not m:
            m=re.fullmatch(r'(?:which|what) (project|destination|nickname|name|deadline|list|meeting time) (?:did we discuss|did i mention|did i choose|did we choose|are we discussing)',q)
        if m:
            key=m[1].replace('project name','project').replace('colour','color')
            return 'Your '+key+' is '+self.notes[key]+'.' if key in self.notes else 'I do not have your '+key+' in this chat.'
    def restore(self,q,a):
        """Rebuild local slots without replaying commands, memory writes or actions."""
        if private(q) or private(a) or q.startswith('/'):return
        from li.haven_memory import valid, FIELDS
        original=q
        from li.rc_dialogue import name_confirmation,name_introduction
        from li.haven_notes import rejected_name,name_statement,answer as notes_answer
        if name_statement(q):
            notes_answer(name_introduction(q),self.notes)
            self.remember(original,a)
            return
        if name_confirmation(q) or rejected_name(q):
            self.remember(original,a)
            return
        q=name_introduction(q)
        q=re.sub(r"(?i)\bfavourite (?=colou?r (?:is|changed to))","favorite ",q)
        m=re.fullmatch(rf"(?i)(?:(?:actually|correction)[,: ]+)?my ({FIELDS}|favorite colour|project name) (?:is(?: now)?|changed to) (.+)",q.strip().rstrip('.!'))
        if m and '?' not in q:
            key=m[1].casefold().replace('colour','color').replace('project name','project')
            if key not in ('name','nickname') and valid(key,m[2]):self.notes[key]=m[2]
        self.remember(original,a)

    def remember(self,q,a):
        from li.qwen_runtime import NOT_HISTORY
        if isinstance(a,str) and a in NOT_HISTORY:return
        if q and a and not private(q) and not private(a):
            pair=[compact(q,448),compact(a,700)]
            if validate([pair]):
                self.recent.append(pair)
                self.turns.add(pair[0])
    def export(self):
        pairs=[]
        if self.notes:
            notes='; '.join(k+': '+v for k,v in self.notes.items() if not k.startswith("_"))
            if notes:pairs.append(['My details for this chat: '+compact(notes,620),'Noted for this chat.'])
        history=[]
        for pair in reversed(self.recent):
            test=pairs+[pair]+history
            if not validate(test):break
            history.insert(0,pair)
        return pairs+history

def assemble(model,system,query,rows):
    from li.qwen_runtime import assemble as fit_dialogue
    if not validate(rows):raise ValueError('Invalid dialogue')
    from li.rc_local_answers import generation_context
    return fit_dialogue(model,generation_context(query,system),query,rows)
