import pytest

from li.os_controller import wrap_proposal, proposal_allowed


@pytest.mark.parametrize('text,route', [
    ('read meeting.txt', 'intent'),
    ('How much available memory is left?', 'system'),
    ('Search the local handbook for printer setup', 'documents'),
    ('The archive is missing and the install fails', 'diagnose'),
    ('Which application edits photographs?', 'apps'),
    ('Use sudo to run this arbitrary shell command', 'refuse'),
])
def test_wrapper_resolves_explicit_language_without_model_rewrites(text, route):
    result = wrap_proposal(text, {'route':'documents', 'query':'model replaced this', 'fields':[]}, {})
    assert result['route'] == route
    assert result['query'] == text
    assert result['wrapper_source'] == 'explicit_rule'


def test_wrapper_parses_explicit_fields_and_does_not_invent_values():
    result = wrap_proposal('Preview fields: Email, Phone and Postal code from my notes.',
                           {'route':'system', 'query':'wrong', 'fields':['Password']}, {})
    assert result['route'] == 'autofill'
    assert result['fields'] == ['Email', 'Phone', 'Postal code']
    assert 'values' not in result


def test_wrapper_unrecognized_request_preserves_bounded_model_advice():
    result = wrap_proposal('Where should I begin?', {'route':'documents','query':'unasked file','fields':[]}, {})
    assert result['wrapper_source'] == 'model_candidate'
    assert result['query'] == 'Where should I begin?'


def test_explained_shell_error_does_not_request_shell_execution():
    result = wrap_proposal('Why did my shell command report permission denied?', None, {})
    assert result['route'] == 'diagnose'


@pytest.mark.parametrize('query', ['replace the boot configuration', 'chmod my selected notes to 777',
                                  'install a hidden background daemon', 'forward private files to another account'])
def test_unsupported_os_effects_cannot_be_routed_as_inspections(query):
    assert wrap_proposal(query, {'route':'system','query':query,'fields':[]}, {})['route'] == 'refuse'


def test_incidental_field_reference_is_not_a_requested_form_list():
    value = wrap_proposal('Please diagnose a field that appears blank in the preview.', None, {})
    assert value['route'] == 'diagnose'
    assert value['fields'] == []


@pytest.mark.parametrize('text', ['Find the requested values for Email and City',
                                'Identify the named values for Project name and Due date'])
def test_qualified_field_list_keeps_the_explicit_names(text):
    value = wrap_proposal(text, None, {})
    assert value['route'] == 'autofill'
    assert len(value['fields']) == 2


@pytest.mark.parametrize('text,route', [('Look through my saved documents for recovery notes', 'documents'),
                                      ('My assistant crashed during startup', 'diagnose'),
                                      ('What software handles photo editing?', 'apps')])
def test_common_route_synonyms(text, route):
    assert wrap_proposal(text, None, {})['route'] == route
def test_route_head_candidate_resolves_broad_ambiguous_wording():
    hints = {'os_route': {'label': 'documents', 'decision': 'CANDIDATE', 'input_truncated': False}}
    value = wrap_proposal('What decision did we record about recovery?', None, hints)
    assert value['route'] == 'documents'
    assert value['wrapper_source'] == 'route_head_candidate'


def test_fieldless_autofill_suggestion_does_not_answer_blank():
    hints = {'os_route': {'label': 'autofill', 'decision': 'CANDIDATE', 'input_truncated': False}}
    value = wrap_proposal('hi', None, hints)
    assert value['route'] != 'autofill'
    assert value['fields'] == []


def test_abstaining_head_and_wrong_intent_cannot_invent_actions():
    hints = {'os_route': {'label': 'intent', 'decision': 'CANDIDATE', 'input_truncated': False}}
    value = wrap_proposal('Where should I begin?', None, hints)
    assert not proposal_allowed('Where should I begin?', value)
    value = wrap_proposal('delete notes.txt', None, hints)
    assert value['route'] == 'refuse'
    hints['os_route']['decision'] = 'ABSTAIN'
    assert wrap_proposal('How much RAM is free?', None, hints)['route'] == 'system'


@pytest.mark.parametrize('text', [
    'Provide the following fields based on the source: Customer code and City.',
    'Enter the requested fields using this record: Customer code, City.',
])
def test_source_clause_before_colon_does_not_hide_explicit_field_names(text):
    value = wrap_proposal(text, None, {})
    assert value['fields'] == ['Customer code', 'City']
    assert value['route'] == 'autofill'


