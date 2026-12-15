from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
QWEN = (
    "hf.co/mradermacher/Qwen3.6-27B-A3B-CoderX-GGUF:"
    "Qwen3.6-27B-A3B-CoderX.Q3_K_S"
)
GEMMA = (
    "hf.co/sakamakismile/gemma-4-12B-coder-fable5-composer2.5-GGUF:"
    "gemma-4-12B-coder-fable5-composer2.5-Q4_K_M"
)
MISTRAL = (
    "hf.co/mradermacher/Mistral-Devstral-2507-CODER-Brainstorm20x-34B-i1-GGUF:"
    "Mistral-Devstral-2507-CODER-Brainstorm20x-34B.i1-Q2_K_S"
)
POLARIS = "hf.co/mradermacher/Polaris-V1-GGUF:Q4_K_M"


def test_curated_catalog_is_exactly_six_stable_choices():
    from li.curated_catalog import curated_choices

    choices = curated_choices(RESULTS)

    assert [item.number for item in choices] == [1, 2, 3, 4, 5, 6]
    assert [item.group for item in choices] == [
        "family_models", "family_models", "family_models",
        "winning_recipes", "winning_recipes", "winning_recipes",
    ]
    assert [item.route for item in choices] == [
        "farm/current:qwen36-q3-16k", f"ollama:{GEMMA}", f"ollama:{MISTRAL}",
        "farm/arm:arm25", "farm/arm:arm12", "farm/arm:arm06",
    ]
    assert choices[0].tags == (QWEN,)
    assert choices[0].num_ctx == 16384
    assert choices[1].num_ctx == 32768
    assert choices[2].num_ctx == 4096


def test_recipe_winners_match_current_policy_and_runtime_components():
    from li.curated_catalog import curated_choices

    choices = curated_choices(RESULTS)

    assert choices[3].tags == ("qwen3.5:4b",)
    assert choices[4].tags == (
        POLARIS, "qwen3.5:4b", "qwen2.5-coder:3b-instruct-q4_K_M",
    )
    assert choices[5].tags == (POLARIS, "qwen3.5:4b")
    assert all("7B+4B" not in item.display_name for item in choices)
    assert "default winner" in choices[3].display_name.lower()
    assert "coding/testing winner" in choices[4].display_name.lower()
    assert "repository winner" in choices[5].display_name.lower()
    assert all(item.status == "winning_recipe_weak" for item in choices[3:])


def test_family_labels_do_not_overstate_the_evidence():
    from li.curated_catalog import curated_choices

    qwen, gemma, mistral, *_ = curated_choices(RESULTS)

    assert qwen.status == "sealed_winner"
    assert "22/30" in (qwen.reason or "")
    assert gemma.status == "family_measured_leader"
    assert "not tournament-qualified" in (gemma.reason or "")
    assert mistral.status == "family_representative"
    assert "not tournament-ranked" in (mistral.reason or "")
    assert "4K" in (mistral.reason or "")


def test_number_lookup_is_exact_and_bounded():
    from li.curated_catalog import choice_by_number

    assert choice_by_number(RESULTS, 1).route == "farm/current:qwen36-q3-16k"
    assert choice_by_number(RESULTS, 6).route == "farm/arm:arm06"
    assert choice_by_number(RESULTS, 0) is None
    assert choice_by_number(RESULTS, 7) is None

