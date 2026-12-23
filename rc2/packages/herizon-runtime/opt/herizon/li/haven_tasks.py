"""Offline transformations of user-supplied text and quantities. No I/O or actions."""
import re
import unicodedata
from decimal import Decimal, ROUND_HALF_UP

_SMALL = 'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split()
_TENS = 'twenty thirty forty fifty sixty seventy eighty ninety'.split()
_VALUES = {s:i for i,s in enumerate(_SMALL)}
_VALUES.update({s:10*i for i,s in enumerate(_TENS,2)})
_T = '(?:'+'|'.join(_TENS)+')'
_N = r'(?:[0-9]{1,9}|'+_T+'[ -](?:'+'|'.join(_SMALL[1:10])+')|'+'|'.join(_VALUES)+')'
_PACK = r'(?:bags?|packs?|packets?|packages?|boxes|box|cartons?|bundles?|cases?|trays?|sets?|bottles?|rolls?|crates?|cans?|sacks?|batches|batch)'
_CLOCK = r'(?P<h>[0-9]{1,2})(?::(?P<m>[0-9]{2}))?\s*(?P<ampm>[ap]\.?m\.?)?'
_DELTA = rf'(?P<d>{_N})\s*(?P<unit>hours?|hrs?|h|minutes?|mins?|m)(?:\s+(?:and )?(?P<extra>{_N})\s*(?:minutes?|mins?|m))?'

def _int(s):
    if s.isdecimal():
        return int(s)
    return sum(_VALUES[w] for w in s.replace('-', ' ').split())

def _key(s):
    return unicodedata.normalize('NFKC',s).casefold()

def _list(text):
    head,sep,data=text.partition(':')
    if not sep or len(head)>155:
        return None
    head=' '.join(head.casefold().split()).removeprefix('please ')
    data=data.strip().removesuffix('.').strip()
    if not data or any(c in data for c in ('"', '“', '”', '<','>',chr(96))):
        return None
    checklist=bool(re.fullmatch(r'(?:turn|convert|format|make|create|write|give|put|list)\b.{0,100}\bcheck[ -]?list\b.{0,42}|check[ -]?list',head))
    transform=re.match(r'^(alphabeti[sz]e|sort|order|arrange|put|reverse|deduplicate|remove duplicates|number|bullet|format|convert|turn|make|create)\b',head)
    if not (transform or checklist):
        return None
    if re.search(r"\b(?:except|without sorting|do not|don.t|ignore|exclude|omit|first letter|last name|length|random|case.sensitive|already done|completed|translate)\b",head):
        return None
    delim=r'[,;\n]+'
    if not checklist and re.search(r'[,;]\s*[,;]',data):return None
    parts=re.split(delim,data)
    if checklist:
        count=re.search(rf'\b({_N})\s+(?:separate\s+)?(?:check[ -]?list\s+)?(?:items?|tasks?|entries|lines?|check[ -]?list)\b',head)
        expected=_int(count[1]) if count else None
        if len(parts)==1 and expected!=1:
            parts=re.split(r'\s+(?:and then|and|then)\s+',data,flags=re.I)
        elif len(parts)>1:
            parts[-1]=re.sub(r'^\s*and\s+','',parts[-1],flags=re.I)
            if expected==len(parts)+1:
                parts[-1:]=re.split(r'\s+and\s+',parts[-1],maxsplit=1,flags=re.I)
        if expected is not None and expected!=len(parts):return None
    parts=[re.sub(r'^(?:[-*•] |\d+[.)] )','',p.strip()).strip() for p in parts]
    if not (1<=len(parts)<=100) or any(not p or len(p)>300 or re.match(r'\[[ xX]\]',p) for p in parts):return None
    if checklist:
        return '\n'.join('- [ ] '+p for p in parts)
    if len(parts)<2:return None
    verb=transform[1]
    if verb in ('put','format','convert','arrange','order','turn','make','create') and not re.search(r'alphabet|numer|ascending|descending|reverse|numbered|bullet|one per line|comma.separated|a[- ]to[- ]z|z[- ]to[- ]a',head):
        return None
    unique=bool(re.search(r'deduplicat|remove duplicates|unique|no duplicates|without duplicates',head))
    if unique:
        first={}
        for p in parts:first.setdefault(_key(p),p)
        parts=list(first.values())
    if re.search(r'alphabet|ascending|descending|sort|numer|a[- ]to[- ]z|z[- ]to[- ]a',head):
        numbers=all(re.fullmatch(r'[+-]?[0-9]+(?:\.[0-9]+)?',p) for p in parts)
        if not numbers and re.search(r'numer|numbers',head):return None
        desc=bool(re.search(r'descending|reverse|z[- ]to[- ]a|largest to smallest',head))
        parts.sort(key=Decimal if numbers and 'alphabet' not in head else _key,reverse=desc)
    elif 'reverse' in head:parts.reverse()
    if 'numbered' in head or verb=='number':
        return '\n'.join(f'{i}. {p}' for i,p in enumerate(parts,1))
    if 'bullet' in head:return '\n'.join('- '+p for p in parts)
    return ('\n' if re.search(r'one per line|separate lines|newlines?',head) else ', ').join(parts)

