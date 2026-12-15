from li.os_runtime import OfflineRuntime
from li.os_retrieval import query_variants, fused_search
from li.rag.index import Chunk


def test_expansion_is_bounded_and_keeps_original_first():
    query = 'wifi RAM startup apps stuck'
    variants = query_variants(query)
    assert variants[0] == query
    assert 1 < len(variants) <= 5
    assert len(variants) == len(set(variants))
    assert query_variants('arbitrary-no-synonym') == ['arbitrary-no-synonym']


def test_synonyms_reach_current_documents_without_rewriting_intents(tmp_path):
    root = tmp_path / 'docs'
    root.mkdir()
    (root / 'connections.txt').write_text('Wireless connection recovery: select the network in the panel.\n')
    runtime = OfflineRuntime([root], tmp_path / 'state')
    result = runtime.retrieve('wifi')
    assert result['query'] == 'wifi'
    assert result['citations'][0]['path'].endswith('connections.txt')
    assert result['retrieval']['variants'][0] == 'wifi'
    assert not runtime.prepare('read wifi').executable
    (root / 'connections.txt').write_text('Coffee recipes.\n')
    assert not runtime.retrieve('wifi')['citations']


def test_fusion_preserves_distinct_sources_and_deduplicates_variants():
    chunks = [Chunk('/a.txt', 1, 1, 'Memory RAM capacity.'),
              Chunk('/b.txt', 1, 1, 'Memory RAM capacity.')]
    ranked = fused_search(chunks, ['RAM', 'memory', 'RAM'])
    assert len(ranked) == 2
    assert {chunk.path for _, chunk in ranked} == {'/a.txt', '/b.txt'}


def test_fusion_never_fabricates_a_match():
    assert fused_search([Chunk('/a.txt', 1, 1, 'Coffee recipes.')], ['wifi', 'wireless']) == []
