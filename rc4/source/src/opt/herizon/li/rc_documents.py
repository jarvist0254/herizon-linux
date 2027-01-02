"""Opt-in, local, extractive document assistance for the RC desktop.

This module never sends text to a model or writes document content to an index.
The caller must return handled responses directly, without adding either side of
the turn to model context or chat history. Only interactive, explicit commands
may change folder grants. See docs/RC4_DOCUMENTS.md for the complete boundary.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import tempfile
import unicodedata


MAX_ROOTS = 32
MAX_DIRS = 256
MAX_FILES = 2000
MAX_DEPTH = 8
MAX_ENTRIES = 4000
MAX_FILE_BYTES = 262144
MAX_TOTAL_BYTES = 8 * 1024 * 1024
MAX_QUERY = 1200
TEXT_EXTENSIONS = frozenset({'.txt', '.md', '.csv', '.log'})
_SECRET_PATH = re.compile(r'(?:^\.|password|passwd|credential|secret|token|private.?key|api.?key|wallet)', re.I)
_SECRET_CONTENT = re.compile(
    r'''-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|'''
    r'''\b(?:authorization\s*[:=]\s*)?bearer\s+\S{3,}|'''
    r'''(?:^|[^\w.-])(?:[-*+•_]{1,4}\s{0,8})?(?:export\s+)?["']?'''
    r'''(?:[A-Za-z0-9_.-]*(?:password|passwd|api[_ -]?key|access[_ -]?token|secret|credential|token)|mot\s+de\s+passe)'''
    r'''["']?[*_]*\s*[:=]\s*["']?\S+''', re.I | re.M)


def _contains_secret(text):
    for raw in text.splitlines():
        line = ''.join(c for c in raw if unicodedata.category(c) != 'Cf')
        if _SECRET_CONTENT.search(line):
            return True
        if not line.isprintable():
            for replacement in ('', ' '):
                if _SECRET_CONTENT.search(''.join(
                        replacement if unicodedata.category(c) == 'Cc' else c for c in line)):
                    return True
    return False


_ID = re.compile(r'(?<![\w-])(?=[A-Za-z0-9-]*\d)(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9]{1,20}(?:-[A-Za-z0-9]{1,20}){1,7}(?![\w-])')
_NON_DOCUMENT_ID_PREFIX = frozenset({'utf', 'sha', 'ascii', 'iso', 'x86', 'covid', 'debian', 'linux', 'windows', 'ipv4', 'ipv6'})
_DENIED_ROOTS = ('/proc', '/sys', '/dev', '/run', '/etc', '/usr', '/var', '/opt', '/boot')


def _normal(text: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold()) if not unicodedata.combining(c))


def _identifiers(text: str) -> list[str]:
    """Keep plausible document references, not quantities or common tech names."""
    result = []
    for match in _ID.finditer(text):
        value = match.group(0)
        parts = value.split('-')
        if (not value[0].isalpha() or parts[0].casefold() in _NON_DOCUMENT_ID_PREFIX or
                (len(parts) == 2 and len(re.sub(r'\D', '', parts[-1])) < 3)):
            continue
        result.append(value)
    return result


_KINDS = {
    'invoice': ('invoice', 'invoices', 'facture', 'factures'),
    'quote': ('quotation', 'quotations', 'quote', 'quotes', 'devis'),
    'meeting': ('meeting', 'meetings', 'reunion', 'reunions', 'compte rendu', 'minutes'),
    'tasks': ('task', 'tasks', 'task list', 'todo', 'to-do', 'tache', 'taches'),
}
_STOP = frozenset(('what', 'which', 'where', 'please', 'find', 'show', 'read', 'the', 'this', 'that',
                   'from', 'with', 'about', 'my', 'our', 'in', 'of', 'to', 'for', 'and', 'according',
                   'quel', 'quelle', 'quels', 'quelles', 'dans', 'mon', 'mes', 'notre', 'des', 'les',
                   'une', 'sur', 'pour', 'est', 'de', 'du', 'le', 'la', 'et', 'une', 'fichier',
                   'fichiers', 'file', 'files', 'document', 'documents', 'folder', 'folders', 'dossier',
                   'dossiers', 'approved', 'test', 'total', 'amount', 'montant', 'search', 'locate',
                   'look', 'containing', 'contient', 'cherche', 'chercher', 'summarize', 'summarise'))


def _kind(text: str) -> str | None:
    s = _normal(text)
    for kind, words in _KINDS.items():
        if any(re.search(r'(?<!\w)' + re.escape(word) + r'(?!\w)', s) for word in words):
            return kind
    return None


def _french(text: str) -> bool:
    # Filenames describe the source, not the language of the request.
    clean = text
    for selector in _file_selectors(text):
        clean = clean.replace(selector, ' ')
    s = _normal(clean)
    explicit = []
    for match in re.finditer(r'\b(?:in|en)\s+(english|anglais|french|francais)\b', s):
        prefix = s[max(0, match.start() - 36):match.start()]
        if re.search(r"\b(?:not|don't|do not|pas|sans)(?:\s+\w+){0,2}\s*$", prefix):
            continue
        explicit.append(match.group(1))
    if explicit:
        return explicit[-1] in ('french', 'francais')
    if re.search(r'\b(?:what|which|where|find|read|open|summari[sz]e|write|show|please)\b', s):
        return False
    if re.search(r'(?i)\brésum\w*\b', clean):
        return True
    return bool(re.search(r'\b(?:factures?|devis|reunions?|compte rendu|taches?|semaine|courriel|relance|'
                          r'montant|trouve\w*|cherche\w*|recherche\w*|fichiers?|dossiers?|lis|lire|'
                          r'ouvre\w*|ouvrir|copie\w*|copier|creer|cree|supprime\w*|supprimer|'
                          r'renomme\w*|renommer|deplace\w*|modifie\w*|envoie\w*|envoyer|'
                          r'resumer|resumons|synthese|rapports?|contrats?|recus?|repertoires?|'
                          r'quel(?:le)?s?|ou est|ou sont)\b', s))


def _summary_requested(query):
    # A file named resume.txt or "When does our meeting resume?" is not a request to summarize.
    if not re.search(r'\b(?:summari[sz]e|summary|highlights|synthese|resum\w*)\b', _normal(query)):
        return False
    text = query
    for selector in _file_selectors(query):
        text = text.replace(selector, ' ')
    return bool(re.search(r'\b(?:summari[sz]e|summary|highlights|synthese)\b', _normal(text)) or
                re.search(r'\brésum(?:e|é|er|ez|ons)\b', text, re.I) or
                (_french(text) and re.search(r'\bresum(?:e|er|ez|ons)\b', _normal(text))))


def _summary_ids(query):
    # Accept a short letter-number meeting reference only for explicit summaries.
    ids = _identifiers(query)
    if _summary_requested(query):
        ids.extend(m[0] for m in re.finditer(r'(?<![\w-])[A-Za-z]{2,12}-\d{2}(?![\w-])', query)
                   if m[0].split('-')[0].casefold() not in _NON_DOCUMENT_ID_PREFIX)
    return list(dict.fromkeys(ids))


def _is_document_request(text: str) -> bool:
    s = _normal(text)
    if s.startswith('/find') and (len(s) == 5 or s[5].isspace()):
        return True
    if s.startswith('/documents') and (len(s) == 10 or s[10].isspace()):
        return True
    if s.startswith('/explain '):
        s = s[len('/explain '):].strip()
        # Shell help explains syntax; it does not search the filesystem.
        if re.match(r'^(?:find|cat|grep|ls|head|tail|less|stat)\s+[-/~.]', s):
            return False
    elif text.startswith('/'):
        return False
    # Project generation and instructional help are distinct from asking Chat
    # to locate/read an existing file. Preserve those established routes.
    processing_text = re.sub(r'^(?:(?:please|can you|could you|would you|s.il vous plait|s.il te plait)[, ]+)*', '', s)
    processing_text = re.sub(r'^(?:in|en)\s+[^,:;]{1,60}[,;]\s*', '', processing_text)
    processing = re.match(r'(?:(?:please|can you|could you|would you|peux.tu|pouvez.vous)\s+)*'
                          r'(?:summari[sz]e|condense|rewrite|rephrase|explain|translate|resum\w*|'
                          r'reformule\w*|explique\w*|traduis|traduire)\b', processing_text)
    if processing:
        prefix, sep, supplied = processing_text.partition(':')
        # Quoted text following an explicit text-processing instruction
        # is supplied content. Never treat commands in that quotation as
        # a direction to inspect files or infer a folder grant.
        if re.search(r'\b(?:text|sentence|paragraph|texte|phrase|paragraphe)\b', prefix):
            prefix = re.sub(r'["\u201c\u00ab].*?["\u201d\u00bb]', ' ', prefix)
        explicit_source = (_identifiers(prefix) or re.search(r'\b(?:my|our|the|mon|ma|mes|notre|le|la|les)\s+'
                           r'(?:files?|documents?|folders?|invoices?|quotes?|quotations?|notes?|meetings?|reports?|'
                           r'fichiers?|dossiers?|factures?|devis|rapports?|contrats?)\b', prefix) or
                           re.search(r'(?:/|~/)[^\s]+|\b[\w.-]+\.(?:txt|md|csv|log|pdf|docx?)\b', prefix))
        if sep and supplied.strip() and not explicit_source:
            return False
        if re.search(r'\b(?:following (?:text|sentence|paragraph)|texte suivant|phrase suivante|'
                     r'paragraphe suivant)\b', prefix) and not explicit_source:
            return False
        if re.search(r'\b(?:text|sentence|paragraph|texte|phrase|paragraphe)\b', s) and re.search(r'["“”]', text) and not explicit_source:
            return False
    if re.fullmatch(r"(?:what is|what's|define)\s+(?:a|an|the)\s+(?:pdf|file|document|invoice|quote|folder|directory)[?.!]*", s):
        return False
    if re.match(r'(?:(?:please|can you|could you)\s+)*(?:write|create|make|build|develop|generate|code)\b', s) and re.search(r'\b(?:python|script|program|code|application|app|utility)\b', s):
        return False
    if re.match(r'(?:(?:please|can you|could you)\s+)*(?:how (?:do|can|should) i|how to|teach me|explain how|comment)\b', s):
        return False
    if re.fullmatch(r'(?:(?:please|can you|could you)\s+)*(?:open|launch|start)\s+(?:(?:the|a|my)\s+)?(?:file manager|text editor|editor|terminal)(?:\s+(?:please|for me))?[?.!]*', s):
        return False
    if re.fullmatch(r'(?:(?:s.il vous plait|peux.tu|pouvez.vous)\s+)*(?:ouvre|ouvrir|lance|lancer)\s+(?:le |la |mon |ma )?(?:gestionnaire de fichiers|editeur de texte|terminal)[?.!]*', s):
        return False
    if (re.search(r'\b(?:free|available|disk|storage|drive|filesystem|espace|libre|disponible|stockage|disque)\b', s) and
            re.search(r'\b(?:space|capacity|free|available|usage|total|espace|capacite|libre|disponible|utilisation)\b', s) and
            not re.search(r'\b(?:file|files|document|documents|fichier|fichiers|facture|invoice|devis|quotation)\b', s)):
        return False
    if re.fullmatch(r"(?:what is|what's|what was|what's the name of|what is the name of) (?:the |this |that |my |our )?(?:file|document|script)(?: called| named)?[?.!]*", s):
        # Follow-up about an already selected project, not a filesystem search.
        return False
    if (re.match(r'(?:(?:please|can you|could you)\s+)*(?:write|draft|compose|redige\w*|ecris)\b', s) and
            re.search(r'\b(?:reminder|rappel)\b', s) and
            not re.search(r'\b(?:based on|using|from|selon|d.apres|en te basant)\b', s)):
        # Drafting a reminder does not require reading or sending a document.
        return False
    draft = re.match(r'(?:(?:please|can you|could you|would you|peux.tu|pourrais.tu|pouvez.vous|s.il vous plait|s.il te plait)\s+)*(?:write|draft|compose|create|give me|prepare|propose|ecris|redige\w*)\b', s)
    if draft and re.search(r'\b(?:message|email|e.mail|courriel|note|reminder|rappel)\b', s):
        source = re.search(r'\b(?:based on|using|from my|from the|according to|selon|d.apres|base sur|basee sur|'
                           r'file|document|folder|fichier|dossier|quotation|quote|devis|client|customer)\b', s)
        recipient = re.search(r'\b(?:to|client|customer|pour)\s+[A-ZÀ-ÖØ-Þ][\wÀ-ÿ.-]+', text)
        reminder = re.search(r'\b(?:reminder|rappel)\b', s)
        if not source and (reminder or not _identifiers(text) and not recipient):
            return False
    if _identifiers(text) and re.search(r'\b(?:find|locate|search|read|open|copy|invoice|quote|quotation|file|document|folder|facture|devis|fichier|dossier|trouve\w*|cherche\w*|ouvrir|copier)\b', s):
        return True
    if re.search(r'\b(?:create|make|creer|cree)\b.{0,35}\b(?:folder|directory|dossier|repertoire)\b', s):
        return True
    verbs = re.search(r'\b(?:find|locate|search|look for|look through|list|show|read|open|copy|duplicate|'
                      r'retrieve|fetch|send|delete|remove|rename|move|edit|modify|create|make|summari[sz]e|'
                      r'what(?: is| does| are|\x27s)|where(?: is| are| did|\x27s)|'
                      r'trouve\w*|cherche\w*|recherche\w*|lis|lire|ouvre\w*|ouvrir|copie\w*|'
                      r'envoie\w*|envoyer|supprime\w*|supprimer|renomme\w*|renommer|deplace\w*|dupliqu\w*|'
                      r'modifie\w*|resum\w*|quel\w*|ou (?:est|sont))\b', s)
    document_noun = re.search(r'\b(?:files?|documents?|folders?|directories|notes?|reports?|spreadsheets?|'
                              r'invoices?|quotes?|quotations?|pdfs?|contracts?|agreements?|receipts?|memos?|'
                              r'tax returns?|fichiers?|dossiers?|repertoires?|contrats?|recus?|'
                              r'rapports?|factures?|devis)\b', s)
    document_path = re.search(r'(?:^|\s)(?:~/|/home/|/mnt/)[^\s]+|\b[\w.-]+\.(?:txt|md|csv|log|pdf|docx?|xlsx?)\b', s)
    if (_summary_requested(text) and (document_path or _summary_ids(text) or
            re.search(r'\b(?:meeting notes|meeting minutes|compte[- ]rendu|notes de reunion)\b', s))):
        return True
    if verbs and (document_noun or document_path):
        return True
    context = re.search(r'\b(?:my|our|file|files|document|documents|folder|dossier|fichier|mes|mon|ma|notre|liste|list|according|selon|next week|semaine prochaine|follow.up|relance)\b', s)
    if _kind(text) and context:
        return True
    personal_file = re.search(r'\b(?:my|our|mes|mon|ma|notre)\s+(?:[\w-]+\s+){0,4}(?:documents?|files?|folders?|notes|dossiers?|fichiers?)\b', s)
    retrieval = re.search(r'\b(?:find|locate|search|read|summari[sz]e|what|show|trouve\w*|cherche\w*|lis|lire|resum\w*|quel\w*)\b', s)
    return bool(personal_file and retrieval)


def _state_path(state_dir) -> Path:
    if state_dir is not None:
        return Path(state_dir)
    base = os.environ.get('XDG_STATE_HOME', '')
    return (Path(base) if base and os.path.isabs(base) else Path.home() / '.local' / 'state') / 'herizon' / 'rc-documents'


def _check_private_file(fd: int) -> None:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077:
        raise PermissionError('unsafe document permission state')


@contextmanager
def _locked_state(state_dir):
    path = _state_path(state_dir)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('unsafe document permission directory')
    flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open(str(path / 'lock'), flags, 0o600)
    try:
        _check_private_file(fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield path
    finally:
        os.close(fd)


def _load(path: Path) -> list[dict]:
    try:
        fd = os.open(str(path / 'scope.json'), os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except FileNotFoundError:
        return []
    try:
        _check_private_file(fd)
        if os.fstat(fd).st_size > 65536:
            raise ValueError('document permission state is too large')
        with os.fdopen(fd, 'r', encoding='utf-8') as handle:
            fd = -1
            data = json.load(handle)
    finally:
        if fd != -1:
            os.close(fd)
    if type(data) is not dict or set(data) != {'version', 'roots'} or data['version'] != 1 or type(data['roots']) is not list or len(data['roots']) > MAX_ROOTS:
        raise ValueError('invalid document permission state')
    seen = set()
    identities = set()
    for row in data['roots']:
        if (type(row) is not dict or set(row) not in ({'path', 'device', 'inode', 'read'}, {'path', 'device', 'inode', 'read', 'grant_id'}) or
                type(row['path']) is not str or not os.path.isabs(row['path']) or
                type(row['device']) is not int or type(row['inode']) is not int or
                type(row['read']) is not bool or row['path'] in seen or (row['device'], row['inode']) in identities):
            raise ValueError('invalid document permission entry')
        # Pre-RC4 records had no epoch. They keep a stable sentinel until the
        # first permission change; all new/regranted permissions get a nonce.
        row.setdefault('grant_id', 'legacy')
        if type(row['grant_id']) is not str or not re.fullmatch(r'(?:legacy|[0-9a-f]{32})', row['grant_id']):
            raise ValueError('invalid document permission generation')
        if _folder_path(row['path']) != row['path'] or any(row['path'].startswith(other + '/') or other.startswith(row['path'] + '/') for other in seen):
            raise ValueError('invalid or overlapping document permission entry')
        seen.add(row['path'])
        identities.add((row['device'], row['inode']))
    return data['roots']


def _save(path: Path, roots: list[dict]) -> None:
    fd, name = tempfile.mkstemp(prefix='.scope-', dir=path)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            fd = -1
            json.dump({'version': 1, 'roots': roots}, handle, ensure_ascii=False, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path / 'scope.json')
    finally:
        if fd != -1:
            os.close(fd)
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def _folder_path(argument: str) -> str:
    if not argument or len(argument) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in argument):
        raise ValueError('Choose an absolute local directory')
    expanded = os.path.expanduser(argument)
    if not os.path.isabs(expanded) or '..' in expanded.split('/'):
        raise ValueError('Choose an absolute local directory without ..')
    # Linux treats //foo as /foo, while normpath preserves exactly two slashes.
    expanded = '/' + expanded.lstrip('/')
    path = os.path.normpath(expanded)
    if path == '/' or any(path == denied or path.startswith(denied + '/') for denied in _DENIED_ROOTS):
        raise ValueError('Choose a user-owned document folder, not a system directory')
    if any(_SECRET_PATH.search(part) for part in Path(path).parts[1:]):
        raise ValueError('Choose a non-hidden document folder outside credential locations')
    return path


def _open_root(path: str) -> tuple[int, os.stat_result]:
    # Opening each component prevents a symlinked ancestor from widening scope.
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in Path(path).parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.getuid():
            raise PermissionError('Choose a directory owned by your user')
        return fd, info
    except BaseException:
        os.close(fd)
        raise


def _matching_root(roots, path):
    return next((item for item in roots if item['path'] == path), None)


def _commands(text, roots, state, allow_changes):
    try:
        parts = shlex.split(text)
    except ValueError:
        return 'Could not parse that command. Quote paths containing spaces.'
    if len(parts) <= 1 or parts[1].casefold() in ('status', 'help'):
        scope = '\n'.join('• ' + row['path'] + (' — filename search and text reading' if row['read'] else ' — filename search only') for row in roots)
        return ('Document scope (separate from system search):\n' + (scope or 'No folders are permitted.') +
                '\nSearch/read permissions are separate. Read grants allow locally displaying cited text; no document text is sent to a model.\n'
                'Commands: /documents allow-search "/absolute/folder"; /documents allow-read "/absolute/folder"; '
                '/documents revoke-read "/absolute/folder"; /documents revoke "/absolute/folder"; /find <query>.')
    operation = parts[1].casefold()
    if operation not in {'allow-search', 'allow-read', 'revoke-read', 'revoke'} or len(parts) != 3:
        return 'Use /documents for scope and exact commands. Quote a path containing spaces.'
    if allow_changes is not True:
        return 'Folder permissions can change only through an explicit interactive document command.'
    path = _folder_path(parts[2])
    current = _matching_root(roots, path)
    if operation in ('revoke', 'revoke-read'):
        if current is None:
            return 'That folder has no document permission.'
        if operation == 'revoke':
            roots.remove(current)
            message = 'Revoked filename search and text reading for: ' + path
        else:
            current['read'] = False
            current['grant_id'] = secrets.token_hex(16)
            message = 'Revoked text reading for: ' + path + '. Filename search remains permitted.'
        _save(state, roots)
        return message
    fd, info = _open_root(path)
    os.close(fd)
    if current and (current['device'], current['inode']) != (info.st_dev, info.st_ino):
        return 'The folder identity changed. Revoke its old permission, then grant it again.'
    if operation == 'allow-search':
        if current:
            return 'This folder already permits filename search: ' + path
        if len(roots) >= MAX_ROOTS:
            return 'Remove a folder before adding another; the limit is 32.'
        if any((row['device'], row['inode']) == (info.st_dev, info.st_ino) for row in roots):
            return 'This folder identity is already permitted under another path.'
        if any(path.startswith(row['path'] + '/') or row['path'].startswith(path + '/') for row in roots):
            return 'Overlapping folders are not allowed. Revoke the existing parent or child grant first.'
        roots.append({'path': path, 'device': info.st_dev, 'inode': info.st_ino, 'read': False, 'grant_id': secrets.token_hex(16)})
        _save(state, roots)
        return ('Filename search permitted for: ' + path + '. File text remains unavailable. '
                'To also permit local cited excerpts, use /documents allow-read "' + path + '".')
    if current is None:
        return 'First use /documents allow-search "' + path + '" to select this folder.'
    if not current['read']:
        current['grant_id'] = secrets.token_hex(16)
    current['read'] = True
    _save(state, roots)
    return ('Local text reading and cited excerpts permitted for: ' + path +
            '. Document text is not sent to a model or stored by this document route.')


@dataclass(frozen=True)
class _Document:
    root: str
    relative: str
    lines: tuple[str, ...] | None
    digest: str | None

    @property
    def path(self):
        return self.root.rstrip('/') + '/' + self.relative


@dataclass
class _Scan:
    docs: list[_Document]
    incomplete: bool = False
    unavailable: bool = False
    search_only: bool = False
    visited_files: int = 0
    visited_dirs: int = 0
    bytes_read: int = 0
    mount_id: str | None = None
    folders: set[str] = field(default_factory=set)


def _mount_id(fd):
    # Bind mounts can share st_dev, so check the kernel mount identity too.
    with open('/proc/self/fdinfo/' + str(fd), encoding='ascii') as handle:
        for line in handle:
            if line.startswith('mnt_id:'):
                return line.split(':', 1)[1].strip()
    raise OSError(errno.ENOTSUP, 'mount identity unavailable')


def _read_file(directory_fd, name, info, scan):
    if info.st_size > MAX_FILE_BYTES or info.st_size < 0 or scan.bytes_read + info.st_size > MAX_TOTAL_BYTES:
        scan.incomplete = True
        return None
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory_fd)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
                (before.st_dev, before.st_ino) != (info.st_dev, info.st_ino) or before.st_size > MAX_FILE_BYTES or
                scan.bytes_read + before.st_size > MAX_TOTAL_BYTES or _mount_id(fd) != scan.mount_id):
            scan.incomplete = True
            return None
        data = b''
        while len(data) <= MAX_FILE_BYTES:
            part = os.read(fd, min(65536, MAX_FILE_BYTES + 1 - len(data)))
            if not part:
                break
            data += part
        after = os.fstat(fd)
        scan.bytes_read += len(data)
        if (len(data) > MAX_FILE_BYTES or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) !=
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            scan.incomplete = True
            return None
        if b'\x00' in data:
            return None
        try:
            content = data.decode('utf-8-sig', errors='strict')
        except UnicodeDecodeError:
            scan.incomplete = True
            return None
        if _contains_secret(content):
            return None
        return tuple(content.splitlines()), hashlib.sha256(data).hexdigest()
    finally:
        os.close(fd)


def _walk(fd, root, relative, depth, permitted_read, scan):
    scan.visited_dirs += 1
    if scan.visited_dirs > MAX_DIRS:
        scan.incomplete = True
        return
    try:
        with os.scandir(fd) as iterator:
            entries = []
            for entry in iterator:
                if len(entries) >= MAX_ENTRIES:
                    scan.incomplete = True
                    break
                entries.append(entry.name)
        for name in sorted(entries):
            if _SECRET_PATH.search(name) or any(ord(c) < 32 or ord(c) == 127 for c in name):
                continue
            rel = relative + '/' + name if relative else name
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if info.st_dev != root['device'] or info.st_uid != os.getuid():
                    scan.incomplete = True
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if depth >= MAX_DEPTH:
                        scan.incomplete = True
                        continue
                    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                    try:
                        opened = os.fstat(child)
                        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino) or _mount_id(child) != scan.mount_id:
                            scan.incomplete = True
                        else:
                            scan.folders.add(_normal(name))
                            _walk(child, root, rel, depth + 1, permitted_read, scan)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode) and Path(name).suffix.casefold() in TEXT_EXTENSIONS:
                    scan.visited_files += 1
                    if scan.visited_files > MAX_FILES:
                        scan.incomplete = True
                        return
                    if info.st_nlink != 1:
                        scan.incomplete = True
                        continue
                    if permitted_read:
                        result = _read_file(fd, name, info, scan)
                        if result is not None:
                            lines, digest = result
                            scan.docs.append(_Document(root['path'], rel, lines, digest))
                    else:
                        # O_PATH checks identity and mount without opening file content.
                        meta_fd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                        try:
                            current = os.fstat(meta_fd)
                            if ((current.st_dev, current.st_ino) != (info.st_dev, info.st_ino) or
                                    not stat.S_ISREG(current.st_mode) or _mount_id(meta_fd) != scan.mount_id):
                                scan.incomplete = True
                            else:
                                scan.docs.append(_Document(root['path'], rel, None, None))
                        finally:
                            os.close(meta_fd)
            except OSError:
                scan.incomplete = True
    except OSError:
        scan.incomplete = True


def _scan_roots(roots):
    scan = _Scan([])
    for root in roots:
        try:
            fd, info = _open_root(root['path'])
            try:
                if (info.st_dev, info.st_ino) != (root['device'], root['inode']):
                    scan.unavailable = True
                    continue
                scan.mount_id = _mount_id(fd)
                scan.search_only |= not root['read']
                _walk(fd, root, '', 0, root['read'], scan)
            finally:
                os.close(fd)
        except OSError:
            scan.unavailable = True
    return scan


def _contains_id(value, identifier):
    # Filenames commonly prefix an identifier with a dash (facture-ABC-123).
    # Keep the trailing boundary strict so ABC-123 does not match ABC-1234.
    return bool(re.search(r'(?<!\w)' + re.escape(identifier) + r'(?![\w-])', value, re.I))


def _kind_in(value, kind):
    # Separators in filenames are words, not part of category names. Match
    # whole words so facture does not match manufacture or devis/devise.
    value = re.sub(r'[-_]+', ' ', _normal(value))
    return any(re.search(r'(?<!\w)' + re.escape(word) + r'(?!\w)', value) for word in _KINDS[kind])


def _explicit_document_kind(doc, kind):
    # A clear filename or first-line title wins over incidental mentions in
    # later lines. Keep bullet items out of the title classifier.
    named = {item for item in _KINDS if _kind_in(Path(doc.relative).name, item)}
    if named:
        return kind in named
    headings = [line for line in (doc.lines or ()) if line.strip()][:5]
    def title_kinds(line):
        if re.match(r'^\s*[-*+]\s+', line):
            return set()
        line = re.sub(r'[-_]+', ' ', _normal(line)).strip()
        line = re.sub(r'^(?:[#>]+\s*)?(?:(?:document type|type de document|type)\s*:\s*)?(?:(?:a|an|the|un|une|le|la)\s+)?', '', line)
        return {item for item in _KINDS if any(re.match(re.escape(word) + r'(?!\w)', line) for word in _KINDS[item])}
    first = title_kinds(headings[0]) if headings else set()
    if first:
        return kind in first
    return any(kind in title_kinds(line) for line in headings[1:])


def _document_has_kind(doc, kind):
    if _explicit_document_kind(doc, kind):
        return True
    # A task list mentioning an invoice remains a task list. An otherwise
    # untyped document mentioning a category may be relevant, so retain it as
    # an ambiguous candidate instead of silently suppressing its contents.
    if any(_explicit_document_kind(doc, other) for other in _KINDS if other != kind):
        return False
    return any(_kind_in(line, kind) for line in (doc.lines or ()))


_QUERY_IGNORED = _STOP | frozenset('is are was were does do did how much me can could would you '
    'give tell show get please about based on from using my the an a this that my our all more '
    'write draft compose email e mail professional follow up reminder summarize summarise summary '
    'next week due dus dues according list task tasks tasklist note notes meeting meetings minutes quote '
    'quotes quotation quotations invoice invoices facture factures devis reunion reunions compte '
    'rendu tache taches first last one two three four five sentence sentences '
    'redige rediger ecris ecrire courriel relance resumee selon prochaine semaine qui que quelle quel '
    'combien une un du de la le les des dans mon ma mes notre est sont et en les fichiers '
    'folder folders directory directories dossier dossiers montant total name named called '
    'trouve trouver cherchez chercher recherche rechercher lis lire montre montrer moi '
    'professionnel professionnelle professionnels professionnelles suivi price prix check french francais '
    'peux tu pouvez vous pourrais resumer resumez trois phrases english anglais say'.split())


def _query_terms(query, *, _original=None):
    original = query if _original is None else _original
    text = query
    if re.match(r'(?i)^\s*(?:summari[sz]e|resum\w*)\b', _normal(text)) and ':' in text:
        prefix, _, instruction = text.partition(':')
        if _kind(prefix) and re.match(r'\s*(?:focus|concentrate|concentre|axer)\b', _normal(instruction)):
            text = prefix
    for identifier in _summary_ids(original):
        text = re.sub(r'(?<![\w-])' + re.escape(identifier) + r'(?![\w-])', ' ', text, flags=re.I)
    text = _normal(text)
    text = re.sub(r'\b\d+\s*[- ]\s*(?:sentences?|phrases?)\b', ' ', text)
    if _summary_requested(original) and (_kind(original) or _summary_ids(original)):
        text = re.sub(r'\b(?:highlights|synthese|donne|resume|resumons)\b', ' ', text)
    # French résumé as an imperative is different from an English résumé file.
    if re.match(r'(?i)^\s*(?:résume|résumer|résumez)\b', original):
        text = re.sub(r'^\s*resume\w*\b', ' ', text, count=1)
    text = re.sub(r'\b(?:base|basee|bases|basees)\s+sur\b', ' ', text)
    # "open invoices" is a document state, but "open source" is a search term.
    text = re.sub(r'\bopen\s+(?=(?:invoice|invoices|task|tasks)\b)', ' ', text)
    # Folder descriptions locate the scope; they are not necessarily words in
    # the requested document itself.
    text = re.sub(r'\b(?:in|inside|within|dans)\s+(?:(?:my|our|the|mon|ma|le|la|notre)\s+)?(?:[\w-]+\s+){0,3}(?:folder|directory|dossier|repertoire)(?:\s+(?:autorise|selectionne|courant))?\b', ' ', text)
    return {word for word in re.findall(r'[^\W_]+', text) if (len(word) > 1 or word.isdigit()) and word not in _QUERY_IGNORED}


def _request_terms(query, *, explicit_find=False):
    """Remove recognized request phrasing, while retaining discriminating terms.

    Literal /find searches and quoted text outside folder names keep the
    existing keyword behavior.
    In particular, this does not drop arbitrary words merely because a document
    identifier matched: extra customer names and topics must still match.
    """
    if explicit_find:
        return _query_terms(query)
    text = _normal(query)
    folders = _folder_mentions(text)
    quoted = re.finditer(r'''"[^"]*"|[“”]|(?<!\w)'[^']+'(?!\w)''', text)
    if any(not any(start <= match.start() and match.end() <= end and name != '\0'
                   for start, end, name in folders) for match in quoted):
        return _query_terms(query)
    text = re.sub(r'\b(?:among|amongst|parmi)\s+(?:(?:my|our|the|mes|nos|les)\s+)?'
                  r'(?:documents?|files?|fichiers?)\b', ' ', text)
    # Remove a storage verb only when it directly governs a folder phrase;
    # otherwise it may be an actual distinguishing search term.
    boundary = len(text) + 1
    spans = _folder_mentions(text) + [(m.start(), m.end(), '') for m in _GENERIC_FOLDER.finditer(text)]
    for start,end,name in reversed(sorted(spans)):
        if name == '\0' or end > boundary:
            continue
        verb = re.search(r'\b(?:saved|stored|kept|filed|located|enregistree?s?|'
                         r'stockee?s?|classee?s?|situee?s?)\s+$', text[:start])
        cut = verb.start() if verb else start
        text = text[:cut] + ' ' + text[end:]
        boundary = cut
    if _summary_requested(query):
        text = re.sub(r'\b(?:short|brief|concise|quick)\s+(?=summary\b)', ' ', text)
    kind = _kind(query)
    is_question = re.search(r'\b(?:what|how much|tell me|show me|quel|quelle|combien)\b', text)
    if (kind == 'invoice' and is_question and
            re.search(r'\b(?:amount|total|price|montant|prix)\b', text) and
            not re.search(r'\b(?:not|without|excluding|excl|sans|hors)\b', text)):
        text = re.sub(r'\b(?:full|gross|complete|final)\s+(?=(?:amount|total|price)\b)', ' ', text)
        text = re.sub(r'\b(?:including|inclusive of|with)\s+(?:sales\s+)?(?:tax(?:es)?|vat)\b', ' ', text)
        text = re.sub(r'\b(?:toutes?\s+taxes?\s+comprises?|taxes?\s+incluses?|tva\s+comprise)\b', ' ', text)
    if (kind == 'tasks' and re.search(r'\b(?:next week|semaine prochaine)\b', text) and
            re.search(r'\b(?:which|what|quels?|quelles?)\b', text)):
        text = re.sub(r'\bliste\s+(?=d(?:e|es)\s+taches?\b)', ' ', text)
        text = re.sub(r'\b(?:have|has|with|ont|ayant|avec)\s+(?:(?:a|an|une?|des)\s+)?'
                      r'(?:deadlines?|due dates?|echeances?|dates? limites?)\b', ' ', text)
        text = re.sub(r'\b(?:are|is)\s+(?:scheduled|planned)\s+(?:for\s+)?(?=next week\b)', ' ', text)
    return _query_terms(text, _original=query)


def _file_selectors(query):
    extensions = r'(?:txt|md|csv|log|pdf|docx?|xlsx?)'
    quoted = [m for m in re.finditer(r'''(?<!\w)(["'])([^"']+)\1''', query)
              if re.search(r'\.' + extensions + r'$', m.group(2), re.I) or m.group(2).startswith(('/', '~/', './', '../'))]
    selectors = [m.group(2) for m in quoted]
    masked = list(query)
    for match in quoted:
        masked[match.start():match.end()] = ' ' * (match.end() - match.start())
    pattern = r'''(?<![\w/])((?:~/|\.\./|\./|/)?(?:[^\s/"'()]+/)*[^\s/"'()]+\.''' + extensions + r''')(?!\w)'''
    named = list(re.finditer(pattern, ''.join(masked), re.I))
    selectors.extend(m.group(1) for m in named)
    for match in named:
        masked[match.start():match.end()] = ' ' * (match.end() - match.start())
    path_pattern = r'''(?<![\w/])((?:~/|\.\./|\./|/)(?:[^\s/"'()]+/)*[^\s/"'()]+?)(?=$|[\s?.,;!"'()])'''
    selectors.extend(m.group(1) for m in re.finditer(path_pattern, ''.join(masked)))
    return selectors


_FOLDER_GENERIC = {'my', 'our', 'the', 'mon', 'ma', 'le', 'la', 'notre', 'approved', 'permitted',
                   'selected', 'current', 'autorise', 'selectionne', 'de', 'du', 'des',
                   'documents', 'fichiers', 'courant'}
_FOLDER_BEFORE = re.compile(r'\b(?:in|inside|within|dans)\s+(?:(?:my|our|the|mon|ma|le|la|notre)\s+)?'
                            r'((?:[\w-]+\s+){1,3})(?:folder|directory|dossier|repertoire)\b')
_FOLDER_BEFORE_QUOTED = re.compile(r'''\b(?:in|inside|within|dans)\s+(?:(?:my|our|the|mon|ma|le|la|notre)\s+)?(?:"([\w-]+(?:\s+[\w-]+)*)"|'([\w-]+(?:\s+[\w-]+)*)')\s+(?:folder|directory|dossier|repertoire)\b''')
_FOLDER_QUOTE_START = re.compile(r'''\b(?:in|inside|within|dans)\s+(?:(?:my|our|the|mon|ma|le|la|notre)\s+)?(["'“])''')
_FOLDER_QUOTE_SUFFIX = re.compile(r'\s+(?:(?:approved|permitted|selected|current|autorise|selectionne|documents|fichiers|courant)\s+){0,2}(?:folder|directory|dossier|repertoire)\b')
_FOLDER_BEFORE_BAD = re.compile(r'''\b(?:in|inside|within|dans)\s+(?:(?:my|our|the|mon|ma|le|la|notre)\s+)?((?:(?!(?:in|inside|within|dans)\s)[^\s"'“”]+(?<![?,;!:])\s+){1,3})(?:folder|directory|dossier|repertoire)\b(?!\.[\w-])''')
_FOLDER_DRIVE_ONLY = re.compile(r'\b(?:in|inside|within|dans)\s+(?:(?:my|our|the|mon|ma|le|la|notre)\s+)?[a-z]:\s+(?:folder|directory|dossier|repertoire)\b')
_FOLDER_NAMED = re.compile(r'\b(?:(?:in|inside|within)\s+(?:(?:my|our|the)\s+)?'
                           r'(?:[\w-]+\s+){0,3}(?:folder|directory)\s+(?:named|called)|'
                           r'dans\s+(?:(?:mon|ma|le|la|notre)\s+)?'
                           r'(?:[\w-]+\s+){0,3}(?:dossier|repertoire)\s+(?:nomme|appele))\b\s*')
_FOLDER_NAME = re.compile(r'''(?:"([\w-]+(?:\s+[\w-]+)*)"|'([\w-]+(?:\s+[\w-]+)*)'|([\w-]+)(?![\w/\\-]|\.(?:[\w-]|/|\\|\.)))''')
_FOLDER_BARE_FR = re.compile(r'\bdans\s+(?:(?:mon|ma|le|la|notre)\s+)?'
                             r'(?:dossier|repertoire)\b\s*')
_FOLDER_TAIL = {'please', 'for',
                'with', 'to', 'about', 'from', 'on', 'pour', 'avec', 'sur', 'selon'}
_FOLDER_CONNECTOR = {'in', 'en', 'inside', 'within', 'dans', 'and', 'or', 'et', 'ou'}
_FOLDER_FORMAT_TAIL = re.compile(r'(?:\s+(?:in|en)\s+(?:english|anglais|french|francais|'
                                 r'\d+\s*[- ]\s*(?:sentences?|phrases?)))+\s*[?.!,;:]*\s*')
_GENERIC_FOLDER = re.compile(r'\b(?:in|inside|within|dans)\s+(?:(?:my|our|the|mon|ma|le|la|notre)\s+)?'
                             r'(?:(?:approved|permitted|selected|current|autorise|selectionne|documents|fichiers|courant)\s+){0,2}'
                             r'(?:folder|directory|dossier|repertoire)(?:\s+(?:autorise|selectionne|courant))?\b')


def _folder_mentions(query):
    """Find explicit folder constraints, failing closed on unclear names."""
    text = _normal(query)
    mentions = []
    continuations = []
    def add(start, end, name, restrict_tail=False):
        tail = re.match(r'\s+([\w-]+)', text[end:])
        expected = None
        if tail:
            word = tail.group(1)
            format_modifier = _FOLDER_FORMAT_TAIL.fullmatch(text[end:])
            if format_modifier:
                pass
            elif word in _FOLDER_CONNECTOR:
                expected = end + tail.start(1)
                if word in {'and', 'or', 'et', 'ou'}:
                    after = end + tail.end(1)
                    spaces = re.match(r'\s+', text[after:])
                    expected = after + len(spaces.group()) if spaces else -1
            elif restrict_tail and word not in _FOLDER_TAIL:
                name = '\0'
        index = len(mentions)
        mentions.append((start, end, name))
        if expected is not None:
            continuations.append((index, expected))
    for match in _FOLDER_BEFORE.finditer(text):
        words = [word for word in match.group(1).split() if word not in _FOLDER_GENERIC]
        if words:
            add(match.start(), match.end(), ' '.join(words))
    for match in _FOLDER_BEFORE_BAD.finditer(text):
        if any(re.search(r'^[a-z]:|[/\\]|\.(?:[\w/\\.-])|^\.$', word) for word in match.group(1).split()):
            mentions.append((match.start(), match.end(), '\0'))
    for match in _FOLDER_DRIVE_ONLY.finditer(text):
        mentions.append((match.start(), match.end(), '\0'))
    quoted = list(_FOLDER_BEFORE_QUOTED.finditer(text))
    for match in quoted:
        add(match.start(), match.end(), match.group(1) or match.group(2))
    for prefix in _FOLDER_QUOTE_START.finditer(text):
        delimiter = '”' if prefix.group(1) == '“' else prefix.group(1)
        line_end = text.find('\n', prefix.end())
        line_end = len(text) if line_end < 0 else line_end
        closing = text.find(delimiter, prefix.end(), line_end)
        if closing >= 0:
            suffix = _FOLDER_QUOTE_SUFFIX.match(text, closing + 1)
            if suffix and not any(match.start() == prefix.start() and match.end() == suffix.end() for match in quoted):
                mentions.append((prefix.start(), suffix.end(), '\0'))
        elif re.search(r'\s+(?:folder|directory|dossier|repertoire)\b', text[prefix.end():line_end]):
            mentions.append((prefix.start(), prefix.end(), '\0'))
    named_prefixes = list(_FOLDER_NAMED.finditer(text))
    for prefix in named_prefixes:
        value = _FOLDER_NAME.match(text, prefix.end())
        if not value:
            mentions.append((prefix.start(), prefix.end(), '\0'))
            continue
        name = next(group for group in value.groups() if group is not None)
        add(prefix.start(), value.end(), name, restrict_tail=value.group(3) is not None)
    for prefix in _FOLDER_BARE_FR.finditer(text):
        value = _FOLDER_NAME.match(text, prefix.end())
        if not value:
            if re.match(r'''["'“”/~\\]|[\w-]|\.(?:[\w-]|/|\\|\.)''', text[prefix.end():]):
                mentions.append((prefix.start(), prefix.end(), '\0'))
            continue
        name = next(group for group in value.groups() if group is not None)
        if name in {'de', 'du', 'des'}:
            mentions.append((prefix.start(), value.end(), '\0'))
            continue
        if name in _FOLDER_CONNECTOR:
            mentions.append((prefix.start(), value.end(), '\0'))
            continue
        if name in _FOLDER_GENERIC | _FOLDER_TAIL | {'nomme', 'appele'}:
            continue
        add(prefix.start(), value.end(), name, restrict_tail=value.group(3) is not None)
    marker = r'\b(?:folder|directory|dossier|repertoire)\s+(?:[\w-]+\s+){0,3}(?:named|called|nomme|appele)\b'
    for match in re.finditer(marker, text):
        if not any(prefix.start() <= match.start() and prefix.end() >= match.end() for prefix in named_prefixes):
            mentions.append((match.start(), match.end(), '\0'))
    for index, expected in reversed(continuations):
        if not any(start == expected and name != '\0' for start, _, name in mentions):
            start, end, _ = mentions[index]
            mentions[index] = (start, end, '\0')
    return sorted(mentions)


def _folder_constraint(query):
    found = list(dict.fromkeys(name for _, _, name in _folder_mentions(query)))
    # Two differently named folders express an ambiguous scope. NUL cannot
    # occur in a path, so neither retrieval nor action selection can match it.
    return '\0' if '\0' in found or len(found) > 1 else found[0] if found else None


def _french_folder_topic(query):
    """A narrow generic search where 'dossier de X' may describe a topic."""
    match = re.fullmatch(r'\s*(?:trouve|trouver|cherche|chercher|recherche|rechercher)\s+'
                         r'(?:les|mes|des)\s+(?:fichiers?|documents?)\s+dans\s+'
                         r'(?:mon|notre|le|la)\s+(?:dossier|repertoire)\s+de\s+'
                         r'([\w-]+)\s*[?.!]*\s*', _normal(query))
    if not match or _identifiers(query) or _file_selectors(query):
        return None
    return match.group(1)


def _in_named_folder(doc, folder):
    components = [Path(doc.root).name, *Path(doc.relative).parts[:-1]]
    # A similarly named folder is not the folder the user named.
    return any(_normal(part) == folder for part in components)


def _selector_matches(doc, selector):
    if '\\' in selector or '..' in selector.split('/'):
        return False
    if selector.startswith(('~/', '/')):
        expected = os.path.normpath(os.path.expanduser(selector))
        return expected == os.path.normpath(doc.path)
    selector = os.path.normpath(selector)
    relative = os.path.normpath(doc.relative)
    if '/' in selector:
        return relative == selector or relative.endswith('/' + selector)
    return Path(doc.relative).name.casefold() == selector.casefold()


def _matches(query, docs, *, explicit_find=False, folder_override=None):
    ids = list(dict.fromkeys(value.casefold() for value in _summary_ids(query)))
    if len(ids) > 1:
        return [], 'multiple-identifiers'
    # Explicit path components must agree; a matching basename under a
    # different folder is not the requested file.
    folder = folder_override if folder_override is not None else _folder_constraint(query)
    if folder:
        docs = [doc for doc in docs if _in_named_folder(doc, folder)]
    selectors = _file_selectors(query)
    if selectors:
        matched = [[doc for doc in docs if _selector_matches(doc, item)] for item in selectors]
        if any(not group for group in matched):
            return [], None
        return list(dict.fromkeys(doc for group in matched for doc in group)), None
    kind = _kind(query)
    if _summary_requested(query) and _kind_in(query, 'meeting'):
        kind = 'meeting'
    if ids:
        identifier = ids[0]
        candidates = [d for d in docs if _contains_id(d.relative, identifier) or
                      (d.lines is not None and any(_contains_id(line, identifier) for line in d.lines))]
    elif kind:
        candidates = list(docs)
    else:
        candidates = list(docs)
    if kind:
        candidates = [d for d in candidates if _document_has_kind(d, kind)]
    terms = _request_terms(query, explicit_find=explicit_find)
    if folder_override is not None:
        terms.difference_update(re.findall(r'[^\W_]+', _normal(folder_override)))
    if not terms and not ids and not kind and folder_override is None:
        return [], 'no-terms'
    def contains_terms(doc):
        haystack = _normal(doc.relative + '\n' + '\n'.join(doc.lines or ()))
        tokens = set(re.findall(r'[^\W_]+', haystack))
        return terms.issubset(tokens)
    return [doc for doc in candidates if contains_terms(doc)], None


def _clean_line(line):
    if _contains_secret(line):
        return '[redacted: credential-like text]'
    clean = ''.join(ch if ch == '\t' or ord(ch) >= 32 and ord(ch) != 127 else ' ' for ch in line).strip()
    return clean[:600] + (' … [truncated]' if len(clean) > 600 else '')


def _citation(doc, number):
    return '[' + doc.path + ':' + str(number) + ']'


def _line_score(kind, line, query):
    s = _normal(line)
    markers = {
        'invoice': ('total', 'gross', 'ttc', 'net', 'ht', 'vat', 'tva', 'tax', 'amount', 'montant', 'due'),
        'quote': ('quote', 'quotation', 'devis', 'client', 'customer', 'objet', 'subject', 'migration', 'total', 'ttc', 'vat', 'amount'),
        'meeting': ('deadline', 'date', 'due', 'before', 'avant', 'echeance', 'budget', 'lead', 'responsable', 'migration', 'decision', 'action'),
        'tasks': ('due', 'date', 'deadline', 'tache', 'task', 'echeance'),
    }.get(kind, ())
    score = sum(1 for word in markers if word in s)
    score += sum(1 for word in re.findall(r'[\w-]{3,}', _normal(query)) if word not in _STOP and word in s)
    return score


def _passages(doc, query, kind, count=8):
    if doc.lines is None:
        return []
    scored = [(i, line, _line_score(kind, line, query)) for i, line in enumerate(doc.lines, 1) if line.strip()]
    chosen = sorted(scored, key=lambda item: (-item[2], item[0]))[:count]
    return [(i, line) for i, line, _ in sorted(chosen)]


_AMOUNT = re.compile(r'(?<![\w\d])(?P<before>[-−])?\s*(?:€\s*)?(?P<after>[-−])?\s*'
                     r'(?P<number>\d{1,3}(?:[ .\u00a0\u202f,]\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)'
                     r'\s*(?:€|EUR|euros?)?(?!\w)', re.I)


def _decimal(raw):
    raw = raw.replace('−', '-').replace(' ', '').replace('\u00a0', '').replace('\u202f', '')
    if ',' in raw and '.' in raw:
        decimal = ',' if raw.rfind(',') > raw.rfind('.') else '.'
        raw = raw.replace('.' if decimal == ',' else ',', '').replace(decimal, '.')
    elif ',' in raw or '.' in raw:
        mark = ',' if ',' in raw else '.'
        pieces = raw.split(mark)
        raw = ''.join(pieces) if len(pieces) > 2 or len(pieces[-1]) == 3 else '.'.join(pieces)
    try:
        return Decimal(raw)
    except InvalidOperation:
        return None


def _amount_on(line):
    # Extract only after the label delimiter; percentages are not monetary values.
    segment = re.split(r'[:=]', line, maxsplit=1)[-1]
    matches = list(_AMOUNT.finditer(segment))
    matches = [m for m in matches if not re.match(r'\s*%', segment[m.end():])]
    if len(matches) != 1:
        return None
    m = matches[0]
    if m.group('before') and m.group('after'):
        return None
    return _decimal(('-' if m.group('before') or m.group('after') else '') + m.group('number'))


def _amount_category(line):
    s = _normal(line)
    if re.search(r'\b(?:intracommunautaire|vat id|tax id|registration|payment terms|conditions? de paiement)\b', s):
        return None
    # Net labels must precede generic "montant total" and VAT/tax words.
    if re.search(r'\b(?:ht|net|subtotal|sous.total|hors taxes?)\b|\b(?:total\s*)?\(?\s*excl(?:uding)?\.?\s*(?:vat|tax)\s*\)?', s):
        return 'net'
    if re.search(r'\b(?:ttc|gross|grand total|total (?:including|incl|with)|amount due|montant total|total a payer)\b|\btotal\s*\(\s*incl(?:uding)?\.?\s*(?:vat|tax)(?:\s*,[^)]{0,100})?\s*\)', s):
        return 'gross'
    if re.search(r'\b(?:vat|tva|tax|taxe)\b', s):
        return 'tax'
    if re.search(r'^\s*total\s*[:=]', s):
        return 'gross'
    return None


def _invoice_result(doc, query, french):
    categories = {'gross': [], 'net': [], 'tax': []}
    for i, line in enumerate(doc.lines or (), 1):
        category = _amount_category(line)
        amount = _amount_on(line) if category else None
        if category and amount is not None:
            categories[category].append((i, line, amount))
    out = []
    gross = categories['gross']
    marked = None
    if len(gross) == 1:
        i, line, _ = gross[0]
        out.append(('Total indiqué : ' if french else 'Printed total: ') + _clean_line(line) + ' ' + _citation(doc, i))
        requested = _normal(query)
        inclusive = re.search(r'\b(?:including|inclusive of|with)\s+(?:sales\s+)?(?:tax(?:es)?|vat)\b|'
                              r'\b(?:gross|ttc|toutes?\s+taxes?\s+comprises?|taxes?\s+incluses?|tva\s+comprise)\b', requested)
        marked = re.search(r'\b(?:ttc|gross)\b|'
                           r'\b(?:including|incl\.?|inclusive\s+of)\s+(?:sales\s+)?(?:tax(?:es)?|vat)\b|'
                           r'\bwith\s+(?:sales\s+)?(?:tax(?:es)?|vat)\b|'
                           r'\b(?:taxes?|vat|tva)\s+(?:included|incluse|incluses?)\b|'
                           r'\btva\s+comprise\b|\btoutes?\s+taxes?\s+comprises?\b', _normal(line))
        tax_term = r'(?:sales\s+)?(?:tax(?:es)?|vat|tva)'
        article = r'(?:(?:the|les|la|all|toutes?)\s+)?'
        negator = r'(?:not|no|non|without|sans|hors|excl(?:uding|u(?:e|es|s)?)?\.?)'
        inclusion = r'(?:including|incl\.?|inclusive\s+of|exclusive\s+of|with)'
        direct = r'\b' + negator + r'\s+' + article + r'(?:ttc\b|gross\b|(?:' + inclusion + r'\s+)?' + article + tax_term + r'\b)'
        coordinated_start = r'(?:(?:not|no|non)\s+' + inclusion + r'|(?:without|sans|hors|excl(?:uding)?\.?|exclusive\s+of))'
        coordinated = (r'\b' + coordinated_start + r'\s+[^,;:()]{0,30}\b(?:and|or|et|ou|ni)\s+'
                       + article + tax_term + r'\b(?!\s+(?:(?:is|are)\s+)?(?:included|incluse?s?|comprise?s?)\b)')
        exclusive = r'\bexclusive\s+of\s+' + article + tax_term + r'\b'
        postposed = (r'\b' + tax_term + r'\s+(?:(?:is|are)\s+)?'
                      r'(?:(?:not|non)\s+(?:included|incluse?s?|comprise?s?)|excluded|exclue?s?)\b')
        negated_tax = re.search('|'.join((direct, coordinated, exclusive, postposed)), _normal(line))
        if negated_tax:
            marked = None
        if inclusive and not marked:
            out.append('La source ne précise pas clairement que ce total comprend les taxes.' if french else
                       'The source does not clearly state that this total includes tax.')
    elif len(gross) > 1:
        out.append('Plusieurs totaux figurent dans le document ; vérifiez le bon montant.' if french else 'Multiple total lines appear; check which total applies.')
    else:
        out.append('Je ne vois pas de ligne de total clairement indiquée dans ce document.' if french else 'I could not identify a clearly printed total line in this document.')
    def currency(line):
        s = _normal(line)
        detected = {name for pattern, name in ((r'€|\beur\b|\beuros?\b', 'EUR'), (r'\$|\busd\b', 'USD'), (r'£|\bgbp\b', 'GBP')) if re.search(pattern, s)}
        return next(iter(detected)) if len(detected) == 1 else None
    if (all(len(categories[key]) == 1 and categories[key][0][2] is not None for key in ('gross', 'net', 'tax')) and
            len({currency(categories[key][0][1]) for key in ('gross', 'net', 'tax')}) == 1 and currency(categories['gross'][0][1]) is not None and
            marked):
        gross_v, net_v, tax_v = (categories[k][0][2] for k in ('gross', 'net', 'tax'))
        if gross_v != net_v + tax_v:
            out.append(('Écart : le montant HT plus la TVA ne correspond pas au total indiqué.' if french else 'Discrepancy: net plus tax does not equal the printed total.') +
                       ' ' + ' '.join(_citation(doc, categories[k][0][0]) for k in ('net', 'tax', 'gross')))
    return out


_MONTHS = {'january': 1, 'janvier': 1, 'february': 2, 'fevrier': 2, 'march': 3, 'mars': 3,
           'april': 4, 'avril': 4, 'may': 5, 'mai': 5, 'june': 6, 'juin': 6, 'july': 7, 'juillet': 7,
           'august': 8, 'aout': 8, 'september': 9, 'septembre': 9, 'october': 10, 'octobre': 10,
           'november': 11, 'novembre': 11, 'december': 12, 'decembre': 12}


def _dates(line):
    s = _normal(line)
    found = []
    for y, m, d in re.findall(r'\b(20\d{2})-(\d{1,2})-(\d{1,2})\b', s):
        try:
            found.append(date(int(y), int(m), int(d)))
        except ValueError:
            pass
    # Numeric slash dates are ambiguous without an explicit locale, so do not infer them.
    for d, mon, y in re.findall(r'\b(\d{1,2})\s+([a-z]+)\s+(20\d{2})\b', s):
        if mon in _MONTHS:
            try:
                found.append(date(int(y), _MONTHS[mon], int(d)))
            except ValueError:
                pass
    for mon, d, y in re.findall(r'\b([a-z]+)\s+(\d{1,2}),?\s+(20\d{2})\b', s):
        if mon in _MONTHS:
            try:
                found.append(date(int(y), _MONTHS[mon], int(d)))
            except ValueError:
                pass
    return found


def _meeting_deadline(text):
    """Recognize a due date only when a marker directly governs a single valid date."""
    s = _normal(text)
    if (len(_dates(s)) != 1 or re.search(r'\d\s*/\s*\d', s) or
            re.search(r"\b(?:no|not|never|without|cancelled|canceled|was|had|pas|aucun\w*|sans|annul\w*)\b", s)):
        return False
    date_text = (r'(?:20\d{2}-\d{1,2}-\d{1,2}|\d{1,2}\s+[a-z]+\s+20\d{2}|'
                 r'[a-z]+\s+\d{1,2},?\s+20\d{2})')
    marker = re.search(r'\b(?:due(?: by| on| before)?|before|by|avant(?: le)?|pour le|'
                       r'deadline(?: is)?|echeance(?: le)?)\s+(' + date_text + r')\b', s)
    return bool(marker and marker.start() > 0 and _dates(marker[1]))


def _meeting_highlights(doc, french, query=''):
    """Choose up to six cited excerpts without resolving conflicts on the reader's behalf."""
    groups = (
        ('Décision', 'Decision', r'decisions?|resolutions?'),
        ('Action', 'Action', r'action(?: item)?s?|next steps?|follow[- ]ups?|tasks?|prochaines? etapes?|taches?|suivis?'),
        ('Calendrier', 'Schedule', r'deadlines?|due dates?|schedules?|timelines?|milestones?|echeances?|delais?|calendriers?|jalons?|dates? limites?'),
        ('Responsable', 'Owner', r'owners?|leads?|assigned to|responsables?|pilotes?|assigne[es]* a'),
        ('Budget', 'Budget', r'budgets?'),
        ('Risque', 'Risk', r'risks?|blockers?|risques?|blocages?'),
        ('Coût', 'Cost', r'costs?|couts?'),
        ('Conclusion', 'Outcome', r'outcomes?|conclusions?'),
        ('Accord', 'Agreement', r'accords?|agreements?'),
    )
    labels = [g[0 if french else 1] for g in groups] + ['Extrait' if french else 'Excerpt']
    excerpt = len(groups)
    parts = [[] for _ in labels]
    seen, protected = set(), False
    focus = re.search(r':\s*(?:focus(?: on)?|concentrate(?: on)?|concentre(?:-toi)?(?: sur)?|axer(?: sur)?)\s+(.+)', _normal(query))
    terms = _query_terms(focus[1]) if focus else set()
    focused = []
    for number, raw in enumerate(doc.lines or (), 1):
        if re.search(r'-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----', raw, re.I):
            protected = True
        if protected:
            if re.search(r'-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----', raw, re.I):
                protected = False
            continue
        if _contains_secret(raw):
            continue
        text = _clean_line(raw)
        if not text or text in seen or _contains_secret(text):
            continue
        seen.add(text)
        normal = _normal(text)
        if number == 1 and re.fullmatch(r'(?:#+\s*)?(?:meeting(?: notes| minutes)?|minutes|compte[- ]rendu|notes de reunion)'
                                       r'(?:\s+[a-z0-9-]*\d[a-z0-9-]*)?', normal):
            continue
        index, value = excerpt, text
        field = re.sub(r'^(?:#+\s*|[-*+•]\s+)', '', text)
        # Discard only paired Markdown emphasis enclosing the key or the key plus delimiter.
        field = re.sub(r'^(\*{1,2}|_{1,2})([^:=*_]{1,32}[:=]?)\1(?=\s*[:=]|\s|$)', r'\2', field)
        match = re.fullmatch(r'([^:=]{1,32})\s*[:=]\s*(.+)', field)
        if match:
            for i, (_, _, pattern) in enumerate(groups):
                if re.fullmatch(pattern, _normal(match[1]).strip()):
                    index = i
                    # Preserve weaker source labels in quoted text, including expense vs budget.
                    value = text if i >= 6 else match[2]
                    break
        if _contains_secret(value):
            continue
        if index == excerpt and _meeting_deadline(text):
            index = 2
        item = (number, value, index)
        parts[index].append(item)
        if terms and terms.intersection(re.findall(r'[^\W_]+', normal)):
            focused.append(item)
    if not any(parts):
        return ['Aucun passage lisible à résumer.' if french else 'No readable passages to summarize.']
    result = ['Points clés de la réunion (extraits)' if french else 'Meeting highlights (selected excerpts)']
    selected = focused[:6]
    for offset in range(6):
        for lines in parts[:excerpt]:
            if len(selected) < 6 and offset < len(lines) and lines[offset] not in selected:
                selected.append(lines[offset])
    for item in parts[excerpt]:
        if len(selected) == 6:
            break
        if item not in selected:
            selected.append(item)
    for number, value, index in sorted(selected):
        result.append(f'• {labels[index]} — “{value}” ' + _citation(doc, number))
    if terms and not focused:
        result.append('Aucun extrait ne correspond au sujet demandé.' if french else
                      'No excerpt matched the requested focus.')
    omitted = [labels[i] for i, lines in enumerate(parts[:excerpt]) if any(row not in selected for row in lines)]
    if omitted:
        result.append(('Autres mentions à vérifier dans le document pour ' if french else
                       'Additional entries need checking in the source for ') + ', '.join(omitted) + '.')
    if sum(map(len, parts)) > len(selected):
        result.append('D’autres passages figurent dans le fichier. Vérifiez les détails dans la source.' if french
                      else 'Some passages were omitted. Check the source for other details.')
    return result


