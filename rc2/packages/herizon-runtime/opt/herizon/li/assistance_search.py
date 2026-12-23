"""One selected-scope search client for the desktop, CLI and file manager."""
from __future__ import annotations

from datetime import datetime
from dataclasses import asdict
import json
import os
from pathlib import PurePosixPath
import re
from urllib.parse import unquote_to_bytes, urlsplit

from li.os_assistance_protocol import Citation, Proposal, ProtocolError, Receipt, RootRecord, SearchHit, SearchPage, TargetIdentity


def _object(value, keys, label):
    if type(value) is not dict or set(value) != set(keys):
        raise ProtocolError('invalid_result', f'Local {label} fields are invalid')
    return value


def _text(value, label, limit=4096, empty=False, multiline=False):
    allowed_controls='\t\n\r' if multiline else ''
    if type(value) is not str or len(value) > limit or (not empty and not value) or any((ord(c) < 32 and c not in allowed_controls) or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ProtocolError('invalid_result', f'Local {label} is invalid')
    return value


def _integer(value, label, maximum=2**63-1):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ProtocolError('invalid_result', f'Local {label} is invalid')
    return value


def decode_proposal(value) -> Proposal:
    value = _object(value, ('proposal_id','capability_id','target','arguments','precondition_digest','effect_summary','privilege','expires_at_utc'), 'proposal')
    target = _object(value['target'], ('kind','stable_id','display_name','identity_digest'), 'target')
    identity = TargetIdentity(*(_text(target[key], key) for key in ('kind','stable_id','display_name','identity_digest')))
    if not re.fullmatch(r'[0-9a-f]{64}', identity.identity_digest):
        raise ProtocolError('invalid_result', 'Local target digest is invalid')
    arguments = value['arguments']
    if type(arguments) is not dict or len(arguments) > 32:
        raise ProtocolError('invalid_result', 'Local proposal arguments are invalid')
    for key, arg in arguments.items():
        _text(key, 'argument key', 128)
        if type(arg) not in (str, int, bool, type(None)):
            raise ProtocolError('invalid_result', 'Local proposal argument type is invalid')
        if type(arg) is str:
            _text(arg, 'argument', 8192, empty=True)
        elif type(arg) is int:
            _integer(arg, 'argument')
    token = _text(value['proposal_id'], 'proposal ID', 128)
    if not re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', token):
        raise ProtocolError('invalid_result', 'Local proposal ID is invalid')
    expires = _text(value['expires_at_utc'], 'proposal expiry', 40)
    try:
        parsed = datetime.fromisoformat(expires.replace('Z','+00:00'))
        if parsed.tzinfo is None or parsed.utcoffset().total_seconds() != 0:
            raise ValueError()
    except ValueError:
        raise ProtocolError('invalid_result', 'Local proposal expiry is invalid') from None
    precondition = _text(value['precondition_digest'], 'precondition', 64)
    if not re.fullmatch(r'[0-9a-f]{64}', precondition):
        raise ProtocolError('invalid_result', 'Local proposal precondition is invalid')
    return Proposal(token, _text(value['capability_id'],'capability',128), identity, dict(arguments), precondition,
                    _text(value['effect_summary'],'effect'), _text(value['privilege'],'privilege',256), expires)


def selected_uri_path(uri: str) -> PurePosixPath:
    """Parse a selected local URI without looking up or granting any root."""
    if type(uri) is not str or len(uri) > 4096 or re.search(r'%(?![0-9A-Fa-f]{2})', uri):
        raise ValueError('Select a valid local folder URI')
    parsed = urlsplit(uri)
    if parsed.scheme != 'file' or parsed.netloc not in ('','localhost') or parsed.query or parsed.fragment:
        raise ValueError('Select a local folder on this computer')
    try:
        path = unquote_to_bytes(parsed.path).decode('utf-8', errors='strict')
    except UnicodeError:
        raise ValueError('Selected folder URI has invalid text') from None
    if not path.startswith('/') or '..' in path.split('/') or any(ord(c)<32 or ord(c)==127 for c in path) or '\\' in path:
        raise ValueError('Selected folder URI is not a safe absolute local path')
    return PurePosixPath(path)


def _citation(value):
    value = _object(value, ('root_id','relative_path','generation','size','mtime_ns','digest','source_kind'), 'citation')
    root = _text(value['root_id'],'root ID',128)
    relative = _text(value['relative_path'],'relative path')
    path = PurePosixPath(relative)
    if path.is_absolute() or any(p in ('','.', '..') for p in relative.split('/')) or '\\' in relative:
        raise ProtocolError('invalid_result','Local citation path is invalid')
    digest = _text(value['digest'],'citation digest',64)
    if not re.fullmatch(r'[0-9a-f]{64}',digest) or value['source_kind'] not in ('text','metadata'):
        raise ProtocolError('invalid_result','Local citation provenance is invalid')
    return Citation(root,relative,_integer(value['generation'],'generation'),_integer(value['size'],'size'),
                    _integer(value['mtime_ns'],'mtime'),digest,value['source_kind'])


def _page(value):
    value = _object(value, ('results','next_cursor','complete','stale_reason'), 'search page')
    if type(value['results']) is not list or len(value['results']) > 100 or type(value['complete']) is not bool:
        raise ProtocolError('invalid_result','Local search result bounds are invalid')
    hits = []
    for row in value['results']:
        row = _object(row, ('citation','display_name','excerpt'), 'search hit')
        hits.append(SearchHit(_citation(row['citation']),_text(row['display_name'],'display name'),
                              _text(row['excerpt'],'excerpt',empty=True,multiline=True)))
    cursor = None if value['next_cursor'] is None else _text(value['next_cursor'],'search cursor',512)
    stale = None if value['stale_reason'] is None else _text(value['stale_reason'],'search status',4096)
    if value['complete'] and (cursor is not None or stale is not None):
        raise ProtocolError('invalid_result','Local search completion is inconsistent')
    return SearchPage(tuple(hits),cursor,value['complete'],stale)


def _root(value):
    value = _object(value, ('root_id','canonical_identity','display_path','generation'), 'root')
    return RootRecord(_text(value['root_id'],'root ID',128),_text(value['canonical_identity'],'root identity'),
                      _text(value['display_path'],'root display path'),_integer(value['generation'],'root generation'))


class AssistanceSearch:
    def __init__(self, client, *, chooser=None):
        self.client, self.chooser = client, chooser
        self._last_request_id = None
        self._app = None
        self._previews = {}

    def _request(self, operation, payload, roots=()):
        context = {'client':'search','root_ids':list(roots),'shell':'none'}
        response = self.client.request(operation,payload,context)
        self._last_request_id = response.get('request_id')
        if response.get('state') == 'accepted':
            response = self.client.wait(self._last_request_id)
        if response.get('state') != 'complete':
            raise PermissionError('Search or selected action is unavailable; check your selected folders and assistance settings')
        result = response.get('payload',{}).get('result')
        if type(result) is not dict:
            raise ProtocolError('invalid_result','Local search response is invalid')
        return result

    def search(self, query: str, root_ids: list[str], cursor: str | None = None) -> SearchPage:
        payload = {'query':query,'root_ids':root_ids}
        if cursor is not None:
            payload['cursor'] = cursor
        return _page(self._request('retrieve',payload,root_ids))

    def prepare_add_uri(self, uri: str) -> Proposal:
        selected_uri_path(uri)
        result = self._request('propose', {'capability_id':'scope.add','target_id':'selected-directory','arguments':{'uri':uri}})
        proposal = decode_proposal(result.get('proposal'))
        if proposal.capability_id != 'scope.add' or proposal.target.kind != 'directory' or proposal.arguments != {'uri':uri}:
            raise PermissionError('Selected folder preview does not match your request')
        self._remember(proposal)
        return proposal

    def _remember(self, proposal):
        if len(self._previews)>=256:
            self._previews.pop(next(iter(self._previews)))
        stored=Proposal(**{**asdict(proposal),'target':proposal.target,'arguments':dict(proposal.arguments)})
        self._previews[proposal.proposal_id]=(stored,self._last_request_id)

    def cancel_preview(self, proposal):
        prior=self._previews.pop(proposal.proposal_id,None)
        if prior and prior[1]:
            self.client.cancel(prior[1])

    def _confirm(self, proposal):
        prior=self._previews.get(proposal.proposal_id)
        if prior is None or prior[0]!=proposal:
            raise PermissionError('Review this exact current proposal again')
        chooser = self.chooser
        if chooser is None:
            if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY') or os.environ.get('QT_QPA_PLATFORM')):
                raise PermissionError('Choose this folder from a graphical Herizon session')
            from PySide6.QtWidgets import QApplication
            from li.assistance_chooser import AssistanceChooser
            self._app = QApplication.instance() or QApplication([])
            chooser = AssistanceChooser()
        if not chooser.confirm(proposal):
            self.cancel_preview(proposal)
            raise PermissionError('Selected action was not approved')
        self._previews.pop(proposal.proposal_id,None)
        return self._request('confirm',{'proposal_id':proposal.proposal_id})

    def add_selected_uri(self, uri: str) -> RootRecord:
        proposal=self.prepare_add_uri(uri)
        return _root(self._confirm(proposal).get('root'))

    def prepare_revoke(self, root_id: str) -> Proposal:
        result=self._request('propose',{'capability_id':'scope.revoke','target_id':root_id,'arguments':{}})
        proposal=decode_proposal(result.get('proposal'))
        if proposal.capability_id!='scope.revoke' or proposal.target.stable_id!=root_id or proposal.arguments!={}:
            raise PermissionError('Folder removal preview does not match your selection')
        self._remember(proposal)
        return proposal

    def prepare_open(self, hit: SearchHit, app_id='editor') -> Proposal:
        if type(hit) is not SearchHit or type(hit.citation) is not Citation or app_id!='editor':
            raise ValueError('Select a current text result and its registered editor')
        citation=_citation(asdict(hit.citation))
        args={'citation':json.dumps(asdict(citation),sort_keys=True),'app_id':app_id}
        result=self._request('propose',{'capability_id':'files.open','target_id':citation.root_id,'arguments':args},[citation.root_id])
        proposal=decode_proposal(result.get('proposal'))
        if proposal.capability_id!='files.open' or proposal.target.stable_id!=citation.root_id or proposal.arguments!=args:
            raise PermissionError('File preview does not match your current result')
        self._remember(proposal)
        return proposal

    @staticmethod
    def _receipt(value, proposal):
        from li.capabilities.broker import _validate_assistance_receipt
        value=_object(value,('capability_id','target','before','after','state','uncertainty','recovery_options'),'receipt')
        target=_object(value['target'],('kind','stable_id','display_name','identity_digest'),'receipt target')
        receipt=Receipt(value['capability_id'],TargetIdentity(**target),value['before'],value['after'],value['state'],
                        tuple(value['uncertainty']),tuple(value['recovery_options']))
        return _validate_assistance_receipt(receipt,proposal)

    def revoke_root(self, root_id: str) -> Receipt:
        proposal=self.prepare_revoke(root_id)
        return self._receipt(self._confirm(proposal).get('receipt'),proposal)

    def open_result(self, hit: SearchHit, app_id='editor') -> Receipt:
        proposal=self.prepare_open(hit,app_id)
        return self._receipt(self._confirm(proposal).get('receipt'),proposal)
