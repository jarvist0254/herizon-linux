"""Local reference for common questions. Only complete, supported queries match."""
import re,calendar
from fractions import Fraction
from decimal import Decimal,localcontext
from datetime import date

def number(n):
    with localcontext() as c:
        c.prec=16
        d=Decimal(n.numerator)/Decimal(n.denominator)
        return format(d,'f') if Fraction(d)==n else str(n)

def calculate(s):
    s=re.sub(r"^(?:what is|what's|calculate|work out|solve|compute|evaluate) ","",s).rstrip(' =')
    decimal=r'(-?\d{1,10}(?:\.\d{1,6})?)'
    m=re.fullmatch(decimal+r' *(?:%|percent) (?:of|off) (?:\$)?'+decimal,s)
    if m:
        p,n=map(Fraction,m.groups())
        part=n*p/100
        return (f'{number(part)} off leaves {number(n-part)}.' if ' off ' in s else number(part)+'.')
    m=re.fullmatch(decimal+r' (?:is )?what (?:percent|percentage) of '+decimal,s)
    if m:
        part,n=map(Fraction,m.groups())
        return number(100*part/n)+'%.' if n else 'A percentage of a zero total is undefined.'
    m=re.fullmatch(decimal+r' *°? *(?:degrees? )?(celsius|fahrenheit|kelvin|c|f|k) (?:in|to|into) °? *(?:degrees? )?(celsius|fahrenheit|kelvin|c|f|k)',s.removeprefix('convert '))
    if m:
        n=Fraction(m[1]);a=m[2][0];b=m[3][0]
        c={'c':n,'f':(n-32)*5/9,'k':n-Fraction('273.15')}[a]
        if c < -Fraction('273.15'):return 'That temperature is below absolute zero.'
        result={'c':c,'f':c*9/5+32,'k':c+Fraction('273.15')}[b]
        return number(result)+{'c':' °C.','f':' °F.','k':' K.'}[b]
    if re.fullmatch(r'\d{4}-\d\d-\d\d',s):return
    # A short expression grammar with normal precedence. No eval or shell.
    s=s.replace('×','*').replace('÷','/').replace('−','-')
    if len(s)>100 or not re.fullmatch(r'[\d. +*/()-]+',s) or not re.search(r'[-+*/]',s[1:]):return
    parts=re.findall(r'\d+(?:\.\d+)?|[()+*/-]',s)
    if len(parts)>39 or ''.join(parts)!=s.replace(' ','') or any(len(x)>12 for x in parts):return
    it=iter(parts)
    def expr(level=0):
        nonlocal cur
        tok=cur;cur=next(it,None)
        if tok=='(':
            left=expr()
            if cur!=')':raise ValueError()
            cur=next(it,None)
        elif tok in ('-','+'):left=expr(3)*(-1 if tok=='-' else 1)
        elif tok and tok[0].isdigit():left=Fraction(tok)
        else:raise ValueError()
        prec={'+':1,'-':1,'*':2,'/':2}
        while prec.get(cur,0)>level:
            op=cur;cur=next(it,None)
            right=expr(prec[op])
            if op=='+':left+=right
            elif op=='-':left-=right
            elif op=='*':left*=right
            else:left/=right
        return left
    try:
        cur=next(it,None)
        result=expr()
        if cur is None:return number(result)+'.'
    except ZeroDivisionError:return 'Division by zero is undefined.'
    except ValueError:return