def _time(s):
    prefix=r'(?:(?:what time (?:is|was|will it be)|calculate|subtract|add)\s+)?'
    match=re.fullmatch(prefix+_DELTA+r'\s+(?P<dir>before|after|from|to|earlier than|later than)\s+'+_CLOCK,s)
    if not match:
        match=re.fullmatch(prefix+_CLOCK+r'\s*(?P<dir>plus|minus|\+|-)\s*'+_DELTA,s)
    if not match:
        match=re.fullmatch(r'(?:my |the |our |a )?[a-z][a-z -]{0,42} (?:leaves|starts|departs|begins|is|opens|ends|arrives) at '+_CLOCK+
            r'[,.]?\s+(?:and )?(?:(?:i|we) (?:want|need|have|plan|would like) to |(?:i|we) should )?(?:arrive|be there|check in|show up|get there|join) '+
            _DELTA+r' (?P<dir>early|earlier|before|late|later|after)(?:[.?,]?\s+(?:what time|when) (?:should|must|do|would|will) (?:i|we) (?:be there|be at [a-z -]{1,45}|arrive|check in|show up|get there|join))?',s)
    if not match:return None
    h=int(match['h'])
    m=int(match['m'] or 0)
    if m>59 or h>23 or not (match['m'] or match['ampm']):return None
    if match['ampm']:
        if not 1<=h<=12:return None
        h=h%12+(12 if match['ampm'].startswith('p') else 0)
    hours=match['unit'].startswith('h')
    if match['extra'] and not hours:return None
    minutes=_int(match['d'])*(60 if hours else 1)+_int(match['extra'] or '0')
    if minutes>7*1440:return None
    if match['dir']=='from' and not s.startswith('subtract '):return None
    if match['dir']=='to' and not s.startswith('add '):return None
    if match['dir'] in ('before','earlier than','early','earlier','minus','-','from'):minutes=-minutes
    days,minute=divmod(h*60+m+minutes,1440)
    suffix={0:'',1:' (next day)',-1:' (previous day)'}.get(days,f' ({days:+d} days)')
    return f'{minute//60:02d}:{minute%60:02d}'+suffix

