import json

import pytest

from li.os_assistance_dispatch import AssistanceDispatch
from li.os_assistance_preferences import PreferencesStore
from li.os_assistance_protocol import Explanation, Receipt, RootRecord, SearchPage, TargetIdentity


CONTEXT = {'client':'bubble','root_ids':[],'shell':'none'}


class Apps:
    def __init__(self):
        self.calls = []
        self.digest = 'a' * 64
    def snapshot(self, app_id):
        if app_id != 'terminal':
            raise PermissionError('Missing registered app')
        return TargetIdentity('application', app_id, 'Terminal', self.digest)
    def open(self, app_id, expected, *, document_fd=None):
        self.calls.append(app_id)
        return Receipt('apps.open', expected, {'running':False}, {'window_pid':123}, 'observed', (), ())


class Manifest:
    def __init__(self):
        self.roots = {}
        self.calls = []
    def add_root(self, path):
        from pathlib import Path
        path = Path(path).as_posix()
        self.calls.append(('add',path))
        root = RootRecord('issued-root', 'b' * 64, path, 0)
        self.roots[root.root_id] = root
        return root
    def list_roots(self):
        return tuple(self.roots.values())
    def root_path(self, root_id):
        from pathlib import Path
        return Path(self.roots[root_id].display_path)
    def revoke_root(self, root_id):
        self.calls.append(('revoke',root_id))
        del self.roots[root_id]
    def reconcile(self, root_id, cursor=None, *, _deadline=None):
        return SearchPage((),None,True,None)
    def search(self, query, root_ids, cursor=None, *, _deadline=None):
        self.calls.append(('search',query,root_ids,cursor))
        return SearchPage((),None,True,None)


class Knowledge:
    inventory_generation = 'c' * 64
    stale_package_inventory = False
    inventory_coverage = {'commands':10,'with_manual':9,'without_manual':1}
    def explain(self, query, shell):
        return Explanation('available', 'Installed command meaning', ({'path':'/usr/share/man/man1/rm.1.gz'},), ('This can wipe the OS!',) if '--no-preserve-root' in query else (), ())
    def suggest(self, line, cursor, shell):
        return []


@pytest.fixture
def core(tmp_path):
    prefs = PreferencesStore(tmp_path/'state')
    prefs.load()
    manifest, apps = Manifest(), Apps()
    identities = {'/home/tester/Documents':'b'*64}
    def inspect(path):
        if path.as_posix() not in identities:
            raise PermissionError('Not a selected readable folder')
        return identities[path.as_posix()]
    dispatch = AssistanceDispatch(prefs,manifest=manifest,knowledge=Knowledge(),apps=apps,scope_inspector=inspect)
    return dispatch,prefs,manifest,apps,identities


def test_os_overview_is_grounded_and_never_routes_to_document_refusal(core):
    dispatch,*_ = core
    result = dispatch.explain({'query':'tell me about this os'},CONTEXT)
    assert 'Herizon' in result['answer'] and 'Linux' in result['answer']
    assert 'Shift+Tab' in result['answer'] and 'selected folders' in result['answer']
    assert result['actions'] == []
    assert 'Typed console read' not in result['answer']


def test_open_terminal_request_prepares_service_effect_without_launching(core):
    dispatch,prefs,manifest,apps,_ = core
    result = dispatch.explain({'query':'open terminal'},CONTEXT)
    assert result['actions'] == []
    assert result['state'] == 'available'
    assert type(result['auto_confirm']['proposal_id']) is str
    assert apps.calls == []
    pending = dispatch._pending[result['auto_confirm']['proposal_id']].proposal
    assert pending.capability_id == 'apps.open'
    assert pending.target.stable_id == 'terminal' and pending.arguments == {}


def test_direct_proposal_still_confirms_only_once(core):
    dispatch,prefs,manifest,apps,_ = core
    proposal = dispatch.propose(
        {'capability_id':'apps.open','target_id':'terminal','arguments':{}},CONTEXT)['proposal']
    assert apps.calls == []
    result = dispatch.confirm({'proposal_id':proposal['proposal_id']},CONTEXT)
    assert result['receipt']['state'] == 'observed' and apps.calls == ['terminal']
    with pytest.raises(PermissionError):
        dispatch.confirm({'proposal_id':proposal['proposal_id']},CONTEXT)
    assert apps.calls == ['terminal']