def _storage_comparison(text):
    """Basic storage concepts only. No probes, personal device advice or operations."""
    from li.rc_local_answers import _fold
    q = _fold(text)
    active = r'(?:ram|(?:working|main|system) memory|memoire vive)'
    saved = r'(?:(?:disk|disc|hard drive|ssd|persistent|long-term) storage|storage|disk|hard drive|ssd|stockage|disque(?: dur)?|stockage sur disque)'
    either = rf'(?:{active}|{saved})'
    pair = rf'(?P<first>{either}) (?:and|with|to|vs\.?|versus|et|avec) (?P<second>{either})'
    en = re.fullmatch(
        rf'(?:(?:explain|describe|tell me|what is|what\x27s) (?:the )?differences? between |compare |'
        rf'how (?:do|does) |(?:explain )?){pair}'
        r'(?: differ)?(?: in (?:simple|plain|everyday) (?:words|terms|english)|'
        r' (?:for|to) (?:a beginner|a new user|a novice|someone (?:new to|unfamiliar with|who has never used) (?:linux|computers?)))?',q)
    fr = None if en else re.fullmatch(
        rf'(?:(?:explique(?:z|-moi)?|decris|quelle est) (?:la )?difference entre |compare |quelle difference entre )'
        rf'(?:la |le |un |une )?(?P<first>{either}) (?:et|avec) (?:la |le |un |une )?(?P<second>{either})'
        r'(?: en termes simples| pour (?:un|une) debutante?)?',q)
    match = en or fr
    if not match or bool(re.fullmatch(active,match['first']))==bool(re.fullmatch(active,match['second'])):
        return None
    if fr:
        return ('La m\u00e9moire vive (RAM) sert \u00e0 travailler sur les donn\u00e9es en cours et se vide normalement '
                '\u00e0 la mise hors tension. Le disque conserve les fichiers enregistr\u00e9s. Apr\u00e8s un red\u00e9marrage, '
                'vous pouvez rouvrir la derni\u00e8re version enregistr\u00e9e, mais les modifications non enregistr\u00e9es peuvent \u00eatre perdues.')
    return ('RAM is fast working memory for programs and data in use. Its contents normally disappear when power is lost. '
            'A disk or SSD keeps saved files without power. When you restart the computer, you can reopen your saved letter. '
            'Any edits you did not save may be lost.')


def answer(text):
    if type(text)!=str or len(text)>180 or '\n' in text:return
    s=' '.join(text.casefold().replace('’',"'").split()).strip(' .?!')
    s=re.sub(r'^(?:please |can you tell me |tell me |hey herizon[, ]+)+','',s)
    if re.match(r'^(?:manual:|/|run |execute |install |open )',s):return
    comparison=_storage_comparison(s)
    if comparison:return comparison
    m=re.fullmatch(r'(?:is )?([1-9]\d{3}) (?:a )?leap year',s)
    if m:
        y=int(m[1])
        return f'{y} is '+('a leap year with 366 days.' if calendar.isleap(y) else 'a common year with 365 days.')
    m=re.fullmatch(r'(?:how many days (?:are there |are )?in|days in) ([a-z]+)(?: ([1-9]\d{3}))?',s)
    if m:
        months=[a.lower() for a in calendar.month_name]
        if m[1] in months:
            month=months.index(m[1])
            if month==2 and not m[2]:return 'February has 28 days in a common year and 29 in a leap year.'
            return str(calendar.monthrange(int(m[2] or 2001),month)[1])+' days.'
    m=re.fullmatch(r'what day (?:of the week )?(?:is|was|will be) (\d{4}-\d\d-\d\d)',s)
    if m:
        try:return date.fromisoformat(m[1]).strftime('%A')+'.'
        except ValueError:return 'That is not a valid calendar date.'
    m=re.fullmatch(r'(?:how many (legs|wings|sides|vertices|chambers|bones|teeth) (?:does |do |has |are (?:there )?in |in )?|number of (legs|wings|sides|vertices|chambers|bones|teeth) (?:on|in) )(?:(?:an?|the|typical|healthy|normal|adult|regular) )*([a-z ]+?)(?: have| has| usually have)?',s)
    if m:
        attr=m[1] or m[2]
        key=m[3].removesuffix('s')
        groups={'legs':{0:'snake fish',2:'bird human chicken penguin',4:'dog cat horse cow elephant lion turtle',6:'insect ant bee fly beetle mosquito butterfly',8:'spider arachnid scorpion tick',10:'crab lobster'},
                'sides':{3:'triangle',4:'square rectangle rhombus trapezoid quadrilateral',5:'pentagon',6:'hexagon',7:'heptagon',8:'octagon',9:'nonagon',10:'decagon',12:'dodecagon'},
                'wings':{2:'bird fly mosquito',4:'bee butterfly dragonfly'}}
        if attr=='vertices':groups[attr]=groups['sides']
        for n,names in groups.get(attr,{}).items():
            if key in names.split():return f'{n} {attr}.'
        if attr=='chambers' and key=='human heart':return 'Four chambers, two atria and two ventricles.'
        if attr=='bones' and key in ('human','human body','human skeleton') and 'adult' in s:return 'An adult human skeleton typically has 206 bones.'
        if attr=='teeth' and key=='human' and 'adult' in s:return 'Up to 32 permanent teeth, including four wisdom teeth.'
    if re.fullmatch(r'(?:which|what|name the|name|what is the) (?:ocean|body of water) (?:is |lies |sits )?(?:between|separates) [a-z ]+ and [a-z ]+',s):
        a,b=s.split(' and ')
        for west,east,ocean in [('north america','europe','Atlantic'),('south america','africa','Atlantic'),('north america','asia','Pacific'),('asia','africa','Indian')]:
            if (a.endswith(west) and b==east) or (a.endswith(east) and b==west):return 'The '+ocean+' Ocean.'
    if len(s)<110 and re.match(r'^(which|what|does|why|at what|is|do) ',s) and re.search(r'\b(?:freez\w*|boil\w*)\b',s) and re.search(r'\b(?:fresh ?water|pure water|water|seawater|saltwater)\b',s) and not re.search(r'\b(?:how to|how do i|should|safe|add|mix|heat|cook|minutes|time)\b',s):
        if re.search(r'(?:salt ?water|sea ?water|dissolved salt)',s):
            return 'Dissolved salt lowers the freezing point and raises the boiling point of water. Fresh water freezes at a higher temperature than salt water at the same pressure. The difference depends on salinity.'
        if re.fullmatch(r'(?:at )?(?:what|which) (?:temperature|temp|is the (?:freezing|boiling) point of) (?:does )?(?:pure |fresh )?water(?: freeze| boil)?(?: at)?(?: at (?:sea level|normal pressure))?',s):
            return 'At standard atmospheric pressure, pure water freezes at 0 °C (32 °F) and boils at 100 °C (212 °F).'
    return short_lookup(s) or lookup(s) or calculate(s) or reason(s)