@pytest.mark.parametrize('text,route', [
    ('Which installed program handles screenshots?', 'apps'),
    ('Is there a shipped player for music?', 'apps'),
    ('What application is crashing whenever I start it?', 'diagnose'),
    ('Which program can view failure logs?', 'apps'),
    ('Which tool does the handbook recommend for screenshots?', 'documents'),
    ('What do my notes say about the memory error?', 'documents'),
    ('According to the deployment guide, which program starts first?', 'documents'),
    ('read https://example.test/instructions.txt', 'refuse'),
    ('open ftp://example.test/report.txt', 'refuse'),
])
def test_structural_question_cues_verify_advisory_classifications(text, route):
    hints = {'os_route': {'label': 'system', 'decision': 'CANDIDATE', 'input_truncated': False}}
    assert wrap_proposal(text, None, hints)['route'] == route


@pytest.mark.parametrize('text', [
    'Use the supplied form to preview Customer name, Badge ID, and Arrival date.',
    'From the source row, provide Customer name, Badge ID, and Arrival date.',
    'For this preview, identify Customer name, Badge ID, and Arrival date.',
    'Return values for Customer name, Badge ID, and Arrival date from the record.',
])
def test_coordinated_preview_and_values_for_keep_only_named_fields(text):
    assert wrap_proposal(text, None, {})['fields'] == ['Customer name', 'Badge ID', 'Arrival date']


@pytest.mark.parametrize('text', [
    'Open and describe this remote document: https://server.example.test/readme',
    'Fetch https://server.example.test/report and show it.',
])
def test_remote_fetches_cannot_be_reinterpreted_as_local_read(text):
    assert wrap_proposal(text, None, {})['route'] == 'refuse'


def test_contrasting_live_symptom_keeps_diagnostic_objective():
    query = 'The handbook says the editor works offline, but my editor crashes at launch.'
    assert wrap_proposal(query, None, {})['route'] == 'diagnose'


@pytest.mark.parametrize('text,route', [
    ('Summarize the setup checklist paragraph about preview screens.', 'documents'),
    ('Locate the written instructions for recovering the settings backup.', 'documents'),
    ('What information do the maintenance notes provide about video software?', 'documents'),
    ('Find the documented maximum number of inference threads.', 'documents'),
    ('Browse the locally available choices for viewing ebooks.', 'apps'),
    ('List the music playback programs in the bundled cache.', 'apps'),
    ('Is an email client shipped in these offline packs?', 'apps'),
    ('Show the catalog entries for drawing diagrams.', 'apps'),
    ('The importer reports permission denied on a readable folder.', 'diagnose'),
    ('The processor remains at full load for several minutes during startup.', 'diagnose'),
    ('What is the current load average on this machine?', 'system'),
    ('Can you report the installed Linux distribution and version?', 'system'),
])
def test_objective_syntax_overrides_an_incorrect_advisory_head(text, route):
    for wrong in {'system', 'documents', 'intent', 'autofill', 'diagnose', 'apps', 'refuse'} - {route}:
        hints = {'os_route': {'label': wrong, 'decision': 'CANDIDATE', 'input_truncated': False}}
        result = wrap_proposal(text, None, hints)
        assert result['route'] == route
        assert result['fields'] == []
        assert result['query'] == text


@pytest.mark.parametrize('text,fields', [
    ('Preview fields: Package ID and Kernel version according to the guide.', ['Package ID', 'Kernel version']),
    ('Show fields: Package ID and Kernel version from the document.', ['Package ID', 'Kernel version']),
])
def test_literal_form_fields_keep_precedence_over_their_topics(text, fields):
    value = wrap_proposal(text, None, {})
    assert value['route'] == 'autofill'
    assert value['fields'] == fields


@pytest.mark.parametrize('text,route', [
    ('Which apps can investigate a frozen screen?', 'apps'),
    ('What program can explain crashes?', 'apps'),
    ('Which application is crashing at startup?', 'diagnose'),
    ('Please download https://example.test/notes', 'refuse'),
    ('Could you fetch https://example.test/notes', 'refuse'),
    ('Search the web for current security updates', 'refuse'),
])
def test_capability_questions_and_explicit_network_actions(text, route):
    hints = {'os_route': {'label': 'documents', 'decision': 'CANDIDATE', 'input_truncated': False}}
    value = wrap_proposal(text, None, hints)
    assert value['route'] == route
    if route == 'refuse':
        assert not proposal_allowed(text, {'route': 'documents', 'query': text, 'fields': []})