def _task_result(doc, today, french):
    start = today - timedelta(days=today.weekday()) + timedelta(days=7)
    end = start + timedelta(days=6)
    found = []
    ambiguous = False
    for i, line in enumerate(doc.lines or (), 1):
        dates = _dates(line)
        if any(start <= value <= end for value in dates):
            found.append((i, line))
        # Check for ambiguous dates even on a line that also has a valid ISO
        # date. Remove only valid full dates before searching the remainder.
        text = _normal(line)
        complete_date = r'\b(?:20\d{2}-\d{1,2}-\d{1,2}|\d{1,2}\s+[a-z]+\s+20\d{2}|[a-z]+\s+\d{1,2},?\s+20\d{2})\b'
        text = re.sub(complete_date, lambda m: ' ' if _dates(m.group(0)) else m.group(0), text)
        if re.search(r'\b\d{1,2}[/.\-]\d{1,2}(?:[/.\-]\d{2,4})?\b|\b(?:janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre|january|february|march|april|may|june|july|august|september|october|november|december)\b', text):
            ambiguous = True
    header = (('Semaine suivante, du ' if french else 'Next week, ') + start.isoformat() + (' au ' if french else ' through ') + end.isoformat() + ((' (du lundi au dimanche ; date locale ' if french else ' (Monday–Sunday; local date ') + today.isoformat() + '):'))
    out = [header]
    out.extend('• ' + _clean_line(line) + ' ' + _citation(doc, i) for i, line in found[:30])
    if not found:
        out.append('Aucune ligne avec une date non ambiguë dans cette plage.' if french else 'No line with an unambiguous date in that range was identified.')
    if ambiguous:
        out.append('Certaines dates sont ambiguës ou sans année ; vérifiez-les dans le fichier.' if french else 'Some dates are ambiguous or omit the year; check them in the file.')
    return out


