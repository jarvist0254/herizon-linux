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


def _json(value):
    return json.loads(json.dumps(asdict(value), ensure_ascii=False, allow_nan=False))


@dataclass(frozen=True)
class _Pending:
    proposal: Proposal
    created: float
    epoch: int


class AssistanceDispatch:
    """Serial core-owned registry, with a separate fail-closed effect broker."""

    def __init__(self, preferences, *, manifest, knowledge, apps, storage=None,
                 qt_call=None, scope_inspector=None, clock=time.monotonic):
        self.preferences = preferences
        self.manifest, self.knowledge, self.apps = manifest, knowledge, apps
        self.storage, self.qt_call = storage, qt_call or (lambda callback: callback())
        self._scope_inspector = scope_inspector or self._inspect_scope
        self._clock = clock
        self._pending = {}
        self._epoch = 0
        self._executing = None
        self._effect_gate = threading.Lock()
        self._registered_roots = {item.root_id:item for item in manifest.list_roots()}
        self.broker = CapabilityBroker(assistance_authorizer=self._authorize,
            assistance_effect_guard=self._admit_effect,offline=True)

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
        """Prepare a routine app open for one-step service execution.

        The explicit user request is the authorization, but nothing launches
        here: the pending proposal reference travels to the service, which
        reserves the durable receipt first and then runs the registered
        confirm handler — the same reserve-before-dispatch/account-after
        order as a reviewed confirmation. A receipt failure or a cancellation
        beforehand therefore means no effect happened. This path is reachable
        only from exact user-input matches, never from model, retrieved, or
        generated content, so no forged action list can launch anything.
        """
        try:
            preview=self.propose({'capability_id':'apps.open','target_id':app_id,'arguments':{}},context)
        except (OSError,ValueError,PermissionError):
            return {**base,'state':'unavailable','answer':'That registered application is unavailable. Use the desktop menu while its installed identity is checked.'}
        proposal=preview['proposal']
        return {**base,'state':'available','answer':f'{display_name} was recognized and is opening now.',
                'message':f'{display_name} was recognized and is opening now.','actions':[],
                'auto_confirm':{'proposal_id':proposal['proposal_id']}}

    def explain(self, payload, context):
        self._enabled()
        query=payload['query'].strip()
        lower=query.casefold().rstrip('?.!')
        base={'actions':[],'citations':[],'heads':{},'state':'available','message':'Local desktop help'}
        if re.fullmatch(r'(?:please )?(?:tell me about|what is|about|describe) (?:this (?:os|system)|herizon(?: linux)?)',lower):
            return {**base,'answer':'Herizon Linux is a desktop for building, learning and everyday work. Local assistance is shared by chat, the terminal and selected folders. Use the desktop menu to open apps, or ask me to open Terminal. In Bash, Tab keeps normal completion; Shift+Tab reviews suggestions and inserts only the text you select. Local manifest and Q-RAG search reads only your selected folders and rechecks current files. Hiding chat keeps the assistance core running; Pause local assistance stops it. Disk installation keeps files and settings, and Herizon updates use the signed channel.'}
        if lower in {'hi','hello','hey'}:
            return {**base,'answer':'Hi. I can explain commands, help find files in selected folders, and prepare desktop or drive actions for your review.'}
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
        if search_match:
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
        # Only this sentinel admits the owned 0.6/head read-only fallback.
        # No model result can bypass registered Proposal confirmation.
        return None
