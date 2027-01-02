"""One-session, explicitly approved actions on opt-in Chat document folders.

Callers own foreground authorization and durable receipt storage. They must
never feed preview text or approved document text to a model or chat history.
No subprocess, shell, network, external viewer, or automatic approval is used.
"""
from __future__ import annotations

from dataclasses import dataclass
import ctypes
import errno
import hashlib
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import threading
import time
import unicodedata

from li import rc_documents as documents


TTL_SECONDS = 60
MAX_ACTION_BYTES = documents.MAX_FILE_BYTES
_AT_EMPTY_PATH = 0x1000


@dataclass(frozen=True)
class ActionProposal:
    code: str
    kind: str
    source: str | None
    destination: str | None
    digest: str | None
    preview: str
    expires_in: int


@dataclass(frozen=True)
class ActionResult:
    state: str
    kind: str
    message: str
    text: str | None
    receipt_saved: bool


@dataclass(frozen=True)
class _Pending:
    proposal: ActionProposal
    deadline: float
    root_path: str
    root_device: int
    root_inode: int
    grant_id: str
    parent_relative: str
    parent_device: int
    parent_inode: int
    mount_id: str
    source_name: str | None
    source_identity: tuple | None
    content: bytes | None
    destination_name: str | None


class _Refusal(Exception):
    pass


def _simple(name, *, text_file=False):
    if (not isinstance(name, str) or not name or name in ('.', '..') or
            name.startswith('.') or name.endswith((' ', '.')) or
            unicodedata.normalize('NFC', name) != name or
            len(name.encode('utf-8', errors='strict')) > 180 or
            any(ch in '/\\' or unicodedata.category(ch).startswith('C') or unicodedata.category(ch) in ('Zl', 'Zp') for ch in name) or
            documents._SECRET_PATH.search(name)):
        raise _Refusal('Use a simple non-hidden name outside credential locations.')
    if text_file and Path(name).suffix.casefold() not in documents.TEXT_EXTENSIONS:
        raise _Refusal('Only supported UTF-8 text file types can be used.')
    return name


def _absolute(value):
    if (not isinstance(value, str) or not value or len(value) > 4096 or
            any(unicodedata.category(c).startswith('C') or unicodedata.category(c) in ('Zl', 'Zp') for c in value)):
        raise _Refusal('Use an absolute local path.')
    value = os.path.expanduser(value)
    if not os.path.isabs(value) or '\\' in value or '..' in value.split('/'):
        raise _Refusal('Use an absolute local path without traversal.')
    return os.path.normpath('/' + value.lstrip('/'))


def _root_for(path, roots, *, exact=False, read=False):
    rows = [row for row in roots if path == row['path'] or
            (not exact and path.startswith(row['path'] + '/'))]
    if len(rows) != 1:
        raise _Refusal('Choose an exact folder currently permitted in /documents.')
    row = rows[0]
    if read and not row['read']:
        raise _Refusal('Text reading is not permitted for this folder; use /documents first.')
    return row


def _root_fd(row):
    fd, info = documents._open_root(row['path'])
    if (info.st_dev, info.st_ino) != (row['device'], row['inode']):
        os.close(fd)
        raise _Refusal('The permitted folder identity changed; review its permission again.')
    try:
        mount = documents._mount_id(fd)
    except BaseException:
        os.close(fd)
        raise
    return fd, info, mount


def _parent_fd(row, relative):
    fd, root_info, mount = _root_fd(row)
    try:
        if relative:
            for component in relative.split('/'):
                _simple(component)
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                try:
                    info = os.fstat(child)
                    if (info.st_dev != root_info.st_dev or info.st_uid != os.getuid() or
                            documents._mount_id(child) != mount):
                        raise _Refusal('A folder crosses an owner or mount boundary.')
                except BaseException:
                    os.close(child)
                    raise
                os.close(fd)
                fd = child
        info = os.fstat(fd)
        return fd, info, mount
    except BaseException:
        os.close(fd)
        raise