def _draft(doc, french):
    rows = list(enumerate(doc.lines or (), 1))
    def pick(pattern):
        hits = [(i, line) for i, line in rows if re.search(pattern, _normal(line))]
        return hits[0] if len(hits) == 1 else None
    customer = pick(r'^\s*(?:client|customer)\s*[:=]')
    subject = pick(r'^\s*(?:objet|subject|description)\s*[:=]')
    totals = [(i, line) for i, line in rows if _amount_category(line) == 'gross' and _amount_on(line) is not None]
    total = totals[0] if len(totals) == 1 else None
    # Prefer identifiers printed in the document. A filename can prepend a
    # type label (devis-...) and must not create a second apparent reference.
    headings = [line for line in (doc.lines or ()) if _kind_in(line, 'quote')]
    ids = {item.casefold(): item for line in headings for item in _identifiers(line)}
    if not ids:
        ids = {item.casefold(): item for line in (doc.lines or ()) for item in _identifiers(line)}
    if not ids:
        stem = re.sub(r'^(?:devis|quote|quotation)[-_ ]+', '', Path(doc.relative).stem, flags=re.I)
        ids = {item.casefold(): item for item in _identifiers(stem)}
    identifier = next(iter(ids.values())) if len(ids) == 1 else '[quote reference]'
    value = lambda row, fallback: _clean_line(re.split(r'[:=]', row[1], maxsplit=1)[-1]) if row else fallback
    name = value(customer, '[customer]')
    topic = value(subject, '[subject]')
    price = value(total, '[total]')
    if french:
        topic_sentence = (' Le projet y est décrit ainsi : « ' + topic + ' » (formulation d’origine).' if subject else
                          ' Veuillez confirmer la description du projet [subject].')
        draft = ('Brouillon uniquement — aucun message envoyé.\nObjet : Suivi du devis ' + identifier + '\n\nBonjour ' + name +
                 ',\n\nJe reviens vers vous au sujet du devis ' + identifier + ', pour un montant indiqué de ' + price + '.' +
                 topic_sentence + ' Avez-vous des questions ou souhaitez-vous discuter des prochaines étapes ?\n\nCordialement')
    else:
        topic_sentence = (' The project is described as “' + topic + '” (original wording).' if subject else
                          ' Please confirm the project description [subject].')
        draft = ('Draft only — nothing sent.\nSubject: Follow-up on quotation ' + identifier + '\n\nHello ' + name +
                 ',\n\nI am following up on quotation ' + identifier + ', which states a total of ' + price + '.' +
                 topic_sentence + ' Do you have any questions, or would you like to discuss next steps?\n\nBest regards')
    return draft + '\n' + ('Vérifiez les champs et les passages cités ci-dessous.' if french else 'Check the fields against the cited passages below.')