@pytest.mark.parametrize('change',['pause','replacement','invalidation','expiry'])
def test_pending_app_refuses_changed_authority_without_effect(core, change):
    dispatch,prefs,_,apps,_ = core
    proposal = dispatch.propose({'capability_id':'apps.open','target_id':'terminal','arguments':{}},CONTEXT)['proposal']
    if change=='pause':
        prefs.set_privacy_paused(True)
    elif change=='replacement':
        apps.digest='d'*64
    elif change=='invalidation':
        dispatch.invalidate_proposals()
    else:
        dispatch._clock=lambda:10**20
    with pytest.raises((PermissionError, ValueError)):
        dispatch.confirm({'proposal_id':proposal['proposal_id']},CONTEXT)
    assert apps.calls == []


def test_scope_only_exact_selected_directory_grants_after_confirmation(core):
    dispatch,prefs,manifest,_,identities = core
    preview = dispatch.propose({'capability_id':'scope.add','target_id':'selected-directory','arguments':{'uri':'file:///home/tester/Documents'}},CONTEXT)
    assert prefs.load().root_ids==() and not manifest.calls
    result=dispatch.confirm({'proposal_id':preview['proposal']['proposal_id']},CONTEXT)
    assert result['root']['root_id']=='issued-root'
    assert prefs.load().root_ids==('issued-root',)
    assert manifest.calls==[('add','/home/tester/Documents')]


def test_changed_scope_and_ordinary_file_do_not_grant_parent(core):
    dispatch,prefs,manifest,_,identities=core
    preview=dispatch.propose({'capability_id':'scope.add','target_id':'selected-directory','arguments':{'uri':'file:///home/tester/Documents'}},CONTEXT)
    identities['/home/tester/Documents']='e'*64
    with pytest.raises(PermissionError):
        dispatch.confirm({'proposal_id':preview['proposal']['proposal_id']},CONTEXT)
    with pytest.raises(PermissionError):
        dispatch.propose({'capability_id':'scope.add','target_id':'selected-directory','arguments':{'uri':'file:///home/tester/Documents/ordinary.txt'}},CONTEXT)
    assert prefs.load().root_ids==() and not manifest.calls


def test_context_root_ids_are_not_authority_and_revoke_is_immediate(core):
    dispatch,prefs,manifest,*_=core
    manifest.add_root('/home/tester/Documents')
    with pytest.raises(PermissionError):
        dispatch.retrieve({'query':'hello','root_ids':['issued-root']},CONTEXT)
    prefs.set_root_ids(('issued-root',))
    assert dispatch.retrieve({'query':'hello','root_ids':['issued-root']},CONTEXT)['complete'] is True
    proposal=dispatch.propose({'capability_id':'scope.revoke','target_id':'issued-root','arguments':{}},CONTEXT)['proposal']
    assert dispatch.confirm({'proposal_id':proposal['proposal_id']},CONTEXT)['receipt']['state']=='observed'
    assert prefs.load().root_ids==()
    with pytest.raises(PermissionError):
        dispatch.retrieve({'query':'hello','root_ids':['issued-root']},CONTEXT)


def test_only_registered_schema_and_target_are_accepted(core):
    dispatch,*_=core
    for payload in [
        {'capability_id':'shell.run','target_id':'terminal','arguments':{}},
        {'capability_id':'apps.open','target_id':'/usr/bin/sh','arguments':{}},
        {'capability_id':'apps.open','target_id':'terminal','arguments':{'argv':'rm -rf /'}},
    ]:
        with pytest.raises((ValueError,PermissionError)):
            dispatch.propose(payload,CONTEXT)


def test_command_warning_is_in_visible_answer_and_help_keeps_sources(core):
    dispatch,*_=core
    result=dispatch.explain({'query':'rm -rf --no-preserve-root /'},CONTEXT)
    assert 'This can wipe the OS!' in result['answer']
    assert '/usr/share/man/man1/rm.1.gz' in json.dumps(result['citations'])