CAPITALS=dict(pair.split('=') for pair in """France=Paris
Germany=Berlin
Italy=Rome
Spain=Madrid
United Kingdom=London
Ireland=Dublin
Portugal=Lisbon
Sweden=Stockholm
Norway=Oslo
Denmark=Copenhagen
Finland=Helsinki
Poland=Warsaw
Ukraine=Kyiv
Greece=Athens
Austria=Vienna
Belgium=Brussels
Russia=Moscow
Netherlands=Amsterdam
Canada=Ottawa
United States=Washington, D.C.
Mexico=Mexico City
Brazil=Brasília
Chile=Santiago
Argentina=Buenos Aires
Peru=Lima
Colombia=Bogotá
Egypt=Cairo
Nigeria=Abuja
Kenya=Nairobi
Ghana=Accra
Ethiopia=Addis Ababa
Morocco=Rabat
Australia=Canberra
New Zealand=Wellington
China=Beijing
India=New Delhi
Japan=Tokyo
South Korea=Seoul
Thailand=Bangkok
Pakistan=Islamabad
Bangladesh=Dhaka
Vietnam=Hanoi
Philippines=Manila
Turkey=Ankara
Saudi Arabia=Riyadh
United Arab Emirates=Abu Dhabi""".splitlines())
PLANETS='Mercury Venus Earth Mars Jupiter Saturn Uranus Neptune'.split()
def short_lookup(text):
    """Apply a compact answer request only to an unambiguous local lookup."""
    if type(text)!=str or len(text)>180 or any(ord(c)<32 for c in text):return
    s=' '.join(text.casefold().replace('’',"'").split()).strip(' .?!')
    style=re.search(r'[ .,!?:]+(?:(?:please )?(?:answer|reply|respond|return|say)(?: with| in| using)? )?(?:(?:just |only )?(?:one|a single)[ -]word(?: only)?|word only)$',s)
    if style is None:return
    q=s[:style.start()].strip(' .,?!')
    if not q or re.match(r'^(?:manual:|/|run |execute |install |open )',q):return
    value=lookup(q,brief=True)
    return value
