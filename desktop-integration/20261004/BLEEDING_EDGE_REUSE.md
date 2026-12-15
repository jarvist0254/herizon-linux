# Bleeding Edge reuse in the small Herizon controller

The 0.6B model is selected. This audit inspected actual current files, with source hashes in BLEEDING_EDGE_SOURCE_HASHES.json. Historical accuracy or trading performance is not transferred to this OS.

| Source | Reused pattern and actual implementation |
| --- | --- |
| CLUSTER_SHELL/cluster_shell/shell.py, governance.py; src/bleeding_edge/q_shell/contracts.py | Structured route/proposal, deterministic verifier, veto, explicit authority and observable result. `li/os_controller.py` preserves the original request, parses strict JSON, rejects duplicate keys and unsupported actions, and uses the existing Intent Shell/capability broker for approved reads. No trading worker is started. |
| GAMEMIND_QUERY_REWRITE_V0P1P2_20260606.md | Original query first, bounded conditional variants. `li/os_retrieval.py` adds up to four small synonyms for retrieval only; action targets and arguments remain original. |
| KNOWLEDGE_PACK_NEAR_MISS_RESCUE_20260607.md | Stable-source reciprocal rank fusion and current lexical evidence. The portable implementation uses the existing BM25 index, RRF k=60, original weight 2, keyed by path/line range in one fresh snapshot. No FAISS install or additional dense model. |
| src/bleeding_edge/q_rag/pipeline.py | Retrieve, judge narrow evidence, answer or abstain. Existing Herizon learned relevance/answerability heads and grounded model retain current real source-path/line/digest checks; the parent checks evidence again after worker IPC. |
| Current JE_Horizon/qovaryx/vfai-x_3.5_9b/python-backend/qovaryx_inproc.py | Lazy model loading, input coverage/threshold checks, advisory overlays separate from execution authority, explicit error states. New OS routing head shares the verified semantic encoder rather than duplicating it; OFF terminates only owned inference processes. |

The old RuleRouter has static heuristic confidence; CompactSpecialist/ChatStub are placeholders. They were not imported or counted as trained performance. The legacy Q-RAG implementation has global Torch/CUDA assumptions, unsafe pickle loading and synthetic citation anchors; these were not copied. Herizon selected weights use safetensors, CPU inference and current-file citations. GameMind implementation paths referenced by the two historical reports were not located in the current manifest; their documented patterns were reimplemented, not claimed as copied live code.

The 14 learned output types consist of the original 12 classifier outputs, one separate grounded answer output and one new seven-way routing output sharing the classifier encoder. Qwen3-0.6B remains a separate pretrained controller. Thresholds and scores are uncalibrated; all current routing qualifications are development tests, not unrestricted production accuracy.
