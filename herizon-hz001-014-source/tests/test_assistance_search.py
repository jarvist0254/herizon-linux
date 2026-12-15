from dataclasses import asdict
import json

import pytest

from li.os_assistance_protocol import Proposal, RootRecord, TargetIdentity


PROPOSAL = Proposal('proposal-1', 'scope.add', TargetIdentity('directory','selected-directory','My Documents','a'*64), {'uri':'file:///home/tester/My%20Documents'}, 'a'*64, 'Index only the folder you selected', 'Current user', '2099-01-01T00:00:00Z')
ROOT = RootRecord('a'*32, 'b'*64, '/home/tester/My Documents', 0)


class Client:
    def __init__(self):
        self.calls=[]
        self.cancelled=[]
    def request(self, operation, payload, context, **kwargs):
        self.calls.append((operation,payload,context))
        result={'propose':{'proposal':asdict(PROPOSAL)}, 'confirm':{'root':asdict(ROOT)},
                'retrieve':{'results':[],'next_cursor':None,'complete':True,'stale_reason':None}}[operation]
        return {'request_id':'request-1','state':'complete','payload':{'result':result}}
    def cancel(self, request_id):
        self.cancelled.append(request_id)


class Chooser:
    def __init__(self, answer): self.answer=answer; self.proposals=[]
    def confirm(self, proposal): self.proposals.append(proposal); return self.answer


def test_folder_uri_is_exact_and_cannot_grant_scope_without_confirmation():
    from li.assistance_search import AssistanceSearch
    client=Client(); chooser=Chooser(False)
    search=AssistanceSearch(client, chooser=chooser)
    with pytest.raises(PermissionError): search.add_selected_uri('file:///home/tester/My%20Documents')
    assert len(client.calls)==1
    assert client.calls[0][1]=={'capability_id':'scope.add','target_id':'selected-directory','arguments':{'uri':'file:///home/tester/My%20Documents'}}
    assert chooser.proposals==[PROPOSAL] and client.cancelled==['request-1']


def test_approved_folder_returns_only_core_issued_root():
    from li.assistance_search import AssistanceSearch
    client=Client()
    assert AssistanceSearch(client, chooser=Chooser(True)).add_selected_uri('file:///home/tester/My%20Documents')==ROOT
    assert client.calls[1][0:2]==('confirm',{'proposal_id':'proposal-1'})


@pytest.mark.parametrize('uri',['https://example.com/docs','file://remote-host/home/tester','file:///home/%00secret','file:///home/tester/../other','file:relative','file:///home/tester?root=all'])
def test_unsafe_or_nonlocal_uri_never_reaches_core(uri):
    from li.assistance_search import AssistanceSearch
    client=Client()
    with pytest.raises(ValueError): AssistanceSearch(client, chooser=Chooser(True)).add_selected_uri(uri)
    assert not client.calls


def test_search_uses_same_exact_root_ids_and_reports_partial_state():
    from li.assistance_search import AssistanceSearch
    client=Client()
    page=AssistanceSearch(client).search('recovery', ['a'*32])
    assert page.complete is True and page.results==()
    assert client.calls==[('retrieve',{'query':'recovery','root_ids':['a'*32]}, {'client':'search','root_ids':['a'*32],'shell':'none'})]


def test_unrelated_or_altered_scope_preview_cannot_be_confirmed():
    from li.assistance_search import AssistanceSearch
    class Altered(Client):
        def request(self,*args,**kwargs):
            value=super().request(*args,**kwargs)
            value['payload']['result']['proposal']['arguments']['uri']='file:///home/other'
            return value
    client=Altered()
    with pytest.raises(PermissionError): AssistanceSearch(client,chooser=Chooser(True)).add_selected_uri(PROPOSAL.arguments['uri'])
    assert len(client.calls)==1


def test_mutating_prepared_arguments_requires_new_review_before_confirm():
    from li.assistance_search import AssistanceSearch
    client=Client()
    search=AssistanceSearch(client,chooser=Chooser(True))
    proposal=search.prepare_add_uri(PROPOSAL.arguments['uri'])
    proposal.arguments['uri']='file:///home/other'
    with pytest.raises(PermissionError,match='exact current proposal'):
        search._confirm(proposal)
    assert len(client.calls)==1


CITATION={'root_id':'a'*32,'relative_path':'docs/note.txt','generation':2,'size':17,
          'mtime_ns':1600000000000000000,'digest':'0'*64,'source_kind':'text'}
