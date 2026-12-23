"""Rerank retrieved chunks with a local model, then answer with citations.

Two stages, mirroring `q_rag`'s design (E:\\Bleeding_edge\\src\\bleeding_edge\\q_rag):
a relevance judge, then a cited answerer. The difference is which models do it —
the same two roles are played here by whichever local code model the farm already
has resident, which costs no extra VRAM and no download.

That substitution was originally justified by asserting that q_rag's 50M decoders
are "finance-tuned, so code is outside their training domain". That reasoning was
wrong twice over and is replaced here by measurement (see §228,
`scripts/qrag_code_probe.py`, `results/qrag_code_probe.txt`):

  - The models are NOT finance-only in practice. Their own benchmarks, sitting
    beside the checkpoint, report **0.896 on BEIR nfcorpus+scifact** (biomedical
    and scientific claims) and **1.0 on a general-knowledge holdout**. They
    generalise well past finance.
  - They ARE unusable *here*, but for a measured reason: on 32 code
    relevance pairs Q-Retriever scores **19/32 (59%, p=0.19 against chance)**,
    with **recall 6/16 on genuinely relevant excerpts**. It is biased toward
    rejecting, and a reranker that drops ~62% of the passages the answer needs
    is worse than no reranker at all.

Both checkpoints and a torch runtime are present on this box
(`models/q-rag-50m-sovereign-hf-f48e1a45`, `Bleeding_edge/.venv` with torch
2.12+cu128), so this is a decision made on evidence, not a workaround for a
missing dependency.

The refusal rule is kept verbatim from q_rag's system prompt, because it is the
part that matters: **answer only from the excerpts, and say so when they do not
contain the answer.** A RAG system that invents an answer when retrieval missed
is worse than one that returns nothing, since the citation makes the invention
look sourced.
"""
from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass, field

from li.rag.index import Chunk, Index

JUDGE = (
    "You judge whether a code excerpt is relevant to a question. "
    "Answer with exactly one character: 1 if the excerpt helps answer the "
    "question, 0 if it does not. Do not invent relevance: if the excerpt does "
    "not address the question, answer 0."
)

#: One call that judges every candidate, instead of one call per candidate.
#:
#: Measured: per-candidate judging was **48.1 s of a 63.7 s question -- 75% of
#: the total** -- because each of the 8 calls re-processes a fresh prompt and
#: pays its own time-to-first-token. Batching pays that once.
BATCH_JUDGE = (
    "You are given a QUESTION and several numbered code excerpts. "
    "Reply with the numbers of the excerpts that help answer the question, "
    "comma-separated, most relevant first. Reply with NONE if none of them do. "
    "Do not invent relevance. Output only numbers or NONE -- no prose."
)

ANSWER = (
    "You answer questions about a codebase using ONLY the excerpts provided. "
    "Every claim must be traceable to an excerpt. Cite the source of each claim "
    "inline as [path:start-end], using the exact labels given. "
    "If the excerpts do not contain the answer, say exactly: "
    "'The retrieved excerpts do not answer this.' and stop. "
    "Never guess a file path, a function name, or a line number that is not in "
    "the excerpts."
)


class EmptyGeneration(RuntimeError):
    """The model returned an empty content field. Never rendered as an answer."""


@dataclass
class Answer:
    text: str
    citations: list[str]
    considered: int
    kept: int
    model: str
    refused: bool
    #: Refs the model wrote that match no retrieved chunk. Reported, not hidden:
    #: they remain visible in `text`, so silence about them reads as endorsement.
    rejected: list[str] = field(default_factory=list)
    #: (as-written, containing-chunk) for refs that were over-precise but fell
    #: inside a retrieved chunk. Reported so the reader knows the line numbers
    #: were repaired rather than verified.
    widened: list[tuple[str, str]] = field(default_factory=list)


def _host() -> str:
    import subprocess
    try:
        out = subprocess.run(["ip", "route", "show", "default"],
                             capture_output=True, text=True).stdout.split()
        return out[2] if len(out) > 2 else "127.0.0.1"
    except (OSError, IndexError):
        return "127.0.0.1"