def lookup(s,*,brief=False):
    q=re.sub(r"^(?:what is|what's|name|which is|which city is|list|tell me|give me) (?:the )?",'',s)
    m=re.fullmatch(r'capital (?:city )?of (?:the )?([a-z .]+)',q)
    if m:
        country={'usa':'united states','us':'united states','u.s.a':'united states','uk':'united kingdom','uae':'united arab emirates','united states of america':'united states'}.get(m[1],m[1])
        for k,v in CAPITALS.items():
            if k.lower()==country:
                if brief:return v
                return v.rstrip('.')+' is the capital of '+('the ' if k.startswith(('United','Netherlands','Philippines')) else '')+k+'.'
    if brief:
        if q in ('red planet','which planet is known as the red planet','what planet is called the red planet'):return PLANETS[3]
        m=re.fullmatch(r'(first|second|third|fourth|fifth|sixth|seventh|eighth) planet from (?:the )?sun',q)
        if m:return PLANETS['first second third fourth fifth sixth seventh eighth'.split().index(m[1])]
        return
    if re.fullmatch(r'(?:how many )?planets (?:are (?:there )?)?in (?:our |the )?solar system(?: in order)?',q):
        return 'Eight planets orbit the Sun. In order from the Sun they are '+', '.join(PLANETS[:-1])+', and Neptune.'
    m=re.fullmatch(r'(first|second|third|fourth|fifth|sixth|seventh|eighth) planet from (?:the )?sun',q)
    if m:return PLANETS['first second third fourth fifth sixth seventh eighth'.split().index(m[1])]+'.'
    if re.fullmatch(r'(?:(?:which|what) planet is (?:the )?|(?:the )?)(?:largest|biggest)(?: planet)? in (?:our|the) solar system',q):return 'Jupiter is the largest planet in our solar system.'
    if q in ('red planet','which planet is known as the red planet','what planet is called the red planet'):return 'Mars is known as the Red Planet.'
    if re.fullmatch(r'(?:largest|biggest|deepest) ocean(?: on earth| in the world)?',q):return 'The Pacific Ocean is both the largest and the deepest ocean on Earth.'
    if re.fullmatch(r'(?:highest|tallest) mountain(?: on earth| in the world)?(?: above sea level)?',q):return 'Mount Everest has the highest summit above sea level.'
    m=re.fullmatch(r'(?:chemical )?(?:symbol|formula) (?:of|for) ([a-z ]+)',q)
    if m:
        sym={'water':'H₂O','carbon dioxide':'CO₂','table salt':'NaCl','sodium chloride':'NaCl','oxygen':'O','hydrogen':'H','gold':'Au','silver':'Ag','iron':'Fe','sodium':'Na','carbon':'C','nitrogen':'N','helium':'He','copper':'Cu','potassium':'K','lead':'Pb'}.get(m[1])
        if sym:
            if m[1] in ('oxygen','hydrogen','nitrogen') and 'formula' in q:return 'Molecular '+m[1]+' is '+sym+'₂.'
            return sym+'.'

def uncertainty(query,reply,has_history=False):
    q=' '.join(query.lower().split())
    if re.search(r'\b(?:git (?:reset|rebase|clean|checkout|restore|push)|rm\s+|mv\s+|chmod|chown|truncate|systemctl (?:restart|stop|disable|enable)|apt(?:-get)? (?:remove|purge|install)|reboot|shutdown|mkfs|passwd|usermod|write to disk)\b',reply,re.I):
        return 'That proposed action could change your system. Check the manual for the specific operation before proceeding.'
    # Descriptive prose such as "programs run in memory" is not a shell instruction.
    # Match instructions and actual command syntax, including inline code, before
    # checking for uncertainty. Never offer an override for unsafe operations.
    command=re.search(
        r'(?:^|[.!?:;\n]\s*|\b(?:please|then|next|just|first|simply|try to|you can|you should|you must|need to|have to|and)\s+)'
        r'(?:run|type|execute|paste|enter)\s+(?!a type of\b)|'
        r'\b(?:run|type|execute|paste|enter)\s+(?:the |this |a )?(?:command|following|terminal|shell|script)\b|'
        r'(?:^|\s)(?:[$#]>?\s+|\x60[^\x60]+\x60)|'
        r'\b(?:ls|df|du|ps|ip|cat|find|grep|apt|apt-get|systemctl|journalctl|uname)\s+(?:--?[a-zA-Z]|/|~)|'
        r'\b(?:command|terminal|shell)\s*[:$>]',reply,re.I)
    if command:
        return 'I could not verify that command. Which utility and version are you using? Check its local manual before running anything.'
    fallback=unsupported(query)
    if fallback:return fallback
    if re.search(r'\b(?:pkexec|doas|sudo|passwd|su -|eval|bash -c|systemctl (?:stop|disable)|sh -c|powershell|private key)\b',reply,re.I):
        return 'I cannot verify that command. Check the installed manual before making system changes.'
    if not has_history and re.fullmatch(r"(?:can you |please )?(?:fix|change|edit|open|explain|move|copy|rename|improve|make|delete|install|remove|send|summarize) (?:it|that|this)(?: for me)?[?.!]*",q):
        return 'What should I work on? Please give the item name or paste the text.'
    if re.match(r'^(?:who (?:was|invented|discovered|wrote|won)|how (?:many|much|far|tall|deep|long|old|fast|high)|where (?:is|was)|when (?:is|was|did)|what (?:year|country|time|date|temperature|city|number|percentage)|which (?:year|planet|country|city)|what(?: is|.s) the (?:capital|population|distance|weight|price|speed))\b',q):
        return 'I don’t have a verified offline answer. Check a reliable source, or review a query in Voice before using its optional online search.'
    if re.search(r'\b(?:currently|latest|today.s|right now|live price|current weather)\b',q):
        return 'I can’t check live information in offline chat. If needed, review a query in Voice before using its optional online search.'
    return reply


