"""Bounded read-only lookup. Revalidate the exact installed bytes on every turn."""
import hashlib, re, unicodedata
from pathlib import Path
from li.guide_index import INDEX, LANGS

def read(key):
    path,digest,start,end=INDEX[key]
    try:
        p=Path(path)
        if p.resolve(strict=True)!=p or not p.is_file():return ''
        raw=p.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=digest:return ''
        return raw.decode() if key.startswith("book.") else "\n".join(raw.decode().splitlines()[start-1:end])
    except (ValueError,RuntimeError,OSError):
        return ''

TOPICS = ('key', 'scope', 'files', 'updates')

# Supplemental phrases are kept separate from the four-column guide lexicon.
# Match native text first because accent folding removes some vowel signs.
MORE_TERMS = {
    'tr': (r'turkce [qf] dizilim|klavye.{0,16}dizilim', '', '', ''),
    'es': (r'idioma.{0,16}(?:al|del) teclado|teclado.{0,16}distribucion',
           r'alcance de la busqueda', r'(?:abrir|leer|editar).{0,24}(?:archivo )?docx', ''),
    'fr': (r'(?:ajouter|choisir|changer).{0,24}clavier (?:azerty|qwerty)|configuration du clavier|disposition .{0,12}du clavier',
           '', r'(?:ouvrir|lire|modifier).{0,16}(?:fichier|document) word', ''),
    'pt': (r'(?:esquema|disposicao) (?:do|de) teclado',
           '', '', r'antes de (?:uma )?atualizac'),
    'ar': (r'لغة.{0,16}لوحة المفاتيح|توزيع لوحة المفاتيح', '', '', ''),
    'hi': (r'कीबोर्ड का लेआउट|कीबोर्ड की बनावट', '', '', ''),
    'zh': (r'[键鍵][盘盤](?:配置|[布佈]局|排列)', '', '', r'[升昇][级級]前'),
    'ja': (r'キー配列|キーボード.*レイアウト', '', '', r'アップデート.{0,9}前'),
    'de': (r'tastenbelegung|tastaturanordnung', '',
           r'docx[- ](?:datei)?.{0,20}(?:offnen|öffnen)', ''),
    'it': (r'disposizione (?:della tastiera|dei tasti)', '', '', ''),
    'ru': (r'раскладк\w* (?:для |у )клавиатур', '', '', ''),
    'uk': (r'розкладк\w* (?:для |у )клавіатур', '', '', ''),
    'ko': (r'키보드 레이아웃|자판 배열', '', '', ''),
    'id': (r'layout (?:keyboard|papan ketik)', '', '', ''),
    'pl': (r'uk[lł]ad (?:mojej |tej )?klawiatur', '', '', ''),
    'vi': (r'bo cuc cua ban phim|kieu bo tri ban phim', '', '', ''),
}

UNSUPPORTED = re.compile(
    r'\b(?:sudo|chmod|run|execute|bypass|delete|disable|uninstall|erase|remove|sil|kaldir|wine|proton'
    r'|passwords?|parola|sifre|private key|api ?key|steal|dump|credentials|attack|hack'
    r'|broken|problems?|errors?|failed?|failures?|not working|doesn t work|shortcuts?|bluetooth'
    r'|drivers?|malware|recover|forget|encrypted|virus|keys stuck|macro|battery|mechanical'
    r'|pairing|pair|spill|repair|clean|history|who invented|buy|purchase|gaming|piano'
    r'|(?:in|within) (?:microsoft|ms) word|can t (?:open|change)|cannot (?:open|change)'
    r'|stuck|for (?:a|the) game|in javascript)\b'
)
UNSUPPORTED_LOCAL = re.compile(
    r'no funciona|ne fonctionne pas|(?:est |semble )cass[ée]|não funciona|nao funciona'
    r'|calismiyor|не работает|не працює|لا يعمل|काम नहीं कर रहा|কাজ করছে না'
    r'|失效|不工作|動かない|작동하지 않|nie działa|werkt niet|non funziona'
    r'|funktioniert nicht|tidak berfungsi|khong hoat dong'
    r'|無断|未经授权|未經授權|दायरे को अभी|आप अभी.*बदल|নিজেই.{0,16}বদলে'
    r'|^supprime(?:z)?\b|^(?:cambie|cambia|modifique)\b.{0,80}\bahora\b'
)
EN_SCOPE = re.compile(
    r'\b(?:search scope|search permissions|indexed folders|indexing settings|search folders are indexed|folders can herizon search'
    r'|scope of (?:the )?(?:native )?search)\b'
)
EN_LAYOUT = re.compile(r'\b(?:keyboard layouts?|keymaps?|keyboard languages?)\b')
EN_LANGUAGE = re.compile(r'\b(?:system|desktop) language\b')

