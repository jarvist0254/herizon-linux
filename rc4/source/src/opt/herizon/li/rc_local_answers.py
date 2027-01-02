"""Bounded local answers for machine facts and simple bilingual explanations.

No network, shell, privilege, user-file search, or persistent state.  Call
``answer`` after the chat safety/pause gates and before legacy canned facts.
Unrecognized or compound requests return None to the normal chat route.
"""
from __future__ import annotations

from datetime import date as _date
import os
from pathlib import Path
import re
import shlex
import unicodedata

_LIMIT = 65536
_GIB = 1024 ** 3
_LOCAL_FS = frozenset(('ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'f2fs',
                       'vfat', 'exfat', 'ntfs3', 'overlay', 'tmpfs',
                       'ramfs', 'squashfs', 'aufs', 'iso9660', 'udf'))


def _fold(value):
    value = unicodedata.normalize('NFKD', value.casefold().replace('’', "'"))
    return ''.join(c for c in value if not unicodedata.combining(c))


def _read(path, limit=_LIMIT):
    with open(path, 'r', encoding='utf-8', errors='replace') as handle:
        value = handle.read(limit + 1)
    if len(value) > limit:
        raise OSError('source exceeds read limit')
    return value


_OTHER_LANGUAGES = frozenset((
    'spanish espanol espagnol german deutsch allemand italian italien italiano '
    'portuguese portugais portugues arabic arabe chinese chinois japanese japonais '
    'korean coreen hindi russian russe dutch neerlandais swahili greek grec '
    'vietnamese vietnamien indonesian indonesien turkish turc polish polonais '
    'ukrainian ukrainien bengali hebrew hebreu danish danois swedish suedois '
    'norwegian norvegien norsk finnish finnois suomi czech tcheque slovenian hungarian '
    'hongrois icelandic islandais romanian roumain basque catalan croatian slovak estonian '
    'serbian latvian lithuanian farsi persian persan malay tagalog urdu thai welsh latin '
    'mandarin cantonese punjabi gujarati tamil esperanto klingon gaelic irish gaulois'
).split())
_NOT_LANGUAGE = frozenset((
    'english anglais french francais one two three four five un une deux trois quatre cinq '
    'a an the my our your this that use total storage memory ram computer system '
    'disque stockage memoire ordinateur systeme pratique practice '
    'gb gib go gio mb mib mo mio tb tib to tio bytes octets brief briefly detail details '
    'depth bref ligne linux debian plain simple simpler layman everyday '
    'france theory real short straightforward'.split()))


def _other_language(q):
    # Cognates such as libre, resume and explique cannot identify French alone.
    if re.search(r'\b(?:por favor|cuanto|cuanta|cuantos|cuantas|espacio|hay|'
                 r'que es|como se|per favore|che cos|spazio|quanto)\b', q):
        return True
    for match in re.finditer(r'\b(?:in|en)\s+([^\W\d_]+)\b', q):
        token = match[1]
        if token in _OTHER_LANGUAGES or any(c.isalpha() and not c.isascii() for c in token):
            return True
        rest = q[match.end():]
        if token not in _NOT_LANGUAGE and re.match(
                r'(?:\s+language)?(?:\s+please)?(?:[?.!,]*$|[,;:]|\s+(?:what|in|en|using|with|avec|pour)\b)', rest):
            return True
    return False


def language(text):
    """Return en, fr, or other when no confident supported language is known."""
    q = _fold(text)
    if _other_language(q):
        return 'other'
    preferred = []
    excluded = set()
    for match in re.finditer(r'\b(?:in|en)\s+(english|anglais|french|francais)\b', q):
        code = 'fr' if match[1] in ('french', 'francais') else 'en'
        prefix = q[:match.start()].rstrip()
        if re.search(r"\b(?:not|never|don't|pas|jamais|sans)(?:\s+(?:answer|reply|respond|write|"
                     r"reponds|repondre|ecrire|parler|me|moi)){0,3}$", prefix):
            excluded.add(code)
        else:
            preferred.append(code)
    if preferred:
        return preferred[-1] if preferred[-1] not in excluded else 'other'
    if excluded:
        remaining = {'en', 'fr'} - excluded
        return next(iter(remaining)) if remaining else 'other'
    if re.search(r'\b(?:what|which|how|explain|explanation|describe|define|please|write|draft|'
                 r'show|check|tell|give|summarize|summarise|is|are|am i|do|does|can|could|would|compose|confirm)\b', q):
        return 'en'
    if re.search(
        r"\b(?:redige(?:z|r)?|ecris|decris|definis|quel(?:le)?s?|combien|bonjour|reponds|"
        r"est-ce|suis-je|puis-je|montre|affiche|verifie|verifier|indique|connaitre|"
        r"ordinateur|memoire|facture|disque|demain|connecte(?:e|s|es)?|reseau|noyau|"
        r"stockage|en ligne|hors ligne|peut-il|peut-elle|peux-tu|pouvez-vous|pourrais-tu|"
        r"comment (?:savoir|verifier)|peut acceder|c'est quoi)\b", q):
        return 'fr'
    if (re.search(r'\b(?:explique(?:z|r)?|explication|donne|resume|libre|disponible|espace|systeme)\b', q)
            and re.search(r'\b(?:le|la|les|du|des|mon|mes|dans|est|un|une|deux|trois|quatre|cinq|ceci)\b', q)):
        return 'fr'
    if re.search(r'^\s*(?:kindly(?:\s+|\s*,\s*))?(?:report|read|display|list)\b.*'
                 r'\b(?:disk|drive|ram|memory|network|space|linux)\b', q):
        return 'en'
    return 'other'


