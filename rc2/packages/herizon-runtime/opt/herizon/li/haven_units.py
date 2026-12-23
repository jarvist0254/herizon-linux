"""Offline dimensional arithmetic. No eval, network access, or model calls."""
from fractions import Fraction
from decimal import Decimal,localcontext,Inexact
import operator,re

_groups={}
_alias={}
def _unit(group,name,plural,factor,*aliases):
    _groups[name]=(group,plural,Fraction(str(factor)))
    for word in (name,plural,*aliases):_alias[word]=name
for row in [
 ('second','seconds',1,'sec','secs','s'),('minute','minutes',60,'min','mins','minits'),
 ('hour','hours',3600,'hr','hrs','h','hourse','houres','housr'),('day','days',86400,'d','dy'),
 ('week','weeks',604800,'wk','wks'),('fortnight','fortnights',1209600),
 ('millisecond','milliseconds','.001','ms'),('microsecond','microseconds','.000001','us'),
 ('common year','common years',31536000,'non leap year','non-leap year','normal year','regular year'),
 ('leap year','leap years',31622400)]:_unit('time',*row)
for row in [('month','months',1),('quarter','quarters',3),('year','years',12,'yr','yrs'),('decade','decades',120),('century','centuries',1200)]:_unit('calendar',*row)
for row in [('inch','inches','0.0254','in'),('foot','feet','0.3048','ft'),('yard','yards','0.9144','yd'),('mile','miles','1609.344','mi'),
 ('meter','meters',1,'metre','metres','m'),('centimeter','centimeters','.01','cm','centimetre','centimetres'),
 ('millimeter','millimeters','.001','mm','millimetre','millimetres'),('kilometer','kilometers',1000,'kilometre','kilometres','km')]:_unit('length',*row)
for row in [('gram','grams',1,'g'),('kilogram','kilograms',1000,'kg'),('pound','pounds','453.59237','lb','lbs'),('ounce','ounces','28.349523125','oz')]:_unit('mass',*row)
_nums={w:str(i) for i,w in enumerate('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty'.split())}
_nums.update({'a':'1','an':'1','half':'0.5','single':'1'})
_units='(?:'+'|'.join(re.escape(a) for a in sorted(_alias,key=len,reverse=True))+')'
_number=r'(?:\d{1,10}(?:\.\d{1,8})?|'+ '|'.join(_nums)+')'
def show(value):
    if value.denominator==1:return f'{value.numerator:,}'
    with localcontext() as ctx:
        ctx.prec=12
        d=Decimal(value.numerator)/Decimal(value.denominator)
        return format(d,'f') if Fraction(d)==value else f'{value.numerator}/{value.denominator}'
def _label(n,u):
    return show(n)+' '+(u if n==1 else _groups[u][1])


def _follow_up(s, previous, question):
    """Resolve a change of amount or output unit against one exact prior conversion."""
    oldn, oldsrc, olddst = previous
    dest = re.fullmatch(rf"(?:(?:what about|how about|what is (?:that|it)|what's (?:that|it)|"
                        rf"how much is (?:that|it)|now|convert (?:that|it)) )?(?:in|to|into) ({_units})"
                        rf"(?: again)?|how many ({_units})(?: (?:in|is|are) (?:that|it))?", s)
    if dest:
        return oldn, oldsrc, dest[1] or dest[2]
    # A bare unit is a request for another view of the same quantity. A number
    # followed by a unit specifies a replacement source quantity.
    bare = re.fullmatch(rf"(?:(?:what about|how about|now) )?({_units})(?: again)?", s)
    if bare and (question or ' ' in s) and len(bare[1]) > 1:
        return oldn, oldsrc, bare[1]
    changed = re.fullmatch(rf"(?:(?:actually|sorry|correction|no)[,: ]+)?"
                           rf"(?:what about|how about|i meant|make (?:it|that)|try|instead use) "
                           rf"({_number})(?:\s*({_units}))?(?: instead)?", s)
    if changed:
        return changed[1], changed[2] or oldsrc, olddst


def _claim(s):
    """Compare two explicit quantities, preserving the user's intended direction."""
    quantity = rf"({_number})\s*({_units})"
    m = re.fullmatch(rf"(?:is|are) there {quantity} (?:in|per) {quantity}|"
                     rf"(?:would|do|does) {quantity} make(?: up)? {quantity}", s)
    if m:
        amount, dst, num, src = m.groups()[:4] if m[1] else m.groups()[4:]
    else:
        m = re.fullmatch(rf"(?:is|are|do|does) {quantity} (?:equal(?: to)? |have |contain )?{quantity}", s)
        if not m:
            return
        num, src, amount, dst = m.groups()
    return num, src, dst, Fraction(_nums.get(amount, amount))


