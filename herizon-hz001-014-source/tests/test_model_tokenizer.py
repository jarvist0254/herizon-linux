import json

import pytest


def test_counter_uses_artifact_bpe_merges_and_preserves_unicode_bytes():
    from li.model_tokenizer import counter_from_metadata
    metadata = {"tokenizer.ggml.model": "gpt2", "tokenizer.ggml.pre": "qwen35",
                "tokenizer.ggml.tokens": ["a", "b", "ab"],
                "tokenizer.ggml.merges": ["a b"]}
    counter = counter_from_metadata(metadata)
    assert counter.count("abab") == 2
    # Characters absent from an incomplete vocabulary may not disappear.
    with pytest.raises(ValueError, match="vocabulary"):
        counter.count("漢")


def test_unknown_pre_tokenizer_does_not_guess_from_model_family():
    from li.model_tokenizer import counter_from_metadata
    with pytest.raises(ValueError, match="unsupported"):
        counter_from_metadata({"tokenizer.ggml.model": "gpt2", "tokenizer.ggml.pre": "new-unknown"})


def test_loaded_counter_checks_file_hash_and_can_count_without_storing_prompts(tmp_path):
    import hashlib
    from li.model_tokenizer import counter_from_metadata, load_counter
    counter = counter_from_metadata({"tokenizer.ggml.model": "gpt2", "tokenizer.ggml.pre": "qwen2",
                                    "tokenizer.ggml.tokens": ["a", "b", "ab"], "tokenizer.ggml.merges": ["a b"]})
    path = tmp_path / "tokenizer.json"
    counter.save(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    loaded = load_counter(path, digest)
    assert loaded.count("ab") == 1
    path.write_text(json.dumps({"changed": True}))
    with pytest.raises(ValueError, match="hash"):
        load_counter(path, digest)