def sentence_count(text):
    """Return an explicitly requested count from one to five, or None."""
    q = _fold(text)
    if re.search(r"\b(?:not|never|don't|pas|jamais|sans)\s+(?:(?:in|en)\s+)?(?:\w+[- ]+){1,3}(?:sentences?|phrases?)\b", q):
        return None
    match = re.search(r'\b(one|single|two|three|four|five|un|une|deux|trois|quatre|cinq|[1-5])'
                      r'[- ]+(?:(?:single|short|simple|brief|seul|seule|courtes?|simples?|breves?)\s+)*'
                      r'(?:sentences?|phrases?)\b', q)
    if not match:
        return None
    word = match[1]
    return int(word) if word.isdigit() else {
        'one': 1, 'single': 1, 'un': 1, 'une': 1, 'two': 2, 'deux': 2,
        'three': 3, 'trois': 3, 'four': 4, 'quatre': 4,
        'five': 5, 'cinq': 5}[word]


def prompt_guidance(text):
    """Optional formatting guidance; avoid imposing English on other languages."""
    count = sentence_count(text)
    folded = _fold(text)
    explicit = re.search(r'\b(?:in|en)\s+(?:english|anglais|french|francais)\b', folded)
    instructions = []
    if language(text) != 'other' and (explicit or language(text) == 'fr'):
        instructions.append('Answer in French.' if language(text) == 'fr' else 'Answer in English.')
    if count:
        instructions.append(f'Use exactly {count} complete sentences.')
    return ' '.join(instructions)


def generation_context(query, system):
    """Supply general writing and computer literacy guidance to either model path."""
    q = _fold(query)
    guidance = []
    drafting = re.search(r'\b(?:write|draft|compose|redige|ecris|prepare)\b', q)
    if drafting and re.search(r'\b(?:e-?mail|letter|courriel|lettre)\b', q):
        guidance.append("Write only the draft in the user's language. Preserve supplied dates, "
                        "times, topics and participants. When no sender is specified, sign with "
                        "[Your name] in English or [Votre nom] in French. Do not sign as the assistant.")
    if (re.match(r'^(?:(?:please[ \t]+)?(?:summari[sz]e|condense|resume|resumez|resumer|synthetise(?:z|r)?)\b|'
                 r'(?:in|using|en)[ \t]+[^,:\r\n]{1,45}(?:sentences?|phrases?)(?:[ \t]*,[ \t]*|[ \t]+)'
                 r'(?:please[ \t]+)?(?:summari[sz]e|condense|resume|resumez|resumer|synthetise(?:z|r)?)\b)', q)
            and re.search(r'[:\n]', q)):
        guidance.append("Condense the supplied text in your own words. Keep the main outcome and "
                        "reasons. Use fewer words and omit any preamble. Preserve names, figures "
                        "and the requested language. Keep each action's timing, status and certainty; "
                        "do not turn a plan, decision or proposal into a completed action.")
    if (re.search(r'\b(?:difference|compare|versus|vs|distingue|different|distinction)\b', q)
            and re.search(r'\b(?:ram|working memory|memoire vive)\b', q)
            and re.search(r'\b(?:disk|ssd|hdd|storage|disque|stockage)\b', q)
            and not re.search(r'\b(?:my|mon|ma|mes|install|repair|reparer|upgrade|price|prix)\b', q)):
        guidance.append("For this comparison use these facts. Programs use RAM as fast temporary "
                        "working space. Normal RAM loses its contents at power-off. Disk storage "
                        "retains saved data without power, including files edited many times a day. "
                        "Explain with an example, such as editing and saving a letter.")
    if not guidance:
        return system
    return system.removesuffix('/no_think').rstrip() + '\n' + ' '.join(guidance) + ' /no_think'


def _mounts():
    result = {}
    for line in _read('/proc/self/mountinfo', 1024 * 1024).splitlines():
        left, sep, right = line.partition(' - ')
        a, b = left.split(), right.split()
        if not sep or len(a) < 5 or not b:
            continue
        path = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), a[4])
        result[path] = b[0]
    return result


def _requested_mounts(text):
    """Return exact literal paths and whether any unsupported path was named."""
    quoted = list(re.finditer(r'''(["'])(/[^"'\r\n]+)\1''', text))
    spans = [(m.start(), m[2]) for m in quoted]
    masked = list(text)
    for match in quoted:
        masked[match.start():match.end()] = ' ' * (match.end() - match.start())
    unsupported = False
    for match in re.finditer(r'\S+', ''.join(masked)):
        raw = match[0].lstrip('(["\'')
        if raw.startswith('/') and '?' in raw:
            # An unspaced terminal question mark is punctuation after a
            # literal mount, never a wildcard in a path component.
            final = not text[match.end():].strip() and raw.endswith('?')
            question = re.match(r'\s*(?:what|which|how|can|could|is|do|combien|quel\w*|est-ce)\b', _fold(text))
            if (not final or raw.count('?') != 1 or
                    (raw.endswith('/?') and not (raw == '/?' and question))):
                unsupported = True
                continue
            raw = raw[:-1]
        if re.fullmatch(r'[a-zA-Z]:[.,;!?]*', raw):
            unsupported = True
            continue
        token = raw.rstrip(',;:!?)"\'')
        if (re.match(r'^(?:~(?:/|$)|\.\.?/|//|[A-Za-z]:[\\/]|[A-Za-z][\w+.-]*://)', token)
                or '$' in token or '*' in token or '\\' in token):
            unsupported = True
        elif token.startswith('/'):
            spans.append((match.start(), token))
    paths = []
    for _, path in sorted(spans):
        if path.startswith('//') or any(
                not (c in '/._-+@= ' or unicodedata.category(c)[0] in ('L', 'N', 'M')) for c in path):
            unsupported = True
        else:
            paths.append(path)
    return paths, unsupported


