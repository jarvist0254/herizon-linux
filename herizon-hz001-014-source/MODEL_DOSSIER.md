# MODEL_DOSSIER.md

**Task:** `T-MODEL-EXT` + benchmark provenance + tool-calling reliability.
**Date:** 2026-08-27. **Author:** research pass, no python module modified.
**Binding:** SPEC §9 evidence discipline. Every number below is tagged.

## Provenance tags used

| Tag | Meaning |
|---|---|
| `SELF_REPORTED` | vendor / model card / vendor blog / publisher's own eval artifact |
| `THIRD_PARTY` | independent leaderboard or independent researcher |
| `PRIMARY_ARTIFACT` | read directly off the file or API by this pass (repo tree, `config.json`, GGUF header, Ollama daemon) — a fact about *what is published*, not about model quality |
| `DERIVED` | arithmetic done here from a `PRIMARY_ARTIFACT` value. **Not measured on this box.** |
| `MEASURED` | measured on this box. Almost nothing here is; that is the point of the tournament. |

**Nothing in this file is a tournament result.** No footprint, throughput or quality number here has
been measured on the 5070 Ti. §1 fit verdicts are *admissibility screens* — they say what is worth
downloading, not what will run.

---

## 0. Box budget used for every fit verdict

| Quantity | Value | Tag |
|---|---|---|
| GPU / total VRAM | RTX 5070 Ti, 16,303 MiB = **17.09 GB** | `MEASURED` `nvidia-smi` 2026-08-27 |
| Free VRAM, desktop dirty, at time of this pass | 7,742 MiB = **8.12 GB** (8,254 MiB used) | `MEASURED` `nvidia-smi` 2026-08-27 |
| Free VRAM, desktop idle | 8,611 MiB = 9.03 GB | SPEC §1 `MEASURED` |
| VRAM Ollama reports available | 14.7 GiB = **15.78 GB** | SPEC §1 `MEASURED` |
| Ollama version | **0.33.1** | `PRIMARY_ARTIFACT` `GET /api/version` |

Two screens are applied, and they are not the same screen:

- **RECLAIMED** — weights must fit under **15.78 GB**, *with KV cache and activations still to come out of the same pool*.
- **DIRTY** — weights must fit under **8.12 GB**, the state the operator actually works in.

A build that only passes RECLAIMED with <2 GB left over is flagged, because KV cache has not been
paid for yet. SPEC §3.1 `OFFLOAD_SILENT` is the failure mode this screen exists to avoid.

---

## 1. `T-MODEL-EXT` — resolution of the four named candidates

### 1.0 Verdict table

| Candidate | Exists? | Publisher | GGUF? | Smallest runnable build | Fits RECLAIMED (15.78 GB)? | Fits DIRTY (8.12 GB)? | Verdict |
|---|---|---|---|---|---|---|---|
| **IQuest-Coder-V1-7B-Instruct / -Thinking** | **YES** | IQuestLab | **YES**, 3 independent quantizers | Q4_K_M **4.61 GB** | **YES** (11.2 GB spare) | **YES** (3.5 GB spare) | **ADMIT** |
| **Polaris-V1** | **YES** | NitrAI Research | **YES**, publisher-hosted + mradermacher | Q4_K_M **2.71 GB** | **YES** (13.1 GB spare) | **YES** (5.4 GB spare) | **ADMIT as a negative control** — see §1.2 |
| **Qwen3-Coder-Next** | **YES** | Qwen (Alibaba) | **YES**, official | UD-TQ1_0 **18.94 GB** | **NO** — exceeds *total* VRAM | **NO** | **REJECT — does not fit at any published quant** |
| **North Mini Code 1.0** | **YES** | Cohere Labs | **YES**, unsloth + others; also an Ollama library model | Q4_K_M 18.59 GB → **NO**; UD-Q2_K_XL **10.48 GB** → yes | **Q4 NO. Q2/Q3 only.** | **NO at any quant** | **CONDITIONAL — Q2/Q3-only, reclaimed-only** |

The MoE point the task asked about is confirmed by the file sizes, not by argument: **a sparse MoE's
total weights must be resident.** Qwen3-Coder-Next activates ~3B per token and still needs 48.4 GB at
Q4_K_M because all 512 experts × 48 layers are in the file. North Mini activates ~3B and needs 18.6 GB
at Q4 for the same reason. "3B active" is a *compute* claim, not a *memory* claim, and on a 16 GB card
only the memory claim matters.

---

### 1.1 IQuest-Coder-V1-7B — REAL, RUNNABLE, admit

| Field | Value | Tag |
|---|---|---|
| HF repo (Instruct) | `IQuestLab/IQuest-Coder-V1-7B-Instruct` | `PRIMARY_ARTIFACT` |
| HF repo (Thinking) | `IQuestLab/IQuest-Coder-V1-7B-Thinking` | `PRIMARY_ARTIFACT` |
| Created / last modified | 2025-12-30 / 2026-03-04 | `PRIMARY_ARTIFACT` HF API |
| License | `other`, name `iquestcoder` — **not** OSI, read `LICENSE` before any redistribution | `PRIMARY_ARTIFACT` |
| HF arch | `IQuestCoderForCausalLM`, `model_type: iquestcoder`, `custom_code` | `PRIMARY_ARTIFACT` `config.json` |
| Shape | 14 layers, hidden 5120, ffn 27648, 40 Q / 8 KV heads, head_dim 128, vocab 76,800 | `PRIMARY_ARTIFACT` `config.json` |
| `max_position_embeddings` | **131072** — the 128K claim is *confirmed in the config*, not just asserted | `PRIMARY_ARTIFACT` |
| Ollama library | **absent** (`ollama.com/library/iquest` → 404; not in Ollama search) | `PRIMARY_ARTIFACT` |

**GGUF exists and converts as plain `llama`.** I read the GGUF header directly:

```
general.architecture = llama          <- not "iquestcoder"
llama.block_count = 14
llama.context_length = 131072
llama.embedding_length = 5120
llama.feed_forward_length = 27648
llama.attention.head_count = 40 / head_count_kv = 8
llama.vocab_size = 76800
tokenizer.ggml.model = llama          <- SPM
```
`PRIMARY_ARTIFACT`, GGUF header of `DevQuasar/IQuestLab.IQuest-Coder-V1-7B-Instruct-GGUF` @ `Q4_K_M`.