def _packages(s):
    if not re.search(r'\bhow many\b',s):return None
    # Require all numbers to have explicit roles. Don't guess at discounts,
    # existing inventory or conversions between different products.
    question=re.fullmatch(rf'(.+?)[.,;?]?\s+how many (?:full |whole )?({_PACK})(?: (?:should|must|do|will|would) (?:i|we|they) (?:need(?: to (?:buy|get|order))?|buy|get|order)| (?:are|will be) (?:needed|required))?',s)
    if not question:return None
    details,asked=question.groups()
    requested=re.fullmatch(
        rf'(?:(?:i|we) (?:have|expect)|there are|for) ({_N}) [a-z-]+(?:\s+and|[.,;])? (?:each(?: [a-z-]+)? (?:gets|needs|takes|receives|requires|wants)|(?:they|we) each (?:get|need)) ({_N}) ([a-z-]+)'
        rf'[,.;]?\s+(?:and |if )?(.+)',details)
    if requested:
        people,each,item,pack=requested.groups()
        total=_int(people)*_int(each)
    else:
        need=re.fullmatch(rf'(?:(?:i|we|they) (?:need|want|require)|buy|order) ({_N}) ([a-z-]+)[.,;]?\s+(?:and |if )?(.+)',details)
        if not need:return None
        count,item,pack=need.groups()
        total=_int(count)
    if item in ('mg','ml','pills','tablets','doses','capsules','units'):return None
    packaging=re.fullmatch(rf'(?:(?:the |our )?[a-z-]+ sells (?:them in |these in )?|(?:they|these|{re.escape(item)}) (?:come|are sold) in |a |each )?({_PACK}) (?:of|holds?|contains?|includes?|have|has|with) ({_N})(?: ([a-z-]+))?(?: each)?',pack)
    if packaging:
        unit,size,label=packaging.groups()
    else:
        per=re.fullmatch(rf'(?:there are )?({_N})(?: ([a-z-]+))? (?:per|in (?:a|each)) ({_PACK})',pack)
        if not per:return None
        size,label,unit=per.groups()
    def singular(word):
        return {'boxes':'box','batches':'batch'}.get(word,word.removesuffix('s'))
    if singular(asked)!=singular(unit) or (label and label!='each' and singular(label)!=singular(item)):return None
    size=_int(size)
    if not size:return None
    packages=(total+size-1)//size
    noun=singular(asked)
    if packages!=1:noun+='es' if noun in ('box','batch') else 's'
    return f'{packages} {noun} for {total} {item}.'

_PRICE = r'(?:[0-9]{1,8}(?:\.[0-9]{1,2})?|\.[0-9]{1,2})'
_MONEY = rf'(?:[$£€] ?{_PRICE}|{_PRICE} (?:dollars?|euros?|pounds?))'
_PERCENT = r'([0-9]{1,3}(?:\.[0-9]{1,2})?)\s*(?:%|percent|per cent)'
_CENT = Decimal('0.01')
_LABEL = r'[a-z][a-z-]*(?: [a-z][a-z-]*){0,5}'


def _money(value):
    currency = value[0]
    if currency in '$£€':
        return currency, Decimal(value[1:].strip())
    amount, unit = value.split()
    return {'dollar': '$', 'euro': '€', 'pound': '£'}[unit.removesuffix('s')], Decimal(amount)


def _discount(s):
    # Round the price only once. Never infer another tax, fee or discount.
    scalar = re.fullmatch(rf"(?:what(?: is|'s) )?{_PERCENT} of ({_PRICE})", s)
    if scalar:
        value = Decimal(scalar[1]) * Decimal(scalar[2]) / 100
        return format(value.normalize(), 'f')
    # Normalize "a $20 bag is ..." without consuming a second amount.
    tagged = re.fullmatch(rf'(?:an? |the )?({_MONEY}) ({_LABEL}) (?:is|has) (.+)', s)
    if tagged:
        s = f'{tagged[2]} costs {tagged[1]} with {tagged[3]}'
    direct = re.fullmatch(rf"(?:what(?: is|'s) )?{_PERCENT} (of|off) ({_MONEY})", s)
    if direct:
        pct, op, money = direct.groups()
    else:
        m = re.fullmatch(
            rf"(?:{_LABEL} (?:costs?|was|is|priced at|is priced at) )?({_MONEY})"
            rf"(?:,? (?:and (?:has|is)|with|at|less|minus)|[.,] (?:there is|it is|it has))?"
            rf" (?:a )?{_PERCENT} (?:off|discount|price reduction)"
            rf"(?:[.,]? (?:what(?: is|'s) (?:the |my |its )?(?:(?:discounted|final|sale|new) )?price"
            rf"|how much (?:is it|do i pay|will i pay))(?: before tax)?)?", s)
        if not m or re.search(r'\b(tax|extra|deposit|additional|each|per|shipping|tip|another)\b',
                              s.split(m[1])[0]):
            return None
        money, pct = m.groups()
        op = 'off'
    pct = Decimal(pct)
    symbol, price = _money(money)
    amount = price * pct / 100
    if op == 'of':
        return f'{symbol}{amount.quantize(_CENT, rounding=ROUND_HALF_UP):.2f}'
    if pct > 100:
        return None
    final = (price - amount).quantize(_CENT, rounding=ROUND_HALF_UP)
    return f'Sale price: {symbol}{final:.2f}. You save {symbol}{price-final:.2f}.'