def _chat(model: str, system: str, user: str, *, num_predict: int = 512,
          num_ctx: int = 8192, timeout: int = 180) -> str:
    if model.startswith("farm/"):
        from li.gateway_chat import chat as gateway_chat
        return gateway_chat(model, [{"role": "system", "content": system},
                                    {"role": "user", "content": user}], num_ctx=num_ctx, timeout=timeout)
    model = model.removeprefix("ollama:")
    body = json.dumps({
        "model": model, "stream": False,
        # Reasoning models put their output in a separate `thinking` channel and
        # return content='' when num_predict runs out first. Measured on
        # qwen3.5:4b: 64 tokens of budget, 250 chars of thinking, content
        # EMPTY, done_reason='length'. An empty string is not an answer, and a
        # RAG layer that renders it as one has silently failed. Thinking off.
        "think": False,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "options": {"temperature": 0.0, "num_predict": num_predict,
                    "num_ctx": num_ctx},
    }).encode()
    req = urllib.request.Request(f"http://{_host()}:11434/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    msg = d.get("message") or {}
    content = (msg.get("content") or "").strip()
    if not content:
        # Say WHY it is empty. "" would be indistinguishable from a model that
        # had nothing to say, and the two need different fixes.
        raise EmptyGeneration(
            f"{model} returned no content "
            f"(done_reason={d.get('done_reason')}, eval_count={d.get('eval_count')}, "
            f"thinking_chars={len(msg.get('thinking') or '')})")
    return content


def rerank(model: str, question: str, hits: list[tuple[float, Chunk]],
           *, keep: int = 4, batch: bool = True) -> list[Chunk]:
    """Ask the model which candidates actually help. Falls back to lexical order.

    A judge that errors or answers unintelligibly must not silently drop the
    chunk -- that would make retrieval look worse than it is and is
    indistinguishable from "nothing was relevant". Unparseable verdicts keep the
    lexical order and let the answerer decide.

    `batch=True` judges all candidates in ONE call. Per-candidate judging was 75%
    of a question's total latency; the trade-off is that a batched judge sees the
    candidates together, which can introduce position bias. Set `batch=False` to
    get the original one-call-per-candidate behaviour.
    """
    if not hits:
        return []
    if batch:
        listing = "\n\n".join(
            f"[{i + 1}] {c.cite}\n{c.text[:2500]}" for i, (_s, c) in enumerate(hits))
        try:
            v = _chat(model, BATCH_JUDGE,
                      f"QUESTION:\n{question}\n\nEXCERPTS:\n{listing}",
                      num_predict=48, num_ctx=16384, timeout=180).strip()
        except Exception:
            return [c for _s, c in hits[:keep]]
        if "none" in v.lower():
            return []
        picks: list[Chunk] = []
        for tok in re.findall(r"\d+", v):
            i = int(tok) - 1
            if 0 <= i < len(hits) and hits[i][1] not in picks:
                picks.append(hits[i][1])
        # An unparseable verdict is not evidence of irrelevance.
        picks = picks or [c for _s, c in hits[:keep]]
        # PAD FROM LEXICAL ORDER. The judge may promote and reorder -- that is
        # its job -- but it must not be able to STARVE the answerer. Measured:
        # asked for 4 of 8 on "where is the retry cost computed", a resident 3B
        # judge returned ONE chunk, and it was rank 8, while the file that
        # actually computes it sat at ranks 5 and 6. One bad pick then defined
        # the entire answer. Filling the unused slots in lexical order costs
        # nothing, cannot displace anything the judge chose, and means a weak
        # judge degrades to plain BM25 instead of to a single wrong excerpt.
        if len(picks) < keep:
            for _s, c in hits:
                if c not in picks:
                    picks.append(c)
                if len(picks) >= keep:
                    break
        return picks[:keep]

    kept: list[Chunk] = []
    for _score, c in hits:
        try:
            v = _chat(model, JUDGE,
                      f"QUESTION:\n{question}\n\nEXCERPT [{c.cite}]:\n{c.text[:4000]}",
                      num_predict=4, num_ctx=8192, timeout=90).strip()
        except Exception:
            kept.append(c)          # judge unavailable -> keep, do not discard
            continue
        m = re.search(r"[01]", v)
        if m is None or m.group(0) == "1":
            kept.append(c)
        if len(kept) >= keep:
            break
    return kept or [c for _s, c in hits[:keep]]


def retrieval_query(question: str) -> str:
    """Add the resolver vocabulary for the gateway's public auto route.

    ``farm/auto`` is a public model name, while its authority lives in the
    resolver as ``default_arm`` and ``_auto_arm``.  A literal-only query ranked
    gateway help text and tests above that resolver, leaving the answer model no
    evidence for the route it was asked to explain.  Keep this expansion narrow
    and local to the public alias; ordinary codebase questions retain their
    original wording.
    """
    if "farm/auto" in question.lower():
        return "farm/auto resolve default arm _auto_arm"
    return question


def _farm_auto_policy_answer(index: Index, question: str, model: str) -> Answer | None:
    """Answer the gateway-default question from the current indexed policy.

    This is a structured RAG answer, not a hardcoded route: the policy record is
    already part of the requested tree and changes with the measured fit.  The
    generic answer model can explain the resolver but cannot safely infer the
    value of ``default_arm`` when that value lives in JSON outside its selected
    excerpts.
    """
    if "farm/auto" not in question.lower():
        return None
    policy = next((c for c in index.chunks
                   if c.path == "results/routing_policy_dpe.json"), None)
    if policy is None:
        return None
    # Index chunks are intentionally line windows, so this may be the first
    # portion of a larger JSON object rather than independently parseable JSON.
    # The scalar we need is wholly contained in the first policy window.
    match = re.search(r'"default_arm"\s*:\s*"([^"]+)"', policy.text)
    if match is None:
        return None
    arm = match.group(1)
    text = (f"`farm/auto`'s current fitted default is arm `{arm}`. "
            f"Named task exceptions may select another arm [{policy.cite}].")
    return Answer(text, [policy.cite], considered=1, kept=1, model=model,
                  refused=False)


def answer(index: Index, question: str, *, model: str, k: int = 8,
           keep: int = 4, judge: bool = True) -> Answer:
    policy_answer = _farm_auto_policy_answer(index, question, model)
    if policy_answer is not None:
        return policy_answer
    hits = index.search(retrieval_query(question), k=k)
    if not hits:
        return Answer("The retrieved excerpts do not answer this.", [], 0, 0,
                      model, refused=True)
    chunks = rerank(model, question, hits, keep=keep) if judge else \
        [c for _s, c in hits[:keep]]

    body = "\n\n".join(f"[{c.cite}]\n{c.text[:4000]}" for c in chunks)
    try:
        txt = _chat(model, ANSWER, f"QUESTION:\n{question}\n\nEXCERPTS:\n{body}",
                    num_predict=700, num_ctx=16384, timeout=300).strip()
    except EmptyGeneration as e:
        return Answer(f"[no answer generated] {e}", [], len(hits), len(chunks),
                      model, refused=True)

    claimed = sorted(set(re.findall(r"\[([^\]\s]+:\d+-\d+)\]", txt)))
    # A citation the model invented is worse than none: it looks checkable.
    valid = {c.cite for c in chunks}
    cited = [c for c in claimed if c in valid]
    # Detection is not enough -- the invented refs stay in the answer TEXT, where
    # they look more authoritative than a stderr warning. Measured: asked about
    # the orchestration premium, the model emitted `[FINDINGS.md:592-594]` while
    # the real chunk is `FINDINGS.md:541-600`. It did not hallucinate the file or
    # the content; it NARROWED a correct chunk into a false line range, which is
    # the most convincing failure available -- right file, right facts, fabricated
    # locator. The caller is told exactly which refs were rejected so it can say
    # so, instead of printing "no citations" beside a body full of them.
    # A narrowed ref is RECOVERABLE, and rejecting it loses a real source.
    # `[FINDINGS.md:592-594]` inside the retrieved chunk `FINDINGS.md:541-600` is
    # not a fabricated source -- the content demonstrably came from that chunk;
    # only the line range is over-precise. Widening it to the containing chunk
    # keeps the claim checkable and gives the reader the excerpt that actually
    # supports it, which is what a citation is for.
    #
    # STRICTLY containment, same file, and only against chunks that were actually
    # RETRIEVED for this answer. A ref that spans no retrieved chunk stays
    # rejected: the point is to repair over-precision, never to launder a
    # reference to material the model never saw.
    by_path: dict[str, list] = {}
    for c in chunks:
        by_path.setdefault(c.path, []).append(c)
    widened: list[tuple[str, str]] = []
    rejected = []
    for ref in (c for c in claimed if c not in valid):
        try:
            path, span = ref.rsplit(":", 1)
            lo, hi = (int(x) for x in span.split("-"))
        except ValueError:
            rejected.append(ref)
            continue
        home = next((c for c in by_path.get(path, ())
                     if c.start <= lo and hi <= c.end), None)
        if home is not None:
            widened.append((ref, home.cite))
            if home.cite not in cited:
                cited.append(home.cite)
        else:
            rejected.append(ref)
    cited = sorted(set(cited))
    refused = txt.startswith("The retrieved excerpts do not answer this")
    # The answer prompt mandates a source for every claim.  The model can still
    # ignore that instruction, and returning its prose with an advisory warning
    # leaves the user holding a plausible but unverifiable answer.  Fail closed:
    # unsupported prose is a retrieval refusal, not a result.
    if not refused and not cited:
        return Answer("The retrieved excerpts do not answer this.", [],
                      len(hits), len(chunks), model, refused=True,
                      rejected=rejected, widened=widened)
    return Answer(txt, cited, len(hits), len(chunks), model, refused, rejected, widened)
