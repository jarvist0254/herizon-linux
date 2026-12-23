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
        self._followup=Followup()
        self.recent=deque(maxlen=10)
        self.notes={}
        self.units={}
        self.product={}
        self.terminal={}
        self.generation=0
    def reset(self):
        self.recent.clear()
        self.notes.clear()
        self.units.clear()
        self.product.clear()
        self.terminal.clear()
        self._followup=type(self._followup)()
        self.generation+=1
    def recall(self,text):
        q=' '.join(text.casefold().split()).rstrip('.?!')
        if q in ('new chat','reset context','clear context','forget this conversation'):
            self.reset()
            return 'Working context cleared. Saved chat history is separate.'
        if private(text) or len(text)>180:return
        if self._followup is not None:
            value=self._followup.ask(text)
            if value:return value
        from li.haven_terminal import answer as terminal_answer
        terminal=terminal_answer(text,self.terminal)
        if terminal:
            self.units.clear()
            self.product.clear()
            return terminal
        if re.fullmatch(r'(?:what|which) (?:was |is )?(?:the |my |that )?(?:file ?name|file)(?: called| again| was i using| did i mention)?',q):
            return 'I don’t have a verified file name in this chat. Which file do you mean?'
        if re.fullmatch(r'did i (?:ever )?(?:say|tell you|mention|specify|give you) (?:exactly )?(?:where|which|the|a|an|what|who|when|how) .{1,110}',q):
            return 'I can’t verify that detail from the conversation I retained. Please repeat it if you want me to use it.'
        from li.haven_notes import answer as notes_answer
        note=notes_answer(text,self.notes)
        if note is not None:
            self.recent.clear()
            self.units.clear()
            self.product.clear()
            self.generation+=1
            return note
        from li.haven_product import answer as product_answer
        product=product_answer(text,self.product)
        if product:
            self.units.clear()
            return product
        from li.haven_units import answer
        unit=answer(text,self.units)
        if unit:return unit
        self.units.clear()
        from li.haven_guard import facts
        offline=facts(text)
        if offline and offline.startswith('Herizon runs offline'):return offline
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
    def remember(self,q,a):
        from li.qwen_runtime import NOT_HISTORY
        if isinstance(a,str) and a in NOT_HISTORY:return
        if q and a and not private(q) and not private(a):
            pair=[compact(q,448),compact(a,700)]
            if validate([pair]):self.recent.append(pair)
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
    return fit_dialogue(model,system,query,rows)