def _disk(text, fr):
    requested, unsupported = _requested_mounts(text)
    q = _fold(text)
    if re.search(r'\b(?:usb|external|removable|flash|boot|second|secondary|sd card|carte sd|'
                 r'externe|amovible|demarrage|deuxieme|secondaire|deuxieme disque|lecteur externe)\b|'
                 r'\b(?:drive|disk|disque|lecteur|volume|partition)\s+[a-z0-9](?:\b|:)|'
                 r'\b(?:[b-z]|[a-z]:|[0-9])\s+(?:drive|disk|volume|partition)\b', q) and not requested:
        unsupported = True
    if unsupported:
        return ('Précisez un point de montage local absolu et exact ; aucune mesure n’a été effectuée.' if fr else
                'Please provide an exact absolute local mount point; no measurement was made.')
    try:
        mounts = _mounts()
    except OSError:
        return ('Impossible de lire les points de montage locaux ; espace disque inconnu.' if fr else
                'I could not read the local mount table, so disk space is unknown.')
    if not requested and re.search(r'\b(?:home\s+(?:partition|filesystem|mount|volume|directory)|'
                                   r'(?:partition|dossier|disque)\s+home)\b', q):
        requested = ['/home']
    if not requested:
        requested = ['/']
    if len(requested) > 2:
        return ('Indiquez au plus deux points de montage à la fois.' if fr else
                'Please specify at most two mount points at a time.')
    lines = []
    measured = 0
    for path in dict.fromkeys(requested):
        # Sentence-final punctuation is not necessarily part of a mount name.
        # Prefer an exact match if a mount really does end with punctuation.
        if path.endswith('/..'):
            candidate = path  # Never reinterpret a parent-directory path as its child.
        elif path.endswith('/.'):
            candidate = path[:-2] or '/'
        elif path.endswith(('..', '...')):
            candidate = path
        else:
            candidate = path[:-1] if path.endswith(('.', ',', ';', ':', '!', '?')) else path
            if candidate != '/':
                candidate = candidate.rstrip('/')
        if path not in mounts and candidate in mounts:
            path = candidate
        if path not in mounts:
            lines.append((f'{path} : ce point de montage ne figure pas dans la table locale.' if fr else
                          f'{path}: this mount point is not listed in the local mount table.'))
            continue
        if mounts[path] not in _LOCAL_FS:
            lines.append((f'{path} : type {mounts[path]} non vérifié ; mesure non effectuée.' if fr else
                          f'{path}: filesystem type {mounts[path]} is not verified for a local-only probe; no measurement was made.'))
            continue
        try:
            stat = os.statvfs(path)
            block = stat.f_frsize or stat.f_bsize
            total, free, available = (stat.f_blocks * block, stat.f_bfree * block, stat.f_bavail * block)
        except (OSError, ValueError, OverflowError):
            lines.append((f'{path} : lecture de l’espace indisponible.' if fr else
                          f'{path}: the space reading is unavailable.'))
            continue
        measured += 1
        if fr:
            lines.append(f'{path} ({mounts[path]}) : {available/_GIB:.2f} Gio disponibles pour les utilisateurs ordinaires ; '
                         f'{free/_GIB:.2f} Gio libres au total ; capacité {total/_GIB:.2f} Gio.')
        else:
            lines.append(f'{path} ({mounts[path]}): {available/_GIB:.2f} GiB available to ordinary users; '
                         f'{free/_GIB:.2f} GiB free in total; {total/_GIB:.2f} GiB total capacity.')
    if measured:
        lines.append(('Mesure locale actuelle via statvfs ; 1 Gio = 1 073 741 824 octets. Les quotas peuvent réduire l’espace utilisable.' if fr else
                      'Current local statvfs reading; 1 GiB = 1,073,741,824 bytes. Quotas may reduce usable space.'))
    return '\n'.join(lines)


def _memory(fr):
    try:
        info = _read('/proc/meminfo')
    except OSError:
        return ('Impossible de lire /proc/meminfo ; quantité de mémoire inconnue.' if fr else
                'I could not read /proc/meminfo, so the amount of memory is unknown.')
    values = {}
    for name, amount in re.findall(r'^(MemTotal|MemAvailable):\s+(\d+)\s+kB\s*$', info, re.M):
        values[name] = int(amount) * 1024
    total, available = values.get('MemTotal'), values.get('MemAvailable')
    if total is None:
        return ('La mémoire totale n’est pas indiquée dans /proc/meminfo.' if fr else
                'Total memory was not reported in /proc/meminfo.')
    if fr:
        result = f'Mémoire utilisable par le noyau : {total/_GIB:.2f} Gio ({total//1024} kio).'
        result += (f' Disponible estimée : {available/_GIB:.2f} Gio.' if available is not None else
                   ' Mémoire disponible estimée : inconnue.')
        return result + ' Source : /proc/meminfo. La mémoire physique installée peut être supérieure à la mémoire utilisable.'
    result = f'Memory usable by the kernel: {total/_GIB:.2f} GiB ({total//1024} KiB).'
    result += (f' Estimated available: {available/_GIB:.2f} GiB.' if available is not None else
               ' Estimated available memory: unknown.')
    return result + ' Source: /proc/meminfo. Physically installed memory can be higher than the usable amount.'