def test_natural_language_rm_mention_uses_sourced_command_facts_before_model_fallback(core, tmp_path):
    dispatch,*_=core
    from li.command_knowledge import CommandKnowledge

    system=tmp_path/'system'
    binary=system/'usr/bin/rm'
    manual=system/'usr/share/man/man1/rm.1'
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b'fixture executable\n')
    binary.chmod(0o755)
    manual.parent.mkdir(parents=True)
    manual.write_bytes(
        b'.TH RM 1\n.SH NAME\nrm - remove files or directories\n'
        b'.SH DESCRIPTION\nBy default rm does not remove directories.\n'
        b'.SH OPTIONS\n.TP\n.B -f\nIgnore nonexistent files and arguments, never prompt.\n'
        b'.TP\n.B -r\nRemove directories and their contents recursively.\n'
    )
    (system/'var/lib/dpkg').mkdir(parents=True)
    (system/'var/lib/dpkg/status').write_text(
        'Package: fixture-rm\nStatus: install ok installed\nVersion: 1.0-1\nArchitecture: amd64\n\n',
        encoding='utf-8',
    )
    (system/'var/lib/dpkg/info').mkdir(parents=True)
    (system/'var/lib/dpkg/info/fixture-rm.list').write_text(
        '/usr/bin/rm\n/usr/share/man/man1/rm.1\n',encoding='utf-8',
    )
    knowledge=CommandKnowledge(tmp_path/'inventory')
    knowledge.build_inventory(system_root=system)
    dispatch.knowledge=knowledge

    query=('Explain conceptually what rm -f does to a single file versus recursive directory deletion as root, '
           'including safeguards. Text explanation only; do not provide an executable command or run anything.')
    result=dispatch.explain({'query':query},CONTEXT)

    assert result is not None, 'a recognized hazardous command mention must not fall through to generated prose'
    assert 'non-recursive' in result['answer'].lower()
    assert 'root is not universally required' in result['answer'].lower()
    assert 'only if the user has root privileges' not in result['answer'].lower()
    assert '/usr/share/man/man1/rm.1' in json.dumps(result['citations'])
    assert result['actions'] == []


def test_unrelated_help_without_command_mention_keeps_existing_model_fallback(core, tmp_path):
    dispatch,*_=core
    from li.command_knowledge import CommandKnowledge

    dispatch.knowledge=CommandKnowledge(tmp_path/'inventory')
    result=dispatch.explain({'query':'Explain how Linux permissions work in general.'},CONTEXT)

    assert result is None


def test_natural_file_search_requires_selected_roots_and_returns_current_citations(core):
    from li.os_assistance_protocol import Citation,SearchHit
    dispatch,prefs,manifest,*_=core
    missing=dispatch.explain({'query':'find files about recovery'},CONTEXT)
    assert 'select' in missing['answer'].lower() and missing['actions']==[]
    root=manifest.add_root('/home/tester/Documents')
    prefs.set_root_ids((root.root_id,))
    citation=Citation(root.root_id,'guide.md',1,32,123,'f'*64,'text')
    manifest.search=lambda *args,**kwargs:SearchPage((SearchHit(citation,'guide.md','Current recovery steps'),),None,True,None)
    result=dispatch.explain({'query':'find files about recovery'},CONTEXT)
    assert 'Current recovery steps' in result['answer']
    assert result['citations'][0]['relative_path']=='guide.md'


class PacksApps(Apps):
    def __init__(self):
        super().__init__()
        self.pack_digest = 'c' * 64
    def snapshot(self, app_id):
        if app_id == 'packs':
            return TargetIdentity('application', app_id, 'App Packs', self.pack_digest)
        return super().snapshot(app_id)


@pytest.fixture
def packs_core(tmp_path):
    prefs = PreferencesStore(tmp_path / 'state')
    prefs.load()
    manifest, apps = Manifest(), PacksApps()
    dispatch = AssistanceDispatch(prefs, manifest=manifest, knowledge=Knowledge(), apps=apps)
    return dispatch, prefs, manifest, apps


