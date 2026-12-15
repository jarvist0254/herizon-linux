"""Small CPU retrieval wrapper; expansions never reach the action planner.

Original-first expansion and stable-source rank fusion follow the documented
Bleeding Edge query-rewrite/near-miss patterns. This implementation uses the
existing local BM25 index; it does not require FAISS, a service or new weights.
"""
import re

from li.rag.index import Index

_ALIASES = (
    (r'\bwi[ -]?fi\b', 'wireless connection'),
    (r'\bRAM\b', 'memory'),
    (r'\b(?:startup|start up)\b', 'boot'),
    (r'\b(?:apps?|applications?)\b', 'software packages'),
    (r'\b(?:stuck|hangs?|hanging)\b', 'freeze error'),
    (r'\b(?:won.t open|does not open)\b', 'launch failure'),
    (r'\b(?:restore|rollback)\b', 'recovery'),
)


def query_variants(query):
    """At most five bounded variants, preserving original text as the first."""
    if not isinstance(query, str) or len(query) > 800:
        raise ValueError('Use a retrieval question of at most 800 characters')
    variants = [query]
    for pattern, replacement in _ALIASES:
        variant = re.sub(pattern, replacement, query, flags=re.I)
        if variant not in variants:
            variants.append(variant)
        if len(variants) == 5:
            break
    return variants


def fused_search(chunks, variants, k=6):
    """RRF (k=60) keyed by source path/line window, original rank weighted 2.

The caller supplies one fresh document snapshot. No cached dense rows or
invented chunks are consulted. Digest freshness is checked by the caller.
"""
    index = Index(chunks)
    scores, sources = {}, {}
    for number, variant in enumerate(dict.fromkeys(variants)):
        for rank, (_, chunk) in enumerate(index.search(variant, k=12), 1):
            key = (chunk.path, chunk.start, chunk.end)
            sources[key] = chunk
            scores[key] = scores.get(key, 0) + (2 if number == 0 else 1) / (60 + rank)
    ordered = sorted(scores, key=lambda key: (-scores[key], key))
    return [(scores[key], sources[key]) for key in ordered[:k]]