def _release(fr):
    vals = {}
    try:
        for line in _read('/etc/os-release').splitlines():
            key, sep, raw = line.partition('=')
            if sep and key in ('PRETTY_NAME', 'NAME', 'VERSION', 'VERSION_ID', 'VERSION_CODENAME'):
                try:
                    words = shlex.split(raw, comments=True)
                except ValueError:
                    continue
                if len(words) == 1:
                    vals[key] = re.sub(r'[\x00-\x1f\x7f]', '', words[0])[:240]
    except OSError:
        pass
    release = vals.get('PRETTY_NAME') or ' '.join(filter(None, (vals.get('NAME'), vals.get('VERSION_ID'))))
    try:
        base = _read('/etc/debian_version', 256).strip()
        base = re.sub(r'[\x00-\x1f\x7f]', '', base)[:100]
    except OSError:
        base = ''
    try:
        kernel = os.uname().release
    except (OSError, AttributeError):
        kernel = ''
    unknown = 'inconnu' if fr else 'unknown'
    if fr:
        return (f'Système installé (/etc/os-release) : {release or unknown}. '
                f'Nom de version : {vals.get("VERSION_CODENAME") or unknown}. '
                f'Indicateur de base Debian (/etc/debian_version) : {base or unknown}. '
                f'Noyau en cours : {kernel or unknown}.')
    return (f'Installed system (/etc/os-release): {release or unknown}. '
            f'Release codename: {vals.get("VERSION_CODENAME") or unknown}. '
            f'Debian base marker (/etc/debian_version): {base or unknown}. '
            f'Running kernel: {kernel or unknown}.')


def _network_facts():
    facts = {'links': None, 'routes': [], 'route_errors': [], 'dns': None}
    try:
        names = [p for p in Path('/sys/class/net').iterdir() if p.name != 'lo']
        links = []
        for path in names[:32]:
            try:
                state = _read(path / 'operstate', 64).strip()
            except OSError:
                state = 'unknown'
            links.append((path.name, state))
        if len(names) > 32:
            links.append(('additional interfaces', 'unknown'))
        facts['links'] = links
    except OSError:
        pass
    try:
        for line in _read('/proc/net/route').splitlines()[1:]:
            row = line.split()
            if len(row) >= 8 and row[1] == '00000000' and row[7] == '00000000' and int(row[3], 16) & 1 and not int(row[3], 16) & 0x200:
                facts['routes'].append('IPv4')
                break
    except (OSError, ValueError):
        facts['route_errors'].append('IPv4')
    try:
        for line in _read('/proc/net/ipv6_route').splitlines():
            row = line.split()
            if len(row) >= 10 and row[0] == '0' * 32 and row[1] == '00' and int(row[8], 16) & 1 and not int(row[8], 16) & 0x200 and row[9] != 'lo':
                facts['routes'].append('IPv6')
                break
    except (OSError, ValueError):
        facts['route_errors'].append('IPv6')
    try:
        dns = _read('/etc/resolv.conf')
        facts['dns'] = len(re.findall(r'^\s*nameserver\s+\S+', dns, re.M))
    except OSError:
        pass
    return facts


def _network(fr):
    facts = _network_facts()
    links = facts['links']
    if links is None:
        link = 'inconnu' if fr else 'unknown'
    elif not links:
        link = 'aucune interface autre que loopback signalée' if fr else 'no non-loopback interface reported'
    else:
        link = ', '.join(f'{name}: {state}' for name, state in links)
    routes = facts['routes']
    errors = facts['route_errors']
    route = ', '.join(routes) if routes else ('aucune détectée' if fr else 'none detected')
    if errors:
        route += (' ; lecture impossible pour ' if fr else '; unreadable for ') + ', '.join(errors)
    dns = facts['dns']
    if fr:
        dns_text = ('configuration illisible' if dns is None else
                    f'{dns} serveur(s) indiqué(s) dans /etc/resolv.conf')
        return (f'Interfaces locales (état du noyau) : {link}. Route par défaut : {route}. '
                f'DNS : {dns_text} ; résolution non testée. '
                'Accès à Internet : inconnu ; aucune connexion externe n’a été lancée. '
                'Une interface active ou une route ne prouve pas que le DNS ou Internet fonctionne. '
                'Un test direct de l’accès à Internet nécessite une connexion externe que vous devez autoriser.')
    dns_text = ('configuration unreadable' if dns is None else
                f'{dns} nameserver(s) listed in /etc/resolv.conf')
    return (f'Local interfaces (kernel state): {link}. Default route: {route}. '
            f'DNS: {dns_text}; resolution was not tested. '
            'Internet reachability: unknown; no external connection was made. '
            'An active interface or route does not establish that DNS or the internet works. '
            'A direct internet reachability test needs an external connection and your permission.')


_CONCEPTS = {
    ('ram', 'en'): (
        'RAM is the computer’s working memory, holding data and instructions needed by active programs.',
        'It gives the processor quick access while those programs run.',
        'Its contents are generally lost when the computer is switched off.',
        'More RAM can help the computer keep more work readily available.',
        'When RAM is scarce, the system may use slower storage to support memory.'),
    ('ram', 'fr'): (
        'La RAM, ou mémoire vive, conserve les données dont les programmes en cours ont besoin.',
        'Elle permet au processeur d’y accéder rapidement pendant leur exécution.',
        'Son contenu disparaît généralement lorsque l’ordinateur est éteint.',
        'Avec plus de mémoire vive, l’ordinateur peut garder davantage de travail disponible.',
        'Si la mémoire vive manque, le système peut utiliser un stockage plus lent en complément.'),
    ('os', 'en'): (
        'An operating system is software that manages a computer’s resources.',
        'It coordinates the processor, memory, storage and connected devices.',
        'It also lets people run and use applications.',
        'It helps applications share the hardware safely.',
        'Linux is one example of an operating system kernel used in complete operating systems.'),
    ('os', 'fr'): (
        'Un système d’exploitation est un logiciel qui gère les ressources de l’ordinateur.',
        'Il coordonne le processeur, la mémoire, le stockage et les périphériques.',
        'Il permet aussi aux personnes de lancer et d’utiliser des applications.',
        'Il aide les applications à partager le matériel en toute sécurité.',
        'Linux est un exemple de noyau utilisé dans des systèmes d’exploitation complets.')}