HIT={'citation':dict(CITATION),'display_name':'note.txt','excerpt':'recovery'}


def _citation(**changes):
    from li.assistance_search import _citation
    return _citation({**CITATION,**changes})


@pytest.mark.parametrize('missing',['root_id','relative_path','generation','size','mtime_ns','digest','source_kind'])
def test_a_citation_missing_any_provenance_field_is_refused(missing):
    from li.assistance_search import _citation
    value=dict(CITATION)
    value.pop(missing)
    with pytest.raises(ValueError,match='citation fields are invalid'):
        _citation(value)


@pytest.mark.parametrize('value', [
    ({'relative_path':'/etc/passwd'},'path is invalid'),
    ({'relative_path':'docs/../../etc/passwd'},'path is invalid'),
    ({'relative_path':'../../outside'},'path is invalid'),
    ({'relative_path':'docs//note.txt'},'path is invalid'),
    ({'relative_path':'./note.txt'},'path is invalid'),
    ({'relative_path':'docs\\note.txt'},'path is invalid'),
    ({'digest':'z'*64},'provenance is invalid'),
    ({'digest':'A'*64},'provenance is invalid'),
    ({'digest':'0'*63},'provenance is invalid'),
    ({'digest':'0'*65},'digest is invalid'),
    ({'digest':''},'digest is invalid'),
    ({'source_kind':'binary'},'provenance is invalid'),
    ({'source_kind':'TEXT'},'provenance is invalid'),
    ({'source_kind':'metadata','generation':-1},'generation is invalid'),
    ({'generation':'2'},'generation is invalid'),
    ({'generation':2.0},'generation is invalid'),
    ({'size':-1},'size is invalid'),
    ({'size':None},'size is invalid'),
    ({'mtime_ns':-1},'mtime is invalid'),
    ({'mtime_ns':'16'},'mtime is invalid'),
    ({'root_id':''},'root ID is invalid'),
    ({'root_id':'r'*129},'root ID is invalid'),
    ({'relative_path':'x'*4097},'relative path is invalid'),
])
def test_a_citation_cannot_claim_a_path_or_provenance_the_gate_cannot_verify(value):
    changes,reason=value
    with pytest.raises(ValueError,match=reason):
        _citation(**changes)


def test_a_valid_citation_keeps_every_field_the_display_gate_rechecks():
    citation=_citation()
    assert asdict(citation)==CITATION
    metadata=_citation(source_kind='metadata')
    assert metadata.source_kind=='metadata'


PAGE_BASE = {'results':[dict(HIT)],'next_cursor':None,'complete':False,'stale_reason':None}


@pytest.mark.parametrize('changes,reason', [
    ({'results':[dict(HIT)]*101},'result bounds are invalid'),
    ({'results':[],'next_cursor':'c','complete':True},'completion is inconsistent'),
    ({'results':[],'complete':True,'stale_reason':'watch_event'},'completion is inconsistent'),
    ({'evil':1},'page fields are invalid'),
    ({'results':[{'citation':dict(CITATION)}]},'hit fields are invalid'),
    ({'results':{'a':1}},'result bounds are invalid'),
    ({'complete':'no'},'result bounds are invalid'),
    ({'next_cursor':'z'*513},'cursor is invalid'),
    ({'stale_reason':'s'*4097},'search status is invalid'),
    ({'results':[{'citation':dict(CITATION),'display_name':'a\nb','excerpt':'x'}]},'display name is invalid'),
    ({'results':[{'citation':dict(CITATION),'display_name':'n','excerpt':'a\x01b'}]},'excerpt is invalid'),
    ({'results':[{'citation':{**CITATION,'digest':'zz'},'display_name':'n','excerpt':'x'}]},'provenance is invalid'),
])
def test_a_search_page_cannot_report_an_impossible_state(changes,reason):
    from li.assistance_search import _page
    with pytest.raises(ValueError,match=reason):
        _page({**PAGE_BASE,**changes})


@pytest.mark.parametrize('missing',['results','next_cursor','complete','stale_reason'])
def test_a_search_page_must_state_every_field(missing):
    from li.assistance_search import _page
    value=dict(PAGE_BASE)
    value.pop(missing)
    with pytest.raises(ValueError,match='page fields are invalid'):
        _page(value)