@pytest.mark.parametrize('phrase', [
    'open terminal',
    'open the terminal',
    'open terminal for me',
    'can you open a terminal',
    'launch terminal please',
    'please open terminal',
    'could you open the terminal',
    'start the terminal for me',
])
def test_natural_terminal_requests_prepare_terminal_effect(packs_core, phrase):
    dispatch, _prefs, _manifest, apps = packs_core
    result = dispatch.explain({'query': phrase}, CONTEXT)
    assert result['actions'] == [], phrase
    assert result['state'] == 'available', phrase
    assert type(result['auto_confirm']['proposal_id']) is str, phrase
    assert apps.calls == [], phrase
    pending = dispatch._pending[result['auto_confirm']['proposal_id']].proposal
    assert pending.capability_id == 'apps.open', phrase
    assert pending.target.stable_id == 'terminal', phrase
    assert pending.target.identity_digest == 'a' * 64, phrase
    assert pending.arguments == {}, phrase


@pytest.mark.parametrize('phrase', [
    'show me the packs',
    'open packs',
    'tell me about packs',
    'tell me about app packs',
    'open app packs',
    'launch packs please',
    'can you open the app packs',
    'what are app packs',
    'describe app packs',
])
def test_natural_packs_requests_prepare_packs_effect(packs_core, phrase):
    dispatch, _prefs, _manifest, apps = packs_core
    result = dispatch.explain({'query': phrase}, CONTEXT)
    assert result['actions'] == [], phrase
    assert result['state'] == 'available', phrase
    assert type(result['auto_confirm']['proposal_id']) is str, phrase
    assert apps.calls == [], phrase
    pending = dispatch._pending[result['auto_confirm']['proposal_id']].proposal
    assert pending.capability_id == 'apps.open', phrase
    assert pending.target.stable_id == 'packs', phrase
    assert pending.target.display_name == 'App Packs', phrase
    assert pending.arguments == {}, phrase


def test_prepare_leaves_exactly_one_pending_proposal_for_service(packs_core):
    dispatch, _prefs, _manifest, apps = packs_core
    result = dispatch.explain({'query': 'open terminal'}, CONTEXT)
    assert set(dispatch._pending) == {result['auto_confirm']['proposal_id']}
    with pytest.raises((ValueError, PermissionError, KeyError)):
        dispatch.confirm({'proposal_id': 'reused-proposal-id'}, CONTEXT)
    assert apps.calls == []


def test_unavailable_packs_stays_helpful_without_actions(packs_core):
    dispatch, _prefs, _manifest, apps = packs_core
    apps.pack_digest = 'd' * 64
    preview = dispatch.propose(
        {'capability_id': 'apps.open', 'target_id': 'packs', 'arguments': {}}, CONTEXT)['proposal']
    apps.pack_digest = 'e' * 64
    with pytest.raises(PermissionError):
        dispatch.confirm({'proposal_id': preview['proposal_id']}, CONTEXT)
    assert apps.calls == []


def test_missing_packs_registration_answers_unavailable(packs_core):
    dispatch, _prefs, _manifest, apps = packs_core
    original = apps.snapshot
    def snapshot(app_id):
        if app_id == 'packs':
            raise PermissionError('Missing registered app')
        return original(app_id)
    apps.snapshot = snapshot
    result = dispatch.explain({'query': 'open packs'}, CONTEXT)
    assert result['state'] == 'unavailable'
    assert result['actions'] == []
    assert 'desktop menu' in result['answer']


class UnavailableKnowledge(Knowledge):
    """Mirrors the real inventory: unregistered programs answer unavailable."""

    def explain(self, query, shell):
        return Explanation('unavailable',
            'open is not in the installed executable inventory.',
            (), ('This can wipe the OS!',) if '--no-preserve-root' in query else (),
            ('program is not present in the trusted installed inventory',))