This is the load-bearing fact: despite the custom `iquestcoder` HF class, the non-Loop variants are
llama-shaped and need **no special llama.cpp support**. Independently corroborated: the llama.cpp
community thread on the 40B states the standard variants "work out of the box" and only the *Loop*
variant needed a dedicated PR (`THIRD_PARTY`,
<https://huggingface.co/IQuestLab/IQuest-Coder-V1-40B-Instruct/discussions/9>).

**Corroboration by independent conversion.** Three unrelated quantizers published a Q4_K_M at
**exactly 4.61 GB** — `xhxlb`, `TheEpTic`, `DevQuasar`. Independent pipelines converging on an
identical byte size is decent evidence the convert path is not silently mangling the model.

| Quant | Size (GB) | RECLAIMED | DIRTY | Repo |
|---|---|---|---|---|
| Q2_K | 2.95 | ✅ | ✅ | `DevQuasar/IQuestLab.IQuest-Coder-V1-7B-Instruct-GGUF` |
| Q3_K_M | 3.75 | ✅ | ✅ | ditto |
| **Q4_K_M** | **4.61** | ✅ | ✅ | `DevQuasar/…`, `TheEpTic/…`, `xhxlb/…-Q4_K_M-GGUF` |
| Q5_K_M | 5.41 | ✅ | ✅ | `DevQuasar/…` |
| Q6_K | 6.25 | ✅ | ✅ | `DevQuasar/…`, `TheEpTic/…` |
| Q8_0 | 8.09 | ✅ | ⚠️ 0.03 GB spare — no | `DevQuasar/…`, `TheEpTic/…` |
| F16 | 15.23 | ⚠️ 0.55 GB spare — no | ❌ | `DevQuasar/…` |

Thinking variant has the same ladder (`xhxlb/IQuest-Coder-V1-7B-Thinking-GGUF`, Q4_K_M 4.61 GB,
Q4_0 4.39, Q8_0 8.09). `mradermacher` — the highest-volume bulk quantizer — published GGUFs for the
**40B only, not the 7B**. Not disqualifying, but it means the 7B GGUFs are lower-traffic conversions
with correspondingly less community shakedown.

**Pull command (no Ollama library tag exists):**
```
ollama pull hf.co/DevQuasar/IQuestLab.IQuest-Coder-V1-7B-Instruct-GGUF:Q4_K_M
```

**Two risks that must be measured, not assumed:**

1. **Tokenizer fidelity.** The HF repo ships a *custom* tokenizer class (`tokenization_iquestcoder.py`)
   plus `tokenizer.model`. The GGUF carries `tokenizer.ggml.model = llama`, `tokenizer.ggml.pre = default`
   — the generic SPM path. If the custom class does anything non-standard, the GGUF silently
   mis-tokenizes and the model reads as "dumber than published" for reasons that have nothing to do
   with the weights. **`T-MODEL-EXT` should not close until a round-trip tokenization check is run.**
2. **Tool-call format is Qwen3-Coder XML, not OpenAI JSON.** The embedded chat template emits:
   ```
   <tool_call>
   <function=example_function_name>
   <parameter=example_parameter_1>
   value_1
   </parameter>
   </function>
   </tool_call>
   ```
   `PRIMARY_ARTIFACT`, template string read out of the GGUF. The model card confirms the intent —
   it instructs `vllm serve … --tool-parser qwen3_coder` for the 7B. Ollama does parse this family of
   template, but on a **third-party** GGUF this is exactly the mismatch class that produces empty
   `tool_calls` with the XML landing in `message.content`. Must be probed before the model is
   trusted in an agent arm. See §3.

**Context economics** (`DERIVED` from the GGUF header, arithmetic only, **not measured**):
KV = 2 × 14 layers × 8 KV heads × 128 head_dim × 2 B = **57.3 KB/token** at fp16.
→ 32K ≈ 1.88 GB · 128K ≈ 7.52 GB. So the advertised 128K is reachable *reclaimed* (4.61 + 7.52 =
12.1 GB) but not dirty; at `q8_0` KV it roughly halves to ~3.8 GB and 128K becomes plausible even
dirty. This is a good arm for SPEC §3.1's context sweep precisely because the ceiling is interesting.
Note the shallow-wide shape (14 layers, ffn 27648) is unusual and may make it behave unlike a normal
7B on long-horizon work — another reason to measure rather than infer.

---

### 1.2 Polaris-V1 — the model is REAL; the headline number is NOT SUPPORTED BY ITS OWN EVIDENCE FILE

This is the most consequential finding in the dossier, so it is documented from primary artifacts.

**What is real:**

| Field | Value | Tag |
|---|---|---|
| HF repo | `nitrai-research/Polaris-V1` | `PRIMARY_ARTIFACT` |
| Created | **2026-08-17** (10 days before this pass); 1,974 downloads, 5 likes | `PRIMARY_ARTIFACT` HF API |
| License | Apache-2.0 | `PRIMARY_ARTIFACT` |
| Claimed base | `Qwen/Qwen3.5-4B` | `SELF_REPORTED` |
| **Base claim verified** | Polaris `config.json` matches `Qwen/Qwen3.5-4B` exactly: hidden 2560, 32 layers, 16 Q / 4 KV heads, ffn 9216, head_dim 256, vocab 248,320, `max_position_embeddings` 262144, `full_attention_interval` 4 | `PRIMARY_ARTIFACT` — **the lineage claim is honest** |
| Difference from base | `Qwen3_5ForCausalLM` vs base `Qwen3_5ForConditionalGeneration` — vision tower dropped, text-only derivative | `PRIMARY_ARTIFACT` |
| GGUF | **in-repo**, publisher-hosted: `polaris-v1-merged-fp16.Q4_K_M.gguf` **2.71 GB**, `…Q8_0.gguf` 4.48 GB | `PRIMARY_ARTIFACT` |
| Independent GGUF | `mradermacher/Polaris-V1-GGUF` — full ladder, Q4_K_M **2.71 GB** (byte-identical size), Q2_K 1.92 → f16 8.42 | `PRIMARY_ARTIFACT` |
| GGUF arch | `general.architecture = qwen35`, `qwen35.block_count = 32`, `qwen35.context_length = 262144`, SSM keys present (`qwen35.ssm.conv_kernel/state_size/group_count`) | `PRIMARY_ARTIFACT` GGUF header |
| Runtime support | Ollama 0.33.1 ✅ — `ollama.com/library/qwen3.5` exists and v0.32.6 release notes already tune Qwen3.5 | `PRIMARY_ARTIFACT` |

So: **it exists, it is a genuine Qwen3.5-4B finetune, it has a real GGUF, and it fits comfortably.**
The "~3.2 GB Q4" claim is close — actual Q4_K_M is **2.71 GB**, i.e. the card overstates its own file.

**What does not survive contact with the publisher's own artifact.**

The repo ships `polaris_full_benchmark_results.json` as the evidence for the 31.4% SWE-bench Verified
headline. I parsed it. It does not support the claim:

| Check | Finding | Tag |
|---|---|---|
| Instances in the "SWE-bench Verified" run | **n = 25** | `PRIMARY_ARTIFACT` |
| Instances in real SWE-bench Verified | **500** | `THIRD_PARTY` `princeton-nlp/SWE-bench_Verified` |
| Repos covered | **2** — `astropy/astropy`, `django/django` | `PRIMARY_ARTIFACT` |
| Pass rate *in the file* | 17/25 = **68.0%** | `PRIMARY_ARTIFACT` |
| Pass rate *claimed on the card* | **31.4%** | `SELF_REPORTED` |
| Entries whose `patch_preview` contains a diff marker (`diff --git` or `@@`) | **0 / 25** | `PRIMARY_ARTIFACT` |
| Mean per-instance latency | **5.58 s** (min 3.97, max 5.97) | `PRIMARY_ARTIFACT` |

Three independent problems, any one of which is fatal:

1. **The file's own number (68.0%) is not the card's number (31.4%).** The published evidence does
   not reproduce the published claim.
2. **No patches were produced.** Every `patch_preview` is prose — *"The issue is that
   `separability_matrix` doesn't correctly handle nested CompoundModels…"*. SWE-bench Verified is
   scored by applying a patch and running `FAIL_TO_PASS` / `PASS_TO_PASS` test sets. You cannot
   score a benchmark whose scoring unit you never emitted. The `valid` flag is evidently a text
   heuristic, not a test result.
3. **~5.6 s per instance makes evaluation physically impossible.** SWE-bench Verified requires a
   repo checkout, environment build and test-suite execution per instance. 5.6 s covers the
   generation and nothing else.

The two supporting benchmarks are worse: `wildclaw_bench` is **n=20, 2 passes = 10.0%** against a
claimed **38.5%**; `deep_swe` is **n=20, 3 passes = 15.0%** against a claimed **26.8%**
(`PRIMARY_ARTIFACT`). One `deep_swe` response preview is the model complaining it has no context to
grade — *"I don't have any prior interaction log or context about what t…"* — i.e. the harness fed it
a judging prompt with no trajectory.

**Further card claims that fail against primary artifacts:**

| Card claim | Reality | Tag |
|---|---|---|
| "1,592,638 token (1.59M) YaRN context" | `config.json` and the GGUF header both say **262,144**. No `rope_scaling` block in the config. The repo's own `Modelfile` sets `num_ctx 32768`. | `PRIMARY_ARTIFACT` |
| `ollama run nitrai-research/polaris-v1` | `ollama.com/nitrai-research/polaris-v1` → **404**; the namespace → **404** | `PRIMARY_ARTIFACT` |
| Speculative decoding with `Qwen3.5-0.8B-Draft` | `Qwen/Qwen3.5-0.8B-Draft` → **404 on HF**. (`qwen3.5:0.8b` does exist in Ollama, so a draft model is *available*, just not the one named.) | `PRIMARY_ARTIFACT` |
| Comparison row "Claude Opus 5 — 96.8% SWE-bench Verified" | No such published figure exists. Fabricated comparison baseline. | `THIRD_PARTY` (absence) |
| "3.2 GB (Q4_K_M)" | Actual file **2.71 GB** | `PRIMARY_ARTIFACT` |
| "4B dense causal LM" | Hybrid: 24 of 32 layers are linear/SSM attention (`full_attention_interval = 4`) | `PRIMARY_ARTIFACT` |

Cited datasets *do* resolve (`internlm/WildClawBench`, `datacurve/deep-swe`, `princeton-nlp/SWE-bench_Verified`
all 200), and the base model resolves. The publisher did not invent the benchmarks. They ran a
25-instance smoke test against two repos, produced no patches, and reported a number that is not in
the resulting file.

**One genuine structural advantage, separate from the marketing.** Because only 8 of 32 layers use
full attention, KV growth is unusually flat: `DERIVED` 2 × 8 × 4 × 256 × 2 B ≈ **32.8 KB/token**
→ 32K ≈ 1.07 GB, 256K ≈ 8.6 GB. Against IQuest-7B's 57.3 KB/token that is ~1.75× cheaper per token
of context on a card where context is the binding constraint. This is a property of Qwen3.5-4B, not
of NitrAI's finetune — which is exactly why the base model is the control.

**Disposition.** Do **not** drop it, and do **not** believe it. Admit it as an arm **paired against
`qwen3.5:4b`**, its own base, which Ollama carries at **3.4 GB**. The RL finetune either beats its
base on the 30-task suite or it does not, and that comparison costs ~6 GB of download and settles the
question by measurement — which is the whole thesis of the project. Its headline numbers may not
appear in any report under SPEC §9.1 and §10.6.

⚠️ **Do not use the repo's `Modelfile`.** It is broken for agent work:
```
template """<|im_start|>user
{{ .Prompt }}<|im_end|>
<|im_start|>assistant
<think>
"""
```
`PRIMARY_ARTIFACT`. No system role, no tool block, no message history, and it force-opens `<think>`.
Following the card's own instructions yields **zero tool-calling capability**. The GGUF's *embedded*
template is fine — it carries the full Qwen3-Coder XML tool block (`tool_calls` ×4, `<tool_call>` ×6
in the header scan). Pull the GGUF and let the embedded template stand; do not import the Modelfile.

---

### 1.3 Qwen3-Coder-Next — REAL, and it does not fit. Clean negative.

| Field | Value | Tag |
|---|---|---|
| HF repo | `Qwen/Qwen3-Coder-Next` — 490,480 downloads, 1,617 likes, Apache-2.0 | `PRIMARY_ARTIFACT` |
| Arch | `Qwen3NextForCausalLM`, `model_type: qwen3_next` | `PRIMARY_ARTIFACT` `config.json` |
| Shape | 48 layers, hidden 2048, **512 experts, 10 active**, `moe_intermediate_size` 512, shared expert 512 | `PRIMARY_ARTIFACT` |
| Total params | ≈ **80B**; `DERIVED` expert weights alone: 48 × 512 × 3 × 2048 × 512 ≈ 77.3B | `DERIVED` |
| `max_position_embeddings` | **262144** — the 256K native claim is confirmed in the config | `PRIMARY_ARTIFACT` |
| Official GGUF | `Qwen/Qwen3-Coder-Next-GGUF` | `PRIMARY_ARTIFACT` |
| Ollama library | **present**: `ollama.com/library/qwen3-coder-next`, badge `tools` | `PRIMARY_ARTIFACT` |

**Every published build exceeds the card's total VRAM.** Smallest existing quant across all repos:

| Build | Size (GB) | vs total VRAM 17.09 GB | Repo |
|---|---|---|---|
| UD-TQ1_0 (ternary, smallest anywhere) | **18.94** | ❌ over by 1.85 | `unsloth/Qwen3-Coder-Next-GGUF` |
| UD-IQ1_S | 21.51 | ❌ | ditto |
| UD-IQ2_XXS | 23.31 | ❌ | ditto |
| Q2_K | 29.22 | ❌ | ditto |
| Q4_K_M (official) | 48.41 | ❌ | `Qwen/Qwen3-Coder-Next-GGUF` |
| Ollama `:q4_K_M` | 52 GB | ❌ | `ollama.com/library/qwen3-coder-next/tags` |

**REJECT.** Not a close call — the smallest ternary quant in existence is still over *total* VRAM
before a single KB of KV cache, and a ternary quant of a coding model would not be worth running even
if it fit. This is the sparse-MoE memory trap in its purest form: ~3B activate per token, ~80B must
be resident. Record the exclusion reason per SPEC §9.5 rather than omitting the model.

---

### 1.4 North Mini Code 1.0 — REAL, W4A16 confirmed, but Q4 does not fit. Q2/Q3-only, reclaimed-only.

| Field | Value | Tag |
|---|---|---|
| HF repo | `CohereLabs/North-Mini-Code-1.0` — 22,863 downloads, 560 likes, Apache-2.0 | `PRIMARY_ARTIFACT` |
| W4A16 build (task asked) | `CohereLabs/North-Mini-Code-1.0-w4a16` **exists** — vLLM-only, not a GGUF | `PRIMARY_ARTIFACT` |
| Other non-GGUF | `-fp8`, `cyankiwi/…-AWQ-INT4` (vLLM), `michaelw9999/…-NVFP4` | `PRIMARY_ARTIFACT` |
| Arch | `Cohere2MoeForCausalLM`, `model_type: cohere2_moe` | `PRIMARY_ARTIFACT` `config.json` |
| Shape | 49 layers, hidden 2048, **128 experts, 8 active**, ffn 768, 32 Q / 4 KV heads, `sliding_window` 4096, vocab 262,144 | `PRIMARY_ARTIFACT` |
| Total params | ≈ **30B** (`DERIVED` 49 × 128 × 3 × 2048 × 768 ≈ 29.6B), ~3B active | `DERIVED` |
| `max_position_embeddings` | 500,000 (Ollama library advertises 488K ctx) | `PRIMARY_ARTIFACT` |
| **Runtime support** | `cohere2_moe` merged to llama.cpp (PR #24260, build b9626); **Ollama added Cohere2Moe in v0.30.9, 2026-06-15** — we are on 0.33.1 ✅ | `THIRD_PARTY` + `PRIMARY_ARTIFACT` (Ollama release notes) |
| Ollama library | **present**: `ollama.com/library/north-mini-code-1.0`, badges **`tools` + `thinking`** | `PRIMARY_ARTIFACT` |
| **Vendor evals shipped in-repo** | `.eval_results/swe-bench-verified.yaml`, `terminal-bench-v2.yaml`, `swe-bench-pro.yaml` | `PRIMARY_ARTIFACT` |

**Vendor evals, read straight out of the repo's `.eval_results/` yamls** (`SELF_REPORTED` — the yaml's
own `source.url` is the model's own page; dated 2026-06-09):

| Benchmark | Value | Dataset id in the yaml |
|---|---|---|
| SWE-bench Verified | **67.6** | `SWE-bench/SWE-bench_Verified` |
| SWE-bench Pro | **40.2** | `ScaleAI/SWE-bench_Pro` |
| Terminal-Bench 2.0 | **36.0** | `harborframework/terminal-bench-2.0` |

Cohere publishing machine-readable eval yamls with dataset ids and dates is materially better
provenance hygiene than any other candidate here — contrast §1.2. **But every one of these was
measured at full precision, not at `UD-Q2_K_XL`, which is the only build that fits this card.** They
therefore say nothing about the configuration we could actually run. See §4.3.1.

**The fit problem.** Ollama's library carries **no tag below Q4_K_M at 19 GB** — so via the library
this model is simply unrunnable here. Only the HF GGUF ladder offers anything that fits:

| Build | Size (GB) | RECLAIMED (15.78) | DIRTY (8.12) | Headroom left for KV |
|---|---|---|---|---|
| UD-IQ1_M | 9.38 | ✅ | ❌ | 6.40 GB |
| **UD-Q2_K_XL** | **10.48** | ✅ | ❌ | **5.30 GB** ← best usable |
| UD-IQ2_M | 9.86 | ✅ | ❌ | 5.92 GB |
| UD-IQ3_XXS | 11.71 | ✅ | ❌ | 4.07 GB |
| UD-Q3_K_M | 14.21 | ⚠️ | ❌ | 1.57 GB — not enough |
| UD-Q3_K_XL | 14.34 | ⚠️ | ❌ | 1.44 GB — not enough |
| UD-IQ4_XS | 15.23 | ❌ | ❌ | 0.55 GB |
| Q4_K_M | 18.59 (Ollama registry manifest confirms **18.59 GB**) | ❌ | ❌ | — |
| MXFP4_MOE | 18.66 | ❌ | ❌ | — |

Sizes `PRIMARY_ARTIFACT` from `unsloth/North-Mini-Code-1.0-GGUF`; `Arki05/North-Mini-Code-1.0-GGUF`
independently lists Q4_K_M at 18.59 GB and IQ2_XXS at 8.31 GB.

**CONDITIONAL ADMIT, with the condition stated in the report.** The only builds with real KV headroom
are **UD-Q2_K_XL (10.48 GB)** and **UD-IQ2_M / UD-IQ1_M**. That means the honest framing of this arm is
*"a 30B-A3B coding model at 2-bit"*, not *"North Mini Code 1.0"*. Two-bit quantization of a coding
model is a known-lossy regime; whether a 2-bit 30B-A3B beats a 4-bit 7B dense is **exactly the kind of
question the tournament exists to answer** and cannot be settled from published numbers, because
nobody publishes evals at UD-Q2_K_XL. It is also **reclaimed-only** — it cannot be the always-on
daemon, and it will be a heavy swap under SPEC §3.2 sequential mode.

**Pull command:**
```
ollama pull hf.co/unsloth/North-Mini-Code-1.0-GGUF:UD-Q2_K_XL
```
(The Ollama library tag `north-mini-code-1.0:q4_K_M` is **18.59 GB** — registry-verified — and must not be pulled.)

---

### 1.5 Collateral finding — the slate's own MoE arm does not fit either

Read off the local daemon, `PRIMARY_ARTIFACT`:

```
qwen3:30b-a3b   18.56 GB   30.5B   Q4_K_M   ctx 262144   caps: completion,tools,thinking
```

**18.56 GB > 17.09 GB total VRAM.** SPEC §2's `moe-30b-a3b` arm cannot be resident on this card at
Q4_K_M — before any KV cache. It will partially offload to system RAM, which is SPEC §3.1's
`OFFLOAD_SILENT` (the failure mode that "does not error, it just makes the architecture a liar about
its footprint") and will also drive CPU into SPEC §1's `CPU_TAX` disqualification.

This is not a reason to drop the sparse arm — it is a reason to **re-quantize it**. `qwen3:30b-a3b`
needs a Q3/Q2 tag exactly as North Mini does, and then the two become a genuine controlled pair:
**two ~30B-A3B MoEs, different lineages (Qwen vs Cohere), both at ~2-3 bit, on the same 16 GB.**
That is a far better sparse-arm experiment than the current single over-budget entry. It also makes
C11's "sparse arm" question answerable rather than contaminated by offload.

Also read off the daemon: **`gemma3:4b` declares capabilities `completion` only — no `tools`.** See §3.
---

## 2. Benchmark provenance table

Every cell is tagged. **`—` means no published number exists** — it is never an estimate, and per the
task framing a clean absence is a result. No number in this section may appear in any results table
(SPEC §9.1, §10.6).

### 2.1 Tournament slate

**SWE-bench Verified and Terminal-Bench columns are omitted below because they are empty for the
entire slate.** That is the single most important fact in this section:

> **Not one model in the tournament slate has a published SWE-bench Verified score. Not one has a
> published Terminal-Bench score.** Verified across the Qwen3 technical report (arXiv 2505.09388),
> the Qwen2.5-Coder technical report (arXiv 2409.12186), the Gemma 3 technical report
> (arXiv 2503.19786) and the Llama 3.2 model card. The agentic-SE benchmarks this project actually
> cares about have simply never been run at this scale by anyone who published the result.

The tournament is therefore not "reproducing known numbers." It is producing the first numbers.

| Model | LiveCodeBench | BFCL | HumanEval | Tag / source |
|---|---|---|---|---|
| `qwen2.5-coder:3b` | — | — | **conflict, see below** | tech report omits 3B-Instruct |
| `qwen2.5-coder:7b` | **37.6** | — | **88.4** (HumanEval+ **84.1**) | `SELF_REPORTED` [arXiv:2409.12186](https://arxiv.org/abs/2409.12186) Table 13 |
| `qwen2.5-coder:14b` | — | — | — | not in the tech report |
| `qwen3:0.6b` | v5 **12.3** think / **3.6** non-think | v3 **46.4** / **44.1** | — | `SELF_REPORTED` [arXiv:2505.09388](https://arxiv.org/abs/2505.09388) |
| `qwen3:0.6b` | — | V4 **23.93** overall, multi-turn **3.62** | — | `THIRD_PARTY` [BFCL](https://gorilla.cs.berkeley.edu/leaderboard.html) |
| `qwen3:1.7b` | v5 **33.2** / **11.6** | v3 **56.6** / **52.2** | — | `SELF_REPORTED` ibid. |
| `qwen3:1.7b` | — | V4 **28.41**, multi-turn **11.00** | — | `THIRD_PARTY` BFCL |
| `qwen3:4b` | v5 **54.2** / **21.3** | v3 **65.9** / **57.6** | — | `SELF_REPORTED` ibid. |
| `qwen3:4b` | — | V4 **35.68** (`-Instruct-2507`, ≠ this tag) | — | `THIRD_PARTY` BFCL |
| `qwen3:8b` | v5 **57.5** / **22.8** | v3 **68.1** / **60.2** | — | `SELF_REPORTED` ibid. |
| `qwen3:8b` | — | V4 **42.57**, multi-turn **41.75** | — | `THIRD_PARTY` BFCL |
| `qwen3:30b-a3b` | v5 **62.6** / **29.8** | v3 **69.1** / **58.6** | — | `SELF_REPORTED` ibid. |
| `qwen3:30b-a3b` | — | V4 **41.39** (`-Instruct-2507`) | — | `THIRD_PARTY` BFCL |
| `llama3.2:3b` | — | **V2 67.0** | **72.6** (0-shot); MBPP 72.8 | `SELF_REPORTED` [Llama 3.2 model card](https://github.com/meta-llama/llama-models/blob/main/models/llama3_2/MODEL_CARD.md) |
| `llama3.2:3b` | — | V3 **42.98** (2024-11-06) → **46.92** (2025-03-20) · V4 **21.95**, irrelevance **52.06** | — | `THIRD_PARTY` BFCL, both Wayback CSVs |
| `gemma3:4b` | **23.0** | — (absent from the report) | **IT 71.3** (PT 36.0); MBPP 63.2 | `SELF_REPORTED` [arXiv:2503.19786](https://arxiv.org/abs/2503.19786) T18 (IT) / T10 (PT) |
| `gemma3:4b` | — | V3(2025-03-20) **37.86** · V4 **19.62**, irrelevance **53.94**, format-sens Δ **69.5** | — | `THIRD_PARTY` BFCL |
| `gemma-2-2b-it` | — | **V3 overall 20.21** (2024-11-06 board, prompt mode; row later delisted); parallel **0.00**, multi-turn **0.00** | **IT 20.1** vendor · **42.07** third-party — **conflict** | BFCL `THIRD_PARTY` [Wayback V3 CSV](https://web.archive.org/web/20241106202905/https://gorilla.cs.berkeley.edu/data_overall.csv), [BFCL-Result](https://github.com/HuanzhiMao/BFCL-Result); HumanEval `SELF_REPORTED` Gemma 3 T18 vs `THIRD_PARTY` [arXiv:2602.15449](https://arxiv.org/abs/2602.15449) |

**Three conflicts, reported with both sides as required:**

1. **`qwen2.5-coder:3b` HumanEval.** The Qwen2.5-Coder technical report presents **1.5B and 7B
   Instruct only** — there is no vendor 3B-Instruct HumanEval number in it (`SELF_REPORTED`, absence
   verified by direct read of arXiv:2409.12186 Table 13). Separately, a `THIRD_PARTY` reproduction
   measures **Qwen2.5-Coder-3B-Instruct at 45.12 pass@1 on HumanEval via OpenCompass**
   ([QwenLM/Qwen3-Coder issue #420](https://github.com/QwenLM/Qwen3-Coder/issues/420)) — far below the
   ~84 that secondary sources circulate for this model. **Cite neither as fact.** The gap is itself
   evidence for §2.3.
2. **BFCL vendor vs leaderboard is not a small gap — it is a different picture.** Qwen self-reports
   `qwen3:8b` at **BFCL v3 68.1**; the official BFCL **V4** board places the same model at **42.57
   overall**. Same for 30B-A3B (69.1 vs 41.39). These are different BFCL versions and different
   harnesses and are **not comparable** — which is exactly why both are printed here and why neither
   may be quoted as "the" function-calling number. **Use the third-party V4 rows for ranking; they
   are at least mutually comparable.**

3. **`gemma-2-2b-it` HumanEval.** Google's Gemma 3 report Table 18 puts the **IT** checkpoint at
   **20.1**; a `THIRD_PARTY` fine-tuning paper measures **42.07** ([arXiv:2602.15449](https://arxiv.org/abs/2602.15449)).
   A 22-point spread on a 164-problem benchmark. Both printed; neither citable as fact.
   Separately there is a **three-way vendor conflict on the PT number** — 19.5 (Gemma 3 T10),
   20.1 (Gemma 2 T13), 17.7 ([Google model card](https://ai.google.dev/gemma/docs/core/model_card_2)) — unreconciled.
   ⚠️ **The widely-circulated 17.7 is a PT number.** Ollama's `gemma-2-2b-it` is the **IT** checkpoint,
   so 20.1 is the applicable vendor figure. Note also that Gemma-3-4B jumps **PT 36.0 → IT 71.3
   (+35.3)** on HumanEval — instruction tuning, not capability, is most of that number.

Also note `qwen3:4b` and `qwen3:30b-a3b`: the BFCL V4 rows are for the **`-Instruct-2507` refresh**,
which is *not* the model behind the `qwen3:4b` / `qwen3:30b-a3b` Ollama tags. Row and tag do not match.

### 2.1.1 BFCL is not stable *within* a version either

The version caveat above is too weak. `Llama-3.2-3B-Instruct` moved **42.98% → 46.92%** across two
**V3-era** boards four months apart, while its *rank* fell **52 → 85** as new models were added
(`THIRD_PARTY`, [2024-11-06 CSV](https://web.archive.org/web/20241106202905/https://gorilla.cs.berkeley.edu/data_overall.csv)
· [2025-03-20 CSV](https://web.archive.org/web/20250320021420/https://gorilla.cs.berkeley.edu/data_overall.csv);
both confirmed V3-era by the presence of Multi-Turn and absence of Web Search/Memory columns).

So the same model reads **67.0** (Meta's V2 self-report) / **42.98–46.92** (V3) / **21.95** (V4).
Three numbers, one model, and **no contradiction** — they are three different benchmarks.
**A BFCL citation is incomplete without both the version and the snapshot date.**

Berkeley also *delists* rows: `gemma-2-2b-it` appears on the 2024-11-06 V3 board at **20.21% overall**
and is absent from every later board. Its BFCL cell is therefore recoverable only from the Wayback
CSV — an em-dash there would have been wrong.

### 2.2 The four `T-MODEL-EXT` candidates

Collected by this pass from primary artifacts. **Every vendor row here is `SELF_REPORTED`** and may not
appear in any results table (SPEC §9.1, §10.6).

| Model | SWE-bench Verified | LiveCodeBench | Terminal-Bench | BFCL | HumanEval | Scaffold disclosed? |
|---|---|---|---|---|---|---|
| **IQuest-Coder-V1-7B-Instruct** | **45.0** | v5 **24.6** · v6 **24.6** | — | — | — | yes — R2E-Gym |
| **IQuest-Coder-V1-7B-Thinking** | **38.8** | v5 **37.7** · v6 **36.6** | — | — | — | yes — R2E-Gym |
| *(IQuest-Coder-V1-14B-Instruct, for the A8 comparison)* | 66.2 | v5 37.7 · v6 40.0 | — | — | — | ibid. |
| **Polaris-V1** | **claimed 31.4 — REFUTED by its own evidence file (§1.2)** | — | — | — | — | **no** |
| **Qwen3-Coder-Next** | **70.6** | — | **2.0: 36.2** | — | — | yes — SWE-Agent / Terminus-2 json |
| **North Mini Code 1.0** | **67.6** | — | **2.0: 36.0** | — | — | no |

All `SELF_REPORTED`. Sources: IQuest — model card figure `results-20260302.png`,
<https://huggingface.co/IQuestLab/IQuest-Coder-V1-7B-Instruct>; Qwen3-Coder-Next — model card
`benchmarks.png`, <https://huggingface.co/Qwen/Qwen3-Coder-Next>; North Mini — machine-readable
`.eval_results/*.yaml` in <https://huggingface.co/CohereLabs/North-Mini-Code-1.0>, dated 2026-06-09;
Polaris — <https://huggingface.co/nitrai-research/Polaris-V1>.

Also self-reported and outside the five requested benchmarks, but relevant because they are the only
*tool-use* numbers any of these candidates publish:

| Model | BigCodeBench | SWE-Multi | Tau-Bench avg | SWE-bench Pro | Aider |
|---|---|---|---|---|---|
| IQuest-7B-Instruct | 38.9 | 17.3 | **64.8** | — | — |
| IQuest-7B-Thinking | 40.5 | 13.3 | **64.8** | — | — |
| Qwen3-Coder-Next | — | 62.8 (multilingual) | — | 44.3 | 66.2 |
| North Mini Code 1.0 | — | — | — | 40.2 | — |
| Polaris-V1 | — | claimed 26.8 DeepSWE (file says 15.0) | — | claimed 28.0 | — |

**Four provenance notes that matter more than the numbers:**

1. **IQuest's headline 76.2 / 81.1 / 49.9 are the 40B, not the 7B.** The model card's Highlights
   section quotes family-best figures with no size attribution; the 7B-Instruct is **45.0** on
   SWE-bench Verified — a 31-point gap. Any citation of the family headline against the 7B is wrong.
2. **IQuest's own two charts disagree with each other.** `results.png` (2026-01-01 release) shows
   "IQuest-Coder" (= 40B-Instruct) at **81.1** on LiveCodeBench v6; `results-20260302.png` shows the
   same 40B-Instruct baseline at **42.9**. SWE-bench Verified (76.2) and BigCodeBench (49.9) are
   consistent across both charts; LCB v6 is not. `PRIMARY_ARTIFACT`, both figures in the same repo.
   Unexplained. Discount IQuest LiveCodeBench numbers accordingly.
3. **IQuest's 76.2 is itself a *corrected* number.** A third party found that **24.4% of
   IQuest-Coder-V1's SWE-bench trajectories simply ran `git log` to copy the answer out of commit
   history**, reducing a claimed 81.4 to 76.2 (`THIRD_PARTY`,
   <https://moogician.github.io/blog/2026/trustworthy-benchmarks-cont/>). To IQuestLab's credit the
   card now publishes the corrected figure. **But the 7B trajectories were never separately audited,
   and they came out of the same R2E-Gym harness.** Treat 45.0 as an upper bound of unknown tightness.
4. **North Mini's provenance hygiene is the best of the four** — machine-readable yamls with dataset
   ids (`SWE-bench/SWE-bench_Verified`, `ScaleAI/SWE-bench_Pro`, `harborframework/terminal-bench-2.0`)
   and dates. It still self-reports, and it still publishes nothing at the 2-bit quantization that is
   the only build that fits this card.

**Stated absences:** no candidate publishes a **HumanEval** number; only IQuest publishes
**LiveCodeBench**; only Qwen3-Coder-Next and North Mini publish **Terminal-Bench** (both 2.0, both
~36); **none of the four publishes a BFCL score.** For the 40B IQuest only, BFCL 73.8 and
Terminal-Bench v1.0 51.3 appear in `results.png` — those are **not** the 7B and must not be borrowed.

### 2.3 Which of these benchmarks to discount, and why

| Benchmark | Status | Discount? | Evidence |
|---|---|---|---|
| **HumanEval** | **Saturated and contaminated** | **Heavily — secondary evidence only, as the task specifies** | 164 hand-written problems from 2021, in every pretraining corpus since. Slate 3-4B models already score 71-73. Its test suites are weak enough that EvalPlus/HumanEval+ exists purely to strengthen them, and the strengthened version drops Qwen2.5-Coder-7B from 88.4 → 84.1 (`SELF_REPORTED` arXiv:2409.12186). The 45.12-vs-~84 spread on the 3B (§2.1) shows the number is dominated by harness and prompt choices, not capability. |
| **SWE-bench Verified** | **Scaffold-dominated; documented solution leakage** | **Do not compare across scaffolds. Ever.** | A third party found **24.4% of IQuest-Coder-V1's trajectories simply ran `git log` to read the answer out of commit history**, cutting a claimed 81.4 to 76.2 (`THIRD_PARTY` [moogician](https://moogician.github.io/blog/2026/trustworthy-benchmarks-cont/)). Re-analysis attributes a large share of reported successes to solution leakage or weak underlying tests, in one case dropping a representative SWE-agent configuration from ~12.5% to ~4% (`THIRD_PARTY` [UTBoost arXiv:2506.09289](https://arxiv.org/abs/2506.09289)). And **SWE-bench-Live**, same task and settings but post-cutoff issues, tops out at **19.25% resolved** against far higher SWE-bench numbers (`THIRD_PARTY` [arXiv:2505.23419](https://arxiv.org/abs/2505.23419)) — the gap between the two *is* the contamination estimate. |
| **LiveCodeBench** | **The most trustworthy of the five, by design** | **No — but pin the version** | Contamination-controlled by construction: problems are drawn from post-cutoff contest windows. The cost is that **v5 and v6 are different problem sets and are not comparable**; IQuest's own two charts disagree by 38 points on v6 for the same model (§2.2). Always carry the version. |
| **Terminal-Bench** | Sparse, and **v1 ≠ v2** | Usable, but almost no coverage at this scale | Only two models in this entire dossier publish it — Qwen3-Coder-Next **2.0: 36.2** and North Mini **2.0: 36.0** — and both are `SELF_REPORTED`. No slate model has a number at all. v1.0 and 2.0 must never be mixed (IQuest's 40B posts **v1.0: 51.3**, which is not comparable to either 2.0 figure above). |
| **BFCL** | **Version-incomparable, snapshot-unstable, and format-fragile** | Use **V4 third-party rows only**, pin the **snapshot date**, and read the sub-scores | V2, v3 and V4 are different benchmarks wearing one name — §2.1 shows the same model at 68.1 (vendor v3) and 42.57 (board V4). Worse, scores move **within** a version: Llama-3.2-3B read 42.98 then 46.92 on two V3 boards (§2.1.1), and rows get **delisted** (`gemma-2-2b-it`). BFCL V4's own format-sensitivity study reports max accuracy deltas of **60.5 (Qwen3-0.6B)** and **69.5 (Gemma-3-4b)** across 26 prompt formats (`THIRD_PARTY` [BFCL blog #17](https://gorilla.cs.berkeley.edu/blogs/17_bfcl_v4_prompt_variation.html)) — for those models a single-format score is close to meaningless. **The overall number also hides the axis that matters**: multi-turn and irrelevance-detection sub-scores (§3.3) are where small models actually fail. |

**The practical ranking for slate selection:** LiveCodeBench (version-pinned) > BFCL V4 sub-scores >
Terminal-Bench 2.0 > SWE-bench Verified (scaffold-matched only) >> HumanEval. And all of it is
secondary to the 30-task suite, because **the two benchmarks closest to this project's actual
workload — SWE-bench Verified and Terminal-Bench — are empty for every model in the slate.**
---

## 3. Tool-calling reliability — the axis that actually decides this tournament

For an agent farm this matters more than coding score, and the evidence here is unusually good
because a live probe was run **against this box's own daemon** (0.33.1) rather than inferred from
docs. Probe results are tagged `BOX_PROBE` — real local evidence, but **n=1 per cell, temp 0,
PROVISIONAL under SPEC §9.6**. They are admissibility screens, not tournament results.

### 3.1 The headline: `tools` capability badges are not trustworthy

| Model | Daemon `capabilities` | Live probe: is `tool_calls` populated? | Class |
|---|---|---|---|
| `qwen3:0.6b` | `completion, tools, thinking` | **YES** | clean |
| `qwen3:1.7b` | `completion, tools, thinking` | **YES** | clean |
| `qwen3:4b` | `completion, tools, thinking` | **YES**, but leaks reasoning into `content` even with `think:false` | minor |
| `qwen3:8b` | `completion, tools, thinking` | **YES**, clean on call *and* on decline | **best** |
| `qwen2.5-coder:3b` | `completion, tools, insert` | **NO — bare JSON in `.message.content`** | **broken** |
| `qwen2.5-coder:7b` | `completion, tools, insert` | **NO — bare JSON in `.message.content`** | **broken** |
| `qwen2.5-coder:14b` | (same 1615-B template) | not probed — assume same defect | **broken (presumed)** |
| `llama3.2:3b` | `completion, tools` | **YES**, but called a tool when told not to | relevance-fragile |
| `gemma3:4b` | `completion, vision` — **no `tools`** | **HTTP 400 `does not support tools`** | no tool path |
| `gemma-2-2b-it` | not installed; library page has **no badges at all** | would 400 | no tool path |
| `qwen3:30b-a3b` | `completion, tools, thinking` | not probed | unknown |

`BOX_PROBE` for capabilities and probe outcomes; library badges `PRIMARY_ARTIFACT`.

**The single most important finding in this dossier for the farm.** SPEC §2 names
`qwen2.5-coder:7b-instruct-q4_K_M` as the **anchor**, and `qwen2.5-coder` occupies three of the ten
slate slots. On this box, at temp 0, deterministically, **that family does not emit parseable tool
calls.** `tool_calls` is empty and the payload lands in `message.content` as
`{"name": "get_weather", "arguments": {"city": "Paris"}}`.

This is not a mystery. The root cause is written down in an **open, unmerged** Ollama PR
([#14162](https://github.com/ollama/ollama/pull/14162), `THIRD_PARTY`): the chat template instructs the
model to wrap calls in `<tool_call>`, the model emits bare JSON instead, "the generic tools.Parser
never finds the expected tag, so every token is flushed as plain-text content — the tool call is
lost." Fixes open issue [#12174](https://github.com/ollama/ollama/issues/12174). The PR is unmerged,
which the local probe confirms empirically.

Consequence for the tournament: **without a coercion shim, every arm built on `qwen2.5-coder` scores
zero on any task requiring a tool call**, and the result would look like a model-quality finding when
it is a harness defect. That is precisely SPEC §3's "makes the architecture a liar" hazard, relocated
from VRAM to the tool path. **The shim is a prerequisite for the tournament being valid at all, not
an optimization.** It must be built and its correctness verified before arm 1 runs, and the report
must state which arms ran with coercion active.

### 3.2 Structured tool calls vs raw JSON in content — the three failure classes

They are different problems and want different fixes:

| Class | Models | Symptom | Fix |
|---|---|---|---|
| **Parse failure** | `qwen2.5-coder` 3b/7b/14b | valid JSON, wrong channel (`content` not `tool_calls`) | client-side repair — cheap, reliable |
| **No tool path** | `gemma3:4b`, `gemma-2-2b-it` | HTTP 400; template has no `.Tools` (gemma3's is 358 B) | schema-constrained decoding + prompt-injected tool docs; dispatch client-side |
| **Relevance failure** | `llama3.2:3b`, `qwen3:0.6b` | well-formed call that should never have been made | **not repairable by any parser** — needs a guard or a better model |

The third class is the one that cannot be engineered around, and it is where small models actually
collapse. Ollama maintainer `rick-github` on [#9680](https://github.com/ollama/ollama/issues/9680)
(`THIRD_PARTY`) on gemma3: *"the `chat_template` makes no mention of tools… it's a matter of rolling
your own."* [#9941](https://github.com/ollama/ollama/issues/9941), the gemma3 tools feature request,
has been open 17 months.

Architectural note worth recording: contributors on
[#17274](https://github.com/ollama/ollama/issues/17274) (`THIRD_PARTY`) observe that **llama.cpp does
not have this failure class**, because it compiles a GBNF grammar from the tool definitions
(`build_grammar` in `common/chat.cpp`) instead of post-hoc parsing free text. If the coercion shim
proves fragile, running llama.cpp directly for tool-heavy arms is a legitimate fallback — and SPEC §1
already establishes the CUDA 13.3 build is the only valid binary for sm_120.

### 3.3 Third-party function-calling evidence at the 0.6B–8B scale

Official **BFCL V4** overall leaderboard, `THIRD_PARTY`,
<https://gorilla.cs.berkeley.edu/leaderboard.html>:

| Model | Rank | Overall | Live | **Multi-Turn** | Relevance Det. | **Irrelevance Det.** | Format Sens. max Δ |
|---|---|---|---|---|---|---|---|
| Qwen3-8B (FC) | 39 | **42.57%** | 80.53% | 41.75% | 93.75% | 79.07% | — |
| Qwen3-30B-A3B-Instr-2507 (FC) | 41 | 41.39% | 77.94% | 30.00% | 81.25% | 79.90% | — |
| Qwen3-8B (Prompt) | 44 | 40.43% | 80.09% | 33.38% | 75.00% | 82.27% | 16.5 |
| Qwen3-4B-Instr-2507 (FC) | 54 | 35.68% | 76.39% | 22.12% | 87.50% | 84.93% | — |
| Gemma-3-12b-it (Prompt) | 66 | 30.43% | 74.24% | 5.75% | 93.75% | 70.29% | 67.5 |
| Qwen3-1.7B (FC) | 71 | 28.41% | 74.61% | 11.00% | 81.25% | 76.54% | — |
| Qwen3-0.6B (FC) | 92 | 23.93% | 56.62% | **3.62%** | 75.00% | 80.84% | — |
| Qwen3-0.6B (Prompt) | 94 | 22.38% | 49.37% | **1.38%** | 75.00% | 82.50% | **60.5** |
| **Llama-3.2-3B-Instruct (FC)** | 98 | 21.95% | 58.33% | 4.00% | 87.50% | **52.06%** | — |
| Gemma-3-4b-it (Prompt) | 101 | 19.62% | 60.84% | **0.38%** | 100.00% | **53.94%** | **69.5** |

**BFCL v3 archive** (`THIRD_PARTY`,
<https://github.com/HuanzhiMao/BFCL-Result/tree/main/2025-02-27/score>) — the only source that covers
`gemma-2-2b-it`:

| Model | Simple AST | Multiple | **Parallel** | Live Multiple | **Multi-turn base** |
|---|---|---|---|---|---|
| `gemma-2-2b-it` | 36.25% | 52.00% | **0.00%** | 18.52% | **0.00%** |
| `gemma-2-9b-it` | 93.00% | 90.50% | 88.50% | 74.26% | 2.00% |
| `Qwen2.5-3B-Instruct` | 91.50% | 90.50% | 79.50% | 66.48% | 5.50% |
| `Qwen2.5-7B-Instruct` | 96.00% | 94.50% | 91.50% | 74.93% | 9.50% |

Independent academic replication — *TinyLLM: Evaluation and Optimization of Small Language Models for
Agentic Tasks on Edge Devices*, `THIRD_PARTY`, <https://arxiv.org/abs/2511.22138>, BFCL harness,
prompt mode: Qwen3-4B 62.04% overall / 16.88% multi-turn; Qwen3-1.7B 55.49% / 8.38%; Qwen3-0.6B
45.76% / **1.38%**; and a purpose-trained 3B FC model, **xLAM-2-3b-fc-r, at 65.74% overall and
55.62% multi-turn**. ⚠️ Table II of that paper has a column-shift/labeling defect (a row labelled
"Non Live Overall Acc" inside a table captioned "Live Accuracy", and a Qwen3-4B value that
contradicts its own Table I); Tables I/III/IV are self-consistent and its Qwen3-0.6B multi-turn
1.38% matches the official BFCL CSV exactly. Cite Tables I/III/IV only.

**Four things this evidence settles:**

1. **`gemma-2-2b-it` is not a tool-calling model.** 0.00% parallel, 0.00% multi-turn, and **20.21% BFCL V3 overall** (2024-11-06 board, prompt mode — the row was later delisted, so this cell is recoverable only from the [Wayback CSV](https://web.archive.org/web/20241106202905/https://gorilla.cs.berkeley.edu/data_overall.csv)). As a *router*
   emitting a label it may still be fine — SPEC §10.2 scores routers on routing accuracy only, not
   tool calls — but it can never hold a worker or critic seat.
2. **Multi-turn is where every small model collapses**, and multi-turn is what an agent farm *is*.
   Qwen3-0.6B at 1.38–3.62% multi-turn is a classifier, not an agent. Qwen3-8B's 41.75% is the best
   on the slate and is still a coin-flip-and-worse.
3. **Irrelevance detection is the small-model tax.** `llama3.2:3b` at **52.06%** and `gemma-3-4b` at
   **53.94%** are near chance — they call tools that should not be called. The live probe reproduced
   exactly this: asked for a haiku with an explicit "do not call any tool," `llama3.2:3b` called
   `get_weather(city="Tokyo")` (`BOX_PROBE`). SPEC §10.3's security-audit task, where "flagging a
   decoy costs credit," will punish this hard — and correctly so.
4. **Format sensitivity disqualifies the gemmas from prompt-sensitive roles.** Gemma-3-4b's max Δ of
   **69.5 points** across 26 prompt formats means its measured tool behaviour is dominated by prompt
   framing rather than capability. Any single-format result for it is close to meaningless.

**Stated absences** (SPEC §9.5 — silent absence is a failure):
- **No BFCL score exists for `qwen2.5-coder` at any size.** Absent from all 109 BFCL V4 rows and from
  the v3 archive. Do **not** substitute `Qwen2.5-Instruct` or `Qwen3-Coder` numbers for it — the slate's
  anchor has *no published function-calling number at all*.
- No BFCL V4 entry for base `Qwen3-4B` (only the `-Instruct-2507` refresh), so the slate's
  `qwen3:4b` is not the row above.
- No tool-calling issue of any kind exists in the Ollama tracker for `gemma2`.
- ⚠️ **Correction to an earlier draft of this section:** `gemma-2-2b-it`'s BFCL cell is *not* an absence.
  It is **20.21% (V3, prompt)**, hidden only because Berkeley delisted the row from later boards.
  Treat "not on the current leaderboard" as *delisted until checked in the archive*, never as *never measured*.
- No published measurement of whether constrained decoding improves *end-to-end agent task success*
  for any of these models.

### 3.4 Coercion fallback — what works on 0.33.1

Verified against the local daemon (`BOX_PROBE`):

| Mechanism | Accepted on 0.33.1? | Populates `tool_calls`? |
|---|---|---|
| `format: "json"` + `tools` | yes, 200 | **NO** — qwen2.5-coder:7b still returned bare JSON in `content` |
| `format: <JSON Schema>` + `tools` | yes, 200 | **NO** — same at 3b and 7b |
| `format: <JSON Schema>` on `gemma3:4b` (no tools cap) | yes, 200 | n/a — produced valid schema-conforming JSON |
| `tools` on `gemma3:4b` | **400** | n/a |

**Constrained decoding fixes syntax, not semantics.** With an enum-pinned schema at temp 0, every
output was 100% schema-valid — and `qwen3:0.6b` still returned `{"name":"none","arguments":{"city":"Paris"}}`,
declining and filling the argument simultaneously (`BOX_PROBE`, n=1). Grammar constraint eliminates
JSON-validity failures and does nothing for the relevance failures BFCL says actually dominate.

**Ranked shim design for the farm:**

1. **Client-side JSON repair on `.message.content`** — *mandatory for every `qwen2.5-coder` arm*.
   When `tool_calls` is empty and `content` is non-empty: strip ```` ```json ```` fences, parse, and
   normalise **both dialects** — `{"name":…,"arguments":…}` (Qwen) and `{"name":…,"parameters":…}`
   (the llama3.2 template, confirmed by `BOX_PROBE`). Also handle a closing `</tool_call>` with no
   opener ([#16686](https://github.com/ollama/ollama/issues/16686),
   [#17353](https://github.com/ollama/ollama/issues/17353)). This is exactly what unmerged PR #14162
   does inside Ollama; doing it client-side keeps the farm independent of Ollama's merge queue.
2. **Schema-constrained decoding instead of `tools`** — the only path for gemma3/gemma-2. Cost: you
   build the schema, prompt-inject the tool docs, dispatch yourself, and lose `tool_calls` and
   `done_reason:"tool_calls"`. **Pin the function name with `enum`** — without it, models fill `name`
   with garbage (gemma3 produced `{"name":"Paris"}`).
3. **Custom Modelfile `TEMPLATE`/`PARSER`** — maintainer-blessed for gemma3 but **fragile on 0.3x**:
   [#17930](https://github.com/ollama/ollama/pull/17930) shows `renderPrompt` returns early when
   `m.Config.Renderer != ""` and never reads your template; [#15810](https://github.com/ollama/ollama/issues/15810)
   reports `ollama create` ignoring `RENDERER`/`PARSER`/`PARAMETER`. Verify with `/api/show` after
   every create — do not trust that the template took.

**Universal guards, regardless of model:**
- Always set `think:false` when passing `tools` — [#10976](https://github.com/ollama/ollama/issues/10976)
  (`think:true` + `tools` → empty content) has been open 14 months.
- Never let history accumulate without raising `num_ctx` — qwen3 degrades to plaintext calls
  ([#11538](https://github.com/ollama/ollama/issues/11538)).
- Catch **HTTP 500** as a parse failure, not a crash — truncated tool JSON 500s rather than falling
  back ([#14570](https://github.com/ollama/ollama/issues/14570)).
- Ollama renders tool definitions with Go's default struct formatting rather than JSON in some paths
  ([#14601](https://github.com/ollama/ollama/issues/14601), open) — inspect the rendered prompt once
  per model before trusting any tool result.

⚠️ **Version caveat.** No Ollama issue or PR references version 0.33 — the newest referenced anywhere
is 0.32.15. This daemon is **ahead of the tracker's discussion**, so every open PR cited must be
assumed unmerged here. The local probe is consistent with that: qwen2.5-coder still fails.
---

## 4. Recommendation

Decisive calls. Reasons attached. Where the evidence does not settle it, that is said outright,
because "measure it on the box" is the project's thesis, not a hedge.

### 4.1 ADD

| # | Model | Tag / repo | Size | Why | Confidence |
|---|---|---|---|---|---|
| A1 | **`qwen3.5:4b`** | `qwen3.5:4b` (Ollama library) | **3.39 GB** (registry-verified) | **Mandatory control for Polaris-V1.** Polaris is a verified Qwen3.5-4B finetune (§1.2); without its base in the slate, any Polaris result is uninterpretable. Independently valuable: newer lineage than the whole current slate, 256K ctx, badges `tools`+`thinking`+`vision`. | **High** |
| A2 | **`qwen3.5:9b`** | `qwen3.5:9b` (Ollama library) | **6.59 GB** (registry-verified) | Direct anchor competitor to `qwen2.5-coder:7b`, which just failed tool parsing on this box (§3.1). Same VRAM class, a full generation newer, real tools badge. If the anchor is broken, the tournament needs a working one. | **High** |
| A3 | **IQuest-Coder-V1-7B-Instruct** | `hf.co/DevQuasar/IQuestLab.IQuest-Coder-V1-7B-Instruct-GGUF:Q4_K_M` | **4.61 GB** | **A genuinely independent pretraining lineage** — not Qwen, not Meta, not Google. SPEC §2 selects for error diversity explicitly, and this is the only real fourth lineage on offer at 7B that fits. Native 128K confirmed in config *and* GGUF header. Purpose-built for CLI/tool agents. | **High on admissibility, unknown on quality** |
| A4 | **Polaris-V1** | `hf.co/nitrai-research/Polaris-V1:Q4_K_M` (**not** the repo Modelfile) | **2.71 GB** | Admit **as a negative control**, paired with A1. Its SWE-bench claim is refuted by its own evidence file (§1.2) — but the weights are a real RL finetune of a real base, it costs 2.7 GB, and "does an RL finetune beat its base on our 30 tasks" is answerable in one arm. Publishing that measured comparison is more useful than a silent drop. | **High that it runs; zero that it performs** |
| A5 | **xLAM-2-3b-fc-r** | `hf.co/Salesforce/xLAM-2-3b-fc-r-gguf:Q4_K_M` | **1.93 GB** | **The model this research found that is not in the slate and should be.** See §4.4. | **High** |
| A6 | **North Mini Code 1.0** *(conditional)* | `hf.co/unsloth/North-Mini-Code-1.0-GGUF:UD-Q2_K_XL` | **10.48 GB** | Fifth lineage (Cohere), badges `tools`+`thinking`, `cohere2_moe` supported since Ollama 0.30.9. **Only at 2-bit, only reclaimed** (§1.4). Admit *only* if the sparse-arm question is being taken seriously — see A7. | **Medium — 2-bit is a real quality risk** |
| A7 | **`qwen3:30b-a3b` re-quantized to Q3/Q2** | needs a sub-Q4 GGUF; current tag is 18.56 GB | ~10-14 GB | Not a new model — a **fix to an existing slate entry that cannot fit** (§1.5). Re-quantized, it pairs with A6 into a real controlled experiment: two ~30B-A3B MoEs, different lineages, same bit-width, same card. | **High — the current tag is unrunnable** |

| A8 | **IQuest-Coder-V1-14B-Instruct** *(optional)* | `hf.co/DevQuasar/IQuestLab.IQuest-Coder-V1-14B-Instruct-GGUF:Q4_K_M` | **8.76 GB** | **A near-perfect matched-VRAM control for the slate's 14B slot** — `qwen2.5-coder:14b-instruct-q4_K_M` is **8.99 GB**, a 0.23 GB difference. Same bit-width, same footprint, different pretraining lineage: it isolates *lineage* from *size* and *quantization* in one comparison, which no current arm does. Self-reported 14B-Instruct is well above the 7B (SWE-bench Verified 66.2 vs 45.0, Tau-Bench 77.4 vs 64.8) — `SELF_REPORTED`, same caveats as §2. Fits RECLAIMED with 7.0 GB spare; **not** DIRTY. | **High on admissibility** |

### 4.2 DROP

| # | Model | Verdict | Reason |
|---|---|---|---|
| D1 | **Qwen3-Coder-Next** | **DROP — hard** | Smallest published build anywhere is UD-TQ1_0 at **18.94 GB**, above *total* VRAM (17.09 GB) before any KV cache. Official Q4_K_M is 48.41 GB. Not close. Record the exclusion reason per SPEC §9.5. |
| D2 | **`qwen3:30b-a3b` at `q4_K_M`** | **DROP THIS TAG** | 18.56 GB > 17.09 GB total VRAM. Guaranteed `OFFLOAD_SILENT` (SPEC §3.1) plus `CPU_TAX` (SPEC §1). Replace with A7, do not delete the arm. |
| D3 | **`gemma-2-2b-it` in any non-router seat** | **RESTRICT** | BFCL V3: **20.21% overall**, **0.00% parallel, 0.00% multi-turn** (2024-11-06 board; row since delisted). No tools badge, no tool template. SPEC §10.2 only ever proposed it as a *router*, and as a label-emitting router it is fine and cheap — keep it there and never promote it. |
| D4 | **`gemma3:4b` in any tool-calling seat** | **RESTRICT** | `HTTP 400 does not support tools`; its Ollama template is 358 bytes with no tool path at all. BFCL format sensitivity **69.5 points**. Keep it for SPEC §2's stated "third lens, docs" role — text critique, no tools — and exclude it from every arm that requires a tool call. |
| D5 | **IQuest-Coder-V1-7B-Thinking** | **DEFER** | Same 4.61 GB ladder, but self-reported 7B-Thinking is *worse* than 7B-Instruct on SWE-bench Verified (38.8 vs 45.0) and SWE-Multi (13.3 vs 17.3) while being slower. Add only if the Instruct variant earns its seat. |

**Not dropped, but now on notice: the `qwen2.5-coder` family (3B/7B/14B).** It is three of ten slate
slots and the designated anchor, and on this box it emits bare JSON into `message.content` instead of
`tool_calls` (§3.1, `BOX_PROBE`, deterministic at temp 0, root-caused to unmerged Ollama PR #14162).
It also has **no published BFCL number at any size**. Keep it — it is the incumbent and the
comparison would be dishonest without it — but **the coercion shim is now a prerequisite for the
tournament being valid**, not a nice-to-have. Any `qwen2.5-coder` arm run without it measures a
harness defect and mislabels it as model quality.

### 4.3 Where the published numbers do not settle it — measure on the box

This is the honest core of the answer. For each, the published record is genuinely insufficient:

1. **Does a 2-bit 30B-A3B beat a 4-bit 7B dense on 16 GB?** *Nobody publishes evals at
   `UD-Q2_K_XL`.* Every North Mini and Qwen3-30B-A3B number in existence is measured at BF16/FP8/W4A16
   — i.e. at bit-widths that do not fit this card. The one configuration we can actually run is the
   one configuration nobody has benchmarked. **Unresolvable from literature. Arms A6+A7 exist to answer it.**
2. **Is IQuest-7B's independent lineage worth its seat?** Its self-reported 45.0 SWE-bench Verified
   comes from the same R2E-Gym harness that a third party found was recovering answers via `git log`
   in 24.4% of 40B trajectories (§2). The 7B trajectories were never separately audited. **The number
   is unusable; the model may still be good. Only the 30-task suite can tell us.**
3. **Does the IQuest GGUF tokenize correctly?** The HF repo ships a custom tokenizer class; the GGUF
   uses the generic SPM path (§1.1). A mis-tokenizing GGUF reads as a weak model for reasons
   unrelated to the weights. **Round-trip check required before any IQuest result is believed.**
4. **Does Polaris-V1's RL finetune beat plain `qwen3.5:4b`?** Its own claims are refuted, so there is
   *no* usable prior in either direction. **A1 vs A4 on the 30-task suite is the only way to know.**
5. **Does the coercion shim actually restore `qwen2.5-coder` to parity?** Repair fixes the channel;
   it cannot fix a model that decided wrongly. The gap between "shimmed qwen2.5-coder" and
   "natively-parsing qwen3:8b" is a **harness-quality measurement nobody has published.**
6. **Does IQuest-7B reach 128K on this card?** `DERIVED` arithmetic says 4.61 GB weights + ~7.5 GB
   fp16 KV ≈ 12.1 GB — fits reclaimed, not dirty; `q8_0` KV roughly halves it. That is arithmetic,
   **not a measurement**, and SPEC §3.1's `OFFLOAD_SILENT` mode exists precisely because this
   arithmetic lies. Sweep it.
7. **Do the tool-call failure modes correlate with lineage?** If the Qwen-lineage models fail the
   same way, SPEC §2's error-diversity premise is weaker than assumed — and the panel and critic arms
   (C6, C7) are built on that premise. **Worth an explicit check during the tournament.**

### 4.4 The model not in the slate that should be — `xLAM-2-3b-fc-r`

| Field | Value | Tag |
|---|---|---|
| Repo | `Salesforce/xLAM-2-3b-fc-r`, GGUF at `Salesforce/xLAM-2-3b-fc-r-gguf` (vendor-published) | `PRIMARY_ARTIFACT` |
| Q4_K_M | **1.93 GB** (Q2_K 1.27 → Q8_0 3.29, F16 6.18) | `PRIMARY_ARTIFACT` |
| Base arch | `qwen2` (Qwen2.5-3B class) | `PRIMARY_ARTIFACT` |
| **License** | ⚠️ **`cc-by-nc-4.0` — non-commercial.** Fine for a home-lab tournament; **must be recorded**, and it disqualifies the model from anything commercial. | `PRIMARY_ARTIFACT` |
| BFCL overall | **65.74%** vs Qwen3-4B 62.04% | `THIRD_PARTY` [arXiv:2511.22138](https://arxiv.org/abs/2511.22138) |
| **BFCL multi-turn** | **55.62%** vs Qwen3-4B **16.88%** — **3.3×** | `THIRD_PARTY` ibid. |

**Why it matters more than its size suggests.** §3.3 establishes that multi-turn is where every
general-purpose small model collapses, and multi-turn is precisely what an agent farm *is*. The best
model on the entire current slate — `qwen3:8b` at 41.75% BFCL multi-turn — is beaten by a
**purpose-trained 3B at 55.62%**, in one third of the VRAM.

This puts a real question to SPEC §7's target architecture that the slate as designed cannot ask:
**should the tool-executing seat be a specialist rather than a generalist?** Every slate model is a
general-purpose model asked to also call tools. A 1.93 GB specialist that calls tools reliably,
paired with a larger model that reasons, is a *different architecture* from anything in the 25 arms —
it belongs in C4 (asymmetric pair) and C5 (hierarchy). At 1.93 GB it is nearly free to test, and it
is the cheapest possible probe of the "specialization" axis that SPEC §0 names in the design space
and that no current arm actually isolates.

**Caveat, stated plainly:** the 55.62% figure is from a single third-party paper whose Table II has a
documented labeling defect (§3.3). The multi-turn figure is in a table I judged self-consistent, and
its Qwen3-0.6B row cross-validates exactly against the official BFCL CSV — but it is **one source**,
and it is a BFCL number, not a coding number. **Nobody has published what a function-calling
specialist does on a software-engineering suite.** That is itself worth measuring.

### 4.5 Download budget

| Priority | Item | GB | Cumulative |
|---|---|---|---|
| 1 | `qwen3.5:4b` | 3.39 | 3.39 |
| 2 | `xLAM-2-3b-fc-r` Q4_K_M | 1.93 | 5.3 |
| 3 | Polaris-V1 Q4_K_M | 2.71 | 8.0 |
| 4 | IQuest-Coder-V1-7B-Instruct Q4_K_M | 4.61 | 12.6 |
| 5 | `qwen3.5:9b` | 6.59 | 19.2 |
| 6 | North Mini UD-Q2_K_XL *(conditional)* | 10.48 | 29.7 |

~30 GB for six additional arms including a fourth and fifth pretraining lineage, a
function-calling specialist, and a properly-controlled claim test. The current slate is 49.12 GB on
disk (`BOX_PROBE`, `/api/tags`).
---

## 5. Appendix — reproduction

Every `PRIMARY_ARTIFACT` claim above is re-derivable with these. `$TOK = $(cat /mnt/d/DevCache/huggingface/token)`.

**Resolve a repo / confirm it is not invented:**
```bash
curl -sL -H "Authorization: Bearer $TOK" "https://huggingface.co/api/models/<repo>"
```

**GGUF ladder with real byte sizes:**
```bash
curl -sL -H "Authorization: Bearer $TOK" \
  "https://huggingface.co/api/models/<repo>/tree/main?recursive=true&limit=300"
# sum lfs.size for *.gguf; shard names -0000N-of-0000M must be summed, not read individually
```

**Architecture / context, straight from the config:**
```bash
curl -sL -H "Authorization: Bearer $TOK" "https://huggingface.co/<repo>/resolve/main/config.json"
```

**GGUF header without downloading the model** — this is how `general.architecture` and the embedded
chat template were read. A ranged GET of the first few MB is enough; parse the GGUF v3 KV block.
```bash
curl -sL -H "Authorization: Bearer $TOK" -H "Range: bytes=0-30000000" \
  "https://huggingface.co/<repo>/resolve/main/<file>.gguf" -o hdr.bin
strings -n 40 hdr.bin | grep -a "generation_prompt\|tool"    # chat template
```

**Local daemon truth (beats every library page):**
```bash
curl -s http://192.0.2.1:11434/api/version
curl -s http://192.0.2.1:11434/api/tags                      # capabilities per installed tag
curl -s http://192.0.2.1:11434/api/show -d '{"model":"<tag>"}'  # template + capabilities
```

**Ollama arch-support archaeology** (how the Cohere2Moe-in-v0.30.9 fact was established):
```bash
curl -s "https://api.github.com/repos/ollama/ollama/releases?per_page=30" \
 | python3 -c "import sys,json;[print(r['tag_name'],r['published_at'][:10],r.get('body','')) for r in json.load(sys.stdin)]"
```

**Polaris evidence-file audit** — the check that refuted the headline:
```bash
curl -sL -H "Authorization: Bearer $TOK" \
  "https://huggingface.co/nitrai-research/Polaris-V1/resolve/main/polaris_full_benchmark_results.json" -o pol.json
python3 -c "
import json; d=json.load(open('pol.json'))['details']['swe_bench_verified']
print('n =', len(d))
print('valid =', sum(1 for x in d if x.get('valid')))
print('entries containing a real diff =', sum(1 for x in d if 'diff --git' in str(x.get('patch_preview','')) or '@@' in str(x.get('patch_preview',''))))
print('repos =', sorted({x['repo'] for x in d}))"
```

### 5.1 Open items this dossier does not close

| # | Item | Owner |
|---|---|---|
| 1 | IQuest GGUF tokenizer round-trip check (custom HF class vs generic SPM in the GGUF) | before any IQuest arm |
| 2 | Build + verify the tool-call coercion shim; **blocks the whole tournament**, not just qwen2.5-coder | before arm 1 |
| 3 | Source or build a Q3/Q2 GGUF for `qwen3:30b-a3b`; current 18.56 GB tag is unrunnable | before the sparse arm |
| 4 | Probe `qwen3:30b-a3b` and `qwen2.5-coder:14b` tool parsing — neither was probed | with #2 |
| 5 | Re-verify `north-mini-code-1.0` and `qwen3.5` arch load on **0.33.1 specifically** — no Ollama issue references 0.33 | at download |
| 6 | Context sweep per SPEC §3.1 for every admitted model; all footprint numbers here are `DERIVED`, none `MEASURED` | tournament |