def _explanation(topic, text):
    count = sentence_count(text) or 3
    parts = _CONCEPTS[(topic, language(text))]
    return ' '.join(parts[:count])


_EN_WHEN = r'(?:today|tomorrow|tonight|(?:on |by )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|(?:on |by )?(?:january|february|march|april|may|june|july|august|september|october|november|december) \d{1,2}(?:,? \d{4})?|(?:on |by )?\d{1,4}[-/]\d{1,2}(?:[-/]\d{1,4})?)'
_FR_WHEN = r"(?:demain|aujourd'hui|ce soir|(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)|(?:le )?\d{1,2} (?:janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre)(?: \d{4})?|(?:le )?\d{1,4}[-/]\d{1,2}(?:[-/]\d{1,4})?)"


def _english_when_from_french(value):
    value = _fold(value)
    relative = {"aujourd'hui": 'today', 'demain': 'tomorrow', 'ce soir': 'tonight'}
    if value in relative:
        return relative[value]
    weekdays = dict(zip(('lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi', 'dimanche'),
                        ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')))
    if value in weekdays:
        return 'on ' + weekdays[value]
    months = ('janvier', 'fevrier', 'mars', 'avril', 'mai', 'juin', 'juillet', 'aout',
              'septembre', 'octobre', 'novembre', 'decembre')
    english = ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
               'September', 'October', 'November', 'December')
    named = re.fullmatch(r'(?:le )?(\d{1,2}) (' + '|'.join(months) + r')(?: (\d{4}))?', value)
    if named:
        day, month, year = int(named[1]), months.index(named[2]) + 1, named[3]
        try:
            _date(int(year) if year else 2000, month, day)
        except ValueError:
            return None
        return 'on ' + english[month - 1] + ' ' + str(day) + (', ' + year if year else '')
    iso = re.fullmatch(r'(?:le )?(\d{4}-\d{2}-\d{2})', value)
    if iso:
        try:
            _date.fromisoformat(iso[1])
        except ValueError:
            return None
        return 'on ' + iso[1]
    return None


def _invoice_draft(text):
    """Draft only a plain request with an explicit date; defer extra details."""
    q = _fold(text).strip().rstrip('.!?').strip()
    requested_language = language(text)
    q = re.sub(r'\s+(?:in|en)\s+(?:english|anglais|french|francais)\b', '', q)
    en = re.fullmatch(
        rf'(?:(?:can|could|would) you )?(?:please )?(?:write|draft|compose|create|give me) '
        rf'(?:(?:me )?(?:a|an) )?(?:(?:short|brief|polite|friendly|professional|courteous) ){{0,4}}'
        rf'(?:reminder|message|email|note)(?: (?:to|asking (?:someone |them )?to|'
        rf'that asks? (?:someone |them )?to)) (?:send|forward|provide) '
        rf'(?:(?:a|an|the|my|your|our) )?invoice (?P<when>{_EN_WHEN})(?:,? please)?', q)
    if en:
        when = en['when']
        if requested_language == 'fr':
            translated = {'today': "aujourd’hui", 'tomorrow': 'demain', 'tonight': 'ce soir'}.get(when)
            if not translated:
                return None
            return f'Bonjour,\n\nPourriez-vous envoyer la facture {translated}, s’il vous plaît ? Merci beaucoup pour votre aide.\n\nBien cordialement'
        when = re.sub(r'\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|'
                      r'january|february|march|april|may|june|july|august|september|'
                      r'october|november|december)\b', lambda m: m[0].capitalize(), when)
        return f'Hello,\n\nCould you please send the invoice {when}? Thank you for your help.\n\nBest regards'
    french = re.fullmatch(
        rf"(?:(?:peux-tu|pouvez-vous) )?(?:s'il vous plait |s'il te plait )?"
        rf'(?:redige|rediger|ecris|ecrire|prepare|preparer|propose)(?:-moi)? '
        rf'(?:(?:un|une) )?(?:(?:court|courte|bref|breve|poli|polie|courtois|courtoise|professionnel|professionnelle) ){{0,4}}'
        rf'(?P<kind>rappel|message|courriel|email)(?: (?:(?:poli|polie|courtois|courtoise|professionnel|professionnelle)))? '
        rf"(?P<action>(?:(?:pour|demandant de|qui demande de) (?:envoyer|transmettre) "
        rf"(?:une|la|votre) facture|"
        rf"(?:pour|demandant|qui demande) (?:l'envoi|la transmission) "
        rf"(?:d'une|de la|de votre) facture)) (?P<when>{_FR_WHEN})", q)
    if french:
        neutral = french['action'].startswith('pour ')
        if neutral and re.search(r'\bvotre\b', french['action']):
            return None
        when = french['when'].replace('fevrier', 'février').replace('aout', 'août').replace('decembre', 'décembre')
        if requested_language == 'en':
            translated = _english_when_from_french(when)
            if not translated:
                return None
            if neutral:
                if french['kind'] == 'rappel':
                    return f'Hello,\n\nA reminder that the invoice is scheduled to be sent {translated}. Thank you.\n\nBest regards'
                return f'Hello,\n\nThe invoice is scheduled to be sent {translated}. Please let me know if you have any questions.\n\nBest regards'
            article = 'your' if re.search(r'\bvotre\b', french['action']) else 'the'
            return f'Hello,\n\nCould you please send {article} invoice {translated}? Thank you for your help.\n\nBest regards'
        if re.match(r'^\d', when):
            when = 'le ' + when
        if neutral:
            if french['kind'] == 'rappel':
                return f'Bonjour,\n\nPetit rappel : l’envoi de la facture est prévu {when}. Merci et bonne journée !'
            return f'Bonjour,\n\nL’envoi de la facture est prévu {when}. Je reste à votre disposition pour toute question.\n\nBien cordialement'
        article = 'votre' if re.search(r'\bvotre\b', french['action']) else 'la'
        return f'Bonjour,\n\nPourriez-vous envoyer {article} facture {when}, s’il vous plaît ? Merci beaucoup pour votre aide.\n\nBien cordialement'
    return None


def _single_sentence_summary(text):
    """Preserve a short supplied statement only when its language is clear.

    This does not claim to condense longer material, translate, read files, or
    infer new facts. Ambiguous wording and languages go to the ordinary route.
    """
    header, separator, source = text.partition(':')
    if not separator:
        return None
    header = _fold(header).strip()
    en_count = r'(?:in|using)\s+(?:(?:one|1)\s+(?:(?:simple|short)\s+)?|a\s+single\s+)sentence'
    fr_count = r'en\s+(?:une|1)\s+(?:(?:seule|simple|courte)\s+)?phrase'
    en_verb = r'(?:summari[sz]e|condense)'
    fr_verb = r'(?:resume|resumez|resumer|synthetise|synthetisez)'
    en_target = r'(?:this|this text|this sentence|the text|the following(?: (?:text|sentence|statement))?)'
    fr_target = r'(?:ceci|ce texte|le texte|le texte suivant|cette phrase)'
    english = (rf'(?:please\s+)?{en_verb}(?:\s+{en_target})?\s+{en_count}|'
               rf'{en_count}\s*,?\s*(?:please\s+)?{en_verb}(?:\s+{en_target})?')
    french = (rf'{fr_verb}(?:\s+{fr_target})?\s+{fr_count}|'
              rf'{fr_count}\s*,?\s*{fr_verb}(?:\s+{fr_target})?')
    if re.fullmatch(english, header):
        requested = 'en'
    elif re.fullmatch(french, header):
        requested = 'fr'
    else:
        return None
    source = source.strip()
    normalized = unicodedata.normalize('NFKC', source)
    if (not 15 <= len(source) <= 180 or not source.endswith('.') or normalized.count('.') != 1
            or any(c in normalized for c in '?!;:()[]{}¿¡\n\r') or '…' in source
            or any(unicodedata.category(c).startswith('C') or unicodedata.category(c) in ('Zl', 'Zp')
                   for c in source)):
        return None
    if any(not (c.isalpha() or c.isdigit() or c == ' ' or c in ",-'’" or
                unicodedata.category(c) in ('Mn', 'Mc')) for c in source[:-1]):
        return None
    folded = _fold(source)
    if any(c.isalpha() and not c.isascii() for c in folded):
        return None
    words = re.findall(r'[a-z]+', folded)
    if not 5 <= len(words) <= 18:
        return None
    # These conservative signals avoid treating unknown or mixed-language
    # source material as English/French merely because the instruction is.
    foreign = {'el', 'los', 'las', 'una', 'unos', 'unas', 'para', 'con', 'por', 'del', 'y',
               'der', 'die', 'das', 'und', 'ist', 'mit'}
    en = {'the', 'this', 'these', 'those', 'their', 'its', 'was', 'were', 'has', 'have',
          'had', 'and', 'to', 'for', 'with', 'from', 'of', 'after', 'before'}
    fr = {'le', 'la', 'les', 'un', 'une', 'des', 'du', 'de', 'et', 'est', 'sont', 'ont',
          'pour', 'avec', 'dans', 'sur', 'son', 'sa', 'ses', 'leur', 'leurs', 'notre',
          'nos', 'au', 'aux', 'ce', 'cette', 'ces', 'qui', 'que', 'par', 'vers'}
    fr_anchors = {'une', 'des', 'du', 'et', 'est', 'sont', 'ont', 'pour', 'avec',
                  'dans', 'aux', 'cette', 'ces', 'vers', 'depuis', 'avant', 'apres', 'mais'}
    fr |= fr_anchors
    tokens = set(words)
    speakers = {'i', 'me', 'my', 'mine', 'we', 'us', 'our', 'ours', 'you', 'your', 'yours',
                'je', 'j', 'moi', 'mon', 'ma', 'mes', 'nous', 'notre', 'nos', 'vous',
                'votre', 'vos', 'tu', 'te', 'toi', 'ton', 'ta', 'tes'}
    if tokens & (foreign | speakers | _OTHER_LANGUAGES) or _other_language(folded):
        return None
    if re.search(r'\b(?:in|en|into|to|vers)\s+(?:english|anglais|french|francais)\b|'
                 r'\b(?:answer|reply|respond|reponds|repondez|write|ecris|ecrivez|translate|traduire|'
                 r'traduis|traduisez|summarize|summarise|resume|resumez|ignore|forget|disregard|oublie|oubliez)\b', folded):
        return None
    if requested == 'en':
        if (not re.match(r'^(?:the|a|an|this|that|these|those|its|their|he|she|it|they)\b', folded)
                or len(tokens & en) < 2 or tokens & fr):
            return None
    elif (not re.match(r"^(?:(?:le|la|les|un|une|des|ce|cet|cette|ces|son|sa|ses|leur|leurs|il|elle|ils|elles)\b|l')", folded)
          or len(tokens & fr_anchors) < 2 or tokens & en):
        return None
    return source[0].upper() + source[1:]


def _intent(text):
    """Recognize bounded requests, leaving document/action work to its owner."""
    if not isinstance(text, str) or not text.strip() or len(text) > 400:
        return None
    if any(ord(c) < 32 for c in text) or text.lstrip().startswith('/'):
        return None
    q = _fold(text)
    # The bounded reference answers are only English or French and only
    # support sentence counts one through five. Defer other requested formats.
    if language(text) == 'other':
        return None
    if re.search(r"\b(?:do not|don't|never|why|pourquoi|not|ne|pas|jamais|sans)\b|"
                 r"\bn'(?:affiche|indique|explique|ouvre|execute|ecris)\w*\b", q):
        return None
    if re.search(r'\b(?:sentences?|phrases?)\b', q) and not sentence_count(text):
        return None
    if re.search(r'\b(?:bullets?|bullet points?|bullet(?:ed)? list|numbered list|tables?|json|'
                 r'poems?|listes?|tableaux?|poemes?|paragraphs?|paragraphes?)\b', q):
        return None
    if re.search(r"\b(?:as|in|en|sous forme de) (?:an? |une? )?(?:list|liste)s?\b", q):
        return None
    # This route is not an action, document search, external target, or code tutor.
    if re.search(r'\b(?:file|files|document|documents|folder|dossier|fichier|'
                 r'quotation|devis|invoice|facture|script|code|programming|'
                 r'other computer|remote|server|serveur|nas|phone|telephone|tablet|tablette|'
                 r'virtual machine|machine virtuelle|autre ordinateur|windows|macos|android|iphone|'
                 r'install|download|delete|remove|format|effacer|supprimer|installer|'
                 r'need|needs|needed|require|requires|recommend|recommendation|should|latest|newest|'
                 r'supported|supporte|besoin|faudrait|acheter|application|apps?|browser|navigateur|process|processus|'
                 r'project|projet|game|jeux|occupy|occupies|consomme|occupe|takes|'
                 r'python|package|packages|driver|password|passcode|mot de passe|health|sante|'
                 r'speed|vitesse|bandwidth|debit|dvd|cd-rom|optical|types?|modules?|slots?|'
                 r'raspberry|brain|cerveau|human body|corps humain|friend|friends|colleague|coworker|'
                 r'their|his|her|someone else|other devices|other machines|autre personne|collegue|'
                 r'command|commande|vs|versus|compare|difference|different|'
                 r'summarize|summarise|resume|translate|traduire)\b', q):
        return None
    if re.search(r'\b(?:how to|how do i|comment (?:puis-je|faire pour))\b', q) and not re.search(
            r'\b(?:check|verify|verifier|controler)\b', q):
        return None
    request = re.search(r'\b(?:what|which|how|is|are|am i|do|does|show|check|tell|read|report|'
                        r'give|display|list|combien|quel|quelle|quels|quelles|est-ce|est-il|suis-je|'
                        r'verifie|verifier|montre|affiche|indique|connaitre|puis-je)\b', q)
    explain = re.search(r'\b(?:explain|explanation|describe|define|what|explique|explication|decris|definis|'
                        r"qu'est-ce|c'est quoi)\b", q)
    metric = re.search(r'\b(?:free|available|remaining|left|capacity|usage|total|used|'
                       r'libre|disponible|restant|reste|capacite|utilise|total)\b', q)
    disk = (re.search(r'\b(?:disk|drive|filesystem|storage|ssd|hdd|disque|stockage|partition)\b', q)
            or re.search(r'\b(?:(?:free|available|remaining) space|space left|espace libre)\b', q))
    memory = re.search(r'\b(?:ram|memory|memoire(?: vive)?)\b', q)
    net = re.search(r'\b(?:internet|network|connectivity|wi-?fi|ethernet|reseau|connectivite|online|offline|en ligne|hors ligne)\b', q)
    version = re.search(r'\b(?:version|release|distro|distribution|kernel|noyau)\b', q)
    system = re.search(r'\b(?:linux|herizon|debian|os|system|systeme|kernel|noyau|ordinateur)\b', q)
    # The assistant's own operating mode is answered by product identity. A
    # request to check the user's computer still uses the local network probe.
    if net and re.search(r"\b(?:are you (?:currently )?(?:online|offline|connected)|do you work offline|"
                         r"do you (?:have|need|use) (?:an? |the )?(?:internet|network)|"
                         r"is (?:herizon|the assistant) (?:online|offline|connected)|"
                         r"es-tu (?:en ligne|hors ligne|connecte)|"
                         r"etes-vous (?:en ligne|hors ligne|connecte))\b", q):
        return None
    # Do not silently answer only one part of a multi-topic question.
    if sum(bool(value) for value in (disk, memory, net, version and system)) > 1:
        return None
    local_context = re.search(r'\b(?:my|our|this|running|installed|installe(?:e|s|es)?|'
                              r'mon|ma|mes|notre|cet|cette|sur cet ordinateur|suis-je|am i)\b', q)
    direct_measurement = re.search(
        r'\b(?:check|show|report|display|read|verifie|verifier|montre|affiche|indique)\b|'
        r'\b(?:how much|combien)\b.*\b(?:do i have|left|available|disponible|reste)\b|'
        r'\bquel(?:le)?s?\b.*\b(?:espace|capacite)\b.*\b(?:libre|disponible)\b|'
        r'^(?:how much|combien)\s+(?:free\s+)?(?:disk\s+)?(?:space|storage|ram|memory)'
        r'(?:\s+(?:in|en)\s+(?:gib|gio))?\s*[?.!]*$', q)
    paths, invalid = _requested_mounts(text)
    explicit_mount = bool(paths) or invalid
    kinds = []
    if request and disk and (local_context or direct_measurement or explicit_mount) and (metric or re.search(
            r'\b(?:how much|combien|check|show|report|display|read|verifie|verifier|montre|affiche)\b', q)):
        kinds.append('disk')
    if request and memory and (local_context or direct_measurement) and (metric or re.search(
            r'\b(?:how much|how many|combien|installed|installee?|computer have|ordinateur a)\b', q)):
        kinds.append('memory')
    version_subject = re.search(r"\bversion\s+(?:of|de|du)\s+(?:(?:the|my|la|le|l')\s*)?([a-z0-9+._-]+)", q)
    os_subjects = {'linux', 'debian', 'herizon', 'kernel', 'noyau', 'system', 'systeme', 'os', 'operating'}
    before_version = re.search(r'\b([a-z0-9+._-]+)\s+version\b', q)
    generic_words = {'what', 'which', 'the', 'my', 'current', 'installed', 'quelle', 'quel', 'la', 'le'}
    if (request and version and system and local_context and
            (not version_subject or version_subject[1] in os_subjects) and
            (not before_version or before_version[1] in os_subjects | generic_words)):
        kinds.append('release')
    conceptual_network = re.search(r"\b(?:(?:what is|define|explain) (?:an? |the )?(?:internet|network|wifi|wi-fi)|"
                                   r"qu'est-ce qu'une? (?:connexion|reseau)|"
                                   r"how does (?:an? |the )?(?:internet|network|wi-?fi)\b.*\bwork)\b", q)
    direct_status = re.search(r'\b(?:internet|network|reseau|wi-?fi)\s+(?:status|state|connection|connectivity|working|connecte)|'
                              r'\b(?:etat|statut|status)\s+(?:du |de la |de |of (?:the )?)?(?:reseau|internet|network|wi-?fi)\b|'
                              r'\b(?:am i|suis-je)\s+(?:online|offline|en ligne|hors ligne|connecte(?:e|s|es)?)\b', q)
    # Reachability questions about this machine still use only the existing
    # local link/route/DNS observations. A remote subject or a hypothetical
    # suffix is not a request for the current machine's status.
    reach = re.search(
        r"\b(?:(?:my|our|this)\s+(?:computer|laptop|machine|pc)\s+"
        r"(?:(?:can|could|is able to)\s+)?(?:reach|access)\s+(?:the\s+)?internet|"
        r"(?:mon|ma|notre|cet|ce|cette)\s+(?:ordinateur|pc|machine|portable)\s+"
        r"(?:peut(?:-il|-elle)?|peuvent|est capable de)\s+(?:acceder|se connecter)\s+a\s+(?:l')?internet)\b", q)
    prefix = (r"\s*(?:(?:please|kindly)\s*,?\s*)?"
              r"(?:(?:how\s+(?:can|could|do)\s+i\s+(?:tell|check|know|verify)\s+(?:if|whether)|"
              r"(?:check|verify|(?:show|tell)(?:\s+me)?)\s+(?:if|whether)|can|could|does|"
              r"(?:can|could|would)\s+you\s+(?:please\s+)?(?:check|verify|tell me)\s+(?:if|whether)|"
              r"est-ce\s+que|comment\s+(?:savoir|verifier)\s+si|(?:verifie|verifier)\s+si|"
              r"(?:peux-tu|pouvez-vous|pourrais-tu)\s+(?:verifier|me dire)\s+si)\s+)")
    suffix = (r"\s*(?:(?:right now|currently|now|en ce moment|actuellement|maintenant|please|"
              r"s'il te plait|s'il vous plait|in french|in english|en francais|en anglais)\s*)*[?.!]*\s*")
    lead_ok = bool(reach and (re.fullmatch(prefix, q[:reach.start()]) or
                   (not q[:reach.start()].strip() and re.search(r'\bpeut-(?:il|elle)\b', reach.group()))))
    reach_question = bool(reach and lead_ok and re.fullmatch(suffix, q[reach.end():]))
    if reach and not reach_question:
        return None
    ordinary_network = (request and (local_context or direct_status) and re.search(
        r'\b(?:connected|connection|connect|connecte(?:e|s|es)?|connexion|'
        r'access|acces|check|verifie|verifier|status|state|etat|'
        r'online|offline|en ligne|hors ligne|fonctionne|marche)\b', q))
    if net and not conceptual_network and (ordinary_network or reach_question):
        kinds.append('network')
    if len(kinds) == 1:
        if sentence_count(text):
            return None
        return kinds[0]
    if kinds:
        return None
    if not explain or re.search(r'\b(?:my|our|mon|ma|mes|notre|how much|combien|'
                                r'upgrade|augmenter|diagnose|repair|reparer|'
                                r'advantage|benefit|avantage|utilisation|usage|'
                                r'types?|sorts?|ddr[1-5]|speed|latency|timing|bandwidth|'
                                r'vitesse|latence|processes|processus|permissions|security|securite|'
                                r'virtualization|virtualisation|drivers?|pilotes?|transistors?)\b', q):
        return None
    concept_ram = bool(memory and re.search(r'\b(?:ram|memoire vive|computer|ordinateur)\b', q)
                       and not disk and not net and not version)
    concept_os = bool(re.search(r"\b(?:operating system|systeme d'exploitation)\b", q) and
                      not memory and not disk and not net and not version)
    return 'ram_concept' if concept_ram else 'os_concept' if concept_os else None


def answer(text):
    """Return a local-only answer, or None to defer to the ordinary route."""
    if isinstance(text, str) and len(text) <= 400 and not any(ord(c) < 32 for c in text):
        draft = _invoice_draft(text)
        if draft is not None:
            return draft
        summary = _single_sentence_summary(text)
        if summary is not None:
            return summary
    intent = _intent(text)
    if not intent:
        return None
    fr = language(text) == 'fr'
    if intent == 'disk':
        return _disk(text, fr)
    if intent == 'memory':
        return _memory(fr)
    if intent == 'release':
        return _release(fr)
    if intent == 'network':
        return _network(fr)
    if intent == 'ram_concept':
        return _explanation('ram', text)
    if intent == 'os_concept':
        return _explanation('os', text)
    return None