def _source_snapshot(parent_fd, name, mount):
    _simple(name, text_file=True)
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent_fd)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != os.getuid() or
                before.st_size < 0 or before.st_size > MAX_ACTION_BYTES or documents._mount_id(fd) != mount):
            raise _Refusal('Source is not a permitted, single-link regular text file.')
        chunks, size = [], 0
        while size <= MAX_ACTION_BYTES:
            part = os.read(fd, min(65536, MAX_ACTION_BYTES + 1 - size))
            if not part:
                break
            chunks.append(part)
            size += len(part)
        after = os.fstat(fd)
        identity = lambda s: (s.st_dev, s.st_ino, s.st_uid, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if size > MAX_ACTION_BYTES or identity(before) != identity(after):
            raise _Refusal('Source changed during inspection; review it again.')
        content = b''.join(chunks)
        try:
            text = content.decode('utf-8-sig', errors='strict')
        except UnicodeDecodeError:
            raise _Refusal('The source is not valid UTF-8 text.') from None
        if (any((ord(c) < 32 and c not in '\t\n\r') or ord(c) == 127 for c in text) or
                documents._contains_secret(text)):
            raise _Refusal('The source contains unsupported control characters or credential-like content.')
        return content, hashlib.sha256(content).hexdigest(), identity(after)
    finally:
        os.close(fd)


def _absent(parent_fd, name):
    try:
        os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise _Refusal('The destination already exists; no overwrite is allowed.')


def _atomic_copy(parent_fd, name, content):
    """Publish fully written bytes without a visible staging filename."""
    if not hasattr(os, 'O_TMPFILE'):
        raise _Refusal('Atomic copy is unavailable on this system; no file was created.')
    try:
        fd = os.open('.', os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600, dir_fd=parent_fd)
    except OSError as exc:
        raise _Refusal('Atomic copy is unavailable in this folder; no file was created.') from exc
    published = False
    try:
        view = memoryview(content)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(errno.EIO, 'short write')
            view = view[written:]
        os.fsync(fd)
        libc = ctypes.CDLL(None, use_errno=True)
        linkat = libc.linkat
        linkat.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
        linkat.restype = ctypes.c_int
        result = linkat(fd, b'', parent_fd, os.fsencode(name), _AT_EMPTY_PATH)
        code = ctypes.get_errno() if result != 0 else 0
        if result != 0 and code in (errno.ENOENT, errno.EPERM, errno.EACCES):
            # Linux permits an unprivileged O_TMPFILE owner to publish via its
            # own pinned /proc fd when AT_EMPTY_PATH needs a capability.
            proc_fd = ('/proc/self/fd/' + str(fd)).encode('ascii')
            result = linkat(-100, proc_fd, parent_fd, os.fsencode(name), 0x400)  # AT_SYMLINK_FOLLOW
            code = ctypes.get_errno() if result != 0 else 0
        if result != 0:
            if code == errno.EEXIST:
                raise _Refusal('The destination appeared; no overwrite was performed.')
            raise OSError(code, 'atomic publication failed')
        published = True
        os.fsync(parent_fd)
        return True
    except (OSError, AttributeError, ValueError) as exc:
        if published:
            raise _PublishedUncertain('The copy may exist; inspect it before retrying.') from exc
        raise _Refusal('Atomic copy failed before publication; no destination was created.') from exc
    finally:
        try:
            os.close(fd)
        except OSError as exc:
            if published:
                raise _PublishedUncertain('The copy may exist; inspect it before retrying.') from exc
            raise _Refusal('Atomic copy failed before publication; no destination was created.') from exc


class _PublishedUncertain(Exception):
    pass


def _parse(text):
    """Return a typed request or an explicit refusal; never execute text."""
    if not isinstance(text, str) or len(text) > documents.MAX_QUERY:
        return None
    text = text.strip()
    if re.match(r'^/documents\s+propose-', text, re.I):
        try:
            parts = shlex.split(text)
        except ValueError:
            return 'Quote each path or name and try again. Nothing was changed.'
        op = parts[1].casefold() if len(parts) > 1 else ''
        if op == 'propose-open' and len(parts) == 3:
            return ('open', parts[2], None)
        if op == 'propose-copy' and len(parts) == 4:
            return ('copy', parts[2], parts[3])
        if op == 'propose-create' and len(parts) == 4:
            return ('create', parts[2], parts[3])
        return 'Use /documents propose-open "<absolute-file>", propose-copy "<absolute-file>" "<new-name>", or propose-create "<permitted-folder>" "<name>".'
    s = documents._normal(text)
    if (re.match(r'(?:(?:please|can you|could you|s.il vous plait|s.il te plait|peux.tu|pourrais.tu|pouvez.vous)\s+)*'
                 r'(?:find|search|open|copy|duplicate|make|create|trouve\w*|cherche\w*|ouvre\w*|copie\w*|cree\w*)\b', s) and
            re.search(r'\b(?:and|then|et|puis)\s+(?:open|copy|duplicate|create|send|delete|remove|rename|move|edit|modify|ouvrir|copier|dupliquer|creer|envoyer|supprimer|renommer|deplacer|modifier)\b', s) and
            (documents._kind(text) or documents._file_selectors(text) or
             re.search(r'\b(?:file|document|folder|fichier|dossier|rapport|contrat)\b', s))):
        return 'Multiple actions in one request are not supported. Nothing was changed.'
    if (re.match(r'(?:(?:please|can you|could you|s.il vous plait|peux.tu|pouvez.vous)\s+)*'
                 r'(?:create|make|build|cree\w*|creer|redige\w*)\b', s) and
            re.search(r'\b(?:python|script|program|programme|code|application)\b', s)):
        return None
    if re.fullmatch(r'(?:(?:please|can you|could you)\s+)*open\s+(?:(?:the|a|my)\s+)?'
                    r'(?:file manager|document viewer|text editor|terminal)[?.!]*', s):
        return None
    # Unambiguous French commands have a manual, explicit route for now.
    if re.match(r'(?:(?:s.il vous plait|peux.tu|pouvez.vous)\s+)*(?:ouvre|ouvrir|copie|copier|cree|creer)\b', s) and re.search(r'\b(?:facture|fichier|document|dossier)\b', s):
        return 'Pour cette action, utilisez /documents propose-open, propose-copy ou propose-create avec le chemin exact. Rien n’a été modifié.'
    create = re.fullmatch(r'(?i)(?:(?:please|can you|could you)\s+)*(?:create|make)\s+(?:a\s+)?(?:new\s+)?(?:folder|directory)\s+named\s+([^/\\]+?)\s+(?:inside|in)\s+(.+?)[?.!]*', text)
    if create:
        return ('create-natural', create.group(2).strip().strip('"\''), create.group(1).strip().strip('"\''))
    copy = re.fullmatch(r'''(?i)(?:(?:please|can you|could you)\s+)*(?:make\s+a\s+copy\s+of|copy|duplicate)\s+(.+?)\s+as\s+("[^"/\\]+"|'[^'/\\]+'|[^/\\\s]+?)(?:\s+(?:in|inside)\s+(.+?))?[?.!]*''', text)
    if copy:
        # Preserve the entire destination, including any trailing punctuation:
        # it may be part of an absolute path or a traversal component.
        destination = text[copy.start(3):] if copy.group(3) is not None else None
        return ('copy-natural', copy.group(1), (copy.group(2).strip('"\''), destination))
    if re.match(r'(?i)^(?:(?:please|can you|could you)\s+)*open\s+(?:(?:the|my|a)\s+)?(?:invoice|file|document|facture)\b', text):
        return ('open-natural', text, None)
    return None


def _copy_destination(value, source_parent):
    """Accept only a fully understood reference to the actual source folder."""
    if not isinstance(value, str):
        raise _Refusal('Choose the same source folder explicitly.')
    requested = value.strip()
    if (not requested or len(requested) > 200 or
            any(unicodedata.category(c).startswith('C') or unicodedata.category(c) in ('Zl', 'Zp') for c in requested) or
            re.search(r'\b(?:other|different|another|elsewhere|separate|autre)\b', documents._normal(requested))):
        raise _Refusal('Cross-folder copying is not supported; choose the same folder explicitly.')
    if '/' in requested or '\\' in requested:
        # A period outside a fully quoted path is sentence punctuation; on an
        # unquoted path it could be a real path character and is never removed.
        candidate = requested
        if candidate[-1:] in '.?!':
            prior = candidate[:-1].rstrip()
            if (len(prior) >= 2 and prior[0] in '"\'' and prior[-1] == prior[0] and
                    prior[0] not in prior[1:-1]):
                candidate = prior
        if candidate[:1] in ('"', "'"):
            if (len(candidate) < 2 or candidate[-1] != candidate[0] or
                    candidate[0] in candidate[1:-1]):
                raise _Refusal('Use one complete, quoted path to the source folder.')
            candidate = candidate[1:-1]
        if not candidate.strip() or _absolute(candidate) != source_parent:
            raise _Refusal('Cross-folder copying is not supported; choose the same folder explicitly.')
        return candidate
    # A single terminal punctuation mark is permitted for a folder phrase.
    if requested[-1:] in '.?!':
        requested = requested[:-1].rstrip()
    if not requested:
        raise _Refusal('Choose the same source folder explicitly.')
    phrase = documents._normal('in ' + requested)
    phrase = re.sub(r'\s+please\s*$', '', phrase).strip()
    named = documents._folder_constraint(phrase)
    actual = documents._normal(os.path.basename(source_parent))
    exact_named = (named not in (None, '\0') and named == actual and
                   any(start == 0 and end == len(phrase) and name == named
                       for start, end, name in documents._folder_mentions(phrase)))
    exact_generic = named is None and documents._GENERIC_FOLDER.fullmatch(phrase) is not None
    if not (exact_named or exact_generic):
        raise _Refusal('The named destination is not the source folder, or is unclear. Cross-folder copying is not supported.')
    return requested


class DocumentActionSession:
    """An action manager bound to one foreground window and conversation ID.

    Lock order is this object's lock, then the document-scope lock, then the
    caller's receipt callback. Callbacks must not acquire the scope lock or
    re-enter this manager. The owner must call cancel_all on pause, close,
    session switch, or any other turn that invalidates the review.
    """

    def __init__(self, state_dir, session_id, *, clock=time.monotonic):
        if not isinstance(session_id, str) or not session_id:
            raise ValueError('A foreground session ID is required')
        self.state_dir = Path(state_dir)
        self._session_id = session_id
        self._clock = clock
        self._lock = threading.RLock()
        self._signal_lock = threading.Lock()
        self._cancel_generation = 0
        self._cancelled = threading.Event()
        self._pending: dict[str, _Pending] = {}

    @property
    def pending(self):
        with self._lock:
            self._expire()
            return bool(self._pending) and not self._cancelled.is_set()

    def _expire(self):
        now = self._clock()
        self._pending = {code: item for code, item in self._pending.items() if item.deadline > now}

    def cancel_all(self):
        # Signal before waiting for an in-progress receipt callback. Approval
        # checks this event again immediately before any effect.
        with self._signal_lock:
            self._cancel_generation += 1
            self._cancelled.set()
        with self._lock:
            self._pending.clear()

    def cancel(self, code, *, session_id, interactive):
        if interactive is True and session_id == self._session_id:
            with self._signal_lock:
                self._cancel_generation += 1
                self._cancelled.set()
        with self._lock:
            if interactive is not True or session_id != self._session_id:
                return 'Only the foreground interactive session can cancel this review.'
            if self._pending.pop(code, None) is None:
                self._pending.clear()
                return 'No current matching document review; any pending review was cancelled.'
            return 'Document review cancelled. Nothing was changed.'

    def _natural_source(self, query, roots):
        selectors = documents._file_selectors(query)
        if len(selectors) > 1:
            raise _Refusal('Specify exactly one document filename or identifier.')
        if selectors:
            selector = selectors[0]
            # Never erase repeated path terms or silently accept an unclosed
            # quotation around the selected filename/path.
            if query.count(selector) != 1:
                raise _Refusal('Specify exactly one document filename or identifier.')
            position = query.index(selector)
            before, after = query[:position], query[position + len(selector):]
            left, right = before[-1:], after[:1]
            if left in ('“', '”', '‘', '’') or right in ('“', '”', '‘', '’'):
                raise _Refusal('Use one complete quoted filename or path.')
            if (left in ('"', "'") or right in ('"', "'")) and left != right:
                raise _Refusal('Use one complete quoted filename or path.')
            if left in ('"', "'"):
                if ((len(before) > 1 and not (before[-2].isspace() or before[-2] in '([{,;:')) or
                        (after[1:] and not re.match(r'^(?:\s|[.!?,;:](?:\s|$)|[)\]}])', after[1:]))):
                    raise _Refusal('Use one complete quoted filename or path.')
            elif after.startswith(('/', '\\')) or re.match(r'\.[\w.-]', after):
                raise _Refusal('Use one complete filename or path.')
            basename_ids = [item.casefold() for item in documents._identifiers(os.path.basename(selector))]
            outside_ids = {item.casefold() for item in documents._identifiers(before + ' ' + after)}
            if len(basename_ids) > 1 or outside_ids - set(basename_ids):
                raise _Refusal('Specify exactly one document filename or identifier.')
            identifiers = []
        else:
            identifiers = documents._identifiers(query)
            if len(set(x.casefold() for x in identifiers)) != 1:
                raise _Refusal('Specify one exact document filename or identifier.')
        scan = documents._scan_roots(roots)
        if scan.incomplete or scan.unavailable:
            raise _Refusal('Document search is incomplete; no action can be prepared.')
        named_folder = documents._folder_constraint(query)
        if named_folder:
            scan.docs = [doc for doc in scan.docs if documents._in_named_folder(doc, named_folder)]
        # Strip imperative words while retaining the requested category and
        # identifier. Never accept a model-generated target.
        if selectors:
            # Match the complete selected path against the authorized scan;
            # the generic matcher otherwise counts IDs in directory names.
            hits = [doc for doc in scan.docs if documents._selector_matches(doc, selectors[0])]
            problem = None
        else:
            kind = documents._kind(query)
            search = (kind + ' ' if kind else '') + identifiers[0]
            hits, problem = documents._matches(search, scan.docs)
        if problem or len(hits) != 1:
            raise _Refusal('The source is missing or ambiguous; specify an exact current filename.')
        if hits[0].lines is None:
            raise _Refusal('Text reading is not permitted for the matching folder.')
        return hits[0].path

    def propose(self, text, *, session_id, interactive):
        with self._signal_lock:
            generation = self._cancel_generation
        parsed = _parse(text)
        if parsed is None:
            return None
        with self._lock:
            if interactive is not True or session_id != self._session_id:
                return 'Only the foreground interactive session can prepare document actions.'
            self._pending.clear()
            with self._signal_lock:
                if generation != self._cancel_generation:
                    return 'This review was cancelled before it could be prepared.'
                self._cancelled.clear()
            if isinstance(parsed, str):
                return parsed
            self._expire()
            try:
                with documents._locked_state(self.state_dir) as state:
                    roots = documents._load(state)
                    kind, value, target = parsed
                    requested_folder = None
                    if kind.endswith('-natural'):
                        kind = kind.removesuffix('-natural')
                        if kind == 'create':
                            requested = _absolute(value)
                            # Sentence punctuation is accepted only when it
                            # resolves to exactly one currently permitted root.
                            alternatives = {requested, requested.rstrip('?.!')}
                            matches = [row['path'] for row in roots if row['path'] in alternatives]
                            if len(matches) != 1:
                                raise _Refusal('Name one exact permitted parent folder.')
                            value = matches[0]
                        else:
                            if kind == 'copy':
                                target, requested_folder = target
                                if requested_folder is not None:
                                    requested_folder = requested_folder.strip()
                                    if (not requested_folder or len(requested_folder) > 200 or
                                            any(unicodedata.category(c).startswith('C') or unicodedata.category(c) in ('Zl', 'Zp') for c in requested_folder) or
                                            re.search(r'\b(?:other|different|another|elsewhere|separate|autre)\b', documents._normal(requested_folder))):
                                        raise _Refusal('Cross-folder copying is not supported; choose the same folder explicitly.')
                            value = self._natural_source(value, roots)
                    if kind == 'create':
                        parent_path = _absolute(value)
                        row = _root_for(parent_path, roots, exact=True)
                        parent_relative = ''
                        source_name, content, digest, source_identity = None, None, None, None
                        target = _simple(target)
                    else:
                        source_path = _absolute(value)
                        row = _root_for(source_path, roots, read=True)
                        relative = os.path.relpath(source_path, row['path'])
                        if relative in ('.', '..') or relative.startswith('../'):
                            raise _Refusal('Choose a text file inside a permitted folder.')
                        parent_relative, source_name = os.path.split(relative)
                        _simple(source_name, text_file=True)
                        if kind == 'copy':
                            if requested_folder is not None:
                                requested_folder = _copy_destination(requested_folder, os.path.dirname(source_path))
                            target = _simple(target, text_file=True)
                            if target == source_name:
                                raise _Refusal('Source and destination are the same file.')
                    parent, parent_info, mount = _parent_fd(row, parent_relative)
                    try:
                        if kind != 'create':
                            content, digest, source_identity = _source_snapshot(parent, source_name, mount)
                        if kind in ('copy', 'create'):
                            _absent(parent, target)
                    finally:
                        os.close(parent)
                    source = None if kind == 'create' else source_path
                    destination = (os.path.join(row['path'], parent_relative, target) if kind in ('copy', 'create') else None)
                    code = secrets.token_hex(8)
                    effect = {'open': 'Show the exact approved text in a built-in read-only preview; no viewer is launched.',
                              'copy': 'Create a new file in the same folder with the exact approved bytes; never overwrite.',
                              'create': 'Create one new directory directly inside the permitted folder; never overwrite.'}[kind]
                    preview = ('Review document action: ' + kind + '\n' +
                               ('Source: ' + source + '\nSHA-256: ' + digest + '\n' if source else '') +
                               ('Destination: ' + destination + '\nCollision: absent at review; checked again on approval.\n' if destination else '') +
                               ('Requested location: ' + requested_folder + '. This action only uses the exact source folder shown; approve only if that is the intended folder.\n' if requested_folder else '') +
                               effect + '\nNothing has happened. Approve with /documents approve ' + code +
                               ' or cancel with /documents cancel ' + code + '. Expires in 60 seconds.')
                    proposal = ActionProposal(code, kind, source, destination, digest, preview, TTL_SECONDS)
                    pending = _Pending(proposal, self._clock() + TTL_SECONDS, row['path'], row['device'], row['inode'],
                                       row['grant_id'], parent_relative, parent_info.st_dev, parent_info.st_ino,
                                       mount, source_name, source_identity, content, target if kind in ('copy', 'create') else None)
                    with self._signal_lock:
                        if generation != self._cancel_generation:
                            return 'This review was cancelled before it could be prepared.'
                        self._pending.clear()
                        self._pending[code] = pending
                    return proposal
            except (OSError, ValueError, TypeError, UnicodeError, _Refusal) as exc:
                reason = str(exc) if isinstance(exc, _Refusal) else 'Folder access or permission state is unavailable.'
                return reason + ' Nothing was changed.'

    def approve(self, code, *, session_id, interactive, reserve, finish):
        with self._lock:
            if interactive is not True or session_id != self._session_id:
                return ActionResult('failed', 'unknown', 'Only the same foreground interactive session may approve.', None, False)
            self._expire()
            item = self._pending.pop(code, None)
            if item is None:
                return ActionResult('failed', 'unknown', 'This review is missing, expired, cancelled, or already used.', None, False)
            kind = item.proposal.kind
            if self._cancelled.is_set():
                return ActionResult('failed', kind, 'This review was cancelled; no effect was performed.', None, False)
            if not callable(reserve) or not callable(finish):
                return ActionResult('failed', kind, 'A durable receipt reservation is required; no effect was performed.', None, False)
            reservation = None
            effect_started = False
            outcome, output, message = 'failed', None, 'No effect was performed.'
            try:
                with documents._locked_state(self.state_dir) as state:
                    roots = documents._load(state)
                    row = next((r for r in roots if r['path'] == item.root_path), None)
                    if (row is None or row['grant_id'] != item.grant_id or
                            (row['device'], row['inode']) != (item.root_device, item.root_inode) or
                            kind in ('open', 'copy') and not row['read']):
                        raise _Refusal('The folder permission changed or was revoked; review again.')
                    parent, info, mount = _parent_fd(row, item.parent_relative)
                    try:
                        if (info.st_dev, info.st_ino, mount) != (item.parent_device, item.parent_inode, item.mount_id):
                            raise _Refusal('The parent folder identity changed; review again.')
                        if kind in ('open', 'copy'):
                            current, digest, identity = _source_snapshot(parent, item.source_name, mount)
                            if identity != item.source_identity or digest != item.proposal.digest or current != item.content:
                                raise _Refusal('The source changed; review it again.')
                        if kind in ('copy', 'create'):
                            _absent(parent, item.destination_name)
                        if self._clock() >= item.deadline:
                            raise _Refusal('This review expired; prepare a new one.')
                    finally:
                        # This descriptor is closed before receipt reservation
                        # or any effect. The post-reservation descriptor is
                        # closed separately and checked before finalization.
                        os.close(parent)
                    if self._clock() >= item.deadline or self._cancelled.is_set():
                        raise _Refusal('This review expired or was cancelled before the effect.')
                    try:
                        reservation = reserve(item.proposal)
                    except Exception:
                        return ActionResult('failed', kind, 'Receipt reservation failed; no effect was performed.', None, False)
                    if reservation is None:
                        return ActionResult('failed', kind, 'Receipt reservation failed; no effect was performed.', None, False)
                    fresh_parent = None
                    try:
                        if self._clock() >= item.deadline or self._cancelled.is_set():
                            raise _Refusal('This review expired or was cancelled before the effect.')
                        fresh_parent, fresh_info, fresh_mount = _parent_fd(row, item.parent_relative)
                        if (fresh_info.st_dev, fresh_info.st_ino, fresh_mount) != (item.parent_device, item.parent_inode, item.mount_id):
                            raise _Refusal('The parent folder identity changed; review again.')
                        if kind in ('open', 'copy'):
                            current, digest, identity = _source_snapshot(fresh_parent, item.source_name, fresh_mount)
                            if identity != item.source_identity or digest != item.proposal.digest or current != item.content:
                                raise _Refusal('The source changed; review it again.')
                        if kind in ('copy', 'create'):
                            _absent(fresh_parent, item.destination_name)
                        if self._clock() >= item.deadline or self._cancelled.is_set():
                            raise _Refusal('This review expired or was cancelled before the effect.')
                        outcome = 'complete'
                        if kind == 'open':
                            output = item.content.decode('utf-8-sig')
                            message = 'Approved read-only snapshot; no external viewer was launched.'
                        elif kind == 'copy':
                            effect_started = True
                            _atomic_copy(fresh_parent, item.destination_name, item.content)
                            message = 'Approved copy created without overwriting an existing file.'
                        else:
                            effect_started = True
                            os.mkdir(item.destination_name, 0o700, dir_fd=fresh_parent)
                            try:
                                os.fsync(fresh_parent)
                            except OSError as exc:
                                raise _PublishedUncertain('The folder may exist; inspect it before retrying.') from exc
                            message = 'Approved folder created without overwriting an existing entry.'
                    except _PublishedUncertain as exc:
                        outcome, message = 'uncertain', str(exc)
                    except (OSError, _Refusal) as exc:
                        outcome = 'uncertain' if effect_started and isinstance(exc, OSError) and exc.errno != errno.EEXIST else 'failed'
                        message = str(exc) if isinstance(exc, _Refusal) else 'The action outcome needs inspection before retrying.'
                    except Exception:
                        outcome = 'uncertain' if effect_started else 'failed'
                        message = 'The action outcome needs inspection before retrying.' if effect_started else 'The action could not be prepared; no effect was performed.'
                    finally:
                        if fresh_parent is not None:
                            try:
                                os.close(fresh_parent)
                            except OSError:
                                if effect_started:
                                    outcome, message = 'uncertain', 'The action may have completed; inspect it before retrying.'
                                    output = None
                    if self._cancelled.is_set() and effect_started and outcome == 'complete':
                        outcome, message = 'uncertain', 'The action completed as cancellation arrived; inspect it before retrying.'
            except Exception as exc:
                if reservation is None:
                    reason = str(exc) if isinstance(exc, _Refusal) else 'Folder access or permission state is unavailable.'
                    return ActionResult('failed', kind, reason + ' No effect was performed.', None, False)
                outcome = 'uncertain' if effect_started else 'failed'
                message = 'The action may have completed; inspect it before retrying.' if effect_started else 'The action could not be prepared; no effect was performed.'
                output = None
            # Finalize even if a scope/descriptor close failed after reservation.
            try:
                finish(reservation, outcome)
            except Exception:
                return ActionResult('uncertain' if effect_started or outcome in ('complete', 'uncertain') else 'failed', kind,
                                    message + ' Receipt finalization failed; inspect before retrying.', None, False)
            return ActionResult(outcome, kind, message, output, True)