def _action_limit(text):
    s = _normal(text)
    fr = _french(text)
    imperative = re.sub(r'^(?:(?:please|can you|could you|would you|will you|i need you to|s.il vous plait|s.il te plait|peux.tu|pourrais.tu|pouvez.vous)[, ]+)*', '', s)
    docref = bool(_kind(text) or _identifiers(text) or
                  re.search(r'\b(?:file|files|document|documents|folder|directory|fichier|fichiers|dossier|repertoire|report|rapport|notes?|contract|contrat|receipt|recu)\b|'
                            r'(?:~/|/home/|/mnt/)|\b[\w.-]+\.(?:txt|md|csv|log|pdf|docx?|xlsx?)\b', s))
    if docref and re.match(r"^(?:do not|don't|never|ne\s+\w+\s+pas)\b", imperative):
        return 'Aucune action sur ce fichier n’a été effectuée.' if fr else 'No action was performed on the file.'
    verb_pattern = (r'open|launch|copy|duplicate|make|create|send|delete|remove|rename|move|edit|modify|'
                    r'ouvrir|ouvre|copier|copie|dupliquer|duplique|creer|cree|envoyer|envoie|'
                    r'supprimer|supprime|renommer|renomme|deplacer|deplace|modifier|modifie')
    first = re.match(r'^(' + verb_pattern + r')\b', imperative)
    compound = re.search(r'\b(?:and|then|et|puis)\s+(' + verb_pattern + r')\b', imperative)
    if not first and not compound:
        return None
    if compound and docref:
        return ('Plusieurs actions dans une seule demande ne sont pas prises en charge. Rien n’a été modifié.' if fr else
                'Multiple actions in one request are not supported. Nothing was changed.')
    verb = (first or compound).group(1)
    if verb == 'make' and re.match(r'^make\s+(?:a\s+)?copy\b', imperative):
        verb = 'copy'
    if verb in ('make', 'create', 'creer', 'cree') and re.match(
            r'^(?:create|make|creer|cree)\s+(?:(?:a|an|new|named|un|une|nouveau|nouvelle)\s+){0,4}(?:file|document|fichier|[\w.-]+\.(?:txt|md|csv|log))\b', imperative):
        return ('Je ne peux pas créer ce fichier depuis ce chat. Utilisez un éditeur ou le gestionnaire de fichiers pour le créer.' if fr else
                'I cannot create this file from chat. Use an editor or file manager to create it.')
    if verb in ('create', 'make', 'creer', 'cree') and re.search(r'\b(?:folder|directory|dossier|repertoire)\b', imperative):
        return ('Je ne peux pas créer de dossier depuis ce chat. Dans le gestionnaire de fichiers, ouvrez le dossier parent et créez le dossier demandé ; vérifiez le nom et les conflits.' if fr else
                'I cannot create a folder from this chat. Open the intended parent in the file manager and create the folder there; check the name and any conflict.')
    if (verb in ('copy', 'duplicate', 'dupliquer', 'duplique', 'copier', 'copie') or
            verb == 'make' and re.match(r'^make\s+(?:a\s+)?copy\b', imperative)) and docref:
        return ('Je ne peux pas copier le fichier depuis ce chat. Utilisez /find pour le localiser, puis copiez-le dans le gestionnaire de fichiers après avoir vérifié source, destination et conflit de nom.' if fr else
                'I cannot copy a file from this chat. Use /find to locate it, then copy it in the file manager after checking the source, destination and name conflicts.')
    if verb in ('open', 'launch', 'ouvrir', 'ouvre') and docref:
        return ('Je ne peux pas ouvrir ce document depuis ce chat. Utilisez /find avec sa référence dans un dossier autorisé, puis ouvrez le fichier manuellement dans le gestionnaire de fichiers.' if fr else
                'I cannot open this named document from chat. Use /find with its identifier in a permitted folder, then open the file manually in the file manager.')
    if verb in ('send', 'envoyer', 'envoie') and (docref or 'email' in s or 'courriel' in s):
        return 'Je ne peux pas envoyer ce document ou courriel depuis ce chat.' if fr else 'I cannot send this document or email from this chat.'
    if verb in ('delete', 'remove', 'rename', 'move', 'edit', 'modify', 'supprimer', 'supprime', 'renommer', 'renomme', 'deplacer', 'deplace', 'modifier', 'modifie') and docref:
        return ('Je ne peux pas modifier, déplacer, renommer ou supprimer ce fichier depuis ce chat. Utilisez /find pour le localiser puis le gestionnaire de fichiers pour l’action souhaitée.' if fr else
                'I cannot edit, move, rename or delete this file from chat. Use /find to locate it, then use the file manager for the intended action.')
    return None