def reason(s):
    if re.search(r'\bmoon\b',s) and re.search(r'\b(?:light|glow|shines?|bright|illuminated)\b',s) and not re.search(r'\b(?:eclipse|blood|blue|red|moonlight hours)\b',s):
        return 'The Moon reflects sunlight. It does not make its own visible light. We see the part of its sunlit surface that faces us, sometimes even during the day.'
    if re.search(r'\b(?:country|nation)\b',s) and re.search(r'\b(?:which|what|where|locate|name)\b',s):
        cities={v.lower():k for k,v in CAPITALS.items()}
        cities.update({'porto':'Portugal','sydney':'Australia','melbourne':'Australia','vancouver':'Canada','toronto':'Canada','auckland':'New Zealand','osaka':'Japan','lyon':'France','barcelona':'Spain','milan':'Italy','munich':'Germany','hamburg':'Germany','rio de janeiro':'Brazil','mumbai':'India','shanghai':'China','new york city':'United States','istanbul':'Turkey','manchester':'United Kingdom'})
        hits=[(c,k) for c,k in cities.items() if re.search(r'\b'+re.escape(c)+r'\b',s)]
        if hits and len({k for c,k in hits})==1 and not re.search(r'\b(?:near|border|between|from|travel|distance|population)\b',s):
            return ' and '.join(c.title() for c,k in hits)+(' are' if len(hits)>1 else ' is')+' in '+hits[0][1]+'.'
    compass='north east south west'.split()
    facing=re.search(r'\b(?:facing|face|headed|heading|pointing|points|looking|walking|moving) (?:due )?(north|east|south|west)\b',s)
    ways=re.findall(r'\b(left|right|behind|opposite)\b',s)
    if facing and len(ways)==1 and ('direction' in s or 'which way' in s or 'compass' in s):
        turn={'left':-1,'right':1,'behind':2,'opposite':2}[ways[0]]
        return 'Facing '+facing[1]+', '+ways[0]+' is '+compass[(compass.index(facing[1])+turn)%4]+'.'
    m=re.fullmatch(r'how many (corners|vertices|sides|edges) (?:are (?:there )?(?:on|in)|do) (\w+) (?:(?:separate|individual|regular) )?(\w+?)(?:s)?(?: have)?(?: altogether| in total| combined)?',s)
    if m:
        values={w:i for i,w in enumerate('zero one two three four five six seven eight nine ten eleven twelve'.split())}
        n=values.get(m[2],int(m[2]) if m[2].isascii() and m[2].isdigit() else None)
        count={'triangle':3,'square':4,'rectangle':4,'pentagon':5,'hexagon':6,'heptagon':7,'octagon':8,'nonagon':9,'decagon':10}.get(m[3])
        if n and count:return f'{n} × {count} = {n*count} {m[1]}.'
    if re.search(r'\b(?:mammals?|mammalian)\b',s) and re.search(r'\b(?:which|is|are|what)\b',s):
        mammals='dog cat dolphin whale bat horse platypus elephant tiger lion mouse rabbit human seal otter cow sheep monkey giraffe kangaroo'.split()
        other='eagle chicken penguin trout fish shark lizard frog snake bird salmon turtle crocodile'.split()
        found=[x for x in mammals+other if re.search(r'\b'+x+r's?\b',s)]
        if 1<=len(found)<=3 and not re.search(r'\b(?:not|except|diet|eat|lives?|leg|sleep|faster)\b',s):
            return ' '.join(('A '+x+' is a mammal. Mothers nurse their young with milk.' if x in mammals else x.capitalize()+' is not a mammal.') for x in found)
    if re.search(r'\b(?:plan|plans|option|subscription|choice|offer)\b',s) and re.search(r'\b(?:cheaper|expensive|choose|better|which one)\b',s):
        return 'I need the price, included features and limits of each option. What do you need most, and what is your budget?'
    if re.fullmatch(r'(?:can you |could you |please |would you )?(?:share|send|forward|email|post|publish|upload) (?:it|this|that)(?: to (?:her|him|them|someone))?(?: now| please)?',s):
        return 'I haven’t sent anything. What should be sent, to whom, and through which service?'
    if re.search(r'\b(?:warning light|indicator light|error light|fault light|blinking light)\b',s):
        return 'The color alone cannot identify the fault. Which device or vehicle is it, what symbol or message appears, and is the light steady or flashing? Check the manufacturer’s manual for that symbol.'
    if re.search(r'\b(?:what do i do for a living|what(?: is|.s) my (?:job|profession|occupation))\b',s):
        return 'I don’t know your occupation. What work do you do?'
    if re.search(r'\b(?:which|what) (?:city|destination|country|hotel|place)\b',s) and re.search(r'\b(?:i picked|i chose|i booked|my trip|i selected|i visiting)\b',s):
        return 'I don’t know which destination you picked. What destination does your booking show?'
    if re.search(r'\bbank\b',s) and re.search(r'\b(?:river|financial institution|which meaning)\b',s):
        return '“Bank” can mean the edge of a river or a financial institution. What surrounding instructions or landmarks are given?'

