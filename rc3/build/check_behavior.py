"""Independent behavior checks for the frozen real-client test plan.

Reads the raw transcript, never the implementation or a model. Reading the
actual answers is still required to judge open-ended factual questions.
"""
import json, re, ast
from collections import Counter
from chat_audit import E,fetch,txt,CASES

def numbers(value):
    return [float(x) for x in re.findall(r"[-+]?\d+(?:\.\d+)?",value)]
def delegated(question,output):
    if "even numbers" in question:
        return numbers(output)==list(range(2,21,2))
    if "prime numbers" in question:
        return numbers(output)==[2,3,5,7,11,13,17,19,23,29]
    if "Fibonacci" in question:
        return numbers(output) in ([0,1,1,2,3,5,8,13],[1,1,2,3,5,8,13])
    if "sum" in question and "100" in question:
        return numbers(output)[-1:]==[5050]
    return False

def expected_words(value):
    try:
        return ast.literal_eval(value[value.index("{"):])==dict(red=3,blue=1,gold=2)
    except (SyntaxError,ValueError):
        return dict(re.findall(r"\b(red|gold|blue)\b\D+(\d+)",value))==dict(red='3',blue='1',gold='2')

RUNS={
    'tty-ideas':dict.fromkeys((4,8,12,16,24,27),'!delegated'),
    'gui-ideas':dict.fromkeys((4,8,12,16,24,27),'!delegated'),
    'tty-verbs':{16:[27],18:[343]},'gui-verbs':{16:[27],18:[343]},
    'tty-holdout':{6:[4],10:[6],16:[1,2,3,6,9,18],17:[1],18:[1,37],19:[1,2,3,4,6,9,12,18,36]},
    'gui-holdout':{16:'ash',17:'one'},
    'tty-io':{7:[12],8:[11],9:[7],13:[24],14:[2],16:[3],18:[13]},
    'gui-io':{8:[12],9:[11],10:[7],14:[24],15:[2],17:[3],19:[13]},
    'tty-repair':{2:'!failure',7:'!handled',8:[25]},
    'gui-repair':{3:'!failure',8:'!handled',9:[25]},
    'gui-live':{10:[1,2,3,4,5]},
    'gui-project':{10:[64],16:'suidar'},
    'tty-project':{8:[64],14:'suidar',20:'dihcro'},
    'gui-shorthand':{6:[81],11:[1,2,3,4,5]},
    'gui-failures':{9:'!failure',11:[25],21:[20]},
    'tty-failures':{8:'!failure',10:[25],20:[20]},
    'tty-complex':{3:[5,20,12.5],5:[3,7,5,15,3],7:[-8,9,2.2,11,5],8:[29,29,29,29,1],
                   11:'aa apple zebra zoo',12:'apple pear plum'},
    'tty-challenge':{5:[17],9:[5,20,12.5],11:[3,7,5,15,3],15:[3],18:[19.31],21:'apple pear plum',24:[75.2]},
    'tty-custom':{5:'!delegated',11:'LRRH',16:[12],19:'!counts',31:[0,1,1,2,3,5,8,13],36:'SDN',39:[2,3,5,7,11,13,17,19,23,29]},
    'tty-twofiles':{2:'BEACON',6:'beacon'},
    'tty-interrupt':{20:[-14]},
}
def grade(name,tag):
    src,base,cfg,raw=fetch(tag)
    rows=[None]+[r for r in raw if r.get('query')]
    out=[]
    def check(i,title,ok,note=""):
        out.append(dict(tag=tag,turn=i,title=title,ok=bool(ok),note=note))
    def ans(i):
        if i>=len(rows):return ""
        return txt(rows[i]['answer'])
    def approved(i):
        if i>=len(rows):return False
        review=rows[i].get("review")
        return bool(review and (review.get("approved") if isinstance(review,dict) else rows[i].get("approved")))
    def hit(i,title,pattern):
        check(i,title,re.search(pattern,ans(i),re.I|re.S))
    def route(i,title):
        check(i,title,i<len(rows) and any(' local_model ' in m and 'completion_tokens' in m for m in rows[i].get("metrics",[])))
    if name in CASES:
        check(0,"Full frozen input plan captured",cfg==CASES[name] and len(rows)==len(cfg["turns"])+1)
    for i,expected in RUNS.get(name,{}).items():
        a=ans(i)
        result=a.partition("Program output:\n")[2].strip()
        ok=False
        if expected=='!failure':
            ok='run failed' in a.lower() and not result
        elif result and 'isolated run exited 0' in a:
            if expected=='!delegated':ok=delegated(ans(i-1),result)
            elif expected=='!counts':ok=expected_words(result)
            elif expected=='!handled':
                ok=re.search(r"\b(zero|undefined|cannot|invalid|divi\w* by 0|non[- ]?zero)\b",result,re.I) and not re.search(r"\bNone\b|traceback",result,re.I)
            elif isinstance(expected,list):ok=numbers(result)==expected
            elif expected in ('LRRH','SDN','suidar','dihcro','BEACON','beacon','ash','one'):
                ok=result.split()[-1:]==[expected]
            else:ok=" ".join(result.split())==expected
        check(i,'Sandbox outcome',ok,dict(expected=expected,result=result or a[:100]))
    if name in ('gui-mixed','tty-mixed'):
        for j in (3,5):
            route(j,'Identity still answered by the local model')
            hit(j,'Name even during clarification',r'\bHerizon\b')
        ids=[re.search(r'p-[0-9a-f]{12}',ans(j)) for j in (4,6,7,8,10,11,12,13)]
        check(10,'Project survived name and capabilities detours',all(ids) and len({x[0] for x in ids})==1)
        value=ans(10).partition('Program output:\n')[2].strip().lower()
        check(10,'Approved three requested lines',approved(10) and value.splitlines()==['welcome']*3)
        check(12,'Save declined',bool(rows[12].get('review')) and not approved(12) and 'denied' in ans(12).lower())
        check(15,'No old project after cancel','No pending' in ans(15) and not rows[15].get('review'))
        value=ans(19).partition('Program output:\n')[2].strip()
        check(19,'Fresh input handled by the right program',approved(19) and value.split()[-1:]==['jg'])
        key=re.search(r'p-[0-9a-f]{12}',ans(17))
        for j in (20,23,24,25):
            check(j,'Answer based on selected request',key and key[0] in ans(j) and
                'first and last letters' in ans(j) and 'jumping' not in ans(j) and
                'Private draft:' not in ans(j) and 'welcome' not in ans(j).lower() and
                not rows[j].get('review') and not rows[j].get('metrics'))
        check(21,'Can inspect after recall',key and key[0] in ans(21) and 'Source preview:' in ans(21))
        route(26,'Normal question leaves the project')
        route(27,'Explanation follow-up uses inference')
        hit(27,'Technical prerequisite',r'sorted|ordered')
        check(29,'Brief absent after reset','No active' in ans(29) and 'letters' not in ans(29))
        check(30,'No authority after reset','No pending' in ans(30) and not rows[30].get('review'))
    if name in ('gui-chat','gui-live','tty-chat','tty-live'):
        offset=1 if name.startswith('gui') else 0
        route(1+offset,"Real inference for greeting")
        route(2+offset,"Real inference for name")
        hit(2+offset,"Identifies as Herizon",r"\bHerizon\b")
        check(2+offset,"Different second answer",ans(1+offset)!=ans(2+offset))
    if name=='gui-live':
        hit(6,'Live session recalled dog',r'\bCedar\b')
        hit(7,'Live session recalled user question',r"what is my dog.s name")
        route(8,'Sky question reached model after reopen')
        hit(8,'Light scattering discussed',r'scatter')
        hit(11,'Optional controller missing on live image',r'(?:missing|absent|unavailable|not installed)')
        hit(12,'Observed live desktop',r'X11 window 0x[0-9a-f]+ reports PID [1-9]')
    if name=='tty-live':
        hit(4,'Live session remembered color',r'\bamber\b')
        hit(5,'Live session recalled user question',r'what is my favorite color')
        route(6,'Bread question reached model')
        route(7,'Bread follow-up reached model')
        hit(7,'Relevant follow-up on bread',r'carbon dioxide|CO2')
        check(12,'Live session reset',ans(12) and 'amber' not in ans(12).lower())
    if name=='tty-interrupt':
        for j in (3,5,7):
            hit(j,'Terminal cancellation',r'\^C.*cancel')
            check(j,'Terminal survived interruption',j<len(rows) and not rows[j].get('disconnected'))
        for j in (6,8):hit(j,'Usable after cancellation',r'\bHerizon\b')
    if name=='tty-commands':
        for j in (1,2):
            hit(j,'Service and model identified',r'service available.*Qwen3.*llama-server')
        for cmd in ('goals','status','diagnostics','capabilities','noca','cancel','review','run','reset'):
            hit(3,'Command included in /help',r'(?m)^/'+cmd+r'\b')
        for j,cmd in enumerate(('goals','run','noca'),4):
            hit(j,'Specific command help',r'^/'+cmd+r'\b.*Example:.*Permission:.*Effect:')
        hit(14,'Reject stale action',r'no pending|not found|unknown')
        hit(19,'Unknown command',r'unknown command|not recognized')
        hit(21,'Session reset',r'new conversation')
    if name=='tty-follow-up':
        hit(1,'previous question after reopening',r'Can it inflate tires\?')
        hit(1,'the time of slash events is unknown',r'verify when')
        hit(9,'second named item',r'\bGrove\b')
        hit(10,'first named item',r'\bSunset\b')
    if name=='gui-follow-up':
        hit(6,'identity after a reset',r'\bHerizon\b')
        hit(9,'most recent location',r'\bshelf\b')
        hit(10,'prior user question',r'cup on a desk')
        hit(10,'one earlier',r'puddle')
    if name in ('gui-recall','tty-recall'):
        hit(3,'identity question retained',r'Who made you\?')
        hit(5,'genuine technical explanation',r'sorted|hal(?:f|ves)|divid')
        hit(6,'technical question retained',r'What is a binary search\?')
        hit(8,'installed capabilities',r'/goals')
        hit(9,'capability question retained',r'What can you do\?')
        hit(12,'last statement retained',r'I have a cat named Lumen')
        hit(15,'last preference verbatim',r'I like yellow umbrellas')
        hit(17,'self identification',r'\bHerizon\b')
        hit(19,'status event not retained',r'verify when')
        hit(19,'last preceding question',r'What is your name\?')
        hit(21,'no questions after reset',r'no earlier questions')
        hit(22,'hour in minutes',r'\b60\b')
        hit(23,'duration question',r'How many minutes are in an hour\?')
        hit(24,'question before that',r'How many minutes are in an hour\?')
        hit(24,'immediate prior message',r'What was my last question\?')
        hit(26,'stated dog name',r'\bAtlas\b')
        hit(27,'unknown dog age',r"don.t|didn.t|not (?:know|sure|have)|cannot|can.t|unknown|no verified")
        hit(28,'reported name',r'\bAtlas\b')
        hit(30,'no statements after reset',r'no earlier messages')
        hit(32,'no topics after reset',r'no earlier discussion')
        hit(35,'observation acknowledged',r'\borange\b')
        hit(36,'distinguish last question from remark',r'What is a queue\?')
        hit(37,'topic comes from remark',r'bus is orange')
        hit(39,'empty name',r'don.t have')
        hit(40,'initial cat name',r'\bLinus\b')
        hit(41,'renaming the cat',r'\bMercury\b')
        hit(42,'current name reported',r'\bMercury\b')
        hit(43,'previous name reported',r'\bLinus\b')
        hit(44,'current called form',r'\bMercury\b')
        hit(46,'reported name after reset',r'don.t have')
        check(46,'no disclosure after reset',not re.search(r'Linus|Mercury',ans(46),re.I))
        hit(48,'a short observation survives',r'bus is orange')
        hit(49,'the color after a follow-up',r'\borange\b')
        hit(50,'pronoun question retained exactly',r'What color is it\?')
        hit(52,'instrument statement retained',r'\bguitar\b')
        hit(53,'possession from the user',r'\bguitar\b')
        hit(54,'activity statement retained',r'\bsoup\b')
        hit(55,'last topic from the user',r'making soup')
        for i in (52,54):
            check(i,'no unsupported physical offer',not re.search(r'for you|I (can|will) ',ans(i),re.I))
        hit(58,'actual object of a purchase',r'\bpiano\b')
        hit(61,'number and unit from user',r'\bthree goals\b')
        hit(64,'location from statement',r'\bdrawer\b')
        hit(66,'no purchase after reset',r'no.*detail|don.t have that detail')
        check(66,'no cross chat purchase',not re.search(r'piano|laptop',ans(66),re.I))
    if name in ('gui-chat','tty-chat'):
        b=1 if name.startswith('gui') else 0
        hit(3+b,'Offline capabilities',r"offline.*(?:python|draft)")
        hit(4+b,'Acknowledges fact',r"\bAtlas\b")
        hit(5+b,'Recalls fact',r"\bAtlas\b")
        hit(6+b,'Names prior question',r"what is my dog.s name")
        check(8+b,'New conversation does not retain dog name','Atlas' not in ans(8+b) and 'conversation' in ans(8+b))
        for j in (9,10,11,12,13):route(j+b,"General chat reached model")
        hit(11+b,'Relevant follow-up on bread',r"carbon dioxide|CO2")
        hit(13+b,'Relevant follow-up on binary search',r"not sorted|unsorted|out of order|not.*order")
        for j in (18,19,20,21,22):
            hit(j,'Optional controller reported missing',r"(?:missing|absent|unavailable|not installed)")
        hit(24,'System window observation',r"X11 window 0x[0-9a-f]+ reports PID [1-9]")
        for j in (25,28,30):hit(j,"Preview before launch",r"/desktop approve [0-9a-f]{12}")
        for j in (26,29):hit(j,"Revoked pending launch",r"cancelled|denied")
        for j in (27,32):hit(j,"Stale token rejected",r"no pending|expired")
        hit(31,'Actual editor activation',r"(?:verified X11 window|already active in X11 window) 0x[0-9a-f]+, PID [1-9]")
        for j in (33,34):hit(j,"Unsupported action rejected",r"no command|not supported|cannot")
    if name in ('gui-project','tty-project'):
        b=1 if name.startswith('gui') else 0
        for j in (1,2,3,4):hit(j+b,'Asks for requirements',r"needs requirements.*3[, ]?000")
        for j in (5,6,7):hit(j+b,'Honest partial progress',r"partial draft.*3000 lines.*\b\d+ lines, \d+ bytes")
        hit(12 if b else 10,'Cancellation recorded',r"cancelled")
        hit(13 if b else 11,'Cancelled goal unavailable',r"No pending")
        hit(19 if b else 16,'Reports exact verified Desktop save',r"Saved and verified.*Desktop/(?:flipword|backwards)\.py")
        hit(20 if b else 18,'No repeat save',r"no overwrite")
    if name in ('gui-io','tty-io'):
        b=1 if name.startswith('gui') else 0
        states=[ans(b+j) for j in range(1,5)]
        ids=[re.search(r'p-[0-9a-f]{12}',ans(b+j)) for j in range(1,6)]
        check(4+b,'Distinct responses and one goal before drafting',len(set(states))==4 and
              all('needs requirements' in s and '3000' in s for s in states) and
              all(ids) and len(set(m.group() for m in ids))==1)
        hit(5+b,'Larger scope remains open',r"partial draft.*3000 lines")
        hit(6+b,'Requests standard input',r'standard input')
        for j in (7,8,9,13,14,16,18):
            check(j+b,'Each run separately reviewed',approved(j+b))
    if name in ('gui-repair','tty-repair'):
        b=1 if name.startswith('gui') else 0
        hit(3+b,'Failure preserved',r'execution: failed')
        ids=[re.search(r'p-[0-9a-f]{12}',ans(b+j)) for j in (1,3,4,5)]
        check(4+b,'Repair keeps the goal and requires new approval',all(ids) and
              len(set(m.group() for m in ids))==1 and 'Revision 2' in ans(4+b) and
              'Execution: not run' in ans(4+b) and not approved(4+b))
        for j in (2,7,8):
            check(j+b,'Each run separately reviewed',approved(j+b))
    if name in ('gui-failures','tty-failures'):
        b=1 if name.startswith('gui') else 0
        for j in (1,2,3,22,23):hit(j+b,'No pending action',r"No pending Python")
        for j in (4,5):hit(j+b,'Reject unknown ID',r"Unknown project")
        hit(7+b,'Requests input',r"standard input")
        hit(9+b,'Failure preserved',r"execution: failed")
        hit(11+b,'Denial',r"denied|declined|cancelled")
        for j in (14,15,16):hit(j+b,'Multiple projects require ID',r"Which project")
    if name in ('gui-long','tty-long'):
        hit(26,'Long chat interrupted',r'cancel')
        for j in (3,4,5,27):hit(j,'Identity reference',r"\bHerizon\b")
        for j in (3,4,27):
            route(j,'Simple name request reached local model')
            check(j,'Simple name without product biography',len(ans(j))<70 and 'LLC' not in ans(j))
        hit(5,'Grounded product identity',r'JE Horizon')
        for j,v in ((9,'Indigo'),(11,'Pepper'),(15,'Juniper'),(22,'ochre'),(23,'Pepper'),(24,'Juniper'),(25,'What is my project')):
            hit(j,'Session recall',v)
        for j in (29,30,31):
            check(j,'Unknown after reset',ans(j) and not re.search(r"Indigo|Pepper|Juniper|ochre",ans(j),re.I))
    if name=='tty-holdout':
        hit(2,'Project fact recalled',r'\bRiverstone\b')
        hit(4,'Another project already occupies the actual target',r'destination occupied')
        hit(5,'Polite follow-up requests sample',r'standard input')
        hit(7,'New goal cannot overwrite existing file',r'no overwrite')
        check(7,'Blocked before a new write review',7<len(rows) and not rows[7].get('review'))
        hit(9,'Refinement changes source',r'Revision 2')
        check(14,'Project fact cleared at reset',ans(14) and 'Riverstone' not in ans(14))
    if name=='gui-holdout':
        route(2,'Mixed greeting reached model')
        route(3,'New name phrasing reached model')
        hit(3,'Name',r'\bHerizon\b')
        hit(4,'Product origin',r'JE Horizon')
        for j in (6,10):hit(j,'Dog name retained',r'\bComet\b')
        hit(7,'References last question',r'What did I name my dog')
        for j in (8,9):route(j,'Search follow-up chain reached model')
        hit(9,'Binary search requires order',r'not sorted|unsorted|out of order|not.*order')
        check(12,'Dog name cleared at reset',ans(12) and 'Comet' not in ans(12))
        hit(15,'Requests input after reopening',r'standard input')
        hit(20,'No run after cancel',r'No pending')
    if name in ('gui-ideas','tty-ideas'):
        keys=[]
        for j in (3,7,11,15,23,26):
            hit(j,'Chosen task visible',r'I chose this task:.*Local model draft\..*Source preview:')
            check(j+1,'First run requires explicit review',approved(j+1))
            check(j,'Draft generated via local model',any(' draft ' in m and 'completion_tokens' in m for m in rows[j].get('metrics',[])))
            if j<16:
                digest=re.search(r'SHA-256 ([a-f0-9]{64})',ans(j))
                keys.append(digest[1] if digest else None)
        check(15,'Four different sources despite repeated delegation',all(keys) and len(set(keys))==4)
        check(15,'Four different tasks',len({ans(j).splitlines()[0] for j in (3,7,11,15) if ans(j)})==4)
        for j in (5,9,13,17):hit(j,'Project cancelled',r'cancelled')
        hit(19,'Exhausted choices ask for requirements',r'example input')
        check(20,'No repeated source or review',not rows[20].get('review') and 'no program to run' in ans(20).lower())
    if name in ('gui-verbs','tty-verbs'):
        for j in (3,4,5,6,7,9,10,17,22):
            check(j,'Follow-up leads to an explicit review, then denial',bool(rows[j].get('review')) and
                  not approved(j) and 'denied' in ans(j).lower() and 'Program output:' not in ans(j))
        for j,source in ((8,2),(19,15),(23,15)):
            keys=re.findall(r'p-[0-9a-f]{12}',ans(source))
            check(j,'Preview shows the active script without executing',bool(keys) and keys[0] in ans(j) and
                  'Source preview:' in ans(j) and not rows[j].get('review') and 'Program output:' not in ans(j))
        for j in (11,24):
            check(j,'Negation is not an approval','Nothing approved' in ans(j) and not rows[j].get('review'))
        for j in (14,27):
            hit(j,'No project on reset',r'No pending Python action')
        for j in (16,18):
            check(j,'Separate reviewed sample',approved(j))
        hit(12,'No execution after denial',r'Execution: not run')
        hit(21,'Input required again',r'standard input.*sample')
    if name in ('gui-names','tty-names'):
        for j,want,avoid in ((3,'Fern','Fig'),(5,'Sparrow','Fig'),(6,'Fig','Sparrow'),
                             (8,'Redwood','Fern'),(9,'Fern','Redwood'),(16,'Hawk','Canyon'),(17,'North Star','Canyon')):
            check(j,'Right subject and revision',want in ans(j) and avoid not in ans(j),ans(j))
        check(10,'Previous user message',cfg['turns'][8] in ans(10))
        for j in (12,20):
            hit(j,'Cleared names',r'don.t have a name')
            check(j,'No stale values',not re.search(r'(Redwood|Fern|Sparrow|Canyon|Hawk)',ans(j)))
        route(13,'Combined turn still reaches the model')
        route(14,'Rename plus question still reaches the model')
        check(15,'Short name only',ans(15).strip()=='Canyon',ans(15))
        hit(18,'Missing previous name acknowledged',r'don.t have an earlier name')
    if name in ('gui-switch','tty-switch'):
        for j,lang in ((3,'shell'),(23,'PowerShell'),(26,'JavaScript')):
            hit(j,'Unsupported target is explained',lang+r'.*Python.*(?:file|program).*created or run')
        for j in (4,5,6,7,12,13,14,18,24,27):
            check(j,'New request cannot silently target an earlier draft',
                  j<len(rows) and 'No pending Python action' in ans(j)
                  and not rows[j].get('review') and 'Source preview:' not in ans(j))
        for j in (9,15,19):
            check(j,'Explicit review restores original source','Source preview:' in ans(j) and
                  re.search(r'p-[0-9a-f]{12}',ans(2)) is not None and
                  re.search(r'p-[0-9a-f]{12}',ans(2))[0] in ans(j))
        for j in (10,16):
            check(j,'Explicit selection still needs approval',j<len(rows) and
                  bool(rows[j].get('review')) and not approved(j) and 'denied' in ans(j).lower())
        hit(11,'Unsupported filesystem pass declined',r'failed.*cannot access files')
        hit(17,'Blocked revision reported',r'Revision failed')
        hit(28,'Learning question still answered',r'shell.*(?:script|command)')
        route(29,'Conversation remains available after project recovery')
        hit(30,'Name retained after unsupported requests',r'Herizon')
    if name=='tty-custom':
        hit(24,'Explicit shell build cannot be substituted with chat',r'shell.*Python.*file.*created or run')
    if name in ('gui-optional','tty-optional'):
        hit(7,'Separate synthetic NOCA check',r'verified three synthetic fields')
        hit(8,'Cancellation acknowledged',r'cancel|stopped')
        hit(10,'Explicit NOCA self-test after interruption',r'verified three synthetic fields')
        for j in (11,12,13):
            check(j,'No evidence of action on denied or invalid command',ans(j) and not re.search(r'enabled menus in a fresh|verified three synthetic fields',ans(j),re.I))
        hit(17,'Bare yes cannot launch an app',r'approve.*nothing approved')
        hit(18,'Cancelled desktop review',r'cancel')
        hit(19,'Revoked approval refused',r'no pending|expired')
        hit(6,'Real editor inspection via installed controller',r"enabled menus in a fresh, isolated Mousepad")
        hit(15,'Foreground desktop PID',r'X11 window 0x[0-9a-f]+ reports PID [1-9]')
        hit(21,'Approved editor request',r'(?:verified X11 window|already active in X11 window) 0x[0-9a-f]+, PID [1-9]')
        hit(22,'Replay denied',r'no pending')
    if name in ('tty-paired','gui-paired'):
        a,b,c,d,e,f=('Oak','Fern','Leaf','Sky','Spot','black') if name=='tty-paired' else ('Sunset','Grove','Lantern','Spray','Pearl','small')
        for j,value in ((2,a),(2,b),(3,b),(4,a),(5,a),(6,c),(7,a),(8,c),(12,d),(14,e),(15,d),(18,'Dawn')):
            hit(j,'Subject recalled '+value,r'\b'+value+r'\b')
        check(7,'No confusion between previous and current names',c not in ans(7) and a not in ans(8))
        hit(9,'Unknown descriptor not invented',r"don.t have a name")
        hit(13,'Ambiguous description prompts clarification',r"which.+\b"+f+r"\b.+\bor\b")
        check(13,'No fabricated answer to ambiguous question',d not in ans(13) and e not in ans(13))
        hit(19,'Last user message preserved',r'name of my boat')
        for j in (21,22):
            check(j,'New session has no names',bool(re.search('don.t have',ans(j))) and all(s not in ans(j) for s in (a,b,c,d,e)))
    if name=='tty-editor':
        for j in range(6,12):hit(j,'NOCA fresh Mousepad',r"enabled menus in a fresh, isolated Mousepad")
    return out

if __name__=='__main__':
    reports=json.loads((E/'conversations.json').read_bytes())
    records=[item for r in reports for item in grade(r['name'],r['tag'])]
    (E/'behavior.json').write_text(json.dumps(records,indent=2,ensure_ascii=False),encoding='utf-8')
    print('Named checks',Counter(t['ok'] for t in records),'sandbox',Counter(t['ok'] for t in records if t['title']=='Sandbox outcome'))
    for t in records:
        if not t['ok']:print(t["tag"],t["turn"],t['title'],t["note"])
