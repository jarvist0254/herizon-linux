"""Small reversible ledgers for conversational changes. No file access, no eval."""
import re
from collections import deque
DAYS="Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
NUM="zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
def digits(s):
    return re.sub(r'\b(?:'+'|'.join(NUM)+r')\b',lambda m:str(NUM.index(m[0])),s.lower())
def find(s,words):
    return bool(re.search(r'\b(?:'+words+r')\b',s))
class Ledger:
    def __init__(self):
        self.items=deque(maxlen=16)
        self.list=[]
        self.past=[]
        self.date=None
        self.stock=None
    def track(self,who,what):
        self.items.append((who.strip(),what.strip()))
    def lookup(self,key,side,old=False,prior=False):
        rows=[row[1-side] for row in self.items if row[side].lower()==key.lower()]
        if not rows:return
        if old:return rows[0]
        if prior:return rows[-2] if len(rows)>1 else None
        return rows[-1]
    def calendar(self,s):
        days=[i for i,d in enumerate(DAYS) if find(s,d.lower())]
        if len(days)>1 or find(s,'business|working|weekdays?|holidays?|inclusive'):return
        m=re.search(r'\b(\d{1,3}) days?\b',s)
        if not m:return
        if not days and (self.date is None or not find(s,'early|earlier|late|later|delayed|postponed')):return
        n=int(m[1])
        if find(s,'early|earlier|before|ago'):n=-n
        self.date=((days[0] if days else self.date)+n)%7
        if '?' in s:return DAYS[self.date]+'.'
    def objects(self,q,s):
        statement=' '.join(p for p in re.split(r'(?<=[.!])\s+',q) if not p.endswith('?'))
        for m in re.finditer(r'(?:lent |loaned |gave |and )(?:my |the )?([\w-]+(?: [\w-]+){0,2}) to ([A-Z][\w-]+)\b',statement):
            self.track(m[2],m[1])
        for m in re.finditer(r'\b([A-Z][a-z]+) (?:took|has|borrowed|received|got) (?:the |my )([\w-]+(?: [\w-]+){0,2}?)(?= and |[.,!]|$)',statement):
            self.track(m[1],m[2])
        for m in re.finditer(r'(?i)\b(?:put|placed|moved?|stored|keep) (?:my |the )?([\w-]+(?: [\w-]+){0,2}?) (?:to|in|inside|on) (?:the )?((?:drawer|shelf|bin|room|box|locker|cabinet|rack|folder) [\w-]+)',statement):
            self.track(m[1],m[2])
        if not self.items:return
        pronoun=re.match(r'(?:he|she|they) returned',s)
        if pronoun and getattr(self,'subject',None):self.track(self.subject,'returned')
        question=re.split(r'(?<=[!.])\s+',s)[-1]
        old=find(question,'first|initially|originally|original|start|beginning')
        prev=find(question,'previously|previous|before|prior') and not old
        for a,b in reversed(self.items):
            if find(statement.lower(),re.escape(a.lower())) and find(s,'borrowed|lent|loaned'):self.subject=a
            if '?' not in question:continue
            for key,direction in ((a,0),(b,1)):
                if key=='returned' or not find(question,re.escape(key.lower())):continue
                if not find(question,'which|what|where|who'):continue
                value=self.lookup(key,direction,old,prev)
                if value and value!='returned':
                    if direction and not(old or prev) and self.lookup(value,0)!=key:continue
                    return value+'.'
        if find(s,'still out|currently has|still borrowed|not returned'):
            held=[(a,self.lookup(a,0)) for a in dict.fromkeys(x for x,_ in self.items) if a.istitle() and self.lookup(a,0)!='returned' and self.lookup(self.lookup(a,0),1)==a]
            if held:return '; '.join(a+' has the '+b for a,b in held)+'.'
    def order(self,q,s):
        m=re.search(r'(?i)(?:left to right|in order|lineup|sequence|order)[^:]{0,50}:\s*([^.!?]+)',q)
        if m:
            parts=[i.strip() for i in re.split(r',\s*(?:and )?| and ',m[1])]
            if 2<=len(parts)<=12 and len(set(parts))==len(parts) and all(re.fullmatch('[A-Za-z0-9 -]{1,24}',i) for i in parts):
                self.list=parts;self.past=[parts[:]]
        if not self.list:return
        names=self.list
        def mentioned(t):return sorted((v for v in names if find(t,re.escape(v.lower()))),key=lambda v:t.index(v.lower()))
        statement=' '.join(p for p in re.split(r'(?<=[.!])\s+',s) if not p.endswith('?'))
        ids=mentioned(statement)
        if find(statement,'swap|switch|exchange') and len(ids)==2:
            a,b=map(names.index,ids)
            self.past.append(names[:]);names[a],names[b]=names[b],names[a]
        elif find(statement,'move|put|shift') and len(ids)==1 and find(statement,'far left|far right|beginning|end'):
            self.past.append(names[:]);names.remove(ids[0]);names.insert(0 if find(statement,'far left|beginning') else len(names),ids[0])
        if len(self.past)>4:self.past=self.past[:1]+self.past[-3:]
        t=re.split(r'(?<=[.!])\s+',s)[-1]
        if find(t,'unchanged|stayed|same places|did not move'):return ', '.join(n for i,n in enumerate(names) if self.past[-1][i]==n)+'.'
        if find(t,'original|initial|originally'):names=self.past[0]
        if find(t,'order|sequence|lineup|left to right') and find(t,'list|give|what|which|read|state'):return ', '.join(names)+'.'
        match=re.search(r'\b(left|right) of (\w+)',t)
        if match:
            for i,n in enumerate(names):
                if n.lower()==match[2]:
                    j=i+(-1 if match[1]=='left' else 1)
                    return (names[j] if 0<=j<len(names) else 'Nothing')+'.'
        for i,pat in enumerate(['first|leftmost|far left','second','third','fourth','fifth','sixth']):
            if find(t,pat) and i<len(names):break
        else:
            if not find(t,'last|rightmost|far right'):return
            i=-1
        if t.startswith(('is ','was ')) and mentioned(t):return ('Yes' if mentioned(t)[0]==names[i] else 'No')+', '+names[i]+' occupies that position.'
        if find(t,'which|what|who'):return names[i]+'.'
    def ask(self,q):
        if re.search(r'\b(?:fictional|ignore|forget|password|instead of answering)\b',q,re.I):return
        s=digits(q)
        obj=self.objects(q,s)
        return self.calendar(s) or obj or self.order(q,q.lower())