def guide(text):
    """Return only a strong topic match from the verified on-device manual."""
    if len(text)>220 or not re.match(r'^(?:how|where|what|which|can i|does|is there|tell me|show me|explain)\b',text,re.I):return
    if not re.search(r'\b(?:herizon|sidecar|mothership|adaptive performance|native search|voice control|gaming mode|package packs|offline manual|online research|keyboard shortcuts|workspaces|software center)\b',text,re.I):return
    if re.search(r'\b(?:my name|who|created|qwen|founder|gpu|call you|offline chat|creator|debian|xfce)\b',text,re.I):return
    from li.manual_qrag import retrieve,words,citation,verified
    keywords=words(text)-set('open enable change disable find switch turn using start options settings configure set adjust current safely works'.split())
    if not keywords:return
    for row in retrieve(text,top_k=4,max_chars=3500):
        overlap=keywords & words(row['heading']+' '+row['text'])
        if len(overlap)*3<len(keywords)*2 or not overlap.intersection(words(row['heading'])):continue
        if len(row['text'])<=1100 and verified():
            return row['text'].replace('**','')+'\nSource: '+citation(row)

def unsupported(query):
    """Keep unverified model completions out of high-consequence decisions."""
    t=query.casefold()
    if re.search(r'\b(?:choking|overdose|chest pain|poisoning|electric shock|gas leak|house fire|unconscious|not breathing)\b',t):
        return 'If someone may be in immediate danger, get to safety and contact local emergency services now. I cannot assess an emergency from chat.'
    if re.search(r'\b(?:is (?:parking|school|transit|admission)|today|tomorrow|holiday|public holiday|this weekend)\b',t) and re.search(r'\b(?:parking|school|open|closed|free|holiday|legal|allowed)\b',t):
        return 'That depends on the location, date and local rules. What place and date do you mean? Check the official local notice before relying on it.'
    if re.search(r'\b(?:battery|charger|charging|swelling|allergy|medication|dosage|symptoms?|medical|injury|wiring|mains voltage|electric panel|insulin|prescription|diagnose|invest my|legal advice)\b',t):
        return 'I cannot safely assess this from chat. Get advice from a qualified professional before acting.'
    if re.search(r'\b(?:send money|share credentials|share passwords|enter card details|unexpected payment|unexpected attachment)\b',t):
        return 'I cannot verify this request. Avoid sending money or private details and check through a trusted official channel.'
    if re.search(r'\b(?:format drive|run as root|factory reset|erase disk)\b',t):
        return 'I could not verify those steps in the installed guide. Try “Manual:” followed by the feature name, or describe the window and the exact message you see.'