def answer(text,state=None):
    if not isinstance(text,str) or len(text)>240:return
    if '\n' in text or '\r' in text:return
    s=' '.join(text.casefold().replace('’',"'").split()).strip(' ?!,').rstrip('.')
    s=re.sub(r'^(?:(?:please|hey herizon|herizon|hi herizon|can you tell me|tell me|okay|ok|so|and)[ ,]+)+','',s)
    s=re.sub(r'[, ]+(?:please|thanks|thank you)$','',s)
    s=s.replace('howmany','how many').replace('how manu','how many').replace('a single ','one ').replace('half an ','half ').replace('half a ','half ')
    s=s.replace('how many of','how many')
    short=re.search(r'[?.,! ]+(?:(?:give|return|show|reply|answer|respond)(?: with| in)? )?(?:(?:only|just) (?:the |a )?(?:number|digits|numerals)|(?:the |a )?(?:number|digits|numerals) only|(?:use |in )?(?:digits|numerals))$',s)
    if short:s=s[:short.start()]
    s=re.sub(r'\b(?:standard|ordinary) (?=(?:day|hour|week|minute|second)s?\b)','',s)
    s=re.sub(r'\bdo (?:we|you) have (?:in|per) ', 'in ',s)
    s=re.sub(r'\b(?:are |is )?(?:there )?(?:each|every) ', 'per ',s)
    s=re.sub(r'^how long is ', 'convert ',s)
    previous=state.pop('last',None) if state is not None else None
    if state is not None:
        feb=re.fullmatch(r'(?:what is the length in days of |how many days (?:are there |are )?(?:in |does )?)february(?: have)? (?:in|during) (?:a )?(leap|common|normal|non-leap) year',s)
        follow=re.fullmatch(r'(?:what (?:about|is it)|how about|in)(?: in)? (?:a )?(leap|common|normal|non-leap) year',s)
        if feb or (follow and state.get('february')):
            kind=(feb or follow)[1]
            state.clear()
            state['february']=True
            return f'February has {29 if kind=="leap" else 28} days in a {kind} year.'
        state.pop('february',None)
        scale=re.fullmatch(rf'(?:now )?(halve|double|triple) (?:that|it|the result|this)(?: duration| amount)?(?: and (?:answer|give it))?(?: in ({_units}))?',s)
        if scale and previous:
            oldn,src,oldunit=previous
            dst=_alias[scale[2]] if scale[2] else oldunit
            group,_,factor=_groups[src]
            if group!=_groups[dst][0]:return 'Those units measure different quantities.'
            n=Fraction(oldn)*{'halve':Fraction(1,2),'double':2,'triple':3}[scale[1]]
            if max(n.numerator.bit_length(),n.denominator.bit_length())>120:return 'Please start a new conversion with a smaller quantity.'
            state['last']=(str(n),src,dst)
            return _label(n*factor/_groups[dst][2],dst)+'.'

    operand=r'(?:-?\d{1,12}(?:\.\d{1,8})?|'+ '|'.join(_nums)+')'
    m=re.fullmatch(rf"(?:what is |what's |calculate |solve )?({operand})\s*(plus|minus|times|multiplied by|divided by|over|[+*/x×÷-])\s*({operand})",s)
    if m:
        left,op,right=m.groups()
        a,b=(Fraction(_nums.get(x,x)) for x in (left,right))
        fn=operator.add if op in ('plus','+') else operator.sub if op in ('minus','-') else operator.truediv if op in ('over','divided by','/','÷') else operator.mul
        if fn==operator.truediv and not b:return 'Division by zero is undefined.'
        with localcontext() as ctx:
            ctx.clear_flags()
            ctx.prec=44
            result=fn(Decimal(_nums.get(left,left)),Decimal(_nums.get(right,right)))
            sep=' ≈ ' if ctx.flags[Inexact] else ' = '
            return f'{left} {op} {right}{sep}{result:f}'
    s=re.sub(rf'^(how many|how much) ({_units}) (?:are|is) (?:there )?(?:present )?(?!there |in |per |in$)(?=({_number})\s*{_units}$)',r'\1 \2 in ',s)
    m=re.fullmatch(rf'(?:how many |how much |number of )?({_units})\s+(?:(?:are|is) (?:there )?)?(?:in|per|for|make up|make|does|to a)\s+(?:({_number})\s*)?({_units})(?: have| last| long)?',s)
    claim=_claim(s)
    if claim:
        num,src,dst,expected=claim
    elif m:dst,num,src=m.groups()
    else:
        m=re.fullmatch(rf'(?:convert |what is |what.s )?({_number})\s*({_units})\s+(?:is |equals )?(?:in|to|into|how many)\s+({_units})',s)
        if m:num,src,dst=m.groups()
        elif previous:
            replacement=_follow_up(s,previous,text.rstrip().endswith('?'))
            if not replacement:return
            num,src,dst=replacement
        else:return
    src,dst=_alias[src],_alias[dst]
    num=_nums.get(num,num or '1')
    n=Fraction(num)
    a,_,factor=_groups[src]
    b,_,target=_groups[dst]
    if src=='year' and b=='time':
        return 'A common year has '+_label(365*n*86400/target,dst)+('' if n==1 else ' for '+_label(n,src))+'. A leap year has '+_label(366*n*86400/target,dst)+'.' if n==1 else 'Years vary. Specify common years or leap years.'
    if src in ('leap year','common year') and b=='calendar':factor=Fraction(12);a='calendar'
    if a!=b:
        if {a,b}=={'calendar','time'}:return 'Calendar lengths vary. A month has 28 to 31 days. A common year has 365 days and a leap year has 366.'
        return 'Those units measure different quantities.'
    if state is not None:state['last']=(num,src,dst)
    amount=n*factor/target
    if short and not claim and amount.denominator==1:return str(amount.numerator)
    prefix=('Yes. ' if expected==amount else 'No. ') if claim else ''
    return prefix+_label(n,src)+' = '+_label(amount,dst)+'.'