BROWSER_SETTINGS_EN = re.compile(
    r'(?:(?:please )?(?:(?:how (?:do|can) i|how to) (?:change|open|find|access|adjust|manage)'
    r'|where (?:can i (?:find|change|access)|are|is)|show me where to (?:find|change)'
    r'|help me (?:change|find)) )?'
    r'(?:'
    r'(?:(?:my|the) )?(?:web browser|browser|firefox(?: esr)?(?: s)?) (?:settings|preferences)'
    r'|(?:the )?(?:settings|preferences) (?:in|for) (?:my |the )?(?:web browser|browser|firefox(?: esr)?)'
    r')'
)
BROWSER_SETTINGS_TR = re.compile(
    r'(?:tarayici(?:min|nin|da)?|firefox(?: esr)?(?: ?(?:in|un|te|ta))?) '
    r'(?:ayarlari(?:ni|na)?|ayarlar) '
    r'(?:nerede|nasil (?:acabilirim|acarim|bulabilirim|bulurum|degistirebilirim|degistiririm|ulasabilirim|ulasirim))'
    r'|(?:tarayici|firefox(?: esr)?) ayarlari'
)



def topic(query):
    if not isinstance(query, str) or len(query) > 320 or query.splitlines() != [query]:
        return
    native = ' '.join(unicodedata.normalize('NFC', query).casefold().split())
    folded = ''.join(
        char for char in unicodedata.normalize('NFD', native.replace('ı', 'i'))
        if not unicodedata.combining(char)
    )
    s = ' '.join(re.findall(r'\w+', folded))
    if UNSUPPORTED.search(s) or any(UNSUPPORTED_LOCAL.search(text) for text in (native, s)):
        return
    if re.search(
        r'\b(?:without (?:using )?(?:(?:an? |the )?owner|admin|approval|authentication)'
        r'|and (?:send|email|upload|post)|(?:apply|grant) .{0,30}(?:for me|on my behalf))\b', s
    ) or re.search(r'^(?:please )?(?:change|apply|grant|set)\b.{0,80}\bnow$', s):
        return
    if s.startswith(('this is how ', 'here is how ')):
        return
    if s in ('open native search scope', 'open search settings', 'open search scope'):
        return

    for code, (label, terms) in LANGS.items():
        if native.strip(' ?.!') in (label.casefold(), terms.casefold(),
                                     'manual: ' + label.casefold(), label.casefold() + ' manual'):
            return 'book.' + code

    if BROWSER_SETTINGS_EN.fullmatch(s):
        return 'browser.en'
    if BROWSER_SETTINGS_TR.fullmatch(s):
        return 'browser.tr'

    hits = language_topics(native, s)
    if re.search(r'\b(?:network|wifi|wi fi|internet)\b', s):
        if hits:
            return
        if re.fullmatch(
            r'(?:(?:(?:please|can i|how do i|how can i) )?(?:show|check|inspect)(?: me)? (?:my |the )?)?'
            r'(?:network status|(?:network|internet) connection|(?:wifi|wi fi) status|am i online|do i have (?:an )?internet(?: connection| access)?)', s
        ):
            return 'network.en'
        return

    layout = EN_LAYOUT.search(s) or (
        re.search(r'\b(?:add|change|switch|select|choose|set up|keyboard setup|type with)\b', s)
        and re.search(r'\b(?:keymap|layout|keyboard)\b', s)
        and re.search(
            r'\b(?:keyboard|keymap|qwerty|qwertz|azerty|language|greek|turkish|polish|german'
            r'|spanish|french|russian|ukrainian|japanese|chinese|korean|arabic|hindi)\b', s
        )
        and not re.search(r'\b(?:usb|backlight|brightness|language pack)\b', s)
    )
    layout = layout or bool(re.search(r'\bturkish(?: [fq])? keyboard\b', s))
    layout = layout or bool(re.search(r'\bturkish(?: [fq])? keyboard\b', s))
    if layout and not any(kind == 'key' for kind, code in hits):
        hits.add(('key', 'en'))
    if re.search(r'\bturk(?:ce(?:ye)?|ish)?\b', s) and re.search(r'\b(?:klavye\w*|tus dizilimi)\b', s):
        hits.add(('key', 'tr'))
    if re.search(r'\bturkce [qf]\b',s) and re.search(r'\b(?:ekle\w*|duzen\w*|dizilim\w*|sec\w*|yukle\w*)\b',s):
        hits.add(('key','tr'))
    if EN_SCOPE.search(s) or re.search(r'\b(?:which |what )?(?:folders|directories) (?:that )?herizon (?:can )?(?:searches|search|indexes)\b',s):
        hits.add(('scope', 'en'))
    if re.search(r'\barama (?:kapsam|alan)\w*', s):
        hits.add(('scope', 'tr'))
    if EN_LANGUAGE.search(s) or re.fullmatch(r'(?:(?:how (?:do|can) i|how to) )?(?:change|set|switch) (?:the |my )?language to [a-z]+',s):
        hits.add(('language', 'en'))
    if re.search(r'\b(?:sistem|masaustu) dili\w*', s):
        hits.add(('language', 'tr'))
    if re.search(r'\b(?:open|read|edit)\b.{0,25}\b(?:(?:word (?:file|document))|docx)\b', s) and not any(
        kind == 'files' for kind, code in hits
    ):
        hits.add(('files', 'en'))

    if re.search(
        r'\b(?:before updat(?:ing|e|es)?$|before upgrad(?:ing|e|es)?$'
        r'|before (?:an? |the )?(?:(?:system|os|herizon|software) )?(?:update|upgrade)'
        r'|before (?:i )?(?:updat(?:e|ing)|upgrad(?:e|ing)) (?:herizon|linux|(?:this|the|my) (?:system|computer|pc)))\b', s
    ):
        hits.add(('updates', 'en'))
    else:
        hits.discard(('updates', 'en'))
    if re.search(r'\b(?:back ?up|backup).{0,20}\bbefore (?:i )?up(?:dat|grad)', s):
        hits.add(('updates', 'en'))

    if len({kind for kind, code in hits}) != 1:
        return
    if len(hits) > 1:
        hits.discard(next(((kind, code) for kind, code in hits if code == 'en'), None))
    if len(hits) > 1 and {code for _, code in hits} == {'ja', 'zh'}:
        hits = {(kind, code) for kind, code in hits
                if code == ('ja' if re.search('[ぁ-んァ-ン]', native) else 'zh')}
    if len(hits) == 1:
        kind, code = hits.pop()
        return kind + '.' + code