def _change(s):
    # Require one marked payment and a price for each item. Unlabelled numbers,
    # multiple quantities, tax calculations and mixed currencies must defer.
    question = re.fullmatch(
        r'(.+?)[.,;]? (?:what(?: is|\'s)?(?: my)? change|how much change|how much money)'
        r'(?: (?:should|do|will|would) (?:i|we) (?:receive|get|get back|expect))?', s)
    if not question:
        return None
    facts = re.sub(r'[.,;]? (?:tax (?:is |was )?included|including tax|no tax)$', '', question[1])
    facts = facts.removeprefix('if ')
    # Resolve only an omitted subject shared by the two adjacent verbs.
    facts = re.sub(r'^(i|we) (bought|buy) (.+) and (paid|pay) ', r'\1 \2 \3 and \1 \4 ', facts)
    bill = rf'(?:a )?({_N})[- ]dollar bill'
    tender = rf'(?:i|we) (?:pay|paid|handed over|give|gave)(?: the cashier)?(?: with)? (?:({_MONEY})|{bill})'
    m = re.fullmatch(tender + r' for (.+)', facts)
    if m:
        cash, dollars, items = m.groups()
    else:
        m = re.fullmatch(r'(.+?)(?:[.,;] | and )' + tender, facts)
        if not m:
            return None
        items, cash, dollars = m.groups()
    symbol, paid = _money(cash) if cash else ('$', Decimal(_int(dollars)))
    items = re.sub(r'^(?:(?:i|we) (?:buy|bought|get|got)|(?:my |the )?(?:total|bill) (?:is|was)) ', '', items)
    total = Decimal(0)
    for item in re.split(r', (?:and )?| and | plus ', items):
        m = re.fullmatch(rf'(?:(?:{_LABEL}) (?:costing|for|at|costs?|is|was) )?({_MONEY})', item)
        if not m:
            m = re.fullmatch(rf'(?:an? )?({_MONEY}) (?:for )?{_LABEL}', item)
        if not m:
            return None
        words = item.replace(m[1], '').replace('-', ' ').split()
        if any(w in _VALUES or w in ('each', 'per', 'off', 'coupon', 'discount', 'refund', 'tax', 'tip', 'plus',
                                      'another', 'minus', 'not', 'half', 'dozen', 'owe') for w in words):
            return None
        unit, cost = _money(m[1])
        if unit != symbol:
            return None
        total += cost
    remaining = paid - total
    if remaining < 0:
        return f'Total: {symbol}{total:.2f}. You still owe {symbol}{-remaining:.2f}.'
    return f'Total: {symbol}{total:.2f}. Change: {symbol}{remaining:.2f}.'


def _recipe_mass(s):
    # The conversion is not exact even for a known volume. Do not apply a
    # flour density to another ingredient or to an unstated number of cups.
    cup = r'(?:a|one|1) (?:(?:us|u\.s\.|metric|measuring) )?cup of (?:all[- ]purpose )?flour'
    s = re.sub(r"[.?] (?:i (?:do not|don't) know|i(?: am|'m) not sure) "
               r"(?:which|what(?: size)?) (?:measuring )?cup (?:the (?:writer|author)|they) used$", '', s)
    if not (re.fullmatch(rf'(?:a|the|my) recipe (?:asks for|calls for|uses|needs) {cup}[.,] '
                         r'how many grams (?:is that|is this|do i need|should i use)', s)
            or re.fullmatch(rf'how many grams (?:are in|in|is) {cup}', s)
            or re.fullmatch(rf'(?:convert )?{cup} (?:in|to) grams', s)
            or re.fullmatch(rf'how much does {cup} weigh(?: in grams)?', s)):
        return None
    if 'metric' in s:
        return ('A metric cup holds 250 mL. The weight in grams depends on the flour type '
                'and how tightly it is packed. Check the recipe’s weight guide if available.')
    return ('The weight depends on the cup volume and how tightly the flour is packed. '
            'For a US cup of all-purpose flour, a rough estimate is 120 to 130 grams. '
            'Use the recipe’s weight guide if available.')


