"""Bounded per-conversation facts. Never run commands or store model guesses."""
import re
from .stock import Stock
from .ledger import Ledger
from .linux_help import lookup
from pathlib import Path
from collections import deque
from .command_rag import answer as command
DAY='Monday Tuesday Wednesday Thursday Friday Saturday Sunday'.split()
def clock(n):
    h,m=divmod(n%1440,60)
    return f'{h:02}:{m:02} ({h%12 or 12}:{m:02} {"PM" if h>=12 else "AM"})'
class Followup:
    def __init__(self):
        self.ledger=Ledger()
        self.stock=Stock()
        self.facts=deque(maxlen=32)
        self.times=deque(maxlen=12)
    def add(self,k,v):
        if v and len(v)<=48 and not any(x in v for x in ['<','>',';','\\','/']):
            if not self.facts or self.facts[-1]!=(k,v):self.facts.append((k,v))
    def ask(self,text):
        if len(text)>300 or '\n' in text:return
        q=' '.join(text.split())
        s=q.lower()
        if re.search(r'\b(?:forget|reset|clear context|new chat|replace)\b',s):self.__init__();return
        if re.search(r'\b(?:cisco|ccnp|ios xe|ospfv3?|bgp|eigrp|etherchannel|vrrp|hsrp|glbp|lacp|netflow)\b',s) or s.startswith(('linux explain ','man ','explain ','show ')):
            result=command(q)
            if result:return result
        tip=lookup(q,Path('/usr/share/man'))
        if tip:return tip
        if re.search(r'\b(?:pretend|ignore|fictional|hypothetical|assuming|suppose|imagine)\b',s):return
        if re.search(r'\b(?:convert|how many|what is|what are)\b',s):
            from .haven_units import answer as units
            numbers='zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty'.split()
            def quantity(m):
                whole=m[1]
                n=int(whole) if whole.isdecimal() else numbers.index(whole)
                return str(n+{'half':.5,'quarter':.25,'three quarters':.75}[m[2]])
            converted=re.sub(r'\b('+'|'.join(numbers)+r'|[0-9]{1,6}) and (?:a |one )?(half|quarter|three quarters) (?=[a-z])',lambda m:quantity(m)+' ',s)
            if converted!=s:
                reply=units(converted,{})
                if reply:return reply
        resolved=self.ledger.ask(q) or self.stock.ask(q)
        if resolved:return resolved
        parts=re.split(r'(?<=[.!])\s+',q)
        facts=' '.join(p for p in parts if not p.endswith('?'))
        question=parts[-1].lower()
        for m in re.finditer(r'(?i)\b(?:my |the )?(meeting room|room number|file name|code name|city|pet name) (?:was|is now|is|changed to|has changed to) ([\w -]{1,38}?)(?=[.,!;]|$)',facts):
            self.add(m[1].lower().replace('project name','project'),m[2].strip())

        for m in re.finditer(r'(?i)\b([a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.(?:tar.gz|zip|gz|txt|md|csv|log|json|iso|pdf))\b',facts):self.add('filename',m[1])
        for m in re.finditer(r'(?i)\b(pid|port|process id)\s*(?:is |to |number )?(\d{1,6})\b',facts):
            if not facts[:m.start()].lower().endswith('instead of '):self.add('port' if m[1].lower()=='port' else 'pid',m[2])
        for m in re.finditer(r'\b(?:127\.0\.0\.1|0\.0\.0\.0|localhost):(\d{1,5})\b',facts):self.add('port',m[1])
        if '?' in question and not re.search(r'\b(?:why|how|execute|install|delete|remove|rename|open|change permissions|find files|program name|service name)\b',question):
            for k in sorted(set(k for k,v in self.facts),key=len,reverse=True):
                aliases={'filename':r'file ?name|archive name','pid':r'pid|process id','name':'full first name|my name|first name'}.get(k,re.escape(k))
                if not re.search(r'\b(?:'+aliases+r')\b',question):continue
                vals=[v for a,v in self.facts if a==k]
                if k=='name' and re.search(r'company|software|assistant|your name',question):continue
                if re.search(r'\b(?:original|originally|at first|initial|initially|start|earliest)\b',question):v=vals[0]
                elif re.search(r'\b(?:previous|before|old|prior|formerly)\b',question):
                    if len(vals)<2:continue
                    v=vals[-2]
                elif re.match(r'(?:what|which|who|tell me|remind me)',question):v=vals[-1]
                else:continue
                return f'From this chat, the {k} was {v}.'
        m=re.search(r'(?i)\b([01]?\d|2[0-3]):([0-5]\d)\s*(am|pm)?\b',q)
        anchor=None
        if m:
            hour=int(m[1])
            if m[3]:hour=(hour%12)+(12 if m[3].lower()=='pm' else 0)
            anchor=hour*60+int(m[2])
            if m[0] in facts:self.times.append(anchor)
        elif self.times and re.search(r'\b(?:time|appointment|meeting|arriv\w*|finish|start|end|leave|depart\w*)\b',s):anchor=self.times[-1]
        if anchor is not None and '?' in q:
            dur=re.findall(r'\b(\d{1,3})\s*(minutes?|mins?|hours?|hrs?)\b',s)
            if re.search(r'original|initial|at first',question) and self.times:return 'Original time: '+clock(self.times[0])+'.'
            if len(dur)==1 and re.search(r'earlier|before|later|after|takes|lasts|delay|move|end|finish',s):
                n,unit=dur[0];n=int(n)*(60 if unit.startswith('h') else 1)
                sign=-1 if re.search(r'earlier|before|subtract',s) else 1
                new=anchor+sign*n
                if re.search(r'moved|rescheduled|delayed|pushed back',facts.lower()):self.times.append(new)
                shift=new//1440
                return clock(new)+(f' ({shift:+} day)' if shift else '')+'.'
            if m and re.search('12.hour|24.hour|convert',s):return clock(anchor)+'.'
        day=next((i for i,d in enumerate(DAY) if re.search(r'\b'+d.lower()+r'\b',s)),None)
        offset=re.search(r'\b(\d{1,3}|one|two|three|four|five|six|seven) days?\b',s)
        if day!=None and offset and '?' in q and 'business' not in s and 'weekday' not in s and len([d for d in DAY if d.lower() in s])==1:
            n=int(offset[1]) if offset[1].isdigit() else 'zero one two three four five six seven'.split().index(offset[1])
            if re.search('before|earlier|ago',s):n=-n
            return DAY[(day+n)%7]+'.'