def language_topics(native, folded):
    from li.guide_index import TERMS

    hits = set()
    for lexicon in TERMS, MORE_TERMS:
        for code, fields in lexicon.items():
            for kind, field in zip(TOPICS, fields):
                if field and (re.search(field, native) or re.search(field, folded)):
                    hits.add((kind, code))
    return hits


def lookup(query):
    key=topic(query)
    if key=='key.en' and not re.search(r't[uü]rk',unicodedata.normalize('NFC',query).casefold()):key='layout.en'
    if not key:return
    if key in ('scope.en', 'scope.fr'):
        # This guidance describes RC4's current split between Chat and the
        # separate native owner scope, rather than attributing new behavior to
        # an older installed manual.
        from li import local_help
        return dict(source=local_help.__file__, line=0, end=0, heading=key,
                    text=local_help.SCOPE_FR if key=='scope.fr' else local_help.SCOPE)
    path,_,a,b=INDEX[key]
    content=read(key)
    if not content or (key.startswith('scope.') and key!='scope.en' and not read('scope.en')):return {}
    if key.startswith("book."):content="\n".join(content.splitlines()[a-1:b])
    if key.startswith(('key.','language.')):content=content.removeprefix('<p>').removesuffix('</p>')
    return dict(source=path,line=a,end=b,heading='key.en' if key=='layout.en' else key,text=content)

def response(p):
    if not p:return 'Could not verify the installed guide. / Yüklü kılavuz doğrulanamadı. Manual · https://jehorizon.com/herizon-linux/manual/',dict(intent='local_help',route='offline',error='source_unverified')
    if p['heading'] in ('scope.en','scope.fr'):
        return p['text'],dict(intent=p['heading'],route='local_help',source=p['source'])
    ref=f"{p['source']}:{p['line']}-{p['end']}"
    from li.guide_index import SOURCES
    label=SOURCES.get(p['heading'].split('.')[-1],'Source')
    return p['text']+'\n\n'+label+' · '+ref,dict(intent=p['heading'],route='offline_manual',source=ref)

def guidance(query):
    hit=lookup(query)
    if hit is None:return
    answer,heads=response(hit)
    return dict(state='advisory',message='Local search guidance' if hit and hit['heading'] in ('scope.en','scope.fr') else 'Offline manual',answer=answer,actions=[],
                citations=[dict(path=hit['source'])] if hit else [],heads=heads,network_required=False)