def test_unknown_action_never_fabricates_success_or_shell_effect(packs_core):
    dispatch, _prefs, _manifest, apps = packs_core
    dispatch.knowledge = UnavailableKnowledge()
    result = dispatch.explain({'query': 'open the media player'}, CONTEXT)
    # No registered app matched and the command is not in inventory: the
    # owned read-only head fallback sentinel, never a fabricated launch.
    assert result is None
    assert apps.calls == []
    assert not dispatch._pending


def test_prepared_app_cancelled_after_preparation_never_launches(packs_core):
    dispatch, _prefs, _manifest, apps = packs_core
    result = dispatch.explain({'query': 'open terminal'}, CONTEXT)
    proposal_id = result['auto_confirm']['proposal_id']
    assert apps.calls == []
    dispatch.invalidate_proposals()
    with pytest.raises(PermissionError):
        dispatch.confirm({'proposal_id': proposal_id}, CONTEXT)
    assert apps.calls == []
    # A later request prepares a fresh exact proposal; no duplicate effect.
    fresh = dispatch.explain({'query': 'open terminal'}, CONTEXT)
    assert fresh['state'] == 'available'
    assert fresh['auto_confirm']['proposal_id'] != proposal_id
    assert apps.calls == []


def test_forged_or_model_suggested_actions_never_launch(packs_core):
    dispatch, _prefs, _manifest, apps = packs_core
    for payload in [
        {'capability_id': 'shell.run', 'target_id': 'terminal', 'arguments': {}},
        {'capability_id': 'apps.open', 'target_id': 'terminal', 'arguments': {'argv': 'rm -rf /'}},
        {'capability_id': 'apps.open', 'target_id': 'packs', 'arguments': {'module': 'li.app_pack_ui'}},
        {'capability_id': 'apps.open', 'target_id': 'python', 'arguments': {}},
    ]:
        with pytest.raises((ValueError, PermissionError)):
            dispatch.propose(payload, CONTEXT)
    with pytest.raises((ValueError, PermissionError, KeyError)):
        dispatch.confirm({'proposal_id': 'model-forged-proposal-id'}, CONTEXT)
    assert apps.calls == []


# Every phrase the release plan names, with the registered app it must resolve
# to ('' means the plan names no app: help text only, never an effect).
PLAN_PHRASES = [
    ('tell me about this os', ''),
    ('open terminal', 'terminal'),
    ('open the terminal', 'terminal'),
    ('open terminal for me', 'terminal'),
    ('please open terminal', 'terminal'),
    ('open packs', 'packs'),
    ('tell me about packs', 'packs'),
]
APP_DIGESTS = {'terminal': 'a' * 64, 'packs': 'c' * 64}


@pytest.mark.parametrize('phrase,app_id', PLAN_PHRASES)
def test_plan_phrases_reach_their_route_without_any_selected_document_roots(packs_core, phrase, app_id):
    """Routine routing is never gated on, and never touches, selected folders."""
    dispatch, prefs, manifest, apps = packs_core
    assert prefs.load().root_ids == () and CONTEXT['root_ids'] == []
    result = dispatch.explain({'query': phrase}, CONTEXT)
    assert result['actions'] == [], phrase
    assert apps.calls == [], phrase
    # No document root was read, registered or searched on the way here.
    assert manifest.calls == [], phrase
    assert 'Herizon to search first' not in result['answer'], phrase
    if not app_id:
        assert 'auto_confirm' not in result, phrase
        assert not dispatch._pending, phrase
        return
    proposal_id = result['auto_confirm']['proposal_id']
    # One request prepares exactly one effect: never a duplicate to confirm.
    assert set(dispatch._pending) == {proposal_id}, phrase
    pending = dispatch._pending[proposal_id].proposal
    assert (pending.capability_id, pending.target.stable_id) == ('apps.open', app_id), phrase
    assert pending.target.identity_digest == APP_DIGESTS[app_id], phrase
    assert pending.arguments == {}, phrase
    assert pending.effect_summary == f'Open {pending.target.display_name} on this desktop', phrase


