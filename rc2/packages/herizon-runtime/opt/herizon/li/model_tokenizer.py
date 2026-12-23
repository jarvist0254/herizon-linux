"""Offline text counters reconstructed from installed GGUF tokenizer metadata.

Only explicitly implemented pre-tokenizers are accepted. Chat-template overhead
is separate: these are content token counts, not exact complete prompt counts.
No network request, weight load, prompt persistence or unbounded cache occurs.
"""
from __future__ import annotations

import hashlib
from pathlib import Path


class ModelTextCounter:
    def __init__(self, tokenizer):
        self._tokenizer = tokenizer

    def count(self, text: str) -> int:
        if not isinstance(text, str):
            raise ValueError("token counting requires text")
        encoded = self._tokenizer.encode(text, add_special_tokens=False)
        if self._tokenizer.decode(encoded.ids, skip_special_tokens=False) != text:
            raise ValueError("tokenizer vocabulary cannot losslessly represent input")
        return len(encoded.ids)

    def save(self, path: Path) -> None:
        self._tokenizer.save(str(path))


def counter_from_metadata(metadata: dict) -> ModelTextCounter:
    from tokenizers import Regex, Tokenizer, decoders, models, pre_tokenizers
    name = metadata.get("tokenizer.ggml.pre")
    if metadata.get("tokenizer.ggml.model") != "gpt2" or name not in {"qwen2", "qwen35"}:
        raise ValueError("unsupported artifact pre-tokenizer; use conservative bound")
    tokens, merges = metadata.get("tokenizer.ggml.tokens"), metadata.get("tokenizer.ggml.merges")
    if (not isinstance(tokens, list) or not tokens or len(tokens) > 1000000
            or not isinstance(merges, list) or len(merges) > 2000000
            or not all(isinstance(token, str) for token in tokens)):
        raise ValueError("missing or oversized tokenizer vocabulary")
    pairs = []
    for merge in merges:
        if not isinstance(merge, str) or len(merge.split(" ")) != 2:
            raise ValueError("invalid artifact BPE merge")
        pairs.append(tuple(merge.split(" ")))
    # Qwen 3.5 additionally groups combining marks with letters. Expressions
    # follow llama.cpp's QWEN2/QWEN35 pre-tokenizer and are tested against the
    # installed artifact/runtime before being used in promoted profiles.
    letters = r"[\p{L}\p{M}]" if name == "qwen35" else r"\p{L}"
    nonletters = r"[^\s\p{L}\p{M}\p{N}]" if name == "qwen35" else r"[^\s\p{L}\p{N}]"
    pattern = (r"(?i:'s|'t|'re|'ve|'m|'ll|'d)|[^\r\n\p{L}\p{N}]?" + letters +
               r"+|\p{N}| ?" + nonletters + r"+[\r\n]*|\s*[\r\n]+|\s+(?!\S)|\s+")
    tokenizer = Tokenizer(models.BPE(vocab={token: index for index, token in enumerate(tokens)},
                                    merges=pairs, cache_capacity=0))
    tokenizer.pre_tokenizer = pre_tokenizers.Sequence([
        pre_tokenizers.Split(Regex(pattern), behavior="isolated"),
        pre_tokenizers.ByteLevel(add_prefix_space=False, use_regex=False),
    ])
    tokenizer.decoder = decoders.ByteLevel()
    return ModelTextCounter(tokenizer)


def load_counter(path: Path, expected_sha256: str) -> ModelTextCounter:
    from tokenizers import Tokenizer
    path = Path(path)
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("tokenizer exceeds size limit")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("tokenizer artifact hash mismatch")
    return ModelTextCounter(Tokenizer.from_str(raw.decode("utf-8")))