def test_a_full_page_of_hundred_partial_hits_is_still_reported_as_partial():
    from li.assistance_search import _page
    page=_page({**PAGE_BASE,'results':[dict(HIT)]*100,'next_cursor':'c','stale_reason':'time_limit'})
    assert len(page.results)==100
    assert page.complete is False
    assert page.next_cursor=='c' and page.stale_reason=='time_limit'


class OpenClient:
    def __init__(self,*,target=None,mutate=None):
        self.calls=[]; self.target=target; self.mutate=mutate
    def request(self,operation,payload,context,**kwargs):
        self.calls.append((operation,payload,context))
        assert operation=='propose'
        args=dict(payload['arguments'])
        if self.mutate: self.mutate(args)
        proposal={'proposal_id':'proposal-open','capability_id':payload['capability_id'],
                  'target':{'kind':'file','stable_id':self.target or payload['target_id'],
                            'display_name':'note.txt','identity_digest':'a'*64},
                  'arguments':args,'precondition_digest':'b'*64,
                  'effect_summary':'Open a read-only snapshot of these verified current text bytes',
                  'privilege':'Current user','expires_at_utc':'2099-01-01T00:00:00Z'}
        return {'request_id':'request-1','state':'complete','payload':{'result':{'proposal':proposal}}}
    def wait(self,request_id): raise AssertionError('no wait expected')
    def cancel(self,request_id): self.calls.append(('cancel',request_id,None))


def _search_hit(**changes):
    from li.assistance_search import _citation
    from li.os_assistance_protocol import SearchHit
    citation=_citation({**CITATION,**changes})
    return SearchHit(citation,'note.txt','recovery')


def test_open_preview_is_bound_to_the_exact_citation_and_its_own_root():
    from li.assistance_search import AssistanceSearch
    client=OpenClient()
    proposal=AssistanceSearch(client,chooser=Chooser(True)).prepare_open(_search_hit())
    assert proposal.capability_id=='files.open'
    assert proposal.target.stable_id==CITATION['root_id']
    assert json.loads(proposal.arguments['citation'])==CITATION
    assert proposal.arguments['app_id']=='editor'
    assert client.calls==[('propose',{'capability_id':'files.open','target_id':CITATION['root_id'],
                                      'arguments':{'citation':json.dumps(CITATION,sort_keys=True),'app_id':'editor'}},
                                     {'client':'search','root_ids':[CITATION['root_id']],'shell':'none'})]


def test_open_preview_cannot_move_the_read_to_another_selected_root():
    from li.assistance_search import AssistanceSearch
    client=OpenClient(target='b'*32)
    with pytest.raises(PermissionError,match='does not match your current result'):
        AssistanceSearch(client,chooser=Chooser(True)).prepare_open(_search_hit())
    assert len(client.calls)==1


@pytest.mark.parametrize('mutate', [
    lambda a: a.update({'citation':json.dumps({**CITATION,'relative_path':'../../etc/passwd'})}),
    lambda a: a.update({'citation':json.dumps({**CITATION,'digest':'z'*64})}),
    lambda a: a.update({'citation':json.dumps({**CITATION,'generation':99})}),
    lambda a: a.update({'citation':json.dumps({**CITATION,'source_kind':'metadata'})}),
    lambda a: a.update({'app_id':'files'}),
    lambda a: a.update({'extra':'x'}),
    lambda a: a.pop('citation'),
])
def test_any_deviation_from_the_requested_citation_is_refused_before_review(mutate):
    from li.assistance_search import AssistanceSearch
    client=OpenClient(mutate=mutate)
    with pytest.raises(PermissionError,match='File preview does not match'):
        AssistanceSearch(client,chooser=Chooser(True)).prepare_open(_search_hit())
    assert len(client.calls)==1


@pytest.mark.parametrize('app_id', ['files','nautilus','editor ', '', None, 'EDITOR'])
def test_only_the_registered_editor_may_be_offered_for_a_current_result(app_id):
    from li.assistance_search import AssistanceSearch
    client=OpenClient()
    with pytest.raises(ValueError,match='registered editor'):
        AssistanceSearch(client,chooser=Chooser(True)).prepare_open(_search_hit(),app_id)
    assert client.calls==[]


@pytest.mark.parametrize('hit', ['not-a-hit', 7, None])
def test_an_index_hit_that_is_not_a_typed_result_never_reaches_propose(hit):
    from li.assistance_search import AssistanceSearch
    client=OpenClient()
    with pytest.raises(ValueError,match='current text result'):
        AssistanceSearch(client,chooser=Chooser(True)).prepare_open(hit)
    assert client.calls==[]
