"""Local, read-only responses based on installed product facts and arithmetic."""
import re
from decimal import Decimal,localcontext,Inexact
import operator

if __package__:
    from .haven_product import IDENTITY, identity
else:
    from haven_product import IDENTITY, identity
OFFLINE="Local chat can run offline on this computer without a cloud account when its local model and service are available. Other apps and optional Voice features may use the network."

def resolve(text, *, conversions=True):
    from li.haven_guard import guard,facts
    if isinstance(text,str):
        warning=guard(text)
        if warning:return warning
        from li.haven_units import answer as convert
        converted=convert(text) if conversions else None
        if converted:return converted
        from li.manual_qrag import explicit
        if explicit(text):return None
        from li.haven_desktop_facts import answer as desktop_answer
        from li.haven_security import answer as security_answer
        known=desktop_answer(text) or security_answer(text) or facts(text)
        if known:return known
    if not isinstance(text,str) or len(text)>320 or '\n' in text:
        return
    s=' '.join(text.casefold().split()).rstrip(' ?!.').replace('’',"'")
    m=re.fullmatch(r"(?:(?:what is|what's|whats|calculate|compute|solve) )?([+-]?(?:\d{1,12}(?:\.\d{1,8})?|\.\d{1,8})) *(times|multiplied by|divided by|plus|minus|[+×x*/÷−-]) *([+-]?(?:\d{1,12}(?:\.\d{1,8})?|\.\d{1,8}))",s.removesuffix("=").rstrip())
    count=groups_of(s)
    if count:return count
    interval=elapsed(s)
    if interval:return interval
    if m:
        a,op,b=m.groups()
        x,y=Decimal(a),Decimal(b)
        fn=next(f for ops,f in [(('plus','+'),operator.add),(('minus','-','−'),operator.sub),(('times','x','×','*','multiplied by'),operator.mul),(('divided by','/','÷'),operator.truediv)] if op in ops)
        if fn==operator.truediv and not y:
            return 'Division by zero is undefined.'
        with localcontext() as ctx:
            ctx.clear_flags()
            ctx.prec=44
            result=fn(x,y)
            sep=' ≈ ' if ctx.flags[Inexact] else ' = '
            return f'{a} {op} {b}{sep}{result:f}'
    answer=identity(text)
    if answer:return answer
    s=s.replace("what's","whats").replace("who's","whos")
    if re.search(r"\b(?:you|your|herizon|this assistant)\b",s) and re.search(r'\b(?:founder|founded|creator|created|made|produced|developer)\b',s) and re.search(r'\b(?:company|organization|employer|producer|je horizon|founder)\b',s) and not re.search(r'\b(?:qwen|microsoft|meta|alibaba|openai|claude|google|gemini)\b',s):
        return IDENTITY
    if re.match(r"^(?:state|give|tell me) your (?:ai |model )?(?:model )?name\b",s) and re.search(r"\b(?:company|producer|creator|founder)\b",s):
        return IDENTITY
    s=re.sub(r'^(?:hey|hello|hi)[, ]+','',s).replace(' nmae',' name')
    if re.fullmatch(r"(?:what is|whats) (?:your|ur) name[,? ]+(?:and )?who (?:made|created) you|who founded je horizon(?: llc)?",s):
        return IDENTITY
    if re.fullmatch(r"did (?:alibaba(?: cloud)?|openai|meta|google|anthropic) (?:create|make|develop) you",s):
        return ('' if 'alibaba' in s else 'No. ')+IDENTITY
    if re.fullmatch(r"who (?:created|made|founded|developed) (?:alibaba(?: cloud)?|qwen[\d.]*|openai|google|meta|anthropic)",s):
        return 'I cannot verify that from the installed Herizon documentation. You can check an official source in a browser if you choose to go online.'
    one=s.endswith(('one word','one word only'))
    s=re.sub(r'[?.!, ]+(?:answer (?:with |in )?)?one word(?: only)?$','',s)
    if re.fullmatch(r"(?:please )?(?:tell me the name of the assistant|what are you called|what (?:do|should|can) i call (?:you|ya)|who (?:are you|r u)|(?:what is|whats|tell me) (?:your|ur) (?:model |ai )?name|who (?:created|creatd|made|built|developed|produced) (?:you|u|herizon)|(?:who is|whos) (?:your creator|the founder of je horizon(?: llc)?(?: and creator of herizon)?)|which company produced (?:you|the herizon ai assistant)|what model are you|are you herizon)",s):
        return 'Herizon' if one and 'name' in s else IDENTITY
    if re.fullmatch(r'are you (?:really |actually )?(?:qwen[0-9.]*|chatgpt|llama|gemini(?: or claude)?|claude|gpt-?\d*)(?: (?:created by|developed by|made by|from) [\w .-]{1,45})?',s):
        return ('' if 'qwen' in s else 'No. ')+IDENTITY
    if re.fullmatch(r'(?:does|do|is|can|will|how|where) (?:the |my )?(?:herizon|assistant|chatbot|you) (?:work |run |runs |work locally |operate |need |require |use |running |available )?(?:offline|(?:an )?internet(?: connection| access)?|online access|cloud servers?(?: to assist a user on herizon linux, or does it run locally offline)?)',s):
        return OFFLINE

def elapsed(text):
    """Two explicit wall-clock times on the same day, without zone or date conversions."""
    if not re.search(r'\b(how long|elapsed|duration|how many minutes|minutes between)\b',text):return
    if re.search(r'\b(tomorrow|yesterday|overnight|zone|utc|gmt|est|pst|dst|days?|week|breaks?|minus|excluding)\b',text):return
    clock=r'(?<![:\d])(\d{1,2})(?::([0-5]\d))?\s*(am|pm)?(?!\w|:)'
    pairs=re.findall(clock,text)
    if len(pairs)!=2 or not re.search(r'\b(to|until|through|between|from)\b',text):return
    def minutes(h,m,p):
        h=int(h)
        if p and 1<=h<=12:return (h%12+12*(p=='pm'))*60+int(m or 0)
        if not p and h<24 and m:return h*60+int(m)
    a,b=[minutes(*p) for p in pairs]
    if a is None or b is None or b<a or bool(pairs[0][2])!=bool(pairs[1][2]):return
    return f'{b-a} minutes.'

def groups_of(text):
    """Small explicit equal-sized groups only. Reject extra numbers or modifiers."""
    names='zero one two three four five six seven eight nine ten eleven twelve'.split()
    token='(?:[0-9]{1,6}|'+'|'.join(names)+')'
    match=re.fullmatch(r'(?:i have|we have|there are) ('+token+r') ([a-z]+) (?:with|of) ('+token+r') ([a-z]+) (?:in each [a-z]+|each)[.?!, ]+how many \4 (?:in total|altogether|are there|is that|do (?:i|we) have)',text)
    if not match:return
    def number(v):return int(v) if v.isdigit() else names.index(v)
    a,b=number(match[1]),number(match[3])
    return f'{a} × {b} = {a*b} {match[4]}.'