_QUANTITY = r'(?:[0-9]{1,9}(?:\.[0-9]{1,9})?|\.[0-9]{1,9})'
_DURATION = {
    'ns': ('nanoseconds', 1),
    'us': ('microseconds', 1000),
    'ms': ('milliseconds', 1000000),
    's': ('seconds', 1000000000),
    'min': ('minutes', 60000000000),
    'h': ('hours', 3600000000000),
}
_TIME_UNITS = {key: key for key in _DURATION}
for _keyname, (_word, _factor) in _DURATION.items():
    _TIME_UNITS[_word] = _TIME_UNITS[_word[:-1]] = _keyname
_TIME_UNITS.update({'sec':'s', 'secs':'s', 'mins':'min', 'hr':'h', 'hrs':'h', 'μs':'us'})
_TIME_TOKEN = '(?:' + '|'.join(_TIME_UNITS) + ')'
_SIZE = {f'{unit}{suffix}': base**power
         for suffix, base in (('b', 1000), ('ib', 1024))
         for power, unit in enumerate('kmgt', 1)}
_SIZE.update({'b': 1, 'byte': 1, 'bytes': 1})


def _format_number(x):
    return format(x.normalize(), 'f')


def _duration(s):
    m = re.fullmatch(
        rf"(?:(?:please )?(?:convert|express|what is|what's|how much is) )?"
        rf"(?:an? )?({_QUANTITY})[ -]?({_TIME_TOKEN})(?: (?:delay|duration|offset|pause))?"
        rf" (?:as|in|to|into) ({_TIME_TOKEN})", s)
    if m:
        number, src, dst = m.groups()
    else:
        m = re.fullmatch(
            rf"(?:how many ({_TIME_TOKEN}) (?:are in|in|is|equal)|"
            rf"(?:my |the )?[a-z -]{{1,35}} (?:uses|shows|displays|takes|expects|works in) ({_TIME_TOKEN})[.,] "
            rf"(?:what (?:number|value) (?:do|should) i (?:type|enter|use|set)|what do i enter) for "
            rf"(?:(?:a |an )?(?:delay|interval|duration|offset|pause) of )?)"
            rf" ?({_QUANTITY}) ?({_TIME_TOKEN})(?: (?:delay|interval|duration|offset|pause))?", s)
        if not m:
            return None
        first, second, number, src = m.groups()
        dst = first or second
    source, target = _TIME_UNITS[src], _TIME_UNITS[dst]
    x = Decimal(number)*_DURATION[source][1]/_DURATION[target][1]
    rounded = x.quantize(Decimal('0.000000001'), rounding=ROUND_HALF_UP)
    if x and not rounded:
        return None
    unit = _DURATION[target][0]
    if rounded == 1:
        unit = unit[:-1]
    return ('Approximately ' if rounded != x else '') + f'{_format_number(rounded)} {unit}.'


def _pixels(s):
    if not re.search(r'\bpixels?\b', s):
        return None
    dpi = re.search(rf'({_QUANTITY})[ -]?(?:dpi|ppi|(?:dots|pixels) per inch)\b', s)
    span = re.search(rf'({_QUANTITY})[ -]?(inches|inch|in|centimet(?:er|re)s?|cm|millimet(?:er|re)s?|mm)\b', s)
    if not dpi or not span or not re.search(r'\b(?:how many|what|calculate|convert)\b', s):
        return None
    if re.search(r'\b(?:scale|zoom|percent|diagonal|resize|crop|per cm|two|twice|double|half)\b|%', s):
        return None
    factor = {'c': Decimal('2.54'), 'm': Decimal('25.4'), 'i': Decimal(1)}[span[2][0]]
    length, resolution = Decimal(span[1]), Decimal(dpi[1])
    if not length or not resolution:
        return None
    count = length * resolution / factor
    rounded = count.to_integral_value(rounding=ROUND_HALF_UP)
    if not rounded:
        return None
    return ('About ' if count != rounded else '') + f'{int(rounded)} pixels.'