def _answer(query, roots, today, *, explicit_find=False):
    french = _french(query)
    action = None if explicit_find else _action_limit(query)
    if action:
        return action
    if not roots:
        return ('Aucun dossier autorisé. Utilisez /documents pour autoriser séparément la recherche de noms et la lecture.' if french else
                'No document folder is permitted. Use /documents to grant filename search and, separately, text reading.')
    scan = _scan_roots(roots)
    topic = _french_folder_topic(query) if not explicit_find else None
    real_folder = bool(topic and (topic in scan.folders or
                       any(_normal(Path(root.get('path', '')).name) == topic for root in roots)))
    fallback = False
    if real_folder:
        docs, error = _matches(query, scan.docs, folder_override=topic)
    elif topic and len(roots) == 1 and not scan.incomplete and not scan.unavailable:
        matches = [doc for doc in scan.docs if Path(doc.relative).parent == Path('.') and
                   _normal(Path(doc.relative).stem) == topic]
        docs, error = (matches if len(matches) == 1 else []), None
        fallback = len(matches) == 1
    else:
        docs, error = _matches(query, scan.docs, explicit_find=explicit_find)
    suffix = []
    if scan.unavailable:
        suffix.append('Un dossier autorisé est inaccessible ou a changé ; les résultats sont incomplets.' if french else 'An approved folder is unavailable or changed; results are incomplete.')
    if scan.incomplete:
        suffix.append('Recherche incomplète : autorisation refusée, fichier modifié ou limite de taille ou de parcours atteinte.' if french else 'Search was incomplete: a permission, size, file-change or scan limit was encountered.')
    if scan.search_only:
        suffix.append('Certains dossiers ne permettent que la recherche par nom ; leur texte n’a pas été lu.' if french else 'Some folders permit filename search only; their text was not read.')
    if error == 'multiple-identifiers':
        return 'Veuillez indiquer une seule référence de document à la fois.' if french else 'Please ask about one document identifier at a time.'
    if error == 'no-terms':
        return 'Ajoutez un nom, une référence ou des mots de recherche après /find.' if french else 'Add a document name, identifier or search terms after /find.'
    if not docs:
        result = ('Aucun résultat parmi les fichiers texte accessibles et pris en charge ; les chemins masqués ou sensibles sont exclus.' if french else 'No match was found among permitted, accessible supported text files; hidden and sensitive paths are excluded.')
        return result + ('\n' + '\n'.join(suffix) if suffix else '')
    if len(docs) > 1:
        names = '\n'.join('• ' + doc.path for doc in docs[:12])
        return ('Plusieurs documents correspondent ; précisez le nom ou la référence :\n' if french else 'Several documents match; specify a name or identifier:\n') + names + ('\n' + '\n'.join(suffix) if suffix else '')
    doc = docs[0]
    fallback_note = ('Correspondance limitée : nom exact à la racine du seul dossier autorisé ; aucun dossier de ce nom trouvé.'
                     if fallback else '')
    if doc.lines is None:
        return (fallback_note + '\n' if fallback_note else '') + ('Nom trouvé : ' if french else 'Filename found: ') + doc.path + ('\nLa lecture n’est pas autorisée pour ce dossier. Utilisez /documents pour accorder la lecture.' if french else '\nText reading is not permitted for this folder. Use /documents to grant it.')
    kind = _kind(query)
    sections = [('Source : ' if french else 'Source: ') + doc.path + ' (SHA-256 ' + str(doc.digest)[:16] + '…)']
    if fallback_note:
        sections.insert(0, fallback_note)
    if not doc.lines:
        sections.append('Le fichier est vide.' if french else 'The file is empty.')
    elif (not explicit_find and _summary_requested(query) and
          (_explicit_document_kind(doc, 'meeting') or
           (_kind_in(query, 'meeting') and _document_has_kind(doc, 'meeting')))):
        sections.extend(_meeting_highlights(doc, french, query))
    elif kind == 'tasks' and re.search(r'\b(?:next week|semaine prochaine)\b', _normal(query)):
        sections.extend(_task_result(doc, today, french))
    else:
        passages = _passages(doc, query, kind)
        nonblank_count = sum(1 for line in doc.lines if line.strip())
        if nonblank_count > len(passages):
            if french:
                sections.append('Extraits sélectionnés uniquement : ' + str(len(passages)) + ' lignes non vides sur ' +
                                str(nonblank_count) + ' affichées ; les autres lignes ont été omises. Ceci n’est pas un résumé complet.')
            else:
                sections.append('Selected excerpts only: showing ' + str(len(passages)) + ' of ' + str(nonblank_count) +
                                ' nonblank lines; other lines were omitted. This is not a complete summary.')
        if kind == 'invoice' and re.search(r'\b(?:total|amount|montant|combien|how much|price|prix)\b', _normal(query)):
            sections.extend(_invoice_result(doc, query, french))
        if kind == 'quote' and re.search(r'\b(?:draft|write|email|e-mail|follow.up|redige\w*|ecris|courriel|relance)\b', _normal(query)):
            sections.append(_draft(doc, french))
        sections.append('Passages cités :' if french else 'Cited passages:')
        sections.extend('• ' + _clean_line(line) + ' ' + _citation(doc, i) for i, line in passages)
    sections.extend(suffix)
    return '\n'.join(sections)


def handle_document_request(text, *, state_dir=None, today=None, allow_changes=False) -> str | None:
    """Handle a document request locally; return None for unrelated requests.

    `allow_changes` must be exactly True and the input must be an explicit
    /documents command to grant or revoke. `today` is a testable local date.
    A handled turn must not be added to chat/model history by the caller.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    text = text.strip()
    if not _is_document_request(text):
        return None
    if len(text) > MAX_QUERY:
        return 'Document request is too long; shorten it and try again.'
    if today is None:
        today = date.today()
    elif isinstance(today, datetime):
        today = today.date()
    if not isinstance(today, date):
        return 'The local date is unavailable; document request was not processed.'
    try:
        with _locked_state(state_dir) as state:
            roots = _load(state)
            if re.match(r'^/documents(?:\s|$)', text, re.I):
                return _commands(text, roots, state, allow_changes)
            if re.match(r'^/find(?:\s|$)', text, re.I):
                return _answer(text[5:].strip(), roots, today, explicit_find=True)
            if re.match(r'^/explain\s+', text, re.I):
                return _answer(text.split(None, 1)[1], roots, today)
            return _answer(text, roots, today)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return 'Document permission state or folder access is unavailable; no document result was returned.'
