# Herizon Linux by JE Horizon | Carbon v2 advisory heads
See COHORT_MANIFEST.json for current hashes. The semantic and grounded weights use row INT8 storage. Routing remains advisory.

## Historical attribution for prior exports
# Herizon internal development trained-model cohort

Coherent cohort `herizon-internal-semantic-r15-route-r15-grounded-r4-g1` is owner-authorized for internal experimental testing only. No independent/private production qualification is claimed. Fix forward; historical exports are preserved, with no rollback workflow.

- Semantic R15: SHA256 `12dc1ef680f372ccca50945bd681360cd84fd6725ad23a47adeb6f300a109a70`. Twelve outputs,70 labels,MiniLM-L6 hidden384,length96. Upstream sentence-transformers/all-MiniLM-L6-v2 revision1110a243fdf4706b3f48f1d95db1a4f5529b4d41, Apache-2.0.
- Seven-route R15: SHA256 `968566202abea418464f5053dd212e128b6e328c79d2dcce0069496ad2e36968`, exact encoder binding `12dc1ef680f372ccca50945bd681360cd84fd6725ad23a47adeb6f300a109a70`, threshold0.8 unchanged. Herizon original contribution under MIT; underlying semantic encoder remains Apache-2.0.
- Grounded R4-g1: SHA256 `10be20f8a8e77be4e5caa7885203a77a82c40fc682d0a64f1a9f1ca6386f497e`, fine-tuned from HuggingFaceTB/SmolLM2-135M-Instruct revision12fd25f77366fa6b3b4b768ec3050bf629380bac,Apache-2.0. Prompt/tokenizer/config files are bound individually in the registry.
- Registry SHA256 `c959d63c8993e55b4282a206128ce9be4c2bc2a319e37613e6420b5e8aebc60d`; route manifest SHA256 `7b3b9fb698f0c1fbb6875ba83843ca78da4b4df05e4ca2767741700f7d5ec04e`.

Reported development evidence: semantic all12 heads passed the measured public packet; novel-family diagnostic171/176 versus116/176baseline. Route178/183accepted-correct with5abstentions. Grounded165/192overall,69/96supported,96/96unsupportedabstentions,zero reckless unsupported answers. Supported recall was69/96 for both paired models; safety improved while supported recall did not. These are isolated reported evaluations, not an integrated-OS or broad real-world accuracy claim.

Full upstream Apache-2.0 text is APACHE-2.0.txt. Full Herizon original-contribution MIT license is MIT-LICENSE.txt; MIT does not replace upstream model terms. The unchanged Qwen3-0.6B-Q8_0.gguf controller retains its existing pinned identity9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031 and upstream Apache-2.0 notices. Existing controller and seven tool assets are preserved.