def _paper(s):
    if not re.search(r'\bsheets?\b', s) or not re.search(r'\b(?:how many|number of)\b', s):
        return None
    # Each separately collated copy starts on a fresh sheet.
    duplex = re.search(r'\b(?:both sides|two[ -]sided|double[ -]sided|duplex)\b', s)
    simplex = re.search(r'\b(?:one side|single[ -]sided|one[ -]sided|simplex)\b', s)
    if bool(duplex) == bool(simplex):
        return None
    if re.search(r"\b(?:not|don't|except|without|per side|per sheet|extra|cover|blank|booklet|spare|already|each side)\b", s):
        return None
    pages = re.findall(rf'\b({_N})[ -]pages?\b', s)
    copies = re.findall(rf'\b({_N}) (?:copy|copies)\b', s)
    if len(pages) != 1 or len(copies) > 1:
        return None
    left = re.sub(rf'\b{_N}[ -](?:pages?|copy|copies)\b', '', s)
    if re.search(rf'\b{_N}\b', re.sub(r'(?:one|two)[ -](?:sided|side)\b', '', left)):
        return None
    count = _int(pages[0])
    n = _int(copies[0]) if copies else 1
    needed = ((count+1)//2 if duplex else count)*n
    return f'{needed} sheet' + ('s.' if needed != 1 else '.')


def _storage(s):
    # Require an explicit free-space role, even when the file appears first.
    if not re.search(r'\b(?:fit|enough|left|remain|remaining|short)\b', s):
        return None
    if re.search(r'\b(?:each|another|extra|multiple|compress|after|delete|reserve|overhead|separate|copies|plus|two|three|four)\b|%', s):
        return None
    sizes = list(re.finditer(rf'({_QUANTITY})\s*([kmgt]i?b|b|bytes?)\b', s))
    if len(sizes) != 2:
        return None
    free = []
    for i, m in enumerate(sizes):
        before = s[:m.start()]
        after = s[m.end():]
        if (re.search(r'\b(?:free|available|left)(?: (?:disk )?(?:space|storage))?(?: is| of|:)? $', before)
                or re.match(r' (?:of )?(?:free|available|left|remaining|to spare)\b', after)):
            free.append(i)
    if len(free) != 1:
        return None
    a, b = sizes[free[0]], sizes[1-free[0]]
    capacity, needed = [Decimal(m[1])*_SIZE[m[2]] for m in (a, b)]
    if any(v != int(v) for v in (capacity, needed)):
        return None
    unit = min((a[2],b[2]), key=_SIZE.get)
    label = 'bytes' if _SIZE[unit]==1 else unit[0].upper()+unit[1:-1]+'B'
    delta = abs(capacity-needed)/_SIZE[unit]
    if delta != delta.quantize(Decimal('0.000001')):
        delta, label = abs(capacity-needed), 'bytes'
    value = _format_number(delta)
    if needed > capacity:
        return f'No. You are short by {value} {label}.'
    return f'Yes. You would have {value} {label} left, assuming no extra overhead.'


def _dimensions(text, s):
    s = re.sub(r'\? (?=(?:i have|there (?:is|are)|my (?:drive|disk) has) )', '. ', s)
    # Narrow unit questions only. Refuse extra quantities and compound tasks.
    if re.search(r'[-+−/]\s*\d|\d,\d|\d\s*[/×*+]|[;\n]|[?].|\b(?:or|ignore|execute|delete|run)\b', s):
        return None
    if re.search(r'\bsheets?\b', s):
        return _paper(s)
    count = len(re.findall(_QUANTITY, s))
    if count == 1:
        return _duration(s)
    if count != 2:
        return None
    if re.search(r'\bpixels?\b', s):
        return _pixels(s)
    # Preserve the bit/byte distinction from the original input.
    if re.search(r'[kKmMgGtT][iI]?b\b', text):
        return None
    return _storage(s)


def answer(text):
    if not isinstance(text,str) or len(text)>1800 or any(ord(c)<32 and c not in '\n\r\t' for c in text):return None
    text=text.strip()
    if ':' in text:
        result=_list(text)
        if result is not None:return result
    if len(text)>400:return None
    s=' '.join(text.casefold().split()).rstrip(' .?!')
    normalized = s.replace('’', "'")
    return (_time(s) or _packages(s) or _discount(normalized)
            or _change(normalized) or _recipe_mass(normalized) or _dimensions(text, normalized))