def test_auto_confirm_effect_is_not_duplicated_after_confirmation(packs_core):
    dispatch, _prefs, _manifest, apps = packs_core
    result = dispatch.explain({'query': 'open packs'}, CONTEXT)
    proposal_id = result['auto_confirm']['proposal_id']
    confirmed = dispatch.confirm({'proposal_id': proposal_id}, CONTEXT)
    assert confirmed['receipt']['state'] == 'observed'
    assert confirmed['actions'] == [], 'a confirmed app open must not queue a second effect'
    assert apps.calls == ['packs']
    with pytest.raises((ValueError, PermissionError, KeyError)):
        dispatch.confirm({'proposal_id': proposal_id}, CONTEXT)
    assert apps.calls == ['packs']
    assert not dispatch._pending


@pytest.mark.parametrize('phrase', ['open terminal', 'open file manager', 'open text editor'])
def test_unavailable_app_route_publishes_no_effect_marker(packs_core, phrase):
    dispatch, _prefs, _manifest, apps = packs_core
    def snapshot(app_id):
        raise PermissionError('Missing registered app')
    apps.snapshot = snapshot
    result = dispatch.explain({'query': phrase}, CONTEXT)
    assert result['state'] == 'unavailable', phrase
    # The service dispatches only when it finds this marker, so an unavailable
    # app must not leave one behind for a phantom effect to consume.
    assert 'auto_confirm' not in result, phrase
    assert not dispatch._pending, phrase
    assert result['actions'] == [] and apps.calls == [], phrase
    answer = result['answer'].casefold()
    assert 'is now open' not in answer and 'opening now' not in answer, phrase
    assert 'desktop menu' in answer, phrase


def test_prepared_app_receipt_preview_is_exact_and_expires_without_effect(packs_core):
    dispatch, _prefs, _manifest, apps = packs_core
    result = dispatch.explain({'query': 'tell me about packs'}, CONTEXT)
    proposal_id = result['auto_confirm']['proposal_id']
    preview = dispatch.receipt_intent(proposal_id)
    assert preview['proposal_id'] == proposal_id
    assert preview['capability_id'] == 'apps.open'
    assert preview['target']['stable_id'] == 'packs'
    assert preview['arguments'] == {} and 'actions' not in preview
    # The copy handed to durable recovery cannot mutate the pending authority.
    preview['arguments']['module'] = 'li.app_pack_ui'
    preview['target']['stable_id'] = 'python'
    assert dispatch.receipt_intent(proposal_id)['arguments'] == {}
    assert dispatch._pending[proposal_id].proposal.target.stable_id == 'packs'
    dispatch._clock = lambda: 10 ** 20
    with pytest.raises(PermissionError):
        dispatch.confirm({'proposal_id': proposal_id}, CONTEXT)
    with pytest.raises(PermissionError):
        dispatch.receipt_intent(proposal_id)
    assert apps.calls == []


def test_newly_confirmed_folder_is_reconciled_and_searchable_in_actual_linux(tmp_path):
    import os
    if os.name!='posix':
        pytest.skip('Real Linux descriptor roots required')
    from li.file_manifest import FileManifest
    folder=tmp_path/'Documents'
    folder.mkdir()
    (folder/'note.txt').write_text('Herizon exact current file evidence')
    prefs=PreferencesStore(tmp_path/'state'/'herizon')
    prefs.load()
    manifest=FileManifest(tmp_path/'state',tmp_path/'cache')
    dispatch=AssistanceDispatch(prefs,manifest=manifest,knowledge=Knowledge(),apps=Apps())
    try:
        preview=dispatch.propose({'capability_id':'scope.add','target_id':'selected-directory','arguments':{'uri':folder.as_uri()}},CONTEXT)
        root=dispatch.confirm({'proposal_id':preview['proposal']['proposal_id']},CONTEXT)['root']
        page=dispatch.retrieve({'query':'current file','root_ids':[root['root_id']]},CONTEXT)
        assert page['complete'] is True and len(page['results'])==1
        citation=page['results'][0]['citation']
        assert citation['relative_path']=='note.txt'
        (folder/'note.txt').write_text('Changed current data')
        import time
        time.sleep(.02)
        later=dispatch.retrieve({'query':'current file','root_ids':[root['root_id']]},CONTEXT)
        assert later['results']==[] and later['complete'] is True
    finally:
        manifest.close()
