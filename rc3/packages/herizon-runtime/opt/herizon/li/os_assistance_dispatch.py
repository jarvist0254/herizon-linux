"""Trusted local workflow adapters; model text never grants effect authority."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time

from li.assistance_search import _citation, selected_uri_path
from li.capabilities.broker import CapabilityBroker
from li.file_manifest import _open_root, _open_relative_file, _read_fd_bytes, _TimeSliceExpired
from li.os_assistance_protocol import Proposal, Receipt, ShellState, SuggestionSet, TargetIdentity
from li.os_core_policy import normalize_path as _core_normalize_path
from li.os_core_settings import CoreUnavailable, SettingsError, canonical_identity, identity_summary


def _json(value):
    return json.loads(json.dumps(asdict(value), ensure_ascii=False, allow_nan=False))


@dataclass(frozen=True)
class _Pending:
    proposal: Proposal
    created: float
    epoch: int


# Live system status is answered from a fixed set of local kernel text files.
# The allowlist is a literal constant: caller text never reaches a reader, and
# nothing here opens a socket, spawns a process or writes a byte.
_SYSTEM_STATUS_SOURCES = ('/proc/meminfo', '/proc/net/dev', '/sys/class/net', '/proc/cpuinfo')
_SYSTEM_STATUS_READ_LIMIT = 65536
_SYSTEM_STATUS_MAX_INTERFACES = 8
_SYSTEM_STATUS_UNCHECKED = 'NOT_CHECKED'
_SYSTEM_STATUS_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,14}\Z')

_STATUS_POLITE = r'(?:(?:please|kindly|hey|hi|ok|okay|can you|could you|would you|will you)[, ]+)*'
_STATUS_VERB = (r'(?:show|display|print|report|check|list|get|give me|tell me|'
                r'what is|what are|whats|how much|how many|is|are)')
_STATUS_FILLER = (r'(?:(?:me|us|the|a|an|now|current|relevant|live|real[- ]time|about|of|on|for me|exactly)\s+)*')
_STATUS_TOPIC = (r'(?:system|machine|host|computer|memory|mem|ram|swap|network|networking|'
                 r'connections?|interfaces?|wifi|wi-?fi|wlan|lan)')
_STATUS_TAIL = (r'(?:status|state|stats|statistics|metrics?|usage|info|information|details?|'
                r'figures?|activity|summary|free|available|up|down|online|offline|connected|in use)')
_STATUS_TOPICS = rf'{_STATUS_TOPIC}(?:\s+(?:(?:and|or|&)\s+)?{_STATUS_FILLER}{_STATUS_TOPIC})*'
# Either an explicit measurement request leads the query, or a metric noun is
# followed by a status noun. A bare noun phrase never qualifies, so 'network
# settings' stays on its existing route and 'find files about network usage'
# keeps reaching document search.
_SYSTEM_STATUS_TRIGGER = re.compile(
    rf'(?:{_STATUS_POLITE}{_STATUS_VERB}\s+{_STATUS_FILLER}{_STATUS_TOPICS}'
    rf'|{_STATUS_POLITE}{_STATUS_FILLER}{_STATUS_TOPICS}\s+{_STATUS_TAIL})\b', re.I)


def _read_system_source(source):
    with open(source, 'r', encoding='utf-8', errors='replace') as handle:
        return handle.read(_SYSTEM_STATUS_READ_LIMIT)


def _measured(value, unit):
    return f'{value} {unit}' if type(value) is int else _SYSTEM_STATUS_UNCHECKED


def _read_system_facts():
    """Read current memory and link counters, reporting only what was measured.

    An unreadable source is recorded and stays unreported: a missing field is
    never defaulted to zero, an estimate or a cached value.
    """
    facts = {'memory': {}, 'network': [], 'identity': {}, 'sources': [], 'unreadable': [], 'cpu': {}}
    try:
        cpuinfo = _read_system_source('/proc/cpuinfo')
    except OSError:
        facts['unreadable'].append('/proc/cpuinfo')
    else:
        facts['sources'].append('/proc/cpuinfo')
        processors = []
        for line in cpuinfo.splitlines():
            key, separator, value = line.partition(':')
            if separator and key.strip() == 'model name' and not facts['cpu'].get('model'):
                facts['cpu']['model'] = value.strip()[:256]
            if separator and key.strip() == 'processor':
                processors.append(value.strip())
        if processors and len(cpuinfo) < _SYSTEM_STATUS_READ_LIMIT:
            facts['cpu']['logical_processors'] = len(processors)
    try:
        meminfo = _read_system_source(_SYSTEM_STATUS_SOURCES[0])
    except OSError:
        facts['unreadable'].append(_SYSTEM_STATUS_SOURCES[0])
    else:
        facts['sources'].append(_SYSTEM_STATUS_SOURCES[0])
        for line in meminfo.splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[1].isdigit():
                if fields[0] == 'MemTotal:':
                    facts['memory']['total_kb'] = int(fields[1])
                elif fields[0] == 'MemAvailable:':
                    facts['memory']['available_kb'] = int(fields[1])
    try:
        netdev = _read_system_source(_SYSTEM_STATUS_SOURCES[1])
    except OSError:
        facts['unreadable'].append(_SYSTEM_STATUS_SOURCES[1])
    else:
        facts['sources'].append(_SYSTEM_STATUS_SOURCES[1])
        for line in netdev.splitlines():
            if len(facts['network']) >= _SYSTEM_STATUS_MAX_INTERFACES:
                facts['uncertainty'] = f'The first {_SYSTEM_STATUS_MAX_INTERFACES} interfaces only.'
                break
            name, divider, counters = line.partition(':')
            name = name.strip()
            numbers = counters.split()
            if not divider or not name or not _SYSTEM_STATUS_NAME.fullmatch(name) or len(numbers) < 16:
                continue
            entry = {'name': name}
            for key, index in (('rx_bytes', 0), ('tx_bytes', 8)):
                if numbers[index].isdigit():
                    entry[key] = int(numbers[index])
            state_path = f'{_SYSTEM_STATUS_SOURCES[2]}/{name}/operstate'
            try:
                state = _read_system_source(state_path).split('\n', 1)[0].strip()
            except OSError:
                facts['unreadable'].append(state_path)
            else:
                facts['sources'].append(state_path)
                if state:
                    entry['operstate'] = state
            facts['network'].append(entry)
    uname = getattr(os, 'uname', None)
    if callable(uname):
        try:
            identity = uname()
        except OSError:
            facts['unreadable'].append('os.uname()')
        else:
            facts['sources'].append('os.uname()')
            facts['identity'] = {'kernel': identity.release, 'architecture': identity.machine,
                                 'hostname': identity.nodename}
    return facts


def _system_status_report(facts):
    """Render measured facts as (answer, state, uncertainty, sources)."""
    facts = facts if isinstance(facts, dict) else {}
    memory = facts.get('memory') if isinstance(facts.get('memory'), dict) else {}
    identity = facts.get('identity') if isinstance(facts.get('identity'), dict) else {}
    network = [item for item in (facts.get('network') or []) if isinstance(item, dict)]
    sources = [item for item in (facts.get('sources') or []) if isinstance(item, str)]
    unreadable = [item for item in (facts.get('unreadable') or []) if isinstance(item, str)]
    uncertainty = []
    total = memory.get('total_kb')
    available = memory.get('available_kb')
    if memory:
        memory_line = f'Memory (total {_measured(total, "kB")}, available {_measured(available, "kB")})'
        if type(total) is int and type(available) is int and total >= available:
            memory_line += f', used {total - available} kB (MemTotal minus MemAvailable)'
        memory_line += f' from {_SYSTEM_STATUS_SOURCES[0]}.'
    else:
        memory_line = f'Memory: {_SYSTEM_STATUS_UNCHECKED}.'
        uncertainty.append('No memory figure was measured.')
    if network:
        interfaces = []
        for item in network[:_SYSTEM_STATUS_MAX_INTERFACES]:
            name = item.get('name')
            state = item.get('operstate')
            interfaces.append(f'{name}: link {state if isinstance(state, str) else _SYSTEM_STATUS_UNCHECKED}, '
                              f'rx_bytes {_measured(item.get("rx_bytes"), "bytes")}, '
                              f'tx_bytes {_measured(item.get("tx_bytes"), "bytes")}')
        network_line = 'Network interfaces: ' + '; '.join(interfaces) + f' (from {_SYSTEM_STATUS_SOURCES[1]}).'
    elif _SYSTEM_STATUS_SOURCES[1] in sources:
        network_line = f'Network interfaces: none reported by {_SYSTEM_STATUS_SOURCES[1]}.'
    else:
        network_line = f'Network interfaces: {_SYSTEM_STATUS_UNCHECKED}.'
        uncertainty.append('No interface counter was measured.')
    def text(key):
        value = identity.get(key)
        return value if isinstance(value, str) and value else _SYSTEM_STATUS_UNCHECKED
    identity_line = (f'System: kernel {text("kernel")}, architecture {text("architecture")}, '
                     f'hostname {text("hostname")}.')
    cpu = facts.get('cpu') if isinstance(facts.get('cpu'), dict) else {}
    cpu_line = ('CPU: ' + cpu['model'] + ' (from /proc/cpuinfo).'
                if isinstance(cpu.get('model'), str) and cpu['model']
                else 'CPU: ' + _SYSTEM_STATUS_UNCHECKED + '.')
    if not sources:
        uncertainty.append('The measurement pass returned no readable source.')
    answer = '\n'.join([
        'Live system status, measured now rather than cached:',
        memory_line,
        network_line,
        identity_line,
        cpu_line,
        'Reachability is ' + _SYSTEM_STATUS_UNCHECKED + ': this reads local kernel counters only and sends no traffic.',
    ])
    if sources:
        answer += '\nSources read: ' + ', '.join(dict.fromkeys(sources)) + '.'
    if unreadable:
        answer += '\nCould not read: ' + ', '.join(dict.fromkeys(unreadable)) + '.'
    if facts.get('uncertainty'):
        answer += '\n' + facts['uncertainty']
    if uncertainty:
        answer += '\n\nUncertainty: ' + '; '.join(uncertainty)
    return answer, ('available' if memory or network else 'unavailable'), uncertainty, list(dict.fromkeys(sources))


class AssistanceDispatch:
    """Serial core-owned registry, with a separate fail-closed effect broker.

    ``core_provider`` is the one seam Phase 2 adds: when it is present, retrieval
    and current-file reads go through the shared native search core, so a
    conversation cannot keep an older selected-folder index alive as a second
    source of file answers. There is no corresponding authority seam — the
    provider is a read/effect client and owner policy is not reachable from here.
    """

    def __init__(self, preferences, *, manifest, knowledge, apps, storage=None,
                 qt_call=None, scope_inspector=None, system_probe=None, clock=time.monotonic,
                 core_provider=None):
        self.preferences = preferences
        self.manifest, self.knowledge, self.apps = manifest, knowledge, apps
        self.storage, self.qt_call = storage, qt_call or (lambda callback: callback())
        self._scope_inspector = scope_inspector or self._inspect_scope
        self._system_probe = system_probe or _read_system_facts
        self._clock = clock
        self.core = core_provider
        self._pending = {}
        self._epoch = 0
        self._executing = None
        self._effect_gate = threading.Lock()
        self._registered_roots = {item.root_id:item for item in manifest.list_roots()}
        self.broker = CapabilityBroker(assistance_authorizer=self._authorize,
            assistance_effect_guard=self._admit_effect,offline=True)

    # -- native core retrieval seam --
    def core_state(self) -> dict:
        """Current core availability and owner scope, for an entry point banner."""
        if self.core is None:
            return {'state':'legacy','detail':'no native search core is wired to this session'}
        return self.core.availability()

    def owner_policy_change_unsupported(self, *_arguments, **_keywords):
        """There is no assistant path to owner authority. This method only refuses."""
        raise PermissionError(
            'Owner search scope, exclusions and the indexing pause are changed in Herizon settings, where an '
            'authorized owner confirms the change through the system policy agent. Nothing said in a '
            'conversation can widen or reset that authority.')

    def _core_search(self, query, root_ids, cursor):
        """One answer through the shared provider, in the page shape callers read.

        Saved folder ids travel to the provider as a *request*, never as an index:
        the provider answers from the owner's current scope and says so in a
        notice. An outage becomes a refusal with the provider's own reason, so no
        caller can mistake it for "no files matched".
        """
        offset = 0
        if cursor is not None:
            try:
                offset = max(0, int(str(cursor)))
            except ValueError as refused:
                raise ValueError('search cursor must be a numeric offset') from refused
        try:
            return self.core.search(query, root_ids=tuple(root_ids or ()), offset=offset)
        except (CoreUnavailable, SettingsError) as refusal:
            raise PermissionError(refusal.message) from refusal

    # -- native core current-file identity and effect --
    #
    # A core result travels to an effect inside the *existing* citation schema,
    # because the capability broker validates that shape and no read-only file may
    # be widened for convenience. The citation's relative_path carries the
    # absolute canonical path the core reported; mount id travels as root_id and
    # the policy generation as generation. Currency is then re-proved by the core
    # itself (size, mtime and recorded hash), exactly as the legacy path re-proves
    # it through the manifest.
    _CITATION_FIELDS = {'root_id', 'relative_path', 'generation', 'size', 'mtime_ns', 'digest', 'source_kind'}

    @staticmethod
    def _core_citation(value):
        citation = json.loads(value) if isinstance(value, str) else value
        if not isinstance(citation, dict) or set(citation) != AssistanceDispatch._CITATION_FIELDS:
            raise ValueError('A core result needs its exact citation fields')
        for key in ('generation', 'size', 'mtime_ns'):
            if type(citation[key]) is not int or citation[key] < 0:
                raise ValueError(f'citation {key} is invalid')
        if citation['source_kind'] != 'text':
            raise PermissionError(
                'The owner policy records only metadata for this file, so its contents cannot be opened; '
                'its name remains searchable')
        if not re.fullmatch(r'[0-9a-f]{64}', str(citation['digest'])):
            raise ValueError('the recorded content hash is not a sha256')
        return citation

    def _core_identity(self, citation):
        """The canonical current-file identity a citation stands for."""
        path = citation['relative_path']
        normalized = _core_normalize_path(path)
        if normalized != path:
            raise ValueError('The result path was not canonical')
        identity = canonical_identity({
            'path': normalized,
            'name': os.path.basename(normalized),
            'kind': 'file',
            'size': citation['size'],
            'mtime_ns': citation['mtime_ns'],
            'mount_id': citation['root_id'],
            'content_hash': citation['digest'],
            'identity_state': 'verified',
            'trusted': True,
            'policy_generation': citation['generation'],
        })
        return identity

    def _core_app_digest(self, citation, app):
        return hashlib.sha256((json.dumps(citation, sort_keys=True) + app.identity_digest).encode()).hexdigest()

    def _core_proposal(self, target_id, args):
        if set(args) != {'citation', 'app_id'} or args['app_id'] != 'editor':
            raise PermissionError('This target or argument schema has no registered local action')
        citation = self._core_citation(args['citation'])
        if citation['root_id'] != target_id:
            raise PermissionError('Select an exact current result')
        identity = self._core_identity(citation)
        # The native read schema requires at least one byte. Discard it after
        # the core rechecks the current size, timestamp and recorded digest.
        self.core.read_current(identity, max_bytes=1)
        app = self.apps.snapshot(args['app_id'])
        target = TargetIdentity('file', citation['root_id'], os.path.basename(identity['path']),
                                self._core_app_digest(citation, app))
        return self._new('files.open', target, dict(args),
                         'Open a read-only snapshot of these verified current bytes, re-read from the native '
                         'search core at confirmation time, in the text editor. Use Save As to make an '
                         'editable copy.')

    def _core_authorize(self, proposal):
        citation = self._core_citation(proposal.arguments['citation'])
        identity = self._core_identity(citation)
        read = self.core.read_current(identity, max_bytes=1)
        app = self.apps.snapshot(proposal.arguments['app_id'])
        if self._core_app_digest(citation, app) != proposal.precondition_digest:
            raise PermissionError('The selected file or registered editor changed')
        if (read.get('policy') or {}).get('generation') != citation['generation']:
            raise PermissionError('The owner policy changed; review the result again')
        return citation, identity, app

    def _core_open(self, proposal):
        citation, identity, app = self._core_authorize(proposal)
        read = self.core.read_current(identity, max_bytes=1_048_577)
        data = read.get('data') or b''
        if (len(data) > 1_048_576 or read.get('truncated')
                or read['content_hash'] != hashlib.sha256(data).hexdigest()
                or read['content_hash'] != citation['digest']
                or read['size'] != citation['size']):
            raise PermissionError('The selected document changed before opening')
        # Recheck currency once the snapshot exists, then freeze it: an ordinary
        # descriptor pins the inode, not its bytes.
        self.core.read_current(identity, max_bytes=1)
        import fcntl
        snapshot = os.memfd_create('Herizon verified document', os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(snapshot, view):]
            os.lseek(snapshot, 0, os.SEEK_SET)
            seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
            fcntl.fcntl(snapshot, fcntl.F_ADD_SEALS, seals)
            outcome = self.apps.open(proposal.arguments['app_id'], app, document_fd=snapshot)
        finally:
            os.close(snapshot)
        return Receipt('files.open', proposal.target, {'citation': citation},
                       {**outcome.after, 'read_only_snapshot': True, 'snapshot_digest': read['content_hash'],
                        'source': read.get('source', 'current_file'),
                        'policy_generation': citation['generation']},
                       outcome.state, outcome.uncertainty, outcome.recovery_options)

    def _core_explain_search(self, query, context, base):
        """Answer a find-my-files request from the shared core, or say it is down.

        A dict always comes back on an outage, which is what keeps the request off
        the model: no chat answer is presented in place of current files.
        """
        try:
            outcome = self._core_search(query, (), None)
        except PermissionError as refusal:
            return {**base,'state':'unavailable','answer':str(refusal),'actions':[],'citations':[]}
        page=_json(outcome.page)
        identities=list(outcome.hits)
        actions=[]
        for hit in page['results'][:5]:
            citation=hit['citation']
            if citation['source_kind']!='text':
                continue
            try:
                proposal=self.propose({'capability_id':'files.open','target_id':citation['root_id'],
                    'arguments':{'citation':json.dumps(citation,sort_keys=True),'app_id':'editor'}},context)['proposal']
            except (OSError, ValueError, PermissionError, AttributeError, SettingsError):
                continue
            actions.append({'id':proposal['proposal_id'],'label':'Review '+hit['display_name'],
                            'requires_confirmation':True,'proposal':proposal})
        answer='\n\n'.join(
            identity['name']+'\n'+identity['path']+'\n'+identity_summary(identity) for identity in identities[:8])
        scope = outcome.scope
        framing = ('Search is incomplete; these are current results from the indexed portion.'
                   if not page['complete'] else
                   f'Searched the owner’s current scope ({"restricted roots" if scope.restricted else "full local namespace"}, '
                   f'policy generation {scope.generation}).')
        if not answer:
            answer=('No current file matched that search. ' if page['complete'] else 'Nothing was confirmed yet. ') + framing
        else:
            answer+='\n\n'+framing
        for notice in outcome.notices:
            answer+='\n'+notice
        return {**base,'answer':answer,'actions':actions,
                'citations':[dict(identity,excerpt=identity_summary(identity)) for identity in identities[:8]],
                'search_page':page,'scope':scope.to_dict()}

    def wire(self, service):
        for operation in ('explain','suggest','retrieve','propose','confirm'):
            service.register_operation(operation, getattr(self,operation))
        service.register_proposal_invalidator(self.invalidate_proposals)
        service.register_status_provider(self.metadata_status)
        service.register_receipt_intent_provider(self.receipt_intent)

    def receipt_intent(self, proposal_id):
        """Copy a current typed preview for durable recovery before dispatch."""
        with self._effect_gate:
            pending = self._pending.get(proposal_id)
            if (pending is None or pending.epoch != self._epoch
                    or self._clock() - pending.created >= 60):
                raise PermissionError('The reviewed action is no longer current')
            return _json(pending.proposal)

    def metadata_status(self):
        # Labels from the last checked registration are metadata, not authority.
        return {'registered_roots':[_json(item) for item in tuple(self._registered_roots.values())[:32]]}

    def invalidate_proposals(self):
        # Control-loop hook: no filesystem, Qt wait, external effect or lock wait.
        with self._effect_gate:
            self._epoch += 1
            self._pending.clear()
        if self.storage:
            self.storage.invalidate_proposals()

    def _enabled(self):
        prefs = self.preferences.load()
        if not prefs.core_enabled or prefs.privacy_paused:
            raise PermissionError('Local assistance is paused')
        return prefs

    @staticmethod
    def _inspect_scope(path):
        fd, identity = _open_root(Path(path), os.getuid())
        try:
            return identity['canonical']
        finally:
            os.close(fd)

    def _roots(self, requested):
        prefs = self._enabled()
        issued = {record.root_id:record for record in self.manifest.list_roots()}
        if any(root_id not in prefs.root_ids or root_id not in issued for root_id in requested):
            raise PermissionError('Select current registered folders before searching')
        return issued

    def _new(self, capability, target, arguments, effect):
        expiry = datetime.fromtimestamp(time.time()+60,timezone.utc).isoformat().replace('+00:00','Z')
        return Proposal(secrets.token_hex(16),capability,target,dict(arguments),target.identity_digest,
                        effect,'Current user',expiry)

    def _save(self, proposal, epoch):
        now = self._clock()
        self._pending = {key:item for key,item in self._pending.items() if now-item.created < 60}
        if epoch != self._epoch:
            raise PermissionError('Action preparation was cancelled')
        if len(self._pending) >= 256:
            raise PermissionError('Review or cancel the existing action proposals first')
        # Copy the arguments: a returned/UI dictionary cannot mutate authority.
        value = Proposal(**{**asdict(proposal),'target':proposal.target,'arguments':dict(proposal.arguments)})
        self._pending[value.proposal_id] = _Pending(value,now,epoch)
        return {'proposal':_json(value)}

    def propose(self, payload, context):
        self._enabled()
        epoch = self._epoch
        capability, target_id, args = payload['capability_id'],payload['target_id'],payload['arguments']
        if capability=='apps.open' and args=={}:
            target = self.apps.snapshot(target_id)
            proposal=self._new(capability,target,{},f'Open {target.display_name} on this desktop')
        elif capability=='files.open' and self.core is not None:
            proposal=self._core_proposal(target_id,args)
        elif capability=='scope.add' and target_id=='selected-directory' and set(args)=={'uri'}:
            if len(self.preferences.load().root_ids)>=32:
                raise PermissionError('Remove a selected folder before adding another')
            path = Path(selected_uri_path(args['uri']))
            digest = self._scope_inspector(path)
            target=TargetIdentity('directory','selected-directory',str(path),digest)
            proposal=self._new(capability,target,args,'Register only this selected folder for local manifest and Q-RAG search')
        elif capability=='scope.revoke' and args=={}:
            root=self._roots([target_id])[target_id]
            target=TargetIdentity('directory',target_id,root.display_path,root.canonical_identity)
            proposal=self._new(capability,target,{},'Remove this folder from local search authority immediately')
        elif capability in {'storage.mount','storage.eject'} and self.storage and args=={}:
            prepare=self.storage.propose_mount if capability=='storage.mount' else self.storage.propose_eject
            proposal=self.qt_call(lambda:prepare(target_id))
        elif capability=='files.open' and set(args)=={'citation','app_id'} and args['app_id']=='editor':
            citation=_citation(json.loads(args['citation']))
            if citation.root_id != target_id or citation.source_kind!='text':
                raise PermissionError('Select an exact current text result')
            self._roots([citation.root_id])
            self.manifest.read_current(citation)
            app=self.apps.snapshot(args['app_id'])
            digest=hashlib.sha256((json.dumps(asdict(citation),sort_keys=True)+app.identity_digest).encode()).hexdigest()
            target=TargetIdentity('file',target_id,citation.relative_path,digest)
            proposal=self._new(capability,target,args,'Open a read-only snapshot of these verified current text bytes in the text editor. Use Save As to make an editable copy.')
        else:
            raise PermissionError('This target or argument schema has no registered local action')
        return self._save(proposal,epoch)

    def _authorize(self, proposal):
        self._enabled()
        pending=self._executing
        if not pending or proposal!=pending.proposal or pending.epoch!=self._epoch or self._clock()-pending.created>=60:
            raise PermissionError('Review this exact current proposal before continuing')
        cap=proposal.capability_id
        if cap=='apps.open' and self.apps.snapshot(proposal.target.stable_id)!=proposal.target:
            raise PermissionError('The registered application changed')
        if cap=='scope.add' and self._scope_inspector(Path(selected_uri_path(proposal.arguments['uri'])))!=proposal.precondition_digest:
            raise PermissionError('The selected folder identity changed')
        if cap=='scope.revoke':
            root=self._roots([proposal.target.stable_id])[proposal.target.stable_id]
            if root.canonical_identity!=proposal.precondition_digest:
                raise PermissionError('The selected folder identity changed')
        if cap=='files.open' and self.core is not None:
            self._core_authorize(proposal)
            return
        if cap=='files.open':
            citation=_citation(json.loads(proposal.arguments['citation']))
            self._roots([citation.root_id])
            self.manifest.read_current(citation)
            app=self.apps.snapshot(proposal.arguments['app_id'])
            digest=hashlib.sha256((json.dumps(asdict(citation),sort_keys=True)+app.identity_digest).encode()).hexdigest()
            if digest!=proposal.precondition_digest:
                raise PermissionError('The selected file or registered editor changed')

    def _admit_effect(self, proposal):
        self._enabled()
        # No filesystem/Qt/model call is held under this metadata-only gate.
        # Invalidation before admission wins; after admission the effect is
        # underway and its durable receipt must describe the real outcome.
        with self._effect_gate:
            pending=self._executing
            if not pending or proposal!=pending.proposal or pending.epoch!=self._epoch or self._clock()-pending.created>=60:
                raise PermissionError('The action was cancelled before effect admission')

    def confirm(self, payload, context):
        self._enabled()
        pending=self._pending.pop(payload['proposal_id'],None)
        if not pending or pending.epoch!=self._epoch or self._clock()-pending.created>=60:
            raise PermissionError('Proposal is missing, expired or cancelled; review again')
        proposal=pending.proposal
        self._executing=pending
        root=None
        try:
            if proposal.capability_id.startswith('storage.'):
                # StorageAdapter itself dispatches through this same broker.
                receipt=self.qt_call(lambda:self.storage.execute(proposal.proposal_id))
            else:
                def effect():
                    nonlocal root
                    cap=proposal.capability_id
                    if cap=='apps.open':
                        return self.apps.open(proposal.target.stable_id,proposal.target)
                    if cap=='scope.add':
                        selected=Path(selected_uri_path(proposal.arguments['uri']))
                        root=self.manifest.add_root(selected)
                        if root.canonical_identity!=proposal.precondition_digest:
                            self.manifest.revoke_root(root.root_id)
                            raise PermissionError('The selected folder changed during registration')
                        prefs=self.preferences.load()
                        try:
                            self.preferences.set_root_ids(tuple(dict.fromkeys((*prefs.root_ids,root.root_id))))
                        except Exception:
                            self.manifest.revoke_root(root.root_id)
                            raise
                        self._registered_roots[root.root_id]=root
                        return Receipt(cap,proposal.target,{'registered':False},{'root':asdict(root)},'observed',(),())
                    if cap=='scope.revoke':
                        root_id=proposal.target.stable_id
                        self.manifest.revoke_root(root_id)
                        self._registered_roots.pop(root_id,None)
                        prefs=self.preferences.load()
                        self.preferences.set_root_ids(tuple(x for x in prefs.root_ids if x!=root_id))
                        return Receipt(cap,proposal.target,{'registered':True},{'registered':False},'observed',(),())
                    if cap=='files.open' and self.core is not None:
                        return self._core_open(proposal)
                    return self._open_current_file(proposal)
                receipt=self.broker.dispatch_assistance(proposal,effect)
            result={'state':receipt.state,'message':proposal.effect_summary,'receipt':_json(receipt),'actions':[]}
            if root is not None and proposal.capability_id=='scope.add':
                result['root']=_json(root)
            return result
        finally:
            self._executing=None

    def _open_current_file(self, proposal):
        citation=_citation(json.loads(proposal.arguments['citation']))
        self._roots([citation.root_id])
        self.manifest.read_current(citation)
        root_path=self.manifest.root_path(citation.root_id)
        root_fd,identity=_open_root(root_path,os.getuid())
        try:
            fd=_open_relative_file(root_fd,citation.relative_path)
        finally:
            os.close(root_fd)
        try:
            info=os.fstat(fd)
            data=_read_fd_bytes(fd,1_048_577)
            if len(data)>1_048_576 or info.st_size!=citation.size or info.st_mtime_ns!=citation.mtime_ns or hashlib.sha256(data).hexdigest()!=citation.digest:
                raise PermissionError('The selected document changed before opening')
            # Recheck generation/watch state after acquiring the exact descriptor.
            self.manifest.read_current(citation)
            app=self.apps.snapshot(proposal.arguments['app_id'])
            expected=hashlib.sha256((json.dumps(asdict(citation),sort_keys=True)+app.identity_digest).encode()).hexdigest()
            if expected!=proposal.precondition_digest:
                raise PermissionError('The registered editor changed before opening')
            # An ordinary descriptor pins the inode, not its bytes. Freeze the
            # just-verified bounded snapshot so an in-place writer cannot change
            # what the editor consumes after the registered dispatch.
            import fcntl
            snapshot=os.memfd_create('Herizon verified document',os.MFD_CLOEXEC|os.MFD_ALLOW_SEALING)
            try:
                view=memoryview(data)
                while view:
                    view=view[os.write(snapshot,view):]
                os.lseek(snapshot,0,os.SEEK_SET)
                seals=fcntl.F_SEAL_WRITE|fcntl.F_SEAL_GROW|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_SEAL
                fcntl.fcntl(snapshot,fcntl.F_ADD_SEALS,seals)
                self.manifest.read_current(citation)
                outcome=self.apps.open(proposal.arguments['app_id'],app,document_fd=snapshot)
            finally:
                os.close(snapshot)
            return Receipt('files.open',proposal.target,{'citation':asdict(citation)},
                           {**outcome.after,'read_only_snapshot':True,'snapshot_digest':citation.digest},outcome.state,
                           outcome.uncertainty,outcome.recovery_options)
        finally:
            os.close(fd)

    def retrieve(self, payload, context):
        if self.core is not None:
            return _json(self._core_search(payload['query'], payload['root_ids'],
                                           payload.get('cursor')).page)
        self._roots(payload['root_ids'])
        deadline=self._clock()+30
        if payload.get('cursor') is None:
            for root_id in payload['root_ids']:
                if self._clock()>=deadline:
                    break
                try:
                    self.manifest.reconcile(root_id,_deadline=deadline)
                except _TimeSliceExpired:
                    break
        page=self.manifest.search(payload['query'],payload['root_ids'],payload.get('cursor'),_deadline=deadline)
        self._roots(payload['root_ids'])
        self._registered_roots = {record.root_id:record for record in self.manifest.list_roots()
                                  if record.root_id in self.preferences.load().root_ids}
        return _json(page)

    def suggest(self, payload, context):
        self._enabled()
        shell=ShellState(**payload['shell_state'])
        suggestions=self.knowledge.suggest(payload['line'],payload['cursor'],shell)
        uncertainty=() if suggestions else ('No suggestion is verified by the current installed command inventory',)
        return _json(SuggestionSet('available' if suggestions else 'unknown',tuple(suggestions),self.knowledge.inventory_generation,uncertainty))

    def _prepare_registered_app(self, app_id, display_name, context, base):
        """Return an expiring app proposal. Confirmation uses the regular receipt path."""
        try:
            preview=self.propose({'capability_id':'apps.open','target_id':app_id,'arguments':{}},context)
        except (OSError,ValueError,PermissionError):
            return {**base,'state':'unavailable','answer':'That registered application is unavailable. Use the desktop menu while its installed identity is checked.'}
        proposal=preview['proposal']
        return {**base,'state':'available','answer':f'Review opening {display_name}. Nothing has been launched.',
                'message':'Approval required','actions':[{'id':proposal['proposal_id'],
                'label':'Review '+display_name,'requires_confirmation':True,'proposal':proposal}]}

    def explain(self, payload, context):
        self._enabled()
        query=payload['query'].strip()
        from li.manual_qrag import explicit
        if payload.get("draft") is True:return None
        if "observed" not in payload:
            from li.topics import guidance
            reply=guidance(query)
            if reply is not None:return reply
        from li.rc_dialogue import service_help
        answer=service_help(query)
        if answer:
            return {'actions':[],'citations':[] if not answer.startswith(("I'm Herizon","No. I'm Herizon",'Herizon runs offline','Herizon runs on the CPU','Qwen3 0.6B')) and answer!='Herizon' else [{'path':'/opt/herizon/controller/QWEN.md'}],'heads':{},'state':'available','message':'Local desktop help','answer':answer}
        if explicit(query):
            return None
        lower=query.casefold().rstrip('?.!')
        base={'actions':[],'citations':[],'heads':{},'state':'available','message':'Local desktop help'}
        if re.fullmatch(r'(?:please )?(?:tell me about|what is|about|describe) (?:this (?:os|system)|herizon(?: linux)?)',lower):
            return {**base,'answer':'Herizon Linux is built on Debian 13 (Trixie) with the XFCE 4.20 desktop and private, CPU-local offline AI. Click Manual in chat (or run `herizon-manual` / `man herizon`) for the searchable offline User Manual. In Bash, Tab keeps normal completion and Shift+Tab previews insertion-only suggestions. Native search scope and exclusions are configured in Settings -> Native search scope (Apply as owner). Hiding chat keeps local assistance running; Pause assistance stops it.'}
        from li.herizon_grounding import grounded_desktop_answer
        grounded = grounded_desktop_answer(query)
        if grounded is not None:
            return {**base, 'answer': grounded['answer'], 'citations': grounded.get('citations', [])}
        if re.fullmatch(r"(?:please )?(?:demonstrate your abilities|show me what you can do|give me a demo)",lower):
            details=self.knowledge.explain("ls",ShellState(None, {}, {}, "none"))
            return {**base,"answer":"Command preview only. Nothing ran.\n\nls -la\n\nThis lists entries in the current directory. -l shows permissions, owner, size and time. -a includes hidden names such as .config. To inspect another folder, use ls -la -- \"My Folder\".",
                    "citations":[dict(item) for item in details.sources],"heads":{"route":"command_demo"}}
        if re.fullmatch(r"(?:what does |explain )?ls -(?:la|al)(?: do)?",lower):
            details=self.knowledge.explain("ls",ShellState(None, {}, {}, "none"))
            return {**base,"answer":"ls -la lists entries in the current directory. The -l flag gives a long listing with permissions, ownership, size and time. The -a flag includes hidden names.",
                    "citations":[dict(item) for item in details.sources],"heads":{"route":"command_help"}}
        if re.fullmatch(
                r'(?:please )?(?:how (?:do|can) i|help me (?:run|find) '
                r'(?:the (?:correct )?|a )?command to) (?:list|show) '
                r'(?:the )?files in my home (?:folder|directory)', lower):
            details = self.knowledge.explain('ls', ShellState(None, {}, {}, 'none'))
            if details.state != 'available' or not details.sources:
                return {**base, 'state': 'unknown' if details.state == 'available' else details.state,
                        'answer': details.text, 'citations': [dict(source) for source in details.sources],
                        'warnings': list(details.warnings), 'uncertainty': list(details.uncertainty)}
            return {**base, 'answer': 'In your terminal, run:\n\n```bash\nls -- "$HOME"\n```\n\n'
                    'This lists your home folder even when the terminal is in another directory. '
                    'It does not list subfolders recursively or run anything automatically.\n\n'
                    + details.text,
                    'citations': [dict(source) for source in details.sources],
                    'warnings': list(details.warnings), 'uncertainty': list(details.uncertainty)}
        if re.fullmatch(r"(?:tell me about|compare|explain|what (?:is|are)) (?:ram|memory) (?:and|vs|versus) (?:storage|disk)",lower):
            return None  # conceptual question, never substitute measurements
        if lower in ("what time is it","what is the time","what's the time","tell me the time","current time"):
            from datetime import datetime
            return {**base,"answer":datetime.now().astimezone().strftime("Local time: %H:%M:%S %Z (%A, %d %B %Y)"),
                    "heads":{"route":"system_clock"}}
        if (_SYSTEM_STATUS_TRIGGER.match(lower) or re.fullmatch(
                r'(?:please )?(?:what|which) (?:cpu|processor)(?: do i have| is installed)?', lower)):
            try:
                facts = self._system_probe()
            except OSError:
                facts = {}
            answer, state, uncertainty, sources = _system_status_report(facts)
            result = {**base,'state':state,'answer':answer,'uncertainty':uncertainty,
                      'citations':[{'path':source} for source in sources]}
            try:
                from li.os_observed_models import make_observation
                result['observed'] = make_observation(facts, answer, state, uncertainty, sources)
            except (ValueError, TypeError):
                pass  # Oversized/unavailable measurements keep the normal read path.
            return result
        app_match=re.fullmatch(
            r'(?:please\s+)?(?:can you\s+(?:please\s+)?|could you\s+(?:please\s+)?)?'
            r'(?:open|launch|start)\s+(?:the\s+|a\s+)?'
            r'(terminal|file manager|text editor)'
            r'(?:\s+(?:please|for me))?',lower)
        if app_match:
            app={'terminal':'terminal','file manager':'file-manager','text editor':'editor'}[app_match[1]]
            display={'terminal':'Terminal','file-manager':'File Manager','editor':'Text Editor'}[app]
            return self._prepare_registered_app(app,display,context,base)
        packs_match=re.fullmatch(
            r'(?:please\s+)?(?:can you\s+(?:please\s+)?|could you\s+(?:please\s+)?)?'
            r'(?:open|launch|start|show)(?:\s+me)?\s+(?:the\s+|a\s+|my\s+)?'
            r'(?:app\s+)?packs?(?:\s+(?:window|app|ui))?'
            r'(?:\s+(?:please|for me))?',lower)
        packs_info=re.fullmatch(
            r'(?:please\s+)?(?:can you\s+|could you\s+)?'
            r'(?:tell me about|what (?:is|are)|describe|about)\s+(?:the\s+)?(?:app\s+)?packs?',lower)
        if packs_match or packs_info:
            return self._prepare_registered_app('packs','App Packs',context,base)
        search_match=re.fullmatch(r'(?:find|search|look for) (?:my )?(?:files|documents|notes)(?: about| containing| for)? (.+)',query,re.I)
        if not search_match:
            search_match=re.fullmatch(r'find (?:my )?(.+?) file in (?:the |my )?approved (?:test )?folder[.?]?',query,re.I)
        if search_match:
            if self.core is not None:
                return self._core_explain_search(search_match[1], context, base)
            roots=list(self.preferences.load().root_ids)
            if not roots:
                return {**base,'answer':'Select the folders you want Herizon to search first. Open Herizon Search to review and add exact folders; personal files are not searched by default.'}
            page=self.retrieve({'query':search_match[1],'root_ids':roots},context)
            actions=[]
            for hit in page['results'][:5]:
                if hit['citation']['source_kind']!='text':
                    continue
                try:
                    proposal=self.propose({'capability_id':'files.open','target_id':hit['citation']['root_id'],
                        'arguments':{'citation':json.dumps(hit['citation'],sort_keys=True),'app_id':'editor'}},context)['proposal']
                except (OSError,ValueError,PermissionError,AttributeError):
                    continue
                actions.append({'id':proposal['proposal_id'],'label':'Review '+hit['display_name'],'requires_confirmation':True,'proposal':proposal})
            answer='\n\n'.join(hit['display_name']+'\n'+hit['excerpt'] for hit in page['results'][:8])
            if not answer:
                answer='No current matching file was found in the selected folders.' if page['complete'] else 'Search is incomplete; no conclusion about absent files can be made. Try continuing the search.'
            elif not page['complete']:
                answer+='\n\nSearch is incomplete. These are current results from the inspected portion.'
            return {**base,'answer':answer,'actions':actions,'citations':[dict(hit['citation'],excerpt=hit['excerpt']) for hit in page['results'][:8]],'search_page':page}
        if re.search(r'\b(?:mount|eject|unmount)\b.*\b(?:drive|disk|usb|volume)\b',lower):
            if not self.storage:
                return {**base,'state':'unavailable','answer':'Storage assistance is unavailable. The file manager can still show and mount your drives.'}
            actions=[]
            for view in self.qt_call(self.storage.list_devices)[:8]:
                capability='storage.eject' if re.search(r'\b(?:eject|unmount)\b',lower) else 'storage.mount'
                try:
                    proposal=self.propose({'capability_id':capability,'target_id':view.device_id,'arguments':{}},context)['proposal']
                except (OSError,ValueError,PermissionError):
                    continue
                actions.append({'id':proposal['proposal_id'],'label':'Review '+proposal['target']['display_name'],'requires_confirmation':True,'proposal':proposal})
            return {**base,'answer':'Select and review the exact drive below. System, boot and unsupported volumes require manual administration.' if actions else 'No supported data volume is available for that action. Check the connection and the file manager.', 'actions':actions}
        explain_mention=getattr(self.knowledge,'explain_mention',None)
        if callable(explain_mention):
            mentioned=explain_mention(query,ShellState(None,{}, {},'none'))
            if mentioned is not None:
                return {**base,'state':mentioned.state,'answer':mentioned.text,
                        'citations':[dict(source) for source in mentioned.sources],
                        'warnings':list(mentioned.warnings)}
        # Preserve the bounded high-impact mention checks above in every
        # language. Ordinary sentences are not shell argument vectors.
        from li.rc_intent import command_candidate
        if not command_candidate(query):
            return None
        command=query
        match=re.fullmatch(r'(?:what does|explain|help with)\s+(.+?)(?:\s+do)?[?]?',query,re.I)
        if match:
            command=match[1].strip('` ')
        shell=ShellState(None,{}, {},'none')
        explanation=self.knowledge.explain(command,shell)
        effect=self.knowledge.classify_effects(command,shell) if hasattr(self.knowledge,'classify_effects') else explanation
        first=command.split()[0].rsplit('/',1)[-1] if command.split() else ''
        commands=getattr(self.knowledge,'_data',{}).get('commands',{})
        if explanation.state=='available' or first in commands or first in {'rm','dd','mkfs','mount','umount','sudo','chmod','chown'}:
            warnings=tuple(dict.fromkeys((*explanation.warnings,*effect.warnings)))
            answer=explanation.text
            if warnings:
                answer+='\n\nWarning: '+'\n'.join(warnings)
            if explanation.uncertainty:
                answer+='\n\nUncertainty: '+'; '.join(explanation.uncertainty)
            return {**base,'state':explanation.state,'answer':answer,'citations':[dict(source) for source in explanation.sources], 'warnings':list(warnings)}
        if lower.strip(' ?.') in ('explain which','what does which do','help with which'):
            return {**base,'answer':"General guidance only. I couldn't verify an installed manual for which. It searches PATH for an executable. Use command -v to check what the current shell resolves, including built-ins."}
        # Only this sentinel admits the owned 0.6/head read-only fallback.
        # No model result can bypass registered Proposal confirmation.
        return None
