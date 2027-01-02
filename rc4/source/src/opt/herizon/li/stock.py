"""Conservative single-stock arithmetic. No implicit unit changes."""
import re
from collections import deque
from .ledger import digits
def unit(w):
    word=w.rstrip('s')
    if word.endswith('ie'):word=word[:-2]+'y'
    return {'seedling':'seed','sprout':'seed','people':'person','attendee':'person','participant':'person','guest':'person'}.get(word,word)
def value(n,explain,s):
    if re.search(r'only (?:the )?(?:number|digits)|(?:number|digits) only|just (?:the )?(?:final )?(?:number|answer)',s):return str(n)
    return f'{explain} = {n}.'
class Stock:
    def __init__(self):
        self.events=deque(maxlen=12)
        self.capacity=None
    def put(self,k,v,op):
        if 0<=v<=10**9:self.events.append((k,v,op))
    def ask(self,q):
        s=digits(q)
        if re.search(r'\d[.,]\d|\b(?:not sure|maybe|estimate|approximately|about|negative|dozen|twice|double|half|percent|each day)\b',s):return
        if any(len(x)>6 for x in re.findall('[0-9]+',s)):return
        w=r'([a-z]{2,22})'
        # Direct container multiplication in either order.
        full=re.search(r'\b(\d+) '+w+r' (?:with |of |containing |holding |hold |have |carry )(\d+) '+w+r'(?: each| apiece| per [a-z]+)',s)
        rev=re.search(r'\b'+w+r' (?:that |which )?(?:hold|contain|have|carry) (\d+) '+w+r' each[.?!, ].*?\b(\d+) '+w,s)
        if full or (rev and unit(rev[1])==unit(rev[5])):
            if full:count,cap,k=int(full[1]),int(full[3]),unit(full[4])
            else:count,cap,k=int(rev[4]),int(rev[2]),unit(rev[3])
            if count*cap>10**9:return
            self.events.clear();self.capacity=None
            self.put(k,count*cap,'total')
            if '?' in s and re.search(r'how many|total|altogether',s):return value(count*cap,f'{count} × {cap}',s)
            return
        simple=re.search(r'\b(?:i have|we have|there are|i start with|i started with|we start with|i bought|we bought|i counted) (\d+) '+w+r'\b',s)
        if simple and not re.search(r'\b(?:each|per|more|left|if|suppose)\b',s):
            self.put(unit(simple[2]),int(simple[1]),'total')
            self.capacity=None
        if not self.events:return
        k,n,_=self.events[-1]
        if 'how many' in s and re.search(r'\b(?:originally|at first|initially|at the start)\b',s) and any(unit(a)==k for a in s.split()):
            return str(next(v for u,v,_ in self.events if u==k))+'.'
        mention=any(unit(a)==k for a in re.findall(r'[a-z]+',s))
        cap=re.search(r'(?:hold|fits?|contains?|capacity of) (\d+)(?: '+w+r')? (?:per|in each|each)\b',s)
        explicit=re.search(r'\b(\d+) '+w+r' (?:total|in all)\b',s)
        if explicit and unit(explicit[2])==k and 'correction' in s:
            n=int(explicit[1]);self.put(k,n,'corrected')
        if not cap and explicit and 'each ' in s:cap=re.search(r'each \w+ (?:actually )?(?:fits?|holds?) (\d+)',s)
        if cap and int(cap[1]) and mention and re.search('how many|fewest|minimum',s):
            self.capacity=int(cap[1]);d=self.capacity
            if re.search(r'fewest|minimum|needed|how many (?:whole )?(?:rows|boxes|groups|trays|bags|containers|buses|packages)',s):
                return value((n+d-1)//d,f'{n} ÷ {d}, rounded up',s)
        if self.capacity:
            d=self.capacity
            if 'partially filled' in s and '?' in s:return ('Yes' if n%d else 'No')+f'. The remainder is {n%d}.'
            if re.search(r'\blast (?:row|box|group|tray|bag|container|bus|package)',s) and 'how many' in s and n:
                if not all(int(a) in [n//d,d] for a in re.findall('[0-9]+',s)):return
                return str(n%d or d)+'.'
        if mention and re.search(r'(?:number|digits) only|just the (?:final )?number',s) and not re.search(r'\d',s):return str(n)
        if not mention and not re.search(r'\b(?:of them|of those|more of the same)\b',s):return
        earlier=re.search(r'(?:first|previous|second|earlier|last) (?:message|turn|question)',s)
        if earlier and 'how many' in s:
            losses=[v for u,v,o in self.events if u==k and o=='lost']
            if len(losses)==1 and re.search('lost|failed|broke|damaged',s):return str(losses[0])+'.'
        if not '?' in s or s.startswith(('if ','what if','suppose ')):return
        numbers=re.findall(r'\b\d+\b',s)
        if len(numbers)!=1 or simple:return
        a=int(numbers[0])
        loss=re.search(r'\b(?:lost|failed|broke|removed|sold|spent|gave away|gave out|used|damaged|discarded|cancelled|canceled|spoiled)\b',s)
        gain=re.search(r'\b(?:found|received|gained|added|bought|got|delivered|bonus|additional)\b',s)
        if bool(loss)==bool(gain):return
        if not re.search(r'how many|remaining|altogether|total|left',s):return
        if re.search(r'how many \w+ (?:failed|broke|were lost)',s):return
        result=n-a if loss else n+a
        if not 0<=result<=10**9:return
        if loss:self.put(k,a,'lost')
        self.put(k,result,'remaining')
        return value(result,f'{n} {"-" if loss else "+"} {a}',s)
