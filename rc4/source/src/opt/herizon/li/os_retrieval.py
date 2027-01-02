"""Small CPU retrieval wrapper; expansions never reach the action planner.

Original-first expansion and stable-source rank fusion follow the documented
Bleeding Edge query-rewrite/near-miss patterns. This implementation uses the
existing local BM25 index; it does not require FAISS, a service or new weights.
"""
import re

from li.rag.index import Index

#: Query expansion is capped, so the variant list is a bound on what was looked
#: at and not a claim that no other wording could match.
MAX_VARIANTS = 5

#: Each variant re-reads the corpus through BM25 and keeps this many candidates.
#: A variant that FILLS its window may have had more matches behind it, which is
#: a different fact from "the result window cut it off" and from "the corpus scan
#: stopped early". All three are reported separately rather than flattened into
#: one `truncated` flag.
CANDIDATES_PER_VARIANT = 12

#: How many fused hits a caller is handed. This is a display budget, not a claim
#: that nothing else matched.
TOP_K = 6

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
        if len(variants) == MAX_VARIANTS:
            break
    return variants


def fused_search_metrics(chunks, variants, k=TOP_K,
                         per_variant=CANDIDATES_PER_VARIANT):
    """RRF (k=60) keyed by source path/line window, original rank weighted 2.

The caller supplies one fresh document snapshot. No cached dense rows or
invented chunks are consulted. Digest freshness is checked by the caller.

Returns `(hits, metrics)`; `metrics` measures what this fusion actually looked
at, so a caller can tell a short list that was never longer from one that was
cut twice over -- by each variant's candidate window and then by the result
window -- without either being confused for a corpus that stopped scanning.
"""
    index = Index(chunks)
    scores, sources = {}, {}
    taken, window_exhausted = [], False
    for number, variant in enumerate(dict.fromkeys(variants)):
        ranked = index.search(variant, k=per_variant)
        taken.append(len(ranked))
        if len(ranked) >= per_variant:
            window_exhausted = True
        for rank, (_, chunk) in enumerate(ranked, 1):
            key = (chunk.path, chunk.start, chunk.end)
            sources[key] = chunk
            scores[key] = scores.get(key, 0) + (2 if number == 0 else 1) / (60 + rank)
    ordered = sorted(scores, key=lambda key: (-scores[key], key))
    hits = [(scores[key], sources[key]) for key in ordered[:k]]
    return hits, {
        "variant_count": len(taken),
        "candidates_per_variant": per_variant,
        "per_variant_candidates_taken": taken,
        "per_variant_window_exhausted": window_exhausted,
        "fused_candidates": len(ordered),
        "result_window": k,
        "returned_before_validation": len(hits),
        "truncated_by_result_window": len(ordered) > k,
    }


def fused_search(chunks, variants, k=TOP_K, per_variant=CANDIDATES_PER_VARIANT):
    """The fused ranking alone; same order and rows as `fused_search_metrics`."""
    return fused_search_metrics(chunks, variants, k=k, per_variant=per_variant)[0]
